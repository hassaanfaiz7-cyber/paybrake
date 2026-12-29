"""SSRF-safe page fetching. Every page the scanner loads must go through safe_get()."""
import ipaddress
import socket
import ssl
import time
from dataclasses import dataclass, field
from functools import lru_cache
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx
from paybrake.env import env

TIMEOUT = 5.0
MAX_REDIRECTS = 3
MAX_BYTES = 8 * 1024 * 1024  # Part L: raised from 2 MB (big brand pages, e.g. Samsung, are 2-5 MB)


class FetchError(Exception):
    """kind: dns / refused (SSRF rule) / unsupported / timeout / read_timeout / too_large / transport / redirects / http
    (an error status)."""

    def __init__(self, message: str, kind: str | None = None):
        super().__init__(message)
        self.kind = kind


@dataclass
class FetchResult:
    url: str  # final URL after redirects
    status_code: int
    headers: dict = field(default_factory=dict)
    content: bytes = b""

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")


def ip_allowed(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    if addr.version == 6 and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    if addr.is_loopback:
        # Only for our local test stores.
        return env("ALLOW_LOCAL") == "1"
    # is_global excludes private, link-local (incl. 169.254.169.254 metadata),
    # shared/CGNAT (incl. 100.100.100.200 metadata), reserved and unspecified ranges.
    return addr.is_global and not addr.is_multicast


def resolve_safe(host: str, port: int) -> str:
    """Resolve host and return an IP to connect to; refuse if any address is not public."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise FetchError(f"cannot resolve {host}: {e}", "dns") from e
    ips = list(dict.fromkeys(info[4][0] for info in infos))
    bad = [ip for ip in ips if not ip_allowed(ip)]
    if not ips or bad:
        raise FetchError(f"refusing to connect to {host}: non-public address {', '.join(bad)}", "refused")
    return ips[0]


@lru_cache(maxsize=1)
def ssl_context() -> ssl.SSLContext:
    """httpx's default TLS settings, built once: loading the CA bundle is the slow part of a new client."""
    return httpx.create_ssl_context()


def new_client() -> httpx.Client:
    """A client of its own for each caller; only the SSL context is shared, never the client.

    Requests go to the vetted IP, so httpx pools connections by IP, not by host name. A shared client could
    reuse store A's open connection for store B on the same IP (common on CDNs) without checking B's certificate.
    """
    return httpx.Client(timeout=TIMEOUT, follow_redirects=False, verify=ssl_context())


def safe_get(url: str, client: httpx.Client | None = None) -> FetchResult:
    own_client = client is None
    if own_client:
        client = new_client()
    try:
        for _ in range(MAX_REDIRECTS + 1):
            resp = _get_pinned(client, url, time.monotonic() + TIMEOUT)  # 5s per hop
            location = resp.headers.get("location")
            if 300 <= resp.status_code < 400 and location:
                url = urljoin(url, location)  # re-checked on the next hop
                continue
            return resp
        raise FetchError(f"too many redirects (max {MAX_REDIRECTS})", "redirects")
    finally:
        if own_client:
            client.close()


def _get_pinned(client: httpx.Client, url: str, deadline: float) -> FetchResult:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise FetchError(f"unsupported URL: {url}", "unsupported")
    host = parts.hostname
    port = parts.port or (443 if parts.scheme == "https" else 80)
    ip = resolve_safe(host, port)

    # Connect to the IP we vetted (not a fresh DNS lookup), keeping Host/SNI as the real name.
    ip_host = f"[{ip}]" if ":" in ip else ip
    pinned = urlunsplit((parts.scheme, f"{ip_host}:{port}", parts.path or "/", parts.query, ""))
    request = client.build_request(
        "GET", pinned,
        headers={"Host": parts.netloc.rsplit("@", 1)[-1]},
        extensions={"sni_hostname": host},
    )
    try:
        resp = client.send(request, stream=True, follow_redirects=False)
    except httpx.ReadTimeout as e:  # connected, but the server never answered (often bot protection)
        raise FetchError(f"request to {url} timed out: {e}", "read_timeout") from e
    except httpx.TimeoutException as e:
        raise FetchError(f"request to {url} timed out: {e}", "timeout") from e
    except httpx.HTTPError as e:
        raise FetchError(f"request to {url} failed: {e}", "transport") from e
    try:
        if int(resp.headers.get("content-length") or 0) > MAX_BYTES:
            raise FetchError("response too large", "too_large")
        body = bytearray()
        for chunk in resp.iter_bytes():
            body += chunk
            if len(body) > MAX_BYTES:
                raise FetchError("response too large", "too_large")
            if time.monotonic() > deadline:
                raise FetchError("timed out", "timeout")
    except httpx.TimeoutException as e:
        raise FetchError(f"request to {url} timed out: {e}", "timeout") from e
    except httpx.HTTPError as e:
        raise FetchError(f"request to {url} failed: {e}", "transport") from e
    finally:
        resp.close()
    return FetchResult(url=url, status_code=resp.status_code, headers=dict(resp.headers), content=bytes(body))

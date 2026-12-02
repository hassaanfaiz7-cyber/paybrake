"""Domain-level checks: registration age (RDAP), first certificate in CT logs, TLS certificate age,
lookalike brand names."""
import ipaddress
import json
import logging
import os
import re
import socket
import sqlite3
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait as wait_futures
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx
from rapidfuzz import fuzz

from paybrake.scanner.brands import BRANDS
from paybrake.scanner.fetch import TIMEOUT, FetchError, resolve_safe, safe_get
from paybrake.env import env
from paybrake.scanner.fixtures import benchmark_brands
from paybrake.scanner.rules import HOSTED_PLATFORMS

log = logging.getLogger(__name__)
RDAP_URL = "https://rdap.org/domain/"
# Certificate Transparency: the earliest certificate logged for the domain = how new the SITE is, on every TLD
# (RDAP has no data for .de, .pk, .co, ...). Part M: SSLMate's CT Search API (the Cert Spotter API) with
# SSLMATE_API_KEY (unauthenticated if unset, with a much smaller limit). crt.sh is no longer asked: it timed out
# or answered 502 throughout Part L. The API lists only UNEXPIRED certificates, so its date is a lower bound on
# the site's age (exact=False). One single-hostname query per domain (the registrable domain, wildcards
# included): the cheapest kind for the rate limit.
SSLMATE_URL = "https://api.certspotter.com/v1/issuances"
CT_TIMEOUT_S = 3.0
CT_CACHE_S = 24 * 3600
PSL_PATH = Path(__file__).with_name("data") / "public_suffix_list.dat"
LOOKALIKE_THRESHOLD = 80


def _is_ip_or_local(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


_age_cache: dict[str, int] = {}
_ct_cache: dict[str, tuple[float, dict]] = {}
_ct_lock = threading.Lock()
_ct_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ct")
_ct_blocked_until = 0.0  # SSLMate rate limit: honour Retry-After


def _ct_db_path() -> Path:
    """Persistent CT cache (SQLite), so a restart doesn't spend the free tier's small rate limit again."""
    return Path(env("CT_CACHE") or Path.cwd() / "ct_cache.db")


def _ct_db() -> sqlite3.Connection:
    conn = sqlite3.connect(_ct_db_path(), timeout=5)
    conn.execute("CREATE TABLE IF NOT EXISTS ct_cache (domain TEXT PRIMARY KEY, first_seen TEXT NOT NULL, "
                 "exact INTEGER NOT NULL, source TEXT NOT NULL, fetched_at REAL NOT NULL)")
    return conn


def _ct_db_get(domain: str) -> dict | None:
    try:
        conn = _ct_db()
        try:
            row = conn.execute("SELECT first_seen, exact, source, fetched_at FROM ct_cache WHERE domain = ?",
                               (domain,)).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    if not row or time.time() - row[3] >= CT_CACHE_S:
        return None
    return {"days": _days_since(row[0]), "exact": bool(row[1]), "source": row[2]}


def _ct_db_put(domain: str, first_seen: str, exact: bool, source: str) -> None:
    try:
        conn = _ct_db()
        try:
            conn.execute("INSERT OR REPLACE INTO ct_cache VALUES (?, ?, ?, ?, ?)",
                         (domain, first_seen, int(exact), source, time.time()))
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as e:
        log.warning("could not store the CT cache: %r", e)


def _load_psl() -> tuple[set, set, set]:
    """Rules of the bundled Public Suffix List snapshot, ICANN AND private sections (us.com, eu.cc,
    myshopify.com, ...): (normal rules, wildcard parents, exceptions). No runtime download."""
    normal, wild, exc = set(), set(), set()
    for line in PSL_PATH.read_text(encoding="utf-8").splitlines():
        rule = line.strip().split(" ")[0].lower()
        if not rule or rule.startswith("//"):
            continue
        rule = rule.encode("idna").decode("ascii") if not rule.isascii() else rule
        if rule.startswith("!"):
            exc.add(rule[1:])
        elif rule.startswith("*."):
            wild.add(rule[2:])
        else:
            normal.add(rule)
    return normal, wild, exc


_PSL = _load_psl()


def public_suffix(host: str) -> str:
    """The public suffix of host (longest matching PSL rule; an unlisted TLD counts as a suffix)."""
    labels = (host or "").lower().rstrip(".").split(".")
    normal, wild, exc = _PSL
    for i in range(len(labels)):
        name = ".".join(labels[i:])
        if name in exc:  # exception rule: the suffix is one label shorter
            return ".".join(labels[i + 1:])
        if name in normal or (i + 1 < len(labels) and ".".join(labels[i + 1:]) in wild):
            return name
    return labels[-1]


def registrable_domain(host: str) -> str:
    """The registrable domain (public suffix + one label), e.g. shop.example.com.pk -> example.com.pk,
    uggsbootsale.us.com -> uggsbootsale.us.com (us.com is a private suffix). A bare suffix returns itself."""
    host = (host or "").lower().rstrip(".")
    if not host or _is_ip_or_local(host):
        return host
    suffix = public_suffix(host)
    if host == suffix:
        return host
    rest = host[: -len(suffix) - 1].split(".")
    return rest[-1] + "." + suffix


def same_site(url_a: str, url_b: str) -> bool:
    """Both URLs are on the same registrable domain (shop.example.com ~ www.example.com). IP addresses and
    localhost must match exactly, port included (local test stores differ only by port)."""
    def parts(url):
        p = urlparse(url if "://" in url else f"//{url}")
        return (p.hostname or "").lower().rstrip("."), p.port
    (host_a, port_a), (host_b, port_b) = parts(url_a), parts(url_b)
    if not host_a or not host_b:
        return False
    if _is_ip_or_local(host_a) or _is_ip_or_local(host_b):
        return host_a == host_b and port_a == port_b
    return registrable_domain(host_a) == registrable_domain(host_b)


def _days_since(iso: str) -> int:
    when = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - when).days


def _earliest(dates: list[str]) -> str | None:
    return max(dates, key=_days_since) if dates else None


def _sslmate_get(domain: str) -> httpx.Response:
    key = os.environ.get("SSLMATE_API_KEY")  # never logged
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    params = {"domain": domain, "include_subdomains": "false", "match_wildcards": "true"}
    return httpx.get(SSLMATE_URL, params=params, headers=headers, timeout=CT_TIMEOUT_S)


def _sslmate_first_seen(domain: str) -> str | None:
    """Earliest not_before (ISO) among the domain's UNEXPIRED certificates, or None if it has none."""
    global _ct_blocked_until
    if time.monotonic() < _ct_blocked_until:
        raise FetchError("SSLMate CT rate limit (waiting for Retry-After)")
    resp = _sslmate_get(domain)
    if resp.status_code == 429 or (resp.status_code == 403 and "rate" in resp.text.lower()):
        try:
            wait = float(resp.headers.get("retry-after") or 60)
        except ValueError:
            wait = 60.0
        _ct_blocked_until = time.monotonic() + min(wait, 3600)
        log.warning("SSLMate CT rate limit reached; not asking again for %.0f s", wait)
    if resp.status_code != 200:
        raise FetchError(f"SSLMate CT HTTP {resp.status_code}")
    rows = resp.json()
    return _earliest([r["not_before"] for r in rows if isinstance(r, dict) and r.get("not_before")])


def ct_first_seen(host: str) -> dict | None:
    """{"days", "exact", "source"}: days since the earliest unexpired logged certificate, or None.

    exact=False: only unexpired certificates are listed, so the site is AT LEAST that old. Cached 24 h per
    registrable domain, in memory and in SQLite (failures are not cached). Never raises.
    """
    if not host or _is_ip_or_local(host):
        return None
    domain = registrable_domain(host)
    with _ct_lock:
        hit = _ct_cache.get(domain)
        if hit and time.monotonic() - hit[0] < CT_CACHE_S:
            return hit[1]
    stored = _ct_db_get(domain)
    if stored is not None:
        with _ct_lock:
            _ct_cache[domain] = (time.monotonic(), stored)
        return stored
    fut = _ct_pool.submit(_sslmate_first_seen, domain)
    wait_futures([fut], timeout=CT_TIMEOUT_S + 0.5)
    if not fut.done():
        log.info("CT first-seen for %s: SSLMate timed out", domain)
        return None
    if fut.exception() is not None:
        log.info("CT first-seen for %s: SSLMate failed (%s)", domain, fut.exception())
        return None
    if fut.result() is None:  # no unexpired certificate logged: unknown (an http-only site, or none yet)
        return None
    result = {"days": _days_since(fut.result()), "exact": False, "source": "sslmate"}
    _ct_db_put(domain, fut.result(), False, "sslmate")
    with _ct_lock:
        _ct_cache[domain] = (time.monotonic(), result)
    return result


def clear_ct_cache() -> None:
    global _ct_blocked_until
    with _ct_lock:
        _ct_cache.clear()
        _ct_blocked_until = 0.0
    try:
        conn = _ct_db()
        try:
            conn.execute("DELETE FROM ct_cache")
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        pass


def hosted_platform(host: str) -> str | None:
    """The store-builder platform this host lives on (e.g. shop.myshopify.com -> myshopify.com)."""
    host = (host or "").lower()
    for platform in HOSTED_PLATFORMS:
        if host == platform or host.endswith("." + platform):
            return platform
    return None


def domain_age_days(host: str) -> int | None:
    """Days since the domain was registered, from RDAP.

    None if not a public domain or the registry has no data; raises FetchError if the lookup failed.
    """
    if not host or _is_ip_or_local(host):
        return None
    if host in _age_cache:
        return _age_cache[host]
    age = _rdap_age_days(host)
    if age is not None:  # don't cache failures, they may be transient
        _age_cache[host] = age
    return age


def _rdap_age_days(host: str) -> int | None:
    # Part M: only the registrable domain (Public Suffix List, private suffixes included). Never a parent of
    # it: uggsbootsale.us.com must not get us.com's age, nor grainpathlab.eu.cc eu.cc's.
    error = None
    for candidate in [registrable_domain(host)]:
        try:
            resp = safe_get(RDAP_URL + candidate)
        except FetchError as e:
            error = e
            continue
        if resp.status_code == 404:  # this registry has no record for the name: try the parent name
            continue
        if resp.status_code != 200:  # rate limit / server error: a failed lookup, not "no data" (Part L)
            error = FetchError(f"RDAP HTTP {resp.status_code} for {candidate}")
            continue
        data = json.loads(resp.content)  # a malformed answer is an error, not "unknown"
        for event in data.get("events", []):
            if event.get("eventAction") == "registration":
                registered = datetime.fromisoformat(event["eventDate"].replace("Z", "+00:00"))
                return (datetime.now(timezone.utc) - registered).days
        return None
    if error:  # no registry answered at all
        raise FetchError(f"RDAP lookup failed for {host}: {error}")
    return None


def ssl_cert_age_days(host: str, port: int = 443) -> int | None:
    """Days since the site's TLS certificate was issued.

    None for local/IP hosts; raises on connection, handshake or certificate errors.
    """
    if not host or _is_ip_or_local(host):
        return None
    ip = resolve_safe(host, port)
    ctx = ssl.create_default_context()
    with socket.create_connection((ip, port), timeout=TIMEOUT) as sock:
        with ctx.wrap_socket(sock, server_hostname=host) as tls:
            cert = tls.getpeercert()
    issued = ssl.cert_time_to_seconds(cert["notBefore"])
    return int((time.time() - issued) // 86400)


COMMERCE_WORDS = {
    "shop", "shops", "store", "stores", "deals", "deal", "outlet", "outlets", "official", "sale", "sales",
    "mart", "online", "direct", "hub", "co", "market", "discount", "discounts", "express", "club", "buy",
}


def _glued_commerce(token: str, brand: str) -> bool:
    """token is brand + commerce word, or commerce word + brand, with nothing in between."""
    if token == brand:
        return False
    if token.startswith(brand) and token[len(brand):] in COMMERCE_WORDS:
        return True
    return token.endswith(brand) and token[: -len(brand)] in COMMERCE_WORDS


def lookalike_brand(host: str) -> str | None:
    """Brand whose name the domain imitates, e.g. amaz0n-deals.com -> 'amazon'."""
    if not host or _is_ip_or_local(host):
        return None
    host = host.lower()
    labels = [l for l in host.split(".")[:-1] if l != "www"]  # drop TLD and www
    tokens = set()
    for label in labels:
        words = re.split(r"[-_]", label)
        tokens.add("".join(words))
        tokens.update(words)
        tokens.update(a + b for a, b in zip(words, words[1:]))  # best-buy-outlet -> bestbuy
    tokens = {t for t in tokens if len(t) >= 3}

    # Benchmark mode adds fictional famous brands (benchmark_brands() is empty otherwise).
    for brand, official in {**BRANDS, **benchmark_brands()}.items():
        if any(host == d or host.endswith("." + d) for d in official):
            continue  # the brand's own site
        if any(fuzz.ratio(brand, t) >= LOOKALIKE_THRESHOLD for t in tokens):
            return brand
        # A brand glued straight onto a commerce word ("veltrixshop", "zephyradeals", "shopveltrix"):
        # fuzzy ratio misses these because the extra word dilutes it. The leftover part must be a
        # commerce word, so ordinary words that merely contain a brand ("pineapple", "targetedsales")
        # don't fire. Only brands of 5+ characters.
        if len(brand) >= 5 and any(_glued_commerce(t, brand) for t in tokens):
            return brand
    return None

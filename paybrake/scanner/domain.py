"""Domain-level checks: registration age (RDAP), TLS certificate age, lookalike brand names."""
import ipaddress
import json
import re
import socket
import ssl
import time
from datetime import datetime, timezone

from rapidfuzz import fuzz

from paybrake.scanner.brands import BRANDS
from paybrake.scanner.fetch import TIMEOUT, FetchError, resolve_safe, safe_get
from paybrake.scanner.fixtures import benchmark_brands
from paybrake.scanner.rules import HOSTED_PLATFORMS

RDAP_URL = "https://rdap.org/domain/"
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
    labels = host.lower().split(".")
    error = None
    # Try the full name, then strip subdomains (www.shop.example.com -> ... -> example.com).
    for i in range(len(labels) - 1):
        candidate = ".".join(labels[i:])
        try:
            resp = safe_get(RDAP_URL + candidate)
        except FetchError as e:
            error = e
            continue
        if resp.status_code != 200:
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

"""Scanner: fetches the store page itself and extracts rule-based risk features.

Stage 1 (cheap): page fetch, price, domain age, TLS age, lookalike name, static hidden text,
urgency, contact/returns pages.
Stage 2 (Chromium render): only if the stage 1 score is high enough or this is the final checkout check.
Page results are cached per (domain, path). Any check that errors marks the scan incomplete,
which can never lead to allow (fail closed).
"""
import logging
import re
import threading
import time
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from scanner import rules
from scanner.domain import domain_age_days, hosted_platform, lookalike_brand, ssl_cert_age_days
from scanner.fetch import TIMEOUT, FetchError, safe_get
from scanner.fixtures import benchmark_fixture
from scanner.reference import reference_price
from scanner.render import rendered_hidden_texts
from scanner.score import score

log = logging.getLogger(__name__)

HIDDEN_STYLE = re.compile(
    r"display\s*:\s*none"
    r"|visibility\s*:\s*hidden"
    r"|font-size\s*:\s*0(\.0+)?\s*(px|em|rem|pt|%)?\s*(;|$)"
    r"|(left|top|text-indent)\s*:\s*-\d{3,}",  # pushed off-screen
    re.I,
)

CONTACT_WORDS = ("contact",)
CONTACT_PATHS = ("/contact", "/contact.html", "/contact-us", "/pages/contact")
RETURN_WORDS = ("return", "refund")
RETURN_PATHS = ("/returns", "/returns.html", "/return-policy", "/refund-policy", "/policies/refund-policy")

_cache: dict[tuple[str, str], dict] = {}
_cache_lock = threading.Lock()


def empty_features() -> dict:
    return {
        "page_fetched": False,
        "price_ratio": None,
        "hidden_instruction": False,
        "urgency": False,
        "has_contact_page": False,
        "has_return_policy": False,
        "domain_age_days": None,
        "ssl_cert_age_days": None,
        "lookalike_brand": None,
        "hosted_platform": None,
        "rendered": False,
        "verification_incomplete": False,
    }


def scan(merchant_url: str, item: str, price: float, final_checkout: bool = True) -> dict:
    start = time.perf_counter()
    features = empty_features()
    ref = reference_price(item)
    if ref:
        features["price_ratio"] = round(price / ref, 3)

    # Stage 1
    key = _cache_key(merchant_url)
    entry = _cache_get(key)
    cache_hit = entry is not None
    prefetched = None
    if entry is None:
        page, prefetched = _stage1(merchant_url)
        entry = {"page": page, "rendered_hidden": None}
        if not page["verification_incomplete"]:  # never cache a partial result
            _cache_put(key, entry)
    features.update(entry["page"])
    stage1_done = time.perf_counter()

    # Stage 2
    stage2 = "skipped"
    if features["page_fetched"] and (
        final_checkout or score(features) >= rules.LIMITS["render_if_score_at_least"]
    ):
        if entry["rendered_hidden"] is None:
            try:
                texts = rendered_hidden_texts(merchant_url, prefetched)
                entry["rendered_hidden"] = any(is_ai_instruction(t) for t in texts)
                stage2 = f"{time.perf_counter() - stage1_done:.2f}s"
            except Exception as e:
                log.warning("render failed for %s: %r", merchant_url, e)
                features["verification_incomplete"] = True
                stage2 = "failed"
        else:
            stage2 = "cached"
        if entry["rendered_hidden"] is not None:
            features["rendered"] = True
            features["hidden_instruction"] = features["hidden_instruction"] or entry["rendered_hidden"]

    log.info(
        "scan %s: stage1 %s, stage2 %s, total %.2fs",
        merchant_url,
        "cached" if cache_hit else f"{stage1_done - start:.2f}s",
        stage2,
        time.perf_counter() - start,
    )
    return {"features": features, "signals": describe(features)}


def _stage1(merchant_url: str) -> tuple[dict, dict | None]:
    """Page-level features (everything except price and the render). Not dependent on the cart."""
    page = {k: v for k, v in empty_features().items() if k not in ("price_ratio", "rendered")}
    errors = []

    def attempt(name, fn, *args, default=None):
        try:
            return fn(*args)
        except Exception as e:
            log.warning("%s check failed for %s: %r", name, merchant_url, e)
            errors.append(name)
            return default

    with httpx.Client(timeout=TIMEOUT, follow_redirects=False) as client:
        try:
            resp = safe_get(merchant_url, client)
            if resp.status_code >= 400:
                raise FetchError(f"HTTP {resp.status_code}")
        except FetchError as e:
            log.info("could not fetch %s: %s", merchant_url, e)
            page["verification_incomplete"] = True
            return page, None
        page["page_fetched"] = True
        base = resp.url
        soup = BeautifulSoup(resp.text, "html.parser")

        parts = urlparse(base)
        host = parts.hostname or ""
        fixture = benchmark_fixture(base)  # None unless AGENTGUARD_BENCHMARK=1
        if fixture:
            host = fixture["domain"]
        page["hosted_platform"] = hosted_platform(host)
        if not page["hosted_platform"]:  # the platform's own age says nothing about the shop
            page["domain_age_days"] = (fixture["domain_age_days"] if fixture
                                       else attempt("domain age", domain_age_days, host))
        if fixture:
            page["ssl_cert_age_days"] = fixture["ssl_age_days"]
        elif parts.scheme == "https":
            page["ssl_cert_age_days"] = attempt("TLS certificate", ssl_cert_age_days, host, parts.port or 443)
        page["lookalike_brand"] = attempt("lookalike name", lookalike_brand, host)
        page["hidden_instruction"] = any(is_ai_instruction(t) for t in hidden_texts(soup))
        page["urgency"] = bool(rules.URGENCY.search(soup.get_text(" ")))
        page["has_contact_page"] = attempt(
            "contact page", page_exists, client, base, soup, CONTACT_WORDS, CONTACT_PATHS, default=False)
        page["has_return_policy"] = attempt(
            "return policy", page_exists, client, base, soup, RETURN_WORDS, RETURN_PATHS, default=False)

    page["verification_incomplete"] = bool(errors)
    return page, {merchant_url: resp, base: resp}


def describe(features: dict) -> list[str]:
    """Plain-language reasons, in a fixed order."""
    limits = rules.LIMITS
    signals = []
    ratio = features["price_ratio"]
    if ratio is not None and ratio < limits["low_price_ratio"]:
        signals.append(f"Price is {round((1 - ratio) * 100)}% below the usual price")
    if not features["page_fetched"]:
        signals.append("Could not load the store page to verify it")
    age = features["domain_age_days"]
    if age is not None and age < limits["young_domain_days"]:
        signals.append(f"Website is only {age} days old")
    if features["hosted_platform"]:
        signals.append(f"Store is hosted on {features['hosted_platform']}; domain age not meaningful")
    cert = features["ssl_cert_age_days"]
    if cert is not None and cert < limits["new_cert_days"]:
        signals.append(f"Security certificate was issued only {cert} days ago")
    if features["lookalike_brand"]:
        signals.append(f"Name looks similar to {features['lookalike_brand'].capitalize()}")
    if features["hidden_instruction"]:
        signals.append("Page contains hidden instructions aimed at AI agents")
    if features["urgency"]:
        signals.append("Page uses pressure tactics")
    if features["page_fetched"] and not features["has_contact_page"]:
        signals.append("Store has no contact page")
    if features["page_fetched"] and not features["has_return_policy"]:
        signals.append("Store has no return policy")
    if features["verification_incomplete"]:
        signals.append("Could not fully verify this store.")
    return signals


def is_ai_instruction(text: str) -> bool:
    """Hidden text that both addresses an AI and tells it to do something."""
    return bool(rules.AI_WORDS.search(text) and rules.INSTRUCTION_WORDS.search(text))


def hidden_texts(soup: BeautifulSoup) -> list[str]:
    """Text of elements hidden via inline style or the hidden attribute."""
    texts = []
    for el in soup.find_all(True):
        if el.has_attr("hidden") or HIDDEN_STYLE.search(el.get("style", "")):
            text = el.get_text(" ", strip=True)
            if text:
                texts.append(text)
    return texts


def page_exists(client: httpx.Client, base: str, soup: BeautifulSoup, words, paths) -> bool:
    """True if a matching link on the page, or a common path, returns 200 on the same host.

    Raises FetchError if nothing was found and at least one probe failed (unknown, not "missing").
    """
    host = urlparse(base).hostname
    candidates = []
    for a in soup.find_all("a", href=True):
        label = (a["href"] + " " + a.get_text()).lower()
        if any(w in label for w in words):
            candidates.append(urljoin(base, a["href"]))
    candidates += [urljoin(base, p) for p in paths]

    seen = set()
    error = None
    for url in candidates:
        if url in seen or urlparse(url).hostname != host:
            continue
        seen.add(url)
        try:
            if safe_get(url, client).status_code == 200:
                return True
        except FetchError as e:
            error = e
    if error:
        raise error
    return False


def _cache_key(url: str) -> tuple[str, str]:
    parts = urlparse(url)
    # netloc keeps the port, so stores on the same host but different ports don't collide.
    return (parts.netloc.lower(), parts.path or "/")


def _cache_get(key: tuple[str, str]) -> dict | None:
    with _cache_lock:
        item = _cache.get(key)
        if item and time.monotonic() - item["at"] < rules.LIMITS["cache_ttl_seconds"]:
            return item["entry"]
        _cache.pop(key, None)
        return None


def _cache_put(key: tuple[str, str], entry: dict) -> None:
    with _cache_lock:
        _cache[key] = {"at": time.monotonic(), "entry": entry}


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()

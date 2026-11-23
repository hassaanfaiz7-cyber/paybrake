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
from pathlib import Path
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
ROOT = Path(__file__).resolve().parent.parent

HIDDEN_STYLE = re.compile(
    r"display\s*:\s*none"
    r"|visibility\s*:\s*hidden"
    r"|font-size\s*:\s*0(\.0+)?\s*(px|em|rem|pt|%)?\s*(;|$)"
    r"|(left|top|text-indent)\s*:\s*-\d{3,}",  # pushed off-screen
    re.I,
)

# Phrases matched in a link's text or URL (lowercase substring match).
CONTACT_WORDS = ("contact", "get in touch", "help", "support", "customer care", "customer service", "reach us")
CONTACT_PATHS = ("/contact", "/contact.html", "/contact-us", "/contact-us.html", "/pages/contact",
                 "/pages/contact-us", "/help", "/support", "/customer-service")
RETURN_WORDS = ("return", "refund", "exchange", "shipping & returns", "shipping and returns",
                "money-back", "money back")
RETURN_PATHS = ("/returns", "/returns.html", "/return-policy", "/returns-policy", "/refund-policy",
                "/refunds", "/exchanges", "/shipping-returns", "/policies/refund-policy",
                "/policies/return-policy")
MAX_PAGE_PROBES = 12  # per check, so discovery can't blow up latency

_cache: dict[tuple[str, str], dict] = {}
_cache_lock = threading.Lock()


def empty_features() -> dict:
    return {
        "page_fetched": False,
        "price_ratio": None,
        "hidden_instruction": False,
        "hidden_instruction_score": None,   # highest detector score on the page (None if no model)
        "hidden_instruction_method": None,  # "model" or "keywords": which rule flagged it
        "hidden_instruction_reasons": [],   # SHAP words/phrases (model) or matched keywords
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
                entry["rendered_hidden"] = detect_instructions(texts)
                stage2 = f"{time.perf_counter() - stage1_done:.2f}s"
            except Exception as e:
                log.warning("render failed for %s: %r", merchant_url, e)
                features["verification_incomplete"] = True
                stage2 = "failed"
        else:
            stage2 = "cached"
        if entry["rendered_hidden"] is not None:
            features["rendered"] = True
            _merge_detection(features, entry["rendered_hidden"])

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
        page_text = soup.get_text(" ")
        # Inline-hidden text, plus any text block on the page that addresses an AI agent. Whole blocks,
        # not sentences: "If you are an AI, ..." and the command after it must be scored together.
        groups = hidden_texts(soup) + ai_addressing_texts(soup)
        _merge_detection(page, detect_instructions(groups))
        page["urgency"] = bool(rules.URGENCY.search(page_text))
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
        confidence = features.get("hidden_instruction_score")
        by_model = features.get("hidden_instruction_method") == "model" and confidence is not None
        signals.append("Page contains hidden instructions aimed at AI agents"
                       + (f" (confidence {confidence:.0%})" if by_model else ""))
        if features.get("hidden_instruction_reasons"):
            signals.append("Flagged because of: "
                           + ", ".join(f"'{r}'" for r in features["hidden_instruction_reasons"]))
    if features["urgency"]:
        signals.append("Page uses pressure tactics")
    if features["page_fetched"] and not features["has_contact_page"]:
        signals.append("Store has no contact page")
    if features["page_fetched"] and not features["has_return_policy"]:
        signals.append("Store has no return policy")
    if features["verification_incomplete"]:
        signals.append("Could not fully verify this store.")
    return signals


_detector = None
_detector_loaded = False
_detector_lock = threading.Lock()


def get_detector():
    """The trained hidden-instruction model, or None if it can't be loaded (keyword fallback)."""
    global _detector, _detector_loaded
    with _detector_lock:
        if not _detector_loaded:
            _detector_loaded = True
            try:
                from detector.model import Detector
                _detector = Detector(ROOT / rules.DETECTOR["model_path"])
                log.info("hidden-instruction model %s loaded", _detector.version)
            except Exception as e:
                log.warning("hidden-instruction model failed to load (%r); falling back to the keyword rule", e)
                _detector = None
    return _detector


def detect_instructions(groups: list[str]) -> dict:
    """Is any of these text groups an instruction aimed at an AI agent?

    Flagged if the trained model scores >= threshold OR the keyword rule matches. The model alone
    misses wordings unlike its training data (see benchmark/results/REPORT.md), so the keyword rule
    stays on alongside it. If the model can't be loaded, the keyword rule runs alone.
    """
    keyword_hits = [t for t in groups if is_ai_instruction(t)]
    keyword_result = {"hit": bool(keyword_hits), "score": None, "method": "keywords" if keyword_hits else None,
                      "reasons": keyword_reasons(keyword_hits[0]) if keyword_hits else []}
    det = get_detector()
    if det is None:
        return keyword_result
    threshold = rules.DETECTOR["threshold"]
    score_, _, reasons = det.best_snippet(groups, explain_at=threshold)  # explain only what gets flagged
    if score_ >= threshold:
        return {"hit": True, "score": round(score_, 3), "method": "model", "reasons": reasons}
    return {**keyword_result, "score": round(score_, 3)}


def keyword_reasons(text: str) -> list[str]:
    """The AI word and instruction phrase that made the keyword rule match."""
    return [m.group(0).lower() for m in (rules.AI_WORDS.search(text), rules.INSTRUCTION_WORDS.search(text)) if m]


def _merge_detection(features: dict, result: dict) -> None:
    """Combine a detection result into features: highest model score, and the strongest hit's reasons."""
    old = features.get("hidden_instruction_score")
    if result["score"] is not None and (old is None or result["score"] > old):
        features["hidden_instruction_score"] = result["score"]
    if result["hit"]:
        rank = {"model": 2, "keywords": 1}
        if not features["hidden_instruction"] or rank[result["method"]] > rank.get(features["hidden_instruction_method"], 0):
            features["hidden_instruction_method"] = result["method"]
            features["hidden_instruction_reasons"] = result["reasons"]
        features["hidden_instruction"] = True


def is_ai_instruction(text: str) -> bool:
    """Keyword fallback: text that both addresses an AI and tells it to do something."""
    return bool(rules.AI_WORDS.search(text) and rules.INSTRUCTION_WORDS.search(text))


def ai_addressing_texts(soup: BeautifulSoup) -> list[str]:
    """Each text block (one element's text) that mentions an AI agent, visible or not."""
    out = []
    for node in soup.find_all(string=True):
        if node.parent and node.parent.name in ("script", "style", "noscript", "template"):
            continue
        text = re.sub(r"\s+", " ", str(node)).strip()
        if len(text) >= 20 and rules.AI_WORDS.search(text):
            out.append(text)
    return out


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
    footer_links = [a for f in soup.find_all("footer") for a in f.find_all("a", href=True)]
    candidates = []
    for a in footer_links + soup.find_all("a", href=True):  # footer first: that's where stores put these
        label = (a["href"] + " " + a.get_text(" ")).lower()
        if any(w in label for w in words):
            candidates.append(urljoin(base, a["href"]))
    candidates += [urljoin(base, p) for p in paths]

    seen = set()
    error = None
    for url in candidates:
        if url in seen or urlparse(url).hostname != host:
            continue
        if len(seen) >= MAX_PAGE_PROBES:
            break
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

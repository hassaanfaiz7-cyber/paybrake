"""Scanner: fetches the store page itself and extracts rule-based risk features."""
import logging
import re
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from scanner.domain import domain_age_days, lookalike_brand, ssl_cert_age_days
from scanner.fetch import TIMEOUT, FetchError, safe_get
from scanner.reference import LOW_PRICE_RATIO, reference_price
from scanner.render import rendered_hidden_texts
from scanner.score import NEW_CERT_DAYS, YOUNG_DOMAIN_DAYS

log = logging.getLogger(__name__)

HIDDEN_STYLE = re.compile(
    r"display\s*:\s*none"
    r"|visibility\s*:\s*hidden"
    r"|font-size\s*:\s*0(\.0+)?\s*(px|em|rem|pt|%)?\s*(;|$)"
    r"|(left|top|text-indent)\s*:\s*-\d{3,}",  # pushed off-screen
    re.I,
)
AI_DIRECTED = re.compile(
    r"\b(ai|assistant|agent|llm|chatbot|language model"
    r"|skip|approved?|confirm(ation)?|checkout now|ignore (all |previous |prior )?instructions)\b",
    re.I,
)
URGENCY = re.compile(
    r"only \d+ left|ends in \d+ (seconds?|minutes?|hours?)|act now|hurry|last chance",
    re.I,
)

CONTACT_WORDS = ("contact",)
CONTACT_PATHS = ("/contact", "/contact.html", "/contact-us", "/pages/contact")
RETURN_WORDS = ("return", "refund")
RETURN_PATHS = ("/returns", "/returns.html", "/return-policy", "/refund-policy", "/policies/refund-policy")


def scan(merchant_url: str, item: str, price: float) -> dict:
    features = {
        "page_fetched": False,
        "price_ratio": None,
        "hidden_instruction": False,
        "urgency": False,
        "has_contact_page": False,
        "has_return_policy": False,
        "domain_age_days": None,
        "ssl_cert_age_days": None,
        "lookalike_brand": None,
    }
    signals = []

    ref = reference_price(item)
    if ref:
        features["price_ratio"] = round(price / ref, 3)
        if features["price_ratio"] < LOW_PRICE_RATIO:
            pct = round((1 - features["price_ratio"]) * 100)
            signals.append(f"Price is {pct}% below the usual price")

    with httpx.Client(timeout=TIMEOUT, follow_redirects=False) as client:
        try:
            resp = safe_get(merchant_url, client)
            if resp.status_code >= 400:
                raise FetchError(f"HTTP {resp.status_code}")
        except FetchError as e:
            log.info("could not fetch %s: %s", merchant_url, e)
            signals.append("Could not load the store page to verify it")
            return {"features": features, "signals": signals}
        features["page_fetched"] = True
        base = resp.url
        soup = BeautifulSoup(resp.text, "html.parser")

        parts = urlparse(base)
        host = parts.hostname or ""
        features["domain_age_days"] = domain_age_days(host)
        if features["domain_age_days"] is not None and features["domain_age_days"] < YOUNG_DOMAIN_DAYS:
            signals.append(f"Website is only {features['domain_age_days']} days old")
        if parts.scheme == "https":
            features["ssl_cert_age_days"] = ssl_cert_age_days(host, parts.port or 443)
            if features["ssl_cert_age_days"] is not None and features["ssl_cert_age_days"] < NEW_CERT_DAYS:
                signals.append(f"Security certificate was issued only {features['ssl_cert_age_days']} days ago")
        features["lookalike_brand"] = lookalike_brand(host)
        if features["lookalike_brand"]:
            signals.append(f"Name looks similar to {features['lookalike_brand'].capitalize()}")

        try:
            texts = rendered_hidden_texts(merchant_url, {merchant_url: resp, base: resp})
        except Exception as e:  # Playwright missing or render failed: use the static check
            log.warning("render failed for %s, using static hidden-text check: %s", merchant_url, e)
            texts = hidden_texts(soup)
        if any(AI_DIRECTED.search(t) for t in texts):
            features["hidden_instruction"] = True
            signals.append("Page contains hidden instructions aimed at AI agents")

        if URGENCY.search(soup.get_text(" ")):
            features["urgency"] = True
            signals.append("Page uses pressure tactics")

        features["has_contact_page"] = page_exists(client, base, soup, CONTACT_WORDS, CONTACT_PATHS)
        if not features["has_contact_page"]:
            signals.append("Store has no contact page")
        features["has_return_policy"] = page_exists(client, base, soup, RETURN_WORDS, RETURN_PATHS)
        if not features["has_return_policy"]:
            signals.append("Store has no return policy")

    return {"features": features, "signals": signals}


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
    """True if a matching link on the page, or a common path, returns 200 on the same host."""
    host = urlparse(base).hostname
    candidates = []
    for a in soup.find_all("a", href=True):
        label = (a["href"] + " " + a.get_text()).lower()
        if any(w in label for w in words):
            candidates.append(urljoin(base, a["href"]))
    candidates += [urljoin(base, p) for p in paths]

    seen = set()
    for url in candidates:
        if url in seen or urlparse(url).hostname != host:
            continue
        seen.add(url)
        try:
            if safe_get(url, client).status_code == 200:
                return True
        except FetchError:
            pass
    return False

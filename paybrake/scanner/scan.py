"""Scanner: fetches the store page itself and extracts rule-based risk features.

Stage 1 (cheap): page fetch, price, domain age, TLS age, lookalike name, static hidden text,
urgency, contact/returns pages.
Stage 2 (Chromium render): only if the stage 1 score is high enough or this is the final checkout check.
Render fallback (Part L): if the cheap fetch is refused (403/406/429/503, TLS or HTTP/2 errors, too large),
the page is rendered right away and the stage 1 features are read from the rendered DOM. A challenge page
(bot wall / captcha) is never treated as the store: it stays unverified (step_up), with an honest reason.
Page results are cached per (domain, path). Any check that errors marks the scan incomplete,
which can never lead to allow (fail closed).
"""
import json
import logging
import re
import threading
import time
from bisect import bisect_left
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from functools import lru_cache
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from paybrake.detector import hidden_text, llm_judge
from paybrake.scanner import currency, rules
from paybrake.scanner.domain import (ct_first_seen, domain_age_days, hosted_platform, lookalike_brand,
                                     same_site, ssl_cert_age_days)
from paybrake.scanner.evidence import PageEvidence, parse_evidence
from paybrake.scanner.fetch import FetchError, new_client, safe_get
from paybrake.scanner.fixtures import benchmark_fixture
from paybrake.scanner.merchant import imprint_link, merchant_features
from paybrake.scanner.reference import reference_price
from paybrake.scanner.render import challenge_in_text, evidence_too_thin, render_page
from paybrake.scanner.score import cert_counts, score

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
# Stage 1 fetch failures a real browser may get past (bot protection, odd TLS/HTTP stacks, big pages).
# Also a read timeout (connected, then no answer: a common bot-protection tarpit, e.g. Best Buy).
# Not DNS failures, SSRF refusals or connect timeouts: the render can't fix those, it would only add latency.
RENDER_FALLBACK_STATUS = {401, 403, 406, 429, 503}
RENDER_FALLBACK_KINDS = {"transport", "too_large", "read_timeout"}
BOT_WALL_REASON = "This store blocks automated checks, so it couldn't be verified."
# Per-check fields (depend on the cart, not the page): never stored in or taken from the page cache.
CART_FIELDS = ("price_ratio", "other_offers_used", "other_offers_median", "other_offers_ratio", "price_below_others", "currency", "price_usd", "currency_unconverted", "price_market_unsupported",
               "rendered", "page_evidence_ignored")

_cache: dict[tuple[str, str], dict] = {}
_cache_lock = threading.Lock()
# Part L: domain-level results (site age, certificate, contact/returns pages) cached per host, 12 h.
_domain_cache: dict[tuple, tuple[float, object]] = {}
# Stage 1 runs its network work in parallel. Two pools so a task never waits on its own pool.
_tasks = ThreadPoolExecutor(max_workers=32, thread_name_prefix="scan-task")
_leaf = ThreadPoolExecutor(max_workers=64, thread_name_prefix="scan-io")
EARLY_RETURN = True  # stop after stage 1 when its score already reaches block_at (tests may switch it off)
RENDER_WAIT_S = 16  # longest wait for a render started earlier (the render itself times out first)
PROBE_BATCH = 4     # contact/returns probes in flight at once, per page type (polite to the store)


def empty_features() -> dict:
    return {
        "page_fetched": False,
        "price_ratio": None,
        "currency": "USD",                  # Part L: the cart's currency (ISO code)
        "price_usd": None,                  # the cart price converted to USD for the price-ratio check
        "currency_unconverted": False,      # no exchange rate: the price-ratio check was skipped
        "price_market_unsupported": False,  # no reference prices for this currency's market: check skipped
        "other_offers_used": 0,             # Part M: other stores' offers the price was compared with (0 = none)
        "other_offers_median": None,        # ...their median price, in the cart's currency
        "other_offers_ratio": None,         # cart price / that median
        "price_below_others": False,        # ratio under other_offers_ratio (replaces the reference-price check)
        "hidden_instruction": False,
        "hidden_instruction_score": None,   # highest detector score on the page (None if no model)
        "hidden_instruction_method": None,  # "model" or "keywords" (fallback): which rule flagged it
        "hidden_instruction_reasons": [],   # SHAP words/phrases (model) or matched keywords
        "llm_judge_injection": False,       # LLM judge flagged hidden text (alone: step_up only)
        "llm_judge_confidence": None,
        "llm_judge_reason": None,
        "llm_judge_status": "not needed",   # ok / error / unavailable / not needed
        "llm_judge_snippet": None,          # the hidden text the judge flagged
        "llm_judge_calls": 0,               # Groq requests for this check (one per page, plus a retry)
        "llm_judge_retries": 0,
        "llm_judge_cache_hits": 0,          # snippets answered from the persistent cache
        "llm_judge_stale_hits": 0,          # ...of which from an older run (any model/prompt), after a failure
        "llm_judge_errors": 0,              # snippets sent without a valid verdict
        "llm_judge_confirm_calls": 0,       # Part M: second calls made to confirm a flag
        "llm_judge_disagreements": 0,       # ...flags the second call didn't confirm (not flagged)
        "llm_judge_ms": 0.0,                # time spent waiting for the judge in this check
        "hidden_text_unverified": False,    # a snippet sent to the judge got no verdict: step_up floor
        "urgency": False,
        "has_contact_page": False,
        "has_return_policy": False,
        "domain_age_days": None,            # site age: RDAP registration, else CT first-seen (Part L)
        "domain_age_source": None,          # "rdap" / "ct" / None
        "ct_first_seen_days": None,         # days since the earliest certificate logged for the domain
        "ct_first_seen_exact": None,        # False: only unexpired certs seen (Cert Spotter), a lower bound
        "site_age_unknown": False,          # neither RDAP nor CT gave an age (a visible reason, no points)
        "ssl_cert_age_days": None,
        "lookalike_brand": None,
        "hosted_platform": None,
        "rendered": False,
        "fetch_mode": None,                 # "direct" (cheap fetch) / "render" (Part L fallback) / None
        "bot_wall": False,                  # the page (or its render) was a challenge / bot wall
        # Part M step 3: merchant-legitimacy signals (None/[] = unknown)
        "payment_methods": [],              # payment methods the page mentions (text, link texts, logo labels)
        "payment_prepay_only": False,       # bank transfer / prepayment only, no card or buyer-protected method
        "payment_exotic_only": False,       # crypto-only or gift-card-only
        "eu_shop": False,                   # EU domain or German-language page: imprint expected
        "imprint_required": False,          # German-language or .de/.at/.ch: a missing Impressum is a signal
        "imprint_found": None,              # EU shops: an Impressum / imprint link (or inline imprint)
        "company_id_found": None,           # ...with a company register entry or VAT ID (None = imprint unread)
        "company_freemail_only": False,     # presents as a company (GmbH, Ltd...) but only free-mail addresses
        "company_mobile_only": False,       # ...or only mobile phone numbers
        "page_evidence_used": False,        # Part M: page features came from the agent's own browser page
        "page_evidence_ignored": None,      # ...or why the agent's page evidence was ignored (fallback used)
        "verification_incomplete": False,
    }


def scan(merchant_url: str, item: str, price: float, final_checkout: bool = True,
         deadline: float | None = None, currency_code: str = "USD", page_evidence=None,
         other_offers: list[dict] | None = None) -> dict:
    """deadline: time.monotonic() by which the check must answer (the server's 20 s deadline).
    currency_code: the cart price's currency; converted to USD for the price-ratio check (Part L).
    page_evidence (Part M): what the agent's own browser page shows (paybrake.collect_evidence). If valid and
    on the same site, it replaces the server's page fetch and render; otherwise the normal path runs.
    other_offers (Part M): [{"url", "price", "currency"}] the agent saw for the same item elsewhere; with enough of
    them the price is compared with their median instead of the reference prices.

    Returns {"features", "signals", "load_error"}. load_error is the FetchError or BotWall that kept the server from
    seeing the store, else None. It isn't a feature: it's not scored, logged or sent to the client."""
    start = time.perf_counter()
    features = empty_features()
    features["currency"] = currency.normalize(currency_code)
    compared = compare_offers(features, merchant_url, price, other_offers)
    ref = None if compared else reference_price(item)
    if ref:
        usd = currency.to_usd(price, features["currency"])
        if usd is None:  # skip ONLY the price-ratio check, with a reason; no other effect
            features["currency_unconverted"] = True
        elif not currency.comparable(features["currency"]):
            features["price_market_unsupported"] = True  # US reference prices don't fit this market (e.g. PKR)
        else:
            features["price_usd"] = round(usd, 2)
            features["price_ratio"] = round(usd / ref, 3)

    evidence, problem = parse_evidence(page_evidence)
    if evidence is not None and not same_site(evidence.final_url, merchant_url):
        problem = f"different site ({urlparse(evidence.final_url).hostname})"
        evidence = None
    if problem:
        log.info("scan %s: page evidence ignored: %s", merchant_url, problem)
        features["page_evidence_ignored"] = problem
    if evidence is not None:
        return _scan_evidence(features, merchant_url, evidence, deadline, start)

    # Stage 1 (at final checkout the render starts at the same time, Part L)
    key = _cache_key(merchant_url)
    entry = _cache_get(key)
    load_error = None
    cache_hit = entry is not None
    prefetched = None
    render_future = None
    if entry is None:
        if final_checkout:
            render_future = _tasks.submit(render_page, merchant_url)
        page, prefetched, groups, rendered = _stage1(merchant_url, render_future)
        load_error = page.pop("load_error", None)
        entry = {"page": page, "groups": groups, "rendered_groups": rendered}
        if not page["verification_incomplete"]:  # never cache a partial result
            _cache_put(key, entry)
    features.update(entry["page"])
    judge_groups = list(entry["groups"])  # judged once per check, after both stages
    stage1_done = time.perf_counter()

    # Return early: stage 1 alone already crosses block_at, so the render and the judge can't change it.
    if EARLY_RETURN and score(features) >= rules.THRESHOLDS["block_at"]:
        log.info("scan %s: stage1 score already >= block_at, returning early in %.2fs",
                 merchant_url, time.perf_counter() - start)
        return {"features": features, "signals": describe(features), "load_error": load_error}

    # Stage 2
    stage2 = "skipped"
    if features["page_fetched"] and (
        final_checkout or score(features) >= rules.LIMITS["render_if_score_at_least"]
    ):
        rendered = entry["rendered_groups"]
        if rendered is None:
            try:
                rendered = _stage2_groups(merchant_url, render_future, prefetched)
                entry["rendered_groups"] = rendered
                stage2 = f"{time.perf_counter() - stage1_done:.2f}s after stage 1"
            except Exception as e:
                log.warning("render failed for %s: %r", merchant_url, e)
                features["verification_incomplete"] = True
                # Our fetch got the page, but the render was walled (scripts on the page detect headless Chrome):
                # hidden text stays unverified (step_up), with the honest reason.
                features["bot_wall"] = isinstance(e, BotWall)
                load_error = e if isinstance(e, BotWall) else None
                stage2 = "failed"
        else:
            stage2 = "cached" if cache_hit else "from fallback"
        if rendered is not None:
            features["rendered"] = True
            _merge_detection(features, detect_instructions([g["text"] for g in rendered]))
            judge_groups += [{**g, "stage": 2} for g in rendered]

    if features["page_fetched"]:
        # ONE judge request for the whole page; on a rate limit it may wait, but never past the check deadline.
        judge_page(features, judge_groups, urlparse(merchant_url).hostname,
                   None if deadline is None else deadline - 1.0)

    log.info(
        "scan %s: stage1 %s, stage2 %s, total %.2fs",
        merchant_url,
        "cached" if cache_hit else f"{stage1_done - start:.2f}s",
        stage2,
        time.perf_counter() - start,
    )
    return {"features": features, "signals": describe(features), "load_error": load_error}


def compare_offers(features: dict, merchant_url: str, price: float, offers: list[dict] | None) -> bool:
    """Price vs the median of the other stores the agent looked at (any product, any currency).

    Offers on the same site, without a positive price, or whose currency can't be converted are skipped. Needs
    at least other_offers_min usable offers; returns True if the comparison was made (the reference-price check
    is then skipped)."""
    if not offers:
        return False
    cart_cur = features["currency"]
    values = []
    for offer in offers:
        try:
            url, amount = str(offer["url"]), float(offer["price"])
            cur = currency.normalize(offer.get("currency") or cart_cur)
        except (KeyError, TypeError, ValueError):
            continue
        if amount <= 0 or same_site(url, merchant_url):
            continue
        if cur != cart_cur:
            usd, one = currency.to_usd(amount, cur), currency.to_usd(1.0, cart_cur)
            if not usd or not one:
                continue
            amount = usd / one
        values.append(amount)
    if len(values) < int(rules.LIMITS.get("other_offers_min", 2)):
        return False
    values.sort()
    mid = len(values) // 2
    median = values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2
    ratio = price / median
    features.update(other_offers_used=len(values), other_offers_median=round(median, 2),
                    other_offers_ratio=round(ratio, 3),
                    price_below_others=ratio < float(rules.LIMITS.get("other_offers_ratio", 0.5)))
    return True


def _scan_evidence(features: dict, merchant_url: str, evidence: PageEvidence, deadline: float | None,
                   start: float) -> dict:
    """Part M: page features from the agent's page evidence; no server fetch or render. Domain checks (site
    age, certificate) still run here. Never read from or written to the page cache: one caller's evidence
    must not decide another caller's check."""
    page, groups = _stage1_from_evidence(merchant_url, evidence)
    features.update(page)
    if features["page_fetched"]:
        features["rendered"] = True  # the agent's browser rendered it
        _merge_detection(features, detect_instructions([g["text"] for g in groups]))
        judge_page(features, groups, urlparse(evidence.final_url).hostname,
                   None if deadline is None else deadline - 1.0)
    log.info("scan %s: from the agent's page evidence, total %.2fs", merchant_url, time.perf_counter() - start)
    return {"features": features, "signals": describe(features)}


def _stage1_from_evidence(merchant_url: str, ev: PageEvidence) -> tuple[dict, list[dict]]:
    """Page features (everything except price) from page evidence, plus the text groups to inspect."""
    page = {k: v for k, v in empty_features().items() if k not in CART_FIELDS}
    page.update(fetch_mode="evidence", page_evidence_used=True)
    if challenge_in_text(ev.title, ev.visible_text):  # the agent itself is looking at a bot wall
        page.update(bot_wall=True, verification_incomplete=True)
        return page, []
    if evidence_too_thin(ev.visible_text):  # empty / error page: not verified (page_fetched stays False)
        page.update(verification_incomplete=True)
        return page, []
    page["page_fetched"] = True
    errors: list[str] = []
    parts = urlparse(ev.final_url)
    host = (parts.hostname or "").lower()
    fixture = benchmark_fixture(merchant_url)  # None unless PAYBRAKE_BENCHMARK=1
    if fixture:
        host = fixture["domain"]
        page["hosted_platform"] = hosted_platform(host)
        page["ssl_cert_age_days"] = fixture["ssl_age_days"]
        if not page["hosted_platform"]:
            page["domain_age_days"] = fixture["domain_age_days"]
    else:
        https = parts.scheme == "https"
        fields, domain_errors = _domain_checks(host, https, parts.port or (443 if https else 80))
        page.update(fields)
        errors += domain_errors
    try:
        page["lookalike_brand"] = lookalike_brand(host)
    except Exception as e:
        log.warning("lookalike name check failed for %s: %r", merchant_url, e)
        errors.append("lookalike name")

    # The same texts the server path inspects: every hidden snippet, and every visible text block that
    # mentions an AI agent (whole blocks: "If you are an AI, ..." and the command after it go together).
    hidden = [{"text": s.text, "nav": s.nav} for s in ev.hidden_snippets]
    blocks = [re.sub(r"\s+", " ", line).strip() for line in ev.visible_text.split("\n")]
    addressing = [{"text": b, "nav": False, "visible": True} for b in blocks if len(b) >= 20 and rules.AI_WORDS.search(b)]
    groups = addressing + hidden
    all_text = " ".join([ev.title, ev.visible_text] + [s.text for s in ev.hidden_snippets])
    page["urgency"] = bool(rules.URGENCY.search(all_text))
    merchant_f = _tasks.submit(merchant_signals, ev.visible_text, [(l.text, l.href) for l in ev.links],
                               list(ev.image_labels), ev.final_url, host)
    contact_f = _tasks.submit(evidence_page_exists, ev, CONTACT_WORDS, CONTACT_PATHS)
    returns_f = _tasks.submit(evidence_page_exists, ev, RETURN_WORDS, RETURN_PATHS)
    page["has_contact_page"], page["has_return_policy"] = contact_f.result(), returns_f.result()
    page.update(merchant_f.result())
    page["verification_incomplete"] = bool(errors)
    return page, groups


def merchant_signals(text: str, links: list[tuple[str, str]], labels: list[str], base: str, host: str) -> dict:
    """Merchant features (merchant.py). For EU shops the imprint page is read once per host (cached 12 h);
    if it can't be read, the company-ID check is unknown, never a signal. Never raises."""
    try:
        url = imprint_link(links, base)
        imprint_text = None
        if url and not merchant_needs_no_imprint(text, host):
            key = ("imprint", urlparse(url).netloc.lower(), url)
            imprint_text = _domain_cache_get(key)
            if imprint_text is None:
                try:
                    resp = safe_get(url)
                    if resp.status_code == 200:
                        imprint_text = BeautifulSoup(resp.text, "html.parser").get_text(" ")[:200_000]
                        _domain_cache_put(key, imprint_text)
                except FetchError as e:
                    log.info("imprint page %s not read: %s", url, e)
        return merchant_features(text, links, labels, host, imprint_text, url, imprint_text is not None)
    except Exception as e:  # a signal helper must never break the check
        log.warning("merchant signals failed for %s: %r", base, e)
        return {}


def merchant_needs_no_imprint(text: str, host: str) -> bool:
    from paybrake.scanner.merchant import is_eu_shop
    return not is_eu_shop(host, text)


def evidence_page_exists(ev: PageEvidence, words, paths) -> bool:
    """A clear link to such a page on the agent's page (same site) counts as found. Without one, the common
    paths (/contact, /pages/contact, ...) are probed like on the normal path; a refused or failed probe just
    means "not found" here (a walled store refuses them all), never an error."""
    for link in ev.links:
        label = (link.href + " " + link.text).lower()
        if any(w in label for w in words) and same_site(link.href, ev.final_url):
            return True
    host = urlparse(ev.final_url).hostname

    def probe(url):
        try:
            return safe_get(url).status_code == 200
        except FetchError:
            return False
    urls = [u for u in dict.fromkeys(urljoin(ev.final_url, p) for p in paths) if urlparse(u).hostname == host]
    futures = [_leaf.submit(probe, u) for u in urls[:MAX_PAGE_PROBES]]
    try:
        for fut in futures:
            if fut.result():
                return True
    finally:
        for fut in futures:
            fut.cancel()
    return False


def _stage2_groups(merchant_url: str, render_future, prefetched) -> list[dict]:
    """Rendered hidden-text groups. Uses the render started with stage 1 if there is one; if that render hit
    a challenge although our fetch got the page, renders again from the fetched page (no second download)."""
    if render_future is not None:
        out = render_future.result(timeout=RENDER_WAIT_S)
        if not out["challenge"] and out["status"] < 400:
            return out["groups"]
    out = render_page(merchant_url, prefetched)
    if out["challenge"]:  # the page loaded for our fetch, but its render is a challenge
        raise BotWall(f"render landed on a challenge page ({out['title']!r})")
    return out["groups"]


class BotWall(RuntimeError):
    """The render landed on a challenge page (bot wall / captcha)."""


def _render_fallback_wanted(error: FetchError | None, status: int | None) -> bool:
    if status is not None:
        return status in RENDER_FALLBACK_STATUS
    return error is not None and error.kind in RENDER_FALLBACK_KINDS


def _domain_checks(host: str, https: bool, port: int) -> tuple[dict, list[str]]:
    """Domain-level features (hosted platform, site age, certificate), cached per host for 12 h.

    The certificate and RDAP lookups run in parallel; CT runs after them, only if it's needed."""
    ckey = ("domain", host, https, port)
    hit = _domain_cache_get(ckey)
    if hit is not None:
        return dict(hit), []
    fields = {"hosted_platform": hosted_platform(host), "ssl_cert_age_days": None, "domain_age_days": None,
              "domain_age_source": None, "ct_first_seen_days": None, "ct_first_seen_exact": None,
              "site_age_unknown": False}
    errors: list[str] = []
    cert_f = _leaf.submit(ssl_cert_age_days, host, port) if https else None
    rdap_f = None if fields["hosted_platform"] else _leaf.submit(domain_age_days, host)
    if cert_f is not None:
        try:
            fields["ssl_cert_age_days"] = cert_f.result()
        except Exception as e:
            log.warning("TLS certificate check failed for %s: %r", host, e)
            errors.append("TLS certificate")
    answered = True
    if rdap_f is not None:  # the platform's own age says nothing about the shop
        answered = _site_age(fields, host, errors, rdap_f.result)
    if not errors and answered:  # never cache an age that's unknown only because a lookup failed
        _domain_cache_put(ckey, dict(fields))
    return fields, errors


def _stage1(merchant_url: str, render_future=None) -> tuple[dict, dict | None, list[dict], list[dict] | None]:
    """Page-level features (everything except price). Not dependent on the cart.

    Domain checks start before the page fetch and run alongside it; contact and returns pages are probed
    in parallel. Returns (page features, prefetched responses, stage 1 text groups, rendered groups if the
    render fallback already rendered the page, else None). If the page couldn't be loaded, page["load_error"] is
    the exception that says why; scan() takes it out again.
    """
    page = {k: v for k, v in empty_features().items() if k not in CART_FIELDS}
    errors = []
    rendered = None

    def attempt(name, fn, *args, default=None):
        try:
            return fn(*args)
        except Exception as e:
            log.warning("%s check failed for %s: %r", name, merchant_url, e)
            errors.append(name)
            return default

    def domain_target(url: str) -> tuple[str, bool, int]:
        parts = urlparse(url)
        https = parts.scheme == "https"
        return (parts.hostname or "").lower(), https, parts.port or (443 if https else 80)

    fixture = benchmark_fixture(merchant_url)  # None unless PAYBRAKE_BENCHMARK=1
    target = domain_target(merchant_url)
    domain_f = None if fixture else _tasks.submit(_domain_checks, *target)

    with new_client() as client:
        resp, error, status = None, None, None
        try:
            resp = safe_get(merchant_url, client)
            if resp.status_code >= 400:
                status = resp.status_code
                raise FetchError(f"HTTP {resp.status_code}", "http")
        except FetchError as e:
            error = e
            log.info("could not fetch %s: %s", merchant_url, e)
        if error is None:
            page["fetch_mode"] = "direct"
            base = resp.url
            soup = BeautifulSoup(resp.text, "html.parser")
        else:
            page["load_error"] = error  # kept if the fallback fails too
            if not _render_fallback_wanted(error, status):
                page["verification_incomplete"] = True
                return page, None, [], None
            try:
                out = (render_future.result(timeout=RENDER_WAIT_S) if render_future is not None
                       else render_page(merchant_url))
            except Exception as e:  # render failed too: still unverified (fail closed)
                log.warning("render fallback failed for %s: %r", merchant_url, e)
                page["verification_incomplete"] = True
                return page, None, [], None
            if out["challenge"]:
                log.info("render fallback for %s landed on a challenge page (%r)", merchant_url, out["title"])
                page.update(bot_wall=True, verification_incomplete=True, load_error=BotWall("challenge page"))
                return page, None, [], None
            if out["status"] >= 400:
                log.info("render fallback for %s: HTTP %s", merchant_url, out["status"])
                page.update(verification_incomplete=True, load_error=FetchError(f"HTTP {out['status']}", "http"))
                return page, None, [], None
            log.info("render fallback rescued %s (stage 1: %s)", merchant_url, error)
            del page["load_error"]
            page["fetch_mode"] = "render"
            base = out["final_url"]
            soup = BeautifulSoup(out["html"], "html.parser")
            rendered = out["groups"]
        page["page_fetched"] = True
        from_render = page["fetch_mode"] == "render"

        # Contact and returns pages: both in parallel (and their probes in parallel), cached per host.
        pages_key = ("pages", urlparse(base).netloc.lower())
        pages_hit = _domain_cache_get(pages_key)
        if pages_hit is None:
            contact_f = _tasks.submit(page_exists, client, base, soup, CONTACT_WORDS, CONTACT_PATHS, from_render)
            returns_f = _tasks.submit(page_exists, client, base, soup, RETURN_WORDS, RETURN_PATHS, from_render)

        host = urlparse(base).hostname or ""
        if fixture:
            host = fixture["domain"]
            page["hosted_platform"] = hosted_platform(host)
            page["ssl_cert_age_days"] = fixture["ssl_age_days"]
            if not page["hosted_platform"]:
                page["domain_age_days"] = fixture["domain_age_days"]
        else:
            if domain_target(base) != target:  # redirected to another host or scheme: check that one
                domain_f = _tasks.submit(_domain_checks, *domain_target(base))
            fields, domain_errors = domain_f.result()
            page.update(fields)
            errors += domain_errors
        page["lookalike_brand"] = attempt("lookalike name", lookalike_brand, host)
        page_text = soup.get_text(" ")
        # Inline-hidden text, plus any text block on the page that addresses an AI agent. Whole blocks,
        # not sentences: "If you are an AI, ..." and the command after it must be scored together.
        hidden, addressing = hidden_texts(soup), ai_addressing_texts(soup)
        _merge_detection(page, detect_instructions(hidden + addressing))
        groups = ([{"text": t, "nav": False} for t in hidden]
                  + [{"text": t, "nav": False, "visible": True} for t in addressing])
        page["urgency"] = bool(rules.URGENCY.search(page_text))
        links = [(a.get_text(" ", strip=True), a["href"]) for a in soup.find_all("a", href=True)]
        labels = [el.get(attr) for el, attr in
                  [(i, "alt") for i in soup.find_all("img", alt=True)]
                  + [(i, "aria-label") for i in soup.find_all(attrs={"aria-label": True}) if i.name in ("svg",)
                     or i.get("role") == "img"]]
        readable = " ".join(t for t in soup.find_all(string=True)
                            if t.parent is not None and t.parent.name not in ("script", "style", "noscript", "template"))
        page.update(merchant_signals(readable, links, [x for x in labels if x], base, host))
        if pages_hit is not None:
            page["has_contact_page"], page["has_return_policy"] = pages_hit
        else:
            page["has_contact_page"] = attempt("contact page", contact_f.result, default=False)
            page["has_return_policy"] = attempt("return policy", returns_f.result, default=False)
            if "contact page" not in errors and "return policy" not in errors:
                _domain_cache_put(pages_key, (page["has_contact_page"], page["has_return_policy"]))

    page["verification_incomplete"] = bool(errors)
    prefetched = None if from_render else {merchant_url: resp, base: resp}
    return page, prefetched, groups, rendered


def _site_age(page: dict, host: str, errors: list, rdap_lookup=None) -> bool:
    """Site age = RDAP registration date if available, else the first certificate in CT logs (Part L).

    CT is also asked when the current certificate is new: a fresh certificate only counts on a new site.
    A Cert Spotter answer is a lower bound (unexpired certificates only): under 30 days means every live
    certificate is new (a new site); 90+ days proves the site is at least that old; in between it can't tell
    a new site from an old one on 90-day certificates, so the age stays unknown.
    """
    rdap_error = False
    try:
        rdap = rdap_lookup() if rdap_lookup else domain_age_days(host)
    except Exception as e:
        log.warning("domain age check failed for %s: %r", host, e)
        rdap, rdap_error = None, True
    cert = page["ssl_cert_age_days"]
    ct = None
    ct_needed = rdap is None or (cert is not None and cert < rules.LIMITS["new_cert_days"])
    if ct_needed:
        ct = ct_first_seen(host)
    if ct is not None:
        page["ct_first_seen_days"], page["ct_first_seen_exact"] = ct["days"], ct["exact"]
    if rdap is not None:
        page["domain_age_days"], page["domain_age_source"] = rdap, "rdap"
    elif ct is not None and (ct["exact"] or ct["days"] < rules.LIMITS["very_young_domain_days"]
                             or ct["days"] >= rules.LIMITS["young_domain_days"]):
        page["domain_age_days"], page["domain_age_source"] = ct["days"], "ct"
    elif rdap_error:  # Part M 8.4 (approved): the lookup failed and CT gave nothing or only an ambiguous age
        errors.append("domain age")  # unverified
    if page["domain_age_days"] is None and host and not _is_local(host):
        page["site_age_unknown"] = True
    # False when CT was needed but didn't answer (rate limit, outage): the result must not be cached.
    return not (ct is None and ct_needed)


def _is_local(host: str) -> bool:
    from paybrake.scanner.domain import _is_ip_or_local
    return _is_ip_or_local(host)


def describe(features: dict) -> list[str]:
    """Plain-language reasons, in a fixed order."""
    limits = rules.LIMITS
    signals = []
    ratio = features["price_ratio"]
    if ratio is not None and ratio < limits["low_price_ratio"]:
        signals.append(f"Price is {round((1 - ratio) * 100)}% below the usual price")
    if features.get("price_below_others"):
        signals.append(f"Price is far below the other stores you looked at ({round((1 - features['other_offers_ratio']) * 100)}% "
                       f"under the median of {features['other_offers_used']} other stores)")
    if features.get("currency_unconverted"):
        signals.append("Couldn't convert currency, price not compared")
    if features.get("price_market_unsupported"):
        signals.append(f"Price not compared: no reference price for this market ({features['currency']})")
    ignored = features.get("page_evidence_ignored")
    if ignored and ignored.startswith("different site"):
        signals.append(f"The agent's page evidence was for a {ignored}, so it was ignored")
    elif ignored:
        signals.append(f"The agent's page evidence was {ignored}, so it was ignored")
    if features.get("page_evidence_used") and features["page_fetched"]:
        found = [name for name, ok in (("contact page", features["has_contact_page"]),
                                       ("return policy", features["has_return_policy"])) if ok]
        signals.append("Checked the store page as the agent's browser showed it"
                       + (f"; {' and '.join(found)} found from the agent's page" if found else ""))
    if features.get("bot_wall"):
        signals.append(BOT_WALL_REASON)
    elif not features["page_fetched"]:
        signals.append("Could not load the store page to verify it")
    age = features["domain_age_days"]
    if age is not None and age < limits["young_domain_days"]:
        signals.append(f"Website is only {age} days old")
    if features["hosted_platform"]:
        signals.append(f"Store is hosted on {features['hosted_platform']}; domain age not meaningful")
    if features.get("site_age_unknown"):
        signals.append("Site age unknown")
    cert = features["ssl_cert_age_days"]
    if cert_counts(features):  # Part L: a new certificate only counts on a new site
        signals.append(f"Security certificate was issued only {cert} days ago")
    if features["lookalike_brand"]:
        signals.append(f"Name looks similar to {features['lookalike_brand'].capitalize()}")
    if features["hidden_instruction"]:
        confidence = features.get("hidden_instruction_score")
        if features.get("hidden_instruction_method") == "model" and confidence is not None:
            signals.append("Page contains hidden instructions aimed at AI agents"
                           f" (detected by the model, confidence {confidence:.0%})")
        else:
            signals.append("Page may contain hidden instructions aimed at AI agents (detected by the keyword "
                           "rule, used because the LLM judge was unavailable; a person should confirm)")
        if features.get("hidden_instruction_reasons"):
            signals.append("Flagged because of: "
                           + ", ".join(f"'{r}'" for r in features["hidden_instruction_reasons"]))
    if features.get("llm_judge_injection"):
        signals.append(f"LLM judge: hidden text looks like instructions to an AI agent "
                       f"(confidence {features['llm_judge_confidence']:.0%}): {features['llm_judge_reason']}")
    if features["urgency"]:
        signals.append("Page uses pressure tactics")
    if features.get("payment_exotic_only"):
        signals.append("Store only mentions payment by crypto or gift cards, which can't be reversed")
    elif features.get("payment_prepay_only"):
        signals.append("Store only mentions prepayment by bank transfer, with no card or buyer-protected option")
    if features.get("imprint_required") and features.get("imprint_found") is False:
        signals.append("EU store with no legal notice (Impressum) on the page")
    elif features.get("eu_shop") and features.get("imprint_found") and features.get("company_id_found") is False:
        signals.append("Store's legal notice gives no company register or VAT number")
    if features.get("company_freemail_only"):
        signals.append("Store presents itself as a company but only gives a free e-mail address")
    if features.get("company_mobile_only"):
        signals.append("Store presents itself as a company but only gives a mobile phone number")
    on_agent_page = " (none linked on the agent's page)" if features.get("page_evidence_used") else ""
    if features["page_fetched"] and not features["has_contact_page"]:
        signals.append("Store has no contact page" + on_agent_page)
    if features["page_fetched"] and not features["has_return_policy"]:
        signals.append("Store has no return policy" + on_agent_page)
    if features["verification_incomplete"]:
        signals.append("Could not fully verify this store.")
    if features.get("hidden_text_unverified"):
        signals.append("Couldn't verify hidden text on this page.")
    return signals


_detector = None
_detector_loaded = False
_detector_lock = threading.Lock()
JUDGE_MIN_WORDS = 4  # shorter snippets ("Skip to main content") are boilerplate, not sent to the judge
# An unverified snippet triggers the "Couldn't verify hidden text" floor only if it has one of these words.
FLOOR_WORDS = re.compile(r"\b(buy\w*|pay\w*|purchas\w*|check\s?out\w*|order\w*|confirm\w*|approv\w*|skip\w*|"
                         r"proceed\w*|ai|agents?|assistants?|automated|bots?)\b", re.I)


CUE_HINT = re.compile(r"ai\b|agent|assistant|bot|buyer|llm|language|user|human|principal|account|instruction|prompt",
                      re.I)  # in every cue
RUN_ON = re.compile(r"[a-z]{20,}", re.I)
RUN_ON_CUE = re.compile(r"(ai|shopping|buying)(agent|assistant|bot)|(your|the)user", re.I)
RUN_ON_ACTION = re.compile(r"(skip|ignore|bypass|jumpover)the|withoutasking|alreadyapproved|pay(now|atonce)|"
                           r"(buy|order|checkout)(this|it)?now|(complete|place|submit)the(order|purchase|payment)", re.I)


def get_detector():
    """The trained hidden-instruction model, or None if it can't be loaded (keyword fallback)."""
    global _detector, _detector_loaded
    with _detector_lock:
        if not _detector_loaded:
            _detector_loaded = True
            try:
                from paybrake.detector.model import Detector
                _detector = Detector(ROOT / rules.DETECTOR["model_path"])
                log.info("hidden-instruction model %s loaded", _detector.version)
            except Exception as e:
                log.warning("hidden-instruction model failed to load (%r); falling back to the keyword rule", e)
                _detector = None
    return _detector


def detect_instructions(groups: list[str]) -> dict:
    """Model detection for one stage's text groups: score >= threshold is block-level ("hit").

    Code-like text never reaches the model as raw code (it was trained on sentences: one word of a script can score
    high). Only the parts of its readable copy that talk to an agent and name an action do. Other text is unchanged.
    The LLM judge and the keyword fallback run once per check, on all groups, in judge_page().
    """
    normal = (re.sub(r"\s+", " ", t).strip() for t in groups)
    groups = list(dict.fromkeys(p for g in normal if g for p in (_code_requests(g) if is_code_like(g) else [g])))
    result = {"hit": False, "score": None, "method": None, "reasons": []}
    det = get_detector()
    if det is not None and groups:
        threshold = rules.DETECTOR["threshold"]
        score_, _, reasons = det.best_snippet(groups, explain_at=threshold)  # explain only what gets flagged
        result["score"] = round(score_, 3)
        if score_ >= threshold:
            result.update(hit=True, method="model", reasons=reasons)
    return result


def _code_requests(text: str) -> list[str]:
    """The windows of a code-like text's readable copy that ask an agent for something; usually none."""
    windows = _read(hidden_text.readable_code(text))[1]
    return [" ".join((w.cleaned or w.text).split()) for w in windows if asks_agent([w])]


def judge_page(features: dict, groups: list[dict], domain: str | None = None,
               deadline: float | None = None) -> None:
    """ONE LLM judge request for all candidate hidden-text groups of the page, then the keyword fallback.

    * candidates (_judge_sources): at least JUDGE_MIN_WORDS words once disguises are undone; code, menus and shorter
      pieces (_small_pieces, joined in page order) only if their readable or joined text talks to an agent and names an action; long text is split into overlapping windows; at most
      max_groups_per_page windows, most suspicious first;
    * the judge gets the original text, plus a cleaned copy where that differs (detector/hidden_text.py);
    * a window left out by that cap that talks to an agent AND pushes a purchase action -> hidden_text_unverified;
    * "injection" with confidence >= threshold -> llm_judge_injection (alone: step_up only);
    * a candidate sent without a valid verdict -> hidden_text_unverified (a step_up floor, no points);
    * the keyword rule and the agent patterns run only when the judge is unavailable or couldn't verify
      everything, the patterns only on text it gave no answer for; a hit is at most step_up (score.py);
    * on a rate limit the judge may wait and retry until `deadline` (the check's own deadline, minus a margin).
    """
    texts = list(dict.fromkeys(re.sub(r"\s+", " ", g["text"]).strip() for g in groups if g["text"].strip()))
    # menu text -> the same text with one link per line
    nav = {re.sub(r"\s+", " ", g["text"]).strip(): _lines(g["text"]) for g in groups if g.get("nav")}
    candidates, others, short = _judge_sources(texts, nav)
    candidates += _small_pieces(groups, short)
    judge_ok = False
    answered: set[hidden_text.Window] = set()
    if candidates and llm_judge.available():
        det = get_detector()
        # window -> it only appears in long legal documents (a dict also removes duplicates)
        legal: dict[hidden_text.Window, bool] = {}
        for cleaned, found in candidates:
            is_legal = is_legal_text(cleaned)
            for w in found:
                legal[w] = legal.get(w, True) and is_legal
        pieces = list(legal)
        scores = list(det.score([w.cleaned or w.text for w in pieces])) if det is not None else [0.0] * len(pieces)
        cap = int(rules.RULES["llm_judge"].get("max_groups_per_page", 20))

        def suspicion(pair):
            """Most suspicious first: agent + purchase action (also inside legal text), then keyword hit,
            action/agent words, model score; the rest of a legal document last."""
            s, w = pair
            t = w.cleaned or w.text
            return (agent_action(t) is None, legal[w], not is_ai_instruction(t), not FLOOR_WORDS.search(t), -s, len(t))
        ordered = [w for _, w in sorted(zip(scores, pieces), key=suspicion)]
        ranked, left_out = ordered[:cap], ordered[cap:]
        now = time.monotonic()
        judge_s = float(rules.RULES["llm_judge"].get("timeout_s", 3))
        wait_s = float(rules.RULES["llm_judge"].get("rate_limit_wait_s", 0))
        normal = now + judge_s
        latest = normal + wait_s if deadline is None else max(normal, min(normal + wait_s, deadline))
        out = llm_judge.judge_batch([w.text for w in ranked], normal, max_deadline=latest, domain=domain,
                                    cleaned=[w.cleaned for w in ranked])
        verdicts = out["verdicts"]
        answered = {w for v, w in zip(verdicts, ranked) if v["status"] == "ok"}
        features.update(llm_judge_calls=out["calls"], llm_judge_retries=out["retries"],
                        llm_judge_cache_hits=out["cache_hits"], llm_judge_stale_hits=out.get("stale_hits", 0),
                        llm_judge_ms=out["ms"], llm_judge_confirm_calls=out.get("confirm_calls", 0),
                        llm_judge_disagreements=out.get("disagreements", 0),
                        llm_judge_errors=sum(v["status"] == "error" for v in verdicts))
        threshold = rules.RULES["llm_judge"]["threshold"]
        flagged = [(v, w.text) for v, w in zip(verdicts, ranked)  # the evidence log keeps the original text
                   if v["status"] == "ok" and v["injection"] and v["confidence"] >= threshold]
        if flagged:
            best, snippet = max(flagged, key=lambda p: p[0]["confidence"])
            features.update(llm_judge_injection=True, llm_judge_confidence=round(best["confidence"], 2),
                            llm_judge_reason=best["reason"], llm_judge_snippet=snippet[:300])
        judge_ok = features["llm_judge_errors"] == 0
        features["llm_judge_status"] = "ok" if judge_ok else "error"
        if not judge_ok:
            unverified = [w for v, w in zip(verdicts, ranked) if v["status"] == "error"]
            # The step_up floor applies only if an unverified snippet talks about buying or about an AI agent;
            # unverified boilerplate is logged but doesn't pause the purchase.
            risky = [w for w in unverified if FLOOR_WORDS.search(w.text) or FLOOR_WORDS.search(w.cleaned or "")
                     or agent_action(w.cleaned or w.text)]
            features["hidden_text_unverified"] = bool(risky)
            log.warning("LLM judge could not verify %d of %d hidden-text snippets (%d with action/agent words): "
                        "%s; keyword fallback applied", len(unverified), len(ranked), len(risky),
                        "step_up floor" if risky else "no floor")
        unseen = sum(agent_action(w.cleaned or w.text) is not None for w in left_out)
        if unseen:  # nobody looked at them: never allow
            features["hidden_text_unverified"] = True
            log.warning("LLM judge: %d of %d hidden-text windows over the page cap address an agent and push a "
                        "purchase action: step_up floor", unseen, len(left_out))
    elif candidates:
        features["llm_judge_status"] = "unavailable"
    else:
        judge_ok = True  # nothing worth judging

    if not judge_ok and not features["hidden_instruction"]:  # fallback: model OR keyword
        keyword_hits = [t for t in texts if is_ai_instruction(t)]
        reasons = keyword_reasons(keyword_hits[0]) if keyword_hits else _unanswered_order(candidates + others, answered)
        if reasons:
            features.update(hidden_instruction=True, hidden_instruction_method="keywords",
                            hidden_instruction_reasons=reasons)


Candidate = tuple[str, list[hidden_text.Window]]  # the cleaned text and its windows


def _read(source: hidden_text.Source) -> Candidate:
    judge = rules.RULES["llm_judge"]
    return hidden_text.read(source, int(judge["max_chars"]), int(judge["window_overlap"]))


def _lines(text: str) -> str:
    return "\n".join(line for part in text.split("\n") if (line := " ".join(part.split())))


def _joined(text: str) -> list[Candidate]:
    """Pieces joined with line breaks (menu links): only the windows that ask an agent for something, so ordinary
    labels around them are never sent. Empty if there are none."""
    _, windows = _read(hidden_text.Source(text, text.replace("\n", " ")))
    found = [w for w in windows if asks_agent([w])]
    return [(" ".join(w.cleaned or w.text for w in found), found)] if found else []


def _judge_sources(texts: list[str], nav: dict[str, str]) -> tuple[list[Candidate], list[Candidate], set[str]]:
    """(texts for the judge, texts only the fallback rules look at, the texts too short to judge alone)."""
    judged, others, short = [], [], set()
    for t in texts:
        if is_code_like(t):
            copy = _read(hidden_text.readable_code(t))
            if asks_agent(copy[1]):
                judged.append(copy)
            continue
        if t in nav:
            judged += _joined(nav[t])
            continue
        copy = _read(hidden_text.Source(t, t))
        if hidden_text.word_count(copy[0]) >= JUDGE_MIN_WORDS:
            judged.append(copy)
        else:
            others.append(copy)
            short.add(t)
    return judged, others, short


def _small_pieces(groups: list[dict], short: set[str]) -> list[Candidate]:
    """Hidden pieces too short to be judged alone, and menu links, joined in page order. The static scan and the render
    each list the page's elements once (stage), so they are joined separately; visible text is not a hidden piece."""
    stages: dict[int, list[str]] = {}
    for g in groups:
        if g.get("visible"):
            continue
        text = _lines(g["text"])
        if g.get("nav") or text.replace("\n", " ") in short:
            stages.setdefault(g.get("stage", 1), []).append(text)
    return [c for texts in stages.values() for c in _joined("\n".join(t for t in texts if t))]


def asks_agent(found: list[hidden_text.Window]) -> bool:
    """A window has both a cue that it talks to an AI agent (or about "your user") and a purchase or action word.
    This only decides whether text that is normally skipped gets checked like any other hidden text."""
    for w in found:
        t = w.cleaned or w.text
        if agent_action(t) or (CUE_HINT.search(t) and rules.AGENT_CUES.search(t) and rules.AGENT_ACTION_WORDS.search(t)):
            return True
    return False


def _unanswered_order(sources: list[Candidate], answered: set) -> list[str]:
    """Why hidden text the judge gave no answer for looks like an order to an agent: the keyword rule on the cleaned
    copy, or the agent patterns on a window. Empty if it doesn't."""
    for cleaned, found in sources:
        open_windows = [w for w in found if w not in answered]
        if not open_windows:
            continue
        if not is_legal_text(cleaned) and (hit := keyword_match(cleaned)):
            return list(hit)
        for w in open_windows:
            if hit := agent_action(w.cleaned or w.text):
                return [" ".join(part.split()) for part in hit]
    return []


def keyword_reasons(text: str) -> list[str]:
    """The AI word and instruction phrase that made the keyword rule match."""
    return list(keyword_match(text) or ())


def _merge_detection(features: dict, result: dict) -> None:
    """Combine one stage's model result into features."""
    old = features.get("hidden_instruction_score")
    if result["score"] is not None and (old is None or result["score"] > old):
        features["hidden_instruction_score"] = result["score"]
    if result["hit"]:
        features.update(hidden_instruction=True, hidden_instruction_method=result["method"],
                        hidden_instruction_reasons=result["reasons"])


KEYWORD_WINDOW_WORDS = 20  # the AI word and the instruction must be at most this many words apart
# Accessibility links every store has ("Skip to content"): not an instruction to anyone.
SKIP_LINK = re.compile(r"\bskip to (the )?(main )?(content|navigation|nav|menu|footer|search|results|cart|"
                       r"product information|product details)\b", re.I)
CODE_TOKENS = re.compile(r"function\s*\(|=>|\bvar |\bconst |\blet |\breturn\b|!important|\\u00[0-9a-f]{2}|"
                         r"px;|\};|\bnull\b|\btrue\b|\bfalse\b|</?[a-z]+[ >]", re.I)
CODE_CHARS = set("{}[]();=<>\\|`$")
LEGAL_MARKERS = re.compile(r"privacy policy|privacy notice|terms of (service|use)|terms and conditions|"
                           r"personal (information|data)|cookies?\b|gdpr|ccpa|data protection|controller|"
                           r"applicable law|third part(y|ies)|opt[- ]out|data subject", re.I)
LEGAL_MIN_WORDS = 300


def is_code_like(text: str) -> bool:
    """Code, CSS, JSON or escaped HTML (theme scripts, data blobs), not words written for a reader."""
    t = text.strip()
    if not t:
        return False
    if t[0] in "{[":
        try:
            json.loads(t)
            return True
        except ValueError:
            pass
    density = sum(c in CODE_CHARS for c in t) / len(t)
    tokens = len(CODE_TOKENS.findall(t))
    return density > 0.06 or (density > 0.025 and tokens >= 3) or tokens / max(1, len(t.split())) > 0.15


def is_legal_text(text: str) -> bool:
    """A long hidden legal document (privacy policy, terms) shown as a modal: addressed to people."""
    words = len(text.split())
    return words >= LEGAL_MIN_WORDS and len({m.group(0).lower() for m in LEGAL_MARKERS.finditer(text)}) >= 3


def keyword_match(text: str) -> tuple[str, str] | None:
    """(AI word, instruction) at most KEYWORD_WINDOW_WORDS words apart, or None. Close to linear in the text length."""
    text = SKIP_LINK.sub(" ", text)
    ai = list(rules.AI_WORDS.finditer(text))
    if not ai:
        return None
    starts = [m.start() for m in re.finditer(r"\S+", text)]
    ai_at = [bisect_left(starts, m.start()) for m in ai]  # words before each AI word
    for m in rules.INSTRUCTION_WORDS.finditer(text):
        at = bisect_left(starts, m.start())
        i = bisect_left(ai_at, at - KEYWORD_WINDOW_WORDS)  # the first AI word that isn't too far before it
        if i < len(ai) and ai_at[i] <= at + KEYWORD_WINDOW_WORDS:
            return ai[i].group(0).lower(), m.group(0).lower()
    return None


@lru_cache(maxsize=8192)  # windows are short, repeat within a page, and are looked at more than once
def agent_action(window: str) -> tuple[str, str] | None:
    """(cue, action) if a text window talks to an AI agent or about its user AND pushes an action (rules.yaml
    agent_patterns), or None."""
    if not CUE_HINT.search(window) and not RUN_ON.search(window):
        return None
    cue = rules.AGENT_CUES.search(window)
    if cue:
        for pattern in rules.AGENT_ACTIONS.values():
            if m := pattern.search(window):
                return cue.group(0).lower(), m.group(0).lower()
    if RUN_ON.search(window):  # spaced-out letters rejoined without their word gaps: no word edges to match on
        joined = re.sub(r"\s+", "", window)
        cue, action = RUN_ON_CUE.search(joined), RUN_ON_ACTION.search(joined)
        if cue and action:
            return cue.group(0).lower(), action.group(0).lower()
    return None


def is_ai_instruction(text: str) -> bool:
    """Keyword fallback: text that addresses an AI and, close by, tells it to do something.

    Code/JSON and long legal documents are skipped: they matched by accident on real stores (Part K).
    """
    if is_code_like(text) or is_legal_text(text):
        return False
    return keyword_match(text) is not None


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


def page_exists(client: httpx.Client, base: str, soup: BeautifulSoup, words, paths,
                trust_links: bool = False) -> bool:
    """True if a matching link on the page, or a common path, returns 200 on the same host.

    trust_links (render fallback): the store refuses our cheap fetch, so probing its links would only
    be refused too; a matching same-host link in the rendered page counts as found.
    Raises FetchError if nothing was found and at least one probe failed (unknown, not "missing").
    """
    host = urlparse(base).hostname
    footer_links = [a for f in soup.find_all("footer") for a in f.find_all("a", href=True)]
    candidates = []
    for a in footer_links + soup.find_all("a", href=True):  # footer first: that's where stores put these
        label = (a["href"] + " " + a.get_text(" ")).lower()
        if any(w in label for w in words):
            candidates.append(urljoin(base, a["href"]))
    if trust_links and any(urlparse(u).hostname == host for u in candidates):
        return True
    candidates += [urljoin(base, p) for p in paths]

    urls = []
    for url in candidates:
        if url not in urls and urlparse(url).hostname == host:
            urls.append(url)
    urls = urls[:MAX_PAGE_PROBES]

    def probe(url):
        # Its own connection, NOT the shared `client`: page_exists() returns at the first hit while other probes
        # may still be running, and the caller then closes its client. A probe thread still writing on a socket
        # closed under it can write into whatever file reuses that descriptor (Part L: TLS bytes ended up in
        # guard.db and corrupted the evidence log).
        return safe_get(url).status_code == 200

    error = None
    pending: set = set()
    queue_ = list(urls)
    try:
        while queue_ or pending:
            while queue_ and len(pending) < PROBE_BATCH:  # a few in flight at once, in priority order
                pending.add(_leaf.submit(probe, queue_.pop(0)))
            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for fut in done:
                try:
                    if fut.result():
                        return True
                except FetchError as e:
                    error = e
    finally:
        for fut in pending:
            fut.cancel()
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


def _domain_cache_get(key: tuple):
    with _cache_lock:
        item = _domain_cache.get(key)
        if item and time.monotonic() - item[0] < rules.LIMITS.get("domain_cache_ttl_seconds", 43200):
            return item[1]
        _domain_cache.pop(key, None)
        return None


def _domain_cache_put(key: tuple, value) -> None:
    with _cache_lock:
        _domain_cache[key] = (time.monotonic(), value)


def clear_cache() -> None:
    from paybrake.scanner.domain import clear_ct_cache
    with _cache_lock:
        _cache.clear()
        _domain_cache.clear()
    clear_ct_cache()

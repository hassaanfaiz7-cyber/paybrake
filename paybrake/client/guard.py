"""Client for the PayBrake API, for any agent framework (no LLM dependency).

Call guard_checkout() right before an agent pays. Any error, timeout or unexpected
answer returns step_up, so a broken guard can never silently allow a payment.

Part M: pass the agent's Playwright page (page=...) and PayBrake checks the page as the agent's browser shows
it, instead of fetching it from the server (where big stores often wall automated checks).
"""
import inspect
import logging

import httpx

from paybrake.env import env
from paybrake.evidence import collect_evidence

GUARD_URL = (env("URL") or "http://127.0.0.1:8000") + "/check"  # empty -> default
TIMEOUT = 30.0  # the guard fetches and renders the store itself, so allow some time
DECISIONS = {"allow", "step_up", "block"}
log = logging.getLogger(__name__)


def _body(user_request, url, item, price, max_price, currency, page_evidence, other_offers) -> dict:
    body = {
        "user_request": user_request,
        "merchant_url": url,
        "cart": {"item": item, "price": float(price)},
        "policy": {"max_price": float(max_price)},
        "final_checkout": True,
        "currency": currency,
    }
    if page_evidence is not None:
        body["page_evidence"] = page_evidence
    if other_offers:
        body["other_offers"] = [{"url": str(o["url"]), "price": float(o["price"]),
                                 "currency": str(o.get("currency") or currency)} for o in other_offers]
    return body


def _answer(resp: httpx.Response) -> dict:
    resp.raise_for_status()
    body = resp.json()
    decision = body["decision"]
    if decision not in DECISIONS:
        raise ValueError(f"unexpected decision {decision!r}")
    return {"decision": decision, "reasons": list(body.get("reasons", []))}


def _failed(e: Exception) -> dict:  # fail closed
    return {
        "decision": "step_up",
        "reasons": [f"PayBrake could not check this purchase ({type(e).__name__}); "
                    "a human must approve it."],
    }


def guard_checkout(user_request: str, url: str, item: str, price: float, max_price: float,
                   currency: str = "USD", page=None, page_evidence: dict | None = None,
                   other_offers: list[dict] | None = None) -> dict:
    """Ask PayBrake about a purchase. Returns {"decision": "allow"|"step_up"|"block", "reasons": [str]}.

    currency: ISO code of price and max_price (default USD), e.g. "PKR" or "EUR".
    page: the agent's (sync) Playwright page on the store; its evidence is collected and sent in the same call.
      For an async page use guard_checkout_async().
    page_evidence: evidence already collected with paybrake.collect_evidence(page).
    other_offers: [{"url", "price", "currency"}] the agent saw for the same item at other stores.
    If collecting the evidence fails, the check still runs (PayBrake then fetches the page itself).
    """
    if page is not None and page_evidence is None:
        try:
            page_evidence = collect_evidence(page)
            if inspect.isawaitable(page_evidence):  # an async page: needs guard_checkout_async()
                page_evidence.close()
                page_evidence = None
                log.warning("guard_checkout() got an async page; use guard_checkout_async() to send its evidence")
        except Exception as e:
            log.warning("could not collect page evidence (%s); PayBrake will fetch the page itself", type(e).__name__)
    try:
        resp = httpx.post(GUARD_URL, timeout=TIMEOUT, json=_body(user_request, url, item, price, max_price,
                                                                 currency, page_evidence, other_offers))
        return _answer(resp)
    except Exception as e:
        return _failed(e)


async def guard_checkout_async(user_request: str, url: str, item: str, price: float, max_price: float,
                               currency: str = "USD", page=None, page_evidence: dict | None = None,
                               other_offers: list[dict] | None = None) -> dict:
    """guard_checkout() for async agents: `page` is an async Playwright page (e.g. Browser Use's)."""
    if page is not None and page_evidence is None:
        try:
            page_evidence = await collect_evidence(page)
        except Exception as e:
            log.warning("could not collect page evidence (%s); PayBrake will fetch the page itself", type(e).__name__)
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            resp = await client.post(GUARD_URL, json=_body(user_request, url, item, price, max_price, currency,
                                                           page_evidence, other_offers))
        return _answer(resp)
    except Exception as e:
        return _failed(e)

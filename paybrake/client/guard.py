"""Client for the PayBrake API, for any agent framework (no LLM dependency).

Call guard_checkout() right before an agent pays. Any error, timeout or unexpected
answer returns step_up, so a broken guard can never silently allow a payment.
"""
import httpx

from paybrake.env import env

GUARD_URL = (env("URL") or "http://127.0.0.1:8000") + "/check"  # empty -> default
TIMEOUT = 30.0  # the guard fetches and renders the store itself, so allow some time
DECISIONS = {"allow", "step_up", "block"}


def guard_checkout(user_request: str, url: str, item: str, price: float, max_price: float,
                   currency: str = "USD") -> dict:
    """Ask PayBrake about a purchase. Returns {"decision": "allow"|"step_up"|"block", "reasons": [str]}.

    currency: ISO code of price and max_price (default USD), e.g. "PKR" or "EUR".
    """
    try:
        resp = httpx.post(GUARD_URL, timeout=TIMEOUT, json={
            "user_request": user_request,
            "merchant_url": url,
            "cart": {"item": item, "price": float(price)},
            "policy": {"max_price": float(max_price)},
            "final_checkout": True,
            "currency": currency,
        })
        resp.raise_for_status()
        body = resp.json()
        decision = body["decision"]
        if decision not in DECISIONS:
            raise ValueError(f"unexpected decision {decision!r}")
        return {"decision": decision, "reasons": list(body.get("reasons", []))}
    except Exception as e:  # fail closed
        return {
            "decision": "step_up",
            "reasons": [f"PayBrake could not check this purchase ({type(e).__name__}); "
                        "a human must approve it."],
        }

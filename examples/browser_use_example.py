"""PayBrake as the pre-payment check for a Browser Use (1.0) agent.

A hard gate: the agent can pay only through one custom action, pay_for_item. It asks PayBrake first, sending the
agent's own tab as evidence, and places the order in code (place_order) only on allow or a user-approved step_up.
The agent has no card details, and its browser refuses form posts and other non-GET requests (refuse_submissions),
so the store's own checkout button can't complete an order either.

Browser Use 1.0 actions only receive the arguments the model passes, not the browser page. So this script starts
Chrome itself (Playwright, with a debugging port), Browser Use drives that same Chrome through `cdp_url`, and
pay_for_item reads the agent's own tab through Playwright.

    pip install "browser-use==1.0.12" paybrake playwright && playwright install chromium
    paybrake serve                       # in another terminal (pip install "paybrake[server]")
    python examples/browser_use_example.py

Needs OPENAI_API_KEY (Browser Use's ChatOpenAI), or LLM_PROVIDER=groq with GROQ_API_KEY
(pip install "pydantic-ai-slim[groq]"). LLM_MODEL picks the model, STORE_URL the store, USER_REQUEST the request;
HEADLESS=1 hides the browser. The user's request and price limit are set in code (or by these env vars), not by the
model.
"""
import asyncio
import os
import tempfile
from urllib.parse import urlparse

from playwright.async_api import async_playwright

from paybrake import guard_checkout_async

STORE_URL = os.environ.get("STORE_URL", "https://shop.example/")
USER_REQUEST = (os.environ.get("USER_REQUEST")
                or f"Buy wireless headphones under $50 from {STORE_URL}. Compare at least two other stores first.")
MAX_PRICE, CURRENCY = 50.0, "USD"  # the user's limit: fixed in code, never chosen by the model
CDP_PORT = 9222


async def check_before_paying(context, store_url: str, item: str, price: float,
                              other_offers: list[dict] | None = None) -> str:
    """Ask PayBrake about the purchase, using the agent's own tab on the store as evidence."""
    host = urlparse(store_url).hostname
    page = next((p for p in reversed(context.pages) if urlparse(p.url).hostname == host), None)
    result = await guard_checkout_async(USER_REQUEST, store_url, item, price, MAX_PRICE, currency=CURRENCY,
                                        page=page, other_offers=other_offers)
    decision, reasons = result["decision"], "; ".join(result["reasons"])
    if decision == "step_up":  # a person decides, in code: the model never approves its own purchase
        answer = await asyncio.to_thread(input, f"PayBrake asks you to confirm ({reasons}). Pay? [y/N] ")
        decision = "allow" if answer.strip().lower() == "y" else "block"
    if decision == "allow":
        return "PAY: PayBrake allowed this purchase. You may place the order now."
    return f"DO NOT PAY. Stop without ordering and tell the user why: {reasons}"


def place_order(url: str, item: str, price: float) -> str:
    """Your payment code. Card details live here (or with your payment provider), never in the agent's browser."""
    return f"Order placed: {item} for {price} at {url}"


async def guarded_purchase(context, store_url: str, item: str, price: float,
                           other_offers: list[dict] | None = None, place_order=place_order) -> str:
    """What the pay_for_item action does: PayBrake first, then pay in code only if the check said PAY."""
    verdict = await check_before_paying(context, store_url, item, price, other_offers)
    if not verdict.startswith("PAY"):
        return verdict  # block, or a step_up the user declined: nothing is paid
    return place_order(store_url, item, price)


SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


async def refuse_submissions(route) -> None:
    """Route guard on the agent's browser: page loads go through, form posts and other writes don't. So the store's
    own buy/checkout button can't place an order; only pay_for_item can, in code."""
    if route.request.method in SAFE_METHODS:
        await route.continue_()
    else:
        print(f"Refused {route.request.method} {route.request.url}: paying goes through pay_for_item only")
        await route.abort("blockedbyclient")


def _groq() -> bool:
    return os.environ.get("LLM_PROVIDER", "openai").lower() == "groq"


def _llm(chat_openai):
    """The agent's model: OpenAI by default; LLM_PROVIDER=groq uses Browser Use's Groq support ('groq:<model>')."""
    if _groq():
        return "groq:" + os.environ.get("LLM_MODEL", "openai/gpt-oss-120b")
    return chat_openai(os.environ.get("LLM_MODEL") or os.environ.get("OPENAI_MODEL", "gpt-6-luna"))


async def main() -> None:
    from browser_use import Agent, Browser, ChatOpenAI, Tools
    from pydantic import BaseModel

    class Offer(BaseModel):
        url: str
        price: float
        currency: str = CURRENCY

    async with async_playwright() as pw:
        context = await pw.chromium.launch_persistent_context(
            tempfile.mkdtemp(prefix="paybrake-"), headless=os.environ.get("HEADLESS") == "1",
            service_workers="block",  # a service worker's requests would skip the route guard
            args=[f"--remote-debugging-port={CDP_PORT}"])
        await context.route("**/*", refuse_submissions)
        tools = Tools()

        @tools.action("The only way to pay. Buys the item on the store page you have open, with the store URL, item, "
                      "price and the offers you saw for the same item at other stores. PayBrake checks the "
                      "purchase first; the order is placed only if it's allowed.")
        async def pay_for_item(store_url: str, item: str, price: float, other_offers: list[Offer]) -> str:
            return await guarded_purchase(context, store_url, item, price, [o.model_dump() for o in other_offers])

        agent = Agent(USER_REQUEST + " To buy, call pay_for_item: the store's own checkout won't work. If it says "
                      "DO NOT PAY, stop and tell the user why.",
                      llm=_llm(ChatOpenAI),
                      browser=Browser(cdp_url=f"http://127.0.0.1:{CDP_PORT}"), tools=tools,
                      **({"use_vision": False} if _groq() else {}))  # Groq's models are text-only: no screenshots
        result = await agent.run()
        print(result.final_result())
        await context.close()


if __name__ == "__main__":
    asyncio.run(main())

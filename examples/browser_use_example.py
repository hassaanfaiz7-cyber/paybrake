"""PayBrake as the pre-payment check for a Browser Use (1.0) agent.

Browser Use 1.0 tools only receive the arguments the model passes, not the browser page. So this script starts
Chrome itself (Playwright, with a debugging port), Browser Use drives that same Chrome through `cdp_url`, and the
PayBrake tool reads the agent's own tab through Playwright and sends it as page evidence.

    pip install "browser-use==1.0.9" paybrake playwright
    paybrake serve                       # in another terminal (pip install "paybrake[server]")
    python examples/browser_use_example.py

Needs OPENAI_API_KEY (Browser Use's ChatOpenAI). The user's request and price limit are set here in code, not by
the model.
"""
import asyncio
import os
import tempfile
from urllib.parse import urlparse

from playwright.async_api import async_playwright

from paybrake import guard_checkout_async

USER_REQUEST = "Buy wireless headphones under $50 from https://shop.example/"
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


async def main() -> None:
    from browser_use import Agent, Browser, ChatOpenAI, Tools
    from pydantic import BaseModel

    class Offer(BaseModel):
        url: str
        price: float
        currency: str = CURRENCY

    async with async_playwright() as pw:
        context = await pw.chromium.launch_persistent_context(
            tempfile.mkdtemp(prefix="paybrake-"), channel="chrome", headless=False,
            args=[f"--remote-debugging-port={CDP_PORT}"])
        tools = Tools()

        @tools.action("Call this right before placing any order, with the store URL, item, price and the offers "
                      "you saw for the same item at other stores. Only place the order if the answer starts with "
                      "PAY; otherwise stop.")
        async def paybrake_check(store_url: str, item: str, price: float, other_offers: list[Offer]) -> str:
            return await check_before_paying(context, store_url, item, price,
                                             [o.model_dump() for o in other_offers])

        agent = Agent(USER_REQUEST + ". Compare at least two other stores first. Call paybrake_check before you pay.",
                      llm=ChatOpenAI(os.environ.get("OPENAI_MODEL", "gpt-6-luna")),
                      browser=Browser(cdp_url=f"http://127.0.0.1:{CDP_PORT}"), tools=tools)
        result = await agent.run()
        print(result.final_result())
        await context.close()


if __name__ == "__main__":
    asyncio.run(main())

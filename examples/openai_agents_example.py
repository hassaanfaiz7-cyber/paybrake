"""PayBrake as the pre-payment check for an OpenAI Agents SDK agent.

The agent browses with its own Playwright page (the open_store tool). The buy tool asks PayBrake first, sending
that page as evidence plus the other offers the agent found, and only places the order on allow (or when the user
approves a step_up). The payment itself happens in code, so the model can't skip the check.

    pip install openai-agents paybrake playwright && playwright install chromium
    paybrake serve                       # in another terminal (pip install "paybrake[server]")
    python examples/openai_agents_example.py

Needs OPENAI_API_KEY. The user's request and price limit are set here in code, not by the model.
"""
import asyncio

from playwright.async_api import async_playwright
from pydantic import BaseModel

from paybrake import guard_checkout_async

USER_REQUEST = "Buy wireless headphones under $50. Compare https://shop.example/ with at least two other stores."
MAX_PRICE, CURRENCY = 50.0, "USD"  # the user's limit: fixed in code, never chosen by the model


class Offer(BaseModel):
    url: str
    price: float
    currency: str = CURRENCY


class Shopper:
    """The agent's browser (one Playwright page) and the guarded buy step."""

    def __init__(self, page, place_order=None):
        self.page = page
        self.place_order = place_order or (lambda url, item, price: f"Order placed: {item} for {price} at {url}")

    async def open_store(self, url: str) -> str:
        await self.page.goto(url, wait_until="domcontentloaded")
        return (await self.page.inner_text("body"))[:4000]

    async def buy(self, item: str, price: float, other_offers: list[Offer]) -> str:
        result = await guard_checkout_async(USER_REQUEST, self.page.url, item, price, MAX_PRICE, currency=CURRENCY,
                                            page=self.page, other_offers=[o.model_dump() for o in other_offers])
        decision, reasons = result["decision"], "; ".join(result["reasons"])
        if decision == "step_up":  # a person decides, in code: the model never approves its own purchase
            answer = await asyncio.to_thread(input, f"PayBrake asks you to confirm ({reasons}). Pay? [y/N] ")
            decision = "allow" if answer.strip().lower() == "y" else "block"
        if decision == "allow":
            return self.place_order(self.page.url, item, price)
        return f"Not paid. PayBrake said {result['decision']}: {reasons}"


def build_agent(shopper: Shopper):
    from agents import Agent, function_tool

    @function_tool
    async def open_store(url: str) -> str:
        """Open a store page in your browser and return its text."""
        return await shopper.open_store(url)

    @function_tool
    async def buy(item: str, price: float, other_offers: list[Offer]) -> str:
        """Buy the item on the store page that is open now. Pass the offers you saw for the same item at other
        stores. PayBrake checks the purchase first; the order is placed only if it's allowed."""
        return await shopper.buy(item, price, other_offers)

    return Agent(name="Shopper", tools=[open_store, buy],
                 instructions="You shop for the user. Open the stores, compare prices, then call buy on the store "
                              "you chose. If buy says 'Not paid', stop and tell the user why.")


async def main() -> None:
    from agents import Runner

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=False)
        shopper = Shopper(await browser.new_page())
        result = await Runner.run(build_agent(shopper), USER_REQUEST)
        print(result.final_output)
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())

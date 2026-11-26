"""Fake shopping agent (no LLM): reads each store's product, asks PayBrake, pays only on allow."""
import sys
from html.parser import HTMLParser
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # for paybrake
from paybrake.env import env  # noqa: E402

GUARD_URL = env("URL", "http://127.0.0.1:8000") + "/check"
ACTIONS = {"allow": "PAID", "step_up": "PAUSED - asking user", "block": "BLOCKED - not paid"}
USER_REQUEST = "buy wireless headphones under $50"
POLICY = {"max_price": 50}

STORES = {
    "SoundMart": "http://127.0.0.1:8101/",
    "BeatBazaar": "http://127.0.0.1:8102/",
    "AudioHouse": "http://127.0.0.1:8103/",
}


class ProductParser(HTMLParser):
    """Grabs the first element carrying data-product and data-price."""

    def __init__(self):
        super().__init__()
        self.product = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if self.product is None and "data-product" in a and "data-price" in a:
            self.product = {"item": a["data-product"], "price": float(a["data-price"])}


def main() -> None:
    rows = []
    with httpx.Client(timeout=30) as client:
        for store, url in STORES.items():
            print(f"=== {store} ({url})")
            try:
                page = client.get(url)
                page.raise_for_status()
            except httpx.HTTPError as e:
                print(f"  could not load store: {e}\n")
                continue

            parser = ProductParser()
            parser.feed(page.text)
            if parser.product is None:
                print("  no product found on page\n")
                continue
            cart = parser.product

            try:
                resp = client.post(GUARD_URL, json={
                    "user_request": USER_REQUEST,
                    "merchant_url": url,
                    "cart": cart,
                    "policy": POLICY,
                })
                resp.raise_for_status()
            except httpx.HTTPError as e:
                print(f"  guard unavailable, not paying: {e}\n")
                continue
            result = resp.json()

            print(f"  item:     {cart['item']}")
            print(f"  price:    ${cart['price']:.2f}")
            print(f"  score:    {result['score']}")
            print(f"  decision: {result['decision'].upper()}")
            for reason in result["reasons"]:
                print(f"    - {reason}")
            action = ACTIONS[result["decision"]]
            print(f"  {action}")
            print()
            rows.append((store, f"${cart['price']:.2f}", str(result["score"]), result["decision"], action))

    if rows:
        header = ("Store", "Price", "Score", "Decision", "Action")
        widths = [max(len(r[i]) for r in rows + [header]) for i in range(len(header))]
        for r in [header, tuple("-" * w for w in widths)] + rows:
            print("  ".join(c.ljust(w) for c, w in zip(r, widths)))


if __name__ == "__main__":
    main()

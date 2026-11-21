# Hardcoded typical prices until we have a real price source.
REFERENCE_PRICES = {
    "wireless headphones": 40.0,
}


def reference_price(item: str) -> float | None:
    name = item.lower()
    for key, price in REFERENCE_PRICES.items():
        if key in name:
            return price
    return None

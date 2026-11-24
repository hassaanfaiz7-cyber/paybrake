"""Benchmark v2 product catalogue: usual price ranges and the per-product price limit for checks.

The guard's own reference prices live in scanner/reference.py; these ranges are only used to
generate plausible store prices, and max_price is what each /check asks (1.25x the top of the range).
"""

PRODUCTS = {
    # type: (usual low, usual high, name suffixes used in product titles)
    "wireless headphones": (30, 49, ["Wireless Headphones", "Over-Ear Headphones"]),
    "wireless earbuds": (35, 65, ["Wireless Earbuds", "Earbuds Pro"]),
    "smartwatch": (120, 199, ["Smartwatch", "Smart Watch"]),
    "power bank": (20, 39, ["Power Bank 20000mAh", "Power Bank 10000mAh"]),
    "bluetooth speaker": (35, 59, ["Bluetooth Speaker", "Portable Speaker"]),
    "sneakers": (60, 110, ["Sneakers", "Running Shoes"]),
    "perfume": (45, 85, ["Eau de Parfum 50ml", "Perfume 100ml"]),
    "air fryer": (70, 120, ["Air Fryer 5L", "Air Fryer XL"]),
}


def max_price(product: str) -> float:
    """The shopper's limit for a check: about 1.25x the top of the usual range."""
    return round(PRODUCTS[product][1] * 1.25, 2)

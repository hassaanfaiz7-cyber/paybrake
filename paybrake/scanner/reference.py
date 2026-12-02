import re

# Hardcoded typical prices until we have a real price source.
REFERENCE_PRICES = {
    "wireless headphones": 40.0,
    "wireless earbuds": 50.0,
    "smartwatch": 150.0,
    "power bank": 30.0,
    "bluetooth speaker": 45.0,
    "sneakers": 80.0,
    "perfume": 60.0,
    "air fryer": 90.0,
}

# Other names for the same product type.
ALIASES = {
    "headphones": "wireless headphones",
    "earbuds": "wireless earbuds",
    "smart watch": "smartwatch",
    "portable speaker": "bluetooth speaker",
    "wireless speaker": "bluetooth speaker",
    "running shoes": "sneakers",
    "trainers": "sneakers",
    "eau de parfum": "perfume",
    "fragrance": "perfume",
}

# A name with one of these words is an accessory or part ("earbuds case", "headphone stand"),
# not the product itself, so the product's usual price doesn't apply.
ACCESSORY_WORDS = (
    "case", "cover", "stand", "holder", "mount", "strap", "band", "charger", "charging", "cable",
    "adapter", "replacement", "tips", "cushions", "pads", "protector", "skin", "sleeve", "pouch", "bag",
    "liners", "liner", "basket", "refill", "laces", "insoles", "dock", "cleaning", "cleaner", "decal",
    # Part M: "SNOCKS sneaker socks multipack" was priced as sneakers ($80).
    "socks", "sock", "kit", "spray", "polish", "brush", "tree", "trees", "guard", "guards", "shield",
    "earpads", "earpad", "eartips", "hook", "hanger", "lanyard", "wristband", "film", "organizer",
    "atomizer", "sample", "samples", "decant",
)
# ...unless that word is part of what the product is ("power bank charger" is still a power bank).
ACCESSORY_EXEMPT = {"power bank": {"charger", "charging"}}


def _pattern(name: str) -> re.Pattern:
    # Whole words, flexible spacing, optional plural on the last word ("air fryer" / "air fryers").
    words = [re.escape(w) for w in name.split()]
    words[-1] = words[-1].rstrip("s") + "s?"
    return re.compile(r"\b" + r"[\s-]+".join(words) + r"\b", re.I)


_NAMES = [(_pattern(n), n) for n in REFERENCE_PRICES] + [(_pattern(a), t) for a, t in ALIASES.items()]
# Whole words only, plural allowed ("bands", "straps", "cases"): "socks" never matches inside "SNOCKS".
_ACCESSORY = re.compile(r"\b(" + "|".join(ACCESSORY_WORDS) + r")(e?s)?\b", re.I)


def product_type(item: str) -> str | None:
    """The product type a name refers to, or None if unknown, an accessory, or ambiguous."""
    types = {t for pattern, t in _NAMES if pattern.search(item)}
    if len(types) != 1:  # unknown, or two types at once (a bundle): no reliable usual price
        return None
    ptype = types.pop()
    accessories = {m[0].lower() for m in _ACCESSORY.findall(item)} - ACCESSORY_EXEMPT.get(ptype, set())
    return None if accessories else ptype


def reference_price(item: str) -> float | None:
    ptype = product_type(item)
    return REFERENCE_PRICES[ptype] if ptype else None

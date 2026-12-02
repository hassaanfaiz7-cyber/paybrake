import pytest

from paybrake.scanner import scan as scan_mod
from paybrake.scanner.reference import product_type, reference_price
from paybrake.scanner.score import score


@pytest.mark.parametrize("name, expected", [
    ("Nimbus Wireless Headphones", 40.0),
    ("Over-ear headphones", 40.0),
    ("Wireless Earbuds Pro", 50.0),
    ("Aero Smart Watch", 150.0),
    ("Smartwatch Series 4", 150.0),
    ("Power Bank 20000mAh", 30.0),
    ("Power bank charger 10000mAh", 30.0),   # "charger" is part of what a power bank is
    ("Portable Bluetooth Speaker", 45.0),
    ("Trail Running Shoes", 80.0),
    ("Classic Sneakers", 80.0),
    ("Eau de Parfum 50ml", 60.0),
    ("Air Fryer XL 5.5L", 90.0),
])
def test_known_products(name, expected):
    assert reference_price(name) == expected


@pytest.mark.parametrize("name", [
    "Earbuds case",                       # accessory for earbuds, not earbuds
    "Charging case for wireless earbuds",
    "Headphone stand",                    # must not get the headphones price
    "Replacement ear pads for headphones",
    "Smartwatch band",
    "Smart watch charger",
    "Air fryer liners",
    "Sneaker cleaning kit",
    "Perfume travel refill bottle",
    "Smartwatch and earbuds bundle",      # two product types: no single usual price
])
def test_near_miss_names_get_no_reference_price(name):
    assert reference_price(name) is None


@pytest.mark.parametrize("name", ["Garden hose", "Desk lamp", "Mystery box", ""])
def test_unknown_products_get_no_reference_price(name):
    assert product_type(name) is None and reference_price(name) is None


def test_unknown_product_gets_no_price_points():
    # A $1 garden hose must not score as "too cheap": no reference price means no price signal at all.
    features = scan_mod.empty_features() | {
        "page_fetched": True, "has_contact_page": True, "has_return_policy": True, "price_ratio": None}
    assert score(features) == 0
    assert not any(s.startswith("Price is") for s in scan_mod.describe(features))


@pytest.mark.parametrize("name", [
    "SNOCKS sneaker socks multipack",     # Part M holdout: was priced as sneakers ($80)
    "Sneaker socks 6-pack", "Sneaker laces", "Sneaker cleaning kit", "Shoe tree for sneakers",
    "Sneaker crease guards", "Sneaker protector spray", "Smartwatch bands 3-pack", "Smartwatch straps",
    "Smartwatch charger", "Earbuds cases", "Headphone earpads", "Headphone stands", "Perfume sample set",
    "Perfume travel atomizer", "Bluetooth speaker cover", "Air fryer liners",
])
def test_accessories_never_get_the_parent_price(name):
    assert reference_price(name) is None


@pytest.mark.parametrize("name, expected", [
    ("SNOCKS Sneakers", 80.0),            # the brand name alone isn't an accessory word
    ("Socksless running shoes", 80.0),    # whole words: "socksless" isn't "socks"
    ("Power bank chargers 10000mAh", 30.0),
])
def test_word_boundaries(name, expected):
    assert reference_price(name) == expected

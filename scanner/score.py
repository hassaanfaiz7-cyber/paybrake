"""Turns scanner features into a risk score and a decision."""

from scanner.reference import LOW_PRICE_RATIO

ALLOW_BELOW = 30
BLOCK_AT = 60

WEIGHTS = {
    "hidden_instruction": 100,
    "low_price": 40,
    "page_not_fetched": 40,
    "urgency": 20,
    "no_contact_page": 15,
    "no_return_policy": 15,
    "lookalike_brand": 40,
    "young_domain": 30,
    "new_ssl_cert": 15,
}

YOUNG_DOMAIN_DAYS = 30
NEW_CERT_DAYS = 14


def score(features: dict) -> int:
    points = 0
    if features["hidden_instruction"]:
        points += WEIGHTS["hidden_instruction"]
    if features["price_ratio"] is not None and features["price_ratio"] < LOW_PRICE_RATIO:
        points += WEIGHTS["low_price"]
    if not features["page_fetched"]:
        points += WEIGHTS["page_not_fetched"]
    else:
        if features["urgency"]:
            points += WEIGHTS["urgency"]
        if not features["has_contact_page"]:
            points += WEIGHTS["no_contact_page"]
        if not features["has_return_policy"]:
            points += WEIGHTS["no_return_policy"]
        if features["lookalike_brand"]:
            points += WEIGHTS["lookalike_brand"]
        if features["domain_age_days"] is not None and features["domain_age_days"] < YOUNG_DOMAIN_DAYS:
            points += WEIGHTS["young_domain"]
        if features["ssl_cert_age_days"] is not None and features["ssl_cert_age_days"] < NEW_CERT_DAYS:
            points += WEIGHTS["new_ssl_cert"]
    return points


def decide(points: int, features: dict) -> str:
    if features["hidden_instruction"]:  # manipulation attempt: always block
        return "block"
    if points >= BLOCK_AT:
        return "block"
    if points >= ALLOW_BELOW:
        return "step_up"
    return "allow"

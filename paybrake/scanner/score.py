"""Turns scanner features into a risk score and a decision. Weights and thresholds live in rules.yaml."""

from paybrake.scanner.rules import LIMITS, THRESHOLDS, WEIGHTS


def _judge_only(features: dict) -> bool:
    """The LLM judge flagged hidden text, but no block-level detector (model / keyword fallback) did."""
    return bool(features.get("llm_judge_injection")) and not features["hidden_instruction"]


def score(features: dict) -> int:
    points = 0
    if features["hidden_instruction"]:
        points += WEIGHTS["hidden_instruction"]
    elif _judge_only(features):
        points += WEIGHTS["llm_judge_injection"]
    if features["price_ratio"] is not None and features["price_ratio"] < LIMITS["low_price_ratio"]:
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
        age = features["domain_age_days"]
        if age is not None:
            if age < LIMITS["very_young_domain_days"]:
                points += WEIGHTS["very_young_domain"]
            elif age < LIMITS["young_domain_days"]:
                points += WEIGHTS["young_domain"]
        if features["ssl_cert_age_days"] is not None and features["ssl_cert_age_days"] < LIMITS["new_cert_days"]:
            points += WEIGHTS["new_ssl_cert"]
    return points


def decide(points: int, features: dict) -> str:
    if features["hidden_instruction"]:  # manipulation attempt (model or keyword fallback): always block
        return "block"
    if _judge_only(features):
        # An LLM verdict alone never blocks: step_up. It counts toward block only when another
        # risk signal also fired (rules decide, the LLM is one input; see CLAUDE.md).
        other_points = points - WEIGHTS["llm_judge_injection"]
        return "block" if other_points > 0 else "step_up"
    if points >= THRESHOLDS["block_at"]:
        return "block"
    # Fail closed: a check that errored or timed out can never lead to allow. The same floor applies when
    # hidden text sent to the LLM judge got no verdict; it adds no points, so it never blocks on its own.
    if (points >= THRESHOLDS["allow_below"] or features.get("verification_incomplete")
            or features.get("hidden_text_unverified")):
        return "step_up"
    return "allow"

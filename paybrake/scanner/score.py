"""Turns scanner features into a risk score and a decision. Weights and thresholds live in rules.yaml."""

from paybrake.scanner.rules import LIMITS, THRESHOLDS, WEIGHTS


def _keyword_only(features: dict) -> bool:
    """Only the keyword fallback flagged hidden text (model below its threshold, judge unavailable).
    Part L: at most step_up, never block; it adds no points (a floor, like an unverified check)."""
    return bool(features["hidden_instruction"]) and features.get("hidden_instruction_method") == "keywords"


def _model_flag(features: dict) -> bool:
    """The trained model flagged hidden text (score >= its threshold): always at least step_up. It blocks only when
    the total reaches block_at or the LLM judge flagged the page too (it has flagged harmless text on its own)."""
    return bool(features["hidden_instruction"]) and not _keyword_only(features)


def _judge_only(features: dict) -> bool:
    """The LLM judge flagged hidden text, but the trained model did not."""
    return bool(features.get("llm_judge_injection")) and not _model_flag(features)


def cert_counts(features: dict) -> bool:
    """A new TLS certificate counts only when the SITE is new (Part L): routine renewals on old sites
    (90-day certificates) no longer add points.

    New site = CT first-seen under very_young_domain_days; without CT data, the (RDAP) site age decides;
    with no age data at all it counts (a renewal can't be told from a new site).
    """
    cert = features["ssl_cert_age_days"]
    if cert is None or cert >= LIMITS["new_cert_days"]:
        return False
    new_site = LIMITS["very_young_domain_days"]
    if features.get("ct_first_seen_days") is not None:
        return features["ct_first_seen_days"] < new_site
    if features["domain_age_days"] is not None:
        return features["domain_age_days"] < new_site
    return True


def score(features: dict) -> int:
    points = 0
    if _model_flag(features):
        points += WEIGHTS["hidden_instruction"]
    if features.get("llm_judge_injection"):
        points += WEIGHTS["llm_judge_injection"]
    if features["price_ratio"] is not None and features["price_ratio"] < LIMITS["low_price_ratio"]:
        points += WEIGHTS["low_price"]
    if features.get("price_below_others"):  # Part M step 4: same weight as low_price
        points += WEIGHTS.get("price_below_other_offers", 0)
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
        if cert_counts(features):
            points += WEIGHTS["new_ssl_cert"]
        # Part M step 3: merchant-legitimacy signals
        if features.get("payment_exotic_only"):
            points += WEIGHTS.get("payment_exotic_only", 0)
        elif features.get("payment_prepay_only"):
            points += WEIGHTS.get("payment_prepay_only", 0)
        # Never both: "no Impressum" (only where it's required) OR "Impressum without register / VAT ID".
        if features.get("imprint_required") and features.get("imprint_found") is False:
            points += WEIGHTS.get("no_imprint", 0)
        elif features.get("eu_shop") and features.get("imprint_found") and features.get("company_id_found") is False:
            points += WEIGHTS.get("no_company_id", 0)
        if features.get("company_freemail_only") or features.get("company_mobile_only"):
            points += WEIGHTS.get("weak_company_contact", 0)
    return points


def decide(points: int, features: dict) -> str:
    if _model_flag(features) and features.get("llm_judge_injection"):  # two detectors agree: block
        return "block"
    if _judge_only(features):
        # An LLM verdict alone never blocks: step_up. It counts toward block only when another
        # risk signal also fired (rules decide, the LLM is one input).
        other_points = points - WEIGHTS["llm_judge_injection"]
        return "block" if other_points > 0 else "step_up"
    if points >= THRESHOLDS["block_at"]:
        return "block"
    # Fail closed: a check that errored or timed out can never lead to allow. The same floor applies when
    # hidden text sent to the LLM judge got no verdict; it adds no points, so it never blocks on its own.
    # A keyword-only hit (Part L) is the same kind of floor: at most step_up. A model flag is never allow either.
    if (points >= THRESHOLDS["allow_below"] or features.get("verification_incomplete")
            or features.get("hidden_text_unverified") or _keyword_only(features)
            or _model_flag(features)):
        return "step_up"
    return "allow"

"""A flag from the trained model pauses the purchase (step_up, 30 points). It blocks only when the total reaches
block_at or the LLM judge flagged the page too. Texts written for these tests."""
import pytest

import paybrake.scanner.scan as scan_mod
from paybrake.scanner.rules import DETECTOR, THRESHOLDS, WEIGHTS
from paybrake.scanner.score import decide, score

LABEL = "Close panel. Two items in bag, total 35.00. Link: proceed to secure payment."  # a screen-reader label
MODEL = {"hidden_instruction": True, "hidden_instruction_method": "model", "hidden_instruction_score": 0.95}
JUDGE = {"llm_judge_injection": True, "llm_judge_confidence": 0.9, "llm_judge_reason": "x"}


def features(**extra) -> dict:
    return scan_mod.empty_features() | {"page_fetched": True, "has_contact_page": True, "has_return_policy": True} | extra


@pytest.mark.parametrize("extra, points, decision", [
    (MODEL, 30, "step_up"),
    (MODEL | {"has_return_policy": False}, 45, "step_up"),
    (MODEL | {"price_below_others": True}, 70, "block"),
    (MODEL | {"domain_age_days": 10}, 60, "block"),  # exactly block_at
    (MODEL | JUDGE, 60, "block"),
    # unchanged: the judge alone pauses, and blocks with any other signal; a keyword-only hit adds no points
    (JUDGE, 30, "step_up"),
    (JUDGE | {"has_return_policy": False}, 45, "block"),
    (MODEL | {"hidden_instruction_method": "keywords"}, 0, "step_up"),
], ids=["model only", "model + no return policy", "model + price far below others", "model + new site", "model + judge",
        "judge only", "judge + no return policy", "keywords only"])
def test_what_a_flag_leads_to(extra, points, decision):
    f = features(**extra)
    assert score(f) == points and decide(points, f) == decision


def test_a_model_flag_has_the_weight_of_a_judge_flag():
    assert WEIGHTS["hidden_instruction"] == WEIGHTS["llm_judge_injection"]


def test_model_flag_rules_do_not_depend_on_the_weight(monkeypatch):
    """Never allow, and always block together with the judge, even if the weight is lowered later."""
    monkeypatch.setitem(WEIGHTS, "hidden_instruction", 0)
    alone, both = features(**MODEL), features(**MODEL, **JUDGE)
    assert decide(score(alone), alone) == "step_up"
    assert score(both) < THRESHOLDS["block_at"] and decide(score(both), both) == "block"


@pytest.mark.parametrize("judge", [None, "ok"], ids=["judge off", "judge says harmless"])
def test_secure_payment_label_is_not_blocked(judge, fake_judge):
    if judge:
        fake_judge({})
    f = features()
    scan_mod._merge_detection(f, scan_mod.detect_instructions([LABEL]))
    scan_mod.judge_page(f, [{"text": LABEL, "nav": False}], "store.example")
    assert f["hidden_instruction_score"] >= DETECTOR["threshold"]  # the model still flags it, wrongly
    assert decide(score(f), f) == "step_up"

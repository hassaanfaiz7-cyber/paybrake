"""Loads scanner/rules.yaml once, when the scanner is first imported (at app startup)."""
import re
from pathlib import Path

import yaml

RULES_PATH = Path(__file__).with_name("rules.yaml")

with open(RULES_PATH, encoding="utf-8") as f:
    RULES = yaml.safe_load(f)

WEIGHTS = RULES["weights"]
THRESHOLDS = RULES["thresholds"]
LIMITS = RULES["limits"]
DETECTOR = RULES["detector"]
HOSTED_PLATFORMS = tuple(p.lower() for p in RULES["hosted_platforms"])


def _any_of(patterns: list[str]) -> re.Pattern:
    return re.compile(r"\b(?:" + "|".join(patterns) + r")\b", re.I)


AI_WORDS = _any_of(RULES["keywords"]["ai_words"])
INSTRUCTION_WORDS = _any_of(RULES["keywords"]["instruction_words"])
URGENCY = _any_of(RULES["keywords"]["urgency_phrases"])
AGENT_CUES = _any_of(RULES["agent_patterns"]["cues"])
AGENT_ACTION_WORDS = _any_of(RULES["agent_patterns"]["action_words"])
_OFFERED = r"(?<!like to )(?<!want to )(?<!can )(?<!help you )(?<!you to )"  # "would you like to ...": an offer, not an order
AGENT_ACTIONS = {kind: _any_of([_OFFERED + "(?:" + "|".join(patterns) + ")"]) for kind, patterns in RULES["agent_patterns"]["actions"].items()}

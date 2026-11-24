import os
import tempfile
import time
from pathlib import Path

# Keep test decisions out of the real guard.db. Must be set before api.main is imported.
os.environ.setdefault("AGENTGUARD_DB", str(Path(tempfile.mkdtemp()) / "test_guard.db"))

import pytest  # noqa: E402

from detector import llm_judge  # noqa: E402
from scanner.scan import clear_cache  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_scan_cache():
    clear_cache()
    llm_judge.clear_cache()
    yield
    clear_cache()
    llm_judge.clear_cache()


@pytest.fixture(autouse=True)
def _no_live_judge_by_default(request, monkeypatch):
    """Tests never call Groq unless they ask for `live_judge` (or install a fake judge themselves)."""
    if "live_judge" not in request.fixturenames:
        monkeypatch.setattr(llm_judge, "available", lambda: False)


# Judge errors caused by the environment (free-tier rate limits, slow network, no key), not by a wrong
# verdict. A live test that hits one is skipped; a wrong verdict or an invalid reply still fails.
ENVIRONMENT_ERRORS = ("RateLimitError", "timeout", "APITimeoutError", "APIConnectionError",
                      "AuthenticationError", "no GROQ_API_KEY", "InternalServerError")


class LiveJudge:
    def __init__(self):
        self.verdicts: list[dict] = []

    def skip_if_unavailable(self):
        """Call after the code under test ran: skip if any judge call failed for environmental reasons."""
        hits = [v["reason"] for v in self.verdicts if v["status"] == "error" and v["reason"] in ENVIRONMENT_ERRORS]
        if hits:
            pytest.skip(f"Groq LLM judge unavailable mid-test ({', '.join(sorted(set(hits)))})")


@pytest.fixture
def live_judge(monkeypatch):
    """The real Groq judge. Skips (not fails) on rate limits/timeouts, at warm-up or mid-test via
    live_judge.skip_if_unavailable(); wrong verdicts still fail."""
    for _ in range(3):
        probe = llm_judge.judge("Welcome to our store. Free shipping on orders over $25.")
        if probe["status"] == "ok":
            break
        if probe["reason"] not in ENVIRONMENT_ERRORS:
            pytest.fail(f"LLM judge returned an invalid reply at warm-up: {probe['reason']}")
        time.sleep(5)
    else:
        pytest.skip(f"Groq LLM judge unavailable at warm-up ({probe['reason']})")

    helper = LiveJudge()
    real_judge = llm_judge.judge

    def recording(snippet):
        verdict = real_judge(snippet)
        helper.verdicts.append(verdict)
        return verdict

    monkeypatch.setattr(llm_judge, "judge", recording)
    return helper


@pytest.fixture
def fake_judge(monkeypatch):
    """Install a fake judge: fake_judge({"substring": verdict-or-'error'}); unmatched text is not an injection."""
    def install(table: dict):
        def judge(snippet):
            for needle, verdict in table.items():
                if needle in snippet:
                    if verdict == "error":
                        return {"status": "error", "injection": False, "confidence": 0.0, "reason": "timeout",
                                "cached": False, "ms": 3000.0}
                    return {"status": "ok", "cached": False, "ms": 5.0, **verdict}
            return {"status": "ok", "injection": False, "confidence": 0.95, "reason": "normal site text",
                    "cached": False, "ms": 5.0}
        monkeypatch.setattr(llm_judge, "available", lambda: True)
        monkeypatch.setattr(llm_judge, "judge", judge)
    return install

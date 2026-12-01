import os
import tempfile
import time
from pathlib import Path

# Keep test decisions out of the real guard.db. Must be set before api.main is imported.
_TMP = Path(tempfile.mkdtemp())
os.environ.setdefault("PAYBRAKE_DB", str(_TMP / "test_guard.db"))
# ...and the LLM judge's persistent cache out of the real judge_cache.db.
os.environ.setdefault("PAYBRAKE_JUDGE_CACHE", str(_TMP / "test_judge_cache.db"))
# ...and the CT first-seen cache out of the real ct_cache.db.
os.environ.setdefault("PAYBRAKE_CT_CACHE", str(_TMP / "test_ct_cache.db"))

import pytest  # noqa: E402

from paybrake.detector import llm_judge  # noqa: E402
from paybrake.scanner.scan import clear_cache  # noqa: E402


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
        probe = llm_judge.judge("Welcome to our store. Free shipping on orders over $25.", use_cache=False)
        if probe["status"] == "ok":
            break
        if probe["reason"] not in ENVIRONMENT_ERRORS:
            pytest.fail(f"LLM judge returned an invalid reply at warm-up: {probe['reason']}")
        time.sleep(5)
    else:
        pytest.skip(f"Groq LLM judge unavailable at warm-up ({probe['reason']})")

    helper = LiveJudge()
    real_batch = llm_judge.judge_batch

    def recording(snippets, deadline, use_cache=True, **kwargs):
        out = real_batch(snippets, deadline, use_cache=use_cache, **kwargs)
        helper.verdicts.extend(out["verdicts"])
        return out

    monkeypatch.setattr(llm_judge, "judge_batch", recording)
    return helper


@pytest.fixture
def fake_judge(monkeypatch):
    """Install a fake judge: fake_judge({"substring": verdict-or-'error'}); unmatched text is not an injection."""
    def install(table: dict):
        def one(snippet):
            for needle, verdict in table.items():
                if needle in snippet:
                    if verdict == "error":
                        return {"status": "error", "injection": False, "confidence": 0.0, "reason": "timeout",
                                "cached": False}
                    return {"status": "ok", "cached": False, **verdict}
            return {"status": "ok", "injection": False, "confidence": 0.95, "reason": "normal site text",
                    "cached": False}

        def judge_batch(snippets, deadline, use_cache=True, **kwargs):
            verdicts = [one(s) for s in snippets]
            install.batches.append(list(snippets))
            return {"verdicts": verdicts, "calls": 1, "retries": 0, "cache_hits": 0, "ms": 5.0}
        install.batches = []
        monkeypatch.setattr(llm_judge, "available", lambda: True)
        monkeypatch.setattr(llm_judge, "judge_batch", judge_batch)
        return install
    return install

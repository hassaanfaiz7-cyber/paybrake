import os
import tempfile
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


@pytest.fixture
def live_judge():
    """The real Groq judge; skips the test if no working key is available (e.g. offline or no .env)."""
    if not llm_judge.warm_up():  # also opens the connection, like the API does at startup
        pytest.skip("Groq LLM judge unavailable (no working GROQ_API_KEY, offline or rate-limited)")
    return llm_judge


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

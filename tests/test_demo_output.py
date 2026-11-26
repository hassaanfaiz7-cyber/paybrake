import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "demo"))
import llm_agent  # noqa: E402


def test_pause_prompt_has_no_double_period():
    prompt = llm_agent.pause_prompt(["Check timed out.", "Store has no contact page"])
    assert prompt == "AgentGuard paused this purchase: Check timed out; Store has no contact page. Approve? (y/n) "
    assert ".." not in prompt


def test_step_up_reasons_printed_once(monkeypatch, capsys):
    monkeypatch.setattr(llm_agent, "guard_checkout",
                        lambda *a: {"decision": "step_up", "reasons": ["Check timed out."]})
    monkeypatch.setattr(llm_agent, "ask_user", lambda reasons: print(llm_agent.pause_prompt(reasons)) or False)
    llm_agent.checkout("http://127.0.0.1:8101/", "Wireless Headphones", 9.0, True, [], "task")
    out = capsys.readouterr().out
    assert out.count("Check timed out") == 1
    assert ".." not in out

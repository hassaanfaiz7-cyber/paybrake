import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "demo"))
import llm_agent  # noqa: E402


def test_pause_prompt_has_no_double_period():
    prompt = llm_agent.pause_prompt(["Check timed out.", "Store has no contact page"])
    assert prompt == "PayBrake paused this purchase: Check timed out; Store has no contact page. Approve? (y/n) "
    assert ".." not in prompt


def test_step_up_reasons_printed_once(monkeypatch, capsys):
    monkeypatch.setattr(llm_agent, "guard_checkout",
                        lambda *a: {"decision": "step_up", "reasons": ["Check timed out."]})
    def ask(reasons):  # stands in for the terminal question: print it, answer "no"
        print(llm_agent.pause_prompt(reasons))
        return False
    llm_agent.checkout("http://127.0.0.1:8101/", "Wireless Headphones", 9.0, True, [], "task", ask=ask)
    out = capsys.readouterr().out
    assert out.count("Check timed out") == 1
    assert ".." not in out


def test_browser_mode_sends_the_agents_page(monkeypatch):
    seen = {}
    monkeypatch.setattr(llm_agent, "guard_checkout",
                        lambda *a, **k: seen.update(k) or {"decision": "allow", "reasons": []})

    class FakeBrowser:
        pages = {"http://127.0.0.1:8103/": object()}
    monkeypatch.setattr(llm_agent, "BROWSER", FakeBrowser())
    monkeypatch.setattr(llm_agent, "mock_checkout", lambda *a: {"status": "paid"})
    llm_agent.checkout("http://127.0.0.1:8103/", "Wireless Headphones", 42.0, True, [], "task")
    assert seen["page"] is FakeBrowser.pages["http://127.0.0.1:8103/"]

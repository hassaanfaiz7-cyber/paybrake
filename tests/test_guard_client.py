import agentguard_client.guard as guard


def test_guard_unreachable_fails_closed(monkeypatch):
    monkeypatch.setattr(guard, "GUARD_URL", "http://127.0.0.1:9/check")  # nothing listens here
    result = guard.guard_checkout("buy headphones", "http://127.0.0.1:8101/", "Headphones", 9.0, 50)
    assert result["decision"] == "step_up"
    assert result["reasons"]

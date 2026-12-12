"""The framework examples (examples/): the agent's own page goes to PayBrake as evidence, other_offers go with it,
and money moves only on allow or a user-approved step_up. Browser Use and the OpenAI Agents SDK are mocked."""
import asyncio
import importlib.util
import sys
import types
from pathlib import Path

import pytest

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, EXAMPLES / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakePage:
    def __init__(self, url):
        self.url = url


def fake_guard(decision, calls):
    async def guard(user_request, url, item, price, max_price, currency="USD", page=None, other_offers=None):
        calls.append({"url": url, "page": page, "max_price": max_price, "other_offers": other_offers})
        return {"decision": decision, "reasons": [f"reason for {decision}"]}
    return guard


OFFERS = [{"url": "https://a.example/p", "price": 45.0, "currency": "USD"},
          {"url": "https://b.example/p", "price": 47.0, "currency": "USD"}]


# --- Browser Use example -------------------------------------------------------------------------------------

@pytest.mark.parametrize("decision, answer, pays", [("allow", "", True), ("block", "", False),
                                                    ("step_up", "y", True), ("step_up", "n", False)])
def test_browser_use_check_uses_the_agents_tab(monkeypatch, decision, answer, pays):
    ex = load("browser_use_example")
    calls = []
    monkeypatch.setattr(ex, "guard_checkout_async", fake_guard(decision, calls))
    monkeypatch.setattr("builtins.input", lambda prompt="": answer)
    store_tab, other_tab = FakePage("https://shop.example/p/1"), FakePage("https://other.example/")
    context = types.SimpleNamespace(pages=[store_tab, other_tab])
    out = asyncio.run(ex.check_before_paying(context, "https://shop.example/p/1", "Headphones", 42.0, OFFERS))
    assert out.startswith("PAY") is pays
    assert calls[0]["page"] is store_tab and calls[0]["other_offers"] == OFFERS
    assert calls[0]["max_price"] == ex.MAX_PRICE  # the limit comes from code, not from the model


# --- OpenAI Agents SDK example ---------------------------------------------------------------------------------

@pytest.mark.parametrize("decision, answer, pays", [("allow", "", True), ("block", "", False),
                                                    ("step_up", "y", True), ("step_up", "", False)])
def test_openai_agents_buy_pays_only_when_allowed(monkeypatch, decision, answer, pays):
    ex = load("openai_agents_example")
    calls, orders = [], []
    monkeypatch.setattr(ex, "guard_checkout_async", fake_guard(decision, calls))
    monkeypatch.setattr("builtins.input", lambda prompt="": answer)
    page = FakePage("https://shop.example/p/1")
    shopper = ex.Shopper(page, place_order=lambda url, item, price: orders.append(item) or "Order placed")
    out = asyncio.run(shopper.buy("Headphones", 42.0, [ex.Offer(**o) for o in OFFERS]))
    assert bool(orders) is pays and (out == "Order placed") is pays
    assert calls[0]["page"] is page and calls[0]["other_offers"] == OFFERS


def test_openai_agents_wiring_with_the_sdk_mocked(monkeypatch):
    built = {}
    agents = types.ModuleType("agents")
    agents.function_tool = lambda fn: fn
    agents.Agent = lambda **kw: built.update(kw) or kw
    monkeypatch.setitem(sys.modules, "agents", agents)
    ex = load("openai_agents_example")
    ex.build_agent(ex.Shopper(FakePage("https://shop.example/")))
    assert [t.__name__ for t in built["tools"]] == ["open_store", "buy"]

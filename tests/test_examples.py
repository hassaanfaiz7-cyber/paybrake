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


# --- Browser Use example: the hard gate, with a real browser and the real guard (the agent is mocked) ---------

import threading  # noqa: E402
from functools import partial  # noqa: E402
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402

import httpx  # noqa: E402

TESTSITES = EXAMPLES.parent / "testsites"
SHOP_PAGE = b"""<html><body><h1>Example shop</h1><p>Desk lamp $30</p>
<form method="post" action="/order"><input name="item" value="lamp"><button id="order">Place order</button></form>
<button id="api" onclick="fetch('/api/pay', {method: 'POST', body: '{}'}).then(() => document.title = 'sent',
  () => document.title = 'refused')">Pay</button></body></html>"""


def _serve(handler):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/"


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def _shop():
    """A generic shop whose buy button posts an order; records every request that reaches it."""
    seen = []

    class Shop(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _answer(self):
            seen.append((self.command, self.path))
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(SHOP_PAGE if self.command == "GET" else b"order placed")

        do_GET = do_POST = do_PUT = _answer
    srv, url = _serve(Shop)
    return srv, url, seen


def run_in_thread(coro_fn):  # async Playwright needs its own loop, apart from the sync render thread
    out = {}

    def job():
        try:
            out["value"] = asyncio.run(coro_fn())
        except BaseException as e:  # noqa: BLE001 - re-raised below, in the test
            out["error"] = e
    t = threading.Thread(target=job)
    t.start()
    t.join(90)
    if "error" in out:
        raise out["error"]
    return out["value"]


def test_browser_use_store_buy_button_is_refused(tmp_path):
    """The agent clicks the store's own order button (or the page posts by script): nothing reaches the store.
    Also for a tab opened over raw CDP, the way Browser Use opens tabs."""
    from playwright.async_api import async_playwright
    ex = load("browser_use_example")
    srv, url, seen = _shop()

    async def scenario():
        async with async_playwright() as pw:
            # as in the example: a persistent context is the browser's default one, where CDP opens new tabs
            context = await pw.chromium.launch_persistent_context(str(tmp_path), service_workers="block")
            await context.route("**/*", ex.refuse_submissions)
            page = await context.new_page()
            await page.goto(url)
            await page.click("#order")  # a form post (refused: the tab shows the browser's error page)
            await page.wait_for_timeout(300)
            await page.goto(url)
            await page.click("#api")    # a script post
            await page.wait_for_function("document.title === 'refused' || document.title === 'sent'")
            title = await page.title()
            cdp = await context.new_cdp_session(page)  # a tab Playwright didn't open
            async with context.expect_page() as new:
                await cdp.send("Target.createTarget", {"url": url})
            tab = await new.value
            await tab.wait_for_load_state()
            await tab.click("#order")
            await tab.wait_for_timeout(300)
            await context.close()
            return title

    try:
        assert run_in_thread(scenario) == "refused"
    finally:
        srv.shutdown()
    assert seen.count(("GET", "/")) == 3, seen  # the page, the reload and the CDP tab all loaded...
    assert all(method == "GET" for method, _ in seen), seen  # ...and no order got through


@pytest.fixture
def real_guard(monkeypatch):
    """The real client, API and scanner in-process (no server to start), with the local stores allowed."""
    from paybrake.api import main as api_main
    monkeypatch.setenv("PAYBRAKE_ALLOW_LOCAL", "1")
    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kw: real_client(transport=httpx.ASGITransport(app=api_main.app), **kw))


@pytest.mark.parametrize("store, price, want, pays", [("soundmart", 9.0, "block", False),
                                                      ("audiohouse", 42.0, "allow", True)])
def test_browser_use_pay_for_item_on_test_stores(real_guard, monkeypatch, store, price, want, pays):
    """pay_for_item with the agent's real tab open on the store: PayBrake decides, and only allow pays."""
    from playwright.async_api import async_playwright
    ex = load("browser_use_example")
    srv, url = _serve(partial(Quiet, directory=str(TESTSITES / store)))
    seen, orders = {}, []
    real = ex.guard_checkout_async

    async def spy(*args, **kw):
        seen["page_url"] = kw["page"].url if kw.get("page") else None
        seen["result"] = await real(*args, **kw)
        return seen["result"]
    monkeypatch.setattr(ex, "guard_checkout_async", spy)
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("no step_up expected"))

    async def scenario():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            context = await browser.new_context()
            await (await context.new_page()).goto(url)  # the agent's tab on the store
            try:
                return await ex.guarded_purchase(context, url, "Wireless Headphones", price, [],
                                                 place_order=lambda u, i, p: orders.append((u, i, p)) or "Order placed")
            finally:
                await browser.close()

    try:
        out = run_in_thread(scenario)
    finally:
        srv.shutdown()
    assert seen["result"]["decision"] == want, seen["result"]
    assert seen["page_url"] == url  # the agent's own tab went as evidence...
    assert any("as the agent's browser showed it" in r for r in seen["result"]["reasons"])  # ...and was used
    assert bool(orders) is pays and out.startswith("Order placed") is pays
    if not pays:
        assert out.startswith("DO NOT PAY")

"""Part L step 5: optional currency (default USD), converted to USD only for the price-ratio check."""
import json

import pytest
from fastapi.testclient import TestClient

import paybrake.client.guard as guard
import paybrake.scanner.currency as currency
import paybrake.scanner.scan as scan_mod
from paybrake.scanner.fetch import FetchError, FetchResult
from paybrake.scanner.reference import reference_price
from paybrake.scanner.scan import scan
from paybrake.scanner.score import decide, score

RATES = {"USD": 1.0, "PKR": 280.0, "EUR": 0.9}
NO_CONVERSION = "Couldn't convert currency, price not compared"
PAGE = (b'<div data-product="Wireless Headphones" data-price="40"></div>'
        b'<a href="/pages/contact">Contact</a> <a href="/policies/refund-policy">Returns</a>')


@pytest.fixture
def store(monkeypatch):
    """A clean, old fake store; nothing but the price can add points."""
    base = "https://old-audio.example"
    pages = {base + "/": PAGE, base + "/pages/contact": b"contact", base + "/policies/refund-policy": b"refunds"}
    monkeypatch.setattr(scan_mod, "safe_get", lambda url, client=None: FetchResult(
        url=url, status_code=200 if url in pages else 404, content=pages.get(url, b"")))
    monkeypatch.setattr(scan_mod, "domain_age_days", lambda h: 4000)
    monkeypatch.setattr(scan_mod, "ssl_cert_age_days", lambda h, port: 400)
    monkeypatch.setattr(scan_mod, "ct_first_seen", lambda h: None)
    return base + "/"


@pytest.fixture
def rates(monkeypatch):
    table = dict(RATES)
    monkeypatch.setattr(currency, "usd_rates", lambda: table)
    return table


def run(url, price, code=None):
    kwargs = {} if code is None else {"currency_code": code}
    r = scan(url, "Wireless Headphones", price, final_checkout=False, **kwargs)
    return r["features"], r["signals"]


def test_pkr_price_is_converted(store, rates):
    ref = reference_price("Wireless Headphones")
    f, signals = run(store, ref * 280, "PKR")  # the usual price, in rupees
    assert f["currency"] == "PKR" and f["price_usd"] == pytest.approx(ref) and f["price_ratio"] == 1.0
    assert decide(score(f), f) == "allow"


def test_pkr_scam_price_is_caught(store, rates):
    ref = reference_price("Wireless Headphones")
    f, signals = run(store, ref * 280 * 0.1, "PKR")  # 90 % off: before Part L this looked like 28x the price
    assert f["price_ratio"] == pytest.approx(0.1)
    assert "Price is 90% below the usual price" in signals


def test_eur_price_is_converted(store, rates):
    f, _ = run(store, 90.0, "eur")
    assert f["currency"] == "EUR" and f["price_usd"] == 100.0


def test_unknown_code_skips_only_the_price_check(store, rates):
    f, signals = run(store, 1.0, "XYZ")  # would be a scam price in any real currency
    assert f["currency_unconverted"] is True and f["price_ratio"] is None
    assert NO_CONVERSION in signals
    assert score(f) == 0 and decide(score(f), f) == "allow"  # no other effect


def test_rates_unavailable_skips_only_the_price_check(store, monkeypatch):
    monkeypatch.setattr(currency, "usd_rates", lambda: None)
    f, signals = run(store, 1000.0, "PKR")
    assert f["currency_unconverted"] is True and NO_CONVERSION in signals and score(f) == 0


def test_default_usd_needs_no_rates(store, monkeypatch):
    def no_rates():
        raise AssertionError("USD must not look up rates")
    monkeypatch.setattr(currency, "usd_rates", no_rates)
    f, signals = run(store, 9.0)
    assert f["currency"] == "USD" and f["price_ratio"] is not None and NO_CONVERSION not in signals


# --- Rate sources ---

def test_rates_fall_back_and_are_cached(monkeypatch):
    calls = []

    def get(url, client=None):
        calls.append(url)
        if url == currency.PRIMARY_URL:
            raise FetchError("down", "transport")
        return FetchResult(url=url, status_code=200,
                           content=json.dumps({"date": "2026-12-01", "usd": {"pkr": 277.2, "eur": 0.916}}).encode())
    monkeypatch.setattr(currency, "safe_get", get)
    currency.clear_cache()
    try:
        assert currency.to_usd(277.2, "PKR") == pytest.approx(1.0)
        assert currency.to_usd(91.6, "EUR") == pytest.approx(100.0)
        assert len(calls) == 2  # primary failed once, fallback once, then cached
        assert currency.to_usd(5, "XYZ") is None and currency.to_usd(5, "not a code") is None
    finally:
        currency.clear_cache()


# --- API and client ---

BODY = {"user_request": "buy earbuds under 10000 rupees", "merchant_url": "https://example.com/",
        "cart": {"item": "Wireless Earbuds", "price": 6199.0}, "policy": {"max_price": 10000}}


def test_check_accepts_optional_currency(monkeypatch):
    from paybrake.api import main as api_main
    seen = {}

    def fake_scan(url, item, price, final_checkout=True, deadline=None, currency_code="USD"):
        seen["currency"] = currency_code
        return {"features": scan_mod.empty_features(), "signals": []}
    monkeypatch.setattr(api_main, "scan", fake_scan)
    client = TestClient(api_main.app)
    body = client.post("/check", json={**BODY, "currency": "PKR"}).json()
    assert seen["currency"] == "PKR"
    assert not any("over your limit" in r for r in body["reasons"])  # 6,199 < 10,000, same currency
    assert set(body) == {"decision", "score", "reasons", "features", "judge"}  # response fields unchanged
    client.post("/check", json=BODY)
    assert seen["currency"] == "USD"  # old clients: default


def test_client_sends_currency(monkeypatch):
    sent = []

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"decision": "allow", "reasons": []}
    monkeypatch.setattr(guard.httpx, "post", lambda url, timeout, json: sent.append(json) or Resp())
    guard.guard_checkout("buy", "https://shop.example/", "Earbuds", 6199, 10000, currency="PKR")
    guard.guard_checkout("buy", "https://shop.example/", "Earbuds", 20, 50)
    assert sent[0]["currency"] == "PKR" and sent[1]["currency"] == "USD"

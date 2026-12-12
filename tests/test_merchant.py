"""Part M steps 3-4: merchant-legitimacy signals and the price comparison with the agent's other offers."""
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

import paybrake.scanner.scan as scan_mod
from paybrake.scanner import currency, rules
from paybrake.scanner.merchant import (contact_quality, has_company_id, imprint_link, is_eu_shop,
                                       merchant_features, payment_methods, payment_signals)
from paybrake.scanner.scan import compare_offers, describe, empty_features, scan
from paybrake.scanner.score import decide, score

# --- payment methods ---


@pytest.mark.parametrize("text, methods", [
    ("Zahlungsarten: Vorkasse per Überweisung, 3% Rabatt", ["bank_transfer"]),
    ("Wir akzeptieren PayPal, Visa, Mastercard und Klarna", ["card", "paypal", "klarna"]),
    ("Pay with Apple Pay or Google Pay", ["wallet"]),
    ("Cash on delivery available nationwide. Bank transfer also accepted", ["bank_transfer", "cod"]),
    ("We accept Bitcoin and USDT only", ["crypto"]),
    ("Payment by Steam gift cards", ["gift_card"]),
    ("Buy a gift card for a friend", []),
    ("Payment by card or PayPal", ["card", "paypal"]),  # "by card" is a card payment, not a gift card  # selling gift cards is not paying with them
    ("Free shipping on orders over $50", []),
])
def test_payment_methods(text, methods):
    assert payment_methods(text) == methods


@pytest.mark.parametrize("methods, expected", [
    (["bank_transfer"], (True, False)),
    (["bank_transfer", "paypal"], (False, False)),
    (["bank_transfer", "cod"], (False, False)),     # cash on delivery is pay-after-delivery
    (["crypto"], (False, True)),
    (["gift_card", "crypto"], (False, True)),
    (["crypto", "card"], (False, False)),
    ([], (False, False)),                           # nothing mentioned: unknown, no signal
])
def test_payment_signals(methods, expected):
    assert payment_signals(methods) == expected


# --- imprint / company ID ---


@pytest.mark.parametrize("text, found", [
    ("Amtsgericht Musterstadt, HRB 12345", True),
    ("USt-IdNr.: DE123456789", True),
    ("UID: ATU12345678", True),
    ("Firmenbuchnummer FN 123456a", True),
    ("Inhaber: Max Beispiel, Beispielweg 1, 12345 Musterstadt", False),
])
def test_company_id(text, found):
    assert has_company_id(text) is found


def test_eu_shop_by_tld_or_language():
    assert is_eu_shop("laden.de", "")
    german = ("Jetzt bestellen und kostenlos liefern lassen. Der Versand ist für alle Artikel inkl. MwSt "
              "und die Lieferung erfolgt mit DHL. ") * 4
    assert is_eu_shop("laden.com", german)
    assert not is_eu_shop("store.com", "Free shipping on all orders, buy now and save. " * 6)


def test_imprint_link_same_host_only():
    links = [("Impressum", "/impressum"), ("Imprint", "https://other.example/imprint")]
    assert imprint_link(links, "https://laden.de/p/1") == "https://laden.de/impressum"
    assert imprint_link([("Kontakt", "/kontakt")], "https://laden.de/") is None


# --- contact quality ---


def test_company_with_freemail_only():
    assert contact_quality("Beispiel Handels GmbH, E-Mail: beispielhandel@gmail.com", "laden.de") == (True, False)
    assert contact_quality("Beispiel GmbH, info@laden.de, support@gmail.com", "laden.de") == (False, False)
    assert contact_quality("Max, beispiel@gmail.com", "laden.de") == (False, False)  # no company form


def test_company_with_mobile_only():
    assert contact_quality("Beispiel GmbH, Telefon: +49 151 23456789", "laden.de") == (False, True)
    assert contact_quality("Beispiel GmbH, Telefon: +49 30 1234567, mobil +49 151 23456789", "laden.de") == (False, False)
    assert contact_quality("Beispiel GmbH, Telefon: 0151 23456789", "laden.de") == (False, True)  # local, on a .de shop


def test_local_numbers_ignored_outside_de_at_uk():
    """Part M holdout: a Pakistani store (Pvt Ltd) was read as 'only a mobile number' from a local-format number."""
    assert contact_quality("Example Apparel (Pvt.) Ltd. Call 0161 2345678", "shop.com.pk") == (False, False)
    assert contact_quality("Example Ltd. Call 0161 2345678", "shop.co.uk") == (False, False)  # UK landline
    assert contact_quality("Example Ltd. Call 07700 900123", "shop.co.uk") == (False, True)   # UK mobile


def test_merchant_features_unknown_imprint_is_no_signal():
    f = merchant_features("Willkommen", [("Impressum", "/impressum")], [], "laden.de", None,
                          "https://laden.de/impressum", False)
    assert f["imprint_found"] is True and f["company_id_found"] is None  # couldn't read it: unknown


# --- through the scanner (local fictional stores) ---

FOOTER_OK = b'<footer><a href="/kontakt">Kontakt</a> <a href="/widerruf">Widerruf und Rueckgabe</a>'
PAGES = {
    "/vorkasse": b"<html><body><h1>Brennstoff Laden</h1><p>Kaminholz 30 kg</p>"
                 b"<p>Zahlung: Vorkasse per Bankueberweisung. 3% Rabatt.</p>" + FOOTER_OK +
                 b'<a href="/impressum">Impressum</a></footer></body></html>',
    "/paypal": b"<html><body><h1>Brennstoff Laden</h1><p>Zahlung: Vorkasse oder PayPal</p>"
               b'<img src="/v.png" alt="Visa">' + FOOTER_OK + b'<a href="/impressum-ok">Impressum</a></footer></body></html>',
    "/no-imprint": b"<html><body><h1>Brennstoff Laden</h1><p>Jetzt bestellen und kostenlos liefern lassen. Der "
                   b"Versand ist f\xc3\xbcr alle Artikel inkl. MwSt und die Lieferung erfolgt schnell. Jetzt kaufen, "
                   b"der Preis ist inkl. MwSt und der Versand kostenlos f\xc3\xbcr alle Artikel und die Zahlung "
                   b"ist sicher mit PayPal.</p>" + FOOTER_OK + b"</footer></body></html>",
    "/impressum": b"<html><body>Impressum: Brennstoff Laden GmbH, E-Mail brennstoffladen@gmail.com</body></html>",
    "/impressum-ok": b"<html><body>Impressum: Brennstoff Laden GmbH, Amtsgericht Musterstadt HRB 12345, "
                     b"info@brennstoff.example</body></html>",
    "/kontakt": b"<html><body>Kontakt</body></html>",
    "/widerruf": b"<html><body>Widerruf</body></html>",
}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = PAGES.get(self.path)
        self.send_response(200 if body else 404)
        body = body or b"not found"
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture
def local(monkeypatch):
    monkeypatch.setenv("PAYBRAKE_ALLOW_LOCAL", "1")
    monkeypatch.setattr(scan_mod, "is_eu_shop_override", None, raising=False)


def test_prepay_only_shop_with_freemail_imprint(server, local, monkeypatch):
    monkeypatch.setattr("paybrake.scanner.merchant.EU_TLDS", {"de", "1"})  # 127.0.0.1 counts as an EU domain
    r = scan(server + "/vorkasse", "Kaminholz", 20.0, final_checkout=False)
    f = r["features"]
    assert f["payment_methods"] == ["bank_transfer"] and f["payment_prepay_only"]
    assert f["imprint_found"] is True and f["company_id_found"] is False and f["company_freemail_only"]
    assert "Store only mentions prepayment by bank transfer, with no card or buyer-protected option" in r["signals"]
    assert "Store's legal notice gives no company register or VAT number" in r["signals"]
    assert "Store presents itself as a company but only gives a free e-mail address" in r["signals"]


def test_shop_with_protected_payment_and_full_imprint_is_clean(server, local, monkeypatch):
    monkeypatch.setattr("paybrake.scanner.merchant.EU_TLDS", {"de", "1"})
    f = scan(server + "/paypal", "Kaminholz", 20.0, final_checkout=False)["features"]
    assert set(f["payment_methods"]) == {"bank_transfer", "paypal", "card"}  # Visa from the logo's alt text
    assert not f["payment_prepay_only"] and f["company_id_found"] is True and not f["company_freemail_only"]


def test_german_shop_without_imprint(server, local):
    r = scan(server + "/no-imprint", "Kaminholz", 20.0, final_checkout=False)
    assert r["features"]["eu_shop"] and r["features"]["imprint_found"] is False
    assert "EU store with no legal notice (Impressum) on the page" in r["signals"]


def test_merchant_signals_from_page_evidence(local):
    evidence = {"final_url": "http://127.0.0.1:9/p", "title": "Laden", "visible_text": "Kaminholz 20,00 € Zahlung per Vorkasse",
                "hidden_snippets": [], "links": [{"text": "Kontakt", "href": "http://127.0.0.1:9/kontakt"}],
                "image_labels": ["Bitcoin"], "collector_version": "1", "captured_at": "2026-12-02T10:00:00Z"}
    f = scan("http://127.0.0.1:9/p", "Kaminholz", 20.0, page_evidence=evidence)["features"]
    assert set(f["payment_methods"]) == {"bank_transfer", "crypto"}
    assert f["payment_prepay_only"] is True  # crypto isn't buyer-protected either


def base(**kw):
    return empty_features() | {"page_fetched": True, "has_contact_page": True, "has_return_policy": True} | kw


def test_approved_merchant_weights():
    assert rules.WEIGHTS["payment_prepay_only"] == 30 and rules.WEIGHTS["payment_exotic_only"] == 40
    assert rules.WEIGHTS["weak_company_contact"] == 15
    assert rules.WEIGHTS["no_imprint"] == 30 and rules.WEIGHTS["no_company_id"] == 15
    f = base(payment_prepay_only=True)
    assert score(f) == 30 and decide(score(f), f) == "step_up"  # each alone: at most step_up
    f = base(payment_prepay_only=True, payment_exotic_only=True)
    assert score(f) == 40  # crypto/gift-card only replaces prepay-only, never both


def test_no_imprint_counts_only_where_required():
    """German-language or .de/.at/.ch: 30. Another EU shop (say .fr) with no imprint: no points."""
    assert score(base(eu_shop=True, imprint_required=True, imprint_found=False)) == 30
    assert score(base(eu_shop=True, imprint_required=False, imprint_found=False)) == 0


def test_imprint_without_company_id_is_15_and_never_stacks():
    assert score(base(eu_shop=True, imprint_required=True, imprint_found=True, company_id_found=False)) == 15
    # no imprint at all: company_id_found may also be False/None, but only the 30 counts (same missing page)
    assert score(base(eu_shop=True, imprint_required=True, imprint_found=False, company_id_found=False)) == 30
    signals = describe(base(eu_shop=True, imprint_required=True, imprint_found=False, company_id_found=False))
    assert "EU store with no legal notice (Impressum) on the page" in signals
    assert not any("company register" in s for s in signals)


@pytest.mark.parametrize("host, text, required", [
    ("laden.de", "", True), ("laden.at", "", True), ("laden.ch", "", True),
    ("boutique.fr", "Livraison gratuite pour toute commande. " * 10, False),
    ("shop.com", ("Jetzt bestellen und kostenlos liefern lassen. Der Versand ist für alle Artikel inkl. MwSt "
                  "und die Lieferung erfolgt mit DHL. ") * 4, True),
])
def test_imprint_required(host, text, required):
    f = merchant_features(text, [], [], host, None, None, False)
    assert f["imprint_required"] is required


# --- other offers (step 4) ---


def offers(*prices, cur="USD"):
    return [{"url": f"https://store{i}.example/p", "price": p, "currency": cur} for i, p in enumerate(prices)]


def test_price_far_below_other_offers():
    f = empty_features()
    assert compare_offers(f, "https://cheap.example/p", 40.0, offers(100.0, 110.0, 95.0))
    assert f["price_below_others"] and f["other_offers_used"] == 3 and f["other_offers_median"] == 100.0
    assert any(s.startswith("Price is far below the other stores you looked at") for s in describe(f | {
        "page_fetched": True, "has_contact_page": True, "has_return_policy": True}))
    assert score(f | {"page_fetched": True, "has_contact_page": True, "has_return_policy": True}) == \
        rules.WEIGHTS["low_price"]


def test_needs_two_offers_and_skips_same_site_and_bad_prices():
    f = empty_features()
    assert not compare_offers(f, "https://cheap.example/p", 10.0, offers(100.0))
    same = offers(100.0) + [{"url": "https://www.cheap.example/other", "price": 120.0, "currency": "USD"},
                            {"url": "https://x.example/", "price": 0, "currency": "USD"}]
    assert not compare_offers(f, "https://cheap.example/p", 10.0, same)


def test_fair_price_is_no_signal():
    f = empty_features()
    assert compare_offers(f, "https://ok.example/p", 60.0, offers(100.0, 110.0))
    assert not f["price_below_others"]


def test_any_currency_converted(monkeypatch):
    monkeypatch.setattr(currency, "usd_rates", lambda: {"USD": 1.0, "EUR": 0.9, "PKR": 280.0})
    f = empty_features() | {"currency": "PKR"}
    # Rs 5,000 vs about $100 elsewhere (Rs 28,000): far below.
    assert compare_offers(f, "https://shop.example.pk/p", 5000.0, offers(100.0, 90.0 / 0.9 * 1.0, cur="USD"))
    assert f["price_below_others"] and round(f["other_offers_median"]) == 28000


def test_other_offers_replace_the_reference_price(monkeypatch):
    monkeypatch.setattr(scan_mod, "_stage1", lambda url, render_future=None: (
        {k: v for k, v in empty_features().items() if k not in scan_mod.CART_FIELDS}
        | {"page_fetched": True, "has_contact_page": True, "has_return_policy": True}, None, [], []))
    # $30 wireless headphones: fine against the reference ($40), but far below what the agent saw elsewhere.
    r = scan("https://cheap.example/p", "Wireless Headphones", 30.0, final_checkout=False,
             other_offers=offers(80.0, 90.0))
    assert r["features"]["price_ratio"] is None and r["features"]["price_below_others"]
    r = scan("https://cheap.example/p2", "Wireless Headphones", 10.0, final_checkout=False)
    assert r["features"]["price_ratio"] == 0.25  # no other offers: the reference price is the fallback


def test_check_api_accepts_other_offers(monkeypatch):
    from paybrake.api import main as api_main
    seen = {}

    def fake_scan(url, item, price, final_checkout=True, deadline=None, currency_code="USD", **kw):
        seen.update(kw)
        return {"features": empty_features(), "signals": []}
    monkeypatch.setattr(api_main, "scan", fake_scan)
    body = {"user_request": "buy", "merchant_url": "https://a.example/", "cart": {"item": "x", "price": 5.0},
            "policy": {"max_price": 50}, "other_offers": offers(10.0, 12.0)}
    assert TestClient(api_main.app).post("/check", json=body).status_code == 200
    assert seen["other_offers"][0] == {"url": "https://store0.example/p", "price": 10.0, "currency": "USD"}

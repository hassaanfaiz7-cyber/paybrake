"""Part L step 3: site age from RDAP, else Certificate Transparency first-seen; a new certificate only
counts on a new site; missing age data is a visible reason, never silent."""
import json

import pytest

import paybrake.scanner.domain as domain_mod
import paybrake.scanner.scan as scan_mod
from paybrake.scanner.fetch import FetchError, FetchResult
from paybrake.scanner.scan import scan
from paybrake.scanner.score import decide, score

PAGE = (b'<div data-product="Wireless Headphones" data-price="40"></div>'
        b'<a href="/pages/contact">Contact</a> <a href="/policies/refund-policy">Returns</a>'
        b'<a href="/impressum">Impressum</a>')  # Part M: .de test stores need one, or the imprint rule fires


def scan_store(monkeypatch, host: str, rdap, ct, cert_days: int) -> dict:
    """Scan a fake https store with the given RDAP age (int, None or an exception), CT answer and cert age."""
    base = f"https://{host}"
    pages = {base + "/": PAGE, base + "/pages/contact": b"contact", base + "/policies/refund-policy": b"refunds"}

    def fake_get(url, client=None):
        return FetchResult(url=url, status_code=200 if url in pages else 404, content=pages.get(url, b""))

    def rdap_age(h):
        if isinstance(rdap, Exception):
            raise rdap
        return rdap

    monkeypatch.setattr(scan_mod, "safe_get", fake_get)
    monkeypatch.setattr(scan_mod, "domain_age_days", rdap_age)
    monkeypatch.setattr(scan_mod, "ct_first_seen", lambda h: ct)
    monkeypatch.setattr(scan_mod, "ssl_cert_age_days", lambda h, port: cert_days)
    return scan(base + "/", "Wireless Headphones", 40.0, final_checkout=False)


def test_old_site_with_fresh_certificate_gets_no_points(monkeypatch):
    r = scan_store(monkeypatch, "old-audio.example", rdap=4000, ct={"days": 3000, "exact": True, "source": "crt.sh"},
                   cert_days=1)
    f = r["features"]
    assert score(f) == 0 and decide(score(f), f) == "allow"
    assert not any(s.startswith("Security certificate") for s in r["signals"])


def test_new_site_with_new_certificate_gets_points(monkeypatch):
    r = scan_store(monkeypatch, "new-audio.example", rdap=10, ct={"days": 9, "exact": True, "source": "crt.sh"},
                   cert_days=2)
    f = r["features"]
    assert score(f) == 30 + 15  # very young site + new certificate
    assert "Security certificate was issued only 2 days ago" in r["signals"]


@pytest.mark.parametrize("host", ["weshow-audio.de", "sound-bazaar.com.pk"])
def test_no_rdap_falls_back_to_ct(monkeypatch, host):
    # .de and .pk registries publish no RDAP creation date: the first logged certificate gives the age.
    r = scan_store(monkeypatch, host, rdap=None, ct={"days": 10, "exact": False, "source": "certspotter"},
                   cert_days=10)
    f = r["features"]
    assert f["domain_age_days"] == 10 and f["domain_age_source"] == "ct" and not f["site_age_unknown"]
    assert "Website is only 10 days old" in r["signals"]
    assert score(f) == 30 + 15 and decide(score(f), f) == "step_up"


def test_both_sources_down_gives_site_age_unknown(monkeypatch):
    r = scan_store(monkeypatch, "quiet-audio.de", rdap=None, ct=None, cert_days=200)
    f = r["features"]
    assert f["site_age_unknown"] is True and "Site age unknown" in r["signals"]
    assert score(f) == 0 and decide(score(f), f) == "allow"  # visible, but no points


def test_cert_spotter_lower_bound_in_the_ambiguous_range_is_unknown(monkeypatch):
    # Only unexpired certificates seen, earliest 80 days ago: an old site on 90-day certificates looks like
    # this, so the age stays unknown (no young-domain points), and the fresh certificate doesn't count.
    r = scan_store(monkeypatch, "old-bazaar.com.pk", rdap=None, ct={"days": 80, "exact": False,
                                                                    "source": "certspotter"}, cert_days=3)
    f = r["features"]
    assert f["domain_age_days"] is None and f["site_age_unknown"] is True and f["ct_first_seen_days"] == 80
    assert score(f) == 0


def test_rdap_error_is_covered_by_ct(monkeypatch):
    r = scan_store(monkeypatch, "old-audio.example", rdap=FetchError("RDAP timed out"),
                   ct={"days": 2000, "exact": True, "source": "crt.sh"}, cert_days=40)
    assert r["features"]["verification_incomplete"] is False and r["features"]["domain_age_days"] == 2000


def test_rdap_error_and_no_ct_stays_unverified(monkeypatch):
    r = scan_store(monkeypatch, "old-audio.example", rdap=FetchError("RDAP timed out"), ct=None, cert_days=40)
    f = r["features"]
    assert f["verification_incomplete"] is True and decide(score(f), f) == "step_up"


@pytest.mark.parametrize("ct_days", [10, 95])  # clearly young (<30) / clearly old (>=90) lower bounds
def test_rdap_error_with_a_clear_ct_age_uses_ct_and_stays_verified(monkeypatch, ct_days):
    r = scan_store(monkeypatch, "kit-audio.shop", rdap=FetchError("RDAP HTTP 429"),
                   ct={"days": ct_days, "exact": False, "source": "certspotter"}, cert_days=ct_days)
    f = r["features"]
    assert f["verification_incomplete"] is False and f["site_age_unknown"] is False
    assert f["domain_age_days"] == ct_days and f["domain_age_source"] == "ct"


def test_rdap_error_and_ambiguous_ct_age_stays_unverified(monkeypatch):
    # Part M 8.4: RDAP rate-limited (429) and SSLMate only gives a 30-89-day lower bound: the age is unknown
    # because a lookup failed, so the check is incomplete (step_up), never allow. No points are added.
    r = scan_store(monkeypatch, "kit-audio.shop", rdap=FetchError("RDAP HTTP 429"),
                   ct={"days": 58, "exact": False, "source": "certspotter"}, cert_days=58)
    f = r["features"]
    assert f["site_age_unknown"] is True and f["domain_age_days"] is None
    assert f["verification_incomplete"] is True and score(f) == 0
    assert decide(score(f), f) == "step_up" and "Could not fully verify this store." in r["signals"]


# --- ct_first_seen itself ---

class FakeResp:
    def __init__(self, status, body, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}
        self.text = json.dumps(body)

    def json(self):
        return self._body


def fake_ct(monkeypatch, *answers):
    """SSLMate answers in order (the last one repeats): (status, body[, headers]) or an exception."""
    calls = []

    def get(domain):
        calls.append(domain)
        answer = answers[min(len(calls), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return FakeResp(*answer)
    monkeypatch.setattr(domain_mod, "_sslmate_get", get)
    domain_mod.clear_ct_cache()
    return calls


def test_ct_uses_sslmate_lower_bound(monkeypatch):
    calls = fake_ct(monkeypatch, (200, [{"not_before": "2026-11-01T00:00:00Z"}, {"not_before": "2026-10-01T00:00:00Z"}]))
    ct = domain_mod.ct_first_seen("shop.example.de")
    assert ct["exact"] is False and ct["source"] == "sslmate" and ct["days"] >= 60
    assert calls == ["example.de"]  # the registrable domain
    assert domain_mod.ct_first_seen("shop.example.de") == ct and len(calls) == 1  # cached per domain


def test_ct_sends_the_key_without_logging_it(monkeypatch, caplog):
    seen = {}
    monkeypatch.setenv("SSLMATE_API_KEY", "test-key-123")
    monkeypatch.setattr(domain_mod.httpx, "get", lambda url, params, headers, timeout:
                        seen.update(params=params, headers=headers) or FakeResp(200, []))
    domain_mod.clear_ct_cache()
    assert domain_mod.ct_first_seen("example.de") is None  # no unexpired certificate: unknown
    assert seen["headers"] == {"Authorization": "Bearer test-key-123"}
    assert seen["params"]["include_subdomains"] == "false"  # single-hostname query: the cheap kind
    assert "test-key-123" not in caplog.text


def test_ct_rate_limit_is_none_not_cached_and_retry_after_honoured(monkeypatch):
    calls = fake_ct(monkeypatch, (429, {"code": "rate_limited"}, {"retry-after": "300"}))
    assert domain_mod.ct_first_seen("example.de") is None
    assert domain_mod.ct_first_seen("example.de") is None  # not cached, and not asked again during Retry-After
    assert len(calls) == 1


def test_ct_failure_is_none(monkeypatch):
    fake_ct(monkeypatch, FetchError("timed out", "timeout"))
    assert domain_mod.ct_first_seen("example.de") is None


def test_ct_cache_survives_a_restart(monkeypatch):
    calls = fake_ct(monkeypatch, (200, [{"not_before": "2026-10-01T00:00:00Z"}]))
    first = domain_mod.ct_first_seen("example.de")
    with domain_mod._ct_lock:
        domain_mod._ct_cache.clear()  # what a restart loses; the SQLite cache stays
    assert domain_mod.ct_first_seen("example.de") == first and len(calls) == 1


@pytest.mark.parametrize("host, expected", [
    ("www.outfitters.com.pk", "outfitters.com.pk"), ("electronics.sony.com", "sony.com"),
    ("weshowtech.de", "weshowtech.de"), ("uggsbootsale.us.com", "uggsbootsale.us.com"),
    ("grainpathlab.eu.cc", "grainpathlab.eu.cc"), ("www.bbc.co.uk", "bbc.co.uk"),
    ("cool-store.myshopify.com", "cool-store.myshopify.com"), ("a.b.example.github.io", "example.github.io"),
])
def test_registrable_domain(host, expected):
    assert domain_mod.registrable_domain(host) == expected


def test_rdap_rate_limit_is_an_error_not_no_data(monkeypatch):
    def get(url, client=None):
        return FetchResult(url=url, status_code=429, content=b"slow down")
    monkeypatch.setattr(domain_mod, "safe_get", get)
    with pytest.raises(FetchError):
        domain_mod._rdap_age_days("shop.example.com")


def test_rdap_404_is_no_data(monkeypatch):
    monkeypatch.setattr(domain_mod, "safe_get", lambda url, client=None: FetchResult(url=url, status_code=404))
    assert domain_mod._rdap_age_days("shop.example.de") is None


def test_unknown_age_from_a_failed_ct_lookup_is_not_cached(monkeypatch):
    answers = [None, {"days": 10, "exact": False, "source": "certspotter"}]
    calls = []

    def ct(h):
        calls.append(h)
        return answers[len(calls) - 1]
    scan_store(monkeypatch, "weshow-audio.de", rdap=None, ct=None, cert_days=10)
    monkeypatch.setattr(scan_mod, "ct_first_seen", ct)
    scan_mod._cache.clear()  # a new page check of the same store (the 10 min page cache aside)
    first = scan("https://weshow-audio.de/", "Wireless Headphones", 40.0, final_checkout=False)["features"]
    scan_mod._cache.clear()
    second = scan("https://weshow-audio.de/", "Wireless Headphones", 40.0, final_checkout=False)["features"]
    assert first["site_age_unknown"] is True                       # CT down (rate limit)...
    assert second["domain_age_days"] == 10 and len(calls) == 2     # ...asked again next time, not cached 12 h


@pytest.mark.parametrize("host, asked", [
    ("uggsbootsale.us.com", "uggsbootsale.us.com"), ("www.grainpathlab.eu.cc", "grainpathlab.eu.cc"),
    ("shop.example.com", "example.com"),
])
def test_rdap_stops_at_the_registrable_domain(monkeypatch, host, asked):
    """Part M: a private suffix's own registration (us.com, 33 years) is never used as the shop's age."""
    calls = []

    def get(url, client=None):
        calls.append(url.rsplit("/", 1)[1])
        return FetchResult(url=url, status_code=404)
    monkeypatch.setattr(domain_mod, "safe_get", get)
    assert domain_mod._rdap_age_days(host) is None
    assert calls == [asked]

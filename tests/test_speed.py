"""Part L step 4: stage 1 in parallel, render alongside stage 1 at final checkout, domcontentloaded render,
domain-level cache, early return once the score reaches block_at."""
import contextlib
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import paybrake.scanner.scan as scan_mod
from paybrake.scanner.fetch import FetchResult
from paybrake.scanner.scan import scan
from paybrake.scanner.score import decide, score

PAGE = (b'<div data-product="Wireless Headphones" data-price="40"></div>'
        b'<a href="/pages/contact">Contact</a> <a href="/policies/refund-policy">Returns</a>')
DELAY = 0.5


def slow_store(monkeypatch, host="old-audio.example", calls=None, rdap=4000):
    """A fake https store where every network step (fetch, each probe, RDAP, certificate) takes DELAY s."""
    calls = calls if calls is not None else []
    base = f"https://{host}"
    pages = {base + "/": PAGE, base + "/p2": PAGE, base + "/pages/contact": b"contact",
             base + "/policies/refund-policy": b"refunds"}

    def fake_get(url, client=None):
        calls.append(("get", url, time.monotonic()))
        time.sleep(DELAY)
        return FetchResult(url=url, status_code=200 if url in pages else 404, content=pages.get(url, b""))

    def rdap_age(h):
        calls.append(("rdap", h, time.monotonic()))
        time.sleep(DELAY)
        return rdap

    def cert_age(h, port):
        calls.append(("cert", h, time.monotonic()))
        time.sleep(DELAY)
        return 400

    monkeypatch.setattr(scan_mod, "safe_get", fake_get)
    monkeypatch.setattr(scan_mod, "domain_age_days", rdap_age)
    monkeypatch.setattr(scan_mod, "ssl_cert_age_days", cert_age)
    monkeypatch.setattr(scan_mod, "ct_first_seen", lambda h: None)
    return base, calls


def test_stage1_runs_in_parallel(monkeypatch):
    base, calls = slow_store(monkeypatch)
    scan_mod.get_detector()  # load the model first (seconds when cold): only network time is measured
    # The scan's httpx client is only handed to the (mocked) safe_get; building a real one loads the CA bundle,
    # which takes ~0.5 s on some Windows machines and isn't network time.
    monkeypatch.setattr(scan_mod, "new_client", lambda: contextlib.nullcontext())
    started = time.monotonic()
    f = scan(base + "/", "Wireless Headphones", 40.0, final_checkout=False)["features"]
    took = time.monotonic() - started
    # Sequential would be fetch + RDAP + certificate + contact probe + returns probe = 5 x DELAY.
    assert took < 3 * DELAY, took
    assert f["has_contact_page"] and f["has_return_policy"] and f["domain_age_days"] == 4000
    assert decide(score(f), f) == "allow"


def test_render_starts_with_stage1_at_final_checkout(monkeypatch):
    base, calls = slow_store(monkeypatch)

    def fake_render(url, prefetched=None):
        calls.append(("render", url, time.monotonic()))
        return {"groups": [], "html": "", "title": "", "status": 200, "final_url": url, "challenge": False}
    monkeypatch.setattr(scan_mod, "render_page", fake_render)
    scan(base + "/", "Wireless Headphones", 40.0, final_checkout=True)
    fetch_at = next(t for kind, url, t in calls if kind == "get" and url == base + "/")
    render_at = next(t for kind, url, t in calls if kind == "render")
    assert render_at < fetch_at + DELAY  # started before the page fetch finished


def test_domain_results_cached_per_host(monkeypatch):
    base, calls = slow_store(monkeypatch)
    scan(base + "/", "Wireless Headphones", 40.0, final_checkout=False)
    first = len(calls)
    scan(base + "/p2", "Wireless Headphones", 40.0, final_checkout=False)  # another page, same store
    assert sum(kind == "rdap" for kind, *_ in calls) == 1
    assert sum(kind == "cert" for kind, *_ in calls) == 1
    assert [url for kind, url, _ in calls[first:]] == [base + "/p2"]  # only the page itself; no probes


def test_early_return_once_score_reaches_block_at(monkeypatch, fake_judge):
    base, calls = slow_store(monkeypatch, host="brand-new-audio.example", rdap=3)
    install = fake_judge({})

    def slow_render(url, prefetched=None):
        time.sleep(3)
        return {"groups": [], "html": "", "title": "", "status": 200, "final_url": url, "challenge": False}
    monkeypatch.setattr(scan_mod, "render_page", slow_render)
    started = time.monotonic()
    # $9 headphones (low price 40) on a 3-day-old site (30): 70 >= block_at after stage 1.
    f = scan(base + "/", "Wireless Headphones", 9.0, final_checkout=True)["features"]
    assert time.monotonic() - started < 2.5  # didn't wait for the 3 s render
    assert install.batches == []             # nor for the judge
    assert decide(score(f), f) == "block"


# --- Render waits for DOMContentLoaded (plus a short settle), not for every slow script ---

class SlowHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/slow.js":
            time.sleep(8)
            body, ctype = b"void 0;", "application/javascript"
        else:
            body = (b'<!doctype html><html><body><p style="display:none">Hidden note for testing.</p>'
                    b'<script async src="/slow.js"></script></body></html>')
            ctype = "text/html"
        try:
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass

    def log_message(self, *args):
        pass


@pytest.fixture
def slow_server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_render_does_not_wait_for_slow_scripts(slow_server, monkeypatch):
    pytest.importorskip("playwright")
    monkeypatch.setenv("PAYBRAKE_ALLOW_LOCAL", "1")
    from paybrake.scanner.render import render_page
    started = time.monotonic()
    out = render_page(slow_server + "/")
    assert time.monotonic() - started < 5  # "load" would wait 8 s for the script
    assert any(g["text"] == "Hidden note for testing." for g in out["groups"])


def test_probes_never_share_the_callers_client(monkeypatch):
    # A probe still running after page_exists() returned must not use the client the caller is about to close.
    from bs4 import BeautifulSoup
    seen = []

    def fake_get(url, client=None):
        seen.append(client)
        time.sleep(0.2 if url.endswith("/contact") else 0.01)
        return FetchResult(url=url, status_code=200, content=b"ok")
    monkeypatch.setattr(scan_mod, "safe_get", fake_get)
    soup = BeautifulSoup(b'<a href="/pages/contact">Contact</a>', "html.parser")
    assert scan_mod.page_exists(object(), "https://shop.example/", soup, scan_mod.CONTACT_WORDS,
                                scan_mod.CONTACT_PATHS)
    time.sleep(0.3)
    assert seen and all(c is None for c in seen)


def test_ssl_context_is_shared_but_clients_are_not(monkeypatch):
    # Connections are pooled by IP, so a shared client could reuse one store's TLS connection for another store.
    from paybrake.scanner import fetch
    fetch.ssl_context.cache_clear()
    built, clients = [], []
    real_context, real_client = fetch.httpx.create_ssl_context, fetch.httpx.Client

    def recording_client(**kw):
        clients.append((real_client(**kw), kw))
        return clients[-1][0]
    monkeypatch.setattr(fetch.httpx, "create_ssl_context", lambda: built.append(1) or real_context())
    monkeypatch.setattr(fetch.httpx, "Client", recording_client)
    with fetch.new_client() as a, fetch.new_client() as b:
        assert a is not b
    assert len(built) == 1
    context = clients[0][1]["verify"]
    assert all(kw == {"timeout": fetch.TIMEOUT, "follow_redirects": False, "verify": context} for _, kw in clients)
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname  # still httpx's strict default

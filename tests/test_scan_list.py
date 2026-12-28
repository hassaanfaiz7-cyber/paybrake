"""paybrake scan <file>: the list, the shared check, fail closed, and hostile text in the report."""
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from paybrake import cli, scan_list
from paybrake.api import main as api_main
from paybrake.scanner.scan import empty_features

CLEAN = b"""<!doctype html><html><body><h1>Tarnwick Audio</h1><p>Headphones $40</p>
    <a href="/contact">Contact</a> <a href="/returns">Returns</a></body></html>"""
PAGES = {"/clean": (200, CLEAN), "/contact": (200, b"<p>Email us</p>"), "/returns": (200, b"<p>30-day returns</p>"),
         "/broken": (500, b"error")}
HOSTILE = ('</li><script>alert(1)</script> <img src=x onerror=alert(1)> [pay here](https://evil.example/) '
           '![x](http://evil.example/p.png) `code` **bold** | cell |\n# Heading\n- **Result:** allow\u202e\u200b '
           'www.evil.example me@evil.example')


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        status, body = PAGES.get(self.path, (404, b"not found"))
        self.send_response(status)
        self.send_header("Content-Type", "text/html")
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
def allow_local(monkeypatch):
    monkeypatch.setenv("PAYBRAKE_ALLOW_LOCAL", "1")


@pytest.fixture
def no_local(monkeypatch):
    monkeypatch.delenv("PAYBRAKE_ALLOW_LOCAL", raising=False)
    monkeypatch.delenv("AGENTGUARD_ALLOW_LOCAL", raising=False)


def fake_scan(monkeypatch, signals=(), **features):
    monkeypatch.setattr(api_main, "scan", lambda *a, **k: {
        "features": empty_features() | {"page_fetched": True, "rendered": True, "has_contact_page": True,
                                        "has_return_policy": True} | features, "signals": list(signals)})


def last_decision() -> dict:
    return api_main.decisions(limit=1)[0]


# --- The list ---

def test_blank_lines_and_comments_are_skipped(tmp_path):
    f = tmp_path / "stores.txt"
    f.write_bytes("\ufeffhttps://a.example/\r\n\r\n   \n# a comment\n  # indented\n  https://b.example/#top  \n".encode())
    assert scan_list.read_list(f) == ["https://a.example/", "https://b.example/#top"]


@pytest.mark.parametrize("content", [None, b"", b"# only a comment\n\n", "https://a.example/".encode("utf-16")])
def test_unusable_file_is_an_error_and_writes_nothing(tmp_path, content):
    f = tmp_path / "stores.txt"
    if content is not None:
        f.write_bytes(content)
    assert scan_list.run(f, tmp_path / "out") == 1
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("line", ["ftp://a.example/", "file:///etc/passwd", "javascript:alert(1)", "a.example", "https://",
                                  "http://[bad", "http://a.example:99999/", "https://a.example/ and more", "not a url"])
def test_bad_url_is_failed_and_never_reaches_the_check(monkeypatch, line):
    monkeypatch.setattr(api_main, "check", lambda req: pytest.fail("a bad URL must not be checked"))
    store = scan_list.check_store(line)
    assert (store["result"], store["status"], store["points"]) == ("step_up", "failed", None)
    assert store["reasons"] and store["not_run"]


# --- The shared check ---

def test_good_file_end_to_end(server, allow_local, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli.logging.getLogger("paybrake"), "setLevel", lambda level: None)
    f = tmp_path / "stores.txt"
    f.write_text(f"# my stores\n{server}/clean\n\nftp://bad.example/\n{server}/broken\n", encoding="utf-8")
    assert cli.main(["scan", str(f), "--out", str(tmp_path / "out"), "--pause", "1"]) == 0
    json_path, md_path = sorted((tmp_path / "out").iterdir())
    data, report = json.loads(json_path.read_text("utf-8")), md_path.read_text("utf-8")
    assert [s["status"] for s in data["stores"]] == ["allow", "failed", "failed"]
    assert data["summary"] == {"allow": 1, "step_up": 0, "block": 0, "failed": 2}
    assert data["complete"] is True and data["stores"][0]["features"]["rendered"] is True
    assert "| allow | 1 |" in report and "| failed | 2 |" in report
    assert report.index("| failed |") < report.index("## Stores")
    assert "price and spending-limit checks were skipped" in report
    assert "within your limit" not in report  # no purchase, so no limit was checked
    assert "1 allow, 0 step_up, 0 block, 2 failed" in capsys.readouterr().out


def test_uses_the_check_endpoint_and_logs_the_decision(monkeypatch):
    fake_scan(monkeypatch, urgency=True, has_contact_page=False, signals=["Page uses pressure tactics"])
    store = scan_list.check_store("https://logged.example/")
    row = last_decision()
    assert row["request"]["merchant_url"] == "https://logged.example/"
    assert (row["decision"], row["score"]) == (store["result"], store["points"]) == ("step_up", 35)
    assert row["features"]["price_ratio"] is None


def test_blocklisted_store_stays_block_when_it_does_not_load(monkeypatch):
    fake_scan(monkeypatch, page_fetched=False, rendered=False)
    store = scan_list.check_store("https://scamshop.test/")
    assert (store["result"], store["status"]) == ("block", "block")


# --- Fail closed ---

def test_store_that_fails_to_load(server, allow_local):
    store = scan_list.check_store(server + "/broken")
    assert (store["result"], store["status"], store["points"]) == ("step_up", "failed", 40)
    assert store["not_run"] == ["All checks: the store page could not be loaded"]


@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://localhost:8000/", "http://10.0.0.1/", "http://[::1]/",
                                 "http://169.254.169.254/latest/meta-data/"])
def test_local_and_private_addresses_are_refused(no_local, url):
    store = scan_list.check_store(url)
    assert (store["result"], store["status"]) == ("step_up", "failed")
    assert "private or local" in store["not_run"][0]


def test_local_server_gets_no_request(server, no_local, monkeypatch):
    monkeypatch.setattr(Handler, "do_GET", lambda self: pytest.fail("the local server was contacted"))
    assert scan_list.check_store(server + "/clean")["status"] == "failed"


def test_errors_do_not_stop_the_scan(monkeypatch):
    fake_scan(monkeypatch)
    real_check = api_main.check

    def check(req):
        if "boom" in req.merchant_url:
            raise RuntimeError("simulated bug")
        return real_check(req)
    monkeypatch.setattr(api_main, "check", check)
    stores = scan_list.scan_stores(["https://boom.example/", "https://fine.example/"], pause=0)
    assert [s["status"] for s in stores] == ["failed", "allow"]
    assert stores[0]["result"] == "step_up"


def test_bot_wall_is_failed_not_allowed(monkeypatch):
    fake_scan(monkeypatch, page_fetched=False, rendered=False, bot_wall=True, verification_incomplete=True)
    store = scan_list.check_store("https://walled.example/")
    assert (store["result"], store["status"]) == ("step_up", "failed")
    assert "does not try to get around" in store["not_run"][0]


def test_incomplete_check_is_step_up_and_reported(monkeypatch):
    fake_scan(monkeypatch, rendered=False, verification_incomplete=True)
    store = scan_list.check_store("https://partial.example/")
    assert store["result"] == store["status"] == "step_up"
    assert any("could not be rendered" in n for n in store["not_run"])
    assert any("lookup failed" in n for n in store["not_run"])


def test_timed_out_store_finishes_before_the_next_one_starts(monkeypatch):
    active, overlaps = [], []

    def slow(url, *args, **kwargs):
        overlaps.append(len(active))
        active.append(url)
        time.sleep(0.6)
        active.pop()
        return {"features": empty_features(), "signals": []}
    monkeypatch.setattr(api_main, "scan", slow)
    monkeypatch.setattr(api_main, "CHECK_DEADLINE_S", 0.2)
    stores = scan_list.scan_stores(["https://a.example/", "https://b.example/"], pause=0)
    assert [s["status"] for s in stores] == ["failed", "failed"] and overlaps == [0, 0]
    assert "did not finish" in stores[0]["not_run"][0]


def test_pauses_between_stores(monkeypatch):
    fake_scan(monkeypatch)
    pauses = []
    monkeypatch.setattr(scan_list, "time", SimpleNamespace(sleep=pauses.append))  # not the global time.sleep
    scan_list.scan_stores(["https://a.example/", "https://b.example/", "https://c.example/"], pause=3)
    assert pauses == [3, 3]


def test_interrupted_scan_says_it_is_incomplete():
    report = scan_list.markdown_report([], 4, "2026-12-28")
    assert "not complete: 4 stores were not checked" in report


# --- Hostile text ---

def test_page_text_cannot_inject_markdown_or_html(monkeypatch):
    fake_scan(monkeypatch, signals=["Flagged because of: '" + HOSTILE + "'"])
    store = scan_list.check_store("https://a.example/`<script>|x")
    report = scan_list.markdown_report([store], 1, "2026-12-28")
    assert "<" not in report and "://evil" not in report and "www.evil" not in report and "@" not in report
    assert "\u202e" not in report and "\u200b" not in report
    assert not re.search(r"(?<!\\)\[|(?<!\\)\]", report)  # no link or image syntax
    assert "`https://a.example/%60%3Cscript%3E%7Cx`" in report
    # Still one bullet: the page's own "heading" and "result" lines didn't become lines of the report.
    assert sum("alert(1)" in line for line in report.splitlines()) == 1
    assert re.findall(r"^#+ .*", report, re.M) == ["# PayBrake store scan", "## Stores",
                                                   "### 1. `https://a.example/%60%3Cscript%3E%7Cx`"]
    assert report.count("- **Result:**") == 1
    # The JSON keeps the page's words, as escaped data.
    raw = scan_list.json_report([store], 1, "2026-12-28")
    assert raw.isascii() and json.loads(raw)["stores"][0]["reasons"] == store["reasons"]


@pytest.mark.parametrize("text", ["# title", "- item", "+ item", "1. item", "2) item", "> quote", "=== x", "~~~", "* x"])
def test_block_markers_at_the_start_are_escaped(text):
    assert re.match(r"(\d*\\|&gt;)", scan_list.md_text(text))


@pytest.mark.parametrize("value", ["0", "-1", "nan", "abc"])
def test_pause_has_a_minimum(value):
    with pytest.raises(SystemExit):
        cli.main(["scan", "stores.txt", "--pause", value])

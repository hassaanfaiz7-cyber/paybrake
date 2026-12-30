"""paybrake scan <file>: the list, the shared check, fail closed, and hostile text in the report."""
import json
import re
import threading
import time
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from paybrake import cli, scan_list
from paybrake.api import main as api_main
from paybrake.scanner import scan as scan_mod
from paybrake.scanner.fetch import FetchError, FetchResult
from paybrake.scanner.scan import BotWall, empty_features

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


def fake_scan(monkeypatch, signals=(), load_error=None, **features):
    monkeypatch.setattr(api_main, "scan", lambda *a, **k: {
        "features": empty_features() | {"page_fetched": True, "rendered": True, "has_contact_page": True,
                                        "has_return_policy": True} | features, "signals": list(signals), "load_error": load_error})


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


@pytest.mark.parametrize("line", ["ftp://a.example/", "file:///etc/passwd", "javascript:alert(1)", "https://",
                                  "mailto:me@a.example", "me@a.example", "first.last@a.example", "javascript:a.b(1)",
                                  "C:\\stores\\list.txt", "C:/stores/list.txt", "/etc/nginx.conf", "./a.example",
                                  "../a.example", "stores/list.txt", "\\\\server.example\\share", "//a.example/",
                                  "nike", "localhost", "localhost:8000", "3.14", "a..example", ".example", "a.example:x",
                                  "a.example:99999", "a.example:443@b.example", "a.example and more", "a.example b.example",
                                  "http://[bad", "http://a.example:99999/", "https://a.example/ and more", "not a url"])
def test_bad_url_is_not_checked_and_never_reaches_the_check(monkeypatch, line):
    monkeypatch.setattr(api_main, "run_check", lambda req: pytest.fail("a bad URL must not be checked"))
    store = scan_list.check_store(line)
    assert (store["result"], store["status"], store["points"]) == ("step_up", "not_checked", None)
    assert store["why_not_checked"] == "not a web address"


@pytest.mark.parametrize("line, url", [
    ("nike.com", "https://nike.com"),
    ("www.nike.com/shoes", "https://www.nike.com/shoes"),
    ("nike.com:443", "https://nike.com:443"),
    ("nike.com?u=http://b.example/", "https://nike.com?u=http://b.example/"),
    ("m\u00fcller.example/", "https://m\u00fcller.example/"),
    ("http://nike.com/", "http://nike.com/"),
    ("HTTPS://nike.com/", "HTTPS://nike.com/"),
])
def test_https_is_added_when_the_scheme_is_missing(monkeypatch, line, url):
    fake_scan(monkeypatch)
    store = scan_list.check_store(line)
    assert (store["url"], store["result"]) == (url, "allow")
    assert last_decision()["request"]["merchant_url"] == url  # the check got the full address
    assert f"`{url}`" in scan_list.markdown_report([store], 1, "2026-12-29")


def test_http_is_not_tried_when_https_fails(monkeypatch):
    seen = []

    def fail(url, *args, **kwargs):
        seen.append(url)
        raise FetchError(SECRET, "transport")
    monkeypatch.setattr(scan_mod, "safe_get", fail)
    monkeypatch.setattr(scan_mod, "render_page", fail)
    monkeypatch.setattr(scan_mod, "_domain_checks", lambda *a: ({}, []))
    store = scan_list.check_store("a.example/shop")
    assert set(seen) == {"https://a.example/shop"}
    assert (store["result"], store["why_not_checked"]) == ("step_up", "the page did not load (connection error)")


# --- The shared check ---

def test_good_file_end_to_end(server, allow_local, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "quiet_logs", lambda: None)
    f = tmp_path / "stores.txt"
    f.write_text(f"# my stores\n{server}/clean\n\nftp://bad.example/\n{server}/broken\n", encoding="utf-8")
    assert cli.main(["scan", str(f), "--out", str(tmp_path / "out"), "--pause", "1"]) == 0
    json_path, md_path = sorted((tmp_path / "out").iterdir())
    data, report = json.loads(json_path.read_text("utf-8")), md_path.read_text("utf-8")
    assert [s["status"] for s in data["stores"]] == ["allow", "not_checked", "not_checked"]
    assert data["summary"] == {"stores": 3, "could_be_checked": 1, "allow": 1, "step_up": 0, "block": 0,
                               "not_checked": 2}
    assert data["complete"] is True and data["stores"][0]["features"]["rendered"] is True
    assert "| allow | 1 |" in report and "| Could not be checked | 2 |" in report
    assert report.index("| Could not be checked |") < report.index("## Stores")
    assert "price and spending-limit checks were skipped" in report
    assert "within your limit" not in report  # no purchase, so no limit was checked
    line = ("1 of 3 stores could be checked: 1 allow, 0 step_up, 0 block. 2 could not be checked, so treat them as "
            "step_up.")
    assert line in report and line in capsys.readouterr().out and data["summary_text"] == line
    assert re.search(r"\| 2 \| `ftp://bad.example/` \| step_up \(not checked\) \|  \|", report)  # points stay blank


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
    assert (store["result"], store["status"], store["points"]) == ("step_up", "not_checked", 40)
    assert store["why_not_checked"] == "the page did not load (HTTP error)"


@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://localhost:8000/", "http://10.0.0.1/", "http://[::1]/",
                                 "http://169.254.169.254/latest/meta-data/", "10.0.0.1", "10.0.0.1:8080/admin",
                                 "192.168.1.1/", "127.0.0.1:8000", "169.254.169.254/latest/meta-data/"])
def test_local_and_private_addresses_are_refused(no_local, url):
    store = scan_list.check_store(url)
    assert (store["result"], store["status"]) == ("step_up", "not_checked")
    assert store["why_not_checked"] == "private address, not allowed"
    assert last_decision()["request"]["merchant_url"] == store["url"]  # refused by the check itself
    assert store["url"].startswith(("http://", "https://"))


def test_local_server_gets_no_request(server, no_local, monkeypatch):
    monkeypatch.setattr(Handler, "do_GET", lambda self: pytest.fail("the local server was contacted"))
    assert scan_list.check_store(server + "/clean")["status"] == "not_checked"


def test_errors_do_not_stop_the_scan(monkeypatch):
    fake_scan(monkeypatch)
    real_check = api_main.run_check

    def check(req):
        if "boom" in req.merchant_url:
            raise RuntimeError("simulated bug")
        return real_check(req)
    monkeypatch.setattr(api_main, "run_check", check)
    stores = scan_list.scan_stores(["https://boom.example/", "https://fine.example/"], pause=0)
    assert [s["status"] for s in stores] == ["not_checked", "allow"]
    assert (stores[0]["result"], stores[0]["why_not_checked"]) == ("step_up", scan_list.UNKNOWN)


SECRET = "raw exception text"
REASONS = [
    (BotWall(SECRET), "the site blocks automated visits"),
    (FetchError(SECRET, "timeout"), "the page did not load (timeout)"),
    (FetchError(SECRET, "read_timeout"), "the page did not load (timeout)"),
    (TimeoutError(SECRET), "the page did not load (timeout)"),
    (FetchError(SECRET, "transport"), "the page did not load (connection error)"),
    (FetchError(SECRET, "http"), "the page did not load (HTTP error)"),
    (FetchError(SECRET, "too_large"), "the page did not load (page too large)"),
    (FetchError(SECRET, "redirects"), "the page did not load (too many redirects)"),
    (FetchError(SECRET, "dns"), "the web address could not be found"),
    (FetchError(SECRET, "refused"), "private address, not allowed"),
    (FetchError(SECRET, "unsupported"), "not a web address"),
    (FetchError(SECRET, "a new kind"), "could not be checked, unknown reason"),
    (FetchError(SECRET), "could not be checked, unknown reason"),
    (RuntimeError(SECRET), "could not be checked, unknown reason"),
    (None, "could not be checked, unknown reason"),
]


@pytest.mark.parametrize("error, why", REASONS)
def test_each_reason_is_reported_and_never_allows(monkeypatch, error, why):
    fake_scan(monkeypatch, page_fetched=False, rendered=False, load_error=error)
    # Even if the decision itself were wrong, a store that wasn't checked is step_up.
    monkeypatch.setattr(api_main, "decide", lambda points, features: "allow")
    store = scan_list.check_store("https://a.example/")
    assert (store["result"], store["status"], store["why_not_checked"]) == ("step_up", "not_checked", why)
    report = scan_list.markdown_report([store], 1, "2026-12-29")
    assert f"- **Why it could not be checked:** {why}\n" in report
    assert "| step_up (not checked) |  |" in report and "**Points:**" not in report
    assert "0 of 1 stores could be checked. 1 could not be checked, so treat it as step_up." in report
    assert SECRET not in report + scan_list.json_report([store], 1, "2026-12-29")


@pytest.mark.parametrize("kind, why", [("dns", "the web address could not be found"), ("refused", "private address, not allowed"),
                                       ("timeout", "the page did not load (timeout)"),
                                       ("transport", "the page did not load (connection error)"),
                                       ("a new kind", "could not be checked, unknown reason")])
def test_reason_comes_from_the_real_scanner(monkeypatch, kind, why):
    """Through the real scan(): the fetch fails, and so does the browser fallback."""
    def fail(*args):
        raise FetchError(SECRET, kind)
    monkeypatch.setattr(scan_mod, "safe_get", fail)
    monkeypatch.setattr(scan_mod, "render_page", fail)
    monkeypatch.setattr(scan_mod, "_domain_checks", lambda *a: ({}, []))
    store = scan_list.check_store("https://a.example/")
    assert (store["result"], store["why_not_checked"]) == ("step_up", why)
    logged = last_decision()  # the evidence log and the response fields are unchanged
    assert (logged["decision"], logged["score"]) == ("step_up", 40)
    assert set(logged["features"]) == set(store["features"]) == set(empty_features())


@pytest.mark.parametrize("fetch_status", [403, 200])
def test_bot_wall_from_the_real_scanner(monkeypatch, fetch_status):
    """A wall instead of the page (403), or only when the page is rendered (200, the BotWall exception)."""
    monkeypatch.setattr(scan_mod, "safe_get", lambda url, client=None: FetchResult(url, fetch_status, {}, CLEAN))
    monkeypatch.setattr(scan_mod, "render_page", lambda *a: {
        "groups": [], "html": "", "title": "Just a moment", "status": 403, "final_url": "https://a.example/",
        "challenge": True})
    monkeypatch.setattr(scan_mod, "_domain_checks", lambda *a: ({}, []))
    store = scan_list.check_store("https://a.example/")
    assert (store["result"], store["status"]) == ("step_up", "not_checked")
    assert store["why_not_checked"] == "the site blocks automated visits"
    assert set(store["features"]) == set(empty_features())


def test_warning_signs_found_before_a_bot_wall_are_kept(monkeypatch):
    fake_scan(monkeypatch, urgency=True, rendered=False, bot_wall=True, load_error=BotWall(SECRET),
              signals=[scan_mod.BOT_WALL_REASON, "Page uses pressure tactics"])
    store = scan_list.check_store("https://a.example/")
    assert store["status"] == "not_checked" and store["reasons"] == ["Page uses pressure tactics"]
    assert "Found before the site blocked the check" in scan_list.markdown_report([store], 1, "2026-12-29")


@pytest.mark.parametrize("found, offline", [((), True), (("b.example",), False)])
def test_offline_line_only_when_no_address_is_found(monkeypatch, tmp_path, capsys, found, offline):
    def scan(url, *args, **kwargs):
        error = FetchError(SECRET, "http" if any(host in url for host in found) else "dns")
        return {"features": empty_features(), "signals": [], "load_error": error}
    monkeypatch.setattr(api_main, "scan", scan)
    monkeypatch.setattr(scan_list, "guard_running", nullcontext)  # no browser or model needed
    f = tmp_path / "stores.txt"
    f.write_text("https://a.example/\nhttps://b.example/\n", encoding="utf-8")
    assert scan_list.run(f, tmp_path / "out", pause=0) == 0
    json_path, md_path = sorted((tmp_path / "out").iterdir())
    report, terminal = md_path.read_text("utf-8"), capsys.readouterr().out
    line = "No store address could be found. Check your internet connection and run the scan again."
    assert (line in report, line in terminal) == (offline, offline)
    if offline:
        assert report.splitlines()[2] == f"**{line}**"  # right under the title
    assert "a.example/: the web address could not be found" in terminal
    stores = json.loads(json_path.read_text("utf-8"))["stores"]
    assert [(s["result"], s["status"]) for s in stores] == [("step_up", "not_checked")] * 2


def test_summary_line_wording():
    stores = [{"status": s} for s in ("block", "step_up", "allow", "not_checked", "not_checked", "not_checked")]
    assert scan_list.summary_line(stores) == ("3 of 6 stores could be checked: 1 allow, 1 step_up, 1 block. "
                                              "3 could not be checked, so treat them as step_up.")
    assert scan_list.summary_line(stores[:3]) == "3 of 3 stores could be checked: 1 allow, 1 step_up, 1 block."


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
    assert [s["status"] for s in stores] == ["not_checked"] * 2 and overlaps == [0, 0]
    assert stores[0]["why_not_checked"] == "the page did not load (timeout)"


def test_pauses_between_stores(monkeypatch):
    fake_scan(monkeypatch)
    pauses = []
    monkeypatch.setattr(scan_list, "time", SimpleNamespace(sleep=pauses.append))  # not the global time.sleep
    scan_list.scan_stores(["https://a.example/", "https://b.example/", "https://c.example/"], pause=3)
    assert pauses == [3, 3]


def test_interrupted_scan_says_it_is_incomplete():
    report = scan_list.markdown_report([], 4, "2026-12-28")
    assert "not complete: 4 more stores are on the list" in report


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
    assert re.findall(r"^#+ .*", report, re.M) == ["# PayBrake store scan", "## Stores", "## Details",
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

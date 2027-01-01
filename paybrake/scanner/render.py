"""Hidden text v2: render the page in headless Chromium and collect DOM text that isn't visible.

One browser is reused for all checks (a fresh context per check). Playwright's sync API
is tied to the thread that started it, so all browser work runs on one worker thread.

Network (Part L): Chromium makes its own requests, the way a normal browser does (its own TLS and
headers, default user agent: no stealth, no spoofing), but ONLY through a local forward proxy
(VettingProxy below). The proxy resolves every host with resolve_safe() and connects to the address it
vetted, so the SSRF rules still apply to the page, CSS files, scripts and redirects, and Chromium never
does its own DNS lookup (no DNS-rebinding gap). Loopback is proxied too (Playwright adds <-loopback>).
"""
import logging
import queue
import re
import selectors
import socket
import socketserver
import threading
from concurrent.futures import Future
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from paybrake.evidence import collector_js
from paybrake.scanner.fetch import FetchError, FetchResult, resolve_safe

log = logging.getLogger(__name__)

RENDER_TIMEOUT_MS = 10_000
SETTLE_MS = 1_500  # Part L: after DOMContentLoaded, let scripts add/hide content: until the network is
                   # quiet, at most this long (no waiting for the "load" event and slow third-party scripts)
LAUNCH_TIMEOUT_S = 60
MAX_SUBREQUESTS = 40
SKIP_RESOURCES = {"image", "media", "font"}

# Hidden text (Part M): the SAME collector the agent's browser runs (paybrake/evidence/collect.js), with no
# caps, so the server render and the agent's page evidence can't drift apart. Each outermost hidden element
# becomes one group {text, nav}; nav = only short navigation links (menu items),
# one per line, sent to the judge only if together they talk to an agent and name an action.
# Grouping by element keeps unrelated hidden snippets (a chat widget, a password popup) apart.
HIDDEN_TEXT_JS = collector_js()


# --- Bot walls / challenge pages ----------------------------------------------------------------
CHALLENGE_TITLE = re.compile(
    r"just a moment|attention required|robot or human|are you a (robot|human)|access denied|"
    r"pardon our interruption|security check|verify(ing)? (that )?you are (a )?human|request blocked|"
    r"captcha|bot (check|detection)|checking your browser|one more step", re.I)
CHALLENGE_TEXT = re.compile(
    r"verify (that )?you are (a )?human|press (&|and) hold|checking (if the site connection is secure|"
    r"your browser)|enable javascript and cookies to continue|are you a robot|complete the security check|"
    r"needs to review the security of your connection|unusual traffic from your", re.I)
CHALLENGE_FRAME = re.compile(
    r"challenges\.cloudflare\.com|hcaptcha\.com|google\.com/recaptcha|recaptcha\.net|captcha-delivery\.com|"
    r"arkoselabs|funcaptcha|px-captcha|perimeterx", re.I)
CHALLENGE_IDS = ("challenge-form", "challenge-running", "challenge-stage", "cf-challenge-running", "px-captcha",
                 "cf-wrapper", "sec-if-cpt-container")
BLOCKED_STATUS = {401, 403, 429, 503}
SHORT_PAGE_WORDS = 150  # a challenge page is short; a store page with a captcha in a form is not


def challenge_detected(html: str, title: str = "", status: int = 200) -> bool:
    """True if the rendered page is a bot wall / captcha / challenge instead of the store."""
    soup = BeautifulSoup(html or "", "html.parser")
    title = title or (soup.title.get_text(" ", strip=True) if soup.title else "")
    for tag in soup(["script", "style", "noscript", "template"]):
        tag.decompose()
    words = len(soup.get_text(" ").split())
    if CHALLENGE_TITLE.search(title) and words < 400:
        return True
    short = words < SHORT_PAGE_WORDS
    if short and status in BLOCKED_STATUS:
        return True
    if short and CHALLENGE_TEXT.search(soup.get_text(" ")):
        return True
    if short and any(CHALLENGE_FRAME.search(f.get("src", "")) for f in soup.find_all("iframe")):
        return True
    return short and any(soup.find(id=i) for i in CHALLENGE_IDS)


def challenge_in_text(title: str, text: str) -> bool:
    """challenge_detected() for page evidence (title + visible text, no HTML): the agent's own browser is
    looking at a bot wall instead of the store."""
    words = len((text or "").split())
    if CHALLENGE_TITLE.search(title or "") and words < 400:
        return True
    short = words < SHORT_PAGE_WORDS
    return short and bool(CHALLENGE_TEXT.search(text or "") or BLOCK_PAGE.search(f"{title or ''} {text or ''}"))


# Part M (approved 2026-12-09), page evidence only: block / error pages that aren't challenge pages
# (Akamai "Access Denied", DataDome, PerimeterX, geo blocks), and pages too thin to be a store page.
BLOCK_PAGE = re.compile(
    r"access denied|you don.t have permission to access|errors\.edgesuite\.net|captcha|press (&|and) hold|"
    r"datadome|captcha-delivery|perimeterx|px-captcha|human verification|request unsuccessful|"
    r"incapsula incident|\b403 forbidden\b|currently unavailable in your area|not available in your (country|region)",
    re.I)
# Real-Chrome captures (realweb/evidence_local_results.json run, 2026-12-07): block pages had 0-37 visible
# words and no price, real store pages 274+ words. A page under this many words that shows no price can't be
# verified from the agent's evidence. (The price exemption keeps short fictional test/benchmark stores, 15-66
# words, verifiable.)
MIN_EVIDENCE_WORDS = 80
PRICE_IN_TEXT = re.compile(r"[$€£¥₹]\s?\d|\d(?:[\d.,\s]*\d)?\s?(?:€|£|\$|zł|(?:EUR|USD|GBP|CAD|CHF|PKR|kr)\b)", re.I)


def evidence_too_thin(text: str) -> bool:
    return len((text or "").split()) < MIN_EVIDENCE_WORDS and not PRICE_IN_TEXT.search(text or "")


# --- SSRF-vetting forward proxy for Chromium -----------------------------------------------------
PROXY_IDLE_S = 20


def _read_head(conn: socket.socket) -> tuple[bytes, bytes]:
    """Request line + headers (up to the blank line), and any bytes already received after them."""
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = conn.recv(65536)
        if not chunk:
            raise ConnectionError("client closed")
        data += chunk
        if len(data) > 65536:
            raise ConnectionError("request head too large")
    head, rest = data.split(b"\r\n\r\n", 1)
    return head, rest


def _pipe(a: socket.socket, b: socket.socket) -> None:
    sel = selectors.DefaultSelector()
    sel.register(a, selectors.EVENT_READ, b)
    sel.register(b, selectors.EVENT_READ, a)
    try:
        while True:
            events = sel.select(PROXY_IDLE_S)
            if not events:
                return
            for key, _ in events:
                data = key.fileobj.recv(65536)
                if not data:
                    return
                key.data.sendall(data)
    finally:
        sel.close()


class _ProxyHandler(socketserver.BaseRequestHandler):
    def handle(self):
        client = self.request
        upstream = None
        try:
            head, rest = _read_head(client)
            lines = head.decode("latin-1").split("\r\n")
            method, target, _version = lines[0].split(" ", 2)
            if method.upper() == "CONNECT":
                host, _, port = target.rpartition(":")
                host = host.strip("[]")
                port = int(port)
            else:
                parts = urlsplit(target)
                if parts.scheme != "http" or not parts.hostname:
                    raise FetchError(f"unsupported proxy target {target!r}", "unsupported")
                host, port = parts.hostname, parts.port or 80
            ip = resolve_safe(host, port)  # SSRF rules: public addresses only (loopback only with ALLOW_LOCAL)
            upstream = socket.create_connection((ip, port), timeout=10)
            upstream.settimeout(None)
            if method.upper() == "CONNECT":
                client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                if rest:
                    upstream.sendall(rest)
            else:  # plain http: forward in origin form, one request per connection
                path = parts.path or "/"
                if parts.query:
                    path += "?" + parts.query
                headers = [h for h in lines[1:] if h.split(":", 1)[0].strip().lower()
                           not in ("proxy-connection", "connection", "keep-alive", "proxy-authorization")]
                out = "\r\n".join([f"{method} {path} HTTP/1.1", *headers, "Connection: close"]) + "\r\n\r\n"
                upstream.sendall(out.encode("latin-1") + rest)
            _pipe(client, upstream)
        except FetchError:
            try:
                client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
        except (OSError, ValueError, ConnectionError):
            pass
        finally:
            if upstream is not None:
                upstream.close()


class VettingProxy(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _ProxyHandler)
        threading.Thread(target=self.serve_forever, name="render-proxy", daemon=True).start()

    def handle_error(self, request, client_address):  # a client hanging up mid-request: not worth a traceback
        log.debug("render proxy: request from %s failed", client_address, exc_info=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"


_proxy: VettingProxy | None = None
_proxy_lock = threading.Lock()


def _get_proxy() -> VettingProxy:
    global _proxy
    with _proxy_lock:
        if _proxy is None:
            _proxy = VettingProxy()
        return _proxy


_jobs: queue.Queue = queue.Queue()
_worker_lock = threading.Lock()
_worker: threading.Thread | None = None
_pw = None
_browser = None


def _run_jobs() -> None:
    while True:
        fn, args, fut = _jobs.get()
        if not fut.set_running_or_notify_cancel():
            continue
        try:
            fut.set_result(fn(*args))
        except BaseException as e:
            fut.set_exception(e)


def _call(fn, *args, timeout: float | None = None):
    """Run fn on the browser thread and wait for its result."""
    global _worker
    with _worker_lock:
        if _worker is None:
            _worker = threading.Thread(target=_run_jobs, name="playwright", daemon=True)
            _worker.start()
    fut: Future = Future()
    _jobs.put((fn, args, fut))
    return fut.result(timeout)


def _ensure_browser():
    global _pw, _browser
    if _browser is None or not _browser.is_connected():
        from playwright.sync_api import sync_playwright
        if _pw is None:
            _pw = sync_playwright().start()
        _browser = _pw.chromium.launch(proxy={"server": _get_proxy().url})
    return _browser


def _stop_browser() -> None:
    global _pw, _browser
    if _browser is not None:
        _browser.close()
        _browser = None
    if _pw is not None:
        _pw.stop()
        _pw = None


def start_browser() -> None:
    """Launch the shared browser now (app startup) instead of on the first check."""
    _call(_ensure_browser)


def stop_browser() -> None:
    if _worker is not None:
        _call(_stop_browser, timeout=15)


def rendered_hidden_groups(url: str, prefetched: dict[str, FetchResult] | None = None) -> list[dict]:
    """Hidden text groups as {"text", "nav"}; nav = pure navigation links, one per line."""
    return render_page(url, prefetched)["groups"]


def rendered_hidden_texts(url: str, prefetched: dict[str, FetchResult] | None = None) -> list[str]:
    return [g["text"] for g in rendered_hidden_groups(url, prefetched)]  # plain texts for older callers


def render_page(url: str, prefetched: dict[str, FetchResult] | None = None) -> dict:
    """Render the page. Returns {"groups", "html", "title", "status", "final_url", "challenge"}.

    Raises on any failure (Playwright missing, browser error, timeout, no response).
    prefetched maps URL -> already-fetched response, so the main page isn't downloaded twice.
    """
    # Launching the browser can take several seconds on a busy machine; give it its own limit so the
    # render limit below only covers rendering the page.
    _call(_ensure_browser, timeout=LAUNCH_TIMEOUT_S)
    out = _call(_render, url, dict(prefetched or {}), timeout=RENDER_TIMEOUT_MS / 1000 + 5)
    out["challenge"] = challenge_detected(out["html"], out["title"], out["status"])
    return out


def _render(url: str, cache: dict[str, FetchResult]) -> dict:
    count = 0

    def handle(route):
        nonlocal count
        req = route.request
        if req.resource_type in SKIP_RESOURCES or not req.url.startswith(("http://", "https://")):
            return route.abort()
        count += 1
        if count > MAX_SUBREQUESTS:
            return route.abort()
        resp = cache.get(req.url)
        if resp is None:
            return route.continue_()  # Chromium fetches it itself, through the vetting proxy
        headers = {k: v for k, v in resp.headers.items()
                   if k.lower() in ("content-type", "cache-control")}
        route.fulfill(status=resp.status_code, headers=headers, body=resp.content)

    context = _ensure_browser().new_context(service_workers="block")
    try:
        page = context.new_page()
        page.route("**/*", handle)
        response = page.goto(url, timeout=RENDER_TIMEOUT_MS, wait_until="domcontentloaded")
        if response is None:
            raise RuntimeError("no response")
        try:
            page.wait_for_load_state("networkidle", timeout=SETTLE_MS)
        except Exception:  # still busy after the settle time: read the page as it is now
            pass
        evidence = page.evaluate(HIDDEN_TEXT_JS, {})
        groups = [{"text": g["text"], "nav": g["nav"]} for g in evidence["hidden_snippets"]]
        return {"groups": groups, "html": page.content(), "title": page.title(),
                "status": response.status, "final_url": page.url}
    finally:
        context.close()

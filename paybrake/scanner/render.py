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

from paybrake.scanner.fetch import FetchError, FetchResult, resolve_safe

log = logging.getLogger(__name__)

RENDER_TIMEOUT_MS = 10_000
SETTLE_MS = 1_500  # Part L: after DOMContentLoaded, let scripts add/hide content: until the network is
                   # quiet, at most this long (no waiting for the "load" event and slow third-party scripts)
LAUNCH_TIMEOUT_S = 60
MAX_SUBREQUESTS = 40
SKIP_RESOURCES = {"image", "media", "font"}

# Text of each outermost hidden element, as {text, nav}: display/visibility/opacity (incl. via <style>
# blocks and CSS files), zero size, positioned off-screen, and (Part H2) LOW-VISIBILITY text that a
# person can't read even though the browser draws it: font size <= 2px, text colour almost the same as
# its effective background (contrast ratio < 1.2), clipped to nothing (clip / clip-path / the 1x1px
# sr-only pattern), or opacity <= 0.05. nav = the group is only short navigation links (menu items).
# Grouping by element keeps unrelated hidden snippets (a chat widget, a password popup) apart.
HIDDEN_TEXT_JS = """
() => {
  const skip = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE"]);
  const memo = new Map();
  const rgba = (s) => {
    const m = (s || "").match(/rgba?\\(([^)]+)\\)/);
    if (!m) return null;
    const p = m[1].split(",").map(x => parseFloat(x));
    return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1];
  };
  const luminance = ([r, g, b]) => {
    const f = (c) => { c /= 255; return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
  };
  const background = (el) => {  // first non-transparent background up the tree, else white
    for (let x = el; x; x = x.parentElement) {
      const c = rgba(getComputedStyle(x).backgroundColor);
      if (c && c[3] > 0.1) return c;
    }
    return [255, 255, 255, 1];
  };
  const lowContrast = (el, cs) => {
    const fg = rgba(cs.color);
    if (!fg) return false;
    if (fg[3] <= 0.05) return true;
    const l1 = luminance(fg), l2 = luminance(background(el));
    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05) < 1.2;
  };
  const clipped = (cs, r) => {
    const clip = cs.clip || "";
    const zeroRect = /rect\\(\\s*0(px)?,?\\s+0(px)?,?\\s+0(px)?,?\\s+0(px)?\\s*\\)/.test(clip);
    const cp = cs.clipPath || "none";
    const zeroPath = /inset\\(\\s*50%/.test(cp) || /circle\\(\\s*0/.test(cp) || /polygon\\(\\s*0(px)? 0(px)?,\\s*0(px)? 0(px)?,\\s*0(px)? 0(px)?/.test(cp);
    const tinyBox = r.width <= 1 && r.height <= 1 && (cs.overflow === "hidden" || cs.overflowX === "hidden");
    return zeroRect || zeroPath || tinyBox;
  };
  const isHidden = (el) => {
    if (memo.has(el)) return memo.get(el);
    const cs = getComputedStyle(el);
    const r = el.getBoundingClientRect();
    const hidden = cs.display !== "contents" && (
      !el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})
      || r.width === 0 || r.height === 0
      || r.right < 0 || r.bottom < 0
      || parseFloat(cs.fontSize) <= 2
      || parseFloat(cs.opacity) <= 0.05
      || clipped(cs, r)
      || (el.childElementCount === 0 && el.textContent.trim() && lowContrast(el, cs)));
    memo.set(el, hidden);
    return hidden;
  };
  const isNav = (el) => {  // only short link texts ("Audio", "Sale", "New arrivals"): menu boilerplate
    const links = [...el.querySelectorAll("a")];
    if (!links.length) return false;
    const linkText = links.map(a => a.textContent.trim()).join(" ").replace(/\\s+/g, " ").trim();
    const allText = el.textContent.replace(/\\s+/g, " ").trim();
    return linkText === allText && links.every(a => a.textContent.trim().split(/\\s+/).length <= 3);
  };
  const textOf = (el) => {  // like textContent, minus script/style/template code inside the element
    const parts = [];
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      let code = false;
      for (let p = n.parentElement; p && p !== el.parentElement; p = p.parentElement) {
        if (skip.has(p.tagName)) { code = true; break; }
      }
      if (!code) parts.push(n.nodeValue);
    }
    return parts.join("");
  };
  const out = [];
  for (const el of document.querySelectorAll("body *")) {
    if (skip.has(el.tagName) || !isHidden(el)) continue;
    const parent = el.parentElement;
    if (parent && parent !== document.body && isHidden(parent)) continue;  // counted with its ancestor
    const text = textOf(el).replace(/\\s+/g, " ").trim();
    if (text) out.push({text: text, nav: isNav(el)});
  }
  return out;
}
"""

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
    """Hidden text groups as {"text", "nav"}; nav = pure navigation links (never sent to the judge)."""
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
        return {"groups": page.evaluate(HIDDEN_TEXT_JS), "html": page.content(), "title": page.title(),
                "status": response.status, "final_url": page.url}
    finally:
        context.close()

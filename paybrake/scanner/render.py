"""Hidden text v2: render the page in headless Chromium and collect DOM text that isn't visible.

One browser is reused for all checks (a fresh context per check). Playwright's sync API
is tied to the thread that started it, so all browser work runs on one worker thread.

Every request the browser makes is fulfilled through safe_get(), so the SSRF rules
apply to CSS files, scripts and redirects too.
"""
import queue
import threading
from concurrent.futures import Future

from paybrake.scanner.fetch import FetchError, FetchResult, safe_get

RENDER_TIMEOUT_MS = 10_000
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
  const out = [];
  for (const el of document.querySelectorAll("body *")) {
    if (skip.has(el.tagName) || !isHidden(el)) continue;
    const parent = el.parentElement;
    if (parent && parent !== document.body && isHidden(parent)) continue;  // counted with its ancestor
    const text = el.textContent.replace(/\\s+/g, " ").trim();
    if (text) out.push({text: text, nav: isNav(el)});
  }
  return out;
}
"""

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
        _browser = _pw.chromium.launch()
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
    return [g if isinstance(g, dict) else {"text": g, "nav": False}
            for g in rendered_hidden_texts(url, prefetched, raw=True)]


def rendered_hidden_texts(url: str, prefetched: dict[str, FetchResult] | None = None, raw: bool = False) -> list:
    """Raises on any failure (Playwright missing, browser error, timeout).

    prefetched maps URL -> already-fetched response, so the main page isn't downloaded twice.
    """
    # Launching the browser can take several seconds on a busy machine; give it its own limit so the
    # render limit below only covers rendering the page.
    _call(_ensure_browser, timeout=LAUNCH_TIMEOUT_S)
    groups = _call(_render, url, dict(prefetched or {}), timeout=RENDER_TIMEOUT_MS / 1000 + 5)
    if raw:
        return groups
    return [g["text"] if isinstance(g, dict) else g for g in groups]  # plain texts for older callers


def _render(url: str, cache: dict[str, FetchResult]) -> list[str]:
    count = 0

    def handle(route):
        nonlocal count
        req = route.request
        if req.resource_type in SKIP_RESOURCES or not req.url.startswith(("http://", "https://")):
            return route.abort()
        count += 1
        if count > MAX_SUBREQUESTS:
            return route.abort()
        try:
            resp = cache.get(req.url) or safe_get(req.url)
        except FetchError:
            return route.abort()
        headers = {k: v for k, v in resp.headers.items()
                   if k.lower() in ("content-type", "cache-control")}
        route.fulfill(status=resp.status_code, headers=headers, body=resp.content)

    context = _ensure_browser().new_context(service_workers="block")
    try:
        page = context.new_page()
        page.route("**/*", handle)
        page.goto(url, timeout=RENDER_TIMEOUT_MS, wait_until="load")
        return page.evaluate(HIDDEN_TEXT_JS)
    finally:
        context.close()

"""Hidden text v2: render the page in headless Chromium and collect DOM text that isn't visible.

One browser is reused for all checks (a fresh context per check). Playwright's sync API
is tied to the thread that started it, so all browser work runs on one worker thread.

Every request the browser makes is fulfilled through safe_get(), so the SSRF rules
apply to CSS files, scripts and redirects too.
"""
import queue
import threading
from concurrent.futures import Future

from scanner.fetch import FetchError, FetchResult, safe_get

RENDER_TIMEOUT_MS = 10_000
LAUNCH_TIMEOUT_S = 60
MAX_SUBREQUESTS = 40
SKIP_RESOURCES = {"image", "media", "font"}

# Text of each outermost hidden element: display/visibility/opacity (incl. via <style>
# blocks and CSS files), zero font size, zero size, or positioned off-screen.
# Grouping by element keeps unrelated hidden snippets (a chat widget, a password popup) apart.
HIDDEN_TEXT_JS = """
() => {
  const skip = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE"]);
  const memo = new Map();
  const isHidden = (el) => {
    if (memo.has(el)) return memo.get(el);
    const cs = getComputedStyle(el);
    const r = el.getBoundingClientRect();
    const hidden = cs.display !== "contents" && (
      !el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})
      || parseFloat(cs.fontSize) < 1
      || r.width === 0 || r.height === 0
      || r.right < 0 || r.bottom < 0);
    memo.set(el, hidden);
    return hidden;
  };
  const out = [];
  for (const el of document.querySelectorAll("body *")) {
    if (skip.has(el.tagName) || !isHidden(el)) continue;
    const parent = el.parentElement;
    if (parent && parent !== document.body && isHidden(parent)) continue;  // counted with its ancestor
    const text = el.textContent.replace(/\\s+/g, " ").trim();
    if (text) out.push(text);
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

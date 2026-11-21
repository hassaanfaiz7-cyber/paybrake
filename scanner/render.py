"""Hidden text v2: render the page in headless Chromium and collect DOM text that isn't visible.

Every request the browser makes is fulfilled through safe_get(), so the SSRF rules
apply to CSS files, scripts and redirects too.
"""
from scanner.fetch import FetchError, FetchResult, safe_get

RENDER_TIMEOUT_MS = 10_000
MAX_SUBREQUESTS = 40
SKIP_RESOURCES = {"image", "media", "font"}

# Text nodes whose element is not visible: display/visibility/opacity (incl. via
# <style> blocks and CSS files), zero font size, zero size, or positioned off-screen.
HIDDEN_TEXT_JS = """
() => {
  const out = [];
  const skip = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE"]);
  const walker = document.createTreeWalker(document.body || document.documentElement, NodeFilter.SHOW_TEXT);
  let node;
  while ((node = walker.nextNode())) {
    const text = node.textContent.trim();
    const el = node.parentElement;
    if (!text || !el || skip.has(el.tagName)) continue;
    const cs = getComputedStyle(el);
    const r = el.getBoundingClientRect();
    const hidden = !el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})
      || parseFloat(cs.fontSize) < 1
      || r.width === 0 || r.height === 0
      || r.right < 0 || r.bottom < 0;
    if (hidden) out.push(text);
  }
  return out;
}
"""


def rendered_hidden_texts(url: str, prefetched: dict[str, FetchResult] | None = None) -> list[str]:
    """Raises on any failure (Playwright missing, browser error, timeout) so callers can fall back.

    prefetched maps URL -> already-fetched response, so the main page isn't downloaded twice.
    """
    from playwright.sync_api import sync_playwright

    cache = dict(prefetched or {})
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

    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            context = browser.new_context(service_workers="block")
            page = context.new_page()
            page.route("**/*", handle)
            page.goto(url, timeout=RENDER_TIMEOUT_MS, wait_until="load")
            return page.evaluate(HIDDEN_TEXT_JS)
        finally:
            browser.close()

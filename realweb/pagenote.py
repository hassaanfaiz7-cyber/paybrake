"""Part K: one headless visit per URL to record a page note (and, for fake shops, the displayed price).

Safety: headless Chromium only. No clicks, no form input, no downloads (accept_downloads=False),
no navigation beyond the URL and its own redirects. One visit per URL.

Usage: python realweb/pagenote.py realweb/sites.csv realweb/pagenotes.json [--only-label fake]
Output per URL: final URL, HTTP status, title, bot-wall/captcha flag + matched marker, and price
candidates found on the page (JSON-LD offers, then visible product-card prices).
"""
import argparse
import csv
import json
import re
import time

from playwright.sync_api import sync_playwright

BOT_MARKERS = (
    "just a moment", "attention required", "verify you are human", "are you a robot", "robot or human",
    "captcha", "access denied", "request blocked", "pardon our interruption", "please enable cookies",
    "checking your browser", "press & hold", "press and hold", "unusual traffic", "the request could not be satisfied",
)
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/130.0.0.0 Safari/537.36")

# Visible product cards: an element whose class mentions product/card/item and that holds a price-looking string.
CARD_JS = r"""
() => {
  const priceRe = /(?:[$€£₹]|Rs\.?|PKR|zł|PLN|EUR|USD|GBP)\s?\d[\d.,]*|\d[\d.,]*\s?(?:€|zł|PLN|EUR|USD|GBP)/i;
  const out = [];
  const seen = new Set();
  for (const el of document.querySelectorAll('[class*="product" i], [class*="card" i], [class*="item" i], li')) {
    const t = (el.innerText || '').trim().replace(/\s+/g, ' ');
    if (!t || t.length > 300 || seen.has(t)) continue;
    const m = t.match(priceRe);
    if (!m) continue;
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) continue;
    seen.add(t);
    out.push(t);
    if (out.length >= 8) break;
  }
  return out;
}
"""
LDJSON_JS = r"""
() => Array.from(document.querySelectorAll('script[type="application/ld+json"]')).map(s => s.textContent).slice(0, 10)
"""


def ld_prices(blobs: list[str]) -> list[dict]:
    found = []
    for b in blobs:
        try:
            data = json.loads(b)
        except Exception:
            continue
        stack = [data]
        while stack:
            d = stack.pop()
            if isinstance(d, list):
                stack.extend(d)
            elif isinstance(d, dict):
                if d.get("@type") in ("Product", ["Product"]) or "offers" in d:
                    offers = d.get("offers")
                    offers = offers if isinstance(offers, list) else [offers]
                    for o in offers:
                        if isinstance(o, dict) and (o.get("price") or o.get("lowPrice")):
                            found.append({"name": d.get("name"), "price": o.get("price") or o.get("lowPrice"),
                                          "currency": o.get("priceCurrency")})
                stack.extend(v for v in d.values() if isinstance(v, (dict, list)))
    return found[:5]


def visit(page, url: str) -> dict:
    note = {"url": url, "visited_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    try:
        resp = page.goto(url, timeout=25_000, wait_until="domcontentloaded")
        try:
            page.wait_for_load_state("load", timeout=8_000)
        except Exception:
            pass
        page.wait_for_timeout(2_500)  # let client-side rendering settle
        note["status"] = resp.status if resp else None
        note["final_url"] = page.url
        note["title"] = (page.title() or "")[:150]
        body = (page.inner_text("body") or "")[:4000].lower()
        hay = note["title"].lower() + " " + body[:1500]
        hits = [m for m in BOT_MARKERS if m in hay]
        note["bot_wall"] = bool(hits) or note["status"] in (403, 429, 503)
        note["bot_markers"] = hits
        note["body_chars"] = len(page.inner_text("body") or "")
        note["ld_prices"] = ld_prices(page.evaluate(LDJSON_JS))
        note["card_prices"] = page.evaluate(CARD_JS)
    except Exception as e:
        note["error"] = f"{type(e).__name__}: {str(e)[:200]}"
        note["final_url"] = page.url if page.url != "about:blank" else None
    return note


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("sites")
    ap.add_argument("out")
    ap.add_argument("--only-label")
    ap.add_argument("--urls", nargs="*", help="visit these URLs instead of the CSV")
    ap.add_argument("--pause", type=float, default=3.0)
    a = ap.parse_args()
    if a.urls:
        urls = a.urls
    else:
        rows = [r for r in csv.DictReader(open(a.sites)) if r["group"] != "dead"]
        urls = [r["url"] for r in rows if not a.only_label or r["label"] == a.only_label]
    notes = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        for url in urls:
            ctx = browser.new_context(user_agent=UA, accept_downloads=False, locale="en-US")
            page = ctx.new_page()
            page.on("dialog", lambda d: d.dismiss())
            n = visit(page, url)
            ctx.close()
            notes.append(n)
            print(json.dumps({k: n.get(k) for k in ("url", "status", "final_url", "title", "bot_wall", "error")}),
                  flush=True)
            time.sleep(a.pause)
        browser.close()
    json.dump(notes, open(a.out, "w"), indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()

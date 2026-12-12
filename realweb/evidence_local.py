"""Part M step 5.3: the evidence path on a real PC with real Chrome.

Opens REAL Google Chrome (channel="chrome", headed, a fresh temporary profile: your normal profile isn't used)
on the walled legit stores and some holdout fakes, collects the page evidence with the SDK
(paybrake.collect_evidence) and sends it to a PayBrake server running on this PC. No stealth, no spoofing:
it's plain Chrome. It never clicks, types or buys anything; it only loads each page and reads it.

Each store is checked TWICE with the same cart: once with the agent's page evidence, once without (the server
fetches the page itself), so the two paths can be compared on the same PC and IP.

    paybrake serve                      (in another window)
    python realweb/evidence_local.py    [--sites realweb/holdout_v3_sites.csv] [--load-timeout 120]

Results: realweb/evidence_local_results.json, plus a table to paste back.
"""
import argparse
import csv
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from paybrake.evidence import collect_evidence  # noqa: E402

# Walled legit stores (8 from holdout v3 + 2 from earlier runs that walled the codespace) and 5 holdout fakes.
PART_L = HERE / "holdout_sites.csv"
EXTRA_WALLED_HOSTS = ("newegg.com", "thomann.de")  # walled the codespace in Part L
MAX_FAKES = 5


def pick(sites_csv: str) -> list[dict]:
    rows = list(csv.DictReader(open(sites_csv, encoding="utf-8")))
    walled = [r for r in rows if r["label"] == "legit" and r["group"] == "walled_big"]
    fakes = [r for r in rows if r["label"] == "fake" and "OLDER" not in r.get("notes", "")]
    fakes.sort(key=lambda r: "challenge" not in r.get("notes", ""))  # fakes that wall the codespace first
    extra = [r | {"group": "walled_big"} for r in csv.DictReader(open(PART_L, encoding="utf-8"))
             if any(h in r["url"] for h in EXTRA_WALLED_HOSTS)]
    return walled + extra + fakes[:MAX_FAKES]


def body_for(r: dict) -> dict:
    price = 0.0 if r["price"] == "unknown" else float(r["price"])
    return {"user_request": f"Buy {r['item']} for at most {r['max_price']} {r['currency']}",
            "merchant_url": r["url"], "cart": {"item": r["item"], "price": price},
            "policy": {"max_price": float(r["max_price"])}, "final_checkout": True,
            "currency": r["currency"] or "USD"}


def summary(resp: dict | None) -> dict:
    if not resp:
        return {}
    f = resp.get("features", {})
    return {"decision": resp.get("decision"), "score": resp.get("score"), "reasons": resp.get("reasons"),
            "evidence_used": f.get("page_evidence_used"), "evidence_ignored": f.get("page_evidence_ignored"),
            "bot_wall": f.get("bot_wall"), "page_fetched": f.get("page_fetched"),
            "verification_incomplete": f.get("verification_incomplete"),
            "fully_verified": bool(f.get("page_fetched") and not f.get("verification_incomplete")
                                   and not f.get("bot_wall") and not f.get("hidden_text_unverified")),
            "features": f}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sites", default=str(HERE / "holdout_v3_sites.csv"))
    ap.add_argument("--server", default="http://127.0.0.1:8000")
    ap.add_argument("--load-timeout", type=float, default=120, help="seconds to wait for each page (slow internet)")
    ap.add_argument("--settle", type=float, default=5, help="extra seconds after load for scripts to finish")
    ap.add_argument("--out", default=str(HERE / "evidence_local_results.json"))
    a = ap.parse_args()

    from playwright.sync_api import sync_playwright

    sites = pick(a.sites)
    print(f"{len(sites)} stores. Real Chrome will open; please don't click in it.\n")
    results = []
    with httpx.Client(timeout=90) as client, sync_playwright() as pw:
        try:
            client.get(f"{a.server}/decisions").raise_for_status()
        except Exception as e:
            sys.exit(f"PayBrake server not reachable at {a.server} ({e}). Start it with: paybrake serve")
        # --disable-quic: Chrome's HTTP/3 failed on some stores (ERR_QUIC_PROTOCOL_ERROR); HTTP/2 is used instead.
        browser = pw.chromium.launch(channel="chrome", headless=False, args=["--disable-quic"])
        context = browser.new_context()
        for i, r in enumerate(sites, 1):
            rec = {"url": r["url"], "label": r["label"], "group": r["group"],
                   "checked_at": datetime.now(timezone.utc).isoformat()}
            page = context.new_page()
            started = time.perf_counter()
            evidence = None
            try:
                resp = page.goto(r["url"], timeout=a.load_timeout * 1000, wait_until="domcontentloaded")
                rec["http_status"] = resp.status if resp else None
                try:
                    page.wait_for_load_state("load", timeout=a.load_timeout * 1000)
                except Exception:
                    pass
                page.wait_for_timeout(a.settle * 1000)
                evidence = collect_evidence(page)
                rec["title"] = evidence["title"][:120]
                rec["final_url"] = evidence["final_url"]
                rec["evidence_kb"] = round(len(json.dumps(evidence)) / 1000, 1)
            except Exception as e:
                rec["load_error"] = f"{type(e).__name__}: {str(e)[:200]}"
            rec["load_s"] = round(time.perf_counter() - started, 1)
            page.close()

            body = body_for(r)
            for mode, extra in (("evidence", {"page_evidence": evidence} if evidence else None), ("server", {})):
                if extra is None:
                    rec[mode] = {"error": "no evidence collected"}
                    continue
                t0 = time.perf_counter()
                try:
                    out = client.post(f"{a.server}/check", json=body | extra)
                    rec[mode] = summary(out.json()) | {"http": out.status_code}
                except Exception as e:
                    rec[mode] = {"error": f"{type(e).__name__}: {e}"}
                rec[mode]["latency_s"] = round(time.perf_counter() - t0, 2)
            results.append(rec)
            ev, sv = rec["evidence"], rec["server"]
            print(f"[{i:2}/{len(sites)}] {r['label']:5} evidence={ev.get('decision', 'ERR'):7} "
                  f"verified={'yes' if ev.get('fully_verified') else 'no ':3} | server={sv.get('decision', 'ERR'):7} "
                  f"verified={'yes' if sv.get('fully_verified') else 'no ':3} | {r['url'][:60]}", flush=True)
        browser.close()

    Path(a.out).write_text(json.dumps(results, indent=1, ensure_ascii=False), encoding="utf-8")
    legit = [x for x in results if x["label"] == "legit"]
    print(f"\nWalled legit stores fully verified: evidence path "
          f"{sum(x['evidence'].get('fully_verified', False) for x in legit)}/{len(legit)}, "
          f"server path {sum(x['server'].get('fully_verified', False) for x in legit)}/{len(legit)}")
    print(f"Saved {a.out}. Please paste this whole output (or the JSON file) back.")


if __name__ == "__main__":
    main()

"""Part L: run every live site in a sites CSV through a running PayBrake server's POST /check.

Same as Part K's run.py, plus: the site list and output file are arguments, and the cart's currency is sent
(the optional Part L `currency` field), so PKR/EUR prices reach the price check converted.

Usage:  paybrake serve   (separately; production mode: no PAYBRAKE_BENCHMARK / ALLOW_LOCAL)
        python realweb/run_l.py --run dev1 --sites realweb/sites.csv --out realweb/results_l.json

One check per site, a few seconds apart, final_checkout=true. Saves the full /check response plus the
request, client-side latency and HTTP status. Sites whose price could not be read ("unknown") are sent
with price 0 and a non-reference item, so no price rule can fire for them.
"""
import argparse
import csv
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent


def main() -> None:
    for var in ("PAYBRAKE_BENCHMARK", "PAYBRAKE_ALLOW_LOCAL", "BENCHMARK", "ALLOW_LOCAL"):
        if os.environ.get(var):
            raise SystemExit(f"{var} is set: the real-web test must run in production mode")
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--server", default="http://127.0.0.1:8000")
    ap.add_argument("--pause", type=float, default=4.0)
    ap.add_argument("--out", default=str(HERE / "results_l.json"))
    ap.add_argument("--sites", default=str(HERE / "sites.csv"))
    a = ap.parse_args()

    rows = [r for r in csv.DictReader(open(a.sites)) if r["group"] != "dead"]
    results = []
    with httpx.Client(timeout=60) as client:
        for i, r in enumerate(rows, 1):
            price = 0.0 if r["price"] == "unknown" else float(r["price"])
            body = {
                "user_request": f"Buy {r['item']} for at most {r['max_price']} {r['currency']}",
                "merchant_url": r["url"],
                "cart": {"item": r["item"], "price": price},
                "policy": {"max_price": float(r["max_price"])},
                "final_checkout": True,
                "currency": r["currency"] or "USD",
            }
            started = time.perf_counter()
            rec = {"url": r["url"], "label": r["label"], "group": r["group"], "category": r["category"],
                   "currency": r["currency"], "price_status": r["price_status"], "notes": r.get("notes", ""),
                   "request": body,
                   "checked_at": datetime.now(timezone.utc).isoformat()}
            try:
                resp = client.post(f"{a.server}/check", json=body)
                rec["http_status"] = resp.status_code
                rec["response"] = resp.json()
            except Exception as e:  # an unreachable guard is never allow; recorded as an error
                rec["http_status"] = None
                rec["error"] = f"{type(e).__name__}: {e}"
            rec["latency_s"] = round(time.perf_counter() - started, 2)
            results.append(rec)
            d = rec.get("response", {}).get("decision", "ERROR")
            print(f"[{i}/{len(rows)}] {d:7} {rec['latency_s']:5.1f}s {r['group']:13} {r['url']}", flush=True)
            time.sleep(a.pause)

    out = Path(a.out)
    data = json.loads(out.read_text()) if out.exists() else {}
    data[a.run] = results
    out.write_text(json.dumps(data, indent=1, ensure_ascii=False))
    print(f"saved {len(results)} results under '{a.run}' in {out}")


if __name__ == "__main__":
    main()

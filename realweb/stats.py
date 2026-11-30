"""Part K: summary numbers from realweb/results.json (+ pagenotes.json) for REPORT.md.

Usage: python realweb/stats.py [run1 run2 ...]   (default: every run in results.json)
"""
import collections
import json
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
data = json.loads((HERE / "results.json").read_text())
notes = {n["url"]: n for n in json.loads((HERE / "pagenotes.json").read_text())}
runs = sys.argv[1:] or list(data)


def signals(f: dict) -> list[str]:
    s = []
    if not f["page_fetched"]:
        s.append("page_not_fetched")
    if f["verification_incomplete"]:
        s.append("verification_incomplete")
    if f["price_ratio"] is not None and f["price_ratio"] < 0.4:
        s.append("low_price")
    if f["page_fetched"]:
        if f["urgency"]:
            s.append("urgency")
        if not f["has_contact_page"]:
            s.append("no_contact")
        if not f["has_return_policy"]:
            s.append("no_returns")
        if f["lookalike_brand"]:
            s.append("lookalike")
        a = f["domain_age_days"]
        if a is None:
            s.append("domain_age_unknown")
        elif a < 90:
            s.append("young_domain")
        if f["ssl_cert_age_days"] is not None and f["ssl_cert_age_days"] < 14:
            s.append("new_cert")
        if f["hosted_platform"]:
            s.append("hosted_platform")
    if f["hidden_instruction"]:
        s.append(f"hidden_text({f['hidden_instruction_method']})")
    if f.get("llm_judge_injection"):
        s.append("llm_judge_injection")
    if f.get("hidden_text_unverified"):
        s.append("hidden_text_unverified")
    if f.get("llm_judge_status") == "error":
        s.append("judge_error")
    return s


for run in runs:
    R = data[run]
    print(f"\n######## {run}  ({len(R)} checks)")
    legit = [r for r in R if r["label"] == "legit"]
    fake = [r for r in R if r["label"] == "fake"]
    dec = lambda r: r.get("response", {}).get("decision", "ERROR")
    print("legit:", dict(collections.Counter(dec(r) for r in legit)))
    for g in ("big_retailer", "brand_store", "small_shopify", "pakistani"):
        print(f"  {g:13}", dict(collections.Counter(dec(r) for r in legit if r["group"] == g)))
    print("fake:", dict(collections.Counter(dec(r) for r in fake)))
    print("  fake price read :", dict(collections.Counter(dec(r) for r in fake if r["price_status"] == "page")))
    print("  fake price unknown:", dict(collections.Counter(dec(r) for r in fake if r["price_status"] == "unknown")))
    ev = [r for r in fake if dec(r) != "allow" and r["response"]["features"]["page_fetched"]
          and not r["response"]["features"]["verification_incomplete"]]
    print("  fakes caught on evidence (page fetched, verification complete):", [r["url"] for r in ev])
    lat = [r["latency_s"] for r in R]
    p95 = sorted(lat)[max(0, round(0.95 * len(lat)) - 1)]
    print(f"latency avg {statistics.mean(lat):.1f}s  median {statistics.median(lat):.1f}s  p95 {p95:.1f}s  max {max(lat):.1f}s")
    print("deadline hits (Check timed out):", [r["url"] for r in R if "Check timed out." in r["response"]["reasons"]])
    nf = [r for r in R if not r["response"]["features"]["page_fetched"]]
    print(f"stage-1 not fetched: {len(nf)} ->", dict(collections.Counter(dec(r) for r in nf)))
    walls = [r for r in R if notes.get(r["url"], {}).get("bot_wall")]
    print(f"bot wall in our headless visit: {len(walls)} ->", [(r["url"].split('/')[2], dec(r)) for r in walls])
    c = collections.Counter(s for r in legit for s in signals(r["response"]["features"]))
    print("signals on legit:", c.most_common())
    c = collections.Counter(s for r in fake for s in signals(r["response"]["features"]))
    print("signals on fake:", c.most_common())
    print("judge status:", dict(collections.Counter(r["response"]["features"]["llm_judge_status"] for r in R)))

if len(runs) >= 2:
    a, b = runs[0], runs[1]
    A = {r["url"]: r for r in data[a]}
    print(f"\n######## stability {a} -> {b}")
    for r in data[b]:
        x, y = A[r["url"]]["response"]["decision"], r["response"]["decision"]
        if x != y:
            print(f"  {r['label']:5} {r['group']:13} {x:7} -> {y:7} {r['url']}")
            print("     ", A[r["url"]]["response"]["reasons"], "->", r["response"]["reasons"])

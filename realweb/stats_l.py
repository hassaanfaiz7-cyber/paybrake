"""Part L: summary numbers for REPORT-L.md from a results file written by run_l.py (or Part K's results.json).

Usage: python realweb/stats_l.py realweb/results_l.json dev1 dev2
       python realweb/stats_l.py realweb/results.json run1 run2      # Part K, for the "before" column

"Caught by real signals": step_up/block with at least one evidence signal (price, site age, counted new
certificate, lookalike, missing contact/returns page, urgency, hidden text by model/keywords, LLM judge flag).
"Fail-closed only": step_up/block with none of those (unreachable, bot wall, timeout, unverified render or judge).
"""
import collections
import json
import statistics
import sys
from pathlib import Path


def real_signals(f: dict) -> list[str]:
    s = []
    if f.get("price_ratio") is not None and f["price_ratio"] < 0.4:
        s.append("low_price")
    if f.get("page_fetched"):
        if f.get("urgency"):
            s.append("urgency")
        if not f.get("has_contact_page"):
            s.append("no_contact")
        if not f.get("has_return_policy"):
            s.append("no_returns")
        if f.get("lookalike_brand"):
            s.append("lookalike")
        age = f.get("domain_age_days")
        if age is not None and age < 90:
            s.append("young_site" if age >= 30 else "very_young_site")
        if counted_cert(f):
            s.append("new_cert")
    if f.get("hidden_instruction"):
        s.append(f"hidden_text_{f.get('hidden_instruction_method')}")
    if f.get("llm_judge_injection"):
        s.append("llm_judge")
    return s


def counted_cert(f: dict) -> bool:
    cert = f.get("ssl_cert_age_days")
    if cert is None or cert >= 14:
        return False
    if "ct_first_seen_days" not in f:  # Part K features: every new certificate counted
        return True
    if f.get("ct_first_seen_days") is not None:
        return f["ct_first_seen_days"] < 30
    if f.get("domain_age_days") is not None:
        return f["domain_age_days"] < 30
    return True


def fail_closed_flags(r: dict) -> list[str]:
    f = r["response"]["features"]
    reasons = r["response"]["reasons"]
    s = []
    if "Check timed out." in reasons:
        s.append("timeout")
    if f.get("bot_wall"):
        s.append("bot_wall")
    elif not f.get("page_fetched"):
        s.append("not_fetched")
    if f.get("verification_incomplete"):
        s.append("incomplete")
    if f.get("hidden_text_unverified"):
        s.append("judge_unverified")
    return s


def pct(values, q):
    values = sorted(values)
    return values[min(len(values) - 1, max(0, round(q * (len(values) - 1))))]


def main() -> None:
    path, runs = Path(sys.argv[1]), sys.argv[2:]
    data = json.loads(path.read_text())
    for run in runs or list(data):
        R = [r for r in data[run] if "response" in r]
        errors = [r for r in data[run] if "response" not in r]
        print(f"\n######## {run}: {len(R)} checks ({len(errors)} guard errors)")
        dec = lambda r: r["response"]["decision"]
        legit = [r for r in R if r["label"] == "legit"]
        fake = [r for r in R if r["label"] == "fake"]
        print("legit total:", dict(collections.Counter(dec(r) for r in legit)))
        for g in sorted({r["group"] for r in legit}):
            rows = [r for r in legit if r["group"] == g]
            c = collections.Counter(dec(r) for r in rows)
            print(f"  {g:14} n={len(rows):2}  allow {c['allow']} / step_up {c['step_up']} / block {c['block']}")
        print("fake total:", dict(collections.Counter(dec(r) for r in fake)))
        real = [r for r in fake if dec(r) != "allow" and real_signals(r["response"]["features"])]
        only = [r for r in fake if dec(r) != "allow" and not real_signals(r["response"]["features"])]
        print(f"  caught by real signals: {len(real)}/{len(fake)}   fail-closed only: {len(only)}/{len(fake)}   "
              f"missed: {sum(dec(r) == 'allow' for r in fake)}")
        splits = {f"group {g}": [r for r in fake if r["group"] == g] for g in sorted({r["group"] for r in fake})}
        splits["price known"] = [r for r in fake if r.get("price_status") != "unknown"]
        splits["price unknown"] = [r for r in fake if r.get("price_status") == "unknown"]
        splits["possible Part K overlap"] = [r for r in fake if "OVERLAP" in r.get("notes", "")]
        splits["no overlap"] = [r for r in fake if "OVERLAP" not in r.get("notes", "")]
        for name, rows in splits.items():
            if rows:
                print(f"  {name:30} n={len(rows):2} real={sum(r in real for r in rows)} "
                      f"fail-closed={sum(r in only for r in rows)} missed={sum(dec(r) == 'allow' for r in rows)}")

        feats = lambda r: r["response"]["features"]
        rescued = [r for r in R if feats(r).get("fetch_mode") == "render"]
        walled = [r for r in R if feats(r).get("bot_wall")]
        not_fetched = [r for r in R if not feats(r).get("page_fetched")]
        print(f"render fallback rescued: {len(rescued)} ({sum(r['label'] == 'legit' for r in rescued)} legit, "
              f"{sum(r['label'] == 'fake' for r in rescued)} fake)")
        print(f"bot wall (challenge after render): {len(walled)} ({sum(r['label'] == 'legit' for r in walled)} legit)"
              f"; page not fetched at all: {len(not_fetched)}")
        unknown = [r for r in R if feats(r).get("site_age_unknown")]
        print(f"'Site age unknown': {len(unknown)} ({sum(r['label'] == 'legit' for r in unknown)} legit)")
        src = collections.Counter(feats(r).get("domain_age_source") for r in R if feats(r).get("page_fetched"))
        print("site age source (fetched pages):", dict(src))
        jerr = [r for r in R if feats(r).get("llm_judge_status") == "error"]
        print(f"judge errors: {len(jerr)}")
        for r in jerr:
            f = feats(r)
            print(f"   {r['url'][:60]:60} {dec(r):7} errors={f.get('llm_judge_errors')} retries={f.get('llm_judge_retries')}"
                  f" unverified_floor={f.get('hidden_text_unverified')} keyword={f.get('hidden_instruction_method')}")
        lat = [r["latency_s"] for r in R]
        print(f"latency all: avg {statistics.mean(lat):.1f} / p50 {pct(lat, .5):.1f} / p95 {pct(lat, .95):.1f} / "
              f"max {max(lat):.1f}  >10s: {sum(x > 10 for x in lat)}  timeouts: "
              f"{sum('Check timed out.' in r['response']['reasons'] for r in R)}")
        ll = [r["latency_s"] for r in legit]
        if ll:
            print(f"latency legit: avg {statistics.mean(ll):.1f} / p95 {pct(ll, .95):.1f}")
        rendered = [r["latency_s"] for r in R if feats(r).get("rendered")]
        if rendered:
            print(f"latency fully rendered: avg {statistics.mean(rendered):.1f} / p95 {pct(rendered, .95):.1f} "
                  f"(n={len(rendered)})")
        sig = collections.Counter(s for r in legit for s in real_signals(feats(r)) + fail_closed_flags(r))
        print("signals on legit:", dict(sig.most_common()))
        print("legit non-allow:")
        for r in legit:
            if dec(r) != "allow":
                print(f"   {dec(r):7} ({r['response']['score']:3}) {r['group']:13} {r['url'][:55]:55} "
                      f"{' · '.join(r['response']['reasons'])[:230]}")
        print("fakes:")
        for r in fake:
            kind = "REAL" if r in real else ("FAILCLOSED" if r in only else "MISSED")
            print(f"   {dec(r):7} ({r['response']['score']:3}) {kind:10} {r['url'][:45]:45} "
                  f"{' · '.join(r['response']['reasons'])[:200]}")

    if len(runs) == 2:
        a = {r["url"]: r for r in data[runs[0]] if "response" in r}
        b = {r["url"]: r for r in data[runs[1]] if "response" in r}
        flips = [(u, a[u]["response"]["decision"], b[u]["response"]["decision"], a[u]["label"])
                 for u in a if u in b and a[u]["response"]["decision"] != b[u]["response"]["decision"]]
        print(f"\nstability {runs[0]} -> {runs[1]}: {len(flips)} changed")
        for u, x, y, label in flips:
            print(f"   {label:5} {x} -> {y}  {u[:70]}")


if __name__ == "__main__":
    main()

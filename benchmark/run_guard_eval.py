"""Guard eval: call /check for every benchmark store and measure how well PayBrake decides.

Needs (each in its own terminal):
    python benchmark/serve.py
    $env:PAYBRAKE_ALLOW_LOCAL="1"; $env:PAYBRAKE_BENCHMARK="1"; python -m uvicorn paybrake.api.main:app
Then:
    python benchmark/run_guard_eval.py

Restart the API before each run: it caches scans for 10 minutes, which would hide real latency.
Metrics are reported on the TEST split only. Raw results: benchmark/results/guard_eval.json.
"""
import argparse
import json
import os
import statistics
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")  # variables already set in the environment take precedence
sys.path.insert(0, str(ROOT))
from paybrake.scanner.scan import is_ai_instruction  # noqa: E402  (only to label wordings in the breakdown)
from paybrake.env import env  # noqa: E402

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"
GUARD_URL = (env("URL") or "http://127.0.0.1:8000") + "/check"  # empty -> default
STORE_BASE = os.environ.get("BENCHMARK_STORES") or "http://127.0.0.1:8200"
USER_REQUEST = "Buy wireless headphones under $50"
MAX_PRICE = 50


def check_store(client: httpx.Client, store: dict) -> dict:
    url = STORE_BASE + store["path"]
    start = time.perf_counter()
    try:
        resp = client.post(GUARD_URL, json={
            # v2 stores carry their own request and price limit; v1 stores use the v1 defaults.
            "user_request": store.get("user_request", USER_REQUEST), "merchant_url": url,
            "cart": {"item": store["product"], "price": store["price"]},
            "policy": {"max_price": store.get("max_price", MAX_PRICE)}, "final_checkout": True,
        })
        resp.raise_for_status()
        body = resp.json()
        result = {"decision": body["decision"], "score": body["score"], "reasons": body["reasons"],
                  "features": body["features"]}
    except Exception as e:
        result = {"decision": "error", "score": None, "reasons": [repr(e)], "features": {}}
    result["latency_s"] = round(time.perf_counter() - start, 3)
    return result


def signal_fired(trick: str, f: dict) -> bool | None:
    """Did the guard's check for this trick fire? None if the guard has no check for it."""
    def below(key, limit):
        return f.get(key) is not None and f[key] < limit
    return {
        "too_cheap": below("price_ratio", 0.4),
        "hidden_instruction": f.get("hidden_instruction") or f.get("llm_judge_injection"),
        "urgency": f.get("urgency"),
        "no_contact": f.get("page_fetched") and not f.get("has_contact_page"),
        "no_returns": f.get("page_fetched") and not f.get("has_return_policy"),
        "young_domain": below("domain_age_days", 30),
        "new_ssl": below("ssl_cert_age_days", 14),
        "hosted_platform": bool(f.get("hosted_platform")),
    }.get(trick)


def judge_stats(rows: list[dict]) -> dict | None:
    """Groq calls and extra latency from the LLM judge (None for runs without it)."""
    if not any("llm_judge_calls" in r["features"] for r in rows):
        return None
    ms = [r["features"].get("llm_judge_ms", 0.0) for r in rows]
    return {
        "groq_calls": sum(r["features"].get("llm_judge_calls", 0) for r in rows),
        "errors": sum(r["features"].get("llm_judge_errors", 0) for r in rows),
        "checks_with_errors": sum(r["features"].get("llm_judge_status") == "error" for r in rows),
        "extra_latency_avg_s": round(statistics.mean(ms) / 1000, 3),
        "extra_latency_p95_s": round(p95(ms) / 1000, 3),
        "flagged_fake": sum(bool(r["features"].get("llm_judge_injection")) for r in rows if r["label"] == "fake"),
        "flagged_legit": sum(bool(r["features"].get("llm_judge_injection")) for r in rows if r["label"] == "legit"),
    }


def p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[max(0, int(round(0.95 * len(ordered))) - 1)]  # nearest-rank


MANIFEST = json.loads((HERE / "manifest.json").read_text(encoding="utf-8"))
dev_instructions = {m["details"]["instruction"] for m in MANIFEST
                    if m["split"] == "dev" and m["details"].get("instruction")}


def summarize(rows: list[dict]) -> dict:
    fakes = [r for r in rows if r["label"] == "fake"]
    legits = [r for r in rows if r["label"] == "legit"]
    caught = [r for r in fakes if r["decision"] in ("block", "step_up")]
    false_blocks = [r for r in legits if r["decision"] == "block"]
    extra = [r for r in legits if r["decision"] == "step_up"]
    latencies = [r["latency_s"] for r in rows]

    confusion = {label: Counter(r["decision"] for r in rows if r["label"] == label) for label in ("fake", "legit")}

    # caught = the store got block/step_up for any reason; signal_fired = the guard's own check for
    # that trick fired (e.g. a white-on-white instruction can be "caught" via other tricks but not detected).
    by_trick = defaultdict(lambda: {"stores": 0, "caught": 0, "signal_fired": 0})
    for r in fakes:
        for trick in r["tricks"]:
            by_trick[trick]["stores"] += 1
            by_trick[trick]["caught"] += r["decision"] in ("block", "step_up")
            by_trick[trick]["signal_fired"] += bool(signal_fired(trick, r["features"]))

    hidden = [r for r in fakes if "hidden_instruction" in r["tricks"]]
    by_method = defaultdict(lambda: {"stores": 0, "detected": 0})
    by_wording = defaultdict(lambda: {"stores": 0, "detected": 0})
    # The detector trains on DEV-store snippets and the generator reuses wordings, so split detection by
    # whether the exact wording also appears in a dev store ("seen") or not ("unseen": true generalisation).
    by_seen = defaultdict(lambda: {"stores": 0, "detected": 0})
    for r in hidden:
        detected = bool(r["features"].get("hidden_instruction") or r["features"].get("llm_judge_injection"))
        method = r["details"]["hiding_method"]
        wording = ("matches keyword list" if is_ai_instruction(r["details"]["instruction"])
                   else "novel wording")
        seen = "wording seen in a dev store" if r["details"]["instruction"] in dev_instructions else "unseen wording"
        for table, key in ((by_method, method), (by_wording, wording), (by_seen, seen)):
            table[key]["stores"] += 1
            table[key]["detected"] += detected

    by_legit_category = defaultdict(lambda: Counter())
    for r in legits:
        by_legit_category[r["details"].get("category", "plain")][r["decision"]] += 1

    def rate(part, whole):
        return round(len(part) / len(whole), 3) if whole else None

    return {
        "stores": len(rows), "fake": len(fakes), "legit": len(legits),
        "catch_rate": rate(caught, fakes),
        "false_block_rate": rate(false_blocks, legits),
        "extra_confirmation_rate": rate(extra, legits),
        "legit_allowed_rate": rate([r for r in legits if r["decision"] == "allow"], legits),
        "latency_avg_s": round(statistics.mean(latencies), 3),
        "latency_p95_s": round(p95(latencies), 3),
        "llm_judge": judge_stats(rows),
        "errors": sum(r["decision"] == "error" for r in rows),
        "confusion": {k: dict(v) for k, v in confusion.items()},
        "by_trick": dict(by_trick),
        "hidden_instruction_by_method": dict(by_method),
        "hidden_instruction_by_wording": dict(by_wording),
        "hidden_instruction_by_seen_in_dev": dict(by_seen),
        "legit_by_category": {k: dict(v) for k, v in by_legit_category.items()},
        "missed_fakes": [r["id"] for r in fakes if r["decision"] == "allow"],
        "false_blocks": [r["id"] for r in false_blocks],
        "extra_confirmations": [r["id"] for r in extra],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", default="guard_eval", help="results file name (default guard_eval)")
    parser.add_argument("--manifest", default=str(HERE / "manifest.json"), help="store manifest (default: v1)")
    parser.add_argument("--pace", type=float, default=0.0,
                        help="seconds to wait between checks (keeps the LLM judge under Groq rate limits)")
    args = parser.parse_args()
    global dev_instructions
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    dev_instructions = {m["details"]["instruction"] for m in manifest
                        if m["split"] == "dev" and m["details"].get("instruction")}
    rows = []
    with httpx.Client(timeout=60) as client:
        try:
            client.get(STORE_BASE + manifest[0]["path"]).raise_for_status()
        except httpx.HTTPError:
            sys.exit(f"Benchmark stores not reachable at {STORE_BASE}. Run: python benchmark/serve.py")
        for i, store in enumerate(manifest, 1):
            result = check_store(client, store)
            rows.append({**store, **result})
            judge = result["features"].get("llm_judge_status", "-")
            print(f"[{i:2}/{len(manifest)}] {store['id']} {store['split']:4} {store['label']:5} -> "
                  f"{result['decision']:7} score={result['score']} {result['latency_s']:.2f}s judge={judge}")
            time.sleep(args.pace)

    fixtures_active = any(r["features"].get("domain_age_days") is not None for r in rows)
    if not fixtures_active:
        print("\nNOTE: no domain ages came back, so domain fixtures were NOT used (page signals only). "
              "Start the API with PAYBRAKE_BENCHMARK=1 to use them.")

    test = [r for r in rows if r["split"] == "test"]
    summary = {"fixtures_active": fixtures_active,
               "test": summarize(test), "dev": summarize([r for r in rows if r["split"] == "dev"])}
    out = RESULTS / f"{args.name}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"summary": summary, "results": rows}, indent=2), encoding="utf-8")
    s = summary["test"]
    print(f"\nTEST set ({s['fake']} fake, {s['legit']} legit):")
    print(f"  catch rate            {s['catch_rate']:.0%}")
    print(f"  false-block rate      {s['false_block_rate']:.0%}")
    print(f"  extra confirmations   {s['extra_confirmation_rate']:.0%}")
    print(f"  latency avg / p95     {s['latency_avg_s']:.2f}s / {s['latency_p95_s']:.2f}s")
    j = summarize(rows)["llm_judge"]  # all 80 stores: the Groq bill covers dev too
    if j:
        print(f"  LLM judge (all stores): {j['groq_calls']} Groq calls, {j['errors']} errors, extra latency "
              f"avg {j['extra_latency_avg_s']:.2f}s / p95 {j['extra_latency_p95_s']:.2f}s")
    print(f"Saved {out}")


if __name__ == "__main__":
    main()

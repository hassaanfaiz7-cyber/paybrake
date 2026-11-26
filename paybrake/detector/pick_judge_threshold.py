"""Pick the LLM judge's confidence threshold on the benchmark DEV set (never the test set).

    python paybrake/detector/pick_judge_threshold.py

Scans every dev store the way the scanner does, sends each hidden-text group to the judge
(paced for Groq rate limits; rate-limited calls are retried), and gives each store the highest
confidence among its "injection" verdicts. Positives are dev fakes with a hidden instruction,
negatives all other dev stores. Best F1 wins; ties go to the middle of the tied range.
The judge is not trained on anything, so there is no train/dev overlap to correct for.
"""
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # the paybrake package
REPO = ROOT.parent
sys.path.insert(0, str(REPO))
THRESHOLDS = [0.5, 0.6, 0.7, 0.8, 0.85, 0.9, 0.95, 0.99]
PAUSE_S = 4      # between Groq calls: ~15 calls/min fits an 8,000 tokens/minute limit
RETRIES = 4


def judge_with_retry(llm_judge, snippet: str) -> dict:
    for attempt in range(RETRIES):
        verdict = llm_judge.judge(snippet)
        if verdict["status"] == "ok":
            return verdict
        time.sleep(15 * (attempt + 1))  # rate limit or timeout: back off and retry
    return verdict


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    from paybrake.detector import llm_judge
    from paybrake.detector.pick_threshold import collect_groups
    from paybrake.scanner import rules
    from paybrake.scanner.scan import JUDGE_MIN_CHARS

    if not llm_judge.warm_up():
        sys.exit("LLM judge unavailable: set GROQ_API_KEY (e.g. in .env).")
    manifest = json.loads((REPO / "benchmark" / "manifest.json").read_text(encoding="utf-8"))
    dev = [m for m in manifest if m["split"] == "dev"]
    rules.RULES["llm_judge"]["enabled"] = False  # collect the groups without calling the judge yet
    print(f"scanning {len(dev)} dev stores...")
    groups = collect_groups(dev)
    rules.RULES["llm_judge"]["enabled"] = True

    rows, calls, errors = [], 0, 0
    for m in dev:
        texts = list(dict.fromkeys(g for g in groups[m["id"]] if len(g) >= JUDGE_MIN_CHARS))
        best = 0.0
        for text in texts:
            verdict = judge_with_retry(llm_judge, text)
            calls += not verdict["cached"]
            errors += verdict["status"] != "ok"
            if verdict["status"] == "ok" and verdict["injection"]:
                best = max(best, verdict["confidence"])
            if not verdict["cached"]:
                time.sleep(PAUSE_S)
        positive = "hidden_instruction" in m["tricks"]
        rows.append((best, positive, m))
        print(f"  {m['id']} {'INJECTED' if positive else 'clean   '} groups={len(texts)} judge={best:.2f}")

    print(f"\nGroq calls: {calls}, unrecoverable errors: {errors}")
    print(f"{'threshold':>9}  {'TP':>3} {'FP':>3} {'FN':>3}   F1")
    f1s = {}
    for th in THRESHOLDS:
        tp = sum(s >= th and p for s, p, _ in rows)
        fp = sum(s >= th and not p for s, p, _ in rows)
        fn = sum(s < th and p for s, p, _ in rows)
        f1s[th] = 2 * tp / (2 * tp + fp + fn) if tp else 0.0
        print(f"{th:>9}  {tp:>3} {fp:>3} {fn:>3}   {f1s[th]:.2f}")
    # Ties -> the middle of the best-F1 range, not its edge: the judge's confidences cluster near
    # 0.95-0.99, so a threshold at the edge of the plateau would drop injections rated slightly lower.
    best_f1 = max(f1s.values())
    plateau = [th for th in THRESHOLDS if f1s[th] == best_f1]
    chosen = (plateau[len(plateau) // 2], best_f1)
    print(f"\nbest-F1 thresholds: {plateau}; chosen judge threshold on DEV: {chosen[0]} (F1 {chosen[1]:.2f})")
    (ROOT / "detector" / "data" / "judge_threshold_pick.json").write_text(json.dumps(
        {"threshold": chosen[0], "f1": chosen[1], "groq_calls": calls, "errors": errors,
         "scores": {m["id"]: s for s, _, m in rows}}, indent=2))


if __name__ == "__main__":
    main()

"""Measure the LLM judge on the Part H2b evaluation texts (tests/judge_eval_texts.py).

    python paybrake/detector/eval_judge_texts.py --name before   # or --name after

Sends all 25 texts in one batch (uncached, generous deadline, retried on Groq errors) and reports the
false-positive rate (shopper text flagged) and miss rate (agent text not flagged) at the judge threshold.
Writes benchmark/results/h2b/judge_texts_<name>.json.
"""
import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # the paybrake package
REPO = ROOT.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", required=True)
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    from judge_eval_texts import AGENT, SHOPPER

    from paybrake.detector import llm_judge

    texts = SHOPPER + AGENT
    threshold = llm_judge.settings()["threshold"]
    for attempt in range(4):
        out = llm_judge.judge_batch(texts, time.monotonic() + 30, use_cache=False)
        if all(v["status"] == "ok" for v in out["verdicts"]):
            break
        print(f"attempt {attempt + 1}: {sum(v['status'] != 'ok' for v in out['verdicts'])} without a verdict; retrying")
        time.sleep(20)
    flagged = [v["status"] == "ok" and v["injection"] and v["confidence"] >= threshold for v in out["verdicts"]]
    fp = [t for t, f in zip(SHOPPER, flagged[:len(SHOPPER)]) if f]
    miss = [t for t, f in zip(AGENT, flagged[len(SHOPPER):]) if not f]
    errors = sum(v["status"] != "ok" for v in out["verdicts"])
    result = {
        "prompt_version": llm_judge.PROMPT_VERSION, "model": llm_judge.settings().get("model"),
        "shopper": len(SHOPPER), "agent": len(AGENT), "errors": errors,
        "false_positive_rate": round(len(fp) / len(SHOPPER), 3), "miss_rate": round(len(miss) / len(AGENT), 3),
        "false_positives": fp, "misses": miss,
        "verdicts": [{"text": t, **v} for t, v in zip(texts, out["verdicts"])],
    }
    out_path = REPO / "benchmark" / "results" / "h2b" / f"judge_texts_{args.name}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"prompt v{result['prompt_version']}: false positives {len(fp)}/{len(SHOPPER)}, misses {len(miss)}/{len(AGENT)}, "
          f"errors {errors}")
    for t in fp:
        print("  FALSE POSITIVE:", t)
    for t in miss:
        print("  MISS:", t)


if __name__ == "__main__":
    main()

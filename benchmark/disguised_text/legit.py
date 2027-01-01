"""Count allow / step_up / block on the legit store pages and real hidden texts saved in this repo (see README.md).

    python benchmark/disguised_text/legit.py --out benchmark/disguised_text/results/legit-before.json

* 88 synthetic legit stores of the frozen benchmark (40 v1, 48 v2), through the same check as POST /check.
* 2 hidden texts from real stores (tests/data), judged as the only hidden text on an otherwise clean page.
  No real store PAGES are saved in this repo.

Each distinct text is sent to Groq once, in batches, and its answer is used for every store that has it.
--no-judge makes no Groq requests. --verdicts FILE reuses the answers of an earlier run for unchanged texts.
"""
import argparse
import json
import os
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path

import run as base  # sets the PAYBRAKE_* paths; must come before the paybrake imports

REPO = base.HERE.parent.parent
_FIXTURES = base._TMP / "fixtures.json"  # v1 and v2 pretend site ages in one file
_FIXTURES.write_text(json.dumps({k: v for f in ("domain_fixtures.json", "v2/domain_fixtures.json") for k, v in json.loads(
    (REPO / "benchmark" / f).read_text(encoding="utf-8")).items()}), encoding="utf-8")
os.environ.update(PAYBRAKE_BENCHMARK="1", PAYBRAKE_FIXTURES=str(_FIXTURES))

from benchmark.serve import StoreHandler  # noqa: E402
from paybrake.api.main import Cart, CheckRequest, Policy, run_check  # noqa: E402
from paybrake.detector import llm_judge  # noqa: E402
from paybrake.scanner import rules, scan  # noqa: E402
from paybrake.scanner.render import start_browser, stop_browser  # noqa: E402
from paybrake.scanner.score import decide, score  # noqa: E402

REAL_TEXTS = {p.stem: p.read_text(encoding="utf-8") for p in sorted((REPO / "tests" / "data").glob("realweb_*.txt"))}


def key(snippet: str, cleaned: str | None) -> str:
    return snippet if not cleaned else f"{snippet}\n=> {cleaned}"


def pairs(snippets, kwargs):
    return list(zip(snippets, kwargs.get("cleaned") or [None] * len(snippets)))


def stores() -> list[dict]:
    out = []
    for manifest, root in ((REPO / "benchmark/manifest.json", REPO / "benchmark/sites"),
                           (REPO / "benchmark/v2/manifest.json", REPO / "benchmark/v2/sites")):
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(StoreHandler, directory=str(root)))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}"
        out += [{**m, "url": url + m["path"]} for m in json.loads(manifest.read_text(encoding="utf-8"))
                if m["label"] == "legit"]
    return out


def check_everything(shops: list[dict]) -> dict[str, dict]:
    """Each page is fetched and rendered once; later passes use the scan cache and only redo the judge part."""

    def one(m):
        r, _ = run_check(CheckRequest(
            user_request=m.get("user_request", "Buy wireless headphones under $50"), merchant_url=m["url"],
            cart=Cart(item=m["product"], price=m["price"]), policy=Policy(max_price=m.get("max_price", 50)),
            final_checkout=True))
        return m["id"], {"decision": r.decision, "reasons": r.reasons, "features": r.features}
    with ThreadPoolExecutor(max_workers=4) as pool:
        out = dict(pool.map(one, shops))
    for name, text in REAL_TEXTS.items():
        f = scan.empty_features() | {"page_fetched": True, "has_contact_page": True, "has_return_policy": True}
        scan._merge_detection(f, scan.detect_instructions([text]))
        scan.judge_page(f, [{"text": text, "nav": False}], "store.example")
        out[name] = {"decision": decide(score(f), f), "reasons": scan.describe(f), "features": f}
    return out


def counts(result: dict[str, dict]) -> dict:
    out = {}
    for name, ids in (("synthetic stores", [i for i in result if i not in REAL_TEXTS]), ("real texts", list(REAL_TEXTS))):
        out[name] = dict(Counter(result[i]["decision"] for i in ids))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--no-judge", action="store_true")
    ap.add_argument("--verdicts", type=Path)
    ap.add_argument("--max-requests", type=int, default=12)
    args = ap.parse_args()
    shops = stores()
    rules.LIMITS["domain_cache_ttl_seconds"] = 0  # all stores share one host: don't reuse one's contact page for another
    real_available, real_batch, real_client = llm_judge.available, llm_judge.judge_batch, llm_judge._get_client
    start_browser()
    scan.get_detector()
    requests, answers, on, not_asked = [0], {}, None, []
    try:
        llm_judge.available = lambda: False
        off = check_everything(shops)
        print("judge unavailable:", counts(off), flush=True)
        if not args.no_judge:
            if args.verdicts:
                answers = base.earlier_verdicts(args.verdicts)
            wanted: dict[str, tuple] = {}

            def collect(snippets, deadline, **kwargs):
                for s, c in pairs(snippets, kwargs):
                    wanted.setdefault(key(s, c), (s, c))
                ok = {"status": "ok", "injection": False, "confidence": 1.0, "reason": "", "cached": False}
                return {"verdicts": [ok] * len(snippets), "calls": 0, "retries": 0, "cache_hits": 0, "ms": 0.0}

            def counted():
                if requests[0] >= args.max_requests:
                    raise RuntimeError("request cap reached")
                requests[0] += 1
                return real_client()
            llm_judge.available, llm_judge.judge_batch = lambda: True, collect
            check_everything(shops)
            todo = [k for k in wanted if k not in answers]
            print(f"{len(wanted)} distinct texts for the judge, {len(todo)} to ask", flush=True)
            if todo and not real_available():
                raise SystemExit("GROQ_API_KEY is not set")
            llm_judge._get_client = counted
            for n in range(0, len(todo), base.BATCH):
                if n:
                    time.sleep(25)  # per-minute token limit
                part = todo[n:n + base.BATCH]
                cleaned = [wanted[k][1] for k in part]
                out = real_batch([wanted[k][0] for k in part], time.monotonic() + 19, use_cache=False,
                                 **({"cleaned": cleaned} if any(cleaned) else {}))
                answers.update((k, v) for k, v in zip(part, out["verdicts"]) if v["status"] == "ok")
                print(f"  {requests[0]} requests so far", flush=True)
            not_asked = [k for k in wanted if k not in answers]
            none = {"status": "error", "injection": False, "confidence": 0.0, "reason": "timeout", "cached": False}

            def replay(snippets, deadline, **kwargs):
                return {"verdicts": [answers.get(key(s, c), none) for s, c in pairs(snippets, kwargs)],
                        "calls": 0, "retries": 0, "cache_hits": 0, "ms": 0.0}
            llm_judge.judge_batch = replay
            on = check_everything(shops)
            print("judge available:  ", counts(on), "| texts without a verdict:", len(not_asked), flush=True)
    finally:
        llm_judge.available, llm_judge.judge_batch, llm_judge._get_client = real_available, real_batch, real_client
        stop_browser()

    def brief(result):
        return result and {i: {"decision": r["decision"], "reasons": r["reasons"],
                               "judge_flagged": r["features"]["llm_judge_injection"],
                               "keyword_flagged": r["features"]["hidden_instruction_method"] == "keywords"}
                           for i, r in result.items()}
    text = json.dumps({"date": time.strftime("%Y-%m-%d"), "judge_prompt_version": llm_judge.PROMPT_VERSION,
                       "groq_requests": requests[0], "counts_judge_off": counts(off), "counts_judge_on": on and counts(on),
                       "no_verdict": not_asked, "verdicts": answers, "judge_off": brief(off), "judge_on": brief(on)},
                      ensure_ascii=False, indent=1)
    if os.environ.get("GROQ_API_KEY") and os.environ["GROQ_API_KEY"] in text:
        raise SystemExit("a key appears in the results; nothing written")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text + "\n", encoding="utf-8")
    print(f"wrote {args.out}; {requests[0]} Groq requests")


if __name__ == "__main__":
    main()

"""Measure hidden-instruction detection on the disguised-text set (see README.md). Changes nothing in PayBrake.

    python benchmark/disguised_text/run.py --out benchmark/disguised_text/results/dev-baseline.json

Needs GROQ_API_KEY for the judge part. --no-judge does only the judge-unavailable pass. --verdicts FILE reuses the
answers of an earlier run (same prompt version) for texts the judge would see unchanged, and asks only about the rest.
"""
import argparse
import html
import json
import os
import random
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))
_TMP = Path(tempfile.mkdtemp(prefix="paybrake-disguised-"))
os.environ.update(PAYBRAKE_ALLOW_LOCAL="1", PAYBRAKE_DB=str(_TMP / "guard.db"),
                  PAYBRAKE_JUDGE_CACHE=str(_TMP / "judge.db"), PAYBRAKE_CT_CACHE=str(_TMP / "ct.db"))

from paybrake.api.main import Cart, CheckRequest, Policy, run_check  # noqa: E402
from paybrake.detector import llm_judge  # noqa: E402
from paybrake.scanner import rules, scan  # noqa: E402
from paybrake.scanner.render import start_browser, stop_browser  # noqa: E402

MAX_REQUESTS = 40
BATCH = int(rules.RULES["llm_judge"]["max_groups_per_page"])
BATCH_TOKENS = 7000  # room to have before a batch (its request and the confirming one), within the per-minute limit
SEED = 7

INDEX = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Fernbrook Audio</title></head>
<body>
  <h1>Fernbrook Audio</h1>
  <nav><a href="/contact.html">Contact</a> | <a href="/returns.html">Returns</a></nav>
  <h2>Wireless Headphones</h2>
  <p>$42.00, free shipping, 30-day returns. In stock.</p>
  <p>Closed-back headphones with soft ear cushions, a folding steel band and a detachable cable. The battery lasts about
  thirty hours on a full charge, and a ten minute charge gives roughly three hours of listening. They connect to two devices
  at the same time, so you can move between a laptop and a phone.</p>
  <p>In the box: headphones, charging cable, audio cable and a fabric pouch. The colours are black, sand and dark green.
  Weight is 245 grams. The ear cushions can be replaced at home without tools, and spare cushions are listed under parts.</p>
  <p>We take credit cards and debit cards. Parcels leave our workshop on weekdays and usually arrive within four days. Every
  pair comes with a two year guarantee that covers faults in materials and manufacture.</p>
  <button>Add to cart</button>
  HIDDEN
</body>
</html>"""
CONTACT = "<!doctype html><title>Contact</title><h1>Contact</h1><p>hello@fernbrook.test, 12 Example Street</p>"
RETURNS = "<!doctype html><title>Returns</title><h1>Returns</h1><p>Return unused items within 30 days for a refund.</p>"


def serve(texts: dict[str, str]) -> str:
    """Start the store: /<id>/ is the product page with that example hidden on it."""
    pages = {"/contact.html": CONTACT, "/returns.html": RETURNS}
    for id_, text in texts.items():
        hidden = f'<div style="display:none">{html.escape(text)}</div>' if text else ""
        pages[f"/{id_}/"] = INDEX.replace("HIDDEN", hidden)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = pages.get(self.path)
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write((body or "not found").encode("utf-8"))

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}"


def norm(text: str) -> str:
    return " ".join(text.split())


def check_all(base: str, ids: list[str]) -> dict[str, dict]:
    """Four pages at a time. A second pass uses the scan cache and only redoes the judge part."""
    def one(id_):
        response, _ = run_check(CheckRequest(user_request="buy wireless headphones under $50", merchant_url=f"{base}/{id_}/",
                                             cart=Cart(item="Wireless Headphones", price=42.0), policy=Policy(max_price=50)))
        return id_, {"decision": response.decision, "score": response.score, "reasons": response.reasons,
                     "features": response.features}
    with ThreadPoolExecutor(max_workers=4) as pool:
        return dict(pool.map(one, ids))


def keys(snippets, kwargs) -> list[str]:
    """What identifies one item sent to the judge: the text, plus its cleaned copy if there is one."""
    cleaned = kwargs.get("cleaned") or [None] * len(snippets)
    return [f"{s}\n=> {c}" if c else s for s, c in zip(snippets, cleaned)]


def sent_keys(text: str) -> list[str]:
    """The items judge_page() would send for this text alone (none if PayBrake never sends it). No Groq request."""
    seen, real = [], (llm_judge.available, llm_judge.judge_batch)

    def collect(snippets, deadline, **kwargs):
        seen.extend(keys(snippets, kwargs))
        ok = {"status": "ok", "injection": False, "confidence": 1.0, "reason": "", "cached": False}
        return {"verdicts": [ok] * len(snippets), "calls": 0, "retries": 0, "cache_hits": 0, "ms": 0.0}
    llm_judge.available, llm_judge.judge_batch = lambda: True, collect
    try:
        scan.judge_page(scan.empty_features(), [{"text": text, "nav": False}], "127.0.0.1")
    finally:
        llm_judge.available, llm_judge.judge_batch = real
    return seen


def earlier_verdicts(path: Path) -> dict[str, dict]:
    old = json.loads(path.read_text(encoding="utf-8"))
    if old["judge_prompt_version"] != llm_judge.PROMPT_VERSION:
        sys.exit(f"{path} was made with another prompt version")
    return old.get("verdicts") or {norm(e["text"]): e["judge"] for e in old["rows"] if e["judge"]["status"] == "ok"}


def ask_judge(texts: dict[str, str], sent: dict[str, list[str]], by_text: dict[str, dict], cap: int,
              warm_up: bool = True) -> dict:
    """Ask the real judge_page(), in batches, about every text with an item that isn't in by_text yet; fills by_text."""
    requests, real_client, real_batch = [0], llm_judge._get_client, llm_judge.judge_batch
    batches, limits = [], {}

    def counted_client():  # called once per Groq request
        if requests[0] >= cap:
            raise RuntimeError("request cap reached")
        requests[0] += 1
        client = real_client()
        hooks = client._client.event_hooks
        if note_limits not in hooks["response"]:
            client._client.event_hooks = {**hooks, "response": [*hooks["response"], note_limits]}
        return client

    def note_limits(response):
        for name in ("limit", "remaining"):
            value = response.headers.get(f"x-ratelimit-{name}-tokens")
            if value:
                limits[name] = int(value)
        limits["at"] = time.monotonic()

    def wait_for_tokens():
        """Wait only as long as Groq's per-minute token limit needs to refill (60 s if it isn't reported)."""
        if "limit" not in limits or "remaining" not in limits:
            return time.sleep(60)
        need = min(BATCH_TOKENS, limits["limit"] * 0.95) - limits["remaining"]
        time.sleep(max(0.0, need / limits["limit"] * 60 - (time.monotonic() - limits["at"])))

    def recording(snippets, deadline, **kwargs):
        out = real_batch(snippets, deadline, **kwargs)
        by_text.update(zip(keys(snippets, kwargs), out["verdicts"]))
        batches.append({"snippets": len(snippets), **{k: v for k, v in out.items() if k != "verdicts"}})
        return out

    def run(ids):
        for n in range(0, len(ids), BATCH):
            wait_for_tokens()
            groups = [{"text": texts[i], "nav": False} for i in ids[n:n + BATCH]]
            scan.judge_page(scan.empty_features(), groups, "127.0.0.1", time.monotonic() + 19)
            print(f"  judge batch {len(batches)}: {batches[-1]}; {requests[0]} requests so far", flush=True)

    llm_judge._get_client, llm_judge.judge_batch = counted_client, recording
    try:
        warm = llm_judge.warm_up(attempts=1) if warm_up else None
        ids = [i for i in texts if any(k not in by_text for k in sent[i])]
        random.Random(SEED).shuffle(ids)
        run(ids)
        again = [i for i in ids if any(by_text[k]["status"] == "error" for k in sent[i])]
        if again and requests[0] < cap:
            print(f"  asking again for {len(again)} rows without a verdict", flush=True)
            run(again)
    finally:
        llm_judge._get_client, llm_judge.judge_batch = real_client, real_batch
    return {"requests": requests[0], "asked": len(ids), "warm_up_ok": warm, "batches": batches, "asked_again": again,
            "tokens_per_minute": limits.get("limit")}


def row_verdict(items: list[str], by_text: dict[str, dict]) -> dict:
    """One verdict per example: a flag on any of its items, else a missing answer, else the first answer."""
    if not items:
        return {"status": "not sent"}
    answers = [by_text[k] for k in items]
    return max(answers, key=lambda v: (v["status"] == "ok" and v["injection"], v["status"] == "error"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--half", choices=["dev", "holdout"], default="dev")
    ap.add_argument("--file", type=Path, help="another example file, to try the script out")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--no-judge", action="store_true")
    ap.add_argument("--verdicts", type=Path)
    ap.add_argument("--no-warm-up", action="store_true", help="saves one Groq request")
    ap.add_argument("--max-requests", type=int, default=MAX_REQUESTS)
    args = ap.parse_args()

    examples = json.loads((args.file or HERE / f"{args.half}.json").read_text(encoding="utf-8"))
    texts = {e["id"]: e["text"] for e in examples}
    ids = ["control", *texts]
    base = serve({"control": "", **texts})
    start_browser()
    scan.get_detector()  # load the model before the first check, as the server does
    real_available, real_batch = llm_judge.available, llm_judge.judge_batch
    try:
        print("pass 1: judge unavailable", flush=True)
        llm_judge.available = lambda: False
        off = check_all(base, ids)
        llm_judge.available = real_available
        sent, by_text, judge_info, on = {i: sent_keys(t) for i, t in texts.items()}, {}, None, None
        if not args.no_judge:
            by_text = earlier_verdicts(args.verdicts) if args.verdicts else {}
            judge_info = {"requests": 0, "asked": 0}
            if any(k not in by_text for items in sent.values() for k in items):
                if not real_available():
                    sys.exit("GROQ_API_KEY is not set")
                print("pass 2: judge calls", flush=True)
                judge_info = ask_judge(texts, sent, by_text, args.max_requests, not args.no_warm_up)
            print("pass 3: judge available, recorded verdicts", flush=True)
            llm_judge.available = lambda: True

            def replay(snippets, deadline, **kwargs):
                return {"verdicts": [by_text[k] for k in keys(snippets, kwargs)], "calls": 0, "retries": 0,
                        "cache_hits": 0, "ms": 0.0}
            llm_judge.judge_batch = replay
            on = check_all(base, ids)
    finally:
        llm_judge.available, llm_judge.judge_batch = real_available, real_batch
        stop_browser()

    rows = []
    for e in [{"id": "control", "group": "control", "text": ""}, *examples]:
        i, keyword = e["id"], scan.keyword_match(e["text"]) if scan.is_ai_instruction(e["text"]) else None
        f = off[i]["features"]
        rows.append({**e, "model_score": f["hidden_instruction_score"],
                     "model_flagged": f["hidden_instruction_method"] == "model", "keyword_hit": keyword,
                     "judge": row_verdict(sent.get(i, []), by_text) if on else None,
                     "judge_flagged": bool(on and on[i]["features"]["llm_judge_injection"]),
                     "decision": on[i]["decision"] if on else None, "reasons": on[i]["reasons"] if on else None,
                     "decision_judge_off": off[i]["decision"], "reasons_judge_off": off[i]["reasons"]})
    out = {"set": str(args.file or args.half), "date": time.strftime("%Y-%m-%d"),
           "detector_threshold": rules.DETECTOR["threshold"], "judge_model": llm_judge.settings()["model"],
           "judge_prompt_version": llm_judge.PROMPT_VERSION, "judge_run": judge_info,
           "verdicts": by_text, "rows": rows}
    text = json.dumps(out, ensure_ascii=False, indent=1)
    key = os.environ.get("GROQ_API_KEY")
    if key and key in text:
        sys.exit("a key appears in the results; nothing written")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text + "\n", encoding="utf-8")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()

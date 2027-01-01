"""Check the hidden texts of real legit stores (saved in git-ignored tasks/realweb_hidden) with the judge on.

    python benchmark/disguised_text/real_stores.py --pick            # write the seeded list, before any Groq request
    python benchmark/disguised_text/real_stores.py --judge-off       # all usable stores, no Groq requests
    python benchmark/disguised_text/real_stores.py --plan            # what would be sent, no Groq requests
    python benchmark/disguised_text/real_stores.py --run             # the picked stores, judge on, fresh cache

Only the hidden text is checked: the page counts as fetched, with contact and returns pages, and no other signal.
Store text is written only to tasks/; the committed list has addresses and nothing else.

Each store gets one result: block, step_up or allow, or "no verdict" when the judge left any text that was sent to it
without an answer and nothing it did answer was flagged. Stores without a verdict are asked once more, after all
others, if the request cap allows it. Both the first and the final result are saved.
"""
import argparse
import json
import random
import time
from urllib.parse import urlparse

import run as base  # sets the PAYBRAKE_* paths (a fresh, temporary judge cache); before the paybrake imports

from paybrake.detector import llm_judge
from paybrake.scanner import scan
from paybrake.scanner.score import decide, score

REPO = base.HERE.parent.parent
TEXTS = REPO / "tasks" / "realweb_hidden"
LIST = base.HERE / "results" / "real-stores-list.json"
OUT = REPO / "tasks" / "real-stores-judge-on.json"
SEED, SAMPLE, MAX_REQUESTS = 7, 25, 45


def usable() -> dict[str, dict]:
    """The saved pages that are really the store: loaded, not a bot wall, not an error page, not nearly empty."""
    pages = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(TEXTS.glob("*.json"))}
    return {k: d for k, d in pages.items()
            if d.get("status") == 200 and not d["challenge"] and not d["thin"] and d.get("groups")}


def check(page: dict) -> dict:
    n = page["n_static"]
    groups = [{**g, "stage": 1 if i < n else 2} for i, g in enumerate(page["groups"])]
    f = scan.empty_features() | {"page_fetched": True, "has_contact_page": True, "has_return_policy": True}
    for part in (groups[:n], groups[n:]):
        scan._merge_detection(f, scan.detect_instructions([g["text"] for g in part]))
    scan.judge_page(f, groups, urlparse(page["final_url"]).hostname, time.monotonic() + 19)
    return {"decision": decide(score(f), f), "reasons": scan.describe(f),
            "features": {k: v for k, v in f.items() if k.startswith(("llm_judge", "hidden_"))}}


def result(r: dict) -> str:
    f = r["features"]
    if r["decision"] != "block" and f["llm_judge_errors"] and not f["llm_judge_injection"]:
        return "no verdict"
    return r["decision"]


def count(rows) -> dict:
    out = {"allow": 0, "step_up": 0, "block": 0, "no verdict": 0}
    for r in rows:
        out[result(r)] += 1
    return out


def without_groq(pages: dict[str, dict], judge_on: bool) -> tuple[dict, dict]:
    """Judge unavailable, or (judge_on) a stand-in that answers "harmless" and records what it was sent."""
    sent, real = {}, (llm_judge.available, llm_judge.judge_batch)

    def collect(snippets, deadline, **kwargs):
        sent[current] = base.keys(snippets, kwargs)
        ok = {"status": "ok", "injection": False, "confidence": 1.0, "reason": "", "cached": False}
        return {"verdicts": [ok] * len(snippets), "calls": 0, "retries": 0, "cache_hits": 0, "ms": 0.0}
    llm_judge.available, llm_judge.judge_batch = lambda: judge_on, collect
    try:
        rows = {}
        for current, page in pages.items():
            rows[current] = check(page)
        return rows, sent
    finally:
        llm_judge.available, llm_judge.judge_batch = real


def run(pages: dict[str, dict], cap: int) -> None:
    if not llm_judge.available():
        raise SystemExit("GROQ_API_KEY is not set")
    if OUT.exists():
        raise SystemExit(f"{OUT} exists: this was already run")
    requests, limits, batches = [0], {}, {}
    current = "warm-up"
    real_client, real_batch = llm_judge._get_client, llm_judge.judge_batch

    def note(response):
        for name in ("limit", "remaining"):
            if value := response.headers.get(f"x-ratelimit-{name}-tokens"):
                limits[name] = int(value)
        limits["at"] = time.monotonic()
        if response.status_code == 429:
            limits["429"] = limits.get("429", 0) + 1

    def counted():
        if requests[0] >= cap:
            raise RuntimeError("request cap reached")
        requests[0] += 1
        client = real_client()
        hooks = client._client.event_hooks
        if note not in hooks["response"]:
            client._client.event_hooks = {**hooks, "response": [*hooks["response"], note]}
        return client

    def recording(snippets, deadline, **kwargs):
        out = real_batch(snippets, deadline, **kwargs)
        batches.setdefault(current, []).append(
            {**{k: v for k, v in out.items() if k != "verdicts"},
             "items": [{"sent": k, **v} for k, v in zip(base.keys(snippets, kwargs), out["verdicts"])]})
        return out

    def pace():
        if "remaining" not in limits:
            return time.sleep(60 if requests[0] else 0)
        need = min(base.BATCH_TOKENS, limits["limit"] * 0.95) - limits["remaining"]
        time.sleep(max(2.0, need / limits["limit"] * 60 - (time.monotonic() - limits["at"])))

    first, final = {}, {}

    def save():
        text = json.dumps({"date": time.strftime("%Y-%m-%d"), "seed": SEED, "groq_requests": requests[0],
                           "rate_limited_replies": limits.get("429", 0), "prompt_version": llm_judge.PROMPT_VERSION,
                           "first_counts": count(first.values()), "counts": count(final.values()),
                           "urls": {k: pages[k]["url"] for k in final}, "first": first, "final": final,
                           "batches": batches}, ensure_ascii=False, indent=1)
        key = base.os.environ["GROQ_API_KEY"]
        if key in text:
            raise SystemExit("a key appears in the results; nothing written")
        OUT.write_text(text + "\n", encoding="utf-8")

    llm_judge._get_client, llm_judge.judge_batch = counted, recording
    try:
        print("warm-up ok:", llm_judge.warm_up(attempts=1), flush=True)
        for current, page in pages.items():
            pace()
            first[current] = final[current] = check(page)
            save()
            print(f"{len(final):2} {urlparse(page['url']).hostname}: {result(final[current])}; {requests[0]} requests", flush=True)
        for current in [k for k, r in first.items() if result(r) == "no verdict"]:
            if requests[0] >= cap:
                break
            pace()
            final[current] = check(pages[current])
            save()
            print(f"again {urlparse(pages[current]['url']).hostname}: {result(final[current])}; {requests[0]} requests",
                  flush=True)
    finally:
        llm_judge._get_client, llm_judge.judge_batch = real_client, real_batch
    print("first:", count(first.values()), "\nfinal:", count(final.values()), f"\n{requests[0]} Groq requests, "
          f"{limits.get('429', 0)} rate-limited replies")


def main() -> None:
    ap = argparse.ArgumentParser()
    mode = ap.add_mutually_exclusive_group(required=True)
    for name in ("--pick", "--judge-off", "--plan", "--run"):
        mode.add_argument(name, action="store_true")
    ap.add_argument("--max-requests", type=int, default=MAX_REQUESTS)
    args = ap.parse_args()
    pages = usable()
    if args.pick:
        if LIST.exists():
            raise SystemExit(f"{LIST} exists: the list is fixed")
        picked = random.Random(SEED).sample(sorted(pages), SAMPLE)
        LIST.write_text(json.dumps({"seed": SEED, "from": len(pages), "method": "random.Random(seed).sample(sorted ids, 25)",
                                    "stores": [{"id": k, "url": pages[k]["url"]} for k in picked]}, indent=1) + "\n",
                        encoding="utf-8")
        print(LIST.read_text(encoding="utf-8"))
        return
    if args.judge_off:
        print(len(pages), "stores, judge off:", count(without_groq(pages, False)[0].values()))
        return
    picked = {s["id"]: pages[s["id"]] for s in json.loads(LIST.read_text(encoding="utf-8"))["stores"]}
    if args.plan:
        rows, sent = without_groq(picked, True)
        print(count(rows.values()), "| stores that send text:", len(sent), "| windows:", sum(map(len, sent.values())))
        return
    run(picked, args.max_requests)


if __name__ == "__main__":
    main()

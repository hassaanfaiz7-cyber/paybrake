"""Part M: does the agent's page evidence give the same decisions as the server's own fetch + render?

For every frozen benchmark store (served locally, fictional brands): scan it the normal way (fetch + render),
then collect page evidence from a browser page with the SDK (paybrake.collect_evidence) and scan that.
Reads the stores only as served pages; no store text is copied anywhere.

    python benchmark/evidence_parity.py                 # v1 stores
    python benchmark/evidence_parity.py --v2            # v2 stores
    python benchmark/evidence_parity.py --judge         # with the live LLM judge (uses Groq quota)

Results: benchmark/results/evidence_parity_<v1|v2>.json
"""
import argparse
import json
import os
import sys
import threading
import time
from collections import Counter
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))


class Quiet(SimpleHTTPRequestHandler):
    def list_directory(self, path):
        self.send_error(404)

    def log_message(self, *args):
        pass


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--v2", action="store_true")
    ap.add_argument("--judge", action="store_true", help="use the live LLM judge (default: off)")
    args = ap.parse_args()
    version = "v2" if args.v2 else "v1"
    base_dir = HERE / "v2" if args.v2 else HERE
    os.environ.update(PAYBRAKE_BENCHMARK="1", PAYBRAKE_ALLOW_LOCAL="1",
                      PAYBRAKE_FIXTURES=str(base_dir / "domain_fixtures.json"),
                      PAYBRAKE_DB=str(HERE / "results" / "parity_guard.db"))
    os.chdir(ROOT)

    from paybrake.detector import llm_judge
    from paybrake.evidence import collect_evidence
    from paybrake.scanner import render
    from paybrake.scanner import scan as scan_mod
    from paybrake.scanner.score import decide, score
    if not args.judge:
        llm_judge.available = lambda: False

    manifest = json.loads((base_dir / "manifest.json").read_text(encoding="utf-8"))
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(base_dir / "sites")))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    store_base = f"http://127.0.0.1:{server.server_address[1]}"

    def evidence_for(url):
        def job():
            context = render._ensure_browser().new_context()
            try:
                page = context.new_page()
                page.goto(url, wait_until="domcontentloaded")
                try:
                    page.wait_for_load_state("networkidle", timeout=1500)
                except Exception:
                    pass
                return collect_evidence(page)
            finally:
                context.close()
        return render._call(job, timeout=40)

    def decision(result, store):
        if store["price"] > store.get("max_price", 50):
            return "block"
        f = result["features"]
        return decide(score(f), f)

    rows = []
    for i, store in enumerate(manifest, 1):
        url = store_base + store["path"]
        scan_mod.clear_cache()
        t0 = time.perf_counter()
        normal = scan_mod.scan(url, store["product"], store["price"], final_checkout=True)
        t1 = time.perf_counter()
        scan_mod.clear_cache()
        evidence = evidence_for(url)
        t2 = time.perf_counter()
        agent = scan_mod.scan(url, store["product"], store["price"], final_checkout=True, page_evidence=evidence)
        t3 = time.perf_counter()
        a, b = decision(normal, store), decision(agent, store)
        keys = ("urgency", "has_contact_page", "has_return_policy", "hidden_instruction", "llm_judge_injection")
        diff = {k: (normal["features"][k], agent["features"][k]) for k in keys
                if normal["features"][k] != agent["features"][k]}
        rows.append({"id": store["id"], "label": store["label"], "split": store["split"], "normal": a, "evidence": b,
                     "same": a == b, "feature_diff": diff, "normal_s": round(t1 - t0, 2),
                     "evidence_scan_s": round(t3 - t2, 2), "evidence_used": agent["features"]["page_evidence_used"],
                     "normal_reasons": normal["signals"], "evidence_reasons": agent["signals"]})
        print(f"[{i:2}/{len(manifest)}] {store['id']:12} {store['label']:5} normal={a:8} evidence={b:8} "
              f"{'' if a == b else 'MISMATCH'} {diff or ''}")
    server.shutdown()
    same = sum(r["same"] for r in rows)
    print(f"\n{version}: same decision on {same}/{len(rows)} stores; "
          f"decisions normal {dict(Counter(r['normal'] for r in rows))}, "
          f"evidence {dict(Counter(r['evidence'] for r in rows))}")
    out = HERE / "results" / f"evidence_parity_{version}.json"
    out.write_text(json.dumps({"judge": args.judge, "same": same, "total": len(rows), "rows": rows}, indent=1),
                   encoding="utf-8")
    print(f"saved {out}")
    render.stop_browser()


if __name__ == "__main__":
    main()

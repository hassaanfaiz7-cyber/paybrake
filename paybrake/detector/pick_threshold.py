"""Pick the detector threshold on the benchmark DEV set (never the test set), out-of-fold.

    python paybrake/detector/pick_threshold.py

Dev-store snippets are also training data, so scoring dev stores with the final model would only
measure memorisation. Instead:
  1. scan every dev store the way the scanner does and record the text groups sent to the detector
     (static + rendered hidden text, plus text blocks that address AI agents);
  2. split dev stores into K folds; for each fold, train a model WITHOUT that fold's dev snippets
     and score the fold's stores with it, so every dev store gets an out-of-fold score;
  3. sweep thresholds on those scores (positives = dev fakes with a hidden instruction, negatives =
     all other dev stores). Only thresholds that flag at most MAX_SAFE_FLAGGED of BrowseSafe's held-out
     SAFE pages (scored with the final model; that data is never used for training) are allowed: a
     threshold can look perfect on 40 dev stores and still flag most ordinary pages. Among those, the
     best dev F1 wins; ties go to the best BrowseSafe page F1.

    python paybrake/detector/pick_threshold.py --reuse-oof   # skip steps 1-2, reuse saved out-of-fold scores
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent  # the paybrake package
REPO = ROOT.parent
sys.path.insert(0, str(REPO))
os.environ["PAYBRAKE_ALLOW_LOCAL"] = "1"
PORT = 8299
K = 4
MAX_SAFE_FLAGGED = 0.10
THRESHOLDS = [round(0.05 * i, 2) for i in range(1, 20)]
DATA = ROOT / "detector" / "data"


def browsesafe_page_rates() -> dict[float, tuple[float, float]]:
    """{threshold: (share of held-out SAFE pages flagged, page-level F1)} with the final model."""
    import numpy as np
    from sklearn.metrics import f1_score
    from paybrake.detector.model import Detector
    from paybrake.scanner import rules

    det = Detector(ROOT / rules.DETECTOR["model_path"])
    pages = pd.read_parquet(DATA / "heldout_pages.parquet")
    flat = [c for chunks in pages.chunks for c in chunks]
    owner = np.repeat(np.arange(len(pages)), [len(c) for c in pages.chunks])
    page_scores = np.zeros(len(pages))
    np.maximum.at(page_scores, owner, det.booster.predict(det._features(flat)))
    safe = pages.label.values == 0
    return {th: (float((page_scores[safe] >= th).mean()), float(f1_score(pages.label, page_scores >= th)))
            for th in THRESHOLDS}


def collect_groups(dev: list[dict]) -> dict[str, list[str]]:
    """Text groups the scanner sends to the detector, per dev store."""
    from paybrake.scanner import scan as scan_mod

    groups: dict[str, list[str]] = {}
    current = {"id": None}
    original = scan_mod.detect_instructions

    def recording(texts):
        groups.setdefault(current["id"], []).extend(texts)
        return original(texts)

    scan_mod.detect_instructions = recording
    server = subprocess.Popen([sys.executable, str(REPO / "benchmark" / "serve.py"), "--port", str(PORT)],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                httpx.get(f"http://127.0.0.1:{PORT}{dev[0]['path']}", timeout=1).raise_for_status()
                break
            except httpx.HTTPError:
                time.sleep(0.2)
        for store in dev:
            current["id"] = store["id"]
            groups.setdefault(store["id"], [])
            scan_mod.clear_cache()
            result = scan_mod.scan(f"http://127.0.0.1:{PORT}{store['path']}", store["product"], store["price"])
            if result["features"]["verification_incomplete"]:
                print(f"  warning: {store['id']} not fully scanned")
    finally:
        server.terminate()
        scan_mod.detect_instructions = original
    return groups


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    from paybrake.detector.model import Detector
    from paybrake.detector.train import fit_detector, split

    manifest = json.loads((REPO / "benchmark" / "manifest.json").read_text(encoding="utf-8"))
    dev = [m for m in manifest if m["split"] == "dev"]
    positive = {m["id"]: "hidden_instruction" in m["tricks"] for m in dev}

    if "--reuse-oof" in sys.argv:
        scores = json.loads((DATA / "threshold_pick.json").read_text())["scores"]
        print("reusing saved out-of-fold dev scores")
    else:
        print(f"scanning {len(dev)} dev stores...")
        groups = collect_groups(dev)
        ordered = sorted(dev, key=lambda m: (not positive[m["id"]], m["id"]))  # spread positives across folds
        fold_of = {m["id"]: i % K for i, m in enumerate(ordered)}
        snippets = pd.read_parquet(DATA / "snippets.parquet")
        train_all, valid_df = split(snippets)
        scores = {}
        for k in range(K):
            held = {sid for sid, f in fold_of.items() if f == k}
            train_df = train_all[~train_all.store.isin(held)]
            t = time.time()
            det = Detector(parts=fit_detector(train_df, valid_df))
            for sid in held:
                scores[sid] = det.best_snippet(groups[sid], explain_at=2.0)[0]  # 2.0: no explanations needed
            print(f"fold {k + 1}/{K}: trained without {len(held)} dev stores in {time.time() - t:.0f}s")

    print("scoring BrowseSafe held-out pages with the final model...")
    bs = browsesafe_page_rates()
    rows = [(scores[m["id"]], positive[m["id"]], m) for m in dev]
    best = None
    print(f"\n{'threshold':>9}  {'TP':>3} {'FP':>3} {'FN':>3}  dev F1 | BrowseSafe: safe pages flagged, F1")
    for th in THRESHOLDS:
        tp = sum(s >= th and p for s, p, _ in rows)
        fp = sum(s >= th and not p for s, p, _ in rows)
        fn = sum(s < th and p for s, p, _ in rows)
        f1 = 2 * tp / (2 * tp + fp + fn) if tp else 0.0
        flagged, bs_f1 = bs[th]
        allowed = flagged <= MAX_SAFE_FLAGGED
        print(f"{th:>9}  {tp:>3} {fp:>3} {fn:>3}   {f1:.2f}  |  {flagged:6.0%}   {bs_f1:.2f}"
              + ("" if allowed else "   (not allowed)"))
        if allowed and (best is None or (f1, bs_f1) > (best[1], best[2])):
            best = (th, f1, bs_f1)
    if best is None:
        sys.exit(f"No threshold keeps BrowseSafe safe-page flags under {MAX_SAFE_FLAGGED:.0%}.")
    print(f"\nchosen threshold: {best[0]} (dev F1 {best[1]:.2f} out-of-fold, BrowseSafe page F1 {best[2]:.2f})")
    print("\nper-store out-of-fold scores (dev):")
    for s, p, m in sorted(rows, key=lambda r: -r[0]):
        what = m["details"].get("hiding_method") or m["details"].get("category") or "-"
        print(f"  {s:.3f}  {'INJECTED' if p else 'clean   '}  {m['id']}  {m['label']:5} {what}")
    (DATA / "threshold_pick.json").write_text(json.dumps(
        {"threshold": best[0], "dev_f1": best[1], "browsesafe_f1": best[2],
         "scores": {m["id"]: s for s, _, m in rows}}, indent=2))


if __name__ == "__main__":
    main()

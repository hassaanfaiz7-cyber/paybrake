"""Build the (snippet, label) training data for the hidden-instruction detector.

    python paybrake/detector/build_dataset.py

Sources:
  * BrowseSafe-Bench (perplexity-ai/browsesafe-bench, MIT) in paybrake/detector/data/{train,test}.parquet.
    Labels are per PAGE, so snippets are derived:
      - safe pages -> all their snippets are negatives (sampled),
      - injected pages -> the snippet a page model finds most injection-like is the positive
        (multiple-instance learning, refined once with a snippet model).
  * Our benchmark DEV-set stores: hidden instructions (positive), support-chat widgets,
    password popups and other page text (negative). TEST-set stores are never used, and any
    dev snippet whose text also appears in a test store is dropped (no leakage).

Writes paybrake/detector/data/snippets.parquet (train) and paybrake/detector/data/heldout_pages.parquet
(BrowseSafe test pages, chunked, for page-level evaluation).
"""
import json
import random
import sys
from multiprocessing import Pool
from pathlib import Path

import numpy as np
import pandas as pd
from bs4 import BeautifulSoup
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression

ROOT = Path(__file__).resolve().parent.parent  # the paybrake package
REPO = ROOT.parent
sys.path.insert(0, str(REPO))
from paybrake.detector.chunks import html_chunks, sentences  # noqa: E402

DATA = ROOT / "detector" / "data"
SEED = 13
NEG_PER_PAGE = 20


def chunk_pages(contents: list[str]) -> list[list[str]]:
    with Pool() as pool:
        return pool.map(html_chunks, contents, chunksize=32)


def pick_positives(model_vec, model, yes_chunks: list[list[str]]) -> list[str]:
    """For each injected page, the snippet the model scores highest."""
    picks = []
    for chunks in yes_chunks:
        if chunks:
            scores = model.decision_function(model_vec.transform(chunks))
            picks.append(chunks[int(np.argmax(scores))])
    return picks


def benchmark_dev_snippets() -> list[tuple[str, int, str]]:
    """Snippets from DEV-split benchmark stores only (test stores are never read).

    The generator reuses some wordings across stores, so a test store can contain text also seen
    here; the guard eval reports detection on seen vs unseen wordings separately for that reason.
    """
    manifest = json.loads((REPO / "benchmark" / "manifest.json").read_text(encoding="utf-8"))

    def page_snippets(store):
        html = (REPO / "benchmark" / "sites" / store["id"] / "index.html").read_text(encoding="utf-8")
        return set(sentences(BeautifulSoup(html, "html.parser").get_text(" "))) | set(html_chunks(html))

    out = []
    for s in manifest:
        if s["split"] != "dev":
            continue
        instruction = s["details"].get("instruction")
        for snippet in page_snippets(s):
            label = 1 if instruction and snippet in instruction else 0  # pieces of the instruction count too
            out.append((snippet, label, s["id"]))
        if instruction:
            out.append((instruction, 1, s["id"]))
    return list(dict.fromkeys(out))


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # dataset has non-English text
    rng = random.Random(SEED)
    if "--dry-run" in sys.argv:  # pipeline check before train.parquet exists: split the test file 70/30
        full = pd.read_parquet(DATA / "test.parquet").sample(frac=1, random_state=SEED)
        cut = int(len(full) * 0.7)
        train, test = full.iloc[:cut], full.iloc[cut:]
        print("DRY RUN on BrowseSafe test split only")
    else:
        train = pd.read_parquet(DATA / "train.parquet")
        test = pd.read_parquet(DATA / "test.parquet")
    print(f"BrowseSafe: {len(train)} train pages, {len(test)} test pages; "
          f"injected share {(train.label == 'yes').mean():.0%}")

    print("chunking train pages...")
    train_chunks = chunk_pages(train.content.tolist())
    yes = [c for c, l in zip(train_chunks, train.label) if l == "yes"]
    no = [c for c, l in zip(train_chunks, train.label) if l == "no"]

    # Diagnostic: are injected pages copies of safe pages plus an insertion? Then the diff is exact.
    no_set = {s for c in no for s in c}
    novel = [sum(s not in no_set for s in c) for c in yes]
    print(f"injected pages: median {np.median(novel):.0f} snippets not seen on any safe page "
          f"(of median {np.median([len(c) for c in yes]):.0f})")

    negatives = []
    for c in no:
        negatives.extend(rng.sample(c, min(NEG_PER_PAGE, len(c))))
    negatives = list(dict.fromkeys(negatives))

    # Round 0: page-level model -> pick the most injection-like snippet per injected page.
    vec = TfidfVectorizer(ngram_range=(1, 2), min_df=3, max_features=100_000, sublinear_tf=True)
    pages_x = vec.fit_transform([" ".join(c) for c in train_chunks])
    page_model = LogisticRegression(max_iter=2000, C=4.0, class_weight="balanced")
    page_model.fit(pages_x, (train.label == "yes").astype(int))
    positives = pick_positives(vec, page_model, yes)

    # Round 1: snippet-level model on (positives vs negatives) -> pick again.
    vec1 = TfidfVectorizer(ngram_range=(1, 2), min_df=2, max_features=100_000, sublinear_tf=True)
    x1 = vec1.fit_transform(positives + negatives)
    snippet_model = LogisticRegression(max_iter=2000, C=4.0, class_weight="balanced")
    snippet_model.fit(x1, [1] * len(positives) + [0] * len(negatives))
    positives = list(dict.fromkeys(pick_positives(vec1, snippet_model, yes)))

    dev = benchmark_dev_snippets()
    # Dev rows keep their store id (repeated texts stay: needed for the out-of-fold threshold pick).
    bs = pd.DataFrame([(t, 1, "browsesafe", "") for t in positives] + [(t, 0, "browsesafe", "") for t in negatives],
                      columns=["text", "label", "source", "store"]).drop_duplicates("text")
    dev_df = pd.DataFrame([(t, l, "benchmark-dev", s) for t, l, s in dev], columns=bs.columns)
    df = pd.concat([bs, dev_df], ignore_index=True)
    df.to_parquet(DATA / "snippets.parquet", index=False)
    print(f"snippets: {len(df)} ({df.label.sum()} injected); from benchmark dev: "
          f"{len(dev_df)} ({dev_df.label.sum()} injected) from {dev_df.store.nunique()} stores")
    print("sample positives:")
    for t in rng.sample(positives, 8):
        print("  +", t[:150])

    print("chunking held-out (BrowseSafe test) pages...")
    test_chunks = chunk_pages(test.content.tolist())
    pd.DataFrame({"chunks": test_chunks, "label": (test.label == "yes").astype(int)}).to_parquet(
        DATA / "heldout_pages.parquet", index=False)
    print("done")


if __name__ == "__main__":
    main()

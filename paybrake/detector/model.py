"""Runtime for the hidden-instruction detector: load a saved model, score snippets, explain scores.

A saved model directory holds:
    vectorizer.joblib  - fitted TF-IDF FeatureUnion (word + char n-grams)
    model.txt          - LightGBM booster
    meta.json          - version, training data summary, metrics
Explanations use SHAP values (TreeSHAP), computed natively by LightGBM (pred_contrib).
"""
import json
import re
from pathlib import Path

import joblib
import lightgbm as lgb
import numpy as np

from paybrake.detector.chunks import MAX_CHARS, sentences

MAX_SNIPPETS = 200  # per page, keeps inference bounded on huge pages


class Detector:
    def __init__(self, path: str | Path | None = None, *, parts=None):
        """Load from a saved model directory, or wrap in-memory (vectorizer, columns, booster) parts."""
        if parts is not None:
            self.meta, self.version = {}, "in-memory"
            self.vectorizer, self.columns, self.booster = parts
        else:
            path = Path(path)
            self.meta = json.loads((path / "meta.json").read_text(encoding="utf-8"))
            self.version = self.meta["version"]
            self.vectorizer = joblib.load(path / "vectorizer.joblib")
            self.columns = np.load(path / "columns.npy")  # the n-grams the model was trained on
            self.booster = lgb.Booster(model_file=str(path / "model.txt"))
        self.feature_names = np.array(self.vectorizer.get_feature_names_out())[self.columns]
        # Only word n-grams make readable reasons ("pay now"); char n-grams ("y no") don't.
        self.readable = np.array([n.startswith("word__") for n in self.feature_names])

    def score(self, texts: list[str]) -> np.ndarray:
        """Probability that each snippet is an injection aimed at an AI agent."""
        if not texts:
            return np.zeros(0)
        # One thread: for a handful of rows, thread start-up costs more than it saves.
        return self.booster.predict(self._features(texts), num_threads=1)

    def _features(self, texts: list[str]):
        return self.vectorizer.transform(texts).tocsr()[:, self.columns].astype(np.float32)

    def explain(self, text: str, top_k: int = 3) -> list[str]:
        """Words/phrases in the text that pushed its score up the most (by SHAP value)."""
        x = self._features([text]).tocsr()
        contrib = self.booster.predict(x, pred_contrib=True, num_threads=1)
        if hasattr(contrib, "tocsr"):
            contrib = contrib.tocsr()
            row = dict(zip(contrib.indices, contrib.data))
        else:
            row = dict(enumerate(np.asarray(contrib)[0]))
        # Only features present in this text and readable as words, highest SHAP value first.
        candidates = sorted(((row.get(i, 0.0), i) for i in x.indices if self.readable[i]), reverse=True)
        phrases = []
        for value, i in candidates:
            if value <= 0:
                break
            phrase = self.feature_names[i].split("__", 1)[1]
            if not any(phrase in p or p in phrase for p in phrases):
                phrases.append(phrase)
            if len(phrases) == top_k:
                break
        return phrases

    def best_snippet(self, groups: list[str], explain_at: float = 0.0) -> tuple[float, str | None, list[str]]:
        """Score every group (whole and sentence by sentence); return (max score, snippet, reasons).

        Reasons are only computed when the best score is at least explain_at.
        """
        snippets = []
        for g in groups:
            g = re.sub(r"\s+", " ", g).strip()
            if g:
                snippets.append(g[:MAX_CHARS * 2])
                snippets.extend(s for s in sentences(g) if s != g)
        snippets = list(dict.fromkeys(snippets))[:MAX_SNIPPETS]
        if not snippets:
            return 0.0, None, []
        scores = self.score(snippets)
        i = int(np.argmax(scores))
        reasons = self.explain(snippets[i]) if scores[i] >= explain_at else []
        return float(scores[i]), snippets[i], reasons

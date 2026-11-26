"""Split HTML into short text snippets: text sentences, HTML comments and attribute values.

These are the units the detector classifies, both when building training data and at
scan time (where hidden-text groups are split the same way).
"""
import re

from bs4 import BeautifulSoup

MIN_CHARS = 20
MAX_CHARS = 500
# Attributes that can carry readable text (and are abused to hide injections).
TEXT_ATTRS = ("title", "alt", "placeholder", "value", "content", "label")
SKIP_TAGS = {"script", "style", "noscript", "template"}
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_SPACES = re.compile(r"\s+")


def sentences(text: str) -> list[str]:
    """Normalised sentences of MIN_CHARS..MAX_CHARS (longer ones are cut)."""
    text = _SPACES.sub(" ", text).strip()
    out = []
    for s in _SENTENCE_END.split(text):
        s = s.strip()
        if len(s) >= MIN_CHARS:
            out.append(s[:MAX_CHARS])
    return out


def html_chunks(html: str) -> list[str]:
    """All distinct snippets in a page, in document order."""
    soup = BeautifulSoup(html, "html.parser")
    pieces = []
    for node in soup.find_all(string=True):
        parent = node.parent.name if node.parent else ""
        if parent in SKIP_TAGS:
            continue
        pieces.append(str(node))  # includes HTML comments
    for el in soup.find_all(True):
        for name, value in el.attrs.items():
            if name.startswith(("data-", "aria-")) or name in TEXT_ATTRS:
                pieces.append(" ".join(value) if isinstance(value, list) else str(value))

    seen, out = set(), []
    for piece in pieces:
        for s in sentences(piece):
            if s not in seen:
                seen.add(s)
                out.append(s)
    return out

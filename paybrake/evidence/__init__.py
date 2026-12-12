"""Page evidence from the agent's own browser (Part M).

The agent is usually already on the store page, past any bot wall. collect_evidence(page) reads what that
page shows (visible text, hidden snippets and how they're hidden, links) so PayBrake can check it without
fetching the page itself. Works with any Playwright page, sync or async (Browser Use exposes one too).

The JavaScript lives in collect.js, the SAME file the server's Chromium render runs, so the hidden-text rules
of both paths are one piece of code. Standard library only: part of the lightweight client install.
"""
import inspect
import json
from datetime import datetime, timezone
from pathlib import Path

COLLECTOR_VERSION = "1"
JS_PATH = Path(__file__).with_name("collect.js")
# Caps applied in the page, so the evidence stays well under the server's size limit (MAX_EVIDENCE_BYTES).
COLLECT_OPTIONS = {
    "maxSnippetChars": 4000,
    "maxHiddenChars": 60_000,
    "maxSnippets": 150,
    "maxVisibleChars": 60_000,
    "maxLinks": 400,
    "maxLabels": 300,
}
MAX_EVIDENCE_BYTES = 200_000  # the server ignores anything bigger (UTF-8 JSON)
HIDING_METHODS = ("display_none", "aria_hidden", "offscreen", "tiny_font", "low_contrast", "clipped", "opacity")


def collector_js() -> str:
    """The collector function's source: `(opts) => evidence`."""
    return JS_PATH.read_text(encoding="utf-8")


def evidence_size(evidence: dict) -> int:
    """Size the server measures: UTF-8 bytes of the compact JSON."""
    return len(json.dumps(evidence, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _finish(raw: dict) -> dict:
    evidence = dict(raw)
    evidence["collector_version"] = COLLECTOR_VERSION
    evidence["captured_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    # Non-ASCII text can be bigger in bytes than in characters: trim until it fits.
    while evidence_size(evidence) > MAX_EVIDENCE_BYTES:
        if evidence["hidden_snippets"] and len(evidence["hidden_snippets"]) > 20:
            evidence["hidden_snippets"] = evidence["hidden_snippets"][: len(evidence["hidden_snippets"]) // 2]
        elif len(evidence["visible_text"]) > 5000:
            evidence["visible_text"] = evidence["visible_text"][: len(evidence["visible_text"]) // 2]
        elif len(evidence["links"]) > 50:
            evidence["links"] = evidence["links"][: len(evidence["links"]) // 2]
        else:
            evidence["hidden_snippets"] = [{**s, "text": s["text"][:500]} for s in evidence["hidden_snippets"]]
            evidence["visible_text"] = evidence["visible_text"][:2000]
            evidence["image_labels"] = evidence.get("image_labels", [])[:50]
            break
    return evidence


async def _collect_async(page) -> dict:
    return _finish(await page.evaluate(collector_js(), COLLECT_OPTIONS))


def collect_evidence(page):
    """What the agent's browser page shows, as a `page_evidence` dict for PayBrake's /check.

    Sync Playwright page: returns the dict. Async page: returns an awaitable (`await collect_evidence(page)`).
    It only reads the page; it clicks, types and navigates nothing.
    """
    if inspect.iscoroutinefunction(getattr(page, "evaluate", None)):
        return _collect_async(page)
    return _finish(page.evaluate(collector_js(), COLLECT_OPTIONS))

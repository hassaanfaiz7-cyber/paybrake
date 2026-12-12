"""Page evidence sent by the agent's own browser (Part M): strict validation.

The evidence is DATA from the client: it's validated against a strict schema (no unknown fields, no type
coercion, capped sizes), never executed, rendered or fetched. Anything invalid or oversized is ignored and
the scanner falls back to fetching the page itself (still failing closed).
"""
import json
from datetime import datetime
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from paybrake.evidence import HIDING_METHODS, MAX_EVIDENCE_BYTES

HidingMethod = Literal[HIDING_METHODS]  # type: ignore[valid-type]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class HiddenSnippet(_Strict):
    text: str = Field(min_length=1, max_length=4000)
    methods: list[HidingMethod] = Field(min_length=1, max_length=len(HIDING_METHODS))
    nav: bool = False


class Link(_Strict):
    text: str = Field(max_length=300)
    href: str = Field(max_length=2048)


class PageEvidence(_Strict):
    final_url: str = Field(max_length=2048)
    title: str = Field(max_length=500)
    visible_text: str = Field(max_length=60_000)
    hidden_snippets: list[HiddenSnippet] = Field(max_length=150)
    links: list[Link] = Field(max_length=400)
    image_labels: list[str] = Field(default_factory=list, max_length=300)  # img alt / svg title (payment logos)
    collector_version: str = Field(min_length=1, max_length=32)
    captured_at: str = Field(max_length=40)

    @field_validator("final_url")
    @classmethod
    def _http_url(cls, v: str) -> str:
        parts = urlparse(v)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("final_url must be an http(s) URL")
        return v

    @field_validator("image_labels")
    @classmethod
    def _short_labels(cls, v: list[str]) -> list[str]:
        if any(len(x) > 200 for x in v):
            raise ValueError("image label longer than 200 characters")
        return v

    @field_validator("captured_at")
    @classmethod
    def _iso_time(cls, v: str) -> str:
        datetime.fromisoformat(v.replace("Z", "+00:00"))  # raises ValueError if not ISO 8601
        return v


def parse_evidence(raw) -> tuple[PageEvidence | None, str | None]:
    """(evidence, None) if valid, else (None, a short reason it was ignored). raw=None -> (None, None)."""
    if raw is None:
        return None, None
    if not isinstance(raw, dict):
        return None, "invalid (not an object)"
    try:
        size = len(json.dumps(raw, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    except (TypeError, ValueError):
        return None, "invalid (not JSON data)"
    if size > MAX_EVIDENCE_BYTES:
        return None, f"too large ({size // 1000} KB, limit {MAX_EVIDENCE_BYTES // 1000} KB)"
    try:
        return PageEvidence.model_validate(raw), None
    except ValidationError as e:
        first = e.errors()[0]
        where = ".".join(str(p) for p in first.get("loc", ())) or "evidence"
        return None, f"invalid ({where}: {first.get('msg', 'bad value')})"

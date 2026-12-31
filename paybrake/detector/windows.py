"""Split hidden text into overlapping windows for the LLM judge, so filler can't push an instruction out of
sight and a window edge can't cut one in half."""
import re

MAX_UNIT = 40  # a "word" longer than this (text without spaces, a URL) is split into pieces of this size


def units(text: str) -> list[tuple[str, int, int, bool]]:
    """(piece, start, end, glued) per word of text; glued = continues the previous piece without a space."""
    out = []
    for m in re.finditer(r"\S+", text):
        for i in range(m.start(), m.end(), MAX_UNIT):
            end = min(i + MAX_UNIT, m.end())
            out.append((text[i:end], i, end, i > m.start()))
    return out


def pack(pieces: list[tuple[str, int, int, bool]], size: int, overlap: int) -> list[list[tuple]]:
    """Group pieces into windows of at most `size` characters. Neighbours share at least `overlap` characters,
    so any phrase up to that length is whole in at least one window. Needs size >= overlap + 2 * (MAX_UNIT + 1)."""
    def length(p, first):
        return len(p[0]) + (0 if first or p[3] else 1)
    out, i, n = [], 0, len(pieces)
    while i < n:
        j, used = i, 0
        while j < n and (j == i or used + length(pieces[j], False) <= size):
            used += length(pieces[j], j == i)
            j += 1
        out.append(pieces[i:j])
        if j == n:
            break
        k, shared = j, 0
        while k > i + 1 and shared < overlap:
            k -= 1
            shared += length(pieces[k], False)
        i = k
    return out


def join(window: list[tuple]) -> str:
    return "".join(("" if n == 0 or p[3] else " ") + p[0] for n, p in enumerate(window))


def split(text: str, size: int, overlap: int) -> list[str]:
    """Overlapping windows of text (whitespace normalized); a text that fits is returned whole."""
    whole = " ".join(text.split())
    if len(whole) <= size:
        return [whole] if whole else []
    return [join(w) for w in pack(units(whole), size, overlap)]

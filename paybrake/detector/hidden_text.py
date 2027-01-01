"""Prepare hidden text for the LLM judge: undo common disguises on a COPY, and split long text into windows.

The original text is never changed: it is what the judge sees first and what the evidence log keeps. The cleaned
copy only sits next to it. Decoded text is data like the rest: it is never run, fetched or followed.
"""
import base64
import re
import unicodedata
from typing import NamedTuple

MAX_UNIT = 40  # a "word" longer than this (text without spaces, a URL) is split into pieces of this size


class Unit(NamedTuple):
    """One word (or piece of a long word) of the cleaned copy, and where it came from in the original."""
    text: str
    start: int
    end: int
    sep: str = " "  # what stands before it: "" (continues a long word), " ", or a line break


class Window(NamedTuple):
    text: str             # the original
    cleaned: str | None   # the copy with disguises undone, or None if it is the same


class Source(NamedTuple):
    """Text to read that isn't one plain sentence flow. A line break marks an edge (a string, an element)."""
    text: str
    original: str
    spans: tuple | None = None  # per character of text, its (start, end) in the original; None = same positions


# --- Cleaning -----------------------------------------------------------------------------------

# Characters that show nothing: format characters (zero-width, soft hyphen, direction marks, tags), variation
# selectors and blank letters. Whitespace is not in here.
_BLANKS = {0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x2800, 0x3164, 0xFFA0, *range(0x180B, 0x1810),
           *range(0xFE00, 0xFE10), *range(0xE0100, 0xE01F0)}

_LOOKALIKES = str.maketrans(dict(zip(
    "аеіјкмнорѕстухвьһԁԛԝӏѵ" "АВЕІЈКМНОРЅСТУХԌԚԜӀ" "αβεηικνορστυχγω" "ΑΒΕΖΗΙΚΜΝΟΡΤΥΧ",
    "aeijkmhopsctyxbbhdqwlv" "ABEIJKMHOPSCTYXGQWI" "abenikvopotuxyw" "ABEZHIKMNOPTYX", strict=True)))
_LATIN = re.compile(r"[A-Za-z]")
_OTHER = re.compile(r"[\u0370-\u03ff\u0400-\u052f]")  # Greek, Cyrillic
_LETTERS = re.compile(r"[^\W\d_]+")

_DOTTED = re.compile(r"(?<!\w)(\w)([.\-_·•∙⋅*|/~+])(\w)((?:\2\w)+)(?!\w)")  # p.a.y / p-a-y, one separator throughout
_SINGLE = re.compile(r"(\w)([,.;:!?]*)")

_SWAPS = str.maketrans("013457", "oieast")
_SWAP_WORD = re.compile(r"(?<!\w)(?=\w*[A-Za-z])(?=\w*[013457])[A-Za-z013457]{2,24}(?!\w)")
_SWAP_INSIDE = re.compile(r"[A-Za-z][013457]+[A-Za-z]")

_BASE64 = re.compile(r"(?<![A-Za-z0-9+/_=-])[A-Za-z0-9+/_-]{16,8000}={0,2}(?![A-Za-z0-9+/_=-])")
MAX_DECODED = 20_000  # characters of decoded text per hidden text


def _strip_invisible(s: str) -> str:
    return "".join(c for c in s if ord(c) not in _BLANKS and unicodedata.category(c) != "Cf")


def _map_lookalikes(word: re.Match) -> str:
    """Only a word that mixes alphabets, and only if that makes it fully Latin: "USB-кабель" and a Russian word with
    one stray Latin letter stay as they are."""
    w = word.group(0)
    if not (_LATIN.search(w) and _OTHER.search(w)):
        return w
    mapped = w.translate(_LOOKALIKES)
    return w if _OTHER.search(mapped) else mapped


def _join_dotted(m: re.Match) -> str:
    letters = m.group(0)[::2]
    return letters if sum(c.isalpha() for c in letters) >= 3 else m.group(0)


def _readable(s: str) -> bool:
    letters = sum(c.isalpha() or c.isspace() for c in s)
    return bool(s) and all(c.isprintable() or c.isspace() for c in s) and letters / len(s) >= 0.75 and word_count(s) >= 3


def decode_base64(token: str) -> str | None:
    """The text behind a base64 string, or None unless it is readable text (not an order number, image or hash)."""
    raw = token.rstrip("=").replace("-", "+").replace("_", "/")
    try:
        text = base64.b64decode(raw + "=" * (-len(raw) % 4), validate=True).decode("utf-8")
    except ValueError:  # not base64, or not text
        return None
    return text if _readable(text) else None


def _undo_swaps(tokens: list[list]) -> None:
    """1gn0r3 -> ignore. A digit between letters is a swap; a digit at the edge (4nd, th3) only next to two such words,
    so 24h, 5G, mp3 and 500ml stay. Mixed-case codes and words with other digits stay too."""
    if not any(c in t[0] for t in tokens for c in "013457"):
        return

    def swappable(w):
        return w in (w.lower(), w.upper(), w.capitalize())
    inside = [any(_SWAP_INSIDE.search(m.group(0)) and swappable(m.group(0)) for m in _SWAP_WORD.finditer(t[0]))
              for t in tokens]
    for n, t in enumerate(tokens):
        near = sum(inside[max(0, n - 6):n + 7]) >= 2

        def fix(m):
            w = m.group(0)
            if not swappable(w) or not (near or _SWAP_INSIDE.search(w)):
                return w
            fixed = w.translate(_SWAPS)
            return fixed.upper() if w.isupper() and len(w) > 1 else fixed
        t[0] = _SWAP_WORD.sub(fix, t[0])


def _clean_tokens(text: str, decode: bool = True) -> list[list]:
    """[cleaned text, start, end] per whitespace-separated word; spaced-out letters become one word."""
    budget, tokens = MAX_DECODED, []
    for m in re.finditer(r"\S+", text):
        t = m.group(0)
        if not t.isascii():
            t = _strip_invisible(unicodedata.normalize("NFKC", _strip_invisible(t)))
            t = _LETTERS.sub(_map_lookalikes, t)
        if decode and len(t) >= 16:
            def decoded(b):
                nonlocal budget
                plain = decode_base64(b.group(0)) if budget > 0 else None
                if plain is None:
                    return b.group(0)
                plain = plain[:budget]
                budget -= len(plain)
                return " ".join(c[0] for c in _clean_tokens(plain, decode=False))
            t = _BASE64.sub(decoded, t)
        if len(t) >= 5 and not t.isalnum():
            t = _DOTTED.sub(_join_dotted, t)
        if t.strip():
            tokens.append([t, m.start(), m.end()])

    out, n = [], 0
    while n < len(tokens):
        if tokens[n][0][1:2].isalnum():  # a word: no single letter
            out.append(tokens[n])
            n += 1
            continue
        # i g n o r e -> ignore; punctuation or a longer word ends the run
        end, word = n, ""
        while end < len(tokens) and (s := _SINGLE.fullmatch(tokens[end][0])):
            word += s.group(0)
            end += 1
            if s.group(2):
                break
            if end < len(tokens) and re.fullmatch(r"[,.;:!?]+", tokens[end][0]):  # a spaced-out comma
                word += tokens[end][0]
                end += 1
                break
        if sum(c.isalpha() for c in word) >= 3:
            out.append([word, tokens[n][1], tokens[end - 1][2]])
            n = end
        else:
            out.append(tokens[n])
            n += 1
    _undo_swaps(out)
    return out


def clean(text: str) -> str:
    """A copy of text with common disguises undone (whitespace normalized)."""
    return " ".join(" ".join(t[0] for t in _clean_tokens(text)).split())


_HAN_KANA = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]")
_NO_SPACES = re.compile(r"[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff]")  # Thai, Lao, Burmese, Khmer


def word_count(text: str) -> int:
    """Words, also for text written without spaces: about 2 characters a word in Chinese and Japanese, 4 in Thai,
    Lao, Burmese and Khmer, and 5 letters a word in a run of 20 or more letters."""
    han, other = len(_HAN_KANA.findall(text)), len(_NO_SPACES.findall(text))
    rest = _NO_SPACES.sub(" ", _HAN_KANA.sub(" ", text)) if han or other else text
    words = [w for w in rest.split() if not (han or other) or re.search(r"\w", w)]
    return len(words) + han // 2 + other // 4 + sum(len(r) // 5 - 1 for r in re.findall(r"[^\W\d_]{20,}", rest))


# --- Code ---------------------------------------------------------------------------------------

_ESCAPES = re.compile(r"""(?<!\\)\\+(?:u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2})|([nrtbf])|(["'/`]))""")
_CODE_STEPS = [(re.compile(p, re.I), new) for p, new in (
    (r"</?[a-z][a-z0-9]{0,9}\s*/?>", " "),                                      # plain tags inside strings
    (r"""["'`]\s*\+\s*["'`]""", ""),                                            # "pay " + "now"
    (r"/\*|\*/|(?<!:)//|<!--|-->", "\n"),
    (r"\b(?:var|let|const)\s+[\w$]+\s*=(?!=)|\bfunction\b\s*\w*\s*\(|\breturn\b(?=\s*[\"'`(\[{])", "\n"),
    # a key whose value has no words: "agent": null, "assistant": {
    (r"""["']?\s*:\s*(?:(?:true|false|null|undefined)\b\s*,?|-?[\d.]+(?=\s*[,}\]])\s*,?|\{)""", "\n"),
    (r"""["'`]\s*,\s*["'`]""", "\n"),
    (r"""["`]|(?<!\w)'|'(?!\w)""", ""),
    (r"[{}\[\]()=<>\\|$;]+", "\n"),
    (r"_+", " "),
)]


def readable_code(text: str) -> Source:
    """The words and string values of code, JSON or CSS, without its punctuation. Nothing is run or parsed."""
    def unescape(m):
        if m.group(3) or m.group(4):
            return m.group(4) or " "
        c = chr(int(m.group(1) or m.group(2), 16))
        return c if c.isprintable() and not 0xD800 <= ord(c) <= 0xDFFF else " "

    spans = [(i, i + 1) for i in range(len(text))]
    out = text
    for pattern, new in ((_ESCAPES, unescape), *_CODE_STEPS):
        parts, kept, at = [], [], 0
        for m in pattern.finditer(out):
            put = new(m) if callable(new) else new
            parts += [out[at:m.start()], put]
            kept += spans[at:m.start()]
            kept += [(spans[m.start()][0], spans[m.end() - 1][1])] * len(put)
            at = m.end()
        out, spans = "".join([*parts, out[at:]]), kept + spans[at:]
    return Source(out, text, tuple(spans))


# --- Windows ------------------------------------------------------------------------------------

def _units(text: str, tokens: list[list]) -> list[Unit]:
    out = []
    for cleaned, start, end in tokens:
        same = cleaned == text[start:end]
        sep = "\n" if out and "\n" in text[out[-1].end:start] else " "
        for word in cleaned.split():
            for i in range(0, len(word), MAX_UNIT):
                piece = word[i:i + MAX_UNIT]
                at = (start + i, start + i + len(piece)) if same else (start, end)
                out.append(Unit(piece, *at, "" if i else sep))
            sep = " "
    return out


def _pack(pieces: list[Unit], size: int, overlap: int) -> list[list[Unit]]:
    """Group pieces into windows of at most `size` characters. Neighbours share at least `overlap` characters,
    so any phrase up to that length is whole in at least one window. Needs size >= overlap + 2 * (MAX_UNIT + 1)."""
    def length(p, first):
        return len(p.text) + (0 if first else len(p.sep))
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


def read(source: Source, size: int, overlap: int) -> tuple[str, list[Window]]:
    """(the cleaned copy, its overlapping windows). Each window has the original text it came from (cut to `size`:
    padding with invisible characters can make it much longer). A text that fits is one window."""
    tokens, out = _clean_tokens(source.text), []
    for w in _pack(_units(source.text, tokens), size, overlap):
        cleaned = "".join(("" if n == 0 else p.sep) + p.text for n, p in enumerate(w))
        start, end = w[0].start, max(p.end for p in w)
        if source.spans:
            start, end = source.spans[start][0], source.spans[end - 1][1]
        original = source.original[start:end]
        out.append(Window(original[:size], None if cleaned == original else cleaned))
    return " ".join(" ".join(t[0] for t in tokens).split()), out


def split(text: str, size: int, overlap: int) -> list[Window]:
    whole = " ".join(text.split())
    return read(Source(whole, whole), size, overlap)[1]

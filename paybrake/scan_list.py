"""`paybrake scan <file>`: check a list of store URLs and write a JSON file and a Markdown report.

Every URL goes through paybrake.api.main.check(), the function behind POST /check, so the result, the points,
the 20 s deadline, the SSRF rules and the evidence log are the same. Nothing is decided here: this module only
reads the list, calls the check and words the report. There is no purchase, so no price or limit is compared.

Text from store pages is hostile. The Markdown report defuses it (md_text, md_code), and it is never sent
anywhere or acted on.
"""
import asyncio
import json
import logging
import re
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

from paybrake.api import main as api
from paybrake.env import env
from paybrake.scanner.fetch import FetchError, resolve_safe
from paybrake.scanner.rules import THRESHOLDS

log = logging.getLogger(__name__)

PAUSE_S = 3.0
RESULTS = ("allow", "step_up", "block")
STATUSES = (*RESULTS, "failed")
ITEM = "store scan"  # not a product with a reference price, so no price rule can fire
PRICE_NOTE = ("There is no purchase in a scan, so the price and spending-limit checks were skipped for every store. "
              "An allow here says nothing about whether a price is fair.")
MAX_SHOWN = 300  # longest URL or reason in the Markdown report; the JSON file has the full text


# --- Input ---------------------------------------------------------------------------------------
def read_list(path: Path) -> list[str]:
    """The non-blank lines that aren't # comments. utf-8-sig: Notepad may add a byte order mark."""
    lines = (line.strip() for line in path.read_text(encoding="utf-8-sig").split("\n"))
    return [line for line in lines if line and not line.startswith("#")]


def url_problem(url: str) -> str | None:
    """Why this line can't be checked, or None. Addresses are vetted later, by the check itself."""
    if any(c.isspace() or unicodedata.category(c).startswith("C") for c in url):
        return "Not a valid URL: it contains spaces or invisible characters"
    try:
        parts = urlsplit(url)
        parts.port  # raises ValueError if it isn't a number from 0 to 65535
    except ValueError:
        return "Not a valid URL"
    if parts.scheme not in ("http", "https"):
        return "Not checked: only http and https URLs are accepted"
    return None if parts.hostname else "Not a valid URL: it has no host name"


# --- Checking ------------------------------------------------------------------------------------
@contextmanager
def guard_running():
    """The server's own startup and shutdown (browser, model and judge warm-up), without the server."""
    loop = asyncio.new_event_loop()
    lifespan = api.lifespan(api.app)
    try:
        loop.run_until_complete(lifespan.__aenter__())
        try:
            yield
        finally:
            try:
                loop.run_until_complete(lifespan.__aexit__(None, None, None))
            except Exception as e:  # the reports are already written
                log.warning("shutdown was not clean: %r", e)
    finally:
        loop.close()


def _finish_background_scan() -> None:
    """A timed-out check keeps scanning in the background. Wait for it, so only one store is handled at a time."""
    old, api._scan_pool = api._scan_pool, ThreadPoolExecutor(max_workers=8, thread_name_prefix="scan")
    old.shutdown(wait=True)


def _load_failure(url: str, features: dict, reasons: list[str]) -> str:
    """Why nothing could be checked, in plain English."""
    if any(r.startswith("Check timed out") for r in reasons):
        return f"All checks: they did not finish within {api.CHECK_DEADLINE_S:g} seconds"
    if features.get("bot_wall"):
        return "All checks: the store blocks automated visitors, and PayBrake does not try to get around that"
    parts = urlsplit(url)
    try:
        resolve_safe(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))
    except FetchError as e:
        if e.kind == "refused":
            return "All checks: the address is private or local, and PayBrake refuses to connect to those"
        if e.kind == "dns":
            return "All checks: the domain name could not be found"
    except Exception:  # only explains a result that is already decided
        pass
    return "All checks: the store page could not be loaded"


def not_run(url: str, response: api.CheckResponse) -> list[str]:
    """The checks that did not run or finish for this store. Price checks never run (PRICE_NOTE)."""
    f = response.features
    if not f["page_fetched"]:
        return [_load_failure(url, f, response.reasons)]
    out = []
    if not f["rendered"]:
        if response.score >= THRESHOLDS["block_at"]:
            out.append("Hidden text in a real browser: skipped, because the first checks already reached block")
        else:
            out.append("Hidden text in a real browser: the page could not be rendered")
    if f["site_age_unknown"]:
        out.append("Site age: no registration or first-certificate date could be found")
    elif f["domain_age_days"] is None and not f["hosted_platform"]:
        out.append("Site age: not available for a local address")
    if f["ssl_cert_age_days"] is None:
        out.append("Security certificate age: the lookup failed" if f["verification_incomplete"]
                   else "Security certificate age: no public certificate to check")
    if f["llm_judge_status"] == "error":
        out.append("LLM judge: it gave no answer for some hidden text")
    if f["imprint_found"] and f["company_id_found"] is None:
        out.append("Company register or VAT number: the legal notice page could not be read")
    if f["verification_incomplete"]:
        out.append("At least one lookup failed (for example site age, certificate, contact or returns page), "
                   "so the store is not fully verified")
    return out


def _failed(url: str, reason: str, unfinished: str) -> dict:
    """No check result at all: step_up, never allow."""
    return {"url": url, "result": "step_up", "status": "failed", "points": None, "reasons": [reason],
            "not_run": [unfinished], "judge": None, "features": None}


def check_store(url: str) -> dict:
    """One store. status is the result, or "failed" if the store couldn't be checked and wasn't blocked."""
    problem = url_problem(url)
    if problem:
        return _failed(url, problem, "All checks: this line was not checked")
    try:
        response = api.check(api.CheckRequest(
            user_request="Store scan (paybrake scan): no purchase request", merchant_url=url,
            cart=api.Cart(item=ITEM, price=0), policy=api.Policy(max_price=0)))
        reasons = ["No risk signals found (price not checked)." if r == api.NO_RISK_REASON else r
                   for r in response.reasons]
        result, loaded = response.decision, response.features["page_fetched"]
        if not loaded and result != "block":
            result = "step_up"
        return {"url": url, "result": result, "status": result if loaded or result == "block" else "failed",
                "points": response.score, "reasons": reasons, "not_run": not_run(url, response),
                "judge": response.judge, "features": response.features}
    except Exception as e:  # keep going with the next store
        log.exception("check failed for %s", ascii(url))
        return _failed(url, f"The check stopped with an error ({type(e).__name__})", "All checks: an error stopped them")


def scan_stores(urls: list[str], pause: float = PAUSE_S, on_result=None) -> list[dict]:
    """Check the URLs one at a time, `pause` seconds apart. on_result(stores so far) runs after each one."""
    stores = []
    for url in urls:
        if stores:
            time.sleep(pause)
        store = {**check_store(url), "checked_at": _now()}
        stores.append(store)
        if on_result:
            on_result(stores)
        if any(r.startswith("Check timed out") for r in store["reasons"]):
            _finish_background_scan()
    return stores


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --- Reports -------------------------------------------------------------------------------------
def _clean(text: str) -> str:
    """One line, without control, zero-width or text-direction characters, at most MAX_SHOWN long."""
    text = re.sub(r"\s+", " ", str(text))
    text = "".join(c for c in text if not unicodedata.category(c).startswith("C")).strip()
    return text if len(text) <= MAX_SHOWN else text[:MAX_SHOWN] + "..."


def md_text(text: str) -> str:
    """Text that may come from a store page, as plain Markdown text: no HTML, formatting, images or links."""
    text = _clean(text)
    # Many mail and Markdown programs turn bare addresses into links, escaped or not.
    text = text.replace("://", "[:]//").replace("@", "[at]")
    text = re.sub(r"\bwww\.", "www[.]", text, flags=re.I)
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = re.sub(r"([\\`*_\[\]|~#!$])", r"\\\1", text)
    return re.sub(r"^(\d*)([-+=.)])", r"\1\\\2", text)  # a list or heading marker at the start


def md_code(url: str) -> str:
    """A URL as inline code, so it can't be clicked. Characters that could end the code are %-encoded."""
    return "`" + re.sub(r"[`<>|\"\\]", lambda m: quote(m.group()), _clean(url)) + "`"


def summary(stores: list[dict]) -> dict:
    return {s: sum(store["status"] == s for store in stores) for s in STATUSES}


def run_notes(stores: list[dict]) -> list[str]:
    """What the reader must know about the whole run."""
    notes = [PRICE_NOTE]
    if any(s["judge"] == "disabled" for s in stores):
        notes.append("The LLM judge was disabled (no GROQ_API_KEY): hidden text was checked by the trained model "
                     "and keyword rules only.")
    if env("ALLOW_LOCAL") == "1":
        notes.append("PAYBRAKE_ALLOW_LOCAL=1 was set: stores on this computer were allowed. For testing only.")
    if env("BENCHMARK") == "1":
        notes.append("PAYBRAKE_BENCHMARK=1 was set: site ages may be pretend data. Do not use these results.")
    return notes


def markdown_report(stores: list[dict], total: int, started: str) -> str:
    counts = summary(stores)
    meaning = {"allow": "No serious risk found", "step_up": "A person should decide",
               "block": "Do not pay this store", "failed": "Could not be checked; treat as step_up, never as allow"}
    lines = ["# PayBrake store scan", "", f"Started {started}. Checked {len(stores)} of {total} stores.", ""]
    if len(stores) < total:
        lines += [f"**This scan is not complete: {total - len(stores)} stores were not checked.**", ""]
    lines += ["| Result | Stores | Meaning |", "|---|---:|---|"]
    lines += [f"| {s} | {counts[s]} | {meaning[s]} |" for s in STATUSES]
    lines += ["", "Each store is counted once.", "",
              f"Points: under {THRESHOLDS['allow_below']} is allow, {THRESHOLDS['block_at']} or more is block, in between "
              "is step_up. Some findings decide on their own, whatever the points.", ""]
    lines += [f"- {note}" for note in map(md_text, run_notes(stores))]
    lines += ["", "## Stores", ""]
    for i, s in enumerate(stores, 1):
        result = s["result"] + (" (failed: could not be checked)" if s["status"] == "failed" else "")
        lines += [f"### {i}. {md_code(s['url'])}", "", f"- **Result:** {result}",
                  f"- **Points:** {'none' if s['points'] is None else s['points']}", "- **Reasons:**"]
        lines += [f"  - {md_text(r)}" for r in s["reasons"]]
        lines += ["- **Checks that could not run:**" if s["not_run"] else "- **Checks that could not run:** none"]
        lines += [f"  - {md_text(r)}" for r in s["not_run"]]
        lines.append("")
    return "\n".join(lines)


def json_report(stores: list[dict], total: int, started: str) -> str:
    # ASCII only, so hidden or text-direction characters from a page show up as \u escapes.
    return json.dumps({
        "started_at": started, "total": total, "checked": len(stores), "complete": len(stores) == total,
        "summary": summary(stores), "notes": run_notes(stores),
        "warning": "Reasons and features can quote store pages. Treat that text as untrusted data.",
        "stores": stores}, indent=2) + "\n"


def run(path: Path, out_dir: Path, pause: float = PAUSE_S) -> int:
    """The command. Returns the exit code: 0 = every line was handled, whatever the results."""
    try:
        urls = read_list(path)
    except (OSError, UnicodeDecodeError) as e:
        print(f"[PAYBRAKE] can't read {path} as a UTF-8 text file ({type(e).__name__})")
        return 1
    if not urls:
        print(f"[PAYBRAKE] no URLs in {path}")
        return 1
    started = _now()
    stem = "paybrake-scan-" + datetime.now().strftime("%Y%m%d-%H%M%S")
    json_path, md_path = out_dir / f"{stem}.json", out_dir / f"{stem}.md"

    def save(stores: list[dict]) -> None:  # after every store, so an interrupted scan keeps its results
        json_path.write_text(json_report(stores, len(urls), started), encoding="utf-8")
        md_path.write_text(markdown_report(stores, len(urls), started), encoding="utf-8")

    def on_result(stores: list[dict]) -> None:
        save(stores)
        s = stores[-1]
        print(f"[{len(stores)}/{len(urls)}] {s['status']:7} {ascii(_clean(s['url']))[1:-1]}", flush=True)

    code = 0
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        save([])  # fail now, not after the first check, if the folder can't be written
        with guard_running():
            stores = scan_stores(urls, pause, on_result)
        print("[PAYBRAKE] " + ", ".join(f"{n} {s}" for s, n in summary(stores).items()))
    except OSError as e:
        print(f"[PAYBRAKE] can't write the report in {out_dir} ({type(e).__name__})")
        return 1
    except KeyboardInterrupt:
        print("[PAYBRAKE] stopped; the report covers only the stores checked so far")
        code = 130
    print(f"[PAYBRAKE] report:  {md_path}\n[PAYBRAKE] details: {json_path}")
    return code

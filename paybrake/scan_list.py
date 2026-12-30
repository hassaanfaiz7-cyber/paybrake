"""`paybrake scan <file>`: check a list of store URLs and write a JSON file and a Markdown report.

Every URL goes through paybrake.api.main.run_check(), the function behind POST /check, so the result, the points,
the 20 s deadline, the SSRF rules and the evidence log are the same. Nothing is decided here: this module only
reads the list, calls the check and words the report. There is no purchase, so no price or limit is compared.

Text from store pages is hostile. The Markdown report defuses it (md_text, md_code), and it is never sent
anywhere or acted on.
"""
import asyncio
import ipaddress
import json
import logging
import re
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

from paybrake.api import main as api
from paybrake.env import env
from paybrake.scanner.fetch import FetchError
from paybrake.scanner.rules import THRESHOLDS
from paybrake.scanner.scan import BOT_WALL_REASON, BotWall

log = logging.getLogger(__name__)

PAUSE_S = 3.0
RESULTS = ("allow", "step_up", "block")
NOT_CHECKED = "not_checked"
BLOCKS_VISITS = "the site blocks automated visits"
NOT_A_WEB_ADDRESS = "not a web address"
NOT_FOUND = "the web address could not be found"
UNKNOWN = "could not be checked, unknown reason"
# FetchError.kind -> the reason in the report.
FETCH_REASONS = {
    "dns": NOT_FOUND,
    "refused": "private address, not allowed",
    "unsupported": NOT_A_WEB_ADDRESS,  # the store redirected to one
    "timeout": "the page did not load (timeout)",
    "read_timeout": "the page did not load (timeout)",
    "transport": "the page did not load (connection error)",
    "http": "the page did not load (HTTP error)",
    "too_large": "the page did not load (page too large)",
    "redirects": "the page did not load (too many redirects)",
}
ITEM = "store scan"  # not a product with a reference price, so no price rule can fire
PRICE_NOTE = ("There is no purchase in a scan, so the price and spending-limit checks were skipped for every store. "
              "An allow here says nothing about whether a price is fair.")
MAX_SHOWN = 300  # longest URL or reason in the Markdown report; the JSON file has the full text


# --- Input ---------------------------------------------------------------------------------------
def read_list(path: Path) -> list[str]:
    """The non-blank lines that aren't # comments. utf-8-sig: Notepad may add a byte order mark."""
    lines = (line.strip() for line in path.read_text(encoding="utf-8-sig").split("\n"))
    return [line for line in lines if line and not line.startswith("#")]


# A line that starts with a host name with a dot in it, maybe with a port: nike.com, www.nike.com/shoes, nike.com:443.
# Not an e-mail address (user.name@...), mailto:, a Windows path or a plain word.
BARE_HOST = re.compile(r"((?:\w[\w-]*\.)+\w[\w-]*)\.?(?::\d+)?(?=[/?#]|$)")


def with_scheme(line: str) -> str:
    """The line with https:// in front if it is an address without a scheme, else the line as it is."""
    match = BARE_HOST.match(line)
    if not match:
        return line
    host = match.group(1)
    if host.rsplit(".", 1)[1].isdigit():  # "3.14" is a number, not a host; 10.0.0.1 is an address (the check refuses it)
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return line
    return "https://" + line


def is_web_address(url: str) -> bool:
    """An http(s) URL with a host name. Private addresses are refused later, by the check itself."""
    if any(c.isspace() or unicodedata.category(c).startswith("C") for c in url):
        return False
    try:
        parts = urlsplit(url)
        parts.port  # raises ValueError if it isn't a number from 0 to 65535
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.hostname)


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


def why_not_checked(error: Exception | None) -> str:
    """One plain-English reason, from the type or kind of the error and never from its text."""
    if isinstance(error, BotWall):
        return BLOCKS_VISITS
    if isinstance(error, FetchError):
        return FETCH_REASONS.get(error.kind, UNKNOWN)
    if isinstance(error, FutureTimeout):  # the whole check ran out of time
        return FETCH_REASONS["timeout"]
    return UNKNOWN


def not_run(response: api.CheckResponse) -> list[str]:
    """The checks that did not run or finish for a store that was checked. Price checks never run (PRICE_NOTE)."""
    f = response.features
    if not f["page_fetched"]:  # a blocked store (blocklist) whose page didn't load
        return ["All page and domain checks: the page did not load"]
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


def _not_checked(url: str, why: str, response: api.CheckResponse | None = None) -> dict:
    """Always step_up, never allow. If the page loaded before the site blocked us, its warning signs are kept."""
    found = [r for r in response.reasons if r != BOT_WALL_REASON] if response and response.features["page_fetched"] else []
    return {"url": url, "result": "step_up", "status": NOT_CHECKED, "why_not_checked": why,
            "points": response.score if response else None, "reasons": found, "not_run": [],
            "judge": response.judge if response else None, "features": response.features if response else None}


def _check(url: str) -> tuple[dict, Exception | None]:
    url = with_scheme(url)
    if not is_web_address(url):
        return _not_checked(url, NOT_A_WEB_ADDRESS), None
    try:
        response, error = api.run_check(api.CheckRequest(
            user_request="Store scan (paybrake scan): no purchase request", merchant_url=url,
            cart=api.Cart(item=ITEM, price=0), policy=api.Policy(max_price=0)))
        checked = response.features["page_fetched"] and not isinstance(error, BotWall)
        if not checked and response.decision != "block":
            return _not_checked(url, why_not_checked(error), response), error
        reasons = ["No risk signals found (price not checked)." if r == api.NO_RISK_REASON else r
                   for r in response.reasons]
        return {"url": url, "result": response.decision, "status": response.decision, "why_not_checked": None,
                "points": response.score, "reasons": reasons, "not_run": not_run(response),
                "judge": response.judge, "features": response.features}, error
    except Exception as e:  # keep going with the next store
        log.exception("check failed for %s", ascii(url))
        return _not_checked(url, UNKNOWN), e


def check_store(url: str) -> dict:
    """One store. status is the result, or "not_checked" (result step_up) if the store couldn't be checked."""
    return _check(url)[0]


def scan_stores(urls: list[str], pause: float = PAUSE_S, on_result=None) -> list[dict]:
    """Check the URLs one at a time, `pause` seconds apart. on_result(stores so far) runs after each one."""
    stores = []
    for url in urls:
        if stores:
            time.sleep(pause)
        store, error = _check(url)
        store["checked_at"] = _now()
        stores.append(store)
        if on_result:
            on_result(stores)
        if isinstance(error, FutureTimeout):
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
    """could_be_checked = allow + step_up + block; with not_checked that makes every store handled so far."""
    counts = {s: sum(store["status"] == s for store in stores) for s in (*RESULTS, NOT_CHECKED)}
    return {"stores": len(stores), "could_be_checked": len(stores) - counts[NOT_CHECKED], **counts}


def summary_line(stores: list[dict]) -> str:
    c = summary(stores)
    line = f"{c['could_be_checked']} of {c['stores']} stores could be checked"
    if c["could_be_checked"]:
        line += ": " + ", ".join(f"{c[r]} {r}" for r in RESULTS)
    line += "."
    if c[NOT_CHECKED]:
        line += (f" {c[NOT_CHECKED]} could not be checked, so treat "
                 f"{'it' if c[NOT_CHECKED] == 1 else 'them'} as step_up.")
    return line


def offline_line(stores: list[dict]) -> str | None:
    """A failed name lookup looks the same when our own connection is down: say so if every store failed that way."""
    if stores and all(s["why_not_checked"] == NOT_FOUND for s in stores):
        return "No store address could be found. Check your internet connection and run the scan again."
    return None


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
    offline = offline_line(stores)
    lines = ["# PayBrake store scan", ""] + ([f"**{offline}**", ""] if offline else [])
    lines += [summary_line(stores), "", f"Started {started}.", ""]
    if len(stores) < total:
        left = total - len(stores)
        lines += [f"**This scan is not complete: {left} more {'store is' if left == 1 else 'stores are'} on the list.**", ""]
    lines += ["| Group | Stores | Meaning |", "|---|---:|---|"]
    lines += [f"| {name} | {counts[key]} | {meaning} |" for name, key, meaning in (
        ("allow", "allow", "No serious risk found"),
        ("step_up", "step_up", "A person should decide"),
        ("block", "block", "Do not pay this store"),
        ("Could not be checked", NOT_CHECKED, "Treat as step_up: a person should decide"))]
    lines += ["", f"Points: under {THRESHOLDS['allow_below']} is allow, {THRESHOLDS['block_at']} or more is block, in between "
              "is step_up. Some findings decide on their own, whatever the points.", ""]
    lines += [f"- {note}" for note in map(md_text, run_notes(stores))]
    if not stores:
        return "\n".join(lines) + "\n"

    def result(s):
        return "step_up (not checked)" if s["status"] == NOT_CHECKED else s["result"]
    lines += ["", "## Stores", "", "| # | Store | Result | Points |", "|---:|---|---|---:|"]
    lines += [f"| {i} | {md_code(s['url'])} | {result(s)} | {'' if s['status'] == NOT_CHECKED else s['points']} |"
              for i, s in enumerate(stores, 1)]
    lines += ["", "## Details", ""]
    for i, s in enumerate(stores, 1):
        lines += [f"### {i}. {md_code(s['url'])}", "", f"- **Result:** {result(s)}"]
        if s["status"] == NOT_CHECKED:
            lines.append(f"- **Why it could not be checked:** {s['why_not_checked']}")
            sections = [("Found before the site blocked the check", s["reasons"])]
        else:
            lines.append(f"- **Points:** {s['points']}")
            sections = [("Reasons", s["reasons"]), ("Checks that could not run", s["not_run"])]
        for title, items in sections:
            if items:
                lines += [f"- **{title}:**"] + [f"  - {md_text(r)}" for r in items]
        lines.append("")
    return "\n".join(lines)


def json_report(stores: list[dict], total: int, started: str) -> str:
    # ASCII only, so hidden or text-direction characters from a page show up as \u escapes.
    return json.dumps({
        "started_at": started, "stores_on_list": total, "complete": len(stores) == total,
        "summary": summary(stores), "summary_text": summary_line(stores), "notes": run_notes(stores),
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
        shown = "step_up (not checked)" if s["status"] == NOT_CHECKED else s["result"]
        why = f": {s['why_not_checked']}" if s["why_not_checked"] else ""
        print(f"[{len(stores)}/{len(urls)}] {shown:21} {ascii(_clean(s['url']))[1:-1]}{why}", flush=True)

    code = 0
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        save([])  # fail now, not after the first check, if the folder can't be written
        with guard_running():
            stores = scan_stores(urls, pause, on_result)
        if offline_line(stores):
            print(f"[PAYBRAKE] {offline_line(stores)}")
        print(f"[PAYBRAKE] {summary_line(stores)}")
    except OSError as e:
        print(f"[PAYBRAKE] can't write the report in {out_dir} ({type(e).__name__})")
        return 1
    except KeyboardInterrupt:
        print("[PAYBRAKE] stopped; the report covers only the stores checked so far")
        code = 130
    print(f"[PAYBRAKE] report:  {md_path}\n[PAYBRAKE] details: {json_path}")
    return code

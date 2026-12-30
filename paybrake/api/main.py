import json
import logging
import sqlite3
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

# Settings from .env in the current directory. Variables already set in the environment take precedence.
load_dotenv(Path.cwd() / ".env")

from paybrake.detector import llm_judge  # noqa: E402
from paybrake.scanner.fetch import ssl_context  # noqa: E402
from paybrake.scanner.render import start_browser, stop_browser  # noqa: E402
from paybrake.scanner.scan import empty_features, get_detector, scan  # noqa: E402
from paybrake.scanner.score import decide, score  # noqa: E402
from paybrake.env import env  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("paybrake")

# Each check must answer within this many seconds (the agent client waits 30 s).
CHECK_DEADLINE_S = float(env("CHECK_DEADLINE_S") or 20)
_scan_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="scan")

DB_PATH = Path(env("DB") or Path.cwd() / "guard.db")

BLOCKLIST = {"scamshop.test", "fakedeals.test"}
NO_RISK_REASON = "No risk signals found and the price is within your limit."


class Cart(BaseModel):
    item: str
    price: float


class OtherOffer(BaseModel):
    url: str = Field(max_length=2048)
    price: float
    currency: str = Field(default="USD", max_length=8)


class Policy(BaseModel):
    max_price: float


class CheckRequest(BaseModel):
    user_request: str
    merchant_url: str
    cart: Cart
    policy: Policy
    final_checkout: bool = True  # False for early browsing checks: skips the render unless stage 1 looks risky
    # Part L (optional, existing clients unchanged): ISO code of cart.price and policy.max_price. Converted to
    # USD only for the price-ratio check; max_price is compared to the price in the same currency.
    currency: str = "USD"
    # Part M (optional): what the agent's own browser page shows (paybrake.collect_evidence). Taken as raw data
    # and validated strictly by the scanner, so invalid or oversized evidence falls back to the normal path
    # instead of failing the request.
    page_evidence: Any = None
    # Part M (optional): the same item at other stores the agent looked at, [{url, price, currency}].
    other_offers: list[OtherOffer] | None = Field(default=None, max_length=50)


class CheckResponse(BaseModel):
    decision: Literal["allow", "step_up", "block"]
    score: int
    reasons: list[str]
    features: dict
    # Added in Part I (existing fields unchanged): "disabled" when no GROQ_API_KEY is set, so hidden-text
    # checks used only the model + keyword rules. Never silent.
    judge: Literal["enabled", "disabled"] = "enabled"


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


with db() as conn:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS decisions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            request TEXT NOT NULL,
            decision TEXT NOT NULL,
            reasons TEXT NOT NULL
        )"""
    )
    # Columns added in Part C; add them to databases created before that.
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(decisions)")}
    if "score" not in cols:
        conn.execute("ALTER TABLE decisions ADD COLUMN score INTEGER")
    if "features" not in cols:
        conn.execute("ALTER TABLE decisions ADD COLUMN features TEXT")

@asynccontextmanager
async def lifespan(app: FastAPI):
    warm_start = time.perf_counter()
    try:
        start_browser()
        log.info("browser started")
    except Exception as e:  # checks that need a render will fail closed to step_up
        log.warning("could not start browser: %r", e)
    ssl_context()  # load the CA bundle now, not inside the first check
    # Load the hidden-instruction model now (several seconds cold: LightGBM, scikit-learn and the model
    # file) instead of inside the first check, and score once so its first prediction is warm too.
    detector = get_detector()
    if detector is not None:
        detector.best_snippet(["Warm-up: welcome to our store."], explain_at=2.0)
    if llm_judge.available():
        if llm_judge.warm_up():
            log.info("LLM judge ready (%s)", llm_judge.settings().get("model"))
        else:  # checks still work: the keyword rule covers for the judge until it responds
            log.warning("LLM judge did not respond at startup; falling back until it does")
    else:
        log.warning("LLM judge disabled: hidden-text checks use the model + keyword rules only "
                    "(set GROQ_API_KEY to enable it)")
    log.info("warm-up done in %.1f s", time.perf_counter() - warm_start)
    yield
    stop_browser()


app = FastAPI(title="PayBrake", lifespan=lifespan)
MAX_BODY_BYTES = 1_000_000  # a /check body is small; page evidence alone is capped at 200 KB
MAX_DECISIONS = 500  # most rows GET /decisions returns at once


@app.middleware("http")
async def limit_body(request: Request, call_next):
    try:
        length = int(request.headers.get("content-length") or 0)
    except ValueError:
        length = 0
    if length > MAX_BODY_BYTES:  # the client treats any error as step_up (fail closed)
        return JSONResponse({"detail": "request too large"}, status_code=413)
    return await call_next(request)


def domain_of(url: str) -> str:
    # Accept bare domains like "shop.test" as well as full URLs.
    host = urlparse(url if "://" in url else f"//{url}").hostname or ""
    return host.lower().removeprefix("www.")


@app.post("/check", response_model=CheckResponse)
def check(req: CheckRequest) -> CheckResponse:
    return run_check(req)[0]


def run_check(req: CheckRequest) -> tuple[CheckResponse, Exception | None]:
    """The whole check. Also returns why the store couldn't be checked (FetchError, BotWall, a timeout or a crash),
    for `paybrake scan`; that is never part of the response or the evidence log."""
    started = time.perf_counter()
    check_id = uuid.uuid4().hex[:8]
    log.info("check %s START %s", check_id, req.merchant_url)
    # Hard rules: any of these blocks regardless of score.
    hard_reasons = []
    if req.cart.price > req.policy.max_price:
        hard_reasons.append(
            f"Price {req.cart.price:.2f} is over your limit of {req.policy.max_price:.2f}."
        )
    domain = domain_of(req.merchant_url)
    if domain in BLOCKLIST:
        hard_reasons.append(f"Store '{domain}' is on the blocklist.")

    timed_out = False
    try:
        # Server-side deadline (under the client's 30 s), counted from when the check arrived, so the
        # guard always answers before the agent gives up. A scan that overruns keeps going in the
        # background (threads can't be killed); its late result is discarded.
        deadline = time.monotonic() + CHECK_DEADLINE_S - (time.perf_counter() - started)
        # Part M optional inputs, passed only when sent (older scan signatures keep working).
        offers = [o.model_dump() for o in req.other_offers] if req.other_offers else None
        optional = {k: v for k, v in (("page_evidence", req.page_evidence), ("other_offers", offers)) if v is not None}
        future = _scan_pool.submit(scan, req.merchant_url, req.cart.item, req.cart.price, req.final_checkout,
                                   deadline=deadline, currency_code=req.currency, **optional)
        result = future.result(timeout=max(0.0, CHECK_DEADLINE_S - (time.perf_counter() - started)))
        load_error = result.get("load_error")
    except FutureTimeout as e:  # fail closed: a timed-out check must never allow
        timed_out, load_error = True, e
        log.warning("check %s TIMED OUT after %.0f s on %s; answering step_up (the scan continues in the "
                    "background)", check_id, CHECK_DEADLINE_S, req.merchant_url)
        result = {"features": empty_features() | {"verification_incomplete": True}, "signals": ["Check timed out."]}
    except Exception as e:  # fail closed: a scanner crash must never allow
        load_error = e
        log.exception("scanner error for %s", req.merchant_url)
        features = empty_features() | {"verification_incomplete": True}
        result = {"features": features, "signals": ["Could not fully verify this store."]}
    features = result["features"]
    points = score(features)
    decision = "block" if hard_reasons else ("step_up" if timed_out else decide(points, features))

    reasons = hard_reasons + result["signals"]
    if not reasons:
        reasons.append(NO_RISK_REASON)

    with db() as conn:
        conn.execute(
            "INSERT INTO decisions (created_at, request, decision, reasons, score, features)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                datetime.now(timezone.utc).isoformat(),
                req.model_dump_json(),
                decision,
                json.dumps(reasons),
                points,
                json.dumps(features),
            ),
        )
    log.info("check %s END %s -> %s (score %d) in %.2fs",
             check_id, req.merchant_url, decision, points, time.perf_counter() - started)
    judge = "enabled" if llm_judge.available() else "disabled"
    response = CheckResponse(decision=decision, score=points, reasons=reasons, features=features, judge=judge)
    return response, load_error


@app.get("/decisions")
def decisions(limit: int = 50) -> list[dict]:
    """The latest decisions, newest first. limit is clamped to 1-500."""
    limit = max(1, min(limit, MAX_DECISIONS))
    with db() as conn:
        rows = conn.execute("SELECT * FROM decisions ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [
        {
            "id": r["id"],
            "created_at": r["created_at"],
            "request": json.loads(r["request"]),
            "decision": r["decision"],
            "reasons": json.loads(r["reasons"]),
            "score": r["score"],
            "features": json.loads(r["features"]) if r["features"] else None,
        }
        for r in rows
    ]

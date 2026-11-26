import json
import logging
import os
import sqlite3
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from dotenv import load_dotenv
from fastapi import FastAPI
from pydantic import BaseModel

# Settings from .env in the repo root. Variables already set in the environment take precedence.
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

from detector import llm_judge  # noqa: E402
from scanner.render import start_browser, stop_browser  # noqa: E402
from scanner.scan import empty_features, get_detector, scan  # noqa: E402
from scanner.score import decide, score  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("agentguard")

# Each check must answer within this many seconds (the agent client waits 30 s).
CHECK_DEADLINE_S = float(os.environ.get("AGENTGUARD_CHECK_DEADLINE_S") or 20)
_scan_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="scan")

DB_PATH = Path(os.environ.get("AGENTGUARD_DB") or Path(__file__).resolve().parent.parent / "guard.db")

BLOCKLIST = {"scamshop.test", "fakedeals.test"}


class Cart(BaseModel):
    item: str
    price: float


class Policy(BaseModel):
    max_price: float


class CheckRequest(BaseModel):
    user_request: str
    merchant_url: str
    cart: Cart
    policy: Policy
    final_checkout: bool = True  # False for early browsing checks: skips the render unless stage 1 looks risky


class CheckResponse(BaseModel):
    decision: Literal["allow", "step_up", "block"]
    score: int
    reasons: list[str]
    features: dict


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
        log.warning("LLM judge disabled (no GROQ_API_KEY); keyword rule used as fallback")
    log.info("warm-up done in %.1f s", time.perf_counter() - warm_start)
    yield
    stop_browser()


app = FastAPI(title="AgentGuard", lifespan=lifespan)


def domain_of(url: str) -> str:
    # Accept bare domains like "shop.test" as well as full URLs.
    host = urlparse(url if "://" in url else f"//{url}").hostname or ""
    return host.lower().removeprefix("www.")


@app.post("/check", response_model=CheckResponse)
def check(req: CheckRequest) -> CheckResponse:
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
        future = _scan_pool.submit(scan, req.merchant_url, req.cart.item, req.cart.price, req.final_checkout)
        result = future.result(timeout=max(0.0, CHECK_DEADLINE_S - (time.perf_counter() - started)))
    except FutureTimeout:  # fail closed: a timed-out check must never allow
        timed_out = True
        log.warning("check %s TIMED OUT after %.0f s on %s; answering step_up (the scan continues in the "
                    "background)", check_id, CHECK_DEADLINE_S, req.merchant_url)
        result = {"features": empty_features() | {"verification_incomplete": True}, "signals": ["Check timed out."]}
    except Exception:  # fail closed: a scanner crash must never allow
        log.exception("scanner error for %s", req.merchant_url)
        features = empty_features() | {"verification_incomplete": True}
        result = {"features": features, "signals": ["Could not fully verify this store."]}
    features = result["features"]
    points = score(features)
    decision = "block" if hard_reasons else ("step_up" if timed_out else decide(points, features))

    reasons = hard_reasons + result["signals"]
    if not reasons:
        reasons.append("No risk signals found and the price is within your limit.")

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
    return CheckResponse(decision=decision, score=points, reasons=reasons, features=features)


@app.get("/decisions")
def decisions() -> list[dict]:
    with db() as conn:
        rows = conn.execute("SELECT * FROM decisions ORDER BY id DESC").fetchall()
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

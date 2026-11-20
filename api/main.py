import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from fastapi import FastAPI
from pydantic import BaseModel

DB_PATH = Path(__file__).resolve().parent.parent / "guard.db"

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


class CheckResponse(BaseModel):
    decision: Literal["allow", "block"]
    reasons: list[str]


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

app = FastAPI(title="AgentGuard")


def domain_of(url: str) -> str:
    # Accept bare domains like "shop.test" as well as full URLs.
    host = urlparse(url if "://" in url else f"//{url}").hostname or ""
    return host.lower().removeprefix("www.")


@app.post("/check", response_model=CheckResponse)
def check(req: CheckRequest) -> CheckResponse:
    reasons = []
    if req.cart.price > req.policy.max_price:
        reasons.append(
            f"Price {req.cart.price:.2f} is over your limit of {req.policy.max_price:.2f}."
        )
    domain = domain_of(req.merchant_url)
    if domain in BLOCKLIST:
        reasons.append(f"Store '{domain}' is on the blocklist.")

    if reasons:
        decision = "block"
    else:
        decision = "allow"
        reasons.append("Price is within your limit and the store is not blocklisted.")

    with db() as conn:
        conn.execute(
            "INSERT INTO decisions (created_at, request, decision, reasons) VALUES (?, ?, ?, ?)",
            (
                datetime.now(timezone.utc).isoformat(),
                req.model_dump_json(),
                decision,
                json.dumps(reasons),
            ),
        )
    return CheckResponse(decision=decision, reasons=reasons)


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
        }
        for r in rows
    ]

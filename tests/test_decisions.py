"""GET /decisions?limit=: default 50, clamped to 1-500, newest first."""
import pytest
from fastapi.testclient import TestClient

from paybrake.api import main as api_main


@pytest.fixture
def client(monkeypatch, tmp_path):
    """An evidence log with 510 rows (ids 1-510) of its own."""
    monkeypatch.setattr(api_main, "DB_PATH", tmp_path / "decisions.db")
    with api_main.db() as conn:
        conn.execute("CREATE TABLE decisions (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, request TEXT,"
                     " decision TEXT, reasons TEXT, score INTEGER, features TEXT)")
        conn.executemany("INSERT INTO decisions (created_at, request, decision, reasons, score, features)"
                         " VALUES ('2026-12-22', '{}', 'allow', '[]', ?, '{}')", [(i,) for i in range(510)])
    return TestClient(api_main.app)


@pytest.mark.parametrize("query, expected", [
    ("", 50),
    ("?limit=6", 6),
    ("?limit=0", 1),
    ("?limit=-5", 1),
    ("?limit=500", 500),
    ("?limit=10000", 500),
])
def test_limit(client, query, expected):
    resp = client.get("/decisions" + query)
    assert resp.status_code == 200
    assert [r["id"] for r in resp.json()] == list(range(510, 510 - expected, -1))  # newest first

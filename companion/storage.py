"""Local SQLite audit log — every propose/approve/outcome gets a row.
Per the brief's Section 6: record goal, model, proposal, approvals,
result. Stage 2 keeps this to the one table it actually needs; skill
versioning / preference storage (Stage 4) get their own tables when
that stage is built, not speculative columns now.
"""
from __future__ import annotations

import datetime
import json
import sqlite3
from pathlib import Path
from typing import Optional

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "audit_log.sqlite3"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    goal TEXT NOT NULL,
    model TEXT NOT NULL,
    page_url TEXT,
    action_type TEXT,
    proposal_json TEXT,
    status TEXT NOT NULL,
    detail TEXT
);
"""


def connect(db_path: Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute(_SCHEMA)
    conn.commit()
    return conn


def record_proposal(conn: sqlite3.Connection, run_id: str, goal: str, model: str,
                     page_url: Optional[str], action_type: str, proposal: dict) -> None:
    now = datetime.datetime.now(datetime.UTC).isoformat()
    conn.execute(
        "INSERT INTO runs (id, created_at, updated_at, goal, model, page_url, action_type, proposal_json, status, detail) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'proposed', NULL)",
        (run_id, now, now, goal, model, page_url, action_type, json.dumps(proposal)),
    )
    conn.commit()


def update_status(conn: sqlite3.Connection, run_id: str, status: str, detail: str = "") -> bool:
    """Returns False if run_id doesn't exist, so callers can 404 instead
    of silently no-op-ing (e.g. a stale/forged id in /log)."""
    now = datetime.datetime.now(datetime.UTC).isoformat()
    cur = conn.execute(
        "UPDATE runs SET status = ?, detail = ?, updated_at = ? WHERE id = ?",
        (status, detail, now, run_id),
    )
    conn.commit()
    return cur.rowcount > 0


def recent_runs(conn: sqlite3.Connection, limit: int = 20) -> list[dict]:
    cur = conn.execute("SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,))
    return [dict(row) for row in cur.fetchall()]

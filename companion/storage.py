"""Local SQLite audit log — every propose/approve/outcome gets a row.
Per the brief's Section 6: record goal, model, proposal, approvals,
result. Stage 2 kept this to the one table it needed; Stage 3 adds
`file_grants` (explicit folder-access records) and a `file_ref` column
on `runs` so a file-assisted run is audited the same way a page-based
one already is — not a separate, weaker trail.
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

CREATE TABLE IF NOT EXISTS file_grants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL,
    granted_at TEXT NOT NULL,
    revoked_at TEXT
);
"""

# Added after runs/file_grants already existed in deployed dev databases
# (this project's own audit_log.sqlite3 included) — ALTER TABLE ADD
# COLUMN has no IF NOT EXISTS in sqlite, so this is applied idempotently
# by catching the "duplicate column" error instead.
_MIGRATIONS = [
    "ALTER TABLE runs ADD COLUMN file_ref TEXT",
]


def connect(db_path: Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    for migration in _MIGRATIONS:
        try:
            conn.execute(migration)
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc):
                raise
    conn.commit()
    return conn


def record_proposal(conn: sqlite3.Connection, run_id: str, goal: str, model: str,
                     page_url: Optional[str], action_type: str, proposal: dict,
                     file_ref: Optional[str] = None) -> None:
    now = datetime.datetime.now(datetime.UTC).isoformat()
    conn.execute(
        "INSERT INTO runs (id, created_at, updated_at, goal, model, page_url, action_type, proposal_json, status, detail, file_ref) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'proposed', NULL, ?)",
        (run_id, now, now, goal, model, page_url, action_type, json.dumps(proposal), file_ref),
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


# ------------------------------------------------------------ file grants
def add_file_grant(conn: sqlite3.Connection, path: str) -> int:
    now = datetime.datetime.now(datetime.UTC).isoformat()
    cur = conn.execute(
        "INSERT INTO file_grants (path, granted_at, revoked_at) VALUES (?, ?, NULL)",
        (path, now),
    )
    conn.commit()
    return cur.lastrowid


def active_grants(conn: sqlite3.Connection) -> list[dict]:
    cur = conn.execute(
        "SELECT * FROM file_grants WHERE revoked_at IS NULL ORDER BY granted_at DESC"
    )
    return [dict(row) for row in cur.fetchall()]


def get_grant(conn: sqlite3.Connection, grant_id: int) -> Optional[dict]:
    cur = conn.execute(
        "SELECT * FROM file_grants WHERE id = ? AND revoked_at IS NULL", (grant_id,)
    )
    row = cur.fetchone()
    return dict(row) if row else None


def revoke_grant(conn: sqlite3.Connection, grant_id: int) -> bool:
    now = datetime.datetime.now(datetime.UTC).isoformat()
    cur = conn.execute(
        "UPDATE file_grants SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
        (now, grant_id),
    )
    conn.commit()
    return cur.rowcount > 0


# --------------------------------------------------------------- activity
def recent_activity(conn: sqlite3.Connection, limit: int = 30) -> list[dict]:
    """Runs plus folder grant/revoke events, newest first, so the
    side-panel log shows what files were used and when access was
    given or taken away — not just asks."""
    events: list[dict] = []
    for run in recent_runs(conn, limit):
        events.append({
            "kind": "run", "at": run["created_at"], "status": run["status"],
            "action_type": run["action_type"], "goal": run["goal"],
            "file_ref": run.get("file_ref"),
        })
    for row in conn.execute("SELECT * FROM file_grants ORDER BY id DESC LIMIT ?", (limit,)):
        grant = dict(row)
        events.append({"kind": "grant", "at": grant["granted_at"],
                       "grant_id": grant["id"], "path": grant["path"]})
        if grant["revoked_at"]:
            events.append({"kind": "revoke", "at": grant["revoked_at"],
                           "grant_id": grant["id"], "path": grant["path"]})
    events.sort(key=lambda e: e["at"], reverse=True)
    return events[:limit]

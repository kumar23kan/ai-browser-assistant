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

CREATE TABLE IF NOT EXISTS skills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL
);

-- status: draft -> approved -> superseded. Once a version is approved its
-- content columns are never updated (see update_draft); edits make a new
-- draft version that only replaces the approved one when approved itself.
CREATE TABLE IF NOT EXISTS skill_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    skill_id INTEGER NOT NULL,
    version INTEGER NOT NULL,
    status TEXT NOT NULL,
    purpose TEXT NOT NULL,
    trigger_text TEXT NOT NULL,
    goal_template TEXT NOT NULL,
    needs_page INTEGER NOT NULL,
    needs_file INTEGER NOT NULL,
    expected_action_type TEXT,
    checks TEXT NOT NULL,
    created_at TEXT NOT NULL,
    approved_at TEXT,
    UNIQUE (skill_id, version)
);
"""

# Added after runs/file_grants already existed in deployed dev databases
# (this project's own audit_log.sqlite3 included) — ALTER TABLE ADD
# COLUMN has no IF NOT EXISTS in sqlite, so this is applied idempotently
# by catching the "duplicate column" error instead.
_MIGRATIONS = [
    "ALTER TABLE runs ADD COLUMN file_ref TEXT",
    "ALTER TABLE runs ADD COLUMN skill_ref TEXT",
    "ALTER TABLE runs ADD COLUMN provider TEXT",
    "ALTER TABLE runs ADD COLUMN off_machine INTEGER NOT NULL DEFAULT 0",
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
                     file_ref: Optional[str] = None, skill_ref: Optional[str] = None,
                     provider: str = "ollama", off_machine: bool = False) -> None:
    now = datetime.datetime.now(datetime.UTC).isoformat()
    conn.execute(
        "INSERT INTO runs (id, created_at, updated_at, goal, model, page_url, action_type, proposal_json, status, detail, file_ref, skill_ref, provider, off_machine) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'proposed', NULL, ?, ?, ?, ?)",
        (run_id, now, now, goal, model, page_url, action_type, json.dumps(proposal), file_ref, skill_ref,
         provider, int(off_machine)),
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


def get_run(conn: sqlite3.Connection, run_id: str) -> Optional[dict]:
    row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    return dict(row) if row else None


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
            "file_ref": run.get("file_ref"), "skill_ref": run.get("skill_ref"),
            "provider": run.get("provider") or "ollama", "model": run["model"],
            "off_machine": bool(run.get("off_machine")),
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


# ----------------------------------------------------------------- skills
SKILL_FIELDS = ("purpose", "trigger_text", "goal_template", "needs_page",
                "needs_file", "expected_action_type", "checks")


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat()


def create_skill_draft(conn: sqlite3.Connection, name: str, fields: dict) -> tuple[int, int]:
    """Returns (skill_id, version_id). `fields` must already be cleaned
    (skills.clean_fields). Version 1 starts as a draft: nothing is
    replayable until a human approves it."""
    now = _now()
    cur = conn.execute("INSERT INTO skills (name, created_at) VALUES (?, ?)", (name, now))
    skill_id = cur.lastrowid
    vid = _insert_version(conn, skill_id, 1, fields, now)
    conn.commit()
    return skill_id, vid


def _insert_version(conn, skill_id: int, version: int, fields: dict, now: str) -> int:
    cur = conn.execute(
        "INSERT INTO skill_versions (skill_id, version, status, purpose, trigger_text, goal_template, "
        "needs_page, needs_file, expected_action_type, checks, created_at) "
        "VALUES (?, ?, 'draft', ?, ?, ?, ?, ?, ?, ?, ?)",
        (skill_id, version, fields["purpose"], fields["trigger_text"], fields["goal_template"],
         int(fields["needs_page"]), int(fields["needs_file"]), fields["expected_action_type"],
         fields["checks"], now),
    )
    return cur.lastrowid


def get_version(conn: sqlite3.Connection, version_id: int) -> Optional[dict]:
    row = conn.execute(
        "SELECT v.*, s.name FROM skill_versions v JOIN skills s ON s.id = v.skill_id WHERE v.id = ?",
        (version_id,),
    ).fetchone()
    return _version_dict(row)


def _version_dict(row) -> Optional[dict]:
    if row is None:
        return None
    d = dict(row)
    d["needs_page"] = bool(d["needs_page"])
    d["needs_file"] = bool(d["needs_file"])
    return d


def get_approved_version(conn: sqlite3.Connection, version_id: int) -> Optional[dict]:
    """Replay only ever uses the skill's currently approved version —
    never a draft, never a superseded one."""
    v = get_version(conn, version_id)
    return v if v and v["status"] == "approved" else None


def update_draft(conn: sqlite3.Connection, version_id: int, fields: dict,
                 name: Optional[str] = None) -> bool:
    """Only drafts are editable; approved/superseded versions are
    immutable. Returns False for an unknown id or a non-draft version."""
    v = get_version(conn, version_id)
    if v is None or v["status"] != "draft":
        return False
    conn.execute(
        "UPDATE skill_versions SET purpose=?, trigger_text=?, goal_template=?, needs_page=?, "
        "needs_file=?, expected_action_type=?, checks=? WHERE id=? AND status='draft'",
        (fields["purpose"], fields["trigger_text"], fields["goal_template"], int(fields["needs_page"]),
         int(fields["needs_file"]), fields["expected_action_type"], fields["checks"], version_id),
    )
    if name:
        conn.execute("UPDATE skills SET name=? WHERE id=?", (name, v["skill_id"]))
    conn.commit()
    return True


def approve_version(conn: sqlite3.Connection, version_id: int) -> bool:
    v = get_version(conn, version_id)
    if v is None or v["status"] != "draft":
        return False
    conn.execute(
        "UPDATE skill_versions SET status='superseded' WHERE skill_id=? AND status='approved'",
        (v["skill_id"],),
    )
    conn.execute(
        "UPDATE skill_versions SET status='approved', approved_at=? WHERE id=?",
        (_now(), version_id),
    )
    conn.commit()
    return True


def new_draft(conn: sqlite3.Connection, skill_id: int) -> Optional[int]:
    """Copy the latest version into a new draft so it can be edited.
    Returns None if the skill doesn't exist or already has a draft."""
    rows = conn.execute(
        "SELECT * FROM skill_versions WHERE skill_id=? ORDER BY version DESC", (skill_id,)
    ).fetchall()
    if not rows or any(r["status"] == "draft" for r in rows):
        return None
    latest = _version_dict(rows[0])
    vid = _insert_version(conn, skill_id, latest["version"] + 1, latest, _now())
    conn.commit()
    return vid


def discard_draft(conn: sqlite3.Connection, version_id: int) -> bool:
    """Decline a draft. If it was the skill's only version, the skill
    itself goes too, so a declined capture leaves nothing behind."""
    v = get_version(conn, version_id)
    if v is None or v["status"] != "draft":
        return False
    conn.execute("DELETE FROM skill_versions WHERE id=?", (version_id,))
    left = conn.execute("SELECT COUNT(*) FROM skill_versions WHERE skill_id=?", (v["skill_id"],)).fetchone()[0]
    if left == 0:
        conn.execute("DELETE FROM skills WHERE id=?", (v["skill_id"],))
    conn.commit()
    return True


def delete_skill(conn: sqlite3.Connection, skill_id: int) -> bool:
    conn.execute("DELETE FROM skill_versions WHERE skill_id=?", (skill_id,))
    cur = conn.execute("DELETE FROM skills WHERE id=?", (skill_id,))
    conn.commit()
    return cur.rowcount > 0


def skill_versions(conn: sqlite3.Connection, skill_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT v.*, s.name FROM skill_versions v JOIN skills s ON s.id = v.skill_id "
        "WHERE v.skill_id=? ORDER BY v.version DESC", (skill_id,)
    ).fetchall()
    return [_version_dict(r) for r in rows]


def list_skills(conn: sqlite3.Connection) -> list[dict]:
    out = []
    for s in conn.execute("SELECT * FROM skills ORDER BY id DESC").fetchall():
        versions = skill_versions(conn, s["id"])
        out.append({
            "id": s["id"], "name": s["name"],
            "active": next((v for v in versions if v["status"] == "approved"), None),
            "draft": next((v for v in versions if v["status"] == "draft"), None),
            "version_count": len(versions),
        })
    return out


def export_skill(conn: sqlite3.Connection, skill_id: int) -> Optional[dict]:
    versions = skill_versions(conn, skill_id)
    if not versions:
        return None
    return {"name": versions[0]["name"], "versions": [
        {k: v[k] for k in ("version", "status", *SKILL_FIELDS, "created_at", "approved_at")}
        for v in reversed(versions)
    ]}

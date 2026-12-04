"""The one MCP server in this project: a scoped filesystem reader.

Run as a subprocess over stdio by companion/mcp_client.py — never run
standalone against a real session, since its only real argument is
which audit-log database to read grants from.

Deliberately re-checks every grant and every path against the SAME
rules the companion's HTTP layer already enforces (see
companion/app.py's /files endpoints). That duplication is intentional:
this server has no way to tell whether a given client request actually
came through the approval-gated HTTP flow or from a bug/compromise
upstream, so it does not trust the caller — it re-derives "is this
path actually inside a currently-active grant" from the database
itself, every single call. See ARCHITECTURE.md, Threat model #5.

IMPORTANT — this is a *software* access-control boundary, not an OS
sandbox: this process runs with the same filesystem permissions as the
user who started the companion app, same as any other local script
they run. Grants restrict what this tool will *agree* to read, not
what the underlying OS process is capable of reading.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # import storage.py from companion/

import storage  # noqa: E402
from mcp.server.mcpserver import MCPServer  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402

MAX_FILE_CHARS = 20000
MAX_FILES_LISTED = 300
_SKIP_DIR_NAMES = {".git", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache"}

server = MCPServer(name="ai-browser-assistant-filesystem", version="0.1.0")


def _db_path() -> Path:
    if len(sys.argv) > 1:
        return Path(sys.argv[1])
    return storage.DEFAULT_DB_PATH


def _grant_root(grant_id: int) -> Path:
    conn = storage.connect(_db_path())
    try:
        grant = storage.get_grant(conn, grant_id)
    finally:
        conn.close()
    if grant is None:
        raise ToolError(f"No active grant with id {grant_id!r} (revoked, or never existed).")
    return Path(grant["path"]).resolve()


def _resolve_within_grant(grant_root: Path, relative_path: str) -> Path:
    if not relative_path or not relative_path.strip():
        raise ToolError("relative_path is required.")
    if os.path.isabs(relative_path) or relative_path.startswith("~"):
        raise ToolError("relative_path must be relative to the granted folder, not absolute.")
    candidate = (grant_root / relative_path).resolve()
    if candidate != grant_root and grant_root not in candidate.parents:
        raise ToolError("That path resolves outside the granted folder.")
    return candidate


@server.tool()
def list_files(grant_id: int) -> list[str]:
    """Lists text-file paths (relative to the granted folder) available to read_file."""
    root = _grant_root(grant_id)
    results: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIR_NAMES and not d.startswith(".")]
        for name in filenames:
            if len(results) >= MAX_FILES_LISTED:
                return results
            full = Path(dirpath) / name
            results.append(str(full.relative_to(root)))
    return results


@server.tool()
def read_file(grant_id: int, relative_path: str) -> str:
    """Reads one file's text content from within a currently-active grant."""
    root = _grant_root(grant_id)
    target = _resolve_within_grant(root, relative_path)
    if not target.is_file():
        raise ToolError(f"{relative_path!r} is not a file (or doesn't exist) under the granted folder.")
    try:
        text = target.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ToolError(f"{relative_path!r} isn't a UTF-8 text file — cannot read it as text.") from exc
    if len(text) > MAX_FILE_CHARS:
        text = text[:MAX_FILE_CHARS] + "\n...[truncated]"
    return text


if __name__ == "__main__":
    server.run(transport="stdio")

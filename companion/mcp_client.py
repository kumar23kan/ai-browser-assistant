"""Companion acts as the MCP *client*; companion/mcp_server/filesystem_server.py
is the one MCP server (per the brief's Stage 3). Kept to two functions —
list files in a grant, read one file from a grant — because that's the
one tool surface this stage actually needs; a general-purpose MCP tool
registry is a later-stage problem, not a Stage 3 one.

Spawns the server with THIS process's own venv interpreter
(sys.executable), not a bare `python3` — the mcp package only exists in
companion/.venv, and nothing in this project touches the system/shared
Python environment (see the Stage 3 note in ARCHITECTURE.md about why
that distinction matters here).
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import List

from mcp import ClientSession, types
from mcp.client.stdio import StdioServerParameters, stdio_client

import storage

_SERVER_SCRIPT = Path(__file__).resolve().parent / "mcp_server" / "filesystem_server.py"


class MCPError(Exception):
    pass


def _server_params() -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=[str(_SERVER_SCRIPT), str(storage.DEFAULT_DB_PATH)],
    )


async def _call_tool(tool_name: str, arguments: dict) -> types.CallToolResult:
    async with stdio_client(_server_params()) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return await session.call_tool(tool_name, arguments)


def _text_or_raise(result: types.CallToolResult) -> str:
    texts = [block.text for block in result.content if isinstance(block, types.TextContent)]
    joined = "\n".join(texts)
    if result.is_error:
        raise MCPError(joined or "The filesystem MCP server reported an error with no message.")
    return joined


def list_files_via_mcp(grant_id: int) -> List[str]:
    try:
        result = asyncio.run(_call_tool("list_files", {"grant_id": grant_id}))
    except Exception as exc:  # subprocess/transport failures, not just tool-level errors
        raise MCPError(f"Could not reach the filesystem MCP server: {exc}") from exc
    text = _text_or_raise(result)
    # list_files returns a JSON-ish list rendered as text by the SDK's
    # structured_content path when available, else a plain join — parse
    # defensively rather than assuming one shape.
    if result.structured_content and "result" in result.structured_content:
        return list(result.structured_content["result"])
    return [line for line in text.splitlines() if line.strip()]


def read_file_via_mcp(grant_id: int, relative_path: str) -> str:
    try:
        result = asyncio.run(_call_tool("read_file", {"grant_id": grant_id, "relative_path": relative_path}))
    except Exception as exc:
        raise MCPError(f"Could not reach the filesystem MCP server: {exc}") from exc
    return _text_or_raise(result)

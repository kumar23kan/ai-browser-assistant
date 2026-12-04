"""Local companion app — Stage 2 vertical slice.

Run with: python3 companion/app.py
No third-party dependencies (stdlib only), matching the brief's
local-first, least-privilege spirit and this repo's "small, reviewable
stages" build strategy.

Endpoints (all served on 127.0.0.1 only — never 0.0.0.0):
  GET  /health            -> {"status": "ok", "ollama": bool}
  GET  /pair               -> {"token": "..."}   (session token, see below)
  POST /propose            -> build prompt, call Ollama, validate, log, return proposal
  POST /log                -> update a run's final status (executed/rejected/failed)
  GET  /runs                -> recent audit-log rows (debugging / activity view)

Auth: a random token is generated at process start and handed to the
extension via /pair. /propose, /log, and /runs require it in the
`X-Companion-Token` header. This is a soft defense (anyone on this
machine already shares the same trust boundary as the user); the harder
defense is the Origin allow-list below, which blocks ordinary webpages'
JS from talking to this port at all. See ARCHITECTURE.md, Threat model #2.
"""
from __future__ import annotations

import json
import secrets
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from propose import build_prompt, parse_model_response, ProposalError
from providers import OllamaProvider, ProviderError, is_ollama_reachable
import storage

HOST = "127.0.0.1"
PORT = 8765
ALLOWED_ORIGIN_PREFIXES = ("chrome-extension://", "moz-extension://")

SESSION_TOKEN = secrets.token_urlsafe(24)
DB_CONN = storage.connect()
PROVIDER = OllamaProvider()


def _origin_allowed(origin: str | None) -> bool:
    if origin is None:
        return True  # local curl/dev tooling — no browser origin at all
    return origin.startswith(ALLOWED_ORIGIN_PREFIXES)


class Handler(BaseHTTPRequestHandler):
    server_version = "AIBrowserAssistantCompanion/0.1"

    def log_message(self, fmt, *args):  # quieter default logging
        print(f"[companion] {self.address_string()} - {fmt % args}")

    # ---- shared helpers -------------------------------------------------
    def _origin(self) -> str | None:
        return self.headers.get("Origin")

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        origin = self._origin()
        if origin and origin.startswith(ALLOWED_ORIGIN_PREFIXES):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Companion-Token")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length", 0))
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON body: {exc}") from exc

    def _require_token(self) -> bool:
        return self.headers.get("X-Companion-Token") == SESSION_TOKEN

    # ---- routing ----------------------------------------------------------
    def do_OPTIONS(self):
        if not _origin_allowed(self._origin()):
            self.send_response(403)
            self.end_headers()
            return
        self._send_json(204, {})

    def do_GET(self):
        if not _origin_allowed(self._origin()):
            self._send_json(403, {"error": "origin not allowed"})
            return
        if self.path == "/health":
            self._send_json(200, {"status": "ok", "ollama": is_ollama_reachable()})
        elif self.path == "/pair":
            self._send_json(200, {"token": SESSION_TOKEN})
        elif self.path.startswith("/runs"):
            if not self._require_token():
                self._send_json(401, {"error": "missing or invalid X-Companion-Token"})
                return
            self._send_json(200, {"runs": storage.recent_runs(DB_CONN)})
        else:
            self._send_json(404, {"error": "not found"})

    def do_POST(self):
        if not _origin_allowed(self._origin()):
            self._send_json(403, {"error": "origin not allowed"})
            return
        try:
            body = self._read_json_body()
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
            return

        if self.path == "/propose":
            self._handle_propose(body)
        elif self.path == "/log":
            self._handle_log(body)
        else:
            self._send_json(404, {"error": "not found"})

    # ---- handlers -----------------------------------------------------
    def _handle_propose(self, body: dict) -> None:
        if not self._require_token():
            self._send_json(401, {"error": "missing or invalid X-Companion-Token"})
            return

        goal = (body.get("goal") or "").strip()
        page_url = body.get("page_url") or None
        page_text = body.get("page_text") or ""
        if not goal:
            self._send_json(400, {"error": "goal is required"})
            return

        prompt = build_prompt(goal=goal, page_url=page_url or "", page_text=page_text)
        try:
            raw = PROVIDER.generate(prompt)
            proposal = parse_model_response(raw)
        except (ProviderError, ProposalError) as exc:
            self._send_json(502, {"error": str(exc)})
            return

        storage.record_proposal(
            DB_CONN, proposal.id, goal, PROVIDER.model, page_url,
            proposal.action_type,
            {"text": proposal.text, "reasoning": proposal.reasoning, "field_hint": proposal.field_hint},
        )
        self._send_json(200, {
            "id": proposal.id,
            "action_type": proposal.action_type,
            "text": proposal.text,
            "field_hint": proposal.field_hint,
            "reasoning": proposal.reasoning,
        })

    def _handle_log(self, body: dict) -> None:
        if not self._require_token():
            self._send_json(401, {"error": "missing or invalid X-Companion-Token"})
            return

        run_id = body.get("id")
        status = body.get("status")
        detail = body.get("detail", "")
        if not run_id or status not in {"executed", "rejected", "failed"}:
            self._send_json(400, {"error": "id and a valid status (executed/rejected/failed) are required"})
            return

        if not storage.update_status(DB_CONN, run_id, status, detail):
            self._send_json(404, {"error": f"no run with id {run_id!r}"})
            return
        self._send_json(200, {"ok": True})


def main() -> None:
    # Single-threaded deliberately: DB_CONN is one sqlite3.Connection
    # shared across requests, and sqlite3 connections can't cross
    # threads. One user driving one side panel never has two requests
    # in flight at once, so this isn't a real limitation here — if that
    # ever changes, open a connection per request instead of adding
    # threading back blind.
    server = HTTPServer((HOST, PORT), Handler)
    print(f"AI Browser Assistant companion listening on http://{HOST}:{PORT}")
    print(f"Session token (also available at GET /pair): {SESSION_TOKEN}")
    print(f"Audit log: {storage.DEFAULT_DB_PATH}")
    if not is_ollama_reachable():
        print("WARNING: Ollama not reachable at http://localhost:11434 — start it with `ollama serve`.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
        server.shutdown()


if __name__ == "__main__":
    main()

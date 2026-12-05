"""Local companion app — Stage 2 (page-based) + Stage 3 (files + MCP).

Run with: companion/.venv/bin/python companion/app.py  (see README for
venv setup) — Stage 2's own endpoints need nothing beyond the stdlib
and still work if run with a bare `python3`, but the /files endpoints
below need the `mcp` package, which only lives in companion/.venv (see
ARCHITECTURE.md's Stage 3 note on why that dependency is isolated
there instead of installed system-wide).

Endpoints (all served on 127.0.0.1 only — never 0.0.0.0):
  GET  /health                       -> {"status": "ok", "ollama": bool}
  GET  /pair                         -> {"token": "..."}   (session token, see below)
  POST /propose                      -> build prompt, call the model, validate, log, return proposal
                                        ("provider" other than ollama needs a confirmed "preview_id")
  GET  /providers                    -> available providers, whether each is configured / leaves this machine
  POST /propose/preview              -> Stage 5: exact prompt that WOULD be sent to a cloud provider; sends nothing
  POST /log                          -> update a run's final status (executed/rejected/failed)
  GET  /runs                         -> recent audit-log rows (debugging)
  GET  /activity                     -> runs + folder grant/revoke events (side-panel log)
  POST /files/grant                  -> opens a native folder picker; grants that folder if one is chosen
  GET  /files/grants                 -> list currently active grants
  POST /files/grants/revoke          -> body {"id": N} -> revoke a grant
  GET  /files/grants/<id>/files      -> list readable files under that grant (via the MCP server)
  GET  /skills                       -> saved skills with their active (approved) version and any open draft
  GET  /skills/<id>/export           -> a skill and all its versions as JSON
  POST /skills/capture               -> {"run_id"} -> new DRAFT skill seeded from that run (not replayable yet)
  POST /skills/import                -> {"json": "<pasted text>"} -> new DRAFT skill(s); never approved automatically
  POST /skills/update                -> {"version_id", "name"?, ...fields} -> edit a draft
  POST /skills/approve               -> {"version_id"} -> draft becomes the active, immutable version
  POST /skills/new-draft             -> {"skill_id"} -> copy latest version into an editable draft
  POST /skills/discard               -> {"version_id"} -> drop a draft
  POST /skills/delete                -> {"skill_id"}
  POST /skills/suggest               -> {"goal"} -> approved skills matching the typed goal
  (POST /propose also accepts "skill_version_id" to replay an approved skill — same validator, same approval clicks)

Auth: a random token is generated at process start and handed to the
extension via /pair. Every endpoint below /pair requires it in the
`X-Companion-Token` header. This is a soft defense (anyone on this
machine already shares the same trust boundary as the user); the harder
defense is the Origin allow-list below, which blocks ordinary webpages'
JS from talking to this port at all. See ARCHITECTURE.md, Threat model #2.
"""
from __future__ import annotations

import json
import re
import secrets
import sqlite3
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from propose import build_prompt, parse_model_response, ProposalError, RESPONSE_SCHEMA
from providers import ProviderError, build_registry, is_configured, load_secrets_file, is_ollama_reachable, provider_status
import egress
import skills
import storage

try:
    import file_dialog
    import mcp_client
    FILES_AVAILABLE = True
    _FILES_UNAVAILABLE_REASON = ""
except ImportError as _exc:
    file_dialog = None
    mcp_client = None
    FILES_AVAILABLE = False
    _FILES_UNAVAILABLE_REASON = (
        f"File features need the companion's venv (see README): {_exc}"
    )

HOST = "127.0.0.1"
PORT = 8765
ALLOWED_ORIGIN_PREFIXES = ("chrome-extension://", "moz-extension://")
GRANT_FILES_RE = re.compile(r"^/files/grants/(\d+)/files$")
SKILL_EXPORT_RE = re.compile(r"^/skills/(\d+)/export$")

SESSION_TOKEN = secrets.token_urlsafe(24)
DB_CONN = storage.connect()
REGISTRY = build_registry()
PREVIEWS = egress.PreviewStore()


def _wants_cloud(body: dict) -> bool:
    name = body.get("provider") or "ollama"
    provider = REGISTRY.get(name) if isinstance(name, str) else None
    return provider is not None and provider.is_cloud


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
            self._send_json(200, {"status": "ok", "ollama": is_ollama_reachable(REGISTRY["ollama"].tags_url)})
        elif self.path == "/pair":
            self._send_json(200, {"token": SESSION_TOKEN})
        elif self.path == "/providers":
            if not self._require_token():
                self._send_json(401, {"error": "missing or invalid X-Companion-Token"})
                return
            self._handle_providers()
        elif self.path.startswith("/runs"):
            if not self._require_token():
                self._send_json(401, {"error": "missing or invalid X-Companion-Token"})
                return
            self._send_json(200, {"runs": storage.recent_runs(DB_CONN)})
        elif self.path == "/activity":
            if not self._require_token():
                self._send_json(401, {"error": "missing or invalid X-Companion-Token"})
                return
            self._send_json(200, {"events": storage.recent_activity(DB_CONN)})
        elif self.path == "/files/grants":
            if not self._require_token():
                self._send_json(401, {"error": "missing or invalid X-Companion-Token"})
                return
            self._send_json(200, {"grants": storage.active_grants(DB_CONN)})
        elif self.path == "/skills":
            if not self._require_token():
                self._send_json(401, {"error": "missing or invalid X-Companion-Token"})
                return
            self._send_json(200, {"skills": storage.list_skills(DB_CONN)})
        elif SKILL_EXPORT_RE.match(self.path):
            if not self._require_token():
                self._send_json(401, {"error": "missing or invalid X-Companion-Token"})
                return
            exported = storage.export_skill(DB_CONN, int(SKILL_EXPORT_RE.match(self.path).group(1)))
            if exported is None:
                self._send_json(404, {"error": "no such skill"})
            else:
                self._send_json(200, exported)
        elif GRANT_FILES_RE.match(self.path):
            if not self._require_token():
                self._send_json(401, {"error": "missing or invalid X-Companion-Token"})
                return
            self._handle_list_grant_files(int(GRANT_FILES_RE.match(self.path).group(1)))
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
        elif self.path == "/propose/preview":
            self._handle_preview(body)
        elif self.path == "/log":
            self._handle_log(body)
        elif self.path == "/files/grant":
            self._handle_grant_folder()
        elif self.path == "/files/grants/revoke":
            self._handle_revoke_grant(body)
        elif self.path.startswith("/skills/"):
            self._handle_skills_post(self.path, body)
        else:
            self._send_json(404, {"error": "not found"})

    # ---- handlers -----------------------------------------------------
    def _build_context(self, body: dict, *, include_file: bool = True):
        """Shared by /propose and /propose/preview. Resolves skill replay,
        reads the selected file (only if include_file) and builds the
        prompt. On a bad request it sends the error response itself and
        returns None."""
        goal = (body.get("goal") or "").strip()
        page_url = body.get("page_url") or None
        page_text = body.get("page_text") or ""
        file_grant_id = body.get("file_grant_id")
        file_relative_path = body.get("file_relative_path")
        wants_file = file_grant_id is not None and bool(file_relative_path)
        sends_file = wants_file and include_file

        # Replay: the saved goal template replaces whatever goal the client
        # sent, and only an *approved* version is accepted — never a draft.
        skill = None
        if body.get("skill_version_id") is not None:
            skill = storage.get_approved_version(DB_CONN, body["skill_version_id"]) \
                if isinstance(body["skill_version_id"], int) else None
            if skill is None:
                self._send_json(400, {"error": "no approved skill version with that id"})
                return None
            problem = skills.check_replay_inputs(skill, page_text, sends_file)
            if problem:
                if wants_file and not include_file:
                    problem += " (This skill needs the file's contents, which are not included in this cloud send.)"
                self._send_json(400, {"error": problem})
                return None
            goal = skill["goal_template"]
        if not goal:
            self._send_json(400, {"error": "goal is required"})
            return None

        file_text = None
        file_ref = None
        if sends_file:
            if not self._require_files_available():
                return None
            try:
                file_grant_id = int(file_grant_id)
            except (TypeError, ValueError):
                self._send_json(400, {"error": "file_grant_id must be an integer"})
                return None
            if storage.get_grant(DB_CONN, file_grant_id) is None:
                self._send_json(400, {"error": f"no active grant with id {file_grant_id}"})
                return None
            try:
                file_text = mcp_client.read_file_via_mcp(file_grant_id, file_relative_path)
            except mcp_client.MCPError as exc:
                self._send_json(502, {"error": f"Could not read the selected file: {exc}"})
                return None
            file_ref = f"{file_grant_id}:{file_relative_path}"

        prompt = build_prompt(
            goal=goal, page_url=page_url or "", page_text=page_text,
            file_label=file_relative_path if sends_file else None, file_text=file_text,
        )
        return {
            "goal": goal, "page_url": page_url, "prompt": prompt, "skill": skill,
            "skill_ref": f"{skill['skill_id']}:v{skill['version']}" if skill else None,
            "file_ref": file_ref, "file_name": file_relative_path if wants_file else None,
            "file_included": bool(file_text is not None), "page_chars": len(page_text),
        }

    def _pick_provider(self, body: dict, *, cloud: bool):
        name = body.get("provider") or "ollama"
        provider = REGISTRY.get(name) if isinstance(name, str) else None
        if provider is None:
            self._send_json(400, {"error": f"unknown provider {name!r}"})
            return None
        if cloud and not provider.is_cloud:
            self._send_json(400, {"error": f"{name!r} stays on this machine; no preview is needed — send it directly."})
            return None
        if not cloud and provider.is_cloud:
            self._send_json(403, {"error": f"{name!r} sends data off this machine: request a preview first, then confirm it."})
            return None
        if not is_configured(provider):
            self._send_json(400, {"error": f"{name!r} has no API key configured (see README, 'External providers')."})
            return None
        return provider

    def _handle_providers(self) -> None:
        self._send_json(200, {"providers": provider_status(REGISTRY), "default": "ollama"})

    def _handle_preview(self, body: dict) -> None:
        if not self._require_token():
            self._send_json(401, {"error": "missing or invalid X-Companion-Token"})
            return
        provider = self._pick_provider(body, cloud=True)
        if provider is None:
            return
        include_file = body.get("include_file_content") is True  # opt-in only
        ctx = self._build_context(body, include_file=include_file)
        if ctx is None:
            return
        prompt = ctx["prompt"]
        if len(prompt) > egress.MAX_CLOUD_PROMPT_CHARS:
            self._send_json(400, {"error": f"Prompt is {len(prompt)} characters; the cloud limit is {egress.MAX_CLOUD_PROMPT_CHARS}."})
            return
        warnings = [f"Possible {label} found in the text to be sent." for label in egress.scan_for_secrets(prompt)]
        preview = PREVIEWS.create(provider.name, prompt, {
            "goal": ctx["goal"], "page_url": ctx["page_url"], "skill_ref": ctx["skill_ref"],
            "skill_version_id": ctx["skill"]["id"] if ctx["skill"] else None,
            "file_ref": ctx["file_ref"], "warnings": warnings,
        })
        self._send_json(200, {
            "preview_id": preview.id, "provider": provider.name, "model": provider.model,
            "destination": provider.destination, "prompt": prompt, "chars": len(prompt),
            "sources": {
                "page_url": ctx["page_url"], "page_chars": ctx["page_chars"],
                "file": ctx["file_name"], "file_included": ctx["file_included"],
            },
            "warnings": warnings, "expires_in": egress.PREVIEW_TTL_SECONDS,
        })

    def _handle_propose(self, body: dict) -> None:
        if not self._require_token():
            self._send_json(401, {"error": "missing or invalid X-Companion-Token"})
            return

        if _wants_cloud(body):
            self._handle_cloud_propose(body)
            return
        provider = self._pick_provider(body, cloud=False)
        if provider is None:
            return
        ctx = self._build_context(body)
        if ctx is None:
            return
        try:
            raw = provider.generate(ctx["prompt"], schema=RESPONSE_SCHEMA)
            proposal = parse_model_response(raw)
        except (ProviderError, ProposalError) as exc:
            self._send_json(502, {"error": str(exc)})
            return
        self._finish_proposal(provider, ctx["goal"], ctx["page_url"], ctx["file_ref"], ctx["skill"],
                              ctx["skill_ref"], proposal)

    def _handle_cloud_propose(self, body: dict) -> None:
        """Sends exactly the prompt the user previewed — never rebuilt."""
        name = body.get("provider")
        provider = REGISTRY.get(name) if isinstance(name, str) else None
        if provider is None or not provider.is_cloud:
            self._send_json(400, {"error": f"unknown cloud provider {name!r}"})
            return
        if not is_configured(provider):
            self._send_json(400, {"error": f"{name!r} has no API key configured (see README, 'External providers')."})
            return
        preview = PREVIEWS.peek(body.get("preview_id"), provider.name)
        if preview is None:
            self._send_json(409, {"error": "Preview missing, expired, already used, or for a different provider — preview again."})
            return
        if preview.context["warnings"] and body.get("acknowledge_warnings") is not True:
            self._send_json(409, {"error": "The preview has warnings; acknowledge them to send."})
            return
        PREVIEWS.take(preview.id, provider.name)  # single use from here on
        ctx = preview.context
        skill = None
        if ctx["skill_version_id"] is not None:
            skill = storage.get_approved_version(DB_CONN, ctx["skill_version_id"])
            if skill is None:
                self._send_json(409, {"error": "That skill version is no longer approved — preview again."})
                return
        try:
            raw = provider.generate(preview.prompt, schema=RESPONSE_SCHEMA)
        except ProviderError as exc:
            self._record_failed_send(provider, ctx, f"Provider error: {exc}")
            self._send_json(502, {"error": str(exc)})
            return
        try:
            proposal = parse_model_response(raw)
        except ProposalError as exc:
            self._record_failed_send(provider, ctx, f"Invalid model response: {exc}")
            self._send_json(502, {"error": str(exc)})
            return
        self._finish_proposal(provider, ctx["goal"], ctx["page_url"], ctx["file_ref"], skill,
                              ctx["skill_ref"], proposal)

    def _record_failed_send(self, provider, ctx: dict, detail: str) -> None:
        """A cloud request was transmitted even if it failed, so it gets an
        audit row: the log must show every off-machine send."""
        run_id = secrets.token_hex(8)
        storage.record_proposal(
            DB_CONN, run_id, ctx["goal"], provider.model, ctx["page_url"], "none", {},
            file_ref=ctx["file_ref"], skill_ref=ctx["skill_ref"],
            provider=provider.name, off_machine=True)
        storage.update_status(DB_CONN, run_id, "failed", detail)

    def _finish_proposal(self, provider, goal, page_url, file_ref, skill, skill_ref, proposal) -> None:
        storage.record_proposal(
            DB_CONN, proposal.id, goal, provider.model, page_url,
            proposal.action_type,
            {"text": proposal.text, "reasoning": proposal.reasoning, "field_hint": proposal.field_hint},
            file_ref=file_ref, skill_ref=skill_ref,
            provider=provider.name, off_machine=provider.is_remote,
        )
        if skill is not None:
            problem = skills.check_expected_action(skill, proposal.action_type)
            if problem:
                storage.update_status(DB_CONN, proposal.id, "failed", problem)
                self._send_json(422, {"error": problem})
                return
        self._send_json(200, {
            "id": proposal.id,
            "action_type": proposal.action_type,
            "text": proposal.text,
            "field_hint": proposal.field_hint,
            "reasoning": proposal.reasoning,
            "provider": provider.name,
            "off_machine": provider.is_remote,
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

    # ---- Stage 4: skills ---------------------------------------------------
    def _handle_skills_post(self, path: str, body: dict) -> None:
        if not self._require_token():
            self._send_json(401, {"error": "missing or invalid X-Companion-Token"})
            return
        try:
            if path == "/skills/capture":
                run = storage.get_run(DB_CONN, body.get("run_id") or "")
                if run is None:
                    self._send_json(404, {"error": "no such run"})
                    return
                name, fields = skills.draft_from_run(run)
                skill_id, version_id = storage.create_skill_draft(DB_CONN, name, fields)
                self._send_json(200, {"skill_id": skill_id, "version_id": version_id})
            elif path == "/skills/import":
                text = body.get("json")
                if not isinstance(text, str) or not text.strip() or len(text) > skills.MAX_IMPORT_CHARS:
                    raise ValueError(f"paste the skill JSON (max {skills.MAX_IMPORT_CHARS} characters)")
                try:
                    parsed = skills.parse_import(json.loads(text))
                except json.JSONDecodeError as exc:
                    raise ValueError(f"not valid JSON: {exc}")
                created = []
                for name, fields in parsed:
                    skill_id, version_id = storage.create_skill_draft(DB_CONN, name, fields)
                    created.append({"skill_id": skill_id, "version_id": version_id, "name": name})
                self._send_json(200, {"created": created})
            elif path == "/skills/update":
                fields = skills.clean_fields(body)
                name = skills.clean_name(body["name"]) if body.get("name") else None
                ok = storage.update_draft(DB_CONN, body.get("version_id"), fields, name)
                self._send_skill_result(ok, "only an existing draft can be edited")
            elif path == "/skills/approve":
                self._send_skill_result(storage.approve_version(DB_CONN, body.get("version_id")),
                                        "only an existing draft can be approved")
            elif path == "/skills/discard":
                self._send_skill_result(storage.discard_draft(DB_CONN, body.get("version_id")),
                                        "only an existing draft can be discarded")
            elif path == "/skills/new-draft":
                vid = storage.new_draft(DB_CONN, body.get("skill_id"))
                if vid is None:
                    self._send_json(409, {"error": "skill not found or it already has an open draft"})
                else:
                    self._send_json(200, {"version_id": vid})
            elif path == "/skills/delete":
                self._send_skill_result(storage.delete_skill(DB_CONN, body.get("skill_id")), "no such skill")
            elif path == "/skills/suggest":
                approved = [sk["active"] for sk in storage.list_skills(DB_CONN) if sk["active"]]
                matches = skills.suggest(str(body.get("goal") or ""), approved)
                self._send_json(200, {"suggestions": [
                    {"version_id": v["id"], "name": v["name"], "purpose": v["purpose"]} for v in matches]})
            else:
                self._send_json(404, {"error": "not found"})
        except (ValueError, TypeError, sqlite3.InterfaceError) as exc:
            self._send_json(400, {"error": f"bad request: {exc}"})

    def _send_skill_result(self, ok: bool, failure: str) -> None:
        if ok:
            self._send_json(200, {"ok": True})
        else:
            self._send_json(409, {"error": failure})

    # ---- Stage 3: file grants + MCP ------------------------------------
    def _require_files_available(self) -> bool:
        if not FILES_AVAILABLE:
            self._send_json(503, {"error": _FILES_UNAVAILABLE_REASON})
            return False
        return True

    def _handle_grant_folder(self) -> None:
        if not self._require_token():
            self._send_json(401, {"error": "missing or invalid X-Companion-Token"})
            return
        if not self._require_files_available():
            return

        chosen_path = file_dialog.pick_folder()  # blocks on the native dialog — fine, single-threaded server
        if chosen_path is None:
            self._send_json(200, {"granted": False})
            return
        grant_id = storage.add_file_grant(DB_CONN, chosen_path)
        self._send_json(200, {"granted": True, "id": grant_id, "path": chosen_path})

    def _handle_revoke_grant(self, body: dict) -> None:
        if not self._require_token():
            self._send_json(401, {"error": "missing or invalid X-Companion-Token"})
            return
        grant_id = body.get("id")
        if not isinstance(grant_id, int):
            self._send_json(400, {"error": "id (integer) is required"})
            return
        if not storage.revoke_grant(DB_CONN, grant_id):
            self._send_json(404, {"error": f"no active grant with id {grant_id}"})
            return
        self._send_json(200, {"ok": True})

    def _handle_list_grant_files(self, grant_id: int) -> None:
        if not self._require_files_available():
            return
        if storage.get_grant(DB_CONN, grant_id) is None:
            self._send_json(404, {"error": f"no active grant with id {grant_id}"})
            return
        try:
            files = mcp_client.list_files_via_mcp(grant_id)
        except mcp_client.MCPError as exc:
            self._send_json(502, {"error": str(exc)})
            return
        self._send_json(200, {"files": files})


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
    _, secrets_warning = load_secrets_file()
    if secrets_warning:
        print(f"WARNING: {secrets_warning}")
    ollama = REGISTRY["ollama"]
    if ollama.config_warning:
        print(f"WARNING: {ollama.config_warning}")
    if ollama.is_remote:
        print(f"NOTE: Ollama is on trusted host {ollama.destination} — prompts leave this machine "
              "(unencrypted HTTP unless you front it with TLS) and are logged as off-machine.")
    if not is_ollama_reachable(ollama.tags_url):
        print(f"WARNING: Ollama not reachable at {ollama.base_url} — start it with `ollama serve`.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
        server.shutdown()


if __name__ == "__main__":
    main()

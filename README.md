# AI Browser Assistant — Stages 1-5

Local-first browser assistant: a side-panel chat reads the current page
only when you click a button, asks a local Ollama model, and only
writes into a field after you click into it yourself and press
Approve. Stage 3 adds reading local files — but only from folders you
explicitly allow through a real OS folder picker, never from a typed
path. See `AI_BROWSER_ASSISTANT_BUILD_BRIEF.md` for the full original
brief and `ARCHITECTURE.md` for what's actually built here, why
localhost HTTP was chosen over Native Messaging, the MCP/file-grant
design, and the full threat model. Stage 4 adds reviewable, versioned
skills (saved recipes for repeated asks). Stage 5 adds optional external
providers (Claude, any OpenAI-compatible API) behind a preview-and-confirm
step; local Ollama stays the default. Speech (Stage 6) is not built; see the
go/no-go checkpoint at the end of `ARCHITECTURE.md`.

## Requirements

- Python 3.10+
- [Ollama](https://ollama.com) running locally with a model pulled,
  e.g. `ollama pull qwen2.5:3b` (the default this project uses)
- Chrome, or another Chromium-based browser with Manifest V3 side
  panel support
- Python's `tkinter` (for the Stage 3 native folder picker) — usually
  already present; on Debian/Ubuntu, `sudo apt install python3-tk` if
  `python3 -c "import tkinter"` fails

## Run it

1. Start Ollama if it isn't already running: `ollama serve`
2. Set up the companion's isolated environment **once** (Stage 3 needs
   the `mcp` package — installed into its own venv, never the system
   Python; see the Stage 3 note in `ARCHITECTURE.md` for why that
   isolation matters):
   ```
   cd companion
   python3 -m venv .venv
   ./.venv/bin/pip install -r requirements.txt
   ```
3. Start the companion app (via that venv, so Stage 3's file features
   work — Stage 2's own endpoints alone would also run on a bare
   `python3 app.py` with zero dependencies):
   ```
   ./.venv/bin/python app.py
   ```
   It prints the port (`127.0.0.1:8765`) and where the audit log lives
   (`companion/audit_log.sqlite3`).
4. Load the extension: open `chrome://extensions`, enable Developer
   mode, "Load unpacked", select the `extension/` folder.
5. Click the extension's toolbar icon to open the side panel on any
   tab. The "Companion" pill should turn green once it can reach the
   app from step 3.

## Try it

- Open any page with some text, click **Read current page** — the
  preview box shows exactly what would be sent if you ask anything
  (nothing is sent yet at this point).
- Type a goal like `summarize this page` and click **Ask**. The model
  answers with a draft you can copy.
- Click into a text field somewhere (a search box, an email draft,
  etc.), type a goal like `draft a short polite reply saying I'll be
  there`, click **Ask**, then click **Fill focused field** — only now
  does anything get written, into the field you picked, never
  anything else.
- Click **Allow a folder…** to grant a folder via a real OS dialog
  (nothing is readable until you pick one here), then pick a file from
  the **Include a file** dropdown that appears — its content gets
  fenced into the prompt the same way page text is, only when you
  click Ask. **Revoke** removes a grant immediately.
- After an Ask, click **Save as skill…** to create a *draft* skill,
  review/edit it in the Skills section, and **Approve** it. Approved
  skills show a **Run** button (also offered as a suggestion when your
  typed goal matches its trigger words). Running a skill goes through the
  same validator and the same Copy/Fill approval clicks as any ask.
  **Edit…** makes a new draft version — the approved one stays active
  until you approve the new one. **Export** copies the skill's full
  version history as JSON; **Delete** removes it.
- **Import skill…** pastes skill JSON written elsewhere (e.g. drafted by a
  free cloud chat, which costs nothing here) as a *draft* to review and
  approve; see `SKILL_AUTHORING.md`. Runs then use only local Ollama.
- After any ask (or if Ollama fails), **Retry with cloud…** appears if a
  provider key is configured. It shows the exact prompt, destination and
  size first; nothing is sent until you click **Send**. File contents are
  excluded unless you tick the box for that send.
- Click **Show recent activity** to see the local audit log (every
  propose/approve/reject and every file grant, timestamped, nothing
  sent off this machine).

## External providers (optional)

Off by default; the extension never sees keys. Copy the example file and
fill in only what you use:

```
cp companion/secrets.env.example companion/secrets.env
chmod 600 companion/secrets.env      # the companion warns if it is wider
```

| Variable | Purpose |
|---|---|
| `ANTHROPIC_API_KEY` | enables the `claude` provider (`ANTHROPIC_MODEL` optional) |
| `OPENAI_COMPAT_API_KEY`, `OPENAI_COMPAT_BASE_URL`, `OPENAI_COMPAT_MODEL` | any `/chat/completions` server (OpenAI, Gemini's compatible endpoint, LM Studio…) |
| `OLLAMA_MODEL`, `OLLAMA_TIMEOUT_SECONDS` | local model name and request timeout |
| `OLLAMA_BASE_URL`, `TRUSTED_LOCAL_HOSTS` | run Ollama on a LAN GPU server you own (see below) |

Real environment variables override the file. Restart the companion after
changing keys. A loopback `OPENAI_COMPAT_BASE_URL` (e.g. LM Studio) is
treated as local: no preview, key optional.

**Trusted LAN host:** set `OLLAMA_BASE_URL=http://<host>:11434` and put that
exact host/IP in `TRUSTED_LOCAL_HOSTS` (comma-separated; no wildcards or
ranges). It then behaves like local Ollama — no preview, no key — but is
honest about it: the prompt *does* leave this machine, over unencrypted HTTP,
so the activity log marks it off-machine and the companion prints a notice at
startup. An untrusted remote `OLLAMA_BASE_URL` is ignored (with a warning) and
localhost is used instead. Only list hosts and networks you control.

**Structured output:** local Ollama requests are constrained to the
proposal JSON schema, so small models stop returning malformed or
off-whitelist responses. This is a reliability aid only; the strict validator
still checks every response.

**Privacy behavior:** nothing goes to a cloud provider unless you click
*Retry with cloud…* → review the preview → *Send*; no automatic fallback.
The preview is the exact text sent (page text, goal, and file contents only
if you opted in), capped at 20,000 characters, scanned for key-like strings.
Every off-machine request, including failed ones, is marked in the activity
log. The provider's own retention policy applies to whatever you send.

**Adding a provider:** see the Stage 5 section of `ARCHITECTURE.md`.

## Tests

```
python3 -m pytest tests/ -q
```
No venv needed for the test suite itself — it covers prompt
construction (page *and file* content are fenced as data, not
instructions), the action-type validator (rejects anything outside
`{"answer", "draft_fill"}` — verified live against a real
prompt-injection attempt), the audit-log read/write/status-transition
logic, file-grant add/list/revoke, and the skill lifecycle (draft → approve →
immutable → new draft → supersede, discard, export, replay checks,
suggestions), the cloud providers (against a local stub HTTP server, no real
API calls) and the preview/egress gate. The MCP server/client pair
(`companion/mcp_server/`, `companion/mcp_client.py`) was validated
live rather than with unit tests — see the Stage 3 section of
`ARCHITECTURE.md` for the specific attacks (path traversal, absolute
paths, symlink escape, revoked grants) that were actually run against
the real running server.

## Project layout

```
ARCHITECTURE.md             Stages 1-5: boundary, data flow, permissions, threat model
companion/
  app.py                     HTTP server — the only network entry point
  providers.py                ModelProvider interface; Ollama, Claude, OpenAI-compatible + registry
  egress.py                   Stage 5: single-use cloud previews, secret scan, size cap
  propose.py                  prompt building + strict response validation (page + file)
  storage.py                  SQLite: audit log + file grants + skills/versions
  skills.py                   pure skill logic: validation, draft seeding, replay checks, suggestions
  file_dialog.py               native OS folder picker (Stage 3)
  mcp_client.py                companion acts as the MCP client (Stage 3)
  mcp_server/filesystem_server.py   the one MCP server: scoped list_files/read_file (Stage 3)
  requirements.txt             Stage 3's one dependency (mcp) — install into companion/.venv
extension/
  manifest.json                least-privilege permissions (activeTab, scripting, sidePanel)
  background.js                 opens the side panel on toolbar click, nothing else
  sidepanel.html/js             the whole UI + page-read + field-fill + file-grant logic
tests/                         pytest, no live Ollama/mcp needed
```

## Known limits (by design, for this stage)

- Single-threaded companion server: fine for one person driving one
  side panel; see the comment in `app.py` before changing this.
- File grants are a software policy inside the companion app, not an
  OS sandbox — the companion process already has the user's own
  filesystem permissions. See the "Honesty check" in `ARCHITECTURE.md`'s
  Stage 3 section.
- A skill is one templated ask, not a multi-step macro; its only
  success check is the expected action type (no semantic check of the
  answer). No automatic cloud fallback (by design), no speech input —
  Stage 6 of the original brief, not started.
- Cloud providers were tested against a local stub and unit tests, not the
  real Anthropic/OpenAI APIs. Keys live in a permission-protected plain
  file, not an OS keychain. The secret scan is a heuristic.
- The companion's session token is a soft defense, not a security
  boundary against another process run by the same user — see Threat
  model #2 in `ARCHITECTURE.md`.

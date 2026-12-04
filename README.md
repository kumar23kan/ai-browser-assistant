# AI Browser Assistant — Stage 2 vertical slice

Local-first browser assistant: a side-panel chat reads the current page
only when you click a button, asks a local Ollama model, and only
writes into a field after you click into it yourself and press
Approve. See `AI_BROWSER_ASSISTANT_BUILD_BRIEF.md` for the full
original brief and `ARCHITECTURE.md` for what's actually built here,
why localhost HTTP was chosen over Native Messaging, and the threat
model. This is Stage 1 + Stage 2 only — file access, MCP, skills, and
cloud providers (Stages 3-6) are deliberately not built yet; see the
go/no-go checkpoint at the end of `ARCHITECTURE.md`.

## Requirements

- Python 3.10+ (stdlib only — no `pip install` needed to run it)
- [Ollama](https://ollama.com) running locally with a model pulled,
  e.g. `ollama pull qwen2.5:3b` (the default this project uses)
- Chrome, or another Chromium-based browser with Manifest V3 side
  panel support

## Run it

1. Start Ollama if it isn't already running: `ollama serve`
2. Start the companion app:
   ```
   cd companion
   python3 app.py
   ```
   It prints the port (`127.0.0.1:8765`) and where the audit log lives
   (`companion/audit_log.sqlite3`).
3. Load the extension: open `chrome://extensions`, enable Developer
   mode, "Load unpacked", select the `extension/` folder.
4. Click the extension's toolbar icon to open the side panel on any
   tab. The "Companion" pill should turn green once it can reach the
   app from step 2.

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
- Click **Show recent activity** to see the local audit log (every
  propose/approve/reject, timestamped, nothing sent off this machine).

## Tests

```
python3 -m pytest tests/ -q
```
Covers prompt construction (page content is fenced as data, not
instructions), the action-type validator (rejects anything outside
`{"answer", "draft_fill"}` — this is what stops a hostile page from
getting an arbitrary action approved, verified live against a real
prompt-injection attempt during development), and the audit-log
read/write/status-transition logic.

## Project layout

```
ARCHITECTURE.md          Stage 1: boundary, data flow, permissions, threat model
companion/
  app.py                  HTTP server (stdlib only) — the only network entry point
  providers.py            ModelProvider interface; OllamaProvider implements it
  propose.py              prompt building + strict response validation
  storage.py              SQLite audit log
extension/
  manifest.json           least-privilege permissions (activeTab, scripting, sidePanel)
  background.js           opens the side panel on toolbar click, nothing else
  sidepanel.html/js       the whole UI + page-read + field-fill logic
tests/                    pytest, no live Ollama needed
```

## Known limits (by design, for this stage)

- Single-threaded companion server: fine for one person driving one
  side panel; see the comment in `app.py` before changing this.
- No file access, no MCP, no skill learning, no cloud model fallback —
  Stages 3-6 of the original brief, not started. Don't add them
  without a real, repeated personal use case for Stage 2 first (the
  go/no-go checkpoint in `ARCHITECTURE.md`).
- The companion's session token is a soft defense, not a security
  boundary against another process run by the same user — see Threat
  model #2 in `ARCHITECTURE.md`.

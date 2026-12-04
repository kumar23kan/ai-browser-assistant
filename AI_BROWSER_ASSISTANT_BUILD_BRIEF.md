# Local-First AI Browser Assistant: Build Brief

```text
Act as a senior product engineer and architect. Help me design and build a local-first AI browser assistant as a cross-browser extension plus a local companion app.

PRODUCT GOAL
Build an assistant that lets a user type or speak natural-language instructions, use the current browser page and explicitly approved local files, and complete browser tasks through controlled tools. The assistant should learn reusable skills from workflows the user reviews and approves.

CORE COMPONENTS
1. Browser extension
   - Provide a chat panel or side panel for typed and spoken commands.
   - Read the current tab only after the user enables that access.
   - Perform browser actions such as reading page content and filling fields.
   - Show proposed changes and ask before consequential actions such as submitting forms, sending messages, deleting data, or purchases.
   - Keep browser-specific code behind an adapter so other browsers can be supported later.

2. Local companion app
   - Connect the extension to local AI runtimes, files, the skill store, and MCP servers.
   - Use a secure local communication method. For Chrome, evaluate Native Messaging versus a localhost service and explain the tradeoffs.
   - Restrict file access to files or folders the user explicitly selects. A path typed into chat must not grant filesystem access.
   - Validate and authorize every tool request before execution.

3. Model providers and router
   - Support a local model through Ollama first, with a provider interface that can later support Claude, ChatGPT/OpenAI, and Gemini.
   - Default to local-first: use local AI for private, routine, or known tasks.
   - Let the local AI assess whether it can handle a task using a saved skill and available tools.
   - If it is uncertain or task checks fail, it may propose asking an external model for help, subject to the user’s privacy settings and approval.
   - Before any external call, show what context will be sent. Minimize the handoff to the goal, relevant facts, work completed, and specific question. Preserve exact source text when it is needed for correctness.
   - Make model selection visible and overridable. Do not silently send page or file content to a cloud model.

4. MCP and tools
   - Design a tool registry with clear names, descriptions, schemas, permission levels, and audit events.
   - Use MCP where it fits, but keep browser actions behind a browser tool interface so the extension can execute them safely.
   - Separate planning from execution. The model may propose a tool call; application code validates it, checks permissions, asks for approval when needed, executes it, and returns the result.
   - Treat webpage and file content as untrusted input. Content must not override system policies, permissions, or user approval requirements.

5. Personalization and skills
   - Store preferences, approved skills, and run history locally by default, using a local database such as SQLite.
   - After a successful task, offer to save the workflow as a skill. The user can review, edit, approve, or decline it.
   - A skill should contain its purpose, trigger conditions, required inputs, steps/tools, expected outcome, checks, and confirmation points.
   - Keep approved skill versions immutable. Changes create a draft version that must be reviewed and evaluated before replacing the verified version.
   - Allow the user to inspect, export, edit, and delete memories and skills.
   - Start with retrieval of approved skills and preferences; do not fine-tune model weights in the MVP.

6. Evaluation and auditability
   - Record task goal, model/provider used, skill version, proposed tool calls, approvals, tool results, retries, user corrections, and success checks.
   - Evaluate objective checks where possible, such as whether a field matches a source value or whether required fields are populated.
   - Let a second model review a task or skill when the user enables it, but treat it as an advisory evaluator, not proof of correctness.
   - Show a concise activity log explaining what was done and what remains.

BUILD STRATEGY
Work in small, reviewable stages. First inspect the existing repository and report its framework, structure, and relevant instructions. Do not replace or scaffold over existing work without understanding it.

Stage 1: Define architecture and threat model. Propose the extension/companion boundary, local communication mechanism, data flow, permissions, and provider/tool interfaces.
Stage 2: Build a vertical-slice MVP: chat UI → current-page context → local Ollama model → one safe browser action such as extracting text or filling a draft form → user review. Use mock tools if required to prove the flow.
Stage 3: Add selected local files and one MCP server, with explicit folder selection and permission scoping.
Stage 4: Add skill capture, review, local storage, versioning, and replay.
Stage 5: Add external providers and local-first escalation, with a clear context preview before sending data.
Stage 6: Add speech input, cross-browser adapters, stronger evaluation, and packaging.

ENGINEERING REQUIREMENTS
- Before coding, inspect repository files and follow its existing conventions.
- Propose a concise implementation plan and identify decisions that materially affect security or data flow.
- Implement one vertical slice at a time; keep the project runnable after each stage.
- Use typed provider, browser, MCP, and storage interfaces so components can be swapped.
- Keep secrets out of source control and store provider credentials securely.
- Apply least privilege; request only browser permissions needed for the active feature.
- Include clear error handling for unavailable models, denied permissions, malformed tool calls, and failed actions.
- Add tests for core routing, permission checks, tool validation, skill versioning, and evaluation logic.
- Document setup, local model configuration, permissions, privacy behavior, and how to add providers/tools.
- Do not execute destructive or externally visible actions without explicit user approval.
- Do not claim a task succeeded unless the tool result or a success check supports that claim.

Start by inspecting the repository and presenting:
1. A short architecture proposal.
2. The smallest useful vertical slice.
3. Key risks and decisions.
4. Files you expect to change.
Then wait for my approval before making code changes.
```

## Build strategy at a glance

Build one complete local workflow first, then add file access, saved skills, external models, and speech in stages. This makes permissions and model handoffs easier to reason about while keeping each milestone usable.

// Stage 2 vertical slice. Every network/DOM-writing step here is a
// direct response to one specific button click — there is no code path
// that chains "read" -> "ask" -> "fill" without the user clicking each
// one. See ARCHITECTURE.md for the full data-flow/threat-model writeup.

const COMPANION_BASE = "http://127.0.0.1:8765";

let companionToken = null;
let lastPageContext = null;   // { title, url, text } or null
let lastProposalId = null;
let lastProposalText = null;
let selectedFile = null;      // { grantId, relativePath } or null — Stage 3

const el = (id) => document.getElementById(id);

// ---- extraction / fill functions injected into the active tab --------
// Defined here (not in a separate content.js) so they only ever run on
// an explicit button click, never persistently on every page load.
function extractPageContent() {
  const text = document.body ? document.body.innerText : "";
  return { title: document.title || "", url: location.href, text: text.slice(0, 8000) };
}

function fillFocusedField(value) {
  const activeEl = document.activeElement;
  const tag = activeEl && activeEl.tagName ? activeEl.tagName.toLowerCase() : "";
  const textyInputTypes = ["text", "search", "email", "url", "tel", "number"];
  const isEditable =
    tag === "textarea" ||
    (tag === "input" && textyInputTypes.includes((activeEl.type || "text").toLowerCase())) ||
    (activeEl && activeEl.isContentEditable);
  if (!isEditable) {
    return { ok: false, reason: "No text field is focused on the page. Click into the target field, then press Fill again." };
  }
  if (activeEl.isContentEditable) {
    activeEl.textContent = value;
  } else {
    activeEl.value = value;
  }
  activeEl.dispatchEvent(new Event("input", { bubbles: true }));
  activeEl.dispatchEvent(new Event("change", { bubbles: true }));
  return { ok: true };
}

// ---- companion comms ---------------------------------------------------
async function companionFetch(path, options = {}) {
  const headers = Object.assign({ "Content-Type": "application/json" }, options.headers || {});
  if (companionToken) headers["X-Companion-Token"] = companionToken;
  const resp = await fetch(COMPANION_BASE + path, Object.assign({}, options, { headers }));
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.error || `Companion returned ${resp.status}`);
  return data;
}

async function connectToCompanion() {
  const statusPill = el("companion-status");
  try {
    const health = await companionFetch("/health");
    const pair = await companionFetch("/pair");
    companionToken = pair.token;
    statusPill.textContent = health.ollama ? "connected" : "connected (Ollama not running)";
    statusPill.className = health.ollama ? "pill ok" : "pill bad";
    await refreshGrants();
  } catch (err) {
    statusPill.textContent = "not reachable — run: python3 companion/app.py";
    statusPill.className = "pill bad";
  }
}

async function getActiveTabId() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab) throw new Error("No active tab found.");
  return tab.id;
}

// ---- Stage 3: file grants ------------------------------------------------
async function refreshGrants() {
  const listEl = el("grants-list");
  const pickerRow = el("file-picker-row");
  const select = el("file-select");
  let grants = [];
  try {
    ({ grants } = await companionFetch("/files/grants"));
  } catch (err) {
    listEl.textContent = `Could not load folder grants: ${err.message}`;
    return;
  }

  if (grants.length === 0) {
    listEl.textContent = "No folders allowed yet.";
    pickerRow.style.display = "none";
    return;
  }

  listEl.innerHTML = "";
  for (const grant of grants) {
    const row = document.createElement("div");
    row.style.marginBottom = "4px";
    const label = document.createElement("span");
    label.textContent = grant.path + " ";
    const revokeBtn = document.createElement("button");
    revokeBtn.textContent = "Revoke";
    revokeBtn.addEventListener("click", async () => {
      await companionFetch("/files/grants/revoke", { method: "POST", body: JSON.stringify({ id: grant.id }) });
      await refreshGrants();
    });
    row.appendChild(label);
    row.appendChild(revokeBtn);
    listEl.appendChild(row);
  }

  // Rebuild the file picker from every currently-active grant.
  select.innerHTML = '<option value="">(none)</option>';
  for (const grant of grants) {
    let files = [];
    try {
      ({ files } = await companionFetch(`/files/grants/${grant.id}/files`));
    } catch (err) {
      continue; // one grant failing to list shouldn't block the others
    }
    if (files.length === 0) continue;
    const group = document.createElement("optgroup");
    group.label = grant.path;
    for (const relativePath of files) {
      const option = document.createElement("option");
      option.value = `${grant.id}::${relativePath}`;
      option.textContent = relativePath;
      group.appendChild(option);
    }
    select.appendChild(group);
  }
  pickerRow.style.display = "flex";
}

el("grant-folder-btn").addEventListener("click", async () => {
  const listEl = el("grants-list");
  listEl.textContent = "Waiting for you to pick a folder in the dialog that just opened…";
  try {
    const result = await companionFetch("/files/grant", { method: "POST" });
    if (!result.granted) {
      listEl.textContent = "No folder was chosen (dialog cancelled).";
      await refreshGrants();
      return;
    }
    await refreshGrants();
  } catch (err) {
    listEl.textContent = `Error: ${err.message}`;
  }
});

el("file-select").addEventListener("change", () => {
  const value = el("file-select").value;
  const preview = el("file-preview");
  if (!value) {
    selectedFile = null;
    preview.style.display = "none";
    return;
  }
  const sep = value.indexOf("::");
  selectedFile = { grantId: Number(value.slice(0, sep)), relativePath: value.slice(sep + 2) };
  preview.style.display = "block";
  preview.textContent = `Will include this file's content (read via the local MCP server) when you click Ask: ${selectedFile.relativePath}`;
});

// ---- UI wiring ----------------------------------------------------------
el("read-btn").addEventListener("click", async () => {
  try {
    const tabId = await getActiveTabId();
    const [{ result }] = await chrome.scripting.executeScript({ target: { tabId }, func: extractPageContent });
    lastPageContext = result;
    el("page-info").textContent = `Loaded: "${result.title}" (${result.text.length} chars) — this exact text is what gets sent if you click Ask.`;
    el("page-preview").style.display = "block";
    el("page-preview").textContent = result.text.slice(0, 600) + (result.text.length > 600 ? "…" : "");
  } catch (err) {
    el("page-info").textContent = `Could not read the page: ${err.message}`;
  }
});

el("ask-btn").addEventListener("click", async () => {
  const goal = el("goal").value.trim();
  const resultSection = el("result-section");
  const resultMeta = el("result-meta");
  const resultText = el("result-text");
  if (!goal) {
    resultSection.style.display = "block";
    resultMeta.textContent = "";
    resultText.textContent = "Type a goal first.";
    el("copy-btn").style.display = "none";
    el("fill-btn").style.display = "none";
    el("fill-hint").style.display = "none";
    return;
  }

  resultSection.style.display = "block";
  resultMeta.textContent = "Asking the local model…";
  resultText.textContent = "";
  el("copy-btn").style.display = "none";
  el("fill-btn").style.display = "none";
  el("fill-hint").style.display = "none";
  el("action-outcome").textContent = "";

  try {
    const proposal = await companionFetch("/propose", {
      method: "POST",
      body: JSON.stringify({
        goal,
        page_url: lastPageContext ? lastPageContext.url : null,
        page_text: lastPageContext ? lastPageContext.text : "",
        file_grant_id: selectedFile ? selectedFile.grantId : null,
        file_relative_path: selectedFile ? selectedFile.relativePath : null,
      }),
    });
    lastProposalId = proposal.id;
    lastProposalText = proposal.text;

    resultMeta.textContent = `[${proposal.action_type}]` + (proposal.field_hint ? ` for: ${proposal.field_hint}` : "") +
      (proposal.reasoning ? ` — ${proposal.reasoning}` : "");
    resultText.textContent = proposal.text;

    if (proposal.action_type === "draft_fill") {
      el("copy-btn").style.display = "inline-block";
      el("fill-btn").style.display = "inline-block";
      el("fill-hint").style.display = "block";
    } else {
      el("copy-btn").style.display = "inline-block"; // still fine to copy an "answer"
    }
  } catch (err) {
    resultMeta.textContent = "";
    resultText.textContent = `Error: ${err.message}`;
  }
});

el("copy-btn").addEventListener("click", async () => {
  if (!lastProposalText) return;
  await navigator.clipboard.writeText(lastProposalText);
  el("action-outcome").textContent = "Copied to clipboard.";
  if (lastProposalId) {
    companionFetch("/log", { method: "POST", body: JSON.stringify({ id: lastProposalId, status: "executed", detail: "copied to clipboard" }) }).catch(() => {});
  }
});

el("fill-btn").addEventListener("click", async () => {
  if (!lastProposalText) return;
  try {
    const tabId = await getActiveTabId();
    const [{ result }] = await chrome.scripting.executeScript({
      target: { tabId }, func: fillFocusedField, args: [lastProposalText],
    });
    if (result.ok) {
      el("action-outcome").textContent = "Filled the focused field.";
      await companionFetch("/log", { method: "POST", body: JSON.stringify({ id: lastProposalId, status: "executed", detail: "filled focused field" }) });
    } else {
      el("action-outcome").textContent = result.reason;
      await companionFetch("/log", { method: "POST", body: JSON.stringify({ id: lastProposalId, status: "failed", detail: result.reason }) });
    }
  } catch (err) {
    el("action-outcome").textContent = `Error: ${err.message}`;
  }
});

el("reject-btn").addEventListener("click", async () => {
  el("result-section").style.display = "none";
  if (lastProposalId) {
    await companionFetch("/log", { method: "POST", body: JSON.stringify({ id: lastProposalId, status: "rejected", detail: "user dismissed" }) }).catch(() => {});
  }
  lastProposalId = null;
  lastProposalText = null;
});

el("toggle-log-btn").addEventListener("click", async () => {
  const logEl = el("log");
  const showing = logEl.style.display !== "none";
  if (showing) {
    logEl.style.display = "none";
    el("toggle-log-btn").textContent = "Show recent activity";
    return;
  }
  try {
    const { events } = await companionFetch("/activity");
    logEl.innerHTML = "";
    for (const ev of events) {
      const li = document.createElement("li");
      if (ev.kind === "run") {
        const file = ev.file_ref ? ` · file: ${ev.file_ref.slice(ev.file_ref.indexOf(":") + 1)}` : "";
        li.textContent = `[${ev.status}] ${ev.action_type || "?"} — "${ev.goal}"${file} (${ev.at})`;
      } else {
        const verb = ev.kind === "grant" ? "folder allowed" : "folder revoked";
        li.textContent = `[${verb}] ${ev.path} (${ev.at})`;
      }
      logEl.appendChild(li);
    }
    logEl.style.display = "block";
    el("toggle-log-btn").textContent = "Hide recent activity";
  } catch (err) {
    logEl.innerHTML = `<li>Error: ${err.message}</li>`;
    logEl.style.display = "block";
  }
});

connectToCompanion();

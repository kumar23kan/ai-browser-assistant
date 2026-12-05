// Stage 2 vertical slice (+ Stage 3 files, Stage 4 skills, Stage 5 cloud retry). Every network/DOM-writing step here is a
// direct response to one specific button click — there is no code path
// that chains "read" -> "ask" -> "fill" without the user clicking each
// one. See ARCHITECTURE.md for the full data-flow/threat-model writeup.

const COMPANION_BASE = "http://127.0.0.1:8765";

let companionToken = null;
let lastPageContext = null;   // { title, url, text } or null
let lastProposalId = null;
let lastProposalText = null;
let selectedFile = null;      // { grantId, relativePath } or null — Stage 3
let lastExtra = null;         // goal / skill_version_id of the last ask, for "Retry with cloud…"
let cloudProviders = [];      // configured providers that leave this machine (Stage 5)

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
    await refreshSkills();
    const { providers } = await companionFetch("/providers");
    cloudProviders = providers.filter((p) => p.is_cloud && p.configured);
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

function resetResultUI() {
  el("result-section").style.display = "block";
  el("result-meta").textContent = "";
  el("result-text").textContent = "";
  el("copy-btn").style.display = "none";
  el("fill-btn").style.display = "none";
  el("fill-hint").style.display = "none";
  el("save-skill-btn").style.display = "none";
  el("cloud-retry-btn").style.display = "none";
  el("cloud-panel").style.display = "none";
  el("action-outcome").textContent = "";
}

function baseRequest() {
  return {
    page_url: lastPageContext ? lastPageContext.url : null,
    page_text: lastPageContext ? lastPageContext.text : "",
    file_grant_id: selectedFile ? selectedFile.grantId : null,
    file_relative_path: selectedFile ? selectedFile.relativePath : null,
  };
}

function showProposal(proposal, extra) {
  lastProposalId = proposal.id;
  lastProposalText = proposal.text;
  const where = proposal.off_machine ? ` (answered by ${proposal.provider} — sent off this machine)` : "";
  el("result-meta").textContent = `[${proposal.action_type}]` + (proposal.field_hint ? ` for: ${proposal.field_hint}` : "") +
    (proposal.reasoning ? ` — ${proposal.reasoning}` : "") + where;
  el("result-text").textContent = proposal.text;
  el("copy-btn").style.display = "inline-block";
  if (proposal.action_type === "draft_fill") {
    el("fill-btn").style.display = "inline-block";
    el("fill-hint").style.display = "block";
  }
  if (!extra.skill_version_id) el("save-skill-btn").style.display = "inline-block";
}

function offerCloudRetry() {
  if (cloudProviders.length) el("cloud-retry-btn").style.display = "inline-block";
}

async function runPropose(extra) {
  resetResultUI();
  lastExtra = extra;
  el("result-meta").textContent = "Asking the local model…";
  try {
    const proposal = await companionFetch("/propose", {
      method: "POST",
      body: JSON.stringify(Object.assign(baseRequest(), extra)),
    });
    showProposal(proposal, extra);
  } catch (err) {
    el("result-meta").textContent = "";
    el("result-text").textContent = `Error: ${err.message}`;
  }
  offerCloudRetry();
}

// ---- Stage 5: cloud retry ------------------------------------------------
// Local stays the default. Cloud is only ever reached by clicking
// "Retry with cloud…", reading the exact prompt in a preview, and clicking
// Send. The companion sends the stored, previewed prompt verbatim.
el("cloud-retry-btn").addEventListener("click", () => {
  const panel = el("cloud-panel");
  panel.style.display = "block";
  panel.replaceChildren(textEl("div", "Send this ask to an external model. Nothing is sent until you review the preview and click Send.", "muted"));
  const sel = document.createElement("select");
  for (const p of cloudProviders) {
    const o = document.createElement("option");
    o.value = p.name;
    o.textContent = `${p.name} — ${p.model} @ ${p.destination}`;
    sel.appendChild(o);
  }
  panel.appendChild(sel);
  let fileBox = null;
  if (selectedFile) {
    const lab = document.createElement("label");
    lab.className = "check";
    lab.style.display = "block";
    lab.style.marginTop = "6px";
    fileBox = document.createElement("input");
    fileBox.type = "checkbox";
    lab.append(fileBox, ` Also send the contents of ${selectedFile.relativePath} (off by default)`);
    panel.appendChild(lab);
  }
  const row = document.createElement("div");
  row.className = "row";
  row.appendChild(button("Preview what would be sent", () => previewCloud(sel.value, fileBox && fileBox.checked), "primary"));
  row.appendChild(button("Cancel", () => { panel.style.display = "none"; }));
  panel.appendChild(row);
});

async function previewCloud(provider, includeFile) {
  const panel = el("cloud-panel");
  try {
    const pv = await companionFetch("/propose/preview", {
      method: "POST",
      body: JSON.stringify(Object.assign(baseRequest(), lastExtra, { provider, include_file_content: !!includeFile })),
    });
    panel.replaceChildren();
    panel.appendChild(textEl("div", `This exact text will be sent to ${pv.provider} (${pv.model}) at ${pv.destination} — ${pv.chars} characters:`, "muted"));
    const sources = [`page: ${pv.sources.page_url ? pv.sources.page_chars + " chars from " + pv.sources.page_url : "none"}`,
      `file: ${pv.sources.file ? (pv.sources.file_included ? pv.sources.file + " (contents included)" : pv.sources.file + " (NOT sent)") : "none"}`];
    panel.appendChild(textEl("div", sources.join(" · "), "muted"));
    panel.appendChild(textEl("div", pv.prompt, "prompt-box"));
    let ack = null;
    if (pv.warnings.length) {
      for (const w of pv.warnings) panel.appendChild(textEl("div", w, "warn"));
      const lab = document.createElement("label");
      lab.style.display = "block";
      ack = document.createElement("input");
      ack.type = "checkbox";
      lab.append(ack, " I have reviewed the warnings and still want to send this");
      panel.appendChild(lab);
    }
    const row = document.createElement("div");
    row.className = "row";
    const send = button(`Send to ${pv.provider}`, () => sendCloud(pv, ack && ack.checked), "primary");
    if (ack) {
      send.disabled = true;
      ack.addEventListener("change", () => { send.disabled = !ack.checked; });
    }
    row.appendChild(send);
    row.appendChild(button("Cancel", () => { panel.style.display = "none"; }));
    panel.appendChild(row);
  } catch (err) {
    panel.appendChild(textEl("div", `Error: ${err.message}`, "warn"));
  }
}

async function sendCloud(pv, acknowledged) {
  const panel = el("cloud-panel");
  panel.style.display = "none";
  el("result-text").textContent = "";
  el("result-meta").textContent = `Sending to ${pv.provider}…`;
  try {
    const proposal = await companionFetch("/propose", {
      method: "POST",
      body: JSON.stringify({ provider: pv.provider, preview_id: pv.preview_id, acknowledge_warnings: !!acknowledged }),
    });
    showProposal(proposal, lastExtra);
  } catch (err) {
    el("result-meta").textContent = "";
    el("result-text").textContent = `Error: ${err.message}`;
  }
  offerCloudRetry();
}

el("ask-btn").addEventListener("click", async () => {
  const goal = el("goal").value.trim();
  if (!goal) {
    resetResultUI();
    el("result-text").textContent = "Type a goal first.";
    return;
  }
  await runPropose({ goal });
});

// ---- Stage 4: skills -----------------------------------------------------
// A skill is saved data (a goal template + what context it needs + the
// action type the result must have). "Run" replays it through the exact
// same /propose validator and the same Copy/Fill approval clicks; nothing
// here can reach the page or a file without those clicks.
function textEl(tag, text, className) {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

function button(label, onClick, className) {
  const b = textEl("button", label, className);
  b.addEventListener("click", onClick);
  return b;
}

async function refreshSkills() {
  const listEl = el("skills-list");
  let skills;
  try {
    ({ skills } = await companionFetch("/skills"));
  } catch (err) {
    listEl.textContent = `Could not load skills: ${err.message}`;
    return;
  }
  if (skills.length === 0) {
    listEl.textContent = 'No skills yet. Ask something, then use "Save as skill…".';
    return;
  }
  listEl.innerHTML = "";
  for (const skill of skills) {
    const box = document.createElement("div");
    box.className = "skill";
    const active = skill.active;
    box.appendChild(textEl("div", skill.name, "skill-name"));
    const needs = active ? [active.needs_page && "page", active.needs_file && "file"].filter(Boolean).join(" + ") : "";
    box.appendChild(textEl("div",
      active ? `v${active.version} approved · expects ${active.expected_action_type || "any"}${needs ? " · needs " + needs : ""}`
             : "No approved version yet — not runnable.", "muted"));
    if (skill.draft) box.appendChild(textEl("div", `Draft v${skill.draft.version} awaiting your review`, "muted"));
    const row = document.createElement("div");
    row.className = "row";
    if (active) row.appendChild(button("Run", () => runPropose({ skill_version_id: active.id }), "primary"));
    if (skill.draft) {
      row.appendChild(button("Review draft", () => openEditor(skill.draft)));
    } else {
      row.appendChild(button("Edit…", async () => {
        try {
          const { version_id } = await companionFetch("/skills/new-draft", { method: "POST", body: JSON.stringify({ skill_id: skill.id }) });
          const refreshed = (await companionFetch("/skills")).skills.find((s) => s.id === skill.id);
          openEditor(refreshed.draft || { id: version_id });
        } catch (err) { listEl.prepend(textEl("div", `Error: ${err.message}`, "muted")); }
      }));
    }
    row.appendChild(button("Export", async () => {
      const data = await companionFetch(`/skills/${skill.id}/export`);
      await navigator.clipboard.writeText(JSON.stringify(data, null, 2));
      row.appendChild(textEl("span", "Copied JSON to clipboard.", "muted"));
    }));
    row.appendChild(button("Delete", async () => {
      await companionFetch("/skills/delete", { method: "POST", body: JSON.stringify({ skill_id: skill.id }) });
      await refreshSkills();
    }, "danger"));
    box.appendChild(row);
    listEl.appendChild(box);
  }
}

el("import-toggle-btn").addEventListener("click", () => {
  const box = el("skill-import");
  box.style.display = box.style.display === "none" ? "block" : "none";
});
el("skill-import-cancel-btn").addEventListener("click", () => {
  el("skill-import").style.display = "none";
  el("skill-import-status").textContent = "";
});
el("skill-import-btn").addEventListener("click", async () => {
  const status = el("skill-import-status");
  try {
    const { created } = await companionFetch("/skills/import", {
      method: "POST", body: JSON.stringify({ json: el("skill-import-text").value }),
    });
    status.textContent = `Imported ${created.length} draft(s). Open "Review draft" below to check and approve.`;
    el("skill-import-text").value = "";
    await refreshSkills();
  } catch (err) {
    status.textContent = `Import failed: ${err.message}`;
  }
});

function openEditor(version) {
  const ed = el("skill-editor");
  ed.style.display = "block";
  ed.innerHTML = "";
  const field = (label, id, value, multiline) => {
    const wrap = document.createElement("label");
    wrap.className = "muted";
    wrap.textContent = label;
    const input = document.createElement(multiline ? "textarea" : "input");
    if (!multiline) input.type = "text";
    input.id = id;
    input.value = value || "";
    wrap.appendChild(input);
    ed.appendChild(wrap);
  };
  ed.appendChild(textEl("div", `Review draft v${version.version || ""} — nothing is replayable until you approve it.`, "muted"));
  field("Name", "sk-name", version.name, false);
  field("Purpose (what is this for?)", "sk-purpose", version.purpose, false);
  field("Trigger words (used to suggest it)", "sk-trigger", version.trigger_text, false);
  field("Goal sent to the model on every run", "sk-goal", version.goal_template, true);
  field("Extra checks / notes for yourself", "sk-checks", version.checks, false);

  const mkCheck = (id, label, checked) => {
    const w = document.createElement("label");
    w.className = "check muted";
    const c = document.createElement("input");
    c.type = "checkbox"; c.id = id; c.checked = !!checked;
    w.appendChild(c); w.appendChild(document.createTextNode(label));
    return w;
  };
  const checks = document.createElement("div");
  checks.appendChild(mkCheck("sk-needs-page", "needs a page read", version.needs_page));
  checks.appendChild(mkCheck("sk-needs-file", "needs a file", version.needs_file));
  ed.appendChild(checks);

  const sel = document.createElement("select");
  sel.id = "sk-expected";
  for (const [val, label] of [["", "any result"], ["answer", "must be an answer"], ["draft_fill", "must be a draft to fill"]]) {
    const o = document.createElement("option");
    o.value = val; o.textContent = `Expected: ${label}`;
    if ((version.expected_action_type || "") === val) o.selected = true;
    sel.appendChild(o);
  }
  ed.appendChild(sel);

  const status = textEl("div", "", "muted");
  const collect = () => ({
    version_id: version.id,
    name: el("sk-name").value,
    purpose: el("sk-purpose").value,
    trigger_text: el("sk-trigger").value,
    goal_template: el("sk-goal").value,
    checks: el("sk-checks").value,
    needs_page: el("sk-needs-page").checked,
    needs_file: el("sk-needs-file").checked,
    expected_action_type: el("sk-expected").value || null,
  });
  const post = (path, body) => companionFetch(path, { method: "POST", body: JSON.stringify(body) });
  const closeEditor = async () => { ed.style.display = "none"; ed.innerHTML = ""; await refreshSkills(); };

  const row = document.createElement("div");
  row.className = "row";
  row.appendChild(button("Save draft", async () => {
    try { await post("/skills/update", collect()); status.textContent = "Draft saved."; await refreshSkills(); }
    catch (err) { status.textContent = `Error: ${err.message}`; }
  }));
  row.appendChild(button("Approve", async () => {
    try { const body = collect(); await post("/skills/update", body); await post("/skills/approve", { version_id: version.id }); await closeEditor(); }
    catch (err) { status.textContent = `Error: ${err.message}`; }
  }, "primary"));
  row.appendChild(button("Discard draft", async () => {
    try { await post("/skills/discard", { version_id: version.id }); await closeEditor(); }
    catch (err) { status.textContent = `Error: ${err.message}`; }
  }, "danger"));
  row.appendChild(button("Close", () => { ed.style.display = "none"; ed.innerHTML = ""; }));
  ed.appendChild(row);
  ed.appendChild(status);
}

el("save-skill-btn").addEventListener("click", async () => {
  if (!lastProposalId) return;
  try {
    const { version_id } = await companionFetch("/skills/capture", { method: "POST", body: JSON.stringify({ run_id: lastProposalId }) });
    const skills = (await companionFetch("/skills")).skills;
    const created = skills.map((s) => s.draft).find((d) => d && d.id === version_id);
    openEditor(created);
    await refreshSkills();
    el("action-outcome").textContent = "Draft skill created below — review it, then Approve.";
  } catch (err) {
    el("action-outcome").textContent = `Error: ${err.message}`;
  }
});

let suggestTimer = null;
el("goal").addEventListener("input", () => {
  clearTimeout(suggestTimer);
  suggestTimer = setTimeout(async () => {
    const box = el("suggestions");
    const goal = el("goal").value.trim();
    if (!companionToken || goal.length < 4) { box.style.display = "none"; return; }
    try {
      const { suggestions } = await companionFetch("/skills/suggest", { method: "POST", body: JSON.stringify({ goal }) });
      if (suggestions.length === 0) { box.style.display = "none"; return; }
      box.innerHTML = "";
      box.appendChild(textEl("div", "Matching saved skills:", "muted"));
      for (const sug of suggestions) {
        const row = document.createElement("div");
        row.className = "row";
        row.appendChild(textEl("span", sug.name));
        row.appendChild(button("Run", () => runPropose({ skill_version_id: sug.version_id }), "primary"));
        box.appendChild(row);
      }
      box.style.display = "block";
    } catch (err) { box.style.display = "none"; }
  }, 400);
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
        const skill = ev.skill_ref ? ` · skill ${ev.skill_ref}` : "";
        const where = ev.off_machine ? ` · SENT OFF-MACHINE to ${ev.provider} (${ev.model})` : "";
        li.textContent = `[${ev.status}] ${ev.action_type || "?"} — "${ev.goal}"${file}${skill}${where} (${ev.at})`;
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

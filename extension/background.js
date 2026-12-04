// Only job: make the toolbar icon open the side panel. No message
// relaying lives here on purpose — the side panel talks to the active
// tab (via chrome.scripting, activeTab-gated) and to the companion
// (via fetch, host_permissions-gated) directly. Fewer hops, fewer
// places for an unapproved action to slip through.
chrome.runtime.onInstalled.addListener(() => {
  chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => {});
});

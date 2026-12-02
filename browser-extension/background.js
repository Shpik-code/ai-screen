// ai-screen bridge: a thin relay between the ai-screen program on this computer (through the browser's
// native messaging, no network port) and the debugger protocol of the user's own tabs. All decisions,
// the user's permission included, stay in ai-screen; this file only lists tabs and forwards commands.
const HOST = "app.aiscreen.bridge";
const PROTOCOL = "1.3";
const attached = new Set();
let port = null;

function connect() {
  if (port) return;
  try { port = chrome.runtime.connectNative(HOST); } catch (e) { port = null; return; }
  port.onMessage.addListener(onRequest);
  port.onDisconnect.addListener(() => { port = null; detachAll(); });
  port.postMessage({ op: "hello", version: chrome.runtime.getManifest().version, ua: navigator.userAgent });
}

async function detachAll() {
  for (const tabId of [...attached]) {
    try { await chrome.debugger.detach({ tabId }); } catch (e) { /* tab gone */ }
    attached.delete(tabId);
  }
}

async function ensureAttached(tabId) {
  if (attached.has(tabId)) return;
  await chrome.debugger.attach({ tabId }, PROTOCOL);
  attached.add(tabId);
}

chrome.debugger.onDetach.addListener((src) => attached.delete(src.tabId));
chrome.tabs.onRemoved.addListener((tabId) => attached.delete(tabId));

async function handle(msg) {
  switch (msg.op) {
    case "windows": {
      const wins = await chrome.windows.getAll({ populate: true, windowTypes: ["normal"] });
      return wins.map(w => ({ windowId: w.id, focused: w.focused, state: w.state, left: w.left, top: w.top,
        width: w.width, height: w.height,
        tabs: w.tabs.map(t => ({ tabId: t.id, active: t.active, title: t.title || "", url: t.url || "" })) }));
    }
    case "activate": {
      const t = await chrome.tabs.update(msg.tabId, { active: true });
      return { tabId: t.id };
    }
    case "cdp": {
      await ensureAttached(msg.tabId);
      return await chrome.debugger.sendCommand({ tabId: msg.tabId }, msg.method, msg.params || {});
    }
    case "detach": {
      await detachAll();
      return {};
    }
    default:
      throw new Error("unknown op " + msg.op);
  }
}

async function onRequest(msg) {
  if (!msg || msg.id === undefined) return;
  try {
    const result = await handle(msg);
    port && port.postMessage({ id: msg.id, ok: true, result });
  } catch (e) {
    port && port.postMessage({ id: msg.id, ok: false, error: String(e && e.message || e) });
  }
}

chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(connect);
chrome.alarms.create("ai-screen-reconnect", { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener(connect);
connect();

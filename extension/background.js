const DEFAULT_ENDPOINT = "http://127.0.0.1:8765/capture";

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({
    id: "rawmem-save-selection",
    title: "rawmem: save selection",
    contexts: ["selection"],
  });
  chrome.contextMenus.create({
    id: "rawmem-save-page",
    title: "rawmem: save page",
    contexts: ["page"],
  });
});

chrome.contextMenus.onClicked.addListener((info, tab) => {
  if (info.menuItemId === "rawmem-save-selection") captureTab(tab, "selection");
  if (info.menuItemId === "rawmem-save-page") captureTab(tab, "page");
});

chrome.commands.onCommand.addListener(async (command) => {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab) return;
  if (command === "save-selection") captureTab(tab, "selection");
  if (command === "save-page") captureTab(tab, "page");
});

chrome.action.onClicked.addListener(async (tab) => {
  if (await connectFromTab(tab)) return;
  await captureTab(tab, "page");
});

function collectPageData(mode) {
  const selection = window.getSelection ? String(window.getSelection()) : "";
  const wantPage = mode === "page" || (mode === "auto" && !selection.trim());
  let pageText = wantPage && document.body ? document.body.innerText : "";
  let inaccessibleFrames = 0;
  let shadowRoots = 0;
  if (wantPage && document.body && document.querySelectorAll) {
    const extras = [];
    const visited = new Set();
    function collectEmbedded(scope) {
      if (visited.has(scope)) return;
      visited.add(scope);
      for (const element of scope.querySelectorAll("*")) {
        if (element.shadowRoot) {
          shadowRoots++;
          const text = Array.from(element.shadowRoot.children)
            .filter(child => !["SCRIPT", "STYLE", "NOSCRIPT"].includes(child.tagName)
              && getComputedStyle(child).display !== "none" && getComputedStyle(child).visibility !== "hidden")
            .map(child => child.innerText ?? child.textContent ?? "").join("\n");
          if (text.trim()) extras.push(text);
          collectEmbedded(element.shadowRoot);
        }
        if (element.tagName === "IFRAME") {
          try {
            const frame = element.contentDocument;
            if (frame?.body) {
              const text = frame.body.innerText;
              if (text.trim()) extras.push(text);
              collectEmbedded(frame);
            } else inaccessibleFrames++;
          } catch (_) { inaccessibleFrames++; }
        }
      }
    }
    collectEmbedded(document);
    if (extras.length) pageText += "\n\n" + extras.join("\n\n");
  }
  return {
    selection,
    pageText,
    kind: wantPage ? "page" : "selection",
    title: document.title,
    url: location.href,
    host: location.host,
    inaccessibleFrames,
    shadowRoots,
  };
}

async function captureTab(tab, mode) {
  if (!tab || tab.id === undefined) return;
  try {
    const [result] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: collectPageData,
      args: [mode],
    });
    const data = result && result.result;
    if (!data) throw new Error("no page data");
    const text = data.kind === "page" ? data.pageText : data.selection;
    if (!text.trim()) throw new Error("nothing to capture");
    const payload = {
      source: "browser",
      event_type: data.kind === "page" ? "web_page" : "web_clip",
      summary: data.title,
      raw_text: text,
      tags: ["browser", "extension", data.kind],
      payload: { url: data.url, title: data.title, host: data.host, text_scope: data.kind === "page" ? "loaded_document" : "selection", extraction: "innerText-with-open-shadow-and-same-origin-frames", inaccessible_frames: data.inaccessibleFrames, shadow_roots: data.shadowRoots, truncated: false },
    };
    const { endpoint, token } = await loadConnection();
    const headers = { "Content-Type": "application/json" };
    if (token) headers["X-Rawmem-Token"] = token;
    const response = await fetch(endpoint, {
      method: "POST",
      headers,
      body: JSON.stringify(payload),
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const receipt = await response.json();
    if (!receipt.ok || !receipt.event_id) throw new Error("未收到保存确认");
    const label = receipt.duplicate ? "已保存过，无需重复记录" : "已保存当前页面已加载的文字";
    await chrome.action.setTitle({ tabId: tab.id, title: label + (data.inaccessibleFrames ? "；部分嵌入页面无法读取" : "") });
    await flashBadge(tab.id, receipt.duplicate ? "same" : "ok", "#2e7d32");
  } catch (error) {
    console.warn("rawmem capture failed:", error);
    await chrome.action.setTitle({ tabId: tab.id, title: `保存失败：${error.message}。请打开 rawmem 检查连接。` });
    await flashBadge(tab.id, "err", "#c62828");
  }
}

async function flashBadge(tabId, text, color) {
  try {
    await chrome.action.setBadgeBackgroundColor({ color });
    await chrome.action.setBadgeText({ tabId, text });
    setTimeout(() => chrome.action.setBadgeText({ tabId, text: "" }), 2500);
  } catch (_) {
    // Tab may be gone; badge feedback is best-effort.
  }
}

// No page polling, navigation listeners, or background content scripts.
async function loadConnection() {
  const local = await chrome.storage.local.get({ endpoint: "", token: "" });
  if (local.endpoint && local.token) return local;
  // Migrate existing installations once; credentials belong on this machine.
  const previous = await chrome.storage.sync.get({ endpoint: DEFAULT_ENDPOINT, token: "" });
  if (previous.token) {
    await chrome.storage.local.set(previous);
    await chrome.storage.sync.remove(["token", "endpoint"]);
  }
  return previous;
}

async function connectFromTab(tab) {
  if (!tab?.url) return false;
  const url = new URL(tab.url);
  if (url.protocol !== "http:" || !["127.0.0.1", "localhost"].includes(url.hostname)
      || url.pathname !== "/connect" || url.username || url.password) return false;
  const token = new URLSearchParams(url.hash.slice(1)).get("rawmem_token");
  if (!token) return false;
  try {
    const response = await fetch(`${url.origin}/check`, { headers: { "X-Rawmem-Token": token } });
    if (!response.ok || !(await response.json()).authorized) throw new Error("连接未获确认");
    await chrome.storage.local.set({ endpoint: `${url.origin}/capture`, token });
    await chrome.storage.sync.remove(["token", "endpoint"]);
    await chrome.scripting.executeScript({target: {tabId: tab.id}, func: () => {
      history.replaceState(null, "", location.pathname);
      document.querySelector("h1").textContent = "已连接，可以开始保存网页了";
    }});
    await chrome.action.setTitle({ tabId: tab.id, title: "已连接 rawmem" });
    await flashBadge(tab.id, "ok", "#2e7d32");
  } catch (error) {
    await chrome.action.setTitle({ tabId: tab.id, title: `连接失败：${error.message}` });
    await flashBadge(tab.id, "err", "#c62828");
  }
  return true;
}

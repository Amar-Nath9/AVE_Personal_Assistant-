const blocked = /bank|checkout|payment|credential|password|brokerage|trading|finance|login|oauth|upi/i;
let port;
let selected;

function clear() {
  selected = undefined;
  if (port) port.postMessage({kind: "clear"});
}

function share(tab, selection = "") {
  clear();
  if (!tab?.id || !tab.url?.startsWith("https://")) return;
  const matched = /^(https:\/\/[^#]+)#ave-([0-9a-f]{64})$/.exec(tab.url);
  const title = (tab.title ?? "").slice(0, 160);
  if (!matched || blocked.test(matched[1] + " " + title + " " + selection)) return;
  if (!port) {
    port = chrome.runtime.connectNative("dev.ave.tab_host");
    port.onDisconnect.addListener(() => { port = undefined; selected = undefined; });
  }
  selected = tab.id;
  port.postMessage({kind: "select", url: matched[1], marker: matched[2], title, selection});
}

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({id: "ave-share-selection", title: "Share selection with AVE", contexts: ["selection"]});
});
chrome.action.onClicked.addListener((tab) => share(tab));
chrome.contextMenus.onClicked.addListener((info, tab) => {
  if (info.menuItemId === "ave-share-selection") {
    share(tab, (info.selectionText ?? "").slice(0, 512));
  }
});
chrome.tabs.onActivated.addListener(clear);
chrome.tabs.onRemoved.addListener((id) => { if (id === selected) clear(); });
chrome.tabs.onUpdated.addListener((id, change) => {
  if (id === selected && (change.status === "loading" || change.url)) clear();
});

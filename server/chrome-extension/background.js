const DEFAULT_SERVER_URL = "http://127.0.0.1:7654";

function normalizeServerUrl(value) {
  const trimmed = (value || "").trim().replace(/\/+$/, "");
  return trimmed || DEFAULT_SERVER_URL;
}

function extractYouTubeVideoId(rawUrl) {
  if (!rawUrl) return "";
  try {
    const url = new URL(rawUrl);
    const host = url.hostname.replace(/^www\./, "");
    if (host === "youtu.be") return url.pathname.split("/").filter(Boolean)[0] || "";
    if (!host.endsWith("youtube.com")) return "";
    if (url.pathname === "/watch") return url.searchParams.get("v") || "";
    const parts = url.pathname.split("/").filter(Boolean);
    if (["shorts", "embed", "live"].includes(parts[0])) return parts[1] || "";
  } catch (_) {
    return "";
  }
  return "";
}

async function getServerUrl() {
  const stored = await chrome.storage.sync.get({ serverUrl: DEFAULT_SERVER_URL });
  return normalizeServerUrl(stored.serverUrl);
}

async function addToQueue(rawUrl) {
  const videoId = extractYouTubeVideoId(rawUrl);
  if (!videoId) return;
  const serverUrl = await getServerUrl();
  await fetch(`${serverUrl}/api/youtube/queue`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url: `https://www.youtube.com/watch?v=${videoId}` }),
  });
}

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({
    id: "podcast-note-queue-page",
    title: "Queue this video in Podcast Note",
    contexts: ["page"],
    documentUrlPatterns: ["*://*.youtube.com/*", "*://youtu.be/*"],
  });
  chrome.contextMenus.create({
    id: "podcast-note-queue-link",
    title: "Queue YouTube link in Podcast Note",
    contexts: ["link"],
    targetUrlPatterns: ["*://*.youtube.com/*", "*://youtu.be/*"],
  });
});

chrome.contextMenus.onClicked.addListener((info, tab) => {
  const url = info.linkUrl || info.pageUrl || tab?.url || "";
  addToQueue(url).catch((error) => console.warn("Podcast Note queue failed", error));
});

const DEFAULT_SERVER_URL = "http://127.0.0.1:7654";

const els = {
  pageState: document.getElementById("page-state"),
  title: document.getElementById("video-title"),
  url: document.getElementById("video-url"),
  queueBtn: document.getElementById("queue-btn"),
  analyzeBtn: document.getElementById("analyze-btn"),
  openBtn: document.getElementById("open-btn"),
  serverUrl: document.getElementById("server-url"),
  saveBtn: document.getElementById("save-btn"),
  status: document.getElementById("status"),
};

let currentVideo = null;

function setStatus(message, type = "") {
  els.status.textContent = message;
  els.status.className = type;
}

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

function canonicalUrl(videoId) {
  return `https://www.youtube.com/watch?v=${encodeURIComponent(videoId)}`;
}

async function getServerUrl() {
  const stored = await chrome.storage.sync.get({ serverUrl: DEFAULT_SERVER_URL });
  return normalizeServerUrl(stored.serverUrl);
}

async function api(path, options = {}) {
  const serverUrl = await getServerUrl();
  const response = await fetch(`${serverUrl}${path}`, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (!response.ok) {
    const message = await response.text().catch(() => "");
    throw new Error(message || `${response.status} ${response.statusText}`);
  }
  return response.json();
}

async function refreshCurrentTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const videoId = extractYouTubeVideoId(tab?.url || "");
  if (!videoId) {
    currentVideo = null;
    els.pageState.textContent = "Open a YouTube video to capture it.";
    els.title.textContent = "No YouTube video detected";
    els.url.textContent = "";
    els.queueBtn.disabled = true;
    els.analyzeBtn.disabled = true;
    return;
  }

  const title = (tab.title || "YouTube video").replace(/\s+-\s+YouTube$/, "");
  currentVideo = { id: videoId, title, url: canonicalUrl(videoId) };
  els.pageState.textContent = "Ready";
  els.title.textContent = title;
  els.url.textContent = currentVideo.url;
  els.queueBtn.disabled = false;
  els.analyzeBtn.disabled = false;
}

async function queueTranscript() {
  if (!currentVideo) return;
  els.queueBtn.disabled = true;
  setStatus("Adding transcript job...");
  try {
    const result = await api("/api/youtube/queue", {
      method: "POST",
      body: JSON.stringify({ url: currentVideo.url }),
    });
    setStatus(result.already_queued ? "This video is already queued or running." : "Transcript job queued.", "ok");
  } catch (error) {
    setStatus(`Queue failed: ${error.message}`, "bad");
  } finally {
    els.queueBtn.disabled = false;
  }
}

async function generateNote() {
  if (!currentVideo) return;
  els.analyzeBtn.disabled = true;
  setStatus("Starting note generation...");
  try {
    const result = await api(`/api/youtube/videos/${encodeURIComponent(currentVideo.id)}/analyze`, {
      method: "POST",
      body: JSON.stringify({ title: currentVideo.title }),
    });
    setStatus(`Note job started: ${result.job_id}`, "ok");
  } catch (error) {
    setStatus(`Generate failed: ${error.message}`, "bad");
  } finally {
    els.analyzeBtn.disabled = false;
  }
}

async function saveServerUrl() {
  const serverUrl = normalizeServerUrl(els.serverUrl.value);
  await chrome.storage.sync.set({ serverUrl });
  els.serverUrl.value = serverUrl;
  setStatus("Server URL saved.", "ok");
}

async function openDashboard() {
  const serverUrl = await getServerUrl();
  await chrome.tabs.create({ url: serverUrl });
}

async function init() {
  els.serverUrl.value = await getServerUrl();
  els.queueBtn.addEventListener("click", queueTranscript);
  els.analyzeBtn.addEventListener("click", generateNote);
  els.saveBtn.addEventListener("click", saveServerUrl);
  els.openBtn.addEventListener("click", openDashboard);
  await refreshCurrentTab();
}

init().catch((error) => {
  setStatus(`Extension error: ${error.message}`, "bad");
});

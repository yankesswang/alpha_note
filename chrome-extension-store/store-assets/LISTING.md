# Chrome Web Store 上架資料（複製貼上用）

## 基本資料

- **Name**: Podcast Note Capture
- **Category**: Productivity → Tools
- **Language**: English（或 Chinese (Traditional)）

## Summary（最多 132 字元）

> Capture the YouTube video you're watching and send it to your own local Podcast Note server for transcripts and AI notes.

## Description（詳細描述）

```
Podcast Note Capture is a companion extension for the self-hosted Podcast Note server.

While watching any YouTube video, click the extension icon to:
• Queue transcript — fetch the video's subtitles/transcript on your own server
• Generate note — turn the transcript into a structured Obsidian note
• Open dashboard — jump to your local Podcast Note web UI

You can also right-click any YouTube page or link and choose "Queue in Podcast Note".

PRIVACY FIRST
Everything is sent only to the server address YOU configure (default: http://127.0.0.1:7654 — your own computer). No analytics, no tracking, no third-party servers.

REQUIREMENTS
This extension requires a running Podcast Note server (self-hosted, open source). It does nothing useful without it.
```

## Single purpose description（審核欄位）

> Send the YouTube video the user is currently viewing to the user's own self-hosted note-taking server.

## Permission justifications（審核欄位，逐項填）

| 權限 | 理由（貼上） |
|------|-------------|
| `activeTab` | Read the URL/title of the current tab only when the user clicks the extension, to detect which YouTube video to capture. |
| `contextMenus` | Provide a right-click "Queue this video" menu item on YouTube pages and links. |
| `storage` | Save the user-configured server URL. |
| `host_permissions http://127.0.0.1/*, http://localhost/*` | Send the captured video URL to the user's own locally hosted Podcast Note server. No external hosts are contacted. |

- **Remote code**: No, extension does not use remote code.

## Privacy 表單

- Data collected: **None**（勾 "This item does not collect user data" — 資料只送到使用者自己的 localhost server，不經過開發者）
- Privacy policy URL: 需要一個公開網址 — 把 `PRIVACY.md` 放到 GitHub repo 後填該檔案的 GitHub URL，或用 GitHub Pages / gist。

## 必備圖片素材

| 素材 | 規格 | 狀態 |
|------|------|------|
| Store icon | 128×128 PNG | ✅ `icons/icon128.png` |
| Screenshot ×1–5 | 1280×800 或 640×400 | ❌ 待截圖：開一個 YouTube 影片 → 點開 popup → 截圖（可用 Cmd+Shift+4 再裁成 1280×800） |
| Small promo tile（選填） | 440×280 | 可從 `icons/icon512.png` 排版製作 |

## 上架流程

1. 註冊 Chrome Web Store developer 帳號（一次性 US$5）：https://chrome.google.com/webstore/devconsole
2. `bash pack.sh` → 產出 `dist/podcast-note-capture-v1.0.0.zip`
3. Developer Console → New item → 上傳 zip
4. 填上面的 listing / permissions / privacy 欄位 + 上傳 screenshot
5. Visibility 建議先選 **Unlisted**（有連結才裝得到，審核較快也不影響使用）
6. Submit for review（一般 1–3 個工作天；只打 localhost 的 extension 通常審核順利）

## 已知審核風險

- 沒有 server 的審核員會看到 extension「沒作用」→ description 已寫明是 self-hosted companion，並建議在 review notes 欄補一句：*"This is a companion to a self-hosted local server; without it the popup simply shows connection errors. See README for the open-source server."*

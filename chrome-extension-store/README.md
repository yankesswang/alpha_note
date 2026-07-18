# Podcast Note Capture — Chrome Web Store 版

這是 `server/chrome-extension/`（開發版）整理出來、可直接上架 Chrome Web Store 的版本。

## 與開發版差異

| 項目 | 開發版 | 本版 |
|------|--------|------|
| Icons | ❌ 無（商店必填） | ✅ 16/32/48/128 + 512 源圖 |
| `tabs` 權限 | 有（多餘，觸發額外審核與警告） | 移除 — `activeTab` 已涵蓋 popup / 右鍵選單情境 |
| YouTube host permissions | 有（多餘，extension 從不對 youtube.com 發請求） | 移除 — context menu 的 URL pattern 不需要 host permission |
| Version | 0.1.0 | 1.0.0 |
| 隱私權政策 | 無 | `PRIVACY.md` |
| 打包 | 手動 | `bash pack.sh` → `dist/*.zip` |

## 本地測試

1. `chrome://extensions` → Developer mode → Load unpacked → 選這個資料夾
2. 開任一 YouTube 影片，點 icon，確認 Queue / Generate / Open dashboard 都正常
3. 右鍵 YouTube 連結 → "Queue YouTube link in Podcast Note"

## 上架

見 [store-assets/LISTING.md](store-assets/LISTING.md)：包含可直接貼上的 description、permission justifications、privacy 表單答案與流程。

打包：

```bash
bash pack.sh   # 產出 dist/podcast-note-capture-v<version>.zip
```

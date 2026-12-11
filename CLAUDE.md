# podcast-note — Claude Code 開發指南

## 跨平台注意事項（macOS / Linux）

| 項目 | macOS | Linux |
|------|-------|-------|
| Bash 版本 | 3.2（不支援 `mapfile`） | 4.x+ |
| GPU | 無（通常）| NVIDIA CUDA |
| Python | `python3.10` via Homebrew | `python3.10` via apt/pyenv |
| `lsof` | 內建 | 需安裝 `lsof` 或用 `ss` |
| `ffprobe` | via `brew install ffmpeg` | via `apt install ffmpeg` |

**Shell 腳本規則**：
- 禁止使用 `mapfile`（bash 3.2 不支援）→ 用 `while IFS= read -r` 替代
- 禁止使用 `declare -A`（關聯陣列）→ bash 3.2 不支援
- `{1..N}` brace expansion 在 bash 3.2 OK；`for ((i=0; i<N; i++))` 也 OK
- `process substitution <()` 在 bash 3.2 OK

---

## 啟動 Server

> Server 在專案根目錄 `./server/`。Podcast pipeline 的 `data/`、`config/`、`scripts/` 已集中到根目錄 `./podcast-note/`，這個 skill 資料夾只保留 Claude Code 指令說明。

從專案根目錄執行：

```bash
cd server
bash run.sh              # 自動清 port → 啟動，跨平台安全
```

或直接：
```bash
cd server
VAULT_ROOT=/path/to/arthurwang_DB python3.10 main.py
```

預設 port：**7654**，可用 `PORT=8000 bash run.sh` 覆蓋。

`.env` 載入順序（第一個存在的即使用）：
1. `server/../.env`（專案根目錄）
2. `server/.env`

---

## 環境變數

| 變數 | 必填 | 預設 | 說明 |
|------|------|------|------|
| `VAULT_ROOT` | ✓ | `~/Documents/arthurwang_DB` | Obsidian vault 根目錄 |
| `PORT` | | `7654` | Server port |
| `HOST` | | `0.0.0.0` | Bind host |
| `YT_NOTE_DIR` | | `$VAULT_ROOT/影片筆記` | YouTube 筆記存放 |
| `READING_LIST_PATH` | | `$VAULT_ROOT/待看影片與Podcast清單.md` | 待看清單 |
| `YT_CACHE_TTL_SECONDS` | | `21600` | YouTube 遠端快取 TTL（秒），超過就重抓頻道清單 |
| `YT_REFRESH_INTERVAL_SECONDS` | | `3600` | 背景 refresh worker 多久檢查一次過期頻道（0 = 停用） |
| `YT_AUTO_TRANSCRIPT` | | `1` | 是否自動背景轉錄 |
| `YT_REMOTE_LIMIT` | | `all` | 每頻道抓取影片數 |

---

## YouTube 快取行為

**快取位置**：`server/data/server_cache.sqlite3`（SQLite，跟隨 root server）

**啟動流程**：
1. `preload_yt_db_cache()` ← 同步，把 DB 資料載入記憶體，第一個 request 立即有資料
2. `_prefetch_all_remote()` ← 背景執行，若 TTL 過期則呼叫 yt-dlp 刷新
3. `start_yt_channel_refresh_worker()` ← 背景 thread，每 `YT_REFRESH_INTERVAL_SECONDS`
   重抓一次超過 TTL 沒更新的頻道。**沒有這條的話，server 只要不重啟，頻道清單就會
   永遠停在啟動當天的快照**（曾經連續 21 天沒更新，漏掉 175 支新影片）。

**第一次啟動（DB 空）**：
- 前端顯示空的 YouTube 頁面，每 5 秒 poll 一次
- 背景 yt-dlp 抓所有頻道（21 個頻道，4 個平行，可能需要 2-5 分鐘）
- 完成後 DB 有資料，後續重啟 ≤ 1 秒即有資料

**TTL 過期**：
- 顯示舊快取資料（立即），同時背景刷新
- 前端 `dates_ready` 仍為 True，不會出現 loading 狀態

**抓取失敗／頻道改名**：
- `_fetch_remote_yt_videos` 先用 `youtube.com/@handle/videos` 抓；抓不到就改用
  channels.json 裡的 `channel_id`（`youtube.com/channel/<id>/videos`）重試一次，
  所以 handle 被改名不會讓頻道消失，只會在 log 留 warning。
- 兩次都抓到 0 支 → **保留既有快取**，不會把頻道洗成 0（以前會）。

---

## 夜間自動生成筆記（排程）

前端「設定 → 排程」分頁全部可調，存在 `server/data/schedule_settings.json`。

| 欄位 | 預設 | 說明 |
|------|------|------|
| `enabled` | `false` | 總開關 |
| `hour` / `minute` | `3` / `0` | 每天幾點跑（本機時區）|
| `catch_up_hours` | `6` | 排定時間機器在睡覺 → 醒來後這個視窗內補跑一次；0 = 不補跑 |
| `per_channel_limit` | `3` | 每個頻道檢查最新幾支影片 |
| `max_notes_per_run` | `10` | 單次全頻道加總的產出上限，依發布時間由新到舊取 |
| `whisper_policy` | `skip` | `skip` = 沒 CC 字幕就跳過；`auto` = 直接跑 Whisper |
| `channels_all` | `true` | `true` = 所有已啟用頻道（之後新增的自動納入）|
| `channels` | `[]` | `channels_all=false` 時的明確白名單。兩個欄位分開存，
  是為了讓「全不選」（白名單為空、什麼都不跑）不會跟「全選」撞在一起 |
| `notify` | `true` | 跑完發 Telegram 摘要（`notify.send_text`）|
| `last_run_at` / `last_run` | — | 上次執行時間與摘要，前端「上次執行」區塊讀這個 |
| `last_schedule_day` | — | 最近一次排程／手動執行的日期；`ran_today` 看這個而不是 `last_run_at`，補跑不算 |
| `retry_at` / `retry_count` | `0` / `0` | claude 額度用罄後的補跑時間（epoch）與同一輪的補跑次數，上限 `MAX_RETRIES=3` |

**流程**（`youtube_routes.run_nightly_notes`）：
1. `_yt_nightly_refresh()` 先**強制**重抓所有啟用頻道 —— 不先抓就看不到當天剛上的影片
2. `_yt_nightly_pick()` 每頻道取最新 `per_channel_limit` 支，濾掉已有筆記／正在處理中的，
   全頻道合併後依發布日期排序取 `max_notes_per_run` 支
3. 逐支序列跑 `_run_yt_note_pipeline(job, video_id, whisper=...)`（跟前端手動觸發同一條 pipeline）
4. 結果寫回 `last_run`，需要的話發 Telegram 摘要

**claude 額度用罄 → 記下 reset 時間、排補跑**（2026-09-06 加，設計沿用
`Arthur_App/scripts/lib/claude_guard.py`，同一份共用 state）：
- `transcript-note/scripts/analyze.py` 三道偵測：開跑前 `claude_guard.blocked_until()` 預檢、
  stream-json 第一行 `rate_limit_event` 的 status/resetsAt、純文字「hit your … limit · resets 5:40am」。
  撞牆就印 `QUOTA_EXCEEDED:<epoch>` 並 **exit 75**（跟一般失敗分開）。
- `run_nightly_notes` 看到 job `quota_hit` 就 **中止整輪**（剩下的進 `last_run.deferred`），
  `schedule_store.schedule_retry()` 把 `retry_at` 設成 reset + 120 秒；worker loop 到時間以
  `trigger="retry"` 再跑（挑選邏輯本來就只挑沒筆記的，所以自然只補沒做完的）。
  補跑不受「今天跑過了」和啟用開關限制。連續 3 次仍撞牆就放棄並在 Telegram 說明。
- 開跑前也會先看共用 state：別的元件（stock-radar）剛撞牆就直接排補跑，不白打。
- 前端：狀態頁摘要與排程 sheet 的 hero 都會顯示「額度用罄，HH:MM 自動補跑（第 n/3 次）」。

**排程判定**（`schedule_store.due_now`）：不是比對 HH:MM，而是
「已過今天的排定時間 + 今天還沒跑過 + 沒超過補跑視窗」。worker 每 30 秒 tick 一次，
設定改動最多 30 秒生效。**注意 macOS 睡眠中不會執行**，靠 `catch_up_hours` 在醒來後補；
要真正準時可以另外用 `pmset repeat wake` 排定喚醒。

**相關 API**：

| 端點 | 用途 |
|------|------|
| `GET /api/settings/schedule` | 現有設定 + `next_run_at` + `running` |
| `POST /api/settings/schedule` | 局部更新（只吃白名單欄位）|
| `GET /api/settings/schedule/preview` | 用現有快取預覽「現在跑會產生哪幾篇」，不重抓也不產生 |
| `GET /api/settings/schedule/channels` | 排程設定用的頻道勾選清單（handle/name/avatar/selected，不含影片）|
| `POST /api/settings/schedule/run-now` | 立即手動跑一次（背景執行，409 = 已在執行中）|

---

## Job 進度設計

| phase 值 | 說明 |
|---------|------|
| `準備中` | Job 建立、尚未執行 |
| `解析中` | RSS / yt-dlp 解析集數資訊 |
| `下載中` | yt-dlp 下載音頻（progress 0-100 為真實百分比）|
| `轉錄中` | faster-whisper 轉錄（progress 依音頻時長估算）|
| `分析中` | Claude 分析逐字稿（progress: 5→15→30→70→95）|
| `完成` | Done |
| `*失敗` | Error |

**Job type 值**：

| type | 顯示名稱 | 來源 |
|------|---------|------|
| `pod_download` | 下載 + 轉錄 | `/api/download` |
| `pod_analyze` | 產生筆記 | `/api/episodes/{id}/analyze` |
| `yt_analyze` | 產生筆記 | `/api/youtube/videos/{id}/analyze` |
| `yt_setup` | 抓逐字稿 | YouTube transcript setup |
| `yt_auto_transcript` | 自動逐字稿 | 背景自動轉錄 |
| `yt_nightly_note` | 夜間自動筆記 | 排程觸發的自動生成 |

---

## Scripts pipeline

```
download.sh   →  transcribe.py  →  analyze.py  →  generate_note.py  →  update_reading_list.py
 (yt-dlp)       (faster-whisper)   (claude -p)    (analysis.json→.md)   (待看清單)
```

**analyze.py 進度協定**（`PROGRESS:<n>:<phase>` 格式，由 `podcast_routes.py` 解析）：
- `PROGRESS:5:啟動中`
- `PROGRESS:15:分析逐字稿中`
- `PROGRESS:30:分析中`（tokens 開始後只報一次，避免跳進）
- `PROGRESS:70:寫入 analysis.json`
- `PROGRESS:{75-90}:執行後處理腳本`
- `PROGRESS:95:Claude 完成`

**GPU 模型選擇**（transcribe.py / podcast_jobs.py）：

| 可用 VRAM | 模型 |
|-----------|------|
| ≥ 3 GB | `medium` |
| ≥ 1.5 GB | `small` |
| < 1.5 GB 或無 GPU | `base` |

macOS 通常無 NVIDIA GPU → 固定用 `base` 或 `small`（速度慢但可運作）。

---

## 常見問題

**`run.sh: mapfile: command not found`**
→ macOS bash 3.2 不支援，run.sh 已改用 `while IFS= read -r` 相容寫法。

**`[Errno 48] Address already in use`**
→ 舊 server 未結束，`run.sh` 會自動清除；若用 `python3.10 main.py` 直接啟動，先手動 `lsof -tiTCP:7654 -sTCP:LISTEN | xargs kill`。

**YouTube 第一次很慢**
→ DB 空，背景抓 21 個頻道需要幾分鐘，完成後 DB 快取生效，後續重啟 < 1 秒。

**GPU OOM / 轉錄失敗**
→ 自動降模型；或手動 `--model small` 傳給 transcribe.py。

---

## 筆記生成 Provider（claude / codex / api）

設定頁「生成模型」三選一，存於 `server/data/generation_settings.json`：

| provider | 引擎 | 需求 |
|----------|------|------|
| `claude` | `claude -p`（agentic：Claude 自己寫 analysis.json + 跑後處理） | 已登入的 Claude Code（訂閱） |
| `codex`  | Codex CLI 產 analysis.json，本機流程後處理 | codex CLI |
| `api`    | `server/llm_backend.py` 直連 Anthropic Messages API（streaming），模型只回 JSON，本機寫檔 + 跑 generate_note / finalize | `pip install anthropic` + API key（設定頁貼上，或 `ANTHROPIC_API_KEY`） |

**api 引擎模型分級**（`llm_backend.pick_api_model`）：>45 分鐘或逐字稿 >80KB 用 `claude-sonnet-4-6`，其餘 `claude-haiku-4-5-20251001`。

**Key 儲存**：`generation_settings.json` 的 `anthropic_api_key`（在 gitignored 的 `server/data/`）；GET API 只回 `anthropic_api_key_set` 布林，不回明文；POST 空字串代表保留舊 key。

**呼叫端**：
- YouTube：`transcript-note/scripts/analyze.py` → `build_api_prompt()` → 寫 analysis.json → `finalize.sh`
- Podcast：`scripts/analyze.py` → `run_api_analysis()` → 寫 analysis.json → 補時間戳 → `generate_note.py` + `update_reading_list.py`
- 進度協定與 CLI 引擎相同（`PROGRESS:<n>:<phase>`），usage 記入 cost ledger（provider=`api`）

---

## 消費者版 UI（AlphaNote /app）

原本的 `index.html` 是頻道訂閱導向的 power-user 控制台，門檻高。
`/app` 是另一層手機優先的消費者介面，共用同一個後端與 pipeline，兩者並存。

| 路徑 | 給誰 | 檔案 |
|------|------|------|
| `/` | 依 `ALPHANOTE_DEFAULT_UI` 決定（**預設 `app`**） | — |
| `/app` | 消費者版 PWA | `static/app.html` |
| `/console` | 進階控制台（原本的，沒有被移除） | `static/index.html` |

要把根目錄換回舊控制台：`ALPHANOTE_DEFAULT_UI=console`。
portal 與 tunnel 都是連根目錄，所以改預設值就到處生效，不用改 portal 設定。

**gateway 前綴（重要）**：走 tunnel 時這個 app 掛在 `/alpha/` 底下，gateway 會把前綴
剝掉再轉給 server（alpha 不在 `baseAwareApps`）。所以 `app.html` 裡：
- manifest / icon 一律用**相對路徑**，絕對路徑會打到 gateway 根目錄拿到 portal 的東西
- 所有 API 呼叫都經過 `api()` / `post()`，兩者會補上從 `location.pathname` 推出的
  `BASE`（直連是 `''`，走 gateway 是 `/alpha`）。不補的話要靠 gateway 的 `__gw_app`
  cookie 猜 app，被別的分頁搶走就整頁壞掉
- **service worker 只在 `BASE === ''` 時註冊**。在 `/alpha/` 底下註冊會拿到整個
  gateway origin 的 scope，等於把 portal 和其他 app 一起劫持走

**新增模組**

| 檔案 | 職責 |
|------|------|
| `library_store.py` | FTS5 索引、閱讀狀態、回饋、問答紀錄（沿用同一個 `server_cache.sqlite3`）|
| `library_index.py` | 掃 vault + episodes → 切塊建索引；VTT 解析與「依據」溯源 |
| `library_routes.py` | `/api/library/*` — 上手狀態、貼連結、進度、搜尋、問答、回顧 |

**FTS5 用 trigram tokenizer**：unicode61 不斷中文詞，中文查詢會全部落空。
trigram 需要查詢 ≥ 3 字元，2 字以下自動退回 `LIKE`（`library_store.search_chunks`）。

**索引排除**：`_INDEX.md` 之類底線開頭的檔案，以及「同頻道影片 / 相關筆記」這種
純 wikilink 清單段落（`_is_link_list`）。不擋掉的話每篇筆記都會命中它連到的所有
筆記的關鍵字，搜尋與相關推薦會被洗爛。

**索引時機**：啟動時建一次，之後 `start_index_worker()` 每 10 分鐘補掃有變動的筆記
（夜間排程產生的新筆記靠這個進索引）；設定頁也可手動 `POST /api/library/reindex`。

**進度模型**（`library_routes.describe_progress`）：把 pipeline 內部 phase 對應到
五個使用者看得懂的步驟（取得來源 → 轉錄語音 → 整理重點 → 產生筆記 → 完成），
並依影片長度與是否需要 Whisper 估 ETA。有 CC 字幕時「轉錄語音」顯示為已略過。

**兩種模式**：
- `mode=quick`（快速摘要）：只用現成 CC 字幕 + Haiku，寫 `quick_summary.json`，**不寫進 vault**。需要 Anthropic API key。
- `mode=full`（完整筆記）：走既有 `_run_yt_note_pipeline`，`whisper="auto"`。

**依據溯源**：筆記章節標題的 `[mm:ss]` → `GET /api/library/evidence/{key}?ts=` →
回傳該時間點附近的逐字稿原文。YouTube 自動字幕是滾動式的（每個 cue 重帶上一行），
`_parse_vtt` 會逐行去重，否則原文會變成一段結巴的重複文字。

**主要端點**

| 端點 | 用途 |
|------|------|
| `GET /api/library/setup` | 上手狀態：引擎/yt-dlp/vault 是否就緒、支援來源、示範影片 |
| `GET /api/library/estimate?url=` | 貼連結後先估：長度、有無字幕、兩種模式的時間與費用 |
| `POST /api/library/add` | 單一入口 `{url, mode}` |
| `GET /api/library/progress/{job_id}` | 五步驟 + ETA + 失敗時的白話提示 |
| `GET /api/library/activity` | 首頁用：進行中 + 最近完成 |
| `GET /api/library/notes?view=today\|inbox\|later\|starred\|read\|all` | 清單（today 上限 5 篇）|
| `GET /api/library/search?q=` | 全文搜尋（片段命中聚合回筆記）|
| `POST /api/library/ask` | 跨筆記問答；沒有 API key 時降級成「有引用的搜尋結果」|
| `POST /api/library/notes/{key}/state` | 已讀 / 稍後 / 收藏 / 使用者標籤 |
| `POST /api/library/notes/{key}/feedback` | 使用者修正與回饋 |
| `GET /api/library/weekly-review` | 每週回顧 |

**PWA**：`manifest.webmanifest` + `sw.js`（只快取 app shell，`/api/` 一律走網路）
+ `icon-192/512.png`。manifest 有 `share_target`，手機分享進來會帶 `?url=`，
`boot()` 讀到就自動開始估算。

---

## 主題系統（兩個介面共用）

`static/theme.js` 是控制台與消費者版共用的唯一主題來源。兩邊 `<head>` 都同步載入它，
所以主題在第一次繪製前就套好，不會閃白。

| 偏好 | 行為 |
|------|------|
| `light` | **預設**。即使系統是暗色也維持亮色 —— 使用者的選擇要蓋過系統 |
| `dark` | 強制暗色 |
| `system` | 才回頭跟隨 `prefers-color-scheme`，並即時反應系統切換 |

- 存在 `localStorage['alphanote.theme']`，**兩個介面共用同一個 key**，在任一邊切換另一邊就跟著變；
  同時開兩個分頁時靠 `storage` 事件同步。
- 實際套用的是 `<html data-theme="light|dark">`。**兩邊的 CSS 都只看這個屬性，
  不准直接寫 `@media (prefers-color-scheme)`** —— 寫了就會蓋不掉使用者的選擇。
- 切換鈕：控制台 `#theme-btn`、消費者版 `#btn-theme`，都用 `AlphaTheme.bindButton()` 綁定，
  按一下循環「亮 → 暗 → 跟隨系統」，圖示自己更新。

**控制台的暗色是「純新增覆寫」**：`index.html` 既有的 CSS 一行都沒改，暗色全部寫在
`<style>` 尾端的 `:root[data-theme="dark"]` 區塊。所以亮色模式跟以前完全一樣，
暗色出問題也只會影響暗色。改暗色時請維持這個做法。

**品牌色**：兩邊都用 `#e60023`（暗色下提亮成 `#ff5c72`）。`--on-accent` 是實心按鈕上的
字色 —— 亮色是白字，暗色因為 accent 提亮了，白字會掉到 3.2 對比，所以改用深墨色 `#2b0a10`。

**對比檢查**：改配色後用 Playwright 跑一次對比稽核（計算時記得把半透明背景層層疊起來，
只取單層 `backgroundColor` 會誤判成 1.0）。目前暗色兩邊都是 0-1 項邊緣值。
**控制台亮色模式下的分類色籤（`.card-cat-badge` / `.cat-section-label`，顏色由 JS
`_catColor` 動態產生）對比只有 1.5-2.3，是既有問題，不是暗色改動造成的。**

---

## 統一版 UI（`/` — alphanote.html）

三個介面並存過渡期已結束：`/` 是統一版，舊的兩個都留著隨時可退。

| 路徑 | 內容 |
|------|------|
| `/` | **統一版**（預設）。`ALPHANOTE_DEFAULT_UI=console\|app` 可退回 |
| `/alphanote` | 同上，明確路徑 |
| `/console` | 原本的 power-user 控制台（未移除）|
| `/app` | 第一版消費者介面（未移除）|

**設計系統在 `design-system/alphanote/MASTER.md`** —— 由 ui-ux-pro-max 產生後人工覆寫
（工具依「Book & Reading Tracker」給了維多利亞襯線 + 粉紅，不適用於同時要跑儀表板的產品）。
採用 **Swiss Modernism 2.0**：12 欄網格、8px 基準、單一強調色、密度分級。
**改 UI 前先讀 MASTER.md，元件裡不要寫原始 hex。**

**五個目的地**（手機底部導覽上限 5）：今天 / 書庫 / 搜尋 / 來源 / 狀態。
「來源」= 原控制台的 YouTube + Podcast 訂閱；「狀態」= 任務佇列 + 費用 + 排程。
「狀態」的「調整排程設定」會開統一版自己的排程 sheet（`openScheduleSheet`，2026-09-06 從舊控制台搬過來），
不再跳回 `/console#settings/schedule`；只有 Prompt 編輯、費用圖表還留在進階控制台。
閱讀器與設定是共用疊層。

**密度分級**：桌機營運視圖密（表格列高、12px 字），閱讀視圖鬆（襯線、68ch 行寬）。
觸控目標只在 `@media (pointer:coarse)` 放大到 44px —— 桌機用滑鼠，維持密度。

**交付前一定要跑對比 + 觸控稽核**（亮暗 × 桌機手機 × 五個頁面 + 閱讀器）。
寫稽核腳本時注意兩個坑：
1. 半透明背景要**逐層合成**，只取單層 `backgroundColor` 會把 rgba 誤判成純色
2. `color(srgb 0.1 0.1 0.09 / 0.92)` 的分量是 **0-1 浮點**，而且 `srgb` 不是數字不會進 regex 的
   match array —— 用 `m[0..2]*255`，不是 `m[1..3]`

`--accent-ink` 是「壓在 `--accent-wash` 淺底上的字色」。亮色下直接用 `--accent`（#e60023）
只有 4.2 對比，過不了 AA，所以另立一個深紅 #c1001d；暗色下兩者相同。

### 統一版閱讀器：筆記 / 對照 / 逐字稿 / 編輯

閱讀器頂端是 `筆記 | 對照 | 逐字稿` 三段切換，右側鉛筆是編輯。三個對應端點：

| 端點 | 用途 |
|------|------|
| `GET /api/library/notes/{key}/raw` | 編輯用的完整原文（含 frontmatter）|
| `PATCH /api/library/notes/{key}` | 存回 .md **並直接用送進來的內容更新索引** |
| `GET /api/library/notes/{key}/transcript` | 原始逐字稿（讀專案內檔案，不受 vault 存取問題影響）|

**路由順序有坑**：這三條必須宣告在 `GET /api/library/notes/{key:path}` catch-all **之前**。
`path` 轉換器是貪婪的 `.*`，先宣告 catch-all 的話 `/raw`、`/transcript` 會被吃進 key
變成 `yt:xxx/raw`，然後回 404。

**存檔不回頭讀檔**：`update_note_content()` 用使用者送上來的 markdown 直接更新
`raw` / `body` / `summary` / FTS。因為 launchd 讀 vault 會間歇性 EDEADLK，
存完馬上重讀很可能失敗，索引就會跟畫面對不起來。已驗證存檔後
磁碟檔案、`/raw`、詳情、全文搜尋四邊同步。

`library_notes` 有兩個內容欄：`body`（去掉 frontmatter，給閱讀與 FTS）
與 `raw`（完整原文，給編輯）。

**編輯器是所見即所得（2026-10-06）**：`static/note-editor.js` 包 Toast UI Editor 3.2.2
（檔案 vendor 在 `static/vendor/toastui/`，第一次按編輯才載入，連同 `marked.min.js`）。
- frontmatter 不進編輯器，放在「屬性」欄原樣保留；沒改就逐位元組沿用。
- **編輯器輸出會整份重新排版**（`-` 變 `*`、表格補空白），所以存檔走 `mergeMarkdown()`：
  用 marked lexer 切區塊、比對渲染後 HTML，沒變的區塊（含區塊間空行）沿用原文，
  只有改過的區塊換成編輯器輸出並 `tidy`（`*`→`-`、拿掉 `\[` 跳脫）。
  沒動的筆記存出來跟原檔**位元組完全相同**，wikilink / `![[內嵌]]` / callout 不會被改寫。
  改這段邏輯後要重跑「開編輯器 → 不改 → `NoteEditor.result()` 應等於 `/raw`」的往返測試。
- 貼圖被擋（`addImageBlobHook` 回 false 並提示）：預設會變 base64 塞進 .md。
- ⌘S 儲存；有未存修改時 Esc／取消會先 confirm。

### 對照模式（筆記 ↔ 逐字稿）

`#reader` 身上掛 `mode-note` / `mode-split` / `mode-tx` 三選一，三種版面**共用同一個
`#r-tx`**，逐字稿只渲染一次，切版面不重畫：

| 版面 | ≥960px | <960px |
|------|--------|--------|
| `mode-note` | 筆記單欄（`#reader` 自己捲）| 同左 |
| `mode-split` | 左筆記（`#r-main` 自己捲）／右逐字稿，中間 `#r-grip` 可拖 | 逐字稿變**下抽屜**（fixed 在 `#rdock` 上方），筆記照常在 `#reader` 捲 |
| `mode-tx` | 逐字稿單欄 | 同左 |

**兩側對位靠 h3 的時間碼**。`mdToHtml` 把 `### 3. [12:34](url) 標題` 的時間碼渲染成
`.why[data-ts]`，`collectAnchors()` 把這些 h3 收成 `NOTE_ANCHORS`（`{el, ts, sec}`）：

- 捲筆記 → `syncFromNote()` 找出視窗頂端往下 96px 命中的章節，把該章節到下一章節之間的
  逐字稿列加上 `.in`（色帶），並捲過去
- 點逐字稿某一列 → `revealNoteFor()` 反向找章節，把筆記捲過去
- 章節旁的按鈕在單欄是「看依據」（原地展開 `evidence`），在對照模式改成「對照原文」
  （直接在右欄定位），由 `refreshWhyLabels()` 換字

**約一成的筆記沒有時間碼**（h3 是純標題），這時 `NOTE_ANCHORS` 是空的：並排照樣可用，
但會隱藏「跟著捲動」開關、在逐字稿頂端說明對不了位，改用搜尋找句子。沒有逐字稿的筆記
則直接 disable 掉 `對照` / `逐字稿` 兩個分頁。

**localStorage**（都在 `an.` 前綴下）：`rmode` 上次用的版面（首次進入 ≥960px 預設 `split`）、
`txw` 分欄寬、`txh` 抽屜高、`txfollow` 跟著捲動開關。

**捲軸打架的防呆**：程式捲逐字稿前先記 `TX_PROG`，`#tx-scroll` 的 scroll handler 在
700ms 內不算「使用者自己捲」；使用者真的捲過之後 1.2 秒內不搶捲軸（`TX_TOUCHED`）。

鍵盤：`\` 開關對照、`Esc` 照舊（編輯中只退出編輯）、`#r-grip` 可 focus 後用左右方向鍵調欄寬。

`@media (max-width:560px)` 把工具列的字體與分享兩顆收進「更多」sheet，
不然 390px 下塞不下「返回 + 三個分頁 + 五顆 icon」。

### 觸控目標的例外

`@media (pointer:coarse)` 把所有控制項放大到 44px，但 **WCAG 2.5.5 明文豁免
「句子中的行內文字連結」** —— 筆記內文裡的 markdown 連結、meta 列的「看原始來源」
不必也不該撐到 44px。寫稽核腳本時要把 `.prose` / `p` / `li` 裡的 `<a>` 排除，
否則會被一堆假警報淹沒。

---

## 頻道 label（channel property + #頻道/xxx）

筆記本來就按頻道分資料夾（`影片筆記/<頻道>/`、`Podcast/<節目>/notes/`），但
frontmatter 只有 `source:`，Obsidian 的 tag pane / graph / Bases 抓不到頻道這個維度。
現在每篇筆記多兩樣東西：

```yaml
source: "AI Engineer"
channel: "AI Engineer"      # 給 Dataview / Bases group by
tags:
  - 頻道/AI-Engineer         # 給 tag pane / graph / #tag 搜尋
  - 影片筆記
```

**slug 規則只有一份**：`server/channel_label.py` 的 `channel_tag()`。
Obsidian 的 tag 不能有空白，也不吃 `, & ' "`，而頻道名幾乎都有
（`No Priors AI, Machine Learning, Tech, & Startups`、`Lenny's Podcast`）。
撇號直接吃掉、其餘非 `\w` 折成 `-`。**新增產生 tag 的地方一律呼叫它**，
自己再寫一套 sanitize，同一個頻道就會在 vault 裡長出兩種 tag。

| 檔案 | 用途 |
|------|------|
| `server/channel_label.py` | `channel_tag()` / `channel_slug()` / `channel_folder()`，三條流程共用 |
| `transcript-note/scripts/generate_note.py` | YouTube 筆記寫 `channel:` + tag，資料夾名改用 `channel_folder()` |
| `scripts/generate_note.py` | Podcast 筆記同上。舊版把含空白的節目名當 tag（`- Gooaye 股癌`），Obsidian 會在空白處斷成兩個 tag，已換掉 |
| `scripts/backfill_channel_labels.py` | 回填既有筆記 + 重組待看清單 |

**新註冊的 Podcast 也會有自己的資料夾**：`podcast_routes.add_podcaster` 以前把
`note_dir` 設成平鋪的 `投資/` 或 `AI Knowledge/`，跟既有三檔 config 的
`Podcast/<節目>/notes` 不一致，等於新節目沒有頻道這層。已改成一致。

### 待看清單改成 頻道 → 主題 兩層

```markdown
## 🆕 本週新增（2026/08/31 – 09/06）

### AI Engineer
#### AI Agent 工程
- [ ] [[某篇筆記]]
```

主題（`reading_list_category`）是 LLM 每次自由生成的字串，`## 🆕` 底下已經長出 40 幾個
header，包含「產業與策略 / 产业与策略 / 産業與策略」這種近似重複；頻道則是 config 裡
註冊過的封閉集合，當第一層穩定得多。

插入邏輯在 `reading_list.insert_into_week_lines()`，只動 `## 🆕` 區塊，
`## 📅 上週` 的歷史原樣保留（回填腳本加 `--all-weeks` 才會一起重組）。
`add_entry()` 的 entry 多一個 `channel` 欄位；**pending queue 裡的舊條目沒有這個 key，
`entry.get("channel", "")` 會讓它落到「未分類」**，不會炸掉。

### 回填

vault 的 .md 是 dataless 佔位檔，背景行程讀既有檔會 EDEADLK，**回填一定要從一般
終端機跑**（互動 shell 才會觸發 materialize）。單篇讀寫失敗只計入 `failed`，不中斷整批。

```bash
cd alpha_note
python3 scripts/backfill_channel_labels.py --dry-run   # 先看會改什麼
python3 scripts/backfill_channel_labels.py            # 寫入（idempotent，可重跑）
python3 scripts/backfill_channel_labels.py --all-weeks # 連 📅 上週 一起重組
```

`--dry-run` 掃 468 篇要跑好幾分鐘，慢的是 materialize 不是腳本。

---

## ⚠️ launchd 讀不到 vault（EDEADLK）

**server 跑在 launchd 底下讀 `~/Documents/arthurwang_DB` 會丟
`OSError: [Errno 11] Resource deadlock avoided`**，132 篇筆記全部讀取失敗；
同樣的程式碼從一般終端機跑則 132 篇全部成功。這是 macOS TCC 對 launchd 服務的限制。

影響過的地方：
- `/api/reading-status` 間歇性 500
- 統一版閱讀器每次開筆記都 500（**已修**）

**已採取的對策**：
1. `library_notes.body` 欄位在**索引時**就把整篇內文存進 SQLite（`server/data/` 一定讀得到），
   `/api/library/notes/{key}` 優先讀 DB，讀不到才回頭讀檔並回 503 而不是 500。
2. `reindex()` 的清理步驟加了保護：掃到 0 筆、或一次要刪掉超過一半，就跳過不刪 ——
   否則一次 TCC 故障會把整個索引洗掉。
3. 讀取失敗不再靜默，會回在 `reindex` 結果的 `failed` / `failed_sample` 並印進 log。

**維運方式**：server 自己的背景索引在 launchd 下會 0 筆寫入，需要時從終端機手動跑：

```bash
cd alpha_note/server && python3.10 library_index.py          # 只補有變動的
cd alpha_note/server && python3.10 library_index.py --force  # 全部重建
```

根治要嘛給 server 完整磁碟存取權（依過往經驗不可靠），要嘛把 vault 鏡像到
`~/.arthur-digest/` 之類 launchd 讀得到的位置（stock-radar 市場日報就是這樣解的）。

### 成因補充：dataless 佔位檔

vault 的 .md 幾乎全部是 **dataless 佔位檔**（`ls -lO` 顯示 `dataless`，`st_blocks == 0`，
內容不在本機）。`~/Documents` 曾經掛過 iCloud，Finder 還留著 `FXDetachedDocumentsProviderID`，
但 `brctl` 已經回「outside of any CloudDocs app library」，加上磁碟長期 98% 滿，
檔案會一直被清回佔位狀態。

關鍵不對稱（2026-08-25 夜間排程就是敗在這裡）：

| 操作 | 需要 materialize？ | 背景行程 |
|------|-------------------|---------|
| 寫**新**檔（generate_note.py）| 否 | ✅ 成功 |
| 列目錄檔名（`glob`）| 否 | ✅ 成功 |
| 讀**既有**檔（update_reading_list.py / update_index.py / library_index）| 是 | ❌ EDEADLK |

所以「筆記寫得出來、清單卻沒進去」不是矛盾，是同一個病灶的兩面。
互動式 shell 讀同一個檔會觸發 materialize 因而成功 —— 這也是為什麼手動跑都好好的。

### 已加固（2026-08-26）

`server/vault_io.py` 把 EDEADLK 包成 `VaultUnavailable`，並提供本機 pending queue
（`~/.alpha-note/`，在 vault 外，背景行程一定寫得進去）。
`server/reading_list.py` 是待看清單讀寫的**唯一**實作，YouTube 與 Podcast 兩條
pipeline 共用（以前各有一份複製，修一邊另一邊還是壞的）。

| 檔案 | 行為 |
|------|------|
| `transcript-note/scripts/update_reading_list.py` | 讀不到 → 條目排進 pending queue、寫 `reading_list_pending.txt` marker、**exit 0**；下次成功時自動補寫。手動補：`--flush` |
| `scripts/update_reading_list.py`（Podcast）| 同上，共用 `reading_list.add_entry()` |
| `transcript-note/scripts/update_index.py` | 讀不到 → 警告後 exit 0（索引是可重建的衍生資料）。支援 `NOTE_DATE` 覆寫日期 |
| `transcript-note/scripts/finalize.sh` | Step 6 / 6b 各自獨立失敗（以前共用 `set -e`，Step 6 一掛連 6b 和報告都不跑），有失敗回 exit 2 |
| `server/youtube_routes.py` | 看到 marker 就把 job phase 標成 `完成（清單待補）`，不再靜默標「完成」 |
| `scripts/add_reading_week.py` | 每週一輪替待閱讀清單，改用 vault_io，失敗時明確報錯而非 traceback |

**為什麼以前完全看不出來**：`claude` provider 是讓 claude CLI 自己 `bash finalize.sh`，
finalize 的非零 exit 不會回傳給 `analyze.py`，`claude -p` 照樣 exit 0，
job 就標成「完成」。排程摘要顯示 8 篇「完成」，實際上 8 篇都沒進清單。

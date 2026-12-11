# AlphaNote

> 把來不及看完的影片與 Podcast，轉成可搜尋、可引用、可回顧的個人知識庫。

<p align="center">
  <img src="server/static/icon-192.png" alt="AlphaNote logo" width="88" />
</p>

<p align="center">
  <strong>Local-first AI knowledge workspace for long-form audio and video.</strong><br />
  擷取來源、轉錄內容、生成結構化筆記，並同步保存到你的 Obsidian Vault。
</p>

<p align="center">
  <img alt="Python 3.10" src="https://img.shields.io/badge/Python-3.10-3776AB?logo=python&logoColor=white" />
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-Backend-009688?logo=fastapi&logoColor=white" />
  <img alt="PWA" src="https://img.shields.io/badge/PWA-Ready-5A0FC8?logo=pwa&logoColor=white" />
  <img alt="Obsidian" src="https://img.shields.io/badge/Obsidian-Compatible-7C3AED?logo=obsidian&logoColor=white" />
</p>

---

## AlphaNote 是什麼？

AlphaNote 是一套以個人知識庫為核心的 YouTube 與 Podcast 筆記系統。你可以貼上一個連結，或訂閱常看的頻道；AlphaNote 會處理來源擷取、字幕／語音轉錄、AI 分析、Markdown 筆記生成與全文索引，最後把內容放回你掌控的 Obsidian Vault。

它不是另一個封閉的「稍後閱讀」服務。原始筆記是可攜的 Markdown、索引儲存在本機 SQLite，生成引擎也能依需求切換 Claude CLI、Codex CLI 或 Anthropic API。

### 核心能力

- **一個入口處理長內容**：支援 YouTube URL、YouTube 頻道與 Podcast RSS。
- **字幕優先、Whisper 補位**：優先使用現成 CC 字幕，沒有字幕時再進行語音轉錄。
- **結構化 AI 筆記**：輸出摘要、章節、關鍵洞見、時間碼、風險與行動建議。
- **筆記與原文對照**：閱讀時同步檢視逐字稿，從結論回到時間碼與原始依據。
- **本機全文搜尋**：以 SQLite FTS5 建立可搜尋的個人知識庫，中文短詞另有相容處理。
- **知識庫問答**：跨筆記搜尋與提問；即使沒有 API key，也能降級為附引用的搜尋結果。
- **閱讀工作流**：支援未讀、稍後、收藏、標籤、回顧與 Markdown 編輯。
- **自動化處理**：提供頻道刷新、自動逐字稿、夜間筆記排程、失敗重試與通知。
- **跨裝置介面**：統一版 UI 響應桌機、平板與手機，並提供 PWA 安裝與分享入口。

## UI 導覽

### 今天：從收集到閱讀的工作台

「今天」集中顯示貼連結入口、處理中的任務、今日待讀與最近加入的筆記。卡片直接呈現來源、閱讀時間、核心主張與標籤，讓使用者不必先打開全文才能決定要讀什麼。

![AlphaNote 今天頁面](docs/images/alphanote-dashboard.jpg)

### 五個主要目的地

| 入口 | 用途 |
|---|---|
| **今天** | 貼上連結、追蹤進度、挑選今日待讀與最近加入內容 |
| **書庫** | 瀏覽全部筆記，依未讀、稍後、收藏、頻道與標籤篩選 |
| **搜尋** | 全文搜尋筆記，或向整個個人知識庫提問 |
| **來源** | 管理 YouTube 頻道與 Podcast 訂閱、查看節目並批次產生筆記 |
| **狀態** | 查看任務佇列、生成費用、排程與執行紀錄 |

### 閱讀器：筆記、逐字稿與依據並排

閱讀器提供「筆記 / 對照 / 逐字稿」三種模式。桌機版能將整理後的筆記與原始逐字稿並排，章節時間碼可雙向定位；手機版則改用下抽屜，保留完整閱讀空間。筆記可直接編輯，未修改區塊會盡量保留原始 Markdown 格式。

![AlphaNote 筆記與逐字稿對照閱讀器](docs/images/alphanote-reader.jpg)

### 手機版與 PWA

窄螢幕會切換為五項底部導覽、單欄卡片與適合觸控的操作尺寸。PWA manifest 也提供系統分享入口，從 YouTube 分享連結後可以直接進入估算與生成流程。

<p align="center">
  <img src="docs/images/alphanote-mobile.jpg" alt="AlphaNote 手機版" width="390" />
</p>

## 工作流程

```mermaid
flowchart LR
    A[YouTube / Podcast RSS] --> B{有可用字幕？}
    B -- 有 --> C[擷取 CC / VTT]
    B -- 無 --> D[faster-whisper 轉錄]
    C --> E[正規化逐字稿]
    D --> E
    E --> F{筆記生成引擎}
    F --> G[Claude CLI]
    F --> H[Codex CLI]
    F --> I[Anthropic API]
    G --> J[結構化 analysis.json]
    H --> J
    I --> J
    J --> K[Markdown + 時間碼]
    K --> L[Obsidian Vault]
    K --> M[SQLite FTS5 索引]
    M --> N[搜尋 / 問答 / 回顧]
    L --> O[AlphaNote 閱讀器]
    N --> O
```

## 快速開始

### 1. 前置需求

- Python **3.10**
- `yt-dlp`
- `ffmpeg`
- 一個可寫入的 Obsidian Vault 或一般 Markdown 目錄
- 至少一種筆記生成方式：Claude CLI、Codex CLI，或 Anthropic API key
- 選用：`faster-whisper`（來源沒有字幕時才需要）

macOS 可先安裝系統工具：

```bash
brew install python@3.10 yt-dlp ffmpeg
```

### 2. 建立 Python 環境

```bash
git clone <your-repository-url> alphanote
cd alphanote

python3.10 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install fastapi "uvicorn[standard]"
```

依你要使用的能力安裝選用套件：

```bash
# Anthropic API provider
pip install anthropic

# 遠端 OpenAI Whisper transcription
pip install openai

# 本機語音轉錄
pip install faster-whisper
```

### 3. 設定環境變數

```bash
cp .env.example .env
```

至少修改 `VAULT_ROOT`，指向你的 Obsidian Vault：

```dotenv
VAULT_ROOT=/absolute/path/to/your/Obsidian/Vault
```

如果使用 Anthropic API，也可以在 `.env` 設定 `ANTHROPIC_API_KEY`；或啟動後到 AlphaNote 設定頁輸入。設定頁保存的 key 位於已被 Git 忽略的 `server/data/`。

### 4. 啟動

```bash
cd server
bash run.sh
```

開啟 [http://localhost:7654](http://localhost:7654)。健康檢查位於 `GET /api/health`。

> `run.sh` 會載入專案根目錄或 `server/` 下的 `.env`，並在啟動前釋放指定連接埠。若不希望腳本管理既有 listener，可在 `server/` 直接執行 `python3.10 main.py`。

## 生成引擎

| Provider | 適合情境 | 需求 |
|---|---|---|
| `claude` | 使用既有 Claude Code 訂閱與 agentic 生成流程 | 已安裝並登入 Claude CLI |
| `codex` | 以 Codex CLI 產生分析 JSON，再由本機完成後處理 | 已安裝並登入 Codex CLI |
| `api` | 需要可預測的 API 呼叫與 streaming 進度 | `anthropic` 套件與 API key |

可在 UI 的「設定 → 生成模型」切換，或透過 `NOTE_GENERATION_PROVIDER` 指定預設 provider。

## 設定參考

| 變數 | 預設值 | 說明 |
|---|---:|---|
| `HOST` | `0.0.0.0` | FastAPI 綁定地址；只在本機使用時建議設為 `127.0.0.1` |
| `PORT` | `7654` | Web UI 與 API port |
| `VAULT_ROOT` | `~/Documents/arthurwang_DB` | Obsidian Vault 根目錄 |
| `YT_NOTE_DIR` | `$VAULT_ROOT/影片筆記` | YouTube 筆記輸出目錄 |
| `READING_LIST_PATH` | `$VAULT_ROOT/待看影片與Podcast清單.md` | 閱讀清單 Markdown 路徑 |
| `NOTE_GENERATION_PROVIDER` | UI 設定或 `claude` | `claude`、`codex`、`api` |
| `ANTHROPIC_API_KEY` | — | Anthropic API provider 使用的 key |
| `OPENAI_API_KEY` | — | 遠端 Whisper transcription 使用的 key |
| `ALPHANOTE_DEFAULT_UI` | `unified` | 根路徑 UI：`unified`、`app`、`console` |
| `YT_CACHE_TTL_SECONDS` | `21600` | YouTube 遠端快取有效時間（秒） |
| `YT_REFRESH_INTERVAL_SECONDS` | `3600` | 背景頻道刷新檢查間隔；`0` 表示停用 |
| `YT_AUTO_TRANSCRIPT` | `1` | 是否啟用自動逐字稿 worker |
| `YT_AUTO_TRANSCRIPT_INTERVAL_SECONDS` | `3600` | 自動逐字稿掃描間隔（秒） |
| `CODEX_MAX_CONCURRENT` | `1` | Codex provider 最大同時工作數 |

完整範例請見 [`.env.example`](.env.example)。Podcast 訂閱設定位於 [`config/podcasts.json`](config/podcasts.json)，YouTube 頻道設定位於 [`transcript-note/config/channels.json`](transcript-note/config/channels.json)。

## 介面路徑

| 路徑 | 介面 |
|---|---|
| `/` | 統一版 AlphaNote（預設） |
| `/alphanote` | 統一版 AlphaNote 的明確路徑 |
| `/app` | 第一版消費者 PWA（保留以便相容） |
| `/console` | 進階控制台（來源與營運管理） |
| `/docs` | FastAPI 自動產生的 OpenAPI 文件 |

## 架構

AlphaNote 使用單一 FastAPI 程序提供 API 與靜態前端，並啟動數個背景 worker 處理頻道刷新、自動逐字稿、夜間排程與知識庫索引。所有 UI 共用同一套後端與資料來源。

| 層級 | 技術與責任 |
|---|---|
| UI | Vanilla HTML/CSS/JavaScript、PWA、響應式統一版閱讀介面 |
| API | FastAPI routers：library、YouTube、Podcast、reading、settings |
| Pipeline | `yt-dlp`、VTT parser、faster-whisper、可切換 AI provider |
| Storage | Obsidian Markdown、SQLite cache、FTS5 搜尋索引、JSON runtime settings |
| Automation | 背景 refresh、排程生成、quota retry、Telegram 通知 |

### 專案結構

```text
alpha_note/
├── server/
│   ├── main.py                  # FastAPI 入口與 UI routes
│   ├── library_*.py             # 索引、搜尋、問答與閱讀狀態
│   ├── youtube_*.py             # YouTube 擷取、快取與生成 pipeline
│   ├── podcast_*.py             # Podcast RSS、下載與生成 pipeline
│   ├── schedule_store.py        # 夜間排程、catch-up 與 retry state
│   └── static/
│       ├── alphanote.html       # 統一版 UI
│       ├── note-editor.js       # Markdown 所見即所得編輯器整合
│       ├── theme.js             # 亮色 / 暗色 / 系統主題
│       └── manifest.webmanifest # PWA metadata
├── scripts/                     # Podcast 下載、轉錄、分析與筆記生成
├── transcript-note/             # YouTube transcript 與 note pipeline
├── config/                      # Podcast 訂閱設定
├── design-system/alphanote/     # UI design system 與頁面規格
├── data/                        # Podcast episode 工作目錄
└── docs/images/                 # README UI 展示圖
```

## 主要 API

| Endpoint | 用途 |
|---|---|
| `GET /api/health` | 服務健康檢查 |
| `GET /api/library/setup` | 檢查 provider、yt-dlp、Vault 與支援來源是否就緒 |
| `GET /api/library/estimate?url=` | 加入來源前估算時間、字幕與生成方式 |
| `POST /api/library/add` | 以 `{url, mode}` 建立快速摘要或完整筆記任務 |
| `GET /api/library/progress/{job_id}` | 查詢五階段進度、ETA 與錯誤說明 |
| `GET /api/library/notes` | 依 today、inbox、later、starred、read、all 取得筆記 |
| `GET /api/library/search?q=` | 全文搜尋並聚合命中片段 |
| `POST /api/library/ask` | 對個人知識庫提問 |
| `GET /api/podcasters` | 取得 Podcast 訂閱與集數 |
| `GET /api/youtube/channels` | 取得 YouTube 頻道與影片 |
| `GET /api/jobs` | 查看目前背景工作狀態 |
| `GET /api/settings/schedule` | 取得夜間生成排程與下一次執行時間 |

互動式完整規格請在服務啟動後開啟 `/docs`。

## 資料與隱私

- 生成後的正式筆記寫入你指定的 Vault；AlphaNote 不要求專屬雲端儲存。
- 逐字稿、下載檔案、SQLite cache、runtime settings 與 API keys 已由 `.gitignore` 排除。
- `server/data/` 可能包含敏感設定與處理紀錄，請勿手動加入版本控制。
- 預設 `HOST=0.0.0.0` 會讓同網路裝置存取服務。若只在本機使用，請在 `.env` 設為 `HOST=127.0.0.1`。
- 產生內容可能有誤；閱讀器保留原始來源、時間碼與逐字稿對照，重要結論仍應回到來源確認。

## 設計原則

統一版 UI 採用 **Swiss Modernism 2.0**：單一品牌強調色、12 欄網格、8px 間距基準，以及依情境調整的資訊密度。營運頁面維持高密度，長文閱讀則限制在舒適行寬並使用襯線內文。

完整設計 token、斷點、互動與可及性規範請見 [`design-system/alphanote/MASTER.md`](design-system/alphanote/MASTER.md)。

## 開發備註

- macOS 內建 Bash 3.2，不要在 shell scripts 使用 `mapfile` 或 associative arrays。
- UI 修改後至少驗證亮／暗色、桌機／手機，以及五個主要頁面與閱讀器。
- Gateway 部署在子路徑時，前端 API 需經由現有 base-aware helpers；不要直接寫死根路徑。
- Library FTS 使用 trigram tokenizer；兩字以下查詢會降級為 `LIKE`。
- 變更筆記路由時，`/raw` 與 `/transcript` 必須宣告在 `{key:path}` catch-all 之前。

更深入的 pipeline 與維護說明請見 [`server/README.md`](server/README.md) 與 [`CLAUDE.md`](CLAUDE.md)。

## 專案狀態與授權

AlphaNote 目前是持續迭代中的個人知識系統。Repository 尚未提供開源授權檔；在加入 `LICENSE` 前，請勿假設程式碼可被再散布或商業使用。

# AlphaNote — Design System Master

> 建立頁面時先看 `design-system/alphanote/pages/<page>.md`；存在就以它為準，否則遵循本檔。

**Project:** AlphaNote
**Generated:** 2026-08-24（ui-ux-pro-max 產生後人工覆寫）
**Design Dials:** Variance 4/10（Balanced）| Motion 3/10（Subtle）| Density 7/10 → 營運視圖 8、閱讀視圖 4

---

## 為什麼覆寫工具的預設輸出

工具依「Book & Reading Tracker」給了 Cormorant Garamond / Crimson Pro + 粉紅強調色。
兩點不適用：

1. **這個產品有一半是營運儀表板**（訂閱、任務佇列、費用）。維多利亞書卷風的顯示字體
   在資料密集表格上完全撐不住。
2. **粉紅會丟掉既有品牌識別**。`#e60023` 已經是這個產品的顏色。

改採 `--domain style` 查到的 **Swiss Modernism 2.0**（WCAG AAA、Light/Dark 皆 Full、
複雜度 Low、Best For 明列 SaaS + editorial + documentation）。它是唯一同時服務兩半的風格：
嚴格網格撐得起密集營運視圖，字級層次與留白撐得起長文閱讀。而且它的規則本身就要求
**single accent only** —— 正好保住 `#e60023`。

閱讀介面疊上 **Editorial Grid / Magazine** 的排版規則（襯線內文、限制行寬、pull quote）。

---

## 核心決策：一個系統，密度分級

兩套 UI 的根本問題不是配色，是**兩套資訊架構**。統一後只有一組導覽、一套網格、一套字級，
差別只在**密度**：

| 視圖 | 密度 | 基準 |
|------|------|------|
| 來源 / 狀態（營運） | 8/10 | `--space` 8-32px，表格列高 36px，字級 12-14 |
| 今天 / 書庫（瀏覽） | 6/10 | `--space` 12-40px，卡片 |
| 閱讀（單篇筆記） | 4/10 | `--space` 16-64px，行寬 68ch，襯線 |

---

## 資訊架構

五個主要目的地（手機底部導覽上限 5，符合 `bottom-nav-limit`）：

| # | 名稱 | 內容 | 取代原本的 |
|---|------|------|-----------|
| 1 | 今天 | 貼連結、進行中任務、今日待讀、訂閱來源的新影片 | `/app` 首頁 |
| 2 | 書庫 | 全部筆記；未讀/稍後/收藏/標籤/來源篩選 | `/app` 書庫 + 控制台 Notes |
| 3 | 搜尋 | 全文搜尋 + 問我的知識庫 | `/app` 搜尋 |
| 4 | 來源 | YouTube 頻道 + Podcast 訂閱管理、影片清單、批次產生 | 控制台 YouTube/Podcast |
| 5 | 狀態 | 任務佇列、費用、排程 | 控制台 通知/費用 |

閱讀器是**共用**的疊層，從任何清單進入。設定是共用的 sheet。

---

## 色彩

單一強調色 + 中性紙墨底。**元件裡不准寫原始 hex**，一律用 token。

### 亮色（預設）

| Role | Hex | Token |
|------|-----|-------|
| Accent（唯一強調色） | `#e60023` | `--accent` |
| On accent | `#ffffff` | `--on-accent` |
| Background | `#fbfbf9` | `--bg` |
| Surface | `#ffffff` | `--surface` |
| Surface sunken | `#f4f4f1` | `--surface-2` |
| Border | `#e3e2dc` | `--line` |
| Text | `#111110` | `--text` |
| Text secondary | `#55534d` | `--text-dim` |
| Text tertiary | `#7a7770` | `--text-mute` |

### 暗色

| Role | Hex | 備註 |
|------|-----|------|
| Accent | `#ff5c72` | 提亮才夠對比 |
| On accent | `#2b0a10` | accent 提亮後白字只有 3.2，改深墨 |
| Background | `#141311` | |
| Surface | `#1c1b18` | |
| Surface sunken | `#232120` | |
| Border | `#33302b` | |
| Text | `#f2f0ec` | |
| Text secondary | `#b2ada4` | |
| Text tertiary | `#8d887f` | AA 於 surface 上 |

狀態色（成功/警告/危險）不可只靠顏色傳達 —— 一律**顏色 + 圖示或文字**（`color-only` 規則）。

---

## 字體

Swiss = 中性 grotesque。內文閱讀才切襯線。

- **UI**：`Inter`（已載入）→ `-apple-system` → `PingFang TC` / `Noto Sans TC`
- **閱讀內文**：`Noto Serif TC` / `Songti TC` / Georgia
- **數字/代碼**：`ui-monospace, SFMono-Regular, Menlo`（費用、token 數要等寬對齊）

### 字級（模組化，禁止隨手寫尺寸）

| Token | px | 用途 |
|-------|----|------|
| `--fs-2xs` | 11 | 標籤、徽章 |
| `--fs-xs` | 12 | 次要資訊、表格 |
| `--fs-sm` | 13 | 密集介面內文 |
| `--fs-base` | 15 | 一般內文 |
| `--fs-md` | 17 | 閱讀內文 |
| `--fs-lg` | 20 | 區塊標題 |
| `--fs-xl` | 26 | 頁面標題 |
| `--fs-2xl` | 34 | 閱讀標題 |

行高：介面 1.45 / 閱讀 1.8。行寬上限 **68ch**。

---

## 網格與間距

8px 基準單位，12 欄網格。

`--sp-1:4 --sp-2:8 --sp-3:12 --sp-4:16 --sp-5:24 --sp-6:32 --sp-7:48 --sp-8:64`

### 斷點

| 名稱 | 寬度 | 導覽 |
|------|------|------|
| mobile | <768 | 底部 tab bar（5 個） |
| tablet | 768-1023 | 左側 icon rail |
| desktop | ≥1024 | 左側 rail + 文字 |
| wide | ≥1440 | 內容欄上限 1400px |

---

## 動效（Motion 3/10 — Subtle）

- 時長 150-300ms，easing `cubic-bezier(.2,.8,.2,1)`
- 只動 `transform` / `opacity`，**不准動 width/height**
- 清單進場 stagger 每項 0.02-0.03s，超過 10 項不要再加延遲
- **必須** `@media (prefers-reduced-motion: reduce)` 全部關掉

---

## 硬性檢查（交付前）

- [ ] 對比 4.5:1（次要文字也要），亮暗都量過
- [ ] 圖示一律 SVG，**不准用 emoji 當圖示**
- [ ] 觸控目標 ≥44×44px，間距 ≥8px
- [ ] 所有可點元素 `cursor:pointer` + 可見 focus ring（不准 `outline:none` 不補）
- [ ] 鍵盤可完整操作；Esc 關閉疊層
- [ ] 固定導覽不遮內容（body 補等高 padding）
- [ ] 375 / 768 / 1024 / 1440 都試過，無水平捲動
- [ ] 圖片 `loading="lazy"` + 預留尺寸（CLS < 0.1）
- [ ] 載入有回饋（skeleton），錯誤訊息在欄位旁
- [ ] `prefers-reduced-motion` 尊重

## 不要做

- 裝飾性動畫、僅靠 hover 才能發現的功能
- 兩種以上強調色
- 表格塞進手機不換版
- 用顏色單獨表達狀態

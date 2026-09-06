"""待看影片與Podcast清單.md 的讀寫邏輯 —— YouTube 與 Podcast 兩條 pipeline 共用。

以前兩邊各有一份幾乎相同的複製，修一邊另一邊還是壞的。清單本身在 vault 裡，
背景排程可能讀不到（dataless 佔位檔 → EDEADLK），所以 add_entry() 讀不到時會
把條目排進本機 pending queue，下次成功時自動一起補寫。
"""

from __future__ import annotations

import os
import re
from datetime import date, timedelta
from pathlib import Path

from vault_io import VaultUnavailable, clear_pending, load_pending, queue_pending, read_text, write_text

PENDING_KIND = "reading_list"
UNCATEGORIZED = "未分類"


def default_path() -> str:
    vault = os.environ.get(
        "VAULT_ROOT", os.path.join(os.path.expanduser("~"), "Documents", "arthurwang_DB")
    )
    return os.environ.get("READING_LIST_PATH", os.path.join(vault, "待看影片與Podcast清單.md"))


def week_header(today: date) -> str:
    monday = today - timedelta(days=today.weekday())
    sunday = monday + timedelta(days=6)
    return (
        f"## 🆕 本週新增（{monday.year}/{monday.month:02d}/{monday.day:02d}"
        f" – {sunday.month:02d}/{sunday.day:02d}）"
    )


def rotate_week(content: str, today: date) -> str:
    """🆕 區塊不是本週的話，降級成 📅 上週，並在它前面開一個新的 🆕。"""
    monday = today - timedelta(days=today.weekday())
    this_week = week_header(today)

    current = re.search(r'## 🆕 本週新增（[^）]+）', content)
    if current:
        m = re.search(r'(\d{4})/(\d{2})/(\d{2})', current.group(0))
        if m and date(int(m.group(1)), int(m.group(2)), int(m.group(3))) == monday:
            return content  # 已經是本週

        existing = current.group(0)
        m2 = re.search(r'（(\d{4}/\d{2}/\d{2} – \d{2}/\d{2})）', existing)
        last_week = f"## 📅 上週（{m2.group(1) if m2 else ''}）"
        content = content.replace(existing, last_week, 1)
        return content.replace(last_week, f"{this_week}\n\n" + last_week, 1)

    anchor = re.search(r'^# 待看影片與 Podcast 清單\n', content, re.MULTILINE)
    pos = anchor.end() if anchor else 0
    return content[:pos] + f"\n{this_week}\n\n---\n\n" + content[pos:]


WEEK_BLOCK_RE = r'(## 🆕 本週新增[^\n]*\n)(.*?)(?=\n## |\Z)'


def insert_into_week_lines(
    lines: list[str], note_title: str, channel: str, category: str
) -> list[str]:
    """在 🆕 區塊的行陣列裡，把條目插到 ### 頻道 → #### 主題 底下。

    頻道是封閉集合（config 裡註冊過的那些），主題是 LLM 每次自由生成的字串，
    已經長出「產業與策略 / 产业与策略 / 産業與策略」這種近似重複，所以頻道當
    第一層、主題當第二層。
    """
    entry = f"- [ ] [[{note_title}]]"
    ch_header = f"### {channel or UNCATEGORIZED}"
    cat_header = f"#### {category or UNCATEGORIZED}"

    def trim_blank_tail(end: int) -> int:
        while end > 0 and not lines[end - 1].strip():
            end -= 1
        return end

    if ch_header not in lines:
        end = trim_blank_tail(len(lines))
        return lines[:end] + ["", ch_header, cat_header, entry] + lines[end:]

    ch_idx = lines.index(ch_header)
    # 頻道區塊結束於下一個 ### （#### 不會誤中：第四個字元是 # 不是空白）
    ch_end = next(
        (i for i in range(ch_idx + 1, len(lines)) if lines[i].startswith("### ")),
        len(lines),
    )

    for i in range(ch_idx + 1, ch_end):
        if lines[i] == cat_header:
            return lines[: i + 1] + [entry] + lines[i + 1 :]

    end = trim_blank_tail(ch_end)
    return lines[:end] + [cat_header, entry] + lines[end:]


def insert_entry(
    content: str, note_title: str, category: str, channel: str = ""
) -> tuple[str, bool]:
    """把 - [ ] [[note_title]] 插進本週的 頻道 → 主題 底下。回傳 (content, 是否新增)。"""
    new_entry = f"- [ ] [[{note_title}]]"
    if new_entry in content:
        return content, False

    week_block = re.search(WEEK_BLOCK_RE, content, re.DOTALL)
    if not week_block:
        return content, False

    body = week_block.group(2)
    new_body = "\n".join(
        insert_into_week_lines(body.split("\n"), note_title, channel, category)
    )
    return content[: week_block.start(2)] + new_body + content[week_block.end(2) :], True


def apply_entries(entries: list[dict], today: date, path: str) -> list[str]:
    """一次寫入多筆。讀不到 vault 會丟 VaultUnavailable。回傳實際新增的標題。"""
    content = read_text(path)
    original = content
    content = rotate_week(content, today)

    added = []
    for entry in entries:
        content, ok = insert_entry(
            content,
            entry["note_title"],
            entry.get("category", ""),
            entry.get("channel", ""),
        )
        if ok:
            added.append(entry["note_title"])

    if content != original:
        write_text(path, content)
    return added


def add_entry(entry: dict | None, *, today: date | None = None, path: str | None = None) -> dict:
    """加一筆（entry=None 代表只補 pending）。永遠不丟例外，用回傳值表達降級。

    回傳 {"ok", "added": [...], "flushed": n, "error": str|None}
    """
    today = today or date.today()
    path = path or default_path()

    pending = load_pending(PENDING_KIND)
    entries = pending + ([entry] if entry else [])
    if not entries:
        return {"ok": True, "added": [], "flushed": 0, "error": None}

    try:
        added = apply_entries(entries, today, path)
    except VaultUnavailable as e:
        if entry:
            queue_pending(PENDING_KIND, entry)
        return {"ok": False, "added": [], "flushed": 0, "error": str(e)}

    clear_pending(PENDING_KIND)
    return {"ok": True, "added": added, "flushed": len(pending), "error": None}

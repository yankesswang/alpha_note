#!/usr/bin/env python3
"""把 channel property + #頻道/xxx tag 補進既有筆記，並把待看清單重組成 頻道 → 主題。

筆記本來就已經按頻道分資料夾，但 frontmatter 只有 source:，Obsidian 的 tag pane /
graph / Bases 抓不到頻道這個維度。這支腳本從資料夾名（或既有的 source:）推回頻道，
補上 channel: 與 nested tag。

vault 的 .md 大多是 dataless 佔位檔，背景行程讀既有檔會 EDEADLK，所以**請從一般
終端機執行**（互動 shell 會觸發 materialize）。真的讀不到的檔案只計入 failed，
不中斷整批。

用法：
    python3 scripts/backfill_channel_labels.py --dry-run      # 先看會改什麼
    python3 scripts/backfill_channel_labels.py                # 真的寫
    python3 scripts/backfill_channel_labels.py --all-weeks    # 連 📅 上週 區塊一起重組
    python3 scripts/backfill_channel_labels.py --skip-reading-list
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL_DIR / "server"))

from channel_label import TAG_ROOT, UNKNOWN, channel_tag  # noqa: E402
from reading_list import UNCATEGORIZED  # noqa: E402
from vault_io import VaultUnavailable, read_text, write_text  # noqa: E402

VAULT_ROOT = Path(
    os.environ.get("VAULT_ROOT", str(Path.home() / "Documents" / "arthurwang_DB"))
)
YT_NOTE_DIR = Path(os.environ.get("YT_NOTE_DIR", VAULT_ROOT / "影片筆記"))
PODCAST_ROOT = Path(os.environ.get("PODCAST_ROOT", VAULT_ROOT / "Podcast"))
READING_LIST = Path(
    os.environ.get("READING_LIST_PATH", VAULT_ROOT / "待看影片與Podcast清單.md")
)

FRONTMATTER_RE = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
SOURCE_RE = re.compile(r"^source:\s*(.*?)\s*$", re.MULTILINE)
CHANNEL_RE = re.compile(r"^channel:\s*(.*?)\s*$", re.MULTILINE)
URL_RE = re.compile(r"^https?://", re.IGNORECASE)


def yq(value: str) -> str:
    """跟 generate_note.py 的 yq() 同一套：YAML 值一律用 JSON 字面量寫。"""
    return json.dumps(str(value), ensure_ascii=False)


def unyq(raw: str) -> str:
    """把 frontmatter 的值還原成純字串（source: 是 yq() 寫出來的 JSON 字串）。"""
    raw = raw.strip()
    if raw.startswith('"'):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw.strip('"')
    return raw.strip("'")


def note_files() -> list[tuple[Path, str]]:
    """(筆記路徑, 資料夾推出的頻道名)。"""
    found: list[tuple[Path, str]] = []
    if YT_NOTE_DIR.is_dir():
        for channel_dir in sorted(YT_NOTE_DIR.iterdir()):
            if not channel_dir.is_dir():
                continue
            for md in sorted(channel_dir.glob("*.md")):
                if md.name.startswith("_"):
                    continue
                found.append((md, channel_dir.name))
    if PODCAST_ROOT.is_dir():
        for show_dir in sorted(PODCAST_ROOT.iterdir()):
            notes_dir = show_dir / "notes"
            if not notes_dir.is_dir():
                continue
            for md in sorted(notes_dir.glob("*.md")):
                if md.name.startswith("_"):
                    continue
                found.append((md, show_dir.name))
    return found


def resolve_channel(content: str, folder_name: str) -> str:
    """推回原始頻道名。

    兩種 frontmatter 慣例並存：pipeline 產的是 `source: "頻道名"`，但有少數早期
    筆記是 `source: <影片網址>` + `channel: 頻道名`。所以先看 channel:、再看
    source:，兩個都像網址就退回資料夾名。資料夾名會被 channel_folder() 洗掉
    `: " ,` 這些字元，是最後手段。
    """
    fm = FRONTMATTER_RE.match(content)
    if fm:
        for pattern in (CHANNEL_RE, SOURCE_RE):
            m = pattern.search(fm.group(1))
            if not m:
                continue
            value = unyq(m.group(1))
            if value and not URL_RE.match(value):
                return value
    return folder_name or UNKNOWN


def add_labels(content: str, channel: str) -> str | None:
    """回傳改過的內容；已經有 label 就回 None。"""
    fm = FRONTMATTER_RE.match(content)
    if not fm:
        return None

    block = fm.group(1)
    tag = channel_tag(channel)
    lines = block.split("\n")
    changed = False

    # 既有的 channel: 也要正規化成 JSON 字面量 —— 早期筆記寫成
    # `channel: No Priors: AI, Machine Learning...`，plain scalar 裡有 ": " 是壞的 YAML
    channel_line = f"channel: {yq(channel)}"
    for i, ln in enumerate(lines):
        if ln.startswith("channel:"):
            if ln != channel_line:
                lines[i] = channel_line
                changed = True
            break
    else:
        for i, ln in enumerate(lines):
            if ln.startswith("source:"):
                lines.insert(i + 1, channel_line)
                break
        else:
            lines.append(channel_line)
        changed = True

    # tags: 是 YAML list，條目是 "  - xxx"；把 頻道/ tag 插在第一條之前
    try:
        tags_idx = next(i for i, ln in enumerate(lines) if ln.strip() == "tags:")
    except StopIteration:
        tags_idx = None

    if tags_idx is None:
        lines.append("tags:")
        lines.append(f"  - {tag}")
        changed = True
    else:
        end = tags_idx + 1
        while end < len(lines) and lines[end].startswith("  - "):
            end += 1
        existing = [ln.strip()[2:].strip() for ln in lines[tags_idx + 1 : end]]
        # 舊 Podcast 筆記把原始頻道名（含空白）當 tag，Obsidian 會在空白處斷開，換掉
        keep = [t for t in existing if t != channel and not t.startswith(f"{TAG_ROOT}/")]
        new_tags = [tag] + keep
        if new_tags != existing:
            lines[tags_idx + 1 : end] = [f"  - {t}" for t in new_tags]
            changed = True

    if not changed:
        return None
    return "---\n" + "\n".join(lines) + "\n---\n" + content[fm.end() :]


def backfill_notes(dry_run: bool) -> dict:
    stats = {"total": 0, "updated": 0, "skipped": 0, "failed": 0}
    failures: list[str] = []
    channels: dict[str, int] = {}

    for path, folder in note_files():
        stats["total"] += 1
        try:
            content = read_text(path)
        except VaultUnavailable as e:
            stats["failed"] += 1
            failures.append(f"{path.name}: {e}")
            continue
        except OSError as e:
            stats["failed"] += 1
            failures.append(f"{path.name}: {e}")
            continue

        channel = resolve_channel(content, folder)
        updated = add_labels(content, channel)
        if updated is None:
            stats["skipped"] += 1
            continue

        channels[channel] = channels.get(channel, 0) + 1
        if not dry_run:
            try:
                write_text(path, updated)
            except (VaultUnavailable, OSError) as e:
                stats["failed"] += 1
                failures.append(f"{path.name}（寫入）: {e}")
                continue
        stats["updated"] += 1

    stats["failures"] = failures
    stats["channels"] = channels
    return stats


# ── 待看清單重組 ─────────────────────────────────────────────────────────────

WEEK_HEADER_RE = re.compile(r"^## (🆕 本週新增|📅 上週)")
LINK_RE = re.compile(r"^- \[([ xX])\] \[\[([^\]]+)\]\]\s*$")


def build_title_to_channel() -> dict[str, str]:
    index: dict[str, str] = {}
    for path, folder in note_files():
        index[path.stem] = folder
    return index


def regroup_week_block(body: str, title_to_channel: dict[str, str]) -> tuple[str, str]:
    """單層 ### 主題 → ### 頻道 → #### 主題。回傳 (新內容, 跳過原因或空字串)。

    區塊裡只要有一行不是「空行 / ### 標題 / - [ ] [[連結]]」，就整塊原樣跳過。
    清單是手寫過的檔案，實際上就有 `---` 分隔線和一條壞掉的合併條目
    （兩筆 wikilink 黏在同一行）；硬重排會把它們默默吃掉，vault 又沒有版控。
    """
    lines = body.split("\n")
    if any(ln.startswith("#### ") for ln in lines):
        return body, ""

    entries: list[tuple[str, str, str, bool]] = []  # (channel, category, title, 已勾選)
    category = UNCATEGORIZED

    for ln in lines:
        if not ln.strip():
            continue
        if ln.startswith("### "):
            category = ln[4:].strip() or UNCATEGORIZED
            continue
        m = LINK_RE.match(ln)
        if not m:
            return body, f"有無法辨識的行，整塊跳過：{ln[:60]}"
        title = m.group(2).split("|")[0].strip()
        entries.append(
            (title_to_channel.get(title, UNKNOWN), category, title, bool(m.group(1).strip()))
        )

    if not entries:
        return body, ""

    # 依原始出現順序重建（dict 保序）。這裡不套 insert_into_week_lines —— 那支是給
    # pipeline 用的「插到最前面（最新在上）」語意，拿來重排會把既有順序整個翻過來。
    grouped: dict[str, dict[str, list[str]]] = {}
    for channel, cat, title, done in entries:
        box = "[x]" if done else "[ ]"
        grouped.setdefault(channel, {}).setdefault(cat, []).append(f"- {box} [[{title}]]")

    out: list[str] = []
    for channel, cats in grouped.items():
        if out:
            out.append("")
        out.append(f"### {channel}")
        for cat, items in cats.items():
            out.append(f"#### {cat}")
            out.extend(items)

    return "\n" + "\n".join(out) + "\n", ""


def regroup_reading_list(dry_run: bool, all_weeks: bool) -> str:
    try:
        content = read_text(READING_LIST)
    except (VaultUnavailable, OSError) as e:
        return f"待看清單讀不到，跳過：{e}"

    title_to_channel = build_title_to_channel()
    lines = content.split("\n")

    # 切出每個 ## 區塊的範圍
    header_idx = [i for i, ln in enumerate(lines) if WEEK_HEADER_RE.match(ln)]
    if not header_idx:
        return "待看清單找不到 🆕 / 📅 區塊，跳過"

    targets = header_idx if all_weeks else header_idx[:1]
    if not all_weeks and not lines[header_idx[0]].startswith("## 🆕"):
        targets = []

    changed = 0
    skipped: list[str] = []
    for start in sorted(targets, reverse=True):  # 由後往前改，索引才不會位移
        end = next(
            (i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")),
            len(lines),
        )
        body = "\n".join(lines[start + 1 : end])
        new_body, skip = regroup_week_block(body, title_to_channel)
        if skip:
            skipped.append(f"{lines[start]} → {skip}")
            continue
        if new_body.strip() != body.strip():
            lines[start + 1 : end] = new_body.split("\n")
            changed += 1

    note = "".join(f"\n  跳過 {s}" for s in skipped)
    if not changed:
        return "待看清單已經是 頻道 → 主題 兩層，沒有改動" + note

    if not dry_run:
        try:
            write_text(READING_LIST, "\n".join(lines))
        except (VaultUnavailable, OSError) as e:
            return f"待看清單寫不進去：{e}"
    return (
        f"待看清單重組了 {changed} 個週區塊"
        + ("（dry-run，沒寫入）" if dry_run else "")
        + note
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true", help="只印出會改什麼，不寫檔")
    ap.add_argument("--all-weeks", action="store_true", help="連 📅 上週 區塊一起重組")
    ap.add_argument("--skip-notes", action="store_true")
    ap.add_argument("--skip-reading-list", action="store_true")
    args = ap.parse_args()

    if not args.skip_notes:
        stats = backfill_notes(args.dry_run)
        print(
            f"筆記：掃 {stats['total']} 篇 → 補 label {stats['updated']}、"
            f"已有 {stats['skipped']}、讀寫失敗 {stats['failed']}"
            + ("（dry-run，沒寫入）" if args.dry_run else "")
        )
        for channel, n in sorted(stats["channels"].items(), key=lambda kv: -kv[1]):
            print(f"  {channel_tag(channel):<50} {n}")
        for f in stats["failures"][:10]:
            print(f"  FAILED {f}")
        if len(stats["failures"]) > 10:
            print(f"  …另外還有 {len(stats['failures']) - 10} 筆失敗")

    if not args.skip_reading_list:
        print(regroup_reading_list(args.dry_run, args.all_weeks))

    return 0


if __name__ == "__main__":
    sys.exit(main())

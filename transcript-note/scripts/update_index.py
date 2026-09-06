#!/usr/bin/env python3
"""Step 6b: Append new entry to _INDEX.md master table

_INDEX.md 在 vault 裡，背景排程可能讀不到（dataless 佔位檔 → EDEADLK）。索引
是可以重建的衍生資料，所以讀不到時只警告、不讓整條 pipeline 掛掉。
"""
import json, os, re, sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "server"))
from vault_io import VaultUnavailable, read_text, write_text

work_dir  = os.environ["WORK_DIR"]
video_id  = os.environ["VIDEO_ID"]
_vault = os.environ.get("VAULT_ROOT", os.path.join(os.path.expanduser("~"), "Documents", "arthurwang_DB"))
index_path = os.environ.get("YT_INDEX_PATH", os.path.join(_vault, "影片筆記", "_INDEX.md"))

with open(f"{work_dir}/note_path.txt") as f: note_path = f.read().strip()
with open(f"{work_dir}/analysis.json") as f: data      = json.load(f)
with open(f"{work_dir}/info.json")     as f: info      = json.load(f)

title    = data.get("title_zh", info["title"])
channel  = info.get("channel", "")
category = data.get("reading_list_category", "").split("|")[0].strip()
today    = os.environ.get("NOTE_DATE") or date.today().isoformat()
note_title = os.path.splitext(os.path.basename(note_path))[0]
url      = f"https://www.youtube.com/watch?v={video_id}"

new_row  = f"| {today} | [[{note_title}]] | {channel} | {category} | [{video_id}]({url}) |"

try:
    content = read_text(index_path)
except VaultUnavailable as e:
    print(f"WARN: _INDEX.md 讀不到，跳過索引更新（索引可事後重建）：{e}")
    sys.exit(0)

# Skip if already in index
if video_id in content:
    print(f"Already in _INDEX.md: {video_id}")
else:
    # Insert after the header row of the main table
    insert_marker = "| -------- | ---- | ---- | ---- | -------- |"
    if insert_marker in content:
        content = content.replace(
            insert_marker + "\n",
            insert_marker + "\n" + new_row + "\n",
            1
        )
        # Update count
        current_count = len(re.findall(r'^\| 2\d{3}-\d{2}-\d{2} \|', content, re.MULTILINE))
        content = re.sub(
            r'(\| 已整理影片 \| )\d+',
            f'\\g<1>{current_count}',
            content
        )
        try:
            write_text(index_path, content)
        except VaultUnavailable as e:
            print(f"WARN: _INDEX.md 寫不進去，跳過索引更新：{e}")
            sys.exit(0)
        print(f"Added to _INDEX.md: {note_title}")
    else:
        print("WARNING: Could not find table header in _INDEX.md")

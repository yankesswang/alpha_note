#!/usr/bin/env python3
"""
update_reading_list.py — 將 Podcast 筆記加入待閱讀清單
用法：python3 update_reading_list.py <work_dir>

清單的讀寫邏輯在 server/reading_list.py（跟 YouTube pipeline 共用）。清單在
vault 裡，背景排程可能讀不到（dataless 佔位檔 → EDEADLK）；讀不到時條目會排進
~/.alpha-note/pending_reading_list.jsonl，下次成功時自動補寫。
"""

import json
import os
import sys
from pathlib import Path

SKILL_DIR    = Path(__file__).resolve().parent.parent
CONFIG_PATH  = SKILL_DIR / "config" / "podcasts.json"

sys.path.insert(0, str(SKILL_DIR / "server"))
from reading_list import add_entry  # noqa: E402


def load_config(podcast_id: str) -> dict:
    cfg = json.loads(CONFIG_PATH.read_text())
    return next(p for p in cfg["podcasts"] if p["id"] == podcast_id)


def main():
    if len(sys.argv) < 2:
        print("用法：update_reading_list.py <work_dir>", file=sys.stderr)
        sys.exit(1)

    work_dir = Path(sys.argv[1])
    note_path_file = work_dir / "note_path.txt"
    analysis_file  = work_dir / "analysis.json"

    if not note_path_file.exists():
        print("ERROR: 找不到 note_path.txt", file=sys.stderr)
        sys.exit(1)

    note_path = Path(note_path_file.read_text().strip())
    note_title = note_path.stem

    podcast_id = os.environ.get("PODCAST_ID", "gooaye")
    pod_cfg    = load_config(podcast_id)
    category   = pod_cfg.get("reading_list_category", "投資")

    result = add_entry({
        "note_title": note_title,
        "category": category,
        "channel": pod_cfg.get("name", ""),
    })

    if not result["ok"]:
        print(f"WARN: 待看清單讀不到，條目已排入 pending queue：{result['error']}")
        print("WARN: 之後可執行 "
              "`WORK_DIR=... python3 transcript-note/scripts/update_reading_list.py --flush` 補寫")
        return

    for title in result["added"]:
        print(f"已加入 待閱讀清單 [{category}]：{title}")
    if result["flushed"]:
        print(f"（其中 {result['flushed']} 筆是先前積欠的 pending 條目）")
    if not result["added"]:
        print(f"已存在，跳過：{note_title}")


if __name__ == "__main__":
    main()

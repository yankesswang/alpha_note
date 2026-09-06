#!/usr/bin/env python3
"""Step 6: Update 待看影片與Podcast清單.md with new note entry

實際邏輯在 server/reading_list.py（跟 Podcast pipeline 共用）。清單在 vault 裡，
背景排程可能讀不到（dataless 佔位檔 → EDEADLK）；讀不到時不讓整條 pipeline 掛掉，
條目會排進 ~/.alpha-note/pending_reading_list.jsonl，下次成功時自動補寫。

手動補寫：python3 update_reading_list.py --flush
"""
import json
import os
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR.parent.parent / "server"))  # alpha_note/server
from reading_list import add_entry  # noqa: E402


def entry_from_work_dir(work_dir: str) -> dict:
    with open(f"{work_dir}/note_path.txt") as f:
        note_path = f.read().strip()
    with open(f"{work_dir}/analysis.json") as f:
        data = json.load(f)
    info_path = Path(work_dir, "info.json")
    info = json.loads(info_path.read_text(encoding="utf-8")) if info_path.exists() else {}
    return {
        "note_title": os.path.splitext(os.path.basename(note_path))[0],
        "category": data.get("reading_list_category", "").split("|")[0].strip(),
        # 頻道是清單的第一層分組；info.json 沒有就退回筆記所在的資料夾名
        "channel": (info.get("channel") or "").strip()
        or os.path.basename(os.path.dirname(note_path)),
    }


def main() -> int:
    flush_only = "--flush" in sys.argv
    work_dir = os.environ.get("WORK_DIR", "")

    entry = None
    if not flush_only:
        if not work_dir:
            print("ERROR: 需要 WORK_DIR，或用 --flush 只補 queue", file=sys.stderr)
            return 1
        entry = entry_from_work_dir(work_dir)

    result = add_entry(entry)
    marker = Path(work_dir, "reading_list_pending.txt") if work_dir else None

    if not result["ok"]:
        if marker and entry:
            # 給 server 一個看得見的訊號，讓 job 標成「清單待補」而不是「完成」
            marker.write_text(entry["note_title"], encoding="utf-8")
        print(f"WARN: 待看清單讀不到，條目已排入 pending queue：{result['error']}")
        print("WARN: 之後可執行 `python3 update_reading_list.py --flush` 補寫")
        return 0

    if marker:
        marker.unlink(missing_ok=True)
    for title in result["added"]:
        print(f"Added to 待看影片與Podcast清單: {title}")
    if result["flushed"]:
        print(f"（其中 {result['flushed']} 筆是先前積欠的 pending 條目）")
    if not result["added"]:
        print("Already in list（沒有新增條目）")
    return 0


if __name__ == "__main__":
    sys.exit(main())

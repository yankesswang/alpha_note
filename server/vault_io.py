"""Vault 檔案讀寫 —— 處理 dataless 佔位檔在背景行程下讀不到的情況。

~/Documents 底下的筆記會被系統清成 dataless 佔位檔（st_blocks == 0，內容不在
本機）。互動式 shell 讀它會觸發 materialize，但 launchd 起的背景行程沒辦法，
open() 直接回 OSError(errno.EDEADLK, 'Resource deadlock avoided')。

真因（2026-09-21 量到）：macOS 給 launchd job 的 VFS materialize 政策預設是
IOPOL_MATERIALIZE_DATALESS_FILES_OFF，互動式 shell 則是 ON——所以同一支腳本
手跑正常、排程跑必掛。跟 TCC / 完全取用磁碟無關，授權限沒用。
_enable_materialization() 在 import 時把本行程切回 ON 就解決了。

這害過一次夜間排程：筆記寫得出來（新檔不需要 materialize），待看清單卻讀不到，
finalize.sh 的 set -e 讓整支後處理從 Step 6 起全部中止，job 卻還是標「完成」。
這個模組把「讀不到」變成可以優雅降級的 VaultUnavailable，讓呼叫端改把條目排進
本機 pending queue，之後再補。
"""

from __future__ import annotations

import ctypes
import ctypes.util
import errno
import json
import os
import sys
import time
from pathlib import Path

# pending queue 放在 vault 外面，確保背景行程一定寫得進去
STATE_DIR = Path(os.environ.get("ALPHA_NOTE_STATE_DIR", str(Path.home() / ".alpha-note")))

# materialize 失敗時會回這些 errno
_TRANSIENT = (errno.EDEADLK, errno.EAGAIN)


# sys/resource.h：setiopolicy_np(IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES, …)
_IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES = 3
_IOPOL_SCOPE_PROCESS = 0
_IOPOL_MATERIALIZE_DATALESS_FILES_ON = 2


def _enable_materialization() -> bool:
    """讓這個行程可以具現化 dataless 佔位檔。launchd 起的行程預設是 OFF。

    best-effort：非 macOS、或哪天 libc 換了介面，就安靜退回舊行為（retry +
    pending queue 還在，最壞情況跟改以前一樣，不會更糟）。
    """
    if sys.platform != "darwin":
        return False
    try:
        libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
        return libc.setiopolicy_np(
            _IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES,
            _IOPOL_SCOPE_PROCESS,
            _IOPOL_MATERIALIZE_DATALESS_FILES_ON,
        ) == 0
    except Exception:
        return False


MATERIALIZATION_ENABLED = _enable_materialization()


class VaultUnavailable(OSError):
    """檔案存在，但這個行程讀不到（dataless 佔位檔 materialize 失敗）。"""


def is_dataless(path) -> bool:
    """True = 內容不在本機，只剩佔位檔。"""
    try:
        st = os.stat(path)
    except OSError:
        return False
    return st.st_blocks == 0 and st.st_size > 0


def read_text(path, *, retries: int = 3, delay: float = 1.5) -> str:
    """讀 vault 檔案。materialize 失敗時丟 VaultUnavailable，不是原始 EDEADLK。"""
    path = str(path)
    last: OSError | None = None
    for attempt in range(retries):
        try:
            with open(path, encoding="utf-8") as f:
                return f.read()
        except OSError as e:
            if e.errno not in _TRANSIENT:
                raise
            last = e
            if attempt < retries - 1:
                time.sleep(delay)
    raise VaultUnavailable(
        f"{path}：{last.strerror if last else 'unknown'}"
        f"（dataless 佔位檔，這個行程無法 materialize）"
    )


def write_text(path, content: str) -> None:
    """寫 vault 檔案，同樣把 materialize 失敗轉成 VaultUnavailable。"""
    path = str(path)
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
    except OSError as e:
        if e.errno in _TRANSIENT:
            raise VaultUnavailable(f"{path}：{e.strerror}（寫入時無法 materialize）")
        raise


# ── pending queue ────────────────────────────────────────────────────────────

def _queue_path(kind: str) -> Path:
    return STATE_DIR / f"pending_{kind}.jsonl"


def queue_pending(kind: str, entry: dict) -> Path:
    """把寫不進 vault 的條目存到本機，等下次補。"""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path = _queue_path(kind)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps({**entry, "queued_at": time.time()}, ensure_ascii=False) + "\n")
    return path


def load_pending(kind: str) -> list[dict]:
    path = _queue_path(kind)
    if not path.exists():
        return []
    entries = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return entries


def clear_pending(kind: str) -> None:
    """確定已經補進 vault 之後才呼叫。"""
    _queue_path(kind).unlink(missing_ok=True)

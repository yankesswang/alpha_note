"""YouTube API routes."""

import hashlib
import json
import os
import re
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

_IMG_CACHE_DIR = Path(__file__).parent / "data" / "img_cache"
_IMG_CACHE_DIR.mkdir(parents=True, exist_ok=True)

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from cache_store import (
    add_category,
    add_youtube_queue_url,
    delete_category,
    get_all_source_categories,
    get_categories,
    get_source_category,
    remove_youtube_queue_url,
    remove_youtube_queue_video,
    save_job_snapshot,
    set_source_category,
    update_category,
)
from note_generation import get_note_provider
from schedule_store import (
    MAX_RETRIES,
    due_now,
    load_schedule_settings,
    mark_run_finished,
    mark_run_started,
    next_run_at,
    retry_due,
    save_schedule_settings,
    schedule_retry,
)

# 全系統共用的 claude 額度守門員（Arthur_App/scripts/lib/claude_guard.py）。
# 夜間排程開跑前先看共用 state：別的元件剛撞牆的話直接排到 reset 之後，不白打一輪。
_ARTHUR_ROOT = Path.home() / "Projects" / "Arthur_App"
try:
    import sys as _sys
    _sys.path.insert(0, str(_ARTHUR_ROOT / "scripts" / "lib"))
    import claude_guard as _guard
except Exception:  # noqa: BLE001 — 守門員缺席不該讓排程整個掛掉
    _guard = None
from reading_routes import _load_inbox, _save_inbox
from settings import (
    SERVER_DIR,
    YT_AUTO_TRANSCRIPT,
    YT_AUTO_TRANSCRIPT_INTERVAL_SECONDS,
    YT_AUTO_TRANSCRIPT_LIMIT_PER_CHANNEL,
    YT_AUTO_TRANSCRIPT_START_DELAY_SECONDS,
    YT_CACHE_TTL_SECONDS,
    YT_CHANNEL_CFG,
    YT_DATA_DIR,
    YT_REMOTE_LIMIT,
    YT_QUEUE_FILE,
    YT_SKILL_DIR,
)
from state import (
    _jobs,
    _remote_cache_lock,
    _remote_yt_cache,
    _remote_yt_details_ready,
    _remote_yt_loading,
)
from youtube_services import (
    YT_FLAT_VIDEO_PRINT,
    _backfill_avatars,
    _extract_video_id,
    _yt_fetch_channel_avatar,
    _yt_fetch_channel_id,
    _yt_fetch_rss_dates,
    _yt_find_obsidian_note,
    _yt_is_placeholder_avatar,
    _yt_load_channels,
    _yt_load_processed,
    _yt_load_queue,
    _yt_fetch_video_details,
    _yt_parse_flat_video_line,
    _load_remote_yt_cache_from_db,
    _fetch_remote_yt_videos,
    _yt_parse_condensed,
    _yt_parse_note,
    _yt_scan_videos,
)

router = APIRouter()

_yt_worker_lock = threading.Lock()
_yt_auto_worker_started = False
_yt_active_ids: set[str] = set()
_yt_auto_failed_ids: set[str] = set()
_yt_search_cache: dict[tuple[str, int], tuple[float, list[dict]]] = {}
_YT_SEARCH_CACHE_TTL_SECONDS = 300


def _yt_transcript_source(video_id: str) -> str:
    vid_dir = YT_DATA_DIR / video_id
    condensed_path = vid_dir / "condensed.txt"
    src_path = vid_dir / "transcript_source.txt"

    if src_path.exists():
        source = src_path.read_text(encoding="utf-8", errors="ignore").strip() or "unknown"
    else:
        source = "cc" if condensed_path.exists() else "unknown"

    if condensed_path.exists() and source in ("none", "unknown"):
        first = condensed_path.read_text(encoding="utf-8", errors="ignore")[:80]
        if first.startswith("[Description"):
            return "description"
        if source == "unknown":
            return "cc"

    return source


def _has_usable_yt_transcript(video_id: str) -> bool:
    condensed_path = YT_DATA_DIR / video_id / "condensed.txt"
    return (
        condensed_path.exists()
        and condensed_path.stat().st_size > 0
        and _yt_transcript_source(video_id) in ("cc", "whisper")
    )


def _run_yt_setup(job: dict, url: str, video_id: str) -> None:
    """Run transcript-note setup.sh, which uses yt-dlp to fetch transcript first."""
    setup_script = YT_SKILL_DIR / "scripts" / "setup.sh"
    if not setup_script.exists():
        raise RuntimeError(f"找不到 setup.sh：{setup_script}")

    job["phase"] = "抓取逐字稿"
    job["progress"] = max(job.get("progress", 0), 5)

    def log(line: str):
        job["log"].append(line)

    proc = subprocess.Popen(
        ["bash", str(setup_script), url],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        env=os.environ.copy(),
        cwd=str(YT_SKILL_DIR),
    )
    job["_proc"] = proc
    assert proc.stdout is not None
    for line in proc.stdout:
        line = line.rstrip()
        if not line:
            continue
        log(line)
        if "VTT:" in line:
            job["progress"] = max(job.get("progress", 0), 35)
        elif "Setup complete" in line:
            job["progress"] = max(job.get("progress", 0), 50)
    proc.wait()

    if job.get("_cancelled"):
        raise RuntimeError("__cancelled__")
    if proc.returncode != 0:
        raise RuntimeError(f"yt-dlp 逐字稿抓取失敗（exit {proc.returncode}）")

    vid_dir = YT_DATA_DIR / video_id
    condensed_path = vid_dir / "condensed.txt"
    src_path = vid_dir / "transcript_source.txt"
    transcript_source = src_path.read_text(encoding="utf-8", errors="ignore").strip() if src_path.exists() else "unknown"
    if not condensed_path.exists():
        raise RuntimeError("yt-dlp setup 完成但沒有產生 condensed.txt")
    if transcript_source == "none":
        job["log"].append("yt-dlp 沒抓到 CC 字幕，準備改用 Whisper 轉錄")

    job["phase"] = "yt-dlp 完成"
    job["progress"] = max(job.get("progress", 0), 50)


def _run_yt_whisper(job: dict, url: str, video_id: str) -> None:
    transcribe_script = YT_SKILL_DIR / "scripts" / "transcribe_yt.py"
    if not transcribe_script.exists():
        raise RuntimeError(f"找不到 transcribe_yt.py：{transcribe_script}")

    work_dir = YT_DATA_DIR / video_id
    work_dir.mkdir(parents=True, exist_ok=True)

    job["phase"] = "Whisper 轉錄中"
    job["progress"] = max(job.get("progress", 0), 55)

    env = os.environ.copy()
    env["YT_URL"] = url

    def run_attempt(model: str, device: str) -> int:
        job["log"].append(f"Whisper attempt: model={model}, device={device}")
        proc = subprocess.Popen(
            [
                "python3.10",
                str(transcribe_script),
                str(work_dir),
                "--lang",
                "auto",
                "--model",
                model,
                "--device",
                device,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=env,
            cwd=str(YT_SKILL_DIR),
        )
        job["_proc"] = proc
        assert proc.stdout is not None
        segment_count = 0
        for line in proc.stdout:
            line = line.rstrip()
            if not line:
                continue
            if line.startswith("  ["):
                segment_count += 1
                if segment_count % 25 == 0:
                    job["log"].append(f"Whisper 已轉錄 {segment_count} 段...")
                continue
            job["log"].append(line)
            if "下載音頻" in line:
                job["progress"] = max(job.get("progress", 0), 62)
            elif "載入 Whisper" in line:
                job["progress"] = max(job.get("progress", 0), 70)
            elif "模型就緒" in line:
                job["progress"] = max(job.get("progress", 0), 75)
            elif "轉錄完成" in line:
                job["progress"] = max(job.get("progress", 0), 90)
        proc.wait()
        return proc.returncode

    returncode = run_attempt("medium", "auto")
    if job.get("_cancelled"):
        raise RuntimeError("__cancelled__")
    if returncode != 0:
        job["log"].append(f"Whisper GPU/auto 失敗（exit {returncode}），改用 CPU small 重試")
        job["progress"] = max(job.get("progress", 0), 56)
        returncode = run_attempt("small", "cpu")
        if job.get("_cancelled"):
            raise RuntimeError("__cancelled__")

    if returncode != 0:
        raise RuntimeError(f"Whisper 轉錄失敗（exit {returncode}）")
    if not _has_usable_yt_transcript(video_id):
        raise RuntimeError("Whisper 完成但沒有產生可用逐字稿")

    job["phase"] = "Whisper 逐字稿完成"
    job["progress"] = max(job.get("progress", 0), 95)


def _ensure_yt_transcript(job: dict, url: str, video_id: str) -> None:
    if _has_usable_yt_transcript(video_id):
        job["log"].append("已有可用逐字稿，跳過抓取")
        job["phase"] = "逐字稿完成"
        job["progress"] = max(job.get("progress", 0), 60)
        return

    _run_yt_setup(job, url, video_id)
    if _has_usable_yt_transcript(video_id):
        job["phase"] = "逐字稿完成"
        job["progress"] = max(job.get("progress", 0), 60)
        return

    source = _yt_transcript_source(video_id)
    job["log"].append(f"目前逐字稿來源為 {source}，啟動 Whisper fallback")
    _run_yt_whisper(job, url, video_id)
    job["phase"] = "逐字稿完成"
    job["progress"] = max(job.get("progress", 0), 95)


def _canonical_yt_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def _yt_remove_from_queue(video_id: str) -> None:
    remove_youtube_queue_video(video_id)
    queue = _yt_load_queue()
    new_queue = [url for url in queue if _extract_video_id(url) != video_id]
    if new_queue == queue and not YT_QUEUE_FILE.exists():
        return
    if YT_QUEUE_FILE.exists():
        YT_QUEUE_FILE.write_text(
            "\n".join(new_queue) + ("\n" if new_queue else ""),
            encoding="utf-8",
        )
    remove_youtube_queue_video(video_id)


def _yt_append_queue_urls(urls: list[str]) -> int:
    if not urls:
        return 0

    queue = _yt_load_queue()
    known_ids = {_extract_video_id(url) for url in queue}
    added: list[str] = []

    with _yt_worker_lock:
        active_ids = set(_yt_active_ids)
        failed_ids = set(_yt_auto_failed_ids)

    for url in urls:
        video_id = _extract_video_id(url)
        if (
            not video_id
            or video_id in known_ids
            or video_id in active_ids
            or video_id in failed_ids
            or _has_usable_yt_transcript(video_id)
        ):
            continue
        canonical_url = _canonical_yt_url(video_id)
        if add_youtube_queue_url(video_id, canonical_url):
            added.append(canonical_url)
        known_ids.add(video_id)

    if not added:
        return 0

    if YT_QUEUE_FILE.exists():
        with YT_QUEUE_FILE.open("a", encoding="utf-8") as f:
            for url in added:
                f.write(url + "\n")
    return len(added)


def _parse_auto_limit(channel_limit) -> int | None:
    raw = str(YT_AUTO_TRANSCRIPT_LIMIT_PER_CHANNEL).strip().lower()
    if raw == "channel":
        raw = str(channel_limit or "5").strip().lower()
    if raw in ("", "none", "all", "0", "-1"):
        return None
    try:
        limit = int(raw)
    except ValueError:
        return 5
    return None if limit <= 0 else limit


def _parse_display_limit(value) -> int | None:
    raw = str(value).strip().lower()
    if raw in ("", "none", "all", "0", "-1"):
        return None
    try:
        limit = int(raw)
    except ValueError:
        return 50
    return None if limit <= 0 else limit


def _yt_channel_display_limit(handle: str) -> int | None:
    display_limit = YT_REMOTE_LIMIT
    if YT_CHANNEL_CFG.exists():
        try:
            cfg = json.loads(YT_CHANNEL_CFG.read_text())
            channel = next((c for c in cfg.get("channels", []) if c.get("handle") == handle), None)
            if channel:
                display_limit = channel.get("display_limit", YT_REMOTE_LIMIT)
        except Exception:
            pass
    return _parse_display_limit(display_limit)


def _yt_start_remote_refresh(handle: str) -> None:
    with _remote_cache_lock:
        if handle in _remote_yt_loading:
            return

    def _run():
        try:
            _fetch_remote_yt_videos(handle, _yt_channel_display_limit(handle))
        except Exception as e:
            print(f"[yt-refresh] {handle} error: {e}")

    threading.Thread(target=_run, daemon=True).start()


def _yt_auto_enqueue_channel_candidates() -> int:
    urls: list[str] = []
    for ch in _yt_load_channels():
        if not ch.get("enabled", True):
            continue
        handle = ch.get("handle", "")
        if not handle:
            continue

        with _remote_cache_lock:
            remote = list(_remote_yt_cache.get(handle, []))
        if not remote:
            remote, _ = _load_remote_yt_cache_from_db(handle)
        if not remote:
            continue

        limit = _parse_auto_limit(ch.get("limit", 5))
        videos = remote if limit is None else remote[:limit]
        for video in videos:
            video_id = video.get("id", "")
            if video_id:
                urls.append(_canonical_yt_url(video_id))

    return _yt_append_queue_urls(urls)


def _run_yt_transcript_job(job: dict, url: str, video_id: str) -> None:
    with _yt_worker_lock:
        if video_id in _yt_active_ids:
            job["status"] = "error"
            job["phase"] = "已有相同影片在處理"
            job["finished_at"] = time.time()
            return
        _yt_active_ids.add(video_id)

    try:
        job["status"] = "running"
        save_job_snapshot(job)
        _ensure_yt_transcript(job, url, video_id)
        job["status"] = "done"
        job["phase"] = "逐字稿完成"
        job["progress"] = 100
        _yt_remove_from_queue(video_id)
    except Exception as e:
        job["status"] = "error"
        job["phase"] = "逐字稿失敗"
        job["log"].append(f"✗ 例外：{e}")
        if job.get("type") == "yt_auto_transcript":
            with _yt_worker_lock:
                _yt_auto_failed_ids.add(video_id)
    finally:
        with _yt_worker_lock:
            _yt_active_ids.discard(video_id)
        job["finished_at"] = time.time()
        save_job_snapshot(job)


def _yt_active_job_id(video_id: str) -> str:
    matches = [
        job for job in _jobs.values()
        if job.get("video_id") == video_id and job.get("status") in ("pending", "running")
    ]
    if not matches:
        return ""
    matches.sort(key=lambda job: job.get("started_at", 0), reverse=True)
    return matches[0].get("job_id", "")


def _yt_auto_process_once() -> int:
    _yt_auto_enqueue_channel_candidates()

    processed_count = 0
    for url in list(_yt_load_queue()):
        video_id = _extract_video_id(url)
        if not video_id:
            continue

        with _yt_worker_lock:
            should_skip = video_id in _yt_active_ids or video_id in _yt_auto_failed_ids
        if should_skip:
            continue

        if _has_usable_yt_transcript(video_id):
            _yt_remove_from_queue(video_id)
            continue

        # try to find title from remote cache
        video_title = ""
        with _remote_cache_lock:
            for cached in _remote_yt_cache.values():
                match = next((v for v in cached if v.get("id") == video_id), None)
                if match:
                    video_title = match.get("title_zh") or match.get("title", "")
                    break

        job_id = f"yt-auto-{video_id[:8]}-{str(uuid.uuid4())[:4]}"
        _jobs[job_id] = {
            "job_id": job_id,
            "type": "yt_auto_transcript",
            "video_id": video_id,
            "url": url,
            "title": video_title,
            "status": "pending",
            "phase": "自動排隊中",
            "progress": 0,
            "log": [],
            "started_at": time.time(),
        }
        save_job_snapshot(_jobs[job_id])
        _run_yt_transcript_job(_jobs[job_id], url, video_id)
        save_job_snapshot(_jobs[job_id])
        processed_count += 1

    return processed_count


def start_youtube_auto_transcript_worker() -> None:
    global _yt_auto_worker_started
    if not YT_AUTO_TRANSCRIPT:
        print("[yt-auto] disabled")
        return

    with _yt_worker_lock:
        if _yt_auto_worker_started:
            return
        _yt_auto_worker_started = True

    def _loop():
        if YT_AUTO_TRANSCRIPT_START_DELAY_SECONDS > 0:
            time.sleep(YT_AUTO_TRANSCRIPT_START_DELAY_SECONDS)
        while True:
            try:
                count = _yt_auto_process_once()
                if count:
                    print(f"[yt-auto] processed {count} transcript job(s)")
            except Exception as e:
                print(f"[yt-auto] error: {e}")
            time.sleep(max(60, YT_AUTO_TRANSCRIPT_INTERVAL_SECONDS))

    threading.Thread(target=_loop, daemon=True).start()


# ── 夜間自動生成筆記 ─────────────────────────────────────────────────────────

_yt_nightly_lock = threading.Lock()
_yt_nightly_worker_started = False
_yt_nightly_running = False


def _yt_nightly_channels(cfg: dict | None = None) -> list[dict]:
    """夜間排程實際會掃的頻道。

    channels_all=True 代表「所有已啟用的頻道」，之後新增的頻道會自動納入。
    設成 False 時才看 cfg["channels"] 白名單 —— 兩個欄位分開存是為了讓「全不選」
    （白名單為空、什麼都不跑）不會跟「全選」撞在一起。
    """
    cfg = cfg or load_schedule_settings()
    channels = [ch for ch in _yt_load_channels() if ch.get("enabled", True) and ch.get("handle")]
    if cfg.get("channels_all", True):
        return channels
    allow = set(cfg.get("channels") or [])
    return [ch for ch in channels if ch["handle"] in allow]


def _yt_nightly_refresh(channels: list[dict]) -> None:
    """跑之前先強制把頻道清單抓新，否則看不到今天剛上的影片。"""
    def _one(ch: dict) -> None:
        handle = ch["handle"]
        try:
            _fetch_remote_yt_videos(handle, _yt_channel_display_limit(handle))
        except Exception as e:
            print(f"[yt-night] refresh {handle} error: {e}")

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(_one, channels))


def _yt_nightly_pick(cfg: dict, channels: list[dict]) -> list[dict]:
    """每個頻道看最新 per_channel_limit 支，挑出還沒有筆記的，全域再套 max_notes_per_run 上限。"""
    per_channel = cfg["per_channel_limit"]
    local_by_id = {v["id"]: v for v in _yt_scan_videos()}

    picked: list[dict] = []
    for ch in channels:
        handle = ch["handle"]
        with _remote_cache_lock:
            remote = list(_remote_yt_cache.get(handle, []))
        if not remote:
            remote, _ = _load_remote_yt_cache_from_db(handle)
        if not remote:
            continue

        newest = sorted(remote, key=lambda v: v.get("upload_date", ""), reverse=True)[:per_channel]
        for video in newest:
            video_id = video.get("id", "")
            if not video_id:
                continue
            local = local_by_id.get(video_id)
            if local and local.get("has_note"):
                continue
            if _yt_active_job_id(video_id):
                continue
            picked.append({
                "video_id":    video_id,
                "title":       video.get("title_zh") or video.get("title", ""),
                "channel":     ch.get("name", handle),
                "handle":      handle,
                "upload_date": video.get("upload_date", ""),
            })

    picked.sort(key=lambda c: c.get("upload_date", ""), reverse=True)
    return picked[: cfg["max_notes_per_run"]]


def _yt_nightly_notify(summary: dict) -> None:
    from notify import send_text

    generated = summary.get("generated", [])
    skipped   = summary.get("skipped", [])
    failed    = summary.get("failed", [])
    deferred  = summary.get("deferred", [])
    head = "夜間筆記補跑完成" if summary.get("trigger") == "retry" else "夜間筆記生成完成"
    lines = [f"🌙 <b>{head}</b>（{len(generated)} 篇）"]
    for item in generated:
        lines.append(f"✅ {item['channel']}｜{item['title'][:60]}")
    if skipped:
        lines.append("")
        lines.append(f"⏭ 跳過 {len(skipped)} 支：")
        for item in skipped[:10]:
            lines.append(f"　{item['title'][:50]}（{item.get('reason', '')}）")
    if failed:
        lines.append("")
        lines.append(f"⚠️ 失敗 {len(failed)} 支：")
        for item in failed[:10]:
            lines.append(f"　{item['title'][:50]}（{item.get('reason', '')}）")
    if "quota_resets_at" in summary:      # 這輪撞到 claude 額度（可能連一支都還沒開跑）
        lines.append("")
        retry_at = summary.get("retry_at") or 0
        n = f"{len(deferred)} 支延後，" if deferred else ""
        if retry_at:
            lines.append(f"⏳ claude 額度用罄，{n}{datetime.fromtimestamp(retry_at):%m-%d %H:%M} 自動補跑")
        else:
            lines.append(f"⛔ claude 額度用罄，{n}補跑已達 {MAX_RETRIES} 次上限，放棄")
        for item in deferred[:10]:
            lines.append(f"　{item['title'][:50]}")
    send_text("\n".join(lines))


class _QuotaHit(Exception):
    """夜間排程撞到 claude 額度上限；resets_at 是 epoch（None = 拿不到）。"""

    def __init__(self, resets_at):
        super().__init__("claude 額度用罄")
        self.resets_at = resets_at


def run_nightly_notes(trigger: str = "schedule") -> dict:
    """把所有啟用頻道的新影片跑成筆記。序列執行，避免同時開多個 Claude/Whisper。

    trigger: "schedule"（排定時間）/ "manual"（立即執行）/ "retry"（額度用罄後的補跑）。

    claude 額度用罄時**中止整輪**而不是一支支打空砲：把還沒跑的影片記進 deferred、
    依 claude 回報的 reset 時間把 retry_at 寫進排程設定，worker loop 時間到會自己再跑一次
    （挑選邏輯本來就是「沒有筆記的才排進去」，所以補跑自然只補沒做完的）。
    """
    global _yt_nightly_running

    with _yt_nightly_lock:
        if _yt_nightly_running:
            return {"ok": False, "error": "已經在執行中"}
        _yt_nightly_running = True

    cfg = load_schedule_settings()
    mark_run_started(trigger)
    summary = {
        "trigger":    trigger,
        "started_at": time.time(),
        "candidates": 0,
        "generated":  [],
        "skipped":    [],
        "failed":     [],
        "deferred":   [],      # 因額度用罄沒跑到／沒跑完的
        "retry_at":   0,       # 排定的補跑時間（epoch），0 = 沒排
    }

    def _entry(cand: dict, reason: str, job_id: str = "") -> dict:
        return {"video_id": cand["video_id"], "title": cand["title"], "channel": cand["channel"],
                "job_id": job_id, "reason": reason}

    try:
        # 開跑前先看全系統共用的額度 state：別的元件（例如 stock-radar）剛撞牆，
        # 這裡再開 claude 也只是白打。直接排到 reset 之後。
        if _guard and (until := _guard.blocked_until()):
            raise _QuotaHit(until)

        channels = _yt_nightly_channels(cfg)
        scope = "全部啟用" if cfg.get("channels_all", True) else "指定"
        print(f"[yt-night] 開始（{trigger}）：{len(channels)} 個頻道（{scope}）")
        _yt_nightly_refresh(channels)

        candidates = _yt_nightly_pick(cfg, channels)
        summary["candidates"] = len(candidates)
        print(f"[yt-night] 挑出 {len(candidates)} 支待生成")

        for idx, cand in enumerate(candidates):
            video_id = cand["video_id"]
            job_id = f"yt-night-{video_id[:8]}-{str(uuid.uuid4())[:4]}"
            _jobs[job_id] = {
                "job_id":     job_id,
                "type":       "yt_nightly_note",
                "video_id":   video_id,
                "title":      cand["title"],
                "status":     "pending",
                "phase":      "夜間排隊中",
                "progress":   0,
                "log":        [],
                "provider":   get_note_provider(),
                "started_at": time.time(),
            }
            save_job_snapshot(_jobs[job_id])

            _run_yt_note_pipeline(_jobs[job_id], video_id, whisper=cfg["whisper_policy"])

            job = _jobs[job_id]
            entry = _entry(cand, job.get("phase", ""), job_id)
            entry["title"] = job.get("title") or cand["title"]
            status = job.get("status")

            if job.get("quota_hit"):
                # 這支撞牆了；後面的每一支都會白開一次 subprocess，整輪中止
                summary["deferred"].append(entry)
                for rest in candidates[idx + 1:]:
                    summary["deferred"].append(_entry(rest, "額度用罄，等補跑"))
                print(f"[yt-night] 額度用罄：{entry['channel']}｜{entry['title'][:40]}，"
                      f"剩 {len(candidates) - idx - 1} 支延後")
                raise _QuotaHit(job.get("quota_resets_at"))

            if status == "done":
                summary["generated"].append(entry)
            elif status == "cancelled":
                summary["skipped"].append(entry)
            else:
                summary["failed"].append(entry)
            print(f"[yt-night] {status}：{entry['channel']}｜{entry['title'][:40]}")
    except _QuotaHit as q:
        new_cfg = schedule_retry(q.resets_at)
        summary["quota_resets_at"] = q.resets_at or 0
        summary["retry_at"] = float(new_cfg.get("retry_at") or 0)
        summary["retry_count"] = int(new_cfg.get("retry_count") or 0)
        if summary["retry_at"]:
            print(f"[yt-night] claude 額度用罄，"
                  f"{datetime.fromtimestamp(summary['retry_at']):%m-%d %H:%M} 補跑"
                  f"（第 {summary['retry_count']} 次）")
        else:
            summary["error"] = f"claude 額度用罄，補跑已達 {MAX_RETRIES} 次上限，放棄本輪"
            print(f"[yt-night] {summary['error']}")
    except Exception as e:
        summary["error"] = str(e)
        print(f"[yt-night] 執行失敗：{e}")
    finally:
        summary["finished_at"] = time.time()
        mark_run_finished(summary)
        with _yt_nightly_lock:
            _yt_nightly_running = False

    if cfg.get("notify") and (summary["generated"] or summary["failed"] or "quota_resets_at" in summary):
        try:
            _yt_nightly_notify(summary)
        except Exception as e:
            print(f"[yt-night] 通知失敗：{e}")

    return summary


def start_yt_nightly_note_worker() -> None:
    """每 30 秒檢查一次是否到了排定時間。設定改動最多 30 秒內生效。"""
    global _yt_nightly_worker_started
    with _yt_nightly_lock:
        if _yt_nightly_worker_started:
            return
        _yt_nightly_worker_started = True

    def _loop():
        while True:
            time.sleep(30)
            try:
                cfg = load_schedule_settings()
                now = datetime.now()
                if not due_now(cfg, now):
                    continue
                trig = "retry" if retry_due(cfg, now) else "schedule"
                print(f"[yt-night] {now:%Y-%m-%d %H:%M} 觸發夜間筆記生成（{trig}）")
                run_nightly_notes(trigger=trig)
            except Exception as e:
                print(f"[yt-night] loop error: {e}")

    threading.Thread(target=_loop, daemon=True).start()
    cfg = load_schedule_settings()
    state = "啟用" if cfg["enabled"] else "停用"
    print(f"[yt-night] 排程 worker started（目前{state}，{cfg['hour']:02d}:{cfg['minute']:02d}）")


def _schedule_payload(cfg: dict) -> dict:
    return {
        **cfg,
        "next_run_at": next_run_at(cfg),
        "running":     _yt_nightly_running,
        "max_retries": MAX_RETRIES,
    }


@router.get("/api/settings/schedule")
def yt_get_schedule():
    return _schedule_payload(load_schedule_settings())


@router.post("/api/settings/schedule")
def yt_save_schedule(body: dict):
    allowed = ("enabled", "hour", "minute", "per_channel_limit",
               "max_notes_per_run", "whisper_policy", "notify", "catch_up_hours",
               "channels", "channels_all")
    patch = {k: v for k, v in body.items() if k in allowed}
    return _schedule_payload(save_schedule_settings(patch))


@router.get("/api/settings/schedule/preview")
def yt_preview_schedule():
    """用現有快取預覽「現在跑的話會產生哪幾篇」，不會重抓頻道也不會產生筆記。"""
    cfg = load_schedule_settings()
    candidates = _yt_nightly_pick(cfg, _yt_nightly_channels(cfg))
    return {"count": len(candidates), "candidates": candidates}


@router.get("/api/settings/schedule/channels")
def yt_schedule_channels():
    """給排程設定的頻道勾選清單（只回勾選需要的欄位，不含影片）。"""
    cfg = load_schedule_settings()
    all_selected = cfg.get("channels_all", True)
    allow = set(cfg.get("channels") or [])
    channels = [
        {
            "handle":   ch["handle"],
            "name":     ch.get("name", ch["handle"]),
            "avatar":   ch.get("avatar", ""),
            "selected": True if all_selected else (ch["handle"] in allow),
        }
        for ch in _yt_load_channels()
        if ch.get("enabled", True) and ch.get("handle")
    ]
    return {"channels": channels, "all_selected": all_selected}


@router.post("/api/settings/schedule/run-now")
def yt_run_schedule_now():
    if _yt_nightly_running:
        raise HTTPException(409, "夜間生成已經在執行中")
    threading.Thread(
        target=run_nightly_notes, kwargs={"trigger": "manual"}, daemon=True
    ).start()
    return {"status": "started"}


# ── YouTube API routes ───────────────────────────────────────────────────────

@router.get("/api/youtube/channels/{handle}/remote-videos")
def yt_remote_videos(handle: str, limit: int = 0):
    """用 yt-dlp 抓頻道影片列表，比對本地已處理狀態"""
    handle = urllib.parse.unquote(handle)
    if not handle.startswith("@"):
        handle = "@" + handle

    channel_url = f"https://www.youtube.com/{handle}/videos"
    playlist_args = ["--playlist-items", f"1-{limit}"] if limit > 0 else []
    try:
        r = subprocess.run(
            ["yt-dlp", "--flat-playlist", *playlist_args,
             "--print", YT_FLAT_VIDEO_PRINT,
             channel_url],
            capture_output=True, text=True, timeout=30,
        )
        if r.returncode != 0 and not r.stdout.strip():
            raise HTTPException(502, f"yt-dlp 失敗：{r.stderr[:200]}")
    except subprocess.TimeoutExpired:
        raise HTTPException(504, "yt-dlp 超時，請稍後再試")

    processed  = _yt_load_processed()
    local_ids  = {d.name for d in YT_DATA_DIR.iterdir() if d.is_dir()} if YT_DATA_DIR.exists() else set()
    queued_ids = {_extract_video_id(u) for u in _yt_load_queue()} - {""}

    channel_id = _yt_fetch_channel_id(handle)
    rss_dates: dict[str, str] = {}
    if channel_id:
        rss_dates = _yt_fetch_rss_dates(channel_id)

    videos = []
    for line in r.stdout.strip().splitlines():
        video = _yt_parse_flat_video_line(line, rss_dates)
        if not video:
            continue

        video_id      = video["id"]
        has_local     = video_id in local_ids
        analysis_path = YT_DATA_DIR / video_id / "analysis.json"
        title_zh      = video["title"]
        if has_local and analysis_path.exists():
            try:
                title_zh = json.loads(analysis_path.read_text()).get("title_zh") or video["title"]
            except Exception:
                pass

        videos.append({
            **video,
            "title_zh":     title_zh,
            "has_local":    has_local,
            "has_analysis": has_local and analysis_path.exists(),
            "is_processed": video_id in processed,
            "is_queued":    video_id in queued_ids,
        })

    missing_detail_ids = [
        v["id"] for v in videos
        if not v.get("upload_date") or not v.get("duration")
    ]
    details = _yt_fetch_video_details(missing_detail_ids)
    for video in videos:
        detail = details.get(video["id"], {})
        if not video.get("upload_date"):
            video["upload_date"] = detail.get("upload_date", "")
        if not video.get("duration"):
            video["duration"] = detail.get("duration", "")

    # 取頻道頭像（優先從 cache，cache miss 則同步抓一次）
    avatar = _yt_fetch_channel_avatar(handle)

    return {"handle": handle, "videos": videos, "avatar": avatar, "channel_id": channel_id}


@router.get("/api/youtube/channels")
def yt_list_channels():
    channels    = _yt_load_channels()
    local_vids  = _yt_scan_videos()
    local_by_id = {v["id"]: v for v in local_vids}

    cat_map = get_all_source_categories("yt")
    result = []
    for ch in channels:
        handle = ch.get("handle", "")
        name   = ch.get("name", handle)

        # 遠端快取
        with _remote_cache_lock:
            remote = list(_remote_yt_cache.get(handle, []))
            remote_loading = handle in _remote_yt_loading
            details_ready = handle in _remote_yt_details_ready

        cached_remote, meta = _load_remote_yt_cache_from_db(handle)
        cached_by_id = {v["id"]: v for v in cached_remote}
        if not remote:
            remote = cached_remote
            remote_loading = False
        elif cached_remote:
            merged_remote = []
            seen_remote_ids = set()
            for r in remote:
                cached = cached_by_id.get(r.get("id", ""))
                if cached:
                    # Prefer DB metadata because the in-memory cache can lag after
                    # a background detail refresh completes.
                    r = {
                        **r,
                        "upload_date": cached.get("upload_date", "") or r.get("upload_date", ""),
                        "duration": cached.get("duration", "") or r.get("duration", ""),
                        "title_zh": r.get("title_zh") or cached.get("title_zh") or cached.get("title", ""),
                    }
                merged_remote.append(r)
                if r.get("id"):
                    seen_remote_ids.add(r["id"])
            for cached in cached_remote:
                if cached.get("id") not in seen_remote_ids:
                    merged_remote.append(cached)
            remote = merged_remote
        missing_meta_count = sum(
            1 for v in remote
            if not v.get("upload_date") or not v.get("duration")
        )
        details_ready = (details_ready or bool(meta.get("details_ready"))) and missing_meta_count == 0
        cache_age = time.time() - float(meta.get("fetched_at") or 0)
        if remote and missing_meta_count and cache_age > YT_CACHE_TTL_SECONDS:
            # 只在快取本來就過期時才補抓。像 @TED 這種永遠有幾支填不到 metadata 的
            # 頻道，否則每次開頁面都會整個頻道（5000+ 支）重抓一次。過期後的重抓
            # 由背景 refresh worker 負責，這裡只是保險。
            _yt_start_remote_refresh(handle)

        # 本地歸屬此頻道的影片
        ch_local = [v for v in local_vids
                    if v["channel"].lower() == name.lower()
                    or v["channel"].replace(" ", "").lower() == name.replace(" ", "").lower()]

        # 合併
        merged: list[dict] = []
        seen_ids: set[str] = set()

        for r in remote:
            vid_id   = r["id"]
            local_v  = local_by_id.get(vid_id)
            merged.append({
                "id":           vid_id,
                "title":        r["title"],
                "title_zh":     local_v["title_zh"] if local_v and local_v.get("title_zh") else r["title_zh"],
                "channel":      name,
                "upload_date":  local_v["upload_date"] if local_v and local_v.get("upload_date") else r["upload_date"],
                "duration":     r["duration"],
                "url":          r["url"],
                "thumbnail":    r["thumbnail"],
                "has_note":     bool(local_v and local_v.get("has_note")),
                "has_analysis": bool(local_v and local_v.get("has_analysis")),
                "has_transcript": bool(local_v and local_v.get("has_transcript")),
                "is_local":     local_v is not None,
                "is_processed": bool(local_v and local_v.get("is_processed")),
            })
            seen_ids.add(vid_id)

        # 補上本地有但遠端沒覆蓋到的
        for lv in ch_local:
            if lv["id"] not in seen_ids:
                merged.append({**lv, "is_local": True})

        # 按日期降序
        merged.sort(key=lambda v: v.get("upload_date", ""), reverse=True)

        result.append({
            "handle":       handle,
            "name":         name,
            "enabled":      ch.get("enabled", True),
            "avatar":       ch.get("avatar", ""),
            "category":     cat_map.get(handle, ""),
            "video_count":  len(merged),
            "note_count":   sum(1 for v in merged if v["has_note"]),
            "remote_ready": bool(remote),
            "remote_loading": remote_loading,
            "dates_ready":   bool(remote) and details_ready,
            "missing_date_count": sum(1 for v in merged if not v.get("upload_date")),
            "videos":       merged,
        })

    return result


@router.get("/api/youtube/videos")
def yt_list_videos():
    return _yt_scan_videos()


@router.get("/api/youtube/videos/{video_id}/note")
def yt_get_note(video_id: str):
    vid_dir = YT_DATA_DIR / video_id
    has_analysis = (vid_dir / "analysis.json").exists()
    has_note_ptr = (vid_dir / "note_path.txt").exists() and Path(
        (vid_dir / "note_path.txt").read_text().strip()
    ).exists()
    has_obsidian = _yt_find_obsidian_note(video_id) is not None
    if not has_analysis and not has_note_ptr and not has_obsidian:
        raise HTTPException(404, "此影片尚無分析結果")
    return _yt_parse_note(video_id)


@router.get("/api/youtube/videos/{video_id}/note-raw")
def yt_get_note_raw(video_id: str):
    """回傳 Obsidian .md 筆記的原始文字（供複製用）"""
    vid_dir = YT_DATA_DIR / video_id
    note_ptr = vid_dir / "note_path.txt"
    if note_ptr.exists():
        md_path = Path(note_ptr.read_text().strip())
        if md_path.exists():
            return {"markdown": md_path.read_text(encoding="utf-8"), "path": str(md_path)}
    obsidian_note = _yt_find_obsidian_note(video_id)
    if obsidian_note:
        return {"markdown": obsidian_note.read_text(encoding="utf-8"), "path": str(obsidian_note)}
    raise HTTPException(404, "此影片尚無 Obsidian 筆記檔案")


@router.patch("/api/youtube/videos/{video_id}/highlight")
def yt_highlight(video_id: str, body: dict):
    """在 .md 裡把選取的文字包上或移除 ==...==（Obsidian 螢光筆語法）"""
    from podcast_routes import _apply_highlight
    text   = (body.get("text") or "").strip()
    remove = body.get("remove", False)
    if not text:
        raise HTTPException(400, "缺少 text")
    vid_dir = YT_DATA_DIR / video_id
    note_ptr = vid_dir / "note_path.txt"
    md_path = None
    if note_ptr.exists():
        candidate = Path(note_ptr.read_text().strip())
        if candidate.exists():
            md_path = candidate
    if md_path is None:
        obsidian_note = _yt_find_obsidian_note(video_id)
        if obsidian_note:
            md_path = obsidian_note
    if md_path is None:
        raise HTTPException(404, "此影片尚無筆記")
    content = md_path.read_text(encoding="utf-8")
    if remove:
        if f"=={text}==" not in content:
            return {"status": "not_found"}
        md_path.write_text(content.replace(f"=={text}==", text, 1), encoding="utf-8")
        return {"status": "removed"}
    new_content = _apply_highlight(content, text)
    if new_content is None:
        raise HTTPException(422, "在筆記中找不到此文字")
    if new_content == content:
        return {"status": "already_highlighted"}
    md_path.write_text(new_content, encoding="utf-8")
    return {"status": "ok"}


@router.patch("/api/youtube/videos/{video_id}/note")
def yt_patch_note(video_id: str, body: dict):
    """覆寫 Obsidian .md 筆記內容"""
    markdown = body.get("markdown")
    if markdown is None:
        raise HTTPException(400, "缺少 markdown")
    vid_dir = YT_DATA_DIR / video_id
    note_ptr = vid_dir / "note_path.txt"
    md_path = None
    if note_ptr.exists():
        candidate = Path(note_ptr.read_text().strip())
        if candidate.exists():
            md_path = candidate
    if md_path is None:
        md_path = _yt_find_obsidian_note(video_id)
    if md_path is None:
        raise HTTPException(404, "此影片尚無筆記")
    md_path.write_text(markdown, encoding="utf-8")
    return {"status": "ok", "path": str(md_path)}


@router.delete("/api/youtube/videos/{video_id}/note")
def yt_delete_note(video_id: str):
    """刪除 Obsidian 筆記檔案"""
    vid_dir = YT_DATA_DIR / video_id
    note_ptr = vid_dir / "note_path.txt"
    md_path = None
    if note_ptr.exists():
        candidate = Path(note_ptr.read_text().strip())
        if candidate.exists():
            md_path = candidate
    if md_path is None:
        obsidian_note = _yt_find_obsidian_note(video_id)
        if obsidian_note:
            md_path = obsidian_note
    if md_path is None:
        raise HTTPException(404, "此影片尚無筆記")
    md_path.unlink()
    if note_ptr.exists():
        note_ptr.unlink()
    analysis_path = vid_dir / "analysis.json"
    if analysis_path.exists():
        analysis_path.unlink()
    return {"deleted": str(md_path)}


def _run_yt_note_pipeline(job: dict, video_id: str, *, whisper: str = "ask") -> None:
    """抓逐字稿 → 跑 analyze.py → 寫進 inbox + 發通知。手動觸發與夜間排程共用。

    whisper="ask"  ：沒有 CC 字幕時暫停，等前端按確認才跑 Whisper（手動觸發用）
    whisper="skip" ：沒有 CC 字幕就放棄（夜間排程用，沒有人可以按確認）
    whisper="auto" ：沒有 CC 字幕直接跑 Whisper，不等確認
    """
    vid_dir = YT_DATA_DIR / video_id
    analyze_script = YT_SKILL_DIR / "scripts" / "analyze.py"

    job["status"] = "running"
    job["phase"]  = "準備逐字稿"
    url = _canonical_yt_url(video_id)

    def log(line):
        job["log"].append(line)

    try:
        if not _has_usable_yt_transcript(video_id):
            # Step 1: try CC subtitles
            job["phase"] = "抓取 CC 字幕"
            _run_yt_setup(job, url, video_id)

            if not _has_usable_yt_transcript(video_id):
                if whisper == "skip":
                    job["status"] = "cancelled"
                    job["phase"]  = "已跳過（無 CC 字幕）"
                    log("沒有 CC 字幕，依排程設定跳過，不自動跑 Whisper")
                    job["finished_at"] = time.time()
                    save_job_snapshot(job)
                    return
                if whisper == "ask":
                    # No CC — pause and wait for user to confirm Whisper
                    event = threading.Event()
                    job["_whisper_event"]    = event
                    job["_whisper_confirmed"] = None
                    job["status"] = "waiting"
                    job["phase"]  = "awaiting_whisper_confirm"
                    save_job_snapshot(job)

                    confirmed = event.wait(timeout=600)   # 10 分鐘逾時

                    if not confirmed or not job.get("_whisper_confirmed"):
                        job["status"] = "cancelled"
                        job["phase"]  = "已取消（無字幕）"
                        job["finished_at"] = time.time()
                        save_job_snapshot(job)
                        return

                # User confirmed（或 whisper="auto"）— run Whisper
                job["status"] = "running"
                _run_yt_whisper(job, url, video_id)

                if not _has_usable_yt_transcript(video_id):
                    raise RuntimeError("Whisper 轉錄完成但無可用逐字稿")

        provider = get_note_provider()
        job["provider"] = provider
        log(f"→ 呼叫 {provider.title()} 分析逐字稿...")
        job["phase"]    = "分析中"
        save_job_snapshot(job)
        proc = subprocess.Popen(
            ["python3.10", str(analyze_script), video_id],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env={**os.environ.copy(), "JOB_ID": job["job_id"], "PYTHONPATH": str(SERVER_DIR)},
            cwd=str(YT_SKILL_DIR),
        )
        job["_proc"] = proc
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.rstrip()
            if not line:
                continue
            if line.startswith("PROGRESS:"):
                parts = line.split(":", 2)
                if len(parts) >= 2:
                    try:
                        raw = int(parts[1])
                        job["progress"] = max(job.get("progress", 0), raw)
                    except ValueError:
                        pass
                    if len(parts) >= 3:
                        job["phase"] = parts[2]
            elif line.startswith("QUOTA_EXCEEDED:"):
                # analyze.py 撞到 claude 額度上限：帶 reset 時間（epoch，0 = 未知）
                job["quota_hit"] = True
                try:
                    job["quota_resets_at"] = float(line.split(":", 1)[1]) or None
                except ValueError:
                    job["quota_resets_at"] = None
                log(line)
            else:
                log(line)
        proc.wait()

        if proc.returncode == 0:
            job["status"]   = "done"
            job["phase"]    = "完成"
            job["progress"] = 100
            note_ptr = vid_dir / "note_path.txt"
            note_path = ""
            if note_ptr.exists():
                note_path = note_ptr.read_text().strip()
                log(f"筆記：{note_path}")
            # finalize.sh 的 Step 6 讀不到 vault 時會留下這個 marker：筆記寫好了，
            # 但待看清單沒進去。以前這種情況一樣標「完成」，錯誤就這樣被吞掉。
            if (vid_dir / "reading_list_pending.txt").exists():
                job["phase"] = "完成（清單待補）"
                log("⚠ 待看清單沒寫進去，條目已排入 pending queue；"
                    "補寫：python3 transcript-note/scripts/update_reading_list.py --flush")
            # 取標題
            title_zh = video_id
            analysis_path = vid_dir / "analysis.json"
            if analysis_path.exists():
                try:
                    title_zh = json.loads(analysis_path.read_text()).get("title_zh") or video_id
                except Exception:
                    pass
            job["title"] = job.get("title") or title_zh
            from notify import send_note_done
            yt_thumbnail = f"https://img.youtube.com/vi/{video_id}/maxresdefault.jpg"
            send_note_done(title_zh, "yt", analysis_path=analysis_path, image_url=yt_thumbnail)
            info_path = vid_dir / "info.json"
            channel = ""
            pub_date = ""
            thumbnail = f"https://img.youtube.com/vi/{video_id}/mqdefault.jpg"
            if info_path.exists():
                try:
                    info = json.loads(info_path.read_text())
                    channel = info.get("channel", "")
                    pub_date = info.get("upload_date", "")
                except Exception:
                    pass
            inbox_item = {
                "id":        f"yt:{video_id}",
                "type":      "yt",
                "video_id":  video_id,
                "title":     title_zh,
                "channel":   channel,
                "pub_date":     pub_date,
                "thumbnail":    thumbnail,
                "note_path":    note_path,
                "note_created": int(Path(note_path).stat().st_ctime) if note_path and Path(note_path).exists() else 0,
                "url":          f"https://www.youtube.com/watch?v={video_id}",
            }
            items = _load_inbox()
            if not any(i.get("id") == inbox_item["id"] for i in items):
                inbox_item["ts"] = time.time()
                items.insert(0, inbox_item)
                _save_inbox(items)
        elif job.get("quota_hit"):
            job["status"] = "error"
            when = job.get("quota_resets_at")
            job["phase"]  = (f"額度用罄，{datetime.fromtimestamp(when):%H:%M} 後補跑"
                             if when else "額度用罄")
        else:
            job["status"] = "error"
            job["phase"]  = "分析失敗"
    except Exception as e:
        if job.get("_cancelled") or "__cancelled__" in str(e):
            pass  # cancel_job() already set status/phase
        else:
            job["status"] = "error"
            job["phase"]  = "失敗"
            log(f"✗ 例外：{e}")

    job["finished_at"] = time.time()
    save_job_snapshot(job)


@router.post("/api/youtube/videos/{video_id}/analyze")
async def yt_start_analyze(video_id: str, request: Request):
    """觸發選定 provider 自動分析逐字稿 → 產生 analysis.json + Obsidian 筆記"""
    analyze_script = YT_SKILL_DIR / "scripts" / "analyze.py"
    if not analyze_script.exists():
        raise HTTPException(500, f"找不到 analyze.py：{analyze_script}")

    # 接收前端傳來的 title_zh，避免 fallback 讀 info.json 英文標題
    body_title = ""
    whisper = "ask"
    try:
        body = await request.json()
        if isinstance(body, dict):
            body_title = body.get("title", "")
            # 批次補跑沒有人可以按確認，用 skip/auto 才不會卡在 awaiting_whisper_confirm
            if body.get("whisper") in ("ask", "skip", "auto"):
                whisper = body["whisper"]
    except Exception:
        pass

    job_id = f"yt-{video_id[:8]}-{str(uuid.uuid4())[:4]}"
    _jobs[job_id] = {
        "job_id":     job_id,
        "type":       "yt_analyze",
        "video_id":   video_id,
        "title":      body_title,
        "status":     "pending",
        "phase":      "排隊中",
        "progress":   0,
        "log":        [],
        "provider":   get_note_provider(),
        "started_at": time.time(),
    }
    save_job_snapshot(_jobs[job_id])

    t = threading.Thread(
        target=_run_yt_note_pipeline, args=(_jobs[job_id], video_id),
        kwargs={"whisper": whisper}, daemon=True
    )
    t.start()

    return {"job_id": job_id, "video_id": video_id}


@router.post("/api/youtube/videos/{video_id}/confirm-whisper")
def yt_confirm_whisper(video_id: str):
    """使用者確認使用 Whisper 轉錄，解除 awaiting_whisper_confirm 等待。"""
    waiting = next(
        (j for j in _jobs.values()
         if j.get("video_id") == video_id
         and j.get("status") == "waiting"
         and j.get("phase") == "awaiting_whisper_confirm"),
        None,
    )
    if not waiting:
        raise HTTPException(404, "找不到等待確認的 job")
    waiting["_whisper_confirmed"] = True
    waiting["_whisper_event"].set()
    save_job_snapshot(waiting)
    return {"ok": True}


@router.post("/api/youtube/videos/{video_id}/cancel-whisper")
def yt_cancel_whisper(video_id: str):
    """使用者取消，中止 awaiting_whisper_confirm 等待。"""
    waiting = next(
        (j for j in _jobs.values()
         if j.get("video_id") == video_id
         and j.get("status") == "waiting"
         and j.get("phase") == "awaiting_whisper_confirm"),
        None,
    )
    if not waiting:
        raise HTTPException(404, "找不到等待確認的 job")
    waiting["_whisper_confirmed"] = False
    waiting["_whisper_event"].set()
    save_job_snapshot(waiting)
    return {"ok": True}


@router.get("/api/youtube/videos/{video_id}/transcript")
def yt_get_transcript(video_id: str):
    segments = _yt_parse_condensed(video_id)
    if not segments:
        raise HTTPException(404, "此影片無壓縮逐字稿")
    info_path = YT_DATA_DIR / video_id / "info.json"
    duration  = json.loads(info_path.read_text()).get("duration") if info_path.exists() else None
    return {"segments": segments, "duration": duration, "video_id": video_id}


@router.get("/api/youtube/queue")
def yt_get_queue():
    return {"queue": _yt_load_queue(), "processed_count": len(_yt_load_processed())}


@router.post("/api/youtube/queue")
def yt_add_to_queue(body: dict):
    url = (body.get("url") or "").strip()
    if not url:
        raise HTTPException(400, "缺少 url")
    video_id = _extract_video_id(url)
    if not video_id:
        raise HTTPException(422, "無法解析 YouTube video ID，請確認網址格式")

    processed = _yt_load_processed()
    if video_id in processed and _has_usable_yt_transcript(video_id):
        raise HTTPException(409, f"此影片已處理過（{video_id}）")

    with _yt_worker_lock:
        is_active = video_id in _yt_active_ids
        _yt_auto_failed_ids.discard(video_id)
    active_job_id = _yt_active_job_id(video_id) if is_active else ""
    if active_job_id:
        return {
            "video_id": video_id,
            "url": url,
            "queue_size": len(_yt_load_queue()),
            "already_queued": True,
            "job_id": active_job_id,
        }

    queue = _yt_load_queue()
    already_queued = url in queue or any(video_id in q for q in queue)

    if not already_queued:
        added = add_youtube_queue_url(video_id, _canonical_yt_url(video_id))
        already_queued = not added

    # try to find title from remote cache
    setup_title = ""
    with _remote_cache_lock:
        for cached in _remote_yt_cache.values():
            match = next((v for v in cached if v.get("id") == video_id), None)
            if match:
                setup_title = match.get("title_zh") or match.get("title", "")
                break

    job_id = f"yt-setup-{video_id[:8]}-{str(uuid.uuid4())[:4]}"
    _jobs[job_id] = {
        "job_id":     job_id,
        "type":       "yt_setup",
        "video_id":   video_id,
        "url":        url,
        "title":      setup_title,
        "status":     "pending",
        "phase":      "排隊中",
        "progress":   0,
        "log":        [],
        "started_at": time.time(),
    }
    save_job_snapshot(_jobs[job_id])

    def _run():
        job = _jobs[job_id]
        _run_yt_transcript_job(job, url, video_id)
        save_job_snapshot(job)

    threading.Thread(target=_run, daemon=True).start()

    return {
        "video_id": video_id,
        "url": url,
        "queue_size": len(queue) + (0 if already_queued else 1),
        "already_queued": already_queued,
        "job_id": job_id,
    }


@router.delete("/api/youtube/queue")
def yt_clear_queue_item(body: dict):
    url = (body.get("url") or "").strip()
    if not url:
        raise HTTPException(400, "缺少 url")
    queue = _yt_load_queue()
    new_q = [q for q in queue if q != url]
    remove_youtube_queue_url(url)
    if YT_QUEUE_FILE.exists():
        YT_QUEUE_FILE.write_text("\n".join(new_q) + ("\n" if new_q else ""), encoding="utf-8")
    return {"removed": url, "queue_size": len(new_q)}


@router.get("/api/youtube/search-channels")
def yt_search_channels(q: str, limit: int = 8):
    """用 yt-dlp 搜尋 YouTube 頻道，回傳去重的頻道清單（含頭像、handle）"""
    if not q or len(q.strip()) < 2:
        raise HTTPException(400, "搜尋關鍵字太短")
    query = q.strip()
    cache_key = (query.casefold(), limit)
    cached = _yt_search_cache.get(cache_key)
    if cached and time.time() - cached[0] < _YT_SEARCH_CACHE_TTL_SECONDS:
        return cached[1]
    try:
        r = subprocess.run(
            ["yt-dlp", f"ytsearch{limit * 3}:{query}",
             "--flat-playlist",
             "--print", "%(channel)s|%(channel_id)s|%(uploader_id)s"],
            capture_output=True, text=True, timeout=20,
        )
    except subprocess.TimeoutExpired:
        raise HTTPException(504, "搜尋超時")

    seen_ids: set[str] = set()
    results  = []
    for line in r.stdout.strip().splitlines():
        parts = line.split("|")
        if len(parts) < 3:
            continue
        name       = parts[0].strip()
        channel_id = parts[1].strip()
        uploader   = parts[2].strip()  # @Handle

        if not channel_id or channel_id == "NA" or channel_id in seen_ids:
            continue
        seen_ids.add(channel_id)

        handle = uploader if uploader.startswith("@") else f"@{uploader}"
        if handle == "@NA":
            continue
        avatar = _yt_fetch_channel_avatar(handle)
        results.append({
            "name":       name,
            "handle":     handle,
            "channel_id": channel_id,
            "thumbnail":  avatar,
            "avatar":     avatar,
        })
        if len(results) >= limit:
            break

    _yt_search_cache[cache_key] = (time.time(), results)
    return results


@router.post("/api/youtube/channels")
def yt_add_channel(body: dict):
    raw    = (body.get("handle") or "").strip()
    name   = (body.get("name") or "").strip()
    if not raw:
        raise HTTPException(400, "缺少 handle（如 @ChannelName）")

    # 若使用者貼了完整 URL，自動抽出 @handle 部分
    url_match = re.search(r'youtube\.com/(@[A-Za-z0-9_\-\.]+)', raw)
    if url_match:
        handle = url_match.group(1)
    else:
        handle = raw if raw.startswith("@") else "@" + raw

    # handle 只允許 @英數字底線連字號，拒絕含 URL 或空格的值
    if not re.match(r'^@[A-Za-z0-9_\-\.]{2,50}$', handle):
        raise HTTPException(422, f"無效的 handle 格式：{handle}（應為 @ChannelName）")

    YT_CHANNEL_CFG.parent.mkdir(parents=True, exist_ok=True)
    cfg = json.loads(YT_CHANNEL_CFG.read_text()) if YT_CHANNEL_CFG.exists() else {"channels": []}
    channels = cfg.get("channels", [])

    if any(c["handle"] == handle for c in channels):
        raise HTTPException(409, f"頻道 {handle} 已存在")

    channel_id = (body.get("channel_id") or "").strip()
    avatar     = (body.get("avatar") or "").strip()
    if _yt_is_placeholder_avatar(avatar):
        avatar = _yt_fetch_channel_avatar(handle, force=True)
    new_ch = {
        "handle":     handle,
        "name":       name or handle.lstrip("@"),
        "limit":      5,
        "display_limit": YT_REMOTE_LIMIT,
        "enabled":    True,
        **({"channel_id": channel_id} if channel_id else {}),
        **({"avatar":     avatar}     if avatar     else {}),
    }
    channels.append(new_ch)
    cfg["channels"] = channels
    YT_CHANNEL_CFG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    def _prime_new_channel():
        try:
            display_limit = _parse_display_limit(new_ch.get("display_limit", YT_REMOTE_LIMIT))
            _fetch_remote_yt_videos(handle, display_limit)
        except Exception as e:
            print(f"[yt-prime] new channel {handle} error: {e}")

    threading.Thread(target=_prime_new_channel, daemon=True).start()
    return new_ch


@router.delete("/api/youtube/channels/{handle}")
def yt_remove_channel(handle: str):
    handle = urllib.parse.unquote(handle)
    if not YT_CHANNEL_CFG.exists():
        raise HTTPException(404, "頻道設定不存在")
    cfg      = json.loads(YT_CHANNEL_CFG.read_text())
    channels = cfg.get("channels", [])
    new_list = [c for c in channels if c["handle"] != handle]
    if len(new_list) == len(channels):
        raise HTTPException(404, f"找不到頻道 {handle}")
    cfg["channels"] = new_list
    YT_CHANNEL_CFG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"deleted": handle}


@router.post("/api/youtube/channels/{handle}/refresh")
def yt_refresh_channel(handle: str):
    """Force-refresh one channel's remote video list, ignoring cached short lists."""
    handle = urllib.parse.unquote(handle)
    if not handle.startswith("@"):
        handle = "@" + handle
    _yt_start_remote_refresh(handle)
    return {"status": "started", "handle": handle}


@router.get("/api/proxy-image")
def proxy_image(url: str):
    """Proxy external images (e.g. yt3.googleusercontent.com) to avoid browser referrer blocks."""
    allowed_prefixes = (
        "https://yt3.googleusercontent.com/",
        "https://yt3.ggpht.com/",
        "https://img.youtube.com/",
        "https://i.ytimg.com/",
    )
    if not any(url.startswith(p) for p in allowed_prefixes):
        raise HTTPException(400, "不允許的圖片來源")

    cache_key = hashlib.md5(url.encode()).hexdigest()
    cache_file = _IMG_CACHE_DIR / cache_key
    if cache_file.exists():
        return Response(
            content=cache_file.read_bytes(),
            media_type="image/jpeg",
            headers={"Cache-Control": "public, max-age=604800"},
        )

    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.youtube.com/"})
        with urllib.request.urlopen(req, timeout=8) as r:
            data = r.read()
            content_type = r.headers.get("Content-Type", "image/jpeg")
        cache_file.write_bytes(data)
    except Exception as e:
        raise HTTPException(502, f"無法取得圖片：{e}")
    return Response(content=data, media_type=content_type, headers={"Cache-Control": "public, max-age=604800"})


@router.post("/api/youtube/channels/refresh-avatars")
def yt_refresh_avatars():
    """手動觸發補抓所有缺 avatar 的頻道（背景執行）。"""
    _backfill_avatars()
    return {"status": "started"}


@router.patch("/api/youtube/channels/{handle}")
def yt_update_channel(handle: str, body: dict):
    """Update mutable fields on a channel (currently: category)."""
    handle = urllib.parse.unquote(handle)
    if "category" in body:
        set_source_category("yt", handle, body["category"])
    return {"handle": handle, "category": body.get("category", "")}


# ── Category management routes ───────────────────────────────────────────────

@router.get("/api/categories")
def list_categories():
    return get_categories()


@router.post("/api/categories")
def create_category(body: dict):
    name = (body.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "缺少分類名稱")
    color = (body.get("color") or "#7c6af7").strip()
    existing = [c["name"] for c in get_categories()]
    if name in existing:
        raise HTTPException(409, f"分類「{name}」已存在")
    return add_category(name, color)


@router.patch("/api/categories/{cat_id}")
def update_category_route(cat_id: int, body: dict):
    name  = body.get("name")
    color = body.get("color")
    if name is not None:
        name = name.strip()
        if not name:
            raise HTTPException(400, "分類名稱不能為空")
    update_category(cat_id, name=name, color=color)
    return {"ok": True}


@router.delete("/api/categories/{cat_id}")
def delete_category_route(cat_id: int):
    if not delete_category(cat_id):
        raise HTTPException(404, "找不到此分類")
    return {"deleted": cat_id}

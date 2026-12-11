"""AlphaNote 消費者版 API（/api/library/*）。

現有 /api/youtube、/api/podcasters 是「頻道訂閱管理」導向的 power-user API。
這一層是給一般使用者的：貼一個連結、看得懂的進度、讀得懂的筆記、搜尋與回顧。
所有重活都轉呼叫既有 pipeline，不重複實作。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException

import library_index as indexer
import library_store as store
from cache_store import save_job_snapshot
from note_generation import get_note_provider
from settings import DATA_DIR, GENERATION_SETTINGS_PATH, YT_DATA_DIR, YT_NOTE_DIR
from state import _jobs

router = APIRouter()

VALUE_PROP = "把你沒時間看完的影片與 Podcast，變成可以搜尋、引用和回顧的個人知識庫。"

SUPPORTED_SOURCES = [
    {"id": "youtube", "label": "YouTube 影片", "example": "https://www.youtube.com/watch?v=...", "ready": True},
    {"id": "youtube_short", "label": "youtu.be 短連結", "example": "https://youtu.be/...", "ready": True},
    {"id": "podcast", "label": "Podcast 單集", "example": "Apple Podcasts / RSS 連結", "ready": False,
     "note": "目前需先在「訂閱」加入節目，之後再選集數"},
]

DEMO_VIDEO_URL = "https://www.youtube.com/watch?v=KpOW9Pk4BUs"


# ── 進度模型：把 pipeline 內部 phase 翻成使用者看得懂的五步 ──────────────

STEPS = [
    {"id": "fetch", "label": "取得來源"},
    {"id": "transcribe", "label": "轉錄語音"},
    {"id": "analyze", "label": "整理重點"},
    {"id": "compose", "label": "產生筆記"},
    {"id": "done", "label": "完成"},
]

_PHASE_TO_STEP = [
    ("排隊中", "fetch"), ("準備中", "fetch"), ("準備逐字稿", "fetch"),
    ("解析中", "fetch"), ("下載中", "fetch"), ("抓取 CC 字幕", "fetch"),
    ("抓取逐字稿", "fetch"), ("yt-dlp 完成", "fetch"),
    ("轉錄中", "transcribe"), ("Whisper", "transcribe"),
    ("awaiting_whisper_confirm", "transcribe"),
    ("啟動中", "analyze"), ("分析逐字稿中", "analyze"), ("分析中", "analyze"),
    ("寫入 analysis.json", "compose"), ("執行後處理腳本", "compose"),
    ("完成", "done"), ("Claude 完成", "compose"),
]

# 每一步的耗時估計（秒）：常數 + 影片長度係數。用在 ETA，寧可估保守一點。
_STEP_COST = {
    "fetch": (25, 0.02),
    "transcribe": (20, 0.55),   # Whisper on CPU，約 0.5x realtime
    "analyze": (45, 0.35),
    "compose": (15, 0.0),
}


def _phase_to_step(phase: str) -> str:
    p = (phase or "").strip()
    for needle, step in _PHASE_TO_STEP:
        if needle in p:
            return step
    return "analyze"


def _duration_seconds(job: dict) -> int:
    vid = job.get("video_id") or ""
    if vid:
        info = YT_DATA_DIR / vid / "info.json"
        if info.exists():
            try:
                return int(float(json.loads(info.read_text()).get("duration") or 0))
            except Exception:
                return 0
    eid = job.get("episode_id") or ""
    if eid:
        meta = DATA_DIR / eid / "meta.json"
        if meta.exists():
            try:
                raw = json.loads(meta.read_text()).get("duration") or ""
                parts = [int(x) for x in str(raw).split(":") if x.isdigit()]
                if len(parts) == 3:
                    return parts[0] * 3600 + parts[1] * 60 + parts[2]
                if len(parts) == 2:
                    return parts[0] * 60 + parts[1]
            except Exception:
                return 0
    return 0


def _needs_whisper(job: dict) -> bool:
    vid = job.get("video_id") or ""
    if not vid:
        return job.get("type", "").startswith("pod")
    return not (YT_DATA_DIR / vid / "condensed.txt").exists()


def describe_progress(job: dict) -> dict:
    """把內部 job 轉成消費者看得懂的步驟 + 剩餘時間估計。"""
    status = job.get("status", "pending")
    phase = job.get("phase", "")
    current = "done" if status == "done" else _phase_to_step(phase)
    idx = next((i for i, s in enumerate(STEPS) if s["id"] == current), 0)

    duration = _duration_seconds(job)
    uses_whisper = _needs_whisper(job)
    elapsed = time.time() - (job.get("started_at") or time.time())

    remaining = 0
    for i, step in enumerate(STEPS[:-1]):
        if i < idx:
            continue
        if step["id"] == "transcribe" and not uses_whisper:
            continue
        base, factor = _STEP_COST[step["id"]]
        cost = base + factor * duration
        if i == idx:
            frac = min(0.9, max(0.0, (job.get("progress", 0) % 25) / 25))
            cost *= 1 - frac
        remaining += cost

    steps_out = []
    for i, step in enumerate(STEPS):
        state = "done" if i < idx else ("active" if i == idx else "pending")
        if status in ("error", "cancelled") and i == idx:
            state = "failed" if status == "error" else "cancelled"
        skipped = step["id"] == "transcribe" and not uses_whisper and i != idx
        steps_out.append({
            "id": step["id"],
            "label": "已有字幕，略過轉錄" if skipped else step["label"],
            "state": "skipped" if skipped else state,
        })

    waiting_input = phase == "awaiting_whisper_confirm"
    return {
        "job_id": job.get("job_id", ""),
        "title": job.get("title") or job.get("video_id") or job.get("episode_id") or "",
        "status": status,
        "raw_phase": phase,
        "step": current,
        "steps": steps_out,
        "percent": min(99, int(job.get("progress", 0))) if status != "done" else 100,
        "elapsed_seconds": int(elapsed),
        "eta_seconds": 0 if status in ("done", "error", "cancelled") else int(remaining),
        "waiting_input": waiting_input,
        "waiting_hint": "這支影片沒有字幕，要用語音轉錄嗎？（會比較久）" if waiting_input else "",
        "can_leave": True,
        "video_id": job.get("video_id", ""),
        "note_key": ("yt:" + job["video_id"]) if job.get("video_id") else "",
        "error": job.get("phase") if status == "error" else "",
        "error_hint": _error_hint(job) if status == "error" else "",
    }


def _error_hint(job: dict) -> str:
    tail = " ".join((job.get("log") or [])[-6:])
    if "Sign in to confirm" in tail or "bot" in tail.lower():
        return "YouTube 擋了下載請求，稍後再試一次通常就好。"
    if "API key" in tail or "ANTHROPIC" in tail:
        return "生成模型還沒設定好，到「設定」選一個可用的引擎。"
    if "Whisper" in tail or "transcribe" in tail:
        return "語音轉錄失敗，可以改試有字幕的影片，或稍後重試。"
    return "可以重試一次；連續失敗的話看一下設定頁的引擎狀態。"


# ── 設定 / 上手狀態 ─────────────────────────────────────────────────

def _which(cmd: str) -> bool:
    from shutil import which
    return which(cmd) is not None


def _generation_settings() -> dict:
    try:
        return json.loads(GENERATION_SETTINGS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


@router.get("/api/library/setup")
def library_setup():
    """一般使用者只需要知道：現在能不能用？不能的話缺什麼、怎麼補。"""
    gen = _generation_settings()
    provider = get_note_provider()
    has_key = bool((gen.get("anthropic_api_key") or os.environ.get("ANTHROPIC_API_KEY") or "").strip())

    engine_ready = (
        _which("claude") if provider == "claude"
        else _which("codex") if provider == "codex"
        else has_key
    )
    checks = [
        {
            "id": "engine",
            "label": "筆記生成引擎",
            "ok": engine_ready,
            "detail": {"claude": "Claude Code（訂閱制，不需 API key）",
                       "codex": "Codex CLI",
                       "api": "Anthropic API key"}.get(provider, provider),
            "fix": "到設定頁換一個引擎，或安裝對應 CLI" if not engine_ready else "",
            "advanced": False,
        },
        {
            "id": "downloader",
            "label": "影片下載器（yt-dlp）",
            "ok": _which("yt-dlp"),
            "detail": "抓字幕與音訊用",
            "fix": "brew install yt-dlp",
            "advanced": True,
        },
        {
            "id": "vault",
            "label": "筆記存放位置",
            "ok": YT_NOTE_DIR.exists(),
            "detail": str(YT_NOTE_DIR),
            "fix": "設定 YT_NOTE_DIR 環境變數",
            "advanced": True,
        },
    ]
    counts = store.note_counts()
    return {
        "value_prop": VALUE_PROP,
        "ready": all(c["ok"] for c in checks if not c["advanced"]) and checks[1]["ok"],
        "provider": provider,
        "byok": provider == "api",
        "checks": checks,
        "supported_sources": SUPPORTED_SOURCES,
        "demo_url": DEMO_VIDEO_URL,
        "library": counts,
        "first_run": counts["total"] == 0,
        "index": store.index_size(),
    }


# ── 貼連結：估算 → 送出 ────────────────────────────────────────────────

def _extract_yt_id(url: str) -> str:
    from youtube_services import _extract_video_id
    return _extract_video_id(url) or ""


def _ytdlp_meta(url: str) -> dict:
    try:
        proc = subprocess.run(
            ["yt-dlp", "--skip-download", "--no-warnings", "--dump-single-json", url],
            capture_output=True, text=True, timeout=45,
        )
        if proc.returncode != 0:
            return {}
        return json.loads(proc.stdout)
    except Exception:
        return {}


def _fmt_minutes(seconds: float) -> str:
    m = int(round(seconds / 60))
    if m <= 1:
        return "約 1 分鐘"
    if m < 60:
        return f"約 {m} 分鐘"
    return f"約 {m // 60} 小時 {m % 60} 分"


@router.get("/api/library/estimate")
def library_estimate(url: str):
    """貼上連結後、按下產生前，先告訴使用者：多長、有沒有字幕、要等多久、大概多少錢。"""
    vid = _extract_yt_id(url)
    if not vid:
        raise HTTPException(422, "目前支援 YouTube 連結，請確認網址")

    cached_info = YT_DATA_DIR / vid / "info.json"
    meta: dict = {}
    if cached_info.exists():
        try:
            meta = json.loads(cached_info.read_text())
        except Exception:
            meta = {}
    if not meta:
        meta = _ytdlp_meta("https://www.youtube.com/watch?v=" + vid)
    if not meta:
        raise HTTPException(502, "抓不到影片資訊，稍後再試一次")

    duration = int(float(meta.get("duration") or 0))
    subs = meta.get("subtitles") or {}
    auto = meta.get("automatic_captions") or {}
    has_cc = bool(subs) or bool(auto)
    already = (YT_DATA_DIR / vid / "condensed.txt").exists()

    quick_seconds = 20 + duration * 0.02 + (0 if (has_cc or already) else duration * 0.55)
    full_seconds = quick_seconds + 45 + duration * 0.35 + 15

    # 逐字稿大約每分鐘 900 個中文字元 ≈ 450 tokens；輸出筆記約 6k tokens
    in_tokens = max(1500, int(duration / 60 * 450))
    quick_cost = in_tokens / 1e6 * 1.0 + 1500 / 1e6 * 5.0          # Haiku 級
    full_cost = in_tokens / 1e6 * 3.0 + 8000 / 1e6 * 15.0          # Sonnet 級

    note = store.get_note("yt:" + vid)
    return {
        "video_id": vid,
        "url": "https://www.youtube.com/watch?v=" + vid,
        "title": meta.get("title", ""),
        "channel": meta.get("channel") or meta.get("uploader") or "",
        "thumbnail": "https://img.youtube.com/vi/" + vid + "/mqdefault.jpg",
        "duration_seconds": duration,
        "duration_text": _fmt_minutes(duration) if duration else "",
        "has_captions": has_cc,
        "transcript_cached": already,
        "already_in_library": bool(note),
        "existing_note_key": note["key"] if note else "",
        "modes": [
            {
                "id": "quick",
                "label": "快速摘要",
                "desc": "5 個重點 + 關鍵數字，先判斷值不值得深看",
                "eta_text": _fmt_minutes(quick_seconds),
                "eta_seconds": int(quick_seconds),
                "cost_usd": round(quick_cost, 3),
            },
            {
                "id": "full",
                "label": "完整筆記",
                "desc": "章節、時間戳、可引用的完整筆記，存進知識庫",
                "eta_text": _fmt_minutes(full_seconds),
                "eta_seconds": int(full_seconds),
                "cost_usd": round(full_cost, 3),
            },
        ],
        "warning": "" if (has_cc or already) else "這支影片沒有現成字幕，需要語音轉錄，會明顯久一點。",
    }


QUICK_SYSTEM = (
    "你是一位替忙碌讀者做「值不值得深看」判斷的編輯。"
    "只根據提供的逐字稿作答，不得補充逐字稿沒有的內容。"
    "全部用繁體中文，回傳單一 JSON object，不要有其他文字。"
)

QUICK_SCHEMA = """回傳格式：
{
  "one_liner": "一句話說明這支影片在講什麼",
  "worth_it": "值得深看的人是誰、不值得的人是誰（兩句以內）",
  "points": [
    {"point": "重點敘述", "evidence": "逐字稿中支持這句話的原文片段（照抄，20-60 字）", "timestamp": "mm:ss 或空字串"}
  ],
  "numbers": ["出現的關鍵數字與其意義"],
  "open_questions": ["逐字稿沒回答、但讀者可能會想追問的問題"]
}
points 恰好 5 條，numbers 最多 3 條，open_questions 最多 2 條。"""


def _run_quick_summary(job: dict, video_id: str) -> None:
    """快速摘要：只用現成字幕 + 小模型，20-60 秒內給結果，不寫進 vault。"""
    from youtube_routes import _run_yt_setup, _has_usable_yt_transcript

    job["status"] = "running"
    try:
        if not _has_usable_yt_transcript(video_id):
            job["phase"] = "抓取 CC 字幕"
            job["progress"] = 10
            save_job_snapshot(job)
            _run_yt_setup(job, "https://www.youtube.com/watch?v=" + video_id, video_id)

        condensed = YT_DATA_DIR / video_id / "condensed.txt"
        if not condensed.exists() or condensed.stat().st_size == 0:
            raise RuntimeError("這支影片沒有可用字幕，快速摘要需要字幕；請改用『完整筆記』跑語音轉錄")

        transcript = condensed.read_text(encoding="utf-8", errors="ignore")[:120_000]
        info = {}
        info_path = YT_DATA_DIR / video_id / "info.json"
        if info_path.exists():
            try:
                info = json.loads(info_path.read_text())
            except Exception:
                info = {}

        job["phase"] = "分析中"
        job["progress"] = 40
        save_job_snapshot(job)

        from llm_backend import API_MODEL_SHORT, run_anthropic_json

        data = run_anthropic_json(
            QUICK_SYSTEM,
            f"影片標題：{info.get('title', '')}\n頻道：{info.get('channel', '')}\n\n"
            f"{QUICK_SCHEMA}\n\n逐字稿：\n{transcript}",
            model=API_MODEL_SHORT,
            max_tokens=3000,
            usage_job_id=job["job_id"],
            usage_job_type="alpha_quick",
            usage_source_title=info.get("title", video_id),
        )
        data["video_id"] = video_id
        data["title"] = info.get("title", "")
        data["channel"] = info.get("channel", "")
        data["url"] = "https://www.youtube.com/watch?v=" + video_id
        data["generated_at"] = time.time()
        data["model"] = API_MODEL_SHORT

        out = YT_DATA_DIR / video_id
        out.mkdir(parents=True, exist_ok=True)
        (out / "quick_summary.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        job["status"] = "done"
        job["phase"] = "完成"
        job["progress"] = 100
        job["quick_summary"] = True
    except Exception as exc:  # noqa: BLE001
        job["status"] = "error"
        job["phase"] = "失敗"
        job["log"].append("✗ " + str(exc))
    job["finished_at"] = time.time()
    save_job_snapshot(job)


@router.post("/api/library/add")
def library_add(body: dict):
    """單一入口：貼上連結 + 選模式，其他都不用管。"""
    url = (body.get("url") or "").strip()
    mode = (body.get("mode") or "full").strip()
    if not url:
        raise HTTPException(400, "請貼上影片連結")
    vid = _extract_yt_id(url)
    if not vid:
        raise HTTPException(422, "看起來不是 YouTube 連結。目前支援 YouTube 影片網址")

    if mode == "quick":
        if not (_generation_settings().get("anthropic_api_key") or os.environ.get("ANTHROPIC_API_KEY")):
            raise HTTPException(
                412, "快速摘要需要 Anthropic API key（設定頁貼上即可）；或直接用『完整筆記』"
            )
        job_id = "quick-" + vid[:8] + "-" + str(uuid.uuid4())[:4]
        _jobs[job_id] = {
            "job_id": job_id, "type": "alpha_quick", "video_id": vid,
            "title": body.get("title", ""), "status": "pending", "phase": "排隊中",
            "progress": 0, "log": [], "started_at": time.time(),
        }
        save_job_snapshot(_jobs[job_id])
        threading.Thread(target=_run_quick_summary, args=(_jobs[job_id], vid), daemon=True).start()
        return {"job_id": job_id, "video_id": vid, "mode": "quick"}

    from youtube_routes import _run_yt_note_pipeline

    job_id = "yt-" + vid[:8] + "-" + str(uuid.uuid4())[:4]
    _jobs[job_id] = {
        "job_id": job_id, "type": "yt_analyze", "video_id": vid,
        "title": body.get("title", ""), "status": "pending", "phase": "排隊中",
        "progress": 0, "log": [], "provider": get_note_provider(), "started_at": time.time(),
    }
    save_job_snapshot(_jobs[job_id])
    threading.Thread(
        target=_run_yt_note_pipeline,
        args=(_jobs[job_id], vid),
        kwargs={"whisper": "auto" if body.get("allow_whisper", True) else "skip"},
        daemon=True,
    ).start()
    return {"job_id": job_id, "video_id": vid, "mode": "full"}


@router.get("/api/library/quick/{video_id}")
def library_quick_result(video_id: str):
    path = YT_DATA_DIR / video_id / "quick_summary.json"
    if not path.exists():
        raise HTTPException(404, "還沒有快速摘要")
    return json.loads(path.read_text(encoding="utf-8"))


@router.get("/api/library/progress/{job_id}")
def library_progress(job_id: str):
    job = _jobs.get(job_id)
    if not job:
        from cache_store import load_job_snapshot
        job = load_job_snapshot(job_id)
    if not job:
        raise HTTPException(404, "找不到這個任務")
    return describe_progress(job)


@router.get("/api/library/activity")
def library_activity():
    """首頁用：目前正在處理什麼、剛完成什麼。"""
    active, recent = [], []
    for job in sorted(_jobs.values(), key=lambda j: j.get("started_at", 0), reverse=True):
        d = describe_progress(job)
        if job.get("status") in ("pending", "running", "waiting"):
            active.append(d)
        elif len(recent) < 5:
            recent.append(d)
    return {"active": active, "recent": recent}


# ── 知識庫：清單 / 搜尋 / 單篇 ───────────────────────────────────────

@router.get("/api/library/notes")
def library_notes(
    view: str = "all",
    tag: str = "",
    source_type: str = "",
    channel: str = "",
    limit: int = 60,
    offset: int = 0,
):
    """view: today | inbox | later | starred | read | all"""
    kwargs: dict = {"tag": tag, "source_type": source_type, "channel": channel, "limit": limit, "offset": offset}
    if view == "today":
        # 今日待讀：還沒讀、最近進來的，最多 5 篇，不要一次壓垮使用者
        items = store.list_notes(status="inbox", limit=5, tag=tag)
        return {"view": view, "items": items, "counts": store.note_counts()}
    if view in ("inbox", "later", "read"):
        kwargs["status"] = view
    elif view == "starred":
        kwargs["starred"] = True
    items = store.list_notes(**kwargs)
    return {"view": view, "items": items, "counts": store.note_counts()}


@router.get("/api/library/tags")
def library_tags(limit: int = 400):
    # 前端的主題選擇器是可搜尋的清單，不是幾顆 chip —— 給得夠多才搜得到
    return {"tags": store.all_tags(limit=limit)}


@router.get("/api/library/channels")
def library_channels():
    return {"channels": store.all_channels()}


@router.get("/api/library/search")
def library_search(q: str, limit: int = 30):
    q = (q or "").strip()
    if not q:
        return {"query": q, "items": [], "total": 0}
    items = store.search_notes(q, limit=limit)
    return {"query": q, "items": items, "total": len(items)}


_SECTION_RE = re.compile(r"^###\s+(?:(\d+)\.\s*)?(?:\[(\d{1,2}:\d{2}(?::\d{2})?)\]\([^)]*\)\s*)?(.+)$")


def _note_sections(markdown: str) -> list[dict]:
    """抓出章節標題與時間戳，前端才能做「跳到原片 / 看依據」。"""
    out = []
    for line in markdown.splitlines():
        m = _SECTION_RE.match(line.strip())
        if m:
            out.append({"index": m.group(1) or "", "timestamp": m.group(2) or "", "title": m.group(3).strip()})
    return out


# 這三條必須宣告在 /api/library/notes/{key:path} catch-all 之前 ——
# path 轉換器是貪婪的，先宣告 catch-all 的話 /raw、/transcript 會被當成 key 的一部分。
@router.get("/api/library/notes/{key:path}/raw")
def library_note_raw(key: str):
    """編輯用的完整原文（含 frontmatter）。優先取索引副本，避免 launchd 讀 vault 失敗。"""
    note = store.get_note(key)
    if not note:
        raise HTTPException(404, "找不到這篇筆記")
    raw = store.get_note_raw(key)
    if not raw:
        try:
            raw = Path(note["note_path"]).read_text(encoding="utf-8")
        except OSError as exc:
            raise HTTPException(503, f"暫時讀不到筆記原文（{exc.strerror or exc}），稍後再試") from exc
    return {"key": key, "markdown": raw, "path": note["note_path"]}


@router.patch("/api/library/notes/{key:path}")
def library_note_save(key: str, body_in: dict):
    """存回 .md，並用送進來的內容直接更新索引（不回頭讀檔）。"""
    markdown = body_in.get("markdown")
    if markdown is None:
        raise HTTPException(400, "缺少 markdown")
    note = store.get_note(key)
    if not note:
        raise HTTPException(404, "找不到這篇筆記")

    md_path = Path(note["note_path"])
    try:
        md_path.write_text(markdown, encoding="utf-8")
    except OSError as exc:
        raise HTTPException(503, f"寫入失敗（{exc.strerror or exc}）") from exc

    _, body = indexer.parse_frontmatter(markdown)
    store.update_note_content(
        key, markdown, body, indexer._extract_summary(body), indexer.chunk_markdown(body)
    )
    return {"ok": True, "key": key, "path": str(md_path)}


@router.get("/api/library/notes/{key:path}/transcript")
def library_note_transcript(key: str):
    """原始逐字稿。讀的是專案內的檔案，不受 vault 存取問題影響。"""
    note = store.get_note(key)
    if not note:
        raise HTTPException(404, "找不到這篇筆記")

    if note["source_type"] == "yt":
        from youtube_services import _yt_parse_condensed

        segments = _yt_parse_condensed(note["source_id"])
        if not segments:
            raise HTTPException(404, "這篇沒有保留逐字稿")
        return {
            "segments": segments,
            "source_url": note.get("url", ""),
            "kind": "yt",
        }

    if note["source_type"] == "pod":
        from podcast_routes import get_transcript

        data = get_transcript(note["source_id"])
        return {
            "segments": data.get("segments", []),
            "source_url": note.get("url", ""),
            "audio_url": f"/api/episodes/{note['source_id']}/audio",
            "kind": "pod",
        }

    raise HTTPException(404, "這篇筆記沒有對應的逐字稿來源")


@router.get("/api/library/notes/{key:path}")
def library_note(key: str):
    note = store.get_note(key)
    if not note:
        raise HTTPException(404, "找不到這篇筆記")
    # 內文優先取索引裡的副本。server 在 launchd 底下讀 ~/Documents 會間歇性丟
    # OSError: [Errno 11] Resource deadlock avoided，每次開筆記都讀檔會隨機 500。
    body = store.get_note_body(key)
    if not body:
        md_path = Path(note["note_path"])
        try:
            _, body = indexer.parse_frontmatter(md_path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise HTTPException(503, f"暫時讀不到筆記內容（{exc.strerror or exc}），稍後再試") from exc

    store.set_state(key, opened=True)
    quick_path = YT_DATA_DIR / note["source_id"] / "quick_summary.json" if note["source_type"] == "yt" else None

    return {
        **note,
        "markdown": body,
        "sections": _note_sections(body),
        "related": [
            {k: r[k] for k in ("key", "title", "channel", "note_date", "thumbnail", "summary")} | {"why": r["why"]}
            for r in store.related_notes(key, limit=5)
        ],
        "feedback": store.list_feedback(key, limit=20),
        "provenance": {
            "ai_generated": True,
            "engine": get_note_provider(),
            "source_url": note.get("url", ""),
            "has_transcript": _has_transcript(note),
            "note": "本筆記由 AI 依逐字稿整理，結論請以原始來源為準。",
        },
        "quick_summary": (
            json.loads(quick_path.read_text(encoding="utf-8"))
            if quick_path and quick_path.exists() else None
        ),
    }


def _has_transcript(note: dict) -> bool:
    if note["source_type"] == "yt":
        return (YT_DATA_DIR / note["source_id"] / "condensed.txt").exists()
    if note["source_type"] == "pod":
        return (DATA_DIR / note["source_id"] / "transcript.json").exists()
    return False


@router.get("/api/library/evidence/{key:path}")
def library_evidence(key: str, ts: str):
    """「這個結論的依據」：回傳該時間戳附近的逐字稿原文。"""
    note = store.get_note(key)
    if not note:
        raise HTTPException(404, "找不到這篇筆記")
    result = indexer.evidence_for(note["source_type"], note["source_id"], ts)
    if not result.get("ok"):
        raise HTTPException(404, result.get("reason", "找不到依據"))
    seconds = result["start_seconds"]
    result["source_url"] = (
        note["url"] + ("&" if "?" in note["url"] else "?") + "t=" + str(seconds) + "s"
        if note.get("url") else ""
    )
    return result


@router.post("/api/library/notes/{key:path}/state")
def library_set_state(key: str, body: dict):
    if not store.get_note(key):
        raise HTTPException(404, "找不到這篇筆記")
    return store.set_state(
        key,
        status=body.get("status"),
        starred=body.get("starred"),
        user_tags=body.get("user_tags"),
    )


@router.post("/api/library/notes/{key:path}/feedback")
def library_feedback(key: str, body: dict):
    if not store.get_note(key):
        raise HTTPException(404, "找不到這篇筆記")
    fid = store.add_feedback(
        key,
        (body.get("kind") or "wrong").strip(),
        (body.get("quote") or "").strip(),
        (body.get("comment") or "").strip(),
    )
    return {"id": fid, "ok": True}


@router.post("/api/library/reindex")
def library_reindex(body: dict | None = None):
    force = bool((body or {}).get("force"))
    return indexer.reindex(force=force)


# ── 問我的知識庫 ────────────────────────────────────────────────────

ASK_SYSTEM = (
    "你在回答使用者對「他自己的筆記庫」提出的問題。"
    "只能根據提供的筆記片段作答；片段沒提到的，明講「筆記裡沒有」。"
    "每個論點後面標註來源編號，例如 [2]。若不同來源說法互相矛盾，明確指出矛盾在哪。"
    "繁體中文，回傳單一 JSON object。"
)

ASK_SCHEMA = """回傳格式：
{
  "answer": "完整回答，論點後標 [編號]",
  "conflicts": ["不同來源互相矛盾之處，沒有就空陣列"],
  "not_covered": "筆記裡沒涵蓋、但問題需要的部分；沒有就空字串",
  "used": [1, 2]
}"""


@router.post("/api/library/ask")
def library_ask(body: dict):
    question = (body.get("question") or "").strip()
    if not question:
        raise HTTPException(400, "請輸入問題")

    hits = store.search_chunks(question, limit=14)
    if not hits:
        return {
            "question": question,
            "answer": "",
            "sources": [],
            "empty": True,
            "message": "知識庫裡找不到相關內容。換個關鍵字，或先加一些筆記。",
        }

    notes_by_key = {}
    sources, blocks = [], []
    for i, h in enumerate(hits, 1):
        key = h["key"]
        if key not in notes_by_key:
            notes_by_key[key] = store.get_note(key) or {}
        n = notes_by_key[key]
        sources.append({
            "n": i,
            "key": key,
            "title": n.get("title", ""),
            "channel": n.get("channel", ""),
            "note_date": n.get("note_date", ""),
            "url": n.get("url", ""),
            "heading": h.get("heading", ""),
        })
        blocks.append(
            f"[{i}] 來源：{n.get('title','')}（{n.get('channel','')}，{n.get('note_date','')}）\n"
            f"章節：{h.get('heading','')}\n{h.get('body','')[:1200]}"
        )

    try:
        from llm_backend import API_MODEL_SHORT, run_anthropic_json

        data = run_anthropic_json(
            ASK_SYSTEM,
            f"問題：{question}\n\n{ASK_SCHEMA}\n\n筆記片段：\n\n" + "\n\n---\n\n".join(blocks),
            model=API_MODEL_SHORT,
            max_tokens=2500,
            usage_job_type="alpha_ask",
            usage_source_title=question[:60],
        )
    except Exception as exc:  # noqa: BLE001
        # 沒有 API key 也要能用：退化成「有引用的搜尋結果」
        return {
            "question": question,
            "answer": "",
            "sources": sources,
            "degraded": True,
            "message": "無法呼叫模型（" + str(exc)[:120] + "）。以下是相關筆記片段，可自行判讀。",
            "excerpts": [{"n": s["n"], "text": h.get("body", "")[:400]} for s, h in zip(sources, hits)],
        }

    used = set(data.get("used") or [])
    answer_sources = [s for s in sources if not used or s["n"] in used]
    store.log_ask(question, data.get("answer", ""), answer_sources)
    return {
        "question": question,
        "answer": data.get("answer", ""),
        "conflicts": data.get("conflicts") or [],
        "not_covered": data.get("not_covered") or "",
        "sources": answer_sources,
        "all_sources": sources,
    }


@router.get("/api/library/ask/recent")
def library_recent_asks():
    return {"items": store.recent_asks(12)}


# ── 每週回顧 ────────────────────────────────────────────────────────

@router.get("/api/library/weekly-review")
def library_weekly_review(days: int = 7):
    since = time.time() - days * 86400
    items = store.list_notes(since_ts=since, limit=200)
    counts = store.note_counts()
    read = [i for i in items if i["status"] == "read"]
    unread = [i for i in items if i["status"] != "read"]

    tag_counter: dict[str, int] = {}
    for i in items:
        for t in i.get("tags", []):
            if t not in ("影片筆記", "YouTube", "逐字稿筆記", "Podcast"):
                tag_counter[t] = tag_counter.get(t, 0) + 1
    themes = sorted(tag_counter.items(), key=lambda x: -x[1])[:8]

    channels: dict[str, int] = {}
    for i in items:
        if i.get("channel"):
            channels[i["channel"]] = channels.get(i["channel"], 0) + 1

    return {
        "days": days,
        "new_notes": len(items),
        "read_count": len(read),
        "unread_count": len(unread),
        "library_total": counts["total"],
        "themes": [{"tag": t, "count": c} for t, c in themes],
        "channels": sorted(
            [{"channel": c, "count": n} for c, n in channels.items()], key=lambda x: -x["count"]
        )[:6],
        "starred": store.list_notes(starred=True, limit=5),
        "pick_up_where_you_left": store.list_notes(status="later", limit=5),
        "items": items[:20],
    }


@router.get("/api/library/timeline")
def library_timeline(tag: str = "", limit: int = 120):
    items = store.list_notes(tag=tag, limit=limit)
    buckets: dict[str, list] = {}
    for i in items:
        month = (i.get("note_date") or "")[:7] or "未分類"
        buckets.setdefault(month, []).append(
            {k: i[k] for k in ("key", "title", "channel", "note_date", "thumbnail", "status")}
        )
    return {
        "tag": tag,
        "months": [{"month": m, "items": v} for m, v in sorted(buckets.items(), reverse=True)],
    }

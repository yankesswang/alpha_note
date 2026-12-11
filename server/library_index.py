"""把已產生的筆記掃進 library FTS 索引。

來源三路，後面覆蓋前面（同一份 .md 只會有一個 key）：
1. YouTube：transcript-note/data/transcripts/<video_id>/note_path.txt
2. Podcast：data/episodes/<episode_id>/note_path.txt
3. Vault 掃描：YT_NOTE_DIR 底下所有 .md（涵蓋手動搬過去、或指標檔遺失的筆記）

只重建 mtime 有變動的筆記，全庫掃描一次大約幾百毫秒。
"""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

import library_store as store
from settings import DATA_DIR, YT_DATA_DIR, YT_NOTE_DIR

_CHUNK_CHARS = 1200

# 這些段落只有 wikilink 清單，會讓每篇筆記都「命中」別人的關鍵字，不進索引
_LINK_HEADINGS = ("相關筆記", "延伸閱讀", "相關連結", "同頻道", "同系列", "related", "see also", "參考連結")
_index_lock = threading.Lock()
_last_result: dict = {"ok": False, "indexed": 0, "removed": 0, "took_ms": 0, "at": 0}


# -- frontmatter / markdown 解析 ---------------------------------------

def parse_frontmatter(text: str) -> tuple[dict, str]:
    """極簡 YAML frontmatter 解析（只需要 key: value 與 list-of-dash）。"""
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text
    raw = text[3:end]
    body = text[end + 4 :].lstrip("\n")
    meta: dict = {}
    current_list_key = ""
    for line in raw.splitlines():
        if not line.strip():
            continue
        if re.match(r"^\s*-\s+", line) and current_list_key:
            meta.setdefault(current_list_key, []).append(
                line.strip()[1:].strip().strip('"').strip("'")
            )
            continue
        m = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        if not m:
            continue
        key, val = m.group(1), m.group(2).strip()
        if val == "":
            current_list_key = key
            meta.setdefault(key, [])
        else:
            current_list_key = ""
            meta[key] = val.strip('"').strip("'")
    return meta, body


def _extract_summary(body: str) -> str:
    """抓 TL;DR 段落當卡片摘要。"""
    m = re.search(r"^##+\s*TL;?DR\s*$", body, re.MULTILINE | re.IGNORECASE)
    if m:
        rest = body[m.end() :]
        stop = re.search(r"^##\s", rest, re.MULTILINE)
        block = rest[: stop.start()] if stop else rest
    else:
        block = body
    lines = [re.sub(r"^[-*]\s*", "", ln).strip() for ln in block.splitlines()]
    text = " ".join(ln for ln in lines if ln and not ln.startswith("#") and not ln.startswith("|"))
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"!\[.*?\]\(.*?\)", "", text)
    text = re.sub(r"\[(.*?)\]\(.*?\)", r"\1", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:260]


def _is_link_list(text: str) -> bool:
    """整段幾乎都是 [[wikilink]] 的清單（「同頻道影片」那種）不該進索引。

    不擋掉的話，每篇筆記都會命中它連到的所有筆記的關鍵字，搜尋與相關推薦全被洗掉。
    """
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) < 3:
        return False
    linky = sum(1 for ln in lines if ln.startswith(("- [[", "* [[", "[[")))
    return linky / len(lines) >= 0.7


def chunk_markdown(body: str) -> list[dict]:
    """依 ## / ### 標題切塊，過長的再硬切，每塊帶所屬標題。"""
    lines = body.splitlines()
    blocks: list[dict] = []
    heading = ""
    buf: list[str] = []

    def flush():
        if not buf:
            return
        text = "\n".join(buf).strip()
        if text:
            blocks.append({"heading": heading, "body": text})
        buf.clear()

    for ln in lines:
        if re.match(r"^#{2,4}\s+", ln):
            flush()
            heading = re.sub(r"^#{2,4}\s+", "", ln).strip()
            heading = re.sub(r"\[(.*?)\]\(.*?\)", r"\1", heading)
        else:
            buf.append(ln)
    flush()

    chunks: list[dict] = []
    for b in blocks:
        if any(h in b["heading"].lower() for h in _LINK_HEADINGS) or _is_link_list(b["body"]):
            continue
        text = b["body"]
        if len(text) <= _CHUNK_CHARS:
            chunks.append({"idx": len(chunks), "heading": b["heading"], "body": text})
            continue
        start = 0
        while start < len(text):
            piece = text[start : start + _CHUNK_CHARS]
            chunks.append({"idx": len(chunks), "heading": b["heading"], "body": piece})
            start += _CHUNK_CHARS
    return chunks


# -- 來源掃描 ----------------------------------------------------------

def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _note_path_from_dir(d: Path) -> Path | None:
    ptr = d / "note_path.txt"
    if not ptr.exists():
        return None
    try:
        p = Path(ptr.read_text(encoding="utf-8").strip())
    except Exception:
        return None
    return p if p.exists() and p.is_file() else None


def _fmt_duration(seconds) -> str:
    try:
        s = int(float(seconds))
    except Exception:
        return ""
    if s <= 0:
        return ""
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


_YT_ID = re.compile(
    r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|embed/|shorts/|live/)|youtu\.be/)([A-Za-z0-9_-]{11})"
)


def _yt_thumb(url: str) -> str:
    """從影片網址推縮圖。

    vault 裡的筆記如果對應的 data/transcripts/<vid>/ 已經被清掉（或筆記是別台機器
    產的），就只會被第三輪掃描撿成 file: 來源，那一輪沒有 info.json 可讀，
    縮圖欄位是寫死的空字串。但筆記自己的 frontmatter 幾乎都留著 url，
    YouTube 縮圖只需要 video id，直接推回來就好。
    """
    m = _YT_ID.search(url or "")
    return "https://img.youtube.com/vi/" + m.group(1) + "/mqdefault.jpg" if m else ""


def _collect_sources() -> dict[str, dict]:
    """key -> {source_type, source_id, note_path, channel, url, pub_date, thumbnail, duration}"""
    found: dict[str, dict] = {}
    seen_paths: set[str] = set()

    if YT_DATA_DIR.exists():
        for d in YT_DATA_DIR.iterdir():
            if not d.is_dir():
                continue
            md = _note_path_from_dir(d)
            if md is None:
                continue
            vid = d.name
            info = _read_json(d / "info.json")
            found["yt:" + vid] = {
                "source_type": "yt",
                "source_id": vid,
                "note_path": str(md),
                "channel": info.get("channel", "") or info.get("uploader", ""),
                "url": "https://www.youtube.com/watch?v=" + vid,
                "pub_date": _norm_date(info.get("upload_date", "")),
                "thumbnail": "https://img.youtube.com/vi/" + vid + "/mqdefault.jpg",
                "duration": _fmt_duration(info.get("duration", 0)),
            }
            seen_paths.add(str(md))

    if DATA_DIR.exists():
        for d in DATA_DIR.iterdir():
            if not d.is_dir():
                continue
            md = _note_path_from_dir(d)
            if md is None:
                continue
            meta = _read_json(d / "meta.json")
            info = _read_json(d / "info.json")
            found["pod:" + d.name] = {
                "source_type": "pod",
                "source_id": d.name,
                "note_path": str(md),
                "channel": meta.get("podcast") or info.get("podcast") or "",
                "url": meta.get("url") or info.get("url") or "",
                "pub_date": _norm_date(meta.get("date") or info.get("date") or ""),
                "thumbnail": meta.get("artwork") or info.get("artwork") or "",
                "duration": meta.get("duration") or info.get("duration") or "",
            }
            seen_paths.add(str(md))

    if YT_NOTE_DIR.exists():
        for md in YT_NOTE_DIR.rglob("*.md"):
            if str(md) in seen_paths or md.name.startswith("_"):
                continue  # _INDEX.md 之類的索引頁只是連結清單，不是筆記
            rel = md.relative_to(YT_NOTE_DIR)
            found["file:" + str(rel)] = {
                "source_type": "file",
                "source_id": str(rel),
                "note_path": str(md),
                "channel": rel.parts[0] if len(rel.parts) > 1 else "",
                "url": "",
                "pub_date": "",
                "thumbnail": "",
                "duration": "",
            }
    return found


def _norm_date(value: str) -> str:
    v = str(value or "").strip()
    if re.fullmatch(r"\d{8}", v):
        return v[:4] + "-" + v[4:6] + "-" + v[6:]
    return v[:10]


# -- 主流程 ------------------------------------------------------------

def reindex(force: bool = False) -> dict:
    started = time.time()
    with _index_lock:
        sources = _collect_sources()
        known = store.get_indexed_mtimes()
        indexed = 0
        failed: list[str] = []
        for key, src in sources.items():
            md = Path(src["note_path"])
            try:
                mtime = md.stat().st_mtime
            except OSError:
                continue
            if not force and abs(known.get(key, -1) - mtime) < 0.5:
                continue
            try:
                text = md.read_text(encoding="utf-8")
            except OSError as exc:
                # launchd 底下讀 ~/Documents 會 EDEADLK。靜默跳過的話會變成
                # 「索引永遠 0 筆」卻沒人知道，所以這裡要留下痕跡。
                failed.append(f"{md.name}: {exc.strerror or exc}")
                continue
            except Exception as exc:  # noqa: BLE001
                failed.append(f"{md.name}: {exc}")
                continue
            fm, body = parse_frontmatter(text)
            tags = fm.get("tags") if isinstance(fm.get("tags"), list) else []
            if isinstance(fm.get("tags"), str):
                tags = [t.strip() for t in re.split(r"[,\s]+", fm["tags"]) if t.strip()]
            url = fm.get("url") or src.get("url", "")
            meta = {
                "key": key,
                "source_type": src["source_type"],
                "source_id": src["source_id"],
                "title": fm.get("title") or md.stem,
                # channel: 是頻道 label 的正規欄位；source: 在少數早期筆記裡是影片網址
                "channel": fm.get("channel") or fm.get("source") or src.get("channel", ""),
                "url": url,
                "note_path": str(md),
                # file: 來源沒有 info.json，縮圖只能從 url 推 —— 少了這層 fallback
                # 有 68 篇 YouTube 筆記在書庫裡是空的灰底
                "thumbnail": src.get("thumbnail") or _yt_thumb(url),
                "topic": fm.get("topic", ""),
                "tags": tags,
                "pub_date": src.get("pub_date", "") or _norm_date(fm.get("date", "")),
                "note_date": _norm_date(fm.get("date", "")) or time.strftime("%Y-%m-%d", time.localtime(mtime)),
                "duration": src.get("duration", ""),
                "summary": _extract_summary(body),
                "word_count": len(body),
                "body": body,   # 存起來，讀取時不必再碰 vault（launchd TCC）
                "raw": text,    # 含 frontmatter 的完整原文，編輯用
                "mtime": mtime,
            }
            store.upsert_note(meta, chunk_markdown(body))
            indexed += 1

        # vault 讀不到時 _collect_sources 會回空的；這時候絕對不能把索引清掉。
        # launchd 底下 ~/Documents 會間歇性 EDEADLK，掃到 0 是暫時性故障，不是筆記被刪。
        stale: list[str] = []
        if sources or not known:
            stale = [k for k in known if k not in sources]
            if known and len(stale) > max(5, len(known) // 2):
                print(f"[library] 略過清理：一次要刪 {len(stale)}/{len(known)} 篇，"
                      "比較像是 vault 讀取失敗", flush=True)
                stale = []
            else:
                store.drop_notes(stale)

    if failed:
        print(f"[library] {len(failed)} 篇讀取失敗（前 3 筆）：{failed[:3]}", flush=True)
    result = {
        "ok": True,
        "indexed": indexed,
        "failed": len(failed),
        "failed_sample": failed[:3],
        "removed": len(stale),
        "total": len(sources),
        "took_ms": int((time.time() - started) * 1000),
        "at": time.time(),
    }
    global _last_result
    _last_result = result
    return result


def last_result() -> dict:
    return dict(_last_result)


def start_index_worker(interval_seconds: int = 600) -> None:
    """啟動時先建一次索引，之後定期補掃（夜間排程產生的新筆記靠這個進索引）。"""

    def _loop():
        while True:
            try:
                reindex()
            except Exception as exc:  # noqa: BLE001
                print("[library] reindex failed: " + str(exc), flush=True)
            time.sleep(max(60, interval_seconds))

    threading.Thread(target=_loop, daemon=True, name="library-index").start()


# -- 依據溯源：從逐字稿抓時間點附近的原文 -------------------------------

_TS_RE = re.compile(r"(\d{1,2}):(\d{2})(?::(\d{2}))?")


def _ts_to_seconds(ts: str) -> int:
    m = _TS_RE.search(ts or "")
    if not m:
        return -1
    a, b, c = m.group(1), m.group(2), m.group(3)
    return int(a) * 3600 + int(b) * 60 + int(c) if c else int(a) * 60 + int(b)


def _parse_vtt(path: Path) -> list[tuple[int, str]]:
    """VTT -> [(起始秒, 文字)]。

    YouTube 自動字幕是「滾動式」的：每個 cue 會把上一行原封不動再帶一次。
    直接串起來會變成一段結巴的重複文字，所以逐行跟前一行比對去重。
    """
    out: list[tuple[int, str]] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except Exception:
        return out
    cur = -1
    buf: list[str] = []
    last_line = ""

    def flush():
        nonlocal last_line
        kept = []
        for ln in buf:
            if ln and ln != last_line:
                kept.append(ln)
                last_line = ln
        if kept:
            out.append((cur, " ".join(kept).strip()))

    for ln in lines:
        if "-->" in ln:
            if cur >= 0 and buf:
                flush()
            start = ln.split("-->")[0].strip()
            parts = start.split(":")
            try:
                if len(parts) == 3:
                    cur = int(parts[0]) * 3600 + int(parts[1]) * 60 + int(float(parts[2]))
                else:
                    cur = int(parts[0]) * 60 + int(float(parts[1]))
            except ValueError:
                cur = -1
            buf = []
        elif ln.strip() and not ln.startswith("WEBVTT") and not ln.strip().isdigit():
            buf.append(re.sub(r"<[^>]+>", "", ln).strip())
    if cur >= 0 and buf:
        flush()
    return out


def evidence_for(source_type: str, source_id: str, timestamp: str, window: int = 75) -> dict:
    """回傳某個時間戳前後的逐字稿原文，讓使用者看到「這個結論的依據」。"""
    target = _ts_to_seconds(timestamp)
    if target < 0:
        return {"ok": False, "reason": "無法解析時間戳"}

    cues: list[tuple[int, str]] = []
    if source_type == "yt":
        d = YT_DATA_DIR / source_id
        vtts = sorted(d.glob("transcript*.vtt")) if d.exists() else []
        if vtts:
            cues = _parse_vtt(vtts[0])
        if not cues:
            meta = _read_json(d / "meta.json") if d.exists() else {}
            for seg in meta.get("segments", []) or []:
                try:
                    cues.append((int(float(seg.get("start", 0))), str(seg.get("text", "")).strip()))
                except Exception:
                    continue
    else:
        d = DATA_DIR / source_id
        tj = d / "transcript.json"
        if tj.exists():
            data = _read_json(tj)
            segs = data.get("segments") if isinstance(data, dict) else data
            for seg in segs or []:
                try:
                    cues.append((int(float(seg.get("start", 0))), str(seg.get("text", "")).strip()))
                except Exception:
                    continue

    if not cues:
        return {"ok": False, "reason": "找不到逐字稿，無法顯示依據"}

    picked = [t for t in cues if target - 10 <= t[0] <= target + window]
    if not picked:
        nearest = min(cues, key=lambda c: abs(c[0] - target))
        picked = [c for c in cues if nearest[0] <= c[0] <= nearest[0] + window]
    seen: set[str] = set()
    parts: list[str] = []
    for _, chunk in picked:
        if chunk and chunk not in seen:
            seen.add(chunk)
            parts.append(chunk)
    text = " ".join(parts).strip()
    return {
        "ok": bool(text),
        "timestamp": timestamp,
        "start_seconds": picked[0][0] if picked else target,
        "text": text[:1500],
    }


if __name__ == "__main__":
    # 手動重建索引。server 跑在 launchd 底下讀 ~/Documents 會 EDEADLK，
    # 從你自己的終端機跑這支就讀得到：
    #     cd alpha_note/server && python3.10 library_index.py
    import sys as _sys

    _sys.path.insert(0, str(Path(__file__).resolve().parent))
    from library_store import init_library_db

    init_library_db()
    _result = reindex(force="--force" in _sys.argv)
    print(
        f"索引完成：{_result['indexed']} 篇寫入 / 共 {_result['total']} 篇 / "
        f"讀取失敗 {_result.get('failed', 0)} 篇 / {_result['took_ms']} ms"
    )
    if _result.get("failed"):
        print("失敗範例：", _result.get("failed_sample"))
        print("→ 這通常是 launchd 的 ~/Documents 存取限制，從一般終端機執行即可。")

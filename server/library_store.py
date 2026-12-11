"""AlphaNote Library — 消費者版知識庫的儲存層。

負責三件現有 server 沒有的事：
1. 把已產生的筆記（Obsidian .md）切塊建 FTS5 全文索引 → 搜尋 / 跨筆記問答的檢索基礎
2. 閱讀狀態（未讀 / 稍後閱讀 / 已讀 / 收藏 / 使用者標籤）
3. 使用者對筆記的修正與回饋（信任機制）

沿用 cache_store 的同一個 SQLite 檔（CACHE_DB_PATH），不另開資料庫。
FTS5 用 trigram tokenizer —— unicode61 不會斷中文詞，trigram 才能讓
「記憶體」「降息」這種查詢在中文筆記裡真的搜得到。
"""

from __future__ import annotations

import json
import re
import sqlite3
import time

from settings import CACHE_DB_PATH

# trigram tokenizer 至少要 3 個字元才能建索引/查詢，短查詢走 LIKE fallback
_TRIGRAM_MIN = 3

_STATUS_VALUES = {"inbox", "later", "read"}

_GENERIC_TAGS = {"影片筆記", "YouTube", "逐字稿筆記", "Podcast", "podcast"}


def _connect() -> sqlite3.Connection:
    CACHE_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(CACHE_DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init_library_db() -> None:
    with _connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS library_notes (
                key          TEXT PRIMARY KEY,
                source_type  TEXT NOT NULL,
                source_id    TEXT NOT NULL DEFAULT '',
                title        TEXT NOT NULL DEFAULT '',
                channel      TEXT NOT NULL DEFAULT '',
                url          TEXT NOT NULL DEFAULT '',
                note_path    TEXT NOT NULL DEFAULT '',
                thumbnail    TEXT NOT NULL DEFAULT '',
                topic        TEXT NOT NULL DEFAULT '',
                tags         TEXT NOT NULL DEFAULT '[]',
                pub_date     TEXT NOT NULL DEFAULT '',
                note_date    TEXT NOT NULL DEFAULT '',
                duration     TEXT NOT NULL DEFAULT '',
                summary      TEXT NOT NULL DEFAULT '',
                word_count   INTEGER NOT NULL DEFAULT 0,
                body         TEXT NOT NULL DEFAULT '',
                raw          TEXT NOT NULL DEFAULT '',
                mtime        REAL NOT NULL DEFAULT 0,
                indexed_at   REAL NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_library_notes_mtime
                ON library_notes(mtime DESC);

            -- 清單一律按「影片發布日」排（見 _ORDER_KEY），索引要跟排序式一模一樣才吃得到
            CREATE INDEX IF NOT EXISTS idx_library_notes_pub
                ON library_notes(COALESCE(NULLIF(pub_date,''), note_date) DESC, mtime DESC);

            CREATE VIRTUAL TABLE IF NOT EXISTS library_fts USING fts5(
                key UNINDEXED,
                chunk_idx UNINDEXED,
                heading,
                body,
                tokenize='trigram'
            );

            CREATE TABLE IF NOT EXISTS library_state (
                key        TEXT PRIMARY KEY,
                status     TEXT NOT NULL DEFAULT 'inbox',
                starred    INTEGER NOT NULL DEFAULT 0,
                user_tags  TEXT NOT NULL DEFAULT '[]',
                opened_at  REAL NOT NULL DEFAULT 0,
                read_at    REAL NOT NULL DEFAULT 0,
                updated_at REAL NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_library_state_status
                ON library_state(status, updated_at DESC);

            CREATE TABLE IF NOT EXISTS library_feedback (
                id      INTEGER PRIMARY KEY AUTOINCREMENT,
                key     TEXT NOT NULL,
                kind    TEXT NOT NULL DEFAULT 'wrong',
                quote   TEXT NOT NULL DEFAULT '',
                comment TEXT NOT NULL DEFAULT '',
                ts      REAL NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_library_feedback_key
                ON library_feedback(key, ts DESC);

            CREATE TABLE IF NOT EXISTS library_ask_log (
                id       INTEGER PRIMARY KEY AUTOINCREMENT,
                question TEXT NOT NULL,
                answer   TEXT NOT NULL DEFAULT '',
                sources  TEXT NOT NULL DEFAULT '[]',
                ts       REAL NOT NULL DEFAULT 0
            );
            """
        )
        # 舊 DB 遷移：body 是後來才加的
        cols = {r[1] for r in conn.execute("PRAGMA table_info(library_notes)")}
        if "body" not in cols:
            conn.execute("ALTER TABLE library_notes ADD COLUMN body TEXT NOT NULL DEFAULT ''")
        if "raw" not in cols:
            conn.execute("ALTER TABLE library_notes ADD COLUMN raw TEXT NOT NULL DEFAULT ''")


# -- 索引 --------------------------------------------------------------

def get_indexed_mtimes() -> dict[str, float]:
    """key -> mtime，讓 indexer 只重建有變動的筆記。"""
    with _connect() as conn:
        return {r["key"]: r["mtime"] for r in conn.execute("SELECT key, mtime FROM library_notes")}


def upsert_note(meta: dict, chunks: list[dict]) -> None:
    key = meta["key"]
    now = time.time()
    with _connect() as conn:
        conn.execute("DELETE FROM library_fts WHERE key = ?", (key,))
        conn.execute(
            """
            INSERT INTO library_notes
                (key, source_type, source_id, title, channel, url, note_path, thumbnail,
                 topic, tags, pub_date, note_date, duration, summary, word_count, body, raw, mtime, indexed_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(key) DO UPDATE SET
                source_type=excluded.source_type, source_id=excluded.source_id,
                title=excluded.title, channel=excluded.channel, url=excluded.url,
                note_path=excluded.note_path, thumbnail=excluded.thumbnail,
                topic=excluded.topic, tags=excluded.tags, pub_date=excluded.pub_date,
                note_date=excluded.note_date, duration=excluded.duration,
                summary=excluded.summary, word_count=excluded.word_count,
                body=excluded.body, raw=excluded.raw,
                mtime=excluded.mtime, indexed_at=excluded.indexed_at
            """,
            (
                key,
                meta.get("source_type", ""),
                meta.get("source_id", ""),
                meta.get("title", ""),
                meta.get("channel", ""),
                meta.get("url", ""),
                meta.get("note_path", ""),
                meta.get("thumbnail", ""),
                meta.get("topic", ""),
                json.dumps(meta.get("tags", []), ensure_ascii=False),
                meta.get("pub_date", ""),
                meta.get("note_date", ""),
                meta.get("duration", ""),
                meta.get("summary", ""),
                int(meta.get("word_count", 0)),
                meta.get("body", ""),
                meta.get("raw", ""),
                float(meta.get("mtime", 0)),
                now,
            ),
        )
        conn.executemany(
            "INSERT INTO library_fts (key, chunk_idx, heading, body) VALUES (?,?,?,?)",
            [(key, c["idx"], c.get("heading", ""), c.get("body", "")) for c in chunks],
        )


def drop_notes(keys: list[str]) -> None:
    if not keys:
        return
    with _connect() as conn:
        conn.executemany("DELETE FROM library_fts WHERE key = ?", [(k,) for k in keys])
        conn.executemany("DELETE FROM library_notes WHERE key = ?", [(k,) for k in keys])


def index_size() -> dict:
    with _connect() as conn:
        notes = conn.execute("SELECT COUNT(*) c FROM library_notes").fetchone()["c"]
        chunks = conn.execute("SELECT COUNT(*) c FROM library_fts").fetchone()["c"]
        newest = conn.execute("SELECT MAX(indexed_at) m FROM library_notes").fetchone()["m"] or 0
    return {"notes": notes, "chunks": chunks, "indexed_at": newest}


# -- 讀取 --------------------------------------------------------------

def _row_to_note(row: sqlite3.Row) -> dict:
    d = dict(row)
    try:
        d["tags"] = json.loads(d.get("tags") or "[]")
    except Exception:
        d["tags"] = []
    try:
        d["user_tags"] = json.loads(d.get("user_tags") or "[]")
    except Exception:
        d["user_tags"] = []
    d["starred"] = bool(d.get("starred") or 0)
    d["status"] = d.get("status") or "inbox"
    return d


# 清單不撈 body —— 一次 100 篇會把幾 MB 的內文搬進記憶體
_LIST_COLS = (
    "n.key, n.source_type, n.source_id, n.title, n.channel, n.url, n.note_path, n.thumbnail, "
    "n.topic, n.tags, n.pub_date, n.note_date, n.duration, n.summary, n.word_count, n.mtime"
)

# 排序用「影片發布日」而不是 mtime：mtime 是 .md 的檔案異動時間，跟內容的時間幾乎無關
# （實測前 60 筆有 23 次逆序），清單看起來就像沒排過。note_date 是「我做筆記的日期」，
# 59% 擠在兩個回填批次日，同樣分不出先後。pub_date 覆蓋 462/468，缺的退回 note_date。
_ORDER_KEY = "COALESCE(NULLIF(n.pub_date,''), n.note_date)"

_LIST_SQL = f"""
    SELECT {_LIST_COLS}, COALESCE(s.status,'inbox') status, COALESCE(s.starred,0) starred,
           COALESCE(s.user_tags,'[]') user_tags, COALESCE(s.opened_at,0) opened_at,
           COALESCE(s.read_at,0) read_at
    FROM library_notes n LEFT JOIN library_state s ON s.key = n.key
"""


def list_notes(
    *,
    status: str = "",
    starred: bool = False,
    tag: str = "",
    source_type: str = "",
    channel: str = "",
    since_ts: float = 0,
    limit: int = 200,
    offset: int = 0,
) -> list[dict]:
    where: list[str] = []
    args: list = []
    if status:
        where.append("COALESCE(s.status,'inbox') = ?")
        args.append(status)
    if starred:
        where.append("COALESCE(s.starred,0) = 1")
    if source_type:
        where.append("n.source_type = ?")
        args.append(source_type)
    if channel:
        where.append("n.channel = ?")
        args.append(channel)
    if since_ts:
        where.append("n.mtime >= ?")
        args.append(since_ts)
    if tag:
        where.append("(n.tags LIKE ? OR COALESCE(s.user_tags,'[]') LIKE ?)")
        args += ['%"' + tag + '"%', '%"' + tag + '"%']
    sql = _LIST_SQL + (" WHERE " + " AND ".join(where) if where else "")
    sql += f" ORDER BY {_ORDER_KEY} DESC, n.mtime DESC LIMIT ? OFFSET ?"
    args += [limit, offset]
    with _connect() as conn:
        return [_row_to_note(r) for r in conn.execute(sql, args)]


def get_note(key: str) -> dict | None:
    with _connect() as conn:
        row = conn.execute(_LIST_SQL + " WHERE n.key = ?", (key,)).fetchone()
    return _row_to_note(row) if row else None


def get_note_body(key: str) -> str:
    """索引時就把內文存下來，讀取時不必再碰 vault。

    server 跑在 launchd 底下讀 ~/Documents 會間歇性丟
    OSError: [Errno 11] Resource deadlock avoided（TCC），
    每開一篇筆記都去讀檔的話閱讀器會隨機 500。
    """
    with _connect() as conn:
        row = conn.execute("SELECT body FROM library_notes WHERE key = ?", (key,)).fetchone()
    return (row["body"] if row else "") or ""


def get_note_raw(key: str) -> str:
    """完整原始檔內容（含 frontmatter），編輯用。"""
    with _connect() as conn:
        row = conn.execute("SELECT raw FROM library_notes WHERE key = ?", (key,)).fetchone()
    return (row["raw"] if row else "") or ""


def update_note_content(key: str, raw: str, body: str, summary: str, chunks: list[dict]) -> None:
    """使用者編輯存檔後，直接用送進來的內容更新索引。

    不回頭讀檔 —— server 在 launchd 下讀 ~/Documents 會間歇性 EDEADLK，
    存檔後馬上重讀很可能失敗，索引就會跟畫面對不起來。
    """
    with _connect() as conn:
        conn.execute(
            "UPDATE library_notes SET raw=?, body=?, summary=?, word_count=?, indexed_at=? WHERE key=?",
            (raw, body, summary, len(body), time.time(), key),
        )
        conn.execute("DELETE FROM library_fts WHERE key = ?", (key,))
        conn.executemany(
            "INSERT INTO library_fts (key, chunk_idx, heading, body) VALUES (?,?,?,?)",
            [(key, c["idx"], c.get("heading", ""), c.get("body", "")) for c in chunks],
        )


def note_counts() -> dict:
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT COALESCE(s.status,'inbox') st, COUNT(*) c
            FROM library_notes n LEFT JOIN library_state s ON s.key = n.key
            GROUP BY st
            """
        ).fetchall()
        starred = conn.execute("SELECT COUNT(*) c FROM library_state WHERE starred = 1").fetchone()["c"]
        total = conn.execute("SELECT COUNT(*) c FROM library_notes").fetchone()["c"]
    counts = {r["st"]: r["c"] for r in rows}
    return {
        "total": total,
        "inbox": counts.get("inbox", 0),
        "later": counts.get("later", 0),
        "read": counts.get("read", 0),
        "starred": starred,
    }


def all_tags(limit: int = 60) -> list[dict]:
    counter: dict[str, int] = {}
    with _connect() as conn:
        for r in conn.execute("SELECT tags FROM library_notes"):
            try:
                for t in json.loads(r["tags"] or "[]"):
                    t = str(t).strip()
                    # 「頻道/xxx」和頻道 facet 是同一件事，留在主題清單只會洗掉真正的主題
                    if t and t not in _GENERIC_TAGS and not t.startswith("頻道/"):
                        counter[t] = counter.get(t, 0) + 1
            except Exception:
                continue
        for r in conn.execute("SELECT user_tags FROM library_state"):
            try:
                for t in json.loads(r["user_tags"] or "[]"):
                    t = str(t).strip()
                    if t:
                        counter[t] = counter.get(t, 0) + 1
            except Exception:
                continue
    items = [{"tag": k, "count": v} for k, v in counter.items()]
    items.sort(key=lambda x: (-x["count"], x["tag"]))
    return items[:limit]


def all_channels(limit: int = 60) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT channel, COUNT(*) c FROM library_notes
            WHERE channel != '' GROUP BY channel ORDER BY c DESC, channel
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [{"channel": r["channel"], "count": r["c"]} for r in rows]


# -- 搜尋 --------------------------------------------------------------

def _fts_expr(query: str) -> str:
    """把使用者輸入轉成 FTS5 phrase 查詢（AND）。trigram 不吃前綴萬用字元，全部用引號詞組。"""
    terms = [t for t in re.split(r"[\s,、，]+", query.strip()) if t]
    safe = []
    for t in terms:
        t = t.replace('"', "")
        if len(t) >= _TRIGRAM_MIN:
            safe.append('"' + t + '"')
    return " AND ".join(safe)


def search_chunks(query: str, limit: int = 40) -> list[dict]:
    """回傳命中的片段（含 snippet），用於搜尋結果與 RAG 檢索。"""
    query = (query or "").strip()
    if not query:
        return []
    expr = _fts_expr(query)
    rows: list[sqlite3.Row] = []
    with _connect() as conn:
        if expr:
            try:
                rows = conn.execute(
                    """
                    SELECT key, chunk_idx, heading, body,
                           snippet(library_fts, 3, '', '', '...', 24) snip,
                           rank
                    FROM library_fts WHERE library_fts MATCH ?
                    ORDER BY rank LIMIT ?
                    """,
                    (expr, limit),
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []
        if not rows:
            # 2 字以下的中文查詢 trigram 建不了索引，退回 LIKE
            like = "%" + query + "%"
            rows = conn.execute(
                """
                SELECT key, chunk_idx, heading, body,
                       substr(body, 1, 240) snip, 0 rank
                FROM library_fts
                WHERE body LIKE ? OR heading LIKE ?
                LIMIT ?
                """,
                (like, like, limit),
            ).fetchall()
    return [dict(r) for r in rows]


def search_notes(query: str, limit: int = 30) -> list[dict]:
    """把片段命中聚合回筆記層級，每篇帶最佳片段當摘要。"""
    hits = search_chunks(query, limit=limit * 4)
    if not hits:
        return []
    best: dict[str, dict] = {}
    for h in hits:
        k = h["key"]
        entry = best.setdefault(k, {"key": k, "score": 0, "snippets": [], "headings": []})
        entry["score"] += 1
        if len(entry["snippets"]) < 3:
            entry["snippets"].append(h.get("snip") or "")
            if h.get("heading"):
                entry["headings"].append(h["heading"])
    keys = list(best)
    placeholders = ",".join("?" * len(keys))
    with _connect() as conn:
        rows = conn.execute(_LIST_SQL + " WHERE n.key IN (" + placeholders + ")", keys).fetchall()
    out = []
    for r in rows:
        note = _row_to_note(r)
        hit = best[note["key"]]
        note.update(score=hit["score"], snippets=hit["snippets"], matched_headings=hit["headings"])
        out.append(note)
    out.sort(key=lambda n: (-n["score"], -(n.get("mtime") or 0)))
    return out[:limit]


def related_notes(key: str, limit: int = 5) -> list[dict]:
    """用這篇的 topic + tags 當查詢詞去找其他筆記（同主題聚合）。"""
    note = get_note(key)
    if not note:
        return []
    terms = [str(t) for t in note.get("tags", []) if len(str(t)) >= _TRIGRAM_MIN and str(t) not in _GENERIC_TAGS][:6]
    if note.get("topic"):
        terms += [
            p.strip()
            for p in re.split(r"[/、,，]", note["topic"])
            if len(p.strip()) >= _TRIGRAM_MIN
        ]
    seen: dict[str, dict] = {}
    for term in terms[:8]:
        for cand in search_notes(term, limit=6):
            if cand["key"] == key:
                continue
            entry = seen.setdefault(cand["key"], {**cand, "overlap": 0, "why": []})
            entry["overlap"] += 1
            if term not in entry["why"]:
                entry["why"].append(term)
    out = sorted(seen.values(), key=lambda n: -n["overlap"])
    return out[:limit]


# -- 閱讀狀態 ----------------------------------------------------------

def set_state(
    key: str,
    *,
    status: str | None = None,
    starred: bool | None = None,
    user_tags: list[str] | None = None,
    opened: bool = False,
) -> dict:
    now = time.time()
    with _connect() as conn:
        conn.execute("INSERT OR IGNORE INTO library_state (key, updated_at) VALUES (?, ?)", (key, now))
        if status and status in _STATUS_VALUES:
            conn.execute(
                "UPDATE library_state SET status=?, read_at=?, updated_at=? WHERE key=?",
                (status, now if status == "read" else 0, now, key),
            )
        if starred is not None:
            conn.execute(
                "UPDATE library_state SET starred=?, updated_at=? WHERE key=?",
                (1 if starred else 0, now, key),
            )
        if user_tags is not None:
            cleaned = sorted({str(t).strip() for t in user_tags if str(t).strip()})
            conn.execute(
                "UPDATE library_state SET user_tags=?, updated_at=? WHERE key=?",
                (json.dumps(cleaned, ensure_ascii=False), now, key),
            )
        if opened:
            conn.execute("UPDATE library_state SET opened_at=? WHERE key=?", (now, key))
    return get_note(key) or {"key": key}


def get_states() -> dict[str, dict]:
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM library_state").fetchall()
    out = {}
    for r in rows:
        d = dict(r)
        try:
            d["user_tags"] = json.loads(d.get("user_tags") or "[]")
        except Exception:
            d["user_tags"] = []
        d["starred"] = bool(d["starred"])
        out[d["key"]] = d
    return out


# -- 回饋 --------------------------------------------------------------

def add_feedback(key: str, kind: str, quote: str, comment: str) -> int:
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO library_feedback (key, kind, quote, comment, ts) VALUES (?,?,?,?,?)",
            (key, kind or "wrong", quote or "", comment or "", time.time()),
        )
        return int(cur.lastrowid or 0)


def list_feedback(key: str = "", limit: int = 50) -> list[dict]:
    with _connect() as conn:
        if key:
            rows = conn.execute(
                "SELECT * FROM library_feedback WHERE key=? ORDER BY ts DESC LIMIT ?", (key, limit)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM library_feedback ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def log_ask(question: str, answer: str, sources: list[dict]) -> None:
    with _connect() as conn:
        conn.execute(
            "INSERT INTO library_ask_log (question, answer, sources, ts) VALUES (?,?,?,?)",
            (question, answer, json.dumps(sources, ensure_ascii=False), time.time()),
        )


def recent_asks(limit: int = 10) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT question, ts FROM library_ask_log ORDER BY ts DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]

"""Startup remote metadata prefetching."""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from cache_store import is_youtube_cache_fresh
from config_store import load_config
from podcast_services import _fetch_remote_pod_episodes
from settings import (
    YT_CACHE_TTL_SECONDS,
    YT_CHANNEL_CFG,
    YT_REFRESH_INTERVAL_SECONDS,
    YT_REMOTE_LIMIT,
)
from youtube_services import _fetch_remote_yt_videos, _load_remote_yt_cache_from_db

_YT_PREFETCH_WORKERS = 4


def _parse_remote_limit(value) -> int | None:
    """Return None for all videos, or a positive playlist item limit."""
    raw = str(value).strip().lower()
    if raw in ("", "none", "all", "0", "-1"):
        return None
    try:
        limit = int(raw)
    except ValueError:
        return 50
    return limit if limit > 0 else None


def _prefetch_yt_channel(ch: dict, *, require_details: bool = True) -> None:
    """抓一個頻道的遠端清單；快取還新就跳過。

    require_details=True（啟動時）：details_ready 沒填滿也重抓一次，把缺的 metadata 補上。
    require_details=False（背景 worker）：只看 TTL。有些頻道永遠有幾支填不到日期／長度
    （影片被下架、會員限定等），不這樣區分的話它們每個 tick 都會被整個頻道重抓一遍。
    """
    handle = ch.get("handle", "")
    if not handle:
        return
    try:
        cached, meta = _load_remote_yt_cache_from_db(handle)
        details_ok = meta.get("details_ready") or not require_details
        if cached and details_ok and is_youtube_cache_fresh(handle, YT_CACHE_TTL_SECONDS):
            print(f"[remote] yt {handle} loaded from db ({len(cached)} videos)")
            return
        display_limit = ch.get("display_limit", YT_REMOTE_LIMIT)
        _fetch_remote_yt_videos(handle, _parse_remote_limit(display_limit))
        print(f"[remote] yt {handle} fetched")
    except Exception as e:
        print(f"[remote] yt {handle} error: {e}")


def preload_yt_db_cache() -> None:
    """啟動時同步把所有頻道的 DB 快取載入記憶體，讓第一個 request 直接有資料。"""
    if not YT_CHANNEL_CFG.exists():
        return
    yt_cfg = json.loads(YT_CHANNEL_CFG.read_text())
    for ch in yt_cfg.get("channels", []):
        handle = ch.get("handle", "")
        if handle:
            _load_remote_yt_cache_from_db(handle)


def _prefetch_all_remote():
    """Server 啟動時背景預抓所有頻道/podcast 的遠端清單（YT 頻道並行抓取）。"""
    cfg = load_config()
    for pod in cfg.get("podcasts", []):
        try:
            _fetch_remote_pod_episodes(pod["id"])
            print(f"[remote] podcast {pod['id']} fetched")
        except Exception as e:
            print(f"[remote] podcast {pod['id']} error: {e}")

    refresh_stale_yt_channels(require_details=True)


def refresh_stale_yt_channels(*, require_details: bool = False) -> None:
    """重抓所有快取已過期的 YT 頻道清單（未過期的會在 _prefetch_yt_channel 裡跳過）。"""
    if not YT_CHANNEL_CFG.exists():
        return
    try:
        yt_cfg = json.loads(YT_CHANNEL_CFG.read_text())
    except Exception as e:
        print(f"[remote] yt 讀不到 channels.json：{e}")
        return

    channels = [ch for ch in yt_cfg.get("channels", []) if ch.get("handle")]
    with ThreadPoolExecutor(max_workers=_YT_PREFETCH_WORKERS) as pool:
        futures = {
            pool.submit(_prefetch_yt_channel, ch, require_details=require_details): ch["handle"]
            for ch in channels
        }
        for fut in as_completed(futures):
            if fut.exception():
                print(f"[remote] yt {futures[fut]} unexpected error: {fut.exception()}")


def start_yt_channel_refresh_worker() -> None:
    """定時重抓過期的頻道清單。

    在這之前，只有啟動時的 _prefetch_all_remote 會抓頻道清單，所以 server 只要不重啟，
    YT_CACHE_TTL_SECONDS 形同虛設 —— 頻道清單會一直停在啟動當天的快照（實際發生過
    連續 21 天沒更新）。
    """
    if YT_REFRESH_INTERVAL_SECONDS <= 0:
        print("[yt-refresh] worker 已停用（YT_REFRESH_INTERVAL_SECONDS <= 0）")
        return

    def _loop():
        while True:
            time.sleep(YT_REFRESH_INTERVAL_SECONDS)
            try:
                refresh_stale_yt_channels()
            except Exception as e:
                print(f"[yt-refresh] loop error: {e}")

    threading.Thread(target=_loop, daemon=True).start()
    print(
        f"[yt-refresh] worker started（每 {YT_REFRESH_INTERVAL_SECONDS}s 檢查一次，"
        f"超過 {YT_CACHE_TTL_SECONDS}s 沒更新的頻道會重抓）"
    )

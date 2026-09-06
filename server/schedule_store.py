"""夜間自動生成筆記的排程設定（讀寫 data/schedule_settings.json）。

獨立成一個模組，讓 route 層跟 worker 都能用而不互相 import。
"""

import json
import threading
import time
from datetime import datetime

from settings import SCHEDULE_SETTINGS_PATH

DEFAULT_SCHEDULE = {
    "enabled": False,
    "hour": 3,                    # 每天幾點跑（本機時區）
    "minute": 0,
    "per_channel_limit": 3,       # 每個頻道檢查最新幾支影片
    "max_notes_per_run": 10,      # 一次執行最多產幾篇筆記
    "whisper_policy": "skip",     # "skip" = 沒 CC 字幕就跳過；"auto" = 自動跑 Whisper
    "catch_up_hours": 6,          # 錯過排定時間後多久內還願意補跑（機器睡著時用）
    "channels_all": True,         # True = 所有已啟用頻道（之後新增的也自動納入）
    "channels": [],               # channels_all=False 時，只跑這些 handle
    "notify": True,               # 跑完發 Telegram 摘要
    "last_run_at": 0.0,
    "last_schedule_day": "",      # 最近一次「排程／手動」執行的日期（補跑不算，見 ran_today）
    "last_run": {},               # 上次執行摘要
    # claude 額度用罄時的補跑：retry_at = reset 之後的 epoch，0 = 沒有待補跑。
    # 設計沿用 Arthur_App/scripts/lib/claude_guard.py：reset 時間來自 claude 自己的
    # rate_limit_event，補跑不佔行程 sleep，時間到由 worker loop 自己觸發。
    "retry_at": 0.0,
    "retry_count": 0,             # 同一輪連續補跑次數，超過 MAX_RETRIES 就放棄
}

MAX_RETRIES = 3
RETRY_GRACE_SECONDS = 120         # reset 之後再等一下，別剛好卡在邊界

_lock = threading.Lock()


def _coerce_int(value, default: int, lo: int, hi: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def load_schedule_settings() -> dict:
    data = dict(DEFAULT_SCHEDULE)
    if SCHEDULE_SETTINGS_PATH.exists():
        try:
            data.update(json.loads(SCHEDULE_SETTINGS_PATH.read_text(encoding="utf-8")))
        except Exception as e:
            print(f"[yt-schedule] 讀不到 schedule_settings.json，用預設值：{e}")

    data["enabled"] = bool(data.get("enabled"))
    data["notify"] = bool(data.get("notify", True))
    data["hour"] = _coerce_int(data.get("hour"), 3, 0, 23)
    data["minute"] = _coerce_int(data.get("minute"), 0, 0, 59)
    data["per_channel_limit"] = _coerce_int(data.get("per_channel_limit"), 3, 1, 20)
    data["max_notes_per_run"] = _coerce_int(data.get("max_notes_per_run"), 10, 1, 50)
    data["catch_up_hours"] = _coerce_int(data.get("catch_up_hours"), 6, 0, 23)
    if data.get("whisper_policy") not in ("skip", "auto"):
        data["whisper_policy"] = "skip"

    data["channels_all"] = bool(data.get("channels_all", True))
    try:
        data["retry_at"] = float(data.get("retry_at") or 0)
    except (TypeError, ValueError):
        data["retry_at"] = 0.0
    data["retry_count"] = _coerce_int(data.get("retry_count"), 0, 0, 99)
    data["last_schedule_day"] = str(data.get("last_schedule_day") or "")
    raw_channels = data.get("channels")
    if isinstance(raw_channels, list):
        seen: set[str] = set()
        cleaned = []
        for handle in raw_channels:
            handle = str(handle).strip()
            if handle and handle not in seen:
                seen.add(handle)
                cleaned.append(handle)
        data["channels"] = cleaned
    else:
        data["channels"] = []
    return data


def save_schedule_settings(patch: dict) -> dict:
    """把 patch 併進現有設定後寫檔，回傳完整設定。"""
    with _lock:
        data = load_schedule_settings()
        data.update(patch)
        SCHEDULE_SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        SCHEDULE_SETTINGS_PATH.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return load_schedule_settings()


def mark_run_started(trigger: str = "schedule") -> None:
    """開跑：清掉待補跑；補跑計次，正常排程／手動則歸零並記下今天已跑。"""
    patch: dict = {"last_run_at": time.time(), "retry_at": 0.0}
    if trigger == "retry":
        patch["retry_count"] = int(load_schedule_settings().get("retry_count") or 0) + 1
    else:
        patch["retry_count"] = 0
        patch["last_schedule_day"] = datetime.now().strftime("%Y-%m-%d")
    save_schedule_settings(patch)


def schedule_retry(resets_at: float | None, grace_sec: int = RETRY_GRACE_SECONDS) -> dict:
    """額度用罄：把下一次執行排到 reset 之後。超過重試上限就不排（retry_at 維持 0）。

    resets_at 拿不到時保守等一小時再試。回傳寫檔後的完整設定。
    """
    cfg = load_schedule_settings()
    if int(cfg.get("retry_count") or 0) >= MAX_RETRIES:
        return cfg
    run_at = (resets_at or (time.time() + 3600)) + grace_sec
    return save_schedule_settings({"retry_at": run_at})


def retry_due(cfg: dict, now: datetime | None = None) -> bool:
    retry_at = float(cfg.get("retry_at") or 0)
    return retry_at > 0 and (now or datetime.now()).timestamp() >= retry_at


def mark_run_finished(summary: dict) -> None:
    save_schedule_settings({"last_run": summary})


def ran_today(cfg: dict, now: datetime | None = None) -> bool:
    """今天的排程是否已經跑過。

    只看排程／手動的那一次；額度用罄後的補跑是前一輪的延續，不算。
    否則 23:30 的排程撞牆、02:00 補跑，會讓隔天 23:30 那一輪被當成「今天跑過了」。
    """
    now = now or datetime.now()
    day = cfg.get("last_schedule_day")
    if day:
        return day == now.strftime("%Y-%m-%d")
    last = float(cfg.get("last_run_at") or 0)   # 舊設定檔沒有 last_schedule_day 時的退路
    if last <= 0:
        return False
    return datetime.fromtimestamp(last).date() == now.date()


def due_now(cfg: dict, now: datetime | None = None) -> bool:
    """現在該不該跑。

    不是只比對 HH:MM —— 機器如果在排定時間正在睡眠，醒來後仍然要補跑，
    否則 Mac 半夜睡著就等於這個功能從來沒生效過。所以只要「已經過了今天的
    排定時間、而且今天還沒跑過、而且沒超過補跑視窗」就觸發。
    """
    now = now or datetime.now()
    # 額度用罄後的補跑不受「今天跑過了」限制，也不看啟用開關（手動觸發撞牆也要補）
    if retry_due(cfg, now):
        return True
    if not cfg.get("enabled"):
        return False
    if ran_today(cfg, now):
        return False
    scheduled = now.replace(hour=cfg["hour"], minute=cfg["minute"], second=0, microsecond=0)
    if now < scheduled:
        return False
    # 至少留 2 分鐘，否則 catch_up_hours=0 時 30 秒 tick 永遠對不上那一瞬間
    window_seconds = max(cfg["catch_up_hours"] * 3600, 120)
    return (now - scheduled).total_seconds() <= window_seconds


def next_run_at(cfg: dict, now: datetime | None = None) -> float:
    """下次預定執行的 epoch 秒；停用時回 0。有待補跑時就是補跑時間。"""
    retry_at = float(cfg.get("retry_at") or 0)
    if retry_at > 0:
        return retry_at
    if not cfg.get("enabled"):
        return 0.0
    from datetime import timedelta

    now = now or datetime.now()
    target = now.replace(hour=cfg["hour"], minute=cfg["minute"], second=0, microsecond=0)
    if due_now(cfg, now):
        return target.timestamp()   # 已經過了排定時間但還在補跑視窗內
    if target <= now or ran_today(cfg, now):
        target += timedelta(days=1)
    return target.timestamp()

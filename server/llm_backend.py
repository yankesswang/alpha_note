"""Anthropic API 引擎（BYO API key）— 第三種筆記生成 provider。

與 claude CLI / codex CLI 並列：直接用使用者自己的 API key 打 Anthropic
Messages API，模型只回傳 analysis JSON 文字；寫檔與後處理由呼叫端執行。
"""

from __future__ import annotations

import json
import os
import re
import sys

from settings import GENERATION_SETTINGS_PATH

# 與 CLI 引擎相同的模型分級：長片/大逐字稿用 Sonnet，其餘用 Haiku
API_MODEL_LONG = "claude-sonnet-4-6"
API_MODEL_SHORT = "claude-haiku-4-5-20251001"
DEFAULT_MAX_TOKENS = 16000


def get_anthropic_api_key() -> str:
    """ANTHROPIC_API_KEY 環境變數優先，其次 generation_settings.json。"""
    env_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if env_key:
        return env_key
    try:
        if GENERATION_SETTINGS_PATH.exists():
            data = json.loads(GENERATION_SETTINGS_PATH.read_text(encoding="utf-8"))
            return (data.get("anthropic_api_key") or "").strip()
    except Exception:
        pass
    return ""


def pick_api_model(*, duration_sec: int = 0, transcript_bytes: int = 0) -> str:
    if duration_sec > 2700 or transcript_bytes > 80_000:
        return API_MODEL_LONG
    return API_MODEL_SHORT


def extract_json_dict(text: str) -> dict:
    """從模型回覆萃取 JSON object（容忍 ```json fence 與前後說明文字）。"""
    stripped = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", stripped, re.DOTALL)
    if fence:
        stripped = fence.group(1)
    else:
        start = stripped.find("{")
        end = stripped.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("回覆中找不到 JSON object")
        stripped = stripped[start : end + 1]
    return json.loads(stripped)


def run_anthropic_json(
    system_prompt: str,
    user_prompt: str,
    *,
    model: str,
    api_key: str = "",
    max_tokens: int = DEFAULT_MAX_TOKENS,
    usage_job_id: str = "",
    usage_job_type: str = "",
    usage_source_title: str = "",
) -> dict:
    """呼叫 Anthropic Messages API（streaming），回傳解析後的 JSON dict。

    以 PROGRESS:<n>:<phase> 行回報進度（與 CLI 引擎相同協定）。
    """
    try:
        import anthropic
    except ImportError:
        print(
            "ERROR: 未安裝 anthropic 套件，請執行 pip install anthropic",
            file=sys.stderr,
        )
        raise

    key = api_key or get_anthropic_api_key()
    if not key:
        raise RuntimeError("未設定 Anthropic API key（設定頁貼上或設 ANTHROPIC_API_KEY）")

    client = anthropic.Anthropic(api_key=key)
    print("PROGRESS:5:啟動中（Anthropic API）", flush=True)

    parts: list[str] = []
    seen_first = False
    with client.messages.stream(
        model=model,
        max_tokens=max_tokens,
        system=system_prompt,
        messages=[{"role": "user", "content": user_prompt}],
    ) as stream:
        for text in stream.text_stream:
            parts.append(text)
            if not seen_first:
                seen_first = True
                print("PROGRESS:15:分析逐字稿中", flush=True)
            else:
                approx_tokens = sum(len(p) for p in parts) // 3
                p = min(65, 15 + approx_tokens // 120)
                if p > 15 and approx_tokens % 600 < 20:
                    print(f"PROGRESS:{p}:分析中", flush=True)
        final = stream.get_final_message()

    usage = {
        "input_tokens": final.usage.input_tokens,
        "output_tokens": final.usage.output_tokens,
        "cached_input_tokens": getattr(final.usage, "cache_read_input_tokens", 0) or 0,
    }
    print(
        f"API usage: input={usage['input_tokens']}, output={usage['output_tokens']}",
        flush=True,
    )
    try:
        from cache_store import log_llm_usage

        log_llm_usage(
            provider="api",
            job_id=usage_job_id,
            job_type=usage_job_type,
            source_title=usage_source_title,
            model=model,
            usage=usage,
        )
    except Exception as exc:
        print(f"WARN: API usage 寫入失敗：{exc}", flush=True)

    if final.stop_reason == "max_tokens":
        raise RuntimeError("回覆超過 max_tokens 被截斷，請提高上限或縮短逐字稿")

    print("PROGRESS:70:解析 analysis JSON", flush=True)
    text = "".join(parts)
    try:
        data = extract_json_dict(text)
    except Exception as exc:
        preview = text[:300].replace("\n", " ")
        raise RuntimeError(f"API 回覆不是有效 JSON：{exc}（開頭：{preview}）") from exc
    print("PROGRESS:95:API 分析完成", flush=True)
    return data

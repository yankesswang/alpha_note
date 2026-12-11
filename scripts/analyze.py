#!/usr/bin/env python3.10
"""
analyze.py — 用 claude -p 分析逐字稿 → analysis.json + Obsidian 筆記

策略：
1. 去掉時間戳，完整逐字稿（不截斷）一次送進 claude -p
2. Claude 在每個 section 記錄 anchor_text（開頭句子）
3. 分析完後用 anchor_text 模糊比對原始逐字稿，補回 start_time
"""

import argparse
import difflib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SKILL_DIR      = Path(__file__).parent.parent
sys.path.insert(0, str(SKILL_DIR / "server"))
SKILL_MD       = SKILL_DIR / "SKILL.md"
CONFIG_PATH    = SKILL_DIR / "config" / "podcasts.json"
PROJECT_ROOT   = SKILL_DIR.parent.parent
INSTRUCTIONS   = PROJECT_ROOT / "instructions" / "note-investment.md"
CUSTOM_PROMPT  = SKILL_DIR / "data" / "custom_prompt.md"
TRANSCRIPTION_SETTINGS_PATH = SKILL_DIR / "data" / "transcription_settings.json"

# 全系統共用的 claude 額度守門員（Arthur_App/scripts/lib/claude_guard.py）。
# alpha_note 的大批補跑是最會吃額度的一端，它記下的 resetsAt 讓其他排程知道死區。
_ARTHUR_ROOT = Path.home() / "Projects" / "Arthur_App"
try:
    sys.path.insert(0, str(_ARTHUR_ROOT / "scripts" / "lib"))
    import claude_guard as _guard
except Exception:  # noqa: BLE001 — 守門員缺席不該讓筆記生成整個掛掉
    _guard = None

LANG_LABELS = {"zh": "繁體中文", "en": "English", "auto": "（依逐字稿語言自動判斷）"}


def get_analysis_language() -> str:
    """從 transcription_settings.json 讀取語言設定，fallback 到 zh。"""
    try:
        if TRANSCRIPTION_SETTINGS_PATH.exists():
            cfg = json.loads(TRANSCRIPTION_SETTINGS_PATH.read_text(encoding="utf-8"))
            return cfg.get("language", "zh")
    except Exception:
        pass
    return "zh"


def get_podcast_config(podcast_id: str) -> dict:
    try:
        cfg = json.loads(CONFIG_PATH.read_text())
        return next((p for p in cfg["podcasts"] if p["id"] == podcast_id), {})
    except Exception:
        return {}


def strip_timestamps(transcript_path: Path) -> str:
    """去掉時間戳，只留純文字（約壓縮 50%）"""
    lines = []
    for line in transcript_path.read_text(encoding="utf-8").splitlines():
        m = re.match(r'\[\d+:\d+\.\d+\]\s*(.*)', line.strip())
        if m and m.group(1):
            lines.append(m.group(1).strip())
    return "\n".join(lines)


def build_timestamp_index(transcript_path: Path) -> list[tuple[float, str]]:
    """建立 [(seconds, text)] 索引，供事後比對用"""
    segments = []
    for line in transcript_path.read_text(encoding="utf-8").splitlines():
        m = re.match(r'\[(\d+):(\d+\.\d+)\]\s*(.*)', line.strip())
        if m and m.group(3).strip():
            t = int(m.group(1)) * 60 + float(m.group(2))
            segments.append((t, m.group(3).strip()))
    return segments


def find_timestamp(anchor: str, segments: list[tuple[float, str]]) -> str:
    """用 anchor_text 模糊比對逐字稿，回傳 MM:SS"""
    if not anchor or not segments:
        return ""
    texts = [s[1] for s in segments]
    matches = difflib.get_close_matches(anchor, texts, n=1, cutoff=0.35)
    if matches:
        idx = texts.index(matches[0])
        t = segments[idx][0]
        return f"{int(t)//60:02d}:{int(t)%60:02d}"
    # fallback：子字串掃描
    anchor_short = anchor[:15]
    for t, text in segments:
        if anchor_short in text:
            return f"{int(t)//60:02d}:{int(t)%60:02d}"
    return ""


def backfill_timestamps(analysis_path: Path, segments: list[tuple[float, str]]):
    """讀 analysis.json，用 anchor_text 補回 start_time"""
    data = json.loads(analysis_path.read_text(encoding="utf-8"))
    changed = False
    for sec in data.get("sections", []):
        if sec.get("start_time"):
            continue  # 已有時間戳，跳過
        anchor = sec.get("anchor_text", "")
        if not anchor:
            # 從 content_points 第一行取文字
            pts = sec.get("content_points", [])
            if pts:
                anchor = re.sub(r'\*\*.*?\*\*[：:]?\s*', '', pts[0])[:30].strip()
        if anchor:
            ts = find_timestamp(anchor, segments)
            if ts:
                sec["start_time"] = ts
                changed = True
    if changed:
        analysis_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"✓ 時間戳已補回（{sum(1 for s in data['sections'] if s.get('start_time'))} / {len(data['sections'])} 段）")


def build_prompt(work_dir: Path, podcast_id: str, clean_transcript: str) -> str:
    pod      = get_podcast_config(podcast_id)
    pod_name = pod.get("name", podcast_id)
    note_dir = pod.get("note_dir", str(PROJECT_ROOT / "data"))

    # Language: transcription_settings.json > podcasts.json > fallback zh
    lang = get_analysis_language()
    if lang == "auto":
        lang = pod.get("language", "zh")
    lang_label = LANG_LABELS.get(lang, lang)

    skill_md   = SKILL_MD.read_text(encoding="utf-8")
    # Custom prompt takes priority over default note-investment.md
    if CUSTOM_PROMPT.exists():
        _custom = CUSTOM_PROMPT.read_text(encoding="utf-8").strip()
        note_instr = _custom if _custom else (INSTRUCTIONS.read_text(encoding="utf-8") if INSTRUCTIONS.exists() else "")
    elif INSTRUCTIONS.exists():
        note_instr = INSTRUCTIONS.read_text(encoding="utf-8")
    else:
        note_instr = ""

    return f"""你正在執行 podcast-note skill，模式：--transcript（從 Step 3 開始）。

## 設定
- PODCAST_ID: {podcast_id}
- PODCAST_NAME: {pod_name}
- WORK_DIR: {work_dir}
- NOTE_DIR: {note_dir}
- LANGUAGE: {lang}
- OUTPUT_LANGUAGE: {lang_label}（筆記輸出語言，標題、摘要、章節內容均使用此語言）

## 投資筆記格式規範（note-investment.md）

{note_instr}

---

## Podcast Skill 指示（SKILL.md Step 3–5）

{skill_md}

---

## 特別注意：anchor_text 欄位

逐字稿的時間戳已被移除（為了讓你可以讀完整內容）。
請在每個 section 的 JSON 中加入 `anchor_text` 欄位，填入該段落**開頭最具代表性的一句話**（直接從逐字稿摘取，字面要接近原文），例如：

```json
{{
  "title": "市場展望",
  "anchor_text": "下禮拜就正式進入5月的第一個交易日",
  "start_time": "",
  "content_points": [...]
}}
```

程式會用 `anchor_text` 自動比對原始逐字稿把時間戳補回去，你不需要填 `start_time`。

---

## 完整逐字稿（時間戳已移除，內容完整）

{clean_transcript}

---

## 執行步驟

1. 分析以上逐字稿，依 SKILL.md Step 3 格式產生 analysis.json
2. 在每個 section 加入 `anchor_text`（該段開頭句，字面接近原文）
3. 用 Write tool 寫入：{work_dir}/analysis.json
4. 執行：PODCAST_ID={podcast_id} python3.10 {SKILL_DIR}/scripts/generate_note.py {work_dir}
5. 執行：PODCAST_ID={podcast_id} python3.10 {SKILL_DIR}/scripts/update_reading_list.py {work_dir}
6. 回報：筆記路徑、章節數、關鍵洞見數
"""


def build_api_prompt(podcast_id: str, clean_transcript: str) -> tuple[str, str]:
    """Anthropic API 模式：模型只回傳 analysis JSON，寫檔與後處理由本腳本執行。"""
    pod      = get_podcast_config(podcast_id)
    pod_name = pod.get("name", podcast_id)

    lang = get_analysis_language()
    if lang == "auto":
        lang = pod.get("language", "zh")
    lang_label = LANG_LABELS.get(lang, lang)

    system_prompt = f"""你是投資 Podcast 逐字稿分析引擎。任務：從逐字稿產生分析 JSON。
你的回覆必須是單一 JSON object，不要有任何其他文字或 markdown code fence。

輸出 JSON schema：
{{
  "title_zh": "本集中文標題（保留英文專有名詞）",
  "note_type": "investment",
  "topic": "本集核心主題",
  "tags": ["主題標籤1", "主題標籤2"],
  "stocks": ["提及的股票代號，如 2330、NVDA"],
  "tldr": {{
    "核心主張": "本集在講什麼（一句話）",
    "關鍵機制_問題": "核心問題與為什麼重要",
    "重要數字": "最關鍵的具體數字",
    "風險_限制": "主要風險或結論成立的前提",
    "操作建議": "講者的操作觀點"
  }},
  "sections": [
    {{
      "title": "章節標題（{lang_label}，5-24字）",
      "anchor_text": "該段開頭最具代表性的一句話（字面接近逐字稿原文）",
      "start_time": "",
      "content_points": [
        "- **概念名稱**：一句話定義",
        "    - **子觀點**：說明內容（保留推理過程）"
      ]
    }}
  ],
  "key_insights": ["洞見1（不超過60字）", "洞見2"],
  "data_table": [{{"指標": "...", "數值": "...", "備註": "..."}}],
  "investment_framework": {{"短期": "...", "中長期": "..."}}
}}

品質要求：
- 筆記輸出語言：{lang_label}。
- 逐字稿時間戳已移除；每個 section 必填 anchor_text（程式會用它比對原稿補回時間戳），start_time 留空字串。
- 推斷 5-10 個邏輯段落；每節 5-10 bullet，保留推理鏈，不只摘要結論。
- 保留具體數字、比例、股票代號、公司與產品名；不要自行換算或補數字。"""

    user_prompt = f"""設定：
- PODCAST_ID: {podcast_id}
- PODCAST_NAME: {pod_name}

完整逐字稿（時間戳已移除）：
{clean_transcript}"""

    return system_prompt, user_prompt


def run_api_analysis(work_dir: Path, podcast_id: str, clean_transcript: str, segments):
    """API 引擎：打 Anthropic API → 寫 analysis.json → 補時間戳 → 跑後處理腳本。"""
    from llm_backend import pick_api_model, run_anthropic_json

    model = pick_api_model(transcript_bytes=len(clean_transcript.encode("utf-8")))
    print(f"→ 呼叫 Anthropic API 分析逐字稿（{podcast_id}，model={model}）...", flush=True)

    system_prompt, user_prompt = build_api_prompt(podcast_id, clean_transcript)
    data = run_anthropic_json(
        system_prompt,
        user_prompt,
        model=model,
        usage_job_id=os.environ.get("JOB_ID", f"manual:pod:{work_dir.name}"),
        usage_job_type="podcast_note",
        usage_source_title=data_title(data_dir=work_dir, fallback=podcast_id),
    )

    analysis_path = work_dir / "analysis.json"
    analysis_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    backfill_timestamps(analysis_path, segments)

    print("PROGRESS:80:執行後處理腳本", flush=True)
    env = {**os.environ, "PODCAST_ID": podcast_id}
    for script in ("generate_note.py", "update_reading_list.py"):
        proc = subprocess.run(
            ["python3.10", str(SKILL_DIR / "scripts" / script), str(work_dir)],
            env=env,
        )
        if proc.returncode != 0:
            print(f"\n✗ {script} 失敗（exit {proc.returncode}）", file=sys.stderr)
            sys.exit(proc.returncode)


def data_title(data_dir: Path, fallback: str) -> str:
    info_path = data_dir / "info.json"
    if info_path.exists():
        try:
            return json.loads(info_path.read_text(encoding="utf-8")).get("title") or fallback
        except Exception:
            pass
    return fallback


def get_note_provider_safe() -> str:
    try:
        from note_generation import get_note_provider
        return get_note_provider()
    except Exception:
        return "claude"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("work_dir")
    parser.add_argument("--podcast", default="gooaye")
    args = parser.parse_args()

    work_dir        = Path(args.work_dir)
    transcript_path = work_dir / "transcript.txt"

    if not transcript_path.exists():
        print(f"ERROR: 找不到逐字稿 {transcript_path}", file=sys.stderr)
        sys.exit(1)

    # 建立時間戳索引（供事後補回）
    segments = build_timestamp_index(transcript_path)

    # 去時間戳，完整送入
    clean = strip_timestamps(transcript_path)
    orig_chars  = transcript_path.stat().st_size
    clean_chars = len(clean.encode("utf-8"))
    print(f"→ 逐字稿：{orig_chars:,} bytes → 去時間戳後 {clean_chars:,} bytes（{clean_chars/orig_chars:.0%}），完整不截斷", flush=True)

    provider = get_note_provider_safe()
    if provider == "api":
        run_api_analysis(work_dir, args.podcast, clean, segments)
        note_path_file = work_dir / "note_path.txt"
        if note_path_file.exists():
            print(f"\n✓ 完成，筆記：{note_path_file.read_text().strip()}")
        return

    prompt = build_prompt(work_dir, args.podcast, clean)

    proc = subprocess.Popen(
        [
            "claude", "-p", prompt,
            "--dangerously-skip-permissions",
            "--add-dir", str(PROJECT_ROOT),
            *(_guard.file_agent_args() if _guard else []),  # 精簡旗標：不載 MCP／skills／CLAUDE.md、只留檔案工具
            "--output-format", "stream-json",
            "--verbose",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        env={**os.environ, "PODCAST_ID": args.podcast},
    )

    seen_assistant = False
    seen_tokens = False
    write_count = 0
    bash_count = 0
    for line in proc.stdout:
        line = line.rstrip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except Exception:
            print(line, flush=True)
            continue

        t = ev.get("type", "")
        if t == "rate_limit_event" and _guard:
            # 第一行就送出，模型還沒開工 —— 順手把 resetsAt 收進全系統共用 state，
            # 其他元件（例如 05:00 的持倉卡）才知道死區到什麼時候。
            _guard.record(ev.get("rate_limit_info") or {})
        if t == "system" and ev.get("subtype") == "init":
            print("PROGRESS:5:啟動中", flush=True)
        elif t == "assistant":
            if not seen_assistant:
                seen_assistant = True
                print("PROGRESS:15:分析逐字稿中", flush=True)
            # 第一次有 output_tokens 時報一次 30%，不再跟著 token 數跳
            usage = ev.get("message", {}).get("usage", {})
            if not seen_tokens and usage.get("output_tokens", 0) > 0:
                seen_tokens = True
                print("PROGRESS:30:分析中", flush=True)
            # detect tool_use inside content
            for block in ev.get("message", {}).get("content", []) or []:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    name = block.get("name", "")
                    if name == "Write":
                        write_count += 1
                        print(f"PROGRESS:70:寫入 analysis.json", flush=True)
                    elif name in ("Bash", "bash"):
                        bash_count += 1
                        print(f"PROGRESS:{75 + min(bash_count * 5, 15)}:執行後處理腳本", flush=True)
        elif t == "result":
            if ev.get("subtype") == "success":
                print("PROGRESS:95:Claude 完成", flush=True)
            else:
                err = ev.get("result", "") or ev.get("subtype", "")
                print(f"✗ claude 失敗：{err}", flush=True)

    proc.wait()

    if proc.returncode != 0:
        print(f"\n✗ 分析失敗（exit {proc.returncode}）", file=sys.stderr)
        sys.exit(proc.returncode)

    # 事後補回時間戳
    analysis_path = work_dir / "analysis.json"
    if analysis_path.exists():
        backfill_timestamps(analysis_path, segments)
        # 重新跑 generate_note 讓時間戳進筆記
        subprocess.run(
            ["python3.10", str(SKILL_DIR / "scripts" / "generate_note.py"), str(work_dir)],
            env={**os.environ, "PODCAST_ID": args.podcast},
        )

    note_path_file = work_dir / "note_path.txt"
    if note_path_file.exists():
        print(f"\n✓ 完成，筆記：{note_path_file.read_text().strip()}")


if __name__ == "__main__":
    main()

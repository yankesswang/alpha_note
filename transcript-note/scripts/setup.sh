#!/usr/bin/env bash
# Steps 1-3: parse URL → download metadata + CC → parse VTT → condensed.txt + info.json

YT_URL="$1"
if [ -z "$YT_URL" ]; then echo "Usage: setup.sh <youtube_url>"; exit 1; fi

# ── Step 1: Extract video ID ────────────────────────────────────────────────
VIDEO_ID=$(python3 - "$YT_URL" << 'PYEOF'
import re, sys
url = sys.argv[1]
for p in [
    r'(?:v=)([A-Za-z0-9_-]{11})',
    r'youtu\.be/([A-Za-z0-9_-]{11})',
    r'youtube\.com/(?:shorts|embed|live)/([A-Za-z0-9_-]{11})',
]:
    m = re.search(p, url)
    if m: print(m.group(1)); import sys; sys.exit(0)
print("")
PYEOF
)
if [ -z "$VIDEO_ID" ]; then echo "ERROR: Cannot extract video ID from URL"; exit 1; fi

SKILL_DIR="$(cd "$(dirname "$0")/.." && pwd)"
WORK_DIR="$SKILL_DIR/data/transcripts/$VIDEO_ID"
VAULT_ROOT="${VAULT_ROOT:-$HOME/Documents/arthurwang_DB}"
NOTE_DIR="${YT_NOTE_DIR:-$VAULT_ROOT/影片筆記}"
mkdir -p "$WORK_DIR" "$NOTE_DIR"
echo "VIDEO_ID=$VIDEO_ID"
echo "WORK_DIR=$WORK_DIR"

command -v yt-dlp >/dev/null || { echo "ERROR: yt-dlp not found. Run: pip install yt-dlp"; exit 1; }

# ── Step 2: Download metadata ───────────────────────────────────────────────
yt-dlp --dump-json --no-playlist "$YT_URL" 2>/dev/null > "$WORK_DIR/meta.json" || true
# 移除用不到的大欄位（automatic_captions 一支影片可達 10MB 以上）；下游只讀 title/channel/duration/chapters/description/webpage_url
python3 - "$WORK_DIR/meta.json" <<'PY' 2>/dev/null || true
import json, os, sys
p = sys.argv[1]
d = json.load(open(p))
for k in ("automatic_captions", "formats", "requested_formats", "thumbnails"):
    d.pop(k, None)
json.dump(d, open(p + ".tmp", "w"), ensure_ascii=False)
os.replace(p + ".tmp", p)
PY
if [ ! -s "$WORK_DIR/meta.json" ]; then
  echo '{"title":"Unknown","channel":"Unknown","duration":0,"description":"","chapters":[]}' > "$WORK_DIR/meta.json"
fi

# ── Step 2b: Download subtitles (priority: manual zh → auto zh → auto en) ──
VTT_FILE=""

# Try manual subs (zh-TW → zh-Hant → zh → en)
yt-dlp --skip-download \
  --write-subs \
  --sub-lang "zh-TW,zh-Hant,zh,en" \
  --sub-format "vtt" \
  -o "$WORK_DIR/transcript_manual.%(ext)s" \
  "$YT_URL" 2>/dev/null || true
VTT_FILE=$(ls "$WORK_DIR"/transcript_manual.*.vtt 2>/dev/null | head -1)

# Try auto subs zh family
if [ -z "$VTT_FILE" ]; then
  yt-dlp --skip-download \
    --write-auto-subs \
    --sub-lang "zh-TW,zh-Hant,zh" \
    --sub-format "vtt" \
    -o "$WORK_DIR/transcript_auto_zh.%(ext)s" \
    "$YT_URL" 2>/dev/null || true
  VTT_FILE=$(ls "$WORK_DIR"/transcript_auto_zh.*.vtt 2>/dev/null | head -1)
fi

# Try auto subs English (fallback for English-language videos)
if [ -z "$VTT_FILE" ]; then
  yt-dlp --skip-download \
    --write-auto-subs \
    --sub-lang "en" \
    --sub-format "vtt" \
    -o "$WORK_DIR/transcript_auto_en.%(ext)s" \
    "$YT_URL" 2>/dev/null || true
  VTT_FILE=$(ls "$WORK_DIR"/transcript_auto_en.*.vtt 2>/dev/null | head -1)
fi

python3 -c "
import json
d=json.load(open('$WORK_DIR/meta.json'))
ch=d.get('chapters') or []
print('Meta:', d.get('title','?')[:60], '| dur:', d.get('duration',0),'s | chapters:', len(ch))
" 2>/dev/null || true
echo "VTT:  ${VTT_FILE:-NONE}"

# ── Step 3: Parse VTT → condensed.txt + info.json ───────────────────────────
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
VTT_FILE="$VTT_FILE" WORK_DIR="$WORK_DIR" python3 "$SCRIPT_DIR/parse_vtt.py"

# ── Step 3b: 記錄字幕來源（供後續判斷是否需要 Whisper）────────────────────────
if [ -n "$VTT_FILE" ]; then
  echo "cc" > "$WORK_DIR/transcript_source.txt"
  echo "✓ CC 字幕已取得"
else
  echo "none" > "$WORK_DIR/transcript_source.txt"
  echo "⚠ 無 CC 字幕 — 可執行 Whisper 轉錄取得完整逐字稿"
fi

echo "---"
echo "Setup complete. Work dir: $WORK_DIR"
echo "VIDEO_ID=$VIDEO_ID"
echo "TRANSCRIPT_SOURCE=$(cat "$WORK_DIR/transcript_source.txt")"
echo "Next: read $WORK_DIR/condensed.txt and $WORK_DIR/info.json, write analysis.json"

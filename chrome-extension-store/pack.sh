#!/bin/bash
# Build a Chrome Web Store upload zip. Usage: bash pack.sh
set -euo pipefail
cd "$(dirname "$0")"

VERSION=$(python3 -c "import json;print(json.load(open('manifest.json'))['version'])")
OUT="dist/podcast-note-capture-v${VERSION}.zip"
mkdir -p dist
rm -f "$OUT"

zip -r "$OUT" \
  manifest.json \
  background.js \
  popup.html \
  popup.js \
  popup.css \
  icons/icon16.png \
  icons/icon32.png \
  icons/icon48.png \
  icons/icon128.png

echo ""
echo "Created $OUT"
unzip -l "$OUT"

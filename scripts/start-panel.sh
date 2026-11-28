#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
# shellcheck disable=SC1091
[[ -f "$ROOT/.env.ltx" ]] && source "$ROOT/.env.ltx"
export AI_VIDEO_LTX="${AI_VIDEO_LTX:-$ROOT/app/video/ltx_runner.py}"
export AI_VIDEO_LTX_GGUF="${AI_VIDEO_LTX_GGUF:-/mnt/models-extra/ltx-2.5/distilled/ltx-2.5-22b-distilled-Q5_K_M.gguf}"
export AI_VIDEO_LTX_COMPANIONS="${AI_VIDEO_LTX_COMPANIONS:-/mnt/models-ltx/companions}"
pkill -f 'python -m app.main' 2>/dev/null || true
sleep 1
nohup "$ROOT/.venv/bin/python" -m app.main > /tmp/novel-panel.log 2>&1 &
echo $! > /tmp/novel-panel.pid
echo "panel pid $(cat /tmp/novel-panel.pid) AI_VIDEO_LTX=$AI_VIDEO_LTX COMPANIONS=$AI_VIDEO_LTX_COMPANIONS"

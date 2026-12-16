#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
# shellcheck disable=SC1091
[[ -f "$ROOT/.env.ltx" ]] && source "$ROOT/.env.ltx"
export AI_VIDEO_LTX="${AI_VIDEO_LTX:-$ROOT/app/video/ltx_runner.py}"
# 图片生成走 conda 里的 torch/diffusers，这里显式指定，避免以 root 运行时
# Path.home() 解析成 /root/miniconda3（不存在）导致图片生成被误判为不可用。
export AI_VIDEO_IMAGE_PYTHON="${AI_VIDEO_IMAGE_PYTHON:-/home/vipuser/miniconda3/bin/python}"
export AI_VIDEO_LTX_GGUF="${AI_VIDEO_LTX_GGUF:-/mnt/models-extra/ltx-2.5/distilled/ltx-2.5-22b-distilled-Q5_K_M.gguf}"
export AI_VIDEO_LTX_COMPANIONS="${AI_VIDEO_LTX_COMPANIONS:-/mnt/models-ltx/companions}"
export AI_VIDEO_LTX_UNSLOTH="${AI_VIDEO_LTX_UNSLOTH:-http://127.0.0.1:8888}"
export AI_VIDEO_LTX_UNSLOTH_MODEL="${AI_VIDEO_LTX_UNSLOTH_MODEL:-/mnt/models-extra/ltx-2.5/distilled}"
export AI_VIDEO_LTX_UNSLOTH_KEY="${AI_VIDEO_LTX_UNSLOTH_KEY:-/mnt/models-ltx/unsloth-studio/panel.api_key}"
if [[ -z "${UNSLOTH_API_KEY:-}" && -f "${AI_VIDEO_LTX_UNSLOTH_KEY}" ]]; then
  export UNSLOTH_API_KEY="$(tr -d '\r\n' < "${AI_VIDEO_LTX_UNSLOTH_KEY}")"
fi
pkill -f 'python -m app.main' 2>/dev/null || true
sleep 1
nohup "$ROOT/.venv/bin/python" -m app.main > /tmp/novel-panel.log 2>&1 &
echo $! > /tmp/novel-panel.pid
echo "panel pid $(cat /tmp/novel-panel.pid) LTX=unsloth@$AI_VIDEO_LTX_UNSLOTH model=$AI_VIDEO_LTX_UNSLOTH_MODEL key=${UNSLOTH_API_KEY:+set}"

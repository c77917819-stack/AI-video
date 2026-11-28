#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
# shellcheck disable=SC1091
[[ -f "$ROOT/.env.ltx" ]] && source "$ROOT/.env.ltx"
export AI_VIDEO_LTX="${AI_VIDEO_LTX:-$ROOT/app/video/ltx_runner.py}"
export AI_VIDEO_LTX_GGUF="${AI_VIDEO_LTX_GGUF:-/mnt/models-extra/ltx-2.5/distilled/ltx-2.5-22b-distilled-Q5_K_M.gguf}"
export AI_VIDEO_LTX_COMPANIONS="${AI_VIDEO_LTX_COMPANIONS:-/mnt/models-ltx/companions}"
export AI_VIDEO_LTX_UNSLOTH="${AI_VIDEO_LTX_UNSLOTH:-http://127.0.0.1:8888}"
export AI_VIDEO_LTX_UNSLOTH_MODEL="${AI_VIDEO_LTX_UNSLOTH_MODEL:-/mnt/models-extra/ltx-2.5/distilled}"
export AI_VIDEO_LTX_UNSLOTH_KEY="${AI_VIDEO_LTX_UNSLOTH_KEY:-/mnt/models-ltx/unsloth-studio/panel.api_key}"
if [[ -z "${UNSLOTH_API_KEY:-}" && -f "${AI_VIDEO_LTX_UNSLOTH_KEY}" ]]; then
  export UNSLOTH_API_KEY="$(tr -d '\r\n' < "${AI_VIDEO_LTX_UNSLOTH_KEY}")"
fi
export AI_VIDEO_SDXL_PYTHON="${AI_VIDEO_SDXL_PYTHON:-/mnt/models-ltx/ltx-venv/bin/python}"
export AI_VIDEO_FLUX_PYTHON="${AI_VIDEO_FLUX_PYTHON:-/mnt/models-ltx/ltx-venv/bin/python}"
export AI_VIDEO_LATENTSYNC_REPO="${AI_VIDEO_LATENTSYNC_REPO:-/mnt/models-ltx/LatentSync}"
export AI_VIDEO_LATENTSYNC_PYTHON="${AI_VIDEO_LATENTSYNC_PYTHON:-/home/vipuser/miniconda3/envs/latentsync/bin/python}"
export AI_VIDEO_LATENTSYNC_CKPT="${AI_VIDEO_LATENTSYNC_CKPT:-/mnt/models-ltx/latentsync-checkpoints/latentsync_unet.pt}"
export AI_VIDEO_LATENTSYNC_WHISPER="${AI_VIDEO_LATENTSYNC_WHISPER:-/mnt/models-ltx/latentsync-checkpoints/whisper/tiny.pt}"
export AI_VIDEO_LATENTSYNC_UNET_CFG="${AI_VIDEO_LATENTSYNC_UNET_CFG:-/mnt/models-ltx/LatentSync/configs/unet/stage2_512.yaml}"
export HF_ENDPOINT="${HF_ENDPOINT:-https://hf-mirror.com}"
export HF_HOME="${HF_HOME:-/mnt/models-ltx/hf-cache}"
pkill -f 'python -m app.main' 2>/dev/null || true
sleep 1
nohup "$ROOT/.venv/bin/python" -m app.main > /tmp/novel-panel.log 2>&1 &
echo $! > /tmp/novel-panel.pid
echo "panel pid $(cat /tmp/novel-panel.pid) LTX=unsloth@$AI_VIDEO_LTX_UNSLOTH LatentSync=${AI_VIDEO_LATENTSYNC_CKPT}"

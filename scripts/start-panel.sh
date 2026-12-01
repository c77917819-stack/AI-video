#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
# shellcheck disable=SC1091
[[ -f "$ROOT/.env.ltx" ]] && source "$ROOT/.env.ltx"
export AI_VIDEO_LTX="${AI_VIDEO_LTX:-$ROOT/app/video/ltx_runner.py}"
export AI_VIDEO_LTX_GGUF="${AI_VIDEO_LTX_GGUF:-/mnt/models-ltx/ltx-2.5/distilled/ltx-2.5-22b-distilled-Q5_K_M.gguf}"
export AI_VIDEO_LTX_COMPANIONS="${AI_VIDEO_LTX_COMPANIONS:-/mnt/models-ltx/companions}"
export AI_VIDEO_LTX_UNSLOTH="${AI_VIDEO_LTX_UNSLOTH:-http://127.0.0.1:8888}"
export AI_VIDEO_LTX_UNSLOTH_MODEL="${AI_VIDEO_LTX_UNSLOTH_MODEL:-/mnt/models-ltx/ltx-2.5/distilled}"
export AI_VIDEO_LTX_UNSLOTH_KEY="${AI_VIDEO_LTX_UNSLOTH_KEY:-/mnt/models-ltx/unsloth-studio/panel.api_key}"
export UNSLOTH_STUDIO_HOME="${UNSLOTH_STUDIO_HOME:-/mnt/models-ltx/unsloth-studio}"
if [[ -z "${UNSLOTH_API_KEY:-}" && -f "${AI_VIDEO_LTX_UNSLOTH_KEY}" ]]; then
  export UNSLOTH_API_KEY="$(tr -d '\r\n' < "${AI_VIDEO_LTX_UNSLOTH_KEY}")"
fi
export AI_VIDEO_IMAGE="${AI_VIDEO_IMAGE:-flux}"
export AI_VIDEO_IMAGE_ENGINE="${AI_VIDEO_IMAGE_ENGINE:-flux}"
export AI_VIDEO_CAST_IMAGE="${AI_VIDEO_CAST_IMAGE:-flux}"
export AI_VIDEO_FORBID_SDXL="${AI_VIDEO_FORBID_SDXL:-1}"
export AI_VIDEO_FACE_ID_MECHANISM="${AI_VIDEO_FACE_ID_MECHANISM:-ip_adapter}"
export AI_VIDEO_SDXL_PYTHON="${AI_VIDEO_SDXL_PYTHON:-/mnt/models-big/ai-video-torch26/bin/python}"
export AI_VIDEO_FLUX_PYTHON="${AI_VIDEO_FLUX_PYTHON:-/mnt/models-big/ai-video-torch26/bin/python}"
export AI_VIDEO_FLUX_MODEL="${AI_VIDEO_FLUX_MODEL:-/mnt/models-big/Models/modelscope/models/AI-ModelScope--FLUX.1-schnell}"
export AI_VIDEO_FLUX_STEPS="${AI_VIDEO_FLUX_STEPS:-4}"
export AI_VIDEO_FLUX_CAST_WIDTH="${AI_VIDEO_FLUX_CAST_WIDTH:-1024}"
export AI_VIDEO_FLUX_CAST_HEIGHT="${AI_VIDEO_FLUX_CAST_HEIGHT:-1024}"
export AI_VIDEO_FLUX_LONG_EDGE="${AI_VIDEO_FLUX_LONG_EDGE:-1024}"
export AI_VIDEO_FLUX_WIDTH="${AI_VIDEO_FLUX_WIDTH:-1024}"
export AI_VIDEO_FLUX_HEIGHT="${AI_VIDEO_FLUX_HEIGHT:-576}"
export AI_VIDEO_LATENTSYNC_REPO="${AI_VIDEO_LATENTSYNC_REPO:-/mnt/models-ltx/LatentSync}"
export AI_VIDEO_LATENTSYNC_PYTHON="${AI_VIDEO_LATENTSYNC_PYTHON:-/mnt/models-ltx/ltx-venv/bin/python}"
export AI_VIDEO_LATENTSYNC_CKPT="${AI_VIDEO_LATENTSYNC_CKPT:-/mnt/models-ltx/latentsync-checkpoints/latentsync_unet.pt}"
export AI_VIDEO_LATENTSYNC_WHISPER="${AI_VIDEO_LATENTSYNC_WHISPER:-/mnt/models-ltx/latentsync-checkpoints/whisper/tiny.pt}"
export AI_VIDEO_LATENTSYNC_UNET_CFG="${AI_VIDEO_LATENTSYNC_UNET_CFG:-/mnt/models-ltx/LatentSync/configs/unet/stage2_512.yaml}"
# Soft: 唇形失败（二次元常 Face not detected）不挡队列，改 LTX+TTS 直出；硬唇形设 0
export AI_VIDEO_LATENTSYNC_SOFT="${AI_VIDEO_LATENTSYNC_SOFT:-1}"
export HF_ENDPOINT="${HF_ENDPOINT:-https://hf-mirror.com}"
export HF_HOME="${HF_HOME:-/mnt/models-ltx/hf-cache}"
pkill -f 'python -m app.main' 2>/dev/null || true
sleep 1
nohup "$ROOT/.venv/bin/python" -m app.main > /tmp/novel-panel.log 2>&1 &
echo $! > /tmp/novel-panel.pid
echo "panel pid $(cat /tmp/novel-panel.pid) LTX=unsloth@$AI_VIDEO_LTX_UNSLOTH LatentSync=${AI_VIDEO_LATENTSYNC_CKPT}"

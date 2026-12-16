#!/usr/bin/env bash
# 安装 ComfyUI ReActor 换脸节点（多人同框的正解：Flux 只画动作，脸按位置替换）。
#
# 用法：
#   bash scripts/install_reactor.sh            # 装到 ${AI_VIDEO_COMFYUI_ROOT:-/data5/ComfyUI}
#   AI_VIDEO_COMFYUI_ROOT=/path/to/ComfyUI bash scripts/install_reactor.sh
#
# 装完必须重启 ComfyUI，之后本项目的多人切片才会走「Flux 生图 → ReActor 换脸」。
set -euo pipefail

COMFY_ROOT="${AI_VIDEO_COMFYUI_ROOT:-/data5/ComfyUI}"
NODES_DIR="$COMFY_ROOT/custom_nodes"
REPO_DIR="$NODES_DIR/comfyui-reactor-node"

if [[ ! -d "$COMFY_ROOT" ]]; then
  echo "找不到 ComfyUI 目录：$COMFY_ROOT（用 AI_VIDEO_COMFYUI_ROOT 指定）" >&2
  exit 1
fi

mkdir -p "$NODES_DIR"
if [[ -d "$REPO_DIR/.git" ]]; then
  echo "ReActor 已存在，更新中…"
  git -C "$REPO_DIR" pull --ff-only || true
else
  git clone https://github.com/Gourieff/comfyui-reactor-node.git "$REPO_DIR"
fi

PY="${AI_VIDEO_COMFY_PYTHON:-}"
if [[ -z "$PY" ]]; then
  for cand in "$COMFY_ROOT/../python_embeded/python" "$(command -v python3 || true)"; do
    if [[ -n "$cand" && -x "$cand" ]]; then PY="$cand"; break; fi
  done
fi
if [[ -z "$PY" ]]; then
  echo "找不到 ComfyUI 用的 Python，请设 AI_VIDEO_COMFY_PYTHON" >&2
  exit 1
fi

echo "安装依赖（insightface / onnxruntime）…"
"$PY" -m pip install -r "$REPO_DIR/requirements.txt"

echo
echo "完成。重启 ComfyUI 后验证："
echo "  curl -s http://127.0.0.1:8188/object_info/ReActorFaceSwap | head -c 200"
echo "有返回 JSON 即代表多人换脸可用。"

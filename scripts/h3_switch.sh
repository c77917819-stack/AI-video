#!/usr/bin/env bash
# 显存互斥切换：文本模型（llama-server）↔ 视频模型（ComfyUI / H3）。
#
# 为什么要互斥：单卡 49G。
#   llama-server (Qwen3-32B Q4_K_M) 常驻 27.3G
#   H3 量化成片峰值 ~45G
# 两者同时存在必然 OOM，所以同一时刻只允许一个占卡。
#
# 用法：
#   scripts/h3_switch.sh video     # 停文本模型，起 ComfyUI
#   scripts/h3_switch.sh text      # 停 ComfyUI，起文本模型
#   scripts/h3_switch.sh status    # 看当前谁占着卡
set -uo pipefail

LLAMA_BIN="/data4/data2_backup/unsloth-studio/llama.cpp/build/bin/llama-server"
LLAMA_MODEL="/data4/data2_backup/models-home/qwen3-32b/Qwen3-32B-Q4_K_M.gguf"
LLAMA_LOG="/tmp/llama-server.log"

COMFY_DIR="/data5/ComfyUI"
COMFY_PY="/data5/ai-video-torch26/bin/python"
COMFY_LOG="/tmp/comfyui.log"
COMFY_PORT=8188

wait_http() {  # wait_http URL SECONDS
  local url="$1" limit="${2:-180}" i=0
  while (( i < limit )); do
    if curl -sf -m 2 "$url" >/dev/null 2>&1; then return 0; fi
    sleep 1; ((i++))
  done
  return 1
}

vram_used() { nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits | head -1 | tr -d ' '; }

# 按端口找监听进程的 PID。
# 注意：不能用 pgrep -f "ComfyUI/main.py"——ComfyUI 是在 /data5/ComfyUI 目录下
# 以 `python main.py --listen ...` 启动的，命令行里根本没有 "ComfyUI/main.py"
# 这段字符串，那种匹配永远返回空，会导致「以为没起来→直接启另一个」而双占显存。
port_pid() {  # port_pid 8188
  local port="$1" pid=""
  pid=$(ss -ltnpH "sport = :$port" 2>/dev/null | grep -oP 'pid=\K[0-9]+' | head -1)
  if [[ -z "$pid" ]] && command -v lsof >/dev/null 2>&1; then
    pid=$(lsof -t -iTCP:"$port" -sTCP:LISTEN 2>/dev/null | head -1)
  fi
  [[ -n "$pid" ]] && echo "$pid"
}

stop_port() {  # stop_port PORT LABEL
  local port="$1" label="$2" pid
  pid=$(port_pid "$port")
  if [[ -n "$pid" ]]; then
    echo "→ 停 $label (pid $pid, 端口 $port)"
    kill "$pid" 2>/dev/null
    for _ in $(seq 1 60); do
      kill -0 "$pid" 2>/dev/null || break
      sleep 0.5
    done
    kill -0 "$pid" 2>/dev/null && kill -9 "$pid" 2>/dev/null
    sleep 2
  else
    echo "· $label 未运行"
  fi
}

stop_llama() {
  if [[ -n "$(port_pid 11434)" ]]; then
    echo "→ 停 llama-server（释放约 27G 显存）"
  fi
  stop_port 11434 "llama-server"
}

stop_comfy() {
  if [[ -n "$(port_pid "$COMFY_PORT")" ]]; then
    echo "→ 停 ComfyUI（释放显存）"
  fi
  stop_port "$COMFY_PORT" "ComfyUI"
}

start_llama() {
  echo "→ 启动 llama-server（端口 11434）"
  # -np 2：每个并行槽位分到 32768 tokens 上下文（此前 -np 4 时每槽仅 20480，
  # 逐场剧本/切片 Prompt ~16-20k 必然顶爆上下文）。
  nohup "$LLAMA_BIN" -m "$LLAMA_MODEL" --alias Qwen3-32B-Q4_K_M \
    --host 127.0.0.1 --port 11434 -ngl 99 -c 65536 -np 2 -fa on -t 16 --jinja \
    >"$LLAMA_LOG" 2>&1 &
  if wait_http "http://127.0.0.1:11434/health" 240; then
    echo "✓ llama-server 就绪"
  else
    echo "✗ llama-server 启动超时，日志：$LLAMA_LOG" >&2
    return 1
  fi
}

start_comfy() {
  echo "→ 启动 ComfyUI（端口 $COMFY_PORT）"
  # H3 量化权重 + fp16 VAE 解码几乎是满显存跑，碎片会让本可成功的分配失败。
  # expandable_segments 让 allocator 能扩展现有段而不是强求连续大块。
  #
  # --cache-lru 1：同时只保留最近一个模型。这是唯一能同时活下来的策略：
  #   * 默认策略：文本编码器(25.9G)部分卸载后仍留 15G 常驻显存，
  #     再叠 UNET(15.2G)+VAE(5.5G)，48G 卡采样阶段必 OOM。
  #   * --cache-none：显存是够了，但卸载下来的权重全堆在主机内存，
  #     ComfyUI 进程 RSS 冲到 46G，被内核 OOM killer 直接杀掉
  #     （本机只有 47G 内存，日志见 dmesg: Killed process python anon-rss:46022360kB）。
  #   * --cache-lru 1：换模型时把上一个连显存带内存一起释放，两边都不炸。
  ( cd "$COMFY_DIR" && \
    PYTORCH_CUDA_ALLOC_CONF="${PYTORCH_CUDA_ALLOC_CONF:-expandable_segments:True}" \
    nohup "$COMFY_PY" main.py --listen 127.0.0.1 --port "$COMFY_PORT" \
      --cache-lru 1 --reserve-vram "${COMFY_RESERVE_VRAM:-1}" \
      >"$COMFY_LOG" 2>&1 & )
  if wait_http "http://127.0.0.1:$COMFY_PORT/system_stats" 300; then
    echo "✓ ComfyUI 就绪"
  else
    echo "✗ ComfyUI 启动超时，日志：$COMFY_LOG" >&2
    tail -20 "$COMFY_LOG" >&2
    return 1
  fi
}

case "${1:-status}" in
  video)
    stop_llama
    start_comfy || exit 1
    ;;
  text)
    stop_comfy
    start_llama || exit 1
    ;;
  status) ;;
  *)
    echo "用法：$0 {video|text|status}" >&2
    exit 2
    ;;
esac

echo
echo "显存占用：$(vram_used) MiB / 49140 MiB"
if [[ -n "$(port_pid 11434)" ]]; then echo "· 文本模型：运行中 (:11434)"; else echo "· 文本模型：停止"; fi
if [[ -n "$(port_pid "$COMFY_PORT")" ]]; then echo "· ComfyUI：运行中 (:$COMFY_PORT)"; else echo "· ComfyUI：停止"; fi

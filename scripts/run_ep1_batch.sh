#!/usr/bin/env bash
# E01 全量：H3 三阶段常驻批处理（encode -> denoise -> decode），结束后回填项目 clip.mp4。
# 内存安全：encode 走 device_map 拆分（GPU + CPU 预算）；denoise 走手写分块加载
# 按实际显存自动选常驻块数：48G 卡 26 块（≈33G 权重，避免 OOM 卡死），80G 卡 48 块；上限 50。
# 不会先把 62G 模型整块塞进 47G 主机内存。
set -u
cd /home/vipuser/Projects/AI-video || exit 1
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
export H3_ENCODE_GPU_GIB="${H3_ENCODE_GPU_GIB:-34}"
export H3_ENCODE_CPU_GIB="${H3_ENCODE_CPU_GIB:-32}"
OUTROOT="${EP1_H3_OUT_ROOT:-artifacts/h3-E01-resident}"
WIDTH="${EP1_H3_WIDTH:-1344}"
HEIGHT="${EP1_H3_HEIGHT:-768}"
SPEC="${EP1_H3_SPEC:-$OUTROOT/spec.json}"
RUNS="${EP1_H3_RUNS_ROOT:-$OUTROOT/runs}"
LOG="$OUTROOT/driver_ep1.log"
GPU_MIB="$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -dc '0-9')"
if [ -n "${EP1_H3_GPU_BLOCKS:-}" ]; then
  GPU_BLOCKS="$EP1_H3_GPU_BLOCKS"
elif [ "${GPU_MIB:-0}" -ge 70000 ]; then
  GPU_BLOCKS=48
elif [ "${GPU_MIB:-0}" -ge 40000 ]; then
  GPU_BLOCKS=26
elif [ "${GPU_MIB:-0}" -ge 30000 ]; then
  GPU_BLOCKS=20
else
  GPU_BLOCKS=12
fi
mkdir -p "$OUTROOT"
echo "===== driver start $(date '+%F %T') host=$(hostname) spec=$SPEC out=$OUTROOT gpu_mib=$GPU_MIB gpu_blocks=$GPU_BLOCKS =====" >> "$LOG"
/data5/ai-video-torch26/bin/python scripts/h3_resident_batch.py \
  --spec-json "$SPEC" \
  --out-root "$OUTROOT" \
  --gpu-blocks "$GPU_BLOCKS" --steps 8 --width "$WIDTH" --height "$HEIGHT" \
  --interleave-chunk "${EP1_H3_CHUNK:-0}" \
  >> "$LOG" 2>&1
rc=$?
echo "driver_rc=$rc $(date '+%F %T')" >> "$LOG"
if [ "$rc" = "0" ]; then
  EP1_H3_RUNS_ROOT="$RUNS" /home/vipuser/Projects/AI-video/.venv/bin/python scripts/ep1_h3_integrate.py \
    >> "$OUTROOT/integrate_ep1.log" 2>&1
  echo "integrate_rc=$? $(date '+%F %T')" >> "$OUTROOT/integrate_ep1.log"
fi
echo "===== wrapper done rc=$rc $(date '+%F %T') =====" >> "$LOG"

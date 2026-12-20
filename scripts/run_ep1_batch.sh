#!/usr/bin/env bash
# E01 全量：H3 三阶段常驻批处理（encode -> denoise -> decode），结束后回填项目 clip.mp4。
# 内存安全：encode 走 device_map 拆分（38G GPU + 26G CPU 预算）；denoise 走手写分块加载
# （26 块常驻 GPU，24 块 CPU，CPU 尾部块逐块搬卡计算），不会先把 62G 模型整块塞进 47G 主机内存。
set -u
cd /home/vipuser/Projects/AI-video || exit 1
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
export H3_ENCODE_GPU_GIB="${H3_ENCODE_GPU_GIB:-38}"
export H3_ENCODE_CPU_GIB="${H3_ENCODE_CPU_GIB:-26}"
LOG="artifacts/h3-batch-E01/driver_ep1.log"
mkdir -p artifacts/h3-batch-E01
echo "===== driver start $(date '+%F %T') host=$(hostname) =====" >> "$LOG"
/data5/ai-video-torch26/bin/python scripts/h3_resident_batch.py \
  --spec-json artifacts/h3-E01-resident/spec.json \
  --out-root artifacts/h3-batch-E01 \
  --gpu-blocks 26 --steps 4 --width 1344 --height 768 \
  >> "$LOG" 2>&1
rc=$?
echo "driver_rc=$rc $(date '+%F %T')" >> "$LOG"
if [ "$rc" = "0" ]; then
  /home/vipuser/Projects/AI-video/.venv/bin/python scripts/ep1_h3_integrate.py \
    >> artifacts/h3-batch-E01/integrate_ep1.log 2>&1
  echo "integrate_rc=$? $(date '+%F %T')" >> artifacts/h3-batch-E01/integrate_ep1.log
fi
echo "===== wrapper done rc=$rc $(date '+%F %T') =====" >> "$LOG"

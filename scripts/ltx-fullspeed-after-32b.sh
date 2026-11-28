#!/usr/bin/env bash
# Wait for Qwen3-32B wget to finish, then resume LTX Q5_K_M at full speed (ModelScope).
set -euo pipefail

QWEN_PAT='Qwen3-32B-Q4_K_M.gguf'
LTX_OUT='/mnt/models-extra/ltx-2.5/distilled/ltx-2.5-22b-distilled-Q5_K_M.gguf'
LTX_URL='https://www.modelscope.cn/models/unsloth/LTX-2.5-GGUF/resolve/master/distilled/ltx-2.5-22b-distilled-Q5_K_M.gguf'
LTX_EXPECT=15631524224
LOG='/tmp/ltx25-q5km-dl.log'
PIDFILE='/tmp/ltx25-q5km-dl.pid'
WATCH_LOG='/tmp/ltx-after-32b-watch.log'

log() { echo "[$(date '+%F %T')] $*" | tee -a "$WATCH_LOG"; }

qwen_wget_alive() {
  pgrep -af "wget.*${QWEN_PAT}" >/dev/null 2>&1
}

ltx_done() {
  [[ -f "$LTX_OUT" ]] || return 1
  local sz
  sz=$(stat -c%s "$LTX_OUT" 2>/dev/null || echo 0)
  # allow tiny slack
  [[ "$sz" -ge $((LTX_EXPECT - 1024)) ]]
}

log "watch start: wait 32B wget exit, then full-speed LTX via ModelScope"

while qwen_wget_alive; do
  log "32B still downloading… sleep 30s"
  sleep 30
done

# brief settle: size stable 2 samples
if [[ -f /home/vipuser/Models/qwen3-32b/Qwen3-32B-Q4_K_M.gguf ]]; then
  s1=$(stat -c%s /home/vipuser/Models/qwen3-32b/Qwen3-32B-Q4_K_M.gguf)
  sleep 5
  s2=$(stat -c%s /home/vipuser/Models/qwen3-32b/Qwen3-32B-Q4_K_M.gguf)
  log "32B wget gone; size ${s1} → ${s2}"
fi

if ltx_done; then
  log "LTX already complete ($(stat -c%s "$LTX_OUT") bytes); exit"
  exit 0
fi

# kill limited-rate LTX wget if any
if pgrep -af 'wget.*ltx-2.5-22b-distilled-Q5_K_M' >/dev/null 2>&1; then
  log "stopping rate-limited LTX wget"
  pkill -f 'wget.*ltx-2.5-22b-distilled-Q5_K_M' || true
  sleep 2
fi

mkdir -p "$(dirname "$LTX_OUT")"
log "starting FULL SPEED LTX from ModelScope → $LTX_OUT (no --limit-rate)"
# no limit-rate; resume with -c
nohup wget -c --timeout=60 --tries=0 --retry-connrefused \
  --header='User-Agent: Mozilla/5.0' \
  -O "$LTX_OUT" "$LTX_URL" \
  >>"$LOG" 2>&1 &
echo $! >"$PIDFILE"
log "LTX wget pid $(cat "$PIDFILE") source=modelscope"
wait "$(cat "$PIDFILE")" || true

if ltx_done; then
  log "LTX DONE $(stat -c%s "$LTX_OUT") bytes"
  date '+%F %T Asia/Shanghai LTX Q5_K_M complete' >>"$WATCH_LOG"
else
  log "LTX wget exited incomplete size=$(stat -c%s "$LTX_OUT" 2>/dev/null || echo 0)"
  exit 1
fi

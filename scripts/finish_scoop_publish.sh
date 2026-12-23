#!/usr/bin/env bash
# 等 H3 批处理结束 → 回写到项目 → 发布到 8802 常驻预览目录（外网 27672/player.html 永远最新）
set -uo pipefail
cd /home/vipuser/Projects/AI-video
RUNS="artifacts/h3-scoop-fix-2026-12-24/runs_v3"
CLIPS="E01_S06_05,E01_S06_08,E01_S06_11,E01_S06_12"
DEST="artifacts/demo_scoop_fix_2026-12-24"
PIDFILE="${1:-/tmp/ep1_scoopfix_batch4.pid}"
while kill -0 "$(cat "$PIDFILE" 2>/dev/null)" 2>/dev/null; do sleep 20; done
# 等所有 clip_h3.mp4 落盘（最多再等 3 分钟）
for _ in $(seq 1 36); do
  ok=1
  for c in ${CLIPS//,/ }; do
    [ -s "$RUNS/$c/clip_h3.mp4" ] || ok=0
  done
  [ "$ok" = "1" ] && break
  sleep 5
done
EP1_H3_RUNS_ROOT="/home/vipuser/Projects/AI-video/$RUNS" EP1_INTEGRATE_ONLY="$CLIPS" \
  python3 scripts/ep1_h3_integrate.py > /tmp/ep1_scoopfix_integrate4.log 2>&1 || true
python3 scripts/publish_player.py --runs-root "$RUNS" --clips "$CLIPS" --dest "$DEST" \
  --title "第一集河边抓鱼修正版：侧身抄网捞鱼 + 潜水徒手抓鱼（8 步最新）" \
  --subtitle "已按真实童年记忆与观感修正：不再支网/拉大渔网，改为大人小孩在浅河里侧身低头抄网捞鱼、潜水徒手抓鱼；所有人专注自己的网和水面、不朝镜头摆拍。全部 8 步去噪，每次出片自动覆盖本页，始终为最新版。" \
  > /tmp/ep1_scoopfix_publish4.log 2>&1
echo "FINISHED $(date '+%F %T')" >> /tmp/ep1_scoopfix_publish4.log

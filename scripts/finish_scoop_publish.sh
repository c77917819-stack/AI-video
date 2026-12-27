#!/usr/bin/env bash
# 等 H3 批处理结束 → 回写到项目 → 发布到 8802 常驻预览目录（外网 27672/player.html 永远最新）
set -uo pipefail
cd /home/vipuser/Projects/AI-video
RUNS="artifacts/h3-scoop-fix-2026-12-24/runs_v4"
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
  --ambient-kind riverside \
  --title "第一集河边抓鱼修正版 2：文画对齐 + 压缩尾静音 + 环境声铺底（8 步最新）" \
  --subtitle "按审片清单修正：旁白与画面逐句对齐；童年旁白柔和预设与情绪参考分流；四镜按语速动态压尾并 25ms 淡出；合片铺河水环境声+BGM 并旁白闪避（-16 LUFS）；05 抄网全程在手，12 两段式情绪转弯+双手合拢抓牢巴掌大河鱼，水下镜头清理冲突词与发亮气泡。" \
  > /tmp/ep1_scoopfix_publish4.log 2>&1
echo "FINISHED $(date '+%F %T')" >> /tmp/ep1_scoopfix_publish4.log

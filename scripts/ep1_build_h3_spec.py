#!/usr/bin/env python3
"""Build resident-batch spec JSON for Episode 1 H3 rendering from project.json."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

NOVEL = os.environ.get("EP1_NOVEL", "10afea3f247d")
EP = 1


def main() -> int:
    from app.video.performance import normalize_performance, steps_for_shot

    proj = json.loads((ROOT / "data" / "novels" / NOVEL / "video" / "project.json").read_text(encoding="utf-8"))
    ep = next(e for e in proj["episodes"] if int(e["index"]) == EP)
    vdir = ROOT / "data" / "novels" / NOVEL / "video"
    out_root = Path(os.environ.get("EP1_H3_OUT_ROOT") or (ROOT / "artifacts" / "h3-E01-resident"))
    if not out_root.is_absolute():
        out_root = (ROOT / out_root).resolve()
    runs_root = out_root / "runs"
    runs_root.mkdir(parents=True, exist_ok=True)

    # 复杂动作白名单镜头走线上 MiniMax API（scripts/ep1_api_batch.py），不进本地 H3 批。
    settings_p = ROOT / "data" / "settings.json"
    try:
        _st = json.loads(settings_p.read_text(encoding="utf-8"))
    except Exception:
        _st = {}
    _vr = proj.get("video_routing") or _st.get("video_routing") or {}
    api_whitelist = {str(x).strip() for x in (_vr.get("complex_api_whitelist") or []) if str(x).strip()}
    if os.environ.get("EP1_H3_INCLUDE_API_SHOTS", "0") == "1":
        api_whitelist = set()

    from app.video.first_frame_gate import storyboard_swap_ready

    clips = []
    missing = []
    api_skipped = []
    gate_rejected = []
    for idx, cl in enumerate(ep.get("clips") or []):
        cid = str(cl["id"])
        shot = normalize_performance(dict(cl.get("shot") or {}))
        if cid in api_whitelist:
            api_skipped.append(cid)
            continue
        cdir = vdir / "episodes" / f"E{EP:02d}" / "clips" / cid
        sb = cdir / "storyboard.png"
        voice = cdir / "voice.wav"
        if not sb.is_file() or sb.stat().st_size < 1000 or not voice.is_file() or voice.stat().st_size <= 44:
            missing.append(cid)
            continue
        # 首帧换脸门控：首帧 ReActor 未完成/未过身份门控的镜头不进 H3 队列（重抽重换后再入队）
        gate = storyboard_swap_ready({"storyboard": str(sb), "storyboard_meta": (cl.get("assets") or {}).get("storyboard_meta") or {}})
        if not gate.get("ready"):
            gate_rejected.append({"id": cid, "reactor_status": gate.get("reactor_status"), "skipped_reason": gate.get("skipped_reason")})
            continue
        # 按 performance_type 选步数（见 app/video/performance.py：动作/小动作 8 步，特写/反应 4 步）。
        # 之前这里硬编码 4 步，导致大动作镜头（跳水/拉网/推搡摔倒）残影严重。
        steps = steps_for_shot(shot)
        _force_steps = os.environ.get("EP1_H3_FORCE_STEPS")
        if _force_steps and _force_steps.strip().isdigit():
            steps = int(_force_steps.strip())
        clips.append(
            {
                "id": cid,
                "storyboard": str(sb),
                "voice": str(voice),
                "out_dir": str(runs_root / cid),
                "shot": shot,
                "steps": steps,
                "seed": 42 + idx,
                "width": 1344,
                "height": 768,
                "gpu_blocks": 48,
                "first_frame_reactor_status": gate.get("reactor_status") or "",
                "first_frame_skipped_reason": gate.get("skipped_reason") or "",
            }
        )
    out = out_root / "spec.json"
    out.write_text(json.dumps({"clips": clips}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "spec": str(out),
                "clips": len(clips),
                "api_skipped": len(api_skipped),
                "api_skipped_ids": api_skipped,
                "missing": missing[:20],
                "missing_n": len(missing),
                "gate_rejected": gate_rejected[:20],
                "gate_rejected_n": len(gate_rejected),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

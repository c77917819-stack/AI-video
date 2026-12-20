"""走位成片验收闸门（walk_in / walk_out / turn_around / stand_sit）。

规则（来自短剧走位验收要求）：
  - 人脸全程在画（无缺脸/多脸），背景稳定，下半身/足部有真实运动；
  - 身份均值 < 0.55 的走位镜头不直接入批量：先拆镜或 ReActor 修脸；
  - ReActor 只修「脸够大（face_h_ratio >= 0.18）且身份失败」的段，小脸/侧脸不强换；
  - 不允许从全景一路走到大特写：脸占画比例首尾变化 > 2.0 或末帧 > 0.45 判为比例漂移。
"""

from __future__ import annotations

from typing import Any

IDENTITY_MEAN_MIN = 0.55
REACTOR_MIN_FACE_H_RATIO = 0.18
MAX_FACE_SCALE_DRIFT = 2.0
MAX_FACE_H_RATIO_END = 0.45
MAX_BG_DIFF = 3.0
MIN_LOWER_BODY_FLOW = 0.25
# stand_up_sit_down 状态镜头（已坐稳/已站定）：允许下半身静止，但拦截大幅位移（如整段起坐）。
MAX_STATE_LOWER_BODY_FLOW = 1.5


def walk_acceptance(metrics: dict | None, *, scene_need: str = "") -> dict[str, Any]:
    m = metrics or {}
    scene_need = str(scene_need or m.get("scene_need") or "").strip()
    mean_sim = m.get("identity_sim_mean")
    missing = int(m.get("faces_missing_frames") or 0)
    multi = int(m.get("frames_with_multi_faces") or 0)
    bg = m.get("background_patch_mean_abs_diff")
    flow_lower = m.get("optical_flow_mean_lower_body")
    change = m.get("face_h_change_last_first")
    max_ratio = m.get("face_h_ratio_max")
    rows = m.get("face_track") or []

    repair_frames: list[int] = []
    skip_swap_frames: list[int] = []
    for r in rows:
        sim = r.get("sim")
        ratio = float(r.get("face_h_ratio") or 0.0)
        yaw = r.get("yaw")
        if sim is None or sim >= IDENTITY_MEAN_MIN:
            continue
        fr = int(r.get("frame") or 0)
        is_profile = isinstance(yaw, (int, float)) and abs(float(yaw)) >= 35.0
        if ratio >= REACTOR_MIN_FACE_H_RATIO and not is_profile:
            repair_frames.append(fr)
        else:
            skip_swap_frames.append(fr)

    # turn_around 必然有侧脸/背对镜头帧，脸检测缺失属预期；其余走位镜头不允许全程缺脸
    tolerate_absence = scene_need == "turn_around"
    reasons: list[str] = []
    if missing and not tolerate_absence:
        reasons.append(f"faces_missing_frames:{missing}")
    if multi:
        reasons.append(f"frames_with_multi_faces:{multi}")
    if mean_sim is None:
        reasons.append("identity_not_measured")
    elif mean_sim < IDENTITY_MEAN_MIN:
        reasons.append(f"identity_mean_below_{IDENTITY_MEAN_MIN}:{mean_sim}")
    if isinstance(bg, (int, float)) and bg > MAX_BG_DIFF:
        reasons.append(f"background_unstable:{bg}")
    # 坐姿/站姿状态镜头（stand_up_sit_down）按新设计是“已坐稳/已站定”+小幅微动作，
    # 下半身本就应基本静止，不再要求走位镜头的下半身最小光流；只拦异常大幅上下位移。
    if scene_need == "stand_up_sit_down":
        if isinstance(flow_lower, (int, float)) and flow_lower > MAX_STATE_LOWER_BODY_FLOW:
            reasons.append(f"lower_body_motion_excessive:{flow_lower}")
    elif isinstance(flow_lower, (int, float)) and flow_lower < MIN_LOWER_BODY_FLOW:
        reasons.append(f"lower_body_flow_low:{flow_lower}")
    if isinstance(change, (int, float)) and change > MAX_FACE_SCALE_DRIFT:
        reasons.append(f"face_scale_drift_closeup:{change}")
    if isinstance(max_ratio, (int, float)) and max_ratio > MAX_FACE_H_RATIO_END:
        reasons.append(f"face_too_large_closeup:{max_ratio}")

    batch_ok = not reasons
    if batch_ok:
        action = "accept_for_batch"
    elif mean_sim is not None and mean_sim < IDENTITY_MEAN_MIN:
        action = "split_or_reactor_repair"
    else:
        action = "reject"
    return {
        "batch_ok": batch_ok,
        "action": action,
        "reasons": reasons,
        "identity_mean": mean_sim,
        "reactor_repair_frames": repair_frames,
        "reactor_repair_frame_count": len(repair_frames),
        "skip_swap_small_frames": skip_swap_frames,
        "skip_swap_small_frame_count": len(skip_swap_frames),
        "scene_need": scene_need,
        "faces_absent_tolerated": tolerate_absence,
        "reactor_policy": "only repair frames with face_h_ratio>=0.18, abs(yaw)<35deg and sim<0.55; never force-swap small/profile faces",
    }

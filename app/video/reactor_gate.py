"""ReActor 换脸前检脸闸门。

规则（固化）：
  - 单人镜头：画面中有效脸数必须 == 1；双脸/多脸异常先重抽首帧或拆镜，不硬换；
  - 多人同框：有效脸数必须等于 cast/swap 目标数，按左→右脸位一一对应；
  - 目标脸脸高占比 >= 0.18 且 |yaw| < 35°（正面/轻侧）才换；小脸/侧脸跳过；
  - 无论换没换都产出 reactor_status / skipped_reason 供 render_meta 记录，不重复扣算力。
"""
from __future__ import annotations

from typing import Any

from app.video.vision_guard import detect_faces

REACTOR_MIN_FACE_H_RATIO = 0.18
REACTOR_MAX_YAW_DEG = 35.0
# 多人同框首帧分镜（cast>=2）：脸高门槛放宽到 0.15（用户 2026-12-27 确认），
# 单人首帧与成片逐帧修复仍维持 0.18；yaw 门槛不变（|yaw| < 35°）。
REACTOR_FIRST_FRAME_GROUP_MIN_FACE_H_RATIO = 0.15


def resolve_min_face_h_ratio(swap_stage: str = "first_frame", expected_faces: int | None = None) -> float:
    """按阶段/人数解析脸高门槛：多人首帧分镜 0.15，其余（单人首帧、成片修复）0.18。"""
    try:
        n = int(expected_faces or 0)
    except Exception:
        n = 0
    if str(swap_stage or "") == "first_frame" and n > 1:
        return REACTOR_FIRST_FRAME_GROUP_MIN_FACE_H_RATIO
    return REACTOR_MIN_FACE_H_RATIO


def _env_gate_enabled() -> bool:
    import os

    return os.environ.get("AI_VIDEO_REACTOR_GATE", "1") not in ("0", "false", "False", "no")


def face_metrics_from_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """标准化脸位指标（供测试/记录用）。"""
    out = []
    for i, it in enumerate(items or []):
        out.append(
            {
                "index": int(it.get("index", i)),
                "face_height_ratio": round(float(it.get("face_height_ratio") or 0.0), 4),
                "yaw": (round(float(it["yaw"]), 2) if isinstance(it.get("yaw"), (int, float)) else None),
                "score": round(float(it.get("score") or 0.0), 4),
                "bbox": it.get("bbox"),
                "cx": it.get("cx"),
            }
        )
    return out


def evaluate_swap_gate(
    faces: list[dict[str, Any]] | None,
    *,
    expected_faces: int | None = None,
    target_indices: list[int] | None = None,
    min_face_h_ratio: float = REACTOR_MIN_FACE_H_RATIO,
    max_yaw: float = REACTOR_MAX_YAW_DEG,
    checked: bool = True,
    note: str = "",
) -> dict[str, Any]:
    """纯函数：根据检脸结果决定哪些脸位可以送 ReActor。"""
    face_list = sorted(faces or [], key=lambda x: float(x.get("cx") or 0.0))
    n = len(face_list)
    targets = list(target_indices) if target_indices is not None else [0]
    expected = expected_faces if expected_faces is not None else 1
    base: dict[str, Any] = {
        "checked": bool(checked),
        "note": note,
        "face_count": n,
        "expected_faces": expected,
        "faces": face_metrics_from_items(face_list),
        "allowed_indices": [],
        "skipped_faces": [],
    }
    if not checked:
        # 视觉依赖不可用：fail-open，但要明确记录未校验，方便事后复查
        base.update(
            {
                "ok_to_swap": True,
                "reactor_status": "ready_unchecked",
                "skipped_reason": "",
            }
        )
        return base

    if n == 0:
        base.update({"ok_to_swap": False, "reactor_status": "skipped", "skipped_reason": "no_face_detected"})
        return base

    if n != expected:
        reason = (
            "multi_face_requires_redraw_or_split"
            if expected == 1 and n > 1
            else f"face_count_mismatch:{n}!={expected}"
        )
        base.update({"ok_to_swap": False, "reactor_status": "skipped", "skipped_reason": reason})
        return base

    allowed: list[int] = []
    skipped: list[dict[str, Any]] = []
    for idx in targets:
        if idx < 0 or idx >= n:
            skipped.append({"index": idx, "reason": "face_index_out_of_range"})
            continue
        f = face_list[idx]
        h_ratio = float(f.get("face_height_ratio") or 0.0)
        yaw = f.get("yaw")
        if h_ratio < min_face_h_ratio:
            skipped.append({"index": idx, "reason": f"face_too_small:{h_ratio:.3f}<{min_face_h_ratio}"})
            continue
        if isinstance(yaw, (int, float)) and abs(float(yaw)) >= max_yaw:
            skipped.append({"index": idx, "reason": f"face_profile:{abs(float(yaw)):.1f}>={max_yaw}"})
            continue
        allowed.append(idx)

    base["allowed_indices"] = allowed
    base["skipped_faces"] = skipped
    if not allowed:
        reasons = sorted({str(s.get("reason") or "").split(":")[0] for s in skipped}) or ["no_eligible_face"]
        base.update(
            {
                "ok_to_swap": False,
                "reactor_status": "skipped",
                "skipped_reason": ",".join(reasons),
            }
        )
        return base

    if skipped:
        reasons = sorted({str(s.get("reason") or "").split(":")[0] for s in skipped})
        base.update(
            {
                "ok_to_swap": True,
                "reactor_status": "partial",
                "skipped_reason": ",".join(reasons),
            }
        )
    else:
        base.update({"ok_to_swap": True, "reactor_status": "ready", "skipped_reason": ""})
    return base


def gate_for_swap(
    image_path: str,
    *,
    swaps: list[dict[str, Any]],
    expected_faces: int | None = None,
    min_face_h_ratio: float = REACTOR_MIN_FACE_H_RATIO,
    max_yaw: float = REACTOR_MAX_YAW_DEG,
) -> dict[str, Any]:
    """对外入口：对图片检脸后判断每个 swap 是否放行。"""
    if not _env_gate_enabled():
        indices = [int(sw.get("input_faces_index", i)) for i, sw in enumerate(swaps or [])]
        return {
            "checked": False,
            "note": "gate_disabled_by_env",
            "face_count": None,
            "expected_faces": expected_faces,
            "faces": [],
            "allowed_indices": indices,
            "skipped_faces": [],
            "ok_to_swap": True,
            "reactor_status": "ready_unchecked",
            "skipped_reason": "",
        }
    det = detect_faces(image_path)
    checked = bool(det.get("checked"))
    items = det.get("items") or []
    # 从左到右排序，与 ReActorOptions input_faces_order=left-right 对齐
    items = sorted(items, key=lambda x: float(x.get("cx") or 0.0))
    for i, it in enumerate(items):
        it["index"] = i
    target_indices = [int(sw.get("input_faces_index", i)) for i, sw in enumerate(swaps or [])]
    if expected_faces is None:
        # 单人镜头 1 张脸；多人换脸按 swap 数量要求人数一致
        expected_faces = max(1, len({idx for idx in target_indices}))
    return evaluate_swap_gate(
        items,
        expected_faces=int(expected_faces),
        target_indices=target_indices,
        min_face_h_ratio=min_face_h_ratio,
        max_yaw=max_yaw,
        checked=checked,
        note=str(det.get("note") or ""),
    )

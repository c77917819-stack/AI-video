"""短剧锁脸分层权重。

统一锁脸口径（最新修复要求）：
- IP-Adapter 权重严格夹在 0.55–0.65（默认 0.60），避免过高产生双脸套娃/叠脸；
- 首帧只保留一种锁脸方式：单人 IP-Adapter / 多人 ReActor，禁止叠加；
- 参考图必须是干净裁切的正脸母版（见 vision_guard.prepare_clean_face_ref）。
"""

from __future__ import annotations

from typing import Any

# IP-Adapter 权重区间（Flux / SDXL 统一口径）
REF_ONLY_WEIGHT_MIN = 0.55
REF_ONLY_WEIGHT_MAX = 0.65
REF_ONLY_WEIGHT_DEFAULT = 0.60

# IP-Adapter FaceID（权重未就绪时 faceid_enabled=False；与主锁同一区间）
FACEID_WEIGHT_MIN = 0.55
FACEID_WEIGHT_MAX = 0.65
FACEID_WEIGHT_DEFAULT = 0.60

# 每镜质检：百分制；<70 重生
QUALITY_RETRY_SCORE = 70
FACE_MATCH_RETRY = QUALITY_RETRY_SCORE / 100.0  # 0.70


def clamp_ref_only(weight: Any, default: float = REF_ONLY_WEIGHT_DEFAULT) -> float:
    try:
        w = float(weight)
    except (TypeError, ValueError):
        w = default
    return max(REF_ONLY_WEIGHT_MIN, min(REF_ONLY_WEIGHT_MAX, w))


def clamp_faceid(weight: Any, default: float = FACEID_WEIGHT_DEFAULT) -> float:
    try:
        w = float(weight)
    except (TypeError, ValueError):
        w = default
    return max(FACEID_WEIGHT_MIN, min(FACEID_WEIGHT_MAX, w))


def default_ip_adapter(*, faceid_ready: bool = False) -> dict:
    """分镜/定妆默认 IP。FaceID 未就绪时仅 ReferenceOnly。"""
    return {
        "enabled": True,
        "required": True,
        "model": "ip-adapter-sdxl",
        "weight": REF_ONLY_WEIGHT_DEFAULT,
        "ref_only_weight": REF_ONLY_WEIGHT_DEFAULT,
        "faceid_weight": FACEID_WEIGHT_DEFAULT if faceid_ready else 0.0,
        "faceid_enabled": bool(faceid_ready),
        "start_at": 0.0,
        "end_at": 1.0,
    }


def bump_weights_on_retry(ip: dict | None, *, attempt: int = 1) -> dict:
    """质检失败重试：略抬 Ref / FaceID（仍夹在确认区间内）。"""
    cfg = dict(ip or default_ip_adapter())
    step = 0.03 * max(1, int(attempt))
    cfg["ref_only_weight"] = clamp_ref_only(
        float(cfg.get("ref_only_weight") or cfg.get("weight") or REF_ONLY_WEIGHT_DEFAULT) + step
    )
    cfg["weight"] = cfg["ref_only_weight"]
    if cfg.get("faceid_enabled"):
        cfg["faceid_weight"] = clamp_faceid(
            float(cfg.get("faceid_weight") or FACEID_WEIGHT_DEFAULT) + step * 0.5
        )
    return cfg


CAST_REF_PROMPT_SUFFIX = (
    "front-facing head-and-shoulders portrait, centered symmetric frontal face, "
    "single face only, clean face crop for identity reference, "
    "flat even studio lighting, neutral expression, closed mouth, plain seamless backdrop, "
    "no dramatic shadows, no three-quarter glamour angle, no multiple views, no collage, "
    "no grid, no text, no watermark, no numbers"
)

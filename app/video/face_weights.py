"""短剧锁脸分层权重（用户确认目标链）。

ReferenceOnly 0.30–0.45：轮廓/服饰/画风（弱）
FaceID       0.50–0.60：五官（主锁）
"""

from __future__ import annotations

from typing import Any

# ReferenceOnly / 全图 IP-Adapter（vit-h）
REF_ONLY_WEIGHT_MIN = 0.30
REF_ONLY_WEIGHT_MAX = 0.45
REF_ONLY_WEIGHT_DEFAULT = 0.38

# IP-Adapter FaceID（权重未就绪时 faceid_enabled=False）
FACEID_WEIGHT_MIN = 0.50
FACEID_WEIGHT_MAX = 0.60
FACEID_WEIGHT_DEFAULT = 0.55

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


# 定妆硬约束：正面 / 闭嘴 / 中性 / 睁眼 / 灰底（中文名不入画面，只走英文外貌）
CAST_REF_PROMPT_SUFFIX = (
    "front facing head-and-shoulders portrait, closed mouth, lips sealed, "
    "neutral expression, eyes open looking at camera, "
    "simple solid grey background, seamless studio backdrop, "
    "flat even studio lighting, identity reference sheet, "
    "no smile, no teeth, no talking, no dramatic shadows, no three-quarter glamour angle"
)

# 定妆统一画质：1024×1024 · Flux.1-schnell 硬锁 4 步；脸差异只靠 prompt+独立 seed
CAST_REF_WIDTH = 1024
CAST_REF_HEIGHT = 1024
CAST_REF_STEPS = 4  # schnell 纪律：禁止加步提质
CAST_REF_GUIDANCE = 0.0  # Flux schnell

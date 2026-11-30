"""HunyuanVideo-1.5 路径约定：成片只走 1080p，禁止依赖 480p_i2v。"""

from __future__ import annotations

import os
from pathlib import Path

# 产品钉死：只用 1080p_sr_distilled；480p_i2v 不下、不读、不作为 fallback
HUNYUAN_ROOT = Path(
    os.environ.get("AI_VIDEO_HUNYUAN_ROOT") or "/mnt/models-big/HunyuanVideo-1.5"
)
HUNYUAN_TRANSFORMER_1080 = HUNYUAN_ROOT / "transformer" / "1080p_sr_distilled"
HUNYUAN_WEIGHT_1080 = HUNYUAN_TRANSFORMER_1080 / "diffusion_pytorch_model.safetensors"
# 明确列出禁用以防误用
HUNYUAN_FORBIDDEN_480 = HUNYUAN_ROOT / "transformer" / "480p_i2v"


def hunyuan_1080_ready() -> dict:
    """1080p 权重是否可用（不检查、不要求 480p）。"""
    p = HUNYUAN_WEIGHT_1080
    ok = p.is_file() and p.stat().st_size > 1_000_000_000
    return {
        "ok": ok,
        "path": str(p),
        "bytes": p.stat().st_size if p.is_file() else 0,
        "variant": "1080p_sr_distilled",
        "forbid_480p_i2v": True,
        "forbidden_path": str(HUNYUAN_FORBIDDEN_480),
    }


def resolve_hunyuan_transformer() -> Path | None:
    """仅返回 1080p transformer 目录；480p 永不选用。"""
    if (HUNYUAN_TRANSFORMER_1080 / "diffusion_pytorch_model.safetensors").is_file():
        return HUNYUAN_TRANSFORMER_1080
    if HUNYUAN_TRANSFORMER_1080.is_dir() and any(HUNYUAN_TRANSFORMER_1080.iterdir()):
        return HUNYUAN_TRANSFORMER_1080
    return None

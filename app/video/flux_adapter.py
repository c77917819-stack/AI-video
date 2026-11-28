"""P1 pave: local Flux.1-schnell adapter (diffusers) with CPU offload; falls back soft.

ComfyUI+Flux workflow can take over when COMFYUI_URL is up; this module is the
offline path so定妆/分镜 can prefer Flux when AI_VIDEO_IMAGE=flux and weights exist.
"""

from __future__ import annotations

import json
import os
from pathlib import Path


def resolve_flux_root() -> Path | None:
    candidates = [
        Path(os.environ.get("AI_VIDEO_FLUX_MODEL") or ""),
        Path.home() / "Models" / "flux-schnell",
        Path.home() / "Models" / "modelscope" / "models" / "AI-ModelScope--FLUX.1-schnell",
    ]
    for root in candidates:
        if root and root.is_dir() and (root / "model_index.json").exists():
            return root.resolve()
    return None


def flux_ready() -> bool:
    return resolve_flux_root() is not None


def flux_status() -> dict:
    root = resolve_flux_root()
    return {
        "ready": bool(root),
        "root": str(root) if root else "",
        "prefer": (os.environ.get("AI_VIDEO_IMAGE") or "").lower() in {"flux", "comfyui"},
        "note": "P1：权重在盘即可试跑；完整 Comfy 工作流另接。默认仍走 SDXL+IP-Adapter 锁脸。",
    }


def try_generate_flux(
    path: Path,
    *,
    prompt: str,
    seed: int = 0,
    width: int = 1024,
    height: int = 576,
    steps: int = 4,
) -> dict | None:
    """Best-effort Flux schnell generate. Returns meta or None if unavailable."""
    root = resolve_flux_root()
    if root is None:
        return None
    try:
        import torch
        from diffusers import FluxPipeline
    except Exception as exc:
        return {"ok": False, "provider": "flux", "error": f"deps: {exc}", "root": str(root)}

    if not torch.cuda.is_available():
        return {"ok": False, "provider": "flux", "error": "cuda_required", "root": str(root)}

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
    try:
        pipe = FluxPipeline.from_pretrained(str(root), torch_dtype=dtype)
        # 40GB-class: sequential CPU offload keeps headroom next to Wan
        if hasattr(pipe, "enable_model_cpu_offload"):
            pipe.enable_model_cpu_offload()
        else:
            pipe = pipe.to("cuda")
        generator = torch.Generator(device="cuda").manual_seed(int(seed) & 0xFFFFFFFF)
        out = pipe(
            prompt=(prompt or "cinematic still")[:800],
            num_inference_steps=max(1, min(8, int(steps))),
            guidance_scale=0.0,
            width=int(width),
            height=int(height),
            generator=generator,
        ).images[0]
        out.save(path)
        meta = {
            "ok": True,
            "provider": "flux-schnell",
            "root": str(root),
            "path": str(path),
            "width": width,
            "height": height,
            "steps": steps,
        }
        path.with_suffix(".meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return meta
    except Exception as exc:
        return {"ok": False, "provider": "flux", "error": str(exc)[:400], "root": str(root)}
    finally:
        try:
            import torch

            torch.cuda.empty_cache()
        except Exception:
            pass

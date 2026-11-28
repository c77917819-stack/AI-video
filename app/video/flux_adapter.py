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
    mode = (os.environ.get("AI_VIDEO_IMAGE") or "auto").lower()
    return {
        "ready": bool(root),
        "root": str(root) if root else "",
        "prefer": mode in {"flux", "auto", "flux-first", "comfyui", ""},
        "note": "定妆/分镜主路径直调 Flux.1-schnell（不经 Comfy）；有人脸 ref 时才 SDXL+IP 锁脸。",
    }


class LocalFluxImageProvider:
    """Flux via conda subprocess (same isolation pattern as SDXL)."""

    name = "flux"

    def generate(
        self,
        path: Path,
        *,
        title: str = "",
        subtitle: str = "",
        seed: str = "",
        face_refs=None,
        ip_adapter=None,
        video_root=None,
    ) -> dict:
        import json
        import subprocess

        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        conda = Path.home() / "miniconda3" / "bin" / "python"
        if not conda.exists():
            from app.video.providers import ImageProvider

            return ImageProvider().generate(
                path, title=title, subtitle=subtitle, seed=seed, face_refs=face_refs, ip_adapter=ip_adapter
            )

        repo = Path(__file__).resolve().parents[2]
        meta_out = path.with_suffix(".meta.json")
        seed_i = abs(hash(seed or title or "flux")) % (2**31 - 1)
        cmd = [
            str(conda),
            "-m",
            "app.video.flux_worker",
            "--out",
            str(path),
            "--prompt",
            (subtitle or title or "cinematic still")[:800],
            "--seed",
            str(seed_i),
            "--width",
            "1024",
            "--height",
            "576",
            "--steps",
            "4",
            "--meta-out",
            str(meta_out),
        ]
        env = os.environ.copy()
        env["PYTHONPATH"] = str(repo) + os.pathsep + env.get("PYTHONPATH", "")
        env["HF_ENDPOINT"] = env.get("HF_ENDPOINT") or "https://hf-mirror.com"
        env["TORCH_CUDNN_V8_API_DISABLED"] = "1"
        try:
            subprocess.run(
                cmd,
                check=True,
                cwd=str(repo),
                env=env,
                capture_output=True,
                text=True,
                timeout=600,
            )
            if meta_out.exists():
                meta = json.loads(meta_out.read_text(encoding="utf-8"))
            else:
                meta = {"ok": path.is_file(), "provider": "flux-schnell", "path": str(path)}
            # Flux has no IP-Adapter face lock — mark clearly; cast should prefer SDXL
            meta.setdefault("ip_adapter_applied", False)
            meta.setdefault("face_ids", [f.get("face_id") for f in (face_refs or []) if f.get("face_id")])
            meta.setdefault("face_match", None)
            meta["flux_note"] = "Flux 无 IP-Adapter；锁脸分镜请用 SDXL。可用作无脸场景/BG。"
            if face_refs and path.is_file():
                try:
                    from app.video.face_sim import enrich_meta_face_match

                    meta = enrich_meta_face_match(
                        meta, gen_path=path, face_refs=face_refs, video_root=video_root
                    )
                except Exception:
                    pass
            meta_out.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            return meta
        except Exception as exc:
            # soft fall through to SDXL
            try:
                from app.video.local_image import LocalSDXLImageProvider, available

                if available():
                    meta = LocalSDXLImageProvider().generate(
                        path,
                        title=title,
                        subtitle=subtitle,
                        seed=seed,
                        face_refs=face_refs,
                        ip_adapter=ip_adapter or {"enabled": True, "weight": 0.85},
                        video_root=video_root,
                    )
                    meta["provider"] = "flux→sdxl"
                    meta["flux_error"] = str(exc)[:300]
                    return meta
            except Exception:
                pass
            from app.video.providers import ImageProvider

            meta = ImageProvider().generate(
                path, title=title, subtitle=subtitle or "flux-fallback", seed=seed, face_refs=face_refs
            )
            meta["provider"] = "flux-fallback-placeholder"
            meta["error"] = str(exc)[:300]
            return meta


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

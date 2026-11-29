#!/usr/bin/env python3
"""AI_VIDEO_LTX runner — CLI for ltx_worker._run_external.

Default path: Unsloth Studio HTTP API (proven GGUF I2V). No Diffusers fallback.

Usage:
  python -m app.video.ltx_runner --image in.png --out out.mp4 \\
      [--prompt ...] [--seed N] [--motion 0.3] [--gguf PATH]

Env:
  AI_VIDEO_LTX_UNSLOTH / UNSLOTH_URL  (default http://127.0.0.1:8888)
  UNSLOTH_API_KEY or file AI_VIDEO_LTX_UNSLOTH_KEY / panel.api_key
  AI_VIDEO_LTX_UNSLOTH_MODEL (default /mnt/models-extra/ltx-2.5/distilled)
motion_scale hard-clamped to 0.2–0.4.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from app.video.ltx_worker import (
    LTX_EXPECT,
    LTX_NAME,
    clamp_motion_scale,
    resolve_ltx_gguf,
    serial_unload,
    verify_gguf,
)

COMPANION_MARKERS = (
    "text_encoder",
    "vae",
    "latent_upsampler",
    "audio_vae",
)


def resolve_companions_root() -> Path | None:
    cands = [
        Path(os.environ.get("AI_VIDEO_LTX_COMPANIONS") or ""),
        Path("/mnt/models-ltx/companions"),
        Path.home() / "Models" / "ltx-2.5" / "companions",
        Path.home() / "Models" / "ltx-2.5-diffusers",
        Path("/mnt/models-extra/ltx-2.5/companions"),
        Path.home() / "Models" / "modelscope" / "models" / "Lightricks--LTX-2.5-Diffusers",
    ]
    for p in cands:
        if not p or not str(p):
            continue
        if not p.is_dir():
            continue
        # accept either Diffusers layout or split safetensors pack
        has_te = (p / "text_encoder").is_dir() or any(p.glob("**/gemma4*ltx*"))
        has_vae = (p / "vae").is_dir() or any(p.glob("**/*video-vae*"))
        if has_te and has_vae:
            return p.resolve()
    return None


def companions_status() -> dict:
    root = resolve_companions_root()
    if not root:
        return {
            "ok": False,
            "error": "ltx_companions_missing",
            "need": list(COMPANION_MARKERS),
            "hint": (
                "Download Lightricks/LTX-2.5-Diffusers companions "
                "(text_encoder≈24GB + vae + latent_upsampler + audio_vae; exclude transformer_full) "
                "into ~/Models/ltx-2.5/companions or set AI_VIDEO_LTX_COMPANIONS. "
                f"DiT GGUF alone ({LTX_NAME}) is not enough to run."
            ),
            "disk_note": "companions need ~35GB+ free; /mnt/models-extra may be full",
        }
    return {"ok": True, "root": str(root)}


def resolve_fp8_dit() -> Path | None:
    cands = [
        Path(os.environ.get("AI_VIDEO_LTX_FP8") or ""),
        Path("/mnt/models-ltx/fp8/LTX-2.5-FP8.safetensors"),
        Path("/mnt/models-ltx/fp8/LTX-2.5-INT8-ConvRot.safetensors"),
        Path.home() / "Models" / "ltx-2.5" / "fp8" / "LTX-2.5-FP8.safetensors",
    ]
    for p in cands:
        if p and str(p) and p.is_file() and p.stat().st_size > 1_000_000_000:
            return p.resolve()
    return None


def _load_fp8_transformer(fp8: Path, companions: str, dtype):
    """Load Unsloth FP8/INT8 DiT via torchao unflatten → Diffusers transformer."""
    from safetensors import safe_open
    from torchao.prototype.safetensors.safetensors_support import unflatten_tensor_state_dict
    from diffusers import LTX2VideoTransformer3DModel

    with safe_open(str(fp8), framework="pt") as f:
        tensors = {k: f.get_tensor(k) for k in f.keys()}
        metadata = dict(f.metadata() or {})
    state = unflatten_tensor_state_dict(tensors, metadata)
    return LTX2VideoTransformer3DModel.from_single_file(
        state,
        config=companions,
        subfolder="transformer",
        torch_dtype=dtype,
    )


def _try_diffusers_fp8(
    image: Path,
    out: Path,
    *,
    prompt: str,
    seed: int,
    motion: float,
    fp8: Path,
    companions: str,
) -> dict:
    """LTX-2.5 I2V via Diffusers + Unsloth FP8 DiT (no GGUF)."""
    import torch
    from PIL import Image
    from diffusers import LTX2ImageToVideoPipeline
    from diffusers.utils import export_to_video

    dtype = torch.bfloat16 if torch.cuda.is_available() else torch.float32
    serial_unload("pre_ltx_fp8")
    pipe = None
    height = width = num_frames = 0
    try:
        transformer = _load_fp8_transformer(fp8, companions, dtype)
        pipe = LTX2ImageToVideoPipeline.from_pretrained(
            companions,
            transformer=transformer,
            torch_dtype=dtype,
        )
        if torch.cuda.is_available():
            try:
                pipe.enable_model_cpu_offload()
            except Exception:
                try:
                    pipe.enable_sequential_cpu_offload()
                except Exception:
                    pipe.to("cuda")
            try:
                pipe.vae.enable_tiling()
            except Exception:
                pass
        first = Image.open(image).convert("RGB")
        height, width, num_frames = 512, 768, 49
        gen = torch.Generator(device="cpu").manual_seed(int(seed or 0))
        result = pipe(
            image=first,
            prompt=(prompt or "subtle cinematic natural motion") + f", motion_scale={motion:.2f}",
            height=height,
            width=width,
            num_frames=num_frames,
            frame_rate=24.0,
            guidance_scale=1.0,
            generator=gen,
        )
        frames = result.frames[0] if hasattr(result, "frames") else result[0]
        export_to_video(frames, str(out), fps=24)
    finally:
        try:
            del pipe
        except Exception:
            pass
        serial_unload("post_ltx_fp8")
    if out.is_file() and out.stat().st_size > 1000:
        return {
            "ok": True,
            "provider": "ltx-2.5-diffusers-fp8",
            "video_engine": "ltx-2.5-distilled-fp8",
            "motion_scale": motion,
            "fp8": str(fp8),
            "companions": companions,
            "size": f"{width}x{height}",
            "frames": num_frames,
        }
    return {"ok": False, "error": "fp8_no_output", "fp8": str(fp8), "companions": companions}


def resolve_unsloth_base() -> str:
    return (
        os.environ.get("AI_VIDEO_LTX_UNSLOTH")
        or os.environ.get("UNSLOTH_URL")
        or "http://127.0.0.1:8888"
    ).rstrip("/")


def resolve_unsloth_key() -> str:
    key = (os.environ.get("UNSLOTH_API_KEY") or "").strip()
    if key:
        return key
    for p in (
        Path(os.environ.get("AI_VIDEO_LTX_UNSLOTH_KEY") or ""),
        Path("/mnt/models-extra/ltx/unsloth-studio/panel.api_key"),
        Path("/mnt/models-ltx/unsloth-studio/panel.api_key"),
        Path.home() / ".unsloth" / "panel.api_key",
    ):
        if p and str(p) and p.is_file():
            try:
                k = p.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if k:
                return k
    return ""


def resolve_unsloth_model() -> str:
    return (
        os.environ.get("AI_VIDEO_LTX_UNSLOTH_MODEL")
        or "/mnt/models-extra/ltx-2.5/distilled"
    ).strip()


def resolve_unsloth_companions() -> str:
    return (
        os.environ.get("AI_VIDEO_LTX_COMPANIONS")
        or "/mnt/models-extra/ltx/companions"
    ).strip()


def unload_unsloth_video(tag: str = "pre_latentsync") -> dict:
    """Drop Unsloth Studio LTX from GPU so LatentSync / Flux can claim VRAM."""
    import urllib.error
    import urllib.request

    base = resolve_unsloth_base()
    key = resolve_unsloth_key()
    out: dict = {"ok": False, "tag": tag, "base": base}
    if not key:
        out["error"] = "unsloth_api_key_missing"
        return out
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    try:
        req = urllib.request.Request(
            f"{base}/api/inference/video/unload",
            data=b"{}",
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=180) as resp:
            body = resp.read().decode("utf-8", errors="replace")
        try:
            st = json.loads(body) if body else {}
        except Exception:
            st = {"raw": body[:200]}
        out["ok"] = not bool(st.get("loaded"))
        out["status"] = st
        return out
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            detail = str(exc)[:200]
        out["error"] = f"unsloth_unload_http:{exc.code}"
        out["detail"] = detail
        return out
    except Exception as exc:
        out["error"] = f"unsloth_unload:{type(exc).__name__}:{str(exc)[:160]}"
        return out


def ensure_unsloth_video_loaded() -> dict:
    """Ensure LTX GGUF is loaded in Unsloth Studio; no-op if already loaded."""
    import time
    import urllib.error
    import urllib.request

    base = resolve_unsloth_base()
    key = resolve_unsloth_key()
    model = resolve_unsloth_model()
    if not key:
        return {"ok": False, "error": "unsloth_api_key_missing", "base": base, "model": model}
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    try:
        with urllib.request.urlopen(
            urllib.request.Request(f"{base}/api/inference/video/status", headers=headers),
            timeout=30,
        ) as resp:
            st = json.loads(resp.read().decode("utf-8", errors="replace"))
        if st.get("loaded"):
            return {"ok": True, "already": True, "family": st.get("family"), "base": base, "model": model}
    except Exception as exc:
        return {"ok": False, "error": f"unsloth_status:{exc}", "base": base, "model": model}

    model_dir = Path(model)
    gguf = ""
    if model_dir.is_dir():
        cands = sorted(model_dir.glob("*.gguf"))
        gguf = cands[0].name if cands else ""
    elif model_dir.suffix.lower() == ".gguf" and model_dir.is_file():
        gguf = model_dir.name
        model = str(model_dir.parent)
    body = {
        "model_path": model,
        "model_kind": "gguf",
        "family_override": "ltx-2.5",
        "base_repo": resolve_unsloth_companions(),
        "memory_mode": os.environ.get("AI_VIDEO_LTX_MEMORY_MODE") or "balanced",
    }
    if gguf:
        body["gguf_filename"] = gguf
    try:
        req = urllib.request.Request(
            f"{base}/api/inference/video/load",
            data=json.dumps(body).encode(),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=600) as resp:
            _ = resp.read()
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:400]
        except Exception:
            detail = str(exc)[:300]
        return {"ok": False, "error": f"unsloth_load_http:{exc.code}", "detail": detail, "body": body}
    except Exception as exc:
        return {"ok": False, "error": f"unsloth_load:{exc}", "body": body}

    for _ in range(90):
        try:
            with urllib.request.urlopen(
                urllib.request.Request(f"{base}/api/inference/video/status", headers=headers),
                timeout=60,
            ) as resp:
                st = json.loads(resp.read().decode("utf-8", errors="replace"))
            if st.get("loaded"):
                return {"ok": True, "loaded": True, "family": st.get("family"), "base": base, "model": model}
        except Exception:
            pass
        time.sleep(2)
    return {"ok": False, "error": "unsloth_load_timeout", "base": base, "model": model}


def unsloth_status() -> dict:
    base = resolve_unsloth_base()
    key = resolve_unsloth_key()
    out: dict = {
        "base": base,
        "model": resolve_unsloth_model(),
        "key_present": bool(key),
        "ok": False,
    }
    if not key:
        out["error"] = "unsloth_api_key_missing"
        return out
    try:
        import urllib.request

        req = urllib.request.Request(
            f"{base}/api/health",
            headers={"Authorization": f"Bearer {key}"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            out["health_status"] = resp.status
            out["ok"] = resp.status == 200
            return out
    except Exception as exc:
        out["error"] = f"unsloth_unreachable:{type(exc).__name__}:{str(exc)[:160]}"
        return out


def _try_unsloth_api(image: Path, out: Path, *, prompt: str, seed: int, motion: float) -> dict:
    """Sole LTX path: Unsloth Studio OpenAI-compatible /v1/videos (GGUF I2V)."""
    import time
    import urllib.error
    import urllib.request

    base = resolve_unsloth_base()
    key = resolve_unsloth_key()
    model = resolve_unsloth_model()
    if not key:
        return {
            "ok": False,
            "error": "unsloth_api_key_missing",
            "hint": "set UNSLOTH_API_KEY or write /mnt/models-extra/ltx/unsloth-studio/panel.api_key",
            "base": base,
            "model": model,
        }
    loaded = ensure_unsloth_video_loaded()
    if not loaded.get("ok"):
        return {
            "ok": False,
            "error": "unsloth_model_not_loaded",
            "detail": loaded,
            "base": base,
            "model": model,
        }

    try:
        boundary = "----ltxrunner"
        body = bytearray()
        fields = {
            "model": model,
            "prompt": (prompt or "subtle cinematic motion")[:800],
            "seconds": os.environ.get("AI_VIDEO_LTX_SECONDS") or "2",
            "seed": str(int(seed or 0)),
            "size": os.environ.get("AI_VIDEO_LTX_SIZE") or "768x512",
        }
        for k, v in fields.items():
            body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
        img_bytes = image.read_bytes()
        ctype = "image/png" if image.suffix.lower() == ".png" else "application/octet-stream"
        body += (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"input_reference\"; "
            f"filename=\"{image.name}\"\r\nContent-Type: {ctype}\r\n\r\n"
        ).encode()
        body += img_bytes + b"\r\n"
        body += f"--{boundary}--\r\n".encode()
        req = urllib.request.Request(
            f"{base}/v1/videos",
            data=bytes(body),
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            meta = json.loads(resp.read().decode("utf-8", errors="replace"))
        vid = meta.get("id")
        if not vid:
            return {"ok": False, "error": "unsloth_no_id", "raw": meta, "base": base, "model": model}
        poll_n = int(os.environ.get("AI_VIDEO_LTX_UNSLOTH_POLL") or "180")
        for _ in range(max(12, poll_n)):
            with urllib.request.urlopen(
                urllib.request.Request(
                    f"{base}/v1/videos/{vid}",
                    headers={"Authorization": f"Bearer {key}"},
                ),
                timeout=60,
            ) as resp:
                st = json.loads(resp.read().decode("utf-8", errors="replace"))
            status = st.get("status")
            if status == "completed":
                with urllib.request.urlopen(
                    urllib.request.Request(
                        f"{base}/v1/videos/{vid}/content",
                        headers={"Authorization": f"Bearer {key}"},
                    ),
                    timeout=300,
                ) as resp:
                    out.write_bytes(resp.read())
                if not out.is_file() or out.stat().st_size < 1000:
                    return {
                        "ok": False,
                        "error": "unsloth_empty_mp4",
                        "unsloth_id": vid,
                        "base": base,
                        "model": model,
                    }
                return {
                    "ok": True,
                    "provider": "ltx-2.5-unsloth-api",
                    "video_engine": "ltx-2.5-distilled-Q5_K_M",
                    "motion_scale": motion,
                    "unsloth_id": vid,
                    "base": base,
                    "model": model,
                    "size": fields["size"],
                    "seconds": fields["seconds"],
                    "bytes": out.stat().st_size,
                }
            if status == "failed":
                return {
                    "ok": False,
                    "error": "unsloth_failed",
                    "raw": st,
                    "unsloth_id": vid,
                    "base": base,
                    "model": model,
                }
            time.sleep(5)
        return {"ok": False, "error": "unsloth_timeout", "id": vid, "base": base, "model": model}
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:400]
        except Exception:
            detail = str(exc)[:300]
        return {
            "ok": False,
            "error": f"unsloth_http:{exc.code}",
            "detail": detail,
            "base": base,
            "model": model,
        }
    except Exception as exc:
        return {
            "ok": False,
            "error": f"unsloth_api:{type(exc).__name__}",
            "detail": str(exc)[:300],
            "base": base,
            "model": model,
        }

def _try_diffusers_gguf(image: Path, out: Path, *, prompt: str, seed: int, motion: float, gguf: Path, companions: str) -> dict:
    """LTX-2.5 I2V via diffusers LTX2ImageToVideoPipeline + GGUF DiT."""
    import torch
    from PIL import Image
    from diffusers import GGUFQuantizationConfig, LTX2ImageToVideoPipeline, LTX2VideoTransformer3DModel
    from diffusers.utils import export_to_video

    dtype = torch.bfloat16 if torch.cuda.is_available() else torch.float32
    serial_unload("pre_ltx_diffusers")
    pipe = None
    try:
        # low_cpu_mem_usage=False avoids meta-tensor .to() crash with GGUF
        transformer = LTX2VideoTransformer3DModel.from_single_file(
            str(gguf),
            config=companions,
            subfolder="transformer",
            quantization_config=GGUFQuantizationConfig(compute_dtype=dtype),
            torch_dtype=dtype,
            low_cpu_mem_usage=False,
        )
        pipe = LTX2ImageToVideoPipeline.from_pretrained(
            companions,
            transformer=transformer,
            torch_dtype=dtype,
            low_cpu_mem_usage=False,
        )
        if torch.cuda.is_available():
            # sequential offload fits A800 40GB better than full .to(cuda)
            try:
                pipe.enable_sequential_cpu_offload()
            except Exception:
                try:
                    pipe.enable_model_cpu_offload()
                except Exception:
                    pipe.to("cuda")
            try:
                pipe.vae.enable_tiling()
            except Exception:
                pass
        first = Image.open(image).convert("RGB")
        # Keep short/low-res for A800 40GB first success; motion only via prompt bias
        height, width, num_frames = 512, 768, 49
        gen = torch.Generator(device="cpu").manual_seed(int(seed or 0))
        result = pipe(
            image=first,
            prompt=(prompt or "subtle cinematic natural motion") + f", motion_scale={motion:.2f}",
            height=height,
            width=width,
            num_frames=num_frames,
            frame_rate=24.0,
            guidance_scale=1.0,
            generator=gen,
        )
        frames = result.frames[0] if hasattr(result, "frames") else result[0]
        export_to_video(frames, str(out), fps=24)
    finally:
        try:
            del pipe
        except Exception:
            pass
        serial_unload("post_ltx_diffusers")
    if out.is_file() and out.stat().st_size > 1000:
        return {
            "ok": True,
            "provider": "ltx-2.5-diffusers-gguf",
            "video_engine": "ltx-2.5-distilled-Q5_K_M",
            "motion_scale": motion,
            "gguf": str(gguf),
            "companions": companions,
            "size": f"{width}x{height}",
            "frames": num_frames,
        }
    return {"ok": False, "error": "diffusers_no_output", "gguf": str(gguf), "companions": companions}


def _try_local_pipeline(image: Path, out: Path, *, prompt: str, seed: int, motion: float, gguf: Path) -> dict:
    """Best-effort local Diffusers/Wee path when companions + modern stack exist."""
    comp = companions_status()
    if not comp.get("ok"):
        return {**comp, "provider": "ltx-2.5-q5km", "video_engine": "ltx-2.5-distilled-Q5_K_M", "motion_scale": motion, "gguf": str(gguf)}

    companions = str(comp["root"])
    fp8 = resolve_fp8_dit()
    # 1) Unsloth FP8 Diffusers (preferred — skips broken GGUF low_cpu_mem path)
    if fp8 is not None:
        try:
            return _try_diffusers_fp8(
                image, out, prompt=prompt, seed=seed, motion=motion, fp8=fp8, companions=companions
            )
        except Exception as exc:
            fp8_err = f"fp8_fail:{type(exc).__name__}:{str(exc)[:400]}"
        else:
            fp8_err = ""
    else:
        fp8_err = "fp8_missing"

    # 2) Diffusers LTX2 + GGUF (legacy; may hit low_cpu_mem/meta-tensor)
    try:
        return _try_diffusers_gguf(
            image, out, prompt=prompt, seed=seed, motion=motion, gguf=gguf, companions=companions
        )
    except ImportError as exc:
        diffusers_err = f"diffusers_import:{exc}; {fp8_err}"
    except Exception as exc:
        return {
            "ok": False,
            "error": f"diffusers_fail:{type(exc).__name__}",
            "detail": f"{str(exc)[:400]}; {fp8_err}",
            "gguf": str(gguf),
            "fp8": str(fp8) if fp8 else "",
            "companions": companions,
            "provider": "ltx-2.5-q5km",
            "video_engine": "ltx-2.5-distilled-Q5_K_M",
            "motion_scale": motion,
        }
    else:
        diffusers_err = fp8_err

    # 2) WeeLLM optional
    try:
        from weellm import WeeVideoPipeline  # type: ignore
        from PIL import Image
        import torch

        serial_unload("pre_ltx_weellm")
        try:
            pipe = WeeVideoPipeline.from_pretrained(
                str(comp["root"]),
                device="cuda",
                torch_dtype=torch.float16,
                transformer_path=str(gguf),
            )
            first = Image.open(image).convert("RGB")
            frames = pipe(
                prompt=(prompt or "subtle natural motion, cinematic") + f" [motion={motion:.2f}]",
                first_frame=first,
                num_frames=49,
                frame_rate=24.0,
                guidance_scale=1.0,
                seed=int(seed or 0),
            )
            frames.save(str(out), fps=24)
        finally:
            serial_unload("post_ltx_weellm")
        if out.is_file() and out.stat().st_size > 1000:
            return {
                "ok": True,
                "provider": "ltx-2.5-weellm",
                "video_engine": "ltx-2.5-distilled-Q5_K_M",
                "motion_scale": motion,
                "gguf": str(gguf),
                "companions": comp["root"],
            }
        return {"ok": False, "error": "weellm_no_output", "gguf": str(gguf)}
    except ImportError:
        pass
    except Exception as exc:
        return {
            "ok": False,
            "error": f"weellm_fail:{type(exc).__name__}",
            "detail": str(exc)[:400],
            "gguf": str(gguf),
            "companions": comp.get("root"),
        }

    return {
        "ok": False,
        "error": "ltx_runtime_stack_missing",
        "hint": (
            "Companions+GGUF OK, but need /mnt/models-ltx/ltx-venv (torch>=2.6 + diffusers main) "
            "or AI_VIDEO_LTX_UNSLOTH. Set AI_VIDEO_LTX_PYTHON to that venv."
        ),
        "detail": diffusers_err,
        "companions": comp.get("root"),
        "gguf": str(gguf),
        "motion_scale": motion,
        "provider": "ltx-2.5-q5km",
        "video_engine": "ltx-2.5-distilled-Q5_K_M",
    }


def run(image: Path, out: Path, *, prompt: str, seed: int, motion: float, gguf: Path | None) -> dict:
    ver = verify_gguf()
    if not ver.get("ok"):
        return {"ok": False, "error": "ltx_gguf_missing_or_size", "verify": ver}
    gguf_path = Path(gguf) if gguf else resolve_ltx_gguf()
    if not gguf_path or not gguf_path.is_file():
        return {"ok": False, "error": "ltx_gguf_path", "verify": ver}
    if gguf_path.stat().st_size < LTX_EXPECT - 1024:
        return {"ok": False, "error": "ltx_gguf_size", "size": gguf_path.stat().st_size, "expect": LTX_EXPECT}

    motion_s = clamp_motion_scale(motion)
    image = Path(image)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    if not image.is_file():
        return {"ok": False, "error": "ltx_image_missing", "image": str(image)}

    # Sole engine: Unsloth Studio. Diffusers/FP8/Wee paths disabled (hard-fail only).
    serial_unload("pre_ltx_runner")
    try:
        api = _try_unsloth_api(image, out, prompt=prompt, seed=seed, motion=motion_s)
        api["gguf"] = str(gguf_path)
        api["verify"] = ver
        api["fallback_disabled"] = True
        return api
    finally:
        serial_unload("post_ltx_runner")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--prompt", default="")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--motion", type=float, default=0.3)
    ap.add_argument("--gguf", default="")
    ap.add_argument("--check", action="store_true", help="print readiness JSON and exit")
    args = ap.parse_args()
    if args.check:
        payload = {
            "verify": verify_gguf(),
            "companions": companions_status(),
            "runner": str(Path(__file__).resolve()),
            "motion_clamp": [0.2, 0.4],
        }
        print(json.dumps(payload, ensure_ascii=False))
        return 0 if payload["verify"].get("ok") else 1
    if not args.image or not args.out:
        print(json.dumps({"ok": False, "error": "need --image and --out"}, ensure_ascii=False))
        return 2
    meta = run(
        Path(args.image),
        Path(args.out),
        prompt=args.prompt,
        seed=args.seed,
        motion=args.motion,
        gguf=Path(args.gguf) if args.gguf else None,
    )
    print(json.dumps(meta, ensure_ascii=False))
    return 0 if meta.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

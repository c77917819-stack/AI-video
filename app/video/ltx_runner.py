#!/usr/bin/env python3
"""AI_VIDEO_LTX runner — CLI for ltx_worker._run_external.

Usage:
  python -m app.video.ltx_runner --image in.png --out out.mp4 \\
      [--prompt ...] [--seed N] [--motion 0.3] [--gguf PATH]

Requires verified Q5_K_M DiT GGUF + companion pack (text encoder / VAE / upsampler).
Missing companions → JSON ok=false (caller falls back to Wan).
motion_scale hard-clamped to 0.2–0.4; serial CUDA unload before/after.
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


def _try_unsloth_api(image: Path, out: Path, *, prompt: str, seed: int, motion: float) -> dict | None:
    """Optional: if Unsloth Studio is up, use OpenAI-compatible /v1/videos."""
    base = (os.environ.get("AI_VIDEO_LTX_UNSLOTH") or os.environ.get("UNSLOTH_URL") or "").rstrip("/")
    key = (os.environ.get("UNSLOTH_API_KEY") or "local").strip()
    if not base:
        return None
    try:
        import urllib.request

        boundary = "----ltxrunner"
        body = bytearray()
        fields = {
            "model": os.environ.get("AI_VIDEO_LTX_UNSLOTH_MODEL") or "Lightricks/LTX-2.5-Diffusers",
            "prompt": prompt or "subtle cinematic motion",
            "seconds": "2",
            "seed": str(int(seed or 0)),
        }
        for k, v in fields.items():
            body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
        img_bytes = image.read_bytes()
        body += (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"input_reference\"; "
            f"filename=\"{image.name}\"\r\nContent-Type: application/octet-stream\r\n\r\n"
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
            return {"ok": False, "error": "unsloth_no_id", "raw": meta}
        # poll
        import time

        for _ in range(120):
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
                return {
                    "ok": True,
                    "provider": "ltx-2.5-unsloth-api",
                    "video_engine": "ltx-2.5-distilled-Q5_K_M",
                    "motion_scale": motion,
                    "unsloth_id": vid,
                }
            if status == "failed":
                return {"ok": False, "error": "unsloth_failed", "raw": st}
            time.sleep(5)
        return {"ok": False, "error": "unsloth_timeout", "id": vid}
    except Exception as exc:
        return {"ok": False, "error": f"unsloth_api:{type(exc).__name__}", "detail": str(exc)[:300]}


def _try_local_pipeline(image: Path, out: Path, *, prompt: str, seed: int, motion: float, gguf: Path) -> dict:
    """Best-effort local Diffusers/Wee path when companions + modern stack exist."""
    comp = companions_status()
    if not comp.get("ok"):
        return {**comp, "provider": "ltx-2.5-q5km", "video_engine": "ltx-2.5-distilled-Q5_K_M", "motion_scale": motion, "gguf": str(gguf)}

    # Prefer WeeLLM if present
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
            # motion → mild camera strength via prompt tag only (pipeline may ignore)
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
            "Companions found, but need WeeLLM or Unsloth Studio / diffusers@main LTX2 pipeline. "
            "Install stack or set AI_VIDEO_LTX_UNSLOTH=http://host:8888"
        ),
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

    serial_unload("pre_ltx_runner")
    try:
        api = _try_unsloth_api(image, out, prompt=prompt, seed=seed, motion=motion_s)
        if api is not None and api.get("ok"):
            api["gguf"] = str(gguf_path)
            return api
        local = _try_local_pipeline(image, out, prompt=prompt, seed=seed, motion=motion_s, gguf=gguf_path)
        if api is not None and not local.get("ok"):
            local["unsloth_attempt"] = api
        return local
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

"""Wan2.1-I2V-14B worker — uses vendor/Wan2.1 + local weights when ready."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
# A800: avoid cuDNN frontend SDP graph failures in Wan CLIP / DiT
os.environ.setdefault("TORCH_CUDNN_V8_API_DISABLED", "1")
os.environ.setdefault("CUDNN_FRONTEND_DISABLE", "1")

REPO_ROOT = Path(__file__).resolve().parents[2]
VENDOR_WAN = REPO_ROOT / "vendor" / "Wan2.1"


def resolve_wan_root() -> Path | None:
    candidates = [
        Path(os.environ.get("AI_VIDEO_WAN_MODEL") or ""),
        Path("/mnt/models-extra/modelscope/models/Wan-AI--Wan2.1-I2V-14B-480P"),
        Path.home() / "Models" / "wan2.1-i2v-14b-480p",
        Path.home() / "Models" / "modelscope" / "models" / "Wan-AI--Wan2.1-I2V-14B-480P",
    ]
    for root in candidates:
        if not root or not root.is_dir():
            continue
        incompletes = list(root.glob("*.incomplete")) + list(root.glob("**/*.incomplete"))
        if incompletes:
            continue
        if (root / "config.json").exists() or (root / "configuration.json").exists():
            shards = list(root.glob("diffusion_pytorch_model*.safetensors")) + list(
                root.glob("**/diffusion_pytorch_model*.safetensors")
            )
            if shards:
                return root
    return None


def resolve_wan_code() -> Path | None:
    env = Path(os.environ.get("AI_VIDEO_WAN_CODE") or "")
    for root in (env, VENDOR_WAN, Path.home() / "Projects" / "Wan2.1"):
        if root and (root / "wan" / "image2video.py").exists():
            return root
    return None


def wan_ready() -> bool:
    """Weights complete AND official inference code present."""
    return resolve_wan_root() is not None and resolve_wan_code() is not None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--prompt", default="cinematic natural motion, subtle camera move")
    # A800 ~40GB: default short clip; override with AI_VIDEO_WAN_FRAMES / AI_VIDEO_WAN_STEPS
    default_frames = int(os.environ.get("AI_VIDEO_WAN_FRAMES") or 33)
    default_steps = int(os.environ.get("AI_VIDEO_WAN_STEPS") or 30)
    ap.add_argument("--frames", type=int, default=default_frames)  # 4n+1; keep short for 40GB
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--motion", type=float, default=0.5)
    ap.add_argument("--steps", type=int, default=default_steps)
    ap.add_argument("--size", default="832*480", choices=["832*480", "480*832", "1280*720", "720*1280"])
    ap.add_argument(
        "--no-offload",
        action="store_true",
        help="Keep DiT on GPU (needs more VRAM); default offload_model=True for 40GB",
    )
    args = ap.parse_args()

    root = resolve_wan_root()
    code = resolve_wan_code()
    if root is None:
        print(json.dumps({"ok": False, "error": "wan_weights_missing_or_incomplete"}))
        return 2
    if code is None:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "wan_code_missing",
                    "hint": "clone Wan-Video/Wan2.1 into vendor/Wan2.1",
                    "model": str(root),
                }
            )
        )
        return 4

    try:
        import torch
        from PIL import Image
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"deps: {exc}", "model": str(root)}))
        return 3

    if not torch.cuda.is_available():
        print(json.dumps({"ok": False, "error": "cuda_required_for_wan", "model": str(root)}))
        return 3

    # Prefer official Wan package from vendor
    sys.path.insert(0, str(code))
    try:
        import wan  # noqa: F401
        from wan.configs import MAX_AREA_CONFIGS, WAN_CONFIGS
        from wan.utils.utils import cache_video
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"wan_import: {exc}", "code": str(code)}))
        return 4

    # A800: disable cuDNN frontend SDP (same as SDXL path); math SDP only
    try:
        torch.backends.cuda.matmul.allow_tf32 = True
        torch.backends.cudnn.allow_tf32 = True
        torch.backends.cudnn.benchmark = False
        torch.backends.cudnn.enabled = False
        torch.backends.cuda.enable_flash_sdp(False)
        torch.backends.cuda.enable_mem_efficient_sdp(False)
        torch.backends.cuda.enable_math_sdp(True)
    except Exception:
        pass
    # torch>=2.4 may warn on weights_only; Wan checkpoints need full unpickle
    try:
        _orig_load = torch.load

        def _load(*a, **kw):
            kw.setdefault("weights_only", False)
            return _orig_load(*a, **kw)

        torch.load = _load  # type: ignore[assignment]
    except Exception:
        pass

    cfg = WAN_CONFIGS["i2v-14B"]
    size = args.size if args.size in MAX_AREA_CONFIGS else "832*480"
    # frames must be 4n+1
    frames = max(5, int(args.frames))
    if (frames - 1) % 4 != 0:
        frames = ((frames - 1) // 4) * 4 + 1
    shift = 3.0 if size in {"832*480", "480*832"} else 5.0
    # motion hint → slightly nudge guide/shift
    motion = max(0.0, min(1.0, float(args.motion)))
    guide = 5.0 + (motion - 0.5) * 1.5

    img = Image.open(args.image).convert("RGB")
    prompt = (args.prompt or "").strip() or "cinematic natural motion"

    os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
    try:
        pipe = wan.WanI2V(
            config=cfg,
            checkpoint_dir=str(root),
            device_id=0,
            rank=0,
            t5_fsdp=False,
            dit_fsdp=False,
            use_usp=False,
            t5_cpu=True,
            init_on_cpu=True,
        )
        # 40GB: before DiT lands on GPU, force CLIP/VAE off the card (Wan leaves them on-device after encode)
        offload = not bool(args.no_offload)
        if offload:
            _orig_to = pipe.model.to

            def _to_offload_peers(device, *a, **kw):
                for name in ("clip", "vae", "text_encoder"):
                    mod = getattr(pipe, name, None)
                    if mod is None:
                        continue
                    try:
                        if hasattr(mod, "model"):
                            mod.model.cpu()
                        elif hasattr(mod, "to"):
                            mod.to("cpu")
                    except Exception:
                        pass
                try:
                    torch.cuda.empty_cache()
                except Exception:
                    pass
                return _orig_to(device, *a, **kw)

            pipe.model.to = _to_offload_peers  # type: ignore[method-assign]
        # Prefer smaller activation footprint on 40GB
        max_area = MAX_AREA_CONFIGS[size]
        if offload and frames <= 17:
            max_area = min(int(max_area), 832 * 480)
        video = pipe.generate(
            prompt,
            img,
            max_area=max_area,
            frame_num=frames,
            shift=shift,
            sample_solver="unipc",
            sampling_steps=max(12, min(40, int(args.steps))),
            guide_scale=guide,
            seed=int(args.seed or 0),
            offload_model=offload,
        )
    except Exception as exc:
        import traceback

        print(
            json.dumps(
                {
                    "ok": False,
                    "error": f"wan_generate: {exc!r}",
                    "traceback": traceback.format_exc()[-2000:],
                    "model": str(root),
                    "device": "cuda",
                }
            )
        )
        return 1

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    fps = int(getattr(cfg, "sample_fps", None) or 16)
    # generate() returns (C, N, H, W); cache_video expects a batch dim
    tensor = video[None]
    saved = cache_video(
        tensor=tensor,
        save_file=str(out),
        fps=fps,
        nrow=1,
        normalize=True,
        value_range=(-1, 1),
    )
    if not out.exists() and saved and Path(saved).exists():
        Path(saved).replace(out)

    if not out.exists():
        print(json.dumps({"ok": False, "error": "wan_export_failed", "model": str(root)}))
        return 1

    # free VRAM for next steps
    try:
        del pipe
        del video
        torch.cuda.empty_cache()
    except Exception:
        pass

    print(
        json.dumps(
            {
                "ok": True,
                "provider": "wan2.1-i2v",
                "model": str(root),
                "frames": frames,
                "fps": fps,
                "size": size,
                "out": str(out),
                "device": "cuda",
                "prompt": prompt[:200],
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

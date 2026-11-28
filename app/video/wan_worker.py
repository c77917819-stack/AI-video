"""Wan2.1 worker — prefer T2V-1.3B (40GB-friendly), fall back to I2V-14B."""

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

# Prefer small T2V for A800 40GB; I2V-14B is fallback / quality path.
_T2V_13B_CANDIDATES = [
    Path(os.environ.get("AI_VIDEO_WAN_T2V") or ""),
    Path.home() / "Models" / "wan2.1-t2v-1.3b",
    Path("/mnt/models-extra/modelscope/models/Wan-AI--Wan2.1-T2V-1.3B"),
    Path.home() / "Models" / "modelscope" / "models" / "Wan-AI--Wan2.1-T2V-1.3B",
]
_I2V_14B_CANDIDATES = [
    Path(os.environ.get("AI_VIDEO_WAN_I2V") or ""),
    Path("/mnt/models-extra/modelscope/models/Wan-AI--Wan2.1-I2V-14B-480P"),
    Path.home() / "Models" / "wan2.1-i2v-14b-480p",
    Path.home() / "Models" / "modelscope" / "models" / "Wan-AI--Wan2.1-I2V-14B-480P",
]


def _has_incomplete(root: Path) -> bool:
    return bool(list(root.glob("*.incomplete")) + list(root.glob("**/*.incomplete")))


def _has_dit(root: Path) -> bool:
    shards = list(root.glob("diffusion_pytorch_model*.safetensors")) + list(
        root.glob("**/diffusion_pytorch_model*.safetensors")
    )
    # ignore tiny index / empty files
    return any(p.is_file() and p.stat().st_size > 1_000_000 for p in shards)


def _has_t5_vae(root: Path) -> bool:
    t5 = root / "models_t5_umt5-xxl-enc-bf16.pth"
    vae = root / "Wan2.1_VAE.pth"
    return (t5.is_file() or t5.is_symlink()) and (vae.is_file() or vae.is_symlink())


def _root_ok(root: Path, *, need_t5_vae: bool = False) -> bool:
    if not root or not root.is_dir():
        return False
    if _has_incomplete(root):
        return False
    if not ((root / "config.json").exists() or (root / "configuration.json").exists()):
        return False
    if not _has_dit(root):
        return False
    if need_t5_vae and not _has_t5_vae(root):
        return False
    return True


def detect_wan_task(root: Path) -> str:
    """Return WAN_CONFIGS key: t2v-1.3B or i2v-14B."""
    name = root.name.lower()
    if "1.3" in name or "t2v-1" in name or name.endswith("t2v-1.3b"):
        return "t2v-1.3B"
    # single DiT file (~5–6G) → 1.3B; multi-shard → 14B
    singles = [
        p
        for p in root.glob("diffusion_pytorch_model.safetensors")
        if p.is_file() and p.stat().st_size > 1_000_000
    ]
    shards = [
        p
        for p in root.glob("diffusion_pytorch_model-*-of-*.safetensors")
        if p.is_file() and p.stat().st_size > 1_000_000
    ]
    if singles and not shards:
        return "t2v-1.3B"
    return "i2v-14B"


def resolve_wan_root() -> Path | None:
    """默认优先完整 T2V-1.3B；14B 勿抢（仅 prefer=14b 或 1.3B 缺失时才用）。

    Env:
      AI_VIDEO_WAN_PREFER=1.3b|14b（默认 1.3b）
      AI_VIDEO_WAN_T2V / AI_VIDEO_WAN_I2V 指定权重目录
      AI_VIDEO_WAN_MODEL 兼容旧变量：仅当路径本身是 1.3B/T2V，或 prefer=14b 时生效
    """
    prefer = (os.environ.get("AI_VIDEO_WAN_PREFER") or "1.3b").strip().lower()
    prefer_13 = prefer in {"1.3b", "1.3", "t2v", "t2v-1.3b", "small", ""}
    force = Path(os.environ.get("AI_VIDEO_WAN_MODEL") or "")
    if force and _root_ok(force, need_t5_vae=True):
        force_task = detect_wan_task(force)
        # 默认 1.3B 优先：旧 WAN_MODEL 若指向 14B，忽略，避免抢默认
        if prefer_13 and force_task == "t2v-1.3B":
            return force
        if not prefer_13:
            return force

    if prefer_13:
        for root in _T2V_13B_CANDIDATES:
            if _root_ok(root, need_t5_vae=True):
                return root
        # 1.3B 不可用才回落 14B（OOM/缺权场景）
        for root in _I2V_14B_CANDIDATES:
            if _root_ok(root, need_t5_vae=True):
                return root
        return None

    for root in _I2V_14B_CANDIDATES:
        if _root_ok(root, need_t5_vae=True):
            return root
    for root in _T2V_13B_CANDIDATES:
        if _root_ok(root, need_t5_vae=True):
            return root
    return None


def resolve_wan_code() -> Path | None:
    env = Path(os.environ.get("AI_VIDEO_WAN_CODE") or "")
    for root in (env, VENDOR_WAN, Path.home() / "Projects" / "Wan2.1"):
        if root and (root / "wan" / "image2video.py").exists() and (root / "wan" / "text2video.py").exists():
            return root
    return None


def wan_ready() -> bool:
    """Weights complete AND official inference code present."""
    return resolve_wan_root() is not None and resolve_wan_code() is not None


def _parse_size(size: str) -> tuple[int, int]:
    """'832*480' → (832, 480) width×height."""
    try:
        w, h = size.lower().replace("x", "*").split("*")
        return int(w), int(h)
    except Exception:
        return 832, 480


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True, help="Keyframe; used by I2V-14B, ignored by T2V-1.3B")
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
        from wan.configs import MAX_AREA_CONFIGS, SIZE_CONFIGS, WAN_CONFIGS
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

    task = detect_wan_task(root)
    if task not in WAN_CONFIGS:
        task = "i2v-14B"
    cfg = WAN_CONFIGS[task]
    size = args.size
    if task == "t2v-1.3B":
        allowed = SIZE_CONFIGS.get("t2v-1.3B") or ("832*480", "480*832")
        if size not in allowed:
            size = "832*480"
    elif size not in MAX_AREA_CONFIGS:
        size = "832*480"

    # frames must be 4n+1
    frames = max(5, int(args.frames))
    if (frames - 1) % 4 != 0:
        frames = ((frames - 1) // 4) * 4 + 1
    motion = max(0.0, min(1.0, float(args.motion)))
    offload = not bool(args.no_offload)
    prompt = (args.prompt or "").strip() or "cinematic natural motion"

    os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
    provider = "wan2.1-t2v-1.3b" if task == "t2v-1.3B" else "wan2.1-i2v"
    try:
        if task == "t2v-1.3B":
            # Official defaults for 1.3B: shift=8, guide=6; nudge with motion
            shift = 8.0
            guide = 6.0 + (motion - 0.5) * 1.0
            pipe = wan.WanT2V(
                config=cfg,
                checkpoint_dir=str(root),
                device_id=0,
                rank=0,
                t5_fsdp=False,
                dit_fsdp=False,
                use_usp=False,
                t5_cpu=True,
            )
            wh = _parse_size(size)
            video = pipe.generate(
                prompt,
                size=wh,
                frame_num=frames,
                shift=shift,
                sample_solver="unipc",
                sampling_steps=max(12, min(50, int(args.steps))),
                guide_scale=guide,
                seed=int(args.seed or 0),
                offload_model=offload,
            )
        else:
            from PIL import Image as _Image  # noqa: F811

            shift = 3.0 if size in {"832*480", "480*832"} else 5.0
            guide = 5.0 + (motion - 0.5) * 1.5
            img = _Image.open(args.image).convert("RGB")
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
            # 40GB: before DiT lands on GPU, force CLIP/VAE off the card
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
                    "task": task,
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
        print(json.dumps({"ok": False, "error": "wan_export_failed", "model": str(root), "task": task}))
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
                "provider": provider,
                "task": task,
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

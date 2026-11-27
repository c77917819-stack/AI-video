"""SVD-XT img2vid worker (run under conda python with CUDA torch)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
os.environ.setdefault("TORCH_CUDNN_V8_API_DISABLED", "1")
os.environ.setdefault("CUDNN_FRONTEND_DISABLE", "1")


def resolve_svd_root() -> Path | None:
    candidates = [
        Path(os.environ.get("AI_VIDEO_SVD_MODEL") or ""),
        Path.home() / "Models" / "svd-xt",
        Path.home() / "Models" / "modelscope" / "models" / "AI-ModelScope--stable-video-diffusion-img2vid-xt",
        Path.home() / "Models" / "modelscope" / "AI-ModelScope" / "stable-video-diffusion-img2vid-xt",
    ]
    hf = Path.home() / "Models" / "hf" / "hub"
    if hf.is_dir():
        for snap in hf.glob("models--stabilityai--stable-video-diffusion-img2vid-xt/snapshots/*"):
            candidates.append(snap)
    for root in candidates:
        if not root or not root.is_dir():
            continue
        # local_dir layout or nested snapshots/master
        for probe in (root, root / "snapshots" / "master", *root.glob("snapshots/*")):
            if (probe / "model_index.json").exists() and (probe / "unet").is_dir():
                if any((probe / "unet").glob("*.safetensors")) or any((probe / "unet").glob("*.bin")):
                    return probe
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--frames", type=int, default=25)
    ap.add_argument("--fps", type=int, default=7)
    ap.add_argument("--motion", type=float, default=127.0)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--decode-chunk", type=int, default=4)
    args = ap.parse_args()

    root = resolve_svd_root()
    if root is None:
        print(json.dumps({"ok": False, "error": "svd_weights_missing"}))
        return 2

    import torch
    from diffusers import StableVideoDiffusionPipeline
    from diffusers.utils import export_to_video, load_image

    device = "cuda" if torch.cuda.is_available() else "cpu"
    dtype = torch.float16 if device == "cuda" else torch.float32
    pipe = StableVideoDiffusionPipeline.from_pretrained(
        str(root),
        torch_dtype=dtype,
        variant="fp16" if device == "cuda" else None,
    )
    pipe = pipe.to(device)
    try:
        pipe.enable_model_cpu_offload()
    except Exception:
        pass
    # A800: cuDNN flash frontend often breaks; prefer mem-efficient (not full math — OOM on SVD)
    try:
        torch.backends.cuda.matmul.allow_tf32 = True
        torch.backends.cudnn.allow_tf32 = True
        torch.backends.cudnn.benchmark = False
        torch.backends.cudnn.enabled = False
        torch.backends.cuda.enable_flash_sdp(False)
        torch.backends.cuda.enable_mem_efficient_sdp(True)
        torch.backends.cuda.enable_math_sdp(True)
    except Exception:
        pass

    image = load_image(args.image)
    image = image.resize((768, 432))  # A800 40GB safer than 1024x576
    gen = None
    if args.seed:
        gen = torch.Generator(device=device).manual_seed(int(args.seed))

    try:
        from torch.nn.attention import SDPBackend, sdpa_kernel

        _ctx = sdpa_kernel([SDPBackend.EFFICIENT_ATTENTION, SDPBackend.MATH])
    except Exception:
        from contextlib import nullcontext

        _ctx = nullcontext()
    with _ctx:
        result = pipe(
            image,
            decode_chunk_size=max(1, int(args.decode_chunk)),
            generator=gen,
            num_frames=max(14, min(25, int(args.frames))),
            motion_bucket_id=int(max(1, min(255, args.motion))),
            fps=max(5, min(10, int(args.fps))),
            num_inference_steps=20,
        )
    frames = result.frames[0]
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    export_to_video(frames, str(out), fps=int(args.fps))
    meta = {
        "ok": True,
        "provider": "svd-xt",
        "model": str(root),
        "frames": len(frames),
        "fps": int(args.fps),
        "out": str(out),
        "device": device,
    }
    print(json.dumps(meta, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

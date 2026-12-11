#!/usr/bin/env python3
"""CLI for MiniMax-H3 Ref2VA (image + audio references)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--audio", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--prompt", default="")
    ap.add_argument("--seconds", type=float, default=6.0)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--ref2va", default="")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()

    # Local import so panel env without torch still loads h3_worker.status
    try:
        from app.video.h3_worker import ref2va_status
    except Exception:
        # when executed as script path
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from app.video.h3_worker import ref2va_status

    st = ref2va_status()
    if args.check:
        print(json.dumps(st, ensure_ascii=False))
        return 0 if st.get("ready") else 1
    if not st.get("ready"):
        print(json.dumps({"ok": False, "error": "ref2va_weights_incomplete", "ref2va": st}, ensure_ascii=False))
        return 2

    ref2va = Path(args.ref2va or st.get("ref2va") or "")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    seconds = max(5.0, min(15.0, float(args.seconds or 6)))
    # num_frames @ 24fps
    num_frames = int(round(seconds * 24))
    num_frames = max(120, min(360, num_frames))  # ~5–15s

    try:
        import torch
        from PIL import Image
        from diffusers.modular_pipelines import ModularPipeline
        from diffusers.modular_pipelines.minimax_h3 import (
            MiniMaxH3AudioReference,
            MiniMaxH3ImageReference,
        )
    except Exception as exc:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "h3_deps_missing",
                    "error_message": f"无法导入 MiniMax-H3 / diffusers：{exc}",
                },
                ensure_ascii=False,
            )
        )
        return 3

    try:
        pipe = ModularPipeline.from_pretrained(str(ref2va), trust_remote_code=True)
        if hasattr(pipe, "to"):
            pipe.to("cuda" if torch.cuda.is_available() else "cpu")
        references = [
            MiniMaxH3ImageReference.from_file(args.image),
            MiniMaxH3AudioReference.from_file(args.audio),
        ]
        result = pipe(
            prompt=args.prompt or "cinematic talking portrait, natural lip sync",
            references=references,
            num_frames=num_frames,
            generator=torch.Generator(device="cuda" if torch.cuda.is_available() else "cpu").manual_seed(
                int(args.seed or 0)
            ),
        )
        # Best-effort export — API shape may vary by diffusers build
        video = None
        if hasattr(result, "frames"):
            video = result.frames
        elif isinstance(result, dict) and "frames" in result:
            video = result["frames"]
        elif hasattr(result, "videos"):
            video = result.videos
        if video is None:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "error": "h3_no_frames",
                        "error_message": "H3 返回中没有可导出的帧；请检查 diffusers MiniMax-H3 API",
                    },
                    ensure_ascii=False,
                )
            )
            return 4
        # Prefer pipeline helper if any
        if hasattr(pipe, "export_to_video"):
            pipe.export_to_video(video, str(out), fps=24)
        else:
            from diffusers.utils import export_to_video

            frames = video[0] if isinstance(video, (list, tuple)) and video else video
            export_to_video(frames, str(out), fps=24)
        print(
            json.dumps(
                {
                    "ok": True,
                    "provider": "h3_ref2va",
                    "video_engine": "h3_ref2va",
                    "path": str(out),
                    "num_frames": num_frames,
                    "seconds": seconds,
                },
                ensure_ascii=False,
            )
        )
        return 0
    except Exception as exc:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "h3_ref2va_exception",
                    "error_message": str(exc)[:500],
                },
                ensure_ascii=False,
            )
        )
        return 5


if __name__ == "__main__":
    raise SystemExit(main())

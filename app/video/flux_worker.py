"""Standalone Flux.1-schnell worker — conda/ltx-venv python with torch+diffusers.

Usage:
  python -m app.video.flux_worker --out /tmp/a.png --prompt "..." [--seed 0]

跨进程 flock 小并发（AI_VIDEO_FLUX_CONCURRENCY，默认 4）；失败不留半截 PNG；OOM→rc3 硬停。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
os.environ.setdefault("HF_HOME", str(Path.home() / "Models" / "hf"))
os.environ.setdefault("TORCH_CUDNN_V8_API_DISABLED", "1")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--prompt", default="cinematic still")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--width", type=int, default=0)
    ap.add_argument("--height", type=int, default=0)
    ap.add_argument("--steps", type=int, default=4)
    ap.add_argument("--meta-out", default="")
    args = ap.parse_args()

    from app.video.flux_adapter import (
        acquire_flux_lock,
        flux_default_size,
        release_flux_lock,
        try_generate_flux,
    )

    dw, dh = flux_default_size()
    width = int(args.width) if int(args.width or 0) > 0 else dw
    height = int(args.height) if int(args.height or 0) > 0 else dh

    lock_fd = None
    try:
        try:
            lock_fd = acquire_flux_lock(
                timeout=float(os.environ.get("AI_VIDEO_FLUX_LOCK_TIMEOUT") or "180")
            )
        except TimeoutError:
            meta = {
                "ok": False,
                "provider": "flux-schnell",
                "error": "flux_oom:serial_busy_no_stack",
                "oom": True,
            }
            if args.meta_out:
                Path(args.meta_out).write_text(
                    json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            print(json.dumps({"ok": False, "error": meta["error"], "oom": True}))
            return 3

        from app.video.flux_adapter import flux_steps_hard

        # Flux.1-schnell：步数硬锁 ~4，忽略 CLI 加步提质
        meta = try_generate_flux(
            Path(args.out),
            prompt=args.prompt,
            seed=int(args.seed or 0),
            width=width,
            height=height,
            steps=flux_steps_hard(),
        )
        if meta is None:
            print(json.dumps({"ok": False, "error": "flux_weights_missing"}))
            return 2
        if args.meta_out:
            Path(args.meta_out).write_text(
                json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        print(
            json.dumps(
                {
                    "ok": bool(meta.get("ok")),
                    "provider": meta.get("provider"),
                    "error": meta.get("error"),
                    "oom": bool(meta.get("oom")),
                }
            )
        )
        if meta.get("oom"):
            return 3
        return 0 if meta.get("ok") else 1
    finally:
        release_flux_lock(lock_fd)


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[2]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    raise SystemExit(main())

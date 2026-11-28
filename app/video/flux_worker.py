"""Standalone Flux.1-schnell worker — conda python with torch+diffusers.

Usage:
  python -m app.video.flux_worker --out /tmp/a.png --prompt "..." [--seed 0]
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
    ap.add_argument("--width", type=int, default=1024)
    ap.add_argument("--height", type=int, default=576)
    ap.add_argument("--steps", type=int, default=4)
    ap.add_argument("--meta-out", default="")
    args = ap.parse_args()

    from app.video.flux_adapter import try_generate_flux

    meta = try_generate_flux(
        Path(args.out),
        prompt=args.prompt,
        seed=int(args.seed or 0),
        width=int(args.width),
        height=int(args.height),
        steps=int(args.steps),
    )
    if meta is None:
        print(json.dumps({"ok": False, "error": "flux_weights_missing"}))
        return 2
    if args.meta_out:
        Path(args.meta_out).write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": bool(meta.get("ok")), "provider": meta.get("provider"), "error": meta.get("error")}))
    return 0 if meta.get("ok") else 1


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[2]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    raise SystemExit(main())

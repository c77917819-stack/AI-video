"""Standalone SDXL worker — run with conda python that has torch+cuda+diffusers.

Usage:
  python -m app.video.sdxl_worker --out /tmp/a.png --prompt "..." [--ref /path/face.png]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
os.environ.setdefault("HF_HOME", str(Path.home() / "Models" / "hf"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--prompt", default="")
    ap.add_argument("--negative", default="")
    ap.add_argument("--title", default="")
    ap.add_argument("--seed", default="")
    ap.add_argument("--ref", action="append", default=[])
    ap.add_argument("--face-ids", default="")
    ap.add_argument("--ip-weight", type=float, default=0.60)
    ap.add_argument("--ip-required", action="store_true", default=False)
    ap.add_argument("--cast-ref", action="store_true", default=False)
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--meta-out", default="")
    args = ap.parse_args()

    from app.video.local_image import generate_sdxl_inline

    face_ids = [x for x in args.face_ids.split("|") if x]
    face_refs = []
    if args.ref and not face_ids:
        face_refs = [{"face_id": f"face_{i}", "name": f"char{i}", "ref_images": [r]} for i, r in enumerate(args.ref)]
    elif face_ids or args.ref:
        n = max(len(face_ids), len(args.ref))
        face_refs = [
            {
                "face_id": face_ids[i] if i < len(face_ids) else f"face_{i}",
                "name": face_ids[i] if i < len(face_ids) else f"char{i}",
                "ref_images": [args.ref[i]] if i < len(args.ref) else [],
            }
            for i in range(n)
        ]

    from app.video.prompt_guard import compose_negative_guard

    neg = compose_negative_guard(
        (args.negative or "").strip()
        or "blurry, low quality, watermark, text, deformed face, different person"
    )
    meta = generate_sdxl_inline(
        Path(args.out),
        prompt=args.prompt or args.title,
        negative=neg,
        title=args.title,
        seed=args.seed,
        face_refs=face_refs or None,
        ip_adapter={
            "enabled": True,
            "weight": args.ip_weight,
            "model": "ip-adapter-sdxl",
            "required": bool(args.ip_required),
            "cast_ref": bool(args.cast_ref),
        },
        video_root=None,
        width=args.width,
        height=args.height,
    )
    # absolute refs already in --ref
    if args.meta_out:
        Path(args.meta_out).write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": True, "provider": meta.get("provider"), "ip": meta.get("ip_adapter_applied")}))
    return 0


if __name__ == "__main__":
    # Ensure repo root on path
    root = Path(__file__).resolve().parents[2]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    raise SystemExit(main())

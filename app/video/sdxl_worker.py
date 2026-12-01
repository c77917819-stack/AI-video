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
    ap.add_argument("--ip-weight", type=float, default=0.75)
    ap.add_argument("--ip-required", action="store_true", default=False)
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--meta-out", default="")
    args = ap.parse_args()

    from app.video.local_image import generate_sdxl_inline

    face_ids = [x for x in args.face_ids.split("|") if x]
    face_refs = []
    # FaceID/IP：多张 --ref 属于同一角色（face + wardrobe），勿拆成 face_1/2/3 假人
    # 脸母版排前，供 generate_sdxl_inline 优先锁脸
    refs = list(args.ref or [])
    face_refs_sorted = sorted(
        refs,
        key=lambda r: (0 if ("_face" in Path(r).stem or str(r).endswith("_face.png")) else 1),
    )
    if face_ids and face_refs_sorted:
        face_refs = [
            {
                "face_id": face_ids[0],
                "name": face_ids[0],
                "ref_images": face_refs_sorted,
            }
        ]
        for fid in face_ids[1:]:
            face_refs.append({"face_id": fid, "name": fid, "ref_images": []})
    elif face_refs_sorted and not face_ids:
        face_refs = [
            {"face_id": "face_0", "name": "char0", "ref_images": face_refs_sorted}
        ]
    elif face_ids:
        face_refs = [{"face_id": fid, "name": fid, "ref_images": []} for fid in face_ids]

    neg = (args.negative or "").strip() or (
        "blurry, low quality, watermark, text, deformed face, different person"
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
            "ref_only_weight": args.ip_weight,
            "faceid_weight": max(float(args.ip_weight), 0.7),
            "model": "ip-adapter-sdxl",
            "required": bool(args.ip_required),
            "storyboard": True,
            "allow_sdxl_faceid": True,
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

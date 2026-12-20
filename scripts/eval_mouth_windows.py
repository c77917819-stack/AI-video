#!/usr/bin/env python3
"""口型窗口验收：0–0.7s vs 0.7–3.0s 嘴部帧差对比（验证画外音镜头是否闭嘴）。

用法:
  /data5/ai-video-torch26/bin/python scripts/eval_mouth_windows.py \
      old.mp4 new.mp4 --out mouth_windows.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
import numpy as np


def _mouth_series(video: Path, max_sec: float = 3.0) -> dict:
    from insightface.app import FaceAnalysis

    app = FaceAnalysis(name="buffalo_l", providers=["CPUExecutionProvider"])
    app.prepare(ctx_id=-1, det_size=(640, 640))
    cap = cv2.VideoCapture(str(video))
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 24.0)
    max_frames = int(round(max_sec * fps))
    prev_crop = None
    rows = []
    idx = 0
    while idx < max_frames:
        ok, frame = cap.read()
        if not ok:
            break
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        faces = app.get(frame)
        if not faces:
            rows.append({"frame": idx, "t": round(idx / fps, 3), "face": False, "mouth_diff": None})
            prev_crop = None
            idx += 1
            continue
        f = max(faces, key=lambda x: (x.bbox[2] - x.bbox[0]) * (x.bbox[3] - x.bbox[1]))
        x1, y1, x2, y2 = [float(v) for v in f.bbox]
        fw, fh = x2 - x1, y2 - y1
        mx1 = int(max(0, x1 + 0.18 * fw))
        mx2 = int(min(gray.shape[1], x2 - 0.18 * fw))
        my1 = int(max(0, y1 + 0.60 * fh))
        my2 = int(min(gray.shape[0], y2))
        if mx2 - mx1 < 2 or my2 - my1 < 2:
            rows.append({"frame": idx, "t": round(idx / fps, 3), "face": True, "mouth_diff": None})
            prev_crop = None
            idx += 1
            continue
        crop = cv2.resize(gray[my1:my2, mx1:mx2], (48, 24), interpolation=cv2.INTER_AREA)
        diff = None
        if prev_crop is not None:
            diff = float(np.abs(crop.astype(np.float32) - prev_crop.astype(np.float32)).mean())
        rows.append(
            {
                "frame": idx,
                "t": round(idx / fps, 3),
                "face": True,
                "mouth_diff": None if diff is None else round(diff, 3),
                "face_h_ratio": round(fh / float(gray.shape[0]), 4),
            }
        )
        prev_crop = crop
        idx += 1
    cap.release()

    def _stat(a: list[float]) -> dict:
        if not a:
            return {"n": 0}
        arr = np.asarray(a, dtype=np.float64)
        return {
            "n": int(arr.size),
            "mean": round(float(arr.mean()), 3),
            "median": round(float(np.median(arr)), 3),
            "p90": round(float(np.percentile(arr, 90)), 3),
            "max": round(float(arr.max()), 3),
        }

    diffs = [(r["t"], r["mouth_diff"]) for r in rows if r.get("mouth_diff") is not None]
    w1 = [v for t, v in diffs if t <= 0.72]
    w2 = [v for t, v in diffs if 0.72 < t <= 3.0]
    allv = [v for _, v in diffs]
    face_h = [r["face_h_ratio"] for r in rows if r.get("face_h_ratio")]
    return {
        "video": str(video),
        "fps": round(fps, 2),
        "frames_read": len(rows),
        "faces_present": int(sum(1 for r in rows if r.get("face"))),
        "mouth_diff_0_0.7": _stat(w1),
        "mouth_diff_0.7_3.0": _stat(w2),
        "mouth_diff_0_3.0": _stat(allv),
        "ratio_late_vs_early": round(
            (float(np.mean(w2)) / max(1e-6, float(np.mean(w1)))) if w1 and w2 else float("nan"), 3
        ),
        "face_h_ratio_mean": round(float(np.mean(face_h)), 4) if face_h else None,
        "face_h_ratio_first_last": [
            round(face_h[0], 4) if face_h else None,
            round(face_h[-1], 4) if face_h else None,
        ],
        "series": rows,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("videos", nargs="+")
    ap.add_argument("--labels", default="")
    ap.add_argument("--max-sec", type=float, default=3.0)
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    labels = [x.strip() for x in args.labels.split(",") if x.strip()]
    out: dict = {}
    for i, v in enumerate(args.videos):
        label = labels[i] if i < len(labels) else Path(v).parent.parent.name or str(i)
        out[label] = _mouth_series(Path(v), max_sec=args.max_sec)
    summary = {
        k: {kk: vv for kk, vv in v.items() if kk != "series"} for k, v in out.items()
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

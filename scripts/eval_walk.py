#!/usr/bin/env python3
"""走位镜头验收指标（walk_in / turn_around / stand_step）。

只做量化验收，不替代肉眼：
  - 人脸全程在画（detect 数 == 1）
  - 身份一致性：每帧人脸 embedding 与母版参考脸的 cosine 相似度
  - 背景稳定：静态角落 patch 帧间差
  - 真实身体运动：光流强度（整体 / 下半身/足部区域）与首尾帧差
  - 起终点连续性：人脸框中心位移、身高比例变化、是否出画
  - 音轨策略：decode_meta.json 的 h3_audio_discarded / audio_policy / env_corr

用法：
  /data5/ai-video-torch26/bin/python scripts/eval_walk.py \
      --mp4 ... --fitted ... --ref face.png --out metrics.json --sheet sheet.jpg
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import cv2
import numpy as np

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _cos(a: np.ndarray, b: np.ndarray) -> float:
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na <= 0 or nb <= 0:
        return float("nan")
    return float(np.dot(a / na, b / nb))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mp4", required=True)
    ap.add_argument("--fitted", default="")
    ap.add_argument("--ref", default="")
    ap.add_argument("--decode-meta", default="")
    ap.add_argument("--out", required=True)
    ap.add_argument("--sheet", default="")
    ap.add_argument("--max-frames", type=int, default=124)
    ap.add_argument("--scene-need", default="", help="walk_in/walk_out/turn_around/stand_up_sit_down")
    args = ap.parse_args()
    scene_need = str(args.scene_need or "").strip()
    if not scene_need:
        low = str(args.mp4).lower()
        for k in ("turn_around", "walk_out", "walk_in", "stand_step", "sit_down", "stand_up"):
            if k in low:
                scene_need = "turn_around" if k == "turn_around" else ("stand_up_sit_down" if k in ("stand_step", "sit_down", "stand_up") else k)
                break

    from insightface.app import FaceAnalysis

    app = FaceAnalysis(name="buffalo_l", providers=["CPUExecutionProvider"])
    app.prepare(ctx_id=-1, det_size=(640, 640))

    ref_emb = None
    if args.ref and Path(args.ref).is_file():
        img = cv2.imread(args.ref)
        faces = app.get(img)
        if faces:
            ref_emb = faces[0].normed_embedding

    cap = cv2.VideoCapture(args.mp4)
    if not cap.isOpened():
        raise SystemExit(f"cannot open {args.mp4}")
    frames = []
    idx = 0
    prev_gray = None
    flow_all: list[float] = []
    flow_lower: list[float] = []
    bg_diffs: list[float] = []
    prev_bg = None
    face_rows: list[dict] = []
    sims: list[float] = []
    n_missing = 0
    n_multi = 0
    h_frames: list[float] = []
    cx_list: list[float] = []
    cy_list: list[float] = []

    while idx < args.max_frames:
        ok, frame = cap.read()
        if not ok:
            break
        h, w = frame.shape[:2]
        frames.append(frame)
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        if prev_gray is not None:
            flow = cv2.calcOpticalFlowFarneback(prev_gray, gray, None, 0.5, 3, 15, 3, 5, 1.2, 0)
            mag = np.sqrt(flow[..., 0] ** 2 + flow[..., 1] ** 2)
            flow_all.append(float(mag.mean()))
            # 下半身/足部区域（画面下方 55%）
            flow_lower.append(float(mag[int(h * 0.45):].mean()))
            # 静态背景 patch：右上角 12% x 12%
            bg = frame[int(h * 0.03): int(h * 0.15), int(w * 0.85): int(w * 0.97)].astype(np.float32)
            if prev_bg is not None:
                bg_diffs.append(float(np.abs(bg - prev_bg).mean()))
            prev_bg = bg
        prev_gray = gray

        faces = app.get(frame)
        if len(faces) == 0:
            n_missing += 1
        elif len(faces) > 1:
            n_multi += 1
        if faces:
            f0 = max(faces, key=lambda f: (f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1]))
            x1, y1, x2, y2 = [float(v) for v in f0.bbox]
            fh = y2 - y1
            fw = x2 - x1
            h_frames.append(fh / float(h))
            cx_list.append((x1 + x2) / 2.0 / w)
            cy_list.append((y1 + y2) / 2.0 / h)
            sim = None
            if ref_emb is not None:
                sim = _cos(np.asarray(f0.normed_embedding, dtype=np.float32), ref_emb)
                sims.append(sim)
            yaw = None
            try:
                pose = getattr(f0, "pose", None)
                if pose is not None and len(pose) >= 3:
                    yaw = round(float(pose[2]), 2)
            except Exception:
                yaw = None
            face_rows.append(
                {
                    "frame": idx,
                    "face_h_ratio": round(fh / float(h), 4),
                    "face_bbox": [round(x1, 1), round(y1, 1), round(x2, 1), round(y2, 1)],
                    "cx": round(cx_list[-1], 4),
                    "cy": round(cy_list[-1], 4),
                    "sim": None if sim is None else round(sim, 4),
                    "yaw": yaw,
                }
            )
        idx += 1
    cap.release()
    n = len(frames)
    if n == 0:
        raise SystemExit("no frames decoded")

    def _pct(a: list[float], q: float) -> float | None:
        if not a:
            return None
        return round(float(np.percentile(a, q)), 4)

    first_last_frame = float(np.abs(frames[-1].astype(np.float32) - frames[0].astype(np.float32)).mean())
    mid_frame = float(np.abs(frames[n // 2].astype(np.float32) - frames[0].astype(np.float32)).mean())

    decode_meta = {}
    if args.decode_meta and Path(args.decode_meta).is_file():
        decode_meta = json.loads(Path(args.decode_meta).read_text(encoding="utf-8"))
    else:
        side = Path(args.mp4).with_name("decode_meta.json")
        if side.is_file():
            decode_meta = json.loads(side.read_text(encoding="utf-8"))

    out = {
        "mp4": args.mp4,
        "frames": n,
        "faces_present_frames": len(face_rows),
        "faces_missing_frames": n_missing,
        "frames_with_multi_faces": n_multi,
        "face_h_ratio_mean": round(float(np.mean(h_frames)), 4) if h_frames else None,
        "face_h_ratio_min": round(float(np.min(h_frames)), 4) if h_frames else None,
        "face_h_ratio_max": round(float(np.max(h_frames)), 4) if h_frames else None,
        "face_h_change_last_first": round(float(h_frames[-1] / max(h_frames[0], 1e-6)), 3) if h_frames else None,
        "center_x_ratio_range": [round(min(cx_list), 4), round(max(cx_list), 4)] if cx_list else None,
        "center_y_ratio_range": [round(min(cy_list), 4), round(max(cy_list), 4)] if cy_list else None,
        "identity_sim_mean": round(float(np.mean(sims)), 4) if sims else None,
        "identity_sim_min": round(float(np.min(sims)), 4) if sims else None,
        "identity_sim_p10": _pct(sims, 10),
        "identity_sim_frames_below_055": int(sum(1 for s in sims if s < 0.55)),
        "background_patch_mean_abs_diff": _pct(bg_diffs, 50),
        "optical_flow_mean_all": round(float(np.mean(flow_all)), 3) if flow_all else None,
        "optical_flow_p90_all": _pct(flow_all, 90),
        "optical_flow_mean_lower_body": round(float(np.mean(flow_lower)), 3) if flow_lower else None,
        "optical_flow_p90_lower_body": _pct(flow_lower, 90),
        "frame_diff_first_last": round(first_last_frame, 3),
        "frame_diff_first_mid": round(mid_frame, 3),
        "audio": {
            k: decode_meta.get(k)
            for k in (
                "ok",
                "pin",
                "audio_policy",
                "configured_audio_policy",
                "h3_audio_discarded",
                "env_corr_h3_vs_fitted",
                "env_corr_mux_vs_fitted",
                "harness_audio_policy",
                "audio_source",
            )
            if k in decode_meta
        },
        "face_track": face_rows,
        "scene_need": scene_need,
    }
    try:
        from app.video.walk_gate import walk_acceptance

        out["acceptance"] = walk_acceptance(out, scene_need=scene_need)
    except Exception as exc:  # 验收闸门异常不影响指标落盘
        out["acceptance"] = {"error": f"{type(exc).__name__}: {exc}"[:200]}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in out.items() if k != "face_track"}, ensure_ascii=False, indent=2))

    if args.sheet:
        sel = [0, n // 4, n // 2, (3 * n) // 4, n - 1]
        thumbs = []
        for i in sel:
            fr = cv2.resize(frames[i], (560, 320))
            cv2.putText(fr, f"frame {i}", (10, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 0), 2)
            thumbs.append(fr)
        top = np.hstack(thumbs[:3])
        bot = np.hstack(thumbs[2:5])
        sheet = np.vstack([top, bot])
        Path(args.sheet).parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(args.sheet, sheet)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

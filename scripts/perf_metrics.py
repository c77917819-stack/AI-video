#!/usr/bin/env python3
"""成片表演验收指标（用 /data5/ai-video-torch26/bin/python 运行，需要 cv2/insightface/numpy）。

测量项（对应「脸动身不动 / 静态人偶 / 只有说话人嘴动 / 串脸」验收）：
- faces_per_frame / max_faces：是否出现双脸、串脸、多脸
- face_height_ratio / face_area_ratio：脸占屏（closeup 可高；small_action 目标 30%-50%）
- face_cos_ref：主角（最大脸）与定妆参考图的 InsightFace 余弦相似度（动作镜头可放宽）
- lip_motion_corr_audio：嘴部区域帧差与音频包络的相关系数（口型是否跟声音显著相关）
- body_motion_energy / moving_pixel_ratio：脸部以下上半身/手部区域的光流能量（不再像静态人偶）
- background_diff：画面边缘背景帧差均值（背景稳定不闪）
- speaker_lips_only（多人）：非说话人脸部区域嘴部运动相对说话人的比例（人工复核辅助）

用法：
    python scripts/perf_metrics.py --video clip.mp4 --ref face.png [--ref2 ...] --out metrics.json
"""

from __future__ import annotations

import argparse
import json
import subprocess
import wave
from pathlib import Path

import cv2
import numpy as np


def _audio_envelope(wav_path: Path, fps: float, n_frames: int) -> np.ndarray | None:
    if not wav_path or not wav_path.is_file():
        return None
    try:
        with wave.open(str(wav_path), "rb") as w:
            sr = w.getframerate()
            ch = w.getnchannels()
            sw = w.getsampwidth()
            raw = w.readframes(w.getnframes())
        if sw != 2:
            return None
        data = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        if ch > 1:
            data = data.reshape(-1, ch).mean(axis=1)
        env = np.zeros(n_frames, dtype=np.float32)
        for i in range(n_frames):
            t0 = int(i / fps * sr)
            t1 = int((i + 1) / fps * sr)
            seg = data[t0:t1]
            env[i] = float(np.sqrt(np.mean(seg * seg))) if seg.size else 0.0
        return env
    except Exception:
        return None


def _insight_app():
    from insightface.app import FaceAnalysis

    app = FaceAnalysis(name="buffalo_l", providers=["CPUExecutionProvider"])
    app.prepare(ctx_id=-1, det_size=(640, 640))
    return app


def _lip_open_series(frames: list) -> np.ndarray:
    """逐帧主脸嘴部张开度（insightface 3D68 内唇点距离 / 眼距）。

    相比「嘴部框帧差」，这个量不随推镜/头动变化：推镜只改变眼距和唇距的
    缩放比例，归一化后不变；闭口时上下内唇间距接近 0，能直接区分「说话
    张口」和「静音闭嘴」。多人镜头如果最大脸不是说话人，需另用身份跟踪脚本。
    """
    try:
        from insightface.app import FaceAnalysis

        app = FaceAnalysis(
            name="buffalo_l",
            providers=["CPUExecutionProvider"],
            allowed_modules=["detection", "landmark_3d_68"],
        )
        app.prepare(ctx_id=-1, det_size=(480, 480))
        out = []
        for fr in frames:
            faces = app.get(cv2.cvtColor(fr, cv2.COLOR_BGR2RGB))
            if not faces:
                out.append(np.nan)
                continue
            f = max(faces, key=lambda x: (x.bbox[2] - x.bbox[0]) * (x.bbox[3] - x.bbox[1]))
            pts = getattr(f, "landmark_3d_68", None)
            if pts is None:
                out.append(np.nan)
                continue
            up = (pts[62, :2] + pts[63, :2]) / 2.0
            lo = (pts[65, :2] + pts[66, :2]) / 2.0
            iod = float(np.linalg.norm(pts[36, :2] - pts[45, :2]))
            out.append(float(np.linalg.norm(up - lo)) / (iod + 1e-9))
        return np.asarray(out, dtype=np.float64)
    except Exception:
        return np.asarray([], dtype=np.float64)


def _fill_nan(x: np.ndarray) -> np.ndarray:
    x = np.asarray(x, dtype=np.float64)
    good = ~np.isnan(x)
    if not good.any():
        return np.zeros_like(x)
    idx = np.arange(x.size)
    return np.interp(idx, idx[good], x[good])


def _detrend(x: np.ndarray) -> np.ndarray:
    x = np.asarray(x, dtype=np.float64)
    if x.size < 4:
        return x - x.mean()
    t = np.arange(x.size)
    return x - np.polyval(np.polyfit(t, x, 2), t)


def _corr(a: np.ndarray, b: np.ndarray) -> float | None:
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    n = min(a.size, b.size)
    a, b = a[:n], b[:n]
    if n < 4 or a.std() < 1e-9 or b.std() < 1e-9:
        return None
    return float(np.corrcoef(a, b)[0, 1])


def _embed_face(app, img_rgb: np.ndarray) -> np.ndarray | None:
    try:
        faces = app.get(img_rgb)
    except Exception:
        return None
    if not faces:
        return None
    f = max(faces, key=lambda x: (x.bbox[2] - x.bbox[0]) * (x.bbox[3] - x.bbox[1]))
    emb = getattr(f, "normed_embedding", None)
    if emb is None:
        emb = getattr(f, "embedding", None)
    if emb is None:
        return None
    emb = np.asarray(emb, dtype=np.float32)
    n = float(np.linalg.norm(emb) + 1e-8)
    return emb / n


def analyze(video: Path, refs: list[Path], wav_path: Path | None, out_dir: Path | None = None) -> dict:
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        return {"ok": False, "error": f"cannot_open:{video}"}
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 24.0)
    n_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    frames = []
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        frames.append(fr)
    cap.release()
    if not frames:
        return {"ok": False, "error": "no_frames"}
    n = len(frames)
    h, w = frames[0].shape[:2]

    app = _insight_app()
    ref_embs = []
    for rp in refs:
        if not rp or not Path(rp).is_file():
            continue
        bgr = cv2.imread(str(rp))
        if bgr is None:
            continue
        e = _embed_face(app, cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
        if e is not None:
            ref_embs.append((str(rp), e))

    step = max(1, n // 24)  # ~24 个采样帧做脸检测
    face_samples = []
    for idx in range(0, n, step):
        fr = frames[idx]
        rgb = cv2.cvtColor(fr, cv2.COLOR_BGR2RGB)
        try:
            faces = app.get(rgb)
        except Exception:
            faces = []
        boxes = []
        for f in faces:
            x1, y1, x2, y2 = [float(v) for v in f.bbox[:4]]
            boxes.append({"bbox": [x1, y1, x2, y2], "score": float(getattr(f, "det_score", 0.0) or 0.0)})
        boxes.sort(key=lambda b: (b["bbox"][2] - b["bbox"][0]) * (b["bbox"][3] - b["bbox"][1]), reverse=True)
        main = boxes[0] if boxes else None
        cos = None
        if main is not None and ref_embs:
            # 用最大脸重新取 embedding
            target_box = main["bbox"]
            best = None
            for f in faces or []:
                x1, y1, x2, y2 = [float(v) for v in f.bbox[:4]]
                if abs(x1 - target_box[0]) < 2 and abs(y1 - target_box[1]) < 2:
                    emb = getattr(f, "normed_embedding", None)
                    if emb is None:
                        emb = getattr(f, "embedding")
                    if emb is not None:
                        emb = np.asarray(emb, dtype=np.float32)
                        emb = emb / (np.linalg.norm(emb) + 1e-8)
                        best = max(float(np.dot(emb, re)) for _, re in ref_embs)
                    break
            cos = best
        fh = ((main["bbox"][3] - main["bbox"][1]) / h) if main else 0.0
        fw = ((main["bbox"][2] - main["bbox"][0]) / w) if main else 0.0
        face_samples.append(
            {
                "frame": idx,
                "t": round(idx / fps, 3),
                "count": len(boxes),
                "main_bbox": main["bbox"] if main else None,
                "face_height_ratio": round(fh, 4),
                "face_width_ratio": round(fw, 4),
                "face_area_ratio": round(fh * fw, 4),
                "face_cos_ref": round(cos, 4) if cos is not None else None,
            }
        )

    # 光流 / 帧差：脸部区域（表情/嘴）、脸部以下中景（上半身/手）、四周背景
    gray_prev = cv2.cvtColor(frames[0], cv2.COLOR_BGR2GRAY)
    face_region_lip = None
    body_mask = None
    bg_mask = None
    # 用采样帧的主脸 bbox 线性插值逐帧跟踪，不能拿首帧 bbox 锁死：
    # H3 很容易做推镜，首帧嘴框到后半段会漂到脖子/胸口，lip_diff 就量到身体动作了。
    first_face = next((s["main_bbox"] for s in face_samples if s.get("main_bbox")), None)
    valid_boxes = [(s["frame"], s["main_bbox"]) for s in face_samples if s.get("main_bbox")]

    def _tracked_bbox(frame_idx: int):
        if not valid_boxes:
            return None
        if frame_idx <= valid_boxes[0][0]:
            return valid_boxes[0][1]
        if frame_idx >= valid_boxes[-1][0]:
            return valid_boxes[-1][1]
        for (f0, b0), (f1, b1) in zip(valid_boxes, valid_boxes[1:]):
            if f0 <= frame_idx <= f1:
                t = (frame_idx - f0) / max(1, f1 - f0)
                return [b0[k] * (1 - t) + b1[k] * t for k in range(4)]
        return valid_boxes[-1][1]

    def _lip_box_for(bbox):
        fx1, fy1, fx2, fy2 = bbox
        fw_, fh_ = fx2 - fx1, fy2 - fy1
        mx1, mx2 = int(fx1 + 0.25 * fw_), int(fx2 - 0.25 * fw_)
        my1, my2 = int(fy1 + 0.62 * fh_), int(fy2 + 0.05 * fh_)
        mx1, mx2 = max(0, min(w - 1, mx1)), max(0, min(w, mx2))
        my1, my2 = max(0, min(h - 1, my1)), max(0, min(h, my2))
        return (mx1, my1, mx2, my2)

    if first_face:
        fx1, fy1, fx2, fy2 = first_face
        fw_, fh_ = fx2 - fx1, fy2 - fy1
        bx1, by1, bx2, by2 = int(max(0, fx1 - 0.6 * fw_)), int(min(h, fy2)), int(min(w, fx2 + 0.6 * fw_)), h
        body_region = (bx1, by1, bx2, by2)
        bg_region = (0, 0, w, max(1, int(h * 0.12)))
    else:
        body_region = (int(w * 0.2), int(h * 0.5), int(w * 0.8), h)
        bg_region = (0, 0, w, max(1, int(h * 0.12)))

    def _roi_mean(arr, reg):
        x1, y1, x2, y2 = reg
        sub = arr[y1:y2, x1:x2]
        return float(sub.mean()) if sub.size else 0.0

    lip_diff = []
    body_flow = []
    bg_diff = []
    face_diff = []
    moving_px = []
    for i in range(1, n):
        g = cv2.cvtColor(frames[i], cv2.COLOR_BGR2GRAY)
        diff = cv2.absdiff(g, gray_prev).astype(np.float32)
        flow = cv2.calcOpticalFlowFarneback(gray_prev, g, None, 0.5, 3, 15, 3, 5, 1.2, 0)
        mag = np.sqrt(flow[..., 0] ** 2 + flow[..., 1] ** 2)
        bbox = _tracked_bbox(i)
        if bbox is not None:
            lip_region = _lip_box_for(bbox)
            face_region_reg = tuple(int(v) for v in bbox)
        else:
            lip_region = (int(w * 0.4), int(h * 0.35), int(w * 0.6), int(h * 0.5))
            face_region_reg = (0, 0, w, h)
        lip_diff.append(_roi_mean(diff, lip_region))
        face_diff.append(_roi_mean(diff, face_region_reg))
        body_flow.append(_roi_mean(mag, body_region))
        bg_diff.append(_roi_mean(diff, bg_region))
        sub_mag = mag[body_region[1]:body_region[3], body_region[0]:body_region[2]]
        moving_px.append(float((sub_mag > 0.8).mean()) if sub_mag.size else 0.0)
        gray_prev = g

    env = _audio_envelope(wav_path, fps, n) if wav_path else None
    lip_corr = None
    lip_open = None
    if env is not None and len(lip_diff) == n - 1:
        ld = np.asarray(lip_diff, dtype=np.float32)
        ev = env[1:n]
        c = _corr(ld, ev)
        lip_corr = c

    # 关键点嘴型张开度：不受推镜/头动干扰的同步指标
    if env is not None:
        open_series = _lip_open_series(frames)
        if open_series.size == n:
            tracked = np.isfinite(open_series)
            si = _fill_nan(open_series)
            raw = _corr(env, si)
            det = _corr(_detrend(env), _detrend(si))
            best_lag, best_corr = 0, raw or 0.0
            for lag in range(-4, 5):
                if lag > 0:
                    a_, b_ = env[:-lag], si[lag:]
                elif lag < 0:
                    a_, b_ = env[-lag:], si[:lag]
                else:
                    a_, b_ = env, si
                c_ = _corr(a_, b_)
                if c_ is not None and abs(c_) > abs(best_corr):
                    best_lag, best_corr = lag, c_
            # 打乱音频时间的零假设显著性
            z = None
            if det is not None:
                de, ds = _detrend(env), _detrend(si)
                rng = np.random.default_rng(0)
                null = []
                for _ in range(200):
                    k = int(rng.integers(8, max(9, n - 8)))
                    c_ = _corr(np.roll(de, k), ds)
                    if c_ is not None:
                        null.append(c_)
                if len(null) > 5:
                    sd = float(np.std(null)) + 1e-9
                    z = round((det - float(np.mean(null))) / sd, 2)
            thr = max(1e-4, 0.15 * float(np.max(env)))
            act = env > thr
            active_mean = float(si[act].mean()) if act.any() else None
            silent_mean = float(si[~act].mean()) if (~act).any() else None
            lip_open = {
                "frames_tracked": int(tracked.sum()),
                "open_audio_corr": round(raw, 3) if raw is not None else None,
                "open_audio_corr_detrended": round(det, 3) if det is not None else None,
                "open_best_lag": int(best_lag),
                "open_best_corr": round(float(best_corr), 3),
                "open_z_vs_null": z,
                "open_active_mean": round(active_mean, 4) if active_mean is not None else None,
                "open_silence_mean": round(silent_mean, 4) if silent_mean is not None else None,
                "open_active_silence_ratio": round(active_mean / (silent_mean + 1e-9), 2)
                if active_mean is not None and silent_mean is not None else None,
            }

    counts = [s["count"] for s in face_samples]
    cos_vals = [s["face_cos_ref"] for s in face_samples if s["face_cos_ref"] is not None]
    heights = [s["face_height_ratio"] for s in face_samples if s["face_height_ratio"]]
    areas = [s["face_area_ratio"] for s in face_samples if s["face_area_ratio"]]

    result = {
        "ok": True,
        "video": str(video),
        "fps": round(fps, 2),
        "frames": n,
        "seconds": round(n / fps, 2),
        "width": w,
        "height": h,
        "faces": {
            "samples": len(face_samples),
            "min_count": min(counts) if counts else 0,
            "max_count": max(counts) if counts else 0,
            "mean_count": round(float(np.mean(counts)), 3) if counts else 0.0,
            "duplicate_face": bool(max(counts) > 1) if counts else False,
            "mean_face_cos_ref": round(float(np.mean(cos_vals)), 4) if cos_vals else None,
            "min_face_cos_ref": round(float(np.min(cos_vals)), 4) if cos_vals else None,
        },
        "framing": {
            "mean_face_height_ratio": round(float(np.mean(heights)), 4) if heights else None,
            "mean_face_area_ratio": round(float(np.mean(areas)), 4) if areas else None,
            "min_face_height_ratio": round(float(np.min(heights)), 4) if heights else None,
            "max_face_height_ratio": round(float(np.max(heights)), 4) if heights else None,
        },
        "motion": {
            "lip_diff_mean": round(float(np.mean(lip_diff)), 4) if lip_diff else None,
            "face_diff_mean": round(float(np.mean(face_diff)), 4) if face_diff else None,
            "body_flow_mean": round(float(np.mean(body_flow)), 4) if body_flow else None,
            "body_moving_pixel_ratio": round(float(np.mean(moving_px)), 4) if moving_px else None,
            "body_to_face_motion_ratio": round(
                float(np.mean(body_flow) / (np.mean(face_diff) + 1e-6)), 4
            ) if body_flow and face_diff else None,
            "background_diff_mean": round(float(np.mean(bg_diff)), 4) if bg_diff else None,
            "lip_audio_corr": round(lip_corr, 4) if lip_corr is not None else None,
            "lip_landmark": lip_open,
        },
        "face_samples": face_samples,
    }
    # 静态人偶判定：身体区域几乎不动
    result["static_mannequin"] = bool(
        (result["motion"]["body_moving_pixel_ratio"] or 0) < 0.01
        and (result["motion"]["body_flow_mean"] or 0) < 0.12
    )
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        # 抽 4 帧存图，供人工复核（手部畸形/串脸）
        for k, frac in enumerate((0.05, 0.35, 0.65, 0.95)):
            idx = min(n - 1, max(0, int(frac * (n - 1))))
            cv2.imwrite(str(out_dir / f"frame_{k}_{idx:04d}.jpg"), frames[idx])
    return result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--ref", action="append", default=[])
    ap.add_argument("--audio", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--out-dir", default="")
    args = ap.parse_args()
    res = analyze(
        Path(args.video),
        [Path(r) for r in args.ref],
        Path(args.audio) if args.audio else None,
        Path(args.out_dir) if args.out_dir else None,
    )
    text = json.dumps(res, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

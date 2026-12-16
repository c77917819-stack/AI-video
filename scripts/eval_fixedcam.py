"""固定机位单条验收：多人/单人在画率、脸占比稳定性、逐人 3D68 唇动、背景稳定与音轨核对。"""

from __future__ import annotations

import argparse
import json
import sys
import wave
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from perf_metrics import _audio_envelope, _corr, _detrend, _fill_nan


def _aperture(face) -> float:
    pts = getattr(face, "landmark_3d_68", None)
    if pts is None:
        return float("nan")
    up = (pts[62, :2] + pts[63, :2]) / 2.0
    lo = (pts[65, :2] + pts[66, :2]) / 2.0
    iod = float(np.linalg.norm(pts[36, :2] - pts[45, :2]))
    return float(np.linalg.norm(up - lo)) / (iod + 1e-9)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mp4", required=True)
    ap.add_argument("--fitted", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--sheet", default="")
    ap.add_argument("--expect", type=int, default=1)
    args = ap.parse_args()

    from insightface.app import FaceAnalysis

    mp4 = Path(args.mp4)
    fitted = Path(args.fitted)
    cap = cv2.VideoCapture(str(mp4))
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 24.0)
    frames = []
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        frames.append(fr)
    cap.release()
    if not frames:
        print("no frames")
        return 1
    n = len(frames)
    h, w = frames[0].shape[:2]

    app = FaceAnalysis(
        name="buffalo_l",
        providers=["CPUExecutionProvider"],
        allowed_modules=["detection", "landmark_3d_68"],
    )
    app.prepare(ctx_id=-1, det_size=(640, 640))

    expect = args.expect
    slots = ["center"] if expect == 1 else ["left", "center", "right"]
    tracks = {
        s: {
            "present": [],
            "cx": [],
            "cy": [],
            "bw": [],
            "bh": [],
            "aperture": [],
            "eye_dist": [],
            "roi": [],
        }
        for s in slots
    }
    n_faces_series = []
    prev_slots: dict[str, tuple[float, float]] = {}

    for i, fr in enumerate(frames):
        rgb = cv2.cvtColor(fr, cv2.COLOR_BGR2RGB)
        faces = app.get(rgb)
        n_faces_series.append(len(faces))
        gray = cv2.cvtColor(fr, cv2.COLOR_BGR2GRAY)
        boxes = []
        for f in faces:
            x1, y1, x2, y2 = [float(v) for v in f.bbox]
            # 嘴部 ROI 活动度（对侧脸/转头鲁棒）：以 5 点 kps 的嘴部左右角为中心
            roi = None
            try:
                k = f.kps
                cx = (k[3][0] + k[4][0]) / 2.0
                cy = (k[3][1] + k[4][1]) / 2.0
                rx = max(6, int((x2 - x1) * 0.42))
                ry = max(5, int((y2 - y1) * 0.12))
                rx1 = max(0, int(cx - rx)); rx2 = min(w, int(cx + rx))
                ry1 = max(0, int(cy - ry)); ry2 = min(h, int(cy + ry))
                roi = cv2.resize(gray[ry1:ry2, rx1:rx2], (48, 32)).astype(np.float32)
            except Exception:
                roi = np.zeros((32, 48), dtype=np.float32)
            boxes.append({"cx": (x1 + x2) / 2, "cy": (y1 + y2) / 2, "bw": x2 - x1, "bh": y2 - y1, "f": f, "roi": roi})
        assigned: dict[str, dict] = {}
        if expect == 1:
            if boxes:
                assigned["center"] = max(boxes, key=lambda b: b["bw"] * b["bh"])
        else:
            boxes_sorted = sorted(boxes, key=lambda b: b["cx"])
            if len(boxes_sorted) >= expect:
                # 先按 x 排序，再就近匹配上一帧槽位（通常每帧 3 张脸）
                if len(boxes_sorted) == expect:
                    for s, b in zip(slots, boxes_sorted):
                        assigned[s] = b
                else:
                    # 多于 3 张脸：取三个最大且不重叠的（这里直接取面积前三再排序）
                    top = sorted(boxes_sorted, key=lambda b: b["bw"] * b["bh"], reverse=True)[:expect]
                    for s, b in zip(slots, sorted(top, key=lambda b: b["cx"])):
                        assigned[s] = b
            elif prev_slots:
                # 少于 3 张脸：能匹配的保留，缺失槽位记录为空
                used = set()
                for s, b in zip(slots, boxes_sorted):
                    # 最近槽位
                    best = None
                    for ps, (px, py) in prev_slots.items():
                        if ps in assigned:
                            continue
                        d = abs(b["cx"] - px) + 0.2 * abs(b["cy"] - py)
                        if best is None or d < best[0]:
                            best = (d, ps)
                    if best and best[0] < w * 0.18:
                        assigned[best[1]] = b
                        used.add(best[1])
        for s in slots:
            b = assigned.get(s)
            t = tracks[s]
            if b is None:
                t["present"].append(0)
                t["cx"].append(np.nan)
                t["cy"].append(np.nan)
                t["bw"].append(np.nan)
                t["bh"].append(np.nan)
                t["aperture"].append(np.nan)
                t["eye_dist"].append(np.nan)
                t["roi"].append(np.zeros((32, 48), dtype=np.float32))
            else:
                t["present"].append(1)
                t["cx"].append(b["cx"])
                t["cy"].append(b["cy"])
                t["bw"].append(b["bw"])
                t["bh"].append(b["bh"])
                pts = getattr(b["f"], "landmark_3d_68", None)
                ed = float(np.linalg.norm(pts[36, :2] - pts[45, :2])) if pts is not None else float("nan")
                t["eye_dist"].append(ed)
                t["aperture"].append(_aperture(b["f"]))
                t["roi"].append(b["roi"] if b["roi"] is not None else np.zeros((32, 48), dtype=np.float32))
                prev_slots[s] = (b["cx"], b["cy"])

    env = _audio_envelope(fitted, fps, n)
    if env is None:
        env = np.zeros(n, dtype=np.float32)

    # 背景稳定：四角 patch 与首帧的平均绝对差（0-255）
    p = max(8, int(min(h, w) * 0.10))
    patches = [
        (0, 0, p, p),
        (0, w - p, p, w),
        (h - p, 0, h, p),
        (h - p, w - p, h, w),
    ]
    bg_diffs = []
    f0 = frames[0].astype(np.float32)
    for i in range(0, n, 4):
        fi = frames[i].astype(np.float32)
        d = float(np.mean([np.abs(fi[y1:y2, x1:x2] - f0[y1:y2, x1:x2]).mean() for (y1, x1, y2, x2) in patches]))
        bg_diffs.append(d)

    report = {
        "mp4": str(mp4),
        "fps": round(fps, 3),
        "frames": n,
        "size": [w, h],
        "expected_faces": expect,
        "face_count_mean": round(float(np.mean(n_faces_series)), 3),
        "face_count_min": int(np.min(n_faces_series)),
        "frames_with_expected_faces": int(sum(1 for c in n_faces_series if c >= expect)),
        "background_patch_mean_abs_diff": {
            "median": round(float(np.median(bg_diffs)), 3),
            "max": round(float(np.max(bg_diffs)), 3),
            "at_last_sample": round(float(bg_diffs[-1]), 3),
        },
        "slots": {},
    }
    for s in slots:
        t = tracks[s]
        pres = int(sum(t["present"]))
        pres_ratio = pres / n
        ap = np.asarray(t["aperture"], dtype=np.float64)
        ap_f = _fill_nan(ap)
        active_mask = env > (np.percentile(env, 60) if np.any(env > 1e-3) else 0.0)
        silent_mask = env < max(1e-3, float(np.percentile(env, 20)))
        ap_active = float(np.mean(ap_f[active_mask])) if active_mask.any() else float("nan")
        ap_silent = float(np.mean(ap_f[silent_mask])) if silent_mask.any() else float("nan")
        corr = _corr(ap_f, _fill_nan(env))
        corr_dt = _corr(_detrend(ap_f), _detrend(_fill_nan(env)))
        bh = np.asarray(t["bh"], dtype=np.float64)
        bw = np.asarray(t["bw"], dtype=np.float64)
        cx = np.asarray(t["cx"], dtype=np.float64)
        cy = np.asarray(t["cy"], dtype=np.float64)
        good = ~np.isnan(bh)
        bh_g = bh[good]
        bw_g = bw[good]
        cx_g = cx[good]
        cy_g = cy[good]
        ed = np.asarray(t["eye_dist"], dtype=np.float64)
        ed_g = ed[~np.isnan(ed)]
        eye_over_bw = float(ed_g.mean() / bw_g.mean()) if (ed_g.size and bw_g.size) else float("nan")
        X = np.stack(t["roi"])
        fd = np.abs(np.diff(X, axis=0)).mean(axis=(1, 2))
        fd = np.concatenate([[0.0], fd])
        tstd = float(X.std(axis=0).mean())
        active_m = env > (np.percentile(env, 60) if np.any(env > 1e-3) else 0.0)
        silent_m = env < max(1e-3, float(np.percentile(env, 20)))
        fd_active = float(fd[active_m].mean()) if active_m.any() else float("nan")
        fd_silent = float(fd[silent_m].mean()) if silent_m.any() else float("nan")
        # 侧脸/大转头时 3D68 眼距会塌缩，内唇距/眼距失真；眼距/脸宽 < 0.20 标不可靠
        reliable = bool(eye_over_bw >= 0.20) if eye_over_bw == eye_over_bw else False
        report["slots"][s] = {
            "present_frames": pres,
            "present_ratio": round(pres_ratio, 4),
            "face_h_px": {"mean": round(float(bh_g.mean()), 2), "min": round(float(bh_g.min()), 2), "max": round(float(bh_g.max()), 2)} if bh_g.size else None,
            "face_h_ratio_of_frame": round(float(bh_g.mean() / h), 4) if bh_g.size else None,
            "face_h_change_ratio_last_first": round(float(bh_g[-1] / bh_g[0]), 3) if (bh_g.size and bh_g[0] > 1) else None,
            "bbox_w_std_px": round(float(bw_g.std()), 2) if bw_g.size else None,
            "bbox_cx_std_px": round(float(cx_g.std()), 2) if cx_g.size else None,
            "bbox_cy_std_px": round(float(cy_g.std()), 2) if cy_g.size else None,
            "bbox_cx_range_px": [round(float(cx_g.min()), 1), round(float(cx_g.max()), 1)] if cx_g.size else None,
            "lip_aperture_mean": round(float(ap_f.mean()), 5),
            "lip_aperture_std": round(float(ap_f.std()), 5),
            "lip_aperture_max": round(float(ap_f.max()), 5),
            "lip_active_mean": round(ap_active, 5) if ap_active == ap_active else None,
            "lip_silent_mean": round(ap_silent, 5) if ap_silent == ap_silent else None,
            "lip_active_silence_ratio": round(ap_active / ap_silent, 3) if (ap_active == ap_active and ap_silent == ap_silent and ap_silent > 1e-9) else None,
            "lip_env_corr": round(corr, 4) if corr is not None else None,
            "lip_env_corr_detrended": round(corr_dt, 4) if corr_dt is not None else None,
            "landmark_eye_dist_over_face_w": round(eye_over_bw, 3) if eye_over_bw == eye_over_bw else None,
            "landmark_3d68_reliable": reliable,
            "mouth_roi_temporal_std": round(tstd, 3),
            "mouth_roi_frame_diff_mean": round(float(fd.mean()), 3),
            "mouth_roi_active_frame_diff": round(fd_active, 3) if fd_active == fd_active else None,
            "mouth_roi_silent_frame_diff": round(fd_silent, 3) if fd_silent == fd_silent else None,
            "mouth_roi_active_silence_ratio": round(fd_active / fd_silent, 3) if (fd_active == fd_active and fd_silent == fd_silent and fd_silent > 1e-9) else None,
            "mouth_roi_corr_env": round(_corr(_detrend(fd), _detrend(_fill_nan(env))), 4) if _corr(_detrend(fd), _detrend(_fill_nan(env))) is not None else None,
        }

    out = Path(args.out) if args.out else mp4.with_suffix(".eval.json")
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.sheet:
        idxs = [int(round(i * (n - 1) / 7)) for i in range(8)]
        thumbs = []
        for i in idxs:
            fr = cv2.resize(frames[i], (448, 256))
            cv2.putText(fr, f"f{i} t={i/fps:.1f}s", (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
            thumbs.append(fr)
        rows = [np.hstack(thumbs[k : k + 4]) for k in range(0, 8, 4)]
        cv2.imwrite(args.sheet, np.vstack(rows))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

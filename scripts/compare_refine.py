"""对比「H3 原片」与「LivePortrait 精修片」：眨眼有没有变多，口型有没有被破坏。

两个指标，缺一不可
------------------
1. **eye_open**：逐帧眼皮开合度。用 insightface 的 106 点关键点，取落在左右眼
   中心附近的点，算它们的纵向跨度 / 两眼距离（归一化，消除人脸大小影响）。
   真眨眼会让这个值出现**深谷**；呆滞的脸几乎是常数。
   判定：`eye_std`（波动大小）、`blink_frames`（低于中位数 65% 的帧数）、
   `deep_blinks`（相邻帧内跌幅 >25% 的次数——一开一合才算一次眨眼）。

2. **mouth_open**：口型开合度 + 与音频包络的相关性。精修若动了嘴，这个数会掉。
   必须和原片**基本一致**（允许轻微差异，因为眼部重绘会带动一点点邻近像素）。

用法：
    python scripts/compare_refine.py 原片.mp4 精修片.mp4
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


def _audio_envelope(video: Path, fps: float) -> "object":
    import numpy as np

    try:
        p = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(video), "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
            capture_output=True, timeout=120,
        )
        if p.returncode != 0 or not p.stdout:
            return np.zeros(1)
        a = np.frombuffer(p.stdout, dtype=np.float32)
    except Exception:
        return np.zeros(1)
    hop = int(16000 / fps)
    n = max(1, a.size // hop)
    env = np.array([float(np.sqrt((a[i * hop:(i + 1) * hop] ** 2).mean() + 1e-12)) for i in range(n)])
    if env.size > 3:
        k = np.array([0.25, 0.5, 0.25])
        env = np.convolve(env, k, mode="same")
    return env


def _detrend(x):
    import numpy as np

    x = np.asarray(x, dtype="float64")
    if x.size < 3:
        return x - x.mean()
    t = np.arange(x.size, dtype="float64")
    A = np.vstack([t, np.ones_like(t)]).T
    coef, *_ = np.linalg.lstsq(A, x, rcond=None)
    return x - A @ coef


def _corr(a, b) -> float:
    import numpy as np

    a, b = np.asarray(a, "float64"), np.asarray(b, "float64")
    n = min(a.size, b.size)
    if n < 4:
        return 0.0
    a, b = a[:n], b[:n]
    if a.std() < 1e-9 or b.std() < 1e-9:
        return 0.0
    return float(np.corrcoef(a, b)[0, 1])


def measure(video: Path, *, max_frames: int = 400) -> dict:
    import cv2
    import numpy as np
    from insightface.app import FaceAnalysis

    app = FaceAnalysis(name="buffalo_l", providers=["CPUExecutionProvider"])
    app.prepare(ctx_id=-1, det_size=(640, 640))

    cap = cv2.VideoCapture(str(video))
    eye_vals: list[float] = []
    mouth_vals: list[float] = []
    ok_frames = 0
    while True:
        ok, bgr = cap.read()
        if not ok or bgr is None:
            break
        ok_frames += 1
        faces = app.get(bgr)
        if not faces:
            eye_vals.append(float("nan"))
            mouth_vals.append(float("nan"))
            continue
        f = max(faces, key=lambda x: (x.bbox[2] - x.bbox[0]) * (x.bbox[3] - x.bbox[1]))
        kps = np.asarray(f.kps, dtype="float64")[:5]
        lmk = getattr(f, "landmark_2d_106", None)
        if kps.shape[0] < 5:
            eye_vals.append(float("nan"))
            mouth_vals.append(float("nan"))
            continue
        le, re_ = kps[0], kps[1]
        eye_d = float(np.linalg.norm(re_ - le))
        if eye_d < 4:
            eye_vals.append(float("nan"))
            mouth_vals.append(float("nan"))
            continue

        if lmk is None:
            eye_vals.append(float("nan"))
        else:
            lmk = np.asarray(lmk, dtype="float64")
            # 以两眼中心为锚，取半径内的关键点当作眼睑点：
            # 不用硬编码下标，避开不同 insightface 版本的 106 点编号差异。
            vals = []
            for center in (le, re_):
                d = np.linalg.norm(lmk - center, axis=1)
                near = lmk[d < 0.42 * eye_d]
                if near.shape[0] >= 4:
                    vals.append(float(near[:, 1].max() - near[:, 1].min()) / eye_d)
            eye_vals.append(float(np.mean(vals)) if vals else float("nan"))

        # 口型开合：用 5 点里的嘴左右角 + 鼻尖/下巴的纵向关系不稳，
        # 改用 106 点里落在嘴中心附近点的纵向跨度 / 眼距（同上锚点法）。
        m1, m2 = kps[3], kps[4]
        mc = (m1 + m2) / 2.0
        mw = float(np.linalg.norm(m2 - m1))
        if lmk is None or mw < 5:
            mouth_vals.append(float("nan"))
        else:
            d = np.linalg.norm(lmk - mc, axis=1)
            near = lmk[d < 0.40 * mw]
            mouth_vals.append(
                float(near[:, 1].max() - near[:, 1].min()) / eye_d if near.shape[0] >= 4 else float("nan")
            )
        if ok_frames >= max_frames:
            break
    cap.release()

    def _clean(x):
        x = np.asarray(x, dtype="float64")
        if x.size == 0 or np.isnan(x).all():
            return np.zeros(1)
        idx = np.arange(x.size)
        good = ~np.isnan(x)
        return np.interp(idx, idx[good], x[good])

    eye = _clean(eye_vals)
    mouth = _clean(mouth_vals)

    med = float(np.median(eye)) if eye.size else 0.0
    blink_frames = int((eye < med * 0.65).sum()) if med > 1e-6 else 0
    # 一次眨眼 = 在 3 帧窗口内出现「开 → 闭」的显著下跌
    deep = 0
    if eye.size > 3 and med > 1e-6:
        for i in range(1, eye.size - 1):
            if eye[i] < eye[i - 1] * 0.75 and eye[i] < med * 0.8:
                if eye[i - 1] > med * 0.9:
                    deep += 1

    env = _audio_envelope(video, 24.0)
    n = min(mouth.size, env.size)
    mouth_corr = _corr(_detrend(mouth[:n]), _detrend(env[:n])) if n > 8 else 0.0

    return {
        "video": str(video),
        "frames_read": ok_frames,
        "eye_median": round(med, 4),
        "eye_std": round(float(eye.std()), 4),
        "eye_range": round(float(eye.max() - eye.min()), 4),
        "blink_frames": blink_frames,
        "deep_blinks": deep,
        "mouth_std": round(float(mouth.std()), 4),
        "mouth_audio_corr": round(mouth_corr, 3),
        "eye_series": [round(float(v), 4) for v in eye.tolist()],
        "mouth_series": [round(float(v), 4) for v in mouth.tolist()],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("original")
    ap.add_argument("refined")
    ap.add_argument("--json", default="")
    args = ap.parse_args()

    a = measure(Path(args.original))
    b = measure(Path(args.refined))

    keys = ["frames_read", "eye_median", "eye_std", "eye_range", "blink_frames", "deep_blinks", "mouth_std", "mouth_audio_corr"]
    print(f"{'指标':<20}{'H3 原片':>14}{'LP 精修后':>14}   变化")
    for k in keys:
        va, vb = a[k], b[k]
        if isinstance(va, float):
            d = f"{vb - va:+.3f}"
        else:
            d = f"{vb - va:+d}"
        print(f"{k:<20}{va:>14}{vb:>14}   {d}")

    verdict: list[str] = []
    if b["eye_std"] <= a["eye_std"] * 1.15:
        verdict.append(f"眼睛没有变得更活（std {a['eye_std']} → {b['eye_std']}）")
    if b["deep_blinks"] < max(1, a["deep_blinks"]):
        verdict.append(f"眨眼次数没增加（{a['deep_blinks']} → {b['deep_blinks']}）")
    if abs(b["mouth_audio_corr"] - a["mouth_audio_corr"]) > 0.12:
        verdict.append(
            f"口型可能被动过（相关性 {a['mouth_audio_corr']} → {b['mouth_audio_corr']}，差超过 0.12）"
        )
    print()
    print("结论：" + ("；".join(verdict) if verdict else "✅ 眨眼变多，且口型未被破坏"))

    if args.json:
        Path(args.json).write_text(
            json.dumps({"original": a, "refined": b, "verdict": verdict}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"明细已写入 {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

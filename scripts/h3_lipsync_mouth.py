#!/usr/bin/env python3
"""口型验收（关键点跟踪版）：把「嘴」跟着脸走，再算嘴动 vs 声音。

为什么需要这一版
----------------
`h3_lipsync_check.py` 用固定网格找「动得最像声音」的格子，在远景里够用，但到
了近景特写会出问题：脸占屏高 80% 时，固定网格的中上格常常压在眉眼上，于是
出现「第 1 行第 3 格相关性最高」这种结论——那是眉动，不是嘴动。

这里改成逐帧用 insightface 的 5 个关键点定位嘴：两个嘴角的中点定中心，嘴角
间距定尺度，框住上下唇。框跟着脸走，误差只来自关键点本身（几个像素）。

两条信号，都与声音包络比：
  1. motion —— 嘴框内的帧间灰度变化（嘴张合产生）；
     对照框是额头（只随头动，不会因为说话而变），ratio>1.2 才算「嘴在动」。
  2. darkness —— 嘴框平均亮度取反。张嘴时露出暗的口腔，亮度下降。
     这条更贴近「张合」本身，不受头动干扰。

两者都去掉缓慢漂移后与声音包络做相关，并在 ±lag 帧内找最佳对齐。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from h3_lipsync_check import audio_envelope, corr, detrend, zscore  # noqa: E402


def _frames_gray(video: Path, width: int = 512) -> tuple[list, int, int]:
    """解灰度帧（保持宽高比），返回 (frames, w, h)。"""
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "csv=p=0", str(video)],
        capture_output=True, text=True, check=True,
    ).stdout.strip().split(",")
    ow, oh = int(probe[0]), int(probe[1])
    w = width
    h = int(round(oh * w / ow / 2)) * 2
    p = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(video), "-vf", f"scale={w}:{h}",
         "-pix_fmt", "gray", "-f", "rawvideo", "-"],
        capture_output=True,
    )
    if p.returncode != 0:
        raise RuntimeError((p.stderr or b"")[-400:].decode("utf-8", "replace"))
    import numpy as np
    buf = np.frombuffer(p.stdout, dtype=np.uint8)
    n = buf.size // (w * h)
    if n == 0:
        raise RuntimeError("解不出帧")
    return buf[: n * w * h].reshape(n, h, w).astype("float32"), w, h


def _mouth_boxes(video: Path, frames_w: int, frames_h: int):
    """逐帧检测人脸的嘴角关键点，返回嘴框/额头框（帧尺寸坐标系）。"""
    import cv2
    import numpy as np
    from h3_accept import _face_tools

    app, _, _ = _face_tools()
    cap = cv2.VideoCapture(str(video))
    boxes: list[dict | None] = []
    while True:
        ok, bgr = cap.read()
        if not ok:
            break
        faces = app.get(bgr)
        if not faces:
            boxes.append(None)
            continue
        f = max(faces, key=lambda x: (x.bbox[2] - x.bbox[0]) * (x.bbox[3] - x.bbox[1]))
        kps = f.kps
        if kps is None or len(kps) < 5:
            boxes.append(None)
            continue
        le, re_, nose, m1, m2 = [np.asarray(p, dtype="float64") for p in kps[:5]]
        mw = float(np.linalg.norm(m2 - m1))
        if mw < 6:
            boxes.append(None)
            continue
        cx, cy = (m1 + m2) / 2.0
        sx = frames_w / bgr.shape[1]
        sy = frames_h / bgr.shape[0]

        def _box(x0, y0, x1, y1):
            # 先缩放到帧坐标系，再裁剪——顺序反了会把框裁成负宽（全 NaN）
            a = int(round(max(0.0, x0) * sx)); b = int(round(max(0.0, y0) * sy))
            c = int(round(min(bgr.shape[1] - 1.0, x1) * sx)); d = int(round(min(bgr.shape[0] - 1.0, y1) * sy))
            a = min(max(0, a), frames_w - 1); c = min(max(0, c), frames_w - 1)
            b = min(max(0, b), frames_h - 1); d = min(max(0, d), frames_h - 1)
            return (a, b, c, d)

        # 嘴框：左右各 0.65*mw，上 0.30*mw、下 0.45*mw（覆盖上下唇）
        mouth = _box(cx - 0.65 * mw, cy - 0.30 * mw, cx + 0.65 * mw, cy + 0.45 * mw)
        # 额头对照框：两眼中心上方 0.75 眼距处，尺寸与嘴框相当
        eye_mid = (le + re_) / 2.0
        eye_d = float(np.linalg.norm(re_ - le))
        fx = eye_mid[0]
        fy = eye_mid[1] - 0.75 * eye_d
        hw = 0.8 * mw
        fore = _box(fx - hw, fy - 0.35 * mw, fx + hw, fy + 0.35 * mw)
        boxes.append({"mouth": mouth, "forehead": fore})
    cap.release()
    return boxes


def _motion_series(frames, boxes, key: str, w: int, h: int):
    """框内帧间变化 + 框内平均亮度。"""
    import numpy as np

    motion, lum = [], []
    prev = None
    for idx, frame in enumerate(frames):
        b = boxes[idx] if idx < len(boxes) else None
        if b is None:
            motion.append(np.nan)
            lum.append(np.nan)
            prev = frame
            continue
        x0, y0, x1, y1 = b[key]
        if x1 - x0 < 3 or y1 - y0 < 3:
            motion.append(np.nan)
            lum.append(np.nan)
            prev = frame
            continue
        patch = frame[y0:y1, x0:x1]
        m = float(np.abs(patch - prev[y0:y1, x0:x1]).mean()) if prev is not None else 0.0
        motion.append(m)
        lum.append(float(patch.mean()))
        prev = frame
    return np.asarray(motion, dtype="float64"), np.asarray(lum, dtype="float64")


def _fill_nan(x):
    import numpy as np
    x = np.asarray(x, dtype="float64")
    if np.isnan(x).all():
        return np.zeros_like(x)
    idx = np.arange(x.size)
    good = ~np.isnan(x)
    return np.interp(idx, idx[good], x[good])


def _best_lag(m, e, max_lag=4):
    best = {"lag": 0, "corr": corr(detrend(m), detrend(e))}
    for lag in range(-max_lag, max_lag + 1):
        if lag == 0:
            continue
        if lag > 0:
            a, b = m[lag:], e[: -lag]
        else:
            a, b = m[:lag], e[-lag:]
        n = min(a.size, b.size)
        if n < 8:
            continue
        c = corr(detrend(a[:n]), detrend(b[:n]))
        if abs(c) > abs(best["corr"]):
            best = {"lag": lag, "corr": c}
    return best


def _lag_profile(m, e, max_lag=6):
    """整条滞后曲线。真同步的标志是 lag=0 处出现明显峰值，而不是随便哪一帧最高。

    只看「最高相关性」很容易被骗：一百多个滞后里总有一个碰巧偏高。
    所以要把曲线摊开看，确认 0 附近确实是峰。
    """
    prof = {}
    for lag in range(-max_lag, max_lag + 1):
        if lag == 0:
            a, b = m, e
        elif lag > 0:
            a, b = m[lag:], e[: -lag]
        else:
            a, b = m[:lag], e[-lag:]
        n = min(a.size, b.size)
        prof[lag] = round(corr(detrend(a[:n]), detrend(b[:n])), 3) if n >= 8 else 0.0
    return prof


def _significance(m, e, *, rolls=200, seed: int = 0):
    """随机平移零假设检验：真实相关性在「打乱音频时间」的分布里排第几。

    绝对相关系数不能直接当阈值：帧间运动能量本身很噪，两条真同步的信号
    也可能只有 0.2 左右。真正该问的是「0.2 是碰巧还是真对齐」——把音频
    在时间上随机滚动几百次造零分布，看真实值偏离多少个标准差。
    """
    import numpy as np

    n = min(m.size, e.size)
    if n < 40:
        return {"z": 0.0, "percentile": 0.0}
    a, b = detrend(m[:n]), detrend(e[:n])
    real = corr(a, b)
    rng = np.random.default_rng(seed)
    null = []
    for _ in range(rolls):
        k = int(rng.integers(12, n - 12))
        null.append(corr(a, np.roll(b, k)))
    null = np.asarray(null)
    sd = float(null.std()) + 1e-9
    return {
        "z": round((real - float(null.mean())) / sd, 2),
        "percentile": round(float((null < real).mean()) * 100.0, 1),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--fps", type=float, default=24.0)
    ap.add_argument("--width", type=int, default=512)
    args = ap.parse_args()

    video = Path(args.video)
    frames, w, h = _frames_gray(video, args.width)
    boxes = _mouth_boxes(video, w, h)
    n = min(len(frames), len(boxes))

    mouth_mot, mouth_lum = _motion_series(frames[:n], boxes[:n], "mouth", w, h)
    fore_mot, _ = _motion_series(frames[:n], boxes[:n], "forehead", w, h)
    mouth_mot, fore_mot, mouth_lum = _fill_nan(mouth_mot), _fill_nan(fore_mot), _fill_nan(mouth_lum)

    env = audio_envelope(video, fps=args.fps)
    m = min(mouth_mot.size, env.size)
    ratio = float(mouth_mot.mean() / max(1e-6, fore_mot.mean()))
    m_best = _best_lag(mouth_mot[:m], env[:m])
    d_best = _best_lag(-mouth_lum[:m], env[:m])  # 亮度取反 = 张嘴程度
    sig = _significance(mouth_mot[:m], env[:m])

    verdict = []
    if ratio < 1.2:
        verdict.append(f"嘴部动作不够突出（相对额头 {ratio:.2f}x）")
    if sig["z"] < 2.0:
        verdict.append(
            f"嘴动与声音不同步（z={sig['z']:+.2f}，随机分布百分位 {sig['percentile']:.0f}%）"
        )

    out = {
        "ok": not verdict,
        "video": str(video),
        "frames": int(n),
        "frames_with_mouth": int(sum(1 for b in boxes[:n] if b is not None)),
        "mouth_vs_forehead": round(ratio, 2),
        "motion_corr": round(m_best["corr"], 3),
        "motion_lag": m_best["lag"],
        "openness_corr": round(d_best["corr"], 3),
        "openness_lag": d_best["lag"],
        "z_vs_null": sig["z"],
        "null_percentile": sig["percentile"],
        "motion_lag_profile": _lag_profile(mouth_mot[:m], env[:m]),
        "verdict": verdict or ["嘴部张合与声音同步（相对随机分布显著）"],
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

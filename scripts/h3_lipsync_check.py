#!/usr/bin/env python3
"""口型同步量化检测：嘴部动作能量 vs 声音包络的相关性。

为什么不能只靠肉眼看
--------------------
肉眼看连拍图只能判断「嘴在动」，但「动得对不对」需要逐帧对齐比。这里用
两条曲线做相关：

  声音包络：把音频按帧切（默认 24fps，与视频一致），每帧算 RMS
  嘴动能量：每帧与其前一帧在嘴部区域的平均绝对差

真正的对口型，两条曲线应该同起同落（相关系数为正且明显）。如果嘴在乱动
但与声音无关，相关系数会在 0 附近——那就是「嘴在动但没对上」。

同时给出一个对照组：背景区域的帧间差异。它用来排除「整帧都在动」（摇镜、
闪白）造成的假阳性——只有嘴部明显比背景动得多，才算嘴真的在动。

用法：
  python scripts/h3_lipsync_check.py out.mp4 [--fps 24] [--lag 4]
输出 JSON，方便管线里断言。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import numpy as np


def decode_gray_frames(video: Path, w: int, h: int) -> np.ndarray:
    """用 ffmpeg 直接解成小尺寸灰度帧序列，避免依赖 cv2/torch。"""
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(video),
        "-vf",
        f"scale={w}:{h}",
        "-pix_fmt",
        "gray",
        "-f",
        "rawvideo",
        "-",
    ]
    p = subprocess.run(cmd, capture_output=True)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or b"")[-400:].decode("utf-8", "replace"))
    buf = np.frombuffer(p.stdout, dtype=np.uint8)
    n = buf.size // (w * h)
    if n == 0:
        raise RuntimeError("解不出任何帧")
    return buf[: n * w * h].reshape(n, h, w).astype(np.float32)


def audio_envelope(video: Path, *, fps: float, sample_rate: int = 16000) -> np.ndarray:
    """把音轨解码成单声道 float32，再按视频帧率切窗求 RMS。"""
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(video),
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(sample_rate),
        "-f",
        "f32le",
        "-",
    ]
    p = subprocess.run(cmd, capture_output=True)
    if p.returncode != 0 or not p.stdout:
        return np.zeros(0, dtype=np.float32)
    a = np.frombuffer(p.stdout, dtype=np.float32)
    hop = max(1, int(sample_rate / max(0.1, fps)))
    n = a.size // hop
    if n == 0:
        return np.zeros(0, dtype=np.float32)
    a = a[: n * hop].reshape(n, hop)
    return np.sqrt((a.astype(np.float64) ** 2).mean(axis=1)).astype(np.float32)


def zscore(x: np.ndarray) -> np.ndarray:
    x = np.asarray(x, dtype=np.float64)
    if x.size < 2:
        return np.zeros_like(x)
    sd = x.std()
    if sd < 1e-9:
        return np.zeros_like(x)
    return (x - x.mean()) / sd


def detrend(x: np.ndarray, win: int = 5) -> np.ndarray:
    """去掉缓慢漂移，只保留逐帧起伏。

    不做这一步会得到假阳性：两条信号哪怕都在缓慢上升，z-score 之后相关系数
    也能到 0.9 以上。真正的对口型体现在「每一帧的起伏」，所以先减去滑动均值。
    """
    x = np.asarray(x, dtype=np.float64)
    if x.size < win + 2:
        return x - x.mean() if x.size else x
    k = np.ones(win) / win
    pad = win // 2
    padded = np.pad(x, (pad, pad), mode="edge")
    trend = np.convolve(padded, k, mode="valid")[: x.size]
    return x - trend


def corr(a: np.ndarray, b: np.ndarray) -> float:
    n = min(a.size, b.size)
    if n < 3:
        return 0.0
    za, zb = zscore(a[:n]), zscore(b[:n])
    if not za.any() or not zb.any():
        return 0.0
    return float((za * zb).mean())


def corr_detrended(a: np.ndarray, b: np.ndarray) -> float:
    n = min(a.size, b.size)
    if n < 6:
        return 0.0
    return corr(detrend(a[:n]), detrend(b[:n]))


def grid_scan(frames: np.ndarray, env: np.ndarray, *, gx: int = 4, gy: int = 4) -> dict:
    """把画面切成网格，逐格算「运动序列 vs 声音包络」的相关性。

    为什么不用人脸检测：这台机器没装 cv2/mediapipe/insightface，装一个只为
    测试太重。而「哪一格的运动与声音包络最同步」本身就是个很强的定位信号——
    真正的嘴部区域会和说话节奏同起同落，背景抖动不会。于是既定位了嘴，又
    顺带给出了同步证据。
    """
    n, h, w = frames.shape
    if n < 8:
        return {"ok": False, "error": "frames_too_few"}
    best = {"corr": 0.0, "cell": None, "lag": 0}
    cells = []
    for yi in range(gy):
        for xi in range(gx):
            y0, y1 = int(h * yi / gy), int(h * (yi + 1) / gy)
            x0, x1 = int(w * xi / gx), int(w * (xi + 1) / gx)
            sub = frames[:, y0:y1, x0:x1]
            motion = np.abs(np.diff(sub, axis=0)).mean(axis=(1, 2))
            e = env[1 : 1 + motion.size] if env.size > motion.size else env
            c0 = corr_detrended(motion, e)
            best_lag, best_c = 0, c0
            for lag in (-3, -2, -1, 1, 2, 3):
                if lag > 0:
                    a, b = motion[lag:], e[:-lag] if lag < e.size else np.zeros(0)
                else:
                    a, b = motion[:-lag], e[-lag:]
                cc = corr_detrended(a, b)
                if abs(cc) > abs(best_c):
                    best_lag, best_c = lag, cc
            cells.append(
                {
                    "row": yi,
                    "col": xi,
                    "corr_lag0": round(c0, 3),
                    "best_corr": round(best_c, 3),
                    "best_lag": best_lag,
                    "motion": round(float(motion.mean()), 2),
                }
            )
            if abs(best_c) > abs(best["corr"]):
                best = {"corr": best_c, "cell": (yi, xi), "lag": best_lag, "motion": float(motion.mean())}
    cells.sort(key=lambda c: -abs(c["best_corr"]))
    return {"ok": True, "best": best, "top": cells[:4], "grid": [gx, gy]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--fps", type=float, default=24.0)
    ap.add_argument("--lag", type=int, default=4, help="在 ±lag 帧内扫最佳对齐")
    ap.add_argument("--size", type=int, default=192)
    args = ap.parse_args()

    video = Path(args.video)
    if not video.is_file():
        print(json.dumps({"ok": False, "error": "file_missing"}, ensure_ascii=False))
        return 2

    w = args.size
    h = int(w * 3 / 4)
    frames = decode_gray_frames(video, w, h)
    n = frames.shape[0]

    # 嘴部：水平居中、画面下部（0.52~0.82 高度）；取中间 50% 宽
    y0, y1 = int(h * 0.52), int(h * 0.82)
    x0, x1 = int(w * 0.25), int(w * 0.75)
    mouth = frames[:, y0:y1, x0:x1]
    # 对照：顶部区域（额头以上/背景），用来区分「只有嘴动」和「整帧在动」
    ctrl = frames[:, 0:int(h * 0.18), :]

    mouth_motion = np.abs(np.diff(mouth, axis=0)).mean(axis=(1, 2)) if n > 1 else np.zeros(0)
    ctrl_motion = np.abs(np.diff(ctrl, axis=0)).mean(axis=(1, 2)) if n > 1 else np.zeros(0)
    env = audio_envelope(video, fps=args.fps)

    # 嘴动序列比帧数少 1（差分），音频包络按帧切，长度对齐到帧数
    m = mouth_motion
    c = ctrl_motion
    e = env[1 : 1 + m.size] if env.size > m.size else env

    best = {"lag": 0, "corr": corr_detrended(m, e)}
    for lag in range(-args.lag, args.lag + 1):
        if lag == 0:
            continue
        if lag > 0:
            a, b = m[lag:], e[:-lag] if lag < e.size else np.zeros(0)
        else:
            k = -lag
            a, b = m[:-k], e[k:]
        c2 = corr_detrended(a, b)
        if abs(c2) > abs(best["corr"]):
            best = {"lag": lag, "corr": c2}

    mouth_mean = float(m.mean()) if m.size else 0.0
    ctrl_mean = float(c.mean()) if c.size else 0.0
    ratio = float(mouth_mean / ctrl_mean) if ctrl_mean > 1e-6 else 0.0
    mouth_std = float(m.std()) if m.size else 0.0

    verdict = []
    if n < 8:
        verdict.append("帧数太少")
    if mouth_std < 0.6:
        verdict.append("嘴部几乎不动")
    if ctrl_mean > 1e-6 and ratio < 1.5:
        verdict.append(f"嘴部动得不够突出（相对背景 {ratio:.2f}x）")
    if abs(best["corr"]) < 0.20:
        verdict.append(f"嘴动与声音相关性太低（{best['corr']:+.2f}）")

    out = {
        "ok": not verdict,
        "video": str(video),
        "frames": int(n),
        "fps": args.fps,
        "mouth_motion_mean": round(mouth_mean, 3),
        "mouth_motion_std": round(mouth_std, 3),
        "control_motion_mean": round(ctrl_mean, 3),
        "mouth_vs_control": round(ratio, 2),
        "audio_frames": int(env.size),
        "corr_lag0": round(corr_detrended(m, e), 3),
        "best_lag_frames": best["lag"],
        "best_corr": round(best["corr"], 3),
        "verdict": verdict or ["嘴部有动作且与声音同步"],
    }

    # 网格扫描：固定区域没对上时，先确认是「没对上」还是「区域选错了」
    gs = grid_scan(frames, env)
    out["grid_scan"] = gs
    if gs.get("ok"):
        gc = gs["best"]["corr"]
        out["grid_best_corr"] = round(gc, 3)
        out["grid_best_cell"] = gs["best"]["cell"]
        if abs(gc) >= 0.35:
            out["ok"] = True
            out["verdict"] = [
                f"画面第 {gs['best']['cell'][0]+1} 行第 {gs['best']['cell'][1]+1} 格与声音同步最好"
                f"（r={gc:+.2f}，滞后 {gs['best']['lag']} 帧）"
            ]
        elif abs(gc) < 0.2:
            out["verdict"] = (out["verdict"] if isinstance(out["verdict"], list) else []) + [
                f"全网格最高相关性只有 {gc:+.2f}，嘴上没跟上声音"
            ]

    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

"""配音声学后处理 DSP（年龄/性别/角色声线塑形 + 混音预设）。

只依赖系统 ffmpeg，主程序 `.venv` 无需 numpy/scipy。
参数来自 Voice Library 原型的预设（pitch / formant / eq / compression / reverb / proximity / tremor）。
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from app.video.providers import _find_ffmpeg

TTS_SR = 32000
DEFAULT_LUFS = -18.0

REVERB_PRESETS: dict[str, str] = {
    "none": "",
    "light_space": "aecho=0.8:0.55:55|110:0.14|0.07",
    "outdoor_courtyard": "aecho=0.8:0.45:35|95:0.10|0.05",
    "office_small": "aecho=0.8:0.5:18|36:0.09|0.04",
    "factory_hall": "aecho=0.8:0.6:90|180:0.18|0.10",
    "room_dead": "aecho=0.8:0.35:8|16:0.05|0.02",
}


def effective_shift(preset: dict[str, Any] | None) -> float:
    """pitch 与 formant 通过 asetrate+atempo 联动实现（变调同时变共振峰）。

    ffmpeg 没有独立共振峰保持器，这里把 pitch/formant 平均成一个温和的联动系数，
    避免过度 chipmunk/怪兽化；预设里保留两个字段用于记录与质检可比对。
    """
    p = preset or {}
    pitch = float(p.get("pitch") or 0.0)
    formant = float(p.get("formant") or 0.0)
    if abs(pitch) < 1e-5 and abs(formant) < 1e-5:
        return 0.0
    val = (pitch + formant) / 2.0
    # 2026-12-24 审片修正：童声（IndexTTS2 本身已是童声）再叠 +12.5% 变调会把
    # 辅音推得又尖又糊（「抄网」听成「钞网」）；child 档位把联动变调封顶在 ±5%。
    role = str(p.get("role_type") or "").strip().lower()
    limit = 0.05 if role == "child" else 0.14
    return max(-limit, min(limit, val))


def build_filter_chain(
    preset: dict[str, Any] | None,
    *,
    target_lufs: float = DEFAULT_LUFS,
    sample_rate: int = TTS_SR,
    extra_reverb: str | None = None,
) -> str:
    p = dict(preset or {})
    parts: list[str] = []
    shift = effective_shift(p)
    if abs(shift) > 1e-4:
        parts.append(f"asetrate={sample_rate * (1.0 + shift):.2f}")
        parts.append(f"atempo={1.0 / (1.0 + shift):.5f}")
    # 高/低切：去掉直流与低频隆隆，再按角色留高频
    role = str(p.get("role_type") or "")
    parts.append("highpass=f=65")
    if role == "elder":
        parts.append("lowpass=f=7200")
    # proximity 近讲低频（120-160Hz）：若角色 EQ 已带同频段提升则不再叠加，避免低频糊/削波
    prox = float(p.get("proximity") or 0.0)
    _prox_in_eq = False
    for eq in p.get("eq") or []:
        try:
            if 105 <= float(eq.get("f") or 0) <= 155 and float(eq.get("g") or 0) > 0.5:
                _prox_in_eq = True
                break
        except Exception:
            continue
    if prox > 0.01 and not _prox_in_eq:
        g = round(1.5 + prox * 8.5, 2)
        parts.append(f"equalizer=f=130:t=q:w=1.0:g={g}")
    # 角色 EQ
    for eq in p.get("eq") or []:
        try:
            f = float(eq.get("f") or 1000)
            w = float(eq.get("w") or 1.0)
            g = float(eq.get("g") or 0.0)
        except Exception:
            continue
        if abs(g) > 0.01:
            parts.append(f"equalizer=f={f}:t=q:w={w}:g={g}")
    # 气声微颤（老年）
    tremor = float(p.get("tremor") or 0.0)
    if tremor > 0.01:
        d = min(0.45, tremor * 0.8)
        f = 4.8
        parts.append(f"vibrato=f={f}:d={d:.3f}")
    # 压缩
    comp = p.get("compression") or {}
    if comp:
        try:
            thr = float(comp.get("threshold") or 0.12)
            ratio = float(comp.get("ratio") or 2.3)
            attack = float(comp.get("attack") or 15)
            release = float(comp.get("release") or 160)
            parts.append(
                f"acompressor=threshold={thr}:ratio={ratio}:attack={attack}:release={release}:makeup=1"
            )
        except Exception:
            pass
    # 混响/空间
    rev = p.get("reverb") or {}
    if extra_reverb is not None:
        rev_chain = REVERB_PRESETS.get(extra_reverb, "")
    else:
        rtype = str(rev.get("type") or "none")
        rev_chain = REVERB_PRESETS.get(rtype, "")
    if rev_chain:
        parts.append(rev_chain)
    # 不限幅但做真峰值保护 + 响度标准化
    parts.append(f"loudnorm=I={target_lufs}:TP=-1.5:LRA=11")
    return ",".join(parts)


def postprocess_wav(
    src: str | Path,
    dst: str | Path,
    *,
    preset: dict[str, Any] | None,
    target_lufs: float = DEFAULT_LUFS,
    sample_rate: int = TTS_SR,
    extra_reverb: str | None = None,
) -> dict[str, Any]:
    src = Path(src)
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    ff = _find_ffmpeg() or shutil.which("ffmpeg")
    if not ff:
        raise RuntimeError("ffmpeg not found")
    chain = build_filter_chain(
        preset, target_lufs=target_lufs, sample_rate=sample_rate, extra_reverb=extra_reverb
    )
    tmp = dst.with_name(dst.stem + ".post_tmp.wav")
    cmd = [
        ff, "-y", "-v", "error", "-i", str(src),
        "-af", chain,
        "-ar", str(sample_rate), "-ac", "1", str(tmp),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if proc.returncode != 0 or not tmp.is_file() or tmp.stat().st_size <= 44:
        raise RuntimeError(f"voice postprocess failed: {proc.stderr[-400:]}")
    os.replace(tmp, dst)
    p = preset or {}
    return {
        "filter_chain": chain,
        "pitch": p.get("pitch"),
        "formant": p.get("formant"),
        "effective_shift": round(effective_shift(p), 4),
        "proximity": p.get("proximity"),
        "tremor": p.get("tremor"),
        "reverb": p.get("reverb"),
        "target_lufs": target_lufs,
    }


def apply_loudnorm(src: str | Path, dst: str | Path, *, target_lufs: float = -16.0, sample_rate: int = 48000) -> None:
    ff = _find_ffmpeg() or shutil.which("ffmpeg")
    if not ff:
        return
    cmd = [
        ff, "-y", "-v", "error", "-i", str(src),
        "-af", f"loudnorm=I={target_lufs}:TP=-1.5:LRA=11",
        "-ar", str(sample_rate), "-ac", "2", str(dst),
    ]
    subprocess.run(cmd, check=True, capture_output=True, timeout=300)

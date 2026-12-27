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
        # ffmpeg 9.1 实测：asetrate 把流采样率改成 36kHz+ 后直接接 equalizer/vibrato，
        # 会在音头产生 +0dBFS 爆音并把整段人声压成噪声级（奶奶预设 2026-12-26 全镜
        # voice_qc_failed rms/lufs/not_silent 的根因）。变调后立刻重采样回目标采样率，
        # 后续 EQ/颤音/压缩就工作在稳定采样率上（实测 RMS 0.0004 → 0.13）。
        parts.append(f"aresample={sample_rate}")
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


# ───────────────────────── 旁白拟人化（去 AI 味）─────────────────────────
# 旁白仍由 TTS 合成，但直接输出会偏薄、偏亮、过干（“AI 声音很重”）。
# 这里只依赖 ffmpeg：
#   1) 预热胸腔/压低刺耳齿音（EQ 去数字味）
#   2) tanh 软饱和（模拟磁带/话放，增加泛音温度）
#   3) 极短早期反射（小院/室内空间感，去掉“真空干声”）
#   4) 纯 Python 标准库检测语音起点，在句首留白内垫一口很轻的吸气声
#   5) 轻微压缩 + loudnorm，保持成片响度与质检通过
# 所有处理严格保持原时长（-t 原文件秒数），不改变 H3 帧数/裁剪规划。


def _wav_meta_and_onset(src: Path) -> tuple[float, float]:
    """返回 (时长秒, 首次超过阈值的 20ms 窗起点秒)；仅用标准库。"""
    import array
    import wave

    try:
        with wave.open(str(src), "rb") as w:
            sr = int(w.getframerate() or 32000)
            ch = int(w.getnchannels() or 1)
            sw = int(w.getsampwidth() or 2)
            n = int(w.getnframes() or 0)
            if n <= 0 or sw != 2:
                return (n / max(1, sr), 0.0)
            raw = w.readframes(n)
    except Exception:
        return (0.0, 0.0)
    samples = array.array("h")
    samples.frombytes(raw[: len(raw) // 2 * 2])
    if ch > 1:
        samples = samples[::ch]
    if not samples:
        return (n / max(1, sr), 0.0)
    hop = max(1, int(sr * 0.02))
    onset = 0.0
    for i in range(0, len(samples) - hop + 1, hop):
        s = 0.0
        for v in samples[i: i + hop]:
            fv = v / 32768.0
            s += fv * fv
        if (s / hop) ** 0.5 > 0.012:
            onset = round(i / sr, 3)
            break
    return (round(n / max(1, sr), 3), onset)


def narration_humanize_params(era: str = "child") -> dict[str, Any]:
    is_child = str(era or "").lower() == "child"
    if is_child:
        return {
            "era": "child",
            "warm_gain": 2.8,
            "body_gain": 1.0,
            "harsh_gain": -3.2,
            "air_gain": -1.4,
            "sat_threshold": 0.50,
            "sat_output": 0.58,
            "echo_delays": "13|29",
            "echo_decays": "0.08|0.04",
            "breath_volume": 0.15,
        }
    return {
        "era": "adult",
        "warm_gain": 1.6,
        "body_gain": 0.8,
        "harsh_gain": -2.2,
        "air_gain": -1.2,
        "sat_threshold": 0.55,
        "sat_output": 0.62,
        "echo_delays": "15|33",
        "echo_decays": "0.07|0.035",
        "breath_volume": 0.10,
    }


def humanize_narration_wav(
    src: str | Path,
    dst: str | Path | None = None,
    *,
    era: str = "child",
    seed: int = 11,
) -> dict[str, Any]:
    """旁白拟人化 DSP（原地或写到 dst），返回处理摘要。"""
    src = Path(src)
    dst = Path(dst) if dst else src
    if not src.is_file() or src.stat().st_size <= 44:
        return {"applied": False, "reason": "missing_src"}
    ff = _find_ffmpeg() or shutil.which("ffmpeg")
    if not ff:
        return {"applied": False, "reason": "ffmpeg_not_found"}
    dur, onset = _wav_meta_and_onset(src)
    if dur <= 0.2:
        return {"applied": False, "reason": "too_short"}
    prm = narration_humanize_params(era)
    # 句首留白 ≥0.14s 才垫吸气，避免盖住第一个字
    use_breath = onset >= 0.14
    delay_ms = max(0, int(round((onset - 0.16) * 1000))) if use_breath else 0
    vf = (
        "highpass=f=68,"
        f"equalizer=f=160:t=q:w=0.9:g={prm['warm_gain']},"
        f"equalizer=f=300:t=q:w=1.15:g={prm['body_gain']},"
        f"equalizer=f=3300:t=q:w=1.1:g={prm['harsh_gain']},"
        f"equalizer=f=5800:t=q:w=1.4:g={prm['air_gain']},"
        "equalizer=f=9500:t=q:w=1.2:g=0.4,"
        f"asoftclip=type=tanh:threshold={prm['sat_threshold']}:output={prm['sat_output']},"
        f"aecho=0.85:0.55:{prm['echo_delays']}:{prm['echo_decays']},"
        "acompressor=threshold=0.14:ratio=1.8:attack=25:release=250:makeup=1,"
        "loudnorm=I=-18.0:TP=-1.5:LRA=13[v]"
    )
    if use_breath:
        graph = (
            f"[0:a]{vf};"
            f"anoisesrc=color=pink:r=32000:d=0.20:seed={int(seed)},"
            "highpass=f=700,lowpass=f=4000,"
            "afade=t=in:st=0:d=0.06,afade=t=out:st=0.09:d=0.11,"
            f"volume={prm['breath_volume']},adelay={delay_ms}:all=1[b];"
            "[v][b]amix=inputs=2:duration=first:normalize=0[out]"
        )
        map_label = "[out]"
    else:
        graph = f"[0:a]{vf}"
        map_label = "[v]"
    tmp = dst.with_name(dst.stem + ".hum_tmp.wav")
    cmd = [
        ff, "-y", "-v", "error", "-i", str(src),
        "-filter_complex", graph, "-map", map_label,
        "-ar", str(TTS_SR), "-ac", "1", "-t", f"{dur:.3f}",
        "-c:a", "pcm_s16le", str(tmp),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if proc.returncode != 0 or not tmp.is_file() or tmp.stat().st_size <= 44:
        tmp.unlink(missing_ok=True)
        return {
            "applied": False,
            "reason": f"ffmpeg_rc_{proc.returncode}",
            "stderr": (proc.stderr or "")[-300:],
        }
    os.replace(tmp, dst)
    return {
        "applied": True,
        "era": prm["era"],
        "duration_sec": dur,
        "onset_sec": onset,
        "breath": bool(use_breath),
        "breath_delay_ms": delay_ms,
        "params": prm,
        "filter": graph,
    }

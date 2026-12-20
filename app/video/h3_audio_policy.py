"""H3 成片音轨硬规则。

- 有钉扎（pin=true / needs_lipsync=true）：H3 解码音轨与 fitted.wav 应一致，
  成片统一直接混入 fitted.wav，并核对包络相关性。
- 无钉扎（pin=false / needs_lipsync=false）：H3 自生成音轨是幻觉输出，必须丢弃，
  混入 fitted.wav（画外音/环境音），缺音频时混入等长静音轨。

任何情况下都不允许 H3 自生成音轨直接进入成片。
"""

from __future__ import annotations

import array
import json
import math
import os
import subprocess
import wave
from pathlib import Path

# 无口型镜头喂给 H3 的「驱动音频」硬约束：
# 必须是极低能量（纯静音级底噪）、且与原始配音严格等长（同采样率/声道/帧数）。
DRIVE_AUDIO_RMS_MAX = 2e-3
DRIVE_AUDIO_SEC_TOL = 0.02


def wav_stats(path: str | Path) -> dict:
    """读取 wav 参数/时长/RMS（标准库，不依赖 torch/numpy）。"""
    path = Path(path)
    with wave.open(str(path), "rb") as w:
        ch = w.getnchannels()
        sw = w.getsampwidth()
        sr = w.getframerate()
        n = w.getnframes()
        raw = w.readframes(n)
    rms = 0.0
    if sw == 2 and raw:
        a = array.array("h")
        a.frombytes(raw[: len(raw) // 2 * 2])
        if len(a):
            mean_sq = sum(float(x) * float(x) for x in a) / len(a)
            rms = math.sqrt(mean_sq) / 32768.0
    return {
        "channels": int(ch),
        "sampwidth": int(sw),
        "rate": int(sr),
        "frames": int(n),
        "sec": round(n / float(sr or 1), 4),
        "rms": round(float(rms), 6),
    }


def ensure_drive_audio(fitted: str | Path, drive: str | Path) -> dict:
    """生成与 fitted.wav 严格等长的极低底噪驱动音频。

    用于 needs_lipsync=false 镜头：H3 仍需要一条音频参考，但绝不能听到带人声的
    fitted.wav，否则模型会按人声去驱动口型，与最终混入的画外音对不上。
    """
    fitted = Path(fitted)
    drive = Path(drive)
    drive.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(fitted), "rb") as w:
        params = w.getparams()
    if params.sampwidth == 2:
        pat = (-3, 2, -1, 3, 0, -2, 1, 2)
        base = array.array("h", [pat[i % len(pat)] for i in range(params.nchannels * 64)])
        reps = (params.nframes // 64) + 1
        data = (base * reps)[: params.nframes * params.nchannels]
        raw_out = data.tobytes()
    else:
        nbytes = params.nframes * params.nchannels * params.sampwidth
        fill = b"\x80" if params.sampwidth == 1 else b"\x00"
        raw_out = fill * nbytes
    tmp = drive.with_name(drive.name + ".tmp")
    with wave.open(str(tmp), "wb") as wo:
        wo.setnchannels(params.nchannels)
        wo.setsampwidth(params.sampwidth)
        wo.setframerate(params.framerate)
        wo.writeframes(raw_out)
    os.replace(tmp, drive)
    return wav_stats(drive)


def resolve_h3_audio_ref(
    fitted: str | Path,
    *,
    needs_lipsync: bool,
    drive_path: str | Path | None = None,
) -> tuple[Path, dict]:
    """按 needs_lipsync 决定喂给 H3 的音频参考，并做硬校验。

    - needs_lipsync=true：返回 fitted.wav 本身（真实配音，配合钉扎）。
    - needs_lipsync=false：生成/复用等长低底噪 drive_audio.wav，断言不等于 fitted、
      长度一致、RMS 极低；返回 (drive_path, stats)。
    """
    fitted = Path(fitted)
    if not fitted.is_file():
        raise RuntimeError(f"missing_fitted_wav: {fitted}")
    fit_st = wav_stats(fitted)
    if needs_lipsync:
        return fitted, {"audio_ref_path": str(fitted), "drive_audio_rms": fit_st["rms"], "fitted_sec": fit_st["sec"]}
    drive = Path(drive_path) if drive_path else fitted.with_name("drive_audio.wav")
    ref_st = {"sec": 0.0, "frames": -1, "rms": 1.0}
    if drive.is_file() and drive.resolve() != fitted.resolve():
        try:
            ref_st = wav_stats(drive)
        except Exception:
            ref_st = {"sec": 0.0, "frames": -1, "rms": 1.0}
    if (
        not drive.is_file()
        or drive.resolve() == fitted.resolve()
        or ref_st["frames"] != fit_st["frames"]
        or ref_st["rms"] > DRIVE_AUDIO_RMS_MAX
    ):
        ref_st = ensure_drive_audio(fitted, drive)
    if drive.resolve() == fitted.resolve():
        raise RuntimeError("needs_lipsync=false 时音频参考不能是 fitted.wav")
    if abs(ref_st["sec"] - fit_st["sec"]) > DRIVE_AUDIO_SEC_TOL or ref_st["frames"] != fit_st["frames"]:
        raise RuntimeError(
            f"drive_audio 长度与 fitted.wav 不一致: drive={ref_st['sec']}s/{ref_st['frames']}f "
            f"fitted={fit_st['sec']}s/{fit_st['frames']}f"
        )
    if ref_st["rms"] > DRIVE_AUDIO_RMS_MAX:
        raise RuntimeError(f"drive_audio RMS 过高: {ref_st['rms']} > {DRIVE_AUDIO_RMS_MAX}")
    return drive, {
        "audio_ref_path": str(drive),
        "drive_audio_rms": ref_st["rms"],
        "drive_audio_sec": ref_st["sec"],
        "fitted_sec": fit_st["sec"],
    }


def _env_series(path: Path, sr: int = 16000, hop_s: float = 0.05):
    import numpy as np

    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"],
        capture_output=True,
        check=True,
    ).stdout
    x = np.frombuffer(raw, dtype=np.float32)
    hop = max(1, int(sr * hop_s))
    n = len(x) // hop
    if n <= 0:
        return np.zeros(0, dtype=np.float64)
    x = x[: n * hop].reshape(n, hop)
    return np.sqrt((x.astype(np.float64) ** 2).mean(axis=1))


def env_corr(a, b) -> float:
    import numpy as np

    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    n = min(len(a), len(b))
    if n < 4:
        return float("nan")
    a, b = a[:n], b[:n]
    if a.std() < 1e-9 or b.std() < 1e-9:
        return float("nan")
    return float(np.corrcoef(a, b)[0, 1])


def _duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    try:
        return float(out)
    except ValueError:
        return 0.0


def finalize_mp4_audio(
    video_mp4: Path,
    fitted_wav: Path,
    *,
    pin: bool,
    sr: int = 32000,
    extra_audio: list[Path] | None = None,
    trim_sec: float = 0.0,
) -> dict:
    """把 video_mp4 的音轨替换为 fitted_wav（或等长静音），返回审计信息。

    无钉扎镜头可选混入环境音/BGM/音效（extra_audio，低音量铺底），仍丢弃 H3 自生成音轨；
    trim_sec 在 2-4 秒区间时把成片裁到该时长（走位镜头压 2-4 秒）。
    """
    video_mp4 = Path(video_mp4)
    fitted_wav = Path(fitted_wav)
    has_fitted = fitted_wav.is_file() and fitted_wav.stat().st_size > 44
    fitted_env = _env_series(fitted_wav) if has_fitted else None
    fitted_rms = float(fitted_env.mean()) if (fitted_env is not None and len(fitted_env)) else 0.0

    tmp_silence = None
    tmp_mix = None
    extras: list[Path] = []
    if not pin:
        for ex in extra_audio or []:
            ex = Path(ex)
            if ex.is_file() and ex.stat().st_size > 44 and ex != fitted_wav:
                extras.append(ex)
    if has_fitted and fitted_rms > 1e-4:
        final_audio = fitted_wav
        policy = "pinned_keep_fitted" if pin else "unpinned_discard_h3_mux_fitted_voiceover"
        source = str(fitted_wav)
    else:
        if pin:
            raise RuntimeError(f"pinned_clip_missing_or_silent_fitted_wav: {fitted_wav}")
        dur = max(0.1, _duration(video_mp4))
        tmp_silence = video_mp4.with_name(video_mp4.stem + "._silence_tmp.wav")
        subprocess.check_call(
            [
                "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                "-i", f"anullsrc=r={sr}:cl=mono", "-t", f"{dur:.3f}", str(tmp_silence),
            ]
        )
        final_audio = tmp_silence
        policy = "unpinned_discard_h3_mux_silence"
        source = "silence"

    if (not pin) and extras:
        dur_mix = max(0.1, _duration(video_mp4))
        tmp_mix = video_mp4.with_name(video_mp4.stem + "._mix_tmp.wav")
        cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(final_audio)]
        for ex in extras:
            cmd += ["-i", str(ex)]
        n = 1 + len(extras)
        flt = "[0:a]volume=1.0[a0];" + "".join(
            f"[{i}:a]volume=0.35,apad[a{i}];" for i in range(1, n)
        ) + "".join(f"[a{i}]" for i in range(n)) + f"amix=inputs={n}:duration=first:normalize=0[out]"
        cmd += ["-filter_complex", flt, "-map", "[out]", "-t", f"{dur_mix:.3f}",
                "-ar", str(sr), "-ac", "2", str(tmp_mix)]
        subprocess.check_call(cmd)
        final_audio = tmp_mix
        policy = policy + "+extras_mixed"

    tmp_mux = video_mp4.with_name(video_mp4.stem + ".audio_tmp.mp4")
    tmp_trim = video_mp4.with_name(video_mp4.stem + ".trim_tmp.mp4")
    trimmed_to = None
    try:
        subprocess.check_call(
            [
                "ffmpeg", "-y", "-v", "error", "-i", str(video_mp4), "-i", str(final_audio),
                "-map", "0:v:0", "-map", "1:a:0",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                "-shortest", str(tmp_mux),
            ]
        )
        mux_src = tmp_mux
        if (not pin) and 2.0 <= float(trim_sec or 0) <= 4.0:
            actual = _duration(video_mp4)
            if float(trim_sec) + 0.05 < actual:
                subprocess.check_call(
                    [
                        "ffmpeg", "-y", "-v", "error", "-i", str(tmp_mux),
                        "-t", f"{float(trim_sec):.3f}",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                        "-movflags", "+faststart", str(tmp_trim),
                    ]
                )
                mux_src = tmp_trim
                trimmed_to = float(trim_sec)
        mux_src.replace(video_mp4)
    finally:
        tmp_mux.unlink(missing_ok=True)
        tmp_trim.unlink(missing_ok=True)
        if tmp_silence is not None:
            tmp_silence.unlink(missing_ok=True)
        if tmp_mix is not None:
            tmp_mix.unlink(missing_ok=True)

    mux_env = _env_series(video_mp4)
    corr = env_corr(mux_env, fitted_env) if fitted_env is not None else float("nan")
    # 硬质检（与常驻批处理一致）：同屏对白成片音轨必须与 TTS 包络显著相关
    if pin and corr == corr and corr < 0.5:
        raise RuntimeError(f"pinned_mux_env_corr_low: {corr:.3f} < 0.5 (TTS/成片包络不一致)")
    if (not pin) and not str(policy).startswith("unpinned_discard_h3_mux"):
        raise RuntimeError(f"offscreen_voiceover_must_discard_h3_audio: policy={policy}")
    return {
        "pin": bool(pin),
        "h3_audio_discarded": True,
        "audio_policy": policy,
        "audio_source": source,
        "env_corr_mux_vs_fitted": None if corr != corr else round(corr, 4),
        "audio_extras": [str(x) for x in extras],
        "trimmed_to_sec": trimmed_to,
    }

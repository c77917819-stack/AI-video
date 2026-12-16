"""H3 成片音轨硬规则。

- 有钉扎（pin=true / needs_lipsync=true）：H3 解码音轨与 fitted.wav 应一致，
  成片统一直接混入 fitted.wav，并核对包络相关性。
- 无钉扎（pin=false / needs_lipsync=false）：H3 自生成音轨是幻觉输出，必须丢弃，
  混入 fitted.wav（画外音/环境音），缺音频时混入等长静音轨。

任何情况下都不允许 H3 自生成音轨直接进入成片。
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path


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
    return {
        "pin": bool(pin),
        "h3_audio_discarded": True,
        "audio_policy": policy,
        "audio_source": source,
        "env_corr_mux_vs_fitted": None if corr != corr else round(corr, 4),
        "audio_extras": [str(x) for x in extras],
        "trimmed_to_sec": trimmed_to,
    }

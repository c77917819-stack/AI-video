"""BGM / SFX mix for episode assemble (MoneyPrinter / auto_video_maker gap fill)."""

from __future__ import annotations

import subprocess
from pathlib import Path


def ensure_soft_bgm(ffmpeg: str, out_path: Path, *, duration_sec: float = 60.0) -> Path:
    """Generate a soft ambient bed (no external asset required)."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    dur = max(5.0, min(600.0, float(duration_sec) or 60.0))
    # gentle low sine + light noise, faded
    cmd = [
        ffmpeg,
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=110:sample_rate=44100:duration={dur}",
        "-f",
        "lavfi",
        "-i",
        f"anoisesrc=color=pink:amplitude=0.015:sample_rate=44100:duration={dur}",
        "-filter_complex",
        "[0:a]volume=0.12[a0];[1:a]volume=0.35[a1];[a0][a1]amix=inputs=2:duration=longest,"
        "afade=t=in:st=0:d=1.2,afade=t=out:st={:.1f}:d=1.5".format(max(0.5, dur - 1.5)),
        "-ac",
        "2",
        str(out_path),
    ]
    subprocess.run(cmd, check=True, capture_output=True, timeout=120)
    return out_path


def mix_bgm_onto_video(
    ffmpeg: str,
    video_in: Path,
    video_out: Path,
    *,
    bgm_path: Path | None = None,
    bgm_volume: float = 0.22,
    sfx_enabled: bool = False,
    sfx_volume: float = 0.35,
    duration_hint: float | None = None,
) -> dict:
    """Mix BGM (and optional boundary SFX bed) under existing video audio."""
    video_in = Path(video_in)
    video_out = Path(video_out)
    video_out.parent.mkdir(parents=True, exist_ok=True)
    vol = max(0.0, min(1.0, float(bgm_volume)))
    sfx_vol = max(0.0, min(1.0, float(sfx_volume)))
    meta: dict = {"ok": False, "bgm": False, "sfx": bool(sfx_enabled)}

    work_bgm = bgm_path
    if work_bgm is None or not Path(work_bgm).is_file():
        # auto soft bed
        soft = video_out.with_name(video_out.stem + ".soft_bgm.mp3")
        try:
            ensure_soft_bgm(ffmpeg, soft, duration_sec=float(duration_hint or 90))
            work_bgm = soft
            meta["bgm_generated"] = True
        except Exception as exc:
            meta["error"] = f"bgm_gen:{exc}"[:200]
            try:
                import shutil

                shutil.copy2(video_in, video_out)
            except Exception:
                pass
            return meta

    work_bgm = Path(work_bgm)
    # [0:v][0:a] video+voice ; [1:a] bgm ; optional sfx as short sine at 0s
    filters = [
        f"[1:a]volume={vol:.3f},aloop=loop=-1:size=2e+09[bg]",
        "[0:a][bg]amix=inputs=2:duration=first:dropout_transition=2[aout]",
    ]
    inputs = ["-i", str(video_in), "-i", str(work_bgm)]
    if sfx_enabled:
        # one soft whoosh-ish blip at start (transition marker)
        inputs += [
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=480:sample_rate=44100:duration=0.18",
        ]
        filters = [
            f"[1:a]volume={vol:.3f},aloop=loop=-1:size=2e+09[bg]",
            f"[2:a]volume={sfx_vol:.3f},afade=t=out:st=0.05:d=0.13[sfx]",
            "[0:a][bg][sfx]amix=inputs=3:duration=first:dropout_transition=2[aout]",
        ]
        meta["sfx"] = True

    cmd = [
        ffmpeg,
        "-y",
        *inputs,
        "-filter_complex",
        ";".join(filters),
        "-map",
        "0:v",
        "-map",
        "[aout]",
        "-c:v",
        "copy",
        "-shortest",
        str(video_out),
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=300)
        meta["ok"] = True
        meta["bgm"] = True
        meta["bgm_path"] = str(work_bgm)
        meta["bgm_volume"] = vol
        meta["provider"] = "ffmpeg_amix_bgm"
    except Exception as exc:
        meta["error"] = str(exc)[:300]
        try:
            import shutil

            shutil.copy2(video_in, video_out)
        except Exception:
            pass
    return meta

"""Clip render: Ken Burns still + audio (ffmpeg). I2V hook reserved."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from app.video.providers import _find_ffmpeg, assemble_episode, write_placeholder_clip


def render_still_motion_clip(
    path: Path,
    *,
    image: Path | None,
    audio: Path | None,
    seconds: float = 10.0,
    title: str = "",
) -> dict:
    """16:9 clip from still: slow zoom (Ken Burns) + TTS audio. Lip-sync reserved."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = _find_ffmpeg()
    sec = max(0.5, float(seconds or 10))
    meta: dict = {
        "provider": "ffmpeg_kenburns",
        "ffmpeg": bool(ffmpeg),
        "seconds": sec,
        "title": title,
        "lip_sync": "reserved",
        "i2v": "not_wired",
    }
    if not ffmpeg or not image or not Path(image).exists():
        meta["fallback"] = "placeholder"
        return write_placeholder_clip(path, image=image, audio=audio, seconds=sec, title=title)

    frames = max(12, int(sec * 24))
    vf = (
        "scale=1280:720:force_original_aspect_ratio=increase,"
        "crop=1280:720,"
        f"zoompan=z='min(zoom+0.0008,1.12)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s=1280x720:fps=24,"
        "format=yuv420p"
    )
    cmd = [ffmpeg, "-y", "-loop", "1", "-i", str(image)]
    has_audio = bool(audio and Path(audio).exists() and Path(audio).stat().st_size > 44)
    if has_audio:
        cmd += ["-i", str(audio)]
    # Force ~target seconds: pad short TTS with silence instead of -shortest truncating the shot.
    cmd += ["-vf", vf, "-t", str(sec), "-r", "24"]
    if has_audio:
        cmd += [
            "-af",
            f"apad=whole_dur={sec}",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ]
    else:
        cmd += ["-c:v", "libx264", "-an", "-pix_fmt", "yuv420p", str(path)]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=180)
        meta["has_audio"] = has_audio
        meta["audio_pad_to_sec"] = sec if has_audio else None
        path.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return meta
    except Exception as exc:
        meta["ffmpeg_error"] = str(exc)
        meta["fallback"] = "placeholder"
        return write_placeholder_clip(path, image=image, audio=audio, seconds=sec, title=title)


class LocalVideoProvider:
    name = "ffmpeg_kenburns"

    def render_clip(
        self,
        path: Path,
        *,
        image: Path | None,
        audio: Path | None,
        seconds: float,
        title: str = "",
    ) -> dict:
        return render_still_motion_clip(path, image=image, audio=audio, seconds=seconds, title=title)

    def assemble(self, path: Path, clips: list[Path]) -> dict:
        return assemble_episode(path, clips)

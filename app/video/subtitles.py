"""Episode subtitle track (MoneyPrinterTurbo-style): dialogue → SRT → ffmpeg burn-in."""

from __future__ import annotations

from pathlib import Path


def _sec_to_ts(sec: float) -> str:
    sec = max(0.0, float(sec))
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    ms = int(round((sec - int(sec)) * 1000))
    if ms >= 1000:
        s += 1
        ms = 0
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def build_episode_srt(episode: dict, *, out_path: Path) -> dict:
    """Build SRT from approved clips' dialogue / shot fields. Returns meta."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cues: list[str] = []
    t = 0.0
    n = 0
    for cl in episode.get("clips") or []:
        if cl.get("status") != "approved":
            continue
        shot = cl.get("shot") or {}
        text = (shot.get("dialogue") or shot.get("visual") or cl.get("id") or "").strip()
        if not text:
            continue
        try:
            dur = float(shot.get("target_sec") or (cl.get("assets") or {}).get("render_meta", {}).get("target_sec") or 10)
        except (TypeError, ValueError):
            dur = 10.0
        dur = max(1.0, min(20.0, dur))
        start, end = t, t + dur
        n += 1
        # escape for SRT
        body = text.replace("\r\n", "\n").replace("\r", "\n")
        cues.append(f"{n}\n{_sec_to_ts(start)} --> {_sec_to_ts(end)}\n{body}\n")
        t = end
    out_path.write_text("\n".join(cues) + ("\n" if cues else ""), encoding="utf-8")
    return {"cues": n, "duration_sec": t, "path": str(out_path), "format": "srt"}


def burn_subtitles(ffmpeg: str, video_in: Path, srt: Path, video_out: Path) -> dict:
    """Burn SRT onto video with ffmpeg subtitles filter. Falls back to copy if fail."""
    import subprocess

    video_out = Path(video_out)
    video_out.parent.mkdir(parents=True, exist_ok=True)
    # escape path for subtitles filter (Windows-ish + quotes)
    srt_esc = str(srt.resolve()).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    cmd = [
        ffmpeg,
        "-y",
        "-i",
        str(video_in),
        "-vf",
        f"subtitles='{srt_esc}':force_style='Fontsize=22,Outline=1,Shadow=0'",
        "-c:a",
        "copy",
        str(video_out),
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=300)
        return {"ok": True, "provider": "ffmpeg_subtitles", "out": str(video_out)}
    except Exception as exc:
        # soft: keep unsurtitled
        try:
            import shutil

            shutil.copy2(video_in, video_out)
        except Exception:
            pass
        return {"ok": False, "error": str(exc)[:300], "out": str(video_out), "fallback": "copy"}

"""Clip render: SVD I2V when weights exist, else Ken Burns still + audio (ffmpeg)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from app.video.providers import _find_ffmpeg, assemble_episode, write_placeholder_clip

CONDA_PY = Path.home() / "miniconda3" / "bin" / "python"
REPO_ROOT = Path(__file__).resolve().parents[2]


def resolve_svd_root() -> Path | None:
    try:
        from app.video.svd_worker import resolve_svd_root as _r

        return _r()
    except Exception:
        return None


def svd_ready() -> bool:
    return resolve_svd_root() is not None


def _run_svd_raw(image: Path, out_mp4: Path, *, seed: int = 0) -> dict:
    py = CONDA_PY if CONDA_PY.exists() else Path(sys.executable)
    worker = REPO_ROOT / "app" / "video" / "svd_worker.py"
    env = os.environ.copy()
    env.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    env.setdefault("HF_HUB_DISABLE_XET", "1")
    cmd = [
        str(py),
        str(worker),
        "--image",
        str(image),
        "--out",
        str(out_mp4),
        "--frames",
        "25",
        "--fps",
        "7",
        "--seed",
        str(int(seed or 0)),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600, env=env, cwd=str(REPO_ROOT))
    line = (proc.stdout or "").strip().splitlines()
    meta = {}
    if line:
        try:
            meta = json.loads(line[-1])
        except Exception:
            meta = {"raw": line[-1][:500]}
    if proc.returncode != 0 or not meta.get("ok") or not out_mp4.exists():
        meta = dict(meta or {})
        meta["ok"] = False
        meta["returncode"] = proc.returncode
        err = (proc.stderr or "")[-800:]
        if err:
            meta["stderr"] = err
        return meta
    return meta


def _mux_stretch_with_audio(
    ffmpeg: str,
    raw_video: Path,
    audio: Path | None,
    out: Path,
    seconds: float,
) -> None:
    """Loop/trim SVD clip to target length and mux TTS (apad to whole_dur)."""
    sec = max(0.5, float(seconds))
    has_audio = bool(audio and Path(audio).exists() and Path(audio).stat().st_size > 44)
    # -stream_loop -1 then -t sec stretches short SVD (~3–4s) to storyboard length
    cmd = [ffmpeg, "-y", "-stream_loop", "-1", "-i", str(raw_video)]
    if has_audio:
        cmd += ["-i", str(audio)]
    cmd += [
        "-t",
        str(sec),
        "-vf",
        "scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,fps=24,format=yuv420p",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
    ]
    if has_audio:
        cmd += ["-af", f"apad=whole_dur={sec}", "-c:a", "aac", str(out)]
    else:
        cmd += ["-an", str(out)]
    subprocess.run(cmd, check=True, capture_output=True, timeout=180)


def render_still_motion_clip(
    path: Path,
    *,
    image: Path | None,
    audio: Path | None,
    seconds: float = 10.0,
    title: str = "",
    seed: str | int = "",
) -> dict:
    """Prefer SVD I2V; fall back to Ken Burns + TTS. Lip-sync reserved."""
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
        "i2v": "not_ready",
        "svd_ready": svd_ready(),
    }

    # --- try real I2V ---
    if ffmpeg and image and Path(image).exists() and svd_ready():
        raw = path.with_name(path.stem + ".svd_raw.mp4")
        try:
            seed_i = int(str(seed).strip() or "0") if str(seed).strip().isdigit() else abs(hash(str(seed))) % (2**31)
            svd_meta = _run_svd_raw(Path(image), raw, seed=seed_i)
            if svd_meta.get("ok") and raw.exists():
                _mux_stretch_with_audio(ffmpeg, raw, audio, path, sec)
                try:
                    raw.unlink(missing_ok=True)
                except Exception:
                    pass
                meta.update(
                    {
                        "provider": "svd-xt",
                        "i2v": "svd-xt",
                        "has_audio": bool(audio and Path(audio).exists()),
                        "svd": {k: svd_meta[k] for k in ("frames", "fps", "model", "device") if k in svd_meta},
                    }
                )
                path.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
                return meta
            meta["svd_error"] = svd_meta
        except Exception as exc:
            meta["svd_error"] = str(exc)

    # --- Ken Burns fallback ---
    meta["i2v"] = "fallback_kenburns" if meta.get("svd_ready") else "not_ready"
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
        meta["provider"] = "ffmpeg_kenburns"
        meta["has_audio"] = has_audio
        meta["audio_pad_to_sec"] = sec if has_audio else None
        path.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return meta
    except Exception as exc:
        meta["ffmpeg_error"] = str(exc)
        meta["fallback"] = "placeholder"
        return write_placeholder_clip(path, image=image, audio=audio, seconds=sec, title=title)


class LocalVideoProvider:
    name = "svd_or_kenburns"

    def render_clip(
        self,
        path: Path,
        *,
        image: Path | None,
        audio: Path | None,
        seconds: float,
        title: str = "",
        seed: str | int = "",
    ) -> dict:
        return render_still_motion_clip(
            path, image=image, audio=audio, seconds=seconds, title=title, seed=seed
        )

    def assemble(self, path: Path, clips: list[Path]) -> dict:
        return assemble_episode(path, clips)

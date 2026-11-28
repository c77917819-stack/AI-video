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


def resolve_wan_root() -> Path | None:
    try:
        from app.video.wan_worker import resolve_wan_root as _r

        return _r()
    except Exception:
        return None


def wan_ready() -> bool:
    try:
        from app.video.wan_worker import wan_ready as _w

        return bool(_w())
    except Exception:
        return False


def ltx_ready() -> bool:
    try:
        from app.video.ltx_worker import ltx_ready as _l

        return bool(_l())
    except Exception:
        return False


def ltx_runnable() -> bool:
    try:
        from app.video.ltx_worker import ltx_runnable as _l

        return bool(_l())
    except Exception:
        return False


def _run_wan_raw(
    image: Path,
    out_mp4: Path,
    *,
    seed: int = 0,
    motion: float = 0.5,
    prompt: str = "",
) -> dict:
    py = CONDA_PY if CONDA_PY.exists() else Path(sys.executable)
    worker = REPO_ROOT / "app" / "video" / "wan_worker.py"
    env = os.environ.copy()
    env.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    env.setdefault("HF_HUB_DISABLE_XET", "1")
    # 成片默认走 T2V-1.3B，禁止 14B 抢默认
    env.setdefault("AI_VIDEO_WAN_PREFER", "1.3b")
    cmd = [
        str(py),
        str(worker),
        "--image",
        str(image),
        "--out",
        str(out_mp4),
        "--seed",
        str(int(seed or 0)),
        "--motion",
        str(float(motion)),
        "--frames",
        # 默认 33（4n+1）；过短如 9 帧再拉到 10s 会像静图
        str(int(os.environ.get("AI_VIDEO_WAN_FRAMES") or 33)),
        "--steps",
        str(int(os.environ.get("AI_VIDEO_WAN_STEPS") or 24)),
        "--prompt",
        prompt or "cinematic natural motion",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800, env=env, cwd=str(REPO_ROOT))
    line = (proc.stdout or "").strip().splitlines()
    meta: dict = {}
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


def _run_svd_raw(
    image: Path,
    out_mp4: Path,
    *,
    seed: int = 0,
    motion_bucket_id: int = 127,
) -> dict:
    py = CONDA_PY if CONDA_PY.exists() else Path(sys.executable)
    worker = REPO_ROOT / "app" / "video" / "svd_worker.py"
    env = os.environ.copy()
    env.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    env.setdefault("HF_HUB_DISABLE_XET", "1")
    motion = max(40, min(180, int(motion_bucket_id or 127)))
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
        "--motion",
        str(motion),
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
    camera: dict | None = None,
) -> dict:
    """Prefer LTX → Wan → SVD → Ken Burns + TTS. Lip-sync reserved."""
    from app.video.camera import kenburns_zoompan, normalize_camera
    from app.video.ltx_worker import clamp_motion_scale, generate_i2v as ltx_generate_i2v, serial_unload

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = _find_ffmpeg()
    sec = max(0.5, float(seconds or 10))
    cam = normalize_camera(camera)
    meta: dict = {
        "provider": "ffmpeg_kenburns",
        "ffmpeg": bool(ffmpeg),
        "seconds": sec,
        "title": title,
        "lip_sync": "reserved",
        "i2v": "not_ready",
        "ltx_ready": ltx_ready(),
        "ltx_runnable": ltx_runnable(),
        "wan_ready": wan_ready(),
        "svd_ready": svd_ready(),
        "camera": cam,
        "default_engine": "ltx-2.5-distilled-Q5_K_M",
    }

    seed_i = int(str(seed).strip() or "0") if str(seed).strip().isdigit() else abs(hash(str(seed))) % (2**31)
    intensity = float(cam.get("intensity") or 0.5)
    motion = clamp_motion_scale(intensity)

    # --- LTX-2.5 default when GGUF verified (runner optional; soft-fail → Wan) ---
    if ffmpeg and image and Path(image).exists() and ltx_ready():
        raw = path.with_name(path.stem + ".ltx_raw.mp4")
        try:
            serial_unload("pre_ltx_clip")
            ltx_meta = ltx_generate_i2v(
                Path(image),
                raw,
                prompt=str((camera or {}).get("note") or title or ""),
                seed=seed_i,
                motion=motion,
            )
            if ltx_meta.get("ok") and raw.exists():
                _mux_stretch_with_audio(ffmpeg, raw, audio, path, sec)
                try:
                    raw.unlink(missing_ok=True)
                except Exception:
                    pass
                engine_id = "ltx-2.5-distilled-Q5_K_M"
                meta.update(
                    {
                        "provider": "ltx-2.5-q5km",
                        "i2v": engine_id,
                        "video_engine": engine_id,
                        "motion_scale": motion,
                        "has_audio": bool(audio and Path(audio).exists()),
                        "ltx": {
                            k: ltx_meta[k]
                            for k in ("gguf", "runner", "motion_scale", "provider", "verify")
                            if k in ltx_meta
                        },
                    }
                )
                path.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
                return meta
            meta["ltx_error"] = ltx_meta
        except Exception as exc:
            meta["ltx_error"] = str(exc)
        finally:
            serial_unload("post_ltx_clip")

    # --- Wan fallback when LTX missing/unrunnable ---
    if ffmpeg and image and Path(image).exists() and wan_ready():
        raw = path.with_name(path.stem + ".wan_raw.mp4")
        try:
            wan_meta = _run_wan_raw(
                Path(image),
                raw,
                seed=seed_i,
                motion=intensity,
                prompt=str((camera or {}).get("note") or title or ""),
            )
            if wan_meta.get("ok") and raw.exists():
                _mux_stretch_with_audio(ffmpeg, raw, audio, path, sec)
                try:
                    raw.unlink(missing_ok=True)
                except Exception:
                    pass
                wan_provider = str(wan_meta.get("provider") or "")
                wan_root = str(wan_meta.get("model") or resolve_wan_root() or "")
                if "1.3" in wan_provider or "t2v-1.3" in wan_root.lower() or wan_root.endswith("t2v-1.3b"):
                    provider_id = "wan2.1-t2v-1.3b"
                    engine_id = "wan2.1-t2v-1.3b"
                else:
                    provider_id = wan_provider or "wan2.1-i2v"
                    engine_id = "wan2.1-i2v-14b-480p"
                meta.update(
                    {
                        "provider": provider_id,
                        "i2v": engine_id,
                        "video_engine": engine_id,
                        "has_audio": bool(audio and Path(audio).exists()),
                        "wan": {
                            k: wan_meta[k]
                            for k in ("model", "device", "frames", "provider", "task")
                            if k in wan_meta
                        },
                    }
                )
                path.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
                return meta
            meta["wan_error"] = wan_meta
        except Exception as exc:
            meta["wan_error"] = str(exc)

    # --- SVD I2V fallback ---
    if ffmpeg and image and Path(image).exists() and svd_ready():
        raw = path.with_name(path.stem + ".svd_raw.mp4")
        try:
            svd_meta = _run_svd_raw(
                Path(image),
                raw,
                seed=seed_i,
                motion_bucket_id=int(cam.get("motion_bucket_id") or 127),
            )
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
                        "motion_bucket_id": cam.get("motion_bucket_id"),
                        "svd": {k: svd_meta[k] for k in ("frames", "fps", "model", "device") if k in svd_meta},
                    }
                )
                path.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
                return meta
            meta["svd_error"] = svd_meta
        except Exception as exc:
            meta["svd_error"] = str(exc)

    # --- Ken Burns：仅 LTX/Wan/SVD 都失败（或未就绪）才兜底 ---
    meta["i2v"] = (
        "fallback_kenburns"
        if (meta.get("ltx_ready") or meta.get("wan_ready") or meta.get("svd_ready"))
        else "not_ready"
    )
    if meta.get("ltx_error"):
        meta["fallback_reason"] = "ltx_failed"
    elif meta.get("wan_error"):
        meta["fallback_reason"] = "wan_failed"
    elif meta.get("svd_error"):
        meta["fallback_reason"] = "svd_failed"
    else:
        meta["fallback_reason"] = "i2v_not_ready"
    if not ffmpeg or not image or not Path(image).exists():
        meta["fallback"] = "placeholder"
        return write_placeholder_clip(path, image=image, audio=audio, seconds=sec, title=title)

    frames = max(12, int(sec * 24))
    zp = kenburns_zoompan(cam["move"], float(cam["intensity"]), frames=frames)
    vf = (
        "scale=1280:720:force_original_aspect_ratio=increase,"
        "crop=1280:720,"
        f"{zp},"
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
    name = "wan_svd_or_kenburns"

    def render_clip(
        self,
        path: Path,
        *,
        image: Path | None,
        audio: Path | None,
        seconds: float,
        title: str = "",
        seed: str | int = "",
        camera: dict | None = None,
    ) -> dict:
        return render_still_motion_clip(
            path,
            image=image,
            audio=audio,
            seconds=seconds,
            title=title,
            seed=seed,
            camera=camera,
        )

    def assemble(self, path: Path, clips: list[Path], srt_path: Path | None = None, **kwargs) -> dict:
        return assemble_episode(path, clips, srt_path=srt_path, **kwargs)

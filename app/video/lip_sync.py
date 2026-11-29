"""Lip-sync: LatentSync (required). Hard-fail when missing/failed.

Order contract: TTS wav ready → LatentSync(video, wav) → FFmpeg mux/assemble.
"""

from __future__ import annotations

import os
from pathlib import Path


class LipSyncError(RuntimeError):
    """Raised when LatentSync is required but missing or fails."""


def latentsync_ready() -> bool:
    try:
        from app.video.latentsync_runner import latentsync_ready as _ready

        return bool(_ready().get("ok"))
    except Exception:
        return False


def lip_sync_status() -> dict:
    try:
        from app.video.latentsync_runner import latentsync_ready as _ready

        st = _ready()
    except Exception as exc:
        st = {"ok": False, "error": str(exc)[:200]}
    return {
        "ready": bool(st.get("ok")),
        "provider": "latentsync-1.6",
        "engine": st,
        "note": "TTS 后、FFmpeg 前强制 LatentSync；失败硬报错。",
    }


def apply_lip_sync(
    *,
    clip_mp4: Path,
    audio: Path | None,
    out_mp4: Path | None = None,
    seed: int = 1247,
    hard: bool = True,
) -> dict:
    """Run LatentSync on clip+audio. hard=True → raise LipSyncError on failure."""
    from app.video.latentsync_runner import run_latentsync

    clip_mp4 = Path(clip_mp4)
    out = Path(out_mp4) if out_mp4 else clip_mp4.with_name(clip_mp4.stem + ".lipsync.mp4")
    if not clip_mp4.is_file():
        meta = {"ok": False, "lip_sync": "latentsync_failed", "error": "no_clip", "clip": str(clip_mp4)}
        if hard:
            raise LipSyncError(meta["error"])
        return meta
    if not audio or not Path(audio).is_file():
        meta = {"ok": False, "lip_sync": "latentsync_failed", "error": "no_audio"}
        if hard:
            raise LipSyncError("LatentSync 缺少 TTS 音轨")
        return meta

    # Free Unsloth LTX VRAM first — LatentSync needs ~GPU; local empty_cache alone is not enough.
    try:
        from app.video.ltx_runner import unload_unsloth_video

        unload_unsloth_video("pre_latentsync")
    except Exception:
        pass
    try:
        from app.video.ltx_worker import serial_unload

        serial_unload("pre_latentsync")
    except Exception:
        pass

    try:
        result = run_latentsync(video=clip_mp4, audio=Path(audio), out=out, seed=int(seed or 1247))
    finally:
        try:
            from app.video.ltx_worker import serial_unload

            serial_unload("post_latentsync")
        except Exception:
            pass
        # Reload LTX for the next clip (ensure_unsloth_video_loaded is also called on generate).
        try:
            from app.video.ltx_runner import ensure_unsloth_video_loaded

            ensure_unsloth_video_loaded()
        except Exception:
            pass

    if not result.get("ok"):
        meta = {
            "ok": False,
            "lip_sync": "latentsync_failed",
            "error": result.get("error") or "latentsync_failed",
            "detail": result,
        }
        if hard:
            raise LipSyncError(
                f"LatentSync 失败：{meta['error']} {(result.get('stderr') or result.get('detail') or '')}"[:500]
            )
        return meta

    # replace original clip with lipsynced output when writing sidecar then swap
    if out.resolve() != clip_mp4.resolve():
        try:
            out.replace(clip_mp4)
            final = clip_mp4
        except Exception:
            final = out
    else:
        final = clip_mp4
    return {
        "ok": True,
        "lip_sync": "latentsync",
        "provider": "latentsync-1.6",
        "out": str(final),
        "bytes": Path(final).stat().st_size if Path(final).is_file() else 0,
        "meta": {k: result[k] for k in ("steps", "guidance", "ckpt") if k in result},
    }

"""Lip-sync hook (Wav2Lip optional). Default: reserved no-op.

Set AI_VIDEO_WAV2LIP=/path/to/inference.py (or a wrapper script) to enable.
Wrapper CLI contract:
  python inference.py --face clip.mp4 --audio voice.wav --outfile clip.lipsync.mp4
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


def wav2lip_ready() -> bool:
    script = (os.environ.get("AI_VIDEO_WAV2LIP") or "").strip()
    return bool(script and Path(script).exists())


def lip_sync_status() -> dict:
    return {
        "ready": wav2lip_ready(),
        "script": (os.environ.get("AI_VIDEO_WAV2LIP") or ""),
        "note": "未配置时标 reserved；配置 AI_VIDEO_WAV2LIP 后在 render 后尝试口型。",
    }


def apply_lip_sync(
    *,
    clip_mp4: Path,
    audio: Path | None,
    out_mp4: Path | None = None,
) -> dict:
    """Best-effort Wav2Lip. Returns meta; never raises for missing tooling."""
    clip_mp4 = Path(clip_mp4)
    out = Path(out_mp4) if out_mp4 else clip_mp4.with_name(clip_mp4.stem + ".lipsync.mp4")
    if not wav2lip_ready():
        return {"ok": False, "lip_sync": "reserved", "reason": "wav2lip_not_configured"}
    if not clip_mp4.is_file():
        return {"ok": False, "lip_sync": "reserved", "reason": "no_clip"}
    if not audio or not Path(audio).is_file():
        return {"ok": False, "lip_sync": "reserved", "reason": "no_audio"}
    script = Path(os.environ["AI_VIDEO_WAV2LIP"])
    py = Path.home() / "miniconda3" / "bin" / "python"
    cmd = [
        str(py if py.exists() else "python3"),
        str(script),
        "--face",
        str(clip_mp4),
        "--audio",
        str(audio),
        "--outfile",
        str(out),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
        if proc.returncode == 0 and out.is_file():
            # replace original clip
            try:
                out.replace(clip_mp4)
            except Exception:
                pass
            return {"ok": True, "lip_sync": "wav2lip", "out": str(clip_mp4)}
        return {
            "ok": False,
            "lip_sync": "wav2lip_failed",
            "returncode": proc.returncode,
            "stderr": (proc.stderr or "")[-400:],
        }
    except Exception as exc:
        return {"ok": False, "lip_sync": "wav2lip_error", "error": str(exc)[:300]}

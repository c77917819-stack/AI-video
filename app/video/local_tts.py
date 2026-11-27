"""Real TTS via edge-tts (Chinese voices). Falls back to silent wav if offline."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

from app.video.providers import _find_ffmpeg, write_silent_wav

DEFAULT_VOICE = "zh-CN-XiaoxiaoNeural"
ALT_VOICES = {
    "female": "zh-CN-XiaoxiaoNeural",
    "male": "zh-CN-YunxiNeural",
    "narrator": "zh-CN-YunyangNeural",
}


def _run_edge_tts(text: str, out_mp3: Path, *, voice: str) -> None:
    async def _go() -> None:
        import edge_tts

        communicate = edge_tts.Communicate(text=text or "……", voice=voice)
        await communicate.save(str(out_mp3))

    asyncio.run(_go())


def _mp3_to_wav(mp3: Path, wav: Path) -> bool:
    ffmpeg = _find_ffmpeg()
    if not ffmpeg:
        return False
    cmd = [ffmpeg, "-y", "-i", str(mp3), "-ar", "22050", "-ac", "1", str(wav)]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=60)
        return wav.exists() and wav.stat().st_size > 44
    except Exception:
        return False


def _pad_or_trim_wav(path: Path, seconds: float) -> float:
    """Force WAV duration ≈ seconds (apad/atrim). Returns final duration."""
    ffmpeg = _find_ffmpeg()
    if not ffmpeg or seconds <= 0 or not path.exists():
        return 0.0
    tmp = path.with_suffix(".pad.wav")
    sec = max(0.5, float(seconds))
    cmd = [
        ffmpeg,
        "-y",
        "-i",
        str(path),
        "-af",
        f"apad=whole_dur={sec},atrim=0:{sec}",
        "-ar",
        "22050",
        "-ac",
        "1",
        str(tmp),
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=60)
        if tmp.exists() and tmp.stat().st_size > 44:
            tmp.replace(path)
            return sec
    except Exception:
        pass
    return 0.0


def synthesize_edge_tts(
    path: Path,
    *,
    text: str = "",
    seconds: float | None = None,
    voice: str | None = None,
) -> dict:
    """Write WAV to path. Returns meta dict."""
    path = Path(path)
    if path.suffix.lower() != ".wav":
        path = path.with_suffix(".wav")
    path.parent.mkdir(parents=True, exist_ok=True)
    voice_key = voice or DEFAULT_VOICE
    voice = ALT_VOICES.get(voice_key, voice_key)
    meta: dict = {"provider": "edge-tts", "voice": voice, "text_len": len(text or ""), "path": str(path)}
    target = float(seconds) if seconds is not None else 0.0

    try:
        mp3 = path.with_suffix(".mp3")
        _run_edge_tts(text or "……", mp3, voice=voice)
        if not _mp3_to_wav(mp3, path):
            raise RuntimeError("ffmpeg 无法将 edge-tts mp3 转为 wav")
        meta["format"] = "wav"
        meta["mp3"] = str(mp3)
        if target > 0:
            got = _pad_or_trim_wav(path, target)
            if got:
                meta["seconds"] = got
                meta["padded_to"] = got
        path.with_suffix(".tts.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return meta
    except Exception as exc:
        meta["provider"] = "edge-tts-fallback-silent"
        meta["error"] = str(exc)
        sec = target if target > 0 else max(1.5, min(12.0, 0.08 * max(1, len(text or ""))))
        write_silent_wav(path, seconds=sec)
        meta["seconds"] = sec
        path.with_suffix(".tts.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return meta


class EdgeTTSProvider:
    name = "edge-tts"

    def synthesize(self, path: Path, *, text: str = "", seconds: float | None = None, voice: str | None = None) -> Path:
        path = Path(path)
        if path.suffix.lower() != ".wav":
            path = path.with_suffix(".wav")
        synthesize_edge_tts(path, text=text, seconds=seconds, voice=voice)
        return path

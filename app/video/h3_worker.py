"""MiniMax-H3 Ref2VA worker: readiness check + audio+image lip-sync path.

Ref2VA transformer weights may still be downloading. Callers must surface a clear
error — never silently fall back to looping a short LTX clip for H3-scheduled shots.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

H3_ROOT_CANDIDATES = [
    Path(os.environ.get("AI_VIDEO_H3_ROOT") or ""),
    Path("/data4/MiniMax-H3"),
    Path.home() / "Models" / "MiniMax-H3",
]
REF2VA_SHARDS = 13
ENGINE_ID = "h3_ref2va"


def resolve_h3_root() -> Path | None:
    for p in H3_ROOT_CANDIDATES:
        if p and str(p) and (p / "Ref2VA").is_dir():
            return p.resolve()
        if p and str(p) and (p / "model_index.json").is_file():
            return p.resolve()
    return None


def ref2va_dir(root: Path | None = None) -> Path | None:
    root = root or resolve_h3_root()
    if not root:
        return None
    d = root / "Ref2VA"
    return d if d.is_dir() else None


def ref2va_status() -> dict:
    """Report whether Ref2VA weights are complete enough to run."""
    root = resolve_h3_root()
    if not root:
        return {
            "ok": False,
            "ready": False,
            "error": "h3_root_missing",
            "hint": "设置 AI_VIDEO_H3_ROOT 或把 MiniMax-H3 放到 /data4/MiniMax-H3",
            "engine": ENGINE_ID,
        }
    ref = root / "Ref2VA"
    if not ref.is_dir():
        return {
            "ok": False,
            "ready": False,
            "error": "ref2va_missing",
            "root": str(root),
            "hint": "需要 Ref2VA 分区（音频参考对口型）；FL2VA 不能接外部 edge-tts 音频",
            "engine": ENGINE_ID,
        }
    tf = ref / "transformer"
    index = tf / "model.safetensors.index.json"
    expected = [f"model-{i:05d}-of-{REF2VA_SHARDS:05d}.safetensors" for i in range(1, REF2VA_SHARDS + 1)]
    present = []
    incomplete = []
    missing = []
    if tf.is_dir():
        for name in expected:
            p = tf / name
            inc = Path(str(p) + ".incomplete")
            if p.is_file() and p.stat().st_size > 1_000_000:
                present.append(name)
            elif inc.exists():
                incomplete.append(name)
            else:
                missing.append(name)
    else:
        missing = list(expected)
    ready = bool(index.is_file()) and not missing and not incomplete and len(present) == REF2VA_SHARDS
    bytes_present = 0
    if tf.is_dir():
        for p in tf.glob("model-*.safetensors*"):
            try:
                bytes_present += p.stat().st_size
            except OSError:
                pass
    return {
        "ok": ready,
        "ready": ready,
        "error": None if ready else "ref2va_weights_incomplete",
        "root": str(root),
        "ref2va": str(ref),
        "shards_present": len(present),
        "shards_total": REF2VA_SHARDS,
        "incomplete": incomplete,
        "missing": missing[:8],
        "bytes_present": bytes_present,
        "hint": (
            None
            if ready
            else "Ref2VA transformer 仍在下载/未齐；H3 对口型不可用。禁止回落到 LTX 2 秒循环拉长。"
        ),
        "engine": ENGINE_ID,
    }


def h3_ready() -> bool:
    return bool(ref2va_status().get("ready"))


def generate_ref2va(
    image: Path,
    audio: Path,
    out_mp4: Path,
    *,
    prompt: str = "",
    seconds: float = 6.0,
    seed: int = 0,
) -> dict:
    """Run Ref2VA (image + audio → lip-synced video). Clear error if weights incomplete."""
    st = ref2va_status()
    meta = {
        "ok": False,
        "provider": ENGINE_ID,
        "video_engine": ENGINE_ID,
        "i2v": ENGINE_ID,
        "ref2va": st,
        "seconds": float(seconds),
        "fallback_disabled": True,
    }
    if not st.get("ready"):
        meta["error"] = "h3_ref2va_not_ready"
        meta["error_message"] = (
            "H3 Ref2VA 权重未就绪，无法做音画同步成片；"
            "已禁止回落 LTX 循环拉长。"
            f"进度 {st.get('shards_present')}/{st.get('shards_total')}。"
        )
        return meta
    image = Path(image)
    audio = Path(audio)
    out_mp4 = Path(out_mp4)
    if not image.is_file():
        meta["error"] = "h3_image_missing"
        meta["error_message"] = "H3 需要 Flux 首帧图"
        return meta
    if not audio.is_file() or audio.stat().st_size < 44:
        meta["error"] = "h3_audio_missing"
        meta["error_message"] = "H3 Ref2VA 需要 edge-tts 音频（对口型由 TTS 控声）"
        return meta

    # Real call path: subprocess into torch env when available; still explicit on failure.
    py = Path(os.environ.get("AI_VIDEO_H3_PYTHON") or "/data4/data2_backup/ai-video-torch26/bin/python")
    if not py.is_file():
        meta["error"] = "h3_python_missing"
        meta["error_message"] = f"找不到 H3 Python 环境：{py}"
        return meta

    runner = Path(__file__).resolve().parent / "h3_runner.py"
    import subprocess
    import sys

    cmd = [
        str(py if py.is_file() else sys.executable),
        str(runner),
        "--image",
        str(image),
        "--audio",
        str(audio),
        "--out",
        str(out_mp4),
        "--prompt",
        prompt or "cinematic talking shot, natural lip sync",
        "--seconds",
        str(max(5.0, min(8.0, float(seconds or 6)))),
        "--seed",
        str(int(seed or 0)),
        "--ref2va",
        str(st.get("ref2va") or ""),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800, cwd=str(Path(__file__).resolve().parents[2]))
    except Exception as exc:
        meta["error"] = "h3_runner_exception"
        meta["error_message"] = f"H3 runner 启动失败：{exc}"
        return meta
    line = (proc.stdout or "").strip().splitlines()
    parsed: dict = {}
    if line:
        try:
            parsed = json.loads(line[-1])
        except Exception:
            parsed = {"raw": line[-1][:500]}
    if proc.returncode != 0 or not parsed.get("ok") or not out_mp4.exists():
        meta["error"] = parsed.get("error") or "h3_ref2va_failed"
        meta["error_message"] = str(
            parsed.get("error_message")
            or parsed.get("error")
            or (proc.stderr or "")[-600]
            or "H3 Ref2VA 失败"
        )[:500]
        meta["stderr"] = (proc.stderr or "")[-800:]
        meta["returncode"] = proc.returncode
        meta["runner"] = parsed
        return meta
    meta.update(parsed)
    meta["ok"] = True
    meta["path"] = str(out_mp4)
    return meta

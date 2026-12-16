"""LTX-2.5 Distilled I2V (GGUF Q5_K_M) — sole default video engine.

No Wan/SVD/KenBurns fallback: caller hard-fails on error.
motion_scale hard-clamped to 0.2–0.4.
Strict serial unload: empty_cache before/after generate.

GGUF alone is the DiT; full generate needs Unsloth/Comfy companions or
AI_VIDEO_LTX=/path/to/runner.py (CLI: --image --out --prompt --seed --motion).
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import subprocess
import sys
from pathlib import Path

LTX_EXPECT = 15631524224  # distilled Q5_K_M exact
LTX_NAME = "ltx-2.5-22b-distilled-Q5_K_M.gguf"
MOTION_MIN = 0.2
MOTION_MAX = 0.4


def clamp_motion_scale(value: float | None, default: float = 0.3) -> float:
    try:
        v = float(value) if value is not None else float(default)
    except (TypeError, ValueError):
        v = float(default)
    return max(MOTION_MIN, min(MOTION_MAX, v))


def resolve_ltx_gguf() -> Path | None:
    cands = [
        Path(os.environ.get("AI_VIDEO_LTX_GGUF") or ""),
        Path.home() / "Models" / "ltx-2.5" / "distilled" / LTX_NAME,
        Path("/data5/ltx-2.5/distilled") / LTX_NAME,
        Path("/mnt/models-extra/ltx-2.5/distilled") / LTX_NAME,
    ]
    for p in cands:
        if not p or not str(p):
            continue
        try:
            if p.is_file() and p.stat().st_size >= LTX_EXPECT - 1024:
                return p.resolve()
        except OSError:
            continue
    return None


def ltx_weights_ready() -> bool:
    return resolve_ltx_gguf() is not None


def resolve_ltx_runner() -> Path | None:
    """Prefer AI_VIDEO_LTX; else built-in app/video/ltx_runner.py."""
    cands = [
        Path(os.environ.get("AI_VIDEO_LTX") or ""),
        Path(__file__).resolve().parent / "ltx_runner.py",
    ]
    for p in cands:
        if p and str(p) and p.is_file():
            return p.resolve()
    return None


def ltx_ready() -> bool:
    """Default-engine gate: verified GGUF on disk (runner optional; else soft-fail→Wan)."""
    return ltx_weights_ready()


def ltx_runnable() -> bool:
    """Runnable when GGUF + runner exist; Unsloth API is the sole generate path."""
    if not (ltx_weights_ready() and resolve_ltx_runner()):
        return False
    try:
        from app.video.ltx_runner import resolve_unsloth_key

        return bool(resolve_unsloth_key())
    except Exception:
        return False


def serial_unload(tag: str = "ltx") -> dict:
    """Strict A800 discipline: drop refs + empty_cache before/after big stages."""
    info: dict = {"tag": tag, "cuda": False}
    try:
        import torch

        info["cuda"] = bool(torch.cuda.is_available())
        if info["cuda"]:
            try:
                torch.cuda.synchronize()
            except Exception:
                pass
            gc.collect()
            torch.cuda.empty_cache()
            try:
                info["mem_allocated_mb"] = round(torch.cuda.memory_allocated() / (1024 * 1024), 1)
                info["mem_reserved_mb"] = round(torch.cuda.memory_reserved() / (1024 * 1024), 1)
            except Exception:
                pass
        else:
            gc.collect()
    except Exception as exc:
        info["error"] = f"{type(exc).__name__}: {exc}"
        gc.collect()
    return info


def verify_gguf() -> dict:
    path = resolve_ltx_gguf()
    if not path:
        return {"ok": False, "expect": LTX_EXPECT, "path": None, "size": 0}
    size = path.stat().st_size
    return {
        "ok": size >= LTX_EXPECT - 1024,
        "path": str(path),
        "size": size,
        "expect": LTX_EXPECT,
        "match": size == LTX_EXPECT,
    }


def _run_external(
    image: Path,
    out: Path,
    *,
    prompt: str,
    seed: int,
    motion: float,
) -> dict:
    runner = resolve_ltx_runner()
    if not runner:
        return {"ok": False, "error": "ltx_runner_missing", "hint": "set AI_VIDEO_LTX=runner.py"}
    gguf = resolve_ltx_gguf()
    # Prefer dedicated LTX venv (torch>=2.6 + diffusers LTX2); else current interpreter
    repo_root = Path(__file__).resolve().parents[2]
    py_cands = [
        Path(os.environ.get("AI_VIDEO_LTX_PYTHON") or ""),
        Path("/mnt/models-ltx/ltx-venv/bin/python"),
        Path(sys.executable),
    ]
    py = next((p for p in py_cands if p and p.is_file()), Path(sys.executable))
    if runner.name == "ltx_runner.py" and (runner.parent / "__init__.py").exists():
        cmd = [str(py), "-m", "app.video.ltx_runner"]
    else:
        cmd = [str(py), str(runner)]
    cmd += [
        "--image",
        str(image),
        "--out",
        str(out),
        "--prompt",
        prompt or "cinematic natural motion, subtle camera",
        "--seed",
        str(int(seed or 0)),
        "--motion",
        str(motion),
    ]
    if gguf:
        cmd += ["--gguf", str(gguf)]
    env = os.environ.copy()
    env.setdefault("AI_VIDEO_LTX_GGUF", str(gguf) if gguf else "")
    env.setdefault("AI_VIDEO_LTX", str(runner))
    pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(repo_root) + (os.pathsep + pp if pp else "")
    serial_unload("pre_ltx_external")
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=2400, env=env, cwd=str(repo_root)
        )
    finally:
        serial_unload("post_ltx_external")
    meta: dict = {}
    for line in reversed((proc.stdout or "").strip().splitlines() or []):
        try:
            meta = json.loads(line)
            break
        except Exception:
            continue
    if not meta:
        meta = {"ok": False, "raw": (proc.stdout or "")[-400:]}
    meta["returncode"] = proc.returncode
    if proc.returncode != 0 or not out.exists():
        meta["ok"] = False
        err = (proc.stderr or "")[-800:]
        if err:
            meta["stderr"] = err
    else:
        meta["ok"] = True
    meta["provider"] = "ltx-2.5-q5km"
    meta["video_engine"] = "ltx-2.5-distilled-Q5_K_M"
    meta["motion_scale"] = motion
    meta["gguf"] = str(gguf) if gguf else ""
    meta["runner"] = str(runner)
    return meta


def generate_i2v(
    image: Path,
    out: Path,
    *,
    prompt: str = "",
    seed: int = 0,
    motion: float | None = None,
) -> dict:
    """Default I2V entry. Soft-fails when only GGUF is present (no runner/companions)."""
    ver = verify_gguf()
    if not ver.get("ok"):
        return {"ok": False, "error": "ltx_gguf_missing_or_size", "verify": ver}
    motion_s = clamp_motion_scale(motion)
    image = Path(image)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    if not image.is_file():
        return {"ok": False, "error": "ltx_image_missing", "image": str(image)}

    if resolve_ltx_runner():
        return _run_external(image, out, prompt=prompt, seed=seed, motion=motion_s)

    # Should not reach here when built-in runner resolves; keep soft-fail for Wan
    serial_unload("ltx_skip_no_runner")
    return {
        "ok": False,
        "error": "ltx_runner_missing",
        "verify": ver,
        "motion_scale": motion_s,
        "provider": "ltx-2.5-q5km",
        "video_engine": "ltx-2.5-distilled-Q5_K_M",
        "hint": "GGUF OK but AI_VIDEO_LTX runner path missing",
        "default_engine": True,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--prompt", default="")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--motion", type=float, default=0.3)
    ap.add_argument("--verify-only", action="store_true")
    args = ap.parse_args()
    if args.verify_only:
        print(json.dumps({"ok": True, **verify_gguf(), "ready": ltx_ready()}, ensure_ascii=False))
        return 0
    meta = generate_i2v(
        Path(args.image),
        Path(args.out),
        prompt=args.prompt,
        seed=args.seed,
        motion=args.motion,
    )
    print(json.dumps(meta, ensure_ascii=False))
    return 0 if meta.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

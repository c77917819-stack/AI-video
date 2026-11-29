#!/usr/bin/env python3
"""CLI wrapper: LatentSync lipsync video+audio → out.mp4 (hard-fail).

Usage:
  python app/video/latentsync_runner.py --video in.mp4 --audio in.wav --out out.mp4
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

DEFAULT_REPO = Path("/mnt/models-extra/ltx/LatentSync")
DEFAULT_CKPT = Path("/mnt/models-extra/ltx/latentsync-checkpoints/latentsync_unet.pt")
DEFAULT_WHISPER = Path("/mnt/models-extra/ltx/latentsync-checkpoints/whisper/tiny.pt")
DEFAULT_UNET_CFG = Path("/mnt/models-extra/ltx/LatentSync/configs/unet/stage2_512.yaml")
_PY_CANDIDATES = (
    Path("/mnt/models-extra/ltx/latentsync-venv/bin/python"),
    Path("/home/vipuser/.conda/envs/latentsync/bin/python"),
    Path("/home/vipuser/miniconda3/envs/latentsync/bin/python"),
)


def resolve_repo() -> Path:
    return Path(os.environ.get("AI_VIDEO_LATENTSYNC_REPO") or DEFAULT_REPO)


def resolve_python() -> Path:
    env = (os.environ.get("AI_VIDEO_LATENTSYNC_PYTHON") or "").strip()
    if env:
        return Path(env)
    for cand in _PY_CANDIDATES:
        if cand.is_file():
            return cand
    return _PY_CANDIDATES[0]


def resolve_ckpt() -> Path:
    return Path(os.environ.get("AI_VIDEO_LATENTSYNC_CKPT") or DEFAULT_CKPT)


def latentsync_ready() -> dict:
    repo = resolve_repo()
    py = resolve_python()
    ckpt = resolve_ckpt()
    whisper = Path(os.environ.get("AI_VIDEO_LATENTSYNC_WHISPER") or DEFAULT_WHISPER)
    cfg = Path(os.environ.get("AI_VIDEO_LATENTSYNC_UNET_CFG") or DEFAULT_UNET_CFG)
    ok = bool(
        repo.is_dir()
        and (repo / "scripts" / "inference.py").is_file()
        and py.is_file()
        and ckpt.is_file()
        and ckpt.stat().st_size > 100_000_000
        and whisper.is_file()
        and cfg.is_file()
    )
    return {
        "ok": ok,
        "repo": str(repo),
        "python": str(py),
        "ckpt": str(ckpt),
        "whisper": str(whisper),
        "unet_config": str(cfg),
        "ckpt_bytes": ckpt.stat().st_size if ckpt.is_file() else 0,
    }


def run_latentsync(*, video: Path, audio: Path, out: Path, seed: int = 1247) -> dict:
    st = latentsync_ready()
    if not st.get("ok"):
        return {"ok": False, "error": "latentsync_not_ready", "status": st}
    video, audio, out = Path(video), Path(audio), Path(out)
    if not video.is_file():
        return {"ok": False, "error": "latentsync_video_missing", "video": str(video)}
    if not audio.is_file():
        return {"ok": False, "error": "latentsync_audio_missing", "audio": str(audio)}
    out.parent.mkdir(parents=True, exist_ok=True)
    repo = Path(st["repo"])
    py = Path(st["python"])
    tmp = out.with_name(out.stem + ".latentsync.tmp.mp4")
    if tmp.exists():
        tmp.unlink(missing_ok=True)
    env = os.environ.copy()
    env["HF_HOME"] = env.get("HF_HOME") or "/mnt/models-extra/ltx/hf-cache"
    env["HF_ENDPOINT"] = env.get("HF_ENDPOINT") or "https://hf-mirror.com"
    # Prefer local VAE if present
    vae = Path(os.environ.get("AI_VIDEO_LATENTSYNC_VAE") or "/mnt/models-extra/ltx/sd-vae-ft-mse")
    if vae.is_dir():
        env["AI_VIDEO_LATENTSYNC_VAE"] = str(vae)
    # LatentSync scripts expect ./checkpoints/{unet,whisper} under repo cwd
    ckpt_dir = repo / "checkpoints"
    whisper_dst = ckpt_dir / "whisper" / "tiny.pt"
    unet_dst = ckpt_dir / "latentsync_unet.pt"
    try:
        ckpt_dir.mkdir(parents=True, exist_ok=True)
        (ckpt_dir / "whisper").mkdir(parents=True, exist_ok=True)
        ckpt_src = Path(st["ckpt"])
        whisper_src = Path(st["whisper"])
        if not unet_dst.exists() and ckpt_src.is_file():
            if unet_dst.is_symlink() or unet_dst.exists():
                unet_dst.unlink(missing_ok=True)
            unet_dst.symlink_to(ckpt_src)
        if not whisper_dst.exists() and whisper_src.is_file():
            if whisper_dst.is_symlink() or whisper_dst.exists():
                whisper_dst.unlink(missing_ok=True)
            whisper_dst.symlink_to(whisper_src)
    except OSError as exc:
        return {"ok": False, "error": "latentsync_ckpt_link", "detail": str(exc)[:200]}
    steps = str(os.environ.get("AI_VIDEO_LATENTSYNC_STEPS") or "20")
    guidance = str(os.environ.get("AI_VIDEO_LATENTSYNC_GUIDANCE") or "1.5")
    # use repo-relative checkpoint path so whisper tiny.pt resolution matches upstream
    cmd = [
        str(py),
        "-m",
        "scripts.inference",
        "--unet_config_path",
        st["unet_config"] if Path(st["unet_config"]).is_absolute() else str(repo / st["unet_config"]),
        "--inference_ckpt_path",
        str(unet_dst if unet_dst.exists() else ckpt_src),
        "--inference_steps",
        steps,
        "--guidance_scale",
        guidance,
        "--enable_deepcache",
        "--video_path",
        str(video),
        "--audio_path",
        str(audio),
        "--video_out_path",
        str(tmp),
        "--seed",
        str(int(seed)),
        "--temp_dir",
        str(out.parent / "latentsync_temp"),
    ]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(repo),
            env=env,
            capture_output=True,
            text=True,
            timeout=int(os.environ.get("AI_VIDEO_LATENTSYNC_TIMEOUT") or "1800"),
        )
    except subprocess.TimeoutExpired as exc:
        return {"ok": False, "error": "latentsync_timeout", "detail": str(exc)[:200]}
    except Exception as exc:
        return {"ok": False, "error": f"latentsync_spawn:{type(exc).__name__}", "detail": str(exc)[:300]}

    if proc.returncode != 0 or not tmp.is_file() or tmp.stat().st_size < 1000:
        return {
            "ok": False,
            "error": "latentsync_failed",
            "returncode": proc.returncode,
            "stderr": (proc.stderr or "")[-800:],
            "stdout": (proc.stdout or "")[-400:],
        }
    tmp.replace(out)
    return {
        "ok": True,
        "provider": "latentsync-1.6",
        "out": str(out),
        "bytes": out.stat().st_size,
        "steps": steps,
        "guidance": guidance,
        "ckpt": st["ckpt"],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", default="")
    ap.add_argument("--audio", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--seed", type=int, default=1247)
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    if args.check:
        print(json.dumps(latentsync_ready(), ensure_ascii=False))
        return 0 if latentsync_ready().get("ok") else 1
    if not args.video or not args.audio or not args.out:
        print(json.dumps({"ok": False, "error": "need --video --audio --out"}, ensure_ascii=False))
        return 2
    meta = run_latentsync(video=Path(args.video), audio=Path(args.audio), out=Path(args.out), seed=args.seed)
    print(json.dumps(meta, ensure_ascii=False))
    return 0 if meta.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

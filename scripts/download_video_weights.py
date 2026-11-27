#!/usr/bin/env python3
"""Background download: SVD-XT (I2V) + Flux.1-schnell (image). Wan deferred (disk)."""
from __future__ import annotations

import json
import os
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
os.environ.setdefault("MODELSCOPE_CACHE", str(Path.home() / "Models" / "modelscope"))

BRIEF = Path(__file__).resolve().parents[1] / "artifacts" / "model_download_brief.json"
CACHE = Path.home() / "Models" / "modelscope"


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def disk_free_gb(path: Path) -> float:
    st = os.statvfs(path)
    return (st.f_bavail * st.f_frsize) / (1024**3)


def dir_size_gb(path: Path) -> float:
    if not path.exists():
        return 0.0
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += (Path(root) / f).stat().st_size
            except OSError:
                pass
    return total / (1024**3)


def write_brief(data: dict) -> None:
    BRIEF.parent.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = now_iso()
    data["disk_free_gb"] = round(disk_free_gb(Path.home()), 2)
    BRIEF.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


JOBS = [
    {
        "id": "svd-xt",
        "role": "i2v",
        "model_id": "AI-ModelScope/stable-video-diffusion-img2vid-xt",
        "local_dir": str(CACHE / "models" / "AI-ModelScope--stable-video-diffusion-img2vid-xt"),
        # skip monolith + fp32 duplicates; keep fp16 diffusers layout
        "ignore_patterns": [
            "svd_xt.safetensors",
            "svd_xt_image_decoder.safetensors",
            "unet/diffusion_pytorch_model.safetensors",
            "image_encoder/model.safetensors",
        ],
        "est_gb": 12.0,
        "status": "queued",
        "note": "真 I2V（Stable Video Diffusion XT，diffusers fp16）",
    },
    {
        "id": "flux-schnell",
        "role": "image",
        "model_id": "AI-ModelScope/FLUX.1-schnell",
        "local_dir": str(CACHE / "models" / "AI-ModelScope--FLUX.1-schnell"),
        # skip single-file monolith; keep sharded diffusers + encoders
        "ignore_patterns": [
            "flux1-schnell.safetensors",
            "ae.safetensors",
        ],
        "est_gb": 34.0,
        "status": "queued",
        "note": "生图增强 Flux.1-schnell（需 ComfyUI/diffusers 接线；当前面板仍走 SDXL）",
    },
    {
        "id": "wan2.1-i2v-14b-480p",
        "role": "i2v",
        "model_id": "Wan-AI/Wan2.1-I2V-14B-480P",
        "local_dir": str(CACHE / "models" / "Wan-AI--Wan2.1-I2V-14B-480P"),
        "ignore_patterns": [],
        "est_gb": 82.0,
        "status": "deferred",
        "note": "缺盘：整包约 82G，当前可用约 96G，等 SVD+Flux 落盘后再评估；可选改拉 CogVideoX-5b-I2V(~22G)",
    },
]


def main() -> None:
    brief = {
        "started_at": now_iso(),
        "policy": "background non-blocking; SVD first then Flux; Wan deferred",
        "missing": [
            "ComfyUI :8188 未起 → Flux 工作流暂不可用",
            "Wan2.1-I2V-14B 因体积暂缓",
        ],
        "jobs": JOBS,
        "eta_note": "内网/镜像速率波动大；按 ~20–80MB/s 粗估：SVD ~5–15min，Flux ~15–45min",
    }
    write_brief(brief)

    from modelscope.hub.snapshot_download import snapshot_download

    for job in JOBS:
        if job["status"] == "deferred":
            continue
        job["status"] = "downloading"
        job["started_at"] = now_iso()
        write_brief(brief)
        t0 = time.time()
        try:
            kw = {
                "model_id": job["model_id"],
                "cache_dir": str(CACHE),
                "local_dir": job["local_dir"],
            }
            if job.get("ignore_patterns"):
                kw["ignore_file_pattern"] = job["ignore_patterns"]
            path = snapshot_download(**kw)
            job["status"] = "done"
            job["path"] = str(path)
            job["size_gb"] = round(dir_size_gb(Path(job["local_dir"])), 2)
            job["elapsed_sec"] = int(time.time() - t0)
        except Exception as exc:
            job["status"] = "error"
            job["error"] = f"{type(exc).__name__}: {exc}"
            job["traceback"] = traceback.format_exc()[-1500:]
            job["elapsed_sec"] = int(time.time() - t0)
            # continue next job
        write_brief(brief)

    # symlink helpers for app resolve
    models = Path.home() / "Models"
    svd = Path(JOBS[0]["local_dir"])
    flux = Path(JOBS[1]["local_dir"])
    if svd.exists() and JOBS[0]["status"] == "done":
        link = models / "svd-xt"
        if link.is_symlink() or not link.exists():
            if link.exists() or link.is_symlink():
                link.unlink()
            link.symlink_to(svd)
            JOBS[0]["symlink"] = str(link)
    if flux.exists() and JOBS[1]["status"] == "done":
        link = models / "flux-schnell"
        if link.is_symlink() or not link.exists():
            if link.exists() or link.is_symlink():
                link.unlink()
            link.symlink_to(flux)
            JOBS[1]["symlink"] = str(link)
    write_brief(brief)
    print("DONE", BRIEF)


if __name__ == "__main__":
    main()

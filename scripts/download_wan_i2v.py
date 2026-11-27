#!/usr/bin/env python3
"""Background download: Wan2.1-I2V-14B-480P onto /mnt/models-extra."""
from __future__ import annotations

import json
import os
import time
import traceback
from datetime import datetime
from pathlib import Path

EXTRA = Path("/mnt/models-extra")
CACHE = EXTRA / "modelscope"
LOCAL = CACHE / "models" / "Wan-AI--Wan2.1-I2V-14B-480P"
LINK = Path.home() / "Models" / "wan2.1-i2v-14b-480p"
BRIEF = Path(__file__).resolve().parents[1] / "artifacts" / "model_download_brief.json"
MODEL_ID = "Wan-AI/Wan2.1-I2V-14B-480P"
EST_GB = 82.0

os.environ.setdefault("MODELSCOPE_CACHE", str(CACHE))
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")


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


def load_brief() -> dict:
    if BRIEF.exists():
        try:
            return json.loads(BRIEF.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"jobs": []}


def write_brief(data: dict) -> None:
    BRIEF.parent.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = now_iso()
    data["disk_free_gb"] = round(disk_free_gb(Path("/")), 2)
    data["disk_extra_free_gb"] = round(disk_free_gb(EXTRA), 2)
    BRIEF.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def upsert_wan_job(brief: dict, job: dict) -> None:
    jobs = brief.setdefault("jobs", [])
    for i, j in enumerate(jobs):
        if j.get("id") == job["id"]:
            jobs[i] = {**j, **job}
            return
    jobs.append(job)


def main() -> None:
    if not EXTRA.is_dir() or disk_free_gb(EXTRA) < 70:
        raise SystemExit(f"extra disk not ready: {EXTRA} free={disk_free_gb(EXTRA):.1f}G")

    CACHE.mkdir(parents=True, exist_ok=True)
    brief = load_brief()
    brief["policy"] = "Wan2.1-I2V-14B background on /mnt/models-extra; SVD+Flux already done"
    brief["missing"] = [
        "ComfyUI :8188 未起 → Flux 工作流暂不可用",
        "Wan 权重下载中 → 面板仍走 SVD/Ken Burns 直至 Wan 接线",
    ]
    brief["eta_note"] = "Wan≈82G；按 ~20–80MB/s 粗估约 20–70min（视镜像）"
    brief["wan_target"] = str(LOCAL)

    job = {
        "id": "wan2.1-i2v-14b-480p",
        "role": "i2v",
        "model_id": MODEL_ID,
        "local_dir": str(LOCAL),
        "ignore_patterns": [],
        "est_gb": EST_GB,
        "status": "downloading",
        "note": "真 I2V Wan2.1-I2V-14B-480P → /mnt/models-extra",
        "started_at": now_iso(),
        "mount": "/mnt/models-extra",
    }
    upsert_wan_job(brief, job)
    if "started_at" not in brief:
        brief["started_at"] = job["started_at"]
    write_brief(brief)

    from modelscope.hub.snapshot_download import snapshot_download

    t0 = time.time()
    try:
        path = snapshot_download(
            model_id=MODEL_ID,
            cache_dir=str(CACHE),
            local_dir=str(LOCAL),
        )
        job["status"] = "done"
        job["path"] = str(path)
        job["size_gb"] = round(dir_size_gb(LOCAL), 2)
        job["elapsed_sec"] = int(time.time() - t0)
        LINK.parent.mkdir(parents=True, exist_ok=True)
        if LINK.is_symlink() or LINK.exists():
            LINK.unlink()
        LINK.symlink_to(LOCAL)
        job["symlink"] = str(LINK)
        brief["missing"] = [
            "ComfyUI :8188 未起 → Flux 工作流暂不可用",
            "Wan 已落盘，应用侧接线待接",
        ]
    except Exception as exc:
        job["status"] = "error"
        job["error"] = f"{type(exc).__name__}: {exc}"
        job["traceback"] = traceback.format_exc()[-1500:]
        job["elapsed_sec"] = int(time.time() - t0)
        job["size_gb"] = round(dir_size_gb(LOCAL), 2)
    upsert_wan_job(brief, job)
    write_brief(brief)
    print("DONE", job["status"], BRIEF)


if __name__ == "__main__":
    main()

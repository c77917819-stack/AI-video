#!/usr/bin/env python3
"""手动/批量解码 H3 已去噪待解码镜头（latents.pt → clip_h3.mp4）。

什么时候用：
  - H3 denoise 在跑、decode 积压时，先停 H3（释放 GPU/显存），解 5–10 个样片人工看
    嘴型/身份/背景/手部/音轨；确认没问题再继续批量解码；
  - 解码失败（decode_error.json）的镜头单独重试。

只调用 h3_resident_batch.py --phase decode（独立子进程只加载 VAE/audio_vae，
不加载 DiT；开启 VAE tiling/slicing 分块解码防最后一公里 OOM）。

用法：
  python scripts/decode_pending_clips.py --limit 8          # 按去噪先后解 8 个待解码
  python scripts/decode_pending_clips.py --clips E01_S01_01,E01_S01_05
  python scripts/decode_pending_clips.py --retry-failed     # 只重试上次解码失败的镜头
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTROOT = ROOT / "artifacts" / "h3-E01-resident"
WORK = OUTROOT / "_persistent_work"
RUNS = OUTROOT / "runs"
TORCH_PY = os.environ.get("AI_VIDEO_TORCH_PYTHON", "/data5/ai-video-torch26/bin/python")
MODEL = os.environ.get("H3_MODEL_PATH", "/data5/MiniMax-H3-ref2va-diffusers")


def _has_mp4(d: Path) -> bool:
    p = d / "clip_h3.mp4"
    return p.is_file() and p.stat().st_size > 1000


def _pending_jobs(jobs: list[dict], *, only_failed: bool, ids: list[str] | None) -> list[dict]:
    out: list[dict] = []
    for j in jobs:
        cid = str(j.get("id") or "")
        d = Path(j.get("out_dir") or (RUNS / cid))
        if not (d / "latents.pt").is_file():
            continue
        if _has_mp4(d):
            continue
        failed = (d / "decode_error.json").is_file()
        if ids is not None:
            if cid not in ids:
                continue
        elif only_failed:
            if not failed:
                continue
        out.append(j)
    # 按去噪完成时间排序（谁先出 latents 谁先解），也可复现积压顺序
    def _mtime(j: dict) -> float:
        try:
            return (Path(j["out_dir"]) / "latents.pt").stat().st_mtime
        except Exception:
            return 0.0

    out.sort(key=_mtime)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="解码 H3 已去噪待解码镜头")
    ap.add_argument("--limit", type=int, default=0, help="最多解多少个（0=不限制）")
    ap.add_argument("--clips", default="", help="逗号分隔的指定镜头 ID")
    ap.add_argument("--retry-failed", action="store_true", help="只重试 decode_error.json 的镜头")
    ap.add_argument("--jobs-json", default=str(WORK / "resolved_jobs.json"))
    ap.add_argument("--work-out", default=str(WORK / "decode_gate_jobs.json"))
    ap.add_argument("--phase-log", default=str(WORK / "phase_decode_manual.log"))
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--no-mem-gate", action="store_true")
    args = ap.parse_args()

    doc = json.loads(Path(args.jobs_json).read_text(encoding="utf-8"))
    jobs = doc.get("jobs") if isinstance(doc, dict) else doc
    ids = [c.strip() for c in args.clips.split(",") if c.strip()] or None
    pending = _pending_jobs(jobs or [], only_failed=bool(args.retry_failed), ids=ids)
    if args.limit and args.limit > 0:
        pending = pending[: args.limit]
    if not pending:
        print(json.dumps({"ok": True, "decoded": 0, "message": "没有待解码镜头"}, ensure_ascii=False))
        return 0
    work_out = Path(args.work_out)
    work_out.parent.mkdir(parents=True, exist_ok=True)
    work_out.write_text(json.dumps({"jobs": pending}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    cmd = [
        TORCH_PY,
        str(ROOT / "scripts" / "h3_resident_batch.py"),
        "--phase",
        "decode",
        "--work",
        str(work_out),
        "--phase-log",
        str(args.phase_log),
        "--model",
        str(args.model),
    ]
    if args.no_mem_gate:
        cmd.append("--no-mem-gate")
    env = dict(os.environ)
    env.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
    t0 = time.time()
    log_path = Path(args.phase_log)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(f"\n===== manual decode start {datetime.now().isoformat(timespec='seconds')} clips={[j['id'] for j in pending]} =====\n")
        fh.flush()
        rc = subprocess.run(cmd, cwd=str(ROOT), env=env, stdout=fh, stderr=subprocess.STDOUT).returncode

    ok, failed, missing = [], [], []
    for j in pending:
        d = Path(j["out_dir"])
        if _has_mp4(d):
            ok.append(j["id"])
        elif (d / "decode_error.json").is_file():
            failed.append(j["id"])
        else:
            missing.append(j["id"])
    out = {
        "ok": not failed and not missing,
        "rc": rc,
        "sec": round(time.time() - t0, 1),
        "requested": [j["id"] for j in pending],
        "decoded": ok,
        "failed": failed,
        "missing_output": missing,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""H3 批次 + ReActor 首帧换脸队列都结束后，自动重跑指定镜头（encode→denoise→decode→integrate）。

背景：E01_S06_05 / E01_S06_08 旧首帧质量差，已用云端 API 生成新首帧并排入
artifacts/sb_redo_2026-12-27/reactor_jobs.json。ReActor 与 H3 共用 GPU 锁，必须等
H3 批次结束、ReActor 队列装好新首帧后，才能用新首帧重新编码去噪。

用法：
  python scripts/post_reactor_rerender.py --clips E01_S06_05,E01_S06_08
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
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

NOVEL = os.environ.get("EP1_NOVEL", "10afea3f247d")
TORCH_PY = "/data5/ai-video-torch26/bin/python"
LOG_PATH = ROOT / "artifacts" / "sb_redo_2026-12-27" / "post_reactor_rerender.log"


def _log(evt: str, **kw) -> None:
    rec = {"ts": datetime.now().astimezone().isoformat(timespec="seconds"), "event": evt, **kw}
    line = json.dumps(rec, ensure_ascii=False)
    print(line, flush=True)
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass


def _clip_dir(cid: str) -> Path:
    return ROOT / "data" / "novels" / NOVEL / "video" / "episodes" / "E01" / "clips" / cid


def _storyboard_installed(cid: str) -> bool:
    meta_p = _clip_dir(cid) / "storyboard.meta.json"
    if not meta_p.is_file():
        return False
    try:
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
    except Exception:
        return False
    ig = meta.get("identity_gate") or {}
    return str(meta.get("reactor_status") or "") == "swapped_verified" and bool(ig.get("ok"))


def _queue_active() -> bool:
    try:
        r = subprocess.run(
            ["systemctl", "is-active", "aivideo-reactor-queue"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return (r.stdout or "").strip() == "active"
    except Exception:
        return False


def _gpu_busy() -> bool:
    try:
        from app.video.gpu_lock import gpu_status

        st = gpu_status() or {}
        return bool(st.get("holder")) or bool(st.get("active"))
    except Exception:
        return False


def _clear_redo_pending(clips: list[str]) -> None:
    p = ROOT / "data" / "novels" / NOVEL / "video" / "project.json"
    proj = json.loads(p.read_text(encoding="utf-8"))
    for e in proj.get("episodes") or []:
        if int(e.get("index") or 0) != 1:
            continue
        for cl in e.get("clips") or []:
            if str(cl.get("id") or "") in clips:
                cl.pop("redo_pending", None)
    tmp = p.with_name(f"project.json.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(proj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def run(cmd: list[str], *, env: dict[str, str] | None = None, log_name: str = "") -> int:
    e = dict(os.environ)
    if env:
        e.update(env)
    e.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
    _log("cmd_start", cmd=" ".join(cmd[:4]) + " ...", log=log_name)
    if log_name:
        lp = ROOT / log_name
        lp.parent.mkdir(parents=True, exist_ok=True)
        with lp.open("a", encoding="utf-8") as fh:
            fh.write(f"\n===== {datetime.now().isoformat(timespec='seconds')} {' '.join(cmd)} =====\n")
            fh.flush()
            p = subprocess.run(cmd, cwd=str(ROOT), env=e, stdout=fh, stderr=subprocess.STDOUT)
    else:
        p = subprocess.run(cmd, cwd=str(ROOT), env=e)
    _log("cmd_done", rc=p.returncode, log=log_name)
    return int(p.returncode)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--clips", default="E01_S06_05,E01_S06_08")
    ap.add_argument("--out-root", default="artifacts/h3-E01-resident")
    ap.add_argument("--poll-sec", type=float, default=30.0)
    args = ap.parse_args()
    clips = [c.strip() for c in args.clips.split(",") if c.strip()]
    clips_csv = ",".join(clips)
    out_root = (ROOT / args.out_root).resolve()
    spec = out_root / "spec.json"
    runs = out_root / "runs"

    _log("post_wait_start", clips=clips, note="等 H3 批次释放 GPU + ReActor 换脸队列装好新首帧")
    queue_seen_active = False
    while True:
        installed = {c: _storyboard_installed(c) for c in clips}
        q_active = _queue_active()
        gpu_busy = _gpu_busy()
        if q_active:
            queue_seen_active = True
        if all(installed.values()) and not q_active and not gpu_busy:
            _log("post_ready", installed=installed)
            break
        if queue_seen_active and not q_active and not gpu_busy and not all(installed.values()):
            _log("post_failed_storyboard_not_installed", installed=installed)
            return 2
        _log("post_wait", installed=installed, queue_active=q_active, gpu_busy=gpu_busy)
        time.sleep(float(args.poll_sec))

    # 1) 用新首帧重跑这两个镜头（队列已清掉旧 prompt_embeds/latents/clip_h3）
    cmd = [
        TORCH_PY,
        str(ROOT / "scripts" / "h3_resident_batch.py"),
        "--spec-json",
        str(spec),
        "--out-root",
        str(out_root),
        "--clips",
        clips_csv,
        "--gpu-blocks",
        "48",
        "--steps",
        "8",
        "--width",
        "1344",
        "--height",
        "768",
    ]
    rc = run(cmd, env={"H3_ENCODE_GPU_GIB": "34", "H3_ENCODE_CPU_GIB": "32"}, log_name="artifacts/sb_redo_2026-12-27/post_rerender_h3.log")
    if rc != 0:
        _log("post_h3_failed", rc=rc)
        return rc

    # 2) 清除 redo_pending（禁止旧首帧结果回填的标记）后回填新成片
    _clear_redo_pending(clips)
    rc = run(
        [sys.executable, str(ROOT / "scripts" / "ep1_h3_integrate.py")],
        env={"EP1_H3_RUNS_ROOT": str(runs), "EP1_INTEGRATE_ONLY": clips_csv},
        log_name="artifacts/sb_redo_2026-12-27/post_rerender_integrate.log",
    )
    if rc != 0:
        _log("post_integrate_failed", rc=rc)
        return rc

    # 3) 同步外网预览页
    run(
        [sys.executable, str(ROOT / "scripts" / "sync_ep1_h3_status.py")],
        log_name="artifacts/sb_redo_2026-12-27/post_rerender_sync.log",
    )
    _log("post_done", clips=clips)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

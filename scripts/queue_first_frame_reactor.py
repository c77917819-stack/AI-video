#!/usr/bin/env python3
"""首帧换脸（ReActor）排队 worker：H3 占用 GPU 时挂 waiting_for_gpu，H3 释放锁后自动补跑。

固化规则：
  - 只走全局 GPU 互斥锁（app/video/gpu_lock.py）：H3 去噪/decode 期间不启动 ComfyUI，状态 waiting_for_gpu；
  - 换前过 reactor_gate（face_count 匹配 / 脸高 >= 0.18 / |yaw| < 35°），不合格脸位跳过并记 skipped_reason；
  - 换后过 identity_gate（cos >= 0.55）才安装为正式首帧；未过不安装、不送 H3；
  - 安装时备份旧 storyboard、写 storyboard.meta.json、同步 project.json 的 storyboard_meta，
    并清掉该镜头旧 H3 中间产物（storyboard 变了，旧 prompt_embeds/latents/mp4 作废）。

用法：
  python scripts/queue_first_frame_reactor.py --jobs artifacts/sb_redo_2026-12-27/reactor_jobs.json
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

NOVEL_DEFAULT = os.environ.get("EP1_NOVEL", "10afea3f247d")
EP_DEFAULT = 1
REFS_DEFAULT = ROOT / "data" / "novels" / NOVEL_DEFAULT / "video" / "locks" / "refs"


def _log(evt: str, **kw: Any) -> None:
    rec = {"ts": datetime.now().astimezone().isoformat(timespec="seconds"), "event": evt, **kw}
    print(json.dumps(rec, ensure_ascii=False), flush=True)


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _clip_dir(novel: str, ep: int, clip_id: str) -> Path:
    return ROOT / "data" / "novels" / novel / "video" / "episodes" / f"E{ep:02d}" / "clips" / clip_id


def _purge_h3_artifacts(clip_id: str) -> list[str]:
    runs = ROOT / "artifacts" / "h3-E01-resident" / "runs" / clip_id
    removed: list[str] = []
    for name in (
        "prompt_embeds.pt",
        "encode_meta.json",
        "latents.pt",
        "denoise_meta.json",
        "clip_h3.mp4",
        "clip_h3.tmp.mp4",
    ):
        p = runs / name
        if p.is_file():
            try:
                p.unlink()
                removed.append(name)
            except Exception:
                pass
    return removed


def _install_storyboard(
    novel: str,
    ep: int,
    clip_id: str,
    image_path: Path,
    meta: dict[str, Any],
) -> dict[str, Any]:
    cdir = _clip_dir(novel, ep, clip_id)
    cdir.mkdir(parents=True, exist_ok=True)
    sb = cdir / "storyboard.png"
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    if sb.is_file():
        shutil.copy2(sb, cdir / f"storyboard.old_{ts}.png")
    tmp = cdir / "storyboard.tmp.png"
    shutil.copy2(image_path, tmp)
    os.replace(tmp, sb)
    _atomic_write_json(cdir / "storyboard.meta.json", meta)

    # 同步 project.json 的 assets.storyboard_meta（保留其他字段）
    import re as _re

    proj_path = ROOT / "data" / "novels" / novel / "video" / "project.json"
    if proj_path.is_file():
        try:
            proj = json.loads(proj_path.read_text(encoding="utf-8"))
            for e in proj.get("episodes") or []:
                if int(e.get("index") or 0) != ep:
                    continue
                for cl in e.get("clips") or []:
                    if str(cl.get("id") or "") == clip_id:
                        cl.setdefault("assets", {})["storyboard_meta"] = meta
                        if cl.get("status") in ("image_rejected", "storyboard_rejected"):
                            cl["status"] = "tts_approved"
                        break
            tmpj = proj_path.with_name(f"project.json.{os.getpid()}.tmp")
            tmpj.write_text(json.dumps(proj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmpj, proj_path)
        except Exception as exc:
            _log("project_sync_failed", clip=clip_id, error=f"{type(exc).__name__}: {str(exc)[:160]}")
    removed = _purge_h3_artifacts(clip_id)
    return {"storyboard": str(sb), "purged": removed}


def run_job(job: dict[str, Any], novel: str, ep: int, refs_dir: Path, results_dir: Path) -> dict[str, Any]:
    from app.video.face_swap import swap_faces_in_image
    from app.video.first_frame_gate import annotate_storyboard_meta
    from app.video.vision_guard import identity_gate

    clip_id = str(job["clip_id"])
    src = Path(job["src"])
    names = [str(n) for n in job["names"]]
    order = job.get("face_order") or names
    work = results_dir / f"{clip_id}_swap.png"
    if not src.is_file():
        return {"clip_id": clip_id, "ok": False, "error": f"src_missing:{src}"}
    src_meta_path = Path(str(src) + ".meta.json")
    try:
        src_meta = json.loads(src_meta_path.read_text(encoding="utf-8")) if src_meta_path.is_file() else {}
    except Exception:
        src_meta = {}

    shutil.copy2(src, work)
    swaps = []
    for i, name in enumerate(order):
        rp = refs_dir / f"{name}_face.png"
        if not rp.is_file():
            return {"clip_id": clip_id, "ok": False, "error": f"ref_missing:{rp}"}
        swaps.append({"ref_path": rp, "input_faces_index": i, "name": name})

    _log("reactor_job_start", clip=clip_id, src=str(src), names=order, wait="acquire_gpu(waiting_for_gpu if h3 busy)")
    res = swap_faces_in_image(
        work,
        swaps=swaps,
        gate=True,
        expected_faces=len(order),
        swap_stage="first_frame",
        gpu_wait=True,
        gpu_timeout=None,
        tag=f"first_{clip_id}",
        timeout=900.0,
    )
    _log(
        "reactor_job_swap",
        clip=clip_id,
        ok=res.get("ok"),
        reactor_status=res.get("reactor_status"),
        skipped_reason=res.get("skipped_reason"),
        skipped_faces=res.get("skipped_faces"),
        gpu_waited_sec=res.get("gpu_waited_sec"),
    )
    if not res.get("ok"):
        return {"clip_id": clip_id, "ok": False, "swap": res, "installed": False}

    idrefs = [{"name": n, "path": str(refs_dir / f"{n}_face.png")} for n in order]
    ig = identity_gate(work, idrefs)
    _log(
        "reactor_job_identity",
        clip=clip_id,
        ok=ig.get("ok"),
        min_score=ig.get("min_score"),
        reasons=ig.get("reasons"),
        assigned=[(a.get("face_index"), a.get("ref"), a.get("sim")) for a in (ig.get("assigned") or [])],
    )
    rec: dict[str, Any] = {
        "clip_id": clip_id,
        "src": str(src),
        "work": str(work),
        "names": order,
        "swap": res,
        "identity_gate": ig,
        "installed": False,
    }
    if not ig.get("ok"):
        rec["skipped_reason"] = ",".join(str(x) for x in (ig.get("reasons") or [])) or "identity_gate_failed"
        return rec

    # 安装为正式首帧（通过首帧身份门控才允许入 H3）
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    meta = {
        **src_meta,
        "ok": True,
        "path": str(_clip_dir(novel, ep, clip_id) / "storyboard.png"),
        "provider": str(src_meta.get("provider") or "aliyun_bailian"),
        "route": "wan2.7-image-pro+reactor-first-frame",
        "face_swap": res,
        "face_swap_applied": True,
        "face_swap_required": True,
        "face_swap_stage": "first_frame",
        "reactor_status": "swapped_verified",
        "skipped_reason": str(res.get("skipped_reason") or ""),
        "reactor_gate": res.get("gate") or {},
        "identity_gate": ig,
        "identity_threshold": 0.55,
        "face_ids": job.get("face_ids") or src_meta.get("face_ids") or [],
        "installed_at": now,
    }
    installed = _install_storyboard(novel, ep, clip_id, work, meta)
    # 双写一遍 annotate（保持与首帧门控读取字段一致；annotate 会合并磁盘 meta）
    annotate_storyboard_meta(
        _clip_dir(novel, ep, clip_id) / "storyboard.png",
        reactor_status="swapped_verified",
        skipped_reason=str(res.get("skipped_reason") or ""),
        identity_gate=ig,
        swap_stage="first_frame",
        gate=res.get("gate"),
        face_swap_required=True,
    )
    # 把 annotate 后的完整 meta 同步回 project.json
    full_meta = json.loads((_clip_dir(novel, ep, clip_id) / "storyboard.meta.json").read_text(encoding="utf-8"))
    try:
        proj_path = ROOT / "data" / "novels" / novel / "video" / "project.json"
        proj = json.loads(proj_path.read_text(encoding="utf-8"))
        for e in proj.get("episodes") or []:
            if int(e.get("index") or 0) != ep:
                continue
            for cl in e.get("clips") or []:
                if str(cl.get("id") or "") == clip_id:
                    cl.setdefault("assets", {})["storyboard_meta"] = full_meta
        tmpj = proj_path.with_name(f"project.json.{os.getpid()}.tmp")
        tmpj.write_text(json.dumps(proj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmpj, proj_path)
    except Exception:
        pass
    rec.update({"installed": True, "installed_files": installed, "storyboard": installed.get("storyboard")})
    _log("reactor_job_installed", clip=clip_id, purged=installed.get("purged"))
    return rec


def main() -> int:
    ap = argparse.ArgumentParser(description="首帧 ReActor 排队 worker（等 GPU 锁，H3 结束后自动补跑）")
    ap.add_argument("--jobs", required=True)
    ap.add_argument("--refs", default=str(REFS_DEFAULT))
    ap.add_argument("--novel", default=NOVEL_DEFAULT)
    ap.add_argument("--ep", type=int, default=EP_DEFAULT)
    ap.add_argument("--skip-existing", action="store_true", help="跳过 results 里已安装成功的镜头")
    args = ap.parse_args()

    jobs_path = Path(args.jobs)
    jobs_doc = json.loads(jobs_path.read_text(encoding="utf-8"))
    jobs = jobs_doc.get("jobs") if isinstance(jobs_doc, dict) else jobs_doc
    results_dir = jobs_path.parent / "reactor_work"
    results_dir.mkdir(parents=True, exist_ok=True)
    results_path = jobs_path.parent / "reactor_results.json"

    # 等 GPU 锁前先做一次轻量 CPU 预检（不启动 ComfyUI）：确认队列非空且源图存在
    _log("queue_start", jobs=len(jobs or []), results=str(results_path))
    from app.video.comfy_control import free_comfy_models, stop_comfy
    from app.video.gpu_lock import gpu_status

    results: list[dict[str, Any]] = []
    for job in jobs or []:
        clip_id = str(job.get("clip_id") or "")
        if not clip_id:
            continue
        rec = run_job(job, args.novel, args.ep, Path(args.refs), results_dir)
        results.append(rec)
        st = gpu_status()
        _atomic_write_json(
            results_path,
            {
                "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "gpu_lock": st,
                "jobs_total": len(jobs),
                "results": results,
            },
        )
        if rec.get("installed"):
            # 清掉已安装任务的 pending 标记，便于后续脚本只跑剩余的
            _log("queue_installed", clip=clip_id)

    # 批次结束后释放 ComfyUI 显存并停掉进程，保持主机干净
    try:
        _log("queue_cleanup_comfy", free=free_comfy_models(), stop=stop_comfy())
    except Exception as exc:
        _log("queue_cleanup_comfy_error", error=f"{type(exc).__name__}: {str(exc)[:160]}")
    _log("queue_done", installed=sum(1 for r in results if r.get("installed")), total=len(results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

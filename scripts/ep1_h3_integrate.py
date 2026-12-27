#!/usr/bin/env python3
"""Integrate resident-batch H3 outputs into Episode 1 project clips (copy clip_h3.mp4 -> clip.mp4 + render_meta)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

NOVEL = os.environ.get("EP1_NOVEL", "10afea3f247d")
EP = 1


def _ffprobe(path: Path) -> dict:
    try:
        out = subprocess.run(
            [
                "ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height,nb_frames",
                "-of", "json", str(path),
            ],
            capture_output=True, text=True, timeout=30,
        ).stdout
        return json.loads(out or "{}")
    except Exception as exc:
        return {"error": str(exc)[:120]}


def main() -> int:
    from app.video.project import load_project, save_project, video_dir
    from app.video.performance import normalize_performance
    from app.video.first_frame_gate import storyboard_swap_ready
    from app.video.provider_registry import build_render_meta

    STORE = ROOT / "data"
    proj = load_project(STORE, NOVEL)
    ep = next(e for e in proj["episodes"] if int(e["index"]) == EP)
    vdir = video_dir(STORE, NOVEL)
    runs_root = Path(os.environ.get("EP1_H3_RUNS_ROOT") or (ROOT / "artifacts" / "h3-E01-resident" / "runs"))
    only = {x.strip() for x in (os.environ.get("EP1_INTEGRATE_ONLY") or "").split(",") if x.strip()}
    ok = 0
    missing = []
    for cl in ep.get("clips") or []:
        cid = str(cl["id"])
        if only and cid not in only:
            continue
        if cl.get("redo_pending"):
            # 已排期重画首帧/重跑的镜头：旧首帧渲染结果不回填首页
            missing.append(cid)
            continue
        src = runs_root / cid / "clip_h3.mp4"
        if not src.is_file() or src.stat().st_size < 1000:
            missing.append(cid)
            continue
        cdir = vdir / "episodes" / f"E{EP:02d}" / "clips" / cid
        cdir.mkdir(parents=True, exist_ok=True)
        # 新鲜度校验：成片必须晚于当前首帧与本次任务编码产物，防止旧剧本遗留视频被回填
        # 注意：clip_job.json / prompt.txt 只是 driver 每次 prepare_jobs 重写的任务描述，
        # 不代表重新编码；若把它们算作依赖，已出片镜头每次续跑都会被误判 stale 而无法回填。
        sb_file = cdir / "storyboard.png"
        meta_files = [runs_root / cid / n for n in ("prompt_embeds.pt", "encode_meta.json")]
        fresh_after = [p for p in (sb_file, *meta_files) if p.is_file()]
        try:
            clip_mtime = src.stat().st_mtime
            newest_dep = max((p.stat().st_mtime for p in fresh_after), default=0.0)
            if newest_dep and clip_mtime + 1.0 < newest_dep:
                print(f"stale clip skipped {cid}: clip {clip_mtime:.0f} < dep {newest_dep:.0f}")
                missing.append(cid)
                continue
        except Exception:
            pass
        shot = normalize_performance(dict(cl.get("shot") or {}))
        dst = cdir / "clip.mp4"
        tmp = cdir / "clip.tmp.mp4"
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
        probe = _ffprobe(dst)
        vstream = next((s for s in probe.get("streams") or [] if s.get("codec_type") == "video"), {})
        dur = 0.0
        try:
            dur = round(float((probe.get("format") or {}).get("duration") or 0.0), 3)
        except Exception:
            pass
        sb_meta = dict((cl.get("assets") or {}).get("storyboard_meta") or {})
        # storyboard 磁盘 meta 比 project 内嵌旧快照更新（含首帧 ReActor 状态/身份门控）
        sb_disk = cdir / "storyboard.meta.json"
        if sb_disk.is_file():
            try:
                sb_meta.update(json.loads(sb_disk.read_text(encoding="utf-8")))
            except Exception:
                pass
        binding = cl.get("face_binding") or {}
        # 首帧换脸阶段/跳过原因（首帧 ReActor 在 H3 入队前完成并通过身份门控）
        frame_gate = storyboard_swap_ready({"storyboard": str(cdir / "storyboard.png"), "storyboard_meta": sb_meta})
        old_meta = dict((cl.get("assets") or {}).get("render_meta") or {})
        post_repair: dict = dict(old_meta.get("post_clip_face_repair") or {})
        # 成片逐帧换脸：仅当显式开启时在 H3 批次后运行（走 GPU 锁，不会抢 H3 显存）
        if os.environ.get("EP1_POST_CLIP_FACE_REPAIR", "0") in ("1", "true", "True", "yes"):
            try:
                refs = []
                for b in (binding.get("bound") or []):
                    for rel in (b.get("ref_images") or [])[:1]:
                        rp = vdir / rel
                        if rp.is_file():
                            refs.append({"name": b.get("name") or b.get("face_id") or rp.stem, "path": str(rp)})
                if not refs and isinstance(sb_meta.get("face_swap"), dict):
                    for sw in sb_meta["face_swap"].get("swaps") or []:
                        if sw.get("ref") and Path(sw["ref"]).is_file():
                            refs.append({"name": sw.get("name") or Path(sw["ref"]).stem, "path": sw["ref"]})
                if refs:
                    from app.video.clip_face_repair import repair_clip_faces, repair_meta_for_render

                    rr = repair_clip_faces(
                        dst,
                        refs,
                        out_path=dst,
                        expected_faces=len(refs),
                        skip_if_meta=old_meta,
                    )
                    post_repair = repair_meta_for_render(rr)
            except Exception as exc:
                post_repair = {"face_swap_stage": "post_clip", "reactor_status": "error", "skipped_reason": f"{type(exc).__name__}:{str(exc)[:120]}"}
        clip_swap_stage = str(post_repair.get("face_swap_stage") or sb_meta.get("face_swap_stage") or "first_frame")
        clip_reactor_status = str(post_repair.get("reactor_status") or frame_gate.get("reactor_status") or "")
        clip_skipped_reason = str(post_repair.get("skipped_reason") or frame_gate.get("skipped_reason") or "")
        face_ids = [str(f.get("face_id") or "") for f in (binding.get("bound") or []) if f.get("face_id")]
        if not face_ids:
            face_ids = list(sb_meta.get("face_ids") or [])
        tts_meta = dict((cl.get("assets") or {}).get("tts_meta") or {})
        steps_used = 4
        try:
            jobp = runs_root / cid / "clip_job.json"
            if jobp.is_file():
                steps_used = int(json.loads(jobp.read_text(encoding="utf-8")).get("steps") or steps_used)
        except Exception:
            pass
        meta = {
            "ok": True,
            "provider": "h3_ref2va",
            "video_engine": "h3_ref2va",
            "engine": "h3_ref2va",
            "i2v": "h3_ref2va",
            "engine_reason": shot.get("engine_reason") or "",
            "batch": "h3_resident_batch_3phase",
            "lip_sync": "h3_ref2va",
            "seconds": dur or float(shot.get("target_sec") or 0),
            "target_sec": float(shot.get("target_sec") or 0),
            "title": cid,
            "performance_type": shot.get("performance_type"),
            "needs_lipsync": bool(shot.get("needs_lipsync")),
            "dialogue_mode": shot.get("dialogue_mode") or "",
            "audio_policy": (
                "pinned_keep_fitted"
                if shot.get("needs_lipsync")
                else "unpinned_discard_h3_mux_fitted_voiceover"
            ),
            "steps": steps_used,
            "resolution": [int(vstream.get("width") or 1344), int(vstream.get("height") or 768)],
            "probe": probe,
            "audio_src": tts_meta,
            "tts_voice": tts_meta.get("voice") or shot.get("tts_voice"),
            "face_ids": face_ids,
            "ip_adapter_applied": bool(sb_meta.get("ip_adapter_applied")),
            "face_match": sb_meta.get("face_match", 1.0 if sb_meta.get("ip_adapter_applied") else 0.0),
            "reference_policy": "first_frame_plus_audio_only",
            "reference_inputs": ["storyboard_first_frame", "tts_audio"],
            "source": str(src),
        }
        meta = build_render_meta(
            meta,
            engine_requested="h3_ref2va",
            engine_used="h3_ref2va",
            api_id="local_h3",
            model="MiniMax-H3-ref2va",
            cost_actual=0.0,
            lipsync_method="h3_ref2va",
            h3_steps=steps_used,
            face_swap_stage=clip_swap_stage,
            reactor_status=clip_reactor_status,
            skipped_reason=clip_skipped_reason,
            post_clip_face_repair=post_repair,
        )
        meta["first_frame_reactor_status"] = frame_gate.get("reactor_status") or ""
        meta["first_frame_skipped_reason"] = frame_gate.get("skipped_reason") or ""
        assets = cl.setdefault("assets", {})
        assets["clip"] = str(dst.relative_to(vdir))
        assets["render_meta"] = meta
        cl["shot"] = shot
        cl["status"] = "rendered"
        ok += 1
    ep["status"] = "rendered" if not missing else ep.get("status")
    save_project(STORE, proj)
    print(json.dumps({"integrated": ok, "missing": len(missing), "missing_first": missing[:15]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

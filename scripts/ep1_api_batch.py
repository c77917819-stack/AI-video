#!/usr/bin/env python3
"""第 1 集白名单复杂镜头 → MiniMax 海螺 API 批量渲染并回填项目。

- 只处理 settings.video_routing.complex_api_whitelist 里的镜头；
- 首帧取分镜 storyboard.png、音轨钉扎 voice.wav（replace_with_tts），
  转码对齐到 1344x768 / 24fps / H3 同帧数时长后写入 clips/<cid>/clip.mp4；
- state.json 持久化 remote_task_id，支持断点续跑 / 防重复计费；
- 不改本地 H3 的其它镜头。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

NOVEL = os.environ.get("EP1_NOVEL", "10afea3f247d")
EP = 1
OUT_ROOT = ROOT / "artifacts" / "ep1-api-2026-12-26"
STATE_PATH = OUT_ROOT / "state.json"


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def _save_state(state: dict) -> None:
    OUT_ROOT.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, STATE_PATH)


def _ffprobe_dur(path: Path) -> float:
    import subprocess

    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=30,
        ).stdout
        return round(float((json.loads(out or "{}").get("format") or {}).get("duration") or 0.0), 3)
    except Exception:
        return 0.0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="只跑这些镜头（逗号分隔），默认白名单全部")
    ap.add_argument("--force", action="store_true", help="忽略已完成状态重新渲染")
    ap.add_argument("--poll-sec", type=float, default=6.0)
    ap.add_argument("--timeout-sec", type=float, default=900.0)
    args = ap.parse_args()

    from app.video.api_adapters import (
        MinimaxVideoAdapter,
        STATUS_FAILED,
        STATUS_QUEUED,
        STATUS_RUNNING,
        STATUS_SUCCEEDED,
        transcode_api_clip,
    )
    from app.video.face_lock import normalize_clip_sec
    from app.video.h3_frames import plan_frames
    from app.video.look_bind import i2v_prompt_for_shot
    from app.video.performance import normalize_performance
    from app.video.project import load_project, save_project, video_dir

    STORE = ROOT / "data"
    proj = load_project(STORE, NOVEL)
    ep = next(e for e in proj["episodes"] if int(e["index"]) == EP)
    vdir = video_dir(STORE, NOVEL)

    settings = json.loads((ROOT / "data" / "settings.json").read_text(encoding="utf-8"))
    vr = proj.get("video_routing") or settings.get("video_routing") or {}
    whitelist = [str(x).strip() for x in (vr.get("complex_api_whitelist") or []) if str(x).strip()]
    only = {x.strip() for x in args.only.split(",") if x.strip()}
    if only:
        # 显式 --only 点名可以跑非白名单镜头（整场走线上 API 做质量对比）
        ep_order = [str(c.get("id") or "") for c in (ep.get("clips") or [])]
        targets = [cid for cid in ep_order if cid in only]
    else:
        targets = list(whitelist)
    api_cfg = next(
        (dict(a) for a in (vr.get("video_apis") or []) if a.get("id") == "minimax_hailuo"),
        None,
    )
    if not api_cfg:
        raise SystemExit("settings.video_routing.video_apis 缺少 minimax_hailuo")
    api_cfg["_data_root"] = str(STORE)

    OUT_ROOT.mkdir(parents=True, exist_ok=True)
    state = {"clips": {}}
    if STATE_PATH.is_file():
        try:
            state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            state = {"clips": {}}
    state.setdefault("clips", {})

    adapter = MinimaxVideoAdapter()
    cfg_for_call = dict(api_cfg)
    extra = cfg_for_call.get("extra") if isinstance(cfg_for_call.get("extra"), dict) else {}
    ok_n = 0
    fail_n = 0
    skip_n = 0
    for cid in targets:
        cl = next((c for c in ep.get("clips") or [] if str(c.get("id")) == cid), None)
        if cl is None:
            log(f"{cid} SKIP（项目里没有该镜头）")
            skip_n += 1
            continue
        cdir = vdir / "episodes" / f"E{EP:02d}" / "clips" / cid
        sb = cdir / "storyboard.png"
        voice = cdir / "voice.wav"
        clip_dst = cdir / "clip.mp4"
        rec = state["clips"].setdefault(cid, {})
        if not args.force and rec.get("status") == "succeeded" and clip_dst.is_file() and clip_dst.stat().st_size > 1000:
            log(f"{cid} 已完成，跳过")
            skip_n += 1
            continue
        if not sb.is_file() or sb.stat().st_size < 1000:
            log(f"{cid} FAILED：缺少分镜 storyboard.png")
            fail_n += 1
            continue
        if not voice.is_file() or voice.stat().st_size <= 44:
            log(f"{cid} FAILED：缺少配音 voice.wav")
            fail_n += 1
            continue

        shot = dict(cl.get("shot") or {})
        normalize_performance(shot)
        shot["episode"] = EP
        sec = normalize_clip_sec(shot.get("target_sec") or 4.0)
        shot["target_sec"] = sec
        shot["clip_id"] = cid
        sb_render = proj.get("style_bible") or {}
        if isinstance(sb_render, dict) and sb_render.get("confirmed"):
            shot["style_bible"] = {
                "confirmed": True,
                "exec": sb_render.get("exec") or {},
                "red_lines": sb_render.get("red_lines") or [],
                "episode_overrides": sb_render.get("episode_overrides") or {},
            }
        cam, i2v_prompt = i2v_prompt_for_shot(
            shot,
            feedback="",
            location=str(shot.get("location") or shot.get("bg_key") or ""),
            proj=proj,
        )
        shot["camera"] = cam
        shot["i2v_prompt"] = i2v_prompt
        shot["first_frame_path"] = str(sb)
        shot["audio_path"] = str(voice)
        cl["shot"] = shot
        out_dir = OUT_ROOT / cid
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "submit_shot.json").write_text(
            json.dumps(
                {
                    "shot_id": cid,
                    "i2v_prompt": i2v_prompt,
                    "first_frame_path": str(sb),
                    "target_sec": sec,
                    "camera_complexity": shot.get("camera_complexity") or (cam or {}).get("complexity"),
                    "camera_motion_en": shot.get("camera_motion_en") or (cam or {}).get("motion_en") or "",
                    "has_dialogue": bool(str(shot.get("dialogue") or "").strip()),
                    "target_duration": float(plan_frames(sec)["seconds"]),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        remote_task_id = str(rec.get("remote_task_id") or "").strip()
        t0 = time.time()
        try:
            if not remote_task_id or args.force:
                sub = adapter.submit(shot, cfg_for_call)
                if not sub.get("ok") or not sub.get("remote_task_id"):
                    raise RuntimeError(f"submit_failed: {sub.get('error_message') or sub.get('status')}")
                remote_task_id = str(sub["remote_task_id"]).strip()
                rec.update(
                    {
                        "remote_task_id": remote_task_id,
                        "status": "submitted",
                        "submitted_at": time.time(),
                        "model": str(cfg_for_call.get("model") or ""),
                        "request_meta": sub.get("request_meta") or {},
                        "target_dur": float(plan_frames(sec)["seconds"]),
                        "prompt_len": len(i2v_prompt),
                        "done": False,
                    }
                )
                _save_state(state)
                log(f"{cid} 已提交 task={remote_task_id} 模型={rec['model']} 目标={rec['target_dur']}s")

            # 轮询直到完成
            deadline = time.time() + float(args.timeout_sec)
            q_res: dict = {}
            while True:
                q_res = adapter.query(remote_task_id, cfg_for_call)
                st = str(q_res.get("status") or "")
                rec["last_query"] = {
                    "file_id": q_res.get("file_id"),
                    "error_message": q_res.get("error_message") or "",
                    "video_width": q_res.get("video_width"),
                    "video_height": q_res.get("video_height"),
                    "cost_actual": float(q_res.get("cost_actual") or 0.0),
                }
                if st == STATUS_SUCCEEDED:
                    break
                if st not in {STATUS_QUEUED, STATUS_RUNNING}:
                    raise RuntimeError(f"api_{st}: {q_res.get('error_message') or 'query failed'}")
                if time.time() > deadline:
                    raise RuntimeError(f"poll_timeout({args.timeout_sec:.0f}s) task={remote_task_id}")
                time.sleep(float(args.poll_sec))

            raw_path = out_dir / "clip_minimax_raw.mp4"
            adapter.download(q_res, str(raw_path), cfg_for_call)
            aligned = out_dir / "clip_minimax.mp4"
            tc = transcode_api_clip(
                raw_path,
                aligned,
                width=1344,
                height=768,
                fps=24,
                seconds=float(plan_frames(sec)["seconds"]),
                audio=voice,
                audio_policy="replace_with_tts",
            )
            tmp_dst = cdir / "clip.tmp.mp4"
            shutil.copy2(aligned, tmp_dst)
            os.replace(tmp_dst, clip_dst)
            dur = _ffprobe_dur(clip_dst)
            rec.update(
                {
                    "status": "succeeded",
                    "done": True,
                    "raw_path": str(raw_path),
                    "aligned_path": str(aligned),
                    "transcode": tc,
                    "clip_path": str(clip_dst),
                    "clip_seconds": dur,
                    "elapsed_sec": round(time.time() - t0, 1),
                }
            )
            _save_state(state)
            meta = {
                "ok": True,
                "provider": "api:minimax",
                "video_engine": "api:minimax_hailuo",
                "engine": "h3_ref2va",
                "engine_requested": "api:minimax",
                "engine_used": "api:minimax",
                "api_id": "minimax_hailuo",
                "model": str(cfg_for_call.get("model") or "MiniMax-Hailuo-2.3-Fast"),
                "route_reason": "hybrid_complex_direct_api",
                "fallback_chain": ["api:minimax_hailuo"],
                "remote_task_id": remote_task_id,
                "cost_actual": float(rec.get("last_query", {}).get("cost_actual") or 0.0),
                "lipsync_method": "none",
                "video_width": int((rec.get("last_query") or {}).get("video_width") or 1364),
                "video_height": int((rec.get("last_query") or {}).get("video_height") or 768),
                "seconds": dur or float(plan_frames(sec)["seconds"]),
                "target_sec": sec,
                "title": cid,
                "performance_type": shot.get("performance_type"),
                "needs_lipsync": bool(shot.get("needs_lipsync")),
                "dialogue_mode": shot.get("dialogue_mode") or "",
                "audio_policy": "replace_with_tts",
                "raw_path": str(raw_path),
                "aligned_path": str(aligned),
                "transcode": tc,
                "reference_policy": "first_frame_plus_audio_only",
                "reference_inputs": ["storyboard_first_frame", "tts_audio"],
            }
            assets = cl.setdefault("assets", {})
            assets["clip"] = str(clip_dst.relative_to(vdir))
            assets["render_meta"] = meta
            cl["status"] = "rendered"
            save_project(STORE, proj)
            (out_dir / "render_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            log(f"{cid} 完成 {dur:.2f}s（耗时 {time.time() - t0:.0f}s）→ {clip_dst}")
            ok_n += 1
        except Exception as exc:
            rec["status"] = "failed"
            rec["error"] = f"{type(exc).__name__}: {exc}"[:400]
            rec["failed_at"] = time.time()
            _save_state(state)
            log(f"{cid} FAILED: {rec['error']}")
            fail_n += 1

    log(f"API 批量结束: ok={ok_n} fail={fail_n} skip={skip_n} targets={targets}")
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

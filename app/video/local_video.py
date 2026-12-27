"""Clip render: H3 Ref2VA (dialogue/lip-sync) or LTX draft (empty/transition).

H3-scheduled shots never silently fall back to LTX 2s loop-stretch.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from app.video.providers import _find_ffmpeg, assemble_episode, write_placeholder_clip

CONDA_PY = Path.home() / "miniconda3" / "bin" / "python"
REPO_ROOT = Path(__file__).resolve().parents[2]

def resolve_svd_root() -> Path | None:
    try:
        from app.video.svd_worker import resolve_svd_root as _r

        return _r()
    except Exception:
        return None


def svd_ready() -> bool:
    return resolve_svd_root() is not None


def resolve_wan_root() -> Path | None:
    try:
        from app.video.wan_worker import resolve_wan_root as _r

        return _r()
    except Exception:
        return None


def wan_ready() -> bool:
    try:
        from app.video.wan_worker import wan_ready as _w

        return bool(_w())
    except Exception:
        return False


def ltx_ready() -> bool:
    try:
        from app.video.ltx_worker import ltx_ready as _l

        return bool(_l())
    except Exception:
        return False


def ltx_runnable() -> bool:
    try:
        from app.video.ltx_worker import ltx_runnable as _l

        return bool(_l())
    except Exception:
        return False


def _run_wan_raw(
    image: Path,
    out_mp4: Path,
    *,
    seed: int = 0,
    motion: float = 0.5,
    prompt: str = "",
) -> dict:
    py = CONDA_PY if CONDA_PY.exists() else Path(sys.executable)
    worker = REPO_ROOT / "app" / "video" / "wan_worker.py"
    env = os.environ.copy()
    env.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    env.setdefault("HF_HUB_DISABLE_XET", "1")
    # 成片默认走 T2V-1.3B，禁止 14B 抢默认
    env.setdefault("AI_VIDEO_WAN_PREFER", "14b")
    cmd = [
        str(py),
        str(worker),
        "--image",
        str(image),
        "--out",
        str(out_mp4),
        "--seed",
        str(int(seed or 0)),
        "--motion",
        str(float(motion)),
        "--frames",
        # 默认 33（4n+1）；过短如 9 帧再拉到 10s 会像静图
        str(int(os.environ.get("AI_VIDEO_WAN_FRAMES") or 33)),
        "--steps",
        str(int(os.environ.get("AI_VIDEO_WAN_STEPS") or 24)),
        "--prompt",
        prompt or "cinematic natural motion",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800, env=env, cwd=str(REPO_ROOT))
    line = (proc.stdout or "").strip().splitlines()
    meta: dict = {}
    if line:
        try:
            meta = json.loads(line[-1])
        except Exception:
            meta = {"raw": line[-1][:500]}
    if proc.returncode != 0 or not meta.get("ok") or not out_mp4.exists():
        meta = dict(meta or {})
        meta["ok"] = False
        meta["returncode"] = proc.returncode
        err = (proc.stderr or "")[-800:]
        if err:
            meta["stderr"] = err
        return meta
    return meta


def _run_svd_raw(
    image: Path,
    out_mp4: Path,
    *,
    seed: int = 0,
    motion_bucket_id: int = 127,
) -> dict:
    py = CONDA_PY if CONDA_PY.exists() else Path(sys.executable)
    worker = REPO_ROOT / "app" / "video" / "svd_worker.py"
    env = os.environ.copy()
    env.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    env.setdefault("HF_HUB_DISABLE_XET", "1")
    motion = max(40, min(180, int(motion_bucket_id or 127)))
    cmd = [
        str(py),
        str(worker),
        "--image",
        str(image),
        "--out",
        str(out_mp4),
        "--frames",
        "25",
        "--fps",
        "7",
        "--motion",
        str(motion),
        "--seed",
        str(int(seed or 0)),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600, env=env, cwd=str(REPO_ROOT))
    line = (proc.stdout or "").strip().splitlines()
    meta = {}
    if line:
        try:
            meta = json.loads(line[-1])
        except Exception:
            meta = {"raw": line[-1][:500]}
    if proc.returncode != 0 or not meta.get("ok") or not out_mp4.exists():
        meta = dict(meta or {})
        meta["ok"] = False
        meta["returncode"] = proc.returncode
        err = (proc.stderr or "")[-800:]
        if err:
            meta["stderr"] = err
        return meta
    return meta


def _mux_stretch_with_audio(
    ffmpeg: str,
    raw_video: Path,
    audio: Path | None,
    out: Path,
    seconds: float,
) -> None:
    """Loop/trim SVD clip to target length and mux TTS (apad to whole_dur)."""
    sec = max(0.5, float(seconds))
    has_audio = bool(audio and Path(audio).exists() and Path(audio).stat().st_size > 44)
    # -stream_loop -1 then -t sec stretches short SVD (~3–4s) to storyboard length
    cmd = [ffmpeg, "-y", "-stream_loop", "-1", "-i", str(raw_video)]
    if has_audio:
        cmd += ["-i", str(audio)]
    cmd += [
        "-t",
        str(sec),
        "-vf",
        "scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,fps=24,format=yuv420p",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
    ]
    if has_audio:
        cmd += ["-af", f"apad=whole_dur={sec}", "-c:a", "aac", str(out)]
    else:
        cmd += ["-an", str(out)]
    subprocess.run(cmd, check=True, capture_output=True, timeout=180)


def render_still_motion_clip(
    path: Path,
    *,
    image: Path | None,
    audio: Path | None,
    seconds: float = 10.0,
    title: str = "",
    seed: str | int = "",
    camera: dict | None = None,
    engine: str | None = None,
) -> dict:
    """H3 for dialogue/lip-sync; LTX only for empty/transition drafts. No Wan/SVD fallback."""
    from app.video.camera import normalize_camera
    from app.video.engine_schedule import (
        ENGINE_H3,
        ENGINE_LTX,
        choose_engine,
        h3_runnable_now,
    )
    from app.video.ltx_worker import clamp_motion_scale, generate_i2v as ltx_generate_i2v, serial_unload

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = _find_ffmpeg()
    sec = max(0.5, float(seconds or 6))
    cam = normalize_camera(camera)
    # Resolve engine: explicit arg > camera.engine > heuristics on camera/title
    hint_shot = {
        "engine": engine or (camera or {}).get("engine") or (camera or {}).get("video_engine"),
        "dialogue": (camera or {}).get("dialogue") or "",
        "framing": (camera or {}).get("framing") or "",
        "cast": (camera or {}).get("cast") or [],
        "shot_kind": (camera or {}).get("shot_kind") or "",
        "high_risk_closeup": (camera or {}).get("high_risk_closeup"),
        "performance_type": (camera or {}).get("performance_type") or "",
    }
    sched = choose_engine(hint_shot, h3_runnable=h3_runnable_now())
    use_h3 = sched["engine"] == ENGINE_H3
    engine_id = sched["engine"] if use_h3 else "ltx-2.5-distilled-Q5_K_M"
    meta: dict = {
        "ok": False,
        "provider": engine_id,
        "ffmpeg": bool(ffmpeg),
        "seconds": sec,
        "title": title,
        "lip_sync": "h3_ref2va" if use_h3 else "none",
        "i2v": engine_id,
        "video_engine": engine_id,
        "engine_reason": sched.get("engine_reason"),
        "ltx_ready": ltx_ready(),
        "ltx_runnable": ltx_runnable(),
        "camera": cam,
        "default_engine": ENGINE_H3,
        "fallback_disabled": True,
        # 多人同框：谁说话 / 谁闭嘴（H3 拼 prompt 与审片都用得到）
        "multi_person": bool((camera or {}).get("multi_person")),
        "speaker": (camera or {}).get("speaker") or "",
        "silent_cast": list((camera or {}).get("silent_cast") or []),
        "mouth_constraint": (camera or {}).get("mouth_constraint") or "",
    }
    # --- H3 path: clear fail if Ref2VA incomplete; never LTX-loop fallback ---
    if use_h3:
        from app.video.h3_worker import generate_ref2va, ref2va_status

        st = ref2va_status()
        meta["h3_ref2va"] = st
        if not ffmpeg:
            meta["error"] = "h3_ffmpeg_missing"
            meta["error_message"] = "H3 成片需要 ffmpeg"
            path.with_suffix(".json").write_text(__import__("json").dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            return meta
        if not image or not Path(image).exists():
            meta["error"] = "h3_image_missing"
            meta["error_message"] = "H3 成片缺少 Flux 首帧"
            path.with_suffix(".json").write_text(__import__("json").dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            return meta
        _cam0 = camera or {}
        _ptype0 = str(_cam0.get("performance_type") or "")
        _no_lip_ptypes = (
            "action_no_dialogue",
            "action_walk_no_dialogue",
            "action_turn_no_dialogue",
            "action_stand_sit_no_dialogue",
        )
        if isinstance(_cam0.get("needs_lipsync"), bool):
            _needs_lipsync = bool(_cam0.get("needs_lipsync"))
        else:
            _needs_lipsync = bool(str(_cam0.get("dialogue") or "").strip() or _cam0.get("speaker"))
        if _ptype0 in _no_lip_ptypes:
            _needs_lipsync = False
        if _ptype0 in _no_lip_ptypes and (not audio or not Path(audio).exists() or Path(audio).stat().st_size <= 44):
            # 无口型动作/走位镜头：无画外音也允许出片，用等长静音占位喂 H3；
            # decode 后按 audio_policy 丢弃 H3 自生成音轨（混静音/环境/画外音）。
            import subprocess as _sp
            import tempfile as _tf

            _sil = Path(_tf.mkdtemp(prefix="h3_nolipsync_")) / "silence.wav"
            try:
                _sp.run(
                    [
                        "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                        "-i", "anullsrc=r=32000:cl=stereo", "-t", f"{float(sec):.3f}", str(_sil),
                    ],
                    check=True, capture_output=True, timeout=60,
                )
                audio = _sil
            except Exception as exc:
                meta["error"] = "h3_audio_missing"
                meta["error_message"] = f"无口型动作镜头缺少音频且静音占位失败：{type(exc).__name__}: {exc}"[:300]
                path.with_suffix(".json").write_text(__import__("json").dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
                return meta
        if not audio or not Path(audio).exists():
            meta["error"] = "h3_audio_missing"
            meta["error_message"] = "H3 对口型需要 edge-tts 音频；已禁止改走 LTX 循环"
            path.with_suffix(".json").write_text(__import__("json").dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            return meta
        h3_sec = max(5.0, min(8.0, float(sec)))
        seed_i = int(str(seed).strip() or "0") if str(seed).strip().isdigit() else abs(hash(str(seed))) % (2**31)
        h3_meta = generate_ref2va(
            Path(image),
            Path(audio),
            path,
            prompt=str((camera or {}).get("note") or title or ""),
            seconds=h3_sec,
            seed=seed_i,
            # 只有同屏说话镜头（needs_lipsync=true）才锁口型；走位/起坐/画外音镜头
            # 强制闭嘴（worker 会生成静音驱动音频喂 H3，成片再混回配音）。
            needs_lipsync=bool(_needs_lipsync),
            has_dialogue=bool(_needs_lipsync),
            framing=str((camera or {}).get("framing") or ""),
            # 情绪决定眼睛怎么演：焦虑要收、愤怒要硬、恐惧要睁——不传就只能出蜡像脸
            emotion=str((camera or {}).get("emotion") or ""),
            dialogue=str((camera or {}).get("dialogue") or ""),
            performance_type=str((camera or {}).get("performance_type") or ""),
            body_motion_en=str((camera or {}).get("body_motion_en") or ""),
            camera_motion_en=str((camera or {}).get("camera_motion_en") or ""),
            listeners_clause=str((camera or {}).get("listeners_clause_en") or ""),
            gesture_level=str((camera or {}).get("gesture_level") or ""),
            shot_size=str((camera or {}).get("shot_size") or ""),
            end_pose_en=str((camera or {}).get("end_pose_en") or ""),
            style_bible=(camera or {}).get("style_bible") if isinstance((camera or {}).get("style_bible"), dict) else None,
            episode=(camera or {}).get("episode"),
        )
        meta.update(h3_meta)
        meta["video_engine"] = ENGINE_H3
        meta["i2v"] = ENGINE_H3
        if not meta.get("ok"):
            # Explicit: do not call LTX
            meta["error_message"] = str(
                meta.get("error_message")
                or "H3 Ref2VA 失败（已禁止回落 LTX 2 秒循环拉长）"
            )
        # ---- LivePortrait 精修：H3 出片之后、最终封装之前 ----
        # H3 的口型是数学级对齐的，但眼睛几乎不动（成片常见「不眨眼、眼神呆滞」）。
        # 这里用一段真人眨眼素材驱动眼部区域，嘴部系数锁死为 H3 原样，见
        # app/video/liveportrait.py 的说明。精修失败不影响成片：任何异常都保留 H3 原片。
        if meta.get("ok") and path.is_file():
            try:
                from app.video.liveportrait import apply_liveportrait

                lp = apply_liveportrait(path, log=lambda m: print(m, flush=True))
                meta["liveportrait"] = lp
                meta["liveportrait_applied"] = bool(lp.get("ok"))
                if not lp.get("ok"):
                    meta["liveportrait_skip"] = lp.get("reason")
            except Exception as exc:  # 精修是增强项，绝不让它把成片搞挂
                meta["liveportrait"] = {"ok": False, "reason": f"{type(exc).__name__}: {exc}"[:200]}
                meta["liveportrait_applied"] = False
        path.with_suffix(".json").write_text(__import__("json").dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return meta


    seed_i = int(str(seed).strip() or "0") if str(seed).strip().isdigit() else abs(hash(str(seed))) % (2**31)
    intensity = float(cam.get("intensity") or 0.5)
    motion = clamp_motion_scale(intensity)

    def _hard_fail(err: object, *, code: str) -> dict:
        detail = err if isinstance(err, dict) else {"error": str(err)[:500]}
        msg = str(
            (detail.get("detail") if isinstance(detail, dict) else None)
            or (detail.get("error") if isinstance(detail, dict) else None)
            or detail
        )[:500]
        meta.update(
            {
                "ok": False,
                "error": code,
                "ltx_error": detail,
                "error_message": f"LTX 成片失败（已禁止回落 Wan/SVD/KenBurns）：{msg}",
                "i2v": "ltx_failed",
                "video_engine": engine_id,
            }
        )
        # Do not leave a fake KenBurns/Wan mp4 behind
        try:
            if path.is_file():
                path.unlink(missing_ok=True)
        except Exception:
            pass
        path.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return meta

    if not ffmpeg:
        return _hard_fail("ffmpeg 不可用", code="ltx_ffmpeg_missing")
    if not image or not Path(image).exists():
        return _hard_fail("成片缺少分镜图", code="ltx_image_missing")
    if not ltx_ready() or not ltx_runnable():
        # 视频模型不可用就明确报错 —— 绝不用静态图推拉冒充成片。
        return _hard_fail(
            {"error": "ltx_not_runnable", "hint": "LTX GGUF/companions 或 Unsloth 未就绪"},
            code="ltx_not_ready",
        )

    raw = path.with_name(path.stem + ".ltx_raw.mp4")
    try:
        serial_unload("pre_ltx_clip")
        ltx_meta = ltx_generate_i2v(
            Path(image),
            raw,
            prompt=str((camera or {}).get("note") or title or ""),
            seed=seed_i,
            motion=motion,
        )
        if ltx_meta.get("ok") and raw.exists():
            _mux_stretch_with_audio(ffmpeg, raw, audio, path, sec)
            try:
                raw.unlink(missing_ok=True)
            except Exception:
                pass
            meta.update(
                {
                    "ok": True,
                    "provider": "ltx-2.5-q5km",
                    "i2v": engine_id,
                    "video_engine": engine_id,
                    "motion_scale": motion,
                    "has_audio": bool(audio and Path(audio).exists()),
                    "ltx": {
                        k: ltx_meta[k]
                        for k in ("gguf", "runner", "motion_scale", "provider", "verify", "fp8")
                        if k in ltx_meta
                    },
                }
            )
            path.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            return meta
        return _hard_fail(ltx_meta or {"error": "ltx_no_output"}, code="ltx_failed")
    except Exception as exc:
        return _hard_fail(exc, code="ltx_exception")
    finally:
        serial_unload("post_ltx_clip")


class LocalVideoProvider:
    name = "ltx_only"

    def render_clip(
        self,
        path: Path,
        *,
        image: Path | None,
        audio: Path | None,
        seconds: float,
        title: str = "",
        seed: str | int = "",
        camera: dict | None = None,
        engine: str | None = None,
        shot: dict | None = None,
        routing_config: dict | None = None,
        episode_key: str = "",
        existing_render_meta: dict | None = None,
        persist_task_cb=None,
        upgraded_from_local: bool = False,
        data_root: Path | None = None,
    ) -> dict:
        if routing_config is not None:
            from app.video.provider_registry import execute_routed_render

            return execute_routed_render(
                path=path,
                shot=shot or {},
                image=image,
                audio=audio,
                seconds=seconds,
                routing_cfg=routing_config,
                local_render_fn=lambda eng: render_still_motion_clip(
                    path,
                    image=image,
                    audio=audio,
                    seconds=seconds,
                    title=title,
                    seed=seed,
                    camera=camera,
                    engine=eng,
                ),
                episode_key=episode_key,
                existing_render_meta=existing_render_meta,
                persist_task_cb=persist_task_cb,
                upgraded_from_local=upgraded_from_local,
                data_root=data_root,
            )
        meta = render_still_motion_clip(
            path,
            image=image,
            audio=audio,
            seconds=seconds,
            title=title,
            seed=seed,
            camera=camera,
            engine=engine,
        )
        from app.video.engine_schedule import score_complexity
        from app.video.provider_registry import build_render_meta

        from app.video.camera import normalize_camera_fields
        from app.video.performance import step_tier_for_shot

        sh_norm = normalize_camera_fields(dict(shot or camera or {}))
        comp = score_complexity(sh_norm)
        eng_used = str(meta.get("video_engine") or engine or "h3_ref2va")
        _steps, _tier = step_tier_for_shot(sh_norm)
        _cam_deg = str(comp.get("camera_complexity") or "static") == "complex"
        return build_render_meta(
            meta,
            engine_requested=str(engine or eng_used),
            engine_used=eng_used,
            api_id="",
            model=eng_used,
            route_reason="local_direct",
            complexity_score=float(comp.get("complexity_score") or 0.0),
            fallback_chain=[],
            remote_task_id="",
            cost_actual=0.0,
            lipsync_method="h3_ref2va_native" if (comp.get("needs_strong_lipsync") and "h3" in eng_used) else "none",
        )

    def assemble(self, path: Path, clips: list[Path], srt_path: Path | None = None, **kwargs) -> dict:
        return assemble_episode(path, clips, srt_path=srt_path, **kwargs)

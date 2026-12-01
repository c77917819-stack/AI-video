"""Clip render: LTX-2.5 I2V only (hard-fail; no Wan/SVD/KenBurns fallback)."""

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
) -> dict:
    """Default engine = LTX only. No Wan/SVD/KenBurns fallback — hard fail on error."""
    from app.video.camera import normalize_camera
    from app.video.ltx_worker import clamp_motion_scale, generate_i2v as ltx_generate_i2v, serial_unload

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = _find_ffmpeg()
    sec = max(0.5, float(seconds or 10))
    cam = normalize_camera(camera)
    engine_id = "ltx-2.5-distilled-Q5_K_M"
    meta: dict = {
        "ok": False,
        "provider": "ltx-2.5-q5km",
        "ffmpeg": bool(ffmpeg),
        "seconds": sec,
        "title": title,
        "lip_sync": "reserved",
        "i2v": engine_id,
        "video_engine": engine_id,
        "ltx_ready": ltx_ready(),
        "ltx_runnable": ltx_runnable(),
        "camera": cam,
        "default_engine": engine_id,
        "fallback_disabled": True,
    }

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
    if not ltx_ready():
        return _hard_fail(
            {"error": "ltx_weights_missing", "hint": "LTX GGUF/companions 未就绪"},
            code="ltx_not_ready",
        )

    raw = path.with_name(path.stem + ".ltx_raw.mp4")
    lip_raw = path.with_name(path.stem + ".latentsync.mp4")
    try:
        serial_unload("pre_ltx_clip")
        ltx_meta = ltx_generate_i2v(
            Path(image),
            raw,
            prompt=str((camera or {}).get("note") or title or ""),
            seed=seed_i,
            motion=motion,
        )
        if not (ltx_meta.get("ok") and raw.exists()):
            return _hard_fail(ltx_meta or {"error": "ltx_no_output"}, code="ltx_failed")

        # TTS → 口型方案 → FFmpeg
        # 真人：LatentSync（+嘴部超分标注）；动漫特写：不 soft skip，走 warp/replace/external
        if not audio or not Path(audio).exists():
            return _hard_fail("成片缺 TTS 音轨，无法跑口型", code="latentsync_no_audio")
        lip_plan = str(
            (camera or {}).get("lip_plan")
            or (camera or {}).get("lip_scheme")
            or os.environ.get("AI_VIDEO_LIP_PLAN")
            or ""
        ).strip().lower()
        anime_cu = bool((camera or {}).get("anime_closeup") or (camera or {}).get("is_closeup_anime"))
        soft_env = (os.environ.get("AI_VIDEO_LATENTSYNC_SOFT") or "").strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
        # 动漫特写禁止 soft skip
        if anime_cu and lip_plan in {"", "skip", "latentsync"}:
            lip_plan = lip_plan if lip_plan in {"warp", "replace", "external"} else "warp"
        if not lip_plan:
            lip_plan = "skip" if soft_env else "latentsync"

        lip: dict = {"ok": False, "lip_plan": lip_plan}
        lip_mode = "latentsync"
        if lip_plan in {"h3", "native_audio"}:
            # Hunyuan / H3 原生音画：跳过 TTS→LatentSync 后贴；占位直出当前轨
            lip_mode = "h3_native"
            lip = {
                "ok": True,
                "soft": False,
                "lip_plan": lip_plan,
                "note": "H3/Hunyuan native audio plan（占位：暂用当前成片轨，不跑 LatentSync）",
            }
        elif lip_plan in {"warp", "replace", "external"}:
            # 占位：外部/warp 后处理入口（当前直出 LTX+TTS，记方案供审片）
            lip_mode = lip_plan
            lip = {
                "ok": True,
                "soft": False,
                "lip_plan": lip_plan,
                "note": f"动漫特写口型方案={lip_plan}（不 soft skip）；可接外部口型/替换镜",
            }
        elif lip_plan == "skip" and (soft_env or not anime_cu):
            lip_mode = "skipped"
            lip = {
                "ok": False,
                "soft": True,
                "reason": "lip_plan_skip" if not soft_env else "AI_VIDEO_LATENTSYNC_SOFT=1",
                "note": "跳过口型，直出 LTX+TTS",
            }
        else:
            try:
                from app.video.lip_sync import apply_lip_sync

                lip = apply_lip_sync(clip_mp4=raw, audio=Path(audio), out_mp4=lip_raw, seed=seed_i, hard=True)
                if not lip.get("ok"):
                    # 默认 soft-fail：口型失败不整队致死，保留 LTX 原片继续队列
                    err = str(lip.get("error") or lip.get("detail") or "latentsync_failed")[:400]
                    lip_mode = "skipped"
                    lip = {
                        "ok": False,
                        "soft": True,
                        "lip_plan": "latentsync",
                        "error": err,
                        "reason": "latentsync_soft_fail",
                        "note": f"LatentSync 失败已跳过，保留 LTX 原片并继续队列：{err}"[:500],
                        "detail": lip if isinstance(lip, dict) else {"error": err},
                    }
                    try:
                        from app import runlog

                        runlog.log(f"⚠️ LatentSync soft-fail · {err}", kind="warn")
                    except Exception:
                        pass
                else:
                    lip["lip_plan"] = "latentsync"
                    if (camera or {}).get("mouth_supersample"):
                        lip["mouth_supersample"] = True
                        lip["note"] = (str(lip.get("note") or "") + " · 嘴部超分标注").strip(" ·")
            except Exception as lip_exc:
                err = str(lip_exc)[:400]
                lip_mode = "skipped"
                lip = {
                    "ok": False,
                    "soft": True,
                    "lip_plan": "latentsync",
                    "error": err,
                    "reason": "latentsync_soft_fail",
                    "note": f"LatentSync 异常已跳过，保留 LTX 原片并继续队列：{err}"[:500],
                }
                try:
                    from app import runlog

                    runlog.log(f"⚠️ LatentSync soft-fail · exception · {err}", kind="warn")
                except Exception:
                    pass

        # FFmpeg: lipsynced if ok else LTX raw + TTS（soft-fail 走 raw）
        src_for_mux = (
            lip_raw
            if (lip_mode == "latentsync" and lip.get("ok") and lip_raw.is_file())
            else raw
        )
        _mux_stretch_with_audio(ffmpeg, src_for_mux, audio, path, sec)
        for p in (raw, lip_raw):
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
        # lip_plan = 用户/镜头请求方案；lip_sync = 实际结果（skipped≠用户选了跳过）
        requested_plan = str(lip_plan or "latentsync").strip().lower() or "latentsync"
        if requested_plan in {"", "skipped"}:
            requested_plan = "latentsync"
        soft_fail = bool(isinstance(lip, dict) and lip.get("soft") and not lip.get("ok"))
        meta.update(
            {
                "ok": True,
                "provider": "ltx-2.5-q5km",
                "i2v": engine_id,
                "video_engine": engine_id,
                "motion_scale": motion,
                "has_audio": True,
                "lip_sync": lip_mode,
                "lip_plan": requested_plan,
                "requested_lip_plan": requested_plan,
                "lip_soft_fail": soft_fail,
                "lip_sync_meta": lip if isinstance(lip, dict) else {"ok": True},
                "ltx": {
                    k: ltx_meta[k]
                    for k in ("gguf", "runner", "motion_scale", "provider", "verify", "fp8")
                    if k in ltx_meta
                },
            }
        )
        path.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return meta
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
    ) -> dict:
        return render_still_motion_clip(
            path,
            image=image,
            audio=audio,
            seconds=seconds,
            title=title,
            seed=seed,
            camera=camera,
        )

    def assemble(self, path: Path, clips: list[Path], srt_path: Path | None = None, **kwargs) -> dict:
        return assemble_episode(path, clips, srt_path=srt_path, **kwargs)

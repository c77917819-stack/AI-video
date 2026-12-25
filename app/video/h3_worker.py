"""MiniMax-H3 Ref2VA worker: readiness check + audio+image lip-sync path.

Ref2VA transformer weights may still be downloading. Callers must surface a clear
error — never silently fall back to looping a short LTX clip for H3-scheduled shots.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

H3_ROOT_CANDIDATES = [
    Path(os.environ.get("AI_VIDEO_H3_ROOT") or ""),
    Path("/data4/MiniMax-H3"),
    Path.home() / "Models" / "MiniMax-H3",
]
REF2VA_SHARDS = 13
ENGINE_ID = "h3_ref2va"


def resolve_h3_root() -> Path | None:
    for p in H3_ROOT_CANDIDATES:
        if p and str(p) and (p / "Ref2VA").is_dir():
            return p.resolve()
        if p and str(p) and (p / "model_index.json").is_file():
            return p.resolve()
    return None


# diffusers ≥0.43 用「modular」格式（modular_model_index.json + transformer_ref/）；
# /data4/MiniMax-H3 是 0.32 的老格式（model_index.json 里 _class_name=MiniMaxH3Pipeline），
# 新版 diffusers 里已经没有那个类，直接加载会报
# `module diffusers has no attribute MiniMaxH3Pipeline`。
REF2VA_MODULAR_CANDIDATES = [
    Path(os.environ.get("AI_VIDEO_H3_MODULAR") or ""),
    Path("/data5/MiniMax-H3-ref2va-diffusers"),
    Path.home() / "Models" / "MiniMax-H3-ref2va-diffusers",
]


def resolve_ref2va_modular() -> Path | None:
    for p in REF2VA_MODULAR_CANDIDATES:
        if not p or not str(p):
            continue
        try:
            if (p / "modular_model_index.json").is_file() and (p / "transformer_ref").is_dir():
                return p.resolve()
        except OSError:
            continue
    return None


def ref2va_dir(root: Path | None = None) -> Path | None:
    mod = resolve_ref2va_modular()
    if mod is not None:
        return mod
    root = root or resolve_h3_root()
    if not root:
        return None
    d = root / "Ref2VA"
    return d if d.is_dir() else None


def ref2va_status() -> dict:
    """Report whether Ref2VA weights are complete enough to run.

    优先看量化权重（ComfyUI 路径）：它能在本机跑起来。全精度 diffusers 权重
    需要约 87G 主机内存，本机 47G，即使齐全也只会被看门狗杀掉——所以这里
    把量化路径放在最前面，让调用方拿到「可运行」的真实结论。
    """
    try:
        from app.video import h3_comfy

        q = h3_comfy.quant_status()
        if q.get("ready"):
            return {
                "ok": True,
                "ready": True,
                "error": None,
                "root": q.get("root"),
                "ref2va": q.get("root"),
                "modular": True,
                "quant": True,
                "quant_files": q.get("files"),
                "shards_present": len(q.get("files") or {}),
                "shards_total": len(q.get("files") or {}),
                "incomplete": [],
                "missing": [],
                "bytes_present": int(float(q.get("have_gib") or 0) * 1024**3),
                "hint": None,
                "engine": h3_comfy.ENGINE_ID,
            }
    except Exception:
        pass

    mod = resolve_ref2va_modular()
    if mod is not None:
        shards = sorted((mod / "transformer_ref").glob("diffusion_pytorch_model-*.safetensors"))
        total = 0
        for p in shards:
            try:
                total += p.stat().st_size
            except OSError:
                pass
        ready = bool(shards) and total > 1_000_000_000
        return {
            "ok": ready,
            "ready": ready,
            "error": None if ready else "ref2va_weights_incomplete",
            "root": str(mod.parent),
            "ref2va": str(mod),
            "modular": True,
            "shards_present": len(shards),
            "shards_total": len(shards) or REF2VA_SHARDS,
            "incomplete": [],
            "missing": [],
            "bytes_present": total,
            "hint": None if ready else "modular Ref2VA 权重不全",
            "engine": ENGINE_ID,
        }
    root = resolve_h3_root()
    if not root:
        return {
            "ok": False,
            "ready": False,
            "error": "h3_root_missing",
            "hint": "设置 AI_VIDEO_H3_ROOT 或把 MiniMax-H3 放到 /data4/MiniMax-H3",
            "engine": ENGINE_ID,
        }
    ref = root / "Ref2VA"
    if not ref.is_dir():
        return {
            "ok": False,
            "ready": False,
            "error": "ref2va_missing",
            "root": str(root),
            "hint": "需要 Ref2VA 分区（音频参考对口型）；FL2VA 不能接外部 edge-tts 音频",
            "engine": ENGINE_ID,
        }
    tf = ref / "transformer"
    index = tf / "model.safetensors.index.json"
    expected = [f"model-{i:05d}-of-{REF2VA_SHARDS:05d}.safetensors" for i in range(1, REF2VA_SHARDS + 1)]
    present = []
    incomplete = []
    missing = []
    if tf.is_dir():
        for name in expected:
            p = tf / name
            inc = Path(str(p) + ".incomplete")
            if p.is_file() and p.stat().st_size > 1_000_000:
                present.append(name)
            elif inc.exists():
                incomplete.append(name)
            else:
                missing.append(name)
    else:
        missing = list(expected)
    ready = bool(index.is_file()) and not missing and not incomplete and len(present) == REF2VA_SHARDS
    bytes_present = 0
    if tf.is_dir():
        for p in tf.glob("model-*.safetensors*"):
            try:
                bytes_present += p.stat().st_size
            except OSError:
                pass
    return {
        "ok": ready,
        "ready": ready,
        "error": None if ready else "ref2va_weights_incomplete",
        "root": str(root),
        "ref2va": str(ref),
        "shards_present": len(present),
        "shards_total": REF2VA_SHARDS,
        "incomplete": incomplete,
        "missing": missing[:8],
        "bytes_present": bytes_present,
        "hint": (
            None
            if ready
            else "Ref2VA transformer 仍在下载/未齐；H3 对口型不可用。禁止回落到 LTX 2 秒循环拉长。"
        ),
        "engine": ENGINE_ID,
    }


def h3_ready() -> bool:
    return bool(ref2va_status().get("ready"))


# 推理时除权重外还要放激活/中间张量，按权重的 1.15 倍估，再留 4G 系统余量
_ACTIVATION_FACTOR = 1.15
_SYSTEM_RESERVE_GIB = 4.0


def estimate_ref2va_ram_gib(st: dict | None = None) -> float:
    """估算跑一次 H3 Ref2VA 需要的**主机内存**（GiB）。

    两条路径的内存账完全不一样：

    * 全精度 diffusers（modular）：transformer_ref(62G)+vae(9.8G)+audio_vae(0.6G)
      全部读进进程内存，约 87G，本机跑不了。
    * 量化 + ComfyUI：权重由 ComfyUI 按需 mmap / 分阶段搬进显存，进程里
      不需要同时持有 62G transformer，实测只需十几 G 余量。
      这里按「最大单文件 + 激活余量」估，不能沿用全精度公式，否则会永远判
      「内存不足」而挡住本来能跑的路径。
    """
    info = st or ref2va_status()
    if info.get("quant"):
        files = info.get("quant_files") or {}
        biggest = 0.0
        for meta in files.values():
            try:
                biggest = max(biggest, float(meta.get("bytes") or 0) / 1024**3)
            except (TypeError, ValueError):
                continue
        # 最大的单件（text encoder 25.3G）不一定整块驻留，留 0.5 倍 + 系统余量
        return biggest * 0.5 + _SYSTEM_RESERVE_GIB

    base = Path(str(info.get("ref2va") or ""))
    total = 0.0
    if base.is_dir():
        from app.video import memguard

        for sub in ("transformer_ref", "vae", "audio_vae"):
            total += memguard.dir_size_gib(base / sub)
    if total <= 0:
        # 拿不到目录就先按已知的最坏情况算
        total = 72.0
    return total * _ACTIVATION_FACTOR + _SYSTEM_RESERVE_GIB


def generate_ref2va(
    image: Path,
    audio: Path,
    out_mp4: Path,
    *,
    prompt: str = "",
    seconds: float = 6.0,
    seed: int = 0,
    width: int | None = None,
    height: int | None = None,
    has_dialogue: bool | None = None,
    framing: str = "",
    emotion: str = "",
    dialogue: str = "",
    performance_type: str = "",
    body_motion_en: str = "",
    camera_motion_en: str = "",
    listeners_clause: str = "",
    gesture_level: str = "",
    shot_size: str = "",
    end_pose_en: str = "",
    steps: int | None = None,
    needs_lipsync: bool | None = None,
    style_bible: dict | None = None,
    style_exec: dict | None = None,
    episode: int | None = None,
    emotion_phases: list | None = None,
) -> dict:
    """Run Ref2VA (image + audio → lip-synced video). Clear error if weights incomplete.

    ``prompt`` 通常是 look_bind 拼出来的 camera.note，里面会同时出现「缓缓拉远」
    和「camera 固定」这类互相矛盾的要求。H3 会照「拉远」执行，人脸随之缩小到
    几十像素、口型无从表现。所以这里先过一遍 h3_prompt.sanitize_h3_prompt。
    """
    st = ref2va_status()
    meta = {
        "ok": False,
        "provider": ENGINE_ID,
        "video_engine": ENGINE_ID,
        "i2v": ENGINE_ID,
        "ref2va": st,
        "seconds": float(seconds),
        "fallback_disabled": True,
    }
    if not st.get("ready"):
        meta["error"] = "h3_ref2va_not_ready"
        meta["error_message"] = (
            "H3 Ref2VA 权重未就绪，无法做音画同步成片；"
            "已禁止回落 LTX 循环拉长。"
            f"进度 {st.get('shards_present')}/{st.get('shards_total')}。"
        )
        return meta
    image = Path(image)
    audio = Path(audio)
    out_mp4 = Path(out_mp4)
    if not image.is_file():
        meta["error"] = "h3_image_missing"
        meta["error_message"] = "H3 需要 Flux 首帧图"
        return meta
    if not audio.is_file() or audio.stat().st_size < 44:
        meta["error"] = "h3_audio_missing"
        meta["error_message"] = "H3 Ref2VA 需要 edge-tts 音频（对口型由 TTS 控声）"
        return meta
    # —— 口型分流：needs_lipsync=true → fitted + pin；false → 静音驱动音频 + 不钉扎 ——
    # 走位/起坐/画外音镜头一律不钉口型、且不能把带人声的配音喂给 H3 音频参考
    # （否则 H3 会按人声驱动口型，和最终混入的画外音对不上）。
    from app.video.performance import DEFAULT_STEPS, LIPSYNC_TYPES

    ptype = str(performance_type or "").strip()
    eff_steps = int(steps) if steps else int(DEFAULT_STEPS.get(ptype, 8))
    _no_lip_ptype = ptype in (
        "action_no_dialogue",
        "action_walk_no_dialogue",
        "action_turn_no_dialogue",
        "action_stand_sit_no_dialogue",
    )
    if needs_lipsync is None:
        needs_lipsync = bool(ptype in LIPSYNC_TYPES) if ptype else bool(has_dialogue)
    if _no_lip_ptype:
        needs_lipsync = False
    pin_audio = bool(needs_lipsync)
    meta["needs_lipsync"] = bool(needs_lipsync)

    # 静音配音直接拒：出片只会得到「对着空气说话」，还白烧一次完整去噪。
    # 无口型镜头音轨不钉口型（decode 后丢弃 H3 音轨），允许静音占位。
    try:
        from app.video.h3_frames import is_silent

        if needs_lipsync and is_silent(audio):
            meta["error"] = "h3_audio_silent"
            meta["error_message"] = (
                "配音整段静音（edge-tts 回落占位），无法对口型；请先重录 TTS 再出片"
            )
            return meta
    except Exception:
        pass

    # —— 提示词卫生：删掉「拉远/远景」，对白镜头锁近景 ——
    from app.video.h3_prompt import sanitize_h3_prompt, sanitize_meta

    if has_dialogue is None:
        # 没显式传就按内容判断：note 里带 Dialogue/台词 说明这条有人说话
        has_dialogue = bool(__import__("re").search(r"(dialogue|台词|：)", prompt or "", __import__("re").IGNORECASE))
    # 无口型镜头：台词不进文本条件，并强制闭口约束
    has_dialogue = bool(has_dialogue) and bool(needs_lipsync)
    clean = sanitize_h3_prompt(
        prompt,
        has_dialogue=has_dialogue,
        framing=framing,
        emotion=emotion,
        dialogue=dialogue if needs_lipsync else "",
        performance_type=performance_type or None,
        body_motion_en=body_motion_en,
        camera_motion_en=camera_motion_en,
        listeners_clause=listeners_clause,
        gesture_level=gesture_level,
        shot_size=shot_size,
        end_pose_en=end_pose_en,
        style_bible=style_bible,
        style_exec=style_exec,
        episode=episode,
        emotion_phases=emotion_phases if isinstance(emotion_phases, list) else None,
    )
    prompt = clean["prompt"]
    meta.update(sanitize_meta(clean))
    meta["h3_prompt_chars"] = len(prompt)

    # —— 画布：按首帧图定，别把横屏项目塞进竖画幅 ——
    if width is None or height is None:
        from app.video.h3_comfy import canvas_for_image

        width, height = canvas_for_image(image)
    meta["canvas"] = {"width": int(width), "height": int(height)}

    # —— 帧数：按「有效语音结尾」规划，并把配音对齐到选定帧数 ——
    # 6 秒配音 = 144 帧，而 VAE 只接受 %17==5 的帧数；不显式规划就会被静默补到
    # 158 帧，整片崩成无人脸（详见 app/video/h3_frames.py）。
    from app.video.h3_frames import fit_audio, plan_frames, speech_end_seconds

    audio_fitted: Path | None = None
    plan = plan_frames(float(seconds or 6.0))
    try:
        speech_end = speech_end_seconds(audio)
        if speech_end:
            plan = plan_frames(float(seconds or 6.0), speech_end=speech_end)
    except Exception:
        speech_end = None
    meta["frames"] = plan
    if plan.get("overflow"):
        meta["frames_warning"] = (
            f"台词约 {plan['need_frames']} 帧，超过单条镜头上限 {plan['num_frames']} 帧；"
            "已按上限截断，建议把这条台词拆成两条镜头"
        )
    if plan.get("trim_audio") or plan.get("pad_audio"):
        try:
            import atexit
            import shutil
            import tempfile

            tmp_dir = Path(tempfile.mkdtemp(prefix="h3_audio_"))
            # 中途任何 return 都不该把临时配音留在 /tmp 里堆着
            atexit.register(lambda d=str(tmp_dir): shutil.rmtree(d, ignore_errors=True))
            fitted = tmp_dir / "fitted.wav"
            if fit_audio(audio, fitted, float(plan["seconds"])):
                audio_fitted = fitted
                meta["audio_fitted"] = {
                    "path": str(fitted),
                    "seconds": plan["seconds"],
                    "trimmed": bool(plan.get("trim_audio")),
                    "padded": bool(plan.get("pad_audio")),
                }
        except Exception as exc:
            meta["audio_fit_error"] = f"{type(exc).__name__}: {exc}"[:200]
    audio_in = audio_fitted or audio

    # —— 音频参考分流 ——
    # needs_lipsync=true：fitted.wav 直接作音频参考（配合钉扎）；
    # needs_lipsync=false：生成等长低底噪 drive_audio.wav 喂 H3，绝不喂带人声的
    #   audio_in；decode/封装阶段仍用 audio_in（画外音/环境音）覆盖 H3 自生成音轨。
    from app.video.h3_audio_policy import resolve_h3_audio_ref

    audio_ref, ref_info = resolve_h3_audio_ref(
        audio_in,
        needs_lipsync=bool(needs_lipsync),
        drive_path=out_mp4.with_name("drive_audio.wav"),
    )
    meta.update(ref_info)
    meta["performance_steps"] = eff_steps
    meta["pin_audio"] = pin_audio
    meta["audio_in"] = str(audio_in)
    meta["audio_ref"] = str(audio_ref)

    # —— 优先走 ComfyUI 量化路径 ——
    # 全精度 diffusers 要 87G 主机内存，本机 47G 必死；量化路径由 ComfyUI
    # 把权重分阶段搬进显存，是这台机器上唯一可行的 H3 实现。
    if st.get("quant"):
        from app.video import h3_comfy

        try:
            done = h3_comfy.generate(
                image,
                audio_in,
                out_mp4,
                audio_ref=audio_ref,
                prompt=prompt,
                seconds=float(plan["seconds"]),
                seed=seed,
                width=width,
                height=height,
                steps=eff_steps,
                pin_audio=pin_audio,
            )
        except Exception as exc:
            meta["error"] = "h3_comfy_failed"
            meta["error_message"] = f"H3 量化（ComfyUI）成片失败：{str(exc)[:600]}"
            meta["engine_used"] = h3_comfy.ENGINE_ID
            return meta
        meta.update(done)
        meta["ok"] = True
        meta["path"] = str(out_mp4)
        meta["engine_used"] = h3_comfy.ENGINE_ID
        try:
            from app.video.h3_audio_policy import finalize_mp4_audio

            meta["audio_policy"] = finalize_mp4_audio(
                out_mp4, audio_in, pin=bool(pin_audio), sr=int(plan.get("sample_rate") or 32000)
            )
        except Exception as exc:
            meta["audio_policy_error"] = f"{type(exc).__name__}: {exc}"[:200]
            meta["ok"] = False
            meta["error"] = "audio_policy_gate_failed"
            try:
                out_mp4.unlink(missing_ok=True)
            except Exception:
                pass
        return meta

    # Real call path: subprocess into torch env when available; still explicit on failure.
    from pathlib import Path as _Path

    py_env = os.environ.get("AI_VIDEO_H3_PYTHON")
    candidates = [Path(py_env)] if py_env else []
    candidates += [
        _Path("/data5/ai-video-torch26/bin/python"),
        _Path("/data4/data2_backup/ai-video-torch26/bin/python"),
        _Path.home() / "miniconda3/envs/ai-video-torch26/bin/python",
    ]
    py = next((p for p in candidates if p.is_file()), candidates[0])
    if not py.is_file():
        meta["error"] = "h3_python_missing"
        meta["error_message"] = (
            f"找不到 H3 Python 环境：{py}"
            "（可设 AI_VIDEO_H3_PYTHON 指向含 torch/diffusers 的解释器）"
        )
        return meta

    runner = Path(__file__).resolve().parent / "h3_runner.py"
    import subprocess
    import sys

    # —— 内存 preflight：H3 权重约 72G，本机 47G 物理内存，硬加载必卡死 ——
    from app.video import memguard

    need_gib = estimate_ref2va_ram_gib(st)
    try:
        guard_info = memguard.check(need_gib, "H3 Ref2VA 成片", allow_override=True)
    except memguard.MemoryGuardError as exc:
        meta["error"] = "h3_memory_insufficient"
        meta["error_message"] = str(exc)
        meta["memory"] = memguard.snapshot()
        meta["need_gib"] = round(need_gib, 1)
        return meta

    # 释放 ComfyUI 占的显存，避免和 Flux/VAE 抢卡后再 OOM
    freed = memguard.free_comfy_vram()

    cmd = [
        str(py if py.is_file() else sys.executable),
        str(runner),
        "--image",
        str(image),
        "--audio",
        str(audio_ref),
        "--out",
        str(out_mp4),
        "--prompt",
        prompt or "cinematic talking shot, natural lip sync",
        "--seconds",
        str(max(5.0, min(8.0, float(plan["seconds"] or 6)))),
        "--num-frames",
        str(int(plan["num_frames"])),
        "--seed",
        str(int(seed or 0)),
        "--width",
        str(int(width)),
        "--height",
        str(int(height)),
        "--ref2va",
        str(st.get("ref2va") or ""),
    ]
    env = dict(os.environ)
    env.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
    # 给子进程一个「软上限」：留 3G 余量给系统，剩余可用内存就是它的天花板
    rss_limit = max(4.0, memguard.available_gib() - 3.0)
    if guard_info.get("override"):
        # 用户强开时也至少留 2G，避免把系统彻底打死
        rss_limit = max(4.0, memguard.available_gib() - 2.0)
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=str(Path(__file__).resolve().parents[2]),
            env=env,
        )
    except Exception as exc:
        meta["error"] = "h3_runner_exception"
        meta["error_message"] = f"H3 runner 启动失败：{exc}"
        return meta

    watchdog = memguard.RssWatchdog(proc.pid, rss_limit, label="h3_runner")
    try:
        with watchdog:
            try:
                stdout, stderr = proc.communicate(timeout=1800)
            except subprocess.TimeoutExpired:
                proc.kill()
                stdout, stderr = proc.communicate()
                meta["error"] = "h3_timeout"
                meta["error_message"] = "H3 成片超时（30 分钟），已终止，避免继续占内存"
                meta["memory"] = memguard.snapshot()
                return meta
    except Exception as exc:
        meta["error"] = "h3_runner_exception"
        meta["error_message"] = f"H3 runner 执行异常：{exc}"
        return meta

    if watchdog.killed:
        meta["error"] = "h3_memory_killed"
        meta["error_message"] = (
            f"H3 子进程内存涨到 {watchdog.peak_gib:.0f}G，超过安全上限 {rss_limit:.0f}G，"
            "已被看门狗终止以保护整机（否则会卡死/OOM 重启）。"
            "该模型需要约 72G 内存，本机不满足。"
        )
        meta["memory"] = memguard.snapshot()
        meta["watchdog"] = watchdog.summary()
        return meta

    proc.stdout_text = stdout or ""
    proc.stderr_text = stderr or ""
    proc.returncode_local = proc.returncode
    line = (stdout or "").strip().splitlines()
    parsed: dict = {}
    if line:
        try:
            parsed = json.loads(line[-1])
        except Exception:
            parsed = {"raw": line[-1][:500]}
    if proc.returncode != 0 or not parsed.get("ok") or not out_mp4.exists():
        meta["error"] = parsed.get("error") or "h3_ref2va_failed"
        meta["error_message"] = str(
            parsed.get("error_message")
            or parsed.get("error")
            or (stderr or "")[-600]
            or "H3 Ref2VA 失败"
        )[:500]

        meta["stderr"] = (proc.stderr or "")[-800:]
        meta["returncode"] = proc.returncode
        meta["runner"] = parsed
        return meta
    meta.update(parsed)
    meta["ok"] = True
    meta["path"] = str(out_mp4)
    try:
        from app.video.h3_audio_policy import finalize_mp4_audio

        meta["audio_policy"] = finalize_mp4_audio(
            out_mp4, audio_in, pin=bool(pin_audio), sr=int(plan.get("sample_rate") or 32000)
        )
    except Exception as exc:
        meta["audio_policy_error"] = f"{type(exc).__name__}: {exc}"[:200]
        meta["ok"] = False
        meta["error"] = "audio_policy_gate_failed"
        try:
            out_mp4.unlink(missing_ok=True)
        except Exception:
            pass
    return meta

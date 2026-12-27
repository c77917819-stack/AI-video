#!/usr/bin/env python3
"""H3 常驻批处理：文本编码器/DiT/VAE 各只加载一次，循环处理一批镜头。

三阶段（各自独立进程，避免 62G 文本编码器 + 72G DiT 互相挤爆内存）：
  1) encode  : Qwen3-VL 62G 只加载一次；循环 clips 只替换首帧/音频/prompt，
               把 prompt_embeds.pt 写到各自 out_dir（按 prompt+首帧内容去重缓存）。
  2) denoise : DiT 72G + turbo LoRA 只加载一次；循环 clips 只换 prompt_embeds、
               首帧/音频参考与音频钉扎；去噪后把 latent 存到 out_dir/latents.pt
               （不在此进程做 VAE 解码，腾出显存与主机内存）。
  3) decode  : VAE/audio_vae 只加载一次；循环 latents.pt → clip_h3.mp4（带音轨）。

断点续跑：已存在 prompt_embeds.pt / latents.pt / clip_h3.mp4 的阶段自动跳过。
单条失败：记录错误后继续下一条，不拖垮整批。
逐片落盘：每条镜头 encode/denoise/decode 完成即写文件与 meta。

用法（driver 用 torch python 运行）：
  python scripts/h3_resident_batch.py --clips new_a_4,new_a_8 --spec-json artifacts/.../batch.json
  python scripts/h3_resident_batch.py --from 1 --to 20 --out-root artifacts/h3-batch-E01
  python scripts/h3_resident_batch.py --phase encode --work <resolved.json>
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import wave
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

NOVEL = "d28b19f91097"
EPISODE = 1
MODEL_DEFAULT = "/data5/MiniMax-H3-ref2va-diffusers"
TORCH_PY_DEFAULT = os.environ.get("AI_VIDEO_TORCH_PYTHON", "/data5/ai-video-torch26/bin/python")
DEFAULT_GPU_BLOCKS = 50


def json_log(phase: str, **kw) -> None:
    print(json.dumps({"phase": phase, **kw}, ensure_ascii=False), flush=True)

_GPU_LEASE = None


def _vram_snapshot(torch_mod) -> dict:
    try:
        free_b, total_b = torch_mod.cuda.mem_get_info()
        return {
            "vram_alloc_gb": round(torch_mod.cuda.memory_allocated() / 1024**3, 2),
            "vram_reserved_gb": round(torch_mod.cuda.memory_reserved() / 1024**3, 2),
            "vram_free_gb": round(free_b / 1024**3, 2),
            "vram_total_gb": round(total_b / 1024**3, 2),
        }
    except Exception:
        return {}


def _enter_gpu_phase(phase: str) -> None:
    """H3 阶段进入重计算前：拿全局 GPU 互斥锁 + 卸载 ComfyUI 模型清显存。

    若 driver 已持锁（AI_VIDEO_H3_LOCK_PARENT=1），子进程沿用父进程的锁，不重复 acquire。
    """
    global _GPU_LEASE
    try:
        from app.video.comfy_control import prepare_comfy_for_h3
        from app.video.gpu_lock import acquire_gpu

        parent_held = os.environ.get("AI_VIDEO_H3_LOCK_PARENT", "0") not in ("0", "false", "False", "no", "")
        if not parent_held and _GPU_LEASE is None:
            start = time.time()
            lease = acquire_gpu(
                f"h3:{phase}",
                reason=f"H3 resident phase {phase}",
                poll_sec=2.0,
                extra={"h3_stage": phase},
            )
            _GPU_LEASE = lease
            json_log(
                "gpu_lock_acquired",
                phase_tag=phase,
                holder=f"h3:{phase}",
                waited_sec=round(time.time() - start, 1),
                inherited=bool(parent_held),
            )
        prep = prepare_comfy_for_h3()
        json_log("comfy_prepare_for_h3", phase_tag=phase, comfy=prep)
    except Exception as exc:
        json_log("gpu_lock_error", phase_tag=phase, error=f"{type(exc).__name__}: {str(exc)[:200]}")



# 每个 DiT block 权重 ≈ 1.20GiB（bf16，50 块共 61.7GiB），非块模块约 1.6GiB。
# 48G 单卡若按 80G 配置常驻 48 块（≈59.3GiB）会在加载/首步直接 OOM 甚至把机器拖死；
# 这里按实际显存自动收紧常驻块数，余量留给激活 / 参考帧 VAE 临时上卡。
_BLOCK_WEIGHT_GIB = 1.202
_NON_BLOCK_WEIGHT_GIB = 1.6
_BLOCK_CAP_BY_VRAM_GB = (
    (70, 50),  # 80G 卡：保持原 48~50 块
    (40, 26),  # 48G 卡：≈32.9GiB 权重，余 ~14GiB 给激活/VAE
    (30, 20),
    (20, 12),
)


def fit_gpu_blocks_to_device(requested: int) -> int:
    """按当前显卡实际显存收紧常驻 GPU 的 block 数（显存不足时自动降，不改变大卡性能）。"""
    req = max(1, int(requested or 0))
    try:
        import torch

        total_gib = float(torch.cuda.get_device_properties(0).total_memory) / 1024**3
    except Exception:
        return req
    cap = 8
    for min_gb, blocks in _BLOCK_CAP_BY_VRAM_GB:
        if total_gib >= min_gb:
            cap = blocks
            break
    # 再用权重估算兜底：权重 + 固定余量 8GiB（激活/上下文）不能超过显存
    by_weight = int((total_gib - _NON_BLOCK_WEIGHT_GIB - 8.0) / _BLOCK_WEIGHT_GIB)
    cap = max(1, min(cap, max(by_weight, 1)))
    return min(req, cap)


def _clip_log(out_dir: Path, text: str) -> None:
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        with (out_dir / "run.log").open("a", encoding="utf-8") as fh:
            fh.write(text.rstrip() + "\n")
    except Exception:
        pass


# —— 无口型镜头裁剪规则（2026-12-24 审片修正） ——
# 旧逻辑按固定 target_sec 硬裁，会把比 target_sec 更长的尾音直接切掉
# （E01_S06_12 旁白到 4.14s，却按 4.0s 裁掉 0.14s）；短句镜头又白送近 2 秒静音。
# 新逻辑：先保语音不截断（speech_end + 0.25s），短句再收短到 speech_end + 0.40s，
# 并在切点前加 20–30ms 尾淡出，避免波形硬断。
TAIL_PAD_SEC = 0.25
SHORT_TAIL_SEC = 0.40
TAIL_FADE_SEC = 0.025
MIN_CLIP_SEC = 1.6


def plan_trim_seconds(target_sec: float, speech_end: float, actual_dur: float) -> float:
    """按语音结尾决定无口型镜头的成片时长（秒），保证不截尾音且短句不拖静音。"""
    actual = max(0.0, float(actual_dur or 0.0))
    target = max(0.0, float(target_sec or 0.0))
    end = max(0.0, float(speech_end or 0.0))
    if target <= 0:
        target = actual
    if end > 0:
        need = end + TAIL_PAD_SEC
        if need > target:
            # 语音比计划时长更长：延长到不切尾
            desired = need
        else:
            # 短句镜头：收到语音结尾后 0.40s，去掉无意义静音
            desired = max(MIN_CLIP_SEC, min(target, end + SHORT_TAIL_SEC))
    else:
        desired = target
    if actual > 0:
        desired = min(actual, desired)
    return round(max(0.5, desired), 3)


def _speech_end_for_job(job: dict) -> float:
    """读取计划里的有效语音结尾；旧 job 缺字段时回退读 out_dir/plan.json。"""
    try:
        plan = job.get("plan") if isinstance(job.get("plan"), dict) else {}
        end = float(plan.get("speech_end") or 0.0)
        if end > 0:
            return end
    except (TypeError, ValueError):
        end = 0.0
    try:
        plan_path = Path(job.get("out_dir") or ".") / "plan.json"
        if plan_path.is_file():
            data = json.loads(plan_path.read_text(encoding="utf-8"))
            return float(data.get("speech_end") or 0.0)
    except Exception:
        pass
    return 0.0


# ───────────────────────────── 驱动（prepare + 调度） ─────────────────────────────

def _sha1_bytes(p: Path) -> str:
    h = hashlib.sha1()
    try:
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    except Exception:
        return "missing"
    return h.hexdigest()


def _decode_cache_key(job: dict) -> str:
    sb = Path(job["storyboard"])
    aud = str(job.get("audio_ref_path") or job.get("drive_audio") or job.get("fitted") or "")
    raw = "|".join(
        [
            str(job.get("prompt") or ""),
            _sha1_bytes(sb),
            str(int(job.get("width") or 1344)),
            str(int(job.get("height") or 768)),
            "lipsync=" + ("1" if job.get("needs_lipsync") else "0"),
            _sha1_bytes(Path(aud)) if aud else "no_audio",
        ]
    )
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:24]


# ── 音频参考分流（needs_lipsync=false → 静音/低环境 drive_audio.wav）──────────
# 共享实现见 app/video/h3_audio_policy.py（网页队列与批处理共用同一套分流/校验）。
from app.video.h3_audio_policy import (  # noqa: E402
    DRIVE_AUDIO_RMS_MAX,
    DRIVE_AUDIO_SEC_TOL,
    ensure_drive_audio,
    wav_stats as _wav_stats,
)


def _audio_ref_for_job(job: dict, log=None) -> Path:
    """返回该镜头应喂给 H3 的音频参考路径，并在 encode/denoise 前做硬校验与日志。"""
    out_dir = Path(job.get("out_dir") or ".")
    fitted = Path(job.get("fitted") or (out_dir / "fitted.wav"))
    needs_lipsync = bool(job.get("needs_lipsync"))
    pin = bool(job.get("pin"))
    shot = job.get("shot") if isinstance(job.get("shot"), dict) else {}
    shot_id = str((shot or {}).get("shot_id") or job.get("id") or "")
    dlg_mode = str((shot or {}).get("dialogue_mode") or job.get("dialogue_mode") or "")
    if not needs_lipsync:
        ref = Path(job.get("drive_audio") or (out_dir / "drive_audio.wav"))
        if not ref.is_file() or not fitted.is_file() or ref.resolve() == fitted.resolve():
            if fitted.is_file():
                ensure_drive_audio(fitted, ref)
            else:
                raise RuntimeError(f"missing_fitted_wav_for_drive_audio: {fitted}")
        if ref.resolve() == fitted.resolve():
            raise RuntimeError("needs_lipsync=false 时音频参考不能是 fitted.wav")
        ref_st = _wav_stats(ref)
        fit_st = _wav_stats(fitted)
        if abs(ref_st["sec"] - fit_st["sec"]) > DRIVE_AUDIO_SEC_TOL or ref_st["frames"] != fit_st["frames"]:
            raise RuntimeError(
                f"drive_audio 长度与 fitted.wav 不一致: drive={ref_st['sec']}s/{ref_st['frames']}f "
                f"fitted={fit_st['sec']}s/{fit_st['frames']}f"
            )
        if ref_st["rms"] > DRIVE_AUDIO_RMS_MAX:
            raise RuntimeError(f"drive_audio RMS 过高: {ref_st['rms']} > {DRIVE_AUDIO_RMS_MAX}")
        # offscreen_voiceover 必须无同屏说话人、不钉扎
        if dlg_mode == "offscreen_voiceover":
            if shot.get("speakers"):
                raise RuntimeError(f"offscreen_voiceover speakers 必须为空: {shot.get('speakers')}")
            if pin:
                raise RuntimeError("offscreen_voiceover pin 必须为 false")
        prompt_low = str(job.get("prompt") or "").lower()
        vo_txt = str(shot.get("voiceover_text") or "").strip()
        if vo_txt and vo_txt.lower() in prompt_low:
            raise RuntimeError("needs_lipsync=false 的 prompt 不应包含画外音台词文本")
        for tok in ("closed mouth", "lips sealed", "no speaking", "no lip movement"):
            if tok not in prompt_low:
                raise RuntimeError(f"needs_lipsync=false 的 prompt 缺少闭口约束: {tok}")
        job["drive_audio"] = str(ref)
        job["drive_audio_rms"] = ref_st["rms"]
        job["audio_ref_path"] = str(ref)
        if log:
            log(
                "encode_ref_check",
                shot_id=shot_id,
                clip=job.get("id"),
                dialogue_mode=dlg_mode,
                needs_lipsync=False,
                pin=pin,
                audio_ref_path=str(ref),
                drive_audio_rms=ref_st["rms"],
                drive_audio_sec=ref_st["sec"],
                fitted_sec=fit_st["sec"],
            )
        return ref
    # needs_lipsync=true：必须用 fitted.wav 且 pin=true
    if not pin:
        raise RuntimeError("needs_lipsync=true 时 pin 必须为 true")
    if not fitted.is_file():
        raise RuntimeError(f"missing_fitted_wav: {fitted}")
    fit_st = _wav_stats(fitted)
    job["audio_ref_path"] = str(fitted)
    job["drive_audio_rms"] = fit_st["rms"]
    if log:
        log(
            "encode_ref_check",
            shot_id=shot_id,
            clip=job.get("id"),
            dialogue_mode=dlg_mode,
            needs_lipsync=True,
            pin=pin,
            audio_ref_path=str(fitted),
            drive_audio_rms=fit_st["rms"],
        )
    return fitted


def prepare_jobs(args) -> tuple[list[dict], Path]:
    """把 spec / 项目分镜解析成可执行 jobs；完成裁剪/帧数规划/音频适配。"""
    from app.video.h3_frames import fit_audio

    out_root = Path(args.out_root).expanduser().resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    jobs: list[dict] = []

    spec_items: list[dict] = []
    if args.spec_json:
        data = json.loads(Path(args.spec_json).read_text(encoding="utf-8"))
        spec_items = data.get("clips") if isinstance(data, dict) else data
        if args.out_root == "":
            out_root = Path(args.spec_json).resolve().parent / "runs_persistent"
        out_root.mkdir(parents=True, exist_ok=True)
    else:
        proj = json.loads((ROOT / "data" / "novels" / NOVEL / "video" / "project.json").read_text(encoding="utf-8"))
        ep = next((e for e in (proj.get("episodes") or []) if int(e.get("index") or 0) == EPISODE), None)
        if ep is None:
            raise SystemExit("episode_missing")
        clips_src = ep.get("clips") or []
        if args.clips:
            want = [c.strip() for c in args.clips.split(",") if c.strip()]
            clips_src = [c for c in clips_src if str(c.get("id") or "") in want]
        else:
            picked = []
            for c in clips_src:
                cid = str(c.get("id") or "")
                try:
                    idx = int(cid.split("_")[-1])
                except ValueError:
                    continue
                if args.lo <= idx <= args.hi:
                    picked.append(c)
            clips_src = picked
        for cl in clips_src:
            cid = str(cl.get("id") or "")
            src = ROOT / "data" / "novels" / NOVEL / "video" / "episodes" / f"E{EPISODE:02d}" / "clips" / cid
            spec_items.append(
                {
                    "id": cid,
                    "storyboard": str(src / "storyboard.png"),
                    "voice": str(src / "voice.wav"),
                    "shot": dict(cl.get("shot") or {}),
                }
            )

    for item in spec_items:
        cid = str(item.get("id") or item.get("clip") or "").strip()
        if not cid:
            continue
        sb = Path(item.get("storyboard") or (item.get("dir") and Path(item["dir"]) / "storyboard.png") or "")
        voice = Path(item.get("voice") or (item.get("dir") and Path(item["dir"]) / "voice.wav") or "")
        if not sb.is_absolute():
            sb = (ROOT / sb).resolve()
        if not voice.is_absolute():
            voice = (ROOT / voice).resolve()
        out_dir = Path(item.get("out_dir") or (out_root / cid))
        if not out_dir.is_absolute():
            out_dir = (ROOT / out_dir).resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        mp4 = out_dir / "clip_h3.mp4"
        # 首帧换脸门控：ReActor 未完成/身份门控未过的镜头不送 H3（记录原因待重抽重换）
        try:
            from app.video.first_frame_gate import storyboard_swap_ready

            fg = storyboard_swap_ready({"storyboard": str(sb), "storyboard_meta": item.get("storyboard_meta") or {}})
        except Exception as exc:
            fg = {"ready": True, "reactor_status": "gate_error", "skipped_reason": f"{type(exc).__name__}"}
        if not fg.get("ready"):
            rej_path = out_root / "_persistent_work" / "first_frame_gate_rejected.json"
            try:
                rej_path.parent.mkdir(parents=True, exist_ok=True)
                prev = json.loads(rej_path.read_text(encoding="utf-8")) if rej_path.is_file() else {}
                prev[cid] = {"reactor_status": fg.get("reactor_status"), "skipped_reason": fg.get("skipped_reason")}
                rej_path.write_text(json.dumps(prev, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            except Exception:
                pass
            json_log("first_frame_gate_reject", clip=cid, reactor_status=fg.get("reactor_status"), skipped_reason=fg.get("skipped_reason"))
            continue

        shot = dict(item.get("shot") or {})
        prompt = str(item.get("prompt") or "").strip()
        if not prompt:
            if shot:
                from h3_batch import build_h3_prompt

                prompt = build_h3_prompt(shot)
            elif (Path(item.get("dir") or sb.parent) / "prompt.txt").is_file():
                prompt = (Path(item.get("dir") or sb.parent) / "prompt.txt").read_text(encoding="utf-8").strip()
        steps = item.get("steps")
        pin = item.get("pin")
        if shot:
            from app.video.performance import normalize_performance, pin_for_shot, steps_for_shot

            nshot = normalize_performance(dict(shot))
            if steps is None:
                steps = steps_for_shot(nshot)
            if pin is None:
                pin = pin_for_shot(nshot)
            if item.get("shot") is not None:
                shot = nshot
        if steps is None:
            steps = int(args.steps or 8)
        if pin is None:
            pin = not bool(args.no_pin)
        # 口型分流：needs_lipsync=true → fitted.wav + pin；false → drive_audio.wav + 不钉扎
        needs_lipsync = bool((shot or {}).get("needs_lipsync")) if shot else bool(pin)
        dialogue_mode = str((shot or {}).get("dialogue_mode") or "")
        if dialogue_mode == "offscreen_voiceover" and isinstance(shot, dict):
            shot["speakers"] = []
            shot["listeners"] = []
            pin = False
        pin = bool(needs_lipsync)
        if not needs_lipsync:
            vo_txt = str((shot or {}).get("voiceover_text") or "").strip()
            dlg_txt = str((shot or {}).get("dialogue") or "").strip()
            for said in (vo_txt, dlg_txt):
                if said:
                    prompt = prompt.replace(said, "")
            if "closed mouth" not in prompt.lower() or "lips sealed" not in prompt.lower():
                prompt = prompt.rstrip("。") + "。closed mouth, lips sealed, no speaking, no lip movement"

        out_mp4 = out_dir / "clip_h3.mp4"
        done = out_mp4.is_file() and out_mp4.stat().st_size > 1000 and not args.retry_failed and not args.force
        # 配音更新（voice_stale.flag 或 voice.wav 比中间产物新）→ 失效 fitted/plan/embeds/latents/成片
        stale_flag = out_dir / "voice_stale.flag"
        voice_mtime = voice.stat().st_mtime if voice.is_file() else 0.0
        flag_fresh = False
        if stale_flag.is_file():
            try:
                flag_fresh = stale_flag.stat().st_mtime >= voice_mtime - 1.0
            except OSError:
                flag_fresh = False
        if voice_mtime and (stale_flag.is_file() or flag_fresh):
            done = False
        job = {
            "id": cid,
            "storyboard": str(sb),
            "voice": str(voice),
            "out_dir": str(out_dir),
            "mp4": str(out_mp4),
            "prompt": prompt,
            "shot": shot,
            "steps": int(steps),
            "pin": bool(pin),
            "needs_lipsync": bool(needs_lipsync),
            "dialogue_mode": dialogue_mode,
            "audio_policy": str((shot or {}).get("audio_policy") or ""),
            "target_sec": float(item.get("target_sec") or (shot or {}).get("target_sec") or 0),
            "ambient_audio": str(item.get("ambient_audio") or (shot or {}).get("ambient_audio") or ""),
            "bgm_audio": str(item.get("bgm_audio") or (shot or {}).get("bgm_audio") or ""),
            "sfx_audio": str(item.get("sfx_audio") or (shot or {}).get("sfx_audio") or ""),
            "seed": int(item.get("seed") or args.seed or 42),
            "width": int(item.get("width") or args.width or 1344),
            "height": int(item.get("height") or args.height or 768),
            "gpu_blocks": min(DEFAULT_GPU_BLOCKS, int(item.get("gpu_blocks") or args.gpu_blocks or DEFAULT_GPU_BLOCKS)),
            "fit_done": False,
            "first_frame_reactor_status": fg.get("reactor_status") or "",
            "first_frame_skipped_reason": fg.get("skipped_reason") or "",
        }
        # 16: 帧数规划 + 音频适配
        if sb.is_file() and voice.is_file():
            fitted = out_dir / "fitted.wav"
            plan_path = out_dir / "plan.json"
            vm = voice.stat().st_mtime
            # 配音比中间产物新：作废旧拟合/嵌入/去噪/成片，避免成片口型/旁白与最新配音不一致
            for old in (plan_path, fitted, out_dir / "prompt_embeds.pt", out_dir / "latents.pt", out_mp4):
                if old.is_file() and old.stat().st_mtime < vm - 1.0:
                    try:
                        old.unlink()
                    except Exception:
                        pass
            if (not out_mp4.is_file()) and done:
                done = False
            if plan_path.is_file() and fitted.is_file() and fitted.stat().st_mtime >= vm - 1.0:
                plan = json.loads(plan_path.read_text(encoding="utf-8"))
            else:
                try:
                    from h3_batch import plan_for_clip

                    plan = plan_for_clip(voice)
                    fit_audio(voice, fitted, float(plan["seconds"]))
                    plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
                except Exception as exc:
                    plan = {"error": f"{type(exc).__name__}: {exc}"[:200]}
            job["fitted"] = str(fitted)
            job["plan"] = plan
            job["num_frames"] = int(item.get("num_frames") or plan.get("num_frames") or 124)
            job["fit_done"] = fitted.is_file()
            if job["fit_done"]:
                if needs_lipsync:
                    job["drive_audio"] = str(fitted)
                    job["audio_ref_path"] = str(fitted)
                else:
                    drive_path = out_dir / "drive_audio.wav"
                    st_drive = ensure_drive_audio(fitted, drive_path)
                    job["drive_audio"] = str(drive_path)
                    job["audio_ref_path"] = str(drive_path)
                    job["drive_audio_rms"] = st_drive["rms"]
                    job["drive_audio_sec"] = st_drive["sec"]
                    fit_st = _wav_stats(fitted)
                    job["fitted_sec"] = fit_st["sec"]
                    if abs(st_drive["sec"] - fit_st["sec"]) > DRIVE_AUDIO_SEC_TOL or st_drive["frames"] != fit_st["frames"]:
                        raise RuntimeError(f"drive_audio 与 fitted.wav 长度不一致: {st_drive} vs {fit_st}")
                    if st_drive["rms"] > DRIVE_AUDIO_RMS_MAX:
                        raise RuntimeError(f"drive_audio RMS 过高: {st_drive['rms']}")
        else:
            job["fitted"] = ""
            job["plan"] = {}
            job["num_frames"] = int(item.get("num_frames") or 124)
            job["fit_done"] = False
        job["done"] = done
        job["cache_key"] = _decode_cache_key(job) if sb.is_file() else ""
        job["embeds"] = str(out_dir / "prompt_embeds.pt")
        job["latents"] = str(out_dir / "latents.pt")
        (out_dir / "prompt.txt").write_text(prompt, encoding="utf-8")
        (out_dir / "clip_job.json").write_text(
            json.dumps({k: v for k, v in job.items() if k != "shot"}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        jobs.append(job)
    return jobs, out_root


def run_driver(args) -> int:
    from h3_batch import log as batch_log, wait_for_memory

    batch_log("persistent_prepare", spec_path=args.spec_json or "", out_root=str(args.out_root or ""))
    jobs, out_root = prepare_jobs(args)
    if args.clips and args.spec_json:
        want = [c.strip() for c in args.clips.split(",") if c.strip()]
        jobs = [j for j in jobs if j["id"] in want] if any(j["id"] in want for j in jobs) else jobs
    work = out_root / "_persistent_work"
    work.mkdir(parents=True, exist_ok=True)
    work_json = work / "resolved_jobs.json"
    work_json.write_text(json.dumps({"jobs": jobs}, ensure_ascii=False, indent=2), encoding="utf-8")

    active = [j for j in jobs if not j.get("done")]
    batch_log(
        "persistent_plan",
        total=len(jobs),
        done=sum(1 for j in jobs if j.get("done")),
        active=len(active),
        clips=[
            {
                "id": j["id"],
                "steps": j["steps"],
                "pin": j["pin"],
                "needs_lipsync": bool(j.get("needs_lipsync")),
                "dialogue_mode": j.get("dialogue_mode") or "",
                "audio_ref": j.get("audio_ref_path") or "",
                "drive_audio_rms": j.get("drive_audio_rms"),
                "frames": j["num_frames"],
            }
            for j in active
        ],
    )
    if not active:
        batch_log("persistent_nothing_to_do")
        return 0

    chunk_n = int(getattr(args, "interleave_chunk", 0) or 0)
    # 任务列表：(phase, 该阶段处理的 job 子集, work json, 阶段日志, 阶段标签)
    tasks: list[tuple[str, list[dict], Path, Path, str]] = [
        ("encode", active, work_json, work / "phase_encode.log", "encode"),
    ]
    if not args.encode_only:
        if chunk_n > 0:
            # 分块交错：encode 全部完成后，每 chunk 先 denoise 再立刻 decode，mp4 逐块落盘。
            # 代价：每个 chunk 重载一次 DiT(~77s)+VAE(~5s)，chunk 越大开销占比越低。
            for ci, start in enumerate(range(0, len(active), chunk_n), 1):
                chunk = active[start:start + chunk_n]
                cw = work / f"resolved_jobs_chunk{ci:02d}.json"
                cw.write_text(json.dumps({"jobs": chunk}, ensure_ascii=False, indent=2), encoding="utf-8")
                tasks.append(("denoise", chunk, cw, work / "phase_denoise.log", f"denoise@chunk{ci}"))
                tasks.append(("decode", chunk, cw, work / "phase_decode.log", f"decode@chunk{ci}"))
        else:
            tasks.append(("denoise", active, work_json, work / "phase_denoise.log", "denoise"))
            tasks.append(("decode", active, work_json, work / "phase_decode.log", "decode"))

    # 整个 batch（encode→denoise→decode）持有全局 GPU 锁：阶段切换空档也不给 ReActor/ComfyUI 插队，
    # 批次全部结束才释放；子阶段进程通过 AI_VIDEO_H3_LOCK_PARENT=1 沿用父进程的锁。
    _GPU_LEASE_PARENT = None
    try:
        from app.video.comfy_control import prepare_comfy_for_h3
        from app.video.gpu_lock import acquire_gpu

        start_wait = time.time()
        lease = acquire_gpu(
            "h3:batch",
            reason="H3 resident batch",
            poll_sec=2.0,
            extra={"h3_stage": "batch"},
        )
        _GPU_LEASE_PARENT = lease
        batch_log(
            "gpu_lock_acquired",
            holder="h3:batch",
            waited_sec=round(time.time() - start_wait, 1),
            comfy=prepare_comfy_for_h3(),
        )
    except Exception as exc:
        _GPU_LEASE_PARENT = None
        batch_log("gpu_lock_error", error=f"{type(exc).__name__}: {str(exc)[:200]}")

    phase_rc: dict[str, int] = {}
    for phase, task_jobs, task_work, phase_log, label in tasks:
        pending = []
        for j in task_jobs:
            if phase == "encode" and Path(j["embeds"]).is_file() and not args.force_encode:
                continue
            if phase == "denoise" and (
                (Path(j["latents"]).is_file() and not args.force_denoise)
                or (Path(j["mp4"]).is_file() and not args.force_denoise)
            ):
                continue
            if phase == "decode" and Path(j["mp4"]).is_file() and not args.force_decode:
                continue
            pending.append(j["id"])
        if not pending:
            batch_log("persistent_phase_skip", stage=label, reason="no_pending")
            continue
        if args.no_mem_gate:
            gate = {"skipped": True}
        else:
            gate = wait_for_memory(min_avail_mb=32000.0, min_swap_free_mb=10000.0)
        if phase == "encode":
            try:
                from h3_batch import _drop_page_cache

                _drop_page_cache()
            except Exception:
                pass
        batch_log("persistent_phase_start", stage=label, pending=pending, mem_gate=gate)
        cmd = [
            str(args.python or TORCH_PY_DEFAULT),
            str(Path(__file__).resolve()),
            "--phase", phase,
            "--work", str(task_work),
            "--phase-log", str(phase_log),
            "--model", str(args.model),
            "--gpu-blocks", str(args.gpu_blocks or 0),
        ]
        if args.force_encode:
            cmd.append("--force")
        t0 = time.time()
        rc = 99
        attempts = 2 if phase == "encode" else 1
        for attempt in range(attempts):
            with phase_log.open("a", encoding="utf-8") as fh:
                fh.write(f"\n===== phase {label} attempt {attempt + 1} @ {time.strftime('%F %T')} =====\n")
                fh.flush()
                try:
                    phase_env = dict(os.environ)
                    phase_env.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
                    if _GPU_LEASE_PARENT is not None:
                        phase_env["AI_VIDEO_H3_LOCK_PARENT"] = "1"
                    if phase == "encode":
                        # 长 prompt（走位镜头 ~3.8k 字）在 40GiB 文本编码器预算下会 OOM，
                        # 留 ~13GiB 给长序列激活/KV。
                        phase_env.setdefault("H3_ENCODE_GPU_GIB", "34")
                        phase_env.setdefault("H3_ENCODE_CPU_GIB", "32")
                    p = subprocess.run(cmd, stdout=fh, stderr=subprocess.STDOUT, cwd=str(ROOT), env=phase_env)
                    rc = p.returncode
                except Exception as exc:
                    fh.write(f"phase spawn failed: {type(exc).__name__}: {exc}\n")
                    rc = 99
            if rc == 0:
                break
            # 阶段进程被 OOM 杀掉（rc=-9/137）且还没产出：等内存回落后重试一次
            if attempt + 1 < attempts:
                wait_for_memory(min_avail_mb=44000.0, min_swap_free_mb=12000.0, timeout_s=600.0)
                batch_log("persistent_phase_retry", stage=label, rc=rc, attempt=attempt + 1)
        phase_rc[label] = rc
        batch_log("persistent_phase_done", stage=label, rc=rc, sec=round(time.time() - t0, 1))
        try:
            os.sync()
        except Exception:
            pass

    # 汇总
    results = []
    for j in jobs:
        mp4 = Path(j["mp4"])
        ok = mp4.is_file() and mp4.stat().st_size > 1000
        results.append(
            {
                "clip": j["id"],
                "ok": ok,
                "skipped_before": bool(j.get("done")),
                "path": str(mp4) if ok else "",
                "embeds": Path(j["embeds"]).is_file(),
                "latents": Path(j["latents"]).is_file(),
                "steps": j["steps"],
            }
        )
    summary = {
        "ok": all(r["ok"] for r in results),
        "total": len(results),
        "done": sum(1 for r in results if r["ok"]),
        "failed": [r for r in results if not r["ok"]],
        "phase_rc": phase_rc,
        "results": results,
    }
    (out_root / "summary_persistent.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    batch_log("persistent_done", done=summary["done"], total=summary["total"], phase_rc=phase_rc)
    try:
        if _GPU_LEASE_PARENT is not None:
            _GPU_LEASE_PARENT.release()
            batch_log("gpu_lock_released", holder="h3:batch")
    except Exception:
        pass
    return 0 if summary["ok"] else 1


# ───────────────────────────── Phase 1: encode ─────────────────────────────

def phase_encode(work: dict, args) -> int:
    os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
    import gc

    import torch
    from diffusers import ModularPipeline
    from diffusers.modular_pipelines.minimax_h3 import MiniMaxH3AudioReference, MiniMaxH3ImageReference

    jobs = work["jobs"]
    pending = []
    for j in jobs:
        emb = Path(j["embeds"])
        if emb.is_file() and emb.stat().st_size > 1000 and not args.force:
            continue
        if Path(j["mp4"]).is_file() and not args.force:
            continue
        pending.append(j)
    if not pending:
        json_log("encode_nothing_to_do")
        return 0

    cache_dir = Path(args.work).parent / "_embeds_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    # 同批同 prompt+首帧 直接复用（4 步 vs 8 步对比只编码一次）
    pre_ok = set()
    for j in pending:
        ck = cache_dir / f"{j['cache_key']}.pt"
        if ck.is_file() and ck.stat().st_size > 1000 and not args.force:
            shutil.copyfile(ck, j["embeds"])
            pre_ok.add(j["id"])
            json_log("encode_cache_hit", clip=j["id"], key=j["cache_key"])
    pending = [j for j in pending if j["id"] not in pre_ok]
    if not pending:
        json_log("encode_all_cached")
        return 0
    _enter_gpu_phase("encode")

    t0 = time.time()

    def log(phase, **kw):
        kw.setdefault("sec", round(time.time() - t0, 1))
        json_log(phase, **kw)

    # 不挂 ComponentsManager：它会在每轮结束后把组件搬回 CPU，导致循环第二条时
    # 文本编码器/embed 设备不一致（index_select cpu vs cuda）。这里手动编排设备。
    pipe = ModularPipeline.from_pretrained(args.model, workflow="ref2va")
    # 63G 的 Qwen3-VL 文本编码器不能整块加载到 47G 主机内存（会吃满 21G swap 并拖死整机）。
    # 这里用 accelerate device_map 把前 ~40G 层常驻 4090 显存、剩余 ~23G 层留 CPU 内存，
    # 前向时 hidden states 只在 GPU/CPU 之间跨一次边界；主机内存峰值 <30G，不再触发 OOM/重启。
    pipe.load_components(names=["tokenizer", "processor"])
    from transformers import Qwen3VLForConditionalGeneration

    te_dir = Path(args.model) / "text_encoder"
    if not te_dir.exists():
        te_dir = Path(args.model)
    gpu_gib = float(os.environ.get("H3_ENCODE_GPU_GIB", "40"))
    cpu_gib = float(os.environ.get("H3_ENCODE_CPU_GIB", "26"))
    te = None
    try:
        te = Qwen3VLForConditionalGeneration.from_pretrained(
            str(te_dir),
            dtype=torch.bfloat16,
            device_map="auto",
            max_memory={0: f"{int(gpu_gib)}GiB", "cpu": f"{int(cpu_gib)}GiB"},
            low_cpu_mem_usage=True,
        )
    except TypeError:
        te = Qwen3VLForConditionalGeneration.from_pretrained(
            str(te_dir),
            torch_dtype=torch.bfloat16,
            device_map="auto",
            max_memory={0: f"{int(gpu_gib)}GiB", "cpu": f"{int(cpu_gib)}GiB"},
            low_cpu_mem_usage=True,
        )
    if te is None:
        raise RuntimeError("text_encoder missing")
    pipe.update_components(text_encoder=te)
    pinned = []
    # 文本编码器由 accelerate device_map 调度，强制执行设备为 CUDA，避免输入张量落在 CPU
    from diffusers.modular_pipelines.modular_pipeline import ModularPipeline as _MP

    _MP._execution_device = property(lambda self: torch.device("cuda"))
    try:
        _devs = {}
        for _n, _p in te.named_parameters():
            _d = str(_p.device)
            _devs[_d] = _devs.get(_d, 0) + 1
    except Exception:
        _devs = {}
    log("encode_model_ready", pinned=len(pinned), pending=len(pending), device_map=_devs, gpu_gib=gpu_gib, cpu_gib=cpu_gib)

    import diffusers.modular_pipelines.minimax_h3.encoders as enc

    # 兜底：无论 pipeline 的 _execution_device 推断成什么，文本编码总在 cuda 上跑
    # （首条成功后第二条曾把 device 回落成 cpu，导致 embed_tokens cuda vs input_ids cpu）
    _orig_gq = enc.get_qwen3vl_prompt_embeds

    def _gq_cuda(text_encoder, processor, token_ids, vision_inputs=None, text_encoder_layer=50, device=None, dtype=None):
        return _orig_gq(
            text_encoder,
            processor,
            token_ids,
            vision_inputs,
            text_encoder_layer=text_encoder_layer,
            device=torch.device("cuda"),
            dtype=dtype,
        )

    enc.get_qwen3vl_prompt_embeds = _gq_cuda

    orig_call = enc.MiniMaxH3Ref2VATextEncoderStep.__call__
    holder: dict = {"out": None}

    class _Encoded(Exception):
        pass

    def save_call(self, components, state):
        components, state = orig_call(self, components, state)
        emb = state.get("prompt_embeds").detach().cpu()
        tags = state.get("text_token_tags").detach().cpu()
        torch.save({"prompt_embeds": emb, "text_token_tags": tags}, holder["out"])
        holder["shape"] = list(emb.shape)
        raise _Encoded()

    enc.MiniMaxH3Ref2VATextEncoderStep.__call__ = save_call

    ok_ids = []
    fail_ids = []
    for idx, j in enumerate(pending, 1):
        out_dir = Path(j["out_dir"])
        emb_path = Path(j["embeds"])
        tmp_path = emb_path.with_name("prompt_embeds.tmp.pt")
        ts = time.time()
        try:
            holder["out"] = str(tmp_path)
            if not Path(j["storyboard"]).is_file() or not Path(j["fitted"]).is_file():
                raise RuntimeError("missing_storyboard_or_fitted_audio")
            audio_ref = _audio_ref_for_job(j, log=log)
            refs = [
                MiniMaxH3ImageReference.from_file(j["storyboard"]),
                MiniMaxH3AudioReference.from_file(str(audio_ref)),
            ]
            gen = torch.Generator(device="cpu").manual_seed(int(j["seed"]))
            log("clip_encode_start", clip=j["id"], n=f"{idx}/{len(pending)}")
            try:
                pipe(
                    prompt=j["prompt"],
                    references=refs,
                    height=int(j["height"]),
                    width=int(j["width"]),
                    num_frames=int(j["num_frames"]),
                    num_inference_steps=int(j["steps"]),
                    generator=gen,
                    output_type="np",
                    output=["videos", "audio", "sampling_rate"],
                )
                if not tmp_path.is_file():
                    raise RuntimeError("text_encoder_step_not_reached")
            except _Encoded:
                pass
            if not tmp_path.is_file() or tmp_path.stat().st_size < 1000:
                raise RuntimeError("prompt_embeds_not_saved")
            os.replace(tmp_path, emb_path)
            ck = cache_dir / f"{j['cache_key']}.pt"
            try:
                shutil.copyfile(emb_path, ck)
            except Exception:
                pass
            meta = {
                "clip": j["id"],
                "ok": True,
                "shape": holder.get("shape"),
                "sec": round(time.time() - ts, 1),
                "prompt_key": j["cache_key"],
                "needs_lipsync": bool(j.get("needs_lipsync")),
                "pin": bool(j.get("pin")),
                "audio_ref_path": str(j.get("audio_ref_path") or ""),
                "drive_audio_rms": j.get("drive_audio_rms"),
            }
            (out_dir / "encode_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            log("clip_encode_done", **meta)
            ok_ids.append(j["id"])
            _clip_log(out_dir, f"[persistent encode] ok sec={meta['sec']} shape={meta['shape']}")
        except Exception as exc:
            tmp_path.unlink(missing_ok=True)
            err = f"{type(exc).__name__}: {exc}"[:400]
            fail_ids.append(j["id"])
            log("clip_encode_failed", clip=j["id"], err=err)
            (out_dir / "encode_error.json").write_text(
                json.dumps({"clip": j["id"], "ok": False, "error": err}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            _clip_log(out_dir, f"[persistent encode] FAILED {err}")
        finally:
            try:
                refs = None
                gen = None
                gc.collect()
                torch.cuda.empty_cache()
            except Exception:
                pass
    del pipe
    gc.collect()
    torch.cuda.empty_cache()
    log("encode_phase_done", ok=len(ok_ids), failed=len(fail_ids), ok_ids=ok_ids, fail_ids=fail_ids)
    return 0 if not fail_ids else 1


# ───────────────────────────── Phase 2: denoise ─────────────────────────────

def phase_denoise(work: dict, args) -> int:
    os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
    import gc

    import torch
    from diffusers import ModularPipeline
    from diffusers.modular_pipelines.minimax_h3 import MiniMaxH3AudioReference, MiniMaxH3ImageReference
    from diffusers.modular_pipelines.modular_pipeline import ModularPipeline as _MP
    from diffusers.modular_pipelines.minimax_h3 import decoders as dec
    from diffusers.modular_pipelines.minimax_h3 import denoise as dn
    from diffusers.modular_pipelines.minimax_h3 import encoders as enc

    from app.video.h3_pin import AudioPinner
    from app.video.h3_turbo_lora import LORA_SOURCE, merge_turbo_lora

    jobs = work["jobs"]
    pending = []
    for j in jobs:
        if Path(j["mp4"]).is_file() and not args.force:
            continue
        if Path(j["latents"]).is_file() and Path(j["latents"]).stat().st_size > 1000 and not args.force:
            continue
        if not Path(j["embeds"]).is_file():
            continue
        pending.append(j)
    if not pending:
        json_log("denoise_nothing_to_do")
        return 0
    _enter_gpu_phase("denoise")

    t0 = time.time()
    step_times: list[float] = []

    def log(phase, **kw):
        kw.setdefault("sec", round(time.time() - t0, 1))
        json_log(phase, **kw)

    gpu_blocks = min(DEFAULT_GPU_BLOCKS, int(args.gpu_blocks or pending[0].get("gpu_blocks") or DEFAULT_GPU_BLOCKS))
    gpu_blocks = fit_gpu_blocks_to_device(gpu_blocks)
    if gpu_blocks != int(args.gpu_blocks or 0):
        json_log("gpu_blocks_fitted_to_device", requested=int(args.gpu_blocks or 0), fitted=gpu_blocks)

    from h3_batch import wait_for_memory

    gate = wait_for_memory() if not args.no_mem_gate else {"skipped": True}
    log("denoise_start", jobs=[j["id"] for j in pending], gpu_blocks=gpu_blocks, mem_gate=gate)

    pipe = ModularPipeline.from_pretrained(args.model, workflow="ref2va")
    pipe.load_components(names=["vae", "audio_vae", "scheduler", "audio_scheduler"], dtype=torch.bfloat16)
    # 62G DiT 不能先整块加载进 47G 主机内存（会吃满 swap 拖死整机）。
    # 用 device_map 直接分布式加载：前 n_gpu 块 + 非块模块落 cuda，尾部块直接落 CPU 内存（~31G），
    # 加载阶段不经过整模型 CPU 副本；随后移除 accelerate hooks，沿用本文件自带的
    # pre_hook/post_hook 把 CPU 块逐块搬上卡计算再搬回。
    from diffusers import MiniMaxH3Transformer3DModel
    from accelerate import init_empty_weights
    from accelerate.utils import set_module_tensor_to_device
    from safetensors import safe_open

    tr_dir = Path(args.model) / "transformer_ref"
    cfg = MiniMaxH3Transformer3DModel.load_config(str(tr_dir))
    with init_empty_weights():
        tr = MiniMaxH3Transformer3DModel.from_config(cfg)
    n_blocks = len(tr.transformer_blocks)
    n_gpu = max(0, min(gpu_blocks, n_blocks))
    idx_path = tr_dir / "diffusion_pytorch_model.safetensors.index.json"
    weight_map = json.loads(idx_path.read_text(encoding="utf-8"))["weight_map"]
    shards = sorted(set(weight_map.values()))
    loaded_dev: dict[str, int] = {}
    for shard in shards:
        with safe_open(str(tr_dir / shard), framework="pt", device="cpu") as fh:
            for key in fh.keys():
                parts = key.split(".")
                if len(parts) > 2 and parts[0] == "transformer_blocks" and parts[1].isdigit():
                    dev = "cuda" if int(parts[1]) < n_gpu else "cpu"
                else:
                    dev = "cuda"
                tensor = fh.get_tensor(key)
                set_module_tensor_to_device(tr, key, dev, value=tensor, dtype=torch.bfloat16)
                loaded_dev[dev] = loaded_dev.get(dev, 0) + 1
                del tensor
    tr.eval()
    pipe.update_components(transformer_ref=tr)
    log("components_loaded", n_blocks=n_blocks, n_gpu=n_gpu, n_cpu=n_blocks - n_gpu, **loaded_dev)
    if not args.no_lora:
        lora_path = str(args.lora or LORA_SOURCE)
        try:
            stats = merge_turbo_lora(tr, lora_path, strength=float(args.lora_strength), log=log)
            log("lora_summary", **{k: v for k, v in stats.items() if k != "skipped"})
        except Exception as exc:
            log("lora_error", err=f"{type(exc).__name__}: {exc}"[:300])

    for name in ("vae", "audio_vae"):
        getattr(pipe, name).to("cpu")
        log("moved_cpu", name=name)

    log("transformer_layout", n_blocks=n_blocks, n_gpu=n_gpu, n_cpu=n_blocks - n_gpu)
    for name, child in tr.named_children():
        if name == "transformer_blocks":
            continue
        child.to("cuda")
    if hasattr(tr, "rope") and hasattr(tr.rope, "inv_freq"):
        tr.rope.inv_freq.data = tr.rope.inv_freq.data.to("cuda")
    for i, block in enumerate(tr.transformer_blocks):
        block.to("cuda" if i < n_gpu else "cpu")
    log("blocks_placed", gpu=n_gpu, cpu=n_blocks - n_gpu)

    def pre_hook(module, inputs):
        module._h3_was_cpu = next(module.parameters()).device.type == "cpu"
        if module._h3_was_cpu:
            module.to("cuda", non_blocking=False)

    def post_hook(module, inputs, output):
        if getattr(module, "_h3_was_cpu", False):
            module.to("cpu", non_blocking=False)

    for i in range(n_gpu, n_blocks):
        tr.transformer_blocks[i].register_forward_pre_hook(pre_hook)
        tr.transformer_blocks[i].register_forward_hook(post_hook)

    _MP._execution_device = property(lambda self: torch.device("cuda"))
    log("forced_execution_device")

    def _to_cuda(x):
        if torch.is_tensor(x) and x.device.type != "cuda":
            return x.to("cuda")
        return x

    def tr_pre_hook(module, args_kw, kwargs):
        args_kw = tuple(_to_cuda(x) for x in args_kw)
        kwargs = {k: _to_cuda(v) for k, v in kwargs.items()}
        return args_kw, kwargs

    tr.register_forward_pre_hook(tr_pre_hook, with_kwargs=True)

    # VAE 编码参考图/参考音频时临时上卡（与单条脚本同一套 spill 逻辑）；不装 decode 钩子
    def with_vae_on_cuda(vae_mod, fn, *a, **k):
        was_cpu = next(vae_mod.parameters()).device.type == "cpu"
        if was_cpu:
            free_gi = (torch.cuda.get_device_properties(0).total_memory - torch.cuda.memory_reserved()) / 1024**3
            log("vae_onload_attempt", free_gi=round(float(free_gi), 2), name=type(vae_mod).__name__)
            spilled = []
            if free_gi < 12:
                spill = min(8, n_gpu)
                for i in range(n_gpu - spill, n_gpu):
                    dev_before = next(tr.transformer_blocks[i].parameters()).device.type
                    if dev_before == "cpu":
                        continue
                    tr.transformer_blocks[i].to("cpu")
                    spilled.append(i)
                torch.cuda.empty_cache()
                log("spilled_blocks_for_vae", spill=len(spilled))
            vae_mod.to("cuda")
            log("vae_temp_cuda", name=type(vae_mod).__name__)
        else:
            spilled = []
        try:
            return fn(*a, **k)
        finally:
            if was_cpu:
                vae_mod.to("cpu")
                torch.cuda.empty_cache()
                for i in spilled:
                    if next(tr.transformer_blocks[i].parameters()).device.type == "cpu":
                        tr.transformer_blocks[i].to("cuda")
                log("vae_back_cpu", name=type(vae_mod).__name__)

    for attr in ("encode",):
        if hasattr(pipe.vae, attr):
            orig = getattr(pipe.vae, attr)
            setattr(pipe.vae, attr, lambda *a, _o=orig, **k: with_vae_on_cuda(pipe.vae, _o, *a, **k))
        if hasattr(pipe.audio_vae, attr):
            orig = getattr(pipe.audio_vae, attr)
            setattr(pipe.audio_vae, attr, lambda *a, _o=orig, **k: with_vae_on_cuda(pipe.audio_vae, _o, *a, **k))

    holder: dict = {"embeds": None, "pinner": None, "latents": None, "audio_latents": None, "step_t": None}

    def reuse_call(self, components, state):
        saved = torch.load(holder["embeds"], map_location="cpu", weights_only=False)
        state.set("prompt_embeds", saved["prompt_embeds"])
        state.set("text_token_tags", saved["text_token_tags"])
        return components, state

    enc.MiniMaxH3Ref2VATextEncoderStep.__call__ = reuse_call

    def save_video_decode(self, components, state):
        bs = self.get_block_state(state)
        holder["latents"] = bs.latents.detach().to("cpu", copy=True)
        bs.videos = None
        self.set_block_state(state, bs)
        return components, state

    def save_audio_decode(self, components, state):
        bs = self.get_block_state(state)
        holder["audio_latents"] = bs.audio_latents.detach().to("cpu", copy=True)
        bs.audio = None
        bs.sampling_rate = 32000
        self.set_block_state(state, bs)
        return components, state

    dec.MiniMaxH3VideoDecodeStep.__call__ = save_video_decode
    dec.MiniMaxH3AudioDecodeStep.__call__ = save_audio_decode

    orig_loop = dn.MiniMaxH3Ref2VALoopDenoiser.__call__

    def patched_loop(self, components, block_state, i, t):
        pinner = holder.get("pinner")
        if pinner is not None:
            pinner(components, block_state)
        ts = time.time()
        out = orig_loop(self, components, block_state, i, t)
        step_times.append(time.time() - ts)
        return out

    dn.MiniMaxH3Ref2VALoopDenoiser.__call__ = patched_loop
    log("hooks_installed", lora=not args.no_lora)

    ok_ids: list[str] = []
    fail_ids: list[str] = []
    for idx, j in enumerate(pending, 1):
        out_dir = Path(j["out_dir"])
        lat_path = Path(j["latents"])
        tmp_path = lat_path.with_name("latents.tmp.pt")
        step_times.clear()
        holder.update({"embeds": j["embeds"], "latents": None, "audio_latents": None, "step_t": None})
        pinner = None
        ts = time.time()
        try:
            if not Path(j["storyboard"]).is_file() or not Path(j["fitted"]).is_file():
                raise RuntimeError("missing_storyboard_or_fitted_audio")
            audio_ref = _audio_ref_for_job(j, log=log)
            if j.get("pin"):
                pinner = AudioPinner(j["fitted"], log=log)
                holder["pinner"] = pinner
            else:
                holder["pinner"] = None
            log(
                "clip_denoise_start",
                clip=j["id"],
                n=f"{idx}/{len(pending)}",
                steps=j["steps"],
                pin=bool(j.get("pin")),
                needs_lipsync=bool(j.get("needs_lipsync")),
                audio_ref_path=str(audio_ref),
            )
            refs = [
                MiniMaxH3ImageReference.from_file(j["storyboard"]),
                MiniMaxH3AudioReference.from_file(str(audio_ref)),
            ]
            gen = torch.Generator(device="cpu").manual_seed(int(j["seed"]))
            result = pipe(
                prompt=j["prompt"],
                references=refs,
                height=int(j["height"]),
                width=int(j["width"]),
                num_frames=int(j["num_frames"]),
                num_inference_steps=int(j["steps"]),
                generator=gen,
                output_type="np",
                output=["videos", "audio", "sampling_rate"],
            )
            if holder.get("latents") is None or holder.get("audio_latents") is None:
                raise RuntimeError("no_latents_captured")
            torch.save(
                {
                    "latents": holder["latents"],
                    "audio_latents": holder["audio_latents"],
                    "steps": int(j["steps"]),
                    "num_frames": int(j["num_frames"]),
                    "width": int(j["width"]),
                    "height": int(j["height"]),
                },
                tmp_path,
            )
            os.replace(tmp_path, lat_path)
            step_sec = round(sum(step_times) / len(step_times), 2) if step_times else None
            meta = {
                "clip": j["id"],
                "ok": True,
                "sec": round(time.time() - ts, 1),
                "steps": int(j["steps"]),
                "gpu_blocks": n_gpu,
                "step_times": [round(x, 2) for x in step_times],
                "step_sec_mean": step_sec,
                "pin_applied": getattr(pinner, "applied", None) if pinner else None,
                "pin_error": getattr(pinner, "error", None) if pinner else None,
                "out": str(lat_path),
            }
            (out_dir / "denoise_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            log("clip_denoise_done", **meta)
            _clip_log(out_dir, f"[persistent denoise] ok sec={meta['sec']} step_mean={step_sec} pin={meta['pin_applied']}")
            ok_ids.append(j["id"])
        except Exception as exc:
            tmp_path.unlink(missing_ok=True)
            err = f"{type(exc).__name__}: {exc}"[:500]
            fail_ids.append(j["id"])
            log("clip_denoise_failed", clip=j["id"], err=err)
            traceback.print_exc()
            (out_dir / "denoise_error.json").write_text(
                json.dumps({"clip": j["id"], "ok": False, "error": err}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            _clip_log(out_dir, f"[persistent denoise] FAILED {err}")
        finally:
            holder["pinner"] = None
            try:
                refs = None
                gen = None
                result = None
                # OOM 恢复：确保 CPU 尾部的块没有被留在 GPU 上
                for k in range(n_gpu, n_blocks):
                    blk = tr.transformer_blocks[k]
                    if next(blk.parameters()).device.type != "cpu":
                        blk.to("cpu")
                for name in ("vae", "audio_vae"):
                    mod = getattr(pipe, name)
                    if next(mod.parameters()).device.type != "cpu":
                        mod.to("cpu")
                gc.collect()
                torch.cuda.empty_cache()
            except Exception:
                pass
    del pipe
    gc.collect()
    torch.cuda.empty_cache()
    log("denoise_phase_done", ok=len(ok_ids), failed=len(fail_ids), ok_ids=ok_ids, fail_ids=fail_ids)
    return 0 if not fail_ids else 1


# ───────────────────────────── Phase 3: decode ─────────────────────────────

def _env_series_from_file(path: Path, sr: int = 16000, hop_s: float = 0.05) -> "np.ndarray":
    """用 ffmpeg 把任意音频/视频音轨解成单声道 16k，返回 50ms 窗 RMS 包络。"""
    import subprocess as _sp

    import numpy as np

    raw = _sp.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"],
        capture_output=True,
        check=True,
    ).stdout
    x = np.frombuffer(raw, dtype=np.float32)
    hop = max(1, int(sr * hop_s))
    n = len(x) // hop
    if n <= 0:
        return np.zeros(0, dtype=np.float64)
    x = x[: n * hop].reshape(n, hop)
    return np.sqrt((x.astype(np.float64) ** 2).mean(axis=1))


def _env_corr(a, b) -> float:
    import numpy as np

    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    n = min(len(a), len(b))
    if n < 4:
        return float("nan")
    a, b = a[:n], b[:n]
    if a.std() < 1e-9 or b.std() < 1e-9:
        return float("nan")
    return float(np.corrcoef(a, b)[0, 1])


def _wav_rms(path: Path) -> float:
    import numpy as np

    env = _env_series_from_file(path)
    return float(env.mean()) if len(env) else 0.0


def _mux_audio(video_mp4: Path, audio_path: Path, out_mp4: Path) -> None:
    import subprocess as _sp

    _sp.check_call(
        [
            "ffmpeg", "-y", "-v", "error", "-i", str(video_mp4), "-i", str(audio_path),
            "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
            "-shortest", str(out_mp4),
        ]
    )


def phase_decode(work: dict, args) -> int:
    os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
    import gc

    import numpy as np
    import torch
    from diffusers import ModularPipeline
    from diffusers.utils.export_utils import encode_video
    from diffusers.video_processor import VideoProcessor

    from h3_batch import wait_for_memory

    jobs = work["jobs"]
    pending = []
    for j in jobs:
        if Path(j["mp4"]).is_file() and not args.force:
            continue
        if not Path(j["latents"]).is_file():
            continue
        pending.append(j)
    if not pending:
        json_log("decode_nothing_to_do")
        return 0
    _enter_gpu_phase("decode")

    t0 = time.time()

    def log(phase, **kw):
        kw.setdefault("sec", round(time.time() - t0, 1))
        json_log(phase, **kw)

    gate = wait_for_memory() if not args.no_mem_gate else {"skipped": True}
    log("decode_start", jobs=[j["id"] for j in pending], mem_gate=gate)
    # 最后一公里防 OOM：decode 在独立子进程里只加载 VAE/audio_vae（不加载 DiT），
    # 加载前清空显存缓存；VAE 开启 tiling/slicing 分块解码；只把当前镜 latents 搬上显卡。
    gc.collect()
    torch.cuda.empty_cache()
    pipe = ModularPipeline.from_pretrained(args.model, workflow="ref2va")
    pipe.load_components(names=["vae", "audio_vae"], dtype=torch.bfloat16)
    vae = pipe.vae
    audio_vae = pipe.audio_vae
    vae.to("cuda")
    # 默认不开启 spatial tiling：VAE 自带按 token chunk 的分块解码（_decode_clip），
    # 独立 decode 进程里 DiT 已释放、显存充足（~70GB 空闲），tiling 会把 1344x768 拆成
    # 十几个 tile 导致单镜从 ~23s 变慢到 ~55-85s。只有在 OOM 时才自动开 tiling 重试。
    tiled = False
    if getattr(args, "vae_tiling", False) and hasattr(vae, "enable_tiling"):
        try:
            vae.enable_tiling()
            tiled = True
        except Exception:
            pass
    audio_vae.to("cuda")
    vp = VideoProcessor(vae_scale_factor=16, do_normalize=False)
    pixel_mean = torch.tensor((0.485, 0.456, 0.406), device="cuda").view(1, -1, 1, 1, 1)
    pixel_std = torch.tensor((0.229, 0.224, 0.225), device="cuda").view(1, -1, 1, 1, 1)
    loaded_components = sorted(str(k) for k in (getattr(pipe, "components", {}) or {}).keys())
    log(
        "decode_model_ready",
        vae_tiled=tiled,
        components_loaded=loaded_components,
        free_gib=round(float(torch.cuda.mem_get_info()[0]) / 1024**3, 2),
    )

    def _decode_latents(latents_c, audio_latents_c):
        with torch.no_grad():
            lmean = torch.tensor(vae.config.latents_mean, device="cuda").view(1, -1, 1, 1, 1)
            lstd = torch.tensor(vae.config.latents_std, device="cuda").view(1, -1, 1, 1, 1)
            video_ = vae.decode(latents_c * lstd + lmean, return_dict=False)[0]
            video_ = (video_.float() * pixel_std + pixel_mean).clamp(0, 1)
            videos_ = vp.postprocess_video(video_, output_type="np")
            video_out_ = videos_[0]

            amean = torch.tensor(audio_vae.config.latents_mean, device="cuda").view(1, -1, 1)
            astd = torch.tensor(audio_vae.config.latents_std, device="cuda").view(1, -1, 1)
            audio_ = audio_vae.decode(audio_latents_c * astd + amean, return_dict=False)[0]
            audio_ = audio_.float().permute(1, 0, 2)[0].cpu()
        return video_, videos_, video_out_, audio_

    ok_ids, fail_ids = [], []
    for idx, j in enumerate(pending, 1):
        out_dir = Path(j["out_dir"])
        out_mp4 = Path(j["mp4"])
        ts = time.time()
        try:
            log("clip_decode_start", clip=j["id"], n=f"{idx}/{len(pending)}")
            saved = torch.load(j["latents"], map_location="cpu", weights_only=False)
            latents = saved["latents"].to("cuda", dtype=vae.dtype)
            audio_latents = saved["audio_latents"].to("cuda", dtype=audio_vae.dtype)
            try:
                video, videos, video_out, audio = _decode_latents(latents, audio_latents)
            except torch.cuda.OutOfMemoryError:
                if tiled or not hasattr(vae, "enable_tiling"):
                    raise
                # 最后一公里 OOM 兜底：清缓存 + 开 VAE spatial tiling 重试当前镜（只重试这一镜）
                gc.collect()
                torch.cuda.empty_cache()
                vae.enable_tiling()
                tiled = True
                log("vae_oom_retry_with_tiling", clip=j["id"])
                latents = latents.to("cuda", dtype=vae.dtype)
                audio_latents = audio_latents.to("cuda", dtype=audio_vae.dtype)
                video, videos, video_out, audio = _decode_latents(latents, audio_latents)
            sr = int(pipe.audio_sampling_rate)

            # —— 音轨硬规则 ——
            # 1) 有钉扎（pin=true）：成片使用 fitted.wav，并核对 H3 解码音轨与 fitted
            #    的包络相关性（验证钉扎确实咬合）。
            # 2) 无钉扎（pin=false / needs_lipsync=false，如 new_b）：H3 自生成音轨是
            #    幻觉输出，绝不进成片；丢弃后用 fitted.wav（画外音/环境音）或无音频时
            #    用等长静音轨。
            import wave as _wave
            import subprocess as _sp

            pin_flag = bool(j.get("pin"))
            fitted = Path(j.get("fitted") or (out_dir / "fitted.wav"))
            tmp_video = out_mp4.with_name(out_mp4.stem + ".video.tmp.mp4")
            # 只编码纯视频（audio=None），从根上保证 H3 音频不进入临时文件
            encode_video(video_out, fps=24, output_path=str(tmp_video), audio=None)

            h3_audio_env = None
            fitted_env = _env_series_from_file(fitted) if fitted.is_file() and fitted.stat().st_size > 44 else None
            if fitted_env is not None and len(fitted_env):
                # 把解码出的 H3 音轨瞬时写临时 wav 只为算包络（随后删除，绝不入片）
                h3_tmp_wav = out_dir / "_h3_audio_probe.wav"
                a = np.asarray(audio)
                if a.ndim == 2 and a.shape[0] <= 8:
                    a = a.T
                pcm = (np.clip(a, -1, 1) * 32767.0).astype(np.int16)
                if pcm.ndim == 1:
                    pcm = pcm[:, None]
                with _wave.open(str(h3_tmp_wav), "wb") as w:
                    w.setnchannels(pcm.shape[1])
                    w.setsampwidth(2)
                    w.setframerate(sr)
                    w.writeframes(pcm.tobytes())
                try:
                    h3_audio_env = _env_series_from_file(h3_tmp_wav)
                finally:
                    h3_tmp_wav.unlink(missing_ok=True)
            env_corr_h3 = _env_corr(h3_audio_env, fitted_env) if (h3_audio_env is not None and fitted_env is not None) else float("nan")

            if pin_flag:
                if not (fitted.is_file() and fitted.stat().st_size > 44):
                    raise RuntimeError("pinned_clip_missing_fitted_wav")
                final_audio = fitted
                audio_policy = "pinned_keep_fitted"
            else:
                if fitted.is_file() and fitted.stat().st_size > 44 and _wav_rms(fitted) > 1e-4:
                    final_audio = fitted
                    audio_policy = "unpinned_discard_h3_mux_fitted_voiceover"
                else:
                    final_audio = out_dir / "_silence_tmp.wav"
                    dur = max(0.1, len(video_out) / 24.0)
                    import subprocess as _sp

                    _sp.check_call(
                        [
                            "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                            "-i", f"anullsrc=r={sr}:cl=mono", "-t", f"{dur:.3f}", str(final_audio),
                        ]
                    )
                    audio_policy = "unpinned_discard_h3_mux_silence"

            # 无钉扎走位镜头可选混入环境音/BGM/音效（仍丢弃 H3 自生成音轨）
            extras = []
            if not pin_flag:
                for ex_key in ("ambient_audio", "bgm_audio", "sfx_audio"):
                    ex = str(j.get(ex_key) or "").strip()
                    if ex and Path(ex).is_file() and Path(ex) != fitted:
                        extras.append(Path(ex))
            if (not pin_flag) and extras and final_audio.is_file():
                mix_out = out_dir / "_mix_tmp.wav"
                dur_mix = max(0.1, len(video_out) / 24.0)
                cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(final_audio)]
                for ex in extras:
                    cmd += ["-i", str(ex)]
                n = 1 + len(extras)
                flt = f"[0:a]volume=1.0[a0];" + "".join(
                    f"[{i}:a]volume=0.35,apad[a{i}];" for i in range(1, n)
                ) + "".join(f"[a{i}]" for i in range(n)) + f"amix=inputs={n}:duration=first:normalize=0[out]"
                cmd += ["-filter_complex", flt, "-map", "[out]", "-t", f"{dur_mix:.3f}",
                        "-ar", str(sr), "-ac", "2", str(mix_out)]
                _sp.check_call(cmd)
                final_audio = mix_out
                audio_policy = audio_policy + "+extras_mixed"

            mux = out_mp4.with_name(out_mp4.stem + ".mux.tmp.mp4")
            _mux_audio(tmp_video, final_audio, mux)
            os.replace(mux, out_mp4)
            trimmed_to = None
            target_sec = float(j.get("target_sec") or 0)
            tail_fade = 0.0
            speech_end = _speech_end_for_job(j)
            actual_dur = len(video_out) / 24.0
            if (not pin_flag) and actual_dur > 0.2 and (target_sec > 0 or speech_end > 0):
                # 语音结尾后至少留 TAIL_PAD_SEC，短句收到 SHORT_TAIL_SEC；不超过生成总长
                want = plan_trim_seconds(target_sec, speech_end, actual_dur)
                if want + 0.05 < actual_dur:
                    fade = min(TAIL_FADE_SEC, max(0.02, want * 0.5))
                    tail_fade = round(fade, 3)
                    fade_start = max(0.0, want - fade)
                    trim_tmp = out_mp4.with_name(out_mp4.stem + ".trim.tmp.mp4")
                    _sp.check_call(
                        [
                            "ffmpeg", "-y", "-v", "error", "-i", str(out_mp4),
                            "-t", f"{want:.3f}",
                            "-vf", "unsharp=5:5:0.5:5:5:0.0",
                            "-af", f"afade=t=out:st={fade_start:.3f}:d={fade:.3f}",
                            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                            "-movflags", "+faststart", str(trim_tmp),
                        ]
                    )
                    os.replace(trim_tmp, out_mp4)
                    trimmed_to = want
            try:
                tmp_video.unlink(missing_ok=True)
                if not pin_flag and final_audio.name.startswith("_silence_tmp"):
                    final_audio.unlink(missing_ok=True)
                if not pin_flag and final_audio.name == "_mix_tmp.wav":
                    final_audio.unlink(missing_ok=True)
            except Exception:
                pass

            mux_env = _env_series_from_file(out_mp4)
            env_corr_mux = _env_corr(mux_env, fitted_env) if fitted_env is not None else float("nan")
            if pin_flag and not (isinstance(env_corr_h3, float) and env_corr_h3 != env_corr_h3) and env_corr_h3 < 0.85:
                log("pin_env_warning", clip=j["id"], env_corr_h3_vs_fitted=round(env_corr_h3, 4))
            # 硬质检：同屏对白成片音轨必须与 TTS 包络显著相关（H3 音轨已丢弃，成片=tTS 钉扎音）
            if pin_flag and isinstance(env_corr_mux, float) and env_corr_mux == env_corr_mux and env_corr_mux < 0.5:
                raise RuntimeError(f"pinned_mux_env_corr_low: {env_corr_mux:.3f} < 0.5 (TTS/成片包络不一致)")
            # 硬质检：旁白/无口型镜头必须已丢弃 H3 自生成音轨，成片音轨只能来自后期旁白或静音
            if (not pin_flag) and not str(audio_policy).startswith("unpinned_discard_h3_mux"):
                raise RuntimeError(f"offscreen_voiceover_must_discard_h3_audio: policy={audio_policy}")

            meta = {
                "clip": j["id"],
                "ok": True,
                "path": str(out_mp4),
                "sec": round(time.time() - ts, 1),
                "steps": int(j.get("steps") or saved.get("steps") or 8),
                "num_frames": int(saved.get("num_frames") or j.get("num_frames") or 124),
                "height": int(saved.get("height") or j.get("height") or 768),
                "width": int(saved.get("width") or j.get("width") or 1344),
                "has_audio": True,
                "sample_rate": sr,
                "pin": pin_flag,
                "audio_policy": audio_policy,
                "configured_audio_policy": str(j.get("audio_policy") or ""),
                "audio_source": str(fitted) if pin_flag else (str(final_audio) if "voiceover" in audio_policy else "silence"),
                "h3_audio_discarded": True,
                "env_corr_h3_vs_fitted": None if env_corr_h3 != env_corr_h3 else round(env_corr_h3, 4),
                "env_corr_mux_vs_fitted": None if env_corr_mux != env_corr_mux else round(env_corr_mux, 4),
                "target_sec": float(j.get("target_sec") or 0),
                "trimmed_to_sec": trimmed_to,
                "speech_end_sec": round(speech_end, 3),
                "tail_fade_sec": tail_fade,
                "tail_guard_ok": bool(
                    speech_end <= 0 or (trimmed_to is None) or trimmed_to >= speech_end + TAIL_PAD_SEC - 1e-3
                ),
                "audio_extras": [str(x) for x in extras],
            }
            (out_dir / "decode_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            (out_dir / "clip_h3.mp4.meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            try:
                (out_dir / "voice_stale.flag").unlink(missing_ok=True)
                (out_dir / "decode_error.json").unlink(missing_ok=True)
            except Exception:
                pass
            log("clip_decode_done", **meta)
            _clip_log(out_dir, f"[persistent decode] ok sec={meta['sec']} -> {out_mp4}")
            ok_ids.append(j["id"])
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"[:400]
            fail_ids.append(j["id"])
            log("clip_decode_failed", clip=j["id"], err=err)
            traceback.print_exc()
            (out_dir / "decode_error.json").write_text(
                json.dumps({"clip": j["id"], "ok": False, "error": err}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            _clip_log(out_dir, f"[persistent decode] FAILED {err}")
        finally:
            try:
                del saved, latents, audio_latents, video, videos, video_out, audio
            except Exception:
                pass
            gc.collect()
            torch.cuda.empty_cache()
    del pipe
    gc.collect()
    torch.cuda.empty_cache()
    log("decode_phase_done", ok=len(ok_ids), failed=len(fail_ids), ok_ids=ok_ids, fail_ids=fail_ids)
    return 0 if not fail_ids else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="H3 常驻批处理（encode/denoise/decode 各加载一次）")
    ap.add_argument("--phase", choices=["encode", "denoise", "decode"], default=None, help="内部阶段入口")
    ap.add_argument("--work", default="", help="phase 内部入参 resolved_jobs.json")

    ap.add_argument("--spec-json", default="")
    ap.add_argument("--clips", default="")
    ap.add_argument("--from", dest="lo", type=int, default=1)
    ap.add_argument("--to", dest="hi", type=int, default=20)
    ap.add_argument("--out-root", default=str(ROOT / "artifacts" / "h3-batch-E01"))
    ap.add_argument("--steps", type=int, default=None)
    ap.add_argument("--gpu-blocks", type=int, default=48)
    ap.add_argument("--width", type=int, default=1344)
    ap.add_argument("--height", type=int, default=768)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--no-pin", action="store_true")
    ap.add_argument("--retry-failed", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--force-encode", action="store_true")
    ap.add_argument("--force-denoise", action="store_true")
    ap.add_argument("--force-decode", action="store_true")
    ap.add_argument("--encode-only", action="store_true")
    ap.add_argument("--interleave-chunk", type=int, default=0, help=">0 时按该条数分块 denoise→decode 交错，mp4 逐块落盘")
    ap.add_argument("--no-mem-gate", action="store_true")
    ap.add_argument("--vae-tiling", action="store_true", help="强制开启 VAE spatial tiling（慢但省显存；默认仅在 OOM 时自动启用）")
    ap.add_argument("--model", default=MODEL_DEFAULT)
    ap.add_argument("--lora", default=None)
    ap.add_argument("--lora-strength", type=float, default=1.0)
    ap.add_argument("--no-lora", action="store_true")
    ap.add_argument("--python", default=TORCH_PY_DEFAULT)
    ap.add_argument("--phase-log", default="")
    args = ap.parse_args()
    if int(args.gpu_blocks or 0) > 50:
        raise SystemExit(f"gpu_blocks 封顶 50，收到 {args.gpu_blocks}")

    if args.phase:
        work = json.loads(Path(args.work).read_text(encoding="utf-8"))
        if args.phase == "encode":
            return phase_encode(work, args)
        if args.phase == "denoise":
            return phase_denoise(work, args)
        return phase_decode(work, args)

    return run_driver(args)


if __name__ == "__main__":
    raise SystemExit(main())

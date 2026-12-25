#!/usr/bin/env python3
"""整集批量出片：一集里的每条镜头都走 4 步 turbo 快路径（encode → denoise）。

为什么是两步而不是一步
--------------------
H3 的文本条件（Qwen3-VL）和去噪（DiT）对内存的要求完全不同：

  * 文本编码器 62GB，只能分块 offload 到 CPU，跑一次前向约 5 分钟；
  * DiT 权重 72GB，靠「24 块上卡 + 26 块留内存」的编排才塞得下。

两者放同一个进程会互相挤爆 48GB 主机内存（这条路上已经 OOM 过多次）。
所以每条镜头跑两个子进程：先 encode 出 `prompt_embeds.pt`，进程退出、内存归零，
再起 denoise 进程复用这份 embeds。中途失败也不会污染下一条。

为什么每条镜头单独算帧数
----------------------
VAE 只接受 `num_frames % 17 == 5`（107 / 124 / 141）。6 秒配音天然是 144 帧，
直接丢进去会被静默补到 158 帧——整片崩成无人脸。这里按「有效语音结尾」选合法帧数，
并把配音裁/补到正好对应该帧数，保证钉扎的音频行数与目标行数严格相等。

⚠ 2026-12-14：107 帧虽然满足 `%17==5`，但 H3 的 before_encoder 要求
num_frames ∈ [120, 360]，短台词会被 107 坑到去噪直接失败。现在只用 124 / 141
（见 app/video/h3_frames.py 的 LEGAL_FRAMES）。

内存闸门
--------
encode 阶段（Qwen3-VL 62GB bf16）峰值能逼近 47G RAM + 21G swap 的上限。
12-14 那次 SC01_06 就是在 encode 时被 OOM 杀掉（同时在跑 LivePortrait）。
现在每条镜头启动前都会 `wait_for_memory()`：必要时回收 page cache 并等到
MemAvailable / SwapFree 回到安全线以下，避免再被别的进程挤爆。

用法
----
    python scripts/h3_batch.py --from 2 --to 20
    python scripts/h3_batch.py --clips SC01_02,SC01_03 --steps 4
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

NOVEL = "d28b19f91097"
EPISODE = 1

STATE: dict = {"t0": time.time()}


def log(phase: str, **kw) -> None:
    print(
        json.dumps({"phase": phase, "sec": round(time.time() - STATE["t0"], 1), **kw}, ensure_ascii=False),
        flush=True,
    )


def clip_dir(clip_id: str) -> Path:
    return ROOT / "data" / "novels" / NOVEL / "video" / "episodes" / f"E{EPISODE:02d}" / "clips" / clip_id


def _meminfo() -> dict:
    """读 /proc/meminfo，返回 MB 为单位的几个关键值。"""
    out: dict[str, float] = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            k, _, v = line.partition(":")
            parts = v.split()
            if parts:
                out[k] = float(parts[0]) / 1024.0  # kB → MB
    except Exception:
        pass
    return out


def _drop_page_cache() -> bool:
    """释放 page cache（H3 权重是 mmap 读的，磁盘缓存占着几十 GB 也是负担）。

    需要 root；失败就当没这一步，不挡流程。
    """
    try:
        if os.geteuid() != 0:
            return False
        os.sync()
        Path("/proc/sys/vm/drop_caches").write_text("3\n")
        return True
    except Exception:
        return False


def wait_for_memory(
    *,
    min_avail_mb: float = 34000.0,
    min_swap_free_mb: float = 12000.0,
    timeout_s: float = 1800.0,
    poll_s: float = 15.0,
) -> dict:
    """等内存回到安全线：MemAvailable 与 SwapFree 都不能太低。

    OOM 的教训（2026-12-14）：encode 阶段文本编码器要占 45G+，再叠加一个
    跑着的 LivePortrait 或浏览器，就会把 47G RAM + 21G swap 全部吃满。
    这里只做一件事——不够就等，必要时先 drop caches。
    """
    info = _meminfo()
    avail = info.get("MemAvailable", 0.0)
    swap_free = info.get("SwapFree", 0.0)
    if avail >= min_avail_mb and swap_free >= min_swap_free_mb:
        return {"waited_s": 0.0, "avail_mb": round(avail), "swap_free_mb": round(swap_free)}
    dropped = _drop_page_cache()
    info = _meminfo()
    avail = info.get("MemAvailable", 0.0)
    swap_free = info.get("SwapFree", 0.0)
    t0 = time.time()
    while (avail < min_avail_mb or swap_free < min_swap_free_mb) and time.time() - t0 < timeout_s:
        time.sleep(poll_s)
        info = _meminfo()
        avail = info.get("MemAvailable", 0.0)
        swap_free = info.get("SwapFree", 0.0)
    return {
        "waited_s": round(time.time() - t0, 1),
        "avail_mb": round(avail),
        "swap_free_mb": round(swap_free),
        "dropped_cache": dropped,
        "low_after_wait": bool(avail < min_avail_mb or swap_free < min_swap_free_mb),
    }


def build_h3_prompt(shot: dict) -> str:
    """把分镜字段拼成 H3 提示词，再过 h3_prompt 分级清洗（构图前置 + 分类动作 + 活人感）。

    刻意不调用 look_bind.i2v_prompt_for_shot：那个函数依赖整份项目的审美/定妆
    印章，批量脚本里只想要「这条镜头该怎么说」。构图、机位、口型、动作分级、
    活人感全部由 performance + sanitize_h3_prompt 负责，参数来源保持可审计。
    """
    from app.video.h3_prompt import sanitize_h3_prompt
    from app.video.performance import listeners_clause_en, normalize_performance
    from app.video.prompt_guard import sanitize_visual_prompt

    sh = normalize_performance(dict(shot or {}))
    visual = str(sh.get("prompt") or sh.get("visual") or "").strip()
    # 纯视觉过滤：数字/百分比/倒计时/UI/预警概念一律不进 H3 文本条件
    visual = sanitize_visual_prompt(visual) or visual
    dialogue = str(sh.get("dialogue") or "").strip()
    framing = str(sh.get("framing") or "").strip()
    emotion = str(sh.get("emotion") or "").strip()
    location = str(sh.get("location") or sh.get("bg_key") or "").strip()

    needs_lipsync = bool(sh.get("needs_lipsync", bool(dialogue)))
    ptype = str(sh.get("performance_type") or "")
    # needs_lipsync=false（画外音/走位/起坐状态）：画外音台词文本绝不拼进 H3 文本条件，
    # 只保留闭口 + 不说话 + 微表情，避免 H3 让画面里的人跟着张嘴。
    voiceover_text = str(sh.get("voiceover_text") or "").strip()
    if not needs_lipsync:
        for said in (dialogue, voiceover_text):
            if said and said in visual:
                visual = visual.replace(said, "").strip()
    bits = [visual]
    # 只有需要口型的镜头才把台词写进文本条件
    if needs_lipsync and dialogue and "dialogue" not in visual.lower() and dialogue not in visual:
        bits.append(f"Dialogue: {dialogue}")
    if not needs_lipsync:
        bits.append("closed mouth, lips sealed, no speaking, no lip movement")
    if ptype in (
        "action_no_dialogue",
        "action_walk_no_dialogue",
        "action_turn_no_dialogue",
        "action_stand_sit_no_dialogue",
    ):
        bits.append("offscreen voice-over narration if any, the on-screen character does not speak and keeps lips steady")
    if location:
        bits.append(f"keep scene BG {location}")
    # 视频阶段只吃审核通过的首帧 + 音频，不再写任何「锁定参考图」的人脸注入提示
    raw = "。".join(b for b in bits if b)

    clean = sanitize_h3_prompt(
        raw,
        has_dialogue=bool(dialogue) and needs_lipsync,
        framing=framing,
        emotion=emotion,
        dialogue=dialogue if needs_lipsync else "",
        performance_type=ptype,
        body_motion_en=str(sh.get("body_motion_en") or ""),
        camera_motion_en=str(sh.get("camera_motion_en") or ""),
        listeners_clause=listeners_clause_en(sh),
        gesture_level=str(sh.get("gesture_level") or ""),
        cast=list(sh.get("cast") or []),
        shot_size=str(sh.get("shot_size") or ""),
        end_pose_en=str(sh.get("end_pose_en") or ""),
        style_bible=sh.get("style_bible") if isinstance(sh.get("style_bible"), dict) else None,
        episode=sh.get("episode") or sh.get("episode_index") or sh.get("ep"),
        emotion_phases=sh.get("emotion_phases") if isinstance(sh.get("emotion_phases"), list) else None,
    )
    return clean["prompt"]


def plan_for_clip(wav: Path) -> dict:
    from app.video.h3_frames import plan_frames, speech_end_seconds

    dur = float(
        subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(wav)],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        or 0
    )
    end = speech_end_seconds(wav)
    return plan_frames(dur, speech_end=end)


def run(cmd: list[str], log_path: Path, tag: str) -> int:
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(f"\n===== {tag} =====\n{' '.join(cmd)}\n")
        fh.flush()
        env = dict(os.environ)
        env.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
        proc = subprocess.run(cmd, stdout=fh, stderr=subprocess.STDOUT, cwd=str(ROOT), env=env)
    return proc.returncode


def process_clip(
    clip_id: str,
    shot: dict,
    *,
    py: Path,
    steps: int | None = None,
    gpu_blocks: int = 24,
    out_root: Path | None = None,
    storyboard: Path | None = None,
    voice: Path | None = None,
) -> dict:
    from app.video.h3_frames import fit_audio
    from app.video.performance import normalize_performance, pin_for_shot, steps_for_shot

    shot = normalize_performance(dict(shot or {}))
    if steps is None:
        steps = steps_for_shot(shot)
    do_pin = pin_for_shot(shot)
    src = clip_dir(clip_id)
    sb = storyboard or (src / "storyboard.png")
    wav = voice or (src / "voice.wav")
    out_dir = (out_root or (ROOT / "artifacts" / "h3-batch-E01")) / clip_id
    out_dir.mkdir(parents=True, exist_ok=True)
    out_mp4 = out_dir / "clip_h3.mp4"
    log_path = out_dir / "run.log"
    log_path.write_text("", encoding="utf-8")

    if not sb.is_file() or not wav.is_file():
        return {"clip": clip_id, "ok": False, "error": "missing_storyboard_or_voice"}

    prompt = build_h3_prompt(shot)
    (out_dir / "prompt.txt").write_text(prompt, encoding="utf-8")

    # 内存闸门：encode 阶段要占 45G+，先确认 RAM/swap 有余量再开跑
    gate = wait_for_memory()
    log("mem_gate", clip=clip_id, **gate)

    plan = plan_for_clip(wav)
    log("plan", clip=clip_id, **plan)
    fitted = out_dir / "fitted.wav"
    if not fit_audio(wav, fitted, float(plan["seconds"])):
        return {"clip": clip_id, "ok": False, "error": "fit_audio_failed"}

    # 音频参考分流：needs_lipsync=true → fitted.wav + pin；
    # needs_lipsync=false → 等长低底噪 drive_audio.wav（不喂人声，decode 仍混 fitted 画外音）。
    from app.video.h3_audio_policy import resolve_h3_audio_ref

    needs_lipsync = bool(shot.get("needs_lipsync"))
    audio_ref, ref_info = resolve_h3_audio_ref(
        fitted, needs_lipsync=needs_lipsync, drive_path=out_dir / "drive_audio.wav"
    )
    log(
        "audio_ref_check",
        clip=clip_id,
        shot_id=str(shot.get("shot_id") or clip_id),
        dialogue_mode=str(shot.get("dialogue_mode") or ""),
        needs_lipsync=needs_lipsync,
        pin=bool(do_pin),
        **ref_info,
    )

    rc = run(
        [
            str(py), str(ROOT / "artifacts" / "h3-bare-test-20261211" / "run_h3_encode.py"),
            "--image", str(sb), "--audio", str(audio_ref),
            "--out", str(out_dir / "enc_dummy.mp4"),
            "--prompt", prompt,
            "--height", "768", "--width", "1344",
        ],
        log_path, "encode",
    )
    embeds = out_dir / "prompt_embeds.pt"
    if rc != 0 or not embeds.is_file():
        return {"clip": clip_id, "ok": False, "error": f"encode_failed(rc={rc})"}

    # 去噪阶段 DiT 也要几十 G，再确认一次
    gate2 = wait_for_memory()
    log("mem_gate", clip=clip_id, stage="denoise", **gate2)

    denoise_cmd = [
        str(py), str(ROOT / "scripts" / "h3_fast.py"),
        "--image", str(sb), "--audio", str(audio_ref),
        "--out", str(out_mp4), "--prompt", prompt,
        "--height", "768", "--width", "1344",
        "--num-frames", str(plan["num_frames"]),
        "--steps", str(steps), "--gpu-blocks", str(gpu_blocks),
    ]
    if not do_pin:
        denoise_cmd.append("--no-pin")
    log(
        "perf_plan",
        clip=clip_id,
        performance_type=shot.get("performance_type"),
        gesture_level=shot.get("gesture_level"),
        steps=steps,
        pin_audio=do_pin,
        lipsync_target=shot.get("lipsync_target"),
        listeners=shot.get("listeners"),
    )
    rc = run(denoise_cmd, log_path, "denoise")
    if rc != 0 or not out_mp4.is_file():
        return {"clip": clip_id, "ok": False, "error": f"denoise_failed(rc={rc})", "plan": plan}

    return {
        "clip": clip_id,
        "ok": True,
        "path": str(out_mp4),
        "plan": plan,
        "prompt_chars": len(prompt),
        "performance": {
            "performance_type": shot.get("performance_type"),
            "gesture_level": shot.get("gesture_level"),
            "needs_lipsync": bool(shot.get("needs_lipsync")),
            "lipsync_target": shot.get("lipsync_target"),
            "speakers": list(shot.get("speakers") or []),
            "listeners": list(shot.get("listeners") or []),
            "composition_layout": shot.get("composition_layout") or "",
            "steps": steps,
            "pin_audio": do_pin,
        },
        # H3 只吃审核通过的首帧 + 音频，不重复注入人物参考图
        "reference_policy": "first_frame_plus_audio_only",
        "reference_inputs": ["storyboard_png", "tts_wav"],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="lo", type=int, default=1)
    ap.add_argument("--to", dest="hi", type=int, default=20)
    ap.add_argument("--clips", default="")
    ap.add_argument("--steps", type=int, default=None, help="不传则按 performance_type 自动选择（4/8）")
    ap.add_argument("--gpu-blocks", type=int, default=24)
    ap.add_argument("--python", default="/data5/ai-video-torch26/bin/python")
    ap.add_argument("--out-root", default=str(ROOT / "artifacts" / "h3-batch-E01"))
    ap.add_argument("--retry-failed", action="store_true")
    args = ap.parse_args()

    py = Path(args.python)
    proj = json.loads((ROOT / "data" / "novels" / NOVEL / "video" / "project.json").read_text(encoding="utf-8"))
    ep = next((e for e in (proj.get("episodes") or []) if int(e.get("index") or 0) == EPISODE), None)
    if ep is None:
        print(json.dumps({"ok": False, "error": "episode_missing"}, ensure_ascii=False))
        return 2

    if args.clips:
        want = [c.strip() for c in args.clips.split(",") if c.strip()]
        clips = [c for c in (ep.get("clips") or []) if str(c.get("id") or "") in want]
    else:
        clips = []
        for c in ep.get("clips") or []:
            cid = str(c.get("id") or "")
            try:
                idx = int(cid.split("_")[-1])
            except ValueError:
                continue
            if args.lo <= idx <= args.hi:
                clips.append(c)

    out_root = Path(args.out_root)
    results = []
    log("batch_start", clips=[c.get("id") for c in clips], steps=args.steps, out_root=str(out_root))

    for i, cl in enumerate(clips, 1):
        cid = str(cl.get("id") or "")
        out_dir = out_root / cid
        done = out_dir / "clip_h3.mp4"
        if done.is_file() and not args.retry_failed:
            # 断点续跑：已经出过片的镜头直接跳过，重启后不用从头再来
            log("skip_done", clip=cid, n=f"{i}/{len(clips)}")
            results.append({"clip": cid, "ok": True, "skipped": True})
            continue
        log("clip_start", clip=cid, n=f"{i}/{len(clips)}")
        shot = dict(cl.get("shot") or {})
        try:
            r = process_clip(
                cid,
                shot,
                py=py,
                steps=args.steps,
                gpu_blocks=args.gpu_blocks,
                out_root=out_root,
            )
        except Exception as exc:  # 单条失败不能整批中断
            r = {"clip": cid, "ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
        r["n"] = f"{i}/{len(clips)}"
        results.append(r)
        log("clip_done", **r)
        (out_dir / "batch_meta.json").write_text(
            json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        # 单条跑完立刻释放页面缓存里的大文件引用，避免 19 条累积吃内存
        if hasattr(os, "sync"):
            os.sync()

    summary = {
        "ok": all(r.get("ok") for r in results),
        "total": len(results),
        "done": sum(1 for r in results if r.get("ok")),
        "failed": [r for r in results if not r.get("ok")],
        "results": results,
    }
    (out_root / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    log("batch_done", done=summary["done"], total=summary["total"], failed=len(summary["failed"]))
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

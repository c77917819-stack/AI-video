#!/usr/bin/env python3
"""表演分级小范围对比测试（先小范围，指标通过再批量 E01）。

测试 1（单人，SC01_03 对比）：
  baseline : 现有 artifacts/h3-batch-E01/SC01_03/clip_h3.mp4（旧版近景说话，4 步 turbo 钉扎）
  new_a    : dialogue_small_action（中景 + 2 秒抬手/前倾 + 短台词，8 步 + 口型钉扎）
  new_b    : action_no_dialogue（无台词转身/起身动作 + 画外音，8 步、不钉口型）

测试 2（多人）：
  multi3   : multi_dialogue_small_action，3 人围桌中景：左 陈昊（年长男）/ 中 林修（说话+抬手）/ 右 苏娜（倾听）

子命令：
  prepare   生成新首帧（Flux；多人走 Flux+ReActor）与 TTS，写出 shot.json / storyboard.png / voice.wav
  run       调 scripts/h3_batch.py 的 process_clip 逐条出片（需要 /data5/ai-video-torch26 环境）
  metrics   用 /data5/ai-video-torch26/bin/python 跑 scripts/perf_metrics.py 对比指标

用法：
  .venv/bin/python scripts/performance_ab_test.py prepare --cases new_a,new_b,multi3
  .venv/bin/python scripts/performance_ab_test.py run --cases new_a,multi3
  .venv/bin/python scripts/performance_ab_test.py metrics
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

NOVEL = "d28b19f91097"
VDIR = ROOT / "data" / "novels" / NOVEL / "video"
OUT = ROOT / "artifacts" / "perf-ab-test"
TORCH_PY = "/data5/ai-video-torch26/bin/python"
BASELINE_CLIP = ROOT / "artifacts" / "h3-batch-E01" / "SC01_03" / "clip_h3.mp4"

STYLE_SUFFIX = (
    "16:9 widescreen, photorealistic photograph of real humans, RAW photo, shot on 35mm DSLR lens, "
    "natural skin texture, cinematic film lighting, soft shadows, live-action film still, "
    "dim modern office background, cold hanging lamp light"
)
CAST_LOOK = {
    "林修": "A young man with short black hair, gold-rimmed glasses, tall slim build, dark gray suit jacket",
    "陈昊": "A man in his mid thirties with short hair, square face, wearing a gray suit",
    "苏娜": "A young woman with long black hair, oval face, wearing a white lab coat",
}
REF = {
    "林修": VDIR / "locks" / "refs" / "林修_face.png",
    "陈昊": VDIR / "locks" / "refs" / "陈昊_face.png",
    "苏娜": VDIR / "locks" / "refs" / "苏娜_face.png",
}
VOICE = {"林修": "zh-CN-YunjianNeural", "陈昊": "zh-CN-YunxiaNeural", "苏娜": "zh-CN-liaoning-XiaobeiNeural"}


def _shot_new_a() -> dict:
    ade = (
        "medium-long shot, camera pulled back, a young man with glasses in a dark gray suit stands in a dim office, "
        "visible from the waist up with both hands in frame, face about forty percent of frame height, "
        "body leaning slightly forward, right hand half raised at chest height as if about to make a gesture, "
        "left arm relaxed, cold light from hanging lamps, office background visible, generous space around the arm, "
        "single person, one face only"
    )
    return {
        "shot_id": "SC01_03_A",
        "episode": 1,
        "cast": ["林修"],
        "speakers": ["林修"],
        "listeners": [],
        "speaker": "林修",
        "location": "办公室",
        "framing": "中景",
        "performance_type": "dialogue_small_action",
        "gesture_level": "medium",
        "needs_lipsync": True,
        "lipsync_target": "林修",
        "composition_layout": "center:林修",
        "start_pose_en": (
            "medium-long shot, camera pulled back, waist-up framing with full torso and both hands visible, "
            "a young man with glasses in a dark gray suit stands in a dim office, "
            "body leaning slightly forward, right hand half raised at chest height in a small gesture, "
            "left arm relaxed, clear space around the arm, room visible on both sides"
        ),
        "body_motion_en": (
            "0-1.5s the man leans slightly forward and raises his right hand to make a small pointing gesture; "
            "1.5-3s lowers the hand slowly; natural blinking throughout, lips moving in sync with speech"
        ),
        "camera_motion_en": "steady camera, fixed with a very slow subtle push-in, no sudden movement",
        "action_desc_en": ade,
        "visual": (
            "林修站在昏暗的办公室中央，穿深灰色西装，身体微微前倾，右手半抬准备做手势，神情紧绷，冷色吊灯。"
        ),
        "prompt": (
            "中景，林修站在昏暗办公室中，穿深灰色西装，身体微前倾，右手半抬准备指向屏幕，"
            "左手自然垂放，冷色吊灯，背景办公室可见。0-1.5秒前倾并抬起右手做小幅指向手势，1.5-3秒缓慢放下。"
        ),
        "dialogue": "林修：只剩三小时，我必须在他们之前找到答案。",
        "emotion": "紧张、决绝",
        "target_sec": 6.0,
        "ambient_sfx": "空调低鸣，远处电梯叮声",
        "tts_emotion": "紧张、决绝",
        "tts_text": "只剩三小时，我必须在他们之前找到答案。",
    }


def _shot_new_b() -> dict:
    ade = (
        "full-body wide shot, head to toe, a young man with glasses in a dark gray suit and black shoes stands "
        "in the middle of a dim office, body turned 45 degrees to the side mid-turn, one arm halfway raised, "
        "weight on the back foot, mid-step with feet visible on the floor, "
        "small figure in the room with lots of surrounding floor and office space, furniture in the background, "
        "cold light from hanging lamps, single person, one face only"
    )
    return {
        "shot_id": "SC01_03_B",
        "episode": 1,
        "cast": ["林修"],
        "speakers": [],
        "listeners": [],
        "speaker": "",
        "location": "办公室",
        "framing": "全景",
        "performance_type": "action_no_dialogue",
        "gesture_level": "full_body",
        "needs_lipsync": False,
        "lipsync_target": None,
        "composition_layout": "center:林修",
        "start_pose_en": (
            "full-body wide shot, head to toe, full figure in frame from head to shoes, a young man with glasses in a dark gray suit "
            "stands in the middle of a dim office, body turned 45 degrees to the side mid-turn, one arm halfway raised, "
            "weight on the back foot, one foot lifting for a step, clear floor space around the body for the turning and stepping motion"
        ),
        "body_motion_en": (
            "0-2s the man rises and turns 45 degrees to the side, takes one step; the upper body follows smoothly, "
            "one arm swings naturally, one clear continuous motion from start to finish; lips steady, not speaking"
        ),
        "camera_motion_en": "smooth camera following the body action, slight pan, no abrupt zoom",
        "action_desc_en": ade,
        "visual": (
            "全景，林修全身入画站在昏暗办公室中央，穿深灰色西装，身体侧转45度准备迈步，右手半抬，重心后移，冷色吊灯。"
        ),
        "prompt": (
            "全景，林修全身入画，在昏暗办公室中侧转45度并迈出一步，右手自然摆动，动作连贯，人物嘴唇不动。"
            "画外音为林修的声音。"
        ),
        "dialogue": "",
        "voiceover_text": "只剩不到三小时，我必须在他们之前找到答案。",
        "emotion": "紧张、决绝",
        "target_sec": 6.0,
        "ambient_sfx": "办公室空调低鸣，脚步声",
        "tts_emotion": "紧张、决绝",
        "tts_text": "",
    }


def _shot_multi3() -> dict:
    ade = (
        "medium shot, three people sitting at a conference table in a dim office: an older man in a gray suit on the left, "
        "a young man with glasses in a dark jacket in the center speaking and raising one hand, "
        "a young woman in a white coat on the right listening with mouth closed, "
        "all faces clearly visible and distinct, generous spacing between people, cinematic lighting, office background visible"
    )
    return {
        "shot_id": "MULTI_T2",
        "episode": 1,
        "cast": ["陈昊", "林修", "苏娜"],
        "speakers": ["林修"],
        "listeners": ["陈昊", "苏娜"],
        "speaker": "林修",
        "silent_cast": ["陈昊", "苏娜"],
        "location": "办公室",
        "framing": "中景",
        "composition": "wide_group",
        "is_multi_person": True,
        "performance_type": "multi_dialogue_small_action",
        "gesture_level": "medium",
        "needs_lipsync": True,
        "lipsync_target": "林修",
        "composition_layout": "left:陈昊, center:林修, right:苏娜",
        "start_pose_en": (
            "medium shot around a conference table, an older man in a gray suit on the left facing center, "
            "a young man with glasses in a dark jacket in the center leaning slightly forward with right hand half raised, "
            "a young woman in a white coat on the right turned toward the speaker, all upper bodies visible, "
            "clear gesture space, three distinct faces, no merged faces"
        ),
        "body_motion_en": (
            "0-1.5s the center young man leans forward and raises his right hand while gesturing toward the left; "
            "1.5-3s lowers the hand slowly; the older man on the left and the woman on the right stay still with "
            "closed mouths, look at the speaker, blink naturally and nod slightly"
        ),
        "camera_motion_en": "steady camera, fixed with a very slow subtle push-in, no sudden movement",
        "action_desc_en": ade,
        "visual": (
            "三人围坐在会议桌旁的中景：左边是穿灰色西装的年长男人，中间是戴眼镜的年轻男人正说话并抬起右手，"
            "右边是穿白色外套的年轻女人闭嘴看向中间的男人，三张脸清晰分开，办公室冷光。"
        ),
        "prompt": (
            "中景，三人围坐会议桌：左年长男闭嘴看向中间，中间年轻男前倾并抬起右手指向左侧说话，"
            "右女闭嘴注视中间男人，听者只眨眼轻点头，只有中间男人嘴动。"
        ),
        "dialogue": "林修：这件事，我需要一个解释。",
        "emotion": "紧张、决绝",
        "target_sec": 6.0,
        "ambient_sfx": "会议室空调低鸣，纸笔轻响",
        "tts_emotion": "紧张、决绝",
        "tts_text": "这件事，我需要一个解释。",
    }


SHOTS = {"new_a": _shot_new_a, "new_b": _shot_new_b, "multi3": _shot_multi3}


def _flux_prompt_single(shot: dict) -> str:
    parts = [
        shot["action_desc_en"],
        shot.get("start_pose_en", ""),
        f"cast look: {CAST_LOOK[shot['cast'][0]]}",
        "lifelike eyes with catchlights, natural blinking, subtle micro-expressions, tense determined expression: "
        "steady composed gaze, tightened brow, lips pressed thin",
        "match the locked scene environment and lighting, one continuous real location, only one person in frame, one face only",
        STYLE_SUFFIX,
    ]
    from app.video.prompt_guard import sanitize_visual_prompt

    text = ", ".join(p for p in parts if p)
    return sanitize_visual_prompt(text) or text


def _flux_prompt_multi(shot: dict) -> str:
    parts = [
        shot["action_desc_en"],
        shot.get("start_pose_en", ""),
        "cast looks: " + "; ".join(f"{CAST_LOOK[n]}" for n in shot["cast"]),
        "match the locked scene environment and lighting, one continuous real location, same lighting for everyone",
        STYLE_SUFFIX,
    ]
    from app.video.prompt_guard import sanitize_visual_prompt

    text = ", ".join(p for p in parts if p)
    return sanitize_visual_prompt(text) or text


def prepare_case(case: str, *, force: bool = False, force_tts: bool = False, tts_engine: str = "") -> dict:
    if case not in SHOTS:
        raise SystemExit(f"unknown case: {case}")
    shot = SHOTS[case]()
    d = OUT / case
    d.mkdir(parents=True, exist_ok=True)
    sb = d / "storyboard.png"
    wav = d / "voice.wav"

    # 1) 首帧（Flux，锁脸；多人走 Flux 群像 + ReActor 按位置换脸，不回退 SDXL）
    if force or not sb.is_file():
        from app.video.flux_adapter import (
            generate_flux_ipadapter_comfy,
            generate_flux_multiperson_comfy,
        )

        from app.video.vision_guard import inspect_image

        expected = len(shot["cast"])
        base_seed = abs(hash(case)) % (2**31 - 1)
        guard = {}
        idgate = {}
        res = {}
        swap_info = {}
        face_refs = [{"name": n, "path": str(REF[n])} for n in shot["cast"]]
        for attempt in range(4):
            seed = (base_seed + attempt * 7919) % (2**31 - 1)
            if expected == 1:
                name = shot["cast"][0]
                if (
                    str(shot.get("performance_type") or "") == "action_no_dialogue"
                    and str(shot.get("gesture_level") or "") == "full_body"
                ):
                    # 全身动作镜头：IP-Adapter 权重 0.6 会把全身硬拉成半身/特写；
                    # 改成 Flux 纯文生图（全身/环境留空间）+ ReActor 单脸替换，既保全身构图又保身份。
                    from app.video.flux_adapter import generate_flux_t2i_comfy
                    from app.video import face_swap

                    res = generate_flux_t2i_comfy(
                        sb,
                        prompt=_flux_prompt_single(shot),
                        seed=seed,
                        width=1024,
                        height=576,
                        steps=4,
                    )
                    sw = face_swap.swap_faces_in_image(
                        sb,
                        swaps=[
                            {
                                "ref_path": REF[name],
                                "input_faces_index": 0,
                                "name": name,
                                "face_id": f"face_{name}",
                            }
                        ],
                        tag=f"{case}_single",
                    )
                    swap_info = {
                        "route": "flux-t2i-react-single",
                        "face_swap_applied": bool(sw.get("ok")),
                        "face_swap": sw,
                    }
                else:
                    res = generate_flux_ipadapter_comfy(
                        sb,
                        prompt=_flux_prompt_single(shot),
                        face_ref=REF[name],
                        seed=seed,
                        weight=0.60,
                        width=1024,
                        height=576,
                        steps=4,
                    )
                    swap_info = {"route": res.get("route")}
            else:
                refs = [(f"face_{n}", REF[n]) for n in shot["cast"]]
                res = generate_flux_multiperson_comfy(
                    sb,
                    prompt=_flux_prompt_multi(shot),
                    refs=refs,
                    seed=seed,
                    width=1024,
                    height=576,
                    strict=True,
                )
                swap_info = {
                    "route": res.get("route"),
                    "face_swap_applied": res.get("face_swap_applied"),
                    "face_swap": res.get("face_swap"),
                    "degraded": res.get("multi_person_degraded"),
                }
            guard = inspect_image(sb, expected_faces=expected)
            if not guard.get("ok"):
                print(f"[{case}] first-frame guard rejected attempt {attempt + 1}: {guard.get('reasons')} faces={guard.get('faces')}", flush=True)
                continue
            # 首帧身份硬闸：<0.55 拦截；单人中景先尝试 ReActor 换脸修复，仍不过则重绘
            from app.video.vision_guard import identity_gate, repair_first_frame_identity

            idgate = identity_gate(sb, face_refs)
            if idgate.get("checked") and not idgate.get("ok"):
                print(f"[{case}] identity gate rejected attempt {attempt + 1}: {idgate.get('reasons')} min={idgate.get('min_score')}", flush=True)
                if expected == 1:
                    idgate_fix = repair_first_frame_identity(sb, face_refs)
                    idgate = idgate_fix
                    swap_info["identity_repair"] = {
                        "ok": bool(idgate_fix.get("ok")),
                        "repaired": bool(idgate_fix.get("repaired")),
                        "min_score": idgate_fix.get("min_score"),
                        "before_score": (idgate_fix.get("before") or {}).get("min_score"),
                        "swap": (idgate_fix.get("swap") or {}).get("route"),
                    }
                    if idgate_fix.get("repaired"):
                        swap_info["route"] = (str(swap_info.get("route") or "") + "+reactor-identityfix").lstrip("+")
                        swap_info["face_swap_applied"] = bool(idgate_fix.get("ok")) or bool(swap_info.get("face_swap_applied"))
            if idgate.get("checked") and not idgate.get("ok"):
                print(f"[{case}] identity gate rejected attempt {attempt + 1}: {idgate.get('reasons')} min={idgate.get('min_score')}", flush=True)
                continue
            break
        if not guard.get("ok") or (idgate.get("checked") and not idgate.get("ok")):
            raise RuntimeError(
                f"{case} 首帧硬闸未通过：guard={guard.get('reasons')} identity={idgate.get('reasons')} "
                f"min_score={idgate.get('min_score')} faces={guard.get('faces')}"
            )
        swap_info["guard"] = guard
        swap_info["identity_gate"] = idgate
        (d / "storyboard.meta.json").write_text(
            json.dumps({"res": {k: v for k, v in res.items() if k not in {"face_swap"}}, **swap_info}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    else:
        swap_info = {"reused": True}

    # 2) TTS：默认走统一入口（CosyVoice2 可用则优先，失败才回退 edge-tts）
    tts_meta: dict = {"reused": True}
    if force or force_tts or not wav.is_file():
        from app.video.h3_frames import plan_frames
        from app.video.local_tts import synthesize_tts

        text = (
            shot.get("tts_text")
            or shot.get("voiceover_text")
            or shot.get("dialogue")
            or ""
        )
        if not text and wav.is_file():
            tts_meta = {"reused": True}
        else:
            seconds = float(plan_frames(float(shot.get("target_sec") or 6.0))["seconds"])
            tts_meta = synthesize_tts(
                wav,
                text=text,
                seconds=seconds,
                voice=VOICE[shot["cast"][0]],
                emotion=shot.get("tts_emotion") or shot.get("emotion") or "",
                engine=(tts_engine or None),
            )

    # 3) shot.json（含性能分级字段与最终 H3 prompt，便于审计）
    sys.path.insert(0, str(ROOT / "scripts"))
    from h3_batch import build_h3_prompt
    from app.video.performance import performance_summary

    prompt = build_h3_prompt(shot)
    (d / "prompt.txt").write_text(prompt, encoding="utf-8")
    meta = {
        "case": case,
        "shot": shot,
        "performance": performance_summary(shot),
        "swap": swap_info,
        "tts": tts_meta if isinstance(tts_meta, dict) else {"ok": True},
        "prompt": prompt,
    }
    (d / "shot.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"case": case, "dir": str(d), "storyboard": sb.is_file(), "wav": wav.is_file(), "prompt_chars": len(prompt)}


def run_case(case: str, *, force: bool = False, steps: int | None = None) -> dict:
    sys.path.insert(0, str(ROOT / "scripts"))
    from h3_batch import process_clip
    from app.video.performance import steps_for_shot

    meta = json.loads((OUT / case / "shot.json").read_text(encoding="utf-8"))
    shot = meta["shot"]
    d = OUT / case
    out_root = OUT / f"runs_{case}"
    out_mp4 = out_root / case / "clip_h3.mp4"
    if out_mp4.is_file() and not force:
        return {"case": case, "ok": True, "skipped": True, "path": str(out_mp4)}
    # 重命名成该 case 的 clip id，避免与其它 case 混
    return process_clip(
        case,
        shot,
        py=Path(TORCH_PY),
        steps=steps or steps_for_shot(shot),
        gpu_blocks=24,
        out_root=out_root,
        storyboard=d / "storyboard.png",
        voice=d / "voice.wav",
    )


def run_metrics() -> dict:
    cases = {
        "old_baseline": {
            "video": BASELINE_CLIP,
            "ref": [REF["林修"]],
            "audio": VDIR / "episodes" / "E01" / "clips" / "SC01_03" / "voice.wav",
        },
        "new_a": {"video": OUT / "runs_new_a" / "new_a" / "clip_h3.mp4", "ref": [REF["林修"]], "audio": OUT / "new_a" / "voice.wav"},
        "new_b": {"video": OUT / "runs_new_b" / "new_b" / "clip_h3.mp4", "ref": [REF["林修"]], "audio": OUT / "new_b" / "voice.wav"},
        "multi3": {
            "video": OUT / "runs_multi3" / "multi3" / "clip_h3.mp4",
            "ref": [REF["陈昊"], REF["林修"], REF["苏娜"]],
            "audio": OUT / "multi3" / "voice.wav",
        },
    }
    out = {}
    for name, cfg in cases.items():
        video = Path(cfg["video"])
        if not video.is_file():
            out[name] = {"ok": False, "error": "missing_video", "path": str(video)}
            continue
        out_dir = OUT / "metrics" / name
        mj = out_dir / "metrics.json"
        cmd = [
            TORCH_PY,
            str(ROOT / "scripts" / "perf_metrics.py"),
            "--video", str(video),
            "--audio", str(cfg["audio"]),
            "--out", str(mj),
            "--out-dir", str(out_dir),
        ]
        for r in cfg["ref"]:
            cmd += ["--ref", str(r)]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if p.returncode != 0:
            out[name] = {"ok": False, "error": (p.stderr or p.stdout)[-400:]}
        else:
            out[name] = json.loads(mj.read_text(encoding="utf-8"))
    (OUT / "metrics" / "summary.json").parent.mkdir(parents=True, exist_ok=True)
    (OUT / "metrics" / "summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["prepare", "run", "metrics"])
    ap.add_argument("--cases", default="new_a,new_b,multi3")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--force-tts", action="store_true")
    ap.add_argument("--tts", default="", help="cosyvoice2（默认，可用则优先）/ edge-tts")
    ap.add_argument("--steps", type=int, default=None)
    args = ap.parse_args()
    cases = [c.strip() for c in args.cases.split(",") if c.strip()]
    if args.cmd == "prepare":
        for c in cases:
            print(
                json.dumps(
                    prepare_case(c, force=args.force, force_tts=args.force_tts, tts_engine=args.tts),
                    ensure_ascii=False,
                )
            )
    elif args.cmd == "run":
        for c in cases:
            try:
                r = run_case(c, force=args.force, steps=args.steps)
            except Exception as exc:
                r = {"case": c, "ok": False, "error": f"{type(exc).__name__}: {exc}"[:400]}
            print(json.dumps({"case": c, "result": r}, ensure_ascii=False))
            if not r.get("ok"):
                return 1
    elif args.cmd == "metrics":
        print(json.dumps(run_metrics(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

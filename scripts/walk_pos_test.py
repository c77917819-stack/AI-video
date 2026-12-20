#!/usr/bin/env python3
"""走位类型单条验收（walk_in / turn_around / medium_full 起身走一步）。

只做单条：首帧 Flux（纯文生图保留全身构图）+ ReActor 修脸 + 首帧身份硬闸，
配音用 CosyVoice2 画外音（走位镜头不锁口型，decode 丢弃 H3 音轨混 fitted.wav）。

用法：
  .venv/bin/python scripts/walk_pos_test.py prepare --cases walk_in,turn_around,stand_step
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

OUT = ROOT / "artifacts" / "perf-ab-test"
WALK_ROOT = OUT / "walk"

from performance_ab_test import (_flux_prompt_single, CAST_LOOK, OUT as AB_OUT, REF, TORCH_PY, VOICE)


def _shot_walk_in() -> dict:
    ade = (
        "medium full shot, knees-up framing with feet visible, full figure in frame with floor space, "
        "a young man with glasses in a dark gray suit and black shoes stands at the mid-ground mark "
        "of a dim office facing the camera, face about fifteen to twenty percent of frame height, "
        "weight balanced, one foot slightly lifted ready to take a short step in place, arms relaxed at his sides, "
        "clear space around him, office background visible, not a close-up, "
        "single person, one face only"
    )
    return {
        "shot_id": "WALK_01",
        "episode": 1,
        "cast": ["林修"],
        "speakers": [],
        "listeners": [],
        "speaker": "",
        "location": "办公室",
        "framing": "中全景",
        "performance_type": "action_walk_no_dialogue",
        "scene_need": "walk_in",
        "shot_size": "medium_full",
        "dialogue_mode": "offscreen_voiceover",
        "audio_policy": "discard_h3_mux_fitted_voiceover",
        "gesture_level": "full_body",
        "needs_lipsync": False,
        "lipsync_target": None,
        "composition_layout": "center:林修",
        "continuity": {
            "screen_direction": "in_place",
            "from_shot": "",
            "to_shot": "",
            "position_match": "starts at mid-ground mark facing the camera, takes two short steps in place and stops at the same spot at the same distance from the camera",
        },
        "start_pose_en": (
            "medium full shot, knees-up framing with feet visible, face about fifteen to twenty percent of frame height, "
            "a young man with glasses in a dark gray suit stands at the mid-ground mark of a dim office facing the camera, "
            "weight balanced, one foot slightly lifted ready to take a short step in place, arms relaxed at the sides, "
            "clear space around the body for stepping on the spot, full figure visible"
        ),
        "end_pose_en": (
            "from 1.5s to 3.0s the man stands completely still after two short steps in place, both feet planted flat at the same mark, "
            "no more stepping, body and face still facing the camera at the same distance from the camera, "
            "arms relaxed at his sides, face about fifteen to twenty-five percent of frame height, "
            "framing and subject scale match the first frame, knees-up framing, subject size unchanged"
        ),
        "body_motion_en": (
            "0-1.5s the man faces the camera and takes exactly two short steps in place on the spot, lifting each foot slightly in turn; "
            "1.5-3.0s both feet planted flat and the body stands completely still, not stepping any more, no sway, "
            "arms relaxed at the sides until the end, staying at the same mark and the same distance from the camera, "
            "framing and subject scale match the first frame, knees-up framing, subject size unchanged, "
            "face stays facing the camera, anatomically correct legs, no lip movement"
        ),
        "camera_motion_en": "static locked-off camera, fixed shot, no camera movement",
        "action_desc_en": ade,
        "visual": (
            "中全景：林修站在昏暗办公室中景位置，面向镜头全身入画，穿深灰色西装，重心稳定，一只脚微抬准备原地迈步，"
            "手臂自然垂放，冷色吊灯，办公室背景可见，脸占画面约百分之十五到二十。"
        ),
        "prompt": (
            "中全景，林修面向镜头站在昏暗办公室中景位置，0到1.5秒原地轻迈两步，"
            "1.5到3秒双脚平踩地面完全静止站定直到结束，不再迈步、不再晃动，"
            "全程留在同一位置、与镜头保持同一距离，构图与首帧一致、人物大小不变，脸部始终正对镜头，"
            "手臂自然垂放，人物嘴唇不动。"
        ),
        "dialogue": "",
        "voiceover_text": "只剩三小时，我必须找到答案。",
        "emotion": "紧张、决绝",
        "target_sec": 3.0,
        "ambient_sfx": "脚步声、办公室空调低鸣",
        "tts_emotion": "紧张、决绝",
        "tts_text": "只剩三小时，我必须找到答案。",
    }


def _shot_walk_out() -> dict:
    ade = (
        "medium full shot, knees-up framing with feet visible, full figure in frame with floor space, "
        "a young man with glasses in a dark gray suit and black shoes stands at the mid-ground mark "
        "of a dim office facing the camera, face about fifteen to twenty percent of frame height, "
        "weight balanced, one foot slightly lifted ready to take a short step in place, arms relaxed at his sides, "
        "clear space around him, office background visible, not a close-up, "
        "single person, one face only"
    )
    return {
        "shot_id": "WALK_OUT",
        "episode": 1,
        "cast": ["林修"],
        "speakers": [],
        "listeners": [],
        "speaker": "",
        "location": "办公室",
        "framing": "中全景",
        "performance_type": "action_walk_no_dialogue",
        "scene_need": "walk_out",
        "shot_size": "medium_full",
        "dialogue_mode": "offscreen_voiceover",
        "audio_policy": "discard_h3_mux_fitted_voiceover",
        "gesture_level": "full_body",
        "needs_lipsync": False,
        "lipsync_target": None,
        "composition_layout": "center:林修",
        "continuity": {
            "screen_direction": "in_place",
            "from_shot": "",
            "to_shot": "",
            "position_match": "starts at mid-ground mark facing the camera, takes two short steps in place and stops at the same spot at the same distance from the camera",
        },
        "start_pose_en": (
            "medium full shot, knees-up framing with feet visible, face about fifteen to twenty percent of frame height, "
            "a young man with glasses in a dark gray suit stands at the mid-ground mark of a dim office facing the camera, "
            "weight balanced, one foot slightly lifted ready to take a short step in place, arms relaxed at the sides, "
            "clear space around the body for stepping on the spot, full figure visible"
        ),
        "end_pose_en": (
            "from 1.5s to 3.0s the man stands completely still after two short steps in place, both feet planted flat at the same mark, "
            "no more stepping, body and face still facing the camera at the same distance from the camera, "
            "arms relaxed at his sides, face about fifteen to twenty-five percent of frame height, "
            "framing and subject scale match the first frame, knees-up framing, subject size unchanged"
        ),
        "body_motion_en": (
            "0-1.5s the man faces the camera and takes exactly two short steps in place on the spot, lifting each foot slightly in turn; "
            "1.5-3.0s both feet planted flat and the body stands completely still, not stepping any more, no sway, "
            "arms relaxed at the sides until the end, staying at the same mark and the same distance from the camera, "
            "framing and subject scale match the first frame, knees-up framing, subject size unchanged, "
            "face stays facing the camera, anatomically correct legs, no lip movement"
        ),
        "camera_motion_en": "static locked-off camera, fixed shot, no camera movement",
        "action_desc_en": ade,
        "visual": (
            "中全景：林修站在昏暗办公室中景位置，面向镜头全身入画，穿深灰色西装，重心稳定，一只脚微抬准备原地迈步，"
            "手臂自然垂放，冷色吊灯，办公室背景可见，脸占画面约百分之十五到二十。"
        ),
        "prompt": (
            "中全景，林修面向镜头站在昏暗办公室中景位置，0到1.5秒原地轻迈两步，"
            "1.5到3秒双脚平踩地面完全静止站定直到结束，不再迈步、不再晃动，"
            "全程留在同一位置、与镜头保持同一距离，构图与首帧一致、人物大小不变，脸部始终正对镜头，"
            "手臂自然垂放，人物嘴唇不动。"
        ),
        "dialogue": "",
        "voiceover_text": "不能再停留了。",
        "emotion": "决绝",
        "target_sec": 3.0,
        "ambient_sfx": "脚步声、办公室空调低鸣",
        "tts_emotion": "决绝",
        "tts_text": "不能再停留了。",
    }


def _shot_sit_down() -> dict:
    # 改版：H3 无法稳定完成完整站→坐垂直位移，改为“已坐稳的坐姿状态镜头”
    # （首帧直接坐好，只做坐姿小幅微动作 + 画外音，不做坐下过渡）。
    ade = (
        "wide medium-full shot, sitting on an office chair, full body and feet visible, subject small in the frame, "
        "a young man with glasses in a dark gray suit is already seated upright on the chair in a dim office, "
        "hands resting on his thighs, relaxed settled posture, centered with office floor and background space around him, "
        "head and feet fully inside the frame, face height about sixteen to eighteen percent of frame height, "
        "top margin about seventeen percent so the top of head is well below the top of the frame, single person, one face only"
    )
    return {
        "shot_id": "SIT_DOWN",
        "episode": 1,
        "cast": ["林修"],
        "speakers": [],
        "listeners": [],
        "speaker": "",
        "location": "办公室",
        "framing": "中全景",
        "performance_type": "action_stand_sit_no_dialogue",
        "scene_need": "stand_up_sit_down",
        "shot_size": "medium_full",
        "dialogue_mode": "offscreen_voiceover",
        "audio_policy": "discard_h3_mux_fitted_voiceover",
        "gesture_level": "medium",
        "needs_lipsync": False,
        "lipsync_target": None,
        "composition_layout": "center:林修",
        "continuity": {
            "screen_direction": "in_place",
            "from_shot": "",
            "to_shot": "",
            "position_match": "already seated at center mark, holds seated posture and stays centered",
        },
        "start_pose_en": (
            "wide medium-full shot, sitting on an office chair, full body and feet visible, subject small in the frame, "
            "face height about sixteen to eighteen percent of frame height, top margin about seventeen percent so the top of "
            "head is well below the top of the frame, a young man with glasses in a dark gray suit is already seated upright "
            "on the chair, hands resting on his thighs, shoulders relaxed, settled posture"
        ),
        "end_pose_en": (
            "the man holds the same comfortable seated posture on the chair, body upright, hands still resting on the thighs, "
            "top of head well inside the frame, face about fifteen to twenty percent of frame height, framing and subject "
            "scale match the first frame, subject size unchanged"
        ),
        "body_motion_en": (
            "0-2.5s the man stays seated in the chair at the same mark and the same distance from the camera, keeps the same "
            "posture and the same body height, relaxes his shoulders, leans slightly forward and makes a small adjustment of "
            "his hands on the thighs, natural breathing, subtle eye movement, feet stay still; "
            "head stays inside the frame, framing and subject scale match the first frame, anatomically correct limbs, no lip movement"
        ),
        "camera_motion_en": "static locked-off camera, fixed shot, no camera movement",
        "action_desc_en": ade,
        "visual": (
            "中全景偏宽，林修坐在昏暗办公室的椅子上，全身与双脚入画，人物较小位于画面中央，周围可见办公室地面与背景，"
            "身体保持直立，双手自然放在大腿上，肩膀放松，头脚都在画面内，头顶留白约百分之十七，"
            "脸部约占画面高度百分之十六到十八，穿深灰色西装，椅子可见，冷色吊灯，办公室背景可见。"
        ),
        "prompt": (
            "中全景，林修已经坐稳在昏暗办公室的椅子上，身体保持直立，双手放在大腿上，保持坐姿，"
            "只做轻微前倾、肩膀放松和手部小幅调整，构图与首帧一致、人物大小不变，人物嘴唇不动。"
        ),
        "dialogue": "",
        "voiceover_text": "我需要冷静一下。",
        "emotion": "疲惫",
        "target_sec": 3.0,
        "ambient_sfx": "椅子轻响、办公室空调低鸣",
        "tts_emotion": "疲惫",
        "tts_text": "我需要冷静一下。",
    }


def _shot_stand_up() -> dict:
    # 改版：不再生成坐→站完整起身位移，改为“已站定的站姿状态镜头”
    # （首帧直接站好，只做站姿小幅微动作 + 画外音，不做起身过渡）。
    ade = (
        "wide medium-full shot, standing upright beside an office chair, full body and feet visible, subject small in the frame, "
        "a young man with glasses in a dark gray suit is already standing upright on the spot in a dim office, "
        "weight balanced, hands relaxed at his sides, settled posture, centered with office floor and background space around him, "
        "head and feet fully inside the frame, face height about sixteen to eighteen percent of frame height, "
        "top margin about seventeen percent so the top of head is well below the top of the frame, single person, one face only"
    )
    return {
        "shot_id": "STAND_UP",
        "episode": 1,
        "cast": ["林修"],
        "speakers": [],
        "listeners": [],
        "speaker": "",
        "location": "办公室",
        "framing": "中全景",
        "performance_type": "action_stand_sit_no_dialogue",
        "scene_need": "stand_up_sit_down",
        "shot_size": "medium_full",
        "dialogue_mode": "offscreen_voiceover",
        "audio_policy": "discard_h3_mux_fitted_voiceover",
        "gesture_level": "medium",
        "needs_lipsync": False,
        "lipsync_target": None,
        "composition_layout": "center:林修",
        "continuity": {
            "screen_direction": "in_place",
            "from_shot": "",
            "to_shot": "",
            "position_match": "already standing at center mark, holds standing posture and stays centered",
        },
        "start_pose_en": (
            "wide medium-full shot, standing upright beside an office chair, full body and feet visible, subject small in the frame, "
            "face height about sixteen to eighteen percent of frame height, top margin about seventeen percent so the top of "
            "head is well below the top of the frame, a young man with glasses in a dark gray suit is already standing upright "
            "on the spot, weight balanced, hands relaxed at his sides, settled posture"
        ),
        "end_pose_en": (
            "the man holds the same upright standing posture at the center mark, arms relaxed at his sides, "
            "top of head well inside the frame, face about fifteen to twenty percent of frame height, framing and subject "
            "scale match the first frame, subject size unchanged"
        ),
        "body_motion_en": (
            "0-2.5s the man stays standing on the spot at the same mark and the same distance from the camera, keeps the same "
            "posture and the same body height, shifts his weight slightly, relaxes his shoulders and adjusts one hand at his side, "
            "natural breathing, subtle eye movement, feet stay planted; "
            "head stays inside the frame, framing and subject scale match the first frame, anatomically correct limbs, no lip movement"
        ),
        "camera_motion_en": "static locked-off camera, fixed shot, no camera movement",
        "action_desc_en": ade,
        "visual": (
            "中全景偏宽，林修已经站定在昏暗办公室的椅子旁，全身与双脚入画，人物较小位于画面中央，周围可见办公室地面与背景，"
            "身体直立，重心平稳，双手自然垂放身侧，头脚都在画面内，头顶留白约百分之十七，"
            "脸部约占画面高度百分之十六到十八，穿深灰色西装，椅子在旁边可见，冷色吊灯，办公室背景可见。"
        ),
        "prompt": (
            "中全景，林修已经站定在昏暗办公室的椅子旁，身体直立，双手自然垂放身侧，保持站姿，"
            "只做重心轻微调整、肩膀放松和手部小幅动作，构图与首帧一致、人物大小不变，人物嘴唇不动。"
        ),
        "dialogue": "",
        "voiceover_text": "不能再等了。",
        "emotion": "决绝",
        "target_sec": 3.0,
        "ambient_sfx": "椅子轻响、办公室空调低鸣",
        "tts_emotion": "决绝",
        "tts_text": "不能再等了。",
    }


def _shot_turn_around() -> dict:
    ade = (
        "medium full shot, knees-up framing, a young man with glasses in a dark gray suit stands in the middle "
        "of a dim office, body angled half away from the camera with his head starting to turn back, "
        "arms relaxed at his sides, clear space around his body for the pivot, cold hanging lamp light, "
        "office background visible, single person, one face only"
    )
    return {
        "shot_id": "WALK_02",
        "episode": 1,
        "cast": ["林修"],
        "speakers": [],
        "listeners": [],
        "speaker": "",
        "location": "办公室",
        "framing": "中全景",
        "performance_type": "action_turn_no_dialogue",
        "scene_need": "turn_around",
        "shot_size": "medium_full",
        "dialogue_mode": "offscreen_voiceover",
        "audio_policy": "discard_h3_mux_fitted_voiceover",
        "gesture_level": "full_body",
        "needs_lipsync": False,
        "lipsync_target": None,
        "composition_layout": "center:林修",
        "continuity": {
            "screen_direction": "in_place",
            "from_shot": "",
            "to_shot": "",
            "position_match": "stays at center mark, turns from half-away to facing the camera-left direction",
        },
        "start_pose_en": (
            "medium full shot, knees-up framing, a young man with glasses in a dark gray suit stands in the middle "
            "of a dim office, body angled half away from the camera, head starting to turn, arms relaxed at the sides, "
            "clear space around the body for the pivot"
        ),
        "end_pose_en": (
            "the man has completed the turn and now faces the new direction toward the left side of the frame, body squared, "
            "arms relaxed, staying at the same center position in frame, knees-up framing preserved"
        ),
        "body_motion_en": (
            "0-2s the man turns around in place with a natural pivot of shoulders, hips and feet, arms relaxed, "
            "ending facing the new direction, anatomically correct limbs; no lip movement"
        ),
        "camera_motion_en": "static locked-off camera, fixed shot, no camera movement",
        "action_desc_en": ade,
        "visual": (
            "中全景膝上入画：林修站在昏暗办公室中央，穿深灰色西装，身体侧背向镜头、头开始转回，"
            "双臂自然垂放，身体周围留出转身空间，冷色吊灯，办公室背景可见。"
        ),
        "prompt": (
            "中全景，林修在昏暗办公室中原地转身，从侧背朝向转为面向新的方向，只转一次身，"
            "肩膀和双脚自然转动，人物嘴唇不动。"
        ),
        "dialogue": "",
        "voiceover_text": "身后，忽然传来一阵响动。",
        "emotion": "紧张、焦虑",
        "target_sec": 3.0,
        "ambient_sfx": "办公室空调低鸣、衣料摩擦声",
        "tts_emotion": "紧张、焦虑",
        "tts_text": "身后，忽然传来一阵响动。",
    }


def _shot_stand_step() -> dict:
    ade = (
        "medium full shot, knees-up framing, a young man with glasses in a dark gray suit sits on a chair in a dim "
        "office, hands resting on his thighs, torso leaning forward about to stand up, feet planted on the floor, "
        "clear space above his head and floor space ahead, cold hanging lamp light, office background visible, "
        "single person, one face only"
    )
    return {
        "shot_id": "WALK_03",
        "episode": 1,
        "cast": ["林修"],
        "speakers": [],
        "listeners": [],
        "speaker": "",
        "location": "办公室",
        "framing": "中全景",
        "performance_type": "action_stand_sit_no_dialogue",
        "scene_need": "stand_up_sit_down",
        "shot_size": "medium_full",
        "dialogue_mode": "offscreen_voiceover",
        "audio_policy": "discard_h3_mux_fitted_voiceover",
        "gesture_level": "full_body",
        "needs_lipsync": False,
        "lipsync_target": None,
        "composition_layout": "center:林修",
        "continuity": {
            "screen_direction": "in_place",
            "from_shot": "",
            "to_shot": "",
            "position_match": "starts seated center, rises to standing in place at the same mark, stays centered",
        },
        "start_pose_en": (
            "medium full shot, knees-up framing, a young man with glasses in a dark gray suit sits on a chair in a dim "
            "office, hands resting on his thighs, torso leaning slightly forward ready to rise, feet planted on the floor, "
            "clear space above the head for standing up"
        ),
        "end_pose_en": (
            "the man has risen to standing upright in place at the same center mark, body upright, arms relaxed at his sides, "
            "knees-up framing with full legs visible"
        ),
        "body_motion_en": (
            "0-1s the man leans forward from the chair, hands pressing on the knees; "
            "1-3s pushes up smoothly to standing upright in place at the same distance from the camera, arms relaxed, "
            "anatomically correct hands and limbs; no lip movement"
        ),
        "camera_motion_en": "static locked-off camera, fixed shot, no camera movement",
        "action_desc_en": ade,
        "visual": (
            "中全景膝上入画：林修坐在昏暗办公室的椅子上，穿深灰色西装，双手放在大腿上，身体微微前倾准备起身，"
            "双脚踩地，头顶上空留出空间，冷色吊灯，办公室背景可见。"
        ),
        "prompt": (
            "中全景，林修从椅子上起身，身体前倾双手撑膝，随后原地站直，全程与镜头保持同一距离，手臂自然放松，"
            "人物嘴唇不动。"
        ),
        "dialogue": "",
        "voiceover_text": "不能再等了，现在就过去。",
        "emotion": "决绝",
        "target_sec": 4.0,
        "ambient_sfx": "椅子摩擦声、脚步声",
        "tts_emotion": "决绝",
        "tts_text": "不能再等了，现在就过去。",
    }


WALK_SHOTS = {
    "walk_in": _shot_walk_in,
    "turn_around": _shot_turn_around,
    "stand_step": _shot_stand_step,
    "walk_out": _shot_walk_out,
    "sit_down": _shot_sit_down,
    "stand_up": _shot_stand_up,
}


def _flux_prompt_walk(shot: dict) -> str:
    from app.video.prompt_guard import sanitize_visual_prompt

    blob = " ".join(str(shot.get(k) or "") for k in ("action_desc_en", "start_pose_en", "visual", "prompt")).lower()
    parts = [
        shot["action_desc_en"],
        shot.get("start_pose_en", ""),
        f"cast look: {CAST_LOOK[shot['cast'][0]]}",
        "lifelike eyes with catchlights, natural blinking, subtle micro-expressions, tense determined expression: "
        "steady composed gaze, tightened brow, lips pressed thin",
        (
            (
                "wide medium-full shot, sitting on an office chair, full body and feet visible, subject small in the frame, "
                "face height about sixteen to eighteen percent of frame height, top margin about seventeen percent so the top "
                "of head is well below the top of the frame, not a close-up, camera fixed, settled seated posture"
                if ("sit" in blob or "坐" in blob or "seated" in blob)
                else "wide medium-full shot, standing upright beside an office chair, full body and feet visible, subject small "
                "in the frame, face height about sixteen to eighteen percent of frame height, top margin about seventeen percent "
                "so the top of head is well below the top of the frame, not a close-up, camera fixed, settled standing posture"
            )
            if str(shot.get("scene_need") or "") == "stand_up_sit_down"
            else "medium full shot with full figure and floor space visible, face about fifteen to twenty percent of frame height, "
            "not a close-up, camera fixed, clear space for one or two steps"
        ),
        "match the locked scene environment and lighting, one continuous real location, only one person in frame, one face only",
    ]
    from performance_ab_test import STYLE_SUFFIX

    text = ", ".join(p for p in parts if p) + ", " + STYLE_SUFFIX
    return sanitize_visual_prompt(text) or text


def prepare_case(case: str, *, force: bool = False, tts_engine: str = "") -> dict:
    if case not in WALK_SHOTS:
        raise SystemExit(f"unknown walk case: {case}")
    shot = WALK_SHOTS[case]()
    d = WALK_ROOT / case
    d.mkdir(parents=True, exist_ok=True)
    sb = d / "storyboard.png"
    wav = d / "voice.wav"

    swap_info: dict = {}
    if force or not sb.is_file():
        from app.video import face_swap
        from app.video.flux_adapter import generate_flux_t2i_comfy
        from app.video.vision_guard import identity_gate, inspect_image, repair_first_frame_identity

        expected = 1
        name = shot["cast"][0]
        base_seed = abs(hash(case)) % (2**31 - 1)
        guard, idgate, res, swap_info = {}, {}, {}, {}
        face_refs = [{"name": name, "path": str(REF[name])}]
        accepted = False
        for attempt in range(4):
            seed = (base_seed + attempt * 7919) % (2**31 - 1)
            res = generate_flux_t2i_comfy(
                sb, prompt=_flux_prompt_walk(shot), seed=seed, width=1344, height=768, steps=4
            )
            sw = face_swap.swap_faces_in_image(
                sb,
                swaps=[{"ref_path": REF[name], "input_faces_index": 0, "name": name, "face_id": f"face_{name}"}],
                tag=f"walk_{case}",
            )
            swap_info = {
                "route": "flux-t2i-react-single",
                "face_swap_applied": bool(sw.get("ok")),
                "face_swap": sw,
            }
            guard = inspect_image(sb, expected_faces=expected)
            if not guard.get("ok"):
                print(f"[{case}] guard reject attempt {attempt+1}: {guard.get('reasons')} faces={guard.get('faces')}", flush=True)
                continue
            idgate = identity_gate(sb, face_refs)
            if idgate.get("checked") and not idgate.get("ok"):
                print(f"[{case}] identity reject attempt {attempt+1}: {idgate.get('reasons')} min={idgate.get('min_score')}", flush=True)
                idgate_fix = repair_first_frame_identity(sb, face_refs)
                idgate = idgate_fix
                swap_info["identity_repair"] = {
                    "ok": bool(idgate_fix.get("ok")),
                    "repaired": bool(idgate_fix.get("repaired")),
                    "min_score": idgate_fix.get("min_score"),
                }
            if idgate.get("checked") and not idgate.get("ok"):
                continue
            # 首帧构图硬闸：走位镜头脸占屏必须 >=15%（太小会掉身份），且头顶要有留白
            # （实测首帧头贴画顶时 H3 会把人物缩小成远景，脸高掉到 7%）。
            assigned = idgate.get("assigned") or []
            face_ratios = [float(a.get("face_height_ratio") or 0.0) for a in assigned]
            # 坐姿/站姿状态镜头（已坐稳/已站定，无垂直位移过渡）仍要求较大头顶留白和适中脸高，
            # 避免 H3 自行放大人物/把头顶推到画外。
            # 放宽档（2026-12-17 确认）：脸高 0.155–0.195、头顶留白 ≥0.16，避免无限抽卡。
            fh_min = 0.155 if case in ("sit_down", "stand_up") else 0.15
            fh_max = 0.195 if case in ("sit_down", "stand_up") else 0.21
            top_min = 0.16 if case in ("sit_down", "stand_up") else 0.13
            if face_ratios and max(face_ratios) < fh_min:
                print(
                    f"[{case}] face too small attempt {attempt+1}: face_h_ratio={max(face_ratios):.3f} < {fh_min}",
                    flush=True,
                )
                continue
            if face_ratios and max(face_ratios) > fh_max:
                print(
                    f"[{case}] face too large attempt {attempt+1}: face_h_ratio={max(face_ratios):.3f} > {fh_max}",
                    flush=True,
                )
                continue
            headroom_ok = True
            for a in assigned:
                bb = a.get("bbox") or [0, 0, 0, 0]
                top_ratio = float(bb[1]) / 768.0
                if top_ratio < top_min:
                    print(
                        f"[{case}] head too close to top attempt {attempt+1}: face_top_ratio={top_ratio:.3f} < {top_min}",
                        flush=True,
                    )
                    headroom_ok = False
                    break
            if not headroom_ok:
                continue
            accepted = True
            break
        if not accepted or not guard.get("ok") or (idgate.get("checked") and not idgate.get("ok")):
            raise RuntimeError(
                f"{case} 首帧硬闸未通过：guard={guard.get('reasons')} identity={idgate.get('reasons')} min={idgate.get('min_score')}"
            )
        swap_info["guard"] = guard
        swap_info["identity_gate"] = idgate
        (d / "storyboard.meta.json").write_text(
            json.dumps({"res": {k: v for k, v in res.items() if k not in {"face_swap"}}, **swap_info}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    tts_meta: dict = {"reused": True}
    if force or not wav.is_file():
        from app.video.h3_frames import plan_frames
        from app.video.local_tts import synthesize_tts

        text = shot.get("tts_text") or shot.get("voiceover_text") or shot.get("dialogue") or ""
        seconds = float(plan_frames(float(shot.get("target_sec") or 3.0))["seconds"])
        tts_meta = synthesize_tts(
            wav,
            text=text,
            seconds=seconds,
            voice=VOICE[shot["cast"][0]],
            emotion=shot.get("tts_emotion") or shot.get("emotion") or "",
            engine=(tts_engine or None),
        )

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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["prepare", "show"])
    ap.add_argument("--cases", default="walk_in,turn_around,stand_step")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--tts", default="")
    args = ap.parse_args()
    cases = [c.strip() for c in args.cases.split(",") if c.strip()]
    if args.cmd == "prepare":
        for c in cases:
            print(json.dumps(prepare_case(c, force=args.force, tts_engine=args.tts), ensure_ascii=False))
    else:
        for c in cases:
            d = WALK_ROOT / c
            print(json.dumps({"case": c, "files": sorted(p.name for p in d.glob("*"))}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

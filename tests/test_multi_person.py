"""多人同框：构图归一、多脸绑定、说话人分工、H3 嘴型约束。"""

from __future__ import annotations

import unittest

from app.video.engine_schedule import MISSING, enforce_shot_list, stamp_shot_assets
from app.video.multi_person import (
    COMP_OTS,
    COMP_WIDE,
    h3_mouth_constraint,
    is_multi_person,
    pick_speaker,
    split_multi_speaker_shot,
)
from app.video.prompt_en import has_cjk

LOCKS = {
    "characters": [
        {"name": "李明", "face_id": "face_李明", "voice_id": "v_liming"},
        {"name": "苏娜", "face_id": "face_苏娜", "voice_id": "v_suna"},
        {"name": "王总", "face_id": "face_王总", "voice_id": "v_wang"},
    ],
    "locations": [{"name": "办公室", "scene_id": "scene_office", "id": "scene_office"}],
}


def _stamp(shot: dict) -> dict:
    return stamp_shot_assets(dict(shot), locks=LOCKS)


class MultiPersonCompositionTests(unittest.TestCase):
    def test_two_person_closeup_is_demoted_to_ots(self):
        sh = _stamp(
            {
                "cast": ["李明", "苏娜"],
                "location": "办公室",
                "framing": "特写",
                "action_desc_en": "office desk, close-up, solo, Li Ming sitting",
                "target_sec": 6,
            }
        )
        self.assertTrue(sh["is_multi_person"])
        self.assertEqual(sh["composition"], COMP_OTS)
        self.assertNotIn("特写", sh["framing"])
        self.assertNotIn("近景", sh["framing"])
        self.assertEqual(sh["face_swap_required"], True)
        self.assertNotIn("high_risk_closeup", sh)
        ade = sh["action_desc_en"].lower()
        self.assertIn("over-the-shoulder shot", ade)
        self.assertNotIn("solo", ade)
        self.assertNotIn("close-up", ade)
        # 两张脸都要绑定，不能只认一张
        self.assertEqual(sh["face_ids"], ["face_李明", "face_苏娜"])
        self.assertFalse(has_cjk(sh["action_desc_en"]), sh["action_desc_en"])

    def test_group_shot_uses_wide_group_token(self):
        sh = _stamp(
            {
                "cast": ["李明", "苏娜", "王总"],
                "location": "办公室",
                "framing": "近景",
                "action_desc_en": "meeting room, three colleagues",
                "target_sec": 6,
            }
        )
        self.assertEqual(sh["composition"], COMP_WIDE)
        self.assertIn("中远景", sh["framing"])
        self.assertIn("wide shot", sh["action_desc_en"].lower())
        self.assertEqual(len(sh["face_ids"]), 3)

    def test_single_person_unchanged(self):
        sh = _stamp(
            {
                "cast": ["李明"],
                "location": "办公室",
                "framing": "特写",
                "dialogue": "你好。",
                "action_desc_en": "office desk, Li Ming speaking",
                "target_sec": 6,
            }
        )
        self.assertFalse(sh["is_multi_person"])
        self.assertEqual(sh["framing"], "特写")
        self.assertNotIn("over-the-shoulder shot", sh["action_desc_en"].lower())


class MultiPersonVoiceTests(unittest.TestCase):
    def test_voice_goes_to_actual_speaker_not_cast_zero(self):
        sh = _stamp(
            {
                "cast": ["李明", "苏娜"],
                "location": "办公室",
                "framing": "中景",
                "dialogue": "苏娜：你终于来了。",
                "action_desc_en": "over-the-shoulder shot, two people talking",
                "target_sec": 6,
            }
        )
        self.assertEqual(sh["speaker"], "苏娜")
        self.assertEqual(sh["voice_id"], "v_suna")
        self.assertEqual(sh["voice_ids"], ["v_suna"])
        self.assertEqual(sh["silent_cast"], ["李明"])
        self.assertEqual(sh["silent_voice_ids"], ["v_liming"])
        self.assertIn("listening silently with mouth closed", sh["action_desc_en"])

    def test_silent_multi_person_shot_gets_no_voice(self):
        sh = _stamp(
            {
                "cast": ["李明", "苏娜"],
                "location": "办公室",
                "framing": "中景",
                "dialogue": "",
                "action_desc_en": "two people facing each other, silent standoff",
                "target_sec": 6,
            }
        )
        self.assertTrue(sh["is_multi_person"])
        self.assertTrue(is_multi_person(sh))
        self.assertFalse(sh.get("voice_id"))

    def test_h3_constraint_forbids_two_mouths(self):
        clause = h3_mouth_constraint(
            {"cast": ["李明", "苏娜"], "dialogue": "李明：你来了。"}
        )
        self.assertIn("speaking", clause)
        self.assertIn("silent", clause)
        self.assertIn("mouth tightly closed", clause)
        self.assertEqual(pick_speaker({"cast": ["李明", "苏娜"], "dialogue": "李明：你来了。"}), "李明")


class MultiSpeakerSplitTests(unittest.TestCase):
    def test_one_shot_two_speakers_split_per_speaker(self):
        pieces = split_multi_speaker_shot(
            {
                "shot_id": "E01_05",
                "cast": ["李明", "苏娜"],
                "dialogue": "李明：你来了。苏娜：嗯。",
                "target_sec": 6,
                "action_desc_en": "two people talking",
            }
        )
        self.assertEqual(len(pieces), 2)
        self.assertEqual(pieces[0]["speaker"], "李明")
        self.assertEqual(pieces[1]["speaker"], "苏娜")
        self.assertEqual(pieces[0]["silent_cast"], ["苏娜"])
        self.assertEqual(pieces[1]["silent_cast"], ["李明"])
        self.assertEqual(pieces[1]["dialogue_beats"], ["苏娜：嗯。"])

    def test_cast_expanded_from_two_speaker_dialogue(self):
        # 导演写漏 cast：cast 只有李明，台词里两个人在说 → 自动补成多人同框
        shots = enforce_shot_list(
            [
                {
                    "shot_id": "E01_03",
                    "cast": ["李明"],
                    "location": "办公室",
                    "framing": "中景",
                    "dialogue": "李明：走。苏娜：等一下。",
                    "action_desc_en": "office desk, two people",
                    "target_sec": 6,
                }
            ],
            locks=LOCKS,
        )
        self.assertEqual(len(shots), 2)
        for sh in shots:
            self.assertEqual(sh["cast"], ["李明", "苏娜"])
            self.assertTrue(sh["is_multi_person"])
            self.assertEqual(len(sh["face_ids"]), 2)
        self.assertEqual(shots[0]["voice_id"], "v_liming")
        self.assertEqual(shots[1]["voice_id"], "v_suna")
        self.assertIn("mouth closed", shots[1]["action_desc_en"])

    def test_enforce_shot_list_splits_then_binds(self):
        shots = enforce_shot_list(
            [
                {
                    "shot_id": "E01_07",
                    "cast": ["李明", "苏娜"],
                    "location": "办公室",
                    "framing": "过肩中景",
                    "dialogue": "李明：走。苏娜：等一下。",
                    "action_desc_en": "over-the-shoulder shot, two people talking",
                    "target_sec": 6,
                }
            ],
            locks=LOCKS,
        )
        self.assertEqual(len(shots), 2)
        for sh in shots:
            self.assertTrue(sh["is_multi_person"])
            self.assertEqual(sh["composition"], COMP_OTS)
            self.assertIn("over-the-shoulder shot", sh["action_desc_en"].lower())


class MultiPersonImagePromptTests(unittest.TestCase):
    def test_flux_prompt_drops_solo_and_keeps_two_people(self):
        from app.video.flux_adapter import compose_flux_multiperson_prompt

        out = compose_flux_multiperson_prompt(
            "solo, 1 character only, single person, modern office desk, Li Ming talking",
            count=2,
        )
        low = out.lower()
        self.assertNotIn("solo", low)
        self.assertNotIn("1 character only", low)
        self.assertIn("two people in the same frame", low)

    def test_reactor_missing_gives_install_hint(self):
        from app.video import face_swap

        if face_swap.face_swap_available():
            self.skipTest("本机已装 ReActor")
        with self.assertRaises(RuntimeError) as cm:
            face_swap.build_reactor_workflow(image_name="a.png", swaps=[])
        self.assertIn("ReActor", str(cm.exception))

    def test_reactor_workflow_chains_two_swaps(self):
        from unittest import mock

        from app.video import face_swap

        fake = {
            "node": "ReActorFaceSwap",
            "info": {
                "input": {
                    "required": {
                        "enabled": ["BOOLEAN", {"default": True}],
                        "input_image": ["IMAGE"],
                        "source_image": ["IMAGE"],
                        "face_model": [["inswapper_128.onnx"]],
                        "facedetection": [["retinaface_resnet50"]],
                        "face_restore": [["none", "codeformer-v0.1.0.pth"]],
                        "face_restore_visibility": ["FLOAT", {"default": 1.0}],
                        "codeformer_weight": ["FLOAT", {"default": 0.5}],
                        "detect_gender_input": [["no", "female", "male"]],
                        "detect_gender_source": [["no", "female", "male"]],
                        "input_faces_index": ["STRING", {"default": "0"}],
                        "source_faces_index": ["STRING", {"default": "0"}],
                        "console_log_level": ["INT", {"default": 1}],
                    }
                }
            },
        }
        with mock.patch.object(face_swap, "reactor_info", return_value=fake):
            wf = face_swap.build_reactor_workflow(
                image_name="flux.png",
                swaps=[
                    {"source_name": "a.png", "input_faces_index": 0},
                    {"source_name": "b.png", "input_faces_index": 1},
                ],
            )
        self.assertEqual(wf["21"]["class_type"], "ReActorFaceSwap")
        self.assertEqual(wf["21"]["inputs"]["input_image"], ["10", 0])
        self.assertEqual(wf["21"]["inputs"]["source_image"], ["11", 0])
        # 第二张脸接在第一张的换脸结果后面，各自替换不同的脸位
        self.assertEqual(wf["22"]["inputs"]["input_image"], ["21", 0])
        self.assertEqual(wf["22"]["inputs"]["source_image"], ["12", 0])
        self.assertEqual(wf["21"]["inputs"]["input_faces_index"], "0")
        self.assertEqual(wf["22"]["inputs"]["input_faces_index"], "1")
        self.assertEqual(wf["90"]["inputs"]["images"], ["22", 0])

    def test_opt_variant_forces_left_right_order(self):
        """OTS 里前景大脸更大，基础版默认 large-small 会把脸位排错。"""
        from unittest import mock

        from app.video import face_swap

        fake = {
            "node": "ReActorFaceSwapOpt",
            "info": {
                "input": {
                    "required": {
                        "enabled": ["BOOLEAN", {"default": True}],
                        "input_image": ["IMAGE"],
                        "swap_model": [["inswapper_128.onnx"]],
                        "facedetection": [["retinaface_resnet50"]],
                        "face_restore_model": [["none", "GFPGANv1.4.pth"]],
                        "face_restore_visibility": ["FLOAT", {"default": 1.0}],
                        "codeformer_weight": ["FLOAT", {"default": 0.5}],
                    },
                    "optional": {
                        "source_image": ["IMAGE"],
                        "face_model": ["FACE_MODEL"],
                        "options": ["OPTIONS"],
                        "face_boost": ["FACE_BOOST"],
                    },
                }
            },
        }
        with mock.patch.object(face_swap, "reactor_info", return_value=fake):
            wf = face_swap.build_reactor_workflow(
                image_name="flux.png",
                swaps=[
                    {"source_name": "a.png", "input_faces_index": 0},
                    {"source_name": "b.png", "input_faces_index": 1},
                ],
            )
        self.assertEqual(wf["21"]["class_type"], "ReActorFaceSwapOpt")
        # 每步一个 ReActorOptions，且排序固定 left-right（= cast 顺序）
        self.assertEqual(wf["31"]["class_type"], "ReActorOptions")
        self.assertEqual(wf["31"]["inputs"]["input_faces_order"], "left-right")
        self.assertEqual(wf["31"]["inputs"]["input_faces_index"], "0")
        self.assertEqual(wf["32"]["inputs"]["input_faces_index"], "1")
        self.assertEqual(wf["21"]["inputs"]["options"], ["31", 0])
        self.assertEqual(wf["22"]["inputs"]["options"], ["32", 0])
        self.assertEqual(wf["21"]["inputs"]["source_image"], ["11", 0])
        self.assertEqual(wf["22"]["inputs"]["input_image"], ["21", 0])


class MultiPersonCastTests(unittest.TestCase):
    def test_missing_cast_does_not_count_as_person(self):
        sh = _stamp(
            {
                "cast": ["李明", "查无此人", MISSING],
                "location": "办公室",
                "framing": "中景",
                "action_desc_en": "office desk",
                "target_sec": 6,
            }
        )
        # 只有一个真实角色 → 不算多人，仍按单人锁脸
        self.assertFalse(sh["is_multi_person"])
        self.assertIn(MISSING, sh["cast"])


if __name__ == "__main__":
    unittest.main()

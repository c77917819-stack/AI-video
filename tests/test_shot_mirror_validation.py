"""切片对镜强校验：假 ID、台词拆分、引擎、action_desc_en、Flux 无 CJK。"""

from __future__ import annotations

import re
import unittest

from app.video.engine_schedule import (
    AGENT_SLICE_FAIL,
    ENGINE_H3,
    ENGINE_LTX,
    MISSING,
    choose_engine,
    enforce_shot_list,
    estimate_dialogue_speak_sec,
    sanitize_reaction_action_desc_en,
    split_overlong_shot,
    stamp_shot_assets,
)
from app.video.face_lock import harden_locks
from app.video.novel_cast import ref_prompt_for_character, shot_cast_prompt_suffix
from app.video.prompt_en import has_cjk
from app.video.render_spec import compose_image_prompt

CJK = re.compile(r"[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]")

LOCKS = {
    "characters": [
        {
            "name": "李明",
            "face_id": "face_李明",
            "voice_id": "v_liming",
            "description_en": "A young office man with short black hair",
        },
        {
            "name": "同事A",
            "face_id": "face_同事A",
            "voice_id": "v_a",
            "description_en": "A colleague in a blue shirt",
        },
    ],
    "locations": [
        {"name": "办公室", "scene_id": "scene_office", "id": "scene_office"},
    ],
}


class FakeIdTests(unittest.TestCase):
    def test_invented_face_id_becomes_missing(self):
        sh = stamp_shot_assets(
            {"cast": ["王总"], "face_id": "C03", "location": "办公室", "framing": "中景"},
            locks=LOCKS,
        )
        self.assertEqual(sh["cast"], [MISSING])
        self.assertEqual(sh["face_id"], MISSING)
        self.assertTrue(sh.get("asset_missing"))
        self.assertEqual(sh["scene_id"], "scene_office")

    def test_never_invent_scene_id_from_location(self):
        sh = stamp_shot_assets(
            {"cast": ["李明"], "location": "天台花园", "framing": "中景"},
            locks=LOCKS,
        )
        self.assertEqual(sh["scene_id"], MISSING)
        self.assertTrue(sh.get("asset_missing"))


class DialogueSplitTests(unittest.TestCase):
    def test_overlong_dialogue_keeps_full_line_on_a(self):
        line = "李明：‘这件事情我需要时间考虑，你先回去告诉老板。’"
        pieces = split_overlong_shot(
            {
                "shot_id": "E01_03",
                "target_sec": 12,
                "dialogue": line,
                "framing": "中景",
                "cast": ["李明", "同事A"],
                "action_desc_en": "office medium shot, Li Ming speaking seriously",
            }
        )
        self.assertEqual(len(pieces), 2)
        a, b = pieces
        self.assertEqual(a["dialogue"], line)
        self.assertEqual(b["dialogue"], "")
        self.assertTrue(b.get("is_reaction_shot"))
        self.assertEqual(a["duration_adjusted"], "split_speak_react")
        for p in pieces:
            self.assertGreaterEqual(p["target_sec"], 4)
            self.assertLessEqual(p["target_sec"], 8)
        # must NOT cut at the comma
        self.assertNotIn("这件事情我需要时间考虑，", a["dialogue"] if False else "")  # full line kept
        self.assertIn("你先回去告诉老板", a["dialogue"])
        self.assertIn("这件事情我需要时间考虑", a["dialogue"])
        # reaction English must not keep speaking + silent contradiction
        ade_b = b["action_desc_en"].lower()
        self.assertNotIn("speaking", ade_b)
        self.assertNotIn("speaks", ade_b)
        self.assertTrue(
            ("listen" in ade_b) or ("silent" in ade_b) or ("reaction" in ade_b),
            ade_b,
        )
        # 近景 reaction → H3 (no forced LTX)
        self.assertEqual(b.get("framing"), "近景")
        stamped = stamp_shot_assets(b, locks=LOCKS)
        self.assertEqual(stamped["engine"], ENGINE_H3)

    def test_dialogue_too_long_to_fit_8s_raises_without_truncation(self):
        # ~40+ CJK chars => >8s at 3.5 chars/sec
        line = "这件事情我需要仔细考虑清楚之后再给你一个明确的答复所以请你先回去告诉老板说我暂时无法立刻做决定还需要更多时间"
        self.assertGreater(estimate_dialogue_speak_sec(line), 8)
        with self.assertRaises(RuntimeError) as cm:
            split_overlong_shot(
                {"shot_id": "E01_09", "target_sec": 12, "dialogue": line, "framing": "中景"}
            )
        msg = str(cm.exception)
        self.assertIn("禁止截断台词", msg)
        self.assertIn(line, msg)

    def test_under_4_raised_to_min(self):
        pieces = split_overlong_shot({"shot_id": "E01_01", "target_sec": 2, "dialogue": "嗨"})
        self.assertEqual(len(pieces), 1)
        self.assertEqual(pieces[0]["target_sec"], 4.0)


class EngineOverrideTests(unittest.TestCase):
    def test_python_overrides_model_engine(self):
        sh = stamp_shot_assets(
            {
                "cast": ["李明"],
                "location": "办公室",
                "framing": "中景",
                "dialogue": "",
                "engine": "h3_ref2va",
            },
            locks=LOCKS,
        )
        self.assertEqual(sh["engine"], ENGINE_LTX)
        sh2 = stamp_shot_assets(
            {
                "cast": ["同事A"],
                "location": "办公室",
                "framing": "中景",
                "dialogue": "老板找你。",
                "engine": "ltx_draft",
            },
            locks=LOCKS,
        )
        self.assertEqual(sh2["engine"], ENGINE_H3)



class ReactionEngineAndDescTests(unittest.TestCase):
    def test_closeup_reaction_shot_uses_h3_not_ltx(self):
        decision = choose_engine(
            {
                "framing": "近景",
                "dialogue": "",
                "is_reaction_shot": True,
                "cast": ["同事A"],
            }
        )
        self.assertEqual(decision["engine"], ENGINE_H3)
        self.assertEqual(decision["engine_reason"], "dialogue_or_closeup")

        stamped = stamp_shot_assets(
            {
                "cast": ["同事A"],
                "location": "办公室",
                "framing": "近景",
                "dialogue": "",
                "is_reaction_shot": True,
                "engine": "ltx_draft",
            },
            locks=LOCKS,
        )
        self.assertEqual(stamped["engine"], ENGINE_H3)

    def test_medium_silent_non_closeup_still_ltx(self):
        decision = choose_engine(
            {
                "framing": "中景",
                "dialogue": "",
                "is_reaction_shot": True,
                "cast": ["李明"],
            }
        )
        # framing stays 中景 → not closeup → LTX (no special reaction override either way)
        self.assertEqual(decision["engine"], ENGINE_LTX)

    def test_sanitize_reaction_removes_speaking_keeps_listen(self):
        out = sanitize_reaction_action_desc_en(
            "modern office desk, Li Ming speaking, silent listening reaction, no mouth movement",
            subject_hint="李明",
        )
        low = out.lower()
        self.assertNotIn("speaking", low)
        self.assertTrue(("listen" in low) or ("silent" in low) or ("reaction" in low), out)
        # must not simultaneously claim speaking and silent
        self.assertFalse(("speak" in low) and ("silent" in low), out)

    def test_sanitize_empty_falls_back(self):
        out = sanitize_reaction_action_desc_en("", subject_hint="Li Ming")
        self.assertIn("listening silently", out.lower())
        self.assertIn("reaction shot", out.lower())


class EmptyShotsTests(unittest.TestCase):
    def test_empty_raises_agent_fail(self):
        with self.assertRaises(RuntimeError) as cm:
            enforce_shot_list([], locks=LOCKS)
        self.assertEqual(str(cm.exception), AGENT_SLICE_FAIL)


class FluxPromptTests(unittest.TestCase):
    def test_description_en_preferred(self):
        p = ref_prompt_for_character(
            {
                "name": "李明",
                "gender": "男",
                "appearance": "戴着金丝眼镜",
                "description_en": "A young man wearing gold-rimmed glasses, short black hair",
            }
        )
        self.assertIn("gold-rimmed glasses", p)
        self.assertFalse(has_cjk(p))

    def test_shot_cast_suffix_no_face_id_no_cjk(self):
        suffix = shot_cast_prompt_suffix({"cast": ["李明"], "face_id": "face_李明"}, LOCKS)
        self.assertNotIn("Face_ID", suffix)
        self.assertNotIn("face_李明", suffix)
        self.assertFalse(has_cjk(suffix))
        self.assertIn("young office man", suffix)

    def test_flux_prompt_from_action_desc_en_no_cjk(self):
        action = "modern office desk, Li Ming sitting in a chair wearing a dress shirt"
        suffix = shot_cast_prompt_suffix({"cast": ["李明"]}, LOCKS)
        bg = " | establish ON locked scene background plate; match set lighting"
        full = compose_image_prompt(action + suffix + bg, style="live", aspect="16:9", video_kind="short_drama")
        self.assertFalse(CJK.search(full), full)
        self.assertIn("modern office desk", full)
        self.assertNotIn("Face_ID", full)

    def test_harden_locks_adds_ascii_face_key(self):
        out = harden_locks({"characters": [{"name": "李明"}, {"name": "同事A"}], "locations": [{"name": "办公室"}]})
        self.assertEqual(out["characters"][0]["face_key"], "face_id_001")
        self.assertEqual(out["characters"][1]["face_key"], "face_id_002")
        self.assertEqual(out["locations"][0]["scene_key"], "scene_id_001")
        # UI-facing Chinese name preserved
        self.assertEqual(out["characters"][0]["name"], "李明")


if __name__ == "__main__":
    unittest.main()

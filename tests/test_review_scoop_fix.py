"""2026-12-24 审片修正的回归测试（声音裁剪 / 水下提示词 / 情绪转折 / 童声变调）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class TrimPlanTests(unittest.TestCase):
    def test_long_speech_not_cut_tail(self) -> None:
        from scripts.h3_resident_batch import plan_trim_seconds

        # E01_S06_12：旁白 4.14s，target 4.0s → 必须延长到 >= 4.14 + 0.25
        got = plan_trim_seconds(4.0, 4.14, 124 / 24)
        self.assertGreaterEqual(got, 4.14 + 0.25 - 1e-3)
        self.assertLessEqual(got, 124 / 24)

    def test_short_speech_shrinks_to_drop_silence(self) -> None:
        from scripts.h3_resident_batch import plan_trim_seconds

        # E01_S06_08：旁白 2.26s → 收到 2.66s，而不是固定 4.0s 留 1.7s 静音
        got = plan_trim_seconds(4.0, 2.26, 124 / 24)
        self.assertAlmostEqual(got, 2.66, places=2)

    def test_never_exceeds_actual(self) -> None:
        from scripts.h3_resident_batch import plan_trim_seconds

        got = plan_trim_seconds(4.0, 4.14, 3.0)
        self.assertAlmostEqual(got, 3.0, places=2)


class H3PromptReviewTests(unittest.TestCase):
    def test_underwater_drops_conflicting_suffixes(self) -> None:
        from app.video.h3_prompt import sanitize_h3_prompt

        r = sanitize_h3_prompt(
            "水下中景，男孩潜水追鱼，水面以下光线斑驳。浅滩不深水，sharp natural brick and fabric textures。",
            has_dialogue=False,
            framing="中景",
            performance_type="action_no_dialogue",
            style_bible={
                "confirmed": True,
                "red_lines": ["浅滩不深水", "不卖惨"],
                "exec": {"h3": "natural period realism"},
            },
        )
        p = r["prompt"].lower()
        self.assertTrue(r["underwater"])
        self.assertNotIn("brick", p)
        self.assertNotIn("浅滩不深水", r["prompt"])
        self.assertIn("clear transparent water", p)
        self.assertIn("不卖惨", r["prompt"])

    def test_normal_shot_keeps_brick_guard(self) -> None:
        from app.video.h3_prompt import sanitize_h3_prompt

        r = sanitize_h3_prompt(
            "中景，男孩在河边抄网捞鱼。", has_dialogue=False, framing="中景", performance_type="action_no_dialogue"
        )
        self.assertFalse(r["underwater"])
        self.assertIn("brick and fabric", r["prompt"].lower())

    def test_no_speaking_lock_does_not_flatten_face(self) -> None:
        from app.video.h3_prompt import sanitize_h3_prompt

        r = sanitize_h3_prompt(
            "中景，男孩在河边抄网捞鱼。", has_dialogue=False, framing="中景", performance_type="action_no_dialogue"
        )
        p = r["prompt"].lower()
        self.assertNotIn("natural micro-expression", p)
        self.assertIn("closed mouth", p)

    def test_emotion_phases_injected(self) -> None:
        from app.video.h3_prompt import sanitize_h3_prompt

        r = sanitize_h3_prompt(
            "水下中景，男孩潜水追鱼。",
            has_dialogue=False,
            framing="中景",
            performance_type="action_no_dialogue",
            emotion_phases=[
                {"time": "0-1.8s", "emotion": "屏息专注", "expression_en": "brows furrowed, eyes locked on the fish"},
                {
                    "time": "1.8-4.2s",
                    "emotion": "惊喜大笑",
                    "expression_en": "eyebrows raised high, breaking into an excited open-mouthed laugh",
                },
            ],
        )
        p = r["prompt"]
        self.assertIn("two-phase emotional and action transition", p)
        self.assertIn("0-1.8s", p)
        self.assertIn("1.8-4.2s", p)
        self.assertIn("惊喜大笑", p)


class VoicePostShiftTests(unittest.TestCase):
    def test_child_shift_capped(self) -> None:
        from app.video.voice_post import effective_shift

        self.assertLessEqual(abs(effective_shift({"role_type": "child", "pitch": 0.14, "formant": 0.11})), 0.05)

    def test_updated_library_child_preset_is_gentle(self) -> None:
        import json

        idx = json.loads((ROOT / "assets" / "voice_library" / "index.json").read_text(encoding="utf-8"))
        proto = next(p for p in idx["prototypes"] if p.get("voice_id") == "vl_child_boy_8_10_naughty")
        self.assertLessEqual(abs(float(proto.get("pitch") or 0.0)), 0.03)
        self.assertLessEqual(abs(float(proto.get("formant") or 0.0)), 0.02)


class EmotionRefMapTests(unittest.TestCase):
    def test_excited_and_happy_use_different_refs(self) -> None:
        from app.video.indextts_tts import EMOTION_AUDIO_PROMPTS

        self.assertNotEqual(EMOTION_AUDIO_PROMPTS["excited"][0], EMOTION_AUDIO_PROMPTS["happy"][0])
        self.assertEqual(EMOTION_AUDIO_PROMPTS["excited"][0], "happy_high.wav")


if __name__ == "__main__":
    unittest.main(verbosity=2)

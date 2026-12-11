"""定妆 / 场景入库发给图像模型（Flux）的提示词必须是纯英文（不含中日韩字符）。"""

from __future__ import annotations

import re
import unittest

from app.video.novel_cast import prepare_character_lock, ref_prompt_for_character, scene_prompt_for_location
from app.video.prompt_en import gender_en, has_cjk, visual_en
from app.video.render_spec import VIDEO_KINDS, compose_image_prompt

CJK = re.compile(r"[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]")

CHARS = [
    {
        "name": "林晚",
        "gender": "女",
        "age": 26,
        "hair": "黑色长发",
        "appearance": "鹅蛋脸，眉眼清冷，身材纤细",
        "role": "女主角",
        "wardrobe": ["白色衬衫", "黑色西裤"],
    },
    {"name": "陈默", "gender": "男", "appearance": "剑眉，高鼻梁，身材高大", "role": "总裁"},
    {"name": "老周"},  # no traits at all → defaults
    {"name": "苏晴", "gender": "女性", "hair": "丸子头", "wardrobe": "红色连衣裙、高跟鞋"},
    {"name": "陌生角色", "appearance": "某种词典里没有的稀奇古怪描述"},
]


class CostumePromptEnglishTests(unittest.TestCase):
    def test_ref_prompt_has_no_cjk(self):
        for ch in CHARS:
            for style in ("真人", "动漫", "3D"):
                p = ref_prompt_for_character(ch, style_label=style, aspect="9:16")
                self.assertFalse(CJK.search(p), f"{ch.get('name')} / {style}: {p}")
                self.assertFalse(has_cjk(p))

    def test_stored_ref_prompt_after_lock_has_no_cjk(self):
        for ch in CHARS:
            locked = prepare_character_lock(dict(ch), None, style_label="真人", aspect="9:16")
            self.assertFalse(CJK.search(locked["ref_prompt"]), locked["ref_prompt"])

    def test_redraw_note_translated_or_dropped(self):
        p = ref_prompt_for_character({"name": "陈默"}, note="改成短发，戴眼镜")
        self.assertFalse(CJK.search(p), p)
        self.assertIn("short hair", p)
        self.assertIn("glasses", p)

    def test_composed_costume_prompt_has_no_cjk(self):
        for ch in CHARS:
            base = prepare_character_lock(dict(ch))["ref_prompt"]
            for kind in VIDEO_KINDS:
                for aspect in ("16:9", "9:16"):
                    p = compose_image_prompt(base, style="live", aspect=aspect, video_kind=kind)
                    self.assertFalse(CJK.search(p), p)

    def test_gender_mapping(self):
        self.assertEqual(gender_en("男"), "male")
        self.assertEqual(gender_en("女"), "female")
        self.assertEqual(gender_en("女性"), "female")
        self.assertIn("MUST be female woman", ref_prompt_for_character({"name": "林晚", "gender": "女"}))
        self.assertIn("MUST be male man", ref_prompt_for_character({"name": "陈默", "gender": "男"}))

    def test_visual_details_kept_in_english(self):
        p = ref_prompt_for_character(CHARS[0])
        for word in ("long black hair", "oval face", "slender figure", "white dress shirt"):
            self.assertIn(word, p)
        self.assertNotIn("林晚", p)

    def test_scene_prompt_has_no_cjk(self):
        cases = [
            ("旧码头", {"ref_prompt": "location establishing shot, 旧码头, empty set, no people"}),
            ("雨夜办公室", {"mood": "昏暗，压抑"}),
            ("林晚家客厅", {}),
            ("某个没见过的地名", {"ref_prompt": ""}),
        ]
        for name, existing in cases:
            base = scene_prompt_for_location(name, existing)
            p = compose_image_prompt(base, style="live", aspect="9:16", video_kind="short_drama")
            self.assertFalse(CJK.search(p), p)
        self.assertIn("dock", scene_prompt_for_location("旧码头", {}))

    def test_visual_en_drops_unknown_chinese(self):
        self.assertFalse(has_cjk(visual_en("稀奇古怪的词，黑色长发")))
        self.assertIn("long black hair", visual_en("稀奇古怪的词，黑色长发"))


if __name__ == "__main__":
    unittest.main()

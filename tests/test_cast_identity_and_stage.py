import unittest

from app.video.novel_cast import cast_portrait_prompt, infer_cast_structure
from app.video.prompt_guard import sanitize_visual_prompt
from app.video.doc_import import _character_stage_cards, _clean_cast_names


class CastIdentityAndStageTests(unittest.TestCase):
    def test_cast_ages_never_fall_back_to_28_male(self):
        expect = {
            "童年陈默": ("child", 10, "男", "8-10岁"),
            "二胖": ("child", 10, "男", "8-10岁"),
            "小磊": ("child", 10, "男", "8-10岁"),
            "少年陈默": ("teen", 13, "男", "13-14岁"),
            "青年陈默": ("youth", 20, "男", "20岁左右"),
            "成年陈默": ("adult", 30, "男", "30岁左右"),
            "奶奶": ("elder", 68, "女", "65-70岁"),
            "爷爷": ("elder", 71, "男", "68-75岁"),
        }
        for nm, (role, age, gender, age_range) in expect.items():
            st = infer_cast_structure({"name": nm})
            self.assertEqual(st["role_type"], role, nm)
            self.assertEqual(int(st["age"]), age, nm)
            self.assertEqual(st["gender"], gender, nm)
            self.assertEqual(st["age_range"], age_range, nm)

    def test_teen_chenmo_has_90s_hongkong_hair(self):
        st = infer_cast_structure({"name": "少年陈默"})
        self.assertIn("中长发", st["hair"])
        p = cast_portrait_prompt({"name": "少年陈默"})
        self.assertIn("13-year-old", p)
        self.assertIn("shoulder-length black hair", p)

    def test_portrait_prompt_fits_clip_budget_and_single_view(self):
        for nm in ("童年陈默", "少年陈默", "青年陈默", "成年陈默", "二胖", "小磊", "奶奶", "爷爷"):
            p = cast_portrait_prompt({"name": nm})
            self.assertLessEqual(len(p.split()), 58, nm)
            self.assertIn("one person only", p, nm)
            self.assertIn("head-and-shoulders portrait", p, nm)
            self.assertNotIn("side view", p.lower(), nm)
            self.assertNotIn("full body", p.lower(), nm)
            self.assertEqual(sanitize_visual_prompt(p).strip(), p.strip(), nm)

    def test_combo_and_placeholder_roles_cleaned(self):
        names = _clean_cast_names(["陈默", "爷爷奶奶", "爷爷", "奶奶", "朋友", "二胖", "小磊"])
        self.assertEqual(names, ["陈默", "爷爷", "奶奶", "二胖", "小磊"])

    def test_screenplay_stage_cards_carry_structured_fields(self):
        eps = [{"episode": 1, "summary": "童年陈默在村里偷瓜，二胖和小磊起哄，奶奶护孙，爷爷沉默。", "characters": ["童年陈默", "二胖", "小磊", "奶奶", "爷爷"]}]
        cards = _character_stage_cards(["陈默", "二胖", "小磊", "奶奶", "爷爷"], eps, {"protagonist": "陈默", "era": "90年代中国农村"})
        by = {c["stage_label"]: c for c in cards}
        self.assertEqual(by["二胖"]["role_type"], "child")
        self.assertEqual(int(by["二胖"]["age"]), 10)
        self.assertEqual(by["小磊"]["role_type"], "child")
        self.assertEqual(by["奶奶"]["role_type"], "elder")
        self.assertEqual(int(by["奶奶"]["age"]), 68)
        self.assertEqual(by["奶奶"]["gender"], "女")
        self.assertEqual(int(by["爷爷"]["age"]), 71)
        self.assertEqual(by["童年陈默"]["role_type"], "child")
        self.assertEqual(by["少年陈默"]["role_type"], "teen")
        self.assertNotIn("爷爷奶奶", by)


if __name__ == "__main__":
    unittest.main()

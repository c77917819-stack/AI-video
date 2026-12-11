"""集解析第三步：原文切分边界（章 > 段 > 句，绝不劈开句子）。"""

from __future__ import annotations

import re
import unittest

from app.video.crew import assign_source_text_to_episodes


def _strip_headers(source_text: str) -> str:
    return re.sub(r"^## 第\d+章 [^\n]*\n", "", source_text, flags=re.M)


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s)


def _joined(parts):
    return _norm("".join(_strip_headers(p["source_text"]) for p in parts))


class SourceSplitTests(unittest.TestCase):
    def test_prefers_paragraph_boundaries_when_fewer_chapters(self):
        paras = [f"第{p}段的第一句话在这里。第{p}段的第二句话也在这里。" for p in range(1, 7)]
        novel = {"chapters": [{"number": 1, "title": "独章", "text": "\n".join(paras)}]}
        parts = assign_source_text_to_episodes(novel, [], 3)
        self.assertEqual(len(parts), 3)
        for p in parts:
            self.assertTrue(p["source_text"], "每集都应分到原文")
            body = _strip_headers(p["source_text"]).strip()
            # 每集结尾都落在段落末尾（整段），而不是段内
            self.assertTrue(any(body.endswith(par) for par in paras), body)
            self.assertTrue(any(body.startswith(par) for par in paras), body)
        self.assertEqual(_joined(parts), _norm("".join(paras)))

    def test_never_cuts_inside_sentence(self):
        text = "他推开门。“你来了？”她问。他没有回答！为什么？答案很长" + "很长" * 30 + "。最后一句。"
        novel = {"chapters": [{"number": 1, "title": "", "text": text}]}
        starts = {0} | {m.end() for m in re.finditer(r"[。！？!?]+[”’」』]?", text)}
        for n in range(2, 9):
            parts = assign_source_text_to_episodes(novel, [], n)
            self.assertEqual(_joined(parts), _norm(text))
            for p in parts:
                body = _strip_headers(p["source_text"]).strip()
                if not body:
                    continue
                self.assertIn(body[-1], "。！？!?」”’』", f"n={n} 结尾劈开了句子: {body[-10:]}")
                pos = text.find(body)
                self.assertIn(pos, starts, f"n={n} 开头不在句首: {body[:10]}")

    def test_fewer_chapters_than_episodes_no_empty_episode(self):
        novel = {
            "chapters": [
                {
                    "number": c,
                    "title": f"章{c}",
                    "text": "\n".join(f"第{c}章第{p}段。" + "字" * 40 + "。" for p in range(1, 5)),
                }
                for c in (1, 2)
            ]
        }
        parts = assign_source_text_to_episodes(novel, [], 6)
        self.assertEqual(len(parts), 6)
        self.assertTrue(all(p["source_text"] for p in parts), [p["source_char_count"] for p in parts])
        original = _norm("".join(c["text"] for c in novel["chapters"]))
        self.assertEqual(_joined(parts), original)

    def test_sentence_that_equal_char_split_would_cut(self):
        # 旧逻辑按 len/ep_n 直接切字符，会把第二句从中间劈开
        s1 = "短句。"
        s2 = "“这是一段很长很长的对话，" + "不能被切开" * 10 + "。”"
        s3 = "结尾。"
        blob = s1 + s2 + s3
        novel = {"meta": {"synopsis": blob}}
        parts = assign_source_text_to_episodes(novel, [], 2)
        bodies = [p["source_text"].strip() for p in parts]
        self.assertEqual("".join(bodies), blob)
        for b in bodies:
            if b:
                self.assertTrue(b.endswith(("。", "”")), b[-8:])
        self.assertIn(s2, bodies[0] + "|" + bodies[1])
        self.assertTrue(any(s2 in b for b in bodies), "长对话必须完整落在某一集")

    def test_single_sentence_not_split_even_if_episode_empty(self):
        novel = {"chapters": [{"number": 1, "title": "", "text": "只有一句话没有别的内容"}]}
        parts = assign_source_text_to_episodes(novel, [], 3)
        non_empty = [p for p in parts if p["source_text"]]
        self.assertEqual(len(non_empty), 1)
        self.assertIn("只有一句话没有别的内容", non_empty[0]["source_text"])

    def test_outline_hints_used_without_duplication(self):
        novel = {"chapters": [{"number": i, "title": f"章{i}", "text": f"第{i}章正文。"} for i in range(1, 7)]}
        outline = [
            {"index": 1, "chapters": [1]},
            {"index": 2, "chapters": [2, 3, 4]},
            {"index": 3, "chapters": [5, 6]},
        ]
        parts = assign_source_text_to_episodes(novel, outline, 3)
        self.assertEqual([p["chapters"] for p in parts], [[1], [2, 3, 4], [5, 6]])

    def test_outline_hints_duplicate_chapter_falls_back_no_dup_no_loss(self):
        novel = {"chapters": [{"number": i, "title": f"章{i}", "text": f"第{i}章正文。"} for i in range(1, 5)]}
        outline = [{"index": 1, "chapters": [1, 2]}, {"index": 2, "chapters": [2, 3]}]
        parts = assign_source_text_to_episodes(novel, outline, 2)
        nums = [n for p in parts for n in p["chapters"]]
        self.assertEqual(sorted(nums), [1, 2, 3, 4])
        self.assertEqual(_joined(parts), _norm("".join(c["text"] for c in novel["chapters"])))

    def test_more_chapters_all_assigned_in_order(self):
        novel = {"chapters": [{"number": i, "title": f"章{i}", "text": f"第{i}章正文" + "字" * i + "。"} for i in range(1, 11)]}
        parts = assign_source_text_to_episodes(novel, [], 4)
        nums = [n for p in parts for n in p["chapters"]]
        self.assertEqual(nums, list(range(1, 11)))
        self.assertTrue(all(p["source_text"] for p in parts))


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""对话开书：SSE 流式解析 + 分阶段过程回显 + 卡片渐进出现 + 创建确认卡端到端测试。"""

from __future__ import annotations

import base64
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.store import Store
from app.video import project_proposal as pp

DRAMA_SCRIPT = """《我那时候也不信命》短剧剧本

主要人物：陈默
合规边界：浅滩不深水；不美化偷瓜；不展示借贷渠道/号码/平台名
道具：旧书包、塑料凉鞋、西瓜、工厂工牌、口琴

第1集 偷瓜那天
第1场 村口浅滩 日 外
画面：90年代乡村夏天，村口浅水滩，陈默卷着裤腿站在浅滩里。
旁白：我一直以为，我命里最坏的事，是那天掉进水深的地方。
动作：陈默弯腰想摸鱼，被同龄人起哄推了一把。
陈默：我没偷瓜，我就是路过。
旁白：后来我才知道，不信命的人，连解释都像在逞强。

第2场 教室 日 内
画面：教室冷灰绿墙皮，黑板斑驳。
旁白：班主任让我站起来念检讨。
陈默：我嘴硬，但我没哭。
动作：陈默强撑体面，低头抠着衣角。

第2集 进城
第1场 工厂车间 夜 内
画面：工厂灰蓝荧光灯管下，机器低鸣。
旁白：十八岁那年我进了厂，以为能挣个体面。
动作：陈默换工装，摸了摸口袋里的口琴。
陈默：再撑一个月，我就回家。

第3集 出租屋
第1场 出租屋 夜 内
画面：出租屋昏黄钨丝灯，桌上摊着账本。
旁白：出租屋的灯很黄，账本上的数字很冷。
陈默：再撑一个月，我就回家。

第4集 回来
第1场 村口浅滩 傍晚 外
画面：傍晚的浅滩泛着金光，陈默站在岸边。
旁白：我回来了，这次我不信命。
动作：陈默把旧书包放在岸边，望向远处。

主要角色阶段：陈默（童年）、陈默（少年）、陈默（青年）、陈默（成年）
"""


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


class ChatProjectProposalStreamTest(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.store = Store(self.root)
        self.chat = self.store.new_chat()
        self.files = [{"filename": "我那时候也不信命.txt", "content_base64": _b64(DRAMA_SCRIPT)}]

    def tearDown(self) -> None:
        self.td.cleanup()

    def _stream(self, files=None, text="", params=None, retry_stage=""):
        return list(
            pp.stream_proposal_events(
                self.root,
                self.store,
                chat_id=self.chat["id"],
                text=text,
                files=self.files if files is None else files,
                params=params or {"title": "我那时候也不信命"},
                retry_stage=retry_stage,
            )
        )

    def test_stream_stage_process_and_progressive_cards(self):
        evs = self._stream()
        types = [e["event"] for e in evs]
        # 过程事件：stage_start/end · skill_used · token · progress
        for must in ("stage_start", "stage_end", "skill_used", "token", "progress", "card_new", "confirm_card", "done"):
            self.assertIn(must, types, f"缺少事件类型: {must}")
        starts = [e["stage"] for e in evs if e["event"] == "stage_start"]
        self.assertEqual(
            starts,
            ["read", "identify", "skill", "episode_parse", "extract_chars", "style", "recommend", "confirm"],
        )
        skill = next(e for e in evs if e["event"] == "skill_used")
        self.assertIn("short_drama_planning.md", skill["skill"])
        self.assertIn("Qwen3", skill["model"])
        self.assertTrue(skill["stream"])
        # 卡片渐进出现：先 4 张分集主卡骨架，再角色阶段卡/场景/道具/对白/风格，最后确认卡
        cards = [e["card"] for e in evs if e["event"] == "card_new"]
        ep_cards = [c for c in cards if c["type"] == "episode_card"]
        self.assertEqual([c["episode"] for c in ep_cards], [1, 2, 3, 4])
        self.assertTrue(all(c["lazy_scenes"] for c in ep_cards))
        # 分集主卡先出骨架 card_new，再用 card_patch 增量补情绪/钩子/摘要
        patches = [e for e in evs if e["event"] == "card_patch"]
        self.assertGreaterEqual(len(patches), 4)
        self.assertTrue(all(p.get("card_id", "").startswith("ep_") for p in patches))
        self.assertTrue(all("emotion" in (p.get("patch") or {}) for p in patches))
        stage_cards = [c for c in cards if c["type"] == "character_stage_card"]
        self.assertEqual(len(stage_cards), 4)
        self.assertTrue(any(c["type"] == "style_card" for c in cards))
        # confirm_card 必须晚于所有卡片
        last_card_idx = max(i for i, e in enumerate(evs) if e["event"] == "card_new")
        confirm_idx = next(i for i, e in enumerate(evs) if e["event"] == "confirm_card")
        self.assertGreater(confirm_idx, last_card_idx)

    def test_recommendation_acceptance_case(self):
        evs = self._stream()
        p = next(e for e in evs if e["event"] == "confirm_card")["proposal"]
        self.assertEqual(p["recommended_type"], "short_drama")
        self.assertEqual(p["meta"]["episode_count"], 4)
        self.assertEqual(p["meta"]["aspect"], "16:9")
        self.assertIn("年代", p["meta"]["style_label"])
        stages = p["meta"]["stage_cards"]
        labels = [s.get("stage_label") for s in stages]
        self.assertTrue(any("童年" in x for x in labels) and any("成年" in x for x in labels))
        ds = p["meta"]["dialogue_summary"]
        self.assertGreater(ds["narration_count"], 0)
        self.assertGreater(ds["onscreen_dialogue_count"], 0)
        # 旁白=画外音模式，同屏短句=对白
        self.assertEqual(ds.get("narration_mode"), "offscreen_voiceover")

    def test_episode_lazy_detail_not_in_confirm_payload(self):
        evs = self._stream()
        p = next(e for e in evs if e["event"] == "confirm_card")["proposal"]
        self.assertNotIn("scenes", (p["meta"].get("episodes_preview") or [{}])[0])
        detail = pp.load_proposal_episode_detail(self.root, p["id"], 1)
        self.assertEqual(detail["episode"], 1)
        self.assertGreaterEqual(len(detail["scenes"]), 2)
        self.assertTrue(detail["scenes"][0]["location"])
        self.assertTrue(detail["scenes"][0]["narration"] or detail["scenes"][0]["dialogues"])

    def test_retry_stage_skips_completed_stages(self):
        evs = self._stream(retry_stage="extract_chars")
        starts = [e["stage"] for e in evs if e["event"] == "stage_start"]
        self.assertEqual(starts, ["extract_chars", "style", "recommend", "confirm"])
        self.assertTrue(any(e["event"] == "confirm_card" for e in evs))

    def test_create_idempotent_and_cross_intent_guard(self):
        evs = self._stream()
        p = next(e for e in evs if e["event"] == "confirm_card")["proposal"]
        # 推荐短剧却点短篇 -> 需二次确认
        with self.assertRaises(pp.CrossIntentConfirmRequired):
            pp.create_project_from_proposal(self.root, self.store, p["id"], project_type="short_story")
        res1 = pp.create_project_from_proposal(
            self.root,
            self.store,
            p["id"],
            project_type="short_drama",
            episode_count=4,
            episode_sec=180,
            aspect="16:9",
            style="年代写实",
        )
        self.assertTrue(res1.get("idempotent") in (False, None) or res1.get("created"))
        self.assertEqual(res1["format"], "short_drama")
        self.assertEqual(res1["route"]["kind"], "video")
        self.assertEqual(res1["route"]["page"], "purify")
        self.assertTrue(res1["route"]["hash"].endswith("/video/purify"))
        # 幂等：重复创建返回同一项目
        res2 = pp.create_project_from_proposal(self.root, self.store, p["id"], project_type="short_drama")
        self.assertEqual(res2["novel_id"], res1["novel_id"])
        self.assertTrue(res2.get("idempotent"))
        # 跨意图 override 可以创建短篇
        res3 = pp.create_project_from_proposal(
            self.root, self.store, p["id"], project_type="short_story", confirm_override=True
        )
        self.assertEqual(res3["format"], "short_story")
        self.assertEqual(res3["route"]["kind"], "desk")

    def test_plain_prose_and_serial_classification(self):
        prose = "那年夏天我回到村里，奶奶把西瓜切好放在井边。我什么也没说，只是坐下来吃了一口。"
        evs = self._stream(files=[{"filename": "短篇.txt", "content_base64": _b64(prose)}], params={"title": "短篇"})
        p = next(e for e in evs if e["event"] == "confirm_card")["proposal"]
        self.assertEqual(p["recommended_type"], "short_story")
        serial_text = "\n\n".join(f"第{i}章 第{i}段故事\n他走过第{i}条街，看见第{i}盏灯。" for i in range(1, 7))
        evs2 = self._stream(files=[{"filename": "长篇.txt", "content_base64": _b64(serial_text)}], params={"title": "长篇"})
        p2 = next(e for e in evs2 if e["event"] == "confirm_card")["proposal"]
        self.assertEqual(p2["recommended_type"], "serial")

    def test_text_only_chat_persists_actual_user_text(self):
        evs = self._stream(files=[], text=DRAMA_SCRIPT, params={})
        p = next(e for e in evs if e["event"] == "confirm_card")["proposal"]
        chat = self.store.load_chat(self.chat["id"])
        user_msgs = [m for m in chat.get("messages") or [] if m.get("role") == "user"]
        self.assertTrue(user_msgs)
        self.assertIn("第1集", user_msgs[-1].get("content") or "")
        self.assertEqual(p["recommended_type"], "short_drama")

    def test_empty_input_streams_retryable_error(self):
        evs = list(pp.stream_proposal_events(self.root, self.store, chat_id=self.chat["id"], text="", files=[], images=[]))
        err = next(e for e in evs if e["event"] == "error")
        self.assertTrue(err["retryable"])
        self.assertTrue(err["retry_stage"])
        self.assertTrue(err["message"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

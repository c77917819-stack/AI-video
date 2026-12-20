#!/usr/bin/env python3
"""全局导演风格卡（style_bible）+ 对话卡片模式 + 文件/图片导入 端到端测试。

覆盖用户验收点：
1. 《我那时候也不信命》导入保真（4 集 / 场次 / 旁白原样保留，不压缩、不改写）；
2. 导入后先出全局风格卡，拆成 7 个字段；未确认时闸门拦截集解析/逐场/切片/生图；
3. 确认冻结后派生 4 集微调卡，且分集不能改全局风格与红线；
4. 风格字段同步到 Flux 首帧 prompt / H3 提示词 / CosyVoice2 语速语气 / BGM 环境音；
5. 任何生成 prompt 里不出现导演名或具体电影名；
6. 多图上传带版本号 + Diff 确认，不自动覆盖旧参考图；
7. 分集卡片可编辑/新增/删除/排序/确认冻结，全部写回同一 project.json。
"""

from __future__ import annotations

import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

STYLE_SCRIPT = """《我那时候也不信命》短剧剧本

主要人物：陈默
合规边界：浅滩不深水；不美化偷瓜；不展示借贷渠道/号码/平台名；不编造收益待遇；不卖惨；不爽文打脸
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

第3集 出租屋
第1场 出租屋 夜 内
画面：出租屋昏黄钨丝灯，桌上摊着账本。
旁白：出租屋的灯很黄，账本上的数字很冷。
陈默：再撑一个月，我就回家。

第4集 回来
第1场 村口浅滩 傍晚 外
画面：傍晚的浅滩泛着金光，陈默站在岸边。
旁白：我那时候也不信命，现在也不全信。
陈默：但我认路了。
"""


class StyleBibleAndCardsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        from app.store import Store
        from app.video.pipeline import VideoPipeline

        self.store = Store(self.root)
        self.pipe = VideoPipeline(self.store, llm_factory=lambda *_a, **_k: None)

    def tearDown(self) -> None:
        self.td.cleanup()

    def _import(self) -> tuple[str, dict]:
        b64 = base64.b64encode(STYLE_SCRIPT.encode("utf-8")).decode("ascii")
        files = [{"filename": "我那时候也不信命.txt", "content_base64": b64}]
        res = self.pipe.chat_import_drama(
            files=files,
            params={
                "project_type": "short_drama",
                "episode_count": 4,
                "episode_sec": 300,
                "aspect": "16:9",
                "protagonist": "陈默",
                "title": "我那时候也不信命",
            },
        )
        nid = res["novel_id"]
        return nid, res

    # ── 1. 导入保真 ──
    def test_import_lossless_4_episodes_and_narration(self) -> None:
        nid, res = self._import()
        cards = res["cards"]
        imp = next(c for c in cards if c["type"] == "import_card")
        self.assertTrue(imp["lossless"])
        self.assertEqual(imp["stats"]["episode_count"], 4)
        self.assertEqual(imp["stats"]["scene_count"], 5)
        # 风格卡出现且未确认
        style_card = next(c for c in cards if c["type"] == "style_card")
        self.assertFalse(style_card["confirmed"])
        self.assertFalse(style_card["style_bible"]["confirmed"])
        # 4 集主卡（折叠，无场次明细）
        ep_cards = [c for c in cards if c["type"] == "episode_card"]
        self.assertEqual(len(ep_cards), 4)
        self.assertTrue(all(c["lazy_scenes"] for c in ep_cards))
        self.assertEqual([c["scenes_count"] for c in ep_cards], [2, 1, 1, 1])
        # 旁白/对白保真：第1集原文所有旁白都在
        payload = self.pipe.cards_get(nid, ep=1)
        ep1 = next(c for c in payload["cards"] if c["type"] == "episode_card" and c["episode"] == 1)
        self.assertFalse(ep1["lazy_scenes"])
        self.assertEqual(len(ep1["scenes"]), 2)
        # 场标题里的地点/时段拆出（不改写原文），道具从全局说明回填到集
        self.assertEqual(ep1["scenes"][0]["location"], "村口浅滩")
        self.assertIn("日", ep1["scenes"][0]["time_of_day"] or "")
        self.assertIn("旧书包", ep1.get("props") or [])
        narr = [x for sc in ep1["scenes"] for x in sc["narration"]]
        self.assertIn("我一直以为，我命里最坏的事，是那天掉进水深的地方。", narr)
        self.assertIn("后来我才知道，不信命的人，连解释都像在逞强。", narr)
        # 对白：陈默的同屏短句为 onscreen_dialogue/needs_lipsync=true；旁白为 offscreen_voiceover/needs_lipsync=false
        dcards = [c for c in payload["cards"] if c["type"] == "dialogue_card"]
        vo = [c for c in dcards if c.get("dialogue_mode") == "offscreen_voiceover"]
        on = [c for c in dcards if c.get("dialogue_mode") == "onscreen_dialogue"]
        self.assertTrue(vo and on)
        self.assertTrue(all(c["needs_lipsync"] is False and c["pin"] is False for c in vo))
        self.assertTrue(all(c["needs_lipsync"] is True and c["pin"] is True for c in on))
        self.assertTrue(all("闭嘴" not in c["h3_audio_policy"] or "drive_audio" in c["h3_audio_policy"] for c in vo))
        # 陈默按年龄拆 4 阶段卡
        stage = [c for c in cards if c["type"] == "character_stage_card" and c["name"] == "陈默"]
        self.assertEqual(len(stage), 4)
        self.assertEqual({c["stage"] for c in stage}, {"童年", "少年", "青年", "成年"})
        self.assertEqual(len({c["face_id"] for c in stage}), 4)
        adult = next(c for c in stage if c["stage"] == "成年")
        self.assertTrue(adult["narration_voice_id"])
        # 场景卡至少 4 张
        scenes = [c for c in cards if c["type"] == "scene_card" and c.get("kind") == "scene"]
        self.assertGreaterEqual(len(scenes), 4)
        # 合规边界写入
        props = next(c for c in cards if c.get("kind") == "props_era")
        for rule in ("浅滩不深水", "不美化偷瓜", "不展示借贷渠道/号码/平台名", "不编造收益待遇"):
            self.assertIn(rule, props["compliance_rules"])

    # ── 2. 闸门：未确认禁止下游 ──
    def test_gate_blocks_until_style_and_clarifications_confirmed(self) -> None:
        nid, _ = self._import()
        from app.video import cards as cards_mod
        from app.video.project import load_project

        proj0 = load_project(self.root, nid)
        for stage in ("episode_parse", "script", "slice", "images", "render"):
            with self.assertRaises(RuntimeError):
                cards_mod.assert_gate(proj0, stage)
        # 集解析接口也硬拦
        from app.video import cards as cards_mod
        from app.video.project import load_project

        proj = load_project(self.root, nid)
        self.assertFalse(self.pipe.cards_get(nid)["gate"]["style_confirmed"])
        with self.assertRaises(RuntimeError):
            self.pipe.parse_episodes(nid)
        # 确认澄清但仍未确认风格 → 仍拦截
        self.pipe.cards_action(nid, "confirm_clarifications", {"values": {
            "age_split": "4stages", "episode_sec": "300", "aspect": "16:9", "narration_voice": "chenmo_adult_narration"}})
        proj = load_project(self.root, nid)
        self.assertTrue(proj["card_mode"]["clarifications"]["confirmed"])
        with self.assertRaises(RuntimeError):
            cards_mod.assert_gate(proj, "slice")

    # ── 3. 风格卡字段 / 确认冻结 / 派生 4 集微调 ──
    def test_style_bible_fields_confirm_and_episode_overrides(self) -> None:
        nid, res = self._import()
        sb = res["style_bible"]
        for k in ("style_tags", "reference_vibe", "performance_guide", "camera_language", "art_color", "sound_narration", "red_lines"):
            self.assertIn(k, sb)
        self.assertIn("周星驰", sb["reference_vibe"])
        self.assertEqual(
            set(["不卖惨", "不爽文打脸", "不抄具体电影桥段/造型/台词", "不丑化农村", "浅滩不深水", "不美化偷瓜", "不展示借贷渠道/号码/平台名", "不编造收益待遇"]) - set(sb["red_lines"]),
            set(),
        )
        # 伪造一个带导演名的 exec，确认后应被擦除
        sb["exec"]["flux"] = "Stephen Chow style, 周星驰式 comedy, 贾樟柯 年代写实, warm earthy palette"
        out = self.pipe.style_bible_confirm(nid, sb)
        self.assertTrue(out["style_bible"]["confirmed"])
        self.assertTrue(out["style_bible"]["frozen"])
        self.assertFalse(out["director_name_leak"])
        exec_blob = json.dumps(out["style_bible"]["exec"], ensure_ascii=False)
        for bad in ("周星驰", "贾樟柯", "Stephen Chow", "Jia Zhangke", "喜剧之王", "小武"):
            self.assertNotIn(bad, exec_blob)
        self.assertIn("草根荒诞悲喜剧", exec_blob)
        self.assertIn("年代写实", exec_blob)

        # 派生 4 集微调：第1集更轻快、第4集更克制沉重
        payload = self.pipe.style_bible_episode(nid, 1, {"tone_tweak": "更轻快，多些自嘲", "pace_tweak": "开场快点"})
        self.assertEqual(payload["style_bible"]["episode_overrides"]["1"]["tone_tweak"], "更轻快，多些自嘲")
        self.pipe.style_bible_episode(nid, 4, {"tone_tweak": "更克制沉重", "pace_tweak": "停顿更长留白更多"})
        # 第2、3集自动默认/空
        sb2 = self.pipe.cards_get(nid)["style_bible"]
        self.assertIn("1", sb2["episode_overrides"])
        self.assertIn("4", sb2["episode_overrides"])
        # 不能改全局风格/红线
        with self.assertRaises(ValueError):
            self.pipe.style_bible_episode(nid, 2, {"red_lines": ["随便"]})
        with self.assertRaises(ValueError):
            self.pipe.style_bible_episode(nid, 2, {"style_tags": ["爱情"]})
        with self.assertRaises(ValueError):
            self.pipe.style_bible_episode(nid, 2, {"performance_guide": ["x"]})
        # 集卡显示继承 & 全局锁
        cards = self.pipe.cards_get(nid, ep=4)["cards"]
        ep4 = next(c for c in cards if c["type"] == "episode_card" and c["episode"] == 4)
        self.assertTrue(ep4["style_locked_global"])
        self.assertEqual(ep4["episode_style"]["tone_tweak"], "更克制沉重")

    # ── 4/5. 风格同步到 Flux/H3/CosyVoice/BGM，且 prompt 无导演/电影名 ──
    def test_style_propagates_to_flux_h3_tts_bgm_without_names(self) -> None:
        from app.video import style_bible as style_mod
        from app.video.h3_prompt import sanitize_h3_prompt
        from app.video.look_bind import i2v_prompt_for_shot, stamp_look_on_shot
        from app.video.project import load_project

        nid, res = self._import()
        self.pipe.style_bible_confirm(nid, res["style_bible"])
        self.pipe.style_bible_episode(nid, 1, {"tone_tweak": "更轻快", "color_tweak": "summer golden afternoon light"})
        self.pipe.style_bible_episode(nid, 4, {"tone_tweak": "更克制沉重", "pace_tweak": "停顿更长留白更多"})
        proj = load_project(self.root, nid)
        sb = style_mod.style_from_project(proj)
        self.assertTrue(sb["confirmed"])
        # 1) Flux 首帧：stamp_look_on_shot 注入已翻译视觉字段 + 集级 color_tweak
        shot = {"shot_id": "E01_SC01_01", "prompt": "陈默站在村口浅滩", "framing": "中近景", "cast": ["陈默"], "episode": 1}
        stamp_look_on_shot(shot, proj=proj, force=True)
        flux_prompt = str(shot.get("prompt") or "")
        self.assertIn("1990s Chinese rural period realism", flux_prompt)
        self.assertIn("low-saturation warm gray and ochre", flux_prompt)
        self.assertIn("summer golden afternoon light", flux_prompt)
        self.assertIn("style_bible_applied", shot)
        self.assertNotIn("周星驰", flux_prompt)
        self.assertNotIn("贾樟柯", flux_prompt)
        self.assertNotIn("Stephen Chow", flux_prompt)
        # 2) H3 提示词：经 look_bind → local_video camera.note → sanitize_h3_prompt
        cam, i2v_prompt = i2v_prompt_for_shot(
            {"shot_id": "E01_SC01_01", "prompt": "中近景，陈默站在浅滩", "framing": "中近景", "cast": ["陈默"], "needs_lipsync": True, "speakers": ["陈默"], "dialogue": "我没偷瓜，我就是路过。", "episode": 1},
            proj=proj,
        )
        self.assertTrue(cam.get("style_bible"))
        self.assertIn("subtle deadpan micro-expressions", i2v_prompt)
        clean = sanitize_h3_prompt(
            cam["note"], has_dialogue=True, framing="中近景", dialogue="我没偷瓜，我就是路过。",
            performance_type="dialogue_closeup", style_bible=cam.get("style_bible"), episode=1,
        )
        self.assertTrue(clean["style_bible_applied"])
        self.assertIn("subtle deadpan micro-expressions", clean["prompt"])
        self.assertIn("style guard", clean["prompt"])
        for bad in ("周星驰", "贾樟柯", "Stephen Chow", "Jia Zhangke", "少林足球", "小武", "三峡好人"):
            self.assertNotIn(bad, clean["prompt"])
        # 若上游硬塞参考气质原句，也必须在清洗出口被擦除
        dirty = sanitize_h3_prompt(
            "中近景，周星驰式小人物强撑体面，贾樟柯式年代写实",
            has_dialogue=False, framing="中近景", performance_type="reaction_silent",
            style_bible=cam.get("style_bible"), episode=4,
        )
        for bad in ("周星驰", "贾樟柯"):
            self.assertNotIn(bad, dirty["prompt"])
        self.assertIn("草根荒诞悲喜剧", dirty["prompt"])
        # 3) CosyVoice2 语速/语气：第1集轻快略快，第4集停顿更长更慢
        v1 = style_mod.style_voice_params(sb, 1)
        v4 = style_mod.style_voice_params(sb, 4)
        self.assertIn("克制", v1["instruct"])
        self.assertNotIn("周星驰", v1["instruct"])
        self.assertLess(v4["speed"], v1["speed"])
        self.assertTrue(v1["narration_voice_id"])
        # 4) BGM/环境音：第4集克制 → 音量更低，ducking 开启
        b1 = style_mod.style_bgm_params(sb, 1)
        b4 = style_mod.style_bgm_params(sb, 4)
        self.assertTrue(b1["ducking"])
        self.assertLess(b4["volume"], 0.18)
        self.assertIn("harmonica", b1["style"])
        self.assertTrue(b1["fill_space"])
        # 5) 逐场/切片 LLM prompt 块：包含风格与红线，无导演名
        block = style_mod.style_prompt_block(sb, 4)
        self.assertIn("全局导演风格卡", block)
        self.assertIn("不卖惨", block)
        self.assertIn("subtle deadpan micro-expressions", block)
        self.assertNotIn("周星驰", block)
        self.assertNotIn("贾樟柯", block)
        self.assertNotIn("周星驰式", block)

    # ── 6. 多图上传版本 + Diff 确认 ──
    def test_image_upload_versioning_and_diff(self) -> None:
        from app.video.project import load_project

        nid, _ = self._import()
        # 伪造一张最小的 PNG bytes（内容不重要，只测版本/Diff/确认链路）
        img1 = base64.b64encode(b"fake-png-v1-content").decode("ascii")
        img2 = base64.b64encode(b"fake-png-v2-content").decode("ascii")
        res = self.pipe.cards_import_images(
            nid,
            files=[
                {"filename": "成年陈默_v1.png", "content_base64": img1},
                {"filename": "成年陈默_v2.png", "content_base64": img2},
            ],
            bindings=[{"card_kind": "character", "card_name": "成年陈默"}],
        )
        diffs = res["import_images"]["diffs"]
        self.assertTrue(diffs)
        diff_id = diffs[0]["id"]
        self.assertEqual(diffs[0]["old_ref_images"], [])
        self.assertEqual(len(diffs[0]["new_files"]), 2)
        self.assertEqual([f["version"] for f in diffs[0]["new_files"]], [1, 2])
        # 未确认前卡片 ref_images 仍为空（不自动覆盖/吸附）
        proj = load_project(self.root, nid)
        card = next(c for c in proj["story_bible"]["characters"] if c["name"] == "成年陈默")
        self.assertEqual(card.get("ref_images") or [], [])
        # 确认 Diff 后追加
        out = self.pipe.cards_confirm_image_diff(nid, diff_id, accepted=True)
        proj = load_project(self.root, nid)
        card = next(c for c in proj["story_bible"]["characters"] if c["name"] == "成年陈默")
        self.assertEqual(len(card["ref_images"]), 2)
        # 再传 v3：版本号继续递增，旧图仍保留不覆盖
        img3 = base64.b64encode(b"fake-png-v3-content").decode("ascii")
        res2 = self.pipe.cards_import_images(
            nid, files=[{"filename": "成年陈默_v3.png", "content_base64": img3}],
            bindings=[{"card_kind": "character", "card_name": "成年陈默"}],
        )
        d2 = res2["import_images"]["diffs"][0]
        self.assertEqual(d2["new_files"][0]["version"], 3)
        self.assertEqual(len(d2["old_ref_images"]), 2)
        self.assertEqual(len(d2["proposed_ref_images"]), 3)
        self.pipe.cards_confirm_image_diff(nid, d2["id"], accepted=True)
        proj = load_project(self.root, nid)
        card = next(c for c in proj["story_bible"]["characters"] if c["name"] == "成年陈默")
        self.assertEqual(len(card["ref_images"]), 3)
        # 拒绝 Diff 不影响已有参考图
        img4 = base64.b64encode(b"fake-png-v4-content").decode("ascii")
        res3 = self.pipe.cards_import_images(
            nid, files=[{"filename": "成年陈默_v4.png", "content_base64": img4}],
            bindings=[{"card_kind": "character", "card_name": "成年陈默"}],
        )
        d3 = res3["import_images"]["diffs"][0]
        self.pipe.cards_confirm_image_diff(nid, d3["id"], accepted=False)
        proj = load_project(self.root, nid)
        card = next(c for c in proj["story_bible"]["characters"] if c["name"] == "成年陈默")
        self.assertEqual(len(card["ref_images"]), 3)

    # ── 7. 分集主卡编辑/增删/排序/确认冻结写回同一 JSON ──
    def test_episode_card_edit_freeze_roundtrip(self) -> None:
        from app.video.project import load_project

        nid, _ = self._import()
        out = self.pipe.cards_action(nid, "edit_episode", {"episode": 1, "fields": {"title": "偷瓜那天（改）", "emotion": "荒诞自嘲"}})
        ep1 = next(c for c in out["cards"] if c["type"] == "episode_card" and c["episode"] == 1)
        self.assertEqual(ep1["title"], "偷瓜那天（改）")
        self.assertEqual(ep1["emotion"], "荒诞自嘲")
        # 新增场次 → 删除 → 排序
        out = self.pipe.cards_action(nid, "add_scene", {"episode": 1, "title": "新场", "location": "村口", "action": ["陈默跑过"]})
        ep1 = next(c for c in out["cards"] if c["type"] == "episode_card" and c["episode"] == 1)
        self.assertEqual(ep1["scenes_count"], 3)
        out = self.pipe.cards_action(nid, "reorder_scenes", {"episode": 1, "order": [3, 1, 2]})
        ep1 = next(c for c in out["cards"] if c["type"] == "episode_card" and c["episode"] == 1)
        self.assertEqual(ep1["scenes"][0]["title"], "新场")
        out = self.pipe.cards_action(nid, "delete_scene", {"episode": 1, "scene_no": 1})
        ep1 = next(c for c in out["cards"] if c["type"] == "episode_card" and c["episode"] == 1)
        self.assertEqual(ep1["scenes_count"], 2)
        # 确认冻结 → 不可编辑；写回 project.json 与 novel.json
        out = self.pipe.cards_action(nid, "confirm_episode", {"episode": 1})
        ep1 = next(c for c in out["cards"] if c["type"] == "episode_card" and c["episode"] == 1)
        self.assertTrue(ep1["confirmed"] and ep1["frozen"])
        with self.assertRaises(RuntimeError):
            self.pipe.cards_action(nid, "edit_episode", {"episode": 1, "fields": {"title": "x"}})
        proj = load_project(self.root, nid)
        self.assertEqual(proj["short_drama"]["episodes"][0]["title"], "偷瓜那天（改）")
        novel = self.store.load_novel(nid)
        self.assertEqual(novel["short_drama"]["episodes"][0]["title"], "偷瓜那天（改）")
        # 解冻后可再次编辑
        self.pipe.cards_action(nid, "unfreeze_episode", {"episode": 1})
        self.pipe.cards_action(nid, "edit_episode", {"episode": 1, "fields": {"title": "再改"}})
        proj = load_project(self.root, nid)
        self.assertEqual(proj["short_drama"]["episodes"][0]["title"], "再改")
        # 排序集卡
        out = self.pipe.cards_action(nid, "reorder_episodes", {"order": [4, 1, 2, 3]})
        eps_order = [c["episode"] for c in out["cards"] if c["type"] == "episode_card"]
        self.assertEqual(eps_order, [4, 1, 2, 3])

    # ── 7.5 文件类型兼容：md / json / docx（无第三方依赖） ──
    def test_docx_json_md_and_unsupported(self) -> None:
        import io
        import zipfile
        from app.video import doc_import

        # md 直接按文本解析
        md = doc_import.extract_text("a.md", STYLE_SCRIPT.encode("utf-8"))
        self.assertIn("第1集 偷瓜那天", md["text"])
        # json 结构化剧本：raw_text 保真
        payload = json.dumps({"title": "我那时候也不信命", "raw_text": STYLE_SCRIPT}, ensure_ascii=False).encode("utf-8")
        j = doc_import.extract_text("a.json", payload)
        self.assertIn("第4集 回来", j["text"])
        # docx：手工拼最小 OOXML，验证原生解包不依赖 python-docx
        xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
            + "".join(
                f"<w:p><w:r><w:t>{line}</w:t></w:r></w:p>" for line in STYLE_SCRIPT.splitlines()
            )
            + "</w:body></w:document>"
        )
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("word/document.xml", xml)
        d = doc_import.extract_text("a.docx", buf.getvalue())
        self.assertIn("第1集 偷瓜那天", d["text"])
        parsed = doc_import.parse_structure(d["text"], filename="a.docx", params={"episode_count": 4})
        self.assertEqual(len(parsed["episodes"]), 4)
        self.assertEqual(parsed["episodes"][0]["scenes"][0]["location"], "村口浅滩")
        # 不支持的类型明确报错
        with self.assertRaises(ValueError):
            doc_import.extract_text("a.exe", b"MZ")
        # JSON 结构化请求体：内容是 json 文本但扩展名错误 → 明确报错，不静默吞掉
        with self.assertRaises(ValueError):
            doc_import.extract_text("noext", b"hello")

    # ── 8. 澄清选项写入项目参数 ──
    def test_clarifications_confirm_applies_params(self) -> None:
        nid, _ = self._import()
        out = self.pipe.cards_action(nid, "confirm_clarifications", {"values": {
            "age_split": "4stages", "episode_sec": "240", "aspect": "9:16", "narration_voice": "chenmo_adult_narration"}})
        self.assertTrue(out["gate"]["clarifications_confirmed"])
        proj = self.pipe.cards_get(nid)
        self.assertEqual(proj["gate"]["clarifications_confirmed"], True)
        novel = self.store.load_novel(nid)
        self.assertEqual(int(novel["meta"]["episode_sec"]), 240)
        self.assertEqual(novel["meta"]["aspect"], "9:16")
        # 风格卡中旁白音色同步
        self.assertEqual(proj["style_bible"]["exec"]["voice"]["narration_voice_id"], "chenmo_adult_narration")


if __name__ == "__main__":
    unittest.main(verbosity=2)

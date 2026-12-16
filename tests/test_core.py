import json
import tempfile
import unittest
from pathlib import Path

from app.engine import NovelEngine
from app.jsonutil import extract_json
from app.store import Store, normalize_novel
from app.tools.kit import ToolKit


class JsonTests(unittest.TestCase):
    def test_fenced_json(self):
        data = extract_json('说明\n```json\n{"title": "潮汐"}\n```')
        self.assertEqual(data["title"], "潮汐")

    def test_raw_json(self):
        data = extract_json('前缀 {"pass": false, "issues": []} 后缀')
        self.assertFalse(data["pass"])

    def test_truncated_chapter_json_salvage(self):
        raw = '{ "title": "正式宣布支持小组", "text": "李明和张莉耐心地听取了每一'
        data = extract_json(raw)
        self.assertEqual(data["title"], "正式宣布支持小组")
        self.assertIn("李明和张莉", data["text"])

    def test_truncated_json_repair_closes_braces(self):
        raw = '{"title": "雨夜", "text": "门开了", "plan_next": "去码头'
        data = extract_json(raw)
        self.assertEqual(data["title"], "雨夜")
        self.assertIn("门开了", data["text"])


class ChapterLengthGateTests(unittest.TestCase):
    def test_length_report_floor_70_percent(self):
        from app.quality import chapter_length_report, DEFAULT_WORDS_PER_CHAPTER

        novel = {"meta": {"words_per_chapter": 1800, "format": "serial"}}
        short = {"text": "字" * 500}
        report = chapter_length_report(novel, short)
        self.assertFalse(report["ok"])
        self.assertEqual(report["target"], 1800)
        self.assertEqual(report["floor"], int(round(1800 * 0.7)))
        self.assertIn("不得定稿", report["reason"])

        ok = chapter_length_report(novel, {"text": "字" * 1300})
        self.assertTrue(ok["ok"])
        self.assertEqual(DEFAULT_WORDS_PER_CHAPTER, 1800)

    def test_expand_note_feeds_review_reasons_to_writer(self):
        from app.orchestrator import Orchestrator

        note = Orchestrator._expand_note_from_review(
            {
                "pass": False,
                "issues": [
                    {"type": "字数", "detail": "过短", "suggestion": "补场景"},
                    {"type": "重复", "detail": "又夜探", "suggestion": "换地点"},
                ],
            },
            {"ok": False, "expand_note": "扩写到至少1260字"},
            author_note="",
        )
        self.assertIn("扩写到至少1260字", note)
        self.assertIn("字数", note)
        self.assertIn("补场景", note)
        self.assertIn("重复", note)

    def test_review_and_commit_hard_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            novel = store.create_novel(
                {
                    "title": "短章测试",
                    "topic": "测字数门禁",
                    "genre": "都市",
                    "style": "网文",
                    "words_per_chapter": 1800,
                    "user_guide": "",
                }
            )
            tools = ToolKit(store)
            tools.call(
                "apply_outlines",
                novel_id=novel["id"],
                chapters_data=[
                    {
                        "number": 1,
                        "title": "过短章",
                        "summary": "测试",
                        "beats": ["开场", "冲突", "收束"],
                        "characters": ["甲"],
                        "location_hint": "城中",
                        "why_new": "测门禁",
                    }
                ],
            )
            tools.call(
                "save_draft",
                novel_id=novel["id"],
                number=1,
                data={"title": "过短章", "text": "只有一点点。" * 20, "plan_next": "下章"},
            )
            from app.agents.roles import MemoryAgent
            from app.quality import chapter_length_report

            packed = tools.call("get_chapter", novel_id=novel["id"], number=1)
            length = chapter_length_report(packed["novel"], packed["chapter"])
            self.assertFalse(length["ok"])
            tools.call(
                "save_review",
                novel_id=novel["id"],
                number=1,
                data={
                    "pass": False,
                    "issues": [{"type": "字数", "detail": length["reason"], "suggestion": length["expand_note"]}],
                    "length": length,
                },
            )
            mem = MemoryAgent(lambda role: None, tools)
            with self.assertRaises(RuntimeError) as ctx:
                mem.commit(novel["id"], 1)
            self.assertIn("不得定稿", str(ctx.exception))


class IdeationSkillTests(unittest.TestCase):

    def test_casual_chat_keeps_light_skill(self):
        from app.agents.roles import IdeationAgent

        agent = IdeationAgent(lambda role: None, ToolKit(Store(Path(tempfile.mkdtemp()))))
        system, used = agent._chat_system("今天天气不错，随便聊聊")
        self.assertEqual(used, ["ideation.md", "short_story.md"])
        self.assertIn("番茄", system)
        self.assertIn("开篇", system)

    def test_deep_intent_loads_extra_skills(self):
        from app.agents.roles import IdeationAgent

        agent = IdeationAgent(lambda role: None, ToolKit(Store(Path(tempfile.mkdtemp()))))
        _system, used = agent._chat_system("帮我分析创意框架和主角人设，顺便看看适不适合番茄短篇")
        self.assertIn("ideation.md", used)
        self.assertIn("architecture.md", used)
        self.assertIn("characters.md", used)
        self.assertIn("short_story.md", used)

    def test_summarize_chat_short_format_mentions_target(self):
        from app.prompts import summarize_chat_user

        prompt = summarize_chat_user(
            [{"role": "user", "content": "想写都市复仇短篇"}],
            format="short_story",
        )
        self.assertIn("短篇", prompt)
        self.assertIn("target_words", prompt)


class QualityAndStorageTests(unittest.TestCase):
    def test_outline_repetition_gate(self):
        from app.quality import outline_repetition_report

        recent = [
            {
                "number": 10,
                "title": "矿场探秘",
                "summary": "陈烬夜探矿场寻找旧案线索",
                "beats": ["夜探矿场", "发现刻字", "遭遇陈屠手下"],
            }
        ]
        bad = {
            "title": "矿场夜探",
            "beats": ["再次夜探矿场", "寻找旧案线索", "遭遇陈屠手下"],
            "summary": "",
        }
        report = outline_repetition_report(bad, recent)
        self.assertTrue(report["repeat"])
        good = {
            "title": "赵府外院对质",
            "beats": ["闯入赵府外院", "对质二十年前追杀令", "取得账册"],
        }
        report2 = outline_repetition_report(good, recent)
        self.assertFalse(report2["repeat"])

    def test_split_chapter_storage_and_snapshot_zip(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            novel = store.create_novel({"topic": "送信", "genre": "奇幻"})
            novel["chapters"] = [
                {
                    "number": 1,
                    "title": "启程",
                    "status": "committed",
                    "summary": "上船",
                    "text": "林洄上船。" * 20,
                    "outline": {"beats": ["上船"]},
                }
            ]
            store.save_novel(novel)
            chapter_file = store.novels / novel["id"] / "chapters" / "0001.json"
            self.assertTrue(chapter_file.exists())
            slim = json.loads((store.novels / novel["id"] / "novel.json").read_text(encoding="utf-8"))
            self.assertTrue(slim["chapters"][0].get("split"))
            self.assertNotIn("林洄上船。", json.dumps(slim, ensure_ascii=False))
            loaded = store.load_novel(novel["id"])
            self.assertIn("林洄上船。", loaded["chapters"][0]["text"])
            snap = store.snapshot_novel(novel["id"], label="test")
            self.assertTrue((store.novels / novel["id"] / "snapshots" / snap["snapshot"]).exists())
            zpath = store.export_zip(novel["id"])
            self.assertTrue(zpath.exists())
            self.assertGreater(zpath.stat().st_size, 50)

    def test_job_control_flags(self):
        from app.jobctl import CONTROL, SkipChapter, StopJob

        CONTROL.reset("n1")
        CONTROL.set_pause("n1", True)
        self.assertTrue(CONTROL.snapshot("n1")["pause"])
        CONTROL.request_skip("n1")
        with self.assertRaises(SkipChapter):
            CONTROL.checkpoint("n1")
        CONTROL.reset("n1")
        CONTROL.request_stop("n1")
        with self.assertRaises(StopJob):
            CONTROL.checkpoint("n1")
        CONTROL.clear("n1")

    def test_run_can_resume_flag_after_interrupt(self):
        """Interrupted auto_run must advertise can_resume even if batch goal < total commits."""
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            novel = store.create_novel({"title": "续", "topic": "t", "genre": "奇幻"})
            novel["chapters"] = [
                {
                    "number": i,
                    "title": f"c{i}",
                    "text": "正文",
                    "status": "committed",
                    "outline": {},
                }
                for i in range(1, 6)
            ]
            novel["run"] = {
                "status": "error",
                "task": "auto_run",
                "goal_chapters": 3,
                "done": 1,
                "error": "写作任务已中断（服务重启或进程退出），可点续写继续。",
                "message": "失败：写作任务已中断",
                "interrupted": True,
            }
            store.save_novel(novel)
            from fastapi.testclient import TestClient
            from app.main import app

            # Point the app store at temp — main.store is module global; patch.
            import app.main as main_mod

            old_store, old_engine = main_mod.store, main_mod.engine
            main_mod.store = store
            from app.engine import NovelEngine

            main_mod.engine = NovelEngine(store)
            try:
                client = TestClient(app)
                res = client.get(f"/api/novels/{novel['id']}/run")
                self.assertEqual(res.status_code, 200)
                body = res.json()
                self.assertTrue(body["can_resume"])
                self.assertTrue(body["run"]["can_resume"])
                self.assertFalse(body["run"]["job_alive"])
            finally:
                main_mod.store = old_store
                main_mod.engine = old_engine

    def test_fanqie_export_package_and_checklist(self):
        from app.fanqie import build_checklist, export_fanqie_package

        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            novel = store.create_novel(
                {
                    "title": "骨中火",
                    "topic": "废土邮差送信",
                    "genre": "玄幻",
                    "format": "serial",
                }
            )
            novel["chapters"] = [
                {
                    "number": 1,
                    "title": "启程",
                    "status": "committed",
                    "text": "林洄上船。" * 120,
                    "outline": {},
                },
                {
                    "number": 2,
                    "title": "盘问",
                    "status": "drafted",
                    "text": "关吏拦住他。" * 120,
                    "outline": {},
                },
            ]
            store.save_novel(novel)
            checklist = build_checklist(store.load_novel(novel["id"]))
            self.assertEqual(checklist["platform"], "fanqie")
            self.assertTrue(checklist["ready"])
            self.assertIn("暂无", checklist["note"])
            result = export_fanqie_package(store, novel["id"])
            self.assertTrue(Path(result["zip"]).exists())
            self.assertTrue((Path(result["folder"]) / "CHECKLIST.md").exists())
            self.assertTrue((Path(result["folder"]) / "chapters").exists())
            ch_files = list((Path(result["folder"]) / "chapters").glob("*.txt"))
            self.assertEqual(len(ch_files), 2)
            loaded = store.load_novel(novel["id"])
            self.assertEqual(loaded["fanqie"]["zip_name"], result["zip_name"])

    def test_review_range_persists_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            novel = store.create_novel({"title": "审", "topic": "t", "genre": "奇幻"})
            long = "正文段落，推进冲突。" * 150  # >= 1260 floor for default 1800 target
            novel["chapters"] = [
                {
                    "number": 1,
                    "title": "一",
                    "text": long,
                    "status": "drafted",
                    "outline": {},
                },
                {
                    "number": 2,
                    "title": "二",
                    "text": long,
                    "status": "drafted",
                    "outline": {},
                },
                {
                    "number": 3,
                    "title": "空",
                    "text": "",
                    "status": "planned",
                    "outline": {},
                },
            ]
            store.save_novel(novel)
            engine = NovelEngine(store)

            def fake_review(novel_id, number):
                packed = engine.orch.tools.call("get_chapter", novel_id=novel_id, number=number)
                return engine.orch.tools.call(
                    "save_review",
                    novel_id=novel_id,
                    number=number,
                    data={
                        "pass": number == 1,
                        "issues": []
                        if number == 1
                        else [{"type": "节奏", "detail": "重复", "suggestion": "换冲突"}],
                    },
                )

            engine.orch.review_chapter = fake_review  # type: ignore
            engine.orch.agents.reviewer.summarize_batch = (  # type: ignore
                lambda novel, reports: {
                    "headline": "测",
                    "passed": 1,
                    "failed": 1,
                    "top_risks": [],
                    "continuity_notes": [],
                    "next_actions": [],
                    "markdown": "# 测\n通过1问题1",
                }
            )
            out = engine.review_range(novel["id"], start=1, end=3, auto_fix=False)
            self.assertEqual(out["run"]["step"], "review_done")
            saved = store.load_novel(novel["id"])
            self.assertEqual(saved["batch_review"]["reviewed"], 2)
            self.assertEqual(saved["batch_review"]["passed"], 1)
            self.assertEqual(saved["batch_review"]["failed"], 1)
            self.assertTrue((store.novels / novel["id"] / "batch_review.md").exists())
            self.assertTrue((store.novels / novel["id"] / "review_fix_log.md").exists())
            self.assertEqual(saved["chapters"][0]["review"]["pass"], True)
            self.assertEqual(saved["chapters"][1]["review"]["pass"], False)

    def test_review_range_auto_fix_writes_changelog(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            novel = store.create_novel(
                {"title": "修", "topic": "t", "genre": "奇幻", "words_per_chapter": 1200}
            )
            body = ("问题正文，冲突推进。" * 150)
            novel["chapters"] = [
                {
                    "number": 1,
                    "title": "坏",
                    "text": body,
                    "status": "drafted",
                    "outline": {},
                },
            ]
            store.save_novel(novel)
            engine = NovelEngine(store)
            state = {"n": 0}

            def fake_review(novel_id, number):
                state["n"] += 1
                passed = state["n"] >= 2  # fail first, pass after revise
                return engine.orch.tools.call(
                    "save_review",
                    novel_id=novel_id,
                    number=number,
                    data={
                        "pass": passed,
                        "issues": []
                        if passed
                        else [{"type": "节奏", "detail": "平", "suggestion": "加冲突"}],
                    },
                )

            def fake_revise(novel_id, number, note=""):
                return engine.orch.tools.call(
                    "save_revision",
                    novel_id=novel_id,
                    number=number,
                    data={"title": "坏", "text": ("修好了，冲突升级。" * 150), "plan_next": ""},
                )

            engine.orch.review_chapter = fake_review  # type: ignore
            engine.orch.revise_chapter = fake_revise  # type: ignore
            engine.orch.agents.reviewer.summarize_batch = (  # type: ignore
                lambda novel, reports: {
                    "headline": "已修补",
                    "passed": 1,
                    "failed": 0,
                    "top_risks": [],
                    "continuity_notes": [],
                    "next_actions": [],
                    "markdown": "# ok",
                }
            )
            out = engine.review_range(novel["id"], auto_fix=True, fix_rounds=2, recheck=True)
            self.assertEqual(out["run"]["step"], "review_done")
            saved = store.load_novel(novel["id"])
            self.assertEqual(saved["batch_review"]["fixed"], 1)
            self.assertEqual(saved["batch_review"]["passed"], 1)
            self.assertEqual(saved["batch_review"]["rounds"], 2)
            self.assertTrue(saved["batch_review"]["recheck"])
            self.assertTrue(saved["batch_review"]["round2"])
            self.assertEqual(saved["batch_review"]["round2"]["passed"], 1)
            self.assertTrue(saved["batch_review"]["changes"])
            log = (store.novels / novel["id"] / "review_fix_log.md").read_text(encoding="utf-8")
            self.assertIn("修改日志", log)
            self.assertIn("已修补通过", log)
            self.assertIn("第2轮", log)
            self.assertIn("二次全检", log)
            self.assertGreaterEqual(state["n"], 3)  # round1 fail + pass after fix + round2

    def test_short_story_format_create(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            novel = store.create_novel(
                {
                    "title": "一夜雨",
                    "topic": "雨夜驿站",
                    "genre": "短篇",
                    "format": "short_story",
                    "words_per_chapter": 1000,
                    "target_words": 10000,
                }
            )
            self.assertEqual(novel["meta"]["format"], "short_story")
            self.assertEqual(novel["meta"]["target_words"], 10000)

    def test_fanqie_short_story_rules_in_prompts_and_checklist(self):
        from app.fanqie_rules import RULES_MARKDOWN, normalize_short_target
        from app.prompts import short_story_plan_user, short_story_review_user

        self.assertIn("非官方摘要", RULES_MARKDOWN)
        self.assertIn("5000", RULES_MARKDOWN)
        self.assertEqual(normalize_short_target(100), 10000)
        novel = {
            "meta": {
                "title": "试",
                "topic": "题",
                "genre": "短篇",
                "style": "紧凑",
                "user_guide": "",
                "format": "short_story",
                "target_words": 10000,
                "words_per_chapter": 1000,
            },
            "idea": {},
        }
        plan_prompt = short_story_plan_user(novel)
        self.assertIn("番茄", plan_prompt)
        self.assertIn("内容安全", plan_prompt)
        review_prompt = short_story_review_user(
            novel,
            [{"number": 1, "title": "开端出事", "text": "开头就出事了。" * 40}],
            {"title": "试", "target_words": 10000},
        )
        self.assertIn("pass=false", review_prompt)

        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            n = store.create_novel(
                {
                    "title": "短篇试",
                    "topic": "冲突",
                    "genre": "短篇",
                    "format": "short_story",
                    "target_words": 10000,
                }
            )
            # too short overall → not ready for short floors as hard/warn
            n["chapters"] = [
                {
                    "number": 1,
                    "title": "开端出事了啊",
                    "text": "冲突爆发。" * 30,
                    "status": "drafted",
                }
            ]
            store.save_novel(n)
            from app.fanqie import build_checklist

            cl = build_checklist(store.load_novel(n["id"]))
            codes = {i["code"]: i for i in cl["items"]}
            self.assertIn("short_total", codes)
            self.assertFalse(codes["short_total"]["ok"])


class StoreEngineTests(unittest.TestCase):
    def test_create_book_portal_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            novel = store.create_novel(
                {"topic": "废船里的导航员要送一封不能被打开的信", "genre": "科幻"}
            )
            self.assertIn("arcs", novel)
            self.assertIn("characters", novel["memory"])
            self.assertIn("world_facts", novel["memory"])
            loaded = store.load_novel(novel["id"])
            self.assertEqual(loaded["meta"]["topic"][:2], "废船")
            self.assertTrue((store.novels / novel["id"] / "book.md").exists())

    def test_chat_then_create_without_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            engine = NovelEngine(store)
            chat = store.new_chat()
            chat = engine.chat_reply(chat["id"], "废土邮差要送不能拆的信")
            self.assertEqual(chat["messages"][-2]["role"], "user")
            self.assertEqual(chat["messages"][-1]["role"], "assistant")
            novel = engine.create_novel_from_chat(chat["id"])
            self.assertIn("邮差", novel["meta"]["topic"])
            self.assertEqual(novel["chat_id"], chat["id"])

    def test_tools_and_agents_wired(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            engine = NovelEngine(store)
            catalog = engine.system_catalog()
            self.assertTrue(catalog["wired"])
            self.assertGreaterEqual(len(catalog["agents"]), 7)
            self.assertGreaterEqual(len(catalog["tools"]), 10)
            self.assertIn("ideation.md", catalog["skills"])
            self.assertIn("short_story.md", catalog["skills"])
            tools = ToolKit(store)
            novel = tools.call("create_novel", meta={"topic": "工具层建书", "genre": "奇幻"})
            loaded = tools.call("get_novel", novel_id=novel["id"])
            self.assertEqual(loaded["meta"]["topic"], "工具层建书")
            names = {a["name"] for a in catalog["agents"]}
            self.assertEqual(
                names,
                {
                    "ideation",
                    "short_drama",
                    "architect",
                    "planner",
                    "writer",
                    "reviewer",
                    "short_story",
                    "memory",
                    "script_extractor",
                    "vision_translator",
                    "shot_director",
                    "video_crew",
                    "chief_reviewer",
                },
            )
            self.assertIn("novel_analysis.md", catalog["skills"])
            self.assertIn("shot_splitting.md", catalog["skills"])
            self.assertIn("video_status", {t["name"] for t in catalog["tools"]})
            roles = {a["name"]: a.get("model_role") for a in catalog["agents"]}
            self.assertEqual(roles["writer"], "write")
            self.assertEqual(roles["reviewer"], "review")
            self.assertEqual(roles["memory"], "review")
            ideation = next(a for a in catalog["agents"] if a["name"] == "ideation")
            self.assertIn("get_novel", ideation["tools"])

    def test_ideation_can_get_novel_for_analyze_idea(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            engine = NovelEngine(store)
            novel = store.create_novel({"topic": "邮差送信", "genre": "奇幻", "title": "信"})
            agent = engine.orch.agents.ideation
            agent.ask_json = lambda *a, **k: {"core_conflict": "信不能拆", "hooks": []}  # type: ignore
            out = agent.analyze_idea(novel["id"])
            self.assertEqual(out["idea"]["core_conflict"], "信不能拆")
            loaded = store.load_novel(novel["id"])
            self.assertEqual(loaded["idea"]["core_conflict"], "信不能拆")

    def test_handoff_and_related_chapters(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            tools = ToolKit(store)
            novel = tools.call("create_novel", meta={"topic": "送信", "genre": "奇幻"})
            novel["chapters"] = [
                {
                    "number": 1,
                    "title": "启程",
                    "outline": {"characters": ["林洄"], "beats": ["上船"], "foreshadow_plant": ["信"], "foreshadow_payoff": []},
                    "text": "林洄上船。",
                    "status": "committed",
                    "summary": "林洄上船送信",
                    "handoff": {
                        "reader_knows": ["信不能拆"],
                        "what_changed": ["林洄已上船"],
                        "open_question": "收信人是谁",
                        "next_must_do": "遇到盘问",
                    },
                },
                {
                    "number": 2,
                    "title": "盘问",
                    "outline": {
                        "characters": ["林洄", "关吏"],
                        "beats": ["被盘问"],
                        "foreshadow_plant": [],
                        "foreshadow_payoff": ["信"],
                    },
                    "text": "",
                    "status": "planned",
                    "summary": "",
                },
            ]
            novel["memory"]["characters"] = [
                {"name": "林洄", "state": "上船", "weight": 5, "chapters": [1]}
            ]
            novel["memory"]["foreshadowing"] = [
                {"id": "F1", "content": "信", "status": "open", "chapter": 1}
            ]
            tools.call("save_novel", novel=novel)
            tools.call(
                "apply_commit",
                novel_id=novel["id"],
                number=1,
                data={
                    "summary": "林洄上船送信",
                    "short_term": "林洄在船上，信未拆",
                    "character_updates": [],
                    "world_fact_updates": [],
                    "foreshadow_updates": [],
                    "handoff": {
                        "reader_knows": ["信不能拆"],
                        "what_changed": ["林洄已上船"],
                        "open_question": "收信人是谁",
                        "next_must_do": "遇到盘问",
                    },
                },
            )
            saved = tools.call("get_novel", novel_id=novel["id"])
            self.assertEqual(saved["chapters"][0]["handoff"]["next_must_do"], "遇到盘问")
            self.assertEqual(saved["memory"]["last_handoff"]["chapter"], 1)
            bundle = tools.call("get_chapter_bundle", novel_id=novel["id"], number=2)
            self.assertEqual(bundle["previous_handoff"]["open_question"], "收信人是谁")
            self.assertTrue(bundle["related_chapters"])
            self.assertEqual(bundle["related_chapters"][0]["number"], 1)
            self.assertTrue(bundle.get("recent_chapters"))
            self.assertEqual(bundle["recent_chapters"][0]["number"], 1)
            self.assertIn("上船", bundle["recent_chapters"][0].get("summary", ""))

    def test_prune_future_outlines_keeps_sequential_control(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            tools = ToolKit(store)
            novel = tools.call("create_novel", meta={"topic": "送信", "genre": "奇幻"})
            novel["chapters"] = [
                {
                    "number": 1,
                    "title": "启程",
                    "outline": {"beats": ["上船"]},
                    "text": "上船",
                    "status": "committed",
                    "summary": "上船",
                },
                {
                    "number": 2,
                    "title": "盘问",
                    "outline": {"beats": ["盘问"]},
                    "text": "",
                    "status": "planned",
                },
                {
                    "number": 3,
                    "title": "又盘问",
                    "outline": {"beats": ["再盘问一次"]},
                    "text": "",
                    "status": "planned",
                },
                {
                    "number": 4,
                    "title": "还盘问",
                    "outline": {"beats": ["第三次盘问"]},
                    "text": "",
                    "status": "planned",
                },
            ]
            tools.call("save_novel", novel=novel)
            pruned = tools.call("prune_future_outlines", novel_id=novel["id"], keep_next=True)
            nums = [ch["number"] for ch in pruned["chapters"]]
            self.assertEqual(nums, [1, 2])
            cleared = tools.call("prune_future_outlines", novel_id=novel["id"], keep_next=False)
            self.assertEqual([ch["number"] for ch in cleared["chapters"]], [1])


    def test_migrate_legacy_character_state(self):
        raw = {
            "id": "x",
            "meta": {"title": "t", "topic": "topic", "genre": "g", "style": "s", "words_per_chapter": 1000, "user_guide": ""},
            "architecture": {
                "characters": [{"name": "林洄", "role": "主角", "desire": "送信", "flaw": "多疑"}]
            },
            "compass": {},
            "volumes": [],
            "chapters": [],
            "memory": {
                "short_term": "",
                "long_term": [],
                "character_state": [{"name": "林洄", "state": "持信上船", "weight": 5}],
                "foreshadowing": [],
            },
        }
        novel = normalize_novel(raw)
        self.assertEqual(novel["memory"]["characters"][0]["name"], "林洄")
        self.assertIn("持信", novel["memory"]["characters"][0]["state"])

    def test_merge_characters_facts_hooks(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            novel = store.create_novel({"topic": "测试", "genre": "奇幻"})
            engine = NovelEngine(store)
            engine._merge_characters(
                novel,
                [{"name": "林洄", "state": "持信上船", "weight": 5, "identity": "导航员"}],
                1,
            )
            engine._merge_facts(
                novel,
                [{"id": "W1", "content": "信不能打开", "chapter": 1}],
                1,
            )
            engine._merge_hooks(
                novel,
                [{"id": "F1", "content": "收信人身份", "status": "open", "chapter": 1}],
                1,
            )
            engine._merge_characters(
                novel,
                [{"name": "林洄", "state": "知道收信人还活着", "weight": 5}],
                2,
            )
            engine._merge_facts(
                novel,
                [{"id": "W1", "content": "信不能打开", "chapter": 1}],
                2,
            )
            self.assertEqual(len(novel["memory"]["characters"]), 1)
            self.assertIn("收信人", novel["memory"]["characters"][0]["state"])
            self.assertEqual(novel["memory"]["characters"][0]["chapters"], [1, 2])
            self.assertEqual(len(novel["memory"]["world_facts"]), 1)
            self.assertEqual(novel["memory"]["foreshadowing"][0]["id"], "F1")
            store.save_novel(novel)
            saved = store.load_novel(novel["id"])
            self.assertTrue(json.dumps(saved, ensure_ascii=False))
            self.assertEqual(saved["memory"]["character_state"][0]["name"], "林洄")

    def test_export_markdown_and_run_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            novel = store.create_novel({"title": "送信记", "topic": "送信", "genre": "奇幻"})
            novel["chapters"] = [
                {
                    "number": 1,
                    "title": "启程",
                    "text": "林洄上船。",
                    "status": "committed",
                    "outline": {},
                    "summary": "",
                }
            ]
            store.save_novel(novel)
            path = Path(tmp) / "novels" / novel["id"] / "book.md"
            self.assertTrue(path.exists())
            body = path.read_text(encoding="utf-8")
            self.assertIn("# 送信记", body)
            self.assertIn("林洄上船", body)
            loaded = store.load_novel(novel["id"])
            self.assertEqual(loaded["run"]["status"], "idle")

    def test_auto_run_checkpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            novel = store.create_novel({"topic": "连写", "genre": "奇幻"})
            novel["architecture"] = {"core_seed": "x"}
            novel["volumes"] = [{"index": 1, "title": "一", "conflict": "c"}]
            novel["arcs"] = [{"index": 1, "title": "a", "type": "main", "goal": "g", "status": "active"}]
            store.save_novel(novel)
            engine = NovelEngine(store)
            calls = {"n": 0}

            def fake_next(novel_id, **kwargs):
                calls["n"] += 1
                if calls["n"] == 2:
                    raise RuntimeError("simulated fail")
                return engine.orch._set_run(
                    novel_id,
                    status="idle",
                    step="done",
                    last_finished=calls["n"],
                    current_chapter=calls["n"],
                )

            engine.orch.auto_next_chapter = fake_next  # type: ignore
            with self.assertRaises(RuntimeError):
                engine.auto_run(novel["id"], count=3, auto_commit=True)
            saved = store.load_novel(novel["id"])
            self.assertEqual(saved["run"]["status"], "error")
            self.assertEqual(saved["run"]["finished_chapters"], [1])
            self.assertEqual(saved["run"]["done"], 1)
            self.assertEqual(saved["run"]["goal_chapters"], 3)

            calls["n"] = 0

            def fake_resume(novel_id, **kwargs):
                calls["n"] += 1
                return engine.orch._set_run(
                    novel_id,
                    status="idle",
                    step="done",
                    last_finished=10 + calls["n"],
                    current_chapter=10 + calls["n"],
                )

            engine.orch.auto_next_chapter = fake_resume  # type: ignore
            resumed = engine.auto_run(novel["id"], resume=True)
            self.assertEqual(resumed["run"]["status"], "idle")
            self.assertEqual(resumed["run"]["done"], 3)
            self.assertEqual(resumed["run"]["finished_chapters"], [1, 11, 12])
            self.assertEqual(calls["n"], 2)

    def test_write_book_one_click(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            novel = store.create_novel({"topic": "全书", "genre": "奇幻"})
            store.save_novel(novel)
            engine = NovelEngine(store)
            calls = {"n": 0}

            def fake_arch(novel_id):
                n = store.load_novel(novel_id)
                n["architecture"] = {"core_seed": "seed"}
                n["volumes"] = [{"index": 1, "title": "一", "conflict": "c"}]
                n["arcs"] = [
                    {
                        "index": 1,
                        "title": "a",
                        "type": "main",
                        "goal": "g",
                        "status": "active",
                        "estimated_chapters": 10,
                    }
                ]
                return store.save_novel(n)

            def fake_next(novel_id, **kwargs):
                calls["n"] += 1
                n = store.load_novel(novel_id)
                num = len(n.get("chapters") or []) + 1
                if calls["n"] == 2:
                    store.save_novel(n)
                    raise RuntimeError("book fail")
                n.setdefault("chapters", []).append(
                    {
                        "number": num,
                        "title": f"第{num}章",
                        "text": "正文",
                        "status": "committed",
                        "outline": {"beats": ["a"]},
                        "arc_index": 1,
                    }
                )
                store.save_novel(n)
                return engine.orch._set_run(
                    novel_id,
                    status="idle",
                    step="done",
                    last_finished=num,
                    current_chapter=num,
                )

            engine.orch.generate_architecture = fake_arch  # type: ignore
            engine.orch.analyze_idea = lambda novel_id: store.load_novel(novel_id)  # type: ignore
            engine.orch.auto_next_chapter = fake_next  # type: ignore

            # One chapter soft-fails (JSON etc.) then continues — book must not die.
            def soft_then_ok(novel_id, **kwargs):
                calls["n"] += 1
                n = store.load_novel(novel_id)
                if calls["n"] == 2:
                    return engine.orch._set_run(
                        novel_id,
                        status="running",
                        step="skipped",
                        soft_error="模型没有返回可解析的 JSON（已自动重试）。摘要：截断",
                        message="本章失败已跳过",
                    )
                num = sum(1 for ch in n.get("chapters") or [] if ch.get("status") == "committed") + 1
                n.setdefault("chapters", []).append(
                    {
                        "number": num,
                        "title": f"第{num}章",
                        "text": "正文",
                        "status": "committed",
                        "outline": {"beats": ["a"]},
                        "arc_index": 1,
                    }
                )
                store.save_novel(n)
                return engine.orch._set_run(
                    novel_id,
                    status="running",
                    step="done",
                    last_finished=num,
                    current_chapter=num,
                )

            engine.orch.auto_next_chapter = soft_then_ok  # type: ignore
            calls["n"] = 0
            done = engine.write_book(novel["id"], target_chapters=3, auto_commit=True)
            self.assertEqual(done["run"]["status"], "idle")
            self.assertEqual(done["run"]["step"], "book_done")
            self.assertEqual(done["run"]["done"], 3)
            self.assertEqual(
                sum(1 for ch in done["chapters"] if ch["status"] == "committed"),
                3,
            )

            # Resume path still works after interrupt-style partial progress
            calls["n"] = 0

            def fake_next2(novel_id, **kwargs):
                n = store.load_novel(novel_id)
                num = sum(1 for ch in n.get("chapters") or [] if ch.get("status") == "committed") + 1
                n.setdefault("chapters", []).append(
                    {
                        "number": num,
                        "title": f"第{num}章",
                        "text": "正文",
                        "status": "committed",
                        "outline": {"beats": ["a"]},
                        "arc_index": 1,
                    }
                )
                store.save_novel(n)
                return engine.orch._set_run(
                    novel_id,
                    status="idle",
                    step="done",
                    last_finished=num,
                    current_chapter=num,
                )

            engine.orch.auto_next_chapter = fake_next2  # type: ignore
            more = engine.write_book(novel["id"], target_chapters=5, resume=True)
            self.assertEqual(more["run"]["status"], "idle")
            self.assertEqual(more["run"]["step"], "book_done")
            self.assertEqual(more["run"]["done"], 5)


class VideoPipelineTests(unittest.TestCase):
    def test_short_story_only_and_queue_steps(self):
        from app.video.pipeline import VideoPipeline
        from app.video.providers import write_placeholder_png, write_silent_wav, write_placeholder_clip

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = Store(root)
            serial = store.create_novel({"topic": "长篇", "genre": "玄幻", "format": "serial"})
            # 类型分离后视频流水线仅接受 short_drama；短篇需显式改编（见 test_format_separation）
            short = store.create_novel({"topic": "短冲突", "genre": "都市", "format": "short_drama", "title": "雨夜"})
            short["chapters"] = [
                {
                    "number": 1,
                    "title": "终章",
                    "status": "committed",
                    "text": "主角在雨夜对峙，最终揭开真相。" * 8,
                    "outline": {"beats": ["对峙", "揭秘"]},
                }
            ]
            short["memory"] = {"characters": [{"name": "林澈", "role": "主角", "state": "决意"}]}
            store.save_novel(short)

            pipe = VideoPipeline(store, llm_factory=lambda role: None)

            with self.assertRaises(RuntimeError):
                pipe.create_or_open(serial["id"])

            proj = pipe.create_or_open(short["id"])
            self.assertEqual(proj["aspect"], "16:9")
            self.assertTrue((root / "novels" / short["id"] / "video" / "project.json").exists())

            # Force deterministic crew without LLM
            from app.video import crew as crew_mod

            novel = store.load_novel(short["id"])
            purify = crew_mod.director_purify(crew_mod.CrewLLM(lambda r: None), novel, episode_target=1, episode_sec=60)
            self.assertEqual(purify.get("episode_count_target"), 1)
            self.assertFalse((purify.get("purify_steps") or {}).get("outline"))
            # 集解析不再允许无模型兜底：用返回大纲/资产的假模型
            class _ParseCrew:
                def __init__(self):
                    self.n = 0

                def ask_json(self, *a, **k):
                    self.n += 1
                    if self.n == 1:
                        return {"episodes": [{"index": 1, "title": "第1集", "summary": "主角雨夜对峙，揭开真相。"}]}
                    return {
                        "characters": [{"name": "林澈", "role": "主角", "appearance": "短发"}],
                        "locations": [{"name": "雨夜街头", "visual": "雨夜"}],
                    }

            parsed = crew_mod.run_episode_parse_steps(
                _ParseCrew(), novel, episode_target=1, episode_sec=60
            )
            self.assertTrue((parsed.get("episode_outline") or {}).get("episodes"))
            purify.update(
                {
                    "characters": parsed.get("characters") or [],
                    "locations": parsed.get("locations") or [],
                    "scenes": parsed.get("scenes") or [],
                    "episode_outline": parsed.get("episode_outline"),
                    "episode_ledger": parsed.get("episode_ledger"),
                }
            )
            ep0 = (parsed.get("episode_outline") or {}).get("episodes") or [{"index": 1, "title": "第1集", "target_sec": 60}]
            pack = crew_mod.write_crew_pack(
                crew_mod.CrewLLM(lambda r: None),
                novel,
                purify,
                episode=ep0[0],
            )
            self.assertTrue(pack.get("shots"))
            for sh in pack["shots"]:
                self.assertGreaterEqual(float(sh["target_sec"]), 4.0)  # 单镜 4–8 秒
                self.assertLessEqual(float(sh["target_sec"]), 8.0)

            # Seed project as if confirm done
            proj["purify"] = purify
            proj["episode_outline"] = parsed.get("episode_outline")
            proj["duration"] = {"status": "confirmed", "total_sec": 60, "confirmed": True, "suggest": {}}
            proj["reviews"] = {"script": {"pass": True, "notes": "ok"}}
            proj["episode_count"] = 1
            from app.video.project import save_project

            save_project(root, proj)

            class FakeCrew:
                def ask_json(self, *a, **k):
                    return {}

            pipe._crew = lambda: FakeCrew()  # type: ignore
            # unit tests force placeholder providers (no GPU model download)
            from app.video.project import load_project as _lp

            p = _lp(root, short["id"])
            p["providers"] = {"image": "placeholder", "tts": "placeholder", "video": "placeholder"}
            p["crew_pack"] = pack
            p["purify"] = purify
            p["episode_outline"] = parsed.get("episode_outline")
            p["novel_analysis"] = {"done": True, "characters": [{"name": "林澈"}]}
            p["episode_count_locked"] = True
            p["episode_count_target"] = 1
            shots = list(pack.get("shots") or [])
            clips = []
            for sh in shots:
                sh2 = {
                    **sh,
                    "engine": sh.get("engine") or "ltx",
                    "location": "雨夜",
                    "bg_image": "bg.png",
                }
                clips.append(
                    {
                        "id": sh.get("shot_id") or f"E01_{len(clips)+1:02d}",
                        "shot": sh2,
                        "status": "ready",
                        "assets": {"bg": "bg.png"},
                        "reviews": {},
                    }
                )
            p["episodes"] = [
                {
                    "index": 1,
                    "title": (ep0[0].get("title") if ep0 else "第1集"),
                    "clips": clips,
                    "status": "ready",
                }
            ]
            from app.video.workflow import mark_completed as _mark
            for sid in (
                "analyze_novel",
                "purify",
                "episode_parse",
                "cast_characters",
                "scene_refs",
                "analyze_episodes",
            ):
                _mark(p, sid)
            # 直接构造队列，避免旧 _run_crew_and_queue / 闸门耦合
            p["queue"] = [
                {"ep": 1, "clip": c["id"], "step": "storyboard"}
                for c in clips
            ]
            p["status"] = "queued"
            p["locks"] = {
                "characters": [
                    {
                        "name": "林澈",
                        "face_id": "face_林澈",
                        "ref_images": ["cast/林澈.png"],
                        "ip_adapter": {"enabled": True},
                    }
                ],
                "locations": [{"name": "雨夜", "ref_images": ["bg.png"], "scene_id": "雨夜"}],
            }
            p["bg_library"] = {"雨夜": "bg.png", "zhuye": "bg.png"}
            # placeholder cover
            vroot = root / "novels" / short["id"] / "video"
            vroot.mkdir(parents=True, exist_ok=True)
            (vroot / "cover.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 64)
            (vroot / "cast").mkdir(exist_ok=True)
            from app.video.providers import write_placeholder_png
            write_placeholder_png(vroot / "cast" / "林澈.png")
            write_placeholder_png(vroot / "bg.png")
            save_project(root, p)
            proj2 = _lp(root, short["id"])
            self.assertEqual(proj2["status"], "queued")
            self.assertGreater(len(proj2["queue"]), 0)
            chars = proj2["locks"]["characters"]
            self.assertTrue(chars[0].get("face_id"))
            self.assertTrue(chars[0].get("ip_adapter", {}).get("enabled"))
            self.assertTrue(chars[0].get("ref_images"))
            cover = root / "novels" / short["id"] / "video" / "cover.png"
            self.assertTrue(cover.exists())
            self.assertGreater(cover.stat().st_size, 50)

            # process storyboard + image_review + tts (face lock must pass)
            before = proj2["queue_cursor"]
            proj3 = pipe.process_queue(short["id"], max_steps=3)
            self.assertEqual(proj3["queue_cursor"], before + 3)
            cl0 = proj3["episodes"][0]["clips"][0]
            self.assertIn(cl0["status"], {"voiced", "image_approved", "storyboarded", "requeued_face"})
            meta = (cl0.get("assets") or {}).get("storyboard_meta") or {}
            self.assertTrue(meta.get("ip_adapter_applied"))
            self.assertTrue(meta.get("face_ids"))

            # retry append
            clip_id = cl0["id"]
            qlen = len(proj3["queue"])
            pipe.retry_clip(short["id"], ep=1, clip_id=clip_id, from_step="storyboard")
            proj4 = pipe.status(short["id"])["project"]
            self.assertGreater(len(proj4["queue"]), qlen)

            # provider helpers
            p = root / "t.png"
            write_placeholder_png(p, title="t")
            w = root / "a.wav"
            write_silent_wav(w, seconds=0.5)
            c = root / "c.mp4"
            meta = write_placeholder_clip(c, image=p, audio=w, seconds=0.5, title="c")
            self.assertIn("provider", meta)

            z = pipe.export(short["id"], force=True)
            self.assertTrue(Path(z["zip"]).exists())

    def test_face_gate_rejects_without_ip_adapter(self):
        from app.video.face_lock import face_gate, normalize_clip_sec

        self.assertEqual(normalize_clip_sec(3), 4.0)
        self.assertEqual(normalize_clip_sec(6), 6.0)
        self.assertEqual(normalize_clip_sec(11), 8.0)
        bad = face_gate(
            binding={"bound": [{"face_id": "f1", "name": "A", "ref_images": ["a.png"], "ip_adapter": {"enabled": True}}], "missing": []},
            asset_meta={"face_ids": [], "ip_adapter_applied": False},
        )
        self.assertFalse(bad["pass"])
        ok = face_gate(
            binding={"bound": [{"face_id": "f1", "name": "A", "ref_images": ["a.png"], "ip_adapter": {"enabled": True}}], "missing": []},
            asset_meta={"face_ids": ["f1"], "ip_adapter_applied": True, "face_match": 0.9},
        )
        self.assertTrue(ok["pass"])

    def test_list_novels_includes_video_pointer(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            novel = store.create_novel({"topic": "短", "format": "short_story", "title": "A"})
            novel["meta"]["video"] = {"has_project": True, "cover": "cover.png", "status": "queued"}
            store.save_novel(novel)
            items = store.list_novels()
            hit = next(x for x in items if x["id"] == novel["id"])
            self.assertTrue(hit["video"]["has_project"])
            self.assertEqual(hit["video"]["cover"], "cover.png")


if __name__ == "__main__":
    unittest.main()

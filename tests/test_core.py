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
            self.assertGreaterEqual(len(catalog["agents"]), 6)
            self.assertGreaterEqual(len(catalog["tools"]), 10)
            self.assertIn("ideation.md", catalog["skills"])
            tools = ToolKit(store)
            novel = tools.call("create_novel", meta={"topic": "工具层建书", "genre": "奇幻"})
            loaded = tools.call("get_novel", novel_id=novel["id"])
            self.assertEqual(loaded["meta"]["topic"], "工具层建书")
            names = {a["name"] for a in catalog["agents"]}
            self.assertEqual(
                names,
                {"ideation", "architect", "planner", "writer", "reviewer", "memory"},
            )
            roles = {a["name"]: a.get("model_role") for a in catalog["agents"]}
            self.assertEqual(roles["writer"], "write")
            self.assertEqual(roles["reviewer"], "review")
            self.assertEqual(roles["memory"], "review")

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

            with self.assertRaises(RuntimeError):
                engine.write_book(novel["id"], target_chapters=3, auto_commit=True)
            saved = store.load_novel(novel["id"])
            self.assertEqual(saved["run"]["task"], "write_book")
            self.assertEqual(saved["run"]["status"], "error")
            self.assertEqual(saved["run"]["done"], 1)
            self.assertEqual(saved["run"]["goal_chapters"], 3)

            calls["n"] = 10  # avoid fail branch

            def fake_next2(novel_id, **kwargs):
                n = store.load_novel(novel_id)
                num = len(n.get("chapters") or []) + 1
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
            done = engine.write_book(novel["id"], target_chapters=3, resume=True)
            self.assertEqual(done["run"]["status"], "idle")
            self.assertEqual(done["run"]["step"], "book_done")
            self.assertEqual(done["run"]["done"], 3)
            self.assertEqual(
                sum(1 for ch in done["chapters"] if ch["status"] == "committed"),
                3,
            )


if __name__ == "__main__":
    unittest.main()

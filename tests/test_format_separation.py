import json
import tempfile
import unittest
from pathlib import Path

from app.formats import FORMAT_SERIAL, FORMAT_SHORT_DRAMA, FORMAT_SHORT_STORY, normalize_format
from app.store import Store
from app.video.pipeline import VideoPipeline
from app.video.project import ensure_project, save_project


class FormatSeparationTests(unittest.TestCase):
    def _make_pipe(self, tmp):
        store = Store(Path(tmp))
        return store, VideoPipeline(store, llm_factory=lambda role: None)

    def _make_source(self, store, fmt="short_story", title="雨夜"):
        n = store.create_novel({"title": title, "topic": "雨夜对峙", "format": fmt})
        n["chapters"] = [
            {"number": 1, "title": "第一章", "text": "雨夜对峙，真相揭开。" * 12},
            {"number": 2, "title": "第二章", "text": "第二天，主角离开。" * 12},
        ]
        n["story_bible"] = {
            "characters": [
                {
                    "name": "林澈",
                    "role": "主角",
                    "face_id": "face_lin",
                    "voice_id": "voice_lin",
                    "ref_images": ["cast/林澈.png"],
                }
            ],
            "scenes": [
                {"name": "雨夜街头", "scene_id": "scene_street", "ref_images": ["bg/street.png"]}
            ],
        }
        store.save_novel(n)
        return store.load_novel(n["id"])

    def test_format_enum_only_three_canonical_values(self):
        self.assertEqual(normalize_format("短篇"), FORMAT_SHORT_STORY)
        self.assertEqual(normalize_format("短故事"), FORMAT_SHORT_STORY)
        self.assertEqual(normalize_format("drama"), FORMAT_SHORT_DRAMA)
        self.assertEqual(normalize_format("短剧"), FORMAT_SHORT_DRAMA)
        self.assertEqual(normalize_format("连载"), FORMAT_SERIAL)
        self.assertEqual(normalize_format("unknown-format"), FORMAT_SERIAL)
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            n = store.create_novel({"title": "类型", "format": "短剧", "topic": "x"})
            self.assertEqual(n["meta"]["format"], FORMAT_SHORT_DRAMA)
            self.assertEqual(n["meta"]["project_type"], FORMAT_SHORT_DRAMA)
            self.assertEqual(n["project_type"], FORMAT_SHORT_DRAMA)

    def test_short_story_cannot_open_video_or_run_episode_draft_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            store, pipe = self._make_pipe(tmp)
            src = self._make_source(store, "short_story")
            self.assertEqual(pipe.status(src["id"])["adaptation_required"], True)
            with self.assertRaises(RuntimeError):
                pipe.create_or_open(src["id"])
            # Even a legacy short_story that already has a video project cannot run 集解析.
            ensure_project(store.root, src["id"], title=src["meta"]["title"])
            with self.assertRaises(RuntimeError):
                pipe.parse_episodes(src["id"])
            with self.assertRaises(RuntimeError):
                pipe.resplit_source_text(src["id"])
            with self.assertRaises(RuntimeError):
                pipe.update_short_drama(src["id"], {"episodes": []})

    def test_adapt_short_story_creates_new_project_and_preserves_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            store, pipe = self._make_pipe(tmp)
            src = self._make_source(store, "short_story")
            before = store.load_novel(src["id"])
            res = pipe.adapt_to_short_drama(src["id"], episode_count=2, episode_sec=120)
            new_id = res["novel"]["id"]
            self.assertNotEqual(new_id, src["id"])
            self.assertEqual(res["derived_project_type"], FORMAT_SHORT_DRAMA)
            self.assertEqual(res["source_format"], FORMAT_SHORT_STORY)
            self.assertEqual(res["source_novel_id"], src["id"])

            novel = store.load_novel(new_id)
            self.assertEqual(novel["meta"]["format"], FORMAT_SHORT_DRAMA)
            self.assertEqual(novel["meta"]["project_type"], FORMAT_SHORT_DRAMA)
            self.assertEqual(novel["meta"]["derived_project_type"], FORMAT_SHORT_DRAMA)
            self.assertEqual(novel["meta"]["adapted_from"], src["id"])
            self.assertEqual(novel["meta"]["source_format"], FORMAT_SHORT_STORY)
            self.assertEqual(novel["project_type"], FORMAT_SHORT_DRAMA)

            proj = res["project"]
            self.assertEqual(proj["project_type"], FORMAT_SHORT_DRAMA)
            self.assertEqual(proj["derived_project_type"], FORMAT_SHORT_DRAMA)
            self.assertEqual(proj["source"], "adapted_short_story")
            self.assertEqual(proj["source_label"], "短篇改编")
            self.assertEqual(proj["source_novel_id"], src["id"])
            self.assertEqual(res["workflow"]["completed"].get("purify"), True)
            # Waits at episode_parse/逐场剧本 before slicing.
            self.assertFalse(res["workflow"]["completed"].get("analyze_episodes"))

            # Locks/assets inherited without regenerating IDs.
            chars = novel["story_bible"]["characters"]
            self.assertEqual(chars[0]["face_id"], "face_lin")
            self.assertEqual(chars[0]["voice_id"], "voice_lin")
            self.assertEqual(chars[0]["ref_images"], ["cast/林澈.png"])
            scenes = novel["story_bible"]["scenes"]
            self.assertEqual(scenes[0]["scene_id"], "scene_street")
            self.assertEqual(scenes[0]["ref_images"], ["bg/street.png"])

            # Original short story untouched.
            after = store.load_novel(src["id"])
            self.assertEqual(after["meta"]["format"], FORMAT_SHORT_STORY)
            self.assertEqual(after["meta"]["title"], before["meta"]["title"])
            self.assertEqual(len(after["chapters"]), len(before["chapters"]))
            for ch_b, ch_a in zip(before["chapters"], after["chapters"]):
                self.assertEqual(ch_a["text"], ch_b["text"])

            st = pipe.status(new_id)
            self.assertEqual(st["source_label"], "短篇改编")
            self.assertFalse(st["native_video"])
            self.assertFalse(st["adaptation_required"])
            # The new adapted short_drama can open the video pipeline natively.
            opened = pipe.create_or_open(new_id)
            self.assertEqual(opened["derived_project_type"], FORMAT_SHORT_DRAMA)

    def test_adapt_serial_marks_long_adaptation(self):
        with tempfile.TemporaryDirectory() as tmp:
            store, pipe = self._make_pipe(tmp)
            src = self._make_source(store, "serial", title="长篇源")
            res = pipe.adapt_to_short_drama(src["id"], episode_count=2, episode_sec=120)
            self.assertEqual(res["source_format"], FORMAT_SERIAL)
            self.assertEqual(res["project"]["source"], "adapted_serial")
            self.assertEqual(res["project"]["source_label"], "长篇改编")
            self.assertEqual(store.load_novel(src["id"])["meta"]["format"], FORMAT_SERIAL)

    def test_short_drama_is_not_adapted_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            store, pipe = self._make_pipe(tmp)
            n = store.create_novel({"title": "原生短剧", "topic": "对峙", "format": "short_drama"})
            with self.assertRaises(RuntimeError):
                pipe.adapt_to_short_drama(n["id"])

    def test_short_drama_create_or_open_native(self):
        with tempfile.TemporaryDirectory() as tmp:
            store, pipe = self._make_pipe(tmp)
            n = store.create_novel({"title": "原生短剧", "topic": "对峙", "format": "short_drama"})
            proj = pipe.create_or_open(n["id"])
            self.assertEqual(proj["type"], FORMAT_SHORT_DRAMA)
            self.assertEqual(proj["derived_project_type"], FORMAT_SHORT_DRAMA)
            self.assertEqual(proj["source"], "native_short_drama")
            self.assertEqual(proj["source_label"], "原生短剧")
            st = pipe.status(n["id"])
            self.assertEqual(st["source_label"], "原生短剧")
            self.assertTrue(st["native_video"])
            self.assertFalse(st["adaptation_required"])

    def test_book_desk_path_redirects_short_drama_to_video_studio(self):
        import app.main as main

        with tempfile.TemporaryDirectory() as tmp:
            orig_store = main.store
            try:
                store = Store(Path(tmp))
                main.store = store
                drama = store.create_novel(
                    {"title": "原生短剧", "topic": "对峙", "format": "short_drama"}
                )
                resp = main.book_desk_route(drama["id"])
                self.assertEqual(resp.status_code, 302)
                self.assertEqual(
                    resp.headers["location"], f"/#/book/{drama['id']}/video/draft"
                )
                story = store.create_novel(
                    {"title": "短篇源", "topic": "雨夜", "format": "short_story"}
                )
                resp_story = main.book_desk_route(story["id"])
                self.assertEqual(resp_story.status_code, 302)
                self.assertEqual(resp_story.headers["location"], f"/#/book/{story['id']}")
            finally:
                main.store = orig_store

    def test_desk_html_has_no_drama_tab_and_studio_has_draft_page(self):
        root = Path(__file__).resolve().parent.parent
        html = (root / "app" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn('data-tab="drama"', html)
        self.assertIn('data-vpage="draft"', html)
        self.assertIn("返回书架", html)
        js = (root / "app" / "static" / "js" / "app.js").read_text(encoding="utf-8")
        self.assertNotIn('tab === "drama"', js)
        self.assertNotIn("data-sd-video", js)
        self.assertIn('page: page || "draft"', js)

    def test_agent_cross_intent_boundaries(self):
        from app.agents.chat_agents import mismatch_notice

        msg = mismatch_notice("short_story", "帮我把这篇短篇生成视频切片")
        self.assertIn("改编为短剧", msg)
        self.assertIn("番茄短篇", msg)
        msg2 = mismatch_notice("short_drama", "帮我写一篇短篇小说，逐章正文")
        self.assertIn("番茄短篇", msg2)
        self.assertIn("不会写成短篇小说", msg2)
        self.assertEqual(mismatch_notice("short_drama", "帮我写一个短剧底稿"), "")


if __name__ == "__main__":
    unittest.main()

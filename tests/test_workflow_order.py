"""Four-module video workflow gates and engine scheduling."""

from __future__ import annotations

import unittest

from app.video.engine_schedule import ENGINE_H3, ENGINE_LTX, choose_engine, stamp_shot_assets
from app.video.workflow import (
    WorkflowGateError,
    mark_completed,
    previous_incomplete,
    require_freeze,
    require_stage,
    sync_workflow,
)


class WorkflowOrderTests(unittest.TestCase):
    def test_order_requires_analyze_before_purify(self):
        proj = {"workflow": {}, "locks": {}, "purify": {}, "reviews": {}, "duration": {}}
        sync_workflow(proj)
        self.assertEqual(previous_incomplete(proj, "purify"), "analyze_novel")
        with self.assertRaises(WorkflowGateError):
            require_stage(proj, "purify")

    def test_mark_purify_does_not_freeze_setting_pack(self):
        proj = {
            "novel_analysis": {"done": True, "characters": [{"name": "李明"}]},
            "episode_count_locked": True,
            "episode_count_target": 3,
            "render": {},
            "locks": {"style": {}},
            "workflow": {},
        }
        sync_workflow(proj)
        mark_completed(proj, "purify")
        self.assertFalse(proj["workflow"]["freezes"]["setting_pack"])

    def test_mark_episode_parse_freezes_setting_pack(self):
        proj = {
            "novel_analysis": {"done": True, "characters": [{"name": "李明"}]},
            "episode_count_locked": True,
            "episode_count_target": 3,
            "episode_outline": {"done": True, "episodes": [{"index": 1, "title": "第1集"}]},
            "render": {},
            "locks": {"style": {}},
            "workflow": {},
        }
        sync_workflow(proj)
        mark_completed(proj, "episode_parse")
        self.assertTrue(proj["workflow"]["freezes"]["setting_pack"])
        self.assertTrue((proj.get("render") or {}).get("frozen"))

    def test_visual_freeze_blocks_shots(self):
        proj = {
            "novel_analysis": {"done": True, "characters": [{"name": "A"}]},
            "episode_count_locked": True,
            "episode_count_target": 1,
            "episode_outline": {"done": True, "episodes": [{"index": 1, "title": "第1集"}]},
            "locks": {
                "characters": [{"name": "A", "ref_images": ["a.png"]}],
                "locations": [{"name": "办公室", "ref_images": []}],
            },
            "workflow": {},
        }
        sync_workflow(proj)
        mark_completed(proj, "purify")
        mark_completed(proj, "episode_parse")
        mark_completed(proj, "cast_characters")
        with self.assertRaises(WorkflowGateError):
            require_freeze(proj, "visual_constitution", trying="analyze_episodes")


class EngineScheduleTests(unittest.TestCase):
    def test_dialogue_uses_h3(self):
        s = choose_engine({"dialogue": "你好", "cast": ["李明"], "framing": "近景"})
        self.assertEqual(s["engine"], ENGINE_H3)

    def test_empty_uses_ltx(self):
        s = choose_engine({"shot_kind": "empty", "dialogue": "", "cast": []})
        self.assertEqual(s["engine"], ENGINE_LTX)

    def test_stamp_binds_face_and_scene(self):
        locks = {
            "characters": [
                {
                    "name": "李明",
                    "face_id": "face_李明",
                    "tts_voice": "zh-CN-YunxiNeural",
                    "voice_id": "zh-CN-YunxiNeural",
                }
            ],
            "locations": [{"name": "办公室", "id": "office_V1", "scene_id": "办公室_V1", "ref_images": ["bg.png"]}],
        }
        sh = stamp_shot_assets(
            {"cast": ["李明"], "location": "办公室", "dialogue": "开会吧", "framing": "特写"},
            locks=locks,
            bg_library={"bangongshi": "bg.png"},
        )
        self.assertEqual(sh.get("face_id"), "face_李明")
        self.assertTrue(sh.get("scene_id") or sh.get("scene_asset_id"))
        self.assertEqual(sh.get("engine"), ENGINE_H3)


class H3StatusTests(unittest.TestCase):
    def test_ref2va_status_clear(self):
        from app.video.h3_worker import ref2va_status

        st = ref2va_status()
        self.assertIn("ready", st)
        self.assertIn("engine", st)
        if not st.get("ready"):
            self.assertEqual(st.get("error"), "ref2va_weights_incomplete")


if __name__ == "__main__":
    unittest.main()


class EpisodeParseGateTests(unittest.TestCase):
    def test_order_has_episode_parse_after_purify_before_cast(self):
        from app.video.workflow import STAGE_IDS

        self.assertEqual(
            STAGE_IDS,
            [
                "analyze_novel",
                "purify",
                "episode_parse",
                "cast_characters",
                "scene_refs",
                "analyze_episodes",
                "generate_images",
            ],
        )

    def test_episode_parse_blocked_until_purify(self):
        proj = {
            "novel_analysis": {"done": True, "characters": [{"name": "A"}]},
            "workflow": {},
        }
        sync_workflow(proj)
        self.assertEqual(previous_incomplete(proj, "episode_parse"), "purify")
        with self.assertRaises(WorkflowGateError):
            require_stage(proj, "episode_parse")

    def test_cast_blocked_until_episode_parse(self):
        proj = {
            "novel_analysis": {"done": True, "characters": [{"name": "A"}]},
            "episode_count_locked": True,
            "episode_count_target": 2,
            "workflow": {},
        }
        sync_workflow(proj)
        mark_completed(proj, "purify")
        self.assertEqual(previous_incomplete(proj, "cast_characters"), "episode_parse")
        with self.assertRaises(WorkflowGateError):
            require_stage(proj, "cast_characters")
        proj["episode_outline"] = {"done": True, "episodes": [{"index": 1, "title": "第1集"}]}
        mark_completed(proj, "episode_parse")
        self.assertIsNone(previous_incomplete(proj, "cast_characters"))

    def test_shots_blocked_until_scenes_after_episode_parse(self):
        proj = {
            "novel_analysis": {"done": True, "characters": [{"name": "A"}]},
            "episode_count_locked": True,
            "episode_count_target": 1,
            "episode_outline": {"done": True, "episodes": [{"index": 1, "title": "第1集"}]},
            "locks": {
                "characters": [{"name": "A", "ref_images": ["a.png"]}],
                "locations": [{"name": "办公室", "ref_images": []}],
            },
            "screenplay": {"episodes": [{"index": 1, "scenes": [{"id": "SC01", "clips": [{"id": "SC01_01"}]}]}]},
            "workflow": {},
        }
        sync_workflow(proj)
        mark_completed(proj, "purify")
        mark_completed(proj, "episode_parse")
        mark_completed(proj, "cast_characters")
        self.assertEqual(previous_incomplete(proj, "analyze_episodes"), "scene_refs")
        with self.assertRaises(WorkflowGateError):
            require_stage(proj, "analyze_episodes")
        proj["locks"]["locations"] = [{"name": "办公室", "ref_images": ["bg.png"]}]
        proj["bg_library"] = {"bangongshi": "bg.png"}
        proj["locks"]["visual_frozen"] = True
        mark_completed(proj, "scene_refs")
        self.assertIsNone(previous_incomplete(proj, "analyze_episodes"))
        require_stage(proj, "analyze_episodes")


class VideoAgentMatrixTests(unittest.TestCase):
    def test_agents_load_multiple_skills(self):
        from app.agents.roles import (
            ChiefReviewerAgent,
            ScriptExtractorAgent,
            ShotDirectorAgent,
            VideoCrewAgent,
            VisionTranslatorAgent,
        )

        for cls, n in (
            (ScriptExtractorAgent, 4),
            (VisionTranslatorAgent, 3),
            (ShotDirectorAgent, 4),
            (VideoCrewAgent, 2),
            (ChiefReviewerAgent, 2),
        ):
            agent = cls(lambda role: None, None)
            self.assertEqual(len(agent.skill_names()), n, cls.__name__)
            self.assertTrue(agent.skill.strip(), cls.__name__)
            self.assertEqual(agent.info()["skills"], agent.skill_names())

    def test_shot_director_skill_forces_4_to_8(self):
        from app.agents.video_matrix import agent_skill_block

        block = agent_skill_block("shot_director")
        self.assertIn("4–8 秒", block)
        self.assertIn("禁止写 8–12 秒", block)


class EpisodeParseStepsTests(unittest.TestCase):
    def test_assign_source_text_splits_into_n(self):
        from app.video.crew import assign_source_text_to_episodes, MAX_EPISODES

        self.assertGreaterEqual(MAX_EPISODES, 200)
        novel = {
            "chapters": [
                {"number": i, "title": f"章{i}", "text": f"正文{i} " * 20}
                for i in range(1, 9)
            ]
        }
        outline = [{"index": i, "title": f"第{i}集"} for i in range(1, 5)]
        parts = assign_source_text_to_episodes(novel, outline, 4)
        self.assertEqual(len(parts), 4)
        self.assertTrue(all(p.get("source_text") for p in parts))
        self.assertEqual(sum(len(p.get("chapters") or []) for p in parts), 8)

    def test_plan_allows_80_episodes(self):
        from app.video.crew import compute_episode_plan

        plan = compute_episode_plan({"chapters": [{"number": 1, "text": "hi"}]}, episode_count=80, episode_sec=120)
        self.assertEqual(plan["episode_count"], 80)
        self.assertEqual(plan["episode_sec"], 120)



class SettingFreezeGateTests(unittest.TestCase):
    def _parsed_proj(self):
        return {
            "novel_analysis": {"done": True, "characters": [{"name": "李明"}]},
            "episode_count_locked": True,
            "episode_count_target": 3,
            "episode_outline": {"done": True, "episodes": [{"index": 1, "title": "第1集"}]},
            "render": {},
            "locks": {"style": {}},
            "workflow": {},
        }

    def test_outline_alone_does_not_freeze_setting(self):
        proj = self._parsed_proj()
        wf = sync_workflow(proj)
        self.assertTrue(wf["completed"]["episode_parse"])
        self.assertFalse(wf["freezes"]["setting_pack"])
        with self.assertRaises(WorkflowGateError):
            require_freeze(proj, "setting_pack", trying="cast_characters")

    def test_stale_inferred_freeze_without_confirm_is_cleared(self):
        proj = self._parsed_proj()
        proj["workflow"] = {"freezes": {"setting_pack": True}}
        wf = sync_workflow(proj)
        self.assertFalse(wf["freezes"]["setting_pack"])

    def test_user_confirm_freezes_setting(self):
        proj = self._parsed_proj()
        sync_workflow(proj)
        mark_completed(proj, "episode_parse")
        proj["setting_confirmed"] = True
        wf = sync_workflow(proj)
        self.assertTrue(wf["freezes"]["setting_pack"])
        require_freeze(proj, "setting_pack", trying="cast_characters")

    def test_legacy_confirmed_project_stays_frozen(self):
        proj = self._parsed_proj()
        mark_completed(proj, "episode_parse")
        wf = sync_workflow(proj)
        self.assertTrue(wf["freezes"]["setting_pack"])

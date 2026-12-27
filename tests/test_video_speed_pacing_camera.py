"""Acceptance tests for local video speed, pacing, and camera motion upgrade."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.video.api_adapters import MockVideoAdapter
from app.video.engine_schedule import (
    ENGINE_API,
    ENGINE_H3,
    choose_h3_steps,
    degrade_complex_camera_shot,
    enforce_pacing_and_alternation,
    estimate_episode_render_time,
    route_video_shot,
    split_narration_clauses,
    stamp_shot_assets,
)
from app.video.mixed_review import audit_mixed_cut_consistency
from app.video.performance import normalize_performance, steps_for_shot
from app.video.provider_registry import VideoRoutingRuntime, execute_routed_render
from app.video.vision_guard import FIRST_FRAME_IDENTITY_MIN, check_first_frame_identity_score
from app.video.workflow import (
    WorkflowGateError,
    confirm_scene_script,
    is_scene_script_confirmed,
    require_scene_confirmed,
    unconfirmed_scenes,
)


def _build_episode_raw_shots() -> list[dict]:
    """Build a realistic 1-episode shot list before pacing normalization."""
    shots: list[dict] = []
    for i in range(1, 11):
        long_line = (
            "你以为把合同藏起来就能瞒天过海吗，今晚之前我必须拿到全部原件和账本！"
            if i <= 5
            else "你先别急，听我把话说完。"
        )
        shots.append(
            {
                "shot_id": f"E01_DLG_{i:02d}",
                "cast": ["林澈", "苏婉"] if i in (2, 7) else ["林澈"],
                "dialogue": long_line,
                "framing": "中景",
                "performance_type": "multi_dialogue_small_action" if i in (2, 7) else "dialogue_small_action",
                "target_sec": 6.5 if i <= 5 else 4.5,
                "camera_motion_en": "subtle slow push-in toward speaker",
                "camera_purpose": "emotional_push",
                "camera_start_end": "中景 -> 近景",
            }
        )
    for i in range(1, 7):
        shots.append(
            {
                "shot_id": f"E01_REACT_{i:02d}",
                "cast": ["苏婉"],
                "shot_kind": "reaction",
                "is_reaction_shot": True,
                "framing": "特写",
                "performance_type": "reaction_silent",
                "target_sec": 4.2,
                "visual": "苏婉眼神微动，抿紧嘴唇",
            }
        )
    for i in range(1, 6):
        shots.append(
            {
                "shot_id": f"E01_EMPTY_{i:02d}",
                "cast": [],
                "shot_kind": "empty",
                "framing": "空镜",
                "target_sec": 5.0,
                "visual": "雨夜路灯下的潮湿青石板街道",
                "camera_motion_en": "gentle slow pan right across wet street",
            }
        )
    for i in range(1, 4):
        shots.append(
            {
                "shot_id": f"E01_ACT_{i:02d}",
                "cast": ["林澈"],
                "shot_kind": "action",
                "framing": "中全景",
                "performance_type": "action_walk_no_dialogue",
                "target_sec": 3.5,
                "visual": "林澈迈出两步停在窗边",
            }
        )
    for i in range(1, 3):
        shots.append(
            {
                "shot_id": f"E01_REDUNDANT_{i:02d}",
                "cast": [],
                "shot_kind": "transition",
                "dialogue": "",
                "visual": "过渡停顿",
                "target_sec": 3.0,
            }
        )
    return shots


class TestVideoSpeedPacingCamera(unittest.TestCase):
    def setUp(self) -> None:
        MockVideoAdapter.reset_mock_state()
        self.rt = VideoRoutingRuntime()

    def test_01_episode_pacing_shot_count_durations_and_alternation(self):
        raw = _build_episode_raw_shots()
        res = enforce_pacing_and_alternation(raw, prune_redundant=True)
        shots = res["shots"]

        self.assertTrue(res["in_target_range"], f"shot_count={res['shot_count']} not in 25-40")
        self.assertGreaterEqual(res["shot_count"], 25)
        self.assertLessEqual(res["shot_count"], 40)

        self.assertEqual(res["pruned_redundant"], 2)
        self.assertFalse(any("REDUNDANT" in str(s.get("shot_id")) for s in shots))

        self.assertGreater(res["mix"]["dialogue"], 0)
        self.assertGreater(res["mix"]["reaction"], 0)
        self.assertGreater(res["mix"]["empty"], 0)

        self.assertLessEqual(res["max_consecutive_same_size"], 2)
        self.assertGreater(res["alternation_fixes"], 0)

        for sh in shots:
            sec = float(sh["target_sec"])
            if str(sh.get("dialogue") or "").strip():
                self.assertGreaterEqual(sec, 4.0)
                self.assertLessEqual(sec, 5.0)
            else:
                self.assertGreaterEqual(sec, 2.0)
                self.assertLessEqual(sec, 3.0)

        clauses = split_narration_clauses("雨越下越大，整条街空无一人，只有巷口那盏旧路灯还在晃动。")
        self.assertGreaterEqual(len(clauses), 3)
        self.assertTrue(all(len(c) <= 18 for c in clauses))

    def test_02_speed_step_tiering_and_episode_runtime_reduction(self):
        for sh in (
            {"performance_type": "dialogue_closeup", "cast": ["林澈"], "dialogue": "你好"},
            {"performance_type": "dialogue_small_action", "cast": ["林澈"], "dialogue": "请坐"},
            {"performance_type": "reaction_silent", "cast": ["苏婉"], "shot_kind": "reaction"},
        ):
            st = choose_h3_steps(sh)
            self.assertEqual(st["h3_steps"], 4)
            self.assertEqual(st["step_tier"], "turbo_4")
            self.assertEqual(steps_for_shot(sh), 4)

        for sh in (
            {"performance_type": "multi_dialogue_small_action", "cast": ["林澈", "苏婉"], "dialogue": "走吧"},
            {"performance_type": "action_walk_no_dialogue", "cast": ["林澈"], "scene_need": "walk_in"},
            {"performance_type": "action_no_dialogue", "cast": ["林澈"]},
        ):
            st = choose_h3_steps(sh)
            self.assertEqual(st["h3_steps"], 8)
            self.assertEqual(st["step_tier"], "quality_8")
            self.assertEqual(steps_for_shot(sh), 8)

        paced = enforce_pacing_and_alternation(_build_episode_raw_shots())["shots"]
        est = estimate_episode_render_time(paced, ltx_available=True)
        self.assertGreaterEqual(est["reduction_pct"], 30.0, f"expected >=30% reduction, got {est}")
        self.assertGreater(est["counts"]["turbo_4"], est["counts"]["quality_8"])
        self.assertGreater(est["counts"]["ltx"], 0)

    def test_03_first_frame_identity_gate_scene_confirm_and_resident_batch_checks(self):
        self.assertAlmostEqual(FIRST_FRAME_IDENTITY_MIN, 0.55, places=2)
        bad = check_first_frame_identity_score(0.48)
        self.assertFalse(bad["ok"])
        self.assertTrue(bad["intercepted"])
        good = check_first_frame_identity_score(0.62)
        self.assertTrue(good["ok"])
        self.assertFalse(good["intercepted"])

        proj: dict = {}
        self.assertFalse(is_scene_script_confirmed(proj, 1, "SC01"))
        with self.assertRaises(WorkflowGateError):
            require_scene_confirmed(proj, 1, "SC01")
        confirm_scene_script(proj, 1, "SC01", confirmed=True)
        self.assertTrue(is_scene_script_confirmed(proj, 1, "SC01"))
        require_scene_confirmed(proj, 1, "SC01")
        self.assertEqual(unconfirmed_scenes(proj, 1, ["SC01", "SC02"]), ["SC02"])

        batch_src = Path("scripts/h3_resident_batch.py").read_text(encoding="utf-8")
        self.assertIn("DEFAULT_GPU_BLOCKS = 50", batch_src)
        self.assertIn("gpu_blocks 封顶 50", batch_src)
        self.assertIn("os.replace(", batch_src)
        self.assertIn("del pipe", batch_src)
        self.assertIn("gc.collect()", batch_src)
        self.assertIn("enable_tiling", batch_src)

    def test_04_pure_local_complex_camera_preserved_degraded_and_split(self):
        raw_shot = {
            "shot_id": "SC03_01",
            "cast": ["林澈"],
            "visual": "林澈在雨夜小巷转身警戒",
            "performance_type": "action_turn_no_dialogue",
            "target_sec": 3.0,
            "camera_motion_en": "smooth 180-degree orbit tracking shot around character",
            "camera_complexity": "complex",
            "needs_camera_motion": True,
            "camera_purpose": "reveal_surroundings",
            "camera_start_end": "中全景 -> 侧面近景",
        }
        norm = normalize_performance(dict(raw_shot))
        self.assertIn("orbit", norm["camera_motion_en"].lower())
        self.assertEqual(norm["camera_complexity"], "complex")
        self.assertTrue(norm["needs_camera_motion"])
        self.assertEqual(norm["camera_purpose"], "reveal_surroundings")
        self.assertEqual(norm["camera_start_end"], "中全景 -> 侧面近景")

        stamped = stamp_shot_assets(dict(raw_shot))
        self.assertIn("orbit", stamped["camera_motion_en"].lower())
        self.assertEqual(stamped["camera_complexity"], "complex")

        cfg = {"local_enabled": True, "h3_enabled": True, "ltx_enabled": True, "video_apis": []}
        dec = route_video_shot(stamped, cfg, h3_runnable=True, ltx_runnable=True)
        self.assertTrue(dec["ok"])
        self.assertEqual(dec["engine"], ENGINE_H3)
        self.assertTrue(dec["camera_degraded"])
        self.assertEqual(dec["camera_mode"], "static")
        self.assertIn("orbit", dec["camera_requested"].lower())

        sub_shots = degrade_complex_camera_shot(stamped)
        self.assertEqual(len(sub_shots), 2)
        self.assertTrue(all(s["camera_degraded"] for s in sub_shots))
        self.assertEqual(sub_shots[0]["framing"], "中全景")
        self.assertEqual(sub_shots[1]["framing"], "侧面近景")
        self.assertTrue(all("ken burns" not in str(s.get("camera_used") or "").lower() for s in sub_shots))

        with tempfile.TemporaryDirectory() as td:
            out_mp4 = Path(td) / "local_cam.mp4"
            meta = execute_routed_render(
                path=out_mp4,
                shot=stamped,
                image=None,
                audio=None,
                seconds=3.0,
                routing_cfg=cfg,
                local_render_fn=lambda eng: {"ok": True, "video_engine": eng, "path": str(out_mp4)},
                h3_runnable=True,
                ltx_runnable=True,
                runtime=self.rt,
            )
        self.assertTrue(meta["ok"])
        self.assertIn("orbit", meta["camera_requested"].lower())
        self.assertEqual(meta["camera_mode"], "static")
        self.assertTrue(meta["camera_degraded"])
        self.assertTrue(meta["camera_used"])

    def test_05_camera_capable_mock_api_receives_camera_motion_en(self):
        shot = {
            "shot_id": "SC04_01",
            "cast": ["林澈"],
            "visual": "林澈快步穿过走廊",
            "performance_type": "action_walk_no_dialogue",
            "target_sec": 3.0,
            "camera_motion_en": "smooth steadicam tracking shot following from side",
            "camera_complexity": "complex",
            "needs_camera_motion": True,
            "camera_purpose": "tracking",
            "camera_start_end": "走廊全景 -> 门前中景",
        }
        cfg = {
            "local_enabled": True,
            "h3_enabled": True,
            "ltx_enabled": True,
            "allow_complex_direct_api": True,
            "video_apis": [
                {
                    "id": "api_nocam",
                    "name": "无运镜API",
                    "provider_type": "mock",
                    "enabled": True,
                    "priority": 1,
                    "model": "basic-v1",
                    "capabilities": {"first_frame": True, "max_duration": 10, "camera_modes": ["static"]},
                },
                {
                    "id": "api_cam",
                    "name": "运镜API",
                    "provider_type": "mock",
                    "enabled": True,
                    "priority": 2,
                    "model": "cam-pro-v1",
                    "capabilities": {"first_frame": True, "max_duration": 10, "camera_modes": ["tracking", "orbit"]},
                },
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            out_mp4 = Path(td) / "api_cam.mp4"
            meta = execute_routed_render(
                path=out_mp4,
                shot=shot,
                image=None,
                audio=None,
                seconds=3.0,
                routing_cfg=cfg,
                local_render_fn=lambda eng: {"ok": True, "video_engine": eng},
                h3_runnable=True,
                ltx_runnable=True,
                runtime=self.rt,
                poll_interval_sec=0.0,
            )
        self.assertTrue(meta["ok"])
        self.assertEqual(meta["engine_used"], ENGINE_API)
        self.assertEqual(meta["api_id"], "api_cam")
        self.assertFalse(meta["camera_degraded"])
        self.assertEqual(meta["camera_mode"], "tracking")
        self.assertIn("steadicam tracking", meta["camera_used"].lower())
        stats = MockVideoAdapter.get_mock_stats("api_cam")
        self.assertEqual(stats["submit_count"], 1)
        self.assertEqual(stats["camera_motions"][0], "smooth steadicam tracking shot following from side")

    def test_06_mixed_review_camera_continuity_check(self):
        base_rm = {
            "engine_requested": ENGINE_H3,
            "api_id": "",
            "model": "h3_ref2va",
            "route_reason": "local",
            "complexity_score": 2.0,
            "fallback_chain": [],
            "remote_task_id": "",
            "cost_actual": 0.0,
            "lipsync_method": "h3_ref2va_native",
            "width": 1280,
            "height": 720,
            "fps": 24,
            "pix_fmt": "yuv420p",
            "colorspace": "bt709",
            "color_range": "tv",
        }
        smooth_clips = [
            {"id": "C1", "shot_kind": "action", "assets": {"render_meta": {**base_rm, "engine_used": ENGINE_API, "api_id": "api_cam", "camera_mode": "orbit", "camera_degraded": False}}},
            {"id": "C2", "shot_kind": "reaction", "assets": {"render_meta": {**base_rm, "engine_used": ENGINE_H3, "camera_mode": "static", "camera_degraded": False}}},
        ]
        res_ok = audit_mixed_cut_consistency(smooth_clips)
        self.assertTrue(res_ok["pass"], res_ok["issues"])

        jump_clips = [
            {"id": "C1", "shot_kind": "action", "assets": {"render_meta": {**base_rm, "engine_used": ENGINE_API, "api_id": "api_cam", "camera_mode": "orbit", "camera_degraded": False}}},
            {"id": "C2", "shot_kind": "dialogue", "assets": {"render_meta": {**base_rm, "engine_used": ENGINE_H3, "camera_mode": "static", "camera_degraded": False}}},
        ]
        res_bad = audit_mixed_cut_consistency(jump_clips)
        self.assertFalse(res_bad["pass"])
        self.assertIn("camera_continuity_jump", [x["code"] for x in res_bad["issues"]])

    def test_07_video_camera_md_cleaned_of_legacy_rules(self):
        txt = Path("app/skills/video_camera.md").read_text(encoding="utf-8")
        low = txt.lower()
        self.assertNotIn("ken burns", low)
        self.assertNotIn("svd", low)
        self.assertNotIn("motion_bucket_id", low)
        self.assertNotIn("4–8 秒", txt)
        self.assertNotIn("4-8 秒", txt)
        self.assertIn("camera_motion_en", txt)
        self.assertIn("camera_degraded", txt)
        self.assertIn("camera_modes", txt)


if __name__ == "__main__":
    unittest.main()

"""Unit tests for Local + Multi-API Video Generation Routing."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.store import Store
from app.video.api_adapters import (
    KlingVideoAdapter,
    MockVideoAdapter,
    STATUS_FAILED,
    STATUS_MODERATION_REJECTED,
    STATUS_QUEUED,
    STATUS_QUOTA_EXHAUSTED,
    STATUS_RATE_LIMITED,
    STATUS_RUNNING,
    STATUS_SUCCEEDED,
    STATUS_TIMEOUT,
)
from app.video.engine_schedule import (
    ENGINE_API,
    ENGINE_H3,
    ENGINE_LTX,
    classify_local_failure,
    route_video_shot,
    score_complexity,
)
from app.video.mixed_review import REQUIRED_RENDER_META_FIELDS, audit_mixed_cut_consistency
from app.video.provider_registry import VideoRoutingRuntime, execute_routed_render


def _mock_api(
    aid: str,
    *,
    priority: int = 1,
    enabled: bool = True,
    native_lipsync: bool = False,
    cost_limit: float = 50.0,
    max_duration: float = 10.0,
    extra: dict | None = None,
) -> dict:
    return {
        "id": aid,
        "name": f"Mock {aid}",
        "provider_type": "mock",
        "enabled": enabled,
        "priority": priority,
        "base_url": f"https://mock.local/{aid}",
        "api_key_env": "",
        "model": f"mock-model-{aid}",
        "capabilities": {
            "first_frame": True,
            "ref_image": True,
            "native_lipsync": native_lipsync,
            "max_duration": max_duration,
            "resolutions": ["720p"],
        },
        "max_concurrency": 2,
        "timeout_sec": 30,
        "cost_limit": cost_limit,
        "extra": dict(extra or {}),
    }


def _assert_render_meta_complete(tc: unittest.TestCase, meta: dict) -> None:
    for key in REQUIRED_RENDER_META_FIELDS:
        tc.assertIn(key, meta, f"render_meta missing required field: {key}")


class MultiApiVideoRoutingTests(unittest.TestCase):
    def setUp(self) -> None:
        MockVideoAdapter.reset_mock_state()
        self.rt = VideoRoutingRuntime()
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _local_ok(self, eng: str) -> dict:
        return {"ok": True, "provider": "local", "video_engine": eng}

    def _local_fail(self, msg: str = "face deformed / 脸崩") -> dict:
        return {"ok": False, "error": "local_failed", "error_message": msg, "video_engine": ENGINE_H3}

    # 1. Local all-on (default existing behavior preserved)
    def test_01_local_all_on_default_behavior(self) -> None:
        cfg = {
            "local_enabled": True,
            "h3_enabled": True,
            "ltx_enabled": True,
            "video_apis": [],
        }
        # Dialogue closeup -> H3
        sh_dlg = {"dialogue": "你好世界", "framing": "特写", "target_sec": 4.0}
        meta = execute_routed_render(
            path=self.tmp_path / "c1.mp4",
            shot=sh_dlg,
            image=None,
            audio=None,
            seconds=4.0,
            routing_cfg=cfg,
            local_render_fn=self._local_ok,
            h3_runnable=True,
            ltx_runnable=True,
            runtime=self.rt,
        )
        self.assertTrue(meta["ok"])
        self.assertEqual(meta["engine_used"], ENGINE_H3)
        self.assertEqual(meta["api_id"], "")
        self.assertEqual(meta["lipsync_method"], "h3_ref2va_native")
        _assert_render_meta_complete(self, meta)

        # Empty landscape -> LTX when runnable
        sh_empty = {"shot_kind": "empty", "cast": [], "visual": "清晨河面微风", "target_sec": 4.0}
        meta2 = execute_routed_render(
            path=self.tmp_path / "c2.mp4",
            shot=sh_empty,
            image=None,
            audio=None,
            seconds=4.0,
            routing_cfg=cfg,
            local_render_fn=self._local_ok,
            h3_runnable=True,
            ltx_runnable=True,
            runtime=self.rt,
        )
        self.assertTrue(meta2["ok"])
        self.assertEqual(meta2["engine_used"], ENGINE_LTX)
        _assert_render_meta_complete(self, meta2)

    # 2. Pure API mode (local_enabled=False)
    def test_02_pure_api_mode(self) -> None:
        cfg = {
            "local_enabled": False,
            "h3_enabled": True,
            "ltx_enabled": True,
            "video_apis": [
                _mock_api("api_b", priority=2, extra={"mock_cost": 2.0}),
                _mock_api("api_a", priority=1, extra={"mock_cost": 1.5}),
            ],
        }
        sh = {"shot_kind": "empty", "visual": "城市夜景", "target_sec": 4.0}
        local_called = {"n": 0}

        def _never_local(eng: str) -> dict:
            local_called["n"] += 1
            return self._local_ok(eng)

        meta = execute_routed_render(
            path=self.tmp_path / "pure.mp4",
            shot=sh,
            image=None,
            audio=None,
            seconds=4.0,
            routing_cfg=cfg,
            local_render_fn=_never_local,
            h3_runnable=True,
            ltx_runnable=True,
            runtime=self.rt,
            poll_interval_sec=0.0,
        )
        self.assertTrue(meta["ok"])
        self.assertEqual(local_called["n"], 0)
        self.assertEqual(meta["engine_used"], ENGINE_API)
        self.assertEqual(meta["api_id"], "api_a")  # priority 1 chosen over priority 2
        self.assertEqual(meta["route_reason"], "pure_online_api")
        self.assertEqual(meta["cost_actual"], 1.5)
        self.assertTrue(meta["remote_task_id"].startswith("mock_api_a_"))
        _assert_render_meta_complete(self, meta)

    # 3. Complex shot direct to API in hybrid mode
    def test_03_hybrid_complex_shot_direct_api(self) -> None:
        cfg = {
            "local_enabled": True,
            "h3_enabled": True,
            "ltx_enabled": True,
            "allow_complex_direct_api": True,
            "video_apis": [_mock_api("api_1", priority=1, extra={"mock_cost": 1.2})],
        }
        complex_shot = {
            "performance_type": "action_walk_no_dialogue",
            "scene_need": "cross_screen",
            "cast": ["陈默", "阿虎"],
            "camera_motion_en": "fast tracking orbit shot",
            "visual": "两人奔跑追逐穿过雨巷",
            "target_sec": 4.0,
        }
        comp = score_complexity(complex_shot)
        self.assertTrue(comp["is_complex"])
        self.assertGreaterEqual(comp["complexity_score"], 6.0)

        meta = execute_routed_render(
            path=self.tmp_path / "complex.mp4",
            shot=complex_shot,
            image=None,
            audio=None,
            seconds=4.0,
            routing_cfg=cfg,
            local_render_fn=self._local_ok,
            h3_runnable=True,
            ltx_runnable=True,
            runtime=self.rt,
            poll_interval_sec=0.0,
        )
        self.assertTrue(meta["ok"])
        self.assertEqual(meta["engine_used"], ENGINE_API)
        self.assertEqual(meta["api_id"], "api_1")
        self.assertEqual(meta["route_reason"], "hybrid_complex_direct_api")
        _assert_render_meta_complete(self, meta)

    # 4. Local failure upgrades to API
    def test_04_local_failure_upgrades_to_api(self) -> None:
        cfg = {
            "local_enabled": True,
            "h3_enabled": True,
            "ltx_enabled": False,
            "allow_complex_direct_api": False,
            "allow_local_fail_upgrade_api": True,
            "video_apis": [_mock_api("api_up", priority=1, extra={"mock_cost": 0.8})],
        }
        simple_shot = {"visual": "少年安静坐在河岸", "cast": ["陈默"], "target_sec": 4.0}
        meta = execute_routed_render(
            path=self.tmp_path / "upgrade.mp4",
            shot=simple_shot,
            image=None,
            audio=None,
            seconds=4.0,
            routing_cfg=cfg,
            local_render_fn=lambda eng: self._local_fail("face deformed / 脸崩"),
            h3_runnable=True,
            ltx_runnable=False,
            runtime=self.rt,
            poll_interval_sec=0.0,
        )
        self.assertTrue(meta["ok"])
        self.assertEqual(meta["engine_used"], ENGINE_API)
        self.assertEqual(meta["api_id"], "api_up")
        self.assertEqual(len(meta["fallback_chain"]), 1)
        self.assertEqual(meta["fallback_chain"][0]["failure_kind"], "quality")
        _assert_render_meta_complete(self, meta)

        # Verify environment failure classification too
        env_cls = classify_local_failure({"error_message": "CUDA out of memory / 显存不足"})
        self.assertEqual(env_cls["kind"], "environment")
        self.assertTrue(env_cls["recommend_upgrade_api"])

    # 5. API failure switches to next API & falls back to local; anti-loop when already upgraded
    def test_05_api_failure_switch_fallback_and_anti_loop(self) -> None:
        # 5a: api_1 fails -> switches to api_2 -> succeeds
        cfg = {
            "local_enabled": False,
            "video_apis": [
                _mock_api("api_1", priority=1, extra={"mock_query_sequence": [STATUS_FAILED]}),
                _mock_api("api_2", priority=2, extra={"mock_query_sequence": [STATUS_RUNNING, STATUS_SUCCEEDED]}),
            ],
        }
        sh = {"visual": "空镜山谷", "target_sec": 4.0}
        meta = execute_routed_render(
            path=self.tmp_path / "switch.mp4",
            shot=sh,
            image=None,
            audio=None,
            seconds=4.0,
            routing_cfg=cfg,
            local_render_fn=self._local_ok,
            runtime=self.rt,
            poll_interval_sec=0.0,
        )
        self.assertTrue(meta["ok"])
        self.assertEqual(meta["api_id"], "api_2")
        self.assertEqual(meta["fallback_chain"][0]["api_id"], "api_1")

        # 5b: all APIs fail on direct complex shot -> falls back to local H3
        cfg_fb = {
            "local_enabled": True,
            "h3_enabled": True,
            "ltx_enabled": False,
            "allow_complex_direct_api": True,
            "allow_api_fail_fallback_local": True,
            "video_apis": [
                _mock_api("api_fail1", priority=1, extra={"mock_query_sequence": [STATUS_TIMEOUT]}),
            ],
        }
        complex_sh = {"performance_type": "action_walk_no_dialogue", "visual": "奔跑", "target_sec": 4.0}
        meta_fb = execute_routed_render(
            path=self.tmp_path / "fb_local.mp4",
            shot=complex_sh,
            image=None,
            audio=None,
            seconds=4.0,
            routing_cfg=cfg_fb,
            local_render_fn=self._local_ok,
            h3_runnable=True,
            ltx_runnable=False,
            runtime=self.rt,
            poll_interval_sec=0.0,
        )
        self.assertTrue(meta_fb["ok"])
        self.assertEqual(meta_fb["engine_used"], ENGINE_H3)
        self.assertIn("api_fail_fallback_local", meta_fb["route_reason"])

        # 5c: ANTI-LOOP — shot upgraded from local failure must NOT bounce back to local!
        local_calls = {"n": 0}

        def _counting_local_fail(eng: str) -> dict:
            local_calls["n"] += 1
            return self._local_fail("动作失败")

        cfg_loop = {
            "local_enabled": True,
            "h3_enabled": True,
            "ltx_enabled": False,
            "allow_complex_direct_api": False,
            "allow_local_fail_upgrade_api": True,
            "allow_api_fail_fallback_local": True,
            "video_apis": [
                _mock_api("api_dead", priority=1, extra={"mock_query_sequence": [STATUS_FAILED]}),
            ],
        }
        meta_loop = execute_routed_render(
            path=self.tmp_path / "noloop.mp4",
            shot={"visual": "中景人物", "cast": ["陈默"], "target_sec": 4.0},
            image=None,
            audio=None,
            seconds=4.0,
            routing_cfg=cfg_loop,
            local_render_fn=_counting_local_fail,
            h3_runnable=True,
            ltx_runnable=False,
            runtime=self.rt,
            poll_interval_sec=0.0,
        )
        self.assertFalse(meta_loop["ok"])
        self.assertEqual(local_calls["n"], 1, "Must NOT bounce back to local after local->API upgrade fails!")
        self.assertEqual(meta_loop["error"], "api_upgrade_all_failed")

    # 6. Quota exhausted circuit-breaker skips tripped API on subsequent shots
    def test_06_quota_exhausted_circuit_breaker(self) -> None:
        cfg = {
            "local_enabled": False,
            "video_apis": [
                _mock_api("api_poor", priority=1, extra={"mock_submit_status": STATUS_QUOTA_EXHAUSTED}),
                _mock_api("api_rich", priority=2, extra={"mock_query_sequence": [STATUS_SUCCEEDED]}),
            ],
        }
        sh = {"visual": "夕阳江面", "target_sec": 4.0}
        # Shot 1 trips api_poor and succeeds on api_rich
        m1 = execute_routed_render(
            path=self.tmp_path / "q1.mp4",
            shot=sh,
            image=None,
            audio=None,
            seconds=4.0,
            routing_cfg=cfg,
            local_render_fn=self._local_ok,
            runtime=self.rt,
            poll_interval_sec=0.0,
        )
        self.assertTrue(m1["ok"])
        self.assertEqual(m1["api_id"], "api_rich")
        self.assertTrue(self.rt.is_tripped("api_poor"))
        self.assertEqual(MockVideoAdapter.get_mock_stats("api_poor")["submit_count"], 1)

        # Shot 2 must skip api_poor immediately (submit_count stays 1!)
        m2 = execute_routed_render(
            path=self.tmp_path / "q2.mp4",
            shot=sh,
            image=None,
            audio=None,
            seconds=4.0,
            routing_cfg=cfg,
            local_render_fn=self._local_ok,
            runtime=self.rt,
            poll_interval_sec=0.0,
        )
        self.assertTrue(m2["ok"])
        self.assertEqual(m2["api_id"], "api_rich")
        self.assertEqual(MockVideoAdapter.get_mock_stats("api_poor")["submit_count"], 1)

    # 7. Moderation rejection does not blind-retry same API
    def test_07_moderation_rejection_switches_api(self) -> None:
        cfg = {
            "local_enabled": True,
            "h3_enabled": True,
            "allow_complex_direct_api": True,
            "allow_api_fail_fallback_local": True,
            "video_apis": [
                _mock_api("api_strict", priority=1, extra={"mock_query_sequence": [STATUS_MODERATION_REJECTED]}),
                _mock_api("api_alt", priority=2, extra={"mock_query_sequence": [STATUS_SUCCEEDED]}),
            ],
        }
        sh = {"performance_type": "action_walk_no_dialogue", "visual": "雨夜追逐", "target_sec": 4.0}
        meta = execute_routed_render(
            path=self.tmp_path / "mod.mp4",
            shot=sh,
            image=None,
            audio=None,
            seconds=4.0,
            routing_cfg=cfg,
            local_render_fn=self._local_ok,
            h3_runnable=True,
            runtime=self.rt,
            poll_interval_sec=0.0,
        )
        self.assertTrue(meta["ok"])
        self.assertEqual(meta["api_id"], "api_alt")
        self.assertEqual(MockVideoAdapter.get_mock_stats("api_strict")["submit_count"], 1)
        self.assertEqual(meta["fallback_chain"][0]["status"], STATUS_MODERATION_REJECTED)

    # 8. Anti-double-billing: persist remote_task_id immediately; retry queries existing task
    def test_08_anti_double_billing_remote_task_id(self) -> None:
        persisted: list[dict] = []
        cfg = {
            "local_enabled": False,
            "video_apis": [
                _mock_api("api_idem", priority=1, extra={"mock_query_sequence": [STATUS_SUCCEEDED]}),
            ],
        }
        sh = {"visual": "晨雾稻田", "target_sec": 4.0}

        # First run: submits once and persists remote_task_id immediately
        m1 = execute_routed_render(
            path=self.tmp_path / "idem1.mp4",
            shot=sh,
            image=None,
            audio=None,
            seconds=4.0,
            routing_cfg=cfg,
            local_render_fn=self._local_ok,
            persist_task_cb=lambda info: persisted.append(dict(info)),
            runtime=self.rt,
            poll_interval_sec=0.0,
        )
        self.assertTrue(m1["ok"])
        self.assertEqual(len(persisted), 1)
        tid = persisted[0]["remote_task_id"]
        self.assertEqual(MockVideoAdapter.get_mock_stats("api_idem")["submit_count"], 1)

        # Retry with existing_render_meta carrying remote_task_id -> MUST query without calling submit again!
        m2 = execute_routed_render(
            path=self.tmp_path / "idem2.mp4",
            shot=sh,
            image=None,
            audio=None,
            seconds=4.0,
            routing_cfg=cfg,
            local_render_fn=self._local_ok,
            existing_render_meta={"api_id": "api_idem", "remote_task_id": tid},
            runtime=self.rt,
            poll_interval_sec=0.0,
        )
        self.assertTrue(m2["ok"])
        self.assertEqual(m2["remote_task_id"], tid)
        self.assertEqual(MockVideoAdapter.get_mock_stats("api_idem")["submit_count"], 1)
        self.assertGreaterEqual(MockVideoAdapter.get_mock_stats("api_idem")["query_count"], 2)

    # 9. All engines unavailable raises explicit error with zero Ken Burns downgrade
    def test_09_all_unavailable_explicit_error_no_ken_burns(self) -> None:
        cfg = {
            "local_enabled": False,
            "video_apis": [],
        }
        out_mp4 = self.tmp_path / "none.mp4"
        meta = execute_routed_render(
            path=out_mp4,
            shot={"visual": "空镜", "target_sec": 4.0},
            image=None,
            audio=None,
            seconds=4.0,
            routing_cfg=cfg,
            local_render_fn=self._local_ok,
            runtime=self.rt,
        )
        self.assertFalse(meta["ok"])
        self.assertEqual(meta["error"], "no_available_video_engine")
        self.assertFalse(out_mp4.exists(), "Must never generate a fake Ken Burns mp4 when all engines unavailable")
        _assert_render_meta_complete(self, meta)

    # 10. lipsync_policy enforcement + mixed-cut consistency audit
    def test_10_lipsync_policy_and_mixed_cut_audit(self) -> None:
        dlg_shot = {
            "dialogue": "快跟我来！",
            "framing": "特写",
            "cast": ["陈默"],
            "performance_type": "dialogue_closeup",
            "realistic_large_face": True,
            "target_sec": 4.0,
        }
        api_no_lip = _mock_api("api_nolip", priority=1, native_lipsync=False)
        api_native = _mock_api("api_native", priority=2, native_lipsync=True)

        # local_h3_only: stays on local H3 even when APIs exist
        d1 = route_video_shot(
            dlg_shot,
            {"local_enabled": True, "h3_enabled": True, "lipsync_policy": "local_h3_only", "video_apis": [api_no_lip, api_native]},
            h3_runnable=True,
        )
        self.assertEqual(d1["engine"], ENGINE_H3)
        self.assertEqual(d1["lipsync_method"], "h3_ref2va_native")

        # prefer_native_audio_api: picks api_native (skipping api_no_lip)
        d2 = route_video_shot(
            dlg_shot,
            {"local_enabled": True, "h3_enabled": True, "lipsync_policy": "prefer_native_audio_api", "video_apis": [api_no_lip, api_native]},
            h3_runnable=True,
        )
        self.assertEqual(d2["engine"], ENGINE_API)
        self.assertEqual(d2["api_id"], "api_native")
        self.assertEqual(d2["lipsync_method"], "api_native_audio")

        # allow_api_with_post_lipsync: blocked without manual confirmation, allowed with confirmation + realistic large face
        d3_unconfirmed = route_video_shot(
            dlg_shot,
            {"local_enabled": False, "lipsync_policy": "allow_api_with_post_lipsync", "post_lipsync_confirmed": False, "video_apis": [api_no_lip]},
        )
        self.assertFalse(d3_unconfirmed["ok"])

        d3_confirmed = route_video_shot(
            dlg_shot,
            {"local_enabled": False, "lipsync_policy": "allow_api_with_post_lipsync", "post_lipsync_confirmed": True, "video_apis": [api_no_lip]},
        )
        self.assertTrue(d3_confirmed["ok"])
        self.assertEqual(d3_confirmed["api_id"], "api_nolip")
        self.assertEqual(d3_confirmed["lipsync_method"], "post_lipsync")

        # Mixed-cut consistency audit: pass case & fail case (character identity jump + resolution mismatch)
        good_clips = [
            {
                "id": "C1",
                "assets": {
                    "render_meta": {
                        "engine_requested": ENGINE_H3,
                        "engine_used": ENGINE_H3,
                        "api_id": "",
                        "model": "h3_ref2va",
                        "route_reason": "local",
                        "complexity_score": 1.0,
                        "fallback_chain": [],
                        "remote_task_id": "",
                        "cost_actual": 0.0,
                        "lipsync_method": "h3_ref2va_native",
                        "face_ids": ["face_chenmo"],
                        "face_match": 0.92,
                        "transcode": {"width": 1280, "height": 720, "fps": 24, "pix_fmt": "yuv420p", "colorspace": "bt709", "color_range": "tv"},
                    }
                },
            },
            {
                "id": "C2",
                "assets": {
                    "render_meta": {
                        "engine_requested": ENGINE_API,
                        "engine_used": ENGINE_API,
                        "api_id": "api_1",
                        "model": "kling-v1-6",
                        "route_reason": "hybrid_complex_direct_api",
                        "complexity_score": 6.5,
                        "fallback_chain": [],
                        "remote_task_id": "t1",
                        "cost_actual": 0.35,
                        "lipsync_method": "none",
                        "face_ids": ["face_chenmo"],
                        "face_match": 0.88,
                        "transcode": {"width": 1280, "height": 720, "fps": 24, "pix_fmt": "yuv420p", "colorspace": "bt709", "color_range": "tv"},
                    }
                },
            },
        ]
        audit_ok = audit_mixed_cut_consistency(good_clips)
        self.assertTrue(audit_ok["mixed"])
        self.assertTrue(audit_ok["pass"])

        bad_clips = [
            good_clips[0],
            {
                "id": "C2",
                "assets": {
                    "render_meta": {
                        **good_clips[1]["assets"]["render_meta"],
                        "face_match": 0.35,
                        "transcode": {"width": 1920, "height": 1080, "fps": 30, "pix_fmt": "yuv422p", "colorspace": "bt2020", "color_range": "pc"},
                    }
                },
            },
        ]
        audit_bad = audit_mixed_cut_consistency(bad_clips)
        self.assertFalse(audit_bad["pass"])
        codes = {i["code"] for i in audit_bad["issues"]}
        self.assertIn("character_identity_jump", codes)
        self.assertIn("resolution_mismatch", codes)
        self.assertIn("fps_mismatch", codes)
        self.assertIn("color_mismatch", codes)

    # 11. Settings API CRUD & masked key response (never exposes plaintext key)
    def test_11_settings_api_crud_and_key_masking(self) -> None:
        import app.main as main_mod

        iso_store = Store(self.tmp_path / "data")
        secret_key_val = "sk-test-super-secret-value-9876543210"
        with mock.patch.object(main_mod, "store", iso_store):
            # Create API with inline key
            body = main_mod.create_video_api(
                {
                    "id": "kling_main",
                    "name": "可灵主线",
                    "provider_type": "kling",
                    "enabled": True,
                    "priority": 1,
                    "base_url": "https://api.klingai.com",
                    "api_key": secret_key_val,
                    "model": "kling-v1-6",
                    "capabilities": {"first_frame": True, "native_lipsync": False, "max_duration": 10, "resolutions": ["720p"]},
                }
            )
            apis = body["config"]["video_apis"]
            self.assertEqual(len(apis), 1)
            self.assertNotIn("api_key", apis[0])
            self.assertTrue(apis[0]["has_api_key"])
            self.assertNotIn(secret_key_val, json.dumps(body))
            self.assertIn("****", apis[0]["api_key_masked"])

            # Verify plaintext key was NEVER written to settings.json
            raw_settings = (self.tmp_path / "data" / "settings.json").read_text(encoding="utf-8")
            self.assertNotIn(secret_key_val, raw_settings)

            # Verify GET /api/settings and GET /api/video-routing also return masked only
            s_get = main_mod.get_settings()
            self.assertNotIn(secret_key_val, json.dumps(s_get))
            vr_get = main_mod.get_video_routing()
            self.assertNotIn(secret_key_val, json.dumps(vr_get))

            # Verify mock test_connection endpoint
            main_mod.create_video_api(_mock_api("mock_conn", priority=2))
            t_res = main_mod.test_video_api("mock_conn")
            self.assertTrue(t_res["ok"])

            # Verify Kling error code normalization
            self.assertEqual(KlingVideoAdapter._map_kling_error(200, 1102, "balance low"), STATUS_QUOTA_EXHAUSTED)
            self.assertEqual(KlingVideoAdapter._map_kling_error(200, 1301, "risk"), STATUS_MODERATION_REJECTED)
            self.assertEqual(KlingVideoAdapter._map_kling_error(200, 1302, "qps"), STATUS_RATE_LIMITED)

            # Delete APIs
            d1 = main_mod.delete_video_api("kling_main")
            self.assertEqual(len(d1["config"]["video_apis"]), 1)
            d2 = main_mod.delete_video_api("mock_conn")
            self.assertEqual(len(d2["config"]["video_apis"]), 0)


if __name__ == "__main__":
    unittest.main()

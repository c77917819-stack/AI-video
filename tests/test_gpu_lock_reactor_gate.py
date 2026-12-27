"""GPU 全局互斥锁 / ReActor 前检脸 / 首帧入队门控 / 成片关键帧修复选择 / render_meta 字段。"""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path


class GpuLockTests(unittest.TestCase):
    def setUp(self):
        import app.video.gpu_lock as gl

        self.gl = gl
        self._tmp = tempfile.TemporaryDirectory()
        d = Path(self._tmp.name)
        self._orig = (gl.RUNTIME_DIR, gl.LOCK_PATH, gl.STATUS_PATH, gl._STATUS_LOCK)
        gl.RUNTIME_DIR = d
        gl.LOCK_PATH = d / "gpu.lock"
        gl.STATUS_PATH = d / "gpu_lock.json"
        gl._STATUS_LOCK = d / "gpu_lock.status.lock"
        self._env = {
            "AI_VIDEO_GPU_LOCK": os.environ.get("AI_VIDEO_GPU_LOCK"),
            "AI_VIDEO_GPU_LOCK_DETECT_H3": os.environ.get("AI_VIDEO_GPU_LOCK_DETECT_H3"),
        }
        os.environ["AI_VIDEO_GPU_LOCK"] = "1"
        os.environ["AI_VIDEO_GPU_LOCK_DETECT_H3"] = "0"

    def tearDown(self):
        gl = self.gl
        gl.RUNTIME_DIR, gl.LOCK_PATH, gl.STATUS_PATH, gl._STATUS_LOCK = self._orig
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def test_nonblocking_second_acquire_returns_none_and_status_shows_holder(self):
        lease = self.gl.acquire_gpu("h3:denoise", reason="phase denoise")
        self.assertIsNotNone(lease)
        self.assertIsNone(self.gl.acquire_gpu("reactor:test", reason="swap", wait=False))
        st = self.gl.gpu_status()
        self.assertTrue(st["busy"])
        self.assertEqual(st["holder"], "h3:denoise")
        lease.release()
        st2 = self.gl.gpu_status()
        self.assertFalse(st2["busy"])
        self.assertIsNone(st2["holder"])

    def test_waiter_times_out_then_succeeds_after_release(self):
        lease = self.gl.acquire_gpu("h3:decode", reason="phase decode")
        got = self.gl.acquire_gpu("reactor:wait", reason="swap", wait=True, timeout=0.3, poll_sec=0.1)
        self.assertIsNone(got)
        lease.release()
        got2 = self.gl.acquire_gpu("reactor:wait", reason="swap", wait=True, timeout=1.0, poll_sec=0.1)
        self.assertIsNotNone(got2)
        st = self.gl.gpu_status()
        self.assertEqual(st["holder"], "reactor:wait")
        self.assertEqual(st["waiting"], [])
        got2.release()

    def test_waiter_acquires_after_release_in_thread(self):
        import threading

        lease = self.gl.acquire_gpu("h3:denoise")
        result = {}

        def worker():
            result["lease"] = self.gl.acquire_gpu("reactor:queued", reason="swap", wait=True, timeout=5.0, poll_sec=0.05)

        th = threading.Thread(target=worker)
        th.start()
        time.sleep(0.3)
        st = self.gl.gpu_status()
        self.assertEqual(len(st["waiting"]), 1)
        self.assertEqual(st["waiting"][0]["state"], "waiting_for_gpu")
        lease.release()
        th.join(timeout=3.0)
        self.assertIsNotNone(result.get("lease"))
        self.assertEqual(self.gl.gpu_status()["holder"], "reactor:queued")
        result["lease"].release()


class ReactorGateTests(unittest.TestCase):
    def setUp(self):
        from app.video.reactor_gate import evaluate_swap_gate

        self.evaluate = evaluate_swap_gate

    def _face(self, cx, h=0.3, yaw=5.0, score=0.9):
        return {"cx": cx, "bbox": [0, 0, 10, 10], "face_height_ratio": h, "yaw": yaw, "score": score}

    def test_single_frontal_large_face_passes(self):
        res = self.evaluate([self._face(100)], expected_faces=1, target_indices=[0])
        self.assertTrue(res["ok_to_swap"])
        self.assertEqual(res["reactor_status"], "ready")
        self.assertEqual(res["skipped_reason"], "")
        self.assertEqual(res["allowed_indices"], [0])

    def test_two_faces_on_single_shot_requires_redraw_or_split(self):
        res = self.evaluate([self._face(100), self._face(300)], expected_faces=1, target_indices=[0])
        self.assertFalse(res["ok_to_swap"])
        self.assertEqual(res["reactor_status"], "skipped")
        self.assertEqual(res["skipped_reason"], "multi_face_requires_redraw_or_split")

    def test_small_face_and_profile_skipped(self):
        res = self.evaluate([self._face(100, h=0.12, yaw=10)], expected_faces=1, target_indices=[0])
        self.assertFalse(res["ok_to_swap"])
        self.assertIn("face_too_small", res["skipped_reason"])
        res2 = self.evaluate([self._face(100, h=0.3, yaw=42)], expected_faces=1, target_indices=[0])
        self.assertFalse(res2["ok_to_swap"])
        self.assertIn("face_profile", res2["skipped_reason"])

    def test_multi_person_partial_swap_records_partial_and_skipped_reason(self):
        faces = [self._face(100, h=0.3, yaw=5), self._face(300, h=0.3, yaw=50)]
        res = self.evaluate(faces, expected_faces=2, target_indices=[0, 1])
        self.assertTrue(res["ok_to_swap"])
        self.assertEqual(res["reactor_status"], "partial")
        self.assertEqual(res["allowed_indices"], [0])
        self.assertIn("face_profile", res["skipped_reason"])
        self.assertEqual(res["skipped_faces"][0]["index"], 1)

    def test_unchecked_vision_fails_open_but_marked(self):
        res = self.evaluate([], expected_faces=1, target_indices=[0], checked=False, note="vision_python_unavailable")
        self.assertTrue(res["ok_to_swap"])
        self.assertEqual(res["reactor_status"], "ready_unchecked")

    def test_first_frame_group_threshold_015_but_single_and_post_clip_018(self):
        from app.video.reactor_gate import (
            REACTOR_FIRST_FRAME_GROUP_MIN_FACE_H_RATIO,
            REACTOR_MIN_FACE_H_RATIO,
            resolve_min_face_h_ratio,
        )

        self.assertEqual(resolve_min_face_h_ratio("first_frame", 3), REACTOR_FIRST_FRAME_GROUP_MIN_FACE_H_RATIO)
        self.assertEqual(resolve_min_face_h_ratio("first_frame", 4), 0.15)
        self.assertEqual(resolve_min_face_h_ratio("first_frame", 1), REACTOR_MIN_FACE_H_RATIO)
        self.assertEqual(resolve_min_face_h_ratio("post_clip", 3), REACTOR_MIN_FACE_H_RATIO)
        # 0.16 的脸在多人首帧（0.15）可换，在单人/成片（0.18）仍跳过
        res_group = self.evaluate(
            [self._face(100, h=0.16), self._face(300, h=0.2)],
            expected_faces=2,
            target_indices=[0, 1],
            min_face_h_ratio=resolve_min_face_h_ratio("first_frame", 2),
        )
        self.assertEqual(res_group["allowed_indices"], [0, 1])
        res_single = self.evaluate(
            [self._face(100, h=0.16)],
            expected_faces=1,
            target_indices=[0],
            min_face_h_ratio=resolve_min_face_h_ratio("first_frame", 1),
        )
        self.assertEqual(res_single["allowed_indices"], [])
        self.assertIn("face_too_small", res_single["skipped_reason"])


class FirstFrameGateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.sb = self.dir / "storyboard.png"
        self.sb.write_bytes(b"fake")

    def tearDown(self):
        self._tmp.cleanup()

    def _write_meta(self, data):
        (self.dir / "storyboard.meta.json").write_text(json.dumps(data), encoding="utf-8")

    def test_legacy_ip_adapter_only_is_ready_for_compat(self):
        from app.video.first_frame_gate import storyboard_swap_ready

        self._write_meta({"ip_adapter_applied": True, "face_match": 0.6})
        res = storyboard_swap_ready(str(self.sb))
        self.assertTrue(res["ready"])
        self.assertEqual(res["reactor_status"], "legacy_ip_adapter_only")

    def test_latest_reactor_skipped_blocks_h3(self):
        from app.video.first_frame_gate import storyboard_swap_ready

        self._write_meta({"reactor_status": "skipped", "skipped_reason": "multi_face_requires_redraw_or_split"})
        res = storyboard_swap_ready(str(self.sb))
        self.assertFalse(res["ready"])
        self.assertEqual(res["skipped_reason"], "multi_face_requires_redraw_or_split")

    def test_face_swap_required_without_swap_blocks_h3(self):
        from app.video.first_frame_gate import storyboard_swap_ready

        self._write_meta({"face_swap_required": True})
        res = storyboard_swap_ready(str(self.sb))
        self.assertFalse(res["ready"])
        self.assertEqual(res["reactor_status"], "pending_first_frame_swap")

    def test_identity_gate_ok_allows_h3(self):
        from app.video.first_frame_gate import annotate_storyboard_meta, storyboard_swap_ready

        self._write_meta({"face_swap_required": True})
        annotate_storyboard_meta(
            self.sb,
            reactor_status="swapped_verified",
            identity_gate={"ok": True, "min_score": 0.72},
            face_swap_required=True,
        )
        res = storyboard_swap_ready(str(self.sb))
        self.assertTrue(res["ready"])
        self.assertEqual(res["identity_ok"], True)
        self.assertAlmostEqual(res["min_sim"], 0.72)


class ClipRepairSelectionTests(unittest.TestCase):
    def _frame(self, idx, faces):
        return {"frame": idx, "t": idx / 24.0, "faces": len(faces), "items": faces}

    def _face(self, cx, h=0.3, yaw=5.0, sim=0.4):
        return {"cx": cx, "index": 0, "face_height_ratio": h, "yaw": yaw, "sim": sim, "best_ref": "陈默"}

    def test_select_only_large_frontal_low_identity_frames(self):
        from app.video.clip_face_repair import select_repair_frames

        scan = {
            "frames": [
                self._frame(0, [self._face(100, sim=0.35)]),
                self._frame(1, [self._face(100, h=0.10, sim=0.30)]),
                self._frame(2, [self._face(100, yaw=48, sim=0.30)]),
                self._frame(3, [self._face(100, sim=0.75)]),
                self._frame(4, [self._face(100), self._face(300)]),
                self._frame(5, []),
            ]
        }
        sel = select_repair_frames(scan, expected_faces=1, identity_below=0.55)
        self.assertEqual([e["frame"] for e in sel["eligible"]], [0])
        self.assertEqual(sel["sampled_frames"], 6)
        reasons = sel["skipped_counts"]
        self.assertIn("face_too_small", reasons)
        self.assertIn("face_profile", reasons)
        self.assertIn("identity_already_ok", reasons)
        self.assertIn("face_count_mismatch", reasons)
        self.assertIn("no_face", reasons)

    def test_multi_person_frame_requires_all_faces_eligible(self):
        from app.video.clip_face_repair import select_repair_frames

        two = [self._face(100, sim=0.3), {**self._face(300, sim=0.3), "index": 1}]
        sel = select_repair_frames({"frames": [self._frame(0, two)]}, expected_faces=2)
        self.assertEqual(len(sel["eligible"]), 1)


class RenderMetaFieldTests(unittest.TestCase):
    def test_build_render_meta_records_swap_stage_and_reason(self):
        from app.video.provider_registry import build_render_meta

        meta = build_render_meta(
            {"title": "E01_S01_01"},
            engine_requested="h3_ref2va",
            engine_used="h3_ref2va",
            api_id="local_h3",
            model="MiniMax-H3-ref2va",
            face_swap_stage="post_clip_repaired",
            reactor_status="repaired",
            skipped_reason="face_profile",
            post_clip_face_repair={"repaired_count": 1},
        )
        self.assertEqual(meta["face_swap_stage"], "post_clip_repaired")
        self.assertEqual(meta["reactor_status"], "repaired")
        self.assertEqual(meta["skipped_reason"], "face_profile")
        self.assertEqual(meta["post_clip_face_repair"], {"repaired_count": 1})
        self.assertEqual(meta["cost_actual"], 0.0)


if __name__ == "__main__":
    unittest.main()

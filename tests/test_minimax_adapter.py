"""Unit tests for MiniMax Hailuo video adapter (mocked HTTP only)."""
from __future__ import annotations

import json
import struct
import tempfile
import zlib
import unittest
from pathlib import Path
from unittest import mock

from app.video.api_adapters import (
    STATUS_FAILED,
    STATUS_MODERATION_REJECTED,
    STATUS_QUEUED,
    STATUS_QUOTA_EXHAUSTED,
    STATUS_RATE_LIMITED,
    STATUS_RUNNING,
    STATUS_SUCCEEDED,
    STATUS_TIMEOUT,
    MinimaxVideoAdapter,
    get_adapter,
)
from app.video.routing_config import VALID_PROVIDER_TYPES, VideoApiSecretStore


def _png(path: Path, size=(64, 64), color=(40, 80, 120)) -> Path:
    """Write a minimal valid RGB PNG without Pillow."""
    path.parent.mkdir(parents=True, exist_ok=True)
    w, h = int(size[0]), int(size[1])
    r, g, b = color
    row = bytes([0]) + bytes([r, g, b]) * w
    raw = row * h

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A])
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(raw, 9))
    png += chunk(b"IEND", b"")
    path.write_bytes(png)
    return path


class MinimaxAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="minimax_ut_"))
        self.img = _png(self.tmp / "first.png")
        self.store = VideoApiSecretStore(self.tmp)
        self.store.set_key("minimax_hailuo", "sk-test-minimax-key-not-real")
        self.cfg = {
            "id": "minimax_hailuo",
            "provider_type": "minimax",
            "base_url": "https://api.minimaxi.com",
            "model": "MiniMax-Hailuo-2.3-Fast",
            "api_key_env": "",
            "_data_root": str(self.tmp),
            "extra": {},
        }
        self.adapter = MinimaxVideoAdapter()
        self.shot = {
            "shot_id": "T01",
            "i2v_prompt": "empty courtyard, gentle breeze, leaves drifting, no people",
            "first_frame_path": str(self.img),
            "target_sec": 3.0,
            "camera_complexity": "static",
            "camera_motion_en": "static locked-off camera",
            "has_dialogue": False,
        }

    def test_registry(self) -> None:
        self.assertIn("minimax", VALID_PROVIDER_TYPES)
        self.assertEqual(get_adapter("minimax").provider_type, "minimax")

    def test_duration_resolution_shortest(self) -> None:
        dur, res = MinimaxVideoAdapter._pick_duration_resolution(
            "MiniMax-Hailuo-2.3-Fast", {"target_sec": 3}, {}
        )
        self.assertEqual((dur, res), (6, "768P"))
        dur2, res2 = MinimaxVideoAdapter._pick_duration_resolution(
            "MiniMax-Hailuo-02", {"target_sec": 3}, {}
        )
        self.assertEqual((dur2, res2), (6, "512P"))

    def test_error_normalization(self) -> None:
        m = MinimaxVideoAdapter._map_minimax_error
        self.assertEqual(m(200, 1008, "balance"), STATUS_QUOTA_EXHAUSTED)
        self.assertEqual(m(200, 1026, "sensitive"), STATUS_MODERATION_REJECTED)
        self.assertEqual(m(200, 1027, "out"), STATUS_MODERATION_REJECTED)
        self.assertEqual(m(200, 1002, "rate"), STATUS_RATE_LIMITED)
        self.assertEqual(m(200, 1039, "tpm"), STATUS_RATE_LIMITED)
        self.assertEqual(m(200, 1001, "timeout"), STATUS_TIMEOUT)
        self.assertEqual(m(200, 2013, "bad param"), STATUS_FAILED)

    def test_status_normalization(self) -> None:
        m = MinimaxVideoAdapter._map_minimax_status
        self.assertEqual(m("Preparing"), STATUS_QUEUED)
        self.assertEqual(m("Queueing"), STATUS_QUEUED)
        self.assertEqual(m("Processing"), STATUS_RUNNING)
        self.assertEqual(m("Success"), STATUS_SUCCEEDED)
        self.assertEqual(m("Fail", code=1027, message="sensitive"), STATUS_MODERATION_REJECTED)

    def test_test_connection_mocked(self) -> None:
        def fake_http(url, **kwargs):
            self.assertIn("/v1/query/video_generation", url)
            auth = (kwargs.get("headers") or {}).get("Authorization", "")
            self.assertTrue(auth.startswith("Bearer "))
            return (
                200,
                {"base_resp": {"status_code": 2013, "status_msg": "invalid task id"}, "status": "Fail"},
                "",
            )

        with mock.patch("app.video.api_adapters._http_json", side_effect=fake_http):
            res = self.adapter.test_connection(self.cfg)
        self.assertTrue(res['ok'])
        self.assertEqual(res['status'], STATUS_SUCCEEDED)

    def test_submit_query_download_and_task_id_reuse(self) -> None:
        submit_count = {"n": 0}

        def fake_http(url, **kwargs):
            method = kwargs.get("method") or "GET"
            if method == "POST" and url.endswith("/v1/video_generation"):
                submit_count["n"] += 1
                payload = kwargs.get("payload") or {}
                self.assertEqual(payload.get("model"), "MiniMax-Hailuo-2.3-Fast")
                self.assertEqual(payload.get("duration"), 6)
                self.assertEqual(payload.get("resolution"), "768P")
                self.assertTrue(str(payload.get("first_frame_image") or "").startswith("data:image/"))
                self.assertTrue((kwargs.get("headers") or {}).get("Authorization", "").startswith("Bearer "))
                return 200, {"task_id": "task_abc_001", "base_resp": {"status_code": 0, "status_msg": "success"}}, ""
            if "/v1/query/video_generation" in url:
                return (
                    200,
                    {
                        "task_id": "task_abc_001",
                        "status": "Success",
                        "file_id": "file_999",
                        "video_width": 1366,
                        "video_height": 768,
                        "base_resp": {"status_code": 0, "status_msg": "success"},
                    },
                    "",
                )
            if "/v1/files/retrieve" in url:
                return (
                    200,
                    {
                        "file": {
                            "file_id": 999,
                            "filename": "out.mp4",
                            "download_url": "https://cdn.example.com/out.mp4",
                            "bytes": 100,
                        },
                        "base_resp": {"status_code": 0, "status_msg": "success"},
                    },
                    "",
                )
            return 500, {}, "unexpected"

        with mock.patch("app.video.api_adapters._http_json", side_effect=fake_http):
            sub = self.adapter.submit(self.shot, self.cfg)
            self.assertTrue(sub['ok'])
            self.assertEqual(sub["remote_task_id"], "task_abc_001")
            self.assertEqual(sub['status'], STATUS_QUEUED)
            tid = sub["remote_task_id"]

            q1 = self.adapter.query(tid, self.cfg)
            self.assertEqual(q1['status'], STATUS_SUCCEEDED)
            self.assertEqual(q1["file_id"], "file_999")
            self.assertEqual(q1["video_url"], "https://cdn.example.com/out.mp4")
            self.assertEqual(q1["cost_actual"], 0.0)

            q2 = self.adapter.query(tid, self.cfg)
            self.assertEqual(q2['status'], STATUS_SUCCEEDED)
            self.assertEqual(submit_count["n"], 1)

            dest = self.tmp / "raw.mp4"
            fake_bytes = b"ftypmp42fakevideo"

            class _Resp:
                def __init__(self):
                    self._data = fake_bytes

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def read(self, n=-1):
                    if n is None or n < 0:
                        out, self._data = self._data, b""
                        return out
                    out, self._data = self._data[:n], self._data[n:]
                    return out

            with mock.patch("urllib.request.urlopen", return_value=_Resp()):
                path = self.adapter.download(q2, str(dest), self.cfg)
            self.assertTrue(Path(path).is_file())
            self.assertGreater(Path(path).stat().st_size, 0)

        self.assertEqual(submit_count["n"], 1)

    def test_submit_quota_exhausted(self) -> None:
        def fake_http(url, **kwargs):
            return 200, {"base_resp": {"status_code": 1008, "status_msg": "insufficient balance"}, "task_id": ""}, ""

        with mock.patch("app.video.api_adapters._http_json", side_effect=fake_http):
            sub = self.adapter.submit(self.shot, self.cfg)
        self.assertFalse(sub['ok'])
        self.assertEqual(sub['status'], STATUS_QUOTA_EXHAUSTED)
        self.assertEqual(sub["remote_task_id"], "")

    def test_submit_moderation_rejected(self) -> None:
        def fake_http(url, **kwargs):
            return 200, {"base_resp": {"status_code": 1026, "status_msg": "sensitive"}, "task_id": ""}, ""

        with mock.patch("app.video.api_adapters._http_json", side_effect=fake_http):
            sub = self.adapter.submit(self.shot, self.cfg)
        self.assertEqual(sub['status'], STATUS_MODERATION_REJECTED)

    def test_cancel_returns_false(self) -> None:
        self.assertFalse(self.adapter.cancel("task_x", self.cfg))

    def test_secret_not_in_submit_payload_keys(self) -> None:
        captured = {}

        def fake_http(url, **kwargs):
            captured["payload"] = kwargs.get("payload")
            return 200, {"task_id": "t1", "base_resp": {"status_code": 0, "status_msg": "success"}}, ""

        with mock.patch("app.video.api_adapters._http_json", side_effect=fake_http):
            self.adapter.submit(self.shot, self.cfg)
        dumped = json.dumps(captured["payload"])
        self.assertNotIn("sk-test-minimax-key-not-real", dumped)
        self.assertNotIn("api_key", captured["payload"])


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""needs_lipsync 音频参考分流 + 无口型 prompt 闭口约束 单元测试。"""

from __future__ import annotations

import math
import struct
import sys
import tempfile
import unittest
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _write_tone(path: Path, seconds: float = 1.0, sr: int = 32000, ch: int = 2) -> None:
    n = int(round(seconds * sr))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(ch)
        w.setsampwidth(2)
        w.setframerate(sr)
        frames = bytearray()
        for i in range(n):
            v = int(12000 * math.sin(2 * math.pi * 220.0 * i / sr))
            for _ in range(ch):
                frames += struct.pack("<h", v)
        w.writeframes(bytes(frames))


class H3AudioSplitTests(unittest.TestCase):
    def test_drive_audio_is_silent_and_same_length(self) -> None:
        from app.video.h3_audio_policy import DRIVE_AUDIO_RMS_MAX, resolve_h3_audio_ref, wav_stats

        with tempfile.TemporaryDirectory() as td:
            fitted = Path(td) / "fitted.wav"
            _write_tone(fitted, seconds=1.0)
            self.assertGreater(wav_stats(fitted)["rms"], 0.01)
            ref, info = resolve_h3_audio_ref(fitted, needs_lipsync=False, drive_path=Path(td) / "drive_audio.wav")
            self.assertNotEqual(ref.resolve(), fitted.resolve())
            st = wav_stats(ref)
            fst = wav_stats(fitted)
            self.assertEqual(st["frames"], fst["frames"])
            self.assertAlmostEqual(st["sec"], fst["sec"], places=3)
            self.assertLess(st["rms"], DRIVE_AUDIO_RMS_MAX)
            self.assertLess(info["drive_audio_rms"], DRIVE_AUDIO_RMS_MAX)

    def test_lipsync_true_uses_fitted(self) -> None:
        from app.video.h3_audio_policy import resolve_h3_audio_ref

        with tempfile.TemporaryDirectory() as td:
            fitted = Path(td) / "fitted.wav"
            _write_tone(fitted, seconds=1.0)
            ref, info = resolve_h3_audio_ref(fitted, needs_lipsync=True, drive_path=Path(td) / "drive_audio.wav")
            self.assertEqual(ref.resolve(), fitted.resolve())
            self.assertEqual(info["audio_ref_path"], str(fitted))

    def test_no_lipsync_prompt_drops_dialogue_and_keeps_closed_mouth(self) -> None:
        from app.video.h3_prompt import sanitize_h3_prompt

        raw = (
            "中全景，人物站定。Dialogue: 林修：不能再等了。"
            "offscreen voice-over narration if any, the on-screen character does not speak"
        )
        out = sanitize_h3_prompt(
            raw,
            has_dialogue=False,
            framing="中全景",
            performance_type="action_stand_sit_no_dialogue",
            shot_size="medium_full",
        )
        p = out["prompt"]
        self.assertNotIn("不能再等了", p)
        self.assertNotIn("Dialogue:", p)
        for tok in ("closed mouth", "lips sealed", "no speaking", "no lip movement"):
            self.assertIn(tok, p.lower())
        # 闭口约束只约束嘴部；不能再叠「natural micro-expression」把整张脸压平
        self.assertNotIn("natural micro-expression", p.lower())


if __name__ == "__main__":
    unittest.main(verbosity=2)

#!/usr/bin/env python3
"""生成 CosyVoice2 音色克隆参考音频：assets/voices/<edge-voice>.wav + .txt。

CosyVoice2-0.5B 是 zero-shot 克隆模型，不自带固定音色表；而项目的
``locks.voice_map`` 绑的是 edge-tts 声线 ID。这里用每个 edge 声线中性合成
同一句 5~6 秒的干净参考音，CosyVoice2 再用它克隆音色并按情绪指令重说，
既不破坏已有角色→声线绑定，又能摆脱 edge-tts 的僵硬盘播腔。

用法：
    .venv/bin/python scripts/prepare_cosyvoice_refs.py [--force]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

REF_TEXT = "你好，我是故事里的角色。今天想和你说说心里话，希望你能认真听完。"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "assets" / "voices"))
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    from app.video.local_tts import USABLE_VOICES, _mp3_to_wav, _run_edge_tts

    outdir = Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)
    ok = 0
    for voice in USABLE_VOICES:
        wav = outdir / f"{voice}.wav"
        txt = outdir / f"{voice}.txt"
        if not args.force and wav.is_file() and wav.stat().st_size > 10_000 and txt.is_file():
            print(f"skip  {voice} ({wav.stat().st_size // 1024} KB)")
            ok += 1
            continue
        mp3 = outdir / f"{voice}.mp3"
        try:
            _run_edge_tts(REF_TEXT, mp3, voice=voice)
            if not _mp3_to_wav(mp3, wav):
                raise RuntimeError("ffmpeg convert failed")
            txt.write_text(REF_TEXT, encoding="utf-8")
            ok += 1
            print(f"ok    {voice} ({wav.stat().st_size // 1024} KB)")
        except Exception as exc:
            print(f"fail  {voice}: {type(exc).__name__}: {exc}")
        finally:
            if mp3.exists():
                mp3.unlink()
    return 0 if ok == len(USABLE_VOICES) else 1


if __name__ == "__main__":
    raise SystemExit(main())

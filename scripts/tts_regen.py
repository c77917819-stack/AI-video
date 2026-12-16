#!/usr/bin/env python3
"""重录整集配音，并修掉「角色绑定到已失效声线」这个根因。

踩到的是什么
------------
2026-12-12 那批配音全是 -91dB 的静音：`locks.voice_map` 里林修绑定的是
`zh-CN-YunhaoNeural`，而 edge-tts 服务端对这个声线稳定返回 1007
（`ConnectionClosedBeforeAudio`，一点音频都不给）。`local_tts` 在「所有声线都
失败」时会写一段静音占位——文件存在、时长 6 秒，于是后面的审片、出片全部放行，
直到成片才发现「演员在对着空气说话」。

苏娜绑的 `zh-CN-XiaohanNeural`、陈昊的 `zh-CN-YunfengNeural` 同样已从服务端
目录移除。这些声线必须重新分配，而不是每次靠临时兜底。

这个脚本做三件事
  1. `assign_voices_to_locks` 重新分配可用声线，写回 project.locks（以后重录仍同声）；
  2. 逐条重录 voice.wav，录完立刻验「是否真的有声音」，静音就换声线重试；
  3. 把 tts_meta、shot.tts_voice 写回项目，并打印每条的实际音量。

用法
----
    python scripts/tts_regen.py --from 2 --to 20
    python scripts/tts_regen.py --all
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

NOVEL = "d28b19f91097"
EPISODE = 1
STATE = {"t0": time.time()}

# 「林修（压低声音）：」这种舞台提示不能念出来
_SPEAKER = re.compile(r"^\s*[^（(：:]{1,10}[（(][^）)]{0,24}[）)]\s*[：:]\s*")
_QUOTES = re.compile(r"[‘’“”\"'`「」『』]")


def log(phase: str, **kw) -> None:
    print(json.dumps({"phase": phase, "sec": round(time.time() - STATE["t0"], 1), **kw}, ensure_ascii=False), flush=True)


def clean_dialogue(text: str) -> str:
    s = _SPEAKER.sub("", str(text or ""))
    s = _QUOTES.sub("", s)
    s = re.sub(r"\s+", " ", s).strip(" 　")
    return s


def probe(path: Path) -> tuple[float, bool]:
    """(语音结尾秒数, 是否静音)。"""
    from app.video.h3_frames import is_silent, speech_end_seconds

    return float(speech_end_seconds(path) or 0.0), bool(is_silent(path))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="lo", type=int, default=2)
    ap.add_argument("--to", dest="hi", type=int, default=20)
    ap.add_argument("--clips", default="")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--engine", default="", help="cosyvoice2 / edge-tts（默认自动：CosyVoice2 可用则优先）")
    args = ap.parse_args()

    from app.video.local_tts import synthesize_tts
    from app.video.project import load_project, save_project
    from app.video.voice_cast import assign_voices_to_locks, voice_for_shot

    STORE = ROOT / "data"
    proj = load_project(STORE, NOVEL)
    ep = next((e for e in (proj.get("episodes") or []) if int(e.get("index") or 0) == EPISODE), None)
    if ep is None:
        log("error", err="episode_missing")
        return 2

    locks = assign_voices_to_locks(dict(proj.get("locks") or {}))
    proj["locks"] = locks
    log("voices_reassigned", voice_map=locks.get("voice_map"))

    if args.clips:
        want = {c.strip() for c in args.clips.split(",") if c.strip()}
        clips = [c for c in (ep.get("clips") or []) if str(c.get("id") or "") in want]
    elif args.all:
        clips = list(ep.get("clips") or [])
    else:
        clips = []
        for c in ep.get("clips") or []:
            try:
                idx = int(str(c.get("id") or "").split("_")[-1])
            except ValueError:
                continue
            if args.lo <= idx <= args.hi:
                clips.append(c)

    folder_root = ROOT / "data" / "novels" / NOVEL / "video" / "episodes" / f"E{EPISODE:02d}" / "clips"
    results = []
    for i, cl in enumerate(clips, 1):
        cid = str(cl.get("id") or "")
        shot = dict(cl.get("shot") or {})
        text = clean_dialogue(shot.get("dialogue") or "")
        if not text:
            results.append({"clip": cid, "ok": False, "error": "no_dialogue"})
            log("skip", clip=cid, reason="no_dialogue")
            continue
        vinfo = voice_for_shot(shot, locks)
        seconds = float(shot.get("target_sec") or 6.0)
        # 配音目标时长要与合法帧数对齐（6.0s→141 帧→5.875s），否则出片时会被二次裁尾
        from app.video.h3_frames import plan_frames

        sec_tts = float(plan_frames(seconds)["seconds"])
        emo = str(shot.get("emotion") or "")
        wav = folder_root / cid / "voice.wav"
        if args.dry_run:
            log("dry", clip=cid, voice=vinfo.get("voice"), speaker=vinfo.get("speaker"), emotion=emo, text=text[:40])
            continue

        meta = synthesize_tts(
            wav,
            text=text,
            seconds=sec_tts,
            voice=vinfo.get("voice"),
            emotion=emo,
            engine=(args.engine or None),
        )
        end, silent = probe(wav)
        ok = not silent
        results.append({
            "clip": cid,
            "ok": ok,
            "voice": meta.get("voice"),
            "speaker": vinfo.get("speaker"),
            "source": vinfo.get("source"),
            "provider": meta.get("provider"),
            "emotion": emo,
            "prosody": meta.get("prosody"),
            "fit": meta.get("fit"),
            "speech_end": round(end, 2),
            "seconds": meta.get("seconds"),
            "text_len": len(text),
            "error": (meta.get("error") or "")[:160] or None,
        })
        log("tts", n=f"{i}/{len(clips)}", **results[-1])

        if ok:
            shot["tts_voice"] = meta.get("voice")
            if vinfo.get("speaker"):
                shot["speaker"] = vinfo["speaker"]
            cl["shot"] = shot
            cl.setdefault("assets", {})["tts"] = str(wav.relative_to(ROOT / "data" / "novels" / NOVEL / "video"))
            cl.setdefault("assets", {})["tts_meta"] = {
                "voice": meta.get("voice"),
                "speaker": vinfo.get("speaker"),
                "source": vinfo.get("source"),
                "provider": meta.get("provider"),
                "seconds": meta.get("seconds"),
                "emotion": emo,
                **{k: meta[k] for k in ("prosody", "break_mode", "fit") if k in meta},
            }
            cl["status"] = "voiced"

    if not args.dry_run:
        save_project(STORE, proj)
        ok_n = sum(1 for r in results if r.get("ok"))
        log("done", ok=ok_n, total=len(results), failed=[r["clip"] for r in results if not r.get("ok")])
        (ROOT / "artifacts" / "tts-regen-E01.json").write_text(
            json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return 0 if ok_n == len(results) else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

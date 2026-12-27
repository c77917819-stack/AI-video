#!/usr/bin/env python3
"""单镜试配音：按项目 Voice Bible 当前预设 + 剧本当前台词合成一条 voice.wav（不动项目/队列）。

用法：
  python scripts/regen_shot_voice.py --shot E01_S01_02 --out artifacts/voice_fix_2026-12-26/E01_S01_02.wav
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--novel", default="10afea3f247d")
    ap.add_argument("--ep", type=int, default=1)
    ap.add_argument("--shot", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--text", default="", help="可选：覆盖台词")
    args = ap.parse_args()

    from app.video.project import load_project
    from app.video.voice_cast import voice_for_shot
    from app.video.voice_direction import annotate_shot_voice
    from app.video.voice_bible import get_voice_entry
    from app.video.cosyvoice_tts import synthesize_cosyvoice
    from app.video.h3_frames import plan_frames
    from app.video.face_lock import normalize_clip_sec

    proj = load_project(ROOT / "data", args.novel)
    vb = proj.get("voice_bible") or {}
    locks = proj.get("locks") or {}
    script = next(x for x in proj["episode_scripts"] if int(x.get("episode") or 0) == args.ep)
    shot = None
    for sc in script["scenes"]:
        for sh in sc["shots"]:
            if sh.get("shot_id") == args.shot:
                shot = dict(sh)
                break
        if shot:
            break
    if shot is None:
        raise SystemExit(f"shot not found: {args.shot}")

    shot["target_sec"] = normalize_clip_sec(shot.get("target_sec") or 5.0)
    spk_hint = str(shot.get("speaker") or shot.get("lipsync_target") or "").strip()
    entry = get_voice_entry(proj, spk_hint) if spk_hint else None
    annotate_shot_voice(shot, voice_entry=entry)
    mode = str(shot.get("dialogue_mode") or "")
    is_narration = mode == "offscreen_voiceover" or bool(shot.get("is_narration"))
    lines = args.text.strip() or (
        str(shot.get("voiceover_text") or shot.get("dialogue") or "").strip()
        if is_narration
        else str(shot.get("dialogue") or "").strip()
    )
    if not lines:
        raise SystemExit("shot has no dialogue/voiceover text")
    vshot = dict(shot)
    if is_narration:
        vshot["dialogue_mode"] = "offscreen_voiceover"
        vshot["speaker"] = None
    vinfo = voice_for_shot(vshot, locks)
    shot["tts_voice"] = vinfo["voice"]
    if vinfo.get("speaker"):
        shot["speaker"] = vinfo["speaker"]
    mode_s = "offscreen_voiceover" if is_narration else "onscreen_dialogue"
    cur_vid = str(vinfo.get("voice") or "")
    blocked = {
        str(e.get("voice_id") or "")
        for e in (vb.get("characters") or {}).values()
        if isinstance(e, dict) and e.get("voice_id") and str(e.get("voice_id")) != cur_vid
    }
    nar_vid = str((vb.get("narrator") or {}).get("voice_id") or vb.get("narrator_voice_id") or "")
    if nar_vid and nar_vid != cur_vid:
        blocked.add(nar_vid)
    voice_style = {
        "voice_preset": vinfo.get("preset") or {},
        "dialogue_mode": mode_s,
        "speaker": vinfo.get("speaker") or "",
        "emotion_key": shot.get("emotion_key") or "",
        "intensity": shot.get("intensity", 0.5),
        "pause_ms": shot.get("pause_ms"),
        "engine": "cosyvoice2",
        "mix": vb.get("mix") or {},
        "blocked_voice_ids": sorted(x for x in blocked if x),
        "speed": 1.0,
    }
    sec = float(shot["target_sec"])
    sec_tts = float(plan_frames(sec)["seconds"])
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    try:
        meta = synthesize_cosyvoice(
            out,
            text=lines,
            seconds=sec_tts,
            voice=vinfo["voice"],
            emotion=str(shot.get("emotion") or ""),
            style=voice_style,
            preset=vinfo.get("preset") or None,
        )
    except Exception as exc:
        print(args.shot, "FAILED", type(exc).__name__, exc)
        traceback.print_exc()
        return 1
    qc = meta.get("qc") or {}
    ch = qc.get("checks") or {}
    print(f"== {args.shot} speaker={vinfo.get('speaker')} voice={vinfo['voice']} text={lines!r} target={sec_tts}s")
    print(f"   elapsed={time.time() - t0:.1f}s qc_pass={meta.get('qc_pass')} backup={meta.get('backup_used')} seconds={meta.get('seconds')} speed_final={meta.get('speed_final')}")
    for k in ("f0", "centroid", "rate", "formant_f1", "formant_f2"):
        if k in ch:
            print(f"   {k}: actual={ch[k].get('actual')} target={ch[k].get('target')} ok={ch[k].get('ok')}")
    (out.with_suffix(".meta.json")).write_text(
        json.dumps({"shot": shot, "tts_meta": meta}, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return 0 if meta.get("qc_pass") else 2


if __name__ == "__main__":
    raise SystemExit(main())

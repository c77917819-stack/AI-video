#!/usr/bin/env python3
"""Integrate resident-batch H3 outputs into Episode 1 project clips (copy clip_h3.mp4 -> clip.mp4 + render_meta)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

NOVEL = os.environ.get("EP1_NOVEL", "10afea3f247d")
EP = 1


def _ffprobe(path: Path) -> dict:
    try:
        out = subprocess.run(
            [
                "ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height,nb_frames",
                "-of", "json", str(path),
            ],
            capture_output=True, text=True, timeout=30,
        ).stdout
        return json.loads(out or "{}")
    except Exception as exc:
        return {"error": str(exc)[:120]}


def main() -> int:
    from app.video.project import load_project, save_project, video_dir
    from app.video.performance import normalize_performance

    STORE = ROOT / "data"
    proj = load_project(STORE, NOVEL)
    ep = next(e for e in proj["episodes"] if int(e["index"]) == EP)
    vdir = video_dir(STORE, NOVEL)
    runs_root = Path(os.environ.get("EP1_H3_RUNS_ROOT") or (ROOT / "artifacts" / "h3-E01-resident" / "runs"))
    only = {x.strip() for x in (os.environ.get("EP1_INTEGRATE_ONLY") or "").split(",") if x.strip()}
    ok = 0
    missing = []
    for cl in ep.get("clips") or []:
        cid = str(cl["id"])
        if only and cid not in only:
            continue
        src = runs_root / cid / "clip_h3.mp4"
        if not src.is_file() or src.stat().st_size < 1000:
            missing.append(cid)
            continue
        shot = normalize_performance(dict(cl.get("shot") or {}))
        cdir = vdir / "episodes" / f"E{EP:02d}" / "clips" / cid
        cdir.mkdir(parents=True, exist_ok=True)
        dst = cdir / "clip.mp4"
        tmp = cdir / "clip.tmp.mp4"
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
        probe = _ffprobe(dst)
        vstream = next((s for s in probe.get("streams") or [] if s.get("codec_type") == "video"), {})
        dur = 0.0
        try:
            dur = round(float((probe.get("format") or {}).get("duration") or 0.0), 3)
        except Exception:
            pass
        sb_meta = dict((cl.get("assets") or {}).get("storyboard_meta") or {})
        binding = cl.get("face_binding") or {}
        face_ids = [str(f.get("face_id") or "") for f in (binding.get("bound") or []) if f.get("face_id")]
        if not face_ids:
            face_ids = list(sb_meta.get("face_ids") or [])
        tts_meta = dict((cl.get("assets") or {}).get("tts_meta") or {})
        steps_used = 4
        try:
            jobp = runs_root / cid / "clip_job.json"
            if jobp.is_file():
                steps_used = int(json.loads(jobp.read_text(encoding="utf-8")).get("steps") or steps_used)
        except Exception:
            pass
        meta = {
            "ok": True,
            "provider": "h3_ref2va",
            "video_engine": "h3_ref2va",
            "engine": "h3_ref2va",
            "i2v": "h3_ref2va",
            "engine_reason": shot.get("engine_reason") or "",
            "batch": "h3_resident_batch_3phase",
            "lip_sync": "h3_ref2va",
            "seconds": dur or float(shot.get("target_sec") or 0),
            "target_sec": float(shot.get("target_sec") or 0),
            "title": cid,
            "performance_type": shot.get("performance_type"),
            "needs_lipsync": bool(shot.get("needs_lipsync")),
            "dialogue_mode": shot.get("dialogue_mode") or "",
            "audio_policy": (
                "pinned_keep_fitted"
                if shot.get("needs_lipsync")
                else "unpinned_discard_h3_mux_fitted_voiceover"
            ),
            "steps": steps_used,
            "resolution": [int(vstream.get("width") or 1344), int(vstream.get("height") or 768)],
            "probe": probe,
            "audio_src": tts_meta,
            "tts_voice": tts_meta.get("voice") or shot.get("tts_voice"),
            "face_ids": face_ids,
            "ip_adapter_applied": bool(sb_meta.get("ip_adapter_applied")),
            "face_match": sb_meta.get("face_match", 1.0 if sb_meta.get("ip_adapter_applied") else 0.0),
            "reference_policy": "first_frame_plus_audio_only",
            "reference_inputs": ["storyboard_first_frame", "tts_audio"],
            "source": str(src),
        }
        assets = cl.setdefault("assets", {})
        assets["clip"] = str(dst.relative_to(vdir))
        assets["render_meta"] = meta
        cl["shot"] = shot
        cl["status"] = "rendered"
        ok += 1
    ep["status"] = "rendered" if not missing else ep.get("status")
    save_project(STORE, proj)
    print(json.dumps({"integrated": ok, "missing": len(missing), "missing_first": missing[:15]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Episode 1 批量 TTS（离线批处理，使用常驻 CosyVoice2 服务，模型只加载一次）。

- 有台词镜头：直接调用 app.video.cosyvoice_tts.synthesize_cosyvoice（同一套情绪/语速/instruct/对齐逻辑），
  把 _run_worker 重定向到本地常驻服务 http://127.0.0.1:18123/synth（逐字符一致地复用 worker 逻辑）。
- 无台词动作/反应/走位镜头：按合法帧数时长生成等长静音占位，避免 H3 让画面人物乱张嘴。
- 逐条落盘 project.json，可断点续跑。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

NOVEL = os.environ.get("EP1_NOVEL", "10afea3f247d")
EP = 1
SRV_URL = os.environ.get("COSYVOICE_PERSISTENT_URL", "http://127.0.0.1:18123/synth")


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def install_persistent_worker() -> None:
    import app.video.cosyvoice_tts as cv

    def _run_worker(*, text, out_wav, prompt_wav, prompt_text, instruct, speed, use_gpu, timeout) -> dict:
        req = {
            "text": text,
            "out": str(out_wav),
            "prompt_wav": str(prompt_wav),
            "prompt_text": prompt_text,
            "instruct": instruct,
            "mode": "instruct2" if instruct else "zero_shot",
            "speed": float(speed),
            "fp16": bool(use_gpu),
        }
        data = json.dumps(req, ensure_ascii=False).encode("utf-8")
        r = urllib.request.Request(SRV_URL, data=data, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(r, timeout=max(60.0, float(timeout))) as resp:
                meta = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")[:800]
            raise RuntimeError(f"CosyVoice persistent server error {exc.code}: {body}") from exc
        if not out_wav.is_file() or out_wav.stat().st_size <= 44:
            raise RuntimeError("CosyVoice persistent server 未产出音频文件")
        return meta

    cv._run_worker = _run_worker  # type: ignore[assignment]


def main() -> int:
    os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
    install_persistent_worker()
    from app.video import style_bible as style_mod
    from app.video.cosyvoice_tts import synthesize_cosyvoice
    from app.video.h3_frames import plan_frames
    from app.video.performance import ACTION_TYPES, normalize_performance
    from app.video.pipeline import normalize_clip_sec, DEFAULT_CLIP_SEC, load_project, save_project, video_dir
    from app.video.voice_cast import voice_for_shot

    root = ROOT / "data"
    proj = load_project(root, NOVEL)
    ep = next((e for e in proj.get("episodes") or [] if int(e.get("index") or 0) == EP), None)
    if ep is None:
        raise SystemExit("episode_missing")
    locks = proj.get("locks") or {}
    vdir = video_dir(root, NOVEL)

    sidecar_path = Path(os.environ.get("EP1_TTS_SIDECAR") or "")
    updates: dict = {}
    if sidecar_path.is_file():
        try:
            updates = json.loads(sidecar_path.read_text(encoding="utf-8"))
        except Exception:
            updates = {}

    def flush_sidecar(cid: str, rec: dict) -> None:
        if not sidecar_path:
            save_project(root, proj)
            return
        rec = {**updates.get(cid, {}), **rec}
        updates[cid] = rec
        tmp = sidecar_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(updates, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, sidecar_path)

    only = {x.strip() for x in (os.environ.get("EP1_TTS_ONLY") or "").split(",") if x.strip()}
    done_n = 0
    fail_n = 0
    t_all = time.time()
    for idx, cl in enumerate(ep.get("clips") or [], 1):
        cid = str(cl.get("id") or "")
        if only and cid not in only:
            continue
        assets = cl.setdefault("assets", {})
        existing = assets.get("tts_meta") or {}
        if assets.get("tts") and existing.get("provider") in {"cosyvoice2-0.5b", "silence"}:
            if (vdir / str(assets.get("tts"))).is_file():
                continue
        if sidecar_path and cid in updates and (updates[cid] or {}).get("tts"):
            if (vdir / str(updates[cid]["tts"])).is_file():
                continue
        shot = cl.get("shot") or {}
        normalize_performance(shot)
        shot["target_sec"] = normalize_clip_sec(shot.get("target_sec") or DEFAULT_CLIP_SEC)
        ptype = str(shot.get("performance_type") or "")
        is_action = ptype in ACTION_TYPES
        needs_lip = bool(shot.get("needs_lipsync")) and ptype not in ACTION_TYPES
        lines = ""
        if needs_lip:
            lines = str(shot.get("dialogue") or "").strip()
            if not lines:
                lines = "。".join(str(x) for x in (shot.get("dialogue_beats") or []) if str(x).strip())
            if not lines:
                lines = str(shot.get("voiceover_text") or "").strip()
        # 无口型镜头（动作/走位/反应）不合成任何台词，统一静音占位
        silent_shot = not needs_lip or not lines
        sec = normalize_clip_sec(shot.get("target_sec") or DEFAULT_CLIP_SEC)
        sec_tts = float(plan_frames(sec)["seconds"])
        folder = vdir / "episodes" / f"E{EP:02d}" / "clips" / cid
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "voice.wav"
        t0 = time.time()
        try:
            if silent_shot:
                subprocess.run(
                    [
                        "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                        "-i", "anullsrc=r=32000:cl=stereo", "-t", f"{sec_tts:.3f}", str(path),
                    ],
                    check=True, capture_output=True, timeout=60,
                )
                # 清掉旧 sidecar
                try:
                    path.with_suffix(".tts.json").unlink(missing_ok=True)
                except Exception:
                    pass
                vinfo = {"speaker": None, "source": "silence", "voice": locks.get("narrator_voice") or None}
                tts_meta = {"provider": "silence", "seconds": sec_tts, "intentional_silent": True}
                log(f"[{idx}/{len(ep['clips'])}] {cid} SILENCE {sec_tts:.3f}s ({ptype})")
            else:
                vshot = dict(shot)
                if is_action and not shot.get("speakers") and (shot.get("cast") or []):
                    vshot = {**shot, "speaker": str((shot.get("cast") or [""])[0])}
                vinfo = voice_for_shot(vshot, locks)
                if vinfo.get("speaker") and not is_action:
                    shot["speaker"] = vinfo["speaker"]
                shot["tts_voice"] = vinfo["voice"]
                emo = str(shot.get("emotion") or "")
                sb_tts = style_mod.style_from_project(proj)
                voice_style = None
                if sb_tts.get("confirmed"):
                    voice_style = style_mod.style_voice_params(sb_tts, EP, voice_id=vinfo["voice"] or "")
                    voice_style["speaker"] = vinfo.get("speaker") or ""
                meta = synthesize_cosyvoice(
                    path,
                    text=lines,
                    seconds=sec_tts,
                    voice=vinfo["voice"],
                    emotion=emo,
                    style=voice_style,
                )
                tts_meta = {
                    k: meta[k]
                    for k in (
                        "provider", "seconds", "padded_to", "error", "prosody", "break_mode",
                        "ref_voice", "emotion", "instruct", "device", "speech_end", "fit",
                        "fallback_from", "cosyvoice_error",
                    )
                    if k in meta
                }
                log(
                    f"[{idx}/{len(ep['clips'])}] {cid} TTS {vinfo.get('speaker')}→{vinfo['voice']} "
                    f"text={lines[:18]!r} sec={sec_tts:.3f} elapsed={time.time()-t0:.1f}s "
                    f"speed={meta.get('speed_final')}"
                )
            rel = str(path.relative_to(vdir))
            assets["tts"] = rel
            assets["tts_meta"] = {
                "voice": vinfo.get("voice"),
                "speaker": vinfo.get("speaker"),
                "source": vinfo.get("source"),
                **{k: v for k, v in tts_meta.items()},
            }
            cl["shot"] = shot
            cl["status"] = "voiced"
            flush_sidecar(
                cid,
                {
                    "tts": assets["tts"],
                    "tts_meta": assets["tts_meta"],
                    "status": "voiced",
                    "shot_speaker": shot.get("speaker"),
                    "shot_tts_voice": shot.get("tts_voice"),
                },
            )
            done_n += 1
        except Exception as exc:
            fail_n += 1
            msg = f"{type(exc).__name__}: {exc}"
            log(f"[{idx}/{len(ep['clips'])}] {cid} FAILED {msg[:300]}")
            assets["tts_error"] = msg[:500]
            if sidecar_path:
                flush_sidecar(cid, {"tts_error": msg[:500]})
            else:
                save_project(root, proj)
    log(f"TTS batch done: ok={done_n} fail={fail_n} elapsed={time.time()-t_all:.1f}s")
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

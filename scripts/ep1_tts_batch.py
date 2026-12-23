#!/usr/bin/env python3
"""Episode 1 批量 TTS（离线批处理，使用常驻 CosyVoice2 服务，模型只加载一次）。

- 先做逐镜自动配音标注（speaker / dialogue_mode / emotion / intensity / rate / pause_ms），
  并以项目 Voice Bible 为准绑定 role / voice_id / preset。
- 同屏对白：用角色锁定声线 + 预设 DSP，干近、不钉扎环境混响，写 voice.wav。
- 旁白/画外音（offscreen_voiceover / is_narration / voiceover_text）：用独立旁白声线合成，
  needs_lipsync=false、pin=false，供 H3 静音驱动 + decode 混旁白。
- 无台词动作/反应/走位镜头：生成等长静音占位，避免 H3 让画面人物乱张嘴。
- 完整持久化 tts_meta（voice/ref_audio/qc_pass/qc/preset/postprocess/backup_used 等），
  供下游硬闸门与 200 观众声音审查使用。
- 支持声音重生成：voice_stale / stale 的镜头会重新合成，不会跳过旧音频。
- 批处理结束后自动跑一次跨角色声纹隔离检查（voice_qc --compare）。
- 逐条落盘 project.json / sidecar，可断点续跑。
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


def _is_stale_clip(cl: dict, shot: dict) -> bool:
    if cl.get("voice_stale") or shot.get("voice_stale"):
        return True
    if str(cl.get("status") or "") == "voice_stale":
        return True
    tm = (cl.get("assets") or {}).get("tts_meta") or {}
    if isinstance(tm, dict) and tm.get("stale"):
        return True
    return False


def _voiceprint_qc(vdir: Path, wav_by_speaker: dict[str, str]) -> dict:
    """跨角色声纹隔离检查（两两 F0 / 共振峰 / 频谱包络距离），写 JSON 并记录。"""
    if len(wav_by_speaker) < 2:
        return {"pass": True, "skipped": "less_than_two_speakers"}
    py = os.environ.get("AI_VIDEO_COSYVOICE_PYTHON", "/data4/cosyvoice-venv/bin/python")
    qc_script = ROOT / "scripts" / "voice_qc.py"
    if not Path(py).is_file() or not qc_script.is_file():
        return {"pass": False, "error": "voice_qc python/script missing"}
    out_json = vdir / "audio" / f"voiceprint_E{EP:02d}.json"
    out_json.parent.mkdir(parents=True, exist_ok=True)
    items = [f"{spk}={path}" for spk, path in wav_by_speaker.items()]
    try:
        proc = subprocess.run(
            [py, str(qc_script), "--compare", *items, "--out", str(out_json)],
            capture_output=True, text=True, timeout=600,
        )
        if proc.returncode != 0 or not out_json.is_file():
            return {"pass": False, "error": (proc.stderr or proc.stdout)[-300:]}
        data = json.loads(out_json.read_text(encoding="utf-8"))
        return {"pass": bool(data.get("pass")), "too_close": data.get("too_close") or [], "path": str(out_json)}
    except Exception as exc:
        return {"pass": False, "error": f"{type(exc).__name__}: {exc}"[:300]}


def main() -> int:
    os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
    install_persistent_worker()
    from app.video import style_bible as style_mod
    from app.video.cosyvoice_tts import synthesize_cosyvoice
    from app.video.h3_frames import plan_frames
    from app.video.indextts_tts import synthesize_indextts
    from app.video.voice_bible import normalize_engine
    from app.video.performance import ACTION_TYPES, normalize_performance
    from app.video.face_lock import normalize_clip_sec
    from app.video.crew import DEFAULT_CLIP_SEC
    from app.video.project import load_project, save_project, video_dir
    from app.video.voice_bible import ensure_project_voice_bible, get_voice_entry
    from app.video.voice_cast import voice_for_shot
    from app.video.voice_direction import annotate_shot_voice
    from app.video.narrator_era import narrator_voice_plan

    root = ROOT / "data"
    proj = load_project(root, NOVEL)
    ep = next((e for e in proj.get("episodes") or [] if int(e.get("index") or 0) == EP), None)
    if ep is None:
        raise SystemExit("episode_missing")
    # 确保 Voice Bible 已锁定（跨集稳定；已有锁定不会被重分配）
    ensure_project_voice_bible(proj, None, use_llm=False)
    locks = proj.get("locks") or {}
    vb = proj.get("voice_bible") or {}
    vdir = video_dir(root, NOVEL)
    sb_tts = style_mod.style_from_project(proj)
    if sb_tts.get("confirmed"):
        sb_tts["exec"]["voice"]["narration_voice_id"] = (
            vb.get("narrator_voice_id") or sb_tts["exec"]["voice"].get("narration_voice_id") or ""
        )

    sidecar_env = os.environ.get("EP1_TTS_SIDECAR") or ""
    sidecar_path = Path(sidecar_env) if sidecar_env else None
    updates: dict = {}
    if sidecar_path and sidecar_path.is_file():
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
    force = os.environ.get("EP1_TTS_FORCE", "0") == "1"
    done_n = 0
    fail_n = 0
    t_all = time.time()
    wav_by_speaker: dict[str, str] = {}
    for idx, cl in enumerate(ep.get("clips") or [], 1):
        cid = str(cl.get("id") or "")
        if only and cid not in only:
            continue
        assets = cl.setdefault("assets", {})
        shot = cl.get("shot") if isinstance(cl.get("shot"), dict) else {}
        normalize_performance(shot)
        shot["target_sec"] = normalize_clip_sec(shot.get("target_sec") or DEFAULT_CLIP_SEC)
        stale_clip = force or _is_stale_clip(cl, shot)

        # 逐镜自动标注（带 Voice Bible 角色条目，刷新 rate/pause_ms/voice_id）
        _spk_hint = str(shot.get("speaker") or shot.get("lipsync_target") or "").strip()
        _raw_mode = str(shot.get("dialogue_mode") or "").strip().lower()
        if _raw_mode in {"offscreen_voiceover", "narration", "voiceover", "旁白", "画外音"} or shot.get("is_narration"):
            _spk_hint = "旁白"
        _entry = get_voice_entry(proj, _spk_hint) if _spk_hint else None
        annotate_shot_voice(shot, voice_entry=_entry)
        cl["shot"] = shot

        mode = str(shot.get("dialogue_mode") or "")
        is_narration = mode == "offscreen_voiceover" or bool(shot.get("is_narration"))
        ptype = str(shot.get("performance_type") or "")
        is_action = ptype in ACTION_TYPES
        needs_lip = bool(shot.get("needs_lipsync")) and not is_action and not is_narration
        if is_narration:
            lines = str(shot.get("voiceover_text") or shot.get("dialogue") or "").strip()
        elif needs_lip:
            lines = str(shot.get("dialogue") or "").strip()
            if not lines:
                lines = "".join(str(x) for x in (shot.get("dialogue_beats") or []) if str(x).strip())
        else:
            lines = ""
        silent_shot = not lines
        if silent_shot and not is_narration:
            mode_s = "silence"
        elif is_narration:
            mode_s = "offscreen_voiceover"
        else:
            mode_s = "onscreen_dialogue"

        # 分时期旁白：童年场景用童年陈默声线，成年回望句保持成年回忆旁白
        if is_narration:
            _nplan = narrator_voice_plan(shot, episode_index=EP, voice_bible=vb)
            if _nplan:
                shot["narrator_era"] = _nplan["era"]
                shot["narrator_voice_id"] = _nplan["voice_id"]
                shot["narrator_character"] = _nplan.get("character") or ""
                shot["tts_voice"] = _nplan["voice_id"]
            else:
                shot["narrator_era"] = "adult"
                shot["tts_voice"] = str((vb.get("narrator") or {}).get("voice_id") or vb.get("narrator_voice_id") or shot.get("tts_voice") or "")
                shot.pop("narrator_voice_id", None)

        folder = vdir / "episodes" / f"E{EP:02d}" / "clips" / cid
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "voice.wav"

        existing = assets.get("tts_meta") or {}
        existing_ok = (
            (not stale_clip)
            and bool(assets.get("tts"))
            and (vdir / str(assets.get("tts"))).is_file()
            and existing.get("provider") in {"cosyvoice2-0.5b", "indextts2-2.5", "silence"}
            and (
                existing.get("provider") == "silence"
                or str(existing.get("voice") or "") == str(shot.get("tts_voice") or "")
            )
        )
        if existing_ok:
            continue
        if (not stale_clip) and sidecar_path and cid in updates and (updates[cid] or {}).get("tts"):
            if (vdir / str(updates[cid]["tts"])).is_file() and updates[cid].get("voice_locked") == shot.get("tts_voice"):
                continue

        sec = normalize_clip_sec(shot.get("target_sec") or DEFAULT_CLIP_SEC)
        sec_tts = float(plan_frames(sec)["seconds"])
        t0 = time.time()
        try:
            if silent_shot:
                subprocess.run(
                    [
                        "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                        "-i", f"anullsrc=r=32000:cl=stereo", "-t", f"{sec_tts:.3f}", str(path),
                    ],
                    check=True, capture_output=True, timeout=60,
                )
                try:
                    path.with_suffix(".tts.json").unlink(missing_ok=True)
                except Exception:
                    pass
                vinfo = {"speaker": None, "source": "silence", "voice": locks.get("narrator_voice") or None, "preset": {}}
                tts_meta = {"provider": "silence", "seconds": sec_tts, "intentional_silent": True}
                log(f"[{idx}/{len(ep['clips'])}] {cid} SILENCE {sec_tts:.3f}s ({ptype})")
            else:
                vshot = dict(shot)
                if is_narration:
                    vshot["dialogue_mode"] = "offscreen_voiceover"
                    vshot["speaker"] = None
                vinfo = voice_for_shot(vshot, locks)
                if vinfo.get("speaker") and not is_action and not is_narration:
                    shot["speaker"] = vinfo["speaker"]
                shot["tts_voice"] = vinfo["voice"]
                emo = str(shot.get("emotion") or "")
                _cur_vid = str(vinfo.get("voice") or "")
                _blocked = {
                    str(e.get("voice_id") or "")
                    for e in (vb.get("characters") or {}).values()
                    if isinstance(e, dict) and e.get("voice_id") and str(e.get("voice_id")) != _cur_vid
                }
                _nar_vid = str((vb.get("narrator") or {}).get("voice_id") or vb.get("narrator_voice_id") or "")
                if _nar_vid and _nar_vid != _cur_vid:
                    _blocked.add(_nar_vid)
                voice_style: dict = {
                    "voice_preset": vinfo.get("preset") or {},
                    "dialogue_mode": mode_s,
                    "speaker": vinfo.get("speaker") or "",
                    "emotion_key": shot.get("emotion_key") or "",
                    "intensity": shot.get("intensity", 0.5),
                    "pause_ms": shot.get("pause_ms"),
                    "engine": vb.get("engine") or "cosyvoice2",
                    "mix": vb.get("mix") or {},
                    "blocked_voice_ids": sorted(x for x in _blocked if x),
                }
                if sb_tts.get("confirmed"):
                    sbp = style_mod.style_voice_params(sb_tts, EP, voice_id=vinfo["voice"] or "")
                    if is_narration:
                        # 风格卡的旁白语速/旁白 instruct 只作用于旁白
                        voice_style["speed"] = float(sbp.get("speed") or 1.0)
                        if sbp.get("instruct"):
                            voice_style["instruct"] = sbp["instruct"]
                    else:
                        voice_style["speed"] = 1.0  # 同屏对白用角色 Voice Bible 预设，不吃旁白语速
                _eng = normalize_engine(vb.get("engine") or "cosyvoice2")
                _style_eng = {**voice_style, "engine": _eng}
                if _eng == "indextts2":
                    try:
                        meta = synthesize_indextts(
                            path,
                            text=lines,
                            seconds=sec_tts,
                            voice=vinfo["voice"],
                            emotion=emo,
                            style=_style_eng,
                            preset=vinfo.get("preset") or None,
                        )
                    except Exception as _iexc:
                        msg_i = f"{type(_iexc).__name__}: {_iexc}"
                        if "voice_qc_failed" in str(_iexc) or "qc_failed" in str(_iexc):
                            raise
                        log(f"[{idx}/{len(ep['clips'])}] {cid} IndexTTS2 失败回退 CosyVoice2: {msg_i[:180]}")
                        meta = synthesize_cosyvoice(
                            path,
                            text=lines,
                            seconds=sec_tts,
                            voice=vinfo["voice"],
                            emotion=emo,
                            style={**_style_eng, "engine": "cosyvoice2"},
                            preset=vinfo.get("preset") or None,
                        )
                        meta["engine_requested"] = "indextts2"
                        meta["engine_fallback"] = True
                        meta["indextts_error"] = msg_i[:400]
                else:
                    meta = synthesize_cosyvoice(
                        path,
                        text=lines,
                        seconds=sec_tts,
                        voice=vinfo["voice"],
                        emotion=emo,
                        style=_style_eng,
                        preset=vinfo.get("preset") or None,
                    )
                tts_meta = dict(meta)
                _spk_log = vinfo.get("speaker") or ("旁白·童年" if is_narration and shot.get("narrator_era") == "child" else "旁白")
                log(
                    f"[{idx}/{len(ep['clips'])}] {cid} TTS {_spk_log}→{vinfo['voice']} "
                    f"text={lines[:18]!r} sec={sec_tts:.3f} elapsed={time.time()-t0:.1f}s "
                    f"qc={meta.get('qc_pass')} backup={meta.get('backup_used')}"
                )
                if mode_s in {"onscreen_dialogue", "offscreen_voiceover"}:
                    spk_key = "旁白" if is_narration else str(vinfo.get("speaker") or "")
                    if spk_key and spk_key not in wav_by_speaker:
                        wav_by_speaker[spk_key] = str(path)
            rel = str(path.relative_to(vdir))
            assets["tts"] = rel
            assets["tts_meta"] = {
                **tts_meta,
                "voice": vinfo.get("voice"),
                "speaker": vinfo.get("speaker"),
                "source": vinfo.get("source"),
                "dialogue_mode": mode_s,
            }
            if tts_meta.get("provider") != "silence":
                shot["tts_qc"] = (tts_meta.get("qc") or {})
                shot["tts_qc_pass"] = bool(tts_meta.get("qc_pass"))
            cl["shot"] = shot
            cl["status"] = "voiced" if silent_shot else "tts_approved"
            # 清掉 voice-stale 标记；下游成片若已存在由 H3 批处理按 mtime 重新生成
            cl.pop("voice_stale", None)
            if cl.get("stale") and mode_s != "silence":
                cl["stale"] = False
                cl.pop("stale_reason", None)
                cl.pop("stale_at", None)
            astate = cl.get("asset_stale")
            if isinstance(astate, dict):
                astate["tts"] = False
                # 非静音镜头：新配音已更新，但成片视频仍待 H3 重新生成，保持 clip stale 直到成片步骤完成
                astate["clip"] = bool(mode_s != "silence")
            cl.pop("needs_review", None)
            cl.pop("tts_error", None)
            try:
                (folder / "voice_stale.flag").unlink(missing_ok=True)
            except Exception:
                pass
            flush_sidecar(
                cid,
                {
                    "tts": assets["tts"],
                    "tts_meta": assets["tts_meta"],
                    "voice_locked": shot.get("tts_voice"),
                    "status": cl["status"],
                    "shot_speaker": shot.get("speaker"),
                    "shot_tts_voice": shot.get("tts_voice"),
                    "dialogue_mode": mode_s,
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

    # 跨角色声纹隔离检查（两两比较，防串角）：扫描整集所有已合成镜头（续跑时不漏角色）
    wav_by_speaker = {}
    seen_voice_ids: set[str] = set()
    for cl in ep.get("clips") or []:
        tm = (cl.get("assets") or {}).get("tts_meta") or {}
        if not isinstance(tm, dict) or tm.get("provider") not in {"cosyvoice2-0.5b", "indextts2-2.5"}:
            continue
        if not tm.get("qc_pass"):
            continue
        rel = str((cl.get("assets") or {}).get("tts") or "")
        wav = (vdir / rel) if rel else None
        if wav is None or not wav.is_file():
            continue
        sh = cl.get("shot") or {}
        _is_nar = bool(tm.get("dialogue_mode") == "offscreen_voiceover" or sh.get("is_narration"))
        spk_key = "旁白·童年" if _is_nar and sh.get("narrator_era") == "child" else ("旁白" if _is_nar else str(tm.get("speaker") or sh.get("speaker") or ""))
        # 同一 voice_id 只取一条代表（童年旁白与童年陈默有意共用同一声线，不算串角）
        _vid = str(tm.get("voice") or sh.get("tts_voice") or "")
        if spk_key and spk_key not in wav_by_speaker and (_vid == "" or _vid not in seen_voice_ids):
            wav_by_speaker[spk_key] = str(wav)
            if _vid:
                seen_voice_ids.add(_vid)
    qc_vp = _voiceprint_qc(vdir, wav_by_speaker)
    log(f"voiceprint_qc pass={qc_vp.get('pass')} speakers={len(wav_by_speaker)} detail={json.dumps(qc_vp, ensure_ascii=False)[:300]}")
    if qc_vp.get("pass") is False:
        fail_n += 1
    try:
        proj.setdefault("voice_qc", {})[f"E{EP:02d}"] = {
            "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            **qc_vp,
        }
    except Exception:
        pass
    if done_n or fail_n:
        save_project(root, proj)
    log(f"TTS batch done: ok={done_n} fail={fail_n} elapsed={time.time()-t_all:.1f}s")
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

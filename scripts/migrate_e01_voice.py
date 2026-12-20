#!/usr/bin/env python3
"""E01 配音数据迁移（一次性，可重复执行）：

1. 用项目 Voice Bible 重新标注第 1 集全部逐场剧本分镜 + 切片
   （speaker / dialogue_mode / emotion / intensity / rate / pause_ms / voice_id）。
2. 清理旧 edge-tts 声线（非 vl_ 前缀）与旧 TTS 标记，统一锁定到 vl_* 原型。
3. 从第 1 集底稿 source_text 提取「旁白」，按语义顺序分块挂到各场无台词/无口型的
   silent 镜头上（dialogue_mode=offscreen_voiceover, needs_lipsync=false, pin=false），
   补齐第 1 集旁白镜头（原来 0 条）。
4. 全量标记 voice_stale（含 voice_stale.flag），使 TTS 批处理与 H3 批处理重新生成，
   不沿用旧 edge-tts 音频；并修正 style_bible 旁白声线 id。
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

NOVEL = "10afea3f247d"
EP = 1
MARK = "voice_migration_v2"


def chunk_narration(text: str, max_chars: int = 16) -> list[str]:
    parts = re.findall(r"[^，。！？；、]+[，。！？；、]?", str(text or "").strip())
    out: list[str] = []
    cur = ""
    for part in parts:
        if len(cur) + len(part) <= max_chars:
            cur += part
        else:
            if cur:
                out.append(cur)
            while len(part) > max_chars:
                out.append(part[:max_chars])
                part = part[max_chars:]
            cur = part
    if cur:
        out.append(cur)
    return [c.strip() for c in out if c.strip()]


def main() -> int:
    from app.video.project import load_project, save_project, video_dir
    from app.video.voice_bible import ensure_project_voice_bible, get_voice_entry
    from app.video.voice_cast import assign_voices_to_locks
    from app.video.voice_direction import annotate_shot_voice

    root = ROOT / "data"
    proj = load_project(root, NOVEL)
    vb = ensure_project_voice_bible(proj, None, use_llm=False)
    nar_voice = str(vb.get("narrator_voice_id") or (vb.get("narrator") or {}).get("voice_id") or "")
    # 同步 locks（角色 voice_id / voice_map / narrator_voice）并以锁定 Voice Bible 为准
    proj["locks"] = assign_voices_to_locks(proj.get("locks") or {})
    proj["narrator_voice_id"] = nar_voice
    proj["narration_voice_id"] = nar_voice

    # 修正风格卡里旧的旁白声线 id
    def _fix_style(sb: dict | None) -> None:
        if not isinstance(sb, dict):
            return
        voice = ((sb.get("exec") or {}).get("voice") if isinstance(sb.get("exec"), dict) else None)
        if isinstance(voice, dict):
            old = voice.get("narration_voice_id")
            if old and not str(old).startswith("vl_"):
                voice["narration_voice_id"] = nar_voice
                voice["narration_voice_legacy"] = old

    _fix_style(proj.get("style_bible"))
    cm = proj.get("card_mode")
    if isinstance(cm, dict):
        _fix_style(cm.get("style_bible"))

    ep_obj = next((e for e in proj.get("episodes") or [] if int(e.get("index") or 0) == EP), None)
    ep_script = next((s for s in proj.get("episode_scripts") or [] if int(s.get("episode") or 0) == EP), None)
    if ep_obj is None or ep_script is None:
        raise SystemExit("E01 missing")

    script_shots: dict[str, dict] = {}
    for sc in ep_script.get("scenes") or []:
        for sh in sc.get("shots") or []:
            sid = str(sh.get("shot_id") or "")
            if sid:
                script_shots[sid] = sh
    clips = list(ep_obj.get("clips") or [])
    clip_by_id = {str(cl.get("id") or ""): cl for cl in clips}

    # ── 1) 先清理旧 edge-tts 声线字段 ──────────────────────────────────────
    legacy_removed = 0
    for sh in list(script_shots.values()) + [cl.get("shot") or {} for cl in clips]:
        for k in ("voice_id", "tts_voice"):
            v = str(sh.get(k) or "")
            if v and not v.startswith("vl_"):
                sh.pop(k, None)
                legacy_removed += 1
        sh.pop("tts_voice_stale", None)

    # ── 2) 给 E01 补旁白镜头（仅首次迁移）────────────────────────────────────
    assigned: list[dict] = []
    if not proj.get(MARK):
        out = next(
            (e for e in (proj.get("episode_outline") or {}).get("episodes") or [] if int(e.get("index") or 0) == EP),
            None,
        )
        source = str((out or {}).get("source_text") or "")
        nar_lines = [_clean for _clean in re.findall(r"\*\*旁白\*\*：“([^”]+)”", source)]
        hook = str((out or {}).get("hook") or "").strip()
        # 无台词/无口型镜头（按场次+顺序）
        def _is_silent_shot(sh: dict) -> bool:
            if str(sh.get("dialogue") or "").strip() or str(sh.get("voiceover_text") or "").strip():
                return False
            if sh.get("needs_lipsync") is True or sh.get("is_narration") is True:
                return False
            return True

        scene_order = sorted({str((sh or {}).get("scene_id") or "") for sh in (
            cl.get("shot") or {} for cl in clips
        ) if str((sh or {}).get("scene_id") or "")})
        scene_idx = {sid: i for i, sid in enumerate(scene_order)}
        ordered_pool: list[dict] = []
        for cl in clips:
            sh = cl.get("shot") or {}
            if _is_silent_shot(sh):
                ordered_pool.append({
                    "clip_id": str(cl.get("id") or ""),
                    "scene_id": str(sh.get("scene_id") or ""),
                    "scene_idx": scene_idx.get(str(sh.get("scene_id") or ""), 99),
                })
        used: set[str] = set()
        cursor = 0
        # 行 i(0..6) 从场 i 起始；hook 从最后一场起始（接在最后一行之后）
        plan: list[tuple[int, list[str]]] = []
        for i, line in enumerate(nar_lines):
            plan.append((min(i, max(0, len(scene_order) - 1)), chunk_narration(line)))
        if hook:
            plan.append((max(0, len(scene_order) - 1), chunk_narration(hook)))
        for min_scene_idx, chunks in plan:
            for chunk in chunks:
                pick = None
                for j in range(cursor, len(ordered_pool)):
                    cand = ordered_pool[j]
                    if cand["clip_id"] in used:
                        continue
                    if cand["scene_idx"] < min_scene_idx:
                        continue
                    pick = cand
                    cursor = j + 1
                    break
                if pick is None:
                    # 兜底：全局找任意未用 silent 镜头
                    for j, cand in enumerate(ordered_pool):
                        if cand["clip_id"] not in used:
                            pick = cand
                            cursor = max(cursor, j + 1)
                            break
                if pick is None:
                    print(f"[warn] 无可用 silent 镜头承载旁白：{chunk}")
                    continue
                used.add(pick["clip_id"])
                assigned.append({"clip_id": pick["clip_id"], "text": chunk, "scene_id": pick["scene_id"]})
        for row in assigned:
            cid, txt = row["clip_id"], row["text"]
            targets = [clip_by_id.get(cid, {}).get("shot") or {}, script_shots.get(cid) or {}]
            if cid not in script_shots:
                # script 里可能用无后缀 id 对应，这里不强行改
                targets = targets[:1]
            for sh in targets:
                if not sh:
                    continue
                sh["dialogue"] = ""
                sh["dialogue_beats"] = []
                sh["voiceover_text"] = txt
                sh["is_narration"] = True
                sh["dialogue_mode"] = "offscreen_voiceover"
                sh["needs_lipsync"] = False
                sh["pin"] = False
                sh["lip_sync"] = False
                sh["speaker"] = None
                sh["lipsync_target"] = None
                sh["speakers"] = []
        proj[MARK] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "narration_clips": len(assigned)}

    # ── 3) 以 Voice Bible 逐镜重新标注 ──────────────────────────────────────
    def _annotate(sh: dict) -> None:
        annotate_shot_voice(sh)  # 先规范化 speaker/dialogue_mode
        mode = str(sh.get("dialogue_mode") or "")
        has_line = bool(str(sh.get("voiceover_text") or sh.get("dialogue") or "").strip())
        if sh.get("is_narration") or mode == "offscreen_voiceover":
            entry = get_voice_entry(proj, "旁白") or vb.get("narrator")
        elif mode == "onscreen_dialogue" or has_line:
            spk = str(sh.get("speaker") or sh.get("lipsync_target") or "").strip()
            if not spk:
                cast = [str(c) for c in (sh.get("cast") or []) if str(c).strip()]
                spk = cast[0] if cast else ""
            entry = get_voice_entry(proj, spk) if spk else None
        else:
            entry = None
            sh.pop("voice_id", None)
            sh.pop("tts_voice", None)
        annotate_shot_voice(sh, voice_entry=entry)

    for sh in script_shots.values():
        _annotate(sh)
    for cl in clips:
        sh = cl.get("shot") if isinstance(cl.get("shot"), dict) else {}
        _annotate(sh)
        cl["shot"] = sh

    # ── 4) 全量标记旧配音 stale（TTS / H3 按新配音重跑）──────────────────────
    vdir = video_dir(root, NOVEL)
    h3_runs = ROOT / "artifacts" / f"h3-E{EP:02d}-resident" / "runs"
    stale_n = 0
    for cl in clips:
        cid = str(cl.get("id") or "")
        assets = cl.setdefault("assets", {})
        old_meta = assets.get("tts_meta") if isinstance(assets.get("tts_meta"), dict) else {}
        old_voice = str(old_meta.get("voice") or "") or str((cl.get("shot") or {}).get("tts_voice") or "")
        old_provider = str(old_meta.get("provider") or "")
        # 旧 edge 声线 / 旧 provider / 任何未用新 Voice Bible 的配音都标 stale
        if old_provider == "silence" and not str((cl.get("shot") or {}).get("voiceover_text") or "").strip() and not cl["shot"].get("needs_lipsync"):
            pass
        cl["voice_stale"] = True
        cl["voice_stale_reason"] = "voice_bible_migration"
        astate = cl.get("asset_stale")
        if not isinstance(astate, dict):
            astate = {}
        astate["tts"] = True
        astate["clip"] = True
        cl["asset_stale"] = astate
        sh = cl.get("shot") or {}
        sh.pop("tts_qc", None)
        sh["tts_qc_pass"] = False
        if isinstance(assets.get("tts_meta"), dict):
            assets["tts_meta"] = {
                **old_meta,
                "stale": True,
                "stale_reason": "voice_bible_migration",
                "legacy_voice": old_voice if old_voice and not old_voice.startswith("vl_") else old_meta.get("legacy_voice"),
            }
        for d in (vdir / "episodes" / f"E{EP:02d}" / "clips" / cid, h3_runs / cid):
            try:
                if d.exists() or d.parent.exists():
                    d.mkdir(parents=True, exist_ok=True)
                    (d / "voice_stale.flag").write_text(
                        json.dumps({"at": time.time(), "reason": "voice_bible_migration", "clip": cid}, ensure_ascii=False),
                        encoding="utf-8",
                    )
            except Exception:
                pass
        stale_n += 1

    # 同步 locks 角色表里的旧声线字段
    proj["locks"] = assign_voices_to_locks(proj.get("locks") or {})
    proj[MARK] = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "narration_clips": len(assigned) if assigned else (proj.get(MARK) or {}).get("narration_clips", 0),
        "legacy_fields_removed": legacy_removed,
        "stale_clips": stale_n,
    }
    save_project(root, proj)

    # 统计
    def _counts(sh_list: list[dict]) -> dict:
        from collections import Counter
        return dict(Counter(str(s.get("dialogue_mode") or "none") for s in sh_list))

    print(json.dumps({
        "ok": True,
        "narration_assigned": len(assigned),
        "narration_chunks": [a["text"] for a in assigned[:6]] + (["..."] if len(assigned) > 6 else []),
        "legacy_fields_removed": legacy_removed,
        "stale_clips": stale_n,
        "clip_modes": _counts([cl.get("shot") or {} for cl in clips]),
        "script_modes": _counts(list(script_shots.values())),
        "narrator_voice_id": nar_voice,
        "sample": [
            {
                "id": cl.get("id"),
                "mode": (cl.get("shot") or {}).get("dialogue_mode"),
                "speaker": (cl.get("shot") or {}).get("speaker"),
                "voice": (cl.get("shot") or {}).get("tts_voice"),
                "text": str((cl.get("shot") or {}).get("voiceover_text") or (cl.get("shot") or {}).get("dialogue") or "")[:24],
            }
            for cl in clips[:3]
        ],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

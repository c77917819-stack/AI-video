#!/usr/bin/env python3
"""Materialize Episode 1 production clips from the confirmed episode screenplay.

Steps:
  1) Fix locked-character English look prompts (from /tmp/ep1_prep.json casts).
  2) Convert every confirmed screenplay shot into a production clip:
     - map 陈默 -> 童年陈默 (Ep1 is childhood)
     - attach action_desc_en, cinematic prompt, camera/look stamps
     - enforce_shot_list (asset IDs, engine route, performance normalization)
     - bind scene BG
  3) Mark analyze_episodes completed + freeze shot_table.
"""
from __future__ import annotations

import copy
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.video.crew import normalize_bg_key  # noqa: E402
from app.video.engine_schedule import enforce_shot_list  # noqa: E402
from app.video.face_lock import resolve_cast_refs  # noqa: E402
from app.video.look_bind import stamp_look_on_shot  # noqa: E402
from app.video.prompt_expand import expand_shot_inplace  # noqa: E402
from app.video.project import load_project, save_project  # noqa: E402
from app.video.workflow import mark_completed  # noqa: E402

NOVEL_ID = "10afea3f247d"
STORE_ROOT = ROOT / "data"
PREP = Path("/tmp/ep1_prep.json")

CHENMO_RE = re.compile(r"(?<!童年)(?<!少年)(?<!青年)(?<!成年)陈默")


def map_name(s: str) -> str:
    s = CHENMO_RE.sub("童年陈默", str(s or ""))
    # avoid duplicated separator artifacts
    return s


def map_list(items) -> list[str]:
    out: list[str] = []
    for x in items or []:
        nm = map_name(str(x))
        if nm and nm not in out:
            out.append(nm)
    return out


def main() -> None:
    prep = json.loads(PREP.read_text(encoding="utf-8")) if PREP.is_file() else {}
    cast_looks = prep.get("casts") or {}
    actions = prep.get("actions") or {}

    proj = load_project(STORE_ROOT, NOVEL_ID)
    gate = ((proj.get("audience") or {}).get("gate") or {})
    if gate.get("blocked"):
        raise SystemExit(f"audience gate still blocked: {gate.get('reason')}")

    script = next(
        x for x in (proj.get("episode_scripts") or [])
        if isinstance(x, dict) and int(x.get("episode") or 0) == 1
    )
    if not script.get("confirmed"):
        raise SystemExit("episode 1 screenplay is not confirmed")
    scenes = script.get("scenes") or []
    if not scenes:
        raise SystemExit("episode 1 screenplay has no scenes")

    # backup
    pp = STORE_ROOT / "novels" / NOVEL_ID / "video" / "project.json"
    bak = pp.with_name("project.json.bak-before-ep1-materialize")
    shutil.copy2(pp, bak)

    locks = proj.setdefault("locks", {})
    chars = {c.get("name"): c for c in locks.get("characters") or [] if c.get("name")}
    # ---- 1) fix cast look prompts (do NOT touch ref images) ----
    fixed_chars = 0
    for name, look in cast_looks.items():
        c = chars.get(name)
        if not c:
            continue
        look = " ".join(str(look or "").split())
        if not look:
            continue
        c["description_en"] = look
        c["prompt_en"] = look
        c["ref_prompt"] = (
            f"{look}. one person only, centered head-and-shoulders face reference portrait, front view, "
            "clean neutral background, photorealistic, natural lighting, high detail"
        )
        c["prompt_source"] = "ep1_prep_llm"
        fixed_chars += 1

    bg_lib = proj.get("bg_library") or {}
    locs_by_name = {l.get("name"): l for l in locks.get("locations") or [] if l.get("name")}

    def resolve_bg(loc: str) -> str:
        loc = str(loc or "").strip()
        if not loc:
            return ""
        rel = bg_lib.get(loc) or ""
        if not rel:
            key = normalize_bg_key(loc)
            rel = bg_lib.get(key) or ""
            if not rel:
                for lk, lv in bg_lib.items():
                    if loc in str(lk) or str(lk) in loc or key in normalize_bg_key(lk):
                        rel = str(lv or "")
                        break
        if not rel:
            lr = locs_by_name.get(loc) or {}
            refs = lr.get("ref_images") or []
            rel = str(refs[0]) if refs else ""
        return str(rel or "").strip()

    all_clips = []
    used_ids: set[str] = set()
    problems: list[str] = []
    engine_counts: dict[str, int] = {}
    perf_counts: dict[str, int] = {}

    for sc_no, sc in enumerate(scenes, start=1):
        loc = str(sc.get("location") or "").strip()
        bg_rel = resolve_bg(loc)
        group = f"E01_S{sc_no:02d}"
        scene_emotion = sc.get("emotion") or ""
        for sh_i, src in enumerate(sc.get("shots") or [], start=1):
            shot = copy.deepcopy(src)
            sid = str(shot.get("shot_id") or f"{group}_{sh_i:02d}").strip()
            if sid in used_ids:
                sid = f"{group}_{sh_i:02d}"
            while sid in used_ids:
                sid = sid + "x"
            used_ids.add(sid)
            shot["shot_id"] = sid
            shot["episode"] = 1
            shot["beat_id"] = group
            shot["scene_id"] = group  # grouping id; stamp will convert library asset id
            shot["location"] = loc
            # --- cast / speaker / listeners name normalization (childhood 陈默) ---
            cast = map_list(shot.get("cast") or sc.get("cast") or [])
            if not cast:
                cast = ["童年陈默"]
            shot["cast"] = cast
            shot["speakers"] = map_list(shot.get("speakers") or [])
            shot["listeners"] = map_list(shot.get("listeners") or [])
            if shot.get("lipsync_target"):
                shot["lipsync_target"] = map_name(str(shot.get("lipsync_target")))
            if shot.get("speaker"):
                shot["speaker"] = map_name(str(shot.get("speaker")))
            elif shot.get("speakers"):
                shot["speaker"] = shot["speakers"][0]
            silent = [c for c in cast if c not in (shot.get("speakers") or [])]
            if silent:
                shot["silent_cast"] = silent
            if shot.get("composition_layout"):
                cl_raw = map_name(str(shot.get("composition_layout")))
                shot["composition_layout"] = cl_raw
            else:
                shot["composition_layout"] = "center:" + "、".join(cast)
            # strip leading speaker prefix ("二胖：...") so TTS / H3 / subtitles don't speak the name
            dlg = str(shot.get("dialogue") or "").strip()
            m = re.match(r"^\s*([^：:]{1,8})[：:]\s*(.+)$", dlg, re.S)
            if m:
                who = map_name(m.group(1).strip())
                if who in cast or who in (shot.get("speakers") or []) or who == (shot.get("lipsync_target") or ""):
                    dlg = m.group(2).strip()
                    shot["dialogue"] = dlg
                    if shot.get("speakers") and who in cast and who not in shot["speakers"]:
                        shot["speakers"].append(who)
            if not shot.get("voiceover_text") and shot.get("dialogue_mode") == "offscreen_voiceover":
                shot["voiceover_text"] = str(shot.get("dialogue") or "")
            # --- action_desc_en (pure English, from prep batch) ---
            ade = str(actions.get(str(src.get("shot_id") or "")) or shot.get("action_desc_en") or "").strip()
            if not ade:
                ade = str(shot.get("start_pose_en") or "").strip()
            if not ade:
                ade = "medium shot, single person, one face only, clear action, natural lighting"
            shot["action_desc_en"] = ade
            # --- timing / move ---
            try:
                sec = float(shot.get("target_sec") or 5.0)
            except (TypeError, ValueError):
                sec = 5.0
            shot["target_sec"] = max(3.0, min(5.0, sec))
            shot.setdefault("suggested_move", "static")
            shot.setdefault("movement", shot.get("suggested_move") or "static")
            far = str(shot.get("framing") or "")
            if not shot.get("framing"):
                shot["framing"] = "中景"
            if not shot.get("emotion"):
                shot["emotion"] = scene_emotion or "平静"
            if not shot.get("ambient_sfx"):
                shot["ambient_sfx"] = sc.get("ambient_sfx") or ""
            if not shot.get("ambient_sound"):
                shot["ambient_sound"] = shot.get("ambient_sfx") or ""
            # --- cinematic prompt + look/camera stamps ---
            shot["prompt"] = str(shot.get("visual") or shot.get("prompt") or "")
            expand_shot_inplace(shot, force=True)
            stamp_look_on_shot(shot, proj=proj, force=True)
            # --- asset/engine validation & stamping ---
            try:
                out = enforce_shot_list([shot], locks=locks, bg_library=bg_lib)
            except Exception as exc:
                problems.append(f"{sid}: enforce failed: {exc}")
                continue
            for j, st in enumerate(out):
                st_sid = str(st.get("shot_id") or sid)
                if st_sid in used_ids and st_sid != sid:
                    st_sid = f"{sid}_{j+1}"
                used_ids.add(st_sid)
                st["shot_id"] = st_sid
                st["episode"] = 1
                st["beat_id"] = group
                if st.get("asset_missing"):
                    problems.append(f"{st_sid}: asset missing {st.get('asset_warnings')}")
                # verify face binding
                cast_st = list(st.get("cast") or [])
                if cast_st and not all(c in chars for c in cast_st):
                    problems.append(f"{st_sid}: cast not in locks {cast_st}")
                binding = resolve_cast_refs(st, locks)
                if binding.get("missing"):
                    problems.append(f"{st_sid}: face missing {binding.get('missing')}")
                if bg_rel:
                    st["bg_image"] = bg_rel
                # ensure prompt gate passes downstream
                if len(str(st.get("prompt") or "")) < 72 or "【景别】" not in str(st.get("prompt") or ""):
                    expand_shot_inplace(st, force=True)
                    stamp_look_on_shot(st, proj=proj, force=True)
                    if bg_rel:
                        st["bg_image"] = bg_rel
                eng = str(st.get("engine") or "")
                engine_counts[eng] = engine_counts.get(eng, 0) + 1
                pt = str(st.get("performance_type") or "")
                perf_counts[pt] = perf_counts.get(pt, 0) + 1
                assets = {}
                if bg_rel:
                    assets["bg"] = bg_rel
                clip = {
                    "id": st_sid,
                    "scene_id": group,
                    "beat_id": group,
                    "shot": st,
                    "status": "ready",
                    "locked": False,
                    "face_fail_count": 0,
                    "review_fail_count": 0,
                    "assets": assets,
                    "reviews": {},
                    "rework_feedback": "",
                    "manual_rework_note": "",
                }
                all_clips.append(clip)

    if problems:
        print("PROBLEMS:")
        for p in problems[:40]:
            print(" -", p)
        raise SystemExit(f"aborted with {len(problems)} problems")

    total_sec = sum(float((c.get("shot") or {}).get("target_sec") or 0) for c in all_clips)
    print(
        f"clips={len(all_clips)} total_sec={total_sec:.1f} chars_fixed={fixed_chars} "
        f"engines={engine_counts} perf={perf_counts}"
    )
    if len(all_clips) < 140:
        raise SystemExit(f"too few clips ({len(all_clips)})")

    # ---- 3) write into episode 1 + screenplay ----
    ep1 = None
    for e in proj.get("episodes") or []:
        if int(e.get("index") or 0) == 1:
            ep1 = e
            break
    if ep1 is None:
        ep1 = {"index": 1}
        proj.setdefault("episodes", []).append(ep1)
    ep1.update(
        {
            "index": 1,
            "title": script.get("title") or ep1.get("title") or "第1集",
            "summary": script.get("summary") or ep1.get("summary") or "",
            "target_sec": 600,
            "clips": all_clips,
            "status": "ready",
            "assemble": "",
            "assemble_meta": {},
            "stale": False,
            "assemble_stale": False,
            "needs_review": False,
        }
    )
    ep1.pop("stale_reason", None)
    ep1.pop("stale_at", None)

    sp = dict(proj.get("screenplay") or {})
    sp_eps = list(sp.get("episodes") or [])
    found = False
    for se in sp_eps:
        if int(se.get("index") or 0) == 1:
            se["title"] = ep1.get("title")
            se["summary"] = ep1.get("summary") or se.get("summary") or ""
            se["clips"] = [
                {
                    "id": c["id"],
                    "dialogue": (c.get("shot") or {}).get("dialogue") or "",
                    "visual": (c.get("shot") or {}).get("visual") or "",
                    "target_sec": (c.get("shot") or {}).get("target_sec"),
                }
                for c in all_clips
            ]
            se["clip_count"] = len(all_clips)
            found = True
    if not found:
        sp_eps.append(
            {
                "index": 1,
                "title": ep1.get("title"),
                "summary": ep1.get("summary") or "",
                "clips": [],
                "clip_count": len(all_clips),
            }
        )
    sp["episodes"] = sp_eps
    sp["clip_count"] = sum(len(e.get("clips") or []) for e in sp_eps)
    proj["screenplay"] = sp

    proj["queue"] = []
    proj["queue_cursor"] = 0
    proj["queue_failures"] = []
    proj["error"] = ""
    proj["status"] = "ready"
    proj["generating_ep"] = 1
    mark_completed(proj, "analyze_episodes")  # freeze shot_table + completed.analyze_episodes
    save_project(STORE_ROOT, proj)
    print("saved. workflow:", json.dumps(proj.get("workflow", {}).get("freezes"), ensure_ascii=False))


if __name__ == "__main__":
    main()

"""Per-shot video engine scheduling: H3 (lip-sync / dialogue) vs LTX (empty / transition draft).

Python is the producer: after Qwen returns JSON, this module validates asset IDs,
splits overlong shots, and overrides the model's engine choice.
"""

from __future__ import annotations

import re
from typing import Any

ENGINE_H3 = "h3_ref2va"
ENGINE_LTX = "ltx_draft"
ENGINE_H3_LABEL = "H3·音画同步"
ENGINE_LTX_LABEL = "LTX·空镜提速"

MISSING = "MISSING"
AGENT_SLICE_FAIL = "Agent 切片失败，请重试"

_RUNNABLE_CACHE: dict[str, Any] = {"at": 0.0, "ok": None}


def h3_runnable_now(*, ttl: float = 30.0) -> bool | None:
    """H3 这台机器跑不跑得动（内存够 + 权重齐）。结果缓存 30 秒。

    注意：这只用于**提前告知/劝阻**，绝不用于「降级成假动效」。
    跑不动就必须报错，不能让静态图推拉冒充成片。
    """
    import time as _time

    now = _time.time()
    if _RUNNABLE_CACHE["ok"] is not None and now - float(_RUNNABLE_CACHE["at"]) < ttl:
        return bool(_RUNNABLE_CACHE["ok"])
    ok: bool | None = None
    try:
        from app.video import memguard
        from app.video import h3_worker

        st = h3_worker.ref2va_status()
        if not st.get("ready"):
            ok = False
        else:
            need = h3_worker.estimate_ref2va_ram_gib(st)
            ok = memguard.available_gib() >= need
    except Exception:
        ok = None
    _RUNNABLE_CACHE.update({"at": now, "ok": ok})
    return ok

MISSING = "MISSING"
AGENT_SLICE_FAIL = "Agent 切片失败，请重试"

_PUNCT_SPLIT = re.compile(r"(?<=[。！？!?；;，,、])")


_SPEAKING_TOKENS = re.compile(
    r"\b("
    r"speaking|speaks|spoke|talking|talks|talk|saying|says|said|"
    r"mouthing|mouth\s+open|open\s+mouth|lip[- ]?sync(?:ing)?|"
    r"delivering\s+(?:a\s+)?line|delivering\s+dialogue|"
    r"uttering|utterance"
    r")\b",
    re.IGNORECASE,
)
_MULTI_SEP = re.compile(r"\s*,\s*")


def sanitize_reaction_action_desc_en(action_desc_en: str | None, *, subject_hint: str = "") -> str:
    """Clean copied speak-shot English into a silent listening / reaction description.

    Removes speaking/talking verbs so Flux does not see contradictory
    "speaking" + "silent" cues on reaction plates.
    """
    ade = str(action_desc_en or "").strip()
    if not ade:
        hint = (subject_hint or "character").strip() or "character"
        return f"{hint} listening silently, subtle facial expression, reaction shot"

    # Drop speaking / talking tokens first
    cleaned = _SPEAKING_TOKENS.sub(" ", ade)
    # Drop leftover empty comma slots and collapse whitespace
    parts = [p.strip(" .") for p in _MULTI_SEP.split(cleaned) if p.strip(" .")]
    # Remove phrases that still imply dialogue delivery
    drop_sub = ("dialogue", "line delivery", "mouth movement")
    parts = [p for p in parts if not any(s in p.lower() for s in drop_sub)]
    # Also strip trailing "seriously" left hanging after removing speaking
    base = ", ".join(parts).strip(" ,.")
    base = re.sub(r"\s{2,}", " ", base).strip()

    # Prefer a subject if the cleaned text collapsed too hard
    if not base or len(base) < 8:
        hint = (subject_hint or "character").strip() or "character"
        return f"{hint} listening silently, subtle facial expression, reaction shot"

    # Ensure listening / reaction emphasis without duplicating
    low = base.lower()
    extras: list[str] = []
    if "listen" not in low and "silent" not in low and "reaction" not in low:
        extras.append("listening silently")
    if "facial expression" not in low and "expression" not in low:
        extras.append("subtle facial expression")
    if "reaction" not in low:
        extras.append("reaction shot")
    if extras:
        base = base.rstrip(" .,") + ", " + ", ".join(extras)
    # Final hard gate: never leave speaking + silent together
    if re.search(r"\bspeak(?:ing|s|s)?\b", base, re.I):
        base = _SPEAKING_TOKENS.sub(" ", base)
        base = re.sub(r"\s{2,}", " ", base)
        base = re.sub(r"\s*,\s*,+", ", ", base).strip(" ,.")
    return base




def _has_dialogue(shot: dict) -> bool:
    for k in ("dialogue", "line", "lines", "speech", "tts_text", "dialogue_beats"):
        val = shot.get(k)
        if isinstance(val, str) and val.strip():
            return True
        if isinstance(val, list) and any(str(x).strip() for x in val):
            return True
    return False


def _shot_type_text(shot: dict) -> str:
    parts = [
        shot.get("shot_type"),
        shot.get("framing"),
        shot.get("shot_size"),
        shot.get("camera") if isinstance(shot.get("camera"), str) else "",
    ]
    return " ".join(str(p or "") for p in parts)


def _is_closeup(shot: dict) -> bool:
    framing = _shot_type_text(shot)
    if any(x in framing for x in ("特写", "大特写", "近景", "close", "closeup", "CU", "ECU")):
        return True
    if shot.get("high_risk_closeup") or shot.get("closeup"):
        return True
    return False


def _is_empty_or_transition(shot: dict) -> bool:
    kind = str(shot.get("shot_kind") or shot.get("kind") or "").lower()
    if kind in {"empty", "transition", "establishing", "broll", "空镜", "过渡"}:
        return True
    if shot.get("empty_shot") or shot.get("transition"):
        return True
    cast = shot.get("cast") or []
    if isinstance(cast, str):
        cast = [cast]
    if (not cast or cast == ["无"] or cast == ["旁白"] or cast == [MISSING]) and not _has_dialogue(shot):
        return True
    return False


def choose_engine(shot: dict | None, *, h3_runnable: bool | None = None) -> dict[str, Any]:
    """Return engine scheduling fields for a shot.

    Model-provided engine / video_engine / engine_hint are ignored.
    Rule (producer override):
      dialogue OR 特写/近景 → H3
      otherwise → LTX
    Reaction shots do NOT get a special LTX override: a 近景/特写 reaction
    plate must stay on H3 for micro-expression quality.

    h3_runnable 只影响标注（engine_blocked / engine_blocked_reason），
    **绝不**把镜头改派到「静态图推拉」之类的假动效：
    视频模型跑不动就要报错，不许拿假视频糊弄。
    """
    sh = dict(shot or {})
    if h3_runnable is None:
        h3_runnable = h3_runnable_now()
    ptype = str(sh.get("performance_type") or "").strip()
    perf_explicit = bool(sh.get("performance_type_explicit")) or ptype in (
        "dialogue_small_action",
        "multi_dialogue_small_action",
        "action_no_dialogue",
        "action_walk_no_dialogue",
        "action_turn_no_dialogue",
        "action_stand_sit_no_dialogue",
    )
    if perf_explicit and ptype in (
        "action_no_dialogue",
        "action_walk_no_dialogue",
        "action_turn_no_dialogue",
        "action_stand_sit_no_dialogue",
    ):
        # 走位/动作镜头：先由 H3 8 步不钉口型出片验证全身动作；禁用静态图 Ken Burns 冒充走路
        engine = ENGINE_H3
        reason = f"performance:{ptype}"
    elif perf_explicit and ptype in ("dialogue_closeup", "dialogue_small_action", "multi_dialogue_small_action"):
        engine = ENGINE_H3
        reason = f"performance:{ptype}"
    elif ptype == "reaction_silent" and (
        sh.get("is_reaction_shot")
        or str(sh.get("shot_kind") or "").lower() == "reaction"
        or _is_closeup(sh)
    ):
        engine = ENGINE_H3
        reason = "performance:reaction_silent"
    elif _has_dialogue(sh) or _is_closeup(sh):
        engine = ENGINE_H3
        reason = "dialogue_or_closeup"
    else:
        # LTX 只适合有可运行本地模型时的空镜提速；本机 ltx_runnable=False 时
        # 不能把反应/过渡镜头派给跑不起来的引擎（会整步失败），改派 H3 闭嘴静默驱动。
        ltx_ok = False
        try:
            from app.video.ltx_worker import ltx_runnable as _ltx_runnable

            ltx_ok = bool(_ltx_runnable())
        except Exception:
            ltx_ok = False
        if ltx_ok:
            engine = ENGINE_LTX
            reason = "ltx_default"
        else:
            engine = ENGINE_H3
            reason = "ltx_unavailable_h3"
    out: dict[str, Any] = {
        "engine": engine,
        "engine_label": ENGINE_H3_LABEL if engine == ENGINE_H3 else ENGINE_LTX_LABEL,
        "engine_reason": reason,
        "lip_sync": bool(
            engine == ENGINE_H3
            and ptype
            not in (
                "action_no_dialogue",
                "action_walk_no_dialogue",
                "action_turn_no_dialogue",
                "action_stand_sit_no_dialogue",
            )
        ),
    }
    if engine == ENGINE_H3 and h3_runnable is False:
        # 仅告警：调度照旧派 H3，失败就明确报错（不静默降级）
        out["engine_blocked"] = True
        out["engine_blocked_reason"] = "h3_memory_or_weights"
    return out


def _char_index(locks: dict | None) -> dict[str, dict]:
    locks = locks or {}
    chars: dict[str, dict] = {}
    for c in locks.get("characters") or []:
        name = str(c.get("name") or "").strip()
        if name:
            chars[name] = c
        fid = str(c.get("face_id") or "").strip()
        if fid:
            chars[fid] = c
        for a in c.get("aliases") or []:
            if a:
                chars[str(a)] = c
    return chars


def _valid_face_ids(locks: dict | None) -> set[str]:
    out: set[str] = set()
    for c in (locks or {}).get("characters") or []:
        name = c.get("name")
        fid = str(c.get("face_id") or (f"face_{name}" if name else "")).strip()
        if fid:
            out.add(fid)
    return out


def _valid_scene_ids(locks: dict | None, bg_library: dict | None = None) -> set[str]:
    out: set[str] = set()
    for loc in (locks or {}).get("locations") or []:
        for k in ("scene_id", "id", "scene_asset_id"):
            sid = str(loc.get(k) or "").strip()
            if sid:
                out.add(sid)
    bg_library = bg_library or {}
    for key, val in bg_library.items():
        if isinstance(val, dict):
            sid = str(val.get("scene_id") or val.get("id") or "").strip()
            if sid:
                out.add(sid)
        # do NOT invent scene_<key> as valid
    return out


def _valid_scene_names(locks: dict | None) -> dict[str, str]:
    """Map normalized location name → scene_id from library only."""
    from app.video import crew as crew_mod

    mapping: dict[str, str] = {}
    for loc in (locks or {}).get("locations") or []:
        name = str(loc.get("name") or loc.get("bg_key") or "").strip()
        sid = str(loc.get("scene_id") or loc.get("id") or "").strip()
        if name and sid:
            mapping[crew_mod.normalize_bg_key(name)] = sid
            mapping[name] = sid
    return mapping


def _mark_missing(sh: dict, reason: str) -> None:
    flags = list(sh.get("asset_warnings") or [])
    if reason not in flags:
        flags.append(reason)
    sh["asset_warnings"] = flags
    sh["asset_missing"] = True
    sh["missing"] = True


def stamp_shot_assets(
    shot: dict,
    *,
    locks: dict | None = None,
    bg_library: dict | None = None,
) -> dict:
    """Bind Face_ID / Scene_ID / Voice_ID / engine onto a shot (module 3 对镜).

    Unknown cast / face_id / scene_id become MISSING — never invent IDs.
    Engine is always chosen by Python rules (model output ignored).
    """
    sh = dict(shot or {})
    locks = locks or {}
    # 台词里出现两个角色、cast 却只写一个 → 补成多人同框（否则永远只锁一张脸）
    from app.video import multi_person as _mp

    _mp.expand_cast_from_dialogue(sh, locks)
    chars = _char_index(locks)
    valid_faces = _valid_face_ids(locks)
    valid_scenes = _valid_scene_ids(locks, bg_library)
    scene_by_name = _valid_scene_names(locks)

    raw_cast = sh.get("cast") or []
    if isinstance(raw_cast, str):
        raw_cast = [raw_cast] if raw_cast.strip() else []
    cast_out: list[str] = []
    face_ids: list[str] = []
    voice_ids: list[str] = []
    primary_set = False

    for name in raw_cast:
        label = str(name or "").strip()
        if not label:
            continue
        if label == MISSING:
            cast_out.append(MISSING)
            _mark_missing(sh, "cast:MISSING")
            continue
        ch = chars.get(label)
        if not ch:
            for n, c in chars.items():
                if n and (n in label or label in n):
                    # only accept fuzzy if the hit is a real library character name
                    if c.get("name"):
                        ch = c
                        break
        if not ch:
            cast_out.append(MISSING)
            _mark_missing(sh, f"cast:{label}")
            continue
        cast_out.append(str(ch.get("name") or label))
        fid = str(ch.get("face_id") or f"face_{ch.get('name')}").strip()
        if fid not in valid_faces:
            face_ids.append(MISSING)
            _mark_missing(sh, f"face_id:{fid}")
            fid = MISSING
        else:
            face_ids.append(fid)
        vid = ch.get("voice_id") or ch.get("tts_voice") or ""
        if vid:
            voice_ids.append(vid)
        if not primary_set:
            sh["face_id"] = fid
            sh["character_name"] = ch.get("name") if fid != MISSING else MISSING
            if vid:
                sh["voice_id"] = vid
            primary_set = True

    # Model may set face_id / face_ids directly — validate or wipe
    model_face = str(sh.get("face_id") or "").strip()
    if model_face and model_face != MISSING and model_face not in valid_faces and not primary_set:
        sh["face_id"] = MISSING
        _mark_missing(sh, f"face_id:{model_face}")
        primary_set = True
    elif model_face and model_face not in valid_faces and model_face != MISSING and primary_set:
        # primary already set from cast; if model also invented another id, drop it
        if sh.get("face_id") not in valid_faces and sh.get("face_id") != MISSING:
            sh["face_id"] = MISSING
            _mark_missing(sh, f"face_id:{model_face}")

    model_faces = sh.get("face_ids")
    if isinstance(model_faces, list) and model_faces and not face_ids:
        for fid in model_faces:
            fid_s = str(fid or "").strip()
            if not fid_s:
                continue
            if fid_s in valid_faces:
                face_ids.append(fid_s)
            else:
                face_ids.append(MISSING)
                _mark_missing(sh, f"face_id:{fid_s}")

    sh["cast"] = cast_out
    if face_ids:
        sh["face_ids"] = face_ids
        if not sh.get("face_id"):
            sh["face_id"] = face_ids[0]
    elif cast_out and all(c == MISSING for c in cast_out):
        sh["face_id"] = MISSING
        sh["face_ids"] = [MISSING]
    if voice_ids:
        sh["voice_ids"] = voice_ids

    # —— 多人同框：构图归一 + 声音只给说话的人（规则唯一出处 multi_person） ——
    from app.video import multi_person as mp

    name_en = {}
    for c in cast_out:
        ch = chars.get(c)
        if isinstance(ch, dict):
            val = str(ch.get("name_en") or ch.get("english_name") or "").strip()
            if val:
                name_en[c] = val
    mp.enforce_multi_person_composition(
        sh,
        cast=[c for c in cast_out if c != MISSING],
        face_ids=[f for f in (sh.get("face_ids") or []) if f and f != MISSING],
        name_en=name_en,
    )
    if sh.get("is_multi_person"):
        spk = str(sh.get("speaker") or "").strip()
        ch_spk = chars.get(spk) if spk else None
        if ch_spk:
            spk_voice = str(ch_spk.get("voice_id") or ch_spk.get("tts_voice") or "").strip()
            sh["voice_ids"] = [spk_voice] if spk_voice else []
            if spk_voice:
                sh["voice_id"] = spk_voice
            sh["silent_voice_ids"] = [
                str((chars.get(n) or {}).get("voice_id") or (chars.get(n) or {}).get("tts_voice") or "")
                for n in (sh.get("silent_cast") or [])
                if (chars.get(n) or {}).get("voice_id") or (chars.get(n) or {}).get("tts_voice")
            ]
        elif spk == "":
            # 多人同框但没人说话（空镜/对峙）：不分配任何声音
            sh.pop("voice_id", None)
            sh["voice_ids"] = []

    # Scene asset ID: only library IDs; never invent scene_<地点>.
    # Episode-local ids like E01_S01 stay on beat_id and are not treated as assets.
    from app.video import crew as crew_mod

    loc = str(sh.get("location") or sh.get("bg_key") or "").strip()
    raw_scene = str(
        sh.get("scene_id_asset") or sh.get("scene_asset_id") or sh.get("scene_id") or ""
    ).strip()
    if raw_scene and not sh.get("beat_id"):
        # keep grouping id if this looks like an episode-local beat, not a library asset
        if raw_scene not in valid_scenes and raw_scene not in scene_by_name:
            sh["beat_id"] = raw_scene

    asset_sid = ""
    candidate = str(sh.get("scene_id_asset") or sh.get("scene_asset_id") or "").strip()
    if candidate in valid_scenes:
        asset_sid = candidate
    elif raw_scene in valid_scenes:
        asset_sid = raw_scene
    elif raw_scene in scene_by_name:
        asset_sid = scene_by_name[raw_scene]
    elif raw_scene:
        key = crew_mod.normalize_bg_key(raw_scene)
        if key in scene_by_name:
            asset_sid = scene_by_name[key]
        elif raw_scene.startswith("scene_"):
            # invented scene_<地点> — reject
            _mark_missing(sh, f"scene_id:{raw_scene}")
            asset_sid = MISSING

    if not asset_sid and loc:
        key = crew_mod.normalize_bg_key(loc)
        if loc in scene_by_name:
            asset_sid = scene_by_name[loc]
        elif key in scene_by_name:
            asset_sid = scene_by_name[key]
        else:
            _mark_missing(sh, f"location:{loc}")
            asset_sid = MISSING
            bg_library = bg_library or {}
            if key in bg_library:
                sh["bg_image"] = bg_library[key]

    if asset_sid and asset_sid != MISSING and asset_sid not in valid_scenes:
        _mark_missing(sh, f"scene_id:{asset_sid}")
        asset_sid = MISSING

    if asset_sid:
        sh["scene_id"] = asset_sid
        sh["scene_asset_id"] = asset_sid
        if asset_sid != MISSING:
            for loc_row in locks.get("locations") or []:
                sid = str(loc_row.get("scene_id") or loc_row.get("id") or "").strip()
                if sid == asset_sid:
                    refs = loc_row.get("ref_images") or []
                    if refs and not sh.get("bg_image"):
                        sh["bg_image"] = refs[0]
                    break
    elif loc:
        sh["scene_id"] = MISSING
        sh["scene_asset_id"] = MISSING

    # —— 表演分级字段（performance_type / gesture_level / needs_lipsync / lipsync_target /
    # speakers / listeners / composition_layout / start_pose_en / body_motion_en /
    # camera_motion_en / ambient_sfx）：单人与多人镜头统一补齐 ——
    from app.video.performance import normalize_performance

    normalize_performance(sh)

    # Strip any model-invented engine before override
    for k in ("engine", "video_engine", "engine_hint", "engine_label", "engine_reason"):
        sh.pop(k, None)
    eng = choose_engine(sh, h3_runnable=True)  # 只记「本该用哪个」，运行时再按机器能力降级
    from app.video.camera import normalize_camera_fields
    from app.video.performance import step_tier_for_shot

    sh = normalize_camera_fields(sh)
    _h3_steps, _step_tier = step_tier_for_shot(sh)
    sh["h3_steps"] = _h3_steps
    sh["step_tier"] = _step_tier
    sh.update(eng)
    if _is_closeup(sh) and str(sh.get("performance_type") or "") == "dialogue_closeup":
        sh["high_risk_closeup"] = True
    return sh


def _dialogue_text(shot: dict) -> str:
    for k in ("dialogue", "line", "speech", "tts_text"):
        val = shot.get(k)
        if isinstance(val, list):
            val = "。".join(str(x) for x in val if str(x).strip())
        val = str(val or "").strip()
        if val:
            return val
    return ""


def estimate_dialogue_speak_sec(text: str) -> float:
    """Rough TTS duration: ~3.5 CJK chars/sec, ~2.5 Latin words/sec."""
    import re

    s = str(text or "").strip()
    if not s:
        return 0.0
    cjk = len(re.findall(r"[\u4e00-\u9fff]", s))
    words = re.findall(r"[A-Za-z0-9]+", s)
    return (cjk / 3.5) + (len(words) / 2.5)


def _split_text_halves(text: str) -> tuple[str, str] | None:
    """Split non-dialogue visual/prompt text near punctuation (never used for dialogue)."""
    text = str(text or "").strip()
    if not text:
        return None
    mid = max(1, len(text) // 2)
    best = -1
    for i in range(mid, min(len(text) - 1, mid + 80)):
        if text[i] in "。！？!?；;，,、":
            best = i + 1
            break
    if best < 0:
        for i in range(mid, 0, -1):
            if text[i - 1] in "。！？!?；;，,、":
                best = i
                break
    if best <= 0 or best >= len(text):
        for i in range(mid, min(len(text) - 1, mid + 80)):
            if text[i].isspace():
                best = i + 1
                break
        if best <= 0:
            for i in range(mid, 0, -1):
                if text[i - 1].isspace():
                    best = i
                    break
    if best <= 0 or best >= len(text):
        return None
    left = text[:best].strip()
    right = text[best:].strip()
    if not left or not right:
        return None
    return left, right


def split_overlong_shot(shot: dict) -> list[dict]:
    """If target_sec > 8, split without truncating dialogue.

    Dialogue rule: keep the FULL line on speaking shot A; shot B is a silent
    listening/reaction shot (empty dialogue). Never cut dialogue at commas.
    If the full line cannot fit in 8s of speech, raise — do not truncate text.
    Non-dialogue overlong shots may split visual/prompt at punctuation.
    Duration < 4 is raised to 4 without inventing content.
    """
    from app.video.face_lock import CLIP_SEC_MAX, CLIP_SEC_MIN, DEFAULT_CLIP_SEC

    sh = dict(shot or {})
    try:
        sec = float(sh.get("target_sec") or DEFAULT_CLIP_SEC)
    except (TypeError, ValueError):
        sec = DEFAULT_CLIP_SEC
    if sec <= 0:
        sec = DEFAULT_CLIP_SEC

    if sec < CLIP_SEC_MIN:
        sh["target_sec"] = float(CLIP_SEC_MIN)
        sh["duration_adjusted"] = "raised_to_min"
        return [sh]

    if sec <= CLIP_SEC_MAX:
        sh["target_sec"] = float(sec)
        return [sh]

    base_id = str(sh.get("shot_id") or sh.get("id") or "SHOT")
    dialogue = _dialogue_text(sh)

    if dialogue:
        need = estimate_dialogue_speak_sec(dialogue)
        if need > CLIP_SEC_MAX + 0.05:
            raise RuntimeError(
                f"镜头 {base_id} 台词过长（约需 {need:.1f}s>{CLIP_SEC_MAX:g}s），禁止截断台词。"
                f"完整台词：{dialogue}。请在切片阶段拆成说话镜+倾听/反应镜，或缩短台词后重试。"
            )
        speak_sec = float(DEFAULT_CLIP_SEC)
        if need > speak_sec:
            speak_sec = float(min(CLIP_SEC_MAX, max(CLIP_SEC_MIN, round(need + 0.5))))
        react_sec = float(DEFAULT_CLIP_SEC)
        a = dict(sh)
        b = dict(sh)
        a["dialogue"] = dialogue
        a["tts_text"] = dialogue
        for k in ("line", "lines", "speech"):
            if k in a:
                a[k] = dialogue if not isinstance(a.get(k), list) else [dialogue]
        b["dialogue"] = ""
        b["tts_text"] = ""
        for k in ("line", "lines", "speech", "dialogue_beats"):
            if k in b:
                b[k] = [] if isinstance(b.get(k), list) else ""
        # B = silent listening / reaction
        if not str(b.get("framing") or ""):
            b["framing"] = "近景"
        elif "特写" not in str(b.get("framing")) and "近景" not in str(b.get("framing")):
            b["framing"] = "近景"
        b["shot_kind"] = "reaction"
        b["performance_type"] = "reaction_silent"
        b["gesture_level"] = "micro"
        b["needs_lipsync"] = False
        b["lipsync_target"] = None
        b["speakers"] = []
        b["listeners"] = []
        b["movement"] = b.get("movement") or "static"
        b["suggested_move"] = b.get("suggested_move") or "static"
        # B 镜只拍听的人：多人同框不能出现「两个特写都张嘴 / 两张脸同框」的回切
        from app.video.multi_person import pick_speaker, real_cast

        spk = pick_speaker(sh)
        listeners = [c for c in real_cast(sh) if c != spk]
        if listeners:
            b["cast"] = listeners
            b["silent_cast"] = listeners
            b["speaker"] = ""
        b.pop("is_multi_person", None)
        b.pop("face_swap_required", None)
        # Reaction visual: strip speaking verbs from copied speak-shot English
        ade = str(b.get("action_desc_en") or "").strip()
        subject_hint = ""
        cast = b.get("cast") or []
        if isinstance(cast, list) and cast:
            subject_hint = str(cast[0] or "").strip()
        elif isinstance(cast, str):
            subject_hint = cast.strip()
        b["action_desc_en"] = sanitize_reaction_action_desc_en(ade, subject_hint=subject_hint)
        a["target_sec"] = speak_sec
        b["target_sec"] = react_sec
        a["shot_id"] = f"{base_id}_a"
        b["shot_id"] = f"{base_id}_b"
        a["split_from"] = base_id
        b["split_from"] = base_id
        a["duration_adjusted"] = "split_speak_react"
        b["duration_adjusted"] = "split_speak_react"
        b["is_reaction_shot"] = True
        return [a, b]

    # No dialogue: may split visual / prompt / action_desc_en at punctuation
    field = None
    body = ""
    for key in ("action_desc_en", "visual", "prompt"):
        val = str(sh.get(key) or "").strip()
        if val:
            field = key
            body = val
            break
    halves = _split_text_halves(body) if field else None
    if not halves:
        raise RuntimeError(
            f"镜头 {base_id} 超时（{sec}s>8）且无台词可拆成说话/反应镜，"
            f"画面描述也无法按标点拆分，请重新拆分！"
        )
    left_text, right_text = halves
    left_sec = float(DEFAULT_CLIP_SEC)
    right_sec = float(DEFAULT_CLIP_SEC)
    a = dict(sh)
    b = dict(sh)
    a[field] = left_text
    b[field] = right_text
    a["target_sec"] = left_sec
    b["target_sec"] = right_sec
    a["shot_id"] = f"{base_id}_a"
    b["shot_id"] = f"{base_id}_b"
    a["split_from"] = base_id
    b["split_from"] = base_id
    a["duration_adjusted"] = "split_overlong"
    b["duration_adjusted"] = "split_overlong"
    return split_overlong_shot(a) + split_overlong_shot(b)


def enforce_shot_list(
    shots: list[dict] | None,
    *,
    locks: dict | None = None,
    bg_library: dict | None = None,
) -> list[dict]:
    """Strong validation after Qwen JSON: no empty fabricate, split >8s, MISSING ids, engine override."""
    if not shots:
        raise RuntimeError(AGENT_SLICE_FAIL)
    expanded: list[dict] = []
    from app.video.multi_person import expand_cast_from_dialogue, split_multi_speaker_shot

    for sh in shots:
        if not isinstance(sh, dict):
            continue
        # cast 只写了一个人但台词有两个人在说 → 先补成多人同框
        expand_cast_from_dialogue(sh, locks)
        # 多人对话先按说话人拆镜，再按 8 秒拆（否则 H3 会让两人一起动嘴）
        for piece in split_multi_speaker_shot(sh):
            expanded.extend(split_overlong_shot(piece))
    if not expanded:
        raise RuntimeError(AGENT_SLICE_FAIL)
    return [
        stamp_shot_assets(sh, locks=locks, bg_library=bg_library) for sh in expanded
    ]


# ==============================================================================
# Multi-API + Local Video Routing (complexity scoring, lipsync policy, routing)
# ==============================================================================

ENGINE_API = "api_video"
ENGINE_API_LABEL = "API·云端生成"
ENGINE_FLUX_SUBTLE = "flux_subtle_motion"
ENGINE_FLUX_SUBTLE_LABEL = "Flux·轻动效(空镜)"

_LARGE_ACTION_PTYPES = {
    "action_no_dialogue",
    "action_walk_no_dialogue",
    "action_turn_no_dialogue",
    "action_stand_sit_no_dialogue",
}
_COMPLEX_SCENE_NEEDS = {
    "walk_in",
    "walk_out",
    "cross_screen",
    "stand_up_sit_down",
    "turn_around",
    "multi_blocking",
}
_LARGE_ACTION_RE = re.compile(
    r"(奔跑|追逐|打斗|跳跃|转身|跨步|扑向|翻滚|挥舞|冲刺|走位|"
    r"(?:run|running|jump|jumping|fight|fighting|chase|chasing|sprint|turn around|walk across|leap|tumble))",
    re.IGNORECASE,
)
_COMPLEX_CAMERA_RE = re.compile(
    r"(环绕|跟拍|甩镜|推拉|航拍|升降|一镜到底|"
    r"(?:orbit|360|tracking|dolly|crane|whip|fpv|follow|fast pan|zoom out|zoom in))",
    re.IGNORECASE,
)


def needs_strong_lipsync(shot: dict | None) -> bool:
    """True when shot has on-screen speaking dialogue requiring accurate lip-sync."""
    sh = dict(shot or {})
    if sh.get("needs_lipsync") is False:
        return False
    dmode = str(sh.get("dialogue_mode") or "").strip().lower()
    if dmode in {"offscreen_voiceover", "voiceover", "narrator", "narration", "none"}:
        return False
    ptype = str(sh.get("performance_type") or "").strip()
    if ptype in _LARGE_ACTION_PTYPES or ptype == "reaction_silent":
        return False
    if _is_empty_or_transition(sh):
        return False
    return _has_dialogue(sh)


def score_complexity(shot: dict | None) -> dict[str, Any]:
    """Score shot complexity (0.0 - 10.0) and emit structured tags.

    Used by shot_director + deterministic router. Never directly forces engine.
    """
    sh = dict(shot or {})
    score = 0.0
    tags: list[str] = []

    ptype = str(sh.get("performance_type") or "").strip()
    scene_need = str(sh.get("scene_need") or "").strip()
    action_blob = " ".join(
        str(sh.get(k) or "")
        for k in ("visual", "action", "action_desc_en", "body_motion_en", "start_pose_en", "end_pose_en")
    )
    cam_obj = sh.get("camera") if isinstance(sh.get("camera"), dict) else {}
    cam_blob = " ".join(
        str(x or "")
        for x in (
            sh.get("camera_motion_en"),
            cam_obj.get("move"),
            cam_obj.get("camera_motion_en"),
            sh.get("camera") if isinstance(sh.get("camera"), str) else "",
        )
    )

    # 1. Large action / blocking
    if (
        ptype in _LARGE_ACTION_PTYPES
        or scene_need in _COMPLEX_SCENE_NEEDS
        or bool(_LARGE_ACTION_RE.search(action_blob))
    ):
        score += 3.5
        tags.append("large_action")

    # 2. Multi-person blocking / dialogue
    cast = sh.get("cast") or []
    if isinstance(cast, str):
        cast = [c.strip() for c in re.split(r"[,，、/]", cast) if c.strip()]
    valid_cast = [c for c in cast if str(c).strip() not in {"", "无", "旁白", MISSING}]
    if ptype == "multi_dialogue_small_action" or scene_need == "multi_blocking" or len(valid_cast) >= 2:
        score += 3.0
        tags.append("multi_person")

    # 3. Complex camera movement
    from app.video.camera import normalize_camera_fields

    sh = normalize_camera_fields(sh)
    cam_comp = str(sh.get("camera_complexity") or "static")
    cam_mode_req = str(sh.get("camera_mode_required") or "static")
    if cam_comp == "complex" or bool(_COMPLEX_CAMERA_RE.search(cam_blob)):
        score += 3.0
        tags.append("complex_camera")
        cam_comp = "complex"

    # 4. High-risk closeup
    if sh.get("high_risk_closeup") or "大特写" in _shot_type_text(sh):
        score += 1.5
        tags.append("high_risk_closeup")

    # 5. Single-shot emotion transition
    eph = sh.get("emotion_phases")
    if (isinstance(eph, list) and len(eph) >= 2) or (
        isinstance(eph, str) and ("→" in eph or "->" in eph)
    ):
        score += 1.5
        tags.append("emotion_transition")

    # Honor explicit shot_director complexity_tags as additional signals
    explicit_tags = sh.get("complexity_tags")
    if isinstance(explicit_tags, list):
        for t in explicit_tags:
            ts = str(t or "").strip()
            if ts and ts not in tags:
                tags.append(ts)
                if ts in {"large_action", "multi_person", "complex_camera", "大动作", "多人调度", "复杂运镜"}:
                    score += 3.0

    strong_lip = needs_strong_lipsync(sh)
    if strong_lip:
        tags.append("lipsync_required")

    dur = float(sh.get("target_sec") or sh.get("seconds") or 4.0)
    if dur > 5.5:
        score += 1.0
        tags.append("long_duration")

    score = round(min(10.0, score), 2)
    return {
        "complexity_score": score,
        "is_complex": score >= 3.0,
        "complexity_tags": tags,
        "needs_strong_lipsync": strong_lip,
        "duration_sec": dur,
        "camera_complexity": cam_comp,
        "camera_mode_required": cam_mode_req,
        "camera_motion_en": str(sh.get("camera_motion_en") or ""),
    }


def classify_local_failure(error_or_review: Any) -> dict[str, Any]:
    """Classify a local render failure / review reject into quality vs environment failure.

    Used by shot_director to recommend API upgrade without directly forcing final engine.
    """
    if isinstance(error_or_review, dict):
        blob = " ".join(
            str(error_or_review.get(k) or "")
            for k in ("error", "error_message", "notes", "feedback", "reason", "engine_blocked_reason")
        )
        face_ok = error_or_review.get("face_ok")
    else:
        blob = str(error_or_review or "")
        face_ok = None
    low = blob.lower()

    env_markers = (
        "oom",
        "out of memory",
        "cuda",
        "vram",
        "memory",
        "weights",
        "not ready",
        "missing model",
        "connection refused",
        "h3_memory_or_weights",
        "engine_blocked",
        "显存",
        "内存不足",
        "权重",
        "未就绪",
    )
    quality_markers = (
        "face",
        "lip",
        "mouth",
        "flicker",
        "deform",
        "motion",
        "blur",
        "崩",
        "脸",
        "嘴型",
        "口型",
        "动作失败",
        "畸形",
        "跳帧",
        "闪烁",
        "道具消失",
    )
    if any(m in low for m in env_markers):
        return {
            "kind": "environment",
            "reason": blob[:200] or "local_environment_unavailable",
            "recommend_upgrade_api": True,
        }
    if face_ok is False or any(m in low for m in quality_markers):
        return {
            "kind": "quality",
            "reason": blob[:200] or "local_quality_rejected",
            "recommend_upgrade_api": True,
        }
    return {
        "kind": "unknown",
        "reason": blob[:200] or "local_failed",
        "recommend_upgrade_api": True,
    }


def _has_realistic_large_face(shot: dict[str, Any]) -> bool:
    """Check whether shot is eligible for post-lipsync (realistic & face large enough)."""
    if shot.get("realistic_large_face") is False:
        return False
    style = str(shot.get("art_style") or (shot.get("style_bible") or {}).get("style") or "").lower()
    if any(k in style for k in ("anime", "cartoon", "2d", "pixel", "chibi", "二次元", "卡通", "水墨剪影")):
        return False
    if shot.get("realistic_large_face") is True:
        return True
    face_ratio = shot.get("face_ratio")
    if face_ratio is not None:
        try:
            return float(face_ratio) >= 0.08
        except (TypeError, ValueError):
            pass
    framing = _shot_type_text(shot)
    if any(k in framing for k in ("远景", "大远景", "全景", "wide", "long shot", "establishing")):
        return False
    return _is_closeup(shot) or any(k in framing for k in ("中近景", "中景", "medium"))


def check_lipsync_eligibility(
    shot: dict[str, Any],
    api_cfg: dict[str, Any],
    routing_cfg: dict[str, Any],
) -> tuple[bool, str, str]:
    """Return (eligible, reason, lipsync_method) for sending shot to api_cfg."""
    strong_lip = needs_strong_lipsync(shot)
    caps = api_cfg.get("capabilities") or {}
    native_lip = bool(caps.get("native_lipsync") or caps.get("audio_lipsync"))

    if not strong_lip:
        return True, "no_strong_lipsync_needed", "none"

    policy = str(routing_cfg.get("lipsync_policy") or "local_h3_only").strip()
    local_h3_active = bool(routing_cfg.get("local_enabled", True) and routing_cfg.get("h3_enabled", True))

    if native_lip:
        if policy == "local_h3_only" and local_h3_active:
            return False, "lipsync_policy_local_h3_only", "none"
        return True, "api_native_lipsync", "api_native_audio"

    # API does NOT support native lipsync
    if policy == "allow_api_with_post_lipsync":
        confirmed = bool(routing_cfg.get("post_lipsync_confirmed") or shot.get("post_lipsync_confirmed"))
        if not confirmed:
            return False, "post_lipsync_requires_manual_confirmation", "none"
        if not _has_realistic_large_face(shot):
            return False, "post_lipsync_requires_realistic_large_face", "none"
        return True, "api_with_post_lipsync", "post_lipsync"

    return False, "api_lacks_native_lipsync", "none"




def api_supports_camera_mode(api_cfg: dict[str, Any], mode: str) -> bool:
    """Check whether an API's capabilities.camera_modes supports the requested camera mode."""
    m = str(mode or "static").strip().lower()
    if m in ("", "static"):
        return True
    caps = api_cfg.get("capabilities") or {}
    modes = [str(x).strip().lower() for x in (caps.get("camera_modes") or []) if str(x).strip()]
    if not modes:
        return False
    if "all" in modes or "*" in modes:
        return True
    if m in modes:
        return True
    if m in ("tracking", "orbit", "dolly", "crane", "whip", "fpv") and "complex" in modes:
        return True
    if m in ("push_pull", "pan", "tilt") and "subtle" in modes:
        return True
    return False


def route_video_shot(
    shot: dict[str, Any] | None,
    routing_cfg: dict[str, Any] | None = None,
    *,
    h3_runnable: bool | None = None,
    ltx_runnable: bool | None = None,
    tripped_api_ids: set[str] | None = None,
    excluded_api_ids: set[str] | None = None,
    episode_spend: float = 0.0,
    api_spend: dict[str, float] | None = None,
    upgraded_from_local: bool = False,
) -> dict[str, Any]:
    """Deterministic multi-API + local video router.

    Returns a routing decision dict:
      {
        "ok": bool,
        "engine": ENGINE_H3 | ENGINE_LTX | ENGINE_API | "",
        "engine_label": str,
        "api_config": dict | None,
        "api_id": str,
        "model": str,
        "route_reason": str,
        "lipsync_method": str,
        "complexity": dict,
        "candidate_apis": list[dict],
        "skipped_apis": list[dict],
        "blocked": bool,
        "error": str,
        "error_message": str,
      }
    """
    from app.video.routing_config import normalize_video_routing

    from app.video.camera import normalize_camera_fields
    from app.video.performance import step_tier_for_shot

    sh = normalize_camera_fields(dict(shot or {}))
    cfg = normalize_video_routing(routing_cfg)
    comp = score_complexity(sh)
    dur = float(comp["duration_sec"])
    strong_lip = bool(comp["needs_strong_lipsync"])
    cam_req = str(sh.get("camera_motion_en") or "")
    cam_comp = str(comp.get("camera_complexity") or sh.get("camera_complexity") or "static")
    cam_mode_req = str(comp.get("camera_mode_required") or sh.get("camera_mode_required") or "static")
    h3_steps, step_tier = step_tier_for_shot(sh)

    local_enabled = bool(cfg.get("local_enabled", True))
    h3_enabled = bool(local_enabled and cfg.get("h3_enabled", True))
    ltx_enabled = bool(local_enabled and cfg.get("ltx_enabled", True))

    if h3_runnable is None:
        h3_ok = h3_runnable_now()
        h3_runnable = True if h3_ok is None else bool(h3_ok)
    if ltx_runnable is None:
        try:
            from app.video.ltx_worker import ltx_runnable as _ltx_runnable

            ltx_runnable = bool(_ltx_runnable())
        except Exception:
            ltx_runnable = False

    h3_avail = bool(h3_enabled and h3_runnable)
    ltx_avail = bool(ltx_enabled and ltx_runnable)

    tripped = set(tripped_api_ids or set())
    excluded = set(excluded_api_ids or set())
    spend_map = dict(api_spend or {})
    ep_budget = float(cfg.get("budget_per_episode") or 0.0)

    candidates: list[tuple[dict[str, Any], str]] = []
    skipped: list[dict[str, str]] = []

    for api in cfg.get("video_apis") or []:
        aid = str(api.get("id") or "")
        if not api.get("enabled"):
            skipped.append({"api_id": aid, "reason": "disabled"})
            continue
        if aid in tripped:
            skipped.append({"api_id": aid, "reason": "circuit_breaker_tripped"})
            continue
        if aid in excluded:
            skipped.append({"api_id": aid, "reason": "already_attempted"})
            continue

        caps = api.get("capabilities") or {}
        if sh.get("first_frame_path") or sh.get("image_path"):
            if not caps.get("first_frame", True):
                skipped.append({"api_id": aid, "reason": "no_first_frame_capability"})
                continue
        max_dur = float(caps.get("max_duration") or 10.0)
        if dur > max_dur + 0.5:
            skipped.append({"api_id": aid, "reason": f"duration_exceeds_{max_dur}s"})
            continue

        est_cost = float((api.get("extra") or {}).get("cost_per_call") or 0.0)
        cost_limit = float(api.get("cost_limit") or 0.0)
        cur_api_spend = float(spend_map.get(aid) or 0.0)
        if cost_limit > 0 and (cur_api_spend >= cost_limit or (est_cost > 0 and cur_api_spend + est_cost > cost_limit)):
            skipped.append({"api_id": aid, "reason": "api_cost_limit_exceeded"})
            continue
        if ep_budget > 0 and (episode_spend >= ep_budget or (est_cost > 0 and episode_spend + est_cost > ep_budget)):
            skipped.append({"api_id": aid, "reason": "episode_budget_exceeded"})
            continue

        lip_ok, lip_reason, lip_method = check_lipsync_eligibility(sh, api, cfg)
        if not lip_ok:
            skipped.append({"api_id": aid, "reason": lip_reason})
            continue

        candidates.append((api, lip_method))

    # For prefer_native_audio_api on strong lipsync shots, put native_lipsync APIs first;
    # for complex camera shots, prefer APIs whose capabilities.camera_modes supports cam_mode_req.
    policy = str(cfg.get("lipsync_policy") or "local_h3_only")
    if cam_comp == "complex":
        candidates.sort(
            key=lambda pair: (
                0 if api_supports_camera_mode(pair[0], cam_mode_req) else 1,
                0 if (strong_lip and policy == "prefer_native_audio_api" and bool((pair[0].get("capabilities") or {}).get("native_lipsync"))) else 1,
                int(pair[0].get("priority") or 999),
            )
        )
    elif strong_lip and policy == "prefer_native_audio_api":
        candidates.sort(
            key=lambda pair: (
                0 if bool((pair[0].get("capabilities") or {}).get("native_lipsync")) else 1,
                int(pair[0].get("priority") or 999),
            )
        )

    def _pick_api(api_pair: tuple[dict[str, Any], str], reason: str) -> dict[str, Any]:
        api, lip_method = api_pair
        cam_supported = api_supports_camera_mode(api, cam_mode_req)
        cam_degraded = bool(cam_comp == "complex" and not cam_supported)
        cam_used = cam_req if not cam_degraded else "static locked-off camera (degraded: api lacks camera_modes)"
        cam_mode_used = cam_mode_req if not cam_degraded else "static"
        return {
            "ok": True,
            "engine": ENGINE_API,
            "engine_label": f"{ENGINE_API_LABEL}({api.get('name') or api.get('id')})",
            "api_config": api,
            "api_id": str(api.get("id") or ""),
            "model": str(api.get("model") or ""),
            "route_reason": reason,
            "lipsync_method": lip_method,
            "complexity": comp,
            "candidate_apis": [a for a, _ in candidates],
            "skipped_apis": skipped,
            "blocked": False,
            "error": "",
            "error_message": "",
            "h3_steps": None,
            "step_tier": "api",
            "camera_requested": cam_req,
            "camera_used": cam_used,
            "camera_mode": cam_mode_used,
            "camera_degraded": cam_degraded,
            "camera_degrade_strategy": "split_shot_start_end_cut" if cam_degraded else "",
        }

    def _pick_local(eng: str, reason: str) -> dict[str, Any]:
        cam_degraded = bool(cam_comp == "complex")
        if eng == ENGINE_H3:
            if cam_degraded:
                cam_used = "static locked-off camera (degraded from complex camera)"
                cam_mode_used = "static"
                cam_strategy = "split_shot_start_end_cut"
            elif cam_mode_req == "push_pull":
                cam_used = "subtle slow push-in (H3 lipsync-safe)"
                cam_mode_used = "subtle"
                cam_strategy = ""
            else:
                cam_used = "static locked-off camera, fixed shot"
                cam_mode_used = "static"
                cam_strategy = ""
        else:
            # LTX: gentle push/pull/pan for empty/transition; complex camera still degraded
            if cam_degraded:
                cam_used = "gentle slow pan (degraded from complex camera)"
                cam_mode_used = "subtle"
                cam_strategy = "split_shot_start_end_cut"
            elif cam_mode_req in ("push_pull", "pan", "tilt", "subtle"):
                cam_used = cam_req or f"gentle {cam_mode_req}"
                cam_mode_used = cam_mode_req
                cam_strategy = ""
            else:
                cam_used = "static locked-off camera, fixed shot"
                cam_mode_used = "static"
                cam_strategy = ""
        return {
            "ok": True,
            "engine": eng,
            "engine_label": ENGINE_H3_LABEL if eng == ENGINE_H3 else ENGINE_LTX_LABEL,
            "api_config": None,
            "api_id": "",
            "model": "h3_ref2va" if eng == ENGINE_H3 else "ltx_video",
            "route_reason": reason,
            "lipsync_method": "h3_ref2va_native" if (eng == ENGINE_H3 and strong_lip) else "none",
            "complexity": comp,
            "candidate_apis": [a for a, _ in candidates],
            "skipped_apis": skipped,
            "blocked": False,
            "error": "",
            "error_message": "",
            "h3_steps": h3_steps if eng == ENGINE_H3 else None,
            "step_tier": step_tier if eng == ENGINE_H3 else "ltx_fast",
            "camera_requested": cam_req,
            "camera_used": cam_used,
            "camera_mode": cam_mode_used,
            "camera_degraded": cam_degraded,
            "camera_degrade_strategy": cam_strategy,
        }

    def _blocked(reason: str, msg: str) -> dict[str, Any]:
        return {
            "ok": False,
            "engine": "",
            "engine_label": "无可用视频引擎",
            "api_config": None,
            "api_id": "",
            "model": "",
            "route_reason": reason,
            "lipsync_method": "none",
            "complexity": comp,
            "candidate_apis": [],
            "skipped_apis": skipped,
            "blocked": True,
            "error": "no_available_video_engine",
            "error_message": msg,
            "h3_steps": None,
            "step_tier": "",
            "camera_requested": cam_req,
            "camera_used": "",
            "camera_mode": "static",
            "camera_degraded": bool(cam_comp == "complex"),
            "camera_degrade_strategy": "",
        }

    # Case 1: Already upgraded from local failure -> API only, NEVER bounce back to local!
    if upgraded_from_local:
        if candidates:
            return _pick_api(candidates[0], "local_fail_upgrade_api")
        return _blocked(
            "upgraded_from_local_all_apis_unavailable",
            "本地失败升级 API 后所有可用 API 均失败或不可用（已禁止弹回本地死循环，严禁降级 Ken Burns）",
        )

    # Case 2: Pure online mode (local_enabled=False)
    if not local_enabled:
        if candidates:
            return _pick_api(candidates[0], "pure_online_api")
        return _blocked(
            "pure_online_no_available_api",
            "纯线上模式已关闭本地视频，且当前无已启用、能力匹配且预算/额度可用的视频 API（严禁降级 Ken Burns）",
        )

    # Case 3: Hybrid mode (local_enabled=True)
    # 3a. prefer_native_audio_api for strong lipsync shots
    if strong_lip and policy == "prefer_native_audio_api":
        native_cands = [
            pair for pair in candidates if bool((pair[0].get("capabilities") or {}).get("native_lipsync"))
        ]
        if native_cands:
            return _pick_api(native_cands[0], "prefer_native_audio_api")

    # 3b. Complex shot -> direct API if allowed and capable API available.
    # 本地优先 / 配额保护：只有达到 complex_api_min_score 的复杂镜头才直连线上；
    # 配置 complex_api_whitelist（非空）时，仅白名单镜头走线上，其余一律本地 H3。
    min_complex_score = float(cfg.get("complex_api_min_score") or 0.0)
    whitelist = {str(x).strip() for x in (cfg.get("complex_api_whitelist") or []) if str(x).strip()}
    shot_cid = str(sh.get("clip_id") or sh.get("shot_id") or sh.get("id") or "").strip()
    try:
        comp_score_val = float(comp.get("complexity_score") or 0.0)
    except (TypeError, ValueError):
        comp_score_val = 0.0
    complex_allowed = bool(comp["is_complex"]) and comp_score_val >= min_complex_score
    if whitelist:
        complex_allowed = shot_cid in whitelist
    if complex_allowed and cfg.get("allow_complex_direct_api", True) and candidates:
        return _pick_api(candidates[0], "hybrid_complex_direct_api")

    # 3c. Local H3 / LTX rules (respecting h3_enabled & ltx_enabled)
    local_choice = choose_engine(sh, h3_runnable=h3_runnable)
    pref_eng = local_choice["engine"]
    if pref_eng == ENGINE_H3 and local_choice.get("engine_reason") == "ltx_unavailable_h3" and ltx_avail:
        pref_eng = ENGINE_LTX

    if pref_eng == ENGINE_H3:
        if h3_avail:
            return _pick_local(ENGINE_H3, f"local_{local_choice['engine_reason']}")
        # H3 unavailable: can LTX take it? Only if no dialogue/closeup/strong lipsync
        if ltx_avail and not strong_lip and not _is_closeup(sh) and not comp["is_complex"]:
            return _pick_local(ENGINE_LTX, "local_h3_disabled_use_ltx")
        if candidates and cfg.get("allow_local_fail_upgrade_api", True):
            return _pick_api(candidates[0], "local_h3_unavailable_upgrade_api")
        return _blocked(
            "local_h3_unavailable_no_api",
            "本地 H3 未开启或不可运行，且无可用视频 API 接管（严禁降级 Ken Burns/Wan/SVD）",
        )

    # pref_eng == ENGINE_LTX
    if ltx_avail:
        return _pick_local(ENGINE_LTX, f"local_{local_choice['engine_reason']}")
    if h3_avail:
        return _pick_local(ENGINE_H3, "local_ltx_disabled_use_h3")
    if candidates and cfg.get("allow_local_fail_upgrade_api", True):
        return _pick_api(candidates[0], "local_unavailable_upgrade_api")
    return _blocked(
        "all_engines_unavailable",
        "本地 H3/LTX 均未开启或不可运行，且无可用视频 API（严禁降级 Ken Burns/Wan/SVD）",
    )


# ==============================================================================
# Speed (step tiering & estimation), Pacing (durations & alternation), Camera Degradation
# ==============================================================================

SHOT_SIZE_CYCLE: tuple[str, ...] = ("medium", "closeup", "over_shoulder", "prop_empty", "medium")
SHOT_SIZE_FRAMING_ZH: dict[str, str] = {
    "medium": "中景",
    "closeup": "反应特写",
    "over_shoulder": "过肩",
    "prop_empty": "道具/空镜",
    "wide": "中全景",
}


def choose_h3_steps(shot: dict[str, Any] | None) -> dict[str, Any]:
    """Return H3 step tiering: 4-step turbo for dialogue/closeup/small-action/reaction;
    8-step quality ONLY for multi-person or complex actions."""
    from app.video.performance import step_tier_for_shot

    steps, tier = step_tier_for_shot(shot)
    reason = "multi_or_complex_action_8step" if steps >= 8 else "dialogue_or_simple_4step_turbo"
    return {"h3_steps": steps, "step_tier": tier, "reason": reason}


def estimate_episode_render_time(
    shots: list[dict[str, Any]],
    *,
    sec_per_step_h3: float = 6.5,
    ltx_sec_per_clip: float = 12.0,
    api_sec_per_clip: float = 20.0,
    flux_subtle_sec_per_clip: float = 4.0,
    ltx_available: bool = True,
) -> dict[str, Any]:
    """Estimate total episode video render time vs all-8-step H3 baseline."""
    counts = {"turbo_4": 0, "quality_8": 0, "ltx": 0, "api": 0, "flux_subtle": 0}
    baseline_all8_sec = 0.0
    estimated_sec = 0.0

    for sh in shots or []:
        baseline_all8_sec += 8.0 * sec_per_step_h3
        eng = str(sh.get("engine") or "").strip()
        if not eng:
            if _is_empty_or_transition(sh) and ltx_available:
                eng = ENGINE_LTX
            else:
                eng = ENGINE_H3
        if eng == ENGINE_LTX:
            counts["ltx"] += 1
            estimated_sec += ltx_sec_per_clip
        elif eng == ENGINE_API:
            counts["api"] += 1
            estimated_sec += api_sec_per_clip
        elif eng == ENGINE_FLUX_SUBTLE:
            counts["flux_subtle"] += 1
            estimated_sec += flux_subtle_sec_per_clip
        else:
            st = choose_h3_steps(sh)
            if st["h3_steps"] <= 4:
                counts["turbo_4"] += 1
                estimated_sec += 4.0 * sec_per_step_h3
            else:
                counts["quality_8"] += 1
                estimated_sec += 8.0 * sec_per_step_h3

    saved_sec = max(0.0, baseline_all8_sec - estimated_sec)
    reduction_pct = (saved_sec / baseline_all8_sec * 100.0) if baseline_all8_sec > 0 else 0.0
    return {
        "shot_count": len(shots or []),
        "baseline_all8_sec": round(baseline_all8_sec, 1),
        "estimated_sec": round(estimated_sec, 1),
        "saved_sec": round(saved_sec, 1),
        "reduction_pct": round(reduction_pct, 1),
        "counts": counts,
    }


def normalize_shot_size(shot: dict[str, Any]) -> str:
    """Bucket a shot into medium / closeup / over_shoulder / prop_empty / wide."""
    kind = str(shot.get("shot_kind") or shot.get("kind") or "").strip().lower()
    if kind in ("empty", "prop", "broll", "establishing", "空镜", "道具") or _is_empty_or_transition(shot):
        return "prop_empty"
    txt = _shot_type_text(shot).lower()
    if any(k in txt for k in ("过肩", "over_shoulder", "over-the-shoulder", "ots")):
        return "over_shoulder"
    if any(k in txt for k in ("特写", "大特写", "近景", "close", "closeup", "cu", "ecu")):
        return "closeup"
    if any(k in txt for k in ("全景", "远景", "wide", "full_body", "establishing")):
        return "wide"
    return "medium"


def is_redundant_transition(shot: dict[str, Any]) -> bool:
    """True when a shot has no dialogue AND no new action/visual progression (redundant transition)."""
    sh = dict(shot or {})
    if sh.get("redundant_transition"):
        return True
    if _has_dialogue(sh):
        return False
    kind = str(sh.get("shot_kind") or sh.get("kind") or "").strip().lower()
    if kind in ("empty", "establishing", "reaction", "prop", "action"):
        return False
    if kind == "transition":
        action_txt = " ".join(
            str(sh.get(k) or "").strip()
            for k in ("body_motion_en", "action", "scene_need", "new_action")
        ).strip()
        vis = str(sh.get("visual") or sh.get("action_desc_en") or "").strip()
        if not action_txt and (not vis or any(w in vis for w in ("过渡", "转场", "停顿", "空白", "transition"))):
            return True
    return False


def split_narration_clauses(text: str, *, max_chars: int = 18) -> list[str]:
    """Split narration into short punchy clauses suitable for brief beats + pauses."""
    raw = str(text or "").strip()
    if not raw:
        return []
    parts = [p.strip() for p in _PUNCT_SPLIT.split(raw) if p and p.strip()]
    out: list[str] = []
    for part in parts:
        if len(part) <= max_chars:
            out.append(part)
        else:
            for i in range(0, len(part), max_chars):
                chunk = part[i : i + max_chars].strip()
                if chunk:
                    out.append(chunk)
    return out


def apply_tiered_duration(shot: dict[str, Any]) -> list[dict[str, Any]]:
    """Tiered duration rules:
      - Reaction / action / empty shots: 2.0-3.0s
      - Dialogue shots: 4.0-5.0s; long dialogue (>5.0s or >22 chars) splits into speaking + reaction pair.
    """
    from app.video.camera import normalize_camera_fields

    sh = normalize_camera_fields(dict(shot or {}))
    has_dlg = _has_dialogue(sh)
    dlg = _dialogue_text(sh)
    try:
        sec = float(sh.get("target_sec") or (4.5 if has_dlg else 2.5))
    except (TypeError, ValueError):
        sec = 4.5 if has_dlg else 2.5

    if has_dlg:
        need = estimate_dialogue_speak_sec(dlg) if dlg else sec
        if sec > 5.0 or need > 5.0 or len(dlg) > 22:
            # Split long dialogue into speaking (4-5s) + reaction (2.5s)
            base_id = str(sh.get("shot_id") or sh.get("id") or "SHOT")
            a = dict(sh)
            b = dict(sh)
            a["shot_id"] = f"{base_id}_a"
            a["target_sec"] = float(min(5.0, max(4.0, round(min(need, 5.0), 1))))
            a["duration_adjusted"] = "tiered_speak_react"

            b["shot_id"] = f"{base_id}_b"
            b["dialogue"] = ""
            b["tts_text"] = ""
            for k in ("line", "lines", "speech", "dialogue_beats"):
                if k in b:
                    b[k] = [] if isinstance(b.get(k), list) else ""
            b["shot_kind"] = "reaction"
            b["is_reaction_shot"] = True
            b["performance_type"] = "reaction_silent"
            b["framing"] = "反应特写"
            b["needs_lipsync"] = False
            b["target_sec"] = 2.5
            b["duration_adjusted"] = "tiered_speak_react"
            b["split_from"] = base_id
            a["split_from"] = base_id
            return [a, b]
        sh["target_sec"] = float(min(5.0, max(4.0, round(sec, 1))))
        return [sh]

    # Reaction / action / empty -> 2.0-3.0s
    sh["target_sec"] = float(min(3.0, max(2.0, round(sec, 1))))
    return [sh]


def degrade_complex_camera_shot(shot: dict[str, Any]) -> list[dict[str, Any]]:
    """Pure-local complex camera degradation: mark camera_degraded=True and split into
    start-framing + end-framing static/subtle sub-shots (simulating camera move via editing cut,
    NEVER forcing complex orbit/tracking into H3 or using Ken Burns)."""
    from app.video.camera import normalize_camera_fields

    sh = normalize_camera_fields(dict(shot or {}))
    orig_cam = str(sh.get("camera_motion_en") or "")
    base_id = str(sh.get("shot_id") or sh.get("id") or "SHOT")
    start_end = str(sh.get("camera_start_end") or sh.get("start_end") or "medium shot -> close-up")
    parts = [x.strip() for x in re.split(r"->|→", start_end, maxsplit=1)]
    start_frame = parts[0] if parts and parts[0] else "中全景"
    end_frame = parts[1] if len(parts) > 1 and parts[1] else "反应特写"

    a = dict(sh)
    b = dict(sh)
    a["shot_id"] = f"{base_id}_cam_a"
    b["shot_id"] = f"{base_id}_cam_b"
    a["split_from"] = base_id
    b["split_from"] = base_id
    a["framing"] = start_frame
    b["framing"] = end_frame
    a["target_sec"] = 2.5
    b["target_sec"] = 2.5

    for sub, role_label in ((a, "start_frame"), (b, "end_frame")):
        sub["camera_requested"] = orig_cam
        sub["camera_motion_en"] = orig_cam  # preserve original intent
        sub["camera_used"] = f"static locked-off camera (degraded {role_label})"
        sub["camera_mode"] = "static"
        sub["camera_degraded"] = True
        sub["camera_degrade_strategy"] = "split_shot_start_end_cut"

    # B sub-shot is silent reaction/arrival if A carried dialogue
    if _has_dialogue(a):
        b["dialogue"] = ""
        b["tts_text"] = ""
        b["shot_kind"] = "reaction"
        b["needs_lipsync"] = False

    return [a, b]


def enforce_pacing_and_alternation(
    shots: list[dict[str, Any]],
    *,
    prune_redundant: bool = True,
    target_min_shots: int = 25,
    target_max_shots: int = 40,
) -> dict[str, Any]:
    """Apply tiered durations, prune redundant transitions, enforce shot-size alternation
    (no 3+ consecutive identical sizes), and report episode pacing metrics."""
    from app.video.camera import normalize_camera_fields

    pruned = 0
    expanded: list[dict[str, Any]] = []
    for raw in shots or []:
        if not isinstance(raw, dict):
            continue
        if prune_redundant and is_redundant_transition(raw):
            pruned += 1
            continue
        expanded.extend(apply_tiered_duration(raw))

    # Break runs of 3+ consecutive identical shot sizes
    alternation_fixes = 0
    sizes: list[str] = []
    cycle_idx = 0
    for sh in expanded:
        sh = normalize_camera_fields(sh)
        sz = normalize_shot_size(sh)
        if len(sizes) >= 2 and sizes[-1] == sz and sizes[-2] == sz:
            # Pick next different size from SHOT_SIZE_CYCLE
            for _ in range(len(SHOT_SIZE_CYCLE)):
                cand = SHOT_SIZE_CYCLE[cycle_idx % len(SHOT_SIZE_CYCLE)]
                cycle_idx += 1
                if cand != sz:
                    sz = cand
                    break
            sh["framing"] = SHOT_SIZE_FRAMING_ZH.get(sz, "反应特写")
            sh["shot_size_bucket"] = sz
            sh["pacing_adjusted"] = True
            alternation_fixes += 1
        else:
            sh["shot_size_bucket"] = sz
        sizes.append(sz)

    # Compute max consecutive identical shot sizes & mix counts
    max_run = 0
    cur_run = 0
    prev_sz = ""
    mix = {"dialogue": 0, "reaction": 0, "empty": 0, "action": 0}
    for sh, sz in zip(expanded, sizes):
        if sz == prev_sz:
            cur_run += 1
        else:
            cur_run = 1
            prev_sz = sz
        if cur_run > max_run:
            max_run = cur_run

        if _has_dialogue(sh):
            mix["dialogue"] += 1
        elif str(sh.get("shot_kind") or "").lower() == "reaction" or sh.get("is_reaction_shot"):
            mix["reaction"] += 1
        elif _is_empty_or_transition(sh):
            mix["empty"] += 1
        else:
            mix["action"] += 1

    count = len(expanded)
    return {
        "shots": expanded,
        "shot_count": count,
        "in_target_range": target_min_shots <= count <= target_max_shots,
        "target_range": [target_min_shots, target_max_shots],
        "mix": mix,
        "pruned_redundant": pruned,
        "alternation_fixes": alternation_fixes,
        "max_consecutive_same_size": max_run,
    }

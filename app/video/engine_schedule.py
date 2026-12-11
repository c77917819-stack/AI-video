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


def choose_engine(shot: dict | None) -> dict[str, Any]:
    """Return engine scheduling fields for a shot.

    Model-provided engine / video_engine / engine_hint are ignored.
    Rule (producer override):
      dialogue OR 特写/近景 → H3
      otherwise → LTX
    Reaction shots do NOT get a special LTX override: a 近景/特写 reaction
    plate must stay on H3 for micro-expression quality.
    """
    sh = dict(shot or {})
    if _has_dialogue(sh) or _is_closeup(sh):
        engine = ENGINE_H3
        reason = "dialogue_or_closeup"
    else:
        engine = ENGINE_LTX
        reason = "ltx_default"
    return {
        "engine": engine,
        "engine_label": ENGINE_H3_LABEL if engine == ENGINE_H3 else ENGINE_LTX_LABEL,
        "engine_reason": reason,
        "lip_sync": engine == ENGINE_H3,
    }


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

    # Strip any model-invented engine before override
    for k in ("engine", "video_engine", "engine_hint", "engine_label", "engine_reason"):
        sh.pop(k, None)
    eng = choose_engine(sh)
    sh.update(eng)
    if _is_closeup(sh):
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
                f"镜头 {base_id} 台词过长（约需 {need:.1f}s>8s），禁止截断台词。"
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
        b["movement"] = b.get("movement") or "static"
        b["suggested_move"] = b.get("suggested_move") or "static"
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
    for sh in shots:
        if not isinstance(sh, dict):
            continue
        expanded.extend(split_overlong_shot(sh))
    if not expanded:
        raise RuntimeError(AGENT_SLICE_FAIL)
    return [
        stamp_shot_assets(sh, locks=locks, bg_library=bg_library) for sh in expanded
    ]

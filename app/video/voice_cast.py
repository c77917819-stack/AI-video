"""角色 → 固定声线（全局 Voice Library / 旧 edge-tts 兼容）：全片一人一声，写入 locks。"""

from __future__ import annotations

import hashlib
from typing import Any

# 旧 edge-tts 声线池（仅在 Voice Library 不可用时兜底）
VOICE_POOL_FEMALE = [
    "zh-CN-XiaoxiaoNeural",
    "zh-CN-XiaoyiNeural",
    "zh-CN-liaoning-XiaobeiNeural",
    "zh-CN-shaanxi-XiaoniNeural",
]
VOICE_POOL_MALE = [
    "zh-CN-YunxiNeural",
    "zh-CN-YunjianNeural",
    "zh-CN-YunxiaNeural",
]
NARRATOR_VOICE = "zh-CN-YunyangNeural"
DEFAULT_VOICE = "zh-CN-XiaoxiaoNeural"

GENDER_HINTS_FEMALE = ("女", "female", "她", "姑娘", "小姐", "夫人", "姐", "妹", "娘", "奶奶", "外婆", "姥姥")
GENDER_HINTS_MALE = ("男", "male", "他", "少爷", "先生", "哥", "弟", "叔", "爷", "爷爷", "外公", "姥爷")


def _stable_index(key: str, n: int) -> int:
    if n <= 0:
        return 0
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % n


def _is_library_voice(v: Any) -> bool:
    s = str(v or "")
    return s.startswith("vl_")


def infer_gender(ch: dict) -> str:
    blob = " ".join(
        str(ch.get(k) or "")
        for k in ("gender", "sex", "appearance", "identity", "role", "name", "ref_prompt")
    ).lower()
    if any(h.lower() in blob for h in GENDER_HINTS_FEMALE):
        return "female"
    if any(h.lower() in blob for h in GENDER_HINTS_MALE):
        return "male"
    role = str(ch.get("role") or "")
    if any(x in role for x in ("女主", "女配", "妻子", "母亲")):
        return "female"
    if any(x in role for x in ("男主", "男配", "父亲", "丈夫")):
        return "male"
    return "unknown"


def pick_voice_for_character(ch: dict, *, used: set[str] | None = None) -> str:
    """Deterministic voice for one character; prefer Voice Library prototype unless no library."""
    from app.video.local_tts import is_usable_voice

    used = used or set()
    cur = ch.get("tts_voice") or ch.get("voice_id")
    if _is_library_voice(cur):
        return str(cur)
    try:
        from app.video.voice_bible import build_voice_bible_from_locks, match_prototype, heuristic_voice_fields

        fields = heuristic_voice_fields(ch)
        proto = match_prototype(fields, used=used)
        if proto.get("voice_id"):
            return str(proto["voice_id"])
    except Exception:
        pass
    if cur and is_usable_voice(cur):
        return str(cur)
    gender = infer_gender(ch)
    pool = list(VOICE_POOL_FEMALE if gender == "female" else VOICE_POOL_MALE if gender == "male" else (VOICE_POOL_FEMALE + VOICE_POOL_MALE))
    key = str(ch.get("face_id") or ch.get("name") or "char")
    start = _stable_index(key, len(pool))
    for off in range(len(pool)):
        voice = pool[(start + off) % len(pool)]
        if voice not in used:
            return voice
    return pool[start] if pool else DEFAULT_VOICE


def assign_voices_to_locks(locks: dict) -> dict:
    """Mutate locks.characters with stable voice_id; set narrator + voice_map + Voice Bible."""
    from app.video.local_tts import is_usable_voice

    locks = dict(locks or {})
    chars = list(locks.get("characters") or [])
    # 项目级 Voice Bible 已存在（且含角色）时：不重分配，只同步回 locks（跨集/重跑不乱换）
    vb = locks.get("voice_bible")
    if isinstance(vb, dict) and vb.get("locked") and isinstance(vb.get("characters"), dict):
        chars_by_name = vb["characters"]
        for ch in chars:
            nm = str(ch.get("name") or "")
            entry = chars_by_name.get(nm)
            if isinstance(entry, dict) and entry.get("voice_id"):
                ch["voice_id"] = entry["voice_id"]
                ch["tts_voice"] = entry["voice_id"]
                ch["tts_voice_locked"] = True
                ch["voice_ref_audio"] = entry.get("ref_audio") or ""
                ch["voice_preset"] = entry
        locks["characters"] = chars
        # narrator / maps
        nar = (vb.get("narrator") or {}).get("voice_id") or vb.get("narrator_voice_id") or NARRATOR_VOICE
        locks["narrator_voice"] = nar
        locks["narration_voice_id"] = nar
        voice_map = {str(c.get("name") or ""): c.get("voice_id") for c in chars if c.get("name")}
        voice_map["旁白"] = nar
        locks["voice_map"] = voice_map
        locks["voice_id_map"] = {str(c.get("name") or ""): c.get("voice_id") for c in chars if c.get("name")}
        locks["voice_id_map"]["旁白"] = nar
        style = dict(locks.get("style") or {})
        style["tts_policy"] = "one_character_one_voice"
        locks["style"] = style
        return locks

    # 首次分配：优先使用全局 Voice Library
    try:
        from app.video.voice_bible import build_voice_bible_from_locks

        overrides = dict(locks.get("voice_overrides") or {})
        vb = build_voice_bible_from_locks(locks, overrides=overrides, use_llm=False)
        # fixpoint：把已算出的 voice_id 写回角色，再重建保证同源
        chars_by_name = vb.get("characters") or {}
        for ch in chars:
            nm = str(ch.get("name") or "")
            entry = chars_by_name.get(nm)
            if isinstance(entry, dict) and entry.get("voice_id"):
                ch["voice_id"] = entry["voice_id"]
                ch["tts_voice"] = entry["voice_id"]
                ch["tts_voice_locked"] = True
                ch["voice_ref_audio"] = entry.get("ref_audio") or ""
                ch["voice_preset"] = entry
        locks["characters"] = chars
        nar = (vb.get("narrator") or {}).get("voice_id") or NARRATOR_VOICE
        locks["voice_bible"] = vb
        locks["narrator_voice"] = nar
        locks["narration_voice_id"] = nar
        voice_map = {str(c.get("name") or ""): c.get("voice_id") for c in chars if c.get("name")}
        voice_map["旁白"] = nar
        locks["voice_map"] = voice_map
        locks["voice_id_map"] = {str(c.get("name") or ""): c.get("voice_id") for c in chars if c.get("name")}
        locks["voice_id_map"]["旁白"] = nar
        style = dict(locks.get("style") or {})
        style["tts_policy"] = "one_character_one_voice"
        locks["style"] = style
        return locks
    except Exception:
        pass

    # 极端兜底：Voice Library 不可用，走旧 edge-tts 声线池
    used: set[str] = set()
    for ch in chars:
        v = ch.get("tts_voice")
        if is_usable_voice(v) or _is_library_voice(v):
            used.add(str(v))
        elif v and not _is_library_voice(v):
            ch["tts_voice_stale"] = str(v)
            ch.pop("tts_voice", None)
            ch.pop("tts_voice_locked", None)
    for ch in chars:
        if not is_usable_voice(ch.get("tts_voice")) and not _is_library_voice(ch.get("tts_voice")):
            voice = pick_voice_for_character(ch, used=used)
            ch["tts_voice"] = voice
            ch["tts_voice_locked"] = True
        used.add(str(ch["tts_voice"]))
        ch["voice_id"] = str(ch.get("voice_id") or ch.get("tts_voice"))
        ch.setdefault("tts_profile", infer_gender(ch))
    locks["characters"] = chars
    voice_map = {str(c.get("name") or ""): c.get("tts_voice") for c in chars if c.get("name")}
    locks["voice_map"] = voice_map
    locks["voice_id_map"] = {
        str(c.get("name") or ""): c.get("voice_id") or c.get("tts_voice") for c in chars if c.get("name")
    }
    locks["narrator_voice"] = locks.get("narrator_voice") or NARRATOR_VOICE
    style = dict(locks.get("style") or {})
    style["tts_policy"] = "one_character_one_voice"
    locks["style"] = style
    return locks


def resolve_speaker_name(shot: dict, locks: dict | None = None) -> str | None:
    """Who speaks this clip: 旁白/画外音 -> None；多人镜按 speaker/台词前缀 > 显式 speaker > cast[0]。"""
    from app.video.multi_person import is_multi_person, pick_speaker

    mode = str((shot or {}).get("dialogue_mode") or "").strip()
    explicit = ""
    for key in ("speaker", "voice_character", "dialogue_speaker"):
        val = (shot or {}).get(key)
        if isinstance(val, str) and val.strip():
            explicit = val.strip()
            break
        if isinstance(val, list) and val:
            explicit = str(val[0]).strip()
            break
    if explicit and any(k in explicit for k in ("旁白", "narrator", "画外音")):
        return None
    if mode == "offscreen_voiceover" and not explicit:
        return None
    if str((shot or {}).get("is_narration") or "").lower() in {"true", "1", "yes"}:
        return None
    if is_multi_person(shot):
        spk = pick_speaker(shot)
        if spk:
            return spk
        return explicit or None
    if explicit:
        return explicit
    cast = (shot or {}).get("cast") or []
    if isinstance(cast, list) and cast and not (mode == "offscreen_voiceover"):
        return str(cast[0]).strip() or None
    return None


def voice_for_shot(shot: dict, locks: dict | None = None) -> dict[str, Any]:
    """Return {voice, speaker, source, preset, is_narrator, dialogue_mode} for TTS queue — 全片同角色同声。"""
    from app.video.local_tts import is_usable_voice

    locks = locks or {}
    shot = shot or {}
    mode = str(shot.get("dialogue_mode") or "").strip()
    speaker = resolve_speaker_name(shot, locks)
    vb = locks.get("voice_bible") or {}
    if isinstance(vb, dict) and vb.get("locked") and (vb.get("characters") or vb.get("narrator")):
        chars = vb.get("characters") or {}
        nar = vb.get("narrator") or {}
        if not speaker:
            default_vid = str(nar.get("voice_id") or vb.get("narrator_voice_id") or NARRATOR_VOICE)
            override_vid = str(shot.get("narrator_voice_id") or "").strip()
            vid = override_vid or default_vid
            preset = nar
            source = "voice_bible_narrator"
            if override_vid and override_vid != default_vid:
                # 分时期旁白：按显式旁白声线覆盖（如童年场景用童年陈默声线）
                for e in list(chars.values()) + [nar]:
                    if isinstance(e, dict) and str(e.get("voice_id") or "") == override_vid:
                        preset = e
                        source = "voice_bible_narrator_override"
                        break
            return {
                "voice": vid,
                "speaker": None,
                "source": source,
                "preset": preset,
                "is_narrator": True,
                "dialogue_mode": mode or "offscreen_voiceover",
            }
        entry = chars.get(speaker)
        if not isinstance(entry, dict):
            for nm, e in chars.items():
                if nm and (nm in speaker or speaker in nm):
                    entry = e
                    speaker = nm
                    break
        if isinstance(entry, dict) and entry.get("voice_id"):
            return {
                "voice": str(entry["voice_id"]),
                "speaker": speaker,
                "source": "voice_bible",
                "preset": entry,
                "is_narrator": bool(entry.get("is_narrator")),
                "dialogue_mode": mode or "onscreen_dialogue",
            }
        # 角色还没锁进 Voice Bible（late cast）：临时从库匹配，提示上层刷新
        try:
            from app.video.voice_bible import match_prototype, heuristic_voice_fields, voice_entry_from_proto

            fields = heuristic_voice_fields({"name": speaker})
            proto = match_prototype(fields, used={str(e.get("voice_id")) for e in chars.values() if isinstance(e, dict)})
            entry2 = voice_entry_from_proto(proto, fields)
            return {
                "voice": str(entry2["voice_id"]),
                "speaker": speaker,
                "source": "voice_bible_ephemeral",
                "preset": entry2,
                "is_narrator": False,
                "dialogue_mode": mode or "onscreen_dialogue",
            }
        except Exception:
            pass

    # 旧项目兼容：edge 声线池
    voice_map = {
        str(k): str(v) for k, v in dict(locks.get("voice_map") or {}).items()
        if is_usable_voice(v) or _is_library_voice(v)
    }
    for ch in locks.get("characters") or []:
        name = ch.get("name")
        v = ch.get("tts_voice") or ch.get("voice_id")
        if name and (is_usable_voice(v) or _is_library_voice(v)):
            voice_map[str(name)] = str(v)
    if not speaker:
        voice = locks.get("narrator_voice") or vb.get("narrator_voice_id") or NARRATOR_VOICE
        if not is_usable_voice(voice) and not _is_library_voice(voice):
            voice = NARRATOR_VOICE
        return {
            "voice": voice,
            "speaker": None,
            "source": "narrator",
            "preset": (vb.get("narrator") if isinstance(vb, dict) else None),
            "is_narrator": True,
            "dialogue_mode": mode or "offscreen_voiceover",
        }
    if speaker in voice_map:
        return {"voice": voice_map[speaker], "speaker": speaker, "source": "lock", "preset": None, "is_narrator": False, "dialogue_mode": mode}
    for name, voice in voice_map.items():
        if name and (name in speaker or speaker in name):
            return {"voice": voice, "speaker": name, "source": "lock_fuzzy", "preset": None, "is_narrator": False, "dialogue_mode": mode}
    stub = {"name": speaker, "face_id": f"face_{speaker}"}
    for ch in locks.get("characters") or []:
        if ch.get("name") == speaker:
            stub = ch
            break
    used = set(voice_map.values())
    voice = pick_voice_for_character(stub, used=used)
    return {"voice": voice, "speaker": speaker, "source": "ephemeral", "preset": None, "is_narrator": False, "dialogue_mode": mode}

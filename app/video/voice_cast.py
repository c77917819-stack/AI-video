"""角色 → 固定 edge-tts 声线：全片一人一声，写入 locks。"""

from __future__ import annotations

import hashlib
from typing import Any

# 稳定声线池（简体中文 Neural）；按性别分组避免「一人多声」
#
# 只收 edge-tts 服务端真实可用的声线（白名单见 local_tts.USABLE_VOICES）。
# 以前这里放了 12 条，其中 8 条已从服务端目录删除，角色一旦被分到那些
# 声线就会永久静音——这是「代码裂痕」整集无声的根因。
# 方言音色（Xiaobei/Xiaoni）放在池尾，只在普通话声线用尽时才用。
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
# 旁白单独占用 Yunyang，不与角色抢音色
NARRATOR_VOICE = "zh-CN-YunyangNeural"
DEFAULT_VOICE = "zh-CN-XiaoxiaoNeural"

GENDER_HINTS_FEMALE = ("女", "female", "她", "姑娘", "小姐", "夫人", "姐", "妹", "娘")
GENDER_HINTS_MALE = ("男", "male", "他", "少爷", "先生", "哥", "弟", "叔", "爷")


def _stable_index(key: str, n: int) -> int:
    if n <= 0:
        return 0
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % n


def infer_gender(ch: dict) -> str:
    blob = " ".join(
        str(ch.get(k) or "")
        for k in ("gender", "sex", "appearance", "identity", "role", "name", "ref_prompt")
    ).lower()
    if any(h.lower() in blob for h in GENDER_HINTS_FEMALE):
        return "female"
    if any(h.lower() in blob for h in GENDER_HINTS_MALE):
        return "male"
    # role heuristics
    role = str(ch.get("role") or "")
    if any(x in role for x in ("女主", "女配", "妻子", "母亲")):
        return "female"
    if any(x in role for x in ("男主", "男配", "父亲", "丈夫")):
        return "male"
    return "unknown"


def pick_voice_for_character(ch: dict, *, used: set[str] | None = None) -> str:
    """Deterministic voice for one character; prefer unused voices in gender pool."""
    from app.video.local_tts import is_usable_voice

    used = used or set()
    # 只认白名单里的声线：历史项目里锁过已失效的声线，不能再沿用
    if ch.get("tts_voice") and is_usable_voice(ch.get("tts_voice")):
        return str(ch["tts_voice"])
    gender = infer_gender(ch)
    pool = list(VOICE_POOL_FEMALE if gender == "female" else VOICE_POOL_MALE if gender == "male" else (VOICE_POOL_FEMALE + VOICE_POOL_MALE))
    key = str(ch.get("face_id") or ch.get("name") or "char")
    # try stable pick first; if taken, walk pool
    start = _stable_index(key, len(pool))
    for off in range(len(pool)):
        voice = pool[(start + off) % len(pool)]
        if voice not in used:
            return voice
    return pool[start] if pool else DEFAULT_VOICE


def assign_voices_to_locks(locks: dict) -> dict:
    """Mutate locks.characters with stable tts_voice; set narrator + voice_map."""
    from app.video.local_tts import is_usable_voice

    locks = dict(locks or {})
    chars = list(locks.get("characters") or [])
    used: set[str] = set()
    # preserve already assigned first —— 但只保留仍然可用的声线；
    # 已失效的声线（如 YunhaoNeural）必须重新分配，否则该角色永远静音。
    for ch in chars:
        v = ch.get("tts_voice")
        if is_usable_voice(v):
            used.add(str(v))
        elif v:
            ch["tts_voice_stale"] = str(v)
            ch.pop("tts_voice", None)
            ch.pop("tts_voice_locked", None)
    for ch in chars:
        if not is_usable_voice(ch.get("tts_voice")):
            voice = pick_voice_for_character(ch, used=used)
            ch["tts_voice"] = voice
            ch["tts_voice_locked"] = True
        used.add(str(ch["tts_voice"]))
        ch["voice_id"] = str(ch.get("tts_voice"))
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
    """Who speaks this clip: 多人镜按 speaker/台词前缀 > 显式 speaker > cast[0] > None."""
    from app.video.multi_person import is_multi_person, pick_speaker

    # 多人同框：只有正在说话的人拿声音（否则会把 A 的声线配到 B 的嘴型上）
    if is_multi_person(shot):
        spk = pick_speaker(shot)
        if spk:
            return spk
        return None
    for key in ("speaker", "voice_character", "dialogue_speaker"):
        val = shot.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, list) and val:
            return str(val[0]).strip()
    cast = shot.get("cast") or []
    if isinstance(cast, list) and cast:
        # 多人镜：若只有一句对白仍用首位；多对白可后续按行拆
        return str(cast[0]).strip() or None
    return None


def voice_for_shot(shot: dict, locks: dict | None = None) -> dict[str, Any]:
    """Return {voice, speaker, source} for TTS queue step — 全片同角色同声。"""
    from app.video.local_tts import is_usable_voice

    locks = locks or {}
    # 只信任白名单声线：文件里残留的失效声线直接丢弃，让它走重新分配
    voice_map = {
        str(k): str(v) for k, v in dict(locks.get("voice_map") or {}).items() if is_usable_voice(v)
    }
    for ch in locks.get("characters") or []:
        name = ch.get("name")
        if name and is_usable_voice(ch.get("tts_voice")):
            voice_map[str(name)] = str(ch["tts_voice"])
    speaker = resolve_speaker_name(shot, locks)
    if not speaker:
        voice = locks.get("narrator_voice") or NARRATOR_VOICE
        if not is_usable_voice(voice):
            voice = NARRATOR_VOICE
        return {"voice": voice, "speaker": None, "source": "narrator"}
    # exact / fuzzy name match
    if speaker in voice_map:
        return {"voice": voice_map[speaker], "speaker": speaker, "source": "lock"}
    for name, voice in voice_map.items():
        if name and (name in speaker or speaker in name):
            return {"voice": voice, "speaker": name, "source": "lock_fuzzy"}
    # late assign from character stub so redraw stays stable
    stub = {"name": speaker, "face_id": f"face_{speaker}"}
    for ch in locks.get("characters") or []:
        if ch.get("name") == speaker:
            stub = ch
            break
    used = set(voice_map.values())
    voice = pick_voice_for_character(stub, used=used)
    return {"voice": voice, "speaker": speaker, "source": "ephemeral"}

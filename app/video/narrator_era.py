"""旁白分时期声线：小时候的场景旁白用童年声线，成年回望/感慨句用成年旁白。

规则（方案 B 双旁白）：
  * 童年期集数（E01）的旁白默认用「童年陈默」声线（孩子视角讲当时的事）；
  * 明确属于成年回望/后见之明的句子（“后来真离开了”“才发现”“那时候我还不知道”“比田埂远多了”等）
    仍用成年回忆旁白声线，形成“小时候的声音 + 长大后的感慨”的双旁白。
  * 单个镜头可通过 shot['narrator_era'] = 'child' | 'adult' 或 shot['narrator_voice_id'] 显式覆盖。
"""
from __future__ import annotations

from typing import Any

CHILD_NARRATOR_CHARACTER = "童年陈默"
CHILD_EPISODE_INDEXES = {1}

ADULT_REFLECTION_MARKERS: tuple[str, ...] = (
    "爷爷奶奶带大的",
    "比田埂远多了",
    "以为长大以后",
    "后来真离开了",
    "才发现",
    "没人在旁边一步步教",
    "那时候我还不知道",
)


def shot_text(shot: dict[str, Any]) -> str:
    s = shot if isinstance(shot, dict) else {}
    return str(s.get("voiceover_text") or s.get("dialogue") or "").strip()


def is_adult_reflection(text: str) -> bool:
    t = str(text or "").strip()
    if not t:
        return False
    return any(k in t for k in ADULT_REFLECTION_MARKERS)


def narrator_era_for_shot(shot: dict[str, Any], *, episode_index: int = 1) -> str:
    """返回 'child' 或 'adult'。"""
    s = shot if isinstance(shot, dict) else {}
    explicit = str(s.get("narrator_era") or "").strip().lower()
    if explicit in {"child", "adult"}:
        return explicit
    # 显式指定了非旁白原型的声线时，按成年回望处理（除非 voice_id 就是童年角色声线）
    vid = str(s.get("narrator_voice_id") or "").strip()
    if vid and vid != "vl_narrator_adult_male_memory":
        return "child" if vid.startswith("vl_child_") else "adult"
    if is_adult_reflection(shot_text(s)):
        return "adult"
    try:
        ep_i = int(episode_index or 0)
    except Exception:
        ep_i = 0
    return "child" if ep_i in CHILD_EPISODE_INDEXES else "adult"


def narrator_voice_plan(
    shot: dict[str, Any],
    *,
    episode_index: int = 1,
    voice_bible: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """给出旁白镜头的目标声线 plan：{era, voice_id, preset, character}；非童年方案返回 None（用默认成年旁白）。"""
    vb = voice_bible if isinstance(voice_bible, dict) else {}
    s = shot if isinstance(shot, dict) else {}
    explicit_vid = str(s.get("narrator_voice_id") or "").strip()
    era = narrator_era_for_shot(s, episode_index=episode_index)
    if explicit_vid:
        preset = None
        for e in list((vb.get("characters") or {}).values()) + [vb.get("narrator") or {}]:
            if isinstance(e, dict) and str(e.get("voice_id") or "") == explicit_vid:
                preset = e
                break
        return {
            "era": era,
            "voice_id": explicit_vid,
            "preset": preset or vb.get("narrator") or {},
            "character": CHILD_NARRATOR_CHARACTER if era == "child" else "旁白",
        }
    if era != "child":
        return None
    chars = vb.get("characters") or {}
    entry = chars.get(CHILD_NARRATOR_CHARACTER)
    if not isinstance(entry, dict) or not entry.get("voice_id"):
        # 兜底：按 voice_id 在角色表里找童年陈默
        for nm, e in chars.items():
            if isinstance(e, dict) and "童年陈默" in str(nm) and e.get("voice_id"):
                entry = e
                break
    if not isinstance(entry, dict) or not entry.get("voice_id"):
        return None
    return {
        "era": "child",
        "voice_id": str(entry["voice_id"]),
        "preset": entry,
        "character": CHILD_NARRATOR_CHARACTER,
    }


def preview_classification(clips: list[dict[str, Any]], *, episode_index: int = 1, voice_bible: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """干跑：返回每个旁白镜头的分类，用于人工核对。"""
    out: list[dict[str, Any]] = []
    for cl in clips or []:
        shot = cl.get("shot") if isinstance(cl.get("shot"), dict) else {}
        mode = str(shot.get("dialogue_mode") or "").strip().lower()
        if not (mode in {"offscreen_voiceover", "narration", "voiceover"} or shot.get("is_narration")):
            continue
        plan = narrator_voice_plan(shot, episode_index=episode_index, voice_bible=voice_bible)
        era = (plan or {}).get("era") or narrator_era_for_shot(shot, episode_index=episode_index)
        out.append({
            "clip": str(cl.get("id") or ""),
            "text": shot_text(shot),
            "era": era,
            "voice_id": (plan or {}).get("voice_id") or "vl_narrator_adult_male_memory",
            "reason": "marker" if is_adult_reflection(shot_text(shot)) else ("explicit" if shot.get("narrator_era") else "default"),
        })
    return out

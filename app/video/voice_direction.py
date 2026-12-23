"""逐场/切片自动配音标记：speaker / dialogue_mode / emotion / intensity / rate / pause。

规则：
  * 旁白 / 画外音 = dialogue_mode=offscreen_voiceover，needs_lipsync=false，pin=false，
    H3 用等长低底噪 drive_audio，decode 混入 fitted 旁白 WAV；prompt 强制闭嘴。
  * 同屏对白 = dialogue_mode=onscreen_dialogue，needs_lipsync=true，pin=true，
    AudioPinner 钉扎口型。
  * 长句按标点/呼吸拆 short beats（写 dialogue_beats，供 TTS 分句+停顿/气口）。
  * 逐场剧本规范化（crew.normalize_episode_screenplay）和切片后都会调用同一套规则。
"""
from __future__ import annotations

import re
from typing import Any

EMOTION_KEYS: list[tuple[str, tuple[str, ...]]] = [
    ("angry", ("怒", "生气", "气急", "骂", "责备", "训", "喝斥", "吼", "凶")),
    ("fear", ("恐惧", "惊慌", "吓", "害怕", "慌张")),
    ("anxious", ("紧张", "着急", "焦虑", "急切", "急", "慌乱", "心虚")),
    ("shocked", ("震惊", "愣", "惊愕", "错愕", "意外")),
    ("grieving", ("悲", "难过", "伤心", "哭", "失落", "心酸")),
    ("vulnerable", ("委屈", "脆弱", "无助", "哽咽")),
    ("suspicious", ("怀疑", "警惕", "戒备", "打量", "试探")),
    ("worried", ("担心", "担忧", "不安", "关切", "心疼", "忧虑")),
    ("exhausted", ("疲惫", "累", "有气无力", "沧桑", "虚弱")),
    ("resigned", ("无奈", "叹气", "自嘲", "认命", "惆怅", "感慨")),
    ("determined", ("坚定", "认真", "果断", "严肃", "倔强", "嘴硬", "硬气", "自信", "警告")),
    ("composed", ("平静", "克制", "低沉", "冷静", "温和", "沉稳")),
    ("excited", ("兴奋", "激动", "欢呼", "欢闹", "欢快", "雀跃", "迫不及待", "热闹")),
    ("hopeful", ("期待", "憧憬", "盼望", "向往", "希望", "好奇")),
    ("playful", ("调皮", "淘气", "狡黠", "机灵", "得意", "耍赖", "逗趣", "俏皮")),
    ("warm", ("温情", "温柔", "关心", "怀念", "亲切", "暖心", "慈爱")),
    ("happy", ("轻松自然", "轻松", "愉快", "开心", "高兴", "满足", "愉悦", "自豪")),
    ("laugh", ("哈哈大笑", "大笑", "欢笑", "哄笑", "笑出声", "捧腹")),
    ("mock", ("嘲笑", "讥笑", "取笑", "打趣", "戏谑", "讽刺", "幸灾乐祸", "坏笑", "调侃", "挤兑", "冷笑", "嫌弃")),
]

_SPEAKER_PREFIX = re.compile(r"^\s*([\u4e00-\u9fffA-Za-z0-9_·]{1,10})\s*[：:]\s*(.+)$", re.S)
_SENT_END = re.compile(r"[。！？!?；;…]")
_SOFT_BREAK = re.compile(r"[，,、：:]")


def split_dialogue_beats(text: str, *, max_chars: int = 18) -> list[str]:
    """按标点/长度拆成适合 TTS 的短 beat；保留原标点，不改变语义。"""
    s = str(text or "").strip()
    if not s:
        return []
    # 先按强标点切句
    raw_parts = [p for p in re.split(r"(?<=[。！？!?；;…])", s) if p.strip()]
    beats: list[str] = []
    for part in raw_parts:
        part = part.strip()
        while len(part) > max_chars:
            # 在 max_chars 附近找软标点/自然停顿
            cut = -1
            for m in _SOFT_BREAK.finditer(part[: max_chars + 1]):
                cut = m.end()
            if cut <= 0:
                cut = max_chars
            head, part = part[:cut].strip(), part[cut:].strip()
            if head:
                beats.append(head)
        if part:
            beats.append(part)
    return beats


def normalize_emotion_key(emotion: str, text: str = "") -> str:
    blob = f"{emotion or ''} {text or ''}"
    for key, kws in EMOTION_KEYS:
        if any(k in blob for k in kws):
            return key
    if any(k in blob for k in ("调皮", "兴奋", "开心", "高兴", "得意", "笑", "欢快", "淘气")):
        return "happy"
    return "neutral"


def infer_intensity(emotion: str, text: str = "") -> float:
    s = f"{emotion or ''} {text or ''}"
    val = 0.5
    if any(k in s for k in ("吼", "怒", "骂", "急", "大喊", "兴奋", "惊", "疯", "嚷")):
        val += 0.25
    if any(k in s for k in ("轻", "小声", "低声", "温柔", "慢", "回忆", "克制", "哽咽", "叹气")):
        val -= 0.2
    if s.count("！") + s.count("!") >= 2:
        val += 0.12
    if "……" in s or "…" in s:
        val -= 0.08
    return round(max(0.15, min(1.0, val)), 2)


def infer_emotion_from_text(text: str, default: str = "neutral") -> str:
    s = str(text or "")
    if any(k in s for k in ("还知道回来", "我看你", "别跑", "站住", "说了多少", "别喊")):
        return "责备"
    if s.count("！") + s.count("!") >= 2 or "走！" in s or "冲" in s:
        return "兴奋"
    if any(k in s for k in ("？", "?", "书呢", "讲啥", "干啥", "咋")):
        return "疑问"
    if "……" in s or "…" in s:
        return "低沉"
    return default


def _coerce_bool(v: Any) -> bool | None:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        if v.strip().lower() in {"true", "1", "yes", "y"}:
            return True
        if v.strip().lower() in {"false", "0", "no", "n"}:
            return False
    return None


def _resolve_speaker(shot: dict[str, Any], cast: list[str]) -> str | None:
    for key in ("speaker", "lipsync_target", "voice_character", "dialogue_speaker"):
        v = shot.get(key)
        if isinstance(v, str) and v.strip() and not any(k in v for k in ("旁白", "narrator", "画外音")):
            return v.strip()
    sp = shot.get("speakers")
    if isinstance(sp, str) and sp.strip():
        return sp.strip()
    if isinstance(sp, list) and sp:
        return str(sp[0]).strip()
    # 台词前缀：二胖：...
    dlg = str(shot.get("dialogue") or "")
    m = _SPEAKER_PREFIX.match(dlg)
    if m:
        prefix = m.group(1).strip()
        if not prefix or prefix in cast or any(prefix in c or c in prefix for c in cast):
            if prefix in {"旁白", "画外音"}:
                return None
            return prefix
    if cast:
        return cast[0]
    return None


def split_embedded_speaker(shot: dict[str, Any]) -> tuple[str | None, str]:
    """把 '二胖：今天去河边不？' 拆成 speaker='二胖', text='今天去河边不？'。"""
    dlg = str(shot.get("dialogue") or "").strip()
    if not dlg:
        return None, ""
    m = _SPEAKER_PREFIX.match(dlg)
    if not m:
        return None, dlg
    prefix = m.group(1).strip()
    rest = m.group(2).strip()
    cast = [str(c) for c in (shot.get("cast") or []) if str(c).strip()]
    known = set(cast)
    for key in ("speaker", "lipsync_target", "voice_character"):
        v = shot.get(key)
        if isinstance(v, str) and v.strip():
            known.add(v.strip())
    if prefix in {"旁白", "画外音"}:
        return "旁白", rest
    if prefix in known or any(prefix in c or c in prefix for c in known):
        # 找到项目里真实角色名优先
        for c in known:
            if prefix == c or prefix in c or c in prefix:
                return c, rest
        return prefix, rest
    return None, dlg


def annotate_shot_voice(
    shot: dict[str, Any],
    *,
    voice_entry: dict[str, Any] | None = None,
    scene_emotion: str = "",
) -> dict[str, Any]:
    """就地标注单个分镜的配音字段，返回同一个 shot。"""
    if not isinstance(shot, dict):
        return shot
    cast = [str(c) for c in (shot.get("cast") or []) if str(c).strip()]
    ptype = str(shot.get("performance_type") or "")
    raw_mode = str(shot.get("dialogue_mode") or "").strip().lower()
    if raw_mode == "on_screen":
        raw_mode = "onscreen_dialogue"
    dialogue = str(shot.get("dialogue") or "").strip()
    existing_vo = str(shot.get("voiceover_text") or "").strip()
    # 1) 拆出台词前缀里的 speaker
    prefix_spk, clean_dialogue = split_embedded_speaker(shot)
    if clean_dialogue and clean_dialogue != dialogue:
        # 拆掉「二胖：」前缀，避免 TTS 把角色名念出来；原文保留在 dialogue_raw
        shot["dialogue_raw"] = dialogue
        shot["dialogue"] = clean_dialogue
        shot["dialogue_clean"] = clean_dialogue
        if prefix_spk and not str(shot.get("speaker") or "").strip():
            shot["speaker"] = prefix_spk
    dialogue = str(shot.get("dialogue") or "").strip()
    # 2) 判断旁白 / 画外音
    is_narr = bool(
        raw_mode in {"offscreen_voiceover", "narration", "voiceover", "旁白", "画外音"}
        or str(shot.get("is_narration") or "").strip().lower() in {"true", "1", "yes"}
        or str(shot.get("speaker") or "").strip() in {"旁白", "narrator", "画外音"}
    )
    # 只有画外音文本、没有同屏台词/口型时，也是旁白
    if existing_vo and not dialogue:
        is_narr = True
    if is_narr:
        # 旁白文本：优先 voiceover_text，其次 dialogue
        nar_text = existing_vo or clean_dialogue or dialogue
        shot["voiceover_text"] = nar_text
        shot["dialogue_mode"] = "offscreen_voiceover"
        shot["needs_lipsync"] = False
        shot["pin"] = False
        shot["lipsync_target"] = None
        shot["is_narration"] = True
        shot["audio_policy"] = "discard_h3_mux_fitted_voiceover"
        # 画外音不分配同屏说话人给口型，但保留 cast 画面人物
        shot["speakers"] = []
        shot["listeners"] = []
        shot["voice_character"] = "旁白"
        if "voice_id" in shot and not str(shot.get("voice_id") or "").startswith("vl_"):
            shot.pop("voice_id", None)
    else:
        has_dialogue = bool(dialogue)
        lipsync = _coerce_bool(shot.get("needs_lipsync"))
        if has_dialogue and lipsync is not False:
            shot["dialogue_mode"] = "onscreen_dialogue"
            shot["needs_lipsync"] = True
            shot["pin"] = True
            shot["is_narration"] = False
            shot["audio_policy"] = "pinned_fitted"
            spk = _resolve_speaker(shot, cast) or prefix_spk or (cast[0] if cast else None)
            if spk:
                shot["speaker"] = spk
                shot["lipsync_target"] = spk
                if spk not in cast:
                    cast.append(spk)
                    shot["cast"] = cast
                if not shot.get("speakers"):
                    shot["speakers"] = [spk]
            else:
                shot["dialogue_mode"] = "offscreen_voiceover"
                shot["needs_lipsync"] = False
                shot["pin"] = False
                shot["audio_policy"] = "discard_h3_mux_fitted_voiceover"
                shot["voiceover_text"] = dialogue
        elif existing_vo:
            shot["dialogue_mode"] = "offscreen_voiceover"
            shot["needs_lipsync"] = False
            shot["pin"] = False
            shot["lipsync_target"] = None
            shot["is_narration"] = True
            shot["audio_policy"] = "discard_h3_mux_fitted_voiceover"
        else:
            shot["dialogue_mode"] = "none"
            shot["needs_lipsync"] = False
            shot["pin"] = False
            shot["lipsync_target"] = None
            shot["is_narration"] = False
            if not shot.get("audio_policy"):
                shot["audio_policy"] = "discard_h3_mux_silence"
    # 3) 情绪 / 强度 / 语速 / 停顿
    text_for_emo = str(shot.get("voiceover_text") if shot.get("is_narration") else dialogue) or ""
    emo = str(shot.get("emotion") or "").strip()
    if not emo or emo in {"neutral", "自然"}:
        emo = infer_emotion_from_text(text_for_emo, default=scene_emotion or "自然")
    shot["emotion"] = emo
    shot["emotion_key"] = normalize_emotion_key(emo, text_for_emo)
    if shot.get("intensity") is None:
        shot["intensity"] = infer_intensity(emo, text_for_emo)
    entry = voice_entry or {}
    base_rate = float(entry.get("rate") or 1.0) if entry else 1.0
    import os

    emo_scale = max(0.88, min(1.12, base_rate))
    if entry:
        # 角色已锁定到 Voice Bible：以预设为准刷新，避免旧默认值（240ms / 1.0）覆盖角色停顿
        shot["rate"] = round(emo_scale, 3)
        shot["pause_ms"] = int(entry.get("pause_ms") or 240)
        vid = str(entry.get("voice_id") or "").strip()
        if vid:
            shot["voice_id"] = vid
            shot["tts_voice"] = vid
    else:
        shot.setdefault("rate", round(emo_scale, 3))
        shot.setdefault("pause_ms", int(entry.get("pause_ms") or 240) if entry else 240)
    max_chars = 18 if not shot.get("is_narration") else 22
    txt = str(shot.get("voiceover_text") if shot.get("is_narration") else clean_dialogue or dialogue)
    beats = split_dialogue_beats(txt, max_chars=max_chars)
    if shot.get("is_narration"):
        shot["narration_beats"] = beats
    else:
        shot["dialogue_beats"] = beats
    return shot


def annotate_episode_voice(
    proj: dict[str, Any],
    ep: int | None = None,
    *,
    include_clips: bool = True,
) -> dict[str, int]:
    """批量标注逐场剧本与切片：返回 {shots, clips, narration, onscreen}。"""
    from app.video.voice_bible import get_voice_entry

    stats = {"shots": 0, "clips": 0, "narration": 0, "onscreen": 0}
    vb = proj.get("voice_bible") or {}
    # 1) episode_scripts
    for sc_ep in proj.get("episode_scripts") or []:
        if not isinstance(sc_ep, dict):
            continue
        if ep is not None and int(sc_ep.get("episode") or 0) != int(ep):
            continue
        for sc in sc_ep.get("scenes") or []:
            if not isinstance(sc, dict):
                continue
            scene_emo = str(sc.get("emotion") or "")
            for sh in sc.get("shots") or []:
                if not isinstance(sh, dict):
                    continue
                spk = str(sh.get("speaker") or sh.get("lipsync_target") or "")
                entry = get_voice_entry(vb, spk) if spk else None
                annotate_shot_voice(sh, voice_entry=entry, scene_emotion=scene_emo)
                stats["shots"] += 1
                if sh.get("dialogue_mode") == "offscreen_voiceover":
                    stats["narration"] += 1
                elif sh.get("dialogue_mode") == "onscreen_dialogue":
                    stats["onscreen"] += 1
    if not include_clips:
        return stats
    # 2) episodes[].clips
    for ep_obj in proj.get("episodes") or []:
        if not isinstance(ep_obj, dict):
            continue
        if ep is not None and int(ep_obj.get("index") or 0) != int(ep):
            continue
        for cl in ep_obj.get("clips") or []:
            if not isinstance(cl, dict):
                continue
            sh = cl.get("shot") if isinstance(cl.get("shot"), dict) else cl
            spk = str(sh.get("speaker") or sh.get("lipsync_target") or "")
            entry = get_voice_entry(vb, spk) if spk else None
            annotate_shot_voice(sh, voice_entry=entry)
            # 镜像到 clip 顶层（有些旧代码直接读 clip）
            for k in ("dialogue_mode", "needs_lipsync", "pin", "speaker", "emotion", "emotion_key", "intensity", "rate", "pause_ms", "dialogue_beats", "narration_beats", "voiceover_text", "is_narration"):
                if k in sh:
                    cl[k] = sh[k]
            stats["clips"] += 1
            if sh.get("dialogue_mode") == "offscreen_voiceover":
                stats["narration"] += 1
            elif sh.get("dialogue_mode") == "onscreen_dialogue":
                stats["onscreen"] += 1
    return stats

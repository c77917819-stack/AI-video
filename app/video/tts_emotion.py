"""TTS 情感参数：把分镜的 emotion 字段翻成 edge-tts 的 rate / pitch / 停顿。

为什么要做这件事
----------------
edge-tts 的默认输出是「新闻播报腔」：语速恒定、音调平、标点处停得一模一样。
同一句话用同一个声线念「这数据……不正常」和「系统正在崩溃」，听起来完全一样，
观众第一耳朵就知道是机器念的。

TTS 本身支持 `rate`（语速）、`pitch`（音调）、`volume`（音量）三个参数，但
edge-tts 的 `Communicate` 只把它当作整个请求的全局设定——所以关键是**按台词情绪
选一组数字**，而不是所有台词都用默认值。

停顿则要更细：edge-tts 会把文本整体转义进 SSML，无法直接插入 `<break>`。
这里的做法是按停顿标记（「……」「——」）把台词切成若干段，每段单独合成，
再在段之间插入 SSML 等价的静音（`<break time='300ms'/>`）后拼接。效果一样，
但不必依赖 edge-tts 内部实现，也不会被它的转义规则吃掉标签。

情绪取值复用 `liveness.detect_emotion`，和首帧/视频提示词共用同一套判定，
避免「画面很愤怒、声音很平静」这种割裂。
"""

from __future__ import annotations

import re

# 情绪 → 韵律参数。数字都是实测调出来的：
#   * 焦虑/紧张：略快 + 音调略高，像压着嗓子急着说话
#   * 愤怒：更快 + 音调更高 + 音量更大，句间停顿短（气流不断）
#   * 恐惧：最快 + 音调最高，停顿拉长（喘息感）
#   * 悲伤/疲惫：明显放慢 + 音调压低 + 音量减小，停顿最长
#   * 决绝：放慢一点但音量加大，停顿短（一字一顿）
# rate/pitch/volume 都是 edge-tts 接受的带符号百分比 / Hz 字符串。
PROSODY: dict[str, dict] = {
    "excited": {"rate": "+10%", "pitch": "+5Hz", "volume": "+6%", "break_ms": 200},
    "hopeful": {"rate": "+2%", "pitch": "+3Hz", "volume": "+0%", "break_ms": 250},
    "happy": {"rate": "+4%", "pitch": "+3Hz", "volume": "+2%", "break_ms": 230},
    "laugh": {"rate": "+6%", "pitch": "+5Hz", "volume": "+5%", "break_ms": 200},
    "mock": {"rate": "+5%", "pitch": "+4Hz", "volume": "+2%", "break_ms": 210},
    "playful": {"rate": "+6%", "pitch": "+4Hz", "volume": "+3%", "break_ms": 220},
    "warm": {"rate": "-6%", "pitch": "+1Hz", "volume": "-2%", "break_ms": 300},
    "anxious": {"rate": "+8%", "pitch": "+2Hz", "volume": "+0%", "break_ms": 260},
    "angry": {"rate": "+12%", "pitch": "+4Hz", "volume": "+8%", "break_ms": 200},
    "fear": {"rate": "+10%", "pitch": "+6Hz", "volume": "+2%", "break_ms": 300},
    "shocked": {"rate": "+5%", "pitch": "+8Hz", "volume": "+4%", "break_ms": 340},
    "grieving": {"rate": "-12%", "pitch": "-4Hz", "volume": "-4%", "break_ms": 360},
    "determined": {"rate": "-4%", "pitch": "-2Hz", "volume": "+4%", "break_ms": 220},
    "vulnerable": {"rate": "-10%", "pitch": "+1Hz", "volume": "-6%", "break_ms": 320},
    "suspicious": {"rate": "-6%", "pitch": "-3Hz", "volume": "+0%", "break_ms": 300},
    "worried": {"rate": "+2%", "pitch": "+1Hz", "volume": "+0%", "break_ms": 280},
    "exhausted": {"rate": "-15%", "pitch": "-5Hz", "volume": "-10%", "break_ms": 380},
    "resigned": {"rate": "-8%", "pitch": "-2Hz", "volume": "-6%", "break_ms": 340},
    "composed": {"rate": "-2%", "pitch": "+0Hz", "volume": "+0%", "break_ms": 240},
    "neutral": {"rate": "+0%", "pitch": "+0Hz", "volume": "+0%", "break_ms": 260},
}

# 中文情绪词 → PROSODY key。detect_emotion 主要面向画面表情，覆盖不到「兴奋/欢闹/温情/
# 调皮/满足」这类剧本里最常见的旁白情绪；这里按词兜底，确保不同场景拿到不同起伏参数。
_EMOTION_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("excited", ("兴奋", "激动", "欢呼", "欢闹", "欢快", "雀跃", "迫不及待", "热闹", "自嗨")),
    ("laugh", ("哈哈大笑", "大笑", "欢笑", "哄笑", "笑出声", "捧腹", "笑弯了腰")),
    ("mock", ("嘲笑", "讥笑", "取笑", "打趣", "戏谑", "讽刺", "幸灾乐祸", "坏笑", "调侃", "挤兑", "冷笑", "嫌弃", "挪揄")),
    ("hopeful", ("期待", "憧憬", "盼望", "向往", "希望", "好奇")),
    ("playful", ("调皮", "淘气", "狡黠", "机灵", "得意", "耍赖", "使坏", "逗趣", "俏皮")),
    ("warm", ("温情", "温柔", "慈爱", "关心", "心疼", "怀念", "回忆", "亲切", "暖心")),
    ("happy", ("轻松自然", "轻松", "愉快", "开心", "高兴", "满足", "愉悦", "自然", "舒展", "自豪")),
    ("fear", ("恐惧", "害怕", "惊慌", "慌张", "吓", "惊恐")),
    ("fearful", ("恐惧", "害怕", "惊慌", "慌张", "吓", "惊恐")),
    ("worried", ("担心", "担忧", "不安", "关切", "忧虑", "犹豫")),
    ("angry", ("愤怒", "生气", "恼怒", "怒", "责备", "训", "吼", "凶", "责骂")),
    ("grieving", ("悲伤", "难过", "伤心", "哭", "失落", "心酸", "悲痛")),
    ("resigned", ("无奈", "叹气", "自嘲", "认命", "惆怅", "感慨", "苦笑")),
    ("exhausted", ("疲惫", "累", "有气无力", "沧桑", "虚弱", "乏力")),
    ("determined", ("坚定", "认真", "果断", "严肃", "倔强", "嘴硬", "硬气", "自信", "警告")),
    ("anxious", ("紧张", "着急", "焦急", "焦虑", "急切", "急", "慌乱", "心虚", "急躁")),
    ("vulnerable", ("委屈", "脆弱", "无助", "哽咽")),
    ("suspicious", ("怀疑", "警惕", "戒备", "打量", "试探", "狐疑")),
    ("shocked", ("震惊", "惊讶", "惊愕", "错愕", "意外")),
    ("composed", ("平静", "克制", "低沉", "冷静", "温和", "沉稳", "沉稳", "淡定")),
)

_KEY_ALIASES: dict[str, str] = {
    "fearful": "fear",
    "excited": "excited",
    "happiness": "happy",
    "tender": "warm",
    "grief": "grieving",
}


def _match_alias(emotion: str, dialogue: str = "") -> str:
    blob = f"{emotion or ''} {dialogue or ''}"
    for key, words in _EMOTION_ALIASES:
        if any(w in blob for w in words):
            return _KEY_ALIASES.get(key, key)
    return ""


def _normalize_key(key: str) -> str:
    k = str(key or "").strip().lower()
    k = _KEY_ALIASES.get(k, k)
    return k if k in PROSODY else ""

# 停顿标记 → 基准毫秒。乘以情绪给的 break_ms/260 做缩放：
# 悲伤的人停得更久，愤怒的人几乎不停。
_PAUSE_MARK = re.compile(r"(……|…|——|—|\.\.\.|、、)")

# 单条台词最多切几段：段数太多会放大 edge-tts 偶发 1007 的概率
MAX_SEGMENTS = 12

_BASE_BREAK = {"……": 320, "…": 240, "——": 200, "—": 180, "...": 300, "、、": 200}


def prosody_for(emotion: str = "", *, dialogue: str = "", emotion_key: str = "") -> dict:
    """情绪文本 → 韵律参数。判不出来用中性。

    优先级：显式英文 emotion_key > 中文情绪/台词命中 _EMOTION_ALIASES > liveness.detect_emotion
    > neutral。这样剧本里「兴奋/欢闹/温情/调皮/关心」等场景词也能拿到各自不同的起伏，
    不会全部塌成同一个 neutral。
    """
    from app.video.liveness import detect_emotion

    key = _normalize_key(emotion_key) or _normalize_key(emotion)
    intense = False
    if not key:
        raw_emo = str(emotion or "").strip()
        key = _match_alias(raw_emo, dialogue)
        if not key:
            emo = detect_emotion(raw_emo, dialogue)
            key = _normalize_key(emo.get("key") or "") or "neutral"
            intense = bool(emo.get("intense"))
    if key in PROSODY:
        p = dict(PROSODY[key])
        p["emotion"] = key
        p["intense"] = intense
        return p
    p = dict(PROSODY["neutral"])
    p["emotion"] = "neutral"
    p["intense"] = intense
    return p


def segment_text(text: str, *, break_ms: int = 260) -> list[dict]:
    """按停顿标记切片，返回 ``[{"text": ..., "break_ms": 断后停顿}, ...]``。

    最后一段的 ``break_ms`` 恒为 0（句尾不需要补静音）。
    """
    s = str(text or "")
    parts: list[dict] = []
    buf = ""
    pos = 0
    for match in _PAUSE_MARK.finditer(s):
        # 用 pos 游标取「本次停顿之前、上次停顿之后」的一段。
        # 早期写法直接切 s[start:] 又切 s[end:]，会把前半段重复拼进来。
        buf += s[pos: match.start()]
        pos = match.end()
        seg = buf.strip(" 　")
        if seg:
            base = _BASE_BREAK.get(match.group(1), 240)
            # 情绪缩放在 0.6~1.6 之间，避免把停顿拉成尴尬的空白
            scale = max(0.6, min(1.6, break_ms / 260.0))
            parts.append({"text": seg, "break_ms": int(base * scale)})
        buf = ""
    buf += s[pos:]
    tail = buf.strip(" 　")
    if tail:
        parts.append({"text": tail, "break_ms": 0})
    if not parts:
        return [{"text": s.strip() or "……", "break_ms": 0}]
    if len(parts) > MAX_SEGMENTS:
        merged = parts[: MAX_SEGMENTS - 1]
        rest = "，".join(p["text"] for p in parts[MAX_SEGMENTS - 1:])
        merged.append({"text": rest, "break_ms": 0})
        return merged
    parts[-1]["break_ms"] = 0
    return parts


def ssml_break(ms: int) -> str:
    """`<break>` 的等价写法说明（实际用静音拼接实现，仅用于日志/审计）。"""
    return f"<break time='{int(ms)}ms'/>"


def describe(prosody: dict, segments: list[dict] | None = None) -> dict:
    """压成可写进 tts_meta 的短摘要。"""
    out = {
        "emotion": prosody.get("emotion"),
        "rate": prosody.get("rate"),
        "pitch": prosody.get("pitch"),
        "volume": prosody.get("volume"),
    }
    if segments is not None:
        out["segments"] = len(segments)
        out["breaks_ms"] = [s.get("break_ms") for s in segments]
    return out

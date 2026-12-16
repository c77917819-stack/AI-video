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

# 停顿标记 → 基准毫秒。乘以情绪给的 break_ms/260 做缩放：
# 悲伤的人停得更久，愤怒的人几乎不停。
_PAUSE_MARK = re.compile(r"(……|…|——|—|\.\.\.|、、)")

# 单条台词最多切几段：段数太多会放大 edge-tts 偶发 1007 的概率
MAX_SEGMENTS = 12

_BASE_BREAK = {"……": 320, "…": 240, "——": 200, "—": 180, "...": 300, "、、": 200}


def prosody_for(emotion: str = "", *, dialogue: str = "") -> dict:
    """情绪文本 → 韵律参数。判不出来用中性。"""
    from app.video.liveness import detect_emotion

    emo = detect_emotion(emotion, dialogue)
    key = emo["key"] if emo["key"] in PROSODY else "neutral"
    p = dict(PROSODY[key])
    p["emotion"] = key
    p["intense"] = bool(emo.get("intense"))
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

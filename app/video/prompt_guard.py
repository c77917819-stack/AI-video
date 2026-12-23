"""生图/首帧 Prompt 卫生与强制负面词。

解决的问题（实测）：
1. 提示词里混入数字、百分比、倒计时、红字预警、进度条、代码/日志等 UI 文本
   → Flux 会去「画字」，产出蓝色数字 UI 乱码。
2. 这些数字/界面后期用字幕或合成叠加，不应写进生图 Prompt。

约定：
- 正片英文画面描述（action_desc_en / 分镜 Prompt）必须是纯视觉描述：
  谁 + 在哪 + 穿什么 + 动作姿态 + 环境 + 光影 + 景别；不写文字/数字/界面。
- 负面词强制包含双脸/叠脸/鬼影/文字/数字/UI/水印等词。
  Flux.1-schnell（guidance=0）没有独立 negative 输入，因此以
  ``Avoid: ...`` 形式追加在正向 Prompt 末尾；SDXL 走真正的 negative_prompt。
"""

from __future__ import annotations

import re
from typing import Any

# 用户明确要求强制加入的负面词（顺序保持稳定，方便测试/审阅）
FORCED_NEGATIVE_TERMS: tuple[str, ...] = (
    "duplicate face",
    "second face",
    "face inside face",
    "double exposure",
    "pasted face",
    "ghosting",
    "text",
    "numbers",
    "digital clock",
    "UI overlay",
    "watermark",
)

# 额外拦截项（乱码/字幕/多脸克隆）
FORCED_NEGATIVE_EXTRA: tuple[str, ...] = (
    "garbled text",
    "subtitles",
    "captions",
    "extra face",
    "cloned face",
    "split face",
    "multiple faces",
    "close-up face pasted on scene",
)

FORCED_NEGATIVE_PROMPT = ", ".join(FORCED_NEGATIVE_TERMS + FORCED_NEGATIVE_EXTRA)

# 命中任一条的逗号分句会被移除（纯视觉描述保留）
_UI_TEXT_TERMS = re.compile(
    r"(?i)\b("
    r"text|texts|subtitle|subtitles|caption|captions|typography|lettering|"
    r"numbers?|numerals?|digits?|percentage|percentages?|percent|"
    r"ui|u\.i\.|interface|hud|overlay|watermark|"
    r"timer|countdown|clock|digital clock|stopwatch|"
    r"progress bar|loading bar|progress indicator|status bar|"
    r"dialog box|popup|tooltip|notification|warning message|warning text|warning screen|"
    r"error message|error text|alert text|alert message|"
    r"log entries?|log lines?|logs?|code comments?|scrolling code|source code|"
    r"data streams?|streams? of data|garbled|glyphs?|ticker|label|signage|"
    r"binary|matrix code|operating system|window frame|menu bar|button panel|"
    r"floating panel|ui panel|ui card"
    r")\b"
)

_ASPECT_RE = re.compile(r"\b(?:16:9|9:16|21:9|16:10|4:3|3:2|5:4|1:1|2\.39:1)\b")
_TIME_RE = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")
_PERCENT_RE = re.compile(r"\b\d+(?:\.\d+)?\s*%")
# 纯数字：放过焦距/尺寸单位（35mm、24mm、1.5m、24fps 等真正的摄影参数）
_NUMBER_RE = re.compile(
    # 画幅比例（16:9 / 9:16 / 4:3 等）不是「画面里的数字 UI」，数字两侧都放过；
    # 角度（转身45° / 45 degrees）是动作描述，不是数字 UI，也放过。
    r"(?<![:\w.])\d+(?:\.\d+)?(?![\w.]|:\d|\s*(?:mm|px|fps|hz|kg|ms\b))"
    r"(?!\s*(?:cm|m|k|w|g|s|°|度|deg(?:rees?)?))"
)

_QUOTED_RE = re.compile(
    r"('(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"|“(?:[^”])*”|‘(?:[^’])*’|「[^」]*」|『[^』]*』)"
)

_CJK_UI_RE = re.compile(
    r"(?:警告|预警|倒计时|进度条|百分比|数字|文字|字幕|界面|弹窗|日志|代码|数据流"
    r"|时钟|计时器|全息屏|全息界面|全息投影|会议通知|屏幕显示|显示着|显示“|显示\")"
)

# 场景空镜专用：摄影器材/镜头参数词会把 SDXL/Flux 带偏，直接在画面里画出
# 摄影机、三脚架、片场灯具、胶片机等（实测「卷子与纸飞机」「流水线」「上山找西瓜」）。
# 注意 SDXL-Turbo（guidance=0）与 Flux-schnell 都没有真正的 negative 生效，
# 所以不能靠负面词兜底，必须从正向 Prompt 里删掉这些触发词。
_SCENE_CAMERA_RE = re.compile(
    r"(?i)(?:"
    r"shot\s+on\s+[^,;.]+"
    r"|\b\d{1,3}\s*mm\s+(?:anamorphic\s+|wide\s+|portrait\s+|dslr\s+|prime\s+|cinema\s+)?lens\b"
    r"|\b(?:anamorphic|dslr|cinema|prime|camera|portrait|wide-angle)\s+lens\b"
    r"|\blive-action\s+(?:film|production|cinematic)\s+still\b"
    r"|\b(?:film|production|cinematic|movie)\s+still\b"
    r"|\b(?:film|movie|video|digital|dslr|35mm|anamorphic)\s+camera\b"
    r"|\bwide\s+angle\b"
    r"|\bcameras?\b|\bcamcorders?\b|\btripods?\b|\bmonopods?\b|\bgimbals?\b"
    r"|\bclapperboards?\b|\bboom\s+mic\b|\bmic\s+boom\b|\bfilm\s+crew\b"
    r"|\bcamera\s+equipment\b|\bstudio\s+lights?\b|\blight\s+stands?\b"
    r"|\btelephoto\b|\bfilm\s+equipment\b|\bproduction\s+equipment\b"
    r")"
)


def sanitize_scene_camera_terms(prompt: str) -> str:
    """删除场景空镜 Prompt 里的摄影器材/镜头参数触发词，防止画面里出现摄影机/三脚架。"""
    t = str(prompt or "")
    if not t:
        return ""
    t = _SCENE_CAMERA_RE.sub(" ", t)
    t = re.sub(r"\s*,\s*,+", ", ", t)
    t = re.sub(r"(?:,\s*){2,}", ", ", t)
    t = re.sub(r"\s{2,}", " ", t)
    return t.strip(" ,;.")

_CLAUSE_SPLIT_RE = re.compile(
    r"(?<=[.;!?。！？])\s*|(?<=,)\s+|(?<=，)\s*|(?<=；)\s*"
)


# 年龄/年代/数量是画面描述，不是「屏幕上的数字 UI」：
# 之前未屏蔽会把 "A 68-year-old Chinese rural grandmother" 整句当数字杂项删掉，
# 导致定妆图丢失年龄→奶奶像年轻女性、少年像成年人、童年五官偏大。
_AGE_YEAR_RE = re.compile(
    r"(?i)\b(?:"
    r"\d{1,2}\s*[- ]?\s*years?\s*[- ]?\s*old"
    r"|\d{1,2}\s*(?:yo|y\.o\.)"
    r"|(?:aged?|age)\s*\d{1,2}"
    r"|(?:in\s+(?:his|her|their)\s+)?(?:early\s+|mid\s+|late\s+)?(?:tens|twenties|thirties|forties|fifties|sixties|seventies|eighties|nineties)\b"
    r"|(?:1[89]|20)\d{2}s?\b"
    r"|\d{1,3}\s*(?:years?|yrs?|months?)\s*(?:old)?\b"
    r")\s*"
)


def _clause_is_dirty(clause: str) -> bool:
    if not clause.strip():
        return False
    # 画幅比例不是画面里的数字 UI，检查前先屏蔽掉
    probe = _ASPECT_RE.sub(" ratio ", clause)
    # 年龄/年代不是数字 UI，先屏蔽，避免整句被删（定妆年龄锚点必需）
    probe = _AGE_YEAR_RE.sub(" agepoint ", probe)
    if _TIME_RE.search(probe) or _PERCENT_RE.search(probe):
        return True
    if _NUMBER_RE.search(probe):
        return True
    if _UI_TEXT_TERMS.search(probe):
        return True
    if _CJK_UI_RE.search(probe):
        return True
    return False


def sanitize_visual_prompt(prompt: str) -> str:
    """过滤数字/百分比/时间/中文 UI/预警界面等文字概念，只保留纯视觉描述。

    做法：先删引号内文本，再按逗号/分号/句号切分句，移除命中 UI/数字/时间/预警
    的分句，最后清理多余标点。原始 prompt 中没有这些概念时结果基本不变。
    """
    raw = str(prompt or "").strip()
    if not raw:
        return ""
    # 引号里几乎都是「屏幕/UI 上的字」：直接删掉引号内容
    cleaned = _QUOTED_RE.sub("", raw)
    _display_ui_re = re.compile(
        r"(?i)\b(?:displaying|showing|reading|with)\s+(?:a\s+|an\s+|the\s+)?"
        r"(?:red|blue|green|white|yellow|orange|glowing|flashing|bright|neon|cold)?\s*"
        r"(?:warning|error|alert|digital|holographic|virtual|translucent)?\s*"
        r"(?:text|numbers?|digits?|ui|hud|interface|overlay|timer|countdown|clock|"
        r"progress bar|loading bar|notification|dialog|popup|code|logs?)\b"
    )
    clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(cleaned) if c.strip()]
    kept: list[str] = []
    _ui_tail_re = re.compile(r"(?i)\b(?:displaying|showing|reading)\b")
    for c in clauses:
        if _clause_is_dirty(c):
            # 「a man sits at a desk showing a countdown timer 02:47:23」只删 UI 尾巴，
            # 保留前半句纯视觉主体，避免整句画面信息一起丢掉。
            m_tail = _ui_tail_re.search(c)
            if m_tail:
                head = c[: m_tail.start()].strip(" ,;:-")
                if head and not _clause_is_dirty(head):
                    kept.append(head)
                    continue
            # 退一步：只剪掉明确的 UI 短语，剪完若干净则保留剩余视觉部分
            c2 = _display_ui_re.sub("", c)
            c2 = re.sub(r"\s+([,.;:!?])", r"\1", c2).strip(" ,;:-")
            if c2 and not _clause_is_dirty(c2):
                kept.append(c2)
            continue
        kept.append(c)
    out = " ".join(kept)
    # 若整句全被过滤（极端情况），退回「只删数字/引号」的最保守版本，保证首帧仍有画面
    if not out.strip():
        fallback = _QUOTED_RE.sub("", raw)
        fallback = _TIME_RE.sub("", fallback)
        fallback = _PERCENT_RE.sub("", fallback)
        fallback = _NUMBER_RE.sub("", fallback)
        fallback = _UI_TEXT_TERMS.sub("", fallback)
        fallback = _CJK_UI_RE.sub("", fallback)
        fallback = re.sub(r"(?:显示|悬浮在|的)\s*$", "", fallback.strip())
        out = re.sub(r"\s{2,}", " ", fallback)
    # 清理「showing a」这类被剪掉宾语后的悬空尾巴
    out = re.sub(
        r"(?i)\b(?:displaying|showing|reading|with)\s+(?:a\s+|an\s+|the\s+)?\s*$",
        "",
        out.strip(),
    )
    # 清理空逗号/空括号/重复标点
    out = re.sub(r"\s*,\s*(?:,\s*)+", ", ", out)
    out = re.sub(r"\s+([,.;:!?])", r"\1", out)
    out = re.sub(r"([,;:])\s*([.;!?])", r"\2", out)
    out = re.sub(r"([,;])\s+([,;])", r"\2", out)
    out = re.sub(r"\s{2,}", " ", out).strip(" ,;:-|")
    # 去掉首尾孤立标点（含“desk:.”这类残留）
    out = re.sub(r"^[,.;:\s]+", "", out)
    out = re.sub(r"[,;:\s]+$", "", out)
    return out


def compose_negative_guard(negative: str = "") -> str:
    """把强制负面词合并进已有负面词（去重保序）。"""
    bits: list[str] = []
    seen: set[str] = set()

    def push(text: str) -> None:
        for part in re.split(r"[,;\n]", str(text or "")):
            p = part.strip()
            if not p:
                continue
            key = p.lower()
            if key in seen:
                continue
            seen.add(key)
            bits.append(p)

    push(FORCED_NEGATIVE_PROMPT)
    push(negative)
    return ", ".join(bits)


def flux_avoid_suffix() -> str:
    """Flux.1-schnell 无独立 negative，用 avoid 尾巴承载强制负面词。"""
    return "Avoid: " + FORCED_NEGATIVE_PROMPT + "."


# 景别 → 构图英文约束（中景必须是 medium shot / upper body，避免被参考脸拉成满脸特写）
_MEDIUM_CUE = (
    "medium shot, upper body framing, subject visible from waist up, "
    "face occupies a small portion of the frame, environment clearly visible, "
    "not a close-up portrait"
)
# 中全景：膝上入画（和 H3 走位镜头的 15–25% 脸高/膝上中全景保持一致），
# 绝不能再落到 wide establishing / small figure（之前 "全景" 子串误命中 "中全景" 导致人物被画小、背景乱编）。
_MEDIUM_FULL_CUE = (
    "medium full shot, knees-up framing, subject visible from knees up, "
    "subject centered and clearly visible, face clearly readable, "
    "environment visible behind the subject, not a close-up portrait"
)
# 全景：全身入画，但主体仍是画面重点（不是远处的小人影）
_FULL_CUE = (
    "full body shot, entire body from head to toe in frame, subject centered and clearly visible, "
    "face clearly readable, environment visible around the character, not a close-up portrait"
)
_WIDE_CUE = (
    "wide establishing shot, full body in frame, environment dominant, small figure in the scene"
)
# 中全景必须排在「全景」之前判断（"全景" 是 "中全景" 的子串）
_MEDIUM_FULL_KEYS = ("中全景", "medium full", "medium-full", "medium_full")
_WIDE_KEYS = ("大远景", "远景", "extreme wide", "establishing", "wide shot", "wide establishing")
_FULL_KEYS = ("全景", "full shot", "full body", "full-body", "fullshot")


def shot_framing_cue(shot: dict[str, Any] | None) -> str:
    sh = shot or {}
    perf = str(sh.get("performance_type") or "").strip()
    # 小动作/多人镜头按中景写，不要被参考脸拉成满脸特写
    if perf in ("dialogue_small_action", "multi_dialogue_small_action"):
        return _MEDIUM_CUE
    raw = str(sh.get("framing") or "").strip()
    if not raw and isinstance(sh.get("camera"), str):
        raw = sh.get("camera") or ""
    low = raw.lower()
    if any(k in low for k in ("大特写", "特写", "extreme close-up", "extreme closeup")):
        return "extreme close-up, facial detail, eyes in sharp focus"
    if any(k in low for k in ("中近景", "近景", "close-up", "closeup", "portrait")):
        return "close-up, head and shoulders framing, shoulders visible, background still readable"
    if any(k in low for k in _MEDIUM_FULL_KEYS):
        return _MEDIUM_FULL_CUE
    if any(k in low for k in _WIDE_KEYS):
        return _WIDE_CUE
    if any(k in low for k in _FULL_KEYS):
        return _FULL_CUE
    # 默认按中景（也是短剧最常用景别）
    return _MEDIUM_CUE


_CLOSEUP_RE = re.compile(
    r"(?i)\b(?:extreme\s+close-?up(?:\s+face)?|face\s+close-?up|close-?up\s+face|close-?up|tight\s+portrait|macro\s+face)\b"
)


def enforce_framing_on_prompt(prompt: str, shot: dict[str, Any] | None) -> str:
    """确保构图服从分镜景别：中景/全景时删掉会把画面拉成大特写的词。"""
    cue = shot_framing_cue(shot)
    text = str(prompt or "").strip()
    sh = shot or {}
    perf = str(sh.get("performance_type") or "").strip()
    framing = str(sh.get("framing") or sh.get("camera") or "")
    low = framing.lower()
    is_close = any(k in low for k in ("特写", "近景", "中近景", "close-up", "closeup", "portrait"))
    if perf in ("dialogue_small_action", "multi_dialogue_small_action"):
        is_close = False
    if not is_close:
        text = _CLOSEUP_RE.sub("", text)
        text = re.sub(r"\s*,\s*(?:,\s*)+", ", ", text)
        text = re.sub(r"\s+([,.;:!?])", r"\1", text)
        text = re.sub(r"\s{2,}", " ", text).strip(" ,;")
    tl = text.lower()
    if "medium shot" in tl and "upper body" in tl and not is_close:
        return text
    if "medium full shot" in tl and "knees-up" in tl and not is_close:
        return text
    if "full body shot" in tl and "head to toe" in tl and not is_close:
        return text
    if not text:
        return cue
    return f"{cue}, {text}"


def sanitize_shot_prompt(shot: dict[str, Any] | None, prompt: str) -> str:
    """分镜 Prompt 统一入口：先滤 UI/数字，再按景别强制构图。"""
    return enforce_framing_on_prompt(sanitize_visual_prompt(prompt), shot)

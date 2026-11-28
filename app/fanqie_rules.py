"""番茄小说短篇/网文规范摘要，供 short_story agent、审查与导出清单共用。

来源标注：
- 「官方公告」：番茄小说网公告/帮助中心公开页（如短篇小说创作宝典、内容安全须知、作家后台说明）
- 「非官方摘要」：作者社区常见做法与公开经验，非平台合同条款，以后台最新规则为准
"""

from __future__ import annotations

# --- 字数 / 体量（官方公告 + 非官方摘要） ---
# 官方：短篇网络小说通常 1–7 万字；新媒体短篇 5–6 万字为宜；非虚构类短篇 5000–15000 字
SHORT_STORY_MIN = 5000
SHORT_STORY_SWEET_MIN = 8000
SHORT_STORY_SWEET_MAX = 15000
SHORT_STORY_MEDIA_MIN = 50000
SHORT_STORY_MEDIA_MAX = 60000
SHORT_STORY_HARD_MAX = 70000
# 非官方摘要：短故事常见签约门槛约 6000 字起，一万字左右更稳
SHORT_STORY_SIGN_FLOOR = 6000
DEFAULT_SHORT_TARGET = 10000

# 官方：非虚构类按场景分小节，每小节不宜超过 1200 字；作家后台标题 5–30 字
SECTION_MAX_CHARS = 1200
CHAPTER_SOFT_MIN = 600
CHAPTER_SOFT_MAX = 1500
TITLE_MIN = 5
TITLE_MAX = 30  # 章节标题（可含或不含「第X章」前缀时，实质标题控制在此范围）
BOOK_TITLE_SOFT_MAX = 20

# 开篇（官方）
HOOK_WITHIN_CHARS = 100

BANNED_NOISE = (
    "微信",
    "加群",
    "QQ群",
    "qq群",
    "关注公众号",
    "求票",
    "打赏",
    "本章完",
    "未完待续",
    "作者有话说",
    "求收藏",
    "求推荐",
    "加V",
    "加v",
    "http://",
    "https://",
    "www.",
)

RULES_MARKDOWN = f"""# 番茄短篇规范摘要（供本工坊写作/审查/导出）

> 标注：含番茄小说网公开公告要点；社区经验标「非官方摘要」。**以后台最新规则为准**。暂无官方开放上传 API。

## 篇幅
- **官方**：短篇网络小说通常 **1–7 万字**。
- **官方·新媒体短篇**：约 **5–6 万字**为宜；节奏极快、强冲突、多次反转。
- **官方·非虚构/轻量短篇**：约 **5000–15000 字**；按场景分节，**每小节不宜超过 {SECTION_MAX_CHARS} 字**。
- **非官方摘要**：短故事常见签约门槛约 **{SHORT_STORY_SIGN_FLOOR} 字**起；本工坊默认目标约 **{DEFAULT_SHORT_TARGET} 字**（可在书况改 `target_words`）。超过 3 万仍当「短篇」时，优先考虑拆系列单篇完结。

## 结构（官方技巧摘要）
- 人物宜少：男女主 + 主要反派即可，正面配角从简。
- 开篇 **{HOOK_WITHIN_CHARS} 字内**直入主题/亮点，少铺环境。
- **第一章**点出主要人物身份关系 + 全文主矛盾。
- 节奏紧凑，一波三折；少注水细节；心理描写服务情绪。
- 新媒体节奏参考：约 1 万字内多重压制；约 2 万字附近主高潮；后文 2–3 次大反转（适用于更长新媒体短篇）。
- **必须完结闭环**：兑现开篇矛盾，不写「未完待续/下章预告」式开放续集钩子。

## 标题与导出格式（官方后台 + 本工坊）
- 章节标题后台默认「第X章 XXXXX」，也可纯标题；**标题字数约 {TITLE_MIN}–{TITLE_MAX} 字**。
- 书名宜短、与内容相符，避免敏感词（**非官方摘要**：常见建议约 ≤{BOOK_TITLE_SOFT_MAX} 字）。
- 导出为**分章纯文本**（无 Markdown 标题语法、无外链）；按章序上传作者后台。
- 正文简体中文、分段清楚；禁止乱码、整章空白、整章重复粘贴。

## 内容安全（官方「内容安全须知」摘要）
不写/不宣扬：涉政违规、民族宗教仇恨、邪教迷信、淫秽色情、赌博吸毒、极端暴力不适、侵害未成年人、侵权隐私、谣言扰乱秩序等。
审核常见驳回：标题不符/敏感、含广告外链与无关信息、格式错误、低俗色情、未成年人负面导向、近代史恶意歪曲等。

## 付费/完结习惯（非官方摘要）
- 短篇以**完结可读**为先；签约与收益规则以后台为准。
- 常见做法：在全文约 **六成至七成**处留强悬念作阅读卡点（若平台对该作品启用付费/解锁）；卡点过早或过晚都伤转化。
- 本工坊**不自动对接**番茄付费配置，只在规划里标出建议卡点章，供作者后台手动设置。

## 本工坊强制约束
1. `format=short_story` 时按上述规范规划/写作/审查。
2. 默认按「轻量短篇 {SHORT_STORY_SWEET_MIN}–{SHORT_STORY_SWEET_MAX} 字」执行；若 `target_words`≥50000 则按新媒体短篇节奏。
3. 分章落盘：单章建议 **{CHAPTER_SOFT_MIN}–{CHAPTER_SOFT_MAX} 字**，非虚构向单章硬上限参考 **{SECTION_MAX_CHARS} 字**。
4. 审查未过（结构/安全/字数/标题/导流）不得视为可发布；导出清单与审查同一套阈值。
"""


def rules_for_prompt() -> str:
    return RULES_MARKDOWN.strip()


def chat_rules_brief() -> str:
    """对话/Ideation/Writer 常驻摘要（完整 RULES 仍给 short_story plan/draft/review）。"""
    return (
        "【番茄短篇平台要点】"
        f"默认目标约 {DEFAULT_SHORT_TARGET} 字（轻量 {SHORT_STORY_SWEET_MIN}–{SHORT_STORY_SWEET_MAX}；"
        f"新媒体约 {SHORT_STORY_MEDIA_MIN // 10000}–{SHORT_STORY_MEDIA_MAX // 10000} 万；上限约 {SHORT_STORY_HARD_MAX // 10000} 万）。"
        f"开篇 {HOOK_WITHIN_CHARS} 字内入题；第一章点明人物与主矛盾；"
        f"分章约 {CHAPTER_SOFT_MIN}–{CHAPTER_SOFT_MAX} 字/章（非虚构单章不宜超 {SECTION_MAX_CHARS}）；"
        f"标题约 {TITLE_MIN}–{TITLE_MAX} 字；必须完结闭环，禁止「未完待续」。"
        "禁区：广告外链/导流、求票求藏求打赏、色情低俗、未成年伤害、涉政违规、极端暴力不适等。"
        "对话里谈创意时按「一人一主矛盾一结局」收敛；可提示「根据对话创建短篇」。"
    )


def is_media_length(target_words: int) -> bool:
    return int(target_words or 0) >= SHORT_STORY_MEDIA_MIN


def as_int(raw, default: int = 0) -> int:
    """把可能被模型写成 list/str 的字段收成标量 int；list 取首个可解析元素。"""
    if raw is None or raw is False:
        return int(default)
    if isinstance(raw, bool):
        return int(default)
    if isinstance(raw, int):
        return int(raw)
    if isinstance(raw, float):
        return int(raw)
    if isinstance(raw, (list, tuple)):
        for item in raw:
            try:
                return as_int(item, default)
            except Exception:
                continue
        return int(default)
    if isinstance(raw, dict):
        for key in ("value", "count", "n", "target", "chapters", "words", "number"):
            if key in raw:
                try:
                    return as_int(raw.get(key), default)
                except Exception:
                    pass
        return int(default)
    text = str(raw).strip()
    if not text:
        return int(default)
    # 允许 "10章" / "约10000字"
    digits = []
    for ch in text:
        if ch.isdigit() or (ch == "-" and not digits):
            digits.append(ch)
        elif digits:
            break
    if not digits:
        return int(default)
    try:
        return int("".join(digits))
    except ValueError:
        return int(default)


def normalize_short_target(raw: int | None) -> int:
    n = as_int(raw, DEFAULT_SHORT_TARGET)
    if n < SHORT_STORY_MIN:
        n = DEFAULT_SHORT_TARGET
    if n > SHORT_STORY_HARD_MAX:
        n = SHORT_STORY_HARD_MAX
    return n


def coerce_book_target(raw, *, fallback: int | None = None) -> int:
    """全书目标字数。拒绝把「每章字数」(如 800–2000) 误当成全书目标。"""
    n = as_int(raw, 0)
    # 明显是单章体量，不当全书
    if 0 < n < SHORT_STORY_MIN:
        n = 0
    return normalize_short_target(n or fallback or DEFAULT_SHORT_TARGET)


def suggested_chapter_count(target_words: int) -> int:
    target = normalize_short_target(target_words)
    # aim ~1000 chars/chapter；短篇默认至少 4 章，禁止 1 章写完全书
    n = max(4, min(40, round(target / 1000)))
    return int(n)


def per_chapter_words(target_words: int, chapter_count: int | None = None) -> int:
    need = as_int(chapter_count, 0) or suggested_chapter_count(target_words)
    need = max(1, need)
    return max(CHAPTER_SOFT_MIN, min(CHAPTER_SOFT_MAX, normalize_short_target(target_words) // need))


def clamp_chapter_words(raw: int | None, *, short: bool = True) -> int:
    n = as_int(raw, 0)
    if n <= 0:
        n = 1000 if short else 1800
    if short:
        return max(CHAPTER_SOFT_MIN, min(CHAPTER_SOFT_MAX, n))
    return max(800, min(5000, n))


def resolve_book_scale(
    *,
    chapters: int | None = None,
    words_per_chapter: int | None = None,
    target_words: int | None = None,
    settings: dict | None = None,
    short: bool = True,
) -> dict:
    """Canonical scale: 全书字数 = 章数 × 每章字数.

    Prefer explicit chapter count + per-chapter words (meta or panel settings).
    Only fall back to target_words→suggested chapters when chapters/wpc missing.
    """
    cfg = settings if isinstance(settings, dict) else {}
    need = as_int(chapters, 0) or as_int(cfg.get("book_chapters"), 0) or as_int(
        cfg.get("target_chapters"), 0
    )
    wpc = as_int(words_per_chapter, 0) or as_int(cfg.get("words_per_chapter"), 0)
    tw = as_int(target_words, 0)

    if need >= 1 and wpc >= CHAPTER_SOFT_MIN:
        wpc = clamp_chapter_words(wpc, short=short)
        # 用户指定章数时：短篇也允许 1..5000（连载）；短篇规划下限仍由调用方决定
        if short:
            need = max(1, min(40, need))
        else:
            need = max(1, min(5000, need))
        target = need * wpc
        if short:
            target = normalize_short_target(target)
            # 若 normalize 抬/压了总字数，仍坚持「章×每章」：用章数反推每章或保留用户每章并抬总字
            # 用户参数优先：总字数严格 = 章 × 每章（仅硬顶 HARD_MAX）
            target = min(SHORT_STORY_HARD_MAX, need * wpc)
            if target < SHORT_STORY_MIN:
                # 太短则抬章数或保持每章并抬总到 MIN
                target = SHORT_STORY_MIN
                need = max(need, max(4, (target + wpc - 1) // wpc))
                target = need * wpc
        return {
            "target_words": int(target),
            "chapters": int(need),
            "words_per_chapter": int(wpc),
        }

    # 无明确章数：从全书字数反推
    target = coerce_book_target(tw if tw >= SHORT_STORY_MIN else None, fallback=DEFAULT_SHORT_TARGET)
    if need < 1:
        need = suggested_chapter_count(target)
    if short:
        need = max(4, min(40, need))
    else:
        need = max(1, min(5000, need))
    if wpc < CHAPTER_SOFT_MIN:
        wpc = per_chapter_words(target, need)
    else:
        wpc = clamp_chapter_words(wpc, short=short)
        target = min(SHORT_STORY_HARD_MAX, need * wpc)
    return {
        "target_words": int(target),
        "chapters": int(need),
        "words_per_chapter": int(wpc),
    }
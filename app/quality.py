"""Hard quality gates against repetitive outlines/titles and short chapters."""

from __future__ import annotations

import re

# Serial default chapter length (configurable via settings / novel.meta).
DEFAULT_WORDS_PER_CHAPTER = 1800
CHAPTER_LENGTH_MIN_RATIO = 0.70  # below this → review fail, no commit


def count_chars(text: str | None) -> int:
    """唯一字数口径：strip 后的字符数（中文按字、标点计入）。侧栏/审查/门禁共用。"""
    return len(str(text or "").strip())


def chapter_body_chars(chapter: dict | None) -> int:
    ch = chapter or {}
    return count_chars(ch.get("text") or ch.get("draft") or "")


def length_floor(target: int) -> int:
    """下限 = round(0.7 * target)，至少 1。"""
    t = max(1, int(target or 0))
    return max(1, int(round(t * CHAPTER_LENGTH_MIN_RATIO)))


def target_words_per_chapter(novel: dict | None) -> int:
    meta = (novel or {}).get("meta") or {}
    fmt = str(meta.get("format") or "serial").lower()
    try:
        raw = int(meta.get("words_per_chapter") or 0)
    except (TypeError, ValueError):
        raw = 0
    if raw <= 0:
        raw = DEFAULT_WORDS_PER_CHAPTER
    # Short-story chapters stay shorter; serial aims ~1500–2000.
    if fmt in {"short", "short_story", "短篇"}:
        return max(600, min(1500, raw))
    return max(800, min(5000, raw))


def chapter_length_report(novel: dict | None, chapter: dict | None) -> dict:
    """Hard length gate: pass only if body >= 70% of per-chapter target (floor=round(0.7*target))."""
    target = target_words_per_chapter(novel)
    floor = length_floor(target)
    chars = chapter_body_chars(chapter)
    ok = chars >= floor
    deficit = max(0, floor - chars)
    reason = ""
    if not ok:
        reason = (
            f"本章约{chars}字，未达目标{target}字的70%（下限{floor}字，还差约{deficit}字）。"
            "须补写/重写后再审校，不得定稿。"
        )
    return {
        "ok": ok,
        "chars": chars,
        "target": target,
        "floor": floor,
        "deficit": deficit,
        "ratio": round(chars / target, 3) if target else 0.0,
        "min_ratio": CHAPTER_LENGTH_MIN_RATIO,
        "reason": reason,
        "summary": (
            f"正文{chars}字 · 目标{target}字 · 下限{floor}字（70%）"
            + (" · 达标" if ok else f" · 未达标还差约{deficit}字")
        ),
        "expand_note": (
            f"本章过短（约{chars}字）。请补写到至少{floor}字（目标{target}字的70%，还差约{deficit}字），"
            "争取约{target}字：用场景、对话、动作与代价把细纲写满，禁止空话注水。"
            if not ok
            else ""
        ),
    }


def reconcile_review_length(data: dict, length: dict) -> dict:
    """以服务端字数门禁为准，纠正模型乱算的「字数」issue。"""
    out = dict(data or {})
    length = length or {}
    issues = [i for i in (out.get("issues") or []) if isinstance(i, dict)]
    if length.get("ok"):
        # 字数已达标：去掉错误的字数否决，避免「1376≥1050 仍被说还差700」
        kept = []
        for issue in issues:
            typ = str(issue.get("type") or "")
            if "字数" in typ or "章长" in typ or "篇幅" in typ:
                continue
            kept.append(issue)
        issues = kept
        # 若仅因字数被打回，恢复 pass
        if out.get("pass") is False and not issues:
            out["pass"] = True
        elif issues:
            # 仍有其他问题则保持模型 pass；但至少字数不再挡
            pass
    else:
        out["pass"] = False
        # 用同源数字覆盖/插入字数 issue
        issues = [i for i in issues if "字数" not in str(i.get("type") or "")]
        issues.insert(
            0,
            {
                "type": "字数",
                "detail": length.get("reason") or "章长不足",
                "suggestion": length.get("expand_note")
                or f"扩写到至少{length.get('floor')}字（目标约{length.get('target')}字）",
            },
        )
    out["issues"] = issues
    out["length"] = length
    return out


_LOC_KEYS = [
    "矿场",
    "黑市",
    "酒馆",
    "夜探",
    "追踪",
    "密谈",
    "废墟",
    "古道",
    "矿坑",
    "客栈",
    "山道",
]


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _tokens(text: str) -> set[str]:
    text = _norm(text)
    # crude bigrams for Chinese + words for mixed
    grams = {text[i : i + 2] for i in range(max(0, len(text) - 1))}
    for w in re.findall(r"[A-Za-z0-9_]+", text):
        grams.add(w.lower())
    return grams


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0


def _blob(chapter_like: dict) -> str:
    outline = chapter_like.get("outline") or {}
    beats = outline.get("beats") or chapter_like.get("beats") or []
    return " ".join(
        [
            str(chapter_like.get("title") or ""),
            str(chapter_like.get("summary") or ""),
            " ".join(str(b) for b in beats),
            str(chapter_like.get("why_new") or outline.get("why_new") or ""),
            str(chapter_like.get("location_hint") or ""),
        ]
    )


def location_keys(text: str) -> set[str]:
    return {k for k in _LOC_KEYS if k in (text or "")}


def outline_repetition_report(new_chapter: dict, recent: list[dict]) -> dict:
    """Return {repeat: bool, reason: str, score: float, against: int|None}."""
    new_title = _norm(str(new_chapter.get("title") or ""))
    new_blob = _blob(new_chapter)
    new_tok = _tokens(new_blob)
    new_loc = location_keys(new_blob)
    best = 0.0
    against = None
    reason = ""
    for old in recent[-8:]:
        old_title = _norm(str(old.get("title") or ""))
        if new_title and old_title and (new_title == old_title or new_title in old_title or old_title in new_title):
            return {
                "repeat": True,
                "reason": f"章名与第{old.get('number')}章《{old.get('title')}》过近",
                "score": 1.0,
                "against": old.get("number"),
            }
        score = _jaccard(new_tok, _tokens(_blob(old)))
        old_loc = location_keys(_blob(old))
        loc_overlap = len(new_loc & old_loc)
        if score > best:
            best = score
            against = old.get("number")
            reason = f"与第{against}章情节相似度 {score:.2f}"
        if score >= 0.42 and loc_overlap >= 1:
            return {
                "repeat": True,
                "reason": f"与第{old.get('number')}章同地重复（相似度 {score:.2f}，地点 {sorted(new_loc & old_loc)}）",
                "score": score,
                "against": old.get("number"),
            }
        if score >= 0.55:
            return {
                "repeat": True,
                "reason": f"与第{old.get('number')}章高度同构（相似度 {score:.2f}）",
                "score": score,
                "against": old.get("number"),
            }
    return {"repeat": False, "reason": reason or "ok", "score": best, "against": against}

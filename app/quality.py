"""Hard quality gates against repetitive outlines/titles."""

from __future__ import annotations

import re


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

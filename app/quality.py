"""Hard quality gates against repetitive outlines/titles and short chapters."""

from __future__ import annotations

import re

# Serial default chapter length (configurable via settings / novel.meta).
DEFAULT_WORDS_PER_CHAPTER = 1800
CHAPTER_LENGTH_MIN_RATIO = 0.70  # below this → review fail, no commit


def chapter_body_chars(chapter: dict | None) -> int:
    ch = chapter or {}
    return len(str(ch.get("text") or ch.get("draft") or "").strip())


def target_words_per_chapter(novel: dict | None) -> int:
    meta = (novel or {}).get("meta") or {}
    fmt = str(meta.get("format") or "serial").lower()
    raw = int(meta.get("words_per_chapter") or 0)
    if raw <= 0:
        raw = DEFAULT_WORDS_PER_CHAPTER
    # Short-story chapters stay shorter; serial aims ~1500–2000.
    if fmt in {"short", "short_story", "短篇"}:
        return max(600, min(1500, raw))
    return max(1200, min(5000, raw))


def chapter_length_report(novel: dict | None, chapter: dict | None) -> dict:
    """Hard length gate: pass only if body >= ~70% of per-chapter target."""
    target = target_words_per_chapter(novel)
    floor = max(1, int(round(target * CHAPTER_LENGTH_MIN_RATIO)))
    chars = chapter_body_chars(chapter)
    ok = chars >= floor
    reason = ""
    if not ok:
        reason = (
            f"本章约{chars}字，未达目标{target}字的70%（至少{floor}字）。"
            "须补写/重写后再审校，不得定稿。"
        )
    return {
        "ok": ok,
        "chars": chars,
        "target": target,
        "floor": floor,
        "ratio": round(chars / target, 3) if target else 0.0,
        "reason": reason,
        "expand_note": (
            f"本章过短（约{chars}字）。请补写或重写到至少{floor}字，争取约{target}字："
            "用场景、对话、动作与代价把细纲写满，禁止空话注水。"
            if not ok
            else ""
        ),
    }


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

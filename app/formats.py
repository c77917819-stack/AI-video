"""项目类型（project_type / novel.meta.format）统一枚举。

严格只允许三种：
- short_story：短篇 / 短故事（番茄短篇，分章写完，不直接进视频）
- short_drama：短剧（结构化底稿 + 分集 + 逐场剧本 + 视频流水线）
- serial：长篇（长篇连载，不直接进视频；需显式「改编为短剧」）
"""

from __future__ import annotations

FORMAT_SHORT_STORY = "short_story"
FORMAT_SHORT_DRAMA = "short_drama"
FORMAT_SERIAL = "serial"

VALID_FORMATS: tuple[str, ...] = (
    FORMAT_SHORT_STORY,
    FORMAT_SHORT_DRAMA,
    FORMAT_SERIAL,
)

FORMAT_LABELS: dict[str, str] = {
    FORMAT_SHORT_STORY: "短篇",
    FORMAT_SHORT_DRAMA: "短剧",
    FORMAT_SERIAL: "长篇",
}

_ALIASES: dict[str, str] = {
    "short": FORMAT_SHORT_STORY,
    "short_story": FORMAT_SHORT_STORY,
    "short-story": FORMAT_SHORT_STORY,
    "短篇": FORMAT_SHORT_STORY,
    "短篇小说": FORMAT_SHORT_STORY,
    "短故事": FORMAT_SHORT_STORY,
    "短篇故事": FORMAT_SHORT_STORY,
    "short_drama": FORMAT_SHORT_DRAMA,
    "short-drama": FORMAT_SHORT_DRAMA,
    "drama": FORMAT_SHORT_DRAMA,
    "短剧": FORMAT_SHORT_DRAMA,
    "serial": FORMAT_SERIAL,
    "long_novel": FORMAT_SERIAL,
    "long": FORMAT_SERIAL,
    "长篇": FORMAT_SERIAL,
    "长篇小说": FORMAT_SERIAL,
    "连载": FORMAT_SERIAL,
}


def normalize_format(value: object, default: str = FORMAT_SERIAL) -> str:
    """把任意历史/中文写法归一化为短剧/短篇/长篇三值之一。"""
    raw = str(value or "").strip().lower()
    if not raw:
        return default if default in VALID_FORMATS else FORMAT_SERIAL
    return _ALIASES.get(raw, raw if raw in VALID_FORMATS else (default if default in VALID_FORMATS else FORMAT_SERIAL))


def format_label(value: object) -> str:
    return FORMAT_LABELS.get(normalize_format(value), "长篇")


def is_short_story(value: object) -> bool:
    return normalize_format(value) == FORMAT_SHORT_STORY


def is_short_drama(value: object) -> bool:
    return normalize_format(value) == FORMAT_SHORT_DRAMA


def is_serial(value: object) -> bool:
    return normalize_format(value) == FORMAT_SERIAL

"""Shared wall-clock + research injection for Writer / advisor / ideation."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")

_CLOCK_KEYS = (
    "几点",
    "几号",
    "星期几",
    "周几",
    "今天日期",
    "当前时间",
    "现在时间",
    "现在是",
    "系统时间",
    "北京时间",
    "上海时间",
    "什么时候",
    "日期",
    "今天几月",
)


def now_shanghai() -> datetime:
    return datetime.now(SHANGHAI)


def now_shanghai_str() -> str:
    return now_shanghai().strftime("%Y-%m-%d %H:%M:%S")


def clock_block() -> str:
    """Always-true local clock for prompts (do not invent time)."""
    dt = now_shanghai()
    wd = "一二三四五六日"[dt.weekday()]
    return (
        f"【系统时钟 · Asia/Shanghai】{dt.strftime('%Y-%m-%d %H:%M:%S')}（周{wd}）\n"
        "若作者问几点、日期、星期，必须以此为准；不要臆造或用训练记忆里的过期时间。"
    )


def needs_clock(text: str) -> bool:
    t = text or ""
    if any(k in t for k in _CLOCK_KEYS):
        return True
    if "现在" in t and any(k in t for k in ("点", "时间", "日期", "星期")):
        return True
    return False


def answer_clock_plain() -> str:
    dt = now_shanghai()
    wd = "一二三四五六日"[dt.weekday()]
    return (
        f"现在是 Asia/Shanghai（北京时间）{dt.strftime('%Y年%-m月%-d日 %H:%M:%S')}，星期{wd}。"
        "这是本机系统时钟，不是联网猜测。"
    )


def with_clock(prompt: str) -> str:
    return f"{clock_block()}\n\n{prompt}"

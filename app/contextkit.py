"""Shared wall-clock + research injection for Writer / advisor / ideation / video."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")

_CLOCK_KEYS = (
    "几点",
    "几号",
    "今天几号",
    "今天几月",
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
    "哪一年",
    "今年",
)


def now_shanghai() -> datetime:
    return datetime.now(SHANGHAI)


def now_shanghai_str() -> str:
    return now_shanghai().strftime("%Y-%m-%d %H:%M:%S")


def today_facts() -> dict:
    dt = now_shanghai()
    return {
        "date": dt.strftime("%Y-%m-%d"),
        "year": dt.year,
        "month": dt.month,
        "day": dt.day,
        "weekday": "一二三四五六日"[dt.weekday()],
        "time": dt.strftime("%H:%M:%S"),
        "iso": dt.strftime("%Y-%m-%d %H:%M:%S"),
    }


def clock_block() -> str:
    """Hard wall-clock for prompts — overrides model training cutoff (e.g. 2023)."""
    f = today_facts()
    return (
        f"【今天 = Asia/Shanghai 真实日期】{f['date']}（{f['year']}年{f['month']}月{f['day']}日，星期{f['weekday']}）"
        f" · 此刻 {f['time']}\n"
        f"【系统时钟】{f['iso']} Asia/Shanghai\n"
        "硬性规则：\n"
        f"1. 今天/现在/今年一律按上面日期；当前年份是 {f['year']}，不是 2023、不是训练截止年。\n"
        "2. 禁止说「现在是2023年」「当前时间2023」或任何过期训练时间充当今天。\n"
        "3. 问几点/几号/星期/今天日期：直接用本时钟回答，勿猜、勿搜。\n"
        "4. 涉及时事、排行、最新数据、外部事实：必须依据提示中的【检索摘要】/search_web；没有检索就明说不确定，禁止用2023旧记忆充数。\n"
        "5. 简体中文，禁止乱码。"
    )


def system_time_prefix() -> str:
    """Short mandatory prefix for every system message."""
    return clock_block()


def needs_clock(text: str) -> bool:
    t = text or ""
    if any(k in t for k in _CLOCK_KEYS):
        return True
    if "现在" in t and any(k in t for k in ("点", "时间", "日期", "星期", "几号", "哪年")):
        return True
    if "今天" in t and any(k in t for k in ("几", "号", "月", "年", "星期", "周")):
        return True
    return False


def is_pure_clock_question(text: str) -> bool:
    """True when the user is mainly asking wall-clock / today's date."""
    t = (text or "").strip()
    if not t or len(t) > 40:
        return False
    if not needs_clock(t):
        return False
    # allow short clock asks; reject if clearly about plot/writing
    if any(k in t for k in ("写", "章", "剧情", "人设", "书名", "分镜", "定妆", "搜索", "查一下")):
        return False
    return True


def answer_clock_plain() -> str:
    f = today_facts()
    return (
        f"今天是 Asia/Shanghai（北京时间）{f['year']}年{f['month']}月{f['day']}日，星期{f['weekday']}，"
        f"此刻 {f['time']}。"
        f"这是本机系统真实日期（不是模型训练记忆；当前年是 {f['year']}，不是2023）。"
    )


def with_clock(prompt: str) -> str:
    return f"{clock_block()}\n\n{prompt}"


def inject_system_messages(messages: list[dict]) -> list[dict]:
    """Ensure the first system message carries the live Asia/Shanghai date block."""
    block = system_time_prefix()
    out: list[dict] = []
    injected = False
    for m in messages or []:
        role = m.get("role")
        content = m.get("content") or ""
        if role == "system" and not injected:
            if "【今天 = Asia/Shanghai" not in content:
                content = block + "\n\n" + content
            out.append({**m, "content": content})
            injected = True
        else:
            out.append(dict(m))
    if not injected:
        out.insert(0, {"role": "system", "content": block})
    return out

"""顾问回复下方可点选卡片：按上下文需要才出（选择 / 优化 / 确认）。

闲聊、问候、无选项时不刷卡。
"""

from __future__ import annotations

import re
import uuid


def _cid(prefix: str = "c") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _clean_line(s: str) -> str:
    s = re.sub(r"[*`#]+", "", s or "")
    s = re.sub(r"^[\s\d]+[\.\)、．]\s*", "", s.strip())
    s = re.sub(r"^[\-•]\s*", "", s)
    s = re.sub(r"^【[^】]+】\s*", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s.strip(" ：:，,。；;、")


def _extract_bulletish(text: str, *, limit: int = 8) -> list[str]:
    out: list[str] = []
    for raw in re.split(r"[\n；;]", text or ""):
        line = _clean_line(raw)
        if not line or len(line) < 4 or len(line) > 48:
            continue
        if line.endswith("？") or line.endswith("?"):
            continue
        if any(k in line for k in ("你可以", "请先", "点击", "例如", "如下")):
            continue
        if line not in out:
            out.append(line)
        if len(out) >= limit:
            break
    return out


_TOPIC_HINTS = (
    "重生",
    "逆袭",
    "甜宠",
    "虐恋",
    "豪门",
    "穿书",
    "穿越",
    "系统",
    "末世",
    "都市",
    "玄幻",
    "悬疑",
    "复仇",
    "职场",
    "校园",
    "古言",
    "战神",
    "闪婚",
    "假戏真做",
    "身份反转",
    "打脸",
    "竖屏",
    "短剧",
)

_IDLE_RE = re.compile(
    r"^(你好|您好|嗨|哈喽|hello|hi|在吗|早|晚安|谢谢|感谢|嗯|好的|ok|哦|"
    r"几点了|现在几点|什么时候|天气怎么样)[\s!！。.~～]*$",
    re.I,
)


def _last_user_bits(chat: dict, *, limit: int = 3) -> list[str]:
    bits: list[str] = []
    for m in reversed(chat.get("messages") or []):
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        t = str(m.get("content") or "").strip()
        if t:
            bits.append(t[:160])
        if len(bits) >= limit:
            break
    return list(reversed(bits))


def _is_idle_chitchat(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return True
    if len(t) <= 8 and _IDLE_RE.match(t):
        return True
    if _IDLE_RE.match(t):
        return True
    # very short non-creative
    if len(t) <= 4 and not any(h in t for h in _TOPIC_HINTS):
        return True
    return False


def _has_draft_material(chat: dict) -> bool:
    draft = chat.get("draft") if isinstance(chat.get("draft"), dict) else {}
    if draft.get("picks"):
        return True
    if str(draft.get("setting_notes") or "").strip():
        return True
    flow = draft.get("flow") if isinstance(draft.get("flow"), dict) else {}
    if str(flow.get("pick") or "").strip() or str(flow.get("setting") or "").strip():
        return True
    conf = flow.get("confirmed") if isinstance(flow.get("confirmed"), dict) else {}
    return bool(conf.get("pick") or conf.get("setting") or conf.get("outline"))


def _flow_in_progress(chat: dict) -> bool:
    draft = chat.get("draft") if isinstance(chat.get("draft"), dict) else {}
    flow = draft.get("flow") if isinstance(draft.get("flow"), dict) else {}
    conf = flow.get("confirmed") if isinstance(flow.get("confirmed"), dict) else {}
    if conf.get("outline"):
        return False
    return bool(
        conf.get("pick")
        or conf.get("setting")
        or str(flow.get("pick") or "").strip()
        or (draft.get("picks") or [])
    )


def _asks_choice(text: str) -> bool:
    t = text or ""
    keys = ("选哪个", "哪个好", "选一", "二选一", "三选一", "你帮我选", "给我选项", "几个方案", "哪个方向")
    return any(k in t for k in keys)


def _offers_choices(reply: str) -> bool:
    r = reply or ""
    if any(k in r for k in ("方案A", "方案B", "版本一", "版本二", "方向一", "方向二", "你可以选", "任选其一")):
        return True
    # numbered options with topic-ish content
    bullets = _extract_bulletish(r, limit=8)
    topical = [b for b in bullets if any(h in b for h in _TOPIC_HINTS) or any(k in b for k in ("钩子", "冲突", "开篇", "设定"))]
    return len(topical) >= 2


def _wants_optimize(user: str, reply: str, chat: dict) -> bool:
    u = user or ""
    r = reply or ""
    if any(k in u for k in ("优化", "改一版", "再改", "加压", "细化", "润色", "换一版", "更好", "加强")):
        return True
    if any(k in r for k in ("要不要我", "可以继续优化", "给你两版", "改一版", "加压一档", "细化一下")):
        return True
    # substance already in draft / multi-turn creative → allow sparse optimize
    if _has_draft_material(chat) and len(u) >= 12:
        return True
    users = _last_user_bits(chat, limit=3)
    creative_turns = sum(1 for x in users if len(x) >= 16 and not _is_idle_chitchat(x))
    return creative_turns >= 2 and any(h in (u + r) for h in _TOPIC_HINTS + ("冲突", "人物", "钩子", "大纲", "设定"))


def _wants_research_pick(user: str, *, market: bool, hits: list) -> bool:
    if not hits:
        return False
    if market:
        return True
    u = user or ""
    return any(k in u for k in ("点选", "选进", "用这个", "收藏", "进设定", "检索", "搜", "爱看", "热点", "趋势"))


def _topics_from_text(text: str, hits: list[dict]) -> list[str]:
    """Only real extractions — no canned defaults."""
    found: list[str] = []
    blob = text or ""
    for h in hits or []:
        title = _clean_line(str(h.get("title") or ""))
        if title and 2 <= len(title) <= 36 and title not in found:
            found.append(title)
    for hint in _TOPIC_HINTS:
        if hint in blob and hint not in found:
            m = re.search(rf"([\u4e00-\u9fff]{{0,6}}{re.escape(hint)}[\u4e00-\u9fff]{{0,6}})", blob)
            phrase = _clean_line(m.group(1) if m else hint)
            if phrase and phrase not in found:
                found.append(phrase)
    for line in _extract_bulletish(blob, limit=6):
        if any(h in line for h in _TOPIC_HINTS) and line not in found:
            found.append(line)
    return found[:4]


def _hooks_from_text(text: str, hits: list[dict]) -> list[str]:
    """Only real extractions — no canned defaults."""
    found: list[str] = []
    for h in hits or []:
        snip = _clean_line(str(h.get("snippet") or ""))
        if snip and 8 <= len(snip) <= 42 and snip not in found:
            found.append(snip)
    for line in _extract_bulletish(text or "", limit=10):
        if any(k in line for k in ("钩子", "开篇", "前三秒", "打脸", "反转", "悬念", "爽点")):
            if line not in found:
                found.append(line)
    return found[:3]


def _flow_cards(chat: dict) -> list[dict]:
    """Only when there is something to confirm."""
    if not _flow_in_progress(chat) and not _has_draft_material(chat):
        return []
    draft = chat.get("draft") if isinstance(chat.get("draft"), dict) else {}
    flow = draft.get("flow") if isinstance(draft.get("flow"), dict) else {}
    conf = flow.get("confirmed") if isinstance(flow.get("confirmed"), dict) else {}
    # need pick text or picks before offering 确认选材
    has_pick = bool(str(flow.get("pick") or "").strip() or (draft.get("picks") or []))
    if not conf.get("pick"):
        if not has_pick:
            return []
        return [
            {
                "id": _cid("flow"),
                "kind": "flow",
                "title": "确认选材",
                "subtitle": "推进确认流 · ①",
                "text": str(flow.get("pick") or ""),
                "action": "flow",
                "payload": {"step": "pick"},
            }
        ]
    if not conf.get("setting"):
        return [
            {
                "id": _cid("flow"),
                "kind": "flow",
                "title": "确认设定",
                "subtitle": "推进确认流 · ②",
                "text": str(flow.get("setting") or ""),
                "action": "flow",
                "payload": {"step": "setting"},
            }
        ]
    if not conf.get("outline"):
        return [
            {
                "id": _cid("flow"),
                "kind": "flow",
                "title": "确认大纲",
                "subtitle": "推进确认流 · ③",
                "text": str(flow.get("outline") or ""),
                "action": "flow",
                "payload": {"step": "outline"},
            }
        ]
    return []


def _optimize_cards(*, reply: str, chat: dict, agent_kind: str, user: str) -> list[dict]:
    kind = agent_kind or "novel"
    draft = chat.get("draft") if isinstance(chat.get("draft"), dict) else {}
    flow = draft.get("flow") if isinstance(draft.get("flow"), dict) else {}
    pick = str(flow.get("pick") or "").strip()
    setting = str(flow.get("setting") or "").strip()
    notes = str(draft.get("setting_notes") or "").strip()
    users = _last_user_bits(chat)
    ctx = " / ".join(users[-2:]) if users else ""
    ctx_short = (ctx or pick or setting or notes or "刚才的方向")[:36]

    opts: list[tuple[str, str]] = []
    # Prefer options offered in the reply itself
    for line in _extract_bulletish(reply or "", limit=6):
        if any(k in line for k in ("方案", "版本", "方向", "切口", "钩子", "冲突")):
            opts.append(
                (
                    line[:22],
                    f"就按这个优化：「{line}」。请据此改一版，并再给可点选细化项。",
                )
            )

    if not opts:
        if kind == "short_drama":
            opts = [
                (
                    "加压每集冲突",
                    f"按「{ctx_short}」把每集冲突再加压一档，并给一版前三集竖屏钩子。",
                ),
                (
                    "优化前三秒开篇",
                    f"把「{ctx_short}」压成前三秒可懂：身份落差+悬念，给我两版可拍开场。",
                ),
            ]
        else:
            opts = [
                (
                    "加压核心冲突",
                    f"按「{ctx_short}」把核心冲突再加压，并改一版开篇钩子。",
                ),
                (
                    "优化人物欲望",
                    f"把「{ctx_short}」里的主角欲望、对手、第一章冲突各压成一句。",
                ),
            ]

    out: list[dict] = []
    seen: set[str] = set()
    for title, text in opts:
        title = _clean_line(title)[:28]
        if not title or title in seen:
            continue
        seen.add(title)
        out.append(
            {
                "id": _cid("opt"),
                "kind": "optimize",
                "title": title,
                "subtitle": "优化 · 写入对话继续改",
                "text": text[:280],
                "action": "send",
                "payload": {"optimize": True},
            }
        )
        if len(out) >= 2:
            break
    return out


def build_choice_cards(
    *,
    reply: str = "",
    hits: list[dict] | None = None,
    chat: dict | None = None,
    agent_kind: str = "novel",
    market: bool = False,
    include_starters: bool = False,
    mode: str = "auto",  # auto | flow_only
) -> list[dict]:
    """按需出卡：有选择 / 优化 / 确认时才出；问候闲聊不刷。"""
    if include_starters:
        return []

    chat = chat if isinstance(chat, dict) else {}
    hits = list(hits or [])
    kind = (agent_kind or "novel").strip() or "novel"
    users = _last_user_bits(chat)
    last_user = users[-1] if users else ""

    if mode == "flow_only":
        return _flow_cards(chat)[:1]

    # no user yet / idle chitchat without material → silent
    if not users and not hits:
        return []
    if _is_idle_chitchat(last_user) and not hits and not _has_draft_material(chat):
        return []

    cards: list[dict] = []
    seen: set[str] = set()

    def add(card: dict) -> None:
        title = str(card.get("title") or "").strip()
        action = str(card.get("action") or "")
        key = f"{action}|{title}|{card.get('kind')}"
        if not title or key in seen:
            return
        seen.add(key)
        cards.append(card)

    need_choice = _asks_choice(last_user) or _offers_choices(reply)
    need_research = _wants_research_pick(last_user, market=market, hits=hits)
    need_opt = _wants_optimize(last_user, reply, chat)
    need_flow = _flow_in_progress(chat) or (
        kind == "short_drama" and _has_draft_material(chat)
    )

    # nothing to decide → no cards
    if not (need_choice or need_research or need_opt or need_flow):
        return []

    if need_research:
        for h in hits[:3]:
            title = _clean_line(str(h.get("title") or "")) or "检索条目"
            snip = _clean_line(str(h.get("snippet") or ""))
            add(
                {
                    "id": _cid("res"),
                    "kind": "research",
                    "title": title[:40],
                    "subtitle": "检索 · 点进选材/设定",
                    "text": (title + (f"：{snip}" if snip else ""))[:200],
                    "action": "pick",
                    "payload": {
                        "title": title[:160],
                        "snippet": snip[:400],
                        "url": str(h.get("url") or "")[:400],
                        "source": str(h.get("source") or "")[:40],
                    },
                }
            )

    if need_choice or (need_research and market):
        for t in _topics_from_text(reply, hits if need_research else []):
            add(
                {
                    "id": _cid("topic"),
                    "kind": "topic",
                    "title": t[:28],
                    "subtitle": "题材 · 写入对话",
                    "text": f"就按「{t}」这个题材往下聊：帮我定人物、冲突和开篇钩子。",
                    "action": "send",
                    "payload": {"topic": t},
                }
            )
        for hk in _hooks_from_text(reply, hits if need_research else []):
            add(
                {
                    "id": _cid("hook"),
                    "kind": "hook",
                    "title": hk[:28],
                    "subtitle": "钩子 · 写入对话",
                    "text": f"开篇钩子用这个方向：「{hk}」。帮我扩成可写的第一场/第一段。",
                    "action": "send",
                    "payload": {"hook": hk},
                }
            )

    if need_opt:
        for c in _optimize_cards(reply=reply, chat=chat, agent_kind=kind, user=last_user):
            add(c)

    if need_flow:
        for c in _flow_cards(chat):
            add(c)

    order = {
        "research": 0,
        "topic": 1,
        "hook": 2,
        "optimize": 3,
        "flow": 4,
    }
    cards.sort(key=lambda c: (order.get(str(c.get("kind")), 9),))
    return cards[:6]


def starter_choice_cards(*, agent_kind: str = "novel") -> list[dict]:
    """问候不刷卡。"""
    return []

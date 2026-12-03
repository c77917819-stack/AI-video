"""顾问回复下方可点选卡片：题材 / 钩子 / 下一步 / 检索 / 确认流。"""

from __future__ import annotations

import re
import uuid
from typing import Any


def _cid(prefix: str = "c") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _clean_line(s: str) -> str:
    s = re.sub(r"^[\s\d]+[\.\)、．]\s*", "", (s or "").strip())
    s = re.sub(r"^[\-•\*]\s*", "", s)
    s = re.sub(r"^【[^】]+】\s*", "", s)
    return s.strip(" ：:，,。；;、")


def _extract_bulletish(text: str, *, limit: int = 8) -> list[str]:
    out: list[str] = []
    for raw in re.split(r"[\n；;]", text or ""):
        line = _clean_line(raw)
        if not line or len(line) < 4 or len(line) > 48:
            continue
        # skip pure questions / meta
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


def _topics_from_text(text: str, hits: list[dict], *, agent_kind: str) -> list[str]:
    found: list[str] = []
    blob = text or ""
    for h in hits or []:
        title = _clean_line(str(h.get("title") or ""))
        if title and 2 <= len(title) <= 36 and title not in found:
            found.append(title)
    # keyword phrases in reply
    for hint in _TOPIC_HINTS:
        if hint in blob and hint not in found:
            # try capture short phrase around hint
            m = re.search(rf"([\u4e00-\u9fff]{{0,6}}{re.escape(hint)}[\u4e00-\u9fff]{{0,6}})", blob)
            phrase = _clean_line(m.group(1) if m else hint)
            if phrase and phrase not in found:
                found.append(phrase)
    for line in _extract_bulletish(blob, limit=6):
        if any(h in line for h in _TOPIC_HINTS) and line not in found:
            found.append(line)
    if agent_kind == "short_drama" and not found:
        found = ["竖屏重生逆袭", "闪婚假戏真做", "战神归来打脸"]
    elif agent_kind == "novel" and not found:
        found = ["都市重生逆袭", "穿书改命", "末世求生"]
    return found[:5]


def _hooks_from_text(text: str, hits: list[dict], *, agent_kind: str) -> list[str]:
    found: list[str] = []
    for h in hits or []:
        snip = _clean_line(str(h.get("snippet") or ""))
        if snip and 8 <= len(snip) <= 42 and snip not in found:
            found.append(snip)
    for line in _extract_bulletish(text or "", limit=10):
        if any(k in line for k in ("钩子", "开篇", "前三秒", "打脸", "反转", "悬念", "爽点")):
            if line not in found:
                found.append(line)
    if not found:
        if agent_kind == "short_drama":
            found = ["前三秒身份落差当众打脸", "每集一个反转悬念", "欲望障碍清晰可演"]
        else:
            found = ["开篇入题不铺垫", "第一章抛出核心冲突", "人物欲望一眼能懂"]
    return found[:4]


def _flow_cards(chat: dict, *, agent_kind: str) -> list[dict]:
    draft = chat.get("draft") if isinstance(chat.get("draft"), dict) else {}
    flow = draft.get("flow") if isinstance(draft.get("flow"), dict) else {}
    conf = flow.get("confirmed") if isinstance(flow.get("confirmed"), dict) else {}
    step = str(flow.get("step") or "pick")
    cards: list[dict] = []
    # novel also gets flow cards once there is pick material / short_drama always
    has_material = bool(flow.get("pick") or (draft.get("picks") or []))
    if agent_kind != "short_drama" and not has_material and step == "pick" and not conf.get("pick"):
        return cards
    if not conf.get("pick"):
        cards.append(
            {
                "id": _cid("flow"),
                "kind": "flow",
                "title": "确认选材",
                "subtitle": "推进确认流 · ①",
                "text": str(flow.get("pick") or ""),
                "action": "flow",
                "payload": {"step": "pick"},
            }
        )
    elif not conf.get("setting"):
        cards.append(
            {
                "id": _cid("flow"),
                "kind": "flow",
                "title": "确认设定",
                "subtitle": "推进确认流 · ②",
                "text": str(flow.get("setting") or ""),
                "action": "flow",
                "payload": {"step": "setting"},
            }
        )
    elif not conf.get("outline"):
        cards.append(
            {
                "id": _cid("flow"),
                "kind": "flow",
                "title": "确认大纲",
                "subtitle": "推进确认流 · ③",
                "text": str(flow.get("outline") or ""),
                "action": "flow",
                "payload": {"step": "outline"},
            }
        )
    else:
        cards.append(
            {
                "id": _cid("next"),
                "kind": "next",
                "title": "可以开写了",
                "subtitle": "下一步 · 点「短篇/创书」或继续细化",
                "text": "选材设定大纲都齐了，帮我再压一版开篇钩子，然后我去点短篇。",
                "action": "send",
                "payload": {},
            }
        )
    return cards


def _next_cards(*, agent_kind: str, market: bool) -> list[dict]:
    if agent_kind == "short_drama":
        base = [
            ("定人物欲望", "先把女主/男主的欲望和障碍说清，每集冲突怎么升级？"),
            ("定分集节奏", "按竖屏短剧帮我定目标集数和前三集钩子节奏。"),
            ("要市场热点", "抖音短剧现在人们爱看什么题材？给我可拍的钩子。"),
        ]
    else:
        base = [
            ("定核心冲突", "帮我把主角欲望、对手和第一章冲突定清楚。"),
            ("定开篇钩子", "按番茄短篇帮我定开篇三钩子，要可写。"),
            ("问读者爱看", "现在人们爱看什么短篇题材？为什么爱看？给我可写方向。"),
        ]
    out = []
    for title, text in base[:3]:
        out.append(
            {
                "id": _cid("next"),
                "kind": "next",
                "title": title,
                "subtitle": "下一步 · 写入对话",
                "text": text,
                "action": "send",
                "payload": {},
            }
        )
    return out


def _last_user_bits(chat: dict, *, limit: int = 2) -> list[str]:
    bits: list[str] = []
    for m in reversed(chat.get("messages") or []):
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        t = str(m.get("content") or "").strip()
        if t:
            bits.append(t[:120])
        if len(bits) >= limit:
            break
    return list(reversed(bits))


def _optimize_cards(
    *,
    reply: str,
    chat: dict,
    agent_kind: str,
) -> list[dict]:
    """Context-aware 优化选择卡：点选后写入对话继续优化。"""
    kind = agent_kind or "novel"
    draft = chat.get("draft") if isinstance(chat.get("draft"), dict) else {}
    flow = draft.get("flow") if isinstance(draft.get("flow"), dict) else {}
    pick = str(flow.get("pick") or "").strip()
    setting = str(flow.get("setting") or "").strip()
    notes = str(draft.get("setting_notes") or "").strip()
    users = _last_user_bits(chat)
    ctx = " / ".join(users[-2:]) if users else ""
    ctx_short = (ctx or pick or setting or notes or "刚才的方向")[:36]

    if kind == "short_drama":
        opts = [
            (
                "加压每集冲突",
                f"按「{ctx_short}」把每集冲突再加压一档，并给一版前三集竖屏钩子（可点选继续改）。",
            ),
            (
                "优化前三秒开篇",
                f"把「{ctx_short}」压成前三秒可懂：身份落差+悬念，给我两版可拍开场，我选一版继续细化。",
            ),
            (
                "收束欲望障碍",
                f"基于「{ctx_short}」，把主角欲望和障碍各压成一句话，再对齐分集节奏。",
            ),
        ]
        if pick or setting:
            opts.append(
                (
                    "出一版分集大纲",
                    f"以已确认选材/设定为准，出一版 4～6 集分集大纲草稿，标出每集钩子与反转。",
                )
            )
    else:
        opts = [
            (
                "加压核心冲突",
                f"按「{ctx_short}」把核心冲突再加压，并改一版开篇钩子；给我两个可点选方案。",
            ),
            (
                "优化人物欲望",
                f"把「{ctx_short}」里的主角欲望、对手、第一章冲突各压成一句可写的话。",
            ),
            (
                "换题材切口",
                f"基于「{ctx_short}」给两个差异化题材切口，我点选一个继续细化设定。",
            ),
        ]
        if notes or pick:
            opts.append(
                (
                    "整理成开书设定",
                    "把已点选的选材/笔记整理成可开书的一页设定（人物、冲突、开篇、调性）。",
                )
            )

    # From assistant reply: A/B style lines as optimize picks
    for line in _extract_bulletish(reply or "", limit=6):
        if any(k in line for k in ("方案", "版本", "方向", "切口", "可以", "试试")):
            opts.insert(
                0,
                (
                    line[:22],
                    f"就按这个优化：「{line}」。请据此改一版，并再给 2 个可点选细化项。",
                ),
            )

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
        if len(out) >= 4:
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
) -> list[dict]:
    """Build clickable cards under an assistant bubble.

    Includes: research / topic / hook / flow / next / optimize（优化选择卡）.
    """
    chat = chat if isinstance(chat, dict) else {}
    hits = list(hits or [])
    kind = (agent_kind or "novel").strip() or "novel"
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

    # 1) research → pick into 设定
    for h in hits[:5]:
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

    # 2) topics → send into chat
    for t in _topics_from_text(reply, hits, agent_kind=kind):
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

    # 3) hooks → send
    for hk in _hooks_from_text(reply, hits, agent_kind=kind):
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

    # 4) context 优化选择卡
    for c in _optimize_cards(reply=reply, chat=chat, agent_kind=kind):
        add(c)

    # 5) flow confirm (短剧为主；小说有选材后也可)
    for c in _flow_cards(chat, agent_kind=kind):
        add(c)

    # 6) next steps
    for c in _next_cards(agent_kind=kind, market=market):
        add(c)

    order = {
        "research": 0,
        "topic": 1,
        "hook": 2,
        "optimize": 3,
        "flow": 4,
        "next": 5,
    }
    cards.sort(key=lambda c: (order.get(str(c.get("kind")), 9),))
    # starters / normal: keep a readable mix, cap 12
    return cards[:12]


def starter_choice_cards(*, agent_kind: str = "novel") -> list[dict]:
    """Cards under the first greeting bubble."""
    return build_choice_cards(
        reply="",
        hits=[],
        chat={},
        agent_kind=agent_kind,
        market=False,
        include_starters=True,
    )

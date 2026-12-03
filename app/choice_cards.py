"""顾问回复下方可点选卡片：按整段对话摘要出卡，去重且差异化。

闲聊、问候、无选项时不刷卡；禁止同义/近义重复题材卡。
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
        if not line or len(line) < 4 or len(line) > 56:
            continue
        if line.endswith("？") or line.endswith("?"):
            continue
        if any(k in line for k in ("你可以", "请先", "点击", "例如", "如下", "用户", "我需要")):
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


def _norm_key(s: str) -> str:
    s = _clean_line(s).lower()
    return re.sub(r"[^\u4e00-\u9fffa-z0-9]+", "", s)


def _char_bigrams(s: str) -> set[str]:
    s = _norm_key(s)
    if len(s) < 2:
        return {s} if s else set()
    return {s[i : i + 2] for i in range(len(s) - 1)}


def _similar(a: str, b: str) -> bool:
    """同义/近义：包含关系、高重叠、或同题材短标题。"""
    na, nb = _norm_key(a), _norm_key(b)
    if not na or not nb:
        return False
    if na == nb or na in nb or nb in na:
        return True
    ba, bb = _char_bigrams(a), _char_bigrams(b)
    if not ba or not bb:
        return False
    inter = len(ba & bb)
    union = len(ba | bb) or 1
    if inter / union >= 0.5:
        return True
    hints_a = {h for h in _TOPIC_HINTS if h in (a or "")}
    hints_b = {h for h in _TOPIC_HINTS if h in (b or "")}
    shared = hints_a & hints_b
    if shared and min(len(na), len(nb)) <= 16:
        if inter / max(len(ba), len(bb), 1) >= 0.35:
            return True
    return False


def _dedupe_phrases(phrases: list[str], *, limit: int = 4, banned: list[str] | None = None) -> list[str]:
    banned = banned or []
    out: list[str] = []
    for raw in phrases:
        p = _clean_line(raw)[:36]
        if not p or len(p) < 4:
            continue
        if any(_similar(p, b) for b in banned):
            continue
        if any(_similar(p, x) for x in out):
            continue
        out.append(p)
        if len(out) >= limit:
            break
    return out


def _last_user_bits(chat: dict, *, limit: int = 6) -> list[str]:
    bits: list[str] = []
    for m in reversed(chat.get("messages") or []):
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        t = str(m.get("content") or "").strip()
        if t:
            bits.append(t[:200])
        if len(bits) >= limit:
            break
    return list(reversed(bits))


def _thread_digest(chat: dict, reply: str = "", *, max_msgs: int = 14, max_chars: int = 2200) -> str:
    """整段对话摘要：草稿选材 + 近几轮用户/助手，不只当次问话。"""
    parts: list[str] = []
    draft = chat.get("draft") if isinstance(chat.get("draft"), dict) else {}
    notes = str(draft.get("setting_notes") or "").strip()
    if notes:
        parts.append(f"draft_notes:{notes[:400]}")
    flow = draft.get("flow") if isinstance(draft.get("flow"), dict) else {}
    for key in ("pick", "setting", "outline"):
        val = str(flow.get(key) or "").strip()
        if val:
            parts.append(f"flow_{key}:{val[:240]}")
    for p in draft.get("picks") or []:
        if not isinstance(p, dict):
            continue
        title = _clean_line(str(p.get("title") or ""))
        if title:
            parts.append(f"pick:{title}")
    msgs = [m for m in (chat.get("messages") or []) if isinstance(m, dict)]
    for m in msgs[-max_msgs:]:
        role = str(m.get("role") or "")
        content = _clean_line(str(m.get("content") or ""))
        if not content or role not in {"user", "assistant"}:
            continue
        # skip prior choice-card echo lines
        if content.startswith("就按「") or content.startswith("开篇钩子用这个"):
            continue
        parts.append(f"{role}:{content[:220]}")
    if reply:
        parts.append(f"assistant:{_clean_line(reply)[:420]}")
    blob = "\n".join(parts)
    return blob[:max_chars]


def _is_idle_chitchat(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return True
    if len(t) <= 8 and _IDLE_RE.match(t):
        return True
    if _IDLE_RE.match(t):
        return True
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
    bullets = _extract_bulletish(r, limit=8)
    topical = [
        b
        for b in bullets
        if any(h in b for h in _TOPIC_HINTS) or any(k in b for k in ("钩子", "冲突", "开篇", "设定", "方案", "方向"))
    ]
    return len(topical) >= 2


def _wants_optimize(user: str, reply: str, chat: dict) -> bool:
    u = user or ""
    r = reply or ""
    if any(k in u for k in ("优化", "改一版", "再改", "加压", "细化", "润色", "换一版", "更好", "加强")):
        return True
    if any(k in r for k in ("要不要我", "可以继续优化", "给你两版", "改一版", "加压一档", "细化一下")):
        return True
    if _has_draft_material(chat) and len(u) >= 12:
        return True
    users = _last_user_bits(chat, limit=3)
    creative_turns = sum(1 for x in users if len(x) >= 16 and not _is_idle_chitchat(x))
    return creative_turns >= 2 and any(
        h in (u + r) for h in _TOPIC_HINTS + ("冲突", "人物", "钩子", "大纲", "设定")
    )


def _wants_research_pick(user: str, *, market: bool, hits: list) -> bool:
    if not hits:
        return False
    if market:
        return True
    u = user or ""
    return any(k in u for k in ("点选", "选进", "用这个", "收藏", "进设定", "检索", "搜", "爱看", "热点", "趋势"))


def _labeled_options(reply: str) -> list[str]:
    out: list[str] = []
    for line in _extract_bulletish(reply or "", limit=12):
        if any(k in line for k in ("方案", "方向", "版本", "切口", "路线", "A：", "B：", "C：")):
            # strip leading 方案A：
            line = re.sub(r"^(方案|方向|版本|路线)\s*[A-Ca-c一二三123]\s*[：:．.、\-]?\s*", "", line)
            out.append(line)
        elif re.match(r"^[ABC一二三][：:.、\)]\s*", line):
            out.append(re.sub(r"^[ABC一二三][：:.、\)]\s*", "", line))
    return out


def _one_phrase_per_hint(blob: str, *, used_hints: set[str]) -> list[str]:
    """每个题材关键词最多抽一条，强迫差异化。"""
    found: list[str] = []
    for hint in _TOPIC_HINTS:
        if hint in used_hints or hint not in (blob or ""):
            continue
        m = re.search(rf"([\u4e00-\u9fff]{{0,8}}{re.escape(hint)}[\u4e00-\u9fff]{{0,10}})", blob)
        phrase = _clean_line(m.group(1) if m else hint)
        if not phrase or len(phrase) < 2:
            continue
        # 太碎的单字钩子跳过，保留「竖屏复仇」这类
        if phrase == hint and hint in {"短剧", "竖屏"}:
            continue
        used_hints.add(hint)
        found.append(phrase if len(phrase) >= 4 else f"{phrase}向")
    return found


def _topics_from_thread(
    digest: str,
    reply: str,
    hits: list[dict],
    *,
    last_user: str = "",
) -> list[str]:
    """基于整段摘要抽题材；去重近义；不一句拆多张。"""
    banned = [last_user] if last_user else []
    # 用户已表态过的整句不当成新题材卡
    for line in digest.split("\n"):
        if line.startswith("user:"):
            banned.append(line[5:])

    candidates: list[str] = []
    # 1) 回复里明确的可选方案（优先）
    candidates.extend(_labeled_options(reply))

    # 2) 检索标题（与对话不重复）
    for h in hits or []:
        title = _clean_line(str(h.get("title") or ""))
        if title and 4 <= len(title) <= 36:
            candidates.append(title)

    # 3) 每个题材 hint 一条：先 reply 再整段 digest
    used_hints: set[str] = set()
    candidates.extend(_one_phrase_per_hint(reply or "", used_hints=used_hints))
    candidates.extend(_one_phrase_per_hint(digest or "", used_hints=used_hints))

    # 4) 回复里带题材/钩子的独立短句（已近义过滤）
    for line in _extract_bulletish(reply or "", limit=8):
        if any(h in line for h in _TOPIC_HINTS) or any(
            k in line for k in ("钩子", "冲突", "开篇", "设定")
        ):
            candidates.append(line)

    return _dedupe_phrases(candidates, limit=3, banned=banned)


def _hooks_from_thread(
    digest: str,
    reply: str,
    hits: list[dict],
    *,
    topics: list[str],
    last_user: str = "",
) -> list[str]:
    banned = list(topics) + ([last_user] if last_user else [])
    candidates: list[str] = []
    for h in hits or []:
        snip = _clean_line(str(h.get("snippet") or ""))
        if snip and 8 <= len(snip) <= 42:
            candidates.append(snip)
    for line in _extract_bulletish(reply or "", limit=10):
        if any(k in line for k in ("钩子", "开篇", "前三秒", "打脸", "反转", "悬念", "爽点")):
            candidates.append(line)
    # digest 里助手提过的钩子句，补差异
    for line in digest.split("\n"):
        if not line.startswith("assistant:"):
            continue
        body = line[10:]
        if any(k in body for k in ("钩子", "前三秒", "打脸", "反转")):
            for bit in _extract_bulletish(body, limit=3):
                candidates.append(bit)
    return _dedupe_phrases(candidates, limit=2, banned=banned)


def _flow_cards(chat: dict) -> list[dict]:
    if not _flow_in_progress(chat) and not _has_draft_material(chat):
        return []
    draft = chat.get("draft") if isinstance(chat.get("draft"), dict) else {}
    flow = draft.get("flow") if isinstance(draft.get("flow"), dict) else {}
    conf = flow.get("confirmed") if isinstance(flow.get("confirmed"), dict) else {}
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


def _optimize_cards(*, reply: str, chat: dict, agent_kind: str, digest: str) -> list[dict]:
    kind = agent_kind or "novel"
    draft = chat.get("draft") if isinstance(chat.get("draft"), dict) else {}
    flow = draft.get("flow") if isinstance(draft.get("flow"), dict) else {}
    pick = str(flow.get("pick") or "").strip()
    setting = str(flow.get("setting") or "").strip()
    notes = str(draft.get("setting_notes") or "").strip()
    users = _last_user_bits(chat, limit=4)
    # 摘要前 36 字作上下文，避免只贴当次问句
    ctx_src = pick or setting or notes or " / ".join(users[-3:]) or digest[:80]
    ctx_short = _clean_line(ctx_src)[:36] or "刚才的方向"

    opts: list[tuple[str, str]] = []
    for line in _labeled_options(reply):
        opts.append(
            (
                line[:22],
                f"就按这个优化：「{line}」。结合前文设定改一版，并再给可点选细化项。",
            )
        )
    if not opts:
        if kind == "short_drama":
            opts = [
                (
                    "加压每集冲突",
                    f"结合前文「{ctx_short}」，把每集冲突再加压一档，并给一版前三集竖屏钩子。",
                ),
                (
                    "优化前三秒开篇",
                    f"把「{ctx_short}」压成前三秒可懂：身份落差+悬念，给我两版差异化开场。",
                ),
            ]
        else:
            opts = [
                (
                    "加压核心冲突",
                    f"结合前文「{ctx_short}」，把核心冲突再加压，并改一版开篇钩子。",
                ),
                (
                    "优化人物欲望",
                    f"把「{ctx_short}」里的主角欲望、对手、第一章冲突各压成一句。",
                ),
            ]

    out: list[dict] = []
    kept: list[str] = []
    for title, text in opts:
        title = _clean_line(title)[:28]
        if not title or any(_similar(title, x) for x in kept):
            continue
        kept.append(title)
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
    """按需出卡；题材/钩子吃整段对话摘要并近义去重。"""
    if include_starters:
        return []

    chat = chat if isinstance(chat, dict) else {}
    hits = list(hits or [])
    kind = (agent_kind or "novel").strip() or "novel"
    users = _last_user_bits(chat)
    last_user = users[-1] if users else ""
    digest = _thread_digest(chat, reply)

    if mode == "flow_only":
        return _flow_cards(chat)[:1]

    if not users and not hits:
        return []
    if _is_idle_chitchat(last_user) and not hits and not _has_draft_material(chat):
        return []

    cards: list[dict] = []
    kept_titles: list[str] = []

    def add(card: dict) -> None:
        title = _clean_line(str(card.get("title") or ""))
        if not title:
            return
        # 跨 kind 近义去重：同句题材不刷多张
        if any(_similar(title, t) for t in kept_titles):
            return
        card = dict(card)
        card["title"] = title[:36]
        kept_titles.append(title)
        cards.append(card)

    need_choice = _asks_choice(last_user) or _offers_choices(reply)
    need_research = _wants_research_pick(last_user, market=market, hits=hits)
    need_opt = _wants_optimize(last_user, reply, chat)
    need_flow = _flow_in_progress(chat) or (kind == "short_drama" and _has_draft_material(chat))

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

    topics: list[str] = []
    if need_choice or (need_research and market):
        topics = _topics_from_thread(
            digest,
            reply,
            hits if need_research else [],
            last_user=last_user,
        )
        for t in topics:
            add(
                {
                    "id": _cid("topic"),
                    "kind": "topic",
                    "title": t[:28],
                    "subtitle": "题材 · 结合前文写入",
                    "text": (
                        f"结合前文对话，就按「{t}」这个差异化方向往下聊："
                        f"帮我定人物、冲突和开篇钩子（不要重复已聊过的同义设定）。"
                    ),
                    "action": "send",
                    "payload": {"topic": t},
                }
            )
        for hk in _hooks_from_thread(
            digest,
            reply,
            hits if need_research else [],
            topics=topics,
            last_user=last_user,
        ):
            add(
                {
                    "id": _cid("hook"),
                    "kind": "hook",
                    "title": hk[:28],
                    "subtitle": "钩子 · 结合前文写入",
                    "text": (
                        f"结合前文，开篇钩子用「{hk}」这个方向；"
                        f"扩成可写的第一场/第一段，并与已定题材区分开。"
                    ),
                    "action": "send",
                    "payload": {"hook": hk},
                }
            )

    if need_opt:
        for c in _optimize_cards(reply=reply, chat=chat, agent_kind=kind, digest=digest):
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

"""Creative research: local skills/novels + web snippets (Bing CN when reachable)."""

from __future__ import annotations

import html as html_lib
import re
import ssl
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

SKILLS_DIR = Path(__file__).resolve().parent / "skills"
INTEL_PATH = Path(__file__).resolve().parent / "data" / "creative_intel.md"

# Triggers: hot short-story / 漫剧 craft, market, why readers stay, explicit web ask
_SEARCH_KEYS = (
    "搜索",
    "查一下",
    "联网",
    "检索",
    "搜一下",
    "搜一搜",
    "百度",
    "谷歌",
    "资料",
    "新闻",
    "最新",
    "爆款",
    "为什么火",
    "为什么好看",
    "读者多",
    "留存",
    "完读",
    "短故事",
    "短篇写法",
    "漫剧",
    "短剧",
    "竖屏",
    "网文技巧",
    "市场",
    "流行",
    "趋势",
    "类似作品",
    "竞品",
    "写法",
    "特性",
    "钩子",
    "开篇",
    "查查",
    "帮我查",
)


def needs_research(text: str) -> bool:
    from app.contextkit import needs_clock

    t = text or ""
    # 纯问时钟：用系统时间，不走 Bing（易跑偏且乱码）
    if needs_clock(t) and not any(k in t for k in ("搜索", "查一下", "联网", "检索", "新闻", "最新")):
        return False
    if any(k in t for k in _SEARCH_KEYS):
        return True
    # question about craft/market
    if ("怎么" in t or "如何" in t or "为何" in t) and any(
        k in t for k in ("写", "读者", "火", "短", "剧", "漫")
    ):
        return True
    return False


def fix_mojibake(text: str) -> str:
    """Repair common UTF-8-as-latin1 / mixed garble from HTML scrapes."""
    s = text or ""
    if not s:
        return s

    def _looks_garble(t: str) -> bool:
        if re.search(r"(Ã.|Â.|ï¿½|�)", t):
            return True
        # UTF-8 CJK misread as latin-1: high Latin-1 bytes, little/no CJK
        high = sum(1 for ch in t if 0x80 <= ord(ch) <= 0xFF)
        cjk = sum(1 for ch in t if "\u4e00" <= ch <= "\u9fff")
        return high >= 3 and cjk == 0 and len(t) >= 3

    for _ in range(2):
        if not _looks_garble(s):
            break
        progressed = False
        for enc in ("latin-1", "cp1252"):
            try:
                fixed = s.encode(enc).decode("utf-8")
            except Exception:
                continue
            if fixed and fixed != s:
                s = fixed
                progressed = True
                break
        if not progressed:
            break
    return s


def _clean(text: str) -> str:
    text = html_lib.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    text = fix_mojibake(text)
    # drop leftover replacement chars / control noise
    text = text.replace("\ufffd", "").replace("�", "")
    return re.sub(r"\s+", " ", text).strip()


def rewrite_query(user_text: str) -> str:
    """Bias query toward craft/market intel the author asked about."""
    t = (user_text or "").strip()
    extras: list[str] = []
    if any(k in t for k in ("漫剧", "短剧", "竖屏")):
        extras += ["漫剧", "短剧", "竖屏剧", "爆款结构", "三分钟钩子"]
    if any(k in t for k in ("短故事", "短篇", "番茄")):
        extras += ["番茄小说", "短篇爆款", "开篇入题", "完读率"]
    if any(k in t for k in ("读者", "为什么火", "为什么好看", "留存", "完读")):
        extras += ["读者心理", "爽点", "情绪钩子", "为何好看"]
    if any(k in t for k in ("写法", "特性", "技巧", "怎么写")):
        extras += ["写作技巧", "叙事节奏", "冲突设计"]
    # keep user nouns
    core = re.sub(r"[？?！!。，,、\s]+", " ", t)
    parts = [core] + extras
    q = " ".join(dict.fromkeys(p for p in parts if p)).strip()
    return q[:120] or "短篇爆款写法 读者心理"


def search_local(store: Any | None, query: str, *, limit: int = 8) -> list[dict]:
    """Search skills, creative_intel, and novel meta/setting/characters."""
    q = (query or "").strip().lower()
    tokens = [t for t in re.split(r"[\s/|，,、]+", q) if len(t) >= 2][:8]
    if not tokens:
        tokens = [q] if q else []
    hits: list[dict] = []

    def score(text: str) -> int:
        low = text.lower()
        return sum(low.count(t) for t in tokens)

    # curated intel
    if INTEL_PATH.is_file():
        body = INTEL_PATH.read_text(encoding="utf-8")
        for block in re.split(r"\n##\s+", body):
            if not block.strip():
                continue
            title, _, rest = block.partition("\n")
            blob = title + "\n" + rest
            sc = score(blob)
            if sc or any(t in blob for t in ("漫剧", "短篇", "爆款", "读者")):
                if sc or any(t in (query or "") for t in ("漫剧", "短", "爆款", "读者", "写法", "特性")):
                    hits.append(
                        {
                            "source": "local_intel",
                            "title": title.strip() or "创意情报",
                            "snippet": _clean(rest)[:360],
                            "url": "",
                            "score": sc + 2,
                        }
                    )

    # skills
    for path in sorted(SKILLS_DIR.glob("*.md")):
        body = path.read_text(encoding="utf-8")
        sc = score(path.name + "\n" + body)
        if sc <= 0:
            continue
        # pick densest paragraph
        paras = [p.strip() for p in re.split(r"\n{2,}", body) if p.strip()]
        best = max(paras, key=lambda p: score(p), default=body[:240])
        hits.append(
            {
                "source": "skill",
                "title": path.name,
                "snippet": _clean(best)[:360],
                "url": "",
                "score": sc,
            }
        )

    # novels on shelf
    if store is not None:
        try:
            novels = store.list_novels()
        except Exception:
            novels = []
        for n in novels[:40]:
            nid = n.get("id")
            title = n.get("title") or ""
            topic = n.get("topic") or ""
            blob = f"{title} {topic} {n.get('genre') or ''}"
            sc = score(blob)
            extra = ""
            try:
                novel = store.load_novel(nid)
                arch = novel.get("architecture") or {}
                chars = (novel.get("memory") or {}).get("characters") or []
                char_bits = " ".join(
                    f"{c.get('name')}{c.get('identity') or ''}{c.get('desire') or ''}" for c in chars[:8]
                )
                blob2 = f"{blob} {arch.get('core_seed') or ''} {char_bits}"
                sc = max(sc, score(blob2))
                extra = _clean(
                    f"种子：{arch.get('core_seed') or topic}；人物："
                    + "、".join(c.get("name") or "" for c in chars[:5])
                )[:300]
            except Exception:
                extra = topic[:200]
            if sc > 0:
                hits.append(
                    {
                        "source": "novel",
                        "title": f"书架《{title or nid}》",
                        "snippet": extra or topic,
                        "url": "",
                        "score": sc,
                    }
                )

    hits.sort(key=lambda h: (-int(h.get("score") or 0), h.get("title") or ""))
    # de-dupe titles
    seen = set()
    out = []
    for h in hits:
        key = h.get("title")
        if key in seen:
            continue
        seen.add(key)
        out.append(h)
        if len(out) >= limit:
            break
    return out


def search_web(query: str, *, limit: int = 5) -> list[dict]:
    """Bing CN organic results; soft-fail to []."""
    q = rewrite_query(query)
    url = "https://cn.bing.com/search?" + urllib.parse.urlencode(
        {"q": q, "setlang": "zh-CN", "count": max(limit, 8)}
    )
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.5",
            "Accept-Charset": "utf-8",
        },
    )
    try:
        ctx = ssl.create_default_context()
        blob = urllib.request.urlopen(req, timeout=10, context=ctx).read()
        # Prefer UTF-8; fall back with ignore — then mojibake-fix fields
        raw = blob.decode("utf-8", "ignore")
        if not raw.strip():
            raw = blob.decode("gb18030", "ignore")
    except Exception as exc:
        return [{"source": "web_error", "title": "联网检索暂不可用", "snippet": str(exc)[:200], "url": "", "score": 0}]

    blocks = re.findall(r'<li class="b_algo"[\s\S]*?</li>', raw)
    out: list[dict] = []
    for b in blocks:
        t = re.search(r'<h2[\s\S]*?<a[^>]*href="([^"]+)"[^>]*>([\s\S]*?)</a>', b)
        if not t:
            continue
        href, title_html = t.group(1), t.group(2)
        title = _clean(title_html)
        snip_m = re.search(r'class="b_lineclamp\d+"[^>]*>([\s\S]*?)</p>', b) or re.search(
            r"<p>([\s\S]*?)</p>", b
        )
        snip = _clean(snip_m.group(1) if snip_m else "")
        if not title or len(title) < 2:
            continue
        # drop obviously garbled titles
        if title.count("Ã") >= 2 or title.count("�") >= 2:
            continue
        out.append(
            {
                "source": "web",
                "title": title[:120],
                "snippet": snip[:360],
                "url": href,
                "score": 1,
                "query": q,
            }
        )
        if len(out) >= limit:
            break
    return out


def format_research_brief(hits: list[dict]) -> str:
    if not hits:
        return ""
    lines = ["【检索摘要 · 供创意参考，勿整段照抄】"]
    for i, h in enumerate(hits, 1):
        src = h.get("source") or ""
        title = h.get("title") or ""
        snip = h.get("snippet") or ""
        url = h.get("url") or ""
        lines.append(f"{i}. ({src}) {title}")
        if snip:
            lines.append(f"   {snip}")
        if url:
            lines.append(f"   链接：{url}")
    return "\n".join(lines)


def ground_prompt(
    prompt: str,
    *,
    query: str = "",
    store: Any | None = None,
    force_web: bool = True,
) -> str:
    """Prefix any LLM user prompt with Asia/Shanghai clock + optional search_web brief."""
    from app.contextkit import clock_block

    parts = [clock_block()]
    q = (query or "").strip()
    if q:
        try:
            research = research_for_chat(store, q, force=force_web)
            brief = (research or {}).get("brief") or ""
            if (research or {}).get("used") or ("【检索摘要" in brief):
                parts.append(
                    "下面是联网/本地检索（search_web），仅作参考趋势与视觉灵感，勿整段照抄，禁止乱码。\n"
                    + brief
                )
            elif brief:
                parts.append(brief)
        except Exception as exc:
            parts.append(f"（检索暂不可用：{type(exc).__name__}）")
    parts.append(prompt)
    return "\n\n".join(p for p in parts if p)


def novel_research_query(novel: dict | None, *, kind: str = "general", note: str = "") -> str:
    """Build a focused web query for rename / director / cast / storyboard."""
    meta = (novel or {}).get("meta") or {}
    title = (meta.get("title") or "").strip()
    topic = (meta.get("topic") or "").strip()
    genre = (meta.get("genre") or "").strip()
    style = (meta.get("style") or "").strip()
    tip = (note or "").strip()
    if kind == "rename":
        bits = ["网文书名", "爆款命名", "番茄短篇书名" if "短" in str(meta.get("format") or "") else "连载书名"]
        bits += [genre, topic, tip, "趋势"]
    elif kind == "director":
        bits = ["短剧分镜", "竖屏短剧节奏", "场次拆分", genre, title or topic, tip]
    elif kind == "cast":
        bits = ["角色定妆", "服化道", "人物造型参考", genre, style, tip]
    elif kind == "storyboard":
        bits = ["短剧分镜构图", "运镜参考", style, genre, tip]
    elif kind == "creative":
        bits = ["短视频钩子", "爆款开场", "卖点包装", genre, title or topic, tip]
    else:
        bits = [genre, topic, title, tip, "写作参考"]
    q = " ".join(dict.fromkeys(b for b in bits if b)).strip()
    return q[:120] or "短剧创作 参考"


def research_for_chat(store: Any | None, user_text: str, *, force: bool = False) -> dict:
    """Run local + web research when needed; always returns a dict.

    Clock-only questions: inject Asia/Shanghai system time (no Bing).
    """
    from app.contextkit import clock_block, needs_clock

    text = (user_text or "").strip()
    clock_only = needs_clock(text) and not needs_research(text)
    if clock_only:
        brief = clock_block() + "\n（本机系统时钟，可直接回答作者「几点了」。）"
        return {
            "used": True,
            "query": "system_clock_Asia/Shanghai",
            "hits": [
                {
                    "source": "system_clock",
                    "title": "Asia/Shanghai 系统时钟",
                    "snippet": clock_block(),
                    "url": "",
                    "score": 99,
                }
            ],
            "brief": brief,
            "skills": [],
            "clock": True,
        }
    if not force and not needs_research(text):
        # still attach clock so model never invents wall time
        return {
            "used": False,
            "query": "",
            "hits": [],
            "brief": clock_block(),
            "skills": [],
            "clock": True,
        }
    query = rewrite_query(text)
    local = search_local(store, query, limit=6)
    web = search_web(text if force else query, limit=5)
    # prefer intel/skills first, then web
    hits = [h for h in local if h.get("source") in {"local_intel", "skill"}][:4]
    hits += web[:4]
    hits += [h for h in local if h.get("source") == "novel"][:2]
    # unique + mojibake-scrubbed
    seen = set()
    merged = []
    for h in hits:
        h = dict(h)
        h["title"] = fix_mojibake(str(h.get("title") or ""))
        h["snippet"] = fix_mojibake(str(h.get("snippet") or ""))
        key = (h.get("source"), h.get("title"))
        if key in seen:
            continue
        seen.add(key)
        merged.append(h)
    brief = clock_block() + "\n\n" + (format_research_brief(merged) if merged else "【检索】暂无可用摘要。")
    return {
        "used": bool(merged),
        "query": query,
        "hits": merged,
        "brief": brief,
        "skills": ["research.md"] if merged else [],
        "clock": True,
    }

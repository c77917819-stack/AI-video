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

# Triggers: hot short-story / 漫剧 craft, market, why readers stay
_SEARCH_KEYS = (
    "搜索",
    "查一下",
    "联网",
    "检索",
    "搜一下",
    "资料",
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
)


def needs_research(text: str) -> bool:
    t = text or ""
    if any(k in t for k in _SEARCH_KEYS):
        return True
    # question about craft/market
    if ("怎么" in t or "如何" in t or "为何" in t) and any(
        k in t for k in ("写", "读者", "火", "短", "剧", "漫")
    ):
        return True
    return False


def _clean(text: str) -> str:
    text = html_lib.unescape(re.sub(r"<[^>]+>", " ", text or ""))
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
            "Accept-Language": "zh-CN,zh;q=0.9",
        },
    )
    try:
        ctx = ssl.create_default_context()
        raw = urllib.request.urlopen(req, timeout=10, context=ctx).read().decode("utf-8", "ignore")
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
        if not title:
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


def research_for_chat(store: Any | None, user_text: str) -> dict:
    """Run local + web research when needed; always returns a dict."""
    text = (user_text or "").strip()
    if not needs_research(text):
        return {"used": False, "query": "", "hits": [], "brief": "", "skills": []}
    query = rewrite_query(text)
    local = search_local(store, query, limit=6)
    web = search_web(query, limit=5)
    # prefer intel/skills first, then web
    hits = [h for h in local if h.get("source") in {"local_intel", "skill"}][:4]
    hits += web[:4]
    hits += [h for h in local if h.get("source") == "novel"][:2]
    # unique
    seen = set()
    merged = []
    for h in hits:
        key = (h.get("source"), h.get("title"))
        if key in seen:
            continue
        seen.add(key)
        merged.append(h)
    brief = format_research_brief(merged)
    return {
        "used": bool(merged),
        "query": query,
        "hits": merged,
        "brief": brief,
        "skills": ["research.md"],
    }

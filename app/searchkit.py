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
    "互联网",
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
    "为什么爱看",
    "为啥爱看",
    "为啥火",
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
    "热点",
    "热门",
    "排行",
    "榜单",
    "类似作品",
    "竞品",
    "写法",
    "特性",
    "钩子",
    "开篇",
    "查查",
    "帮我查",
    "真实的",
    "不要虚构",
    "不用虚构",
    "别虚构",
    # audience / market: 当前人们爱看什么、怎么吸引用户…
    "爱看",
    "喜欢看",
    "想看",
    "追看",
    "人们爱看",
    "大家爱看",
    "用户爱",
    "吸引用户",
    "吸引读者",
    "拉新",
    "转化",
    "题材火",
    "什么火",
    "什么题材",
    "番茄",
    "抖音",
    "快手",
    "红果",
)

# Market / audience questions (on-demand research; never every turn)
_MARKET_TREND_KEYS = (
    "爱看",
    "喜欢看",
    "想看什么",
    "人们爱看",
    "大家爱看",
    "当前人们",
    "现在人们",
    "用户爱",
    "吸引用户",
    "吸引读者",
    "怎么火",
    "为何火",
    "为什么火",
    "为什么爱看",
    "热点",
    "热门",
    "趋势",
    "市场",
    "排行",
    "榜单",
    "题材火",
    "什么火",
    "什么题材",
    "爆款题材",
    "抖音短剧",
    "番茄短剧",
    "番茄小说",
)

# Explicit "go online" — must hit Bing and prefer web hits
_EXPLICIT_WEB_KEYS = (
    "联网",
    "互联网搜索",
    "联网搜索",
    "上网搜",
    "百度",
    "谷歌",
    "搜一下",
    "搜一搜",
    "搜索一下",
    "查一下",
    "帮我查",
    "帮我搜",
)

# Strip meta so Bing does not match on 「你/联网搜索」 itself
_STRIP_SEARCH_META = re.compile(
    r"("
    r"你?联网搜索一下|互联网搜索|联网搜索一下|联网搜索|联网查一下|上网搜(一下)?|"
    r"帮我(搜|查)(一下)?|请(联网)?(搜索|检索|查一下)|搜一下|搜一搜|搜索一下|查一下|查查|"
    r"不用虚构设定|不要虚构设定|别虚构设定|不用虚构|不要虚构|别虚构|我要真实的|真实的|"
    r"别编造|不要编造"
    r")"
)


def needs_explicit_web(text: str) -> bool:
    t = text or ""
    return any(k in t for k in _EXPLICIT_WEB_KEYS)


def needs_market_research(text: str) -> bool:
    """Audience / trend questions: 爱看什么、为什么爱看、怎么吸引用户…"""
    t = text or ""
    if any(k in t for k in _MARKET_TREND_KEYS):
        return True
    if ("什么" in t or "哪些" in t) and any(
        k in t for k in ("爱看", "喜欢看", "火", "热点", "热门", "题材", "趋势")
    ):
        return True
    if ("怎么" in t or "如何" in t or "怎样" in t) and any(
        k in t for k in ("吸引", "用户", "读者", "留存", "完读", "拉新")
    ):
        return True
    if ("为什么" in t or "为啥" in t or "为何" in t) and any(
        k in t for k in ("爱看", "好看", "火", "追", "留存", "完读")
    ):
        return True
    return False


def needs_research(text: str) -> bool:
    from app.contextkit import needs_clock

    t = text or ""
    # 纯问时钟：用系统时间，不走 Bing（易跑偏且乱码）
    if needs_clock(t) and not needs_explicit_web(t) and not any(
        k in t for k in ("搜索", "新闻", "最新")
    ):
        return False
    if needs_explicit_web(t) or any(k in t for k in _SEARCH_KEYS):
        return True
    if needs_market_research(t):
        return True
    # question about craft/market
    if ("怎么" in t or "如何" in t or "为何" in t or "怎样" in t) and any(
        k in t for k in ("写", "读者", "用户", "火", "短", "剧", "漫", "吸引", "钩子")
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


def rewrite_query(user_text: str, *, agent_kind: str = "") -> str:
    """Bias query toward craft/market intel the author asked about."""
    t = _STRIP_SEARCH_META.sub(" ", user_text or "")
    t = re.sub(r"^[你您]+\s*", "", t.strip())
    t = t.strip()
    kind = (agent_kind or "").strip().lower()
    extras: list[str] = []
    market = needs_market_research(t)
    if any(k in t for k in ("漫剧", "短剧", "竖屏", "抖音", "快手")) or kind == "short_drama":
        extras += ["抖音短剧", "短剧热点", "竖屏剧", "爆款题材", "三分钟钩子"]
    if any(k in t for k in ("短故事", "短篇", "番茄", "红果", "网文")) or kind == "novel":
        extras += ["番茄小说", "短篇爆款", "热门题材", "开篇入题", "完读率"]
    if kind == "writer":
        extras += ["人物冲突", "对白节奏", "场次设计"]
    if kind == "topic":
        extras += ["选题切口", "差异化卖点", "热门题材"]
    if kind == "benchmark":
        extras += ["对标作品", "爆款拆解", "钩子节奏"]
    if market or any(
        k in t
        for k in (
            "读者",
            "用户",
            "爱看",
            "喜欢看",
            "为什么火",
            "为什么好看",
            "为什么爱看",
            "留存",
            "完读",
            "吸引",
            "热点",
            "趋势",
            "市场",
        )
    ):
        extras += ["市场趋势", "读者心理", "爽点钩子", "热门题材", "为何好看"]
    if any(k in t for k in ("写法", "特性", "技巧", "怎么写", "怎么吸引")):
        extras += ["写作技巧", "叙事节奏", "冲突设计", "吸引读者"]
    if any(k in t for k in ("AI岗位", "AI 岗位", "新兴岗位", "兴起")):
        extras += ["2026 AI岗位", "人工智能 新兴职业", "生成式AI 就业"]
    if kind == "short_drama" and market:
        extras = ["抖音短剧热点", "短剧爆款题材", "竖屏钩子"] + extras
    elif kind == "novel" and market:
        extras = ["番茄小说热点", "短篇热门题材", "开篇钩子"] + extras
    # keep user nouns；弱化「今年/那些」以免 Bing 只命中百科「今年」
    # 勿删「为什么」里的「什么」
    core = re.sub(r"[？?！!。，,、\s]+", " ", t)
    core = re.sub(r"(今年|那些|一下)", " ", core)
    core = re.sub(r"(^什么|什么$)", " ", core)
    core = re.sub(r"\s+", " ", core).strip()
    # 关键主题词提前，避免首词带偏检索
    lead: list[str] = []
    if re.search(r"AI|人工智能", core, re.I):
        lead.append("AI新兴岗位")
    if market and not lead:
        lead.append("短剧小说热门趋势")
    parts = lead + extras + ([core] if core else [])
    q = " ".join(dict.fromkeys(p for p in parts if p)).strip()
    if market and kind == "short_drama":
        return q[:120] or "抖音短剧 热点题材 钩子"
    if market and kind == "novel":
        return q[:120] or "番茄小说 热门题材 开篇钩子"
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


def _http_get(url: str, *, timeout: int = 12) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.5",
            "Accept-Charset": "utf-8",
        },
    )
    ctx = ssl.create_default_context()
    blob = urllib.request.urlopen(req, timeout=timeout, context=ctx).read()
    raw = blob.decode("utf-8", "ignore")
    if not raw.strip():
        raw = blob.decode("gb18030", "ignore")
    return raw


def _hit(source: str, title: str, snippet: str, url: str, *, query: str, score: int = 1) -> dict:
    return {
        "source": source,
        "title": (title or "")[:120],
        "snippet": (snippet or "")[:360],
        "url": url or "",
        "score": score,
        "query": query,
    }


def _is_junk_title(title: str) -> bool:
    t = title or ""
    if len(t) < 4:
        return True
    if t.count("Ã") >= 2 or t.count("�") >= 2:
        return True
    # Bing/词典噪音：单字释义页
    junk = ("的翻译", "英文怎么说", "汉语词语", "拼音：", "是什么意思_ ")
    return any(j in t for j in junk)


def _search_baidu(q: str, *, limit: int) -> list[dict]:
    url = "https://www.baidu.com/s?" + urllib.parse.urlencode({"wd": q, "rn": max(limit, 10)})
    raw = _http_get(url, timeout=12)
    out: list[dict] = []
    # Prefer simple h3>a; Baidu markup varies
    for m in re.finditer(r'<h3[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>([\s\S]*?)</a>', raw):
        href, title_html = m.group(1), m.group(2)
        title = _clean(title_html)
        if _is_junk_title(title):
            continue
        out.append(_hit("web:baidu", title, "", href, query=q, score=3))
        if len(out) >= limit:
            break
    return out


def _search_sogou(q: str, *, limit: int) -> list[dict]:
    url = "https://www.sogou.com/web?" + urllib.parse.urlencode({"query": q})
    raw = _http_get(url, timeout=12)
    out: list[dict] = []
    for m in re.finditer(r'<h3[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>([\s\S]*?)</a>', raw):
        href, title_html = m.group(1), m.group(2)
        title = _clean(title_html)
        if _is_junk_title(title):
            continue
        out.append(_hit("web:sogou", title, "", href, query=q, score=2))
        if len(out) >= limit:
            break
    return out


def _search_bing(q: str, *, limit: int) -> list[dict]:
    out: list[dict] = []
    for host in ("https://cn.bing.com/search", "https://www.bing.com/search"):
        url = host + "?" + urllib.parse.urlencode({"q": q, "setlang": "zh-CN", "count": max(limit, 8)})
        try:
            raw = _http_get(url, timeout=12)
        except Exception:
            continue
        blocks = re.findall(r'<li[^>]*class="[^"]*\bb_algo\b[^"]*"[\s\S]*?</li>', raw)
        for b in blocks:
            t = re.search(r'<h2[\s\S]*?<a[^>]*href="([^"]+)"[^>]*>([\s\S]*?)</a>', b)
            if not t:
                continue
            href, title_html = t.group(1), t.group(2)
            title = _clean(title_html)
            if _is_junk_title(title):
                continue
            snip_m = re.search(r'class="b_lineclamp\d+"[^>]*>([\s\S]*?)</p>', b) or re.search(
                r"<p>([\s\S]*?)</p>", b
            )
            snip = _clean(snip_m.group(1) if snip_m else "")
            out.append(_hit("web:bing", title, snip, href, query=q, score=1))
            if len(out) >= limit:
                return out
    return out


def _search_tavily(q: str, *, limit: int) -> list[dict]:
    import json
    import os

    key = (os.environ.get("TAVILY_API_KEY") or "").strip()
    if not key:
        return []
    payload = json.dumps(
        {"api_key": key, "query": q, "search_depth": "basic", "max_results": max(limit, 5)}
    ).encode()
    req = urllib.request.Request(
        "https://api.tavily.com/search",
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "AI-video/search"},
        method="POST",
    )
    blob = urllib.request.urlopen(req, timeout=20, context=ssl.create_default_context()).read()
    data = json.loads(blob.decode("utf-8", "ignore"))
    out = []
    for row in data.get("results") or []:
        out.append(
            _hit(
                "web:tavily",
                str(row.get("title") or ""),
                str(row.get("content") or ""),
                str(row.get("url") or ""),
                query=q,
                score=4,
            )
        )
        if len(out) >= limit:
            break
    return out


def _hits_on_topic(hits: list[dict], q: str) -> list[dict]:
    """Drop off-topic SERP noise (dict pages / AI product landing)."""
    keys = [t for t in re.split(r"\s+", q) if len(t) >= 2][:8]
    topic = ("岗位", "职业", "就业", "工程师", "招聘", "薪资", "春招", "新职业", "人才")
    out = []
    for h in hits:
        title = str(h.get("title") or "")
        snip = str(h.get("snippet") or "")
        blob = title + " " + snip
        if _is_junk_title(title):
            continue
        if any(k in blob for k in topic) or sum(1 for k in keys if k in blob) >= 2:
            out.append(h)
    return out or [h for h in hits if not _is_junk_title(str(h.get("title") or ""))]


def search_web(query: str, *, limit: int = 5, agent_kind: str = "") -> list[dict]:
    """Multi-source web search: Tavily(optional) → Baidu → Sogou → Bing. Soft-fail []."""
    q = rewrite_query(query or "", agent_kind=agent_kind)
    errors: list[str] = []
    weak: list[dict] = []
    for name, fn in (
        ("tavily", _search_tavily),
        ("baidu", _search_baidu),
        ("sogou", _search_sogou),
        ("bing", _search_bing),
    ):
        try:
            hits = fn(q, limit=max(limit, 8))
        except Exception as exc:
            errors.append(f"{name}:{type(exc).__name__}:{exc}")
            continue
        good = _hits_on_topic(hits, q)
        if good and any(k in ((g.get("title") or "") + (g.get("snippet") or "")) for g in good for k in ("岗位", "职业", "就业", "工程师", "招聘", "新职业")):
            return good[:limit]
        if good:
            weak = good
            errors.append(f"{name}:offtopic")
            continue
        if hits:
            errors.append(f"{name}:parsed0")
    if weak:
        return weak[:limit]
    err = "; ".join(errors)[:240] or "no_provider_hits"
    return [
        {
            "source": "web_error",
            "title": "联网检索暂无有效结果",
            "snippet": err,
            "url": "",
            "score": 0,
            "query": q,
        }
    ]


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


# Short TTL cache for trend / consult research (query + agent_kind)
_RESEARCH_CACHE: dict[str, tuple[float, dict]] = {}
_RESEARCH_CACHE_TTL_SEC = 180  # 3 minutes
_RESEARCH_CACHE_MAX = 64


def _research_cache_get(key: str) -> dict | None:
    import time

    row = _RESEARCH_CACHE.get(key)
    if not row:
        return None
    ts, payload = row
    if time.time() - ts > _RESEARCH_CACHE_TTL_SEC:
        _RESEARCH_CACHE.pop(key, None)
        return None
    out = dict(payload)
    out["cached"] = True
    out["cache_age_sec"] = int(time.time() - ts)
    return out


def _research_cache_put(key: str, payload: dict) -> None:
    import time

    if len(_RESEARCH_CACHE) >= _RESEARCH_CACHE_MAX:
        # drop oldest
        oldest = sorted(_RESEARCH_CACHE.items(), key=lambda kv: kv[1][0])[:16]
        for k, _ in oldest:
            _RESEARCH_CACHE.pop(k, None)
    # store without ephemeral flags
    clean = {k: v for k, v in payload.items() if k not in {"cached", "cache_age_sec"}}
    _RESEARCH_CACHE[key] = (time.time(), clean)


def research_for_chat(
    store: Any | None,
    user_text: str,
    *,
    force: bool = False,
    agent_kind: str = "",
) -> dict:
    """Run local + web research when needed; always returns a dict.

    Clock-only questions: inject Asia/Shanghai system time (no Bing).
    Market/audience questions (爱看什么 / 吸引用户…) search on demand — never every turn.
    Trend searches are cached ~3 minutes by query+agent_kind.
    """
    from app.contextkit import clock_block, needs_clock

    text = (user_text or "").strip()
    kind = (agent_kind or "").strip()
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
    want = force or needs_explicit_web(text) or needs_research(text)
    if not want:
        # still attach clock so model never invents wall time
        return {
            "used": False,
            "query": "",
            "hits": [],
            "brief": clock_block(),
            "skills": [],
            "clock": True,
            "web_hits": 0,
            "local_hits": 0,
            "explicit_web": False,
            "market": False,
            "agent_kind": kind,
        }
    market = needs_market_research(text)
    query = rewrite_query(text, agent_kind=kind)
    cache_key = f"{kind}|{query}|force={int(bool(force))}"
    if not force:
        hit = _research_cache_get(cache_key)
        if hit is not None:
            return hit
    local = search_local(store, query, limit=6)
    # Always search cleaned query (never raw「你联网搜索…」→ Bing 百科「你」)
    web_raw = search_web(query, limit=8 if (force or needs_explicit_web(text) or market) else 5)
    web = [h for h in web_raw if (h.get("source") or "").startswith("web")]
    web_err = [h for h in web_raw if h.get("source") == "web_error"]
    local_pref = [h for h in local if h.get("source") in {"local_intel", "skill"}]
    novel_hits = [h for h in local if h.get("source") == "novel"]
    if force or needs_explicit_web(text) or market:
        # 明确联网或市场趋势：网页优先，本地情报垫底
        hits = web[:6] + local_pref[:3] + novel_hits[:1]
        if not web and web_err:
            hits = web_err[:1] + hits
    else:
        hits = local_pref[:4] + web[:4] + novel_hits[:2]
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
    if force or needs_explicit_web(text):
        brief += (
            "\n\n【硬约束】作者要求联网/真实信息：答复必须依据上方检索摘要；"
            "禁止写「虚构设定」；摘要无效就直说检索未命中，不要编造岗位/事实清单。"
        )
    elif market:
        brief += (
            "\n\n【市场趋势】把检索消化成口语结论：人们爱看什么题材、为何爱看、可用钩子/吸引点；"
            "对准番茄小说或抖音短剧语境；勿整段照抄链接正文；没有命中就说不确定并给可试方向。"
        )
    result = {
        "used": bool(merged),
        "query": query,
        "hits": merged,
        "brief": brief,
        "skills": ["research.md"] if merged else [],
        "clock": True,
        "web_hits": len(web),
        "local_hits": len(local),
        "explicit_web": bool(force or needs_explicit_web(text)),
        "market": bool(market),
        "agent_kind": kind,
        "cached": False,
    }
    if merged:
        _research_cache_put(cache_key, result)
    return result

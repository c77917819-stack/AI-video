"""对话 Agent 注册表：@选择 候选、别名解析、创建格式与跨意图提醒。"""

from __future__ import annotations

import re

DEFAULT_CHAT_AGENT_ID = "advisor"

# 短剧编剧 Agent 独立挂载的 4 个技能（不加载番茄短篇规范）
SHORT_DRAMA_SKILLS: tuple[str, ...] = (
    "short_drama_planning.md",
    "short_drama_writing.md",
    "short_drama_character.md",
    "short_drama_hook.md",
)

CHAT_AGENTS: tuple[dict, ...] = (
    {
        "id": "short_drama",
        "label": "短剧",
        "mention": "@短剧",
        "aliases": (
            "短剧编剧",
            "短剧",
            "短剧",
            "短剧场次",
            "爆款短剧",
            "写短剧",
            "short_drama",
            "short-drama",
            "drama",
            "screenwriter",
        ),
        "skills": list(SHORT_DRAMA_SKILLS),
        "brief_name": "ShortDrama",
        "flow": "短剧编剧",
        "desc": "短剧策划/编剧：结构化项目底稿（分集大纲/人设/场景/钩子/可拍性）",
        "create_format": "short_drama",
        "create_label": "根据对话创建短剧",
        "quick": True,
        "primary": True,
    },
    {
        "id": "short_story",
        "label": "短篇",
        "mention": "@短篇",
        "aliases": (
            "番茄短篇",
            "短篇",
            "短篇小说",
            "短篇故事",
            "短故事",
            "番茄短故事",
            "short_story",
            "short-story",
            "short",
        ),
        "skills": ["ideation.md", "short_story.md"],
        "brief_name": "Ideation",
        "flow": "番茄短篇",
        "desc": "番茄短篇：开篇入题 / 强冲突 / 分章完结 / 平台规范",
        "create_format": "short_story",
        "create_label": "根据对话创建短篇",
        "quick": True,
        "primary": True,
    },
    {
        "id": "serial",
        "label": "长篇",
        "mention": "@长篇",
        "aliases": (
            "长篇小说",
            "长篇",
            "连载",
            "长篇连载",
            "写长篇",
            "serial",
            "novel",
            "long_novel",
        ),
        "skills": ["ideation.md", "architecture.md", "characters.md", "worldbuilding.md"],
        "brief_name": "Ideation",
        "flow": "长篇小说",
        "desc": "长篇小说：立意 / 核心冲突 / 框架方向 / 连载路线",
        "create_format": "serial",
        "create_label": "根据对话创建书",
        "quick": True,
        "primary": True,
    },
    {
        "id": "worldbuilding",
        "label": "世界观/人设",
        "mention": "@世界观人设",
        "aliases": (
            "世界观人设",
            "世界观/人设",
            "世界观",
            "人设",
            "角色",
            "设定",
            "worldbuilding",
            "characters",
        ),
        "skills": ["ideation.md", "worldbuilding.md", "characters.md"],
        "brief_name": "Worldbuilding",
        "flow": "世界观/人设",
        "desc": "世界观体系 / 角色小传 / 人物关系与反差",
        "create_format": "serial",
        "create_label": "根据对话创建书",
        "quick": False,
        "primary": False,
    },
    {
        "id": "episode_plan",
        "label": "集数规划",
        "mention": "@集数规划",
        "aliases": (
            "集数规划",
            "集数",
            "分集",
            "分集规划",
            "剧集",
            "episode_plan",
            "episodes",
        ),
        "skills": [
            "short_drama_planning.md",
            "short_drama_hook.md",
            "episode_planning.md",
            "short_drama_character.md",
        ],
        "brief_name": "EpisodePlan",
        "flow": "集数规划",
        "desc": "集数 / 每集时长 / 钩子与反转节奏（短剧向）",
        "create_format": "short_drama",
        "create_label": "根据对话创建短剧",
        "quick": False,
        "primary": False,
    },
    {
        "id": "advisor",
        "label": "总控",
        "mention": "@总控",
        "aliases": (
            "总控",
            "总控台",
            "顾问",
            "创意顾问",
            "controller",
            "chief",
            "路由",
            "ideation",
            "advisor",
            "default",
            "auto",
            "创意",
        ),
        "skills": [
            "chat_director.md",
            "task_control.md",
            "book_edit.md",
            "video_edit.md",
            "reply_blocks.md",
            "retrieval_rules.md",
            "ideation.md",
            "short_story.md",
        ],
        "brief_name": "Ideation",
        "flow": "总控判断",
        "desc": "默认总控：意图路由 / 查状态 / 改书改视频 / 暂停停止任务 / 分派给短剧短篇长篇",
        "create_format": "serial",
        "create_label": "根据对话创建书",
        "quick": True,
        "primary": True,
    },
)

_BY_ID = {a["id"]: a for a in CHAT_AGENTS}


def _match_token(token: str) -> dict | None:
    raw = (token or "").strip().lstrip("@").strip().lower()
    if not raw:
        return None
    raw_compact = re.sub(r"[\s/／·]+", "", raw)
    best: tuple[int, dict] | None = None
    for meta in CHAT_AGENTS:
        names = [meta["id"], meta["label"], meta["mention"].lstrip("@"), *meta["aliases"]]
        for name in names:
            n = str(name or "").strip().lstrip("@").lower()
            if not n:
                continue
            nc = re.sub(r"[\s/／·]+", "", n)
            if raw == n or raw_compact == nc:
                score = len(nc) + (10 if raw == n else 0)
                if best is None or score > best[0]:
                    best = (score, meta)
    return best[1] if best else None


def get_chat_agent(agent_id: str | None) -> dict:
    meta = _BY_ID.get(str(agent_id or "").strip())
    if meta:
        return meta
    matched = _match_token(str(agent_id or ""))
    return matched or _BY_ID[DEFAULT_CHAT_AGENT_ID]


_MENTION_RE = re.compile(r"@([^\s@，。,.!?！？、;；:：()（）\[\]【】\"'“”‘’]+)")


def mentions_in_text(text: str) -> list[dict]:
    hits: list[dict] = []
    for m in _MENTION_RE.finditer(text or ""):
        meta = _match_token(m.group(1))
        if meta:
            hits.append({"meta": meta, "start": m.start(), "end": m.end(), "token": m.group(0)})
    return hits


def resolve_chat_agent(agent: str | None = None, text: str = "") -> dict:
    """解析当前对话 Agent：显式 payload > 文本中的 @mention > 默认顾问。"""
    explicit_raw = str(agent or "").strip()
    if explicit_raw:
        matched = _match_token(explicit_raw)
        if matched:
            return matched
        if explicit_raw in _BY_ID:
            return _BY_ID[explicit_raw]
    hits = mentions_in_text(text or "")
    if hits:
        return hits[0]["meta"]
    return _BY_ID[DEFAULT_CHAT_AGENT_ID]


def list_chat_agents(*, include_internal: bool = False) -> list[dict]:
    """返回给前端的候选列表；默认带别名用于输入框实时识别。"""
    out: list[dict] = []
    for meta in CHAT_AGENTS:
        item = {
            "id": meta["id"],
            "label": meta["label"],
            "mention": meta["mention"],
            "aliases": list(meta.get("aliases") or []),
            "brief_name": meta.get("brief_name") or "",
            "flow": meta.get("flow") or "",
            "desc": meta.get("desc") or "",
            "create_format": meta.get("create_format") or "serial",
            "create_label": meta.get("create_label") or "根据对话创建书",
            "quick": bool(meta.get("quick")),
            "primary": bool(meta.get("primary", meta.get("quick"))),
            "default": meta["id"] == DEFAULT_CHAT_AGENT_ID,
        }
        if include_internal:
            item["skills"] = list(meta.get("skills") or [])
        out.append(item)
    return out


_DRAMA_TO_STORY_RE = re.compile(
    r"(写|来|创作|生成|写一篇|写个|写一篇).{0,8}(短篇小说|短篇|番茄短篇|短故事|短篇故事)"
    r"|短篇小说|番茄短篇|短篇故事|写一篇短篇"
)
_STORY_TO_DRAMA_RE = re.compile(
    r"(写|来|创作|生成|做|写一个|写个|写一篇).{0,8}(短剧|短剧剧本|剧本|分集大纲|分镜)"
    r"|短剧编剧|短剧大纲|短剧策划"
)
_VIDEO_INTENT_RE = re.compile(
    r"(生成视频|做视频|出视频|转视频|视频流水线|视频工作室|视频工作台|切片对镜|切片|定妆|分镜|渲染|出片|成片|生图|剪辑)"
)
_ADAPT_HINT_RE = re.compile(r"(改编为短剧|改编成短剧|改成短剧|切到\s*@?短剧|切换)")


def mismatch_notice(agent_id: str, text: str) -> str:
    """跨意图提醒：返回提醒文案；无冲突返回空串。"""
    t = str(text or "")
    if not t.strip():
        return ""
    aid = get_chat_agent(agent_id)["id"]
    if aid == "short_drama":
        if "短剧" in t or _VIDEO_INTENT_RE.search(t):
            return ""
        if _DRAMA_TO_STORY_RE.search(t):
            return (
                "你当前选的是「短剧」，但你像是在要一篇短篇小说。"
                "短篇小说请切到 @番茄短篇 / @短篇；本 Agent 只做短剧策划/编剧底稿，不会写成短篇小说、逐章正文或番茄发布。"
                "如果想把刚才的想法改成短剧版，直接说「改成短剧」即可。"
            )
    elif aid in {"short_story", "serial", "worldbuilding"}:
        if _VIDEO_INTENT_RE.search(t) and not _ADAPT_HINT_RE.search(t):
            label = get_chat_agent(aid)["label"]
            if aid == "short_story":
                return (
                    "「番茄短篇」（短篇）只写短篇小说（分章/审校/番茄发布）。做视频可切到 @短剧 或在书桌点改编。"
                    "需要视频请在书桌点「将短篇改编为短剧」：保留原短篇不覆盖，"
                    "新建 derived_project_type=short_drama 的改编项目再走 集解析→逐场剧本→切片；"
                    "或切到 @短剧编剧 先做短剧底稿。"
                )
            if aid == "serial":
                return (
                    "「长篇」只写长篇连载，不直接显示视频入口。"
                    "如需视频请在书桌点「改编为短剧」：保留原长篇，新建 derived_project_type=short_drama 的短剧项目后再进视频流水线。"
                )
            return (
                f"你当前选的是「{label}」，视频/切片需求请切到 @短剧编剧 做短剧底稿，"
                "短篇/长篇请走「改编为短剧」显式改编（保留原项目）。"
            )
        if any(k in t for k in ("短篇小说", "番茄短篇", "分章上传", "一章", "番茄")) and "短剧" not in t:
            return ""
        if _STORY_TO_DRAMA_RE.search(t) and not any(
            k in t for k in ("短篇小说", "番茄短篇", "写小说", "长篇", "小说正文")
        ):
            label = get_chat_agent(aid)["label"]
            return (
                f"你当前选的是「{label}」，但这句话更像短剧策划/编剧需求。"
                "请切到 @短剧编剧 生成结构化短剧底稿（可点击「根据对话创建短剧」）。"
            )
    return ""

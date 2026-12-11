"""Crew text agents for short-story → video (LLM via novel-qwen)."""

from __future__ import annotations

import json
import math
import re
from typing import Any, Callable

from app.llm import LLMError, LocalLLM

MAX_EPISODES = 200
DEFAULT_EPISODE_SEC = 60
DEFAULT_CLIP_SEC = 6  # 单镜 4–8 秒（默认 6）
CLIP_SEC_MIN = 4
CLIP_SEC_MAX = 8


def chapter_count(novel: dict) -> int:
    chs = [
        c
        for c in (novel.get("chapters") or [])
        if (c.get("text") or c.get("draft") or "").strip()
    ]
    if chs:
        return len(chs)
    meta_n = int((novel.get("meta") or {}).get("chapters") or (novel.get("meta") or {}).get("chapter_count") or 0)
    return max(1, meta_n)


def _novel_word_count(novel: dict) -> int:
    total = 0
    for ch in novel.get("chapters") or []:
        body = (ch.get("text") or ch.get("draft") or "").strip()
        total += len(body)
    return total


def suggest_episode_count(novel: dict, *, episode_sec: int = DEFAULT_EPISODE_SEC) -> int:
    """全书规划：默认每集约 1 分钟；按章/体量估集数，多章绝不塌成 1 集。"""
    n = chapter_count(novel)
    words = _novel_word_count(novel)
    ep_sec = max(30, min(180, int(episode_sec or DEFAULT_EPISODE_SEC)))
    # ~220 汉字/分钟口述节奏 → 体量估集
    by_words = max(1, math.ceil(words / max(1, 220 * (ep_sec / 60)))) if words else 1
    if n <= 1:
        return max(1, min(MAX_EPISODES, by_words))
    # 章驱动：约 1～2 章/集，且不少于体量估
    by_ch = n if n <= 3 else math.ceil(n / 2)
    return max(2, min(MAX_EPISODES, max(by_ch, by_words)))


def compute_episode_plan(
    novel: dict,
    *,
    episode_count: int | None = None,
    episode_sec: int | None = None,
    clip_sec: int | None = None,
) -> dict:
    """全书拆集算法：目标集数 × 每集时长 → 每集片数与片时长。

    规则提炼自 drama-skills / ai-short-film / ai-drama：
    先分集账本，再拆场；默认约 1 分/集；单片 4–8s。
    """
    # 每集秒数与规划页一致：1–10 分钟；用户传入的集数严格采用，不因篇幅偷偷改小
    ep_sec = max(30, min(600, int(episode_sec or DEFAULT_EPISODE_SEC)))
    c_sec = max(CLIP_SEC_MIN, min(CLIP_SEC_MAX, int(clip_sec or DEFAULT_CLIP_SEC)))
    if episode_count is not None and int(episode_count) > 0:
        ep_n = max(1, min(MAX_EPISODES, int(episode_count)))
    else:
        ep_n = max(1, min(MAX_EPISODES, suggest_episode_count(novel, episode_sec=ep_sec)))
    # 仅作导演参考建议，真正片数/秒数/提示词由导演 Agent 按集时长决定
    clips_suggest = max(2, min(20, round(ep_sec / c_sec)))
    clip_sec_final = max(CLIP_SEC_MIN, min(CLIP_SEC_MAX, round(ep_sec / max(1, clips_suggest))))
    total_sec = ep_n * ep_sec
    n_ch = chapter_count(novel)
    return {
        "episode_count": ep_n,
        "episode_sec": ep_sec,
        "clip_sec": clip_sec_final,
        "clips_per_episode": clips_suggest,  # suggest only
        "clips_per_episode_suggest": clips_suggest,
        "total_sec": total_sec,
        "total_clips_suggest": ep_n * clips_suggest,
        "chapter_count": n_ch,
        "word_count": _novel_word_count(novel),
        "rationale": (
            f"全书 {n_ch} 章规划为 {ep_n} 集；每集约 {ep_sec}s；"
            f"片数/单片秒数/提示词由导演按集时长规划（参考约 {clips_suggest} 片×{clip_sec_final}s，勿写死）"
        ),
    }


def build_episode_ledger(novel: dict, plan: dict) -> list[dict]:
    """Deterministic 分集账本：按章均匀映射到集（不依赖 LLM）。"""
    ep_n = max(1, int(plan.get("episode_count") or 1))
    ep_sec = int(plan.get("episode_sec") or DEFAULT_EPISODE_SEC)
    clips_ep = int(plan.get("clips_per_episode") or 6)
    c_sec = int(plan.get("clip_sec") or DEFAULT_CLIP_SEC)
    chs = [
        c
        for c in (novel.get("chapters") or [])
        if (c.get("text") or c.get("draft") or "").strip()
    ]
    if not chs:
        return [
            {
                "index": i,
                "title": f"第{i}集",
                "goal": "推进主线",
                "hook": "",
                "chapters": [],
                "target_sec": ep_sec,
                "clips_suggest": clips_ep,
                "clip_sec": c_sec,
            }
            for i in range(1, ep_n + 1)
        ]
    ledger: list[dict] = []
    for i in range(1, ep_n + 1):
        # chapters whose mapped episode == i
        mapped = []
        for j, ch in enumerate(chs, start=1):
            ep = min(ep_n, max(1, math.ceil(j * ep_n / len(chs))))
            if ep == i:
                mapped.append(int(ch.get("number") or j))
        title = ""
        if mapped:
            first = next((c for c in chs if int(c.get("number") or 0) == mapped[0]), None)
            title = (first or {}).get("title") or f"第{mapped[0]}章起"
        ledger.append(
            {
                "index": i,
                "title": f"第{i}集 · {title}" if title else f"第{i}集",
                "goal": f"覆盖第{mapped[0]}–{mapped[-1]}章" if mapped else "推进主线",
                "hook": "集尾留钩" if i < ep_n else "闭环收束",
                "chapters": mapped,
                "target_sec": ep_sec,
                "clips_suggest": clips_ep,
                "clip_sec": c_sec,
            }
        )
    return ledger


def normalize_bg_key(location: str | None) -> str:
    key = (location or "主场景").strip() or "主场景"
    safe = "".join(c for c in key if c.isalnum() or c in "_-·") or "scene"
    return safe[:48]


def _clip_text(novel: dict, limit: int = 12000) -> str:
    from app.video.novel_cast import novel_bible_text

    parts = []
    for ch in novel.get("chapters") or []:
        body = (ch.get("text") or ch.get("draft") or "").strip()
        if not body:
            continue
        parts.append(f"## 第{ch.get('number')}章 {ch.get('title') or ''}\n{body}")
    text = "\n\n".join(parts)
    meta = novel.get("meta") or {}
    head = (
        f"书名：{meta.get('title') or ''}\n题材：{meta.get('topic') or ''}\n风格：{meta.get('style') or ''}\n\n"
        f"{novel_bible_text(novel)}\n\n"
    )
    return head + text[:limit]


NO_LOCAL_MODEL_MSG = (
    "未检测到本地大模型（Qwen），无法进行智能剧情提炼。请在设置中配置模型，或连接 11434 端口。"
)


class LocalModelUnavailable(RuntimeError):
    """集解析所需的本地大模型不可用，或模型没有产出可用大纲/资产。"""


class CrewLLM:
    def __init__(self, llm_factory: Callable[[str], LocalLLM]) -> None:
        self._llm_factory = llm_factory
        # 5 核心视频 Agent 之一；设置后把该 Agent 挂载的全部 skill .md 注入 system
        self.agent_name: str = ""

    def ask_json(
        self,
        prompt: str,
        *,
        role: str = "write",
        temperature: float = 0.4,
        agent: str | None = None,
    ) -> dict:
        from app.contextkit import clock_block

        llm = self._llm_factory(role)
        skill_block = ""
        agent_name = agent or self.agent_name
        if agent_name:
            try:
                from app.agents.video_matrix import agent_skill_block

                skill_block = agent_skill_block(agent_name)
            except Exception:
                skill_block = ""
        messages = [
            {
                "role": "system",
                "content": (
                    "你是短剧视频剧组中的专职成员（剧本提取师 script_extractor／视觉翻译官 vision_translator／分镜导演 shot_director／执行剧组 video_crew／终审导演 chief_reviewer）。只输出一个 JSON 对象，不要 Markdown。"
                    "内容简体中文；禁止乱码；禁止输出 <think> 或思考过程。"
                    "写分镜/片提示必须含：视觉细节（姿态/站位/环境/光影）+ 景别 + 运镜；禁止空壳短句（如仅「中景」「对话」）。"
                    "【今天】以【今天 = Asia/Shanghai 真实日期】为准；禁止把当前年说成 2023。"
                    "涉及时事/趋势/外部事实必须依据【检索摘要】/search_web，勿整段照抄。"
                    f"\n{clock_block()}"
                    + (f"\n\n【{agent_name} 技能说明】\n{skill_block}" if skill_block else "")
                ),
            },
            {"role": "user", "content": prompt},
        ]
        try:
            return llm.chat_json(messages, temperature=temperature)
        except (LLMError, RuntimeError, Exception):
            return {}


def _ground(prompt: str, novel: dict | None, *, kind: str, note: str = "") -> str:
    """Attach clock + search_web brief for video crew prompts."""
    from app.searchkit import ground_prompt, novel_research_query

    q = novel_research_query(novel, kind=kind, note=note)
    return ground_prompt(prompt, query=q, store=None, force_web=True)


def _fallback_scenes(novel: dict, *, episode_target: int = 1) -> list[dict]:
    from app.video.novel_cast import character_bible

    cast0 = [c.get("name") for c in character_bible(novel) if c.get("name")][:3] or ["主角"]
    chs = [
        c
        for c in (novel.get("chapters") or [])
        if (c.get("text") or c.get("draft") or "").strip()
    ]
    ep_n = max(1, min(MAX_EPISODES, int(episode_target or 1)))
    if not chs:
        base = [
            ("开端", "冲突开始", "紧张", "push_in"),
            ("加压", "压力升级", "压迫", "push_in"),
            ("收束", "结局兑现", "释然", "pull_out"),
        ]
        out = []
        for i, (title, action, emotion, move) in enumerate(base, start=1):
            ep = min(ep_n, max(1, math.ceil(i * ep_n / len(base))))
            out.append(
                {
                    "id": f"SC{i:02d}",
                    "episode": ep,
                    "title": title,
                    "location": "主场景",
                    "cast": cast0[:1] if i > 1 else cast0,
                    "action": action,
                    "dialogue_beats": [title],
                    "emotion": emotion,
                    "framing": "中景" if i == 1 else ("近景" if i == 2 else "全景"),
                    "suggested_move": move,
                    "shot_count": 1,
                    "target_sec": 10,
                    "source_refs": [],
                }
            )
        return out
    out = []
    for i, ch in enumerate(chs, start=1):
        ep = min(ep_n, max(1, math.ceil(i * ep_n / len(chs))))
        body = (ch.get("text") or ch.get("draft") or "").strip()
        out.append(
            {
                "id": f"SC{i:02d}",
                "episode": ep,
                "title": ch.get("title") or f"第{ch.get('number') or i}章",
                "location": "主场景",
                "cast": cast0,
                "action": body[:120] or "剧情推进",
                "dialogue_beats": ["推进对白"],
                "emotion": "推进",
                "framing": "中景",
                "suggested_move": "push_in" if i < len(chs) else "pull_out",
                "shot_count": 1,
                "target_sec": 10,
                "source_refs": [{"chapter": ch.get("number") or i, "quote_hint": ""}],
            }
        )
    return out


def assign_scenes_to_episodes(scenes: list[dict], episode_target: int, novel: dict | None = None) -> list[dict]:
    """Ensure every scene has episode 1..N; prefer explicit / chapter refs, else contiguous split."""
    if not scenes:
        return scenes
    ep_n = max(1, min(MAX_EPISODES, int(episode_target or 1)))
    # Prefer source_refs.chapter → episode buckets by chapter order
    ch_nums = []
    for sc in scenes:
        refs = sc.get("source_refs") or []
        ch = None
        for r in refs:
            if isinstance(r, dict) and r.get("chapter") is not None:
                try:
                    ch = int(r.get("chapter"))
                except (TypeError, ValueError):
                    ch = None
                if ch:
                    break
        ch_nums.append(ch)
    for i, sc in enumerate(scenes):
        raw = sc.get("episode") or sc.get("ep") or sc.get("episode_index")
        try:
            ep = int(raw) if raw is not None else 0
        except (TypeError, ValueError):
            ep = 0
        if 1 <= ep <= ep_n:
            sc["episode"] = ep
            continue
        ch = ch_nums[i]
        if ch and novel:
            n_ch = max(1, chapter_count(novel))
            sc["episode"] = min(ep_n, max(1, math.ceil(int(ch) * ep_n / n_ch)))
        else:
            sc["episode"] = min(ep_n, max(1, math.ceil((i + 1) * ep_n / len(scenes))))
    return scenes


def normalize_purify_scenes(data: dict, *, episode_target: int | None = None, novel: dict | None = None) -> dict:
    """Ensure scenes[] is primary; sync beats[]；按目标集数打 episode。"""
    from app.video.camera import normalize_move
    from app.video.face_lock import normalize_clip_sec

    scenes = list(data.get("scenes") or [])
    beats = list(data.get("beats") or [])
    if not scenes and beats:
        for i, b in enumerate(beats, start=1):
            sid = b.get("id") or f"SC{i:02d}"
            if not str(sid).startswith("SC"):
                sid = f"SC{i:02d}"
            scenes.append(
                {
                    "id": sid,
                    "episode": b.get("episode") or b.get("ep") or 0,
                    "title": b.get("title") or "",
                    "location": b.get("location") or "",
                    "cast": list(b.get("cast") or []),
                    "action": b.get("action") or "",
                    "dialogue_beats": list(b.get("dialogue_beats") or []),
                    "emotion": b.get("emotion") or "",
                    "framing": b.get("framing") or b.get("camera") or "中景",
                    "suggested_move": b.get("suggested_move") or b.get("movement") or "static",
                    "shot_count": int(b.get("shot_count") or 1),
                    "target_sec": b.get("target_sec") or b.get("approx_sec") or 10,
                    "source_refs": list(b.get("source_refs") or []),
                }
            )
    if not scenes:
        return data

    ep_target = int(
        episode_target
        or data.get("episode_count_suggest")
        or data.get("episode_count_target")
        or 1
    )
    ep_target = max(1, min(MAX_EPISODES, ep_target))
    assign_scenes_to_episodes(scenes, ep_target, novel)
    used = sorted({int(sc.get("episode") or 1) for sc in scenes})
    # If target>1 but all scenes collapsed to ep1, force contiguous split
    if ep_target > 1 and used == [1]:
        for i, sc in enumerate(scenes):
            sc["episode"] = min(ep_target, max(1, math.ceil((i + 1) * ep_target / len(scenes))))
        used = sorted({int(sc.get("episode") or 1) for sc in scenes})
    data["episode_count_suggest"] = max(ep_target, max(used) if used else 1)
    data["episode_count_target"] = ep_target

    synced_beats = []
    for i, sc in enumerate(scenes):
        sid = sc.get("id") or f"SC{i+1:02d}"
        sc["id"] = sid
        n = max(1, min(12, int(sc.get("shot_count") or 1)))
        sc["shot_count"] = n
        # 场景总时长 ≈ n × 单镜（单镜 4–8s）；场景总时长本身不夹到单镜上限
        try:
            sec = float(sc.get("target_sec") or sc.get("approx_sec") or 0)
        except (TypeError, ValueError):
            sec = 0.0
        if sec <= 0:
            sec = float(n * DEFAULT_CLIP_SEC)
        if sec > n * 8:
            # 单镜不得超过 8 秒 → 增加镜数
            n = max(n, min(12, math.ceil(sec / 8)))
            sc["shot_count"] = n
        if sec < n * 4:
            sec = float(n * 4)
        sc["target_sec"] = sec
        sc["approx_sec"] = sec  # legacy alias
        sc["suggested_move"] = normalize_move(sc.get("suggested_move") or sc.get("movement") or "static")
        if not sc.get("framing"):
            sc["framing"] = sc.get("camera") if isinstance(sc.get("camera"), str) else "中景"
        sc["episode"] = int(sc.get("episode") or 1)
        synced_beats.append(
            {
                "id": sid,
                "episode": sc["episode"],
                "title": sc.get("title") or "",
                "location": sc.get("location") or "",
                "cast": list(sc.get("cast") or []),
                "action": sc.get("action") or "",
                "dialogue_beats": list(sc.get("dialogue_beats") or []),
                "emotion": sc.get("emotion") or "",
                "camera": sc.get("framing") or "中景",
                "framing": sc.get("framing") or "中景",
                "suggested_move": sc.get("suggested_move"),
                "shot_count": n,
                "approx_sec": sec,
                "target_sec": sec,
                "source_refs": list(sc.get("source_refs") or []),
            }
        )

    data["scenes"] = scenes
    data["beats"] = synced_beats
    total = sum(int(s.get("target_sec") or 10) for s in scenes)
    dur = data.setdefault("duration", {})
    dur.setdefault("total_sec_suggest", total)
    dur["avg_beat_sec"] = normalize_clip_sec(dur.get("avg_beat_sec") or dur.get("clip_sec_default") or 10)
    dur["clip_sec_default"] = DEFAULT_CLIP_SEC
    dur["scene_count"] = len(scenes)
    dur["episode_count"] = data["episode_count_suggest"]
    dur.setdefault("rationale", "按场景规划；单镜约10秒，场景时长≈镜数×单镜；按章/场拆多集")
    return data


def _novel_brief_for_outline(novel: dict, *, head_chars: int = 180) -> str:
    """大纲用短摘要：分析摘要/章节标题/章首几句，禁止塞全文。"""
    meta = novel.get("meta") or {}
    analysis = novel.get("novel_analysis") or {}
    if not analysis and isinstance(novel.get("video"), dict):
        analysis = (novel.get("video") or {}).get("novel_analysis") or {}
    summary = analysis.get("summary") if isinstance(analysis, dict) else {}
    if not isinstance(summary, dict):
        summary = {}
    parts = [
        f"书名：{meta.get('title') or ''}",
        f"题材：{meta.get('topic') or meta.get('theme') or ''}",
        f"风格：{meta.get('style') or ''}",
        f"一句话：{summary.get('logline') or meta.get('logline') or meta.get('synopsis') or ''}",
        f"主题：{summary.get('theme') or meta.get('theme') or ''}",
    ]
    # 若有人物/地点粗清单，只给名字作参考（不替代大纲提资产）
    chars = analysis.get("characters") if isinstance(analysis, dict) else None
    if isinstance(chars, list) and chars:
        names = []
        for c in chars[:12]:
            if isinstance(c, dict) and c.get("name"):
                names.append(str(c.get("name")))
            elif isinstance(c, str) and c.strip():
                names.append(c.strip())
        if names:
            parts.append("已知角色名（仅供参考）：" + "、".join(names))
    locs = analysis.get("locations") if isinstance(analysis, dict) else None
    if isinstance(locs, list) and locs:
        lnames = []
        for loc in locs[:12]:
            if isinstance(loc, dict) and loc.get("name"):
                lnames.append(str(loc.get("name")))
            elif isinstance(loc, str) and loc.strip():
                lnames.append(loc.strip())
        if lnames:
            parts.append("已知场景名（仅供参考）：" + "、".join(lnames))
    chapter_lines = []
    for j, ch in enumerate(novel.get("chapters") or [], start=1):
        n = ch.get("number") or j
        title = (ch.get("title") or "").strip()
        body = (ch.get("text") or ch.get("draft") or "").strip().replace("\n", " ")
        head = body[:head_chars]
        chapter_lines.append(f"第{n}章 {title}｜开头：{head}")
    # 控制篇幅：最多约 80 章行，再截断总长
    if len(chapter_lines) > 80:
        chapter_lines = chapter_lines[:40] + ["…（中间章节省略）…"] + chapter_lines[-39:]
    parts.append("章节目录与开头：\n" + "\n".join(chapter_lines))
    text = "\n".join(parts)
    return text[:12000]


def plan_episode_outline(
    crew: "CrewLLM",
    novel: dict,
    *,
    episode_count: int,
    episode_sec: int,
    note: str = "",
) -> dict:
    """集解析第一步：按目标集数生成分集大纲（planning Skill）。不拆镜头、不提路人。"""
    ep_n = max(1, min(MAX_EPISODES, int(episode_count)))
    ep_sec = max(30, min(600, int(episode_sec)))
    director_note = (note or "").strip()
    note_block = (
        f"\n人工导演意见（优先落实，但仍须输出恰好 {ep_n} 集）：\n{director_note}\n"
        if director_note
        else ""
    )
    brief = _novel_brief_for_outline(novel)
    prompt = f"""你是一个爆款短剧编剧。现在有一部小说，你需要将其改编为 {ep_n} 集，每集 {ep_sec} 秒的短剧。请根据这个容量，提取核心爽点，输出 {ep_n} 集的标题与剧情摘要。

硬性约束：
- 集数必须恰好为 {ep_n}，每集 target_sec 默认 {ep_sec}（可微调但总和≈{ep_n * ep_sec}）。
- 只输出宏观大纲：title、summary、core_conflict、hook、chapters（覆盖章节号）。
- 禁止输出镜头列表、shot_count、单镜秒数、Face_ID、引擎调度。
- 禁止把全文当输入；下面只给章节标题与很短的章首，请据此规划。
{note_block}
素材（摘要级，非全文）：
{brief}

输出 JSON：
{{
  "logline": "",
  "style_brief": "",
  "episodes": [
    {{
      "index": 1,
      "title": "",
      "target_sec": {ep_sec},
      "core_conflict": "",
      "hook": "",
      "chapters": [1],
      "summary": ""
    }}
  ]
}}"""
    data = crew.ask_json(
        _ground(prompt, novel, kind="director", note=director_note),
        temperature=0.45,
        agent="script_extractor",
    ) or {}
    by_idx: dict[int, dict] = {}
    for row in data.get("episodes") or []:
        if not isinstance(row, dict):
            continue
        try:
            idx = int(row.get("index") or 0)
        except (TypeError, ValueError):
            continue
        if idx >= 1:
            by_idx[idx] = row
    # 禁止用章节账本兜底：大纲必须由大模型产出，缺集/空摘要直接中断
    if not by_idx:
        raise LocalModelUnavailable(NO_LOCAL_MODEL_MSG)
    missing = [
        i
        for i in range(1, ep_n + 1)
        if not str((by_idx.get(i) or {}).get("summary") or "").strip()
    ]
    if missing:
        raise LocalModelUnavailable(NO_LOCAL_MODEL_MSG)
    episodes = []
    for i in range(1, ep_n + 1):
        row = by_idx.get(i) or {}
        try:
            t_sec = int(row.get("target_sec") or ep_sec)
        except (TypeError, ValueError):
            t_sec = ep_sec
        episodes.append(
            {
                "index": i,
                "title": str(row.get("title") or f"第{i}集"),
                "target_sec": t_sec,
                "core_conflict": str(row.get("core_conflict") or ""),
                "hook": str(row.get("hook") or ""),
                "chapters": list(row.get("chapters") or []),
                "summary": str(row.get("summary") or ""),
            }
        )
    return {
        "done": True,
        "agent": "script_extractor",
        "episode_count": ep_n,
        "episode_sec": ep_sec,
        "episodes": episodes,
        "logline": str(data.get("logline") or ""),
        "style_brief": str(data.get("style_brief") or ""),
        "llm_used": True,
    }


def extract_global_assets_from_outline(
    crew: "CrewLLM",
    novel: dict,
    outline: dict,
    *,
    note: str = "",
) -> dict:
    """集解析第二步：只从 N 集大纲提取主要角色与主要场景（characters + worldbuilding）。"""
    ep_n = int(outline.get("episode_count") or len(outline.get("episodes") or []) or 1)
    eps = list(outline.get("episodes") or [])
    outline_compact = [
        {
            "index": e.get("index"),
            "title": e.get("title"),
            "summary": e.get("summary"),
            "core_conflict": e.get("core_conflict"),
            "hook": e.get("hook"),
        }
        for e in eps
        if isinstance(e, dict)
    ]
    prompt = f"""请阅读上述生成的 {ep_n} 集大纲。提取出全剧中出现的所有主要角色和主要场景。输出为 JSON，角色需包含外貌特征描述。

硬性：
- 只要主要角色和主要场景（通常主角约 3～8 人，主场景约 5～15 个）。
- 不要从原文里把路人甲（卖包子的老王、出租车司机、一闪而过的群众）全提出来；没有外貌戏份的龙套一律省略。
- 角色字段：name、role、gender、age_range、appearance（中文外貌）、description_en（英文外貌，供 Flux 定妆，例如 "A young man wearing gold-rimmed glasses, short black hair"）、clothing、voice_hint。
- description_en 必须是纯英文外貌描述，不要中文，不要留空（有外貌戏份的主要角色都要写）。
- 场景字段：name、visual、lighting、time_of_day。
- 禁止输出分集镜头表。

{ep_n} 集大纲：
{json.dumps(outline_compact, ensure_ascii=False)[:8000]}

书名：{(novel.get('meta') or {}).get('title') or ''}
logline：{outline.get('logline') or ''}

输出 JSON：
{{
  "logline": "",
  "style_brief": "",
  "characters": [
    {{"name": "", "role": "主角", "gender": "", "age_range": "", "appearance": "", "description_en": "A young woman with long black hair, oval face", "clothing": "", "voice_hint": ""}}
  ],
  "locations": [
    {{"name": "", "visual": "", "lighting": "", "time_of_day": ""}}
  ]
}}"""
    data = crew.ask_json(
        _ground(prompt, novel, kind="director", note=(note or "").strip()),
        temperature=0.35,
        agent="script_extractor",
    ) or {}
    characters = []
    for c in data.get("characters") or []:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or "").strip()
        if not name:
            continue
        characters.append(
            {
                "name": name,
                "role": str(c.get("role") or ""),
                "gender": str(c.get("gender") or ""),
                "age_range": str(c.get("age_range") or ""),
                "appearance": str(c.get("appearance") or c.get("look") or ""),
                "description_en": str(c.get("description_en") or c.get("appearance_en") or "").strip(),
                "clothing": str(c.get("clothing") or ""),
                "voice_hint": str(c.get("voice_hint") or ""),
            }
        )
    locations = []
    for loc in data.get("locations") or data.get("scenes") or []:
        if isinstance(loc, str) and loc.strip():
            locations.append({"name": loc.strip(), "visual": loc.strip(), "lighting": "", "time_of_day": ""})
            continue
        if not isinstance(loc, dict):
            continue
        name = str(loc.get("name") or loc.get("location") or "").strip()
        if not name:
            continue
        locations.append(
            {
                "name": name,
                "visual": str(loc.get("visual") or loc.get("description") or name),
                "lighting": str(loc.get("lighting") or ""),
                "time_of_day": str(loc.get("time_of_day") or ""),
            }
        )
    # 禁止硬兜底（小说人设 / 「主场景」）：模型完全没返回资产时中断；
    # 只返回了部分清单（如只有角色没有场景）时保留模型结果。
    if not characters and not locations:
        raise LocalModelUnavailable(NO_LOCAL_MODEL_MSG)
    return {
        "logline": str(data.get("logline") or outline.get("logline") or ""),
        "style_brief": str(data.get("style_brief") or outline.get("style_brief") or ""),
        "characters": characters[:12],
        "locations": locations[:20],
        "llm_used": bool(data.get("characters") or data.get("locations")),
    }


_SENT_END = "。！？!?"
_CLOSERS = "”’」』）)》\"'"
_LEVEL_CHAPTER = 3
_LEVEL_PARAGRAPH = 2
_LEVEL_SENTENCE = 1


def _split_paragraphs(text: str) -> list[str]:
    """按换行切段；返回的段落首尾相接可还原原文。"""
    parts = re.split(r"(\n+)", text)
    paras: list[str] = []
    for k in range(0, len(parts), 2):
        piece = parts[k] + (parts[k + 1] if k + 1 < len(parts) else "")
        if piece:
            paras.append(piece)
    return paras


def _split_sentences(par: str) -> list[str]:
    """按 。！？!? 切句，句末后紧跟的引号/括号归入前一句；无标点时整段为一句。"""
    out: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(par)
    while i < n:
        ch = par[i]
        buf.append(ch)
        i += 1
        if ch in _SENT_END:
            while i < n and par[i] in _SENT_END:
                buf.append(par[i])
                i += 1
            while i < n and par[i] in _CLOSERS:
                buf.append(par[i])
                i += 1
            out.append("".join(buf))
            buf = []
    if buf:
        if out and not "".join(buf).strip():
            out[-1] += "".join(buf)
        else:
            out.append("".join(buf))
    return out


def _source_units(chapters: list[dict]) -> list[dict]:
    """把原文拆成最小单元（句子），每个单元带其后边界等级：3=章末 2=段末 1=句末。"""
    units: list[dict] = []
    for ci, ch in enumerate(chapters):
        paras = _split_paragraphs(ch["text"])
        for pi, par in enumerate(paras):
            sents = _split_sentences(par)
            for si, s in enumerate(sents):
                if si < len(sents) - 1:
                    lvl = _LEVEL_SENTENCE
                elif pi < len(paras) - 1:
                    lvl = _LEVEL_PARAGRAPH
                else:
                    lvl = _LEVEL_CHAPTER
                units.append(
                    {"text": s, "level": lvl, "chapter": ci, "weight": len(s.strip())}
                )
    return units


def _choose_cuts(units: list[dict], ep_n: int) -> list[int]:
    """选 ep_n-1 个切点。优先章界，其次段界，最后句界；只在更高等级边界不够分时才降级。
    同一等级内选最接近均分字数的位置。返回每个切点后第一集之后的单元下标（切点=该下标之前）。"""
    m = len(units)
    if ep_n <= 1 or m == 0:
        return []
    cuts_needed = ep_n - 1
    cum = [0]
    for u in units:
        cum.append(cum[-1] + u["weight"])
    total = cum[-1]
    pool: list[int] = []
    for lvl in (_LEVEL_CHAPTER, _LEVEL_PARAGRAPH, _LEVEL_SENTENCE):
        pool = [p for p in range(1, m) if units[p - 1]["level"] >= lvl]
        if len(pool) >= cuts_needed:
            break
    # 可用边界少于需要的切点数：用完所有边界，部分集允许为空（不能劈开句子）
    cuts_needed = min(cuts_needed, len(pool))
    chosen: list[int] = []
    prev = 0
    for k in range(1, cuts_needed + 1):
        target = total * k / ep_n
        remaining_after = cuts_needed - k
        best = None
        for idx, p in enumerate(pool):
            if p <= prev:
                continue
            # 后面还要留够剩余切点
            if len(pool) - idx - 1 < remaining_after:
                break
            dist = abs(cum[p] - target)
            key = (dist, -units[p - 1]["level"])
            if best is None or key < best[0]:
                best = (key, p)
        if best is None:
            break
        chosen.append(best[1])
        prev = best[1]
    return chosen


def _outline_hint_groups(chapters: list[dict], by_outline: dict[int, dict], ep_n: int) -> list[int] | None:
    """大纲 chapters 提示可用时，返回每章所属集（长度=章数）；不可用返回 None。
    可用条件：章数 ≥ 集数；提示按原文顺序、不重叠、不重复；每集至少分到一章。"""
    if len(chapters) < ep_n:
        return None
    pos_by_num: dict[int, int] = {}
    for idx, ch in enumerate(chapters):
        pos_by_num.setdefault(ch["number"], idx)
    owner: dict[int, int] = {}
    hinted = False
    last_pos = -1
    for i in range(1, ep_n + 1):
        row = by_outline.get(i) or {}
        nums = []
        for x in row.get("chapters") or []:
            try:
                nums.append(int(x))
            except (TypeError, ValueError):
                continue
        positions = []
        for num in nums:
            if num not in pos_by_num:
                continue
            p = pos_by_num[num]
            if p in owner:
                return None  # 同一章被多集声明 → 提示不可用
            positions.append(p)
        if not positions:
            return None  # 有集没拿到提示 → 不用提示
        hinted = True
        positions.sort()
        if positions[0] <= last_pos:
            return None  # 顺序错乱
        # 同一集内部必须连续
        if positions[-1] - positions[0] != len(positions) - 1:
            return None
        for p in positions:
            owner[p] = i
        last_pos = positions[-1]
    if not hinted:
        return None
    # 未声明的章：归入前一章所在集（开头的归入第一集）
    result: list[int] = []
    cur = None
    first_owned = next((owner[p] for p in range(len(chapters)) if p in owner), 1)
    for p in range(len(chapters)):
        if p in owner:
            cur = owner[p]
        result.append(cur if cur is not None else first_owned)
    if set(result) != set(range(1, ep_n + 1)):
        return None
    return result


def assign_source_text_to_episodes(novel: dict, outline_episodes: list[dict], ep_n: int) -> list[dict]:
    """集解析第三步：按大纲 N 集把原文切成 N 份（不调用模型）。

    边界优先级：章节 > 段落换行 > 句子（。！？!? 及随后的引号）。绝不在句子中间切开；
    切不开时宁可某一集更长。章数少于集数时，在大章内部按段落/句子边界继续切，
    只要有足够的完整句子就不让某一集为空。原文按顺序连续分配，不重复、不遗漏。
    """
    ep_n = max(1, min(MAX_EPISODES, int(ep_n)))
    chapters = []
    for j, ch in enumerate(novel.get("chapters") or [], start=1):
        body = (ch.get("text") or ch.get("draft") or "").strip()
        if not body:
            continue
        chapters.append(
            {
                "number": int(ch.get("number") or j),
                "title": ch.get("title") or "",
                "text": body,
                "synthetic": False,
            }
        )
    if not chapters:
        meta = novel.get("meta") or {}
        blob = str(meta.get("synopsis") or meta.get("topic") or novel.get("synopsis") or "").strip()
        if blob:
            chapters.append({"number": 1, "title": "", "text": blob, "synthetic": True})
    by_outline = {int(e.get("index") or 0): e for e in (outline_episodes or []) if isinstance(e, dict)}

    pieces: dict[int, list[dict]] = {i: [] for i in range(1, ep_n + 1)}
    if chapters:
        units = _source_units(chapters)
        hint = _outline_hint_groups(chapters, by_outline, ep_n)
        groups: list[list[dict]] = []
        if hint is not None:
            cur_ep = hint[0]
            bucket: list[dict] = []
            for u in units:
                e = hint[u["chapter"]]
                if e != cur_ep and bucket:
                    groups.append(bucket)
                    bucket = []
                cur_ep = e
                bucket.append(u)
            if bucket:
                groups.append(bucket)
        else:
            cuts = _choose_cuts(units, ep_n)
            start = 0
            for c in cuts + [len(units)]:
                groups.append(units[start:c])
                start = c
        # groups 按顺序对应各集；若边界不足，后面的集为空
        for gi, g in enumerate(groups):
            if gi + 1 > ep_n:
                break
            pieces[gi + 1] = g

    out = []
    for i in range(1, ep_n + 1):
        row = dict(by_outline.get(i) or {})
        segs: list[dict] = []
        for u in pieces.get(i) or []:
            ch = chapters[u["chapter"]]
            if segs and segs[-1]["_ci"] == u["chapter"]:
                segs[-1]["text"] += u["text"]
            else:
                segs.append(
                    {
                        "_ci": u["chapter"],
                        "number": ch["number"],
                        "title": ch.get("title") or "",
                        "text": u["text"],
                        "synthetic": ch.get("synthetic", False),
                    }
                )
        blocks = []
        for s in segs:
            body = s["text"].strip()
            if s["synthetic"]:
                blocks.append(body)
            else:
                blocks.append(f"## 第{s['number']}章 {s['title']}\n{body}")
        source_text = "\n\n".join(blocks)
        ch_nums: list[int] = []
        for s in segs:
            if not s["synthetic"] and s["number"] not in ch_nums:
                ch_nums.append(s["number"])
        row.update(
            {
                "index": i,
                "title": row.get("title") or f"第{i}集",
                "chapters": ch_nums,
                "source_text": source_text,
                "source_char_count": len(source_text),
            }
        )
        out.append(row)
    return out


def director_purify(
    crew: CrewLLM,
    novel: dict,
    *,
    episode_target: int | None = None,
    episode_sec: int | None = None,
    clip_sec: int | None = None,
    note: str = "",
) -> dict:
    """提纯：只锁定用户集数/单集时长规划。不分集大纲（大纲在集解析完成）。"""
    plan = compute_episode_plan(
        novel,
        episode_count=episode_target,
        episode_sec=episode_sec,
        clip_sec=clip_sec,
    )
    ep_n = int(plan["episode_count"])
    ep_sec = int(plan["episode_sec"])
    c_sec = int(plan["clip_sec"])
    clips_ep = int(plan["clips_per_episode"])
    total_sec = int(plan["total_sec"])
    director_note = (note or "").strip()
    meta = novel.get("meta") or {}
    out = {
        "logline": meta.get("logline") or meta.get("synopsis") or meta.get("topic") or "",
        "style_brief": meta.get("style") or "",
        "episode_count_suggest": ep_n,
        "episode_count_target": ep_n,
        "episode_sec": ep_sec,
        "clips_per_episode": clips_ep,
        "clips_per_episode_suggest": clips_ep,
        "characters": [],
        "locations": [],
        "scenes": [],
        "beats": [],
        "episode_plan": plan,
        "episode_ledger": build_episode_ledger(novel, plan),
        "purify_steps": {
            "plan_saved": True,
            "outline": False,
            "assets_from_outline": False,
            "source_text_split": False,
        },
        "duration": {
            "total_sec_suggest": total_sec,
            "total_sec_min": max(30, total_sec - ep_sec),
            "total_sec_max": total_sec + ep_sec,
            "episode_sec": ep_sec,
            "avg_beat_sec": c_sec,
            "clip_sec_default": c_sec,
            "clips_per_episode": clips_ep,
            "tts_pace": "normal",
            "rationale": f"用户选定 {ep_n} 集×{ep_sec}s；大纲与主资产在下一步「集解析」生成",
        },
        "payoff": "",
    }
    if director_note:
        out["director_note"] = director_note
    return out


def run_episode_parse_steps(
    crew: CrewLLM,
    novel: dict,
    *,
    episode_target: int | None = None,
    episode_sec: int | None = None,
    clip_sec: int | None = None,
    note: str = "",
) -> dict:
    """集解析三步：①大纲 ②从大纲提主要角色/场景 ③原文切成 N 份。"""
    plan = compute_episode_plan(
        novel,
        episode_count=episode_target,
        episode_sec=episode_sec,
        clip_sec=clip_sec,
    )
    ep_n = int(plan["episode_count"])
    ep_sec = int(plan["episode_sec"])
    c_sec = int(plan["clip_sec"])
    clips_ep = int(plan["clips_per_episode"])
    director_note = (note or "").strip()

    outline = plan_episode_outline(
        crew, novel, episode_count=ep_n, episode_sec=ep_sec, note=director_note
    )
    assets = extract_global_assets_from_outline(crew, novel, outline, note=director_note)
    outline_eps = assign_source_text_to_episodes(novel, outline.get("episodes") or [], ep_n)
    outline["episodes"] = outline_eps
    outline["done"] = True

    scenes = []
    for i, loc in enumerate(assets.get("locations") or [], start=1):
        name = loc.get("name") or f"场景{i}"
        scenes.append(
            {
                "id": f"SC{i:02d}",
                "episode": 0,
                "title": name,
                "location": name,
                "bg_key": normalize_bg_key(name),
                "cast": [c.get("name") for c in (assets.get("characters") or [])[:3] if c.get("name")],
                "action": loc.get("visual") or name,
                "dialogue_beats": [],
                "emotion": "",
                "framing": "全景",
                "suggested_move": "static",
                "shot_count": 0,
                "target_sec": 0,
                "visual": loc.get("visual") or "",
                "lighting": loc.get("lighting") or "",
                "time_of_day": loc.get("time_of_day") or "",
                "source_refs": [],
            }
        )
    characters = list(assets.get("characters") or [])
    ledger = []
    for e in outline_eps:
        ledger.append(
            {
                "index": e.get("index"),
                "title": e.get("title"),
                "goal": e.get("core_conflict") or e.get("summary") or "",
                "hook": e.get("hook") or "",
                "chapters": list(e.get("chapters") or []),
                "target_sec": int(e.get("target_sec") or ep_sec),
                "clips_suggest": clips_ep,
                "clip_sec": c_sec,
                "summary": e.get("summary") or "",
                "source_char_count": int(e.get("source_char_count") or 0),
            }
        )
    return {
        "episode_outline": outline,
        "episode_plan": plan,
        "episode_ledger": ledger,
        "characters": characters,
        "locations": list(assets.get("locations") or []),
        "scenes": scenes,
        "logline": assets.get("logline") or outline.get("logline") or "",
        "style_brief": assets.get("style_brief") or outline.get("style_brief") or "",
        "episode_count": ep_n,
        "episode_sec": ep_sec,
        "purify_steps": {
            "outline": True,
            "assets_from_outline": True,
            "source_text_split": True,
            "outline_llm": bool(outline.get("llm_used")),
            "assets_llm": bool(assets.get("llm_used")),
        },
        "payoff": (outline_eps[-1].get("hook") if outline_eps else "") or "闭环",
    }



def script_review(crew: CrewLLM, purify: dict) -> dict:
    prompt = f"""你是提纯审核。检查场次表是否可拍、有无漏主线、时长是否合理、有无违规。
场次：{json.dumps(purify, ensure_ascii=False)[:8000]}
输出 JSON：{{"pass": true, "notes": "", "risks": [], "fix_duration": true}}"""
    data = crew.ask_json(prompt, role="review", temperature=0.2, agent="script_extractor")
    if not data:
        data = {"pass": True, "notes": "自动放行（审核模型不可用，请人确认）", "risks": [], "fix_duration": True}
    data["pass"] = bool(data.get("pass", True))
    return data


def build_screenplay(
    purify: dict,
    *,
    plan: dict | None = None,
    ledger: list[dict] | None = None,
) -> dict:
    """小说提纯 → 可见视频剧本：集 → 场 → 片（台词/画面/时长）。"""
    from app.video.face_lock import normalize_clip_sec

    plan = plan or purify.get("episode_plan") or {}
    ledger = list(ledger or purify.get("episode_ledger") or [])
    scenes = _scenes_from_purify(purify)
    ep_n = max(
        1,
        int(
            plan.get("episode_count")
            or purify.get("episode_count_suggest")
            or (max((int(s.get("episode") or 1) for s in scenes), default=1))
        ),
    )
    clip_sec_default = normalize_clip_sec(plan.get("clip_sec") or purify.get("duration", {}).get("clip_sec_default") or 10)
    by_ep: dict[int, list[dict]] = {i: [] for i in range(1, ep_n + 1)}
    for sc in scenes:
        try:
            ep = int(sc.get("episode") or 1)
        except (TypeError, ValueError):
            ep = 1
        ep = min(ep_n, max(1, ep))
        by_ep[ep].append(sc)

    ledger_by = {int(e.get("index") or 0): e for e in ledger}
    episodes_out: list[dict] = []
    total_clips = 0
    for ei in range(1, ep_n + 1):
        meta = ledger_by.get(ei) or {}
        ep_scenes = []
        ep_clip_n = 0
        ep_sec = 0.0
        for sc in by_ep.get(ei) or []:
            sid = sc.get("id") or f"SC{len(ep_scenes)+1:02d}"
            # 片数跟导演 shot_count / 场时长走，不写死 3
            n = max(1, min(12, int(sc.get("shot_count") or 0)))
            scene_sec = float(sc.get("target_sec") or sc.get("approx_sec") or 0)
            if n <= 0 and scene_sec > 0:
                n = max(1, min(12, round(scene_sec / max(4, clip_sec_default))))
            n = max(1, n)
            if scene_sec <= 0:
                scene_sec = float(n * clip_sec_default)
            per = normalize_clip_sec(scene_sec / n)
            dialogues = list(sc.get("dialogue_beats") or [])
            action = str(sc.get("action") or "")
            clips = []
            for i in range(n):
                sec = per
                if i == n - 1:
                    sec = normalize_clip_sec(max(per, scene_sec - per * (n - 1)))
                dlg = dialogues[i] if i < len(dialogues) else ("；".join(dialogues) if dialogues and i == 0 else "")
                visual = action if i == 0 else (f"{action}（续）" if action else sc.get("title") or "")
                if n > 1:
                    visual = f"{visual} · 镜{i+1}/{n}".strip(" ·")
                clips.append(
                    {
                        "id": f"{sid}_{i+1:02d}",
                        "ord": i + 1,
                        "dialogue": dlg,
                        "visual": visual,
                        "action": action if i == 0 else "",
                        "emotion": sc.get("emotion") or "",
                        "framing": sc.get("framing") or ("近景" if i == n - 1 else "中景"),
                        "suggested_move": sc.get("suggested_move") or "static",
                        "cast": list(sc.get("cast") or []),
                        "location": sc.get("location") or "",
                        "bg_key": sc.get("bg_key") or normalize_bg_key(sc.get("location")),
                        "bg_image": sc.get("bg_image") or "",
                        "target_sec": sec,
                        "note": "",
                    }
                )
                ep_sec += sec
                ep_clip_n += 1
                total_clips += 1
            ep_scenes.append(
                {
                    "id": sid,
                    "title": sc.get("title") or sid,
                    "location": sc.get("location") or "",
                    "cast": list(sc.get("cast") or []),
                    "emotion": sc.get("emotion") or "",
                    "target_sec": scene_sec,
                    "clips": clips,
                }
            )
        episodes_out.append(
            {
                "index": ei,
                "title": meta.get("title") or f"第{ei}集",
                "goal": meta.get("goal") or "",
                "hook": meta.get("hook") or "",
                "target_sec": float(meta.get("target_sec") or plan.get("episode_sec") or ep_sec or 60),
                "clip_count": ep_clip_n,
                "scenes": ep_scenes,
            }
        )
    return {
        "format": "video_screenplay",
        "logline": purify.get("logline") or "",
        "style_brief": purify.get("style_brief") or "",
        "episode_count": ep_n,
        "clip_count": total_clips,
        "episode_sec": int(plan.get("episode_sec") or 60),
        "clip_sec": clip_sec_default,
        "episodes": episodes_out,
    }


def shots_from_screenplay(screenplay: dict) -> list[dict]:
    """Flatten screenplay clips → crew shots (for queue / render)."""
    from app.video.face_lock import normalize_clip_sec

    shots: list[dict] = []
    for ep in screenplay.get("episodes") or []:
        ep_i = int(ep.get("index") or 0)
        for sc in ep.get("scenes") or []:
            sid = sc.get("id") or "SC01"
            for cl in sc.get("clips") or []:
                visual = (cl.get("visual") or cl.get("action") or sc.get("title") or "").strip()
                dialogue = (cl.get("dialogue") or "").strip()
                prompt = visual
                if dialogue:
                    prompt = f"{visual}. Dialogue: {dialogue}" if visual else f"Dialogue: {dialogue}"
                shot = {
                    "scene_id": sid,
                    "beat_id": sid,
                    "shot_id": cl.get("id") or f"{sid}_{len(shots)+1:02d}",
                    "episode": ep_i,
                    "framing": cl.get("framing") or "中景",
                    "movement": cl.get("suggested_move") or "static",
                    "suggested_move": cl.get("suggested_move") or "static",
                    "cast": list(cl.get("cast") or sc.get("cast") or []),
                    "location": cl.get("location") or sc.get("location") or "",
                    "bg_key": cl.get("bg_key") or "",
                    "bg_image": cl.get("bg_image") or "",
                    "emotion": cl.get("emotion") or sc.get("emotion") or "",
                    "prompt": prompt,
                    "dialogue": dialogue,
                    "visual": visual,
                    "target_sec": normalize_clip_sec(cl.get("target_sec") or 10),
                    "screenplay_note": cl.get("note") or "",
                }
                from app.video.prompt_expand import expand_shot_inplace, prompt_too_short

                if prompt_too_short(shot.get("prompt") or shot.get("visual")):
                    expand_shot_inplace(shot, force=True)
                shots.append(shot)
    return shots


def rewrite_screenplay_clip(crew: CrewLLM, clip: dict, *, note: str, scene: dict | None = None) -> dict:
    """Apply optional human note to rewrite one screenplay clip's visual/dialogue."""
    suggestion = (note or "").strip() or "请润色本镜画面与台词，使更可拍、人物一致、时长合理。"
    base = dict(clip)
    sc = scene or {}
    prompt = f"""你是短剧编剧。按人工意见改写这一镜的画面与台词（保持可拍、时长合理）。
场次：{sc.get('id') or ''} {sc.get('title') or ''} · 地点 {sc.get('location') or ''}
原画面：{clip.get('visual') or ''}
原台词：{clip.get('dialogue') or ''}
原时长秒：{clip.get('target_sec') or 10}
出场：{clip.get('cast') or sc.get('cast') or []}
人工意见：{suggestion}

输出 JSON：{{"visual":"", "dialogue":"", "emotion":"", "framing":"", "target_sec":10, "note":""}}"""
    data = crew.ask_json(prompt, temperature=0.55, agent="shot_director")
    if not data:
        base["note"] = suggestion
        base["visual"] = f"{base.get('visual') or ''}（改：{suggestion[:80]}）".strip()
        return base
    for k in ("visual", "dialogue", "emotion", "framing"):
        if data.get(k):
            base[k] = data.get(k)
    if data.get("target_sec"):
        from app.video.face_lock import normalize_clip_sec

        base["target_sec"] = normalize_clip_sec(data.get("target_sec"))
    base["note"] = suggestion
    return base


def densify_screenplay_episode(
    episode: dict,
    *,
    clips_target: int | None = None,
    clip_sec: float | int | None = None,
    episode_sec: float | int | None = None,
    crew: CrewLLM | None = None,
    note: str = "",
) -> dict:
    """按本集时长请导演 Agent 重规划场次/片数/秒数/提示词（不写死片数）。"""
    from app.video.face_lock import normalize_clip_sec
    from app.video.prompt_expand import expand_shot_inplace, prompt_needs_cinematic

    ep = dict(episode)
    ep_sec = int(episode_sec or ep.get("target_sec") or 60)
    ep_sec = max(30, min(600, ep_sec))
    c_sec = normalize_clip_sec(clip_sec or 10)
    # clips_target 仅参考；真正片数由导演 Agent 按 ep_sec 决定
    hint_n = int(clips_target or 0) or None
    suggestion = (note or "").strip() or (
        f"按本集时长 {ep_sec} 秒，由你决定场次数、片数、每片秒数与画面/台词提示词；"
        "单片 4～8 秒；画面含构图/光影/动作/人物并加厚；禁止整集只 1 场 1 片。"
    )

    flat: list[tuple[dict, dict]] = []
    for sc in ep.get("scenes") or []:
        for cl in sc.get("clips") or []:
            flat.append((sc, cl))

    if crew is not None:
        try:
            densified = _llm_densify_episode(
                crew,
                ep,
                clips_hint=hint_n,
                clip_sec=c_sec,
                episode_sec=ep_sec,
                note=suggestion,
            )
            got = sum(len(s.get("clips") or []) for s in (densified or {}).get("scenes") or [])
            if densified and got >= 2:
                densified["rewrite_note"] = suggestion
                densified["rewrite_clips"] = got
                densified["densified"] = True
                densified["planned_by"] = "director_agent"
                return densified
        except Exception:
            pass

    # 规则兜底：仅当导演不可用；片数随集时长估算（仍非写死 6）
    n_fallback = max(2, min(12, round(ep_sec / max(8, c_sec))))
    base_sc = dict((ep.get("scenes") or [{}])[0] or {})
    base_cl = dict(flat[0][1]) if flat else {}
    action = str(
        base_cl.get("visual") or base_cl.get("action") or base_sc.get("title") or ep.get("title") or "推进主线"
    ).strip()
    dlg = str(base_cl.get("dialogue") or "").strip()
    import re

    dlg_bits = [x.strip() for x in re.split(r"[。！？!?；;\n]+", dlg) if x.strip()]
    if not dlg_bits and dlg:
        dlg_bits = [dlg]
    cast = list(base_cl.get("cast") or base_sc.get("cast") or [])
    loc = base_cl.get("location") or base_sc.get("location") or ""
    framing_cycle = ["远景", "中景", "中近景", "近景", "中景", "特写"]
    move_cycle = ["static", "push_in", "static", "pan_right", "pull_out", "orbit_slow"]

    n_scenes = 2 if n_fallback >= 4 else 1
    per_scene = [n_fallback // n_scenes] * n_scenes
    for i in range(n_fallback % n_scenes):
        per_scene[i] += 1

    scenes_out: list[dict] = []
    ord_global = 0
    for si, n_clips in enumerate(per_scene):
        sid = f"SC{si+1:02d}"
        clips_out = []
        for i in range(n_clips):
            ord_global += 1
            phase = f"节拍{ord_global}/{n_fallback}"
            vis = (
                f"{action} · {phase}。"
                f"构图以{framing_cycle[(ord_global-1) % len(framing_cycle)]}为主，"
                f"人物站位清晰，动作可读，自然光影层次。"
            )
            bit = dlg_bits[(ord_global - 1) % len(dlg_bits)] if dlg_bits else ""
            dlg_i = bit or (f"（{phase}，动作推进）" if ord_global > 1 else "")
            cl = {
                "id": f"{sid}_{i+1:02d}",
                "ord": i + 1,
                "dialogue": dlg_i,
                "visual": vis,
                "action": action if i == 0 else "",
                "emotion": base_cl.get("emotion") or base_sc.get("emotion") or "",
                "framing": framing_cycle[(ord_global - 1) % len(framing_cycle)],
                "suggested_move": move_cycle[(ord_global - 1) % len(move_cycle)],
                "cast": cast,
                "location": loc,
                "bg_key": base_cl.get("bg_key") or base_sc.get("bg_key") or normalize_bg_key(loc),
                "bg_image": base_cl.get("bg_image") or base_sc.get("bg_image") or "",
                "target_sec": c_sec,
                "note": suggestion[:120],
            }
            if prompt_needs_cinematic(cl.get("visual")):
                shot = {
                    "visual": cl["visual"],
                    "dialogue": cl["dialogue"],
                    "framing": cl["framing"],
                    "suggested_move": cl["suggested_move"],
                    "cast": cast,
                    "location": loc,
                    "emotion": cl.get("emotion"),
                }
                expand_shot_inplace(shot, force=True)
                cl["visual"] = shot.get("visual") or cl["visual"]
                cl["prompt"] = shot.get("prompt") or ""
            clips_out.append(cl)
        scenes_out.append(
            {
                "id": sid,
                "title": base_sc.get("title") or ep.get("title") or f"场{si+1}",
                "location": loc,
                "cast": cast,
                "emotion": base_sc.get("emotion") or "",
                "target_sec": float(c_sec) * n_clips,
                "clips": clips_out,
            }
        )

    ep["scenes"] = scenes_out
    ep["clip_count"] = sum(len(s.get("clips") or []) for s in scenes_out)
    ep["target_sec"] = float(ep_sec)
    ep["rewrite_note"] = suggestion
    ep["rewrite_clips"] = ep["clip_count"]
    ep["densified"] = True
    ep["planned_by"] = "rule_fallback"
    return ep


def _llm_densify_episode(
    crew: CrewLLM,
    episode: dict,
    *,
    clips_hint: int | None,
    clip_sec: float,
    episode_sec: int,
    note: str = "",
) -> dict | None:
    """导演 Agent：按集时长自定场次/片数/秒数/提示词（参考 hint，不写死）。"""
    from app.video.face_lock import normalize_clip_sec

    brief = {
        "index": episode.get("index"),
        "title": episode.get("title"),
        "goal": episode.get("goal"),
        "hook": episode.get("hook"),
        "scenes": [],
    }
    for sc in episode.get("scenes") or []:
        brief["scenes"].append(
            {
                "id": sc.get("id"),
                "title": sc.get("title"),
                "location": sc.get("location"),
                "cast": sc.get("cast"),
                "clips": [
                    {
                        "id": cl.get("id"),
                        "visual": (cl.get("visual") or "")[:160],
                        "dialogue": (cl.get("dialogue") or "")[:120],
                        "target_sec": cl.get("target_sec"),
                    }
                    for cl in (sc.get("clips") or [])[:8]
                ],
            }
        )
    hint_line = (
        f"- 参考（非写死）：若单片约 {int(clip_sec)}s，大约 {clips_hint} 片/集——你可按节奏增减\n"
        if clips_hint
        else f"- 参考单片约 {int(clip_sec)} 秒（4～8），片数由你定\n"
    )
    prompt = f"""你是本集导演。按「集时长」规划本集场次、片数、每片秒数与画面/台词提示词。
硬性：
- 本集总时长 ≈ {episode_sec} 秒（所有场 target_sec 之和、所有片 target_sec 之和都应接近此值）
- 片数、场次数、每片秒数由你决定；禁止整集只有 1 场 1 片
{hint_line}- 每片 visual ≥60 字，含构图/景别、光影、人物姿态或动作、环境
- 台词加厚：对话/反应/潜台词；不要整集一句敷衍
人工意见：{note or "无"}
原集摘要：{json.dumps(brief, ensure_ascii=False)[:4500]}

输出 JSON：
{{
  "index": {int(episode.get("index") or 1)},
  "title": {json.dumps(episode.get("title") or f"第{episode.get('index') or 1}集", ensure_ascii=False)},
  "goal": {json.dumps(episode.get("goal") or "", ensure_ascii=False)},
  "hook": {json.dumps(episode.get("hook") or "", ensure_ascii=False)},
  "target_sec": {episode_sec},
  "clips_planned": 0,
  "scenes": [
    {{
      "id": "SC01",
      "title": "",
      "location": "",
      "cast": [],
      "target_sec": 0,
      "clips": [
        {{
          "id": "SC01_01",
          "ord": 1,
          "visual": "",
          "dialogue": "",
          "framing": "中景",
          "suggested_move": "static",
          "emotion": "",
          "cast": [],
          "location": "",
          "target_sec": {int(clip_sec)}
        }}
      ]
    }}
  ]
}}"""
    data = crew.ask_json(prompt, temperature=0.55, agent="shot_director") or {}
    scenes = data.get("scenes") if isinstance(data, dict) else None
    if not isinstance(scenes, list) or not scenes:
        return None
    out = dict(episode)
    out["title"] = data.get("title") or out.get("title")
    out["goal"] = data.get("goal") or out.get("goal")
    out["hook"] = data.get("hook") or out.get("hook")
    out["target_sec"] = float(data.get("target_sec") or episode_sec)
    scenes_out = []
    total = 0
    for si, sc in enumerate(scenes):
        if not isinstance(sc, dict):
            continue
        clips_in = sc.get("clips") if isinstance(sc.get("clips"), list) else []
        if not clips_in:
            continue
        sid = str(sc.get("id") or f"SC{si+1:02d}")
        clips_out = []
        for i, cl in enumerate(clips_in):
            if not isinstance(cl, dict):
                continue
            cid = str(cl.get("id") or f"{sid}_{i+1:02d}")
            clips_out.append(
                {
                    "id": cid,
                    "ord": int(cl.get("ord") or i + 1),
                    "visual": str(cl.get("visual") or "").strip(),
                    "dialogue": str(cl.get("dialogue") or "").strip(),
                    "framing": cl.get("framing") or "中景",
                    "suggested_move": cl.get("suggested_move") or "static",
                    "emotion": cl.get("emotion") or "",
                    "cast": list(cl.get("cast") or sc.get("cast") or []),
                    "location": cl.get("location") or sc.get("location") or "",
                    "bg_key": normalize_bg_key(cl.get("location") or sc.get("location")),
                    "bg_image": "",
                    "target_sec": normalize_clip_sec(cl.get("target_sec") or clip_sec),
                    "note": note[:120] if note else "",
                }
            )
            total += 1
        if not clips_out:
            continue
        scenes_out.append(
            {
                "id": sid,
                "title": sc.get("title") or sid,
                "location": sc.get("location") or "",
                "cast": list(sc.get("cast") or []),
                "emotion": sc.get("emotion") or "",
                "target_sec": float(sc.get("target_sec") or sum(float(c["target_sec"]) for c in clips_out)),
                "clips": clips_out,
            }
        )
    if total < 2:
        return None
    out["scenes"] = scenes_out
    out["clip_count"] = total
    out["clips_planned"] = data.get("clips_planned") or total
    return out


def rewrite_screenplay_episode(
    crew: CrewLLM,
    episode: dict,
    *,
    note: str = "",
    clips_target: int | None = None,
    clip_sec: float | int | None = None,
    episode_sec: float | int | None = None,
    densify: bool = True,
) -> dict:
    """重写本集：导演按集时长重规划片数/秒数/提示词，再必要时润色偏短片。"""
    suggestion = (note or "").strip() or (
        "按本集时长规划场次与片数；画面可拍（构图光影动作人物）、台词加厚；单片 4～8 秒。"
    )
    ep = dict(episode)
    if densify:
        ep = densify_screenplay_episode(
            ep,
            clips_target=clips_target,
            clip_sec=clip_sec,
            episode_sec=episode_sec or ep.get("target_sec"),
            crew=crew,
            note=suggestion,
        )
    scenes_out = []
    rewritten = 0
    for sc in ep.get("scenes") or []:
        sc2 = dict(sc)
        clips_out = []
        for cl in sc2.get("clips") or []:
            vis = str(cl.get("visual") or "")
            if densify and ep.get("densified") and len(vis) >= 60 and (cl.get("dialogue") or "").strip():
                clips_out.append(cl)
            else:
                clips_out.append(rewrite_screenplay_clip(crew, cl, note=suggestion, scene=sc2))
            rewritten += 1
        sc2["clips"] = clips_out
        scenes_out.append(sc2)
    ep["scenes"] = scenes_out
    ep["clip_count"] = sum(len(s.get("clips") or []) for s in scenes_out)
    ep["rewrite_note"] = suggestion
    ep["rewrite_clips"] = rewritten
    return ep


def review_screenplay_episode(
    crew: CrewLLM,
    episode_sp: dict,
    *,
    prod_episode: dict | None = None,
    note: str = "",
) -> dict:
    """审查单集剧本切片：可拍性、时长、人物一致性；可顺带对照生产状态。"""
    prod = prod_episode or {}
    clips_sp = []
    for sc in episode_sp.get("scenes") or []:
        for cl in sc.get("clips") or []:
            clips_sp.append(
                {
                    "id": cl.get("id"),
                    "scene": sc.get("id"),
                    "visual": (cl.get("visual") or "")[:120],
                    "dialogue": (cl.get("dialogue") or "")[:80],
                    "target_sec": cl.get("target_sec"),
                    "cast": cl.get("cast") or sc.get("cast") or [],
                    "framing": cl.get("framing"),
                }
            )
    prod_sum = [
        {
            "id": c.get("id"),
            "status": c.get("status"),
            "sec": (c.get("shot") or {}).get("target_sec"),
        }
        for c in (prod.get("clips") or [])
    ]
    hint = (note or "").strip()
    prompt = f"""你是短剧分集审查。评本集剧本切片质量：
1) 画面是否可拍（构图/动作/光影是否具体）
2) 时长是否合理（单片 4～8s，整集节奏）
3) 人物一致性（出场角色是否连贯）
4) 台词与画面是否匹配
集：{json.dumps({"index": episode_sp.get("index"), "title": episode_sp.get("title"), "clip_count": episode_sp.get("clip_count")}, ensure_ascii=False)}
剧本片：{json.dumps(clips_sp, ensure_ascii=False)[:5000]}
生产状态：{json.dumps(prod_sum, ensure_ascii=False)[:1500]}
人工关注：{hint or "无"}
输出 JSON：{{"pass": true, "score": 0, "notes": "", "issues": [{{"clip_id":"", "severity":"", "severity":""}}], "fix_clips": []}}"""
    data = crew.ask_json(prompt, role="review", temperature=0.2, agent="chief_reviewer") or {}
    if not data:
        short = [c["id"] for c in clips_sp if len(str(c.get("visual") or "")) < 24]
        data = {
            "pass": len(short) == 0 and len(clips_sp) > 0,
            "score": 60 if clips_sp and not short else 40,
            "notes": "规则审：模型不可用" + (f"；画面过短 {short[:6]}" if short else ""),
            "issues": [{"clip_id": cid, "severity": "画面过短", "severity": "high"} for cid in short[:8]],
            "fix_clips": short,
        }
    data["pass"] = bool(data.get("pass", False))
    try:
        data["score"] = max(0, min(100, int(data.get("score") or 0)))
    except (TypeError, ValueError):
        data["score"] = 50 if data["pass"] else 40
    if not isinstance(data.get("issues"), list):
        data["issues"] = []
    if not isinstance(data.get("fix_clips"), list):
        data["fix_clips"] = [i.get("clip_id") for i in data["issues"] if isinstance(i, dict) and i.get("clip_id")]
    data["by"] = "episode_screenplay_review"
    return data


def _scenes_from_purify(purify: dict) -> list[dict]:
    scenes = list(purify.get("scenes") or [])
    if scenes:
        return scenes
    # legacy beats-only
    out = []
    for i, b in enumerate(purify.get("beats") or [], start=1):
        out.append(
            {
                "id": b.get("id") or f"SC{i:02d}",
                "title": b.get("title"),
                "location": b.get("location"),
                "cast": b.get("cast") or [],
                "action": b.get("action"),
                "dialogue_beats": b.get("dialogue_beats") or [],
                "emotion": b.get("emotion"),
                "framing": b.get("framing") or b.get("camera") or "中景",
                "suggested_move": b.get("suggested_move") or "static",
                "shot_count": int(b.get("shot_count") or 1),
                "target_sec": b.get("target_sec") or b.get("approx_sec") or 10,
            }
        )
    return out


def _fallback_shots_from_scenes(scenes: list[dict], *, aspect: str, style_label: str) -> list[dict]:
    from app.video.face_lock import normalize_clip_sec

    shots: list[dict] = []
    for sc in scenes:
        sid = sc.get("id") or "SC01"
        n = max(1, min(12, int(sc.get("shot_count") or 1)))
        scene_sec = float(sc.get("target_sec") or sc.get("approx_sec") or (n * 10))
        per = normalize_clip_sec(scene_sec / n)
        # distribute remainder on last shot
        secs = [per] * n
        rem = int(scene_sec) - int(per) * n
        if rem and n:
            secs[-1] = normalize_clip_sec(secs[-1] + rem)
        move = sc.get("suggested_move") or "static"
        framing = sc.get("framing") or "中景"
        for i in range(n):
            shots.append(
                {
                    "scene_id": sid,
                    "beat_id": sid,
                    "shot_id": f"{sid}_{i+1:02d}",
                    "framing": framing if i == 0 else ("近景" if i == n - 1 else framing),
                    "camera": framing,  # legacy string field = 景别
                    "movement": move,
                    "cast": list(sc.get("cast") or []),
                    "location": sc.get("location") or "",
                    "emotion": sc.get("emotion") or "",
                    "dialogue_beats": list(sc.get("dialogue_beats") or []) if i == 0 else [],
                    "prompt": (
                        f"{aspect} {style_label} cinematic still, "
                        f"{sc.get('action') or sc.get('title') or sid}"
                        + (f", beat {i+1}/{n}" if n > 1 else "")
                    ),
                    "target_sec": secs[i],
                    "suggested_move": move,
                }
            )
    return shots


def write_crew_pack_for_episode(
    crew: CrewLLM,
    novel: dict,
    purify: dict,
    episode: dict,
    *,
    render: dict | None = None,
    asset_manifest: dict | None = None,
) -> dict:
    """切片对镜：只处理单集（大纲+本集原文片段+资产清单），单镜 4–8 秒。"""
    from app.video.novel_cast import character_bible, format_character_block

    rend = render or {}
    aspect = rend.get("aspect") or "16:9"
    style_label = rend.get("style_label") or rend.get("style") or "真人"
    kind_label = rend.get("video_kind_label") or rend.get("video_kind") or "短剧场次"
    chars = character_bible(novel)
    # 优先用提纯锁定的主要角色外貌
    purify_chars = list(purify.get("characters") or [])
    if purify_chars:
        # merge appearance into bible block via synthetic list
        by = {c.get("name"): c for c in chars if c.get("name")}
        for c in purify_chars:
            name = c.get("name")
            if not name:
                continue
            if name in by:
                by[name] = {**by[name], **{k: v for k, v in c.items() if v}}
            else:
                by[name] = c
        chars = list(by.values())
    ep_i = int(episode.get("index") or 1)
    ep_sec = int(episode.get("target_sec") or purify.get("episode_sec") or DEFAULT_EPISODE_SEC)
    source_text = str(episode.get("source_text") or "")[:8000]
    outline_one = {
        "index": ep_i,
        "title": episode.get("title"),
        "target_sec": ep_sec,
        "core_conflict": episode.get("core_conflict") or episode.get("goal") or "",
        "hook": episode.get("hook") or "",
        "summary": episode.get("summary") or "",
        "chapters": list(episode.get("chapters") or []),
    }
    asset_block = (
        "【素材库资产清单】每个镜头必须绑定其中的 face_id / scene_id / voice_id，禁止编造：\n"
        + json.dumps(asset_manifest, ensure_ascii=False)[:3000]
        + "\n"
        if asset_manifest
        else ""
    )
    prompt = f"""你是分镜导演（shot_director）。现在只处理第 {ep_i} 集，把这一集拆成镜头（微观分镜）。
画幅 {aspect} · 视觉风格 {style_label} · 片种 {kind_label}。
硬性：
- 只处理本集，不要重新规划全集数，不要输出其他集的镜头。
- 单镜 4～8 秒（禁止 8～12 秒）。本集总时长约 {ep_sec} 秒，镜头数按总时长÷单镜估算。
- 每个镜头必须绑定资产清单中的 face_id / scene_id（若有）/ voice_id。
- 每个镜头必须输出纯英文 action_desc_en（供 Flux 首帧，禁止中文），例如 "modern office desk, Li Ming sitting in a chair wearing a dress shirt"。
- 如果某句台词字数过多，请拆成两个镜头：一个说话镜头，一个倾听/反应镜头（勿在一句台词中间截断）。
- 每个分镜的切分必须紧凑，严禁生成没有台词且无新动作推进的冗余过渡镜头。
- prompt / visual 可用中文写清姿态/环境/光影/景别/运镜；action_desc_en 必须纯英文且具体。

本集大纲：
{json.dumps(outline_one, ensure_ascii=False)}

本集原文片段（已按集切分，勿索要全文）：
{source_text or '（无原文片段，仅按大纲拆镜）'}

人设：
{format_character_block(chars)}

主要场景（全局）：
{json.dumps(purify.get('locations') or [{'name': s.get('location')} for s in (purify.get('scenes') or [])], ensure_ascii=False)[:2500]}
{asset_block}
输出 JSON：
{{
  "shots": [
    {{
      "scene_id": "E{ep_i:02d}_S01",
      "beat_id": "E{ep_i:02d}_S01",
      "shot_id": "E{ep_i:02d}_01",
      "episode": {ep_i},
      "framing": "中景",
      "movement": "缓推",
      "suggested_move": "push_in",
      "cast": [],
      "location": "",
      "emotion": "",
      "visual": "",
      "prompt": "",
      "action_desc_en": "modern office desk, character sitting in a chair wearing a dress shirt",
      "dialogue": "",
      "target_sec": 6,
      "ambient_sound": ""
    }}
  ]
}}"""
    data = crew.ask_json(_ground(prompt, novel, kind="storyboard"), temperature=0.55, agent="shot_director") or {}
    shots = [s for s in (data.get("shots") or []) if isinstance(s, dict)]
    if not shots:
        from app.video.engine_schedule import AGENT_SLICE_FAIL

        raise RuntimeError(AGENT_SLICE_FAIL)
    from app.video.engine_schedule import split_overlong_shot

    fixed: list[dict] = []
    for sh in shots:
        sh = dict(sh)
        sh["episode"] = ep_i
        if not sh.get("shot_id"):
            sh["shot_id"] = f"E{ep_i:02d}_{len(fixed)+1:02d}"
        # >8s must split (or raise); never clamp with normalize_clip_sec here
        fixed.extend(split_overlong_shot(sh))
    shots = fixed
    from app.video.prompt_en import has_cjk
    from app.video.prompt_expand import expand_shot_inplace, prompt_too_short

    for sh in shots:
        if prompt_too_short(sh.get("prompt") or sh.get("visual")):
            expand_shot_inplace(sh, force=True)
        ade = str(sh.get("action_desc_en") or "").strip()
        if not ade or has_cjk(ade):
            sid = sh.get("shot_id") or "?"
            raise RuntimeError(
                f"镜头 {sid} 缺少纯英文 action_desc_en（禁止用中文词表翻译凑 Flux 提示词），请重试切片。"
            )
    return {
        "episode": ep_i,
        "descriptions": data.get("descriptions") or [],
        "performance": data.get("performance") or [],
        "shots": shots,
        "scene_count": 1,
    }


def write_crew_pack(
    crew: CrewLLM,
    novel: dict,
    purify: dict,
    *,
    render: dict | None = None,
    episode_outline: dict | None = None,
    asset_manifest: dict | None = None,
    episode_index: int | None = None,
    episode: dict | None = None,
) -> dict:
    """描述撰稿 + 表演指导 + 摄影师。

    默认按单集调用（episode_index / episode）；若未指定单集且只有大纲，则拒绝一次吞全集，
    仅在传入 episode 时拆镜。兼容旧调用：若仍有 purify.scenes 场次且无大纲，走旧场景拆镜。
    """
    outline = episode_outline or purify.get("episode_outline") or {}
    outline_eps = list((outline or {}).get("episodes") or [])
    if episode is None and episode_index is not None and outline_eps:
        episode = next((e for e in outline_eps if int(e.get("index") or 0) == int(episode_index)), None)
    if episode is not None:
        return write_crew_pack_for_episode(
            crew,
            novel,
            purify,
            episode,
            render=render,
            asset_manifest=asset_manifest,
        )
    # 兼容：无大纲时按旧场景表一次拆（仅短篇/旧项目）
    scenes = _scenes_from_purify(purify)
    if outline_eps:
        # 有大纲却未指定单集：逐集合并（调用方应改为按集；此处兜底）
        all_shots = []
        desc = []
        perf = []
        for e in outline_eps:
            part = write_crew_pack_for_episode(
                crew, novel, purify, e, render=render, asset_manifest=asset_manifest
            )
            all_shots.extend(part.get("shots") or [])
            desc.extend(part.get("descriptions") or [])
            perf.extend(part.get("performance") or [])
        return {
            "descriptions": desc,
            "performance": perf,
            "shots": all_shots,
            "scene_count": len(outline_eps),
            "scenes": scenes,
            "per_episode": True,
        }
    from app.video.novel_cast import character_bible, format_character_block

    rend = render or {}
    aspect = rend.get("aspect") or "16:9"
    style_label = rend.get("style_label") or rend.get("style") or "真人"
    kind_label = rend.get("video_kind_label") or rend.get("video_kind") or "短剧场次"
    chars = character_bible(novel)
    asset_block = (
        "【素材库资产清单】每个镜头必须绑定其中的 face_id / scene_id / voice_id，禁止编造：\n"
        + json.dumps(asset_manifest, ensure_ascii=False)[:3000]
        + "\n"
        if asset_manifest
        else ""
    )
    prompt = f"""你是分镜导演（shot_director）。按场景拆镜、定时长。画幅 {aspect} · 视觉风格 {style_label} · 片种 {kind_label}。
【硬约束】以场景为单位拆镜：每个 scene 拆 shot_count 镜（1～3），该场所有镜 target_sec 之和 ≈ 场景 target_sec。
单镜 4～8 秒（禁止 8～12 秒）。prompt 必须写明角色外貌/身份（用人设），并带上「{style_label}」「{aspect}」。
景别写在 framing；movement / suggested_move 写运镜（运镜 Agent 稍后细化机器参数）。
【硬约束·提示词】每镜 prompt 必须 ≥80 字，且同时写清：①视觉（姿态/站位/环境/光影）②景别 ③运镜意图；禁止只写「中景」「对话」等空壳。

人设：
{format_character_block(chars)}

书讯：{(novel.get('meta') or {})}
场景表：{json.dumps(scenes, ensure_ascii=False)[:7500]}
{asset_block}
输出 JSON：
{{
  "descriptions": [{{"scene_id": "SC01", "beat_id": "SC01", "visual": "", "prompt": "", "negative": ""}}],
  "performance": [{{"scene_id": "SC01", "beat_id": "SC01", "emotion": "", "blocking": "", "eyeline": ""}}],
  "shots": [
    {{
      "scene_id": "SC01",
      "beat_id": "SC01",
      "shot_id": "SC01_01",
      "framing": "中景",
      "movement": "缓推",
      "suggested_move": "push_in",
      "cast": [],
      "location": "",
      "emotion": "",
      "visual": "中文画面描述（姿态/环境/光影）",
      "prompt": "完整可拍提示（含景别+运镜，≥80字）",
      "target_sec": 6,
      "ambient_sound": "环境音，如 雨声/叹气"
    }}
  ]
}}"""
    data = crew.ask_json(_ground(prompt, novel, kind="storyboard"), temperature=0.55, agent="shot_director") or {}
    if not data.get("shots"):
        from app.video.engine_schedule import AGENT_SLICE_FAIL

        raise RuntimeError(AGENT_SLICE_FAIL)

    from app.video.engine_schedule import split_overlong_shot
    from app.video.prompt_expand import expand_shot_inplace, prompt_too_short

    by_scene = {s.get("id"): s for s in scenes if s.get("id")}
    fixed: list[dict] = []
    for sh in data.get("shots") or []:
        sh = dict(sh)
        sid = sh.get("scene_id") or sh.get("beat_id")
        if sid and not sh.get("scene_id"):
            sh["scene_id"] = sid
        if sid and not sh.get("beat_id"):
            sh["beat_id"] = sid
        sc = by_scene.get(sid) or {}
        if sh.get("target_sec") in (None, "", 0, "0"):
            sh["target_sec"] = sc.get("target_sec") or DEFAULT_CLIP_SEC
        if not sh.get("cast"):
            sh["cast"] = list(sc.get("cast") or [])
        if not sh.get("location"):
            sh["location"] = sc.get("location") or ""
        if not sh.get("framing"):
            framing = sh.get("camera") if isinstance(sh.get("camera"), str) else (sc.get("framing") or "中景")
            sh["framing"] = framing
        if not sh.get("suggested_move"):
            sh["suggested_move"] = sh.get("movement") or sc.get("suggested_move") or "static"
        if not sh.get("emotion"):
            sh["emotion"] = sc.get("emotion") or ""
        for piece in split_overlong_shot(sh):
            if prompt_too_short(piece.get("prompt") or piece.get("visual")):
                expand_shot_inplace(piece, force=True)
            fixed.append(piece)
    data["shots"] = fixed
    data["scene_count"] = len(scenes)
    data["scenes"] = scenes
    return data



def plan_camera_moves(crew: CrewLLM, purify: dict, shots: list[dict]) -> list[dict]:
    """运镜 Agent：按场景为每镜写 camera 参数（失败则规则兜底）。"""
    from app.video.camera import enrich_shots_with_camera

    scenes = _scenes_from_purify(purify)
    prompt = f"""你是运镜 Agent。按场景为每镜选定运镜，写入 camera 机器字段；note 写清运镜意图（逼近眼神/揭示空间等），勿留空。
同场多镜要有节奏变化。不要改 shot_id / scene_id / cast。

场景：{json.dumps(scenes, ensure_ascii=False)[:4000]}
分镜：{json.dumps(shots, ensure_ascii=False)[:6000]}

输出 JSON：
{{
  "shots": [
    {{
      "shot_id": "SC01_01",
      "scene_id": "SC01",
      "movement": "缓推",
      "camera": {{"move": "push_in", "intensity": 0.55, "note": "逼近眼神", "motion_bucket_id": 120}}
    }}
  ]
}}
move 仅限：static|push_in|pull_out|pan_left|pan_right|tilt_up|tilt_down|orbit_slow；intensity 0.25～1.0。"""
    data = crew.ask_json(prompt, temperature=0.35, agent="video_crew")
    plans = list((data or {}).get("shots") or [])
    return enrich_shots_with_camera(shots, plans)


def plan_creative(crew: CrewLLM, novel: dict, purify: dict, *, render: dict | None = None) -> dict:
    """创意 Agent：卖点/钩子/片种包装。"""
    rend = render or {}
    kind = rend.get("video_kind") or rend.get("video_kind_label") or "short_drama"
    style = rend.get("style_label") or rend.get("style") or "真人"
    aspect = rend.get("aspect") or "16:9"
    scenes = _scenes_from_purify(purify)
    prompt = f"""你是创意 Agent。为短视频做卖点与钩子包装（不改人设姓名）。
片种：{kind} · 风格：{style} · 画幅：{aspect}
书名：{(novel.get('meta') or {}).get('title') or ''}
logline：{purify.get('logline') or ''}
场景数：{len(scenes)} · 前两场：{json.dumps(scenes[:2], ensure_ascii=False)[:2000]}

输出 JSON：
{{
  "video_kind": "{kind}",
  "hook": "",
  "cold_open": "",
  "selling_points": [],
  "payoff_promise": "",
  "title_options": [],
  "cover_line": "",
  "pacing": "medium",
  "highlight_shot_ids": [],
  "platform_notes": ""
}}"""
    data = crew.ask_json(_ground(prompt, novel, kind="creative"), temperature=0.55, agent="script_extractor")
    if not data:
        title = (novel.get("meta") or {}).get("title") or "短篇"
        data = {
            "video_kind": kind,
            "hook": purify.get("logline") or title,
            "cold_open": (scenes[0].get("action") if scenes else "") or "冲突开场",
            "selling_points": [purify.get("payoff") or "情绪闭环", f"{style}·{aspect}"],
            "payoff_promise": purify.get("payoff") or "看完有交代",
            "title_options": [title],
            "cover_line": purify.get("logline") or title,
            "pacing": "medium",
            "highlight_shot_ids": [],
            "platform_notes": f"画幅 {aspect}",
        }
    data.setdefault("video_kind", kind)
    data.setdefault("selling_points", [])
    data.setdefault("title_options", [])
    data.setdefault("highlight_shot_ids", [])
    return data


def plan_aesthetic(
    crew: CrewLLM,
    novel: dict,
    purify: dict,
    shots: list[dict],
    *,
    render: dict | None = None,
) -> dict:
    """审美 Agent：调色构图风格一致 + 审片提示词质量 → 写入 style_suffix；短提示标需扩写。"""
    from app.video.prompt_expand import expand_shot_inplace, prompt_too_short

    rend = render or {}
    aspect = rend.get("aspect") or "16:9"
    style = rend.get("style_label") or rend.get("style") or "真人"
    shot_summary = [
        {
            "shot_id": s.get("shot_id"),
            "framing": s.get("framing"),
            "move": s.get("suggested_move") or s.get("movement"),
            "prompt": (s.get("prompt") or s.get("visual") or "")[:160],
            "short": prompt_too_short(s.get("prompt") or s.get("visual")),
        }
        for s in (shots or [])[:16]
    ]
    prompt = f"""你是审美 Agent。做两件事：①定全片调色/构图/风格一致性；②审核每镜提示词是否可拍（须含视觉细节+景别+运镜）。
画幅 {aspect} · 风格 {style} · style_brief：{purify.get('style_brief') or ''}
分镜摘要（short=true 表示提示过短）：{json.dumps(shot_summary, ensure_ascii=False)}

输出 JSON：
{{
  "palette": {{"primary": "", "secondary": "", "accent": "", "avoid": []}},
  "grade": {{"temperature": "neutral", "contrast": "medium", "look": ""}},
  "composition": {{"aspect": "{aspect}", "rule": "三分法", "headroom": "normal"}},
  "style_suffix": "cinematic, coherent grade, {style}",
  "negative_suffix": "watermark, text, different face, oversaturated",
  "consistency_rules": [],
  "prompt_review": {{
    "pass": true,
    "notes": "",
    "short_shot_ids": [],
    "expand_shot_ids": []
  }},
  "per_shot": [{{"shot_id": "SC01_01", "note": "", "prompt_ok": true, "need_expand": false}}]
}}
规则：prompt 过短或缺景别/运镜 → need_expand=true 并列入 expand_shot_ids；全部可拍才 pass=true。"""
    # 审美审提示用 review 角色（面板 review_model = novel-qwen / 32B）
    data = crew.ask_json(_ground(prompt, novel, kind="storyboard"), role="review", temperature=0.35, agent="vision_translator")
    if not data:
        data = {
            "palette": {"primary": "amber", "secondary": "teal", "accent": "skin", "avoid": ["neon purple"]},
            "grade": {"temperature": "warm" if "真人" in style else "neutral", "contrast": "medium", "look": style},
            "composition": {"aspect": aspect, "rule": "三分法", "headroom": "normal"},
            "style_suffix": f"coherent cinematic grade, {style}, {aspect}",
            "negative_suffix": "watermark, subtitle, different face, oversaturated, messy composition",
            "consistency_rules": ["同角色服饰色不跳", "同场景光源方向一致"],
            "prompt_review": {"pass": True, "notes": "规则兜底", "short_shot_ids": [], "expand_shot_ids": []},
            "per_shot": [],
        }
    data.setdefault("style_suffix", f"{style}, {aspect}")
    data.setdefault("negative_suffix", "watermark, different face")
    data.setdefault("consistency_rules", [])
    data.setdefault("per_shot", [])
    # 把 grade/palette 压进 style_suffix，确保下游分镜/成片吃到调色
    from app.video.look_bind import aesthetic_prompt_bits

    packed = aesthetic_prompt_bits(data)
    if packed and packed not in str(data.get("style_suffix") or ""):
        data["style_suffix"] = packed
    pr = dict(data.get("prompt_review") or {})
    # 本地再扫一遍短提示，并入 expand 名单
    short_ids = []
    for s in shots or []:
        if prompt_too_short(s.get("prompt") or s.get("visual")):
            sid = s.get("shot_id") or ""
            if sid:
                short_ids.append(sid)
    expand_ids = list(dict.fromkeys(list(pr.get("expand_shot_ids") or []) + list(pr.get("short_shot_ids") or []) + short_ids))
    pr["short_shot_ids"] = short_ids
    pr["expand_shot_ids"] = expand_ids
    # 短提示自动扩写后再审；仍短则 pass=false（入队前挡下）
    expanded_n = 0
    for sh in shots or []:
        sid = sh.get("shot_id")
        if sid in expand_ids or prompt_too_short(sh.get("prompt") or sh.get("visual")):
            expand_shot_inplace(sh, force=True)
            expanded_n += 1
    still_short = [
        s.get("shot_id")
        for s in (shots or [])
        if s.get("shot_id") and prompt_too_short(s.get("prompt") or s.get("visual"))
    ]
    pr["still_short_ids"] = still_short
    pr["auto_expanded"] = expanded_n
    if still_short:
        pr["pass"] = False
        pr["notes"] = (str(pr.get("notes") or "").strip() + f" · 仍过短：{still_short[:8]}").strip(" ·")
    elif pr.get("pass") is None:
        pr["pass"] = True
    else:
        pr["pass"] = bool(pr.get("pass")) if not still_short else False
        if expanded_n and pr.get("pass"):
            pr["notes"] = (str(pr.get("notes") or "").strip() + f" · 已自动扩写 {expanded_n} 镜").strip(" ·")
    data["prompt_review"] = pr
    # stamp onto shots
    by_id = {p.get("shot_id"): p for p in (data.get("per_shot") or []) if p.get("shot_id")}
    for sh in shots or []:
        sid = sh.get("shot_id")
        note = (by_id.get(sid) or {}).get("note") or ""
        need = sid in expand_ids or bool((by_id.get(sid) or {}).get("need_expand"))
        sh["aesthetic"] = {
            "style_suffix": data.get("style_suffix"),
            "negative_suffix": data.get("negative_suffix"),
            "note": note,
            "grade": data.get("grade"),
            "palette": data.get("palette"),
            "prompt_ok": not prompt_too_short(sh.get("prompt") or sh.get("visual")),
            "need_expand": need,
            "review_pass": bool(pr.get("pass")),
        }
        if data.get("style_suffix") and sh.get("prompt"):
            if data["style_suffix"] not in str(sh["prompt"]):
                sh["prompt"] = f"{sh['prompt']}, {data['style_suffix']}"
    return data


def build_locks(crew: CrewLLM, novel: dict, purify: dict, *, render: dict | None = None) -> dict:
    from app.video.face_lock import harden_locks
    from app.video.novel_cast import character_bible, format_character_block, seed_locks_from_novel

    rend = render or {}
    aspect = rend.get("aspect") or "16:9"
    style_id = rend.get("style") or "live"
    style_label = rend.get("style_label") or style_id
    bible = character_bible(novel)
    prompt = f"""你是定妆/美术指导。根据小说人设与场次建立风格与角色/场景 lock。
画幅 {aspect} · 视觉风格 {style_label}。
人设（必须沿用姓名与外貌/身份）：
{format_character_block(bible)}
场景地点：{json.dumps(list({s.get('location') for s in (_scenes_from_purify(purify))}), ensure_ascii=False)}
风格简述：{purify.get('style_brief') or (novel.get('meta') or {}).get('style')}
输出 JSON：
{{
  "style": {{"seed": "seed-xxx", "palette": "", "lens": "35mm", "medium": "{style_label}", "aspect": "{aspect}", "visual_style": "{style_id}", "face_lock_policy": "strict", "ip_adapter_required": true}},
  "characters": [{{"name": "", "face_id": "face_xxx", "appearance": "", "wardrobe": [], "props": [], "do_not": ["随意改脸", "换脸"], "ref_prompt": "正面平光头肩定妆", "ip_adapter": {{"enabled": true, "weight": 0.38, "ref_only_weight": 0.38, "faceid_weight": 0.55, "model": "ip-adapter-sdxl"}}}}],
  "locations": [{{"id": "L1", "name": "", "mood": "", "ref_prompt": ""}}]
}}
硬约束：每个角色必须有稳定且互不相同的 face_id（格式 face_姓名，禁止 face_xxx）；
ref_prompt 必须强制写出性别/年龄/发型（从人设推断）；禁止变脸/改名/发型串人/复用同图。"""
    data = crew.ask_json(_ground(prompt, novel, kind="cast"), temperature=0.45, agent="vision_translator")
    from app.video.novel_cast import prepare_character_lock

    if not data.get("characters"):
        data = seed_locks_from_novel(novel, style=style_id, aspect=aspect)
    else:
        # merge appearance from bible when LLM omitted; always enrich traits
        by = {c.get("name"): c for c in bible if c.get("name")}
        enriched = []
        for ch in data.get("characters") or []:
            src = by.get(ch.get("name") or "") or {}
            merged = dict(src)
            merged.update({k: v for k, v in ch.items() if v not in (None, "", [])})
            enriched.append(
                prepare_character_lock(merged, novel, style_label=style_label, aspect=aspect)
            )
        data["characters"] = enriched
        st = dict(data.get("style") or {})
        st["aspect"] = aspect
        st["visual_style"] = style_id
        st["medium"] = style_label
        data["style"] = st
    # final pass: every lock char gets novel-forced traits + unique seed
    data["characters"] = [
        prepare_character_lock(ch, novel, style_label=style_label, aspect=aspect)
        for ch in (data.get("characters") or [])
    ]
    # merge aesthetic pack if caller attached on purify
    aes = (purify.get("aesthetic") or {}) if isinstance(purify, dict) else {}
    if aes:
        st = dict(data.get("style") or {})
        if aes.get("palette"):
            st["palette"] = aes["palette"]
        if aes.get("grade"):
            st["grade"] = aes["grade"]
        if aes.get("style_suffix"):
            st["style_suffix"] = aes["style_suffix"]
        if aes.get("negative_suffix"):
            st["negative_suffix"] = aes["negative_suffix"]
        if aes.get("consistency_rules"):
            st["consistency_rules"] = aes["consistency_rules"]
        data["style"] = st
    return harden_locks(data)


def _normalize_review(data: dict | None, *, default_rework: str) -> dict:
    out = dict(data or {})
    out["pass"] = bool(out.get("pass", True))
    out.setdefault("notes", "")
    out.setdefault("feedback", out.get("notes") or "")
    step = str(out.get("rework_step") or default_rework).strip()
    allowed = {"storyboard", "tts", "render", "assemble"}
    out["rework_step"] = step if step in allowed else default_rework
    if out.get("rework_clips") is not None and not isinstance(out.get("rework_clips"), list):
        out["rework_clips"] = []
    return out


def image_review(crew: CrewLLM, shot: dict, path: str, *, face_gate_result: dict | None = None) -> dict:
    prompt = f"""你是生图审核 Agent。检查构图、与描述一致、**是否变脸**。
不通过时给出 rework_step=storyboard 与 feedback（给分镜重绘的意见）。
镜头：{json.dumps(shot, ensure_ascii=False)[:2000]}
文件：{path}
锁脸闸：{json.dumps(face_gate_result or {}, ensure_ascii=False)[:1500]}
输出 JSON：{{"pass": true, "face_ok": true, "notes": "", "rework_step": "storyboard", "feedback": ""}}"""
    data = crew.ask_json(prompt, role="review", temperature=0.1, agent="chief_reviewer")
    if not data:
        data = {"pass": True, "face_ok": True, "notes": "文案审占位", "rework_step": "storyboard", "feedback": ""}
    data = _normalize_review(data, default_rework="storyboard")
    if face_gate_result is not None and not face_gate_result.get("pass"):
        data["pass"] = False
        data["face_ok"] = False
        data["rework_step"] = "storyboard"
        gate_note = face_gate_result.get("notes") or "变脸硬闸"
        data["notes"] = (data.get("notes") or "") + " · 变脸硬闸：" + gate_note
        data["feedback"] = data.get("feedback") or f"保持同一 face_id/参考图重绘：{gate_note}"
        data["face_gate"] = face_gate_result
    else:
        data["face_ok"] = bool(data.get("face_ok", data.get("pass")))
    return data


def tts_review(crew: CrewLLM, clip: dict, shot: dict) -> dict:
    prompt = f"""你是配音审核 Agent。检查 TTS 是否贴对白要点、时长是否贴近 target_sec。
不通过 → rework_step=tts，并写 feedback。
镜头：{json.dumps(shot, ensure_ascii=False)[:1500]}
片：{json.dumps({k: clip.get(k) for k in ('id','status','assets','reviews')}, ensure_ascii=False)[:1500]}
输出 JSON：{{"pass": true, "notes": "", "rework_step": "tts", "feedback": ""}}"""
    data = crew.ask_json(prompt, role="review", temperature=0.1, agent="chief_reviewer")
    if not data:
        data = {"pass": True, "notes": "配音审占位放行", "rework_step": "tts", "feedback": ""}
    return _normalize_review(data, default_rework="tts")


def clip_review(crew: CrewLLM, clip: dict, *, face_gate_result: dict | None = None) -> dict:
    prompt = f"""你是成片审核 Agent。检查单片能否进合集；变脸则 pass=false。
按问题选 rework_step：脸/构图→storyboard；声音→tts；运镜/成片→render。写清 feedback。
片信息：{json.dumps(clip, ensure_ascii=False)[:2200]}
锁脸闸：{json.dumps(face_gate_result or {}, ensure_ascii=False)[:1500]}
输出 JSON：{{"pass": true, "face_ok": true, "notes": "", "rework_step": "render", "feedback": ""}}"""
    data = crew.ask_json(prompt, role="review", temperature=0.1, agent="chief_reviewer")
    if not data:
        data = {"pass": True, "face_ok": True, "notes": "成片审占位", "rework_step": "render", "feedback": ""}
    data = _normalize_review(data, default_rework="render")
    if face_gate_result is not None and not face_gate_result.get("pass"):
        data["pass"] = False
        data["face_ok"] = False
        data["rework_step"] = "storyboard"
        gate_note = face_gate_result.get("notes") or "变脸硬闸"
        data["notes"] = (data.get("notes") or "") + " · 变脸硬闸：" + gate_note
        data["feedback"] = data.get("feedback") or f"锁脸失败，重绘分镜：{gate_note}"
        data["face_gate"] = face_gate_result
    else:
        data["face_ok"] = bool(data.get("face_ok", data.get("pass")))
    return data


def episode_review(crew: CrewLLM, episode: dict, *, assemble_meta: dict | None = None) -> dict:
    clips = episode.get("clips") or []
    summary = [
        {
            "id": c.get("id"),
            "status": c.get("status"),
            "movement": (c.get("shot") or {}).get("movement"),
            "target_sec": (c.get("shot") or {}).get("target_sec"),
        }
        for c in clips
    ]
    prompt = f"""你是合集审核 Agent。检查本集是否可导出：片是否都 approved、合集是否完整、节奏是否断档。
不通过时：rework_step=assemble（仅重合成）或 storyboard/render（点名 rework_clips）。
集：{json.dumps({'index': episode.get('index'), 'title': episode.get('title'), 'assemble': episode.get('assemble')}, ensure_ascii=False)}
片摘要：{json.dumps(summary, ensure_ascii=False)[:3000]}
合集元数据：{json.dumps(assemble_meta or {}, ensure_ascii=False)[:1000]}
输出 JSON：{{"pass": true, "notes": "", "rework_step": "assemble", "rework_clips": [], "feedback": ""}}"""
    data = crew.ask_json(prompt, role="review", temperature=0.1, agent="chief_reviewer")
    if not data:
        # rule fallback: all clips approved + assemble path present
        missing = [c.get("id") for c in clips if c.get("status") != "approved"]
        ok = not missing and bool(episode.get("assemble"))
        data = {
            "pass": ok,
            "notes": "合集规则审放行" if ok else f"未通过片或不完整：{missing}",
            "rework_step": "assemble" if not missing else "render",
            "rework_clips": missing,
            "feedback": "" if ok else "请重跑未通过片后再合集",
        }
    data = _normalize_review(data, default_rework="assemble")
    if not isinstance(data.get("rework_clips"), list):
        data["rework_clips"] = []
    return data

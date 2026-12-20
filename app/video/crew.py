"""Crew text agents for short-story → video (LLM via novel-qwen)."""

from __future__ import annotations

import json
import math
import re
import threading
from typing import Any, Callable

from app.llm import LLMError, LocalLLM

MAX_EPISODES = 200
DEFAULT_EPISODE_SEC = 60
DEFAULT_CLIP_SEC = 4  # 单镜 3–5 秒（默认 4）
CLIP_SEC_MIN = 3
CLIP_SEC_MAX = 5


def _multi_person_rules() -> str:
    """多人同框规则块（与 multi_person.py 同一份，禁止各处另写一套）。"""
    from app.video.multi_person import MULTI_PERSON_PROMPT_RULES

    return MULTI_PERSON_PROMPT_RULES


def _performance_rules() -> str:
    """表演分级/人物动作字段规则块（与 performance.py 同一份）。"""
    from app.video.performance import PERFORMANCE_PROMPT_RULES

    return PERFORMANCE_PROMPT_RULES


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
    先分集账本，再拆场；默认约 1 分/集；单片 3–5s。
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
        raise_on_error: bool = False,
    ) -> dict:
        """向剧组模型要 JSON。

        raise_on_error=False（默认）时吞掉异常返回 {}，调用方自行兜底；
        需要把「模型没起来」如实报给界面（例如审查）时传 True。
        """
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
        except Exception:
            if raise_on_error:
                raise
            return {}


def _ground(prompt: str, novel: dict | None, *, kind: str, note: str = "", web: bool = True) -> str:
    """Attach clock + search_web brief for video crew prompts.

    ``web=False`` 只注入时钟，不带联网检索摘要：逐场剧本/分镜是纯虚构创作，
    搜索来的短剧/漫画网页摘要既无关又白占几千字上下文，还会顶爆本地模型窗口。
    """
    from app.searchkit import ground_prompt, novel_research_query

    if not web:
        from app.contextkit import clock_block

        return f"{clock_block()}\n\n{prompt}"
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
                "emotion": "冷静",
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
        # 场景总时长 ≈ n × 单镜（单镜 3–5s）；场景总时长本身不夹到单镜上限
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
    # 短剧编剧底稿：把结构化项目底稿（集数/时长/分集/角色/场景）优先喂给集解析模型，
    # 避免集解析脱离底稿重新瞎编。
    sd = novel.get("short_drama") if isinstance(novel.get("short_drama"), dict) else {}
    if sd:
        try:
            sd_eps = [
                {
                    "index": e.get("index"),
                    "title": e.get("title"),
                    "summary": e.get("summary"),
                    "core_conflict": e.get("core_conflict"),
                    "hook": e.get("hook"),
                    "visual_anchor": e.get("visual_anchor"),
                }
                for e in (sd.get("episodes") or [])[:60]
                if isinstance(e, dict)
            ]
            sd_chars = [
                {
                    "name": c.get("name"),
                    "role": c.get("role"),
                    "appearance": str(c.get("appearance") or "")[:120],
                    "clothing": str(c.get("clothing") or "")[:80],
                    "voice_hint": c.get("voice_hint"),
                }
                for c in (sd.get("characters") or [])[:12]
                if isinstance(c, dict)
            ]
            sd_locs = [
                {"name": l.get("name"), "visual": str(l.get("visual") or "")[:80]}
                for l in (sd.get("locations") or [])[:16]
                if isinstance(l, dict)
            ]
            sd_block = {
                "project_type": "short_drama",
                "logline": sd.get("logline") or "",
                "episode_count": sd.get("episode_count"),
                "episode_sec": sd.get("episode_sec"),
                "aspect": sd.get("aspect"),
                "style_advice": sd.get("style_advice"),
                "episodes": sd_eps,
                "characters": sd_chars,
                "locations": sd_locs,
                "visual_anchors": sd.get("visual_anchors") or [],
                "key_props": sd.get("key_props") or [],
            }
            parts.append(
                "【短剧编剧底稿｜集解析必须沿用其集数、分集主干、角色/场景清单与画幅风格】\n"
                + json.dumps(sd_block, ensure_ascii=False)[:9000]
            )
        except Exception:
            pass
    text = "\n".join(parts)
    return text[:16000]


def _outline_rows(data: dict) -> dict[int, dict]:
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
    return by_idx


def _ask_outline_range(
    crew: "CrewLLM",
    novel: dict,
    *,
    ep_n: int,
    ep_sec: int,
    start: int,
    end: int,
    note: str = "",
    previous: list[dict] | None = None,
) -> dict:
    """Ask the model for one contiguous slice of the episode outline."""
    director_note = (note or "").strip()
    count = end - start + 1
    note_block = (
        f"\n人工导演意见（优先落实）：\n{director_note}\n"
        if director_note
        else ""
    )
    chapters = [ch for ch in (novel.get("chapters") or []) if isinstance(ch, dict)]
    nch = max(1, len(chapters))
    ch_from = min(nch, max(1, int((start - 1) * nch / ep_n) + 1))
    ch_to = min(nch, max(ch_from, int((end * nch + ep_n - 1) / ep_n)))
    prev_block = ""
    if previous:
        done_titles = "、".join(
            f"{e.get('index')}.{e.get('title') or ''}" for e in previous
        )
        slim = [
            {
                "index": e.get("index"),
                "title": e.get("title"),
                "summary": str(e.get("summary") or "")[:80],
                "hook": str(e.get("hook") or "")[:40],
            }
            for e in previous[-2:]
        ]
        prev_block = (
            "\n前面已经写过的集（禁止重复这些情节，必须从这里继续往后写）：\n"
            + done_titles
            + "\n上一批结尾：\n"
            + json.dumps(slim, ensure_ascii=False)
            + "\n"
        )
    brief = _novel_brief_for_outline(novel)
    span_block = (
        f"\n进度：全书 {ep_n} 集按原文顺序推进。本批是第 {start} 到第 {end} 集，"
        f"对应大约第 {ch_from} 章到第 {ch_to} 章。不要从第 1 章重新开始，也不要重写已经写过的情节。\n"
    )
    prompt = f"""你是一个爆款短剧编剧。现在有一部小说，要改编为 {ep_n} 集，每集 {ep_sec} 秒的短剧。
这次只写第 {start} 集到第 {end} 集，共 {count} 集。index 必须使用全书集号 {start} 到 {end}，不要从 1 重新编号。
{span_block}
硬性约束：
- 只输出这 {count} 集的 title、summary、core_conflict、hook、chapters。
- summary 每集不超过 60 字，core_conflict 和 hook 各不超过 30 字。
- 禁止输出镜头列表、shot_count、单镜秒数、Face_ID、引擎调度。
- 禁止把全文当输入；下面只给章节标题与很短的章首。
{note_block}{prev_block}
素材（摘要级，非全文）：
{brief}

输出 JSON：
{{
  "logline": "",
  "style_brief": "",
  "episodes": [
    {{
      "index": {start},
      "title": "",
      "target_sec": {ep_sec},
      "core_conflict": "",
      "hook": "",
      "chapters": [1],
      "summary": ""
    }}
  ]
}}"""
    return crew.ask_json(
        _ground(prompt, novel, kind="director", note=director_note),
        temperature=0.45,
        agent="script_extractor",
    ) or {}


def _collect_outline_range(
    crew: "CrewLLM",
    novel: dict,
    *,
    ep_n: int,
    ep_sec: int,
    start: int,
    end: int,
    note: str,
    previous: list[dict],
) -> tuple[dict[int, dict], dict]:
    data = _ask_outline_range(
        crew,
        novel,
        ep_n=ep_n,
        ep_sec=ep_sec,
        start=start,
        end=end,
        note=note,
        previous=previous,
    )
    by_idx = _outline_rows(data)
    wanted = list(range(start, end + 1))
    # 模型有时仍从 1 编号。只有数量对得上、且编号正好是 1..本批集数时，才改回全书集号。
    if by_idx and not any(i in by_idx for i in wanted):
        local = list(range(1, end - start + 2))
        if sorted(by_idx) == local:
            by_idx = {start + i - 1: row for i, row in by_idx.items()}
    missing = [i for i in wanted if not str((by_idx.get(i) or {}).get("summary") or "").strip()]
    if missing and end > start:
        mid = (start + end) // 2
        left, left_data = _collect_outline_range(
            crew, novel, ep_n=ep_n, ep_sec=ep_sec, start=start, end=mid, note=note, previous=previous
        )
        prev2 = previous + [left[i] for i in sorted(left)]
        right, right_data = _collect_outline_range(
            crew, novel, ep_n=ep_n, ep_sec=ep_sec, start=mid + 1, end=end, note=note, previous=prev2
        )
        merged = {**left, **right}
        meta = left_data if left_data.get("logline") else right_data
        return merged, meta
    if missing:
        raise LocalModelUnavailable(
            f"集解析没有得到第 {missing[0]} 集的大纲。本地模型已连接，但这次返回不完整或无法解析，请再点一次「开始集解析」。"
        )
    return {i: by_idx[i] for i in wanted}, data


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
    # 30 集一次输出会顶满 8192 上下文并被截断，按每批 5 集生成再合并。
    batch = 5 if ep_n > 5 else ep_n
    by_idx: dict[int, dict] = {}
    meta: dict = {}
    start = 1
    while start <= ep_n:
        end = min(ep_n, start + batch - 1)
        previous = [by_idx[i] for i in sorted(by_idx)]
        part, data = _collect_outline_range(
            crew,
            novel,
            ep_n=ep_n,
            ep_sec=ep_sec,
            start=start,
            end=end,
            note=director_note,
            previous=previous,
        )
        by_idx.update(part)
        if not meta.get("logline") and isinstance(data, dict):
            meta = data
        start = end + 1
    missing = [
        i
        for i in range(1, ep_n + 1)
        if not str((by_idx.get(i) or {}).get("summary") or "").strip()
    ]
    if missing:
        raise LocalModelUnavailable(
            "集解析没有得到完整分集大纲。本地模型已连接，但这次返回不完整或无法解析，请再点一次「开始集解析」。"
        )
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
        "logline": str(meta.get("logline") or ""),
        "style_brief": str(meta.get("style_brief") or ""),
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
    prompt = f"""你是短剧的美术总监 + 定妆 Prompt 工程师。读下面的 {ep_n} 集大纲，提取全剧主要角色和主要场景，
并且直接产出可送 Flux 生图的「中文详细设定 + 英文生图 Prompt」。不要只给几个干瘪的词。

硬性（数量与范围）：
- 只要主要角色和主要场景（主角约 3～8 人，主场景约 5～15 个）。
- 不要从原文里把路人甲（卖包子的老王、出租车司机、一闪而过的群众）提出来；没有外貌戏份的龙套一律省略。
- **不要输出「朋友 / 同学 / 路人」这类泛指占位角色卡**；有名字的童年玩伴（如二胖、小磊）必须单独列卡，并明确是 8–10 岁小孩（role_type=child）。
- **合称角色（如「爷爷奶奶」）必须拆成「爷爷」「奶奶」两张卡**，禁止把合称当独立角色。
- **多阶段主角（童年/少年/青年/成年）每个阶段独立建卡**，各自独立 face_id / outfit / 视觉年龄；四个阶段像同一个人不同年龄，但年龄感必须严格区分（童年 8–10 岁像小孩、少年 13–16 岁带稚气（少年陈默 13–14 岁）/90年代可长中发、青年 20 岁、成年 30 岁疲惫沧桑）。
- 年纪规则：奶奶 65–70 岁农村老太太（深皱纹/眼袋/皮肤松弛/灰白发挽髻/旧棉袄）；爷爷 68–75 岁（满脸皱纹/老年斑/稀疏白发/旧棉衣），**绝不能年轻化**；严禁把角色年龄统一默认 28/30 岁。
- 禁止输出分集镜头表、禁止写剧情。

【角色扩写规则】每个角色必须写满，不能只写「短发、瘦」这种两三个词：
- 必须写结构化字段：age_stage（童年/少年/青年/成年/老年）、age_range（**角色真实年龄具体数字**，如 8-10岁 / 13-14岁 / 20岁左右 / 30岁左右 / 65-70岁 / 68-75岁；不是出场集数）、role_type（child/teen/youth/adult/elder）、gender、outfit（服装颜色+款式）、era（年代背景）。无依据时按年龄阶段和角色身份合理推断，不得留空。
- appearance（中文详细描述，至少 60 字）：年龄 / 性别 / 身高体型 / 发型（长度+颜色+刘海） / 脸型五官 / 常穿服装（颜色+款式+内搭） / 神态眼神。
  示例：林修，25 岁东亚男性，偏瘦，戴黑色方框眼镜，黑色短发且刘海微碎，身穿深灰色休闲夹克，内搭白色 T 恤，表情冷峻，眼神锐利。
- description_en（纯英文外貌速写，20～40 词，供分镜复用）：a 25-year-old East Asian man, lean build, short messy black hair, black square-rimmed glasses, dark grey casual jacket over a white t-shirt, cold sharp eyes
- prompt_en（纯英文定妆 Prompt，自然短句，45–60 词，**不是多视图设定集**）：
  必须包含一个明确年龄数字 + 年龄阶段视觉锚点（儿童/少年/青年/成年/老年）+ 性别族裔 + 发型五官 + 服装 + 单人正面头肩构图：
  solo, one person only, centered head-and-shoulders portrait, front view looking at viewer, neutral expression, closed mouth, plain light grey background, photorealistic portrait photograph
  注意：必须单人正面头肩像；禁止 character reference sheet / side view / full body / multiple views / collage / 拼图、双脸、文字/数字/水印/UI 界面；不要写镜头运动、不要写剧情、不要出现中文；不要用 16:9 宽画幅。
- clothing：中文服装要点（颜色 + 款式）。
- voice_hint：声音气质（一句话）。

【场景扩写规则】每个场景都按「空镜」写，绝对不能有人：
- visual（中文详细空镜描述，至少 40 字）：空间类型 / 材质与主要陈设 / 屏幕或光源 / 色调。
  示例：现代公司办公室，落地窗，玻璃隔断，电脑屏幕蓝光，深色地毯，冷色调。
- lighting：中文光影（如「傍晚冷光侧逆光」「顶灯白光」）。
- time_of_day：中文时间（清晨 / 白天 / 黄昏 / 夜晚）。
- prompt_en（纯英文 Flux 空镜 Prompt，必须以 empty scene, no humans 开头）：
  依次写空间类型、材质陈设、光源与光位、色调、视角（如 eye-level perspective），
  结尾 natural lighting, photorealistic, realistic textures, 8k。
  禁止写任何摄影器材/镜头参数词：camera, camcorder, tripod, film still, production still, wide angle, 24mm lens, 35mm anamorphic lens（会把模型带偏，在空场景里画出摄影机或三脚架）。
  示例：empty scene, no humans, modern corporate office, floor-to-ceiling windows, glass partitions,
  blue glow from computer monitors, cold color grading, eye-level perspective,
  natural lighting, photorealistic, depth of field, 8k
  注意：prompt_en 必须出现 empty scene / no humans；禁止人物、人手、人群、剪影、亲属称谓（奶奶/爷爷/孩子/路人）；
  即使 visual 里写了「奶奶站在门口」「几个孩子」，prompt_en 也只能写空院门/晾衣/饭桌/灯光，绝不能把人写进空镜；
  必须忠实场景名里的关键物件：『找西瓜/瓜田』写 hillside watermelon field, rows of green striped watermelons on vines, wooden melon shed（不能画成麦田/空草地）；
  『河边/浅滩』写 village river, crystal clear transparent water with visible pebbled riverbed near the bank, deeper clear blue-green water in the middle of the river, smooth pebbles, an old small concrete bridge spanning the river with weathered railing, water grass, earthen bank slope, old clothes, cloth shoes, a worn fishing net and an enamel basin on rocks（不能只写一个 riverside，也不要写 muddy/brown water；有桥上跳水情节时要带旧水泥小桥；抓鱼网具/搪瓷盆作为岸边静物即可，不画人）；
  『回家』写 courtyard gate, wet clothes on clothesline, dinner table, warm lamp light；
  『村里院落』与『村口/村巷』要区分：院落写泥砖平房/柴火/竹椅/晾衣绳/半开院门，村巷才写窄巷/老槐树/关闭的院门；
  写不出具体物件时宁可按场景名逐一列出看得见的东西，禁止只输出一个词或泛泛的 fields/woods。
  只写纯视觉的光影/材质/陈设，禁止文字/数字/百分比/倒计时/UI/HUD/数据流/代码/字幕概念（界面后期叠加）。

{ep_n} 集大纲：
{json.dumps(outline_compact, ensure_ascii=False)[:8000]}

书名：{(novel.get('meta') or {}).get('title') or ''}
logline：{outline.get('logline') or ''}

{__import__('app.video.story_bible', fromlist=['bible_prompt_block']).bible_prompt_block(novel.get('story_bible') or {})}
注意：上列故事设定库已有角色/场景必须原样沿用（名字、中文设定、英文视觉锚点、face_id/scene_id），不得重抽或改写；只补充大纲中新出现的主要角色/主要场景。

字段名必须完全一致。输出 JSON：
{{
  "logline": "",
  "style_brief": "",
  "characters": [
    {{"name": "", "role": "主角", "gender": "", "age_stage": "童年/少年/青年/成年/老年",
      "age_range": "例如 8-10岁 / 15-17岁 / 20岁左右 / 30岁左右 / 65-70岁",
      "role_type": "child/teen/youth/adult/elder", "outfit": "服装颜色+款式", "era": "年代背景",
      "appearance": "中文详细描述（≥60字，年龄/性别/体型/发型五官/服装/神态）",
      "description_en": "A 25-year-old East Asian man, lean build, short messy black hair, ...",
      "prompt_en": "A 25-year-old Chinese man with short black hair, faded dark jacket over grey T-shirt, solo, one person only, centered head-and-shoulders portrait, front view looking at viewer, neutral expression, closed mouth, plain light grey background, photorealistic portrait photograph",
      "clothing": "", "voice_hint": ""}}
  ],
  "locations": [
    {{"name": "", "visual": "中文详细空镜描述（≥40字）", "lighting": "", "time_of_day": "",
      "prompt_en": "empty scene, no humans, modern corporate office, floor-to-ceiling windows, ..., cinematic lighting, photorealistic, depth of field, 8k"}}
  ]
}}"""
    data = crew.ask_json(
        _ground(prompt, novel, kind="director", note=(note or "").strip()),
        temperature=0.35,
        agent="script_extractor",
    ) or {}
    from app.video.novel_cast import character_prompt_en, scene_prompt_en
    from app.video.prompt_en import english_only, has_cjk, visual_en

    characters = []
    for c in data.get("characters") or []:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or "").strip()
        if not name:
            continue
        appearance = str(c.get("appearance") or c.get("look") or "").strip()
        desc_en = str(c.get("description_en") or c.get("appearance_en") or "").strip()
        if desc_en and has_cjk(desc_en):
            desc_en = english_only(desc_en)
        if not desc_en:
            desc_en = visual_en(appearance)[:320]
        entry = {
            "name": name,
            "role": str(c.get("role") or ""),
            "gender": str(c.get("gender") or ""),
            "age_stage": str(c.get("age_stage") or ""),
            "age_range": str(c.get("age_range") or ""),
            "role_type": str(c.get("role_type") or ""),
            "outfit": str(c.get("outfit") or c.get("clothing") or ""),
            "era": str(c.get("era") or ""),
            "appearance": appearance,
            "description_en": desc_en,
            "prompt_en": str(c.get("prompt_en") or "").strip(),
            "clothing": str(c.get("clothing") or c.get("outfit") or ""),
            "voice_hint": str(c.get("voice_hint") or ""),
        }
        # 结构化字段补齐（年龄阶段/角色类型/性别/服装/年代，关键角色明确年龄锚点）
        try:
            from app.video.novel_cast import infer_cast_structure

            st = infer_cast_structure(entry, novel)
            for k in ("age_stage", "age_range", "role_type", "gender", "outfit", "era"):
                if st.get(k):
                    entry[k] = st[k]
            if st.get("appearance") and len(str(st["appearance"])) > len(entry.get("appearance") or ""):
                entry["appearance"] = st["appearance"]
            if not entry.get("description_en"):
                entry["description_en"] = st.get("appearance") or ""
        except Exception:
            pass
        # 强制骨架：design sheet / 正面 / 单人 / 纯色背景 / 中性表情 / 闭嘴
        entry["prompt_en"] = character_prompt_en(entry)
        characters.append(entry)
    locations = []
    for loc in data.get("locations") or data.get("scenes") or []:
        if isinstance(loc, str) and loc.strip():
            loc = {"name": loc.strip(), "visual": loc.strip()}
        if not isinstance(loc, dict):
            continue
        name = str(loc.get("name") or loc.get("location") or "").strip()
        if not name:
            continue
        visual = str(loc.get("visual") or loc.get("description") or name).strip()
        entry = {
            "name": name,
            "visual": visual,
            "lighting": str(loc.get("lighting") or ""),
            "time_of_day": str(loc.get("time_of_day") or ""),
            "prompt_en": str(loc.get("prompt_en") or "").strip(),
        }
        # 强制空镜：empty scene / no humans + 光影 + 机位
        entry["prompt_en"] = scene_prompt_en(entry)
        locations.append(entry)
    # 禁止硬兜底（小说人设 / 「主场景」）：模型完全没返回资产时中断；
    # 只返回了部分清单（如只有角色没有场景）时保留模型结果。
    if not characters and not locations:
        raise LocalModelUnavailable(
            "集解析没有得到角色和场景清单。本地模型已连接，但这次返回不完整或无法解析，请再点一次「开始集解析」。"
        )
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

# 小说里夹的伪代码/日志行：这些行之间不能当「段落边界」，否则分集会在代码中间断开，
# 某一集会以「// ideal: 类型定义应删除冗余字段」这种半句开头，导演 Agent 没法切镜头。
_CODE_LINE = re.compile(
    r"^\s*("
    r"//|/\*|\*|#\s*(include|define|import)"
    r"|(const|let|var|function|class|import|export|return|await|async|if|for|while|switch|interface|type|enum)\b"
    r"|[{}\[\]();,]+\s*$"
    r"|<[A-Za-z/!]"
    r"|(def|elif|else:|try:|except|print)\b"
    r"|[\w\-\.]+\s*[:=]\s*\S+\s*$"
    r"|\[?(ERROR|WARN|WARNING|INFO|DEBUG|LOG)\]"
    r")"
)
_CODE_FENCE = re.compile(r"^\s*(```|~~~)")


def _looks_code_line(line: str) -> bool:
    s = (line or "").strip()
    if not s:
        return False
    # 中文叙述行（含中文标点/汉字）优先当正文，避免把「林修：……」误判成代码
    if re.search(r"[\u4e00-\u9fff]", s) and not s.startswith(("//", "/*", "*")):
        if not re.match(r"^\s*(const|let|var|function|class|import|export|return)\b", s):
            return False
    return bool(_CODE_LINE.match(line))


def _merge_code_runs(paras: list[str]) -> list[str]:
    """把连续的代码/日志行并成一个段落单元，切点不会落在代码块中间。

    代码块从第一个代码行开始，遇到「正文行」结束；空行不打断代码块。
    """
    out: list[str] = []
    buf = ""
    in_code = False
    in_fence = False
    for par in paras:
        s = (par or "").strip()
        if _CODE_FENCE.match(s):
            in_fence = not in_fence
            buf += par
            in_code = True
            continue
        code = in_fence or _looks_code_line(s)
        if code:
            buf += par
            in_code = True
            continue
        if in_code and not s:
            # 代码块内的空行：留着，等下一行判断是否仍是代码
            buf += par
            continue
        if in_code:
            in_code = False
            if buf:
                out.append(buf)
                buf = ""
            out.append(par)
            continue
        out.append(par)
    if buf:
        out.append(buf)
    return out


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
        paras = _merge_code_runs(_split_paragraphs(ch["text"]))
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


def _unit_starts_with_code(unit: dict) -> bool:
    """某集第一行是不是「半句代码」：纯 ASCII 行、围栏、注释/语句行都算。

    中文小说里正文行必带汉字，所以「下一个单元首行没有汉字」几乎一定是代码块中段。
    """
    text = (unit.get("text") or "").strip()
    if not text:
        return False
    first = text.splitlines()[0].strip()
    if not re.search(r"[\u4e00-\u9fff]", first):
        return True
    if _CODE_FENCE.match(first) or _looks_code_line(first):
        return True
    # 汉字与 ASCII 混排：ASCII 过半基本就是代码/日志行（中文正文夹一点代码不会过半）
    ascii_ratio = sum(1 for ch in first if ch.isascii()) / max(1, len(first))
    return ascii_ratio > 0.5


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

    def build_pool(lvl: int, *, avoid_code: bool) -> list[int]:
        out = []
        for p in range(1, m):
            if units[p - 1]["level"] < lvl:
                continue
            # 不在代码块/日志行开头断集：某集不能以「// 禁止提交」这种半句开始
            if avoid_code and _unit_starts_with_code(units[p]):
                continue
            out.append(p)
        return out

    pool: list[int] = []
    for lvl in (_LEVEL_CHAPTER, _LEVEL_PARAGRAPH, _LEVEL_SENTENCE):
        for avoid_code in (True, False):
            pool = build_pool(lvl, avoid_code=avoid_code)
            if len(pool) >= cuts_needed:
                break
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

    # 收尾：切点若落在代码块里，向最近的「正文开头」挪一格（不越界、不打乱顺序）
    def safe(p: int) -> bool:
        return not _unit_starts_with_code(units[p])

    for i, cut in enumerate(list(chosen)):
        if safe(cut):
            continue
        lo = (chosen[i - 1] + 1) if i > 0 else 1
        hi = (chosen[i + 1] - 1) if i + 1 < len(chosen) else m - 1
        best_p = None
        for d in range(1, 40):
            for cand in (cut + d, cut - d):
                if lo <= cand <= hi and safe(cand):
                    best_p = cand
                    break
            if best_p is not None:
                break
        if best_p is not None:
            chosen[i] = best_p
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
                "prompt_en": loc.get("prompt_en") or "",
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


def ensure_action_desc_en(
    crew: "CrewLLM | None",
    shot: dict,
    *,
    scene: dict | None = None,
    note: str = "",
) -> str:
    """保证这一镜有纯英文 `action_desc_en`（Flux 首帧唯一允许的文本来源）。

    以前只有 `shot_director`（切片对镜）会产出它；走「生成本集剧本并切片」
    的片一律没有，于是 storyboard 步骤直接抛「缺少纯英文 action_desc_en」，
    首帧永远出不来。这里改成：缺了就让导演 Agent 现翻一句纯英文。
    """
    from app.video.prompt_en import has_cjk

    cur = str(shot.get("action_desc_en") or "").strip()
    if cur and not has_cjk(cur):
        return cur
    visual = str(shot.get("visual") or shot.get("prompt") or "").strip()
    dialogue = str(shot.get("dialogue") or "").strip()
    if not visual and not dialogue:
        return cur
    if crew is None:
        return cur
    sc = scene or {}
    prompt = f"""把下面这一镜改写成一句纯英文画面描述，供 Flux 出首帧。
硬性：
- 只输出英文（禁止任何中文字符、禁止拼音）
- 具体可见：谁 + 在哪 + 穿什么 + 做什么动作 + 环境/光影 + 景别构图；≤ 45 个英文单词
- 严禁写入任何文字/界面概念：不要写数字、百分比、时间/倒计时/时钟、文字/字幕、warning/error/alert 界面、UI/HUD/overlay、progress bar、代码/日志/数据流；这些数字和界面由后期叠加
- 不要写台词、不要写画风词；人物不要用中文名：需要指代时写 "the man" / "the woman" / "the young engineer" 等
- 构图必须服从景别：中景必须写 medium shot / upper body，禁止写成满脸特写（close-up）
- 单人镜头写清 single person, one face only；多人镜头写清人数与站位
场景：{sc.get('title') or ''} · {sc.get('location') or shot.get('location') or ''}
景别：{shot.get('framing') or '中景'}
画面：{visual}
台词（不要译进英文）：{dialogue}
人工意见：{note or "无"}

只输出 JSON：{{"action_desc_en": ""}}"""
    try:
        data = crew.ask_json(prompt, temperature=0.2, agent="shot_director") or {}
    except Exception:
        return cur
    ade = str((data or {}).get("action_desc_en") or "").strip()
    if not ade or has_cjk(ade):
        return cur
    from app.video.prompt_guard import sanitize_shot_prompt

    ade = sanitize_shot_prompt(shot, ade)
    if not ade or has_cjk(ade):
        return cur
    shot["action_desc_en"] = ade
    shot["action_desc_en_by"] = "llm_repair"
    return ade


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
                    "action_desc_en": str(cl.get("action_desc_en") or "").strip(),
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
        "单片 3～5 秒；画面含构图/光影/动作/人物并加厚；禁止整集只 1 场 1 片。"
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
        "summary": episode.get("summary"),
        "goal": episode.get("goal") or episode.get("core_conflict"),
        "hook": episode.get("hook"),
        "chapters": episode.get("chapters"),
        "cast": [n for n in (episode.get("cast") or []) if n][:12],
        "locations": [n for n in (episode.get("locations") or []) if n][:12],
        "source_text": str(episode.get("source_text") or "")[:3000],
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
        else f"- 参考单片约 {int(clip_sec)} 秒（3～5），片数由你定（2 分钟一集约 20～40 条，不硬做长镜头）\n"
    )
    prompt = f"""你是本集导演。按「集时长」规划本集场次、片数、每片秒数与画面/台词提示词。
硬性：
- 本集总时长 ≈ {episode_sec} 秒（所有场 target_sec 之和、所有片 target_sec 之和都应接近此值）
- 片数、场次数、每片秒数由你决定；禁止整集只有 1 场 1 片
{hint_line}- 每片 visual ≥60 字，含构图/景别、光影、人物姿态或动作、环境
- 每片必须另给 action_desc_en：纯英文、具体可见（谁+在哪+穿什么+做什么），≤45 词，不写台词/机位/画风；人物用 "the man"/"the woman" 之类英文代称，禁止中文或拼音
- 台词加厚：对话/反应/潜台词；不要整集一句敷衍
- 必须基于下面「本集原文」扩写：原文里的人名、物件、动作、对白都要落到具体镜头里，禁止脱离原文自由发挥
- 原文是小说叙述，你要把它改写成可直接拍摄的镜头：谁在什么位置、做什么动作、说什么台词、镜头怎么运动
人工意见：{note or "无"}
本集原文（{len(brief["source_text"])} 字）：
{brief["source_text"] or "（无原文，只能按摘要规划）"}

原集摘要：{json.dumps({k: v for k, v in brief.items() if k != "source_text"}, ensure_ascii=False)[:2500]}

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
          "action_desc_en": "medium shot, upper body framing, a tired young engineer in a dark shirt sits at an office desk at night, soft red glow from a blank holographic panel, dim office environment visible, single person, one face only",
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
                    "action_desc_en": str(cl.get("action_desc_en") or "").strip(),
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
        "按本集时长规划场次与片数；画面可拍（构图光影动作人物）、台词加厚；单片 3～5 秒。"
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
    """审查单集剧本切片：可拍性、时长、人物一致性；可顺带对照生产状态。

    没有剧本片（待填剧本）或审查模型不可用时直接抛错，不再写「规则审：模型不可用」
    这种假驳回结果——那会把「没审成」误报成「剧本没通过」。
    """
    prod = prod_episode or {}
    ep_no = episode_sp.get("index")
    clips_sp = []
    # 场→片（build_screenplay 结构）与集内直挂片（集解析壳）都要收集
    for sc in episode_sp.get("scenes") or []:
        for cl in sc.get("clips") or []:
            clips_sp.append(
                {
                    "id": cl.get("id"),
                    "scene": sc.get("id"),
                    "visual": (cl.get("visual") or cl.get("action") or "")[:120],
                    "dialogue": (cl.get("dialogue") or "")[:80],
                    "target_sec": cl.get("target_sec"),
                    "cast": cl.get("cast") or sc.get("cast") or [],
                    "framing": cl.get("framing"),
                }
            )
    for cl in episode_sp.get("clips") or []:
        clips_sp.append(
            {
                "id": cl.get("id"),
                "scene": cl.get("scene_id") or "",
                "visual": (cl.get("visual") or cl.get("action") or (cl.get("shot") or {}).get("visual") or "")[:120],
                "dialogue": (cl.get("dialogue") or (cl.get("shot") or {}).get("dialogue") or "")[:80],
                "target_sec": cl.get("target_sec") or (cl.get("shot") or {}).get("target_sec"),
                "cast": cl.get("cast") or (cl.get("shot") or {}).get("cast") or [],
                "framing": cl.get("framing") or (cl.get("shot") or {}).get("framing"),
            }
        )
    if not clips_sp:
        raise RuntimeError(
            f"第 {ep_no} 集还没有剧本切片（0 片），没法审查。"
            "请先在切片详情里生成/填写本集剧本（或走「按建议重写」）再审查。"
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
2) 时长是否合理（单片 3～5s，整集节奏）
3) 人物一致性（出场角色是否连贯）
4) 台词与画面是否匹配
集：{json.dumps({"index": ep_no, "title": episode_sp.get("title"), "clip_count": len(clips_sp)}, ensure_ascii=False)}
剧本片：{json.dumps(clips_sp, ensure_ascii=False)[:5000]}
生产状态：{json.dumps(prod_sum, ensure_ascii=False)[:1500]}
人工关注：{hint or "无"}
输出 JSON：{{"pass": true, "score": 0, "notes": "", "issues": [{{"clip_id": "", "severity": "high|mid|low", "note": ""}}], "fix_clips": []}}
要求：score 为 0～100 的整数（不是 0～10）；notes 一句话说明结论。"""
    try:
        data = crew.ask_json(
            prompt, role="review", temperature=0.2, agent="chief_reviewer", raise_on_error=True
        ) or {}
    except Exception as exc:  # LLMError / 连接失败 / JSON 解析失败
        raise RuntimeError(
            f"第 {ep_no} 集审查未执行：{exc}。"
            "请先在「模型设置」确认本地审查模型已启动（默认 127.0.0.1:11434）再重试。"
        ) from exc
    if not data:
        short = [c["id"] for c in clips_sp if len(str(c.get("visual") or "")) < 24]
        data = {
            "pass": len(short) == 0 and len(clips_sp) > 0,
            "score": 60 if clips_sp and not short else 40,
            "notes": "规则审（模型无有效 JSON 返回）" + (f"；画面过短 {short[:6]}" if short else ""),
            "issues": [{"clip_id": cid, "severity": "high", "note": "画面过短"} for cid in short[:8]],
            "fix_clips": short,
        }
    data["pass"] = bool(data.get("pass", False))
    try:
        data["score"] = int(float(str(data.get("score") or 0).strip() or 0))
        # 模型常按 0~10 打分：统一换算成 0~100，避免界面显示「分8」
        if 0 < data["score"] <= 10:
            data["score"] *= 10
        data["score"] = max(0, min(100, data["score"]))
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


# ── 单集逐场剧本（集解析之后、切片对镜之前的人工确认层） ─────────────────────
SCREENPLAY_INHERIT_FIELDS = (
    "performance_type",
    "body_motion_en",
    "speakers",
    "listeners",
    "composition_layout",
    "needs_lipsync",
    "lipsync_target",
    "start_pose_en",
    "end_pose_en",
    "scene_need",
    "shot_size",
    "dialogue_mode",
    "camera_motion_en",
    "continuity",
    "audio_policy",
    "walk_stage",
    "walk_progression_split",
    "voiceover_text",
    "gesture_level",
)

# 走位镜头时长硬约束 3-4 秒（单一动作）；其余镜头 3-5 秒。
WALK_SEC_MIN = 3.0
WALK_SEC_MAX = 4.0


def _is_walk_shot(sh: dict | None) -> bool:
    from app.video.performance import WALK_TYPES

    return str((sh or {}).get("performance_type") or "").strip() in WALK_TYPES


def _script_sec(v: Any, default: float = 4.0, *, walk: bool = False) -> float:
    try:
        s = float(v)
    except (TypeError, ValueError):
        s = float(default)
    if s <= 0:
        s = float(default)
    if walk:
        s = max(float(WALK_SEC_MIN), min(float(WALK_SEC_MAX), s))
        return float(round(s, 1))
    s = max(float(CLIP_SEC_MIN), min(float(CLIP_SEC_MAX), s))
    return float(int(round(s)))


def _clean_names(v: Any) -> list[str]:
    if isinstance(v, str):
        v = [x for x in re.split(r"[,，、/]", v) if x.strip()]
    if not isinstance(v, (list, tuple)):
        return []
    out: list[str] = []
    for x in v:
        name = str(x or "").strip()
        if name and name not in out and name not in {"null", "None", "MISSING", "无"}:
            out.append(name)
    return out


def _fit_script_durations(shots: list[dict], target_sec: int) -> None:
    """把逐场剧本总时长对齐到本集目标时长。

    走位镜头固定 2–4 秒不参与拉伸；其余镜头在 3–5 秒内调整。
    """
    if not shots:
        return
    for sh in shots:
        sh["target_sec"] = _script_sec(sh.get("target_sec"), walk=_is_walk_shot(sh))
    flex = [sh for sh in shots if not _is_walk_shot(sh)]
    if not flex:
        return
    fixed_sum = float(sum(float(sh.get("target_sec") or 0) for sh in shots if _is_walk_shot(sh)))
    lo = fixed_sum + CLIP_SEC_MIN * len(flex)
    hi = fixed_sum + CLIP_SEC_MAX * len(flex)
    target = max(lo, min(hi, int(round(target_sec or 0)) or len(shots) * 4))
    cur = float(sum(float(sh.get("target_sec") or 4) for sh in shots))
    # 有界调整：只动非走位镜头，每次挪 1 秒
    for _ in range(10000):
        diff = target - cur
        if abs(diff) < 0.5:
            break
        step = 1.0 if diff > 0 else -1.0
        moved = False
        for sh in flex:
            val = float(sh.get("target_sec") or 4)
            if step > 0 and val < CLIP_SEC_MAX:
                sh["target_sec"] = val + 1.0
                cur += 1.0
                moved = True
            elif step < 0 and val > CLIP_SEC_MIN:
                sh["target_sec"] = val - 1.0
                cur -= 1.0
                moved = True
            if abs(target - cur) < 0.5:
                break
        if not moved:
            break


def normalize_episode_screenplay(
    data: dict | None,
    *,
    episode: int,
    target_sec: int = 120,
    aspect: str = "9:16",
    style_label: str = "真人",
    title: str = "",
) -> dict[str, Any]:
    """把逐场剧本 LLM 输出归一化成稳定结构（含表演字段，供切片硬继承）。"""
    from app.video.performance import normalize_performance, split_walk_progression

    raw = data if isinstance(data, dict) else {}
    raw_scenes = raw.get("scenes") if isinstance(raw.get("scenes"), list) else []
    scenes: list[dict[str, Any]] = []
    for sc in raw_scenes:
        if not isinstance(sc, dict):
            continue
        raw_shots = sc.get("shots") if isinstance(sc.get("shots"), list) else (
            sc.get("beats") if isinstance(sc.get("beats"), list) else []
        )
        shots: list[dict[str, Any]] = []
        scene_i = len(scenes) + 1
        for sh_i, sh in enumerate(raw_shots, start=1):
            if not isinstance(sh, dict):
                continue
            shot = dict(sh)
            # 走位拆镜需要稳定的唯一 shot_id 作为 continuity.from_shot / to_shot 锚点
            if not str(shot.get("shot_id") or "").strip():
                shot["shot_id"] = f"E{int(episode or 0):02d}_S{scene_i:02d}_{sh_i:02d}"
            dialogue = str(shot.get("dialogue") or "").strip()
            cast = _clean_names(shot.get("cast"))
            speakers = _clean_names(shot.get("speakers"))
            listeners = _clean_names(shot.get("listeners"))
            target_raw = shot.get("lipsync_target")
            lipsync_target = str(target_raw).strip() if target_raw not in (None, "", "null", "None") else None
            if dialogue:
                if not speakers and lipsync_target:
                    speakers = [lipsync_target]
                if not speakers and cast:
                    speakers = [cast[0]]
            else:
                speakers = []
            for sp in speakers:
                if sp not in cast:
                    cast.append(sp)
            if dialogue and not listeners:
                listeners = [c for c in cast if c not in speakers]
            if not dialogue:
                listeners = []
            shot["cast"] = cast
            shot["dialogue"] = dialogue
            shot["speakers"] = speakers
            shot["listeners"] = listeners
            shot["lipsync_target"] = lipsync_target
            shot["target_sec"] = _script_sec(shot.get("target_sec"), walk=_is_walk_shot(shot))
            shot["framing"] = str(shot.get("framing") or "中景").strip()
            shot["composition"] = str(shot.get("composition") or ("single" if len(cast) <= 1 else ("ots" if len(cast) == 2 else "wide_group"))).strip()
            shot["emotion"] = str(shot.get("emotion") or sc.get("emotion") or "").strip()
            shot["ambient_sfx"] = str(shot.get("ambient_sfx") or sc.get("ambient_sfx") or "").strip()
            shot["ambient_sound"] = str(shot.get("ambient_sound") or shot["ambient_sfx"] or "").strip()
            shot["composition_layout"] = str(shot.get("composition_layout") or sc.get("composition_layout") or "").strip()
            shot["visual"] = str(shot.get("visual") or "").strip()
            if not shot["visual"]:
                loc = str(sc.get("location") or "").strip()
                shot["visual"] = " ".join(x for x in (loc, shot.get("action") or shot.get("action_desc_en") or "") if x)
            shot["action_desc_en"] = str(shot.get("action_desc_en") or "").strip()
            # 走位默认拆镜：中全景走1-2步停住 → 中景到达 → 特写说话/反应
            for piece in split_walk_progression(dict(shot)):
                normalize_performance(piece)
                if piece.get("needs_lipsync"):
                    if not piece.get("lipsync_target") and piece.get("speakers"):
                        piece["lipsync_target"] = piece["speakers"][0]
                else:
                    piece["lipsync_target"] = None
                try:
                    from app.video.voice_direction import annotate_shot_voice

                    annotate_shot_voice(piece, scene_emotion=str(sc.get("emotion") or ""))
                except Exception:
                    pass
                shots.append(piece)
        if not shots:
            continue
        for i, shot in enumerate(shots, start=1):
            shot["shot_no"] = i
        sc_cast: list[str] = []
        for shot in shots:
            for nm in shot.get("cast") or []:
                if nm not in sc_cast:
                    sc_cast.append(nm)
        scenes.append(
            {
                "scene_no": len(scenes) + 1,
                "title": str(sc.get("title") or sc.get("summary") or f"第{len(scenes) + 1}场").strip(),
                "location": str(sc.get("location") or "").strip(),
                "time_of_day": str(sc.get("time_of_day") or "").strip(),
                "emotion": str(sc.get("emotion") or "").strip(),
                "ambient_sfx": str(sc.get("ambient_sfx") or "").strip(),
                "composition_layout": str(sc.get("composition_layout") or "").strip(),
                "cast": sc_cast,
                "summary": str(sc.get("summary") or "").strip(),
                "shots": shots,
            }
        )
    all_shots = [sh for sc in scenes for sh in sc["shots"]]
    _fit_script_durations(all_shots, int(target_sec or 120))
    total = int(round(sum(float(sh.get("target_sec") or 0) for sh in all_shots)))
    return {
        "episode": int(episode),
        "title": str(raw.get("title") or title or f"第{episode}集").strip(),
        "target_sec": int(target_sec or total or 120),
        "duration_sec": total,
        "aspect": aspect,
        "style_label": style_label,
        "logline": str(raw.get("logline") or "").strip(),
        "summary": str(raw.get("summary") or "").strip(),
        "scenes": scenes,
    }


def inherit_screenplay_fields(shots: list[dict], scene_script: dict | None) -> list[dict]:
    """切片对镜硬继承已确认逐场剧本的表演/站位/口型字段（人工确认稿为唯一真源）。"""
    if not isinstance(scene_script, dict):
        return shots
    script_shots: list[tuple[dict, dict]] = []
    for sc in scene_script.get("scenes") or []:
        if not isinstance(sc, dict):
            continue
        for sh in sc.get("shots") or []:
            if isinstance(sh, dict):
                script_shots.append((sc, sh))
    if not script_shots:
        return shots
    by_no: dict[int, tuple[dict, dict]] = {}
    for idx, (sc, sh) in enumerate(script_shots, start=1):
        try:
            no = int(sh.get("shot_no") or idx)
        except (TypeError, ValueError):
            no = idx
        by_no.setdefault(no, (sc, sh))
    for i, shot in enumerate(shots):
        if not isinstance(shot, dict):
            continue
        pair = None
        sid = str(shot.get("shot_id") or "")
        m = re.search(r"_(\d+)(?:_[ab])?$", sid)
        if m:
            pair = by_no.get(int(m.group(1)))
        if pair is None and i < len(script_shots):
            pair = script_shots[i]
        if pair is None:
            pair = script_shots[min(i, len(script_shots) - 1)]
        sc, ss = pair
        for key in SCREENPLAY_INHERIT_FIELDS:
            if key in ss:
                val = ss[key]
                if isinstance(val, list):
                    val = list(val)
                shot[key] = val
        # 人工确认过的台词/情绪/环境音/画面一律以剧本为准
        for key in ("dialogue", "emotion", "ambient_sfx", "ambient_sound"):
            if key in ss:
                shot[key] = ss[key]
        for key in ("start_pose_en", "camera_motion_en", "visual", "action_desc_en"):
            if ss.get(key) not in (None, "", []) and not shot.get(key):
                shot[key] = ss.get(key)
        if ss.get("framing") and not shot.get("framing"):
            shot["framing"] = ss["framing"]
        if ss.get("composition") and not shot.get("composition"):
            shot["composition"] = ss["composition"]
        if sc.get("location") and not shot.get("location"):
            shot["location"] = sc.get("location")
        if ss.get("cast") and not shot.get("cast"):
            shot["cast"] = list(ss["cast"])
        # 显式标记：后续 engine_schedule 不得把人工确认的表演分级当模型猜测覆盖
        shot["performance_type_explicit"] = True
        shot["from_confirmed_screenplay"] = True
    return shots


def write_episode_screenplay(
    crew: CrewLLM,
    novel: dict,
    purify: dict,
    episode: dict,
    *,
    render: dict | None = None,
    asset_manifest: dict | None = None,
    note: str = "",
    progress_cb=None,
) -> dict:
    """单集逐场剧本：输入本集底稿+原文+角色/场景锁+画幅风格，输出可拍摄逐场稿。

    长集（如 10 分钟/600 秒 ≈ 120+ 镜）单次输出会被 max_tokens 截断，因此按
    「目标时长 → 镜头数 → 分段」拆成多轮调用并并发 2 路，最后合并归一化。
    """
    from app.video.novel_cast import character_bible, format_character_block
    from app.video.story_bible import bible_prompt_block

    rend = render or {}
    aspect = rend.get("aspect") or "16:9"
    style_label = rend.get("style_label") or rend.get("style") or "真人"
    kind_label = rend.get("video_kind_label") or rend.get("video_kind") or "短剧场次"
    chars = character_bible(novel)
    purify_chars = list(purify.get("characters") or [])
    if purify_chars:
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
    # 只喂本集相关的人物/场景卡：整本故事设定库有 7k+ 字，全塞进去会超出
    # 本地模型（llama-server -np 4 时单槽 20480 tokens）的上下文窗口。
    ep_cast_names: set[str] = set()
    ep_locs: set[str] = set()
    for nm in episode.get("characters") or []:
        s = str(nm or "").strip()
        if s:
            ep_cast_names.add(s)
    for sc in episode.get("scenes") or []:
        if not isinstance(sc, dict):
            continue
        for nm in sc.get("characters") or []:
            s = str(nm or "").strip()
            if s:
                ep_cast_names.add(s)
        loc = str(sc.get("location") or "").strip()
        if loc:
            ep_locs.add(loc)
    stage_map = {1: "童年陈默", 2: "少年陈默", 3: "青年陈默", 4: "成年陈默"}
    ep_chenmo_stage = stage_map.get(ep_i) if "陈默" in ep_cast_names else ""
    if ep_chenmo_stage:
        ep_cast_names.add(ep_chenmo_stage)
    chenmo_stages = {"童年陈默", "少年陈默", "青年陈默", "成年陈默"}
    if ep_cast_names:
        matched = []
        for c in chars:
            nm = str(c.get("name") or "")
            if not nm:
                continue
            if ep_chenmo_stage and nm in chenmo_stages and nm != ep_chenmo_stage:
                continue
            if nm in ep_cast_names or any(
                k and len(k) >= 2 and (k in nm or nm in k) for k in ep_cast_names if k not in chenmo_stages
            ):
                matched.append(c)
        if matched:
            chars = matched
    loc_rows = []
    for l in purify.get("locations") or []:
        if not isinstance(l, dict):
            continue
        nm = str(l.get("name") or "").strip()
        if not nm:
            continue
        if ep_locs and not (nm in ep_locs or any(nm in x or x in nm for x in ep_locs)):
            continue
        loc_rows.append(
            {
                "name": nm,
                "visual": str(l.get("visual") or "")[:110],
                "lighting": l.get("lighting") or l.get("time_of_day") or "",
            }
        )
    if not loc_rows:
        loc_rows = [
            {"name": str(s.get("location") or "")}
            for s in (purify.get("scenes") or [])
            if isinstance(s, dict) and str(s.get("location") or "").strip()
        ][:10]
    locations_block = json.dumps(loc_rows, ensure_ascii=False)[:1800]
    episode_brief = {
        k: episode.get(k)
        for k in (
            "index", "title", "summary", "core_conflict", "goal", "hook",
            "visual_anchor", "key_props", "core_actions", "target_sec", "chapters",
        )
        if episode.get(k) not in (None, "", [])
    }
    asset_block = (
        "【素材库资产清单（角色 face_id / 场景 scene_id / 声线 voice_id，禁止编造）】\n"
        + json.dumps(asset_manifest, ensure_ascii=False)[:3000]
        + "\n"
        if asset_manifest
        else ""
    )
    story_bible_block = bible_prompt_block(
        novel.get("story_bible") or {},
        char_names=ep_cast_names or None,
        scene_names=ep_locs or None,
        compact=True,
        limit=2600,
    )
    style_block = purify.get("style_bible_block") or ""
    if not style_block:
        try:
            from app.video import style_bible as style_mod

            sb_cur = purify.get("style_bible")
            if isinstance(sb_cur, dict) and sb_cur.get("confirmed"):
                style_block = style_mod.style_prompt_block(sb_cur, ep_i)
        except Exception:
            style_block = ""
    ep_scenes_meta = [
        {
            "scene_no": s.get("scene_no") or i + 1,
            "title": s.get("title") or s.get("name") or "",
            "location": s.get("location") or "",
            "characters": s.get("characters") or s.get("cast") or [],
        }
        for i, s in enumerate(episode.get("scenes") or [])
        if isinstance(s, dict)
    ]
    ep_scenes_block = json.dumps(ep_scenes_meta, ensure_ascii=False) if ep_scenes_meta else "（无预分场，按本集底稿与原文自行分场）"

    def _build_prompt(chunk_block: str = "") -> str:
        return f"""你是短剧逐场编剧（shot_director）。现在只写第 {ep_i} 集的「单集逐场剧本」，供人工确认后再切片。
画幅 {aspect} · 视觉风格 {style_label} · 片种 {kind_label} · 本集目标时长 {ep_sec} 秒。
硬性：
- 只写本集，不要重规划集数，不要写其他集。
- 逐场推进：按场景/地点/时段分场；每个镜头 3～5 秒，全部镜头时长合计约 {ep_sec} 秒。
- 每个镜头必须给出：台词（dialogue，完整一句，不得超长；一句太长就拆成「说话镜 + 倾听反应镜」，禁止截断台词）、
  人物动作起势（start_pose_en）与连续动作时间轴（body_motion_en，按秒描述 0-1.5s / 1.5-3s…）、
  谁说话（speakers）谁倾听（listeners）、多人左中右站位（composition_layout，如 left:角色A, center:角色B, right:角色C；单人 center:角色A）、
  情绪（emotion，具体情绪词）、环境音（ambient_sfx，具体声源）。
- performance_type 八选一：dialogue_closeup / dialogue_small_action / multi_dialogue_small_action / reaction_silent / action_no_dialogue / action_walk_no_dialogue / action_turn_no_dialogue / action_stand_sit_no_dialogue。
- 走位镜头（action_walk_no_dialogue / action_turn_no_dialogue / action_stand_sit_no_dialogue）必须带 scene_need（walk_in / walk_out / cross_screen / stand_up_sit_down / turn_around / multi_blocking）、shot_size（full_body / medium_full，默认 medium_full）、start_pose_en（起步姿态）、end_pose_en（到达姿态：takes two short steps sideways toward screen-left/right while keeping the same distance from the camera and stops at mid-ground；禁止向前走/takes two steps forward）、continuity（screen_direction/from_shot/to_shot/position_match）、dialogue_mode=offscreen_voiceover 或 none、audio_policy；固定中全景/全景、static locked-off，禁 push-in/zoom/pan/dolly/follow 和 walk toward camera / continuous approach，时长 2-4 秒，只走 1-2 步或原地转身。set scene_need=stand_up_sit_down 时按“已坐稳的坐姿状态镜头 / 已站定的站姿状态镜头”设计：首帧直接画好最终坐姿或站姿，只做小幅自然微动作 + 画外音，禁止写完整站→坐/坐→站过渡（H3 3 秒内会头顶出画、脸高翻倍或拉成特写）。
- 走位默认拆镜：中全景走 1-2 步停住（脸占屏 15-25%）→ 中景到达/停住 → 特写说话/反应（有台词才 4 步 + 钉扎）；禁止一条长镜头从全景一路走到大特写；dialogue_walk 默认拆镜，长台词另拆说话镜。
- needs_lipsync：只有说话镜头且 speakers 非空时为 true，此时 lipsync_target 写唯一说话人角色名；倾听/反应/动作/走位镜头 false 且 lipsync_target=null。
- 多人同框同镜只能有一个说话人；另一人闭嘴倾听；一句台词两人都说就拆成两个镜头。
- action_desc_en 必须纯英文（Flux 首帧用），只写纯视觉画面：谁+在哪+穿什么+动作+环境光影+景别；严禁数字/时间/字幕/UI/文字概念。
- 必须继承故事设定库：核心人设/场景/服装/face_id / scene_id / voice_id 不得改写；动态换装/受伤等引用 state_version。
- 台词要口语化、短句、强动作、可拍摄；不要旁白式梗概。
- 旁白/第一人称回忆（成年陈默旁白）：原文里的旁白句必须单独做成 offscreen_voiceover 镜头：dialogue 留空，voiceover_text=旁白原句（可拆成 1-2 句），dialogue_mode="offscreen_voiceover"，needs_lipsync=false，lipsync_target=null，speakers=[]，performance_type=reaction_silent 或 action_no_dialogue（画面人物闭嘴、不开口），每集旁白 2～4 句即可，不要每镜都加旁白；同屏对白必须 dialogue_mode="on_screen"、needs_lipsync=true、lipsync_target=唯一说话人，禁止把旁白和同屏台词混在同一镜。

{_multi_person_rules()}

{_performance_rules()}

本集底稿：
{json.dumps(episode_brief, ensure_ascii=False)}

本集原文：
{source_text or '（无本集原文，仅按底稿写逐场剧本）'}

人设：
{format_character_block(chars)}

主要场景（本集）：
{locations_block}

本集预分场（剧情顺序参考）：
{ep_scenes_block}
{style_block}
{story_bible_block}
{asset_block}
{'补充要求：' + note if note else ''}
{chunk_block}
输出 JSON（只输出一个 JSON 对象）：
{{
  "episode": {ep_i},
  "title": "本集标题",
  "target_sec": {ep_sec},
  "summary": "本集逐场剧本一句话总览",
  "scenes": [
    {{
      "scene_no": 1,
      "title": "场名",
      "location": "场景名（必须来自主要场景/故事设定库）",
      "time_of_day": "深夜/白天/傍晚",
      "emotion": "本场情绪基调",
      "ambient_sfx": "环境音，如 键盘敲击声、空调低鸣",
      "composition_layout": "本场多人站位，如 left:陈兵, right:老周",
      "summary": "本场一句话",
      "shots": [
        {{
          "shot_no": 1,
          "target_sec": 4,
          "framing": "近景/中近景/过肩中景/中远景/全景",
          "composition": "single | ots | wide_group",
          "cast": ["同框所有角色名"],
          "speakers": ["说话人角色名"],
          "listeners": ["同框但闭嘴的倾听者角色名"],
          "needs_lipsync": true,
          "lipsync_target": "说话人角色名或 null",
          "performance_type": "dialogue_closeup | dialogue_small_action | multi_dialogue_small_action | reaction_silent | action_no_dialogue | action_walk_no_dialogue | action_turn_no_dialogue | action_stand_sit_no_dialogue",
          "gesture_level": "none | micro | medium | full_body",
          "scene_need": "walk_in | walk_out | cross_screen | stand_up_sit_down | turn_around | multi_blocking（非走位留空）",
          "shot_size": "full_body | medium_full（走路镜头固定中全景/全景）",
          "dialogue_mode": "none | offscreen_voiceover",
          "audio_policy": "discard_h3_mux_fitted_voiceover | discard_h3_mux_ambient_bgm | discard_h3_mux_silence（无口型镜头）；说话镜头由后端决定",
          "emotion": "具体情绪词",
          "composition_layout": "left:角色A, center:角色B, right:角色C（单人 center:角色A）",
          "start_pose_en": "英文起势描述：景别+身体姿态+手的位置（走位镜头画起步姿态）",
          "end_pose_en": "英文到达姿态（走位镜头必填：走两步后站定/转身朝向；坐姿/站姿状态镜头保持同一姿态与景别）",
          "body_motion_en": "0-1.5s 说话人前倾并抬手小幅度比划；1.5-3s 手放下；listeners blink and nod slightly",
          "camera_motion_en": "static locked-off camera, fixed shot, no camera movement",
          "continuity": {{"screen_direction": "left_to_right | right_to_left | toward_center | away_from_center | in_place", "from_shot": "", "to_shot": "", "position_match": ""}},
          "action_desc_en": "纯英文画面：景别+谁+在哪+穿什么+动作+环境光影",
          "dialogue": "本镜完整台词（无台词留空；走位镜头默认不写同屏台词）",
          "visual": "中文画面描述（谁+在哪+动作+光影+景别）",
          "ambient_sfx": "本镜环境音"
        }}
      ]
    }}
  ]
}}"""

    # 单次调用能稳定产出的镜头数：12 镜 ≈ 50 秒（约 5k tokens），再长会被 max_tokens 截断。
    PER_CHUNK_SHOTS = 12
    total_shots_target = max(6, int(math.ceil(ep_sec / 4.5)))
    n_chunks = max(1, int(math.ceil(total_shots_target / PER_CHUNK_SHOTS)))
    if n_chunks == 1:
        data = crew.ask_json(
            _ground(_build_prompt(), novel, kind="storyboard", web=False),
            temperature=0.55,
            agent="shot_director",
        ) or {}
        script = normalize_episode_screenplay(
            data,
            episode=ep_i,
            target_sec=ep_sec,
            aspect=aspect,
            style_label=style_label,
            title=str(episode.get("title") or f"第{ep_i}集"),
        )
        if not script.get("scenes"):
            raise RuntimeError("逐场剧本生成失败：模型未返回可用场次（请确认本地模型在线后重试）。")
        script["note"] = note
        script["source"] = "episode_draft+source_text+locks+render"
        return script

    # 长集分段生成：镜头数按目标时长分配，每段绑定预分场的一个段落（或同一场的前/中/后段）。
    base_shots = total_shots_target // n_chunks
    rem = total_shots_target % n_chunks
    chunk_specs = []
    n_scenes = len(ep_scenes_meta)
    for k in range(n_chunks):
        c_shots = base_shots + (1 if k < rem else 0)
        c_sec = int(round(c_shots * 4.5))
        seg = ""
        if n_scenes:
            if n_chunks >= n_scenes:
                si = min(n_scenes - 1, (k * n_scenes) // n_chunks)
                local_ix = k - (si * n_chunks + n_scenes - 1) // n_scenes
                part_total = max(1, (n_chunks + n_scenes - 1 - si) // n_scenes)
                part_tag = f"（本场第 {local_ix + 1}/{part_total} 段）" if part_total > 1 else ""
                scm = ep_scenes_meta[si]
            else:
                si = min(n_scenes - 1, k)
                part_tag = ""
                scm = ep_scenes_meta[si]
            seg = (
                f"第{scm.get('scene_no')}场《{scm.get('title')}》{part_tag}；"
                f"地点：{scm.get('location') or '同预分场'}；"
                f"出场人物：{'、'.join(scm.get('characters') or []) or '按剧本'}。"
            )
        else:
            seg = f"按原文剧情顺序推进，本段约占全片 {int(round(100 * k / n_chunks))}%~{int(round(100 * (k + 1) / n_chunks))}%。"
        chunk_block = (
            f"\n【本段任务（第 {k + 1}/{n_chunks} 段）】\n"
            f"- 本集共 {ep_sec} 秒，分 {n_chunks} 段生成；你只写第 {k + 1} 段，约 {max(20, c_sec)} 秒。\n"
            f"- 必须输出 {c_shots} 个完整镜头（每个字段齐全，禁止写“略/同上/其余略”，禁止只给场次提纲）。\n"
            f"- 本段剧情范围：{seg}\n"
            f"- 段间衔接：延续上一段同一场人物/时间/服装/站位，向前推进新动作或新台词，不要重复上一段已拍内容；本段结尾留一个自然动作/台词钩子。\n"
            f"- 每个镜头 visual/body_motion_en 控制在一两句内（不超过 45 字/词），避免冗长重复，确保完整 JSON 不超字数。\n"
        )
        chunk_specs.append((k, c_shots, chunk_block))
    raw_scenes: list[dict] = []
    meta_title = ""
    meta_summary = ""
    meta_logline = ""
    done = 0
    lock = threading.Lock()

    def _run_chunk(spec):
        k, c_shots, blk = spec
        last_data: dict = {}
        for attempt in range(2):
            data0 = crew.ask_json(
                _ground(_build_prompt(blk), novel, kind="storyboard", web=False),
                temperature=0.55 + 0.05 * attempt,
                agent="shot_director",
            ) or {}
            scs = data0.get("scenes") if isinstance(data0.get("scenes"), list) else []
            shots_n = sum(len(s.get("shots") or []) for s in scs if isinstance(s, dict))
            last_data = data0
            if scs and shots_n > 0:
                break
        return k, c_shots, last_data

    def _report(msg: str) -> None:
        if progress_cb:
            try:
                progress_cb(done, n_chunks, msg)
            except Exception:
                pass

    _report(f"逐场剧本：共 {n_chunks} 段（每段约 {PER_CHUNK_SHOTS} 镜），启动生成…")
    from concurrent.futures import ThreadPoolExecutor, as_completed

    chunk_results: dict[int, tuple[int, dict]] = {}
    with ThreadPoolExecutor(max_workers=min(2, n_chunks)) as pool:
        futs = [pool.submit(_run_chunk, sp) for sp in chunk_specs]
        for fut in as_completed(futs):
            k, c_shots, data0 = fut.result()
            scs = data0.get("scenes") if isinstance(data0.get("scenes"), list) else []
            scs = [s for s in scs if isinstance(s, dict)]
            chunk_results[k] = (c_shots, data0)
            if not meta_summary and data0.get("summary"):
                meta_summary = str(data0.get("summary") or "").strip()
            if not meta_logline and data0.get("logline"):
                meta_logline = str(data0.get("logline") or "").strip()
            if not meta_title and data0.get("title"):
                meta_title = str(data0.get("title") or "").strip()
            with lock:
                done += 1
            _report(f"逐场剧本：第 {k + 1}/{n_chunks} 段完成（{sum(len(s.get('shots') or []) for s in scs)} 镜）")

    # 并发完成顺序是乱的：必须按段号 0..n-1 拼接，保证剧情顺序正确。
    for k in range(n_chunks):
        data0 = (chunk_results.get(k) or (0, {}))[1] or {}
        scs = data0.get("scenes") if isinstance(data0.get("scenes"), list) else []
        raw_scenes.extend(s for s in scs if isinstance(s, dict))

    merged = {
        "title": meta_title or str(episode.get("title") or f"第{ep_i}集"),
        "logline": meta_logline,
        "summary": meta_summary or str(episode.get("summary") or ""),
        "scenes": raw_scenes,
    }
    script = normalize_episode_screenplay(
        merged,
        episode=ep_i,
        target_sec=ep_sec,
        aspect=aspect,
        style_label=style_label,
        title=str(episode.get("title") or f"第{ep_i}集"),
    )
    if not script.get("scenes"):
        raise RuntimeError(
            f"逐场剧本分段生成失败：{n_chunks} 段均未返回可用场次（请确认本地模型在线后重试）。"
        )
    script["note"] = note
    script["source"] = "episode_draft+source_text+locks+render"
    script["segmented"] = {"chunks": n_chunks, "requested_shots": total_shots_target}
    return script


def write_crew_pack_for_episode(
    crew: CrewLLM,
    novel: dict,
    purify: dict,
    episode: dict,
    *,
    render: dict | None = None,
    asset_manifest: dict | None = None,
) -> dict:
    """切片对镜：只处理单集（大纲+本集原文片段+资产清单），单镜 3–5 秒。"""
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
    # 只喂本集相关人物/场景（story bible 全量 7k+ 字会顶爆本地模型上下文）
    ep_cast_names: set[str] = set()
    ep_locs: set[str] = set()
    scene_script0 = episode.get("scene_script") if isinstance(episode.get("scene_script"), dict) else None
    if scene_script0:
        for sc in scene_script0.get("scenes") or []:
            if not isinstance(sc, dict):
                continue
            for nm in sc.get("cast") or []:
                s = str(nm or "").strip()
                if s:
                    ep_cast_names.add(s)
            loc0 = str(sc.get("location") or "").strip()
            if loc0:
                ep_locs.add(loc0)
    for nm in episode.get("characters") or []:
        s = str(nm or "").strip()
        if s:
            ep_cast_names.add(s)
    stage_map = {1: "童年陈默", 2: "少年陈默", 3: "青年陈默", 4: "成年陈默"}
    ep_chenmo_stage = stage_map.get(ep_i) if "陈默" in ep_cast_names else ""
    if ep_chenmo_stage:
        ep_cast_names.add(ep_chenmo_stage)
    chenmo_stages = {"童年陈默", "少年陈默", "青年陈默", "成年陈默"}
    if ep_cast_names:
        matched = []
        for c in chars:
            nm = str(c.get("name") or "")
            if not nm:
                continue
            if ep_chenmo_stage and nm in chenmo_stages and nm != ep_chenmo_stage:
                continue
            if nm in ep_cast_names or any(
                k and len(k) >= 2 and (k in nm or nm in k) for k in ep_cast_names if k not in chenmo_stages
            ):
                matched.append(c)
        if matched:
            chars = matched
    loc_rows = []
    for l in purify.get("locations") or []:
        if not isinstance(l, dict):
            continue
        nm = str(l.get("name") or "").strip()
        if not nm:
            continue
        if ep_locs and not (nm in ep_locs or any(nm in x or x in nm for x in ep_locs)):
            continue
        loc_rows.append({"name": nm, "visual": str(l.get("visual") or "")[:110], "lighting": l.get("lighting") or l.get("time_of_day") or ""})
    if not loc_rows:
        loc_rows = [{"name": str(s.get("location") or "")} for s in (purify.get("scenes") or []) if isinstance(s, dict) and str(s.get("location") or "").strip()][:10]
    locations_block = json.dumps(loc_rows, ensure_ascii=False)[:1800]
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
    from app.video.story_bible import bible_prompt_block

    story_bible_block = bible_prompt_block(
        novel.get("story_bible") or {},
        char_names=ep_cast_names or None,
        scene_names=ep_locs or None,
        compact=True,
        limit=2600,
    )
    style_block = ""
    try:
        from app.video import style_bible as style_mod

        sb_cur = purify.get("style_bible")
        if isinstance(sb_cur, dict) and sb_cur.get("confirmed"):
            style_block = style_mod.style_prompt_block(sb_cur, ep_i)
    except Exception:
        style_block = ""
    scene_script = scene_script0
    script_block = ""
    if scene_script and scene_script.get("scenes"):
        script_block = (
            "【已确认的单集逐场剧本（硬约束：切片必须逐镜继承，禁止改写/丢失下列字段）】\n"
            "必须继承：performance_type / body_motion_en / speakers / listeners / "
            "composition_layout / needs_lipsync / lipsync_target；台词、情绪、环境音按剧本保留。\n"
            + json.dumps(scene_script, ensure_ascii=False)[:12000]
            + "\n"
        )
    prompt = f"""你是分镜导演（shot_director）。现在只处理第 {ep_i} 集，把这一集拆成镜头（微观分镜）。
画幅 {aspect} · 视觉风格 {style_label} · 片种 {kind_label}。
硬性：
- 只处理本集，不要重新规划全集数，不要输出其他集的镜头。
- 单镜 3～5 秒（禁止 8～12 秒）。本集总时长约 {ep_sec} 秒，镜头数按总时长÷单镜估算。
- 每个镜头必须绑定资产清单中的 face_id / scene_id（若有）/ voice_id。
- 每个镜头必须输出纯英文 action_desc_en（供 Flux 首帧，禁止中文），只写纯视觉画面（谁+在哪+穿什么+动作+环境光影+景别），例如 "medium shot, upper body framing, a young man sitting at a modern office desk in a dress shirt, dim ambient lighting, office background visible"。
- action_desc_en / prompt 中严禁出现数字、百分比、时间/倒计时/时钟、文字/字幕、warning/error/alert 界面、UI/HUD/overlay、progress bar、代码/日志/数据流等文字概念（这些由后期叠加）。
- 构图按分镜景别：中景必须写 medium shot / upper body，禁止被脸参考图拉成满脸特写；单人镜写 "single person, one face only"。
- 如果某句台词字数过多，请拆成两个镜头：一个说话镜头，一个倾听/反应镜头（勿在一句台词中间截断）。
- 每个分镜的切分必须紧凑，严禁生成没有台词且无新动作推进的冗余过渡镜头。
- prompt / visual 可用中文写清姿态/环境/光影/景别/运镜；action_desc_en 必须纯英文且具体。
- 必须继承故事设定库：核心人设/场景/ID 不得改写；换装/受伤/毁坏等动态变化用 state_version 引用对应状态版本，不要覆盖基础母版。
- 若提供【已确认的单集逐场剧本】，必须按剧本逐镜拆切：不得增删/合并剧本镜头，并逐镜继承 performance_type / body_motion_en / speakers / listeners / composition_layout / needs_lipsync / lipsync_target 与台词/情绪/环境音。

{_multi_person_rules()}

{_performance_rules()}

本集大纲：
{json.dumps(outline_one, ensure_ascii=False)}

本集原文片段（已按集切分，勿索要全文）：
{source_text or '（无原文片段，仅按大纲拆镜）'}

人设：
{format_character_block(chars)}

主要场景（本集）：
{locations_block}
{style_block}
{story_bible_block}
{asset_block}
{script_block}
输出 JSON：
{{
  "shots": [
    {{
      "scene_id": "E{ep_i:02d}_S01",
      "beat_id": "E{ep_i:02d}_S01",
      "shot_id": "E{ep_i:02d}_01",
      "episode": {ep_i},
      "framing": "过肩中景",
      "composition": "ots（双人）| wide_group（三人以上）| single",
      "movement": "缓推",
      "suggested_move": "push_in",
      "cast": ["同框的所有角色，多人场景必须都列出来"],
      "speaker": "说话的角色名（没人说话留空）",
      "silent_cast": ["同框但闭嘴的角色"],
      "location": "",
      "emotion": "紧张、决绝（必填：具体情绪词，禁止留空/禁止写『推进』；见 shot_splitting.md 情绪表）",
      "visual": "",
      "prompt": "",
      "performance_type": "dialogue_closeup | dialogue_small_action | multi_dialogue_small_action | reaction_silent | action_no_dialogue | action_walk_no_dialogue | action_turn_no_dialogue | action_stand_sit_no_dialogue",
      "gesture_level": "none | micro | medium | full_body",
      "scene_need": "walk_in | walk_out | cross_screen | stand_up_sit_down | turn_around | multi_blocking（非走位留空）",
      "shot_size": "full_body | medium_full（走路镜头固定中全景/全景）",
      "dialogue_mode": "none | offscreen_voiceover",
      "audio_policy": "discard_h3_mux_fitted_voiceover | discard_h3_mux_ambient_bgm | discard_h3_mux_silence（无口型镜头）；说话镜头由后端决定",
      "needs_lipsync": true,
      "lipsync_target": "单人角色名或 null",
      "speakers": ["说话人角色名"],
      "listeners": ["同框但闭嘴的角色名"],
      "composition_layout": "left:角色A, center:角色B, right:角色C（单人写 center:角色A）",
      "start_pose_en": "medium shot, upper body, body subtly leaning forward, one hand half raised as if about to gesture, arm clear of the torso",
      "end_pose_en": "走位镜头填英文到达姿态（如已走两步站定/已完成转身朝向/已站起），非走位留空",
      "body_motion_en": "0-1.5s the speaker leans slightly forward and raises one hand in a small gesture; 1.5-3s lowers the hand slowly; listeners blink and nod slightly",
      "camera_motion_en": "static locked-off camera, fixed shot, no camera movement",
      "continuity": {{"screen_direction": "left_to_right | right_to_left | toward_center | away_from_center | in_place", "from_shot": "", "to_shot": "", "position_match": ""}},
      "action_desc_en": "medium two-shot, over-the-shoulder framing, two people in an office with environment visible, Li Ming is speaking, Su Na is listening silently with mouth closed",
      "dialogue": "",
      "target_sec": 4,
      "state_version": "若人物/场景有动态状态版本（换装/受伤/毁坏），填对应版本 id；否则留空",
      "ambient_sfx": "环境音，如 空调低鸣/雨声",
      "ambient_sound": ""
    }}
  ]
}}"""
    data = crew.ask_json(_ground(prompt, novel, kind="storyboard", web=False), temperature=0.55, agent="shot_director") or {}
    shots = [s for s in (data.get("shots") or []) if isinstance(s, dict)]
    if not shots:
        from app.video.engine_schedule import AGENT_SLICE_FAIL

        raise RuntimeError(AGENT_SLICE_FAIL)
    from app.video.engine_schedule import split_overlong_shot
    from app.video.multi_person import split_multi_speaker_shot
    from app.video.prompt_expand import expand_shot_inplace, prompt_too_short

    fixed: list[dict] = []
    for sh in shots:
        sh = dict(sh)
        sh["episode"] = ep_i
        if not sh.get("shot_id"):
            sh["shot_id"] = f"E{ep_i:02d}_{len(fixed)+1:02d}"
        # >8s must split (or raise); never clamp with normalize_clip_sec here
        from app.video.performance import split_walk_progression

        for piece in split_multi_speaker_shot(sh):
            for ov in split_overlong_shot(piece):
                fixed.extend(split_walk_progression(ov))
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
    if scene_script and scene_script.get("scenes"):
        shots = inherit_screenplay_fields(shots, scene_script)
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
单镜 3～5 秒（禁止 8～12 秒）。prompt 必须写明角色外貌/身份（用人设），并带上「{style_label}」「{aspect}」。
景别写在 framing；movement / suggested_move 写运镜（运镜 Agent 稍后细化机器参数）。
【硬约束·提示词】每镜 prompt 必须 ≥80 字，且同时写清：①视觉（姿态/站位/环境/光影）②景别 ③运镜意图；禁止只写「中景」「对话」等空壳。
【纯视觉·禁文字】prompt / visual / action_desc_en 中严禁写数字、百分比、时间/倒计时/时钟、中文/英文 UI、文字/字幕、warning/error/alert 界面、进度条、代码/日志/数据流；这些由后期叠加。中景写 medium shot / upper body，单人写 single person, one face only，禁止把中景写成满脸特写。
{_multi_person_rules()}
{_performance_rules()}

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
      "composition": "ots（双人）| wide_group（三人以上）| single",
      "movement": "缓推",
      "suggested_move": "push_in",
      "cast": [],
      "speaker": "说话的角色名（没人说话留空）",
      "silent_cast": [],
      "location": "",
      "emotion": "紧张（必填：具体情绪词，禁止留空/禁止写『推进』；见 shot_splitting.md 情绪表）",
      "visual": "中文画面描述（姿态/环境/光影）",
      "prompt": "完整可拍提示（含景别+运镜，≥80字）",
      "performance_type": "dialogue_closeup | dialogue_small_action | multi_dialogue_small_action | reaction_silent | action_no_dialogue | action_walk_no_dialogue | action_turn_no_dialogue | action_stand_sit_no_dialogue",
      "gesture_level": "none | micro | medium | full_body",
      "scene_need": "walk_in | walk_out | cross_screen | stand_up_sit_down | turn_around | multi_blocking（非走位留空）",
      "shot_size": "full_body | medium_full",
      "dialogue_mode": "none | offscreen_voiceover",
      "audio_policy": "discard_h3_mux_fitted_voiceover | discard_h3_mux_ambient_bgm | discard_h3_mux_silence（无口型镜头）；说话镜头由后端决定",
      "needs_lipsync": true,
      "lipsync_target": "单人角色名或 null",
      "speakers": [],
      "listeners": [],
      "composition_layout": "",
      "start_pose_en": "",
      "end_pose_en": "",
      "body_motion_en": "",
      "camera_motion_en": "",
      "continuity": {{"screen_direction": "left_to_right | right_to_left | toward_center | away_from_center | in_place", "from_shot": "", "to_shot": "", "position_match": ""}},
      "action_desc_en": "medium shot, upper body framing, a young man in a suit leaning slightly forward, one hand half raised, studio lighting, single person, one face only",
      "target_sec": 4,
      "ambient_sfx": "环境音，如 雨声/叹气",
      "ambient_sound": "环境音，如 雨声/叹气"
    }}
  ]
}}"""
    data = crew.ask_json(_ground(prompt, novel, kind="storyboard", web=False), temperature=0.55, agent="shot_director") or {}
    if not data.get("shots"):
        from app.video.engine_schedule import AGENT_SLICE_FAIL

        raise RuntimeError(AGENT_SLICE_FAIL)

    from app.video.engine_schedule import split_overlong_shot
    from app.video.multi_person import split_multi_speaker_shot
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
        from app.video.performance import split_walk_progression

        for piece in split_multi_speaker_shot(sh):
            for sub in split_overlong_shot(piece):
                for walk_piece in split_walk_progression(sub):
                    if prompt_too_short(walk_piece.get("prompt") or walk_piece.get("visual")):
                        expand_shot_inplace(walk_piece, force=True)
                    fixed.append(walk_piece)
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
  "negative_suffix": "duplicate face, second face, face inside face, double exposure, pasted face, ghosting, text, numbers, digital clock, UI overlay, watermark, different face, oversaturated",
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
            "negative_suffix": "duplicate face, second face, face inside face, double exposure, pasted face, ghosting, text, numbers, digital clock, UI overlay, watermark, subtitle, different face, oversaturated, messy composition",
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
  "characters": [{{"name": "", "face_id": "face_xxx", "age_stage": "", "age_range": "", "role_type": "child/teen/youth/adult/elder", "gender": "", "outfit": "", "era": "", "appearance": "", "wardrobe": [], "props": [], "do_not": ["随意改脸", "换脸"], "ref_prompt": "干净裁切的正面单人母版，头肩构图、纯色背景、无文字无多视图", "ip_adapter": {{"enabled": true, "weight": 0.60, "ref_only_weight": 0.60, "faceid_weight": 0.60, "model": "ip-adapter-sdxl"}}}}],
  "locations": [{{"id": "L1", "name": "", "mood": "", "ref_prompt": ""}}]
}}
硬约束：每个角色必须有稳定且互不相同的 face_id（格式 face_姓名，禁止 face_xxx）；
ref_prompt 必须是单人正面头肩像（1:1，solo, one person only, centered head-and-shoulders portrait, front view, neutral expression, closed mouth, plain light grey background），禁止多视图设定集（reference sheet / side view / full body）与 16:9 宽画幅；
ref_prompt 必须强制写出准确年龄数字/role_type/gender/发型/服装（从人设推断，奶奶爷爷 65–75 岁明确高龄皱纹，童年伙伴是 8–10 岁儿童，不得默认 28/30 岁）；禁止变脸/改名/发型串人/复用同图。"""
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
    prompt = f"""你是生图审核 Agent。检查构图、与描述一致、**是否变脸**，以及画面污染：
- 是否出现双脸套娃 / 第二张脸 / 半透明叠脸重影 / 换脸拼贴；
- 是否出现乱码文字、数字、百分比、时钟倒计时、蓝色 UI/HUD/界面/水印；
- 构图是否按分镜景别（中景必须是 medium shot / upper body，不能变成满脸特写）。
任一项出现 → pass=false，给出 rework_step=storyboard 与 feedback（给分镜重绘的意见）。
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

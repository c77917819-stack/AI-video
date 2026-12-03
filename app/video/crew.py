"""Crew text agents for short-story → video (LLM via novel-qwen)."""

from __future__ import annotations

import json
import math
import re
from typing import Any, Callable

from app.llm import LLMError, LocalLLM

MAX_EPISODES = 60
DEFAULT_EPISODE_SEC = 120  # 短集默认 2 分钟/集
DEFAULT_CLIP_SEC = 10

# 剧情钩子 / 占位文案：禁止写入台词字段
_NON_DIALOGUE_RE = re.compile(
    r"^(集尾留钩|闭环收束|本集对白待填|对白待填|待填对白|推进对白|"
    r"推进本集主线|本集主线推进|无对白|（无对白）|\(无对白\))$"
)


def sanitize_clip_dialogue(text: Any) -> str:
    """台词字段只保留对白；剧情钩子/占位语清空。"""
    s = str(text or "").strip()
    if not s:
        return ""
    if _NON_DIALOGUE_RE.match(s):
        return ""
    return s


def sanitize_dialogue_beats(beats: Any) -> list[str]:
    """过滤 dialogue_beats 中的钩子/占位，只留可说的对白。"""
    out: list[str] = []
    for b in list(beats or []):
        d = sanitize_clip_dialogue(b)
        if d:
            out.append(d)
    return out


def _chapter_body(ch: dict) -> str:
    """Chapter body: prefer full text/draft; fall back to summary (split chapters may omit text in index)."""
    if not isinstance(ch, dict):
        return ""
    body = (ch.get("text") or ch.get("draft") or "").strip()
    if body:
        return body
    return (ch.get("summary") or "").strip()


def _chapter_chars(ch: dict) -> int:
    body = _chapter_body(ch)
    if body:
        return len(body)
    try:
        return max(0, int(ch.get("chars") or 0))
    except (TypeError, ValueError):
        return 0


def chapter_count(novel: dict) -> int:
    chs = list(novel.get("chapters") or [])
    with_body = [c for c in chs if _chapter_body(c) or int(c.get("chars") or 0) > 0]
    if with_body:
        return len(with_body)
    if chs:
        return len(chs)
    meta_n = int(
        (novel.get("meta") or {}).get("chapters")
        or (novel.get("meta") or {}).get("chapter_count")
        or (novel.get("meta") or {}).get("book_chapters")
        or 0
    )
    return max(1, meta_n)


def _novel_word_count(novel: dict) -> int:
    total = 0
    for ch in novel.get("chapters") or []:
        n = _chapter_chars(ch)
        if n:
            total += n
            continue
        total += len(_chapter_body(ch))
    if total:
        return total
    # meta fallback
    meta = novel.get("meta") or {}
    for k in ("word_count", "words", "total_chars"):
        try:
            v = int(meta.get(k) or 0)
            if v > 0:
                return v
        except (TypeError, ValueError):
            pass
    return 0


def suggest_episode_count(novel: dict, *, episode_sec: int = DEFAULT_EPISODE_SEC) -> int:
    """全书规划：默认每集约 2 分钟；按章/体量估集数，多章绝不塌成 1 集。"""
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
    先分集账本，再拆场；默认约 2 分/集；单片约 8–12s。
    """
    # 每集秒数与规划页一致：1–10 分钟（默认 2）；用户传入的集数严格采用，不因篇幅偷偷改小
    ep_sec = max(30, min(600, int(episode_sec or DEFAULT_EPISODE_SEC)))
    c_sec = max(8, min(12, int(clip_sec or DEFAULT_CLIP_SEC)))
    if episode_count is not None and int(episode_count) > 0:
        ep_n = max(1, min(MAX_EPISODES, int(episode_count)))
    else:
        ep_n = max(1, min(MAX_EPISODES, suggest_episode_count(novel, episode_sec=ep_sec)))
    # 仅作导演参考建议，真正片数/秒数/提示词由导演 Agent 按集时长决定
    clips_suggest = max(2, min(12, round(ep_sec / c_sec)))
    clip_sec_final = max(8, min(12, round(ep_sec / max(1, clips_suggest))))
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
        if _chapter_body(c) or int(c.get("chars") or 0) > 0
    ]
    if not chs:
        chs = list(novel.get("chapters") or [])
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
        body = _chapter_body(ch)
        if not body:
            continue
        parts.append(f"## 第{ch.get('number')}章 {ch.get('title') or ''}\n{body}")
    text = "\n\n".join(parts)
    meta = novel.get("meta") or {}
    head = (
        f"书名：{meta.get('title') or ''}\n题材：{meta.get('topic') or ''}\n风格：{meta.get('style') or ''}\n"
        f"字数依据：约 {_novel_word_count(novel)} 字 · {chapter_count(novel)} 章\n\n"
        f"{novel_bible_text(novel)}\n\n"
    )
    return head + text[:limit]


class CrewLLM:
    def __init__(self, llm_factory: Callable[[str], LocalLLM]) -> None:
        self._llm_factory = llm_factory

    def ask_json(self, prompt: str, *, role: str = "write", temperature: float = 0.4) -> dict:
        from app.contextkit import clock_block

        llm = self._llm_factory(role)
        messages = [
            {
                "role": "system",
                "content": (
                    "你是短剧视频剧组中的专职成员（导演/运镜/审美/创意）。只输出一个 JSON 对象，不要 Markdown。"
                    "内容简体中文；禁止乱码；禁止输出 <think> 或思考过程。"
                    "写分镜/片提示必须含：视觉细节（姿态/站位/环境/光影）+ 景别 + 运镜；禁止空壳短句（如仅「中景」「对话」）。"
                    "【今天】以【今天 = Asia/Shanghai 真实日期】为准；禁止把当前年说成 2023。"
                    "涉及时事/趋势/外部事实必须依据【检索摘要】/search_web，勿整段照抄。"
                    f"\n{clock_block()}"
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


def skill_text(name: str, *, limit: int = 2800) -> str:
    """Load app/skills/<name> for crew prompts (empty if missing)."""
    from pathlib import Path

    path = Path(__file__).resolve().parent.parent / "skills" / name
    if not path.is_file():
        return ""
    body = path.read_text(encoding="utf-8").strip()
    if len(body) > limit:
        body = body[: limit - 1] + "…"
    return body


def with_skill(prompt: str, skill_name: str) -> str:
    block = skill_text(skill_name)
    if not block:
        return prompt
    return f"【Skill · {skill_name}】\n{block}\n\n---\n{prompt}"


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
        n = max(1, min(3, int(sc.get("shot_count") or 1)))
        sc["shot_count"] = n
        # scene duration ≈ n × ~10s
        sec = normalize_clip_sec(sc.get("target_sec") or sc.get("approx_sec") or (n * 10))
        if n > 1 and sec < n * 8:
            sec = normalize_clip_sec(n * 10)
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
    dur["clip_sec_default"] = 10
    dur["scene_count"] = len(scenes)
    dur["episode_count"] = data["episode_count_suggest"]
    dur.setdefault("rationale", "按场景规划；单镜约10秒，场景时长≈镜数×单镜；按章/场拆多集")
    return data


def director_purify(
    crew: CrewLLM,
    novel: dict,
    *,
    episode_target: int | None = None,
    episode_sec: int | None = None,
    clip_sec: int | None = None,
    note: str = "",
) -> dict:
    from app.video.novel_cast import character_bible

    cast_names = [c.get("name") for c in character_bible(novel) if c.get("name")][:6]
    cast_hint = "、".join(cast_names) if cast_names else "（从正文推断，姓名须稳定）"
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
    n_ch = int(plan["chapter_count"])
    director_note = (note or "").strip()
    note_block = (
        f"\n人工导演意见（必须优先落实，可改节奏/强调场次/集数侧重点，但仍须输出 {ep_n} 集结构）：\n{director_note}\n"
        if director_note
        else ""
    )
    prompt = f"""你是导演。按【整部小说】规划可拍短剧——先定集数/每集时长，再由你决定每集场次、片数、单片秒数与画面提示（禁止整部糊成 1 集，也禁止每集只 1 场 1 片敷衍）。
硬性：
- 目标集数 episode_count_suggest = {ep_n}（正文 {n_ch} 章）
- 每集时长 episode_sec = {ep_sec} 秒（用户规划）；总时长约 {total_sec} 秒
- 【你规划】每集拆几场、每场 shot_count、每片 target_sec（单片宜 8～12 秒）：使「该集所有场 target_sec 之和 ≈ {ep_sec}」
- 参考（非写死）：单片约 {c_sec}s 时大约 {clips_ep} 片/集——你可按节奏增减，但不得整集只留 1 片
- 每场 action / dialogue_beats 要够厚，便于后拆成多镜画面+台词
每个 scene 必须带 "episode": 1..{ep_n}，并给稳定 location（同地点可复用场景背景图）。
同一集场景连续推进；章与场对应 source_refs.chapter。
规则：地点变/时间跳/人物组合变/冲突节拍变 → 新场景。人物宜少；开篇入题；必须完结闭环。
已知人设角色：{cast_hint}。cast 只能用这些人名（或正文明确配角），禁止改名。
suggested_move ∈ static|push_in|pull_out|pan_left|pan_right|tilt_up|tilt_down|orbit_slow。
{note_block}
正文与设定：
{_clip_text(novel)}

输出 JSON：
{{
  "logline": "",
  "style_brief": "",
  "episode_count_suggest": {ep_n},
  "episode_sec": {ep_sec},
  "clips_per_episode": "由你按集时长自定（整数）",
  "scenes": [
    {{
      "id": "SC01",
      "episode": 1,
      "title": "",
      "location": "办公室",
      "bg_key": "办公室",
      "cast": ["角色"],
      "action": "本场可见动作（构图/光影/姿态写清）",
      "dialogue_beats": ["对白1", "对白2"],
      "emotion": "",
      "framing": "中景",
      "suggested_move": "push_in",
      "shot_count": 3,
      "target_sec": 30,
      "source_refs": [{{"chapter": 1, "quote_hint": ""}}]
    }}
  ],
  "duration": {{
    "total_sec_suggest": {total_sec},
    "total_sec_min": {max(30, total_sec - ep_sec)},
    "total_sec_max": {total_sec + ep_sec},
    "episode_sec": {ep_sec},
    "avg_beat_sec": {c_sec},
    "clip_sec_default": {c_sec},
    "clips_per_episode": "导演自定",
    "tts_pace": "normal",
    "rationale": "片数与秒数由导演按每集 {ep_sec}s 规划"
  }},
  "payoff": ""
}}"""
    data = crew.ask_json(
        _ground(
            with_skill(prompt, "video_director.md"),
            novel,
            kind="director",
            note=director_note,
        ),
        temperature=0.5,
    )
    if not data.get("scenes") and not data.get("beats"):
        title = (novel.get("meta") or {}).get("title") or "短篇"
        data = {
            "logline": (novel.get("meta") or {}).get("topic") or title,
            "style_brief": (novel.get("meta") or {}).get("style") or "",
            "episode_count_suggest": ep_n,
            "episode_sec": ep_sec,
            "clips_per_episode": clips_ep,
            "scenes": _fallback_scenes(novel, episode_target=ep_n),
            "duration": {
                "total_sec_suggest": total_sec,
                "total_sec_min": max(30, total_sec - ep_sec),
                "total_sec_max": total_sec + ep_sec,
                "episode_sec": ep_sec,
                "avg_beat_sec": c_sec,
                "clip_sec_default": c_sec,
                "clips_per_episode": clips_ep,
                "tts_pace": "normal",
                "rationale": plan["rationale"] + "（模型不可用，按章占位）",
            },
            "payoff": "闭环",
        }
    data["episode_count_suggest"] = ep_n
    data["episode_count_target"] = ep_n
    data["episode_sec"] = ep_sec
    data["clips_per_episode_suggest"] = clips_ep
    data["episode_plan"] = plan
    data["episode_ledger"] = build_episode_ledger(novel, plan)
    dur = dict(data.get("duration") or {})
    dur["total_sec_suggest"] = int(dur.get("total_sec_suggest") or total_sec)
    dur["episode_sec"] = ep_sec
    dur["clip_sec_default"] = c_sec
    dur["clips_per_episode_suggest"] = clips_ep
    dur["rationale"] = dur.get("rationale") or plan["rationale"]
    data["duration"] = dur
    # ensure location/bg_key；按场时长补 shot_count（导演未填或仍为 1 时）
    for sc in data.get("scenes") or []:
        loc = (sc.get("location") or sc.get("bg_key") or "主场景").strip() or "主场景"
        sc["location"] = loc
        sc["bg_key"] = normalize_bg_key(sc.get("bg_key") or loc)
        try:
            sc_sec = float(sc.get("target_sec") or sc.get("approx_sec") or 0)
        except (TypeError, ValueError):
            sc_sec = 0.0
        try:
            n = int(sc.get("shot_count") or 0)
        except (TypeError, ValueError):
            n = 0
        if sc_sec > 0 and n < 2:
            # 场够长却只有 1 镜 → 按场时长拆镜数（仍服从导演已给的更大 shot_count）
            n2 = max(1, min(12, round(sc_sec / max(8, c_sec))))
            sc["shot_count"] = max(n, n2)
        elif n <= 0:
            sc["shot_count"] = 1
    out = normalize_purify_scenes(data, episode_target=ep_n, novel=novel)
    # 汇总导演实际规划片数（按 episode 分组）
    by_ep_shots: dict[int, int] = {}
    for sc in out.get("scenes") or []:
        try:
            ei = int(sc.get("episode") or 1)
        except (TypeError, ValueError):
            ei = 1
        try:
            sn = max(1, int(sc.get("shot_count") or 1))
        except (TypeError, ValueError):
            sn = 1
        by_ep_shots[ei] = by_ep_shots.get(ei, 0) + sn
    if by_ep_shots:
        avg = max(1, round(sum(by_ep_shots.values()) / max(1, len(by_ep_shots))))
        out["clips_per_episode"] = avg
        out["clips_per_episode_suggest"] = clips_ep
        out.setdefault("duration", {})["clips_per_episode"] = avg
    else:
        out["clips_per_episode"] = clips_ep
        out["clips_per_episode_suggest"] = clips_ep
    # hard guarantee: multi-chapter novels never collapse to 1 episode after normalize
    used = {int(s.get("episode") or 1) for s in (out.get("scenes") or [])}
    if ep_n > 1 and len(used) < 2 and (out.get("scenes") or []):
        assign_scenes_to_episodes(out["scenes"], ep_n, novel)
        for i, sc in enumerate(out["scenes"]):
            sc["episode"] = min(ep_n, max(1, math.ceil((i + 1) * ep_n / len(out["scenes"]))))
        out["episode_count_suggest"] = ep_n
        # resync beats episode
        for b, sc in zip(out.get("beats") or [], out["scenes"]):
            if isinstance(b, dict):
                b["episode"] = sc.get("episode")
    return out


def script_review(crew: CrewLLM, purify: dict) -> dict:
    prompt = f"""你是提纯审核。检查场次表是否可拍、有无漏主线、时长是否合理、有无违规。
场次：{json.dumps(purify, ensure_ascii=False)[:8000]}
输出 JSON：{{"pass": true, "notes": "", "risks": [], "fix_duration": true}}"""
    data = crew.ask_json(prompt, role="review", temperature=0.2)
    if not data:
        data = {"pass": True, "notes": "自动放行（审核模型不可用，请人确认）", "risks": [], "fix_duration": True}
    data["pass"] = bool(data.get("pass", True))
    return data


def outline_market_review(crew: CrewLLM, outline: dict, *, novel: dict | None = None) -> dict:
    """阶段1：校验分集大纲是否适合短剧市场/用户（完结闭环、钩子、时长）。"""
    meta = (novel or {}).get("meta") or {}
    eps = []
    for e in outline.get("episodes") or []:
        eps.append(
            {
                "index": e.get("index"),
                "title": e.get("title"),
                "goal": e.get("goal"),
                "hook": e.get("hook"),
                "target_sec": e.get("target_sec"),
                "outline": (e.get("outline_text") or e.get("script_text") or "")[:280],
            }
        )
    prompt = f"""你是短剧市场顾问。审这套分集大纲是否适合短剧用户与平台：
1) 每集标题/目标是否抓人；2) 集尾钩子是否够；3) 时长是否匹配短剧节奏；4) 是否适合目标受众；5) 有无违规风险。
书名：{meta.get('title') or ''} · 题材：{meta.get('topic') or ''} · 风格：{meta.get('style') or ''}
大纲：{json.dumps({"episode_count": outline.get("episode_count"), "episode_sec": outline.get("episode_sec"), "episodes": eps}, ensure_ascii=False)[:7000]}
输出 JSON：{{"pass": true, "score": 0, "notes": "", "market_fit": "", "risks": [], "suggestions": []}}"""
    data = crew.ask_json(prompt, role="review", temperature=0.25) or {}
    if not data:
        data = {
            "pass": True,
            "score": 70,
            "notes": "自动放行（审核模型不可用，请人确认大纲）",
            "market_fit": "待人确认",
            "risks": [],
            "suggestions": [],
        }
    data["pass"] = bool(data.get("pass", True))
    data["by"] = "outline_market_review"
    return data


def build_episode_outline(
    novel: dict,
    *,
    plan: dict | None = None,
    ledger: list[dict] | None = None,
    purify: dict | None = None,
) -> dict:
    """阶段1产物：可确认的分集大纲（标题/目标/钩子/内容摘要），不含拆片。"""
    plan = plan or (purify or {}).get("episode_plan") or {}
    ledger = list(ledger or (purify or {}).get("episode_ledger") or [])
    if not ledger:
        ledger = build_episode_ledger(novel, plan)
    ep_n = max(1, int(plan.get("episode_count") or len(ledger) or 1))
    ep_sec = int(plan.get("episode_sec") or DEFAULT_EPISODE_SEC)
    ch_by = {int(c.get("number") or 0): c for c in (novel.get("chapters") or [])}
    # 若导演已给场次，按集汇总成大纲摘要
    by_ep_scenes: dict[int, list[dict]] = {i: [] for i in range(1, ep_n + 1)}
    for sc in _scenes_from_purify(purify or {}):
        try:
            ei = int(sc.get("episode") or 1)
        except (TypeError, ValueError):
            ei = 1
        ei = min(ep_n, max(1, ei))
        by_ep_scenes[ei].append(sc)
    episodes: list[dict] = []
    for i in range(1, ep_n + 1):
        meta = next((e for e in ledger if int(e.get("index") or 0) == i), {}) or {}
        ch_nums = list(meta.get("chapters") or [])
        bits = []
        for n in ch_nums[:6]:
            ch = ch_by.get(int(n)) or {}
            title = ch.get("title") or f"第{n}章"
            summ = (_chapter_body(ch) or "")[:160]
            bits.append(f"· {title}：{summ}" if summ else f"· {title}")
        sc_bits = []
        for sc in by_ep_scenes.get(i) or []:
            act = str(sc.get("action") or sc.get("title") or "").strip()
            if act:
                sc_bits.append(f"- {sc.get('id') or ''} {act[:120]}")
        outline_text = "\n".join(
            [
                f"【{meta.get('title') or f'第{i}集'}】",
                f"目标：{meta.get('goal') or '推进主线'}",
                f"钩子：{meta.get('hook') or ('集尾留钩' if i < ep_n else '闭环收束')}",
                f"时长：约 {ep_sec} 秒",
                "",
                "内容纲要：",
                *(bits or ["· （据规划生成，待补）"]),
                *(["", "导演场次线索：", *sc_bits] if sc_bits else []),
            ]
        ).strip()
        episodes.append(
            {
                "index": i,
                "title": meta.get("title") or f"第{i}集",
                "goal": meta.get("goal") or "",
                "hook": meta.get("hook") or "",
                "chapters": ch_nums,
                "target_sec": float(meta.get("target_sec") or ep_sec),
                "outline_text": outline_text,
                "script_text": outline_text,
                "phase": "outline",
                "clip_count": 0,
                "scenes": [],
            }
        )
    return {
        "format": "video_episode_outline",
        "phase": "outline",
        "agent": "video_screenwriter",
        "skill": "video_screenwriter.md",
        "logline": (purify or {}).get("logline") or (novel.get("meta") or {}).get("topic") or "",
        "style_brief": (purify or {}).get("style_brief") or "",
        "episode_count": ep_n,
        "episode_sec": ep_sec,
        "clip_count": 0,
        "clip_sec": int(plan.get("clip_sec") or DEFAULT_CLIP_SEC),
        "episodes": episodes,
    }


def enrich_episode_outline(
    crew: CrewLLM,
    outline: dict,
    *,
    novel: dict | None = None,
    note: str = "",
) -> dict:
    """编剧 Agent：润色分集标题/目标/钩子/大纲（阶段 A）。"""
    eps = list(outline.get("episodes") or [])
    if not eps:
        return outline
    brief = [
        {
            "index": e.get("index"),
            "title": e.get("title"),
            "goal": e.get("goal"),
            "hook": e.get("hook"),
            "outline": (e.get("outline_text") or e.get("script_text") or "")[:320],
        }
        for e in eps
    ]
    meta = (novel or {}).get("meta") or {}
    prompt = f"""你是短剧编剧。在既定集数与每集时长下，润色分集大纲（标题抓人、目标清晰、集尾钩子、内容纲要可拍）。
禁止拆片/写 clips。人物用原姓名。
书名：{meta.get('title') or ''} · 题材：{meta.get('topic') or ''} · 风格：{meta.get('style') or ''}
集数：{outline.get('episode_count')} · 每集秒：{outline.get('episode_sec')}
人工意见：{(note or '').strip() or '无'}
现有大纲：{json.dumps(brief, ensure_ascii=False)[:6500]}

输出 JSON：
{{
  "episodes": [
    {{"index": 1, "title": "", "goal": "", "hook": "", "outline_text": ""}}
  ]
}}"""
    data = crew.ask_json(
        _ground(with_skill(prompt, "video_screenwriter.md"), novel, kind="director", note=note),
        temperature=0.5,
    ) or {}
    by_i = {
        int(e.get("index") or 0): e
        for e in (data.get("episodes") or [])
        if isinstance(e, dict) and int(e.get("index") or 0) > 0
    }
    if not by_i:
        return outline
    out = dict(outline)
    new_eps = []
    for e in eps:
        ei = int(e.get("index") or 0)
        patch = by_i.get(ei) or {}
        row = dict(e)
        if patch.get("title"):
            row["title"] = str(patch["title"]).strip()
        if patch.get("goal"):
            row["goal"] = str(patch["goal"]).strip()
        if patch.get("hook"):
            row["hook"] = str(patch["hook"]).strip()
        ot = str(patch.get("outline_text") or "").strip()
        if ot:
            row["outline_text"] = ot
            row["script_text"] = ot
        row["phase"] = "outline"
        row["agent"] = "video_screenwriter"
        new_eps.append(row)
    out["episodes"] = new_eps
    out["agent"] = "video_screenwriter"
    out["skill"] = "video_screenwriter.md"
    return out


def format_episode_script_text(ep: dict | None = None) -> str:
    """可读剧本文本：场次标题 + 画面 + 对白（供提纯页编辑）。"""
    ep = ep if isinstance(ep, dict) else {}
    if str(ep.get("script_text") or "").strip():
        return str(ep.get("script_text") or "").strip()
    lines: list[str] = []
    title = str(ep.get("title") or f"第{ep.get('index') or '?'}集").strip()
    goal = str(ep.get("goal") or "").strip()
    hook = str(ep.get("hook") or "").strip()
    lines.append(f"【{title}】")
    if goal:
        lines.append(f"目标：{goal}")
    if hook:
        lines.append(f"钩子：{hook}")
    for sc in ep.get("scenes") or []:
        if not isinstance(sc, dict):
            continue
        sid = sc.get("id") or "场"
        loc = sc.get("location") or ""
        st = sc.get("title") or sid
        lines.append("")
        lines.append(f"■ {sid} · {st}" + (f"（{loc}）" if loc else ""))
        clips = list(sc.get("clips") or [])
        if not clips:
            act = str(sc.get("action") or "").strip()
            if act:
                lines.append(f"画面：{act}")
            for d in sc.get("dialogue_beats") or []:
                if str(d).strip():
                    lines.append(f"对白：{d}")
            continue
        for cl in clips:
            if not isinstance(cl, dict):
                continue
            ord_n = cl.get("ord") or ""
            vis = str(cl.get("visual") or cl.get("action") or "").strip()
            dlg = str(cl.get("dialogue") or "").strip()
            sec = cl.get("target_sec")
            head = f"镜{ord_n}" if ord_n != "" else "镜"
            if sec:
                head += f"（{sec}s）"
            if vis:
                lines.append(f"{head} 画面：{vis}")
            if dlg:
                lines.append(f"{head} 对白：{dlg}")
            if not vis and not dlg:
                lines.append(f"{head}：（空）")
    return "\n".join(lines).strip()


def apply_episode_script_text(ep: dict, text: str) -> dict:
    """把编辑后的剧本文本写回该集：保留结构，更新 script_text，并尽量灌进首场片。"""
    ep = dict(ep or {})
    body = (text or "").strip()
    ep["script_text"] = body
    scenes = list(ep.get("scenes") or [])
    if not scenes:
        scenes = [
            {
                "id": "SC01",
                "title": ep.get("title") or "本集",
                "location": "主场景",
                "cast": [],
                "emotion": "",
                "target_sec": float(ep.get("target_sec") or DEFAULT_EPISODE_SEC),
                "clips": [],
            }
        ]
    sc0 = dict(scenes[0])
    clips = list(sc0.get("clips") or [])
    if not clips:
        clips = [
            {
                "id": f"{sc0.get('id') or 'SC01'}_01",
                "ord": 1,
                "dialogue": "",
                "visual": "",
                "action": "",
                "emotion": "",
                "framing": "中景",
                "suggested_move": "static",
                "cast": [],
                "location": sc0.get("location") or "",
                "bg_key": normalize_bg_key(sc0.get("location")),
                "bg_image": "",
                "target_sec": min(12, max(8, float(ep.get("target_sec") or DEFAULT_CLIP_SEC))),
                "note": "",
            }
        ]
    # 用全文作为可拍摘要：首镜画面；对白行尽量抽出
    dlg_lines = [
        ln.split("对白：", 1)[-1].strip()
        for ln in body.splitlines()
        if "对白：" in ln
    ]
    vis_lines = [
        ln.split("画面：", 1)[-1].strip()
        for ln in body.splitlines()
        if "画面：" in ln
    ]
    cl0 = dict(clips[0])
    if vis_lines:
        cl0["visual"] = vis_lines[0][:500]
        cl0["action"] = vis_lines[0][:500]
    else:
        cl0["visual"] = body[:400]
        cl0["action"] = body[:400]
    if dlg_lines:
        cl0["dialogue"] = dlg_lines[0][:300]
    elif body:
        # 无显式对白标记时，不覆盖已有对白
        cl0.setdefault("dialogue", "")
    clips[0] = cl0
    sc0["clips"] = clips
    scenes[0] = sc0
    ep["scenes"] = scenes
    ep["clip_count"] = sum(len(s.get("clips") or []) for s in scenes)
    return ep


def expand_episode_scene_clips(
    episode: dict,
    *,
    episode_sec: float | int | None = None,
    clip_sec: float | int | None = None,
    min_clips: int | None = None,
) -> dict:
    """硬闸：每场至少 1 片；按集时长补到合理片数（2 分钟集 ≈ 12 片）。"""
    from app.video.face_lock import normalize_clip_sec

    ep = dict(episode or {})
    ep_sec = float(episode_sec or ep.get("target_sec") or DEFAULT_EPISODE_SEC)
    ep_sec = max(30.0, min(600.0, ep_sec))
    c_sec = normalize_clip_sec(clip_sec or ep.get("clip_sec") or DEFAULT_CLIP_SEC)
    scenes_in = list(ep.get("scenes") or [])
    # 无场：整集拆片
    want = int(min_clips or 0) or max(2, min(24, round(ep_sec / max(8, c_sec))))
    want = max(1, min(36, want))

    framing_cycle = ["远景", "中景", "中近景", "近景", "中景", "特写"]
    move_cycle = ["static", "push_in", "static", "pan_right", "pull_out", "orbit_slow"]

    def _mk_clip(sid: str, i: int, *, visual: str, dialogue: str, cast, loc, emotion, framing, move, sec) -> dict:
        return {
            "id": f"{sid}_{i+1:02d}",
            "ord": i + 1,
            "dialogue": dialogue or "",
            "visual": visual or "",
            "action": visual if i == 0 else "",
            "emotion": emotion or "",
            "framing": framing or "中景",
            "suggested_move": move or "static",
            "cast": list(cast or []),
            "location": loc or "",
            "bg_key": normalize_bg_key(loc),
            "bg_image": "",
            "target_sec": normalize_clip_sec(sec),
            "note": "",
        }

    if not scenes_in:
        sid = "SC01"
        clips = []
        base = str(ep.get("outline_text") or ep.get("goal") or ep.get("title") or "本集推进").strip()
        for i in range(want):
            clips.append(
                _mk_clip(
                    sid,
                    i,
                    visual=f"{base} · 镜{i+1}/{want}。构图清晰，人物动作可读，光影层次。",
                    dialogue="",
                    cast=[],
                    loc="",
                    emotion="",
                    framing=framing_cycle[i % len(framing_cycle)],
                    move=move_cycle[i % len(move_cycle)],
                    sec=c_sec,
                )
            )
        ep["scenes"] = [
            {
                "id": sid,
                "title": ep.get("title") or sid,
                "location": "",
                "cast": [],
                "emotion": "",
                "target_sec": float(ep_sec),
                "clips": clips,
            }
        ]
        ep["clip_count"] = len(clips)
        ep["target_sec"] = float(ep_sec)
        return ep

    # 每场至少 1 片；总片数不足 want 时按场均摊加片
    n_sc = len(scenes_in)
    base_each = max(1, want // n_sc)
    rem = max(0, want - base_each * n_sc)
    scenes_out: list[dict] = []
    total = 0
    for si, sc in enumerate(scenes_in):
        sc = dict(sc or {})
        sid = str(sc.get("id") or f"SC{si+1:02d}")
        existing = [dict(c) for c in (sc.get("clips") or []) if isinstance(c, dict)]
        need = max(1, base_each + (1 if si < rem else 0))
        # 尊重已有更多片
        need = max(need, len(existing), int(sc.get("shot_count") or 0) or 0)
        need = max(1, min(12, need))
        action = str(sc.get("action") or sc.get("title") or sc.get("summary") or "").strip()
        dialogues = sanitize_dialogue_beats(sc.get("dialogue_beats") or [])
        if not dialogues:
            dialogues = sanitize_dialogue_beats(
                [str(c.get("dialogue") or "").strip() for c in existing if c.get("dialogue")]
            )
        cast = list(sc.get("cast") or (existing[0].get("cast") if existing else []) or [])
        loc = sc.get("location") or (existing[0].get("location") if existing else "") or ""
        emotion = sc.get("emotion") or ""
        scene_sec = float(sc.get("target_sec") or sc.get("approx_sec") or (need * c_sec))
        per = normalize_clip_sec(scene_sec / need)
        clips_out: list[dict] = []
        for i in range(need):
            if i < len(existing):
                cl = dict(existing[i])
                cl["id"] = cl.get("id") or f"{sid}_{i+1:02d}"
                cl["ord"] = i + 1
                cl["target_sec"] = normalize_clip_sec(cl.get("target_sec") or per)
                if not cl.get("visual"):
                    cl["visual"] = f"{action} · 镜{i+1}/{need}" if action else f"{sid} 镜{i+1}"
                cl["dialogue"] = sanitize_clip_dialogue(cl.get("dialogue"))
                clips_out.append(cl)
            else:
                dlg = sanitize_clip_dialogue(
                    dialogues[i] if i < len(dialogues) else (dialogues[0] if dialogues and i == 0 else "")
                )
                vis = action if action else (sc.get("title") or sid)
                if need > 1:
                    vis = f"{vis} · 镜{i+1}/{need}"
                clips_out.append(
                    _mk_clip(
                        sid,
                        i,
                        visual=vis,
                        dialogue=dlg,
                        cast=cast,
                        loc=loc,
                        emotion=emotion,
                        framing=sc.get("framing") or framing_cycle[i % len(framing_cycle)],
                        move=sc.get("suggested_move") or move_cycle[i % len(move_cycle)],
                        sec=per,
                    )
                )
        total += len(clips_out)
        scenes_out.append(
            {
                "id": sid,
                "title": sc.get("title") or sid,
                "location": loc,
                "cast": cast,
                "emotion": emotion,
                "bg_key": sc.get("bg_key") or normalize_bg_key(loc),
                "bg_image": sc.get("bg_image") or "",
                "target_sec": float(sum(float(c.get("target_sec") or per) for c in clips_out)),
                "shot_count": len(clips_out),
                "clips": clips_out,
            }
        )
    ep["scenes"] = scenes_out
    ep["clip_count"] = total
    ep["target_sec"] = float(ep.get("target_sec") or ep_sec)
    return ep


def heal_screenplay_clips(
    screenplay: dict,
    *,
    plan: dict | None = None,
) -> dict:
    """Ensure every episode has scenes expanded to clips (一场≥1片)."""
    sp = dict(screenplay or {})
    plan = plan or {}
    ep_sec = int(plan.get("episode_sec") or sp.get("episode_sec") or DEFAULT_EPISODE_SEC)
    clip_sec = int(plan.get("clip_sec") or sp.get("clip_sec") or DEFAULT_CLIP_SEC)
    min_clips = max(2, min(24, round(ep_sec / max(8, clip_sec))))
    eps = []
    total = 0
    for e in sp.get("episodes") or []:
        healed = expand_episode_scene_clips(
            e, episode_sec=ep_sec, clip_sec=clip_sec, min_clips=min_clips
        )
        if not str(healed.get("script_text") or "").strip():
            healed["script_text"] = format_episode_script_text(healed)
        eps.append(healed)
        total += int(healed.get("clip_count") or 0)
    sp["episodes"] = eps
    sp["clip_count"] = total
    sp["format"] = sp.get("format") or "video_screenplay"
    sp["phase"] = "densified" if total else sp.get("phase")
    return sp


def build_screenplay(
    purify: dict,
    *,
    plan: dict | None = None,
    ledger: list[dict] | None = None,
    novel: dict | None = None,
) -> dict:
    """小说提纯 → 可见视频剧本：集 → 场 → 片（台词/画面/时长）。硬保证 episodes 非空。"""
    from app.video.face_lock import normalize_clip_sec

    plan = plan or purify.get("episode_plan") or {}
    ledger = list(ledger or purify.get("episode_ledger") or [])
    scenes = _scenes_from_purify(purify)
    ep_n = max(
        1,
        int(
            plan.get("episode_count")
            or purify.get("episode_count_suggest")
            or purify.get("episode_count_target")
            or (max((int(s.get("episode") or 1) for s in scenes), default=1))
        ),
    )
    # 无场次时：用小说/章摘要硬产占位场，禁止空 screenplay
    if not scenes:
        if novel:
            scenes = _fallback_scenes(novel, episode_target=ep_n)
        else:
            scenes = []
            for ei in range(1, ep_n + 1):
                meta = next((e for e in ledger if int(e.get("index") or 0) == ei), {}) or {}
                scenes.append(
                    {
                        "id": f"SC{ei:02d}",
                        "episode": ei,
                        "title": meta.get("title") or f"第{ei}集开场",
                        "location": "主场景",
                        "cast": [],
                        "action": meta.get("goal") or "推进本集主线",
                        # 钩子只写在 episode.hook，勿塞进台词
                        "dialogue_beats": [],
                        "emotion": "",
                        "framing": "中景",
                        "suggested_move": "static",
                        "shot_count": max(2, min(8, int(meta.get("clips_suggest") or 4))),
                        "target_sec": float(meta.get("target_sec") or plan.get("episode_sec") or DEFAULT_EPISODE_SEC),
                        "source_refs": [{"chapter": c} for c in (meta.get("chapters") or [])[:4]],
                    }
                )
        # 写回 purify 供后续 UI / confirm
        if isinstance(purify, dict) and scenes:
            purify["scenes"] = scenes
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
        ep_scene_list = list(by_ep.get(ei) or [])
        # 该集仍空：再补一场，保证每集有剧本
        if not ep_scene_list:
            ep_scene_list = [
                {
                    "id": f"E{ei:02d}SC01",
                    "episode": ei,
                    "title": meta.get("title") or f"第{ei}集",
                    "location": "主场景",
                    "cast": [],
                    "action": meta.get("goal") or "本集主线推进",
                    # 钩子只写在 episode.hook，勿塞进台词
                    "dialogue_beats": [],
                    "emotion": "",
                    "framing": "中景",
                    "suggested_move": "static",
                    "shot_count": max(2, min(6, int(meta.get("clips_suggest") or 3))),
                    "target_sec": float(meta.get("target_sec") or plan.get("episode_sec") or DEFAULT_EPISODE_SEC),
                }
            ]
        for sc in ep_scene_list:
            sid = sc.get("id") or f"SC{len(ep_scenes)+1:02d}"
            # 片数跟导演 shot_count / 场时长走；缺省按场时长，至少 1
            try:
                n = int(sc.get("shot_count") or 0)
            except (TypeError, ValueError):
                n = 0
            scene_sec = float(sc.get("target_sec") or sc.get("approx_sec") or 0)
            if n <= 0 and scene_sec > 0:
                n = max(1, min(12, round(scene_sec / max(8, clip_sec_default))))
            # 对白节拍也可推片数
            dlg_n = len(list(sc.get("dialogue_beats") or []))
            n = max(1, n, min(6, dlg_n) if dlg_n else 0)
            n = max(1, min(12, n))
            if scene_sec <= 0:
                scene_sec = float(n * clip_sec_default)
            per = normalize_clip_sec(scene_sec / n)
            dialogues = sanitize_dialogue_beats(sc.get("dialogue_beats") or [])
            action = str(sc.get("action") or "")
            clips = []
            for i in range(n):
                sec = per
                if i == n - 1:
                    sec = normalize_clip_sec(max(per, scene_sec - per * (n - 1)))
                raw_dlg = (
                    dialogues[i]
                    if i < len(dialogues)
                    else ("；".join(dialogues) if dialogues and i == 0 else "")
                )
                dlg = sanitize_clip_dialogue(raw_dlg)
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
                    "shot_count": len(clips),
                    "clips": clips,
                }
            )
        ep_out = {
            "index": ei,
            "title": meta.get("title") or f"第{ei}集",
            "goal": meta.get("goal") or "",
            "hook": meta.get("hook") or "",
            "target_sec": float(meta.get("target_sec") or plan.get("episode_sec") or ep_sec or DEFAULT_EPISODE_SEC),
            "clip_count": ep_clip_n,
            "scenes": ep_scenes,
        }
        # 一场≥1片；按时长补足本集片数
        ep_out = expand_episode_scene_clips(
            ep_out,
            episode_sec=ep_out["target_sec"],
            clip_sec=clip_sec_default,
        )
        ep_out["script_text"] = format_episode_script_text(ep_out)
        total_clips += int(ep_out.get("clip_count") or 0) - ep_clip_n
        episodes_out.append(ep_out)
    return {
        "format": "video_screenplay",
        "logline": purify.get("logline") or "",
        "style_brief": purify.get("style_brief") or "",
        "episode_count": ep_n,
        "clip_count": sum(int(e.get("clip_count") or 0) for e in episodes_out),
        "episode_sec": int(plan.get("episode_sec") or DEFAULT_EPISODE_SEC),
        "clip_sec": clip_sec_default,
        "episodes": episodes_out,
        "phase": "densified",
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
                dialogue = sanitize_clip_dialogue(cl.get("dialogue") or "")
                prompt = visual
                if dialogue:
                    prompt = f"{visual}. Dialogue: {dialogue}" if visual else f"Dialogue: {dialogue}"
                lip = str(cl.get("lip_plan") or cl.get("lip_scheme") or "").strip().lower()
                if lip in {"native_audio", "hunyuan", "h3_native"}:
                    lip = "h3"
                if lip in {"tts", "tts+latentsync", "tts_latentsync", "skipped"}:
                    lip = "latentsync"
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
                if lip:
                    shot["lip_plan"] = lip
                    shot["lip_scheme"] = lip
                    shot["lip_plan_explicit_skip"] = lip == "skip"
                    shot["camera"] = {"lip_plan": lip}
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
    data = crew.ask_json(prompt, temperature=0.55)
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
    locks: dict | None = None,
) -> dict:
    """按本集时长请导演 Agent 重规划场次/片数/秒数/提示词（不写死片数）。"""
    from app.video.face_lock import normalize_clip_sec

    ep = dict(episode)
    ep_sec = int(episode_sec or ep.get("target_sec") or DEFAULT_EPISODE_SEC)
    ep_sec = max(30, min(600, ep_sec))
    c_sec = normalize_clip_sec(clip_sec or 10)
    # clips_target 仅参考；真正片数由导演 Agent 按 ep_sec 决定
    hint_n = int(clips_target or 0) or None
    suggestion = (note or "").strip() or (
        f"按本集时长 {ep_sec} 秒，由你决定场次数、片数、每片秒数与画面/台词提示词；"
        "单片宜 8～12 秒；画面含构图/光影/动作/人物并加厚；禁止整集只 1 场 1 片。"
    )
    loc_names = [
        str(l.get("name") or "").strip()
        for l in ((locks or {}).get("locations") or [])
        if isinstance(l, dict) and str(l.get("name") or "").strip()
    ]

    flat: list[tuple[dict, dict]] = []
    for sc in ep.get("scenes") or []:
        for cl in sc.get("clips") or []:
            flat.append((sc, cl))

    def _ground(out: dict) -> dict:
        try:
            from app.video.flux_prompt import ground_episode_cast_to_locks

            return ground_episode_cast_to_locks(out, locks)
        except Exception:
            return out

    if crew is not None:
        try:
            densified = _llm_densify_episode(
                crew,
                ep,
                clips_hint=hint_n,
                clip_sec=c_sec,
                episode_sec=ep_sec,
                note=suggestion,
                location_names=loc_names,
            )
            got = sum(len(s.get("clips") or []) for s in (densified or {}).get("scenes") or [])
            scene_n = len((densified or {}).get("scenes") or [])
            # 接受条件：片数≥场数（一场至少一片）且不少于 2
            if densified and got >= max(2, scene_n):
                densified = expand_episode_scene_clips(
                    densified, episode_sec=ep_sec, clip_sec=c_sec, min_clips=hint_n
                )
                densified["rewrite_note"] = suggestion
                densified["rewrite_clips"] = densified.get("clip_count") or got
                densified["densified"] = True
                densified["planned_by"] = "director_agent"
                return _ground(densified)
            if densified and scene_n:
                # LLM 场次可用但片不够 → 按场展开，勿丢场
                densified = expand_episode_scene_clips(
                    densified, episode_sec=ep_sec, clip_sec=c_sec, min_clips=hint_n
                )
                densified["rewrite_note"] = suggestion
                densified["rewrite_clips"] = densified.get("clip_count")
                densified["densified"] = True
                densified["planned_by"] = "director_agent+expand"
                return _ground(densified)
        except Exception:
            pass

    # 规则兜底：保留已有场次，按场展开（禁止打成 1～2 场）
    if ep.get("scenes"):
        out = expand_episode_scene_clips(
            ep, episode_sec=ep_sec, clip_sec=c_sec, min_clips=hint_n or None
        )
        out["rewrite_note"] = suggestion
        out["rewrite_clips"] = out.get("clip_count")
        out["densified"] = True
        out["planned_by"] = "rule_expand_scenes"
        if not str(out.get("script_text") or "").strip():
            out["script_text"] = format_episode_script_text(out)
        return _ground(out)

    n_fallback = max(2, min(12, round(ep_sec / max(8, c_sec))))
    out = expand_episode_scene_clips(
        {**ep, "scenes": []},
        episode_sec=ep_sec,
        clip_sec=c_sec,
        min_clips=n_fallback,
    )
    out["rewrite_note"] = suggestion
    out["rewrite_clips"] = out.get("clip_count")
    out["densified"] = True
    out["planned_by"] = "rule_fallback"
    if not str(out.get("script_text") or "").strip():
        out["script_text"] = format_episode_script_text(out)
    return _ground(out)


def _llm_densify_episode(
    crew: CrewLLM,
    episode: dict,
    *,
    clips_hint: int | None,
    clip_sec: float,
    episode_sec: int,
    note: str = "",
    location_names: list[str] | None = None,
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
        else f"- 参考单片约 {int(clip_sec)} 秒（8～12），片数由你定\n"
    )
    loc_pool = [n for n in (location_names or []) if n and n not in {"主场景", "场景"}]
    if not loc_pool:
        loc_pool = [n for n in (location_names or []) if n]
    loc_rule = (
        f"- location 必须从锁定场景里选（优先具体名，禁止空泛「主场景」）：{json.dumps(loc_pool, ensure_ascii=False)}\n"
        if loc_pool
        else "- location 写具体地点名（如「办公室主场景」），禁止空泛「主场景」/「场景」\n"
    )
    prompt = f"""你是本集导演。按「集时长」规划本集场次、片数、每片秒数与画面/台词提示词。
硬性：
- 本集总时长 ≈ {episode_sec} 秒（所有场 target_sec 之和、所有片 target_sec 之和都应接近此值）
- 片数、场次数、每片秒数由你决定；禁止整集只有 1 场 1 片
{hint_line}{loc_rule}- 每片 visual ≥60 字，含构图/景别、光影、人物姿态或动作、环境；环境必须与 location 一致（办公室≠庭院）
- 每片必须给英文 flux_prompt：结合本镜画面、角色、场景，写清主体/动作/环境/光影；特写加 closed mouth / first-frame still；禁止空壳词缀（如仅 high detail / Flux still frame / cinematic shot）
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
          "flux_prompt": "English Flux prompt: subject, action, environment, lighting, closed mouth first frame",
          "target_sec": {int(clip_sec)}
        }}
      ]
    }}
  ]
}}"""
    data = crew.ask_json(with_skill(prompt, "video_slice.md"), temperature=0.55) or {}
    scenes = data.get("scenes") if isinstance(data, dict) else None
    if not isinstance(scenes, list) or not scenes:
        return None
    out = dict(episode)
    out["title"] = data.get("title") or out.get("title")
    out["goal"] = data.get("goal") or out.get("goal")
    out["hook"] = data.get("hook") or out.get("hook")
    out["target_sec"] = float(data.get("target_sec") or episode_sec)
    out["planned_by"] = "video_slice"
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
                    "flux_prompt": str(cl.get("flux_prompt") or "").strip(),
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
    locks: dict | None = None,
) -> dict:
    """重写本集：导演按集时长重规划片数/秒数/提示词，再必要时润色偏短片。"""
    suggestion = (note or "").strip() or (
        "按本集时长规划场次与片数；画面可拍（构图光影动作人物）、台词加厚；单片 8～12 秒。"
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
            locks=locks,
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
2) 时长是否合理（单片约 8～12s，整集节奏）
3) 人物一致性（出场角色是否连贯）
4) 台词与画面是否匹配
集：{json.dumps({"index": episode_sp.get("index"), "title": episode_sp.get("title"), "clip_count": episode_sp.get("clip_count")}, ensure_ascii=False)}
剧本片：{json.dumps(clips_sp, ensure_ascii=False)[:5000]}
生产状态：{json.dumps(prod_sum, ensure_ascii=False)[:1500]}
人工关注：{hint or "无"}
输出 JSON：{{"pass": true, "score": 0, "notes": "", "issues": [{{"clip_id":"", "severity":"", "severity":""}}], "fix_clips": []}}"""
    data = crew.ask_json(prompt, role="review", temperature=0.2) or {}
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
        n = max(1, min(3, int(sc.get("shot_count") or 1)))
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


def write_crew_pack(crew: CrewLLM, novel: dict, purify: dict, *, render: dict | None = None) -> dict:
    """描述撰稿 + 表演指导 + 摄影师：按场景拆镜、定时长。"""
    from app.video.face_lock import normalize_clip_sec
    from app.video.novel_cast import character_bible, format_character_block

    rend = render or {}
    aspect = rend.get("aspect") or "16:9"
    style_label = rend.get("style_label") or rend.get("style") or "真人"
    kind_label = rend.get("video_kind_label") or rend.get("video_kind") or "短剧场次"
    chars = character_bible(novel)
    scenes = _scenes_from_purify(purify)
    prompt = f"""你同时扮演：描述撰稿、表演指导、摄影师。画幅 {aspect} · 视觉风格 {style_label} · 片种 {kind_label}。
【硬约束】以场景为单位拆镜：每个 scene 拆 shot_count 镜（1～3），该场所有镜 target_sec 之和 ≈ 场景 target_sec。
单镜约 8～12 秒。prompt 必须写明角色外貌/身份（用人设），并带上「{style_label}」「{aspect}」。
景别写在 framing；movement / suggested_move 写运镜（运镜 Agent 稍后细化机器参数）。
【硬约束·提示词】每镜 prompt 必须 ≥80 字，且同时写清：①视觉（姿态/站位/环境/光影）②景别 ③运镜意图；禁止只写「中景」「对话」等空壳。

人设：
{format_character_block(chars)}

书讯：{(novel.get('meta') or {})}
场景表：{json.dumps(scenes, ensure_ascii=False)[:7500]}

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
      "target_sec": 10
    }}
  ]
}}"""
    data = crew.ask_json(
        _ground(with_skill(prompt, "video_crew.md"), novel, kind="storyboard"),
        temperature=0.55,
    )
    if not data.get("shots"):
        shots = _fallback_shots_from_scenes(scenes, aspect=aspect, style_label=style_label)
        data = {
            "descriptions": [
                {
                    "scene_id": s.get("id"),
                    "beat_id": s.get("id"),
                    "visual": s.get("action"),
                    "prompt": s.get("action"),
                    "negative": "text, watermark, different face",
                }
                for s in scenes
            ],
            "performance": [
                {
                    "scene_id": s.get("id"),
                    "beat_id": s.get("id"),
                    "emotion": s.get("emotion"),
                    "blocking": "",
                    "eyeline": "",
                }
                for s in scenes
            ],
            "shots": shots,
        }

    by_scene = {s.get("id"): s for s in scenes if s.get("id")}
    for sh in data.get("shots") or []:
        sid = sh.get("scene_id") or sh.get("beat_id")
        if sid and not sh.get("scene_id"):
            sh["scene_id"] = sid
        if sid and not sh.get("beat_id"):
            sh["beat_id"] = sid
        sc = by_scene.get(sid) or {}
        sh["target_sec"] = normalize_clip_sec(sh.get("target_sec") or sc.get("target_sec") or 10)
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
        # 导演落镜后立刻规则补齐短提示（审美审前）
        from app.video.prompt_expand import expand_shot_inplace, prompt_too_short

        if prompt_too_short(sh.get("prompt") or sh.get("visual")):
            expand_shot_inplace(sh, force=True)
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
    data = crew.ask_json(with_skill(prompt, "video_camera.md"), temperature=0.35)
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
    data = crew.ask_json(
        _ground(with_skill(prompt, "video_creative.md"), novel, kind="creative"),
        temperature=0.55,
    )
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
    data = crew.ask_json(
        _ground(with_skill(prompt, "video_aesthetic.md"), novel, kind="storyboard"),
        role="review",
        temperature=0.35,
    )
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
    data = crew.ask_json(
        _ground(with_skill(prompt, "video_cast.md"), novel, kind="cast"),
        temperature=0.45,
    )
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
    data = crew.ask_json(prompt, role="review", temperature=0.1)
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
    data = crew.ask_json(prompt, role="review", temperature=0.1)
    if not data:
        data = {"pass": True, "notes": "配音审占位放行", "rework_step": "tts", "feedback": ""}
    return _normalize_review(data, default_rework="tts")


def clip_review(crew: CrewLLM, clip: dict, *, face_gate_result: dict | None = None) -> dict:
    prompt = f"""你是成片审核 Agent。检查单片能否进合集；变脸则 pass=false。
按问题选 rework_step：脸/构图→storyboard；声音→tts；运镜/成片→render。写清 feedback。
片信息：{json.dumps(clip, ensure_ascii=False)[:2200]}
锁脸闸：{json.dumps(face_gate_result or {}, ensure_ascii=False)[:1500]}
输出 JSON：{{"pass": true, "face_ok": true, "notes": "", "rework_step": "render", "feedback": ""}}"""
    data = crew.ask_json(prompt, role="review", temperature=0.1)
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
    data = crew.ask_json(prompt, role="review", temperature=0.1)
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

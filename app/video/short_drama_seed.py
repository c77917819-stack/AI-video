"""短剧编剧 Agent 的结构化底稿 → 小说/视频项目 落盘适配。

点「根据对话创建短剧」后：
1. 生成 novel.json（meta.format = short_drama，meta.project_type = short_drama）；
2. 把分集大纲写成 chapters（每集一份结构化原文，供集解析切分）；
3. 把角色/场景写入 story_bible 与 memory，供提纯/集解析/定妆继承；
4. 初始化 video/project.json（type = short_drama），分析小说视为已完成，
   流水线从「提纯 → 集解析 → 冻结设定 → 定妆 → 切片对镜」直接进入。

注意：不覆盖/不修改任何已有短篇或长篇项目；本模块只服务于新建的 short_drama 项目。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.video import story_bible as bible_mod
from app.video.render_spec import STYLE_PRESETS, resolve_size

MAX_EPISODES = 200
DEFAULT_EPISODE_COUNT = 24
DEFAULT_EPISODE_SEC = 120
DEFAULT_CLIP_SEC = 6


def _s(v: Any, limit: int = 0) -> str:
    s = str(v or "").strip()
    if limit and len(s) > limit:
        return s[:limit]
    return s


def _as_int(v: Any, default: int = 0) -> int:
    try:
        if isinstance(v, bool):
            return int(v)
        if isinstance(v, (int, float)):
            return int(v)
        txt = str(v or "").strip()
        if not txt:
            return default
        import re

        m = re.search(r"-?\d+", txt)
        return int(m.group(0)) if m else default
    except Exception:
        return default


def _as_str_list(v: Any) -> list[str]:
    if isinstance(v, list):
        out = []
        for x in v:
            if isinstance(x, dict):
                txt = _s(x.get("name") or x.get("title") or x.get("text") or x.get("desc"))
            else:
                txt = _s(x)
            if txt and txt not in out:
                out.append(txt)
        return out
    if isinstance(v, str) and v.strip():
        parts = [p.strip(" -•\t") for p in v.replace("，", ",").replace("、", ",").split(",")]
        return [p for p in parts if p]
    return []


def _normalize_episode(row: dict, index: int, ep_sec: int) -> dict:
    """归一化单集，但**保留分场厚剧本字段**（scenes/closing_empty_shot/core 等不丢）。

    早期版本只保留摘要/冲突/钩子，保存底稿时会把导入的逐场剧本压成 4 句摘要；
    这里改为以原始 row 为底，只归一化已知字段，未知/扩展字段原样保留。
    """
    import copy as _copy

    out = dict(row or {})
    target_sec = max(30, min(600, _as_int(row.get("target_sec") or row.get("duration"), ep_sec) or ep_sec))
    core = _s(row.get("core")) or _s(row.get("core_conflict") or row.get("conflict") or row.get("goal"))
    hook = _s(row.get("hook") or row.get("ending_hook") or row.get("cliffhanger"))
    summary = _s(row.get("summary") or row.get("description") or row.get("content"))
    out.update(
        {
            "index": index,
            "episode_id": _s(row.get("episode_id")) or f"EP{index:02d}",
            "title": _s(row.get("title")) or f"第{index}集",
            "summary": summary[:240] if summary else (core[:240] if core else ""),
            "core": core,
            "core_conflict": _s(row.get("core_conflict") or row.get("conflict") or row.get("goal") or core),
            "hook": hook,
            "duration": target_sec,
            "duration_sec": target_sec,
            "target_sec": target_sec,
            "visual_anchor": _s(row.get("visual_anchor") or row.get("visual") or row.get("anchor"), 240),
            "key_props": _as_str_list(row.get("key_props") or row.get("props")),
            "core_actions": _as_str_list(row.get("core_actions") or row.get("actions")),
        }
    )
    # 逐场剧本 / 旁白对白 / 收尾空镜 / 校验结果等扩展字段整段保留
    for k in (
        "scenes",
        "scenes_count",
        "closing_empty_shot",
        "hook_detail",
        "motifs",
        "compliance_notes",
        "raw_lines",
        "source_text",
        "source_char_count",
        "characters",
        "dialogue_cards",
        "validation",
        "confirmed",
        "frozen",
        "stale",
        "emotion",
        "core_lines",
    ):
        if k in row:
            out[k] = _copy.deepcopy(row[k]) if k in {"scenes", "closing_empty_shot", "hook_detail", "dialogue_cards", "validation"} else row[k]
    if not out.get("scenes_count") and isinstance(out.get("scenes"), list):
        out["scenes_count"] = len(out["scenes"])
    return out


def _normalize_character(row: dict) -> dict:
    name = _s(row.get("name") or row.get("character"))
    out = dict(row or {})
    out.update(
        {
            "name": name,
            "role": _s(row.get("role") or row.get("position")) or "配角",
            "gender": _s(row.get("gender") or row.get("sex")),
            "age_range": _s(row.get("age_range") or row.get("age")),
            "appearance": _s(row.get("appearance") or row.get("look") or row.get("description"), 800),
            "clothing": _s(row.get("clothing") or row.get("costume") or row.get("wardrobe"), 400),
            "personality": _s(row.get("personality") or row.get("character") or row.get("traits"), 400),
            "voice_hint": _s(row.get("voice_hint") or row.get("voice") or row.get("voice_suggestion"), 200),
            "contrast": _s(row.get("contrast") or row.get("memory_point") or row.get("tagline"), 200),
        }
    )
    for k in ("stage_cards", "face_id", "voice_id", "stage", "stage_key", "narration_voice_id"):
        if k in row:
            out[k] = row[k]
    return out


def _normalize_location(row: dict) -> dict:
    name = _s(row.get("name") or row.get("location") or row.get("scene"))
    out = dict(row or {})
    out.update(
        {
            "name": name,
            "visual": _s(row.get("visual") or row.get("description") or row.get("look"), 600),
            "lighting": _s(row.get("lighting") or row.get("light"), 160),
            "time_of_day": _s(row.get("time_of_day") or row.get("time"), 80),
            "note": _s(row.get("note") or row.get("usage") or row.get("props"), 240),
        }
    )
    return out


def _aspect_of(raw: dict, style_advice: str) -> str:
    joined = " ".join(
        [
            _s(raw.get("aspect")),
            _s(raw.get("aspect_ratio")),
            _s(raw.get("画幅")),
            style_advice,
        ]
    ).lower()
    if "9:16" in joined or "竖屏" in joined or "竖版" in joined:
        return "9:16"
    if "16:9" in joined or "横屏" in joined or "横版" in joined:
        return "16:9"
    if "1:1" in joined:
        return "1:1"
    return "9:16"


def _style_of(raw: dict, style_advice: str) -> str:
    declared = _s(raw.get("style") or raw.get("visual_style")).lower()
    blob = f"{declared} {style_advice}".lower()
    if "3d" in blob or "三维" in blob or "cgi" in blob:
        return "3d"
    if "国漫" in blob or "动漫" in blob or "二次元" in blob or "anime" in blob:
        return "anime"
    if "漫画" in blob or "comic" in blob:
        return "comic"
    if "水墨" in blob or "ink" in blob:
        return "ink"
    if "真人" in blob or "写实" in blob or "live" in blob:
        return "live"
    if declared in STYLE_PRESETS:
        return declared
    return "live"


def normalize_short_drama_draft(
    raw: dict | None,
    *,
    user_bits: list[str] | None = None,
    fallback_title: str = "",
) -> dict[str, Any]:
    """把 LLM/人工整理出的短剧 JSON 归一化为稳定底稿结构。"""
    data = raw if isinstance(raw, dict) else {}
    user_text = "\n".join([b for b in (user_bits or []) if b]).strip()

    style_advice = _s(
        data.get("style_advice") or data.get("style_suggestion") or data.get("visual_advice") or ""
    )
    aspect = _aspect_of(data, style_advice)
    style = _style_of(data, style_advice)
    style_label = STYLE_PRESETS[style]["label"]

    req_n = _as_int(data.get("episode_count") or data.get("episodes_count"), 0)
    ep_sec = max(
        30,
        min(
            600,
            _as_int(data.get("episode_sec") or data.get("seconds_per_episode"), DEFAULT_EPISODE_SEC)
            or DEFAULT_EPISODE_SEC,
        ),
    )
    raw_eps = data.get("episodes") if isinstance(data.get("episodes"), list) else []
    episodes: list[dict] = []
    for i, row in enumerate(raw_eps, start=1):
        if not isinstance(row, dict):
            continue
        idx = _as_int(row.get("index") or row.get("episode") or row.get("no"), i) or i
        episodes.append(_normalize_episode(row, idx, ep_sec))
    # 按集号排序并去重，保持 1..N 连续（模型偶发重复/跳号时修正）
    episodes.sort(key=lambda e: int(e.get("index") or 0))
    fixed_eps: list[dict] = []
    used_idx: set[int] = set()
    for ep in episodes:
        idx = int(ep.get("index") or 0)
        if idx < 1 or idx in used_idx:
            idx = len(fixed_eps) + 1
        if idx in used_idx:
            continue
        used_idx.add(idx)
        ep["index"] = idx
        fixed_eps.append(ep)
    episodes = fixed_eps[:MAX_EPISODES]
    if episodes:
        ep_n = len(episodes)
        for i, ep in enumerate(episodes, start=1):
            ep["index"] = i
    else:
        ep_n = max(1, min(MAX_EPISODES, req_n or DEFAULT_EPISODE_COUNT))
        episodes = [
            {
                "index": i,
                "title": f"第{i}集",
                "summary": "",
                "core_conflict": "",
                "hook": "",
                "target_sec": ep_sec,
                "visual_anchor": "",
                "key_props": [],
                "core_actions": [],
            }
            for i in range(1, ep_n + 1)
        ]

    characters: list[dict] = []
    for row in data.get("characters") if isinstance(data.get("characters"), list) else []:
        if not isinstance(row, dict):
            continue
        c = _normalize_character(row)
        if c["name"]:
            characters.append(c)
    if not characters:
        characters = [
            {
                "name": "主角",
                "role": "主角",
                "gender": "",
                "age_range": "",
                "appearance": "",
                "clothing": "",
                "personality": "",
                "voice_hint": "",
                "contrast": "",
            }
        ]

    locations: list[dict] = []
    for row in data.get("locations") if isinstance(data.get("locations"), list) else []:
        if not isinstance(row, dict):
            continue
        loc = _normalize_location(row)
        if loc["name"]:
            locations.append(loc)

    title = _s(data.get("title") or data.get("name") or fallback_title)
    if not title and user_text:
        first = user_text.splitlines()[0].strip()
        title = _s(first.lstrip("《").split("》")[0], 30)
    title = title or "未命名短剧"
    logline = _s(
        data.get("logline")
        or data.get("one_line")
        or data.get("topic")
        or (characters[0]["name"] if characters else ""),
        400,
    )

    draft = {
        "project_type": "short_drama",
        "format": "short_drama",
        "title": title,
        "logline": logline,
        "genre": _s(data.get("genre") or "都市/职场") or "都市/职场",
        "tone": _s(data.get("tone") or ""),
        "episode_count": ep_n,
        "episode_sec": ep_sec,
        "aspect": aspect,
        "style": style,
        "style_label": style_label,
        "style_advice": style_advice or f"{aspect} · {style_label}写实/统一光影材质",
        "episodes": episodes,
        "characters": characters,
        "locations": locations,
        "key_props": _as_str_list(data.get("key_props")),
        "visual_anchors": _as_str_list(data.get("visual_anchors")),
        "missing": _as_str_list(data.get("missing")),
        "ready": bool(data.get("ready", True)),
        "source_text": _s(data.get("source_text")) or user_text,
    }
    # 保留解析/合规/风格/阶段卡等扩展字段（不静默丢法）
    for k in (
        "compliance_rules",
        "compliance_tags",
        "style_bible",
        "stage_cards",
        "parse_validation",
        "import_meta",
        "era",
        "narration_voice_id",
        "narration_voice",
    ):
        if k in data:
            draft[k] = data[k]
    return draft


def build_story_bible_from_draft(draft: dict) -> dict[str, Any]:
    chars = []
    for i, c in enumerate(draft.get("characters") or [], start=1):
        name = _s(c.get("name"))
        if not name:
            continue
        identity_bits = [x for x in (_s(c.get("personality")), _s(c.get("contrast"))) if x]
        card = {
            "name": name,
            "role": c.get("role") or "角色",
            "gender": c.get("gender") or "",
            "age_range": c.get("age_range") or "",
            "appearance": c.get("appearance") or "",
            "clothing": c.get("clothing") or "",
            "voice_hint": c.get("voice_hint") or "",
            "identity": "；".join(identity_bits),
            "face_id": f"face_{name}",
            "voice_id": "",
            "ref_images": [],
        }
        chars.append(bible_mod.normalize_card(card, kind="character"))
    scenes = []
    for i, loc in enumerate(draft.get("locations") or [], start=1):
        name = _s(loc.get("name"))
        if not name:
            continue
        card = {
            "name": name,
            "visual": loc.get("visual") or "",
            "lighting": loc.get("lighting") or "",
            "time_of_day": loc.get("time_of_day") or "",
            "mood": loc.get("note") or "",
            "scene_id": f"scene_{i:03d}",
            "bg_key": name,
            "ref_images": [],
        }
        scenes.append(bible_mod.normalize_card(card, kind="scene"))
    return bible_mod.normalize_story_bible(
        {
            "version": 1,
            "source": "short_drama_agent",
            "characters": chars,
            "scenes": scenes,
        }
    )


def episode_source_text(ep: dict) -> str:
    full = _s(ep.get("source_text"))
    if full:
        return full
    raw_lines = ep.get("raw_lines")
    if isinstance(raw_lines, list) and raw_lines:
        return "\n".join(str(x) for x in raw_lines)
    props = "、".join(ep.get("key_props") or []) or "—"
    actions = "、".join(ep.get("core_actions") or []) or "—"
    lines = [
        f"第{ep.get('index')}集 {ep.get('title') or ''}".strip(),
        f"摘要：{ep.get('summary') or '—'}",
        f"核心冲突：{ep.get('core_conflict') or '—'}",
        f"结尾钩子：{ep.get('hook') or '—'}",
        f"视觉锚点：{ep.get('visual_anchor') or '—'}",
        f"关键道具：{props}",
        f"核心动作：{actions}",
    ]
    return "\n".join(lines)


def build_chapters_from_draft(draft: dict) -> list[dict[str, Any]]:
    chapters: list[dict[str, Any]] = []
    for ep in draft.get("episodes") or []:
        idx = int(ep.get("index") or 0)
        if idx < 1:
            continue
        text = episode_source_text(ep)
        chapters.append(
            {
                "number": idx,
                "title": ep.get("title") or f"第{idx}集",
                "status": "planned",
                "summary": ep.get("summary") or "",
                "text": text,
                "chars": len(text),
                "target": len(text),
            }
        )
    return chapters


def _purify_characters(draft: dict) -> list[dict]:
    out = []
    for c in draft.get("characters") or []:
        name = _s(c.get("name"))
        if not name:
            continue
        out.append(
            {
                "name": name,
                "role": c.get("role") or "",
                "gender": c.get("gender") or "",
                "age_range": c.get("age_range") or "",
                "appearance": c.get("appearance") or "",
                "clothing": c.get("clothing") or "",
                "personality": c.get("personality") or "",
                "voice_hint": c.get("voice_hint") or "",
                "contrast": c.get("contrast") or "",
                "face_id": f"face_{name}",
            }
        )
    return out


def _purify_locations(draft: dict) -> list[dict]:
    out = []
    for loc in draft.get("locations") or []:
        name = _s(loc.get("name"))
        if not name:
            continue
        out.append(
            {
                "name": name,
                "visual": loc.get("visual") or "",
                "lighting": loc.get("lighting") or "",
                "time_of_day": loc.get("time_of_day") or "",
                "note": loc.get("note") or "",
                "bg_key": name,
            }
        )
    return out


def seed_video_project(
    store_root: Path,
    novel_id: str,
    draft: dict,
    *,
    title: str = "",
) -> dict[str, Any]:
    """初始化 short_drama 视频项目（project.type = short_drama），分析小说视为完成。"""
    from app.video.project import ensure_project, save_project
    from app.video.workflow import ensure_workflow, mark_completed

    ep_n = int(draft.get("episode_count") or len(draft.get("episodes") or []) or DEFAULT_EPISODE_COUNT)
    ep_n = max(1, min(MAX_EPISODES, ep_n))
    ep_sec = max(30, min(600, int(draft.get("episode_sec") or DEFAULT_EPISODE_SEC)))
    aspect = str(draft.get("aspect") or "9:16")
    style = str(draft.get("style") or "live")
    if style not in STYLE_PRESETS:
        style = "live"
    style_label = STYLE_PRESETS[style]["label"]
    clips_ep = max(2, min(20, round(ep_sec / DEFAULT_CLIP_SEC)))
    clip_sec = max(4, min(8, round(ep_sec / max(1, clips_ep))))
    w, h = resolve_size(aspect, "720p")
    total_sec = ep_n * ep_sec
    project_title = title or draft.get("title") or "未命名短剧"

    proj = ensure_project(store_root, novel_id, title=project_title)
    proj["type"] = "short_drama"
    proj["project_type"] = "short_drama"
    proj["derived_project_type"] = "short_drama"
    proj["source"] = "native_short_drama"
    proj["source_label"] = "原生短剧"
    proj["source_format"] = "short_drama"
    proj["title"] = project_title
    proj["aspect"] = aspect
    render = dict(proj.get("render") or {})
    render.update(
        {
            "aspect": aspect,
            "resolution": "720p",
            "width": w,
            "height": h,
            "style": style,
            "style_label": style_label,
            "video_kind": "short_drama",
            "video_kind_label": "短剧场次",
            "confirmed": False,
        }
    )
    proj["render"] = render
    locks = dict(proj.get("locks") or {})
    style_lock = dict(locks.get("style") or {})
    style_lock.update(
        {
            "aspect": aspect,
            "visual_style": style,
            "visual_style_label": style_label,
            "medium": style_label,
            "resolution": "720p",
            "size": [w, h],
        }
    )
    locks["style"] = style_lock
    proj["locks"] = locks

    bibles = bible_mod.normalize_story_bible(build_story_bible_from_draft(draft))
    proj["story_bible"] = bibles
    proj["short_drama"] = draft

    chars_purify = _purify_characters(draft)
    locs_purify = _purify_locations(draft)
    if chars_purify:
        locks["characters"] = [
            {
                "name": c["name"],
                "role": c.get("role") or "",
                "gender": c.get("gender") or "",
                "appearance": c.get("appearance") or "",
                "clothing": c.get("clothing") or "",
                "voice_hint": c.get("voice_hint") or "",
                "face_id": c.get("face_id") or f"face_{c['name']}",
                "ref_images": [],
            }
            for c in chars_purify
        ]
    if locs_purify:
        locks["locations"] = [
            {
                "id": f"L{i + 1}",
                "name": loc["name"],
                "visual": loc.get("visual") or "",
                "lighting": loc.get("lighting") or "",
                "time_of_day": loc.get("time_of_day") or "",
                "bg_key": loc.get("bg_key") or loc["name"],
                "ref_images": [],
            }
            for i, loc in enumerate(locs_purify)
        ]
    proj["locks"] = locks

    proj["episode_count"] = ep_n
    proj["episode_count_target"] = ep_n
    proj["episode_sec"] = ep_sec
    # 先不锁定 purify：让导演提纯保存一次规划并锁定（UI 主按钮会落在「提纯」）
    proj["episode_count_locked"] = False
    proj["episode_plan"] = {
        "episode_count": ep_n,
        "episode_sec": ep_sec,
        "clip_sec": clip_sec,
        "clips_per_episode": clips_ep,
        "total_sec": total_sec,
        "user_locked": False,
        "source": "short_drama_agent",
        "rationale": f"短剧编剧底稿：{ep_n} 集 × {ep_sec} 秒",
    }
    dur = dict(proj.get("duration") or {})
    dur.update(
        {
            "status": "planned",
            "total_sec": total_sec,
            "episode_sec": ep_sec,
            "clip_sec": clip_sec,
            "clips_per_episode": clips_ep,
            "suggest": {
                "episode_count": ep_n,
                "episode_sec": ep_sec,
                "total_sec_suggest": total_sec,
            },
            "confirmed": False,
        }
    )
    proj["duration"] = dur

    characters_analysis = [
        {
            "name": c["name"],
            "role": c.get("role") or "",
            "gender": c.get("gender") or "",
            "appearance": c.get("appearance") or "",
            "identity": c.get("personality") or "",
            "face_id": c.get("face_id") or f"face_{c['name']}",
        }
        for c in chars_purify
    ]
    locations_analysis = [
        {
            "name": loc["name"],
            "note": loc.get("visual") or loc.get("note") or "",
            "visual": loc.get("visual") or "",
            "lighting": loc.get("lighting") or "",
            "time_of_day": loc.get("time_of_day") or "",
        }
        for loc in locs_purify
    ]
    proj["novel_analysis"] = {
        "done": True,
        "summary": {
            "title": project_title,
            "format": "short_drama",
            "logline": draft.get("logline") or "",
            "theme": draft.get("genre") or "",
            "tone": draft.get("tone") or "",
            "protagonist": chars_purify[0]["name"] if chars_purify else "",
            "style_advice": draft.get("style_advice") or "",
        },
        "characters": characters_analysis,
        "locations": locations_analysis,
    }
    proj["purify"] = {
        "logline": draft.get("logline") or "",
        "style_brief": draft.get("style_advice") or f"{aspect} · {style_label}",
        "characters": chars_purify,
        "locations": locs_purify,
        "scenes": [],
        "beats": [],
        "episodes": draft.get("episodes") or [],
        "purify_steps": {
            "plan_saved": False,
            "outline": False,
            "assets_from_outline": False,
            "source_text_split": False,
        },
        "source": "short_drama_agent",
    }
    draft_eps = [e for e in (draft.get("episodes") or []) if isinstance(e, dict)]
    ep_shells = []
    for i in range(1, ep_n + 1):
        e = draft_eps[i - 1] if i - 1 < len(draft_eps) else {}
        src_text = episode_source_text({**e, "index": i}) if e else ""
        ep_shells.append(
            {
                "index": i,
                "title": e.get("title") or f"第{i}集",
                "summary": e.get("summary") or "",
                "goal": e.get("core_conflict") or "",
                "hook": e.get("hook") or "",
                "target_sec": ep_sec,
                "chapters": [i],
                "source_text": src_text,
                "source_char_count": len(src_text),
                "clips": [],
                "status": "planned",
                "assemble": "",
            }
        )
    proj["episodes"] = ep_shells
    proj["status"] = "analyzed"
    proj["phase"] = "purify"
    ensure_workflow(proj)
    mark_completed(proj, "analyze_novel")
    # mark_completed 会把 stage 推进到下一个未完成阶段；ensure purify 未完成
    proj["status"] = "analyzed"
    proj["phase"] = "purify"
    saved = save_project(store_root, proj)
    return saved


def novel_meta_extras_from_draft(draft: dict) -> dict[str, Any]:
    """写入 novel.meta 的扩展字段（create_novel 只认基础字段）。"""
    ep_n = int(draft.get("episode_count") or DEFAULT_EPISODE_COUNT)
    ep_sec = int(draft.get("episode_sec") or DEFAULT_EPISODE_SEC)
    return {
        "title": draft.get("title") or "未命名短剧",
        "topic": draft.get("logline") or draft.get("title") or "",
        "logline": draft.get("logline") or "",
        "synopsis": draft.get("logline") or "",
        "genre": draft.get("genre") or "都市/职场",
        "style": draft.get("style_advice") or "短剧，强钩子，快节奏，可拍摄",
        "format": "short_drama",
        "project_type": "short_drama",
        "episode_count": ep_n,
        "episode_sec": ep_sec,
        "aspect": draft.get("aspect") or "9:16",
        "style_label": draft.get("style_label") or "真人",
        "style_advice": draft.get("style_advice") or "",
        "target_chapters": ep_n,
        "book_chapters": ep_n,
    }


def novel_payload_extras_from_draft(draft: dict, *, user_text: str = "", chat_id: str = "") -> dict[str, Any]:
    """写入 novel 顶层：short_drama / story_bible / chapters / memory / idea / architecture。"""
    bible = build_story_bible_from_draft(draft)
    chapters = build_chapters_from_draft(draft)
    mem_chars = []
    for c in draft.get("characters") or []:
        name = _s(c.get("name"))
        if not name:
            continue
        state_bits = [x for x in (_s(c.get("personality")), _s(c.get("contrast"))) if x]
        mem_chars.append(
            {
                "name": name,
                "role": c.get("role") or "",
                "state": "；".join(state_bits) or "初登场",
                "appearance": c.get("appearance") or "",
                "clothing": c.get("clothing") or "",
                "voice_hint": c.get("voice_hint") or "",
                "weight": 1,
            }
        )
    idea = {
        "hooks": [draft.get("logline") or ""] if draft.get("logline") else [],
        "core_conflict": (draft.get("episodes") or [{}])[0].get("core_conflict") or "",
        "recommended_route": "短剧编剧底稿 → 视频工作室（提纯→集解析→定妆→切片对镜）",
        "audience": draft.get("genre") or "",
        "risks": draft.get("missing") or [],
    }
    arch = {
        "title": draft.get("title") or "",
        "core_seed": draft.get("logline") or "",
        "style_notes": draft.get("style_advice") or "",
        "characters": [
            {
                "name": c.get("name"),
                "role": c.get("role"),
                "identity": c.get("personality"),
                "appearance": c.get("appearance"),
                "clothing": c.get("clothing"),
                "voice_hint": c.get("voice_hint"),
            }
            for c in draft.get("characters") or []
            if c.get("name")
        ],
        "first_volume": {
            "title": "第一季",
            "theme": draft.get("logline") or "",
            "conflict": (draft.get("episodes") or [{}])[0].get("core_conflict") or "",
            "events": [
                f"第{e.get('index')}集 {e.get('title')}：{e.get('hook') or e.get('summary') or ''}"
                for e in (draft.get("episodes") or [])[:12]
            ],
        },
    }
    return {
        "short_drama": draft,
        "story_bible": bible,
        "chapters": chapters,
        "memory": {
            "characters": mem_chars,
            "short_term": draft.get("logline") or "",
            "long_term": [],
            "world_facts": [],
            "foreshadowing": [],
            "character_state": [
                {"name": c["name"], "state": c.get("state") or "", "weight": 1} for c in mem_chars
            ],
        },
        "idea": idea,
        "architecture": arch,
        "source_text": (user_text or "")[:20000],
    }


def short_drama_summary_text(draft: dict) -> str:
    """给聊天/面板展示的紧凑摘要。"""
    eps = draft.get("episodes") or []
    return json.dumps(
        {
            "title": draft.get("title"),
            "episode_count": draft.get("episode_count"),
            "episode_sec": draft.get("episode_sec"),
            "aspect": draft.get("aspect"),
            "style_advice": draft.get("style_advice"),
            "episodes": len(eps),
            "characters": [c.get("name") for c in draft.get("characters") or []],
            "locations": [l.get("name") for l in draft.get("locations") or []],
        },
        ensure_ascii=False,
    )

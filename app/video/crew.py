"""Crew text agents for short-story → video (LLM via novel-qwen)."""

from __future__ import annotations

import json
from typing import Any, Callable

from app.llm import LLMError, LocalLLM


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


class CrewLLM:
    def __init__(self, llm_factory: Callable[[str], LocalLLM]) -> None:
        self._llm_factory = llm_factory

    def ask_json(self, prompt: str, *, role: str = "write", temperature: float = 0.4) -> dict:
        llm = self._llm_factory(role)
        messages = [
            {
                "role": "system",
                "content": (
                    "你是短剧视频剧组中的专职成员。只输出一个 JSON 对象，不要 Markdown。"
                    "画幅固定 16:9。内容简体中文。"
                ),
            },
            {"role": "user", "content": prompt},
        ]
        try:
            return llm.chat_json(messages, temperature=temperature)
        except (LLMError, RuntimeError, Exception):
            return {}


def _fallback_scenes(novel: dict) -> list[dict]:
    from app.video.novel_cast import character_bible

    cast0 = [c.get("name") for c in character_bible(novel) if c.get("name")][:3] or ["主角"]
    return [
        {
            "id": "SC01",
            "title": "开端",
            "location": "主场景",
            "cast": cast0,
            "action": "冲突开始",
            "dialogue_beats": ["点题对白"],
            "emotion": "紧张",
            "framing": "中景",
            "suggested_move": "push_in",
            "shot_count": 1,
            "target_sec": 10,
            "source_refs": [],
        },
        {
            "id": "SC02",
            "title": "加压",
            "location": "主场景",
            "cast": cast0[:1] or ["主角"],
            "action": "压力升级",
            "dialogue_beats": ["对峙"],
            "emotion": "压迫",
            "framing": "近景",
            "suggested_move": "push_in",
            "shot_count": 1,
            "target_sec": 10,
            "source_refs": [],
        },
        {
            "id": "SC03",
            "title": "收束",
            "location": "主场景",
            "cast": cast0[:1] or ["主角"],
            "action": "结局兑现",
            "dialogue_beats": ["收束"],
            "emotion": "释然",
            "framing": "全景",
            "suggested_move": "pull_out",
            "shot_count": 1,
            "target_sec": 10,
            "source_refs": [],
        },
    ]


def normalize_purify_scenes(data: dict) -> dict:
    """Ensure scenes[] is primary; sync beats[] for兼容旧字段。"""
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
        synced_beats.append(
            {
                "id": sid,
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
    dur.setdefault("rationale", "按场景规划；单镜约10秒，场景时长≈镜数×单镜")
    return data


def director_purify(crew: CrewLLM, novel: dict) -> dict:
    from app.video.novel_cast import character_bible

    cast_names = [c.get("name") for c in character_bible(novel) if c.get("name")][:6]
    cast_hint = "、".join(cast_names) if cast_names else "（从正文推断，姓名须稳定）"
    prompt = f"""你是导演。按【场景】规划短篇可拍结构（不是按字数切）。
规则：地点变/时间跳/人物组合变/冲突节拍变 → 新场景。人物宜少；开篇入题；必须完结闭环。
已知人设角色：{cast_hint}。cast 只能用这些人名（或正文明确配角），禁止改名。
每个场景必须给出：本场总时长 target_sec、建议拆镜数 shot_count(1～3)、主导运镜 suggested_move
（static|push_in|pull_out|pan_left|pan_right|tilt_up|tilt_down|orbit_slow）。

正文与设定：
{_clip_text(novel)}

输出 JSON：
{{
  "logline": "",
  "style_brief": "",
  "episode_count_suggest": 1,
  "scenes": [
    {{
      "id": "SC01",
      "title": "",
      "location": "",
      "cast": ["角色"],
      "action": "本场可见动作",
      "dialogue_beats": ["对白要点"],
      "emotion": "",
      "framing": "中景",
      "suggested_move": "push_in",
      "shot_count": 1,
      "target_sec": 10,
      "source_refs": [{{"chapter": 1, "quote_hint": ""}}]
    }}
  ],
  "duration": {{
    "total_sec_suggest": 60,
    "total_sec_min": 45,
    "total_sec_max": 120,
    "avg_beat_sec": 10,
    "clip_sec_default": 10,
    "tts_pace": "normal",
    "rationale": "按场景定时长；单镜约10秒"
  }},
  "payoff": ""
}}"""
    data = crew.ask_json(prompt, temperature=0.5)
    if not data.get("scenes") and not data.get("beats"):
        title = (novel.get("meta") or {}).get("title") or "短篇"
        data = {
            "logline": (novel.get("meta") or {}).get("topic") or title,
            "style_brief": (novel.get("meta") or {}).get("style") or "",
            "episode_count_suggest": 1,
            "scenes": _fallback_scenes(novel),
            "duration": {
                "total_sec_suggest": 30,
                "total_sec_min": 24,
                "total_sec_max": 90,
                "avg_beat_sec": 10,
                "clip_sec_default": 10,
                "tts_pace": "normal",
                "rationale": "模型不可用时的占位场景；单镜约10秒",
            },
            "payoff": "闭环",
        }
    return normalize_purify_scenes(data)


def script_review(crew: CrewLLM, purify: dict) -> dict:
    prompt = f"""你是提纯审核。检查场次表是否可拍、有无漏主线、时长是否合理、有无违规。
场次：{json.dumps(purify, ensure_ascii=False)[:8000]}
输出 JSON：{{"pass": true, "notes": "", "risks": [], "fix_duration": true}}"""
    data = crew.ask_json(prompt, role="review", temperature=0.2)
    if not data:
        data = {"pass": True, "notes": "自动放行（审核模型不可用，请人确认）", "risks": [], "fix_duration": True}
    data["pass"] = bool(data.get("pass", True))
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
景别写在 framing；movement 可先沿用场景 suggested_move（运镜 Agent 稍后细化）。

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
      "prompt": "",
      "target_sec": 10
    }}
  ]
}}"""
    data = crew.ask_json(prompt, temperature=0.55)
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
    data["scene_count"] = len(scenes)
    data["scenes"] = scenes
    return data


def plan_camera_moves(crew: CrewLLM, purify: dict, shots: list[dict]) -> list[dict]:
    """运镜 Agent：按场景为每镜写 camera 参数（失败则规则兜底）。"""
    from app.video.camera import enrich_shots_with_camera

    scenes = _scenes_from_purify(purify)
    prompt = f"""你是运镜 Agent。按场景为每镜选定运镜，写入 camera 机器字段。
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
    data = crew.ask_json(prompt, temperature=0.35)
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
    data = crew.ask_json(prompt, temperature=0.55)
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
    """审美 Agent：调色构图风格一致 → 写入 style_suffix 供生图。"""
    rend = render or {}
    aspect = rend.get("aspect") or "16:9"
    style = rend.get("style_label") or rend.get("style") or "真人"
    shot_summary = [
        {
            "shot_id": s.get("shot_id"),
            "framing": s.get("framing"),
            "prompt": (s.get("prompt") or "")[:80],
        }
        for s in (shots or [])[:12]
    ]
    prompt = f"""你是审美 Agent。定全片调色/构图/风格一致性，服务生图，不改剧情。
画幅 {aspect} · 风格 {style} · style_brief：{purify.get('style_brief') or ''}
分镜摘要：{json.dumps(shot_summary, ensure_ascii=False)}

输出 JSON：
{{
  "palette": {{"primary": "", "secondary": "", "accent": "", "avoid": []}},
  "grade": {{"temperature": "neutral", "contrast": "medium", "look": ""}},
  "composition": {{"aspect": "{aspect}", "rule": "三分法", "headroom": "normal"}},
  "style_suffix": "cinematic, coherent grade, {style}",
  "negative_suffix": "watermark, text, different face, oversaturated",
  "consistency_rules": [],
  "per_shot": []
}}"""
    data = crew.ask_json(prompt, temperature=0.35)
    if not data:
        data = {
            "palette": {"primary": "amber", "secondary": "teal", "accent": "skin", "avoid": ["neon purple"]},
            "grade": {"temperature": "warm" if "真人" in style else "neutral", "contrast": "medium", "look": style},
            "composition": {"aspect": aspect, "rule": "三分法", "headroom": "normal"},
            "style_suffix": f"coherent cinematic grade, {style}, {aspect}",
            "negative_suffix": "watermark, subtitle, different face, oversaturated, messy composition",
            "consistency_rules": ["同角色服饰色不跳", "同场景光源方向一致"],
            "per_shot": [],
        }
    data.setdefault("style_suffix", f"{style}, {aspect}")
    data.setdefault("negative_suffix", "watermark, different face")
    data.setdefault("consistency_rules", [])
    data.setdefault("per_shot", [])
    # stamp onto shots
    by_id = {p.get("shot_id"): p for p in (data.get("per_shot") or []) if p.get("shot_id")}
    for sh in shots or []:
        sid = sh.get("shot_id")
        note = (by_id.get(sid) or {}).get("note") or ""
        sh["aesthetic"] = {
            "style_suffix": data.get("style_suffix"),
            "negative_suffix": data.get("negative_suffix"),
            "note": note,
            "grade": data.get("grade"),
            "palette": data.get("palette"),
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
  "characters": [{{"name": "", "face_id": "face_xxx", "appearance": "", "wardrobe": [], "props": [], "do_not": ["随意改脸", "换脸"], "ref_prompt": "含外貌的人脸参考描述", "ip_adapter": {{"enabled": true, "weight": 0.85, "model": "ip-adapter-sdxl"}}}}],
  "locations": [{{"id": "L1", "name": "", "mood": "", "ref_prompt": ""}}]
}}
硬约束：每个角色必须有稳定 face_id；ref_prompt 必须含人设外貌；禁止变脸/改名。"""
    data = crew.ask_json(prompt, temperature=0.45)
    if not data.get("characters"):
        data = seed_locks_from_novel(novel, style=style_id, aspect=aspect)
    else:
        # merge appearance from bible when LLM omitted
        by = {c.get("name"): c for c in bible if c.get("name")}
        for ch in data.get("characters") or []:
            src = by.get(ch.get("name") or "")
            if src and not ch.get("appearance"):
                ch["appearance"] = src.get("appearance") or src.get("identity") or ""
            if src and not ch.get("ref_prompt"):
                from app.video.novel_cast import ref_prompt_for_character

                ch["ref_prompt"] = ref_prompt_for_character(src, style_label=style_label, aspect=aspect)
        st = dict(data.get("style") or {})
        st["aspect"] = aspect
        st["visual_style"] = style_id
        st["medium"] = style_label
        data["style"] = st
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

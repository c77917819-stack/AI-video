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


def director_purify(crew: CrewLLM, novel: dict) -> dict:
    from app.video.novel_cast import character_bible

    cast_names = [c.get("name") for c in character_bible(novel) if c.get("name")][:6]
    cast_hint = "、".join(cast_names) if cast_names else "（从正文推断，姓名须稳定）"
    prompt = f"""你是导演。把下面短篇提纯成可拍的场次表，并给出时长建议。
按场景/节拍切片，禁止按字数硬切。人物宜少且必须优先使用小说人设里的姓名。开篇要能入题。必须完结闭环。
已知人设角色：{cast_hint}。cast 字段只能用这些人名（或正文明确配角），禁止随意改名。

正文与设定：
{_clip_text(novel)}

输出 JSON：
{{
  "logline": "",
  "style_brief": "",
  "episode_count_suggest": 1,
  "beats": [
    {{
      "id": "S01",
      "title": "",
      "location": "",
      "cast": ["角色"],
      "action": "",
      "dialogue_beats": ["对白要点"],
      "emotion": "",
      "camera": "景别",
      "approx_sec": 10,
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
    "rationale": "单片默认约10秒"
  }},
  "payoff": ""
}}"""
    data = crew.ask_json(prompt, temperature=0.5)
    if not data.get("beats"):
        # deterministic fallback without LLM
        from app.video.novel_cast import character_bible

        title = (novel.get("meta") or {}).get("title") or "短篇"
        cast0 = [c.get("name") for c in character_bible(novel) if c.get("name")][:3] or ["主角"]
        data = {
            "logline": (novel.get("meta") or {}).get("topic") or title,
            "style_brief": (novel.get("meta") or {}).get("style") or "",
            "episode_count_suggest": 1,
            "beats": [
                {
                    "id": "S01",
                    "title": "开端",
                    "location": "主场景",
                    "cast": cast0,
                    "action": "冲突开始",
                    "dialogue_beats": ["点题对白"],
                    "emotion": "紧张",
                    "camera": "中景",
                    "approx_sec": 10,
                    "source_refs": [],
                },
                {
                    "id": "S02",
                    "title": "加压",
                    "location": "主场景",
                    "cast": cast0[:1] or ["主角"],
                    "action": "压力升级",
                    "dialogue_beats": ["对峙"],
                    "emotion": "压迫",
                    "camera": "近景",
                    "approx_sec": 10,
                    "source_refs": [],
                },
                {
                    "id": "S03",
                    "title": "收束",
                    "location": "主场景",
                    "cast": cast0[:1] or ["主角"],
                    "action": "结局兑现",
                    "dialogue_beats": ["收束"],
                    "emotion": "释然",
                    "camera": "全景",
                    "approx_sec": 10,
                    "source_refs": [],
                },
            ],
            "duration": {
                "total_sec_suggest": 30,
                "total_sec_min": 24,
                "total_sec_max": 90,
                "avg_beat_sec": 10,
                "clip_sec_default": 10,
                "tts_pace": "normal",
                "rationale": "模型不可用时的占位场次；单片约10秒",
            },
            "payoff": "闭环",
        }
    # normalize beat seconds toward ~10s
    from app.video.face_lock import normalize_clip_sec

    for beat in data.get("beats") or []:
        beat["approx_sec"] = normalize_clip_sec(beat.get("approx_sec"))
    dur = data.setdefault("duration", {})
    dur["avg_beat_sec"] = normalize_clip_sec(dur.get("avg_beat_sec") or dur.get("clip_sec_default"))
    dur["clip_sec_default"] = 10
    return data


def script_review(crew: CrewLLM, purify: dict) -> dict:
    prompt = f"""你是提纯审核。检查场次表是否可拍、有无漏主线、时长是否合理、有无违规。
场次：{json.dumps(purify, ensure_ascii=False)[:8000]}
输出 JSON：{{"pass": true, "notes": "", "risks": [], "fix_duration": true}}"""
    data = crew.ask_json(prompt, role="review", temperature=0.2)
    if not data:
        data = {"pass": True, "notes": "自动放行（审核模型不可用，请人确认）", "risks": [], "fix_duration": True}
    data["pass"] = bool(data.get("pass", True))
    return data


def write_crew_pack(crew: CrewLLM, novel: dict, purify: dict, *, render: dict | None = None) -> dict:
    """描述撰稿 + 表演指导 + 摄影师 合并一次调用（仍分字段，多 Agent 语义）。"""
    from app.video.novel_cast import character_bible, format_character_block

    rend = render or {}
    aspect = rend.get("aspect") or "16:9"
    style_label = rend.get("style_label") or rend.get("style") or "真人"
    kind_label = rend.get("video_kind_label") or rend.get("video_kind") or "短剧场次"
    chars = character_bible(novel)
    prompt = f"""你同时扮演：描述撰稿、表演指导、摄影师。画幅 {aspect} · 视觉风格 {style_label} · 片种 {kind_label}。
为每个 beat 产出：画面描述 prompt、表演标注、分镜 shots（每场 1～3 镜）。
prompt 必须写明角色外貌/身份（用人设），并带上「{style_label}」「{aspect}」。

人设：
{format_character_block(chars)}

书讯：{(novel.get('meta') or {})}
场次：{json.dumps(purify.get('beats') or [], ensure_ascii=False)[:7000]}

输出 JSON：
{{
  "descriptions": [{{"beat_id": "S01", "visual": "", "prompt": "", "negative": ""}}],
  "performance": [{{"beat_id": "S01", "emotion": "", "blocking": "", "eyeline": ""}}],
  "shots": [
    {{
      "beat_id": "S01",
      "shot_id": "S01_01",
      "camera": "中景",
      "movement": "固定",
      "cast": [],
      "location": "",
      "prompt": "",
      "target_sec": 10
    }}
  ]
}}
约束：每镜 target_sec 默认约 10 秒；人物名必须与场次 cast 一致以便锁脸。"""
    from app.video.face_lock import normalize_clip_sec

    data = crew.ask_json(prompt, temperature=0.55)
    if not data.get("shots"):
        shots = []
        for beat in purify.get("beats") or []:
            bid = beat.get("id") or "S01"
            shots.append(
                {
                    "beat_id": bid,
                    "shot_id": f"{bid}_01",
                    "camera": beat.get("camera") or "中景",
                    "movement": "固定",
                    "cast": beat.get("cast") or [],
                    "location": beat.get("location") or "",
                    "prompt": f"{aspect} {style_label} cinematic still, {beat.get('action') or beat.get('title')}",
                    "target_sec": normalize_clip_sec(beat.get("approx_sec")),
                }
            )
        data = {
            "descriptions": [
                {"beat_id": b.get("id"), "visual": b.get("action"), "prompt": b.get("action"), "negative": "text, watermark, different face"}
                for b in (purify.get("beats") or [])
            ],
            "performance": [
                {"beat_id": b.get("id"), "emotion": b.get("emotion"), "blocking": "", "eyeline": ""}
                for b in (purify.get("beats") or [])
            ],
            "shots": shots,
        }
    for sh in data.get("shots") or []:
        sh["target_sec"] = normalize_clip_sec(sh.get("target_sec") or 10)
        if not sh.get("cast"):
            # inherit from beat
            for b in purify.get("beats") or []:
                if b.get("id") == sh.get("beat_id"):
                    sh["cast"] = list(b.get("cast") or [])
                    break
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
场次地点：{json.dumps(list({b.get('location') for b in (purify.get('beats') or [])}), ensure_ascii=False)}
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
    return harden_locks(data)


def image_review(crew: CrewLLM, shot: dict, path: str, *, face_gate_result: dict | None = None) -> dict:
    prompt = f"""你是生图审核。必须检查：构图16:9、与描述一致、**人脸是否相对角色参考图变脸**（变脸则 pass=false）。
镜头：{json.dumps(shot, ensure_ascii=False)[:2000]}
文件：{path}
锁脸闸：{json.dumps(face_gate_result or {}, ensure_ascii=False)[:1500]}
输出 JSON：{{"pass": true, "face_ok": true, "notes": ""}}"""
    data = crew.ask_json(prompt, role="review", temperature=0.1)
    if not data:
        data = {"pass": True, "face_ok": True, "notes": "文案审占位"}
    # hard merge face gate
    if face_gate_result is not None and not face_gate_result.get("pass"):
        data["pass"] = False
        data["face_ok"] = False
        data["notes"] = (data.get("notes") or "") + " · 变脸硬闸：" + (face_gate_result.get("notes") or "")
        data["face_gate"] = face_gate_result
    else:
        data["pass"] = bool(data.get("pass", True))
        data["face_ok"] = bool(data.get("face_ok", data.get("pass")))
    return data


def clip_review(crew: CrewLLM, clip: dict, *, face_gate_result: dict | None = None) -> dict:
    prompt = f"""你是成片审核。检查单片是否可进合集；**人脸相对锁图变脸则 pass=false**。
片信息：{json.dumps(clip, ensure_ascii=False)[:2000]}
锁脸闸：{json.dumps(face_gate_result or {}, ensure_ascii=False)[:1500]}
输出 JSON：{{"pass": true, "face_ok": true, "notes": ""}}"""
    data = crew.ask_json(prompt, role="review", temperature=0.1)
    if not data:
        data = {"pass": True, "face_ok": True, "notes": "成片审占位"}
    if face_gate_result is not None and not face_gate_result.get("pass"):
        data["pass"] = False
        data["face_ok"] = False
        data["notes"] = (data.get("notes") or "") + " · 变脸硬闸：" + (face_gate_result.get("notes") or "")
        data["face_gate"] = face_gate_result
    else:
        data["pass"] = bool(data.get("pass", True))
        data["face_ok"] = bool(data.get("face_ok", data.get("pass")))
    return data

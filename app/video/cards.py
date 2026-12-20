"""对话卡片模式（Dialogue Card Mode）—— 与纯聊天/书桌/视频工作台共用同一 project 数据模型。

设计原则
--------
1. **单一真源**：卡片不是第二份数据。集/场/旁白/角色阶段/场景都读写
   ``project.json`` 里的 ``short_drama`` / ``story_bible`` / ``card_mode.style_bible``，
   同时把 ``short_drama`` / ``story_bible`` 镜像回 ``novel.json``（通过现有 store）。
2. **卡片只是可操作视图**：``build_cards()`` 把项目数据投影成卡片（导入卡、风格卡、
   澄清卡、分集主卡、角色阶段卡、场景/道具/年代卡、旁白/对白卡、200观众卡、任务队列卡），
   折叠只下发摘要，展开/懒加载才带场次明细。
3. **闸门**：风格卡未确认 或 澄清卡未确认 → 禁止集解析 / 逐场剧本 / 切片 / 生图。
4. **只导入不改写**：文件导入走 ``doc_import``，原样保存原文、先出结构化底稿等人确认。
5. **图片不自动覆盖**：多图上传生成版本与 Diff，必须人工确认才吸附到角色/场景卡。
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.video import doc_import
from app.video import story_bible as bible_mod
from app.video import style_bible as style_mod

GATE_STAGES = {"purify", "episode_parse", "script", "slice", "images", "render"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_name(name: str) -> str:
    n = re.sub(r"[^\w\u4e00-\u9fff.\-]+", "_", str(name or "file"))[:80]
    # 拒绝 "." / ".." 及纯点号名称（否则会指向目录本身/上级目录）
    if not n.strip("."):
        return "file"
    return n


def _safe_path_component(value: str) -> str:
    """清洗用于目录名的卡片类型/名称：去掉路径分隔符与 "."/".."，"*"（全部）保留。"""
    s = str(value or "").strip()
    if s in {"", "*"}:
        return s
    s = re.sub(r"[^\w\u4e00-\u9fff.\-]+", "_", s)[:80]
    if not s.strip("."):
        return "_"
    return s


def ensure_card_mode(proj: dict, *, enabled: bool = True) -> dict:
    cm = proj.get("card_mode")
    if not isinstance(cm, dict):
        cm = {}
    cm.setdefault("enabled", bool(enabled))
    cm.setdefault("version", 1)
    cm.setdefault("created_at", _now())
    cm.setdefault("updated_at", _now())
    cm.setdefault("imports", [])
    cm.setdefault("clarifications", _default_clarifications())
    cm.setdefault("card_order", [])
    cm.setdefault("image_assets", [])
    cm.setdefault("pending_image_diffs", {})
    cm.setdefault("image_versions", {})
    cm.setdefault("episode_order", [])
    cm.setdefault("project_params", {})
    cm.setdefault("confirm_gate", {"style_confirmed": False, "clarifications_confirmed": False, "downstream_blocked": True})
    if isinstance(cm.get("style_bible"), dict):
        cm["style_bible"] = style_mod.normalize_style_bible(cm["style_bible"])
    proj["card_mode"] = cm
    return cm


def _default_clarifications() -> dict:
    tabs = []
    for tid, row in style_mod.CLARIFICATION_DEFAULTS.items():
        tabs.append(
            {
                "id": tid,
                "label": row["label"],
                "question": row["question"],
                "options": copy.deepcopy(row["options"]),
                "value": row["value"],
                "recommended": row["recommended"],
                "required": True,
                "confirmed": False,
            }
        )
    return {"tabs": tabs, "confirmed": False, "confirmed_at": ""}


def _sync_style_everywhere(proj: dict, novel: dict, sb: dict) -> None:
    sb = style_mod.normalize_style_bible(sb)
    cm = ensure_card_mode(proj)
    cm["style_bible"] = sb
    proj["style_bible"] = sb
    sd = dict(proj.get("short_drama") or (novel.get("short_drama") if isinstance(novel, dict) else {}) or {})
    sd["style_bible"] = sb
    proj["short_drama"] = sd
    if isinstance(novel, dict):
        novel["short_drama"] = copy.deepcopy(sd)
    # 同步项目级字段：render/style/locks/voice
    r = proj.setdefault("render", {})
    r["style_bible_confirmed"] = bool(sb.get("confirmed"))
    r["style_bible_id"] = sb.get("id") or ""
    ex = sb.get("exec") or {}
    r["director_style"] = {
        "style_tags": sb.get("style_tags") or [],
        "flux": ex.get("flux") or "",
        "h3": ex.get("h3") or "",
        "negative": ex.get("negative") or "",
        "voice": ex.get("voice") or {},
        "bgm": ex.get("bgm") or {},
        "ambient": ex.get("ambient") or {},
        "edit": ex.get("edit") or {},
        "red_lines": sb.get("red_lines") or [],
    }
    locks = proj.setdefault("locks", {})
    sl = locks.setdefault("style", {})
    sl["style_bible_confirmed"] = bool(sb.get("confirmed"))
    sl["style_bible_id"] = sb.get("id") or ""
    sl["style_bible"] = {
        "style_tags": sb.get("style_tags") or [],
        "flux": ex.get("flux") or "",
        "h3": ex.get("h3") or "",
        "negative": ex.get("negative") or "",
        "red_lines": sb.get("red_lines") or [],
    }
    vm = locks.setdefault("voice_map", {})
    voice = ex.get("voice") or {}
    narration_voice = str(voice.get("narration_voice_id") or "").strip()
    if narration_voice:
        # 旁白统一成年主角 voice_id
        vm.setdefault("旁白", narration_voice)
        locks["narrator_voice"] = narration_voice
    locks["style_bible_voice"] = {
        "narration_voice_id": narration_voice,
        "speed": float(voice.get("speed") or 0.94),
        "instruct": voice.get("instruct") or "",
    }


def _sync_bible_to_locks(proj: dict, bible: dict) -> None:
    locks = proj.setdefault("locks", {})
    chars = []
    for c in bible.get("characters") or []:
        chars.append(
            {
                "name": c.get("name") or "",
                "stage": c.get("stage") or "",
                "base_name": c.get("base_name") or c.get("name") or "",
                "role": c.get("role") or "",
                "gender": c.get("gender") or "",
                "age_stage": c.get("age_stage") or "",
                "age_range": c.get("age_range") or "",
                "role_type": c.get("role_type") or "",
                "outfit": c.get("outfit") or c.get("clothing") or "",
                "era": c.get("era") or "",
                "appearance": c.get("appearance") or "",
                "clothing": c.get("clothing") or "",
                "voice_hint": c.get("voice_hint") or "",
                "face_id": bible_mod.get_field(c, "face_id") or f"face_{c.get('name') or 'char'}",
                "voice_id": bible_mod.get_field(c, "voice_id") or "",
                "ref_images": list(bible_mod.card_ref_images(c) or []),
            }
        )
    if chars:
        locks["characters"] = chars
    locs = []
    for i, s in enumerate(bible.get("scenes") or [], start=1):
        locs.append(
            {
                "id": f"L{i}",
                "name": s.get("name") or "",
                "visual": s.get("visual") or "",
                "lighting": s.get("lighting") or "",
                "time_of_day": s.get("time_of_day") or "",
                "note": s.get("note") or "",
                "bg_key": s.get("bg_key") or s.get("name") or "",
                "scene_id": bible_mod.get_field(s, "scene_id") or "",
                "ref_images": list(bible_mod.card_ref_images(s) or []),
            }
        )
    if locs:
        locks["locations"] = locs


def _build_bible_from_parsed(parsed: dict) -> dict:
    from app.video.novel_cast import infer_cast_structure

    chars = []
    for c in parsed.get("characters") or []:
        cname = c.get("stage_label") or c.get("name") or "角色"
        st = infer_cast_structure(
            {
                "name": cname,
                "role": c.get("role") or "角色",
                "gender": c.get("gender") or "",
                "age_stage": c.get("age_stage") or "",
                "role_type": c.get("role_type") or "",
                "age_range": c.get("age_range") or "",
                "age": c.get("age") or "",
                "outfit": c.get("outfit") or c.get("clothing") or "",
                "clothing": c.get("clothing") or "",
                "hair": c.get("hair") or "",
                "appearance": c.get("appearance") or "",
                "appearance_stage": c.get("appearance_stage") or "",
            },
            parsed,
            era=str(parsed.get("era") or ""),
        )
        card = {
            "name": cname,
            "base_name": c.get("name") or "",
            "stage": c.get("stage") or "",
            "stage_key": c.get("stage_key") or "",
            "role": c.get("role") or "角色",
            "gender": st.get("gender") or c.get("gender") or "",
            "age_stage": st.get("age_stage") or c.get("age_stage") or "",
            "age_range": st.get("age_range") or c.get("age_range") or "",
            "role_type": st.get("role_type") or c.get("role_type") or "",
            "outfit": st.get("outfit") or c.get("outfit") or c.get("clothing") or "",
            "era": st.get("era") or c.get("era") or str(parsed.get("era") or ""),
            "appearance_stage": c.get("appearance_stage") or "",
            "appearance": st.get("appearance") or c.get("appearance") or "",
            "clothing": st.get("outfit") or c.get("clothing") or "",
            "hair": st.get("hair") or c.get("hair") or "",
            "age": st.get("age") or c.get("age") or "",
            "personality": c.get("personality") or "",
            "contrast": c.get("contrast") or "",
            "voice_hint": c.get("narration_voice_id") if c.get("stage_key") == "adult" else "",
            "face_id": c.get("face_id") or f"face_{c.get('name') or 'char'}",
            "voice_id": c.get("voice_id") or f"voice_{c.get('name') or 'char'}",
            "ref_images": list(c.get("ref_images") or []),
        }
        chars.append(bible_mod.normalize_card(card, kind="character"))
    scenes = []
    for i, loc in enumerate(parsed.get("locations") or [], start=1):
        card = {
            "name": loc.get("name") or f"场景{i}",
            "visual": loc.get("visual") or "",
            "lighting": loc.get("lighting") or "",
            "time_of_day": loc.get("time_of_day") or "",
            "note": loc.get("note") or "",
            "scene_id": f"scene_{i:03d}",
            "bg_key": loc.get("name") or f"场景{i}",
            "ref_images": list(loc.get("ref_images") or []),
        }
        scenes.append(bible_mod.normalize_card(card, kind="scene"))
    return bible_mod.normalize_story_bible(
        {"version": 1, "updated_at": _now(), "source": "script_import", "characters": chars, "scenes": scenes}
    )


def _draft_from_parsed(parsed: dict, params: dict, style_bible: dict, title: str = "") -> dict:
    ep_sec = int(params.get("episode_sec") or 300)
    aspect = str(params.get("aspect") or "16:9")
    episodes = parsed.get("episodes") or []
    # 主角基础卡（给底稿/后续提纯用；阶段卡另存 story_bible）
    main_names: list[str] = []
    for c in parsed.get("characters") or []:
        nm = c.get("name") or ""
        if nm and nm not in main_names:
            main_names.append(nm)
    characters = []
    for nm in main_names:
        stage_cards = [c for c in parsed.get("characters") or [] if c.get("name") == nm and c.get("stage")]
        adult = next((c for c in stage_cards if c.get("stage_key") == "adult"), {})
        base = next((c for c in parsed.get("characters") or [] if c.get("name") == nm and not c.get("stage")), {})
        if stage_cards:
            stages_ordered = list(stage_cards)
            outfits = [f"{c.get('stage')}：{c.get('clothing')}" for c in stages_ordered if c.get("clothing")]
            states = list(dict.fromkeys(str(c.get("personality") or "").strip() for c in stages_ordered if str(c.get("personality") or "").strip()))
            funcs = list(dict.fromkeys(str(c.get("contrast") or "").strip() for c in stages_ordered if str(c.get("contrast") or "").strip()))
            personality = "；".join(states)
            contrast = "；".join(funcs)
            clothing = "；".join(outfits)
        else:
            personality = str(base.get("personality") or "")
            contrast = str(base.get("contrast") or "")
            clothing = str(base.get("clothing") or "")
        characters.append(
            {
                "name": nm,
                "role": "主角" if nm == (params.get("protagonist") or "陈默") else "角色",
                "gender": (adult.get("gender") or base.get("gender") or ""),
                "age_range": ("童年/少年/青年/成年" if stage_cards else (base.get("age_range") or "")),
                "appearance": (adult.get("appearance") or base.get("appearance") or ""),
                "clothing": clothing,
                "personality": personality,
                "voice_hint": (adult.get("narration_voice_id") or adult.get("voice_id") or base.get("voice_id") or f"voice_{nm}"),
                "contrast": contrast,
                "face_id": adult.get("face_id") or base.get("face_id") or f"face_{nm}",
                "voice_id": adult.get("voice_id") or base.get("voice_id") or f"voice_{nm}",
                "stage_cards": [
                    {
                        "name": c.get("stage_label"),
                        "stage": c.get("stage"),
                        "stage_key": c.get("stage_key"),
                        "face_id": c.get("face_id"),
                        "voice_id": c.get("voice_id"),
                        "narration_voice_id": c.get("narration_voice_id") or "",
                        "clothing": c.get("clothing"),
                        "personality": c.get("personality") or "",
                        "contrast": c.get("contrast") or "",
                        "ref_images": c.get("ref_images") or [],
                    }
                    for c in stage_cards
                ],
            }
        )
    locations = parsed.get("locations") or []
    compliance = list(
        dict.fromkeys(
            (parsed.get("compliance") or [])
            + (parsed.get("compliance_tags") or [])
            + list(params.get("compliance") or [])
        )
    )
    draft = {
        "project_type": "short_drama",
        "format": "short_drama",
        "title": title or params.get("title") or (episodes[0]["title"] if episodes else "未命名短剧"),
        "logline": str(params.get("logline") or parsed.get("logline") or ""),
        "synopsis": str(params.get("synopsis") or parsed.get("synopsis") or ""),
        "genre": str(params.get("genre") or "年代写实生活流"),
        "tone": str(params.get("tone") or "草根荒诞悲喜剧 + 温情克制"),
        "episode_count": len(episodes) or int(params.get("episode_count") or 4),
        "episode_sec": ep_sec,
        "aspect": aspect,
        "style": str(params.get("style") or "live"),
        "style_label": str(params.get("style_label") or "年代写实"),
        "style_advice": style_mod.sanitize_for_prompt(
            f"{aspect} · 年代写实生活流 · " + " / ".join(style_bible.get("style_tags") or [])
        ),
        "episodes": episodes,
        "characters": characters,
        "locations": locations,
        "key_props": parsed.get("key_props") or [],
        "compliance_rules": compliance,
        "compliance_tags": parsed.get("compliance_tags") or [],
        "parse_validation": parsed.get("validation") or {},
        "era": str(params.get("era") or "90年代中国乡镇/小城"),
        "visual_anchors": [
            style_mod.sanitize_for_prompt((style_bible.get("art_color") or {}).get("summary") or "")
        ],
        "stage_cards": [
            {
                "id": c.get("id"),
                "name": c.get("name"),
                "stage": c.get("stage"),
                "stage_key": c.get("stage_key"),
                "face_id": c.get("face_id"),
                "voice_id": c.get("voice_id"),
                "clothing": c.get("clothing"),
                "personality": c.get("personality") or "",
                "contrast": c.get("contrast") or "",
                "ref_images": c.get("ref_images") or [],
                "narration_voice_id": c.get("narration_voice_id") or "",
            }
            for c in parsed.get("characters") or []
        ],
        "style_bible": style_bible,
        "import_meta": parsed.get("meta") or {},
        "missing": ["全局导演风格卡待确认", "澄清选项待确认", "分集主卡待人工确认"],
        "ready": False,
        "awaiting_confirm": True,
        "narration_voice_id": parsed.get("narration_voice_id") or "voice_chenmo_adult",
        "source_text": parsed.get("raw_text") or "",
    }
    return draft


def import_documents(
    store_root: Path,
    novel_id: str,
    *,
    files: list[dict],
    params: dict | None = None,
    store=None,
) -> dict:
    """导入 txt/md/docx/pdf/json：原样落盘，结构化分块，生成卡片，不自动跑批量。"""
    from app.video import short_drama_seed as sd
    from app.video.project import ensure_project, save_project, video_dir
    from app.video.render_spec import resolve_size
    from app.video.workflow import sync_workflow

    if not files:
        raise ValueError("请至少上传一个文件（txt/md/docx/pdf/json）")
    p = dict(params or {})
    explicit_episode_count = p.get("episode_count")
    novel = store.load_novel(novel_id) if store is not None else None
    # 仅允许 short_drama 项目；首次导入会把 novel 标成 short_drama（由调用方创建/转换）
    proj = ensure_project(store_root, novel_id, title=str(p.get("title") or ""))
    vroot = video_dir(store_root, novel_id)
    raw_dir = vroot / "imports" / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    cm = ensure_card_mode(proj)

    decoded: list[dict] = []
    for f in files:
        fname = str(f.get("filename") or "upload.txt")
        b64 = str(f.get("content_base64") or f.get("data_base64") or "")
        if not b64 and f.get("text") is not None:
            data = str(f.get("text") or "").encode("utf-8")
        else:
            try:
                data = base64.b64decode(b64, validate=False)
            except Exception as exc:
                raise ValueError(f"文件 {fname} base64 解码失败：{exc}") from exc
        info = doc_import.extract_text(fname, data)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        raw_path = raw_dir / f"{stamp}_{uuid.uuid4().hex[:6]}_{_safe_name(info['filename'])}"
        raw_path.write_bytes(data)
        info["raw_path"] = str(raw_path.relative_to(vroot))
        info["chars"] = len(info["text"])
        decoded.append(info)

    combined_text = "\n\n".join(
        (f"===== 文件：{d['filename']} =====\n" if len(decoded) > 1 else "") + d["text"]
        for d in decoded
    )
    # 参数补齐
    p = doc_import.guess_project_params_from_text(combined_text, p)
    # 标题：显式参数 > 《...》 > 文件名
    title = str(p.get("title") or "").strip()
    if not title:
        m = re.search(r"《([^》]{1,40})》", combined_text)
        if m:
            title = m.group(1).strip()
        else:
            title = Path(decoded[0]["filename"]).stem
            title = re.sub(r"\.(txt|md|docx|pdf|json)$", "", title, flags=re.I)
    p["title"] = title

    parsed = doc_import.parse_structure(combined_text, filename=decoded[0]["filename"], params=p)
    # 导入卡信息
    import_id = f"imp_{uuid.uuid4().hex[:8]}"
    import_card = {
        "id": import_id,
        "type": "import_card",
        "title": f"文件/剧本导入卡 · {title}",
        "files": [
            {
                "filename": d["filename"],
                "ext": d["ext"],
                "bytes": d["bytes"],
                "chars": d["chars"],
                "raw_path": d["raw_path"],
                "warnings": d.get("warnings") or [],
            }
            for d in decoded
        ],
        "imported_at": _now(),
        "stats": parsed.get("meta") or {},
        "lossless": True,
        "parse_validation": copy.deepcopy(parsed.get("validation") or {}),
        "parse_ok": bool((parsed.get("validation") or {}).get("ok")),
        "validation_errors": list((parsed.get("validation") or {}).get("errors") or []),
        "compliance_tags": list(parsed.get("compliance_tags") or []),
        "note": "原文已原样保存，未压缩/未改写/未转番茄短篇；以下为结构化底稿，请人工确认。",
        "confirmed": False,
    }
    cm["imports"] = (cm.get("imports") or []) + [import_card]
    cm.setdefault("import_id", import_id)

    # 全局风格卡（导入剧本后先出这张风格卡；未确认）
    seed_for_style = combined_text[:4000] + "\n" + json.dumps(p, ensure_ascii=False)
    existing_style = cm.get("style_bible") if isinstance(cm.get("style_bible"), dict) else None
    sb = style_mod.normalize_style_bible(p.get("style_bible") or existing_style or style_mod.default_style_bible(seed_text=seed_for_style, params=p))
    sb["confirmed"] = False
    sb["frozen"] = False
    sb["project_params"] = {
        **(sb.get("project_params") or {}),
        "episode_count": parsed["meta"].get("episode_count") or int(p.get("episode_count") or 4),
        "episode_sec": int(p.get("episode_sec") or 300),
        "aspect": str(p.get("aspect") or "16:9"),
        "title": title,
    }
    _sync_style_everywhere(proj, novel, sb)

    # 澄清选项卡（未确认）
    clar = cm.get("clarifications") if isinstance(cm.get("clarifications"), dict) else _default_clarifications()
    clar["confirmed"] = False
    clar["confirmed_at"] = ""
    tabs = clar.get("tabs") or _default_clarifications()["tabs"]
    stage_count = len([c for c in parsed.get("characters") or [] if c.get("stage")])
    for t in tabs:
        t["confirmed"] = False
        if t.get("id") == "episode_sec":
            t["value"] = str(int(p.get("episode_sec") or 300))
        elif t.get("id") == "aspect":
            t["value"] = str(p.get("aspect") or "16:9")
        elif t.get("id") == "age_split":
            t["value"] = {4: "4stages", 3: "3stages", 2: "2stages", 1: "1stage"}.get(stage_count, "4stages")
        elif t.get("id") == "narration_voice":
            t["value"] = str((sb.get("exec") or {}).get("voice", {}).get("narration_voice_id") or p.get("narration_voice") or "chenmo_adult_narration")
    clar["tabs"] = tabs
    cm["clarifications"] = clar

    # 草稿 / 设定库 / 项目字段
    parsed_ep_n = len(parsed.get("episodes") or [])
    try:
        ep_n = int(explicit_episode_count) if explicit_episode_count else (parsed_ep_n or int(p.get("episode_count") or 4))
    except Exception:
        ep_n = parsed_ep_n or int(p.get("episode_count") or 4)
    ep_n = max(1, min(200, ep_n))
    if explicit_episode_count:
        p["episode_count"] = ep_n
    draft = _draft_from_parsed(parsed, p, sb, title=title)
    # 卡片创建前修改集数：按目标集数裁剪（不改原文 source_text；多出部分仍在原文里）
    if explicit_episode_count and isinstance(draft.get("episodes"), list):
        if len(draft["episodes"]) > ep_n:
            draft["episodes"] = draft["episodes"][:ep_n]
        draft["episode_count"] = ep_n
    bible = _build_bible_from_parsed(parsed)
    aspect = str(p.get("aspect") or "16:9")
    ep_sec = int(p.get("episode_sec") or 300)
    style_label = str(p.get("style_label") or "年代写实")
    try:
        w, h = resolve_size(aspect, "720p")
    except Exception:
        w, h = 1280, 720

    proj["title"] = title
    proj["type"] = "short_drama"
    proj["project_type"] = "short_drama"
    proj["derived_project_type"] = "short_drama"
    proj["source"] = "script_import"
    proj["source_label"] = "剧本导入"
    proj["source_format"] = "short_drama"
    proj["aspect"] = aspect
    render = proj.setdefault("render", {})
    render.update(
        {
            "aspect": aspect,
            "resolution": "720p",
            "width": w,
            "height": h,
            "style": str(p.get("style") or "live"),
            "style_label": style_label,
            "video_kind": "short_drama",
            "video_kind_label": "短剧场次",
            "confirmed": False,
        }
    )
    proj["episode_count"] = ep_n
    proj["episode_count_target"] = ep_n
    proj["episode_sec"] = ep_sec
    proj["episode_count_locked"] = False
    proj["short_drama"] = draft
    proj["parse_validation"] = copy.deepcopy(parsed.get("validation") or {})
    proj["compliance_tags"] = list(parsed.get("compliance_tags") or [])
    proj["compliance_rules"] = list(draft.get("compliance_rules") or [])
    proj["narration_voice_id"] = draft.get("narration_voice_id") or "voice_chenmo_adult"
    proj["story_bible"] = bible
    proj["style_bible"] = sb
    _sync_bible_to_locks(proj, bible)
    locks = proj.setdefault("locks", {})
    locks.setdefault("style", {}).update(
        {"aspect": aspect, "visual_style": str(p.get("style") or "live"), "visual_style_label": style_label, "resolution": "720p", "size": [w, h]}
    )
    # 卡片创建即用启发式锁一份 Voice Bible（旁白独立/陈默四阶段独立/爷奶老年预设）；定妆阶段再由 Qwen 抽字段升级
    try:
        from app.video.voice_bible import ensure_project_voice_bible

        ensure_project_voice_bible(proj, None, use_llm=False)
    except Exception:
        pass
    proj["episode_plan"] = {
        "episode_count": ep_n,
        "episode_sec": ep_sec,
        "clip_sec": 5,
        "clips_per_episode": max(2, min(40, round(ep_sec / 5))),
        "total_sec": ep_n * ep_sec,
        "user_locked": False,
        "source": "script_import",
        "rationale": f"导入底稿：{ep_n} 集 × {ep_sec} 秒（待确认）",
    }
    proj["duration"] = {
        "status": "planned",
        "total_sec": ep_n * ep_sec,
        "episode_sec": ep_sec,
        "clip_sec": 5,
        "clips_per_episode": proj["episode_plan"]["clips_per_episode"],
        "confirmed": False,
    }
    # 集壳（不生成镜头、不入队）；保留整集原始文本，禁止只留摘要
    shells = []
    for i, ep in enumerate(draft.get("episodes") or [], start=1):
        ep_raw = ep.get("source_text") or "\n".join(ep.get("raw_lines") or [])
        shells.append(
            {
                "index": int(ep.get("index") or i),
                "episode_id": ep.get("episode_id") or f"EP{int(ep.get('index') or i):02d}",
                "title": ep.get("title") or f"第{i}集",
                "summary": ep.get("summary") or "",
                "core": ep.get("core") or ep.get("core_conflict") or "",
                "goal": ep.get("core_conflict") or ep.get("core") or "",
                "hook": ep.get("hook") or "",
                "target_sec": int(ep.get("target_sec") or ep_sec),
                "chapters": [int(ep.get("index") or i)],
                "source_text": ep_raw,
                "source_char_count": int(ep.get("source_char_count") or len(ep_raw)),
                "scenes_count": int(ep.get("scenes_count") or len(ep.get("scenes") or [])),
                "clips": [],
                "status": "planned",
                "assemble": "",
            }
        )
    proj["episodes"] = shells
    proj["episode_scripts"] = []
    proj["queue"] = []
    proj["queue_cursor"] = 0
    proj["status"] = "awaiting_card_confirm"
    proj["phase"] = "card_confirm"
    proj["purify"] = {
        "logline": draft.get("logline") or "",
        "style_brief": draft.get("style_advice") or "",
        "characters": draft.get("characters") or [],
        "locations": draft.get("locations") or [],
        "scenes": [],
        "beats": [],
        "episodes": draft.get("episodes") or [],
        "purify_steps": {"plan_saved": False, "outline": False, "assets_from_outline": False, "source_text_split": False},
        "source": "script_import",
    }
    proj["novel_analysis"] = {
        "done": False,
        "summary": {
            "title": title,
            "format": "short_drama",
            "logline": draft.get("logline") or "",
            "theme": draft.get("genre") or "",
            "tone": draft.get("tone") or "",
            "protagonist": (parsed.get("characters") or [{}])[0].get("name") or "",
            "style_advice": draft.get("style_advice") or "",
        },
        "characters": [],
        "locations": [],
    }
    cm["project_params"] = p
    cm["episode_order"] = [int(e.get("index") or i) for i, e in enumerate(draft.get("episodes") or [], start=1)]
    cm["card_order"] = ["import", "style", "clarification"] + [f"ep_{i}" for i in cm["episode_order"]] + ["characters", "scenes", "dialogue", "audience", "queue"]
    cm["confirm_gate"] = {"style_confirmed": False, "clarifications_confirmed": False, "downstream_blocked": True}
    proj["card_mode"] = cm

    if novel is not None:
        meta = dict(novel.get("meta") or {})
        meta.update(
            {
                "title": title,
                "topic": draft.get("logline") or meta.get("topic") or "",
                "logline": draft.get("logline") or "",
                "synopsis": draft.get("logline") or "",
                "genre": draft.get("genre") or "年代写实生活流",
                "style": draft.get("style_advice") or "年代写实生活流",
                "format": "short_drama",
                "project_type": "short_drama",
                "episode_count": ep_n,
                "episode_sec": ep_sec,
                "aspect": aspect,
                "style_label": "年代写实",
                "target_chapters": ep_n,
                "book_chapters": ep_n,
                "source_format": "imported_script",
            }
        )
        novel["meta"] = meta
        novel["project_type"] = "short_drama"
        novel["short_drama"] = copy.deepcopy(draft)
        novel["story_bible"] = copy.deepcopy(bible)
        novel["chapters"] = [
            {
                "number": int(ep.get("index") or i),
                "title": ep.get("title") or f"第{i}集",
                "status": "planned",
                "summary": ep.get("core") or ep.get("summary") or "",
                "text": ep.get("source_text") or "\n".join(ep.get("raw_lines") or []),
                "chars": int(ep.get("source_char_count") or len(ep.get("raw_lines") or [])),
            }
            for i, ep in enumerate(draft.get("episodes") or [], start=1)
        ]
        novel["idea"] = {
            **(novel.get("idea") or {}),
            "hooks": [draft.get("logline")] if draft.get("logline") else [],
            "core_conflict": (draft.get("episodes") or [{}])[0].get("core_conflict") or "",
            "audience": "年代写实生活流观众",
            "risks": draft.get("compliance_rules") or [],
            "recommended_route": "导入底稿 → 确认风格卡/澄清 → 确认分集主卡 → 集解析/逐场/切片",
        }
        store.save_novel(novel)

    save_project(store_root, proj)
    return {"ok": True, "project": proj, "card_mode": proj["card_mode"], "import": import_card}


# ───────────────────────── 闸门 ─────────────────────────


def gate_status(proj: dict) -> dict:
    cm = proj.get("card_mode") if isinstance(proj.get("card_mode"), dict) else {}
    sb = style_mod.style_from_project(proj)
    clar = cm.get("clarifications") if isinstance(cm.get("clarifications"), dict) else {}
    style_ok = bool(sb.get("confirmed"))
    clar_ok = bool(clar.get("confirmed"))
    sd = proj.get("short_drama") if isinstance(proj.get("short_drama"), dict) else {}
    eps = [e for e in (sd.get("episodes") or []) if isinstance(e, dict)]
    confirmed_eps = [int(e.get("index") or 0) for e in eps if e.get("confirmed")]
    frozen_eps = [int(e.get("index") or 0) for e in eps if e.get("frozen")]
    validation = sd.get("parse_validation") or proj.get("parse_validation") or {}
    if not isinstance(validation, dict):
        validation = {}
    parse_ok = bool(validation.get("ok")) if validation else True
    parse_errors = [
        str(x.get("message") if isinstance(x, dict) else x) for x in (validation.get("errors") or [])
    ]
    parse_block_reason = "" if parse_ok else ("解析不完整，禁止进入下游：" + "；".join(parse_errors[:4]))
    blocked_reasons = [
        x
        for x in (
            "" if style_ok else "全局导演风格卡未确认/未冻结",
            "" if clar_ok else "澄清确认卡未确认（年龄段/每集时长/画幅/旁白音色）",
            parse_block_reason,
        )
        if x
    ]
    return {
        "enabled": bool(cm.get("enabled")),
        "style_confirmed": style_ok,
        "style_frozen": bool(sb.get("frozen")),
        "clarifications_confirmed": clar_ok,
        "parse_ok": parse_ok,
        "parse_errors": parse_errors,
        "episodes_total": len(eps),
        "episodes_confirmed": confirmed_eps,
        "episodes_frozen": frozen_eps,
        "all_episodes_confirmed": bool(eps) and len(confirmed_eps) == len(eps),
        "downstream_blocked": bool(blocked_reasons),
        "block_reason": "；".join(blocked_reasons),
    }


def assert_gate(proj: dict, stage: str = "script", *, ep: int | None = None) -> None:
    """硬闸门：解析不完整禁止进入提纯/集解析/逐场剧本/切片/生成；卡片模式还需风格卡/澄清/分集确认。"""
    sd = proj.get("short_drama") if isinstance(proj.get("short_drama"), dict) else {}
    validation = sd.get("parse_validation") or proj.get("parse_validation") or {}
    if isinstance(validation, dict) and validation and not validation.get("ok"):
        errs = [str(x.get("message") if isinstance(x, dict) else x) for x in (validation.get("errors") or [])]
        raise RuntimeError(
            f"剧本解析不完整，禁止进入「{stage}」："
            + "；".join(errs[:5] or ["存在未通过校验的场次/旁白/道具/合规边界"])
            + "。请先按原文件重新解析分集底稿并修复标红项。"
        )
    cm = proj.get("card_mode") if isinstance(proj.get("card_mode"), dict) else None
    if not cm or not cm.get("enabled"):
        return
    g = gate_status(proj)
    if stage in GATE_STAGES and (not g["style_confirmed"] or not g["clarifications_confirmed"]):
        raise RuntimeError(f"卡片模式闸门未通过，禁止进入「{stage}」：{g['block_reason']}。请先在对话卡片模式确认并冻结全局导演风格卡、确认澄清选项。")
    if stage == "slice":
        sd = proj.get("short_drama") if isinstance(proj.get("short_drama"), dict) else {}
        eps = [e for e in (sd.get("episodes") or []) if isinstance(e, dict)]
        if ep is not None:
            target = next((e for e in eps if int(e.get("index") or 0) == int(ep)), None)
            if target and not target.get("confirmed"):
                raise RuntimeError(f"第{ep}集分集主卡尚未确认冻结，禁止切片对镜。")
        elif eps and not g["all_episodes_confirmed"]:
            pending = [str(e.get("index")) for e in eps if not e.get("confirmed")]
            raise RuntimeError("以下分集主卡尚未确认冻结，禁止切片对镜：第 " + "、".join(pending) + " 集")


def _mark_downstream_stale(proj: dict, *, episode: int | None = None, reason: str = "") -> dict:
    touched = {"episode_scripts": 0, "clips": 0, "episodes": 0}
    for sc in proj.get("episode_scripts") or []:
        if not isinstance(sc, dict):
            continue
        if episode is None or int(sc.get("episode") or 0) == int(episode):
            if sc.get("scenes"):
                sc["stale"] = True
                sc["stale_reason"] = reason or "上游风格/底稿已更新"
                touched["episode_scripts"] += 1
    for ep in proj.get("episodes") or []:
        if not isinstance(ep, dict):
            continue
        if episode is not None and int(ep.get("index") or 0) != int(episode):
            continue
        for cl in ep.get("clips") or []:
            if isinstance(cl, dict):
                cl["stale"] = True
                cl["stale_reason"] = reason or "上游风格/底稿已更新"
                touched["clips"] += 1
        if ep.get("assemble"):
            ep["assemble_stale"] = True
            touched["episodes"] += 1
    return touched


# ───────────────────────── 卡片投影 ─────────────────────────


def _dialogue_cards(proj: dict, *, episode: int | None = None) -> list[dict]:
    sd = proj.get("short_drama") if isinstance(proj.get("short_drama"), dict) else {}
    cm = proj.get("card_mode") or {}
    sb = style_mod.style_from_project(proj)
    voice_map = (proj.get("locks") or {}).get("voice_map") or {}
    age_voice = {
        "child": "voice_chenmo_child",
        "teen": "voice_chenmo_teen",
        "youth": "voice_chenmo_youth",
        "adult": "voice_chenmo_adult",
    }
    cards: list[dict] = []
    for ep in sd.get("episodes") or []:
        if not isinstance(ep, dict):
            continue
        epi = int(ep.get("index") or 0)
        if episode is not None and epi != int(episode):
            continue
        for d in ep.get("dialogue_cards") or []:
            card = dict(d)
            kind = str(card.get("kind") or card.get("dialogue_mode") or "").strip()
            if kind == "on_screen":
                kind = "onscreen_dialogue"
            needs = bool(card.get("needs_lipsync"))
            if kind in {"offscreen_voiceover"}:
                card["dialogue_mode"] = "offscreen_voiceover"
                card["needs_lipsync"] = False
                card["pin"] = False
                card["voice_id"] = card.get("voice_id") or (sb.get("exec") or {}).get("voice", {}).get("narration_voice_id") or voice_map.get("旁白") or ""
                card["speaker"] = ""
                card["h3_audio_policy"] = (
                    "画外旁白：H3 音频参考用等长静音/低环境 drive_audio.wav（不喂人声 fitted.wav），"
                    "prompt 不拼旁白文本、闭口约束（closed mouth, lips sealed, no lip movement）；"
                    "decode 丢弃 H3 音轨后混入 fitted 旁白；pin=false"
                )
            elif kind in {"onscreen_dialogue"}:
                card["dialogue_mode"] = "onscreen_dialogue"
                card["needs_lipsync"] = True
                card["pin"] = True
                spk = card.get("speaker") or ""
                card["voice_id"] = card.get("voice_id") or voice_map.get(spk) or (f"voice_{spk}" if spk else "")
                card["h3_audio_policy"] = "同屏对白：喂已对齐 fitted.wav 并钉扎（pin=true），prompt 允许口型，H3 音频与画面同步"
            else:
                card["dialogue_mode"] = "action_no_dialogue"
                card["needs_lipsync"] = False
                card["pin"] = False
                card["speaker"] = ""
                card["h3_audio_policy"] = "纯动作/空镜：静音参考，不锁口型，不喂人声；decode 丢弃 H3 音轨后混环境/BGM"
            card["type"] = "dialogue_card"
            cards.append(card)
    return cards


def _audience_card(proj: dict, audience: dict | None) -> dict:
    aud = audience if isinstance(audience, dict) else {}
    latest = aud.get("latest_run") or {}
    gate = aud.get("gate") or {}
    pending = aud.get("pending_proposal") or {}
    versions = aud.get("versions") or []
    target = pending.get("target") if isinstance(pending.get("target"), dict) else {}
    pending_summary = pending.get("summary") or (target or {}).get("summary_label") or ""
    return {
        "id": "audience",
        "type": "audience_card",
        "title": "200 观众 / 改写建议卡",
        "available": bool(aud),
        "total_score": latest.get("total_score") if isinstance(latest, dict) else None,
        "score": latest.get("score") if isinstance(latest, dict) else (latest.get("avg_score") if isinstance(latest, dict) else None),
        "audience_count": latest.get("audience_count") or 0,
        "poison_points": latest.get("poison_points") or latest.get("toxic_points") or aud.get("poison_points") or [],
        "sweet_points": latest.get("sweet_points") or latest.get("reward_points") or aud.get("sweet_points") or [],
        "target": pending.get("target") or pending.get("target_summary") or {},
        "pending": {
            "proposal_id": pending.get("proposal_id") or "",
            "summary": pending_summary,
            "diff": pending.get("diff") or {},
            "change_count": (pending.get("diff") or {}).get("change_count") if isinstance(pending.get("diff"), dict) else None,
            "must_confirm": True,
        } if pending else {},
        "versions": versions,
        "active_version": aud.get("active_version") or "v1",
        "gate": gate,
        "actions": ["采用改写（生成新版本，下游标 stale）", "回滚到旧版本", "抽样复检", "重新模拟"],
        "note": "采用改写只生成新版本，不覆盖原稿；下游切片/首帧/成片标 stale。文本旁路，不占 H3/Flux 显存。",
    }


def _queue_card(proj: dict) -> dict:
    q = [x for x in (proj.get("queue") or []) if isinstance(x, dict)]
    cur = int(proj.get("queue_cursor") or 0)
    return {
        "id": "queue",
        "type": "task_queue_card",
        "title": "任务队列卡",
        "status": proj.get("status") or "",
        "phase": proj.get("phase") or "",
        "total": len(q),
        "done": min(cur, len(q)),
        "cursor": cur,
        "pending": len(q) - min(cur, len(q)),
        "running": proj.get("status") in {"running_queue", "queued"},
        "auto_batch": False,
        "note": "导入后不会自动批量生成；需确认风格卡/澄清选项/分集卡并手动逐集推进。",
        "items": [
            {
                "ep": x.get("ep"),
                "clip": x.get("clip"),
                "step": x.get("step"),
                "state": "done" if i < cur else "queued",
            }
            for i, x in enumerate(q[:60])
        ],
    }


def build_cards(proj: dict, novel: dict | None = None, *, ep_full: int | None = None, include_dialogue: bool = True, audience: dict | None = None) -> list[dict]:
    """把同一 project 数据投影成卡片列表（不产生第二份真源）。

    ep_full=None：分集主卡折叠，场次明细懒加载（scenes 为空，只给 scenes_count）；
    ep_full=N：展开第 N 集场次卡；ep_full=-1：全部展开。
    """
    cm = ensure_card_mode(proj, enabled=bool((proj.get("card_mode") or {}).get("enabled", False)))
    sd = proj.get("short_drama") if isinstance(proj.get("short_drama"), dict) else {}
    bible = bible_mod.load_bible(novel or {}, proj)
    sb = style_mod.style_from_project(proj, novel)
    validation = sd.get("parse_validation") or proj.get("parse_validation") or {}
    if not isinstance(validation, dict):
        validation = {}
    cards: list[dict] = []

    # 1) 文件/剧本导入卡
    for imp in cm.get("imports") or []:
        cards.append(dict(imp, type="import_card"))

    # 2) 全局导演风格卡
    cards.append(
        {
            "id": "style",
            "type": "style_card",
            "title": "全局导演风格卡（项目级 style_bible）",
            "style_bible": sb,
            "confirmed": bool(sb.get("confirmed")),
            "frozen": bool(sb.get("frozen")),
            "director_name_leak": style_mod.contains_director_name(
                json.dumps(sb.get("exec") or {}, ensure_ascii=False)
            ),
            "note": "参考气质仅内部理解；生图/视频/语音 prompt 只使用翻译后的可执行字段，不出现导演/电影名。",
        }
    )

    # 3) 澄清确认卡
    clar = cm.get("clarifications") or {}
    cards.append(
        {
            "id": "clarification",
            "type": "clarification_card",
            "title": "澄清确认卡（后端闸门）",
            "tabs": clar.get("tabs") or [],
            "confirmed": bool(clar.get("confirmed")),
            "confirmed_at": clar.get("confirmed_at") or "",
            "blocking": ["episode_parse", "script", "slice", "images", "render"],
            "note": "确认后才解锁集解析/逐场剧本/切片；未确认时后端直接拒绝。",
        }
    )

    # 4) 分集主卡（折叠摘要 / 展开场次）
    eps = [e for e in (sd.get("episodes") or []) if isinstance(e, dict)]
    order = cm.get("episode_order") or [int(e.get("index") or i) for i, e in enumerate(eps, start=1)]
    by_idx = {int(e.get("index") or 0): e for e in eps}
    ordered = [by_idx[i] for i in order if i in by_idx] + [e for e in eps if int(e.get("index") or 0) not in set(order)]
    for ep in ordered:
        epi = int(ep.get("index") or 0)
        full = ep_full is not None and (int(ep_full) == -1 or int(ep_full) == epi)
        scenes = ep.get("scenes") or []
        ep_style = (sb.get("episode_overrides") or {}).get(str(epi)) or {}
        card = {
            "id": f"ep_{epi}",
            "type": "episode_card",
            "episode": epi,
            "title": ep.get("title") or f"第{epi}集",
            "emotion": ep.get("emotion") or "",
            "hook": ep.get("hook") or "",
            "summary": ep.get("summary") or "",
            "core": ep.get("core") or "",
            "core_conflict": ep.get("core_conflict") or "",
            "duration": int(ep.get("duration") or ep.get("target_sec") or 0),
            "scenes_count": len(scenes),
            "scenes_required": ((validation.get("per_episode") or {}).get(str(epi)) or {}).get("required_scenes"),
            "validation": ep.get("validation") or {},
            "characters": ep.get("characters") or [],
            "props": ep.get("key_props") or [],
            "core_actions": ep.get("core_actions") or [],
            "target_sec": int(ep.get("target_sec") or ep.get("duration") or 0),
            "confirmed": bool(ep.get("confirmed")),
            "frozen": bool(ep.get("frozen")),
            "stale": bool(ep.get("stale")),
            "episode_style": ep_style,
            "style_locked_global": True,
            "lazy_scenes": not full,
            "scenes": (
                [
                    {
                        "scene_id": sc.get("scene_id") or f"EP{epi:02d}_S{int(sc.get('scene_no') or 0):02d}",
                        "scene_no": sc.get("scene_no"),
                        "scene_title": sc.get("scene_title") or sc.get("title") or "",
                        "title": sc.get("title") or sc.get("scene_title") or "",
                        "location": sc.get("location") or "",
                        "time": sc.get("time") or sc.get("time_of_day") or "",
                        "time_of_day": sc.get("time_of_day") or sc.get("time") or "",
                        "emotion": sc.get("emotion") or "",
                        "visual": sc.get("visual") or "",
                        "actions": list(sc.get("actions") or sc.get("action") or []),
                        "action": list(sc.get("action") or sc.get("actions") or []),
                        "voiceover": list(sc.get("voiceover") or []),
                        "narration": list(sc.get("narration") or []),
                        "dialogue": list(sc.get("dialogue") or sc.get("dialogues") or []),
                        "dialogues": list(sc.get("dialogues") or sc.get("dialogue") or []),
                        "props": list(sc.get("props") or []),
                        "continuity": list(sc.get("continuity") or []),
                        "compliance_notes": list(sc.get("compliance_notes") or sc.get("compliance") or []),
                        "compliance": list(sc.get("compliance") or []),
                        "raw_lines": sc.get("raw_lines") or [],
                    }
                    for sc in scenes
                ]
                if full
                else []
            ),
        }
        cards.append(card)

    # 5) 角色阶段卡
    stage_cards = []
    for c in bible.get("characters") or []:
        nm = c.get("name") or ""
        stage = c.get("stage") or ""
        refs = bible_mod.card_ref_images(c)
        stage_cards.append(
            {
                "id": f"char_{c.get('stage_key') or nm}",
                "type": "character_stage_card",
                "name": c.get("base_name") or nm,
                "stage": stage,
                "stage_key": c.get("stage_key") or "",
                "stage_label": nm,
                "role": c.get("role") or "",
                "gender": c.get("gender") or "",
                "age_range": c.get("age_range") or "",
                "clothing": c.get("clothing") or "",
                "appearance": c.get("appearance") or "",
                "face_id": bible_mod.get_field(c, "face_id"),
                "voice_id": bible_mod.get_field(c, "voice_id"),
                "narration_voice_id": (sb.get("exec") or {}).get("voice", {}).get("narration_voice_id") if (c.get("stage_key") == "adult") else "",
                "ref_images": list(refs or []),
                "image_versions": (cm.get("image_versions") or {}).get(f"character:{nm}") or [],
                "locked": bool(c.get("asset_lock", {}).get("locked") or refs),
            }
        )
    cards.extend(stage_cards)

    # 6) 场景 / 道具 / 年代卡
    for i, s in enumerate(bible.get("scenes") or [], start=1):
        nm = s.get("name") or f"场景{i}"
        cards.append(
            {
                "id": f"scene_{s.get('scene_id') or i}",
                "type": "scene_card",
                "name": nm,
                "kind": "scene",
                "scene_id": bible_mod.get_field(s, "scene_id") or "",
                "bg_key": s.get("bg_key") or nm,
                "visual": s.get("visual") or "",
                "lighting": s.get("lighting") or "",
                "time_of_day": s.get("time_of_day") or "",
                "note": s.get("note") or "",
                "ref_images": list(bible_mod.card_ref_images(s) or []),
                "image_versions": (cm.get("image_versions") or {}).get(f"scene:{nm}") or [],
            }
        )
    cards.append(
        {
            "id": "props_era",
            "type": "scene_card",
            "kind": "props_era",
            "title": "道具 / 年代 / 画风参考卡",
            "era": sd.get("era") or "",
            "props": sd.get("key_props") or [],
            "compliance_rules": sd.get("compliance_rules") or (sb.get("red_lines") or []),
            "art_color": sb.get("art_color") or {},
            "ref_images": list((cm.get("style_refs") or [])),
            "image_versions": (cm.get("image_versions") or {}).get("style:global") or [],
        }
    )

    # 7) 旁白/对白卡
    if include_dialogue:
        cards.extend(_dialogue_cards(proj, episode=ep_full))

    # 8/9) 200 观众 / 任务队列
    cards.append(_audience_card(proj, audience))
    cards.append(_queue_card(proj))
    return cards


def cards_payload(proj: dict, novel: dict | None = None, *, ep_full: int | None = None, include_dialogue: bool = True, audience: dict | None = None) -> dict:
    cm = ensure_card_mode(proj)
    cards = build_cards(proj, novel, ep_full=ep_full, include_dialogue=include_dialogue, audience=audience)
    sd = proj.get("short_drama") if isinstance(proj.get("short_drama"), dict) else {}
    validation = sd.get("parse_validation") or proj.get("parse_validation") or {}
    return {
        "ok": True,
        "enabled": bool(cm.get("enabled")),
        "novel_id": proj.get("novel_id"),
        "title": proj.get("title") or "",
        "gate": gate_status(proj),
        "parse_validation": validation,
        "compliance_tags": list(sd.get("compliance_tags") or proj.get("compliance_tags") or []),
        "compliance_rules": list(sd.get("compliance_rules") or proj.get("compliance_rules") or []),
        "narration_voice_id": sd.get("narration_voice_id") or proj.get("narration_voice_id") or "",
        "short_drama": sd,
        "style_bible": style_mod.style_from_project(proj, novel),
        "clarifications": cm.get("clarifications") or {},
        "project_params": cm.get("project_params") or {},
        "pending_image_diffs": cm.get("pending_image_diffs") or {},
        "image_assets": cm.get("image_assets") or [],
        "card_order": cm.get("card_order") or [],
        "cards": cards,
        "episode_order": cm.get("episode_order") or [],
    }


# ───────────────────────── 澄清 / 风格 / 分集操作 ─────────────────────────


def save_style_bible(store_root: Path, novel_id: str, raw: dict, *, confirm: bool = False, store=None) -> dict:
    from app.video.project import load_project, save_project

    proj = load_project(store_root, novel_id)
    ensure_card_mode(proj)
    novel = store.load_novel(novel_id) if store is not None else None
    sb = style_mod.normalize_style_bible(raw)
    if confirm:
        sb = style_mod.confirm_style_bible(sb)
    sb["updated_at"] = _now()
    _sync_style_everywhere(proj, novel, sb)
    cm = proj["card_mode"]
    cm["confirm_gate"]["style_confirmed"] = bool(sb.get("confirmed"))
    cm["confirm_gate"]["downstream_blocked"] = not (sb.get("confirmed") and cm.get("clarifications", {}).get("confirmed"))
    _mark_downstream_stale(proj, reason="全局风格卡已调整/确认")
    if novel is not None:
        store.save_novel(novel)
    save_project(store_root, proj)
    return {"ok": True, "style_bible": sb, "gate": gate_status(proj), "project": proj}


def confirm_style_bible(store_root: Path, novel_id: str, raw: dict | None = None, *, store=None) -> dict:
    from app.video.project import load_project

    proj = load_project(store_root, novel_id)
    sb0 = style_mod.style_from_project(proj)
    raw_in = raw if isinstance(raw, dict) and raw else sb0
    return save_style_bible(store_root, novel_id, raw_in, confirm=True, store=store)


def derive_episode_style(store_root: Path, novel_id: str, ep: int, tweak: dict | None = None, *, store=None) -> dict:
    from app.video.project import load_project, save_project

    proj = load_project(store_root, novel_id)
    novel = store.load_novel(novel_id) if store is not None else None
    sb = style_mod.style_from_project(proj)
    try:
        ep_style = style_mod.derive_episode_style(sb, ep, tweak)
    except RuntimeError:
        # 风格卡未确认：不允许派生
        raise
    except ValueError as exc:
        raise ValueError(str(exc)) from exc
    new_sb = ep_style["style_bible"]
    _sync_style_everywhere(proj, novel, new_sb)
    touched = _mark_downstream_stale(proj, episode=ep, reason=f"第{ep}集风格微调已更新")
    # 同步集卡上的 episode_style（short_drama 已是同一 sb 引用）
    sd = proj.get("short_drama") or {}
    for e in sd.get("episodes") or []:
        if int(e.get("index") or 0) == int(ep):
            e["episode_style"] = ep_style["episode_style"].get("override") or {}
            e["stale"] = True
            e["stale_reason"] = f"第{ep}集风格微调已更新"
    if novel is not None:
        novel["short_drama"] = copy.deepcopy(sd)
        store.save_novel(novel)
    save_project(store_root, proj)
    return {"ok": True, "episode": int(ep), "style_bible": new_sb, "episode_style": ep_style["episode_style"], "stale": touched, "gate": gate_status(proj)}


def confirm_clarifications(store_root: Path, novel_id: str, values: dict | None = None, *, store=None) -> dict:
    from app.video.project import load_project, save_project

    proj = load_project(store_root, novel_id)
    cm = ensure_card_mode(proj)
    clar = cm.get("clarifications") if isinstance(cm.get("clarifications"), dict) else _default_clarifications()
    vals = values if isinstance(values, dict) else {}
    tabs = clar.get("tabs") or _default_clarifications()["tabs"]
    for t in tabs:
        tid = t.get("id")
        if tid in vals and str(vals.get(tid) or "").strip():
            t["value"] = str(vals[tid]).strip()
        t["confirmed"] = True
    # 校验必填
    missing = [t.get("label") for t in tabs if t.get("required", True) and not str(t.get("value") or "").strip()]
    if missing:
        raise ValueError("澄清选项未填完整：" + "、".join(str(m) for m in missing))
    clar["tabs"] = tabs
    clar["confirmed"] = True
    clar["confirmed_at"] = _now()
    cm["clarifications"] = clar
    # 应用选项到项目参数
    by_id = {t["id"]: t["value"] for t in tabs}
    novel = store.load_novel(novel_id) if store is not None else None
    sb = style_mod.style_from_project(proj, novel)
    try:
        ep_sec = int(by_id.get("episode_sec") or proj.get("episode_sec") or 300)
        ep_sec = max(30, min(600, ep_sec))
    except Exception:
        ep_sec = 300
    aspect = str(by_id.get("aspect") or proj.get("aspect") or "16:9")
    if aspect not in {"16:9", "9:16", "1:1", "4:3"}:
        aspect = "16:9"
    voice_id = str(by_id.get("narration_voice") or (sb.get("exec") or {}).get("voice", {}).get("narration_voice_id") or "")
    stage_choice = str(by_id.get("age_split") or "4stages")
    # 同步风格卡里的旁白音色/参数
    ex = sb.setdefault("exec", {})
    voice = ex.setdefault("voice", {})
    voice["narration_voice_id"] = voice_id
    sb.setdefault("project_params", {}).update({"episode_sec": ep_sec, "aspect": aspect, "age_split": stage_choice})
    _sync_style_everywhere(proj, novel, sb)
    proj["episode_sec"] = ep_sec
    proj["aspect"] = aspect
    from app.video.render_spec import resolve_size

    try:
        w, h = resolve_size(aspect, str((proj.get("render") or {}).get("resolution") or "720p"))
    except Exception:
        w, h = 1280, 720
    r = proj.setdefault("render", {})
    r.update({"aspect": aspect, "width": w, "height": h})
    (proj.setdefault("locks", {}).setdefault("style", {})).update(
        {"aspect": aspect, "size": [w, h], "style_bible_confirmed": bool(sb.get("confirmed"))}
    )
    # 更新每集 target_sec（未冻结的可改；已冻结保留）
    sd = proj.get("short_drama") if isinstance(proj.get("short_drama"), dict) else {}
    proj["short_drama"] = sd
    # 同步各处每集时长，避免 cards_get 的 _heal_episode_timing 以 short_drama 旧值为准回写
    sd["episode_sec"] = ep_sec
    for key in ("episode_plan", "duration", "episode_outline"):
        blk = proj.get(key)
        if isinstance(blk, dict) and blk:
            blk["episode_sec"] = ep_sec
    for ep in sd.get("episodes") or []:
        if not ep.get("frozen"):
            ep["target_sec"] = ep_sec
    if novel is not None:
        meta = dict(novel.get("meta") or {})
        meta.update({"episode_sec": ep_sec, "aspect": aspect})
        novel["meta"] = meta
        novel["short_drama"] = copy.deepcopy(sd)
        store.save_novel(novel)
    cm = proj["card_mode"]
    cm["clarifications"] = clar
    cm["confirm_gate"]["clarifications_confirmed"] = True
    cm["confirm_gate"]["style_confirmed"] = bool(sb.get("confirmed"))
    cm["confirm_gate"]["downstream_blocked"] = not (sb.get("confirmed") and clar.get("confirmed"))
    save_project(store_root, proj)
    return {"ok": True, "clarifications": clar, "gate": gate_status(proj), "project": proj}


def _episode(proj: dict, ep_no: int) -> tuple[dict, list]:
    sd = proj.get("short_drama") if isinstance(proj.get("short_drama"), dict) else {}
    eps = sd.get("episodes") if isinstance(sd.get("episodes"), list) else []
    for i, e in enumerate(eps):
        if isinstance(e, dict) and int(e.get("index") or 0) == int(ep_no):
            return e, eps
    raise ValueError(f"找不到第 {ep_no} 集卡片")


def _rebuild_ep_dialogue_cards(ep: dict) -> None:
    # 与 doc_import 同源：复用其归类逻辑
    cards: list[dict] = []
    idx = 0
    epi = int(ep.get("index") or 0)
    for sc in ep.get("scenes") or []:
        sc_no = int(sc.get("scene_no") or 0)
        for vo in sc.get("narration") or []:
            idx += 1
            cards.append(
                {
                    "id": f"E{epi:02d}_S{sc_no:02d}_V{idx:02d}",
                    "type": "dialogue_card",
                    "episode": epi,
                    "scene_no": sc_no,
                    "kind": "offscreen_voiceover",
                    "dialogue_mode": "offscreen_voiceover",
                    "needs_lipsync": False,
                    "speaker": "",
                    "voice_id": "",
                    "text": vo,
                    "pin": False,
                    "audio_policy": "discard_h3_mux_fitted_voiceover",
                }
            )
        for d in sc.get("dialogues") or []:
            if d.get("voiceover") or d.get("dialogue_mode") == "offscreen_voiceover":
                continue
            idx += 1
            cards.append(
                {
                    "id": f"E{epi:02d}_S{sc_no:02d}_D{idx:02d}",
                    "type": "dialogue_card",
                    "episode": epi,
                    "scene_no": sc_no,
                    "kind": "onscreen_dialogue",
                    "dialogue_mode": "onscreen_dialogue",
                    "needs_lipsync": True,
                    "speaker": d.get("speaker") or "",
                    "voice_id": "",
                    "text": d.get("text") or "",
                    "pin": True,
                    "audio_policy": "pinned_fitted",
                }
            )
    ep["dialogue_cards"] = cards


def _canonical_scene(sc: dict, epi: int, *, narration_voice_id: str = "voice_chenmo_adult") -> dict:
    """统一场次结构：canonical 字段 + 旧字段别名同步，编辑保存不丢旁白/短句/道具/合规。"""
    sc_no = int(sc.get("scene_no") or 0)
    if not sc_no:
        sc_no = 1
        sc["scene_no"] = 1
    if not sc.get("scene_id"):
        sc["scene_id"] = f"EP{int(epi):02d}_S{sc_no:02d}"
    title = str(sc.get("scene_title") or sc.get("title") or f"第{sc_no}场")
    sc["title"] = str(sc.get("title") or title)
    sc["scene_title"] = title
    sc["time_of_day"] = str(sc.get("time_of_day") or sc.get("time") or "")
    sc["time"] = sc["time_of_day"]
    vis = sc.get("visual")
    if isinstance(vis, list):
        vis = "\n".join(str(x) for x in vis if str(x).strip())
    sc["visual"] = str(vis or "")
    # actions/action
    acts = sc.get("actions") if isinstance(sc.get("actions"), list) else None
    if acts is None:
        acts = sc.get("action") if isinstance(sc.get("action"), list) else []
    acts = [str(x).strip() for x in acts if str(x).strip()]
    sc["actions"] = acts
    sc["action"] = acts
    # 旁白：voiceover(canonical 对象数组) / narration(文本数组)
    vo_in = sc.get("voiceover") if isinstance(sc.get("voiceover"), list) else None
    narr_in = sc.get("narration") if isinstance(sc.get("narration"), list) else None
    vo_objs: list[dict] = []
    if vo_in:
        for i, item in enumerate(vo_in, start=1):
            if isinstance(item, dict):
                d = dict(item)
                txt = str(d.get("text") or d.get("narration") or "").strip()
                if not txt:
                    continue
                d.update(
                    {
                        "id": d.get("id") or f"{sc['scene_id']}_V{i:02d}",
                        "speaker": "",
                        "text": txt,
                        "voiceover": True,
                        "dialogue_mode": "offscreen_voiceover",
                        "needs_lipsync": False,
                        "pin": False,
                        "voice_id": d.get("voice_id") or narration_voice_id,
                        "audio_policy": d.get("audio_policy") or "discard_h3_mux_fitted_voiceover",
                    }
                )
                vo_objs.append(d)
            else:
                txt = str(item or "").strip()
                if txt:
                    vo_objs.append(
                        {
                            "id": f"{sc['scene_id']}_V{len(vo_objs) + 1:02d}",
                            "speaker": "",
                            "text": txt,
                            "voiceover": True,
                            "dialogue_mode": "offscreen_voiceover",
                            "needs_lipsync": False,
                            "pin": False,
                            "voice_id": narration_voice_id,
                            "audio_policy": "discard_h3_mux_fitted_voiceover",
                        }
                    )
    elif narr_in is not None:
        for t in narr_in:
            txt = str(t or "").strip()
            if txt:
                vo_objs.append(
                    {
                        "id": f"{sc['scene_id']}_V{len(vo_objs) + 1:02d}",
                        "speaker": "",
                        "text": txt,
                        "voiceover": True,
                        "dialogue_mode": "offscreen_voiceover",
                        "needs_lipsync": False,
                        "pin": False,
                        "voice_id": narration_voice_id,
                        "audio_policy": "discard_h3_mux_fitted_voiceover",
                    }
                )
    else:
        # 已有 narration 兜底
        for t in sc.get("narration") or []:
            txt = str(t or "").strip()
            if txt:
                vo_objs.append(
                    {
                        "id": f"{sc['scene_id']}_V{len(vo_objs) + 1:02d}",
                        "speaker": "",
                        "text": txt,
                        "voiceover": True,
                        "dialogue_mode": "offscreen_voiceover",
                        "needs_lipsync": False,
                        "pin": False,
                        "voice_id": narration_voice_id,
                        "audio_policy": "discard_h3_mux_fitted_voiceover",
                    }
                )
    sc["voiceover"] = vo_objs
    sc["narration"] = [d["text"] for d in vo_objs]
    # 同屏短句：dialogue(canonical) / dialogues(旧别名)
    dl_in = sc.get("dialogue") if isinstance(sc.get("dialogue"), list) else None
    if dl_in is None:
        dl_in = sc.get("dialogues") if isinstance(sc.get("dialogues"), list) else []
    dl_objs: list[dict] = []
    for row in dl_in:
        if isinstance(row, str):
            spk, sep, txt = row.partition("：")
            if not sep:
                spk, sep, txt = row.partition(":")
            if not sep:
                spk, txt = "", row
            spk, txt = spk.strip(), txt.strip()
            if not txt:
                continue
            dl_objs.append(
                {
                    "speaker": spk,
                    "text": txt,
                    "voiceover": False,
                    "dialogue_mode": "onscreen_dialogue",
                    "needs_lipsync": True,
                    "pin": True,
                    "audio_policy": "pinned_fitted",
                    "voice_id": f"voice_{spk}" if spk else "",
                }
            )
        elif isinstance(row, dict):
            txt = str(row.get("text") or "").strip()
            if not txt:
                continue
            spk = str(row.get("speaker") or "").strip()
            d = dict(row)
            d.update(
                {
                    "speaker": spk,
                    "text": txt,
                    "voiceover": False,
                    "dialogue_mode": "onscreen_dialogue",
                    "needs_lipsync": True,
                    "pin": True,
                    "audio_policy": d.get("audio_policy") or "pinned_fitted",
                    "voice_id": d.get("voice_id") or (f"voice_{spk}" if spk else ""),
                }
            )
            dl_objs.append(d)
    sc["dialogue"] = dl_objs
    sc["dialogues"] = dl_objs
    # 道具 / 合规 / 连续性
    for k in ("props", "continuity", "compliance", "compliance_notes"):
        v = sc.get(k)
        if isinstance(v, str):
            v = [x.strip() for x in re.split(r"[,，;；、\n]+", v) if x.strip()]
        elif isinstance(v, list):
            v = [str(x).strip() for x in v if str(x).strip()]
        else:
            v = []
        sc[k] = list(dict.fromkeys(v))
    return sc


def _revalidate_short_drama(proj: dict, sd: dict) -> dict:
    """编辑后重算解析完整性校验，保持同一真源并重新标红。"""
    existing = sd.get("parse_validation") or proj.get("parse_validation")
    src = str(sd.get("source_text") or "")
    if not existing and not src:
        return {}
    from app.video.screenplay_parse import validate_screenplay

    try:
        validation = validate_screenplay(
            sd,
            text=src,
            params={"protagonist": str((sd.get("project_params") or {}).get("protagonist") or "")},
        )
    except Exception as exc:  # noqa: BLE001
        validation = {"ok": False, "errors": [{"code": "VALIDATION_ERROR", "message": str(exc)}], "warnings": []}
    sd["parse_validation"] = validation
    proj["parse_validation"] = copy.deepcopy(validation)
    cm = proj.get("card_mode") if isinstance(proj.get("card_mode"), dict) else None
    if cm is not None:
        cg = cm.setdefault("confirm_gate", {})
        style_ok = bool(style_mod.style_from_project(proj).get("confirmed"))
        clar_ok = bool((cm.get("clarifications") or {}).get("confirmed"))
        cg["parse_ok"] = bool(validation.get("ok"))
        cg["downstream_blocked"] = not (style_ok and clar_ok and bool(validation.get("ok")))
    return validation


def _sync_episode_scripts_from_draft(proj: dict, sd: dict, ep_no: int | None = None) -> int:
    """把短剧底稿逐场同步到视频工作台「逐场剧本」episode_scripts（不是两套数据）。"""
    scripts = proj.get("episode_scripts") or []
    by_ep = {
        int(e.get("index") or 0): e
        for e in (sd.get("episodes") or [])
        if isinstance(e, dict)
    }
    synced = 0
    for entry in scripts:
        if not isinstance(entry, dict):
            continue
        epi = int(entry.get("episode") or 0)
        if ep_no is not None and epi != int(ep_no):
            continue
        draft_ep = by_ep.get(epi)
        if not draft_ep:
            continue
        entry["episode_title"] = draft_ep.get("title") or entry.get("episode_title") or f"第{epi}集"
        entry["source"] = "short_drama_draft"
        entry["raw_lines"] = list(draft_ep.get("raw_lines") or [])
        entry["draft_scenes"] = copy.deepcopy(draft_ep.get("scenes") or [])
        entry["closing_empty_shot"] = copy.deepcopy(draft_ep.get("closing_empty_shot") or {})
        entry["core"] = draft_ep.get("core") or ""
        entry["hook"] = draft_ep.get("hook") or ""
        entry["compliance_notes"] = list(draft_ep.get("compliance_notes") or [])
        synced += 1
    return synced


def apply_card_action(store_root: Path, novel_id: str, action: str, payload: dict | None = None, *, store=None) -> dict:
    """卡片可编辑/排序/增删/确认冻结：全部写回同一 project/short_drama 真源。"""
    from app.video.project import load_project, save_project

    p = dict(payload or {})
    act = str(action or "").strip()
    proj = load_project(store_root, novel_id)
    cm = ensure_card_mode(proj)
    novel = store.load_novel(novel_id) if store is not None else None
    sd = proj.get("short_drama") if isinstance(proj.get("short_drama"), dict) else {}
    proj["short_drama"] = sd
    touched: dict = {}

    if act in {"edit_episode", "update_episode"}:
        ep_no = int(p.get("episode") or 0)
        ep, eps = _episode(proj, ep_no)
        if ep.get("frozen"):
            raise RuntimeError(f"第{ep_no}集已确认冻结，不能直接编辑；请先取消冻结。")
        fields = p.get("fields") if isinstance(p.get("fields"), dict) else p
        allowed = (
            "title",
            "emotion",
            "hook",
            "summary",
            "core",
            "core_conflict",
            "target_sec",
            "duration",
            "duration_sec",
            "characters",
            "key_props",
            "core_actions",
            "compliance_notes",
        )
        for k in allowed:
            if k in fields:
                if k in {"target_sec", "duration", "duration_sec"}:
                    sec = max(2, min(600, int(float(fields[k] or 0) or ep.get("target_sec") or 300)))
                    ep["target_sec"] = ep["duration"] = ep["duration_sec"] = sec
                elif k in {"characters", "key_props", "core_actions", "compliance_notes"}:
                    v = fields[k]
                    if isinstance(v, str):
                        v = [x.strip() for x in re.split(r"[,，;；、\n]+", v) if x.strip()]
                    ep[k] = list(v or [])
                else:
                    ep[k] = str(fields[k] or "")
                if k == "core" and "core_conflict" not in fields:
                    ep["core_conflict"] = ep.get("core") or ""
        ep["scenes_count"] = len(ep.get("scenes") or [])
        ep["stale"] = True
        ep["edited_at"] = _now()
        touched = _mark_downstream_stale(proj, episode=ep_no, reason="分集主卡已编辑")
        _revalidate_short_drama(proj, sd)
        _sync_episode_scripts_from_draft(proj, sd, ep_no)
        out = {"ok": True, "episode": ep, "stale": touched}

    elif act in {"edit_scene", "update_scene"}:
        ep_no = int(p.get("episode") or 0)
        sc_no = int(p.get("scene_no") or 0)
        ep, eps = _episode(proj, ep_no)
        if ep.get("frozen"):
            raise RuntimeError(f"第{ep_no}集已确认冻结，不能编辑场次。")
        scene = next((s for s in ep.get("scenes") or [] if int(s.get("scene_no") or 0) == sc_no), None)
        if scene is None:
            raise ValueError(f"第{ep_no}集找不到第{sc_no}场")
        fields = p.get("fields") if isinstance(p.get("fields"), dict) else p
        # 标量字段：canonical + 旧别名
        for k in ("title", "scene_title", "location", "time", "time_of_day", "emotion", "continuity"):
            if k not in fields:
                continue
            v = fields[k]
            if k == "continuity":
                if isinstance(v, str):
                    v = [x.strip() for x in re.split(r"[；;\n]+", v) if x.strip()]
                scene["continuity"] = list(v or [])
                continue
            scene[k] = str(v or "")
            if k == "title":
                scene["scene_title"] = str(v or "")
            elif k == "scene_title":
                scene["title"] = str(v or "")
            elif k == "time":
                scene["time_of_day"] = str(v or "")
            elif k == "time_of_day":
                scene["time"] = str(v or "")
        # 画面：canonical visual 为字符串；兼容旧数组
        if "visual" in fields:
            v = fields["visual"]
            if isinstance(v, list):
                v = "\n".join(str(x) for x in v if str(x).strip())
            scene["visual"] = str(v or "").strip()
        # 动作：canonical actions / 旧 action
        for k in ("actions", "action"):
            if k in fields:
                v = fields[k]
                if isinstance(v, str):
                    v = [x.strip() for x in re.split(r"\n+", v) if x.strip()]
                acts = [str(x).strip() for x in (v or []) if str(x).strip()]
                scene["actions"] = acts
                scene["action"] = acts
        # 旁白：canonical voiceover / 旧 narration；统一成年陈默 voice_id
        if "voiceover" in fields or "narration" in fields:
            v = fields["voiceover"] if "voiceover" in fields else fields["narration"]
            if isinstance(v, str):
                v = [x.strip() for x in v.splitlines() if x.strip()]
            scene["voiceover"] = list(v or [])
            scene["narration"] = None  # 让 canonical helper 从 voiceover 重建文本数组
            if scene["narration"] is None:
                scene.pop("narration", None)
        # 同屏短句：canonical dialogue / 旧 dialogues
        if "dialogue" in fields or "dialogues" in fields:
            dl = fields["dialogue"] if "dialogue" in fields else fields["dialogues"]
            if isinstance(dl, str):
                dl = [x.strip() for x in dl.splitlines() if x.strip()]
            scene["dialogue"] = list(dl or [])
            scene.pop("dialogues", None)
        # 道具 / 合规：旧字段与新字段互通
        for k in ("props",):
            if k in fields:
                v = fields[k]
                if isinstance(v, str):
                    v = [x.strip() for x in re.split(r"[,，;；、\n]+", v) if x.strip()]
                scene["props"] = list(v or [])
        for k in ("compliance", "compliance_notes"):
            if k in fields:
                v = fields[k]
                if isinstance(v, str):
                    v = [x.strip() for x in re.split(r"[；;\n]+", v) if x.strip()]
                scene[k] = list(v or [])
        narration_voice = str(
            (proj.get("narration_voice_id") or (sd.get("narration_voice_id") if isinstance(sd, dict) else "") or "voice_chenmo_adult")
        )
        _canonical_scene(scene, ep_no, narration_voice_id=narration_voice)
        _rebuild_ep_dialogue_cards(ep)
        ep["scenes_count"] = len(ep.get("scenes") or [])
        ep["stale"] = True
        ep["edited_at"] = _now()
        touched = _mark_downstream_stale(proj, episode=ep_no, reason="场次卡已编辑")
        _revalidate_short_drama(proj, sd)
        _sync_episode_scripts_from_draft(proj, sd, ep_no)
        out = {"ok": True, "scene": scene, "episode": ep, "stale": touched}

    elif act == "add_scene":
        ep_no = int(p.get("episode") or 0)
        ep, eps = _episode(proj, ep_no)
        if ep.get("frozen"):
            raise RuntimeError(f"第{ep_no}集已确认冻结，不能新增场次。")
        sc_list = ep.setdefault("scenes", [])
        nxt = max([int(s.get("scene_no") or 0) for s in sc_list] + [0]) + 1
        sc = {
            "scene_no": nxt,
            "scene_id": f"EP{ep_no:02d}_S{nxt:02d}",
            "title": str(p.get("title") or p.get("scene_title") or f"第{nxt}场"),
            "scene_title": str(p.get("scene_title") or p.get("title") or f"第{nxt}场"),
            "location": str(p.get("location") or ""),
            "time_of_day": str(p.get("time_of_day") or p.get("time") or ""),
            "time": str(p.get("time") or p.get("time_of_day") or ""),
            "emotion": str(p.get("emotion") or ""),
            "visual": str(p.get("visual") or ""),
            "raw_lines": [],
            "actions": list(p.get("actions") or p.get("action") or []),
            "voiceover": list(p.get("voiceover") or p.get("narration") or []),
            "dialogue": list(p.get("dialogue") or p.get("dialogues") or []),
            "props": list(p.get("props") or []),
            "continuity": list(p.get("continuity") or []),
            "compliance_notes": list(p.get("compliance_notes") or p.get("compliance") or []),
            "compliance": list(p.get("compliance") or []),
        }
        narration_voice = str(
            (proj.get("narration_voice_id") or (sd.get("narration_voice_id") if isinstance(sd, dict) else "") or "voice_chenmo_adult")
        )
        _canonical_scene(sc, ep_no, narration_voice_id=narration_voice)
        sc_list.append(sc)
        sc_list.sort(key=lambda s: int(s.get("scene_no") or 0))
        _rebuild_ep_dialogue_cards(ep)
        ep["scenes_count"] = len(sc_list)
        ep["stale"] = True
        _revalidate_short_drama(proj, sd)
        _sync_episode_scripts_from_draft(proj, sd, ep_no)
        out = {"ok": True, "scene": sc, "episode": ep}

    elif act == "delete_scene":
        ep_no = int(p.get("episode") or 0)
        sc_no = int(p.get("scene_no") or 0)
        ep, eps = _episode(proj, ep_no)
        if ep.get("frozen"):
            raise RuntimeError(f"第{ep_no}集已确认冻结，不能删除场次。")
        before = len(ep.get("scenes") or [])
        ep["scenes"] = [s for s in (ep.get("scenes") or []) if int(s.get("scene_no") or 0) != sc_no]
        if len(ep["scenes"]) == before:
            raise ValueError(f"第{ep_no}集找不到第{sc_no}场")
        _rebuild_ep_dialogue_cards(ep)
        ep["scenes_count"] = len(ep.get("scenes") or [])
        ep["stale"] = True
        _revalidate_short_drama(proj, sd)
        _sync_episode_scripts_from_draft(proj, sd, ep_no)
        out = {"ok": True, "episode": ep}

    elif act == "reorder_scenes":
        ep_no = int(p.get("episode") or 0)
        order = [int(x) for x in (p.get("order") or [])]
        ep, eps = _episode(proj, ep_no)
        if ep.get("frozen"):
            raise RuntimeError(f"第{ep_no}集已确认冻结，不能排序场次。")
        by_no = {int(s.get("scene_no") or 0): s for s in ep.get("scenes") or []}
        new_list = [by_no[n] for n in order if n in by_no]
        for s in ep.get("scenes") or []:
            if s not in new_list:
                new_list.append(s)
        for i, s in enumerate(new_list, start=1):
            s["scene_no"] = i
            s["scene_id"] = f"EP{ep_no:02d}_S{i:02d}"
        ep["scenes"] = new_list
        ep["scenes_count"] = len(new_list)
        _rebuild_ep_dialogue_cards(ep)
        _revalidate_short_drama(proj, sd)
        _sync_episode_scripts_from_draft(proj, sd, ep_no)
        out = {"ok": True, "episode": ep}

    elif act == "reorder_episodes":
        order = [int(x) for x in (p.get("order") or [])]
        eps = sd.get("episodes") or []
        existing = [int(e.get("index") or 0) for e in eps]
        clean = [x for x in order if x in existing]
        for x in existing:
            if x not in clean:
                clean.append(x)
        cm["episode_order"] = clean
        out = {"ok": True, "episode_order": clean}

    elif act == "add_episode":
        eps = sd.get("episodes") if isinstance(sd.get("episodes"), list) else []
        nxt = max([int(e.get("index") or 0) for e in eps] + [0]) + 1
        ep_sec = int(proj.get("episode_sec") or 300)
        ep = {
            "index": nxt,
            "title": str(p.get("title") or f"第{nxt}集"),
            "emotion": str(p.get("emotion") or ""),
            "hook": str(p.get("hook") or ""),
            "summary": str(p.get("summary") or ""),
            "core_conflict": "",
            "characters": [],
            "key_props": [],
            "core_actions": [],
            "raw_lines": [],
            "scenes": [],
            "dialogue_cards": [],
            "target_sec": ep_sec,
            "confirmed": False,
            "frozen": False,
            "stale": False,
        }
        eps.append(ep)
        eps.sort(key=lambda e: int(e.get("index") or 0))
        sd["episodes"] = eps
        cm["episode_order"] = [int(e.get("index") or 0) for e in eps]
        sd["episode_count"] = len(eps)
        proj["episode_count"] = len(eps)
        out = {"ok": True, "episode": ep, "episode_count": len(eps)}

    elif act == "delete_episode":
        ep_no = int(p.get("episode") or 0)
        ep, eps = _episode(proj, ep_no)
        if ep.get("frozen"):
            raise RuntimeError(f"第{ep_no}集已确认冻结，不能删除。")
        eps.remove(ep)
        cm["episode_order"] = [int(e.get("index") or 0) for e in eps]
        sd["episode_count"] = len(eps)
        proj["episode_count"] = len(eps)
        out = {"ok": True, "episode_count": len(eps)}

    elif act in {"confirm_episode", "freeze_episode", "unfreeze_episode"}:
        ep_no = int(p.get("episode") or 0)
        ep, eps = _episode(proj, ep_no)
        accepted = bool(p.get("accepted", act != "unfreeze_episode"))
        if act == "unfreeze_episode":
            ep["confirmed"] = False
            ep["frozen"] = False
            ep["confirmed_at"] = ""
            ep["frozen_at"] = ""
        else:
            if accepted and not (ep.get("scenes") or []):
                raise RuntimeError(f"第{ep_no}集没有任何场次，不能确认冻结。")
            ep_val = ep.get("validation") if isinstance(ep.get("validation"), dict) else {}
            if accepted and ep_val and not ep_val.get("ok"):
                raise RuntimeError(
                    f"第{ep_no}集解析校验未通过，不能确认冻结："
                    + "；".join(str(x) for x in (ep_val.get("errors") or [])[:3])
                )
            ep["confirmed"] = accepted
            ep["frozen"] = bool(accepted and p.get("freeze", True))
            ep["confirmed_at"] = _now() if accepted else ""
            ep["frozen_at"] = _now() if accepted else ""
            if accepted:
                ep["snapshot"] = {
                    "title": ep.get("title"),
                    "emotion": ep.get("emotion"),
                    "hook": ep.get("hook"),
                    "scenes_count": len(ep.get("scenes") or []),
                    "frozen_at": ep["frozen_at"],
                }
        out = {"ok": True, "episode": ep, "gate": gate_status(proj)}

    elif act == "edit_style":
        sb = style_mod.normalize_style_bible(p.get("style_bible") or p)
        if style_mod.style_from_project(proj).get("frozen") and not p.get("unlock"):
            # 已冻结风格卡不可改，需显式 unlock
            raise RuntimeError("全局风格卡已冻结；如需修改请先取消冻结或在卡片里点「调整并重新确认」。")
        sb["confirmed"] = False
        sb["frozen"] = False
        sb["updated_at"] = _now()
        _sync_style_everywhere(proj, novel, sb)
        cm["confirm_gate"]["style_confirmed"] = False
        out = {"ok": True, "style_bible": sb, "gate": gate_status(proj)}

    elif act in {"confirm_style", "freeze_style"}:
        sb0 = style_mod.style_from_project(proj, novel)
        raw = p.get("style_bible") if isinstance(p.get("style_bible"), dict) else sb0
        sb = style_mod.confirm_style_bible(raw)
        _sync_style_everywhere(proj, novel, sb)
        cm["confirm_gate"]["style_confirmed"] = True
        cm["confirm_gate"]["downstream_blocked"] = not (sb.get("confirmed") and cm.get("clarifications", {}).get("confirmed"))
        touched = _mark_downstream_stale(proj, reason="全局风格卡已确认冻结")
        out = {"ok": True, "style_bible": sb, "gate": gate_status(proj), "stale": touched}

    elif act == "unfreeze_style":
        sb = style_mod.style_from_project(proj, novel)
        sb["frozen"] = False
        sb["confirmed"] = True  # 解冻后仍保留已确认状态，但可编辑
        _sync_style_everywhere(proj, novel, sb)
        out = {"ok": True, "style_bible": sb, "gate": gate_status(proj)}

    elif act in {"derive_episode_style", "episode_style"}:
        ep_no = int(p.get("episode") or 0)
        tweak = p.get("tweak") if isinstance(p.get("tweak"), dict) else {}
        res = derive_episode_style(store_root, novel_id, ep_no, tweak, store=store)
        return res

    elif act in {"confirm_clarifications", "edit_clarifications"}:
        vals = p.get("values") if isinstance(p.get("values"), dict) else p
        vals = {k: v for k, v in vals.items() if k in {"age_split", "episode_sec", "aspect", "narration_voice"}}
        res = confirm_clarifications(store_root, novel_id, vals, store=store)
        return res

    elif act in {"reorder_cards"}:
        order = [str(x) for x in (p.get("order") or [])]
        if not order:
            raise ValueError("缺少卡片顺序 order")
        cm["card_order"] = order
        out = {"ok": True, "card_order": order}

    elif act == "confirm_card":
        cid = str(p.get("card_id") or "")
        if cid.startswith("ep_"):
            proj_save = proj
            sd["episodes"]  # noqa
            act2 = "confirm_episode"
            out = apply_card_action(store_root, novel_id, act2, {"episode": int(cid.split("_")[1]) if cid.split("_")[1].isdigit() else 0}, store=store)
            return out
        raise ValueError(f"未知卡片：{cid}")

    else:
        raise ValueError(f"不支持的卡片操作：{act}")

    # 写回同一真源
    proj["short_drama"] = sd
    cm["updated_at"] = _now()
    proj["card_mode"] = cm
    if novel is not None:
        novel["short_drama"] = copy.deepcopy(sd)
        if act in {"add_episode", "delete_episode", "reorder_episodes"}:
            meta = dict(novel.get("meta") or {})
            meta["episode_count"] = len(sd.get("episodes") or [])
            meta["target_chapters"] = meta["episode_count"]
            meta["book_chapters"] = meta["episode_count"]
            novel["meta"] = meta
        store.save_novel(novel)
    save_project(store_root, proj)
    out["gate"] = gate_status(proj)
    return out


# ───────────────────────── 图片上传 / 版本 / Diff ─────────────────────────


def import_images(store_root: Path, novel_id: str, *, files: list[dict], bindings: list[dict] | None = None, store=None) -> dict:
    """多图上传：落盘为带版本号的新文件；生成 Diff 等人工确认，不自动覆盖旧资产。"""
    from app.video.project import load_project, save_project, video_dir

    if not files:
        raise ValueError("请至少上传一张图片")
    proj = load_project(store_root, novel_id)
    cm = ensure_card_mode(proj)
    vroot = video_dir(store_root, novel_id)
    novel = store.load_novel(novel_id) if store is not None else None
    bible = bible_mod.load_bible(novel or {}, proj)
    binds = bindings if isinstance(bindings, list) and bindings else [{"card_kind": "character", "card_name": "", "apply_to_all": True}]
    diffs: list[dict] = []
    saved: list[dict] = []
    for i, f in enumerate(files):
        fname = str(f.get("filename") or f"image_{i + 1}.png")
        b64 = str(f.get("content_base64") or f.get("data_base64") or "")
        if "," in b64 and b64.strip().startswith("data:"):
            b64 = b64.split(",", 1)[1]
        try:
            data = base64.b64decode(b64, validate=False)
        except Exception as exc:
            raise ValueError(f"图片 {fname} base64 解码失败：{exc}") from exc
        sha = hashlib.sha256(data).hexdigest()[:16]
        bind = binds[i] if i < len(binds) else binds[-1]
        kind = str(f.get("card_kind") or bind.get("card_kind") or "character")
        name = str(f.get("card_name") or bind.get("card_name") or "")
        if not name and bind.get("apply_to_all"):
            # 支持吸附到全部角色阶段卡/场景卡
            name = "*"
        versions = cm.setdefault("image_versions", {})
        vkey = f"{kind}:{name}"
        vlist = versions.setdefault(vkey, [])
        next_ver = max([int(v.get("version") or 0) for v in vlist] + [0]) + 1
        safe_kind = _safe_path_component(kind) or "character"
        safe_name = _safe_path_component(name)
        safe_key = f"{safe_kind}:{safe_name}".replace(":", "_").replace("*", "all")
        images_root = (vroot / "uploads" / "images").resolve()
        out_dir = vroot / "uploads" / "images" / safe_key / f"v{next_ver:03d}"
        out_path = out_dir / _safe_name(fname)
        if (
            not out_dir.resolve().is_relative_to(images_root)
            or out_dir.resolve() == images_root
            or not out_path.resolve().is_relative_to(images_root)
            or out_path.resolve().parent != out_dir.resolve()
        ):
            raise ValueError(f"非法的上传目标路径：{kind}/{name}/{fname}")
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(data)
        rel = str(out_path.relative_to(vroot))
        rec = {
            "id": f"img_{uuid.uuid4().hex[:8]}",
            "filename": fname,
            "card_kind": kind,
            "card_name": name,
            "version": next_ver,
            "path": rel,
            "sha256": sha,
            "bytes": len(data),
            "created_at": _now(),
            "confirmed": False,
        }
        vlist.append({"version": next_ver, "path": rel, "sha256": sha, "filename": fname, "created_at": rec["created_at"], "confirmed": False, "id": rec["id"]})
        saved.append(rec)

    # 为每个绑定目标生成 Diff（旧资产保留，不自动覆盖）
    targets = []
    for rec in saved:
        kind = rec["card_kind"]
        nm = rec["card_name"]
        if kind == "style" or nm == "*":
            targets.append({"card_kind": "style", "card_name": "global"})
        else:
            targets.append({"card_kind": kind, "card_name": nm})
    # 去重
    uniq = {(t["card_kind"], t["card_name"]) for t in targets}
    for kind, nm in uniq:
        if kind == "style":
            old = list(cm.get("style_refs") or [])
        else:
            card = bible_mod.find_card(bible, "character" if kind == "character" else "scene", nm) if nm != "*" else None
            old = list(bible_mod.card_ref_images(card) if card else [])
        new_files = [
            {"path": r["path"], "version": r["version"], "filename": r["filename"], "sha256": r["sha256"], "id": r["id"]}
            for r in saved
            if (kind == "style" and (r["card_kind"] == "style" or r["card_name"] == "*"))
            or (r["card_kind"] == kind and (r["card_name"] == nm or r["card_name"] == "*"))
        ]
        if not new_files:
            continue
        diff_id = f"diff_{uuid.uuid4().hex[:8]}"
        diff = {
            "id": diff_id,
            "target_kind": kind,
            "target_name": nm,
            "old_ref_images": old,
            "new_files": new_files,
            "proposed_ref_images": old + [x["path"] for x in new_files],
            "change_count": len(new_files),
            "created_at": _now(),
            "confirmed": False,
            "note": "旧资产不覆盖；确认后才追加到角色/场景卡的参考图版本列表。",
        }
        cm.setdefault("pending_image_diffs", {})[diff_id] = diff
        diffs.append(diff)
    cm.setdefault("image_assets", []).extend(saved)
    cm["updated_at"] = _now()
    proj["card_mode"] = cm
    save_project(store_root, proj)
    return {"ok": True, "saved": saved, "diffs": diffs, "pending_image_diffs": cm["pending_image_diffs"]}


def confirm_image_diff(store_root: Path, novel_id: str, diff_id: str, *, accepted: bool = True, store=None) -> dict:
    """Diff 确认：accepted=True 追加新图到卡（不覆盖旧图）；False 仅标记丢弃。"""
    from app.video.project import load_project, save_project

    proj = load_project(store_root, novel_id)
    cm = ensure_card_mode(proj)
    diffs = cm.get("pending_image_diffs") or {}
    diff = diffs.get(str(diff_id))
    if not diff:
        raise ValueError("找不到图片 Diff（可能已处理）")
    if diff.get("confirmed"):
        return {"ok": True, "diff": diff, "already": True}
    diff["confirmed"] = True
    diff["accepted"] = bool(accepted)
    diff["confirmed_at"] = _now()
    if accepted:
        novel = store.load_novel(novel_id) if store is not None else None
        bible = bible_mod.load_bible(novel or {}, proj)
        kind = diff.get("target_kind") or "character"
        nm = diff.get("target_name") or ""
        new_paths = [x["path"] for x in diff.get("new_files") or []]
        if kind == "style":
            cm["style_refs"] = list(dict.fromkeys(list(cm.get("style_refs") or []) + new_paths))
            sb = style_mod.style_from_project(proj, novel)
            sb["ref_images"] = list(cm["style_refs"])
            _sync_style_everywhere(proj, novel, sb)
        else:
            bkind = "character" if kind in {"character", "character_stage"} else "scene"
            if nm == "*":
                # 应用到所有同类型卡
                for card in bible.get(bkind + "s") or []:
                    cname = card.get("name") or ""
                    old_refs = bible_mod.card_ref_images(card)
                    merged = list(dict.fromkeys(list(old_refs or []) + new_paths))
                    lock = card.setdefault("asset_lock", {})
                    lock["ref_images"] = merged
                    lock["locked"] = True
                    card["ref_images"] = merged
                    card["updated_at"] = _now()
                    vkey = f"{kind}:{cname}"
                    for v in (cm.get("image_versions") or {}).get(vkey, []):
                        v["confirmed"] = True
            else:
                card = bible_mod.find_card(bible, bkind, nm)
                if card is None:
                    # 允许首次创建卡
                    newc = {"name": nm, "ref_images": new_paths}
                    card = bible_mod.normalize_card(newc, kind=bkind)
                    bible.setdefault(bkind + "s", []).append(card)
                old_refs = bible_mod.card_ref_images(card)
                merged = list(dict.fromkeys(list(old_refs or []) + new_paths))
                lock = card.setdefault("asset_lock", {})
                lock["ref_images"] = merged
                lock["locked"] = True
                card["ref_images"] = merged
                card["updated_at"] = _now()
                for v in (cm.get("image_versions") or {}).get(f"{kind}:{nm}", []):
                    if v.get("path") in new_paths:
                        v["confirmed"] = True
            bible = bible_mod.normalize_story_bible(bible)
            proj["story_bible"] = bible
            _sync_bible_to_locks(proj, bible)
            if novel is not None:
                novel["story_bible"] = copy.deepcopy(bible)
                # 同步 short_drama 阶段卡 ref_images
                sd = novel.get("short_drama") or proj.get("short_drama") or {}
                for st in sd.get("stage_cards") or []:
                    if st.get("name") == nm:
                        st["ref_images"] = list(card.get("ref_images") or [])
                novel["short_drama"] = copy.deepcopy(sd)
                proj["short_drama"] = sd
                store.save_novel(novel)
    cm["pending_image_diffs"][str(diff_id)] = diff
    proj["card_mode"] = cm
    save_project(store_root, proj)
    return {"ok": True, "diff": diff}


# ───────────────────────── 从对话创建导入项目 ─────────────────────────


def create_imported_drama(store_root: Path, *, files: list[dict], params: dict | None = None, store=None, chat_id: str = "") -> dict:
    """从「对话开书」上传文档直接建立 short_drama 项目 + 卡片（不批量生成）。"""
    from app.video.project import ensure_project

    p = dict(params or {})
    # 先用文件名/内容猜标题，创建 novel
    title = str(p.get("title") or "").strip()
    if not title and files:
        fname = str(files[0].get("filename") or "")
        title = re.sub(r"\.(txt|md|docx|pdf|json)$", "", Path(fname).stem, flags=re.I)
    # 尝试从首个文件内容取《...》
    try:
        b64 = str(files[0].get("content_base64") or "")
        if b64:
            data = base64.b64decode(b64)
            info = doc_import.extract_text(str(files[0].get("filename") or "upload.txt"), data)
            m = re.search(r"《([^》]{1,40})》", info.get("text") or "")
            if m:
                title = m.group(1).strip()
    except Exception:
        pass
    title = title or "未命名短剧"
    novel = store.create_novel(
        {
            "title": title,
            "topic": str(p.get("logline") or "剧本导入 · 待确认卡片"),
            "genre": str(p.get("genre") or "年代写实生活流"),
            "style": "年代写实生活流，按项目级风格卡继承",
            "format": "short_drama",
            "chat_id": chat_id,
        }
    )
    nid = novel["id"]
    ensure_project(store_root, nid, title=title)
    # 补设置 novel meta 短剧参数
    novel = store.load_novel(nid)
    meta = dict(novel.get("meta") or {})
    meta.update(
        {
            "format": "short_drama",
            "project_type": "short_drama",
            "episode_count": int(p.get("episode_count") or 4),
            "episode_sec": int(p.get("episode_sec") or 300),
            "aspect": str(p.get("aspect") or "16:9"),
        }
    )
    novel["meta"] = meta
    novel["project_type"] = "short_drama"
    store.save_novel(novel)
    res = import_documents(store_root, nid, files=files, params={**p, "title": title}, store=store)
    payload = cards_payload(res["project"], store.load_novel(nid))
    payload["novel_id"] = nid
    payload["novel"] = {"id": nid, "title": title, "format": "short_drama", "project_type": "short_drama"}
    return payload

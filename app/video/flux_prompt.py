"""Flux 生图 Prompt：禁止空壳词缀；默认中文（主体/动作/环境）。"""

from __future__ import annotations

import re
from typing import Any

# 仅有这些、或缺主体画面时视为空壳
_SHELL_TOKENS = {
    "high detail",
    "consistent character identity",
    "flux still frame",
    "still frame for flux",
    "flux still",
    "cinematic shot",
    "cinematic close-up",
    "cinematic closeup",
    "closed mouth",
    "lips sealed",
    "eyes open",
    "neutral expression",
    "mouth detail",
    "eye detail",
    "high quality",
    "masterpiece",
    "best quality",
    "8k",
    "ultra detailed",
    "自然光",
    "电影感",
    "闭嘴首帧",
    "稳定姿势",
}


def _norm_list(v: Any) -> list[str]:
    if isinstance(v, str):
        parts = re.split(r"[,，、/\s]+", v)
        return [p.strip() for p in parts if p.strip()]
    if isinstance(v, (list, tuple)):
        out: list[str] = []
        for x in v:
            if isinstance(x, dict):
                n = str(x.get("name") or x.get("id") or "").strip()
                if n:
                    out.append(n)
            else:
                s = str(x or "").strip()
                if s:
                    out.append(s)
        return out
    return []


def is_shell_flux_prompt(text: str | None) -> bool:
    """空 / 过短 / 只剩通用词缀 → 空壳，须重拼。"""
    raw = str(text or "").strip()
    if not raw:
        return True
    parts = [p.strip().lower() for p in re.split(r"[,;|/，、]+", raw) if p.strip()]
    if not parts:
        return True
    substance = [p for p in parts if p not in _SHELL_TOKENS and not re.fullmatch(r"cinematic\s+\w[\w\s-]*", p)]
    joined = " ".join(substance).strip()
    if not joined:
        return True
    if len(joined) < 12 and not re.search(r"[\u4e00-\u9fff]", joined):
        if re.fullmatch(r"(extreme\s+)?(close-?up|medium|full|wide)\s*(shot)?", joined):
            return True
    return False


def _framing_zh(framing: str) -> str:
    fr = str(framing or "").strip()
    if not fr:
        return "中景"
    # 已有中文景别直接用
    for zh in ("大特写", "特写", "近景", "中近景", "中景", "中全景", "全景", "远景", "大远景"):
        if zh in fr:
            return zh
    return fr


def _cast_looks_zh(names: list[str], locks: dict | None) -> list[str]:
    chars = (locks or {}).get("characters") or []
    by_name = {
        str(c.get("name") or "").strip(): c
        for c in chars
        if isinstance(c, dict) and c.get("name")
    }
    bits: list[str] = []
    for n in names[:4]:
        ch = by_name.get(n) or {}
        look = str(
            ch.get("look")
            or ch.get("appearance")
            or ch.get("identity")
            or ch.get("visual")
            or ""
        ).strip()
        if look:
            bits.append(f"{n}（{look[:80]}）")
        else:
            bits.append(n)
    return bits


def build_flux_prompt(
    clip: dict | None,
    *,
    scene: dict | None = None,
    style_label: str = "",
    style_suffix: str = "",
    locks: dict | None = None,
    force: bool = False,
) -> str:
    """默认中文：主体 / 动作 / 环境（+景别·情绪·闭嘴首帧）。"""
    cl = dict(clip or {})
    sc = dict(scene or {})
    existing = str(cl.get("flux_prompt") or "").strip()
    if existing and not force and not is_shell_flux_prompt(existing):
        return existing

    visual = str(cl.get("visual") or cl.get("action") or cl.get("prompt") or "").strip()
    framing = str(cl.get("framing") or "").strip()
    emotion = str(cl.get("emotion") or "").strip()
    dialogue = str(cl.get("dialogue") or "").strip()
    location = str(cl.get("location") or sc.get("location") or sc.get("title") or "").strip()
    cast = _norm_list(cl.get("cast") or sc.get("cast") or [])

    blob = f"{framing} {visual} {emotion}"
    closeup = bool(
        cl.get("is_closeup")
        or cl.get("mouth_closeup")
        or re.search(r"特写|大特写|close.?up|\bCU\b|近景脸|嘴|眼", blob, re.I)
    )

    bits: list[str] = []
    bits.append(_framing_zh(framing))

    look_bits = _cast_looks_zh(cast, locks)
    if look_bits:
        bits.append("主体：" + "、".join(look_bits))
    elif cast:
        bits.append("主体：" + "、".join(cast[:4]))

    if visual:
        bits.append("动作：" + visual)
    elif dialogue:
        bits.append(f"动作：角色反应，潜台词「{dialogue[:60]}」")
    else:
        bits.append("动作：主体清晰可读，空间关系明确")

    if location:
        bits.append("环境：" + location)
    if emotion:
        bits.append("情绪：" + emotion)

    if not re.search(r"光|影|灯|夜|雨|晨|昏|neon|light|shadow", blob, re.I):
        bits.append("自然光影")

    if closeup:
        bits.append("中性表情，闭嘴睁眼，首帧静帧")
    else:
        bits.append("闭嘴首帧，姿势稳定")

    if style_label:
        bits.append(str(style_label).strip())
    suf = str(style_suffix or "").strip()
    if suf and suf not in "，".join(bits):
        bits.append(suf)

    out = "，".join(b for b in bits if b)
    if is_shell_flux_prompt(out):
        out = (
            f"{_framing_zh(framing)}，"
            f"主体：{('、'.join(cast[:2]) if cast else '角色')}，"
            f"动作：{visual or '清晰主体与空间关系'}，"
            f"环境：{location or '故事场景'}，闭嘴首帧"
        )
    return out


_FRAMING_EN = {
    "大特写": "extreme close-up",
    "特写": "close-up",
    "近景": "close medium shot",
    "中近景": "medium close-up",
    "中景": "medium shot",
    "中全景": "medium wide shot",
    "全景": "full shot",
    "远景": "wide shot",
    "大远景": "extreme wide shot",
}

_SCENE_ACTION_EN = (
    ("推开", "pushes open"),
    ("走进", "walks into"),
    ("走出", "walks out of"),
    ("坐在办公室的窗边", "sitting by the office window"),
    ("坐在窗边", "sitting by the window"),
    ("凝视着外面的天空", "gazing at the sky outside"),
    ("凝视", "gazing intently"),
    ("无奈与挣扎", "helpless inner struggle"),
    ("裁员", "company layoff crisis"),
    ("坐下", "sits down"),
    ("站起", "stands up"),
    ("回头", "turns head"),
    ("点头", "nods"),
    ("摇头", "shakes head"),
    ("微笑", "smiles lightly"),
    ("皱眉", "frowns"),
    ("黑框眼镜", "black-framed glasses"),
    ("眼镜", "glasses"),
    ("商务休闲装", "smart casual business attire"),
    ("灰色毛衣", "grey sweater"),
    ("深色西裤", "dark dress pants"),
    ("深色外套", "dark jacket"),
    ("夹克", "jacket"),
    # Longer phrases first so prefix hits (办公 ⊂ 办公室) do not swallow specificity
    ("办公空间", "modern office interior"),
    ("办公室", "modern office interior"),
    ("写字楼", "office tower interior"),
    ("会议室", "conference meeting room"),
    ("笔记本电脑", "laptop computer on desk"),
    ("城市夜景", "city night skyline outside window"),
    ("灯光柔和", "soft warm interior lighting"),
    ("工位", "office cubicle desk area"),
    ("夜景", "night city view"),
    ("窗外", "outside the window"),
    ("窗边", "by the window"),
    ("桌上", "on the desk"),
    ("电脑", "computer"),
    ("文件", "documents and papers on desk"),
    ("办公", "office"),
    ("面试", "interview"),
    ("玻璃门", "glass door"),
    ("公司", "company office"),
    ("房间", "room"),
    ("走廊", "hallway"),
    ("柔和", "soft lighting"),
    ("紧张", "tense atmosphere"),
    ("希望", "hopeful mood"),
    ("庭院", "courtyard"),
    ("天井", "courtyard"),
    ("古建", "traditional architecture"),
    ("自然光", "natural lighting"),
    ("电影感", "cinematic look"),
    ("闭嘴", "closed mouth"),
    ("睁眼", "eyes open"),
    ("中性", "neutral expression"),
    ("姿势稳定", "stable pose"),
    ("首帧静帧", "still first frame"),
    ("闭嘴首帧", "closed mouth first frame"),
)

_PLACEHOLDER_LOCS = {
    "主场景",
    "场景",
    "室内",
    "室外",
    "故事场景",
    "story scene",
    "scene",
    "location",
    "set",
    "main set",
    "main scene",
}


def is_placeholder_location(name: str | None) -> bool:
    raw = str(name or "").strip().lower()
    if not raw:
        return True
    if raw in {x.lower() for x in _PLACEHOLDER_LOCS}:
        return True
    return raw in {"主场景", "场景"}


def location_prompt_to_english(text: str, *, location_name: str = "") -> str:
    """BG/ densify location description → English-first Flux prompt (never leave ZH-only)."""
    name = str(location_name or "").strip()
    raw = str(text or "").strip()
    name_en = chinese_visual_to_english(name) if name else ""
    body_en = chinese_visual_to_english(raw) if raw else ""
    # Name itself often carries the place type (办公室主场景)
    bits: list[str] = []
    for piece in (name_en, body_en):
        for part in [p.strip() for p in (piece or "").split(",") if p.strip()]:
            if part.lower() not in {b.lower() for b in bits}:
                bits.append(part)
    # Heuristic boosts when Chinese name/desc implies modern office
    blob = f"{name} {raw}"
    office_like = any(k in blob for k in ("办公", "写字楼", "工位", "会议室", "office"))
    if office_like:
        # Front-load modern office tokens (Flux weighs early prompt heavily)
        front = [
            "photoreal modern glass office tower interior at night",
            "contemporary western corporate conference room",
            "recessed LED ceiling lights only, no hanging lanterns",
            "open-plan office with floor-to-ceiling glass curtain wall",
            "desk with laptop and documents",
            "city night skyline of modern skyscrapers through large windows",
            "soft interior lighting",
        ]
        bits = [x for x in front if x.lower() not in {b.lower() for b in bits}] + bits
    if any(k in blob for k in ("夜", "夜景", "night")):
        if "night" not in " ".join(bits).lower():
            bits.append("nighttime interior")
    # Ban courtyard / heritage bleed when office is intended (incl. window view)
    if office_like:
        bits.append(
            "outside windows only modern glass skyscrapers and night city skyline, "
            "NOT traditional Chinese courtyard, NOT siheyuan, NOT tiled eaves, "
            "NOT red lanterns, NOT heritage roof, NOT ancient architecture, NOT temple garden"
        )
    if not bits:
        bits = [name_en or name or "cinematic empty location establishing plate"]
    return ", ".join(bits)


def _framing_en(framing: str) -> str:
    fr = str(framing or "").strip()
    for zh, en in _FRAMING_EN.items():
        if zh in fr:
            return en
    if re.fullmatch(r"[A-Za-z0-9 \-]+", fr):
        return fr or "medium shot"
    return "medium shot"


def chinese_visual_to_english(text: str) -> str:
    """中文画面描述 → 英文视觉短语（规则映射；保留已有英文）。"""
    t = str(text or "").strip()
    if not t:
        return ""
    if not re.search(r"[\u4e00-\u9fff]", t):
        return t
    bits: list[str] = []
    for zh, en in _SCENE_ACTION_EN:
        if zh in t and en not in bits:
            bits.append(en)
    # 抽中文景别
    for zh, en in _FRAMING_EN.items():
        if zh in t and en not in bits:
            bits.append(en)
    ascii_bits = re.findall(r"[A-Za-z][A-Za-z0-9 \-']{1,48}", t)
    for a in ascii_bits:
        a = a.strip()
        if a and a.lower() not in {b.lower() for b in bits}:
            bits.append(a)
    return ", ".join(bits) if bits else "cinematic still, clear subject, readable action"


_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_STRUCT_ZH_KEYS = (
    ("主体", "subject"),
    ("动作", "action"),
    ("环境", "environment"),
    ("情绪", "mood"),
    ("景别", "framing"),
    ("台词", "dialogue cue"),
    ("角色", "character"),
    ("场景", "location"),
)


def contains_cjk(text: str | None) -> bool:
    return bool(_CJK_RE.search(str(text or "")))


def _ascii_face_token(name: str, face_id: str = "") -> str:
    token = str(face_id or "").strip()
    ascii_tok = "".join(c for c in token if c.isascii() and (c.isalnum() or c in "_-"))
    if ascii_tok.startswith("face_") and len(ascii_tok) > 6:
        return ascii_tok
    ascii_name = "".join(c for c in str(name or "") if c.isascii() and c.isalnum())[:16]
    if ascii_name:
        return f"face_{ascii_name}"
    return f"face_{abs(hash(str(name or 'cast'))) % 10_000_000}"


def cast_visual_en(name: str, locks: dict | None = None, *, episode_index: int = 1) -> str:
    """角色名 → 纯英文视觉特征（禁止把「李明」当 prompt token）。"""
    from app.video.novel_cast import (
        apply_body_lock_fields,
        _face_mark_to_en,
        _hair_to_en,
        _race_to_en,
        _wardrobe_to_en,
        _zh_traits_to_en,
        height_cm_of,
        wardrobe_for_episode,
    )

    raw_name = str(name or "").strip()
    chars = {
        str(c.get("name") or "").strip(): c
        for c in ((locks or {}).get("characters") or [])
        if isinstance(c, dict) and c.get("name")
    }
    ch = chars.get(raw_name) or {}
    if not ch:
        for n, c in chars.items():
            if raw_name and (raw_name in n or n in raw_name):
                ch = c
                break
    ch_body = apply_body_lock_fields(dict(ch)) if ch else {}
    gender = (
        "woman"
        if ch_body.get("gender") == "女"
        else ("man" if ch_body.get("gender") == "男" else "young adult")
    )
    age = ch_body.get("age")
    try:
        age_i = int(age) if age not in (None, "") else None
    except (TypeError, ValueError):
        age_i = None
    hair = _hair_to_en(str(ch_body.get("hair") or "")) or ""
    face_mark = _face_mark_to_en(str(ch_body.get("face_mark") or ""))
    race = _race_to_en(ch_body) if ch_body else "East Asian Chinese features"
    look = _zh_traits_to_en(
        str(
            ch_body.get("appearance")
            or ch_body.get("identity")
            or ch_body.get("look")
            or ""
        )
    )
    height_cm = height_cm_of(ch_body) if ch_body else None
    ward = wardrobe_for_episode(ch_body, episode_index=episode_index) if ch_body else ""
    ward_en = _wardrobe_to_en(ward) if ward else ""
    glasses = ""
    blob = f"{ch_body.get('appearance') or ''} {ch_body.get('look') or ''} {look}"
    if any(k in blob for k in ("眼镜", "glasses", "spectacles")) or "黑框" in blob:
        glasses = "wearing black-framed glasses"
    piece = f"a young Chinese {gender}" if (race and "Chinese" in race) else f"a {gender}"
    if age_i:
        piece = f"a {age_i}-year-old Chinese {gender}" if "Chinese" in (race or "") else f"a {age_i}-year-old {gender}"
    bits = [piece]
    if race and "Chinese" not in piece:
        bits.append(race)
    if hair:
        bits.append(hair)
    if face_mark:
        bits.append(face_mark)
    if glasses:
        bits.append(glasses)
    if height_cm:
        bits.append(f"height {height_cm}cm")
    if ward_en:
        bits.append(f"wearing {ward_en}")
    elif look:
        bits.append(look)
    ascii_tok = _ascii_face_token(raw_name, str(ch_body.get("face_id") or ""))
    bits.append(f"[identity {ascii_tok}]")
    if ch_body.get("master_locked"):
        bits.append("match locked master face reference")
    return ", ".join(b for b in bits if b)


def ensure_pure_english_prompt(
    text: str | None,
    *,
    shot: dict | None = None,
    locks: dict | None = None,
) -> str:
    """Final gate before Flux/Comfy: pure English visual traits; never leave CJK / 人名 tokens."""
    raw = str(text or "").strip()
    sh = dict(shot or {})
    locks = locks or {}
    try:
        ep_i = int(sh.get("episode") or sh.get("ep") or 1)
    except (TypeError, ValueError):
        ep_i = 1

    # Map structured ZH keys first
    out = raw
    for zh, en in _STRUCT_ZH_KEYS:
        out = out.replace(f"{zh}：", f"{en}: ").replace(f"{zh}:", f"{en}: ")

    # Replace cast names with visual traits (longest first)
    cast_names = []
    for n in list(sh.get("cast") or []) + [
        str(c.get("name") or "") for c in (locks.get("characters") or []) if isinstance(c, dict)
    ]:
        n = str(n or "").strip()
        if n and n not in cast_names:
            cast_names.append(n)
    for name in sorted(cast_names, key=len, reverse=True):
        if name and name in out:
            out = out.replace(name, cast_visual_en(name, locks, episode_index=ep_i))

    # Replace location lock names
    loc_names = [
        str(l.get("name") or "").strip()
        for l in (locks.get("locations") or [])
        if isinstance(l, dict) and l.get("name")
    ]
    loc_shot = str(sh.get("location") or sh.get("bg_key") or "").strip()
    if loc_shot and loc_shot not in loc_names:
        loc_names.append(loc_shot)
    for name in sorted(loc_names, key=len, reverse=True):
        if name and name in out:
            out = out.replace(name, location_prompt_to_english(name, location_name=name).split(",")[0])

    # Lexicon pass for leftover CJK phrases
    if contains_cjk(out):
        out = chinese_visual_to_english(out) or out

    # Hard strip any remaining CJK codepoints
    if contains_cjk(out):
        out = _CJK_RE.sub(" ", out)
        out = re.sub(r"\s{2,}", " ", out)
        out = re.sub(r"\s+,", ",", out)
        out = re.sub(r",\s*,+", ", ", out).strip(" ,")

    if not out or len(out) < 12:
        framing = _framing_en(str(sh.get("framing") or ""))
        cast0 = (list(sh.get("cast") or []) or [""])[0]
        subj = cast_visual_en(cast0, locks, episode_index=ep_i) if cast0 else "a young adult"
        loc = location_prompt_to_english(
            str(sh.get("location") or ""), location_name=str(sh.get("location") or "")
        )
        if "office" in loc.lower():
            out = f"{framing} cinematic still, {subj}, sitting by the office window"
        else:
            out = f"{framing} cinematic still, {subj}"
        if loc:
            out = f"{out}, {loc.split(',')[0]}"
        out += ", closed mouth, eyes open, neutral expression"
    return out


def build_storyboard_english_prompt(
    shot: dict | None = None,
    *,
    locks: dict | None = None,
    style_id: str = "live",
    clip_id: str = "",
) -> str:
    """分镜/库卡重绘：英文视觉 Prompt（中文画面→英文）+ 锁定母版外貌。"""
    from app.video.prompt_expand import framing_bits, move_bits, _framing_label, _move_key
    from app.video.render_spec import STYLE_PRESETS, normalize_style

    sh = dict(shot or {})
    framing_zh, framing_en = framing_bits(_framing_label(sh))
    _, move_en = move_bits(_move_key(sh))
    visual_raw = str(
        sh.get("flux_prompt") or sh.get("visual") or sh.get("prompt") or sh.get("action") or ""
    ).strip()
    # Strip ZH structure keys then translate; never keep cast/location names as tokens
    visual_work = visual_raw
    for zh, en in _STRUCT_ZH_KEYS:
        visual_work = visual_work.replace(f"{zh}：", f"{en}: ").replace(f"{zh}:", f"{en}: ")
    visual_en = chinese_visual_to_english(visual_work) if contains_cjk(visual_work) else visual_work
    loc = str(sh.get("location") or sh.get("bg_key") or "").strip()
    loc_en = location_prompt_to_english(loc, location_name=loc) if loc else ""
    # Prefer first clause as place bit (avoid dumping full BG ban list into cast prompt)
    loc_short = loc_en.split(",")[0].strip() if loc_en else ""
    emotion = str(sh.get("emotion") or "").strip()
    emotion_en = (
        chinese_visual_to_english(emotion)
        if contains_cjk(emotion)
        else (emotion if emotion and not contains_cjk(emotion) else "")
    )

    try:
        ep_i = int(sh.get("episode") or sh.get("ep") or 1)
    except (TypeError, ValueError):
        ep_i = 1
    cast_bits: list[str] = []
    for name in (sh.get("cast") or [])[:4]:
        cast_bits.append(cast_visual_en(str(name), locks, episode_index=ep_i))

    sid = normalize_style(style_id)
    style_en = (STYLE_PRESETS.get(sid) or STYLE_PRESETS["live"]).get("prompt") or ""

    bits = [
        f"{framing_en} cinematic still frame",
        f"camera: {move_en}",
        visual_en,
        f"location: {loc_short}" if loc_short else "",
        f"mood: {emotion_en}" if emotion_en else "",
        ("cast: " + " / ".join(cast_bits)) if cast_bits else "",
        "closed mouth, eyes open, neutral expression, single decisive moment, no motion blur",
        f"shot id {clip_id}" if clip_id else "",
        style_en,
        "do not render Chinese text or watermarks",
    ]
    joined = ", ".join(b for b in bits if b)
    return ensure_pure_english_prompt(joined, shot=sh, locks=locks)



_PLACEHOLDER_CAST = re.compile(
    r"^(主角|配角|路人|角色|人物|男主|女主|主唱)[A-Za-z0-9０-９]*$|^(character|person|extra|npc)\s*[A-Za-z0-9]*$",
    re.I,
)


def _lock_char_names(locks: dict | None) -> list[str]:
    out: list[str] = []
    for c in (locks or {}).get("characters") or []:
        n = str((c or {}).get("name") or "").strip()
        if n and n not in out:
            out.append(n)
    return out


def _lock_loc_names(locks: dict | None) -> list[str]:
    out: list[str] = []
    for loc in (locks or {}).get("locations") or []:
        n = str((loc or {}).get("name") or "").strip()
        if n and n not in out:
            out.append(n)
    return out


def _is_placeholder_cast(name: str) -> bool:
    n = str(name or "").strip()
    if not n:
        return True
    if n in {"主角", "角色", "人物", "配角", "路人", "男主", "女主"}:
        return True
    return bool(_PLACEHOLDER_CAST.match(n))


def map_cast_name_to_lock(name: str, lock_names: list[str], *, slot: int = 0) -> str:
    """把「主角A」等占位名落到定妆清单真名；已是清单名则保留。"""
    raw = str(name or "").strip()
    # 占位名永不视为「已入库真名」
    names = [n for n in (lock_names or []) if n and not _is_placeholder_cast(n)]
    if not names:
        return "" if _is_placeholder_cast(raw) else raw
    if raw in names:
        return raw
    for n in names:
        if raw and (raw in n or n in raw):
            return n
    if _is_placeholder_cast(raw):
        if re.match(r"^(路人|配角|extra|npc)", raw, re.I):
            return names[-1] if len(names) > 1 else names[0]
        idx = max(0, int(slot))
        return names[min(idx, len(names) - 1)]
    return names[min(max(0, slot), len(names) - 1)]


def map_location_to_lock(name: str, loc_names: list[str]) -> str:
    """Map densify/slice location → lock name. Prefer specific locks; never keep vague 主场景 when better exists."""
    raw = str(name or "").strip()
    names = [n for n in (loc_names or []) if n]
    if not names:
        return raw or "主场景"
    specific = [n for n in names if not is_placeholder_location(n)]
    pool = specific or names

    def _score(cand: str, query: str) -> int:
        if not query:
            return 0
        if cand == query:
            return 1000 + len(cand)
        if query in cand:
            return 500 + len(query)
        if cand in query:
            return 400 + len(cand)
        # token overlap (办公 ⊂ 办公室主场景)
        score = 0
        for i in range(len(query), 1, -1):
            if query[:i] in cand or query[-i:] in cand:
                score = max(score, i * 10)
                break
        return score

    # Exact non-placeholder hit
    if raw in names and not is_placeholder_location(raw):
        return raw
    # Best fuzzy among specific locks
    if raw and not is_placeholder_location(raw):
        ranked = sorted(pool, key=lambda n: _score(n, raw), reverse=True)
        if ranked and _score(ranked[0], raw) > 0:
            return ranked[0]
        # keep densify's concrete name even if not yet in locks
        return raw
    # Placeholder / empty → first specific lock, else first name
    return pool[0]


def prune_placeholder_location_locks(locks: dict | None) -> dict:
    """Drop vague 主场景 locks when at least one specific location exists (avoid dual conflicting BGs)."""
    out = dict(locks or {})
    locs = [dict(l) for l in (out.get("locations") or []) if isinstance(l, dict)]
    specific = [l for l in locs if not is_placeholder_location(l.get("name"))]
    if specific:
        out["locations"] = specific
    else:
        out["locations"] = locs
    return out


def preferred_location_bg_rel(locks: dict | None, location: str = "") -> str:
    """Best locks/bgs/*.png for a location name (after placeholder collapse)."""
    locs = (locks or {}).get("locations") or []
    names = [str(l.get("name") or "").strip() for l in locs if isinstance(l, dict)]
    target = map_location_to_lock(location, names)
    for loc in locs:
        if not isinstance(loc, dict):
            continue
        if str(loc.get("name") or "").strip() != target:
            continue
        refs = [r for r in (loc.get("ref_images") or []) if isinstance(r, str) and r.strip()]
        if refs:
            return refs[0].strip()
        key = str(loc.get("bg_key") or target).strip()
        if key:
            return f"locks/bgs/{key}.png"
    if target:
        return f"locks/bgs/{target}.png"
    return ""


def ground_episode_cast_to_locks(episode: dict, locks: dict | None = None) -> dict:
    """分片后：场/片 cast·location 强制落到 locks 真名，供定妆下拉与对镜。"""
    from app.video.crew import normalize_bg_key

    ep = dict(episode or {})
    locks = prune_placeholder_location_locks(locks)
    char_names = _lock_char_names(locks)
    loc_names = _lock_loc_names(locks)
    scenes_out = []
    for sc in ep.get("scenes") or []:
        sc2 = dict(sc)
        sc_cast = _norm_list(sc2.get("cast") or [])
        mapped_sc = []
        for i, n in enumerate(sc_cast or ([char_names[0]] if char_names else [])):
            mapped_sc.append(map_cast_name_to_lock(n, char_names, slot=i))
        seen: set[str] = set()
        sc_cast2: list[str] = []
        for n in mapped_sc:
            if n and n not in seen:
                seen.add(n)
                sc_cast2.append(n)
        if sc_cast2:
            sc2["cast"] = sc_cast2
        sc_loc = str(sc2.get("location") or "").strip()
        sc2["location"] = map_location_to_lock(sc_loc, loc_names)
        sc2["bg_key"] = normalize_bg_key(sc2["location"])
        bg_rel = preferred_location_bg_rel(locks, sc2["location"])
        if bg_rel:
            sc2["bg_image"] = bg_rel
        clips_out = []
        for cl in sc2.get("clips") or []:
            cl2 = dict(cl)
            cl_cast = _norm_list(cl2.get("cast") or []) or list(sc_cast2)
            mapped = [
                map_cast_name_to_lock(n, char_names, slot=i) for i, n in enumerate(cl_cast or [])
            ]
            if not mapped and char_names:
                mapped = [char_names[0]]
            seen_c: set[str] = set()
            cl_cast2: list[str] = []
            for n in mapped:
                if n and n not in seen_c:
                    seen_c.add(n)
                    cl_cast2.append(n)
            cl2["cast"] = cl_cast2
            cl_loc = str(cl2.get("location") or "").strip() or sc2.get("location") or ""
            cl2["location"] = map_location_to_lock(str(cl_loc), loc_names)
            cl2["bg_key"] = normalize_bg_key(cl2["location"])
            bg_c = preferred_location_bg_rel(locks, cl2["location"])
            if bg_c:
                cl2["bg_image"] = bg_c
            clips_out.append(cl2)
        sc2["clips"] = clips_out
        scenes_out.append(sc2)
    ep["scenes"] = scenes_out
    # flat production clips
    if ep.get("clips") and isinstance(ep.get("clips"), list):
        flat = []
        for cl in ep.get("clips") or []:
            if not isinstance(cl, dict):
                continue
            cl2 = dict(cl)
            cl2["location"] = map_location_to_lock(str(cl2.get("location") or ""), loc_names)
            cl2["bg_key"] = normalize_bg_key(cl2["location"])
            bg_c = preferred_location_bg_rel(locks, cl2["location"])
            if bg_c:
                cl2["bg_image"] = bg_c
            flat.append(cl2)
        ep["clips"] = flat
    return ep


def fill_episode_flux_prompts(
    episode: dict,
    *,
    locks: dict | None = None,
    style_label: str = "",
    style_suffix: str = "",
    refill_shells: bool = True,
) -> dict:
    """为本集各片补全 / 重写空壳 flux_prompt；分片时自动绑角色/场景。"""
    ep = ground_episode_cast_to_locks(dict(episode), locks)
    scenes_out = []
    for sc in ep.get("scenes") or []:
        sc2 = dict(sc)
        sc_cast = _norm_list(sc2.get("cast") or [])
        sc_loc = str(sc2.get("location") or sc2.get("title") or "").strip()
        clips_out = []
        for cl in sc2.get("clips") or []:
            cl2 = dict(cl)
            # 分片自动绑：缺则从场次继承，可手改后保存覆盖
            if not _norm_list(cl2.get("cast")) and sc_cast:
                cl2["cast"] = list(sc_cast)
            if not str(cl2.get("location") or "").strip() and sc_loc:
                cl2["location"] = sc_loc
            # 占位名 → locks 真名（主角A→李明 等）
            grounded = ground_episode_cast_to_locks(
                {"scenes": [{"cast": cl2.get("cast"), "location": cl2.get("location"), "clips": [cl2]}]},
                locks,
            )
            cl2 = grounded["scenes"][0]["clips"][0]
            sc2["cast"] = grounded["scenes"][0].get("cast") or sc2.get("cast")
            sc2["location"] = grounded["scenes"][0].get("location") or sc2.get("location")
            cur = str(cl2.get("flux_prompt") or "").strip()
            need = (not cur) or (refill_shells and is_shell_flux_prompt(cur))
            if need:
                fp = build_flux_prompt(
                    cl2,
                    scene=sc2,
                    style_label=style_label,
                    style_suffix=style_suffix,
                    locks=locks,
                    force=True,
                )
                cl2["flux_prompt"] = fp
                old_p = str(cl2.get("prompt") or "").strip()
                if (not old_p) or is_shell_flux_prompt(old_p):
                    cl2["prompt"] = fp
            clips_out.append(cl2)
        sc2["clips"] = clips_out
        scenes_out.append(sc2)
    ep["scenes"] = scenes_out
    return ep

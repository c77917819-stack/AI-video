"""Confirmed render choices: episode count, video kind, aspect/resolution, visual style."""

from __future__ import annotations

from typing import Any

# --- 立绘版型（确认闸 · 小云雀对齐）---
PORTRAIT_MODES: dict[str, dict[str, str]] = {
    "full_body": {
        "label": "人物立绘",
        "hint": "全身站立正视，头到脚角色设计稿",
        "prompt": (
            "full-body standing character design sheet, head to feet visible, "
            "front view, clean silhouette, identity reference, plain backdrop"
        ),
    },
    "basic": {
        "label": "基础角色版",
        "hint": "头肩定妆，正面平光（默认）",
        "prompt": (
            "front facing head-and-shoulders portrait, closed mouth, lips sealed, "
            "neutral expression, eyes open looking at camera, "
            "simple solid grey background, flat even studio lighting, identity reference sheet"
        ),
    },
    "face_body_split": {
        "label": "脸身分离",
        "hint": "头肩特写 + 无头三视图分栏",
        "prompt": (
            "character reference split sheet: left panel head-and-shoulders face closeup, "
            "right panel headless full-body three-view turnaround without head, "
            "identity-locked wardrobe and proportions, plain backdrop"
        ),
    },
}


def normalize_portrait_mode(mode: str | None = None) -> str:
    m = (mode or "basic").strip().lower()
    aliases = {
        "立绘": "full_body",
        "人物立绘": "full_body",
        "全身": "full_body",
        "基础": "basic",
        "基础角色版": "basic",
        "脸身分离": "face_body_split",
        "face_body": "face_body_split",
        "split": "face_body_split",
    }
    m = aliases.get(m, m)
    return m if m in PORTRAIT_MODES else "basic"


def portrait_prompt_bit(mode: str | None = None) -> str:
    return PORTRAIT_MODES[normalize_portrait_mode(mode)]["prompt"]


# --- aspect / resolution ---
ASPECT_PRESETS: dict[str, dict[str, Any]] = {
    "16:9": {"label": "横屏 16:9", "sizes": {"720p": (1280, 720), "1080p": (1920, 1080)}},
    "9:16": {"label": "竖屏 9:16", "sizes": {"720p": (720, 1280), "1080p": (1080, 1920)}},
    "1:1": {"label": "方形 1:1", "sizes": {"720p": (720, 720), "1080p": (1080, 1080)}},
    "4:3": {"label": "传统 4:3", "sizes": {"720p": (960, 720), "1080p": (1440, 1080)}},
}

# --- visual style (真人 / 3D / 动漫 …) ---
STYLE_PRESETS: dict[str, dict[str, str]] = {
    "live": {
        "label": "真人",
        "prompt": "photorealistic live-action cinema still, natural skin, real human, shallow depth of field, film grain",
        "negative": "anime, cartoon, 3d render, cgi, illustration, plastic skin",
    },
    "3d": {
        "label": "3D",
        "prompt": "high-end 3D CGI cinematic still, octane render, subsurface scattering, detailed materials",
        "negative": "photoreal live-action, flat 2d anime, sketch",
    },
    "anime": {
        "label": "二次元（全程 Flux）",
        "prompt": "anime illustration, clean lineart, vibrant cel shading, key visual, anime keyframe, 2D anime style",
        "negative": "photorealistic, live-action, real human skin, DSLR photo, 3d render, western comic",
    },
    "anime_90s": {
        "label": "90年代成熟二次元",
        "prompt": (
            "1990s mature Japanese anime aesthetic, late-90s cel animation, "
            "hand-painted backgrounds, soft filmic contrast, subtle film grain, "
            "nostalgic TV anime key visual, detailed adult character design, "
            "classic 1990s anime coloring, pure 2D anime illustration, "
            "not photoreal, not live-action, not real human photo, not modern moe, not chibi, not webgen"
        ),
        "negative": (
            "photoreal, photorealistic, live-action, real human skin, real photo, "
            "DSLR, photographic, 8k photo, cinema still photo, 3d render, "
            "modern 2020s anime, moe pastel, chibi, webtoon flat color, western comic, plastic cgi"
        ),
    },
    "comic": {
        "label": "漫画",
        "prompt": "graphic novel comic panel, bold ink, halftone, dynamic composition",
        "negative": "photorealistic, 3d cgi, soft anime pastel",
    },
    "ink": {
        "label": "水墨",
        "prompt": "Chinese ink wash painting cinematic still, expressive brush, mist atmosphere",
        "negative": "photorealistic photo, western comic, plastic 3d",
    },
}

# 定妆/BG/分镜/成片：走 Flux、禁 SDXL+IP 的风格族
FLUX_ANIME_STYLES = frozenset({"anime", "anime_90s", "comic", "ink"})


def is_flux_anime_style(style: str | None) -> bool:
    return normalize_style(style) in FLUX_ANIME_STYLES


_ANIME_90S_MUST = "1990s mature Japanese anime"
_PHOTOREAL_BAN = (
    "not photoreal, not photorealistic, not live-action, not real human photo, "
    "not DSLR, not photographic skin, pure 2D anime only"
)


_PHOTOREAL_TOKENS = (
    "photorealistic",
    "photoreal",
    "live-action cinema",
    "live-action",
    "real human",
    "natural skin",
    "DSLR",
    "film still",
    "cinema still photo",
)
_ANIME_TOKENS = (
    "1990s mature Japanese anime",
    "pure 2D anime",
    "pure 2d anime",
    "anime illustration",
    "cel shading",
    "cel animation",
    "anime keyframe",
    "anime background",
    "hand-painted anime",
    "not photoreal",
    "2D anime style",
    "2d anime style",
    "moe",
    "chibi",
)


def _ci_strip_phrases(text: str, phrases: tuple[str, ...] | list[str]) -> str:
    core = text or ""
    low = core.lower()
    for bad in phrases:
        b = (bad or "").strip()
        if not b:
            continue
        idx = low.find(b.lower())
        while idx >= 0:
            core = core[:idx] + core[idx + len(b) :]
            low = core.lower()
            idx = low.find(b.lower())
    return ", ".join(p.strip() for p in core.split(",") if p.strip())


def strip_style_conflicts(prompt: str, style: str | None) -> str:
    """Drop tokens that fight the purify-confirmed style."""
    sid = normalize_style(style)
    core = (prompt or "").strip()
    if is_flux_anime_style(sid):
        return _ci_strip_phrases(core, _PHOTOREAL_TOKENS)
    if sid == "live":
        return _ci_strip_phrases(core, _ANIME_TOKENS)
    if sid == "3d":
        return _ci_strip_phrases(core, _ANIME_TOKENS + ("photorealistic live-action", "DSLR"))
    return core


def enforce_project_style_prompt(
    prompt: str,
    style: str | None,
    *,
    aspect: str | None = None,
    negative: str = "",
    style_suffix: str = "",
    video_kind: str | None = None,
) -> tuple[str, str]:
    """Wrap any cast/frame prompt with purify-confirmed style + aspect."""
    sid = normalize_style(style)
    core = strip_style_conflicts(prompt, sid)
    out = compose_image_prompt(
        core,
        style=sid,
        aspect=aspect,
        video_kind=video_kind,
        style_suffix=style_suffix,
    )
    if sid == "anime_90s":
        out, neg_out = enforce_anime_90s_prompt(out, negative=negative)
        return out, neg_out
    if is_flux_anime_style(sid):
        pos, _ = style_prompt_bits(sid)
        if "anime" not in out.lower():
            out = f"{out}, {pos}"
        if "not photoreal" not in out.lower():
            out = f"{out}, {_PHOTOREAL_BAN}"
    neg_out = compose_negative(sid, negative)
    return out, neg_out


def enforce_anime_90s_prompt(prompt: str, *, negative: str = "") -> tuple[str, str]:
    """定妆/重绘硬钉 anime_90s 后缀，并禁 photoreal（Flux 无 negative 时靠正提示）。"""
    pos, neg = style_prompt_bits("anime_90s")
    core = strip_style_conflicts(prompt, "anime_90s")
    bits = [core]
    if _ANIME_90S_MUST.lower() not in core.lower():
        bits.append(pos)
    if "pure 2d anime" not in core.lower() and "not photoreal" not in core.lower():
        bits.append(_PHOTOREAL_BAN)
    out = ", ".join(b for b in bits if b)
    neg_out = compose_negative("anime_90s", ",".join(x for x in (negative, neg) if x))
    return out, neg_out


# 场景 BG 专用：不要角色设计词（定妆 suffix 会诱出人物），强制空镜无人
_ANIME_BG_STYLE = (
    "1990s mature Japanese anime aesthetic, late-90s cel animation, "
    "hand-painted anime background art, empty establishing shot, "
    "soft filmic contrast, subtle film grain, nostalgic TV anime background plate, "
    "pure 2D anime illustration, not photoreal, not live-action, not real human photo, "
    "not modern moe, not chibi, not webgen"
)
_ANIME_BG_PLATE = (
    "empty establishing anime background plate, no people, no characters, "
    "no faces, no crowd, unoccupied set, anime background art only"
)
_ANIME_BG_NEG = (
    "photoreal, photorealistic, live-action, real photo, DSLR, photographic, "
    "8k photo, cinema still photo, people, person, character, face, human, "
    "crowd, portrait, cast, figure, modern 2020s anime, moe pastel, chibi, 3d render"
)
_LIVE_BG_PLATE = (
    "empty establishing live-action set plate, no people, no characters, "
    "no faces, no crowd, unoccupied location, cinematic empty set photography"
)
_LIVE_BG_STYLE = (
    "photorealistic empty location plate, natural light, real architecture and props only, "
    "no cast, no extras, shallow depth of field optional, film grain"
)
_LIVE_BG_NEG = (
    "anime, cartoon, cel shading, illustration, comic, people, person, character, face, "
    "human, crowd, portrait, cast, figure, chibi, moe, "
    "traditional chinese courtyard, siheyuan, ancient temple garden, palace courtyard, "
    "tiled chinese roof, curved eaves, red lanterns, heritage pavilion, wooden lattice"
)
_CGI_BG_PLATE = (
    "empty establishing 3D environment plate, no people, no characters, "
    "no faces, unoccupied set, CGI background only"
)
_BG_CHAR_STRIP = (
    "detailed adult character design",
    "adult character design",
    "character design",
    "key visual",
    "portrait",
    "close-up face",
    "front facing",
    "closed mouth",
    "identity reference",
)


def enforce_scene_bg_prompt(
    prompt: str,
    style: str | None,
    *,
    location: str = "",
    negative: str = "",
    aspect: str | None = None,
) -> tuple[str, str]:
    """场景空镜：跟 purify 确认风格；剥角色词；始终无人。Location/desc → English-first for Flux."""
    from app.video.flux_prompt import location_prompt_to_english

    sid = normalize_style(style)
    loc = str(location or "").strip()
    # Prefer English location compose so ZH-only ref_prompt cannot drift (e.g. courtyard)
    en_core = location_prompt_to_english(str(prompt or ""), location_name=loc)
    core = strip_style_conflicts(en_core, sid)
    core = _ci_strip_phrases(core, _BG_CHAR_STRIP)
    low = core.lower()
    bits: list[str] = []
    loc_en = location_prompt_to_english(loc, location_name=loc) if loc else ""
    if loc_en and loc_en.lower() not in low:
        bits.append(loc_en)
    if sid == "live":
        if "no people" not in low and "no characters" not in low:
            bits.append(_LIVE_BG_PLATE)
        if core:
            bits.append(core)
        if "empty establishing" not in low:
            bits.append(_LIVE_BG_STYLE)
        out = ", ".join(b for b in bits if b)
        if aspect:
            out = f"{out}, {aspect_prompt_bit(aspect)}"
        neg_out = compose_negative(sid, ",".join(x for x in (negative, _LIVE_BG_NEG) if x))
        return out, neg_out
    if sid == "3d":
        if "no people" not in low and "no characters" not in low:
            bits.append(_CGI_BG_PLATE)
        if core:
            bits.append(core)
        pos, _ = style_prompt_bits("3d")
        bits.append(pos)
        out = ", ".join(b for b in bits if b)
        if aspect:
            out = f"{out}, {aspect_prompt_bit(aspect)}"
        neg_out = compose_negative(
            sid,
            ",".join(x for x in (negative, "people, person, character, face, anime, 2d") if x),
        )
        return out, neg_out
    # anime / anime_90s / comic / ink
    plate = _ANIME_BG_PLATE
    style_bit = _ANIME_BG_STYLE if sid == "anime_90s" else style_prompt_bits(sid)[0]
    if "no people" not in low and "no characters" not in low:
        bits.append(plate)
    if core:
        bits.append(core)
    must = _ANIME_90S_MUST if sid == "anime_90s" else "anime"
    if must.lower() not in low and "hand-painted anime background" not in low:
        bits.append(style_bit)
    elif "pure 2d anime" not in low and "not photoreal" not in low:
        bits.append(_PHOTOREAL_BAN)
    out = ", ".join(b for b in bits if b)
    if aspect:
        out = f"{out}, {aspect_prompt_bit(aspect)}"
    neg_out = compose_negative(
        sid, ",".join(x for x in (negative, _ANIME_BG_NEG) if x)
    )
    return out, neg_out


def enforce_anime_bg_prompt(
    prompt: str, *, location: str = "", negative: str = ""
) -> tuple[str, str]:
    """兼容旧调用：默认按 anime_90s 空镜（新代码请用 enforce_scene_bg_prompt）。"""
    return enforce_scene_bg_prompt(
        prompt, "anime_90s", location=location, negative=negative
    )


def project_aspect(proj: dict | None = None) -> str:
    """Single source: render.aspect → locks.style.aspect → project.aspect → 16:9。"""
    proj = proj or {}
    rend = proj.get("render") or {}
    locks = (proj.get("locks") or {}).get("style") or {}
    return normalize_aspect(
        rend.get("aspect") or locks.get("aspect") or proj.get("aspect") or "16:9"
    )


def sync_render_style_labels(proj: dict) -> dict:
    """Keep render/locks labels aligned with style_locked; do not rewrite the id."""
    sid = project_style_id(proj)
    label = STYLE_PRESETS[sid]["label"]
    pos, neg = style_prompt_bits(sid)
    render = dict(proj.get("render") or {})
    render["style"] = sid
    render["style_label"] = label
    proj["render"] = render
    if proj.get("style_locked"):
        proj["style_locked"] = sid
    locks = dict(proj.get("locks") or {})
    st = dict(locks.get("style") or {})
    st["visual_style"] = sid
    st["medium"] = label
    st["visual_style_label"] = label
    st.setdefault("style_suffix", pos)
    st.setdefault("negative_suffix", neg)
    st["forbid_sdxl"] = True
    st["cast_engine"] = "flux-anime" if is_flux_anime_style(sid) else "flux"
    st["image_engine"] = "flux"
    locks["style"] = st
    proj["locks"] = locks
    return proj

# --- what kind of video ---
VIDEO_KINDS: dict[str, dict[str, str]] = {
    "short_drama": {
        "label": "短剧场次",
        "hint": "按场次拍成连续短剧片",
        "prompt": "short drama cinematic scene",
    },
    "trailer": {
        "label": "预告片",
        "hint": "高光预告，节奏更快",
        "prompt": "trailer highlight mood",
    },
    "recap": {
        "label": "剧情速览",
        "hint": "旁白推进的章节速览",
        "prompt": "recap montage mood",
    },
    "highlight": {
        "label": "高光混剪",
        "hint": "冲突与反转高光拼贴",
        "prompt": "highlight reel mood",
    },
}


def normalize_aspect(aspect: str | None) -> str:
    a = (aspect or "16:9").strip()
    return a if a in ASPECT_PRESETS else "16:9"


def normalize_resolution(resolution: str | None) -> str:
    """成片锁定 1080p（AI_VIDEO_LOCK_RESOLUTION 默认 1080p；可显式传 720p 仅调试）。"""
    import os

    lock = (os.environ.get("AI_VIDEO_LOCK_RESOLUTION") or "1080p").strip().lower()
    if lock in {"1080p", "1080", "fhd"}:
        # 产品默认钉死 1080；显式 720p 仍允许传入覆盖（调试）
        if resolution is None or str(resolution).strip() == "":
            return "1080p"
    r = (resolution or "1080p").strip().lower()
    if r in {"1080", "fhd"}:
        r = "1080p"
    if r in {"720", "hd"}:
        r = "720p"
    return r if r in {"720p", "1080p"} else "1080p"


def normalize_style(style: str | None) -> str:
    raw = (style or "live").strip()
    aliases = {
        "真人": "live",
        "写实": "live",
        "三维": "3d",
        "动漫": "anime",
        "二次元": "anime",
        "2d": "anime",
        "nijigen": "anime",
        "anime90": "anime_90s",
        "anime_90": "anime_90s",
        "90s": "anime_90s",
        "90年代": "anime_90s",
        "90年代二次元": "anime_90s",
        "90年代成熟二次元": "anime_90s",
        "成熟二次元": "anime_90s",
        "漫画": "comic",
        "水墨": "ink",
    }
    if raw in aliases:
        return aliases[raw]
    s = aliases.get(raw.lower(), raw.lower())
    return s if s in STYLE_PRESETS else "live"


def normalize_video_kind(kind: str | None) -> str:
    k = (kind or "short_drama").strip().lower()
    aliases = {"短剧": "short_drama", "预告": "trailer", "速览": "recap", "高光": "highlight"}
    k = aliases.get(k, k)
    return k if k in VIDEO_KINDS else "short_drama"


def resolve_size(aspect: str | None = None, resolution: str | None = None) -> tuple[int, int]:
    a = normalize_aspect(aspect)
    r = normalize_resolution(resolution)
    sizes = ASPECT_PRESETS[a]["sizes"]
    return sizes.get(r) or sizes["1080p"]


def style_prompt_bits(style: str | None = None) -> tuple[str, str]:
    preset = STYLE_PRESETS[normalize_style(style)]
    return preset["prompt"], preset["negative"]


def aspect_prompt_bit(aspect: str | None = None) -> str:
    a = normalize_aspect(aspect)
    return {
        "16:9": "16:9 widescreen cinematic frame",
        "9:16": "9:16 vertical mobile frame",
        "1:1": "1:1 square frame",
        "4:3": "4:3 classic frame",
    }[a]


def project_style_id(proj: dict | None = None) -> str:
    """Single source: style_locked → render.style → locks.style.visual_style → live。"""
    proj = proj or {}
    rend = proj.get("render") or {}
    locks = (proj.get("locks") or {}).get("style") or {}
    return normalize_style(
        proj.get("style_locked")
        or rend.get("style")
        or locks.get("visual_style")
        or locks.get("medium")
        or "live"
    )


def project_style_label(proj: dict | None = None) -> str:
    return STYLE_PRESETS[project_style_id(proj)]["label"]


def compose_image_prompt(
    base: str,
    *,
    style: str | None = None,
    aspect: str | None = None,
    video_kind: str | None = None,
    style_suffix: str | None = None,
) -> str:
    style_bit, _ = style_prompt_bits(style)
    aspect_bit = aspect_prompt_bit(aspect)
    kind_meta = VIDEO_KINDS[normalize_video_kind(video_kind)]
    # Flux/Comfy must stay English — never inject Chinese UI labels (短剧场次…)
    kind_en = (kind_meta.get("prompt") or "cinematic scene").strip()
    core = (base or "").strip() or "cinematic still"
    bits = [core, style_bit, aspect_bit, kind_en, "highly detailed"]
    suf = (style_suffix or "").strip()
    if suf and suf.lower() not in core.lower():
        bits.append(suf)
    joined = ", ".join(bits)
    try:
        from app.video.flux_prompt import ensure_pure_english_prompt

        return ensure_pure_english_prompt(joined)
    except Exception:
        return joined


def compose_negative(style: str | None = None, extra: str = "") -> str:
    _, neg = style_prompt_bits(style)
    bits = [
        neg,
        # 分镜/库卡重绘通用负向：模糊/叠影/重影/鬼影等
        "blurry, lowres, deformed, watermark, text overlay, "
        "ghosting, double exposure, motion blur, jpeg artifacts, "
        "extra limbs, bad anatomy, duplicate face, fused faces",
    ]
    if extra:
        bits.append(extra)
    return ", ".join(b for b in bits if b)


def apply_confirm_to_project(
    proj: dict,
    *,
    episode_count: int | None = None,
    total_sec: int | None = None,
    aspect: str | None = None,
    resolution: str | None = None,
    style: str | None = None,
    video_kind: str | None = None,
    portrait_mode: str | None = None,
    parse_episodes: list[int] | None = None,
) -> dict:
    """Mutate project with confirmed render choices (集数/画幅/风格/片种/立绘/解析范围)."""
    aspect_n = normalize_aspect(aspect or proj.get("aspect"))
    res_n = normalize_resolution(resolution or (proj.get("render") or {}).get("resolution"))
    # Explicit style wins; if omitted, keep style_locked (confirm modal) before render/live.
    style_raw = style if style is not None and str(style).strip() else None
    if style_raw is None:
        style_n = normalize_style(
            proj.get("style_locked")
            or (proj.get("render") or {}).get("style")
            or ((proj.get("locks") or {}).get("style") or {}).get("visual_style")
        )
    else:
        style_n = normalize_style(style_raw)
    kind_n = normalize_video_kind(video_kind or (proj.get("render") or {}).get("video_kind"))
    portrait_n = normalize_portrait_mode(
        portrait_mode or (proj.get("render") or {}).get("portrait_mode")
    )
    w, h = resolve_size(aspect_n, res_n)
    ep_n = int(
        episode_count
        or proj.get("episode_count_target")
        or proj.get("episode_count")
        or (proj.get("purify") or {}).get("episode_count_suggest")
        or 1
    )
    ep_n = max(1, min(ep_n, 60))
    if parse_episodes is not None:
        parsed = sorted(
            {
                max(1, min(ep_n, int(x)))
                for x in parse_episodes
                if str(x).strip().lstrip("-").isdigit() and int(x) > 0
            }
        )
        if not parsed:
            parsed = list(range(1, ep_n + 1))
    else:
        prev = proj.get("parse_episodes") or (proj.get("render") or {}).get("parse_episodes")
        if isinstance(prev, list) and prev:
            parsed = sorted({max(1, min(ep_n, int(x))) for x in prev if int(x) > 0})
        else:
            parsed = list(range(1, ep_n + 1))

    proj["aspect"] = aspect_n
    proj["episode_count"] = ep_n
    proj["episode_count_target"] = ep_n
    proj["parse_episodes"] = parsed
    proj["portrait_mode"] = portrait_n
    if total_sec:
        proj.setdefault("duration", {})["total_sec"] = int(total_sec)
    else:
        ep_sec = int(proj.get("episode_sec") or (proj.get("duration") or {}).get("episode_sec") or 120)
        proj.setdefault("duration", {})["total_sec"] = ep_n * ep_sec
        proj.setdefault("duration", {})["episode_sec"] = ep_sec
    proj["render"] = {
        "aspect": aspect_n,
        "resolution": res_n,
        "width": w,
        "height": h,
        "style": style_n,
        "style_label": STYLE_PRESETS[style_n]["label"],
        "video_kind": kind_n,
        "video_kind_label": VIDEO_KINDS[kind_n]["label"],
        "portrait_mode": portrait_n,
        "portrait_mode_label": PORTRAIT_MODES[portrait_n]["label"],
        "parse_episodes": parsed,
        "confirmed": True,
    }
    # 钉死风格，避免后续默认 live 冲掉（定妆/BG/分镜/LTX 都读 style_locked）
    proj["style_locked"] = style_n
    locks = dict(proj.get("locks") or {})
    style_lock = dict(locks.get("style") or {})
    style_lock["aspect"] = aspect_n
    style_lock["visual_style"] = style_n
    style_lock["visual_style_label"] = STYLE_PRESETS[style_n]["label"]
    style_lock["medium"] = STYLE_PRESETS[style_n]["label"]
    style_lock["resolution"] = res_n
    style_lock["size"] = [w, h]
    style_lock["portrait_mode"] = portrait_n
    style_lock["portrait_mode_label"] = PORTRAIT_MODES[portrait_n]["label"]
    style_lock["portrait_prompt"] = portrait_prompt_bit(portrait_n)
    pos, neg = style_prompt_bits(style_n)
    # 全风格钉死 Flux，禁止 SDXL-Turbo 回落
    style_lock["style_suffix"] = pos
    style_lock["negative_suffix"] = neg
    style_lock["cast_engine"] = "flux-anime" if is_flux_anime_style(style_n) else "flux"
    style_lock["forbid_sdxl"] = True
    style_lock["image_engine"] = "flux"
    locks["style"] = style_lock
    proj["locks"] = locks
    # 同步 aesthetic，供分镜/LTX 后缀
    purify = dict(proj.get("purify") or {})
    aes = dict(purify.get("aesthetic") or {})
    aes["style_suffix"] = style_lock.get("style_suffix") or pos
    aes["negative_suffix"] = style_lock.get("negative_suffix") or neg
    aes["visual_style"] = style_n
    purify["aesthetic"] = aes
    proj["purify"] = purify
    providers = dict(proj.get("providers") or {})
    providers["render"] = dict(proj["render"])
    providers["image"] = "flux"
    providers["image_engine"] = "flux"
    providers["cast_image"] = "flux"
    proj["providers"] = providers
    return proj


def options_payload() -> dict:
    return {
        "aspects": [{"id": k, "label": v["label"], "sizes": list(v["sizes"].keys())} for k, v in ASPECT_PRESETS.items()],
        "resolutions": ["1080p", "720p"],  # 成片默认/优先 1080p；不依赖 Hunyuan 480p
        "styles": [{"id": k, "label": v["label"]} for k, v in STYLE_PRESETS.items()],
        "video_kinds": [{"id": k, "label": v["label"], "hint": v["hint"]} for k, v in VIDEO_KINDS.items()],
        "portrait_modes": [
            {"id": k, "label": v["label"], "hint": v["hint"]} for k, v in PORTRAIT_MODES.items()
        ],
    }

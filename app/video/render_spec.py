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
            "front-facing head-and-shoulders portrait, flat even studio lighting, "
            "neutral expression, plain seamless backdrop, identity reference sheet"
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


def enforce_anime_90s_prompt(prompt: str, *, negative: str = "") -> tuple[str, str]:
    """定妆/重绘硬钉 anime_90s 后缀，并禁 photoreal（Flux 无 negative 时靠正提示）。"""
    pos, neg = style_prompt_bits("anime_90s")
    core = (prompt or "").strip()
    # 去掉易诱导写实的词
    for bad in ("photorealistic", "photoreal", "live-action cinema", "real human", "DSLR"):
        core = core.replace(bad, "").replace(bad.title(), "")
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
_ANIME_BG_STRIP = (
    "detailed adult character design",
    "adult character design",
    "character design",
    "key visual",
    "portrait",
    "close-up face",
    "photorealistic",
    "photoreal",
    "live-action cinema",
    "real human",
    "DSLR",
    "film still",
    "cinematic set",  # 易漂写实片场
)


def enforce_anime_bg_prompt(
    prompt: str, *, location: str = "", negative: str = ""
) -> tuple[str, str]:
    """场景 BG：硬钉空镜/无人/手绘背景，剥角色设计词，禁写实。"""
    core = (prompt or "").strip()
    low = core.lower()
    for bad in _ANIME_BG_STRIP:
        if bad.lower() in low:
            # case-insensitive strip
            idx = low.find(bad.lower())
            while idx >= 0:
                core = core[:idx] + core[idx + len(bad) :]
                low = core.lower()
                idx = low.find(bad.lower())
    # 压缩多余逗号空格
    core = ", ".join(p.strip() for p in core.split(",") if p.strip())
    bits: list[str] = []
    if location and location not in core:
        bits.append(str(location).strip())
    if "no people" not in low and "no characters" not in low:
        bits.append(_ANIME_BG_PLATE)
    if core:
        bits.append(core)
    if _ANIME_90S_MUST.lower() not in low and "hand-painted anime background" not in low:
        bits.append(_ANIME_BG_STYLE)
    elif "pure 2d anime" not in low and "not photoreal" not in low:
        bits.append(_PHOTOREAL_BAN)
    out = ", ".join(b for b in bits if b)
    neg_out = compose_negative(
        "anime_90s", ",".join(x for x in (negative, _ANIME_BG_NEG) if x)
    )
    return out, neg_out

# --- what kind of video ---
VIDEO_KINDS: dict[str, dict[str, str]] = {
    "short_drama": {"label": "短剧场次", "hint": "按场次拍成连续短剧片"},
    "trailer": {"label": "预告片", "hint": "高光预告，节奏更快"},
    "recap": {"label": "剧情速览", "hint": "旁白推进的章节速览"},
    "highlight": {"label": "高光混剪", "hint": "冲突与反转高光拼贴"},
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
    kind = VIDEO_KINDS[normalize_video_kind(video_kind)]["label"]
    core = (base or "").strip() or "cinematic still"
    bits = [core, style_bit, aspect_bit, f"{kind} mood", "highly detailed"]
    suf = (style_suffix or "").strip()
    if suf and suf.lower() not in core.lower():
        bits.append(suf)
    return ", ".join(bits)


def compose_negative(style: str | None = None, extra: str = "") -> str:
    _, neg = style_prompt_bits(style)
    bits = [neg, "blurry, lowres, deformed, watermark, text overlay"]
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
    style_n = normalize_style(style or (proj.get("render") or {}).get("style"))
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

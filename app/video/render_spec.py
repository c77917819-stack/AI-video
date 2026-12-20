"""Confirmed render choices: episode count, video kind, aspect/resolution, visual style."""

from __future__ import annotations

from typing import Any

# --- aspect / resolution ---
ASPECT_PRESETS: dict[str, dict[str, Any]] = {
    "16:9": {"label": "横屏 16:9", "sizes": {"720p": (1280, 720), "1080p": (1920, 1080)}},
    "9:16": {"label": "竖屏 9:16", "sizes": {"720p": (720, 1280), "1080p": (1080, 1920)}},
    "1:1": {"label": "方形 1:1", "sizes": {"720p": (720, 720), "1080p": (1080, 1080)}},
    "4:3": {"label": "传统 4:3", "sizes": {"720p": (960, 720), "1080p": (1440, 1080)}},
}

# --- visual style (真人 / 3D / 动漫 …) ---
# 注意：Flux.1-schnell 没有 CFG，反向词不起作用，所以「不要让模型画成二次元」
# 只能靠正向词把画风钉死；live 的正向锚点必须足够具体（皮肤、镜头、光比）。
# human=False 用于场景空镜（不能出现“真人”字样，否则会和 empty scene 打架）。
STYLE_PRESETS: dict[str, dict[str, Any]] = {
    "live": {
        "label": "真人",
        "prompt": (
            "photorealistic photograph of a real human, RAW photo, shot on 35mm DSLR lens, "
            "natural skin texture with visible pores, subsurface scattering, "
            "cinematic film lighting, soft shadows, true-to-life color grade, "
            "live-action film still, documentary realism"
        ),
        # 空镜画风锚点不能写 film still / shot on 35mm anamorphic lens / production still：
        # 这些词会被 SDXL/Flux 当成「画面里要有摄影机/三脚架/片场设备」，在空场景里凭空画出摄像机。
        "prompt_scene": (
            "photorealistic location photograph, RAW photo, natural lighting, "
            "soft shadows, true-to-life color grade, live-action landscape photo, "
            "high detail, realistic textures, no illustration"
        ),
        "negative": (
            "anime, 2d, illustration, painting, drawing, cartoon, manga, comic, sketch, "
            "cel shading, flat shading, 3d render, cgi, plastic skin, doll, figurine, "
            "oversaturated, airbrushed, watermark, text, camera, tripod, film equipment"
        ),
        # 第 0 项人物用、第 1 项空镜用；第 2 项是旧数据兼容锚点（只用于识别旧 live 图）
        "anchors": (
            "photorealistic photograph of a real human",
            "photorealistic location photograph",
            "photorealistic cinematic film still",
        ),
    },
    "3d": {
        "label": "3D",
        "prompt": "high-end 3D CGI cinematic still, octane render, subsurface scattering, detailed materials",
        "prompt_scene": "high-end 3D CGI cinematic environment, octane render, detailed materials",
        "negative": "photoreal live-action, flat 2d anime, sketch",
        "anchors": ("high-end 3D CGI cinematic",),
    },
    "anime": {
        "label": "动漫",
        "prompt": "anime illustration, clean lineart, vibrant cel shading, key visual, anime keyframe",
        "prompt_scene": "anime background art, clean lineart, vibrant cel shading, anime keyframe",
        "negative": "photorealistic, live-action, 3d render, western comic",
        "anchors": ("anime illustration", "anime background art"),
    },
    "comic": {
        "label": "漫画",
        "prompt": "graphic novel comic panel, bold ink, halftone, dynamic composition",
        "prompt_scene": "graphic novel comic environment, bold ink, halftone",
        "negative": "photorealistic, 3d cgi, soft anime pastel",
        "anchors": ("graphic novel comic",),
    },
    "ink": {
        "label": "水墨",
        "prompt": "Chinese ink wash painting cinematic still, expressive brush, mist atmosphere",
        "prompt_scene": "Chinese ink wash painting landscape, expressive brush, mist atmosphere",
        "negative": "photorealistic photo, western comic, plastic 3d",
        "anchors": ("Chinese ink wash painting",),
    },
}

_NO_HUMAN_HINTS = ("no humans", "no human", "empty scene", "empty establishing", "background plate")


def _is_scene_prompt(text: str) -> bool:
    low = str(text or "").lower()
    return any(h in low for h in _NO_HUMAN_HINTS)


# --- what kind of video ---
VIDEO_KINDS: dict[str, dict[str, str]] = {
    "short_drama": {"label": "短剧场次", "hint": "按场次拍成连续短剧片"},
    "trailer": {"label": "预告片", "hint": "高光预告，节奏更快"},
    "recap": {"label": "剧情速览", "hint": "旁白推进的章节速览"},
    "highlight": {"label": "高光混剪", "hint": "冲突与反转高光拼贴"},
}


VIDEO_KIND_PROMPT_EN: dict[str, str] = {
    "short_drama": "short drama scene",
    "trailer": "movie trailer",
    "recap": "story recap",
    "highlight": "highlight montage",
}


def normalize_aspect(aspect: str | None) -> str:
    a = (aspect or "16:9").strip()
    return a if a in ASPECT_PRESETS else "16:9"


def normalize_resolution(resolution: str | None) -> str:
    r = (resolution or "720p").strip().lower()
    return r if r in {"720p", "1080p"} else "720p"


def normalize_style(style: str | None) -> str:
    s = (style or "live").strip().lower()
    aliases = {"真人": "live", "写实": "live", "三维": "3d", "动漫": "anime", "二次元": "anime", "漫画": "comic", "水墨": "ink"}
    s = aliases.get(s, s)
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
    return sizes.get(r) or sizes["720p"]


def style_prompt_bits(style: str | None = None, *, human: bool = True) -> tuple[str, str]:
    """(positive, negative) style bits. human=False → 空镜画风（不提真人）。"""
    preset = STYLE_PRESETS[normalize_style(style)]
    pos = preset["prompt"] if human else (preset.get("prompt_scene") or preset["prompt"])
    return pos, preset["negative"]


def style_anchors(style: str | None = None) -> tuple[str, ...]:
    preset = STYLE_PRESETS[normalize_style(style)]
    return tuple(preset.get("anchors") or ((preset.get("prompt") or "").split(",")[0].strip(),))


def style_anchor(style: str | None = None, *, human: bool = True) -> str:
    """Short marker a prompt must contain to prove it was built for this style."""
    preset = STYLE_PRESETS[normalize_style(style)]
    anchors = preset.get("anchors") or ("",)
    if human:
        return anchors[0]
    return anchors[1] if len(anchors) > 1 else anchors[0]


def prompt_matches_style(prompt: Any, style: str | None = None) -> bool:
    """True when an existing image's prompt carries any anchor of this style.

    Used to stop the self-IP feedback loop: if the old reference image was drawn
    in another style (e.g. anime), feeding it back would drag the new one back.
    """
    text = str(prompt or "").lower()
    if not text:
        return False
    return any(a.lower() in text for a in style_anchors(style) if a)


def aspect_prompt_bit(aspect: str | None = None) -> str:
    a = normalize_aspect(aspect)
    return {
        "16:9": "16:9 widescreen cinematic frame",
        "9:16": "9:16 vertical mobile frame",
        "1:1": "1:1 square frame",
        "4:3": "4:3 classic frame",
    }[a]


def compose_image_prompt(
    base: str,
    *,
    style: str | None = None,
    aspect: str | None = None,
    video_kind: str | None = None,
) -> str:
    """Flux/SDXL prompt: style anchor FIRST, then subject, then framing.

    Flux.1-schnell has no CFG (no negative prompt), so画风 can only be enforced by
    leading with explicit style words. Putting them last let the model fall back to
    its default 2.5D/anime look.
    """
    scene = _is_scene_prompt(base)
    style_bit, _ = style_prompt_bits(style, human=not scene)
    aspect_bit = aspect_prompt_bit(aspect)
    # English mood words: this string is sent to the image model (was the Chinese UI label)
    kind = VIDEO_KIND_PROMPT_EN[normalize_video_kind(video_kind)]
    core = (base or "").strip() or "cinematic still"
    # Flux 只吃英文：中文描述会稀释画风锚点（Face_ID= / Scene_ID= 令牌保留）
    from app.video.prompt_en import english_only_preserve_ids

    core = english_only_preserve_ids(core).strip() or "cinematic still"
    # 过滤数字/百分比/时间/中文 UI/预警界面/文字概念，只保留纯视觉描述；
    # 这些数字和界面由后期字幕/合成叠加，不能让 Flux 去画字。
    from app.video.prompt_guard import sanitize_visual_prompt

    core = sanitize_visual_prompt(core).strip() or "cinematic scene"
    if scene:
        from app.video.prompt_guard import sanitize_scene_camera_terms

        core = sanitize_scene_camera_terms(core).strip() or "cinematic scene"
    low = core.lower()
    # 已经自带画风词 / 画幅词时不要重复堆叠
    already = any(a.lower() in low for a in style_anchors(style) if a)
    head = "" if already else f"{style_bit}, "
    ratio = normalize_aspect(aspect)
    tail_bits = []
    if ratio not in low:
        tail_bits.append(aspect_bit)
    tail_bits += [f"{kind} mood", "highly detailed"]
    return f"{head}{core}, " + ", ".join(tail_bits)


def compose_negative(style: str | None = None, extra: str = "") -> str:
    _, neg = style_prompt_bits(style)
    # 强制负面词（双脸套娃/叠脸/重影/文字数字/UI 叠层/水印）永远置顶保留
    from app.video.prompt_guard import compose_negative_guard

    bits = [compose_negative_guard(""), neg, "blurry, lowres, deformed, watermark, text overlay"]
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
) -> dict:
    """Mutate project with confirmed render choices (集数/画幅/风格/片种)."""
    aspect_n = normalize_aspect(aspect or proj.get("aspect"))
    res_n = normalize_resolution(resolution or (proj.get("render") or {}).get("resolution"))
    style_n = normalize_style(style or (proj.get("render") or {}).get("style"))
    kind_n = normalize_video_kind(video_kind or (proj.get("render") or {}).get("video_kind"))
    w, h = resolve_size(aspect_n, res_n)
    ep_n = int(
        episode_count
        or proj.get("episode_count_target")
        or proj.get("episode_count")
        or (proj.get("purify") or {}).get("episode_count_suggest")
        or 1
    )
    ep_n = max(1, min(ep_n, 60))

    proj["aspect"] = aspect_n
    proj["episode_count"] = ep_n
    proj["episode_count_target"] = ep_n
    if total_sec:
        proj.setdefault("duration", {})["total_sec"] = int(total_sec)
    else:
        ep_sec = int(proj.get("episode_sec") or (proj.get("duration") or {}).get("episode_sec") or 60)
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
        "confirmed": True,
    }
    locks = dict(proj.get("locks") or {})
    style_lock = dict(locks.get("style") or {})
    style_lock["aspect"] = aspect_n
    style_lock["visual_style"] = style_n
    style_lock["visual_style_label"] = STYLE_PRESETS[style_n]["label"]
    style_lock["medium"] = STYLE_PRESETS[style_n]["label"]
    style_lock["resolution"] = res_n
    style_lock["size"] = [w, h]
    locks["style"] = style_lock
    proj["locks"] = locks
    providers = dict(proj.get("providers") or {})
    providers["render"] = dict(proj["render"])
    proj["providers"] = providers
    return proj


def options_payload() -> dict:
    return {
        "aspects": [{"id": k, "label": v["label"], "sizes": list(v["sizes"].keys())} for k, v in ASPECT_PRESETS.items()],
        "resolutions": ["720p", "1080p"],
        "styles": [{"id": k, "label": v["label"]} for k, v in STYLE_PRESETS.items()],
        "video_kinds": [{"id": k, "label": v["label"], "hint": v["hint"]} for k, v in VIDEO_KINDS.items()],
    }

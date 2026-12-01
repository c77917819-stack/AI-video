"""把审美 / 运镜真正压进分镜 prompt 与成片 camera 参数。"""

from __future__ import annotations

from typing import Any

from app.video.camera import apply_camera_to_shot, infer_camera_from_shot, normalize_camera
from app.video.render_spec import compose_negative


def aesthetic_pack(proj: dict | None = None, shot: dict | None = None) -> dict:
    """优先片级 aesthetic，否则 purify/crew + 项目 style_locked（二次元后缀必跟）。"""
    from app.video.render_spec import project_style_id, style_prompt_bits

    sh = shot or {}
    local = sh.get("aesthetic") if isinstance(sh.get("aesthetic"), dict) else {}
    if local and (local.get("style_suffix") or local.get("grade") or local.get("palette")):
        out = dict(local)
    else:
        out = {}
        proj = proj or {}
        for src in (
            (proj.get("purify") or {}).get("aesthetic"),
            (proj.get("crew_pack") or {}).get("aesthetic"),
        ):
            if isinstance(src, dict) and src:
                out = dict(src)
                break
        if not out:
            out = dict(local or {})
    proj = proj or {}
    sid = project_style_id(proj)
    pos, neg = style_prompt_bits(sid)
    lock_suf = str(((proj.get("locks") or {}).get("style") or {}).get("style_suffix") or "").strip()
    if lock_suf:
        out["style_suffix"] = lock_suf
    elif not str(out.get("style_suffix") or "").strip():
        out["style_suffix"] = pos
    # anime 族硬钉：避免写实 aesthetic 盖掉二次元 / 90s
    from app.video.render_spec import is_flux_anime_style

    if is_flux_anime_style(sid):
        suf = str(out.get("style_suffix") or "")
        need = "1990s" if sid == "anime_90s" else "anime"
        if need not in suf.lower() and "二次元" not in suf:
            out["style_suffix"] = pos
        out["visual_style"] = sid
        out["negative_suffix"] = neg
    else:
        out.setdefault("visual_style", sid)
    return out


def aesthetic_prompt_bits(aes: dict | None) -> str:
    """调色 / 构图 → 可拼接进生图与 I2V 的短后缀。"""
    aes = aes or {}
    bits: list[str] = []
    grade = aes.get("grade") if isinstance(aes.get("grade"), dict) else {}
    palette = aes.get("palette") if isinstance(aes.get("palette"), dict) else {}
    comp = aes.get("composition") if isinstance(aes.get("composition"), dict) else {}
    look = str(grade.get("look") or "").strip()
    temp = str(grade.get("temperature") or "").strip()
    contrast = str(grade.get("contrast") or "").strip()
    if look:
        bits.append(f"{look} grade")
    if temp and temp != "neutral":
        bits.append(f"{temp} color temperature")
    if contrast:
        bits.append(f"{contrast} contrast")
    colors = [str(palette.get(k) or "").strip() for k in ("primary", "secondary", "accent") if palette.get(k)]
    if colors:
        bits.append("palette " + "/".join(colors))
    avoid = palette.get("avoid") or []
    if isinstance(avoid, list) and avoid:
        bits.append("avoid " + "/".join(str(a) for a in avoid[:4] if a))
    rule = str(comp.get("rule") or "").strip()
    if rule:
        bits.append(f"composition {rule}")
    headroom = str(comp.get("headroom") or "").strip()
    if headroom and headroom != "normal":
        bits.append(f"{headroom} headroom")
    suffix = str(aes.get("style_suffix") or "").strip()
    if suffix:
        bits.append(suffix)
    note = str(aes.get("note") or "").strip()
    if note and note not in " ".join(bits):
        bits.append(note)
    # de-dupe while preserving order
    seen: set[str] = set()
    out: list[str] = []
    for b in bits:
        key = b.lower()
        if key and key not in seen:
            seen.add(key)
            out.append(b)
    return ", ".join(out)


def camera_prompt_bits(cam: dict | None, *, framing: str = "") -> str:
    cam = normalize_camera(cam) if cam else {}
    bits: list[str] = []
    fr = str(framing or "").strip()
    if fr:
        bits.append(f"shot size {fr}")
    label = str(cam.get("label") or cam.get("move") or "").strip()
    move = str(cam.get("move") or "static")
    if label:
        bits.append(f"camera {label}")
    elif move:
        bits.append(f"camera {move}")
    note = str(cam.get("note") or "").strip()
    # skip long i2v composite notes here — only short intent
    if note and len(note) <= 48 and "keep cast" not in note.lower():
        bits.append(note)
    intensity = cam.get("intensity")
    try:
        inten = float(intensity)
        if inten >= 0.7:
            bits.append("strong camera motion")
        elif inten <= 0.35 and move == "static":
            bits.append("locked-off camera")
    except (TypeError, ValueError):
        pass
    return ", ".join(bits)


def shot_negative(shot: dict | None = None, *, proj: dict | None = None, style: str | None = None) -> str:
    aes = aesthetic_pack(proj, shot)
    extra = str(aes.get("negative_suffix") or (shot or {}).get("negative") or "").strip()
    return compose_negative(style, extra)


_FRAMING_CYCLE = (
    "wide establishing shot",
    "medium two-shot",
    "close-up reaction",
    "over-the-shoulder",
    "low-angle hero",
    "high-angle insert",
    "profile medium",
    "dutch subtle insert",
)
_MOVE_CYCLE = (
    "static",
    "push_in",
    "pan_left",
    "pan_right",
    "tilt_up",
    "orbit_slow",
    "pull_out",
    "track_side",
)


def diversify_shot_visual(shot: dict, *, clip_id: str = "", index: int = 0) -> dict:
    """拉开邻镜构图/景别/运镜，避免同场同姿态刷屏。"""
    if not isinstance(shot, dict):
        return {}
    sh = shot
    idx = int(index or 0)
    if not idx and clip_id:
        # stable hash from clip id
        idx = sum(ord(c) for c in str(clip_id)) % 97
    framing = _FRAMING_CYCLE[idx % len(_FRAMING_CYCLE)]
    move = _MOVE_CYCLE[idx % len(_MOVE_CYCLE)]
    # only fill empties / weak framing — never wipe a strong explicit framing
    cur_fr = str(sh.get("framing") or "").strip()
    if not cur_fr or cur_fr.lower() in {"medium", "med", "ms", "ws", "cu", "ecu"}:
        sh["framing"] = framing
    cam = sh.get("camera") if isinstance(sh.get("camera"), dict) else {}
    cam = dict(cam or {})
    if not cam.get("move") or str(cam.get("move")) == "static" and idx % 3 != 0:
        cam["move"] = move
        cam["label"] = move.replace("_", " ")
        try:
            inten = float(cam.get("intensity") or 0.45)
        except (TypeError, ValueError):
            inten = 0.45
        cam["intensity"] = max(0.25, min(0.85, inten + (0.08 if idx % 2 else -0.05)))
    sh["camera"] = cam
    # inject distinctive visual beat into prompt/visual
    beat = f"{framing}, camera {move.replace('_', ' ')}, unique beat for {clip_id or idx}"
    for key in ("visual", "prompt"):
        base = str(sh.get(key) or "").strip()
        if beat.lower() in base.lower():
            continue
        # if near-empty or missing framing words, prepend beat
        if not base or len(base) < 40 or "shot" not in base.lower():
            sh[key] = f"{beat}. {base}".strip() if base else beat
        else:
            sh[key] = f"{base}, {beat}"
    return sh


def shot_intent_first_frame_prompt(shot: dict | None = None, *, proj: dict | None = None) -> str:
    """分镜/首帧：按镜头意图写景别·构图·朝向·姿态，再喂 Flux→LTX（勿空泛形容词堆砌）。"""
    sh = stamp_look_on_shot(dict(shot or {}), proj=proj, force=True)
    cam_raw = sh.get("camera")
    framing = str(sh.get("framing") or "").strip()
    if not framing and isinstance(cam_raw, str):
        framing = cam_raw.strip()
    if not framing:
        framing = "中景"
    cam = cam_raw if isinstance(cam_raw, dict) else {}
    move = str(cam.get("move") or sh.get("suggested_move") or sh.get("movement") or "static").strip()
    cast = sh.get("cast") or []
    if isinstance(cast, list):
        cast_s = "、".join(str(c) for c in cast[:4] if c)
    else:
        cast_s = str(cast or "").strip()
    loc = str(sh.get("location") or sh.get("bg_key") or "").strip()
    pose = str(sh.get("pose") or sh.get("action") or sh.get("blocking") or "").strip()
    look = str(sh.get("facing") or sh.get("orientation") or sh.get("eyeline") or "").strip()
    core = str(sh.get("prompt") or sh.get("visual") or sh.get("summary") or "").strip()
    intent_bits = [
        f"shot intent: {framing} framing",
        f"composition for {framing}",
        f"camera move cue {move}" if move else "",
        f"subject facing/orientation: {look}" if look else "clear subject facing toward camera or motivated eyeline",
        f"pose/blocking: {pose}" if pose else "readable character pose and body staging",
        f"cast on set: {cast_s}" if cast_s else "",
        f"locked location: {loc}" if loc else "",
        "first-frame still for I2V: single decisive moment, no motion blur, no collage",
    ]
    extras = ", ".join(b for b in intent_bits if b)
    if core and extras.lower() not in core.lower():
        return f"{core}, {extras}"
    return extras or core or f"{framing} cinematic still"


def stamp_look_on_shot(shot: dict, *, proj: dict | None = None, force: bool = True) -> dict:
    """原地写入 camera 字典 + aesthetic；把景别/运镜/调色压进 prompt（去重）。"""
    if not isinstance(shot, dict):
        return {}
    sh = shot  # mutate caller’s dict
    aes = aesthetic_pack(proj, sh)
    # 运镜：字符串景别 → framing；保证 camera 为机器字段
    if isinstance(sh.get("camera"), str) and not sh.get("framing"):
        sh["framing"] = sh["camera"]
    if force or not isinstance(sh.get("camera"), dict) or not (sh.get("camera") or {}).get("move"):
        if isinstance(sh.get("camera"), dict) and (sh.get("camera") or {}).get("move"):
            cam_shot = apply_camera_to_shot(sh, sh.get("camera"))
        else:
            cam_shot = apply_camera_to_shot(sh, infer_camera_from_shot(sh))
    else:
        cam_shot = apply_camera_to_shot(sh, sh.get("camera"))
    # apply_camera_to_shot 返回副本；写回关键字段
    sh["camera"] = cam_shot.get("camera")
    sh["movement"] = cam_shot.get("movement") or sh.get("movement")
    if cam_shot.get("framing") and not sh.get("framing"):
        sh["framing"] = cam_shot["framing"]

    if aes:
        local = dict(sh.get("aesthetic") or {}) if isinstance(sh.get("aesthetic"), dict) else {}
        for k, v in aes.items():
            if k == "per_shot":
                continue
            if k not in local or local.get(k) in (None, "", [], {}):
                local[k] = v
        sh["aesthetic"] = local

    aes_bits = aesthetic_prompt_bits(sh.get("aesthetic") or aes)
    cam_bits = camera_prompt_bits(
        sh.get("camera") if isinstance(sh.get("camera"), dict) else {},
        framing=str(sh.get("framing") or ""),
    )
    base = str(sh.get("prompt") or sh.get("visual") or "").strip()
    extras = [b for b in (cam_bits, aes_bits) if b]
    for bit in extras:
        missing = [p.strip() for p in bit.split(",") if p.strip() and p.strip().lower() not in base.lower()]
        if missing:
            base = f"{base}, {', '.join(missing)}" if base else ", ".join(missing)
    if base:
        sh["prompt"] = base
        if not sh.get("visual"):
            sh["visual"] = base
    sh["negative"] = shot_negative(sh, proj=proj)
    return sh


def i2v_prompt_for_shot(
    shot: dict,
    *,
    feedback: str = "",
    location: str = "",
    proj: dict | None = None,
) -> tuple[dict, str]:
    """返回 (normalized_camera, i2v_prompt)。camera.note 写入完整 I2V 约束。"""
    from app.video.render_spec import project_style_id, style_prompt_bits

    sh = stamp_look_on_shot(dict(shot or {}), proj=proj, force=True)
    cam = normalize_camera(sh.get("camera") if isinstance(sh.get("camera"), dict) else {})
    aes = aesthetic_pack(proj, sh)
    sh["aesthetic"] = aes
    aes_bits = aesthetic_prompt_bits(aes)
    sid = project_style_id(proj or {})
    style_bit, _ = style_prompt_bits(sid)
    loc = location or sh.get("location") or sh.get("bg_key") or ""
    bits = [
        str(sh.get("prompt") or sh.get("visual") or sh.get("framing") or "").strip(),
        camera_prompt_bits(cam, framing=str(sh.get("framing") or "")),
        style_bit,
        aes_bits,
        str(cam.get("note") or "").strip() if len(str(cam.get("note") or "")) <= 80 else "",
        str(feedback or "").strip(),
        "keep cast face identity from locked refs",
        f"keep scene BG {loc}".strip() if loc else "keep locked scene background",
        f"camera move {cam.get('move')} intensity {cam.get('intensity')}",
        (
            "1990s mature anime 2D motion, classic cel, film grain, no photoreal, no modern moe"
            if sid == "anime_90s"
            else "anime 2D motion, cel-shaded, no photoreal"
            if sid in {"anime", "comic", "ink"}
            else "photoreal live-action motion, natural physics, real human skin, no anime, no cartoon"
            if sid == "live"
            else "high-end 3D CGI motion, coherent materials, no flat 2d anime"
            if sid == "3d"
            else ""
        ),
    ]
    # de-dupe rough
    seen: set[str] = set()
    clean: list[str] = []
    for b in bits:
        b = str(b or "").strip()
        if not b:
            continue
        key = b.lower()
        if key in seen:
            continue
        seen.add(key)
        clean.append(b)
    prompt = "。".join(clean)
    cam["note"] = prompt
    sh["camera"] = cam
    return cam, prompt


def stamp_episode_clips(proj: dict, episode: dict) -> int:
    """给一集所有 clip.shot 盖审美/运镜章；返回更新片数。"""
    n = 0
    for cl in episode.get("clips") or []:
        shot = dict(cl.get("shot") or {})
        before = (shot.get("prompt"), shot.get("camera"), shot.get("negative"))
        stamp_look_on_shot(shot, proj=proj, force=True)
        after = (shot.get("prompt"), shot.get("camera"), shot.get("negative"))
        cl["shot"] = shot
        if after != before:
            n += 1
    return n

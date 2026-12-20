"""把审美 / 运镜真正压进分镜 prompt 与成片 camera 参数。"""

from __future__ import annotations

from typing import Any

from app.video.camera import apply_camera_to_shot, infer_camera_from_shot, normalize_camera
from app.video.render_spec import compose_negative


def _project_style_ep(proj: dict | None, shot: dict | None) -> tuple[dict, int | None]:
    """取项目级 style_bible（已确认才生效）+ 镜头所属集号。"""
    from app.video import style_bible as style_mod

    p = proj if isinstance(proj, dict) else {}
    sb = style_mod.style_from_project(p)
    if not sb:
        for sub in (p.get("purify"), p.get("crew_pack")):
            if isinstance(sub, dict) and isinstance(sub.get("style_bible"), dict):
                raw = sub["style_bible"]
                if isinstance(raw.get("global"), dict):
                    raw = raw["global"]
                sb = style_mod.normalize_style_bible(raw)
                break
    if not sb or not sb.get("confirmed"):
        return {}, None
    sh = shot or {}
    ep = sh.get("episode") or sh.get("ep") or sh.get("episode_index") or sh.get("episode_no")
    try:
        ep_i = int(ep) if ep not in (None, "") else None
    except Exception:
        ep_i = None
    if ep_i is None:
        sid = str(sh.get("shot_id") or "")
        import re as _re

        m = _re.match(r"E0*(\d+)", sid, _re.I)
        if m:
            ep_i = int(m.group(1))
    return sb, ep_i


def aesthetic_pack(proj: dict | None = None, shot: dict | None = None) -> dict:
    """优先片级 aesthetic，否则全片 purify.aesthetic / crew_pack.aesthetic。"""
    sh = shot or {}
    local = sh.get("aesthetic") if isinstance(sh.get("aesthetic"), dict) else {}
    if local and (local.get("style_suffix") or local.get("grade") or local.get("palette")):
        return dict(local)
    proj = proj or {}
    for src in (
        (proj.get("purify") or {}).get("aesthetic"),
        (proj.get("crew_pack") or {}).get("aesthetic"),
    ):
        if isinstance(src, dict) and src:
            return dict(src)
    return dict(local or {})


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
    sb, ep = _project_style_ep(proj, shot)
    if sb:
        from app.video import style_bible as style_mod

        neg = style_mod.style_negative_bits(sb, ep)
        extra = (extra + ", " + neg).strip(", ") if extra else neg
    return compose_negative(style, extra)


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
    style_bits = ""
    sb, ep_i = _project_style_ep(proj, sh)
    if sb:
        from app.video import style_bible as style_mod

        style_bits = style_mod.style_flux_bits(sb, ep_i)
        sh["style_bible_episode"] = ep_i
        sh["style_bible_applied"] = True
        sh["style_bible"] = {
            "confirmed": True,
            "exec": sb.get("exec") or {},
            "red_lines": sb.get("red_lines") or [],
            "episode_overrides": sb.get("episode_overrides") or {},
        }
        if ep_i is not None:
            sh["episode"] = ep_i
    base = str(sh.get("prompt") or sh.get("visual") or "").strip()
    extras = [b for b in (cam_bits, aes_bits, style_bits) if b]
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
    sh = stamp_look_on_shot(dict(shot or {}), proj=proj, force=True)
    from app.video.performance import listeners_clause_en, normalize_performance

    normalize_performance(sh)
    cam = normalize_camera(sh.get("camera") if isinstance(sh.get("camera"), dict) else {})
    # 表演分级字段随 camera 一起下传（H3 生成需要：类型/动作时间轴/独立运镜/听者）
    for k in (
        "performance_type",
        "gesture_level",
        "needs_lipsync",
        "lipsync_target",
        "speakers",
        "listeners",
        "composition_layout",
        "start_pose_en",
        "end_pose_en",
        "body_motion_en",
        "camera_motion_en",
        "shot_size",
        "scene_need",
        "dialogue_mode",
        "audio_policy",
        "continuity",
    ):
        if k in sh:
            cam[k] = sh.get(k)
    cam["listeners_clause_en"] = listeners_clause_en(sh)
    aes_bits = aesthetic_prompt_bits(sh.get("aesthetic") or aesthetic_pack(proj, sh))
    loc = location or sh.get("location") or sh.get("bg_key") or ""
    from app.video.multi_person import h3_mouth_constraint

    mouth = h3_mouth_constraint(sh)
    bits = [
        str(sh.get("prompt") or sh.get("visual") or sh.get("framing") or "").strip(),
        # 多人同框：H3 必须知道「谁说话、谁闭嘴」，否则两个人会一起动嘴
        mouth,
        str(sh.get("body_motion_en") or "").strip(),
        str(sh.get("camera_motion_en") or "").strip(),
        str(cam.get("listeners_clause_en") or "").strip(),
        camera_prompt_bits(cam, framing=str(sh.get("framing") or "")),
        aes_bits,
        str(cam.get("note") or "").strip() if len(str(cam.get("note") or "")) <= 80 else "",
        str(feedback or "").strip(),
        "",
        # 视频阶段只吃审核通过的首帧 + 音频，不再注入/提及额外人物参考图
        f"keep scene BG {loc}".strip() if loc else "keep locked scene background",
        f"camera move {cam.get('move')} intensity {cam.get('intensity')}",
    ]
    # 故事设定库文本卡：动态状态 / 换装 / 受伤 / 场景语义（与图片资产双轨）
    try:
        from app.video.story_bible import shot_bible_overlay

        _bible_overlay = shot_bible_overlay((proj or {}).get("story_bible") or {}, sh)
        if _bible_overlay:
            bits.insert(max(0, len(bits) - 5), _bible_overlay)
    except Exception:
        pass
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
    sb, ep_i = _project_style_ep(proj, sh)
    if sb:
        from app.video import style_bible as style_mod

        h3_bits = style_mod.style_h3_bits(sb, ep_i)
        if h3_bits and h3_bits.lower() not in prompt.lower():
            prompt = f"{prompt}。{h3_bits}" if prompt else h3_bits
        cam["note"] = prompt
        cam["style_bible"] = {
            "confirmed": True,
            "episode": ep_i,
            "exec": sb.get("exec") or {},
            "red_lines": sb.get("red_lines") or [],
        }
        cam["episode"] = ep_i
        try:
            prompt = style_mod.sanitize_for_prompt(prompt)
            cam["note"] = prompt
        except Exception:
            pass
    cam["multi_person"] = bool(sh.get("is_multi_person"))
    cam["speaker"] = sh.get("speaker") or ""
    cam["silent_cast"] = list(sh.get("silent_cast") or [])
    if mouth:
        cam["mouth_constraint"] = mouth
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

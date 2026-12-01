"""视频链路闸门（提纯→定妆→对镜→首帧→成片）。

优先落地：
1. face_id 显式机制（母版 + IP-Adapter；配置可切 LoRA）
2. 首帧确认：分辨率=LTX 输入、动作复杂度、风格一致；失败回 Flux ≤2 轮
3. 对镜绑资产版本号
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any


# --- LTX 输入规格（首帧必须对齐，禁二次缩放）---

def ltx_input_size() -> tuple[int, int]:
    """AI_VIDEO_LTX_SIZE=WxH → (w,h)；成片锁定 1080 时默认 1920×1088（8 对齐）。"""
    raw = (os.environ.get("AI_VIDEO_LTX_SIZE") or "1920x1088").strip().lower()
    m = re.match(r"^(\d+)\s*[x×]\s*(\d+)$", raw)
    if m:
        w, h = int(m.group(1)), int(m.group(2))
        return (max(256, w - w % 8), max(256, h - h % 8))
    return (1920, 1088)


# --- face_id 机制 ---

def face_id_mechanism() -> str:
    """起步 ip_adapter（母版+IP）；AI_VIDEO_FACE_ID_MECHANISM=lora 可切。"""
    raw = (os.environ.get("AI_VIDEO_FACE_ID_MECHANISM") or "ip_adapter").strip().lower()
    if raw in {"lora", "character_lora", "face_lora"}:
        return "lora"
    return "ip_adapter"


def mint_face_id(name: str, existing: str | None = None) -> str:
    """显式 face_id：非空、禁 face_xxx 占位、与角色名绑定。"""
    nm = (name or "角色").strip() or "角色"
    fid = str(existing or "").strip()
    if not fid or fid in {"face_", "face", "face_xxx", "face_XXX"}:
        return f"face_{nm}"
    if "xxx" in fid.lower():
        return f"face_{nm}"
    if not fid.startswith("face_"):
        return f"face_{nm}"
    # 允许 face_<name> 或 face_<name>_<tag>，但须含角色名痕迹
    if nm not in fid and not fid.endswith(nm):
        return f"face_{nm}"
    return fid


def asset_version(path: Path | str | None, *, video_root: Path | None = None) -> str:
    """素材版本号：mtime+size 短哈希（对镜闸可核对）。"""
    if not path:
        return ""
    p = Path(path)
    if not p.is_absolute() and video_root is not None:
        p = video_root / path
    try:
        st = p.stat()
        raw = f"{p.name}:{int(st.st_mtime)}:{st.st_size}"
        return "v" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]
    except OSError:
        return "v0"


def apply_face_id_mechanism(ch: dict, *, style: str | None = None) -> dict:
    """定妆闸：钉死 face_id + 母版 + 机制（ip_adapter|lora），版本号。"""
    from app.video.face_weights import default_ip_adapter
    from app.video.render_spec import is_flux_anime_style, normalize_style

    name = (ch.get("name") or "角色").strip() or "角色"
    ch["name"] = name
    ch["face_id"] = mint_face_id(name, ch.get("face_id"))
    refs = [str(r) for r in (ch.get("ref_images") or []) if r]
    master = str(ch.get("master_ref") or (refs[0] if refs else "") or "").strip()
    if master and master not in refs:
        refs.insert(0, master)
    ch["ref_images"] = refs
    if master:
        ch["master_ref"] = master
    elif refs:
        ch["master_ref"] = refs[0]

    mech = face_id_mechanism()
    sid = normalize_style(style or ch.get("style") or "")
    # 二次元：母版 + Flux prompt-lock；机制字段仍记录配置档（lora 可切）
    if is_flux_anime_style(sid) and mech == "ip_adapter":
        ch["face_id_mechanism"] = "flux_prompt"
        ch["face_id_mechanism_config"] = "ip_adapter"  # 配置档
    else:
        ch["face_id_mechanism"] = mech
        ch["face_id_mechanism_config"] = mech

    if mech == "lora":
        lora = dict(ch.get("lora") or {})
        lora.setdefault("enabled", True)
        lora.setdefault("path", ch.get("lora_path") or "")
        lora.setdefault("weight", float(os.environ.get("AI_VIDEO_FACE_LORA_WEIGHT") or "0.85"))
        lora.setdefault("trigger", ch.get("face_id"))
        ch["lora"] = lora
        # LoRA 档仍保留 IP 配置作回退母版引用，但不强制 SDXL
        ip = dict(ch.get("ip_adapter") or {})
        ip.setdefault("enabled", False)
        ip.setdefault("required", False)
        ip["model"] = "character-lora"
        ch["ip_adapter"] = ip
    else:
        ip = dict(ch.get("ip_adapter") or default_ip_adapter())
        ip.setdefault("enabled", True)
        ip.setdefault("required", True)
        ip.setdefault("model", "ip-adapter-plus-face")
        # 母版+IP：绑 master
        if ch.get("master_ref"):
            ip["master_ref"] = ch["master_ref"]
        ch["ip_adapter"] = ip

    if ch.get("master_ref"):
        ch["face_id_version"] = asset_version(ch["master_ref"]) or ch.get("face_id_version") or "v0"
    else:
        ch["face_id_version"] = ch.get("face_id_version") or "v0-pending"
    ch["face_lock"] = True
    return ch


# --- 特写 / 口型（最小调整）---

_CLOSEUP_FRAMING = re.compile(
    r"(特写|大特写|嘴部|眼部|眨眼|close[\s-]?up|extreme close|ecu|mouth|blink|eyes?)",
    re.I,
)
_MOUTH_CU = re.compile(r"(嘴|口型|唇|mouth|lip)", re.I)
_BLINK_CU = re.compile(r"(眨眼|眨眼特写|blink|eye.?close)", re.I)

# h3 / native_audio = Hunyuan native audio; latentsync = TTS + LatentSync post
LIP_PLANS = frozenset(
    {"latentsync", "skip", "warp", "replace", "external", "h3", "native_audio", "tts_latentsync"}
)
CLOSEUP_DENSITY_WARN = float(os.environ.get("AI_VIDEO_CLOSEUP_DENSITY_WARN") or "0.28")


def _shot_text(sh: dict) -> str:
    return " ".join(
        str(sh.get(k) or "")
        for k in (
            "visual",
            "prompt",
            "action",
            "summary",
            "dialogue",
            "framing",
            "title",
            "suggested_move",
        )
    )


def is_closeup_shot(shot: dict | None = None) -> bool:
    sh = shot or {}
    fr = str(sh.get("framing") or "")
    if _CLOSEUP_FRAMING.search(fr) or _CLOSEUP_FRAMING.search(_shot_text(sh)):
        return True
    return bool(sh.get("mouth_closeup") or sh.get("blink_shot") or sh.get("is_closeup"))


def classify_closeup(shot: dict | None = None) -> dict[str, Any]:
    """对镜字段：眨眼镜头 / 嘴部特写 / 口型方案。"""
    sh = dict(shot or {})
    text = _shot_text(sh)
    fr = str(sh.get("framing") or "")
    blink = bool(sh.get("blink_shot")) or bool(_BLINK_CU.search(fr + " " + text))
    mouth = bool(sh.get("mouth_closeup")) or bool(_MOUTH_CU.search(fr + " " + text))
    closeup = blink or mouth or is_closeup_shot(sh)
    plan = str(sh.get("lip_plan") or sh.get("lip_scheme") or "").strip().lower()
    if plan not in LIP_PLANS:
        # 默认：真人 LatentSync；动漫特写 warp（不 soft skip）
        plan = ""
    return {
        "is_closeup": closeup,
        "blink_shot": blink,
        "mouth_closeup": mouth,
        "lip_plan": plan,
        "closeup_sec": sh.get("closeup_sec"),
        "lip_post": sh.get("lip_post") or "",
        "blink_plan": sh.get("blink_plan") or "",
    }


def normalize_closeup_fields(shot: dict, *, style: str | None = None) -> dict:
    """写入对镜/分镜字段；口型方案缺省按风格分流。"""
    from app.video.render_spec import is_flux_anime_style, normalize_style

    sh = shot if isinstance(shot, dict) else {}
    info = classify_closeup(sh)
    sh["is_closeup"] = info["is_closeup"]
    sh["blink_shot"] = info["blink_shot"]
    sh["mouth_closeup"] = info["mouth_closeup"]
    sid = normalize_style(style or sh.get("style") or "")
    plan = info["lip_plan"]
    has_dlg = bool(
        str(sh.get("dialogue") or sh.get("line") or sh.get("tts_text") or sh.get("speech") or "").strip()
    )
    if not plan:
        if info["is_closeup"] and is_flux_anime_style(sid):
            plan = "warp"
        elif has_dlg or info["is_closeup"]:
            # 有台词 / 特写：默认 LatentSync，禁止默成 skip
            plan = "latentsync"
        else:
            plan = "latentsync" if not is_flux_anime_style(sid) else "skip"
    elif plan == "skip" and has_dlg and not sh.get("lip_plan_explicit_skip"):
        # 无显式 skip 标记时，对白镜不因缺省/旧数据落成 skip
        plan = "latentsync"
    sh["lip_plan"] = plan if plan in LIP_PLANS else "latentsync"
    if info["is_closeup"]:
        sh.setdefault("closeup_sec", sh.get("target_sec") or 2)
        sh.setdefault("lip_post", "latentsync" if sh["lip_plan"] == "latentsync" else sh["lip_plan"])
        sh.setdefault("blink_plan", "edit_cut" if info["blink_shot"] else "none")
    return sh


def assess_closeup_density(
    scenes: list | None = None,
    *,
    threshold: float | None = None,
) -> dict[str, Any]:
    """提纯：特写密度评估；超阈标红并给 A/B 建议。"""
    items = list(scenes or [])
    total = max(1, len(items))
    close_n = 0
    mouth_n = 0
    blink_n = 0
    for sc in items:
        info = classify_closeup(sc if isinstance(sc, dict) else {})
        if info["is_closeup"]:
            close_n += 1
        if info["mouth_closeup"]:
            mouth_n += 1
        if info["blink_shot"]:
            blink_n += 1
    ratio = close_n / total
    thr = float(threshold if threshold is not None else CLOSEUP_DENSITY_WARN)
    over = ratio > thr
    return {
        "total": len(items),
        "closeup_count": close_n,
        "mouth_count": mouth_n,
        "blink_count": blink_n,
        "ratio": round(ratio, 3),
        "threshold": thr,
        "over_threshold": over,
        "alert": "red" if over else "ok",
        "plan_ab": (
            "A：压特写≤阈（改中近景）· B：特写集中单集并预留闭嘴母版+口型方案"
            if over
            else "特写密度正常；嘴/眼特写按对镜字段标注"
        ),
    }


def closeup_master_prompt(name: str = "角色") -> str:
    """定妆额外母版：中性闭嘴睁眼特写，供特写首帧（英文外貌；name 仅作 identity token）。"""
    token = "".join(c for c in (name or "char") if c.isascii() and (c.isalnum() or c in "_-")) or "char"
    return (
        f"solo close-up face reference, identity token {token}, "
        "front facing, closed mouth, lips sealed, neutral expression, "
        "eyes open looking at camera, simple solid grey background, "
        "flat even studio lighting, identity reference sheet, no smile, no teeth, no talking"
    )


# --- 首帧确认闸 ---

_COMPLEX_ACTION = re.compile(
    r"(群戏|混战|爆炸|飞车|追逐|多人打斗|crowd|explosion|car chase|fight scene|复杂运镜)",
    re.I,
)


def action_complexity(shot: dict | None = None) -> dict[str, Any]:
    """动作复杂度：高则建议拆段/简化首帧。"""
    sh = shot or {}
    text = " ".join(
        str(sh.get(k) or "")
        for k in ("visual", "prompt", "action", "summary", "dialogue", "framing")
    )
    cast_n = len(sh.get("cast") or []) if isinstance(sh.get("cast"), list) else 0
    move = ""
    cam = sh.get("camera") if isinstance(sh.get("camera"), dict) else {}
    move = str(cam.get("move") or sh.get("suggested_move") or sh.get("movement") or "static")
    score = 0
    reasons: list[str] = []
    if cast_n >= 4:
        score += 2
        reasons.append(f"cast={cast_n}")
    elif cast_n >= 3:
        score += 1
        reasons.append(f"cast={cast_n}")
    if move not in {"", "static", "push_in", "pull_out"}:
        score += 1
        reasons.append(f"move={move}")
    if _COMPLEX_ACTION.search(text):
        score += 2
        reasons.append("complex_action_keyword")
    level = "high" if score >= 3 else ("mid" if score >= 1 else "low")
    return {"score": score, "level": level, "reasons": reasons, "ok": score < 3}


def confirm_first_frame(
    path: Path | str | None,
    *,
    shot: dict | None = None,
    proj: dict | None = None,
    meta: dict | None = None,
) -> dict[str, Any]:
    """首帧闸：分辨率=LTX 输入、动作复杂度、风格一致。"""
    from app.video.render_spec import project_style_id
    from PIL import Image

    tw, th = ltx_input_size()
    issues: list[str] = []
    p = Path(path) if path else None
    size_ok = False
    actual = (0, 0)
    if p and p.is_file() and p.stat().st_size > 2000:
        try:
            with Image.open(p) as im:
                actual = (int(im.size[0]), int(im.size[1]))
            size_ok = actual == (tw, th)
            if not size_ok:
                issues.append(f"size {actual[0]}x{actual[1]} != LTX {tw}x{th}")
        except Exception as exc:
            issues.append(f"unreadable:{exc}"[:80])
    else:
        issues.append("missing_or_tiny_first_frame")

    cx = action_complexity(shot)
    if not cx.get("ok"):
        issues.append("action_complexity_high:" + ",".join(cx.get("reasons") or []))

    sid = project_style_id(proj or {})
    meta = dict(meta or {})
    meta_style = str(meta.get("style") or "").strip()
    if meta_style and meta_style != sid and sid not in meta_style:
        # anime_90s vs anime soft-ok; live mismatch hard
        if not (sid.startswith("anime") and meta_style.startswith("anime")):
            issues.append(f"style_mismatch meta={meta_style} project={sid}")

    # 高风险特写：禁直锁；须写特写时长、口型后处理、眨眼处理
    cu = classify_closeup(shot)
    high_risk = bool(cu.get("is_closeup")) and (
        cu.get("mouth_closeup") or cu.get("blink_shot") or not cx.get("ok")
    )
    if high_risk:
        if not (shot or {}).get("closeup_sec"):
            issues.append("closeup_missing_closeup_sec")
        if not str((shot or {}).get("lip_post") or (shot or {}).get("lip_plan") or "").strip():
            issues.append("closeup_missing_lip_post")
        if cu.get("blink_shot") and not str((shot or {}).get("blink_plan") or "").strip():
            issues.append("closeup_missing_blink_plan")
        if (shot or {}).get("direct_lock") or (meta or {}).get("direct_lock"):
            issues.append("closeup_ban_direct_lock")

    simplify = (
        "simplify first frame: fewer subjects, static camera, clear facing/pose, "
        f"exact size {tw}x{th}, single decisive beat"
        + (
            "; use closed-mouth open-eye closeup master; declare lip_post+blink_plan"
            if high_risk
            else ""
        )
    )
    return {
        "pass": not issues,
        "issues": issues,
        "ltx_size": [tw, th],
        "actual_size": list(actual),
        "action": cx,
        "style": sid,
        "closeup": cu,
        "high_risk_closeup": high_risk,
        "simplify_hint": simplify,
        "max_flux_retries": 2,
    }


def simplify_shot_for_retry(shot: dict, *, attempt: int = 1) -> dict:
    """失败回 Flux：降复杂度 / 拆意图（≤2 轮）。"""
    sh = dict(shot or {})
    attempt = max(1, int(attempt))
    # 轮1：静态+近景；轮2：单人+极简动作
    sh["suggested_move"] = "static"
    sh["movement"] = "static"
    if isinstance(sh.get("camera"), dict):
        cam = dict(sh["camera"])
        cam["move"] = "static"
        cam["intensity"] = 0.15
        sh["camera"] = cam
    if attempt >= 1:
        sh["framing"] = sh.get("framing") if attempt == 1 and sh.get("framing") else "近景"
    if attempt >= 2:
        cast = list(sh.get("cast") or [])
        if len(cast) > 1:
            sh["cast"] = cast[:1]
        vis = str(sh.get("visual") or sh.get("prompt") or "")
        sh["visual"] = (vis.split("。")[0] or vis)[:120] + " · 单人静态首帧"
        sh["prompt"] = sh["visual"]
        sh["action"] = "站定对白前一刻"
    sh["_first_frame_retry"] = attempt
    return sh

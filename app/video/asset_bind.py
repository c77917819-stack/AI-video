"""选材对镜：分镜/成片强制绑定素材库定妆 face_id + 场景 BG。

支持：
- 画面文案 @角色名 / @场景:地点 / @BG:地点
- 无 @ 时按 shot.cast + location/bg_key 自动 resolve
- 缺定妆图或 BG 文件 → missing 列表（pipeline 先补锁再出图）
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

# @赵刚  @李明
_AT_NAME = re.compile(r"@([^\s@#，,。.：:（）()]{1,32})")
# @场景:会议室  @BG:办公区  @bg：家中
_AT_BG = re.compile(r"@(?:场景|BG|bg|背景)[:：]\s*([^\s@#，,。.]{1,48})")


def parse_asset_mentions(text: str) -> dict[str, Any]:
    raw = str(text or "")
    bgs = [m.group(1).strip() for m in _AT_BG.finditer(raw) if m.group(1).strip()]
    # strip bg mentions before scanning cast names
    scrubbed = _AT_BG.sub(" ", raw)
    names: list[str] = []
    for m in _AT_NAME.finditer(scrubbed):
        n = m.group(1).strip()
        if not n or n in {"场景", "BG", "bg", "背景"}:
            continue
        if n not in names:
            names.append(n)
    return {"cast": names, "bg_keys": list(dict.fromkeys(bgs)), "raw": raw[:500]}


def _char_index(locks: dict) -> dict[str, dict]:
    chars: dict[str, dict] = {}
    for c in locks.get("characters") or []:
        name = (c.get("name") or "").strip()
        if name:
            chars[name] = c
        for a in c.get("aliases") or []:
            if a:
                chars[str(a)] = c
    return chars


def _resolve_bg_rel(
    *,
    key: str,
    bg_library: dict,
    locks: dict,
    shot: dict,
) -> str:
    from app.video import crew as crew_mod

    k = crew_mod.normalize_bg_key(key) if key else ""
    lib = dict(bg_library or {})
    if k and lib.get(k):
        return str(lib[k])
    # fuzzy stem match
    if k:
        for lk, rel in lib.items():
            if k in str(lk) or str(lk) in k:
                return str(rel)
    # locations lock
    for loc in locks.get("locations") or []:
        ln = str(loc.get("name") or loc.get("bg_key") or "")
        if key and (key in ln or ln in key):
            if loc.get("ref_image"):
                return str(loc["ref_image"])
            if loc.get("bg_image"):
                return str(loc["bg_image"])
    # already on shot
    return str(shot.get("bg_image") or "").strip()


def _ref_exists(video_root: Path | None, rel: str) -> bool:
    if not rel:
        return False
    p = Path(rel)
    if not p.is_absolute():
        if video_root is None:
            return True  # defer disk check
        p = video_root / rel
    try:
        return p.is_file() and p.stat().st_size > 800
    except OSError:
        return False


def bind_shot_assets(
    shot: dict,
    locks: dict,
    bg_library: dict | None = None,
    *,
    video_root: Path | str | None = None,
    text: str | None = None,
) -> dict[str, Any]:
    """Resolve cast face_id + scene BG onto shot. Mutates shot cast/location/bg_image."""
    root = Path(video_root) if video_root else None
    blob = text if text is not None else " ".join(
        str(shot.get(k) or "") for k in ("visual", "prompt", "framing", "action", "dialogue")
    )
    mentions = parse_asset_mentions(blob)
    chars = _char_index(locks)

    cast = list(shot.get("cast") or [])
    for n in mentions.get("cast") or []:
        if n not in cast:
            cast.append(n)
    if not cast and chars:
        # unnamed → primary
        cast = [next(iter({c.get("name") for c in (locks.get("characters") or []) if c.get("name")}))]
    shot["cast"] = cast

    bg_keys = list(mentions.get("bg_keys") or [])
    loc = str(shot.get("location") or shot.get("bg_key") or "").strip()
    if bg_keys:
        loc = bg_keys[0]
        shot["location"] = loc
        shot["bg_key"] = loc
    bg_rel = _resolve_bg_rel(key=loc, bg_library=bg_library or {}, locks=locks, shot=shot)
    if bg_rel:
        shot["bg_image"] = bg_rel

    from app.video.gates import (
        asset_version,
        ltx_input_size,
        mint_face_id,
        normalize_closeup_fields,
    )

    style_hint = str((locks.get("style") or {}).get("visual_style") or "")
    normalize_closeup_fields(shot, style=style_hint)

    bound: list[dict] = []
    missing_cast: list[dict] = []
    for name in cast:
        ch = chars.get(name) or next(
            (c for n, c in chars.items() if name in n or n in name), None
        )
        if not ch:
            missing_cast.append({"name": name, "reason": "no_character_lock"})
            continue
        face_id = mint_face_id(ch.get("name") or name, ch.get("face_id"))
        from app.video.cast_pack import pick_refs_for_shot, sync_asset_pack

        ch = sync_asset_pack(dict(ch), root)
        ep_i = int(shot.get("episode") or shot.get("episode_index") or 1)
        picked = pick_refs_for_shot(ch, shot, vroot=root, episode_index=ep_i)
        refs = list(ch.get("ref_images") or [])
        master = str(
            picked.get("shot_ref")
            or ch.get("master_ref")
            or (refs[0] if refs else "")
            or ""
        )
        faceid_ref = str(picked.get("faceid_ref") or master)
        wardrobe_id = str(picked.get("wardrobe_id") or shot.get("wardrobe_id") or "")
        wardrobe_ref = str(picked.get("wardrobe_ref") or shot.get("wardrobe_ref") or "")
        good = [r for r in refs if _ref_exists(root, str(r))]
        if master and master not in good and _ref_exists(root, master):
            good.insert(0, master)
        if faceid_ref and faceid_ref not in good and _ref_exists(root, faceid_ref):
            good.insert(0, faceid_ref)
        if not good:
            missing_cast.append(
                {"name": ch.get("name") or name, "reason": "no_ref_image", "face_id": face_id}
            )
            continue
        # densify dual-ids on shot for downstream
        if face_id:
            shot.setdefault("face_id", face_id)
        if wardrobe_id:
            shot["wardrobe_id"] = wardrobe_id
        if wardrobe_ref:
            shot["wardrobe_ref"] = wardrobe_ref
        ver = (
            ch.get("face_id_version")
            or asset_version(faceid_ref or master or good[0], video_root=root)
            or "v0"
        )
        bound.append(
            {
                "name": ch.get("name") or name,
                "face_id": face_id,
                "master_ref": master or good[0],
                "faceid_ref": faceid_ref or master or good[0],
                "wardrobe_id": wardrobe_id,
                "wardrobe_ref": wardrobe_ref,
                "shot_slot": picked.get("slot") or "face",
                "ref_images": good,
                "asset_version": ver,
                "face_id_mechanism": ch.get("face_id_mechanism") or "ip_adapter",
            }
        )

    missing_bg: list[dict] = []
    bg_ver = ""
    if not loc:
        missing_bg.append({"reason": "no_location"})
    elif not bg_rel or (root is not None and not _ref_exists(root, bg_rel)):
        missing_bg.append({"location": loc, "reason": "no_bg_file", "bg_image": bg_rel or ""})
    else:
        bg_ver = asset_version(bg_rel, video_root=root) or "v0"
        shot["bg_asset_version"] = bg_ver

    ltx_w, ltx_h = ltx_input_size()
    aspect = str(
        (locks.get("style") or {}).get("aspect")
        or shot.get("aspect")
        or "16:9"
    )
    ok = (not missing_cast) and bool(bound) and (not missing_bg)
    # 写回 shot 便于分镜/成片读版本
    shot["asset_versions"] = {
        "cast": {b["face_id"]: b.get("asset_version") for b in bound},
        "wardrobe": {b.get("wardrobe_id"): b.get("wardrobe_ref") for b in bound if b.get("wardrobe_id")},
        "bg": bg_ver,
        "aspect": aspect,
        "ltx_input": f"{ltx_w}x{ltx_h}",
    }
    return {
        "ok": ok,
        "mentions": mentions,
        "cast": cast,
        "bound": bound,
        "face_ids": [b["face_id"] for b in bound],
        "wardrobe_ids": [b.get("wardrobe_id") for b in bound if b.get("wardrobe_id")],
        "asset_versions": shot["asset_versions"],
        "bg_image": bg_rel,
        "bg_asset_version": bg_ver,
        "location": loc,
        "aspect": aspect,
        "ltx_input": f"{ltx_w}x{ltx_h}",
        "blink_shot": bool(shot.get("blink_shot")),
        "mouth_closeup": bool(shot.get("mouth_closeup")),
        "lip_plan": shot.get("lip_plan") or "",
        "is_closeup": bool(shot.get("is_closeup")),
        "missing_cast": missing_cast,
        "missing_bg": missing_bg,
        "policy": "asset_bind_strict",
        "note": "分镜/成片须引用素材库 face_id+wardrobe_id(双绑)+场景 BG；缺则先补锁入库",
    }


def format_bind_hint(bind: dict) -> str:
    faces = ",".join(bind.get("face_ids") or []) or "—"
    vers = bind.get("asset_versions") or {}
    cast_v = vers.get("cast") if isinstance(vers.get("cast"), dict) else {}
    vbits = ",".join(f"{k}:{v}" for k, v in list(cast_v.items())[:4]) or "—"
    bg = bind.get("bg_image") or "—"
    bg_v = bind.get("bg_asset_version") or vers.get("bg") or "—"
    loc = bind.get("location") or "—"
    ltx = bind.get("ltx_input") or vers.get("ltx_input") or "—"
    lip = bind.get("lip_plan") or "—"
    flags = []
    if bind.get("mouth_closeup"):
        flags.append("嘴CU")
    if bind.get("blink_shot"):
        flags.append("眨眼")
    if bind.get("is_closeup"):
        flags.append("CU")
    flag_s = "/".join(flags) or "—"
    return (
        f"对镜 face_ids=[{faces}] ver=[{vbits}] BG={bg}@{bg_v} loc={loc} "
        f"LTX={ltx} 口型={lip} {flag_s}"
    )


# --- assemble / 失败可重渲闸 ---

_BANNED_PROVIDERS = {
    "placeholder",
    "ffmpeg_kenburns",
    "kenburns",
    "flux-first-placeholder",
    "sdxl-fallback-placeholder",
}
_BANNED_I2V = {
    "fallback_kenburns",
    "kenburns",
    "placeholder",
}


def _meta_blob(clip: dict | None = None, meta: dict | None = None) -> dict:
    if meta is not None:
        return dict(meta or {})
    cl = clip or {}
    assets = cl.get("assets") or {}
    out = dict(assets.get("render_meta") or {})
    if not out and isinstance(cl.get("meta"), dict):
        out = dict(cl.get("meta") or {})
    return out


def is_banned_assemble_clip(
    clip: dict | None = None,
    *,
    meta: dict | None = None,
    clip_json: dict | None = None,
) -> tuple[bool, str]:
    """合集禁止合入：kenburns / 占位 / 明确失败或 needs_rerender。"""
    cl = clip or {}
    if cl.get("needs_rerender"):
        return True, str(cl.get("needs_rerender_reason") or "needs_rerender")
    st = str(cl.get("status") or "")
    if st in {"render_failed", "clip_rejected", "face_lock_missing"}:
        return True, f"status={st}"
    blob = {**_meta_blob(cl, meta), **dict(clip_json or {})}
    if blob.get("ok") is False:
        return True, str(blob.get("error") or blob.get("error_message") or "ok=false")
    prov = str(blob.get("provider") or cl.get("provider") or "").strip().lower()
    i2v = str(blob.get("i2v") or "").strip().lower()
    eng = str(blob.get("video_engine") or "").strip().lower()
    for token in (prov, i2v, eng):
        if not token:
            continue
        if token in _BANNED_PROVIDERS or token in _BANNED_I2V:
            return True, f"banned={token}"
        if "kenburns" in token or token.startswith("placeholder") or "placeholder" in token:
            return True, f"banned={token}"
    return False, ""


def mark_needs_rerender(clip: dict, *, reason: str, meta: dict | None = None) -> dict:
    """失败勿静默占位：打可重渲标记，并降级出片状态。"""
    cl = clip
    reason_s = str(reason or "needs_rerender")[:400]
    cl["needs_rerender"] = True
    cl["needs_rerender_reason"] = reason_s
    if meta is not None:
        cl.setdefault("assets", {})["render_meta"] = dict(meta)
    st = str(cl.get("status") or "")
    if st in {"approved", "assembled", "done", "rendered"}:
        cl["status"] = "needs_rerender"
    elif not st or st in {"ready", "planned"}:
        cl["status"] = "needs_rerender"
    return cl


def load_clip_side_meta(clip_mp4: Path | None) -> dict:
    """读 clip.mp4 旁路 clip.json（旧 KenBurns 落盘）。"""
    if not clip_mp4:
        return {}
    side = Path(clip_mp4).with_suffix(".json")
    if not side.is_file():
        return {}
    try:
        import json

        data = json.loads(side.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}

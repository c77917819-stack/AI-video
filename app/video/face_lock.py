"""Character face lock: refs + IP-Adapter binding + hard consistency gate."""

from __future__ import annotations

from typing import Any


DEFAULT_CLIP_SEC = 10.0
CLIP_SEC_MIN = 8.0
CLIP_SEC_MAX = 12.0
FACE_FAIL_LIMIT = 2  # consecutive face fails → pause that clip (red)


def normalize_clip_sec(value: Any, default: float = DEFAULT_CLIP_SEC) -> float:
    try:
        sec = float(value)
    except (TypeError, ValueError):
        sec = default
    if sec <= 0:
        sec = default
    # MVP：单片约 10 秒；允许小幅浮动
    return max(CLIP_SEC_MIN, min(CLIP_SEC_MAX, sec if abs(sec - default) <= 4 else default))


def ensure_character_face_lock(ch: dict) -> dict:
    """Force face-lock fields on a character lock entry."""
    from app.video.gates import apply_face_id_mechanism, asset_version, mint_face_id
    from app.video.face_weights import (
        REF_ONLY_WEIGHT_DEFAULT,
        clamp_ref_only,
        default_ip_adapter,
    )

    name = (ch.get("name") or "主角").strip() or "主角"
    face_id = mint_face_id(name, ch.get("face_id"))
    refs = list(ch.get("ref_images") or [])
    do_not = list(ch.get("do_not") or [])
    for rule in ("随意改脸", "换脸", "换发型到无法辨认", "换发型串人", "复用他人参考图", "换种族外貌", "改性别漂移"):
        if rule not in do_not:
            do_not.append(rule)
    ch.update(
        {
            "name": name,
            "face_id": face_id,
            "ref_images": refs,
            "do_not": do_not,
        }
    )
    # 显式 face_id 机制：母版+IP-Adapter（默认）/ LoRA（配置可切）
    apply_face_id_mechanism(ch, style=ch.get("style"))
    ip = dict(ch.get("ip_adapter") or {})
    base = default_ip_adapter(faceid_ready=bool(ip.get("faceid_enabled")))
    for k, v in base.items():
        ip.setdefault(k, v)
    # 旧 0.85 等偏高值夹回 ReferenceOnly 区间
    ip["weight"] = clamp_ref_only(ip.get("weight") or ip.get("ref_only_weight") or REF_ONLY_WEIGHT_DEFAULT)
    ip["ref_only_weight"] = clamp_ref_only(ip.get("ref_only_weight") or ip["weight"])
    if ch.get("face_id_mechanism") != "lora":
        ip["model"] = ip.get("model") or "ip-adapter-plus-face"
    ch["ip_adapter"] = ip
    ch["face_lock"] = True
    if ch.get("master_ref") and not ch.get("face_id_version"):
        ch["face_id_version"] = asset_version(ch["master_ref"]) or "v0-pending"
    if ch.get("gender") or ch.get("age") or ch.get("hair"):
        ch["traits_locked"] = True
    return ch


def harden_locks(locks: dict) -> dict:
    from app.video.voice_cast import assign_voices_to_locks

    style = dict(locks.get("style") or {})
    # keep confirmed aspect/style if already set (do not force 16:9)
    style.setdefault("aspect", "16:9")
    style.setdefault("face_lock_policy", "strict")
    style.setdefault("ip_adapter_required", True)
    from app.video.novel_cast import apply_body_lock_fields

    chars = [
        apply_body_lock_fields(ensure_character_face_lock(dict(c)))
        for c in (locks.get("characters") or [])
    ]
    if not chars:
        chars = [
            apply_body_lock_fields(
                ensure_character_face_lock({"name": "主角", "ref_prompt": "protagonist face sheet"})
            )
        ]
    locks["style"] = style
    locks["characters"] = chars
    locks.setdefault("locations", locks.get("locations") or [])
    try:
        from app.video.flux_prompt import prune_placeholder_location_locks

        locks = prune_placeholder_location_locks(locks)
    except Exception:
        pass
    # 一人一声：edge-tts 声线写入 locks（全片一致）
    locks = assign_voices_to_locks(locks)
    return locks


def resolve_cast_refs(shot: dict, locks: dict, *, video_root: Any = None) -> dict[str, Any]:
    """Map shot.cast names → character lock + ref paths. Missing ref = hard fail later.

    Picks album slot by shot framing (closeup→face, mid→side, wide→fullbody).
    FaceID always stays on the face master; shot_ref may be another pack slot.
    """
    from pathlib import Path

    from app.video.cast_pack import pick_refs_for_shot, sync_asset_pack

    chars = {c.get("name"): c for c in (locks.get("characters") or []) if c.get("name")}
    # also index aliases
    for c in locks.get("characters") or []:
        for a in c.get("aliases") or []:
            if a:
                chars[str(a)] = c
    style = locks.get("style") or {}
    vs = str(style.get("visual_style") or style.get("style") or "")
    anime_prompt_lock = (
        vs in {"anime", "anime_90s", "comic", "ink"}
        or bool(style.get("forbid_sdxl"))
        or str(style.get("cast_engine") or "").startswith("flux-anime")
    )
    cast = list(shot.get("cast") or [])
    if not cast and chars:
        # unnamed shot still binds primary face to avoid drift
        cast = [next(iter({c.get("name") for c in (locks.get("characters") or []) if c.get("name")}))]
    vroot = Path(video_root) if video_root else None
    bound = []
    missing = []
    for name in cast:
        ch = chars.get(name)
        if not ch:
            # fuzzy: substring
            ch = next((c for n, c in chars.items() if name in n or n in name), None)
        if not ch:
            missing.append({"name": name, "reason": "no_character_lock"})
            continue
        ch = sync_asset_pack(dict(ch), vroot)
        picked = pick_refs_for_shot(ch, shot, vroot=vroot)
        refs = list(ch.get("ref_images") or [])
        if not refs and not picked.get("shot_ref"):
            missing.append({"name": name, "reason": "no_ref_image", "face_id": ch.get("face_id")})
            continue
        # 母版未锁定 → 不可进对镜（须在定妆卡点「锁定母版」）
        if not bool(ch.get("master_locked")):
            missing.append(
                {
                    "name": name,
                    "reason": "master_not_locked",
                    "face_id": ch.get("face_id"),
                }
            )
            continue
        ip = ch.get("ip_adapter") or {}
        # 二次元走 Flux prompt-lock：定妆 PNG + face_id 即可，不要求 SDXL IP enabled
        if not ip.get("enabled", True) and not anime_prompt_lock:
            missing.append({"name": name, "reason": "ip_adapter_disabled", "face_id": ch.get("face_id")})
            continue
        from app.video.novel_cast import (
            apply_body_lock_fields,
            height_cm_of,
            normalize_wardrobe_mode,
            wardrobe_for_episode,
            wardrobe_sets_of,
        )

        ch_body = apply_body_lock_fields(dict(ch))
        shot_ref = picked.get("shot_ref") or ch.get("master_ref") or (refs[0] if refs else "")
        faceid_ref = picked.get("faceid_ref") or ch.get("master_ref") or shot_ref
        wardrobe_id = str(
            picked.get("wardrobe_id") or shot.get("wardrobe_id") or ch.get("wardrobe_id") or ""
        )
        wardrobe_ref = str(picked.get("wardrobe_ref") or shot.get("wardrobe_ref") or "")
        bound.append(
            {
                "name": ch.get("name") or name,
                "face_id": ch.get("face_id"),
                # Visual / IP first-frame: shot-type slot; FaceID crop: face master
                "master_ref": shot_ref,
                "faceid_ref": faceid_ref,
                "shot_slot": picked.get("slot") or "face",
                "wanted_slot": picked.get("wanted_slot") or "face",
                "asset_pack": picked.get("asset_pack") or ch.get("asset_pack") or {},
                "wardrobe_id": wardrobe_id,
                "wardrobe_ref": wardrobe_ref,
                "wardrobe_label": picked.get("wardrobe_label") or "",
                "wardrobe_assets": picked.get("wardrobe_assets") or ch.get("wardrobe_assets") or [],
                "master_locked": True,
                "ref_images": refs or ([shot_ref] if shot_ref else []),
                "asset_version": ch.get("face_id_version") or "",
                "face_id_mechanism": ch.get("face_id_mechanism") or "ip_adapter",
                "ip_adapter": ip,
                "height_cm": height_cm_of(ch_body),
                "wardrobe_mode": normalize_wardrobe_mode(ch_body.get("wardrobe_mode")),
                "wardrobe_sets": wardrobe_sets_of(ch_body),
                "wardrobe": wardrobe_for_episode(ch_body, episode_index=1),
            }
        )
    return {
        "cast": cast,
        "bound": bound,
        "missing": missing,
        "style_seed": (locks.get("style") or {}).get("seed") or "",
        "face_lock_policy": (locks.get("style") or {}).get("face_lock_policy") or "strict",
        "anime_prompt_lock": anime_prompt_lock,
    }


def ensure_all_cast_locked(locks: dict, cast_names: list[str]) -> dict:
    """Guarantee every cast name has a face-locked character entry (before refs are generated)."""
    locks = harden_locks(locks)
    existing = {c.get("name"): c for c in locks.get("characters") or [] if c.get("name")}
    for a in list(existing.values()):
        for al in a.get("aliases") or []:
            existing[str(al)] = a
    added = []
    for name in cast_names:
        if not name or name in existing:
            continue
        # fuzzy already covered via existing aliases
        if any(name in n or n in name for n in existing):
            continue
        ch = ensure_character_face_lock(
            {
                "name": name,
                "face_id": f"face_{name}",
                "ref_prompt": (
                    f"solo character face reference sheet of {name}, "
                    "distinct unique face, do not reuse another character, consistent identity"
                ),
                "do_not": ["随意改脸", "换脸", "换发型串人", "复用他人参考图"],
                "ip_adapter": default_ip_adapter(),
            }
        )
        locks.setdefault("characters", []).append(ch)
        existing[name] = ch
        added.append(name)
    locks["_auto_cast_added"] = added
    return locks


def face_gate(
    *,
    binding: dict,
    asset_meta: dict | None = None,
    provider: str = "placeholder",
    kind: str = "image",
) -> dict:
    """
    Hard face-consistency gate.
    - Always fail if cast refs / IP-Adapter binding missing.
    - Placeholder: pass only when binding complete and meta records face_ids.
    - Real providers: also require face_match >= threshold when present.
    """
    missing = list(binding.get("missing") or [])
    bound = list(binding.get("bound") or [])
    notes = []
    if not bound:
        return {
            "pass": False,
            "face_ok": False,
            "reason": "no_face_binding",
            "notes": "无人脸参考绑定，禁止出片（防变脸）",
            "missing": missing,
        }
    if missing:
        return {
            "pass": False,
            "face_ok": False,
            "reason": "incomplete_face_refs",
            "notes": "角色缺少参考图或 IP-Adapter：" + ", ".join(
                f"{m.get('name')}({m.get('reason')})" for m in missing
            ),
            "missing": missing,
        }

    meta = asset_meta or {}
    used_ids = set(meta.get("face_ids") or [])
    required = {b["face_id"] for b in bound if b.get("face_id")}
    style_token = str(
        meta.get("style")
        or meta.get("visual_style")
        or meta.get("face_lock_mode")
        or ""
    ).strip()
    # 二次元：prompt 锁脸，不经 SDXL IP；成片 meta 常缺 face_ids/style（只写在分镜 meta）→ 仍放行
    anime_prompt = (
        str(meta.get("face_lock_mode") or "") == "anime_prompt"
        or style_token in {"anime", "anime_90s", "comic", "ink", "anime_prompt"}
        or bool((meta.get("ip_adapter") or {}).get("anime_skip_sdxl_ip"))
        or bool(meta.get("anime_mode") or meta.get("forbid_sdxl"))
        or str(meta.get("cast_engine") or "").startswith("flux-anime")
    )
    if anime_prompt:
        # 二次元仍要「全员 face_id 已写入 meta」——放行的是 IP/相似度，不是缺人
        if required and not required.issubset(used_ids):
            return {
                "pass": False,
                "face_ok": False,
                "reason": "face_ids_not_applied",
                "notes": f"二次元分镜未写入全员 face_id：需要 {sorted(required)}，实际 {sorted(used_ids)}",
                "missing": [],
                "face_lock_mode": "anime_prompt",
            }
        prov_l = f"{provider} {meta.get('provider') or ''}".lower()
        if "placeholder" in prov_l:
            return {
                "pass": False,
                "face_ok": False,
                "reason": "placeholder_face_lock",
                "notes": f"占位图不能当作定妆锁脸（provider={provider or meta.get('provider')}），须 Flux 重画",
                "missing": [],
                "face_lock_mode": "anime_prompt",
            }
        notes.append(f"{kind} 二次元 prompt 锁脸放行 · {len(bound)} 角色 · provider={provider}")
        return {
            "pass": True,
            "face_ok": True,
            "reason": "anime_prompt_ok",
            "notes": "；".join(notes),
            "missing": [],
            "face_ids": sorted(required) or sorted(used_ids),
            "face_lock_mode": "anime_prompt",
        }
    if required and not required.issubset(used_ids):
        return {
            "pass": False,
            "face_ok": False,
            "reason": "face_ids_not_applied",
            "notes": f"生图未强制使用角色 face_id：需要 {sorted(required)}，实际 {sorted(used_ids)}",
            "missing": [],
        }
    if not meta.get("ip_adapter_applied"):
        return {
            "pass": False,
            "face_ok": False,
            "reason": "ip_adapter_not_applied",
            "notes": "未启用 IP-Adapter/FaceID 锁脸，禁止通过",
            "missing": [],
        }

    # Real vision / face-match score when provider supplies it
    score = meta.get("face_match")
    if score is not None:
        try:
            from app.video.face_weights import FACE_MATCH_RETRY

            # 用户口径 <70 分重生；硬闸取 max(0.70, 0.72) 中的严者 → 0.70 对齐百分制 70
            thr = max(0.70, float(FACE_MATCH_RETRY))
            if float(score) < thr:
                return {
                    "pass": False,
                    "face_ok": False,
                    "reason": "face_match_low",
                    "notes": f"脸相似度 {score} < {thr}（质检<{int(thr*100)}重生），判定变脸，本片重跑",
                    "missing": [],
                    "face_match": float(score),
                    "quality_score": round(float(score) * 100),
                }
        except (TypeError, ValueError):
            notes.append("face_match 无效")

    notes.append(f"{kind} 锁脸通过 · {len(bound)} 角色 · provider={provider}")
    return {
        "pass": True,
        "face_ok": True,
        "reason": "ok",
        "notes": "；".join(notes),
        "missing": [],
        "face_ids": sorted(required),
    }

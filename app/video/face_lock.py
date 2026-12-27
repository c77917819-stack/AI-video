"""Character face lock: refs + IP-Adapter binding + hard consistency gate."""

from __future__ import annotations

from typing import Any

from app.video.face_weights import default_ip_adapter


# 单镜 3–5 秒（2 分钟一集约 20–40 条；不硬做长镜头，H3 长镜易脸崩/动作发软）。
DEFAULT_CLIP_SEC = 4.0
CLIP_SEC_MIN = 3.0
CLIP_SEC_MAX = 5.0
FACE_FAIL_LIMIT = 2  # consecutive face fails → pause that clip (red)


def normalize_clip_sec(value: Any, default: float = DEFAULT_CLIP_SEC) -> float:
    try:
        sec = float(value)
    except (TypeError, ValueError):
        sec = default
    if sec <= 0:
        sec = default
    # 单镜强制夹在 3–5 秒；旧数据里的长镜头压到 5 秒
    return max(CLIP_SEC_MIN, min(CLIP_SEC_MAX, sec))


def ensure_character_face_lock(ch: dict) -> dict:
    """Force face-lock fields on a character lock entry."""
    name = (ch.get("name") or "主角").strip() or "主角"
    face_id = str(ch.get("face_id") or "") or f"face_{name}"
    # never allow shared placeholders like face_xxx (causes gender/hair bleed)
    if ("xxx" in face_id.lower()) or face_id in {"face_", "face"} or not face_id.startswith("face_"):
        face_id = f"face_{name}"
    elif not ch.get("face_id_locked") and face_id != f"face_{name}" and not face_id.endswith(name):
        # 故事设定库锁定的原 face_id（已有定妆图）不再改名
        face_id = f"face_{name}"
    refs = list(ch.get("ref_images") or [])
    do_not = list(ch.get("do_not") or [])
    for rule in ("随意改脸", "换脸", "换发型到无法辨认", "换发型串人", "复用他人参考图", "换种族外貌", "改性别漂移"):
        if rule not in do_not:
            do_not.append(rule)
    from app.video.face_weights import (
        REF_ONLY_WEIGHT_DEFAULT,
        clamp_ref_only,
        default_ip_adapter,
    )

    ip = dict(ch.get("ip_adapter") or {})
    base = default_ip_adapter(faceid_ready=bool(ip.get("faceid_enabled")))
    for k, v in base.items():
        ip.setdefault(k, v)
    # 旧 0.85 等偏高值夹回 ReferenceOnly 区间
    ip["weight"] = clamp_ref_only(ip.get("weight") or ip.get("ref_only_weight") or REF_ONLY_WEIGHT_DEFAULT)
    ip["ref_only_weight"] = clamp_ref_only(ip.get("ref_only_weight") or ip["weight"])
    ip["model"] = ip.get("model") or "ip-adapter-sdxl"  # vit-h RefOnly；FaceID 另层
    # 模块二：定妆多角度槽位 + LoRA 挂载点（可空，UI/上传后续填）
    ref_slots = dict(ch.get("ref_slots") or {})
    for slot in ("frontal", "side", "full_body", "expression"):
        ref_slots.setdefault(slot, list(ref_slots.get(slot) or ([] if slot != "frontal" else list(refs))))
    if refs and not ref_slots.get("frontal"):
        ref_slots["frontal"] = list(refs)
    clothing_ids = list(ch.get("clothing_ids") or [])
    if ch.get("clothing") and ch.get("clothing") not in clothing_ids:
        clothing_ids.append(str(ch.get("clothing")))
    ch.update(
        {
            "name": name,
            "face_id": face_id,
            "ref_images": refs,
            "ref_slots": ref_slots,
            "lora_path": ch.get("lora_path") or None,
            "clothing_ids": clothing_ids,
            "do_not": do_not,
            "ip_adapter": ip,
            "face_lock": True,
        }
    )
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
    chars = [ensure_character_face_lock(dict(c)) for c in (locks.get("characters") or [])]
    if not chars:
        chars = [ensure_character_face_lock({"name": "主角", "ref_prompt": "protagonist face sheet"})]
    # ASCII keys for backends/prompts; UI still shows Chinese name / face_id label
    for i, ch in enumerate(chars, start=1):
        ch.setdefault("face_key", f"face_id_{i:03d}")
        ch["face_key"] = str(ch.get("face_key") or f"face_id_{i:03d}")
    locs = list(locks.get("locations") or [])
    for i, loc in enumerate(locs, start=1):
        if isinstance(loc, dict):
            loc.setdefault("scene_key", f"scene_id_{i:03d}")
            loc["scene_key"] = str(loc.get("scene_key") or f"scene_id_{i:03d}")
    locks["style"] = style
    locks["characters"] = chars
    locks["locations"] = locs
    # 一人一声：edge-tts 声线写入 locks（全片一致）
    locks = assign_voices_to_locks(locks)
    return locks


def resolve_cast_refs(shot: dict, locks: dict) -> dict[str, Any]:
    """Map shot.cast names → character lock + ref paths. Missing ref = hard fail later."""
    chars = {c.get("name"): c for c in (locks.get("characters") or []) if c.get("name")}
    # also index aliases
    for c in locks.get("characters") or []:
        for a in c.get("aliases") or []:
            if a:
                chars[str(a)] = c
    cast = list(shot.get("cast") or [])
    if not cast and chars:
        # unnamed shot still binds primary face to avoid drift
        cast = [next(iter({c.get("name") for c in (locks.get("characters") or []) if c.get("name")}))]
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
        refs = list(ch.get("ref_images") or [])
        if not refs:
            missing.append({"name": name, "reason": "no_ref_image", "face_id": ch.get("face_id")})
            continue
        ip = ch.get("ip_adapter") or {}
        if not ip.get("enabled", True):
            missing.append({"name": name, "reason": "ip_adapter_disabled", "face_id": ch.get("face_id")})
            continue
        bound.append(
            {
                "name": ch.get("name") or name,
                "face_id": ch.get("face_id"),
                "ref_images": refs,
                "ip_adapter": ip,
            }
        )
    return {
        "cast": cast,
        "bound": bound,
        "missing": missing,
        "style_seed": (locks.get("style") or {}).get("seed") or "",
        "face_lock_policy": (locks.get("style") or {}).get("face_lock_policy") or "strict",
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
                    f"clean front-facing head-and-shoulders face reference portrait of {name}, "
                    "one face only, centered symmetric frontal face, "
                    "distinct unique face, do not reuse another character, consistent identity, "
                    "no multiple views, no collage, no text"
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
            # 线上图片兜底（MiniMax-H3-Image 多参考图 + ReActor）允许降到首帧身份硬闸 0.55：
            # 参考图/换脸已按 cast 全员锁定且 identity_gate 全过，侧脸/小脸不因 0.70 误杀。
            if meta.get("api_image_fallback") and meta.get("ip_adapter_model"):
                thr = min(thr, 0.55)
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

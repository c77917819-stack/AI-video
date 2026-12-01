"""Cast asset pack: face+side+fullbody + wardrobe clothing refs; shot pick; FaceID+wardrobe dual bind."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

ASSET_SLOTS: tuple[str, ...] = ("face", "side", "fullbody")

SLOT_LABELS: dict[str, str] = {
    "face": "正面",
    "side": "侧面",
    "fullbody": "全身",
}

# Wardrobe image slots are dynamic (w0..wn) — clothing refs, not text-only.

# Framing cues → slot (FaceID always stays on face master)
_CLOSEUP = re.compile(r"特写|近景|大特|close[\s-]?up|closeup|ecu|cu\b|head[\s-]?shot|face", re.I)
_FULL = re.compile(
    r"全身|远景|全景|大远|wide|full[\s-]?body|fullbody|establishing|long[\s-]?shot|\bls\b",
    re.I,
)
_MEDIUM = re.compile(r"中景|半身|中近|腰上|medium|bust|cowboy|three[\s-]?quarter|¾|3/4", re.I)

SLOT_PROMPT: dict[str, str] = {
    "face": (
        "front facing head-and-shoulders portrait, closed mouth, lips sealed, "
        "neutral expression, eyes open looking at camera, "
        "simple solid grey background, flat even studio lighting, identity reference sheet, "
        "no Chinese text, no watermark, no caption"
    ),
    "side": (
        "three-quarter side view head-and-shoulders portrait, ~45 degree profile angle, "
        "face turned away from camera, ear and cheek visible, same face identity, closed mouth, eyes open, "
        "simple solid grey background, flat even studio lighting, identity turnaround ref, "
        "no Chinese text, no watermark, no caption"
    ),
    "fullbody": (
        "FULL BODY standing character design sheet, entire figure head-to-toe in frame, "
        "feet and shoes visible, front view, not a closeup, not a bust shot, not head-and-shoulders, "
        "clean silhouette, same face identity and wardrobe, plain grey backdrop, "
        "proportions locked, no Chinese text, no watermark, no caption, no title overlay"
    ),
}


def normalize_slot(slot: str | None = None) -> str:
    raw = (slot or "face").strip().lower()
    aliases = {
        "正面": "face",
        "脸": "face",
        "头肩": "face",
        "front": "face",
        "侧面": "side",
        "侧": "side",
        "profile": "side",
        "3/4": "side",
        "three_quarter": "side",
        "全身": "fullbody",
        "立绘": "fullbody",
        "full": "fullbody",
        "full_body": "fullbody",
        "body": "fullbody",
        "服装": "wardrobe",
        "衣": "wardrobe",
        "clothes": "wardrobe",
        "clothing": "wardrobe",
        "ward": "wardrobe",
    }
    s = aliases.get(raw, raw)
    if s in ASSET_SLOTS:
        return s
    # wardrobe index: wardrobe / ward0 / w0 / wardrobe_0
    m = re.match(r"^(?:wardrobe|ward|w)_?(\d+)$", s)
    if m:
        return f"w{int(m.group(1))}"
    if s == "wardrobe":
        return "w0"
    return "face"


def is_wardrobe_slot(slot: str | None = None) -> bool:
    s = normalize_slot(slot)
    return bool(re.match(r"^w\d+$", s)) or s == "wardrobe"


def wardrobe_slot_index(slot: str | None = None) -> int:
    s = normalize_slot(slot)
    m = re.match(r"^w(\d+)$", s)
    return int(m.group(1)) if m else 0


def safe_char_stem(name: str) -> str:
    return "".join(c for c in (name or "char") if c.isalnum() or c in "_-") or "char"


def slot_rel_path(name: str, slot: str | None = None) -> str:
    s = normalize_slot(slot)
    if is_wardrobe_slot(s):
        return f"locks/refs/{safe_char_stem(name)}_ward{wardrobe_slot_index(s)}.png"
    return f"locks/refs/{safe_char_stem(name)}_{s}.png"


def slot_prompt_bit(slot: str | None = None) -> str:
    s = normalize_slot(slot)
    if is_wardrobe_slot(s):
        return (
            "clothing-only outfit reference sheet, no face, no head, "
            "mannequin or flat-lay garment display, locked wardrobe identity, "
            "plain grey backdrop, product-ref lighting"
        )
    return SLOT_PROMPT.get(s) or SLOT_PROMPT["face"]


def mint_wardrobe_id(name: str, index: int = 0, existing: str | None = None) -> str:
    """Stable wardrobe_id for densify / dual-bind (parallel to face_id)."""
    raw = str(existing or "").strip()
    if raw.startswith("ward_") and len(raw) > 6:
        return raw
    stem = safe_char_stem(name)
    digest = hashlib.sha1(f"{stem}|ward|{int(index)}".encode("utf-8")).hexdigest()[:8]
    return f"ward_{stem}_{index}_{digest}"


def wardrobe_rel_path(name: str, index: int = 0) -> str:
    return slot_rel_path(name, f"w{int(index)}")


def _exists(vroot: Path, rel: str) -> bool:
    if not rel:
        return False
    p = vroot / rel
    try:
        return p.is_file() and p.stat().st_size > 2000
    except OSError:
        return False


def sync_wardrobe_pack(ch: dict, vroot: Path | None = None) -> dict:
    """Ensure wardrobe_assets (id+label+ref) exist for each wardrobe set text."""
    from app.video.novel_cast import wardrobe_sets_of

    name = str(ch.get("name") or "").strip() or "char"
    sets = wardrobe_sets_of(ch) or ["signature everyday outfit"]
    prev = list(ch.get("wardrobe_assets") or [])
    by_id = {str(a.get("id") or ""): dict(a) for a in prev if isinstance(a, dict)}
    assets: list[dict] = []
    for i, label in enumerate(sets):
        wid = mint_wardrobe_id(name, i, (prev[i].get("id") if i < len(prev) and isinstance(prev[i], dict) else None))
        entry = dict(by_id.get(wid) or {})
        entry["id"] = wid
        entry["index"] = i
        entry["label"] = str(label or entry.get("label") or f"服装{i + 1}").strip()
        rel = str(entry.get("ref") or "").strip() or wardrobe_rel_path(name, i)
        if vroot is not None and not _exists(vroot, rel):
            cand = wardrobe_rel_path(name, i)
            if _exists(vroot, cand):
                rel = cand
        entry["ref"] = rel
        entry["slot"] = f"w{i}"
        assets.append(entry)
    ch["wardrobe_assets"] = assets
    # Convenience map
    ch["wardrobe_pack"] = {a["slot"]: a.get("ref") for a in assets if a.get("slot")}
    if assets:
        ch["wardrobe_id"] = str(assets[0].get("id") or "")
    return ch


def sync_asset_pack(ch: dict, vroot: Path | None = None) -> dict:
    """Ensure asset_pack has face/side/fullbody + wardrobe clothing refs."""
    name = str(ch.get("name") or "").strip() or "char"
    pack = dict(ch.get("asset_pack") or {})
    for slot in ASSET_SLOTS:
        rel = str(pack.get(slot) or "").strip() or slot_rel_path(name, slot)
        pack[slot] = rel
    # Legacy single face → pack.face
    legacy = (
        str(ch.get("master_ref") or "").strip()
        or (list(ch.get("ref_images") or [])[:1] or [""])[0]
    )
    if legacy and ("_face" in legacy or legacy.endswith(".png")):
        if not pack.get("face") or pack["face"].endswith("_face.png"):
            pack["face"] = legacy if "_face" in legacy else pack["face"]
            if "_face" not in legacy and vroot is not None:
                # keep legacy path as face if file exists
                if _exists(vroot, legacy):
                    pack["face"] = legacy
    if vroot is not None:
        for slot in ASSET_SLOTS:
            rel = pack[slot]
            if not _exists(vroot, rel):
                # discover on disk by convention
                cand = slot_rel_path(name, slot)
                if _exists(vroot, cand):
                    pack[slot] = cand
    ch["asset_pack"] = pack
    sync_wardrobe_pack(ch, vroot)
    # Face is FaceID / master source of truth
    face = pack.get("face") or ""
    if face:
        ch["master_ref"] = face
    refs = []
    for slot in ASSET_SLOTS:
        rel = str(pack.get(slot) or "")
        if not rel:
            continue
        if vroot is None or _exists(vroot, rel):
            if rel not in refs:
                refs.append(rel)
    for wa in ch.get("wardrobe_assets") or []:
        rel = str((wa or {}).get("ref") or "")
        if rel and (vroot is None or _exists(vroot, rel)) and rel not in refs:
            refs.append(rel)
    # keep any other legacy refs (e.g. closeup_neutral)
    for rel in list(ch.get("ref_images") or []):
        if rel and rel not in refs:
            if vroot is None or _exists(vroot, str(rel)):
                refs.append(str(rel))
    if refs:
        ch["ref_images"] = refs
    return ch


def pack_ready_map(ch: dict, vroot: Path) -> dict[str, bool]:
    pack = dict((sync_asset_pack(ch, vroot).get("asset_pack") or {}))
    ready = {slot: _exists(vroot, str(pack.get(slot) or "")) for slot in ASSET_SLOTS}
    for wa in ch.get("wardrobe_assets") or []:
        slot = str((wa or {}).get("slot") or "")
        if slot:
            ready[slot] = _exists(vroot, str((wa or {}).get("ref") or ""))
    return ready


def missing_slots(ch: dict, vroot: Path, *, include_wardrobe: bool = True) -> list[str]:
    ready = pack_ready_map(ch, vroot)
    miss = [s for s in ASSET_SLOTS if not ready.get(s)]
    if include_wardrobe:
        for wa in ch.get("wardrobe_assets") or []:
            slot = str((wa or {}).get("slot") or "")
            if slot and not ready.get(slot):
                miss.append(slot)
    return miss


def pick_wardrobe_for_episode(
    ch: dict, *, episode_index: int = 1, vroot: Path | None = None
) -> dict[str, Any]:
    """Resolve wardrobe_id + clothing ref image for an episode (统一=w0, 多套=rotate)."""
    ch = sync_asset_pack(dict(ch), vroot)
    assets = list(ch.get("wardrobe_assets") or [])
    if not assets:
        return {"wardrobe_id": "", "wardrobe_ref": "", "label": "", "index": 0}
    from app.video.novel_cast import normalize_wardrobe_mode

    mode = normalize_wardrobe_mode(ch.get("wardrobe_mode"))
    if mode != "多套" or len(assets) == 1:
        idx = 0
    else:
        idx = (max(1, int(episode_index or 1)) - 1) % len(assets)
    wa = assets[idx]
    rel = str(wa.get("ref") or "")
    if vroot is not None and rel and not _exists(vroot, rel):
        # fallback first ready wardrobe
        for a in assets:
            r = str(a.get("ref") or "")
            if _exists(vroot, r):
                wa = a
                rel = r
                break
    return {
        "wardrobe_id": str(wa.get("id") or ""),
        "wardrobe_ref": rel,
        "label": str(wa.get("label") or ""),
        "index": int(wa.get("index") or idx),
        "slot": str(wa.get("slot") or f"w{idx}"),
    }


def stamp_shot_dual_ids(
    shot: dict,
    locks: dict,
    *,
    episode_index: int = 1,
    vroot: Path | None = None,
) -> dict:
    """Densify helper: stamp face_id + wardrobe_id on a clip/shot for dual bind."""
    from app.video.gates import mint_face_id

    sh = dict(shot or {})
    chars = {c.get("name"): c for c in (locks.get("characters") or []) if c.get("name")}
    for c in locks.get("characters") or []:
        for a in c.get("aliases") or []:
            if a:
                chars[str(a)] = c
    cast = list(sh.get("cast") or [])
    if not cast and chars:
        cast = [next(iter(chars))]
        sh["cast"] = cast
    if not cast:
        return sh
    name = cast[0]
    ch = chars.get(name) or next(
        (c for n, c in chars.items() if name in n or n in name), None
    )
    if not ch:
        return sh
    ch = sync_asset_pack(dict(ch), vroot)
    face_id = mint_face_id(ch.get("name") or name, ch.get("face_id"))
    ward = pick_wardrobe_for_episode(ch, episode_index=episode_index, vroot=vroot)
    sh["face_id"] = face_id
    sh["wardrobe_id"] = ward.get("wardrobe_id") or ""
    if ward.get("wardrobe_ref"):
        sh["wardrobe_ref"] = ward["wardrobe_ref"]
    sh["wardrobe_label"] = ward.get("label") or ""
    return sh


def classify_shot_slot(shot: dict | None = None) -> str:
    """Pick album slot from shot framing / flags. FaceID still uses face."""
    sh = shot or {}
    if sh.get("mouth_closeup") or sh.get("blink_shot") or sh.get("is_closeup"):
        return "face"
    fr = str(sh.get("framing") or "")
    text = " ".join(
        str(sh.get(k) or "")
        for k in ("visual", "prompt", "action", "summary", "dialogue", "title", "framing")
    )
    blob = f"{fr} {text}"
    if _CLOSEUP.search(blob):
        return "face"
    if _FULL.search(blob):
        return "fullbody"
    if _MEDIUM.search(blob):
        return "side"
    # camera size hints
    cam = sh.get("camera") if isinstance(sh.get("camera"), dict) else {}
    size = str(cam.get("size") or cam.get("shot_size") or "").lower()
    if size in {"ecu", "cu", "closeup", "close"}:
        return "face"
    if size in {"ls", "els", "wide", "full"}:
        return "fullbody"
    if size in {"ms", "mcu", "medium"}:
        return "side"
    return "face"


def pick_refs_for_shot(
    ch: dict,
    shot: dict | None = None,
    *,
    vroot: Path | None = None,
    episode_index: int = 1,
) -> dict[str, Any]:
    """Return shot_ref (by framing) + faceid_ref (face) + wardrobe_ref (clothing). Dual bind."""
    ch = sync_asset_pack(dict(ch), vroot)
    pack = dict(ch.get("asset_pack") or {})
    want = classify_shot_slot(shot)
    order = {
        "face": ("face", "side", "fullbody"),
        "side": ("side", "face", "fullbody"),
        "fullbody": ("fullbody", "side", "face"),
    }[want]

    def _ok(rel: str) -> bool:
        if not rel:
            return False
        if vroot is None:
            return True
        return _exists(vroot, rel)

    shot_ref = ""
    shot_slot = want
    for slot in order:
        rel = str(pack.get(slot) or "")
        if _ok(rel):
            shot_ref = rel
            shot_slot = slot
            break
    if not shot_ref:
        # last resort: any ref_images
        for rel in list(ch.get("ref_images") or []):
            if _ok(str(rel)):
                shot_ref = str(rel)
                break
    faceid_ref = str(pack.get("face") or ch.get("master_ref") or "")
    if faceid_ref and vroot is not None and not _ok(faceid_ref):
        faceid_ref = shot_ref
    # Prefer densify-stamped wardrobe_id on the shot when present
    sh = shot or {}
    ward = pick_wardrobe_for_episode(ch, episode_index=episode_index, vroot=vroot)
    stamped_id = str(sh.get("wardrobe_id") or "").strip()
    if stamped_id:
        for wa in ch.get("wardrobe_assets") or []:
            if str((wa or {}).get("id") or "") == stamped_id:
                rel = str((wa or {}).get("ref") or "")
                if not rel or vroot is None or _ok(rel):
                    ward = {
                        "wardrobe_id": stamped_id,
                        "wardrobe_ref": rel or ward.get("wardrobe_ref") or "",
                        "label": str((wa or {}).get("label") or ward.get("label") or ""),
                        "index": int((wa or {}).get("index") or 0),
                        "slot": str((wa or {}).get("slot") or ""),
                    }
                break
    stamped_ref = str(sh.get("wardrobe_ref") or "").strip()
    if stamped_ref and (vroot is None or _ok(stamped_ref)):
        ward["wardrobe_ref"] = stamped_ref
    return {
        "slot": shot_slot,
        "wanted_slot": want,
        "shot_ref": shot_ref,
        "faceid_ref": faceid_ref or shot_ref,
        "wardrobe_id": ward.get("wardrobe_id") or "",
        "wardrobe_ref": ward.get("wardrobe_ref") or "",
        "wardrobe_label": ward.get("label") or "",
        "asset_pack": pack,
        "wardrobe_assets": list(ch.get("wardrobe_assets") or []),
        "label": SLOT_LABELS.get(shot_slot, shot_slot),
    }

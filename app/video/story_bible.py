"""故事设定库（Story Bible）：人物卡 + 场景卡（文本设定 × 图片资产双轨制）。

每张卡同时保存四类信息：

1. **中文设定**：人物外貌 / 服装 / 性格关系，场景视觉 / 光影 / 时间
2. **英文视觉锚点**：``description_en`` / ``prompt_en`` / ``ref_prompt``，定妆与场景
   入库阶段直接拿它生成图片资产（不再临时重新瞎抽）
3. **锁**：人物的 ``face_id`` + ``voice_id``、场景的 ``scene_id`` + ``bg_key``；
   图片资产（``ref_images``）反过来锁定外观。已有定妆图/场景图的卡必须保留原 ID
4. **动态时间线状态**：``dynamic_state.versions`` —— 换装 / 受伤 / 毁坏等一律
   **追加状态版本**，绝不覆盖 ``base`` 母版与 ``ref_images`` 基础母版图

两条硬原则：

- 提纯 / 集解析 / 定妆 / 切片统一优先继承本库，不重新抽核心人设、不覆盖核心设定；
- 兼容旧项目回填时：**已有核心设定与已有视觉资产优先，只补缺失字段，冲突不自动覆盖**
  （``sync_preview`` 返回 diff，``sync_apply`` 只有显式 resolution 才动冲突字段）。
"""

from __future__ import annotations

import copy
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# ── 字段定义 ────────────────────────────────────────────────────────────────
CHAR_CN_FIELDS = (
    "role",
    "age_stage",
    "age_range",
    "role_type",
    "gender",
    "appearance",
    "clothing",
    "outfit",
    "era",
    "voice_hint",
    "identity",
    "desire",
    "flaw",
    "arc",
)
CHAR_VISUAL_FIELDS = ("description_en", "prompt_en", "ref_prompt")
CHAR_LOCK_FIELDS = ("face_id", "voice_id")
CHAR_ALL_FIELDS = CHAR_CN_FIELDS + CHAR_VISUAL_FIELDS + CHAR_LOCK_FIELDS

SCENE_CN_FIELDS = ("visual", "lighting", "time_of_day", "mood")
SCENE_VISUAL_FIELDS = ("prompt_en", "ref_prompt")
SCENE_LOCK_FIELDS = ("scene_id", "bg_key")
SCENE_ALL_FIELDS = SCENE_CN_FIELDS + SCENE_VISUAL_FIELDS + SCENE_LOCK_FIELDS

_FIELD_LABELS = {
    "role": "角色定位",
    "gender": "性别",
    "age_stage": "年龄阶段",
    "age_range": "年龄",
    "role_type": "角色类型",
    "outfit": "服装",
    "appearance": "中文外貌",
    "clothing": "服装",
    "era": "年代",
    "voice_hint": "声线气质",
    "identity": "身份",
    "desire": "欲望",
    "flaw": "缺陷",
    "arc": "弧光",
    "description_en": "英文外貌速写",
    "prompt_en": "英文生图 Prompt",
    "ref_prompt": "参考图 Prompt",
    "face_id": "Face_ID",
    "voice_id": "声线锁",
    "visual": "中文场景设定",
    "lighting": "光影",
    "time_of_day": "时间",
    "mood": "氛围",
    "scene_id": "Scene_ID",
    "bg_key": "场景键",
}

# 生成图片资产时优先使用的英文视觉锚点字段顺序
VISUAL_ANCHOR_FIELDS = ("prompt_en", "ref_prompt", "description_en")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _is_empty(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, str):
        return not v.strip()
    if isinstance(v, (list, tuple, dict, set)):
        return len(v) == 0
    return False


def _norm_val(v: Any) -> Any:
    if isinstance(v, str):
        return re.sub(r"\s+", " ", v.strip())
    return v


def _values_equal(a: Any, b: Any) -> bool:
    if _is_empty(a) and _is_empty(b):
        return True
    return _norm_val(a) == _norm_val(b)


def _short(v: Any, limit: int = 300) -> str:
    if isinstance(v, (dict, list)):
        s = json.dumps(v, ensure_ascii=False)
    else:
        s = str(v or "")
    return s if len(s) <= limit else s[: limit - 1] + "…"


# ── 卡结构 ──────────────────────────────────────────────────────────────────
def empty_story_bible() -> dict[str, Any]:
    return {
        "version": 1,
        "updated_at": "",
        "source": "",
        "characters": [],
        "scenes": [],
        "sync_meta": {},
    }


def _safe_id(name: str) -> str:
    return re.sub(r"\s+", "_", str(name or "").strip()) or uuid.uuid4().hex[:8]


def _normalize_dynamic_state(src: Any, *, kind: str) -> dict[str, Any]:
    src = src if isinstance(src, dict) else {}
    versions: list[dict[str, Any]] = []
    raw_versions = src.get("versions")
    if isinstance(raw_versions, list):
        for i, v in enumerate(raw_versions):
            if not isinstance(v, dict):
                continue
            ver = dict(v)
            ver.setdefault("id", f"v{i+1}")
            ver.setdefault("at", "")
            ver.setdefault("label", "")
            ver.setdefault("state", "")
            if kind == "character":
                ver.setdefault("outfit", "")
                ver.setdefault("injury", "")
            else:
                ver.setdefault("damage", "")
            ver.setdefault("note", "")
            ver.setdefault("ref_images", list(ver.get("ref_images") or []))
            ver.setdefault("created_at", "")
            versions.append(ver)
    return {
        "base": str(src.get("base") or "常态").strip() or "常态",
        "active_version_id": str(src.get("active_version_id") or "").strip(),
        "versions": versions,
    }


def normalize_card(card: dict[str, Any], *, kind: str) -> dict[str, Any]:
    """把新旧卡片补齐成统一结构（同时保留扁平字段给旧代码读）。"""
    c = dict(card or {})
    name = str(c.get("name") or "").strip()
    if not name:
        raise ValueError("故事设定卡缺少 name")
    c["name"] = name
    c["kind"] = kind
    c.setdefault("id", f"{'char' if kind == 'character' else 'scene'}_{_safe_id(name)}")
    c.setdefault("aliases", list(c.get("aliases") or []))

    cn_src = dict(c.get("cn") or {}) if isinstance(c.get("cn"), dict) else {}
    visual_src = dict(c.get("visual_anchor") or {}) if isinstance(c.get("visual_anchor"), dict) else {}
    if kind == "character":
        for f in CHAR_CN_FIELDS:
            val = cn_src.get(f)
            if _is_empty(val):
                val = c.get(f)
            cn_src[f] = "" if _is_empty(val) else val
        for f in CHAR_VISUAL_FIELDS:
            val = visual_src.get(f)
            if _is_empty(val):
                val = c.get(f)
            visual_src[f] = "" if _is_empty(val) else str(val).strip()

        voice_src = dict(c.get("voice_lock") or {}) if isinstance(c.get("voice_lock"), dict) else {}
        voice_id = str(voice_src.get("voice_id") or c.get("voice_id") or c.get("tts_voice") or "").strip()
        voice_lock = {
            "voice_id": voice_id,
            "profile": str(voice_src.get("profile") or c.get("tts_profile") or "").strip(),
            "voice_hint": str(voice_src.get("voice_hint") or cn_src.get("voice_hint") or "").strip(),
            "locked": bool(voice_src.get("locked", bool(voice_id))),
        }

        asset_src = dict(c.get("asset_lock") or {}) if isinstance(c.get("asset_lock"), dict) else {}
        face_id = str(asset_src.get("face_id") or c.get("face_id") or "").strip()
        if not face_id or ("xxx" in face_id.lower()) or face_id in {"face_", "face"}:
            face_id = f"face_{name}"
        ref_images = list(asset_src.get("ref_images") or c.get("ref_images") or [])
        asset_lock = {
            "face_id": face_id,
            "ref_images": [str(r) for r in ref_images if r],
            "ref_slots": dict(asset_src.get("ref_slots") or c.get("ref_slots") or {}),
            "ref_provider": str(asset_src.get("ref_provider") or c.get("ref_provider") or ""),
            "ref_placeholder": bool(asset_src.get("ref_placeholder", c.get("ref_placeholder", False))),
            "locked": bool(asset_src.get("locked", bool(ref_images))),
        }
        c["cn"] = cn_src
        c["visual_anchor"] = visual_src
        c["voice_lock"] = voice_lock
        c["asset_lock"] = asset_lock
        c["dynamic_state"] = _normalize_dynamic_state(c.get("dynamic_state"), kind="character")
        # 扁平镜像（兼容旧管线 / 前端）
        for f in CHAR_CN_FIELDS:
            c[f] = cn_src[f]
        for f in CHAR_VISUAL_FIELDS:
            c[f] = visual_src[f]
        c["face_id"] = face_id
        c["voice_id"] = voice_id
        c["ref_images"] = asset_lock["ref_images"]
        c["ref_image"] = asset_lock["ref_images"][0] if asset_lock["ref_images"] else str(c.get("ref_image") or "")
    else:
        for f in SCENE_CN_FIELDS:
            val = cn_src.get(f)
            if _is_empty(val):
                val = c.get(f)
            cn_src[f] = "" if _is_empty(val) else val
        for f in SCENE_VISUAL_FIELDS:
            val = visual_src.get(f)
            if _is_empty(val):
                val = c.get(f)
            visual_src[f] = "" if _is_empty(val) else str(val).strip()
        # 旧场景锚点可能是单字 riverside/woods 或把「奶奶」翻进空镜：
        # 归一化为可用的空镜 Prompt（新写的完整 Prompt 命中 anchor 时原样保留）。
        try:
            from app.video.novel_cast import scene_prompt_for_location

            _fresh = scene_prompt_for_location(
                name,
                {
                    "name": name,
                    "visual": cn_src.get("visual") or c.get("visual") or "",
                    "lighting": cn_src.get("lighting") or c.get("lighting") or "",
                    "time_of_day": cn_src.get("time_of_day") or c.get("time_of_day") or "",
                    "prompt_en": visual_src.get("prompt_en") or "",
                    "ref_prompt": visual_src.get("ref_prompt") or "",
                },
            )
            if _fresh:
                visual_src["prompt_en"] = _fresh
                visual_src["ref_prompt"] = _fresh
        except Exception:
            pass

        scene_src = dict(c.get("scene_lock") or {}) if isinstance(c.get("scene_lock"), dict) else {}
        scene_id = str(
            scene_src.get("scene_id") or c.get("scene_id") or c.get("scene_key") or ""
        ).strip()
        ref_images = list(scene_src.get("ref_images") or c.get("ref_images") or [])
        bg_key = str(c.get("bg_key") or scene_src.get("bg_key") or name).strip()
        scene_lock = {
            "scene_id": scene_id,
            "bg_key": bg_key,
            "ref_images": [str(r) for r in ref_images if r],
            "ref_provider": str(scene_src.get("ref_provider") or c.get("ref_provider") or ""),
            "ref_placeholder": bool(scene_src.get("ref_placeholder", c.get("ref_placeholder", False))),
            "locked": bool(scene_src.get("locked", bool(ref_images or scene_id))),
        }
        c["cn"] = cn_src
        c["visual_anchor"] = visual_src
        c["scene_lock"] = scene_lock
        c["dynamic_state"] = _normalize_dynamic_state(c.get("dynamic_state"), kind="scene")
        for f in SCENE_CN_FIELDS:
            c[f] = cn_src[f]
        for f in SCENE_VISUAL_FIELDS:
            c[f] = visual_src[f]
        c["scene_id"] = scene_id
        c["bg_key"] = bg_key
        c["ref_images"] = scene_lock["ref_images"]
    return c


def normalize_story_bible(bible: Any) -> dict[str, Any]:
    out = empty_story_bible()
    if not isinstance(bible, dict):
        return out
    out.update({k: v for k, v in bible.items() if k not in {"characters", "scenes"}})
    out["version"] = int(bible.get("version") or 1)
    out["updated_at"] = str(bible.get("updated_at") or "")
    out["source"] = str(bible.get("source") or "")
    out["sync_meta"] = dict(bible.get("sync_meta") or {}) if isinstance(bible.get("sync_meta"), dict) else {}
    for kind, key in (("character", "characters"), ("scene", "scenes")):
        seen: set[str] = set()
        cards: list[dict[str, Any]] = []
        for raw in bible.get(key) or []:
            if not isinstance(raw, dict) or not str(raw.get("name") or "").strip():
                continue
            card = normalize_card(raw, kind=kind)
            if card["name"] in seen:
                continue
            seen.add(card["name"])
            cards.append(card)
        out[key] = cards
    return out


# ── 字段读写 ────────────────────────────────────────────────────────────────
def get_field(card: dict[str, Any], field: str) -> Any:
    kind = card.get("kind") or ("scene" if field in SCENE_ALL_FIELDS else "character")
    if kind == "character":
        if field in CHAR_CN_FIELDS:
            return (card.get("cn") or {}).get(field) or card.get(field) or ""
        if field in CHAR_VISUAL_FIELDS:
            return (card.get("visual_anchor") or {}).get(field) or card.get(field) or ""
        if field == "face_id":
            return (card.get("asset_lock") or {}).get("face_id") or card.get("face_id") or ""
        if field == "voice_id":
            return (card.get("voice_lock") or {}).get("voice_id") or card.get("voice_id") or ""
    else:
        if field in SCENE_CN_FIELDS:
            return (card.get("cn") or {}).get(field) or card.get(field) or ""
        if field in SCENE_VISUAL_FIELDS:
            return (card.get("visual_anchor") or {}).get(field) or card.get(field) or ""
        if field == "scene_id":
            return (
                (card.get("scene_lock") or {}).get("scene_id")
                or card.get("scene_id")
                or card.get("scene_key")
                or ""
            )
        if field == "bg_key":
            return card.get("bg_key") or (card.get("scene_lock") or {}).get("bg_key") or ""
    return card.get(field) or ""


def set_field(card: dict[str, Any], field: str, value: Any) -> None:
    kind = card.get("kind") or "character"
    if kind == "character":
        if field in CHAR_CN_FIELDS:
            card.setdefault("cn", {})[field] = value
            card[field] = value
            return
        if field in CHAR_VISUAL_FIELDS:
            card.setdefault("visual_anchor", {})[field] = value
            card[field] = value
            return
        if field == "face_id":
            card.setdefault("asset_lock", {})["face_id"] = value
            card["face_id"] = value
            return
        if field == "voice_id":
            card.setdefault("voice_lock", {})["voice_id"] = value
            card["voice_id"] = value
            return
    else:
        if field in SCENE_CN_FIELDS:
            card.setdefault("cn", {})[field] = value
            card[field] = value
            return
        if field in SCENE_VISUAL_FIELDS:
            card.setdefault("visual_anchor", {})[field] = value
            card[field] = value
            return
        if field == "scene_id":
            card.setdefault("scene_lock", {})["scene_id"] = value
            card["scene_id"] = value
            return
        if field == "bg_key":
            card["bg_key"] = value
            card.setdefault("scene_lock", {})["bg_key"] = value
            return
    card[field] = value


def visual_anchor_prompt(card: dict[str, Any]) -> str:
    """文本卡里的英文视觉锚点（定妆/场景入库生图依据）。"""
    for key in VISUAL_ANCHOR_FIELDS:
        val = str(get_field(card, key) or "").strip()
        if val:
            return val
    return ""


def card_ref_images(card: dict[str, Any]) -> list[str]:
    lock_key = "asset_lock" if card.get("kind") == "character" else "scene_lock"
    lock = card.get(lock_key) or {}
    return [str(r) for r in (lock.get("ref_images") or card.get("ref_images") or []) if r]


def card_has_asset(card: dict[str, Any]) -> bool:
    return bool(card_ref_images(card))


def bible_index(bible: Any, kind: str) -> dict[str, dict[str, Any]]:
    key = "characters" if kind == "character" else "scenes"
    out: dict[str, dict[str, Any]] = {}
    for c in (bible or {}).get(key) or []:
        if isinstance(c, dict) and c.get("name"):
            out[str(c["name"]).strip()] = c
    return out


def load_bible(novel: dict | None, proj: dict | None = None) -> dict[str, Any]:
    """统一读取故事设定库：小说模块持久化库为唯一真源，视频项目快照仅兜底。"""
    src = (novel or {}).get("story_bible")
    if not src or (not (src or {}).get("characters") and not (src or {}).get("scenes")):
        src = (proj or {}).get("story_bible") or src or {}
    return normalize_story_bible(src)


# ── 动态时间线状态（追加版本，不覆盖母版） ──────────────────────────────────
def append_state_version(
    bible: dict[str, Any],
    *,
    kind: str,
    name: str,
    at: str = "",
    label: str = "",
    state: str = "",
    outfit: str = "",
    injury: str = "",
    damage: str = "",
    note: str = "",
    ref_images: list[str] | None = None,
    activate: bool = False,
    **extra: Any,
) -> dict[str, Any]:
    """给人物/场景卡追加一个动态状态版本；基础母版（base/ref_images）保持不变。"""
    b = normalize_story_bible(bible)
    key = "characters" if kind == "character" else "scenes"
    target = next((c for c in b.get(key) or [] if c.get("name") == str(name).strip()), None)
    if not target:
        raise ValueError(f"故事设定库中找不到{('人物' if kind == 'character' else '场景')}：{name}")
    ds = target.setdefault("dynamic_state", {"base": "常态", "active_version_id": "", "versions": []})
    existing_ids = {str(v.get("id")) for v in ds.get("versions") or []}
    n = len(ds.get("versions") or []) + 1
    vid = f"v{n}"
    while vid in existing_ids:
        n += 1
        vid = f"v{n}"
    ver: dict[str, Any] = {
        "id": vid,
        "at": str(at or "").strip(),
        "label": str(label or "").strip() or f"状态{vid}",
        "state": str(state or "").strip(),
        "note": str(note or "").strip(),
        "ref_images": [str(r) for r in (ref_images or []) if r],
        "created_at": _now(),
    }
    if kind == "character":
        ver["outfit"] = str(outfit or "").strip()
        ver["injury"] = str(injury or "").strip()
    else:
        ver["damage"] = str(damage or "").strip()
    for ek in ("state_en", "outfit_en", "injury_en", "damage_en", "label_en", "note_en"):
        if extra.get(ek):
            ver[ek] = str(extra.get(ek) or "").strip()
    ds.setdefault("versions", []).append(ver)
    if activate:
        ds["active_version_id"] = vid
    b["updated_at"] = _now()
    b["source"] = "state_version"
    out = normalize_story_bible(b)
    return {"bible": out, "version": ver, "card": next((c for c in out.get(key) or [] if c.get("name") == target["name"]), target)}


def select_state_version(bible: dict[str, Any], *, kind: str, name: str, version_id: str) -> dict[str, Any]:
    b = normalize_story_bible(bible)
    key = "characters" if kind == "character" else "scenes"
    target = next((c for c in b.get(key) or [] if c.get("name") == str(name).strip()), None)
    if not target:
        raise ValueError(f"找不到卡片：{name}")
    ds = target.setdefault("dynamic_state", {"base": "常态", "active_version_id": "", "versions": []})
    ids = {str(v.get("id")) for v in ds.get("versions") or []}
    if version_id and version_id not in ids and version_id != "base":
        raise ValueError(f"找不到状态版本：{version_id}")
    ds["active_version_id"] = "" if version_id == "base" else version_id
    b["updated_at"] = _now()
    out = normalize_story_bible(b)
    return {"bible": out, "card": next((c for c in out.get(key) or [] if c.get("name") == target["name"]), target)}


def active_state_version(card: dict[str, Any], version_id: str = "") -> dict[str, Any] | None:
    """返回卡片当前生效的状态版本（可被镜头显式指定）。"""
    ds = card.get("dynamic_state") or {}
    versions = ds.get("versions") or []
    want = str(version_id or ds.get("active_version_id") or "").strip()
    if not want:
        return None
    for v in versions:
        if str(v.get("id") or "") == want or str(v.get("label") or "") == want:
            return dict(v)
    return None


def state_overlay_text(card: dict[str, Any], version_id: str = "") -> str:
    """把动态状态压成一段可读文本（文本卡锁动态状态 / 换装 / 受伤 / 场景语义）。"""
    ver = active_state_version(card, version_id)
    bits: list[str] = []
    if card.get("kind") == "character":
        if ver:
            label = ver.get("label") or ""
            at = ver.get("at") or ""
            state = ver.get("state") or ""
            outfit = ver.get("outfit") or ""
            injury = ver.get("injury") or ""
            note = ver.get("note") or ""
            tag = label + (f"（{at}）" if at else "")
            if tag:
                bits.append(f"当前状态版本：{tag}")
            if outfit:
                bits.append(f"服装状态：{outfit}")
            if injury:
                bits.append(f"身体状况：{injury}")
            if state:
                bits.append(f"状态：{state}")
            if note:
                bits.append(note)
        else:
            base = str((card.get("dynamic_state") or {}).get("base") or "").strip()
            if base and base != "常态":
                bits.append(f"基础状态：{base}")
    else:
        if ver:
            label = ver.get("label") or ""
            at = ver.get("at") or ""
            damage = ver.get("damage") or ""
            state = ver.get("state") or ""
            note = ver.get("note") or ""
            tag = label + (f"（{at}）" if at else "")
            if tag:
                bits.append(f"场景状态版本：{tag}")
            if damage:
                bits.append(f"毁坏/变更：{damage}")
            if state:
                bits.append(f"状态：{state}")
            if note:
                bits.append(note)
    return "；".join(b for b in (x.strip() for x in bits) if b)


# ── 给管线各阶段读取的适配器 ────────────────────────────────────────────────
def cards_to_purify_characters(bible: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for card in (bible or {}).get("characters") or []:
        out.append(
            {
                "name": card.get("name"),
                "role": get_field(card, "role"),
                "gender": get_field(card, "gender"),
                "age_range": get_field(card, "age_range"),
                "appearance": get_field(card, "appearance"),
                "description_en": get_field(card, "description_en"),
                "clothing": get_field(card, "clothing"),
                "voice_hint": get_field(card, "voice_hint"),
                "prompt_en": get_field(card, "prompt_en"),
                "ref_prompt": get_field(card, "ref_prompt"),
                "face_id": get_field(card, "face_id"),
                "voice_id": get_field(card, "voice_id"),
                "identity": get_field(card, "identity"),
                "desire": get_field(card, "desire"),
                "flaw": get_field(card, "flaw"),
                "arc": get_field(card, "arc"),
                "dynamic_state": copy.deepcopy(card.get("dynamic_state") or {}),
                "story_bible_card": card.get("id"),
            }
        )
    return out


def cards_to_purify_locations(bible: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for card in (bible or {}).get("scenes") or []:
        out.append(
            {
                "name": card.get("name"),
                "visual": get_field(card, "visual"),
                "lighting": get_field(card, "lighting"),
                "time_of_day": get_field(card, "time_of_day"),
                "mood": get_field(card, "mood"),
                "prompt_en": get_field(card, "prompt_en"),
                "ref_prompt": get_field(card, "ref_prompt"),
                "bg_key": get_field(card, "bg_key"),
                "scene_id": get_field(card, "scene_id"),
                "dynamic_state": copy.deepcopy(card.get("dynamic_state") or {}),
                "story_bible_card": card.get("id"),
            }
        )
    return out


def apply_bible_to_purify(
    purify: dict[str, Any],
    bible: dict[str, Any],
    *,
    preserve_existing_missing: bool = True,
) -> dict[str, Any]:
    """把故事设定库注入 purify：核心设定以设定库为准，缺失字段才用旧值/保留。"""
    out = dict(purify or {})
    b = normalize_story_bible(bible)
    old_chars = {
        str(c.get("name") or "").strip(): c
        for c in (out.get("characters") or [])
        if isinstance(c, dict) and str(c.get("name") or "").strip()
    }
    old_locs = {
        str(l.get("name") or "").strip(): l
        for l in (out.get("locations") or [])
        if isinstance(l, dict) and str(l.get("name") or "").strip()
    }
    if b.get("characters"):
        merged_chars: list[dict[str, Any]] = []
        seen: set[str] = set()
        for card in b["characters"]:
            name = card.get("name") or ""
            entry = copy.deepcopy(old_chars.get(name) or {"name": name})
            bb = cards_to_purify_characters({"characters": [card]})[0]
            for k, v in bb.items():
                if not _is_empty(v):
                    entry[k] = v
                else:
                    entry.setdefault(k, v)
            merged_chars.append(entry)
            seen.add(name)
        # 保留库里没有、但旧数据里已有的角色（不删核心数据）
        if preserve_existing_missing:
            for name, old in old_chars.items():
                if name not in seen:
                    merged_chars.append(old)
        out["characters"] = merged_chars
    if b.get("scenes"):
        merged_locs: list[dict[str, Any]] = []
        seen_l: set[str] = set()
        for card in b["scenes"]:
            name = card.get("name") or ""
            entry = copy.deepcopy(old_locs.get(name) or {"name": name})
            bb = cards_to_purify_locations({"scenes": [card]})[0]
            for k, v in bb.items():
                if not _is_empty(v):
                    entry[k] = v
                else:
                    entry.setdefault(k, v)
            merged_locs.append(entry)
            seen_l.add(name)
        if preserve_existing_missing:
            for name, old in old_locs.items():
                if name not in seen_l:
                    merged_locs.append(old)
        out["locations"] = merged_locs
    return out


def apply_bible_to_lock(ch: dict[str, Any], card: dict[str, Any], *, kind: str = "character") -> dict[str, Any]:
    """用设定卡覆盖 lock 的核心设定（视觉锚点 / 声线 / face_id / scene_id）。

    图片资产 ref_images 保留 lock 原值（已有视觉资产优先，不回退）。
    """
    out = dict(ch or {})
    c = normalize_card(card, kind=kind)
    if kind == "character":
        for f in (
            "role", "age_stage", "age_range", "role_type", "gender",
            "appearance", "clothing", "outfit", "era", "voice_hint",
            "identity", "desire", "flaw", "arc",
        ):
            val = get_field(c, f)
            if not _is_empty(val):
                out[f] = val
        if out.get("outfit") and not out.get("clothing"):
            out["clothing"] = out["outfit"]
        for f in CHAR_VISUAL_FIELDS:
            val = get_field(c, f)
            if not _is_empty(val):
                out[f] = val
        face_id = get_field(c, "face_id")
        if face_id:
            out["face_id"] = face_id
            out["face_id_locked"] = True
        voice_id = get_field(c, "voice_id")
        if voice_id:
            out["voice_id"] = voice_id
            out["tts_voice"] = voice_id
            out["voice_lock"] = copy.deepcopy(c.get("voice_lock") or {})
        # 只补缺失 ref_images，绝不用空值覆写已有资产
        if not out.get("ref_images") and card_ref_images(c):
            out["ref_images"] = card_ref_images(c)
        if out.get("ref_images"):
            out.setdefault("ref_image", out["ref_images"][0])
        out.setdefault("story_bible_card", c.get("id"))
    else:
        for f in ("visual", "lighting", "time_of_day", "mood"):
            val = get_field(c, f)
            if not _is_empty(val):
                out[f] = val
        for f in SCENE_VISUAL_FIELDS:
            val = get_field(c, f)
            if not _is_empty(val):
                out[f] = val
        # 旧场景卡可能只有 "riverside"/"woods" 或把人物（grandmother）写进空镜：
        # 统一过场景规则归一化，避免旧锚点继续生成错误背景。
        try:
            from app.video.novel_cast import scene_prompt_for_location

            _fresh = scene_prompt_for_location(
                str(out.get("name") or c.get("name") or ""), out
            )
            if _fresh:
                out["prompt_en"] = _fresh
                out["ref_prompt"] = _fresh
        except Exception:
            pass
        scene_id = get_field(c, "scene_id")
        if scene_id:
            out["scene_id"] = scene_id
            out["scene_key"] = scene_id
        bg_key = get_field(c, "bg_key")
        if bg_key:
            out["bg_key"] = bg_key
        if not out.get("ref_images") and card_ref_images(c):
            out["ref_images"] = card_ref_images(c)
        out.setdefault("story_bible_card", c.get("id"))
    return out


def bible_prompt_block(
    bible: dict[str, Any],
    *,
    limit: int = 7000,
    char_names: set[str] | None = None,
    scene_names: set[str] | None = None,
    compact: bool = False,
) -> str:
    """给切片 / 提纯模型读的故事设定库摘要（核心设定 + 动态状态，不得改写）。

    ``char_names`` / ``scene_names`` 只保留与本集相关的卡；``compact=True`` 去掉
    英文视觉锚点/动态状态等长字段，避免单集剧本 Prompt 超出本地模型上下文窗口。
    """
    b = normalize_story_bible(bible)
    if not b.get("characters") and not b.get("scenes"):
        return ""
    lines = ["【故事设定库（Story Bible）· 强制继承，禁止重抽或改写核心设定】"]
    chars = b.get("characters") or []
    scenes = b.get("scenes") or []
    if char_names is not None:
        chars = [
            c for c in chars
            if str(c.get("name") or "") in char_names
            or any(str(c.get("name") or "") in n or n in str(c.get("name") or "") for n in char_names)
        ]
    if scene_names is not None:
        scenes = [
            s for s in scenes
            if str(s.get("name") or "") in scene_names
            or any(str(s.get("name") or "") in n or n in str(s.get("name") or "") for n in scene_names)
        ]
    if chars:
        lines.append("人物卡：")
        for c in chars:
            bits = [
                f"- {c.get('name')}（{get_field(c, 'role') or '角色'}，{get_field(c, 'gender') or '—'}/{get_field(c, 'age_range') or '—'}）",
                f"face_id={get_field(c, 'face_id')}",
            ]
            if get_field(c, "voice_id"):
                bits.append(f"voice_id={get_field(c, 'voice_id')}")
            if get_field(c, "appearance"):
                bits.append(f"中文设定：{get_field(c, 'appearance')}")
            if get_field(c, "clothing"):
                bits.append(f"服装：{get_field(c, 'clothing')}")
            if not compact and get_field(c, "description_en"):
                bits.append(f"英文视觉锚点：{get_field(c, 'description_en')}")
            if card_has_asset(c):
                bits.append("已有定妆图（保留原 face_id）")
            if not compact and (get_field(c, "identity") or get_field(c, "desire")):
                bits.append(f"身份/欲望：{get_field(c, 'identity')} / {get_field(c, 'desire')}")
            ds = c.get("dynamic_state") or {}
            versions = ds.get("versions") or []
            if versions and not compact:
                vs = []
                for v in versions[:6]:
                    vs.append(f"{v.get('id')}[{v.get('at') or '—'}/{v.get('label') or '状态'}] {v.get('state') or ''} {v.get('outfit') or ''} {v.get('injury') or ''}".strip())
                bits.append("动态状态版本（追加，不覆盖母版）：" + "；".join(vs))
            lines.append(" ".join(str(x) for x in bits if x))
    if scenes:
        lines.append("场景卡：")
        for s in scenes:
            bits = [
                f"- {s.get('name')}（scene_id={get_field(s, 'scene_id') or '待定'}，bg_key={get_field(s, 'bg_key')}）",
            ]
            if get_field(s, "visual"):
                bits.append(f"中文场景：{get_field(s, 'visual')}")
            if get_field(s, "lighting") or get_field(s, "time_of_day"):
                bits.append(f"光影/时间：{get_field(s, 'lighting')} / {get_field(s, 'time_of_day')}")
            if not compact and get_field(s, "prompt_en"):
                bits.append(f"英文视觉锚点：{get_field(s, 'prompt_en')}")
            if card_has_asset(s):
                bits.append("已有场景图（保留原 scene_id）")
            ds = s.get("dynamic_state") or {}
            versions = ds.get("versions") or []
            if versions and not compact:
                vs = []
                for v in versions[:6]:
                    vs.append(f"{v.get('id')}[{v.get('at') or '—'}/{v.get('label') or '状态'}] {v.get('state') or ''} {v.get('damage') or ''}".strip())
                bits.append("动态场景状态版本：" + "；".join(vs))
            lines.append(" ".join(str(x) for x in bits if x))
    lines.append("规则：切片/首帧/视频必须绑定上述 face_id/scene_id/voice_id；动态换装/受伤/毁坏引用对应状态版本，不得改写基础母版设定与 ID。")
    text = "\n".join(lines)
    return text[:limit]


def shot_bible_overlay(bible: dict[str, Any], shot: dict[str, Any]) -> str:
    """给首帧/视频提供文本卡动态状态叠加（与图片资产双轨）。"""
    b = normalize_story_bible(bible)
    if not shot:
        return ""
    bits: list[str] = []
    cast = shot.get("cast") or []
    if isinstance(cast, str):
        cast = [cast]
    cmap = bible_index(b, "character")
    version_hint = str(shot.get("card_state") or shot.get("state_version") or shot.get("state_version_id") or "").strip()
    for name in cast:
        card = cmap.get(str(name)) or next((c for n, c in cmap.items() if name and (name in n or n in name)), None)
        if not card:
            continue
        st = state_overlay_text(card, version_hint)
        if st:
            bits.append(f"{card.get('name')} {st}")
    loc = str(shot.get("location") or shot.get("bg_key") or "").strip()
    if loc:
        smap = bible_index(b, "scene")
        sc = smap.get(loc) or next((s for n, s in smap.items() if loc in n or n in loc), None)
        if sc:
            st = state_overlay_text(sc, version_hint)
            if st:
                bits.append(f"场景 {sc.get('name')} {st}")
    return "；".join(bits)


# ── 扫描旧数据 / 回填 / Diff ─────────────────────────────────────────────────
def _src_char(origin: str, item: Any) -> dict[str, Any] | None:
    if isinstance(item, str):
        item = {"name": item}
    if not isinstance(item, dict):
        return None
    name = str(item.get("name") or "").strip()
    if not name:
        return None
    fields: dict[str, Any] = {}
    for f in CHAR_CN_FIELDS:
        v = item.get(f)
        if f == "age_range" and _is_empty(v) and not _is_empty(item.get("age")):
            v = str(item.get("age"))
        if f == "clothing" and _is_empty(v) and item.get("wardrobe"):
            w = item.get("wardrobe")
            v = "、".join(str(x) for x in w) if isinstance(w, list) else str(w)
        if not _is_empty(v):
            fields[f] = _norm_val(v)
    for f in CHAR_VISUAL_FIELDS:
        v = item.get(f)
        if not _is_empty(v):
            fields[f] = str(v).strip()
    face_id = str(item.get("face_id") or "").strip()
    if face_id:
        fields["face_id"] = face_id
    voice_id = str(item.get("voice_id") or item.get("tts_voice") or "").strip()
    if voice_id:
        fields["voice_id"] = voice_id
    ref_images = [str(r) for r in (item.get("ref_images") or []) if r]
    return {
        "origin": origin,
        "name": name,
        "fields": fields,
        "ref_images": ref_images,
        "raw": item,
    }


def _src_scene(origin: str, item: Any) -> dict[str, Any] | None:
    if isinstance(item, str):
        item = {"name": item}
    if not isinstance(item, dict):
        return None
    name = str(item.get("name") or "").strip()
    if not name:
        return None
    fields: dict[str, Any] = {}
    for f in SCENE_CN_FIELDS:
        v = item.get(f)
        if not _is_empty(v):
            fields[f] = _norm_val(v)
    for f in SCENE_VISUAL_FIELDS:
        v = item.get(f)
        if not _is_empty(v):
            fields[f] = str(v).strip()
    scene_id = str(item.get("scene_id") or item.get("scene_key") or "").strip()
    if scene_id:
        fields["scene_id"] = scene_id
    bg_key = str(item.get("bg_key") or "").strip()
    if bg_key:
        fields["bg_key"] = bg_key
    ref_images = [str(r) for r in (item.get("ref_images") or []) if r]
    return {
        "origin": origin,
        "name": name,
        "fields": fields,
        "ref_images": ref_images,
        "raw": item,
    }


def collect_sources(novel: dict | None, proj: dict | None) -> dict[str, Any]:
    """扫描旧小说 + 视频项目里的既有设定/资产来源（按可信度顺序）。"""
    novel = novel or {}
    proj = proj or {}
    chars: list[dict[str, Any]] = []
    scenes: list[dict[str, Any]] = []
    seen_char_origins: set[tuple[str, str]] = set()
    seen_scene_origins: set[tuple[str, str]] = set()
    skipped_lock_placeholders = 0
    skipped_voice_placeholders = 0

    _placeholder_names = {"主角", "配角", "路人", "群演", "角色"}
    # 泛指占位 / 合称不是独立角色：朋友、路人、众人等不建卡；爷爷奶奶拆成爷爷+奶奶。
    _generic_role_names = {
        "朋友", "路人", "路人甲", "群众", "众人", "人们", "所有人", "大家", "几个人",
        "某人", "对方", "旁人", "围观者", "村民", "同学们",
    }
    _combo_role_names = {
        "爷爷奶奶": ("爷爷", "奶奶"),
        "父母": ("父亲", "母亲"),
        "爸妈": ("爸", "妈"),
        "爹娘": ("爹", "娘"),
    }
    _known_names: set[str] = set()
    for _grp in (
        (locks_service := (proj.get("locks") or {})).get("characters") or [],
        (proj.get("purify") or {}).get("characters") or [],
        (novel.get("short_drama") or {}).get("characters") or [],
        (novel.get("architecture") or {}).get("characters") or [],
    ):
        for _it in _grp:
            _nm = _it.get("name") if isinstance(_it, dict) else _it
            if _nm:
                _known_names.add(str(_nm).strip())
    _stage_bases = {
        nm
        for nm in _known_names
        if any(nm.startswith(st) for st in ("童年", "少年", "青年", "成年"))
    }

    def _is_stub_placeholder(name: str, item: Any) -> bool:
        """跳过项目初始化生成的「主角/配角」占位锁，避免把它当真实角色写进设定库。"""
        if name not in _placeholder_names:
            return False
        if not isinstance(item, dict):
            return True
        if [r for r in (item.get("ref_images") or []) if r]:
            return False
        for f in ("appearance", "clothing", "identity", "desire", "flaw", "arc", "role", "description_en", "prompt_en"):
            if not _is_empty(item.get(f)):
                return False
        return True

    def add_char(origin: str, item: Any) -> None:
        nonlocal skipped_lock_placeholders
        s = _src_char(origin, item)
        if not s:
            return
        nm = s["name"]
        if nm in _generic_role_names:
            return
        if nm in _combo_role_names and all(x in _known_names for x in _combo_role_names[nm]):
            return
        # 已有「童年陈默/少年陈默/青年陈默/成年陈默」阶段卡时，不再生成泛化「陈默」重复卡
        if nm in _stage_bases:
            return
        if _is_stub_placeholder(s["name"], item):
            if origin == "locks.characters":
                skipped_lock_placeholders += 1
            return
        key = (origin, s["name"])
        if key in seen_char_origins:
            return
        seen_char_origins.add(key)
        chars.append(s)

    def add_scene(origin: str, item: Any) -> None:
        s = _src_scene(origin, item)
        if not s:
            return
        key = (origin, s["name"])
        if key in seen_scene_origins:
            return
        seen_scene_origins.add(key)
        scenes.append(s)

    locks = proj.get("locks") or {}
    purify = proj.get("purify") or {}

    # 1) 视频项目已锁定设定 / 已有视觉资产（最高优先级）
    for c in locks.get("characters") or []:
        add_char("locks.characters", c)
    for loc in locks.get("locations") or []:
        add_scene("locks.locations", loc)
    # 2) 提纯主资产
    for c in purify.get("characters") or []:
        add_char("purify.characters", c)
    for loc in purify.get("locations") or []:
        add_scene("purify.locations", loc)
    # 3) 场景 BG 库（已有图片资产）
    for key, rel in (proj.get("bg_library") or {}).items():
        if not key or not rel:
            continue
        add_scene("bg_library", {"name": str(key), "bg_key": str(key), "ref_images": [str(rel)]})
    # 4) 小说架构 / 记忆 / 短篇设定
    for c in (novel.get("architecture") or {}).get("characters") or []:
        add_char("architecture.characters", c)
    for c in (novel.get("memory") or {}).get("characters") or []:
        # 记忆里的 state 作为动态时间线初始版本来源
        s = _src_char("memory.characters", c)
        if not s or _is_stub_placeholder(s["name"], c):
            continue
        if str((c or {}).get("state") or "").strip():
            s["timeline_state"] = str(c.get("state")).strip()
            s["timeline_at"] = "小说现状"
        key = ("memory.characters", s["name"])
        if key not in seen_char_origins:
            seen_char_origins.add(key)
            chars.append(s)
    for c in (novel.get("short_story") or {}).get("characters") or []:
        add_char("short_story.characters", c)
    for c in (novel.get("short_drama") or {}).get("characters") or []:
        add_char("short_drama.characters", c)
    world = (novel.get("architecture") or {}).get("world") or {}
    for loc in world.get("locations") or world.get("scenes") or []:
        add_scene("architecture.world", loc)
    for loc in (novel.get("short_story") or {}).get("locations") or []:
        add_scene("short_story.locations", loc)
    for loc in (novel.get("short_drama") or {}).get("locations") or []:
        add_scene("short_drama.locations", loc)
    # 5) 大纲 / 剧本 / 分镜里出现过的角色名和场景名（只创建最小卡，不瞎补设定）
    outline = proj.get("episode_outline") or purify.get("episode_outline") or {}
    for ep in outline.get("episodes") or []:
        for nm in ep.get("characters") or ep.get("cast") or []:
            add_char("episode_outline", nm)
    for sp_ep in ((proj.get("screenplay") or {}).get("episodes") or []):
        for sc in sp_ep.get("scenes") or []:
            for nm in sc.get("cast") or []:
                add_char("screenplay", nm)
            loc_nm = sc.get("location") or sc.get("title")
            if loc_nm:
                add_scene("screenplay", {"name": loc_nm, "location": loc_nm})
        for cl in sp_ep.get("clips") or []:
            if cl.get("location"):
                add_scene("screenplay", {"name": cl.get("location")})
            for nm in cl.get("cast") or []:
                add_char("screenplay", nm)
    for ep in proj.get("episodes") or []:
        for cl in ep.get("clips") or []:
            sh = cl.get("shot") or {}
            for nm in sh.get("cast") or []:
                add_char("episodes.shots", nm)
            if sh.get("location"):
                add_scene("episodes.shots", {"name": sh.get("location")})
    # 6) 声线映射（已有声线锁）
    voice_map = dict(locks.get("voice_map") or {})
    voice_map.update(locks.get("voice_id_map") or {})
    collected_names = {s["name"] for s in chars}
    for name, vid in voice_map.items():
        if not name or not vid:
            continue
        nm = str(name).strip()
        # 只有占位声线映射、没有真实角色来源时不单独造卡
        if _is_stub_placeholder(nm, {}) and nm not in collected_names:
            skipped_voice_placeholders += 1
            continue
        chars.append(
            {
                "origin": "locks.voice_map",
                "name": nm,
                "fields": {"voice_id": str(vid).strip()},
                "ref_images": [],
                "raw": {},
            }
        )
    # 7) 章节提及统计（用于扫描报告，不直接造卡）
    chapters = novel.get("chapters") or []
    return {
        "characters": chars,
        "scenes": scenes,
        "scanned": {
            "chapters": len(chapters),
            "has_outline": bool(outline.get("episodes")),
            "lock_characters": max(0, len(locks.get("characters") or []) - skipped_lock_placeholders),
            "lock_locations": len(locks.get("locations") or []),
            "voice_map": max(0, len(voice_map) - skipped_voice_placeholders),
            "bg_library": len(proj.get("bg_library") or {}),
        },
    }


def _merge_sources_for_card(sources: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    return [s for s in sources if s.get("name") == name]


def _base_card_from_sources(name: str, kind: str, srcs: list[dict[str, Any]], *, scene_seq: int = 0) -> dict[str, Any]:
    """新卡：按来源优先级取每个字段的第一个非空值。"""
    card: dict[str, Any] = {
        "name": name,
        "kind": kind,
        "id": f"{'char' if kind == 'character' else 'scene'}_{_safe_id(name)}",
        "cn": {},
        "visual_anchor": {},
        "dynamic_state": {"base": "常态", "active_version_id": "", "versions": []},
    }
    field_order = CHAR_ALL_FIELDS if kind == "character" else SCENE_ALL_FIELDS
    for f in field_order:
        for s in srcs:
            v = (s.get("fields") or {}).get(f)
            if not _is_empty(v):
                set_field(card, f, v)
                break
    # ref_images：取第一个非空来源（已有视觉资产优先）
    for s in srcs:
        if s.get("ref_images"):
            if kind == "character":
                card.setdefault("asset_lock", {})["ref_images"] = list(s["ref_images"])
            else:
                card.setdefault("scene_lock", {})["ref_images"] = list(s["ref_images"])
            break
    # 动态时间线初始状态（来自小说记忆）
    for s in srcs:
        st = str(s.get("timeline_state") or "").strip()
        if st:
            card["dynamic_state"]["versions"].append(
                {
                    "id": "v1",
                    "at": str(s.get("timeline_at") or "").strip(),
                    "label": "小说初始状态",
                    "state": st,
                    "outfit": "",
                    "injury": "" if kind == "character" else "",
                    "damage": "" if kind == "scene" else "",
                    "note": "回填自 " + str(s.get("origin") or ""),
                    "ref_images": [],
                    "created_at": _now(),
                }
            )
            break
    if kind == "scene" and not get_field(card, "scene_id"):
        card["scene_id"] = f"scene_id_{scene_seq:03d}" if scene_seq else ""
    if kind == "character" and not get_field(card, "face_id"):
        card["face_id"] = f"face_{name}"
    return card


def _field_source_value(srcs: list[dict[str, Any]], field: str) -> tuple[Any, str]:
    for s in srcs:
        v = (s.get("fields") or {}).get(field)
        if not _is_empty(v):
            return v, str(s.get("origin") or "")
    return "", ""


def sync_preview(novel: dict | None, proj: dict | None = None) -> dict[str, Any]:
    """校验差异：不落盘，返回旧项目 → 故事设定库 的补全/冲突/保留计划。"""
    novel = novel or {}
    proj = proj or {}
    bible = load_bible(novel, proj)
    src = collect_sources(novel, proj)

    def build_kind(kind: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        cards = bible.get("characters" if kind == "character" else "scenes") or []
        srcs_all = src["characters"] if kind == "character" else src["scenes"]
        by_name: dict[str, list[dict[str, Any]]] = {}
        order: list[str] = []
        for s in srcs_all:
            nm = s["name"]
            if nm not in by_name:
                by_name[nm] = []
                order.append(nm)
            by_name[nm].append(s)
        out_plans: list[dict[str, Any]] = []
        new_cards: list[dict[str, Any]] = []
        updated_cards: list[dict[str, Any]] = []

        existing_by_name = {c.get("name"): c for c in cards if isinstance(c, dict)}
        all_names = [c.get("name") for c in cards if isinstance(c, dict)] + [n for n in order if n not in existing_by_name]
        field_order = CHAR_ALL_FIELDS if kind == "character" else SCENE_ALL_FIELDS
        seq = len(cards)
        for name in all_names:
            if not name:
                continue
            existing = existing_by_name.get(name)
            srcs = by_name.get(name) or []
            has_asset = bool(existing and card_has_asset(existing))
            plan: dict[str, Any] = {
                "name": name,
                "action": "existing" if existing else "new",
                "fills": [],
                "conflicts": [],
                "preserved": {},
                "source_origins": sorted({s["origin"] for s in srcs}),
            }
            if existing:
                card = copy.deepcopy(existing)
                # 保留信息
                if kind == "character":
                    plan["preserved"]["face_id"] = get_field(card, "face_id")
                    plan["preserved"]["ref_images"] = card_ref_images(card)
                    if get_field(card, "voice_id"):
                        plan["preserved"]["voice_id"] = get_field(card, "voice_id")
                else:
                    plan["preserved"]["scene_id"] = get_field(card, "scene_id")
                    plan["preserved"]["ref_images"] = card_ref_images(card)
                # 补缺 & 记录冲突
                for f in field_order:
                    cand, origin = _field_source_value(srcs, f)
                    if _is_empty(cand):
                        continue
                    cur = get_field(card, f)
                    # 语义别名：voice_id 也可能在 voice_map 里；face_id 绝不被源覆盖
                    if f in ("face_id", "scene_id", "bg_key"):
                        if _is_empty(cur):
                            set_field(card, f, cand)
                            plan["fills"].append({"field": f, "label": _FIELD_LABELS.get(f, f), "value": _short(cand), "from": origin})
                        elif not _values_equal(cur, cand):
                            plan["conflicts"].append(
                                {
                                    "key": f"{'characters' if kind == 'character' else 'scenes'}:{name}:{f}",
                                    "field": f,
                                    "label": _FIELD_LABELS.get(f, f),
                                    "existing": _short(cur),
                                    "source": _short(cand),
                                    "source_value": cand,
                                    "from": origin,
                                    "locked": True,
                                    "reason": "主标识已锁定，保留原值，不重新生成 ID",
                                }
                            )
                        continue
                    if f == "voice_id" and bool((card.get("voice_lock") or {}).get("locked")):
                        # 已锁声线：不自动覆盖，冲突弹窗可选（但默认保留）
                        if not _is_empty(cur) and not _values_equal(cur, cand):
                            plan["conflicts"].append(
                                {
                                    "key": f"{'characters' if kind == 'character' else 'scenes'}:{name}:{f}",
                                    "field": f,
                                    "label": _FIELD_LABELS.get(f, f),
                                    "existing": _short(cur),
                                    "source": _short(cand),
                                    "source_value": cand,
                                    "from": origin,
                                    "locked": False,
                                    "reason": "已有声线锁，默认保留；勾选后才替换",
                                }
                            )
                        elif _is_empty(cur):
                            set_field(card, f, cand)
                            plan["fills"].append({"field": f, "label": _FIELD_LABELS.get(f, f), "value": _short(cand), "from": origin})
                        continue
                    if _is_empty(cur):
                        set_field(card, f, cand)
                        plan["fills"].append({"field": f, "label": _FIELD_LABELS.get(f, f), "value": _short(cand), "from": origin})
                    elif not _values_equal(cur, cand):
                        plan["conflicts"].append(
                            {
                                "key": f"{'characters' if kind == 'character' else 'scenes'}:{name}:{f}",
                                "field": f,
                                "label": _FIELD_LABELS.get(f, f),
                                "existing": _short(cur),
                                "source": _short(cand),
                                "source_value": cand,
                                "from": origin,
                                "locked": False,
                                "reason": "已有核心设定优先，默认保留；勾选后才用来源替换",
                            }
                        )
                # ref_images 只补空
                if not card_ref_images(card):
                    for s in srcs:
                        if s.get("ref_images"):
                            if kind == "character":
                                card.setdefault("asset_lock", {})["ref_images"] = list(s["ref_images"])
                            else:
                                card.setdefault("scene_lock", {})["ref_images"] = list(s["ref_images"])
                            card["ref_images"] = list(s["ref_images"])
                            plan["fills"].append(
                                {"field": "ref_images", "label": "图片资产", "value": _short(s["ref_images"]), "from": s["origin"]}
                            )
                            break
                if has_asset:
                    plan["preserved"]["asset_locked"] = True
                # 记忆里的初始状态 → 若卡片无任何状态版本，追加一条（追加不覆盖母版）
                ds = card.setdefault("dynamic_state", {"base": "常态", "active_version_id": "", "versions": []})
                if not ds.get("versions"):
                    for s in srcs:
                        st = str(s.get("timeline_state") or "").strip()
                        if st:
                            ds["versions"].append(
                                {
                                    "id": "v1",
                                    "at": str(s.get("timeline_at") or "小说现状"),
                                    "label": "小说初始状态",
                                    "state": st,
                                    "note": "回填自 " + str(s.get("origin") or ""),
                                    "ref_images": [],
                                    "created_at": _now(),
                                }
                            )
                            plan["fills"].append({"field": "dynamic_state.versions", "label": "动态时间线状态", "value": _short(st), "from": s["origin"]})
                            break
                plan["card"] = normalize_card(card, kind=kind)
                updated_cards.append(plan["card"])
                out_plans.append(plan)
            else:
                seq += 1
                card = _base_card_from_sources(name, kind, srcs, scene_seq=seq)
                card = normalize_card(card, kind=kind)
                plan["fills"] = [
                    {
                        "field": f,
                        "label": _FIELD_LABELS.get(f, f),
                        "value": _short(get_field(card, f)),
                        "from": _field_source_value(srcs, f)[1],
                    }
                    for f in field_order
                    if not _is_empty(get_field(card, f))
                ]
                if card_ref_images(card):
                    plan["fills"].append({"field": "ref_images", "label": "图片资产", "value": _short(card_ref_images(card)), "from": "扫描"})
                # 新卡上多来源字段不一致：也作为冲突候选提示（默认采用高优先级来源）
                for f in field_order:
                    vals: list[tuple[Any, str]] = []
                    for s in srcs:
                        v = (s.get("fields") or {}).get(f)
                        if not _is_empty(v) and not any(_values_equal(v, x[0]) for x in vals):
                            vals.append((v, s["origin"]))
                    if len(vals) > 1:
                        _hard = f in ("face_id", "scene_id", "bg_key")
                        plan["conflicts"].append(
                            {
                                "key": f"{'characters' if kind == 'character' else 'scenes'}:{name}:{f}",
                                "field": f,
                                "label": _FIELD_LABELS.get(f, f),
                                "existing": _short(vals[0][0]),
                                "source": _short(vals[1][0]),
                                "source_value": vals[1][0],
                                "from": vals[1][1],
                                "locked": _hard,
                                "reason": f"采用高优先级来源（{vals[0][1]}）"
                                if not _hard
                                else "主标识已锁定，保留原值，不重新生成 ID",
                            }
                        )
                plan["card"] = card
                if kind == "character":
                    plan["preserved"]["face_id"] = get_field(card, "face_id")
                else:
                    plan["preserved"]["scene_id"] = get_field(card, "scene_id")
                if card_ref_images(card):
                    plan["preserved"]["asset_locked"] = True
                    plan["preserved"]["ref_images"] = card_ref_images(card)
                new_cards.append(card)
                out_plans.append(plan)
        return out_plans, new_cards, updated_cards

    char_plans, char_new, char_updated = build_kind("character")
    scene_plans, scene_new, scene_updated = build_kind("scene")
    fills = sum(len(p["fills"]) for p in char_plans + scene_plans)
    conflicts = [c for p in char_plans + scene_plans for c in p["conflicts"]]
    summary = {
        "existing_characters": len(bible.get("characters") or []),
        "existing_scenes": len(bible.get("scenes") or []),
        "new_characters": len(char_new),
        "new_scenes": len(scene_new),
        "fills": fills,
        "conflicts": len(conflicts),
        "locked_conflicts": sum(1 for c in conflicts if c.get("locked")),
        "preserved_face_ids": [
            p["preserved"]["face_id"]
            for p in char_plans
            if p.get("preserved", {}).get("face_id")
        ],
        "preserved_scene_ids": [
            p["preserved"]["scene_id"]
            for p in scene_plans
            if p.get("preserved", {}).get("scene_id")
        ],
        "preserved_assets": sum(
            1
            for p in char_plans + scene_plans
            if p.get("preserved", {}).get("asset_locked")
        ),
        "sources": src.get("scanned") or {},
    }
    merged_bible = normalize_story_bible(
        {
            **bible,
            "characters": char_updated + char_new,
            "scenes": scene_updated + scene_new,
        }
    )
    return {
        "ok": True,
        "summary": summary,
        "characters": char_plans,
        "scenes": scene_plans,
        "conflicts": conflicts,
        "scanned": src.get("scanned") or {},
        "story_bible": bible,
        "merged_bible": merged_bible,
        "characters_new_cards": char_new,
        "scenes_new_cards": scene_new,
        "characters_cards": char_updated,
        "scenes_cards": scene_updated,
    }


def sync_apply(
    novel: dict | None,
    proj: dict | None = None,
    *,
    resolutions: dict[str, str] | None = None,
) -> dict[str, Any]:
    """执行回填：只补缺失字段；冲突字段默认保留已有值，只有 resolutions 显式指定
    ``"use_source"`` 且非硬锁才替换。已有定妆图/场景图的 face_id/scene_id 永不重生成。
    """
    resolutions = resolutions or {}
    preview = sync_preview(novel, proj)
    novel = novel or {}
    proj = proj or {}
    # 预览里已经算好「只补缺失 + 新建卡」后的合并结果；冲突字段此时仍是已有值
    bible = normalize_story_bible(preview.get("merged_bible") or preview.get("story_bible"))
    plans = {p["name"]: p for p in preview["characters"] + preview["scenes"]}
    applied_resolutions: list[dict[str, Any]] = []

    # 应用用户显式选择的冲突
    for kind in ("character", "scene"):
        key = "characters" if kind == "character" else "scenes"
        for card in bible.get(key) or []:
            plan = plans.get(card.get("name"))
            if not plan:
                continue
            for conf in plan.get("conflicts") or []:
                ck = conf["key"]
                if str(resolutions.get(ck) or "").strip() != "use_source":
                    continue
                if conf.get("locked"):
                    applied_resolutions.append({**conf, "applied": False, "note": "locked"})
                    continue
                new_val = conf.get("source_value", conf["source"])
                set_field(card, conf["field"], new_val)
                if kind == "character" and conf["field"] == "voice_id":
                    vlock = card.setdefault("voice_lock", {})
                    vlock["voice_id"] = new_val
                    vlock["locked"] = True
                applied_resolutions.append({**conf, "applied": True})

    # 同步结构化归一（保证扁平字段与嵌套一致）
    bible = normalize_story_bible(bible)
    bible["updated_at"] = _now()
    bible["source"] = "sync_from_novel"
    sm = dict(bible.get("sync_meta") or {})
    sm.update(
        {
            "last_sync_at": _now(),
            "last_summary": preview.get("summary") or {},
            "applied_resolutions": applied_resolutions,
        }
    )
    bible["sync_meta"] = sm
    diff = {k: v for k, v in preview.items() if k not in {"story_bible", "merged_bible"}}
    return {
        "ok": True,
        "applied": True,
        "diff": diff,
        "story_bible": bible,
        "applied_resolutions": applied_resolutions,
    }



def state_overlay_en(card: dict[str, Any], version_id: str = "") -> str:
    """动态状态的英文部分（仅供 Flux 首帧英文 Prompt 叠加；无英文则返回空）。"""
    ver = active_state_version(card, version_id)
    if not ver:
        return ""
    bits = []
    for key in ("state_en", "outfit_en", "injury_en", "damage_en", "label_en", "note_en"):
        val = str(ver.get(key) or "").strip()
        if val:
            bits.append(val)
    return ", ".join(bits)


def shot_bible_overlay_en(bible: dict[str, Any], shot: dict[str, Any]) -> str:
    """首帧 Flux 用的英文动态状态叠加（无状态版本/无英文时为空，不影响旧 Prompt）。"""
    from app.video.prompt_en import has_cjk

    b = normalize_story_bible(bible)
    bits: list[str] = []
    cast = shot.get("cast") or []
    if isinstance(cast, str):
        cast = [cast]
    cmap = bible_index(b, "character")
    ver_hint = str(shot.get("card_state") or shot.get("state_version") or shot.get("state_version_id") or "").strip()
    for name in cast:
        card = cmap.get(str(name)) or next((c for n, c in cmap.items() if name and (name in n or n in name)), None)
        if card:
            en = state_overlay_en(card, ver_hint)
            if en and not has_cjk(en):
                bits.append(en)
    loc = str(shot.get("location") or shot.get("bg_key") or "").strip()
    if loc:
        smap = bible_index(b, "scene")
        sc = smap.get(loc) or next((s for n, s in smap.items() if loc in n or n in loc), None)
        if sc:
            en = state_overlay_en(sc, ver_hint)
            if en and not has_cjk(en):
                bits.append(en)
    return ", ".join(dict.fromkeys(bits))


def append_discovered_cards(
    bible: dict[str, Any],
    *,
    characters: list[dict[str, Any]] | None = None,
    locations: list[dict[str, Any]] | None = None,
    source: str = "episode_parse",
) -> tuple[dict[str, Any], list[str], list[str]]:
    """集解析新发现的角色/场景：只追加库里没有的新卡，绝不动已有卡。"""
    b = normalize_story_bible(bible)
    added_chars: list[str] = []
    added_scenes: list[str] = []
    for kind, key, items in (
        ("character", "characters", characters or []),
        ("scene", "scenes", locations or []),
    ):
        have = {c.get("name") for c in b.get(key) or []}
        for raw in items:
            if not isinstance(raw, dict):
                continue
            nm = str(raw.get("name") or "").strip()
            if not nm or nm in have:
                continue
            src = _src_char(source, raw) if kind == "character" else _src_scene(source, raw)
            if not src:
                continue
            srcs = [src]
            seq = len(b.get(key) or [])
            card = _base_card_from_sources(nm, kind, srcs, scene_seq=seq + 1)
            card = normalize_card(card, kind=kind)
            b.setdefault(key, []).append(card)
            have.add(nm)
            if kind == "character":
                added_chars.append(nm)
            else:
                added_scenes.append(nm)
    if added_chars or added_scenes:
        b["updated_at"] = _now()
        b["source"] = source
    return b, added_chars, added_scenes


def merge_ref_images_into_card(
    bible: dict[str, Any],
    *,
    kind: str,
    name: str,
    ref_images: list[str] | None = None,
    face_id: str = "",
    scene_id: str = "",
    bg_key: str = "",
    ref_provider: str = "",
    ref_placeholder: bool | None = None,
    fill_visual_if_empty: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """把新生成的图片资产写回卡片母版锁（只写 base 母版；绝不改动/清空已有状态版本）。"""
    b = normalize_story_bible(bible)
    c = find_card(b, kind, name)
    if not c:
        return b, False
    changed = False
    lock_key = "asset_lock" if kind == "character" else "scene_lock"
    lock = c.setdefault(lock_key, {})
    if ref_images:
        # 母版图替换为新生成的主图（重绘时允许覆盖 base 母版，但状态版本 ref_images 不受影响）
        if list(ref_images) != list(lock.get("ref_images") or []):
            lock["ref_images"] = [str(r) for r in ref_images if r]
            c["ref_images"] = list(lock["ref_images"])
            changed = True
        lock["locked"] = True
    if kind == "character" and face_id:
        if lock.get("face_id") != face_id:
            lock["face_id"] = face_id
            c["face_id"] = face_id
            changed = True
    if kind == "scene":
        if scene_id and lock.get("scene_id") != scene_id:
            lock["scene_id"] = scene_id
            c["scene_id"] = scene_id
            changed = True
        if bg_key and (c.get("bg_key") != bg_key or lock.get("bg_key") != bg_key):
            c["bg_key"] = bg_key
            lock["bg_key"] = bg_key
            changed = True
    if ref_provider and lock.get("ref_provider") != ref_provider:
        lock["ref_provider"] = ref_provider
        c["ref_provider"] = ref_provider
        changed = True
    if ref_placeholder is not None and bool(lock.get("ref_placeholder")) != bool(ref_placeholder):
        lock["ref_placeholder"] = bool(ref_placeholder)
        c["ref_placeholder"] = bool(ref_placeholder)
        changed = True
    for f, v in (fill_visual_if_empty or {}).items():
        if not _is_empty(v) and _is_empty(get_field(c, f)):
            set_field(c, f, v)
            changed = True
    if changed:
        b["updated_at"] = _now()
    return normalize_story_bible(b), changed

def find_card(bible: dict[str, Any], kind: str, name: str) -> dict[str, Any] | None:
    key = "characters" if kind == "character" else "scenes"
    name = str(name or "").strip()
    for c in (bible or {}).get(key) or []:
        if str(c.get("name") or "").strip() == name:
            return c
    return None


def update_card_fields(
    bible: dict[str, Any],
    *,
    kind: str,
    name: str,
    updates: dict[str, Any],
) -> dict[str, Any]:
    """编辑卡片文本/锚点字段（不动 face_id/scene_id/ref_images 母版锁）。"""
    b = normalize_story_bible(bible)
    card = find_card(b, kind, name)
    if not card:
        raise ValueError(f"设定库找不到卡片：{name}")
    allowed = set(CHAR_ALL_FIELDS if kind == "character" else SCENE_ALL_FIELDS)
    for f, v in (updates or {}).items():
        if f in allowed and f not in {"face_id", "scene_id", "voice_id"}:
            set_field(card, f, "" if v is None else str(v).strip())
    b["updated_at"] = _now()
    b["source"] = "manual_edit"
    out = normalize_story_bible(b)
    return {"bible": out, "card": find_card(out, kind, name)}


def card_summary(card: dict[str, Any]) -> dict[str, Any]:
    """给 UI/日志用的精简卡摘要。"""
    return {
        "name": card.get("name"),
        "id": card.get("id"),
        "kind": card.get("kind"),
        "face_id": get_field(card, "face_id") if card.get("kind") == "character" else "",
        "scene_id": get_field(card, "scene_id") if card.get("kind") == "scene" else "",
        "voice_id": get_field(card, "voice_id") if card.get("kind") == "character" else "",
        "has_asset": card_has_asset(card),
        "ref_images": card_ref_images(card),
        "versions": len((card.get("dynamic_state") or {}).get("versions") or []),
    }

"""Pull character / setting bible from novel architecture + memory for video crew."""

from __future__ import annotations

from typing import Any


def _merge_char(base: dict, extra: dict) -> dict:
    out = dict(base)
    for k, v in (extra or {}).items():
        if v is None or v == "" or v == []:
            continue
        if k not in out or not out.get(k):
            out[k] = v
        elif k == "state" and out.get("state") != v:
            out["state"] = v  # prefer live memory state
        elif k in {"appearance", "look", "identity", "desire", "flaw", "arc", "role"} and not out.get(k):
            out[k] = v
    # normalize appearance from common fields
    if not out.get("appearance"):
        bits = [
            out.get("look"),
            out.get("identity"),
            out.get("visual"),
            out.get("description"),
        ]
        out["appearance"] = "；".join(str(b) for b in bits if b)[:240]
    return out


def character_bible(novel: dict | None) -> list[dict[str, Any]]:
    """Merge architecture.characters + memory.characters (+ idea casts if any)."""
    novel = novel or {}
    by_name: dict[str, dict] = {}
    sources = [
        ((novel.get("architecture") or {}).get("characters") or []),
        ((novel.get("memory") or {}).get("characters") or []),
        ((novel.get("idea") or {}).get("characters") or []),
    ]
    for group in sources:
        for raw in group:
            if not isinstance(raw, dict):
                continue
            name = (raw.get("name") or "").strip()
            if not name:
                continue
            by_name[name] = _merge_char(by_name.get(name) or {"name": name}, raw)
    # world/setting may list people
    world = (novel.get("architecture") or {}).get("world") or {}
    for raw in world.get("key_figures") or world.get("characters") or []:
        if isinstance(raw, dict) and raw.get("name"):
            name = str(raw["name"]).strip()
            by_name[name] = _merge_char(by_name.get(name) or {"name": name}, raw)
    cards = list(by_name.values())
    # stable: protagonists first
    def rank(c: dict) -> tuple:
        role = str(c.get("role") or "")
        pri = 0 if any(x in role for x in ("主角", "主", "protagonist")) else 1
        return (pri, c.get("name") or "")

    cards.sort(key=rank)
    return cards


def setting_bible(novel: dict | None) -> dict[str, Any]:
    novel = novel or {}
    arch = novel.get("architecture") or {}
    meta = novel.get("meta") or {}
    world = arch.get("world") if isinstance(arch.get("world"), dict) else {}
    compass = novel.get("compass") or {}
    facts = list((novel.get("memory") or {}).get("world_facts") or [])[:12]
    return {
        "title": meta.get("title") or "",
        "topic": meta.get("topic") or "",
        "genre": meta.get("genre") or "",
        "style": meta.get("style") or arch.get("style_notes") or "",
        "core_seed": arch.get("core_seed") or "",
        "world": world,
        "compass": compass,
        "world_facts": facts,
        "locations": list(world.get("locations") or world.get("places") or [])[:12],
        "rules": list(world.get("rules") or world.get("systems") or [])[:8],
    }


def format_character_block(chars: list[dict] | None, *, limit: int = 12) -> str:
    lines = []
    for c in (chars or [])[:limit]:
        name = c.get("name") or "?"
        role = c.get("role") or ""
        appearance = c.get("appearance") or c.get("identity") or ""
        desire = c.get("desire") or ""
        flaw = c.get("flaw") or ""
        state = c.get("state") or ""
        arc = c.get("arc") or ""
        lines.append(
            f"- {name}"
            + (f"（{role}）" if role else "")
            + (f"｜外貌/身份：{appearance}" if appearance else "")
            + (f"｜欲望：{desire}" if desire else "")
            + (f"｜缺陷：{flaw}" if flaw else "")
            + (f"｜现状：{state}" if state else "")
            + (f"｜弧光：{arc}" if arc else "")
        )
    return "\n".join(lines) if lines else "- （尚无人设，请从正文推断并固定姓名）"


def format_setting_block(setting: dict | None) -> str:
    s = setting or {}
    lines = [
        f"书名：{s.get('title') or ''}",
        f"题材：{s.get('topic') or ''}",
        f"类型：{s.get('genre') or ''}",
        f"文风：{s.get('style') or ''}",
        f"核心种子：{s.get('core_seed') or ''}",
    ]
    world = s.get("world") or {}
    if world:
        lines.append(f"世界观摘要：{str(world)[:800]}")
    if s.get("locations"):
        lines.append("地点：" + "、".join(str(x) for x in s["locations"][:8]))
    if s.get("rules"):
        lines.append("规则：" + "；".join(str(x) for x in s["rules"][:6]))
    if s.get("world_facts"):
        lines.append("已知事实：")
        for f in s["world_facts"][:8]:
            if isinstance(f, dict):
                lines.append(f"  - {f.get('fact') or f.get('content') or f}")
            else:
                lines.append(f"  - {f}")
    return "\n".join(lines)


def novel_bible_text(novel: dict | None) -> str:
    chars = character_bible(novel)
    setting = setting_bible(novel)
    return (
        "【小说设定】\n"
        + format_setting_block(setting)
        + "\n\n【人物介绍 / 人设】\n"
        + format_character_block(chars)
    )


def ref_prompt_for_character(ch: dict, *, style_label: str = "真人", aspect: str = "16:9") -> str:
    name = ch.get("name") or "角色"
    appearance = ch.get("appearance") or ch.get("identity") or ""
    role = ch.get("role") or ""
    wardrobe = "、".join(ch.get("wardrobe") or []) if isinstance(ch.get("wardrobe"), list) else (ch.get("wardrobe") or "")
    bits = [
        f"character face reference sheet of {name}",
        appearance,
        role,
        wardrobe,
        f"{style_label} style",
        f"{aspect} frame",
        "consistent face, front three-quarter view, same identity always",
    ]
    return ", ".join(str(b) for b in bits if b)


def shot_cast_prompt_suffix(shot: dict, locks: dict) -> str:
    """Append locked character appearance into image prompt."""
    chars = {c.get("name"): c for c in (locks.get("characters") or []) if c.get("name")}
    for c in list(chars.values()):
        for a in c.get("aliases") or []:
            chars[str(a)] = c
    bits = []
    for name in shot.get("cast") or []:
        ch = chars.get(name) or next((c for n, c in chars.items() if name in n or n in name), None)
        if not ch:
            continue
        appearance = ch.get("appearance") or ch.get("ref_prompt") or ch.get("identity") or ""
        bits.append(f"{ch.get('name')}: {appearance}"[:160])
    return " | cast look: " + " / ".join(bits) if bits else ""


def seed_locks_from_novel(novel: dict | None, *, style: str = "live", aspect: str = "16:9") -> dict:
    """Deterministic locks from novel bible (no LLM)."""
    from app.video.face_lock import harden_locks
    from app.video.render_spec import STYLE_PRESETS, normalize_aspect, normalize_style

    style_n = normalize_style(style)
    aspect_n = normalize_aspect(aspect)
    label = STYLE_PRESETS[style_n]["label"]
    chars = []
    for c in character_bible(novel):
        name = c.get("name") or ""
        if not name:
            continue
        entry = {
            "name": name,
            "face_id": f"face_{name}",
            "role": c.get("role") or "",
            "appearance": c.get("appearance") or c.get("identity") or "",
            "identity": c.get("identity") or "",
            "desire": c.get("desire") or "",
            "flaw": c.get("flaw") or "",
            "state": c.get("state") or "",
            "wardrobe": c.get("wardrobe") or [],
            "props": c.get("props") or [],
            "do_not": ["随意改脸", "换脸", "换发型到无法辨认"],
            "ref_prompt": ref_prompt_for_character(c, style_label=label, aspect=aspect_n),
            "ip_adapter": {"enabled": True, "weight": 0.85, "model": "ip-adapter-sdxl"},
            "source": "novel_setting",
        }
        chars.append(entry)
    setting = setting_bible(novel)
    locs = []
    for i, loc in enumerate(setting.get("locations") or []):
        if isinstance(loc, dict):
            name = loc.get("name") or f"场景{i+1}"
            mood = loc.get("mood") or loc.get("desc") or ""
        else:
            name, mood = str(loc), ""
        locs.append(
            {
                "id": f"L{i+1}",
                "name": name,
                "mood": mood,
                "ref_prompt": f"location establishing shot, {name}, {mood}, {label}, {aspect_n}",
            }
        )
    locks = {
        "style": {
            "seed": f"novel-{(setting.get('title') or 'story')[:24]}",
            "palette": "",
            "lens": "35mm",
            "medium": label,
            "aspect": aspect_n,
            "visual_style": style_n,
            "visual_style_label": label,
            "face_lock_policy": "strict",
            "ip_adapter_required": True,
            "from_novel": True,
        },
        "characters": chars
        or [
            {
                "name": "主角",
                "face_id": "face_主角",
                "appearance": "",
                "ref_prompt": ref_prompt_for_character({"name": "主角"}, style_label=label, aspect=aspect_n),
                "do_not": ["随意改脸", "换脸"],
                "ip_adapter": {"enabled": True, "weight": 0.85, "model": "ip-adapter-sdxl"},
                "source": "fallback",
            }
        ],
        "locations": locs or [{"id": "L1", "name": "主场景", "mood": "", "ref_prompt": f"main set, {label}, {aspect_n}"}],
    }
    return harden_locks(locks)

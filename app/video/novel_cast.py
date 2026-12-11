"""Pull character / setting bible from novel architecture + memory for video crew."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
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
        gender = c.get("gender") or ""
        age = c.get("age") or ""
        hair = c.get("hair") or ""
        desire = c.get("desire") or ""
        flaw = c.get("flaw") or ""
        state = c.get("state") or ""
        arc = c.get("arc") or ""
        trait = "｜".join(
            x
            for x in (
                f"性别:{gender}" if gender else "",
                f"年龄:{age}" if age else "",
                f"发型:{hair}" if hair else "",
            )
            if x
        )
        lines.append(
            f"- {name}"
            + (f"（{role}）" if role else "")
            + (f"｜{trait}" if trait else "")
            + (f"｜外貌/身份：{appearance}" if appearance else "")
            + (f"｜欲望：{desire}" if desire else "")
            + (f"｜缺陷：{flaw}" if flaw else "")
            + (f"｜现状：{state}" if state else "")
            + (f"｜弧光：{arc}" if arc else "")
        )
    return "\n".join(lines) if lines else "- （尚无人设，请从正文推断并固定姓名）"


_GENDER_MALE = re.compile(r"(男性|男人|男子|男生|小伙|大叔|少年|男主|先生|男孩|男员工|男同事|他是|他的)")
_GENDER_FEMALE = re.compile(r"(女性|女人|女子|女生|姑娘|少女|女主|女士|小姐|女孩|女员工|女同事|她是|她的)")
_AGE_RE = re.compile(r"(\d{1,2})\s*岁")
_HAIR_RE = re.compile(
    r"((?:短|长|中长|齐肩|及腰|微卷|卷发|直|马尾|丸子|披肩|寸头|光头|爆炸)[^，。；,\s]{0,6}发"
    r"|短发|长发|卷发|直发|马尾|丸子头|披肩发|寸头|光头|齐肩发|中长发)"
)
_NOTE_MALE = re.compile(r"(改成?男|性别\s*[:=：]?\s*男|男性|男人)")
_NOTE_FEMALE = re.compile(r"(改成?女|性别\s*[:=：]?\s*女|女性|女人)")
_FEMALE_NAME_CHARS = set("芳娟敏静丽艳红霞玲婷燕萍娜雪梅慧颖芬芝蓉霞琳")
_MALE_NAME_CHARS = set("刚强伟勇军峰磊斌涛超明辉鹏龙杰")


def _parse_traits_from_text(text: str) -> dict[str, Any]:
    t = text or ""
    out: dict[str, Any] = {}
    if _GENDER_FEMALE.search(t) and not _GENDER_MALE.search(t):
        out["gender"] = "女"
    elif _GENDER_MALE.search(t) and not _GENDER_FEMALE.search(t):
        out["gender"] = "男"
    m = _AGE_RE.search(t)
    if m:
        try:
            out["age"] = int(m.group(1))
        except ValueError:
            pass
    hm = _HAIR_RE.search(t)
    if hm:
        out["hair"] = hm.group(1)
    return out


def _infer_gender_from_name(name: str) -> str:
    given = (name or "").strip()
    if not given:
        return ""
    # strip common surnames (1 char) for heuristic
    body = given[1:] if len(given) >= 2 else given
    f = sum(1 for ch in body if ch in _FEMALE_NAME_CHARS)
    m = sum(1 for ch in body if ch in _MALE_NAME_CHARS)
    if "姐" in given or "妹" in given or given.endswith("女"):
        return "女"
    if "哥" in given or "弟" in given or given.endswith("男"):
        return "男"
    if f > m:
        return "女"
    if m > f:
        return "男"
    return ""


def _infer_gender_from_novel(name: str, novel: dict | None) -> str:
    if not name or not novel:
        return ""
    parts = []
    for ch in novel.get("chapters") or []:
        body = (ch.get("text") or ch.get("draft") or "").strip()
        if body:
            parts.append(body)
    blob = "\n".join(parts)
    if not blob or name not in blob:
        return ""
    male = female = 0
    for m in re.finditer(re.escape(name), blob):
        window = blob[max(0, m.start() - 12) : m.end() + 24]
        male += len(re.findall(r"他", window))
        female += len(re.findall(r"她", window))
    if male > female + 1:
        return "男"
    if female > male + 1:
        return "女"
    return ""


def apply_redraw_note_traits(ch: dict, note: str) -> dict:
    """Optional redraw note may override gender / age / hair."""
    suggestion = (note or "").strip()
    if not suggestion:
        return ch
    out = dict(ch)
    if _NOTE_FEMALE.search(suggestion):
        out["gender"] = "女"
    elif _NOTE_MALE.search(suggestion):
        out["gender"] = "男"
    parsed = _parse_traits_from_text(suggestion)
    if parsed.get("age"):
        out["age"] = parsed["age"]
    if parsed.get("hair"):
        out["hair"] = parsed["hair"]
    out["rework_note"] = suggestion
    return out


def note_changes_identity(note: str) -> bool:
    suggestion = (note or "").strip()
    if not suggestion:
        return False
    if _NOTE_FEMALE.search(suggestion) or _NOTE_MALE.search(suggestion):
        return True
    if _HAIR_RE.search(suggestion) or _AGE_RE.search(suggestion):
        return True
    return any(k in suggestion for k in ("发型", "性别", "年龄", "长发", "短发", "换脸", "改成"))


def enrich_character_traits(
    ch: dict,
    novel: dict | None = None,
    *,
    note: str = "",
) -> dict:
    """Force structured gender/age/hair from novel setting (+ optional redraw note)."""
    out = dict(ch or {})
    name = (out.get("name") or "").strip() or "角色"
    out["name"] = name
    text_blob = " ".join(
        str(out.get(k) or "")
        for k in ("appearance", "identity", "look", "visual", "description", "ref_prompt", "role")
    )
    parsed = _parse_traits_from_text(text_blob)
    gender = (out.get("gender") or parsed.get("gender") or "").strip()
    age = out.get("age") or parsed.get("age")
    hair = (out.get("hair") or parsed.get("hair") or "").strip()
    if not gender:
        gender = _infer_gender_from_novel(name, novel) or _infer_gender_from_name(name)
    # role-based soft hints
    role = str(out.get("role") or "")
    if not gender:
        if any(x in role for x in ("女主", "女配", "女士")):
            gender = "女"
        elif any(x in role for x in ("男主", "男配", "先生")):
            gender = "男"
    if not hair:
        # workplace short-drama defaults by gender once known
        if gender == "女":
            hair = "齐肩直发"
        elif gender == "男":
            hair = "短发"
    if not age:
        age = 28 if (out.get("role") or "") else 30
    try:
        age = int(age)
    except (TypeError, ValueError):
        age = 30
    out["gender"] = gender or "男"
    out["age"] = age
    out["hair"] = hair or "短发"
    # keep appearance string enriched
    ap = (out.get("appearance") or "").strip()
    lock_line = f"{out['gender']}性，{out['age']}岁，发型{out['hair']}"
    if lock_line not in ap:
        out["appearance"] = f"{lock_line}" + (f"；{ap}" if ap else "")
    # stable unique face_id — never face_xxx / shared placeholders
    fid = str(out.get("face_id") or "")
    if (not fid) or ("xxx" in fid.lower()) or fid in {"face_", "face"}:
        out["face_id"] = f"face_{name}"
    else:
        # still bind to this name to avoid cross-character seed collision
        if not fid.endswith(name) and f"face_{name}" != fid:
            out["face_id"] = f"face_{name}"
    out = apply_redraw_note_traits(out, note)
    # re-sync appearance after note overrides
    lock_line = f"{out.get('gender')}性，{out.get('age')}岁，发型{out.get('hair')}"
    ap2 = (out.get("appearance") or "").strip()
    if lock_line.split("，")[0] not in ap2:
        out["appearance"] = f"{lock_line}" + (f"；{ap2}" if ap2 else "")
    out["seed"] = face_seed_key(out)
    out["traits_locked"] = True
    return out


def face_seed_key(ch: dict, *, nonce: str = "") -> str:
    """Per-character independent seed string (never shared across cast)."""
    name = (ch.get("name") or "char").strip()
    face_id = ch.get("face_id") or f"face_{name}"
    raw = "|".join(
        [
            str(face_id),
            name,
            str(ch.get("gender") or ""),
            str(ch.get("age") or ""),
            str(ch.get("hair") or ""),
            str(ch.get("appearance") or "")[:96],
            str(ch.get("rework_note") or "")[:64],
            nonce,
        ]
    )
    # include digest so tiny trait diffs still diverge seeds strongly
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]
    return f"{face_id}::{digest}::{nonce or '0'}"


def file_md5(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def face_file_is_duplicate(path: Path, refs_dir: Path) -> tuple[bool, str]:
    """True if another *_face.png shares the same bytes."""
    if not path.is_file():
        return False, ""
    mine = file_md5(path)
    for other in refs_dir.glob("*_face.png"):
        if other.resolve() == path.resolve():
            continue
        try:
            if other.is_file() and file_md5(other) == mine:
                return True, other.name
        except OSError:
            continue
    return False, ""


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


def ref_prompt_for_character(
    ch: dict,
    *,
    style_label: str = "真人",
    aspect: str = "16:9",
    note: str = "",
) -> str:
    """English-only costume reference prompt for Flux/SDXL.

    Chinese names are identifiers only and are not sent; gender/hair/appearance/
    role/wardrobe/redraw notes are translated to English (unknown Chinese dropped).
    """
    from app.video.prompt_en import english_only, gender_en, has_cjk, visual_en

    enriched = enrich_character_traits(ch, note=note)
    name = str(enriched.get("name") or "").strip()
    gender = enriched.get("gender") or "男"
    age = enriched.get("age") or 30
    hair = enriched.get("hair") or "短发"
    # Prefer model-written English description so dictionary gaps do not drop details
    desc_en = str(
        enriched.get("description_en")
        or ch.get("description_en")
        or enriched.get("appearance_en")
        or ""
    ).strip()
    appearance = enriched.get("appearance") or enriched.get("identity") or ""
    role = enriched.get("role") or ""
    wardrobe = (
        ", ".join(str(w) for w in (enriched.get("wardrobe") or []))
        if isinstance(enriched.get("wardrobe"), list)
        else (enriched.get("wardrobe") or "")
    )
    g = gender_en(gender)
    subject = "woman" if g == "female" else "man"
    from app.video.face_weights import CAST_REF_PROMPT_SUFFIX

    appearance_bit = ""
    if desc_en and not has_cjk(desc_en):
        appearance_bit = desc_en
    else:
        appearance_bit = visual_en(appearance)
    bits = [
        "solo character face reference sheet",
        # Latin names may be kept as identifiers; Chinese names are omitted
        f"of {name}" if name and not has_cjk(name) else "",
        f"MUST be {g} {subject}",
        f"{age} years old",
        f"hairstyle: {visual_en(hair)}" if visual_en(hair) else "",
        appearance_bit,
        visual_en(role),
        f"wearing {visual_en(wardrobe)}" if visual_en(wardrobe) else "",
        f"{visual_en(style_label)} style" if visual_en(style_label) else "",
        f"{aspect} frame" if not has_cjk(aspect) else "",
        "one person only, distinct unique face identity",
        "do not reuse another character's face or hairstyle",
        CAST_REF_PROMPT_SUFFIX,  # 正面平光头肩定妆标准
    ]
    suggestion = (note or enriched.get("rework_note") or "").strip()
    if suggestion and visual_en(suggestion):
        bits.append(f"user redraw note: {visual_en(suggestion)}")
    return english_only(", ".join(str(b) for b in bits if b))


def scene_prompt_for_location(loc_name: str, existing: dict | None = None) -> str:
    """English-only empty background plate prompt for scene library images."""
    from app.video.prompt_en import english_only, visual_en

    existing = existing or {}
    bits = ["empty establishing background plate"]
    stored = str(existing.get("ref_prompt") or "").strip()
    detail = visual_en(stored) if stored else ""
    name_en = visual_en(loc_name)
    if detail:
        bits.append(detail)
    if name_en and name_en.lower() not in detail.lower():
        bits.append(name_en)
    for k in ("visual", "environment", "description", "desc", "mood", "lighting"):
        v = visual_en(existing.get(k) or "")
        if v and v.lower() not in ", ".join(bits).lower():
            bits.append(v)
    bits += ["no people", "cinematic set", "reusable scene library"]
    seen: set[str] = set()
    out = []
    for b in bits:
        for part in (x.strip() for x in str(b).split(",")):
            if part and part.lower() not in seen:
                seen.add(part.lower())
                out.append(part)
    return english_only(", ".join(out))


def prepare_character_lock(
    ch: dict,
    novel: dict | None = None,
    *,
    style_label: str = "真人",
    aspect: str = "16:9",
    note: str = "",
) -> dict:
    """Enrich traits from novel, force unique face_id/seed, rebuild ref_prompt."""
    out = enrich_character_traits(ch, novel, note=note)
    out["ref_prompt"] = ref_prompt_for_character(out, style_label=style_label, aspect=aspect, note=note)
    out["seed"] = face_seed_key(out)
    do_not = list(out.get("do_not") or [])
    for rule in ("随意改脸", "换脸", "换发型串人", "复用他人参考图", "改性别漂移"):
        if rule not in do_not:
            do_not.append(rule)
    out["do_not"] = do_not
    return out


def shot_cast_prompt_suffix(shot: dict, locks: dict) -> str:
    """Append English cast look only into Flux prompt.

    Never inject Face_ID / Scene_ID / Chinese names. IP-Adapter receives ref images
    in code; the text prompt stays CJK-free.
    """
    from app.video.prompt_en import has_cjk

    chars = {c.get("name"): c for c in (locks.get("characters") or []) if c.get("name")}
    for c in list(chars.values()):
        for a in c.get("aliases") or []:
            chars[str(a)] = c
    bits = []
    cast = shot.get("cast") or []
    if isinstance(cast, str):
        cast = [cast]
    for name in cast:
        if not name or str(name) == "MISSING":
            continue
        ch = chars.get(name) or next((c for n, c in chars.items() if name in n or n in name), None)
        if not ch:
            continue
        desc_en = str(ch.get("description_en") or "").strip()
        if desc_en and not has_cjk(desc_en):
            bits.append(desc_en)
        else:
            stored = str(ch.get("ref_prompt") or "").strip()
            if stored and not has_cjk(stored):
                bits.append(stored[:160])
            # do NOT fall back to dictionary visual_en here for Flux cast look
    return (" | cast look: " + " / ".join(bits)) if bits else ""


def seed_locks_from_novel(novel: dict | None, *, style: str = "live", aspect: str = "16:9") -> dict:
    """Deterministic locks from novel bible (no LLM)."""
    from app.video.face_lock import harden_locks
    from app.video.face_weights import default_ip_adapter
    from app.video.render_spec import STYLE_PRESETS, normalize_aspect, normalize_style

    style_n = normalize_style(style)
    aspect_n = normalize_aspect(aspect)
    label = STYLE_PRESETS[style_n]["label"]
    chars = []
    for c in character_bible(novel):
        name = c.get("name") or ""
        if not name:
            continue
        entry = prepare_character_lock(
            {
                "name": name,
                "role": c.get("role") or "",
                "appearance": c.get("appearance") or c.get("identity") or "",
                "identity": c.get("identity") or "",
                "desire": c.get("desire") or "",
                "flaw": c.get("flaw") or "",
                "state": c.get("state") or "",
                "wardrobe": c.get("wardrobe") or [],
                "props": c.get("props") or [],
                "gender": c.get("gender") or "",
                "age": c.get("age") or "",
                "hair": c.get("hair") or "",
                "ip_adapter": default_ip_adapter(),
                "source": "novel_setting",
            },
            novel,
            style_label=label,
            aspect=aspect_n,
        )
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
                "ip_adapter": default_ip_adapter(),
                "source": "fallback",
            }
        ],
        "locations": locs or [{"id": "L1", "name": "主场景", "mood": "", "ref_prompt": f"main set, {label}, {aspect_n}"}],
    }
    return harden_locks(locks)

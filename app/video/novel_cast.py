"""Pull character / setting bible from novel architecture + memory for video crew."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from app.video.prompt_en import english_only, has_cjk, visual_en

# —— Flux 生图 Prompt 强制骨架 ——
# 模型漏写这些词时由代码补齐，保证定妆 / 空镜输出稳定可用。
# 注意：「character design sheet」是二次元人物设定集的强提示词，真人风格必须换成
# 摄影棚证件照的写法，否则 Flux 会直接画成插画。
CAST_PROMPT_CORE = (
    "single character face reference portrait, front view, one face only, looking at viewer, solo, "
    "plain grey background, neutral expression, closed mouth, head and shoulders framing"
)
CAST_PROMPT_REQUIRED = (
    "front view",
    "one face only",
    "solo",
    "plain grey background",
    "neutral expression",
    "closed mouth",
)
CAST_PROMPT_TAIL = "photorealistic, 8k, highly detailed"

# 真人风格：不出现 design sheet / illustration 这一类画风词
CAST_PROMPT_CORE_LIVE = (
    "photorealistic photograph of a real human, single person alone in frame, one face only, "
    "front view, looking at viewer, plain seamless grey studio backdrop, "
    "neutral expression, closed mouth, head and shoulders framing"
)
CAST_PROMPT_REQUIRED_LIVE = (
    "photorealistic photograph",
    "front view",
    "single person",
    "one face only",
    "grey studio backdrop",
    "neutral expression",
)
CAST_PROMPT_TAIL_LIVE = (
    "natural skin texture, visible pores, 85mm portrait lens, soft even studio lighting, "
    "sharp focus, high detail"
)

# 科幻/科技类场景：纯概念词会让 Flux 画成一堆无意义色块，
# 必须补具体到可以「看见」的物件与光效。
# 科技场景只写「看得见的光影/器物」：禁止 UI elements / data streams / interface
# 这类文字概念，否则 Flux 会在画面上乱画蓝色数字/乱码界面（后期再叠加）。
TECH_SCENE_HINTS = (
    "holographic light glow, soft blue ambient light beams, sleek glass surfaces, "
    "bright abstract bokeh, depth of field, cinematic"
)
TECH_SCENE_KEYS = (
    "全息", "投影", "虚拟", "界面", "数据", "代码", "程序", "服务器", "服务网格",
    "网络", "屏幕", "AR", "VR", "AI", "元宇宙", "赛博", "科幻", "矩阵",
    "开发", "部署", "运维", "机房", "监控", "大数据", "云", "智能",
    "hologram", "virtual", "interface", "data", "code", "server", "cyber", "screen", "grid",
)


def tech_scene_hint(loc: dict) -> str:
    """科技场景补具体英文物件；非科技场景返回空串。"""
    ctx = " ".join(
        str(loc.get(k) or "") for k in ("name", "visual", "environment", "prompt_en", "mood")
    )
    if any(k.lower() in ctx.lower() for k in TECH_SCENE_KEYS):
        return TECH_SCENE_HINTS
    return ""


SCENE_PROMPT_CORE = "empty scene, no humans"
SCENE_PROMPT_REQUIRED = ("empty scene", "no humans")
SCENE_PROMPT_TAIL = (
    "cinematic lighting, wide angle, 24mm lens, eye level, "
    "photorealistic, depth of field, 8k"
)


def _prompt_parts(text: Any) -> list[str]:
    return [p.strip() for p in str(text or "").split(",") if p.strip()]


# 真人风格下必须剔除的 2D/插画词：模型或历史数据带进来的画风词会把 Flux 拽回二次元
_LIVE_BANNED = (
    "design sheet",
    "anime",
    "manga",
    "illustration",
    "illustrated",
    "cartoon",
    "comic",
    "sketch",
    "2d",
    "painting",
    "watercolor",
    "cel shading",
    "flat shading",
    "chibi",
)


def _collapse_repeats(text: str) -> str:
    """Collapse duplicated adjacent words left by dictionary translation (office office)."""
    out = str(text or "")
    prev = None
    while prev != out:
        prev = out
        out = re.sub(
            r"\b([A-Za-z][A-Za-z0-9'-]*)\s+\1\b", r"\1", out, flags=re.IGNORECASE
        )
    return out


def ensure_prompt_tags(
    text: Any,
    *,
    core: str,
    required: tuple[str, ...],
    tail: str,
    banned: tuple[str, ...] = (),
) -> str:
    """English-only prompt that always carries the required boilerplate.

    Keeps the model/user wording, prepends the fixed core skeleton, appends any
    missing required phrases, then de-duplicates comma segments.
    ``banned`` drops segments carrying a conflicting art-style word.
    """
    parts = _prompt_parts(english_only(text))
    out: list[str] = []
    seen: set[str] = set()

    def push(bit: str) -> None:
        bit = bit.strip()
        key = bit.lower()
        if bit and key not in seen:
            seen.add(key)
            out.append(bit)

    for bit in _prompt_parts(core):
        push(bit)
    for bit in parts:
        if banned and any(b in bit.lower() for b in banned):
            continue
        push(bit)
    joined = ", ".join(out).lower()
    for req in required:
        if req.lower() not in joined:
            push(req)
            joined = ", ".join(out).lower()
    for bit in _prompt_parts(tail):
        if bit.lower() not in joined:
            push(bit)
    return _collapse_repeats(english_only(", ".join(out)))


def cast_prompt_skeleton(style: str | None = None) -> tuple[str, tuple[str, ...], str]:
    """定妆骨架按画风切换：真人走摄影棚人像，其它画风保留 design sheet 写法。"""
    from app.video.render_spec import normalize_style

    if normalize_style(style) == "live":
        return CAST_PROMPT_CORE_LIVE, CAST_PROMPT_REQUIRED_LIVE, CAST_PROMPT_TAIL_LIVE
    return CAST_PROMPT_CORE, CAST_PROMPT_REQUIRED, CAST_PROMPT_TAIL


def character_prompt_en(ch: dict, style: str | None = None) -> str:
    """English Flux reference-sheet prompt for one character (director-editable)."""
    ch = ch or {}
    raw = str(ch.get("prompt_en") or "").strip()
    if not raw:
        bits = []
        desc = str(ch.get("description_en") or "").strip()
        bits.append(
            desc if desc and not has_cjk(desc)
            else visual_en(ch.get("appearance") or ch.get("identity") or "")
        )
        clothing = visual_en(ch.get("clothing") or "")
        if clothing:
            bits.append(f"wearing {clothing}")
        raw = ", ".join(b for b in bits if b)
    core, required, tail = cast_prompt_skeleton(style)
    from app.video.render_spec import normalize_style

    banned = _LIVE_BANNED if normalize_style(style) == "live" else ()
    return ensure_prompt_tags(raw, core=core, required=required, tail=tail, banned=banned)


def scene_prompt_en(loc: dict) -> str:
    """English Flux empty-background prompt for one location (director-editable)."""
    if not isinstance(loc, dict):
        loc = {"visual": str(loc or "")}
    raw = str(loc.get("prompt_en") or loc.get("ref_prompt") or "").strip()
    bits = [raw] if raw else [visual_en(loc.get("name") or "")]
    # 已有英文 Prompt（模型写的 / 导演手改的）视为完整描述，只补缺失的光影与时间
    keys = ("lighting", "time_of_day") if raw else (
        "visual", "environment", "mood", "lighting", "time_of_day"
    )
    joined = ", ".join(bits).lower()
    for key in keys:
        v = visual_en(loc.get(key) or "")
        if v and v.lower() not in joined:
            bits.append(v)
            joined = ", ".join(bits).lower()
    hint = tech_scene_hint(loc)
    if hint:
        bits.append(hint)
    return ensure_prompt_tags(
        ", ".join(bits),
        core=SCENE_PROMPT_CORE,
        required=SCENE_PROMPT_REQUIRED,
        tail=SCENE_PROMPT_TAIL,
    )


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
        if not out.get("face_id_locked") and not fid.endswith(name) and f"face_{name}" != fid:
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
    # Director/model full sheet prompt wins; otherwise assemble from locked traits.
    prompt_src = str(enriched.get("prompt_en") or ch.get("prompt_en") or "").strip()
    if prompt_src and not has_cjk(prompt_src):
        base = prompt_src
    else:
        base = ", ".join(
            str(b)
            for b in [
                f"MUST be {g} {subject}",
                f"{age} years old",
                f"hairstyle: {visual_en(hair)}" if visual_en(hair) else "",
                appearance_bit,
                visual_en(role),
                f"wearing {visual_en(wardrobe)}" if visual_en(wardrobe) else "",
                "one person only, distinct unique face identity",
                "do not reuse another character's face or hairstyle",
                CAST_REF_PROMPT_SUFFIX,  # 正面平光头肩定妆标准
            ]
            if b
        )
    bits = [
        # 固定骨架：正面 / 单人 / 纯色背景 / 中性表情 / 闭嘴（按画风切换）
        character_prompt_en({"prompt_en": base}, style=style_label),
        f"{visual_en(style_label)} style" if visual_en(style_label) else "",
        f"{aspect} frame" if not has_cjk(aspect) else "",
    ]
    suggestion = (note or enriched.get("rework_note") or "").strip()
    if suggestion and visual_en(suggestion):
        bits.append(f"user redraw note: {visual_en(suggestion)}")
    return english_only(", ".join(str(b) for b in bits if b))


def scene_prompt_for_location(loc_name: str, existing: dict | None = None) -> str:
    """English-only empty background plate prompt for scene library images.

    Always starts with ``empty scene, no humans`` and carries lighting / camera
    language, so the BG plate never sneaks a person into the frame.
    """
    from app.video.prompt_en import visual_en

    existing = dict(existing or {})
    if not existing.get("name"):
        existing["name"] = loc_name
    if not existing.get("prompt_en"):
        stored = str(existing.get("ref_prompt") or "").strip()
        if stored and stored != "empty establishing background plate, cinematic set, no people":
            existing["prompt_en"] = stored
    if not existing.get("visual"):
        existing["visual"] = visual_en(loc_name)
    return scene_prompt_en(existing)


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
    # Keep one canonical editable English sheet prompt on the lock.
    out["prompt_en"] = character_prompt_en(out, style=style_label)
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

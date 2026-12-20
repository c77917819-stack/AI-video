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
    "photorealistic portrait photograph of a real human, solo, one person only, "
    "centered head-and-shoulders portrait, front view, looking at viewer, "
    "neutral expression, closed mouth, plain light grey background"
)
CAST_PROMPT_REQUIRED_LIVE = (
    "photorealistic",
    "solo",
    "one person only",
    "centered head-and-shoulders portrait",
    "front view",
    "neutral expression",
    "closed mouth",
    "plain light grey background",
)
CAST_PROMPT_TAIL_LIVE = (
    "natural skin texture, visible pores, 85mm portrait lens, soft even studio lighting, "
    "sharp focus, high detail"
)

# 国产短剧/小说默认人物是中国人：不锚定族裔时 Flux/SDXL 会默认出欧美脸。
# 若角色描述里明确写了外国人/欧美/金发等，则不注入，尊重原文。
CAST_ETHNICITY_ANCHOR_LIVE = (
    "Chinese person, East Asian facial features, natural East Asian skin tone"
)
_NON_EAST_ASIAN_HINTS = (
    "foreigner",
    "western",
    "caucasian",
    "european",
    "american",
    "british",
    "russian",
    "blonde",
    "blond hair",
    "blue eyes",
    "green eyes",
    "外国人",
    "老外",
    "欧美",
    "白人",
    "金发",
    "碧眼",
    "俄罗斯",
    "英国",
    "美国",
)
_EAST_ASIAN_HINTS = (
    "chinese",
    "east asian",
    "asian",
    "中国",
    "华人",
    "华裔",
    "亚洲",
    "东方人",
)


def cast_ethnicity_anchor(text: str = "") -> str:
    """返回真人定妆的人种锚点；原文已明确是外国人/非东亚角色时返回空串。"""
    t = str(text or "").lower()
    if any(k in t for k in _NON_EAST_ASIAN_HINTS):
        return ""
    if any(k in t for k in _EAST_ASIAN_HINTS):
        return ""
    return CAST_ETHNICITY_ANCHOR_LIVE

# 科幻/科技类场景：纯概念词会让 Flux 画成一堆无意义色块，
# 必须补具体到可以「看见」的物件与光效。
# 科技场景只写「看得见的光影/器物」：禁止 UI elements / data streams / interface
# 这类文字概念，否则 Flux 会在画面上乱画蓝色数字/乱码界面（后期再叠加）。
TECH_SCENE_HINTS = (
    "holographic light glow, soft blue ambient light beams, sleek glass surfaces, "
    "bright abstract bokeh, depth of field, cinematic"
)
TECH_SCENE_KEYS = (
    "全息", "虚拟投影", "虚拟界面", "数据流", "数据可视化", "代码", "程序", "服务器",
    "服务网格", "元宇宙", "赛博", "科幻", "矩阵", "黑客", "机房", "大数据",
    "hologram", "virtual reality", "holo", "data stream", "source code", "cyber", "matrix",
)
# 日常场景里这些词（手机屏幕/消息界面/云/网络/智能）不代表科幻，禁用科技光效后缀
TECH_DAILY_SAFE_KEYS = (
    "手机", "屏幕", "界面", "账单", "出租屋", "宿舍", "食堂", "摊位", "教室", "村", "河", "瓜",
)


def tech_scene_hint(loc: dict) -> str:
    """科技场景补具体英文物件；只有明确科幻/机房语境才补，日常手机/屏幕场景返回空串。"""
    name = str(loc.get("name") or "")
    ctx = " ".join(
        str(loc.get(k) or "") for k in ("name", "visual", "environment", "prompt_en", "mood")
    )
    low_n = name.lower()
    if any(k.lower() in low_n for k in TECH_DAILY_SAFE_KEYS):
        return ""
    if any(k.lower() in ctx.lower() for k in TECH_SCENE_KEYS):
        # 日常场景 visual 里顺带提到手机屏幕/界面时不触发
        if any(k in ctx for k in ("手机", "出租屋", "宿舍", "食堂", "摊位", "教室")):
            return ""
        return TECH_SCENE_HINTS
    return ""


SCENE_PROMPT_CORE = "empty scene, no humans"
SCENE_PROMPT_REQUIRED = ("empty scene", "no humans")
# 只写自然光/视角/质感，绝不写 24mm lens / wide angle / film still / camera 等摄影器材词，
# 否则 SDXL/Flux 会把镜头参数理解成画面里要出现摄影机、三脚架或片场设备。
SCENE_PROMPT_TAIL = (
    "natural lighting, soft shadows, true-to-life colors, eye-level perspective, "
    "photorealistic, realistic textures, high detail, 8k"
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

    style_n = normalize_style(style)
    banned = _LIVE_BANNED if style_n == "live" else ()
    # 国产项目：真人定妆默认锚定东亚/中国人五官，避免出成欧美脸
    if style_n == "live":
        ctx = " ".join(
            str(ch.get(k) or "")
            for k in ("name", "appearance", "identity", "role", "clothing", "description_en", "prompt_en")
        )
        ctx = f"{ctx} {raw}"
        anchor = cast_ethnicity_anchor(ctx)
        low_raw = raw.lower()
        # Qwen 自然英语定妆 prompt：不再前置 tag 骨架堆叠，只补缺失约束
        if raw and ("one person only" in low_raw or "centered head-and-shoulders" in low_raw):
            out = raw.strip()
            if anchor and anchor.lower() not in out.lower():
                out = f"{out.rstrip('. ')}. {anchor}."
            low_out = out.lower()
            missing = [r for r in required if r.lower() not in low_out]
            if missing:
                out = out.rstrip(". ") + ". " + ", ".join(missing) + "."
            return _collapse_repeats(english_only(out))
        if anchor and anchor.lower() not in " ".join(core).lower():
            core = f"{anchor}, {core}"
    return ensure_prompt_tags(raw, core=core, required=required, tail=tail, banned=banned)


# 场景名/视觉关键词 -> 自然英语空镜描述（修复旧项目 prompt_en 为空时，
# 只靠小词表翻译出 "woods" / "riverside" 一个词，或把「奶奶」翻进空镜里变成人像的问题）。
# name_keys 优先精确匹配场景名；visual_keys 兜底关键词匹配；anchor 用来判断旧 prompt 是否
# 已经真正描述了该场景（缺 anchor 才用规则覆盖，避免冲掉用户手改的完整 Prompt）。
_SCENE_EXPLICIT_RULES: list[dict[str, Any]] = [
    {
        "name_keys": ("村里院落",),
        "anchor": ("courtyard", "firewood", "clothesline"),
        "prompt": "old rural Chinese village courtyard in early morning, single-story mud-brick house, firewood stack, bamboo chair, clothesline with laundry, half-open wooden gate, stone threshold, warm morning sunlight, 1990s rural China",
    },
    {
        "name_keys": ("村口", "村巷"),
        "anchor": ("village lane", "locust tree", "village road"),
        "prompt": "empty narrow village lane in 1990s rural China, old grey brick houses, closed wooden courtyard gates, big old locust tree at the entrance, dirt path, rice fields and distant tree line, parked old bicycle, morning light",
    },
    {
        "name_keys": ("河边", "小河", "浅滩"),
        "visual_keys": ("河边", "浅滩", "村外小河"),
        "anchor": ("river", "bridge", "pebbles"),
        # 必须强调水是清澈透明的（近岸能看到水底鹅卵石，河心水深两三米水色青绿），
        # 不要写 muddy/murky/brown water，否则 SDXL 会把整条河画成浑黄泥汤；
        # 岸坡用 earthen bank 代替 muddy；旧水泥小桥对应童年桥上跳水的场景。
        "prompt": "village river in 1990s rural China, crystal clear transparent water, clean water with visible pebbled riverbed near the bank, deeper clear blue-green water in the middle of the river, smooth wet pebbles and stepping stones, an old small concrete bridge spanning the river with weathered railing, reeds and green water grass along the bank, earthen bank slope, tree shadows on the far bank, old clothes, cloth shoes, a worn fishing net and an enamel basin left on rocks, bright sunny late morning, fresh natural colors",
    },
    {
        "name_keys": ("晒场",),
        "anchor": ("threshing", "haystack", "marbles"),
        "prompt": "rural village threshing ground on a sunny afternoon, flat packed-earth ground, golden haystacks, old wooden boards, scattered marbles and small paper cards on the ground, warm sunlight, 1990s rural China",
    },
    {
        "name_keys": ("找西瓜", "西瓜", "瓜田", "瓜棚"),
        "visual_keys": ("瓜田", "瓜棚", "西瓜"),
        "anchor": ("watermelon", "melon field", "melon vines"),
        "prompt": "hillside watermelon field in 1990s rural China, rows of green striped watermelons on melon vines, simple wooden melon shed, grassy slope, dirt footpath winding uphill, haystacks, trees with crossing branches, warm late afternoon light",
    },
    {
        "name_keys": ("回家",),
        "anchor": ("courtyard", "clothesline", "dinner"),
        "prompt": "rural Chinese courtyard at dusk, half-open wooden courtyard gate with a thin twig leaning beside it, wet clothes hanging on a clothesline, simple dinner dishes on a small wooden table, warm yellow lamp light from the doorway, quiet alley, 1990s rural China",
    },
    {
        "name_keys": ("床头", "父母电话"),
        "anchor": ("wooden bed", "light bulb", "parcel"),
        "prompt": "dim old rural bedroom at night, single wooden bed, yellow hanging light bulb, folded worn clothes, messy homework on a wooden desk, wall calendar, wrapped parcel from parents on the table",
    },
    {
        "name_keys": ("教学楼", "教室后排"),
        "anchor": ("school gate", "bicycle shed", "classroom"),
        "prompt": "1990s rural Chinese school, school gate, bicycle shed, teaching building corridor, back row of an empty classroom with wooden desks and chairs, daylight",
    },
    {
        "name_keys": ("卷子", "纸飞机"),
        "anchor": ("test paper", "exercise book", "paper airplane"),
        "prompt": "quiet Chinese classroom in the afternoon, rows of wooden desks, open exercise books and test papers, a folded paper airplane on a desk, sunlight through windows, empty classroom",
    },
    {
        "name_keys": ("放学路口", "离开学校"),
        "anchor": ("school corner", "bus stop", "snack stall"),
        "prompt": "small-town street corner outside a school at dusk, bus stop, simple snack stalls, street lamps with long shadows, empty road, late 1990s China",
    },
    {
        "name_keys": ("进厂", "进公司"),
        "anchor": ("factory workshop", "locker", "office desk"),
        "prompt": "factory workshop with work uniforms, ID badge and rows of lockers, simple company office desk with computer, name badge, sign-in sheets and duty roster, bright fluorescent light",
    },
    {
        "name_keys": ("流水线",),
        "anchor": ("assembly line", "conveyor", "workstation"),
        "prompt": "factory assembly line, conveyor belt, metal parts, workstations, rows of machinery, bright fluorescent ceiling lights, empty workshop",
    },
    {
        "name_keys": ("食堂", "工位间隙"),
        "anchor": ("canteen", "long table", "lunch box"),
        "prompt": "factory canteen with long tables and metal lunch boxes, window looking out to factory buildings and street, midday lunch break, empty",
    },
    {
        "name_keys": ("宿舍",),
        "anchor": ("bunk bed", "dormitory", "peeling wall"),
        "prompt": "factory dormitory at night, bunk beds, dim light bulb, peeling wall paint, street lamp outside the window, empty room",
    },
    {
        "name_keys": ("车站",),
        "anchor": ("bus station", "luggage", "platform"),
        "prompt": "small-town bus station in daytime, old luggage bags on the ground, empty platform and waiting bench, bus parked at the curb",
    },
    {
        "name_keys": ("出租屋", "计划本", "账单", "催款"),
        "visual_keys": ("出租屋", "泡面", "账单"),
        "anchor": ("rented room", "instant noodles", "planner"),
        "prompt": "small rented room in a Chinese city, old wooden desk, cup of instant noodles, planner notebook and repayment bills, city buildings outside the window, evening lamp light",
    },
    {
        "name_keys": ("摆摊", "开张", "收摊", "摊位"),
        "visual_keys": ("摊位", "摆摊"),
        "anchor": ("stall", "goods", "street vendor"),
        "prompt": "small street stall in a Chinese town, cloth-covered table with goods, folded old jacket, plastic stools, warm street lamp, evening street market, empty",
    },
    {
        "name_keys": ("踏实上班", "工资填坑"),
        "anchor": ("office desk", "street food stall", "bicycle"),
        "prompt": "ordinary workday in a small Chinese town, plain office desk and sign-in sheet, street food stall, parked bicycle, dusk street, empty",
    },
    {
        "name_keys": ("街边回忆", "回到住处"),
        "visual_keys": ("卖瓜", "卖甘蔗", "小摊"),
        "anchor": ("watermelon", "sugarcane", "stall"),
        "prompt": "street-side fruit stall in a small Chinese town at dusk, watermelons and sugarcane on a cart, warm street lamp, old stools, quiet sidewalk, empty",
    },
    {
        "name_keys": ("收尾空镜", "空镜"),
        "anchor": ("street lamp", "apartment", "dusk"),
        "prompt": "residential compound street lamp at dusk, stairwell windows of old apartment buildings, distant city skyline in twilight, empty",
    },
]

_SCENE_PERSON_RE = re.compile(
    r"(?i)\b(grandmother|grandfather|grandma|grandpa|elderly\s+(?:person|man|woman)|"
    r"old\s+(?:man|woman)|man|woman|boy|girl|child|children|kid|kids|people|person|"
    r"crowd|pedestrian|students?|workers?|group\s+of)\b"
)
_SCENE_BOILERPLATE = {
    "empty", "scene", "no", "humans", "cinematic", "lighting", "wide", "angle", "lens",
    "mm", "eye", "level", "photorealistic", "depth", "of", "field", "8k", "highly",
    "detailed", "film", "still", "natural", "light", "shot", "camera", "view", "background",
    "realistic", "ultra", "hd", "4k", "sharp", "focus", "a", "an", "the", "and", "with",
}


def _scene_rule_for(loc: dict) -> dict[str, Any] | None:
    name = str(loc.get("name") or "").lower()
    text = f"{name} {str(loc.get('visual') or '')} {str(loc.get('note') or '')}".lower()
    for rule in _SCENE_EXPLICIT_RULES:
        if any(str(k).lower() in name for k in rule.get("name_keys") or ()):
            return rule
    for rule in _SCENE_EXPLICIT_RULES:
        if rule.get("visual_keys") and any(str(k).lower() in text for k in rule["visual_keys"]):
            return rule
    return None


def _scene_prompt_too_weak(raw: str, rule: dict[str, Any] | None) -> bool:
    low = str(raw or "").lower()
    if not low.strip():
        return True
    # 空镜里出现人物名词（如旧数据把「奶奶」翻成 grandmother）直接判废
    body = re.sub(r"\bno\s+(?:humans?|people|persons?)\b", " ", low)
    if _SCENE_PERSON_RE.search(body):
        return True
    # 机器翻译残留碎片（如 "company office / : change to ... years old"）同样判废
    if re.search(r"/\s*:|:\s*change|change to\b|years old\b", low):
        return True
    if rule:
        anchor = rule.get("anchor") or ()
        if anchor and not any(str(a).lower() in low for a in anchor):
            return True
    words = [w for w in re.findall(r"[a-z]{2,}", low) if w not in _SCENE_BOILERPLATE]
    return len(set(words)) < 6


def _scene_strip_people(prompt: str) -> str:
    bits = _prompt_parts(prompt)
    kept = []
    for b in bits:
        low = b.lower()
        if re.fullmatch(r"no\s+(?:humans?|people|persons?)", low.strip()):
            kept.append(b)
            continue
        if _SCENE_PERSON_RE.search(low):
            continue
        kept.append(b)
    return ", ".join(kept)


def scene_prompt_en(loc: dict) -> str:
    """English Flux empty-background prompt for one location (director-editable)."""
    from app.video.prompt_guard import sanitize_scene_camera_terms

    if not isinstance(loc, dict):
        loc = {"visual": str(loc or "")}
    raw = str(loc.get("prompt_en") or loc.get("ref_prompt") or "").strip()
    rule = _scene_rule_for(loc)
    edited = bool(loc.get("prompt_edited"))
    rule_used = False
    if rule and not edited:
        # 内置场景规则比旧数据/模型自由发挥更稳（修掉旧目录写错场景、镜头词污染）
        raw = str(rule.get("prompt") or "")
        rule_used = True
    elif raw and _scene_prompt_too_weak(raw, rule):
        raw = ""
    if not raw and rule:
        raw = str(rule.get("prompt") or "")
        rule_used = True
    bits = [raw] if raw else [visual_en(loc.get("name") or "")]
    # 规则 Prompt 已自带光影/时间，不再追加 lighting/time_of_day（否则会把
    # 「午后到傍晚前」翻成 evening 拼出 warm late afternoon, evening 这种冲突）；
    # 已有英文 Prompt（模型写的 / 导演手改的）只补缺失的光影与时间；
    # 完全没有描述时才把 visual/environment/mood 一并翻进去。
    if rule_used:
        keys: tuple[str, ...] = ()
    elif raw:
        keys = ("lighting", "time_of_day")
    else:
        keys = ("visual", "environment", "mood", "lighting", "time_of_day")
    joined = ", ".join(bits).lower()
    for key in keys:
        v = visual_en(loc.get(key) or "")
        if v and v.lower() not in joined:
            bits.append(v)
            joined = ", ".join(bits).lower()
    hint = "" if rule else tech_scene_hint(loc)
    if hint:
        bits.append(hint)
    out = ensure_prompt_tags(
        ", ".join(bits),
        core=SCENE_PROMPT_CORE,
        required=SCENE_PROMPT_REQUIRED,
        tail=SCENE_PROMPT_TAIL,
    )
    out = sanitize_scene_camera_terms(out)
    return _scene_strip_people(out)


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


# ── 定妆结构化字段（age_stage / role_type / age_range / outfit / era） ──
_STAGE_ALIASES = {
    "童年": "child", "幼年": "child", "儿童": "child", "child": "child", "kids": "child", "kid": "child",
    "少年": "teen", "青少年": "teen", "teen": "teen", "teenager": "teen",
    "青年": "youth", "年轻": "youth", "youth": "youth", "young": "youth",
    "成年": "adult", "中年": "adult", "adult": "adult", "middleaged": "adult",
    "老年": "elder", "老人": "elder", "晚年": "elder", "elder": "elder", "elderly": "elder", "old": "elder",
}
_STAGE_LABEL = {"child": "童年", "teen": "少年", "youth": "青年", "adult": "成年", "elder": "老年"}
_STAGE_DEFAULT_AGE = {"child": 9, "teen": 16, "youth": 20, "adult": 30, "elder": 68}
_STAGE_DEFAULT_RANGE = {
    "child": "8-10岁", "teen": "15-17岁", "youth": "18-22岁", "adult": "28-35岁", "elder": "65-75岁",
}
_STAGE_NOUN = {
    "child": "Chinese rural boy" ,
    "teen": "Chinese teenage boy",
    "youth": "young Chinese man",
    "adult": "Chinese man in his thirties",
    "elder_m": "elderly Chinese man",
    "elder_f": "elderly Chinese woman",
}
# 关键角色明确年龄/外观锚点（用户验收标准）
_CAST_EXPLICIT_RULES: dict[str, dict[str, Any]] = {
    # 关键约定：prompt_en_seed 保持 25–35 词，拼上固定构图短语后总词数 <= 58，
    # 防止 SDXL/Flux 77-token 截断把年龄/头肩构图裁掉（ Childhood/Elder 漂移主因之一）。
    "童年陈默": {
        "prompt_en_seed": "A 10-year-old Chinese rural boy with fair light skin and a round childlike face, big bright eyes, soft unformed features, fluffy black short hair with fringe, faded patched white T-shirt and denim bib overalls",
        "age_stage": "童年", "role_type": "child", "age_range": "8-10岁", "age": 10,
        "gender": "男", "hair": "蓬松黑色短发，锅盖头/碎刘海，儿童发型",
        "outfit": "洗得发白的旧T恤和背带裤，带补丁",
        "era": "90年代中国农村",
        "appearance": "10岁左右中国农村小男孩，明显孩童模样：皮肤白净健康、圆脸、大眼睛、五官稚嫩未长开、个子矮小、肩膀窄，蓬松黑色短发带刘海，眼神机灵淘气，穿补丁旧T恤和背带裤，神情淘气里带点乖巧",
    },
    "少年陈默": {
        "prompt_en_seed": "A 13-year-old Chinese teenage boy with fair light skin, young boyish face, 1990s Young and Dangerous style, messy shoulder-length black hair with long side-swept bangs, faded 1990s jacket over old T-shirt, rebellious look",
        "age_stage": "少年", "role_type": "teen", "age_range": "13-14岁", "age": 13,
        "gender": "男", "hair": "90年代古惑仔风黑色及颈中长发（略及肩、过耳），斜分长刘海，微乱带点叛逆感",
        "outfit": "90年代宽松旧夹克/花衬衫，内搭旧T恤，或洗旧校服外套敞开",
        "era": "90年代末中国乡镇（古惑仔流行年代）",
        "appearance": "13到14岁中国少年（看着更小更稚气，像刚上初中的男孩），皮肤白净，90年代古惑仔风格：黑色中长发更长、过耳及颈略及肩、斜分长刘海遮眉、发型微乱叛逆，脸庞稚嫩带点婴儿肥但眼神倔强好面子，穿宽松旧夹克/花衬衫，扮酷装社会，表情嘴硬带少年气",
    },
    "青年陈默": {
        "prompt_en_seed": "A 20-year-old Chinese young man, neat short black hair, strong jawline, faded blue factory work jacket over grey T-shirt with small ID badge, determined look",
        "age_stage": "青年", "role_type": "youth", "age_range": "20岁左右", "age": 20,
        "gender": "男", "hair": "利落黑色短发", "outfit": "蓝色旧工装外套，内搭灰色旧T恤，胸前工牌",
        "era": "2000年代初中国工厂/小城", "appearance": "20岁中国青年，利落短发，眉眼带倔强少年心气，穿洗旧蓝色工装外套和旧T恤，神情不服输",
    },
    "成年陈默": {
        "prompt_en_seed": "A 30-year-old Chinese man, slightly messy short black hair with grey temples, fatigued eyes, weathered face, faded dark worn jacket over old shirt, tired stubborn expression",
        "age_stage": "成年", "role_type": "adult", "age_range": "30岁左右", "age": 30,
        "gender": "男", "hair": "略显凌乱的黑色短发，鬓角微白", "outfit": "磨旧的深色夹克外套，内搭旧衬衫",
        "era": "2010年代中国小城", "appearance": "30岁中国男人，短发略显凌乱，眼角有疲惫纹路，眼神沧桑但嘴硬，穿磨旧深色夹克，面容带有生活压力",
    },
    "奶奶": {
        "prompt_en_seed": "A 68-year-old Chinese rural grandmother, clearly elderly with deep wrinkles across her face, prominent eye bags, sagging weathered tanned skin, grey-white hair in a neat bun, faded dark padded cotton coat, stern protective look",
        "age_stage": "老年", "role_type": "elder", "age_range": "65-70岁", "age": 68,
        "gender": "女", "hair": "花白头发在脑后挽成发髻", "outfit": "洗旧的深色棉袄，领口旧布衫",
        "era": "90年代中国农村", "appearance": "65到70岁高龄中国农村老太太，明显老人样貌：满头灰白头发在脑后挽成发髻，脸上布满深刻皱纹、眼袋明显、眼角鱼尾纹、皮肤粗糙松弛晒黑、颧骨突出，穿洗旧深色棉袄，神情严厉又护犊，绝不能年轻化",
    },
    "爷爷": {
        "prompt_en_seed": "A 71-year-old Chinese rural grandfather, clearly elderly with deep forehead wrinkles, age spots, sunken eyes, sparse grey-white hair and grey eyebrows, tanned leathery weathered skin, slightly stooped, faded dark old padded cotton jacket",
        "age_stage": "老年", "role_type": "elder", "age_range": "68-75岁", "age": 71,
        "gender": "男", "hair": "稀疏花白短发", "outfit": "洗旧的深色旧棉衣和旧外套",
        "era": "90年代中国农村", "appearance": "68到75岁高龄中国农村老人，明显老人样貌：满脸深刻沟壑皱纹、老年斑、眼窝深陷、两鬓与头顶稀疏花白头发、眉毛花白、皮肤黝黑粗糙松弛，穿洗旧深色旧棉衣和旧外套，背微驼，眼神温和迟缓，绝不能年轻化",
    },
    # 童年伙伴：必须明确是 8–10 岁农村小孩，不能沿用 28 岁默认年龄或画成成年人
    "二胖": {
        "prompt_en_seed": "A 10-year-old chubby Chinese rural boy with fair light skin and a round chubby face, short black hair, faded oversized T-shirt and patched shorts, mischievous bright eyes",
        "age_stage": "童年", "role_type": "child", "age_range": "8-10岁", "age": 10,
        "gender": "男", "hair": "黑色短寸头，圆脑袋",
        "outfit": "洗旧宽松T恤和带补丁短裤",
        "era": "90年代中国农村",
        "appearance": "10岁左右中国农村胖小子，皮肤白净、圆滚滚脸蛋、体型敦实、短黑寸头、小眼睛有神，穿洗旧宽松T恤和带补丁短裤，贪吃爱闹、憨直调皮，孩童模样明显",
    },
    "小磊": {
        "prompt_en_seed": "A 10-year-old slim Chinese rural boy with fair light skin and a thin face, short black hair with fringe, worn striped T-shirt and patched shorts, lively mischievous look",
        "age_stage": "童年", "role_type": "child", "age_range": "8-10岁", "age": 10,
        "gender": "男", "hair": "黑色短发带碎刘海",
        "outfit": "洗旧条纹T恤和带补丁短裤",
        "era": "90年代中国农村",
        "appearance": "10岁左右中国农村瘦小男孩，皮肤白净、瘦小机灵、尖下巴瘦脸、短黑发带刘海、眼神灵活，穿洗旧条纹T恤和补丁短裤，爱起哄跟跑，孩童模样明显",
    },
    # 非主角配角：给出合理的年龄/角色类型，避免所有配角都被默认成 28 岁同一张脸
    "同桌": {
        "prompt_en_seed": "A 16-year-old Chinese teenage boy with short black hair and fair light skin, wearing a faded white school shirt, ordinary student look",
        "age_stage": "少年", "role_type": "teen", "age_range": "15-17岁", "age": 16,
        "gender": "男", "hair": "黑色短发", "outfit": "洗旧白校服衬衫", "era": "90年代末中国乡镇",
        "appearance": "16岁左右中国少年学生，短发，穿洗旧白校服衬衫，普通同学模样，有点好奇爱转头看人",
    },
    "同学": {
        "prompt_en_seed": "A 16-year-old Chinese teenage boy student with short black hair and fair light skin, faded blue-and-white school uniform jacket, ordinary look",
        "age_stage": "少年", "role_type": "teen", "age_range": "15-17岁", "age": 16,
        "gender": "男", "hair": "黑色短发", "outfit": "洗旧蓝白校服外套", "era": "90年代末中国乡镇",
        "appearance": "16岁左右中国少年学生，短发，穿洗旧蓝白校服外套，普通同窗模样",
    },
    "工友": {
        "prompt_en_seed": "A 22-year-old Chinese factory worker, short black hair, faded blue work jacket, plain weathered face, ordinary migrant worker look",
        "age_stage": "青年", "role_type": "youth", "age_range": "20-24岁", "age": 22,
        "gender": "男", "hair": "黑色短发", "outfit": "洗旧蓝色工装外套", "era": "2000年代初中国工厂",
        "appearance": "22岁中国工厂青年工人，短发，穿洗旧蓝色工装外套，普通打工青年模样",
    },
    "同事": {
        "prompt_en_seed": "A 30-year-old Chinese office worker, short black hair, worn pale shirt under dark jacket, tired ordinary look",
        "age_stage": "成年", "role_type": "adult", "age_range": "28-35岁", "age": 30,
        "gender": "男", "hair": "黑色短发", "outfit": "旧衬衫外搭深色夹克", "era": "2010年代中国小城",
        "appearance": "30岁左右中国小城上班族，短发，穿旧衬衫外搭深色夹克，普通同事模样",
    },
    "合作对象": {
        "prompt_en_seed": "A 35-year-old Chinese man in a faded jacket, short black hair, practical small-town businessman look",
        "age_stage": "成年", "role_type": "adult", "age_range": "32-40岁", "age": 35,
        "gender": "男", "hair": "黑色短发", "outfit": "旧夹克/旧衬衫", "era": "2010年代中国小城",
        "appearance": "35岁左右中国小城男性，短发，穿旧夹克或旧衬衫，务实精明",
    },
    "看地人": {
        "prompt_en_seed": "A 60-year-old Chinese rural farmer, weathered tanned face with wrinkles, grey hair, faded old cotton jacket, plain watchful look",
        "age_stage": "老年", "role_type": "elder", "age_range": "58-65岁", "age": 60,
        "gender": "男", "hair": "花白短发", "outfit": "洗旧深色旧棉衣", "era": "90年代中国农村",
        "appearance": "60岁左右中国农村老人，黝黑粗糙有皱纹，花白短发，穿洗旧深色旧棉衣，精明爱吆喝",
    },
    "老师": {
        "prompt_en_seed": "A 42-year-old Chinese rural school teacher, short black hair, faded collared shirt, serious stern look",
        "age_stage": "成年", "role_type": "adult", "age_range": "38-46岁", "age": 42,
        "gender": "男", "hair": "黑色短发", "outfit": "洗旧有领衬衫", "era": "90年代末中国乡镇",
        "appearance": "42岁左右中国乡镇教师，短发，穿洗旧有领衬衫，神情严肃认真",
    },
    "组长": {
        "prompt_en_seed": "A 38-year-old Chinese factory team leader, short black hair, faded work jacket, stern demanding look",
        "age_stage": "成年", "role_type": "adult", "age_range": "35-42岁", "age": 38,
        "gender": "男", "hair": "黑色短发", "outfit": "旧蓝色工装外套", "era": "2000年代初中国工厂",
        "appearance": "38岁左右中国工厂组长，短发，穿旧蓝色工装外套，神情严厉、习惯指挥人",
    },
    "旧友": {
        "prompt_en_seed": "A 30-year-old Chinese man, short black hair, worn dark jacket over old T-shirt, weary familiar look",
        "age_stage": "成年", "role_type": "adult", "age_range": "28-33岁", "age": 30,
        "gender": "男", "hair": "黑色短发", "outfit": "磨旧深色夹克内搭旧T恤", "era": "2010年代中国小城",
        "appearance": "30岁左右中国小城男性，短发，穿磨旧深色夹克和旧T恤，略带疲惫的熟人面孔",
    },
    "老板": {
        "prompt_en_seed": "A 45-year-old Chinese small business owner, short black hair, faded collared shirt, shrewd weathered look",
        "age_stage": "成年", "role_type": "adult", "age_range": "42-50岁", "age": 45,
        "gender": "男", "hair": "黑色短发", "outfit": "旧有领衬衫/旧夹克", "era": "2010年代中国小城",
        "appearance": "45岁左右中国小城小老板，短发，穿旧有领衬衫或旧夹克，精明现实",
    },
    "摊主": {
        "prompt_en_seed": "A 45-year-old Chinese street vendor, short black hair, faded old cotton jacket and apron, weathered tanned face, ordinary look",
        "age_stage": "成年", "role_type": "adult", "age_range": "42-50岁", "age": 45,
        "gender": "男", "hair": "黑色短发", "outfit": "旧棉衣和旧围裙", "era": "2010年代中国小城",
        "appearance": "45岁左右中国小城摊主，短发，皮肤黝黑，穿旧棉衣和旧围裙，普通生意人模样",
    },
    "朋友": {
        "prompt_en_seed": "A 28-year-old Chinese man, short black hair, faded casual jacket over old T-shirt, ordinary friendly look",
        "age_stage": "成年", "role_type": "adult", "age_range": "26-32岁", "age": 28,
        "gender": "男", "hair": "黑色短发", "outfit": "旧休闲夹克内搭旧T恤", "era": "2010年代中国小城",
        "appearance": "28岁左右中国小城普通男性，短发，穿旧休闲夹克和旧T恤，普通朋友模样",
    },
}

_CAST_FRAMING_EN = (
    "solo, one person only, centered head-and-shoulders portrait, front view looking at viewer, "
    "neutral expression, closed mouth, plain light grey background, photorealistic portrait photograph"
)
_CAST_FORBIDDEN_EN = (
    "character reference sheet", "reference sheet", "design sheet", "side view", "full body",
    "multiple views", "front and side views", "turnaround", "collage", "split screen",
    "multi-view", "multi view", "three view", "3 views", "contact sheet",
)

def _stage_role_type(raw: str = "", name: str = "", age: Any = None) -> str:
    """从「角色自身阶段字段/名字」推断角色类型；不要把出场阶段当年龄（见 infer_cast_structure）。"""
    t = f"{raw} {name}".lower()
    for k, v in _STAGE_ALIASES.items():
        if k in t:
            return v
    if any(k in name for k in ("奶奶", "爷爷", "外婆", "外公", "婆婆", "公公", "老太", "老头", "老人")):
        return "elder"
    try:
        a = int(age)
        if a <= 12:
            return "child"
        if a <= 17:
            return "teen"
        if a <= 24:
            return "youth"
        if a >= 60:
            return "elder"
    except (TypeError, ValueError):
        pass
    return ""


def _infer_gender_name2(name: str) -> str:
    n = str(name or "")
    if any(k in n for k in ("奶奶", "妈妈", "婆婆", "外婆", "婶", "姨", "姐", "妹", "嫂", "娘", "女", "她")):
        return "女"
    if any(k in n for k in ("爷爷", "爸爸", "公公", "外公", "叔", "伯", "哥", "弟", "男", "他", "老汉")):
        return "男"
    return ""


_STAGE_WORDS_ONLY = ("童年", "少年", "青年", "成年", "老年")


def _looks_like_stage_word_only(v: str) -> bool:
    t = str(v or "").strip()
    if not t:
        return False
    # "童年" / "青年、成年" / "童年/少年/青年/成年" 是出场阶段，不是年龄数字
    return bool(all(x in t for x in [t]) and any(w in t for w in _STAGE_WORDS_ONLY) and not re.search(r"\d", t))


def infer_cast_structure(ch: dict, novel: dict | None = None, *, era: str = "") -> dict:
    """返回补齐的结构化角色字段：age_stage/age_range/role_type/gender/outfit/era/age/hair。"""
    out = dict(ch or {})
    name = str(out.get("name") or "").strip()
    rule = _CAST_EXPLICIT_RULES.get(name) or {}
    # 1) 角色类型：只用「角色自身」的 age_stage/stage 或名字判断；
    #    age_range 在很多上游来自「出场集数阶段」（奶奶出现在童年集 → 写着童年），
    #    不能拿它当角色年龄，否则奶奶会被当小孩 / 配角全被默认成 28 岁。
    stage_raw = " ".join(str(out.get(k) or "") for k in ("age_stage", "stage", "stage_key"))
    prev_role = str(out.get("role_type") or "").strip().lower()
    role_type = (
        str(rule.get("role_type") or "")
        or (prev_role if prev_role in _STAGE_LABEL else "")
        or _stage_role_type(stage_raw, name, out.get("age"))
        or "adult"
    )
    if rule:
        role_type = str(rule.get("role_type") or role_type)

    # 2) 年代
    era_val = str(rule.get("era") or out.get("era") or era or "").strip()
    if not era_val:
        sd = (novel or {}).get("meta", {}) if isinstance(novel, dict) else {}
        era_val = str(sd.get("era") or "")

    # 3) 性别（修掉 奶奶/爷爷/女性被默认成男）
    gender = str(rule.get("gender") or out.get("gender") or "").strip()
    if not gender:
        gender = _infer_gender_name2(name) or _infer_gender_from_name(name) or _infer_gender_from_novel(name, novel) or "男"
    elif gender == "男" and _infer_gender_name2(name) == "女":
        gender = "女"

    # 4) 年龄
    age_val = out.get("age")
    if rule.get("age"):
        age_val = rule["age"]
    if not age_val:
        m = re.search(r"(\d{1,2})\s*[-~–—]\s*(\d{1,2})\s*岁", str(out.get("age_range") or ""))
        if m:
            age_val = round((int(m.group(1)) + int(m.group(2))) / 2)
    try:
        age_int = int(age_val)
    except (TypeError, ValueError):
        age_int = _STAGE_DEFAULT_AGE.get(role_type, 30)
    # 若年龄与阶段明显矛盾（例如奶奶被默认 28、孩子被默认 28），按阶段纠正
    if role_type == "elder" and age_int < 55:
        age_int = int(rule.get("age") or 68)
    if role_type == "child" and age_int > 14:
        age_int = int(rule.get("age") or 9)
    if role_type == "teen" and not (13 <= age_int <= 19):
        age_int = int(rule.get("age") or 16)
    if role_type == "youth" and not (16 <= age_int <= 26):
        age_int = int(rule.get("age") or 20)
    if role_type == "adult" and (age_int < 22 or age_int > 60):
        age_int = int(rule.get("age") or 30)

    # 5) 年龄区间/阶段/服装
    raw_range = str(out.get("age_range") or "").strip()
    if _looks_like_stage_word_only(raw_range):
        # 记录出场阶段但绝不当成角色年龄
        out["appearance_stage"] = raw_range
        age_range = ""
    elif re.search(r"\d", raw_range):
        age_range = raw_range
    else:
        age_range = ""
    if not age_range:
        age_range = str(rule.get("age_range") or _STAGE_DEFAULT_RANGE.get(role_type, f"{age_int}岁左右"))
    age_stage = str(rule.get("age_stage") or "").strip()
    if not age_stage:
        cur_stage = str(out.get("age_stage") or "").strip()
        age_stage = cur_stage if cur_stage in {"童年", "少年", "青年", "成年", "老年"} else _STAGE_LABEL.get(role_type, "成年")
    outfit = str(rule.get("outfit") or out.get("outfit") or out.get("clothing") or "").strip()
    hair = str(rule.get("hair") or out.get("hair") or "").strip()
    if not hair or hair == "短发":
        hair = rule.get("hair") or hair or ("齐肩灰白直发" if (role_type == "elder" and gender == "女") else ("短发" if gender == "男" else "齐肩直发"))
    appearance = str(out.get("appearance") or "").strip()
    if rule and rule.get("appearance"):
        # 去掉旧的默认锁行前缀后使用明确描述（旧数据里的「男性，28岁，发型短发」不能再标着奶奶）
        base = re.sub(r"^(?:[男女]性，\d+岁，发型[^；]*；?)", "", appearance)
        if base.startswith("男性，28岁") or base.startswith("女性，28岁"):
            base = ""
        appearance = rule["appearance"] + (f"；{base}" if base and base not in rule["appearance"] else "")
    out["age_stage"] = age_stage
    out["role_type"] = role_type
    out["age_range"] = age_range
    out["gender"] = gender
    out["age"] = age_int
    out["hair"] = hair
    out["outfit"] = outfit
    out["era"] = era_val
    if not out.get("clothing"):
        out["clothing"] = outfit
    if appearance:
        out["appearance"] = appearance
    return out


def cast_structured_hint(ch: dict) -> str:
    """给 Qwen 的结构化中文/英文混合提示（只用于生成 prompt 的上下文）。"""
    st = infer_cast_structure(ch)
    return (
        f"角色名：{st.get('name')}；年龄阶段：{st.get('age_stage')}；角色类型：{st.get('role_type')}；"
        f"年龄区间：{st.get('age_range')}（约{st.get('age')}岁）；性别：{st.get('gender')}；"
        f"发型：{st.get('hair')}；服装：{st.get('outfit') or st.get('clothing')}；"
        f"年代背景：{st.get('era')}；中文外貌/身份：{st.get('appearance') or st.get('identity') or ''}"
    )


def _strip_forbidden_cast_terms(text: str) -> str:
    t = str(text or "")
    import re as _re

    for phrase in _CAST_FORBIDDEN_EN:
        t = _re.sub(r"(?i)\b" + _re.escape(phrase) + r"\b", " ", t)
    t = _re.sub(r"\s+,", ",", t)
    t = _re.sub(r",\s*,+", ",", t)
    t = _re.sub(r"\s{2,}", " ", t)
    return t.strip(" ,;.\n\t")


_YOUTH_FAIR_SKIN_ROLES = {"child", "teen"}
_CAST_SKIN_FAIR_PHRASE = "fair light skin"


def _ensure_youth_skin_tone(text: str, role: str) -> str:
    """儿童/少年/青年定妆强制白净肤色（修掉"童年皮肤偏黑"）；老年保留 tanned/weathered 年代感。

    放在主语名词后的第一个逗号处插入，避免放在尾部被 34 词预算裁剪掉。
    """
    import re as _re

    t = str(text or "").strip()
    if role not in _YOUTH_FAIR_SKIN_ROLES:
        return t
    # 去掉把小孩/少年画黑、画糙、画老的皮肤词，统一替换为白净
    t = _re.sub(
        r"(?i)\b(?:tanned|tan|suntanned|sun-tanned|sunburned|sun-burned|bronzed|swarthy|dark|weathered|leathery|rough)\s+(?:facial\s+)?skin\b",
        _CAST_SKIN_FAIR_PHRASE,
        t,
    )
    t = _re.sub(r"(?i)\bweathered face\b", "clean youthful face", t)
    # 二次清理残留的 tanned/sunburned/weathered 等肤色词（如 "tanned weathered skin" 只替换到后一个）
    t = _re.sub(r"(?i)\b(?:tanned|tan|suntanned|sun-tanned|sunburned|sun-burned|bronzed|swarthy|weathered|leathery)\b", "", t)
    t = _re.sub(r"\s*,\s*,+", ", ", t)
    t = _re.sub(r"\s{2,}", " ", t).strip(" ,;.")
    low = t.lower()
    if any(
        k in low
        for k in (
            "fair light skin", "fair skin", "fair-skinned", "light skin", "light-skinned",
            "pale skin", "porcelain skin", "bright clean skin", "clear skin",
        )
    ):
        return t
    m = _re.search(r"(?i)\b(teenage boy|teenage girl|young man|young woman|boy|girl)\b", t)
    if m:
        pos = m.end()
        rest = t[pos:].lstrip()
        if rest.startswith(","):
            t = t[:pos] + ", " + _CAST_SKIN_FAIR_PHRASE + "," + rest[1:]
        elif rest.lower().startswith("with "):
            t = t[:pos] + " with " + _CAST_SKIN_FAIR_PHRASE + ", " + rest[5:]
        else:
            t = t[:pos] + ", " + _CAST_SKIN_FAIR_PHRASE + ((", " + rest) if rest else "")
    else:
        t = t + ", " + _CAST_SKIN_FAIR_PHRASE
    t = _re.sub(r"\s*,\s*,+", ", ", t)
    t = _re.sub(r"\s{2,}", " ", t)
    return t.strip(" ,;.")


def _word_budget_trim(text: str, max_words: int) -> str:
    """按逗号分句保留核心描述，超出词数从尾部裁剪，避免 CLIP 77-token 截断。"""
    import re as _re

    t = str(text or "").strip().strip(" .,;")
    if len(t.split()) <= max_words:
        return t
    parts = [p.strip() for p in _re.split(r"[,;]+", t) if p.strip()]
    kept: list[str] = []
    for p in parts:
        candidate = ", ".join(kept + [p])
        if len(candidate.split()) > max_words and kept:
            break
        kept.append(p)
    out = ", ".join(kept)
    if len(out.split()) > max_words:
        out = " ".join(out.split()[:max_words]).rstrip(" ,;")
    return out


def cast_portrait_prompt(ch: dict, *, style: str | None = None) -> str:
    """定妆母版专用英文 Prompt：单人正面头肩像 + 准确年龄 + <=58 词（防截断/防多视图/防双脸）。

    优先用明确角色 seed；否则用结构化字段自然句（Qwen 重写后仍会 converge 到这里）。
    """
    from app.video.prompt_en import english_only

    st = infer_cast_structure(ch)
    name = str(st.get("name") or "")
    role = str(st.get("role_type") or "adult")
    gender = str(st.get("gender") or "男")
    age = int(st.get("age") or _STAGE_DEFAULT_AGE.get(role, 30))
    rule_seed = str((_CAST_EXPLICIT_RULES.get(name) or {}).get("prompt_en_seed") or "").strip()
    core_src = str(st.get("prompt_en") or ch.get("prompt_en") or "").strip()
    core_src = english_only(core_src)
    # Qwen prompt 通常已含构图短语，这里先剥掉固定构图词再统一拼到尾部，保证总长可控。
    core = core_src
    low_core = core.lower()
    for tail in (
        "solo", "one person only", "centered head-and-shoulders portrait",
        "head-and-shoulders portrait", "front view looking at viewer", "front view",
        "neutral expression", "closed mouth", "plain light grey background",
        "photorealistic portrait photograph", "photorealistic portrait", "photorealistic photograph of a real human",
    ):
        core = re.sub(r"(?i)(?:,\s*)?" + re.escape(tail) + r"(?=\s*[,.]|\s*$)", "", core)
    core = _strip_forbidden_cast_terms(english_only(core)).strip(" .,;")
    # 旧词表式 / 过短 / 缺失年龄数字时使用明确 rule seed 或自然句保底
    has_age = bool(re.search(r"\b\d{1,2}\s*[- ]?\s*years?\s*[- ]?\s*old\b", core, re.I))
    low_c = core.lower()
    anchor_ok = True
    if rule_seed:
        if name == "奶奶" and not any(k in low_c for k in ("wrinkle", "elderly", "grandmother")):
            anchor_ok = False
        if name == "爷爷" and not any(k in low_c for k in ("wrinkle", "elderly", "grandfather")):
            anchor_ok = False
        if name == "童年陈默" and not any(k in low_c for k in ("child", "boy")):
            anchor_ok = False
        if name == "二胖" and not any(k in low_c for k in ("chubby", "round", "plump", "fat")):
            anchor_ok = False
        if name == "小磊" and not any(k in low_c for k in ("slim", "thin", "skinny", "lean")):
            anchor_ok = False
        if name == "少年陈默" and not any(k in low_c for k in ("long hair", "medium-long", "shoulder-length", "bangs")):
            anchor_ok = False
        if name == "少年陈默" and not any(k in low_c for k in ("shoulder-length", "medium-long", "long hair")):
            anchor_ok = False
    if not core or not has_age or len(core.split()) < 8 or not anchor_ok:
        core = rule_seed or cast_prompt_fallback(st)
    # 关键年龄/角色外观兜底（防止 Qwen 写歪）
    lc = core.lower()
    if role == "child" and not any(k in lc for k in ("boy", "child", "kid")):
        core = "A 10-year-old Chinese rural boy, round childlike face, " + core
    if role == "elder" and not any(k in lc for k in ("grandmother", "grandfather", "elderly", "old woman", "old man")):
        noun = "grandmother" if gender == "女" else "grandfather"
        core = f"A {age}-year-old Chinese rural {noun}, " + core
    if role == "child" and not any(k in lc for k in ("childlike", "round face", "child", "boy")):
        core += ", round childlike face, soft unformed features"
    if role == "elder" and not any(k in lc for k in ("wrinkle", "aged", "elderly")):
        core += ", deep facial wrinkles, aged weathered skin, grey-white hair"
    # 12岁阶段锚点：避免同一套 seed 串词
    if not has_age and str(age) not in core:
        core = f"A {age}-year-old Chinese {'woman' if gender == '女' else 'man'}, " + core
    # 童年/少年/青年强制白净肤色（老年保留 tanned/weathered）
    core = _ensure_youth_skin_tone(core, role)
    core = _word_budget_trim(core, 34)
    full = f"{core}, {_CAST_FRAMING_EN}"
    full = _strip_forbidden_cast_terms(full)
    # 最终护栏：<= 58 词；若超长只裁核心前半段（保留完整构图尾）
    if len(full.split()) > 58:
        max_core = max(12, 58 - len(_CAST_FRAMING_EN.split()) - 1)
        core = _word_budget_trim(core, max_core)
        full = f"{core}, {_CAST_FRAMING_EN}"
    return english_only(full)


def cast_prompt_fallback(ch: dict, *, style: str | None = None) -> str:
    """无 LLM 时的自然句英文保底（不走中文词表直译堆叠）。"""
    st = infer_cast_structure(ch)
    name = str(st.get("name") or "")
    rule_seed = str((_CAST_EXPLICIT_RULES.get(name) or {}).get("prompt_en_seed") or "").strip()
    if rule_seed:
        return f"{rule_seed}, {_CAST_FRAMING_EN}."
    role = str(st.get("role_type") or "adult")
    gender = "woman" if str(st.get("gender")) == "女" else "man"
    age = int(st.get("age") or 30)
    if role == "child":
        subject = f"A {age}-year-old Chinese rural boy"
    elif role == "teen":
        subject = f"A {age}-year-old Chinese teenage boy"
    elif role == "youth":
        subject = f"A {age}-year-old young Chinese man"
    elif role == "elder":
        subject = f"A {age}-year-old elderly Chinese {'woman' if gender == 'woman' else 'man'}"
    else:
        subject = f"A {age}-year-old Chinese {'woman' if gender == 'woman' else 'man'}"
    outfit = str(st.get("outfit") or st.get("clothing") or "").strip()
    outfit_en = ""
    from app.video.prompt_en import visual_en, has_cjk
    if outfit and not has_cjk(outfit):
        outfit_en = outfit
    elif outfit:
        outfit_en = visual_en(outfit)
    bits = [subject + (f", wearing {outfit_en}" if outfit_en else "")]
    if role in _YOUTH_FAIR_SKIN_ROLES:
        bits.append(_CAST_SKIN_FAIR_PHRASE)
    if role == "child":
        bits.append("round childlike face, big bright eyes, soft unformed features")
    elif role == "elder":
        bits.append("deep facial wrinkles, weathered aged skin, grey-white hair")
    elif role == "adult":
        bits.append("tired eyes, slightly weathered face, life-worn expression")
    core = _ensure_youth_skin_tone(", ".join(b for b in bits if b), role)
    core = _word_budget_trim(core, 34)
    return f"{core}, {_CAST_FRAMING_EN}."


def llm_cast_prompt(crew: Any, ch: dict, novel: dict | None = None, *, extra: str = "") -> str:
    """调用 Qwen 逐人生成自然英语定妆 Prompt（禁止词表直译/标签堆叠/多视图）。"""
    import json
    st = infer_cast_structure(ch, novel)
    hint = cast_structured_hint(st)
    title = (((novel or {}).get("meta") or {}).get("title") or "")
    system = (
        "You are a senior character portrait art director for live-action Chinese short dramas. "
        "Write ONE natural, grammatical English portrait prompt for the single character. "
        "Never translate Chinese words as a tag list. Never stack contradictory age tags. "
        "Never write a character reference sheet, side view, full body, or multiple views. "
        "Return JSON only: {\"prompt_en\": \"...\"}."
    )
    user = f"""项目：《{title}》
{extra}
角色设定：{hint}

请为这个角色写一段 **25-38 个英文单词** 的人物描写（不含构图尾），要求自然连贯、不是逗号堆标签：
1. 必须写出明确年龄数字和阶段（例如 10-year-old Chinese rural boy / 16-year-old Chinese teenage boy / 20-year-old Chinese young man / 30-year-old Chinese man / 68-year-old Chinese rural elderly woman / 71-year-old Chinese rural elderly man），不得混写互相冲突的词。
2. 写清性别、族裔（Chinese / East Asian）、发型、脸型五官、服装（颜色+款式）、年代气质、表情神态：
   - 奶奶 65-70 岁农村老太太：必须明显高龄（deep wrinkles across her face, prominent eye bags, sagging weathered skin, grey-white hair in a neat bun, faded dark padded cotton coat），绝不能年轻漂亮；
   - 爷爷 68-75 岁农村老人：必须明显高龄（deep forehead wrinkles, age spots, sunken eyes, sparse grey-white hair, tanned leathery weathered skin, slightly stooped, old padded jacket），绝不能年轻；
   - 童年陈默 / 二胖 / 小磊 等童年角色是 8–10 岁农村小孩：要有小孩的样子（round childlike face, big bright eyes, soft unformed facial features, small frame, childish innocent look），不能画成少年或大人；
   - **肤色硬规则**：所有儿童/少年角色（child/teen）必须明确写 `fair light skin, clean healthy complexion`（白净健康肤色），严禁写 tanned / weathered / sunburned / dark / leathery skin，避免把农村小孩画成皮肤黝黑；老年角色才保留 tanned weathered skin；
   - 少年陈默 13-14 岁（13 岁稚气少年）：90 年代古惑仔风黑色及颈中长发、略及肩（messy shoulder-length black hair with long side-swept bangs, 1990s Young and Dangerous style），脸更稚嫩像初中生，叛逆扮酷，不要短发、不要显老；
   - 青年陈默 20 岁穿旧工装外套；成年陈默 30 岁穿旧夹克、疲惫眼神。
3. **不要写构图/背景词**（代码会自动补 solo, one person only, centered head-and-shoulders portrait, front view looking at viewer, neutral expression, closed mouth, plain light grey background, photorealistic portrait photograph）。
4. **只画这一个人**：不要其他人物、不要双脸、不要拼图/多视图/设定集/侧脸/全身/文字/水印；不要写 16:9。
5. 用英文自然句，不要用中文，不要解释，只输出 JSON。
"""
    try:
        llm = crew._llm_factory("write") if hasattr(crew, "_llm_factory") else None
        if llm is not None:
            raw = llm.chat(system, user, temperature=0.45, max_tokens=280)
        else:
            data = crew.ask_json(user, temperature=0.45, agent="vision_translator")
            raw = json.dumps(data, ensure_ascii=False)
        txt = str(raw or "").strip()
        # 提取 JSON
        try:
            from app.jsonutil import extract_json
            obj = extract_json(txt)
            if isinstance(obj, dict):
                txt = str(obj.get("prompt_en") or obj.get("prompt") or obj.get("english_prompt") or txt).strip()
        except Exception:
            pass
        txt = txt.strip().strip('"').strip("`")
        return normalize_cast_prompt(txt, st)
    except Exception:
        return normalize_cast_prompt(cast_prompt_fallback(ch), st)


def normalize_cast_prompt(text: str, st: dict | None = None) -> str:
    """清洗 Qwen 输出并输出 <=58 词的定妆母版 Prompt（单人正面头肩，防多视图/防截断）。"""
    from app.video.prompt_en import english_only
    st = dict(st or {})
    t = str(text or "").strip()
    if t.startswith("{"):
        try:
            import json as _json
            obj = _json.loads(t)
            if isinstance(obj, dict):
                t = str(obj.get("prompt_en") or obj.get("prompt") or "").strip()
        except Exception:
            pass
    t = english_only(t).strip().strip('"').strip()
    if not t:
        return cast_portrait_prompt(st) if st else ""
    # 去掉与年龄阶段冲突的标签（修掉 model 输出 young woman/young man 等）
    role = str(st.get("role_type") or "")
    if role == "child":
        for bad in ("young adult", "adult man", "teenage", "middle-aged", "30-year-old", "20-year-old", "old man", "elderly"):
            t = re.sub(r"(?i)\b" + re.escape(bad) + r"\b", "", t)
    if role == "elder":
        for bad in ("young man", "young woman", "youthful", "20-year-old", "30-year-old", "teenage", "child"):
            t = re.sub(r"(?i)\b" + re.escape(bad) + r"\b", "", t)
    if role == "teen":
        for bad in ("middle-aged", "old man", "old woman", "grey hair", "grey-white hair"):
            t = re.sub(r"(?i)\b" + re.escape(bad) + r"\b", "", t)
    t = re.sub(r"\s+,", ",", t)
    t = re.sub(r"\s{2,}", " ", t).strip(" ,;.")
    # 角度/构图统一收敛到「单人正面头肩」，剔除多视图词
    t = _strip_forbidden_cast_terms(t)
    t = re.sub(
        r"(?i)\b(?:photorealistic\s+)?(?:photograph|photo)\s+of\s+a\s+real\s+human\b",
        "photorealistic portrait photograph",
        t,
    )
    t = re.sub(r"(?i)\bfront\s+view\b", "front view looking at viewer", t)
    low = t.lower()
    # 年龄数字兜底（防模型漏写/清洗丢失）
    age = st.get("age")
    try:
        age_n = int(age) if age not in (None, "") else None
    except (TypeError, ValueError):
        age_n = None
    if age_n and not re.search(rf"\b{age_n}\s*[- ]?\s*years?\s*[- ]?\s*old\b", low):
        noun = "woman" if str(st.get("gender")) == "女" else "man"
        if role == "child":
            noun = "boy"
        elif role == "elder":
            noun = f"rural {'grandmother' if str(st.get('gender')) == '女' else 'grandfather'}"
        elif role == "teen":
            noun = "teenage boy"
        elif role == "youth":
            noun = "young Chinese man"
        prefix = f"A {age_n}-year-old Chinese {noun}"
        if not t.lower().startswith(prefix.lower()):
            t = f"{prefix}, {t}"
    # 自然语言核心 <= 34 词，再拼固定构图尾，保证 <= 58 词（防 CLIP 77-token 截断）
    core = t
    for tail in (
        "solo", "one person only", "centered head-and-shoulders portrait",
        "head-and-shoulders portrait", "front view looking at viewer",
        "neutral expression", "closed mouth", "plain light grey background",
        "photorealistic portrait photograph", "photorealistic portrait",
    ):
        core = re.sub(r"(?i)(?:,\s*)?" + re.escape(tail) + r"(?=\s*[,.]|\s*$)", "", core)
    core = _ensure_youth_skin_tone(core.strip(" ,;."), role)
    core = _word_budget_trim(core, 34)
    if not core:
        return cast_portrait_prompt(st) if st else f"{_CAST_FRAMING_EN}."
    out = f"{core}, {_CAST_FRAMING_EN}"
    if len(out.split()) > 58:
        max_core = max(12, 58 - len(_CAST_FRAMING_EN.split()) - 1)
        core = _word_budget_trim(core, max_core)
        out = f"{core}, {_CAST_FRAMING_EN}"
    if not out.endswith("."):
        out += "."
    return out


def enrich_character_traits(
    ch: dict,
    novel: dict | None = None,
    *,
    note: str = "",
) -> dict:
    """Force structured gender/age/hair/stage from novel setting (+ optional redraw note)."""
    out = dict(ch or {})
    name = (out.get("name") or "").strip() or "角色"
    out["name"] = name
    text_blob = " ".join(
        str(out.get(k) or "")
        for k in ("appearance", "identity", "look", "visual", "description", "ref_prompt", "role")
    )
    parsed = _parse_traits_from_text(text_blob)
    if not out.get("gender") and parsed.get("gender"):
        out["gender"] = parsed["gender"]
    if not out.get("age") and parsed.get("age"):
        out["age"] = parsed["age"]
    if not out.get("hair") and parsed.get("hair"):
        out["hair"] = parsed["hair"]
    # 明确名称规则 + 结构化字段推断（修掉奶奶/爷爷/童年陈默等默认 28/30 岁、默认性别男）
    era = ""
    try:
        if isinstance(novel, dict):
            sd = novel.get("short_drama") if isinstance(novel.get("short_drama"), dict) else {}
            era = str(sd.get("era") or (novel.get("meta") or {}).get("era") or "")
    except Exception:
        era = ""
    if note:
        out = apply_redraw_note_traits(out, note)
    st = infer_cast_structure(out, novel, era=era)
    # 红笔建议若显式改了年龄/性别，以建议为准（但仍保留阶段字段一致性）
    if note and (_AGE_RE.search(note) or _NOTE_FEMALE.search(note) or _NOTE_MALE.search(note)):
        if _NOTE_FEMALE.search(note):
            st["gender"] = "女"
        elif _NOTE_MALE.search(note):
            st["gender"] = "男"
        m = _AGE_RE.search(note)
        if m:
            try:
                st["age"] = int(m.group(1))
            except ValueError:
                pass
    out.update(st)
    # keep appearance string enriched（不重复堆叠前缀）
    ap = re.sub(r"^(?:[男女]性，\d+岁，发型[^；]*；?)", "", (out.get("appearance") or "").strip())
    lock_line = f"{out.get('gender')}性，{out.get('age')}岁，发型{out.get('hair')}"
    out["appearance"] = f"{lock_line}；{ap}" if ap else lock_line
    # stable unique face_id — never face_xxx / shared placeholders
    fid = str(out.get("face_id") or "")
    if (not fid) or ("xxx" in fid.lower()) or fid in {"face_", "face"}:
        out["face_id"] = f"face_{name}"
    else:
        if not out.get("face_id_locked") and not fid.endswith(name) and f"face_{name}" != fid:
            out["face_id"] = f"face_{name}"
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
    # 定妆母版固定 1:1：走紧凑单人正脸头肩 Prompt（<=58 词），避免 16:9 多视图/
    # CLIP 77-token 截断丢年龄与构图约束；旧 16:9/9:16 分镜参考提示保持兼容。
    try:
        from app.video.render_spec import normalize_aspect

        if normalize_aspect(aspect) == "1:1":
            return english_only(cast_portrait_prompt(enriched))
    except Exception:
        pass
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
    # 若还没有 Qwen 自然英语 prompt，先用自然句保底（禁止中文词表标签堆叠）；
    # pipeline 生成定妆前会调用 Qwen 逐人重写成自然英语定妆 Prompt。
    if not str(out.get("prompt_en") or "").strip() or str(out.get("prompt_source") or "") != "qwen_cast":
        if not out.get("prompt_manual") and not str(out.get("prompt_en") or "").strip():
            out["prompt_en"] = cast_prompt_fallback(out, style=style_label)
            out["prompt_source"] = "fallback"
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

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


# 常见姓 + 名；从画面/对白抽「有名有姓」角色（非 cast 字段）
_CN_SURNAMES = set(
    "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜戚谢邹喻柏水窦章"
    "云苏潘葛奚范彭郎鲁韦昌马苗凤花方俞任袁柳唐薛伍余米贝姚孟顾尹江钟徐邱骆高夏蔡田樊胡凌"
    "霍虞万支柯昝管卢莫经房裘缪干解应宗丁宣贲邓郁单杭洪包诸左石崔吉钮龚程嵇邢滑裴陆荣翁"
)
# 仅用「人在做事」锚点；勿用单字 和/与/对/向（易误伤「高饱和」「李明面对」）
_NAMED_ACTION_RE = re.compile(
    r"^(?:走上|走下|走进|走出|走来|走去|站起|坐在|坐下|站在|看向|看着|望着|转头|"
    r"开口|说道?|问道?|喊道?|笑道?|回答|宣布|清了清|拍了拍|点了点|挥手|"
    r"拿起|放下|抬起|盯着|盯住|凝视|面对|对着|对著|推开|推门)"
)
# 对白说话人：赵刚：“… / 赵刚道：「… / 赵刚: "
_NAMED_SPEAKER_RE = re.compile(
    rf"(?P<name>(?:[{''.join(sorted(_CN_SURNAMES))}])[\u4e00-\u9fff]{{1,2}})"
    r"(?:道|说|问|喊|笑|答)?\s*[：:]\s*[“\"「]"
)
_EXTRA_NICK_RE = re.compile(r"^小[\u4e00-\u9fff]{1,2}$")
_SKIP_NAME_TOKENS = {
    "公司",
    "会议",
    "同事",
    "员工",
    "老板",
    "经理",
    "主任",
    "自己",
    "大家",
    "我们",
    "他们",
    "她们",
    "什么",
    "这个",
    "那个",
    "一个",
    "没有",
    "可以",
    "已经",
    "因为",
    "所以",
    "但是",
    "如果",
    "开始",
    "进行",
    "决定",
    "工作",
    "表现",
    "业务",
    "模式",
    "技术",
    "时代",
    "压力",
    "未来",
    "职业",
    "生涯",
    "灯光",
    "气氛",
    "讲台",
    "办公室",
    "会议室",
    "高饱",
    "李明面",
}


def is_extra_nickname(name: str | None) -> bool:
    """「小王/小李」等路人昵称：不定妆出包，按群演处理。"""
    n = str(name or "").strip()
    return bool(n and _EXTRA_NICK_RE.match(n))


def extract_named_roles_from_text(*texts: str) -> list[str]:
    """从画面/对白正文抽有名角色；跳过占位名与「小X」群演昵称。

    优先姓+1字名（李明），避免「李明面」「高饱和」被吃成假名。
    另抓对白说话人「赵刚：“…」。
    """
    from app.video.flux_prompt import _is_placeholder_cast

    found: list[str] = []
    seen: set[str] = set()

    def _accept(nm: str) -> None:
        nm = (nm or "").strip()
        if not nm or nm in seen:
            return
        if nm in _SKIP_NAME_TOKENS or is_extra_nickname(nm) or _is_placeholder_cast(nm):
            return
        seen.add(nm)
        found.append(nm)

    blob = "\n".join(str(t or "") for t in texts)
    if not blob.strip():
        return found
    # 1) 对白说话人
    for m in _NAMED_SPEAKER_RE.finditer(blob):
        _accept(m.group("name") or "")
    # 2) 动作锚点（走上讲台…）
    i = 0
    n = len(blob)
    while i < n:
        ch = blob[i]
        if ch not in _CN_SURNAMES:
            i += 1
            continue
        matched = None
        # 短名优先：2 字再 3 字
        for L in (2, 3):
            if i + L > n:
                continue
            nm = blob[i : i + L]
            if not all("\u4e00" <= c <= "\u9fff" for c in nm[1:]):
                continue
            if nm in _SKIP_NAME_TOKENS or is_extra_nickname(nm) or _is_placeholder_cast(nm):
                continue
            if _NAMED_ACTION_RE.match(blob[i + L :]):
                matched = nm
                break
        if matched:
            _accept(matched)
            i += len(matched)
        else:
            i += 1
    return found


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


_MALE_HAIR = (
    "短碎发",
    "侧分短发",
    "寸头",
    "中分短发",
    "微卷短发",
    "板上寸",
    "自然蓬松短发",
    "偏分背头",
)
_FEMALE_HAIR = (
    "齐肩直发",
    "长直发",
    "低马尾",
    "波波头",
    "微卷中长发",
    "空气刘海短发",
    "及肩外翻",
    "高马尾",
)
_MALE_WARDROBE = (
    "深蓝商务衬衫",
    "灰色西装外套",
    "黑色高领毛衣",
    "浅蓝牛津纺衬衫",
    "深色夹克",
    "白色Polo衫",
    "条纹衬衫配领带",
    "卡其休闲西装",
)
_FEMALE_WARDROBE = (
    "米色西装套装",
    "白衬衫黑裙",
    "针织开衫",
    "职业连衣裙",
    "浅蓝衬衫",
    "深蓝外套",
    "灰绿衬衫领结",
    "黑色小西装",
)
_FACE_MARKS = (
    "浓眉深目",
    "圆脸温和",
    "方脸下颌线清晰",
    "高鼻梁窄脸",
    "略圆鼻尖",
    "细长眼",
    "厚唇",
    "薄唇",
    "卧蚕",
    "轻微法令纹",
    "高颧骨",
    "娃娃脸",
)
_ROLE_GENDER_HINTS = (
    (("HR", "人事", "秘书", "前台", "女主", "女配", "女士", "姑娘"), "女"),
    (("男主", "男配", "先生", "保安", "司机"), "男"),
)
_ROLE_AGE_HINTS = (
    (("高层", "老板", "专家", "教授", "董事", "面试官"), (42, 55)),
    (("经理", "主管", "组长", "HR"), (32, 40)),
    (("小", "实习生", "新人", "助理", "学生"), (22, 27)),
)


def _stable_pick(name: str, options: tuple[str, ...] | list[str], *, salt: str = "") -> str:
    opts = list(options)
    if not opts:
        return ""
    h = int(hashlib.sha1(f"{salt}|{name}".encode("utf-8")).hexdigest()[:8], 16)
    return opts[h % len(opts)]


def _stable_age(name: str, lo: int, hi: int) -> int:
    h = int(hashlib.sha1(f"age|{name}".encode("utf-8")).hexdigest()[:8], 16)
    return int(lo) + (h % max(1, int(hi) - int(lo) + 1))


def _wardrobe_text(ch: dict) -> str:
    w = ch.get("wardrobe")
    if isinstance(w, list):
        return "、".join(str(x) for x in w if x)
    return str(w or "").strip()


def normalize_wardrobe_mode(mode: str | None) -> str:
    m = (mode or "").strip()
    if m in {"多套", "multi", "multiple", "sets"}:
        return "多套"
    return "统一"


def wardrobe_sets_of(ch: dict) -> list[str]:
    """Normalize wardrobe_sets / wardrobe into a clean list of outfit strings."""
    sets = ch.get("wardrobe_sets")
    out: list[str] = []
    if isinstance(sets, list):
        out = [str(x).strip() for x in sets if str(x).strip()]
    elif isinstance(sets, str) and sets.strip():
        out = [ln.strip() for ln in sets.replace("；", "\n").splitlines() if ln.strip()]
        if len(out) == 1 and "、" in out[0]:
            out = [p.strip() for p in out[0].split("、") if p.strip()]
    if not out:
        t = _wardrobe_text(ch)
        if t:
            out = [t]
    return out


def wardrobe_for_episode(ch: dict, *, episode_index: int = 1) -> str:
    """Per-episode wardrobe: 统一=always first set; 多套=rotate by episode."""
    mode = normalize_wardrobe_mode(ch.get("wardrobe_mode"))
    sets = wardrobe_sets_of(ch)
    if not sets:
        return ""
    if mode != "多套" or len(sets) == 1:
        return sets[0]
    ei = max(1, int(episode_index or 1))
    return sets[(ei - 1) % len(sets)]


def height_cm_of(ch: dict) -> int | None:
    """Canonical height in cm for cross-episode proportion lock."""
    raw = ch.get("height_cm")
    if raw in (None, ""):
        raw = ch.get("height")
    try:
        n = int(round(float(raw)))
    except (TypeError, ValueError):
        n = 0
    if 120 <= n <= 220:
        return n
    # gender defaults so locks always carry a stable height
    gender = str(ch.get("gender") or "")
    return 165 if gender == "女" else 175


def apply_body_lock_fields(ch: dict) -> dict:
    """Ensure height_cm + wardrobe_mode/sets + wardrobe image assets exist (all episodes share)."""
    out = dict(ch or {})
    h = height_cm_of(out)
    if h:
        out["height_cm"] = h
        out["height"] = h
    mode = normalize_wardrobe_mode(out.get("wardrobe_mode"))
    out["wardrobe_mode"] = mode
    sets = wardrobe_sets_of(out)
    if sets:
        out["wardrobe_sets"] = sets
        # keep legacy wardrobe as primary set for older readers
        out["wardrobe"] = [sets[0]] if mode == "统一" else sets
    try:
        from app.video.cast_pack import sync_wardrobe_pack

        sync_wardrobe_pack(out, None)
    except Exception:
        pass
    return out


def _role_bias_traits(name: str, role: str) -> dict[str, Any]:
    blob = f"{name}|{role}"
    out: dict[str, Any] = {}
    for keys, g in _ROLE_GENDER_HINTS:
        if any(k in blob for k in keys):
            out["gender"] = g
            break
    for keys, (lo, hi) in _ROLE_AGE_HINTS:
        if any(k in blob for k in keys):
            out["age"] = _stable_age(name, lo, hi)
            break
    return out


def _assign_distinct_look(out: dict) -> dict:
    """Fill hair/wardrobe/face_mark from name-stable palettes when still generic."""
    name = out.get("name") or "角色"
    gender = out.get("gender") or "男"
    hair = (out.get("hair") or "").strip()
    generic_hair = hair in {"", "短发", "长发", "直发"}
    if generic_hair:
        out["hair"] = _stable_pick(
            name, _FEMALE_HAIR if gender == "女" else _MALE_HAIR, salt="hair"
        )
    if not _wardrobe_text(out):
        w = _stable_pick(
            name, _FEMALE_WARDROBE if gender == "女" else _MALE_WARDROBE, salt="wardrobe"
        )
        out["wardrobe"] = [w]
    if not (out.get("face_mark") or "").strip():
        out["face_mark"] = _stable_pick(name, _FACE_MARKS, salt="face")
    return out


def diversify_cast_traits(chars: list[dict]) -> list[dict]:
    """Ensure roster does not collapse to same age/hair/wardrobe; keep each seed unique."""
    seen: set[tuple] = set()
    out_list: list[dict] = []
    for i, raw in enumerate(chars or []):
        ch = enrich_character_traits(raw)
        key = (
            ch.get("gender"),
            int(ch.get("age") or 0),
            ch.get("hair"),
            _wardrobe_text(ch),
            ch.get("face_mark"),
        )
        if key in seen:
            # bump age ± and re-pick hair/wardrobe with salt
            name = ch.get("name") or f"char{i}"
            try:
                age = int(ch.get("age") or 30) + 1 + (i % 5)
            except (TypeError, ValueError):
                age = 28 + i
            ch["age"] = max(18, min(65, age))
            gender = ch.get("gender") or "男"
            ch["hair"] = _stable_pick(
                name, _FEMALE_HAIR if gender == "女" else _MALE_HAIR, salt=f"hair-d{i}"
            )
            ch["wardrobe"] = [
                _stable_pick(
                    name,
                    _FEMALE_WARDROBE if gender == "女" else _MALE_WARDROBE,
                    salt=f"ward-d{i}",
                )
            ]
            ch["face_mark"] = _stable_pick(name, _FACE_MARKS, salt=f"face-d{i}")
            lock_line = f"{gender}性，{ch['age']}岁，发型{ch['hair']}，{ch['face_mark']}，着{_wardrobe_text(ch)}"
            ch["appearance"] = lock_line
            ch["seed"] = face_seed_key(ch)
            key = (
                ch.get("gender"),
                int(ch.get("age") or 0),
                ch.get("hair"),
                _wardrobe_text(ch),
                ch.get("face_mark"),
            )
        seen.add(key)
        out_list.append(ch)
    return out_list


def enrich_character_traits(
    ch: dict,
    novel: dict | None = None,
    *,
    note: str = "",
) -> dict:
    """Force structured gender/age/hair/wardrobe from novel (+ optional redraw note)."""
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
    role = str(out.get("role") or "")
    bias = _role_bias_traits(name, role)
    if not gender:
        gender = bias.get("gender") or ""
    if not gender:
        if any(x in role for x in ("女主", "女配", "女士")):
            gender = "女"
        elif any(x in role for x in ("男主", "男配", "先生")):
            gender = "男"
    if not age:
        age = bias.get("age")
    if not hair:
        hair = ""  # filled by _assign_distinct_look
    if not age:
        age = _stable_age(name, 26, 36)
    try:
        age = int(age)
    except (TypeError, ValueError):
        age = _stable_age(name, 26, 36)
    out["gender"] = gender or "男"
    out["age"] = age
    out["hair"] = hair
    out = _assign_distinct_look(out)
    # keep appearance string enriched
    ward = _wardrobe_text(out)
    mark = (out.get("face_mark") or "").strip()
    lock_line = f"{out['gender']}性，{out['age']}岁，发型{out['hair']}"
    if mark:
        lock_line += f"，{mark}"
    if ward:
        lock_line += f"，着{ward}"
    ap = (out.get("appearance") or "").strip()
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
    # 禁止挂别人的参考图
    own_stem = f"{''.join(c for c in name if c.isalnum() or c in '_-') or 'char'}_face"
    refs = []
    for r in list(out.get("ref_images") or []):
        stem = Path(str(r)).stem
        if stem == own_stem or Path(str(r)).name.startswith(own_stem):
            refs.append(r)
    out["ref_images"] = refs
    out = apply_redraw_note_traits(out, note)
    out = _assign_distinct_look(out)
    ward = _wardrobe_text(out)
    mark = (out.get("face_mark") or "").strip()
    lock_line = f"{out.get('gender')}性，{out.get('age')}岁，发型{out.get('hair')}"
    if mark:
        lock_line += f"，{mark}"
    if ward:
        lock_line += f"，着{ward}"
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
            _wardrobe_text(ch),
            str(ch.get("face_mark") or ""),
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


_HAIR_EN = {
    "侧分短发": "side-parted short black hair",
    "中分短发": "center-parted short black hair",
    "偏分短发": "side-swept short black hair",
    "侧分": "side-parted",
    "中分": "center-parted",
    "偏分": "side-swept",
    "短发": "short hair",
    "长发": "long hair",
    "中长发": "medium-length hair",
    "齐肩发": "shoulder-length hair",
    "卷发": "curly hair",
    "直发": "straight hair",
    "马尾": "ponytail",
    "丸子头": "hair bun",
    "披肩发": "shoulder-length straight hair",
    "寸头": "crew cut",
    "光头": "bald head",
    "微卷发": "slightly wavy hair",
    "黑发": "black hair",
    "白发": "white hair",
    "金发": "blonde hair",
    "棕发": "brown hair",
}
_FACE_MARK_EN = {
    "高颧骨": "high cheekbones",
    "方脸": "square jawline",
    "圆脸": "round face",
    "瓜子脸": "oval face",
    "长脸": "long face",
    "瘦削": "slim face",
    "高鼻": "high nose bridge",
    "单眼皮": "monolid eyes",
    "双眼皮": "double eyelids",
    "浓眉": "thick eyebrows",
    "剑眉": "straight sharp eyebrows",
    "眼镜": "wearing glasses",
    "络腮胡": "full beard",
    "胡茬": "stubble beard",
    "清秀": "delicate facial features",
    "英俊": "handsome facial features",
    "成熟": "mature look",
    "年轻": "youthful look",
}
_WARDROBE_EN = {
    "深色夹克": "dark jacket",
    "黑色夹克": "black jacket",
    "夹克": "jacket",
    "深色西装": "dark business suit",
    "黑西装": "black business suit",
    "西装": "business suit",
    "白衬衫": "white dress shirt",
    "衬衫": "dress shirt",
    "休闲装": "casual clothes",
    "休闲": "casual clothes",
    "工装": "workwear",
    "风衣": "trench coat",
    "大衣": "overcoat",
    "卫衣": "hoodie",
    "T恤": "t-shirt",
    "毛衣": "sweater",
    "连衣裙": "dress",
    "旗袍": "qipao",
    "制服": "uniform",
    "深色": "dark-colored",
    "浅色": "light-colored",
    "黑色": "black",
    "白色": "white",
    "灰色": "grey",
    "蓝色": "blue",
}
_APPEAR_EN = tuple(
    sorted(
        (
            *_FACE_MARK_EN.items(),
            *_WARDROBE_EN.items(),
            ("黑发", "black hair"),
            ("白发", "white hair"),
            ("金发", "blonde hair"),
            ("棕发", "brown hair"),
            ("东亚", "East Asian features"),
            ("华人", "Chinese East Asian features"),
            ("中国人", "Chinese East Asian features"),
        ),
        key=lambda kv: -len(kv[0]),
    )
)


def _map_zh_dict(text: str, table: dict[str, str]) -> list[str]:
    """Longest-first non-overlapping Chinese→EN map (consume matched spans)."""
    t = text or ""
    bits: list[str] = []
    for zh, en in sorted(table.items(), key=lambda kv: -len(kv[0])):
        if zh and zh in t and en not in bits:
            bits.append(en)
            t = t.replace(zh, " ")
    return bits


def _hair_to_en(hair: str) -> str:
    h = (hair or "").strip()
    if not h:
        return "short black hair"
    if re.fullmatch(r"[A-Za-z0-9 ,.\-']+", h):
        return h
    # longest-key first so 侧分短发 wins over 短发
    for zh, en in sorted(_HAIR_EN.items(), key=lambda kv: -len(kv[0])):
        if zh in h:
            # if we only matched a part modifier, still add length
            if zh in {"侧分", "中分", "偏分"} and "发" in h:
                length = "long hair" if "长" in h else "short hair"
                color = "black hair" if ("黑" in h or "发" in h) else ""
                return ", ".join(x for x in (en, length if "hair" not in en else "", color) if x)
            if "hair" not in en and "cut" not in en and "bald" not in en and "ponytail" not in en and "bun" not in en:
                return f"{en} short black hair"
            return en
    if "长" in h:
        return "long black hair"
    if "卷" in h:
        return "curly black hair"
    return "short black hair"


def _wardrobe_to_en(text: str) -> str:
    t = (text or "").strip()
    if not t:
        return ""
    if re.fullmatch(r"[A-Za-z0-9 ,.\-'/;:()]+", t):
        return t
    bits = _map_zh_dict(t, _WARDROBE_EN)
    if bits:
        return " ".join(bits) if len(bits) > 1 and bits[0].endswith("-colored") else ", ".join(bits)
    # last resort: keep a readable English placeholder from common nouns
    if "衣" in t or "装" in t or "服" in t:
        return "signature outfit matching locked wardrobe"
    return "signature everyday outfit"


def _face_mark_to_en(text: str) -> str:
    t = (text or "").strip()
    if not t:
        return ""
    if re.fullmatch(r"[A-Za-z0-9 ,.\-'/;:()]+", t):
        return t
    bits = _map_zh_dict(t, _FACE_MARK_EN)
    return ", ".join(bits)


def _race_to_en(ch: dict) -> str:
    raw = str(
        ch.get("race")
        or ch.get("ethnicity")
        or ch.get("ancestry")
        or ch.get("nationality")
        or ""
    ).strip()
    if raw:
        if re.fullmatch(r"[A-Za-z0-9 ,.\-']+", raw):
            return raw
        mapped = _zh_traits_to_en(raw)
        if mapped:
            return mapped
    name = str(ch.get("name") or "")
    # Chinese / CJK names default to East Asian so Flux does not invent Western faces
    if re.search(r"[\u4e00-\u9fff]", name) or any(
        k in raw for k in ("中", "华", "汉", "东亚")
    ):
        return "East Asian Chinese features, natural black hair"
    return "distinct ethnic features matching locked identity"


def _zh_traits_to_en(text: str) -> str:
    """Map common Chinese appearance phrases → English; drop leftover CJK noise."""
    t = (text or "").strip()
    if not t:
        return ""
    if re.fullmatch(r"[A-Za-z0-9 ,.\-'/;:()]+", t):
        return t
    bits: list[str] = []
    for zh, en in _APPEAR_EN:
        if zh in t and en not in bits:
            bits.append(en)
    # hair phrases not already covered
    for zh, en in sorted(_HAIR_EN.items(), key=lambda kv: -len(kv[0])):
        if zh in t and en not in bits and "hair" in en:
            bits.append(en)
            break
    # strip CJK / punctuation leftovers; keep ascii fragments
    ascii_bits = re.findall(r"[A-Za-z][A-Za-z0-9 \-']{1,40}", t)
    for a in ascii_bits:
        a = a.strip()
        if a and a.lower() not in {b.lower() for b in bits}:
            bits.append(a)
    return ", ".join(bits)


def _style_prompt_en(style_label: str = "真人") -> str:
    from app.video.render_spec import STYLE_PRESETS, normalize_style

    sid = normalize_style(style_label)
    for k, meta in STYLE_PRESETS.items():
        if (meta.get("label") or "") == style_label:
            sid = k
            break
    return (STYLE_PRESETS.get(sid) or STYLE_PRESETS["live"]).get("prompt") or "photorealistic"


def ref_prompt_for_character(
    ch: dict,
    *,
    style_label: str = "真人",
    aspect: str = "16:9",
    note: str = "",
    portrait_mode: str | None = None,
) -> str:
    """定妆英文提示：身份/发型/五官/身高/服装在前，风格在后；中文名不入画面。"""
    enriched = enrich_character_traits(ch, note=note)
    enriched = apply_body_lock_fields(enriched)
    name = enriched.get("name") or "角色"
    gender = enriched.get("gender") or "男"
    age = enriched.get("age") or 30
    try:
        age_i = int(age)
    except (TypeError, ValueError):
        age_i = 30
    hair_en = _hair_to_en(str(enriched.get("hair") or "短发"))
    face_mark_en = _face_mark_to_en(str(enriched.get("face_mark") or ""))
    if not face_mark_en:
        face_mark_en = _zh_traits_to_en(
            str(enriched.get("appearance") or enriched.get("identity") or "")
        )
    wardrobe_src = wardrobe_for_episode(enriched, episode_index=1)
    wardrobe_en = _wardrobe_to_en(wardrobe_src or "") or "signature everyday outfit"
    appearance_en = _zh_traits_to_en(
        str(enriched.get("appearance") or enriched.get("identity") or "")
    )
    # appearance often duplicates age/hair/wardrobe — drop already-emitted cues
    drop_bits = {
        hair_en,
        wardrobe_en,
        face_mark_en,
        f"{age_i}",
        "dark jacket",
        "jacket",
        "dark-colored",
        "side-parted short black hair",
        "short black hair",
        "high cheekbones",
    }
    if appearance_en:
        parts = [p.strip() for p in appearance_en.split(",") if p.strip()]
        appearance_en = ", ".join(
            p for p in parts if p.lower() not in {d.lower() for d in drop_bits if d}
        )
    height_cm = height_cm_of(enriched)
    race_en = _race_to_en(enriched)
    gender_en = "adult woman" if gender == "女" else "adult man"
    raw_id = str(enriched.get("face_id") or "").strip()
    ascii_id = "".join(c for c in raw_id if c.isascii() and (c.isalnum() or c in "_-"))
    ascii_name = "".join(c for c in name if c.isascii() and c.isalnum())[:16]
    # 提示里只用 ASCII token；中文名不进画面/不进 prompt 正文
    token = (
        ascii_id
        if ascii_id.startswith("face_") and len(ascii_id) > 6
        else (f"face_{ascii_name}" if ascii_name else f"face_{abs(hash(name)) % 10_000_000}")
    )
    from app.video.face_weights import CAST_REF_PROMPT_SUFFIX
    from app.video.render_spec import normalize_portrait_mode, portrait_prompt_bit

    mode = normalize_portrait_mode(
        portrait_mode or enriched.get("portrait_mode") or "basic"
    )
    framing = portrait_prompt_bit(mode) if mode != "basic" else CAST_REF_PROMPT_SUFFIX
    style_en = _style_prompt_en(style_label)
    body_en = (
        f"height {height_cm}cm, adult body proportions locked across all episodes"
        if height_cm
        else "adult body proportions locked across all episodes"
    )
    ward_policy = (
        "wardrobe policy: single signature outfit locked for whole series"
        if normalize_wardrobe_mode(enriched.get("wardrobe_mode")) == "统一"
        else "wardrobe policy: multiple approved outfits, keep same body proportions and face"
    )

    # 身份块必须在风格词之前，避免 Flux 只吃到 photoreal / anime
    bits = [
        "solo character face identity reference sheet",
        f"identity token {token}",
        f"MUST depict one {gender_en}",
        f"about {age_i} years old",
        f"ethnicity: {race_en}" if race_en else "",
        f"hairstyle: {hair_en}",
        f"facial features: {face_mark_en}" if face_mark_en else "",
        body_en,
        f"wearing: {wardrobe_en}",
        ward_policy,
        f"appearance details: {appearance_en}" if appearance_en else "",
        "keep same face identity, hairstyle, body scale, and wardrobe across episodes",
        style_en,
        f"{aspect} composition",
        "one person only, distinct unique face identity",
        "do not reuse another character's face, hairstyle, wardrobe, or reference image",
        "no shared face across cast, no identical twin look",
        "do not render Chinese characters or name text in the image",
        framing,
    ]
    suggestion = (note or enriched.get("rework_note") or "").strip()
    # 用户短中文意见 → 译成英文特征；完整英文硬约束提示则原样追加
    if suggestion:
        low = suggestion.lower()
        if "front facing" in low and "closed mouth" in low and len(suggestion) >= 40:
            # 全文提示仍要保住身份块，勿用风格词覆盖
            bits.append(f"user prompt supplement: {suggestion}")
        else:
            note_en = (
                _wardrobe_to_en(suggestion)
                or _face_mark_to_en(suggestion)
                or _zh_traits_to_en(suggestion)
                or suggestion
            )
            note_en = re.sub(r"[\u4e00-\u9fff]+", " ", note_en).strip(" ,;")
            if note_en:
                bits.append(f"user redraw note: {note_en}")
    return ", ".join(str(b) for b in bits if b)


def prepare_character_lock(
    ch: dict,
    novel: dict | None = None,
    *,
    style_label: str = "真人",
    aspect: str = "16:9",
    note: str = "",
    portrait_mode: str | None = None,
) -> dict:
    """Enrich traits from novel, force unique face_id/seed, rebuild ref_prompt."""
    out = enrich_character_traits(ch, novel, note=note)
    mode = portrait_mode or out.get("portrait_mode")
    out["portrait_mode"] = mode or "basic"
    out["ref_prompt"] = ref_prompt_for_character(
        out, style_label=style_label, aspect=aspect, note=note, portrait_mode=mode
    )
    out["seed"] = face_seed_key(out)
    do_not = list(out.get("do_not") or [])
    for rule in (
        "随意改脸",
        "换脸",
        "换发型串人",
        "复用他人参考图",
        "改性别漂移",
        "与其他角色同脸同发型同服装",
    ):
        if rule not in do_not:
            do_not.append(rule)
    out["do_not"] = do_not
    return out


def shot_cast_prompt_suffix(shot: dict, locks: dict) -> str:
    """Append locked character appearance + face_id into image prompt (multi-cast)."""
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
        face_id = ch.get("face_id") or f"face_{ch.get('name') or name}"
        refs = list(ch.get("ref_images") or [])
        ref_hint = f", locked ref {refs[0]}" if refs else ""
        traits = " ".join(
            x
            for x in (
                str(ch.get("gender") or "").strip(),
                str(ch.get("age") or "").strip(),
                str(ch.get("hair") or "").strip(),
            )
            if x
        )
        look = appearance or traits or "consistent identity"
        bits.append(f"{ch.get('name')}[{face_id}]: {look}{ref_hint}"[:200])
    if not bits:
        return ""
    return (
        " | cast look (match locks face_id + ref sheets, keep every listed face distinct): "
        + " / ".join(bits)
    )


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

"""项目级全局导演风格卡（style_bible）—— 所有下游环节的唯一风格出处。

为什么要有这一层
----------------
「对话卡片模式」里用户会先确认一张**全局导演风格卡**。它同时承担两个职责：

1. 给人看的中文创作约束：风格标签、表演指导、镜头语言、美术色彩、声音旁白、红线；
2. 给机器吃的可执行字段：Flux 首帧英文视觉后缀、H3 英文表演/镜头指令、CosyVoice2
   语速/语气指令、BGM/环境音参数、剪辑节奏。

关键红线：**导演名字/具体电影名只允许留在内部 reference_vibe 字段里给人理解，
绝不能进入任何生图/视频/语音 prompt**。本模块的 `sanitize_for_prompt()` 会在
序列化 exec 字段和拼接下游 prompt 时统一擦除明星名/电影名，把参考气质翻译成
可执行的视觉、表演、声音描述。

集级微调（例如第1集更轻快、第4集更克制沉重）只能改 `episode_overrides` 里允许
的键（tone/pace/camera/color/sound），**不得修改全局风格标签、红线与核心执行字段**。
"""

from __future__ import annotations

import copy
import re
from datetime import datetime, timezone
from typing import Any

# 只用于内部理解与反泄漏的名单（明星、导演、具体电影）。
# 这些词绝不允许出现在 Flux/H3/TTS/BGM prompt 里。
_DIRECTOR_TERMS: tuple[str, ...] = (
    "周星驰",
    "贾樟柯",
    "张艺谋",
    "陈凯歌",
    "宁浩",
    "冯小刚",
    "徐峥",
    "沈腾",
    "王宝强",
    "黄渤",
    "葛优",
    "娄烨",
    "王小帅",
    "刁亦男",
    "毕赣",
    "Stephen Chow",
    "Jia Zhangke",
    "Zhang Yimou",
    "Ning Hao",
    "Feng Xiaogang",
    "Wong Kar-wai",
    "王家卫",
    "姜文",
    "周星驰式",
    "贾樟柯式",
    "少林足球",
    "喜剧之王",
    "功夫足球",
    "小武",
    "三峡好人",
    "山河故人",
    "疯狂的石头",
    "我不是药神",
    "大话西游",
    "长江七号",
    "美人鱼",
    "夏洛特烦恼",
    "西虹市首富",
)

_DIRECTOR_RE = re.compile(
    "|".join(re.escape(t) for t in sorted(_DIRECTOR_TERMS, key=len, reverse=True)),
    re.IGNORECASE,
)

# 内部参考气质 → 通用创作描述（擦除导演名后留下的可执行翻译）
_VIBE_TRANSLATIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"周星驰[式样]?|Stephen\s*Chow", re.I), "草根荒诞悲喜剧、小人物自嘲与强撑体面"),
    (re.compile(r"贾樟柯[式样]?|Jia\s*Zhangke", re.I), "年代写实、低饱和生活流"),
    (re.compile(r"张艺谋[式样]?|Zhang\s*Yimou", re.I), "强烈色彩造型、年代质感"),
    (re.compile(r"宁浩[式样]?|Ning\s*Hao", re.I), "多线荒诞喜剧、快速剪辑"),
    (re.compile(r"王家卫[式样]?|Wong\s*Kar-wai", re.I), "都市情绪光影、缓慢旁白"),
)

REQUIRED_RED_LINES: tuple[str, ...] = (
    "不卖惨",
    "不爽文打脸",
    "不抄具体电影桥段/造型/台词",
    "不丑化农村",
    "浅滩不深水",
    "不美化偷瓜",
    "不展示借贷渠道/号码/平台名",
    "不编造收益待遇",
)

STYLE_TAG_OPTIONS: tuple[str, ...] = (
    "草根荒诞悲喜剧",
    "年代写实",
    "温情克制",
    "爽剧快节奏",
    "小人物成长",
    "生活流",
    "冷幽默",
    "怀旧质感",
)

CLARIFICATION_DEFAULTS: dict[str, dict[str, Any]] = {
    "age_split": {
        "label": "年龄段拆分",
        "question": "主角按哪些年龄阶段拆角色卡（各自独立 face_id 与服装）？",
        "options": [
            {"id": "4stages", "label": "童年 / 少年 / 青年 / 成年（4段）"},
            {"id": "3stages", "label": "少年 / 青年 / 成年（3段）"},
            {"id": "2stages", "label": "少年 / 成年（2段）"},
            {"id": "1stage", "label": "只用成年（1段）"},
        ],
        "value": "4stages",
        "recommended": "4stages",
    },
    "episode_sec": {
        "label": "每集时长",
        "question": "每集目标时长？",
        "options": [
            {"id": "180", "label": "3 分钟（180s）"},
            {"id": "240", "label": "4 分钟（240s）"},
            {"id": "300", "label": "5 分钟（300s）"},
            {"id": "360", "label": "6 分钟（360s）"},
        ],
        "value": "300",
        "recommended": "300",
    },
    "aspect": {
        "label": "画幅",
        "question": "画幅与风格？",
        "options": [
            {"id": "16:9", "label": "16:9 横屏 · 年代写实"},
            {"id": "9:16", "label": "9:16 竖屏 · 短剧"},
            {"id": "4:3", "label": "4:3 复古年代"},
        ],
        "value": "16:9",
        "recommended": "16:9",
    },
    "narration_voice": {
        "label": "旁白音色",
        "question": "旁白音色与语气？",
        "options": [
            {"id": "chenmo_adult_narration", "label": "成年陈默 · 克制自嘲第一人称"},
            {"id": "warm_female", "label": "温和女声旁白"},
            {"id": "documentary_male", "label": "纪录片质感男声"},
            {"id": "custom_upload", "label": "上传自定义参考音色"},
        ],
        "value": "chenmo_adult_narration",
        "recommended": "chenmo_adult_narration",
    },
}


def _now() -> str:
    from datetime import timezone as _tz

    return datetime.now(_tz.utc).isoformat(timespec="seconds")


def _as_list(v: Any) -> list[str]:
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    if isinstance(v, str):
        return [x.strip() for x in re.split(r"[,，;；、\n]+", v) if x.strip()]
    return []


def sanitize_for_prompt(text: Any) -> str:
    """擦除导演/明星/具体电影名，把内部参考气质翻成可执行描述。

    这是「不要把导演名字直接写进生图/视频 prompt」的硬闸门：
    - 先按 _VIBE_TRANSLATIONS 把「周星驰式」等替换成中性描述；
    - 再按 _DIRECTOR_RE 兜底删除任何残留名字，避免 casing/空格绕过。
    """
    s = str(text or "")
    if not s:
        return ""
    for pat, repl in _VIBE_TRANSLATIONS:
        s = pat.sub(repl, s)
    s = _DIRECTOR_RE.sub("", s)
    s = re.sub(r"[（(]\s*[)）]", "", s)
    s = re.sub(r"\s{2,}", " ", s)
    s = re.sub(r"[，,]\s*[，,]+", "，", s)
    return s.strip(" ,，;；、")


def contains_director_name(text: Any) -> bool:
    return bool(_DIRECTOR_RE.search(str(text or "")))


def _base_style_bible(*, seed_text: str = "", params: dict | None = None) -> dict[str, Any]:
    """构造未归一的默认卡片（内部用，避免 default↔normalize 递归）。"""
    p = params if isinstance(params, dict) else {}
    seed = str(seed_text or "")
    tags = ["草根荒诞悲喜剧", "年代写实", "温情克制", "爽剧快节奏"]
    if "温情" in seed and "温情克制" not in tags:
        tags.append("温情克制")
    vibe = "周星驰式小人物自嘲/强撑体面；贾樟柯式年代写实"
    narr_voice = str(p.get("narration_voice_id") or "chenmo_adult_narration")
    ep_count = int(p.get("episode_count") or 4) or 4
    ep_sec = int(p.get("episode_sec") or 300) or 300
    aspect = str(p.get("aspect") or "16:9")
    sb: dict[str, Any] = {
        "version": 1,
        "id": "style_global_v1",
        "title": "全局导演风格卡",
        "project_type": "short_drama",
        "confirmed": False,
        "frozen": False,
        "created_at": _now(),
        "updated_at": _now(),
        "confirmed_at": "",
        "style_tags": tags,
        "custom_tags": [],
        # 仅内部理解；不会进入任何 Flux/H3/TTS/BGM prompt
        "reference_vibe": vibe,
        "performance_guide": [
            "嘴硬",
            "装乖",
            "停顿",
            "强撑体面被现实打断",
            "自嘲",
            "反应夸张但不低俗",
        ],
        "camera_language": "中近景/特写反应多、固定机位为主、少推拉、不用长镜头大走位；喜剧靠剪辑停顿和反应切镜",
        "art_color": {
            "summary": "90年代乡村低饱和暖灰/土黄/胶片颗粒；教室冷灰绿；工厂灰蓝荧光；出租屋昏黄/城市冷蓝",
            "rural": "低饱和暖灰、土黄、胶片颗粒",
            "classroom": "冷灰绿、窗外自然光",
            "factory": "灰蓝荧光、工业顶灯",
            "rental_room": "昏黄钨丝灯、旧家具",
            "city": "冷蓝夜色、安静克制",
        },
        "sound_narration": {
            "narration": "成年陈默第一人称克制自嘲旁白；语速偏慢、句间留停顿、不煽情",
            "bgm": "轻怀旧口琴/吉他，低音量铺底，人声说话时自动 ducking",
            "ambient": "环境音补空间：蝉鸣、教室粉笔、工厂机器低频、街道远处车声",
            "duration_sec": ep_sec,
        },
        "red_lines": list(REQUIRED_RED_LINES),
        "exec": {
            # 已翻译、可直接拼进 prompt 的字段；禁止出现导演/电影名
            "flux": (
                "1990s Chinese rural period realism, low-saturation warm gray and ochre palette, "
                "fine film grain, classroom cool gray-green, factory gray-blue fluorescent light, "
                "rented room dim yellow tungsten, city cool blue night, natural practical lighting, "
                "grounded everyday detail, cinematic still"
            ),
            "h3": (
                "subtle deadpan micro-expressions, stubborn jaw, awkward pause, self-deprecating smirk, "
                "restrained body language, reaction shot held a beat, static locked-off framing, "
                "medium close-up and close-up reaction coverage, comic timing through cuts and pauses, "
                "no long take, no large blocking, no exaggerated slapstick"
            ),
            "negative": (
                "no director name, no celebrity likeness, no specific film recreation, no spoof costume, "
                "no misery exploitation, no power fantasy face-slap, no rural caricature, "
                "no text watermark, no UI overlay, no distorted hands"
            ),
            "voice": {
                "narration_voice_id": narr_voice,
                "speed": 0.94,
                "instruct": "克制的第一人称自嘲旁白，语速偏慢，句间留停顿，不煽情",
            },
            "bgm": {
                "style": "light nostalgic harmonica and acoustic guitar",
                "volume": 0.18,
                "ducking_db": -9,
                "ducking": True,
            },
            "ambient": {
                "style": "room tone, cicadas, chalk on blackboard, distant factory hum, far traffic",
                "fill_space": True,
            },
            "edit": {
                "pace": "comedy_timing_cuts",
                "average_shot_sec": 4.0,
                "cut_on_pause": True,
                "reaction_cutaway": True,
            },
        },
        "episode_overrides": {},
        "project_params": {
            "episode_count": ep_count,
            "episode_sec": ep_sec,
            "aspect": aspect,
            "project_type": "short_drama",
            "genre_tag": "年代写实生活流",
        },
    }
    return sb


def default_style_bible(*, seed_text: str = "", params: dict | None = None) -> dict[str, Any]:
    """生成项目默认全局风格卡（已把内部参考气质翻成可执行字段）。"""
    sb = _base_style_bible(seed_text=seed_text, params=params)
    return _normalize_style_bible(sb, base=sb)


def _sanitize_exec(exec_in: dict) -> dict:
    ex = copy.deepcopy(exec_in) if isinstance(exec_in, dict) else {}
    for k in ("flux", "h3", "negative"):
        if k in ex:
            ex[k] = sanitize_for_prompt(ex[k])
    v = ex.get("voice")
    if isinstance(v, dict):
        v = dict(v)
        v["instruct"] = sanitize_for_prompt(v.get("instruct") or "")
        ex["voice"] = v
    b = ex.get("bgm")
    if isinstance(b, dict):
        b = dict(b)
        b["style"] = sanitize_for_prompt(b.get("style") or "")
        ex["bgm"] = b
    a = ex.get("ambient")
    if isinstance(a, dict):
        a = dict(a)
        a["style"] = sanitize_for_prompt(a.get("style") or "")
        ex["ambient"] = a
    return ex


def normalize_style_bible(raw: Any) -> dict[str, Any]:
    """容错归一化；缺省字段用默认卡补齐；exec/中文展示文本统一过反泄漏擦除。"""
    return _normalize_style_bible(raw, base=_base_style_bible())


def _normalize_style_bible(raw: Any, *, base: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict) or not raw:
        return copy.deepcopy(base)
    out = copy.deepcopy(base)
    out.update({k: v for k, v in raw.items() if v is not None})
    out.setdefault("red_lines", list(REQUIRED_RED_LINES))
    out["style_tags"] = _as_list(raw.get("style_tags")) or base["style_tags"]
    out["custom_tags"] = _as_list(raw.get("custom_tags"))
    out["performance_guide"] = _as_list(raw.get("performance_guide")) or base["performance_guide"]
    if isinstance(raw.get("art_color"), dict):
        ac = dict(base["art_color"])
        ac.update(raw["art_color"])
        out["art_color"] = ac
    elif isinstance(raw.get("art_color"), str) and raw["art_color"].strip():
        out["art_color"] = {**base["art_color"], "summary": raw["art_color"].strip()}
    if isinstance(raw.get("sound_narration"), dict):
        sn = dict(base["sound_narration"])
        sn.update(raw["sound_narration"])
        out["sound_narration"] = sn
    elif isinstance(raw.get("sound_narration"), str) and raw["sound_narration"].strip():
        out["sound_narration"] = {**base["sound_narration"], "narration": raw["sound_narration"].strip()}
    red = _as_list(raw.get("red_lines")) or list(REQUIRED_RED_LINES)
    out["red_lines"] = red
    ex = _sanitize_exec(raw.get("exec") if isinstance(raw.get("exec"), dict) else base["exec"])
    # 合并缺省 exec 子项
    bex = base["exec"]
    ex.setdefault("flux", bex["flux"])
    ex.setdefault("h3", bex["h3"])
    ex.setdefault("negative", bex["negative"])
    for sub in ("voice", "bgm", "ambient", "edit"):
        merged = dict(bex.get(sub) or {})
        if isinstance(ex.get(sub), dict):
            merged.update(ex[sub])
        ex[sub] = merged
    out["exec"] = _sanitize_exec(ex)
    # 中文展示字段也不应把导演名带进卡片/剧本 prompt；但 reference_vibe 保留原文给人看
    for k in ("performance_guide",):
        out[k] = [sanitize_for_prompt(x) for x in out.get(k) or [] if sanitize_for_prompt(x)]
    out["camera_language"] = sanitize_for_prompt(out.get("camera_language") or "")
    # red_lines 原样保留（其中「不抄具体电影...」不含名字）
    epov = raw.get("episode_overrides") if isinstance(raw.get("episode_overrides"), dict) else {}
    out["episode_overrides"] = _normalize_overrides(epov)
    out["confirmed"] = bool(raw.get("confirmed"))
    out["frozen"] = bool(raw.get("frozen"))
    out["confirmed_at"] = str(raw.get("confirmed_at") or "")
    out["updated_at"] = str(raw.get("updated_at") or _now())
    return out


_OVERRIDE_ALLOWED_KEYS = ("tone_tweak", "pace_tweak", "camera_tweak", "color_tweak", "sound_tweak")


def _normalize_overrides(raw: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for k, v in (raw or {}).items():
        try:
            ep = str(int(k))
        except Exception:
            continue
        if not isinstance(v, dict):
            continue
        clean = {kk: sanitize_for_prompt(v.get(kk)) for kk in _OVERRIDE_ALLOWED_KEYS if v.get(kk)}
        clean["episode"] = int(ep)
        clean["locked_global"] = True
        out[ep] = clean
    return out


def confirm_style_bible(raw: Any) -> dict[str, Any]:
    """用户确认/调整后冻结，写入 style_bible。"""
    sb = normalize_style_bible(raw)
    # 强制保留红线底线：删掉也会补回，防止误改红线
    red = list(sb.get("red_lines") or [])
    for req in REQUIRED_RED_LINES:
        if req not in red:
            red.append(req)
    sb["red_lines"] = red
    sb["confirmed"] = True
    sb["frozen"] = True
    sb["confirmed_at"] = _now()
    sb["updated_at"] = _now()
    return sb


def derive_episode_style(style_bible: Any, ep: int, tweak: dict | None = None) -> dict[str, Any]:
    """为某一集派生微调卡：只允许改语气/节奏/镜头/色彩/声音，不能改全局风格与红线。"""
    sb = normalize_style_bible(style_bible)
    if not sb.get("confirmed"):
        raise RuntimeError("请先确认并冻结全局风格卡，再派生分集微调。")
    try:
        ep_i = int(ep)
    except Exception:
        raise ValueError("集号无效")
    if ep_i < 1:
        raise ValueError("集号必须大于 0")
    tweak = tweak if isinstance(tweak, dict) else {}
    # 明确拒绝企图改全局风格/红线的字段（不是静默合并，而是报错，避免“看起来改了其实没改”）
    forbidden = {"red_lines", "style_tags", "reference_vibe", "exec", "performance_guide"}
    bad = sorted(k for k in tweak if k in forbidden)
    if bad:
        raise ValueError(f"分集微调不能修改全局风格与红线字段：{', '.join(bad)}")
    cur = dict((sb.get("episode_overrides") or {}).get(str(ep_i)) or {})
    for k in _OVERRIDE_ALLOWED_KEYS:
        if k in tweak:
            cur[k] = sanitize_for_prompt(tweak.get(k) or "")
    if not cur:
        # 兜底默认：第1集更轻快，末集更克制沉重
        if ep_i == 1:
            cur = {"tone_tweak": "更轻快、多一点自嘲笑点", "pace_tweak": "开场节奏略快"}
        elif ep_i == 4:
            cur = {"tone_tweak": "更克制、沉重但不说教", "pace_tweak": "停顿更长、留白更多"}
    cur = {k: sanitize_for_prompt(v) for k, v in cur.items() if k in _OVERRIDE_ALLOWED_KEYS and v}
    cur["episode"] = ep_i
    cur["locked_global"] = True
    sb.setdefault("episode_overrides", {})[str(ep_i)] = cur
    sb["updated_at"] = _now()
    return {"style_bible": normalize_style_bible(sb), "episode_style": effective_episode_style(sb, ep_i)}


def effective_episode_style(style_bible: Any, ep: int | None = None) -> dict[str, Any]:
    """返回某一集实际生效的风格视图（全局 exec 不变，tweaks 仅作附加修饰）。"""
    sb = normalize_style_bible(style_bible)
    ov = {}
    if ep is not None:
        ov = dict((sb.get("episode_overrides") or {}).get(str(int(ep))) or {})
    return {
        "global": sb,
        "episode": int(ep) if ep else None,
        "override": ov,
        "style_tags": list(sb.get("style_tags") or []),
        "red_lines": list(sb.get("red_lines") or []),
        "exec": copy.deepcopy(sb.get("exec") or {}),
    }


def _tag_ep(tweak: dict, key: str, ep: int | None, default: str = "") -> str:
    v = str((tweak or {}).get(key) or "").strip()
    if v:
        return v
    base = default
    if ep == 1:
        base = base or "lighter"
    elif ep == 4:
        base = base or "restrained"
    return base


def style_prompt_block(style_bible: Any, ep: int | None = None) -> str:
    """给逐场剧本/分镜导演 LLM 的项目级风格约束（不含导演名）。"""
    sb = normalize_style_bible(style_bible)
    ex = sb.get("exec") or {}
    tweak = {}
    if ep is not None:
        tweak = dict((sb.get("episode_overrides") or {}).get(str(int(ep))) or {})
    lines = [
        "【全局导演风格卡 · 项目级 style_bible（必须继承；不得改写全局风格与红线）】",
        "风格标签：" + "、".join(sb.get("style_tags") or []),
        "表演指导：" + "；".join(sb.get("performance_guide") or []),
        "镜头语言：" + sanitize_for_prompt(sb.get("camera_language") or ""),
        "美术色彩：" + sanitize_for_prompt((sb.get("art_color") or {}).get("summary") or ""),
        "声音旁白：" + sanitize_for_prompt((sb.get("sound_narration") or {}).get("narration") or ""),
        "BGM/环境：" + sanitize_for_prompt((sb.get("sound_narration") or {}).get("bgm") or ""),
        "红线：" + "；".join(sb.get("red_lines") or []),
        "可执行镜头/表演：" + sanitize_for_prompt(ex.get("h3") or ""),
        "可执行视觉：" + sanitize_for_prompt(ex.get("flux") or ""),
    ]
    if ep is not None and tweak:
        lines.append(
            f"第{ep}集微调（仅语气/节奏/镜头/色彩/声音，红线与全局风格不可变）："
            + "；".join(f"{k}: {v}" for k, v in tweak.items() if k not in {"episode", "locked_global"})
        )
    return "\n".join(lines)


def style_flux_bits(style_bible: Any, ep: int | None = None) -> str:
    sb = normalize_style_bible(style_bible)
    ex = sb.get("exec") or {}
    bits = [sanitize_for_prompt(ex.get("flux") or "")]
    ov = (sb.get("episode_overrides") or {}).get(str(ep)) if ep else None
    if isinstance(ov, dict) and ov.get("color_tweak"):
        bits.append(sanitize_for_prompt(ov["color_tweak"]))
    bits.append(sanitize_for_prompt((sb.get("art_color") or {}).get("summary") or "")[:120])
    out = ", ".join(b for b in bits if b)
    return sanitize_for_prompt(out)


def style_h3_bits(style_bible: Any, ep: int | None = None) -> str:
    sb = normalize_style_bible(style_bible)
    ex = sb.get("exec") or {}
    bits = [sanitize_for_prompt(ex.get("h3") or "")]
    ov = (sb.get("episode_overrides") or {}).get(str(ep)) if ep else None
    if isinstance(ov, dict):
        if ov.get("camera_tweak"):
            bits.append(sanitize_for_prompt(ov["camera_tweak"]))
        if ov.get("tone_tweak"):
            bits.append(f"emotion nuance: {sanitize_for_prompt(ov['tone_tweak'])}")
    return sanitize_for_prompt(", ".join(b for b in bits if b))


def style_negative_bits(style_bible: Any, ep: int | None = None) -> str:
    sb = normalize_style_bible(style_bible)
    ex = sb.get("exec") or {}
    neg = sanitize_for_prompt(ex.get("negative") or "")
    reds = "；".join(sb.get("red_lines") or [])
    return sanitize_for_prompt(f"{neg}, avoid violating: {reds}")


def style_voice_params(style_bible: Any, ep: int | None = None, voice_id: str = "") -> dict[str, Any]:
    sb = normalize_style_bible(style_bible)
    v = dict((sb.get("exec") or {}).get("voice") or {})
    ov = (sb.get("episode_overrides") or {}).get(str(ep)) if ep else None
    speed = float(v.get("speed") or 0.94)
    if isinstance(ov, dict) and "pace_tweak" in (ov or {}) and "慢" in str(ov.get("pace_tweak")):
        speed = max(0.80, speed - 0.03)
    elif isinstance(ov, dict) and "轻快" in str(ov.get("tone_tweak") or ""):
        speed = min(1.10, speed + 0.03)
    return {
        "voice_id": str(voice_id or v.get("narration_voice_id") or ""),
        "narration_voice_id": str(v.get("narration_voice_id") or ""),
        "speed": round(speed, 3),
        "instruct": sanitize_for_prompt(v.get("instruct") or ""),
    }


def style_bgm_params(style_bible: Any, ep: int | None = None) -> dict[str, Any]:
    sb = normalize_style_bible(style_bible)
    b = dict((sb.get("exec") or {}).get("bgm") or {})
    a = dict((sb.get("exec") or {}).get("ambient") or {})
    ov = (sb.get("episode_overrides") or {}).get(str(ep)) if ep else None
    vol = float(b.get("volume") or 0.18)
    if isinstance(ov, dict) and "克制" in str(ov.get("tone_tweak") or ""):
        vol = round(max(0.08, vol - 0.03), 3)
    return {
        "style": sanitize_for_prompt(b.get("style") or ""),
        "volume": vol,
        "ducking": bool(b.get("ducking", True)),
        "ducking_db": float(b.get("ducking_db") or -9),
        "ambient_style": sanitize_for_prompt(a.get("style") or ""),
        "fill_space": bool(a.get("fill_space", True)),
    }


def style_edit_params(style_bible: Any, ep: int | None = None) -> dict[str, Any]:
    sb = normalize_style_bible(style_bible)
    e = dict((sb.get("exec") or {}).get("edit") or {})
    ov = (sb.get("episode_overrides") or {}).get(str(ep)) if ep else None
    pace = str(e.get("pace") or "comedy_timing_cuts")
    if isinstance(ov, dict) and (ov.get("pace_tweak") or ""):
        pace = f"{pace}; tweak: {sanitize_for_prompt(ov.get('pace_tweak'))}"
    return {
        "pace": pace,
        "average_shot_sec": float(e.get("average_shot_sec") or 4.0),
        "cut_on_pause": bool(e.get("cut_on_pause", True)),
        "reaction_cutaway": bool(e.get("reaction_cutaway", True)),
    }


def strip_director_from_obj(obj: Any) -> Any:
    """递归擦除任意 dict/list 里的导演/电影名（用于兜底）。"""
    if isinstance(obj, str):
        return sanitize_for_prompt(obj)
    if isinstance(obj, list):
        return [strip_director_from_obj(x) for x in obj]
    if isinstance(obj, dict):
        return {k: strip_director_from_obj(v) for k, v in obj.items()}
    return obj


def style_from_project(proj: dict | None, novel: dict | None = None) -> dict[str, Any]:
    """从 project/novel 里取全局风格卡（兼容 proj.card_mode.style_bible / proj.style_bible）。"""
    p = proj if isinstance(proj, dict) else {}
    n = novel if isinstance(novel, dict) else {}
    raw = None
    cm = p.get("card_mode")
    if isinstance(cm, dict) and isinstance(cm.get("style_bible"), dict):
        raw = cm["style_bible"]
    if raw is None and isinstance(p.get("style_bible"), dict):
        raw = p["style_bible"]
    if raw is None:
        sd = n.get("short_drama") if isinstance(n.get("short_drama"), dict) else {}
        if isinstance(sd.get("style_bible"), dict):
            raw = sd["style_bible"]
    if raw is None:
        return {}
    return normalize_style_bible(raw)

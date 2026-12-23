"""Voice Bible：角色声线自动分配与项目级锁定。

流程：
  1. 读取全局 Voice Library（assets/voice_library/index.json，含原型、参考音、后处理预设、QC 目标）。
  2. 角色字段抽取：优先本地 Qwen 抽 role_type / age_range / gender / personality / era / region /
     dialect / is_narrator；模型不可用时用确定性规则兜底（不阻断流水线）。
  3. 自动匹配最合适的声线原型，写入项目 voice_bible 与 locks.voice_map / voice_id_map /
     locks.characters，并把参考音/参数登记到素材库 voices。
  4. 跨集稳定：已锁定的 voice_id 不被重新分配；项目内可覆盖（overrides），换脸/换音色仍走人工确认。
  5. 硬约束：陈默童年/少年/青年/成年四个独立 voice_id；旁白独立预设；奶奶/爷爷必须老年预设。

引擎开关（项目级）：
  voice_bible["engine"] = cosyvoice2 | indextts2 | gpt_sovits | f5_tts | chattts
  当前环境只有 cosyvoice2 可用，其余引擎会保留配置并在合成时安全回退 cosyvoice2（并记录在 meta 里）。
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
LIBRARY_DIR = ROOT / "assets" / "voice_library"
LIBRARY_INDEX = LIBRARY_DIR / "index.json"

SUPPORTED_ENGINES: tuple[str, ...] = ("cosyvoice2", "indextts2", "gpt_sovits", "f5_tts", "chattts")
ENGINE_LABELS: dict[str, str] = {
    "cosyvoice2": "CosyVoice2-0.5B",
    "indextts2": "IndexTTS2",
    "gpt_sovits": "GPT-SoVITS",
    "f5_tts": "F5-TTS",
    "chattts": "ChatTTS",
}

# 陈默多阶段固定映射：四个阶段必须使用四个独立 voice_id（绝不复用同一原型）
CHENMO_STAGE_MAP: dict[str, str] = {
    "童年陈默": "vl_child_boy_8_10_naughty",
    "少年陈默": "vl_teen_boy_15_17_rebel",
    "青年陈默": "vl_youth_male_20_direct",
    "成年陈默": "vl_adult_male_30_weary",
}
NARRATOR_MALE_ID = "vl_narrator_adult_male_memory"
NARRATOR_FEMALE_ID = "vl_narrator_female_adult_warm"
GRANDMA_ID = "vl_elder_female_65_70_rural"
GRANDPA_ID = "vl_elder_male_68_75_rural"

_LIB_CACHE: dict[str, Any] | None = None


def load_voice_library(path: str | Path | None = None, *, force: bool = False) -> dict[str, Any]:
    global _LIB_CACHE
    p = Path(path) if path else LIBRARY_INDEX
    if _LIB_CACHE is not None and not force and path is None:
        return _LIB_CACHE
    if not p.is_file():
        data = {"version": "", "prototypes": [], "default_engine": "cosyvoice2"}
    else:
        data = json.loads(p.read_text(encoding="utf-8"))
    data.setdefault("prototypes", [])
    if path is None:
        _LIB_CACHE = data
    return data


def prototypes_by_id(path: str | Path | None = None) -> dict[str, dict[str, Any]]:
    lib = load_voice_library(path)
    return {str(p.get("voice_id")): p for p in lib.get("prototypes") or [] if p.get("voice_id")}


def get_prototype(voice_id: str, *, path: str | Path | None = None) -> dict[str, Any] | None:
    if not voice_id:
        return None
    m = prototypes_by_id(path)
    if voice_id in m:
        return m[voice_id]
    # 候选 backup 里也找一下
    for p in m.values():
        if voice_id in (p.get("backup_voice_ids") or []):
            return p
    return None


def resolve_ref_audio(voice_id: str) -> Path | None:
    proto = get_prototype(voice_id)
    if not proto:
        # 允许直接传相对路径
        p = ROOT / str(voice_id)
        return p if p.is_file() else None
    ref = str(proto.get("ref_audio") or "")
    if not ref:
        return None
    p = Path(ref)
    if not p.is_absolute():
        p = ROOT / p
    return p if p.is_file() else None


def normalize_engine(engine: str | None) -> str:
    e = str(engine or "").strip().lower().replace("-", "_")
    alias = {
        "cosyvoice": "cosyvoice2",
        "cosyvoice2": "cosyvoice2",
        "indextts": "indextts2",
        "indextts2": "indextts2",
        "gptsovits": "gpt_sovits",
        "gpt_sovits": "gpt_sovits",
        "f5": "f5_tts",
        "f5_tts": "f5_tts",
        "f5tts": "f5_tts",
        "chattts": "chattts",
    }
    return alias.get(e, "cosyvoice2")


def set_project_engine(proj: dict[str, Any], engine: str) -> dict[str, Any]:
    eng = normalize_engine(engine)
    vb = proj.setdefault("voice_bible", default_voice_bible())
    vb["engine"] = eng
    if isinstance(proj.get("locks"), dict):
        proj["locks"].setdefault("voice_bible", vb)
    return {"engine": eng, "label": ENGINE_LABELS.get(eng, eng)}


def engine_runtime_status(engine: str) -> dict[str, Any]:
    """探测各 TTS 引擎是否安装（只有 cosyvoice2 当前内置）。"""
    eng = normalize_engine(engine)
    ok = False
    note = ""
    if eng == "cosyvoice2":
        try:
            from app.video.cosyvoice_tts import cosyvoice_available

            ok = bool(cosyvoice_available())
        except Exception:
            ok = False
    elif eng == "indextts2":
        try:
            from app.video.indextts_tts import indextts_status

            st = indextts_status()
            ok = bool(st.get("available")) and bool(st.get("server_alive"))
            if st.get("available") and not st.get("server_alive"):
                note = f"模型已就绪，但常驻服务未启动：{st.get('server')}（运行 scripts/indextts_server.py）"
        except Exception as exc:
            note = f"IndexTTS2 探测失败：{type(exc).__name__}: {exc}"[:200]
    return {
        "engine": eng,
        "label": ENGINE_LABELS.get(eng, eng),
        "available": ok,
        "fallback_engine": "cosyvoice2",
        "note": note or ("" if ok else "该引擎未在本机安装/配置，合成时会记录并通过备用引擎或 CosyVoice2 回退。"),
    }


def default_voice_bible() -> dict[str, Any]:
    return {
        "version": 1,
        "library_version": str(load_voice_library().get("version") or ""),
        "engine": normalize_engine(
            os.environ.get("AI_VIDEO_TTS_ENGINE")
            or load_voice_library().get("default_engine")
            or "cosyvoice2"
        ),
        "engine_supported": list(SUPPORTED_ENGINES),
        "narrator_voice_id": NARRATOR_MALE_ID,
        "narrator": {},
        "characters": {},
        "overrides": {},
        "mix": {
            "target_lufs": -16.0,
            "dialogue_lufs": -18.0,
            "ambient_db": -30.0,
            "bgm_db": -25.0,
            "ducking": True,
            "ducking_threshold": 0.02,
            "ducking_ratio": 4.5,
        },
        "locked": False,
        "updated_at": "",
    }


# ───────────────────────── 角色字段抽取 ─────────────────────────

_CN_NUM = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _age_numbers(text: str) -> list[int]:
    s = str(text or "")
    nums = [int(x) for x in re.findall(r"\d{1,3}", s)]
    return nums


def _infer_role_type(name: str, age_range: str, role_hint: str = "") -> str:
    nm = str(name or "")
    hint = str(role_hint or "").lower()
    if any(k in nm for k in ("童年", "幼年", "儿时", "小时候")):
        return "child"
    if any(k in nm for k in ("少年", "初中", "高中生")):
        return "teen"
    if any(k in nm for k in ("青年", "刚工作")):
        return "youth"
    if any(k in nm for k in ("老年", "晚年")):
        return "elder"
    if any(k in nm for k in ("成年", "中年")):
        return "adult"
    if any(k in hint for k in ("child", "kid", "boy", "girl", "儿童", "小孩", "男童", "女童")):
        return "child"
    if "teen" in hint or "少年" in hint:
        return "teen"
    if "youth" in hint:
        return "youth"
    if "elder" in hint or "老年" in hint or "老人" in hint:
        return "elder"
    if "adult" in hint:
        return "adult"
    if any(k in nm for k in ("奶奶", "爷爷", "外婆", "外公", "姥姥", "姥爷", "老太", "老汉", "老头")):
        return "elder"
    if any(k in nm for k in ("奶", "娃", "宝", "崽")) and len(nm) <= 3:
        return "child"
    nums = _age_numbers(age_range)
    if nums:
        age = sum(nums[:2]) / len(nums[:2])
        if age <= 12:
            return "child"
        if age <= 17:
            return "teen"
        if age <= 24:
            return "youth"
        if age <= 55:
            return "adult"
        return "elder"
    return "adult"


def _infer_gender(name: str, blob: str) -> str:
    nm = str(name or "")
    s = f"{nm} {blob}"
    if re.search(r"(奶奶|外婆|姥姥|婆婆|阿姨|大婶|婶|妈|姐|妹|女|姑娘|少女|女孩|妻子|老婆|嫂)", s):
        return "female"
    if re.search(r"(爷爷|外公|姥爷|叔叔|伯伯|大爷|老汉|老头|爸|哥|弟|男|少年|男孩|丈夫|老公|兄)", s):
        return "male"
    if nm in {"二胖", "小磊", "小虎", "大壮", "铁蛋", "狗剩"}:
        return "male"
    return "male"


def heuristic_voice_fields(character: dict[str, Any]) -> dict[str, Any]:
    ch = dict(character or {})
    name = str(ch.get("name") or ch.get("character") or "角色").strip()
    blob = " ".join(
        str(ch.get(k) or "")
        for k in ("appearance", "description_en", "role", "voice_hint", "identity", "gender", "age_stage", "outfit", "era")
    )
    age_range = str(ch.get("age_range") or ch.get("age") or "").strip()
    role_type = _infer_role_type(name, age_range, str(ch.get("role_type") or ch.get("role") or ""))
    gender = str(ch.get("gender") or "").strip().lower()
    if gender in {"男", "男性", "male", "m", "boy", "man"}:
        gender = "male"
    elif gender in {"女", "女性", "female", "f", "girl", "woman"}:
        gender = "female"
    else:
        gender = _infer_gender(name, blob)
    is_narrator = bool(ch.get("is_narrator")) or name in {"旁白", "narrator", "画外音", "成年陈默旁白"}
    if any(k in name for k in ("旁白",)):
        is_narrator = True
    personality_raw = ch.get("personality")
    if isinstance(personality_raw, list):
        personality = [str(x).strip() for x in personality_raw if str(x).strip()]
    else:
        personality = []
    voice_hint = str(ch.get("voice_hint") or "")
    for tok in re.split(r"[、，,。；;/\s]+", voice_hint):
        tok = tok.strip("（）() ")
        if tok and 1 < len(tok) <= 8 and tok not in personality:
            personality.append(tok)
    if not personality:
        for kw in ("低沉", "温和", "严厉", "调皮", "机灵", "沙哑", "爽朗", "少言", "克制", "淘气", "倔强", "嘴硬", "直接", "疲惫", "自嘲"):
            if kw in blob:
                personality.append(kw)
    era = str(ch.get("era") or "").strip()
    if not era:
        m = re.search(r"(19\d{2}|20\d{2})", blob)
        era = f"{m.group(1)}s" if m else "1990s"
    region = str(ch.get("region") or "").strip()
    if not region:
        if any(k in blob for k in ("农村", "村", "田", "乡", "院子", "河")):
            region = "中国农村"
        else:
            region = "中国"
    dialect = str(ch.get("dialect") or "").strip()
    if not dialect:
        if "东北" in blob or "辽宁" in blob:
            dialect = "东北口音"
        elif "陕西" in blob or "陕北" in blob:
            dialect = "西北口音"
        elif region == "中国农村":
            dialect = "北方农村口吻"
        else:
            dialect = "普通话"
    if role_type == "elder" and gender == "female" and age_range in ("", None):
        age_range = "65-70岁"
    if role_type == "elder" and gender == "male" and age_range in ("", None):
        age_range = "68-75岁"
    if role_type == "child" and not age_range:
        age_range = "8-10岁"
    return {
        "name": name,
        "role_type": role_type,
        "age_range": age_range,
        "gender": gender,
        "personality": personality[:8],
        "era": era,
        "region": region,
        "dialect": dialect,
        "is_narrator": is_narrator,
    }


def _qwen_extract(characters: list[dict[str, Any]], llm: Any = None) -> dict[str, dict[str, Any]]:
    """用本地 Qwen 抽角色声线字段；只返回成功解析的条目，失败抛异常由调用方兜底。"""
    if llm is None:
        try:
            from app.llm import LocalLLM

            llm = LocalLLM(
                model=os.environ.get("AI_VIDEO_MODEL", "Qwen3-32B-Q4_K_M"),
                timeout=float(os.environ.get("AI_VIDEO_VOICE_LLM_TIMEOUT", "70")),
            )
        except Exception:
            llm = None
    if llm is None:
        return {}
    compact = []
    for c in characters:
        if not isinstance(c, dict):
            continue
        compact.append({
            k: c.get(k)
            for k in ("name", "role", "gender", "age_stage", "age_range", "role_type", "voice_hint", "appearance", "era")
            if c.get(k) not in (None, "", [])
        })
    system = (
        "你是短剧的选角/声线导演。根据角色卡抽取每个角色的配音字段，只输出一个 JSON 对象。"
        "字段：role_type(child/teen/youth/adult/elder)、age_range(真实年龄区间，如 8-10岁/15-17岁/65-70岁)、"
        "gender(male/female)、personality(3-5个性格/声音气质词数组)、era(年代)、region(地域)、"
        "dialect(口音/方言，没有就写普通话)、is_narrator(布尔)。"
        "必须逐个角色给出，不得遗漏，不得合并多阶段角色；陈默各阶段按名字里的童年/少年/青年/成年分别判断。"
    )
    data = llm.chat_json(
        [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps({"characters": compact}, ensure_ascii=False)},
        ],
        temperature=0.2,
        max_tokens=2200,
    )
    out: dict[str, dict[str, Any]] = {}
    rows = data.get("characters") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        nm = str(r.get("name") or "").strip()
        if not nm:
            continue
        out[nm] = r
    return out


def extract_character_fields(
    characters: list[dict[str, Any]],
    *,
    llm: Any = None,
    use_llm: bool = True,
) -> list[dict[str, Any]]:
    llm_map: dict[str, dict[str, Any]] = {}
    if use_llm and characters:
        try:
            llm_map = _qwen_extract(characters, llm=llm)
        except Exception:
            llm_map = {}
    out: list[dict[str, Any]] = []
    for c in characters:
        if not isinstance(c, dict):
            continue
        nm = str(c.get("name") or "").strip()
        if not nm:
            continue
        h = heuristic_voice_fields(c)
        q = llm_map.get(nm) or {}
        merged = dict(h)
        if q:
            # Qwen 提供字段，但保留硬约束：阶段角色的 role_type 以名字/年龄规则为准
            for k in ("age_range", "gender", "era", "region", "dialect", "is_narrator"):
                if q.get(k) not in (None, "", []):
                    merged[k] = q.get(k)
            if q.get("personality"):
                pv = q.get("personality")
                merged["personality"] = [str(x).strip() for x in pv] if isinstance(pv, list) else [str(pv)]
            if q.get("role_type") in {"child", "teen", "youth", "adult", "elder"} and nm not in CHENMO_STAGE_MAP:
                merged["role_type"] = q["role_type"]
        g2 = str(merged.get("gender") or "").strip().lower()
        if g2 in {"男", "男性", "male", "m", "boy", "man"}:
            merged["gender"] = "male"
        elif g2 in {"女", "女性", "female", "f", "girl", "woman"}:
            merged["gender"] = "female"
        # 强制硬约束
        if nm in CHENMO_STAGE_MAP:
            merged["role_type"] = {
                "童年陈默": "child", "少年陈默": "teen", "青年陈默": "youth", "成年陈默": "adult",
            }[nm]
            merged["gender"] = "male"
            merged["is_narrator"] = False
        if any(k in nm for k in ("奶奶", "外婆", "姥姥")):
            merged["role_type"] = "elder"
            merged["gender"] = "female"
        if any(k in nm for k in ("爷爷", "外公", "姥爷")):
            merged["role_type"] = "elder"
            merged["gender"] = "male"
        if "旁白" in nm:
            merged["is_narrator"] = True
        merged["name"] = nm
        merged["_field_source"] = "qwen" if q else "heuristic"
        out.append(merged)
    return out


# ───────────────────────── 原型匹配 ─────────────────────────

def _score_prototype(fields: dict[str, Any], proto: dict[str, Any]) -> float:
    score = 0.0
    role = fields.get("role_type")
    gender = fields.get("gender")
    if proto.get("is_narrator") != bool(fields.get("is_narrator")):
        score -= 5.0 if not fields.get("is_narrator") else 0.0
    if proto.get("gender") == gender:
        score += 6.0
    else:
        score -= 8.0
    if proto.get("role_type") == role:
        score += 7.0
    elif role == "adult" and proto.get("role_type") == "adult":
        score += 4.0
    elif role == "youth" and proto.get("role_type") in {"youth", "adult"}:
        score += 1.5
    elif role == "elder" and proto.get("role_type") == "adult":
        score -= 1.0
    # 年龄重叠
    try:
        nums = _age_numbers(str(fields.get("age_range") or ""))
        if nums and proto.get("age_min") is not None and proto.get("age_max") is not None:
            lo = min(nums)
            hi = max(nums)
            if not (hi < float(proto["age_min"]) - 4 or lo > float(proto["age_max"]) + 4):
                score += 3.0
    except Exception:
        pass
    # 性格/气质关键词
    ptext = " ".join(str(x) for x in (fields.get("personality") or [])) + " " + str(fields.get("dialect") or "")
    for kw in proto.get("personality") or []:
        if kw and kw in ptext:
            score += 1.4
    blob = " ".join(str(fields.get(k) or "") for k in ("era", "region", "dialect"))
    if proto.get("region") and any(tok in blob for tok in re.split(r"[、，,\s]+", str(proto.get("region")) if proto.get("region") else []) if tok):
        score += 1.0
    if proto.get("era") and str(proto.get("era"))[:4] in blob:
        score += 0.5
    # 角色身份词匹配（老师/组长/老板/摊主/旧友/同学/大叔/大婶…）优先选对应原型
    nm = str(fields.get("name") or "")
    proto_txt = str(proto.get("name") or "") + " " + " ".join(str(x) for x in (proto.get("personality") or []))
    for tok in ("老师", "组长", "老板", "摊主", "旧友", "同学", "同桌", "工友", "同事", "大叔", "大婶", "二胖", "小磊", "看地", "合作", "大婶"):
        if tok in nm and tok in proto_txt:
            score += 4.0
    return score


def match_prototype(
    fields: dict[str, Any],
    *,
    used: set[str] | None = None,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    protos = prototypes_by_id()
    used = used or set()
    name = str(fields.get("name") or "")
    # 项目内显式覆盖
    ov = (overrides or {}).get(name) or {}
    if ov.get("voice_id") and ov["voice_id"] in protos:
        return protos[ov["voice_id"]]
    # 1) 固定硬规则
    fixed = None
    if "旁白" in name or fields.get("is_narrator"):
        fixed = NARRATOR_FEMALE_ID if fields.get("gender") == "female" else NARRATOR_MALE_ID
    elif name in CHENMO_STAGE_MAP:
        fixed = CHENMO_STAGE_MAP[name]
    elif any(k in name for k in ("奶奶", "外婆", "姥姥", "婆婆", "老太")):
        fixed = GRANDMA_ID
    elif any(k in name for k in ("爷爷", "外公", "姥爷", "老汉", "老头")):
        fixed = GRANDPA_ID
    if fixed and fixed in protos:
        return protos[fixed]
    # 2) 评分匹配，避开已用 voice_id；绝不把旁白预设或异性声线分给普通角色
    is_narr = bool(fields.get("is_narrator"))
    cands = [p for p in protos.values() if bool(p.get("is_narrator")) == is_narr]
    gender = str(fields.get("gender") or "")
    same = [p for p in cands if not gender or p.get("gender") == gender]
    pool = same or cands or list(protos.values())
    ranked = sorted(
        pool,
        key=lambda p: (_score_prototype(fields, p), -int(p.get("age_min") or 0), -int(p.get("age_max") or 0)),
        reverse=True,
    )
    for p in ranked:
        vid = str(p.get("voice_id"))
        if vid not in used:
            return p
    # 3) 同性别原型全部占用：允许复用同性别最高分（绝不跨性别/串旁白）
    return ranked[0]


def voice_entry_from_proto(proto: dict[str, Any], fields: dict[str, Any], overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "name": fields.get("name") or "",
        "voice_id": proto.get("voice_id"),
        "library_voice_id": proto.get("voice_id"),
        "name_label": proto.get("name") or "",
        "role_type": fields.get("role_type") or proto.get("role_type") or "",
        "age_range": fields.get("age_range") or proto.get("age_range") or "",
        "gender": fields.get("gender") or proto.get("gender") or "",
        "personality": list(fields.get("personality") or proto.get("personality") or []),
        "era": fields.get("era") or proto.get("era") or "",
        "region": fields.get("region") or proto.get("region") or "",
        "dialect": fields.get("dialect") or proto.get("dialect") or "",
        "is_narrator": bool(fields.get("is_narrator")) and bool(proto.get("is_narrator")),
        "ref_audio": proto.get("ref_audio") or "",
        "ref_text": proto.get("ref_text") or "",
        "engine": "cosyvoice2",
        "emotion": "neutral",
        "emotion_style": dict(proto.get("emotion_style") or {}),
        "instruct": proto.get("instruct") or "",
        "rate": proto.get("rate"),
        "pitch": proto.get("pitch"),
        "formant": proto.get("formant"),
        "pause_ms": proto.get("pause_ms"),
        "breath": proto.get("breath"),
        "eq": proto.get("eq") or [],
        "compression": proto.get("compression") or {},
        "reverb": proto.get("reverb") or {"type": "none", "mix": 0.0},
        "proximity": proto.get("proximity"),
        "tremor": proto.get("tremor"),
        "backup_voice_ids": list(proto.get("backup_voice_ids") or []),
        "qc_targets": proto.get("qc_targets") or {},
        "locked": True,
    }
    for k, v in (overrides or {}).items():
        if k in {"name", "locked"}:
            continue
        if v is not None:
            entry[k] = v
    return entry


def _character_cards(locks: dict[str, Any]) -> list[dict[str, Any]]:
    chars = []
    for c in locks.get("characters") or []:
        if isinstance(c, dict) and c.get("name"):
            chars.append(c)
    return chars


def build_voice_bible_from_locks(
    locks: dict[str, Any],
    *,
    overrides: dict[str, Any] | None = None,
    narrator_names: list[str] | None = None,
    use_llm: bool = False,
    llm: Any = None,
    engine: str | None = None,
) -> dict[str, Any]:
    """纯函数：从 locks.characters 构建 Voice Bible（不写盘）。"""
    vb = default_voice_bible()
    if engine:
        vb["engine"] = normalize_engine(engine)
    ov = dict(overrides or {})
    vb["overrides"] = ov
    cards = _character_cards(locks)
    fields_list = extract_character_fields(cards, llm=llm, use_llm=use_llm)
    vb["fields_source"] = "qwen" if any(f.get("_field_source") == "qwen" for f in fields_list) else "heuristic"
    used: set[str] = set()
    characters: dict[str, dict[str, Any]] = {}
    # 先固定旁白（避免占用角色原型）
    narrator_gender = "male"
    for f in fields_list:
        if f.get("is_narrator"):
            narrator_gender = f.get("gender") or "male"
            break
    narrator_proto = prototypes_by_id().get(NARRATOR_FEMALE_ID if narrator_gender == "female" else NARRATOR_MALE_ID)
    if not narrator_proto:
        narrator_proto = prototypes_by_id().get(NARRATOR_MALE_ID) or next(iter(prototypes_by_id().values()), {})
    narrator_fields = {
        "name": "旁白",
        "role_type": "adult",
        "age_range": "30岁左右",
        "gender": narrator_gender,
        "personality": ["回忆", "克制", "低沉", "第一人称"],
        "era": "当代回忆90s",
        "region": "中国",
        "dialect": "普通话",
        "is_narrator": True,
    }
    narrator_entry = voice_entry_from_proto(narrator_proto, narrator_fields, ov.get("旁白"))
    vb["narrator"] = narrator_entry
    vb["narrator_voice_id"] = narrator_entry["voice_id"]
    vb["characters"]["旁白"] = {**narrator_entry, "name": "旁白"}
    used.add(str(narrator_entry["voice_id"]))

    # 固定角色优先分配，保证陈默四阶段和爷奶拿到独立原型
    priority = [f for f in fields_list if f.get("name") in CHENMO_STAGE_MAP or any(k in str(f.get("name")) for k in ("奶奶", "爷爷", "外婆", "外公", "姥姥", "姥爷"))]
    others = [f for f in fields_list if f not in priority]
    for f in priority + others:
        nm = str(f.get("name") or "")
        is_narr = bool(f.get("is_narrator"))
        proto = match_prototype(f, used=used, overrides=ov)
        if is_narr:
            # 角色表里标了旁白：指向独立旁白预设，不占新原型
            entry = {**narrator_entry, "name": nm, "role_type": f.get("role_type") or narrator_entry.get("role_type")}
        else:
            entry = voice_entry_from_proto(proto, f, ov.get(nm))
            if entry["voice_id"] != narrator_entry["voice_id"]:
                used.add(str(entry["voice_id"]))
            chars = vb["characters"]
            # 同 voice_id 冲突检测：避免非固定角色与已用声线重复
            if not is_narr:
                chars[nm] = entry
            continue
        vb["characters"][nm] = entry
    # 兜底：若项目角色表为空，仍保留旁白条目
    vb["locked"] = True
    vb["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    return vb


def _apply_voice_bible_to_project(proj: dict[str, Any], novel: dict[str, Any] | None = None) -> dict[str, Any]:
    locks = proj.setdefault("locks", {})
    vb = proj.get("voice_bible") or {}
    if not vb:
        return vb
    characters = vb.get("characters") or {}
    narrator = vb.get("narrator") or {}
    narrator_id = narrator.get("voice_id") or vb.get("narrator_voice_id") or ""
    voice_map = locks.setdefault("voice_map", {})
    voice_id_map = locks.setdefault("voice_id_map", {})
    if narrator_id:
        voice_map["旁白"] = narrator_id
        voice_id_map["旁白"] = narrator_id
        locks["narrator_voice"] = narrator_id
        locks["narration_voice_id"] = narrator_id
        proj["narration_voice_id"] = narrator_id
        proj["narrator_voice_id"] = narrator_id
    for ch in locks.get("characters") or []:
        if not isinstance(ch, dict):
            continue
        nm = str(ch.get("name") or "")
        entry = characters.get(nm)
        if not entry:
            continue
        vid = entry.get("voice_id") or ""
        if vid:
            ch["voice_id"] = vid
            ch["tts_voice"] = vid
            ch["voice_ref_audio"] = entry.get("ref_audio") or ""
            ch["voice_preset"] = entry
            voice_map[nm] = vid
            voice_id_map[nm] = vid
    locks["voice_bible"] = vb
    # 素材库 voices 同步
    lib = proj.setdefault("asset_library", {})
    if isinstance(lib, dict):
        rows = []
        for nm, e in characters.items():
            rows.append({
                "name": nm,
                "voice_id": e.get("voice_id"),
                "ref_audio": e.get("ref_audio"),
                "ref_text": e.get("ref_text"),
                "role_type": e.get("role_type"),
                "age_range": e.get("age_range"),
                "gender": e.get("gender"),
                "emotion": e.get("emotion"),
                "rate": e.get("rate"),
                "pitch": e.get("pitch"),
                "formant": e.get("formant"),
                "style": {
                    "eq": e.get("eq"),
                    "compression": e.get("compression"),
                    "reverb": e.get("reverb"),
                    "proximity": e.get("proximity"),
                    "tremor": e.get("tremor"),
                },
                "locked": True,
            })
        lib["voices"] = rows
    return vb


def ensure_project_voice_bible(
    proj: dict[str, Any],
    novel: dict[str, Any] | None = None,
    *,
    use_llm: bool = True,
    llm: Any = None,
    force: bool = False,
    engine: str | None = None,
) -> dict[str, Any]:
    """确保项目拥有锁定的 Voice Bible；跨集稳定，不会随意改已锁 voice_id。"""
    proj = proj if isinstance(proj, dict) else {}
    locks = proj.setdefault("locks", {})
    existing = proj.get("voice_bible") if isinstance(proj.get("voice_bible"), dict) else None
    overrides = dict((existing or {}).get("overrides") or {})
    old_char = dict((existing or {}).get("characters") or {})
    cards = _character_cards(locks)
    names = [str(c.get("name")) for c in cards]
    # 已有 voice_bible 且角色集合没变、非 force：只做同步，不重分配（跨集不乱换）
    complete = bool(existing and existing.get("locked"))
    # heuristic_after_llm 不永久锁死：冷却期（默认 600s）后可再次尝试 Qwen 升级字段
    def _llm_retry_due(entry: dict[str, Any] | None) -> bool:
        if not entry:
            return False
        src = str(entry.get("fields_source") or "")
        if src == "heuristic":
            return True
        if src == "heuristic_after_llm":
            try:
                return time.time() >= float(entry.get("llm_retry_after") or 0)
            except Exception:
                return True
        return False

    if complete:
        # 草稿/卡片阶段先用启发式创建声线（快速）；到定妆/剧本阶段允许 Qwen 抽字段升级
        if use_llm and _llm_retry_due(existing):
            complete = False
        for nm in names:
            if nm not in old_char:
                complete = False
                break
        # 检查关键硬约束是否被破坏
        if complete:
            for nm, want in CHENMO_STAGE_MAP.items():
                if nm in old_char and old_char[nm].get("voice_id") != want:
                    complete = False
            if old_char.get("奶奶", {}).get("voice_id") not in (None, GRANDMA_ID):
                complete = False
            if old_char.get("爷爷", {}).get("voice_id") not in (None, GRANDPA_ID):
                complete = False
    if force or not complete:
        # 用旧锁定结果作为覆盖来源（保留已有角色 voice_id，除非硬约束/fix）
        vb = build_voice_bible_from_locks(
            locks,
            overrides=overrides,
            use_llm=use_llm and (force or not existing or _llm_retry_due(existing)),
            llm=llm,
            engine=engine or (existing or {}).get("engine"),
        )
        # 跨集稳定：新算出的角色若旧版已锁定且不违反硬约束，沿用旧 voice_id
        if existing and not force:
            for nm, old in old_char.items():
                if nm in vb["characters"] and old.get("voice_id"):
                    if nm in CHENMO_STAGE_MAP and old["voice_id"] != CHENMO_STAGE_MAP[nm]:
                        continue
                    if nm in {"奶奶", "外婆", "姥姥"} and old["voice_id"] != GRANDMA_ID:
                        continue
                    if nm in {"爷爷", "外公", "姥爷"} and old["voice_id"] != GRANDPA_ID:
                        continue
                    if nm == "旁白":
                        continue
                    # 若旧 voice_id 在原语言库存在，沿用，但重新填预设（保留 overrides）
                    proto = get_prototype(str(old.get("voice_id")))
                    if proto:
                        fields = {
                            "name": nm,
                            "role_type": old.get("role_type"),
                            "age_range": old.get("age_range"),
                            "gender": old.get("gender"),
                            "personality": old.get("personality"),
                            "era": old.get("era"),
                            "region": old.get("region"),
                            "dialect": old.get("dialect"),
                            "is_narrator": old.get("is_narrator"),
                        }
                        vb["characters"][nm] = voice_entry_from_proto(proto, fields, overrides.get(nm))
        if use_llm and vb.get("fields_source") == "heuristic":
            # 本轮 Qwen 不可用/失败：冷却一段时间再自动重试，避免每次调用都卡超时，也不永久放弃 LLM
            vb["fields_source"] = "heuristic_after_llm"
            try:
                cooldown = float(os.environ.get("AI_VIDEO_VOICE_LLM_RETRY_SEC") or 600)
            except Exception:
                cooldown = 600.0
            vb["llm_retry_after"] = time.time() + max(30.0, cooldown)
        proj["voice_bible"] = vb
    else:
        proj["voice_bible"] = existing
    _apply_voice_bible_to_project(proj, novel)
    return proj["voice_bible"]


def get_voice_entry(proj_or_locks: dict[str, Any] | None, speaker: str | None) -> dict[str, Any] | None:
    """按角色名/声线名取项目 Voice Bible 条目（供合成与 TTS 队列使用）。"""
    obj = proj_or_locks if isinstance(proj_or_locks, dict) else {}
    vb = obj.get("voice_bible") or (obj.get("locks") or {}).get("voice_bible") or {}
    if not vb:
        return None
    chars = vb.get("characters") or {}
    spk = str(speaker or "").strip()
    if spk in chars:
        return chars[spk]
    if any(k in spk for k in ("旁白", "narrator", "画外音")) or not spk:
        n = vb.get("narrator")
        if isinstance(n, dict) and n:
            return n
    for nm, e in chars.items():
        if isinstance(e, dict) and e.get("voice_id") == spk and e.get("voice_id"):
            return e
    if spk and (spk in str(vb.get("narrator_voice_id") or "")):
        return vb.get("narrator")
    return None


def get_voice_entry_by_voice_id(proj_or_locks: dict[str, Any] | None, voice_id: str | None) -> dict[str, Any] | None:
    vid = str(voice_id or "").strip()
    if not vid:
        return None
    obj = proj_or_locks if isinstance(proj_or_locks, dict) else {}
    vb = obj.get("voice_bible") or (obj.get("locks") or {}).get("voice_bible") or {}
    if not vb:
        return None
    n = vb.get("narrator")
    if isinstance(n, dict) and n.get("voice_id") == vid:
        return n
    for e in (vb.get("characters") or {}).values():
        if isinstance(e, dict) and e.get("voice_id") == vid:
            return e
    return None


def preset_for_voice(proj_or_locks: dict[str, Any] | None, voice_id: str | None) -> dict[str, Any] | None:
    entry = get_voice_entry_by_voice_id(proj_or_locks, voice_id) or get_voice_entry(proj_or_locks, voice_id)
    if entry:
        return entry
    proto = get_prototype(str(voice_id or ""))
    if proto:
        return proto
    return None


def set_voice_override(proj: dict[str, Any], name: str, patch: dict[str, Any]) -> dict[str, Any]:
    """项目内人工覆盖声线参数（不改跨项目全局库）；写回 locks 并保留锁定。"""
    vb = proj.setdefault("voice_bible", default_voice_bible())
    overrides = vb.setdefault("overrides", {})
    cur = dict(overrides.get(name) or {})
    for k, v in (patch or {}).items():
        if k in {"name", "locked"}:
            continue
        cur[k] = v
    overrides[name] = cur
    # 同步到 characters/narrator 条目
    if name in (vb.get("characters") or {}):
        vb["characters"][name].update({k: v for k, v in cur.items() if v is not None})
    if name == "旁白":
        vb.setdefault("narrator", {}).update({k: v for k, v in cur.items() if v is not None})
        vb["characters"]["旁白"] = {**vb["narrator"], "name": "旁白"}
    vb["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    _apply_voice_bible_to_project(proj)
    return vb


def voice_bible_summary(vb: dict[str, Any] | None) -> dict[str, Any]:
    vb = vb or {}
    chars = vb.get("characters") or {}
    return {
        "engine": vb.get("engine") or "cosyvoice2",
        "locked": bool(vb.get("locked")),
        "narration_voice_id": vb.get("narrator_voice_id") or "",
        "characters": {
            nm: {
                "voice_id": e.get("voice_id"),
                "role_type": e.get("role_type"),
                "age_range": e.get("age_range"),
                "gender": e.get("gender"),
                "ref_audio": e.get("ref_audio"),
                "emotion": e.get("emotion"),
                "rate": e.get("rate"),
                "pitch": e.get("pitch"),
                "formant": e.get("formant"),
                "reverb": e.get("reverb"),
            }
            for nm, e in chars.items()
            if isinstance(e, dict)
        },
    }

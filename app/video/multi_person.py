"""多人同框（会议 / 对峙 / 双人对话）构图与声画规则 —— 唯一出处。

以前的切片导演习惯把「两个人」拆成「两个单人特写」，结果：
- 画面里永远只有一张脸，观众看不出谁在跟谁说话；
- 双人对话被拆成 A 特写 / B 特写，节奏垮掉、空间感消失；
- cast 里写了 3 个人，生图也只锁一张脸。

本模块把这条规则集中到一处，供 4 个环节共用：

1. 提示词（`crew.py` → shot_director system prompt）
2. 强校验（`engine_schedule.stamp_shot_assets`）
3. 生图（`flux_adapter` 多人 → Flux 只画动作 + ReActor 换脸）
4. 声画（`voice_cast` 只把 voice_id 给正在说话的人；`look_bind` 给 H3 加嘴型约束）

任何一环都不得再自行发明多人规则。
"""

from __future__ import annotations

import re
from typing import Any

# --- 构图 token（Flux 只认英文动作描述） -------------------------------------
OTS_EN = "over-the-shoulder shot"
TWO_SHOT_EN = "two-shot medium shot"
WIDE_GROUP_EN = "group of people in the same frame"
BOTH_VISIBLE_EN = "both faces clearly visible, no merged faces"
SILENT_EN = "listening silently with mouth closed"

COMP_SINGLE = "single"
COMP_OTS = "ots"          # 两人：过肩
COMP_WIDE = "wide_group"  # 三人及以上：中远景/群像

# 单人词：多人镜头必须清掉，否则 Flux 会只画一个人
_SOLO_RE = re.compile(
    r"\b(solo|single person|single character|1 character only|one person only|alone)\b",
    re.IGNORECASE,
)
# 双人同框禁止的景别
_CLOSEUP_RE = re.compile(
    r"(\bc?lose[\s-]?up\b|\bextreme close[\s-]?up\b|\bECU\b|\bCU\b|\bportrait\b|大特写|特写|近景)",
    re.IGNORECASE,
)
_HAS_OTS_RE = re.compile(r"over[\s-]?the[\s-]?shoulder|OTS", re.IGNORECASE)
_HAS_WIDE_RE = re.compile(r"wide shot|group shot|establishing shot|full shot|中远景|群像", re.IGNORECASE)

_NAME_RE = re.compile(r"([\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z0-9_·]{0,7})\s*[：:]\s*")
_CJK_RE = re.compile(r"[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]+")

MAX_SWAP_FACES = 4  # ReActor 逐张脸替换，超过 4 张代价太高，先告警

# 注入 shot_director system prompt 的规则块（crew.py 单人集拆镜 / 旧场景拆镜共用）
MULTI_PERSON_PROMPT_RULES = f"""【多人同框规则（强制，违反即作废）】
- 剧本里有开会 / 对峙 / 双人对话时，**不要拆成两个单人特写**：cast 必须同时列出同框的 2～4 人。
- 景别：双人同框用「过肩中景」，三人及以上用「中远景 / 全景」；**严禁两个特写/近景同框**。
- action_desc_en 必写构图 token：双人 → "{OTS_EN}"；三人以上 → "{WIDE_GROUP_EN}"。
  双人同框写清站位：一人背对镜头在前景（露侧脸/后脑），另一人在对面面向镜头。
- 对话切分（防止两人同时动嘴）：多人同框有台词时，必须用 speaker 字段写明谁在说话，
  并在 action_desc_en 里写 "[说话人] is speaking, 其他人 is listening silently with mouth closed"。
- 一句台词里两个人都要说话 → 拆成两个镜头（说话镜 + 倾听/反应镜），禁止同镜双开嘴。
- 多人镜头禁止出现 solo / single person / 1 character only 这类单人词。
"""


def real_cast(shot: dict | None) -> list[str]:
    """过滤 MISSING / 旁白 / 空值后的真实出场人物。"""
    sh = shot or {}
    cast = sh.get("cast") or []
    if isinstance(cast, str):
        cast = [cast]
    out: list[str] = []
    for name in cast:
        label = str(name or "").strip()
        if not label or label in {"MISSING", "无", "旁白", "narrator", "-"}:
            continue
        if label not in out:
            out.append(label)
    return out


def is_multi_person(shot: dict | None) -> bool:
    return len(real_cast(shot)) > 1


def composition_for(shot: dict | None) -> str:
    n = len(real_cast(shot))
    if n <= 1:
        return COMP_SINGLE
    return COMP_OTS if n == 2 else COMP_WIDE


# --- 说话人 / 台词拆行 --------------------------------------------------------

def _match_cast(name: str, cast: list[str]) -> str | None:
    name = str(name or "").strip()
    if not name:
        return None
    for c in cast:
        if c == name:
            return c
    for c in cast:
        if c and (c in name or name in c):
            return c
    return None


def _prefix_hits(dialogue: str | None, cast: list[str]) -> list[tuple[int, int, str]]:
    text = str(dialogue or "").strip()
    if not text or not cast:
        return []
    hits: list[tuple[int, int, str]] = []
    for m in _NAME_RE.finditer(text):
        who = _match_cast(m.group(1), cast)
        if who:
            hits.append((m.start(), m.end(), who))
    return hits


def dialogue_segments(dialogue: str | None, cast: list[str]) -> list[tuple[str, str]]:
    """把 `林修：你来了。苏娜：嗯。` 拆成 [(说话人, 该段原文)]。

    只认「命中 cast 的名字 + 冒号」，避免把普通句子误判成说话人。
    拆不出两个以上说话人时返回 []（单说话人由 `pick_speaker` 单独识别）。
    """
    text = str(dialogue or "").strip()
    hits = _prefix_hits(text, cast)
    if len({h[2] for h in hits}) < 2:
        return []
    segs: list[tuple[str, str]] = []
    for i, (start, end, who) in enumerate(hits):
        stop = hits[i + 1][0] if i + 1 < len(hits) else len(text)
        body = text[start:stop].strip(" \n\t，,；;")
        if body:
            segs.append((who, body))
    return segs


def dialogue_text(shot: dict | None) -> str:
    """本镜真正要念的台词：dialogue 优先，其次 dialogue_beats。"""
    sh = shot or {}
    text = str(sh.get("dialogue") or "").strip()
    if text:
        return text
    beats = sh.get("dialogue_beats")
    if isinstance(beats, list):
        return "。".join(str(b) for b in beats if str(b).strip())
    return str(beats or "").strip()


def pick_speaker(shot: dict | None) -> str | None:
    """谁在说话：显式 speaker > 台词前缀 > cast[0] > 旁白(None)。"""
    sh = shot or {}
    cast = real_cast(sh)
    for key in ("speaker", "voice_character", "dialogue_speaker"):
        val = sh.get(key)
        if isinstance(val, str) and val.strip():
            return _match_cast(val, cast) or val.strip()
        if isinstance(val, list) and val:
            first = str(val[0] or "").strip()
            if first:
                return _match_cast(first, cast) or first
    segs = dialogue_segments(dialogue_text(sh), cast)
    if segs:
        return segs[0][0]
    hits = _prefix_hits(dialogue_text(sh), cast)
    if hits:
        return hits[0][2]
    if not dialogue_text(sh):
        return None  # 无台词 → 没人说话
    return cast[0] if cast else None


def silent_cast(shot: dict | None, speaker: str | None = None) -> list[str]:
    cast = real_cast(shot)
    spk = speaker or pick_speaker(shot)
    return [c for c in cast if c != spk]


# --- 构图归一（强校验阶段调用） ----------------------------------------------

def _demote_framing(framing: str, composition: str) -> str:
    fr = str(framing or "").strip()
    if fr and not _CLOSEUP_RE.search(fr):
        return fr
    return "过肩中景" if composition == COMP_OTS else "中远景"


def _clean_parts(text: str) -> list[str]:
    """按逗号/换行切段，逐段去单人词与特写词，丢掉空段（避免 `a, , b`）。"""
    parts: list[str] = []
    for raw in re.split(r"[,\n；;]", str(text or "")):
        seg = _SOLO_RE.sub(" ", raw)
        seg = _CLOSEUP_RE.sub(" ", seg)
        # action_desc_en 必须纯英文：模型混进来的中文名/中文描述直接清掉，
        # 免得下游 has_cjk 把整张图拦死。
        seg = _CJK_RE.sub(" ", seg)
        seg = re.sub(r"\s{2,}", " ", seg).strip(" .;:：，")
        if seg and re.search(r"[A-Za-z0-9]", seg):
            parts.append(seg)
    return parts


def _english_composition(ade: str, composition: str, n: int) -> str:
    """清掉单人词/特写词，补上多人构图 token。

    模型偶尔会往 action_desc_en 里塞中文（角色名/地点）——Flux 吃不了中文，
    整段丢掉改用通用英文构图，好过留下 `and sitting in` 这种残缺句子。
    """
    raw = str(ade or "")
    parts = [] if _CJK_RE.search(raw) else _clean_parts(raw)
    text = ", ".join(parts)
    low = text.lower()
    extras: list[str] = []
    if composition == COMP_OTS:
        if not _HAS_OTS_RE.search(low):
            extras.append(OTS_EN)
        if "two" not in low and "both" not in low:
            extras.append(f"two people in the same frame, {TWO_SHOT_EN}")
        if "both faces clearly visible" not in low:
            extras.append(BOTH_VISIBLE_EN)
    elif composition == COMP_WIDE:
        if not _HAS_WIDE_RE.search(low) and "people in the same frame" not in low:
            extras.append(WIDE_GROUP_EN)
        if f"{n} people in the same frame" not in low:
            extras.append(f"{n} people in the same frame")
        if "clearly separated positions" not in low:
            extras.append("clearly separated positions")
        if "each person with a distinct face" not in low:
            extras.append("each person with a distinct face")
        if "no merged faces" not in low:
            extras.append(BOTH_VISIBLE_EN)
    if not text:
        text = (
            "two people talking in the same scene"
            if composition == COMP_OTS
            else f"{n} people in the same scene"
        )
    if extras:
        text = f"{text}, {', '.join(extras)}"
    return text.strip(" ,")


def speakers_from_locks(dialogue: str | None, locks: dict | None) -> list[str]:
    """台词前缀里命中角色库的说话人（按出现顺序去重）。

    切片导演经常把双人对话写在同一个镜头里、cast 却只写一个人；
    这里用角色库兜底，避免「两人说话只绑一张脸」。
    """
    names = [str(c.get("name") or "") for c in (locks or {}).get("characters") or [] if c.get("name")]
    out: list[str] = []
    for _s, _e, who in _prefix_hits(dialogue, names):
        if who not in out:
            out.append(who)
    return out


def expand_cast_from_dialogue(shot: dict, locks: dict | None) -> dict:
    """台词里出现 ≥2 个角色名 → 补进 cast（多人同框），否则保持原样。"""
    sh = shot
    spks = speakers_from_locks(dialogue_text(sh), locks)
    if len(spks) < 2:
        return sh
    cast = real_cast(sh)
    new_cast = list(cast)
    for s in spks:
        if s not in new_cast:
            new_cast.append(s)
    if len(new_cast) > len(cast):
        sh["cast"] = new_cast
        sh["cast_expanded_from_dialogue"] = True
    return sh


def english_labels(cast: list[str], name_en: dict[str, str] | None = None) -> dict[str, str]:
    """把角色名换成 Flux 能吃、且不含中文的英文指代。

    Flux prompt 必须纯英文（含中文会被 pipeline 的 has_cjk 拦下），所以：
    全员都有英文名就用英文名；只要有一个没有，就统一按画面位置叫 left / right，
    避免出现「the character on the right is speaking, Li Ming is listening」这种混搭。
    """
    ens = [str((name_en or {}).get(n) or "").strip() for n in cast]
    usable = bool(ens) and all(e and e.isascii() and re.search(r"[A-Za-z]", e) for e in ens)
    out: dict[str, str] = {}
    for i, name in enumerate(cast):
        if usable:
            out[name] = ens[i]
        elif i == 0:
            out[name] = "the character on the left"
        elif i == 1:
            out[name] = "the character on the right"
        else:
            out[name] = f"character {i + 1}"
    return out


def mouth_constraint(
    shot: dict | None,
    *,
    style: str = "flux",
    labels: dict[str, str] | None = None,
) -> str:
    """一人说、一人闭嘴的英文嘴型约束（多人同框有台词时才需要）。"""
    sh = shot or {}
    # 旁白 / 画外音镜头：画面里没人开口说话，不能写 “旁白 is speaking” 这种嘴型约束
    mode = str(sh.get("dialogue_mode") or "").strip().lower()
    if mode in {"offscreen_voiceover", "narration", "voiceover"} or sh.get("is_narration"):
        return ""
    speaker = pick_speaker(sh)
    if speaker and speaker not in real_cast(sh):
        return ""
    others = silent_cast(sh, speaker)
    if not speaker or not others:
        return ""
    lab = labels or {}
    spk_en = lab.get(speaker, speaker)
    oth_en = [lab.get(o, o) for o in others]
    if style == "h3":
        # H3 只看短约束：谁说话、其余闭嘴并注视说话人（只对说话人做口型）
        return (
            f"{spk_en} speaking, {', '.join(oth_en)} silent, "
            "mouth tightly closed, looking at the speaker, natural blinking, subtle nod, "
            "small eye movement, only the speaker's lips move."
        )
    return f"{spk_en} is speaking, {', '.join(oth_en)} is {SILENT_EN}."


def h3_mouth_constraint(shot: dict | None) -> str:
    return mouth_constraint(shot, style="h3") if is_multi_person(shot) else ""


def face_swap_slots(shot: dict | None) -> list[dict[str, Any]]:
    """ReActor 换脸顺序：cast 顺序 = 画面从左到右。"""
    sh = shot or {}
    cast = real_cast(sh)[:MAX_SWAP_FACES]
    ids = sh.get("face_ids") if isinstance(sh.get("face_ids"), list) else []
    slots: list[dict[str, Any]] = []
    for i, name in enumerate(cast):
        fid = ""
        if i < len(ids) and ids[i] and ids[i] != "MISSING":
            fid = str(ids[i])
        slots.append(
            {
                "name": name,
                "face_id": fid,
                "slot": "left" if i == 0 else ("right" if i == 1 else f"extra_{i}"),
                "input_faces_index": i,
            }
        )
    return slots


def enforce_multi_person_composition(
    shot: dict,
    *,
    cast: list[str] | None = None,
    face_ids: list[str] | None = None,
    name_en: dict[str, str] | None = None,
) -> dict:
    """多人同框归一：构图 + 景别 + 英文动作 + 说话人标记。原地修改并返回。"""
    sh = shot
    cast_list = [c for c in (cast if cast is not None else real_cast(sh)) if c]
    n = len(cast_list)
    if face_ids:
        sh["face_ids"] = list(face_ids)
    sh["is_multi_person"] = n > 1
    sh["multi_person"] = n > 1
    if n <= 1:
        sh["composition"] = COMP_SINGLE
        from app.video.performance import normalize_performance

        normalize_performance(sh)
        return sh

    comp = COMP_OTS if n == 2 else COMP_WIDE
    sh["composition"] = comp
    sh["multi_person_count"] = n
    sh["face_swap_required"] = True
    sh["face_swap_max_faces"] = MAX_SWAP_FACES

    # 1) 景别：双人同框禁止特写/近景 → 过肩中景；多人 → 中远景
    sh["framing"] = _demote_framing(str(sh.get("framing") or sh.get("shot_size") or ""), comp)
    sh["shot_size"] = sh["framing"]
    sh.pop("high_risk_closeup", None)
    sh.pop("closeup", None)

    labels = english_labels(cast_list, name_en)

    # 2) 英文动作：去单人词/特写词，补过肩或大远景
    ade = _english_composition(str(sh.get("action_desc_en") or ""), comp, n)

    # 2.5) 表演分级字段归一 + 左中右站位（composition_layout）写进首帧提示词
    from app.video.performance import composition_layout_en, listeners_clause_en, normalize_performance

    sh["cast"] = cast_list
    normalize_performance(sh)
    layout_en = composition_layout_en(str(sh.get("composition_layout") or ""))
    if layout_en and layout_en.lower() not in ade.lower():
        ade = f"{ade}, {layout_en}"

    # 3) 嘴型：多人同框且有台词，必须写明谁说话、谁闭嘴（纯英文，禁中文）
    mouth = mouth_constraint(sh, labels=labels)
    if mouth and mouth.lower() not in ade.lower():
        ade = f"{ade}, {mouth}"
    sh["action_desc_en"] = ade
    if mouth:
        sh["mouth_constraint_en"] = mouth
        sh["listeners_clause_en"] = listeners_clause_en(sh, labels=labels)

    # 4) 声音只给正在说话的人
    speaker = pick_speaker(sh)
    sh["speaker"] = speaker or ""
    sh["silent_cast"] = [c for c in cast_list if c != speaker]
    if speaker and sh.get("voice_id"):
        # 首角色的声音不一定属于说话人，标记出说话人让 TTS 重新取声
        sh["voice_id_primary"] = sh.get("voice_id")
    slots = face_swap_slots({**sh, "cast": cast_list, "face_ids": sh.get("face_ids") or face_ids or []})
    sh["face_swap_slots"] = slots
    if not speaker:
        sh.pop("voice_id", None)
        sh["speakers"] = []
        sh["listeners"] = []
        sh["needs_lipsync"] = False
        sh["lipsync_target"] = None
    else:
        normalize_performance(sh)
    return sh


def split_multi_speaker_shot(shot: dict) -> list[dict]:
    """一句镜头里两个人都在说话 → 按说话人拆成多个说话镜。

    不允许两个角色同时出现在同一句台词的镜头里（H3 会让两人一起动嘴）。
    """
    sh = dict(shot or {})
    cast = real_cast(sh)
    if len(cast) <= 1:
        return [sh]
    segs = dialogue_segments(dialogue_text(sh), cast)
    if not segs:
        return [sh]

    by_speaker: dict[str, list[str]] = {}
    order: list[str] = []
    for who, body in segs:
        if who not in by_speaker:
            by_speaker[who] = []
            order.append(who)
        by_speaker[who].append(body)
    if len(order) < 2:
        return [sh]

    base_id = str(sh.get("shot_id") or sh.get("id") or "SHOT")
    out: list[dict] = []
    for i, who in enumerate(order):
        piece = dict(sh)
        piece["dialogue"] = "\n".join(by_speaker[who])
        piece["dialogue_beats"] = list(by_speaker[who])
        for k in ("line", "speech"):
            if k in piece:
                piece[k] = piece["dialogue"]
        piece["speaker"] = who
        piece["silent_cast"] = [c for c in cast if c != who]
        piece["performance_type"] = "multi_dialogue_small_action"
        piece["gesture_level"] = "medium"
        piece["needs_lipsync"] = True
        piece["lipsync_target"] = who
        piece["speakers"] = [who]
        piece["listeners"] = [c for c in cast if c != who]
        piece["shot_id"] = f"{base_id}_s{i + 1}"
        piece["split_from"] = base_id
        piece["duration_adjusted"] = "split_multi_speaker"
        out.append(piece)
    return out

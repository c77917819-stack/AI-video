"""扩写片提示词：视觉细节 + 景别 + 运镜，供提纯/分镜/成片共用。"""

from __future__ import annotations

from typing import Any

from app.video.camera import MOVE_LABELS, normalize_move

# 短于该长度视为「太短」、需要扩写
SHORT_PROMPT_CHARS = 72
# 缺这些信号视为「弱提示」——即便字数够也强制 cinematic 扩写
CINEMATIC_MARKERS = (
    "光",
    "影",
    "构图",
    "景别",
    "运镜",
    "大远景",
    "远景",
    "全景",
    "中景",
    "近景",
    "特写",
    "站位",
    "姿态",
    "动作",
    "人物",
    "lighting",
    "cinematic",
    "shot:",
    "camera:",
    "【景别】",
    "【运镜】",
)

FRAMING_EN = {
    "大远景": "extreme wide establishing shot",
    "远景": "wide establishing shot",
    "全景": "full shot, full body in frame",
    "中全景": "medium full shot",
    "中景": "medium shot, waist-up",
    "中近景": "medium close-up",
    "近景": "close-up, head and shoulders",
    "特写": "extreme close-up, facial detail",
    "大特写": "extreme close-up, eyes or object detail",
}

MOVE_EN = {
    "static": "locked-off camera, stable frame",
    "push_in": "slow push-in toward subject",
    "pull_out": "slow pull-out revealing space",
    "pan_left": "gentle pan left",
    "pan_right": "gentle pan right",
    "tilt_up": "gentle tilt up",
    "tilt_down": "gentle tilt down",
    "orbit_slow": "slow orbit around subject",
}


def prompt_too_short(text: str | None, *, min_chars: int = SHORT_PROMPT_CHARS) -> bool:
    t = " ".join(str(text or "").split())
    return len(t) < min_chars


def prompt_needs_cinematic(text: str | None, *, min_chars: int = SHORT_PROMPT_CHARS) -> bool:
    """短句或缺少构图/光影/动作/人物信号 → 生成前必须扩写。"""
    t = " ".join(str(text or "").split())
    if not t or len(t) < min_chars:
        return True
    low = t.lower()
    has_marker = any(m.lower() in low for m in CINEMATIC_MARKERS)
    # 中等长度但无 cinematic 信号：仍扩
    if not has_marker and len(t) < 180:
        return True
    return False


def _framing_label(shot: dict) -> str:
    raw = str(shot.get("framing") or "").strip()
    if not raw and isinstance(shot.get("camera"), str):
        raw = str(shot.get("camera") or "").strip()
    return raw or "中景"


def _move_key(shot: dict) -> str:
    cam = shot.get("camera")
    if isinstance(cam, dict) and cam.get("move"):
        return normalize_move(cam.get("move"))
    return normalize_move(
        shot.get("suggested_move") or shot.get("movement") or shot.get("camera_move") or "static"
    )


def framing_bits(framing: str) -> tuple[str, str]:
    """Return (中文景别, English framing cue)."""
    label = (framing or "中景").strip() or "中景"
    for k, en in FRAMING_EN.items():
        if k in label:
            return k, en
    return label, FRAMING_EN.get(label, f"{label} framing")


def move_bits(move_key: str) -> tuple[str, str]:
    key = normalize_move(move_key)
    zh = MOVE_LABELS.get(key, "固定")
    en = MOVE_EN.get(key, "locked-off camera")
    return zh, en


def compose_cinematic_prompt(shot: dict, *, force: bool = False) -> str:
    """规则扩写：视觉 + 景别 + 运镜 + 地点/情绪（不调 LLM）。"""
    visual = str(shot.get("visual") or shot.get("action") or shot.get("prompt") or "").strip()
    dialogue = str(shot.get("dialogue") or "").strip()
    location = str(shot.get("location") or shot.get("bg_key") or "").strip()
    emotion = str(shot.get("emotion") or "").strip()
    cast = shot.get("cast") or []
    cast_s = "、".join(str(c) for c in cast if c) if isinstance(cast, list) else str(cast or "")

    framing_zh, framing_en = framing_bits(_framing_label(shot))
    move_zh, move_en = move_bits(_move_key(shot))

    base = visual
    # strip prior expand markers to avoid stacking
    for marker in ("【景别】", "【运镜】", "Shot:", "Camera:"):
        if marker in base:
            base = base.split(marker)[0].strip(" ；;|")

    if not force and not prompt_too_short(base) and "【景别】" in str(shot.get("prompt") or ""):
        return str(shot.get("prompt") or base)

    if prompt_too_short(base) or prompt_needs_cinematic(base) or force:
        bits = [
            b
            for b in [
                base,
                location and f"场景：{location}",
                cast_s and f"出场人物：{cast_s}",
                emotion and f"情绪：{emotion}",
            ]
            if b
        ]
        if not bits:
            bits = [f"{framing_zh}镜头", location or "室内/外场景", "人物姿态明确"]
        if not any(x in "；".join(bits) for x in ("光", "影", "lighting")):
            bits.append("自然光影层次、主体受光清晰")
        if not any(x in "；".join(bits) for x in ("姿态", "动作", "站位")):
            bits.append("人物站位与动作可拍")
        if not any(x in "；".join(bits) for x in ("构图", framing_zh)):
            bits.append(f"构图以{framing_zh}为主")
        base = "；".join(bits)

    zh = f"{base}。【景别】{framing_zh}；【运镜】{move_zh}；【构图光影】主体清晰、层次光影、动作可读"
    en = (
        f"Shot: {framing_en}. Camera: {move_en}. "
        f"Cinematic lighting, clear composition, readable action, character continuity."
    )
    if dialogue:
        zh = f"{zh}。对白氛围：{dialogue[:80]}"
    return f"{zh} {en}".strip()


def expand_shot_inplace(shot: dict, *, force: bool = False) -> dict:
    """Mutate shot: ensure framing/move + expanded prompt/visual."""
    if not shot.get("framing"):
        shot["framing"] = _framing_label(shot)
    move = _move_key(shot)
    shot["suggested_move"] = move
    if not shot.get("movement"):
        shot["movement"] = move
    prompt = compose_cinematic_prompt(shot, force=force)
    shot["prompt"] = prompt
    # keep visual readable (Chinese core before English cue)
    if prompt_too_short(shot.get("visual")) or force:
        core = prompt.split(" Shot:")[0].strip()
        shot["visual"] = core
    shot["prompt_expanded"] = True
    return shot


def expand_shots(shots: list[dict], *, force: bool = False) -> list[dict]:
    return [expand_shot_inplace(dict(s), force=force) for s in shots]


def llm_expand_clip(crew: Any, clip: dict, *, scene: dict | None = None, note: str = "") -> dict:
    """LLM 扩写单片 visual/framing/运镜；失败则规则兜底。不改写原台词。"""
    sc = scene or {}
    suggestion = (note or "").strip()
    base = dict(clip)
    dialogue_keep = str(base.get("dialogue") or "")
    framing = base.get("framing") or sc.get("framing") or "中景"
    move = normalize_move(base.get("suggested_move") or base.get("movement") or sc.get("suggested_move") or "static")
    prompt = f"""你是短剧分镜导演。把「画面」提示扩写成可直接给 FLUX/分镜用的 cinematic 描述，必须包含：
1) 视觉 visual：构图、人物姿态/站位与锁定外貌、环境、光影、关键道具（中文，80～160字）
2) 景别 framing（大远景/远景/全景/中景/近景/特写 之一）
3) 运镜 suggested_move（static|push_in|pull_out|pan_left|pan_right|tilt_up|tilt_down|orbit_slow）
4) prompt：可中英混排的成片提示（含 lighting / continuity）
硬性：禁止改写、删改或替换原台词；台词仅作氛围参考，不要把台词全文塞进 visual。
不要写元评论；不要输出思考过程。

场次：{sc.get('id') or ''} {sc.get('title') or ''} · 地点 {sc.get('location') or ''}
原画面：{base.get('visual') or base.get('action') or ''}
原台词（勿改，仅参考）：{dialogue_keep}
原景别：{framing}
原运镜：{move}
出场：{base.get('cast') or sc.get('cast') or []}
人工意见：{suggestion or '无（请自动补强视觉+景别+运镜+光影）'}

输出 JSON：{{"visual":"", "framing":"", "suggested_move":"", "emotion":"", "prompt":""}}"""
    data = {}
    try:
        data = crew.ask_json(prompt, temperature=0.45, agent="shot_director") or {}
    except Exception:
        data = {}
    if data.get("visual"):
        base["visual"] = str(data["visual"]).strip()
    if data.get("framing"):
        base["framing"] = str(data["framing"]).strip()
    if data.get("suggested_move") or data.get("movement"):
        base["suggested_move"] = normalize_move(data.get("suggested_move") or data.get("movement"))
        base["movement"] = base["suggested_move"]
    if data.get("emotion"):
        base["emotion"] = str(data["emotion"]).strip()
    if data.get("prompt"):
        base["prompt"] = str(data["prompt"]).strip()
    # 台词原样保留
    base["dialogue"] = dialogue_keep
    # always run rule pass so 景别/运镜英文 cue 齐备
    out = expand_shot_inplace(base, force=True)
    out["dialogue"] = dialogue_keep
    out["prompt_expanded_by"] = "llm"
    return out


def ensure_cinematic_shot(
    shot: dict,
    *,
    crew: Any | None = None,
    scene: dict | None = None,
    note: str = "",
    use_llm: bool = True,
    force: bool = False,
) -> dict:
    """生成前闸：短句或弱提示 → 扩写（优先 LLM，再规则）；永不改台词。"""
    if not isinstance(shot, dict):
        return shot
    dialogue_keep = shot.get("dialogue")
    text = shot.get("prompt") or shot.get("visual") or shot.get("action") or ""
    if not force and not prompt_needs_cinematic(text):
        return shot
    if use_llm and crew is not None:
        clip = {
            "visual": shot.get("visual") or shot.get("action") or "",
            "action": shot.get("action") or "",
            "dialogue": dialogue_keep or "",
            "framing": shot.get("framing"),
            "suggested_move": shot.get("suggested_move") or shot.get("movement"),
            "movement": shot.get("movement"),
            "cast": shot.get("cast"),
            "emotion": shot.get("emotion"),
            "location": shot.get("location") or shot.get("bg_key"),
            "prompt": shot.get("prompt"),
        }
        try:
            expanded = llm_expand_clip(crew, clip, scene=scene or {}, note=note)
            for k in ("visual", "framing", "suggested_move", "movement", "emotion", "prompt", "prompt_expanded", "prompt_expanded_by"):
                if expanded.get(k) is not None:
                    shot[k] = expanded[k]
        except Exception:
            expand_shot_inplace(shot, force=True)
            shot["prompt_expanded_by"] = "rule"
    else:
        expand_shot_inplace(shot, force=True)
        shot["prompt_expanded_by"] = shot.get("prompt_expanded_by") or "rule"
    if dialogue_keep is not None:
        shot["dialogue"] = dialogue_keep
    return shot

"""镜头表演分级（performance_type）—— 切片 / 首帧 / H3 提示词 / 步数 的唯一出处。

为什么需要这一层
----------------
以前的切片只描述「静态画面 + 运镜」，没有「人物在时间轴上怎么动」的字段；
H3 提示词清洗为了保住口型，又把姿态、手部、身体动作整类删掉，于是成片里
人物「脸动身不动」，像静态人偶。

这一版把镜头分成五类，按类型分级放开动作，而不是一刀切：

    dialogue_closeup            特写/近景说话：只允许微表情/眨眼/点头/轻转头/呼吸
    dialogue_small_action       中近景/中景说话 + 上半身小动作（前倾/抬手/指/摊手/拍桌/转身45°/起立一半）
    multi_dialogue_small_action 多人同框中景/中全景：只有说话人做上半身小动作，听者闭嘴注视
    reaction_silent             无台词反应镜头：眼神/眉毛/点头/肩部，不锁口型
    action_no_dialogue          无台词动作镜头：起身/转身/走1-2步/递文件，不锁口型，不强制固定机位

任何环节（crew.py 切片提示词、engine_schedule 强校验、Flux 首帧、h3_prompt 清洗、
liveness 注入、h3_batch 步数与音频钉扎）都从这里读取规则，不得各自另发明一套。
"""

from __future__ import annotations

import re
from typing import Any

PERF_DIALOGUE_CLOSEUP = "dialogue_closeup"
PERF_DIALOGUE_SMALL_ACTION = "dialogue_small_action"
PERF_MULTI_DIALOGUE_SMALL_ACTION = "multi_dialogue_small_action"
PERF_REACTION_SILENT = "reaction_silent"
PERF_ACTION_NO_DIALOGUE = "action_no_dialogue"
# 走位类型（短剧必须有全身走路/走位场景，不能只做坐着说话）
PERF_ACTION_WALK_NO_DIALOGUE = "action_walk_no_dialogue"
PERF_ACTION_TURN_NO_DIALOGUE = "action_turn_no_dialogue"
PERF_ACTION_STAND_SIT_NO_DIALOGUE = "action_stand_sit_no_dialogue"

WALK_TYPES: tuple[str, ...] = (
    PERF_ACTION_WALK_NO_DIALOGUE,
    PERF_ACTION_TURN_NO_DIALOGUE,
    PERF_ACTION_STAND_SIT_NO_DIALOGUE,
)

ACTION_TYPES: tuple[str, ...] = (PERF_ACTION_NO_DIALOGUE,) + WALK_TYPES

PERFORMANCE_TYPES: tuple[str, ...] = (
    PERF_DIALOGUE_CLOSEUP,
    PERF_DIALOGUE_SMALL_ACTION,
    PERF_MULTI_DIALOGUE_SMALL_ACTION,
    PERF_REACTION_SILENT,
    PERF_ACTION_NO_DIALOGUE,
) + WALK_TYPES

# 走位相关枚举
SCENE_NEEDS: tuple[str, ...] = (
    "walk_in",
    "walk_out",
    "cross_screen",
    "stand_up_sit_down",
    "turn_around",
    "multi_blocking",
)
SHOT_SIZES: tuple[str, ...] = ("full_body", "medium_full")
DIALOGUE_MODES: tuple[str, ...] = ("none", "offscreen_voiceover")
AUDIO_POLICY_PINNED = "pinned_fitted"
AUDIO_POLICIES: tuple[str, ...] = (
    AUDIO_POLICY_PINNED,
    "discard_h3_mux_fitted_voiceover",
    "discard_h3_mux_ambient_bgm",
    "discard_h3_mux_silence",
)

GESTURE_LEVELS: tuple[str, ...] = ("none", "micro", "medium", "full_body")

# 各类型默认手势档位（也是硬上限）
DEFAULT_GESTURE: dict[str, str] = {
    PERF_DIALOGUE_CLOSEUP: "micro",
    PERF_DIALOGUE_SMALL_ACTION: "medium",
    PERF_MULTI_DIALOGUE_SMALL_ACTION: "medium",
    PERF_REACTION_SILENT: "micro",
    PERF_ACTION_NO_DIALOGUE: "full_body",
    PERF_ACTION_WALK_NO_DIALOGUE: "full_body",
    PERF_ACTION_TURN_NO_DIALOGUE: "full_body",
    PERF_ACTION_STAND_SIT_NO_DIALOGUE: "full_body",
}

# 手势允许的范围：超出上限的降档（例如 closeup 写 medium 会被夹回 micro）
GESTURE_ALLOWED: dict[str, tuple[str, ...]] = {
    PERF_DIALOGUE_CLOSEUP: ("none", "micro"),
    PERF_DIALOGUE_SMALL_ACTION: ("none", "micro", "medium"),
    PERF_MULTI_DIALOGUE_SMALL_ACTION: ("none", "micro", "medium"),
    PERF_REACTION_SILENT: ("none", "micro", "medium"),
    PERF_ACTION_NO_DIALOGUE: ("none", "micro", "medium", "full_body"),
    PERF_ACTION_WALK_NO_DIALOGUE: ("none", "micro", "medium", "full_body"),
    PERF_ACTION_TURN_NO_DIALOGUE: ("none", "micro", "medium", "full_body"),
    PERF_ACTION_STAND_SIT_NO_DIALOGUE: ("none", "micro", "medium", "full_body"),
}

# 步数与音频钉扎：全类型统一 8 步质量档（2026-12-26 用户要求：13 条原 4 步小动作也改走 8 步）
DEFAULT_STEPS: dict[str, int] = {
    PERF_DIALOGUE_CLOSEUP: 8,
    PERF_DIALOGUE_SMALL_ACTION: 8,
    PERF_MULTI_DIALOGUE_SMALL_ACTION: 8,
    PERF_REACTION_SILENT: 8,
    PERF_ACTION_NO_DIALOGUE: 8,
    PERF_ACTION_WALK_NO_DIALOGUE: 8,
    PERF_ACTION_TURN_NO_DIALOGUE: 8,
    PERF_ACTION_STAND_SIT_NO_DIALOGUE: 8,
}

LIPSYNC_TYPES: tuple[str, ...] = (
    PERF_DIALOGUE_CLOSEUP,
    PERF_DIALOGUE_SMALL_ACTION,
    PERF_MULTI_DIALOGUE_SMALL_ACTION,
)

MULTI_TYPES: tuple[str, ...] = (PERF_MULTI_DIALOGUE_SMALL_ACTION,)

# 近景/特写类（只有这些继续强制近景/固定机位）
CONSERVATIVE_TYPES: tuple[str, ...] = (PERF_DIALOGUE_CLOSEUP, PERF_REACTION_SILENT)

_ACTION_CUES = re.compile(
    r"(起身|站起|站起来|转身|扭头|走一?步|走向|递|接过|伸手|拿起|放下|推开门|开门|关门|拥抱|挥手|"
    r"指向|抬手指|扶|拉住|推开|坐下|蹲下|弯腰|奔跑|冲过去|"
    r"\b(stand\s+up|rise|turn|walk|step|hand\s+over|reach|pick\s+up|open\s+the\s+door|sit\s+down|run|point)\b)",
    re.IGNORECASE,
)
_CLOSEUP_FRAMING = re.compile(
    r"(大特写|极特写|超特写|特写|近景|中近景|extreme\s*close|close[\s-]*up|portrait\s*shot|head\s*and\s*shoulders)",
    re.IGNORECASE,
)
_WIDE_FRAMING = re.compile(
    r"(中远景|中全景|全景|远景|大远景|wide\s*shot|long\s*shot|full\s*shot|establishing\s*shot|medium\s*wide)",
    re.IGNORECASE,
)
_CJK = re.compile(r"[\u4e00-\u9fff]")


# ───────────────────────── 两段式情绪/表情转折 ─────────────────────────


def normalize_emotion_phases(raw: Any) -> list[dict]:
    """把两段式情绪/表情转折规范成 ``[{time, emotion, expression_en}]``。

    支持镜头字段 ``emotion_phases``，例如水下抓鱼镜头：
      [{"time": "0-1.8s", "emotion": "屏息专注", "expression_en": "brows slightly furrowed, eyes locked on the fish, lips pressed, holding breath"},
       {"time": "1.8-4.2s", "emotion": "惊喜大笑", "expression_en": "eyebrows raised high, eyes crinkling with joy, breaking into an excited open-mouthed laugh"}]
    旧数据没有该字段时返回空列表；最多保留 3 段，避免一条 4 秒镜头塞太多转折。
    """
    out: list[dict] = []
    if not isinstance(raw, (list, tuple)):
        return out
    for item in raw:
        if isinstance(item, str):
            txt = item.strip()
            if txt:
                out.append({"time": "", "emotion": txt, "expression_en": ""})
            continue
        if not isinstance(item, dict):
            continue
        t = str(item.get("time") or item.get("range") or item.get("t") or "").strip()
        emo = str(item.get("emotion") or "").strip()
        face = str(
            item.get("expression_en") or item.get("face_en") or item.get("expression") or ""
        ).strip()
        if not (emo or face or t):
            continue
        out.append({"time": t, "emotion": emo, "expression_en": face})
        if len(out) >= 3:
            break
    return out


def emotion_transition_clause(phases: Any) -> str:
    """两段及以上情绪转折 → 注入 H3 的中英双语子句；不足两段返回空串。"""
    rows = normalize_emotion_phases(phases)
    if len(rows) < 2:
        return ""
    cn_bits: list[str] = []
    en_bits: list[str] = []
    for r in rows:
        t = r["time"]
        emo = r["emotion"]
        face = r["expression_en"]
        if emo:
            cn_bits.append(f"{t} {emo}".strip())
        if face or emo:
            prefix = f"{t}: " if t else ""
            en_bits.append(f"{prefix}{face or emo}")
    cn = "情绪与表情分阶段转折：" + "；".join(cn_bits) if cn_bits else ""
    en = ("two-phase emotional and action transition: " + "; ".join(en_bits)) if en_bits else ""
    return " | ".join(x for x in (cn, en) if x)


# ───────────────────────── 基础读取 ─────────────────────────


def _cast(shot: dict | None) -> list[str]:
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


def has_dialogue(shot: dict | None) -> bool:
    sh = shot or {}
    for k in ("dialogue", "line", "lines", "speech", "tts_text", "dialogue_beats"):
        val = sh.get(k)
        if isinstance(val, str) and val.strip():
            return True
        if isinstance(val, list) and any(str(x).strip() for x in val):
            return True
    return False


def _visual_blob(shot: dict | None) -> str:
    sh = shot or {}
    return " ".join(
        str(sh.get(k) or "")
        for k in ("visual", "prompt", "action_desc_en", "body_motion_en", "start_pose_en", "movement", "suggested_move")
    )


def _speaker_names(shot: dict | None) -> list[str]:
    sh = shot or {}
    cast = _cast(sh)
    names: list[str] = []
    explicit = sh.get("speakers")
    if isinstance(explicit, str):
        explicit = [explicit]
    if isinstance(explicit, list):
        for n in explicit:
            s = str(n or "").strip()
            if s and s not in names:
                names.append(s)
    if names:
        return names
    spk = str(sh.get("speaker") or sh.get("voice_character") or "").strip()
    if not spk:
        try:
            from app.video.multi_person import pick_speaker

            spk = str(pick_speaker(sh) or "").strip()
        except Exception:
            spk = ""
    if spk:
        names.append(spk)
    elif has_dialogue(sh) and cast:
        names.append(cast[0])
    return names


def _ascii_ok(text: str) -> bool:
    s = str(text or "").strip()
    return bool(s) and not _CJK.search(s) and bool(re.search(r"[A-Za-z]", s))


# ───────────────────────── 类型推断 ─────────────────────────


def infer_performance_type(shot: dict | None) -> str:
    sh = shot or {}
    cast = _cast(sh)
    dialogue = has_dialogue(sh)
    framing = " ".join(str(sh.get(k) or "") for k in ("framing", "shot_size", "shot_type"))
    blob = _visual_blob(sh)
    gesture = str(sh.get("gesture_level") or "").strip()
    n = len(cast)

    # 显式走位 scene_need 优先：即便带了台词也走无口型走位（台词降级为画外音，
    # 见 normalize_performance —— dialogue_walk 默认拆镜/转画外音，不做长台词+全身走）。
    sn = str(sh.get("scene_need") or "").strip()
    if sn in ("walk_in", "walk_out", "cross_screen", "multi_blocking"):
        return PERF_ACTION_WALK_NO_DIALOGUE
    if sn == "turn_around":
        return PERF_ACTION_TURN_NO_DIALOGUE
    if sn == "stand_up_sit_down":
        return PERF_ACTION_STAND_SIT_NO_DIALOGUE

    if dialogue:
        if n > 1 or str(sh.get("composition") or "") in ("ots", "wide_group") or bool(sh.get("is_multi_person")):
            return PERF_MULTI_DIALOGUE_SMALL_ACTION
        if _CLOSEUP_FRAMING.search(framing) and gesture not in ("medium", "full_body"):
            return PERF_DIALOGUE_CLOSEUP
        return PERF_DIALOGUE_SMALL_ACTION

    # 无台词
    if gesture in ("medium", "full_body") or _ACTION_CUES.search(blob):
        return PERF_ACTION_NO_DIALOGUE
    if str(sh.get("shot_kind") or sh.get("kind") or "").lower() in {"reaction", "empty", "transition"}:
        return PERF_REACTION_SILENT
    return PERF_REACTION_SILENT


def _default_composition_layout(cast: list[str]) -> str:
    n = len(cast)
    if n <= 0:
        return ""
    if n == 1:
        return f"center:{cast[0]}"
    if n == 2:
        return f"left:{cast[0]}, right:{cast[1]}"
    if n == 3:
        return f"left:{cast[0]}, center:{cast[1]}, right:{cast[2]}"
    slots = ("left", "center-left", "center-right", "right")
    return ", ".join(f"{slots[i] if i < len(slots) else f'extra-{i + 1}'}:{c}" for i, c in enumerate(cast))


def _default_start_pose(ptype: str, cast: list[str], layout: str) -> str:
    if ptype == PERF_DIALOGUE_CLOSEUP:
        return (
            "upper body visible, shoulders relaxed, head turned slightly toward camera, "
            "relaxed natural posture, one hand resting low out of frame"
        )
    if ptype == PERF_DIALOGUE_SMALL_ACTION:
        return (
            "medium shot, upper body visible, body subtly leaning forward, one hand half raised "
            "as if about to make a small gesture, the other hand relaxed, gesture space around the arm"
        )
    if ptype == PERF_MULTI_DIALOGUE_SMALL_ACTION:
        who = layout or "people arranged left and right"
        return (
            "medium shot group framing, people arranged with clear spacing "
            f"({who}), the speaker leans slightly forward with one hand half raised, "
            "listeners turned toward the speaker, arms relaxed with gesture space, "
            "all faces clearly visible and distinct"
        )
    if ptype == PERF_ACTION_WALK_NO_DIALOGUE:
        return (
            "medium full shot, knees-up framing matching the first frame, face about fifteen to twenty percent of frame height, "
            "subject size unchanged, the character stands at the mid-ground mark facing the camera, "
            "weight balanced, one foot slightly lifted ready to take a short step in place, arms relaxed at the sides, "
            "clear space around the body for stepping on the spot, single person, one face only"
        )
    if ptype == PERF_ACTION_TURN_NO_DIALOGUE:
        return (
            "medium full shot, knees-up framing, the character stands in place with the body angled half away, "
            "head starting to turn, arms relaxed at the sides, clear space around the body for the pivot, "
            "single person, one face only"
        )
    if ptype == PERF_ACTION_STAND_SIT_NO_DIALOGUE:
        return (
            "medium full shot, knees-up framing matching the first frame, face about fifteen to twenty percent of frame height, "
            "the character is already settled in a stable seated or standing pose at the center mark, "
            "shoulders relaxed, hands resting naturally on the thighs or at the sides, "
            "top of head well inside the frame, generous headroom, single person, one face only"
        )
    if ptype == PERF_REACTION_SILENT:
        return "head and shoulders, listener facing toward the speaker, attentive posture, lips gently closed"
    return (
        "medium shot, body caught mid-action at the start of the move, weight shifted, "
        "one arm half raised, clear space around the body for the follow-through motion"
    )


def _default_end_pose(ptype: str, layout: str = "") -> str:
    if ptype == PERF_ACTION_WALK_NO_DIALOGUE:
        return (
            "from 1.5s to 3.0s the character stands completely still after two short steps in place, both feet planted flat at the same mark, "
            "no more stepping, body and face still facing the camera at the same distance from the camera, "
            "arms relaxed, face about fifteen to twenty-five percent of frame height, "
            "framing and subject scale match the first frame, knees-up framing, subject size unchanged"
        )
    if ptype == PERF_ACTION_TURN_NO_DIALOGUE:
        return (
            "the character has completed the turn and now faces the new direction, body squared, arms relaxed, "
            "staying at the same position in frame"
        )
    if ptype == PERF_ACTION_STAND_SIT_NO_DIALOGUE:
        return (
            "the character holds the same seated or standing posture at the same mark, "
            "only small natural upper-body and hand micro movements, arms relaxed, "
            "framing and subject scale match the first frame, subject size unchanged"
        )
    return ""


def _default_scene_need(ptype: str) -> str:
    if ptype == PERF_ACTION_WALK_NO_DIALOGUE:
        return "walk_in"
    if ptype == PERF_ACTION_TURN_NO_DIALOGUE:
        return "turn_around"
    if ptype == PERF_ACTION_STAND_SIT_NO_DIALOGUE:
        return "stand_up_sit_down"
    return ""


def _default_body_motion(ptype: str) -> str:
    if ptype == PERF_DIALOGUE_CLOSEUP:
        return (
            "subtle breathing, natural blinking and small eye movement, slight head micro-turns, "
            "lips moving naturally in sync with speech"
        )
    if ptype == PERF_DIALOGUE_SMALL_ACTION:
        return (
            "0-1.5s the speaker leans slightly forward and raises one hand in a small gesture; "
            "1.5-3s lowers the hand slowly; natural blinking throughout, lips moving in sync with speech"
        )
    if ptype == PERF_MULTI_DIALOGUE_SMALL_ACTION:
        return (
            "0-1.5s the speaker leans forward and gestures with one raised hand toward the listener; "
            "1.5-3s settles back; listeners stay still with closed mouths, blink naturally, "
            "nod slightly, eyes on the speaker"
        )
    if ptype == PERF_ACTION_WALK_NO_DIALOGUE:
        return (
            "0-1.5s the character faces the camera and takes exactly two short steps in place on the spot, lifting each foot slightly in turn; "
            "1.5-3.0s both feet planted flat and the body stands completely still, not stepping any more, "
            "no sway, arms relaxed at the sides until the end, staying at the same mark and the same distance from the camera, "
            "framing and subject scale match the first frame, knees-up framing, subject size unchanged, "
            "face stays facing the camera, anatomically correct legs and hands; no lip movement"
        )
    if ptype == PERF_ACTION_TURN_NO_DIALOGUE:
        return (
            "0-2s the character turns around in place with a natural pivot of shoulders, hips and feet, "
            "arms relaxed, ending facing the new direction, anatomically correct limbs; no lip movement"
        )
    if ptype == PERF_ACTION_STAND_SIT_NO_DIALOGUE:
        return (
            "0-2.5s the character is already seated steadily or already standing settled and holds the same posture and the same body height, "
            "relaxes the shoulders, leans slightly forward, makes small hand adjustments on the thighs or at the sides, "
            "subtle breathing and small natural eye movement, feet stay still; "
            "head stays inside the frame, framing and subject scale match the first frame, "
            "anatomically correct hands and limbs; no lip movement"
        )
    if ptype == PERF_REACTION_SILENT:
        return (
            "listener holds eye line on the speaker, blinks naturally, a slight nod, "
            "subtle brow shift and small shoulder movement"
        )
    return (
        "0-2s the character rises and turns 45 degrees, takes one step; the upper body follows smoothly, "
        "one clear continuous motion from start to finish"
    )


def _default_camera_motion(ptype: str, shot: dict) -> str:
    # H3 会把任何 "push-in / zoom / pan / dolly / camera move" 措辞执行成强运镜
    # （实测 5 秒内人脸放大 2~2.5 倍，多人镜头两侧听者被推出画面）。
    # 全表演类型统一只用这一句固定机位词，不再生成任何推拉摇移描述。
    return "static locked-off camera, fixed shot, no camera movement"


# ───────────────────────── 归一化（写入 shot） ─────────────────────────


def normalize_performance(shot: dict | None) -> dict:
    """按 performance_type 补齐/约束全部表演字段（原地修改并返回同一个 dict）。"""
    if not isinstance(shot, dict):
        return {}
    sh = shot
    explicit = str(sh.get("performance_type") or "").strip()
    sh["performance_type_explicit"] = explicit in PERFORMANCE_TYPES
    ptype = explicit if explicit in PERFORMANCE_TYPES else infer_performance_type(sh)
    sh["performance_type"] = ptype

    # 走位镜头（walk/turn/stand_sit）：不锁口型、不带同屏对白。
    # dialogue_walk 默认拆镜：若模型同时写了台词，降级为画外音（dialogue_mode=offscreen_voiceover），
    # 不做「长台词 + 全身走远」的同镜口型。
    if ptype in WALK_TYPES:
        spoken = str(sh.get("dialogue") or "").strip()
        if spoken:
            if not str(sh.get("voiceover_text") or "").strip():
                sh["voiceover_text"] = spoken
            sh["dialogue_walk_demoted_to_voiceover"] = True
            sh["dialogue"] = ""
        sh["speakers"] = []
        sh["listeners"] = []

    cast = _cast(sh)
    speakers = _speaker_names(sh)
    # 多人镜头：只有一个说话人（切片阶段已按说话人拆镜）；无台词则没有说话人
    if ptype in (PERF_REACTION_SILENT,) + ACTION_TYPES:
        speakers = speakers if str(sh.get("speaker") or "").strip() and ptype not in WALK_TYPES else []
    if ptype in WALK_TYPES:
        speakers = []
    sh["speakers"] = speakers
    listeners = sh.get("listeners")
    if isinstance(listeners, str):
        listeners = [listeners]
    clean_listeners: list[str] = []
    if isinstance(listeners, list):
        clean_listeners = [str(x).strip() for x in listeners if str(x).strip()]
    if not clean_listeners:
        clean_listeners = [c for c in cast if c not in speakers]
        if not has_dialogue(sh):
            clean_listeners = []
    # 无口型动作/走位镜头说话人/听者一律为空（画外音不对口型，不存在同屏听者约束）
    if ptype in ACTION_TYPES:
        clean_listeners = []
    sh["listeners"] = clean_listeners

    needs_lipsync = bool(ptype in LIPSYNC_TYPES and has_dialogue(sh) and speakers)
    sh["needs_lipsync"] = needs_lipsync
    target: str | None = None
    if needs_lipsync:
        target = speakers[0] if len(speakers) == 1 else None
        if target is None and len(speakers) > 1:
            # 不允许同镜多人同时动嘴：以显式 speaker 为准
            explicit_spk = str(sh.get("speaker") or "").strip()
            target = explicit_spk or speakers[0]
    sh["lipsync_target"] = target
    # 同时记录可追溯的 face_id（若已绑定）
    fid = ""
    if target:
        cast_all = cast
        face_ids = sh.get("face_ids") if isinstance(sh.get("face_ids"), list) else []
        if target in cast_all:
            i = cast_all.index(target)
            if i < len(face_ids) and face_ids[i] and face_ids[i] != "MISSING":
                fid = str(face_ids[i])
        if not fid:
            fid = str(sh.get("face_id") or "")
    sh["lipsync_target_face_id"] = fid or None

    # gesture_level 按类型夹档
    allowed = GESTURE_ALLOWED.get(ptype, GESTURE_LEVELS)
    g = str(sh.get("gesture_level") or "").strip()
    if g not in GESTURE_LEVELS:
        g = DEFAULT_GESTURE.get(ptype, "micro")
    if g not in allowed:
        # 取允许档位里最接近且不超过的
        order = {x: i for i, x in enumerate(GESTURE_LEVELS)}
        allowed_sorted = sorted(allowed, key=lambda x: order.get(x, 0))
        g = allowed_sorted[-1] if order.get(g, 0) >= order.get(allowed_sorted[-1], 0) else allowed_sorted[0]
    sh["gesture_level"] = g

    # 多人/单人构图站位
    layout = str(sh.get("composition_layout") or "").strip()
    if not layout:
        layout = _default_composition_layout(cast)
    sh["composition_layout"] = layout

    # —— 走位字段：scene_need / shot_size / dialogue_mode / end_pose_en / continuity / audio_policy ——
    scene_need = str(sh.get("scene_need") or "").strip()
    if scene_need not in SCENE_NEEDS:
        scene_need = _default_scene_need(ptype)
    sh["scene_need"] = scene_need

    shot_size = str(sh.get("shot_size") or "").strip()
    if shot_size not in SHOT_SIZES:
        if ptype in WALK_TYPES:
            # 默认中全景（脸占屏 15-25%），不再默认全景小脸一路走到特写
            shot_size = "medium_full"
        else:
            # 非走位镜头沿用旧口径：由 framing 推断，无则留空
            shot_size = ""
    if ptype in WALK_TYPES:
        # 走路/转身/起坐镜头固定中全景或全景，避免全身被裁
        if str(sh.get("framing") or "").strip() in ("", "近景", "中近景", "特写", "中景"):
            sh["framing"] = "全景" if shot_size == "full_body" else "中全景"
    elif shot_size:
        sh["shot_size"] = shot_size
    if shot_size:
        sh["shot_size"] = shot_size

    # 英文动作字段（Flux 首帧起势 / H3 时间轴动作 / 独立运镜）
    if not _ascii_ok(sh.get("start_pose_en") or ""):
        sh["start_pose_en"] = _default_start_pose(ptype, cast, layout)
    if not _ascii_ok(sh.get("body_motion_en") or ""):
        sh["body_motion_en"] = _default_body_motion(ptype)
    # 保留原始运镜字段（camera_motion_en/camera_complexity/needs_camera_motion/camera_purpose/camera_start_end）
    # 不在切片阶段强行擦成 static；本地 H3 渲染时由 h3_prompt.py 保护固定/微推拉，复杂运镜路由给支持运镜的 API
    from app.video.camera import normalize_camera_fields
    sh.update(normalize_camera_fields(sh))
    if not _ascii_ok(sh.get("camera_motion_en") or ""):
        sh["camera_motion_en"] = _default_camera_motion(ptype, sh)
    if ptype in WALK_TYPES:
        try:
            _sec = float(sh.get("target_sec") or 0)
        except (TypeError, ValueError):
            _sec = 0.0
        if _sec <= 0 or _sec > 4.0:
            sh["target_sec"] = 4.0 if _sec > 4.0 else 3.0
        elif _sec < 2.0:
            sh["target_sec"] = 2.0
        if not _ascii_ok(sh.get("end_pose_en") or ""):
            sh["end_pose_en"] = _default_end_pose(ptype, layout)
    elif not _ascii_ok(sh.get("end_pose_en") or ""):
        sh["end_pose_en"] = _default_end_pose(ptype, layout)

    # dialogue_mode：有钉扎口型=on_screen；无口型带画外音=offscreen_voiceover；否则 none
    dm = str(sh.get("dialogue_mode") or "").strip()
    if needs_lipsync:
        dm = "on_screen"
    elif ptype in (WALK_TYPES + (PERF_ACTION_NO_DIALOGUE, PERF_REACTION_SILENT)):
        vo = bool(str(sh.get("voiceover_text") or sh.get("dialogue") or "").strip())
        if dm not in DIALOGUE_MODES:
            dm = "offscreen_voiceover" if vo else "none"
        if dm == "offscreen_voiceover" and not vo:
            dm = "none"
    else:
        dm = dm if dm in DIALOGUE_MODES else ("on_screen" if has_dialogue(sh) else "none")
    sh["dialogue_mode"] = dm

    # audio_policy：有钉扎保留 fitted.wav；无钉扎一律丢弃 H3 自生成音轨
    if needs_lipsync:
        ap = AUDIO_POLICY_PINNED
    else:
        ap = str(sh.get("audio_policy") or "").strip()
        if ap not in AUDIO_POLICIES or ap == AUDIO_POLICY_PINNED:
            has_vo = bool(str(sh.get("voiceover_text") or sh.get("dialogue") or "").strip())
            has_amb = bool(str(sh.get("ambient_sfx") or sh.get("ambient_sound") or "").strip())
            if has_vo:
                ap = "discard_h3_mux_fitted_voiceover"
            elif has_amb:
                ap = "discard_h3_mux_ambient_bgm"
            else:
                ap = "discard_h3_mux_silence"
    sh["audio_policy"] = ap
    _steps, _tier = step_tier_for_shot(sh)
    sh["h3_steps"] = _steps
    sh["step_tier"] = _tier

    # continuity：同场景方向/上下镜衔接/站位匹配，保证走位跨镜不跳变
    cont = sh.get("continuity")
    cont = dict(cont) if isinstance(cont, dict) else {}
    sd = str(cont.get("screen_direction") or "").strip()
    if not sd:
        sd = {
            "walk_in": "toward_center",
            "walk_out": "away_from_center",
            "cross_screen": "left_to_right",
            "turn_around": "in_place",
            "stand_up_sit_down": "in_place",
            "multi_blocking": "left_to_right",
        }.get(scene_need, "in_place")
    for k, dv in (
        ("screen_direction", sd),
        ("from_shot", ""),
        ("to_shot", ""),
        ("position_match", ""),
    ):
        v = str(cont.get(k) or "").strip()
        cont[k] = v or dv
    sh["continuity"] = cont

    if "ambient_sfx" not in sh:
        sh["ambient_sfx"] = str(sh.get("ambient_sound") or "")
    # 两段式情绪/表情转折（如 0-1.8s 屏息专注 → 1.8-4.2s 惊喜大笑）：规范化保留
    phases = normalize_emotion_phases(sh.get("emotion_phases"))
    if phases:
        sh["emotion_phases"] = phases
    elif "emotion_phases" in sh:
        sh["emotion_phases"] = []
    return sh


def step_tier_for_shot(shot: dict | None) -> tuple[int, str]:
    """Return (h3_steps, step_tier): 统一 8 步质量档（全类型，不再分 4 步 turbo）。"""
    sh = dict(shot or {})
    ptype = str(sh.get("performance_type") or "").strip()
    if ptype not in DEFAULT_STEPS:
        ptype = infer_performance_type(sh)
    steps = int(DEFAULT_STEPS.get(ptype, 8))
    return (8, "quality_8") if steps >= 8 else (4, "turbo_4")


def steps_for_shot(shot: dict | None) -> int:
    return step_tier_for_shot(shot)[0]


def pin_for_shot(shot: dict | None) -> bool:
    """是否对 TTS 音频做口型钉扎。无台词动作/反应镜头不钉。"""
    sh = normalize_performance(dict(shot or {})) if shot else {}
    return bool(sh.get("needs_lipsync"))


def force_closeup_for_shot(shot: dict | None) -> bool:
    ptype = str((shot or {}).get("performance_type") or "").strip() or infer_performance_type(shot)
    return ptype == PERF_DIALOGUE_CLOSEUP


# ───────────────────────── 英文提示词片段 ─────────────────────────


def composition_layout_en(layout: str) -> str:
    """把 `left:老年男, center:青年男, right:女` 这类站位翻成 Flux 可吃的英文。

    Flux prompt 禁止中文，只保留位置关系：左/中/右各一个人、彼此分开、脸清晰不粘连。
    """
    raw = str(layout or "").strip()
    if not raw:
        return ""
    slots: list[str] = []
    for part in re.split(r"[,;，；]", raw):
        part = part.strip()
        if not part:
            continue
        key = re.split(r"[:：]", part, 1)[0].strip().lower()
        if key in {"left", "center", "centre", "right", "front", "back", "mid"}:
            slots.append(key)
    # 去重保序
    seen: set[str] = set()
    ordered: list[str] = []
    for s in slots:
        if s not in seen:
            seen.add(s)
            ordered.append(s)
    if not ordered:
        return ""
    pos_map = {"left": "on the left", "center": "in the center", "centre": "in the center",
               "right": "on the right", "front": "in the foreground", "back": "in the background",
               "mid": "in the middle"}
    phrases = [f"one person {pos_map.get(s, s)}" for s in ordered]
    n = len(phrases)
    return (
        f"{n} people in the same frame, clearly separated positions: "
        + ", ".join(phrases)
        + ", each person with a distinct face, no merged faces, same lighting and same scene"
    )


def start_pose_clause(shot: dict | None) -> str:
    sh = normalize_performance(dict(shot or {})) if shot else {}
    bits: list[str] = []
    pose = str(sh.get("start_pose_en") or "").strip()
    if _ascii_ok(pose):
        bits.append(pose)
    if sh.get("performance_type") in MULTI_TYPES or len(_cast(sh)) > 1:
        layout_en = composition_layout_en(str(sh.get("composition_layout") or ""))
        if layout_en:
            bits.append(layout_en)
        spk = str((sh.get("speakers") or [""])[0] if sh.get("speakers") else "").strip()
        if spk:
            bits.append(
                f"the speaker ({spk}) leans slightly forward and starts to gesture, "
                "listeners turn their heads and look at the speaker, mouths closed"
            )
    return ", ".join(b for b in bits if b)


def listeners_clause_en(shot: dict | None, labels: dict[str, str] | None = None) -> str:
    sh = shot or {}
    listeners = sh.get("listeners") or []
    if isinstance(listeners, str):
        listeners = [listeners]
    if not listeners:
        return ""
    lab = labels or {}
    names = ", ".join(str(lab.get(x) or x) for x in listeners if str(x).strip())
    who = names or "the listeners"
    return (
        f"{who}: closed mouth, silent, looking at the speaker, blinking naturally, "
        "subtle nod, small eye movement, slight shoulder movement, no lip movement"
    )


def gesture_clause_en(shot: dict | None) -> str:
    ptype = str((shot or {}).get("performance_type") or "").strip()
    if ptype == PERF_DIALOGUE_SMALL_ACTION:
        return (
            "the speaker makes small natural upper-body gestures such as leaning slightly forward, "
            "raising one hand, pointing at the screen, pushing up glasses, open palm or tapping the table"
        )
    if ptype == PERF_MULTI_DIALOGUE_SMALL_ACTION:
        return (
            "only the speaker makes small upper-body gestures such as leaning forward, raising one hand, "
            "pointing or tapping the table; listeners stay still with closed mouths looking at the speaker"
        )
    if ptype == PERF_ACTION_NO_DIALOGUE:
        return (
            "one clear continuous body action such as standing up, turning around, taking one or two steps, "
            "or handing over a document; anatomically correct hands and limbs"
        )
    if ptype == PERF_ACTION_WALK_NO_DIALOGUE:
        return (
            "one clear continuous walking action along a floor path, one to two natural steps, "
            "arms swinging gently, anatomically correct legs, feet and hands, no lip movement"
        )
    if ptype == PERF_ACTION_TURN_NO_DIALOGUE:
        return (
            "one clear continuous turn in place, natural pivot of shoulders and hips, "
            "anatomically correct limbs and hands, no lip movement"
        )
    if ptype == PERF_ACTION_STAND_SIT_NO_DIALOGUE:
        return (
            "small natural seated or standing micro movements only, such as a slight lean forward, small hand adjustment, "
            "relaxed shoulders, natural breathing and subtle eye movement, anatomically correct hands and limbs, no lip movement"
        )
    if ptype == PERF_DIALOGUE_CLOSEUP:
        return "only subtle micro-expressions, blinking, light nodding, slight head turn and breathing; no big body movement"
    return "natural eye movement, subtle brow expression, slight nod and small shoulder movement, lips closed"


PERFORMANCE_PROMPT_RULES = f"""【表演分级与人物动作（强制，禁止把人拍成静态人偶）】
短剧必须有全身走路/走位场景，不能只做坐着说话；但走位必须拆成独立无口型动作镜头。
每个镜头必须输出以下字段：
- performance_type：八选一
  · dialogue_closeup：特写/近景说话，只允许微表情、眨眼、点头、轻微转头、呼吸；禁止起身、走远、大挥手、转身背对；口型优先，强固定机位。
  · dialogue_small_action：中近景/中景说话 + 稍大上半身动作（前倾、抬手、指屏幕、推眼镜、摊手、拍桌、转身45°、起立一半）；脸占屏约 30%-50%，不要强锁满脸特写；固定机位。
  · multi_dialogue_small_action：多人同框中景/中全景；只允许一个人说话，说话人有上半身前倾/抬手/指/摊手/拍桌；听者闭嘴看向说话人，只做眨眼、轻点头、微皱眉、肩部微动；禁止多人同时大动作、起身走远、复杂手部操作；多人同时说话必须拆正反打或画外音。
  · reaction_silent：无台词反应镜头，允许眼神、眉毛、点头、肩部，不锁口型。
  · action_no_dialogue：无台词动作镜头，允许起身、转身、递文件等；时长 2-4 秒，单一动作；可用画外音台词；不锁口型。
  · action_walk_no_dialogue：无台词走路/走位镜头（walk_in / walk_out / cross_screen / multi_blocking）；全身入画，只走 1-2 步，2-4 秒，固定机位。
  · action_turn_no_dialogue：无台词转身镜头（turn_around）；原地转身，2-4 秒，固定机位。
  · action_stand_sit_no_dialogue：无台词坐姿/站姿状态镜头（stand_up_sit_down）；人物已坐稳或已站定，只做小幅自然微动作（轻前倾、手部微调、呼吸），不做坐下/起身过渡；2-4 秒，固定机位，可用画外音。
- scene_need：walk_in / walk_out / cross_screen / stand_up_sit_down / turn_around / multi_blocking（走位镜头必填，其余留空）
- shot_size：full_body / medium_full（走路镜头固定中全景或全景：full_body=全景全身，medium_full=中全景膝上）
- gesture_level：none / micro / medium / full_body
- needs_lipsync：true/false（只有含说话人的镜头为 true；reaction_silent / 所有 action_* 走位镜头为 false）
- dialogue_mode：none / offscreen_voiceover（走位镜头只允许画外音，禁止同屏对白口型）
- lipsync_target：单人角色名或 null（多人镜头只填说话人；无口型镜头填 null）
- speakers：说话人角色名列表；listeners：同框但闭嘴的角色名列表
- composition_layout：多人左中右/前后站位，如 "left:老年男, center:青年男, right:女"
- start_pose_en：纯英文，首帧起始姿态（走位镜头画起步姿态：准备迈步/侧身准备转；坐姿/站姿状态镜头直接画已坐稳或已站定的稳定姿态）
- end_pose_en：纯英文，尾帧到达姿态（走位镜头必填：迈出两步后的站定姿态/转完身朝向；坐姿/站姿状态镜头保持同一姿态与景别，不做起身/坐下过渡）
- body_motion_en：纯英文，带时间轴的人物连续动作，如 "0-1.5s center man leans forward and raises right hand pointing at screen, 1.5-3s lowers hand; listeners blink and nod slightly"
- camera_motion_en / camera_complexity / needs_camera_motion / camera_purpose / camera_start_end：按镜头叙事需要保留真实运镜描述，不要强行写成 static（本地 H3 渲染层会自动保护为固定/极轻推拉，复杂运镜由路由派给支持 camera_modes 的 API 或纯本地降级拆镜）
- continuity：走位镜头必填对象 {{"screen_direction":"left_to_right|right_to_left|toward_center|away_from_center|in_place","from_shot":"上一镜 id 或空","to_shot":"下一镜 id 或空","position_match":"与上/下镜的站位衔接说明"}}
- audio_policy：走位/无口型镜头写 discard_h3_mux_fitted_voiceover 或 discard_h3_mux_ambient_bgm 或 discard_h3_mux_silence（丢弃 H3 自生成音轨）；说话镜头由后端写 pinned_fitted
- action_desc_en：仍保留，纯英文，给 Flux 生成首帧静态画面（含构图/景别/服装/环境）
- ambient_sfx：环境音

硬规则：
- dialogue_walk 默认拆镜：禁止「长台词 + 全身走远」同镜；台词另拆说话近景/中景，走位镜头用画外音或环境音。
- 走位默认拆镜：中全景走 1-2 步停住（脸占屏 15-25%）→ 中景到达/停住 → 特写说话/反应（有台词才 4 步 + 钉扎）。禁止一条长镜头从全景一路走到大特写。
- 走路/转身/坐站状态镜头固定中全景/全景、static locked-off，禁 push-in/zoom/pan/dolly/follow，也禁 walk toward camera / continuous approach；时长 2-4 秒。
- 实测 H3 在 3 秒内无法稳定完成完整“站→坐 / 坐→站”垂直位移（会头顶出画、脸高翻倍或拉成特写）：action_stand_sit_no_dialogue 一律按“已坐稳/已站定”的稳定状态镜头设计，只做小幅自然微动作 + 画外音，禁止写俯身撑膝后站起、从站立缓缓坐下等整段起坐过渡。
- 走位 prompt 必须写清：takes two short steps sideways toward screen-left while keeping the same distance from the camera, stops at mid-ground, full body remains in frame, static locked-off medium-wide camera, no camera movement, no zoom；并给出 start_pose_en / end_pose_en 约束起终点。禁止写 takes two steps forward / 向前走（会被 H3 理解成朝镜头推近）。
- Flux 首帧按起步姿态画：脸占屏 ≥15-20%，全身/中全景留步行动空间；同场景固定 BG/光位，face_id/服装锁定。
- 禁止生成没有台词也无新动作推进的冗余过渡镜头。
- body_motion_en / start_pose_en / end_pose_en / action_desc_en 中严禁出现数字、百分比、时间/倒计时/时钟、文字/字幕、warning/error/alert 界面、UI/HUD/overlay、progress bar、代码/日志/数据流；这些由后期叠加。
- 中景写 medium shot / upper body；多人镜头写清 composition_layout，每个角色站位分开、脸清晰不粘连；单人写 single person, one face only。
- dialogue_closeup / dialogue_small_action / reaction_silent 优先 4 步 turbo；仅多人同框（multi_dialogue_small_action）或复杂/大动作/走位镜头才用 8 步（后端自动决定，无需你填写）。"""


def split_walk_progression(shot: dict | None) -> list[dict]:
    """走位镜头默认拆镜：中全景走 1-2 步停住 → 中景到达/停住 → 特写说话/反应。

    规则（硬约束）：
    - 不允许一条长镜头从全景一路走到特写；
    - 走位镜头本身固定中全景/全景、2-4 秒、只做单一动作、不锁口型；
    - 台词另拆 dialogue_closeup（4 步 + 钉扎），不在走位镜头上做同屏口型；
    - 无台词时只拆「走位 + 到达中景」两镜。
    """
    sh = dict(shot or {})
    if sh.get("walk_progression_split"):
        return [sh]
    ptype = str(sh.get("performance_type") or "").strip()
    scene_need = str(sh.get("scene_need") or "").strip()
    if ptype not in WALK_TYPES and scene_need not in ("walk_in", "walk_out", "cross_screen", "turn_around", "stand_up_sit_down", "multi_blocking"):
        return [sh]
    if ptype and ptype not in WALK_TYPES:
        # 显式非走位类型（如对话镜）不强行拆
        return [sh]
    # 起坐状态镜头按“已坐稳/已站定”稳定构图出片，不再套走路拆镜/走路动作模板
    if scene_need == "stand_up_sit_down":
        return [sh]
    if ptype not in WALK_TYPES:
        ptype = {
            "walk_in": PERF_ACTION_WALK_NO_DIALOGUE,
            "walk_out": PERF_ACTION_WALK_NO_DIALOGUE,
            "cross_screen": PERF_ACTION_WALK_NO_DIALOGUE,
            "multi_blocking": PERF_ACTION_WALK_NO_DIALOGUE,
            "turn_around": PERF_ACTION_TURN_NO_DIALOGUE,
            "stand_up_sit_down": PERF_ACTION_STAND_SIT_NO_DIALOGUE,
        }.get(scene_need, PERF_ACTION_WALK_NO_DIALOGUE)

    cast = _cast(sh)
    layout = str(sh.get("composition_layout") or "").strip() or _default_composition_layout(cast)
    sid = str(sh.get("shot_id") or "").strip()
    base_id = sid or "WALK"
    dialogue = str(sh.get("dialogue") or "").strip()
    voiceover = str(sh.get("voiceover_text") or "").strip()
    # 一律用同一距离的原地/小步动作：朝镜头「向前走」会被 H3 放大成推近（头部出画+掉身份），
    # 「sideways 横走」会让 H3 把人物转成侧面并左右摆动（实测 0/72 帧检出人脸）。
    direction = {
        "walk_in": "in place on the spot facing the camera",
        "walk_out": "in place on the spot facing the camera",
        "cross_screen": "in place on the spot facing the camera",
        "multi_blocking": "in place on the spot facing the camera",
        "turn_around": "turning in place",
        "stand_up_sit_down": "holding a steady seated or standing posture in place",
    }.get(scene_need, "in place")
    try:
        sec = float(sh.get("target_sec") or 3.0)
    except (TypeError, ValueError):
        sec = 3.0
    sec = max(2.0, min(4.0, sec))

    # —— 镜 1：中全景走 1-2 步停住（不锁口型，2-4 秒） ——
    walk = dict(sh)
    walk["performance_type"] = ptype
    walk["scene_need"] = scene_need or _default_scene_need(ptype)
    # 默认中全景（脸 15-25%）；全景小脸一路走会掉身份，除非显式要求保留 full_body
    walk["shot_size"] = "full_body" if (str(sh.get("shot_size") or "").strip() == "full_body" and sh.get("keep_full_body")) else "medium_full"
    walk["framing"] = "全景" if walk["shot_size"] == "full_body" else "中全景"
    walk["target_sec"] = round(sec, 2)
    walk["dialogue"] = ""
    walk["speakers"] = []
    walk["listeners"] = []
    walk["needs_lipsync"] = False
    walk["lipsync_target"] = None
    walk["voiceover_text"] = voiceover
    walk["dialogue_mode"] = "offscreen_voiceover" if voiceover else "none"
    if not _ascii_ok(walk.get("start_pose_en") or ""):
        walk["start_pose_en"] = _default_start_pose(ptype, cast, layout)
    walk["body_motion_en"] = (
        f"0-1.5s the character faces the camera and takes exactly two short steps {direction}, lifting each foot slightly in turn; "
        "1.5-3.0s both feet planted flat and the body stands completely still, not stepping any more, no sway, "
        "staying at the same mark and the same distance from the camera, face stays facing the camera, "
        "framing and subject scale match the first frame, knees-up framing, subject size unchanged, "
        "arms relaxed at the sides, anatomically correct legs and hands; no lip movement"
    )
    walk["end_pose_en"] = (
        "from 1.5s to 3.0s the character stands completely still after two short steps in place, both feet planted flat at the same mark, "
        "no more stepping, body and face still facing the camera at the same distance from the camera, "
        "arms relaxed, face about fifteen to twenty-five percent of frame height, "
        "framing and subject scale match the first frame, knees-up framing, subject size unchanged"
    )
    walk["camera_motion_en"] = _default_camera_motion(ptype, walk)
    walk["shot_id"] = f"{base_id}_walk" if sid else f"{base_id}_walk"
    walk["walk_stage"] = "walk"
    walk["walk_progression_split"] = True
    cont0 = dict(walk.get("continuity") or {}) if isinstance(walk.get("continuity"), dict) else {}
    # screen_direction 留给 normalize_performance 按 scene_need 自动补（walk_in=toward_center 等）
    cont0.pop("screen_direction", None) if not str(cont0.get("screen_direction") or "").strip() else None
    walk["continuity"] = cont0
    pieces = [walk]

    # —— 镜 2：中景到达/停住（无口型反应） ——
    arr = dict(sh)
    arr["performance_type"] = PERF_REACTION_SILENT
    arr["scene_need"] = ""
    arr["shot_size"] = ""
    arr["framing"] = "中景"
    arr["target_sec"] = 3.0
    arr["dialogue"] = ""
    arr["speakers"] = []
    arr["listeners"] = []
    arr["needs_lipsync"] = False
    arr["lipsync_target"] = None
    arr["gesture_level"] = "micro"
    arr["start_pose_en"] = (
        f"medium shot, waist-up framing, the character has arrived at mid-ground and stands still facing the camera, "
        "same distance from the camera as the walk shot, relaxed posture, face clearly visible, single person, one face only"
    )
    arr["end_pose_en"] = ""
    arr["body_motion_en"] = (
        "the character holds position at the arrival mark, natural breathing, blinks naturally, "
        "small eye movement and a slight nod; lips stay closed, no lip movement"
    )
    arr["camera_motion_en"] = _default_camera_motion(PERF_REACTION_SILENT, arr)
    arr["action_desc_en"] = (
        "medium shot, waist-up framing, the character pauses at the arrival mark in the same location with the same lighting, "
        "relaxed standing posture, face clearly visible, single person, one face only"
    )
    arr["shot_id"] = f"{base_id}_arrive"
    arr["walk_stage"] = "arrive"
    arr["walk_progression_split"] = True
    arr["dialogue_mode"] = "none"
    arr["audio_policy"] = "discard_h3_mux_ambient_bgm"
    cont1 = dict(cont0)
    cont1["from_shot"] = walk["shot_id"]
    cont1["position_match"] = "same floor mark reached at the end of the walk shot, same framing direction"
    arr["continuity"] = cont1
    pieces.append(arr)

    # —— 镜 3：特写说话/反应（仅原始镜头有台词时） ——
    if dialogue:
        talk = dict(sh)
        talk["performance_type"] = PERF_DIALOGUE_CLOSEUP
        talk["scene_need"] = ""
        talk["shot_size"] = ""
        talk["framing"] = "特写"
        talk["dialogue"] = dialogue
        talk["voiceover_text"] = ""
        talk["speakers"] = list(sh.get("speakers") or ([str(sh.get("speaker") or cast[0])] if (sh.get("speaker") or cast) else []))
        talk["listeners"] = []
        talk["needs_lipsync"] = True
        talk["lipsync_target"] = talk["speakers"][0] if talk["speakers"] else None
        talk["gesture_level"] = "micro"
        talk["target_sec"] = 5.0
        talk["start_pose_en"] = _default_start_pose(PERF_DIALOGUE_CLOSEUP, cast, layout)
        talk["end_pose_en"] = ""
        talk["body_motion_en"] = _default_body_motion(PERF_DIALOGUE_CLOSEUP)
        talk["camera_motion_en"] = _default_camera_motion(PERF_DIALOGUE_CLOSEUP, talk)
        talk["shot_id"] = f"{base_id}_talk"
        talk["walk_stage"] = "talk"
        talk["walk_progression_split"] = True
        talk["dialogue_mode"] = "on_screen"
        talk["audio_policy"] = AUDIO_POLICY_PINNED
        talk["action_desc_en"] = (
            f"close-up, head and shoulders framing, {', '.join(cast) or 'the character'} speaks in the same location "
            "with the same lighting, face clearly visible, single person, one face only"
        )
        cont2 = dict(cont0)
        cont2["from_shot"] = arr["shot_id"]
        cont2["position_match"] = "same character at the arrival mark, closer framing for dialogue"
        talk["continuity"] = cont2
        arr["continuity"] = {**cont1, "to_shot": talk["shot_id"]}
        walk["continuity"] = {**cont0, "to_shot": arr["shot_id"]}
        pieces.append(talk)
    else:
        walk["continuity"] = {**cont0, "to_shot": arr["shot_id"]}
    return pieces


def performance_summary(shot: dict | None) -> dict:
    """压成可进 clip.meta 的短摘要。"""
    sh = normalize_performance(dict(shot or {})) if shot else {}
    return {
        "performance_type": sh.get("performance_type"),
        "gesture_level": sh.get("gesture_level"),
        "needs_lipsync": sh.get("needs_lipsync"),
        "lipsync_target": sh.get("lipsync_target"),
        "speakers": list(sh.get("speakers") or []),
        "listeners": list(sh.get("listeners") or []),
        "composition_layout": sh.get("composition_layout") or "",
        "steps": steps_for_shot(sh),
        "pin_audio": pin_for_shot(sh),
        "scene_need": sh.get("scene_need") or "",
        "shot_size": sh.get("shot_size") or "",
        "dialogue_mode": sh.get("dialogue_mode") or "",
        "audio_policy": sh.get("audio_policy") or "",
        "continuity": sh.get("continuity") or {},
    }

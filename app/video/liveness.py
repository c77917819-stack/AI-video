"""镜头「活人感」：眨眼、眼球运动、微表情，以及情绪对应的眼/面部肌肉状态。

问题从哪来
----------
SC01_01 的成片三项硬指标都过了（身份 0.891、脸高 77%、口型显著），但肉眼一看
就是「眼神呆滞、不眨眼」——像一张会张嘴的蜡像。

原因是两处提示词都只说「静态正确」：
  * H3 的视频提示词只说「嘴唇开合」，没提眼睛该动，模型就让眼睛定住了；
  * Flux 的首帧提示词只说长相和构图，没描述眼神和面部肌肉，出图本身就没戏。

眼周是观众判断「活没活」的第一区域。人脸占屏 77% 时，眼睛占的像素比整张嘴
还多；眼睛一动不动，其它做得再好也白搭。

这个模块把「活人感」拆成两组词：
  * 视频侧 `VIDEO_LIVENESS`：眨眼、眼球移动、微表情——H3 需要的是「动」的指令；
  * 图像侧 `IMAGE_LIVENESS`：静帧不可能「眨眼」，但可以要求瞳孔高光、眼睑纹理、
    面部肌肉的微张力，让这张图看起来是「刚眨完眼、正要说下一句」而不是蜡像。

情绪则按台词/情绪字段落到具体的眼与面部肌肉描述：焦虑要「眼眶发紧、下颌收紧、
视线游移」，愤怒要「目光变硬、鼻翼张开、咬肌鼓起」——这些是 Flux 能画出来的
形体特征，不是抽象形容词。
"""

from __future__ import annotations

import re

# —— 视频侧：H3 需要「动」的指令 ——
# 中英双语，和 h3_prompt 里其它锚定保持一致（H3 的文本条件是 Qwen3-VL）。
VIDEO_LIVENESS_CLOSE = (
    "眼睛保持有神，自然眨眼，眼球有轻微转动，眼周和眉间有细微表情变化，"
    "面部肌肉有真实的微动，呼吸起伏可见，不是僵住的表情。"
    "| natural blinking throughout the shot, relaxed eye movement, lifelike gaze with "
    "focus shifts, subtle micro-expressions across the brow and cheeks, visible breathing, "
    "living face, not a frozen expression, no dead stare"
)

# 中景/远景里眼睛像素少，眨眼看不出来，只留「有活气」的一句，避免堆词稀释构图。
VIDEO_LIVENESS_FAR = (
    "表情自然有生气，身体有轻微动作。"
    "| natural living expression, subtle body movement, not stiff"
)

# —— 表演分级后的具体动作注入（不再只有「眨眼呼吸」兜底） ——
VIDEO_LIVENESS_SMALL_ACTION = (
    "说话人上半身自然连贯地做小幅动作：轻微前倾、抬手、指向、摊手或拍桌，"
    "手指数量正常不畸形；自然眨眼，嘴唇与台词同步开合。"
    "| the speaker makes small natural upper-body gestures such as leaning slightly forward, "
    "raising one hand, pointing or an open palm, anatomically correct hands, natural blinking, "
    "lips moving in sync with speech"
)

VIDEO_LIVENESS_MULTI_SPEAKER = (
    "只有说话人嘴唇开合，上半身自然前倾并配合手势；听者闭嘴沉默，目光注视说话人，"
    "自然眨眼、轻点头、小微表情，肩部微动，不要跟着动嘴。"
    "| only the speaker's lips move, the speaker leans slightly forward and gestures naturally; "
    "listeners keep their mouths closed and silent, eyes on the speaker, blinking naturally, "
    "subtle nods, small eye movement, slight shoulder movement, listeners do not move their lips"
)

VIDEO_LIVENESS_REACTION = (
    "眼神注视说话人，自然眨眼，眉毛与面部有细微反应，轻点头，肩部微动，嘴唇保持闭合。"
    "| eyes on the speaker, natural blinking, subtle brow and facial reaction, slight nod, "
    "small shoulder movement, lips gently closed"
)

VIDEO_LIVENESS_ACTION = (
    "动作从起始到完成连贯自然，肢体与手部比例正常，重心转移真实，不要僵直站立或定格。"
    "| one natural continuous body motion from start to finish, anatomically correct limbs and hands, "
    "realistic weight shift, natural posture transition, not stiff or frozen"
)

# 走位/转身/起坐镜头：全身完整入画，步伐/重心/手脚自然，固定机位不裁切。
VIDEO_LIVENESS_WALK = (
    "保持与首帧相同的膝上中全景构图和人物大小，只走一到两步或原地转身/起身，步伐、重心和手脚动作自然连贯，"
    "不要滑步，停住后保持自然站定不晃动，不对口型。"
    "| framing and subject scale match the first frame, knees-up medium-full framing, subject size unchanged, "
    "one or two natural steps or an in-place turn or stand-up, "
    "natural weight shift and footwork, anatomically correct legs, feet and hands, no sliding, "
    "after stopping hold a natural still standing pose without sway, no lip movement"
)

# 坐姿状态镜头：已坐稳的稳定姿态 + 小幅自然微动作（肯定式描述，不出现起坐过渡词）。
VIDEO_LIVENESS_SIT_STAND_SEAT = (
    "保持与首帧相同的膝上中全景构图和人物大小，人物已坐稳在椅子上，全程保持当前坐姿和同一身体高度，"
    "只做轻微前倾、手部小幅调整、肩部放松和自然呼吸等微动作，双脚保持不动，头顶全程留在画面内，不对口型。"
    "| framing and subject scale match the first frame, knees-up medium-full framing, subject size unchanged, "
    "the character is already seated steadily on a chair and holds the same seated posture and body height throughout, "
    "only small natural micro movements such as a slight lean, small hand adjustment, relaxed shoulders and breathing, "
    "feet stay still, head stays inside the frame below the top edge the whole time, no lip movement"
)

# 站姿状态镜头：已站定的稳定姿态 + 小幅自然微动作。
VIDEO_LIVENESS_SIT_STAND_STAND = (
    "保持与首帧相同的膝上中全景构图和人物大小，人物已站定在原地，全程保持当前站姿和同一身体高度，"
    "只做重心轻微调整、肩膀放松、手部小幅动作和自然呼吸等微动作，双脚站稳，头顶全程留在画面内，不对口型。"
    "| framing and subject scale match the first frame, knees-up medium-full framing, subject size unchanged, "
    "the character is already standing settled upright and holds the same standing posture and body height throughout, "
    "only small natural micro movements such as a slight weight shift, relaxed shoulders, small hand adjustment and breathing, "
    "feet stay planted, head stays inside the frame below the top edge the whole time, no lip movement"
)

VIDEO_LIVENESS_SIT_STAND = VIDEO_LIVENESS_SIT_STAND_SEAT

# —— 图像侧：静帧要「像活人」，不是「在眨眼」 ——
IMAGE_LIVENESS = (
    "lifelike eyes with clean catchlights in both irises, visible pupil and iris detail, "
    "defined eyelid creases and lower eyelid tension, subtle micro-expression in the "
    "eyebrow and cheek muscles, natural skin texture around the eyes"
)

# 情绪 → (英文表情描述, 是否算「激动」)。激动情绪的镜头额外要求更强的面部肌肉状态。
# 正则按中文剧本常见的写法覆盖，命中顺序即优先级（先匹配更具体的）。
_EMOTION_PATTERNS: list[tuple[re.Pattern[str], str, str, bool]] = [
    (
        re.compile(r"(惊恐|恐惧|害怕|畏惧|骇然|毛骨悚然)"),
        "fearful",
        "wide eyes with visible sclera, raised inner eyebrows, tense facial muscles, "
        "slightly parted lips, a trace of cold sweat on the temple",
        True,
    ),
    (
        re.compile(r"(暴怒|愤怒|恼怒|怒|愤恨|怨恨|气急)"),
        "angry",
        "hard piercing glare, eyes narrowed with tension, flared nostrils, clenched jaw "
        "with visible masseter muscle, deep frown lines between the brows",
        True,
    ),
    (
        re.compile(r"(焦虑|紧张|不安|忐忑|慌乱|惊慌|焦灼|压迫)"),
        "anxious",
        "slightly widened eyes with a restless gaze, tightened brow with faint frown lines, "
        "tense jaw and cheek muscles, lips pressed thin, a hint of strain around the eyes",
        True,
    ),
    (
        re.compile(r"(震惊|惊讶|惊愕|错愕|意外)"),
        "shocked",
        "wide open eyes, raised eyebrows, slack jaw, frozen facial muscles",
        True,
    ),
    (
        re.compile(r"(悲痛|悲伤|哀伤|心碎|痛苦|绝望|难过|落泪)"),
        "grieving",
        "glassy wet eyes, drooping eyelids, downturned mouth corners, strained facial muscles",
        True,
    ),
    (
        re.compile(r"(决绝|坚定|果决|毅然|下定决心)"),
        "determined",
        "hard focused gaze fixed on one point, tightened brow, clenched jaw, "
        "controlled facial muscles",
        True,
    ),
    (
        re.compile(r"(脆弱|无助|挣扎|委屈)"),
        "vulnerable",
        "glossy eyes, trembling lower lip, fragile expression, tense muscles around the mouth",
        True,
    ),
    (
        re.compile(r"(怀疑|猜疑|警惕|审视|狐疑|疑虑|质疑)"),
        "suspicious",
        "slightly narrowed eyes, one brow subtly raised, probing sidelong gaze, "
        "tense cheek muscles",
        True,
    ),
    (
        re.compile(r"(担忧|忧虑|忧心|顾虑|关心)"),
        "worried",
        "drawn-together eyebrows, troubled gaze, tense mouth, faint strain in the eyes",
        False,
    ),
    (
        re.compile(r"(无奈|不甘|苦涩|认命|自嘲|苦笑)"),
        "resigned",
        "a tired half-smile, eyes looking slightly away, relaxed but heavy facial muscles, "
        "lips pressed in a faint bitter line",
        False,
    ),
    (
        re.compile(r"(疲惫|疲倦|虚弱|憔悴|乏力)"),
        "exhausted",
        "heavy half-lidded eyes, dark shadows under the eyes, slack facial muscles",
        False,
    ),
    (
        re.compile(r"(冷静|冷漠|镇定|平静|克制|淡然)"),
        "composed",
        "steady composed gaze, relaxed but controlled facial muscles, minimal expression",
        False,
    ),
]

# 情绪判不出来时的兜底：不要空着，否则 Flux 又会画一张没有表情的脸。
_NEUTRAL = (
    "neutral",
    "alert focused gaze, natural resting facial muscles, subtle tension in the brow",
    False,
)


def detect_emotion(*texts: str) -> dict:
    """从若干段文本（emotion 字段、台词、visual）里认出情绪。

    Returns:
        dict: ``key``/``en``/``face``/``intense``，判不出来时给中性兜底。
    """
    blob = " ".join(str(t or "") for t in texts if t)
    for pat, en, face, intense in _EMOTION_PATTERNS:
        if pat.search(blob):
            return {"key": en, "en": en, "face": face, "intense": intense}
    en, face, intense = _NEUTRAL
    return {"key": en, "en": en, "face": face, "intense": intense}


def is_closeup(
    framing: str = "",
    prompt: str = "",
    *,
    has_dialogue: bool = True,
    performance_type: str | None = None,
) -> bool:
    """这条镜头眼睛够不够大、值得上全套眨眼/微表情指令。"""
    if performance_type in (
        "dialogue_small_action",
        "multi_dialogue_small_action",
        "action_no_dialogue",
        "action_walk_no_dialogue",
        "action_turn_no_dialogue",
        "action_stand_sit_no_dialogue",
    ):
        return False
    from app.video.h3_prompt import framing_prefix

    fp = framing_prefix(framing, prompt, has_dialogue=has_dialogue, performance_type=performance_type)
    return fp["kind"] in ("close", "extreme")


def video_liveness(
    *,
    framing: str = "",
    prompt: str = "",
    emotion: str = "",
    dialogue: str = "",
    has_dialogue: bool = True,
    performance_type: str | None = None,
    body_motion_en: str = "",
    listeners_clause: str = "",
    end_pose_en: str = "",
) -> str:
    """给 H3 视频提示词追加的「活人感」子句（按 performance_type 注入具体动作）。"""
    ptype = str(performance_type or "").strip()
    extra: list[str] = []
    if ptype == "dialogue_small_action":
        base = VIDEO_LIVENESS_SMALL_ACTION
        if body_motion_en:
            extra.append(body_motion_en)
    elif ptype == "multi_dialogue_small_action":
        base = VIDEO_LIVENESS_MULTI_SPEAKER
        if body_motion_en:
            extra.append(body_motion_en)
        if listeners_clause:
            extra.append(listeners_clause)
    elif ptype == "reaction_silent":
        base = VIDEO_LIVENESS_REACTION
        if body_motion_en:
            extra.append(body_motion_en)
    elif ptype == "action_no_dialogue":
        base = VIDEO_LIVENESS_ACTION
        if body_motion_en:
            extra.append(body_motion_en)
    elif ptype in ("action_walk_no_dialogue", "action_turn_no_dialogue", "action_stand_sit_no_dialogue"):
        if ptype == "action_stand_sit_no_dialogue":
            _probe = f"{prompt} {end_pose_en} {body_motion_en}".lower()
            _seated = ("坐" in _probe) or ("seated" in _probe) or ("sitting" in _probe) or ("sit " in _probe)
            base = VIDEO_LIVENESS_SIT_STAND_SEAT if _seated else VIDEO_LIVENESS_SIT_STAND_STAND
        else:
            base = VIDEO_LIVENESS_WALK
        if body_motion_en:
            extra.append(body_motion_en)
        if end_pose_en:
            extra.append(f"ends in: {end_pose_en.strip(' ,;')}")
    else:
        if is_closeup(framing, prompt, has_dialogue=has_dialogue, performance_type=performance_type):
            base = VIDEO_LIVENESS_CLOSE
        else:
            base = VIDEO_LIVENESS_FAR
        if body_motion_en and ptype == "dialogue_closeup":
            extra.append(body_motion_en)
    if extra:
        base = f"{base}, " + "; ".join(x.strip(" ,;") for x in extra if str(x).strip())
    emo = detect_emotion(emotion, dialogue, prompt)
    if emo["intense"]:
        # 激动情绪额外点名眼部与面部肌肉，避免模型只做「平静地说话」
        return f"{base}, {emo['en']} expression with {emo['face']}"
    return base


def image_expression(
    *,
    emotion: str = "",
    dialogue: str = "",
    visual: str = "",
    framing: str = "",
    closeup: bool | None = None,
    performance_type: str | None = None,
) -> str:
    """给 Flux 首帧提示词追加的眼神/面部肌肉描述（纯英文）。

    Flux 提示词有一条硬约束：不能出现中文（见 pipeline 的 has_cjk 检查），
    所以这里只返回英文片段。
    """
    emo = detect_emotion(emotion, dialogue, visual)
    if closeup is None:
        closeup = is_closeup(framing, visual, has_dialogue=bool(dialogue), performance_type=performance_type)
    if closeup:
        return f"{IMAGE_LIVENESS}, {emo['en']} expression: {emo['face']}"
    # 非近景：眼睛像素少，只保留情绪与整体面部状态，别把提示词稀释掉
    return f"{emo['en']} expression: {emo['face']}"


def image_expression_suffix(shot: dict, *, closeup: bool | None = None) -> str:
    """`shot` 字典 → `", " + 英文表情片段`；空镜头返回空串。"""
    shot = shot or {}
    bits = image_expression(
        emotion=str(shot.get("emotion") or ""),
        dialogue=str(shot.get("dialogue") or ""),
        visual=str(shot.get("visual") or shot.get("prompt") or ""),
        framing=str(shot.get("framing") or ""),
        closeup=closeup,
        performance_type=str(shot.get("performance_type") or "") or None,
    )
    return f", {bits}" if bits else ""

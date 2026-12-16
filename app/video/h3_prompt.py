"""H3 提示词卫生：把「分镜文学描述」清洗成「能出片的口型镜头指令」。

为什么需要这个模块
------------------
分镜里的运镜描述是写给人看的，但 H3 会当成指令执行。SC01_01 的原样 note 是
这样（由 look_bind.i2v_prompt_for_shot 拼接而成）：

    ...shot size 近景，镜头从林修的脸部特写缓缓拉远，展示他颤抖的手指和桌前的
    全息屏幕。, camera 固定。...camera move static intensity 0.5

同一句话里既要求「缓缓拉远」又要求「camera 固定」。实测 H3 照「拉远」执行：
人脸高度从 253px 一路缩到 59px，脸部清晰度（Laplacian 方差）从 353 掉到 4.5。
观众看到的现象就是「一拉远脸就糊」。

对白镜头还有第二条硬约束：脸小到一定程度，口型物理上就做不出来。832x480 下
人脸高 59px 时嘴部区域不足 20 像素，任何模型都做不出可辨认的唇形运动；钉住
TTS 音频也没用，因为没有足够的像素去表现它。

首帧参考盲区（这一版新增的核心规则）
------------------------------------
`MiniMaxH3ImageReference` 的官方定义是 "A subject, style or scene reference"
（主体、风格或场景参考）。它只管「长得像不像」，**完全不管构图**：

    首帧参考图里人脸占屏高 74%，但生成的成片第 0 帧只有 11%。
    构图 100% 由文本提示词决定。

所以只在**句尾**追加「近景」是没用的——前面「林修坐在办公桌前…办公室灯光昏暗
…全息屏幕」这些宽景描述已经把构图带跑了。实测：锚定在句尾 → 人脸占屏高 23%；
把构图词缀挪到句首 → 77%，且全程不漂移。

由此定下规则（`framing_prefix`）：

    景别的第一句话必须是构图宣示，放在 Prompt 最开头。
    特写/近景 → extreme close-up / close-up + portrait + face focus
    中景       → medium shot, waist up
    远景       → wide shot, full figure with the environment
    有台词的镜头不得用中景/远景：口型需要脸够大，强制收到近景。

所以这里做四件事：
  1. **句首**放构图宣示（中英双语），这是夺回构图控制权的关键；
  2. 删除一切「拉远 / 远景 / 全景 / pull back / zoom out」类子句；
  3. 有台词时把「坐在桌前」这类把镜头拉宽的坐姿/道具子句降级成「背景虚化…」，
     并句尾追加「固定机位 + 口型」锁定；
  4. 保留人物外观、表情、灯光、情绪等真正需要 H3 参考的信息。

保留「推近/推进/push in」——它让脸变大，对出片有利，不该被一起删掉。
"""

from __future__ import annotations

import re

# 让镜头「退远/变小」的表述。命中即整条子句删除：留着就一定被模型执行。
# 分词用「。」「，」「, 」「; 」「换行」切开后逐条判断，所以这里只需匹配片段。
_REMOTE_OUT = re.compile(
    r"("
    # 中文
    r"拉远|拉出去|拉开距离|推远|退远|后拉|后撤|后移"
    r"|远景|大远景|全景|广角|全貌|远景镜头|群像"
    r"|展示.{0,12}(全身|周边|周围|环境|桌面|房间)"
    r"|(镜头|机位).{0,8}(拉远|后撤|后退|远离)"
    # 英文
    r"|pull\s*(?:back|out)|dolly\s*(?:out|back)|zoom\s*out|creep\s*out"
    r"|wide\s*(?:shot|angle|framing)|establishing\s*shot|crane\s*out"
    r"|step\s*back"
    r")",
    re.IGNORECASE,
)

# 明确要求「不动」的表述，命中后保留并归一化成 locked-off。
_STATIC = re.compile(
    r"(固定机位|镜头固定|camera\s*固定|locked[\s-]*off|static\s*camera|camera\s*move\s*static)",
    re.IGNORECASE,
)

# 需要保留的近距运镜：会让脸变大，对出片有利。
_PUSH_IN = re.compile(r"(推近|推进|缓缓推|push\s*in|zoom\s*in|dolly\s*in)", re.IGNORECASE)

# 景别改写：有台词时不允许退到这些景别。
_WIDE_FRAMING = re.compile(
    r"(远景|大远景|全景|中远景|wide\s*shot|long\s*shot|full\s*shot|extreme\s*wide)",
    re.IGNORECASE,
)

# 「展示身体/环境局部」类子句：对白镜头里它们会跟脸抢构图。
# H3 没有「稍微拉远一点同时保持人脸大小」的能力，要么脸大、要么看得见手，
# 二者不可兼得；有台词时以脸和口型优先。
_SHOWCASE_BODY = re.compile(
    r"(展示|看见|露出|拍到|带到).{0,16}"
    r"(手指|双手|手部|颤抖的手|手臂|肩膀|身体|全身|屏幕|桌面|键盘|水杯|周围|环境|房间|背景|全景)",
    re.IGNORECASE,
)

# 脸部细节：这类子句即使提到手/环境也要保留——表情是角色表演的核心信息。
_FACE_DETAIL = re.compile(r"(眉|眼|眼神|表情|嘴角|面部|脸|瞳孔|泪|神情|鼻|额)", re.IGNORECASE)

# 身体/环境部位：在「表情优先」的保留逻辑里单独摘掉这些片段。
_BODY_PART = re.compile(r"(手指|双手|手部|手臂|颤抖的手|身体|全身|屏幕|桌面|键盘|水杯)", re.IGNORECASE)

# 坐姿 + 道具：这类子句会强行把镜头撑宽（要看见桌子才叫「坐在桌前」）。
# 近景对白镜头里把它降级成「背景虚化…」，既保住环境信息，又不跟脸抢构图。
_POSTURE_PROP = re.compile(
    r"(坐在|坐在了|站在|靠在|躺在|趴在|俯身|背对|面对)[^，。；,;]{0,10}?"
    r"(桌前|桌边|桌子|书桌|办公桌|办公位|椅子上|椅子|沙发|床边|床上|窗前"
    r"|电脑前|屏幕前|键盘前|控制台前)",
    re.IGNORECASE,
)

# 景别识别。顺序有意义：先匹配更近的景别，避免「中近景」被「近景」吃掉后
# 又被「中景」误判。每项是 (档位, 正则)。
_FRAMING_TIERS: list[tuple[str, re.Pattern[str]]] = [
    (
        "extreme",
        re.compile(
            r"(大特写|极特写|超特写|脸部特写|面部特写|眼睛特写|extreme\s*close|face\s*close|macro\s*shot)",
            re.IGNORECASE,
        ),
    ),
    (
        "close",
        re.compile(
            r"(中近景|特写|近景|close[\s-]*up|medium\s*close|portrait\s*shot|head\s*and\s*shoulders)",
            re.IGNORECASE,
        ),
    ),
    (
        "medium",
        re.compile(r"(中景|半身|腰部以上|齐腰|medium\s*shot|mid\s*shot|waist\s*up|torso)", re.IGNORECASE),
    ),
    (
        "wide",
        re.compile(
            r"(大远景|远景|全景|中远景|空镜|广角|全身|群像|establishing\s*shot|wide\s*shot"
            r"|long\s*shot|full\s*shot|extreme\s*wide|bird[\s-]*s?\s*eye)",
            re.IGNORECASE,
        ),
    ),
]

# 句首构图宣示。中文在前、英文在后，两者都写成「构图 + 画面内容」的完整断言，
# 而不是一个孤零零的景别词——H3 的文本条件是 Qwen3-VL，读到完整句子才会照做。
FRAMING_PREFIX: dict[str, str] = {
    "extreme": (
        "极特写镜头，脸部特写构图，只有头部入画，面部几乎充满整个画面。"
        "| extreme close-up, portrait, face focus, head only, the face fills almost the entire frame"
    ),
    "close": (
        "近景特写镜头，头部与肩部入画，面部占画面绝大部分。"
        "| close-up, portrait shot, face focus, head and shoulders, the face fills most of the frame"
    ),
    "medium": (
        "中景镜头，腰部以上入画，人物居中。"
        "| medium shot, waist-up framing, the subject centered in frame"
    ),
    "wide": (
        "远景镜头，人物全身与环境同框。"
        "| wide shot, full figure with the surrounding environment visible"
    ),
}

# 句尾锁定：只管「机位不动 + 口型跟声音」，构图交给句首，不重复。
DIALOGUE_LOCK = (
    "固定机位，无运镜。说话时嘴唇自然开合，口型跟着这句台词走。"
    "| static locked-off camera, no camera movement, no zoom, no pull back, "
    "lips moving naturally in sync with the speech"
)

# 小动作/多人对话：保留上半身动作，不强制固定机位（允许极慢推），口型只锁说话人。
DIALOGUE_LOCK_SMALL_ACTION = (
    "说话时嘴唇自然开合，口型跟着这句台词走；听者闭嘴沉默，目光注视说话人；机位稳定，允许极慢推。"
    "| lips moving naturally in sync with the speech; listeners keep mouths closed and silent, "
    "eyes on the speaker; camera steady, at most a very slow push-in"
)

# 无台词动作：不锁口型、不强制固定机位（保留起身/转身/走位）。
ACTION_NO_DIALOGUE_LOCK = (
    "一个清晰连贯的肢体动作，手部与肢体比例正常；如有画外音，不对口型。"
    "| one clear continuous natural body action, anatomically correct hands and limbs; "
    "offscreen voice-over if any, no lip sync required, no lip movement for narration"
)

CAMERA_SMALL_ACTION = (
    "固定机位或极慢推，无突然运镜。"
    "| steady camera, fixed or a very slow push-in, no sudden camera movement"
)

# 小动作/多人对话：删除会把人物带出画面的大走位/背对/大幅挥手，保留上半身手势。
_BIG_MOVE_DROP = re.compile(
    r"(起身走远|站起身走|走向.{0,6}(门口|门外|远处)|走远|离开画面|大步|跑过去|奔跑|冲向|跳起来|"
    r"蹲下|趴下|背对|背对着|大幅挥手|挥舞|猛挥|双臂张开|"
    r"walk\s+(?:away|off)|runs?\s+away|leave\s+(?:the\s+)?frame|jump(?:s|ing)?\b|rush(?:es)?\s+(?:out|away)|"
    r"turn(?:s|ed)?\s+(?:his|her|their)?\s*back|back\s+to\s+camera|wave\s+wildly|big\s+wave)",
    re.IGNORECASE,
)

# 近景/特写词：小动作镜头里若原文残留会把构图又拉回大特写，改写成中景。
_CLOSEUP_WORD_RE = re.compile(
    r"(大特写|极特写|超特写|特写|近景|extreme\s*close[\s-]*up|close[\s-]*up|tight\s*portrait)",
    re.IGNORECASE,
)
# 大远景/全景：小动作对白镜头里降为中景（保留中景/中全景的「全景」由调用方决定）。
_FAR_FRAMING_RE = re.compile(
    r"(大远景|远景|wide\s*shot|long\s*shot|extreme\s*wide|establishing\s*shot)",
    re.IGNORECASE,
)

# 无台词镜头：允许运镜，但脸仍然不能糊到看不清。
SILENT_LOCK = (
    "构图清晰，主体面部保持可辨认的五官细节。"
    "| clear composition, recognizable facial detail on the subject"
)

# 兼容旧引用：老代码/测试里还有按这个名字取锚定的地方。
DIALOGUE_ANCHOR = FRAMING_PREFIX["close"] + "。" + DIALOGUE_LOCK
SILENT_ANCHOR = FRAMING_PREFIX["medium"] + "。" + SILENT_LOCK

_MAX_CHARS = 1500  # h3_comfy.build_workflow 侧也有同样的上限

# 有台词时不允许的景别：中景也偏宽（脸约占 1/3，嘴部像素不够做唇形）。
_DIALOGUE_ALLOWED = ("extreme", "close")


_CLAUSE_SPLIT = re.compile(r"(?<=[。！？；;\n])|(?<=[,，])")


def _clauses(text: str) -> list[str]:
    return [c.strip() for c in _CLAUSE_SPLIT.split(text or "") if c and c.strip()]


def _join(clauses: list[str]) -> str:
    """按原样拼回，中文子句用「，」连接、英文用「, 」即可——H3 不在意标点细节。"""
    out = ""
    emitted: set[str] = set()
    for c in clauses:
        # 去掉首尾残留标点（原文里 "手指，." 这类拼接痕迹很常见）
        c = re.sub(r"^[\s。，,；;.、]+", "", c)
        c = re.sub(r"[\s。，,；;.、]+$", "", c).strip()
        if not c:
            continue
        # 不同源子句可能归一化成同一句（例如两条都命中「固定机位」），只留一份
        norm = re.sub(r"[\s。，,；;.]", "", c).lower()
        if norm in emitted:
            continue
        emitted.add(norm)
        if not out:
            out = c
        elif re.search(r"[\u4e00-\u9fff]$", out) or re.search(r"^[\u4e00-\u9fff]", c):
            out += "，" + c
        else:
            out += ", " + c
    return out


def detect_framing(text: str) -> str | None:
    """从自由文本里认出景别档位（extreme/close/medium/wide），认不出返回 None。"""
    s = str(text or "")
    if not s:
        return None
    for tier, pat in _FRAMING_TIERS:
        if pat.search(s):
            return tier
    return None


def framing_prefix(
    framing: str = "",
    prompt: str = "",
    *,
    has_dialogue: bool = True,
    performance_type: str | None = None,
) -> dict:
    """决定这条镜头该用哪个构图宣示，并说明是否被强制改过。

    按 performance_type 分级（见 app/video/performance.py）：
    - dialogue_closeup / reaction_silent：近景优先，有台词强制近景（口型需要脸大）
    - dialogue_small_action：强制中景（脸占 30%-50%，给上半身动作留空间）
    - multi_dialogue_small_action：中景（中全景允许保留 wide）
    - action_no_dialogue：按分镜景别，不强制近景
    未传 performance_type 时保持旧口径（有台词→近景，无台词→中景）。
    """
    declared = detect_framing(framing)
    seen = detect_framing(prompt)
    guessed = declared or seen
    ptype = str(performance_type or "").strip()

    kind = guessed or ("close" if has_dialogue else "medium")
    forced = False
    if ptype == "dialogue_closeup":
        kind = guessed or "close"
        if kind not in _DIALOGUE_ALLOWED:
            kind = "close"
            forced = True
    elif ptype == "dialogue_small_action":
        kind = "medium"
        forced = guessed != "medium"
    elif ptype == "multi_dialogue_small_action":
        kind = "wide" if guessed == "wide" else "medium"
        forced = guessed not in ("medium", "wide")
    elif ptype in ("reaction_silent", "action_no_dialogue"):
        kind = guessed or "medium"
        forced = False
    elif has_dialogue and kind not in _DIALOGUE_ALLOWED:
        kind = "close"
        forced = True

    return {
        "kind": kind,
        "prefix": FRAMING_PREFIX[kind],
        "framing_in": declared or seen or "",
        "forced": forced,
        "performance_type": ptype or None,
        "source": "framing" if declared else ("prompt" if seen else "default"),
    }


def sanitize_h3_prompt(
    prompt: str,
    *,
    has_dialogue: bool = True,
    framing: str = "",
    emotion: str = "",
    dialogue: str = "",
    performance_type: str | None = None,
    body_motion_en: str = "",
    camera_motion_en: str = "",
    listeners_clause: str = "",
    gesture_level: str = "",
) -> dict:
    """清洗 H3 提示词（按 performance_type 分级），并把构图宣示放到最开头。

    Args:
        prompt: look_bind 拼出来的 camera.note（或任何要喂给 H3 的文本）。
        has_dialogue: 这条镜头是否有台词。
        framing: 分镜原景别。它优先于提示词里出现的景别词。
        emotion: 分镜情绪字段，用于把「眼神死」修成对应情绪的面部状态。
        dialogue: 台词，情绪判不出来时用它兜底识别。
        performance_type: 五类表演分级之一；不传时保持旧口径（有台词按近景对白清洗，
            无台词按旧静默镜头清洗），保证老用例/老数据向后兼容。
        body_motion_en / camera_motion_en / listeners_clause: 切片产出的时间轴动作、
            独立运镜与听者约束，直接并入最终提示词。

    Returns:
        dict: ``prompt``（清洗后）、``dropped``（被删子句，便于排查）、
        ``framing_out``（最终景别档位）、``forced_closeup``（是否强制收到近景）、
        ``anchored``（是否加了句尾锁定）。
    """
    from app.video.performance import PERFORMANCE_TYPES

    original = str(prompt or "").strip()
    ptype = str(performance_type or "").strip()
    if ptype not in PERFORMANCE_TYPES:
        ptype = ""
    profile = ptype or ("dialogue_closeup" if has_dialogue else "legacy_silent")
    fp = framing_prefix(framing, original, has_dialogue=has_dialogue, performance_type=ptype or None)
    tight = fp["kind"] in ("close", "extreme")
    conservative = profile in ("dialogue_closeup", "reaction_silent")
    small = profile in ("dialogue_small_action", "multi_dialogue_small_action")
    action_only = profile == "action_no_dialogue"
    legacy_silent = profile == "legacy_silent"

    kept: list[str] = []
    dropped: list[str] = []
    props: list[str] = []
    seen: set[str] = set()
    forced = bool(fp["forced"])
    saw_static = False

    from app.video.prompt_guard import sanitize_visual_prompt

    for clause in _clauses(original):
        # H3 只吃审核通过的首帧+音频；视觉描述里的数字/UI/文字/预警概念会让模型
        # 去画蓝色时钟和乱码界面，这里逐子句滤掉（台词子句保留）。
        if not re.match(r"(?i)^\s*dialogue\b", clause):
            before = clause
            clause = sanitize_visual_prompt(clause) or ""
            if not clause:
                dropped.append(before)
                continue
        elif re.match(r"(?i)^\s*dialogue\s*[:：].*[:：]\s*$", clause):
            # 引号里的台词被过滤后只剩「Dialogue: 人物：」空壳，删掉
            dropped.append(clause)
            continue
        # 同一个子句在 look_bind 的拼接里常出现两次（景别 + 运镜各拼一遍），去重
        key = re.sub(r"[\s。，,；;.]", "", clause).lower()
        if not key or key in seen:
            continue
        seen.add(key)

        if _STATIC.search(clause):
            saw_static = True
            kept.append("固定机位，不运镜")
            continue

        if profile in ("dialogue_closeup", "legacy_silent"):
            # —— 保守档（近景对白 / 旧静默）：沿用原来的清洗逻辑 ——
            if has_dialogue and _WIDE_FRAMING.search(clause):
                clause = _WIDE_FRAMING.sub("近景", clause)
                forced = True
            if _REMOTE_OUT.search(clause):
                if _PUSH_IN.search(clause):
                    m = _PUSH_IN.search(clause)
                    kept.append(clause[max(0, m.start() - 4): m.end() + 4])
                    dropped.append(clause)
                else:
                    dropped.append(clause)
                continue
            if profile == "dialogue_closeup" and has_dialogue and tight and _POSTURE_PROP.search(clause):
                m = _POSTURE_PROP.search(clause)
                props.append(m.group(2))
                dropped.append(clause)
                continue
            if profile == "dialogue_closeup" and has_dialogue and _SHOWCASE_BODY.search(clause):
                if _FACE_DETAIL.search(clause):
                    parts = re.split(r"[和与]|以及|、|,|，", clause)
                    keep = [p for p in parts if p.strip() and not _BODY_PART.search(p)]
                    if keep:
                        kept.append("，".join(s.strip() for s in keep))
                    else:
                        kept.append(clause)
                else:
                    dropped.append(clause)
                continue
            kept.append(clause)
            continue

        if profile == "reaction_silent":
            # 无台词反应：只留眼神/眉眼/点头/肩部，删大走位与拉远
            if _REMOTE_OUT.search(clause) or _BIG_MOVE_DROP.search(clause):
                dropped.append(clause)
                continue
            kept.append(clause)
            continue

        if small:
            # 小动作 / 多人对话：保留上半身手势/前倾/指/摊手/拍桌/转身45°，
            # 删除起身走远、背对、大幅挥手；景别词归一成中景，避免和句首中景冲突。
            if _BIG_MOVE_DROP.search(clause):
                dropped.append(clause)
                continue
            if _REMOTE_OUT.search(clause):
                if _PUSH_IN.search(clause):
                    m = _PUSH_IN.search(clause)
                    kept.append(clause[max(0, m.start() - 4): m.end() + 4])
                    dropped.append(clause)
                else:
                    dropped.append(clause)
                continue
            if _CLOSEUP_WORD_RE.search(clause):
                clause = _CLOSEUP_WORD_RE.sub("中景", clause)
            if _FAR_FRAMING_RE.search(clause):
                clause = _FAR_FRAMING_RE.sub("中景", clause)
            kept.append(clause)
            continue

        # action_no_dialogue：保留起身/转身/走位/递物与运镜，不强制近景/固定机位/口型
        kept.append(clause)

    body = _join(kept)
    if props and has_dialogue and tight:
        # 「坐在办公桌前」→「背景是虚化的办公桌」：保住环境交代，不抢构图
        bg = f"背景是虚化的{props[0]}"
        body = f"{bg}，{body}" if body else bg
    if profile == "dialogue_closeup" and has_dialogue and not saw_static:
        # 原文没提机位时也要显式锁死，否则模型会自己编一个运镜
        body = "固定机位，不运镜，" + body if body else "固定机位，不运镜"

    prefix = fp["prefix"]
    if profile == "dialogue_closeup":
        lock = DIALOGUE_LOCK if has_dialogue else SILENT_LOCK
    elif small:
        lock = DIALOGUE_LOCK_SMALL_ACTION if has_dialogue else SILENT_LOCK
    elif action_only:
        lock = ACTION_NO_DIALOGUE_LOCK
    else:
        lock = SILENT_LOCK

    # 独立运镜（小动作/多人允许极慢推；动作镜头跟拍；反应镜头轻稳）
    cam_clause = ""
    cam_raw = str(camera_motion_en or "").strip()
    if small and has_dialogue and not saw_static:
        cam_clause = cam_raw or CAMERA_SMALL_ACTION
    elif ptype in ("reaction_silent", "action_no_dialogue") and cam_raw and not saw_static:
        cam_clause = cam_raw
    if cam_clause and cam_clause.lower() in (body or "").lower():
        cam_clause = ""

    # 活人感 / 动作时间轴：按 performance_type 注入具体动作（见 liveness.py）
    from app.video.liveness import video_liveness

    alive = video_liveness(
        framing=framing,
        prompt=original,
        emotion=emotion,
        dialogue=dialogue,
        has_dialogue=has_dialogue,
        performance_type=ptype or None,
        body_motion_en=str(body_motion_en or "").strip() if ptype else "",
        listeners_clause=str(listeners_clause or "").strip() if profile == "multi_dialogue_small_action" else "",
    )

    sections = [prefix]
    if body:
        sections.append(body)
    if cam_clause:
        sections.append(cam_clause)
    sections.append(lock)
    sections.append(alive)
    fixed = sum(len(s) for s in sections if s != body) + len(sections) * 2
    budget = _MAX_CHARS - fixed
    if len(body) > budget > 20:
        body = body[: budget - 1].rstrip() + "…"
        sections[1] = body
    cleaned = "。".join(s for s in sections if s)

    return {
        "prompt": cleaned,
        "dropped": dropped,
        "anchored": True,
        "forced_closeup": bool(forced and fp["kind"] in ("close", "extreme")),
        "has_dialogue": bool(has_dialogue),
        "performance_type": ptype or None,
        "gesture_level": str(gesture_level or ""),
        "framing_in": fp["framing_in"],
        "framing_out": fp["kind"],
        "framing_source": fp["source"],
        "background_demoted": props[:3],
        "liveness": alive,
        "camera_clause": cam_clause,
        "len_in": len(original),
        "len_out": len(cleaned),
    }


def sanitize_meta(result: dict) -> dict:
    """把清洗结果压成能进 clip.meta 的短摘要（不含整段提示词，避免把 json 撑大）。"""
    return {
        "h3_prompt_sanitized": True,
        "h3_prompt_dropped": list(result.get("dropped") or [])[:6],
        "h3_prompt_forced_closeup": bool(result.get("forced_closeup")),
        "h3_prompt_has_dialogue": bool(result.get("has_dialogue")),
        "h3_framing_in": result.get("framing_in") or "",
        "h3_framing_out": result.get("framing_out") or "",
        "h3_liveness": bool(result.get("liveness")),
        "performance_type": result.get("performance_type") or "",
    }

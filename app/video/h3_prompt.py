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

# 水下/潜水镜头识别：这类镜头套通用画面后缀会互相打架
# （如 "sharp natural brick and fabric textures"、「浅滩不深水」红线与潜水追鱼冲突）。
_UNDERWATER_RE = re.compile(
    r"(水下|潜水|潜到|潜入|钻入水中|扎进水里|一个猛子|水底|水面以下"
    r"|underwater|submerged|subsurface|diving|dives\b|dove\b|swim(?:s|ming)?\s+beneath)",
    re.IGNORECASE,
)

# 水下镜头里与水体冲突的通用材质后缀（来自旧版画质约束），出现即剔除。
_UNDERWATER_TEXTURE_RE = re.compile(
    r"(?i)(sharp\s+)?natural\s+brick\s+and\s+fabric\s+textures?|sharp\s+natural\s+fabric\s+textures?"
    r"|sharp\s+natural\s+brick\s+textures?|砖墙材质纹理|砖墙纹理|布料材质纹理"
)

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
    "medium_full": (
        "中全景镜头，膝上入画，人物居中，构图和脸占画面比例与首帧完全一致，人物大小不变，脸占画面约百分之十五到二十五。"
        "| medium full shot, knees-up framing matching the first frame, the subject centered in frame, "
        "same framing and subject scale as the first frame, subject size unchanged, "
        "face about fifteen to twenty percent of frame height"
    ),
    "wide": (
        "远景镜头，人物全身与环境同框。"
        "| wide shot, full figure with the surrounding environment visible"
    ),
}

# 全镜头统一固定机位锁定。实测 H3 会把任何 "push-in / zoom / pan / dolly /
# camera move" 措辞执行成强运镜：5 秒内人脸放大 2~2.5 倍，单人镜头嘴部 ROI
# 漂出画面、多人镜头两侧听者被推出画外。所有镜头一律只用这一句机位词。
CAMERA_STATIC_LOCK = (
    "固定机位，不运镜。"
    "| static locked-off camera, fixed shot, no camera movement"
)

# 多人镜头构图锁定：三人左中右站位，全程完整入画、不裁切。
MULTI_COMPOSITION_LOCK = (
    "左中右构图，三人全程完整入画，不裁切，所有人物始终留在画面内。"
    "| left-center-right composition, three characters fully visible entire shot, "
    "no cropping, all characters remain in frame"
)

# 多人镜头（人数未知时的兜底）
MULTI_COMPOSITION_LOCK_GENERIC = (
    "左中右构图，所有人物全程完整入画，不裁切，所有人物始终留在画面内。"
    "| left-center-right composition, all characters fully visible entire shot, "
    "no cropping, all characters remain in frame"
)

# 句尾锁定：只管「机位不动 + 口型跟声音」，构图交给句首，不重复。
DIALOGUE_LOCK = (
    "说话时嘴唇自然开合，口型跟着这句台词走，机位固定不动。"
    "| lips moving naturally in sync with the speech; "
    "static locked-off camera, fixed shot, no camera movement"
)

# 小动作/多人对话：保留上半身动作；机位同样锁死。
DIALOGUE_LOCK_SMALL_ACTION = (
    "说话时嘴唇自然开合，口型跟着这句台词走；听者闭嘴沉默，目光注视说话人；"
    "机位固定不动，画面构图保持不变，所有人物始终留在画面内。"
    "| lips moving naturally in sync with the speech; listeners keep mouths closed and silent, "
    "eyes on the speaker; static locked-off camera, fixed shot, no camera movement, "
    "all characters remain in frame"
)

# 无台词动作：不锁口型，但机位仍统一固定（禁止 pan/zoom/follow 等运镜词）。
ACTION_NO_DIALOGUE_LOCK = (
    "一个清晰连贯的肢体动作，手部与肢体比例正常；如有画外音，不对口型；机位固定不动。"
    "| one clear continuous natural body action, anatomically correct hands and limbs; "
    "offscreen voice-over if any, no lip sync required, no lip movement for narration; "
    "static locked-off camera, fixed shot, no camera movement"
)

# 无口型镜头（needs_lipsync=false，如走位/起坐状态/画外音镜头）的闭口硬约束。
# 必须独立成段放在句尾，确保清洗/h3_prompt 不会把它删掉：H3 对「no lip movement」
# 单独出现时仍可能跟着音频参考张嘴，必须同时写闭口 + 不说话。
# 注意：这里只约束嘴部，不再叠「只做自然微表情 / natural micro-expression」——
# 那句会把整张脸压平（E01_S06_12 抓鱼全程面无表情），情绪转折交给 emotion_phases / body_motion。
NO_SPEAKING_LOCK = (
    "全程闭口不说话，嘴唇保持闭合、不张口说话。"
    "| closed mouth, lips sealed, no speaking, no lip movement"
)

# 画质/残影硬约束：4 步 Turbo LoRA 在强对比边界/动作起停时容易出半透明蓝色叠影、
# 发光描边、墙面光斑过曝、砖墙纹理糊成色块。H3 没有独立 negative prompt 入口，
# 用正向干净约束 + 反例词一起压住（所有 profile 统一追加，放在 style guard 前面）。
ARTIFACT_GUARD = (
    "画面干净自然：单人清晰实心轮廓，无重影、无半透明叠影、无拖影、无发光描边、无蓝色或青色光晕、"
    "无彩色镶边、无墙面光斑过曝、无镜头眩光、无逆光高光溢出，背景不过曝，光线柔和均匀稳定不闪烁；"
    "主体对焦清晰锐利，五官清楚，眼睛有神，衣物和砖墙材质纹理清晰真实，肤色自然。"
    "| clean solid single silhouette, no ghosting, no double exposure, no motion trail, no translucent overlay, "
    "no glowing outline, no halo, no blue or cyan aura, no color fringe, no bright bloom or flare patch, "
    "no backlight, no highlight clipping, no flickering or shimmering light, "
    "subject in sharp focus, crisp facial features, clear eyes, sharp natural brick and fabric textures, natural skin tone"
)

# 多人镜头版本：原文写死了「单人清晰实心轮廓 / single silhouette」，和 4 人拉网等群像镜头
# 直接冲突 —— 模型会试图把多个人合成一个轮廓或叠在一起，动作一大就出半透明重影。
# 多人时改成「每个人各自实心、边界分明、不融合不重叠」。
ARTIFACT_GUARD_MULTI = (
    "画面干净自然：画面中每个人各自清晰实心轮廓、人物之间边界分明不融合不重叠、不复制多出人影，"
    "无重影、无半透明叠影、无拖影、无发光描边、无蓝色或青色光晕、"
    "无彩色镶边、无墙面光斑过曝、无镜头眩光、无逆光高光溢出，背景不过曝，光线柔和均匀稳定不闪烁；"
    "主体对焦清晰锐利，每个角色五官清楚，眼神有神，衣物和砖墙材质纹理清晰真实，肤色自然。"
    "| clean solid distinct silhouettes for each person, clear boundaries between people, no merged or overlapping bodies, "
    "no extra people, no ghosting, no double exposure, no motion trail, no translucent overlay, "
    "no glowing outline, no halo, no blue or cyan aura, no color fringe, no bright bloom or flare patch, "
    "no backlight, no highlight clipping, no flickering or shimmering light, "
    "each character in sharp focus, crisp facial features, clear eyes, sharp natural fabric textures, natural skin tone"
)


# 水下镜头版本：去掉与水下冲突的「砖墙/布料纹理」通用后缀，改为水体通透、皮肤自然，
# 并压掉头发/耳侧不自然发亮球形气泡这类伪影（E01_S06_12 审片问题）。
ARTIFACT_GUARD_UNDERWATER = (
    "画面干净自然：单人清晰实心轮廓，无重影、无半透明叠影、无拖影、无发光描边、无蓝色或青色光晕、"
    "无彩色镶边、无异常发亮球形气泡伪影、无水面过曝、无镜头眩光、光线柔和均匀稳定不闪烁；"
    "主体对焦清晰锐利，五官清楚，眼睛有神，皮肤质感自然，水体清澈通透。"
    "| clean solid single silhouette, no ghosting, no double exposure, no motion trail, no translucent overlay, "
    "no glowing outline, no halo, no blue or cyan aura, no color fringe, no unnatural glowing bubble artifacts, "
    "no bright bloom or flare patch, no backlight, no highlight clipping, no flickering or shimmering light, "
    "subject in sharp focus, crisp facial features, clear eyes, natural skin tone, clear transparent water"
)


def artifact_guard_for(*, cast: list | None = None, is_multi: bool = False, underwater: bool = False) -> str:
    """按人数/场景选择画面干净约束：单人用单人轮廓，多人用各自独立轮廓，水下用无砖墙版。"""
    n = 0
    for c in cast or []:
        if isinstance(c, dict):
            nm = str(c.get("name") or c.get("character") or "").strip()
        else:
            nm = str(c or "").strip()
        if nm:
            n += 1
    if is_multi or n > 1:
        return ARTIFACT_GUARD_MULTI
    if underwater:
        return ARTIFACT_GUARD_UNDERWATER
    return ARTIFACT_GUARD

# 走位镜头（walk / turn / stand_sit）：原地轻迈两步后站定，1.5s 起完全静止直到结束，膝上构图与首帧一致，固定机位。
WALK_LOCK = (
    "一个清晰连贯的原地走步动作：面向镜头，0到1.5秒原地轻迈两步，左右脚依次微微抬脚再落地；"
    "1.5到3秒双脚平踩地面，完全静止站定直到结束，不再迈步、不再晃动，手臂自然垂放；"
    "全程留在同一位置、与镜头保持同一距离，脸始终正对镜头清晰可见，占画面约百分之十五到二十五；"
    "构图与首帧完全相同，保持膝上中全景和相同的人物大小，人物比例全程不变；"
    "姿态与步态自然，手部与肢体比例正常不畸形；画面人物不对口型；固定中全景机位，不运镜，不变焦，从头到尾同一机位。"
    "| faces the camera, 0-1.5s takes exactly two short steps in place, lifting each foot slightly in turn; "
    "1.5-3.0s both feet planted flat and the body stands completely still until the end, not stepping any more, no sway; "
    "staying at the same spot and the same distance from the camera, face stays clearly facing the camera throughout, "
    "framing matches the first frame exactly, same knees-up medium-full framing and same subject size as the first frame throughout, "
    "face about fifteen to twenty percent of frame height, anatomically correct legs, feet and hands, no lip movement for narration; "
    "static locked-off medium-wide camera, no camera movement, no zoom"
)

# 起坐状态镜头（改版）：实测 H3 无法在 3 秒内稳定完成“站→坐 / 坐→站”的整段垂直位移
# （会头顶出画、脸高翻倍或把人拉成特写）。改成“已坐稳 / 已站定”的稳定状态镜头：
# 保持坐姿或站姿，只做小幅自然微动作，不再生成完整的坐下/起身过渡。
# 坐姿状态（sit_down）：首帧已坐稳，只做坐姿微动作，避免“坐或站”二义性触发起坐落差。
SIT_STAND_LOCK_SEAT = (
    "一个稳定自然的坐姿状态镜头：面向镜头，人物已经坐稳在办公室椅子上，保持坐姿，身体重心平稳、人物高度全程不变；"
    "只做小幅自然的微动作（轻微前倾、手在大腿上小幅调整、肩膀放松、自然呼吸、轻微眼神变化）；"
    "头顶全程留在画面内不出画；全程留在同一位置、与镜头保持同一距离，脸始终正对镜头清晰可见，占画面约百分之十五到二十；"
    "构图与首帧完全相同，保持膝上中全景和相同的人物大小，人物比例全程不变；"
    "手部与肢体比例正常不畸形；画面人物不对口型；固定中全景机位，不运镜，不变焦，从头到尾同一机位。"
    "| faces the camera, the character is already seated steadily on an office chair, keeps the same seated posture and the same body height the whole time, stable center of gravity, "
    "with only small natural micro movements: slight upper-body lean, small hand adjustment on the thighs, relaxed shoulders, natural breathing, subtle eye movement; "
    "feet stay still, head stays inside the frame below the top edge the whole time; "
    "staying at the same spot and the same distance from the camera, face stays clearly facing the camera throughout, "
    "framing matches the first frame exactly, same knees-up medium-full framing and same subject size as the first frame throughout, "
    "face about fifteen to twenty percent of frame height, anatomically correct limbs and hands, no lip movement for narration; "
    "static locked-off medium-wide camera, no camera movement, no zoom"
)

# 站姿状态（stand_up）：首帧已站定，只做站姿微动作。
SIT_STAND_LOCK_STAND = (
    "一个稳定自然的站姿状态镜头：面向镜头，人物已经站定在原地身边有办公室椅子，保持直立站姿，重心平衡、人物高度全程不变；"
    "只做小幅自然的微动作（重心轻微调整、肩膀放松、手在身侧小幅调整、自然呼吸、轻微眼神变化）；"
    "头顶全程留在画面内不出画；全程留在同一位置、与镜头保持同一距离，脸始终正对镜头清晰可见，占画面约百分之十五到二十；"
    "构图与首帧完全相同，保持膝上中全景和相同的人物大小，人物比例全程不变；"
    "手部与肢体比例正常不畸形；画面人物不对口型；固定中全景机位，不运镜，不变焦，从头到尾同一机位。"
    "| faces the camera, the character is already standing settled upright near an office chair, keeps the same standing posture and the same body height the whole time, balanced weight, "
    "with only small natural micro movements: slight weight shift, relaxed shoulders, small hand adjustment at the sides, natural breathing, subtle eye movement; "
    "feet stay planted, head stays inside the frame below the top edge the whole time; "
    "staying at the same spot and the same distance from the camera, face stays clearly facing the camera throughout, "
    "framing matches the first frame exactly, same knees-up medium-full framing and same subject size as the first frame throughout, "
    "face about fifteen to twenty percent of frame height, anatomically correct limbs and hands, no lip movement for narration; "
    "static locked-off medium-wide camera, no camera movement, no zoom"
)

SIT_STAND_LOCK = (
    "一个稳定自然的坐姿或站姿状态镜头：面向镜头，人物已经坐稳在椅子上或已经站定在原地，"
    "全程保持同一个姿势，身体重心平稳、人物高度全程不变；"
    "只做小幅自然的微动作（轻微前倾、手在大腿上或身侧小幅调整、肩膀放松、自然呼吸、轻微眼神变化）；"
    "头顶全程留在画面内不出画；全程留在同一位置、与镜头保持同一距离，脸始终正对镜头清晰可见，占画面约百分之十五到二十；"
    "构图与首帧完全相同，保持膝上中全景和相同的人物大小，人物比例全程不变；"
    "手部与肢体比例正常不畸形；画面人物不对口型；固定中全景机位，不运镜，不变焦，从头到尾同一机位。"
    "| faces the camera, the character is already seated steadily on a chair or already standing settled on the mark, "
    "keeps the same posture and the same body height the whole time, stable center of gravity, "
    "with only small natural micro movements: slight upper-body lean, small hand adjustment on the thighs or at the sides, "
    "relaxed shoulders, natural breathing, subtle eye movement; "
    "head stays inside the frame below the top edge the whole time; "
    "staying at the same spot and the same distance from the camera, face stays clearly facing the camera throughout, "
    "framing matches the first frame exactly, same knees-up medium-full framing and same subject size as the first frame throughout, "
    "face about fifteen to twenty percent of frame height, anatomically correct limbs and hands, no lip movement for narration; "
    "static locked-off medium-wide camera, no camera movement, no zoom"
)

CAMERA_SMALL_ACTION = CAMERA_STATIC_LOCK

# 硬禁运镜词（中英文）：任何子句命中即整条删除并替换成 CAMERA_STATIC_LOCK。
# 注意 _STATIC 检查在它之前，所以「固定机位，不运镜」这类肯定句不会被误删。
_CAMERA_MOVE_RE = re.compile(
    r"("
    r"推镜|推近|推进|缓缓推|极慢推|慢推|缓推|拉远|拉近|拉镜|后拉|前推|后撤|前移|后移|"
    r"摇镜|摇摄|横摇|移镜|横移|跟拍|跟镜|跟移|运镜|环绕|手持|"
    r"走向镜头|朝镜头走|向镜头走|走向前景|持续靠近|不断靠近|连续靠近|越来越近|"
    r"push[\s_-]*in|pull[\s_-]*(?:out|back)|zoom(?:[\s_-]*(?:in|out))?|"
    r"dolly|camera\s+push|pan(?:ning|s)?\b|camera\s+tilt|tilt\s+(?:up|down)|tracking\s+shot|"
    r"camera\s+(?:move|movement|motion|follow\w*)|smooth\s+camera|steady\s+camera|"
    r"handheld|crane|orbit|creep(?:ing)?\s*(?:in|out)|slow\s+drift|drift(?:ing)?\b|"
    r"very\s+slow\s+subtle|"
    r"walk(?:s|ing)?\s+(?:toward|towards|to)\s+(?:the\s+)?camera|"
    r"continuous(?:ly)?\s+approach(?:ing|es)?|approach(?:ing|es)?\s+(?:the\s+)?camera|"
    r"walk(?:s|ing)?\s+closer|moving?\s+closer\s+to\s+(?:the\s+)?camera|"
    r"camera\s+follow(?:s|ing)?|follow(?:s|ing)?\s+(?:the\s+)?(?:character|subject|body)"
    r")",
    re.IGNORECASE,
)


# 走位镜头里的「走到大特写 / 走向镜头 / 持续靠近」：walk_in 不能一条从全景走到大特写，
# 命中即删除该子句，由 WALK_LOCK 统一改成「走两步停在中景位，全身留在画面内」。
_WALK_APPROACH_OR_CLOSEUP_RE = re.compile(
    r"("
    r"大特写|极特写|超特写|脸部特写|面部特写|特写|近景|"
    r"走到(?:镜头|画面)?(?:前|近|边|大特写)?|走到大特写|持续靠近|不断靠近|连续靠近|走向镜头|朝镜头走|向镜头走|"
    r"close[\s-]*up|extreme\s*close|face\s*close|"
    r"walk(?:s|ing)?\s+(?:toward|towards|to)\s+(?:the\s+)?camera|"
    r"walk(?:s|ing)?\s+closer|moving?\s+closer|"
    r"continuous(?:ly)?\s+approach|approach(?:es|ing)?\s+(?:the\s+)?camera|"
    r"ends?\s+(?:very\s+)?close\s+to\s+(?:the\s+)?camera|"
    r"big\s+close|fills\s+the\s+frame"
    r")",
    re.IGNORECASE,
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
    shot_size: str = "",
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
    elif ptype in ("action_walk_no_dialogue", "action_turn_no_dialogue", "action_stand_sit_no_dialogue"):
        # 走位镜头固定中全景/全景，全身完整入画（徒步/转身/起坐不被裁掉腿脚）
        ss = str(shot_size or "").strip()
        if ss == "medium_full":
            kind = "medium_full"
        elif ss == "full_body":
            kind = "wide"
        else:
            kind = "wide" if guessed in ("wide", None) else ("medium_full" if guessed == "medium" else guessed)
        forced = kind not in (guessed, "wide") or guessed in ("close", "extreme") or ss in ("full_body", "medium_full")
    elif ptype in ("reaction_silent", "action_no_dialogue"):
        kind = guessed or "medium"
        # 动作镜头若切片给的是中全景/全景（shot_size），按 shot_size 抬到膝上/全身构图：
        # 跳水、推搡、奔跑等全身动作被写死在「腰部以上入画」时，模型只能把半个身子
        # 硬塞进中景并靠叠化表现位移 → 残影。给足构图空间显著降低拖影。
        if ptype == "action_no_dialogue":
            ss = str(shot_size or "").strip()
            if ss == "medium_full" and kind in ("medium", "close", "extreme"):
                kind = "medium_full"
            elif ss == "full_body" and kind != "wide":
                kind = "wide"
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
    cast: list[str] | None = None,
    shot_size: str = "",
    end_pose_en: str = "",
    style_bible: dict | None = None,
    style_exec: dict | None = None,
    episode: int | None = None,
    emotion_phases: list | None = None,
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
    from app.video.performance import PERFORMANCE_TYPES, WALK_TYPES, emotion_transition_clause

    original = str(prompt or "").strip()
    ptype = str(performance_type or "").strip()
    if ptype not in PERFORMANCE_TYPES:
        ptype = ""
    profile = ptype or ("dialogue_closeup" if has_dialogue else "legacy_silent")
    underwater = bool(_UNDERWATER_RE.search(f"{original} {body_motion_en} {end_pose_en}"))
    fp = framing_prefix(
        framing, original, has_dialogue=has_dialogue, performance_type=ptype or None, shot_size=shot_size
    )
    tight = fp["kind"] in ("close", "extreme")
    conservative = profile in ("dialogue_closeup", "reaction_silent")
    small = profile in ("dialogue_small_action", "multi_dialogue_small_action")
    walk_shot = profile in WALK_TYPES
    action_only = profile == "action_no_dialogue" or walk_shot
    legacy_silent = profile == "legacy_silent"

    kept: list[str] = []
    dropped: list[str] = []
    props: list[str] = []
    seen: set[str] = set()
    forced = bool(fp["forced"])
    saw_static = False

    from app.video.prompt_guard import sanitize_visual_prompt

    for clause in _clauses(original):
        # 水下/潜水镜头：去掉与深潜冲突的「浅滩不深水」合规词（净水场景不需要这条）
        if underwater and "浅滩不深水" in clause:
            clause = re.sub(r"[；;，,]?浅滩不深水", "", clause).strip("；;，, ")
            if not clause:
                dropped.append("浅滩不深水")
                continue
        # 水下镜头：剔除与水体冲突的砖墙/布料通用材质后缀
        if underwater and _UNDERWATER_TEXTURE_RE.search(clause):
            before = clause
            clause = _UNDERWATER_TEXTURE_RE.sub("", clause).strip("；;，, ")
            dropped.append(before)
            if not clause:
                continue
        # 无口型镜头（has_dialogue=false，走位/起坐/画外音）：台词文本一律不进 H3
        # 文本条件，否则模型会让画面里的人跟着张嘴。
        if not has_dialogue and re.match(r"(?i)^\s*dialogue\b", clause):
            dropped.append(clause)
            continue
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
            kept.append(CAMERA_STATIC_LOCK)
            continue

        # 硬禁运镜：任何 push-in / zoom / pan / dolly / camera move / 推拉摇移
        # 措辞整条删除，统一替换成全镜头唯一的固定机位句。
        if _CAMERA_MOVE_RE.search(clause):
            saw_static = True
            dropped.append(clause)
            kept.append(CAMERA_STATIC_LOCK)
            continue

        # 走位镜头禁止「从全景走到大特写/走向镜头/持续靠近」：
        # 删除该类子句，改由 WALK_LOCK 固定「走两步停在中景位，全身留在画面内」。
        if walk_shot and _WALK_APPROACH_OR_CLOSEUP_RE.search(clause):
            dropped.append(clause)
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
            # 运镜词已在上面硬禁分支统一处理。
            if _BIG_MOVE_DROP.search(clause):
                dropped.append(clause)
                continue
            if _REMOTE_OUT.search(clause):
                dropped.append(clause)
                continue
            if _CLOSEUP_WORD_RE.search(clause):
                clause = _CLOSEUP_WORD_RE.sub("中景", clause)
            if _FAR_FRAMING_RE.search(clause):
                clause = _FAR_FRAMING_RE.sub("中景", clause)
            kept.append(clause)
            continue

        # action_no_dialogue / 走位：保留起身/转身/走位/递物，不强制近景/口型；
        # 运镜/走向镜头/持续靠近类子句已在上方全局硬禁分支删除。
        kept.append(clause)

    body = _join(kept)
    if props and has_dialogue and tight:
        # 「坐在办公桌前」→「背景是虚化的办公桌」：保住环境交代，不抢构图
        bg = f"背景是虚化的{props[0]}"
        body = f"{bg}，{body}" if body else bg
    if profile == "dialogue_closeup" and has_dialogue and not saw_static:
        # 原文没提机位时也要显式锁死，否则模型会自己编一个运镜
        body = "固定机位，不运镜，" + body if body else "固定机位，不运镜"

    lock_cn = "固定机位，不运镜"
    lock_en = "static locked-off camera, fixed shot, no camera movement"
    if lock_en not in (body or "").lower() and lock_cn not in (body or ""):
        # 所有 profile（含 action_no_dialogue / reaction_silent / 无台词）一律显式
        # 写出固定机位，保证正文 + 句尾锁定各出现一次且全文无任何推拉摇移措辞。
        body = f"{body}，{CAMERA_STATIC_LOCK}" if body else CAMERA_STATIC_LOCK

    prefix = fp["prefix"]
    if profile == "dialogue_closeup":
        lock = DIALOGUE_LOCK if has_dialogue else SILENT_LOCK
    elif small:
        lock = DIALOGUE_LOCK_SMALL_ACTION if has_dialogue else SILENT_LOCK
    elif walk_shot:
        if ptype == "action_stand_sit_no_dialogue":
            probe = f"{original} {end_pose_en} {body}".lower()
            seated = ("坐" in probe) or ("seated" in probe) or ("sitting" in probe) or ("sit " in probe)
            lock = SIT_STAND_LOCK_SEAT if seated else SIT_STAND_LOCK_STAND
        else:
            lock = WALK_LOCK
    elif action_only:
        lock = ACTION_NO_DIALOGUE_LOCK
    else:
        lock = SILENT_LOCK

    # 独立运镜：全镜头统一固定机位，不再采用 shot.camera_motion_en 的任何运镜措辞。
    cam_clause = CAMERA_STATIC_LOCK
    if cam_clause.lower() in (body or "").lower() or "static locked-off camera" in (body or "").lower():
        cam_clause = ""

    # 多人构图锁定：左中右站位 + 全程完整入画不裁切。
    multi_clause = ""
    if ptype == "multi_dialogue_small_action" or bool(listeners_clause and str(listeners_clause).strip()):
        n_cast = len(cast) if isinstance(cast, (list, tuple)) else 0
        if n_cast == 3:
            multi_clause = MULTI_COMPOSITION_LOCK
        else:
            multi_clause = MULTI_COMPOSITION_LOCK_GENERIC
        if multi_clause.lower() in (body or "").lower():
            multi_clause = ""

    # 活人感 / 动作时间轴：按 performance_type 注入具体动作（见 liveness.py）
    from app.video.liveness import video_liveness

    def _scrub_motion(text: str) -> str:
        """动作/到达姿态里也不能残留运镜或走向镜头/持续靠近措辞（它们在 liveness 之后才注入）。"""
        s = str(text or "").strip()
        if not s:
            return ""
        parts = [p.strip() for p in re.split(r"[，,；;。\n]+", s) if p.strip()]
        keep = [
            p
            for p in parts
            if not _CAMERA_MOVE_RE.search(p)
            and not (walk_shot and _WALK_APPROACH_OR_CLOSEUP_RE.search(p))
        ]
        return "，".join(keep)

    body_motion_en = _scrub_motion(body_motion_en)
    end_pose_en = _scrub_motion(end_pose_en)

    alive = video_liveness(
        framing=framing,
        prompt=original,
        emotion=emotion,
        dialogue=dialogue,
        has_dialogue=has_dialogue,
        performance_type=ptype or None,
        body_motion_en=str(body_motion_en or "").strip() if ptype else "",
        listeners_clause=str(listeners_clause or "").strip() if profile == "multi_dialogue_small_action" else "",
        end_pose_en=str(end_pose_en or "").strip() if walk_shot else "",
    )

    sections = [prefix]
    if body:
        sections.append(body)
    if cam_clause:
        sections.append(cam_clause)
    if multi_clause:
        sections.append(multi_clause)
    # 两段式情绪/表情转折（0-1.8s 屏息专注 → 1.8-4.2s 惊喜大笑）
    phase_clause = emotion_transition_clause(emotion_phases)
    if phase_clause:
        sections.append(phase_clause)
    sections.append(lock)
    if not has_dialogue:
        # 无口型镜头：无论 profile，句尾都必须保留闭口约束（避免清洗/压缩后丢掉）
        sections.append(NO_SPEAKING_LOCK)
    sections.append(alive)
    sections.append(artifact_guard_for(cast=cast, underwater=underwater))
    # —— 项目级全局导演风格卡（style_bible）：只拼入翻译后的可执行字段，绝不带导演/电影名 ——
    style_applied = False
    style_clause = ""
    if isinstance(style_bible, dict) or isinstance(style_exec, dict):
        try:
            from app.video import style_bible as style_mod

            if isinstance(style_bible, dict) and style_bible:
                sb = style_mod.normalize_style_bible(style_bible)
                if sb.get("confirmed"):
                    style_clause = style_mod.style_h3_bits(sb, episode)
                    style_applied = True
                    # 红线约束（只作为风格/合规约束附加，不替代闭口/口型 lock）
                    reds = style_mod.sanitize_for_prompt("；".join(sb.get("red_lines") or []))
                    if reds:
                        if underwater:
                            reds = re.sub(r"[；;]?浅滩不深水", "", reds).strip("；; ")
                        if reds:
                            style_clause = f"{style_clause}。style guard: {reds}"
            elif isinstance(style_exec, dict) and style_exec.get("h3"):
                style_clause = style_mod.sanitize_for_prompt(style_exec.get("h3") or "")
                style_applied = bool(style_clause)
            if style_clause:
                style_clause = style_mod.sanitize_for_prompt(style_clause)
                # 风格卡里混入了剪辑/分镜覆盖指令（"reaction coverage / close-up reaction coverage /
                # comic timing through cuts and pauses / no long take"）。这些是后期剪辑策略，
                # 不属于单条 4 秒固定机位 H3 提示词；写进去会让模型在单镜内尝试切镜/叠化，
                # 直接表现为半透明重影。这里整句剔除，只保留微表情/气质/调色等单镜可执行描述。
                _edit_noise = re.compile(
                    r"(?i)\b(?:cuts?|cutaway|coverage|reaction\s+shot|long\s+take|large\s+blocking|"
                    r"slapstick|comic\s+timing|editing|pace|pacing|held\s+a\s+beat|"
                    r"close-?ups?|medium\s+close-?ups?)\b|切镜|剪辑|反应镜头|特写|长镜头|喜剧节奏|分镜覆盖"
                )
                # 动作/小动作镜头：风格卡里的「克制肢体 / 面瘫微表情」会和跳、拉网、推搡、
                # 奔跑等大动作直接对着干，模型把两套指令叠在一起 → 人物半静止+拖影。
                # 这些静态表演词只对角/近景说话镜头有用，动作镜头一律剔除。
                if ptype in (
                    "action_no_dialogue",
                    "action_walk_no_dialogue",
                    "action_turn_no_dialogue",
                    "action_stand_sit_no_dialogue",
                    "dialogue_small_action",
                    "multi_dialogue_small_action",
                ):
                    _edit_noise = re.compile(
                        _edit_noise.pattern
                        + r"|restrained\s+body\s+language|deadpan\s+micro-?expressions|"
                        r"stubborn\s+jaw|awkward\s+pause|self-deprecating\s+smirk|克制肢体|面瘫"
                    )
                _kept_style: list[str] = []
                for _seg in re.split(r"。", style_clause):
                    _seg = _seg.strip()
                    if not _seg:
                        continue
                    if _seg.lower().startswith("style guard:"):
                        _kept_style.append(_seg)
                        continue
                    _toks = [t.strip() for t in re.split(r"[,，;；]", _seg) if t.strip()]
                    _good = [t for t in _toks if not _edit_noise.search(t)]
                    if _good:
                        _kept_style.append(", ".join(_good))
                style_clause = "。".join(_kept_style)
                if style_clause and style_clause.lower() not in (body or "").lower():
                    sections.append(style_clause)
        except Exception:
            style_clause = ""
    fixed = sum(len(s) for s in sections if s != body) + len(sections) * 2
    budget = _MAX_CHARS - fixed
    if len(body) > budget > 20:
        body = body[: budget - 1].rstrip() + "…"
        sections[1] = body
    cleaned = "。".join(s for s in sections if s)
    # 同义重复子句去重：闭口/固定机位/走步锁定等会被多段重复注入（实测 E01 走位镜头 5.6k 字里
    # 同一句出现 2–3 次）。重复描述会分散 H3 注意力，诱发动作分裂/重影，这里只保留首次出现。
    _parts = [p.strip() for p in cleaned.split("。") if p.strip()]
    _seen: set[str] = set()
    _uniq: list[str] = []
    for _p in _parts:
        _key = re.sub(r"\s+", " ", _p)
        if len(_key) >= 12:
            if _key in _seen:
                continue
            _seen.add(_key)
        _uniq.append(_p)
    cleaned = "。".join(_uniq)
    # 硬防泄漏：即使上游误传参考气质/导演名，出口统一擦除
    try:
        from app.video import style_bible as style_mod

        if style_mod.contains_director_name(cleaned):
            cleaned = style_mod.sanitize_for_prompt(cleaned)
    except Exception:
        pass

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
        "composition_clause": multi_clause,
        "len_in": len(original),
        "len_out": len(cleaned),
        "underwater": bool(underwater),
        "style_bible_applied": bool(style_applied),
        "style_bible_episode": episode,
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
        "h3_style_bible_applied": bool(result.get("style_bible_applied")),
    }

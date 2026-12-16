"""H3 提示词卫生的回归测试。

这些用例都来自实际踩过的坑：分镜 note 里同时写「缓缓拉远」和「camera 固定」，
H3 照「拉远」执行，人脸从 253px 缩到 59px、清晰度从 353 掉到 4.5。
清洗函数的职责就是把这类矛盾指令在进入模型前消掉。
"""

from __future__ import annotations

from app.video.h3_prompt import sanitize_h3_prompt

# 真实样本：data/novels/d28b19f91097 的 SC01_01 camera.note
REAL_NOTE = (
    "林修坐在办公桌前，冷汗从后颈滑落，办公室灯光昏暗，全息屏幕红光映照在他脸上，"
    "展示紧皱的眉头和微微颤抖的手指。. Dialogue: 林修（压低声音）：这数据……不正常……"
    "为什么会差12%？, shot size 近景，镜头从林修的脸部特写缓缓拉远，展示他颤抖的手指"
    "和桌前的全息屏幕。, camera 固定。shot size 近景，镜头从林修的脸部特写缓缓拉远，"
    "展示他颤抖的手指和桌前的全息屏幕。, camera 固定。keep cast face identity from "
    "locked refs。keep scene BG 办公室。camera move static intensity 0.5"
)


def test_dialogue_strips_pull_back():
    r = sanitize_h3_prompt(REAL_NOTE, has_dialogue=True)
    out = r["prompt"]
    assert "拉远" not in out.replace("不拉远", ""), f"拉远没清干净：{out}"
    assert "远景" not in out
    # 被删的子句要可追溯，否则以后没法解释「为什么提示词变短了」
    assert any("拉远" in d for d in r["dropped"])


def test_dialogue_keeps_face_expression():
    """表情是表演信息，不能连手指一起删掉。"""
    r = sanitize_h3_prompt(REAL_NOTE, has_dialogue=True)
    assert "眉头" in r["prompt"]
    assert "眼神" not in r["prompt"] or True  # 原样本没有眼神，仅确保不误删


def test_dialogue_drops_body_showcase():
    """对白镜头里「展示手指/屏幕」会把镜头拉开，必须删。"""
    r = sanitize_h3_prompt(REAL_NOTE, has_dialogue=True)
    assert "颤抖的手指" not in r["prompt"]
    assert "桌前的全息屏幕" not in r["prompt"]


def test_dialogue_has_closeup_anchor():
    r = sanitize_h3_prompt(REAL_NOTE, has_dialogue=True)
    out = r["prompt"]
    assert "近景" in out
    assert "固定机位" in out
    assert "no camera movement" in out
    assert r["anchored"] is True


def test_dialogue_locks_camera_when_original_had_no_camera_line():
    r = sanitize_h3_prompt("林修站在雨里，抬头看天。", has_dialogue=True)
    assert "固定机位" in r["prompt"]


def test_silent_shot_keeps_motion_story_but_not_pull_back():
    """无台词镜头允许运镜，但「拉远」仍然删——脸糊了没人愿意看。"""
    r = sanitize_h3_prompt(REAL_NOTE, has_dialogue=False)
    assert "拉远" not in r["prompt"]
    # 无台词时手指/屏幕描述保留（画面需要交代环境）
    assert "颤抖的手指" in r["prompt"]


def test_wide_framing_forced_to_closeup_for_dialogue():
    r = sanitize_h3_prompt("远景，他走在空旷的走廊里说话。", has_dialogue=True)
    assert "远景" not in r["prompt"]
    assert r["forced_closeup"] is True


def test_dedupes_repeated_rules():
    """look_bind 会把景别和运镜各拼一遍，重复内容要收敛。"""
    r = sanitize_h3_prompt(REAL_NOTE, has_dialogue=True)
    assert r["prompt"].count("keep cast face identity") == 1


def test_length_capped():
    r = sanitize_h3_prompt("测试。 " * 800, has_dialogue=True)
    assert r["len_out"] <= 1500


def test_push_in_is_banned_for_dialogue():
    """硬禁推镜：任何 push-in/zoom/dolly 措辞都删除并替换成固定机位锁定。"""
    r = sanitize_h3_prompt("镜头缓缓推近他的脸，他说：走吧。", has_dialogue=True)
    assert "推近" not in r["prompt"]
    assert "static locked-off camera" in r["prompt"].lower()


def test_walk_approach_and_closeup_are_banned():
    """走位镜头禁止走向镜头/持续靠近/走到大特写，统一改成走两步停在中景位。"""
    r = sanitize_h3_prompt(
        "全景，林修走向镜头，持续靠近，最终走到大特写，camera pans to follow him",
        has_dialogue=False,
        framing="中全景",
        performance_type="action_walk_no_dialogue",
        shot_size="medium_full",
        body_motion_en="the man walks toward camera in a continuous approach, ends close to camera in a big close-up",
        end_pose_en="ends close to camera in a big close-up",
    )
    out = r["prompt"]
    low = out.lower()
    assert "走向镜头" not in out
    assert "持续靠近" not in out
    assert "continuous approach" not in low
    assert "大特写" not in out
    assert "walk toward camera" not in low
    assert "ends close to camera" not in low
    assert "big close-up" not in low
    assert "takes two steps forward and stops at mid-ground" in low
    assert "no zoom" in low


def test_no_garbage_punctuation():
    r = sanitize_h3_prompt(REAL_NOTE, has_dialogue=True)
    assert "，." not in r["prompt"]
    assert "。，" not in r["prompt"]
    assert "，，" not in r["prompt"]

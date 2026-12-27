"""运镜：分镜 camera 字段 → Ken Burns zoompan / SVD motion_bucket。"""

from __future__ import annotations

from typing import Any

MOVE_ALIASES = {
    "固定": "static",
    "静止": "static",
    "static": "static",
    "推": "push_in",
    "推进": "push_in",
    "缓推": "push_in",
    "push": "push_in",
    "push_in": "push_in",
    "拉": "pull_out",
    "拉远": "pull_out",
    "缓拉": "pull_out",
    "pull": "pull_out",
    "pull_out": "pull_out",
    "左摇": "pan_left",
    "横摇左": "pan_left",
    "pan_left": "pan_left",
    "右摇": "pan_right",
    "横摇右": "pan_right",
    "pan_right": "pan_right",
    "上摇": "tilt_up",
    "仰": "tilt_up",
    "tilt_up": "tilt_up",
    "下摇": "tilt_down",
    "俯": "tilt_down",
    "tilt_down": "tilt_down",
    "环绕": "orbit_slow",
    "微环绕": "orbit_slow",
    "orbit": "orbit_slow",
    "orbit_slow": "orbit_slow",
}

MOVE_LABELS = {
    "static": "固定",
    "push_in": "缓推",
    "pull_out": "缓拉",
    "pan_left": "左摇",
    "pan_right": "右摇",
    "tilt_up": "上摇",
    "tilt_down": "下摇",
    "orbit_slow": "微环绕",
}


def normalize_move(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if not raw:
        return "static"
    if raw in MOVE_ALIASES:
        return MOVE_ALIASES[raw]
    # chinese mixed
    for k, v in MOVE_ALIASES.items():
        if k in str(value):
            return v
    return "static"


def clamp_intensity(value: Any, default: float = 0.5) -> float:
    try:
        x = float(value)
    except (TypeError, ValueError):
        x = default
    return max(0.25, min(1.0, x))


def motion_bucket_for(move: str, intensity: float) -> int:
    base = {
        "static": 50,
        "push_in": 110,
        "pull_out": 100,
        "pan_left": 120,
        "pan_right": 120,
        "tilt_up": 115,
        "tilt_down": 115,
        "orbit_slow": 140,
    }.get(move, 90)
    # intensity stretches toward more motion
    bucket = int(base + (intensity - 0.5) * 80)
    return max(40, min(180, bucket))


def kenburns_zoompan(move: str, intensity: float, *, frames: int) -> str:
    """Return ffmpeg zoompan filter expression body (without outer scale/crop)."""
    frames = max(12, int(frames))
    speed = 0.00045 + 0.0009 * intensity  # zoom step per frame
    # pan/tilt pixel drift factor inside zoompan coords
    drift = 0.35 + 0.55 * intensity

    if move == "pull_out":
        # start zoomed-in, ease out
        z = f"if(eq(on,1),{1.0 + 0.18 * intensity},max(1.0,zoom-{speed}))"
        x = "iw/2-(iw/zoom/2)"
        y = "ih/2-(ih/zoom/2)"
    elif move == "push_in":
        z = f"min(zoom+{speed},{1.0 + 0.18 * intensity})"
        x = "iw/2-(iw/zoom/2)"
        y = "ih/2-(ih/zoom/2)"
    elif move == "pan_left":
        z = f"min(zoom+{speed * 0.35},1.08)"
        x = f"iw/2-(iw/zoom/2)-({drift})*on"
        y = "ih/2-(ih/zoom/2)"
    elif move == "pan_right":
        z = f"min(zoom+{speed * 0.35},1.08)"
        x = f"iw/2-(iw/zoom/2)+({drift})*on"
        y = "ih/2-(ih/zoom/2)"
    elif move == "tilt_up":
        z = f"min(zoom+{speed * 0.35},1.08)"
        x = "iw/2-(iw/zoom/2)"
        y = f"ih/2-(ih/zoom/2)-({drift})*on"
    elif move == "tilt_down":
        z = f"min(zoom+{speed * 0.35},1.08)"
        x = "iw/2-(iw/zoom/2)"
        y = f"ih/2-(ih/zoom/2)+({drift})*on"
    elif move == "orbit_slow":
        z = f"min(zoom+{speed * 0.5},1.1)"
        x = f"iw/2-(iw/zoom/2)+({drift * 0.7})*on"
        y = f"ih/2-(ih/zoom/2)-({drift * 0.45})*on"
    else:  # static — tiny breathing zoom
        z = f"min(zoom+{speed * 0.15},1.04)"
        x = "iw/2-(iw/zoom/2)"
        y = "ih/2-(ih/zoom/2)"

    return f"zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s=1280x720:fps=24"


def normalize_camera(raw: dict | None = None, *, movement: str | None = None) -> dict:
    src = dict(raw or {})
    move = normalize_move(src.get("move") or movement or src.get("movement"))
    intensity = clamp_intensity(src.get("intensity"), 0.5)
    note = str(src.get("note") or "").strip()
    bucket = src.get("motion_bucket_id")
    try:
        bucket_i = int(bucket) if bucket is not None else motion_bucket_for(move, intensity)
    except (TypeError, ValueError):
        bucket_i = motion_bucket_for(move, intensity)
    bucket_i = max(40, min(180, bucket_i))
    return {
        "move": move,
        "intensity": intensity,
        "note": note,
        "motion_bucket_id": bucket_i,
        "label": MOVE_LABELS.get(move, move),
    }


def infer_camera_from_shot(shot: dict) -> dict:
    """Rule fallback when LLM 运镜未返回。"""
    movement = shot.get("movement") or shot.get("suggested_move") or shot.get("camera_move") or ""
    cam = shot.get("camera") if isinstance(shot.get("camera"), dict) else {}
    # 景别字符串不算运镜
    if cam.get("move") or (movement and normalize_move(movement) != "static") or movement in MOVE_ALIASES:
        if cam.get("move") or movement:
            return normalize_camera(cam, movement=str(movement))
    emotion = str(shot.get("emotion") or "").lower()
    framing = str(shot.get("framing") or "")
    if isinstance(shot.get("camera"), str):
        framing += shot.get("camera") or ""
    text = emotion + framing + str(shot.get("prompt") or "") + str(shot.get("suggested_move") or "")
    if shot.get("suggested_move"):
        return normalize_camera({"move": shot["suggested_move"], "intensity": 0.5, "note": "场景主导运镜"})
    if any(k in text for k in ("特写", "逼近", "紧张", "怒", "哭", "发现", "压迫")):
        return normalize_camera({"move": "push_in", "intensity": 0.65, "note": "情绪加压"})
    if any(k in text for k in ("远景", "空镜", "收束", "离开", "孤独", "释然")):
        return normalize_camera({"move": "pull_out", "intensity": 0.55, "note": "收束/环境"})
    if any(k in text for k in ("跟随", "走", "跑", "追")):
        return normalize_camera({"move": "pan_right", "intensity": 0.6, "note": "跟随"})
    if "对白" in text or "说话" in text:
        return normalize_camera({"move": "static", "intensity": 0.35, "note": "对白"})
    return normalize_camera({"move": "push_in", "intensity": 0.45, "note": "默认缓推"})


def apply_camera_to_shot(shot: dict, camera: dict | None = None) -> dict:
    shot = dict(shot)
    # preserve framing 景别 if camera was a string
    if isinstance(shot.get("camera"), str) and not shot.get("framing"):
        shot["framing"] = shot["camera"]
    raw = camera if isinstance(camera, dict) else (shot.get("camera") if isinstance(shot.get("camera"), dict) else {})
    move_hint = shot.get("movement") or shot.get("suggested_move") or ""
    cam = normalize_camera(raw, movement=str(move_hint))
    if isinstance(camera, dict) and camera.get("note"):
        cam["note"] = str(camera.get("note") or "")
    shot["camera"] = cam
    shot["movement"] = cam.get("label") or MOVE_LABELS.get(cam["move"], cam["move"])
    return shot


def enrich_shots_with_camera(shots: list[dict], plans: list[dict] | None = None) -> list[dict]:
    by_id = {}
    for p in plans or []:
        sid = p.get("shot_id") or p.get("id")
        if sid:
            by_id[sid] = p
    out = []
    for sh in shots:
        sid = sh.get("shot_id") or sh.get("id")
        plan = by_id.get(sid) if sid else None
        if plan and (plan.get("camera") or plan.get("move") or plan.get("movement")):
            cam_src = plan.get("camera") if isinstance(plan.get("camera"), dict) else {
                "move": plan.get("move"),
                "intensity": plan.get("intensity"),
                "note": plan.get("note"),
                "motion_bucket_id": plan.get("motion_bucket_id"),
            }
            out.append(apply_camera_to_shot(sh, cam_src))
        else:
            out.append(apply_camera_to_shot(sh, infer_camera_from_shot(sh)))
    return out


COMPLEX_CAMERA_MODES = ("tracking", "orbit", "dolly", "crane", "whip", "fpv")
SUBTLE_CAMERA_MODES = ("subtle", "push_pull", "pan", "tilt")
ALL_CAMERA_MODES = ("static",) + SUBTLE_CAMERA_MODES + COMPLEX_CAMERA_MODES

_CAM_MODE_PATTERNS: list[tuple[str, tuple[str, ...]]] = [
    ("orbit", ("orbit", "360", "arc shot", "环绕", "绕拍")),
    ("tracking", ("tracking", "follow", "steadicam", "跟拍", "跟随", "追踪")),
    ("whip", ("whip pan", "whip", "甩镜", "急摇")),
    ("crane", ("crane", "jib", "aerial", "drone", "航拍", "升降")),
    ("dolly", ("dolly", "zoom out", "zoom in", "快速推拉", "推轨")),
    ("fpv", ("fpv", "first person", "一镜到底")),
    ("pan", ("pan left", "pan right", "slow pan", "pan", "横摇", "横移", "摇镜")),
    ("tilt", ("tilt up", "tilt down", "tilt", "俯仰", "上摇", "下摇")),
    ("push_pull", ("push-in", "push in", "pull-out", "pull out", "slow push", "slow pull", "缓推", "缓拉", "微推", "微拉")),
]


def infer_camera_mode(text: str, *, move_hint: str = "") -> str:
    """Infer canonical camera mode from English/Chinese camera description."""
    blob = f"{text or ''} {move_hint or ''}".strip().lower()
    if not blob:
        return "static"
    if any(k in blob for k in ("no camera movement", "static locked-off", "fixed shot", "固定机位", "固定镜头")):
        # Only static if no explicit dynamic mode overrides it
        if not any(kw in blob for mode, kws in _CAM_MODE_PATTERNS if mode in COMPLEX_CAMERA_MODES for kw in kws):
            return "static"
    for mode, kws in _CAM_MODE_PATTERNS:
        if any(kw in blob for kw in kws):
            return mode
    if move_hint in ("push_in", "pull_out"):
        return "push_pull"
    if move_hint in ("pan_left", "pan_right"):
        return "pan"
    if move_hint in ("tilt_up", "tilt_down"):
        return "tilt"
    if move_hint == "orbit_slow":
        return "orbit"
    return "static"


def classify_camera_complexity(mode: str, explicit: str = "") -> str:
    exp = str(explicit or "").strip().lower()
    if exp in ("static", "subtle", "complex"):
        return exp
    m = str(mode or "static").strip().lower()
    if m in COMPLEX_CAMERA_MODES:
        return "complex"
    if m in SUBTLE_CAMERA_MODES:
        return "subtle"
    return "static"


def _default_camera_motion_from_move(move: str) -> str:
    mapping = {
        "static": "static locked-off camera, fixed shot",
        "push_in": "subtle slow push-in toward subject",
        "pull_out": "subtle slow pull-out revealing surroundings",
        "pan_left": "gentle slow pan left across the scene",
        "pan_right": "gentle slow pan right across the scene",
        "tilt_up": "gentle slow tilt up",
        "tilt_down": "gentle slow tilt down",
        "orbit_slow": "smooth slow 180-degree orbit around the subject",
    }
    return mapping.get(str(move or "").strip().lower(), "static locked-off camera, fixed shot")


def normalize_camera_fields(shot: dict) -> dict:
    """Preserve and normalize the 5 rich camera fields on a shot WITHOUT stripping to static.

    Preserved fields:
      - camera_motion_en
      - camera_complexity ("static" | "subtle" | "complex")
      - needs_camera_motion (bool)
      - camera_purpose (str)
      - camera_start_end / start_end (str)
      - camera_mode_required (str)
    """
    sh = dict(shot or {})
    cam_obj = sh.get("camera") if isinstance(sh.get("camera"), dict) else {}
    move_hint = str(
        cam_obj.get("move")
        or sh.get("suggested_move")
        or sh.get("movement")
        or ""
    ).strip()

    cam_en = str(sh.get("camera_motion_en") or "").strip()
    if not cam_en:
        if move_hint:
            norm_move = normalize_camera({"move": move_hint}).get("move", "static")
            cam_en = _default_camera_motion_from_move(norm_move)
        else:
            cam_en = "static locked-off camera, fixed shot"

    mode = infer_camera_mode(cam_en, move_hint=move_hint)
    complexity = classify_camera_complexity(mode, str(sh.get("camera_complexity") or ""))
    if complexity == "complex" and mode not in COMPLEX_CAMERA_MODES:
        mode = "tracking"

    needs_motion = sh.get("needs_camera_motion")
    if needs_motion is None:
        needs_motion = complexity != "static"
    else:
        needs_motion = bool(needs_motion) or (complexity == "complex")

    purpose = str(sh.get("camera_purpose") or cam_obj.get("note") or "").strip()
    if not purpose:
        if complexity == "complex":
            purpose = "dynamic_staging"
        elif complexity == "subtle":
            purpose = "emotional_emphasis"
        else:
            purpose = "dialogue_stability"

    start_end = str(sh.get("camera_start_end") or sh.get("start_end") or "").strip()
    if not start_end:
        framing = str(sh.get("framing") or sh.get("shot_size") or "medium shot").strip()
        if mode == "push_pull" and ("push" in cam_en.lower() or "推" in move_hint):
            start_end = f"{framing} -> close-up"
        elif mode == "push_pull" and ("pull" in cam_en.lower() or "拉" in move_hint):
            start_end = f"{framing} -> wide shot"
        elif complexity == "complex":
            start_end = f"{framing} -> dynamic {mode} end framing"
        else:
            start_end = f"{framing} -> {framing}"

    sh["camera_motion_en"] = cam_en
    sh["camera_complexity"] = complexity
    sh["needs_camera_motion"] = bool(needs_motion)
    sh["camera_purpose"] = purpose
    sh["camera_start_end"] = start_end
    sh["start_end"] = start_end
    sh["camera_mode_required"] = mode
    return sh

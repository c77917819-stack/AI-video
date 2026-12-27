"""Video studio workflow: four modules + hard step gates.

模块一 项目企划与文本提纯（Qwen）
  analyze_novel → purify（用户定集数/时长，保存规划）→ episode_parse（大纲→主资产→原文切 N 份）
  →【闸门冻结】确认角色/场景清单后进入定妆
模块二 资产建立（Flux）→ 素材库资产层
  cast_characters → scene_refs →【闸门冻结】人物/场景全部入库
模块三 切片对镜（微观分镜 · shot_director，按集）
  analyze_episodes →【闸门冻结】分镜表（资产 ID + 引擎，单镜 4–8 秒）
模块四 生成与合成
  generate_images（首帧）→ TTS → 视频(H3/LTX) → 审片合片

集解析紧挨提纯之后、人物定妆之前；不要放在场景入库之后，也不要并进提纯。
A later module/stage must not start until previous freeze gates pass.
"""
from __future__ import annotations

from typing import Any

# Fine-grained stages (UI steps), grouped into modules
STAGES: list[tuple[str, str]] = [
    ("analyze_novel", "分析小说"),
    ("purify", "提纯"),
    ("episode_parse", "集解析"),
    ("cast_characters", "人物定妆入库"),
    ("scene_refs", "场景入库"),
    ("analyze_episodes", "切片对镜"),
    ("generate_images", "生成合成"),
]

# 每个阶段的负责 Agent（5 核心 Agent 矩阵）
STAGE_AGENTS: dict[str, str] = {
    "analyze_novel": "script_extractor",
    "purify": "script_extractor",
    "episode_parse": "script_extractor",
    "cast_characters": "vision_translator",
    "scene_refs": "vision_translator",
    "analyze_episodes": "shot_director",
    "generate_images": "video_crew",
}

STAGE_IDS = [s[0] for s in STAGES]
STAGE_LABELS = {s[0]: s[1] for s in STAGES}

MODULES: list[dict[str, Any]] = [
    {
        "id": "m1_planning",
        "label": "模块一·企划与提纯",
        "stages": ["analyze_novel", "purify", "episode_parse"],
        "freeze_after": "episode_parse",
        "freeze_label": "设定集冻结（分集大纲 + 角色/场景清单）",
    },
    {
        "id": "m2_assets",
        "label": "模块二·资产建立",
        "stages": ["cast_characters", "scene_refs"],
        "freeze_after": "scene_refs",
        "freeze_label": "视觉宪法冻结（人物/服装/场景）",
    },
    {
        "id": "m3_shots",
        "label": "模块三·切片对镜",
        "stages": ["analyze_episodes"],
        "freeze_after": "analyze_episodes",
        "freeze_label": "分镜表冻结（资产绑定+引擎）",
    },
    {
        "id": "m4_produce",
        "label": "模块四·生成与合成",
        "stages": ["generate_images"],
        "freeze_after": None,
        "freeze_label": "",
    },
]

# UI page → minimum prior stage that must be done to *enter* the page
PAGE_REQUIRES: dict[str, str] = {
    "analyze": "analyze_novel",
    "purify": "analyze_novel",
    "episode_parse": "purify",
    "cast": "episode_parse",
    "scenes": "cast_characters",
    "episodes": "episode_parse",
    "images": "analyze_episodes",
    "export": "generate_images",
    "assets": "cast_characters",
    "library": "cast_characters",
    # 切片详情 = 模块三「切片对镜」工作台；门槛与 scenes 之后一致，
    # 不能要求 analyze_episodes 已完成（否则 0 片时永远进不去）。
    "detail": "scene_refs",
}


def empty_workflow() -> dict[str, Any]:
    return {
        "stage": "analyze_novel",
        "completed": {sid: False for sid in STAGE_IDS},
        "freezes": {
            "setting_pack": False,  # 模块一闸门
            "visual_constitution": False,  # 模块二闸门
            "shot_table": False,  # 模块三闸门
        },
        "order": list(STAGE_IDS),
        "labels": dict(STAGE_LABELS),
        "modules": [
            {"id": m["id"], "label": m["label"], "stages": list(m["stages"])} for m in MODULES
        ],
    }


def ensure_workflow(proj: dict[str, Any]) -> dict[str, Any]:
    wf = dict(proj.get("workflow") or {})
    base = empty_workflow()
    completed = dict(base["completed"])
    completed.update(dict(wf.get("completed") or {}))
    # 丢弃已移除阶段（如旧 episode_parse），避免 UI/推断残留
    completed = {sid: bool(completed.get(sid)) for sid in STAGE_IDS}
    freezes = dict(base["freezes"])
    freezes.update(dict(wf.get("freezes") or {}))
    wf["completed"] = completed
    wf["freezes"] = freezes
    wf["order"] = list(STAGE_IDS)
    wf["labels"] = dict(STAGE_LABELS)
    wf["modules"] = base["modules"]
    if wf.get("stage") not in STAGE_IDS:
        wf["stage"] = infer_stage(proj, completed=completed)
    proj["workflow"] = wf
    return wf


def _has_char_refs(proj: dict) -> bool:
    chars = [c for c in (proj.get("locks") or {}).get("characters") or [] if c.get("name")]
    if not chars:
        return False
    return all((c.get("ref_images") or []) for c in chars)


def _has_scene_refs(proj: dict) -> bool:
    if proj.get("bg_library"):
        locs = (proj.get("locks") or {}).get("locations") or []
        if locs:
            return all((l.get("ref_images") or []) for l in locs if l.get("name"))
        return True
    purify = proj.get("purify") or {}
    scenes = purify.get("scenes") or purify.get("beats") or []
    named = [(s.get("location") or s.get("bg_key") or "").strip() for s in scenes if isinstance(s, dict)]
    if any(named):
        return False
    locs = (proj.get("locks") or {}).get("locations") or []
    if not locs:
        return False
    return all((l.get("ref_images") or []) for l in locs if l.get("name"))


def _has_episode_parse(proj: dict) -> bool:
    """集解析（宏观分集大纲）是否完成。旧项目若已切片对镜，视为已完成。"""
    outline = proj.get("episode_outline") or {}
    if outline.get("done") and outline.get("episodes"):
        return True
    explicit = ((proj.get("workflow") or {}).get("completed") or {})
    if explicit.get("episode_parse"):
        return True
    return bool(explicit.get("analyze_episodes")) or _has_bound_shots(proj)


def _has_bound_shots(proj: dict) -> bool:
    """切片对镜完成 = 镜头已做资产对镜（带 engine 调度字段）。

    提纯阶段生成的 screenplay 草稿不算；status() 会从 purify 自动补 screenplay。
    """
    shots = (proj.get("crew_pack") or {}).get("shots") or []
    if any(isinstance(s, dict) and s.get("engine") for s in shots):
        return True
    for ep in proj.get("episodes") or []:
        for cl in ep.get("clips") or []:
            sh = cl.get("shot") if isinstance(cl, dict) else None
            if isinstance(sh, dict) and sh.get("engine"):
                return True
            if isinstance(cl, dict) and cl.get("engine"):
                return True
    return False


def _has_episode_analysis(proj: dict) -> bool:
    explicit = ((proj.get("workflow") or {}).get("completed") or {})
    return bool(explicit.get("analyze_episodes")) or _has_bound_shots(proj)


def _has_generated_images(proj: dict) -> bool:
    for ep in proj.get("episodes") or []:
        for cl in ep.get("clips") or []:
            assets = cl.get("assets") or {}
            if assets.get("storyboard"):
                return True
            st = str(cl.get("status") or "")
            if st in {"storyboarded", "voiced", "tts_approved", "rendered", "approved", "assembled", "done"}:
                return True
    return False


def infer_completed(proj: dict[str, Any]) -> dict[str, bool]:
    analysis = proj.get("novel_analysis") or {}
    analyze_done = bool(analysis.get("done")) or bool(analysis.get("characters"))
    # 提纯 = 用户已保存集数/时长规划（尚未做集解析大纲）
    purify_done = bool(proj.get("episode_count_locked") or (proj.get("episode_plan") or {}).get("user_locked")) and bool(
        proj.get("episode_count_target") or proj.get("episode_count")
    )
    # 兼容旧项目：已确认剧本审也视为提纯完成
    if bool((proj.get("reviews") or {}).get("script", {}).get("pass")) and bool(
        (proj.get("duration") or {}).get("confirmed")
    ):
        purify_done = True
    return {
        "analyze_novel": analyze_done,
        "purify": purify_done,
        "episode_parse": _has_episode_parse(proj),
        "cast_characters": _has_char_refs(proj),
        "scene_refs": _has_scene_refs(proj),
        "analyze_episodes": _has_episode_analysis(proj),
        "generate_images": _has_generated_images(proj),
    }


def infer_freezes(proj: dict[str, Any], completed: dict[str, bool]) -> dict[str, bool]:
    locks = proj.get("locks") or {}
    style = locks.get("style") or {}
    existing_freezes = ((proj.get("workflow") or {}).get("freezes")) or {}
    # 设定集冻结只能由用户点「冻结设定，进入定妆」触发（confirm_script → mark_completed("episode_parse")）。
    # 仅生成大纲（episode_outline.done）不算冻结。
    setting = bool(proj.get("setting_confirmed")) or (
        bool(existing_freezes.get("setting_pack"))
        and bool(completed.get("episode_parse"))
        and bool((proj.get("render") or {}).get("frozen"))
    )
    visual = bool(completed.get("cast_characters")) and bool(completed.get("scene_refs"))
    shots = bool(completed.get("analyze_episodes"))
    # sticky freezes from project
    existing = ((proj.get("workflow") or {}).get("freezes")) or {}
    return {
        "setting_pack": bool(setting),
        "visual_constitution": bool(existing.get("visual_constitution") or visual),
        "shot_table": bool(existing.get("shot_table") or shots),
    }


def infer_stage(proj: dict[str, Any], *, completed: dict[str, bool] | None = None) -> str:
    done = completed if completed is not None else infer_completed(proj)
    for sid, _ in STAGES:
        if not done.get(sid):
            return sid
    return "generate_images"


def sync_workflow(proj: dict[str, Any], *, prefer_explicit: bool = True) -> dict[str, Any]:
    wf = ensure_workflow(proj)
    inferred = infer_completed(proj)
    completed = dict(wf.get("completed") or {})
    for sid in STAGE_IDS:
        if prefer_explicit and completed.get(sid):
            pass
        if inferred.get(sid):
            completed[sid] = True
        elif sid not in completed:
            completed[sid] = False
    wf["completed"] = completed
    wf["freezes"] = infer_freezes(proj, completed)
    wf["stage"] = infer_stage(proj, completed=completed)
    proj["workflow"] = wf
    return wf


def mark_completed(proj: dict[str, Any], stage: str) -> dict[str, Any]:
    if stage not in STAGE_IDS:
        raise ValueError(f"unknown workflow stage: {stage}")
    wf = ensure_workflow(proj)
    idx = STAGE_IDS.index(stage)
    for sid in STAGE_IDS[: idx + 1]:
        wf["completed"][sid] = True
    # freeze gates
    if stage == "purify":
        # 提纯只锁定规划；设定集（角色/场景）冻结在集解析确认后
        pass
    if stage == "episode_parse":
        wf["freezes"]["setting_pack"] = True
        render = dict(proj.get("render") or {})
        render["confirmed"] = True
        render["frozen"] = True
        proj["render"] = render
        locks = dict(proj.get("locks") or {})
        style = dict(locks.get("style") or {})
        style["frozen"] = True
        style["freeze_note"] = "设定集已冻结：分集大纲与角色/场景清单已确认"
        locks["style"] = style
        proj["locks"] = locks
    if stage == "scene_refs":
        wf["freezes"]["visual_constitution"] = True
        locks = dict(proj.get("locks") or {})
        locks["visual_frozen"] = True
        proj["locks"] = locks
    if stage == "analyze_episodes":
        wf["freezes"]["shot_table"] = True
    wf["stage"] = infer_stage(proj, completed=wf["completed"])
    proj["workflow"] = wf
    proj["phase"] = wf["stage"]
    return wf


def previous_incomplete(proj: dict[str, Any], stage: str) -> str | None:
    if stage not in STAGE_IDS:
        return "analyze_novel"
    wf = sync_workflow(proj)
    completed = wf.get("completed") or {}
    idx = STAGE_IDS.index(stage)
    for sid in STAGE_IDS[:idx]:
        if not completed.get(sid):
            return sid
    return None


class WorkflowGateError(RuntimeError):
    def __init__(self, need_stage: str, trying: str, message: str | None = None):
        self.need_stage = need_stage
        self.trying = trying
        label = STAGE_LABELS.get(need_stage, need_stage)
        trying_label = STAGE_LABELS.get(trying, trying)
        msg = message or f"请先完成「{label}」，再进入「{trying_label}」"
        super().__init__(msg)


def require_stage(proj: dict[str, Any], stage: str) -> None:
    sync_workflow(proj)
    missing = previous_incomplete(proj, stage)
    if missing:
        raise WorkflowGateError(missing, stage)


def require_completed(proj: dict[str, Any], stage: str) -> None:
    wf = sync_workflow(proj)
    if not (wf.get("completed") or {}).get(stage):
        require_stage(proj, stage)
        nxt = STAGE_IDS[min(STAGE_IDS.index(stage) + 1, len(STAGE_IDS) - 1)]
        raise WorkflowGateError(stage, nxt)


def require_freeze(proj: dict[str, Any], freeze_key: str, *, trying: str = "") -> None:
    wf = sync_workflow(proj)
    if not (wf.get("freezes") or {}).get(freeze_key):
        labels = {
            "setting_pack": "设定集冻结（模块一：请先完成集解析并确认角色/场景清单）",
            "visual_constitution": "视觉宪法冻结（模块二：请先完成人物定妆与场景入库）",
            "shot_table": "分镜表冻结（模块三：请先完成切片对镜）",
        }
        raise WorkflowGateError(
            freeze_key,
            trying or "next",
            message=labels.get(freeze_key, f"请先通过闸门：{freeze_key}"),
        )


def page_allowed(proj: dict[str, Any], page: str) -> tuple[bool, str | None]:
    if page in {"analyze"}:
        return True, None
    if page == "purify":
        missing = previous_incomplete(proj, "purify")
        if missing == "analyze_novel":
            return False, "analyze_novel"
        return True, None
    if page == "cast":
        miss = previous_incomplete(proj, "cast_characters")
        if miss:
            return False, miss
        if not _has_episode_parse(proj):
            return False, "episode_parse"
        if not ((proj.get("workflow") or {}).get("freezes") or {}).get("setting_pack"):
            return False, "setting_pack"
        return True, None
    if page == "scenes":
        miss = previous_incomplete(proj, "scene_refs")
        return (False, miss) if miss else (True, None)
    if page == "episode_parse":
        # 进入集解析页：提纯（保存规划）须完成
        miss = previous_incomplete(proj, "episode_parse")
        return (False, miss) if miss else (True, None)
    if page == "episodes":
        # 集列表：大纲出来后即可看 N 张卡片（不必等场景入库）
        miss = previous_incomplete(proj, "episode_parse")
        if miss:
            return False, miss
        if not _has_episode_parse(proj):
            return False, "episode_parse"
        return True, None
    if page in {"images", "detail"}:
        # detail 是切片对镜工作台本身，只要求前一步（场景入库）完成；
        # images 才要求切片对镜完成。
        want = "generate_images" if page == "images" else "scene_refs"
        miss = previous_incomplete(proj, want)
        return (False, miss) if miss else (True, None)
    if page == "export":
        miss = previous_incomplete(proj, "generate_images")
        # export requires at least images started/done — soft: require analyze_episodes
        if previous_incomplete(proj, "analyze_episodes"):
            return False, previous_incomplete(proj, "analyze_episodes")
        return True, None
    if page in {"assets", "library"}:
        miss = previous_incomplete(proj, "cast_characters")
        return (False, miss) if miss else (True, None)
    return True, None


def status_payload(proj: dict[str, Any]) -> dict[str, Any]:
    wf = sync_workflow(proj)
    completed = wf.get("completed") or {}
    freezes = wf.get("freezes") or {}
    steps = []
    for sid, label in STAGES:
        steps.append(
            {
                "id": sid,
                "label": label,
                "done": bool(completed.get(sid)),
                "current": wf.get("stage") == sid,
                "agent": STAGE_AGENTS.get(sid, ""),
            }
        )
    modules = []
    for m in MODULES:
        mods_done = all(completed.get(s) for s in m["stages"])
        modules.append(
            {
                "id": m["id"],
                "label": m["label"],
                "stages": list(m["stages"]),
                "done": mods_done,
                "freeze_after": m.get("freeze_after"),
                "freeze_label": m.get("freeze_label") or "",
                "frozen": bool(freezes.get(
                    "setting_pack" if m["id"] == "m1_planning"
                    else "visual_constitution" if m["id"] == "m2_assets"
                    else "shot_table" if m["id"] == "m3_shots"
                    else ""
                )) if m.get("freeze_after") else False,
            }
        )
    return {
        "stage": wf.get("stage"),
        "stage_label": STAGE_LABELS.get(str(wf.get("stage") or ""), ""),
        "completed": completed,
        "freezes": freezes,
        "steps": steps,
        "modules": modules,
        "order": list(STAGE_IDS),
        "library_layers": {
            "input": ["novel_analysis", "purify", "setting_pack"],
            "assets": ["locks.characters", "locks.locations", "bg_library", "voice_map"],
            "products": ["episodes[].clips.assets.storyboard", "tts", "clip", "assemble"],
        },
    }


def confirm_scene_script(
    proj: dict[str, Any],
    episode_id: str | int,
    scene_id: str,
    *,
    confirmed: bool = True,
) -> dict[str, Any]:
    """Record per-scene script confirmation before batch rendering to reduce rework."""
    wf = proj.setdefault("workflow", {})
    sc_map = wf.setdefault("scene_confirmations", {})
    ep_key = str(episode_id)
    ep_map = sc_map.setdefault(ep_key, {})
    ep_map[str(scene_id)] = bool(confirmed)
    return dict(ep_map)


def is_scene_script_confirmed(
    proj: dict[str, Any],
    episode_id: str | int,
    scene_id: str,
) -> bool:
    sc_map = ((proj or {}).get("workflow") or {}).get("scene_confirmations") or {}
    ep_map = sc_map.get(str(episode_id)) or {}
    return bool(ep_map.get(str(scene_id)))


def unconfirmed_scenes(
    proj: dict[str, Any],
    episode_id: str | int,
    scene_ids: list[str],
) -> list[str]:
    return [str(sid) for sid in (scene_ids or []) if not is_scene_script_confirmed(proj, episode_id, str(sid))]


def require_scene_confirmed(
    proj: dict[str, Any],
    episode_id: str | int,
    scene_id: str,
) -> None:
    if not is_scene_script_confirmed(proj, episode_id, scene_id):
        raise WorkflowGateError(
            "scene_script_confirm",
            f"render:{episode_id}:{scene_id}",
            f"场次 {scene_id}（第 {episode_id} 集）剧本尚未逐场确认，请先确认该场剧本后再批量出片以减少返工。",
        )

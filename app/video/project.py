"""Video project persistence under data/novels/{id}/video/."""

from __future__ import annotations

import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def video_dir(store_root: Path, novel_id: str) -> Path:
    path = store_root / "novels" / novel_id / "video"
    path.mkdir(parents=True, exist_ok=True)
    return path


def project_path(store_root: Path, novel_id: str) -> Path:
    return video_dir(store_root, novel_id) / "project.json"


def project_exists(store_root: Path, novel_id: str) -> bool:
    return project_path(store_root, novel_id).exists()


def empty_project(novel_id: str, title: str = "") -> dict[str, Any]:
    return {
        "novel_id": novel_id,
        "title": title,
        "aspect": "16:9",
        "status": "new",  # new|purifying|awaiting_script_review|crew|queued|done|error
        "phase": "",
        "created_at": _now(),
        "updated_at": _now(),
        "cover": "",
        "purify": {},
        "duration": {
            "status": "pending",
            "total_sec": 0,
            "clip_sec_default": 10,
            "suggest": {},
            "confirmed": False,
        },
        "render": {
            "aspect": "16:9",
            "resolution": "1080p",
            "width": 1920,
            "height": 1080,
            "style": "live",
            "style_label": "真人",
            "video_kind": "short_drama",
            "video_kind_label": "短剧场次",
            "confirmed": False,
        },
        "episode_count": 1,
        "reviews": {
            "script": {"pass": None, "notes": "", "by": ""},
            "look": {"pass": None, "notes": ""},
        },
        "locks": {
            "style": {
                "seed": "",
                "palette": "",
                "lens": "",
                "medium": "真人",
                "aspect": "16:9",
                "visual_style": "live",
                "resolution": "1080p",
                "size": [1920, 1080],
            },
            "characters": [],
            "locations": [],
        },
        "episodes": [],
        "queue": [],
        "queue_cursor": 0,
        "error": "",
        "providers": {
            # image: Comfy/Flux if :8188 起来，否则 SDXL-turbo + IP-Adapter
            "image": "auto",
            "tts": "edge",  # edge-tts · 一人一声（locks.voice_map）
            "video": "ltx",  # LTX-2.5 only（失败硬报错，禁止回落 Wan/SVD/KenBurns）
            "render": {},
        },
    }


def load_project(store_root: Path, novel_id: str) -> dict[str, Any]:
    path = project_path(store_root, novel_id)
    if not path.exists():
        raise FileNotFoundError(novel_id)
    data = json.loads(path.read_text(encoding="utf-8"))
    data.setdefault("episodes", [])
    data.setdefault("queue", [])
    data.setdefault("reviews", {})
    data.setdefault("locks", empty_project(novel_id)["locks"])
    data.setdefault("duration", empty_project(novel_id)["duration"])
    data.setdefault("providers", empty_project(novel_id)["providers"])
    data.setdefault("render", empty_project(novel_id)["render"])
    data.setdefault("episode_count", 1)
    data.setdefault("aspect", "16:9")
    return data


def save_project(store_root: Path, project: dict[str, Any]) -> dict[str, Any]:
    novel_id = project["novel_id"]
    project["updated_at"] = _now()
    folder = video_dir(store_root, novel_id)
    path = folder / "project.json"
    # 唯一 tmp，避免并发 save 互相 replace 掉对方的 .tmp
    import os
    import time as _time

    tmp = folder / f"project.json.tmp.{os.getpid()}.{int(_time.time() * 1000)}"
    payload = json.dumps(project, ensure_ascii=False, indent=2) + "\n"
    tmp.write_text(payload, encoding="utf-8")
    last_err: Exception | None = None
    for _ in range(5):
        try:
            os.replace(tmp, path)
            last_err = None
            break
        except FileNotFoundError as exc:
            # 偶发：tmp 被别的进程挪走；重写再替
            last_err = exc
            tmp.write_text(payload, encoding="utf-8")
            _time.sleep(0.02)
        except OSError as exc:
            last_err = exc
            _time.sleep(0.02)
    if last_err is not None:
        # 最后兜底直写（仍可能竞态，但比 500 整页挂掉好）
        path.write_text(payload, encoding="utf-8")
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    return project


def ensure_project(store_root: Path, novel_id: str, title: str = "") -> dict[str, Any]:
    if project_exists(store_root, novel_id):
        return load_project(store_root, novel_id)
    proj = empty_project(novel_id, title=title)
    return save_project(store_root, proj)


def clip_dir(store_root: Path, novel_id: str, ep: int, clip_id: str) -> Path:
    path = video_dir(store_root, novel_id) / "episodes" / f"E{ep:02d}" / "clips" / clip_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def export_video_zip(store_root: Path, novel_id: str) -> Path:
    folder = video_dir(store_root, novel_id)
    proj = load_project(store_root, novel_id)
    title = proj.get("title") or novel_id
    safe = "".join(ch for ch in title if ch.isalnum() or ch in "._-（）()《》") or novel_id
    out = folder / f"{safe}-video.zip"
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fp in sorted(folder.rglob("*")):
            if fp.is_file() and fp.name != out.name and "tmp" not in fp.name:
                zf.write(fp, arcname=f"{safe}-video/{fp.relative_to(folder).as_posix()}")
    return out


def progress_snapshot(project: dict[str, Any]) -> dict[str, Any]:
    queue = project.get("queue") or []
    cursor = int(project.get("queue_cursor") or 0)
    remaining = max(0, len(queue) - cursor)
    current = queue[cursor] if 0 <= cursor < len(queue) else None
    episodes = project.get("episodes") or []
    total_clips = sum(len(ep.get("clips") or []) for ep in episodes)
    done_clips = 0
    filmed_clips = 0
    storyboarded_clips = 0
    for ep in episodes:
        for cl in ep.get("clips") or []:
            assets = cl.get("assets") or {}
            st = str(cl.get("status") or "")
            has_sb = bool(assets.get("storyboard")) or st in {
                "storyboarded",
                "voiced",
                "tts_approved",
                "rendered",
                "approved",
                "assembled",
                "done",
            }
            has_film = bool(assets.get("clip")) or st in {"rendered", "approved", "assembled", "done"}
            if has_sb:
                storyboarded_clips += 1
            if has_film:
                filmed_clips += 1
            # 有成片即计入进度（与磁盘同步）；approved 也算
            if has_film or st in {"approved", "assembled", "done"}:
                done_clips += 1
    qlen = len(queue)
    queue_pct = int(100 * cursor / qlen) if qlen else (100 if project.get("status") == "done" else 0)
    st = str(project.get("status") or "")
    phase = str(project.get("phase") or "")
    # 全链路里程碑（两阶段提纯 → 定妆 → 队列 → 完成）
    pipe_ids = ["outline", "slice", "confirm", "cast", "queue", "done"]
    pipe_labels = {
        "outline": "A·分集规划",
        "slice": "B·分片分析",
        "confirm": "确认设定",
        "cast": "定妆/分镜包装",
        "queue": "分镜·配音·成片",
        "done": "完成",
    }
    has_outline_eps = bool(
        (project.get("episode_outline") or project.get("screenplay") or {}).get("episodes")
    )
    outline_ok = bool(project.get("outline_confirmed")) or st in {
        "awaiting_outline_review",  # 大纲已出，待人确认（不算假 purifying）
        "awaiting_parse",
        "densifying",
        "awaiting_script_review",
        "crew",
        "ready",
        "queued",
        "running_queue",
        "generating",
        "done",
    } or (st == "awaiting_outline_review" and has_outline_eps)
    slice_ok = st in {
        "awaiting_script_review",
        "crew",
        "ready",
        "queued",
        "running_queue",
        "generating",
        "done",
    } and (project.get("screenplay") or {}).get("phase") in {"densified", "screenplay", None} and int(
        (project.get("screenplay") or {}).get("clip_count") or 0
    ) > 0
    # 若已确认剧本/建集，视作分片完成
    if st in {"crew", "ready", "queued", "running_queue", "generating", "done"}:
        slice_ok = True
    confirm_ok = bool((project.get("duration") or {}).get("confirmed")) or st in {
        "crew",
        "ready",
        "queued",
        "running_queue",
        "generating",
        "done",
    }
    cast_ok = st in {"ready", "queued", "running_queue", "generating", "done"} or (
        bool((project.get("locks") or {}).get("characters")) and confirm_ok and st != "crew"
    )
    if st == "crew":
        cast_ok = False  # 定妆进行中
    queue_ok = st == "done" or (total_clips > 0 and done_clips >= total_clips and remaining == 0 and st in {"ready", "done"})
    done_ok = st == "done"
    done_flags = {
        "outline": outline_ok,
        "slice": slice_ok,
        "confirm": confirm_ok,
        "cast": cast_ok or (st in {"ready", "queued", "running_queue", "generating", "done"}),
        "queue": queue_ok or done_ok,
        "done": done_ok,
    }
    # 当前步：第一个未完成
    current_pipe = "outline"
    for pid in pipe_ids:
        if not done_flags.get(pid):
            current_pipe = pid
            break
    else:
        current_pipe = "done"
    # 进行中覆盖（phase/status）——勿把 outline_review / 待确认当成 purifying 半格假进度
    if st == "purifying" or (phase in {"outline", "director"} and st not in {
        "awaiting_outline_review",
        "awaiting_parse",
        "awaiting_script_review",
    }):
        current_pipe = "outline"
        done_flags["outline"] = False
    elif st in {"densifying"} or phase in {"slice"}:
        current_pipe = "slice"
        done_flags["slice"] = False
    elif st == "awaiting_outline_review":
        # 大纲已生成：A 步完成，停在「待确认→分片」
        current_pipe = "slice"
        done_flags["outline"] = True
        done_flags["slice"] = False
    elif st == "awaiting_parse":
        current_pipe = "slice"
        done_flags["outline"] = True
    elif st == "awaiting_script_review":
        current_pipe = "confirm"
        done_flags["outline"] = True
        done_flags["slice"] = True
    elif st == "crew" or phase in {"crew_pack"}:
        current_pipe = "cast"
        done_flags["cast"] = False
    elif st in {"queued", "running_queue", "generating"}:
        current_pipe = "queue"
    elif st == "done":
        current_pipe = "done"

    done_n = sum(1 for pid in pipe_ids if done_flags.get(pid) and pid != current_pipe)
    # 当前步算半格；完成步全计
    pipe_pct = int(round(100 * (done_n + (0.45 if current_pipe != "done" and not done_ok else 0)) / max(1, len(pipe_ids))))
    if done_ok:
        pipe_pct = 100
    elif st == "awaiting_outline_review":
        # 明确待确认，避免一直显示 ~8% 假「规划中」
        pipe_pct = max(pipe_pct, 18)
    elif st in {"awaiting_parse", "awaiting_script_review"}:
        pipe_pct = max(pipe_pct, 22 if st == "awaiting_parse" else 28)
    elif total_clips > 0 and current_pipe == "queue":
        # 队列阶段掺片进度
        clip_pct = int(100 * min(done_clips, total_clips) / total_clips)
        pipe_pct = min(99, 70 + int(clip_pct * 0.28))

    # A 进行中：用 purify_progress.pct 覆盖里程碑半格，给任务条真实%
    pp = project.get("purify_progress") or {}
    if st == "purifying" and isinstance(pp, dict):
        try:
            live = int(pp.get("pct") or 0)
        except (TypeError, ValueError):
            live = 0
        if live > 0:
            pipe_pct = max(pipe_pct, min(18, live))

    step_agents = list(project.get("step_agents") or [])[-8:]
    last_agent = step_agents[-1] if step_agents else None
    return {
        "status": project.get("status"),
        "phase": project.get("phase"),
        "episodes": len(episodes),
        "clips_total": total_clips,
        "clips_done": done_clips,
        "clips_filmed": filmed_clips,
        "clips_storyboarded": storyboarded_clips,
        "queue_remaining": remaining,
        "queue_cursor": cursor,
        "queue_pct": queue_pct,
        "pipeline_pct": pipe_pct,
        "pipeline_current": current_pipe,
        "purify_progress": dict(pp) if isinstance(pp, dict) and pp else None,
        "pipeline_steps": [
            {
                "id": pid,
                "label": pipe_labels[pid],
                "state": (
                    "done"
                    if done_flags.get(pid) and pid != current_pipe
                    else ("current" if pid == current_pipe else "todo")
                ),
            }
            for pid in pipe_ids
        ],
        "step_agents": step_agents,
        "current_agent": (last_agent or {}).get("agent") or "",
        "current_skill": (last_agent or {}).get("skill") or "",
        "current": current,
        "duration": project.get("duration"),
        "error": project.get("error") or "",
        "cover": project.get("cover") or "",
        "parse_episodes": list(project.get("parse_episodes") or []),
        "outline_confirmed": bool(project.get("outline_confirmed")),
        "densify_progress": dict(project.get("densify_progress") or {}) or None,
    }

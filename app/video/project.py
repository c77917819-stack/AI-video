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
        "type": "",  # short_drama（短剧编剧底稿）| 旧项目留空/原值
        "aspect": "16:9",
        "status": "new",  # new|purifying|awaiting_script_review|crew|queued|done|error
        "phase": "analyze_novel",
        "workflow": {
            "stage": "analyze_novel",
            "completed": {
                "analyze_novel": False,
                "purify": False,
                "cast_characters": False,
                "scene_refs": False,
                "analyze_episodes": False,
                "generate_images": False,
            },
        },
        "novel_analysis": {},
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
            "resolution": "720p",
            "width": 1280,
            "height": 720,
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
        "asset_library": {
            "clothing": [],  # 服装资产：{id,name,ref_images,prompt}
            "characters": [],
            "scenes": [],
            "voices": [],
        },
        "locks": {
            "style": {
                "seed": "",
                "palette": "",
                "lens": "",
                "medium": "真人",
                "aspect": "16:9",
                "visual_style": "live",
                "resolution": "720p",
                "size": [1280, 720],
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
            "tts": "cosyvoice2",  # CosyVoice2-0.5B · 一人一声（locks.voice_map）克隆音色；不可用时自动回退 edge-tts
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
    data.setdefault("type", "")
    data.setdefault("workflow", empty_project(novel_id)["workflow"])
    data.setdefault("novel_analysis", {})
    data.setdefault("asset_library", empty_project(novel_id).get("asset_library") or {"clothing": [], "characters": [], "scenes": [], "voices": []})
    try:
        from app.video.workflow import sync_workflow

        sync_workflow(data)
    except Exception:
        pass
    return data


def save_project(store_root: Path, project: dict[str, Any]) -> dict[str, Any]:
    from app.filelock import file_lock

    novel_id = project["novel_id"]
    project["updated_at"] = _now()
    folder = video_dir(store_root, novel_id)
    folder.mkdir(parents=True, exist_ok=True)
    lock_path = Path(store_root) / "locks" / f"project-{novel_id}.lock"
    with file_lock(lock_path):
        path = folder / "project.json"
        tmp = folder / "project.json.tmp"
        tmp.write_text(json.dumps(project, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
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
        "current": current,
        "duration": project.get("duration"),
        "error": project.get("error") or "",
        "cover": project.get("cover") or "",
    }

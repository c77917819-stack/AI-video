"""Read/query/control helpers exposed to chat agents (方案 §6/§7/§8).

所有数字/状态都由这里读真实数据后输出，模型只负责组织语言，不编造。
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_TZ = timezone(timedelta(hours=8))


def _now_str(ts: float | None = None) -> str:
    d = datetime.fromtimestamp(ts if ts is not None else time.time(), tz=_TZ)
    return d.strftime("%Y-%m-%d %H:%M:%S")


def fmt_ts(value: Any) -> str:
    """ISO / epoch → Asia/Shanghai 'YYYY-MM-DD HH:MM:SS'; malformed → ''. """
    if value in (None, ""):
        return ""
    raw = str(value).strip()
    try:
        if raw.isdigit():
            return _now_str(float(raw))
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_TZ)
        return dt.astimezone(_TZ).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return raw[:19]


# ---------------------------------------------------------------------------
# Basic loaders
# ---------------------------------------------------------------------------


def novel_dir(store, novel_id: str) -> Path:
    return Path(store.novels) / str(novel_id)


def load_project(store, novel_id: str) -> dict | None:
    path = novel_dir(store, novel_id) / "video" / "project.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def save_project(store, novel_id: str, proj: dict) -> None:
    from app.filelock import file_lock

    path = novel_dir(store, novel_id) / "video" / "project.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = Path(store.root) / "locks" / f"project-{novel_id}.lock"
    with file_lock(lock_path):
        tmp = path.with_name("project.json.tmp")
        tmp.write_text(json.dumps(proj, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)


def resolve_novel_id(store, novel_id: str = "", chat: dict | None = None) -> str:
    nid = str(novel_id or "").strip()
    if nid:
        try:
            store.load_novel(nid)
            return nid
        except Exception:
            pass
    if isinstance(chat, dict):
        cid = str(chat.get("novel_id") or "").strip()
        if cid:
            try:
                store.load_novel(cid)
                return cid
            except Exception:
                pass
    # 未关联作品时不允许猜测/借用最近作品：首页未绑定作品只能构思/解析/出确认卡，
    # 禁止对某部作品执行查询数据/改数据/停任务（需先在书架打开作品或由对话创建后绑定）。
    return ""


# ---------------------------------------------------------------------------
# Task snapshot
# ---------------------------------------------------------------------------


def _as_bool(v: Any) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in {"1", "true", "yes", "on"}
    return bool(v)


def _routing_summary(store) -> dict[str, Any]:
    try:
        cfg = store.load_settings() or {}
        vr = cfg.get("video_routing") or {}
    except Exception:
        vr = {}
    budget = vr.get("budget_per_episode")
    apis = []
    for api in vr.get("apis") or []:
        if not isinstance(api, dict):
            continue
        apis.append(
            {
                "id": api.get("id"),
                "name": api.get("name") or api.get("id"),
                "enabled": bool(api.get("enabled", True)),
                "priority": api.get("priority"),
                "cost_limit": api.get("cost_limit"),
            }
        )
    runtime: dict[str, Any] = {}
    try:
        from app.video.provider_registry import get_routing_runtime

        runtime = get_routing_runtime().get_status_snapshot() or {}
    except Exception:
        runtime = {}
    return {
        "budget_per_episode": budget,
        "local_enabled": bool(vr.get("local_enabled", True)),
        "h3_enabled": bool(vr.get("h3_enabled", True)),
        "ltx_enabled": bool(vr.get("ltx_enabled", True)),
        "allow_complex_api": bool(vr.get("allow_complex_api", True)),
        "allow_upgrade": bool(vr.get("allow_upgrade", True)),
        "allow_fallback": bool(vr.get("allow_fallback", True)),
        "lipsync_policy": vr.get("lipsync_policy") or "",
        "apis": apis,
        "runtime": runtime,
    }


def task_snapshot(store, novel_id: str = "", chat: dict | None = None) -> dict[str, Any]:
    """真实任务快照：进度条/阶段/队列/本地·API/预算/失败/可执行操作。"""
    from app.jobctl import CONTROL

    nid = resolve_novel_id(store, novel_id, chat)
    snap: dict[str, Any] = {
        "type": "task_snapshot",
        "novel_id": nid,
        "title": "",
        "active": False,
        "paused": False,
        "status": "idle",
        "status_label": "空闲",
        "task": "",
        "stage": "",
        "stage_label": "",
        "current": "",
        "current_step": "",
        "percent": 0,
        "total": 0,
        "finished": 0,
        "queue_remaining": 0,
        "local_count": 0,
        "api_count": 0,
        "failed_count": 0,
        "failed_ids": [],
        "denoise": "",
        "decode": "",
        "eta_hours": None,
        "avg_clip_sec": None,
        "budget": None,
        "budget_cap": None,
        "cost": 0.0,
        "h3": {},
        "control": {"pause": False, "stop": False, "skip": False},
        "actions": [],
        "message": "",
        "updated_at": _now_str(),
        "updated_human": "",
        "source_ts": "",
    }
    if not nid:
        snap["actions"] = ["刷新任务状态"]
        return snap
    try:
        novel = store.load_novel(nid)
    except Exception:
        return snap
    meta = novel.get("meta") or {}
    snap["title"] = meta.get("title") or "未命名"
    run = novel.get("run") or {}
    proj = load_project(store, nid) or {}
    h3 = proj.get("h3_batch") or run.get("h3_batch") or {}
    if not isinstance(h3, dict):
        h3 = {}
    control = CONTROL.snapshot(nid)
    snap["control"] = {k: bool(control.get(k)) for k in ("pause", "stop", "skip")}

    # ---- clips stats ----
    clips: list[dict] = []
    for ep in proj.get("episodes") or []:
        if isinstance(ep, dict):
            for cl in ep.get("clips") or []:
                if isinstance(cl, dict):
                    clips.append(cl)
    total_clips = len(clips)

    def _clip_done(cl: dict) -> bool:
        st = str(cl.get("status") or "")
        assets = cl.get("assets") or {}
        if str(assets.get("video") or "").strip():
            return True
        if str(assets.get("clip_file") or "").strip():
            return True
        return st in {"rendered", "done", "approved", "video_approved", "assembled", "exported"}

    def _clip_failed(cl: dict) -> bool:
        st = str(cl.get("status") or "")
        assets = cl.get("assets") or {}
        return bool(assets.get("error")) or st in {"failed", "error", "decode_failed", "needs_retry"}

    def _clip_engine(cl: dict) -> str:
        assets = cl.get("assets") or {}
        rm = assets.get("render_meta") or {}
        if isinstance(rm, dict):
            eng = str(rm.get("video_engine") or rm.get("engine") or rm.get("provider") or "")
            if eng:
                return eng
        return str(assets.get("video_engine") or assets.get("engine") or "")

    done_clips = sum(1 for cl in clips if _clip_done(cl))
    local_n = 0
    api_n = 0
    for cl in clips:
        eng = _clip_engine(cl).lower()
        if not eng:
            continue
        if eng.startswith("api") or "minimax" in eng or "kling" in eng or "api_" in eng:
            api_n += 1
        else:
            local_n += 1

    failed_ids = list(h3.get("decode_failed_ids") or [])
    failed_ids += [str(cl.get("id")) for cl in clips if _clip_failed(cl) and str(cl.get("id")) not in failed_ids]
    failed_ids = list(dict.fromkeys([x for x in failed_ids if x]))

    # ---- progress numbers ----
    h3_denoised = int(h3.get("denoised") or 0)
    h3_spec = int(h3.get("batch_total") or h3.get("spec_total") or 0)
    h3_pending = h3.get("pending_decode")
    if h3_pending is None:
        h3_pending = h3.get("denoised_pending_decode")
    h3_total = int(h3.get("total") or total_clips or 0)
    h3_finished = int(h3.get("finished") or h3.get("videos_ready") or done_clips or 0)
    percent = int(round(float(h3.get("percent") or run.get("progress") or 0)))
    if not percent and h3_total:
        percent = int(round(h3_finished * 100 / max(1, h3_total)))
    snap["percent"] = max(0, min(100, percent))
    snap["total"] = h3_total or total_clips
    snap["finished"] = h3_finished or done_clips
    snap["local_count"] = local_n
    snap["api_count"] = api_n
    snap["failed_count"] = len(failed_ids)
    snap["failed_ids"] = failed_ids[:40]
    snap["denoise"] = f"{h3_denoised} / {h3_spec}" if h3_spec else ""
    if h3_spec:
        snap["decode"] = f"{int(h3.get('decoded') or 0)} / {h3_spec}（待解码 {int(h3_pending or 0)}）"
    snap["eta_hours"] = h3.get("eta_hours")
    snap["avg_clip_sec"] = h3.get("avg_clip_sec")

    stage = str(h3.get("stage") or run.get("clip_step") or run.get("step") or "")
    snap["stage"] = stage
    stage_labels = {
        "first_frame": "首帧",
        "encode": "编码",
        "denoise": "去噪",
        "decode": "解码出片",
        "review": "审片",
        "h3_render": "H3 渲染",
        "storyboard": "分镜",
        "image_review": "分镜审",
        "video": "视频生成",
        "assemble": "合成",
        "done": "完成",
    }
    snap["stage_label"] = stage_labels.get(stage, stage or "")
    cur = h3.get("current")
    if isinstance(cur, dict):
        cur_clip = str(cur.get("clip") or "")
        cur_n = str(cur.get("n") or "")
        snap["current"] = cur_clip
        snap["current_step"] = cur_n
    else:
        snap["current"] = str(run.get("clip_id") or "")
        snap["current_step"] = str(run.get("clip_step_label") or run.get("clip_step") or "")
    snap["message"] = str(
        h3.get("message") or run.get("message") or ""
    )
    snap["task"] = str(run.get("task") or "")
    snap["queue_remaining"] = int(h3.get("remaining") or run.get("queue_remaining") or 0)
    # 队列里尚未处理的步数（project.queue - cursor）
    queue = proj.get("queue") or []
    cursor = int(proj.get("queue_cursor") or 0)
    if queue and cursor < len(queue):
        snap["queue_remaining"] = max(snap["queue_remaining"], len(queue) - cursor)

    # ---- routing / budget / cost ----
    routing = _routing_summary(store)
    budget = routing.get("budget_per_episode")
    snap["budget_cap"] = budget
    used_cost = 0.0
    for cl in clips:
        rm = ((cl.get("assets") or {}).get("render_meta") or {})
        if isinstance(rm, dict):
            for key in ("cost", "cost_yuan", "api_cost"):
                try:
                    used_cost += float(rm.get(key) or 0)
                    break
                except Exception:
                    pass
    snap["cost"] = round(used_cost, 2)
    snap["budget"] = {"cap": budget, "used": round(used_cost, 2), "remaining": (
        round(float(budget) - used_cost, 2) if isinstance(budget, (int, float)) else None
    )}
    snap["routing"] = {
        "local_enabled": routing.get("local_enabled"),
        "h3_enabled": routing.get("h3_enabled"),
        "ltx_enabled": routing.get("ltx_enabled"),
        "allow_complex_api": routing.get("allow_complex_api"),
        "allow_upgrade": routing.get("allow_upgrade"),
        "allow_fallback": routing.get("allow_fallback"),
        "lipsync_policy": routing.get("lipsync_policy"),
        "apis": routing.get("apis"),
    }

    # ---- status ----
    alive = False
    try:
        from app.main import _job_alive  # local import to avoid cycle at module import

        alive = bool(_job_alive(nid))
    except Exception:
        alive = bool(run.get("job_alive"))
    h3_active = _as_bool(h3.get("active"))
    run_running = str(run.get("status") or "") == "running"
    if snap["control"].get("pause"):
        snap["status"] = "paused"
        snap["status_label"] = "已暂停"
        snap["active"] = False
    elif h3_active or run_running or alive:
        snap["status"] = "running"
        snap["status_label"] = "进行中"
        snap["active"] = True
    elif str(run.get("status") or "") in {"error", "failed"}:
        snap["status"] = "error"
        snap["status_label"] = "出错"
        snap["active"] = False
        snap["message"] = str(run.get("error") or run.get("message") or "")
    elif snap["total"] and snap["finished"] >= snap["total"]:
        snap["status"] = "done"
        snap["status_label"] = "已完成"
    else:
        snap["status"] = "idle"
        snap["status_label"] = "空闲"

    # timestamps (timezone-safe)
    updated = h3.get("updated_at") or run.get("updated_at") or novel.get("updated_at") or ""
    snap["source_ts"] = str(updated)
    snap["updated_human"] = fmt_ts(updated) or _now_str()

    actions = []
    if snap["active"]:
        actions += ["pause", "stop"]
    if snap["status"] == "paused":
        actions += ["resume", "stop"]
    if snap["failed_count"]:
        actions.append("retry_failed")
    if queue and cursor < len(queue):
        actions.append("clear_queue")
    actions.append("refresh")
    snap["actions"] = actions
    return snap


def task_progress_text(snap: dict[str, Any]) -> str:
    """Compact plain-text version injected into model prompt (model must not invent)."""
    if not snap or not snap.get("novel_id"):
        return "当前没有绑定作品或项目。"
    lines = [
        f"作品：《{snap.get('title')}》（novel_id={snap.get('novel_id')}）",
        f"任务状态：{snap.get('status_label')}（{snap.get('status')}） 进度 {snap.get('percent')}% "
        f"已成片 {snap.get('finished')}/{snap.get('total')} 镜",
        f"当前阶段：{snap.get('stage_label') or '—'} 当前镜头：{snap.get('current') or '—'} {snap.get('current_step') or ''}".strip(),
        f"去噪：{snap.get('denoise') or '—'} · 解码：{snap.get('decode') or '—'}",
        f"引擎分布：本地 {snap.get('local_count')} 镜 / API {snap.get('api_count')} 镜 · 失败 {snap.get('failed_count')} 镜",
        f"队列剩余：{snap.get('queue_remaining')} 步 · ETA：{('约 ' + str(snap.get('eta_hours')) + ' 小时') if snap.get('eta_hours') else '—'}",
        f"预算：已用 ¥{snap.get('cost')}/上限 ¥{(snap.get('budget') or {}).get('cap')}",
        f"状态更新时间：{snap.get('updated_human')}（Asia/Shanghai）",
    ]
    if snap.get("failed_ids"):
        lines.append("失败镜头：" + "、".join(snap["failed_ids"][:12]))
    msg = snap.get("message")
    if msg:
        lines.append(f"任务消息：{msg}")
    return "\n".join(lines)


def progress_block(snap: dict[str, Any]) -> dict[str, Any]:
    return {"type": "progress", "data": snap}


# ---------------------------------------------------------------------------
# Logs
# ---------------------------------------------------------------------------


def recent_logs(store, novel_id: str, limit: int = 80) -> dict[str, Any]:
    path = novel_dir(store, novel_id) / "task_stream.jsonl"
    lines: list[dict] = []
    if path.is_file():
        try:
            raw = path.read_text(encoding="utf-8", errors="replace").splitlines()[-max(1, int(limit)) * 2 :]
        except Exception:
            raw = []
        for ln in raw:
            ln = ln.strip()
            if not ln:
                continue
            try:
                obj = json.loads(ln)
            except Exception:
                obj = {"text": ln}
            lines.append(
                {
                    "ts": fmt_ts(obj.get("ts") or obj.get("time") or ""),
                    "kind": str(obj.get("kind") or "info"),
                    "text": str(obj.get("text") or obj.get("message") or "")[:400],
                }
            )
    lines = lines[-max(1, int(limit)) :]
    errors = [
        ln
        for ln in lines
        if ln["kind"] == "error"
        or re.search(r"Traceback|失败|异常|error|Error|超时|崩溃", ln["text"])
    ]
    return {
        "novel_id": novel_id,
        "lines": lines,
        "total": len(lines),
        "errors": errors[-20:],
        "summary": "；".join(f"{e['ts']} {e['text']}" for e in errors[-3:]) or "近期无错误日志",
    }


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------


def clips_table(
    store,
    novel_id: str,
    *,
    ep: int | None = None,
    status: str = "",
    engine: str = "",
    face: str = "",
    limit: int = 60,
    only_failed: bool = False,
) -> dict[str, Any]:
    proj = load_project(store, novel_id)
    columns = ["镜号", "集", "状态", "引擎", "人物", "时长", "画面摘要"]
    rows: list[dict[str, Any]] = []
    if not isinstance(proj, dict):
        return {
            "title": "镜头列表",
            "columns": columns,
            "rows": [],
            "note": "该作品还没有视频项目（project.json）。",
            "novel_id": novel_id,
        }
    status_f = (status or "").strip().lower()
    engine_f = (engine or "").strip().lower()
    face_f = (face or "").strip().lower()
    for ep_obj in proj.get("episodes") or []:
        if not isinstance(ep_obj, dict):
            continue
        ep_i = int(ep_obj.get("index") or ep_obj.get("episode_no") or 0)
        if ep is not None and int(ep) != ep_i:
            continue
        for cl in ep_obj.get("clips") or []:
            if not isinstance(cl, dict):
                continue
            cid = str(cl.get("id") or "")
            if not cid:
                continue
            assets = cl.get("assets") or {}
            rm = assets.get("render_meta") or {}
            st = str(cl.get("status") or assets.get("status") or "")
            eng = ""
            if isinstance(rm, dict):
                eng = str(rm.get("video_engine") or rm.get("engine") or rm.get("provider") or "")
            eng = eng or str(assets.get("video_engine") or assets.get("engine") or "")
            shot = cl.get("shot") or {}
            cast = shot.get("cast") or []
            cast_s = "、".join(str(x) for x in cast if x)
            fb = cl.get("face_binding") or {}
            if not cast_s and isinstance(fb, dict):
                cast_s = "、".join(str(x) for x in (fb.get("cast") or []) if x)
            failed = bool(assets.get("error")) or st in {"failed", "error", "decode_failed", "needs_retry"}
            if only_failed and not failed:
                continue
            if status_f:
                if status_f == "done" and not _is_done_clip(cl, st):
                    continue
                if status_f == "failed" and not failed:
                    continue
                if status_f not in {"done", "failed"} and status_f not in st.lower() and status_f != eng.lower():
                    continue
            if engine_f:
                eng_l = eng.lower()
                if engine_f in {"api", "线上"} and not ("api" in eng_l or "minimax" in eng_l or "kling" in eng_l):
                    continue
                if engine_f in {"local", "本地"} and ("api" in eng_l or "minimax" in eng_l or "kling" in eng_l):
                    continue
                if engine_f not in {"api", "线上", "local", "本地", "api"} and engine_f not in eng_l:
                    continue
            if face_f and face_f not in cast_s.lower():
                continue
            visual = str(shot.get("visual") or "")
            rows.append(
                {
                    "clip_id": cid,
                    "ep": ep_i,
                    "status": st or ("已完成" if _is_done_clip(cl, st) else "待处理"),
                    "engine": eng or "—",
                    "cast": cast_s or "—",
                    "duration": shot.get("target_sec") or "—",
                    "visual": visual[:70] + ("…" if len(visual) > 70 else ""),
                    "failed": failed,
                    "cells": [
                        cid,
                        str(ep_i),
                        st or ("已完成" if _is_done_clip(cl, st) else "待处理"),
                        eng or "—",
                        cast_s or "—",
                        str(shot.get("target_sec") or "—"),
                        visual[:36] + ("…" if len(visual) > 36 else ""),
                    ],
                }
            )
    title_parts = ["镜头列表"]
    if ep is not None:
        title_parts.append(f"第{ep}集")
    if only_failed:
        title_parts.append("仅失败")
    if engine_f:
        title_parts.append(f"引擎={engine_f}")
    total = len(rows)
    rows = rows[: max(1, int(limit))]
    return {
        "title": " · ".join(title_parts),
        "columns": columns,
        "rows": rows,
        "total": total,
        "truncated": total > len(rows),
        "note": f"共 {total} 条" + (f"，仅显示前 {len(rows)} 条" if total > len(rows) else ""),
        "novel_id": novel_id,
        "actions": ["rerun", "switch_api", "preview"],
    }


def _is_done_clip(cl: dict, st: str = "") -> bool:
    assets = cl.get("assets") or {}
    if str(assets.get("video") or "").strip() or str(assets.get("clip_file") or "").strip():
        return True
    return (st or str(cl.get("status") or "")) in {
        "rendered",
        "done",
        "approved",
        "video_approved",
        "assembled",
        "exported",
    }


def clip_detail(store, novel_id: str, clip_id: str) -> dict[str, Any]:
    proj = load_project(store, novel_id) or {}
    cid = str(clip_id or "").strip()
    for ep_obj in proj.get("episodes") or []:
        if not isinstance(ep_obj, dict):
            continue
        for cl in ep_obj.get("clips") or []:
            if str(cl.get("id") or "") == cid:
                ep_i = int(ep_obj.get("index") or 0)
                shot = cl.get("shot") or {}
                assets = cl.get("assets") or {}
                rm = assets.get("render_meta") or {}
                base = f"/api/novels/{novel_id}/video/asset"
                folder = novel_dir(store, novel_id) / "video" / "episodes" / f"E{ep_i:02d}" / "clips" / cid
                previews: list[dict[str, str]] = []
                for label, name, kind in (
                    ("分镜首帧", "storyboard.png", "image"),
                    ("成片", "clip.mp4", "video"),
                ):
                    if (folder / name).is_file() or assets.get(name) or assets.get(name.split(".")[0]):
                        rel = f"episodes/E{ep_i:02d}/clips/{cid}/{name}"
                        previews.append(
                            {"label": label, "url": f"{base}/{rel}", "kind": kind, "file": name}
                        )
                return {
                    "clip_id": cid,
                    "ep": ep_i,
                    "episode_title": ep_obj.get("title") or "",
                    "status": cl.get("status") or "",
                    "shot": {
                        "visual": shot.get("visual") or "",
                        "dialogue": shot.get("dialogue") or "",
                        "target_sec": shot.get("target_sec"),
                        "camera": shot.get("camera") or shot.get("camera_move") or "",
                        "emotion": shot.get("emotion") or "",
                        "cast": shot.get("cast") or [],
                        "ambient_sfx": shot.get("ambient_sfx") or "",
                    },
                    "face_binding": cl.get("face_binding") or {},
                    "render_meta": rm if isinstance(rm, dict) else {},
                    "previews": previews,
                    "rework_note": cl.get("manual_rework_note") or cl.get("rework_feedback") or "",
                }
    return {"error": f"未找到镜头 {cid}", "clip_id": cid, "novel_id": novel_id}


def preview_block(detail: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "preview",
        "data": {
            "title": f"镜头 {detail.get('clip_id')} · 第{detail.get('ep')}集",
            "clip_id": detail.get("clip_id"),
            "ep": detail.get("ep"),
            "visual": (detail.get("shot") or {}).get("visual") or "",
            "dialogue": (detail.get("shot") or {}).get("dialogue") or "",
            "media": detail.get("previews") or [],
            "note": "单镜重跑后可在此预览分镜首帧/成片。",
        },
    }


# ---------------------------------------------------------------------------
# Search: keyword + vector hybrid
# ---------------------------------------------------------------------------


def keyword_search(store, novel_id: str, query: str, *, limit: int = 20) -> list[dict[str, Any]]:
    nid = str(novel_id or "").strip()
    q = str(query or "").strip()
    if not nid or not q:
        return []
    terms = [t for t in re.split(r"[\s,，。；;、]+", q) if t]
    if not terms:
        terms = [q]
    hits: list[dict[str, Any]] = []

    def _score(text: str) -> float:
        t = str(text or "")
        if not t:
            return 0.0
        score = 0.0
        tl = t.lower()
        for term in terms:
            lterm = term.lower()
            c = tl.count(lterm)
            if c:
                score += c * (2.0 if len(lterm) >= 2 else 0.5)
        return score

    def _snip(text: str, term: str) -> str:
        t = str(text or "").replace("\n", " ")
        idx = t.lower().find(term.lower())
        if idx < 0:
            return t[:160]
        start = max(0, idx - 60)
        return t[start : start + 180]

    novel = None
    try:
        novel = store.load_novel(nid)
    except Exception:
        novel = None
    if isinstance(novel, dict):
        meta = novel.get("meta") or {}
        for field, label in (("title", "书名"), ("topic", "主题"), ("style", "风格"), ("user_guide", "写作要求")):
            val = str(meta.get(field) or "")
            sc = _score(val)
            if sc:
                hits.append(
                    {
                        "score": sc,
                        "kind": "setting",
                        "ref": {"type": "setting", "field": field},
                        "ref_label": f"作品设定 · {label}",
                        "text": _snip(val, terms[0]),
                        "source": "keyword",
                    }
                )
        for ch in novel.get("chapters") or []:
            num = int(ch.get("number") or 0)
            title_ch = str(ch.get("title") or "")
            outline_txt = json.dumps(ch.get("outline") or {}, ensure_ascii=False)
            body = str(ch.get("text") or ch.get("draft") or "")
            for kind, ref, label, txt in (
                ("outline", {"type": "outline", "chapter": num}, f"第{num}章 细纲", title_ch + " " + outline_txt),
                ("chapter", {"type": "chapter", "chapter": num, "title": title_ch}, f"第{num}章 {title_ch}".strip(), title_ch + " " + body),
            ):
                sc = _score(txt)
                if sc:
                    hits.append(
                        {
                            "score": sc,
                            "kind": kind,
                            "ref": ref,
                            "ref_label": label,
                            "text": _snip(txt, terms[0]),
                            "source": "keyword",
                        }
                    )
    proj = load_project(store, nid) or {}
    for ep_obj in proj.get("episodes") or []:
        if not isinstance(ep_obj, dict):
            continue
        ep_i = int(ep_obj.get("index") or 0)
        for cl in ep_obj.get("clips") or []:
            if not isinstance(cl, dict):
                continue
            cid = str(cl.get("id") or "")
            shot = cl.get("shot") or {}
            assets = cl.get("assets") or {}
            txt = " ".join(
                str(x)
                for x in (
                    cid,
                    shot.get("visual") or "",
                    shot.get("dialogue") or "",
                    assets.get("video_prompt") or "",
                )
                if x
            )
            sc = _score(txt)
            if sc:
                hits.append(
                    {
                        "score": sc,
                        "kind": "clip",
                        "ref": {"type": "clip", "clip_id": cid, "ep": ep_i},
                        "ref_label": f"镜头 {cid}",
                        "text": _snip(txt, terms[0]),
                        "source": "keyword",
                    }
                )
    # chats linked to novel
    try:
        chats_dir = Path(store.chats)
        for fp in chats_dir.glob("*.json"):
            try:
                d = json.loads(fp.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(d, dict):
                continue
            linked = str(d.get("novel_id") or "") == nid or any(
                str(m.get("novel_id") or "") == nid for m in (d.get("messages") or []) if isinstance(m, dict)
            )
            if not linked:
                continue
            for idx, m in enumerate(d.get("messages") or []):
                if not isinstance(m, dict):
                    continue
                content = str(m.get("content") or "")
                sc = _score(content)
                if sc:
                    hits.append(
                        {
                            "score": sc,
                            "kind": "chat",
                            "ref": {
                                "type": "chat",
                                "chat_id": str(d.get("id") or fp.stem),
                                "msg_idx": idx,
                                "novel_id": nid,
                            },
                            "ref_label": f"历史对话 · {d.get('title') or d.get('id') or ''} · 第{idx + 1}条",
                            "text": _snip(content, terms[0]),
                            "source": "keyword",
                        }
                    )
    except Exception:
        pass
    hits.sort(key=lambda x: x["score"], reverse=True)
    return hits[: max(1, int(limit))]


def hybrid_search(store, novel_id: str, query: str, *, limit: int = 10) -> list[dict[str, Any]]:
    """关键词 + 向量混合检索，结果带出处（章节号/镜号/对话位置）。"""
    merged: dict[tuple, dict[str, Any]] = {}
    for h in keyword_search(store, novel_id, query, limit=max(limit * 2, 12)):
        key = json.dumps(h.get("ref") or {}, sort_keys=True, ensure_ascii=False) + "|" + str(h.get("text") or "")[:40]
        item = dict(h)
        item["keyword_score"] = float(item.pop("score", 0.0))
        item["score"] = item["keyword_score"]
        item["sources"] = ["keyword"]
        merged[key] = item
    try:
        from app import chat_vectors

        for h in chat_vectors.search(store, novel_id, query, top_k=max(limit * 2, 12)):
            key = json.dumps(h.get("ref") or {}, sort_keys=True, ensure_ascii=False) + "|" + str(h.get("text") or "")[:40]
            if key in merged:
                merged[key]["vector_score"] = h.get("score")
                merged[key]["score"] = merged[key]["score"] + float(h.get("score") or 0) * 3.0
                merged[key]["sources"].append("vector")
            else:
                item = dict(h)
                item["vector_score"] = float(item.pop("score", 0.0))
                item["score"] = item["vector_score"] * 3.0
                item["sources"] = ["vector"]
                merged[key] = item
    except Exception:
        pass
    out = sorted(merged.values(), key=lambda x: x.get("score") or 0, reverse=True)
    return out[: max(1, int(limit))]


def search_block(title: str, hits: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "type": "table",
        "data": {
            "title": title,
            "columns": ["相关度", "类型", "出处", "摘要（点击可核对原文）"],
            "rows": [
                {
                    "cells": [
                        f"{float(h.get('score') or 0):.2f}",
                        {"setting": "设定", "outline": "细纲", "chapter": "正文", "clip": "镜头", "script": "剧本", "chat": "历史对话"}.get(
                            str(h.get("kind") or ""), str(h.get("kind") or "")
                        ),
                        str(h.get("ref_label") or json.dumps(h.get("ref") or {}, ensure_ascii=False)),
                        str(h.get("text") or "")[:160],
                    ],
                    "ref": h.get("ref") or {},
                }
                for h in hits
            ],
            "sources": sorted({s for h in hits for s in (h.get("sources") or [])}),
            "note": "检索结果均带出处（章节号 / 镜号 / 对话位置）。" if hits else "未检索到相关内容。",
        },
    }


# ---------------------------------------------------------------------------
# Intent detection
# ---------------------------------------------------------------------------

TASK_INTENT_RE = re.compile(
    r"进度|任务|状态|跑到哪|到哪了|多久|还要多长|ETA|eta|卡住|卡了|失败|报错|队列|"
    r"暂停|继续|停止|停一下|跳过|重试|重跑|本地.{0,4}API|API.{0,4}本地|预算|费用|花了多少|"
    r"去噪|解码|审片|出片|渲染|显存|GPU|gpu|完成多少|几镜|多少镜"
)
TABLE_INTENT_RE = re.compile(
    r"哪些镜头|镜头列表|列出.{0,6}镜头|镜号|逐镜|哪几.{0,4}失败|失败.{0,3}(镜头|镜)|"
    r"全部镜头|分镜列表|表格|清单|列表"
)
SEARCH_INTENT_RE = re.compile(r"查找|搜一下|搜索|检索|在哪.{0,4}章|哪一章|前面写过|之前写过|设定里|第几章")
STOP_INTENT_RE = re.compile(r"^(停|停止|取消|取消回复|/stop|stop|cancel|停掉|停止回复|停止本轮)$", re.I)
CONFIRM_STOP_TASK_RE = re.compile(r"(停止|停掉|取消).{0,6}(任务|渲染|生成|队列|批处理)")
CLEAR_QUEUE_RE = re.compile(r"(清空|清掉|清除).{0,4}队列")
PAUSE_RE = re.compile(r"暂停.{0,6}(任务|渲染|生成|队列|写作)?")
RESUME_RE = re.compile(r"(继续|恢复).{0,6}(任务|渲染|生成|队列|写作|跑)")
RETRY_FAILED_RE = re.compile(r"(重试|重跑|重做).{0,6}(失败|报错|出错)")
SKIP_RE = re.compile(r"跳过.{0,4}(当前|这一|本)")


def detect_task_intent(text: str) -> bool:
    return bool(TASK_INTENT_RE.search(str(text or "")))


def detect_table_intent(text: str) -> bool:
    t = str(text or "")
    return bool(TABLE_INTENT_RE.search(t)) or ("失败" in t and bool(re.search(r"哪|列|清单|镜", t)))


def detect_search_intent(text: str) -> bool:
    return bool(SEARCH_INTENT_RE.search(str(text or "")))


def detect_clip_ids(text: str) -> list[str]:
    return list(dict.fromkeys(re.findall(r"E\d{2}_S\d{2}_\d{2}", str(text or "").upper())))


def detect_action_request(text: str, novel_id: str = "") -> dict[str, Any] | None:
    """High-risk / queue actions that require a confirmation card before executing."""
    t = str(text or "")
    if CLEAR_QUEUE_RE.search(t):
        return {
            "kind": "clear_queue",
            "title": "清空队列",
            "summary": "清空当前视频队列里尚未执行的步骤（已出成片不受影响）。",
            "risk": "medium",
            "novel_id": novel_id,
        }
    if CONFIRM_STOP_TASK_RE.search(t) and not STOP_INTENT_RE.search(t.strip()):
        return {
            "kind": "stop_task",
            "title": "停止当前任务",
            "summary": "停止当前写作/视频队列任务。后台 H3 常驻批处理需要额外停服务；不会删除已生成文件。",
            "risk": "high",
            "novel_id": novel_id,
        }
    ids = detect_clip_ids(t)
    if re.search(r"(切换|切到|换到|改用|改走|走).{0,10}(api|API|线上)", t):
        if ids or re.search(r"(镜头|镜|失败)", t):
            return {
                "kind": "switch_api",
                "title": f"切换 {len(ids)} 个镜头到线上 API" if ids else "切换失败镜头到线上 API",
                "summary": ("将以下镜头强制走线上 API 重新出片：" + "、".join(ids)) if ids else "将当前失败镜头切换到线上 API 重新出片。",
                "risk": "medium",
                "payload": {"clip_ids": ids, "from_step": "render"},
                "novel_id": novel_id,
            }
    if ids and re.search(r"(重跑|重画|重新生成|重做|redo)", t):
        return {
            "kind": "batch_retry",
            "title": f"重跑 {len(ids)} 个镜头",
            "summary": "将以下镜头重新入队：" + "、".join(ids),
            "risk": "medium",
            "payload": {"clip_ids": ids},
            "novel_id": novel_id,
        }
    return None


# ---------------------------------------------------------------------------
# Controls
# ---------------------------------------------------------------------------


def task_control(
    store,
    novel_id: str,
    action: str,
    *,
    video_pipe=None,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from app.jobctl import CONTROL

    nid = str(novel_id or "").strip()
    act = str(action or "").strip().lower()
    payload = payload or {}
    if not nid:
        return {"ok": False, "error": "没有绑定作品"}
    try:
        novel = store.load_novel(nid)
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:160]}
    run = novel.get("run") or {}
    msg = ""
    ok = True
    if act in {"pause", "暂停"}:
        CONTROL.set_pause(nid, True)
        run["status"] = "paused" if run.get("status") == "running" else run.get("status") or "paused"
        run["message"] = "已暂停（对话指令）"
        msg = "已暂停当前任务。"
    elif act in {"resume", "继续"}:
        CONTROL.set_pause(nid, False)
        if run.get("status") == "paused":
            run["status"] = "running"
        run["message"] = "已继续（对话指令）"
        msg = "已恢复/继续任务。"
    elif act in {"stop", "停止"}:
        CONTROL.request_stop(nid)
        run["interrupted"] = True
        if run.get("status") == "running":
            run["status"] = "idle"
        run["message"] = "已收到停止指令（对话）"
        msg = "已向当前任务发送停止指令；已生成的文件保留。"
    elif act in {"skip", "跳过"}:
        CONTROL.request_skip(nid)
        msg = "已请求跳过当前项。"
    elif act in {"retry_failed", "重试失败"}:
        proj = load_project(store, nid) or {}
        h3 = proj.get("h3_batch") or {}
        ids = list(payload.get("clip_ids") or h3.get("decode_failed_ids") or [])
        if not ids:
            for ep_obj in proj.get("episodes") or []:
                for cl in (ep_obj or {}).get("clips") or []:
                    if isinstance(cl, dict) and (
                        (cl.get("assets") or {}).get("error")
                        or str(cl.get("status") or "") in {"failed", "error", "decode_failed", "needs_retry"}
                    ):
                        ids.append(str(cl.get("id") or ""))
        ids = [x for x in dict.fromkeys(ids) if x]
        if not ids:
            return {"ok": True, "message": "当前没有失败镜头需要重试。", "retried": []}
        retried: list[str] = []
        failed: list[str] = []
        for cid in ids:
            ep_i = int(payload.get("ep") or 0)
            if not ep_i:
                m = re.match(r"E(\d+)_", cid)
                ep_i = int(m.group(1)) if m else 1
            if video_pipe is None:
                failed.append(cid)
                continue
            try:
                fs = str(payload.get("from_step") or "render").strip()
                if fs in {"video", "成片", "render_clip"}:
                    fs = "render"
                if fs not in {"storyboard", "image_review", "tts", "tts_review", "render", "clip_review"}:
                    fs = "render"
                video_pipe.retry_clip(nid, ep=ep_i, clip_id=cid, from_step=fs, note="对话指令重试失败镜头")
                retried.append(cid)
            except Exception as exc:  # noqa: BLE001
                failed.append(f"{cid}:{exc}")
        ok = bool(retried) or not failed
        msg = f"已重新入队 {len(retried)} 个失败镜头" + (f"；{len(failed)} 个入队失败" if failed else "")
        if retried and video_pipe is not None:
            try:
                video_pipe.drain_queue(nid)
            except Exception:
                pass
        return {"ok": ok, "message": msg, "retried": retried, "failed": failed, "snapshot": task_snapshot(store, nid)}
    elif act in {"switch_api", "切换api", "切换线上api", "api重跑"}:
        ids = [str(x).strip() for x in (payload.get("clip_ids") or []) if str(x).strip()]
        if not ids:
            ids = retry_failed_clip_list(store, nid)
        ids = [x for x in dict.fromkeys(ids) if x]
        if not ids:
            return {"ok": True, "message": "没有可切换的镜头。", "switched": [], "failed": []}
        proj = load_project(store, nid)
        if not isinstance(proj, dict):
            return {"ok": False, "error": "该作品还没有视频项目"}
        known: dict[str, int] = {}
        for ep_obj in proj.get("episodes") or []:
            if not isinstance(ep_obj, dict):
                continue
            ep_i = int(ep_obj.get("index") or ep_obj.get("episode_no") or 0)
            for cl in ep_obj.get("clips") or []:
                if isinstance(cl, dict) and str(cl.get("id") or ""):
                    known[str(cl["id"])] = ep_i
        missing = [cid for cid in ids if cid not in known]
        if missing and len(missing) == len(ids):
            return {"ok": False, "error": "未找到镜头：" + "、".join(missing[:6])}
        targets = [(cid, known[cid]) for cid in ids if cid in known]
        from_step = str(payload.get("from_step") or "render")
        if from_step not in {"storyboard", "image_review", "tts", "tts_review", "render", "clip_review"}:
            from_step = "render"
        switched: list[str] = []
        failed: list[str] = list(missing)
        for cid, ep_i in targets:
            if video_pipe is None:
                failed.append(cid)
                continue
            try:
                video_pipe.retry_clip(
                    nid,
                    ep=ep_i,
                    clip_id=cid,
                    from_step=from_step,
                    note="对话指令：切换线上 API 重跑",
                    force_api=True,
                )
                switched.append(cid)
            except Exception as exc:  # noqa: BLE001
                failed.append(f"{cid}:{exc}")
        ok = bool(switched) or not failed
        msg = f"已切换 {len(switched)} 个镜头到线上 API 并重新入队" + (f"；{len(failed)} 个失败" if failed else "")
        if switched and video_pipe is not None:
            try:
                video_pipe.drain_queue(nid)
            except Exception:
                pass
        return {"ok": ok, "message": msg, "switched": switched, "failed": failed, "snapshot": task_snapshot(store, nid)}
    elif act in {"clear_queue", "清空队列"}:
        with store.project_lock(nid):
            proj = load_project(store, nid)
            if isinstance(proj, dict):
                before = len(proj.get("queue") or [])
                cursor = int(proj.get("queue_cursor") or 0)
                proj["queue"] = (proj.get("queue") or [])[:cursor]
                save_project(store, nid, proj)
                msg = f"已清空队列里 {max(0, before - cursor)} 个待执行步骤。"
            else:
                msg = "没有可清空的队列。"
    elif act in {"refresh", "刷新"}:
        return {"ok": True, "message": "已刷新任务快照。", "snapshot": task_snapshot(store, nid)}
    else:
        return {"ok": False, "error": f"未知操作：{action}"}
    novel["run"] = run
    try:
        store.save_novel(novel)
    except Exception:
        pass
    return {"ok": ok, "message": msg, "snapshot": task_snapshot(store, nid)}


def retry_failed_clip_list(store, novel_id: str) -> list[str]:
    proj = load_project(store, novel_id) or {}
    h3 = proj.get("h3_batch") or {}
    ids = list(h3.get("decode_failed_ids") or [])
    for ep_obj in proj.get("episodes") or []:
        for cl in (ep_obj or {}).get("clips") or []:
            if not isinstance(cl, dict):
                continue
            if (cl.get("assets") or {}).get("error") or str(cl.get("status") or "") in {"failed", "error", "decode_failed", "needs_retry"}:
                ids.append(str(cl.get("id") or ""))
    return [x for x in dict.fromkeys(ids) if x]


def snippet_for_prompt(store, novel_id: str, query: str, *, limit: int = 5) -> str:
    """Retrieval context block for model prompt with citations."""
    if not novel_id or not str(query or "").strip():
        return ""
    hits = hybrid_search(store, novel_id, query, limit=limit)
    if not hits:
        return ""
    lines = ["【检索到的作品资料（必须引用出处，不得编造）】"]
    for h in hits:
        lines.append(f"- [{h.get('ref_label')}] {str(h.get('text') or '')[:220]}")
    return "\n".join(lines)

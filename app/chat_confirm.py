"""High-risk chat actions → confirmation card, with auto snapshot before writes.

方案 §6/§10:
  - 停任务、清队列，以及批量或高风险修改，先出确认卡（给出影响范围、预算变化，一键执行）。
  - 改数据前自动留快照，可撤回。
  - 确认卡点击幂等：重复点击不会重复执行。
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import app.chat_tasks as tasks_store

_TZ = timezone(timedelta(hours=8))
_lock = threading.RLock()


def _now() -> str:
    return datetime.now(_TZ).isoformat(timespec="seconds")


def confirm_dir(store) -> Path:
    d = Path(store.root) / "chat_confirm"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _path(store, confirm_id: str) -> Path:
    return confirm_dir(store) / f"{confirm_id}.json"


def load_record(store, confirm_id: str) -> dict | None:
    try:
        return json.loads(_path(store, confirm_id).read_text(encoding="utf-8"))
    except Exception:
        return None


def save_record(store, rec: dict) -> dict:
    rec["updated_at"] = _now()
    p = _path(store, rec["id"])
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)
    return rec


def create_card(
    store,
    *,
    chat_id: str,
    kind: str,
    title: str,
    summary: str,
    novel_id: str = "",
    payload: dict[str, Any] | None = None,
    changes: list[dict[str, Any]] | None = None,
    impact: str = "",
    cost: str = "",
    risk: str = "medium",
) -> dict[str, Any]:
    rec = {
        "id": uuid.uuid4().hex[:12],
        "chat_id": str(chat_id or ""),
        "novel_id": str(novel_id or ""),
        "kind": kind,
        "title": title,
        "summary": summary,
        "changes": changes or [],
        "impact": impact,
        "cost": cost,
        "risk": risk,
        "payload": payload or {},
        "status": "pending",
        "created_at": _now(),
        "updated_at": _now(),
        "result": None,
    }
    save_record(store, rec)
    return rec


def public_card(rec: dict) -> dict[str, Any]:
    """Shape stored on assistant message / sent as SSE block."""
    return {
        "type": "confirm",
        "data": {
            "confirm_id": rec.get("id"),
            "kind": rec.get("kind"),
            "title": rec.get("title"),
            "summary": rec.get("summary"),
            "changes": rec.get("changes") or [],
            "impact": rec.get("impact") or "",
            "cost": rec.get("cost") or "",
            "risk": rec.get("risk") or "medium",
            "status": rec.get("status") or "pending",
            "novel_id": rec.get("novel_id") or "",
            "created_at": rec.get("created_at") or "",
            "snapshot": rec.get("snapshot") or "",
            "message": rec.get("message") or "",
            "result": rec.get("result"),
        },
    }


def attach_card_to_chat(store, chat: dict, card: dict[str, Any]) -> dict:
    msgs = chat.setdefault("messages", [])
    block = public_card(card)
    # attach to last assistant message if any, else standalone assistant message
    for m in reversed(msgs):
        if isinstance(m, dict) and m.get("role") == "assistant":
            blocks = m.setdefault("blocks", [])
            blocks.append(block)
            break
    else:
        msgs.append({"role": "assistant", "content": "", "blocks": [block]})
    return store.save_chat(chat)


def _apply_patch_book(store, novel_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    with store.novel_lock(novel_id):
        novel = store.load_novel(novel_id)
        meta = novel.setdefault("meta", {})
        applied: list[str] = []
        for field in ("title", "genre", "topic", "style", "user_guide"):
            if field in payload and payload[field] is not None:
                meta[field] = str(payload[field])
                applied.append(field)
        chapter_no = int(payload.get("chapter_number") or 0)
        if chapter_no:
            for ch in novel.get("chapters") or []:
                if int(ch.get("number") or 0) == chapter_no:
                    if "chapter_title" in payload and payload["chapter_title"] is not None:
                        ch["title"] = str(payload["chapter_title"])
                        applied.append(f"chapter_title#{chapter_no}")
                    if "chapter_text" in payload and payload["chapter_text"] is not None:
                        ch["text"] = str(payload["chapter_text"])
                        applied.append(f"chapter_text#{chapter_no}")
                    break
        store.save_novel(novel)
        return {"applied": applied}


def _apply_patch_clip(store, novel_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    clip_id = str(payload.get("clip_id") or "").strip()
    with store.project_lock(novel_id):
        proj = tasks_store.load_project(store, novel_id)
        if not isinstance(proj, dict):
            raise RuntimeError("该作品还没有视频项目")
        applied: list[str] = []
        for ep_obj in proj.get("episodes") or []:
            for cl in (ep_obj or {}).get("clips") or []:
                if str(cl.get("id") or "") != clip_id:
                    continue
                shot = cl.setdefault("shot", {})
                for field in ("visual", "dialogue", "target_sec", "emotion"):
                    if field in payload and payload[field] is not None:
                        shot[field] = payload[field]
                        applied.append(field)
                if "cast" in payload and isinstance(payload["cast"], list):
                    shot["cast"] = payload["cast"]
                    fb = cl.get("face_binding") or {}
                    if isinstance(fb, dict):
                        fb["cast"] = payload["cast"]
                    applied.append("cast")
                if "rework_note" in payload and payload["rework_note"] is not None:
                    cl["manual_rework_note"] = str(payload["rework_note"])
                    applied.append("rework_note")
                tasks_store.save_project(store, novel_id, proj)
                return {"applied": applied, "clip_id": clip_id}
        raise RuntimeError(f"未找到镜头 {clip_id}")


def _apply_routing(store, payload: dict[str, Any]) -> dict[str, Any]:
    cfg = store.load_settings() or {}
    vr = dict(cfg.get("video_routing") or {})
    applied: list[str] = []
    for key in (
        "budget_per_episode",
        "local_enabled",
        "h3_enabled",
        "ltx_enabled",
        "allow_complex_api",
        "allow_upgrade",
        "allow_fallback",
        "lipsync_policy",
    ):
        if key in payload and payload[key] is not None:
            vr[key] = payload[key]
            applied.append(key)
    store.save_settings({"video_routing": vr})
    return {"applied": applied}


def confirm(store, confirm_id: str, decision: str = "confirm", *, video_pipe=None) -> dict[str, Any]:
    """Execute or cancel a pending card. Idempotent for repeated clicks."""
    cid = str(confirm_id or "").strip()
    with _lock:
        rec = load_record(store, cid)
        if not rec:
            return {"ok": False, "error": "确认卡不存在或已过期"}
        if rec.get("status") != "pending":
            return {
                "ok": True,
                "already": True,
                "status": rec.get("status"),
                "message": rec.get("message") or ("该操作已处理" if rec.get("status") == "confirmed" else "已取消"),
                "result": rec.get("result"),
                "card": public_card(rec),
            }
        dec = str(decision or "confirm").strip().lower()
        if dec in {"cancel", "no", "false", "取消"}:
            rec["status"] = "cancelled"
            rec["message"] = "已取消，未做任何修改。"
            save_record(store, rec)
            return {"ok": True, "status": "cancelled", "message": rec["message"], "card": public_card(rec)}

        kind = str(rec.get("kind") or "")
        novel_id = str(rec.get("novel_id") or "")
        payload = rec.get("payload") or {}
        snapshot = None
        try:
            if kind in {"clear_queue", "stop_task"} and novel_id:
                snapshot = store.snapshot_novel(novel_id, label=f"chat-{kind}")
                action = "clear_queue" if kind == "clear_queue" else "stop"
                res = tasks_store.task_control(store, novel_id, action, video_pipe=video_pipe, payload=payload)
            elif kind == "batch_retry" and novel_id:
                snapshot = store.snapshot_novel(novel_id, label="chat-retry")
                res = tasks_store.task_control(
                    store, novel_id, "retry_failed", video_pipe=video_pipe, payload=payload
                )
            elif kind == "switch_api" and novel_id:
                snapshot = store.snapshot_novel(novel_id, label="chat-switch-api")
                res = tasks_store.task_control(
                    store, novel_id, "switch_api", video_pipe=video_pipe, payload=payload
                )
            elif kind == "patch_book" and novel_id:
                snapshot = store.snapshot_novel(novel_id, label="chat-patch-book")
                res = _apply_patch_book(store, novel_id, payload)
            elif kind == "patch_clip" and novel_id:
                snapshot = store.snapshot_novel(novel_id, label="chat-patch-clip")
                res = _apply_patch_clip(store, novel_id, payload)
            elif kind == "update_routing":
                res = _apply_routing(store, payload)
            elif kind == "reset_circuit":
                from app.video.provider_registry import get_routing_runtime

                get_routing_runtime().reset_circuit_breakers()
                res = {"applied": ["circuit_breakers_reset"]}
            elif kind == "rollback" and novel_id:
                snap_name = str(payload.get("snapshot") or "")
                if not snap_name:
                    raise RuntimeError("缺少快照名")
                store.restore_snapshot(novel_id, snap_name)
                res = {"restored": snap_name}
            elif kind == "clear_story_state":
                novel = store.load_novel(novel_id)
                snapshot = store.snapshot_novel(novel_id, label="chat-clear-story")
                novel["memory"] = {"characters": [], "world_facts": [], "foreshadowing": [], "character_state": []}
                store.save_novel(novel)
                res = {"cleared": ["memory"]}
            else:
                raise RuntimeError(f"不支持的确认操作：{kind}")
            ok = bool(res.get("ok", True)) if isinstance(res, dict) else True
            rec["status"] = "confirmed" if ok else "failed"
            rec["message"] = str((res or {}).get("message") or "已执行")
            rec["result"] = res
            if snapshot:
                rec["snapshot"] = snapshot.get("snapshot") or snapshot
        except Exception as exc:  # noqa: BLE001
            rec["status"] = "failed"
            rec["message"] = f"执行失败：{exc}"
            rec["result"] = {"error": str(exc)}
        save_record(store, rec)
        # 更新会话里对应确认卡状态 + 插入结果消息（刷新后仍可见）
        try:
            if rec.get("chat_id"):
                chat = store.load_chat(rec["chat_id"])
                for m in chat.get("messages") or []:
                    if not isinstance(m, dict):
                        continue
                    for blk in m.get("blocks") or []:
                        if (
                            isinstance(blk, dict)
                            and blk.get("type") == "confirm"
                            and (blk.get("data") or {}).get("confirm_id") == rec.get("id")
                        ):
                            blk["data"]["status"] = rec.get("status")
                            blk["data"]["result"] = rec.get("result")
                            blk["data"]["message"] = rec.get("message")
                chat.setdefault("messages", []).append(
                    {
                        "role": "assistant",
                        "content": f"【操作{('完成' if rec['status'] == 'confirmed' else '失败')}】{rec.get('title')}：{rec.get('message')}",
                        "agent": "总控",
                        "agent_id": "controller",
                        "blocks": [],
                        "action_result": {"confirm_id": rec["id"], "status": rec["status"], "result": rec.get("result")},
                    }
                )
                store.save_chat(chat)
        except Exception:
            pass
        return {
            "ok": rec["status"] == "confirmed",
            "already": False,
            "status": rec["status"],
            "message": rec.get("message") or "",
            "result": rec.get("result"),
            "snapshot": rec.get("snapshot"),
            "card": public_card(rec),
        }


def apply_book_patch(store, novel_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    return _apply_patch_book(store, novel_id, payload)


def apply_clip_patch(store, novel_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    return _apply_patch_clip(store, novel_id, payload)


def build_action_card(store, chat_id: str, action_spec: dict[str, Any], novel_id: str = "") -> dict[str, Any]:
    """Turn an intent-detected action into a stored confirmation card."""
    kind = str(action_spec.get("kind") or "")
    cfg = store.load_settings() or {}
    vr = cfg.get("video_routing") or {}
    cost = ""
    impact = action_spec.get("summary") or ""
    changes: list[dict[str, Any]] = []
    if kind == "clear_queue":
        proj = tasks_store.load_project(store, novel_id) or {}
        queue = proj.get("queue") or []
        cursor = int(proj.get("queue_cursor") or 0)
        n = max(0, len(queue) - cursor)
        impact = f"将清掉队列中 {n} 个尚未执行的步骤；已生成文件和已完成镜头不受影响。"
        changes = [{"label": "待执行步骤", "before": str(n), "after": "0"}]
    elif kind == "stop_task":
        impact = "将停止当前写作/视频队列。已生成文件保留；H3 常驻批处理若仍在跑需要另行停服务。"
        changes = [{"label": "任务状态", "before": "进行中", "after": "已停止"}]
    elif kind == "batch_retry":
        changes = [{"label": "重跑镜头", "before": "—", "after": action_spec.get("summary") or ""}]
        impact = "将按镜头逐个重新入队，消耗本地 GPU 时间或 API 额度。"
    elif kind == "switch_api":
        changes = [{"label": "视频引擎", "before": "本地/自动", "after": "线上 API（强制）"}]
        impact = "将以下镜头重新入队并从成片步骤走线上 API，按 API 实际调用计费；不再回落本地。"
        cost = cost or "按线上 API 实际调用计费"
    if kind == "clear_queue":
        from app.jobctl import CONTROL

        if CONTROL.snapshot(novel_id).get("pause"):
            impact += "（当前处于暂停状态）"
    card = create_card(
        store,
        chat_id=chat_id,
        kind=kind,
        title=str(action_spec.get("title") or "确认操作"),
        summary=str(action_spec.get("summary") or ""),
        novel_id=novel_id or str(action_spec.get("novel_id") or ""),
        payload=action_spec.get("payload") or {},
        changes=changes,
        impact=impact,
        cost=cost,
        risk=str(action_spec.get("risk") or "medium"),
    )
    return card

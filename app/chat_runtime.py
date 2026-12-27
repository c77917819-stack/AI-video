"""In-process runtime for chat turns: active turn, abort flag, queued messages.

Spec (对话方案 §4/§10):
  - 回复进行中再发消息：不另开并行回复，先记为已排队；
    还没开始输出最终回复时并入本轮；已开始输出最终回复时，本轮说完再打包补答。
  - 只有明确停止（或发送「停」「取消」）才中止当前这一轮，不默认停掉后台渲染。
"""

from __future__ import annotations

import threading
import time
import uuid

_lock = threading.RLock()
_turns: dict[str, dict] = {}


def _entry(chat_id: str) -> dict | None:
    return _turns.get(str(chat_id or ""))


def begin_turn(chat_id: str) -> dict:
    """Register a running turn for the chat (replaces any stale finished entry)."""
    cid = str(chat_id or "")
    with _lock:
        t = {
            "id": uuid.uuid4().hex[:10],
            "chat_id": cid,
            "started_at": time.time(),
            "abort": threading.Event(),
            "step_aborts": {},  # step_id -> threading.Event
            "queue": [],  # list[{"text": str, "agent": str, "ts": float}]
            "stage": "start",
            "finished": False,
        }
        _turns[cid] = t
        return t


def end_turn(chat_id: str, turn_id: str = "") -> None:
    cid = str(chat_id or "")
    with _lock:
        t = _turns.get(cid)
        if t and (not turn_id or t.get("id") == turn_id):
            t["finished"] = True
            t["stage"] = "done"


def is_running(chat_id: str) -> bool:
    with _lock:
        t = _turns.get(str(chat_id or ""))
        return bool(t and not t.get("finished"))


def get_turn(chat_id: str) -> dict | None:
    with _lock:
        return _turns.get(str(chat_id or ""))


def set_stage(chat_id: str, stage: str) -> None:
    with _lock:
        t = _turns.get(str(chat_id or ""))
        if t and not t.get("finished"):
            t["stage"] = stage


def enqueue(chat_id: str, text: str, agent: str = "") -> bool:
    """Queue a follow-up message into the running turn. Returns False if no turn running."""
    cid = str(chat_id or "")
    msg = str(text or "").strip()
    if not msg:
        return False
    with _lock:
        t = _turns.get(cid)
        if not t or t.get("finished"):
            return False
        t["queue"].append({"text": msg, "agent": str(agent or ""), "ts": time.time()})
        return True


def queue_size(chat_id: str) -> int:
    with _lock:
        t = _turns.get(str(chat_id or ""))
        if not t or t.get("finished"):
            return 0
        return len(t.get("queue") or [])


def drain_queue(chat_id: str) -> list[dict]:
    cid = str(chat_id or "")
    with _lock:
        t = _turns.get(cid)
        if not t:
            return []
        items = list(t.get("queue") or [])
        t["queue"] = []
        return items


def peek_queue(chat_id: str) -> list[dict]:
    with _lock:
        t = _turns.get(str(chat_id or ""))
        return list((t or {}).get("queue") or [])


def request_stop(chat_id: str) -> bool:
    cid = str(chat_id or "")
    with _lock:
        t = _turns.get(cid)
        if not t or t.get("finished"):
            return False
        t["abort"].set()
        return True


def request_step_stop(chat_id: str, step_id: str) -> bool:
    """Request stopping a single running step without aborting the whole turn."""
    cid = str(chat_id or "")
    sid = str(step_id or "").strip()
    if not sid:
        return False
    with _lock:
        t = _turns.get(cid)
        if not t or t.get("finished"):
            return False
        ev = t.setdefault("step_aborts", {}).get(sid)
        if ev is None:
            ev = threading.Event()
            t["step_aborts"][sid] = ev
        ev.set()
        return True


def is_step_aborted(chat_id: str, step_id: str) -> bool:
    with _lock:
        t = _turns.get(str(chat_id or ""))
        if not t:
            return False
        ev = (t.get("step_aborts") or {}).get(str(step_id or ""))
        return bool(ev and ev.is_set())


def clear_step_stops(chat_id: str) -> None:
    with _lock:
        t = _turns.get(str(chat_id or ""))
        if t:
            t["step_aborts"] = {}


def clear_stop(chat_id: str) -> None:
    with _lock:
        t = _turns.get(str(chat_id or ""))
        if t:
            t["abort"].clear()


def is_aborted(chat_id: str) -> bool:
    with _lock:
        t = _turns.get(str(chat_id or ""))
        return bool(t and t["abort"].is_set())


def stop_requested(chat_id: str) -> bool:
    return is_aborted(chat_id)


def is_stop_command(text: str) -> bool:
    t = str(text or "").strip().lower()
    return t in {"停", "停止", "取消", "/stop", "cancel", "stop", "停掉", "停止回复", "停止本轮"}


def reset_all() -> None:
    with _lock:
        _turns.clear()

"""Append-only task output stream for live panel display."""

from __future__ import annotations

import json
import threading
import contextvars
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

_current_novel: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "runlog_novel_id", default=None
)

_lock = threading.Lock()
_buffers: dict[str, dict] = {}
_ROOT: Path | None = None
_MAX_MEMORY = 2000
_MAX_FILE_LINES = 8000


def configure(root: Path) -> None:
    global _ROOT
    _ROOT = Path(root)


def bind(novel_id: str):
    """Context manager / token helper: bind log lines to a novel."""
    return _current_novel.set(novel_id)


def unbind(token) -> None:
    _current_novel.reset(token)


def current_novel_id() -> str | None:
    return _current_novel.get()


def _ensure(novel_id: str) -> dict:
    buf = _buffers.get(novel_id)
    if buf is None:
        buf = {"seq": 0, "lines": deque(maxlen=_MAX_MEMORY), "cv": threading.Condition(_lock)}
        _buffers[novel_id] = buf
    return buf


def _log_path(novel_id: str) -> Path | None:
    if _ROOT is None:
        return None
    folder = _ROOT / "novels" / novel_id
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "task_stream.jsonl"


def clear(novel_id: str) -> None:
    with _lock:
        buf = _ensure(novel_id)
        buf["seq"] = 0
        buf["lines"].clear()
        path = _log_path(novel_id)
        if path and path.exists():
            path.write_text("", encoding="utf-8")
        buf["cv"].notify_all()


def append(
    novel_id: str | None,
    text: str,
    *,
    kind: str = "info",
    step: str = "",
    chapter: int | None = None,
) -> dict | None:
    novel_id = novel_id or current_novel_id()
    if not novel_id:
        return None
    line_text = str(text).rstrip()
    if not line_text:
        return None
    with _lock:
        buf = _ensure(novel_id)
        buf["seq"] += 1
        row = {
            "seq": buf["seq"],
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "text": line_text,
            "kind": kind,
            "step": step or "",
            "chapter": chapter,
        }
        buf["lines"].append(row)
        path = _log_path(novel_id)
        if path is not None:
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            # soft trim file if huge
            try:
                raw = path.read_text(encoding="utf-8").splitlines()
                if len(raw) > _MAX_FILE_LINES:
                    path.write_text("\n".join(raw[-_MAX_FILE_LINES:]) + "\n", encoding="utf-8")
            except OSError:
                pass
        buf["cv"].notify_all()
        return row


def log(text: str, *, kind: str = "info", step: str = "", chapter: int | None = None) -> dict | None:
    return append(current_novel_id(), text, kind=kind, step=step, chapter=chapter)


def log_block(title: str, body: str, *, kind: str = "output", step: str = "", chapter: int | None = None, limit: int = 60) -> None:
    log(title, kind=kind, step=step, chapter=chapter)
    lines = [ln for ln in str(body or "").splitlines() if ln.strip()]
    if not lines:
        log("（空）", kind=kind, step=step, chapter=chapter)
        return
    shown = lines[:limit]
    for ln in shown:
        log(f"│ {ln}", kind=kind, step=step, chapter=chapter)
    if len(lines) > limit:
        log(f"│ …共 {len(lines)} 行，已展示前 {limit} 行", kind=kind, step=step, chapter=chapter)


def read_from(novel_id: str, after_seq: int = 0) -> list[dict]:
    with _lock:
        buf = _ensure(novel_id)
        rows = [row for row in buf["lines"] if row["seq"] > after_seq]
        if rows:
            return list(rows)
    # fallback: load from file if memory empty (e.g. after restart)
    path = _log_path(novel_id)
    if not path or not path.exists():
        return []
    out: list[dict] = []
    try:
        for raw in path.read_text(encoding="utf-8").splitlines():
            if not raw.strip():
                continue
            try:
                row = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if int(row.get("seq") or 0) > after_seq:
                out.append(row)
    except OSError:
        return []
    with _lock:
        buf = _ensure(novel_id)
        if out and not buf["lines"]:
            for row in out[-_MAX_MEMORY:]:
                buf["lines"].append(row)
            buf["seq"] = max(int(r.get("seq") or 0) for r in out)
    return out


def wait_from(novel_id: str, after_seq: int = 0, timeout: float = 0.5) -> list[dict]:
    rows = read_from(novel_id, after_seq)
    if rows:
        return rows
    with _lock:
        buf = _ensure(novel_id)
        buf["cv"].wait(timeout=timeout)
    return read_from(novel_id, after_seq)


def latest_seq(novel_id: str) -> int:
    with _lock:
        return int(_ensure(novel_id)["seq"])

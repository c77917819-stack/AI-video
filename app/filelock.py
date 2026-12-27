"""跨进程文件级互斥锁（fcntl.flock），保护作品/项目/设置的读改写。

- 进程内：按路径的 threading.RLock + 线程局部重入计数，允许同线程嵌套 `with file_lock(...)`。
- 进程间：fcntl.flock LOCK_EX，进程退出/崩溃由内核自动释放，不会死锁。
- 无可用的 fcntl（如 Windows）时退化为仅进程内锁。
"""

from __future__ import annotations

import os
import threading
from contextlib import contextmanager
from typing import Iterator

try:  # pragma: no cover - platform dependent
    import fcntl
except Exception:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

_locks_guard = threading.Lock()
_path_locks: dict[str, threading.RLock] = {}
_local = threading.local()


def _thread_lock(key: str) -> threading.RLock:
    with _locks_guard:
        lk = _path_locks.get(key)
        if lk is None:
            lk = threading.RLock()
            _path_locks[key] = lk
        return lk


@contextmanager
def file_lock(path) -> Iterator[None]:
    """Exclusive cross-process lock keyed by a lock file path."""
    key = os.path.abspath(str(path))
    tlock = _thread_lock(key)
    depths: dict[str, int] = getattr(_local, "depths", None) or {}
    if not hasattr(_local, "depths"):
        _local.depths = depths
    tlock.acquire()
    d = int(depths.get(key, 0))
    fd: int | None = None
    try:
        if d == 0 and fcntl is not None:
            os.makedirs(os.path.dirname(key) or ".", exist_ok=True)
            fd = os.open(key, os.O_CREAT | os.O_RDWR, 0o644)
            fcntl.flock(fd, fcntl.LOCK_EX)
        depths[key] = d + 1
        try:
            yield
        finally:
            depths[key] = d
            if d == 0 and fd is not None:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                finally:
                    os.close(fd)
                    fd = None
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except Exception:
                pass
        tlock.release()

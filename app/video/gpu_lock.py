"""单卡 GPU 全局互斥锁（跨进程）。

背景：A100 80G 上 H3 DiT 去噪/decode 约占 74/80G，只留 ~6G 余量；
ReActor/ComfyUI 并行抢显存会 OOM 或触发内核换页抖动。

约定：
  - H3 各阶段（encode / denoise / decode）进入重计算前 acquire 本锁；
  - ReActor / ComfyUI 任务在提交前 acquire 本锁，期间状态记为 waiting_for_gpu；
  - 锁用 fcntl.flock 实现，进程退出/崩溃时内核自动释放，不会死锁；
  - 状态 JSON（data/runtime/gpu_lock.json）只做可观测用途，供前端/脚本展示等待队列。
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parents[2]
RUNTIME_DIR = Path(os.environ.get("AI_VIDEO_GPU_LOCK_DIR") or (ROOT / "data" / "runtime"))
LOCK_PATH = RUNTIME_DIR / "gpu.lock"
STATUS_PATH = RUNTIME_DIR / "gpu_lock.json"
_STATUS_LOCK = RUNTIME_DIR / "gpu_lock.status.lock"

_LOCAL_LOCK = threading.Lock()




def h3_active_process() -> dict[str, Any] | None:
    """兜底检测：是否存在正在跑的 H3 批处理/阶段进程（兼容未加锁的旧进程）。"""
    if os.environ.get("AI_VIDEO_GPU_LOCK_DETECT_H3", "1") in ("0", "false", "False", "no"):
        return None
    me = os.getpid()
    for p in Path("/proc").iterdir():
        if not p.name.isdigit() or int(p.name) == me:
            continue
        try:
            cmd = (p / "cmdline").read_bytes().decode("utf-8", "ignore").replace("\x00", " ")
        except Exception:
            continue
        if "h3_resident_batch.py" not in cmd:
            continue
        # 排除 grep/编辑器类误伤
        if "--phase" in cmd:
            phase = ""
            parts = cmd.split()
            for i, tok in enumerate(parts):
                if tok == "--phase" and i + 1 < len(parts):
                    phase = parts[i + 1]
                    break
            return {"pid": int(p.name), "role": "phase", "stage": phase or "unknown"}
        return {"pid": int(p.name), "role": "driver", "stage": "batch"}
    return None


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _enabled() -> bool:
    return os.environ.get("AI_VIDEO_GPU_LOCK", "1") not in ("0", "false", "False", "no")


def _pid_alive(pid: Any) -> bool:
    try:
        p = int(pid)
    except Exception:
        return False
    if p <= 0:
        return False
    if p == os.getpid():
        return True
    try:
        os.kill(p, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return False


def _prune_waiters(st: dict[str, Any]) -> dict[str, Any]:
    """剔除已退出进程（被 kill/异常崩溃）遗留的 waiting 记录，避免状态文件堆积假排队。"""
    w = st.get("waiting") or []
    if not isinstance(w, list):
        st["waiting"] = []
        return st
    st["waiting"] = [x for x in w if isinstance(x, dict) and _pid_alive(x.get("pid"))]
    return st


def _read_status() -> dict[str, Any]:
    try:
        d = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
        if isinstance(d, dict):
            d.setdefault("waiting", [])
            return _prune_waiters(d)
    except Exception:
        pass
    return {"holder": None, "holder_pid": None, "reason": "", "acquired_at": None, "waiting": [], "updated_at": None}


def _write_status(data: dict[str, Any]) -> None:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = _now()
    tmp = STATUS_PATH.with_name(STATUS_PATH.name + f".{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, STATUS_PATH)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


@contextlib.contextmanager
def _status_guard() -> Iterator[None]:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    with _LOCAL_LOCK:
        fd = os.open(str(_STATUS_LOCK), os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)


def _add_waiter(entry: dict[str, Any]) -> None:
    with _status_guard():
        st = _read_status()
        st["waiting"] = [w for w in st.get("waiting", []) if w.get("token") != entry.get("token")] + [entry]
        _write_status(st)


def _remove_waiter(token: str) -> None:
    with _status_guard():
        st = _read_status()
        st["waiting"] = [w for w in st.get("waiting", []) if w.get("token") != token]
        _write_status(st)


def _mark_holder(holder: str, reason: str, token: str, extra: dict[str, Any] | None = None) -> None:
    with _status_guard():
        st = _read_status()
        st["holder"] = holder
        st["holder_pid"] = os.getpid()
        st["reason"] = reason
        st["token"] = token
        st["acquired_at"] = _now()
        if extra:
            st.update({k: v for k, v in extra.items() if v is not None})
        st["waiting"] = [w for w in st.get("waiting", []) if w.get("token") != token]
        _write_status(st)


def _mark_released(token: str) -> None:
    with _status_guard():
        st = _read_status()
        if st.get("token") == token:
            st.update({"holder": None, "holder_pid": None, "reason": "", "token": None, "acquired_at": None})
            st["waiting"] = [w for w in st.get("waiting", []) if w.get("token") != token]
            _write_status(st)


@dataclass
class GpuLease:
    holder: str
    token: str
    fd: int | None = None
    waited_sec: float = 0.0

    def release(self) -> None:
        if self.fd is None:
            return
        fd, self.fd = self.fd, None
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            os.close(fd)
        except Exception:
            pass
        _mark_released(self.token)

    def __enter__(self) -> "GpuLease":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.release()


def acquire_gpu(
    holder: str,
    *,
    reason: str = "",
    wait: bool = True,
    timeout: float | None = None,
    poll_sec: float = 1.0,
    extra: dict[str, Any] | None = None,
) -> GpuLease | None:
    """获取全局 GPU 锁。

    wait=False 时若被占用立即返回 None（调用方记录 waiting_for_gpu / skipped 原因）；
    wait=True 时在等待队列里登记 waiting_for_gpu，拿到锁后移除等待项。
    """
    if not _enabled():
        return GpuLease(holder=holder, token="disabled")

    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    token = f"{holder}:{os.getpid()}:{time.time_ns()}"
    t0 = time.time()
    registered = False
    if not wait:
        if not holder.startswith("h3:") and h3_active_process() is not None:
            return None
        fd = os.open(str(LOCK_PATH), os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return None
        except Exception:
            os.close(fd)
            raise
        _mark_holder(holder, reason, token, extra)
        return GpuLease(holder=holder, token=token, fd=fd, waited_sec=0.0)

    entry = {"token": token, "holder": holder, "pid": os.getpid(), "reason": reason, "since": _now(), "state": "waiting_for_gpu"}
    while True:
        if not holder.startswith("h3:"):
            h3p = h3_active_process()
            if h3p is not None:
                if not registered:
                    entry["blocked_by"] = f"h3:{h3p.get('stage')}"
                    _add_waiter(entry)
                    registered = True
                    print(
                        f"[gpu_lock] waiting_for_gpu holder={holder} reason={reason} blocked_by=h3:{h3p.get('stage')} pid={h3p.get('pid')}",
                        flush=True,
                    )
                waited = time.time() - t0
                if timeout is not None and waited >= timeout:
                    _remove_waiter(token)
                    return None
                time.sleep(max(0.2, poll_sec))
                continue
        fd = os.open(str(LOCK_PATH), os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            if not registered:
                _add_waiter(entry)
                registered = True
                try:
                    st = _read_status()
                    cur = st.get("holder") or "unknown"
                    print(f"[gpu_lock] waiting_for_gpu holder={holder} reason={reason} blocked_by={cur}", flush=True)
                except Exception:
                    pass
            waited = time.time() - t0
            if timeout is not None and waited >= timeout:
                _remove_waiter(token)
                return None
            time.sleep(max(0.1, poll_sec))
            continue
        except Exception:
            os.close(fd)
            raise
        waited = time.time() - t0
        _mark_holder(holder, reason, token, extra)
        return GpuLease(holder=holder, token=token, fd=fd, waited_sec=round(waited, 2))


def release_gpu(lease: GpuLease | None) -> None:
    if lease is not None:
        lease.release()


@contextlib.contextmanager
def gpu_lock(
    holder: str,
    *,
    reason: str = "",
    wait: bool = True,
    timeout: float | None = None,
    poll_sec: float = 1.0,
    extra: dict[str, Any] | None = None,
) -> Iterator[GpuLease | None]:
    lease = acquire_gpu(holder, reason=reason, wait=wait, timeout=timeout, poll_sec=poll_sec, extra=extra)
    try:
        yield lease
    finally:
        if lease is not None:
            lease.release()


def gpu_status() -> dict[str, Any]:
    """读取当前锁状态；附带锁文件是否真被占用（防止状态文件残留误导）。"""
    st = _read_status()
    busy = False
    try:
        if LOCK_PATH.is_file():
            fd = os.open(str(LOCK_PATH), os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fd, fcntl.LOCK_UN)
            except BlockingIOError:
                busy = True
            finally:
                os.close(fd)
    except Exception:
        pass
    st["busy"] = busy
    if not busy and st.get("holder"):
        st["stale_holder"] = st.get("holder")
        st["holder"] = None
    return st


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description="GPU 全局互斥锁状态/工具")
    ap.add_argument("cmd", choices=("status", "acquire-test"), nargs="?", default="status")
    ap.add_argument("--holder", default="cli")
    ap.add_argument("--seconds", type=float, default=2.0)
    args = ap.parse_args()
    if args.cmd == "status":
        print(json.dumps(gpu_status(), ensure_ascii=False, indent=2))
        return 0
    lease = acquire_gpu(args.holder, reason="cli-test")
    print(f"acquired={lease is not None} waited={getattr(lease, 'waited_sec', 0)}")
    time.sleep(args.seconds)
    release_gpu(lease)
    print("released")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

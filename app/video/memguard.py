"""系统资源护栏：防止大模型加载把整机拖进 swap 而卡死/OOM。

背景：MiniMax-H3 Ref2VA 光 transformer_ref 就 62G，加 VAE 约 72G；
本机物理内存 47G、swap 5.9G。一旦真去加载，内核会疯狂换页，
最后 OOM killer 杀掉进程（dmesg 里有 total-vm:201GB 的记录），
用户侧表现就是「队列走着走着机器卡死/服务重启」。

所以策略是「宁可不跑，也不把机器拖垮」：
  1. 加载前 preflight：可用内存不够就直接返回明确错误；
  2. 跑重活期间起看门狗线程，RSS 超阈值直接 kill 子进程；
  3. 队列每一步前做一次体检，内存紧张就暂停等待而不是硬上。
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

GIB = 1024.0**3


def _meminfo() -> dict[str, float]:
    """读 /proc/meminfo，返回 GiB 单位的字典。"""
    out: dict[str, float] = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, _, rest = line.partition(":")
            parts = rest.split()
            if not parts:
                continue
            try:
                out[key.strip()] = float(parts[0]) * 1024 / GIB
            except ValueError:
                continue
    except OSError:
        pass
    return out


def snapshot() -> dict:
    """当前内存/交换/显存概览（给 API 和日志用）。"""
    mi = _meminfo()
    total = mi.get("MemTotal", 0.0)
    avail = mi.get("MemAvailable", mi.get("MemFree", 0.0))
    swap_total = mi.get("SwapTotal", 0.0)
    swap_free = mi.get("SwapFree", 0.0)
    swap_used = max(0.0, swap_total - swap_free)
    used = max(0.0, total - avail)
    return {
        "mem_total_gib": round(total, 1),
        "mem_available_gib": round(avail, 1),
        "mem_used_gib": round(used, 1),
        "swap_total_gib": round(swap_total, 1),
        "swap_used_gib": round(swap_used, 1),
        "used_pct": round(100.0 * used / total, 1) if total else 0.0,
        "swap_pct": round(100.0 * swap_used / swap_total, 1) if swap_total else 0.0,
        "pressure": pressure_level(),
    }


def pressure_level() -> str:
    """ok / tight / critical。tight 就该等，critical 必须拒绝加载大模型。"""
    mi = _meminfo()
    avail = mi.get("MemAvailable", 0.0)
    swap_total = mi.get("SwapTotal", 0.0)
    swap_used = max(0.0, swap_total - mi.get("SwapFree", 0.0))
    swap_pct = 100.0 * swap_used / swap_total if swap_total else 0.0
    if avail < 6.0 or swap_pct > 60.0:
        return "critical"
    if avail < 12.0 or swap_pct > 25.0:
        return "tight"
    return "ok"


def available_gib() -> float:
    return float(_meminfo().get("MemAvailable", 0.0))


class MemoryGuardError(RuntimeError):
    """内存不足，拒绝执行重量级任务。"""


def check(need_gib: float, what: str, *, allow_override: bool = True) -> dict:
    """加载前体检。不够就抛 MemoryGuardError（消息面向用户，可直接显示）。"""
    avail = available_gib()
    snap = snapshot()
    info = {
        "what": what,
        "need_gib": round(float(need_gib), 1),
        "available_gib": round(avail, 1),
        "override": False,
    }
    ok = avail >= float(need_gib)
    if ok:
        return {**info, "ok": True}
    if allow_override and os.environ.get("AI_VIDEO_ALLOW_HEAVY") == "1":
        return {**info, "ok": True, "override": True}
    raise MemoryGuardError(
        f"内存不足，已拒绝加载「{what}」：需要约 {need_gib:.0f}G 可用内存，"
        f"当前只有 {avail:.0f}G（共 {snap['mem_total_gib']:.0f}G，"
        f"swap 已用 {snap['swap_pct']:.0f}%）。"
        "硬加载会把整机拖进 swap 导致卡死，请先降精度/换小模型，"
        "或设 AI_VIDEO_ALLOW_HEAVY=1 强行尝试。"
    )


def dir_size_gib(path: str | Path) -> float:
    """目录/文件总大小（GiB）；只读元数据，不碰内容。"""
    p = Path(path)
    total = 0
    try:
        if p.is_file():
            return p.stat().st_size / GIB
        for root, _dirs, files in os.walk(p):
            for name in files:
                try:
                    total += (Path(root) / name).stat().st_size
                except OSError:
                    continue
    except OSError:
        pass
    return total / GIB


class RssWatchdog:
    """盯住子进程 RSS，超阈值直接 kill —— 把「整机卡死」降级成「这一步失败」。

    内核 OOM killer 触发时机器已经不可用了；看门狗在到达之前就把进程砍掉，
    swap 不会被灌满，队列还能继续跑下一片。
    """

    def __init__(self, pid: int, limit_gib: float, *, interval: float = 2.0, label: str = "") -> None:
        self.pid = int(pid)
        self.limit_gib = float(limit_gib)
        self.interval = max(0.5, float(interval))
        self.label = label
        self.peak_gib = 0.0
        self.killed = False
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name=f"rss-watchdog-{pid}", daemon=True)

    def _rss_gib(self) -> float:
        try:
            text = Path(f"/proc/{self.pid}/status").read_text()
        except OSError:
            return 0.0
        for line in text.splitlines():
            if line.startswith("VmRSS:"):
                parts = line.split()
                if len(parts) >= 2:
                    return float(parts[1]) * 1024 / GIB
        return 0.0

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            rss = self._rss_gib()
            if rss <= 0:
                return  # 进程已退出
            self.peak_gib = max(self.peak_gib, rss)
            if rss > self.limit_gib:
                self.killed = True
                try:
                    os.kill(self.pid, 9)
                except OSError:
                    pass
                return

    def __enter__(self) -> "RssWatchdog":
        self._thread.start()
        return self

    def __exit__(self, *exc_info) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def summary(self) -> dict:
        return {
            "pid": self.pid,
            "label": self.label,
            "peak_rss_gib": round(self.peak_gib, 1),
            "limit_gib": round(self.limit_gib, 1),
            "killed": self.killed,
        }


def free_comfy_vram(url: str | None = None, *, timeout: float = 8.0) -> bool:
    """让 ComfyUI 卸载模型释放显存（H3 需要独占整卡）。"""
    import urllib.request

    base = (url or os.environ.get("AI_VIDEO_COMFY_URL") or "http://127.0.0.1:8188").rstrip("/")
    body = json.dumps({"unload_models": True, "free_memory": True}).encode()
    req = urllib.request.Request(
        f"{base}/free", data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout):
            pass
        # 给驱动一点回收时间
        time.sleep(2.0)
        return True
    except Exception:
        return False

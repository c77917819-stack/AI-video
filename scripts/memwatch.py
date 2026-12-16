#!/usr/bin/env python3
"""内存看门狗：卡死之前先把证据留下。

这台机器 47G 物理内存 + 5G swap，跑 32B 模型 + 视频管线时多次整机卡死，
重启后 /var/log/kern.log 里没有任何 OOM 记录 —— 说明是 swap 抖动导致的硬挂，
不是干净的内存溢出。那种情况下事后查不到任何东西。

这个脚本只做两件事：
  1. 每 15 秒记一行内存/swap 快照，写 /tmp/memwatch.log（超过 8MB 自动截断）。
  2. 可用内存连续低于阈值时，额外记一行 CRITICAL 并附带 RSS 前 5 名进程，
     这样下次卡死前能看到到底是谁在吃内存。

它不杀进程，也不改内核参数 —— 杀进程由 app/video/memguard.py 的
RssWatchdog 负责（针对子进程），这里只负责留证据。
"""

from __future__ import annotations

import os
import time
from datetime import datetime
from pathlib import Path

LOG = Path("/tmp/memwatch.log")
INTERVAL = float(os.environ.get("MEMWATCH_INTERVAL", "15"))
WARN_GIB = float(os.environ.get("MEMWATCH_WARN_GIB", "4"))
MAX_BYTES = 8 * 1024 * 1024


def meminfo() -> dict[str, float]:
    out: dict[str, float] = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, _, rest = line.partition(":")
            parts = rest.split()
            if parts:
                out[key] = int(parts[0]) / 1024 / 1024  # kB -> GiB
    except Exception:
        pass
    return out


def top_rss(n: int = 5) -> list[tuple[int, str, float]]:
    rows: list[tuple[int, str, float]] = []
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            statm = (p / "statm").read_text().split()
            rss_gib = int(statm[1]) * os.sysconf("SC_PAGE_SIZE") / 1024**3
            if rss_gib < 0.5:
                continue
            name = (p / "comm").read_text().strip()
            rows.append((int(p.name), name, rss_gib))
        except Exception:
            continue
    rows.sort(key=lambda r: r[2], reverse=True)
    return rows[:n]


def rotate() -> None:
    try:
        if LOG.exists() and LOG.stat().st_size > MAX_BYTES:
            Text = LOG.read_text(errors="replace").splitlines()[-20000:]
            LOG.write_text("\n".join(Text) + "\n")
    except Exception:
        pass


def main() -> None:
    low_streak = 0
    rotate()
    while True:
        try:
            mi = meminfo()
            avail = mi.get("MemAvailable", 0.0)
            swap_total = mi.get("SwapTotal", 0.0)
            swap_free = mi.get("SwapFree", 0.0)
            swap_used = swap_total - swap_free
            gpu = ""
            try:
                import subprocess

                gpu = (
                    subprocess.run(
                        ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                        capture_output=True,
                        text=True,
                        timeout=5,
                    ).stdout.strip().splitlines()[0]
                )
                gpu = f" gpu={gpu}MiB"
            except Exception:
                gpu = ""

            ts = datetime.now().strftime("%m-%d %H:%M:%S")
            line = f"{ts} avail={avail:.1f}G swap={swap_used:.1f}/{swap_total:.1f}G{gpu}"
            with LOG.open("a") as fh:
                fh.write(line + "\n")

            if avail < WARN_GIB:
                low_streak += 1
                if low_streak >= 2:
                    tops = " ".join(f"{pid}:{name}:{rss:.1f}G" for pid, name, rss in top_rss())
                    with LOG.open("a") as fh:
                        fh.write(f"{ts} CRITICAL avail={avail:.1f}G 低内存连续{low_streak}次 | {tops}\n")
            else:
                low_streak = 0
        except Exception:
            pass
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()

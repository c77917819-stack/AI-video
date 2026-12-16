#!/usr/bin/env python3
"""MiniMax-H3 量化权重稳健并发下载器。

放到 scripts/ 而不是 /tmp：机器重启后 /tmp 会被清空，之前因此丢过一次脚本。

设计要点（都是被坑出来的）：
  1. 永不丢弃已下数据：分片卡住只重试，绝不删文件从 0 重来。
  2. 用线程而不是子进程：16 个 curl 子进程会把进程表搞乱、父进程也难收尸。
  3. 按实际字节续传：每轮都读 .part 当前大小，从真实 offset 接着要。
  4. 分片独立重试 + 全局进度：单片段失败不影响其它片段。
  5. 完成后校验总长，再拼接。

用法：
  python scripts/dl_robust.py BASE_URL DEST_DIR rel1 [rel2 ...]
环境变量：
  DL_CONNS   并发分片数（默认 16）
"""

from __future__ import annotations

import os
import shutil
import sys
import threading
import time
import urllib.request
from pathlib import Path

CHUNK = 8 * 1024 * 1024


def head_size(url: str) -> int:
    """总大小。先 HEAD，拿不到就用 Range 探测 Content-Range。"""
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "curl/8.5.0"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            cl = resp.headers.get("Content-Length")
            if cl and cl.isdigit() and int(cl) > 0:
                return int(cl)
    except Exception:
        pass
    req = urllib.request.Request(url, headers={"User-Agent": "curl/8.5.0", "Range": "bytes=0-0"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            cr = resp.headers.get("Content-Range") or ""
            if "/" in cr:
                tail = cr.rsplit("/", 1)[-1].strip()
                if tail.isdigit():
                    return int(tail)
    except Exception:
        pass
    return 0


def fetch_range(url: str, start: int, end: int, part: Path, progress: dict, lock: threading.Lock) -> bool:
    """把 [start, end] 拉到 part，已存在部分自动续传。永不删除已有字节。"""
    want = end - start + 1
    attempt = 0
    while True:
        have = part.stat().st_size if part.is_file() else 0
        if have >= want:
            return True
        if have > want:
            # 异常多余（换了分片边界），截断到区间长度而不是丢掉
            with open(part, "r+b") as fh:
                fh.truncate(want)
            return True
        attempt += 1
        if attempt > 60:
            return False
        began = start + have
        headers = {"User-Agent": "curl/8.5.0", "Range": f"bytes={began}-{end}"}
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=120) as resp:
                with open(part, "ab") as fh:
                    while True:
                        buf = resp.read(CHUNK)
                        if not buf:
                            break
                        fh.write(buf)
                        with lock:
                            progress["now"] += len(buf)
        except Exception:
            # 不删文件：下一轮从真实大小续传
            pass
        cur = part.stat().st_size if part.is_file() else 0
        if cur >= want:
            return True
        if cur == have:
            # 完全没动，退避后再来
            time.sleep(min(30, 2 * attempt))


def fetch(url: str, out: Path, *, conns: int = 16) -> bool:
    out.parent.mkdir(parents=True, exist_ok=True)
    size = head_size(url)
    if size <= 0:
        print(f"  ! 拿不到大小 {out.name}", flush=True)
        return False
    if out.is_file() and out.stat().st_size == size:
        print(f"  = 已完成 {out.name}", flush=True)
        return True

    part_dir = out.with_name(out.name + ".parts")
    part_dir.mkdir(parents=True, exist_ok=True)
    step = size // conns + 1
    jobs = []
    for i in range(conns):
        s = i * step
        e = min(size - 1, s + step - 1)
        if s > e:
            break
        jobs.append((s, e, part_dir / f"{i:03d}.part"))

    have_bytes = sum(pf.stat().st_size for _s, _e, pf in jobs if pf.is_file())
    print(
        f"  ↓ {out.name}  {size/1e9:.2f}G  {len(jobs)} 片  (已有 {have_bytes/1e9:.2f}G)",
        flush=True,
    )
    progress = {"now": 0}
    lock = threading.Lock()
    results: dict[int, bool] = {}

    def worker(idx: int, s: int, e: int, pf: Path) -> None:
        ok = False
        try:
            ok = fetch_range(url, s, e, pf, progress, lock)
        finally:
            results[idx] = ok

    threads = [
        threading.Thread(target=worker, args=(i, s, e, pf), daemon=True)
        for i, (s, e, pf) in enumerate(jobs)
    ]
    for t in threads:
        t.start()

    started = time.time()
    last_print = 0.0
    last_bytes = have_bytes
    while any(t.is_alive() for t in threads):
        time.sleep(5)
        now = sum(pf.stat().st_size for _s, _e, pf in jobs if pf.is_file())
        if time.time() - last_print >= 15:
            last_print = time.time()
            pct = 100.0 * now / size
            speed = (now - last_bytes) / 15 / 1024 / 1024
            last_bytes = now
            left = (size - now) / max(1.0, speed * 1024 * 1024) / 60
            print(
                f"    {now/1e9:.2f}/{size/1e9:.2f}G ({pct:.1f}%) {speed:.1f}MB/s ETA {left:.0f}min",
                flush=True,
            )
    for t in threads:
        t.join(timeout=5)

    bad = [i for i, ok in results.items() if not ok]
    if bad:
        print(f"  ! 分片失败 {bad}，保留 .parts 供续传", flush=True)
        return False

    # 拼接
    tmp = out.with_name(out.name + ".join")
    with open(tmp, "wb") as fh:
        for _s, _e, pf in jobs:
            with open(pf, "rb") as src:
                shutil.copyfileobj(src, fh, 16 * 1024 * 1024)
    got = tmp.stat().st_size
    if got != size:
        print(f"  ! 大小不符 got={got} want={size}", flush=True)
        tmp.unlink(missing_ok=True)
        return False
    tmp.replace(out)
    shutil.rmtree(part_dir, ignore_errors=True)
    print(f"  ✓ {out.name} {size/1e9:.2f}G  用时 {(time.time()-started)/60:.1f}min", flush=True)
    return True


def main() -> int:
    if len(sys.argv) < 4:
        print(__doc__)
        return 2
    base = sys.argv[1].rstrip("/")
    dest = Path(sys.argv[2])
    conns = int(os.environ.get("DL_CONNS", "16"))
    ok_all = True
    for rel in sys.argv[3:]:
        print(f"[{time.strftime('%H:%M:%S')}] {rel}", flush=True)
        if not fetch(f"{base}/{rel}", dest / rel, conns=conns):
            ok_all = False
            print(f"  ✗ {rel}", flush=True)
    print("ALL_DONE" if ok_all else "HAS_FAILURES", flush=True)
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())

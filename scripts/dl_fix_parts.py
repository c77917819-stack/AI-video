#!/usr/bin/env python3
"""补齐卡住的分片。

ModelScope 单连接经常在发了零点几 GB 后静默停住：`dl_robust.py` 里每片
只有一个线程，它就那么挂着不动，整批下载永远停在 9x%。

这里把每个「没下满」的分片再切成 N 个子段并发拉，全部到齐后按序
append 到 .part 末尾。**只补缺失的字节**，不会重下已有部分。

用法：
  python scripts/dl_fix_parts.py URL PARTS_DIR [--conns 16] [--segs 8]

PARTS_DIR 是形如 xxx.safetensors.parts 的目录；分片边界与 dl_robust.py
保持完全一致（size // conns + 1），两边可以互相接手。
"""

from __future__ import annotations

import argparse
import shutil
import sys
import threading
import time
import urllib.request
from pathlib import Path

CHUNK = 4 * 1024 * 1024


def head_size(url: str) -> int:
    req = urllib.request.Request(url, headers={"User-Agent": "curl/8.5.0", "Range": "bytes=0-0"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            cr = resp.headers.get("Content-Range") or ""
            if "/" in cr:
                tail = cr.rsplit("/", 1)[-1].strip()
                if tail.isdigit():
                    return int(tail)
            cl = resp.headers.get("Content-Length")
            if cl and cl.isdigit():
                return int(cl)
    except Exception as exc:
        print(f"! 探测大小失败：{exc}", flush=True)
    return 0


def pull(url: str, start: int, end: int, dst: Path, tries: int = 80) -> bool:
    """拉 [start,end] 到 dst，dst 已有字节视为起点偏移。绝不删除已有内容。"""
    want = end - start + 1
    for attempt in range(tries):
        have = dst.stat().st_size if dst.is_file() else 0
        if have >= want:
            return True
        if have > want:
            with open(dst, "r+b") as fh:
                fh.truncate(want)
            return True
        headers = {"User-Agent": "curl/8.5.0", "Range": f"bytes={start + have}-{end}"}
        moved = False
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=90) as resp:
                with open(dst, "ab") as fh:
                    while True:
                        buf = resp.read(CHUNK)
                        if not buf:
                            break
                        fh.write(buf)
                        moved = True
        except Exception:
            pass
        cur = dst.stat().st_size if dst.is_file() else 0
        if cur >= want:
            return True
        if not moved or cur == have:
            time.sleep(min(20, 2 + attempt))
    return False


def repair_part(url: str, part: Path, abs_start: int, abs_end: int, segs: int) -> bool:
    """把一个分片补齐：追加 (chunk_end - have) 字节。"""
    want = abs_end - abs_start + 1
    have = part.stat().st_size if part.is_file() else 0
    if have >= want:
        return True
    if have > want:
        with open(part, "r+b") as fh:
            fh.truncate(want)
        return True
    missing = want - have
    base = abs_start + have  # 缺口的第一个字节
    tail_dir = part.with_name(part.name + ".tail")
    shutil.rmtree(tail_dir, ignore_errors=True)
    tail_dir.mkdir(parents=True, exist_ok=True)

    seg = missing // segs + 1
    jobs = []
    for i in range(segs):
        s = base + i * seg
        e = min(abs_end, s + seg - 1)
        if s > e:
            break
        jobs.append((s, e, tail_dir / f"{i:02d}.seg"))

    print(
        f"  片 {part.name}: 已有 {have/1e6:.0f}MB / 需 {want/1e6:.0f}MB，"
        f"补 {missing/1e6:.0f}MB（{len(jobs)} 子段）",
        flush=True,
    )
    ok: dict[int, bool] = {}

    def worker(i: int, s: int, e: int, f: Path) -> None:
        ok[i] = pull(url, s, e, f)

    threads = [threading.Thread(target=worker, args=(i, s, e, f), daemon=True)
               for i, (s, e, f) in enumerate(jobs)]
    for t in threads:
        t.start()
    last_log = 0.0
    while any(t.is_alive() for t in threads):
        time.sleep(8)
        now = sum(f.stat().st_size for _s, _e, f in jobs if f.is_file())
        if time.time() - last_log >= 30:
            last_log = time.time()
            print(f"    {now/1e6:.0f}/{missing/1e6:.0f}MB ({100*now/missing:.1f}%)", flush=True)
    for t in threads:
        t.join(timeout=5)

    if not all(ok.get(i) for i in range(len(jobs))):
        print(f"  ! 片 {part.name} 有子段未完成，保留 {tail_dir.name}", flush=True)
        return False

    # 按序拼接追加；确保只追加 missing 字节
    before = part.stat().st_size
    with open(part, "ab") as fh:
        for _s, _e, f in jobs:
            with open(f, "rb") as src:
                shutil.copyfileobj(src, fh, 16 * 1024 * 1024)
    after = part.stat().st_size
    shutil.rmtree(tail_dir, ignore_errors=True)
    print(f"  ✓ 片 {part.name} 追加 {after - before} 字节 → 共 {after}", flush=True)
    return after == want


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("parts_dir")
    ap.add_argument("--conns", type=int, default=16)
    ap.add_argument("--segs", type=int, default=8)
    args = ap.parse_args()

    parts_dir = Path(args.parts_dir)
    if not parts_dir.is_dir():
        print(f"! 目录不存在：{parts_dir}", flush=True)
        return 2
    size = head_size(args.url)
    if size <= 0:
        print("! 拿不到远端大小", flush=True)
        return 2

    step = size // args.conns + 1
    bad = []
    for i in range(args.conns):
        s = i * step
        e = min(size - 1, s + step - 1)
        if s > e:
            break
        part = parts_dir / f"{i:03d}.part"
        want = e - s + 1
        have = part.stat().st_size if part.is_file() else 0
        if have != want:
            bad.append((i, part, s, e, have, want))

    if not bad:
        print("所有分片长度正确，无需修补", flush=True)
        return 0

    print(f"共 {len(bad)} 片待补，远端总长 {size}", flush=True)
    for i, part, s, e, have, want in bad:
        if have > want:
            with open(part, "r+b") as fh:
                fh.truncate(want)
            print(f"  片 {part.name} 截断 {have} → {want}", flush=True)

    todo = [b for b in bad if b[4] <= b[5]]
    results: dict[int, bool] = {}

    def worker(i: int, part: Path, s: int, e: int, _have: int, _want: int) -> None:
        try:
            results[i] = repair_part(args.url, part, s, e, args.segs)
        except Exception as exc:
            print(f"  ! 片 {part.name} 修补异常：{exc}", flush=True)
            results[i] = False

    # 所有待补分片同时开工：串行处理时一次只有 segs 条连接，
    # ModelScope 单连接只有 0.5~2MB/s，串行会把 5G 的 VAE 拖成半小时。
    # 并发后连接数是 len(todo)*segs，能跑满带宽。
    threads = [
        threading.Thread(target=worker, args=(i, part, s, e, have, want), daemon=True)
        for i, part, s, e, have, want in todo
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    all_ok = all(results.get(i) for i, *_ in todo)
    print("PARTS_OK" if all_ok else "PARTS_INCOMPLETE", flush=True)
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())

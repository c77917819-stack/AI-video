#!/usr/bin/env python3
"""成片体检：时长 / 音轨 / 口型连拍图。

生成的片子要人眼确认三件事，缺一条都不能说「成了」：
  1. 音轨在不在，时长和画面是否一致（Audio VAE 解码失败会静默丢音轨）
  2. 画面有没有崩（花屏、纯色、闪黑）
  3. 口型在不在动——把嘴部区域单独放大拼成连拍图，比看整帧清楚得多

用法：
  python scripts/h3_inspect.py /data4/h3_selftest.mp4
  python scripts/h3_inspect.py out.mp4 --fps 6 --cols 8
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


def ffprobe(path: Path) -> dict:
    out = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=index,codec_type,codec_name,width,height,duration,sample_rate,channels,nb_frames",
            "-show_entries",
            "format=duration,size,bit_rate",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout
    try:
        return json.loads(out or "{}")
    except Exception:
        return {}


def run(cmd: list[str]) -> bool:
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        print("  ! ffmpeg 失败：", (p.stderr or "")[-400:])
        return False
    return True


def sheet(src: Path, dst: Path, *, fps: float, cols: int, rows: int,
          vf_extra: str = "", scale: int = 320) -> bool:
    """按 fps 抽帧拼成连拍图；vf_extra 用于裁剪嘴部区域。

    tile 的 layout 必须写成 列x行 两个具体数字：这个 ffmpeg 版本不接受
    `6x0`（自动行数），会报 "Unable to parse layout option value"。
    """
    vf = f"fps={fps}"
    if vf_extra:
        vf += f",{vf_extra}"
    vf += f",scale={scale}:-2,tile={cols}x{rows}"
    return run(["ffmpeg", "-y", "-i", str(src), "-vf", vf, "-frames:v", "1", str(dst)])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--fps", type=float, default=4.0)
    ap.add_argument("--cols", type=int, default=6)
    ap.add_argument("--outdir", default="/tmp/h3_inspect")
    args = ap.parse_args()

    src = Path(args.video)
    if not src.is_file():
        print(f"! 文件不存在：{src}")
        return 2

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    print(f"=== {src.name} ({src.stat().st_size/1024/1024:.2f} MB) ===")
    meta = ffprobe(src)
    fmt = meta.get("format") or {}
    streams = meta.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)

    vdur = float(video.get("duration") or fmt.get("duration") or 0) if video else 0.0
    adur = float(audio.get("duration") or fmt.get("duration") or 0) if audio else 0.0
    print(f"总时长 : {float(fmt.get('duration') or 0):.2f}s")
    if video:
        print(
            f"视频流 : {video.get('codec_name')} {video.get('width')}x{video.get('height')}"
            f" {vdur:.2f}s"
        )
    else:
        print("视频流 : ✗ 没有！")
    if audio:
        print(
            f"音频流 : {audio.get('codec_name')} {audio.get('sample_rate')}Hz "
            f"{audio.get('channels')}ch {adur:.2f}s"
        )
    else:
        print("音频流 : ✗ 没有！口型无从谈起（Audio VAE 解码大概失败了）")

    problems = []
    if not video:
        problems.append("无视频流")
    if not audio:
        problems.append("无音轨")
    if video and audio and abs(vdur - adur) > 0.5:
        problems.append(f"音画时长差 {abs(vdur-adur):.2f}s")
    if problems:
        print("结论   : ✗ " + "；".join(problems))
    else:
        print("结论   : ✓ 音画轨道齐全且时长一致")

    # 全帧连拍：看整体是否崩坏、首帧是否和定妆图一致
    total = float(fmt.get("duration") or vdur or 0)
    rows = max(1, int((total * args.fps + args.cols - 1) // args.cols))
    full = outdir / "sheet_full.png"
    if sheet(src, full, fps=args.fps, cols=args.cols, rows=rows):
        print(f"整帧连拍: {full}")

    # 嘴部特写：对 9:16 竖屏取画面中部偏下、水平居中，放大后才看得出开合
    if video and video.get("width") and video.get("height"):
        w, h = int(video["width"]), int(video["height"])
        cw, ch = int(w * 0.5), int(h * 0.28)
        x, y = int((w - cw) / 2), int(h * 0.42)
        mouth = outdir / "sheet_mouth.png"
        if sheet(src, mouth, fps=args.fps, cols=args.cols, rows=rows,
                 vf_extra=f"crop={cw}:{ch}:{x}:{y}", scale=420):
            print(f"嘴部连拍: {mouth}")

    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())

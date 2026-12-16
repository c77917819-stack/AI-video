"""LivePortrait 执行器：只搬「眼睛」，不碰嘴。

为什么单独一个脚本
------------------
LivePortrait 的官方入口 `inference.py` 用 `tyro` 从命令行装配参数，且默认
`animation_region="all"`——那会把驱动视频的**嘴部动作**也套到目标视频上，
直接覆盖掉 H3 辛苦对齐出来的口型。这里不抄它的 CLI，而是直接 new 出
`ArgumentConfig` 并覆盖关键字段，保证「嘴部只认源视频（H3 成片）」这一条
不会被一次误传参数破坏。

核心参数语义（对照 `src/live_portrait_pipeline.py` 的 animate 循环）：
  * `animation_region="eyes"`：只有表情系数 [11,13,15,16,18] 取驱动视频的值，
    唇部 [6,12,14,17,19,20] 一律保留源视频逐帧的表情 → H3 口型原样不动；
  * `flag_relative_motion=True`：源是视频时走逐帧模板分支，`delta_new` 从
    源帧表情克隆，眼皮开合再叠加驱动的相对变化；
  * `flag_normalize_lip=False`：不要「先把嘴闭上再动画」，那会把 H3 的口型抹平；
  * `flag_lip_retargeting=flag_eye_retargeting=False`：官方标注 WIP，且会重算
    唇/眼开合比，等于二次改写口型，必须关；
  * `flag_stitching=True` + `flag_pasteback=True`：只重绘脸部裁剪区再贴回原帧，
    画面其余部分（背景、身体）保持 H3 原样；
  * `source_max_dim=1920`：默认 1280 会把 1344x768 的成片缩到 1280 宽，
    贴回后分辨率就变了，后续合片要再缩放一次，白掉画质；
  * `driving_option="pose-friendly"`：头姿不从驱动视频学（驱动只负责眨眼），
    避免整段视频跟着眨眼素材轻微晃动。

输出：`<output-dir>/<源名>--<驱动名>.mp4`（无音轨）。音频由上层用 ffmpeg
无损搬回，避免这里 aac 重编码。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path


def partial_fields(target_class, kwargs):
    """只把目标 dataclass 认识的字段喂进去（官方 inference.py 同款做法）。"""
    return target_class(**{k: v for k, v in kwargs.items() if hasattr(target_class, k)})


def _patch_video_io() -> dict:
    """把 LivePortrait 的 imageio 视频读写换成 cv2 + 系统 ffmpeg。

    为什么不直接装 ``imageio-ffmpeg``：torch26 这个环境里 pip 解析不到该包
    （Python 3.12 + 已装 imageio 2.38 的组合下反复失败），而它唯一的作用就是
    给 imageio 提供一个 ffmpeg 可执行文件。本机本来就有 ffmpeg，绕开这一层
    比折腾依赖干净得多，顺带还能把编码参数锁成项目统一口径（libx264 / crf18 /
    yuv420p / faststart），不用去猜 imageio 的默认 quality。

    注意 `images2video` / `load_video` 是被 `from ... import` 按名字拷进
    `live_portrait_pipeline` 命名空间的，所以两个模块都要打补丁，只改定义处无效。
    """
    import cv2
    import numpy as np
    import src.utils.video as vidmod
    import src.utils.io as iomod
    import src.live_portrait_pipeline as pipemod

    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"

    def load_video(video_info, n_frames=-1):
        cap = cv2.VideoCapture(str(video_info))
        frames: list = []
        while True:
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            # imageio 给的是 RGB，cv2 给的是 BGR —— 这里换回来，别让下游拿到倒色
            frames.append(np.ascontiguousarray(frame[..., ::-1]))
            if n_frames > 0 and len(frames) >= n_frames:
                break
        cap.release()
        return frames

    def images2video(images, wfp, **kwargs):
        fps = kwargs.get("fps", 30)
        if not len(images):
            raise RuntimeError("images2video: 没有帧")
        h, w = images[0].shape[:2]
        cmd = [
            ffmpeg, "-y",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "-",
            "-an", "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", str(wfp),
        ]
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for img in images:
                p.stdin.write(np.ascontiguousarray(img, dtype=np.uint8).tobytes())
        finally:
            p.stdin.close()
            p.wait()
        if p.returncode != 0:
            raise RuntimeError(f"images2video: ffmpeg rc={p.returncode}")

    patched = 0
    for mod in (vidmod, pipemod):
        if hasattr(mod, "images2video"):
            mod.images2video = images2video
            patched += 1
    for mod in (iomod, pipemod):
        if hasattr(mod, "load_video"):
            mod.load_video = load_video
            patched += 1
    return {"patched_attrs": patched, "ffmpeg": ffmpeg}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True, help="目标视频（H3 成片，无音轨）")
    ap.add_argument("--driving", required=True, help="驱动视频或已缓存的 .pkl 模板")
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--region", default="eyes", choices=["eyes", "lip", "exp", "pose", "all"])
    ap.add_argument("--root", default="/data5/LivePortrait")
    ap.add_argument("--max-dim", type=int, default=1920)
    ap.add_argument("--device", type=int, default=0)
    ap.add_argument("--cpu", action="store_true")
    args = ap.parse_args()

    root = Path(args.root).resolve()
    if not (root / "src" / "live_portrait_pipeline.py").is_file():
        print(json.dumps({"ok": False, "error": "liveportrait_root_missing", "root": str(root)}))
        return 2

    # LivePortrait 的配置里大量 make_abs_path('../../...') 是相对 src/config 的，
    # 必须把 cwd 切到仓库根目录，否则权重/资源路径全错。
    sys.path.insert(0, str(root))
    os.chdir(root)

    t0 = time.time()
    try:
        from src.config.argument_config import ArgumentConfig
        from src.config.crop_config import CropConfig
        from src.config.inference_config import InferenceConfig
        from src.live_portrait_pipeline import LivePortraitPipeline

        io_patch = _patch_video_io()

        a = ArgumentConfig()
        a.source = str(Path(args.source).resolve())
        a.driving = str(Path(args.driving).resolve())
        a.output_dir = str(Path(args.output_dir).resolve())
        Path(a.output_dir).mkdir(parents=True, exist_ok=True)

        # ---- 嘴部屏蔽：下面这几行是「不许覆盖 H3 口型」的全部依据 ----
        a.animation_region = args.region
        a.flag_relative_motion = True
        a.flag_normalize_lip = False
        a.flag_lip_retargeting = False
        a.flag_eye_retargeting = False
        a.flag_source_video_eye_retargeting = False
        a.flag_stitching = True
        a.flag_pasteback = True
        a.flag_do_crop = True
        a.flag_do_rot = True
        a.driving_option = "pose-friendly"
        a.source_max_dim = int(args.max_dim)
        a.source_division = 2
        a.device_id = int(args.device)
        a.flag_force_cpu = bool(args.cpu)
        a.flag_use_half_precision = not bool(args.cpu)
        a.audio_priority = "source"

        inf_cfg = partial_fields(InferenceConfig, a.__dict__)
        crop_cfg = partial_fields(CropConfig, a.__dict__)
        pipe = LivePortraitPipeline(inference_cfg=inf_cfg, crop_cfg=crop_cfg)

        wfp, wfp_concat = pipe.execute(a)
        # concat 只是「驱动|源|结果」三联对照图，成片用不到，删掉省磁盘
        try:
            if wfp_concat and Path(wfp_concat).is_file():
                Path(wfp_concat).unlink()
        except OSError:
            pass
        p = Path(wfp)
        if not p.is_file():
            print(json.dumps({"ok": False, "error": "liveportrait_no_output", "path": str(p)}))
            return 3
        print(
            json.dumps(
                {
                    "ok": True,
                    "path": str(p),
                    "region": args.region,
                    "seconds": round(time.time() - t0, 2),
                    "io_patch": io_patch,
                }
            )
        )
        return 0
    except Exception as exc:  # 失败必须给结构化错误：上层要能决定「跳过精修」而不是整片失败
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}"[:400],
                    "trace": traceback.format_exc()[-1200:],
                }
            )
        )
        return 4


if __name__ == "__main__":
    raise SystemExit(main())

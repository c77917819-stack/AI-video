#!/usr/bin/env python3
"""CLI for MiniMax-H3 Ref2VA (image + audio references)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--audio", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--prompt", default="")
    ap.add_argument("--seconds", type=float, default=6.0)
    ap.add_argument(
        "--num-frames",
        type=int,
        default=0,
        help="显式帧数（必须是 %%17==5 的合法值）；0=按 --seconds 规划",
    )
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--width", type=int, default=0, help="画布宽（0=按首帧图推导）")
    ap.add_argument("--height", type=int, default=0, help="画布高（0=按首帧图推导）")
    ap.add_argument("--ref2va", default="")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()

    # Local import so panel env without torch still loads h3_worker.status
    try:
        from app.video.h3_worker import estimate_ref2va_ram_gib, ref2va_status
    except Exception:
        # when executed as script path
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from app.video.h3_worker import estimate_ref2va_ram_gib, ref2va_status

    st = ref2va_status()
    if args.check:
        print(json.dumps(st, ensure_ascii=False))
        return 0 if st.get("ready") else 1
    if not st.get("ready"):
        print(json.dumps({"ok": False, "error": "ref2va_weights_incomplete", "ref2va": st}, ensure_ascii=False))
        return 2

    # 独立入口也要能自保：内存不够直接拒绝，别把机器拖死
    try:
        from app.video import memguard

        need = estimate_ref2va_ram_gib(st)
        try:
            memguard.check(need, "H3 Ref2VA 成片", allow_override=True)
        except memguard.MemoryGuardError as exc:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "error": "h3_memory_insufficient",
                        "error_message": str(exc),
                        "need_gib": round(need, 1),
                        "memory": memguard.snapshot(),
                    },
                    ensure_ascii=False,
                )
            )
            return 6
    except ImportError:
        pass

    ref2va = Path(args.ref2va or st.get("ref2va") or "")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    seconds = max(5.0, min(15.0, float(args.seconds or 6)))
    # 帧数必须是 VAE 能整除的合法值（%17==5）。直接把 144 丢进去不会被拒绝，
    # 而是被静默补到 158，超出这个模型的稳定长度、整片崩成无人脸——所以这里挡在入口。
    from app.video.h3_frames import MIN_VALID_FRAMES, is_legal, legal_above, plan_frames

    if args.num_frames and int(args.num_frames) > 0:
        num_frames = int(args.num_frames)
        if not is_legal(num_frames) or num_frames < MIN_VALID_FRAMES:
            # 107 满足 %17==5 但低于 H3 的 120 帧下限，会在 before_encoder 直接报错，
            # 所以这里不只检查「整除」，还要卡住下界。
            snapped = legal_above(max(num_frames, MIN_VALID_FRAMES))
            print(
                json.dumps(
                    {
                        "warn": "num_frames_not_legal",
                        "requested": num_frames,
                        "legal": snapped,
                        "formula": "num_frames % 17 == 5 and >= 120",
                    },
                    ensure_ascii=False,
                )
            )
            num_frames = snapped
    else:
        num_frames = plan_frames(seconds)["num_frames"]
    seconds = num_frames / 24.0

    try:
        import torch
        from PIL import Image
        from diffusers.modular_pipelines import ModularPipeline
        from diffusers.modular_pipelines.minimax_h3 import (
            MiniMaxH3AudioReference,
            MiniMaxH3ImageReference,
        )
    except Exception as exc:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "h3_deps_missing",
                    "error_message": f"无法导入 MiniMax-H3 / diffusers：{exc}",
                },
                ensure_ascii=False,
            )
        )
        return 3

    try:
        pipe = ModularPipeline.from_pretrained(str(ref2va), trust_remote_code=True)
        # modular 管线只加载「结构」，权重需要显式 load_components；
        # 不加载时各子模块是 None，调用会报 'NoneType' object has no attribute 'image_processor'
        #
        # 显存不够：Ref2VA 权重 ~66GB > 47.5GB 单卡。策略按优先级：
        #   1) load_components(device_map="auto", max_memory=...) → accelerate 按预算
        #      把放不下的层放 CPU（等价 sequential/group offload）；
        #   2) 加载完再试 enable_sequential_cpu_offload / enable_model_cpu_offload /
        #      enable_group_offload（不同 diffusers 版本方法名不同）；
        #   3) 都不行才整块 .to(cuda)，OOM 时给出可执行的提示。
        import os as _os

        gpu_gib = _os.environ.get("AI_VIDEO_H3_GPU_GIB", "40")
        mode = _os.environ.get("AI_VIDEO_H3_OFFLOAD", "map").lower()
        gpu = torch.device("cuda:0") if torch.cuda.is_available() else torch.device("cpu")
        offloaded = False
        if hasattr(pipe, "load_components"):
            # 全部先落到 CPU（bf16），再由 offload 策略按需搬上显存
            pipe.load_components(dtype=torch.bfloat16)
        if mode == "group" and gpu.type == "cuda":
            # Ref2VA 权重 ~66GB > 47.5GB 单卡，必须 group offload：
            # 只把当前激活的 block 组搬进显存，其余留在 CPU（本质就是
            # enable_sequential_cpu_offload 的块级版本，快得多）
            try:
                from diffusers.hooks import apply_group_offloading

                per_group = int(_os.environ.get("AI_VIDEO_H3_BLOCKS_PER_GROUP", "1"))
                heavy = []
                for name in ("transformer_ref", "text_encoder"):
                    comp = getattr(pipe, name, None)
                    if isinstance(comp, torch.nn.Module):
                        heavy.append((name, comp))
                for name, comp in heavy:
                    apply_group_offloading(
                        comp,
                        onload_device=gpu,
                        offload_device=torch.device("cpu"),
                        offload_type="block_level",
                        num_blocks_per_group=per_group,
                        use_stream=True,
                    )
                for name in ("vae", "audio_vae"):
                    comp = getattr(pipe, name, None)
                    if isinstance(comp, torch.nn.Module):
                        comp.to(gpu)
                offloaded = bool(heavy)
                print(
                    json.dumps({"h3_load": "group_offload", "modules": [n for n, _ in heavy]}),
                    file=sys.stderr,
                )
            except Exception as exc:
                print(
                    json.dumps({"h3_offload_fail": "group", "err": str(exc)[:200]}),
                    file=sys.stderr,
                )
                offloaded = False
        if not offloaded and mode == "map" and gpu.type == "cuda":
            try:
                pipe.load_components(
                    dtype=torch.bfloat16,
                    device_map="auto",
                    max_memory={0: f"{gpu_gib}GiB", "cpu": "200GiB"},
                )
                offloaded = True
                print(json.dumps({"h3_load": "device_map", "gpu_budget_gib": gpu_gib}), file=sys.stderr)
            except Exception as exc:
                print(json.dumps({"h3_offload_fail": "map", "err": str(exc)[:200]}), file=sys.stderr)
        if not offloaded:
            for meth in (
                "enable_sequential_cpu_offload",
                "enable_model_cpu_offload",
                "enable_group_offload",
            ):
                fn = getattr(pipe, meth, None)
                if not callable(fn):
                    continue
                try:
                    fn()
                    offloaded = True
                    print(json.dumps({"h3_load": meth}), file=sys.stderr)
                    break
                except Exception as exc:
                    print(json.dumps({"h3_offload_fail": meth, "err": str(exc)[:160]}), file=sys.stderr)
        if not offloaded and hasattr(pipe, "to"):
            pipe.to(gpu)
        references = [
            MiniMaxH3ImageReference.from_file(args.image),
            MiniMaxH3AudioReference.from_file(args.audio),
        ]
        # 画布：没指定就按首帧图长宽比推导（横屏项目不能被塞进竖画幅）
        canvas: dict = {}
        if args.width and args.height:
            canvas = {"width": int(args.width), "height": int(args.height)}
        else:
            try:
                from PIL import Image as _Img

                with _Img.open(args.image) as _im:
                    _iw, _ih = _im.size
                _r = _iw / _ih if _ih else 16 / 9
                _unit = 32
                if _r >= 1:
                    _h = 768
                    _w = max(_h, min(1344, int(round(768 * _r / _unit)) * _unit))
                else:
                    _w = 768
                    _h = max(_w, min(1344, int(round(768 / _r / _unit)) * _unit))
                canvas = {"width": _w, "height": _h}
            except Exception:
                canvas = {"width": 1344, "height": 768}
        result = pipe(
            prompt=args.prompt or "cinematic talking portrait, natural lip sync",
            references=references,
            num_frames=num_frames,
            **canvas,
            generator=torch.Generator(device="cuda" if torch.cuda.is_available() else "cpu").manual_seed(
                int(args.seed or 0)
            ),
        )
        # Best-effort export — API shape may vary by diffusers build
        video = None
        if hasattr(result, "frames"):
            video = result.frames
        elif isinstance(result, dict) and "frames" in result:
            video = result["frames"]
        elif hasattr(result, "videos"):
            video = result.videos
        if video is None:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "error": "h3_no_frames",
                        "error_message": "H3 返回中没有可导出的帧；请检查 diffusers MiniMax-H3 API",
                    },
                    ensure_ascii=False,
                )
            )
            return 4
        # Prefer pipeline helper if any
        if hasattr(pipe, "export_to_video"):
            pipe.export_to_video(video, str(out), fps=24)
        else:
            from diffusers.utils import export_to_video

            frames = video[0] if isinstance(video, (list, tuple)) and video else video
            export_to_video(frames, str(out), fps=24)
        print(
            json.dumps(
                {
                    "ok": True,
                    "provider": "h3_ref2va",
                    "video_engine": "h3_ref2va",
                    "path": str(out),
                    "num_frames": num_frames,
                    "seconds": seconds,
                },
                ensure_ascii=False,
            )
        )
        return 0
    except Exception as exc:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "h3_ref2va_exception",
                    "error_message": str(exc)[:500],
                },
                ensure_ascii=False,
            )
        )
        return 5


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""H3 快路径：turbo LoRA（4 步）+ 音频钉扎，跑 diffusers 全精度管路。

为什么需要这个包装
------------------
本机能跑 H3 的只有两条路，各有致命短板：

  * ComfyUI 量化 4 步 —— 快，但 ``int8_convrot`` 要求 CUDA 13（驱动 580+），
    本机 550 会算出错误条件、整片噪声。已由 ``h3_comfy.quant_blocked_reason``
    明确拦下。
  * diffusers 全精度 —— 画面正确，但没有 turbo LoRA，必须 20-30 步，
    实测 83 秒/步（1344x768），单片段约 28 分钟，20 段要 9 小时。

这个脚本给第二条路补上「4 步」能力：把量化版那个 turbo LoRA 转成 diffusers
格式后合并进权重（转换逻辑见 ``app.video.h3_turbo_lora``），同时装上音频钉扎
（``app.video.h3_pin``），让嘴型跟着我们的 TTS。

为什么不改 diffusers 源码、也不复制编排脚本
------------------------------------------
现有 ``run_h3_denoise_fast.py`` 里的显存编排（24 块上卡 + 26 块留内存 + 前后
hook）是经过多次 OOM 调出来的，重写风险很高。这里只做两处 monkeypatch，
然后 exec 原脚本，编排逻辑完全复用。

用法
----
    python scripts/h3_fast.py --image ... --audio ... --out ... --steps 4
参数与原 denoise 脚本一致，额外支持：

    --lora PATH         turbo LoRA 路径（默认量化目录里那个）
    --lora-strength F   合并强度（默认 1.0，可用于 A/B）
    --no-lora           不合并 LoRA（对照组）
    --no-pin            不钉音频（对照组）
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

STATE: dict = {"t0": time.time(), "merged": False, "lora": None, "strength": 1.0}


def _log(phase: str, **kw) -> None:
    print(
        json.dumps(
            {"phase": phase, "sec": round(time.time() - STATE["t0"], 1), **kw},
            ensure_ascii=False,
        ),
        flush=True,
    )


def install_lora_merge() -> None:
    """在 ``load_components`` 返回后合并一次 LoRA。

    选这个时机是因为此刻权重刚加载完、全部还在 CPU，合并时的临时显存/内存
    峰值最小；再晚就要跟 offload 编排抢资源。
    """
    from diffusers import ModularPipeline

    from app.video.h3_turbo_lora import merge_turbo_lora

    orig = ModularPipeline.load_components

    def patched(self, *args, **kwargs):
        result = orig(self, *args, **kwargs)
        if STATE["merged"]:
            return result
        STATE["merged"] = True
        if not STATE.get("lora"):
            _log("lora_skip", reason="disabled")
            return result
        try:
            tr = self.transformer_ref
        except Exception as exc:  # 加载失败时不要把整次生成拖垮
            _log("lora_skip", reason=f"no_transformer:{type(exc).__name__}")
            return result
        try:
            stats = merge_turbo_lora(
                tr,
                STATE["lora"],
                strength=float(STATE["strength"]),
                log=_log,
            )
            STATE["lora_stats"] = stats
        except Exception as exc:
            _log("lora_error", err=f"{type(exc).__name__}: {exc}"[:300])
            STATE["lora_stats"] = {"error": str(exc)[:300]}
        return result

    ModularPipeline.load_components = patched


def main() -> None:
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--lora", default=None)
    ap.add_argument("--lora-strength", type=float, default=1.0)
    ap.add_argument("--no-lora", action="store_true")
    ap.add_argument("--no-pin", action="store_true")
    known, rest = ap.parse_known_args()

    STATE["strength"] = float(known.lora_strength)
    if not known.no_lora:
        from app.video.h3_turbo_lora import LORA_SOURCE

        STATE["lora"] = str(Path(known.lora).expanduser()) if known.lora else str(LORA_SOURCE)

    # 音频：优先取 --audio 参数，用于钉扎
    audio_path = None
    for idx, a in enumerate(rest):
        if a == "--audio" and idx + 1 < len(rest):
            audio_path = rest[idx + 1]
        elif a.startswith("--audio="):
            audio_path = a.split("=", 1)[1]

    install_lora_merge()
    _log("lora_installed", lora=STATE.get("lora"), strength=STATE["strength"])

    if not known.no_pin and audio_path:
        from app.video.h3_pin import install_audio_pin

        pinner = install_audio_pin(audio_path, log=_log)
        STATE["pinner"] = pinner
        _log("pin_installed", audio=audio_path)
    else:
        _log("pin_skip", reason="disabled")

    target = _ROOT / "artifacts" / "h3-bare-test-20261211" / "run_h3_denoise_fast.py"
    if not target.is_file():
        _log("fatal", err=f"denoise 脚本不存在：{target}")
        raise SystemExit(2)

    src = target.read_text(encoding="utf-8")
    sys.argv = [str(target), *rest]
    namespace = {"__name__": "__main__", "__file__": str(target)}
    try:
        exec(compile(src, str(target), "exec"), namespace)
    finally:
        pinner = STATE.get("pinner")
        if pinner is not None:
            _log(
                "pin_summary",
                applied=getattr(pinner, "applied", None),
                error=getattr(pinner, "error", None),
            )
        stats = STATE.get("lora_stats")
        if stats is not None:
            _log("lora_summary", **{k: v for k, v in stats.items() if k != "skipped"})


if __name__ == "__main__":
    main()

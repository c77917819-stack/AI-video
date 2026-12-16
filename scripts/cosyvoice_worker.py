#!/usr/bin/env python3
"""CosyVoice2-0.5B 合成 worker（一次性子进程，读完即退释放显存）。

由 ``app/video/cosyvoice_tts.py`` 在独立的 ``/data4/cosyvoice-venv`` 里拉起，
不污染主程序 ``.venv``、也不动 H3 使用的 torch 环境。stdin 传 JSON 请求，
结果音频写到 ``out``，执行摘要写到 ``--meta-out``（不用 stdout，避免日志混进 JSON）。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model-dir", required=True)
    ap.add_argument("--meta-out", required=True)
    args = ap.parse_args()

    req = json.loads(sys.stdin.read() or "{}")
    text = str(req.get("text") or "").strip()
    if not text:
        raise SystemExit("empty text")
    out_path = Path(str(req["out"]))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    mode = str(req.get("mode") or "instruct2").lower()
    instruct = str(req.get("instruct") or "").strip()
    prompt_wav = str(req.get("prompt_wav") or "")
    prompt_text = str(req.get("prompt_text") or "")
    speed = float(req.get("speed") or 1.0)
    if not (0.5 <= speed <= 2.0):
        speed = max(0.5, min(2.0, speed))
    if not Path(prompt_wav).is_file():
        raise SystemExit(f"prompt_wav missing: {prompt_wav}")

    # 屏蔽 wetext：frontend 初始化时会尝试从 modelscope 下载 wetext 模型（无 token 403 且卡 20s）。
    # 我们统一 text_frontend=False，直接让 CosyVoiceFrontEnd 走「no frontend」分支。
    import sys as _sys
    _sys.modules["wetext"] = None  # type: ignore[assignment]

    t0 = time.time()
    import torch
    import torchaudio
    from cosyvoice.cli.cosyvoice import CosyVoice2

    use_fp16 = bool(req.get("fp16")) and torch.cuda.is_available()
    cosy = CosyVoice2(
        args.model_dir,
        load_jit=False,
        load_trt=False,
        load_vllm=False,
        fp16=use_fp16,
    )
    t_load = time.time() - t0

    t1 = time.time()
    used_mode = "instruct2" if (mode == "instruct2" and instruct) else "zero_shot"
    if used_mode == "instruct2":
        # CosyVoice2 的 instruct2 约定以 <|endofprompt|> 结尾，不写会当成正文念。
        if not instruct.endswith("<|endofprompt|>"):
            instruct = instruct + "<|endofprompt|>"
        # text_frontend=False：避免 wetext 首次联网下模型卡 20s（且内网 403）；
        # 台词本身已经是规范化中文文本，不需要再跑一遍文本正则。
        gen = cosy.inference_instruct2(
            text, instruct, prompt_wav, stream=False, speed=speed, text_frontend=False
        )
    else:
        gen = cosy.inference_zero_shot(
            text, prompt_text, prompt_wav, stream=False, speed=speed, text_frontend=False
        )

    chunks = []
    for item in gen:
        speech = item.get("tts_speech")
        if isinstance(speech, torch.Tensor):
            chunks.append(speech.detach().cpu())
    if not chunks:
        raise SystemExit("cosyvoice produced no audio")
    speech = torch.cat(chunks, dim=1)
    torchaudio.save(str(out_path), speech, int(cosy.sample_rate))

    meta = {
        "ok": True,
        "mode": used_mode,
        "fp16": bool(use_fp16),
        "device": "cuda" if torch.cuda.is_available() else "cpu",
        "sample_rate": int(cosy.sample_rate),
        "frames": int(speech.shape[-1]),
        "load_sec": round(t_load, 2),
        "synth_sec": round(time.time() - t1, 2),
        "elapsed_sec": round(time.time() - t0, 2),
    }
    Path(args.meta_out).write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

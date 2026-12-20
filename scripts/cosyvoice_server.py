#!/usr/bin/env python3
"""常驻 CosyVoice2 合成服务（单进程只加载一次模型，按请求串行合成）。

由 /data4/cosyvoice-venv/bin/python 启动；POST /synth 接受与 cosyvoice_worker.py
相同的 JSON 字段（text/out/prompt_wav/prompt_text/instruct/mode/speed/fp16），
返回 worker_meta JSON。进程退出即释放显存。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def _looks_like_repeat(tokens: list[int]) -> bool:
    """检测 LLM 语音 token 生成是否陷入循环重复（CosyVoice2 偶发拖长 2–3 倍的根因）。

    自然语音 token 近似随机，连续 6 个 token 在最近 72 个 token 内精确重现几乎不可能；
    而重复幻觉会按同一段 token 循环。检测到后提前停止生成，由服务端丢弃并重采样。
    """
    n = len(tokens)
    if n < 36:
        return False
    tail = tokens[-6:]
    lo = max(0, n - 6 - 72)
    # 要求更早的窗口与尾部不重叠，避免相邻滑动窗口误报
    for i in range(lo, n - 12):
        if tokens[i:i + 6] == tail:
            return True
    return False


def _install_repeat_guard(loop_state: dict) -> None:
    """包一层 Qwen2LM.inference：限制最大生成长度，并在重复循环时提前停止。"""
    from cosyvoice.llm import llm as _llm_mod

    orig = _llm_mod.Qwen2LM.inference
    max_ratio = float(os.environ.get("COSYVOICE_MAX_TOKEN_TEXT_RATIO", "14"))

    def guarded(
        self,
        text,
        text_len,
        prompt_text,
        prompt_text_len,
        prompt_speech_token,
        prompt_speech_token_len,
        embedding,
        sampling: int = 25,
        max_token_text_ratio: float | None = None,
        min_token_text_ratio: float = 2,
        uuid: str = "",
    ):
        ratio = max_ratio if max_token_text_ratio is None else max_token_text_ratio
        try:
            n_text = int(text_len.item()) if hasattr(text_len, "item") else int(text_len)
        except Exception:
            n_text = 0
        max_len = max(1, int(n_text * ratio))
        tokens: list[int] = []
        count = 0
        for tok in orig(
            self,
            text=text,
            text_len=text_len,
            prompt_text=prompt_text,
            prompt_text_len=prompt_text_len,
            prompt_speech_token=prompt_speech_token,
            prompt_speech_token_len=prompt_speech_token_len,
            embedding=embedding,
            sampling=sampling,
            max_token_text_ratio=ratio,
            min_token_text_ratio=min_token_text_ratio,
            uuid=uuid,
        ):
            count += 1
            tokens.append(int(tok))
            if _looks_like_repeat(tokens):
                loop_state["loop"] = True
                return
            yield tok
        # 没吐 EOS 而是撞到 max_len：说明模型在拖长/复读被硬截断，不能当正常语音放行
        if count >= max_len:
            loop_state["loop"] = True

    _llm_mod.Qwen2LM.inference = guarded  # type: ignore[assignment]


def _parse(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=18123)
    ap.add_argument("--model-dir", default="/data4/Models/CosyVoice2-0.5B")
    ap.add_argument("--python", default="/data4/cosyvoice-venv/bin/python")
    return ap.parse_args(argv)


def main() -> int:
    args = _parse(sys.argv[1:])
    sys.modules["wetext"] = None  # type: ignore[assignment]
    import torch
    import torchaudio
    from cosyvoice.cli.cosyvoice import CosyVoice2

    t0 = time.time()
    cosy = CosyVoice2(args.model_dir, load_jit=False, load_trt=False, load_vllm=False, fp16=True)
    sample_rate = int(cosy.sample_rate)
    print(f"[cosyvoice-server] model loaded in {time.time() - t0:.1f}s sr={sample_rate}", flush=True)
    lock = threading.Lock()
    loop_state = {"loop": False}
    try:
        _install_repeat_guard(loop_state)
        print("[cosyvoice-server] repeat guard installed", flush=True)
    except Exception as exc:  # 不影响主流程；客户端仍有重试兜底
        print(f"[cosyvoice-server] repeat guard install failed: {exc}", flush=True)
    try:
        srv_tries = max(1, min(8, int(os.environ.get("COSYVOICE_SERVER_ATTEMPTS") or 4)))
    except Exception:
        srv_tries = 4

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *a):  # noqa: D401
            pass

        def _send(self, code: int, obj: dict) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):  # noqa: N802
            if self.path.startswith("/health"):
                self._send(200, {"ok": True, "sample_rate": sample_rate})
            else:
                self._send(404, {"ok": False, "error": "not_found"})

        def do_POST(self):  # noqa: N802
            if not self.path.startswith("/synth"):
                self._send(404, {"ok": False, "error": "not_found"})
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
                req = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            except Exception as exc:
                self._send(400, {"ok": False, "error": f"bad_json: {exc}"})
                return
            try:
                text = str(req.get("text") or "").strip()
                if not text:
                    raise RuntimeError("empty_text")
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
                    raise RuntimeError(f"prompt_wav missing: {prompt_wav}")
                t1 = time.time()
                used_mode = "instruct2" if (mode == "instruct2" and instruct) else "zero_shot"
                chars = len(re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", text))
                speech = None
                attempts_used = 0
                with lock:
                    for _attempt in range(srv_tries):
                        attempts_used += 1
                        loop_state["loop"] = False
                        if used_mode == "instruct2":
                            if not instruct.endswith("<|endofprompt|>"):
                                instruct = instruct + "<|endofprompt|>"
                            gen = cosy.inference_instruct2(
                                text, instruct, prompt_wav, stream=False, speed=speed, text_frontend=False
                            )
                        else:
                            gen = cosy.inference_zero_shot(
                                text, prompt_text, prompt_wav, stream=False, speed=speed, text_frontend=False
                            )
                        chunks = []
                        for item in gen:
                            sp = item.get("tts_speech")
                            if isinstance(sp, torch.Tensor):
                                chunks.append(sp.detach().cpu())
                        if not chunks:
                            continue
                        cand = torch.cat(chunks, dim=1)
                        dur = cand.shape[-1] / sample_rate
                        bad = bool(loop_state["loop"])
                        # 极端拖长（字/秒 < 1.55）或 token 循环截断：丢弃并在服务端重采样
                        if chars > 0 and dur > 0 and (chars / max(0.05, dur)) < 1.55:
                            bad = True
                        speech = cand
                        if not bad:
                            break
                    if speech is None:
                        raise RuntimeError("cosyvoice produced no audio")
                    torchaudio.save(str(out_path), speech, sample_rate)
                meta = {
                    "ok": True,
                    "mode": used_mode,
                    "fp16": True,
                    "device": "cuda" if torch.cuda.is_available() else "cpu",
                    "sample_rate": sample_rate,
                    "frames": int(speech.shape[-1]),
                    "load_sec": 0.0,
                    "attempts": attempts_used,
                    "loop_cut": bool(loop_state["loop"]),
                    "synth_sec": round(time.time() - t1, 2),
                    "elapsed_sec": round(time.time() - t1, 2),
                }
                self._send(200, meta)
            except Exception as exc:
                self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:900]})

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"[cosyvoice-server] listening on http://{args.host}:{args.port}", flush=True)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

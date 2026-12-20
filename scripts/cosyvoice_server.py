#!/usr/bin/env python3
"""常驻 CosyVoice2 合成服务（单进程只加载一次模型，按请求串行合成）。

由 /data4/cosyvoice-venv/bin/python 启动；POST /synth 接受与 cosyvoice_worker.py
相同的 JSON 字段（text/out/prompt_wav/prompt_text/instruct/mode/speed/fp16），
返回 worker_meta JSON。进程退出即释放显存。
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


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
                with lock:
                    used_mode = "instruct2" if (mode == "instruct2" and instruct) else "zero_shot"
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
                        speech = item.get("tts_speech")
                        if isinstance(speech, torch.Tensor):
                            chunks.append(speech.detach().cpu())
                    if not chunks:
                        raise RuntimeError("cosyvoice produced no audio")
                    speech = torch.cat(chunks, dim=1)
                    torchaudio.save(str(out_path), speech, sample_rate)
                meta = {
                    "ok": True,
                    "mode": used_mode,
                    "fp16": True,
                    "device": "cuda" if torch.cuda.is_available() else "cpu",
                    "sample_rate": sample_rate,
                    "frames": int(speech.shape[-1]),
                    "load_sec": 0.0,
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

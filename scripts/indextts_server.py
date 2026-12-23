#!/usr/bin/env python3
"""常驻 IndexTTS-2.5 合成服务（单进程只加载一次模型，按请求串行合成）。

启动示例（用 CosyVoice 的 venv，已装好 torch + IndexTTS 依赖）：
    /data4/cosyvoice-venv/bin/python scripts/indextts_server.py --port 18124

POST /synth 接受 JSON：
    text / out / prompt_wav / emo_vector(8 维 float) / duration_factor / emo_audio_prompt / emo_alpha
返回 meta JSON（ok / sample_rate / mode / synth_sec ...）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def _bootstrap_env() -> None:
    os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("USE_MODELSCOPE", "true")
    for p in ("/data4/indextts-pylibs", "/data4/index-tts"):
        if p not in sys.path:
            sys.path.insert(0, p)


def _parse(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=18124)
    ap.add_argument("--model-dir", default="/data4/index-tts/checkpoints")
    ap.add_argument("--cfg", default="/data4/index-tts/checkpoints/config.yaml")
    return ap.parse_args(argv)


def main() -> int:
    args = _parse(sys.argv[1:])
    _bootstrap_env()
    import torch
    from indextts.infer_v2_5 import IndexTTS2

    t0 = time.time()
    tts = IndexTTS2(
        cfg_path=args.cfg,
        model_dir=args.model_dir,
        use_bf16=True,
        use_qwen_emo=False,
    )
    sample_rate = 22050
    print(f"[indextts-server] model loaded in {time.time() - t0:.1f}s sr={sample_rate}", flush=True)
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
                self._send(200, {
                    "ok": True,
                    "sample_rate": sample_rate,
                    "cuda": bool(torch.cuda.is_available()),
                    "allocated_gb": round(torch.cuda.memory_allocated() / 1e9, 2) if torch.cuda.is_available() else 0,
                })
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
                prompt_wav = str(req.get("prompt_wav") or "")
                if not Path(prompt_wav).is_file():
                    raise RuntimeError(f"prompt_wav missing: {prompt_wav}")
                emo_vector = req.get("emo_vector")
                if isinstance(emo_vector, list):
                    emo_vector = [float(x) for x in emo_vector]
                    if len(emo_vector) != 8:
                        raise RuntimeError("emo_vector must have 8 dims")
                else:
                    emo_vector = None
                duration_factor = float(req.get("duration_factor") or 1.0)
                duration_factor = max(0.5, min(2.0, duration_factor))
                emo_audio_prompt = str(req.get("emo_audio_prompt") or "").strip() or None
                if emo_audio_prompt and not Path(emo_audio_prompt).is_file():
                    emo_audio_prompt = None
                emo_alpha = float(req.get("emo_alpha") or 1.0)
                t1 = time.time()
                with lock:
                    tts.infer(
                        spk_audio_prompt=prompt_wav,
                        text=text,
                        output_path=str(out_path),
                        lang="ZH",
                        emo_audio_prompt=emo_audio_prompt,
                        emo_alpha=emo_alpha,
                        emo_vector=emo_vector,
                        duration_factor=duration_factor,
                        text_normalization=True,
                        verbose=False,
                    )
                if not out_path.is_file():
                    raise RuntimeError("indextts produced no audio")
                meta = {
                    "ok": True,
                    "mode": "indextts2_emotion_vector" if emo_vector is not None else "indextts2_zero_shot",
                    "device": "cuda" if torch.cuda.is_available() else "cpu",
                    "sample_rate": sample_rate,
                    "duration_factor": duration_factor,
                    "emo_vector": emo_vector,
                    "load_sec": 0.0,
                    "synth_sec": round(time.time() - t1, 2),
                    "elapsed_sec": round(time.time() - t1, 2),
                }
                self._send(200, meta)
            except Exception as exc:
                self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:900]})

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"[indextts-server] listening on http://{args.host}:{args.port}", flush=True)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

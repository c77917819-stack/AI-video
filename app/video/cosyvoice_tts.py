"""CosyVoice2-0.5B 本机推理 provider（替换 edge-tts 的「僵硬盘播腔」）。

为什么走子进程
--------------
主程序跑在项目自己的 ``.venv``（没有 torch），H3 跑在 ``/data5/ai-video-torch26``
（torch/transformers 版本是给 ComfyUI 用的）。CosyVoice2-0.5B 单独装在
``/data4/cosyvoice-venv``，由本模块合成时临时拉一个 worker 子进程；合成完进程
退出、显存立刻归还，绝不会和 48G 的 MiniMax-H3 抢显存。GPU 空闲显存不足时
自动把 ``CUDA_VISIBLE_DEVICES`` 置空走 CPU，宁可慢也不 OOM。

接口契约
--------
``synthesize_cosyvoice(path, *, text, seconds, voice, emotion)`` 与
``local_tts.synthesize_edge_tts`` 形状一致，写同名 ``.tts.json``：
  * ``voice`` 仍用 edge 声线 ID（locks.voice_map 不改），映射到
    ``assets/voices/<voice>.wav`` + ``.txt`` 参考音色；
  * ``emotion`` 仍是分镜的 emotion 字段，映射成 instruct2 的自然语言情绪指令；
  * 原生 24kHz 输出统一重采样到 32kHz（对齐 MiniMax-H3 Audio VAE），并按
    ``seconds`` 自动测语音结尾、调速重合成、最后 apad/atrim，防止裁掉尾字。
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

from app.video.providers import _find_ffmpeg

_TTS_SAMPLE_RATE = 32000
_DEFAULT_ROOT = "/data4/CosyVoice"
_DEFAULT_PYTHON = "/data4/cosyvoice-venv/bin/python"
_DEFAULT_MODEL_DIR = "/data4/Models/CosyVoice2-0.5B"
_REPO_ROOT = Path(__file__).resolve().parents[2]
_WORKER = _REPO_ROOT / "scripts" / "cosyvoice_worker.py"
_VOICES_DIR = _REPO_ROOT / "assets" / "voices"
_DEFAULT_REF_VOICE = "zh-CN-XiaoxiaoNeural"

# 情绪 → instruct2 指令。与 app/video/tts_emotion.py 的 PROSODY 键一一对应。
# 实测（2026-12-16）：CosyVoice2 的 instruct2 对长指令很敏感，多写「语速偏慢/整体要自然」
# 会把 24 字台词拖到 11s；简短一句情绪风格最稳（5.4~6.5s），语速交给 speed 参数调，
# 句尾的 <|endofprompt|> 由 worker 统一补。
INSTRUCT_BY_EMOTION: dict[str, str] = {
    "anxious": "用紧张、焦虑的语气说这句话",
    "angry": "用生气、愤怒的语气说这句话",
    "fear": "用害怕、惊慌的语气说这句话",
    "shocked": "用惊讶、震惊的语气说这句话",
    "grieving": "用悲伤、难过的语气说这句话",
    "determined": "用坚定、果断的语气说这句话",
    "vulnerable": "用委屈、脆弱的语气说这句话",
    "suspicious": "用怀疑、戒备的语气说这句话",
    "worried": "用担心、不安的语气说这句话",
    "exhausted": "用疲惫、有气无力的语气说这句话",
    "resigned": "用无奈、叹气的语气说这句话",
    "composed": "用平静、克制的语气说这句话",
    "neutral": "用自然、口语化的语气说这句话",
}

_MAX_SPEED = 1.35
_MIN_SPEED = 0.75


def _root() -> Path:
    return Path(os.environ.get("AI_VIDEO_COSYVOICE_ROOT") or _DEFAULT_ROOT)


def _python() -> Path:
    return Path(os.environ.get("AI_VIDEO_COSYVOICE_PYTHON") or _DEFAULT_PYTHON)


def _model_dir() -> Path:
    return Path(os.environ.get("AI_VIDEO_COSYVOICE_MODEL") or _DEFAULT_MODEL_DIR)


def _voices_dir() -> Path:
    return Path(os.environ.get("AI_VIDEO_COSYVOICE_VOICES") or _VOICES_DIR)


def _required_model_files() -> tuple[str, ...]:
    return (
        "cosyvoice2.yaml",
        "llm.pt",
        "flow.pt",
        "hift.pt",
        "campplus.onnx",
        "speech_tokenizer_v2.onnx",
        "CosyVoice-BlankEN/model.safetensors",
    )


def cosyvoice_status() -> dict:
    """可用性探测（不发请求、不加载模型，面板 /api/system 用）。"""
    model = _model_dir()
    missing = [n for n in _required_model_files() if not (model / n).is_file()]
    py = _python()
    root = _root()
    voices = _voices_dir()
    return {
        "available": not missing and py.is_file() and _WORKER.is_file() and root.is_dir(),
        "model_dir": str(model),
        "missing": missing,
        "python": str(py),
        "python_ok": py.is_file(),
        "root": str(root),
        "root_ok": root.is_dir(),
        "worker": str(_WORKER),
        "worker_ok": _WORKER.is_file(),
        "voices_dir": str(voices),
        "ref_voices": sorted(p.stem for p in voices.glob("*.wav")) if voices.is_dir() else [],
    }


def cosyvoice_available() -> bool:
    try:
        return bool(cosyvoice_status().get("available"))
    except Exception:
        return False


def _rate_pct(rate: str) -> int:
    try:
        return int(str(rate).strip().replace("%", "").replace("+", ""))
    except Exception:
        return 0


def _gpu_free_mb() -> int | None:
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout
        vals = [int(x.strip()) for x in out.splitlines() if x.strip().strip("-").isdigit()]
        return min(vals) if vals else None
    except Exception:
        return None


def _use_gpu() -> bool:
    force = (os.environ.get("AI_VIDEO_COSYVOICE_DEVICE") or "").strip().lower()
    if force in {"cpu"}:
        return False
    if force in {"cuda", "gpu"}:
        return True
    if os.environ.get("AI_VIDEO_COSYVOICE_FORCE_CPU") == "1":
        return False
    free = _gpu_free_mb()
    if free is None:
        return False
    try:
        # 默认要 10GB 空闲才上 GPU：MiniMax-H3 运行时通常占 40GB+，剩 5~8GB 时
        # 硬挤进去会和 H3 抢显存；此时宁可走 CPU 慢一点，也不冒 OOM 的险。
        need = int(os.environ.get("AI_VIDEO_COSYVOICE_GPU_MIN_MB") or 10000)
    except Exception:
        need = 10000
    return free >= need


def ref_for_voice(voice: str | None) -> tuple[str, Path, Path]:
    """声线 ID → (实际参考音色, wav 路径, 文本路径)。缺参考音色时退回默认女声。"""
    voices = _voices_dir()
    wanted = str(voice or _DEFAULT_REF_VOICE)
    candidates = [wanted, _DEFAULT_REF_VOICE]
    for cand in candidates:
        wav = voices / f"{cand}.wav"
        txt = voices / f"{cand}.txt"
        if wav.is_file() and txt.is_file():
            return cand, wav, txt
    # 没有预置参考音色：返回路径占位，让调用方给出明确错误
    wav = voices / f"{_DEFAULT_REF_VOICE}.wav"
    txt = voices / f"{_DEFAULT_REF_VOICE}.txt"
    raise RuntimeError(f"缺少参考音色：{wav} / {txt}（请先运行 scripts/prepare_cosyvoice_refs.py）")


def _run_worker(
    *,
    text: str,
    out_wav: Path,
    prompt_wav: Path,
    prompt_text: str,
    instruct: str,
    speed: float,
    use_gpu: bool,
    timeout: float,
) -> dict:
    model = _model_dir()
    py = _python()
    root = _root()
    meta_path = out_wav.with_suffix(".worker.json")
    req = {
        "text": text,
        "out": str(out_wav),
        "prompt_wav": str(prompt_wav),
        "prompt_text": prompt_text,
        "instruct": instruct,
        "mode": "instruct2" if instruct else "zero_shot",
        "speed": float(speed),
        "fp16": bool(use_gpu and os.environ.get("AI_VIDEO_COSYVOICE_FP16", "1") != "0"),
    }
    env = os.environ.copy()
    py_path = [str(root), str(root / "third_party" / "Matcha-TTS")]
    if env.get("PYTHONPATH"):
        py_path.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(py_path)
    env["PYTHONUNBUFFERED"] = "1"
    if use_gpu:
        # 不覆盖用户显式指定的可见卡
        env.setdefault("CUDA_VISIBLE_DEVICES", "0")
    else:
        env["CUDA_VISIBLE_DEVICES"] = ""
    cmd = [str(py), str(_WORKER), "--model-dir", str(model), "--meta-out", str(meta_path)]
    try:
        proc = subprocess.run(
            cmd,
            input=json.dumps(req, ensure_ascii=False),
            text=True,
            capture_output=True,
            timeout=timeout,
            cwd=str(root),
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"CosyVoice2 合成超时（{timeout:.0f}s）") from exc
    if proc.returncode != 0:
        tail = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()[-900:]
        raise RuntimeError(f"CosyVoice2 worker 退出码 {proc.returncode}: {tail}")
    if not out_wav.is_file() or out_wav.stat().st_size <= 44:
        raise RuntimeError("CosyVoice2 worker 未产出音频文件")
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        meta = {"ok": True}
    try:
        meta_path.unlink()
    except Exception:
        pass
    return meta


def _to_32k(src: Path, dst: Path) -> bool:
    ffmpeg = _find_ffmpeg()
    if not ffmpeg or not src.is_file():
        return False
    cmd = [ffmpeg, "-y", "-v", "error", "-i", str(src), "-ar", str(_TTS_SAMPLE_RATE), "-ac", "1", str(dst)]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=120)
    except Exception:
        return False
    return dst.is_file() and dst.stat().st_size > 44


def _pad_or_trim(path: Path, seconds: float) -> float:
    ffmpeg = _find_ffmpeg()
    if not ffmpeg or seconds <= 0 or not path.exists():
        return 0.0
    tmp = path.with_suffix(".pad.wav")
    sec = max(0.5, float(seconds))
    cmd = [
        ffmpeg, "-y", "-v", "error", "-i", str(path),
        "-af", f"apad=whole_dur={sec:.3f},atrim=0:{sec:.3f}",
        "-ar", str(_TTS_SAMPLE_RATE), "-ac", "1", str(tmp),
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=60)
        if tmp.is_file() and tmp.stat().st_size > 44:
            tmp.replace(path)
            return sec
    except Exception:
        pass
    return 0.0


def synthesize_cosyvoice(
    path: Path,
    *,
    text: str = "",
    seconds: float | None = None,
    voice: str | None = None,
    emotion: str = "",
) -> dict:
    """用 CosyVoice2-0.5B 生成 32kHz 单声道 WAV，并写同名 ``.tts.json``。"""
    from app.video.h3_frames import audio_seconds, speech_end_seconds
    from app.video.local_tts import ALT_VOICES, DEFAULT_VOICE
    from app.video.tts_emotion import describe, prosody_for, segment_text

    t_start = time.time()
    path = Path(path)
    if path.suffix.lower() != ".wav":
        path = path.with_suffix(".wav")
    path.parent.mkdir(parents=True, exist_ok=True)

    status = cosyvoice_status()
    if not status.get("available"):
        raise RuntimeError(f"CosyVoice2 不可用：{status}")

    requested = voice or DEFAULT_VOICE
    mapped = ALT_VOICES.get(requested, requested)
    ref_voice, ref_wav, ref_txt = ref_for_voice(mapped)
    prompt_text = ref_txt.read_text(encoding="utf-8").strip()

    prosody = prosody_for(emotion, dialogue=text or "")
    segments = segment_text(text or "", break_ms=int(prosody["break_ms"]))
    emo_key = str(prosody.get("emotion") or "neutral")
    instruct = INSTRUCT_BY_EMOTION.get(emo_key, INSTRUCT_BY_EMOTION["neutral"])

    target = float(seconds) if seconds is not None else 0.0
    base_speed = max(_MIN_SPEED, min(_MAX_SPEED, 1.0 + _rate_pct(str(prosody["rate"])) / 100.0))
    speed = round(base_speed, 3)

    use_gpu = _use_gpu()
    try:
        timeout = float(os.environ.get("AI_VIDEO_COSYVOICE_TIMEOUT") or 900)
    except Exception:
        timeout = 900.0

    attempts = 0
    end_sec = 0.0
    worker_meta: dict = {}
    with tempfile.TemporaryDirectory(prefix="cosyvoice_") as tmpdir:
        tmp = Path(tmpdir)
        raw = tmp / "raw_24k.wav"
        for attempt in range(4):
            attempts = attempt + 1
            if raw.exists():
                raw.unlink()
            worker_meta = _run_worker(
                text=text or "……",
                out_wav=raw,
                prompt_wav=ref_wav,
                prompt_text=prompt_text,
                instruct=instruct,
                speed=speed,
                use_gpu=use_gpu,
                timeout=timeout,
            )
            if not _to_32k(raw, path):
                raise RuntimeError("ffmpeg 无法把 CosyVoice2 输出转为 32kHz wav")
            end_sec = float(speech_end_seconds(path) or audio_seconds(path) or 0.0)
            if target <= 0 or end_sec <= target - 0.04:
                break
            ratio = end_sec / max(0.1, target - 0.04)
            need = min(_MAX_SPEED, round(speed * ratio * 1.015, 3))
            if need <= speed + 0.01:
                break
            speed = need

    overflow = bool(target > 0 and end_sec > target - 0.04)
    got = _pad_or_trim(path, target) if target > 0 else 0.0
    final_sec = got if got else round(float(audio_seconds(path) or end_sec or 0.0), 3)

    prosody_meta = describe(prosody, segments)
    prosody_meta["rate_initial"] = f"{prosody.get('rate')}"
    prosody_meta["rate_final"] = f"{round((speed - 1.0) * 100):+d}%"
    meta: dict = {
        "provider": "cosyvoice2-0.5b",
        "engine": "cosyvoice2",
        "voice": mapped,
        "ref_voice": ref_voice,
        "ref_fallback": bool(voice and mapped != ref_voice),
        "text_len": len(text or ""),
        "path": str(path),
        "format": "wav",
        "sample_rate": _TTS_SAMPLE_RATE,
        "native_sample_rate": int(worker_meta.get("sample_rate") or 24000),
        "emotion": emo_key,
        "instruct": instruct,
        "mode": worker_meta.get("mode"),
        "device": "cuda" if use_gpu else "cpu",
        "fp16": bool(worker_meta.get("fp16")),
        "prosody": prosody_meta,
        "break_mode": "cosyvoice-natural",
        "speed_initial": base_speed,
        "speed_final": speed,
        "fit": {
            "rate_initial": f"{round((base_speed - 1.0) * 100):+d}%",
            "rate_fitted": f"{round((speed - 1.0) * 100):+d}%",
            "attempts": attempts,
            "speech_end": round(end_sec, 3),
            "overflow": overflow,
        },
        "speech_end": round(end_sec, 3),
        "seconds": final_sec,
        "padded_to": got or None,
        "overflow": overflow,
        "worker": {
            "load_sec": worker_meta.get("load_sec"),
            "synth_sec": worker_meta.get("synth_sec"),
            "elapsed_sec": worker_meta.get("elapsed_sec"),
        },
        "elapsed_total_sec": round(time.time() - t_start, 2),
    }
    if meta["padded_to"] is None:
        meta.pop("padded_to")
    path.with_suffix(".tts.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return meta


class CosyVoiceProvider:
    """与 EdgeTTSProvider 同接口；失败时由 local_tts.synthesize_tts 回退 edge-tts。"""

    name = "cosyvoice2-0.5b"

    def synthesize(
        self,
        path: Path,
        *,
        text: str = "",
        seconds: float | None = None,
        voice: str | None = None,
        emotion: str = "",
    ) -> Path:
        from app.video.local_tts import synthesize_tts

        path = Path(path)
        if path.suffix.lower() != ".wav":
            path = path.with_suffix(".wav")
        synthesize_tts(
            path,
            text=text,
            seconds=seconds,
            voice=voice,
            emotion=emotion,
            engine="cosyvoice2",
        )
        return path

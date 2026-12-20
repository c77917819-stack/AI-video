"""CosyVoice2-0.5B 本机推理 provider + Voice Library 预设 + 自动后处理 + 硬质检。

流程：
  1. 声线 ID（全局 Voice Library `vl_*`）解析 3–10s 参考音频 + 参考文本；
     旧 `assets/voices/<edge-voice>.wav` 仍兼容。
  2. 优先 zero-shot 参考克隆；同时用 instruct2 补年龄/性别/性格/方言/情绪（参考音 + 指令）。
  3. 长句按标点/呼吸拆 short beats，段间插入自然停顿（pause_ms）。
  4. 自动声学后处理（app.video.voice_post）：升/降 pitch+共振峰、EQ、压缩、近讲低频、
     气声微颤、同屏干近 / 旁白轻空间、统一 LUFS。
  5. 自动质检（scripts/voice_qc.py）：F0/共振峰/语速/能量/截断/爆音/齿音/声道/响度；
     不达标自动换备用声线重试；仍不合格标 qc_pass=false（strict_qc 时抛错，不入成片）。
  6. 优先走常驻 CosyVoice2 HTTP 服务（127.0.0.1:18123），未启动时回退临时 worker 子进程。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

from app.video.providers import _find_ffmpeg

_TTS_SAMPLE_RATE = 32000
_DEFAULT_ROOT = "/data4/CosyVoice"
_DEFAULT_PYTHON = "/data4/cosyvoice-venv/bin/python"
_DEFAULT_MODEL_DIR = "/data4/Models/CosyVoice2-0.5B"
_REPO_ROOT = Path(__file__).resolve().parents[2]
_WORKER = _REPO_ROOT / "scripts" / "cosyvoice_worker.py"
_QC_SCRIPT = _REPO_ROOT / "scripts" / "voice_qc.py"
_LIBRARY_INDEX = _REPO_ROOT / "assets" / "voice_library" / "index.json"
_VOICES_DIR = _REPO_ROOT / "assets" / "voices"
_DEFAULT_SERVER = "http://127.0.0.1:18123"
_DEFAULT_REF_VOICE = "zh-CN-XiaoxiaoNeural"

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
# 台词略超镜头时长时允许临时提快到 1.6（仍在服务端 0.5–2.0 范围内）；再超则 QC 报 overflow，不硬裁半句
_OVERFLOW_MAX_SPEED = 1.6
_MIN_SPEED = 0.75
# 质检语速过快时允许临时再放慢到 0.62（服务端允许 0.5–2.0）
_MIN_ADAPT_SPEED = 0.62


def _spoken_char_count(text: str) -> int:
    return len(re.sub(r"[\s，。！？、；：,.!?;:\"'“”‘’（）()\[\]【】\-—…]", "", str(text or "")))


def _root() -> Path:
    return Path(os.environ.get("AI_VIDEO_COSYVOICE_ROOT") or _DEFAULT_ROOT)


def _python() -> Path:
    return Path(os.environ.get("AI_VIDEO_COSYVOICE_PYTHON") or _DEFAULT_PYTHON)


def _model_dir() -> Path:
    return Path(os.environ.get("AI_VIDEO_COSYVOICE_MODEL") or _DEFAULT_MODEL_DIR)


def _voices_dir() -> Path:
    return Path(os.environ.get("AI_VIDEO_COSYVOICE_VOICES") or _VOICES_DIR)


def _server_url() -> str:
    return (os.environ.get("AI_VIDEO_COSYVOICE_SERVER") or _DEFAULT_SERVER).rstrip("/")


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
    model = _model_dir()
    missing = [n for n in _required_model_files() if not (model / n).is_file()]
    py = _python()
    root = _root()
    voices = _voices_dir()
    lib_dir = _REPO_ROOT / "assets" / "voice_library"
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
        "voice_library_dir": str(lib_dir),
        "voice_library_count": len(list(lib_dir.glob("*.wav"))) if lib_dir.is_dir() else 0,
        "server": _server_url(),
    }


def cosyvoice_available() -> bool:
    try:
        return bool(cosyvoice_status().get("available"))
    except Exception:
        return False


def server_alive() -> bool:
    try:
        with urllib.request.urlopen(f"{_server_url()}/health", timeout=1.2) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return bool(data.get("ok"))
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
            capture_output=True, text=True, timeout=5,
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
        need = int(os.environ.get("AI_VIDEO_COSYVOICE_GPU_MIN_MB") or 10000)
    except Exception:
        need = 10000
    return free >= need


def _load_library() -> dict:
    if not _LIBRARY_INDEX.is_file():
        return {"prototypes": []}
    try:
        return json.loads(_LIBRARY_INDEX.read_text(encoding="utf-8"))
    except Exception:
        return {"prototypes": []}


def get_prototype(voice_id: str | None) -> dict | None:
    vid = str(voice_id or "").strip()
    if not vid:
        return None
    lib = _load_library()
    for p in lib.get("prototypes") or []:
        if p.get("voice_id") == vid:
            return p
    return None


def _resolve_preset(voice: str | None, style: dict | None, preset: dict | None) -> dict:
    explicit = preset or (style or {}).get("voice_preset") or (style or {}).get("preset")
    if isinstance(explicit, dict) and explicit:
        merged = dict(explicit)
        # 缺字段时用库原型补齐
        proto = get_prototype(merged.get("voice_id") or voice)
        if proto:
            for k, v in proto.items():
                merged.setdefault(k, v)
        return merged
    proto = get_prototype(voice)
    return dict(proto) if proto else {}


def ref_for_voice(voice: str | None, preset: dict | None = None) -> tuple[str, Path, Path]:
    """声线 ID → (实际参考音色, wav 路径, 文本路径)。优先全局 Voice Library。"""
    wanted = str(voice or _DEFAULT_REF_VOICE)
    proto = preset if (isinstance(preset, dict) and preset.get("ref_audio")) else get_prototype(wanted)
    if isinstance(proto, dict) and proto.get("ref_audio"):
        ref = Path(str(proto["ref_audio"]))
        if not ref.is_absolute():
            ref = _REPO_ROOT / ref
        txt = ref.with_suffix(".txt")
        if not txt.is_file() and proto.get("ref_text"):
            txt.parent.mkdir(parents=True, exist_ok=True)
            txt.write_text(str(proto["ref_text"]), encoding="utf-8")
        if ref.is_file() and txt.is_file():
            return wanted, ref, txt
    # 旧 assets/voices 参考音兼容
    voices = _voices_dir()
    for cand in [wanted, _DEFAULT_REF_VOICE]:
        wav = voices / f"{cand}.wav"
        txt = voices / f"{cand}.txt"
        if wav.is_file() and txt.is_file():
            return cand, wav, txt
    # 再兜底：任意 Voice Library 原型
    for p in (_load_library().get("prototypes") or []):
        if p.get("ref_audio"):
            ref = _REPO_ROOT / str(p["ref_audio"])
            txt = ref.with_suffix(".txt")
            if ref.is_file() and txt.is_file():
                return str(p.get("voice_id")), ref, txt
    raise RuntimeError(f"缺少参考音色：{wanted}（请先运行 scripts/build_voice_library.py）")


def _post_json(url: str, payload: dict, *, timeout: float) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8")
    data = json.loads(body or "{}")
    if not data.get("ok"):
        raise RuntimeError(str(data.get("error") or "cosyvoice server error"))
    return data


def _synth_via_server(
    *, text: str, out_wav: Path, prompt_wav: Path, prompt_text: str,
    instruct: str, speed: float, timeout: float,
) -> dict | None:
    base = _server_url()
    if not base or not server_alive():
        return None
    payload = {
        "text": text,
        "out": str(out_wav),
        "prompt_wav": str(prompt_wav),
        "prompt_text": prompt_text,
        "instruct": instruct,
        "mode": "instruct2" if instruct else "zero_shot",
        "speed": float(speed),
    }
    try:
        data = _post_json(f"{base}/synth", payload, timeout=timeout)
    except Exception:
        return None
    if not out_wav.is_file() or out_wav.stat().st_size <= 44:
        return None
    data.setdefault("ok", True)
    data["via"] = "server"
    return data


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
    via = _synth_via_server(
        text=text, out_wav=out_wav, prompt_wav=prompt_wav, prompt_text=prompt_text,
        instruct=instruct, speed=speed, timeout=timeout,
    )
    if via is not None:
        return via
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
    meta["via"] = "worker"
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


def _concat_32k_wavs(parts: list[Path], pauses_ms: list[int], out: Path) -> None:
    """按相同采样率/声道拼接 32k 单声道 s16 wav，并插入静音停顿。"""
    if not parts:
        raise RuntimeError("no audio parts")
    with wave.open(str(parts[0]), "rb") as w0:
        params = w0.getparams()
    dur_total = 0.0
    with wave.open(str(out), "wb") as wo:
        wo.setnchannels(1)
        wo.setsampwidth(2)
        wo.setframerate(_TTS_SAMPLE_RATE)
        for i, p in enumerate(parts):
            with wave.open(str(p), "rb") as wr:
                if wr.getframerate() != _TTS_SAMPLE_RATE or wr.getnchannels() != 1 or wr.getsampwidth() != 2:
                    raise RuntimeError(f"unexpected wav params: {p}")
                n = wr.getnframes()
                wo.writeframes(wr.readframes(n))
                dur_total += n / _TTS_SAMPLE_RATE
            if i < len(pauses_ms) and pauses_ms[i] > 0:
                sil_frames = int(_TTS_SAMPLE_RATE * pauses_ms[i] / 1000.0)
                wo.writeframes(b"\x00\x00" * sil_frames)
                dur_total += sil_frames / _TTS_SAMPLE_RATE
    if dur_total <= 0:
        raise RuntimeError("concat produced empty wav")


def _split_beats(text: str, *, narration: bool = False, max_chars: int | None = None) -> list[str]:
    try:
        from app.video.voice_direction import split_dialogue_beats

        beats = split_dialogue_beats(text, max_chars=int(max_chars or (44 if narration else 36)))
        if beats:
            return beats
    except Exception:
        pass
    return [str(text or "").strip() or "……"]


def _compose_instruct(
    emotion: str,
    emo_key: str,
    preset: dict,
    *,
    intensity: float = 0.5,
    style_instruct: str = "",
) -> str:
    def _strip_speed_clauses(s: str) -> str:
        # CosyVoice2 instruct2 会把「语速偏慢/略快」等文字指令过度放大成 2–3 倍拖长；
        # 语速统一交给 speed 参数控制，文本指令只保留年龄/性别/性格/情绪/音色。
        s = re.sub(r"[，；]?[^，；。]*(?:语速|节奏|语流|停顿|拖长)[^，；。]*", "", str(s or ""))
        s = re.sub(r"[，；]{2,}", "，", s).strip("，；。 ")
        return s

    base = _strip_speed_clauses(str(preset.get("instruct") or ""))
    emo_raw = str(emotion or "").strip()
    style_map = preset.get("emotion_style") if isinstance(preset.get("emotion_style"), dict) else {}
    emo_phrase = ""
    if emo_raw and emo_raw in style_map:
        emo_phrase = str(style_map.get(emo_raw) or "")
    elif emo_key in style_map:
        emo_phrase = str(style_map.get(emo_key) or "")
    elif emo_raw.lower() in INSTRUCT_BY_EMOTION:
        emo_phrase = INSTRUCT_BY_EMOTION[emo_raw.lower()]
    elif emo_raw and emo_raw not in {"neutral", "自然"}:
        key_phrase = INSTRUCT_BY_EMOTION.get(emo_key, INSTRUCT_BY_EMOTION["neutral"])
        emo_phrase = key_phrase.replace("说这句话", f"用{emo_raw}的情绪说")
    if not emo_phrase:
        emo_phrase = str(style_map.get("neutral") or INSTRUCT_BY_EMOTION.get(emo_key, INSTRUCT_BY_EMOTION["neutral"]))
    if intensity >= 0.78:
        emo_phrase = f"{emo_phrase}，情绪更强烈"
    elif intensity <= 0.32:
        emo_phrase = f"{emo_phrase}，语气更轻缓"
    parts = [x for x in (base, _strip_speed_clauses(emo_phrase), _strip_speed_clauses(style_instruct)) if x]
    s = "；".join(parts)
    # instruct2 对超长指令敏感，限制在 120 字以内
    return s[:120]


def _run_qc(path: Path, voice_id: str, text: str, *, timeout: float = 180.0) -> dict:
    py = _python()
    if not py.is_file() or not _QC_SCRIPT.is_file():
        return {"pass": False, "fails": ["qc_unavailable"], "error": "qc script/python missing"}
    with tempfile.NamedTemporaryFile(prefix="voice_qc_", suffix=".json", delete=False) as tf:
        out_json = Path(tf.name)
    cmd = [
        str(py), str(_QC_SCRIPT),
        "--wav", str(path),
        "--voice-id", voice_id,
        "--text", text or "",
        "--library", str(_LIBRARY_INDEX),
        "--out", str(out_json),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if proc.returncode != 0 or not out_json.is_file():
            return {"pass": False, "fails": ["qc_failed_run"], "error": (proc.stderr or proc.stdout)[-500:]}
        data = json.loads(out_json.read_text(encoding="utf-8"))
        qc = data.get("qc") or {}
        ev = data.get("evaluation") or {}
        # 精简存进 tts meta
        slim_qc = {
            "sec": qc.get("sec"),
            "f0_median": (qc.get("f0_hz") or {}).get("median"),
            "f0_p10": (qc.get("f0_hz") or {}).get("p10"),
            "f0_p90": (qc.get("f0_hz") or {}).get("p90"),
            "formant_f1": (qc.get("formants_hz") or {}).get("f1"),
            "formant_f2": (qc.get("formants_hz") or {}).get("f2"),
            "centroid_hz": qc.get("centroid_hz"),
            "rate_cps": qc.get("rate_cps"),
            "rms_db": qc.get("rms_db"),
            "peak_db": qc.get("peak_db"),
            "lufs": qc.get("lufs"),
            "true_peak": qc.get("true_peak"),
            "clip_count": qc.get("clip_count"),
            "sibilance": qc.get("sibilance"),
            "silence_ratio": qc.get("silence_ratio"),
            "channels": qc.get("channels"),
            "sample_rate": qc.get("sample_rate"),
            "tail_rms_db": qc.get("tail_rms_db"),
            "lr_corr": qc.get("lr_corr"),
        }
        return {
            "pass": bool(ev.get("pass")),
            "fails": ev.get("fails") or [],
            "checks": ev.get("checks") or {},
            "metrics": slim_qc,
            "voice_id": ev.get("voice_id") or voice_id,
        }
    except Exception as exc:
        return {"pass": False, "fails": ["qc_exception"], "error": f"{type(exc).__name__}: {exc}"[:300]}
    finally:
        try:
            out_json.unlink(missing_ok=True)
        except Exception:
            pass


def _synthesize_one_pass(
    *,
    text: str,
    out_raw: Path,
    ref_wav: Path,
    prompt_text: str,
    instruct: str,
    speed: float,
    use_gpu: bool,
    timeout: float,
    narration: bool,
    pause_ms: int,
    work_dir: Path,
) -> tuple[dict, int, list[str]]:
    """按 short beats 分句合成 32k 原始音频（未后处理），返回 (worker_meta, beats_count, beats)。"""
    clean_len = len("".join(str(text or "").split()))
    # CosyVoice2 instruct2 对过短片段（<12 字）容易拖长/复读：常规台词整句一次合成，
    # 只有真正长句（旁白 >60 字 / 对白 >48 字）才按标点/呼吸拆成较长的 beats。
    if clean_len <= (60 if narration else 48):
        beats = [str(text or "").strip() or "……"]
    else:
        beats = _split_beats(text, narration=narration, max_chars=44 if narration else 36)
    if len(beats) <= 1:
        raw24 = work_dir / "single_24k.wav"
        meta = _run_worker(
            text=text or "……", out_wav=raw24, prompt_wav=ref_wav, prompt_text=prompt_text,
            instruct=instruct, speed=speed, use_gpu=use_gpu, timeout=timeout,
        )
        if not _to_32k(raw24, out_raw):
            raise RuntimeError("ffmpeg 无法把 CosyVoice2 输出转为 32kHz wav")
        return meta, 1, beats
    parts: list[Path] = []
    metas: list[dict] = []
    pauses: list[int] = []
    for i, beat in enumerate(beats):
        raw24 = work_dir / f"beat_{i}_24k.wav"
        p32 = work_dir / f"beat_{i}_32k.wav"
        m = _run_worker(
            text=beat, out_wav=raw24, prompt_wav=ref_wav, prompt_text=prompt_text,
            instruct=instruct, speed=speed, use_gpu=use_gpu, timeout=timeout,
        )
        if not _to_32k(raw24, p32):
            raise RuntimeError(f"ffmpeg 转换 beat {i} 失败")
        parts.append(p32)
        metas.append(m)
        if i < len(beats) - 1:
            # 句间停顿：角色基础 pause_ms，按情绪/节奏轻微缩放
            pauses.append(int(max(80, min(600, pause_ms * (1.0 if narration else 0.72)))))
    _concat_32k_wavs(parts, pauses, out_raw)
    meta = dict(metas[-1] if metas else {})
    meta["synth_sec"] = round(sum(float(m.get("synth_sec") or 0) for m in metas), 2)
    meta["beats_meta"] = [{"synth_sec": m.get("synth_sec"), "mode": m.get("mode"), "via": m.get("via")} for m in metas]
    return meta, len(beats), beats


def synthesize_cosyvoice(
    path: Path,
    *,
    text: str = "",
    seconds: float | None = None,
    voice: str | None = None,
    emotion: str = "",
    style: dict | None = None,
    preset: dict | None = None,
    strict_qc: bool | None = None,
) -> dict:
    """用 CosyVoice2-0.5B 生成 32kHz 单声道 WAV，自动后处理 + 硬质检，并写同名 ``.tts.json``。"""
    from app.video.h3_frames import audio_seconds, speech_end_seconds
    from app.video.local_tts import ALT_VOICES, DEFAULT_VOICE
    from app.video.tts_emotion import describe, prosody_for
    from app.video.voice_post import postprocess_wav

    t_start = time.time()
    path = Path(path)
    if path.suffix.lower() != ".wav":
        path = path.with_suffix(".wav")
    path.parent.mkdir(parents=True, exist_ok=True)

    status = cosyvoice_status()
    if not status.get("available"):
        raise RuntimeError(f"CosyVoice2 不可用：{status}")

    style = dict(style or {}) if isinstance(style, dict) else {}
    if strict_qc is None:
        strict_qc = os.environ.get("AI_VIDEO_TTS_QC", "1") != "0"

    requested = voice or style.get("voice_id") or DEFAULT_VOICE
    mapped = ALT_VOICES.get(requested, requested)
    voice_entry = _resolve_preset(mapped, style, preset)
    narration = str(style.get("dialogue_mode") or "").strip() in {"offscreen_voiceover", "narration", "voiceover"}
    if voice_entry.get("is_narrator"):
        narration = True

    prosody = prosody_for(emotion, dialogue=text or "")
    emo_key = str(prosody.get("emotion") or "neutral")
    # 传入的英文情绪键本身就在支持列表里时直接采用（detect_emotion 不一定识别英文键）
    _emo_direct = str(emotion or "").strip().lower()
    if _emo_direct in INSTRUCT_BY_EMOTION:
        emo_key = _emo_direct
        prosody = dict(prosody)
        prosody["emotion"] = _emo_direct
    if style.get("emotion_key"):
        emo_key = str(style.get("emotion_key"))
    intensity = float(style.get("intensity") if style.get("intensity") is not None else 0.5)

    style_speed = 1.0
    try:
        style_speed = float(style.get("speed") or 1.0)
    except Exception:
        style_speed = 1.0
    style_speed = max(0.8, min(1.15, style_speed))
    style_instruct = ""
    if style.get("instruct"):
        try:
            from app.video.style_bible import sanitize_for_prompt

            style_instruct = sanitize_for_prompt(str(style.get("instruct") or ""))[:40]
        except Exception:
            style_instruct = str(style.get("instruct") or "")[:40]

    base_rate = float(voice_entry.get("rate") or 1.0)
    emo_rate = _rate_pct(str(prosody.get("rate") or "+0%")) / 100.0
    base_speed = max(_MIN_SPEED, min(_MAX_SPEED, base_rate * (1.0 + emo_rate * 0.6) * style_speed))
    base_speed = round(base_speed, 3)
    pause_ms = int(voice_entry.get("pause_ms") or 240)
    if style.get("pause_ms"):
        try:
            pause_ms = int(style.get("pause_ms"))
        except Exception:
            pass
    target = float(seconds) if seconds is not None else 0.0

    use_gpu = _use_gpu()
    try:
        timeout = float(os.environ.get("AI_VIDEO_COSYVOICE_TIMEOUT") or 900)
    except Exception:
        timeout = 900.0

    # 候选声线：主原型 + 备用（QC 不通过自动换备用）
    # 但备用声线不能是项目里其它角色/旁白已锁定的声线，否则会「音色串角」；被占用的备用直接跳过
    blocked = {str(x) for x in (style.get("blocked_voice_ids") or []) if str(x)}
    candidates: list[tuple[str, dict]] = [(str(mapped), voice_entry)]
    for bid in (voice_entry.get("backup_voice_ids") or []):
        if bid == mapped or str(bid) in blocked:
            continue
        bp = get_prototype(str(bid))
        if bp and bp.get("voice_id"):
            candidates.append((str(bid), dict(bp)))
    requested_engine = str(style.get("engine") or os.environ.get("AI_VIDEO_TTS_ENGINE") or "cosyvoice2")
    engine_fallback = False
    try:
        from app.video.voice_bible import normalize_engine

        if normalize_engine(requested_engine) != "cosyvoice2":
            engine_fallback = True
    except Exception:
        pass

    attempts_total = 0
    last_error = ""
    chosen_result: dict | None = None
    tried_candidates: list[dict] = []

    for ci, (cand_voice, cand_preset) in enumerate(candidates):
        try:
            ref_voice, ref_wav, ref_txt = ref_for_voice(cand_voice, cand_preset)
        except Exception as exc:
            last_error = f"ref_voice: {exc}"
            continue
        prompt_text = ref_txt.read_text(encoding="utf-8").strip()
        instruct = _compose_instruct(
            emotion, emo_key, cand_preset, intensity=intensity, style_instruct=style_instruct
        )
        # CosyVoice2 instruct2 会把 instruct 文本当 prompt_text，与参考音频实际内容不一致时，
        # 中文短句很容易陷入复读/拖长（实测掉进 2–3 倍时长且反复重试）。参考音频有配套文本时
        # 默认走 zero_shot 克隆，音色更贴参考、生成稳定；需要 instruct2 时可用环境变量切回。
        synth_mode = str(os.environ.get("AI_VIDEO_COSYVOICE_SYNTH_MODE") or "zero_shot").strip().lower()
        instruct_full = instruct
        if synth_mode != "instruct" and prompt_text:
            instruct = ""
        speed = base_speed
        attempts = 0
        worker_meta: dict = {}
        beats_n = 1
        beats: list[str] = []
        char_count = _spoken_char_count(text)
        _qt = cand_preset.get("qc_targets") if isinstance(cand_preset.get("qc_targets"), dict) else {}
        _rate_t = _qt.get("rate_cps") or [2.0, 6.5]
        try:
            rate_lo, rate_hi = float(_rate_t[0]), float(_rate_t[1])
        except Exception:
            rate_lo, rate_hi = 2.0, 6.5
        rate_mid = (rate_lo + rate_hi) / 2.0

        def _adapt_speed(cur_speed: float, cur_rate: float) -> float:
            """按实测语速反向修正 speed：偏慢提速、偏快放慢，收敛到目标语速区间中值。"""
            if cur_rate <= 0.01 or char_count <= 0:
                return cur_speed
            lo_cap = _MIN_ADAPT_SPEED if cur_rate > rate_hi else _MIN_SPEED
            raw_s = cur_speed * (rate_mid / cur_rate)
            return round(max(lo_cap, min(_OVERFLOW_MAX_SPEED, raw_s)), 3)

        # 同一候选声线 QC 失败时先自动重试并自适应语速（CosyVoice2 偶发拖慢/重复/抢拍），再换未占用的备用声线
        for qc_try in range(1, 5):
            end_sec = 0.0
            try:
                with tempfile.TemporaryDirectory(prefix="cosyvoice_") as tmpdir:
                    tmp = Path(tmpdir)
                    raw = tmp / "raw.wav"
                    for attempt in range(4):
                        attempts += 1
                        attempts_total += 1
                        try:
                            raw.unlink(missing_ok=True)
                        except Exception:
                            pass
                        worker_meta, beats_n, beats = _synthesize_one_pass(
                            text=text or "……",
                            out_raw=raw,
                            ref_wav=ref_wav,
                            prompt_text=prompt_text,
                            instruct=instruct,
                            speed=speed,
                            use_gpu=use_gpu,
                            timeout=timeout,
                            narration=narration,
                            pause_ms=pause_ms,
                            work_dir=tmp,
                        )
                        end_sec = float(speech_end_seconds(raw) or audio_seconds(raw) or 0.0)
                        adjusted = False
                        if target > 0 and end_sec > target - 0.06:
                            # 装不下：按超出比例提速；仍装不下则不硬裁，交给 QC 显式报 overflow
                            ratio = end_sec / max(0.1, target - 0.12)
                            need = min(_OVERFLOW_MAX_SPEED, round(speed * ratio * 1.02, 3))
                            if need > speed + 0.01 and attempt < 3:
                                speed = need
                                adjusted = True
                        elif char_count > 0 and end_sec > 0.05:
                            # 时长装得下但语速偏离目标：自适应往回拉，避免拖长重复或抢拍
                            cur_rate = char_count / max(0.12, end_sec)
                            if cur_rate < rate_lo * 0.96 and attempt < 3:
                                need = _adapt_speed(speed, cur_rate)
                                if need > speed + 0.02:
                                    speed = need
                                    adjusted = True
                            elif cur_rate > rate_hi * 1.04 and attempt < 3:
                                need = _adapt_speed(speed, cur_rate)
                                if need < speed - 0.02:
                                    speed = need
                                    adjusted = True
                        if not adjusted:
                            break
                    # 语音仍超出镜头时长：禁止 atrim 硬切半句；保留完整语音，由 overflow 质检显式拦截
                    overflow = bool(target > 0 and end_sec > target - 0.02)
                    if target > 0 and not overflow:
                        _pad_or_trim(raw, target)
                    post_info = postprocess_wav(
                        raw,
                        path,
                        preset=cand_preset,
                        target_lufs=float((style.get("mix") or {}).get("dialogue_lufs") or -18.0),
                        sample_rate=_TTS_SAMPLE_RATE,
                        # 同屏对白：干近；旁白/画外音：保留预设轻空间
                        extra_reverb="none" if (str(style.get("dialogue_mode") or "") == "onscreen_dialogue" and not narration) else None,
                    )
                    if target > 0 and not overflow:
                        # 后处理后再核一次时长（loudnorm 可能带来极短尾部变化）
                        got = _pad_or_trim(path, target)
                    else:
                        got = 0.0
                    final_sec = got if got else round(float(audio_seconds(path) or end_sec or 0.0), 3)
                    qc = _run_qc(path, cand_voice, text)
                    if overflow:
                        # 语音超出镜头时长：QC 显式判失败并记录，避免静默剪掉半句台词
                        qc["fails"] = list(qc.get("fails") or []) + ["overflow"]
                        qc["pass"] = False
                        qc["metrics"] = {**(qc.get("metrics") or {}), "speech_end_sec": round(end_sec, 3), "target_sec": round(target, 3)}
                    if not qc.get("pass"):
                        # 语速/超长失败：用实测语速修正 speed，下一次 qc_try 直接朝目标语速收敛
                        fs = set(qc.get("fails") or [])
                        if "rate" in fs or "overflow" in fs:
                            try:
                                cur_rate = float((qc.get("metrics") or {}).get("rate_cps") or 0.0)
                            except Exception:
                                cur_rate = 0.0
                            if overflow:
                                ratio = end_sec / max(0.1, max(0.2, target - 0.12))
                                speed = min(_OVERFLOW_MAX_SPEED, round(max(speed, speed * ratio * 1.02), 3))
                            elif cur_rate > 0 and char_count > 0 and (cur_rate < rate_lo or cur_rate > rate_hi):
                                new_speed = _adapt_speed(speed, cur_rate)
                                if abs(new_speed - speed) > 0.01:
                                    speed = new_speed
                                else:
                                    # 已在速度上下限：下一次重试靠采样运气，轻微反向拉一格
                                    speed = round(
                                        max(_MIN_ADAPT_SPEED, min(_OVERFLOW_MAX_SPEED, speed + (0.06 if cur_rate < rate_lo else -0.06))),
                                        3,
                                    )
                            elif cur_rate > 0:
                                # 语速落在区间内但被判 rate（边界抖动）：下一次保持原速重采样即可
                                pass
                    if qc.get("pass"):
                        chosen_result = {
                            "voice": cand_voice,
                            "preset": cand_preset,
                            "ref_voice": ref_voice,
                            "ref_wav": ref_wav,
                            "prompt_text": prompt_text,
                            "instruct": instruct_full,
                            "synth_mode": "zero_shot" if not instruct else "instruct2",
                            "speed": speed,
                            "base_speed": base_speed,
                            "attempts": attempts,
                            "end_sec": end_sec,
                            "overflow": overflow,
                            "worker_meta": worker_meta,
                            "beats": beats,
                            "post_info": post_info,
                            "qc": qc,
                            "got": got,
                            "final_sec": final_sec,
                        }
                        tried_candidates.append({"voice": cand_voice, "qc_try": qc_try, "qc_pass": True, "fails": []})
                        break
                    tried_candidates.append({
                        "voice": cand_voice,
                        "qc_try": qc_try,
                        "qc_pass": False,
                        "fails": qc.get("fails") or [],
                        "metrics": qc.get("metrics"),
                    })
                    last_error = f"qc_failed({cand_voice}): {','.join(qc.get('fails') or [])}"
            except Exception as exc:
                last_error = f"{cand_voice}: {type(exc).__name__}: {exc}"
                tried_candidates.append({"voice": cand_voice, "qc_try": qc_try, "qc_pass": False, "fails": [last_error[:200]]})
            if chosen_result is not None:
                break
        if chosen_result is not None:
            break

    if chosen_result is None:
        # 所有候选/备用均未过质检
        meta_fail = {
            "provider": "cosyvoice2-0.5b",
            "engine_requested": requested_engine,
            "voice": mapped,
            "requested_voice": requested,
            "qc_pass": False,
            "qc_attempts": tried_candidates,
            "error": last_error or "all_candidates_failed",
            "seconds": target or 0.0,
        }
        try:
            path.with_suffix(".tts.json").write_text(json.dumps(meta_fail, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
        if strict_qc:
            raise RuntimeError(f"voice_qc_failed: {last_error or 'all_candidates_failed'}")
        return meta_fail

    r = chosen_result
    prem = r["preset"]
    prosody_meta = describe(prosody, [])
    prosody_meta["rate_initial"] = f"{prosody.get('rate')}"
    prosody_meta["rate_final"] = f"{round((r['speed'] - 1.0) * 100):+d}%"
    meta: dict = {
        "provider": "cosyvoice2-0.5b",
        "engine": "cosyvoice2",
        "engine_requested": requested_engine,
        "engine_fallback": engine_fallback,
        "voice": r["voice"],
        "requested_voice": requested,
        "voice_name": prem.get("name") or prem.get("name_label") or "",
        "voice_library_id": prem.get("voice_id") or r["voice"],
        "ref_voice": r["ref_voice"],
        "ref_audio": str(r["ref_wav"]),
        "ref_text": r["prompt_text"],
        "ref_fallback": bool(requested and r["voice"] != mapped),
        "backup_used": bool(r["voice"] != mapped),
        "text_len": len(text or ""),
        "path": str(path),
        "format": "wav",
        "sample_rate": _TTS_SAMPLE_RATE,
        "native_sample_rate": int((r["worker_meta"] or {}).get("sample_rate") or 24000),
        "emotion": emo_key,
        "emotion_input": emotion,
        "instruct": r["instruct"],
        "mode": (r["worker_meta"] or {}).get("mode"),
        "via": (r["worker_meta"] or {}).get("via"),
        "device": "cuda" if use_gpu else "cpu",
        "fp16": bool((r["worker_meta"] or {}).get("fp16")),
        "dialogue_mode": "offscreen_voiceover" if narration else str(style.get("dialogue_mode") or "onscreen_dialogue"),
        "preset": {
            "rate": prem.get("rate"),
            "pitch": prem.get("pitch"),
            "formant": prem.get("formant"),
            "pause_ms": prem.get("pause_ms"),
            "breath": prem.get("breath"),
            "eq": prem.get("eq"),
            "compression": prem.get("compression"),
            "reverb": prem.get("reverb"),
            "proximity": prem.get("proximity"),
            "tremor": prem.get("tremor"),
            "instruct": prem.get("instruct"),
            "emotion_style": prem.get("emotion_style"),
            "role_type": prem.get("role_type"),
            "age_range": prem.get("age_range"),
            "gender": prem.get("gender"),
        },
        "postprocess": r["post_info"],
        "beats": r["beats"],
        "beats_count": len(r["beats"]),
        "prosody": prosody_meta,
        "break_mode": "beats+breath",
        "speed_initial": r["base_speed"],
        "speed_final": r["speed"],
        "fit": {
            "rate_initial": f"{round((r['base_speed'] - 1.0) * 100):+d}%",
            "rate_fitted": f"{round((r['speed'] - 1.0) * 100):+d}%",
            "attempts": r["attempts"],
            "speech_end": round(r["end_sec"], 3),
            "overflow": r["overflow"],
        },
        "speech_end": round(r["end_sec"], 3),
        "seconds": r["final_sec"],
        "padded_to": r["got"] or None,
        "overflow": r["overflow"],
        "qc_pass": True,
        "qc": r["qc"],
        "qc_attempts": tried_candidates,
        "worker": {
            "load_sec": (r["worker_meta"] or {}).get("load_sec"),
            "synth_sec": (r["worker_meta"] or {}).get("synth_sec"),
            "elapsed_sec": (r["worker_meta"] or {}).get("elapsed_sec"),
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
        style: dict | None = None,
    ) -> Path:
        from app.video.local_tts import synthesize_tts

        path = Path(path)
        if path.suffix.lower() != ".wav":
            path = path.with_suffix(".wav")
        synthesize_tts(
            path, text=text, seconds=seconds, voice=voice, emotion=emotion,
            engine="cosyvoice2", style=style,
        )
        return path

"""IndexTTS-2.5 本机推理 provider：按场景/情绪驱动起伏，一人一声。

两条硬规则（产品要求）：
  1. **不同场景/情绪要有不同起伏**：把分镜的 emotion / emotion_key 映射成 IndexTTS-2.5 的
     8 维情绪向量（[高兴, 愤怒, 悲伤, 恐惧, 反感, 低落, 惊讶, 自然]）与语速系数
     ``duration_factor``；兴奋上扬加快、温情放缓、无奈低沉、紧张急促……
  2. **一个人一个声音**：音色只来自项目 Voice Bible 锁定的角色参考音（``ref_audio``），
     情绪向量只控制语气起伏、不参与换声；同一角色跨场景保持同一 ``voice_id``。

常驻服务：``scripts/indextts_server.py``（127.0.0.1:18124，模型只加载一次）。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

from app.video.providers import _find_ffmpeg

_TTS_SAMPLE_RATE = 32000
_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_ROOT = "/data4/index-tts"
_DEFAULT_PYTHON = "/data4/cosyvoice-venv/bin/python"
_DEFAULT_MODEL_DIR = "/data4/index-tts/checkpoints"
_DEFAULT_SERVER = "http://127.0.0.1:18124"
_SERVER_SCRIPT = _REPO_ROOT / "scripts" / "indextts_server.py"
_LIBRARY_INDEX = _REPO_ROOT / "assets" / "voice_library" / "index.json"

# 8 维顺序固定：happy, angry, sad, afraid, disgusted, melancholic, surprised, calm
# 权重和 ≈ 1.0（<1 的余量由参考音自身情绪补足）；duration_factor 是语速基准（>1 更慢）。
EMOTION_PROFILES: dict[str, dict] = {
    # 情绪向量要「亮」起来：正面情绪降低 calm 托底、提高 happy/surprised，
    # 让声音的起伏真正出来（此前 calm 权重 0.35~0.52 压得太低沉）。
    "excited": {"vector": [0.45, 0.0, 0.02, 0.0, 0.0, 0.05, 0.16, 0.25], "duration_factor": 1.02},
    "hopeful": {"vector": [0.42, 0.0, 0.02, 0.0, 0.0, 0.08, 0.12, 0.28], "duration_factor": 1.04},
    "happy": {"vector": [0.52, 0.0, 0.02, 0.0, 0.0, 0.06, 0.10, 0.25], "duration_factor": 1.02},
    "laugh": {"vector": [0.62, 0.0, 0.0, 0.0, 0.0, 0.04, 0.16, 0.16], "duration_factor": 0.96},
    "mock": {"vector": [0.48, 0.14, 0.0, 0.0, 0.04, 0.04, 0.12, 0.16], "duration_factor": 0.98},
    "playful": {"vector": [0.56, 0.02, 0.0, 0.0, 0.0, 0.04, 0.13, 0.18], "duration_factor": 1.00},
    "warm": {"vector": [0.36, 0.0, 0.04, 0.0, 0.0, 0.16, 0.02, 0.34], "duration_factor": 1.10},
    "anxious": {"vector": [0.12, 0.0, 0.05, 0.22, 0.0, 0.08, 0.16, 0.30], "duration_factor": 1.00},
    "angry": {"vector": [0.04, 0.55, 0.04, 0.0, 0.08, 0.04, 0.08, 0.14], "duration_factor": 1.00},
    "fear": {"vector": [0.04, 0.05, 0.05, 0.52, 0.0, 0.08, 0.18, 0.08], "duration_factor": 0.98},
    "shocked": {"vector": [0.14, 0.0, 0.03, 0.10, 0.0, 0.04, 0.58, 0.08], "duration_factor": 1.00},
    "grieving": {"vector": [0.0, 0.0, 0.55, 0.0, 0.0, 0.28, 0.0, 0.17], "duration_factor": 1.18},
    "vulnerable": {"vector": [0.06, 0.0, 0.35, 0.12, 0.0, 0.23, 0.0, 0.22], "duration_factor": 1.14},
    "suspicious": {"vector": [0.04, 0.05, 0.05, 0.10, 0.05, 0.08, 0.06, 0.56], "duration_factor": 1.06},
    "worried": {"vector": [0.12, 0.0, 0.12, 0.04, 0.0, 0.13, 0.02, 0.50], "duration_factor": 1.04},
    "exhausted": {"vector": [0.04, 0.0, 0.16, 0.0, 0.0, 0.30, 0.0, 0.42], "duration_factor": 1.18},
    "resigned": {"vector": [0.06, 0.0, 0.10, 0.0, 0.0, 0.42, 0.0, 0.34], "duration_factor": 1.14},
    "determined": {"vector": [0.12, 0.06, 0.0, 0.0, 0.0, 0.04, 0.02, 0.72], "duration_factor": 1.00},
    "composed": {"vector": [0.18, 0.0, 0.03, 0.0, 0.0, 0.08, 0.0, 0.63], "duration_factor": 1.06},
    "neutral": {"vector": [0.15, 0.0, 0.0, 0.0, 0.0, 0.05, 0.0, 0.72], "duration_factor": 1.04},
}

# 高强度情绪可直接借用「别人的情绪参考音」(emo_audio_prompt, 跨说话人情绪迁移)，
# 比纯向量更有真人语气起伏；只迁移韵律，音色仍由角色自己的 ref_audio 决定。
EMOTION_AUDIO_PROMPTS: dict[str, tuple[str, float]] = {
    # 「兴奋」用高能参考（happy_high），「愉快」用 happy_low，拉开情绪层次；
    # 此前 excited/happy 共用 happy_low，4 镜旁白听起来完全一个调。
    "excited": ("happy_high.wav", 0.55),
    "happy": ("happy_low.wav", 0.55),
    "laugh": ("happy_high.wav", 0.65),
    "mock": ("comic_lively.wav", 0.55),
    "playful": ("comic_lively.wav", 0.45),
}

_KEY_ALIASES = {"fearful": "fear", "happy": "happy", "grief": "grieving", "tender": "warm", "anticipation": "hopeful", "tease": "mock", "sarcastic": "mock", "laughing": "laugh"}


def _root() -> Path:
    return Path(os.environ.get("AI_VIDEO_INDEXTTS_ROOT") or _DEFAULT_ROOT)


def _python() -> Path:
    return Path(os.environ.get("AI_VIDEO_INDEXTTS_PYTHON") or _DEFAULT_PYTHON)


def _model_dir() -> Path:
    return Path(os.environ.get("AI_VIDEO_INDEXTTS_MODEL") or _DEFAULT_MODEL_DIR)


def _server_url() -> str:
    return (os.environ.get("AI_VIDEO_INDEXTTS_SERVER") or _DEFAULT_SERVER).rstrip("/")


def indextts_status() -> dict:
    root = _root()
    model = _model_dir()
    required = ("gpt.pth", "codec.pth", "s2mel.pth", "config.yaml")
    missing = [n for n in required if not (model / n).is_file()]
    if not (model / "hf_cache" / "w2v-bert-2.0" / "model.safetensors").is_file():
        missing.append("hf_cache/w2v-bert-2.0/model.safetensors")
    if not (model / "hf_cache" / "bigvgan" / "bigvgan_generator.pt").is_file():
        missing.append("hf_cache/bigvgan/bigvgan_generator.pt")
    py = _python()
    return {
        "available": not missing and py.is_file() and root.is_dir(),
        "model_dir": str(model),
        "missing": missing,
        "python": str(py),
        "root": str(root),
        "server": _server_url(),
        "server_alive": _server_alive(),
    }


def indextts_available() -> bool:
    try:
        return bool(indextts_status().get("available"))
    except Exception:
        return False


def _server_alive() -> bool:
    try:
        with urllib.request.urlopen(f"{_server_url()}/health", timeout=1.2) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return bool(data.get("ok"))
    except Exception:
        return False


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
        raise RuntimeError(str(data.get("error") or "indextts server error"))
    return data


def _synth_via_server(
    *, text: str, out_wav: Path, prompt_wav: Path,
    emo_vector: list[float] | None, duration_factor: float, timeout: float,
    emo_audio_prompt: str = "", emo_alpha: float = 1.0,
) -> dict:
    base = _server_url()
    if not base or not _server_alive():
        raise RuntimeError("IndexTTS server 未启动（scripts/indextts_server.py）")
    payload = {
        "text": text,
        "out": str(out_wav),
        "prompt_wav": str(prompt_wav),
        "emo_vector": emo_vector,
        "duration_factor": float(duration_factor),
    }
    if emo_audio_prompt and emo_vector is None:
        payload["emo_audio_prompt"] = emo_audio_prompt
        payload["emo_alpha"] = float(emo_alpha)
    data = _post_json(f"{base}/synth", payload, timeout=timeout)
    if not out_wav.is_file() or out_wav.stat().st_size <= 44:
        raise RuntimeError("IndexTTS server 未产出音频文件")
    data.setdefault("ok", True)
    data["via"] = "server"
    return data


def _to_32k(src: Path, dst: Path) -> bool:
    ffmpeg = _find_ffmpeg() or shutil.which("ffmpeg")
    if not ffmpeg or not src.is_file():
        return False
    cmd = [ffmpeg, "-y", "-v", "error", "-i", str(src), "-ar", str(_TTS_SAMPLE_RATE), "-ac", "1", str(dst)]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=120)
    except Exception:
        return False
    return dst.is_file() and dst.stat().st_size > 44


def _apply_pitch_shift(src: Path, dst: Path, shift: float, sample_rate: int = _TTS_SAMPLE_RATE) -> bool:
    """对合成结果做小幅音高修正（asetrate+atempo 保时长），把越界的 F0 拉回角色音色区间。"""
    ffmpeg = _find_ffmpeg() or shutil.which("ffmpeg")
    if not ffmpeg or not src.is_file():
        return False
    shift = max(-0.16, min(0.16, float(shift)))
    if abs(shift) < 1e-4:
        shutil.copyfile(src, dst)
        return dst.is_file()
    chain = f"asetrate={sample_rate * (1.0 + shift):.2f},atempo={1.0 / (1.0 + shift):.5f},aresample={sample_rate}"
    cmd = [ffmpeg, "-y", "-v", "error", "-i", str(src), "-af", chain, "-ar", str(sample_rate), "-ac", "1", str(dst)]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=120)
    except Exception:
        return False
    return dst.is_file() and dst.stat().st_size > 44


def _spoken_char_count(text: str) -> int:
    return len(re.sub(r"[\s，。！？、；：,.!?;:\"'“”‘’（）()\[\]【】\-—…]", "", str(text or "")))


def _normalize_key(key: str) -> str:
    k = str(key or "").strip().lower()
    k = _KEY_ALIASES.get(k, k)
    return k if k in EMOTION_PROFILES else ""


def emotion_profile_for(emotion_key: str = "") -> dict:
    k = _normalize_key(emotion_key) or "neutral"
    p = EMOTION_PROFILES[k]
    return {"emotion": k, "vector": list(p["vector"]), "duration_factor": float(p["duration_factor"])}


def _scaled_vector(vector: list[float], intensity: float) -> list[float]:
    try:
        iv = float(intensity)
    except Exception:
        iv = 0.5
    iv = max(0.0, min(1.0, iv))
    # 低强度保留更多参考音自身情绪，高强度把情绪向量吃满；权重和 <= 1
    scale = max(0.58, min(1.0, 0.62 + 0.55 * iv))
    scaled = [round(x * scale, 4) for x in vector]
    total = sum(scaled)
    if total > 1.0:
        scaled = [round(x / total * 0.999, 4) for x in scaled]
    return scaled


def synthesize_indextts(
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
    """用 IndexTTS-2.5 生成 32kHz 单声道 WAV，自动情绪映射 + 后处理 + 硬质检。"""
    from app.video.cosyvoice_tts import _pad_or_trim, _resolve_preset, _run_qc, ref_for_voice
    from app.video.h3_frames import audio_seconds, speech_end_seconds
    from app.video.tts_emotion import describe, prosody_for
    from app.video.voice_post import postprocess_wav

    t_start = time.time()
    path = Path(path)
    if path.suffix.lower() != ".wav":
        path = path.with_suffix(".wav")
    path.parent.mkdir(parents=True, exist_ok=True)
    if strict_qc is None:
        strict_qc = os.environ.get("AI_VIDEO_TTS_QC", "1") != "0"

    style = dict(style or {}) if isinstance(style, dict) else {}
    requested = voice or style.get("voice_id") or ""
    if not requested:
        raise RuntimeError("IndexTTS2 缺少 voice（需项目 Voice Bible 声线）")
    voice_entry = _resolve_preset(requested, style, preset)
    narration = str(style.get("dialogue_mode") or "").strip() in {"offscreen_voiceover", "narration", "voiceover"}
    if voice_entry.get("is_narrator"):
        narration = True

    prosody = prosody_for(emotion, dialogue=text or "", emotion_key=str(style.get("emotion_key") or ""))
    emo_key = str(prosody.get("emotion") or "neutral")
    profile = emotion_profile_for(emo_key)
    emo_rate = 0.0
    try:
        emo_rate = int(str(prosody.get("rate") or "+0%").replace("%", "").replace("+", "")) / 100.0
    except Exception:
        emo_rate = 0.0
    intensity = float(style.get("intensity") if style.get("intensity") is not None else 0.5)
    emo_vector: list[float] | None = _scaled_vector(profile["vector"], intensity)
    emo_audio = str(style.get("emo_audio_prompt") or "").strip()
    try:
        emo_alpha = float(style.get("emo_alpha") or 0.65)
    except Exception:
        emo_alpha = 0.65
    explicit_no_audio = ("emo_audio_prompt" in style) and not emo_audio
    if not emo_audio and not explicit_no_audio:
        prompt_spec = EMOTION_AUDIO_PROMPTS.get(emo_key)
        if prompt_spec:
            cand = Path(__file__).resolve().parents[2] / "assets" / "emotion_refs" / prompt_spec[0]
            if cand.is_file() and os.environ.get("AI_VIDEO_EMO_AUDIO", "1") != "0":
                emo_audio = str(cand)
                emo_alpha = float(prompt_spec[1])
    if emo_audio and Path(emo_audio).is_file():
        emo_vector = None
    else:
        emo_audio = ""
    cur_alpha = emo_alpha

    style_speed = 1.0
    try:
        style_speed = float(style.get("speed") or 1.0)
    except Exception:
        style_speed = 1.0
    style_speed = max(0.8, min(1.2, style_speed))

    # duration_factor：情绪基准(>1 更慢) × 情绪语速方向(+10% 更快) ÷ 风格语速
    base_factor = float(profile["duration_factor"]) * (1.0 - emo_rate * 0.9) / style_speed
    base_factor = round(max(0.78, min(1.26, base_factor)), 4)
    factor = base_factor

    target = float(seconds) if seconds is not None else 0.0
    try:
        timeout = float(os.environ.get("AI_VIDEO_INDEXTTS_TIMEOUT") or 600)
    except Exception:
        timeout = 600.0

    ref_voice, ref_wav, _ref_txt = ref_for_voice(requested, voice_entry)
    prompt_text = ""
    _txt = ref_wav.with_suffix(".txt")
    if _txt.is_file():
        try:
            prompt_text = _txt.read_text(encoding="utf-8").strip()
        except Exception:
            prompt_text = ""

    char_count = _spoken_char_count(text)
    chosen: dict | None = None
    tried: list[dict] = []
    last_error = ""

    _qt = voice_entry.get("qc_targets") if isinstance(voice_entry.get("qc_targets"), dict) else {}
    _rate_t = _qt.get("rate_cps") or [2.0, 6.5]
    try:
        rate_lo, rate_hi = float(_rate_t[0]), float(_rate_t[1])
    except Exception:
        rate_lo, rate_hi = 2.0, 6.5
    _f0_t = _qt.get("f0_hz") or [0, 0]
    try:
        f0_lo, f0_hi = float(_f0_t[0]), float(_f0_t[1])
    except Exception:
        f0_lo, f0_hi = 0.0, 0.0
    pitch_shift = 0.0
    cur_vector = list(emo_vector) if emo_vector is not None else None

    for qc_try in range(1, 6):
        end_sec = 0.0
        overflow = False
        worker_meta: dict = {}
        try:
            with tempfile.TemporaryDirectory(prefix="indextts_") as tmpdir:
                tmp = Path(tmpdir)
                raw22 = tmp / "raw22.wav"
                raw32 = tmp / "raw32.wav"
                for attempt in range(1, 4):
                    raw22.unlink(missing_ok=True)
                    worker_meta = _synth_via_server(
                        text=text or "……",
                        out_wav=raw22,
                        prompt_wav=ref_wav,
                        emo_vector=cur_vector,
                        duration_factor=factor,
                        timeout=timeout,
                        emo_audio_prompt=emo_audio,
                        emo_alpha=cur_alpha,
                    )
                    if not _to_32k(raw22, raw32):
                        raise RuntimeError("ffmpeg 无法把 IndexTTS 输出转为 32kHz wav")
                    end_sec = float(speech_end_seconds(raw32) or audio_seconds(raw32) or 0.0)
                    adjusted = False
                    if char_count > 0 and end_sec > 0.05:
                        cps = char_count / max(0.12, end_sec)
                        if target > 0 and end_sec > target - 0.08 and attempt < 3:
                            ratio = end_sec / max(0.2, target - 0.14)
                            need = round(max(0.68, factor / max(1.02, ratio * 1.03)), 4)
                            if need < factor - 0.005:
                                factor = need
                                adjusted = True
                        elif cps > rate_hi and attempt < 2:
                            need = round(min(1.30, factor * (cps / rate_hi) * 1.04), 4)
                            if need > factor + 0.005:
                                factor = need
                                adjusted = True
                        elif cps < rate_lo and attempt < 2 and target > 0 and end_sec < target * 0.72:
                            need = round(max(0.72, factor * (cps / ((rate_lo + rate_hi) / 2.0))), 4)
                            if need < factor - 0.005:
                                factor = need
                                adjusted = True
                    if not adjusted:
                        break
                overflow = bool(target > 0 and end_sec > target - 0.04)
                raw_src = raw32
                if abs(pitch_shift) > 0.004:
                    raw_adj = tmp / "raw_adj.wav"
                    if _apply_pitch_shift(raw32, raw_adj, pitch_shift):
                        raw_src = raw_adj
                post_info = postprocess_wav(
                    raw_src,
                    path,
                    preset=voice_entry,
                    target_lufs=float((style.get("mix") or {}).get("dialogue_lufs") or -18.0),
                    sample_rate=_TTS_SAMPLE_RATE,
                    extra_reverb="none" if (str(style.get("dialogue_mode") or "") == "onscreen_dialogue" and not narration) else None,
                )
                got = 0.0
                if target > 0 and not overflow:
                    got = _pad_or_trim(path, target)
                final_sec = got if got else round(float(audio_seconds(path) or end_sec or 0.0), 3)
                # 旁白拟人化 DSP（去 AI 味：轻吸气 + 胸腔暖度 + 软饱和 + 早期反射）；
                # 仅旁白启用，同屏对白仍走角色原始预设，避免改变角色声线。
                if narration and os.environ.get("AI_VIDEO_NARRATION_HUMANIZE", "1") != "0":
                    try:
                        from app.video.voice_post import humanize_narration_wav

                        _era = "child" if str(requested or "").startswith("vl_child") else "adult"
                        _hz = humanize_narration_wav(path, path, era=_era)
                        post_info = {**(post_info or {}), "humanization": _hz}
                    except Exception as _hz_exc:
                        post_info = {**(post_info or {}), "humanization": {"applied": False, "error": str(_hz_exc)[:200]}}
                qc = _run_qc(path, ref_voice, text)
                if overflow:
                    qc["fails"] = list(qc.get("fails") or []) + ["overflow"]
                    qc["pass"] = False
                    qc["metrics"] = {
                        **(qc.get("metrics") or {}),
                        "speech_end_sec": round(end_sec, 3),
                        "target_sec": round(target, 3),
                    }
                if qc.get("pass"):
                    chosen = {
                        "ref_voice": ref_voice,
                        "ref_wav": ref_wav,
                        "prompt_text": prompt_text,
                        "factor": factor,
                        "base_factor": base_factor,
                        "end_sec": end_sec,
                        "overflow": overflow,
                        "worker_meta": worker_meta,
                        "post_info": post_info,
                        "qc": qc,
                        "got": got,
                        "final_sec": final_sec,
                        "qc_try": qc_try,
                        "pitch_shift": pitch_shift,
                        "vector_used": list(cur_vector) if cur_vector is not None else None,
                        "emo_alpha_used": cur_alpha,
                    }
                    tried.append({"voice": ref_voice, "qc_try": qc_try, "qc_pass": True, "fails": []})
                    break
                tried.append({
                    "voice": ref_voice, "qc_try": qc_try, "qc_pass": False,
                    "fails": qc.get("fails") or [], "metrics": qc.get("metrics"),
                    "duration_factor": factor, "pitch_shift": pitch_shift,
                })
                last_error = f"qc_failed({ref_voice}): {','.join(qc.get('fails') or [])}"
                # 语速类失败：下一轮按实测语速收紧/放宽
                fs = set(qc.get("fails") or [])
                if overflow or "rate" in fs:
                    try:
                        cur_cps = float((qc.get("metrics") or {}).get("rate_cps") or 0.0)
                    except Exception:
                        cur_cps = 0.0
                    if overflow:
                        ratio = end_sec / max(0.2, max(0.25, target - 0.16))
                        factor = round(max(0.68, factor / max(1.03, ratio * 1.04)), 4)
                    elif cur_cps > rate_hi and cur_cps > 0:
                        factor = round(min(1.30, factor * (cur_cps / rate_hi) * 1.04), 4)
                    elif cur_cps > 0 and cur_cps < rate_lo:
                        factor = round(max(0.72, factor * max(0.9, cur_cps / rate_lo)), 4)
                if "f0" in fs and f0_lo > 0 and f0_hi > f0_lo:
                    try:
                        cur_f0 = float((qc.get("metrics") or {}).get("f0_median") or 0.0)
                    except Exception:
                        cur_f0 = 0.0
                    if cur_f0 > 0:
                        if cur_f0 > f0_hi:
                            aim = f0_hi * 0.93
                        elif cur_f0 < f0_lo:
                            aim = f0_lo * 1.07
                        else:
                            aim = cur_f0
                        delta = max(-0.10, min(0.10, aim / cur_f0 - 1.0))
                        pitch_shift = round(max(-0.24, min(0.16, pitch_shift + delta)), 4)
                        if cur_f0 > f0_hi * 1.06:
                            # 低音区角色（如村里大叔 75–145Hz）对 happy/surprised 很敏感：
                            # 同步降低情绪激活度，让音色回到本人声线附近，而不是硬改声。
                            if cur_vector is not None:
                                cur_vector = [round(x * 0.82, 4) for x in cur_vector]
                            elif emo_audio:
                                cur_alpha = round(max(0.35, cur_alpha * 0.8), 3)
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {str(exc)[:400]}"
            tried.append({"voice": ref_voice, "qc_try": qc_try, "qc_pass": False, "fails": [last_error[:200]]})
            break
        if chosen is not None:
            break

    if chosen is None:
        meta_fail = {
            "provider": "indextts2-2.5",
            "engine": "indextts2",
            "engine_requested": "indextts2",
            "voice": requested,
            "requested_voice": requested,
            "ref_voice": ref_voice,
            "qc_pass": False,
            "qc_attempts": tried,
            "error": last_error or "all_candidates_failed",
            "emotion": emo_key,
            "emotion_input": emotion,
            "emo_vector": emo_vector,
            "duration_factor": factor,
            "seconds": target or 0.0,
        }
        try:
            path.with_suffix(".tts.json").write_text(json.dumps(meta_fail, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
        if strict_qc:
            raise RuntimeError(f"voice_qc_failed: {last_error or 'all_candidates_failed'}")
        return meta_fail

    r = chosen
    prem = voice_entry
    prosody_meta = describe(prosody, [])
    prosody_meta["rate_initial"] = str(prosody.get("rate"))
    prosody_meta["rate_final"] = f"{round((1.0 / max(0.1, r['factor']) - 1.0) * 100):+d}%"
    meta: dict = {
        "provider": "indextts2-2.5",
        "engine": "indextts2",
        "engine_requested": "indextts2",
        "engine_fallback": False,
        "voice": requested,
        "requested_voice": requested,
        "voice_name": prem.get("name_label") or prem.get("name") or "",
        "voice_library_id": prem.get("voice_id") or requested,
        "ref_voice": r["ref_voice"],
        "ref_audio": str(r["ref_wav"]),
        "ref_text": r["prompt_text"],
        "ref_fallback": bool(r["ref_voice"] != requested),
        "backup_used": False,
        "text_len": len(text or ""),
        "path": str(path),
        "format": "wav",
        "sample_rate": _TTS_SAMPLE_RATE,
        "native_sample_rate": int((r["worker_meta"] or {}).get("sample_rate") or 22050),
        "emotion": emo_key,
        "emotion_input": emotion,
        "emotion_vector": emo_vector,
        "emotion_vector_used": r.get("vector_used") if r.get("vector_used") is not None else emo_vector,
        "emo_audio_prompt": emo_audio or None,
        "emo_alpha_used": r.get("emo_alpha_used", cur_alpha) if emo_audio else None,
        "duration_factor": r["factor"],
        "duration_factor_base": r["base_factor"],
        "pitch_shift": r.get("pitch_shift", 0.0),
        "mode": "indextts2_emotion_vector",
        "via": (r["worker_meta"] or {}).get("via"),
        "device": "cuda",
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
        "beats": [str(text or "").strip()],
        "beats_count": 1,
        "prosody": prosody_meta,
        "break_mode": "single",
        "speed_initial": round(1.0 / max(0.1, r["base_factor"]), 3),
        "speed_final": round(1.0 / max(0.1, r["factor"]), 3),
        "fit": {
            "rate_initial": f"{round((1.0 / max(0.1, r['base_factor']) - 1.0) * 100):+d}%",
            "rate_fitted": f"{round((1.0 / max(0.1, r['factor']) - 1.0) * 100):+d}%",
            "attempts": r["qc_try"],
            "speech_end": round(r["end_sec"], 3),
            "overflow": r["overflow"],
        },
        "speech_end": round(r["end_sec"], 3),
        "seconds": r["final_sec"],
        "padded_to": r["got"] or None,
        "overflow": r["overflow"],
        "qc_pass": True,
        "qc": r["qc"],
        "qc_attempts": tried,
        "worker": {
            "load_sec": (r["worker_meta"] or {}).get("load_sec"),
            "synth_sec": (r["worker_meta"] or {}).get("synth_sec"),
            "elapsed_sec": (r["worker_meta"] or {}).get("elapsed_sec"),
        },
        "elapsed_total_sec": round(time.time() - t_start, 2),
    }
    if meta["padded_to"] is None:
        meta.pop("padded_to")
    path.with_suffix(".tts.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta

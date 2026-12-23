"""Real TTS via edge-tts (Chinese voices). Falls back to silent wav if offline.

情感参数（rate / pitch / volume + 段间停顿）由 ``app/video/tts_emotion.py`` 按
分镜的 ``emotion`` 字段生成；这里只负责把参数喂给 edge-tts、把分段音频拼回一条
WAV，并在语音超长时自动加速装进合法帧数（``_fit_rate``）。

---- 远期：换 CosyVoice2-0.5B ----

edge-tts 只能调「语速/音调/音量」三个标量，没有真正的情绪合成，也不能克隆音色。
计划在智星云部署 CosyVoice2-0.5B，走 HTTP 接口替换本模块。替换时要保持的契约：

  * 入口仍是 ``synthesize_edge_tts(path, *, text, seconds, voice, emotion)`` 的形状
    （新增 provider 实现同一签名即可，pipeline 不用改）；
  * ``emotion`` 字段的取值不变——它是切片 Agent 的输出，换引擎不该改上游约定；
  * 返回的 meta 至少要回填 ``provider`` / ``voice`` / ``seconds``，
    并把 ``prosody`` 换成引擎实际用的参数（CosyVoice 下是 emotion label + 参考音频 ID）；
  * ``_fit_rate`` 的职责要保留：CosyVoice 的慢速情绪更容易超长，超时必须能重合成。

音色克隆则需要额外准备 ``assets/characters/<name>/voice_ref.wav``（3~10s 干净人声），
按 character 名字映射到 CosyVoice 的 speaker 名，``voice_for_shot`` 这一层不用动。
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path

from app.video.providers import _find_ffmpeg, write_silent_wav

DEFAULT_VOICE = "zh-CN-XiaoxiaoNeural"

# edge-tts 的声线不是「全部可用」：服务端会对部分 zh-CN 声线返回
# ConnectionClosedBeforeAudio（close code 1007），此时一点音频都不给。
# 这是稳定复现的服务端状态，不是网络抖动，重试同一个声线永远失败。
#
# 2026-12-13 实测（逐条 stream 验证，取到音频字节数才算可用）。
# 下面就是 edge-tts 当前 zh-CN 的**全部**语音，逐条验证均可出声：
#   女  Xiaoxiao / Xiaoyi / liaoning-Xiaobei / shaanxi-Xiaoni
#   男  Yunxi / Yunjian / Yunxia / Yunyang
#
# 历史脚本里出现过的 Xiaohan / Xiaochen / Xiaorui / Xiaomeng / Xiaomo /
# Yunhao / Yunye / Yunfeng 已从服务端目录移除，调用必然失败——不要再用。
USABLE_VOICES: tuple[str, ...] = (
    "zh-CN-XiaoxiaoNeural",
    "zh-CN-XiaoyiNeural",
    "zh-CN-liaoning-XiaobeiNeural",
    "zh-CN-shaanxi-XiaoniNeural",
    "zh-CN-YunxiNeural",
    "zh-CN-YunjianNeural",
    "zh-CN-YunxiaNeural",
    "zh-CN-YunyangNeural",
)

# 换声线重试的优先级：先用普通话音色，最后才退到方言/旁白音色
FALLBACK_VOICES: tuple[str, ...] = (
    "zh-CN-YunxiNeural",
    "zh-CN-XiaoxiaoNeural",
    "zh-CN-YunjianNeural",
    "zh-CN-XiaoyiNeural",
    "zh-CN-YunxiaNeural",
    "zh-CN-liaoning-XiaobeiNeural",
    "zh-CN-shaanxi-XiaoniNeural",
    "zh-CN-YunyangNeural",
)


def is_usable_voice(voice: str | None) -> bool:
    """声线是否在白名单内（不探测网络，纯静态判断）。"""
    return bool(voice) and str(voice) in USABLE_VOICES


def fallback_chain(voice: str | None) -> list[str]:
    """给一个首选声线，返回「首选 + 备用」的去重序列。"""
    chain: list[str] = []
    for v in (voice, *FALLBACK_VOICES):
        if v and v not in chain:
            chain.append(v)
    return chain

# MiniMax-H3 音频 VAE 原生 32kHz（comfy/ldm/minimax/audio_vae.py: sample_rate = 32000）。
# TTS 直接按这个采样率输出：ref2va 会用它驱动口型，采样率对齐能少一次重采样。
_TTS_SAMPLE_RATE = 32000
ALT_VOICES = {
    "female": "zh-CN-XiaoxiaoNeural",
    "male": "zh-CN-YunxiNeural",
    "narrator": "zh-CN-YunyangNeural",
}


def _run_edge_tts(
    text: str,
    out_mp3: Path,
    *,
    voice: str,
    rate: str = "+0%",
    pitch: str = "+0Hz",
    volume: str = "+0%",
) -> None:
    async def _go() -> None:
        import edge_tts

        # rate/pitch/volume 是 edge-tts 唯一开放的韵律旋钮：情绪差异全靠这三个值，
        # 不给就用默认的「新闻播报腔」（见 tts_emotion.py 里的实测取值理由）。
        communicate = edge_tts.Communicate(
            text=text or "……",
            voice=voice,
            rate=rate,
            pitch=pitch,
            volume=volume,
        )
        await communicate.save(str(out_mp3))

    asyncio.run(_go())


def _mp3_pcm(mp3: Path) -> bytes:
    """mp3 → 32kHz 单声道 s16le 裸 PCM。失败返回空。"""
    ffmpeg = _find_ffmpeg()
    if not ffmpeg or not mp3.is_file():
        return b""
    try:
        proc = subprocess.run(
            [ffmpeg, "-v", "error", "-i", str(mp3), "-ar", str(_TTS_SAMPLE_RATE),
             "-ac", "1", "-f", "s16le", "-"],
            capture_output=True,
            timeout=120,
        )
    except Exception:
        return b""
    return proc.stdout if proc.returncode == 0 else b""


def _write_wav(path: Path, pcm: bytes) -> bool:
    import wave

    try:
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(_TTS_SAMPLE_RATE)
            w.writeframes(pcm)
    except Exception:
        return False
    return path.is_file() and path.stat().st_size > 44


def _edge_tts_with_breaks(
    path: Path,
    *,
    text: str,
    voice: str,
    rate: str,
    pitch: str,
    volume: str,
    segments: list[dict],
    mp3_stem: Path,
) -> bool:
    """按段合成、段间插入静音（等价 SSML `<break time='xxxms'/>`），拼成一个 wav。

    为什么不直接塞 SSML：edge-tts 会把整段文本 `escape()` 进它自己的 SSML 模板，
    手写的 `<break/>` 会被转义成正文念出来。分段合成 + 拼接静音绕开了这个限制，
    而且每段可以用同一组韵律参数，不会出现前后音色不一致。
    """
    pcm = bytearray()
    silence_unit = b"\x00\x00" * max(1, _TTS_SAMPLE_RATE // 100)  # 10ms
    for i, seg in enumerate(segments):
        piece = str(seg.get("text") or "").strip()
        if not piece:
            continue
        mp3 = mp3_stem.with_name(f"{mp3_stem.stem}_p{i}.mp3")
        try:
            _run_edge_tts(piece, mp3, voice=voice, rate=rate, pitch=pitch, volume=volume)
        except Exception:
            # 任何一段失败：整条走单段合成，宁可没有停顿也不要缺字
            return False
        data = _mp3_pcm(mp3)
        if not data:
            return False
        pcm += data
        brk = int(seg.get("break_ms") or 0)
        if brk > 0:
            pcm += silence_unit * (brk // 10)
    return _write_wav(path, bytes(pcm)) if pcm else False


def _mp3_to_wav(mp3: Path, wav: Path) -> bool:
    ffmpeg = _find_ffmpeg()
    if not ffmpeg:
        return False
    # 32000 Hz 对齐 MiniMax-H3 音频 VAE 的原生采样率（comfy/ldm/minimax/audio_vae.py
    # 里 self.sample_rate = 32000）。以前这里固定 22050，ComfyUI 会在
    # _encode_ref_audio 里再重采样一次；虽然不会报错，但多一次重采样对驱动口型的
    # 高频细节没有好处，直接按模型要的采样率先输出更稳。
    cmd = [ffmpeg, "-y", "-i", str(mp3), "-ar", str(_TTS_SAMPLE_RATE), "-ac", "1", str(wav)]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=60)
        return wav.exists() and wav.stat().st_size > 44
    except Exception:
        return False


def _rate_pct(rate: str) -> int:
    """'+8%' → 8；解析失败按 0。"""
    try:
        return int(str(rate).strip().replace("%", "").replace("+", ""))
    except Exception:
        return 0


def _fmt_rate(pct: int) -> str:
    return f"{pct:+d}%"


# 情绪把语速压慢之后，台词可能长过镜头；最多自动加速到这么多，
# 再多就会听出「赶台词」的味道，那时应该让上层拆镜头而不是硬压时间。
_MAX_FIT_RATE = 30


def _fit_rate(
    path: Path,
    *,
    target: float,
    text: str,
    voice: str,
    base_rate: int,
    pitch: str,
    volume: str,
    segments: list[dict],
    mp3_stem: Path,
) -> tuple[int, dict]:
    """测量语音结尾，超时就提高语速重录，直到装得下（或到上限）。

    为什么必须做：情绪参数会把语速压到 -15%（疲惫/悲伤），一句 6 秒的台词可能
    念成 7.5 秒，随后被 `_pad_or_trim_wav` 从**尾部**裁掉——观众听到的是半句话
    戛然而止。宁可稍微快一点，也不能丢字。
    """
    from app.video.h3_frames import speech_end_seconds

    rate = base_rate
    info: dict = {"rate_initial": _fmt_rate(base_rate)}
    for attempt in range(3):
        end = float(speech_end_seconds(path) or 0.0)
        if target <= 0 or end <= target - 0.04:
            info["speech_end"] = round(end, 3) if end else None
            return rate, info
        ratio = end / max(0.1, target - 0.04)
        need = rate + max(3, int(round((ratio - 1.0) * 100)))
        if need > _MAX_FIT_RATE:
            need = _MAX_FIT_RATE
        if need == rate:
            break
        rate = need
        info["rate_fit_attempts"] = attempt + 1
        joined = False
        if len(segments) > 1:
            joined = _edge_tts_with_breaks(
                path, text=text, voice=voice, rate=_fmt_rate(rate),
                pitch=pitch, volume=volume, segments=segments, mp3_stem=mp3_stem,
            )
        if not joined:
            mp3 = mp3_stem
            _run_edge_tts(text or "……", mp3, voice=voice, rate=_fmt_rate(rate), pitch=pitch, volume=volume)
            if not _mp3_to_wav(mp3, path):
                break
    info["rate_fitted"] = _fmt_rate(rate)
    info["speech_end"] = round(float(speech_end_seconds(path) or 0.0), 3)
    if info["speech_end"] and target > 0 and info["speech_end"] > target - 0.04:
        # 到上限仍装不下：如实上报，让上层决定是拆镜头还是接受裁尾
        info["overflow"] = True
    return rate, info


def _pad_or_trim_wav(path: Path, seconds: float) -> float:
    """Force WAV duration ≈ seconds (apad/atrim). Returns final duration."""
    ffmpeg = _find_ffmpeg()
    if not ffmpeg or seconds <= 0 or not path.exists():
        return 0.0
    tmp = path.with_suffix(".pad.wav")
    sec = max(0.5, float(seconds))
    cmd = [
        ffmpeg,
        "-y",
        "-i",
        str(path),
        "-af",
        f"apad=whole_dur={sec},atrim=0:{sec}",
        "-ar",
        str(_TTS_SAMPLE_RATE),
        "-ac",
        "1",
        str(tmp),
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=60)
        if tmp.exists() and tmp.stat().st_size > 44:
            tmp.replace(path)
            return sec
    except Exception:
        pass
    return 0.0


def synthesize_edge_tts(
    path: Path,
    *,
    text: str = "",
    seconds: float | None = None,
    voice: str | None = None,
    emotion: str = "",
) -> dict:
    """Write WAV to path. Returns meta dict.

    ``emotion`` 决定 rate/pitch/volume 与停顿长度（见 tts_emotion.py）。
    不传就退回中性韵律——仍然比默认播报腔自然，但不会有情绪起伏。
    """
    from app.video.tts_emotion import describe, prosody_for, segment_text

    path = Path(path)
    if path.suffix.lower() != ".wav":
        path = path.with_suffix(".wav")
    path.parent.mkdir(parents=True, exist_ok=True)
    voice_key = voice or DEFAULT_VOICE
    voice = ALT_VOICES.get(voice_key, voice_key)
    meta: dict = {"provider": "edge-tts", "voice": voice, "text_len": len(text or ""), "path": str(path)}
    target = float(seconds) if seconds is not None else 0.0

    prosody = prosody_for(emotion, dialogue=text or "")
    segments = segment_text(text or "", break_ms=int(prosody["break_ms"]))
    meta["prosody"] = describe(prosody, segments)

    # 逐个声线尝试：失效声线会稳定抛 ConnectionClosedBeforeAudio，换下一个。
    # 只要有一条成功就立刻返回，绝不因为首选声线失效而让整句变成静音。
    errors: list[str] = []
    tried: list[str] = []
    for candidate in fallback_chain(voice):
        tried.append(candidate)
        try:
            mp3 = path.with_suffix(".mp3")
            joined = False
            if len(segments) > 1:
                # 分段 + 段间静音，等价 SSML 的 <break time='xxxms'/>
                joined = _edge_tts_with_breaks(
                    path,
                    text=text or "",
                    voice=candidate,
                    rate=str(prosody["rate"]),
                    pitch=str(prosody["pitch"]),
                    volume=str(prosody["volume"]),
                    segments=segments,
                    mp3_stem=mp3,
                )
                meta["break_mode"] = "segmented" if joined else "single"
            if not joined:
                # 单段回退：整句一次合成（停顿靠标点，但没有缺字风险）
                _run_edge_tts(
                    text or "……",
                    mp3,
                    voice=candidate,
                    rate=str(prosody["rate"]),
                    pitch=str(prosody["pitch"]),
                    volume=str(prosody["volume"]),
                )
                if not _mp3_to_wav(mp3, path):
                    raise RuntimeError("ffmpeg 无法将 edge-tts mp3 转为 wav")
            meta["voice"] = candidate
            if candidate != voice:
                meta["voice_fallback_from"] = voice
            meta["voice_tried"] = tried
            meta["format"] = "wav"
            meta["mp3"] = str(mp3)
            if target > 0:
                # 先按语音结尾核一次「装不装得下」，超时就加速重录，再裁/补。
                # 顺序反了（先裁再测）就会把半句话剪掉，而且测不出来。
                rate_pct, fit_info = _fit_rate(
                    path,
                    target=target,
                    text=text or "",
                    voice=candidate,
                    base_rate=_rate_pct(str(prosody["rate"])),
                    pitch=str(prosody["pitch"]),
                    volume=str(prosody["volume"]),
                    segments=segments,
                    mp3_stem=mp3,
                )
                meta["prosody"]["rate_final"] = _fmt_rate(rate_pct)
                meta["fit"] = fit_info
                got = _pad_or_trim_wav(path, target)
                if got:
                    meta["seconds"] = got
                    meta["padded_to"] = got
            path.with_suffix(".tts.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            return meta
        except Exception as exc:
            errors.append(f"{candidate}: {type(exc).__name__}")

    # 全部声线都失败才退到静音，并把试过哪些声线写进 meta，便于定位。
    meta["provider"] = "edge-tts-fallback-silent"
    meta["error"] = "; ".join(errors[-3:])
    meta["voice_tried"] = tried
    sec = target if target > 0 else max(1.5, min(12.0, 0.08 * max(1, len(text or ""))))
    write_silent_wav(path, seconds=sec)
    meta["seconds"] = sec
    path.with_suffix(".tts.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


class EdgeTTSProvider:
    name = "edge-tts"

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
        path = Path(path)
        if path.suffix.lower() != ".wav":
            path = path.with_suffix(".wav")
        synthesize_edge_tts(path, text=text, seconds=seconds, voice=voice, emotion=emotion)
        return path


def synthesize_tts(
    path: Path,
    *,
    text: str = "",
    seconds: float | None = None,
    voice: str | None = None,
    emotion: str = "",
    engine: str | None = None,
    style: dict | None = None,
) -> dict:
    """统一 TTS 入口：默认优先 CosyVoice2-0.5B，不可用或失败时回退 edge-tts。

    engine：
      * ``"cosyvoice"`` / ``"cosyvoice2"``：强制本地 CosyVoice2（仍带 edge 兜底）；
      * ``"edge"`` / ``"edge-tts"``：强制 edge-tts；
      * 空 / ``"auto"``：看环境变量 ``AI_VIDEO_TTS_ENGINE``，未设则 CosyVoice2 可用就用它。
    回退时会在 .tts.json 留下 ``fallback_from`` / ``cosyvoice_error``，不静默吞错。
    """
    path = Path(path)
    if path.suffix.lower() != ".wav":
        path = path.with_suffix(".wav")
    path.parent.mkdir(parents=True, exist_ok=True)

    style = dict(style or {}) if isinstance(style, dict) else {}
    chosen = (engine or style.get("engine") or os.environ.get("AI_VIDEO_TTS_ENGINE") or "").strip().lower()
    requested_engine = chosen or "auto"
    engine_fallback = False
    if chosen in {"indextts", "indextts2"}:
        requested_engine = "indextts2"
        itts_ok = False
        try:
            from app.video.indextts_tts import indextts_available

            itts_ok = bool(indextts_available())
        except Exception:
            itts_ok = False
        if itts_ok:
            try:
                from app.video.indextts_tts import synthesize_indextts

                return synthesize_indextts(
                    path, text=text, seconds=seconds, voice=voice, emotion=emotion, style=style
                )
            except Exception as exc:
                if "voice_qc_failed" in str(exc) or "qc_failed" in str(exc):
                    raise
                engine_fallback = True
                chosen = "cosyvoice2"
                style = {**style, "engine": "cosyvoice2"}
        else:
            engine_fallback = True
            chosen = "cosyvoice2"
            style = {**style, "engine": "cosyvoice2"}
    elif chosen in {"gpt_sovits", "gptsovits", "f5_tts", "f5tts", "f5", "chattts"}:
        # 项目级开关：其他引擎当前未安装 → 记录后在 CosyVoice2 上安全回退
        requested_engine = chosen
        chosen = "cosyvoice2"
        engine_fallback = True
        style = {**style, "engine": "cosyvoice2"}
    if chosen in {"edge", "edge-tts"}:
        return synthesize_edge_tts(path, text=text, seconds=seconds, voice=voice, emotion=emotion)

    cosy_ok = False
    cosy_error = ""
    try:
        from app.video.cosyvoice_tts import cosyvoice_available

        cosy_ok = cosyvoice_available()
    except Exception as exc:
        cosy_error = f"{type(exc).__name__}: {exc}"

    if chosen in {"", "auto"}:
        chosen = "cosyvoice2" if cosy_ok else "edge-tts"

    if chosen in {"cosyvoice", "cosyvoice2", "cosyvoice2-0.5b"} and cosy_ok:
        try:
            from app.video.cosyvoice_tts import synthesize_cosyvoice

            meta_c = synthesize_cosyvoice(
                path, text=text, seconds=seconds, voice=voice, emotion=emotion, style=style
            )
            if requested_engine not in {"", "auto", "cosyvoice", "cosyvoice2", "cosyvoice2-0.5b"}:
                meta_c["engine_requested"] = requested_engine
                meta_c["engine_fallback"] = engine_fallback
                try:
                    path.with_suffix(".tts.json").write_text(
                        json.dumps(meta_c, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
                except Exception:
                    pass
            return meta_c
        except Exception as exc:
            cosy_error = f"{type(exc).__name__}: {str(exc)[:400]}"
            # 硬质检不通过绝不允许静默退回 edge-tts 冒充合格配音
            if "voice_qc_failed" in str(exc) or "qc_failed" in str(exc):
                raise

    # edge-tts 兜底：Voice Library 声线 ID 映射到相近 edge 声线，并尽量套用声学预设保持年龄感
    edge_voice = voice
    post_preset = style.get("voice_preset") or style.get("preset")
    try:
        if voice and not is_usable_voice(voice):
            from app.video.cosyvoice_tts import get_prototype

            proto = get_prototype(voice) if str(voice).startswith("vl_") else None
            if proto:
                post_preset = post_preset or proto
                role, gender = proto.get("role_type"), proto.get("gender")
                if role == "child":
                    edge_voice = "zh-CN-YunxiaNeural" if gender == "male" else "zh-CN-XiaoyiNeural"
                elif role == "elder":
                    edge_voice = "zh-CN-YunyangNeural" if gender == "male" else "zh-CN-XiaoxiaoNeural"
                elif gender == "female":
                    edge_voice = "zh-CN-XiaoxiaoNeural"
                else:
                    edge_voice = "zh-CN-YunjianNeural"
            else:
                edge_voice = DEFAULT_VOICE
    except Exception:
        edge_voice = DEFAULT_VOICE if (voice and not is_usable_voice(voice)) else voice
    meta = synthesize_edge_tts(path, text=text, seconds=seconds, voice=edge_voice, emotion=emotion)
    if isinstance(post_preset, dict) and post_preset and path.is_file():
        try:
            from app.video.voice_post import postprocess_wav

            tmp_post = path.with_suffix(".edgepost.wav")
            postprocess_wav(path, tmp_post, preset=post_preset, target_lufs=-18.0)
            tmp_post.replace(path)
            meta["postprocess_fallback"] = "voice_post_on_edge"
        except Exception:
            pass
    if chosen in {"cosyvoice", "cosyvoice2", "cosyvoice2-0.5b"}:
        meta["fallback_from"] = "cosyvoice2-0.5b"
        meta["cosyvoice_error"] = cosy_error or "cosyvoice unavailable"
    if requested_engine not in {"", "auto", "edge", "edge-tts"}:
        meta["engine_requested"] = requested_engine
        meta["engine_fallback"] = True
        try:
            path.with_suffix(".tts.json").write_text(
                json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception:
            pass
    return meta

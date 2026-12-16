"""H3 帧数规划：只允许 VAE 能整除的帧数，避免「静默补齐」把成片撑崩。

坑是怎么踩出来的
----------------
H3 的视频 VAE 要求帧数满足 ``num_frames % clip_length == tokens_chunk_size``，
即 ``% 17 == 5``（clip_length=17、tokens_chunk_size=5）。合法值只有：

    107(4.46s)  124(5.17s)  141(5.88s)  158(6.58s)

**注意 107 帧是陷阱**：H3 的 ``before_encoder`` 还有一道硬门槛——``num_frames``
必须落在 **120–360** 之间（5.0–15.0s），否则直接
``ValueError: ... must be between 120 and 360``。短台词按 speech_end 选 107
会在去噪阶段整条失败，所以可用候选只有 124 与 141。

而配音 6 秒天然对应 144 帧。diffusers 不会报错，它用 ``align_num_frames``
把 144 **静默补到 158**，超出这个模型稳定出片的长片段范围——实测 158 帧那次
整片一帧人脸都没有，而 124 / 141 帧都正常。

更隐蔽的是：补齐发生在管线内部，日志里只看到 ``num_frames=144`` 的入参，
实际跑的是 158，排查时很容易怀疑到提示词、LoRA、量化上去。

所以这里把「选帧数」变成一个显式的、可审计的决定：
  1. 按配音的**有效语音结尾**（不是文件时长，TTS 尾部常带 0.3–0.5s 静音）算需要多少帧；
  2. 在合法值里挑「够用且最小」的那个，宁可短一点也不要长到超出稳定范围；
  3. 配音按选定帧数对齐（补静音或裁掉尾部静音），保证钉扎的音频行数与目标行数一致。

语音比 5.88 秒还长时，这里**不**偷偷选 158，而是返回 ``overflow=True``：
一条 6 秒镜头装不下这么长的台词，应该由上层拆句，而不是硬塞。
"""

from __future__ import annotations

import subprocess
from array import array
from pathlib import Path

FPS = 24
FRAMES_PER_CHUNK = 17
LATENTS_PER_CHUNK = 5

# H3 的 before_encoder 有一道硬门槛：num_frames 必须落在 120–360 之间
# （5.0–15.0s @24fps），否则直接 ValueError。107 帧虽然满足 17n+5，但会被拒。
MIN_VALID_FRAMES = 120
# 这个模型在 158 帧（6.58s）上不稳定（实测整片无人脸），只用到 141。
# 需要更长的镜头请拆成两条，而不是把 num_frames 往上顶。
LEGAL_FRAMES = (124, 141)
SAFE_MAX_FRAMES = LEGAL_FRAMES[-1]


def is_legal(num_frames: int) -> bool:
    return int(num_frames) % FRAMES_PER_CHUNK == LATENTS_PER_CHUNK


def legal_below(num_frames: int) -> int:
    """不超过 ``num_frames`` 的最大合法帧数。"""
    n = int(num_frames)
    while n >= LATENTS_PER_CHUNK:
        if is_legal(n):
            return n
        n -= 1
    return LATENTS_PER_CHUNK


def legal_above(num_frames: int) -> int:
    """不小于 ``num_frames`` 的最小合法帧数。"""
    n = max(LATENTS_PER_CHUNK, int(num_frames))
    while True:
        if is_legal(n):
            return n
        n += 1


def speech_end_seconds(
    audio: str | Path,
    *,
    threshold_rms: float = 0.012,
    sample_rate: int = 16000,
    hop_sec: float = 0.02,
) -> float | None:
    """最后一个「有声」采样点的时刻。失败返回 None，由调用方退回文件时长。

    TTS 输出普遍在台词后带一段静音；按文件时长算帧数会白送模型一两秒无声画面，
    而模型在有声区域的表演质量明显更好。
    """
    try:
        proc = subprocess.run(
            [
                "ffmpeg", "-v", "error", "-i", str(audio), "-vn",
                "-ac", "1", "-ar", str(sample_rate), "-f", "f32le", "-",
            ],
            capture_output=True,
            timeout=60,
        )
    except Exception:
        return None
    if proc.returncode != 0 or not proc.stdout:
        return None
    raw = proc.stdout
    samples = array("f")
    samples.frombytes(raw[: len(raw) // 4 * 4])
    if not samples:
        return None
    hop = max(1, int(sample_rate * hop_sec))
    last = 0
    total = len(samples)
    i = 0
    while i + hop <= total:
        window = samples[i: i + hop]
        energy = 0.0
        for v in window:
            energy += v * v
        if (energy / hop) ** 0.5 > threshold_rms:
            last = i + hop
        i += hop
    return round(last / sample_rate, 3) if last else 0.0


def is_silent(audio: str | Path, *, threshold_rms: float = 0.004) -> bool:
    """配音是否整段没声音（edge-tts 失败时的静音占位）。

    2026-12-12 那次 edge-tts 服务端对 `zh-CN-YunhaoNeural` 返回 1007，管线把
    19 条镜头全写成了 -91dB 的静音 wav，而后面的审片只看「文件存在 + 有时长」，
    于是静音一路通过，直到出片才发现「演员在对着空气说话」。
    """
    end = speech_end_seconds(audio, threshold_rms=threshold_rms)
    return end is not None and end <= 0.0


def audio_seconds(audio: str | Path) -> float:
    """用 ffprobe 取音频时长，失败返回 0。"""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(audio)],
            capture_output=True, text=True, timeout=30,
        ).stdout.strip()
        return float(out or 0)
    except Exception:
        return 0.0


def plan_frames(
    audio_seconds: float,
    *,
    speech_end: float | None = None,
    fps: int = FPS,
) -> dict:
    """按配音规划 num_frames。

    Args:
        audio_seconds: 配音文件时长（秒），用作 speech_end 缺失时的上界。
        speech_end: 有效语音结尾（秒）。给了它就以它为准。

    Returns:
        dict: ``num_frames``、``seconds``、``need_frames``（按语音算的理论帧数）、
        ``overflow``（一条镜头装不下）、``trim_audio``（是否要裁掉尾部静音）、
        ``pad_audio``（是否需要补静音）。``frames_requested`` 是没对齐前的值。
    """
    dur = max(0.0, float(audio_seconds or 0.0))
    end = float(speech_end) if speech_end is not None else dur
    end = max(0.0, min(end, dur if dur > 0 else end))
    need = int(round(end * fps)) if end > 0 else 0

    chosen = next((n for n in LEGAL_FRAMES if n >= need), None)
    overflow = chosen is None
    if overflow:
        chosen = SAFE_MAX_FRAMES
    chosen_sec = chosen / fps

    return {
        "num_frames": chosen,
        "seconds": round(chosen_sec, 3),
        "need_frames": need,
        "overflow": overflow,
        "trim_audio": dur > chosen_sec + 0.02,
        "pad_audio": dur < chosen_sec - 0.02,
        "frames_requested": int(round(dur * fps)),
        "audio_seconds": round(dur, 3),
        "speech_end": round(end, 3),
    }


def fit_audio(src: str | Path, dst: str | Path, seconds: float) -> bool:
    """把配音裁/补到正好 ``seconds`` 秒，使钉扎的音频行数与目标行数严格一致。

    补用 apad（静音），裁用 atrim——都只动尾部，不会让口型与开头错位。
    """
    dur = max(0.0, float(seconds))
    if dur <= 0:
        return False
    cmd = [
        "ffmpeg", "-y", "-v", "error", "-i", str(src),
        "-af", f"atrim=0:{dur:.3f},apad=whole_dur={dur:.3f},asetpts=N/SR/TB",
        "-t", f"{dur:.3f}", "-ar", "32000", "-ac", "2", str(dst),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=120)
    except Exception:
        return False
    return proc.returncode == 0 and Path(dst).is_file() and Path(dst).stat().st_size > 0

"""线上 Qwen3-TTS（百炼 qwen3-tts-flash）配音模块。

2026-12-26 需求：主角（童年陈默）声音必须**始终一致**，只能变情绪和语速，
不能换发音人/换音色/变调。

约定：
  - 音色锚点：voice = "Pip"（固定不改；全部镜头共用同一个发音人）。
  - 统一底座指令 BASE_INSTRUCT 每句原样保留，只在末尾追加情绪指令。
  - 后期处理链固定：高通 90Hz + 切 300Hz 闷感 + 提亮 3.2kHz + 轻压缩 + 限幅；
    仅 atempo（不变调变速）随语速变化。pitch / formant 永远为 0。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
KEY_FILE = Path.home() / ".config" / "ai-video" / "aliyun.env"

API_URL = "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
MODEL = "qwen3-tts-flash"

# 主角固定音色（童年陈默）——全剧统一，绝不逐镜更换
PROTAGONIST_VOICE = "Pip"

# 固定底座指令：每句原样传入，保证音色/发声方式一致
BASE_INSTRUCT = (
    "用十岁农村男孩放开嗓子说话的自然口吻，声音敞亮自然、中气足，带阳光淘气的笑意，"
    "像清早在院子里跟伙伴说话；绝不压着嗓子、不气声、不叹气、不喉音，"
    "不要播音腔，不要刻意装嫩或拖腔"
)

# 情绪只影响语气，不影响音色；对应的语速倍率只走 ffmpeg atempo（不变调）
EMOTION_STYLE: dict[str, dict[str, Any]] = {
    "调皮": {"instruct": "这一句语气调皮得意，带点坏笑和炫耀劲儿", "speed": 1.02},
    "心虚": {"instruct": "这一句语气心虚发飘，像差点被抓包的小声辩解，但仍不压嗓", "speed": 0.96},
    "兴奋": {"instruct": "这一句语气兴奋激动，语速偏快、有冲劲", "speed": 1.12},
    "热血": {"instruct": "这一句语气热血较劲，像在操场上大喊", "speed": 1.08},
    "惊讶": {"instruct": "这一句语气惊讶上扬，像突然看见大鱼一样惊呼", "speed": 1.03},
    "满足": {"instruct": "这一句语气满足开心，慢一点、像边吃边感叹", "speed": 0.95},
    "警惕": {"instruct": "这一句语气警觉谨慎，像猫着腰提醒伙伴", "speed": 0.98},
    "慌张": {"instruct": "这一句语气慌张着急，语速偏快", "speed": 1.10},
    "neutral": {"instruct": "这一句用平时自然说话的语气", "speed": 1.0},
}

# 固定后期链（只有 atempo 可变，其余完全一致；不加回声，避免发闷）
FIXED_EQ = (
    "highpass=f=90,"
    "equalizer=f=300:t=q:w=1.2:g=-1.2,"
    "equalizer=f=3200:t=q:w=1.0:g=1.5,"
    "acompressor=threshold=-18dB:ratio=2.0:attack=6:release=100:makeup=1.5,"
    "alimiter=limit=0.92"
)


def resolve_api_key() -> str:
    for name in ("DASHSCOPE_API_KEY", "ALIYUN_DASHSCOPE_API_KEY"):
        v = str(os.environ.get(name) or "").strip()
        if v:
            return v
    try:
        if KEY_FILE.is_file():
            for line in KEY_FILE.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                m = re.match(r"^(?:export\s+)?(DASHSCOPE_API_KEY|ALIYUN_DASHSCOPE_API_KEY)\s*=\s*(.+)$", line)
                if m:
                    val = m.group(2).strip().strip("'\"")
                    if val:
                        return val
    except Exception:
        pass
    return ""


def compose_instruction(emotion: str = "neutral", extra: str = "") -> str:
    """底座指令原样保留 + 情绪指令；不使用任何改变音色/喉位的描述。"""
    st = EMOTION_STYLE.get(emotion) or EMOTION_STYLE["neutral"]
    ins = BASE_INSTRUCT + "。" + str(st["instruct"])
    if extra:
        ins += "；" + str(extra)
    return ins


def _post_process(raw_path: Path, out_path: Path, speed: float) -> None:
    sp = max(0.85, min(1.25, float(speed or 1.0)))
    af = FIXED_EQ + f",atempo={sp:.4f}"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(raw_path), "-af", af, "-ar", "48000", str(out_path)],
        check=True,
    )


def synthesize_qwen_tts(
    text: str,
    out_path: str | Path,
    *,
    voice: str = PROTAGONIST_VOICE,
    emotion: str = "neutral",
    speed: float | None = None,
    instructions: str | None = None,
    timeout: float = 90.0,
) -> dict[str, Any]:
    """调用线上 qwen3-tts-flash 合成并做统一后期；返回元信息。"""
    key = resolve_api_key()
    if not key:
        raise RuntimeError("未配置 DASHSCOPE_API_KEY")
    st = EMOTION_STYLE.get(emotion) or EMOTION_STYLE["neutral"]
    sp = float(speed if speed is not None else st["speed"])
    ins = instructions if instructions is not None else compose_instruction(emotion)
    payload = {
        "model": MODEL,
        "input": {"text": str(text), "voice": voice},
        "parameters": {
            "language_type": "Chinese",
            "instructions": ins,
            "optimize_instructions": False,
        },
    }
    req = urllib.request.Request(
        API_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Qwen3-TTS HTTP {exc.code}: {exc.read().decode('utf-8', 'ignore')[:240]}") from exc
    url = ((data.get("output") or {}).get("audio") or {}).get("url")
    if not url:
        raise RuntimeError(f"Qwen3-TTS 返回无音频: {str(data)[:240]}")
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    raw = out.with_name(out.stem + ".raw.wav")
    try:
        with urllib.request.urlopen(url, timeout=timeout) as rr:
            raw.write_bytes(rr.read())
        _post_process(raw, out, sp)
    finally:
        try:
            raw.unlink(missing_ok=True)
        except Exception:
            pass
    return {
        "engine": MODEL,
        "voice": voice,
        "emotion": emotion,
        "speed": sp,
        "instructions": ins,
        "out": str(out),
        "elapsed": round(time.time() - t0, 2),
        "usage": data.get("usage") or {},
    }


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description="线上 Qwen3-TTS（固定音色 Pip，仅变情绪/语速）")
    ap.add_argument("--text", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--voice", default=PROTAGONIST_VOICE)
    ap.add_argument("--emotion", default="neutral")
    ap.add_argument("--speed", type=float, default=None)
    ap.add_argument("--instructions", default=None)
    args = ap.parse_args()
    meta = synthesize_qwen_tts(
        args.text, args.out, voice=args.voice, emotion=args.emotion,
        speed=args.speed, instructions=args.instructions,
    )
    print(json.dumps(meta, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

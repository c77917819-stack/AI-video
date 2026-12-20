#!/usr/bin/env python3
"""预生成短剧通用 BGM / 环境床（无版权，纯程序合成，供自动混音 ducking 使用）。

在 /data4/cosyvoice-venv/bin/python 下运行：
    /data4/cosyvoice-venv/bin/python scripts/build_audio_beds.py
产物：
    assets/bgm/nostalgic_rural.wav        怀旧乡村吉他分解和弦 + 柔和铺底
    assets/ambient/<kind>.wav             院落/村巷/河边/教室/工厂/办公室/出租屋 环境床
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
BGM_DIR = ROOT / "assets" / "bgm"
AMB_DIR = ROOT / "assets" / "ambient"
SR = 44100


def _env_adsr(n: int, a: float, d: float, s: float, r: float, sr: int = SR) -> np.ndarray:
    a_n, d_n, r_n = int(a * sr), int(d * sr), int(r * sr)
    s_n = max(0, n - a_n - d_n - r_n)
    env = np.concatenate([
        np.linspace(0, 1, max(1, a_n)),
        np.linspace(1, s, max(1, d_n)),
        np.full(s_n, s),
        np.linspace(s, 0, max(1, r_n)),
    ])
    if len(env) < n:
        env = np.pad(env, (0, n - len(env)))
    return env[:n]


def _pluck(freq: float, dur: float, sr: int = SR, brightness: float = 0.5, seed: int = 0) -> np.ndarray:
    """Karplus-Strong 拨弦，带轻微音色变化。"""
    rng = np.random.default_rng(seed)
    n = int(dur * sr)
    period = max(2, int(round(sr / freq)))
    buf = rng.uniform(-1, 1, period)
    # 低通启动噪声让音头柔和
    buf = np.convolve(buf, [0.25 * brightness + 0.1, 0.5, 0.25 * brightness + 0.1], mode="same")
    out = np.zeros(n)
    damp = 0.996 - 0.002 * (1.0 - brightness)
    idx = 0
    last = 0.0
    for i in range(n):
        cur = buf[idx]
        out[i] = cur
        last = damp * 0.5 * (cur + last)
        buf[idx] = last
        idx = (idx + 1) % period
    out *= _env_adsr(n, 0.004, 0.08, 0.72, min(0.4, dur * 0.35), sr)
    # 轻微高次谐波/箱体共振
    out += 0.06 * np.sin(2 * np.pi * freq * 2 * np.arange(n) / sr) * np.exp(-np.arange(n) / (0.12 * sr))
    return out * 0.6


def _note_hz(name: str) -> float:
    names = {"C": 0, "C#": 1, "D": 2, "D#": 3, "E": 4, "F": 5, "F#": 6, "G": 7, "G#": 8, "A": 9, "A#": 10, "B": 11}
    n, octv = name[:-1], int(name[-1])
    midi = 12 * (octv + 1) + names[n]
    return 440.0 * 2 ** ((midi - 69) / 12)


def build_nostalgic_bgm(out: Path, *, dur: float = 64.0, sr: int = SR) -> None:
    """G 大调怀旧分解和弦：G - Em - C - D（约 72 BPM），叠加极轻 pad。"""
    rng = np.random.default_rng(7)
    n = int(dur * sr)
    left = np.zeros(n)
    right = np.zeros(n)
    beat = 60.0 / 72.0
    chords = [
        ("G2", ["G3", "B3", "D4", "G4", "D4", "B3"]),
        ("E2", ["E3", "G3", "B3", "E4", "B3", "G3"]),
        ("C2", ["C3", "E3", "G3", "C4", "G3", "E3"]),
        ("D2", ["D3", "F#3", "A3", "D4", "A3", "F#3"]),
    ]
    t = 0.0
    ci = 0
    step = 0
    while t < dur - 0.5:
        bass, arp = chords[ci % len(chords)]
        seq = [bass] + arp
        note = seq[step % len(seq)]
        if step % 6 == 0:
            # 低音根音，稍微长一点
            dur_n = beat * 2.2
            amp = 0.42
            bright = 0.35
        else:
            dur_n = beat * 1.15
            amp = 0.28 if step % 3 else 0.34
            bright = 0.52
        sig = _pluck(_note_hz(note), dur_n, sr, brightness=bright, seed=int(t * 1000) + step) * amp
        # 轻微左右声像摆动
        pan = 0.5 + (0.12 if step % 2 else -0.12) + rng.uniform(-0.03, 0.03)
        i0 = int(t * sr)
        n_add = min(len(sig), n - i0)
        if n_add > 0:
            left[i0:i0 + n_add] += sig[:n_add] * math.sqrt(1 - pan)
            right[i0:i0 + n_add] += sig[:n_add] * math.sqrt(pan)
        # 每个和弦末尾加一个柔和长音铺底
        if step % 6 == 5:
            root = _note_hz(bass.replace("2", "3"))
            pl = int(beat * 4.5 * sr)
            tt = np.arange(pl) / sr
            pad = 0.05 * (np.sin(2 * np.pi * root * tt) + 0.5 * np.sin(2 * np.pi * root * 1.5 * tt))
            pad *= _env_adsr(pl, 0.7, 0.4, 0.75, 1.2, sr)
            i1 = int(t * sr)
            m = min(pl, n - i1)
            if m > 0:
                left[i1:i1 + m] += pad[:m]
                right[i1:i1 + m] += pad[:m]
        t += beat
        step += 1
        if step % 6 == 0:
            ci += 1
    # 简单混响（多抽头延迟）+ 轻低通柔化
    def reverb(x: np.ndarray) -> np.ndarray:
        y = x.copy()
        for delay, gain in ((0.031, 0.22), (0.057, 0.16), (0.089, 0.11), (0.131, 0.08)):
            d = int(delay * sr)
            y[d:] += x[:-d] * gain
        return y
    left, right = reverb(left), reverb(right)
    # 低通（一阶）
    for arr in (left, right):
        arr[1:] = arr[1:] * 0.72 + arr[:-1] * 0.28
    stereo = np.stack([left, right], axis=1)
    # 首尾淡入淡出
    fade = int(1.2 * sr)
    stereo[:fade] *= np.linspace(0, 1, fade)[:, None]
    stereo[-fade:] *= np.linspace(1, 0, fade)[:, None]
    peak = float(np.max(np.abs(stereo)) + 1e-9)
    stereo = stereo / peak * 0.55
    out.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out), stereo.astype(np.float32), sr, subtype="PCM_16")
    # 写 .meta.json 方便检查时长
    import json

    out.with_suffix(".meta.json").write_text(json.dumps({"kind": "nostalgic_rural", "sec": round(len(stereo) / sr, 2), "sr": sr}, ensure_ascii=False, indent=2), encoding="utf-8")


def _pink(n: int, rng: np.random.Generator) -> np.ndarray:
    white = rng.standard_normal(n)
    # 一阶低通近似粉红噪声
    out = np.zeros(n)
    acc = 0.0
    for i in range(n):
        acc = 0.985 * acc + 0.05 * white[i]
        out[i] = acc
    return out


def _onepole_lp(x: np.ndarray, cutoff: float, sr: int = SR) -> np.ndarray:
    a = math.exp(-2 * math.pi * cutoff / sr)
    y = np.zeros_like(x)
    acc = 0.0
    for i in range(len(x)):
        acc = (1 - a) * x[i] + a * acc
        y[i] = acc
    return y


def _onepole_hp(x: np.ndarray, cutoff: float, sr: int = SR) -> np.ndarray:
    return x - _onepole_lp(x, cutoff, sr)


def build_ambient(kind: str, out: Path, *, dur: float = 24.0, sr: int = SR) -> None:
    rng = np.random.default_rng(abs(hash(kind)) % 100000)
    n = int(dur * sr)
    t = np.arange(n) / sr
    noise = rng.standard_normal(n)
    # 公共缓慢起伏
    lfo = 0.6 + 0.4 * np.sin(2 * np.pi * (0.07 + 0.02 * rng.random()) * t + rng.random() * 6)
    if kind == "rural_courtyard":
        base = _onepole_lp(_pink(n, rng), 900) * 1.4 * lfo
        wind = _onepole_lp(noise, 320) * 0.25 * (0.7 + 0.3 * np.sin(2 * np.pi * 0.11 * t))
        # 稀疏鸟鸣
        birds = np.zeros(n)
        for k in range(max(3, int(dur / 3))):
            st = int(rng.uniform(0.5, dur - 1.5) * sr)
            f1 = rng.uniform(2600, 4200)
            f2 = f1 * rng.uniform(1.08, 1.35)
            ln = int(rng.uniform(0.08, 0.22) * sr)
            tt = np.arange(ln) / sr
            chirp = np.sin(2 * np.pi * (f1 + (f2 - f1) * tt / max(0.01, ln / sr)) * tt)
            chirp *= np.linspace(0, 1, ln) ** 0.5 * np.linspace(1, 0, ln) ** 0.8
            if st + ln < n:
                birds[st:st + ln] += chirp * rng.uniform(0.02, 0.05)
        sig = base + wind + birds
    elif kind == "riverside":
        base = _onepole_lp(noise, 1400) * 0.5 + _onepole_hp(_onepole_lp(noise, 2800), 500) * 0.4
        base *= 0.65 + 0.35 * np.sin(2 * np.pi * 0.23 * t + 1.1) + 0.15 * np.sin(2 * np.pi * 0.41 * t)
        # 水泡咕噜声
        bubbles = np.zeros(n)
        for k in range(max(8, int(dur * 2))):
            st = int(rng.uniform(0, dur - 0.2) * sr)
            ln = int(rng.uniform(0.025, 0.07) * sr)
            tt = np.arange(ln) / sr
            f0 = rng.uniform(420, 900)
            b = np.sin(2 * np.pi * (f0 + 900 * tt / max(0.01, ln / sr)) * tt) * np.exp(-tt * 38)
            if st + ln < n:
                bubbles[st:st + ln] += b * rng.uniform(0.02, 0.06)
        sig = base * 0.75 + bubbles
    elif kind == "village_day":
        base = _onepole_lp(_pink(n, rng), 700) * 1.0 * lfo
        base += _onepole_lp(noise, 260) * 0.22
        # 远处零星鸡鸣/狗吠低频
        sig = base
        for k in range(2):
            st = int(rng.uniform(2, dur - 2) * sr)
            ln = int(0.35 * sr)
            tt = np.arange(ln) / sr
            f = rng.uniform(360, 520)
            call = np.sin(2 * np.pi * f * tt) * np.exp(-tt * 6) * (0.5 + 0.5 * np.sin(2 * np.pi * 8 * tt))
            if st + ln < n:
                sig[st:st + ln] += call * 0.015
    elif kind == "classroom":
        base = _onepole_lp(_pink(n, rng), 600) * 0.6
        base += 0.02 * np.sin(2 * np.pi * 50 * t) + 0.01 * np.sin(2 * np.pi * 100 * t)
        sig = base * 1.4
    elif kind == "factory":
        base = _onepole_lp(noise, 420) * 0.35 + _onepole_lp(noise, 1000) * 0.25
        hum = 0.08 * np.sin(2 * np.pi * 68 * t) + 0.05 * np.sin(2 * np.pi * 136 * t) + 0.025 * np.sin(2 * np.pi * 204 * t)
        hum *= 0.8 + 0.2 * np.sin(2 * np.pi * 0.5 * t)
        clank = np.zeros(n)
        for k in range(max(4, int(dur / 4))):
            st = int(rng.uniform(0.5, dur - 0.5) * sr)
            ln = int(0.18 * sr)
            tt = np.arange(ln) / sr
            c = np.sin(2 * np.pi * rng.uniform(700, 1200) * tt) * np.exp(-tt * 28)
            if st + ln < n:
                clank[st:st + ln] += c * 0.05
        sig = base * 0.6 + hum * 0.7 + clank
    elif kind == "office":
        base = _onepole_lp(_pink(n, rng), 500) * 0.5
        hum = 0.03 * np.sin(2 * np.pi * 60 * t) + 0.012 * np.sin(2 * np.pi * 120 * t)
        ticks = np.zeros(n)
        for k in range(max(6, int(dur * 1.5))):
            st = int(rng.uniform(0, dur - 0.1) * sr)
            ln = int(0.012 * sr)
            tt = np.arange(ln) / sr
            ticks[st:st + ln] += rng.uniform(-1, 1) * np.exp(-tt * 400) * 0.02
        sig = base + hum + ticks
    elif kind == "rented_room":
        base = _onepole_lp(_pink(n, rng), 380) * 0.45
        hum = 0.012 * np.sin(2 * np.pi * 50 * t)
        ticks = np.zeros(n)
        period = 1.0
        for k in range(int(dur / period)):
            st = int((k + 0.2) * period * sr)
            ln = int(0.015 * sr)
            if st + ln < n:
                tt = np.arange(ln) / sr
                ticks[st:st + ln] += np.sin(2 * np.pi * 1800 * tt) * np.exp(-tt * 200) * 0.025
        sig = base + hum + ticks
    elif kind == "restaurant":
        base = _onepole_lp(_pink(n, rng), 900) * 0.6
        babble = _onepole_lp(noise, 500) * 0.3 * (0.7 + 0.3 * np.sin(2 * np.pi * 1.3 * t))
        sig = base + babble
    else:
        sig = _onepole_lp(_pink(n, rng), 700) * 0.8
    # 左右轻微去相关
    n2 = rng.standard_normal(n)
    side = _onepole_lp(n2, 500) * 0.18
    left = sig + side
    right = sig - side
    stereo = np.stack([left, right], axis=1)
    # 首尾淡入淡出，方便无缝循环
    fade = int(1.0 * sr)
    stereo[:fade] *= np.linspace(0, 1, fade)[:, None]
    stereo[-fade:] *= np.linspace(1, 0, fade)[:, None]
    peak = float(np.max(np.abs(stereo)) + 1e-9)
    stereo = stereo / peak * 0.32
    out.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out), stereo.astype(np.float32), sr, subtype="PCM_16")


def main() -> int:
    BGM_DIR.mkdir(parents=True, exist_ok=True)
    AMB_DIR.mkdir(parents=True, exist_ok=True)
    bgm = BGM_DIR / "nostalgic_rural.wav"
    build_nostalgic_bgm(bgm)
    print("bgm", bgm, bgm.stat().st_size)
    kinds = ["rural_courtyard", "riverside", "village_day", "classroom", "factory", "office", "rented_room", "restaurant"]
    for k in kinds:
        p = AMB_DIR / f"{k}.wav"
        build_ambient(k, p)
        print("ambient", k, p.stat().st_size)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

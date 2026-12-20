#!/usr/bin/env python3
"""配音自动质检（硬质检）——建议在 /data4/cosyvoice-venv/bin/python 下运行。

检查项：
  * 角色声学画像：F0/共振峰(F1/F2)/语速/能量/亮度/响度(LUFS) 是否符合 Voice Library 目标
  * 音频健康：截断、爆音/削波、齿音过重、直流偏移、双声道/相位、静音比例
  * 角色声纹隔离：两两比较 F0/共振峰/频谱包络(MFCC) 距离，防止串声

用法：
  python scripts/voice_qc.py --wav x.wav --voice-id vl_xxx [--text "..."] [--library assets/voice_library/index.json] [--out report.json]
  python scripts/voice_qc.py --compare "童年陈默=assets/x/a.wav" "奶奶=assets/x/b.wav" --out compare.json
"""
from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LIBRARY = ROOT / "assets" / "voice_library" / "index.json"


def _ffmpeg() -> str:
    return shutil.which("ffmpeg") or "/usr/bin/ffmpeg"


def _load_audio(path: str | Path, sr: int = 16000) -> tuple[np.ndarray, int, dict]:
    import soundfile as sf

    try:
        info = sf.info(str(path))
        data, orig_sr = sf.read(str(path), dtype="float32", always_2d=True)
    except Exception:
        raw = subprocess.run(
            [_ffmpeg(), "-v", "error", "-i", str(path), "-f", "f32le", "-ac", "1", "-ar", str(sr), "-"],
            capture_output=True, check=True,
        ).stdout
        data = np.frombuffer(raw, dtype=np.float32).reshape(-1, 1)
        return data[:, 0].astype(np.float32), sr, {"channels": 1, "rate": sr}
    ch = int(data.shape[1])
    mono = data.mean(axis=1).astype(np.float32)
    meta = {
        "channels": ch,
        "rate": int(orig_sr),
        "frames": int(data.shape[0]),
        "sec": round(data.shape[0] / max(1, orig_sr), 4),
        "lr_corr": None,
    }
    if ch >= 2:
        a = data[:, 0].astype(np.float64)
        b = data[:, 1].astype(np.float64)
        if a.std() > 1e-9 and b.std() > 1e-9:
            meta["lr_corr"] = round(float(np.corrcoef(a, b)[0, 1]), 4)
    if int(orig_sr) != sr and len(mono) > 0:
        # 线性重采样（避免额外加载 librosa 依赖）
        import librosa

        mono = librosa.resample(mono, orig_sr=int(orig_sr), target_sr=sr)
    return mono, sr, meta


def _lufs(path: str | Path) -> dict:
    try:
        proc = subprocess.run(
            [
                _ffmpeg(), "-hide_banner", "-i", str(path), "-af",
                "loudnorm=I=-18:TP=-1.5:LRA=11:print_format=json", "-f", "null", "-",
            ],
            capture_output=True, text=True, timeout=60,
        )
        text = proc.stderr or ""
        m = re.search(r"\{\s*\"input_i\".*?\}", text, re.S)
        if m:
            data = json.loads(m.group(0))
            return {
                "input_i": float(data.get("input_i")),
                "input_tp": float(data.get("input_tp")),
                "input_lra": float(data.get("input_lra")),
                "input_thresh": float(data.get("input_thresh")),
            }
    except Exception:
        pass
    return {}


def _f0(x: np.ndarray, sr: int) -> dict:
    import librosa

    if len(x) < int(sr * 0.2):
        return {"median": 0.0, "p10": 0.0, "p90": 0.0, "voiced_ratio": 0.0, "n_frames": 0}
    try:
        f0, voiced, _ = librosa.pyin(
            x, fmin=55, fmax=450, sr=sr, frame_length=1024, hop_length=160,
            center=True, fill_na=np.nan,
        )
        vals = f0[~np.isnan(f0)]
    except Exception:
        vals = np.array([], dtype=float)
    n_total = len(f0) if "f0" in locals() and f0 is not None else len(vals)
    if len(vals) < 5:
        # 兜底：自相关
        hop = int(sr * 0.02)
        win = int(sr * 0.04)
        out = []
        for i in range(0, max(0, len(x) - win), hop):
            fr = x[i:i + win].astype(np.float64)
            if np.sqrt((fr ** 2).mean()) < 0.004:
                continue
            fr = fr - fr.mean()
            ac = np.correlate(fr, fr, mode="full")[len(fr) - 1:]
            lo, hi = int(sr / 450), int(sr / 55)
            if hi >= len(ac):
                continue
            k = int(np.argmax(ac[lo:hi]) + lo)
            if ac[k] > 0.3 * ac[0]:
                out.append(sr / k)
        vals = np.array(out, dtype=float)
        n_total = max(1, len(vals))
    if len(vals) == 0:
        return {"median": 0.0, "p10": 0.0, "p90": 0.0, "voiced_ratio": 0.0, "n_frames": 0}
    return {
        "median": round(float(np.median(vals)), 2),
        "p10": round(float(np.percentile(vals, 10)), 2),
        "p90": round(float(np.percentile(vals, 90)), 2),
        "voiced_ratio": round(float(min(1.0, len(vals) / max(1, n_total))), 4),
        "n_frames": int(len(vals)),
        "f0_values_head": [round(float(v), 1) for v in vals[:20]],
    }


def _formants(x: np.ndarray, sr: int) -> dict:
    """倒谱平滑包络峰值估计 F1/F2/F3（比 LPC 对儿童/气声更稳）。"""
    import librosa
    from scipy.signal import find_peaks

    if len(x) < int(sr * 0.2):
        return {"f1": 0.0, "f2": 0.0, "f3": 0.0}
    if sr != 16000:
        y = librosa.resample(x, orig_sr=sr, target_sr=16000)
        sr = 16000
    else:
        y = x
    y = y - y.mean()
    n_fft, hop = 1024, 160
    S = np.abs(librosa.stft(y.astype(np.float32), n_fft=n_fft, hop_length=hop, window="hann"))
    freqs = np.fft.rfftfreq(n_fft, 1.0 / sr)
    band = (freqs >= 200) & (freqs <= 4000)
    fb, eb = freqs[band], None
    rows = []
    for k in range(S.shape[1]):
        mag = S[:, k]
        if float(mag.max()) < 1e-3:
            continue
        logm = np.log(mag + 1e-6)
        cep = np.fft.irfft(logm)
        cep[32:len(cep) - 32] = 0
        env = np.fft.rfft(cep).real[: len(freqs)]
        e = env[band]
        idx, _ = find_peaks(e, distance=14, prominence=0.08)
        # idx 是 band 子数组的下标，必须映射回 fb（原实现误用 freqs[i]，整体偏低约 200Hz）
        pk = [float(fb[i]) for i in idx]
        clean: list[float] = []
        for z in pk:
            if not clean or z - clean[-1] > 150:
                clean.append(z)
        if len(clean) >= 2:
            rows.append((clean + [np.nan, np.nan, np.nan])[:3])
    if not rows:
        return {"f1": 0.0, "f2": 0.0, "f3": 0.0, "n_frames": 0}
    arr = np.array(rows, dtype=float)
    med = np.nanmedian(arr, axis=0)
    return {
        "f1": round(float(med[0]), 1),
        "f2": round(float(med[1]), 1),
        "f3": round(float(med[2]), 1) if not np.isnan(med[2]) else 0.0,
        "n_frames": int(len(rows)),
    }


def _mfcc_vec(x: np.ndarray, sr: int) -> list[float]:
    import librosa

    if len(x) < int(sr * 0.2):
        return [0.0] * 13
    m = librosa.feature.mfcc(y=x.astype(np.float32), sr=sr, n_mfcc=20, n_fft=512, hop_length=160)
    # 只取 1..13，排除能量项
    v = m[1:14].mean(axis=1)
    return [float(z) for z in v]


def analyze_wav(path: str | Path, *, text: str = "") -> dict:
    import librosa

    mono, sr, meta = _load_audio(path, sr=16000)
    if len(mono) == 0:
        raise RuntimeError(f"empty audio: {path}")
    dur = float(len(mono) / sr)
    rms = float(np.sqrt(np.mean(mono.astype(np.float64) ** 2)) + 1e-12)
    peak = float(np.max(np.abs(mono)) + 1e-12)
    rms_db = round(20 * math.log10(rms), 2)
    peak_db = round(20 * math.log10(peak), 2)
    clip_count = int(np.sum(np.abs(mono) >= 0.995))
    dc = round(float(np.mean(mono)), 5)
    # frame energy / silence
    hop = 160
    frames = librosa.util.frame(mono, frame_length=400, hop_length=hop)
    frm_rms = np.sqrt((frames.astype(np.float64) ** 2).mean(axis=0) + 1e-12)
    frm_db = 20 * np.log10(frm_rms + 1e-12)
    silence_ratio = round(float(np.mean(frm_db < -45)), 4)
    active = np.where(frm_db > -42)[0]
    if len(active) >= 2:
        speech_start = float(active[0] * hop / sr)
        speech_end = float(active[-1] * hop / sr)
    else:
        speech_start, speech_end = 0.0, dur
    speech_dur = max(0.15, speech_end - speech_start)
    # spectral
    S = np.abs(librosa.stft(mono.astype(np.float32), n_fft=1024, hop_length=256)) ** 2
    freqs = librosa.fft_frequencies(sr=sr, n_fft=1024)
    total_e = float(S.sum() + 1e-12)
    centroid = np.asarray(librosa.feature.spectral_centroid(S=np.sqrt(S), sr=sr, n_fft=1024)).reshape(-1)
    # 只在有声帧上取中位数：TTS 尾部补静音/长停顿超过一半时，全帧中位数会被静音帧的 0 拉成 0
    _fe = S.sum(axis=0)
    _mask = _fe > max(1e-12, float(_fe.max()) * 1e-4)
    if _mask.any() and len(_mask) == len(centroid):
        centroid_med = round(float(np.median(centroid[_mask])), 1)
    else:
        centroid_med = round(float(np.median(centroid)), 1)
    band = lambda lo, hi: float(S[(freqs >= lo) & (freqs < hi)].sum())
    sibilance = round(band(4000, 9000) / total_e, 4)
    low_ratio = round(band(60, 300) / total_e, 4)
    mid_ratio = round(band(300, 3400) / total_e, 4)
    high_ratio = round(band(3400, 9000) / total_e, 4)
    # F0 / formant / mfcc
    f0 = _f0(mono, sr)
    fm = _formants(mono, sr)
    mfcc = _mfcc_vec(mono, sr)
    # speech rate
    clean_text = re.sub(r"[\s，。！？、；：,.!?;:\"'“”‘’（）()\[【】\-—…]", "", text or "")
    char_count = len(clean_text)
    rate_cps = round(char_count / speech_dur, 2) if char_count else 0.0
    # onset/syllable proxy
    tempo_proxy = round(len(librosa.effects.hpss(mono.astype(np.float32))[0].shape) / max(1, sr), 2)
    # abrupt tail/head (截断检查): last 25ms / first 25ms energy
    n_tail = max(1, int(0.025 * sr))
    tail_rms_db = round(20 * math.log10(float(np.sqrt(np.mean(mono[-n_tail:].astype(np.float64) ** 2)) + 1e-12)), 2)
    head_rms_db = round(20 * math.log10(float(np.sqrt(np.mean(mono[:n_tail].astype(np.float64) ** 2)) + 1e-12)), 2)
    lufs = _lufs(path)
    zcr = round(float(np.mean(librosa.feature.zero_crossing_rate(mono)[0])), 4) if len(mono) > 0 else 0.0
    return {
        "path": str(path),
        "sec": round(dur, 3),
        "speech_start": round(speech_start, 3),
        "speech_end": round(speech_end, 3),
        "speech_dur": round(speech_dur, 3),
        "rms_db": rms_db,
        "peak_db": peak_db,
        "crest_db": round(peak_db - rms_db, 2),
        "clip_count": clip_count,
        "dc_offset": dc,
        "silence_ratio": silence_ratio,
        "f0_hz": f0,
        "formants_hz": fm,
        "centroid_hz": centroid_med,
        "sibilance": sibilance,
        "low_ratio": low_ratio,
        "mid_ratio": mid_ratio,
        "high_ratio": high_ratio,
        "zcr": zcr,
        "char_count": char_count,
        "rate_cps": rate_cps,
        "lufs": lufs.get("input_i"),
        "true_peak": lufs.get("input_tp"),
        "lra": lufs.get("input_lra"),
        "tail_rms_db": tail_rms_db,
        "head_rms_db": head_rms_db,
        "mfcc": [round(v, 4) for v in mfcc],
        "channels": meta.get("channels"),
        "sample_rate": meta.get("rate"),
        "lr_corr": meta.get("lr_corr"),
    }


def _load_library(path: str | Path = DEFAULT_LIBRARY) -> dict:
    p = Path(path)
    if not p.is_file():
        return {"prototypes": []}
    return json.loads(p.read_text(encoding="utf-8"))


def get_proto(index: dict, voice_id: str) -> dict | None:
    for p in index.get("prototypes") or []:
        if p.get("voice_id") == voice_id:
            return p
    return None


def _formant_bands(proto: dict | None) -> tuple[tuple[float, float], tuple[float, float]]:
    """按年龄/性别给共振峰合理区间（Hz）。"""
    p = proto or {}
    role = str(p.get("role_type") or "adult")
    gender = str(p.get("gender") or "male")
    if role == "child":
        return ((380, 1300), (1050, 3800))
    if role == "teen":
        return ((300, 1000), (1000, 3000)) if gender == "male" else ((350, 1100), (1200, 3300))
    if role == "elder":
        return ((250, 850), (800, 2400)) if gender == "male" else ((300, 950), (800, 2700))
    if role == "youth":
        return ((280, 900), (900, 2700))
    return ((260, 850), (850, 2500)) if gender == "male" else ((300, 950), (850, 2900))


def evaluate(qc: dict, proto: dict | None) -> dict:
    """按原型 QC 目标 + 通用健康规则给 pass/fail。"""
    checks: dict[str, dict] = {}
    def add(name: str, ok: bool, actual, target):
        checks[name] = {"ok": bool(ok), "actual": actual, "target": target}

    p = proto or {}
    t = p.get("qc_targets") or {}
    f0 = float((qc.get("f0_hz") or {}).get("median") or 0.0)
    if t.get("f0_hz"):
        lo, hi = t["f0_hz"]
        add("f0", lo <= f0 <= hi, round(f0, 1), [lo, hi])
    else:
        add("f0", 65 <= f0 <= 420, round(f0, 1), "65-420")
    cen = float(qc.get("centroid_hz") or 0.0)
    if t.get("centroid_hz"):
        lo, hi = t["centroid_hz"]
        add("centroid", lo <= cen <= hi, round(cen, 1), [lo, hi])
    (f1_rng, f2_rng) = _formant_bands(p)
    f1 = float((qc.get("formants_hz") or {}).get("f1") or 0.0)
    f2 = float((qc.get("formants_hz") or {}).get("f2") or 0.0)
    add("formant_f1", f1_rng[0] <= f1 <= f1_rng[1], f1, list(f1_rng))
    add("formant_f2", f2_rng[0] <= f2 <= f2_rng[1], f2, list(f2_rng))
    rate = float(qc.get("rate_cps") or 0.0)
    if t.get("rate_cps") and rate > 0:
        lo, hi = t["rate_cps"]
        add("rate", lo <= rate <= hi, rate, [lo, hi])
    rms_db = float(qc.get("rms_db") or -99)
    if t.get("rms_db"):
        lo, hi = t["rms_db"]
        add("rms", lo <= rms_db <= hi, round(rms_db, 1), [lo, hi])
    lufs = qc.get("lufs")
    tmpl = t.get("lufs") or [-28, -12]
    if lufs is not None and str(lufs) != "nan":
        add("lufs", tmpl[0] <= float(lufs) <= tmpl[1], round(float(lufs), 1), tmpl)
    else:
        add("lufs", False, lufs, tmpl)
    add("clip_free", int(qc.get("clip_count") or 0) == 0, qc.get("clip_count"), 0)
    peak = float(qc.get("peak_db") or 0)
    add("peak_headroom", peak <= -0.3, round(peak, 2), "<= -0.3 dBFS")
    add("mono", int(qc.get("channels") or 1) == 1, qc.get("channels"), 1)
    sr = int(qc.get("sample_rate") or 0)
    add("sample_rate", sr >= 24000, sr, ">= 24000")
    # 成片配音会按镜头时长尾部补静音，silence_ratio 天然可能偏高；
    # 用「有效语音时长 + 整体 RMS」判断是否为空轨，而不是看整段静音比例。
    speech_dur = float(qc.get("speech_dur") or 0.0)
    rms_db = float(qc.get("rms_db") or -99)
    add("not_silent", speech_dur >= 0.3 and rms_db > -45.0, round(speech_dur, 2), "speech_dur>=0.3s & rms>-45dB")
    add("no_dc", abs(float(qc.get("dc_offset") or 0)) <= 0.02, qc.get("dc_offset"), "<= 0.02")
    sib_ok = float(qc.get("sibilance") or 0) <= float(t.get("max_sibilance") or 0.4)
    add("sibilance", sib_ok, qc.get("sibilance"), f"<= {t.get('max_sibilance') or 0.4}")
    # 截断：结尾 25ms 能量不应仍很高（正常尾音会衰减）
    add("no_tail_cut", float(qc.get("tail_rms_db") or -99) <= -18.0, qc.get("tail_rms_db"), "<= -18 dBFS")
    add("duration_ok", 0.35 <= float(qc.get("sec") or 0) <= 20.0, qc.get("sec"), "0.35-20s")
    if qc.get("lr_corr") is not None:
        add("phase", float(qc.get("lr_corr")) >= -0.1, qc.get("lr_corr"), "> -0.1")
    fails = [k for k, v in checks.items() if not v["ok"]]
    return {
        "pass": len(fails) == 0,
        "fails": fails,
        "checks": checks,
        "voice_id": p.get("voice_id") or "",
    }


def compare_items(items: list[tuple[str, dict]], *, min_mfcc_dist: float = 0.06, min_f0_rel: float = 0.06) -> dict:
    """两两比较声纹距离，检测串声。items = [(label, qc_dict)]"""
    import numpy as np

    pairs = []
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            la, a = items[i]
            lb, b = items[j]
            fa = float((a.get("f0_hz") or {}).get("median") or 0.0)
            fb = float((b.get("f0_hz") or {}).get("median") or 0.0)
            f0_rel = abs(fa - fb) / max(1.0, (fa + fb) / 2.0)
            va = np.array(a.get("mfcc") or [0.0] * 13, dtype=float)
            vb = np.array(b.get("mfcc") or [0.0] * 13, dtype=float)
            denom = float(np.linalg.norm(va) * np.linalg.norm(vb)) + 1e-9
            mfcc_cos = float(np.dot(va, vb) / denom)
            mfcc_dist = float(1.0 - mfcc_cos)
            cen_rel = abs(float(a.get("centroid_hz") or 0) - float(b.get("centroid_hz") or 0)) / max(
                1.0, (float(a.get("centroid_hz") or 0) + float(b.get("centroid_hz") or 0)) / 2
            )
            distinct = bool(mfcc_dist >= min_mfcc_dist or f0_rel >= min_f0_rel or cen_rel >= 0.18)
            pairs.append({
                "a": la, "b": lb,
                "f0_a": round(fa, 1), "f0_b": round(fb, 1), "f0_rel_diff": round(f0_rel, 4),
                "centroid_rel_diff": round(cen_rel, 4),
                "mfcc_cosine": round(mfcc_cos, 4),
                "mfcc_dist": round(mfcc_dist, 4),
                "distinct": distinct,
            })
    too_close = [p for p in pairs if not p["distinct"]]
    return {"pass": len(too_close) == 0, "pairs": pairs, "too_close": too_close}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wav")
    ap.add_argument("--voice-id", default="")
    ap.add_argument("--text", default="")
    ap.add_argument("--library", default=str(DEFAULT_LIBRARY))
    ap.add_argument("--out", default="")
    ap.add_argument("--compare", nargs="*", default=[])
    ap.add_argument("--min-mfcc-dist", type=float, default=0.06)
    args = ap.parse_args()

    if args.compare:
        items = []
        for spec in args.compare:
            if "=" not in spec:
                raise SystemExit(f"bad --compare item: {spec} (need label=path)")
            label, path = spec.split("=", 1)
            qc = analyze_wav(path)
            items.append((label, qc))
        result = compare_items(items, min_mfcc_dist=args.min_mfcc_dist)
        result["items"] = {k: {kk: v.get(kk) for kk in ("f0_hz", "formants_hz", "centroid_hz", "rate_cps", "rms_db", "lufs", "sec")} for k, v in items}
        text = json.dumps(result, ensure_ascii=False, indent=2)
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8")
        print(text)
        return 0

    if not args.wav:
        raise SystemExit("--wav or --compare required")
    lib = _load_library(args.library)
    proto = get_proto(lib, args.voice_id) if args.voice_id else None
    qc = analyze_wav(args.wav, text=args.text)
    ev = evaluate(qc, proto)
    result = {"qc": qc, "evaluation": ev}
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

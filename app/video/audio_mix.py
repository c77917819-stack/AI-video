"""BGM / 环境床 / 人声 ducking / 统一 LUFS（EBU R128）自动混音。

资源：
  assets/bgm/nostalgic_rural.wav     预生成怀旧乡村 BGM（scripts/build_audio_beds.py）
  assets/ambient/<kind>.wav          场景环境床（院落/河边/村巷/教室/工厂/办公室/出租屋/餐馆）
若资源缺失则用纯 ffmpeg 生成低配铺底，保证链路不断。
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BGM_ASSET = ROOT / "assets" / "bgm" / "nostalgic_rural.wav"
AMBIENT_DIR = ROOT / "assets" / "ambient"

AMBIENT_KINDS = ("rural_courtyard", "riverside", "village_day", "classroom", "factory", "office", "rented_room", "restaurant")


def ambient_kind_for_location(location: str = "", time_of_day: str = "") -> str:
    s = f"{location or ''} {time_of_day or ''}"
    if any(k in s for k in ("河", "溪", "水", "桥", "滩", "塘")):
        return "riverside"
    if any(k in s for k in ("厂", "车间", "工地", "仓库")):
        return "factory"
    if any(k in s for k in ("教室", "学校", "课堂")):
        return "classroom"
    if any(k in s for k in ("办公室", "公司", "会议室", "写字楼")):
        return "office"
    if any(k in s for k in ("出租屋", "出租房", "宿舍", "卧室", "房间")):
        return "rented_room"
    if any(k in s for k in ("饭馆", "饭店", "餐馆", "面馆", "食堂", "小卖部", "街")):
        return "restaurant"
    if any(k in s for k in ("村口", "村巷", "村道", "巷", "集市", "晒场")):
        return "village_day"
    return "rural_courtyard"


def ensure_soft_bgm(ffmpeg: str, out_path: Path, *, duration_sec: float = 60.0) -> Path:
    """优先使用预生成怀旧 BGM；缺失时用 ffmpeg 合成柔和铺底。"""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if BGM_ASSET.is_file():
        try:
            shutil.copy2(BGM_ASSET, out_path)
            return out_path
        except Exception:
            pass
    dur = max(5.0, min(600.0, float(duration_sec) or 60.0))
    cmd = [
        ffmpeg, "-y",
        "-f", "lavfi", "-i", f"sine=frequency=110:sample_rate=44100:duration={dur}",
        "-f", "lavfi", "-i", f"anoisesrc=color=pink:amplitude=0.015:sample_rate=44100:duration={dur}",
        "-filter_complex",
        "[0:a]volume=0.12[a0];[1:a]volume=0.35[a1];[a0][a1]amix=inputs=2:duration=longest,"
        "afade=t=in:st=0:d=1.2,afade=t=out:st={:.1f}:d=1.5".format(max(0.5, dur - 1.5)),
        "-ac", "2", str(out_path),
    ]
    subprocess.run(cmd, check=True, capture_output=True, timeout=120)
    return out_path


def ensure_scene_ambient(out_path: Path, *, kind: str = "rural_courtyard") -> Path | None:
    """取预生成场景环境床；返回 None 表示无可用环境床。"""
    out_path = Path(out_path)
    kind = kind if kind in AMBIENT_KINDS else "rural_courtyard"
    src = AMBIENT_DIR / f"{kind}.wav"
    if not src.is_file():
        return None
    out_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copy2(src, out_path)
        return out_path
    except Exception:
        return None


def mix_bgm_onto_video(
    ffmpeg: str,
    video_in: Path,
    video_out: Path,
    *,
    bgm_path: Path | None = None,
    bgm_volume: float = 0.22,
    ambient_path: Path | None = None,
    ambient_volume: float = 0.16,
    sfx_enabled: bool = False,
    sfx_volume: float = 0.35,
    duration_hint: float | None = None,
    ducking: bool = True,
    ducking_db: float = -9.0,
    target_lufs: float = -16.0,
    sample_rate: int = 48000,
    fade_in: float = 0.6,
    fade_out: float = 1.2,
) -> dict:
    """混入 BGM / 环境床（sidechain ducking 到人声下）+ 最终 EBU R128 响度标准化。

    2026-12-24 审片修正：导出统一 48 kHz、-16 LUFS、真峰值 -1.5 dBFS，保留环境声
    真立体声（不把左右声道合并成伪立体声），铺底首尾加淡入淡出避免硬切爆音。
    """
    video_in = Path(video_in)
    video_out = Path(video_out)
    video_out.parent.mkdir(parents=True, exist_ok=True)
    vol = max(0.0, min(1.0, float(bgm_volume)))
    amb_vol = max(0.0, min(1.0, float(ambient_volume)))
    sfx_vol = max(0.0, min(1.0, float(sfx_volume)))
    fade_in = max(0.0, float(fade_in or 0.0))
    fade_out = max(0.0, float(fade_out or 0.0))
    meta: dict = {
        "ok": False, "bgm": False, "ambient": False, "sfx": bool(sfx_enabled),
        "target_lufs": target_lufs, "sample_rate": int(sample_rate),
        "fade_in": fade_in, "fade_out": fade_out,
    }
    total_dur = float(duration_hint or 0.0)
    if total_dur <= 0.0:
        try:
            total_dur = float(
                subprocess.run(
                    ["ffprobe", "-v", "error", "-show_entries", "format=duration",
                     "-of", "default=nw=1:nk=1", str(video_in)],
                    capture_output=True, text=True, timeout=30,
                ).stdout.strip() or 0.0
            )
        except Exception:
            total_dur = 0.0

    work_bgm = bgm_path
    if work_bgm is None or not Path(work_bgm).is_file():
        soft = video_out.with_name(video_out.stem + ".soft_bgm.wav")
        try:
            ensure_soft_bgm(ffmpeg, soft, duration_sec=float(duration_hint or 90))
            work_bgm = soft
            meta["bgm_generated"] = True
        except Exception as exc:
            meta["error"] = f"bgm_gen:{exc}"[:200]
            try:
                shutil.copy2(video_in, video_out)
            except Exception:
                pass
            return meta
    work_bgm = Path(work_bgm)

    work_amb = ambient_path if (ambient_path and Path(ambient_path).is_file()) else None
    if work_amb is not None:
        work_amb = Path(work_amb)

    # 用输入级 -stream_loop -1 循环铺底（替代 aloop=size=2e+09 的巨大缓冲，避免混音时内存尖刺）
    inputs = ["-i", str(video_in), "-stream_loop", "-1", "-i", str(work_bgm)]
    next_idx = 2
    amb_idx = None
    if work_amb is not None:
        inputs += ["-stream_loop", "-1", "-i", str(work_amb)]
        amb_idx = next_idx
        next_idx += 1
    sfx_idx = None
    if sfx_enabled:
        inputs += ["-f", "lavfi", "-i", "sine=frequency=480:sample_rate=44100:duration=0.18"]
        sfx_idx = next_idx
        next_idx += 1

    def _build_filters(use_duck: bool) -> list[str]:
        chains: list[str] = []
        chains.append(f"[1:a]volume={vol:.3f},lowpass=f=6800,aformat=channel_layouts=stereo[bgm0]")
        beds = ["[bgm0]"]
        if amb_idx is not None:
            # 环境声保留原立体声与高频细节（不再 lowpass 4800 压扁水声/人声）
            chains.append(f"[{amb_idx}:a]volume={amb_vol:.3f},aformat=channel_layouts=stereo[amb0]")
            beds.append("[amb0]")
        if len(beds) > 1:
            chains.append(f"{''.join(beds)}amix=inputs=2:duration=longest:normalize=0[bgraw]")
        else:
            chains.append("[bgm0]anull[bgraw]")
        fade_bits: list[str] = []
        if fade_in > 0:
            fade_bits.append(f"afade=t=in:st=0:d={fade_in:.2f}")
        if fade_out > 0 and total_dur > fade_out + 0.1:
            fade_bits.append(f"afade=t=out:st={max(0.0, total_dur - fade_out):.2f}:d={fade_out:.2f}")
        fade_af = ",".join(fade_bits) if fade_bits else "anull"
        chains.append(f"[bgraw]{fade_af},aformat=channel_layouts=stereo[bg]")
        if sfx_idx is not None:
            chains.append(f"[{sfx_idx}:a]volume={sfx_vol:.3f},afade=t=out:st=0.05:d=0.13,aformat=channel_layouts=stereo[sfx]")
            chains.append("[bg][sfx]amix=inputs=2:duration=longest:normalize=0,aformat=channel_layouts=stereo[bg2]")
            bg_label = "[bg2]"
        else:
            bg_label = "[bg]"
        norm = f"loudnorm=I={float(target_lufs):.1f}:TP=-1.5:LRA=11"
        if use_duck:
            ratio = max(2.0, min(20.0, abs(float(ducking_db or -9.0)) / 2.0))
            chains.append(
                "[0:a]aformat=channel_layouts=stereo,asplit=2[voice][sc];"
                f"{bg_label}[sc]sidechaincompress=threshold=0.02:ratio={ratio:.1f}:attack=25:release=350:makeup=1[bgduck];"
                f"[voice][bgduck]amix=inputs=2:duration=first:dropout_transition=2,{norm},"
                "aformat=channel_layouts=stereo[aout]"
            )
        else:
            chains.append(
                "[0:a]aformat=channel_layouts=stereo[voice];"
                f"[voice]{bg_label}amix=inputs=2:duration=first:dropout_transition=2,{norm},"
                "aformat=channel_layouts=stereo[aout]"
            )
        return chains

    def _run(use_duck: bool) -> None:
        cmd = [
            ffmpeg, "-y", *inputs,
            "-filter_complex", ";".join(_build_filters(use_duck)),
            "-map", "0:v", "-map", "[aout]",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
            "-ar", str(int(sample_rate)), "-ac", "2",
            "-shortest", str(video_out),
        ]
        subprocess.run(cmd, check=True, capture_output=True, timeout=300)

    try:
        _run(bool(ducking))
        meta.update({
            "ok": True, "bgm": True, "bgm_path": str(work_bgm), "bgm_volume": vol,
            "ambient": bool(work_amb), "ambient_path": str(work_amb) if work_amb else "",
            "ambient_volume": amb_vol if work_amb else 0.0,
            "ducking": bool(ducking),
            "ducking_db": float(ducking_db or 0) if ducking else 0.0,
            "sfx": bool(sfx_enabled),
            "duration_used": round(total_dur, 2) if total_dur else None,
            "provider": "ffmpeg_amix_bgm_ambient" + ("_ducked" if ducking else "") + "_loudnorm",
        })
    except Exception as exc:
        if ducking:
            try:
                _run(False)
                meta.update({
                    "ok": True, "bgm": True, "bgm_path": str(work_bgm), "bgm_volume": vol,
                    "ambient": bool(work_amb), "ducking": False,
                    "ducking_fallback": str(exc)[:160],
                    "provider": "ffmpeg_amix_bgm_ambient_loudnorm",
                })
                return meta
            except Exception as exc2:
                exc = exc2
        meta["error"] = str(exc)[:300]
        try:
            shutil.copy2(video_in, video_out)
        except Exception:
            pass
    return meta

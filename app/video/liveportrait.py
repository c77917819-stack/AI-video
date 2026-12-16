"""LivePortrait 精修节点：给 H3 成片补上「真眨眼」，且绝不动它的口型。

为什么需要它
------------
H3 的口型对齐是数学级的（我们甚至用置换检验验过），但眼睛是它的弱项：眨眼
时机随机、眼周几乎不动，44 秒成片里可能一次都不眨，观众立刻觉得「蜡像」。
提示词层面已经加了 `natural blinking`，但扩散模型对「什么时候眨」没有时间轴
概念——它只有一次机会。

LivePortrait 是「运动迁移」模型：把驱动视频里的表情/眼动搬到一个目标脸上。
它的 `animation_region` 参数可以**只搬某一个区域**：

    animation_region="eyes"  →  只取驱动视频的眼部表情系数
                               （下标 11/13/15/16/18）
    唇部系数（6/12/14/17/19/20）保持源视频逐帧原样 → H3 的口型一点不改

这就是这个节点的全部原理：源 = H3 成片（保住口型和身份），驱动 = 一段预置的
真人眨眼素材（提供自然的眨眼节奏），只在眼睛这一个区域做替换。

管线位置
--------
    H3 出片（video+audio 已封装）
        ↓  ① 拆出音轨、剥掉视频
    LivePortrait（无音轨 mp4 → 无音轨 mp4）
        ↓  ② 原音轨无损搬回（-c:a copy，不重编码）
    成片（覆盖原文件）

设计原则：**精修失败绝不能让成片失败**。任何一步不达标（帧数对不上、没检出
人脸、超时）都保留 H3 原片，只记日志和 sidecar 元数据。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

# LivePortrait 仓库位置（可用 LIVEPORTRAIT_ROOT 覆盖）
LP_ROOT = Path(os.environ.get("LIVEPORTRAIT_ROOT", "/data5/LivePortrait"))
# 跑 LivePortrait 的 python（需要 torch/onnxruntime/insightface）
LP_PYTHON = Path(os.environ.get("LIVEPORTRAIT_PYTHON", "/data5/ai-video-torch26/bin/python"))
# 预置眨眼驱动素材（24fps、无声）
DRIVING_CLIP = Path(
    os.environ.get("LIVEPORTRAIT_DRIVING", str(Path(__file__).resolve().parents[2] / "assets" / "liveportrait" / "blink_driving.mp4"))
)


def _ffmpeg() -> str | None:
    from app.video.providers import _find_ffmpeg

    return _find_ffmpeg()


def _ffprobe_bin(ffmpeg: str) -> str:
    p = Path(ffmpeg)
    cand = p.with_name("ffprobe")
    return str(cand) if cand.is_file() else "ffprobe"


def probe_video(path: str | Path) -> dict:
    """帧数 / 时长 / 分辨率 / 有无音轨。全部走 ffprobe，失败给空值。"""
    ffmpeg = _ffmpeg()
    if not ffmpeg:
        return {}
    ffprobe = _ffprobe_bin(ffmpeg)
    out: dict = {}
    try:
        r = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0", "-count_frames",
             "-show_entries", "stream=nb_read_frames,width,height,r_frame_rate",
             "-of", "json", str(path)],
            capture_output=True, text=True, timeout=120,
        )
        if r.returncode == 0:
            st = (json.loads(r.stdout or "{}").get("streams") or [{}])[0]
            out["frames"] = int(st.get("nb_read_frames") or 0)
            out["width"] = int(st.get("width") or 0)
            out["height"] = int(st.get("height") or 0)
            out["fps"] = st.get("r_frame_rate") or ""
    except Exception:
        pass
    try:
        r = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=60,
        )
        if r.returncode == 0:
            out["seconds"] = round(float((json.loads(r.stdout or "{}").get("format") or {}).get("duration") or 0), 3)
    except Exception:
        pass
    try:
        r = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_type",
             "-of", "json", str(path)],
            capture_output=True, text=True, timeout=60,
        )
        out["has_audio"] = bool((json.loads(r.stdout or "{}").get("streams") or [])) if r.returncode == 0 else False
    except Exception:
        out["has_audio"] = False
    return out


def liveportrait_status() -> dict:
    """就绪检查。返回 ``{"ready": bool, "reason": str, "missing": [...]}``。"""
    missing: list[str] = []
    if os.environ.get("LIVEPORTRAIT", "1") in {"0", "false", "False", "off"}:
        return {"ready": False, "reason": "disabled_by_env", "missing": []}
    if not (LP_ROOT / "src" / "live_portrait_pipeline.py").is_file():
        missing.append(f"repo:{LP_ROOT}")
    weights = LP_ROOT / "pretrained_weights" / "liveportrait"
    for rel in (
        "base_models/appearance_feature_extractor.pth",
        "base_models/motion_extractor.pth",
        "base_models/spade_generator.pth",
        "base_models/warping_module.pth",
        "retargeting_models/stitching_retargeting_module.pth",
        "landmark.onnx",
    ):
        if not (weights / rel).is_file():
            missing.append(f"weights:{rel}")
    if not LP_PYTHON.is_file():
        missing.append(f"python:{LP_PYTHON}")
    if not DRIVING_CLIP.is_file():
        missing.append(f"driving:{DRIVING_CLIP}")
    if missing:
        return {"ready": False, "reason": "not_installed", "missing": missing}
    return {"ready": True, "reason": "ok", "missing": []}


def ensure_driving_clip(*, seconds: float = 20.0) -> Path | None:
    """准备「自然眨眼」驱动素材。

    优先用 LivePortrait 自带的真人示例（`assets/examples/driving/d0.mp4`）：
    真人脂肪层、肌肉惯性、眨眼间隔都是真的，比合成一个「上下眼皮」动画自然得多。
    它只有 3.1 秒，所以循环拼到 ~20 秒（覆盖最长镜头），并统一到 24fps 无音轨——
    LivePortrait 是按**帧号**对齐源与驱动的，fps 不一致会让眨眼节奏跑偏。
    """
    ffmpeg = _ffmpeg()
    if not ffmpeg:
        return None
    DRIVING_CLIP.parent.mkdir(parents=True, exist_ok=True)
    if DRIVING_CLIP.is_file() and DRIVING_CLIP.stat().st_size > 1024:
        return DRIVING_CLIP

    src = LP_ROOT / "assets" / "examples" / "driving" / "d0.mp4"
    if not src.is_file():
        return None
    loops = max(1, int(seconds / 3.0) + 1)
    cmd = [
        ffmpeg, "-y",
        "-stream_loop", str(loops), "-i", str(src),
        "-an", "-r", "24", "-t", f"{seconds:.2f}",
        "-vf", "scale=512:512:force_original_aspect_ratio=increase,crop=512:512",
        "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p",
        str(DRIVING_CLIP),
    ]
    try:
        subprocess.run(cmd, capture_output=True, timeout=180, check=True)
    except Exception:
        return None
    return DRIVING_CLIP if DRIVING_CLIP.is_file() else None


def _face_sanity(path: Path, *, samples: int = 3) -> dict:
    """粗检：抽 3 帧看有没有脸、脸够不够大。挡住「整张脸糊掉/黑屏」这类灾难。"""
    try:
        import cv2  # type: ignore
        from insightface.app import FaceAnalysis  # type: ignore
    except Exception:
        return {"checked": False, "reason": "insightface_unavailable"}
    try:
        app = FaceAnalysis(name="buffalo_l", providers=["CPUExecutionProvider"])
        app.prepare(ctx_id=-1, det_size=(640, 640))
        cap = cv2.VideoCapture(str(path))
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total <= 0:
            cap.release()
            return {"checked": False, "reason": "no_frames"}
        ratios: list[float] = []
        for i in range(samples):
            idx = int(total * (i + 0.5) / samples)
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            faces = app.get(frame)
            if not faces:
                ratios.append(0.0)
                continue
            f = max(faces, key=lambda x: (x.bbox[2] - x.bbox[0]) * (x.bbox[3] - x.bbox[1]))
            h = float(frame.shape[0]) or 1.0
            ratios.append(round(float(f.bbox[3] - f.bbox[1]) / h, 3))
        cap.release()
        return {
            "checked": True,
            "face_height_ratios": ratios,
            "faces_found": sum(1 for r in ratios if r > 0),
            "max_ratio": max(ratios) if ratios else 0.0,
        }
    except Exception as exc:
        return {"checked": False, "reason": f"{type(exc).__name__}: {exc}"[:200]}


def _run(cmd: list[str], *, timeout: int = 300) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "timeout"
    except Exception as exc:
        return 1, f"{type(exc).__name__}: {exc}"


def apply_liveportrait(
    target: str | Path,
    *,
    driving: str | Path | None = None,
    region: str = "eyes",
    log=print,
    timeout: int = 1800,
    keep_backup: bool = False,
    cpu: bool = False,
) -> dict:
    """给 ``target`` 补眨眼后**原地覆盖**。返回元数据（含 ok/跳过原因）。

    参数
    ----
    region : 默认 ``"eyes"``——只搬眼部。改成 ``"all"`` 会连嘴一起覆盖，
             除非你明确要放弃 H3 的口型，否则不要改。
    cpu    : 走 CPU 推理。H3 正在占显存时用这个，慢但不抢 GPU。
    """
    target = Path(target)
    if not target.is_file():
        return {"ok": False, "skipped": True, "reason": "target_missing"}

    st = liveportrait_status()
    if not st["ready"]:
        log(f"[LivePortrait] 跳过：{st['reason']} {st.get('missing') or ''}")
        return {"ok": False, "skipped": True, **st}

    driving_path = Path(driving) if driving else ensure_driving_clip()
    if not driving_path or not Path(driving_path).is_file():
        log("[LivePortrait] 跳过：驱动素材不可用")
        return {"ok": False, "skipped": True, "reason": "driving_missing"}

    before = probe_video(target)
    if not before.get("frames"):
        return {"ok": False, "skipped": True, "reason": "unreadable_target"}

    work = target.parent / "lp"
    work.mkdir(parents=True, exist_ok=True)
    silent = work / "target_noaudio.mp4"
    audio = work / "target_audio.m4a"
    lp_out_dir = work / "out"
    if lp_out_dir.exists():
        shutil.rmtree(lp_out_dir, ignore_errors=True)
    lp_out_dir.mkdir(parents=True, exist_ok=True)

    ffmpeg = _ffmpeg()
    if not ffmpeg:
        return {"ok": False, "skipped": True, "reason": "ffmpeg_missing"}

    t0 = time.time()
    meta: dict = {
        "ok": False,
        "region": region,
        "frames_before": before.get("frames"),
        "size_before": [before.get("width"), before.get("height")],
        "driving": str(driving_path),
        "driving_source": "video" if driving_path.suffix.lower() != ".pkl" else "template",
    }

    # ① 拆音轨 + 剥视频（都 -c copy，不解码不重编码）
    rc, out = _run([ffmpeg, "-y", "-i", str(target), "-c:v", "copy", "-an", str(silent)], timeout=120)
    if rc != 0 or not silent.is_file():
        meta.update(reason="strip_audio_failed", detail=out[-300:])
        log(f"[LivePortrait] 拆音频失败，保留原片：{out[-160:]}")
        return meta
    has_audio = bool(before.get("has_audio"))
    if has_audio:
        rc, out = _run([ffmpeg, "-y", "-i", str(target), "-vn", "-c:a", "copy", str(audio)], timeout=120)
        if rc != 0 or not audio.is_file():
            meta.update(reason="extract_audio_failed", detail=out[-300:])
            log(f"[LivePortrait] 提取音轨失败，保留原片：{out[-160:]}")
            return meta

    # ② LivePortrait：源=H3 视频，驱动=眨眼素材，只搬眼部
    log(f"[LivePortrait] 精修开始 · {target.name} · {before.get('frames')}帧 {region}{' · CPU' if cpu else ''}")
    runner_cmd = [
        str(LP_PYTHON), str(Path(__file__).resolve().parents[2] / "scripts" / "liveportrait_runner.py"),
        "--source", str(silent),
        "--driving", str(driving_path),
        "--output-dir", str(lp_out_dir),
        "--region", region,
        "--root", str(LP_ROOT),
    ]
    if cpu:
        runner_cmd.append("--cpu")
    rc, out = _run(runner_cmd, timeout=timeout)
    parsed: dict = {}
    for line in reversed((out or "").strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                parsed = json.loads(line)
                break
            except Exception:
                continue
    if rc != 0 or not parsed.get("ok"):
        meta.update(
            reason="liveportrait_failed",
            detail=str(parsed.get("error") or out[-400:] or "unknown")[:400],
            rc=rc,
        )
        log(f"[LivePortrait] 失败，保留 H3 原片：{meta['detail'][:200]}")
        return meta

    produced = Path(str(parsed.get("path") or ""))
    # ③ 帧数必须一致：LivePortrait 的裁剪器在「某帧没检出脸」时会跳过该帧，
    #    帧数一旦少了，配音就对不上了。宁可放弃精修，也不能交出错位的成片。
    after = probe_video(produced)
    if int(after.get("frames") or 0) != int(before.get("frames") or -1):
        meta.update(
            reason="frame_count_mismatch",
            frames_after=after.get("frames"),
            detail=f"期望 {before.get('frames')} 帧，实际 {after.get('frames')} 帧",
        )
        log(f"[LivePortrait] 帧数不一致（{before.get('frames')} → {after.get('frames')}），保留 H3 原片")
        return meta

    face = _face_sanity(produced)
    meta["face_check"] = face
    if face.get("checked") and int(face.get("faces_found") or 0) == 0:
        meta.update(reason="no_face_after_refine")
        log("[LivePortrait] 精修后人脸丢失，保留 H3 原片")
        return meta

    # ④ 原音轨搬回（aac copy），封装成最终件
    final = work / "final.mp4"
    if has_audio:
        rc, out = _run(
            [ffmpeg, "-y", "-i", str(produced), "-i", str(audio),
             "-map", "0:v:0", "-map", "1:a:0", "-c", "copy", "-shortest", str(final)],
            timeout=180,
        )
    else:
        rc, out = _run([ffmpeg, "-y", "-i", str(produced), "-c", "copy", str(final)], timeout=180)
    if rc != 0 or not final.is_file():
        meta.update(reason="remux_failed", detail=out[-300:])
        log(f"[LivePortrait] 合音频失败，保留 H3 原片：{out[-160:]}")
        return meta

    fin = probe_video(final)
    if abs(float(fin.get("seconds") or 0) - float(before.get("seconds") or 0)) > 0.25:
        meta.update(
            reason="duration_drift",
            seconds_final=fin.get("seconds"),
            detail=f"原 {before.get('seconds')}s → 新 {fin.get('seconds')}s",
        )
        log("[LivePortrait] 时长漂移超 0.25s，保留 H3 原片")
        return meta

    # ⑤ 原子替换
    backup = None
    if keep_backup:
        backup = target.with_name(target.stem + ".h3.mp4")
        try:
            shutil.copy2(target, backup)
        except OSError:
            backup = None
    try:
        os.replace(final, target)
    except OSError as exc:
        meta.update(reason="replace_failed", detail=str(exc)[:200])
        log(f"[LivePortrait] 覆盖失败：{exc}")
        return meta

    meta.update(
        ok=True,
        seconds=round(time.time() - t0, 2),
        frames_after=fin.get("frames"),
        size_after=[fin.get("width"), fin.get("height")],
        backup=str(backup) if backup else None,
        runner=parsed.get("seconds"),
    )
    try:
        target.with_suffix(".lp.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError:
        pass
    # 清理中间件
    for p in (silent, audio):
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass
    shutil.rmtree(lp_out_dir, ignore_errors=True)

    log(
        f"[LivePortrait] 完成 · {target.name} · {meta['frames_after']}帧 "
        f"{meta['size_after'][0]}x{meta['size_after'][1]} · 用时 {meta['seconds']}s · region={region}"
    )
    return meta


def _cli() -> int:
    """对已有成片补做精修：

        python -m app.video.liveportrait clips/SC01_01/clip.mp4 [更多...]
        python -m app.video.liveportrait --status
    """
    import sys

    argv = sys.argv[1:]
    if not argv or argv[0] in {"--status", "-s"}:
        print(json.dumps(liveportrait_status(), ensure_ascii=False, indent=2))
        return 0
    region = "eyes"
    cpu = False
    paths: list[str] = []
    i = 0
    while i < len(argv):
        if argv[i] == "--region" and i + 1 < len(argv):
            region = argv[i + 1]
            i += 2
            continue
        if argv[i] == "--cpu":
            cpu = True
            i += 1
            continue
        paths.append(argv[i])
        i += 1
    rc = 0
    for p in paths:
        meta = apply_liveportrait(p, region=region, cpu=cpu)
        print(json.dumps({"clip": p, **{k: meta.get(k) for k in ("ok", "reason", "seconds", "frames_after")}}, ensure_ascii=False))
        if not meta.get("ok"):
            rc = 1
    return rc


if __name__ == "__main__":
    raise SystemExit(_cli())

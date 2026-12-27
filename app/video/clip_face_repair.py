"""成片（H3 输出后）逐关键帧换脸：仅修脸够大/正面/轻侧的关键帧，小脸/侧脸跳过。

固化规则：
  - 只在 H3 批次结束后运行（内部走全局 GPU 锁，H3 占用时排队 waiting_for_gpu）；
  - 抽样关键帧扫脸：有效脸数 == cast 数、每张脸 face_height_ratio >= 0.18、|yaw| < 35°、
    且身份相似度 < 0.55（确实像换错/换不实）才修；
  - 小脸/侧脸/人数不符/已达标帧全部跳过并记录 skipped_reason，不硬换不重复扣算力；
  - 修复结果写回视频（保留原音轨），返回可直接写入 render_meta 的字段。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from app.video.reactor_gate import REACTOR_MAX_YAW_DEG, REACTOR_MIN_FACE_H_RATIO

DEFAULT_IDENTITY_FAIL_BELOW = 0.55


def select_repair_frames(
    scan: dict[str, Any],
    *,
    expected_faces: int = 1,
    identity_below: float = DEFAULT_IDENTITY_FAIL_BELOW,
    min_face_h_ratio: float = REACTOR_MIN_FACE_H_RATIO,
    max_yaw: float = REACTOR_MAX_YAW_DEG,
) -> dict[str, Any]:
    """纯函数：从扫脸结果里挑出需要且适合 ReActor 修复的关键帧。"""
    eligible: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for fr in scan.get("frames") or []:
        idx = fr.get("frame")
        t = fr.get("t")
        items = fr.get("items") or []
        n = len(items)
        if n == 0:
            skipped.append({"frame": idx, "t": t, "reason": "no_face"})
            continue
        if n != expected_faces:
            skipped.append({"frame": idx, "t": t, "reason": f"face_count_mismatch:{n}!={expected_faces}"})
            continue
        sims = [float(it["sim"]) for it in items if isinstance(it.get("sim"), (int, float))]
        if not sims:
            skipped.append({"frame": idx, "t": t, "reason": "identity_unchecked"})
            continue
        region_reasons: list[str] = []
        for it in items:
            h = float(it.get("face_height_ratio") or 0.0)
            yaw = it.get("yaw")
            if h < min_face_h_ratio:
                region_reasons.append(f"face_too_small:{h:.3f}")
            if isinstance(yaw, (int, float)) and abs(float(yaw)) >= max_yaw:
                region_reasons.append(f"face_profile:{abs(float(yaw)):.1f}")
        if region_reasons:
            skipped.append({"frame": idx, "t": t, "reason": ",".join(sorted(set(region_reasons)))})
            continue
        if min(sims) >= identity_below:
            skipped.append({"frame": idx, "t": t, "reason": "identity_already_ok"})
            continue
        eligible.append({"frame": idx, "t": t, "items": items, "min_sim": round(min(sims), 4)})
    skipped_counts: dict[str, int] = {}
    for s in skipped:
        key = str(s.get("reason") or "").split(":")[0]
        skipped_counts[key] = skipped_counts.get(key, 0) + 1
    return {
        "eligible": eligible,
        "skipped": skipped,
        "skipped_counts": skipped_counts,
        "sampled_frames": len(scan.get("frames") or []),
    }


def _has_audio(path: Path) -> bool:
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0", str(path)],
            capture_output=True,
            text=True,
            timeout=20,
        ).stdout.strip()
        return bool(out)
    except Exception:
        return False


def _extract_frames(video: Path, indices: tuple[int, ...], out_dir: Path) -> dict[int, Path]:
    import cv2  # type: ignore

    want = set(indices)
    cap = cv2.VideoCapture(str(video))
    out: dict[int, Path] = {}
    i = 0
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if i in want:
                p = out_dir / f"frame_{i:06d}.png"
                cv2.imwrite(str(p), frame)
                out[i] = p
            if len(out) >= len(want):
                break
            i += 1
    finally:
        cap.release()
    return out


def _rebuild_video(orig: Path, replacements: dict[int, Path], out_path: Path, *, crf: int = 17) -> dict[str, Any]:
    import cv2  # type: ignore

    cap = cv2.VideoCapture(str(orig))
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 24.0)
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1344)
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 768)
    tmp_noaudio = out_path.with_name(out_path.stem + ".vonly.mp4")
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "rawvideo", "-vcodec", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}", "-r", f"{fps:.6f}",
        "-i", "-",
        "-an", "-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-pix_fmt", "yuv420p",
        str(tmp_noaudio),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None
    img_cache: dict[int, Any] = {}
    i = 0
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if i in replacements:
                if i not in img_cache:
                    img_cache[i] = cv2.imread(str(replacements[i]))
                rep = img_cache[i]
                if rep is not None:
                    if rep.shape[1] != w or rep.shape[0] != h:
                        rep = cv2.resize(rep, (w, h), interpolation=cv2.INTER_LANCZOS4)
                    frame = rep
            proc.stdin.write(frame.tobytes())
            i += 1
    finally:
        cap.release()
        try:
            proc.stdin.close()
        except Exception:
            pass
        proc.wait()
    if not tmp_noaudio.is_file() or tmp_noaudio.stat().st_size < 1000:
        raise RuntimeError("ffmpeg 重编码失败")
    if _has_audio(orig):
        mux = subprocess.run(
            [
                "ffmpeg", "-y", "-loglevel", "error",
                "-i", str(tmp_noaudio), "-i", str(orig),
                "-map", "0:v:0", "-map", "1:a?", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest",
                str(out_path),
            ],
            capture_output=True, text=True,
        )
        if mux.returncode != 0 or not out_path.is_file():
            raise RuntimeError(f"ffmpeg 合音轨失败: {(mux.stderr or '')[-200:]}")
        tmp_noaudio.unlink(missing_ok=True)
    else:
        shutil.move(str(tmp_noaudio), str(out_path))
    return {"frames_written": i, "fps": round(fps, 3), "size": [w, h]}


def repair_clip_faces(
    video_path: str | Path,
    refs: list[dict[str, Any]],
    *,
    out_path: str | Path | None = None,
    expected_faces: int | None = None,
    sample_fps: float = 2.0,
    identity_below: float = DEFAULT_IDENTITY_FAIL_BELOW,
    min_face_h_ratio: float = REACTOR_MIN_FACE_H_RATIO,
    max_yaw: float = REACTOR_MAX_YAW_DEG,
    max_frames: int = 8,
    skip_if_meta: dict[str, Any] | None = None,
    timeout: float = 600.0,
) -> dict[str, Any]:
    """成片关键帧选择性 ReActor 修复（只在 H3 批次后调用；内部排队拿 GPU 锁）。

    refs: [{"name": "角色名/face_id", "path": "参考图路径"}, ...]
    """
    video = Path(video_path)
    out = Path(out_path) if out_path else video
    meta: dict[str, Any] = {
        "face_swap_stage": "post_clip",
        "reactor_status": "skipped",
        "skipped_reason": "",
        "sampled_frames": 0,
        "repaired_frames": [],
        "skipped_frames": [],
        "skipped_counts": {},
    }
    if not video.is_file():
        meta["skipped_reason"] = "video_missing"
        return meta
    # 不重复扣算力：已修过的成片直接跳过
    prev = skip_if_meta or {}
    if prev.get("face_swap_stage") == "post_clip_repaired":
        meta["reactor_status"] = "already_repaired"
        meta["skipped_reason"] = "already_repaired"
        meta["repaired_frames"] = list(prev.get("repaired_frames") or [])
        return meta

    clean_refs = [
        {"name": str(r.get("name") or Path(str(r.get("path"))).stem), "path": str(r.get("path"))}
        for r in (refs or [])
        if isinstance(r, dict) and r.get("path") and Path(str(r.get("path"))).is_file()
    ]
    if not clean_refs:
        meta["skipped_reason"] = "no_face_refs"
        return meta
    expected = int(expected_faces or len(clean_refs))
    from app.video.vision_guard import scan_video_faces

    scan = scan_video_faces(video, refs=clean_refs, sample_fps=sample_fps)
    if not scan.get("checked"):
        meta["skipped_reason"] = f"scan_unavailable:{scan.get('note') or ''}"[:160]
        return meta
    selection = select_repair_frames(
        scan,
        expected_faces=expected,
        identity_below=identity_below,
        min_face_h_ratio=min_face_h_ratio,
        max_yaw=max_yaw,
    )
    meta["sampled_frames"] = selection["sampled_frames"]
    meta["skipped_frames"] = selection["skipped"]
    meta["skipped_counts"] = selection["skipped_counts"]
    eligible = selection["eligible"][: max(1, int(max_frames))]
    if not eligible:
        meta["reactor_status"] = "skipped"
        meta["skipped_reason"] = ",".join(sorted(selection["skipped_counts"].keys())) or "no_eligible_frame"
        return meta

    from app.video.face_swap import swap_faces_in_image

    ref_by_name = {r["name"]: r["path"] for r in clean_refs}
    tmpdir = Path(tempfile.mkdtemp(prefix="clip_face_repair_"))
    repaired: list[dict[str, Any]] = []
    try:
        frame_paths = _extract_frames(video, tuple(int(e["frame"]) for e in eligible), tmpdir)
        replacements: dict[int, Path] = {}
        for e in eligible:
            idx = int(e["frame"])
            fp = frame_paths.get(idx)
            if fp is None:
                meta["skipped_frames"].append({"frame": idx, "t": e.get("t"), "reason": "frame_extract_failed"})
                continue
            swaps = []
            for face_i, it in enumerate(sorted(e["items"], key=lambda x: float(x.get("cx") or 0.0))):
                best = str(it.get("best_ref") or "")
                rp = ref_by_name.get(best) or ref_by_name.get(clean_refs[0]["name"])
                swaps.append({"ref_path": Path(rp), "input_faces_index": int(it.get("index", face_i)), "name": best or clean_refs[0]["name"]})
            res = swap_faces_in_image(
                fp,
                swaps=swaps,
                timeout=timeout,
                tag=f"cliprepair_f{idx}",
                gate=True,
                expected_faces=expected,
                swap_stage="post_clip",
                gpu_wait=True,
                min_face_h_ratio=min_face_h_ratio,
                max_yaw=max_yaw,
            )
            if res.get("ok"):
                replacements[idx] = fp
                repaired.append(
                    {
                        "frame": idx,
                        "t": e.get("t"),
                        "reactor_status": res.get("reactor_status"),
                        "skipped_reason": res.get("skipped_reason") or "",
                    }
                )
            else:
                meta["skipped_frames"].append(
                    {"frame": idx, "t": e.get("t"), "reason": str(res.get("skipped_reason") or res.get("error") or "swap_failed")}
                )
        if not replacements:
            meta["reactor_status"] = "skipped"
            meta["skipped_reason"] = "no_frame_swapped"
            return meta
        in_place = out.resolve() == video.resolve()
        work_out = out.with_name(out.stem + ".repaired.tmp.mp4") if in_place else out
        rebuild_info = _rebuild_video(video, replacements, work_out)
        if in_place:
            import os as _os

            _os.replace(work_out, out)
        meta.update(
            {
                "reactor_status": "repaired" if len(replacements) == len(eligible) else "partial",
                "skipped_reason": "" if len(replacements) == len(eligible) else "partial_frames_swapped",
                "face_swap_stage": "post_clip_repaired",
                "repaired_frames": repaired,
                "repaired_count": len(replacements),
                "video_rebuild": rebuild_info,
                "output": str(out),
            }
        )
        return meta
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def repair_meta_for_render(meta: dict[str, Any]) -> dict[str, Any]:
    """把成片修复结果裁剪成 render_meta 字段（保持结构稳定、不含绝对路径）。"""
    keys = ("face_swap_stage", "reactor_status", "skipped_reason", "repaired_frames", "skipped_frames", "skipped_counts", "sampled_frames", "repaired_count")
    return {k: meta[k] for k in keys if k in meta}


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="成片关键帧选择性换脸修复（H3 批次后运行）")
    ap.add_argument("video")
    ap.add_argument("--out", default="")
    ap.add_argument("--ref", action="append", default=[], help="name=path，可重复")
    ap.add_argument("--expected-faces", type=int, default=0)
    ap.add_argument("--sample-fps", type=float, default=2.0)
    ap.add_argument("--max-frames", type=int, default=8)
    args = ap.parse_args()
    refs = []
    for item in args.ref:
        if "=" in item:
            n, p = item.split("=", 1)
            refs.append({"name": n, "path": p})
    res = repair_clip_faces(
        args.video,
        refs,
        out_path=args.out or None,
        expected_faces=args.expected_faces or None,
        sample_fps=args.sample_fps,
        max_frames=args.max_frames,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))

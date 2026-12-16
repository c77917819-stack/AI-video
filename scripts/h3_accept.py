#!/usr/bin/env python3
"""H3 成片验收：三个硬指标，全过才算「这个人真的在说这句台词」。

为什么需要脚本而不是肉眼看
--------------------------
这一轮排查里踩过的坑，全都是「肉眼觉得还行、指标一算就是废片」：

  * 量化版出了整片噪声，肉眼看缩略图只是「有点糊」，但低频能量只有 7%、
    人脸检测 0 张 —— 是纯噪点。
  * 8 步全精度版看着像个人，但 ArcFace 跟首帧相似度只有 0.18 —— 那是
    另一个陌生人，不是角色。
  * 12/11 那份被当成成功样例的片子，人脸检测 0 张，此前的「口型同步」
    判定是模糊区域上的假阳性。

所以验收必须量化。三条判定：

1. 身份 identity —— 输出人脸与首帧人脸 ArcFace 余弦相似度
   同一个人通常 > 0.40；< 0.20 基本可以断定是另一个陌生人。

2. 构图 framing —— 人脸框高度占画面高度的比例
   特写应 > 25%；12% 那种就是「远景小人」，台词口型根本看不清。

3. 口型 lipsync —— 用关键点跟踪嘴部（scripts/h3_lipsync_mouth.py）
   嘴部帧间变化要明显强于额头（> 1.2x），且与声音包络的同步要显著：
   把音频在时间上随机平移造零分布，真实相关性需高出 2 个标准差（z > 2）。

用法：
  python scripts/h3_accept.py out.mp4 --ref storyboard.png
输出 JSON；ok=true 表示三项全过。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 判定阈值。定得偏严是有意的：宁可判不合格回去重跑，也不要放废片进合片。
IDENTITY_MIN = 0.40
IDENTITY_REJECT = 0.20
FACE_HEIGHT_MIN = 0.25
MOUTH_VS_CONTROL_MIN = 1.20
LIPSYNC_Z_MIN = 2.0  # 嘴动 vs 声音包络相对「随机平移零分布」的标准差倍数


def _face_tools():
    """把 ComfyUI 里已装好的 insightface 借来用，避免再下一份模型。"""
    try:
        import logging

        import cv2
        import numpy as np

        sys.path.insert(0, "/data5/ComfyUI")
        logging.disable(logging.CRITICAL)
        from insightface.app import FaceAnalysis

        app = FaceAnalysis(
            name="buffalo_l",
            root="/data5/ComfyUI/models/insightface",
            providers=["CPUExecutionProvider"],
        )
        app.prepare(ctx_id=-1, det_size=(1024, 1024))
        return app, cv2, np
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"insightface 不可用：{exc}") from None


def _biggest_face(app, bgr):
    faces = app.get(bgr)
    if not faces:
        return None
    return max(faces, key=lambda f: (f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1]))


def identity_and_framing(video: Path, ref: Path, *, sample: int = 5) -> dict:
    app, cv2, np = _face_tools()

    ref_img = cv2.imread(str(ref))
    if ref_img is None:
        raise RuntimeError(f"读不到参考图：{ref}")
    ref_face = _biggest_face(app, ref_img)
    if ref_face is None:
        raise RuntimeError("参考图里没检出人脸，无法比对身份")

    # 抽几帧分布在全片，避免只抽到一帧恰好糊掉/恰好清楚
    fps = 24.0
    dur = float(
        subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(video)],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
    )
    times = [dur * (i + 1) / (sample + 1) for i in range(sample)]

    sims: list[float] = []
    ratios: list[float] = []
    for t in times:
        png = Path(f"/tmp/_acc_{video.stem}_{int(t*100)}.png")
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", str(video),
             "-frames:v", "1", str(png)],
            check=True,
        )
        img = cv2.imread(str(png))
        face = _biggest_face(app, img) if img is not None else None
        if face is None:
            continue
        sims.append(float(np.dot(ref_face.normed_embedding, face.normed_embedding)))
        ratios.append(float(face.bbox[3] - face.bbox[1]) / img.shape[0])

    return {
        "frames_sampled": sample,
        "frames_with_face": len(sims),
        "identity_max": round(max(sims), 3) if sims else 0.0,
        "identity_mean": round(sum(sims) / len(sims), 3) if sims else 0.0,
        "face_height_ratio": round(max(ratios), 3) if ratios else 0.0,
    }


def lipsync(video: Path) -> dict:
    """调用关键点跟踪版口型检测（嘴框跟着脸走，不再用固定网格）。"""
    out = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "h3_lipsync_mouth.py"), str(video), "--fps", "24"],
        capture_output=True, text=True,
    )
    try:
        data = json.loads(out.stdout)
    except json.JSONDecodeError:
        return {"ok": False, "error": (out.stdout or out.stderr)[:300]}
    return {
        "ok": bool(data.get("ok")),
        "mouth_vs_forehead": round(float(data.get("mouth_vs_forehead") or 0), 2),
        "motion_corr": round(float(data.get("motion_corr") or 0), 3),
        "motion_lag": data.get("motion_lag"),
        "z_vs_null": round(float(data.get("z_vs_null") or 0), 2),
        "null_percentile": data.get("null_percentile"),
        "verdict": data.get("verdict"),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--ref", required=True, help="首帧/角色参考图，用于身份比对")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    video = Path(args.video)
    if not video.is_file():
        print(json.dumps({"ok": False, "error": f"视频不存在：{video}"}, ensure_ascii=False, indent=2))
        return 2

    idf = identity_and_framing(video, Path(args.ref))
    lip = lipsync(video)

    reasons: list[str] = []
    if idf["frames_with_face"] == 0:
        reasons.append("整片没有一帧检出人脸")
    else:
        if idf["identity_max"] < IDENTITY_REJECT:
            reasons.append(
                f"人脸不是首帧那个人（相似度 {idf['identity_max']} < {IDENTITY_REJECT}）"
            )
        elif idf["identity_max"] < IDENTITY_MIN:
            reasons.append(
                f"人脸身份不稳（相似度 {idf['identity_max']} < {IDENTITY_MIN}）"
            )
        if idf["face_height_ratio"] < FACE_HEIGHT_MIN:
            reasons.append(
                f"构图太远（人脸占屏高 {idf['face_height_ratio']*100:.0f}% < {FACE_HEIGHT_MIN*100:.0f}%）"
            )
    if not lip.get("ok", False):
        reasons.append("口型未达同步标准：见 lipsync 明细")
    if lip.get("mouth_vs_forehead", 0) < MOUTH_VS_CONTROL_MIN:
        reasons.append(f"嘴部动作不够突出（相对额头 {lip['mouth_vs_forehead']}x）")
    if lip.get("z_vs_null", 0) < LIPSYNC_Z_MIN:
        reasons.append(
            f"嘴动与声音不同步（z={lip['z_vs_null']} < {LIPSYNC_Z_MIN}，"
            f"随机分布百分位 {lip.get('null_percentile')}%）"
        )

    result = {
        "ok": not reasons,
        "video": str(video),
        "identity": idf,
        "lipsync": lip,
        "thresholds": {
            "identity_min": IDENTITY_MIN,
            "face_height_min": FACE_HEIGHT_MIN,
            "mouth_vs_forehead_min": MOUTH_VS_CONTROL_MIN,
            "lipsync_z_min": LIPSYNC_Z_MIN,
        },
        "reasons": reasons,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

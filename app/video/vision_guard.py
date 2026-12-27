"""首帧/参考图画面硬闸：双脸/叠脸重影/乱码文字检测 + 正脸母版裁切。

为什么用子进程：
- 面板运行在 .venv（只有纯 Python + fastapi），没有 PIL / numpy / cv2 / insightface；
- 画面检测与裁切依赖 /data5/ai-video-torch26 里的 PIL / OpenCV / insightface；
- 所以本模块在 .venv 里只做调度，把实际检测交给 vision python 子进程。

检测项：
1. 人脸数量 > 预期（默认 1 人）→ duplicate_face（双脸套娃）
2. 多张脸 bbox 大面积重叠，或 meta 标记过 alpha 合成 → ghosting（半透明叠脸/重影）
3. 高频小连通域 + 蓝色发光 UI 像素/文字行状矩形 → garbled_text（数字 UI 乱码）
4. 参考图准备：取最大正脸 bbox 裁成干净单人正脸母版（768x768），源母版不改。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

VISION_PYTHON_CANDIDATES = (
    os.environ.get("AI_VIDEO_VISION_PYTHON") or "",
    "/data5/ai-video-torch26/bin/python",
    "/data4/data2_backup/ai-video-torch26/bin/python",
)

PROBE_SENTINEL = "VISION_GUARD_JSON:"


def guard_enabled() -> bool:
    return str(os.environ.get("AI_VIDEO_VISION_GUARD", "1")).strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }


def _has_vision_deps(py: str | Path) -> bool:
    try:
        r = subprocess.run(
            [
                str(py),
                "-c",
                "import PIL, numpy, cv2; print('ok')",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        return r.returncode == 0 and "ok" in (r.stdout or "")
    except Exception:
        return False


def _vision_python() -> str | None:
    for cand in (sys.executable, *VISION_PYTHON_CANDIDATES):
        if not cand:
            continue
        p = Path(cand)
        if not p.is_file():
            continue
        if _has_vision_deps(p):
            return str(p)
    return None


def _call_vision(mode: str, payload: dict[str, Any], timeout: float = 120.0) -> dict[str, Any]:
    py = _vision_python()
    if not py:
        return {"checked": False, "ok": True, "note": "vision_python_unavailable", "reasons": []}
    cmd = [py, str(Path(__file__).resolve()), "--mode", mode, "--payload", json.dumps(payload)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        out = (r.stdout or "").strip().splitlines()
        for line in reversed(out):
            if line.startswith(PROBE_SENTINEL):
                return json.loads(line[len(PROBE_SENTINEL) :])
        return {
            "checked": False,
            "ok": True,
            "note": f"vision_no_output:rc={r.returncode}:{(r.stderr or '')[-200:]}",
            "reasons": [],
        }
    except Exception as exc:
        return {
            "checked": False,
            "ok": True,
            "note": f"vision_call_failed:{type(exc).__name__}:{str(exc)[:160]}",
            "reasons": [],
        }


# ───────────────────────── 本地执行（vision python 内） ─────────────────────────

def _significant_faces(faces: list[dict[str, Any]], w: int, h: int) -> list[dict[str, Any]]:
    """过滤低置信度/出画/极小的背景假阳性脸。

    InsightFace 在 0.25 阈值 + 2x 上采样下会把远处树影/衣领/半截脸当成人脸；
    多人和单人镜头里这些都不是 cast 角色，不能算作 duplicate_face 或身份对比对象。
    规则：置信度 >=0.48、中心在画面内、bbox >=65% 在画面内、脸高 >=2.5% 画面高，
    且相对最大脸不小于 1/4（真正同框角色/双脸套娃大小相近）。
    """
    out: list[dict[str, Any]] = []
    for f in faces or []:
        try:
            x1, y1, x2, y2 = [float(v) for v in f.get("bbox")[:4]]
        except Exception:
            continue
        bw, bh = x2 - x1, y2 - y1
        if bw <= 0 or bh <= 0:
            continue
        if float(f.get("score") or 0.0) < 0.48:
            continue
        cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        if not (0.0 <= cx <= w and 0.0 <= cy <= h):
            continue
        ix = max(0.0, min(float(w), x2) - max(0.0, x1))
        iy = max(0.0, min(float(h), y2) - max(0.0, y1))
        if ix * iy < 0.65 * bw * bh:
            continue
        if bh < 0.025 * h:
            continue
        out.append(f)
    if len(out) <= 1:
        return out
    max_h = max(float(f["bbox"][3]) - float(f["bbox"][1]) for f in out)
    return [f for f in out if (float(f["bbox"][3]) - float(f["bbox"][1])) >= 0.25 * max_h]


def _detect_faces_local(img, *, use_insight: bool = True):
    """返回 [{'bbox': (x1,y1,x2,y2), 'score': float, 'frontal': float}]。"""
    h, w = img.shape[:2]
    faces: list[dict[str, Any]] = []
    if use_insight:
        def _collect(det_size: int, img_in):
            from insightface.app import FaceAnalysis  # type: ignore

            app = FaceAnalysis(name="buffalo_l", providers=["CPUExecutionProvider"])
            app.prepare(ctx_id=-1, det_size=(det_size, det_size))
            found: list[dict[str, Any]] = []
            for f in app.get(img_in) or []:
                bbox = [float(x) for x in f.bbox[:4]]
                frontal = 0.5
                try:
                    pose = getattr(f, "pose", None)
                    if pose is not None and len(pose) >= 3:
                        yaw = abs(float(pose[1]))
                        frontal = max(0.0, 1.0 - yaw / 70.0)
                except Exception:
                    pass
                found.append(
                    {
                        "bbox": bbox,
                        "score": float(getattr(f, "det_score", 0.0) or 0.0),
                        "frontal": float(frontal),
                        "detector": "insightface",
                    }
                )
            return found

        try:
            # 先按 640 标准检测；老人（深皱纹/灰白头发）与儿童在默认 0.5 阈值下偶发漏检，
            # 用 0.25 检测阈值 + 2x 上采样兜底，避免把正常定妆误判为 face_count=0。
            from insightface.app import FaceAnalysis  # type: ignore

            app = FaceAnalysis(name="buffalo_l", providers=["CPUExecutionProvider"])
            app.prepare(ctx_id=-1, det_size=(640, 640))
            try:
                app.det_model.det_thresh = 0.25
            except Exception:
                pass
            for scale in (1.0, 2.0):
                src_img = img
                if scale != 1.0:
                    src_img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
                try:
                    hit = []
                    for f in app.get(src_img) or []:
                        bbox = [float(x) for x in f.bbox[:4]]
                        if scale != 1.0:
                            bbox = [round(v / scale, 1) for v in bbox]
                        frontal = 0.5
                        yaw_v = None
                        try:
                            pose = getattr(f, "pose", None)
                            if pose is not None and len(pose) >= 3:
                                yaw_v = float(pose[1])
                                yaw = abs(yaw_v)
                                frontal = max(0.0, 1.0 - yaw / 70.0)
                        except Exception:
                            pass
                        hit.append(
                            {
                                "bbox": bbox,
                                "score": float(getattr(f, "det_score", 0.0) or 0.0),
                                "frontal": float(frontal),
                                "yaw": yaw_v,
                                "detector": "insightface",
                            }
                        )
                    if hit:
                        return _significant_faces(hit, img.shape[1], img.shape[0])
                except Exception:
                    continue
            return _significant_faces(faces, img.shape[1], img.shape[0])
        except Exception:
            pass
    # fallback: OpenCV Haar
    try:
        import cv2  # type: ignore

        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        cascade_path = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
        cascade = cv2.CascadeClassifier(str(cascade_path))
        found = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=4, minSize=(40, 40))
        for (x, y, fw, fh) in found or []:
            faces.append(
                {
                    "bbox": [float(x), float(y), float(x + fw), float(y + fh)],
                    "score": 0.5,
                    "frontal": 0.5,
                    "yaw": None,
                    "detector": "haar",
                }
            )
    except Exception:
        pass
    return _significant_faces(faces, img.shape[1], img.shape[0])


def _probe_local(payload: dict[str, Any]) -> dict[str, Any]:
    import cv2  # type: ignore
    import numpy as np  # type: ignore

    image_path = str(payload.get("image") or "")
    expected = int(payload.get("expected_faces") or 1)
    alpha_composited = bool(payload.get("alpha_composited"))
    garbled_tolerant = bool(payload.get("garbled_tolerant"))
    scene_hint = str(payload.get("scene_hint") or "")
    water_scene = bool(
        re.search(
            r"(?i)\b(?:river|stream|lake|sea|ocean|beach|pond|water|ripple|wave|wading)\b|[河江湖海水溪塘]",
            scene_hint,
        )
    )
    try:
        img = cv2.imread(image_path)
    except Exception as exc:
        img = None
        read_err = str(exc)[:120]
    else:
        read_err = ""
    if img is None:
        return {
            "checked": False,
            "ok": True,
            "reasons": [],
            "note": f"image_unreadable:{read_err}",
        }
    h, w = img.shape[:2]
    faces = _detect_faces_local(img)
    boxes = [f["bbox"] for f in faces]
    n_faces = len(faces)

    # 重叠/重影：两张脸 bbox 大量重叠（套娃/半透明叠脸）
    max_overlap = 0.0
    for i in range(n_faces):
        for j in range(i + 1, n_faces):
            a, b = boxes[i], boxes[j]
            ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
            ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
            inter = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
            area_a = max(1.0, (a[2] - a[0]) * (a[3] - a[1]))
            area_b = max(1.0, (b[2] - b[0]) * (b[3] - b[1]))
            max_overlap = max(max_overlap, inter / min(area_a, area_b))

    # 文字/UI 乱码启发式
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 100, 180)
    ker = cv2.getStructuringElement(cv2.MORPH_RECT, (15, 3))
    closed = cv2.dilate(edges, ker)
    cnts, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    text_lines = 0
    line_px = 0
    strong_lines = 0
    strong_px = 0
    for c in cnts:
        x, y, ww, hh = cv2.boundingRect(c)
        if 8 <= hh <= max(12, int(h * 0.09)) and 2.2 <= ww / max(1, hh) <= 30 and ww >= 20:
            sub = edges[y : y + hh, x : x + ww]
            fill = float((sub > 0).mean()) if sub.size else 0.0
            if fill > 0.12:
                text_lines += 1
                line_px += ww * hh
                # 强文字行：高度/宽度足够且边缘密，排除树叶/瓦片/电线等 10px 级自然纹理
                if hh >= 14 and ww >= 30 and fill > 0.15:
                    strong_lines += 1
                    strong_px += ww * hh
    line_ratio = float(line_px) / float(w * h)
    strong_ratio = float(strong_px) / float(w * h)
    n, _labels, stats, _cent = cv2.connectedComponentsWithStats(edges, 8)
    small = 0
    for i in range(1, n):
        area = int(stats[i, 4])
        width_i = int(stats[i, 2])
        height_i = int(stats[i, 3])
        if (
            4 <= area <= 300
            and height_i <= max(8, int(h * 0.03))
            and width_i <= max(40, int(w * 0.25))
            and height_i >= 2
            and width_i >= 2
        ):
            small += 1
    small_density = float(small) / max(0.01, (w * h) / 1e6)
    b = img[:, :, 0].astype(np.float32)
    g = img[:, :, 1].astype(np.float32)
    r = img[:, :, 2].astype(np.float32)
    blue = (b > 150) & ((b - r) > 60) & ((b - g) > 25)
    blue_ui_ratio = float(blue.mean())
    # 蓝色数字/UI 碎字形：在蓝色掩码里找大量细碎高亮连通域（时钟/百分比/界面常见）
    blue_glyphs = 0
    try:
        bmask = (blue.astype(np.uint8)) * 255
        bn, _bl, bstats, _bc = cv2.connectedComponentsWithStats(bmask, 8)
        for i in range(1, bn):
            area = int(bstats[i, 4])
            wi = int(bstats[i, 2])
            hi = int(bstats[i, 3])
            if (
                3 <= area <= 260
                and 2 <= hi <= max(10, int(h * 0.08))
                and 2 <= wi <= max(48, int(w * 0.22))
            ):
                blue_glyphs += 1
    except Exception:
        pass

    reasons: list[str] = []
    notes: list[str] = []
    exp_n = max(1, int(expected))
    # 群像/多人镜头（>=2 人）：写实场景里背景偶尔多出 1-2 个路人小孩属正常，
    # 不再一刀切按「多一张脸」直接打回；是否串脸/双胞胎交给身份闸（同一参考被两张脸高分命中才判 twin）。
    _crowd_ok = exp_n >= 2 and n_faces > exp_n and (n_faces - exp_n) <= max(2, exp_n)
    if n_faces > exp_n and not _crowd_ok:
        reasons.append("duplicate_face")
        notes.append(f"检测到 {n_faces} 张脸（预期 {exp_n}）")
    elif _crowd_ok:
        notes.append(f"检测到 {n_faces} 张脸（预期 {exp_n}，多人场景按群像放行，由身份闸防串脸）")
    if max_overlap > 0.15 and n_faces >= 2:
        reasons.append("ghosting")
        notes.append(f"两张脸重叠度 {max_overlap:.2f}")
    if alpha_composited:
        reasons.append("ghosting")
        notes.append("检测到 alpha 背景合成标记（会造成半透明叠脸重影）")
    if garbled_tolerant:
        # 线上图片兜底（MiniMax-H3-Image 写实场景）草木/远山/天空/衣服噪点会产出大量细碎连通域，
        # 用更保守的「明显文字/UI」判据，避免把自然纹理误杀成乱码。
        garbled = (
            (strong_lines >= 4 and strong_ratio > 0.002)
            or line_ratio > 0.02
            or (small_density > 3500 and strong_lines >= 4)
        )
    else:
        # 本地 Flux 写实场景里，瓦片/栅栏/树枝/草木会产生 10px 级细碎横向边缘，
        # 旧启发式把这些误判成「文字行」导致大量好图被打回并浪费 API 兜底。
        # 统一改用「强文字行」(高>=14px、宽>=30px、边缘密>0.15) 作为判据，
        # 真实字幕/UI 仍会被拦下（弱纹理行不再触发）。
        garbled = (
            (strong_lines >= 4 and strong_ratio > 0.002)
            or line_ratio > 0.02
            or (small_density > 3500 and strong_lines >= 4)
        )
    # 水面反光/波纹会自然产生大量横向细碎边缘和蓝色碎片，天然场景下不当作乱码 UI；
    # 仅跳过乱码启发式，双脸/叠脸（duplicate_face/ghosting）检查保持不变。
    if water_scene:
        garbled = False
    if garbled:
        reasons.append("garbled_text")
        notes.append(
            f"文字/UI 疑似乱码（文字行 {text_lines}、行占比 {line_ratio:.3f}、"
            f"蓝色 UI {blue_ui_ratio:.3f}、蓝色碎字形 {blue_glyphs}、细碎连通域 {small_density:.0f}）"
        )
    # 去重原因保序
    reasons = list(dict.fromkeys(reasons))
    return {
        "checked": True,
        "ok": not reasons,
        "reasons": reasons,
        "notes": "；".join(notes),
        "faces": n_faces,
        "expected_faces": max(1, expected),
        "face_boxes": [[round(v, 1) for v in bx] for bx in boxes],
        "max_face_overlap": round(max_overlap, 3),
        "metrics": {
            "text_lines": text_lines,
            "strong_text_lines": strong_lines,
            "strong_text_line_ratio": round(strong_ratio, 4),
            "text_line_ratio": round(line_ratio, 4),
            "small_component_density": round(small_density, 1),
            "blue_ui_ratio": round(blue_ui_ratio, 4),
            "blue_glyphs": int(blue_glyphs),
        },
        "method": "insightface+cv2" if any(f.get("detector") == "insightface" for f in faces) else "haar+cv2",
        "size": [w, h],
    }


def _identity_local(payload: dict[str, Any]) -> dict[str, Any]:
    """InsightFace 身份闸：首帧人脸 vs 定妆参考图，cosine 阈值默认 0.55。"""
    import itertools

    import cv2  # type: ignore
    import numpy as np  # type: ignore

    image_path = str(payload.get("image") or "")
    refs = [r for r in (payload.get("refs") or []) if isinstance(r, dict) and r.get("path")]
    threshold = float(payload.get("threshold") or 0.55)
    try:
        img = cv2.imread(image_path)
    except Exception:
        img = None
    if img is None:
        return {"checked": False, "ok": True, "reasons": [], "note": "image_unreadable"}
    try:
        from insightface.app import FaceAnalysis  # type: ignore

        app = FaceAnalysis(name="buffalo_l", providers=["CPUExecutionProvider"])
        app.prepare(ctx_id=-1, det_size=(640, 640))
        try:
            app.det_model.det_thresh = 0.25
        except Exception:
            pass
    except Exception as exc:
        return {"checked": False, "ok": True, "reasons": [], "note": f"insightface_unavailable:{type(exc).__name__}"}

    def _emb(im):
        try:
            found = app.get(im) or []
        except Exception:
            return None, []
        if not found:
            return None, []
        best = max(found, key=lambda x: (x.bbox[2] - x.bbox[0]) * (x.bbox[3] - x.bbox[1]))
        e = getattr(best, "normed_embedding", None)
        if e is None:
            e = getattr(best, "embedding", None)
        if e is None:
            return None, found
        e = np.asarray(e, dtype=np.float32)
        return e / (float(np.linalg.norm(e)) + 1e-8), found

    ref_embs: list[tuple[str, np.ndarray]] = []
    for r in refs:
        rim = cv2.imread(str(r.get("path")))
        if rim is None:
            continue
        re_, _rf = _emb(rim)
        if re_ is not None:
            ref_embs.append((str(r.get("name") or Path(str(r.get("path"))).stem), re_))
    if not ref_embs:
        return {"checked": False, "ok": True, "reasons": [], "note": "no_ref_embedding"}

    faces = []
    h, w = img.shape[:2]
    try:
        raw_faces = app.get(img) or []
    except Exception:
        raw_faces = []
    cands = []
    for f in sorted(raw_faces, key=lambda x: float(x.bbox[0])):
        e = getattr(f, "normed_embedding", None)
        if e is None:
            e = getattr(f, "embedding", None)
        if e is None:
            continue
        e = np.asarray(e, dtype=np.float32)
        e = e / (float(np.linalg.norm(e)) + 1e-8)
        sims = {name: round(float(e @ re_), 4) for name, re_ in ref_embs}
        cands.append(
            {
                "bbox": [round(float(v), 1) for v in f.bbox[:4]],
                "score": float(getattr(f, "det_score", 0.0) or 0.0),
                "sims": sims,
            }
        )
    faces = _significant_faces(cands, w, h)
    if not faces:
        return {
            "checked": True,
            "ok": False,
            "reasons": ["identity_no_face"],
            "faces": 0,
            "threshold": threshold,
            "min_score": 0.0,
            "mean_score": 0.0,
            "note": "首帧未检出人脸，无法确认身份",
        }

    names = [n for n, _ in ref_embs]
    reasons: list[str] = []
    assigned: list[dict[str, Any]] = []
    unmatched = 0
    if len(faces) == len(names):
        # 左到右一一对应：用排列取「最差一张脸相似度最高」的分配，避免把两人配到同一参考
        best_perm = None
        best_key = None
        for perm in itertools.permutations(range(len(names))):
            scores = [float(faces[i]["sims"][names[perm[i]]]) for i in range(len(faces))]
            key = (min(scores), sum(scores))
            if best_key is None or key > best_key:
                best_key = key
                best_perm = perm
        for i, fi in enumerate(faces):
            nm = names[best_perm[i]]
            assigned.append(
                {
                    "face_index": i,
                    "bbox": fi["bbox"],
                    "face_height_ratio": round((fi["bbox"][3] - fi["bbox"][1]) / max(1, h), 4),
                    "ref": nm,
                    "sim": round(float(fi["sims"][nm]), 4),
                    "sims": fi["sims"],
                }
            )
        scores = [a["sim"] for a in assigned]
        unmatched = 0
    elif len(names) >= 3 and len(faces) == len(names) - 1 and len(faces) >= 2:
        # 群像多人：Flux 少画 1 人但其余角色身份都能唯一匹配时按「有一人未入画/被遮挡」放行，
        # 避免为一张少一人的本地好图反复重绘并消耗线上 API。
        best = None
        for name_sub in itertools.combinations(range(len(names)), len(faces)):
            for perm in itertools.permutations(range(len(faces))):
                sc = [float(faces[i]["sims"][names[name_sub[perm[i]]]]) for i in range(len(faces))]
                key = (min(sc), sum(sc))
                if best is None or key > best[0]:
                    best = (key, name_sub, perm)
        _key, name_sub, perm = best
        for i, fi in enumerate(faces):
            nm = names[name_sub[perm[i]]]
            assigned.append(
                {
                    "face_index": i,
                    "bbox": fi["bbox"],
                    "face_height_ratio": round((fi["bbox"][3] - fi["bbox"][1]) / max(1, h), 4),
                    "ref": nm,
                    "sim": round(float(fi["sims"][nm]), 4),
                    "sims": fi["sims"],
                }
            )
        scores = [a["sim"] for a in assigned]
        unmatched = 1
        reasons = []
    elif len(faces) > len(names) and len(names) >= 2 and (len(faces) - len(names)) <= max(2, len(names)):
        # 群像多人：多出 1-2 张背景脸时，为每个 cast 找唯一一张最匹配的脸；
        # 只有「多出来的脸也能高分命中某位 cast（cos>=阈值）」才判双胞胎串脸。
        best = None
        for idxs in itertools.combinations(range(len(faces)), len(names)):
            for perm in itertools.permutations(range(len(names))):
                sc = [float(faces[idxs[i]]["sims"][names[perm[i]]]) for i in range(len(names))]
                key = (min(sc), sum(sc))
                if best is None or key > best[0]:
                    best = (key, idxs, perm)
        _key, idxs, perm = best
        used = set(idxs)
        for i, fi_idx in enumerate(idxs):
            fi = faces[fi_idx]
            nm = names[perm[i]]
            assigned.append(
                {
                    "face_index": fi_idx,
                    "bbox": fi["bbox"],
                    "face_height_ratio": round((fi["bbox"][3] - fi["bbox"][1]) / max(1, h), 4),
                    "ref": nm,
                    "sim": round(float(fi["sims"][nm]), 4),
                    "sims": fi["sims"],
                }
            )
        scores = [a["sim"] for a in assigned]
        unmatched = len(faces) - len(names)
        extras = [faces[i] for i in range(len(faces)) if i not in used]
        for fi in extras:
            best_ref = max(fi["sims"], key=lambda k: fi["sims"][k])
            if float(fi["sims"][best_ref]) >= threshold:
                reasons.append("twin_faces")
                break
    else:
        # 数量不一致：缺人，或单人/双人镜头多脸
        for i, fi in enumerate(faces):
            nm = max(fi["sims"], key=lambda k: fi["sims"][k])
            assigned.append(
                {
                    "face_index": i,
                    "bbox": fi["bbox"],
                    "face_height_ratio": round((fi["bbox"][3] - fi["bbox"][1]) / max(1, h), 4),
                    "ref": nm,
                    "sim": round(float(fi["sims"][nm]), 4),
                    "sims": fi["sims"],
                }
            )
        scores = [a["sim"] for a in assigned]
        unmatched = abs(len(faces) - len(names))
        reasons = ["face_count_mismatch"]
        if len(faces) > len(names) and len({a["ref"] for a in assigned}) <= len(names):
            reasons.append("twin_faces")

    min_score = float(min(scores)) if scores else 0.0
    mean_score = float(sum(scores) / len(scores)) if scores else 0.0
    if min_score < threshold:
        reasons.append("identity_low")
    reasons = list(dict.fromkeys(reasons))
    return {
        "checked": True,
        "ok": not reasons,
        "reasons": reasons,
        "faces": len(faces),
        "expected_faces": len(names),
        "unmatched_faces": unmatched,
        "threshold": threshold,
        "min_score": round(min_score, 4),
        "mean_score": round(mean_score, 4),
        "assigned": assigned,
    }


def _faces_local(payload: dict[str, Any]) -> dict[str, Any]:
    """ReActor 前检脸：返回画面中人脸（左→右）的 bbox、脸高占比、yaw。"""
    import cv2  # type: ignore

    image_path = str(payload.get("image") or "")
    img = None
    try:
        img = cv2.imread(image_path)
    except Exception:
        img = None
    if img is None:
        return {"checked": False, "ok": True, "reasons": [], "note": "image_unreadable", "faces": 0, "items": []}
    h, w = img.shape[:2]
    raw = _detect_faces_local(img)
    items = []
    for f in raw:
        bbox = [float(v) for v in f.get("bbox", [0, 0, 0, 0])[:4]]
        bh = max(0.0, bbox[3] - bbox[1])
        items.append(
            {
                "bbox": [round(v, 1) for v in bbox],
                "cx": round((bbox[0] + bbox[2]) / 2.0, 1),
                "face_height_ratio": round(bh / max(1, h), 4),
                "score": round(float(f.get("score") or 0.0), 4),
                "yaw": (round(float(f["yaw"]), 2) if isinstance(f.get("yaw"), (int, float)) else None),
                "frontal": round(float(f.get("frontal") or 0.0), 3),
                "detector": f.get("detector") or "",
            }
        )
    items.sort(key=lambda x: x["cx"])
    for i, it in enumerate(items):
        it["index"] = i
    return {"checked": True, "ok": True, "faces": len(items), "items": items, "size": [w, h]}


def _video_scan_local(payload: dict[str, Any]) -> dict[str, Any]:
    """成片抽关键帧扫脸：按 sample_fps 抽帧，返回每帧人脸尺寸/朝向/身份相似度。"""
    import cv2  # type: ignore
    import numpy as np  # type: ignore

    video_path = str(payload.get("video") or "")
    sample_fps = float(payload.get("sample_fps") or 2.0)
    refs = [r for r in (payload.get("refs") or []) if isinstance(r, dict) and r.get("path")]
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        return {"checked": False, "ok": True, "note": "video_unreadable", "frames": []}
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 24.0)
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    step = max(1, int(round(fps / max(0.1, sample_fps))))
    try:
        from insightface.app import FaceAnalysis  # type: ignore

        app = FaceAnalysis(name="buffalo_l", providers=["CPUExecutionProvider"])
        app.prepare(ctx_id=-1, det_size=(640, 640))
        try:
            app.det_model.det_thresh = 0.25
        except Exception:
            pass
    except Exception as exc:
        cap.release()
        return {"checked": False, "ok": True, "note": f"insightface_unavailable:{type(exc).__name__}", "frames": []}

    ref_embs: list[tuple[str, np.ndarray]] = []
    for r in refs:
        rim = cv2.imread(str(r.get("path")))
        if rim is None:
            continue
        found = app.get(rim) or []
        if not found:
            continue
        best = max(found, key=lambda x: (x.bbox[2] - x.bbox[0]) * (x.bbox[3] - x.bbox[1]))
        e = getattr(best, "normed_embedding", None)
        if e is None:
            e = getattr(best, "embedding", None)
        if e is None:
            continue
        e = np.asarray(e, dtype=np.float32)
        ref_embs.append((str(r.get("name") or Path(str(r.get("path"))).stem), e / (float(np.linalg.norm(e)) + 1e-8)))

    frames: list[dict[str, Any]] = []
    idx = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        if idx % step == 0:
            h, w = frame.shape[:2]
            found = app.get(frame) or []
            items = []
            for f in found:
                bbox = [float(v) for v in f.bbox[:4]]
                bh = max(0.0, bbox[3] - bbox[1])
                yaw_v = None
                try:
                    pose = getattr(f, "pose", None)
                    if pose is not None and len(pose) >= 3:
                        yaw_v = float(pose[1])
                except Exception:
                    pass
                e = getattr(f, "normed_embedding", None)
                if e is None:
                    e = getattr(f, "embedding", None)
                sims = {}
                if e is not None and ref_embs:
                    e = np.asarray(e, dtype=np.float32)
                    e = e / (float(np.linalg.norm(e)) + 1e-8)
                    sims = {n: round(float(e @ re_), 4) for n, re_ in ref_embs}
                best_ref = max(sims, key=lambda k: sims[k]) if sims else ""
                items.append(
                    {
                        "bbox": [round(v, 1) for v in bbox],
                        "cx": round((bbox[0] + bbox[2]) / 2.0, 1),
                        "face_height_ratio": round(bh / max(1, h), 4),
                        "yaw": (round(yaw_v, 2) if yaw_v is not None else None),
                        "score": round(float(getattr(f, "det_score", 0.0) or 0.0), 4),
                        "sim": (round(float(sims[best_ref]), 4) if best_ref else None),
                        "best_ref": best_ref,
                        "sims": sims,
                    }
                )
            items = _significant_faces(items, w, h)
            items.sort(key=lambda x: x["cx"])
            for i, it in enumerate(items):
                it["index"] = i
            frames.append({"frame": idx, "t": round(idx / fps, 3), "faces": len(items), "items": items})
        idx += 1
    cap.release()
    return {"checked": True, "ok": True, "fps": round(fps, 3), "total_frames": total, "sample_step": step, "frames": frames}


def _clean_face_local(payload: dict[str, Any]) -> dict[str, Any]:
    import cv2  # type: ignore

    src = Path(str(payload.get("image") or ""))
    out = Path(str(payload.get("out") or ""))
    if not src.is_file():
        return {"ok": False, "path": str(src), "error": "source_missing", "method": "none"}
    img = cv2.imread(str(src))
    if img is None:
        return {"ok": False, "path": str(src), "error": "unreadable", "method": "none"}
    h, w = img.shape[:2]
    faces = _detect_faces_local(img)
    if not faces:
        return {"ok": False, "path": str(src), "error": "no_face_detected", "method": "none", "faces": 0}
    # 优先「正脸分 * 面积」；多脸时只取这一张，cut 掉其他脸避免套娃
    best = max(
        faces,
        key=lambda f: (
            max(0.0, f["bbox"][2] - f["bbox"][0])
            * max(0.0, f["bbox"][3] - f["bbox"][1])
            * (0.5 + f.get("frontal", 0.5))
        ),
    )
    x1, y1, x2, y2 = best["bbox"]
    fw, fh = max(1.0, x2 - x1), max(1.0, y2 - y1)
    cx = (x1 + x2) / 2.0
    cy = (y1 + y2) / 2.0 + fh * 0.10
    side = max(fw, fh) * 1.9  # 头肩/正脸母版：留出干净肩线与少量背景
    x0 = int(round(cx - side / 2))
    yy0 = int(round(cy - side / 2))
    x1c = int(round(cx + side / 2))
    y2c = int(round(cy + side / 2))
    # 越界则平移裁剪窗，而不是缩到整图
    x0 = max(0, min(x0, w - 1))
    yy0 = max(0, min(yy0, h - 1))
    x1c = min(w, max(x1c, x0 + 1))
    y2c = min(h, max(y2c, yy0 + 1))
    crop = img[yy0:y2c, x0:x1c]
    if crop.size == 0:
        return {"ok": False, "path": str(src), "error": "empty_crop", "method": "none"}
    out.parent.mkdir(parents=True, exist_ok=True)
    # 统一 768x768（Flux IP-Adapter 对正脸母版友好）
    resized = cv2.resize(crop, (768, 768), interpolation=cv2.INTER_AREA)
    cv2.imwrite(str(out), resized)
    return {
        "ok": True,
        "path": str(out),
        "source": str(src),
        "method": "face_bbox_clean_crop",
        "detector": best.get("detector"),
        "faces_detected": len(faces),
        "bbox": [round(v, 1) for v in best["bbox"]],
        "crop": [x0, yy0, x1c, y2c],
        "size": [768, 768],
    }


def _main_cli() -> int:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", required=True, choices=("probe", "clean-face", "identity", "faces", "scan-video"))
    ap.add_argument("--payload", required=True)
    args = ap.parse_args()
    payload = json.loads(args.payload)
    try:
        if args.mode == "probe":
            res = _probe_local(payload)
        elif args.mode == "identity":
            res = _identity_local(payload)
        elif args.mode == "faces":
            res = _faces_local(payload)
        elif args.mode == "scan-video":
            res = _video_scan_local(payload)
        else:
            res = _clean_face_local(payload)
    except Exception as exc:
        res = {
            "checked": False,
            "ok": True,
            "reasons": [],
            "note": f"vision_exception:{type(exc).__name__}:{str(exc)[:180]}",
        }
    print(PROBE_SENTINEL + json.dumps(res, ensure_ascii=False))
    return 0


# ───────────────────────── 对外 API（.venv 内可调用） ─────────────────────────

def inspect_image(
    image_path: str | Path,
    *,
    expected_faces: int = 1,
    alpha_composited: bool = False,
    scene_hint: str | None = None,
    garbled_tolerant: bool = False,
    timeout: float = 120.0,
) -> dict[str, Any]:
    """检测首帧是否出现双脸/叠脸重影/乱码文字。异常时 fail-open 并标记 checked=False。"""
    if not guard_enabled():
        return {"checked": False, "ok": True, "reasons": [], "note": "guard_disabled_by_env"}
    p = Path(image_path)
    if not p.is_file():
        return {"checked": False, "ok": True, "reasons": [], "note": "image_missing"}
    res = _call_vision(
        "probe",
        {
            "image": str(p),
            "expected_faces": int(expected_faces or 1),
            "alpha_composited": bool(alpha_composited),
            "garbled_tolerant": bool(garbled_tolerant),
            "scene_hint": str(scene_hint or ""),
        },
        timeout=timeout,
    )
    res.setdefault("reasons", [])
    if not res.get("checked"):
        res.setdefault("ok", True)
    return res


def detect_faces(image_path: str | Path, *, timeout: float = 120.0) -> dict[str, Any]:
    """ReActor 前检脸：返回左→右的人脸列表（bbox/脸高占比/yaw）。"""
    p = Path(image_path)
    if not p.is_file():
        return {"checked": False, "ok": False, "note": "image_missing", "faces": 0, "items": []}
    res = _call_vision("faces", {"image": str(p)}, timeout=timeout)
    res.setdefault("items", [])
    res.setdefault("faces", len(res.get("items") or []))
    return res


def scan_video_faces(
    video_path: str | Path,
    *,
    refs: list[dict[str, Any]] | None = None,
    sample_fps: float = 2.0,
    timeout: float = 300.0,
) -> dict[str, Any]:
    """成片抽帧扫脸：返回每帧人脸尺寸/朝向/身份相似度（供成片逐帧换脸闸门用）。"""
    p = Path(video_path)
    if not p.is_file():
        return {"checked": False, "ok": False, "note": "video_missing", "frames": []}
    clean = [
        {"name": r.get("name") or Path(str(r.get("path"))).stem, "path": str(r.get("path"))}
        for r in (refs or [])
        if isinstance(r, dict) and r.get("path") and Path(str(r.get("path"))).is_file()
    ]
    res = _call_vision("scan-video", {"video": str(p), "refs": clean, "sample_fps": float(sample_fps)}, timeout=timeout)
    res.setdefault("frames", [])
    return res


def prepare_clean_face_ref(
    ref_path: str | Path,
    *,
    cache_dir: str | Path | None = None,
) -> dict[str, Any]:
    """把定妆参考图处理成「干净裁切的正脸母版」，返回 {path, cropped, ...}。

    源母版（ref_images / face_id 对应图）绝不覆盖；干净裁切图缓存到独立目录。
    """
    src = Path(ref_path)
    if not src.is_file():
        return {"ok": False, "path": str(src), "cropped": False, "error": "source_missing"}
    cdir = Path(cache_dir) if cache_dir else src.parent / "_clean_faces"
    out = cdir / f"{src.stem}_front.png"
    try:
        if out.is_file() and out.stat().st_size > 1000 and out.stat().st_mtime >= src.stat().st_mtime:
            return {
                "ok": True,
                "path": str(out),
                "source": str(src),
                "cropped": str(out.resolve()) != str(src.resolve()),
                "cached": True,
                "method": "cached",
            }
    except OSError:
        pass
    res = _call_vision(
        "clean-face",
        {"image": str(src), "out": str(out)},
        timeout=120.0,
    )
    if res.get("ok") and Path(str(res.get("path") or "")).is_file():
        res["cropped"] = Path(res["path"]).resolve() != src.resolve()
        res.setdefault("cached", False)
        return res
    # 无法检测人脸时退回原图（不阻塞出图），但明确标注未裁切
    return {
        "ok": True,
        "path": str(src),
        "source": str(src),
        "cropped": False,
        "fallback": True,
        "note": res.get("error") or res.get("note") or "clean_face_failed",
        "faces_detected": res.get("faces_detected", 0),
    }


FIRST_FRAME_IDENTITY_MIN = float(os.environ.get("AI_VIDEO_FIRST_FRAME_IDENTITY_MIN", "0.55"))


def identity_gate(
    image_path: str | Path,
    refs: list[dict[str, Any]],
    *,
    threshold: float | None = None,
    timeout: float = 120.0,
) -> dict[str, Any]:
    """首帧身份硬闸：InsightFace cosine vs 定妆参考，低于阈值（默认 0.55）拦截。"""
    thr = FIRST_FRAME_IDENTITY_MIN if threshold is None else float(threshold)
    p = Path(image_path)
    if not p.is_file():
        return {"checked": False, "ok": False, "reasons": ["image_missing"], "threshold": thr}
    clean_refs = []
    for r in refs or []:
        if not isinstance(r, dict):
            continue
        rp = r.get("path") or r.get("ref_path")
        if rp and Path(str(rp)).is_file():
            clean_refs.append({"name": r.get("name") or Path(str(rp)).stem, "path": str(rp)})
    if not clean_refs:
        return {"checked": False, "ok": True, "reasons": [], "threshold": thr, "note": "no_face_refs"}
    res = _call_vision(
        "identity",
        {"image": str(p), "refs": clean_refs, "threshold": thr},
        timeout=timeout,
    )
    res.setdefault("reasons", [])
    res["threshold"] = thr
    if not res.get("checked"):
        res.setdefault("ok", True)
    return res


def repair_multi_face_identity(
    image_path: str | Path,
    refs: list[dict[str, Any]],
    gate: dict[str, Any] | None = None,
    *,
    threshold: float | None = None,
    target: float = 0.70,
    rounds: int = 2,
) -> dict[str, Any]:
    """多人同框身份校正：利用 identity_gate 的 assigned 映射，对低分脸位按正确参考补换 ReActor。

    只修 identity_low（换错位/换不实）；缺脸/多出高相似双胞胎/无脸不在此处理。
    """
    thr = FIRST_FRAME_IDENTITY_MIN if threshold is None else float(threshold)
    path = Path(image_path)
    clean_refs = [
        {"name": r.get("name") or Path(str(r.get("path"))).stem, "path": str(r.get("path"))}
        for r in (refs or [])
        if isinstance(r, dict) and r.get("path") and Path(str(r.get("path"))).is_file()
    ]
    if len(clean_refs) < 2:
        return gate or {"checked": False, "ok": True, "reasons": []}
    cur = gate if gate is not None else identity_gate(path, clean_refs, threshold=thr)
    if not cur.get("checked") or cur.get("ok"):
        return cur
    reasons = set(cur.get("reasons") or [])
    if reasons & {"identity_no_face", "face_count_mismatch", "twin_faces"}:
        return cur
    by_name = {r["name"]: r for r in clean_refs}
    try:
        from app.video.face_swap import swap_faces_in_image
    except Exception:
        return cur
    log: list[dict[str, Any]] = []
    repaired = False
    # 保留最优快照：ReActor 补换有时会把某张脸换差，最终回滚到分数最高的一版
    best_score = float(cur.get("min_score") or 0.0)
    best_gate = cur
    best_bytes = path.read_bytes() if path.is_file() else b""
    try:
        for rnd in range(max(1, int(rounds))):
            if cur.get("ok"):
                break
            low = [
                a
                for a in (cur.get("assigned") or [])
                if float(a.get("sim") or 0.0) < target and str(a.get("ref") or "") in by_name
            ]
            if not low:
                break
            swaps = []
            used_idx: set[int] = set()
            for a in low:
                idx = int(a.get("face_index", 0))
                if idx in used_idx:
                    continue
                used_idx.add(idx)
                rr = by_name[str(a["ref"])]
                swaps.append(
                    {
                        "ref_path": rr["path"],
                        "input_faces_index": idx,
                        "name": rr["name"],
                        "face_id": rr["name"],
                    }
                )
            if not swaps:
                break
            try:
                swap_faces_in_image(path, swaps=swaps, tag=f"localfix_{path.stem}_{rnd}")
                repaired = True
            except Exception as exc:
                log.append({"round": rnd, "error": str(exc)[:160]})
                break
            cur = identity_gate(path, clean_refs, threshold=thr)
            cur_score = float(cur.get("min_score") or 0.0)
            log.append(
                {
                    "round": rnd,
                    "swapped": [s["name"] for s in swaps],
                    "ok": bool(cur.get("ok")),
                    "min_score": cur.get("min_score"),
                    "reasons": list(cur.get("reasons") or []),
                }
            )
            if cur.get("ok") or cur_score > best_score:
                best_score = cur_score
                best_gate = cur
                best_bytes = path.read_bytes() if path.is_file() else best_bytes
            if cur.get("ok"):
                break
        if repaired:
            # 回滚到最优版本（若最后版本不是最优）
            if best_bytes and path.is_file() and path.read_bytes() != best_bytes:
                path.write_bytes(best_bytes)
            cur = best_gate
            cur["repaired"] = True
            cur["repair_rounds"] = log
    except Exception as exc:
        cur["repair_error"] = str(exc)[:160]
    return cur


def repair_first_frame_identity(
    image_path: str | Path,
    refs: list[dict[str, Any]],
    *,
    threshold: float | None = None,
    single_face_only: bool = True,
) -> dict[str, Any]:
    """首帧身份修复：先测，低于阈值时用 ReActor 换脸后再测；仍不过返回 ok=False 供上层拦截。"""
    thr = FIRST_FRAME_IDENTITY_MIN if threshold is None else float(threshold)
    path = Path(image_path)
    gate = identity_gate(path, refs, threshold=thr)
    gate["repaired"] = False
    if not gate.get("checked") or gate.get("ok"):
        return gate
    reasons = list(gate.get("reasons") or [])
    if "identity_no_face" in reasons or "face_count_mismatch" in reasons or "twin_faces" in reasons:
        return gate
    if single_face_only and int(gate.get("faces") or 0) != 1:
        return gate
    clean_refs = [
        {"name": r.get("name") or Path(str(r.get("path"))).stem, "path": str(r.get("path"))}
        for r in (refs or [])
        if isinstance(r, dict) and r.get("path") and Path(str(r.get("path"))).is_file()
    ]
    if not clean_refs:
        return gate
    try:
        from app.video.face_swap import swap_faces_in_image

        tmp = path.with_name(path.stem + "_identityfix" + (path.suffix or ".png"))
        tmp.write_bytes(path.read_bytes())
        swaps = []
        if len(gate.get("assigned") or []) == len(clean_refs):
            # 按检测到的人脸位置写入对应参考
            by_name = {r["name"]: r for r in clean_refs}
            for i, a in enumerate(gate.get("assigned") or []):
                rr = by_name.get(a.get("ref")) or clean_refs[min(i, len(clean_refs) - 1)]
                swaps.append(
                    {
                        "ref_path": rr["path"],
                        "input_faces_index": int(a.get("face_index", i)),
                        "name": rr["name"],
                        "face_id": f"face_{rr['name']}",
                    }
                )
        else:
            swaps = [
                {
                    "ref_path": clean_refs[0]["path"],
                    "input_faces_index": 0,
                    "name": clean_refs[0]["name"],
                    "face_id": f"face_{clean_refs[0]['name']}",
                }
            ]
        sw = swap_faces_in_image(tmp, swaps=swaps, tag=f"identityfix_{path.stem}")
        if not sw.get("ok"):
            tmp.unlink(missing_ok=True)
            gate["repair_error"] = sw.get("error") or "reactor_failed"
            return gate
        gate2 = identity_gate(tmp, refs, threshold=thr)
        gate2["repaired"] = True
        gate2["before"] = gate
        gate2["swap"] = sw
        if gate2.get("checked") and gate2.get("ok"):
            os.replace(tmp, path)
            gate2["path"] = str(path)
            return gate2
        tmp.unlink(missing_ok=True)
        gate2["path"] = str(path)
        return gate2
    except Exception as exc:
        gate["repair_error"] = f"{type(exc).__name__}: {exc}"[:200]
        return gate


if __name__ == "__main__":
    raise SystemExit(_main_cli())


def check_first_frame_identity_score(
    score: float | None,
    *,
    threshold: float | None = None,
) -> dict[str, Any]:
    """Deterministic first-frame identity gate (< 0.55 intercepts before video render)."""
    thr = FIRST_FRAME_IDENTITY_MIN if threshold is None else float(threshold)
    if score is None:
        return {
            "checked": False,
            "ok": False,
            "intercepted": True,
            "score": None,
            "threshold": thr,
            "reasons": ["identity_score_missing"],
        }
    val = float(score)
    ok = val >= thr
    return {
        "checked": True,
        "ok": ok,
        "intercepted": not ok,
        "score": round(val, 4),
        "threshold": thr,
        "reasons": [] if ok else [f"first_frame_identity_below_{thr:.2f}"],
    }

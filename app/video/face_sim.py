"""Real face similarity gate helper.

Primary: PIL center/upper crop + cosine on RGB embeddings (always available).
Optional: OpenCV Haar if CascadeClassifier exists (classic opencv-python).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


FACE_MATCH_THRESHOLD = 0.72


def _resolve_path(rel_or_abs: str, video_root: Path | None) -> Path | None:
    p = Path(rel_or_abs)
    if not p.is_absolute() and video_root is not None:
        p = Path(video_root) / rel_or_abs
    return p if p.is_file() and p.stat().st_size > 800 else None


def _pil_faceish_crop(img):
    """Upper-center crop biased to portrait faces (no detector required)."""
    w, h = img.size
    side = min(w, h)
    # bias upward for talking-head / portrait frames
    x0 = (w - side) // 2
    y0 = max(0, int((h - side) * 0.15))
    if y0 + side > h:
        y0 = h - side
    return img.crop((x0, y0, x0 + side, y0 + side))


def _embed_pil(img) -> Any:
    import numpy as np

    face = img.convert("RGB").resize((112, 112))
    vec = np.asarray(face, dtype="float32").reshape(-1)
    vec = vec - vec.mean()
    n = float(np.linalg.norm(vec) + 1e-8)
    return vec / n


def _try_cv2_crop(path: Path):
    try:
        import cv2
        from PIL import Image
        import numpy as np

        if not hasattr(cv2, "CascadeClassifier"):
            return None, False
        cascade_path = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
        cascade = cv2.CascadeClassifier(str(cascade_path))
        arr = np.array(Image.open(path).convert("RGB"))
        gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
        faces = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=4, minSize=(48, 48))
        if len(faces) == 0:
            return None, False
        x, y, fw, fh = max(faces, key=lambda t: t[2] * t[3])
        pad = int(0.15 * max(fw, fh))
        h, w = arr.shape[:2]
        x0, y0 = max(0, x - pad), max(0, y - pad)
        x1, y1 = min(w, x + fw + pad), min(h, y + fh + pad)
        from PIL import Image as _Image

        return _Image.fromarray(arr[y0:y1, x0:x1]), True
    except Exception:
        return None, False


def cosine_face_similarity(ref_path: Path, gen_path: Path) -> dict:
    """Return {score, method, face_detected_*}."""
    try:
        from PIL import Image
        import numpy as np
    except Exception as exc:
        return {"score": None, "method": "unavailable", "error": str(exc)}

    ref_img = Image.open(ref_path).convert("RGB")
    gen_img = Image.open(gen_path).convert("RGB")
    ref_crop, ref_hit = _try_cv2_crop(Path(ref_path))
    gen_crop, gen_hit = _try_cv2_crop(Path(gen_path))
    method = "opencv_haar_cosine" if (ref_hit or gen_hit) else "pil_upper_cosine"
    if ref_crop is None:
        ref_crop = _pil_faceish_crop(ref_img)
    if gen_crop is None:
        gen_crop = _pil_faceish_crop(gen_img)
    a, b = _embed_pil(ref_crop), _embed_pil(gen_crop)
    raw = float(np.dot(a, b))
    score = max(0.0, min(1.0, (raw + 1.0) / 2.0))
    return {
        "score": score,
        "raw_cosine": raw,
        "method": method,
        "face_detected_ref": bool(ref_hit),
        "face_detected_gen": bool(gen_hit),
        "threshold": FACE_MATCH_THRESHOLD,
    }


def enrich_meta_face_match(
    meta: dict,
    *,
    gen_path: Path,
    face_refs: list[dict] | None = None,
    video_root: Path | None = None,
) -> dict:
    """Compute real face_match vs first available ref; write into meta."""
    meta = dict(meta or {})
    refs: list[Path] = []
    for fr in face_refs or []:
        for rel in fr.get("ref_images") or []:
            p = _resolve_path(str(rel), video_root)
            if p is not None:
                refs.append(p)
    if not refs or not Path(gen_path).is_file():
        return meta
    best = None
    details = []
    for ref in refs[:3]:
        det = cosine_face_similarity(ref, Path(gen_path))
        details.append({"ref": str(ref), **det})
        sc = det.get("score")
        if sc is None:
            continue
        if best is None or sc > best:
            best = float(sc)
    if best is not None:
        meta["face_match"] = best
        meta["face_match_method"] = (details[0].get("method") if details else "pil_upper_cosine")
        meta["face_match_details"] = details
        meta["face_match_real"] = True
    return meta


def face_gate_with_paths(
    *,
    binding: dict,
    asset_meta: dict | None,
    provider: str,
    kind: str,
    gen_path: Path | None = None,
    video_root: Path | None = None,
) -> dict:
    """face_gate + optional on-disk similarity recompute."""
    from app.video.face_lock import face_gate

    meta = dict(asset_meta or {})
    if gen_path and Path(gen_path).is_file() and not meta.get("face_match_real"):
        face_refs = []
        for b in binding.get("bound") or []:
            face_refs.append(
                {"face_id": b.get("face_id"), "name": b.get("name"), "ref_images": b.get("ref_images") or []}
            )
        meta = enrich_meta_face_match(meta, gen_path=Path(gen_path), face_refs=face_refs, video_root=video_root)
    gate = face_gate(binding=binding, asset_meta=meta, provider=provider, kind=kind)
    if meta.get("face_match") is not None:
        gate["face_match"] = meta.get("face_match")
        gate["face_match_method"] = meta.get("face_match_method")
        gate["face_match_real"] = bool(meta.get("face_match_real"))
    return gate

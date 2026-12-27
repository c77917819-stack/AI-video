"""MiniMax 图片首帧兜底（本地 Flux 绘制不达标时走线上 API）。

默认走 MiniMax-H3-Image：
  - 有角色参考图 → POST {base}/v1/images/edits（1~16 张参考图 + prompt，人物一致性强）
  - 无参考图     → POST {base}/v1/images/generations（文生图）
可用环境变量 AI_VIDEO_MINIMAX_IMAGE_MODEL=image-01 切回旧 image-01（subject_reference）。

触发条件：本地 Flux + IP-Adapter 3 次重绘仍过不了画面硬闸 / 身份硬闸
（duplicate_face / garbled_text / face_count_mismatch / identity_low 等）。

流程：
1. 调用 MiniMax 生成 1280x720（16:9）首帧，保存到目标 path；
2. 多人同框：先做 identity_gate 校验，若脸数/身份已优（所有角色相似度 >= 0.72）
   直接放行；否则用本地 ReActor（ComfyUI 8188）按 cast 顺序左→右逐张换脸，
   并自动补 1~2 轮校正换脸（小脸/第一次融合不足时）；
3. 单人：用 identity_gate 硬校验，低于阈值时 pipeline 里现有
   repair_first_frame_identity 再补一次 ReActor 换脸；
4. meta 里记录 provider/route/model/参考图/换脸/API 调用信息。
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import mimetypes
import os
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MODEL = "MiniMax-H3-Image"
LEGACY_MODEL = "image-01"
DEFAULT_SIZE = "1280x720"
FALLBACK_LOG = ROOT / "artifacts" / "ep1-api-2026-12-26" / "image_fallback_log.jsonl"
FACE_OK_TARGET = 0.72

# 统一画风尾巴（与本地 Flux 剧本的 90 年代农村写实风格对齐）
_STYLE_TAIL = (
    "1990s rural China summer, real live-action film still look, natural daylight, "
    "warm earthy color palette, subtle film grain, documentary realism, 16:9 widescreen, "
    "no text, no captions, no subtitles, no logo, no watermark, no UI overlay, no border"
)


def _load_minimax_cfg() -> dict[str, Any]:
    st_path = ROOT / "data" / "settings.json"
    try:
        st = json.loads(st_path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    for api in (st.get("video_routing") or {}).get("video_apis") or []:
        if str(api.get("provider_type") or "").lower() == "minimax" or str(api.get("id") or "") == "minimax_hailuo":
            cfg = dict(api)
            cfg["_data_root"] = str(ROOT / "data")
            return cfg
    return {}


def _image_model() -> str:
    return str(os.environ.get("AI_VIDEO_MINIMAX_IMAGE_MODEL") or DEFAULT_MODEL).strip() or DEFAULT_MODEL


def fallback_enabled() -> bool:
    """环境变量优先；默认开启（只要 MiniMax 配置和 key 存在）。"""
    flag = str(os.environ.get("AI_VIDEO_STORYBOARD_API_FALLBACK") or "").strip().lower()
    if flag in {"0", "false", "no", "off"}:
        return False
    cfg = _load_minimax_cfg()
    if not cfg:
        return False
    from app.video.routing_config import resolve_api_key

    if not resolve_api_key(cfg, data_root=Path(cfg.get("_data_root") or (ROOT / "data"))):
        return False
    return True


def _encode_image_data_uri(path: str | Path) -> str:
    p = Path(path)
    raw = p.read_bytes()
    suffix = p.suffix.lower()
    mime = mimetypes.guess_type(p.name)[0] or "image/png"
    if len(raw) > 8 * 1024 * 1024 or suffix not in {".jpg", ".jpeg", ".png"}:
        try:
            from PIL import Image

            img = Image.open(p).convert("RGB")
            img.thumbnail((1024, 1024))
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=90)
            raw = buf.getvalue()
            mime = "image/jpeg"
        except Exception:
            pass
    return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"


def _log_event(ev: dict[str, Any]) -> None:
    try:
        FALLBACK_LOG.parent.mkdir(parents=True, exist_ok=True)
        with FALLBACK_LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": time.strftime("%Y-%m-%d %H:%M:%S"), **ev}, ensure_ascii=False) + "\n")
    except Exception:
        pass


def compose_api_storyboard_prompt(
    base_prompt: str,
    *,
    expected_faces: int = 1,
    negative: str = "",
) -> str:
    """把本地分镜使用的英文视觉 prompt 压成图片模型可用的提示词。"""
    p = str(base_prompt or "").strip()
    low = p.lower()
    for pref in ("solo, 1 character only, single person, one face only, ", "16:9 widescreen, "):
        if low.startswith(pref):
            p = p[len(pref) :]
            low = p.lower()
    for tail in (" Avoid:", " Avoid："):
        if tail in p:
            p = p.split(tail, 1)[0].strip()
    p = " ".join(p.split())
    n = max(1, int(expected_faces))
    if n > 1:
        p = (
            f"exactly {n} people in the same frame, exactly {n} faces, all {n} characters in the foreground "
            f"with clearly visible faces, faces large in frame, no extra background children, no extra people at the edges, {p}"
        )
    else:
        p = f"single person, only one person and one face in frame, face clearly visible in foreground, {p}"
    if "1990s rural china" not in p.lower():
        tail = _STYLE_TAIL
    else:
        tail = "no text, no captions, no subtitles, no logo, no watermark, no UI overlay, no border"
    neg = " ".join(str(negative or "").split())
    budget = 1500 - len(tail) - len(neg) - 4
    body = p[: max(200, budget)].rstrip(" ,;.")
    out = f"{body}. {tail}."
    if neg:
        out = f"{out} {neg[:300]}"
    return out[:1500]


def _compose_h3_edit_prompt(scene_prompt: str, refs: list[dict[str, Any]]) -> str:
    """MiniMax-H3-Image 图片编辑（多参考图）提示词：按 图1/图2… 绑定每个角色。"""
    n = max(1, len(refs))
    mapping = "、".join(
        f"图{i + 1}是{str(r.get('name') or r.get('face_id') or f'角色{i + 1}')}" for i, r in enumerate(refs)
    )
    return (
        "生成一张全新的 16:9 真实场景电影写实剧照（不是拼贴、不是分屏、不是多格漫画），"
        f"画面内容：{scene_prompt}。"
        f"人物长相必须严格参考给定图片：{mapping}；"
        f"所有角色同时出现在同一个场景里，每个人物各用自己对应参考图的长相，"
        f"共{n}个人、恰好{n}张脸，五官身份清晰不串脸、不重复；"
        "所有人正面或微侧面向镜头，脸部清晰无遮挡、光线均匀，避免侧脸背脸和过小的人脸；"
        "人物之间位置分开、肢体自然，无多余人脸、无背景路人、无文字、无水印、无UI。"
    )


def _parse_api_image(body: dict[str, Any]) -> bytes | None:
    """兼容 H3 (/v1/images/*) 与旧 image-01 的返回结构。"""
    data = body.get("data") if isinstance(body, dict) else None
    if isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            for k in ("b64_json", "image_base64"):
                v = item.get(k)
                if v:
                    try:
                        return base64.b64decode(str(v))
                    except Exception:
                        pass
            ext_urls = item.get("urls") or item.get("image_urls")
            urls = [item.get("url")] if item.get("url") else (list(ext_urls) if isinstance(ext_urls, list) else [])
            for u in urls:
                if u:
                    import urllib.request

                    try:
                        with urllib.request.urlopen(str(u), timeout=90) as r:
                            raw = r.read()
                        if raw and len(raw) > 800:
                            return raw
                    except Exception:
                        pass
    if isinstance(data, dict):
        for k in ("image_base64", "b64_json"):
            v = data.get(k)
            if v and isinstance(v, list):
                try:
                    return base64.b64decode(str(v[0]))
                except Exception:
                    pass
            elif v and isinstance(v, str):
                try:
                    return base64.b64decode(v)
                except Exception:
                    pass
        urls = data.get("image_urls") or data.get("urls") or []
        if urls and isinstance(urls, list):
            import urllib.request

            try:
                with urllib.request.urlopen(str(urls[0]), timeout=90) as r:
                    raw = r.read()
                if raw and len(raw) > 800:
                    return raw
            except Exception:
                pass
    return None


def _apply_reactor_multi(
    path: Path,
    refs: list[dict[str, Any]],
    *,
    tag: str,
    meta: dict[str, Any],
    force_initial: bool = True,
) -> None:
    """多人同框 ReActor 换脸 + 自动校正轮（写入 meta 字段，异常不抛出）。"""
    from app.video import face_swap

    if not face_swap.face_swap_available():
        meta["face_swap_error"] = "reactor_missing"
        return

    idrefs = [
        {"name": r.get("name") or r.get("face_id") or f"cast{i}", "path": str(r.get("ref_image"))}
        for i, r in enumerate(refs)
        if Path(str(r.get("ref_image") or "")).is_file()
    ]
    by_name = {r.get("name") or r.get("face_id") or f"cast{i}": r for i, r in enumerate(refs)}

    def _ig() -> dict[str, Any]:
        from app.video.vision_guard import identity_gate

        return identity_gate(path, idrefs) if idrefs else {"checked": False, "ok": True, "reasons": []}

    if force_initial:
        swaps = []
        for i, r in enumerate(refs):
            rp = Path(str(r.get("ref_image") or ""))
            if rp.is_file():
                swaps.append(
                    {
                        "ref_path": rp,
                        "input_faces_index": i,
                        "name": r.get("name"),
                        "face_id": r.get("face_id") or r.get("name"),
                    }
                )
        if swaps:
            swap_meta = face_swap.swap_faces_in_image(path, swaps=swaps, tag=f"apifb_{tag or 'mp'}_{len(swaps)}")
            meta["face_swap"] = swap_meta
            meta["face_swap_applied"] = bool(swap_meta.get("ok"))
            _mdl = str(meta.get("model") or DEFAULT_MODEL).lower()
            _tag = "h3-image" if "h3-image" in _mdl else ("image-01" if _mdl.startswith("image-01") else _mdl)
            meta["ip_adapter_model"] = f"minimax-{_tag}+reactor"

    # 校正轮：对小脸/第一次融合不充分的角色再补 1~2 轮 ReActor
    try:
        rounds: list[dict[str, Any]] = []
        for rnd in range(2):
            ig = _ig()
            if not ig.get("checked") or int(ig.get("faces") or 0) != len(refs):
                meta["identity_gate"] = ig
                break
            low = [a for a in (ig.get("assigned") or []) if float(a.get("sim") or 0.0) < FACE_OK_TARGET]
            rounds.append(
                {
                    "round": rnd,
                    "min_score": ig.get("min_score"),
                    "low": [
                        {"face": a.get("face_index"), "ref": a.get("ref"), "sim": a.get("sim")} for a in low
                    ],
                }
            )
            if not low:
                meta["identity_gate"] = ig
                break
            fix_swaps = []
            for a in low:
                rr = by_name.get(str(a.get("ref") or ""))
                if not rr:
                    continue
                rp = Path(str(rr.get("ref_image") or ""))
                if rp.is_file():
                    fix_swaps.append(
                        {
                            "ref_path": rp,
                            "input_faces_index": int(a.get("face_index") or 0),
                            "name": rr.get("name"),
                            "face_id": rr.get("face_id") or rr.get("name"),
                        }
                    )
            if not fix_swaps:
                break
            try:
                face_swap.swap_faces_in_image(path, swaps=fix_swaps, tag=f"apifix_{tag or 'mp'}_{rnd}")
            except Exception as exc:
                rounds[-1]["error"] = str(exc)[:160]
                break
        if rounds:
            meta["face_swap_corrective"] = rounds
        ig_final = _ig()
        if ig_final.get("checked"):
            meta["identity_gate"] = ig_final
    except Exception as exc:
        meta["face_swap_corrective_error"] = str(exc)[:160]


def generate_storyboard_image(
    path: Path,
    *,
    prompt: str,
    refs: list[dict[str, Any]],
    aspect_ratio: str = "16:9",
    seed: int | None = None,
    timeout: float = 600.0,
    tag: str = "",
) -> dict[str, Any]:
    """调用 MiniMax 图片模型生成一张 16:9 首帧，保存到 path 并返回 meta。

    refs: [{"name": str, "face_id": str, "ref_image": Path}, ...] 按 cast 顺序（左→右）。
    """
    from app.video.api_adapters import _http_json
    from app.video.routing_config import resolve_api_key

    cfg = _load_minimax_cfg()
    if not cfg:
        raise RuntimeError("MiniMax 图片兜底失败：settings.video_routing.video_apis 里没有 minimax 配置")
    data_root = Path(cfg.get("_data_root") or (ROOT / "data"))
    key = resolve_api_key(cfg, data_root=data_root)
    if not key:
        raise RuntimeError("MiniMax 图片兜底失败：未配置 MINIMAX_API_KEY")
    base = str(cfg.get("base_url") or "https://api.minimaxi.com").strip().rstrip("/")
    model = _image_model()
    legacy = model.lower().startswith("image-01")
    refs = list(refs or [])
    usable_refs = [r for r in refs if Path(str(r.get("ref_image") or "")).is_file()]

    if legacy:
        prompt_clean = compose_api_storyboard_prompt(prompt, expected_faces=max(1, len(usable_refs)))
        endpoint = f"{base}/v1/image_generation"
        payload: dict[str, Any] = {
            "model": model,
            "prompt": prompt_clean,
            "aspect_ratio": str(aspect_ratio or "16:9"),
            "response_format": "base64",
            "n": 1,
            "prompt_optimizer": False,
            "aigc_watermark": False,
        }
        if seed is not None:
            try:
                payload["seed"] = int(seed) % (2**31 - 1)
            except (TypeError, ValueError):
                pass
        if usable_refs:
            rp = Path(str(usable_refs[0].get("ref_image")))
            try:
                payload["subject_reference"] = [{"type": "character", "image_file": _encode_image_data_uri(rp)}]
            except Exception:
                pass
    else:
        # MiniMax-H3-Image
        base_scene = compose_api_storyboard_prompt(
            prompt, expected_faces=max(1, len(usable_refs)) if usable_refs else 1
        )
        images_payload: list[dict[str, Any]] = []
        for r in usable_refs[:16]:
            try:
                images_payload.append({"image_url": _encode_image_data_uri(str(r.get("ref_image")))})
            except Exception:
                pass
        if images_payload:
            endpoint = f"{base}/v1/images/edits"
            prompt_clean = _compose_h3_edit_prompt(base_scene, usable_refs[:16])
            payload = {
                "model": model,
                "prompt": prompt_clean,
                "images": images_payload,
                "n": 1,
                "size": DEFAULT_SIZE,
                "output_format": "png",
                "response_format": "b64_json",
            }
        else:
            endpoint = f"{base}/v1/images/generations"
            prompt_clean = base_scene
            payload = {
                "model": model,
                "prompt": prompt_clean,
                "n": 1,
                "size": DEFAULT_SIZE,
                "output_format": "png",
                "response_format": "b64_json",
            }
        if seed is not None:
            try:
                payload["seed"] = int(seed) % (2**31 - 1)
            except (TypeError, ValueError):
                pass

    meta: dict[str, Any] = {
        "ok": False,
        "provider": "minimax-image-api",
        "route": "minimax-image-fallback",
        "path": str(path),
        "model": model,
        "endpoint": endpoint,
        "prompt": prompt_clean,
        "aspect_ratio": aspect_ratio,
        "ref_images_used": [
            {"name": r.get("name"), "face_id": r.get("face_id"), "path": str(r.get("ref_image"))}
            for r in usable_refs[:16]
        ],
        "subject_reference_used": None,
        "http_status": 0,
        "elapsed_sec": 0.0,
        "ip_adapter_applied": False,
        "face_swap_applied": False,
        "face_ids": [str(r.get("face_id")) for r in refs if r.get("face_id")],
    }
    t0 = time.time()
    code, body, err = _http_json(
        endpoint,
        method="POST",
        headers={"Authorization": f"Bearer {key}"},
        payload=payload,
        timeout=float(timeout),
    )
    meta["http_status"] = code
    meta["api_request_id"] = body.get("id") if isinstance(body, dict) else None
    meta["elapsed_sec"] = round(time.time() - t0, 2)
    br = body.get("base_resp") if isinstance(body, dict) and isinstance(body.get("base_resp"), dict) else {}
    api_code = br.get("status_code")
    if api_code is not None:
        meta["api_status_code"] = api_code
        meta["api_status_msg"] = br.get("status_msg")
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        meta["api_error"] = body.get("error")
    if not (200 <= int(code or 0) < 300) or (api_code is not None and str(api_code) not in {"0", ""}):
        msg = err or str(
            (body.get("error") or {}).get("message") if isinstance(body.get("error"), dict) else ""
        ) or str(br.get("status_msg") or body.get("message") or f"HTTP {code}")
        meta["error"] = msg
        _log_event({"cid": tag, "ok": False, "model": model, "error": msg[:240], "http": code, "api_code": api_code})
        return meta

    raw_img = _parse_api_image(body)
    if not raw_img or len(raw_img) < 800:
        meta["error"] = "MiniMax 返回里没有有效图片"
        _log_event({"cid": tag, "ok": False, "model": model, "error": meta["error"], "http": code})
        return meta

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(raw_img)
    try:
        from PIL import Image

        with Image.open(tmp) as im:
            im = im.convert("RGB")
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            raw_png = buf.getvalue()
            width, height = im.size
        tmp.unlink(missing_ok=True)
        path.write_bytes(raw_png)
    except Exception:
        os.replace(tmp, path)
        width = height = 0

    meta.update(
        {
            "ok": True,
            "width": width,
            "height": height,
            "aigc_watermark": False,
            "revised_prompt": (body.get("data") or [{}])[0].get("revised_prompt")
            if isinstance(body.get("data"), list) and body.get("data") and isinstance(body["data"][0], dict)
            else None,
            "api_usage": body.get("usage"),
        }
    )
    if legacy and usable_refs:
        meta["subject_reference_used"] = {"name": usable_refs[0].get("name"), "face_id": usable_refs[0].get("face_id")}

    # 多人同框：先验身份；不够好再 ReActor 换脸 + 校正
    if len(usable_refs) > 1:
        try:
            from app.video.vision_guard import identity_gate

            idrefs = [{"name": r.get("name") or r.get("face_id"), "path": str(r.get("ref_image"))} for r in usable_refs]
            ig0 = identity_gate(path, idrefs)
            meta["initial_identity_gate"] = {
                k: ig0.get(k) for k in ("checked", "ok", "reasons", "min_score", "faces", "expected_faces")
            }
            if (
                ig0.get("checked")
                and ig0.get("ok")
                and int(ig0.get("faces") or 0) == len(usable_refs)
                and float(ig0.get("min_score") or 0.0) >= FACE_OK_TARGET
            ):
                meta["identity_gate"] = ig0
                meta["ip_adapter_applied"] = True
                _mdl = str(model).lower()
                _tag = "h3-image" if "h3-image" in _mdl else ("image-01" if _mdl.startswith("image-01") else _mdl)
                meta["ip_adapter_model"] = f"minimax-{_tag}-multi-ref"
            else:
                _apply_reactor_multi(path, usable_refs, tag=tag, meta=meta, force_initial=True)
                if meta.get("face_swap_applied"):
                    meta["ip_adapter_applied"] = True
                    if "identity_gate" in meta:
                        meta["face_match"] = float(meta["identity_gate"].get("min_score") or 0.0)
                else:
                    _mdl = str(model).lower()
                    _tag = "h3-image" if "h3-image" in _mdl else ("image-01" if _mdl.startswith("image-01") else _mdl)
                    meta["ip_adapter_model"] = f"minimax-{_tag}"
        except Exception as exc:
            meta["face_swap_error"] = str(exc)[:240]
    elif len(usable_refs) == 1:
        meta["ip_adapter_applied"] = True
        _mdl = str(model).lower()
        _tag = "h3-image" if "h3-image" in _mdl else ("image-01" if _mdl.startswith("image-01") else _mdl)
        meta["ip_adapter_model"] = f"minimax-{_tag}-subject-ref"
    else:
        _mdl = str(model).lower()
        _tag = "h3-image" if "h3-image" in _mdl else ("image-01" if _mdl.startswith("image-01") else _mdl)
        meta["ip_adapter_model"] = f"minimax-{_tag}-t2i"

    if meta.get("identity_gate") and meta["identity_gate"].get("checked") and meta["identity_gate"].get("min_score") is not None:
        meta.setdefault("face_match", float(meta["identity_gate"].get("min_score") or 0.0))
        meta["face_match_method"] = "insightface_cosine"
        meta["face_match_real"] = True

    _log_event(
        {
            "cid": tag,
            "ok": True,
            "model": model,
            "faces": len(usable_refs),
            "face_swap": bool(meta.get("face_swap_applied")),
            "identity_min": (meta.get("identity_gate") or {}).get("min_score"),
            "elapsed_sec": meta.get("elapsed_sec"),
        }
    )
    return meta


def api_seed_for(text: str) -> int:
    return int(hashlib.md5(str(text or "minimax").encode("utf-8")).hexdigest()[:8], 16) % (2**31 - 1)

"""P1 pave: local Flux.1-schnell adapter (diffusers) with CPU offload; falls back soft.

ComfyUI+Flux workflow can take over when COMFYUI_URL is up; this module is the
offline path so定妆/分镜 can prefer Flux when AI_VIDEO_IMAGE=flux and weights exist.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path


def resolve_flux_root() -> Path | None:
    candidates = [
        Path(os.environ.get("AI_VIDEO_FLUX_MODEL") or ""),
        Path.home() / "Models" / "flux-schnell",
        Path.home() / "Models" / "modelscope" / "models" / "AI-ModelScope--FLUX.1-schnell",
        Path("/data5/Models/modelscope/models/AI-ModelScope--FLUX.1-schnell"),
    ]
    for root in candidates:
        if root and root.is_dir() and (root / "model_index.json").exists():
            return root.resolve()
    return None


def flux_ready() -> bool:
    return resolve_flux_root() is not None


def flux_status() -> dict:
    root = resolve_flux_root()
    mode = (os.environ.get("AI_VIDEO_IMAGE") or "auto").lower()
    return {
        "ready": bool(root),
        "root": str(root) if root else "",
        "prefer": mode in {"flux", "auto", "flux-first", "comfyui", ""},
        "note": "无脸场景/BG/定妆：直调 Flux.1-schnell（diffusers）；锁脸分镜：ComfyUI Flux.1-schnell + IP-Adapter（不回退 SDXL）。",
    }


class LocalFluxImageProvider:
    """Flux via conda subprocess (same isolation pattern as SDXL).

    Face-lock shots (face ref image present and IP enabled) go to ComfyUI
    Flux.1-schnell + IP-Adapter; failures raise instead of falling back to SDXL.
    """

    name = "flux"

    def generate(
        self,
        path: Path,
        *,
        title: str = "",
        subtitle: str = "",
        seed: str = "",
        face_refs=None,
        ip_adapter=None,
        video_root=None,
        negative: str = "",
        width: int = 1024,
        height: int = 576,
    ) -> dict:
        import json
        import subprocess

        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        ip_cfg = ip_adapter if isinstance(ip_adapter, dict) else {}
        all_refs = resolve_face_refs_all(face_refs, video_root)
        prompt_text = subtitle or title or "cinematic still"
        from app.video.prompt_guard import compose_negative_guard, sanitize_visual_prompt

        prompt_text = sanitize_visual_prompt(prompt_text) or "cinematic still"
        negative = compose_negative_guard(negative)
        # —— 多人同框：Flux 只画动作，脸交给 ReActor 按位置替换 ——
        # 双 IP-Adapter 会把两张脸糊成双胞胎，这里刻意不走那条路。
        if (bool(ip_cfg.get("multi_person")) or len(all_refs) > 1) and all_refs:
            seed_i = int(hashlib.md5(str(seed or title or "flux-mp").encode()).hexdigest()[:8], 16) % (2**31 - 1)
            return generate_flux_multiperson_comfy(
                path,
                prompt=prompt_text,
                refs=all_refs,
                seed=seed_i,
                width=int(width or 1024),
                height=int(height or 576),
                steps=int(os.environ.get("AI_VIDEO_FLUX_MP_STEPS") or 8),
                strict=ip_cfg.get("multi_person_strict"),
                negative=negative,
            )
        face_ref = resolve_face_ref_path(face_refs, video_root)
        ip_enabled = bool((ip_adapter or {}).get("enabled", True)) if ip_adapter is not None else True
        if face_ref is not None and ip_enabled:
            seed_i = int(hashlib.md5(str(seed or title or "flux-ipa").encode()).hexdigest()[:8], 16) % (2**31 - 1)
            meta = generate_flux_ipadapter_comfy(
                path,
                prompt=prompt_text,
                face_ref=face_ref,
                seed=seed_i,
                weight=resolve_flux_ipa_weight(ip_adapter),
                negative=negative,
                video_root=video_root,
            )
            meta["face_ids"] = [f.get("face_id") for f in (face_refs or []) if f.get("face_id")]
            try:
                from app.video.face_sim import enrich_meta_face_match

                meta = enrich_meta_face_match(meta, gen_path=path, face_refs=face_refs, video_root=video_root)
            except Exception:
                pass
            path.with_suffix(".meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            return meta
        face_lock_requested = bool(face_refs) and ip_enabled and any((f or {}).get("ref_images") for f in face_refs)
        if face_lock_requested:
            raise RuntimeError("锁脸分镜的定妆参考图在磁盘上找不到，无法走 Flux + IP-Adapter（不回退 SDXL）")

        # 无脸参考（定妆补图 / 场景 BG / 封面）：先走 ComfyUI Flux 纯文生图。
        # 本机 .venv 与 conda 都不一定装 diffusers，直调 Flux 常常只剩占位图，
        # 而 ComfyUI 里已经有 flux1-schnell.safetensors，直接借用最稳。
        prompt_text = sanitize_visual_prompt(subtitle or title or "cinematic still") or "cinematic still"
        seed_i = int(hashlib.md5(str(seed or title or "flux").encode()).hexdigest()[:8], 16) % (2**31 - 1)
        comfy_err = ""
        try:
            meta = generate_flux_t2i_comfy(path, prompt=prompt_text, seed=seed_i, negative=negative)
            meta["face_ids"] = [f.get("face_id") for f in (face_refs or []) if f.get("face_id")]
            meta.setdefault("face_match", None)
            if face_refs and path.is_file():
                try:
                    from app.video.face_sim import enrich_meta_face_match

                    meta = enrich_meta_face_match(
                        meta, gen_path=path, face_refs=face_refs, video_root=video_root
                    )
                except Exception:
                    pass
            path.with_suffix(".meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            return meta
        except Exception as exc:
            comfy_err = str(exc)[:200]

        env_py = (os.environ.get("AI_VIDEO_IMAGE_PYTHON") or "").strip()
        candidates = [Path(env_py)] if env_py else []
        candidates += [
            Path.home() / "miniconda3" / "bin" / "python",
            Path("/data5/ai-video-torch26/bin/python"),
        ]
        conda = next((c for c in candidates if c and c.exists()), None)
        if conda is None:
            from app.video.providers import ImageProvider

            meta = ImageProvider().generate(
                path, title=title, subtitle=subtitle, seed=seed, face_refs=face_refs, ip_adapter=ip_adapter
            )
            if comfy_err:
                meta["comfy_error"] = comfy_err
            return meta

        repo = Path(__file__).resolve().parents[2]
        meta_out = path.with_suffix(".meta.json")
        cmd = [
            str(conda),
            "-m",
            "app.video.flux_worker",
            "--out",
            str(path),
            "--prompt",
            prompt_text[:800],
            "--seed",
            str(seed_i),
            "--width",
            str(int(width or 1024)),
            "--height",
            str(int(height or 576)),
            "--steps",
            "4",
            "--meta-out",
            str(meta_out),
        ]
        env = os.environ.copy()
        env["PYTHONPATH"] = str(repo) + os.pathsep + env.get("PYTHONPATH", "")
        env["HF_ENDPOINT"] = env.get("HF_ENDPOINT") or "https://hf-mirror.com"
        env["TORCH_CUDNN_V8_API_DISABLED"] = "1"
        try:
            subprocess.run(
                cmd,
                check=True,
                cwd=str(repo),
                env=env,
                capture_output=True,
                text=True,
                timeout=600,
            )
            if meta_out.exists():
                meta = json.loads(meta_out.read_text(encoding="utf-8"))
            else:
                meta = {"ok": path.is_file(), "provider": "flux-schnell", "path": str(path)}
            # No-face path (scene BG / cast sheet): plain Flux, no IP-Adapter.
            meta.setdefault("ip_adapter_applied", False)
            meta.setdefault("face_ids", [f.get("face_id") for f in (face_refs or []) if f.get("face_id")])
            meta.setdefault("face_match", None)
            meta["flux_note"] = "无脸场景/BG：纯 Flux，未使用 IP-Adapter。"
            if face_refs and path.is_file():
                try:
                    from app.video.face_sim import enrich_meta_face_match

                    meta = enrich_meta_face_match(
                        meta, gen_path=path, face_refs=face_refs, video_root=video_root
                    )
                except Exception:
                    pass
            meta_out.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            return meta
        except Exception as exc:
            # soft fall through to SDXL (no-face shots only; face-lock returned/raised above)
            try:
                from app.video.local_image import LocalSDXLImageProvider, available

                if available():
                    meta = LocalSDXLImageProvider().generate(
                        path,
                        title=title,
                        subtitle=subtitle,
                        seed=seed,
                        face_refs=face_refs,
                        ip_adapter=ip_adapter or {"enabled": True, "weight": 0.60},
                        video_root=video_root,
                        negative=negative,
                        width=width,
                        height=height,
                    )
                    meta["provider"] = "flux→sdxl"
                    meta["flux_error"] = str(exc)[:300]
                    return meta
            except Exception:
                pass
            from app.video.providers import ImageProvider

            meta = ImageProvider().generate(
                path, title=title, subtitle=subtitle or "flux-fallback", seed=seed, face_refs=face_refs
            )
            meta["provider"] = "flux-fallback-placeholder"
            meta["error"] = str(exc)[:300]
            return meta


def try_generate_flux(
    path: Path,
    *,
    prompt: str,
    seed: int = 0,
    width: int = 1024,
    height: int = 576,
    steps: int = 4,
) -> dict | None:
    """Best-effort Flux schnell generate. Returns meta or None if unavailable."""
    root = resolve_flux_root()
    if root is None:
        return None
    try:
        import torch
        from diffusers import FluxPipeline
    except Exception as exc:
        return {"ok": False, "provider": "flux", "error": f"deps: {exc}", "root": str(root)}

    if not torch.cuda.is_available():
        return {"ok": False, "provider": "flux", "error": "cuda_required", "root": str(root)}

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
    try:
        pipe = FluxPipeline.from_pretrained(str(root), torch_dtype=dtype)
        # 40GB-class: sequential CPU offload keeps headroom next to Wan
        if hasattr(pipe, "enable_model_cpu_offload"):
            pipe.enable_model_cpu_offload()
        else:
            pipe = pipe.to("cuda")
        generator = torch.Generator(device="cuda").manual_seed(int(seed) & 0xFFFFFFFF)
        out = pipe(
            prompt=(prompt or "cinematic still")[:800],
            num_inference_steps=max(1, min(8, int(steps))),
            guidance_scale=0.0,
            width=int(width),
            height=int(height),
            generator=generator,
        ).images[0]
        out.save(path)
        meta = {
            "ok": True,
            "provider": "flux-schnell",
            "root": str(root),
            "path": str(path),
            "width": width,
            "height": height,
            "steps": steps,
        }
        path.with_suffix(".meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return meta
    except Exception as exc:
        return {"ok": False, "provider": "flux", "error": str(exc)[:400], "root": str(root)}
    finally:
        try:
            import torch

            torch.cuda.empty_cache()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# ComfyUI: FLUX.1-schnell + InstantX Flux IP-Adapter (proven workflow, t43u)
# Template: artifacts/flux-ipadapter-t43u/workflow_flux_ipadapter_api.json
# ---------------------------------------------------------------------------

FLUX_IPA_WORKFLOW = (
    Path(__file__).resolve().parents[2]
    / "artifacts"
    / "flux-ipadapter-t43u"
    / "workflow_flux_ipadapter_api.json"
)
# Flux IP-Adapter 权重区间（与 face_weights 统一口径）：0.55–0.65，默认 0.60。
# 过高会诱发双脸套娃/叠脸重影；过低脸锁不住。
FLUX_IPA_WEIGHT_MIN = 0.55
FLUX_IPA_WEIGHT_MAX = 0.65
FLUX_IPA_WEIGHT_DEFAULT = 0.60
FLUX_IPA_SOLO_PREFIX = "solo, 1 character only, single person, one face only, "


def comfy_base_url() -> str:
    return (
        os.environ.get("COMFYUI_URL") or os.environ.get("AI_VIDEO_COMFYUI") or "http://127.0.0.1:8188"
    ).rstrip("/")


def resolve_flux_ipa_weight(ip_adapter: dict | None = None) -> float:
    """Flux IP-Adapter weight: env > ip_adapter['flux_weight'] > 0.60,
    最终强制夹在 0.55–0.65，避免过高产生双脸套娃/叠脸。"""
    for cand in (os.environ.get("AI_VIDEO_FLUX_IP_WEIGHT"), (ip_adapter or {}).get("flux_weight")):
        if cand in (None, ""):
            continue
        try:
            w = float(cand)
            return max(FLUX_IPA_WEIGHT_MIN, min(FLUX_IPA_WEIGHT_MAX, w))
        except (TypeError, ValueError):
            continue
    return FLUX_IPA_WEIGHT_DEFAULT


def compose_flux_ipa_prompt(prompt: str, *, negative: str = "") -> str:
    """Flux 锁脸 Prompt：solo 前缀 + 纯视觉描述 + 强制 avoid 负面词尾巴。"""
    from app.video.prompt_guard import flux_avoid_suffix, sanitize_scene_camera_terms, sanitize_visual_prompt

    p = sanitize_visual_prompt(prompt) or "cinematic still"
    if "empty scene" in p.lower() or "no humans" in p.lower():
        p = sanitize_scene_camera_terms(p) or p
    # 单脸镜头：把 prompt 里「朋友/旁人在旁边听」的字面描述删掉，
    # 否则 Flux 会把听者画进画面，导致首帧多脸被硬闸拦死（镜外听者只保留画外音）。
    p = re.sub(
        r"(?i)(?:[,;.]?\s*)(?:while\s+|as\s+|and\s+)?(?:his\s+|her\s+|the\s+)?"
        r"(?:friends|others|other characters|villagers|onlookers|companions|people)\s+"
        r"(?:nearby\s+)?(?:listen|listening|watch|watching|gather|gathering|follow|following|surround|surrounding)\b[^.;]*[.;]?",
        " ",
        p,
    )
    p = re.sub(
        r"(?i)(?:[,;.]?\s*)addressing\s+(?:a\s+)?group\s+of\s+(?:friends|people|children)[^.;]*[.;]?",
        " ",
        p,
    )
    p = re.sub(r"\s{2,}", " ", p).strip(" ,") or "cinematic still"
    low = p.lower()
    # 画幅词必须放在最前面：后面的主体/表演描述较长时，末尾的 16:9 会被长度裁剪吃掉，
    # 导致输出变成默认竖图 768x1024。
    aspect_prefix = ""
    if "9:16" in low or "vertical" in low or "portrait frame" in low:
        aspect_prefix = "9:16 vertical, "
    elif "16:9" in low or "widescreen" in low:
        aspect_prefix = "16:9 widescreen, "
    if aspect_prefix and aspect_prefix.lower() not in low:
        p = aspect_prefix + p
    low = p.lower()
    if not (low.startswith("solo") or "single person" in low or "1 character only" in low):
        p = FLUX_IPA_SOLO_PREFIX + p
    avoid = flux_avoid_suffix()
    # 单脸镜头禁止任何背景路人/朋友群入画（单图 IP-Adapter 只锁得住一张脸）
    avoid = avoid.rstrip(".") + ", other people, group of friends, crowd, onlookers, background people, extra person."
    if negative and negative.strip():
        avoid = avoid + " Extra avoid: " + negative.strip()
    # 控制总长（T5 512 token）：主体最多 ~1100 字符，负面尾巴必须完整保留
    body = p[:1100].rstrip(" ,")
    return f"{body} {avoid}"[:1600]


def flux_ipa_size(prompt: str = "") -> tuple[int, int]:
    """Default = proven workflow 768x1024 (9:16). Landscape only if prompt says 16:9."""
    try:
        w = int(os.environ.get("AI_VIDEO_FLUX_IPA_WIDTH") or 0)
        h = int(os.environ.get("AI_VIDEO_FLUX_IPA_HEIGHT") or 0)
        if w > 0 and h > 0:
            return w - w % 16, h - h % 16
    except ValueError:
        pass
    if "16:9" in (prompt or ""):
        return 1024, 576
    return 768, 1024


def resolve_face_ref_path(face_refs, video_root=None) -> Path | None:
    """First existing cast reference image (same resolution rules as the SDXL path)."""
    for fr in face_refs or []:
        for rel in (fr or {}).get("ref_images") or []:
            p = Path(rel)
            if not p.is_absolute() and video_root is not None:
                p = Path(video_root) / rel
            if p.is_file() and p.stat().st_size > 800:
                return p.resolve()
    return None


def resolve_face_refs_all(face_refs, video_root=None) -> list[tuple[str, Path]]:
    """按 cast 顺序返回**全部**定妆参考图 [(face_id, path), ...]。

    单人镜只取第一张；多人同框需要每一张都交给 ReActor 按位置替换。
    """
    out: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for idx, fr in enumerate(face_refs or []):
        fid = str((fr or {}).get("face_id") or (fr or {}).get("name") or f"cast_{idx}")
        for rel in (fr or {}).get("ref_images") or []:
            p = Path(rel)
            if not p.is_absolute() and video_root is not None:
                p = Path(video_root) / rel
            if p.is_file() and p.stat().st_size > 800:
                key = str(p.resolve())
                if key not in seen:
                    seen.add(key)
                    out.append((fid, p.resolve()))
                break
    return out


_MULTI_SOLO_RE = re.compile(
    r"\b(solo|single person|single character|1 character only|one person only)\b", re.IGNORECASE
)


def compose_flux_multiperson_prompt(prompt: str, count: int = 2, *, negative: str = "") -> str:
    """多人同框的 Flux 文案：清掉 solo 前缀，明确「同一画面两个人」。

    Flux 这一路**不传任何面部参考图**，只画动作/站位/光位；
    脸由 ReActor 按 cast 顺序（从左到右）逐一替换（只保留这一种锁脸方式）。
    """
    from app.video.prompt_guard import flux_avoid_suffix, sanitize_visual_prompt

    p = _MULTI_SOLO_RE.sub(" ", sanitize_visual_prompt(str(prompt or "")))
    p = re.sub(r"\s{2,}", " ", p).strip(" ,") or "two colleagues in the same room"
    low = p.lower()
    head = ""
    _NUM_WORDS = {2: "two", 3: "three", 4: "four", 5: "five"}
    word = _NUM_WORDS.get(count, str(count))
    if "two people" not in low and "both" not in low and count == 2:
        head = "two people in the same frame, "
    elif count > 2 and "group" not in low and "wide shot" not in low:
        head = f"{word} people in the same frame, "
    if count == 2 and "over-the-shoulder" not in low and "two-shot" not in low:
        head += "two-shot medium shot, "
    # 多人镜头要精确人数：强制「只有 N 张脸、画面边缘不要再塞人」。
    if count > 1:
        head += f"exactly {word} people in frame, exactly {word} faces, no extra person at the edges, "
    avoid = flux_avoid_suffix()
    # 「multiple faces」对多人同框是自相矛盾的正向提示（N>1 本来就是多张脸），
    # 会诱发 Flux 多画/少画人头，多人镜头从 Avoid 列表里剔除。
    if count > 1:
        avoid = re.sub(r",\s*multiple faces\b", "", avoid)
        # 多人镜头额外禁止背景路人/多余头脸，避免 Face 数量超出 cast 被硬闸拦截
        avoid = avoid.rstrip(".") + ", extra people, background people, crowd, onlookers, silhouettes."
    # avoid 去重：negative 往往与 flux_avoid_suffix 大量重复，去重后把省下的
    # 字符预算留给正向主体描述（否则 cast 外貌/道具会被 960 截断吃掉）。
    seen_avoid: set[str] = set()
    avoid_bits: list[str] = []
    for clause in re.split(r"[,;]", (avoid + ", " + (negative or "")).replace("Extra avoid:", ",").replace("Avoid:", ",")):
        c = clause.strip().strip(".").strip()
        if not c:
            continue
        key = c.lower()
        if key in seen_avoid:
            continue
        seen_avoid.add(key)
        avoid_bits.append(c)
    avoid = "Avoid: " + (", ".join(avoid_bits) + "." if avoid_bits else "")
    tail = ""
    if count > 1:
        tail = (
            f", only {word} figures total in the entire frame, exactly {word} faces visible, "
            "no other children or adults anywhere in the background"
        )
    budget = max(760, 1580 - len(avoid) - len(tail))
    body = (head + p)[:budget].rstrip(" ,")
    return (body + tail + " " + avoid)[:1600]


def _multi_person_strict() -> bool:
    val = str(os.environ.get("AI_VIDEO_MULTI_STRICT", "1")).strip().lower()
    return val not in {"0", "false", "no", "off"}


def generate_flux_multiperson_comfy(
    path: Path,
    *,
    prompt: str,
    refs: list[tuple[str, Path]],
    seed: int = 0,
    width: int | None = None,
    height: int | None = None,
    steps: int = 4,
    timeout: float | None = None,
    strict: bool | None = None,
    negative: str = "",
) -> dict:
    """多人同框：Flux 只画「两个人/一群人」→ ReActor 按位置换脸。

    刻意不做「双 IP-Adapter」：InstantX 这一路是单图输入，硬塞两张脸会糊成双胞胎。
    """
    path = Path(path)
    strict = _multi_person_strict() if strict is None else bool(strict)
    from app.video import face_swap

    if strict and not face_swap.face_swap_available():
        raise RuntimeError(face_swap.install_hint())

    prompt_mp = compose_flux_multiperson_prompt(prompt, len(refs), negative=negative)
    meta = generate_flux_t2i_comfy(
        path,
        prompt=prompt_mp,
        seed=seed,
        width=width,
        height=height,
        steps=steps,
        timeout=timeout,
        already_guarded=True,
    )
    meta["route"] = "flux-t2i-multiperson"
    meta["face_ids"] = [fid for fid, _ in refs]
    meta["multi_person"] = True
    meta["multi_person_faces"] = len(refs)
    swap_error = ""
    swap_meta: dict = {}
    if face_swap.face_swap_available():
        swaps = [
            {"ref_path": p, "input_faces_index": i, "name": fid, "face_id": fid}
            for i, (fid, p) in enumerate(refs)
        ]
        try:
            swap_meta = face_swap.swap_faces_in_image(
                path, swaps=swaps, tag=path.stem[-10:] or "mp"
            )
        except Exception as exc:  # 节点在但执行失败：同样是「没换脸」，不许假装成功
            swap_error = f"reactor_error: {str(exc)[:300]}"
    else:
        swap_error = "reactor_missing"

    swap_ok = bool(swap_meta.get("ok"))
    meta["face_swap"] = swap_meta
    meta["face_swap_applied"] = swap_ok
    meta["ip_adapter_applied"] = swap_ok
    meta["ip_adapter_model"] = "reactor-face-swap" if swap_ok else ""
    if swap_ok:
        meta["route"] = "flux-t2i-react"
        meta["face_ref"] = str(refs[0][1]) if refs else ""
    else:
        meta["multi_person_degraded"] = True
        meta["face_swap_error"] = swap_error
        meta["face_swap_hint"] = face_swap.install_hint()
        if strict:
            raise RuntimeError(
                f"多人同框换脸失败（{swap_error}）：Flux 已画出多人，但没有 ReActor 就无法锁定每个人的脸。"
                f"请安装 ReActor 后重试，或设 AI_VIDEO_MULTI_STRICT=0 先跑通队列（画面会标 multi_person_degraded）。"
            )
    path.with_suffix(".meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta



def _comfy_up(base: str, timeout: float = 3.0) -> bool:
    import urllib.request

    try:
        with urllib.request.urlopen(base + "/system_stats", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def _comfy_upload_image(base: str, src: Path, name: str) -> str:
    import urllib.request
    import uuid

    boundary = "----aivideo" + uuid.uuid4().hex
    data = Path(src).read_bytes()
    suffix = Path(src).suffix.lower() or ".png"
    ctype = "image/jpeg" if suffix in {".jpg", ".jpeg"} else "image/png"
    parts = []
    parts.append(
        (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{name}\"\r\n"
            f"Content-Type: {ctype}\r\n\r\n"
        ).encode()
        + data
        + b"\r\n"
    )
    for k, v in (("overwrite", "true"), ("type", "input")):
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
        )
    body = b"".join(parts) + f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        base + "/upload/image",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        info = json.loads(r.read().decode("utf-8"))
    sub = info.get("subfolder") or ""
    fname = info.get("name") or name
    return f"{sub}/{fname}" if sub else fname


def build_flux_t2i_workflow(
    *,
    prompt: str,
    seed: int,
    width: int,
    height: int,
    steps: int = 4,
    filename_prefix: str = "panel_flux_t2i",
    template: Path | None = None,
) -> dict:
    """Flux.1-schnell 纯文生图：去掉 IP-Adapter 三节点，UNET 直连 guider。

    定妆 / 场景 BG 不需要人脸参考时走这条：不锁任何参考图，画风完全由
    正向 prompt 决定，避免「旧图把画风带回二次元」。
    """
    wf = json.loads(Path(template or FLUX_IPA_WORKFLOW).read_text(encoding="utf-8"))
    removed = {"50", "78", "79"}
    wf = {k: v for k, v in wf.items() if k not in removed}
    # 模板里 BasicScheduler(17) / BasicGuider(22) 的 model 都指向 IP-Adapter 链(79)；
    # 删掉锁脸节点后必须改回直连 UNET(12)，否则 ComfyUI 报 KeyError '79' 拒绝工作流。
    for node in wf.values():
        inputs = node.get("inputs") or {}
        for key, val in list(inputs.items()):
            if isinstance(val, list) and len(val) == 2 and str(val[0]) in removed:
                inputs[key] = ["12", 0]
    wf["22"]["inputs"]["model"] = ["12", 0]
    wf["17"]["inputs"]["model"] = ["12", 0]
    wf["87"]["inputs"]["text"] = prompt
    wf["25"]["inputs"]["noise_seed"] = int(seed) & 0xFFFFFFFFFFFFFFFF
    wf["17"]["inputs"]["steps"] = int(steps)
    wf["77"]["inputs"]["width"] = int(width)
    wf["77"]["inputs"]["height"] = int(height)
    wf["9"]["inputs"]["filename_prefix"] = filename_prefix
    return wf


def _comfy_submit_and_fetch(
    *,
    base: str,
    workflow: dict,
    path: Path,
    timeout: float,
    tag: str,
) -> dict:
    """Submit a workflow, wait for completion, download the first output image."""
    import time
    import urllib.error
    import urllib.parse
    import urllib.request

    req = urllib.request.Request(
        base + "/prompt",
        data=json.dumps({"prompt": workflow, "client_id": "aivideo-panel-" + tag}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            sub = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:  # type: ignore[attr-defined]
        raise RuntimeError(f"ComfyUI 拒绝工作流：{exc.read().decode('utf-8', 'replace')[:500]}") from None
    pid = sub.get("prompt_id")
    if not pid:
        raise RuntimeError(f"ComfyUI 未返回 prompt_id：{str(sub)[:300]}")

    deadline = time.time() + timeout
    entry: dict = {}
    while time.time() < deadline:
        with urllib.request.urlopen(base + f"/history/{pid}", timeout=30) as r:
            hist = json.loads(r.read().decode("utf-8"))
        entry = hist.get(pid) or {}
        status = entry.get("status") or {}
        if entry.get("outputs") or status.get("completed") or status.get("status_str") == "error":
            break
        time.sleep(1.5)
    else:
        raise RuntimeError(f"ComfyUI Flux 超时（{int(timeout)}s），prompt_id={pid}")

    status = entry.get("status") or {}
    if status.get("status_str") == "error":
        msgs = [m for m in (status.get("messages") or []) if m and m[0] == "execution_error"]
        raise RuntimeError(f"ComfyUI Flux 执行失败：{json.dumps(msgs, ensure_ascii=False)[:600]}")

    images = []
    for node_out in (entry.get("outputs") or {}).values():
        images.extend(node_out.get("images") or [])
    images = [im for im in images if (im.get("type") or "output") == "output"] or images
    if not images:
        raise RuntimeError(f"ComfyUI 完成但没有输出图片，prompt_id={pid}")
    im = images[0]
    q = urllib.parse.urlencode(
        {"filename": im.get("filename"), "subfolder": im.get("subfolder") or "", "type": im.get("type") or "output"}
    )
    with urllib.request.urlopen(base + "/view?" + q, timeout=120) as r:
        path.write_bytes(r.read())
    if not path.is_file() or path.stat().st_size < 800:
        raise RuntimeError("ComfyUI 输出图片下载失败或为空")
    return {"prompt_id": pid, "output": im}


def generate_flux_t2i_comfy(
    path: Path,
    *,
    prompt: str,
    seed: int = 0,
    width: int | None = None,
    height: int | None = None,
    steps: int = 4,
    timeout: float | None = None,
    negative: str = "",
    already_guarded: bool = False,
) -> dict:
    """ComfyUI Flux.1-schnell 文生图（无 IP-Adapter）。失败抛异常，由调用方决定降级。"""
    import uuid

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    base = comfy_base_url()
    if not FLUX_IPA_WORKFLOW.is_file():
        raise RuntimeError(f"Flux 工作流模板缺失：{FLUX_IPA_WORKFLOW}")
    if not _comfy_up(base):
        raise RuntimeError(f"ComfyUI 不在线（{base}）")
    from app.video.prompt_guard import flux_avoid_suffix, sanitize_scene_camera_terms, sanitize_visual_prompt

    full_prompt = (prompt or "").strip() or "cinematic still"
    if not already_guarded:
        full_prompt = sanitize_visual_prompt(full_prompt) or "cinematic still"
        if "empty scene" in full_prompt.lower() or "no humans" in full_prompt.lower():
            full_prompt = sanitize_scene_camera_terms(full_prompt) or full_prompt
        avoid = flux_avoid_suffix()
        if negative and negative.strip():
            avoid += " Extra avoid: " + negative.strip()
        full_prompt = (full_prompt[:1100].rstrip(" ,") + " " + avoid)[:1600]
    # 纯文生图不能沿用 IP-Adapter 的 "solo, 1 character only" 前缀：
    # 场景空镜要求 empty scene, no humans，加了 solo 反而凭空生成一个人。
    if not width or not height:
        width, height = flux_ipa_size(prompt)
    timeout = float(timeout or os.environ.get("AI_VIDEO_FLUX_T2I_TIMEOUT") or 600)
    tag = uuid.uuid4().hex[:10]
    wf = build_flux_t2i_workflow(
        prompt=full_prompt,
        seed=seed,
        width=width,
        height=height,
        steps=steps,
        filename_prefix=f"panel_flux_t2i_{tag}",
    )
    got = _comfy_submit_and_fetch(base=base, workflow=wf, path=path, timeout=timeout, tag=tag)
    return {
        "ok": True,
        "provider": "comfyui-flux",
        "route": "flux-comfy-t2i",
        "path": str(path),
        "prompt": full_prompt,
        "seed": int(seed),
        "width": int(width),
        "height": int(height),
        "steps": int(steps),
        "ip_adapter_applied": False,
        "ip_adapter_model": "",
        "face_ref": "",
        "comfyui_url": base,
        "comfy_prompt_id": got["prompt_id"],
        "comfy_output": got["output"],
        "workflow_template": str(FLUX_IPA_WORKFLOW),
        "flux_note": "无脸参考：ComfyUI Flux 纯文生图（未使用 IP-Adapter，画风只由 prompt 决定）。",
    }


def build_flux_ipa_workflow(
    *,
    prompt: str,
    image_name: str,
    seed: int,
    weight: float,
    width: int,
    height: int,
    steps: int = 4,
    filename_prefix: str = "panel_flux_ipa",
    template: Path | None = None,
) -> dict:
    wf = json.loads(Path(template or FLUX_IPA_WORKFLOW).read_text(encoding="utf-8"))
    wf["50"]["inputs"]["image"] = image_name
    wf["79"]["inputs"]["weight"] = float(weight)
    wf["87"]["inputs"]["text"] = prompt
    wf["25"]["inputs"]["noise_seed"] = int(seed) & 0xFFFFFFFFFFFFFFFF
    wf["17"]["inputs"]["steps"] = int(steps)
    wf["77"]["inputs"]["width"] = int(width)
    wf["77"]["inputs"]["height"] = int(height)
    wf["9"]["inputs"]["filename_prefix"] = filename_prefix
    return wf


def generate_flux_ipadapter_comfy(
    path: Path,
    *,
    prompt: str,
    face_ref: Path,
    seed: int = 0,
    weight: float | None = None,
    width: int | None = None,
    height: int | None = None,
    steps: int = 4,
    timeout: float | None = None,
    negative: str = "",
    video_root: Path | None = None,
) -> dict:
    """Run the proven ComfyUI Flux + IP-Adapter workflow. Raises on any failure (no SDXL fallback)."""
    import time
    import urllib.error
    import urllib.parse
    import urllib.request
    import uuid

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    base = comfy_base_url()
    if not FLUX_IPA_WORKFLOW.is_file():
        raise RuntimeError(f"Flux IP-Adapter 工作流模板缺失：{FLUX_IPA_WORKFLOW}")
    if not _comfy_up(base):
        raise RuntimeError(f"ComfyUI 不在线（{base}），锁脸分镜需要 ComfyUI 跑 Flux + IP-Adapter，不回退 SDXL")
    face_ref = Path(face_ref)
    if not face_ref.is_file():
        raise RuntimeError(f"定妆参考图不存在：{face_ref}")

    # 参考图必须是干净裁切的正脸母版：取最大正脸裁成单人方形母版（源母版不改）
    from app.video.vision_guard import prepare_clean_face_ref

    clean_info = prepare_clean_face_ref(face_ref)
    ip_ref = Path(str(clean_info.get("path") or face_ref))
    if not ip_ref.is_file():
        ip_ref = face_ref

    weight = FLUX_IPA_WEIGHT_DEFAULT if weight is None else float(weight)
    weight = max(FLUX_IPA_WEIGHT_MIN, min(FLUX_IPA_WEIGHT_MAX, weight))
    full_prompt = compose_flux_ipa_prompt(prompt, negative=negative)
    if not width or not height:
        width, height = flux_ipa_size(full_prompt)
    timeout = float(timeout or os.environ.get("AI_VIDEO_FLUX_IPA_TIMEOUT") or 900)

    tag = uuid.uuid4().hex[:10]
    uploaded = _comfy_upload_image(base, ip_ref, f"panel_faceref_{tag}{ip_ref.suffix.lower() or '.png'}")
    try:
        _env_steps = int(os.environ.get("AI_VIDEO_FLUX_IPA_STEPS") or 0)
    except ValueError:
        _env_steps = 0
    if _env_steps > 0:
        steps = _env_steps
    wf = build_flux_ipa_workflow(
        prompt=full_prompt,
        image_name=uploaded,
        seed=seed,
        weight=weight,
        width=width,
        height=height,
        steps=steps,
        filename_prefix=f"panel_flux_ipa_{tag}",
    )
    req = urllib.request.Request(
        base + "/prompt",
        data=json.dumps({"prompt": wf, "client_id": "aivideo-panel-" + tag}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            sub = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:  # type: ignore[attr-defined]
        raise RuntimeError(f"ComfyUI 拒绝工作流：{exc.read().decode('utf-8', 'replace')[:500]}") from None
    pid = sub.get("prompt_id")
    if not pid:
        raise RuntimeError(f"ComfyUI 未返回 prompt_id：{str(sub)[:300]}")

    deadline = time.time() + timeout
    entry: dict = {}
    while time.time() < deadline:
        with urllib.request.urlopen(base + f"/history/{pid}", timeout=30) as r:
            hist = json.loads(r.read().decode("utf-8"))
        entry = hist.get(pid) or {}
        status = entry.get("status") or {}
        if entry.get("outputs") or status.get("completed") or status.get("status_str") == "error":
            break
        time.sleep(1.5)
    else:
        raise RuntimeError(f"ComfyUI Flux IP-Adapter 超时（{int(timeout)}s），prompt_id={pid}")

    status = entry.get("status") or {}
    if status.get("status_str") == "error":
        msgs = [m for m in (status.get("messages") or []) if m and m[0] == "execution_error"]
        raise RuntimeError(f"ComfyUI Flux IP-Adapter 执行失败：{json.dumps(msgs, ensure_ascii=False)[:600]}")

    images = []
    for node_out in (entry.get("outputs") or {}).values():
        images.extend(node_out.get("images") or [])
    images = [im for im in images if (im.get("type") or "output") == "output"] or images
    if not images:
        raise RuntimeError(f"ComfyUI 完成但没有输出图片，prompt_id={pid}")
    im = images[0]
    q = urllib.parse.urlencode(
        {"filename": im.get("filename"), "subfolder": im.get("subfolder") or "", "type": im.get("type") or "output"}
    )
    with urllib.request.urlopen(base + "/view?" + q, timeout=120) as r:
        path.write_bytes(r.read())
    if not path.is_file() or path.stat().st_size < 800:
        raise RuntimeError("ComfyUI 输出图片下载失败或为空")

    return {
        "ok": True,
        "provider": "comfyui-flux-ipadapter",
        "route": "flux-ipadapter-comfy",
        "path": str(path),
        "prompt": full_prompt,
        "seed": int(seed),
        "width": int(width),
        "height": int(height),
        "steps": int(steps),
        "ip_adapter_applied": True,
        "ip_adapter_model": "flux-ip-adapter (InstantX) + siglip-so400m",
        "ip_weight": float(weight),
        "face_ref": str(face_ref),
        "face_ref_ip": str(ip_ref),
        "face_ref_clean": clean_info,
        "negative_forced": negative,
        "comfyui_url": base,
        "comfy_prompt_id": pid,
        "comfy_output": im,
        "workflow_template": str(FLUX_IPA_WORKFLOW),
    }

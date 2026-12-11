"""P1 pave: local Flux.1-schnell adapter (diffusers) with CPU offload; falls back soft.

ComfyUI+Flux workflow can take over when COMFYUI_URL is up; this module is the
offline path so定妆/分镜 can prefer Flux when AI_VIDEO_IMAGE=flux and weights exist.
"""

from __future__ import annotations

import json
import os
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
    ) -> dict:
        import json
        import subprocess

        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        face_ref = resolve_face_ref_path(face_refs, video_root)
        ip_enabled = bool((ip_adapter or {}).get("enabled", True)) if ip_adapter is not None else True
        if face_ref is not None and ip_enabled:
            seed_i = abs(hash(seed or title or "flux-ipa")) % (2**31 - 1)
            meta = generate_flux_ipadapter_comfy(
                path,
                prompt=subtitle or title or "cinematic still",
                face_ref=face_ref,
                seed=seed_i,
                weight=resolve_flux_ipa_weight(ip_adapter),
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
        env_py = (os.environ.get("AI_VIDEO_IMAGE_PYTHON") or "").strip()
        conda = Path(env_py) if env_py else (Path.home() / "miniconda3" / "bin" / "python")
        if not conda.exists():
            from app.video.providers import ImageProvider

            return ImageProvider().generate(
                path, title=title, subtitle=subtitle, seed=seed, face_refs=face_refs, ip_adapter=ip_adapter
            )

        repo = Path(__file__).resolve().parents[2]
        meta_out = path.with_suffix(".meta.json")
        seed_i = abs(hash(seed or title or "flux")) % (2**31 - 1)
        cmd = [
            str(conda),
            "-m",
            "app.video.flux_worker",
            "--out",
            str(path),
            "--prompt",
            (subtitle or title or "cinematic still")[:800],
            "--seed",
            str(seed_i),
            "--width",
            "1024",
            "--height",
            "576",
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
                        ip_adapter=ip_adapter or {"enabled": True, "weight": 0.85},
                        video_root=video_root,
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
# Weight proven in the successful 0.7 run. SDXL RefOnly weights (clamped 0.30-0.45
# by face_weights) are NOT reused: they are a different scale.
FLUX_IPA_WEIGHT_DEFAULT = 0.7
FLUX_IPA_SOLO_PREFIX = "solo, 1 character only, single person, "


def comfy_base_url() -> str:
    return (
        os.environ.get("COMFYUI_URL") or os.environ.get("AI_VIDEO_COMFYUI") or "http://127.0.0.1:8188"
    ).rstrip("/")


def resolve_flux_ipa_weight(ip_adapter: dict | None = None) -> float:
    """Flux IP-Adapter weight: env AI_VIDEO_FLUX_IP_WEIGHT > ip_adapter['flux_weight'] > 0.7."""
    for cand in (os.environ.get("AI_VIDEO_FLUX_IP_WEIGHT"), (ip_adapter or {}).get("flux_weight")):
        if cand in (None, ""):
            continue
        try:
            return max(0.0, min(2.0, float(cand)))
        except (TypeError, ValueError):
            continue
    return FLUX_IPA_WEIGHT_DEFAULT


def compose_flux_ipa_prompt(prompt: str) -> str:
    """Same prompt shape as the successful ComfyUI run: solo prefix + English scene text."""
    p = (prompt or "").strip() or "cinematic still"
    low = p.lower()
    if low.startswith("solo") or "single person" in low or "1 character only" in low:
        return p[:1500]
    return (FLUX_IPA_SOLO_PREFIX + p)[:1500]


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

    weight = FLUX_IPA_WEIGHT_DEFAULT if weight is None else float(weight)
    full_prompt = compose_flux_ipa_prompt(prompt)
    if not width or not height:
        width, height = flux_ipa_size(prompt)
    timeout = float(timeout or os.environ.get("AI_VIDEO_FLUX_IPA_TIMEOUT") or 900)

    tag = uuid.uuid4().hex[:10]
    uploaded = _comfy_upload_image(base, face_ref, f"panel_faceref_{tag}{face_ref.suffix.lower() or '.png'}")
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
        "comfyui_url": base,
        "comfy_prompt_id": pid,
        "comfy_output": im,
        "workflow_template": str(FLUX_IPA_WORKFLOW),
    }

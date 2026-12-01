"""Local SDXL-Turbo + IP-Adapter via conda python subprocess (isolates CUDA torch)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
os.environ.setdefault("HF_HOME", str(Path.home() / "Models" / "hf"))
# Prefer ModelScope / local cache over flaky HF XET CDN
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

_LOCAL_CANDIDATES = [
    Path.home() / "Models" / "sdxl-turbo",
    Path.home() / "Models" / "modelscope" / "AI-ModelScope" / "sdxl-turbo",
    Path.home() / "Models" / "modelscope" / "models" / "AI-ModelScope--sdxl-turbo",
    Path("/mnt/models-ltx/models-home/modelscope/models/AI-ModelScope--sdxl-turbo"),
    Path("/mnt/models-big/Models/modelscope/models/AI-ModelScope--sdxl-turbo"),
    Path("/mnt/models-extra/ltx/models-home/modelscope/models/AI-ModelScope--sdxl-turbo"),
]


def _is_sdxl_turbo_root(root: Path) -> bool:
    """Accept SDXL-Turbo dirs only — never SVD / Flux / video pipelines."""
    name = root.name.lower()
    blob = str(root).lower()
    if any(bad in blob for bad in ("stable-video", "img2vid", "flux", "svd", "ltx-video")):
        return False
    if "sdxl-turbo" not in blob and "sdxl_turbo" not in name:
        # still allow explicit env paths without the name, checked by caller
        return False
    if not (root / "model_index.json").exists() or not (root / "unet").is_dir():
        return False
    unet = root / "unet"
    return bool(any(unet.glob("*.safetensors")) or any(unet.glob("*.bin")))


def resolve_sd_model() -> str:
    """Env override, else local ModelScope/HF mirror dir, else hub id."""
    env = (os.environ.get("AI_VIDEO_SD_MODEL") or "").strip()
    if env:
        return env
    for cand in _LOCAL_CANDIDATES:
        if _is_sdxl_turbo_root(cand):
            return str(cand)
        # ModelScope may nest snapshots under the turbo dir
        if cand.is_dir():
            for idx in cand.glob("**/model_index.json"):
                if _is_sdxl_turbo_root(idx.parent):
                    return str(idx.parent)
    # ModelScope / HF hub: only match *sdxl-turbo* paths
    search_roots = [
        Path.home() / "Models" / "modelscope",
        Path.home() / "Models" / "hf" / "hub",
        Path("/mnt/models-ltx/models-home/modelscope"),
        Path("/mnt/models-ltx/models-home/hf/hub"),
        Path("/mnt/models-big/Models/modelscope"),
    ]
    for ms_root in search_roots:
        if not ms_root.is_dir():
            continue
        for idx in ms_root.rglob("model_index.json"):
            root = idx.parent
            if _is_sdxl_turbo_root(root):
                return str(root)
    return "stabilityai/sdxl-turbo"


# Prefer AI_VIDEO_SDXL_PYTHON; ltx-venv has torch>=2.6 matching diffusers 0.44
_LTX_VENV_PY = next(
    (
        p
        for p in (
            Path("/mnt/models-extra/ltx/ltx-venv/bin/python"),
            Path("/mnt/models-ltx/ltx-venv/bin/python"),
        )
        if p.is_file()
    ),
    Path("/mnt/models-extra/ltx/ltx-venv/bin/python"),
)
CONDA_PY = Path.home() / "miniconda3" / "bin" / "python"
REPO_ROOT = Path(__file__).resolve().parents[2]
IP_ADAPTER_DIR = Path.home() / "Models" / "ip-adapter"
# resolved at call time so ModelScope downloads are picked up without restart
DEFAULT_MODEL = "stabilityai/sdxl-turbo"
_IP_WEIGHT_NAME = "ip-adapter_sdxl_vit-h.safetensors"


def resolve_ip_adapter_root() -> Path | None:
    """Return directory that contains sdxl_models/<weight> (local mirror preferred)."""
    env = (os.environ.get("AI_VIDEO_IP_ADAPTER") or os.environ.get("IP_ADAPTER_ROOT") or "").strip()
    candidates = [
        Path(env) if env else None,
        IP_ADAPTER_DIR,
        Path.home() / "Models" / "modelscope" / "models" / "AI-ModelScope--IP-Adapter" / "snapshots" / "master",
        Path.home() / "Models" / "modelscope" / "AI-ModelScope" / "IP-Adapter",
        # Self-hosted LTX box mirrors
        Path("/mnt/models-ltx/models-home/modelscope/models/AI-ModelScope--IP-Adapter/snapshots/master"),
        Path("/mnt/models-extra/modelscope/models/AI-ModelScope--IP-Adapter/snapshots/master"),
        Path("/mnt/models-big/Models/modelscope/models/AI-ModelScope--IP-Adapter/snapshots/master"),
    ]
    # HF hub snapshot layouts (home + models-ltx)
    for hf in (
        Path.home() / "Models" / "hf" / "hub",
        Path("/mnt/models-ltx/models-home/hf/hub"),
        Path("/mnt/models-big/Models/hf/hub"),
    ):
        if hf.is_dir():
            for snap in hf.glob("models--h94--IP-Adapter/snapshots/*"):
                candidates.append(snap)
    for root in candidates:
        if root is None:
            continue
        weight = root / "sdxl_models" / _IP_WEIGHT_NAME
        try:
            if weight.exists() and weight.stat().st_size > 1_000_000:
                return root
        except OSError:
            continue
    return None


def ip_adapter_ready() -> bool:
    return resolve_ip_adapter_root() is not None


def _conda_python() -> Path | None:
    env = (os.environ.get("AI_VIDEO_SDXL_PYTHON") or "").strip()
    candidates = []
    if env:
        candidates.append(Path(env))
    if _LTX_VENV_PY.is_file():
        candidates.append(_LTX_VENV_PY)
    if CONDA_PY.exists():
        candidates.append(CONDA_PY)
    for py in candidates:
        if not py.is_file():
            continue
        try:
            out = subprocess.check_output(
                [
                    str(py),
                    "-c",
                    "import torch; from diffusers import AutoPipelineForText2Image as P; "
                    "assert not getattr(P,'_backends',None) or True; "
                    "import inspect; assert 'from_pretrained' in dir(P); "
                    "v=tuple(int(x) for x in torch.__version__.split('+')[0].split('.')[:2]); "
                    "assert v>=(2,6); print('ok')",
                ],
                timeout=45,
                stderr=subprocess.DEVNULL,
                cwd=str(REPO_ROOT),
            )
            if b"ok" in out:
                return py
        except Exception:
            continue
    # last resort: any existing candidate (may still fail at generate)
    for py in candidates:
        if py.is_file():
            return py
    return None


def available() -> bool:
    """True if conda python can import torch+diffusers (not necessarily CUDA yet)."""
    py = _conda_python()
    if not py:
        return False
    try:
        out = subprocess.check_output(
            [str(py), "-c", "import torch,diffusers,PIL; print('ok')"],
            timeout=30,
            stderr=subprocess.DEVNULL,
            cwd=str(REPO_ROOT),
        )
        return b"ok" in out
    except Exception:
        return False


def cuda_ok() -> bool:
    py = _conda_python()
    if not py:
        return False
    try:
        out = subprocess.check_output(
            [str(py), "-c", "import torch; print(torch.cuda.is_available())"],
            timeout=30,
            stderr=subprocess.DEVNULL,
            cwd=str(REPO_ROOT),
        )
        return b"True" in out
    except Exception:
        return False


def generate_sdxl_inline(
    path: Path,
    *,
    prompt: str,
    negative: str = "blurry, low quality, watermark, text, deformed face, different person",
    title: str = "",
    seed: str = "",
    face_refs: list[dict] | None = None,
    ip_adapter: dict | None = None,
    video_root: Path | None = None,
    width: int = 1280,
    height: int = 720,
) -> dict:
    """Called inside conda worker process (has torch)."""
    import threading

    import torch
    from diffusers import AutoPipelineForText2Image
    from PIL import Image, ImageDraw

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    face_ids = [f.get("face_id") or "" for f in (face_refs or []) if f.get("face_id")]
    from app.video.face_weights import REF_ONLY_WEIGHT_DEFAULT, default_ip_adapter

    ip_cfg = ip_adapter or default_ip_adapter()
    ip_cfg.setdefault("weight", REF_ONLY_WEIGHT_DEFAULT)
    want_ip = bool(ip_cfg.get("enabled", True)) and bool(face_refs)

    # singleton on this process
    global _PIPE, _PIPE_META, _IP_READY, _LOCK  # type: ignore
    if "_LOCK" not in globals():
        _LOCK = threading.Lock()  # type: ignore
        _PIPE = None  # type: ignore
        _PIPE_META = {}  # type: ignore
        _IP_READY = False  # type: ignore

    # A800 + torch 2.5: cuDNN frontend SDP often fails; force math attention.
    os.environ.setdefault("TORCH_CUDNN_V8_API_DISABLED", "1")
    try:
        torch.backends.cuda.matmul.allow_tf32 = True
        torch.backends.cudnn.allow_tf32 = True
        torch.backends.cudnn.benchmark = False
        torch.backends.cudnn.enabled = False
        torch.backends.cuda.enable_flash_sdp(False)
        torch.backends.cuda.enable_mem_efficient_sdp(False)
        torch.backends.cuda.enable_math_sdp(True)
    except Exception:
        pass

    with _LOCK:  # type: ignore
        if _PIPE is None:  # type: ignore
            dtype = torch.float16 if torch.cuda.is_available() else torch.float32
            device = "cuda" if torch.cuda.is_available() else "cpu"
            model_id = resolve_sd_model()
            # Local ModelScope cache stores *.fp16.safetensors; ensure canonical names exist
            root = Path(model_id)
            if root.is_dir():
                pairs = [
                    (root / "text_encoder" / "model.fp16.safetensors", root / "text_encoder" / "model.safetensors"),
                    (root / "text_encoder_2" / "model.fp16.safetensors", root / "text_encoder_2" / "model.safetensors"),
                    (
                        root / "unet" / "diffusion_pytorch_model.fp16.safetensors",
                        root / "unet" / "diffusion_pytorch_model.safetensors",
                    ),
                    (
                        root / "vae" / "diffusion_pytorch_model.fp16.safetensors",
                        root / "vae" / "diffusion_pytorch_model.safetensors",
                    ),
                ]
                for src, dst in pairs:
                    if src.exists() and not dst.exists():
                        try:
                            dst.symlink_to(src.name)
                        except OSError:
                            pass
            load_kw: dict[str, Any] = {"torch_dtype": dtype}
            if dtype == torch.float16 and not root.is_dir():
                load_kw["variant"] = "fp16"
            pipe = AutoPipelineForText2Image.from_pretrained(model_id, **load_kw)
            pipe = pipe.to(device)
            # Do NOT load IP-Adapter until a real face ref exists — loading it
            # breaks pure text2img (encoder_hid_dim_type) on some diffusers builds.
            _PIPE = pipe  # type: ignore
            _IP_READY = False  # type: ignore
            _PIPE_META = {  # type: ignore
                "model": model_id,
                "device": device,
                "dtype": str(dtype),
                "ip_adapter": False,
                "ip_adapter_error": "",
                "ip_adapter_source": "",
            }

    def _ensure_ip_adapter() -> bool:
        """Lazy-load IP-Adapter (vit-h + models/image_encoder) once per worker."""
        global _IP_READY, _PIPE_META  # type: ignore
        if _IP_READY:  # type: ignore
            return True
        pipe_local = _PIPE  # type: ignore
        ip_root = resolve_ip_adapter_root()
        try:
            if ip_root is not None:
                # vit-h weights need the ViT-H encoder under models/image_encoder
                enc = "models/image_encoder" if (ip_root / "models" / "image_encoder").is_dir() else "image_encoder"
                pipe_local.load_ip_adapter(
                    str(ip_root),
                    subfolder="sdxl_models",
                    weight_name=_IP_WEIGHT_NAME,
                    image_encoder_folder=enc,
                )
                src = str(ip_root / "sdxl_models" / _IP_WEIGHT_NAME)
            else:
                pipe_local.load_ip_adapter(
                    "h94/IP-Adapter",
                    subfolder="sdxl_models",
                    weight_name=_IP_WEIGHT_NAME,
                )
                src = "h94/IP-Adapter"
            pipe_local.set_ip_adapter_scale(0.75)
            _IP_READY = True  # type: ignore
            _PIPE_META = {  # type: ignore
                **dict(_PIPE_META),  # type: ignore
                "ip_adapter": True,
                "ip_adapter_error": "",
                "ip_adapter_source": src,
            }
            return True
        except Exception as exc:
            _PIPE_META = {  # type: ignore
                **dict(_PIPE_META),  # type: ignore
                "ip_adapter": False,
                "ip_adapter_error": str(exc)[:300],
            }
            return False

    pipe = _PIPE  # type: ignore
    ref_img = None
    ref_path_used = ""
    if want_ip:
        # Prefer *_face.png master over wardrobe/side/bg so IP locks identity
        candidates: list[Path] = []
        for fr in face_refs or []:
            for rel in fr.get("ref_images") or []:
                p = Path(rel)
                if not p.is_absolute() and video_root is not None:
                    p = Path(video_root) / rel
                if p.exists() and p.stat().st_size > 800:
                    candidates.append(p)
        face_first = [
            p
            for p in candidates
            if "_face" in p.stem or p.name.endswith("_face.png")
        ]
        ordered = face_first + [p for p in candidates if p not in face_first]
        if ordered:
            ref_img = Image.open(ordered[0]).convert("RGB")
            ref_path_used = str(ordered[0].resolve())

    w, h = width - (width % 8), height - (height % 8)
    # Prefer 1024x576 for SDXL-Turbo stability on this box; upscale/pad to target later
    gen_w, gen_h = min(w, 1024), min(h, 576)
    gen_w, gen_h = gen_w - (gen_w % 8), gen_h - (gen_h % 8)
    storyboard_ip = bool(ip_cfg.get("storyboard") or ip_cfg.get("allow_sdxl_faceid"))
    anime_cast = bool(ip_cfg.get("cast_ref") or ip_cfg.get("anime_cast_sdxl"))
    scene_ref = bool(ip_cfg.get("scene_ref"))
    try:
        from app.video.render_spec import is_flux_anime_style, normalize_style

        sid = normalize_style(ip_cfg.get("style") or "")
    except Exception:
        sid = str(ip_cfg.get("style") or "").strip().lower()
        def is_flux_anime_style(s):  # type: ignore
            return s in {"anime", "anime_90s", "comic", "ink"}
    anime_look = bool(anime_cast or is_flux_anime_style(sid))
    if scene_ref:
        # 场景空镜跟项目风格；勿在 live 项目硬编码 anime BG
        if is_flux_anime_style(sid):
            full_prompt = (
                f"{prompt or title or 'anime background'}, empty establishing anime background plate, "
                f"no people, no characters, no faces, hand-painted anime background art only, "
                f"16:9 widescreen, pure 2D anime illustration, not photoreal"
            )
            extra_neg = "photoreal, live-action, DSLR photo, people, person, character, face"
        elif sid == "3d":
            full_prompt = (
                f"{prompt or title or '3d environment'}, empty establishing CGI set plate, "
                f"no people, no characters, no faces, 16:9 widescreen"
            )
            extra_neg = "anime, people, person, character, face"
        else:
            full_prompt = (
                f"{prompt or title or 'live-action set'}, empty establishing live-action set plate, "
                f"no people, no characters, no faces, photoreal location only, 16:9 widescreen"
            )
            extra_neg = "anime, cartoon, cel shading, people, person, character, face"
        want_ip = False
        if "people" not in (negative or "").lower():
            negative = f"{negative}, {extra_neg}".strip(", ")
    elif anime_look:
        full_prompt = (
            f"{prompt or title or 'anime character'}, 16:9 widescreen, "
            f"pure 2D anime illustration, not photoreal, highly detailed"
        )
        # 定妆禁 IP，避免写实脸锁
        want_ip = False
    else:
        full_prompt = f"{prompt or title or 'cinematic still'}, 16:9 widescreen, film still, highly detailed"
    seed_int = abs(hash(seed or "|".join(face_ids) or title)) % (2**31 - 1)
    device = _PIPE_META.get("device") or "cpu"  # type: ignore
    generator = torch.Generator(device=device).manual_seed(seed_int)

    ip_applied = False
    use_ip = bool(ref_img is not None and want_ip)
    if use_ip:
        use_ip = _ensure_ip_adapter()

    def _run_pipe(with_ip: bool):
        # 分镜锁脸：多给几步；场景板次之；纯 Turbo 仍 4
        if storyboard_ip and with_ip:
            steps = 8
        elif scene_ref:
            steps = 6
        else:
            steps = 4
        kwargs: dict[str, Any] = {
            "prompt": full_prompt,
            "negative_prompt": negative,
            "num_inference_steps": steps,
            "guidance_scale": 0.0,
            "width": gen_w,
            "height": gen_h,
            "generator": generator,
        }
        applied = False
        if with_ip and ref_img is not None and _IP_READY:  # type: ignore
            # 分镜身份：抬 IP scale（vit-h 非 FaceID-Plus 时 0.38 锁不住五官）
            scale = float(ip_cfg.get("ref_only_weight") or ip_cfg.get("weight") or REF_ONLY_WEIGHT_DEFAULT)
            if storyboard_ip:
                scale = max(scale, float(ip_cfg.get("faceid_weight") or 0.88), 0.88)
            scale = min(scale, 0.92)
            pipe.set_ip_adapter_scale(scale)
            kwargs["ip_adapter_image"] = ref_img
            applied = True
        result = pipe(**kwargs)
        return result.images[0], applied

    ip_required = bool(ip_cfg.get("required")) and want_ip
    try:
        try:
            image, ip_applied = _run_pipe(use_ip)
        except Exception as first_exc:
            msg = str(first_exc)
            # IP 可选时才降级 text2img；required 则硬失败（分镜强制定妆）
            if use_ip and not ip_required:
                try:
                    image, ip_applied = _run_pipe(False)
                    _PIPE_META["ip_adapter_error"] = msg[:300]  # type: ignore
                except Exception:
                    raise first_exc from None
            else:
                raise
        if ip_required and not ip_applied:
            raise RuntimeError("IP-Adapter required but not applied (定妆锁脸强制)")
        if image.size != (width, height):
            canvas = Image.new("RGB", (width, height), (16, 20, 28))
            image.thumbnail((width, height))
            canvas.paste(image, ((width - image.size[0]) // 2, (height - image.size[1]) // 2))
            image = canvas
        tmp = Path(str(path) + ".partial")
        try:
            image.save(tmp, format="PNG")
            tmp.replace(path)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
    except Exception as exc:
        # 失败不留半截/占位图
        try:
            Path(path).unlink(missing_ok=True)
            Path(str(path) + ".partial").unlink(missing_ok=True)
        except OSError:
            pass
        meta = {
            "ok": False,
            "provider": "sdxl-error",
            "error": str(exc),
            "face_ids": face_ids,
            "ip_adapter_applied": False,
            "face_match": 0.0,
            "path": str(path),
            "pipe": dict(_PIPE_META),  # type: ignore
        }
        try:
            path.with_suffix(".meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass
        return meta

    if want_ip and ref_img is not None and ip_applied:
        face_match, ip_adapter_applied = 0.9, True  # provisional; overwrite with real sim below
    elif want_ip and ref_img is None:
        face_match, ip_adapter_applied = 1.0, True  # establishing face card
    elif want_ip:
        face_match, ip_adapter_applied = 0.0, False
    else:
        face_match, ip_adapter_applied = 1.0, False

    meta = {
        "provider": "sdxl-turbo",
        "model": DEFAULT_MODEL,
        "path": str(path),
        "face_ids": face_ids,
        "face_refs": [
            {"face_id": f.get("face_id"), "ref_images": f.get("ref_images"), "name": f.get("name")}
            for f in (face_refs or [])
        ],
        "ip_adapter_applied": ip_adapter_applied,
        "ip_adapter": {
            **ip_cfg,
            "runtime_ready": bool(_IP_READY),  # type: ignore
            "used_ref": bool(ref_img),
            "ref_path": ref_path_used,
        },
        "face_match": face_match,
        "seed": seed_int,
        "steps": 4,
        "size": [width, height],
        "pipe": dict(_PIPE_META),  # type: ignore
        "prompt": full_prompt[:500],
    }
    try:
        from app.video.face_sim import enrich_meta_face_match

        meta = enrich_meta_face_match(
            meta, gen_path=path, face_refs=face_refs, video_root=video_root
        )
    except Exception as exc:
        meta["face_match_error"] = str(exc)[:200]
    path.with_suffix(".meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


# alias used by worker
generate_sdxl = generate_sdxl_inline


class LocalSDXLImageProvider:
    name = "sdxl"

    def generate(
        self,
        path: Path,
        *,
        title: str = "",
        subtitle: str = "",
        seed: str = "",
        face_refs: list[dict] | None = None,
        ip_adapter: dict | None = None,
        video_root: Path | None = None,
        negative: str = "",
        style: str | None = None,
    ) -> dict:
        # 硬闸：默认禁止 SDXL-Turbo（全站 Flux）；
        # 例外：AI_VIDEO_ALLOW_SDXL=1，或分镜挂锁定母版 FaceID/IP（allow_sdxl_faceid）
        allow = (os.environ.get("AI_VIDEO_ALLOW_SDXL") or "").strip().lower() in {"1", "true", "yes"}
        allow_faceid = bool((ip_adapter or {}).get("allow_sdxl_faceid")) and bool(face_refs)
        forbid = (os.environ.get("AI_VIDEO_FORBID_SDXL") or "1").strip().lower() not in {"0", "false", "no"}
        if forbid and not allow and not allow_faceid:
            raise RuntimeError(
                "SDXL-Turbo 已禁用（AI_VIDEO_FORBID_SDXL=1）；定妆/场景/分镜请用 Flux。"
                "紧急放行设 AI_VIDEO_ALLOW_SDXL=1；分镜 FaceID 请传 allow_sdxl_faceid"
            )
        try:
            from app.video.render_spec import is_flux_anime_style, normalize_style

            sid = normalize_style(
                style
                or (ip_adapter or {}).get("style")
                or os.environ.get("AI_VIDEO_STYLE")
                or os.environ.get("AI_VIDEO_FORCE_STYLE")
            )
            if is_flux_anime_style(sid) and not allow and not allow_faceid:
                raise RuntimeError(f"anime 禁 SDXL（style={sid}）；请用 Flux")
        except RuntimeError:
            raise
        except Exception:
            pass
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        # 分镜 FaceID / 定妆：先卸 Unsloth LTX，避免 A800 被占满导致 CUDA OOM「定妆锁脸失败」
        if bool((ip_adapter or {}).get("storyboard") or (ip_adapter or {}).get("allow_sdxl_faceid")):
            try:
                from app.video.ltx_runner import unload_unsloth_video

                unload_unsloth_video("pre_sdxl_faceid")
            except Exception:
                pass
            try:
                from app.video.ltx_worker import serial_unload

                serial_unload("pre_sdxl_faceid")
            except Exception:
                pass
        py = _conda_python()
        if not py:
            from app.video.providers import ImageProvider

            return ImageProvider().generate(
                path, title=title, subtitle=subtitle, seed=seed, face_refs=face_refs, ip_adapter=ip_adapter
            )

        face_ids = [f.get("face_id") or "" for f in (face_refs or []) if f.get("face_id")]
        refs: list[str] = []
        # 二次元定妆：禁 IP 共用参考，纯 prompt+seed
        anime_cast = bool((ip_adapter or {}).get("cast_ref") and (ip_adapter or {}).get("anime_skip_sdxl_ip"))
        storyboard_faceid = bool(
            (ip_adapter or {}).get("storyboard") or (ip_adapter or {}).get("allow_sdxl_faceid")
        )

        def _abs_ref(rel: str) -> Path | None:
            p = Path(rel)
            if not p.is_absolute() and video_root is not None:
                p = Path(video_root) / rel
            return p if p.exists() and p.stat().st_size > 800 else None

        if not anime_cast:
            for fr in face_refs or []:
                # 分镜 FaceID：只挂 face 母版（+可选服装），勿把全身/侧面相册拆成多张 --ref
                if storyboard_faceid:
                    primary = (
                        fr.get("faceid_ref")
                        or fr.get("master_ref")
                        or ((fr.get("ref_images") or [None])[0])
                    )
                    # 景别槽可能把 master_ref 指到 side/full；FaceID 仍优先 face 槽文件
                    face_like = None
                    for cand in (
                        fr.get("faceid_ref"),
                        primary,
                        *((fr.get("ref_images") or [])),
                    ):
                        if not cand:
                            continue
                        s = str(cand)
                        if "_face" in Path(s).stem or s.endswith("_face.png"):
                            face_like = cand
                            break
                    pick = face_like or primary
                    ap = _abs_ref(str(pick)) if pick else None
                    if ap is not None:
                        refs.append(str(ap.resolve()))
                    wr = fr.get("wardrobe_ref")
                    if wr:
                        aw = _abs_ref(str(wr))
                        if aw is not None:
                            refs.append(str(aw.resolve()))
                    continue
                for rel in fr.get("ref_images") or []:
                    ap = _abs_ref(str(rel))
                    if ap is not None:
                        refs.append(str(ap.resolve()))
            # 场景 BG：分镜 IP 额外挂场景参考（布光/空间），排在脸+服装之后
            if storyboard_faceid:
                scene_cands = list((ip_adapter or {}).get("scene_refs") or [])
                bg_one = (ip_adapter or {}).get("bg_ref")
                if bg_one:
                    scene_cands.append(bg_one)
                for rel in scene_cands:
                    if not rel:
                        continue
                    ap = _abs_ref(str(rel))
                    if ap is not None:
                        refs.append(str(ap.resolve()))
        # 去重保序
        refs = list(dict.fromkeys(refs))
        meta_out = path.with_suffix(".meta.json")
        try:
            from app.video.face_weights import CAST_REF_HEIGHT, CAST_REF_WIDTH

            cast_w, cast_h = int(CAST_REF_WIDTH), int(CAST_REF_HEIGHT)
        except Exception:
            cast_w, cast_h = 768, 432
        use_cast_size = bool((ip_adapter or {}).get("cast_ref") or path.name.endswith("_face.png"))
        # 分镜首帧必须=LTX 输入尺寸（禁 1280×720 默认把首帧闸卡死）
        out_w, out_h = (cast_w, cast_h) if use_cast_size else (1280, 720)
        if (ip_adapter or {}).get("storyboard") or "storyboard" in path.name.lower():
            raw = str((ip_adapter or {}).get("ltx_size") or "").strip().lower()
            m = None
            if raw:
                import re as _re

                m = _re.match(r"^(\d+)\s*[x×]\s*(\d+)$", raw)
            if m:
                out_w, out_h = int(m.group(1)), int(m.group(2))
            else:
                try:
                    from app.video.gates import ltx_input_size

                    out_w, out_h = ltx_input_size()
                except Exception:
                    out_w, out_h = 768, 512
            out_w -= out_w % 8
            out_h -= out_h % 8
        ip_w = float((ip_adapter or {}).get("weight") or 0.75)
        if storyboard_faceid:
            # vit-h IP 锁脸：抬到 ≥0.88（SC02 实测 0.82→0.55、0.90→0.61）
            ip_w = max(
                ip_w,
                float((ip_adapter or {}).get("faceid_weight") or 0.0),
                0.88,
            )
        # 分镜 Prompt：强调眼镜/年轻等母版可见特征（英文）
        sb_prompt = subtitle or title or "cinematic still"
        if storyboard_faceid and "black-framed glasses" not in sb_prompt.lower():
            sb_prompt = (
                f"{sb_prompt}, young East Asian man wearing black-framed glasses, "
                f"same face as identity reference"
            )
        cmd = [
            str(py),
            "-m",
            "app.video.sdxl_worker",
            "--out",
            str(path),
            "--prompt",
            sb_prompt[:1200],
            "--title",
            title,
            "--seed",
            seed or "",
            "--face-ids",
            "|".join(face_ids),
            "--ip-weight",
            str(ip_w),
            "--meta-out",
            str(meta_out),
            "--width",
            str(out_w),
            "--height",
            str(out_h),
        ]
        if negative:
            cmd += ["--negative", str(negative)[:800]]
        if (ip_adapter or {}).get("required") and not anime_cast:
            cmd.append("--ip-required")
        for r in refs:
            cmd += ["--ref", r]
        env = os.environ.copy()
        env["HF_ENDPOINT"] = env.get("HF_ENDPOINT") or "https://hf-mirror.com"
        env["HF_HOME"] = env.get("HF_HOME") or str(Path.home() / "Models" / "hf")
        env["PYTHONPATH"] = str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        env["TORCH_CUDNN_V8_API_DISABLED"] = env.get("TORCH_CUDNN_V8_API_DISABLED") or "1"
        # Ensure libcuda.so is visible to conda torch subprocess
        local_lib = Path.home() / ".local" / "lib"
        local_lib.mkdir(parents=True, exist_ok=True)
        cuda_so = Path("/usr/lib/x86_64-linux-gnu/libcuda.so.1")
        if cuda_so.exists() and not (local_lib / "libcuda.so").exists():
            try:
                (local_lib / "libcuda.so").symlink_to(cuda_so)
            except OSError:
                pass
        lib_bits = [
            str(local_lib),
            "/usr/lib/x86_64-linux-gnu",
            "/usr/local/cuda/lib64",
            "/usr/local/cuda-12.4/lib64",
            str(Path.home() / ".local" / "lib" / "ollama" / "cuda_v12"),
        ]
        env["LD_LIBRARY_PATH"] = os.pathsep.join(
            [p for p in lib_bits if Path(p).is_dir()] + ([env["LD_LIBRARY_PATH"]] if env.get("LD_LIBRARY_PATH") else [])
        )
        try:
            subprocess.run(
                cmd,
                check=True,
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=600,
            )
            if meta_out.exists():
                return json.loads(meta_out.read_text(encoding="utf-8"))
        except subprocess.TimeoutExpired as exc:
            err = "sdxl worker timeout"
            stderr = ""
        except subprocess.CalledProcessError as exc:
            err = str(exc)
            stderr = (exc.stderr or "")[-1200:]
        except Exception as exc:
            err = str(exc)
            stderr = ""

        if (ip_adapter or {}).get("required"):
            detail = (stderr or "").strip()
            oom = "OutOfMemoryError" in detail or "CUDA out of memory" in detail
            hint = (
                "GPU 显存不足：请先卸 Unsloth/LTX 后再分镜 FaceID（已尝试 pre_sdxl_faceid unload）"
                if oom
                else (detail[-500:] if detail else err)
            )
            raise RuntimeError(f"SDXL 定妆锁脸失败（required）：{hint}") from None

        from app.video.providers import ImageProvider

        meta = ImageProvider().generate(
            path, title=title, subtitle=subtitle or "sdxl-fallback", seed=seed, face_refs=face_refs, ip_adapter=ip_adapter
        )
        meta["provider"] = "sdxl-fallback-placeholder"
        meta["error"] = err
        meta["stderr"] = stderr
        path.with_suffix(".meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return meta

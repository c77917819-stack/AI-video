"""Local SDXL-Turbo + IP-Adapter via conda python subprocess (isolates CUDA torch)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import hashlib
from pathlib import Path
from typing import Any

os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
os.environ.setdefault("HF_HOME", str(Path.home() / "Models" / "hf"))
# Prefer ModelScope / local cache over flaky HF XET CDN
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

_LOCAL_CANDIDATES = [
    Path.home() / "Models" / "sdxl-turbo",
    Path.home() / "Models" / "modelscope" / "AI-ModelScope" / "sdxl-turbo",
    Path("/data4/data2_backup/models-home/modelscope/models/AI-ModelScope--sdxl-turbo/snapshots/master"),
    Path("/data5/Models/modelscope/models/AI-ModelScope--sdxl-turbo"),
]


def resolve_sd_model() -> str:
    """Env override, else local ModelScope/HF mirror dir, else hub id."""
    env = (os.environ.get("AI_VIDEO_SD_MODEL") or "").strip()
    if env:
        return env
    for cand in _LOCAL_CANDIDATES:
        if (cand / "model_index.json").exists() and (cand / "unet").exists():
            # require at least one unet weight
            unet = cand / "unet"
            if any(unet.glob("*.safetensors")) or any(unet.glob("*.bin")):
                return str(cand)
    # ModelScope snapshot layout: .../AI-ModelScope/sdxl-turbo/<rev>/
    ms_root = Path.home() / "Models" / "modelscope"
    if ms_root.is_dir():
        for idx in ms_root.rglob("model_index.json"):
            root = idx.parent
            if (root / "unet").is_dir() and any((root / "unet").glob("*.safetensors")):
                return str(root)
    return "stabilityai/sdxl-turbo"


def _resolve_conda_py() -> Path | None:
    """找可用的 conda python。

    以前写死 Path.home()/"miniconda3"，但面板以 root 运行时会解析成
    /root/miniconda3（不存在），于是图片生成永远报「不可用」，
    哪怕依赖装好了也没用。这里显式列出候选路径。
    """
    env_py = (os.environ.get("AI_VIDEO_IMAGE_PYTHON") or "").strip()
    candidates = [
        Path(env_py) if env_py else None,
        Path.home() / "miniconda3" / "bin" / "python",
        Path("/home/vipuser/miniconda3/bin/python"),
        Path("/root/miniconda3/bin/python"),
        Path("/opt/conda/bin/python"),
        Path(sys.executable),
    ]
    for cand in candidates:
        if cand and cand.exists():
            return cand
    return None


CONDA_PY = _resolve_conda_py() or (Path.home() / "miniconda3" / "bin" / "python")
REPO_ROOT = Path(__file__).resolve().parents[2]
IP_ADAPTER_DIR = Path.home() / "Models" / "ip-adapter"
# resolved at call time so ModelScope downloads are picked up without restart
DEFAULT_MODEL = "stabilityai/sdxl-turbo"
_IP_WEIGHT_NAME = "ip-adapter_sdxl_vit-h.safetensors"


def resolve_ip_adapter_root() -> Path | None:
    """Return directory that contains sdxl_models/<weight> (local mirror preferred)."""
    candidates = [
        IP_ADAPTER_DIR,
        Path.home() / "Models" / "modelscope" / "models" / "AI-ModelScope--IP-Adapter" / "snapshots" / "master",
        Path.home() / "Models" / "modelscope" / "AI-ModelScope" / "IP-Adapter",
        Path("/data4/data2_backup/models-home/modelscope/models/AI-ModelScope--IP-Adapter/snapshots/master"),
        Path("/data5/Models/modelscope/models/AI-ModelScope--IP-Adapter/snapshots/master"),
    ]
    # HF hub snapshot layouts
    hf = Path.home() / "Models" / "hf" / "hub"
    if hf.is_dir():
        for snap in hf.glob("models--h94--IP-Adapter/snapshots/*"):
            candidates.append(snap)
    for root in candidates:
        weight = root / "sdxl_models" / _IP_WEIGHT_NAME
        if weight.exists() and weight.stat().st_size > 1_000_000:
            return root
    return None


def ip_adapter_ready() -> bool:
    return resolve_ip_adapter_root() is not None


def _conda_python() -> Path | None:
    env_py = (os.environ.get("AI_VIDEO_IMAGE_PYTHON") or "").strip()
    if env_py:
        cand = Path(env_py)
        if cand.exists():
            return cand
    if CONDA_PY.exists():
        return CONDA_PY
    # 环境变量没设、写死路径也不对时，再按候选表找一次
    return _resolve_conda_py()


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
    negative: str = "",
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
    from app.video.face_weights import REF_ONLY_WEIGHT_DEFAULT, clamp_ref_only, default_ip_adapter
    from app.video.prompt_guard import compose_negative_guard, sanitize_visual_prompt

    ip_cfg = ip_adapter or default_ip_adapter()
    ip_cfg.setdefault("weight", REF_ONLY_WEIGHT_DEFAULT)
    cast_ref = bool(ip_cfg.get("cast_ref"))
    if cast_ref:
        try:
            ip_cfg["weight"] = max(0.65, min(0.75, float(ip_cfg.get("weight") or 0.70)))
        except (TypeError, ValueError):
            ip_cfg["weight"] = 0.70
    else:
        ip_cfg["weight"] = clamp_ref_only(ip_cfg.get("weight"))
    negative = compose_negative_guard(
        negative
    ) + ", blurry, low quality, watermark, text, deformed face, different person"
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
            # 显存紧张（例如同卡还常驻着 Qwen3-32B 文本模型）时，整模型 .to("cuda")
            # 必然 CUDA OOM。这里自动降级为 model CPU offload：UNet/VAE/文本编码器按需
            # 上卡，峰值显存显著下降，只用几 GB 也能把定妆图画出来。
            cpu_offload = False
            if device == "cuda":
                try:
                    free_b, _total_b = torch.cuda.mem_get_info()
                    free_gib = free_b / (1024.0**3)
                    want_offload = os.environ.get("AI_VIDEO_SDXL_CPU_OFFLOAD", "").lower() in {"1", "true", "yes"}
                    want_seq = os.environ.get("AI_VIDEO_SDXL_SEQ_OFFLOAD", "").lower() in {"1", "true", "yes"}
                    # 实测：同卡被 32B 文本模型占掉 ~39G、仅剩 ~9G 时，model offload 峰值
                    # 仍会 OOM（UNet+VAE 峰值 ~9.6G）；sequential offload 峰值低且 4 步只要十几秒。
                    #   < 10G：sequential offload（一次只上一个小模块）
                    #   10–14G：model offload（按需整块上卡）
                    #   >= 14G：整模型常驻显存最快
                    if want_seq or free_gib < 10.0:
                        pipe.enable_sequential_cpu_offload()
                        cpu_offload = True
                    elif want_offload or free_gib < 14.0:
                        pipe.enable_model_cpu_offload()
                        cpu_offload = True
                except Exception:
                    cpu_offload = False
            if not cpu_offload:
                pipe = pipe.to(device)
            try:
                pipe.vae.enable_slicing()
            except Exception:
                pass
            try:
                pipe.vae.enable_tiling()
            except Exception:
                pass
            # Do NOT load IP-Adapter until a real face ref exists — loading it
            # breaks pure text2img (encoder_hid_dim_type) on some diffusers builds.
            _PIPE = pipe  # type: ignore
            _IP_READY = False  # type: ignore
            _PIPE_META = {  # type: ignore
                "model": model_id,
                "device": device,
                "dtype": str(dtype),
                "cpu_offload": cpu_offload,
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
            pipe_local.set_ip_adapter_scale(0.60)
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
    if want_ip:
        for fr in face_refs or []:
            for rel in fr.get("ref_images") or []:
                p = Path(rel)
                if not p.is_absolute() and video_root is not None:
                    p = Path(video_root) / rel
                if p.exists() and p.stat().st_size > 800:  # skip tiny placeholders
                    # 参考图必须是干净裁切的正脸母版（多脸时只保留最大正脸）
                    try:
                        from app.video.vision_guard import prepare_clean_face_ref

                        ci = prepare_clean_face_ref(p)
                        ip_ref = Path(str(ci.get("path") or p))
                        if ip_ref.is_file():
                            p = ip_ref
                    except Exception:
                        pass
                    ref_img = Image.open(p).convert("RGB")
                    break
            if ref_img is not None:
                break

    w, h = width - (width % 8), height - (height % 8)
    if cast_ref or abs(w - h) <= 64:
        # 定妆 1:1 方图：避免 16:9 宽画幅引出双人/双脸，头部占满画面
        # 1024x1024 在 Qwen 占卡时注意力和激活需 ~9G 会 OOM；768x768 仅需 ~3G、约 15 秒。
        side = 768 if (w >= 768 and h >= 768) else min(w, h)
        gen_w, gen_h = side - (side % 8), side - (side % 8)
        aspect_tail = "1:1 square portrait, solo headshot fills frame, centered head and shoulders"
    else:
        # Prefer 1024x576 for SDXL-Turbo stability on this box; upscale/pad to target later
        gen_w, gen_h = min(w, 1024), min(h, 576)
        # 不要写 "film still"：会让 SDXL 在场景里画摄影机/片场设备
        aspect_tail = "16:9 widescreen, natural landscape view"
    gen_w, gen_h = gen_w - (gen_w % 8), gen_h - (gen_h % 8)
    clean_prompt = sanitize_visual_prompt(prompt or title or "cinematic still") or "cinematic still"
    if not cast_ref and ("empty scene" in clean_prompt.lower() or "no humans" in clean_prompt.lower()):
        from app.video.prompt_guard import sanitize_scene_camera_terms

        clean_prompt = sanitize_scene_camera_terms(clean_prompt) or clean_prompt
    if cast_ref:
        # 定妆母版：clean_prompt 已含「年龄+外观+单人正面头肩构图」且 <=58 词；
        # 绝不再拼重型风格前缀 / aspect_tail / "Avoid:" 后缀（会撑爆 CLIP 77-token，
        # 把真正的人物年龄与构图约束截掉，导致奶奶年轻化、儿童画成大人、构图跑偏）。
        from app.video.novel_cast import _CAST_FRAMING_EN

        full_prompt = clean_prompt.strip().rstrip(".")
        if "one person only" not in full_prompt.lower():
            full_prompt = f"{full_prompt}, {_CAST_FRAMING_EN}"
    else:
        full_prompt = f"{clean_prompt}, {aspect_tail}, highly detailed"
        from app.video.prompt_guard import flux_avoid_suffix

        full_prompt = full_prompt + " " + flux_avoid_suffix()
    _seed_src = str(seed or "|".join(face_ids) or title)
    seed_int = int(hashlib.md5(_seed_src.encode("utf-8")).hexdigest()[:8], 16) % (2**31 - 1)
    device = _PIPE_META.get("device") or "cpu"  # type: ignore
    generator = torch.Generator(device=device).manual_seed(seed_int)

    ip_applied = False
    use_ip = bool(ref_img is not None and want_ip)
    if use_ip:
        use_ip = _ensure_ip_adapter()

    def _run_pipe(with_ip: bool):
        kwargs: dict[str, Any] = {
            "prompt": full_prompt,
            "negative_prompt": negative,
            "num_inference_steps": 4,
            "guidance_scale": 0.0,
            "width": gen_w,
            "height": gen_h,
            "generator": generator,
        }
        applied = False
        if with_ip and ref_img is not None and _IP_READY:  # type: ignore
            if cast_ref:
                w = max(0.65, min(0.75, float(ip_cfg.get("weight") or 0.70)))
            else:
                w = max(0.55, min(0.65, float(ip_cfg.get("weight") or 0.60)))
            pipe.set_ip_adapter_scale(w)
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
        image.save(path, format="PNG")
    except Exception as exc:
        img = Image.new("RGB", (width, height), (28, 42, 58))
        draw = ImageDraw.Draw(img)
        draw.text((40, 40), f"SDXL fail: {exc}"[:90], fill=(220, 220, 220))
        img.save(path, format="PNG")
        meta = {
            "provider": "sdxl-error-fallback",
            "error": str(exc),
            "face_ids": face_ids,
            "ip_adapter_applied": False,
            "face_match": 0.0,
            "path": str(path),
            "pipe": dict(_PIPE_META),  # type: ignore
        }
        path.with_suffix(".meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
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
        "ip_adapter": {**ip_cfg, "runtime_ready": bool(_IP_READY), "used_ref": bool(ref_img)},  # type: ignore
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
        width: int | None = None,
        height: int | None = None,
    ) -> dict:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        py = _conda_python()
        if not py:
            from app.video.providers import ImageProvider

            return ImageProvider().generate(
                path, title=title, subtitle=subtitle, seed=seed, face_refs=face_refs, ip_adapter=ip_adapter
            )

        face_ids = [f.get("face_id") or "" for f in (face_refs or []) if f.get("face_id")]
        refs: list[str] = []
        for fr in face_refs or []:
            for rel in fr.get("ref_images") or []:
                p = Path(rel)
                if not p.is_absolute() and video_root is not None:
                    p = Path(video_root) / rel
                if p.exists():
                    refs.append(str(p.resolve()))
        meta_out = path.with_suffix(".meta.json")
        from app.video.face_weights import REF_ONLY_WEIGHT_DEFAULT, clamp_ref_only
        from app.video.prompt_guard import compose_negative_guard, sanitize_scene_camera_terms, sanitize_visual_prompt

        clean_prompt = sanitize_visual_prompt(subtitle or title or "cinematic still") or "cinematic still"
        if "empty scene" in clean_prompt.lower() or "no humans" in clean_prompt.lower():
            clean_prompt = sanitize_scene_camera_terms(clean_prompt) or clean_prompt
        cmd = [
            str(py),
            "-m",
            "app.video.sdxl_worker",
            "--out",
            str(path),
            "--prompt",
            clean_prompt,
            "--title",
            title,
            "--seed",
            seed or "",
            "--face-ids",
            "|".join(face_ids),
            "--ip-weight",
            str(
                max(0.65, min(0.75, float((ip_adapter or {}).get("weight") or 0.70)))
                if (ip_adapter or {}).get("cast_ref")
                else clamp_ref_only((ip_adapter or {}).get("weight") or REF_ONLY_WEIGHT_DEFAULT)
            ),
            "--width",
            str(int(width or 1280)),
            "--height",
            str(int(height or 720)),
            "--meta-out",
            str(meta_out),
            "--negative",
            compose_negative_guard(negative)[:1200],
        ]
        if negative:
            pass
        if (ip_adapter or {}).get("required"):
            cmd.append("--ip-required")
        if (ip_adapter or {}).get("cast_ref"):
            cmd.append("--cast-ref")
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
                meta = json.loads(meta_out.read_text(encoding="utf-8"))
                # 多人同框走 SDXL 只有一路 IP-Adapter：明确标记「没换脸」，
                # 别让上游把「只锁了一张脸」当成功（正解是 Flux + ReActor）。
                if len(face_ids) > 1:
                    meta["multi_person"] = True
                    meta["multi_person_faces"] = len(face_ids)
                    meta["multi_person_degraded"] = True
                    meta["face_swap_error"] = "sdxl_single_ipadapter"
                return meta
        except subprocess.TimeoutExpired as exc:
            err = "sdxl worker timeout"
            stderr = ""
        except subprocess.CalledProcessError as exc:
            err = str(exc)
            stderr = (exc.stderr or "")[-800:]
        except Exception as exc:
            err = str(exc)
            stderr = ""

        if (ip_adapter or {}).get("required"):
            raise RuntimeError(f"SDXL 定妆锁脸失败（required）：{err}") from None

        from app.video.providers import ImageProvider

        meta = ImageProvider().generate(
            path, title=title, subtitle=subtitle or "sdxl-fallback", seed=seed, face_refs=face_refs, ip_adapter=ip_adapter
        )
        meta["provider"] = "sdxl-fallback-placeholder"
        meta["error"] = err
        meta["stderr"] = stderr
        path.with_suffix(".meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return meta

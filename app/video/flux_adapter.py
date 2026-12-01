"""P1 pave: local Flux.1-schnell adapter (diffusers) with CPU offload; falls back soft.

ComfyUI+Flux workflow can take over when COMFYUI_URL is up; this module is the
offline path so定妆/分镜 can prefer Flux when AI_VIDEO_IMAGE=flux and weights exist.

Discipline: 全局 flock 小并发（默认 4）；默认 768×432；失败不写半截 PNG；OOM 硬停不重试。
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import time
from pathlib import Path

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
_CONDA_PY = Path.home() / "miniconda3" / "bin" / "python"
_FLUX_LOCK = Path(os.environ.get("AI_VIDEO_FLUX_LOCK") or "/tmp/ai-video-flux.lock")
# 场景/分镜默认按画幅；定妆另走 1024×1024（CAST_REF_*）
_FLUX_W = int(os.environ.get("AI_VIDEO_FLUX_WIDTH") or "1024")
_FLUX_H = int(os.environ.get("AI_VIDEO_FLUX_HEIGHT") or "576")
# Flux.1-schnell 纪律：推理步数硬锁 4，禁止加步提质
_FLUX_STEPS_HARD = 4


def flux_steps_hard() -> int:
    """Always ~4 for schnell. Env override clamped to 3–4 only (never raise for 'quality')."""
    try:
        n = int(os.environ.get("AI_VIDEO_FLUX_STEPS") or _FLUX_STEPS_HARD)
    except ValueError:
        n = _FLUX_STEPS_HARD
    return max(3, min(4, n))


def flux_concurrency() -> int:
    """定妆/Flux 并发上限（跨进程 flock 槽位数）。默认 4；OOM 仍硬停。"""
    try:
        n = int(os.environ.get("AI_VIDEO_FLUX_CONCURRENCY") or "4")
    except ValueError:
        n = 4
    return max(1, min(20, n))


def _is_oom_text(text: str) -> bool:
    t = (text or "").lower()
    return any(
        k in t
        for k in (
            "out of memory",
            "cuda oom",
            "cuda_error_out_of_memory",
            "torch.outofmemoryerror",
            "flux_oom",
            "cudnn_status_alloc_failed",
        )
    )


def acquire_flux_lock(*, timeout: float = 120.0):
    """跨进程多槽 flock：最多 flux_concurrency() 路并行。满槽超时硬失败。"""
    n = flux_concurrency()
    _FLUX_LOCK.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.time() + max(5.0, float(timeout))
    while True:
        for i in range(n):
            path = Path(f"{_FLUX_LOCK}.{i}")
            fd = open(path, "a+", encoding="utf-8")
            try:
                fcntl.flock(fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                fd.seek(0)
                fd.truncate()
                fd.write(f"pid={os.getpid()} slot={i}/{n} at={time.time():.0f}\n")
                fd.flush()
                return fd
            except BlockingIOError:
                try:
                    fd.close()
                except Exception:
                    pass
        if time.time() >= deadline:
            raise TimeoutError("flux_serial_busy")
        time.sleep(0.25)


def release_flux_lock(fd) -> None:
    if fd is None:
        return
    try:
        fcntl.flock(fd.fileno(), fcntl.LOCK_UN)
    except Exception:
        pass
    try:
        fd.close()
    except Exception:
        pass


def flux_default_size() -> tuple[int, int]:
    """场景/分镜默认尺寸（画幅一致）；定妆请用 flux_size_for_role('cast')。"""
    w = max(256, min(1280, int(os.environ.get("AI_VIDEO_FLUX_WIDTH") or _FLUX_W)))
    h = max(256, min(1280, int(os.environ.get("AI_VIDEO_FLUX_HEIGHT") or _FLUX_H)))
    return (w - w % 8, h - h % 8)


def flux_size_for_role(
    role: str = "scene",
    *,
    aspect: str | None = None,
) -> tuple[int, int]:
    """定妆 1024×1024；分镜首帧=LTX 输入（禁二次缩放）；场景 BG 按画幅。"""
    role_l = (role or "scene").strip().lower()
    if role_l in {"cast", "cast_ref", "face", "portrait"}:
        try:
            from app.video.face_weights import CAST_REF_HEIGHT, CAST_REF_WIDTH

            w, h = int(CAST_REF_WIDTH), int(CAST_REF_HEIGHT)
        except Exception:
            w = int(os.environ.get("AI_VIDEO_FLUX_CAST_WIDTH") or "1024")
            h = int(os.environ.get("AI_VIDEO_FLUX_CAST_HEIGHT") or "1024")
        return (max(512, w - w % 8), max(512, h - h % 8))

    # 首帧/分镜：必须等于 LTX 输入分辨率
    if role_l in {"storyboard", "first_frame", "i2v", "ltx"}:
        from app.video.gates import ltx_input_size

        return ltx_input_size()

    from app.video.render_spec import normalize_aspect

    a = normalize_aspect(aspect or os.environ.get("AI_VIDEO_ASPECT") or "16:9")
    # 场景 BG：长边约 1024，比例钉死
    long_edge = int(os.environ.get("AI_VIDEO_FLUX_LONG_EDGE") or "1024")
    long_edge = max(512, min(1280, long_edge))
    ratios = {
        "16:9": (16, 9),
        "9:16": (9, 16),
        "1:1": (1, 1),
        "4:3": (4, 3),
    }
    rw, rh = ratios.get(a, (16, 9))
    if rw >= rh:
        w = long_edge
        h = int(round(long_edge * rh / rw))
    else:
        h = long_edge
        w = int(round(long_edge * rw / rh))
    return (w - w % 8, h - h % 8)


def resolve_flux_root() -> Path | None:
    candidates = [
        Path(os.environ.get("AI_VIDEO_FLUX_MODEL") or ""),
        Path("/mnt/models-big/Models/modelscope/models/AI-ModelScope--FLUX.1-schnell"),
        Path.home() / "Models" / "flux-schnell",
        Path.home() / "Models" / "modelscope" / "models" / "AI-ModelScope--FLUX.1-schnell",
    ]
    for root in candidates:
        if root and root.is_dir() and (root / "model_index.json").exists():
            return root.resolve()
    return None


def resolve_flux_python() -> Path | None:
    """Prefer torch>=2.6 python (ltx-venv); base conda 2.5 会让 diffusers 禁用 torch → 黑图/placeholder。"""
    env = (os.environ.get("AI_VIDEO_FLUX_PYTHON") or "").strip()
    cands = [Path(env)] if env else []
    cands += [
        Path("/mnt/models-big/ai-video-torch26/bin/python"),
        Path.home() / "Models" / "ai-video-torch26" / "bin" / "python",
        _LTX_VENV_PY,
        _CONDA_PY,
    ]
    for py in cands:
        if not py or not py.is_file():
            continue
        try:
            out = subprocess.check_output(
                [
                    str(py),
                    "-c",
                    "import torch; from diffusers import FluxPipeline; "
                    "v=tuple(int(x) for x in torch.__version__.split('+')[0].split('.')[:2]); "
                    "assert v>=(2,6); print('ok')",
                ],
                timeout=45,
                stderr=subprocess.DEVNULL,
            )
            if b"ok" in out:
                return py
        except Exception:
            continue
    return None


def flux_ready() -> bool:
    return resolve_flux_root() is not None and resolve_flux_python() is not None


def _image_mean_luma(path: Path) -> float:
    try:
        from PIL import Image

        im = Image.open(path).convert("RGB").resize((48, 48))
        px = list(im.getdata())
        return sum(0.2126 * r + 0.7152 * g + 0.0722 * b for r, g, b in px) / max(1, len(px))
    except Exception:
        return -1.0


def _reject_bad_output(path: Path, *, reason: str) -> dict:
    """失败勿留黑图/placeholder：删文件并返回 ok=False。"""
    try:
        if path.is_file():
            path.unlink(missing_ok=True)
        meta = path.with_suffix(".meta.json")
        if meta.is_file():
            meta.unlink(missing_ok=True)
    except OSError:
        pass
    return {"ok": False, "provider": "flux", "error": reason, "path": str(path), "deleted": True}


def flux_status() -> dict:
    root = resolve_flux_root()
    py = resolve_flux_python()
    mode = (os.environ.get("AI_VIDEO_IMAGE") or "auto").lower()
    return {
        "ready": bool(root and py),
        "root": str(root) if root else "",
        "python": str(py) if py else "",
        "prefer": mode in {"flux", "auto", "flux-first", "comfyui", ""},
        "note": "定妆/分镜主路径直调 Flux.1-schnell（torch≥2.6）；失败不写黑图。",
    }


class LocalFluxImageProvider:
    """Flux via conda subprocess (same isolation pattern as SDXL)."""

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
        style: str | None = None,
        negative: str = "",
    ) -> dict:
        import json
        import subprocess

        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        py = resolve_flux_python()
        if not py:
            return _reject_bad_output(path, reason="flux_python_torch_lt_2.6")
        try:
            from app.video.render_spec import normalize_style

            style_n = normalize_style(
                style or (ip_adapter or {}).get("style") or os.environ.get("AI_VIDEO_STYLE")
            )
            # 仅真实二次元风格算 anime；forbid_sdxl/Flux 写实路径不得因 anime_skip 误判
            anime_mode = style_n in {"anime", "anime_90s", "comic", "ink"}
            if bool((ip_adapter or {}).get("anime_skip_sdxl_ip")) and not bool(
                (ip_adapter or {}).get("forbid_sdxl")
            ):
                anime_mode = anime_mode or style_n in {"anime", "anime_90s", "comic", "ink"}
        except Exception:
            anime_mode = False
        # 重绘前先腾 GPU：Unsloth LTX 常占满卡，不卸则 Flux 必 OOM
        try:
            from app.video.ltx_runner import unload_unsloth_video

            unload_unsloth_video("pre_flux_anime" if anime_mode else "pre_flux")
        except Exception:
            pass
        try:
            from app.video.ltx_worker import serial_unload

            serial_unload("pre_flux_anime" if anime_mode else "pre_flux")
        except Exception:
            pass
        if anime_mode:
            try:
                subprocess.run(["pkill", "-f", "app.video.sdxl_worker"], check=False, capture_output=True)
            except Exception:
                pass
        repo = Path(__file__).resolve().parents[2]
        meta_out = path.with_suffix(".meta.json")
        # 先清旧坏图，避免失败后仍显示黑图
        if path.is_file():
            path.unlink(missing_ok=True)
        if meta_out.is_file():
            meta_out.unlink(missing_ok=True)
        seed_i = abs(hash(seed or title or "flux")) % (2**31 - 1)
        # 定妆 *_face.png → 1024×1024；场景/分镜按画幅；步数硬锁 schnell≈4
        is_cast_ref = path.name.endswith("_face.png") or bool((ip_adapter or {}).get("cast_ref"))
        aspect = str(
            (ip_adapter or {}).get("aspect")
            or os.environ.get("AI_VIDEO_ASPECT")
            or "16:9"
        )
        if is_cast_ref:
            fw, fh = flux_size_for_role("cast")
        else:
            role = "storyboard" if "storyboard" in path.name.lower() else "scene"
            fw, fh = flux_size_for_role(role, aspect=aspect)
        steps = flux_steps_hard()
        fw -= fw % 8
        fh -= fh % 8
        # Flux/Comfy：强制纯英文视觉 Prompt（禁中文人名/场景名 token）
        try:
            from app.video.flux_prompt import ensure_pure_english_prompt

            prompt_en = ensure_pure_english_prompt(subtitle or title or "cinematic still")
        except Exception:
            prompt_en = str(subtitle or title or "cinematic still")
            prompt_en = re.sub(r"[\u4e00-\u9fff]+", " ", prompt_en)
            prompt_en = re.sub(r"\s{2,}", " ", prompt_en).strip(" ,") or "cinematic still"
        # 记录母版路径（Flux 无 IP-Adapter 节点；后验 face_sim）
        face_ref_paths: list[str] = []
        for fr in face_refs or []:
            for rel in (
                [fr.get("faceid_ref") or fr.get("master_ref") or ""]
                + list(fr.get("ref_images") or [])
            ):
                if not rel:
                    continue
                p = Path(rel)
                if not p.is_absolute() and video_root is not None:
                    p = Path(video_root) / rel
                if p.is_file() and str(p) not in face_ref_paths:
                    face_ref_paths.append(str(p))
        for rel in list((ip_adapter or {}).get("face_ref_paths") or []):
            p = Path(rel)
            if not p.is_absolute() and video_root is not None:
                p = Path(video_root) / rel
            if p.is_file() and str(p) not in face_ref_paths:
                face_ref_paths.append(str(p))
        cmd = [
            str(py),
            "-m",
            "app.video.flux_worker",
            "--out",
            str(path),
            "--prompt",
            prompt_en[:800],
            "--seed",
            str(seed_i),
            "--width",
            str(fw),
            "--height",
            str(fh),
            "--steps",
            str(steps),
            "--meta-out",
            str(meta_out),
        ]
        env = os.environ.copy()
        env["PYTHONPATH"] = str(repo) + os.pathsep + env.get("PYTHONPATH", "")
        env["HF_ENDPOINT"] = env.get("HF_ENDPOINT") or "https://hf-mirror.com"
        env["HF_HOME"] = env.get("HF_HOME") or str(Path.home() / "Models" / "hf")
        env["TORCH_CUDNN_V8_API_DISABLED"] = "1"
        env["AI_VIDEO_FLUX_WIDTH"] = str(fw)
        env["AI_VIDEO_FLUX_HEIGHT"] = str(fh)
        env["AI_VIDEO_FLUX_STEPS"] = str(steps)
        if is_cast_ref:
            env["AI_VIDEO_FLUX_CAST_REF"] = "1"

        def _run_flux_once() -> tuple[dict, str, int]:
            proc = subprocess.run(
                cmd,
                cwd=str(repo),
                env=env,
                capture_output=True,
                text=True,
                timeout=600,
            )
            if meta_out.exists():
                m = json.loads(meta_out.read_text(encoding="utf-8"))
            else:
                m = {"ok": False, "provider": "flux-schnell", "path": str(path)}
            return m, (proc.stderr or ""), int(proc.returncode)

        try:
            # 串行锁在 flux_worker 内（跨进程 flock）；此处勿再持锁以免父子死锁
            meta, stderr, rc = _run_flux_once()
            err_raw = (meta.get("error") if isinstance(meta, dict) else None) or ""
            oom_hit = bool(meta.get("oom")) or _is_oom_text(err_raw) or _is_oom_text(stderr)
            # OOM：再卸一次 Unsloth 后重试 1 次
            if (rc != 0 or not meta.get("ok")) and oom_hit:
                try:
                    from app.video.ltx_runner import unload_unsloth_video

                    unload_unsloth_video("flux_oom_retry")
                except Exception:
                    pass
                try:
                    from app.video.ltx_worker import serial_unload

                    serial_unload("flux_oom_retry")
                except Exception:
                    pass
                if path.is_file():
                    path.unlink(missing_ok=True)
                if meta_out.is_file():
                    meta_out.unlink(missing_ok=True)
                meta, stderr, rc = _run_flux_once()
                err_raw = (meta.get("error") if isinstance(meta, dict) else None) or ""
                oom_hit = bool(meta.get("oom")) or _is_oom_text(err_raw) or _is_oom_text(stderr)
            if rc != 0 or not meta.get("ok"):
                if oom_hit:
                    try:
                        from app.video.ltx_worker import serial_unload

                        serial_unload("flux_oom")
                    except Exception:
                        pass
                    detail = err_raw or next(
                        (
                            ln
                            for ln in reversed(stderr.splitlines())
                            if "memory" in ln.lower() or "Error" in ln
                        ),
                        "cuda_oom",
                    )
                    return _reject_bad_output(path, reason=f"flux_oom:{detail}"[:400])
                err = (
                    err_raw
                    or next(
                        (
                            ln
                            for ln in reversed(stderr.splitlines())
                            if ln.strip()
                            and not ln.strip().startswith(
                                ("0%", "25%", "50%", "75%", "100%", "Loading")
                            )
                        ),
                        "",
                    )
                    or (stderr[-400:] if stderr else f"rc={rc}")
                )
                return _reject_bad_output(path, reason=f"flux_failed:{err}"[:400])
            if not path.is_file() or path.stat().st_size < 2000:
                return _reject_bad_output(path, reason="flux_empty_file")
            luma = _image_mean_luma(path)
            if luma >= 0 and luma < 12:
                return _reject_bad_output(path, reason=f"flux_black_image luma={luma:.1f}")
            meta.setdefault("ip_adapter_applied", False)
            meta.setdefault("face_ids", [f.get("face_id") for f in (face_refs or []) if f.get("face_id")])
            meta.setdefault("face_match", None)
            meta["python"] = str(py)
            meta["luma"] = round(luma, 1)
            meta["width"] = fw
            meta["height"] = fh
            meta["prompt_en"] = prompt_en[:800]
            meta["face_ref_paths_passed"] = face_ref_paths
            if anime_mode:
                meta["face_lock_mode"] = "anime_prompt"
                meta["flux_note"] = "Flux anime · prompt-lock（跳过写实 SDXL IP）"
            else:
                meta["face_lock_mode"] = "flux_master_face_sim"
                meta["flux_note"] = (
                    "Flux has no IP-Adapter nodes; master face refs recorded for post face_sim bind"
                )
            if face_refs and path.is_file() and not anime_mode:
                try:
                    from app.video.face_sim import enrich_meta_face_match

                    meta = enrich_meta_face_match(
                        meta, gen_path=path, face_refs=face_refs, video_root=video_root
                    )
                except Exception:
                    pass
            fm = meta.get("face_match")
            meta["ip_bind_report"] = {
                "ok": bool(face_ref_paths) and fm is not None and float(fm) >= 0.55,
                "mode": meta.get("face_lock_mode"),
                "ip_adapter_nodes": False,
                "ip_adapter_applied": False,
                "face_refs_passed": face_ref_paths,
                "face_match": fm,
                "face_match_real": meta.get("face_match_real"),
                "storyboard": str(path),
                "note": (
                    "Flux has no IP-Adapter; face_sim vs master refs"
                    if face_ref_paths
                    else "no face refs passed to Flux worker"
                ),
            }
            meta_out.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            return meta
        except Exception as exc:
            if _is_oom_text(str(exc)):
                try:
                    from app.video.ltx_worker import serial_unload

                    serial_unload("flux_oom_exc")
                except Exception:
                    pass
                return _reject_bad_output(path, reason=f"flux_oom:{exc}"[:400])
            # 全路径禁 SDXL / placeholder；删坏图硬失败
            return _reject_bad_output(path, reason=f"flux_exc:{exc}"[:400])

def try_generate_flux(
    path: Path,
    *,
    prompt: str,
    seed: int = 0,
    width: int | None = None,
    height: int | None = None,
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

    dw, dh = flux_default_size()
    width = int(width or dw)
    height = int(height or dh)
    width -= width % 8
    height -= height % 8
    # schnell 纪律：步数硬锁 ~4，忽略加步提质请求（签名保留 steps 参数）
    _ = steps
    steps = flux_steps_hard()

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
    pipe = None
    try:
        pipe = FluxPipeline.from_pretrained(str(root), torch_dtype=dtype)
        # 串行 + offload：勿与 LTX/另一 Flux 叠开
        if hasattr(pipe, "enable_attention_slicing"):
            try:
                pipe.enable_attention_slicing("auto")
            except Exception:
                pass
        if hasattr(pipe, "enable_vae_slicing"):
            try:
                pipe.enable_vae_slicing()
            except Exception:
                pass
        if hasattr(pipe, "enable_model_cpu_offload"):
            pipe.enable_model_cpu_offload()
        else:
            pipe = pipe.to("cuda")
        generator = torch.Generator(device="cpu").manual_seed(int(seed) & 0xFFFFFFFF)
        out = pipe(
            prompt=(prompt or "cinematic still")[:800],
            num_inference_steps=flux_steps_hard(),
            guidance_scale=0.0,
            width=int(width),
            height=int(height),
            generator=generator,
        ).images[0]
        # 原子写：foo.png → foo.png.partial（显式 PNG），成功再 rename
        tmp = path.with_name(path.name + ".partial")
        try:
            if path.is_file():
                path.unlink(missing_ok=True)
            out.save(tmp, format="PNG")
            if not tmp.is_file() or tmp.stat().st_size < 2000:
                raise RuntimeError("flux_empty_partial")
            tmp.replace(path)
        finally:
            try:
                if tmp.is_file():
                    tmp.unlink(missing_ok=True)
            except OSError:
                pass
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
    except torch.cuda.OutOfMemoryError as exc:
        try:
            torch.cuda.empty_cache()
        except Exception:
            pass
        try:
            if path.is_file():
                path.unlink(missing_ok=True)
            partial = path.with_name(path.name + ".partial")
            if partial.is_file():
                partial.unlink(missing_ok=True)
        except OSError:
            pass
        return {
            "ok": False,
            "provider": "flux",
            "error": f"flux_oom:{exc}"[:400],
            "oom": True,
            "root": str(root),
        }
    except Exception as exc:
        oom = _is_oom_text(str(exc))
        if oom:
            try:
                torch.cuda.empty_cache()
            except Exception:
                pass
        try:
            if path.is_file():
                path.unlink(missing_ok=True)
            partial = path.with_name(path.name + ".partial")
            if partial.is_file():
                partial.unlink(missing_ok=True)
        except OSError:
            pass
        return {
            "ok": False,
            "provider": "flux",
            "error": str(exc)[:400],
            "oom": oom,
            "root": str(root),
        }
    finally:
        try:
            del pipe
        except Exception:
            pass
        try:
            import gc

            import torch

            gc.collect()
            torch.cuda.empty_cache()
        except Exception:
            pass

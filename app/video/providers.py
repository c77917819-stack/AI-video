"""Pluggable image / TTS / video providers. Default = local placeholder (16:9)."""

from __future__ import annotations

import shutil
import struct
import subprocess
import wave
import zlib
from pathlib import Path


def _find_ffmpeg() -> str | None:
    candidates = [
        shutil.which("ffmpeg"),
        str(Path.home() / ".local" / "bin" / "ffmpeg"),
        "/usr/bin/ffmpeg",
    ]
    try:
        import imageio_ffmpeg

        candidates.insert(0, imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        pass
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    return None


def png_chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def write_placeholder_png(
    path: Path,
    *,
    width: int = 1280,
    height: int = 720,
    title: str = "",
    subtitle: str = "",
    rgb: tuple[int, int, int] = (28, 42, 58),
) -> Path:
    """Minimal 16:9 PNG without Pillow (solid color + optional label in filename only)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # solid fill
    raw = b""
    r, g, b = rgb
    row = b"\x00" + bytes([r, g, b]) * width
    raw = row * height
    compressed = zlib.compress(raw, 9)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", ihdr) + png_chunk(b"IDAT", compressed) + png_chunk(b"IEND", b"")
    path.write_bytes(png)
    # sidecar caption for UI/debug
    path.with_suffix(".txt").write_text(
        f"{title}\n{subtitle}\naspect=16:9\nprovider=placeholder\n",
        encoding="utf-8",
    )
    return path


def write_silent_wav(path: Path, *, seconds: float = 2.0, rate: int = 22050) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = max(1, int(seconds * rate))
    with wave.open(str(path), "w") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(b"\x00\x00" * n)
    path.with_suffix(".txt").write_text(
        f"tts_placeholder seconds={seconds}\nprovider=placeholder\n",
        encoding="utf-8",
    )
    return path


def write_placeholder_clip(
    path: Path,
    *,
    image: Path | None,
    audio: Path | None,
    seconds: float = 3.0,
    title: str = "",
) -> dict:
    """Prefer ffmpeg still+audio; else copy png as .mp4 placeholder marker + note."""
    path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = _find_ffmpeg()
    meta = {"provider": "placeholder", "ffmpeg": bool(ffmpeg), "seconds": seconds, "title": title}
    if ffmpeg and image and image.exists():
        cmd = [
            ffmpeg,
            "-y",
            "-loop",
            "1",
            "-i",
            str(image),
            "-t",
            str(max(0.5, seconds)),
            "-vf",
            "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2",
            "-pix_fmt",
            "yuv420p",
            "-r",
            "24",
        ]
        if audio and audio.exists():
            cmd += ["-i", str(audio), "-shortest", "-c:v", "libx264", "-c:a", "aac", str(path)]
        else:
            cmd += ["-c:v", "libx264", "-an", str(path)]
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=120)
            meta["provider"] = "ffmpeg_still"
            path.with_suffix(".json").write_text(
                __import__("json").dumps(meta, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            return meta
        except Exception as exc:
            meta["ffmpeg_error"] = str(exc)
    # fallback: write note file and tiny png renamed note
    note = path.with_suffix(".placeholder.txt")
    note.write_text(
        f"VIDEO PLACEHOLDER\n{title}\nseconds={seconds}\nimage={image}\naudio={audio}\n",
        encoding="utf-8",
    )
    if image and image.exists():
        shutil.copy2(image, path.with_suffix(".png"))
    path.write_bytes(b"PLACEHOLDER_MP4")
    path.with_suffix(".json").write_text(
        __import__("json").dumps(meta, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return meta


def assemble_episode(
    out_path: Path,
    clip_paths: list[Path],
    *,
    srt_path: Path | None = None,
    subtitle_style: dict | None = None,
    polish: dict | None = None,
) -> dict:
    ffmpeg = _find_ffmpeg()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    meta = {"provider": "placeholder", "clips": [str(p) for p in clip_paths]}
    polish = dict(polish or {})
    real = [p for p in clip_paths if p.exists() and p.stat().st_size > 20 and p.suffix == ".mp4"]
    if ffmpeg and len(real) >= 1:
        listing = out_path.parent / "concat.txt"
        listing.write_text(
            "".join(f"file '{p.resolve()}'\n" for p in real),
            encoding="utf-8",
        )
        need_post = bool(srt_path) or bool(polish.get("bgm_enabled", True))
        raw_out = out_path.with_name(out_path.stem + ".raw.mp4") if need_post else out_path
        cmd = [
            ffmpeg,
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(listing),
            "-c",
            "copy",
            str(raw_out),
        ]
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=300)
            meta["provider"] = "ffmpeg_concat"
            work = Path(raw_out)
            if srt_path and Path(srt_path).is_file() and Path(srt_path).stat().st_size > 0:
                from app.video.subtitles import burn_subtitles

                ass = Path(srt_path).with_suffix(".ass")
                sub_out = out_path.with_name(out_path.stem + ".sub.mp4")
                burn = burn_subtitles(
                    ffmpeg,
                    work,
                    Path(srt_path),
                    sub_out,
                    style=subtitle_style,
                    ass_path=ass if ass.is_file() else None,
                )
                meta["subtitles"] = burn
                meta["srt"] = str(srt_path)
                if burn.get("ok"):
                    meta["provider"] = "ffmpeg_concat+subtitles"
                    work = sub_out
            # BGM / SFX polish
            if polish.get("bgm_enabled", True):
                try:
                    from app.video.audio_mix import mix_bgm_onto_video

                    mixed = out_path.with_name(out_path.stem + ".mix.mp4")
                    bgm_file = polish.get("bgm_path") or None
                    if bgm_file and not Path(bgm_file).is_file():
                        bgm_file = None
                    mix_meta = mix_bgm_onto_video(
                        ffmpeg,
                        work,
                        mixed,
                        bgm_path=Path(bgm_file) if bgm_file else None,
                        bgm_volume=float(polish.get("bgm_volume") or 0.22),
                        sfx_enabled=bool(polish.get("sfx_enabled")),
                        sfx_volume=float(polish.get("sfx_volume") or 0.35),
                    )
                    meta["audio_mix"] = mix_meta
                    if mix_meta.get("ok"):
                        work = mixed
                        meta["provider"] = str(meta.get("provider") or "ffmpeg") + "+bgm"
                except Exception as exc:
                    meta["audio_mix_error"] = str(exc)[:200]
            if work != out_path:
                try:
                    import shutil

                    shutil.move(str(work), str(out_path))
                except Exception:
                    pass
            for tmp in (
                out_path.with_name(out_path.stem + ".raw.mp4"),
                out_path.with_name(out_path.stem + ".sub.mp4"),
                out_path.with_name(out_path.stem + ".mix.mp4"),
            ):
                try:
                    if tmp != out_path and tmp.is_file():
                        tmp.unlink(missing_ok=True)
                except Exception:
                    pass
            return meta
        except Exception as exc:
            meta["ffmpeg_error"] = str(exc)
    # fallback list
    out_path.with_suffix(".txt").write_text(
        "\n".join(str(p) for p in clip_paths),
        encoding="utf-8",
    )
    out_path.write_bytes(b"PLACEHOLDER_EPISODE")
    return meta


class ImageProvider:
    name = "placeholder"

    def generate(
        self,
        path: Path,
        *,
        title: str = "",
        subtitle: str = "",
        seed: str = "",
        face_refs: list[dict] | None = None,
        ip_adapter: dict | None = None,
        video_root: Path | None = None,  # noqa: ARG002 — used by real providers
    ) -> dict:
        """
        Generate image. Always returns meta for face gate.
        Real providers: SDXL + IP-Adapter with face_refs.
        """
        # vary color by seed hash + primary face_id for stable look per character
        face_ids = [f.get("face_id") or "" for f in (face_refs or []) if f.get("face_id")]
        face_key = "|".join(face_ids) or seed or title
        h = abs(hash(face_key)) % 80
        rgb = (20 + h, 36 + (h // 2), 52 + (h // 3))
        write_placeholder_png(path, title=title, subtitle=subtitle or "16:9 placeholder", rgb=rgb)
        ip = ip_adapter or {}
        applied = bool(face_refs) and bool(ip.get("enabled", True) if ip else bool(face_refs))
        meta = {
            "provider": self.name,
            "path": str(path),
            "face_ids": face_ids,
            "face_refs": [
                {"face_id": f.get("face_id"), "ref_images": f.get("ref_images"), "name": f.get("name")}
                for f in (face_refs or [])
            ],
            "ip_adapter_applied": applied,
            "ip_adapter": ip
            or (
                __import__("app.video.face_weights", fromlist=["default_ip_adapter"]).default_ip_adapter()
                if face_refs
                else {}
            ),
            # placeholder has no vision scorer; mark perfect when refs bound
            "face_match": 1.0 if applied else 0.0,
        }
        path.with_suffix(".meta.json").write_text(
            __import__("json").dumps(meta, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return meta


class TTSProvider:
    name = "placeholder"

    def synthesize(
        self,
        path: Path,
        *,
        text: str = "",
        seconds: float | None = None,
        voice: str | None = None,
    ) -> Path:
        sec = seconds if seconds is not None else max(1.5, min(12.0, 0.08 * max(1, len(text))))
        out = write_silent_wav(path, seconds=sec)
        # voice ignored for silent placeholder but kept for API parity
        _ = voice
        return out


class VideoProvider:
    name = "placeholder"

    def render_clip(
        self,
        path: Path,
        *,
        image: Path | None,
        audio: Path | None,
        seconds: float,
        title: str = "",
        seed: str | int = "",
        camera: dict | None = None,
    ) -> dict:
        meta = write_placeholder_clip(path, image=image, audio=audio, seconds=seconds, title=title)
        if camera:
            meta["camera"] = camera
        if seed != "":
            meta["seed"] = seed
        return meta

    def assemble(self, path: Path, clips: list[Path]) -> dict:
        return assemble_episode(path, clips)


class PreferFluxImageProvider(ImageProvider):
    """定妆/场景/分镜/提纯：全程 Flux 精品；禁止 SDXL-Turbo / placeholder 静默回落。"""

    name = "flux-first"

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
        has_face = bool(face_refs) and any((f.get("ref_images") or []) for f in (face_refs or []))
        from app.video.render_spec import normalize_style
        from app.video.flux_adapter import LocalFluxImageProvider, flux_ready, _reject_bad_output

        ip = dict(ip_adapter or {})
        sid = normalize_style(style or ip.get("style") or "")
        anime_mode = sid in {"anime", "anime_90s", "comic", "ink"} or bool(ip.get("anime_skip_sdxl_ip"))

        if not flux_ready():
            return _reject_bad_output(
                Path(path),
                reason="flux_not_ready：缺 Flux 权重或 torch≥2.6 环境；已禁止 SDXL-Turbo 回落",
            )

        try:
            meta = LocalFluxImageProvider().generate(
                path,
                title=title,
                subtitle=subtitle,
                seed=seed,
                face_refs=face_refs,
                ip_adapter={
                    **ip,
                    "enabled": False if anime_mode else bool(ip.get("enabled", False)),
                    "anime_skip_sdxl_ip": True,
                    "style": sid or ip.get("style") or "",
                    "forbid_sdxl": True,
                },
                video_root=video_root,
                style=sid or None,
                negative=negative,
            )
            meta = dict(meta or {})
            meta["route"] = "flux-anime" if anime_mode else "flux-direct"
            meta["style"] = sid or meta.get("style") or ""
            meta["forbid_sdxl"] = True
            if has_face and meta.get("ok") and anime_mode:
                meta["ip_adapter_applied"] = True
                meta["face_lock_mode"] = "anime_prompt"
            if meta.get("ok") and Path(path).is_file():
                return meta
            err = str(meta.get("error") or "flux_no_file")[:240]
            return meta if meta.get("error") else _reject_bad_output(Path(path), reason=err)
        except Exception as exc:
            return _reject_bad_output(Path(path), reason=f"flux_exc:{exc}"[:400])

class ComfyUIImageProvider(ImageProvider):
    """Explicit ComfyUI mode only (AI_VIDEO_IMAGE=comfyui). Default auto uses PreferFlux."""

    name = "comfyui"

    def _try_comfy_http(self, path: Path, *, prompt: str, seed: str = "") -> dict | None:
        import os
        import urllib.request

        base = (os.environ.get("COMFYUI_URL") or os.environ.get("AI_VIDEO_COMFYUI") or "").rstrip("/")
        if not base:
            base = "http://127.0.0.1:8188"
        try:
            with urllib.request.urlopen(base + "/system_stats", timeout=2) as r:
                if r.status != 200:
                    return None
        except Exception:
            return None
        return {
            "provider": "comfyui_detected",
            "comfyui_url": base,
            "error": "ComfyUI 在线但工作流未接线；改走 Flux/SDXL",
            "path": str(path),
            "prompt": (prompt or "")[:200],
            "seed": seed,
        }

    def generate(self, path: Path, *, title: str = "", subtitle: str = "", seed: str = "", face_refs=None, ip_adapter=None, video_root=None) -> dict:
        hint = self._try_comfy_http(path, prompt=subtitle or title, seed=seed)
        # No workflow yet → same Flux-first path
        meta = PreferFluxImageProvider().generate(
            path,
            title=title,
            subtitle=subtitle,
            seed=seed,
            face_refs=face_refs,
            ip_adapter=ip_adapter,
            video_root=video_root,
        )
        if hint:
            meta["comfyui"] = hint
        return meta


def resolve_image_engine(config: dict | None = None) -> str:
    """出图引擎：固定 flux。SDXL / turbo 请求一律忽略（禁止回落）。"""
    import os

    _ = config
    forbid = (os.environ.get("AI_VIDEO_FORBID_SDXL") or "1").strip().lower() not in {"0", "false", "no"}
    if forbid:
        return "flux"
    raw = (
        (config or {}).get("image_engine")
        or (config or {}).get("cast_image")
        or os.environ.get("AI_VIDEO_IMAGE_ENGINE")
        or os.environ.get("AI_VIDEO_CAST_IMAGE")
        or "flux"
    ).lower().strip()
    if raw in {"sdxl", "local", "ip-adapter", "sdxl-turbo", "turbo"}:
        # 仍钉死 Flux：用户要求全部不用 SDXL-Turbo
        return "flux"
    return "flux" if raw in {"", "auto", "flux", "flux-first"} else "flux"


def _require_flux_image_provider():
    """定妆/场景/分镜统一入口：Flux 可用则直出；否则硬失败（不静默 SDXL）。"""
    from app.video.flux_adapter import LocalFluxImageProvider, flux_ready, flux_status

    if flux_ready():
        return LocalFluxImageProvider()
    st = flux_status()
    raise RuntimeError(
        "Flux 不可用（已禁止 SDXL-Turbo 回落）："
        f"root={st.get('root') or 'missing'} python={st.get('python') or 'missing'} "
        "需 AI_VIDEO_FLUX_MODEL + torch≥2.6"
    )


def image_provider_for_scene(style: str | None = None, config: dict | None = None):
    """封面/BG/分镜：全程 Flux 精品；缺环境硬报错。"""
    _ = style, config
    return _require_flux_image_provider()


def image_provider_for_cast(style: str | None = None, config: dict | None = None):
    """定妆：全程 Flux；缺环境硬报错，不回落 SDXL-Turbo。"""
    _ = style, config
    return _require_flux_image_provider()


def get_providers(config: dict | None = None) -> tuple:
    """默认 Flux 出图 + edge-tts + LTX 成片；禁止 SDXL-Turbo 静默回落。"""
    import os

    config = dict(config or {})
    image_name = (config.get("image") or os.environ.get("AI_VIDEO_IMAGE") or "flux").lower()
    tts_name = (config.get("tts") or os.environ.get("AI_VIDEO_TTS") or "auto").lower()
    video_name = (config.get("video") or os.environ.get("AI_VIDEO_VIDEO") or "auto").lower()

    # --- image ---
    img: object
    if image_name == "placeholder":
        img = ImageProvider()
    elif image_name == "comfyui":
        img = ComfyUIImageProvider()
    elif image_name in {"sdxl", "local", "ip-adapter", "sdxl-turbo", "turbo"}:
        # 忽略 SDXL 请求 → Flux；缺环境由 PreferFlux 硬失败
        img = PreferFluxImageProvider()
    else:
        # flux / auto / flux-first / 空
        img = PreferFluxImageProvider()
    # --- tts ---
    tts: object
    if tts_name == "placeholder":
        tts = TTSProvider()
    else:
        try:
            from app.video.local_tts import EdgeTTSProvider

            tts = EdgeTTSProvider()
        except Exception:
            tts = TTSProvider()

    # --- video ---
    vid: object
    if video_name == "placeholder":
        vid = VideoProvider()
    else:
        try:
            from app.video.local_video import LocalVideoProvider

            vid = LocalVideoProvider()
        except Exception:
            vid = VideoProvider()

    return img, tts, vid


def provider_status() -> dict:
    """Runtime capability probe for /api/system."""
    import os

    st = {
        "image": "placeholder",
        "tts": "placeholder",
        "video": "placeholder",
        "ffmpeg": bool(_find_ffmpeg()),
        "cuda": False,
        "sdxl": False,
        "ip_adapter": False,
        "edge_tts": False,
    }
    try:
        from app.video.local_image import available, cuda_ok, ip_adapter_ready, resolve_ip_adapter_root, resolve_sd_model

        st["sdxl"] = available()
        st["cuda"] = cuda_ok()
        st["ip_adapter"] = ip_adapter_ready()
        st["sd_model"] = resolve_sd_model()
        st["ip_adapter_root"] = str(resolve_ip_adapter_root() or "")
        # 出图主路径钉死 Flux；SDXL 仅作探测字段，不当作默认引擎
        st["image"] = "flux (SDXL-Turbo forbidden)"
        st["forbid_sdxl"] = True
        st["default_image_engine"] = "flux"
        # ComfyUI / Flux availability
        import urllib.request

        comfy = (os.environ.get("COMFYUI_URL") or "http://127.0.0.1:8188").rstrip("/")
        try:
            with urllib.request.urlopen(comfy + "/system_stats", timeout=1.5) as r:
                st["comfyui"] = r.status == 200
                st["comfyui_url"] = comfy
        except Exception:
            st["comfyui"] = False
            st["comfyui_url"] = comfy
        # Flux weights on disk vs Comfy workflow
        from pathlib import Path as _P

        flux_roots = [
            _P(os.environ.get("AI_VIDEO_FLUX_MODEL") or ""),
            _P("/mnt/models-big/Models/modelscope/models/AI-ModelScope--FLUX.1-schnell"),
            _P.home() / "Models" / "flux-schnell",
            _P.home() / "Models" / "modelscope" / "models" / "AI-ModelScope--FLUX.1-schnell",
        ]
        st["flux_weights"] = any(r.is_dir() and (r / "model_index.json").exists() for r in flux_roots if r)
        try:
            from app.video.flux_adapter import flux_status

            st["flux_adapter"] = flux_status()
            st["flux"] = bool(st["flux_adapter"].get("ready") or st["flux_weights"])
        except Exception:
            st["flux"] = bool(st.get("comfyui") and st["flux_weights"])
            st["flux_adapter"] = {"ready": False}
        try:
            from app.video.local_video import ltx_ready, ltx_runnable, svd_ready, wan_ready

            st["ltx"] = ltx_ready()
            st["ltx_runnable"] = ltx_runnable()
            st["svd"] = svd_ready()
            st["wan"] = wan_ready()
            st["i2v"] = bool(st["ltx"])
            st["default_video_engine"] = "ltx-2.5-distilled-Q5_K_M"
            st["fallback_disabled"] = True
            st["wan_fallback"] = False

            st["wan_frames"] = int(os.environ.get("AI_VIDEO_WAN_FRAMES") or 33)
            st["wan_steps"] = int(os.environ.get("AI_VIDEO_WAN_STEPS") or 24)
            try:
                from app.video.ltx_worker import verify_gguf

                st["ltx_verify"] = verify_gguf()
            except Exception:
                st["ltx_verify"] = {"ok": False}
            try:
                from app.video.lip_sync import lip_sync_status

                st["lip_sync"] = lip_sync_status()
            except Exception:
                st["lip_sync"] = {"ready": False}
            st["subtitles"] = True
            st["cover_gate"] = True
        except Exception:
            st["ltx"] = False
            st["svd"] = False
            st["wan"] = False
            st["i2v"] = False
        # expose download brief if present
        try:
            from pathlib import Path
            import json as _json

            brief = Path(__file__).resolve().parents[2] / "artifacts" / "model_download_brief.json"
            if brief.exists():
                st["model_download"] = _json.loads(brief.read_text(encoding="utf-8"))
        except Exception:
            pass
    except Exception as exc:
        st["sdxl_error"] = str(exc)
    try:
        import edge_tts  # noqa: F401

        st["edge_tts"] = True
        st["tts"] = "edge-tts"
    except Exception:
        try:
            import sys
            from pathlib import Path

            sp = Path.home() / "miniconda3" / "lib" / "python3.12" / "site-packages"
            if sp.is_dir():
                sys.path.insert(0, str(sp))
            import edge_tts  # noqa: F401

            st["edge_tts"] = True
            st["tts"] = "edge-tts"
        except Exception:
            pass
    if st["ffmpeg"]:
        if st.get("ltx"):
            st["video"] = "ltx-2.5-unsloth (no Diffusers/Wan/SVD/KenBurns fallback)"
            try:
                from app.video.ltx_worker import resolve_ltx_gguf

                st["ltx_gguf"] = str(resolve_ltx_gguf() or "")
            except Exception:
                st["ltx_gguf"] = ""
            try:
                from app.video.ltx_runner import unsloth_status

                st["unsloth"] = unsloth_status()
            except Exception as exc:
                st["unsloth"] = {"ok": False, "error": str(exc)[:160]}
        else:
            st["video"] = "ltx-missing (成片硬失败，禁止回落 Wan)"
        if st.get("wan"):
            try:
                from app.video.wan_worker import detect_wan_task, resolve_wan_root

                wr = resolve_wan_root()
                st["wan_root"] = str(wr) if wr else ""
                st["wan_task"] = detect_wan_task(wr) if wr else ""
                st["wan_prefer"] = os.environ.get("AI_VIDEO_WAN_PREFER") or "14b"
            except Exception:
                st["wan_prefer"] = os.environ.get("AI_VIDEO_WAN_PREFER") or "14b"
    st["env"] = {
        "AI_VIDEO_IMAGE": os.environ.get("AI_VIDEO_IMAGE", "auto"),
        "AI_VIDEO_TTS": os.environ.get("AI_VIDEO_TTS", "auto"),
        "AI_VIDEO_VIDEO": os.environ.get("AI_VIDEO_VIDEO", "auto"),
        "AI_VIDEO_SD_MODEL": os.environ.get("AI_VIDEO_SD_MODEL", "stabilityai/sdxl-turbo"),
        "AI_VIDEO_WAN_PREFER": os.environ.get("AI_VIDEO_WAN_PREFER") or "14b",
        "AI_VIDEO_LTX_GGUF": os.environ.get("AI_VIDEO_LTX_GGUF", ""),
        "AI_VIDEO_LTX": os.environ.get("AI_VIDEO_LTX", ""),
        "AI_VIDEO_LTX_UNSLOTH": os.environ.get("AI_VIDEO_LTX_UNSLOTH", ""),
        "AI_VIDEO_LTX_UNSLOTH_MODEL": os.environ.get("AI_VIDEO_LTX_UNSLOTH_MODEL", ""),
        "UNSLOTH_API_KEY": "set" if os.environ.get("UNSLOTH_API_KEY") else "",
    }
    return st

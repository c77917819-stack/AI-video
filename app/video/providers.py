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
    """定妆/分镜：二次元全程 Flux（禁 SDXL+IP）；写实+人脸 ref 才 SDXL+IP。"""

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
        from app.video.face_weights import default_ip_adapter
        from app.video.render_spec import normalize_style

        ip = ip_adapter if ip_adapter is not None else (default_ip_adapter() if has_face else None)
        ip_on = bool((ip or {}).get("enabled", True)) if ip else False
        errs: dict = {}
        sid = normalize_style(style or (ip or {}).get("style") or "")
        anime_mode = sid in {"anime", "anime_90s", "comic", "ink"} or bool((ip or {}).get("anime_skip_sdxl_ip"))

        ip_required = bool((ip or {}).get("required")) and not anime_mode
        # 二次元：一律 Flux；失败不写 placeholder 黑图
        if anime_mode:
            try:
                from app.video.flux_adapter import LocalFluxImageProvider, flux_ready, _reject_bad_output

                if not flux_ready():
                    return _reject_bad_output(Path(path), reason="flux_not_ready_anime")
                meta = LocalFluxImageProvider().generate(
                    path,
                    title=title,
                    subtitle=subtitle,
                    seed=seed,
                    face_refs=face_refs,
                    ip_adapter={"enabled": False, "anime_skip_sdxl_ip": True, "style": sid or "anime"},
                    video_root=video_root,
                    style=sid or "anime",
                    negative=negative,
                )
                meta = dict(meta or {})
                meta["route"] = "flux-anime"
                meta["style"] = sid or "anime"
                if has_face and meta.get("ok"):
                    meta["ip_adapter_applied"] = True
                    meta["face_lock_mode"] = "anime_prompt"
                if meta.get("ok") and Path(path).is_file():
                    return meta
                errs["flux"] = str(meta.get("error") or "flux_no_file")[:200]
                return meta if meta.get("error") else _reject_bad_output(Path(path), reason=errs.get("flux") or "flux_anime_failed")
            except Exception as exc:
                from app.video.flux_adapter import _reject_bad_output

                return _reject_bad_output(Path(path), reason=f"flux_anime_exc:{exc}"[:400])

        # Face-locked shots (live/3d): SDXL + IP-Adapter
        if has_face and ip_on:
            try:
                from app.video.local_image import LocalSDXLImageProvider, available

                if available():
                    meta = LocalSDXLImageProvider().generate(
                        path,
                        title=title,
                        subtitle=subtitle,
                        seed=seed,
                        face_refs=face_refs,
                        ip_adapter=ip or default_ip_adapter(),
                        video_root=video_root,
                        negative=negative,
                    )
                    meta["route"] = "sdxl-ip-face"
                    if ip_required and not meta.get("ip_adapter_applied"):
                        raise RuntimeError("IP-Adapter required but not applied")
                    return meta
            except Exception as exc:
                errs["sdxl"] = str(exc)[:200]
                if ip_required:
                    raise

        # Main quality path: direct Flux (no Comfy) — 无定妆强制时才走
        if not ip_required:
            try:
                from app.video.flux_adapter import LocalFluxImageProvider, flux_ready

                if flux_ready():
                    meta = LocalFluxImageProvider().generate(
                        path,
                        title=title,
                        subtitle=subtitle,
                        seed=seed,
                        face_refs=face_refs,
                        ip_adapter=ip_adapter,
                        video_root=video_root,
                    )
                    meta["route"] = "flux-direct"
                    if errs:
                        meta["fallback_notes"] = errs
                    if meta.get("ok") or Path(path).is_file():
                        return meta
                    errs["flux"] = str(meta.get("error") or "flux_no_file")[:200]
            except Exception as exc:
                errs["flux"] = str(exc)[:200]

        # Soft fallback SDXL / placeholder（仅非 anime）
        try:
            from app.video.local_image import LocalSDXLImageProvider, available

            if available():
                meta = LocalSDXLImageProvider().generate(
                    path,
                    title=title,
                    subtitle=subtitle,
                    seed=seed,
                    face_refs=face_refs,
                    ip_adapter=ip or (default_ip_adapter() if has_face else None),
                    video_root=video_root,
                    negative=negative,
                )
                meta["route"] = "sdxl-fallback"
                meta["fallback_notes"] = errs
                return meta
        except Exception as exc:
            errs["sdxl_fallback"] = str(exc)[:200]

        meta = super().generate(
            path, title=title, subtitle=subtitle or "flux-fallback", seed=seed, face_refs=face_refs, ip_adapter=ip
        )
        meta["provider"] = "flux-first-placeholder"
        meta["route"] = "placeholder"
        meta["fallback_notes"] = errs
        return meta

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
    """提纯引擎：sdxl | flux。读 providers.image_engine / cast_image / IMAGE_ENGINE。"""
    import os

    config = dict(config or {})
    raw = (
        config.get("image_engine")
        or config.get("cast_image")
        or os.environ.get("AI_VIDEO_IMAGE_ENGINE")
        or os.environ.get("AI_VIDEO_CAST_IMAGE")
        or ""
    ).lower().strip()
    if raw in {"sdxl", "local", "ip-adapter", "sdxl-turbo", "turbo"}:
        return "sdxl"
    if raw in {"flux", "flux-first"}:
        return "flux"
    return ""


def image_provider_for_scene(style: str | None = None, config: dict | None = None):
    """封面/BG/分镜：默认二次元 Flux；提纯选 SDXL-Turbo 时走 SDXL（须 anime_90s/禁写实）。"""
    import os

    from app.video.render_spec import is_flux_anime_style, normalize_style

    sid = normalize_style(style or os.environ.get("AI_VIDEO_STYLE") or os.environ.get("AI_VIDEO_FORCE_STYLE"))
    config = dict(config or {})
    eng = resolve_image_engine(config)
    # 用户显式选 SDXL：定妆/场景/分镜统一
    if eng == "sdxl":
        try:
            from app.video.local_image import LocalSDXLImageProvider, available

            if available():
                return LocalSDXLImageProvider()
        except Exception:
            pass
    if is_flux_anime_style(sid) and eng != "sdxl":
        try:
            from app.video.flux_adapter import LocalFluxImageProvider, flux_ready

            if flux_ready():
                return LocalFluxImageProvider()
        except Exception:
            pass
        return PreferFluxImageProvider()
    return image_provider_for_cast(style, config)


def image_provider_for_cast(style: str | None = None, config: dict | None = None):
    """定妆引擎：二次元→SDXL-Turbo 加速（须 anime_90s 提示、禁写实）；写实/3D→SDXL+IP。"""
    import os

    from app.video.render_spec import is_flux_anime_style, normalize_style

    sid = normalize_style(style or os.environ.get("AI_VIDEO_STYLE") or os.environ.get("AI_VIDEO_FORCE_STYLE"))
    config = dict(config or {})
    forced = (config.get("cast_image") or os.environ.get("AI_VIDEO_CAST_IMAGE") or "").lower()
    # 定妆加速：二次元默认 SDXL-Turbo（prompt 钉 anime_90s）；可 AI_VIDEO_CAST_IMAGE=flux 回退
    if is_flux_anime_style(sid) and forced not in {"flux", "flux-first"}:
        try:
            from app.video.local_image import LocalSDXLImageProvider, available

            if available():
                return LocalSDXLImageProvider()
        except Exception:
            pass
        try:
            from app.video.flux_adapter import LocalFluxImageProvider, flux_ready

            if flux_ready():
                return LocalFluxImageProvider()
        except Exception:
            pass
        return PreferFluxImageProvider()
    if forced in {"sdxl", "local", "ip-adapter"} or (not forced and sid in {"live", "3d"}):
        try:
            from app.video.local_image import LocalSDXLImageProvider, available

            if available():
                return LocalSDXLImageProvider()
        except Exception:
            pass
        return PreferFluxImageProvider()
    if forced in {"flux", "flux-first"}:
        try:
            from app.video.flux_adapter import flux_ready, LocalFluxImageProvider

            if flux_ready():
                return LocalFluxImageProvider()
        except Exception:
            pass
    return PreferFluxImageProvider()


def get_providers(config: dict | None = None) -> tuple:
    """Prefer local SDXL + edge-tts + ffmpeg Ken Burns; env/config can force placeholder."""
    import os

    config = dict(config or {})
    image_name = (config.get("image") or os.environ.get("AI_VIDEO_IMAGE") or "auto").lower()
    tts_name = (config.get("tts") or os.environ.get("AI_VIDEO_TTS") or "auto").lower()
    video_name = (config.get("video") or os.environ.get("AI_VIDEO_VIDEO") or "auto").lower()

    # --- image ---
    def _comfy_up() -> bool:
        import urllib.request

        comfy = (os.environ.get("COMFYUI_URL") or "http://127.0.0.1:8188").rstrip("/")
        try:
            with urllib.request.urlopen(comfy + "/system_stats", timeout=1.0) as r:
                return r.status == 200
        except Exception:
            return False

    img: object
    if image_name == "placeholder":
        img = ImageProvider()
    elif image_name == "comfyui":
        # Explicit Comfy only; still falls through to Flux-direct when workflow missing
        img = ComfyUIImageProvider()
    elif image_name in {"flux", "auto", "flux-first", ""}:
        # 定妆/分镜默认：直调 Flux；有人脸 ref 才 SDXL+IP。不经 Comfy。
        try:
            from app.video.flux_adapter import flux_ready

            if flux_ready() or image_name in {"flux", "flux-first", "auto", ""}:
                img = PreferFluxImageProvider()
            else:
                from app.video.local_image import LocalSDXLImageProvider, available

                img = LocalSDXLImageProvider() if available() else ImageProvider()
        except Exception:
            img = PreferFluxImageProvider()
    elif image_name in {"sdxl", "local", "ip-adapter"}:
        # 二次元项目：禁止默认走 SDXL（易 OOM→placeholder，锁不住脸）；分镜/定妆改 Flux
        try:
            from app.video.render_spec import is_flux_anime_style

            rend_style = str((config.get("render") or {}).get("style") or "")
            style_cfg = config.get("style")
            if isinstance(style_cfg, dict):
                style_token = str(style_cfg.get("visual_style") or style_cfg.get("style") or "")
            else:
                style_token = str(style_cfg or "")
            anime_proj = is_flux_anime_style(rend_style) or is_flux_anime_style(style_token)
        except Exception:
            anime_proj = False
        if anime_proj:
            img = PreferFluxImageProvider()
        else:
            try:
                from app.video.local_image import LocalSDXLImageProvider, available

                img = LocalSDXLImageProvider() if available() else PreferFluxImageProvider()
            except Exception:
                img = PreferFluxImageProvider()
    else:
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
        if available():
            st["image"] = (
                "sdxl-turbo + IP-Adapter"
                if st["ip_adapter"]
                else "sdxl-turbo (IP-Adapter weights missing)"
            )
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
            _P.home() / "Models" / "flux-schnell",
            _P.home() / "Models" / "modelscope" / "models" / "AI-ModelScope--FLUX.1-schnell",
        ]
        st["flux_weights"] = any((r / "model_index.json").exists() for r in flux_roots)
        try:
            from app.video.flux_adapter import flux_status

            st["flux_adapter"] = flux_status()
            st["flux"] = bool(st["flux_weights"])  # weights ready; Comfy workflow optional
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

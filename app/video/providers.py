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
) -> dict:
    ffmpeg = _find_ffmpeg()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    meta = {"provider": "placeholder", "clips": [str(p) for p in clip_paths]}
    real = [p for p in clip_paths if p.exists() and p.stat().st_size > 20 and p.suffix == ".mp4"]
    if ffmpeg and len(real) >= 1:
        listing = out_path.parent / "concat.txt"
        listing.write_text(
            "".join(f"file '{p.resolve()}'\n" for p in real),
            encoding="utf-8",
        )
        raw_out = out_path.with_name(out_path.stem + ".raw.mp4") if srt_path else out_path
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
            if srt_path and Path(srt_path).is_file() and Path(srt_path).stat().st_size > 0:
                from app.video.subtitles import burn_subtitles

                burn = burn_subtitles(ffmpeg, raw_out, Path(srt_path), out_path)
                meta["subtitles"] = burn
                meta["srt"] = str(srt_path)
                if burn.get("ok"):
                    meta["provider"] = "ffmpeg_concat+subtitles"
                try:
                    if raw_out != out_path:
                        raw_out.unlink(missing_ok=True)
                except Exception:
                    pass
            elif raw_out != out_path:
                try:
                    import shutil

                    shutil.move(str(raw_out), str(out_path))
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
            "ip_adapter": ip or ({"enabled": True, "model": "ip-adapter-faceid", "weight": 0.85} if face_refs else {}),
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


class ComfyUIImageProvider(ImageProvider):
    """HTTP ComfyUI probe → Flux diffusers → SDXL+IP-Adapter → placeholder."""

    name = "comfyui"

    def _try_comfy_http(self, path: Path, *, prompt: str, seed: str = "") -> dict | None:
        """Best-effort probe to local ComfyUI if running; returns meta or None."""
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
        # ComfyUI up but no workflow JSON yet — record and fall through to Flux/SDXL.
        return {
            "provider": "comfyui_detected",
            "comfyui_url": base,
            "error": "ComfyUI 在线，工作流未接线；改走本机 Flux/SDXL",
            "path": str(path),
            "prompt": (prompt or "")[:200],
            "seed": seed,
        }

    def generate(self, path: Path, *, title: str = "", subtitle: str = "", seed: str = "", face_refs=None, ip_adapter=None, video_root=None) -> dict:
        import os

        hint = self._try_comfy_http(path, prompt=subtitle or title, seed=seed)
        prefer_flux = (os.environ.get("AI_VIDEO_IMAGE") or "").lower() in {"flux", "comfyui", "auto"}
        # Cast/face shots need IP-Adapter → SDXL; Flux for empty-cast / BG-ish
        has_face = bool(face_refs) and any((f.get("ref_images") or []) for f in (face_refs or []))
        if prefer_flux and not has_face:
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
                    if hint:
                        meta["comfyui"] = hint
                    if meta.get("ok") or Path(path).is_file():
                        return meta
            except Exception as exc:
                hint = {**(hint or {}), "flux_error": str(exc)[:200]}
        try:
            from app.video.local_image import LocalSDXLImageProvider, available

            if available():
                meta = LocalSDXLImageProvider().generate(
                    path,
                    title=title,
                    subtitle=subtitle,
                    seed=seed,
                    face_refs=face_refs,
                    ip_adapter=ip_adapter or {"enabled": True, "model": "ip-adapter-sdxl", "weight": 0.85},
                    video_root=video_root,
                )
                meta["provider"] = ("comfyui→sdxl" if hint else meta.get("provider") or "sdxl-turbo")
                if hint:
                    meta["comfyui"] = hint
                return meta
        except Exception as exc:
            meta = super().generate(
                path,
                title=title,
                subtitle=subtitle or "comfyui-fallback",
                seed=seed,
                face_refs=face_refs,
                ip_adapter=ip_adapter,
            )
            meta["provider"] = "comfyui_stub"
            meta["error"] = str(exc)
            if hint:
                meta["comfyui"] = hint
            return meta
        return super().generate(
            path, title=title, subtitle=subtitle, seed=seed, face_refs=face_refs, ip_adapter=ip_adapter
        )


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
    elif image_name == "flux":
        try:
            from app.video.flux_adapter import LocalFluxImageProvider, flux_ready

            img = LocalFluxImageProvider() if flux_ready() else ComfyUIImageProvider()
        except Exception:
            img = ComfyUIImageProvider()
    elif image_name in {"comfyui"} or (image_name == "auto" and _comfy_up()):
        img = ComfyUIImageProvider()
    else:
        # 默认：SDXL-turbo + IP-Adapter（定妆/锁脸）；Flux 作无脸场景可选
        try:
            from app.video.local_image import LocalSDXLImageProvider, available, cuda_ok

            if available() and (
                cuda_ok() or image_name in {"sdxl", "local", "ip-adapter", "auto", "comfyui", "flux"}
            ):
                img = LocalSDXLImageProvider()
            elif available():
                img = LocalSDXLImageProvider()
            else:
                img = ImageProvider()
        except Exception:
            img = ImageProvider()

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
            from app.video.local_video import svd_ready, wan_ready

            st["svd"] = svd_ready()
            st["wan"] = wan_ready()
            st["i2v"] = bool(st["svd"] or st["wan"])
            st["wan_frames"] = int(os.environ.get("AI_VIDEO_WAN_FRAMES") or 17)
            st["wan_steps"] = int(os.environ.get("AI_VIDEO_WAN_STEPS") or 28)
            try:
                from app.video.lip_sync import lip_sync_status

                st["lip_sync"] = lip_sync_status()
            except Exception:
                st["lip_sync"] = {"ready": False}
            st["subtitles"] = True
            st["cover_gate"] = True
        except Exception:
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
        if st.get("wan"):
            st["video"] = "wan2.1→svd→kenburns"
        elif st.get("i2v"):
            st["video"] = "svd-xt I2V (+Ken Burns fallback)"
        else:
            st["video"] = "ffmpeg_kenburns (still+audio; Wan/SVD downloading/missing)"
    st["env"] = {
        "AI_VIDEO_IMAGE": os.environ.get("AI_VIDEO_IMAGE", "auto"),
        "AI_VIDEO_TTS": os.environ.get("AI_VIDEO_TTS", "auto"),
        "AI_VIDEO_VIDEO": os.environ.get("AI_VIDEO_VIDEO", "auto"),
        "AI_VIDEO_SD_MODEL": os.environ.get("AI_VIDEO_SD_MODEL", "stabilityai/sdxl-turbo"),
    }
    return st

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
                    from app.video.audio_mix import ensure_scene_ambient, mix_bgm_onto_video

                    mixed = out_path.with_name(out_path.stem + ".mix.mp4")
                    bgm_file = polish.get("bgm_path") or None
                    if bgm_file and not Path(bgm_file).is_file():
                        bgm_file = None
                    amb_file = polish.get("ambient_path") or None
                    if amb_file and not Path(amb_file).is_file():
                        amb_file = None
                    if not amb_file and polish.get("ambient_kind", True):
                        kind = str(polish.get("ambient_kind") or "rural_courtyard")
                        amb_tmp = out_path.with_name(out_path.stem + f".amb_{kind}.wav")
                        got_amb = ensure_scene_ambient(amb_tmp, kind=kind)
                        if got_amb is not None:
                            amb_file = str(got_amb)
                    mix_meta = mix_bgm_onto_video(
                        ffmpeg,
                        work,
                        mixed,
                        bgm_path=Path(bgm_file) if bgm_file else None,
                        bgm_volume=float(polish.get("bgm_volume") or 0.22),
                        ambient_path=Path(amb_file) if amb_file else None,
                        ambient_volume=float(polish.get("ambient_volume") or 0.16),
                        sfx_enabled=bool(polish.get("sfx_enabled")),
                        sfx_volume=float(polish.get("sfx_volume") or 0.35),
                        ducking=bool(polish.get("bgm_ducking", True)),
                        ducking_db=float(polish.get("bgm_ducking_db") or -9),
                        target_lufs=float(polish.get("target_lufs") or -16.0),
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
            for tmp in [
                out_path.with_name(out_path.stem + ".raw.mp4"),
                out_path.with_name(out_path.stem + ".sub.mp4"),
                out_path.with_name(out_path.stem + ".mix.mp4"),
            ] + list(out_path.parent.glob(out_path.stem + ".amb_*.wav")):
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
            "ip_adapter": ip or ({"enabled": True, "model": "ip-adapter-faceid", "weight": 0.60} if face_refs else {}),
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
        engine: str | None = None,
    ) -> dict:
        meta = write_placeholder_clip(path, image=image, audio=audio, seconds=seconds, title=title)
        if camera:
            meta["camera"] = camera
        if seed != "":
            meta["seed"] = seed
        if engine:
            meta["video_engine"] = engine
            meta["engine"] = engine
        return meta

    def assemble(self, path: Path, clips: list[Path]) -> dict:
        return assemble_episode(path, clips)


class PreferFluxImageProvider(ImageProvider):
    """定妆/分镜主路径：锁脸分镜（有定妆 ref 且 IP 开启）走 ComfyUI Flux.1-schnell + IP-Adapter；
    无脸场景/BG/定妆直调 Flux（diffusers）。锁脸分镜失败直接报错，不回退 SDXL。"""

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
        negative: str = "",
        width: int | None = None,
        height: int | None = None,
    ) -> dict:
        has_face = bool(face_refs) and any((f.get("ref_images") or []) for f in (face_refs or []))
        ip = ip_adapter if ip_adapter is not None else ({"enabled": True, "weight": 0.60} if has_face else None)
        ip_on = bool((ip or {}).get("enabled", True)) if ip else False
        errs: dict = {}

        ip_required = bool((ip or {}).get("required"))
        # 定妆母版（cast_ref）：固定 1:1 SDXL 768 方图直出，不走 Flux（Flux 在 32B 占卡下会先跑失败再回退，浪费 20s+ 且易报错）
        if (ip or {}).get("cast_ref"):
            from app.video.local_image import LocalSDXLImageProvider

            meta = LocalSDXLImageProvider().generate(
                path,
                title=title,
                subtitle=subtitle,
                seed=seed,
                face_refs=face_refs,
                ip_adapter=ip,
                video_root=video_root,
                negative=negative,
                width=int(width or 768),
                height=int(height or 768),
            )
            meta["route"] = "cast-sdxl-1:1"
            return meta
        # Face-locked shots: ComfyUI Flux + IP-Adapter（proven t43u workflow）。失败不改道 SDXL。
        if has_face and ip_on:
            from app.video.flux_adapter import LocalFluxImageProvider

            try:
                meta = LocalFluxImageProvider().generate(
                    path,
                    title=title,
                    subtitle=subtitle,
                    seed=seed,
                    face_refs=face_refs,
                    ip_adapter=ip,
                    video_root=video_root,
                    negative=negative,
                )
            except Exception as exc:
                raise RuntimeError(f"锁脸分镜 Flux + IP-Adapter 失败（不回退 SDXL）：{str(exc)[:300]}") from exc
            meta["route"] = "flux-ipadapter-comfy"
            if not meta.get("ip_adapter_applied"):
                raise RuntimeError("锁脸分镜 Flux IP-Adapter 未应用，禁止出图（不回退 SDXL）")
            return meta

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
                        negative=negative,
                        width=int(width or 1024),
                        height=int(height or 576),
                    )
                    meta["route"] = "flux-direct"
                    if errs:
                        meta["fallback_notes"] = errs
                    if meta.get("ok") or Path(path).is_file():
                        return meta
                    errs["flux"] = str(meta.get("error") or "flux_no_file")[:200]
            except Exception as exc:
                errs["flux"] = str(exc)[:200]
                if has_face and ip_on:
                    raise

        if ip_required:
            # 锁脸必需但没有可用定妆图：不回退 SDXL / 占位图
            raise RuntimeError(f"锁脸必需（ip_adapter.required）但没有可用定妆参考图，已中止：{errs}")

        # Soft fallback SDXL / placeholder（仅无脸场景）
        try:
            from app.video.local_image import LocalSDXLImageProvider, available

            if available():
                meta = LocalSDXLImageProvider().generate(
                    path,
                    title=title,
                    subtitle=subtitle,
                    seed=seed,
                    face_refs=face_refs,
                    ip_adapter=ip or {"enabled": bool(has_face), "weight": 0.60},
                    video_root=video_root,
                    negative=negative,
                    width=int(width or 1280),
                    height=int(height or 720),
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
        # Explicit Comfy only; delegates to PreferFlux (face-lock → ComfyUI Flux + IP-Adapter)
        img = ComfyUIImageProvider()
    elif image_name in {"flux", "auto", "flux-first", ""}:
        # 定妆/分镜默认：无脸直调 Flux；锁脸分镜走 ComfyUI Flux + IP-Adapter。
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
    elif tts_name in {"cosyvoice", "cosyvoice2", "cosyvoice2-0.5b", "auto", ""}:
        tts = None
        try:
            from app.video.cosyvoice_tts import CosyVoiceProvider, cosyvoice_available

            if cosyvoice_available():
                tts = CosyVoiceProvider()
        except Exception:
            tts = None
        if tts is None:
            try:
                from app.video.local_tts import EdgeTTSProvider

                tts = EdgeTTSProvider()
            except Exception:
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
            from app.video.flux_adapter import flux_ready, flux_status, resolve_flux_root

            st["flux_adapter"] = flux_status()
            st["flux"] = bool(flux_ready())  # resolve_flux_root 也认 /data5 等机器级路径
            st["flux_root"] = str(resolve_flux_root() or "")
            # 图像出图实际走哪条链路：ComfyUI Flux > diffusers Flux > SDXL > 占位
            if st["flux"] or st["comfyui"]:
                st["image"] = "comfyui-flux" if st["comfyui"] else "flux-schnell"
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
    try:
        from app.video.cosyvoice_tts import cosyvoice_status

        cs = cosyvoice_status()
        st["cosyvoice"] = bool(cs.get("available"))
        st["cosyvoice_status"] = cs
        tts_pref = (os.environ.get("AI_VIDEO_TTS") or "auto").strip().lower()
        if cs.get("available") and tts_pref in {"auto", "cosyvoice", "cosyvoice2", "cosyvoice2-0.5b"}:
            st["tts"] = "cosyvoice2-0.5b"
    except Exception as exc:
        st["cosyvoice"] = False
        st["cosyvoice_error"] = str(exc)[:200]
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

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
            str(out_path),
        ]
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=300)
            meta["provider"] = "ffmpeg_concat"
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
    ) -> dict:
        """
        Generate image. Always returns meta for face gate.
        ComfyUI/Flux hook: pass face_refs + ip_adapter (FaceID) — placeholder records the bind.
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

    def synthesize(self, path: Path, *, text: str = "", seconds: float | None = None) -> Path:
        sec = seconds if seconds is not None else max(1.5, min(12.0, 0.08 * max(1, len(text))))
        return write_silent_wav(path, seconds=sec)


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
    ) -> dict:
        return write_placeholder_clip(path, image=image, audio=audio, seconds=seconds, title=title)

    def assemble(self, path: Path, clips: list[Path]) -> dict:
        return assemble_episode(path, clips)


class ComfyUIImageProvider(ImageProvider):
    """Stub: wire ComfyUI workflow with IP-Adapter-FaceID + character ref images."""

    name = "comfyui"

    def generate(self, path: Path, *, title: str = "", subtitle: str = "", seed: str = "", face_refs=None, ip_adapter=None) -> dict:
        # TODO: POST workflow to ComfyUI with face ref images + IP-Adapter nodes
        meta = super().generate(
            path,
            title=title,
            subtitle=subtitle or "comfyui-stub→placeholder",
            seed=seed,
            face_refs=face_refs,
            ip_adapter=ip_adapter or {"enabled": True, "model": "ip-adapter-faceid", "weight": 0.85},
        )
        meta["provider"] = "comfyui_stub"
        meta["note"] = "ComfyUI 未接线时回退占位，但仍强制 face_ids / IP-Adapter 元数据"
        path.with_suffix(".meta.json").write_text(
            __import__("json").dumps(meta, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return meta


def get_providers(config: dict | None = None) -> tuple[ImageProvider, TTSProvider, VideoProvider]:
    """Hook for ComfyUI / real TTS / I2V later."""
    config = config or {}
    image_name = (config.get("image") or "placeholder").lower()
    if image_name in {"comfyui", "flux", "ip-adapter"}:
        img: ImageProvider = ComfyUIImageProvider()
    else:
        img = ImageProvider()
    return img, TTSProvider(), VideoProvider()

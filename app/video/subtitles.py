"""Episode subtitle track: dialogue → SRT/ASS → ffmpeg burn-in (styled)."""

from __future__ import annotations

import re
from pathlib import Path

PRESETS = {
    "plain": {
        "fontsize": 22,
        "primary": "&H00FFFFFF",
        "outline": "&H00000000",
        "outline_w": 1,
        "alignment": 2,
        "margin_v": 28,
        "bold": 0,
    },
    "highlight": {
        "fontsize": 24,
        "primary": "&H00FFFFFF",
        "secondary": "&H0000D7FF",  # amber-ish BGR
        "outline": "&H00101010",
        "outline_w": 2,
        "alignment": 2,
        "margin_v": 32,
        "bold": 0,
        "keyword_color": "&H0000D7FF",
    },
    "hero": {
        # 霸屏感：居中偏大
        "fontsize": 36,
        "primary": "&H002828FF",  # red-ish BGR
        "outline": "&H00FFFFFF",
        "outline_w": 3,
        "alignment": 5,  # center middle-ish (ASS numpad)
        "margin_v": 0,
        "bold": 1,
    },
}


def _sec_to_ts(sec: float) -> str:
    sec = max(0.0, float(sec))
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    ms = int(round((sec - int(sec)) * 1000))
    if ms >= 1000:
        s += 1
        ms = 0
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _sec_to_ass(sec: float) -> str:
    sec = max(0.0, float(sec))
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    cs = int(round((sec - int(sec)) * 100))
    if cs >= 100:
        s += 1
        cs = 0
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _clip_text_and_dur(cl: dict) -> tuple[str, float]:
    shot = cl.get("shot") or {}
    text = (shot.get("dialogue") or shot.get("visual") or cl.get("id") or "").strip()
    try:
        dur = float(shot.get("target_sec") or (cl.get("assets") or {}).get("render_meta", {}).get("target_sec") or 10)
    except (TypeError, ValueError):
        dur = 10.0
    return text, max(1.0, min(20.0, dur))


_KW_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]{2,}")


def _highlight_body(text: str, keyword_color: str) -> str:
    """Wrap first 1–2 content tokens in ASS color tags for highlight preset."""
    tokens = _KW_RE.findall(text)
    if not tokens:
        return text
    # pick longest token as "金句" highlight
    key = sorted(tokens, key=len, reverse=True)[0]
    if len(key) < 2:
        return text
    colored = "{\\c" + keyword_color + "&}" + key + "{\\c}"
    return text.replace(key, colored, 1)


def build_episode_srt(episode: dict, *, out_path: Path, style: dict | None = None) -> dict:
    """Build SRT (always) and optional ASS for styled burn-in. Returns meta."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    style = dict(style or {})
    preset_name = str(style.get("preset") or "plain")
    if preset_name not in PRESETS:
        preset_name = "plain"
    preset = dict(PRESETS[preset_name])
    # allow overrides
    for k in ("fontsize", "alignment", "margin_v", "outline_w", "bold"):
        if style.get(k) is not None:
            try:
                preset[k] = int(style[k])
            except (TypeError, ValueError):
                pass
    for k in ("primary", "outline", "keyword_color"):
        if style.get(k):
            preset[k] = str(style[k])

    cues: list[str] = []
    ass_events: list[str] = []
    t = 0.0
    n = 0
    for cl in episode.get("clips") or []:
        if cl.get("status") != "approved":
            continue
        text, dur = _clip_text_and_dur(cl)
        if not text:
            continue
        start, end = t, t + dur
        n += 1
        body = text.replace("\r\n", "\n").replace("\r", "\n")
        cues.append(f"{n}\n{_sec_to_ts(start)} --> {_sec_to_ts(end)}\n{body}\n")
        ass_body = body.replace("\n", "\\N")
        if preset_name == "highlight":
            ass_body = _highlight_body(ass_body, preset.get("keyword_color") or "&H0000D7FF")
        ass_events.append(
            f"Dialogue: 0,{_sec_to_ass(start)},{_sec_to_ass(end)},Default,,0,0,0,,{ass_body}"
        )
        t = end

    out_path.write_text("\n".join(cues) + ("\n" if cues else ""), encoding="utf-8")
    ass_path = out_path.with_suffix(".ass")
    ass = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1280\nPlayResY: 720\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,Sans,{preset['fontsize']},{preset.get('primary','&H00FFFFFF')},"
        f"{preset.get('secondary', preset.get('primary','&H00FFFFFF'))},"
        f"{preset.get('outline','&H00000000')},&H64000000,"
        f"{preset.get('bold',0)},0,0,0,100,100,0,0,1,{preset.get('outline_w',1)},0,"
        f"{preset.get('alignment',2)},40,40,{preset.get('margin_v',28)},1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        + "\n".join(ass_events)
        + ("\n" if ass_events else "")
    )
    ass_path.write_text(ass, encoding="utf-8")
    return {
        "cues": n,
        "duration_sec": t,
        "path": str(out_path),
        "ass_path": str(ass_path),
        "format": "srt+ass",
        "preset": preset_name,
        "style": preset,
    }


def force_style_string(style: dict | None = None) -> str:
    style = dict(style or {})
    preset_name = str(style.get("preset") or "plain")
    preset = dict(PRESETS.get(preset_name) or PRESETS["plain"])
    fs = int(style.get("fontsize") or preset["fontsize"])
    return (
        f"Fontsize={fs},Outline={preset.get('outline_w',1)},Shadow=0,"
        f"Alignment={preset.get('alignment',2)},MarginV={preset.get('margin_v',28)},"
        f"Bold={preset.get('bold',0)}"
    )


def burn_subtitles(
    ffmpeg: str,
    video_in: Path,
    srt: Path,
    video_out: Path,
    *,
    style: dict | None = None,
    ass_path: Path | None = None,
) -> dict:
    """Burn ASS (preferred) or SRT onto video. Falls back to copy if fail."""
    import subprocess

    video_out = Path(video_out)
    video_out.parent.mkdir(parents=True, exist_ok=True)
    use = Path(ass_path) if ass_path and Path(ass_path).is_file() else Path(srt)
    esc = str(use.resolve()).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    if use.suffix.lower() == ".ass":
        vf = f"ass='{esc}'"
    else:
        vf = f"subtitles='{esc}':force_style='{force_style_string(style)}'"
    cmd = [ffmpeg, "-y", "-i", str(video_in), "-vf", vf, "-c:a", "copy", str(video_out)]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=300)
        return {
            "ok": True,
            "provider": "ffmpeg_ass" if use.suffix.lower() == ".ass" else "ffmpeg_subtitles",
            "out": str(video_out),
            "track": str(use),
            "preset": (style or {}).get("preset") or "plain",
        }
    except Exception as exc:
        try:
            import shutil

            shutil.copy2(video_in, video_out)
        except Exception:
            pass
        return {"ok": False, "error": str(exc)[:300], "out": str(video_out), "fallback": "copy"}

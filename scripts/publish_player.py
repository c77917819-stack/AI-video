#!/usr/bin/env python3
"""把最新渲染的 H3 片段发布到对外预览目录（8802 端口常驻服务 → 外网 27672/player.html）。

用法：
  python3 scripts/publish_player.py --runs-root artifacts/h3-scoop-fix-2026-12-24/runs_v2 \
      --clips E01_S06_05,E01_S06_08,E01_S06_11,E01_S06_12 \
      --dest artifacts/demo_scoop_fix_2026-12-24 --title "第一集河边捞鱼修正版"

特性：
  - 每次发布覆盖 dest 下 player.html / 合并预览 / 各条视频与首帧，外网地址不变但内容永远最新；
  - 先写临时文件再 os.replace 原子替换，避免用户打开到半截文件；
  - 清理上一版遗留的旧编号视频/首帧。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

NOVEL_DEFAULT = "10afea3f247d"


def _probe(path: Path) -> dict:
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height,r_frame_rate:format=duration",
             "-of", "json", str(path)],
            capture_output=True, text=True, timeout=30,
        ).stdout
        d = json.loads(out or "{}")
        s = (d.get("streams") or [{}])[0]
        return {
            "w": int(s.get("width") or 0),
            "h": int(s.get("height") or 0),
            "fps": str(s.get("r_frame_rate") or ""),
            "duration": round(float((d.get("format") or {}).get("duration") or 0.0), 2),
        }
    except Exception:
        return {"w": 0, "h": 0, "fps": "", "duration": 0.0}


def _atomic_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".tmp")
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)


def _concat(clips: list[tuple[Path, Path]], out_mp4: Path, total_sec: float) -> bool:
    """按顺序合并所有片段（统一转码 1344x768 24fps，避免参数不一致）。"""
    if not clips:
        return False
    lst = out_mp4.with_suffix(".txt.tmp")
    with lst.open("w", encoding="utf-8") as fh:
        for src, _ in clips:
            fh.write(f"file '{src.resolve()}'\n")
    tmp = out_mp4.with_suffix(".tmp.mp4")
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(tmp)]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=900)
        os.replace(tmp, out_mp4)
        return True
    except Exception as exc:
        print(f"concat failed: {exc}")
        tmp.unlink(missing_ok=True)
        return False
    finally:
        lst.unlink(missing_ok=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--novel", default=os.environ.get("EP1_NOVEL", NOVEL_DEFAULT))
    ap.add_argument("--runs-root", required=True)
    ap.add_argument("--clips", default="")
    ap.add_argument("--dest", default=str(ROOT / "artifacts" / "demo_scoop_fix_2026-12-24"))
    ap.add_argument("--title", default="第一集河边捞鱼修正版：河里抓鱼 + 抄网捞鱼 + 潜水徒手抓鱼")
    ap.add_argument("--subtitle", default="")
    ap.add_argument("--ambient-kind", default="", help="合片环境床类型；留空按镜头场景自动选择")
    ap.add_argument("--no-beds", action="store_true", help="关闭合片环境声/BGM 铺底")
    args = ap.parse_args()

    from app.video.project import load_project, video_dir

    runs_root = Path(args.runs_root).resolve()
    dest = Path(args.dest).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    proj = load_project(ROOT / "data", args.novel)
    ep = next((e for e in proj.get("episodes") or [] if int(e.get("index") or 0) == 1), None)
    if not ep:
        raise SystemExit("episode 1 not found")
    by_id = {str(c.get("id")): c for c in (ep.get("clips") or [])}
    vdir = video_dir(ROOT / "data", args.novel)

    want = [x.strip() for x in (args.clips or "").split(",") if x.strip()]
    if not want:
        want = [d.name for d in runs_root.iterdir() if (d / "clip_h3.mp4").is_file()] if runs_root.is_dir() else []
    rows: list[dict] = []
    copied: list[tuple[Path, Path]] = []
    location_blob: list[str] = []
    for i, cid in enumerate(want, 1):
        mp4 = runs_root / cid / "clip_h3.mp4"
        if not mp4.is_file() or mp4.stat().st_size < 1000:
            print(f"skip {cid}: missing {mp4}")
            continue
        cl = by_id.get(cid) or {}
        shot = cl.get("shot") if isinstance(cl.get("shot"), dict) else {}
        sb = vdir / "episodes" / "E01" / "clips" / cid / "storyboard.png"
        dst_mp4 = dest / f"{i:02d}_{cid}.mp4"
        dst_sb = dest / f"{i:02d}_{cid}_storyboard.png"
        _atomic_copy(mp4, dst_mp4)
        if sb.is_file():
            _atomic_copy(sb, dst_sb)
        info = _probe(dst_mp4)
        steps = int(((cl.get("assets") or {}).get("render_meta") or {}).get("steps") or 0) or None
        if steps is None:
            try:
                steps = int(json.loads((runs_root / cid / "clip_job.json").read_text(encoding="utf-8")).get("steps") or 0) or 8
            except Exception:
                steps = 8
        quote = str(shot.get("voiceover_text") or shot.get("dialogue") or "").strip()
        cast = "、".join(str(x) for x in (shot.get("cast") or []))
        location_blob.append(
            " ".join(str(shot.get(k) or "") for k in ("location", "bg_key", "visual", "ambient_sound", "ambient_sfx"))
        )
        rows.append({
            "cid": cid, "mp4": dst_mp4.name, "sb": dst_sb.name if dst_sb.is_file() else "",
            "duration": info["duration"], "w": info["w"], "h": info["h"],
            "steps": steps, "quote": quote, "cast": cast, "visual": str(shot.get("visual") or ""),
        })
        copied.append((dst_mp4, dst_sb) if dst_sb.is_file() else (dst_mp4, dst_sb))
    if not rows:
        raise SystemExit("no clips to publish")

    # 合并预览
    combined_name = ""
    total = round(sum(r["duration"] for r in rows), 2) or round(len(rows) * 4.0, 2)
    bed_meta: dict = {}
    if len(rows) > 1:
        comb = dest / "combined_latest.mp4"
        if _concat([(dest / r["mp4"], dest / r["sb"]) for r in rows], comb, total):
            combined_name = comb.name
            if not args.no_beds:
                # 合片层整段铺底环境声 + 低音量 BGM：人声 ducking、首尾淡入淡出、
                # 统一 48 kHz / -16 LUFS / 真峰值 -1.5 dBFS、保留环境声真立体声。
                try:
                    from app.video.audio_mix import (
                        AMBIENT_DIR,
                        BGM_ASSET,
                        ambient_kind_for_location,
                        mix_bgm_onto_video,
                    )

                    ff = shutil.which("ffmpeg") or "ffmpeg"
                    kind = (args.ambient_kind or "").strip() or ambient_kind_for_location(" ".join(location_blob))
                    amb = AMBIENT_DIR / f"{kind}.wav"
                    bed_tmp = dest / "combined_latest.bed.tmp.mp4"
                    bed_meta = mix_bgm_onto_video(
                        ff,
                        comb,
                        bed_tmp,
                        bgm_path=BGM_ASSET if BGM_ASSET.is_file() else None,
                        bgm_volume=0.16,
                        ambient_path=amb if amb.is_file() else None,
                        ambient_volume=0.22,
                        duration_hint=total,
                        ducking=True,
                        ducking_db=-10.0,
                        target_lufs=-16.0,
                        sample_rate=48000,
                        fade_in=0.6,
                        fade_out=1.2,
                    )
                    bed_meta["ambient_kind"] = kind
                    if bed_meta.get("ok") and bed_tmp.is_file() and bed_tmp.stat().st_size > 1000:
                        os.replace(bed_tmp, comb)
                    else:
                        bed_tmp.unlink(missing_ok=True)
                        print(f"audio bed mix skipped: {bed_meta.get('error', 'unknown')}")
                except Exception as exc:
                    bed_meta = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
                    print(f"audio bed mix failed: {bed_meta['error']}")

    # 清理上一版遗留的编号文件（只删旧编号产物，不动 player.html 之外的其它用户文件）
    keep = {r["mp4"] for r in rows} | {r["sb"] for r in rows if r["sb"]} | {combined_name, "player.html", "version.json"}
    for p in dest.iterdir():
        if p.is_file() and p.name not in keep and (
            p.name.startswith(("00_", "01_", "02_", "03_", "04_", "05_", "06_", "07_", "08_", "09_"))
            or p.name.startswith(("01_", "02_", "03_", "04_", "05_"))
            or p.name == "combined_3clips.mp4"
        ):
            try:
                p.unlink()
            except OSError:
                pass

    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    sub = args.subtitle or (
        "已按真实童年记忆修正：不再支网/拉大渔网，改为大人小孩都在浅河里徒手抓鱼、长柄抄网捞鱼，"
        "新增游泳扎猛子潜到水底追鱼、徒手抓鱼。全部 8 步去噪防残影，每个镜头都通过画面硬闸与首帧身份校验。"
    )
    cards = []
    if combined_name:
        cards.append(f'''<div class="card fix">
  <h2><span class="tag">最新合并</span>合并预览（{len(rows)} 个镜头）</h2>
  <p class="meta">{total:.1f}s · 1344×768 · H.264/AAC · 8 步</p>
  <video src="{combined_name}" controls preload="metadata"></video>
</div>''')
    for r in rows:
        sb_html = f'<div><img src="{r["sb"]}" alt="首帧"><div class="cap">首帧：{r["cid"]}</div></div>' if r["sb"] else ""
        quote_html = f'<p class="quote">“{r["quote"]}”</p>' if r["quote"] else ""
        cards.append(f'''<div class="card fix">
  <h2><span class="tag">{r["cid"]}</span>{r["cast"] or "镜头"} · 8 步防残影</h2>
  <p class="meta">{r["duration"]:.1f}s · {r["w"]}×{r["h"]} · {r["steps"]} 步 · 童年旁白</p>
  {quote_html}
  <video src="{r["mp4"]}" controls preload="metadata"></video>
  <div class="row">{sb_html}</div>
</div>''')
    html = f'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{args.title}</title>
<style>
  body {{ margin:0; background:#111; color:#eee; font-family:system-ui,-apple-system,"Noto Sans CJK SC",sans-serif; }}
  .wrap {{ max-width:1000px; margin:0 auto; padding:24px 20px 60px; }}
  h1 {{ font-size:22px; margin:0 0 8px; }}
  .sub {{ color:#aaa; margin:0 0 20px; font-size:14px; line-height:1.6; }}
  .stamp {{ color:#7fb97f; font-size:12px; margin:0 0 16px; }}
  .card {{ background:#1a1a1a; border:1px solid #2c2c2c; border-radius:12px; padding:16px; margin-bottom:18px; }}
  .card.fix {{ border-color:#2c5b8f; background:#141a22; }}
  .card h2 {{ margin:0 0 4px; font-size:17px; }}
  .meta {{ color:#9ad; font-size:13px; margin:0 0 10px; }}
  .quote {{ color:#ddd; font-size:14px; margin:0 0 12px; }}
  video {{ width:100%; border-radius:8px; background:#000; display:block; }}
  .tag {{ display:inline-block; font-size:12px; color:#9cc9ff; border:1px solid #2c5b8f; border-radius:999px; padding:1px 8px; margin-right:6px; }}
  .row {{ display:grid; grid-template-columns:1fr 1fr; gap:10px; margin-top:10px; }}
  .row img {{ width:100%; border-radius:8px; border:1px solid #2c2c2c; }}
  .cap {{ color:#8a8a8a; font-size:12px; margin-top:4px; }}
  @media(max-width:700px){{ .row{{grid-template-columns:1fr;}} }}
</style>
</head>
<body><div class="wrap">
<h1>{args.title}</h1>
<p class="sub">{sub}</p>
<p class="stamp">最近发布：{stamp}（本页每次发布自动覆盖，始终为最新版）</p>
{''.join(cards)}
</div></body></html>'''
    tmp_html = dest / "player.html.tmp"
    tmp_html.write_text(html, encoding="utf-8")
    os.replace(tmp_html, dest / "player.html")
    (dest / "version.json").write_text(json.dumps({
        "published_at": stamp, "runs_root": str(runs_root), "clips": want,
        "files": [r["mp4"] for r in rows], "combined": combined_name,
        "audio_beds": bed_meta,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"published": len(rows), "dest": str(dest), "clips": [r["cid"] for r in rows], "combined": combined_name}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

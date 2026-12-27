#!/usr/bin/env python3
"""统一交付预览页发布器：把视频/音频产物登记到对外预览目录并生成 api_player.html。

外网地址：http://223.109.239.11:32978/api_player.html
电信线路：http://180.127.11.169:32978/api_player.html
（内网 8802 映射到外网 32978；实例重启后公网 IP 和端口会变）
本地目录（8801-8805 五个 http.server 共同指向）：artifacts/demo_scoop_fix_2026-12-24/
清单：deliverables.json（按 section 分组，可反复追加/覆盖，页面每次原子重建）

用法示例：
  # 追加/覆盖一个「声音修正」分区（视频/音频都可）
  python3 scripts/publish_deliverables.py --section voicefix \
      --section-title "声音修正试听" \
      --section-desc "200 人审查提出的两条声音问题..." \
      --audio artifacts/voice_fix_2026-12-26/E01_S01_02.wav --item-label "E01_S01_02 · 童年陈默" --item-note "台词：奶奶，我起来上学了，您再睡会儿！ · f0 279.6Hz · 硬质检通过" \
      --audio artifacts/voice_fix_2026-12-26/E01_S01_08.wav --item-label "E01_S01_08 · 奶奶" --item-note "台词：大清早你爬墙干啥去？ · f0 174.1Hz · 硬质检通过"

  # 一步登记整集合片（带可选字幕/备注）
  python3 scripts/publish_deliverables.py --section ep1_full \
      --section-title "第一集全片" --section-desc "168 镜 · 10分48秒" \
      --video artifacts/xxx/ep1_final.mp4 --item-label "第一集完整成片" --item-note "10分48秒 · 1344×768 · 带配音/环境声/BGM"

  # 只重渲染页面（不增删）
  python3 scripts/publish_deliverables.py --render-only
"""
from __future__ import annotations

import argparse
import html as _html
import json
import os
import re
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# 全站统一用北京时间（UTC+8）出时间戳，避免服务器/浏览器/跨天时区不一致
_TZ_CN = timezone(timedelta(hours=8))


def now_str() -> str:
    return datetime.now(_TZ_CN).strftime("%Y-%m-%d %H:%M:%S")


# 淘汰原因标签（回溯用）：显式 reasons 优先；旧条目按 label/note 关键字自动归类
REASON_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("旧稿/旧片淘汰", ("旧版剧本", "旧稿", "旧剧本", "旧片", "旧成片", "旧首帧", "旧对比", "旧版", "旧稿淘汰")),
    ("双脸/多脸", ("双脸", "多脸", "多出", "多了一个人", "多余人", "重影", "叠脸", "套娃", "人数不对")),
    ("脸崩/身份不符", ("脸崩", "脸不行", "脸不像", "不像", "脸偏", "脸未对齐", "脸未", "身份", "换脸", "脸")),
    ("口型不符", ("口型", "唇形", "嘴型", "张嘴", "说话")),
    ("构图/景别", ("构图", "景别", "特写", "脸偏大", "偏大", "太小", "站位", "入画")),
    ("年代/服装穿帮", ("年代", "现代", "服装", "衣服", "凉鞋", "穿帮", "电钻", "三脚架", "校服", "背带裤", "补丁", "旧T")),
    ("动作/内容不符", ("动作", "姿势", "没有", "未", "不对", "不符", "坐着", "站着", "抱瓜", "摘瓜", "斗鸡", "捞鱼", "抓鱼", "跳")),
    ("质量差", ("质量差", "质量", "模糊")),
    ("声音问题", ("声音", "音频", "配音", "口音", "音量")),
    ("人工淘汰", ("已从", "拿下", "未采用", "淘汰", "人工")),
]
DEFAULT_DEST = ROOT / "artifacts" / "demo_scoop_fix_2026-12-24"
MANIFEST_NAME = "deliverables.json"
PAGE_NAME = "api_player.html"
ARCHIVE_PAGE_NAME = "api_player_archive.html"
# 旧对比/旧试听默认进淘汰页；新分区只要不标 archive 就留在首页
ARCHIVE_SECTION_KEYS = {
    "voicefix",
    "api",
    "ep1_prod_voice",
    "aliyun_voice",
    "aliyun_voice_nat",
    "s0102_bird",
    "protagonist_nat",
    "bright_child_voice",
    "open_child_voice",
    "eliminated_media",
    "sb_qc_fail",
}

AUDIO_EXT = {".wav", ".mp3", ".m4a", ".ogg", ".aac", ".flac"}
VIDEO_EXT = {".mp4", ".webm", ".mov", ".m4v"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


def _atomic_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".tmp")
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)


def _media_type(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in VIDEO_EXT:
        return "video"
    if ext in AUDIO_EXT:
        return "audio"
    if ext in IMAGE_EXT:
        return "image"
    return "file"


def _load_manifest(dest: Path) -> dict:
    p = dest / MANIFEST_NAME
    if p.is_file():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict) and isinstance(d.get("sections"), list):
                return d
        except Exception:
            pass
    return {"version": 1, "sections": []}


def _save_manifest(dest: Path, manifest: dict) -> None:
    p = dest / MANIFEST_NAME
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def _publish_file(src: Path, dest: Path, prefix: str) -> str:
    """复制到 dest，返回页面内相对文件名。同源同名重复发布直接覆盖，不外泄临时名。"""
    src = src.resolve()
    if not src.is_file():
        raise SystemExit(f"file not found: {src}")
    name = f"{prefix}{src.name}" if prefix else src.name
    dst = dest / name
    if src != dst:
        _atomic_copy(src, dst)
    return name


def _merge_item(sec: dict, item: dict, kind: str) -> None:
    """同一 label 的条目覆盖更新，不同 label 追加。"""
    items = sec.setdefault(kind, [])
    for i, old in enumerate(items):
        if str(old.get("label") or "") == str(item.get("label") or ""):
            items[i] = item
            return
    items.append(item)


def _sec_ensure(manifest: dict, key: str, title: str = "", desc: str = "") -> dict:
    for s in manifest["sections"]:
        if s.get("key") == key:
            if title:
                s["title"] = title
            if desc:
                s["desc"] = desc
            return s
    s = {"key": key, "title": title or key, "desc": desc, "videos": [], "audios": [], "images": []}
    manifest["sections"].append(s)
    return s


def _item_reasons(it: dict) -> list[str]:
    """返回条目的淘汰原因标签列表（显式 reasons 优先，其次按文案关键字归类）。"""
    rs = it.get("reasons")
    if isinstance(rs, list) and rs:
        return [str(x).strip() for x in rs if str(x).strip()]
    if isinstance(rs, str) and rs.strip():
        return [x.strip() for x in re.split(r"[,，、/|]", rs) if x.strip()]
    if it.get("reason"):
        return [str(it["reason"]).strip()]
    text = f"{it.get('label') or ''} {it.get('note') or ''}"
    out: list[str] = []
    for name, kws in REASON_RULES:
        if any(k in text for k in kws):
            out.append(name)
    return out[:3] or ["未注明原因"]


def _reasons_html(it: dict) -> str:
    rs = _item_reasons(it)
    if not rs:
        return ""
    chips = "".join(f'<span class="why">{r}</span>' for r in rs)
    return f'<p class="reasons"><span class="rk">淘汰原因</span>{chips}</p>'


def _video_card(it: dict, show_reasons: bool = False) -> str:
    poster = it.get("poster") or ""
    note = it.get("note") or ""
    label = it.get("label") or ""
    tag = it.get("tag") or "视频"
    poster_html = (
        f'<div class="row"><div><img src="{poster}" alt="首帧"><div class="cap">首帧</div></div></div>'
        if poster
        else ""
    )
    reason_html = _reasons_html(it) if show_reasons else ""
    return f'''<div class="card">
  <h2><span class="tag">{tag}</span>{label}</h2>
  {reason_html}
  {f'<p class="meta">{note}</p>' if note else ''}
  <video src="{it['file']}" controls preload="metadata"{f' poster="{poster}"' if poster else ''}></video>
  {poster_html}
</div>'''


def _audio_card(it: dict, show_reasons: bool = False) -> str:
    note = it.get("note") or ""
    label = it.get("label") or ""
    tag = it.get("tag") or "音频"
    reason_html = _reasons_html(it) if show_reasons else ""
    return f'''<div class="card">
  <h2><span class="tag">{tag}</span>{label}</h2>
  {reason_html}
  {f'<p class="meta">{note}</p>' if note else ''}
  <audio src="{it['file']}" controls preload="metadata" style="width:100%"></audio>
</div>'''


def _load_h3_status(dest: Path) -> dict:
    p = dest / "h3_status.json"
    if p.is_file():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except Exception:
            pass
    return {}


def _pct(done: int, total: int) -> int:
    return int(round(100.0 * done / total)) if total else 0


def _normalize_stages(st: dict) -> list[dict]:
    """分阶段进度：首帧完成 / 编码完成 / 去噪完成 / 解码出片 / 审片通过。"""
    raw = st.get("stages")
    out: list[dict] = []
    if isinstance(raw, list) and raw:
        for s in raw:
            if not isinstance(s, dict):
                continue
            done = int(s.get("done") or 0)
            total = int(s.get("total") or 0)
            out.append(
                {
                    "key": str(s.get("key") or ""),
                    "label": str(s.get("label") or s.get("key") or ""),
                    "done": done,
                    "total": total,
                    "pct": int(s.get("pct")) if s.get("pct") is not None else _pct(done, total),
                }
            )
        if out:
            return out
    total = int(st.get("total") or 0)
    spec = int(st.get("spec_total") or total)
    ready = int(st.get("videos_ready") or 0)
    den = int(st.get("denoised") or 0)
    dec = int(st.get("decoded") or 0)
    return [
        {"key": "first_frame", "label": "首帧完成", "done": total, "total": total, "pct": _pct(total, total)},
        {"key": "encode", "label": "编码完成（本批）", "done": spec, "total": spec, "pct": _pct(spec, spec)},
        {"key": "denoise", "label": "去噪完成（本批）", "done": den, "total": spec, "pct": _pct(den, spec)},
        {"key": "decode", "label": "解码出片（本批）", "done": dec, "total": spec, "pct": _pct(dec, spec)},
        {"key": "review", "label": "审片通过（全片）", "done": ready, "total": total, "pct": _pct(ready, total)},
    ]


def _gpu_text(g: dict) -> str:
    if not isinstance(g, dict) or not g.get("name"):
        return "—"
    try:
        used = float(g.get("used_mb") or 0) / 1024.0
        total_mb = float(g.get("total_mb") or 0) / 1024.0
        free = float(g.get("free_mb") or 0) / 1024.0
        short = str(g.get("name")).replace("NVIDIA ", "").replace("SXM4-", " ")
        return f"{short} · {used:.1f}/{total_mb:.1f}GB（余 {free:.1f}G）"
    except Exception:
        return str(g.get("name"))


def _avg_text(sec) -> str:
    try:
        s = float(sec or 0)
    except Exception:
        s = 0.0
    if s <= 0:
        return "—"
    if s < 90:
        return f"{s:.0f} 秒"
    return f"{s / 60.0:.1f} 分钟"


def _status_panel_html(st: dict) -> str:
    """页面顶部「第一集生产进度」面板；由 h3_status.json 提供初始值，JS 每 15 秒轮询刷新。"""
    if not st:
        return ""
    ready = int(st.get("videos_ready") or 0)
    total = int(st.get("total") or 0)
    pct = int(st.get("percent") or 0)
    cur = st.get("current") or "—"
    cur_n = st.get("current_n") or ""
    eta = st.get("eta_hours") or 0
    active = bool(st.get("active"))
    mode = "H3 本地 8 步渲染中" if active else ("已完成" if st.get("stage") == "done" else "已暂停")
    msg = st.get("message") or ""
    upd = st.get("updated_at") or ""
    cur_txt = f"{cur} {cur_n}".strip() or "—"
    stages = _normalize_stages(st)
    stage_blocks = "".join(
        f'<div class="stage"><div class="stage-top"><span class="sk">{s["label"]}</span>'
        f'<b id="ps-st-{s["key"]}">{s["done"]} / {s["total"]}</b></div>'
        f'<div class="sbar"><i id="ps-sf-{s["key"]}" style="width:{max(0, min(100, s["pct"]))}%"></i></div>'
        f'<span class="sp" id="ps-sp-{s["key"]}">{s["pct"]}%</span></div>'
        for s in stages
    )
    den_stage = next((s for s in stages if s["key"] == "denoise"), None)
    den_txt = f'{den_stage["done"]} / {den_stage["total"]}' if den_stage else f'{int(st.get("denoised") or 0)} / {int(st.get("spec_total") or 0)}'
    pending = st.get("pending_decode")
    if pending is None:
        pending = st.get("denoised_pending_decode")
    pending_txt = str(int(pending or 0))
    failed_n = int(st.get("decode_failed") or 0)
    failed_txt = str(failed_n)
    gpu_txt = _gpu_text(st.get("gpu") or {})
    steps_txt = f'{int(st.get("h3_steps") or st.get("steps") or 8)} 步'
    avg_txt = _avg_text(st.get("avg_clip_sec"))
    scope_txt = st.get("scope_text") or f"全片 {total} 镜 = 本批 H3 {int(st.get('batch_total') or st.get('spec_total') or 0)} 镜 + 已出成片 {int(st.get('rendered_already') or 0)} 镜"
    return f'''<div class="prod" id="prod-status">
  <div class="prod-top"><strong>第一集生产进度</strong><span class="ov" id="ps-overall">综合完成 {pct}%</span><span class="pill" id="ps-mode">{mode}</span></div>
  <div class="stages" id="ps-stages">{stage_blocks}</div>
  <div class="bar"><div class="bar-fill" id="ps-fill" style="width:{pct}%"></div></div>
  <div class="grid4">
    <div><span class="k">全片已出成片（可播放）</span><b id="ps-ready">{ready} / {total}</b></div>
    <div><span class="k">去噪完成（本批）</span><b id="ps-den">{den_txt}</b></div>
    <div><span class="k">待解码</span><b id="ps-pending">{pending_txt}</b></div>
    <div><span class="k">解码失败</span><b id="ps-fail">{failed_txt}</b></div>
    <div><span class="k">当前镜头</span><b id="ps-cur">{cur_txt}</b></div>
    <div><span class="k">单镜平均耗时</span><b id="ps-avg">{avg_txt}</b></div>
    <div><span class="k">H3 步数</span><b id="ps-steps">{steps_txt}</b></div>
    <div><span class="k">真实 ETA</span><b id="ps-eta">{'约 ' + str(eta) + ' 小时' if active and eta else '—'}</b></div>
    <div style="grid-column:1/-1"><span class="k">GPU 型号 / 显存</span><b id="ps-gpu">{gpu_txt}</b></div>
  </div>
  <p class="sub" id="ps-scope">口径：{scope_txt}</p>
  <p class="sub" id="ps-msg">{msg}</p>
  <p class="stamp" id="ps-time">状态更新：{upd} · 每 15 秒自动刷新</p>
</div>'''


def _notice_html(manifest: dict) -> str:
    """首页「未完成清单（备注）」：人工标注还没做完的需求条目，稳定展示、不被自动重建冲掉。"""
    nt = manifest.get("unfinished_notice") or {}
    if not isinstance(nt, dict):
        return ""
    items = nt.get("items") or []
    if not items:
        return ""
    st_cls = {"进行中": "progress", "排队中": "", "未完成": "", "待确认": "", "硬伤": "warn", "暂不管": "skip", "已记录": "skip"}
    rows: list[str] = []
    for it in items:
        if isinstance(it, dict):
            status = str(it.get("status") or "").strip()
            text = str(it.get("text") or "").strip()
        else:
            status, text = "", str(it).strip()
        badge = f'<span class="st {st_cls.get(status, "")}">{_html.escape(status)}</span>' if status else ""
        rows.append(f"<li>{badge}{_html.escape(text)}</li>")
    title = _html.escape(str(nt.get("title") or "未完成清单（备注）"))
    upd = _html.escape(str(nt.get("updated_at") or ""))
    foot = f'<p class="fu">备注更新：{upd}</p>' if upd else ""
    return (
        f'<div class="unfinished" id="unfinished-notice"><h3>{title}</h3>'
        f'<ul>{"".join(rows)}</ul>{foot}</div>'
    )


def _section_is_archive(sec: dict) -> bool:
    if "archive" in sec:
        return bool(sec.get("archive"))
    return str(sec.get("key") or "") in ARCHIVE_SECTION_KEYS


def clip_sort_key(label: str) -> tuple:
    """成片按剧情顺序（E01_S04_06 这类编号自然序）排，不按出片/解码先后。"""
    m = re.match(r"^(E\d+)_S(\d+)_(\d+)", str(label or ""))
    if m:
        return (0, int(m.group(1)[1:]), int(m.group(2)), int(m.group(3)), str(label))
    return (1, 0, 0, 0, str(label))


def _section_cards(sec: dict) -> list[str]:
    cards: list[str] = []
    archive = _section_is_archive(sec)
    videos = list(sec.get("videos") or [])
    if str(sec.get("sort") or "") == "clip" or (videos and all(re.match(r"^E\d+_S\d+_\d+", str(it.get("label") or "")) for it in videos)):
        videos.sort(key=lambda it: clip_sort_key(str(it.get("label") or "")))
    for it in videos:
        cards.append(_video_card(it, show_reasons=archive))
    for it in sec.get("audios") or []:
        cards.append(_audio_card(it, show_reasons=archive))
    for it in sec.get("images") or []:
        reason_html = _reasons_html(it) if archive else ""
        cards.append(
            f'<div class="card"><h2><span class="tag">图片</span>{it.get("label") or ""}</h2>'
            f'{reason_html}'
            f'<img src="{it["file"]}" style="width:100%;border-radius:8px" alt=""></div>'
        )
    return cards


def _collect_sections(manifest: dict, archive: bool) -> tuple[list[str], list[str]]:
    blocks: list[str] = []
    nav: list[str] = []
    # 最新发布的分区排在最前，避免用户打开页面后以为没更新；
    # 首页「第一集成片」固定置顶（主产物），其余按最新发布倒序。
    secs = [s for s in reversed(manifest["sections"]) if _section_is_archive(s) == archive]
    if not archive:
        secs.sort(key=lambda s: 0 if str(s.get("key") or "") == "ep1_videos" else 1)
    for sec in secs:
        cards = _section_cards(sec)
        if not cards:
            continue
        anchor = f"sec-{sec.get('key') or ''}"
        nav.append(f'<a href="#{anchor}">{sec.get("title") or sec.get("key")}</a>')
        desc = sec.get("desc") or ""
        blocks.append(
            f'<div class="section" id="{anchor}"><h2 class="sec-title">{sec.get("title") or sec.get("key")}</h2>'
            + (f'<p class="sub">{desc}</p>' if desc else "")
            + "".join(cards)
            + "</div>"
        )
    return nav, blocks


_PAGE_CSS = """
 body { margin:0; background:#111; color:#eee; font-family:system-ui,-apple-system,"Noto Sans CJK SC",sans-serif; }
 .wrap { max-width:1000px; margin:0 auto; padding:24px 20px 60px; }
 h1 { font-size:22px; margin:0 0 8px; }
 .sec-title { font-size:18px; margin:26px 0 6px; padding-top:16px; border-top:1px solid #2c2c2c; color:#cfe4ff; }
 .section:first-of-type .sec-title { border-top:none; margin-top:8px; }
 .sub { color:#aaa; margin:0 0 12px; font-size:14px; line-height:1.6; }
 .stamp { color:#7fb97f; font-size:12px; margin:0 0 12px; }
 .nav { font-size:13px; margin:0 0 14px; line-height:1.8; }
 .nav a { color:#9cc9ff; text-decoration:none; }
 .card { background:#141a22; border:1px solid #2c5b8f; border-radius:12px; padding:16px; margin-bottom:18px; }
 .card h2 { margin:0 0 4px; font-size:17px; }
 .meta { color:#9ad; font-size:13px; margin:0 0 10px; }
 video { width:100%; border-radius:8px; background:#000; display:block; }
 audio { display:block; }
 .tag { display:inline-block; font-size:12px; color:#9cc9ff; border:1px solid #2c5b8f; border-radius:999px; padding:1px 8px; margin-right:6px; }
 .row { display:grid; grid-template-columns:1fr 1fr; gap:10px; margin-top:10px; }
 .row img { width:100%; border-radius:8px; border:1px solid #2c2c2c; }
 .cap { color:#8a8a8a; font-size:12px; margin-top:4px; }
 .prod { background:#10202c; border:1px solid #2c5b8f; border-radius:12px; padding:14px 16px; margin:0 0 16px; }
 .prod-top { display:flex; align-items:center; justify-content:space-between; gap:8px; margin-bottom:10px; }
 .prod-top strong { font-size:16px; color:#e8f1ff; }
 .prod-top .ov { margin-left:auto; font-size:14px; font-weight:700; color:#cfe4ff; }
 .pill { font-size:12px; color:#0b1620; background:#6fd08c; border-radius:999px; padding:2px 10px; font-weight:600; }
 .stages { display:grid; grid-template-columns:repeat(5,1fr); gap:8px; margin:0 0 12px; }
 .stage { background:#0c1822; border:1px solid #24445f; border-radius:8px; padding:7px 9px; }
 .stage-top { display:flex; align-items:baseline; justify-content:space-between; gap:6px; font-size:12px; color:#8fb0cc; }
 .stage-top b { color:#e8f1ff; font-size:12px; font-weight:700; }
 .sbar { height:4px; background:#16304a; border-radius:999px; overflow:hidden; margin-top:5px; }
 .sbar i { display:block; height:100%; background:#3d9be9; border-radius:999px; transition:width .4s; }
 .sp { display:block; font-size:11px; color:#6fd08c; margin-top:3px; }
 .bar { height:8px; background:#1c2b3a; border-radius:999px; overflow:hidden; margin-bottom:12px; }
 .bar-fill { height:100%; background:linear-gradient(90deg,#3d9be9,#6fd08c); border-radius:999px; transition:width .4s; }
 .reasons { margin:4px 0 8px; font-size:12px; color:#ddd; line-height:1.8; }
 .reasons .rk { color:#f0a35e; margin-right:6px; }
 .why { display:inline-block; font-size:12px; color:#ffd9b0; background:#3a2415; border:1px solid #8a5a2b; border-radius:999px; padding:1px 8px; margin:0 6px 4px 0; }
 .unfinished { background:#221b12; border:1px solid #8a5a2b; border-radius:12px; padding:12px 16px; margin:0 0 16px; }
 .unfinished h3 { margin:0 0 6px; font-size:15px; color:#ffd9b0; }
 .unfinished ul { margin:6px 0 0; padding-left:18px; font-size:13px; line-height:1.9; color:#e8dcc8; }
 .unfinished .st { display:inline-block; font-size:11px; color:#0b1620; background:#f0a35e; border-radius:999px; padding:0 7px; margin-right:6px; font-weight:700; }
 .unfinished .st.progress { background:#6fd08c; }
 .unfinished .st.skip { background:#9aa7b5; }
 .unfinished .st.warn { background:#ef6b6b; color:#fff; }
 .unfinished .fu { color:#9a8f7f; font-size:12px; margin:6px 0 0; }
 .grid4 { display:grid; grid-template-columns:repeat(4,1fr); gap:10px; margin-bottom:8px; }
 .grid4 .k { display:block; font-size:12px; color:#8fb0cc; margin-bottom:2px; }
 .grid4 b { font-size:15px; color:#e8f1ff; }
 .actions { display:flex; flex-wrap:wrap; gap:10px; margin:0 0 16px; }
 .btn { display:inline-block; background:#1d3b5c; color:#e8f1ff; border:1px solid #3d7eb8; border-radius:10px; padding:10px 16px; text-decoration:none; font-size:15px; font-weight:600; }
 .btn:hover { background:#254a73; }
 .btn-back { background:#243024; border-color:#4d8a58; }
 @media(max-width:700px){ .stages{grid-template-columns:repeat(2,1fr);} .grid4{grid-template-columns:repeat(2,1fr);} .row{grid-template-columns:1fr;} }
"""

_STATUS_JS = """
(function(){
  const $ = (id) => document.getElementById(id);
  const setT = (id, v) => { const e = $(id); if (e) e.textContent = v; };
  async function pull(){
    try {
      const r = await fetch('h3_status.json?t=' + Date.now(), { cache: 'no-store' });
      if (!r.ok) return;
      const d = await r.json();
      if ($('ps-fill')) $('ps-fill').style.width = Math.max(0, Math.min(100, Number(d.percent||0))) + '%';
      setT('ps-overall', '综合完成 ' + (d.percent||0) + '%');
      setT('ps-ready', (d.videos_ready||0) + ' / ' + (d.total||0));
      const stages = Array.isArray(d.stages) ? d.stages : [];
      stages.forEach(s => {
        const pct = (s.pct != null) ? Number(s.pct) : ((s.total ? Math.round(100 * Number(s.done||0) / Number(s.total)) : 0));
        setT('ps-st-' + s.key, (s.done||0) + ' / ' + (s.total||0));
        const f = $('ps-sf-' + s.key); if (f) f.style.width = Math.max(0, Math.min(100, pct)) + '%';
        setT('ps-sp-' + s.key, pct + '%');
      });
      const den = stages.find(s => s.key === 'denoise');
      if (den) setT('ps-den', (den.done||0) + ' / ' + (den.total||0));
      else setT('ps-den', (d.denoised||0) + ' / ' + (d.spec_total||0));
      setT('ps-cur', ((d.current||'—') + ' ' + (d.current_n||'')).trim());
      setT('ps-eta', d.active && d.eta_hours ? ('约 ' + d.eta_hours + ' 小时') : '—');
      setT('ps-mode', d.active ? 'H3 本地 ' + (d.h3_steps||8) + ' 步渲染中' : (d.stage === 'done' ? '已完成' : '已暂停'));
      const pd = (d.pending_decode != null) ? d.pending_decode : d.denoised_pending_decode;
      setT('ps-pending', String(pd != null ? pd : '—'));
      const failN = Number(d.decode_failed || 0);
      setT('ps-fail', String(failN));
      const failEl = $('ps-fail');
      if (failEl) failEl.title = (d.decode_failed_ids || []).join(', ');
      const g = d.gpu || {};
      if (g && g.name) {
        const gb = v => (Number(v || 0) / 1024).toFixed(1);
        const short = String(g.name).replace('NVIDIA ', '').replace('SXM4-', ' ');
        setT('ps-gpu', short + ' · ' + gb(g.used_mb) + '/' + gb(g.total_mb) + 'GB（余 ' + gb(g.free_mb) + 'G）');
      } else setT('ps-gpu', '—');
      setT('ps-steps', String(d.h3_steps || 8) + ' 步');
      const av = Number(d.avg_clip_sec || 0);
      setT('ps-avg', av > 0 ? (av < 90 ? (Math.round(av) + ' 秒') : ((av/60).toFixed(1) + ' 分钟')) : '—');
      setT('ps-scope', '口径：' + (d.scope_text || ('全片 ' + (d.total||0) + ' 镜')));
      setT('ps-msg', d.message || '');
      const ts = d.updated_at || '';
      setT('ps-time', '状态更新：' + ts + ' · 每 15 秒自动刷新');
      setT('page-stamp', '更新时间：' + ts + ' · 每 15 秒自动同步刷新');
    } catch(e) {}
  }
  pull();
  setInterval(pull, 15000);
})();
"""


def _write_html(dest: Path, name: str, html: str) -> None:
    tmp = dest / (name + ".tmp")
    tmp.write_text(html, encoding="utf-8")
    os.replace(tmp, dest / name)


def _render_page(dest: Path, manifest: dict) -> None:
    stamp = manifest.get("updated_at") or now_str()
    main_nav, main_blocks = _collect_sections(manifest, archive=False)
    archive_nav, archive_blocks = _collect_sections(manifest, archive=True)
    status_html = _status_panel_html(_load_h3_status(dest))
    main_nav_html = (
        '<p class="nav">分区：' + " · ".join(main_nav) + ' · <a href="player.html">返回本地版播放页</a></p>'
        if main_nav
        else '<p class="nav"><a href="player.html">返回本地版播放页</a></p>'
    )
    archive_nav_html = (
        '<p class="nav">分区：' + " · ".join(archive_nav) + "</p>"
        if archive_nav
        else ""
    )
    main_html = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Cache-Control" content="no-store, no-cache, must-revalidate">
<meta http-equiv="Pragma" content="no-cache">
<title>AI 视频交付预览（可看 · 可听）</title>
<style>{_PAGE_CSS}</style></head><body><div class="wrap">
<h1>AI 视频交付预览（可看 · 可听）</h1>
<p class="sub">首页只放现在用的和刚生成的视频、图片。淘汰的内容点下面按钮进去看。</p>
<p class="stamp" id="page-stamp">更新时间：{stamp} · 每 15 秒自动同步刷新</p>
{status_html}
{_notice_html(manifest)}
<div class="actions"><a class="btn" href="{ARCHIVE_PAGE_NAME}">淘汰的视频和图片</a></div>
{main_nav_html}
{''.join(main_blocks)}
</div>
<script>
{_STATUS_JS}
</script></body></html>"""
    archive_html = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Cache-Control" content="no-store, no-cache, must-revalidate">
<meta http-equiv="Pragma" content="no-cache">
<title>淘汰的视频和图片</title>
<style>{_PAGE_CSS}</style></head><body><div class="wrap">
<h1>淘汰的视频和图片</h1>
<p class="sub">这里是已经不用的旧片、旧首帧和旧对比。首页只保留现在用的和刚生成的。</p>
<p class="stamp">更新时间：{stamp} · 本页每次发布自动重建</p>
<div class="actions"><a class="btn btn-back" href="{PAGE_NAME}">返回现在用的和生成的</a></div>
{archive_nav_html}
{''.join(archive_blocks) if archive_blocks else '<p class="sub">当前没有淘汰内容。</p>'}
</div>
</body></html>"""
    _write_html(dest, PAGE_NAME, main_html)
    _write_html(dest, ARCHIVE_PAGE_NAME, archive_html)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dest", default=str(DEFAULT_DEST))
    ap.add_argument("--section", default="", help="分区 key，如 voicefix / api / ep1_full")
    ap.add_argument("--section-title", default="")
    ap.add_argument("--section-desc", default="")
    ap.add_argument("--reset-section", action="store_true", help="先清空该分区再添加")
    ap.add_argument("--video", action="append", default=[], help="视频文件路径，可多次")
    ap.add_argument("--audio", action="append", default=[], help="音频文件路径，可多次")
    ap.add_argument("--poster", default="", help="首帧图路径（配合单个 --video 使用）")
    ap.add_argument("--item-label", default="", help="条目标题；多次传入按顺序对应多个条目")
    ap.add_argument("--item-note", default="", help="条目不补说明；多次传入按顺序对应多个条目")
    ap.add_argument("--item-tag", default="", help="条目小标签；多次传入按顺序对应多个条目")
    ap.add_argument("--item-reason", default="", help="淘汰原因标签（逗号/顿号分隔）；多次传入用 || 对应多个条目")
    ap.add_argument("--prefix", default="", help="复制到目标目录时的文件名前缀，如 ep1_")
    ap.add_argument("--render-only", action="store_true")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()

    dest = Path(args.dest).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    manifest = _load_manifest(dest)

    if args.list:
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
        return 0

    if not args.render_only:
        if not args.section:
            raise SystemExit("需要 --section 或 --render-only")
        sec = _sec_ensure(manifest, args.section, args.section_title, args.section_desc)
        if args.reset_section:
            sec["videos"], sec["audios"], sec["images"] = [], [], []
        sources = [( _media_type(Path(p)), Path(p)) for p in (args.video + args.audio)]
        labels = args.item_label.split("||") if args.item_label else []
        notes = args.item_note.split("||") if args.item_note else []
        tags = args.item_tag.split("||") if args.item_tag else []
        reasons_arg = args.item_reason.split("||") if args.item_reason else []
        for i, (kind, src) in enumerate(sources):
            label = labels[i] if i < len(labels) else src.stem
            note = notes[i] if i < len(notes) else ""
            tag = tags[i] if i < len(tags) else ("视频" if kind == "video" else "音频")
            file_name = _publish_file(src, dest, args.prefix)
            item = {"label": label, "note": note, "tag": tag, "file": file_name, "source": str(src)}
            if i < len(reasons_arg) and reasons_arg[i].strip():
                item["reasons"] = [x.strip() for x in re.split(r"[,，、/|]", reasons_arg[i]) if x.strip()]
            if kind == "video":
                if args.poster and len(sources) == 1:
                    item["poster"] = _publish_file(Path(args.poster), dest, args.prefix)
                _merge_item(sec, item, "videos")
            elif kind == "audio":
                _merge_item(sec, item, "audios")
            else:
                _merge_item(sec, item, "images")
        manifest["updated_at"] = now_str()
        _save_manifest(dest, manifest)

    _render_page(dest, manifest)
    print(json.dumps({"dest": str(dest), "url_path": PAGE_NAME, "sections": [s.get("key") for s in manifest["sections"]]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

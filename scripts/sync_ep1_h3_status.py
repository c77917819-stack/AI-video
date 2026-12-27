#!/usr/bin/env python3
"""把第一集本地 H3 常驻批处理（encode → denoise → decode）的实时进度同步到项目/小说状态。

产出：
  - project.json["h3_batch"]：给前端任务条/右侧队列直接用（不改动 app 队列）
  - novel.json["run"]：清掉过期报错，写入当前 H3 批量进度消息（不伪造 running 以免误触发续跑）

用法：
  python scripts/sync_ep1_h3_status.py           # 同步一次
  python scripts/sync_ep1_h3_status.py --watch   # 常驻，每 20 秒同步一次，批处理结束后再同步一次退出
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

NOVEL = os.environ.get("EP1_NOVEL", "10afea3f247d")
OUTROOT = ROOT / "artifacts" / "h3-E01-resident"
PREVIEW_DEST = ROOT / "artifacts" / "demo_scoop_fix_2026-12-24"
VIDEOS_SECTION = "ep1_videos"
SPEC = OUTROOT / "spec.json"
RUNS = OUTROOT / "runs"
WORK = OUTROOT / "_persistent_work"
DRIVER_LOG = OUTROOT / "driver_ep1.log"


def _read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _atomic_write(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".sync.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _now_str() -> str:
    """统一北京时间，避免跨天/时区造成顶部与底部时间戳不一致。"""
    from datetime import datetime, timedelta, timezone

    return datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")


def _h3_alive_mode() -> str:
    """是否有 H3 进程在跑：优先 driver(无 --phase)，否则独立 phase decode 子进程。

    排除 grep 自身；手动解码脚本（decode_pending_clips.py 拉起 --phase decode）也算 active decode。
    """
    mode = ""
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            cmd = (p / "cmdline").read_bytes().decode("utf-8", "ignore")
        except Exception:
            continue
        if "h3_resident_batch.py" not in cmd:
            continue
        if "--phase" not in cmd:
            return "driver"
        if "--phase\x00decode" in cmd or "--phase decode" in cmd:
            mode = "phase_decode"
    return mode


def _h3_alive() -> bool:
    return bool(_h3_alive_mode())


def _parse_json_lines(path: Path) -> list[dict]:
    out: list[dict] = []
    if not path.is_file():
        return out
    try:
        text = path.read_text(encoding="utf-8", errors="ignore").replace("\r", "\n")
    except Exception:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


def _base_stage(label: str) -> str:
    """driver 分块交错阶段的标签形如 denoise@chunk03 / decode@chunk03，归一到阶段名。"""
    return str(label or "").split("@", 1)[0]


def _driver_stage() -> tuple[str, bool]:
    """从 driver_ep1.log 解析当前阶段：返回 (stage, wrapper_done)。"""
    stage = "encode"
    done = False
    for line in _parse_json_lines(DRIVER_LOG):
        ph = str(line.get("phase") or "")
        if ph == "persistent_phase_start":
            stage = _base_stage(str(line.get("stage") or stage))
            done = False
        elif ph == "persistent_phase_done":
            done = True
    try:
        txt = DRIVER_LOG.read_text(encoding="utf-8", errors="ignore")
        if "===== wrapper done" in txt.split("===== driver start")[-1]:
            done = True
    except Exception:
        pass
    return stage, done


def _driver_pending(stage: str) -> list[str]:
    """driver 本轮该阶段待处理的镜头清单（按顺序），用于阶段刚启动、日志尚无 start 时显示正确镜头。"""
    pending: list[str] = []
    for line in _parse_json_lines(DRIVER_LOG):
        if line.get("phase") == "persistent_phase_start" and _base_stage(str(line.get("stage") or "")) == stage:
            pending = [str(x) for x in (line.get("pending") or []) if x]
    return pending


def _phase_current(stage: str, log_path: Path | None = None) -> dict:
    """解析当前阶段日志，得到当前正在处理的镜头与 n。"""
    log = log_path or (WORK / f"phase_{stage}.log")
    lines = _parse_json_lines(log)
    if not lines:
        return {}
    # 找到最后一个阶段的起点（日志可能追加了多次）
    start_key = {"encode": "clip_encode_start", "denoise": "clip_denoise_start", "decode": "clip_decode_start"}.get(stage)
    done_key = {"encode": "clip_encode_done", "denoise": "clip_denoise_done", "decode": "clip_decode_done"}.get(stage)
    cur: dict = {}
    for d in lines:
        ph = str(d.get("phase") or "")
        if ph == start_key:
            cur = {"clip": d.get("clip"), "n": d.get("n") or "", "stage": stage, "started_sec": d.get("sec")}
        elif ph == done_key and cur.get("clip") == d.get("clip"):
            cur = {}  # 当前已完成，下一个 start 会覆盖
    # 阶段刚启动还没写入新的 start 时，用 driver 的 pending 顺序，避免显示上一轮最后完成的旧镜头
    if not cur:
        pend = _driver_pending(stage)
        if pend:
            return {"clip": pend[0], "n": "", "stage": stage, "queued": True}
        last_done = next((d for d in reversed(lines) if d.get("phase") == done_key), None)
        if last_done:
            cur = {"clip": last_done.get("clip"), "n": "", "stage": stage, "done": True}
    if cur.get("clip") and stage == "denoise":
        step = _latest_denoise_step(log)
        if step:
            cur["n"] = step
    return cur


def _latest_denoise_step(log: Path) -> str:
    """从去噪日志末尾读取当前步数，例如 5/7。队列序号会停在开镜时，不能当进度。"""
    try:
        text = log.read_text(encoding="utf-8", errors="ignore").replace("\r", "\n")
    except Exception:
        return ""
    step = ""
    for line in text.splitlines()[-80:]:
        m = re.search(r"(\d+)\s*/\s*(\d+)\s*\[", line)
        if m and int(m.group(2)) <= 16:
            step = f"{m.group(1)}/{m.group(2)}步"
    return step


def _gpu_metrics() -> dict:
    """当前 GPU 型号/显存占用（页面显示用；失败不影响状态同步）。"""
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,memory.used,memory.free,utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=4,
            stderr=subprocess.DEVNULL,
        )
        line = out.strip().splitlines()[0]
        name, total, used, free, util = [x.strip() for x in line.split(",")]
        return {
            "name": name,
            "total_mb": int(float(total)),
            "used_mb": int(float(used)),
            "free_mb": int(float(free)),
            "util_pct": int(float(util)),
        }
    except Exception:
        return {}


def _measured_denoise_sec(batch_ids: list[str]) -> float:
    """实测单镜去噪耗时：优先取最近 clip_denoise_done 日志的 sec 中位数（跟随当前分辨率/步数），
    日志缺失时退回 latents.pt mtime 间隔。
    """
    rows: list[float] = []
    for d in _parse_json_lines(WORK / "phase_denoise.log"):
        if d.get("phase") == "clip_denoise_done":
            try:
                v = float(d.get("sec") or 0)
                if 20 < v < 1800:
                    rows.append(v)
            except Exception:
                pass
    if len(rows) >= 3:
        tail = sorted(rows[-8:])
        return tail[len(tail) // 2]
    times: list[float] = []
    for sid in batch_ids:
        f = RUNS / sid / "latents.pt"
        try:
            if f.is_file():
                times.append(f.stat().st_mtime)
        except Exception:
            pass
    times.sort()
    now = time.time()
    times = [t for t in times if now - t <= 24 * 3600]
    diffs = [b - a for a, b in zip(times, times[1:]) if 40 <= (b - a) <= 1800]
    if not diffs:
        return 0.0
    recent = sorted(diffs[-10:])
    return recent[len(recent) // 2]


def _measured_decode_sec() -> float:
    """实测单镜 decode 耗时：合并手动与批量解码日志，取最新 8 镜中位数（跟随当前分辨率）。"""
    vals: list[float] = []
    for name in ("phase_decode_manual.log", "phase_decode.log"):
        for d in _parse_json_lines(WORK / name):
            if d.get("phase") == "clip_decode_done":
                try:
                    v = float(d.get("sec") or 0)
                    if 5 < v < 600:
                        vals.append(v)
                except Exception:
                    pass
    if len(vals) >= 2:
        tail = sorted(vals[-8:])
        return tail[len(tail) // 2]
    return 0.0


def _avg_step_sec(stage: str) -> float:
    log = WORK / f"phase_{stage}.log"
    lines = _parse_json_lines(log)
    key = {"encode": "clip_encode_done", "denoise": "clip_denoise_done", "decode": "clip_decode_done"}.get(stage)
    rows = []
    for d in lines:
        if d.get("phase") == key:
            try:
                v = float(d.get("sec") or 0)
                if v > 0:
                    rows.append((v, d.get("gpu_blocks")))
            except Exception:
                pass
    if not rows:
        return 0.0
    latest_blocks = rows[-1][1]
    vals = [v for v, blocks in rows if blocks == latest_blocks][-8:]
    if not vals:
        vals = [v for v, _ in rows[-8:]]
    return sum(vals) / len(vals) if vals else 0.0


def _active_job_ids() -> list[str]:
    """当前这一轮 driver 实际要跑的镜头（resolved_jobs.json）；过滤后清单不含问题镜头，ETA 不能按全量 spec 算。"""
    work = _read_json(WORK / "resolved_jobs.json", {}) or {}
    ids = [str(j.get("id") or "") for j in (work.get("jobs") or []) if j.get("id")]
    if ids:
        return ids
    spec = _read_json(SPEC, {}) or {}
    return [str(x.get("id") or "") for x in (spec.get("clips") or []) if x.get("id")]


def sync_once(verbose: bool = True) -> dict:
    """包裹跨进程 project 文件锁，避免与对话/视频 worker 互相覆盖。"""
    try:
        from app.filelock import file_lock

        lock_path = ROOT / "data" / "locks" / f"project-{NOVEL}.lock"
        with file_lock(lock_path):
            return _sync_once_unlocked(verbose=verbose)
    except ImportError:
        return _sync_once_unlocked(verbose=verbose)


def _sync_once_unlocked(verbose: bool = True) -> dict:
    proj_path = ROOT / "data" / "novels" / NOVEL / "video" / "project.json"
    novel_path = ROOT / "data" / "novels" / NOVEL / "novel.json"
    proj = _read_json(proj_path)
    novel = _read_json(novel_path)
    spec = _read_json(SPEC, {}) or {}
    spec_ids = [str(x.get("id") or "") for x in (spec.get("clips") or []) if x.get("id")]
    # 当前批次实际要跑的镜头（resolved_jobs；过滤后的清单不含问题镜头），展示进度也按它算，避免 155 与 149 对不上
    batch_ids = _active_job_ids() or spec_ids
    if not proj:
        raise SystemExit("project.json 不存在")

    ep = next((e for e in (proj.get("episodes") or []) if int(e.get("index") or 0) == 1), None)
    clips = (ep or {}).get("clips") or []
    total = len(clips)
    video_root = ROOT / "data" / "novels" / NOVEL / "video"
    rendered_ids: list[str] = []
    rendered_files: dict[str, str] = {}
    project_clip_ids: set[str] = set()
    clips_dir = video_root / "episodes" / f"E{int((ep or {}).get('index') or 1):02d}" / "clips"
    for cl in clips:
        cid = str(cl.get("id") or "")
        project_clip_ids.add(cid)
        if cl.get("redo_pending"):
            continue
        a = cl.get("assets") or {}
        rel = str(a.get("clip") or "")
        clip_path = (video_root / rel) if rel else None
        if clip_path is None or not clip_path.is_file():
            continue
        # 新鲜度校验：成片早于当前首帧 → 旧剧本/旧首帧遗留，不算已出成片
        sb_file = clips_dir / cid / "storyboard.png"
        try:
            if sb_file.is_file() and clip_path.stat().st_mtime + 1.0 < sb_file.stat().st_mtime:
                continue
        except Exception:
            pass
        rendered_ids.append(cid)
        rendered_files[cid] = rel
    rendered_set = set(rendered_ids)

    # === 统一口径 ===
    # 全片 total=161 = 本批 H3 队列 batch_total(=149) + 已出成片(6，不在本批) + 跳过/待重画(6)
    # 编码/去噪/解码三阶段统一按「本批 149 镜」计；首帧/审片通过按「全片 161 镜」计。
    # 每个数字都能对上：denoised(=本批) = decoded(=本批) + pending_decode + decode_failed。
    encoded_ids: list[str] = []
    denoised_ids: list[str] = []
    decoded_ids: list[str] = []
    decode_failed_ids: list[str] = []
    for sid in batch_ids:
        rd = RUNS / sid
        if (rd / "encode_meta.json").is_file() or (rd / "prompt_embeds.pt").is_file():
            encoded_ids.append(sid)
        # 只认 latents.pt / 成片，避免旧轮次残留的 denoise_meta.json 虚增去噪数
        if (rd / "latents.pt").is_file() or ((rd / "clip_h3.mp4").is_file() and (rd / "clip_h3.mp4").stat().st_size > 1000):
            denoised_ids.append(sid)
        mp4_ok = (rd / "clip_h3.mp4").is_file() and (rd / "clip_h3.mp4").stat().st_size > 1000
        if mp4_ok:
            decoded_ids.append(sid)
        elif (rd / "latents.pt").is_file() and (rd / "decode_error.json").is_file():
            decode_failed_ids.append(sid)

    encoded = len(encoded_ids)
    # 真正可播放成片 = 项目里已有 clip.mp4 的镜头 + 本批次已解码出的 clip_h3.mp4（剔除与已渲染重叠的）
    decoded_new_ids = [sid for sid in decoded_ids if sid not in rendered_set]
    finished = len(rendered_set) + len(decoded_new_ids)
    # 去噪完成但尚未解码（失败单列，不混入待解码，也不静默跳过）
    denoised_pending = [
        sid for sid in denoised_ids if sid not in decoded_ids and sid not in decode_failed_ids
    ]
    pipeline_done = len(rendered_set) + len(decoded_new_ids) + len(denoised_pending) + len(decode_failed_ids)

    # 分阶段进度：首帧/审片按全片 161；编码/去噪/解码按本批 149
    stage_total = total or len(clips)
    batch_total = len(batch_ids)
    ff_done = rev_done = 0
    for cl in clips:
        cid = str(cl.get("id") or "")
        a = cl.get("assets") or {}
        redo = bool(cl.get("redo_pending"))
        sb_ok = (clips_dir / cid / "storyboard.png").is_file() or bool(a.get("storyboard"))
        if sb_ok and not redo:
            ff_done += 1
        is_rendered = cid in rendered_set
        rv = cl.get("reviews") or {}
        img_pass = (rv.get("image") or {}).get("pass") is not False
        rm = a.get("render_meta") or {}
        # 审片通过只算已人工确认并回填项目的成片；新解码待人工看的不虚增
        if not redo and is_rendered and img_pass and rm.get("ok", True) is not False:
            rev_done += 1
    stages = [
        {"key": "first_frame", "label": "首帧完成", "done": ff_done, "total": stage_total},
        {"key": "encode", "label": "编码完成（本批）", "done": len(encoded_ids), "total": batch_total},
        {"key": "denoise", "label": "去噪完成（本批）", "done": len(denoised_ids), "total": batch_total},
        {"key": "decode", "label": "解码出片（本批）", "done": len(decoded_ids), "total": batch_total},
        {"key": "review", "label": "审片通过（全片）", "done": rev_done, "total": stage_total},
    ]
    stage_weights = {"first_frame": 0.10, "encode": 0.10, "denoise": 0.55, "decode": 0.20, "review": 0.05}
    for s in stages:
        s["pct"] = int(round(100.0 * s["done"] / s["total"])) if s["total"] else 0
    percent = int(
        round(
            sum(
                stage_weights.get(s["key"], 0.0) * ((s["done"] / s["total"]) if s["total"] else 0.0)
                for s in stages
            )
            * 100.0
        )
    )

    alive_mode = _h3_alive_mode()
    alive = bool(alive_mode)
    if alive_mode == "phase_decode":
        stage, wrapper_done = "decode", False
        cur = _phase_current("decode", WORK / "phase_decode_manual.log")
    else:
        stage, wrapper_done = _driver_stage()
        if wrapper_done and not alive:
            stage = "done"
        cur = _phase_current(stage) if stage in ("encode", "denoise", "decode") else {}

    # 各阶段耗时估算：用实测墙钟速率（不是单一数字步数），并包含待解码的 decode 串行 GPU 时间。
    rem_enc = max(0, batch_total - len(encoded_ids))
    rem_den = max(0, batch_total - len(denoised_ids))
    rem_dec_pending = len(denoised_pending) + len(decode_failed_ids)
    per_den = _measured_denoise_sec(batch_ids) or _avg_step_sec("denoise") or 290.0
    per_dec = _measured_decode_sec() or 28.0
    # 分块去噪→解码交错时阶段会在 denoise/decode 间反复切换，ETA 统一按「剩余待去噪 × 单镜去噪
    # + 剩余待解码（含未来去噪产出的）× 单镜解码 + 待编码」计算，不再依赖当前 stage。
    enc_per = _avg_step_sec("encode") or 90.0
    rem_dec_total = max(0, batch_total - len(decoded_ids))
    if alive:
        eta_sec = rem_enc * enc_per + rem_den * per_den + rem_dec_total * per_dec
    else:
        eta_sec = 0
    eta_hours = round(eta_sec / 3600.0, 1) if eta_sec > 0 else 0.0

    pending = [sid for sid in batch_ids if sid not in denoised_ids and sid not in decoded_ids and sid not in rendered_set]
    if cur.get("clip") and cur["clip"] in pending:
        pending = [cur["clip"]] + [x for x in pending if x != cur["clip"]]

    steps = 8
    cur_txt = ""
    if alive and cur.get("clip"):
        n_txt = f" {cur.get('n')}" if cur.get("n") else ""
        cur_txt = f" · 当前 {cur['clip']}{n_txt}"
    avg_min = per_den / 60.0
    if alive:
        if stage == "encode":
            stage_prog = f"本批 {batch_total} 镜编码 {encoded}/{batch_total}"
        elif stage == "denoise":
            stage_prog = f"本批 {batch_total} 镜去噪 {len(denoised_ids)}/{batch_total}"
        else:
            stage_prog = f"本批 {batch_total} 镜解码 {len(decoded_ids)}/{batch_total}"
        tail_bits = [stage_prog]
        if stage != "decode":
            tail_bits.append(f"待解码 {len(denoised_pending)}")
        tail_bits.append(f"解码失败 {len(decode_failed_ids)}")
        tail_bits.append(f"全片已出成片 {finished}/{total}")
        msg = (
            f"H3 本地 {steps} 步渲染中 · " + " · ".join(tail_bits) + cur_txt + " · "
            f"真实 ETA 约 {eta_hours} 小时（实测 {avg_min:.1f} 分/镜）"
        )
    elif stage == "done":
        msg = f"H3 本地批量渲染完成 · 全片已出成片 {finished}/{total} 镜（本批解码 {len(decoded_ids)}/{batch_total}，失败 {len(decode_failed_ids)}）"
    else:
        msg = (
            f"H3 本地批量已停止 · 本批 {batch_total} 镜去噪 {len(denoised_ids)}/{batch_total}"
            f"（待解码 {len(denoised_pending)} · 失败 {len(decode_failed_ids)}）· 全片已出成片 {finished}/{total}"
        )

    gpu = _gpu_metrics()
    qmeta = _read_json(OUTROOT / "queue_meta.json", {}) or {}
    queue_note = str(qmeta.get("priority_note") or "").strip()
    scope_text = (
        f"全片 {total} 镜 = 本批 H3 {batch_total} 镜 + 已出成片 {len(rendered_set)} 镜 + 未入本批 "
        f"{max(0, total - batch_total - len(rendered_set))} 镜"
    )
    if queue_note:
        scope_text = scope_text + f"（{queue_note}）"
    h3 = {
        "active": bool(alive),
        "stage": stage,
        "steps": steps,
        "h3_steps": steps,
        "total": total,
        "spec_total": batch_total,
        "batch_total": batch_total,
        "rendered_already": len(rendered_set),
        "skipped_or_other": max(0, total - batch_total - len(rendered_set)),
        "encoded": encoded,
        "denoised": len(denoised_ids),
        "decoded": len(decoded_ids),
        "denoised_pending_decode": len(denoised_pending),
        "pending_decode": len(denoised_pending),
        "decode_failed": len(decode_failed_ids),
        "decode_failed_ids": decode_failed_ids,
        "finished": finished,
        "videos_ready": finished,
        "pipeline_done": pipeline_done,
        "percent": percent,
        "overall_percent": percent,
        "stages": stages,
        "stage_weights": stage_weights,
        "remaining": max(0, total - finished),
        "current": cur or {},
        "eta_hours": eta_hours,
        "eta_sec": int(eta_sec),
        "avg_clip_sec": round(per_den, 1),
        "avg_decode_sec": round(per_dec, 1),
        "gpu": gpu,
        "scope_text": scope_text,
        "queue_note": queue_note,
        "message": msg,
        "pending": pending[:60],
        "pending_more": max(0, len(pending) - 60),
        "updated_at": _now_str(),
    }
    proj["h3_batch"] = h3
    # 清理旧错误，避免界面继续显示过期 ReActor 报错
    if proj.get("error"):
        proj.pop("error", None)
    if ep is not None and alive:
        # 标记第 1 集正在渲染（不改队列/游标，避免与 app 队列逻辑冲突）
        ep["status"] = "generating"
    _atomic_write(proj_path, proj)

    if novel:
        run = dict(novel.get("run") or {})
        # 移除过期错误；保持 idle（避免误触发自动续跑），只同步消息/进度
        run.pop("error", None)
        if alive:
            run["status"] = "idle"
            run["job_alive"] = False
        run["step"] = "h3_render" if alive else (run.get("step") if stage != "done" else "done")
        run["h3_batch"] = {
            "active": bool(alive),
            "stage": stage,
            "percent": percent,
            "finished": finished,
            "total": total,
            "eta_hours": eta_hours,
            "message": msg,
            "updated_at": h3["updated_at"],
        }
        run["message"] = msg
        run["progress"] = percent if alive else run.get("progress", percent)
        novel["run"] = run
        _atomic_write(novel_path, novel)

    try:
        _publish_produced_videos(proj, ep)
        _write_preview_status(h3, ep)
    except Exception as exc:
        # 预览页同步失败不影响项目状态同步
        if verbose:
            print("preview sync warn:", type(exc).__name__, exc)

    if verbose:
        print(json.dumps({"ok": True, "alive": alive, "stage": stage, "finished": finished, "total": total,
                          "percent": percent, "denoised": len(denoised_ids), "current": cur.get("clip"),
                          "eta_hours": eta_hours, "message": msg}, ensure_ascii=False))
    return h3



def _load_pd():
    import importlib.util

    spec = importlib.util.spec_from_file_location("publish_deliverables", ROOT / "scripts" / "publish_deliverables.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def _publish_produced_videos(proj: dict, ep: dict | None) -> int:
    """把已出片的镜头（项目 clip.mp4 + 本批已解码 clip_h3.mp4）自动追加到预览页分区。"""
    if not PREVIEW_DEST.is_dir():
        return 0
    pd = _load_pd()
    manifest = pd._load_manifest(PREVIEW_DEST)
    clips = (ep or {}).get("clips") or []
    video_root = ROOT / "data" / "novels" / NOVEL / "video"
    entries: list[tuple[str, Path, Path | None, str, str]] = []
    rendered_set: set[str] = set()
    for cl in clips:
        cid = str(cl.get("id") or "")
        if cl.get("redo_pending"):
            continue
        a = cl.get("assets") or {}
        rel = str(a.get("clip") or "")
        clip_path = (video_root / rel) if rel else None
        if clip_path is not None and clip_path.is_file():
            # 新鲜度校验：成片早于当前首帧，说明是旧剧本/旧首帧遗留，不能当现用成片发布
            sb_file = ROOT / "data" / "novels" / NOVEL / "video" / "episodes" / "E01" / "clips" / cid / "storyboard.png"
            try:
                if sb_file.is_file() and clip_path.stat().st_mtime + 1.0 < sb_file.stat().st_mtime:
                    continue
            except Exception:
                pass
            rendered_set.add(cid)
            poster = None
            sb_rel = str(a.get("storyboard") or "")
            if sb_rel and (video_root / sb_rel).is_file():
                poster = video_root / sb_rel
            rm = a.get("render_meta") or {}
            secs = rm.get("seconds") or rm.get("duration")
            note_bits = ["第一集已出成片"]
            try:
                if secs:
                    note_bits.append(f"{float(secs):.2f}s")
            except Exception:
                pass
            entries.append((cid, video_root / rel, poster, " · ".join(note_bits), "成片"))
    redo_set = {str(cl.get("id") or "") for cl in clips if cl.get("redo_pending")}
    spec = _read_json(SPEC, {}) or {}
    for x in spec.get("clips") or []:
        cid = str(x.get("id") or "")
        if cid in rendered_set or cid in redo_set:
            continue
        mp4 = RUNS / cid / "clip_h3.mp4"
        if mp4.is_file() and mp4.stat().st_size > 1000:
            dj = _read_json(RUNS / cid / "decode_meta.json", {}) or {}
            job = _read_json(RUNS / cid / "clip_job.json", {}) or {}
            poster = Path(str(x.get("storyboard") or ""))
            if not poster.is_file():
                poster = None
            steps = job.get("steps") or dj.get("steps") or 8
            secs = dj.get("target_sec") or (job.get("plan") or {}).get("seconds")
            note_bits = [f"H3 本地 {steps} 步出片"]
            try:
                if secs:
                    note_bits.append(f"{float(secs):.2f}s")
            except Exception:
                pass
            entries.append((cid, mp4, poster, " · ".join(note_bits), "H3成片"))
    entries.sort(key=lambda e: e[0])
    sec = pd._sec_ensure(manifest, VIDEOS_SECTION)
    keep = {cid for cid, *_ in entries}
    before = list(sec.get("videos") or [])
    sec["videos"] = [it for it in before if str(it.get("label") or "") in keep]
    removed = len(before) - len(sec["videos"])
    existing = {str(it.get("label") or "") for it in sec.get("videos") or []}
    added = 0
    for cid, src, poster, note, tag in entries:
        if cid in existing:
            continue
        fname = pd._publish_file(src, PREVIEW_DEST, f"ep1_{cid}_")
        item = {"label": cid, "note": note, "tag": tag, "file": fname, "source": str(src)}
        if poster is not None:
            try:
                item["poster"] = pd._publish_file(poster, PREVIEW_DEST, f"ep1_{cid}_poster_")
            except Exception:
                pass
        pd._merge_item(sec, item, "videos")
        added += 1
    # 成片按剧情编号顺序排列（不是按出片/解码先后），并标记分区排序方式
    sec["sort"] = "clip"
    before_ids = [str(it.get("label") or "") for it in sec.get("videos") or []]
    sec["videos"] = sorted(
        sec.get("videos") or [],
        key=lambda it: pd.clip_sort_key(str(it.get("label") or "")),
    )
    reordered = [str(it.get("label") or "") for it in sec.get("videos") or []] != before_ids
    n_clips = len(clips) or len(spec.get("clips") or [])
    title = f"第一集成片（已出片 {len(sec.get('videos') or [])}/{n_clips} · 按剧情顺序）"
    desc = "第一集逐镜成片，按剧情镜头顺序排列，可直接播放（带配音/口型）。本地 H3 批处理每出片一条，本分区自动追加并重排；页面顶部进度面板实时刷新。"
    changed = added > 0 or removed > 0 or reordered or sec.get("title") != title or sec.get("desc") != desc
    if changed:
        sec["title"] = title
        sec["desc"] = desc
        manifest["updated_at"] = pd.now_str()
        pd._save_manifest(PREVIEW_DEST, manifest)
        pd._render_page(PREVIEW_DEST, manifest)
    return added


def _write_preview_status(h3: dict, ep: dict | None) -> None:
    """写 h3_status.json 到预览目录，供 api_player.html 顶部面板实时轮询。"""
    if not PREVIEW_DEST.is_dir():
        return
    clips = (ep or {}).get("clips") or []
    total = len(clips) or int(h3.get("total") or 0)
    cur = h3.get("current") or {}
    payload = {
        "active": bool(h3.get("active")),
        "stage": h3.get("stage"),
        "videos_ready": int(h3.get("videos_ready") or h3.get("finished") or 0),
        "total": total,
        "batch_total": int(h3.get("batch_total") or h3.get("spec_total") or 0),
        "denoised": int(h3.get("denoised") or 0),
        "decoded": int(h3.get("decoded") or 0),
        "spec_total": int(h3.get("spec_total") or 0),
        "denoised_pending_decode": int(h3.get("denoised_pending_decode") or 0),
        "pending_decode": int(h3.get("pending_decode") or h3.get("denoised_pending_decode") or 0),
        "decode_failed": int(h3.get("decode_failed") or 0),
        "decode_failed_ids": h3.get("decode_failed_ids") or [],
        "percent": int(h3.get("percent") or 0),
        "overall_percent": int(h3.get("overall_percent") or h3.get("percent") or 0),
        "stages": h3.get("stages") or [],
        "eta_hours": h3.get("eta_hours") or 0,
        "avg_clip_sec": h3.get("avg_clip_sec") or 0,
        "avg_decode_sec": h3.get("avg_decode_sec") or 0,
        "h3_steps": int(h3.get("h3_steps") or h3.get("steps") or 8),
        "gpu": h3.get("gpu") or {},
        "scope_text": h3.get("scope_text") or "",
        "finished": int(h3.get("finished") or h3.get("videos_ready") or 0),
        "current": cur.get("clip") or "",
        "current_n": cur.get("n") or "",
        "message": h3.get("message") or "",
        "updated_at": h3.get("updated_at") or "",
    }
    path = PREVIEW_DEST / "h3_status.json"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    # 统一顶部“更新时间”和底部“状态更新”：每次状态同步都写入同一时间戳并重建页面，
    # 避免页面顶部停在旧的内容构建时间、底部却是实时轮询时间造成不一致。
    try:
        pd = _load_pd()
        manifest = pd._load_manifest(PREVIEW_DEST)
        if manifest:
            manifest["updated_at"] = payload["updated_at"] or pd.now_str()
            pd._save_manifest(PREVIEW_DEST, manifest)
            pd._render_page(PREVIEW_DEST, manifest)
    except Exception:
        pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--watch", action="store_true")
    ap.add_argument("--interval", type=float, default=20.0)
    args = ap.parse_args()
    if not args.watch:
        sync_once()
        return 0
    log = OUTROOT / "status_sync.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    while True:
        try:
            h3 = sync_once(verbose=False)
            with log.open("a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%F %T')} {h3['message']}\n")
            if not h3.get("active") and h3.get("stage") == "done":
                break
        except Exception as exc:
            with log.open("a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%F %T')} ERR {type(exc).__name__}: {exc}\n")
        time.sleep(max(5.0, args.interval))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

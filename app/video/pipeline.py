"""Video pipeline: crew phases + per-clip queue (never generate all at once)."""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable

from app import runlog
from app.store import Store
from app.video import crew as crew_mod
from app.video.project import (
    clip_dir,
    empty_project,
    ensure_project,
    export_video_zip,
    load_project,
    progress_snapshot,
    save_project,
    video_dir,
)
from app.video.asset_bind import (
    bind_shot_assets,
    format_bind_hint,
    is_banned_assemble_clip,
    load_clip_side_meta,
    mark_needs_rerender,
)
from app.video.face_lock import (
    DEFAULT_CLIP_SEC,
    FACE_FAIL_LIMIT,
    ensure_all_cast_locked,
    face_gate,
    harden_locks,
    normalize_clip_sec,
    resolve_cast_refs,
)
from app.video.providers import get_providers

CLIP_STEPS = (
    "storyboard",
    "image_review",
    "tts",
    "tts_review",
    "render",
    "clip_review",
)
# 片内步骤进度（点「成片」等时 UI 片级条用）
CLIP_STEP_PCT = {
    "storyboard": 12,
    "image_review": 22,
    "tts": 35,
    "tts_review": 42,
    "render": 55,
    "clip_review": 92,
    "assemble": 96,
    "episode_review": 100,
}
CLIP_STEP_LABEL = {
    "storyboard": "分镜图",
    "image_review": "分镜审",
    "tts": "配音",
    "tts_review": "配音审",
    "render": "成片视频",
    "clip_review": "片审",
    "assemble": "合集",
    "episode_review": "集审",
}
REVIEW_FAIL_LIMIT = 2


class VideoPipeline:
    def __init__(self, store: Store, llm_factory: Callable[[str], Any]) -> None:
        self.store = store
        self.llm_factory = llm_factory
        self._locks: dict[str, threading.Lock] = {}
        # Per-novel定妆 jobs: UI stays interactive; only the card shows progress.
        self._cast_lock = threading.Lock()
        self._cast_jobs: dict[str, dict[str, dict[str, Any]]] = {}  # novel_id -> name -> job
        self._cast_queues: dict[str, deque[dict[str, Any]]] = {}
        self._cast_workers: dict[str, list[threading.Thread]] = {}
        # 顶栏删除 / full-repurify 世代：后台 densify·队列晚到时凭此放弃回写
        self._wipe_epochs: dict[str, float] = {}
        # 定妆 GPU 并发 = Flux 槽位；OOM 仍硬停不重试
        try:
            from app.video.flux_adapter import flux_concurrency

            _n = flux_concurrency()
        except Exception:
            _n = 4
        self._cast_gpu_lock = threading.Semaphore(max(1, int(_n)))

    def wipe_epoch_of(self, novel_id: str) -> float:
        return float(self._wipe_epochs.get(novel_id) or 0)

    def bump_wipe_epoch(self, novel_id: str) -> float:
        """Mark a new wipe generation so late densify/LTX/cast writers abandon."""
        epoch = time.time()
        self._wipe_epochs[novel_id] = epoch
        return epoch

    def _stale_after_wipe(self, novel_id: str, started_epoch: float) -> bool:
        return self.wipe_epoch_of(novel_id) > float(started_epoch or 0)

    def abort_cast_jobs(self, novel_id: str, *, reason: str = "已删除视频态") -> None:
        """丢弃定妆队列与进行中标记，避免 wipe 后仍出图/回写。"""
        with self._cast_lock:
            q = self._cast_queues.get(novel_id)
            if q is not None:
                q.clear()
            bucket = self._cast_jobs.get(novel_id) or {}
            now = time.time()
            for name, job in list(bucket.items()):
                st = str(job.get("status") or "")
                if st in {"queued", "running", "pending"}:
                    job = dict(job)
                    job.update(
                        {
                            "status": "error",
                            "message": reason,
                            "error": "wiped",
                            "updated_at": now,
                        }
                    )
                    bucket[name] = job
            self._cast_jobs[novel_id] = bucket

    def _lock(self, novel_id: str) -> threading.RLock:
        # RLock：process_queue 持锁跑 _run_step 时会再进 _redraw_scene_bg/_ensure 等，
        # 非重入 Lock 会让 job_alive 假活、GPU 空闲（cursor 卡 0）。
        if novel_id not in self._locks:
            self._locks[novel_id] = threading.RLock()
        return self._locks[novel_id]

    def _crew(self) -> crew_mod.CrewLLM:
        return crew_mod.CrewLLM(self.llm_factory)

    def _root(self) -> Path:
        return self.store.root

    def status(
        self,
        novel_id: str,
        *,
        view: str = "shell",
        detail_ep: int | None = None,
    ) -> dict:
        if not (self._root() / "novels" / novel_id / "video" / "project.json").exists():
            novel = self.store.load_novel(novel_id)
            fmt = (novel.get("meta") or {}).get("format") or "serial"
            return {
                "exists": False,
                "eligible": fmt == "short_story",
                "format": fmt,
                "progress": None,
            }
        proj = load_project(self._root(), novel_id)
        self._ensure_screenplay(proj, save=True, novel_id=novel_id)
        healed = self._heal_ready_status(proj)
        if self._heal_inflated_episode_count(proj):
            healed = True
        if self._heal_clip_assets_from_disk(proj, novel_id):
            healed = True
        if proj.get("cover") and not (proj.get("cover_gate") or {}).get("status"):
            proj["cover_gate"] = {
                "status": "pending",
                "path": proj.get("cover"),
                "message": "请确认封面后再导出",
                "notes": "",
            }
            healed = True
        if healed:
            save_project(self._root(), proj)
        try:
            novel = self.store.load_novel(novel_id)
            before = json.dumps(
                [(c.get("name"), c.get("gender"), c.get("hair")) for c in (proj.get("locks") or {}).get("characters") or []],
                ensure_ascii=False,
            )
            self._stabilize_cast_locks(proj, novel)
            after = json.dumps(
                [(c.get("name"), c.get("gender"), c.get("hair")) for c in (proj.get("locks") or {}).get("characters") or []],
                ensure_ascii=False,
            )
            if before != after:
                save_project(self._root(), proj)
        except Exception:
            pass
        self._annotate_cast_refs(novel_id, proj)
        novel_basis: dict[str, Any] = {}
        try:
            novel = self.store.load_novel(novel_id)
            from app.video.crew import chapter_count, compute_episode_plan, _novel_word_count

            ep_n = int(proj.get("episode_count_target") or proj.get("episode_count") or 1)
            ep_sec = int(proj.get("episode_sec") or (proj.get("duration") or {}).get("episode_sec") or 120)
            plan_live = compute_episode_plan(novel, episode_count=ep_n, episode_sec=ep_sec)
            novel_basis = {
                "chapter_count": int(plan_live.get("chapter_count") or chapter_count(novel)),
                "word_count": int(plan_live.get("word_count") or _novel_word_count(novel)),
                "rationale": plan_live.get("rationale") or "",
                "title": ((novel.get("meta") or {}).get("title") or proj.get("title") or ""),
            }
            # keep plan fields fresh for UI even before director finishes
            ep_plan = dict(proj.get("episode_plan") or {})
            for k in ("chapter_count", "word_count", "rationale"):
                if plan_live.get(k) is not None:
                    ep_plan[k] = plan_live[k]
            proj["episode_plan"] = ep_plan
        except Exception:
            novel_basis = {
                "chapter_count": int((proj.get("episode_plan") or {}).get("chapter_count") or 0),
                "word_count": int((proj.get("episode_plan") or {}).get("word_count") or 0),
                "rationale": str((proj.get("episode_plan") or {}).get("rationale") or ""),
                "title": proj.get("title") or "",
            }
        closeup_density: dict[str, Any] = {}
        try:
            from app.video.gates import assess_closeup_density

            purify = proj.get("purify") or {}
            scenes = purify.get("scenes") or purify.get("beats") or []
            closeup_density = assess_closeup_density(scenes)
            novel_basis["closeup_density"] = closeup_density
            purify["closeup_density"] = closeup_density
            proj["purify"] = purify
        except Exception:
            closeup_density = {}
        prog = progress_snapshot(proj)
        # 本片级进度（集详情预览条）：当前队列头 + 步骤%
        prog["clip_progress"] = self._clip_progress_for(proj, prog.get("current"))
        from app.video.project import slim_project_for_api

        proj_out = slim_project_for_api(proj, view=view, detail_ep=detail_ep)
        return {
            "exists": True,
            "eligible": True,
            "project": proj_out,
            "progress": prog,
            "cast_ref_jobs": self.cast_ref_jobs_snapshot(novel_id),
            "novel_basis": novel_basis,
            "closeup_density": closeup_density,
            "view": str(view or "shell"),
            "detail_ep": int(detail_ep) if detail_ep else None,
        }

    def episode_detail(self, novel_id: str, ep: int) -> dict:
        """Lazy-load one episode (+ matching screenplay episode) with fuller clip prompts."""
        from app.video.project import slim_project_for_api, _slim_clip, _slim_screenplay

        proj = load_project(self._root(), novel_id)
        epn = max(1, int(ep or 1))
        prod = next(
            (e for e in (proj.get("episodes") or []) if int(e.get("index") or 0) == epn),
            None,
        )
        sp = proj.get("screenplay") or {}
        sp_ep = next(
            (e for e in (sp.get("episodes") or []) if int(e.get("index") or 0) == epn),
            None,
        )
        # 详情：prompt 放宽，但仍裁掉 render_meta.camera 长日志
        episode = None
        if isinstance(prod, dict):
            episode = {k: prod.get(k) for k in prod if k != "clips"}
            episode["clips"] = [_slim_clip(c, text_limit=4000) for c in (prod.get("clips") or [])]
            episode["clip_count"] = len(episode["clips"])
        screenplay_episode = None
        if isinstance(sp_ep, dict):
            wrapped = _slim_screenplay({"episodes": [sp_ep]}, text_limit=2000)
            eps = wrapped.get("episodes") or []
            screenplay_episode = eps[0] if eps else sp_ep
        return {
            "ep": epn,
            "episode": episode,
            "screenplay_episode": screenplay_episode,
            "clip_sec": (proj.get("duration") or {}).get("clip_sec")
            or (proj.get("duration") or {}).get("clip_sec_default")
            or (proj.get("episode_plan") or {}).get("clip_sec")
            or 10,
            # 附带瘦身壳，便于详情页一次刷新对齐队列状态
            "shell": slim_project_for_api(proj, view="shell", detail_ep=epn),
        }

    def _clip_progress_for(self, proj: dict, current: dict | None) -> dict | None:
        """Build per-clip progress for UI bar (pct + step labels)."""
        cur = current if isinstance(current, dict) else None
        queue = list(proj.get("queue") or [])
        cursor = int(proj.get("queue_cursor") or 0)
        if not cur and 0 <= cursor < len(queue):
            cur = queue[cursor]
        if not cur:
            return None
        clip_id = str(cur.get("clip") or "").strip()
        try:
            ep = int(cur.get("ep") or cur.get("episode") or 0)
        except (TypeError, ValueError):
            ep = 0
        step = str(cur.get("step") or "").strip()
        if not clip_id or not step:
            return None
        idx = CLIP_STEPS.index(step) if step in CLIP_STEPS else -1
        pct = int(CLIP_STEP_PCT.get(step, 8))
        # 同片后续步骤数 → 微调（仍停在本步时略低于下一步门槛）
        same = [
            j
            for j in queue[cursor:]
            if str(j.get("clip") or "") == clip_id and int(j.get("ep") or j.get("episode") or 0) == ep
        ]
        steps = []
        for i, s in enumerate(CLIP_STEPS):
            if idx < 0:
                state = "todo"
            elif i < idx:
                state = "done"
            elif i == idx:
                state = "current"
            else:
                state = "todo"
            steps.append({"id": s, "label": CLIP_STEP_LABEL.get(s, s), "state": state})
        return {
            "ep": ep,
            "clip": clip_id,
            "step": step,
            "step_label": CLIP_STEP_LABEL.get(step, step),
            "pct": max(1, min(99, pct)),
            "queue_jobs_left": len(same),
            "steps": steps,
        }

    def _ensure_screenplay(self, proj: dict, *, save: bool = False, novel_id: str | None = None) -> dict:
        """Backfill video screenplay from purify when missing (集→场→片)。硬保证 episodes 非空。"""
        sp = proj.get("screenplay") or {}
        eps = list(sp.get("episodes") or []) if isinstance(sp, dict) else []
        if eps and all(str(e.get("script_text") or "").strip() or (e.get("scenes") or []) for e in eps):
            scene_n = sum(len(e.get("scenes") or []) for e in eps)
            clip_n = sum(
                len(s.get("clips") or [])
                for e in eps
                for s in (e.get("scenes") or [])
            )
            need_heal = scene_n > 0 and clip_n < scene_n
            for e in eps:
                if not str(e.get("script_text") or "").strip():
                    e["script_text"] = crew_mod.format_episode_script_text(e)
                    need_heal = True
            if need_heal:
                sp = crew_mod.heal_screenplay_clips(
                    {**sp, "episodes": eps}, plan=proj.get("episode_plan")
                )
                proj["screenplay"] = sp
                if save and novel_id:
                    save_project(self._root(), proj)
                return sp
            proj["screenplay"] = {**sp, "episodes": eps}
            if save and novel_id:
                save_project(self._root(), proj)
            return proj["screenplay"]
        purify = dict(proj.get("purify") or {})
        novel = None
        if novel_id:
            try:
                novel = self.store.load_novel(novel_id)
            except Exception:
                novel = None
        if not (purify.get("scenes") or purify.get("beats")) and novel:
            ep_n = int(
                proj.get("episode_count_target")
                or (proj.get("episode_plan") or {}).get("episode_count")
                or 1
            )
            purify["scenes"] = crew_mod._fallback_scenes(novel, episode_target=ep_n)
            purify.setdefault("episode_count_target", ep_n)
            purify.setdefault("episode_count_suggest", ep_n)
            proj["purify"] = purify
        if not proj.get("episode_ledger") and novel:
            plan = proj.get("episode_plan") or crew_mod.compute_episode_plan(
                novel,
                episode_count=proj.get("episode_count_target"),
                episode_sec=proj.get("episode_sec"),
            )
            proj["episode_plan"] = plan
            proj["episode_ledger"] = crew_mod.build_episode_ledger(novel, plan)
        sp = crew_mod.build_screenplay(
            purify,
            plan=proj.get("episode_plan"),
            ledger=proj.get("episode_ledger"),
            novel=novel,
        )
        proj["screenplay"] = sp
        if purify.get("scenes") and not (proj.get("purify") or {}).get("scenes"):
            proj["purify"] = {**(proj.get("purify") or {}), **purify}
        if save and novel_id:
            save_project(self._root(), proj)
        return sp

    def _stabilize_cast_locks(self, proj: dict, novel: dict | None = None) -> dict:
        """Re-apply gender/age/hair locks when traits drifted or empty."""
        from app.video.novel_cast import prepare_character_lock

        locks = proj.get("locks") or {}
        chars = list(locks.get("characters") or [])
        if not chars:
            return locks
        render = proj.get("render") or {}
        style_label = render.get("style_label") or (locks.get("style") or {}).get("medium") or "真人"
        aspect = render.get("aspect") or proj.get("aspect") or "16:9"
        changed = False
        for i, ch in enumerate(chars):
            if ch.get("traits_locked") and ch.get("gender") and ch.get("hair") and ch.get("face_id"):
                continue
            chars[i] = prepare_character_lock(
                ch, novel, style_label=style_label, aspect=aspect, note=ch.get("rework_note") or ""
            )
            changed = True
        if changed:
            locks["characters"] = chars
            proj["locks"] = harden_locks(locks)
        return proj.get("locks") or locks

    def _resolve_shot_bg(
        self, proj: dict, shot: dict, cl: dict | None = None
    ) -> tuple[str, Path | None]:
        """Resolve scene BG relative path + absolute file（库/锁/文件名模糊匹配）。"""
        novel_id = proj.get("novel_id") or ""
        vroot = video_dir(self._root(), novel_id)
        bgs_dir = vroot / "locks" / "bgs"
        raw_loc = str(shot.get("bg_key") or shot.get("location") or "").strip()
        key = crew_mod.normalize_bg_key(raw_loc)

        def _ok(p: Path) -> bool:
            try:
                return p.is_file() and p.stat().st_size > 2000
            except OSError:
                return False

        lib = dict(proj.get("bg_library") or {})
        # 用磁盘 BG 补全 library（会议室 → 公司会议室.png）
        if bgs_dir.is_dir():
            for p in sorted(bgs_dir.glob("*.png")):
                if not _ok(p):
                    continue
                stem = p.stem
                k = crew_mod.normalize_bg_key(stem)
                rel_p = str(p.relative_to(vroot))
                lib.setdefault(k, rel_p)
                lib.setdefault(stem, rel_p)
            proj["bg_library"] = lib

        # 1) 优先磁盘场景库：location 直命中（避免陈旧 assets/bg 挡道）
        if bgs_dir.is_dir():
            for cand in (raw_loc, key):
                if not cand:
                    continue
                direct = bgs_dir / f"{cand}.png"
                if _ok(direct):
                    return str(direct.relative_to(vroot)), direct
            for cand in (raw_loc, key):
                if not cand:
                    continue
                for p in sorted(bgs_dir.glob("*.png")):
                    if not _ok(p):
                        continue
                    if cand == p.stem or cand in p.stem or p.stem in cand:
                        return str(p.relative_to(vroot)), p

        rel = (
            (shot.get("bg_image") or "").strip()
            or ((cl or {}).get("assets") or {}).get("bg")
            or ((cl or {}).get("assets") or {}).get("bg_file")
            or ""
        )
        if not rel and key:
            rel = (lib.get(key) or lib.get(raw_loc) or "").strip()
        if not rel and raw_loc:
            # 模糊：location 是「会议室」命中「公司会议室」
            for lk, lv in lib.items():
                if raw_loc in str(lk) or str(lk) in raw_loc or key in str(lk):
                    rel = str(lv).strip()
                    break
        if not rel:
            for loc in (proj.get("locks") or {}).get("locations") or []:
                loc_name = str(loc.get("bg_key") or loc.get("name") or loc.get("id") or "")
                loc_key = crew_mod.normalize_bg_key(loc_name)
                refs = loc.get("ref_images") or []
                if not refs:
                    continue
                if key and (loc_key == key or raw_loc in loc_name or loc_name in raw_loc):
                    rel = str(refs[0])
                    break
                if not key:
                    rel = str(refs[0])
                    break
        if not rel and lib:
            # 最后兜底：库里任一张，避免分镜无场景底
            rel = str(next(iter(lib.values())))
        if not rel:
            return "", None
        path = vroot / rel
        if _ok(path):
            return rel, path
        # 也可能是绝对或仅文件名
        alt = Path(rel)
        if _ok(alt):
            try:
                return str(alt.relative_to(vroot)), alt
            except ValueError:
                return rel, alt
        if bgs_dir.is_dir():
            hit = bgs_dir / Path(rel).name
            if _ok(hit):
                return str(hit.relative_to(vroot)), hit
            for cand in (raw_loc, key):
                if not cand:
                    continue
                for p in bgs_dir.glob("*.png"):
                    if not _ok(p):
                        continue
                    if cand == p.stem or cand in p.stem or p.stem in cand:
                        return str(p.relative_to(vroot)), p
            for lk, lv in lib.items():
                if raw_loc and (raw_loc in str(lk) or str(lk) in raw_loc):
                    p2 = vroot / str(lv)
                    if _ok(p2):
                        return str(lv), p2
        return "", None

    def _ensure_shot_bg(
        self, novel_id: str, proj: dict, shot: dict, cl: dict | None = None
    ) -> tuple[str, Path, dict]:
        """解析场景 BG；缺文件则按 location 现画一张，保证分镜可继续。"""
        bg_rel, bg_path = self._resolve_shot_bg(proj, shot, cl)
        if bg_path and bg_path.is_file():
            return bg_rel, bg_path, proj
        loc = str(shot.get("location") or shot.get("bg_key") or "").strip()
        if not loc:
            raise RuntimeError(
                f"片 {(cl or {}).get('id') or '—'} 分镜强制场景背景失败：location=—"
            )
        try:
            out = self._redraw_scene_bg(novel_id, name=loc, path="")
        except Exception as exc:
            raise RuntimeError(
                f"片 {(cl or {}).get('id') or '—'} 分镜强制场景背景失败：location={loc}（补画失败：{exc}）"
            ) from exc
        proj = load_project(self._root(), novel_id)
        bg_rel2, bg_path2 = self._resolve_shot_bg(proj, shot, cl)
        if bg_path2 and bg_path2.is_file():
            return bg_rel2, bg_path2, proj
        rel = str((out or {}).get("path") or "").strip()
        path = video_dir(self._root(), novel_id) / rel if rel else None
        if path and path.is_file():
            return rel, path, proj
        raise RuntimeError(
            f"片 {(cl or {}).get('id') or '—'} 分镜强制场景背景失败：location={loc}"
        )

    @staticmethod
    def _composite_scene_bg(storyboard: Path, bg_path: Path, *, alpha: float = 0.58) -> bool:
        """把场景背景压进分镜：BG 为底，人物图叠上（成片 LTX 以该图为输入）。"""
        try:
            from PIL import Image

            if not storyboard.is_file() or not bg_path.is_file():
                return False
            subj = Image.open(storyboard).convert("RGB")
            bg = Image.open(bg_path).convert("RGB").resize(subj.size, Image.Resampling.LANCZOS)
            a = max(0.35, min(0.75, float(alpha)))
            out = Image.blend(bg, subj, a)
            out.save(storyboard, format="PNG")
            return True
        except Exception:
            return False

    def _force_cast_refs_on_disk(
        self, proj: dict, shot: dict, *, img, novel_id: str
    ) -> dict:
        """强制 shot.cast 都有定妆图；缺则现画；返回 resolve_cast_refs 结果。"""
        locks = harden_locks(proj.get("locks") or {})
        cast = list(shot.get("cast") or [])
        if not cast:
            # 无名片也绑主角，禁止无脸分镜
            names = [c.get("name") for c in (locks.get("characters") or []) if c.get("name")]
            cast = names[:2] or ["主角"]
            shot["cast"] = cast
        locks = ensure_all_cast_locked(locks, cast)
        try:
            novel = self.store.load_novel(novel_id)
            locks = self._stabilize_cast_locks(proj, novel)
        except Exception:
            pass
        vroot = video_dir(self._root(), novel_id)
        refs_dir = vroot / "locks" / "refs"
        refs_dir.mkdir(parents=True, exist_ok=True)
        for ch in locks.get("characters") or []:
            name = ch.get("name") or ""
            if name not in cast and not any(name in n or n in name for n in cast):
                continue
            # 校验磁盘上定妆图真实存在
            good = []
            for r in list(ch.get("ref_images") or []):
                p = Path(r) if Path(r).is_absolute() else vroot / r
                if p.is_file() and p.stat().st_size > 800:
                    try:
                        good.append(str(p.relative_to(vroot)))
                    except ValueError:
                        good.append(str(r))
            if good:
                ch["ref_images"] = good
                from app.video.face_weights import REF_ONLY_WEIGHT_DEFAULT, clamp_ref_only

                ch.setdefault("ip_adapter", {})["enabled"] = True
                ch["ip_adapter"]["weight"] = clamp_ref_only(
                    ch.get("ip_adapter", {}).get("weight") or REF_ONLY_WEIGHT_DEFAULT
                )
                ch["ip_adapter"]["ref_only_weight"] = ch["ip_adapter"]["weight"]
                continue
            # 缺图 → 现画定妆
            from app.video.novel_cast import ref_prompt_for_character

            face_id = ch.get("face_id") or f"face_{name or 'char'}"
            safe = "".join(c for c in (name or "char") if c.isalnum() or c in "_-") or "char"
            ref_path = refs_dir / f"{safe}_face.png"
            gender = ch.get("gender") or "男"
            hair = ch.get("hair") or "短发"
            img.generate(
                ref_path,
                title=name or safe,
                subtitle=ref_prompt_for_character(ch)[:400]
                or f"portrait face reference of {name}, {gender}, hairstyle {hair}, front view",
                seed=ch.get("seed") or face_id,
                face_refs=[{"face_id": face_id, "name": name, "ref_images": []}],
                ip_adapter={"enabled": False},
                video_root=vroot,
            )
            ch["ref_images"] = [str(ref_path.relative_to(vroot))]
            from app.video.face_weights import REF_ONLY_WEIGHT_DEFAULT, clamp_ref_only

            ch.setdefault("ip_adapter", {})["enabled"] = True
            ch["ip_adapter"]["weight"] = clamp_ref_only(REF_ONLY_WEIGHT_DEFAULT)
            ch["ip_adapter"]["ref_only_weight"] = ch["ip_adapter"]["weight"]
        locks = harden_locks(locks)
        proj["locks"] = locks
        binding = resolve_cast_refs(shot, locks, video_root=vroot)
        # 再验磁盘
        missing_disk = []
        for b in list(binding.get("bound") or []):
            ok = False
            for r in b.get("ref_images") or []:
                p = Path(r) if Path(r).is_absolute() else vroot / r
                if p.is_file() and p.stat().st_size > 800:
                    ok = True
                    break
            if not ok:
                missing_disk.append({"name": b.get("name"), "reason": "ref_file_missing"})
        if missing_disk:
            binding.setdefault("missing", []).extend(missing_disk)
            binding["bound"] = [
                b
                for b in (binding.get("bound") or [])
                if not any(m.get("name") == b.get("name") for m in missing_disk)
            ]
        return binding

    def sync_episodes_from_screenplay(self, novel_id: str, *, force: bool = False) -> dict:
        """Rebuild episode/clip shells from screenplay (keeps locks/BG). Used when集列表偏薄."""
        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            proj = load_project(self._root(), novel_id)
            self._ensure_screenplay(proj, save=False)
            self._stabilize_cast_locks(proj, novel)
            sp = proj.get("screenplay") or {}
            shots = crew_mod.shots_from_screenplay(sp) if sp.get("episodes") else []
            if not shots:
                raise RuntimeError("无 screenplay 可同步集列表")
            # attach BG from library / purify scenes
            lib = dict(proj.get("bg_library") or {})
            for loc in (proj.get("locks") or {}).get("locations") or []:
                key = crew_mod.normalize_bg_key(loc.get("bg_key") or loc.get("name"))
                refs = loc.get("ref_images") or []
                if key and refs and key not in lib:
                    lib[key] = str(refs[0])
            proj["bg_library"] = lib
            scenes = list((proj.get("purify") or {}).get("scenes") or [])
            sc_bg = {
                str(s.get("id") or ""): s.get("bg_image") or lib.get(crew_mod.normalize_bg_key(s.get("location")))
                for s in scenes
            }
            for sh in shots:
                sid = str(sh.get("scene_id") or "")
                if not sh.get("bg_image"):
                    sh["bg_image"] = sc_bg.get(sid) or lib.get(crew_mod.normalize_bg_key(sh.get("location"))) or ""
            existing = {int(e.get("index") or 0): e for e in (proj.get("episodes") or [])}
            # 集数以用户目标为准，禁止被章数/散落 shot.episode 抬高
            sp_n = int(sp.get("episode_count") or 0) or len(sp.get("episodes") or [])
            target = int(proj.get("episode_count_target") or 0)
            if target > 0:
                ep_n = max(1, min(60, target))
            else:
                ep_n = max(1, min(60, int(proj.get("episode_count") or sp_n or 1)))
            proj["episode_count"] = ep_n
            if not target:
                proj["episode_count_target"] = ep_n
            ledger = {int(e.get("index") or 0): e for e in (proj.get("episode_ledger") or [])}
            buckets: dict[int, list[dict]] = {i: [] for i in range(1, ep_n + 1)}
            for sh in shots:
                try:
                    ei = int(sh.get("episode") or 1)
                except (TypeError, ValueError):
                    ei = 1
                ei = min(ep_n, max(1, ei))
                buckets[ei].append(sh)
            episodes = []
            for ei in range(1, ep_n + 1):
                prev = existing.get(ei) or {}
                prev_clips = {c.get("id"): c for c in (prev.get("clips") or [])}
                clips = []
                for sh in buckets.get(ei) or []:
                    cid = sh.get("shot_id") or f"E{ei:02d}_{len(clips)+1:02d}"
                    old = prev_clips.get(cid)
                    if old and not force and (old.get("assets") or {}).get("clip"):
                        # keep rendered clip but refresh shot bg/prompt
                        shot = dict(old.get("shot") or {})
                        shot.update({k: sh.get(k) for k in ("prompt", "dialogue", "visual", "bg_image", "location", "cast", "target_sec") if sh.get(k) is not None})
                        old["shot"] = shot
                        old.setdefault("assets", {})["bg"] = shot.get("bg_image") or old.get("assets", {}).get("bg") or ""
                        clips.append(old)
                        continue
                    clips.append(
                        {
                            "id": cid,
                            "scene_id": sh.get("scene_id") or sh.get("beat_id"),
                            "beat_id": sh.get("beat_id") or sh.get("scene_id"),
                            "shot": sh,
                            "status": "ready",
                            "locked": False,
                            "face_fail_count": 0,
                            "review_fail_count": 0,
                            "assets": {"bg": sh.get("bg_image") or ""},
                            "reviews": {},
                            "rework_feedback": "",
                        }
                    )
                meta = ledger.get(ei) or {}
                episodes.append(
                    {
                        "index": ei,
                        "title": prev.get("title") or meta.get("title") or f"第{ei}集",
                        "goal": prev.get("goal") or meta.get("goal") or "",
                        "target_sec": prev.get("target_sec") or meta.get("target_sec") or proj.get("episode_sec") or 60,
                        "clips": clips,
                        "assemble": prev.get("assemble") or "",
                        "status": prev.get("status") if prev.get("assemble") else "ready",
                        "episode_fail_count": int(prev.get("episode_fail_count") or 0),
                        "reviews": prev.get("reviews") or {},
                    }
                )
            proj["episodes"] = episodes
            if proj.get("status") in {"crew", "queued", "error", "ready", "done"}:
                if proj.get("status") == "crew":
                    proj["status"] = "ready"
                proj["phase"] = "episodes" if proj.get("status") == "ready" else proj.get("phase")
            save_project(self._root(), proj)
            runlog.log(
                f"集列表已同步自剧本：{ep_n} 集 · {sum(len(e['clips']) for e in episodes)} 片 · BG库 {len(lib)}",
                kind="video",
            )
            return proj

    def heal_episode_clips(self, novel_id: str, *, ep: int | None = None) -> dict:
        """Repair thin episodes: expand screenplay scenes→clips, resync list (一场≥1片)."""
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            sp = proj.get("screenplay") or {}
            if not (sp.get("episodes") or []):
                self._ensure_screenplay(proj, save=False, novel_id=novel_id)
                sp = proj.get("screenplay") or {}
            sp = crew_mod.heal_screenplay_clips(sp, plan=proj.get("episode_plan"))
            if ep is not None:
                want = int(ep)
                eps = []
                for e in sp.get("episodes") or []:
                    if int(e.get("index") or 0) == want:
                        e = crew_mod.expand_episode_scene_clips(
                            e,
                            episode_sec=proj.get("episode_sec") or sp.get("episode_sec"),
                            clip_sec=(proj.get("episode_plan") or {}).get("clip_sec") or 10,
                        )
                    eps.append(e)
                sp["episodes"] = eps
                sp["clip_count"] = sum(int(e.get("clip_count") or 0) for e in eps)
            proj["screenplay"] = sp
            save_project(self._root(), proj)
        return self.sync_episodes_from_screenplay(novel_id, force=False)

    def _annotate_cast_refs(self, novel_id: str, proj: dict) -> None:
        """Mark which character/location lock refs exist on disk (for UI)."""
        from app.video.cast_pack import ASSET_SLOTS, pack_ready_map, sync_asset_pack

        vroot = video_dir(self._root(), novel_id)
        locks = proj.get("locks") or {}
        refs_dir = vroot / "locks" / "refs"
        for ch in locks.get("characters") or []:
            sync_asset_pack(ch, vroot)
            ready_map = pack_ready_map(ch, vroot)
            pack = dict(ch.get("asset_pack") or {})
            ready = [
                str(pack[s])
                for s in ASSET_SLOTS
                if ready_map.get(s) and pack.get(s)
            ]
            # 盘上有 {safe}_face.png 但 lock 未挂路径时补挂（避免 UI 仍「待生成」）
            if not ready:
                nm = str(ch.get("name") or "").strip()
                safe = "".join(c for c in nm if c.isalnum() or c in "_-") or "char"
                disk = refs_dir / f"{safe}_face.png"
                if disk.is_file() and disk.stat().st_size > 2000:
                    rel = f"locks/refs/{safe}_face.png"
                    ch["ref_images"] = [rel]
                    ch.setdefault("master_ref", rel)
                    pack["face"] = rel
                    ch["asset_pack"] = pack
                    ready = [rel]
                    ready_map["face"] = True
            ch["asset_pack_ready"] = ready_map
            ch["ref_ready"] = bool(ready_map.get("face") or ready)
            ch["ref_images_ready"] = ready or list(ch.get("ref_images") or [])
            if ready:
                ch["ref_images"] = list(
                    dict.fromkeys(ready + [r for r in (ch.get("ref_images") or []) if r])
                )
            # 有图默认角色卡 V1（已有 card_version 则保留）
            if ready and not str(ch.get("card_version") or "").strip():
                ch["card_version"] = "V1"
            # 定妆卡「重绘建议」回填：locks.ref_prompt → 旁路 .txt / meta
            prompt = (ch.get("ref_prompt") or ch.get("rework_note") or "").strip()
            for rel in ready or (ch.get("ref_images") or []):
                if prompt:
                    break
                p = vroot / str(rel)
                if not p.is_file():
                    continue
                for cand in (p.with_suffix(".txt"), Path(str(p) + ".txt")):
                    try:
                        if cand.is_file():
                            t = cand.read_text(encoding="utf-8").strip()
                            if t:
                                prompt = t[:2000]
                                break
                    except OSError:
                        pass
                if prompt:
                    break
                try:
                    meta_p = p.with_suffix(".meta.json")
                    if meta_p.is_file():
                        meta = json.loads(meta_p.read_text(encoding="utf-8"))
                        for k in ("prompt", "subtitle", "ref_prompt", "final_prompt"):
                            if isinstance(meta.get(k), str) and meta[k].strip():
                                prompt = meta[k].strip()[:2000]
                                break
                except Exception:
                    pass
            if prompt:
                if not (ch.get("ref_prompt") or "").strip():
                    ch["ref_prompt"] = prompt
                ch["prompt"] = prompt
        for loc in locks.get("locations") or []:
            ready = [r for r in (loc.get("ref_images") or []) if r and (vroot / r).is_file()]
            loc["ref_ready"] = bool(ready)
            loc["ref_images_ready"] = ready
            if not (loc.get("ref_prompt") or "").strip():
                for rel in ready or []:
                    p = vroot / str(rel)
                    txt = p.with_suffix(".txt")
                    try:
                        if txt.is_file():
                            t = txt.read_text(encoding="utf-8").strip()
                            if t:
                                loc["ref_prompt"] = t[:2000]
                                break
                    except OSError:
                        pass

    def create_or_open(self, novel_id: str) -> dict:
        novel = self.store.load_novel(novel_id)
        fmt = (novel.get("meta") or {}).get("format") or "serial"
        if fmt != "short_story":
            raise RuntimeError("视频工作室 MVP 仅支持短篇（format=short_story）。请先创建短篇。")
        title = (novel.get("meta") or {}).get("title") or "未命名"
        proj = ensure_project(self._root(), novel_id, title=title)
        healed = False
        if self._heal_ready_status(proj):
            healed = True
        if self._heal_inflated_episode_count(proj):
            healed = True
        if healed:
            save_project(self._root(), proj)
        self._sync_novel_pointer(novel_id, proj)
        return proj

    FULL_REPURIFY_CONFIRM = "全部重新提纯"

    def full_repurify(
        self,
        novel_id: str,
        *,
        confirm: str,
        keep_library: bool = False,
        episode_count: int | None = None,
        episode_min: int | None = None,
        aspect: str | None = None,
        style: str | None = None,
        resolution: str | None = None,
        video_kind: str | None = None,
        portrait_mode: str | None = None,
        director_note: str = "",
    ) -> dict:
        """清空该小说视频产物后回到可重新提纯状态。

        删除（须清）：
        - 规划：episode_plan / director_note / purify / screenplay / reviews
        - 分镜·成片：episodes/、封面、导出 zip、散落媒体
        - 任务：queue / run 置 idle（调用方宜先 stop）
        - 定妆·素材库：默认 keep_library=False 时删 locks/（refs·bgs·audio）与库选态

        保留：小说正文；可选 keep_library=True 时保留 locks 定妆/场景图。
        仅轻量保留画幅/片种/风格偏好骨架（未确认）。
        """
        phrase = (confirm or "").strip()
        if phrase != self.FULL_REPURIFY_CONFIRM:
            raise RuntimeError(f'请传 confirm="{self.FULL_REPURIFY_CONFIRM}" 以二次确认')

        from app.jobctl import CONTROL

        CONTROL.request_stop(novel_id)
        # 定妆异步队列也立刻丢弃，避免删后仍出图/回写
        self.abort_cast_jobs(novel_id, reason="已删除视频态")
        # 先抬 wipe 世代：即使旧线程仍持锁/LLM 中，迟到回写也会被丢弃
        wipe_epoch = self.bump_wipe_epoch(novel_id)

        lock = self._lock(novel_id)
        got_lock = lock.acquire(timeout=4.0)
        try:
            novel = self.store.load_novel(novel_id)
            title = (novel.get("meta") or {}).get("title") or "未命名"
            vroot = video_dir(self._root(), novel_id)
            deleted: list[str] = []
            kept: list[str] = []
            bytes_removed = 0

            def _rm_path(p: Path, label: str) -> None:
                nonlocal bytes_removed
                if not p.exists():
                    return
                if p.is_file():
                    try:
                        bytes_removed += p.stat().st_size
                    except OSError:
                        pass
                    p.unlink(missing_ok=True)
                    deleted.append(label)
                    return
                if p.is_dir():
                    import shutil

                    for f in p.rglob("*"):
                        if f.is_file():
                            try:
                                bytes_removed += f.stat().st_size
                            except OSError:
                                pass
                    shutil.rmtree(p, ignore_errors=True)
                    deleted.append(label + "/")

            # 成片/分镜/合集树
            _rm_path(vroot / "episodes", "episodes")
            for name in ("cover.png", "cover.meta.json", "cover.txt"):
                _rm_path(vroot / name, name)
            for z in sorted(vroot.glob("*.zip")):
                _rm_path(z, z.name)
            # 根目录散落缓存（非 locks）
            for p in sorted(vroot.iterdir()):
                if p.name in {"project.json", "locks"}:
                    continue
                if p.is_file() and p.suffix.lower() in {".mp4", ".wav", ".mp3", ".srt", ".ass", ".png", ".jpg", ".webp"}:
                    _rm_path(p, p.name)

            # 定妆/场景库：默认清空（keep_library=False）
            locks_dir = vroot / "locks"
            preserved_locks: dict = {}
            if keep_library and locks_dir.is_dir():
                kept.extend(["locks/refs/", "locks/bgs/", "locks/audio/"])
                try:
                    old = load_project(self._root(), novel_id)
                    preserved_locks = dict(old.get("locks") or {})
                except FileNotFoundError:
                    preserved_locks = {}
            else:
                _rm_path(locks_dir, "locks")
                preserved_locks = {}
                deleted.append("locks(定妆·素材库)")

            try:
                prev = load_project(self._root(), novel_id)
            except FileNotFoundError:
                prev = {}

            # 规划清空后写入确认弹框里的新集数/分钟/画幅风格（未确认）
            # Capture wipe-modal style before locks.style dict shadows the arg.
            style_arg = str(style).strip() if style not in (None, "") else ""
            prev_render = dict(prev.get("render") or {})
            prev_style_locked = str(prev.get("style_locked") or "").strip()
            proj = empty_project(novel_id, title=title)
            soft_render = dict(proj.get("render") or {})
            for key in ("aspect", "resolution", "style", "video_kind", "portrait_mode"):
                if prev_render.get(key) not in (None, ""):
                    soft_render[key] = prev_render[key]
            if aspect:
                soft_render["aspect"] = str(aspect)
            if style_arg:
                soft_render["style"] = style_arg
            if resolution:
                soft_render["resolution"] = str(resolution)
            if video_kind:
                soft_render["video_kind"] = str(video_kind)
            if portrait_mode:
                soft_render["portrait_mode"] = str(portrait_mode)
            soft_render.pop("confirmed", None)
            soft_render["confirmed"] = False
            # Prefer wipe-modal style; else keep previous style_locked so UI/confirm
            # do not fall back to empty_project live.
            from app.video.render_spec import STYLE_PRESETS, normalize_style

            carry_style = style_arg or prev_style_locked or soft_render.get("style")
            if carry_style:
                sid = normalize_style(carry_style)
                soft_render["style"] = sid
                soft_render["style_label"] = STYLE_PRESETS[sid]["label"]
                proj["style_locked"] = sid
            proj["render"] = soft_render
            # 明确清规划字段（empty 之外再钉死）
            for k in (
                "episode_plan",
                "director_note",
                "parse_episodes",
                "episode_count_locked",
                "episode_outline",
            ):
                proj.pop(k, None)
            proj["director_note"] = str(director_note or "")
            proj["episode_plan"] = {}
            proj["parse_episodes"] = []
            # 弹框里改过的集数 / 每集分钟 → 写入新规划骨架
            if episode_count is not None or episode_min is not None:
                ep_n = int(episode_count) if episode_count is not None else int(
                    prev.get("episode_count_target") or prev.get("episode_count") or 1
                )
                ep_sec = (
                    max(30, min(600, int(episode_min) * 60))
                    if episode_min is not None
                    else int(prev.get("episode_sec") or 120)
                )
                self._sync_episode_count_fields(proj, ep_n, ep_sec=ep_sec, lock=False)
                proj["episode_count_locked"] = False
            if preserved_locks:
                chars = []
                for ch in preserved_locks.get("characters") or []:
                    refs = [
                        r
                        for r in (ch.get("ref_images") or [])
                        if str(r).startswith("locks/")
                        and (vroot / str(r)).is_file()
                    ]
                    ch2 = dict(ch)
                    ch2["ref_images"] = refs
                    ch2["ref_ready"] = bool(refs)
                    chars.append(ch2)
                locs = []
                for loc in preserved_locks.get("locations") or []:
                    loc2 = dict(loc)
                    for key in ("ref_image", "bg_image"):
                        rel = str(loc2.get(key) or "")
                        if rel and (not rel.startswith("locks/") or not (vroot / rel).is_file()):
                            loc2[key] = ""
                    locs.append(loc2)
                style = dict(preserved_locks.get("style") or {})
                proj["locks"] = {
                    **preserved_locks,
                    "characters": chars,
                    "locations": locs,
                    "style": style or (proj.get("locks") or {}).get("style") or {},
                }
                kept.append("locks.meta")
            else:
                proj["locks"] = {"characters": [], "locations": [], "style": {}}
            # 强制 LTX（与当前硬约束一致）
            prov = dict(proj.get("providers") or {})
            prov["video"] = "ltx"
            proj["providers"] = prov
            proj["status"] = "new"
            proj["phase"] = ""
            proj["purify"] = {}
            proj["screenplay"] = {}
            proj["crew_pack"] = {}
            proj["episode_ledger"] = {}
            proj["episodes"] = []
            proj["queue"] = []
            proj["queue_cursor"] = 0
            proj["generating_ep"] = 0
            proj["error"] = ""
            proj["bg_library"] = {}
            proj["library_selection"] = {}
            proj["cover"] = ""
            proj["cast_inventory"] = {}
            proj.pop("densify_progress", None)
            proj.pop("outline_confirmed", None)
            proj.pop("cover_gate", None)
            # style_locked already set from wipe modal / prev; never clear to live here
            dur = dict(proj.get("duration") or {})
            dur["confirmed"] = False
            proj["duration"] = dur
            proj["reviews"] = {
                "script": {"pass": None, "notes": "", "by": ""},
                "outline": {"pass": None, "notes": "", "by": ""},
                "look": {"pass": None, "notes": ""},
            }
            proj["wiped"] = {
                "plan": True,
                "episodes": True,
                "queue": True,
                "library": not bool(keep_library),
            }
            # 后台 densify/队列若晚到，凭 wipe_epoch 放弃回写（防仍 densifying/取消分片）
            proj["wipe_epoch"] = wipe_epoch
            proj["full_repurify_at"] = __import__("datetime").datetime.now(
                __import__("datetime").timezone.utc
            ).isoformat(timespec="seconds")
            proj.pop("purify_progress", None)
            proj["step_agents"] = []
            save_project(self._root(), proj)
            self._sync_novel_pointer(novel_id, proj)
            self._set_run(
                novel_id,
                status="idle",
                step="idle",
                message="视频素材已清空 · 回到首次提纯",
                progress=0,
                clip_id="",
                episode_index=0,
                error="",
                agent="",
                skill="",
            )
            runlog.log(
                f"🧹 全部重新提纯：删 {len(deleted)} 项 · ~{bytes_removed // 1024}KB · "
                f"规划/分镜成片/任务已清 · 库={'保留' if keep_library else '已清'}"
                + ("" if got_lock else " · 锁超时仍已落盘"),
                kind="video",
            )
            return {
                "ok": True,
                "novel_id": novel_id,
                "confirm": self.FULL_REPURIFY_CONFIRM,
                "deleted": deleted,
                "kept": kept,
                "bytes_removed": bytes_removed,
                "keep_library": bool(keep_library),
                "wiped": proj["wiped"],
                "lock_acquired": bool(got_lock),
                "project": proj,
                "next": "运行导演提纯 → 通过剧本 → 一键生成本集",
            }
        finally:
            if got_lock:
                lock.release()

    def arm_outline_purify(self, novel_id: str, *, message: str = "") -> dict:
        """全部重新提纯后立刻点亮 A·分集规划：清 wipe 挡板、status=purifying、进度归位。

        避免 UI 卡在 status=new + 假 ~8%；随后 run_director 会继续抬升 purify_progress.pct。
        """
        msg = (message or "").strip() or "A·分集规划启动…"
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            # 允许本轮 A 回写：去掉 wipe 挡板（wipe_epoch 仍挡迟到 densify/LTX）
            proj.pop("wiped", None)
            proj["status"] = "purifying"
            proj["phase"] = "outline"
            proj["error"] = ""
            proj["purify_progress"] = {
                "status": "running",
                "pct": 2,
                "stage": "start",
                "message": msg,
            }
            self._push_step_agent(
                proj, step="outline", agent="video_director", skill="video_director.md"
            )
            save_project(self._root(), proj)
            self._sync_novel_pointer(novel_id, proj)
            self._set_run(
                novel_id,
                status="running",
                step="outline",
                message=msg,
                progress=2,
                error="",
                agent="video_director",
                skill="video_director.md",
            )
            return proj

    @staticmethod
    def _sync_episode_count_fields(proj: dict, ep_n: int, *, ep_sec: int | None = None, lock: bool = True) -> None:
        """Write episode count everywhere UI/heal read; optionally lock against auto-heal."""
        ep_n = max(1, min(60, int(ep_n)))
        if ep_sec is None:
            ep_sec = int(proj.get("episode_sec") or (proj.get("duration") or {}).get("episode_sec") or 120)
        ep_sec = max(30, min(600, int(ep_sec)))
        total_sec = ep_n * ep_sec
        proj["episode_count"] = ep_n
        proj["episode_count_target"] = ep_n
        proj["episode_sec"] = ep_sec
        if lock:
            proj["episode_count_locked"] = True
        plan = dict(proj.get("episode_plan") or {})
        plan["episode_count"] = ep_n
        plan["episode_sec"] = ep_sec
        plan["total_sec"] = total_sec
        clip_sec = int(plan.get("clip_sec") or 10)
        plan["clips_per_episode"] = max(3, min(12, round(ep_sec / max(8, clip_sec))))
        if lock:
            plan["user_locked"] = True
            plan["source"] = plan.get("source") or "user"
        proj["episode_plan"] = plan
        purify = dict(proj.get("purify") or {})
        if purify or lock:
            purify["episode_count_suggest"] = ep_n
            purify["episode_count_target"] = ep_n
            proj["purify"] = purify
        dur = dict(proj.get("duration") or {})
        dur["episode_sec"] = ep_sec
        dur["total_sec"] = total_sec
        sug = dict(dur.get("suggest") or {})
        sug["episode_sec"] = ep_sec
        sug["episode_count"] = ep_n
        sug["total_sec_suggest"] = total_sec
        dur["suggest"] = sug
        proj["duration"] = dur
        sp = dict(proj.get("screenplay") or {})
        if sp:
            sp["episode_count"] = ep_n
            proj["screenplay"] = sp

    @staticmethod
    def _rebuild_episode_shells(proj: dict, ep_n: int, *, strict: bool | None = None) -> None:
        """Ensure episodes[] has exactly 1..ep_n shells when locked/strict; else may keep extras with clips."""
        ep_n = max(1, min(60, int(ep_n)))
        if strict is None:
            strict = bool(proj.get("episode_count_locked") or (proj.get("episode_plan") or {}).get("user_locked"))
        existing = {int(e.get("index") or 0): e for e in (proj.get("episodes") or [])}
        episodes = []
        for i in range(1, ep_n + 1):
            prev = existing.get(i) or {}
            episodes.append(
                {
                    **prev,
                    "index": i,
                    "title": prev.get("title") or f"第{i}集",
                    "clips": list(prev.get("clips") or []),
                    "status": prev.get("status") or ("ready" if prev.get("clips") else "planned"),
                    "assemble": prev.get("assemble") or "",
                }
            )
        if not strict:
            for idx, ep in existing.items():
                if idx > ep_n and (ep.get("clips") or []):
                    episodes.append(ep)
        episodes.sort(key=lambda e: int(e.get("index") or 0))
        proj["episodes"] = episodes
        # 锁定时 screenplay.episodes 也裁到 ep_n，避免 UI 从剧本侧读出多一集
        sp = dict(proj.get("screenplay") or {})
        if strict and sp:
            sp_eps = list(sp.get("episodes") or [])
            if sp_eps:
                sp["episodes"] = [e for e in sp_eps if 1 <= int(e.get("index") or 0) <= ep_n][:ep_n]
            sp["episode_count"] = ep_n
            proj["screenplay"] = sp

    @staticmethod
    def _heal_inflated_episode_count(proj: dict) -> bool:
        """Only align shells to locked/target count. Never shrink a user-locked plan."""
        eps = list(proj.get("episodes") or [])
        plan = dict(proj.get("episode_plan") or {})
        locked = bool(proj.get("episode_count_locked") or plan.get("user_locked"))
        locked_n = int(proj.get("episode_count_target") or plan.get("episode_count") or 0)
        # 用户锁定：只把列表张数对齐到锁定值（可补空壳），禁止偷偷改成有片数
        if locked and locked_n > 0:
            locked_n = max(1, min(60, locked_n))
            if len(eps) != locked_n:
                VideoPipeline._rebuild_episode_shells(proj, locked_n, strict=True)
                return True
            return False
        # 未锁定且无壳列表：不强行改 target（等用户保存规划）
        if not eps:
            return False
        return False

    def heal_stale_active_status(self, novel_id: str) -> bool:
        """When worker thread is dead, unstick purifying/densifying/crew left mid-run."""
        path = self._root() / "novels" / novel_id / "video" / "project.json"
        if not path.exists():
            return False
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            st = str(proj.get("status") or "")
            changed = False
            # 已 wipe 却被迟到 densify/队列写回 → 钉回 new
            # 注意：purifying + purify_progress.running 是「全部重新提纯」刚武装的 A，勿打回 new
            pp = proj.get("purify_progress") or {}
            armed_a = st == "purifying" and isinstance(pp, dict) and str(pp.get("status") or "") == "running"
            if proj.get("wiped") and st in {
                "purifying",
                "densifying",
                "crew",
                "queued",
                "running_queue",
                "generating",
            } and not armed_a:
                proj["status"] = "new"
                proj["phase"] = ""
                proj.pop("densify_progress", None)
                proj.pop("purify_progress", None)
                proj["queue"] = []
                proj["queue_cursor"] = 0
                proj["error"] = ""
                save_project(self._root(), proj)
                self._set_run(
                    novel_id,
                    status="idle",
                    step="idle",
                    message="视频素材已清空 · 回到首次提纯",
                    progress=0,
                    agent="",
                    skill="",
                    error="",
                )
                return True
            if st == "purifying":
                outline = proj.get("episode_outline") or proj.get("screenplay") or {}
                eps = outline.get("episodes") or []
                if eps:
                    proj["status"] = "awaiting_outline_review"
                    proj["phase"] = "outline_review"
                    proj["purify_progress"] = {
                        "status": "done",
                        "pct": 18,
                        "stage": "done",
                        "message": "分集规划完成 · 请确认大纲",
                    }
                    self._set_run(
                        novel_id,
                        status="idle",
                        step="awaiting_outline_review",
                        message="分集大纲已就绪（任务已结束），请确认后勾选解析集",
                        progress=18,
                    )
                else:
                    # 任务已死且无大纲：回到可重跑，进度归 0（勿留假 8%）
                    proj["status"] = "new"
                    proj["phase"] = "plan"
                    proj.pop("purify_progress", None)
                    self._set_run(
                        novel_id,
                        status="idle",
                        step="idle",
                        message="分集规划已中断，请打开确认弹框后重跑",
                        progress=0,
                    )
                changed = True
            elif st == "densifying":
                dp = dict(proj.get("densify_progress") or {})
                done_n = int(dp.get("done") or 0)
                if dp:
                    dp["status"] = "cancelled"
                    proj["densify_progress"] = dp
                # 已有分片进度则回到待确认设定，否则回可再勾选解析
                if done_n > 0 or str((proj.get("screenplay") or {}).get("phase") or "") in {
                    "densified",
                    "densifying",
                }:
                    proj["status"] = "awaiting_script_review"
                    proj["phase"] = "script_review"
                    msg = f"分片分析已中断 · 已完成 {done_n}/{int(dp.get('total') or 0)} · 可确认设定或重跑分片"
                    step = "awaiting_script_review"
                    prog = 28
                else:
                    proj["status"] = "awaiting_parse"
                    proj["phase"] = "awaiting_parse"
                    msg = "分片分析已中断，可重新勾选集再跑"
                    step = "awaiting_parse"
                    prog = 22
                # 中断时若仍无清单，补抽一次，避免定妆空白
                try:
                    locks0 = (proj.get("locks") or {}).get("characters") or []
                    if not locks0:
                        self.seed_cast_inventory(novel_id, proj=proj, save=False)
                except Exception:
                    pass
                self._set_run(
                    novel_id,
                    status="idle",
                    step=step,
                    message=msg,
                    progress=prog,
                )
                changed = True
            elif st in {"crew"}:
                # leave shells; mark ready-ish for UI if locks exist else awaiting confirm
                if (proj.get("locks") or {}).get("characters"):
                    proj["status"] = "ready"
                    proj["phase"] = "ready"
                    msg = "定妆任务已结束，可继续生成"
                    step = "ready"
                    prog = 40
                else:
                    proj["status"] = "awaiting_script_review"
                    proj["phase"] = "script_review"
                    msg = "设定确认任务已结束，请再确认"
                    step = "awaiting_script_review"
                    prog = 28
                self._set_run(novel_id, status="idle", step=step, message=msg, progress=prog)
                changed = True
            elif st in {"queued", "running_queue", "generating"}:
                q = proj.get("queue") or []
                cur = int(proj.get("queue_cursor") or 0)
                if cur >= len(q):
                    proj["status"] = "ready"
                    proj["phase"] = "ready"
                    self._set_run(
                        novel_id,
                        status="idle",
                        step="ready",
                        message="队列已空（任务进程不在）",
                        progress=40,
                        queue_remaining=0,
                    )
                    changed = True
            if changed:
                save_project(self._root(), proj)
                self._sync_novel_pointer(novel_id, proj)
            return changed

    @staticmethod
    def _heal_ready_status(proj: dict) -> bool:
        """If crew/confirm was interrupted but episode shells already exist → ready/queued."""
        st = proj.get("status") or ""
        eps = proj.get("episodes") or []
        clip_n = sum(len(e.get("clips") or []) for e in eps)
        if st != "crew" or clip_n <= 0:
            return False
        q = proj.get("queue") or []
        if q:
            proj["status"] = "queued"
            proj["phase"] = "queue"
        else:
            proj["status"] = "ready"
            proj["phase"] = "episodes"
            for e in eps:
                if not e.get("assemble") and e.get("status") in {None, "", "queued", "generating", "crew"}:
                    e["status"] = "ready"
        return True

    def _heal_clip_assets_from_disk(self, proj: dict, novel_id: str) -> bool:
        """磁盘资产 → project status/assets 同步（避免步骤条勾完但 0/N、队列仍 render）。"""
        root = video_dir(self._root(), novel_id)
        rank = {
            "": 0,
            "planned": 0,
            "ready": 1,
            "requeued": 1,
            "storyboarded": 2,
            "voiced": 3,
            "tts_approved": 3,
            "rendered": 4,
            "approved": 5,
            "assembled": 6,
            "done": 6,
        }
        changed = False
        for ep in proj.get("episodes") or []:
            epi = int(ep.get("index") or 0)
            if epi <= 0:
                continue
            filmed = 0
            clips = ep.get("clips") or []
            # 重生/成片进行中：禁止用磁盘旧合集/旧 mp4 把状态勾回 assembled/approved
            ep_busy = str(ep.get("status") or "") in {
                "generating",
                "requeued_episode",
                "queued",
            } or (
                int(proj.get("generating_ep") or 0) == int(epi)
                and str(proj.get("status") or "") in {"queued", "running_queue"}
            )
            for cl in clips:
                cid = str(cl.get("id") or "")
                if not cid:
                    continue
                folder = clip_dir(self._root(), novel_id, epi, cid)
                assets = cl.setdefault("assets", {})
                st = str(cl.get("status") or "")
                # 暂停/驳回态不自动升级，避免掩盖人工闸
                paused = st in {
                    "face_paused",
                    "review_paused",
                    "image_rejected",
                    "tts_rejected",
                    "clip_rejected",
                    "episode_paused",
                }
                # 已入队重跑：勿被磁盘旧 clip.mp4 升回 rendered/approved（假通过）
                reworking = ep_busy or st in {"queued", "requeued", "requeued_review", "requeued_face"}

                sb = folder / "storyboard.png"
                if sb.is_file():
                    rel = str(sb.relative_to(root))
                    if assets.get("storyboard") != rel:
                        assets["storyboard"] = rel
                        changed = True
                    if not paused and not reworking and rank.get(st, 0) < rank["storyboarded"]:
                        cl["status"] = "storyboarded"
                        st = "storyboarded"
                        changed = True

                voice = folder / "voice.wav"
                if voice.is_file() and voice.stat().st_size > 44:
                    rel_v = str(voice.relative_to(root))
                    if assets.get("tts") != rel_v:
                        assets["tts"] = rel_v
                        changed = True
                    if not paused and not reworking and rank.get(st, 0) < rank["tts_approved"]:
                        cl["status"] = "tts_approved"
                        st = "tts_approved"
                        changed = True

                mp4 = folder / "clip.mp4"
                if mp4.is_file() and mp4.stat().st_size > 1024:
                    rel = str(mp4.relative_to(root))
                    if assets.get("clip") != rel:
                        assets["clip"] = rel
                        changed = True
                    # 旁路 clip.json：kenburns/占位不可当真成片升 status
                    side = load_clip_side_meta(mp4)
                    if side and not assets.get("render_meta"):
                        assets["render_meta"] = side
                        changed = True
                    banned, why = is_banned_assemble_clip(cl, clip_json=side)
                    if banned:
                        if not cl.get("needs_rerender") or st in {
                            "approved",
                            "assembled",
                            "done",
                            "rendered",
                        }:
                            mark_needs_rerender(cl, reason=why or "banned_clip", meta=assets.get("render_meta"))
                            st = str(cl.get("status") or st)
                            changed = True
                    else:
                        filmed += 1
                        if not paused and not reworking and rank.get(st, 0) < rank["rendered"]:
                            cl["status"] = "rendered"
                            st = "rendered"
                            changed = True
                elif assets.get("clip"):
                    # 状态写了成片但磁盘无 MP4 → 清掉，避免假成片
                    assets.pop("clip", None)
                    assets.pop("render_meta", None)
                    if st in {"rendered", "approved", "assembled", "done"} and not paused:
                        cl["status"] = "storyboarded" if (folder / "storyboard.png").is_file() else "ready"
                        changed = True
                    changed = True

                bg = folder / "bg.png"
                if bg.is_file():
                    rel_bg = str(bg.relative_to(root))
                    if assets.get("bg_file") != rel_bg:
                        assets["bg_file"] = rel_bg
                        changed = True

            ep_mp4 = root / "episodes" / f"E{epi:02d}" / "episode.mp4"
            if ep_busy:
                if ep.get("assemble"):
                    ep["assemble"] = ""
                    changed = True
                if str(ep.get("status") or "") in {"assembled", "approved", "done"}:
                    ep["status"] = "generating"
                    changed = True
            elif (
                ep_mp4.is_file()
                and ep_mp4.stat().st_size > 1024
                and clips
                and filmed >= len(clips)
            ):
                rel_ep = str(ep_mp4.relative_to(root))
                if ep.get("assemble") != rel_ep:
                    ep["assemble"] = rel_ep
                    changed = True
                if ep.get("status") in {None, "", "ready", "planned"}:
                    ep["status"] = "assembled"
                    changed = True
            elif ep.get("assemble") and not (root / str(ep.get("assemble"))).is_file():
                ep["assemble"] = ""
                changed = True
        return changed

    def _sync_novel_pointer(self, novel_id: str, proj: dict) -> None:
        novel = self.store.load_novel(novel_id)
        meta = dict(novel.get("meta") or {})
        meta["video"] = {
            "has_project": True,
            "cover": proj.get("cover") or "",
            "status": proj.get("status"),
            "updated_at": proj.get("updated_at"),
            "episodes": len(proj.get("episodes") or []),
            "clips_done": progress_snapshot(proj).get("clips_done"),
        }
        novel["meta"] = meta
        self.store.save_novel(novel)

    def _push_step_agent(self, proj: dict, *, step: str, agent: str, skill: str) -> None:
        trail = list(proj.get("step_agents") or [])
        trail.append({"step": step, "agent": agent, "skill": skill})
        proj["step_agents"] = trail[-48:]

    def run_director(
        self,
        novel_id: str,
        *,
        episode_count: int | None = None,
        episode_sec: int | None = None,
        clip_sec: int | None = None,
        note: str = "",
        parse_episodes: list[int] | None = None,
    ) -> dict:
        """阶段 A：编剧+导演规划分集大纲（不要求 parse；拆片在 densify_parse）。"""
        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            proj = self.create_or_open(novel_id)
            runlog.bind(novel_id)
            director_note = (note or "").strip()
            # 阶段 A 不强制 parse；若传入则仅预存，供阶段 B 默认勾选
            parse_eps = sorted(
                {
                    int(x)
                    for x in (parse_episodes or proj.get("parse_episodes") or [])
                    if int(x) > 0
                }
            )
            user_ep = episode_count if episode_count is not None else proj.get("episode_count_target")
            if parse_eps and (user_ep is None or int(user_ep) < max(parse_eps)):
                user_ep = max(parse_eps)
            plan = crew_mod.compute_episode_plan(
                novel,
                episode_count=user_ep,
                episode_sec=episode_sec or proj.get("episode_sec"),
                clip_sec=clip_sec,
            )
            if parse_eps:
                proj["parse_episodes"] = parse_eps
                rend = dict(proj.get("render") or {})
                rend["parse_episodes"] = parse_eps
                proj["render"] = rend
            tip = f" · 意见：{director_note[:80]}" if director_note else ""
            runlog.log(
                f"📜 阶段A·编剧/导演：规划 {plan['episode_count']} 集 × {plan['episode_sec']}s{tip}",
                kind="video",
            )
            # 新开 A：清 wipe 残留标记，允许进度回写
            proj.pop("wiped", None)
            proj["status"] = "purifying"
            proj["phase"] = "outline"
            proj["purify_progress"] = {
                "status": "running",
                "pct": 5,
                "stage": "plan",
                "message": f"分集规划 · {plan['episode_count']}集×{plan['episode_sec']}s",
            }
            self._sync_episode_count_fields(
                proj, int(plan["episode_count"]), ep_sec=int(plan["episode_sec"]), lock=True
            )
            proj["episode_plan"] = {**(proj.get("episode_plan") or {}), **plan, "user_locked": True}
            if director_note:
                proj["director_note"] = director_note
            save_project(self._root(), proj)
            self._set_run(
                novel_id,
                status="running",
                step="outline",
                message=f"分集规划 · {plan['episode_count']}集×{plan['episode_sec']}s",
                progress=5,
                agent="video_director",
                skill="video_director.md",
            )

            # 导演 Agent：场次线索 / ledger（video_director skill）
            runlog.log("🎬 导演 Agent（video_director）：场次与分集线索", kind="video")
            proj["purify_progress"] = {
                "status": "running",
                "pct": 8,
                "stage": "director",
                "message": "导演规划场次线索…",
            }
            save_project(self._root(), proj)
            self._set_run(
                novel_id,
                status="running",
                step="outline",
                message="分集规划 · 导演场次线索…",
                progress=8,
                agent="video_director",
                skill="video_director.md",
            )
            purify = crew_mod.director_purify(
                self._crew(),
                novel,
                episode_target=plan["episode_count"],
                episode_sec=plan["episode_sec"],
                clip_sec=plan["clip_sec"],
                note=director_note,
            )
            if director_note:
                purify["director_note"] = director_note
            self._push_step_agent(
                proj, step="outline_director", agent="video_director", skill="video_director.md"
            )
            proj["purify"] = purify
            proj["episode_ledger"] = purify.get("episode_ledger") or crew_mod.build_episode_ledger(
                novel, plan
            )
            ep_n = max(1, min(60, int(plan["episode_count"])))
            ep_sec = int(plan["episode_sec"])
            purify["episode_count_suggest"] = ep_n
            purify["episode_count_target"] = ep_n

            # 编剧 Agent：分集大纲（video_screenwriter skill）— 不含拆片
            runlog.log("✍ 编剧 Agent（video_screenwriter）：分集标题/内容纲要", kind="video")
            proj["purify_progress"] = {
                "status": "running",
                "pct": 12,
                "stage": "screenwriter",
                "message": "编剧撰写分集大纲…",
            }
            save_project(self._root(), proj)
            self._set_run(
                novel_id,
                status="running",
                step="outline",
                message="分集规划 · 编剧大纲…",
                progress=12,
                agent="video_screenwriter",
                skill="video_screenwriter.md",
            )
            outline = crew_mod.build_episode_outline(
                novel,
                plan=plan,
                ledger=proj.get("episode_ledger"),
                purify=purify,
            )
            outline = crew_mod.enrich_episode_outline(
                self._crew(), outline, novel=novel, note=director_note
            )
            self._push_step_agent(
                proj,
                step="outline_screenwriter",
                agent="video_screenwriter",
                skill="video_screenwriter.md",
            )
            # 阶段 A 产物：大纲进 screenplay（phase=outline），不写 dense clips
            proj["episode_outline"] = outline
            proj["screenplay"] = outline
            proj["purify"] = purify
            dur = purify.get("duration") or {}
            total_sec = ep_n * ep_sec
            proj["duration"] = {
                "status": "suggested",
                "total_sec": total_sec,
                "episode_sec": ep_sec,
                "clip_sec": plan["clip_sec"],
                "clips_per_episode": plan["clips_per_episode"],
                "suggest": {
                    **(dur if isinstance(dur, dict) else {}),
                    "total_sec_suggest": total_sec,
                    "episode_count": ep_n,
                },
                "confirmed": False,
            }
            self._sync_episode_count_fields(proj, ep_n, ep_sec=ep_sec, lock=True)
            self._rebuild_episode_shells(proj, ep_n)
            proj["status"] = "awaiting_outline_review"
            proj["phase"] = "outline_review"
            save_project(self._root(), proj)

            # 市场/用户向校验
            runlog.log("📊 大纲市场校验（outline_market_review）", kind="video")
            proj["purify_progress"] = {
                "status": "running",
                "pct": 15,
                "stage": "market",
                "message": "大纲市场校验…",
            }
            save_project(self._root(), proj)
            self._set_run(
                novel_id,
                status="running",
                step="outline",
                message="分集规划 · 市场校验…",
                progress=15,
                agent="video_review",
                skill="video_review.md",
            )
            market = crew_mod.outline_market_review(self._crew(), outline, novel=novel)
            self._push_step_agent(
                proj, step="outline_market", agent="video_review", skill="video_review.md"
            )
            proj.setdefault("reviews", {})
            proj["reviews"]["outline"] = {
                "pass": market.get("pass"),
                "notes": market.get("notes") or "",
                "score": market.get("score"),
                "market_fit": market.get("market_fit") or "",
                "by": "outline_market_review",
                "raw": market,
            }
            # 兼容旧 UI：script 审暂记为大纲审
            proj["reviews"]["script"] = {
                "pass": market.get("pass"),
                "notes": market.get("notes") or "",
                "by": "outline_market_review",
                "raw": market,
            }
            proj["purify_progress"] = {
                "status": "done",
                "pct": 18,
                "stage": "done",
                "message": "分集规划完成 · 请确认大纲",
            }
            save_project(self._root(), proj)
            runlog.log(
                f"阶段A完成：{ep_n} 集大纲 · 场次线索 "
                f"{len(purify.get('scenes') or purify.get('beats') or [])} · "
                f"市场审={'过' if market.get('pass') else '驳'} · 下一步勾选解析集→分片",
                kind="video",
            )
            self._sync_novel_pointer(novel_id, proj)
            self._set_run(
                novel_id,
                status="idle",
                step="awaiting_outline_review",
                message="请确认分集大纲，再勾选解析集做分片",
                progress=18,
            )
            return proj

    def confirm_outline(
        self,
        novel_id: str,
        *,
        accepted: bool = True,
        notes: str = "",
    ) -> dict:
        """确认阶段 A 大纲 → 进入可分片状态。"""
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            runlog.bind(novel_id)
            if not accepted:
                proj["status"] = "purifying"
                proj["phase"] = "outline"
                rev = dict((proj.get("reviews") or {}).get("outline") or {})
                rev["pass"] = False
                rev["notes"] = notes or "人驳回大纲，请重跑分集规划"
                proj.setdefault("reviews", {})["outline"] = rev
                save_project(self._root(), proj)
                return proj
            outline = proj.get("episode_outline") or proj.get("screenplay") or {}
            if not (outline.get("episodes") or []):
                raise RuntimeError("尚无分集大纲，请先运行分集规划")
            proj["outline_confirmed"] = True
            proj["status"] = "awaiting_parse"
            proj["phase"] = "awaiting_parse"
            rev = dict((proj.get("reviews") or {}).get("outline") or {})
            rev["pass"] = True
            if notes:
                rev["notes"] = notes
            proj.setdefault("reviews", {})["outline"] = rev
            # A 冻结即抽角色+场景清单（不必等 B 分片）；定妆可与 B 并行
            try:
                self.seed_cast_inventory(novel_id, proj=proj, save=False)
            except Exception as exc:
                runlog.log(f"大纲冻结抽清单失败（可稍后确认设定补）：{exc}", kind="warn")
            self._push_step_agent(
                proj, step="confirm_outline", agent="human", skill="purify-two-phase"
            )
            save_project(self._root(), proj)
            inv = proj.get("cast_inventory") or {}
            n_ch = len(inv.get("characters") or (proj.get("locks") or {}).get("characters") or [])
            n_loc = len(inv.get("locations") or (proj.get("locks") or {}).get("locations") or [])
            runlog.log(
                f"人确认分集大纲 · 清单 {n_ch} 角色 / {n_loc} 场景 · 定妆 Agent + 全套开画",
                kind="video",
            )
            self._set_run(
                novel_id,
                status="idle",
                step="awaiting_parse",
                message=f"大纲已冻结 · {n_ch}角/{n_loc}景 · 定妆 Agent 开画中",
                progress=22,
                agent="video_cast",
                skill="video_cast.md",
            )
            # 提纯/冻结完：定妆 Agent（video_cast）→ 全书清单 → 全套 packs/场景
            try:
                self.write_visual_checklist(novel_id, proj=proj)
            except Exception as exc:
                runlog.log(f"冻结后写视觉清单失败：{exc}", kind="warn")
            # 后台跑 ensure_outline_visuals（内含 video_cast Agent/Skill + 全套入队）
            self._kick_auto_cast_scene_flux(novel_id, inline=False)
            return proj

    def densify_parse(
        self,
        novel_id: str,
        *,
        parse_episodes: list[int] | None = None,
        note: str = "",
        clip_sec: float | None = None,
    ) -> dict:
        """阶段 B：切片 Agent 对勾选集 densify → awaiting_script_review。

        硬门禁：提纯确认后必须先齐「全套定妆 + 全场景 BG」，缺图则阻断分片/分镜。
        """
        # --- 闸门 0（不持 densify 长锁）：抽清单 → 生成 → 仍缺则硬阻断 ---
        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            proj = load_project(self._root(), novel_id)
            runlog.bind(novel_id)
            parse_eps = sorted(
                {
                    int(x)
                    for x in (parse_episodes or proj.get("parse_episodes") or [])
                    if int(x) > 0
                }
            )
            if not parse_eps:
                raise RuntimeError("请先勾选解析范围（至少 1 集）再做分片分析")
            outline = proj.get("episode_outline") or proj.get("screenplay") or {}
            if not (outline.get("episodes") or []):
                raise RuntimeError("尚无分集大纲，请先运行分集规划")
            if not proj.get("outline_confirmed"):
                proj["outline_confirmed"] = True
            try:
                self.seed_cast_inventory(novel_id, proj=proj, save=False)
            except Exception as exc:
                runlog.log(f"分片启动抽清单失败：{exc}", kind="warn")
            save_project(self._root(), proj)

        try:
            self.ensure_pre_storyboard_visuals(
                novel_id, wait=True, scenes=True, timeout_sec=1800
            )
        except Exception as exc:
            runlog.log(f"分片前开画失败：{exc}", kind="warn")
        gaps = self.required_visual_gaps(novel_id)
        if gaps.get("cast") or gaps.get("scenes"):
            raise RuntimeError(
                "分片分析已阻断：提纯后须先生成全套定妆（face/全身/侧面/服装）与全部场景底图。"
                f" 缺定妆 {gaps.get('cast') or []}；缺场景 {gaps.get('scenes') or []}。"
                "请到定妆页补全或重试「补全缺失」后再解析。"
            )

        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            proj = load_project(self._root(), novel_id)
            runlog.bind(novel_id)
            outline = proj.get("episode_outline") or proj.get("screenplay") or {}
            plan = dict(proj.get("episode_plan") or {})
            ep_sec = int(proj.get("episode_sec") or plan.get("episode_sec") or 120)
            # 解析弹框 / 重新解析本集：每片秒数写入规划（与 normalize_clip_sec 约 8–12 对齐）
            if clip_sec is not None:
                try:
                    clip_sec_n = max(1, min(12, int(round(float(clip_sec)))))
                except (TypeError, ValueError):
                    clip_sec_n = 10
            else:
                try:
                    clip_sec_n = int(
                        plan.get("clip_sec")
                        or (proj.get("duration") or {}).get("clip_sec")
                        or (proj.get("duration") or {}).get("clip_sec_default")
                        or 10
                    )
                except (TypeError, ValueError):
                    clip_sec_n = 10
                clip_sec_n = max(1, min(12, clip_sec_n))
            plan["clip_sec"] = clip_sec_n
            plan["clips_per_episode"] = max(
                2, int(round(ep_sec / max(3, clip_sec_n)))
            )
            proj["episode_plan"] = plan
            dur = dict(proj.get("duration") or {})
            dur["clip_sec"] = clip_sec_n
            dur["clip_sec_default"] = clip_sec_n
            proj["duration"] = dur
            clip_sec = clip_sec_n
            clips_hint = int(plan.get("clips_per_episode") or max(2, round(ep_sec / max(3, clip_sec))))

            proj["parse_episodes"] = parse_eps
            rend = dict(proj.get("render") or {})
            rend["parse_episodes"] = parse_eps
            proj["render"] = rend
            proj["status"] = "densifying"
            proj["phase"] = "slice"

            def _ep_clip_n(ep: dict) -> int:
                n = sum(
                    len(s.get("clips") or [])
                    for s in (ep.get("scenes") or [])
                )
                return int(n or ep.get("clip_count") or 0)

            by_outline = {
                int(e.get("index") or 0): e for e in (outline.get("episodes") or []) if e
            }
            densify_rows = []
            for ei in parse_eps:
                oi = by_outline.get(ei) or {}
                densify_rows.append(
                    {
                        "index": ei,
                        "title": oi.get("title") or f"第{ei}集",
                        "state": "pending",
                        "clip_count": 0,
                        "summary": str(oi.get("outline_text") or oi.get("goal") or "")[:240],
                    }
                )
            densify_progress = {
                "status": "running",
                "total": len(parse_eps),
                "done": 0,
                "current": parse_eps[0] if parse_eps else 0,
                "current_title": (densify_rows[0]["title"] if densify_rows else ""),
                "episodes": densify_rows,
            }
            wipe0 = float(proj.get("wipe_epoch") or self.wipe_epoch_of(novel_id) or 0)
            proj["densify_progress"] = densify_progress
            self._set_run(
                novel_id,
                status="running",
                step="slice",
                message=f"分片分析 · 正在解析第{parse_eps[0]}集 · 已完成 0/{len(parse_eps)}",
                progress=25,
                agent="video_slice",
                skill="video_slice.md",
            )
            save_project(self._root(), proj)
            runlog.log(
                f"✂ 切片 Agent（video_slice）：解析集 {parse_eps}",
                kind="video",
            )
            self._push_step_agent(
                proj, step="slice", agent="video_slice", skill="video_slice.md"
            )

            # 以大纲为底；若仍是 outline，先用 director scenes 建薄剧本再 densify
            screenplay = dict(outline)
            if screenplay.get("phase") == "outline" or screenplay.get("format") == "video_episode_outline":
                purify = proj.get("purify") or {}
                base = crew_mod.build_screenplay(
                    purify,
                    plan=plan,
                    ledger=proj.get("episode_ledger"),
                    novel=novel,
                )
                # 保留大纲标题/目标/钩子/大纲文
                for ep in base.get("episodes") or []:
                    oi = by_outline.get(int(ep.get("index") or 0)) or {}
                    if oi.get("title"):
                        ep["title"] = oi["title"]
                    if oi.get("goal"):
                        ep["goal"] = oi["goal"]
                    if oi.get("hook"):
                        ep["hook"] = oi["hook"]
                    if oi.get("outline_text"):
                        ep["outline_text"] = oi["outline_text"]
                screenplay = base

            densified_eps = []
            want = set(parse_eps)
            row_by = {int(r["index"]): r for r in densify_rows}
            from app.jobctl import CONTROL, StopJob

            for ep in screenplay.get("episodes") or []:
                ei = int(ep.get("index") or 0)
                if ei not in want:
                    densified_eps.append(ep)
                    continue
                CONTROL.wait_while_paused(novel_id)
                if self._stale_after_wipe(novel_id, wipe0):
                    raise StopJob("已删除视频态，中止分片")
                if CONTROL.should_stop(novel_id):
                    # 顶栏删除会 request_stop：勿回写「取消分片」覆盖已清空的 new
                    if self._stale_after_wipe(novel_id, wipe0):
                        raise StopJob("已删除视频态，中止分片")
                    try:
                        cur = load_project(self._root(), novel_id)
                    except FileNotFoundError:
                        cur = {}
                    if cur.get("status") == "new" and cur.get("wiped"):
                        raise StopJob("已删除视频态，中止分片")
                    densify_progress["status"] = "cancelled"
                    densify_progress["current"] = ei
                    proj["densify_progress"] = densify_progress
                    proj["status"] = "awaiting_parse"
                    proj["phase"] = "awaiting_parse"
                    save_project(self._root(), proj)
                    self._set_run(
                        novel_id,
                        status="idle",
                        step="awaiting_parse",
                        message=f"分片已取消 · 完成 {densify_progress['done']}/{densify_progress['total']}",
                        progress=22,
                    )
                    raise StopJob(f"分片分析已取消（停在第{ei}集）")
                row = row_by.get(ei) or {"index": ei, "title": ep.get("title") or f"第{ei}集"}
                row["state"] = "running"
                densify_progress["current"] = ei
                densify_progress["current_title"] = row.get("title") or ""
                densify_progress["episodes"] = densify_rows
                proj["densify_progress"] = densify_progress
                # 中途落盘，供轮询「正在解析第X集」
                save_project(self._root(), proj)
                self._set_run(
                    novel_id,
                    status="running",
                    step="slice",
                    message=(
                        f"正在解析第{ei}集 · 已完成 "
                        f"{densify_progress['done']}/{densify_progress['total']}"
                    ),
                    progress=min(
                        27,
                        25
                        + int(
                            2
                            * densify_progress["done"]
                            / max(1, densify_progress["total"])
                        ),
                    ),
                    agent="video_slice",
                    skill="video_slice.md",
                )
                runlog.log(f"切片·第{ei}集 densify…", kind="video")
                dense = crew_mod.densify_screenplay_episode(
                    ep,
                    clips_target=clips_hint,
                    clip_sec=clip_sec,
                    episode_sec=ep_sec,
                    crew=self._crew(),
                    note=note or proj.get("director_note") or "",
                    locks=dict(proj.get("locks") or {}),
                )
                dense["phase"] = "densified"
                dense["agent"] = "video_slice"
                dense["skill"] = "video_slice.md"
                dense["clip_sec"] = clip_sec
                dense["target_sec"] = dense.get("target_sec") or ep_sec
                # 各片默认片长跟本次 densify 的 clip_sec（集详情默认同源）
                for sc in dense.get("scenes") or []:
                    for cl in sc.get("clips") or []:
                        try:
                            prev = float(cl.get("target_sec") or 0)
                        except (TypeError, ValueError):
                            prev = 0.0
                        if prev <= 0 or prev > 5:
                            cl["target_sec"] = float(clip_sec)
                # 生图 Prompt：禁空壳；默认中文主体/动作/环境；分片自动绑角色/场景
                try:
                    from app.video.flux_prompt import fill_episode_flux_prompts

                    from app.video.render_spec import project_style_label as _ps_label

                    locks = dict(proj.get("locks") or {})
                    style_suf = str(((locks.get("style") or {}).get("style_suffix") or "")).strip()
                    dense = fill_episode_flux_prompts(
                        dense,
                        locks=locks,
                        style_label=_ps_label(proj),
                        style_suffix=style_suf,
                        refill_shells=True,
                    )
                except Exception:
                    pass
                # densify: stamp face_id + wardrobe_id on every clip (Face+wardrobe dual bind)
                try:
                    from app.video.cast_pack import stamp_shot_dual_ids

                    vroot_stamp = video_dir(self._root(), novel_id)
                    locks_stamp = dict(proj.get("locks") or {})
                    for sc in dense.get("scenes") or []:
                        for cl in sc.get("clips") or []:
                            sh = dict(cl.get("shot") or cl)
                            sh.setdefault("cast", cl.get("cast") or sc.get("cast") or [])
                            sh["episode"] = ei
                            stamped = stamp_shot_dual_ids(
                                sh, locks_stamp, episode_index=ei, vroot=vroot_stamp
                            )
                            cl["face_id"] = stamped.get("face_id") or cl.get("face_id")
                            cl["wardrobe_id"] = stamped.get("wardrobe_id") or ""
                            if stamped.get("wardrobe_ref"):
                                cl["wardrobe_ref"] = stamped["wardrobe_ref"]
                            if isinstance(cl.get("shot"), dict):
                                cl["shot"].update(
                                    {
                                        k: stamped[k]
                                        for k in (
                                            "face_id",
                                            "wardrobe_id",
                                            "wardrobe_ref",
                                            "wardrobe_label",
                                        )
                                        if stamped.get(k)
                                    }
                                )
                            else:
                                cl["shot"] = stamped
                except Exception as exc:
                    runlog.log(f"densify wardrobe_id 标记失败：{exc}", kind="warn")
                if not str(dense.get("script_text") or "").strip():
                    dense["script_text"] = crew_mod.format_episode_script_text(dense)
                clip_n = _ep_clip_n(dense)
                dense["clip_count"] = clip_n
                densified_eps.append(dense)
                row["state"] = "done"
                row["clip_count"] = clip_n
                row["title"] = dense.get("title") or row.get("title") or f"第{ei}集"
                densify_progress["done"] = sum(
                    1 for r in densify_rows if r.get("state") == "done"
                )
                densify_progress["episodes"] = densify_rows
                # 边 densify 边写回 screenplay，便于「查看切片」
                by_mid = {
                    int(e.get("index") or 0): e for e in (screenplay.get("episodes") or []) if e
                }
                for de in densified_eps:
                    by_mid[int(de.get("index") or 0)] = de
                mid_sp = dict(screenplay)
                mid_sp["episodes"] = [by_mid[k] for k in sorted(by_mid) if k > 0]
                mid_sp["phase"] = "densifying"
                mid_sp["format"] = "video_screenplay"
                mid_sp["clip_count"] = sum(
                    _ep_clip_n(e) for e in densified_eps if int(e.get("index") or 0) in want
                )
                mid_sp["parse_episodes"] = parse_eps
                proj["screenplay"] = mid_sp
                proj["densify_progress"] = densify_progress
                save_project(self._root(), proj)

            screenplay["episodes"] = densified_eps
            screenplay["format"] = "video_screenplay"
            screenplay["phase"] = "densified"
            screenplay["clip_count"] = sum(_ep_clip_n(e) for e in densified_eps)
            screenplay["parse_episodes"] = parse_eps
            proj["screenplay"] = screenplay
            # 同步 purify scenes 为 densify 后的场（供确认后 crew）
            purify = dict(proj.get("purify") or {})
            new_scenes = []
            for e in densified_eps:
                ei = int(e.get("index") or 0)
                if ei not in want:
                    continue
                for sc in e.get("scenes") or []:
                    row = dict(sc)
                    row["episode"] = ei
                    new_scenes.append(row)
            if new_scenes:
                purify["scenes"] = new_scenes
                proj["purify"] = purify
            densify_progress["status"] = "done"
            densify_progress["current"] = 0
            densify_progress["done"] = densify_progress["total"]
            densify_progress["episodes"] = densify_rows
            proj["densify_progress"] = densify_progress
            proj["status"] = "awaiting_script_review"
            proj["phase"] = "script_review"
            save_project(self._root(), proj)
            review = crew_mod.script_review(self._crew(), purify)
            proj.setdefault("reviews", {})["script"] = {
                "pass": review.get("pass"),
                "notes": review.get("notes") or "",
                "by": "script_reviewer",
                "raw": review,
            }
            save_project(self._root(), proj)
            runlog.log(
                f"阶段B完成：解析 {parse_eps} · 片数 {screenplay.get('clip_count') or 0} · "
                f"AI审={'过' if review.get('pass') else '驳'} · 自动补定妆/场景开画",
                kind="video",
            )
            self._sync_novel_pointer(novel_id, proj)
            self._set_run(
                novel_id,
                status="idle",
                step="awaiting_script_review",
                message="分片完成 · 定妆/场景已自动开画 · 可确认设定",
                progress=28,
            )
            # 分片剧本落盘：抽具名角色 + 全套定妆/场景，齐了再给下游分镜用
            try:
                self.ensure_pre_storyboard_visuals(
                    novel_id, wait=True, scenes=True, timeout_sec=1200
                )
            except Exception as exc:
                runlog.log(f"分片后补齐定妆/场景失败：{exc}", kind="warn")
                self._kick_auto_cast_scene_flux(novel_id, inline=True, scenes=True)
            return proj

    def confirm_script(
        self,
        novel_id: str,
        *,
        accepted: bool = True,
        total_sec: int | None = None,
        episode_count: int | None = None,
        aspect: str | None = None,
        resolution: str | None = None,
        style: str | None = None,
        video_kind: str | None = None,
        portrait_mode: str | None = None,
        parse_episodes: list[int] | None = None,
        notes: str = "",
    ) -> dict:
        from app.video.render_spec import apply_confirm_to_project

        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            if not accepted:
                proj["status"] = "purifying"
                proj["duration"]["confirmed"] = False
                proj["reviews"]["script"]["pass"] = False
                proj["reviews"]["script"]["notes"] = notes or "人驳回，请导演重跑"
                save_project(self._root(), proj)
                return proj
            # 严格用请求集数（用户填写）；无则沿用已锁 target
            ep_n = max(
                1,
                min(
                    60,
                    int(
                        episode_count
                        if episode_count is not None
                        else (proj.get("episode_count_target") or proj.get("episode_count") or 1)
                    ),
                ),
            )
            ep_sec = int(proj.get("episode_sec") or (proj.get("duration") or {}).get("episode_sec") or 120)
            # 若 confirm 带了 total_sec 且与集数不符，优先从 total 反推每集秒（前端传 epN×epMin×60）
            if total_sec and ep_n > 0:
                derived = max(30, min(600, int(round(int(total_sec) / ep_n))))
                if abs(derived - ep_sec) > 5:
                    ep_sec = derived
            # 总时长强制 = 集数 × 每集秒
            computed_total = ep_n * ep_sec
            if total_sec and abs(int(total_sec) - computed_total) > 5:
                runlog.log(
                    f"总时长以集数×每集为准：{ep_n}×{ep_sec}s={computed_total}s（传入 {total_sec}s）",
                    kind="video",
                )
            self._sync_episode_count_fields(proj, ep_n, ep_sec=ep_sec, lock=True)
            self._rebuild_episode_shells(proj, ep_n)
            proj.setdefault("duration", {})
            proj["duration"]["confirmed"] = True
            proj["duration"]["status"] = "confirmed"
            proj["reviews"]["script"]["pass"] = True
            if notes:
                proj["reviews"]["script"]["notes"] = notes
            apply_confirm_to_project(
                proj,
                episode_count=ep_n,
                total_sec=computed_total,
                aspect=aspect,
                resolution=resolution,
                style=style,
                video_kind=video_kind,
                portrait_mode=portrait_mode,
                parse_episodes=parse_episodes,
            )
            # apply_confirm 可能只写 count；再次锁定并同步 purify/plan
            self._sync_episode_count_fields(proj, ep_n, ep_sec=ep_sec, lock=True)
            # 确认设定也补清单（若 A 冻结未写入）
            try:
                self.seed_cast_inventory(novel_id, proj=proj, save=False)
            except Exception as exc:
                runlog.log(f"确认设定抽清单失败：{exc}", kind="warn")
            render = proj.get("render") or {}
            proj["status"] = "crew"
            proj["phase"] = "crew_pack"
            save_project(self._root(), proj)
            runlog.log(
                f"人确认 · {proj['duration']['total_sec']}s · {proj.get('episode_count')}集 · "
                f"{render.get('aspect')} {render.get('resolution')} · "
                f"{render.get('style_label')}/{render.get('video_kind_label')}",
                kind="video",
            )
            self._set_run(
                novel_id,
                status="running",
                step="crew_pack",
                message="剧组：先齐定妆/场景再分镜",
                progress=30,
            )
            # 确认设定后、crew/分镜前：强制抽齐具名角色并生成全套资产
            try:
                self.ensure_pre_storyboard_visuals(
                    novel_id, wait=True, scenes=True, timeout_sec=1200
                )
            except Exception as exc:
                runlog.log(f"确认设定后补齐定妆/场景失败：{exc}", kind="warn")
            return self._run_crew_and_queue(novel_id)

    def _run_crew_and_queue(self, novel_id: str) -> dict:
        from app.video.novel_cast import ref_prompt_for_character
        from app.video.render_spec import compose_image_prompt

        novel = self.store.load_novel(novel_id)
        proj = load_project(self._root(), novel_id)
        render = proj.get("render") or {}
        purify = crew_mod.normalize_purify_scenes(proj.get("purify") or {})
        # 按集解析范围：确认闸勾选后只保留这些集的场次进入拆角色/场景
        parse_eps = proj.get("parse_episodes") or render.get("parse_episodes") or []
        if parse_eps:
            want = {int(x) for x in parse_eps if int(x) > 0}
            scenes_all = list(purify.get("scenes") or purify.get("beats") or [])
            if scenes_all and want:
                kept = [
                    s
                    for s in scenes_all
                    if int(s.get("episode") or s.get("ep") or 0) in want
                    or int(s.get("episode") or s.get("ep") or 0) == 0
                ]
                if kept:
                    purify["scenes"] = kept
                    if "beats" in purify:
                        purify["beats"] = kept
                    runlog.log(
                        f"解析范围：保留 {len(kept)}/{len(scenes_all)} 场 · 集 {sorted(want)}",
                        kind="video",
                    )
        proj["purify"] = purify
        n_scenes = len(purify.get("scenes") or purify.get("beats") or [])
        runlog.log("💡 创意 Agent（video_creative）：卖点/钩子/片种包装", kind="video")
        self._set_run(
            novel_id,
            status="running",
            step="creative",
            message="创意 Agent · video_creative",
            progress=32,
            agent="video_creative",
            skill="video_creative.md",
        )
        self._push_step_agent(
            proj, step="creative", agent="video_creative", skill="video_creative.md"
        )
        creative = crew_mod.plan_creative(self._crew(), novel, purify, render=render)
        purify["creative"] = creative
        proj["purify"] = purify
        if creative.get("hook"):
            runlog.log(f"钩子：{str(creative.get('hook'))[:80]}", kind="video")
        runlog.log(f"📝 剧组（video_crew）：按 {n_scenes} 个场景拆镜", kind="video")
        self._set_run(
            novel_id,
            status="running",
            step="crew_pack",
            message="剧组拆镜 · video_crew",
            progress=34,
            agent="video_crew",
            skill="video_crew.md",
        )
        self._push_step_agent(proj, step="crew_pack", agent="video_crew", skill="video_crew.md")
        pack = crew_mod.write_crew_pack(self._crew(), novel, purify, render=render)
        pack["creative"] = creative
        # Prefer editable screenplay (集→场→片) as shot source when present
        screenplay = proj.get("screenplay") or {}
        if not (screenplay.get("episodes") or []):
            screenplay = crew_mod.build_screenplay(
                purify,
                plan=proj.get("episode_plan"),
                ledger=proj.get("episode_ledger"),
                novel=novel,
            )
            proj["screenplay"] = screenplay
        # 硬闸：场→片展开，避免 12 场却 0/1 片
        screenplay = crew_mod.heal_screenplay_clips(
            screenplay, plan=proj.get("episode_plan") or {}
        )
        proj["screenplay"] = screenplay
        sp_shots = crew_mod.shots_from_screenplay(screenplay) if screenplay.get("episodes") else []
        if sp_shots:
            pack["shots"] = sp_shots
            runlog.log(f"📜 剧本落镜：{len(sp_shots)} 片（来自 screenplay）", kind="video")
        elif pack.get("shots"):
            runlog.log(
                f"⚠ screenplay 无片，暂用剧组拆镜 {len(pack.get('shots') or [])}（将按 scene.episode 入桶，不均摊）",
                kind="video",
            )
        runlog.log("🎥 运镜 Agent（video_camera）：Ken Burns / I2V 参数", kind="video")
        self._set_run(
            novel_id,
            status="running",
            step="camera",
            message="运镜 Agent · video_camera",
            progress=36,
            agent="video_camera",
            skill="video_camera.md",
        )
        self._push_step_agent(proj, step="camera", agent="video_camera", skill="video_camera.md")
        pack["shots"] = crew_mod.plan_camera_moves(self._crew(), purify, list(pack.get("shots") or []))
        # 导演/运镜后：短提示先规则扩写一轮，再交审美审
        from app.video.prompt_expand import expand_shot_inplace, prompt_too_short

        pre_short = 0
        for sh in pack.get("shots") or []:
            if prompt_too_short(sh.get("prompt") or sh.get("visual")):
                expand_shot_inplace(sh, force=True)
                pre_short += 1
        if pre_short:
            runlog.log(f"📝 短提示预扩写：{pre_short} 镜（视觉+景别+运镜）", kind="video")
        runlog.log("🖼 审美 Agent（video_aesthetic）：调色构图 + 审片提示词", kind="video")
        self._set_run(
            novel_id,
            status="running",
            step="aesthetic",
            message="审美 Agent · video_aesthetic",
            progress=38,
            agent="video_aesthetic",
            skill="video_aesthetic.md",
        )
        self._push_step_agent(
            proj, step="aesthetic", agent="video_aesthetic", skill="video_aesthetic.md"
        )
        aesthetic = crew_mod.plan_aesthetic(
            self._crew(), novel, purify, list(pack.get("shots") or []), render=render
        )
        pack["aesthetic"] = aesthetic
        purify["aesthetic"] = aesthetic
        # 再拧一圈：景别/运镜/调色进每镜 prompt+camera 机器字段
        from app.video.look_bind import stamp_look_on_shot

        for sh in pack.get("shots") or []:
            stamp_look_on_shot(sh, proj={"purify": purify, "crew_pack": pack}, force=True)
        pr = dict((aesthetic or {}).get("prompt_review") or {})
        proj["prompt_review"] = pr
        if pr.get("auto_expanded"):
            runlog.log(f"审美自动扩写：{pr.get('auto_expanded')} 镜", kind="video")
        if pr.get("pass") is False:
            still = pr.get("still_short_ids") or pr.get("short_shot_ids") or []
            runlog.log(
                f"⚠ 提示词审美未过：仍短 {still[:8]} · {str(pr.get('notes') or '')[:120]}",
                kind="video",
            )
            # 再强制扩写一轮；若仍短则标 gate，建集但不放行空壳入队
            for sh in pack.get("shots") or []:
                if (sh.get("shot_id") in still) or prompt_too_short(sh.get("prompt") or sh.get("visual")):
                    expand_shot_inplace(sh, force=True)
            still2 = [
                s.get("shot_id")
                for s in (pack.get("shots") or [])
                if s.get("shot_id") and prompt_too_short(s.get("prompt") or s.get("visual"))
            ]
            pr["still_short_ids"] = still2
            pr["pass"] = len(still2) == 0
            pr["notes"] = (str(pr.get("notes") or "") + (" · 二次扩写后通过" if pr["pass"] else f" · 二次后仍短 {still2[:6]}")).strip(" ·")
            proj["prompt_review"] = pr
            pack["aesthetic"]["prompt_review"] = pr
        else:
            runlog.log("审美提示词：通过", kind="video")
        proj["purify"] = purify
        proj["crew_pack"] = pack
        runlog.log("🎨 定妆 Agent（video_cast）：人设外貌 + IP-Adapter 锁脸", kind="video")
        self._set_run(
            novel_id,
            status="running",
            step="cast",
            message="定妆 Agent · video_cast",
            progress=40,
            agent="video_cast",
            skill="video_cast.md",
        )
        self._push_step_agent(proj, step="cast", agent="video_cast", skill="video_cast.md")
        locks = harden_locks(
            crew_mod.build_locks(self._crew(), novel, proj.get("purify") or {}, render=render)
        )
        # every scene/shot cast member must have a face lock (防漏锁→变脸)
        cast_names: list[str] = []
        for sc in (purify.get("scenes") or purify.get("beats") or []):
            cast_names.extend(sc.get("cast") or [])
        for sh in pack.get("shots") or []:
            cast_names.extend(sh.get("cast") or [])
        locks = ensure_all_cast_locked(locks, cast_names)
        if locks.get("_auto_cast_added"):
            runlog.log(f"补全锁脸角色：{locks['_auto_cast_added']}", kind="video")
        locks = harden_locks(locks)  # 含一人一声 tts_voice / voice_map
        vm = locks.get("voice_map") or {}
        if vm:
            runlog.log(
                "🎙 声线锁定：" + "；".join(f"{n}→{v.split('-')[-1]}" for n, v in list(vm.items())[:8]),
                kind="video",
            )
        proj["locks"] = locks
        from app.video.providers import image_provider_for_cast
        from app.video.render_spec import project_style_id, project_style_label, compose_negative

        style_id = project_style_id(proj)
        style_label = render.get("style_label") or project_style_label(proj)
        style_suffix = ((locks.get("style") or {}).get("style_suffix") or "").strip()
        aspect = render.get("aspect") or proj.get("aspect") or "16:9"
        portrait_mode = (
            render.get("portrait_mode")
            or proj.get("portrait_mode")
            or (locks.get("style") or {}).get("portrait_mode")
            or "basic"
        )
        # character face ref cards — 与项目风格同引擎（写实→SDXL）
        img = image_provider_for_cast(style_id, proj.get("providers"))
        vroot = video_dir(self._root(), novel_id)
        refs_dir = vroot / "locks" / "refs"
        from app.video.novel_cast import (
            diversify_cast_traits,
            face_file_is_duplicate,
            face_seed_key,
            prepare_character_lock,
        )

        novel_for_cast = novel
        anime_cast = style_id in {"anime", "anime_90s", "comic", "ink"}
        prepared = [
            prepare_character_lock(
                ch,
                novel_for_cast,
                style_label=style_label,
                aspect=aspect,
                portrait_mode=portrait_mode,
            )
            for ch in (locks.get("characters") or [])
        ]
        prepared = diversify_cast_traits(prepared)
        locks["characters"] = prepared
        for ch in prepared:
            name = ch.get("name") or "char"
            face_id = ch.get("face_id") or f"face_{name}"
            seed_key = ch.get("seed") or face_seed_key(ch)
            safe = "".join(c for c in name if c.isalnum() or c in "_-") or "char"
            path = refs_dir / f"{safe}_face.png"
            ref_prompt = ch.get("ref_prompt") or ref_prompt_for_character(
                ch, style_label=style_label, aspect=aspect, portrait_mode=portrait_mode
            )
            from app.video.render_spec import enforce_project_style_prompt

            cast_prompt, cast_neg = enforce_project_style_prompt(
                ref_prompt,
                style_id,
                aspect=aspect,
                negative=((locks.get("style") or {}).get("negative_suffix") or ""),
                style_suffix=style_suffix,
                video_kind=render.get("video_kind"),
            )
            for attempt in range(2):
                seed_try = seed_key if attempt == 0 else face_seed_key(ch, nonce=f"r{attempt}")
                gen_kw = dict(
                    title=name,
                    subtitle=cast_prompt,
                    seed=seed_try,
                    face_refs=[{"face_id": face_id, "name": name, "ref_images": []}],
                    ip_adapter={
                        "enabled": False,
                        "required": False,
                        "anime_skip_sdxl_ip": True,
                        "anime_cast_sdxl": False,
                        "forbid_sdxl": True,
                        "cast_ref": True,
                        "style": style_id,
                    },
                    video_root=vroot,
                    style=style_id,
                )
                try:
                    img.generate(path, **gen_kw, negative=cast_neg)
                except TypeError:
                    gen_kw.pop("style", None)
                    try:
                        img.generate(path, **gen_kw, negative=cast_neg)
                    except TypeError:
                        img.generate(path, **gen_kw)
                dup, other = face_file_is_duplicate(path, refs_dir)
                if not dup:
                    break
                runlog.log(f"定妆撞图重试：{name} ≈ {other}", kind="video")
            rel_face = str(path.relative_to(vroot))
            ch["ref_images"] = [rel_face]
            ch["master_ref"] = rel_face
            ch["face_id"] = face_id
            ch["seed"] = seed_key
            try:
                from app.video.gates import apply_face_id_mechanism, asset_version, closeup_master_prompt

                ch["face_id_version"] = asset_version(path) or "v0"
                apply_face_id_mechanism(ch, style=style_id)
                # 额外「中性闭嘴睁眼」特写母版，供特写首帧
                cu_path = refs_dir / f"{safe}_closeup_neutral.png"
                if not cu_path.is_file() or cu_path.stat().st_size < 2000:
                    cu_prompt, _cu_neg = enforce_project_style_prompt(
                        closeup_master_prompt(name),
                        style_id,
                        aspect=aspect,
                        negative=((locks.get("style") or {}).get("negative_suffix") or ""),
                        style_suffix=style_suffix,
                        video_kind=render.get("video_kind"),
                    )
                    try:
                        img.generate(
                            cu_path,
                            title=f"{name}-closeup",
                            subtitle=cu_prompt,
                            seed=f"{seed_key}::closeup",
                            face_refs=[{"face_id": face_id, "name": name, "ref_images": [rel_face]}],
                            ip_adapter={
                                "enabled": False,
                                "cast_ref": True,
                                "forbid_sdxl": True,
                                "style": style_id,
                            },
                            video_root=vroot,
                            style=style_id,
                            negative=cast_neg,
                        )
                    except TypeError:
                        img.generate(
                            cu_path,
                            title=f"{name}-closeup",
                            subtitle=cu_prompt,
                            seed=f"{seed_key}::closeup",
                            face_refs=[],
                            ip_adapter={"enabled": False, "cast_ref": True},
                            video_root=vroot,
                        )
                if cu_path.is_file() and cu_path.stat().st_size > 2000:
                    cu_rel = str(cu_path.relative_to(vroot))
                    ch["closeup_master_ref"] = cu_rel
                    refs = list(ch.get("ref_images") or [])
                    if cu_rel not in refs:
                        refs.append(cu_rel)
                    ch["ref_images"] = refs
            except Exception:
                ch.setdefault("face_id_mechanism", "ip_adapter")
        # Scene BG library: dedupe by bg_key / location (reuse across episodes)
        bg_dir = vroot / "locks" / "bgs"
        bg_dir.mkdir(parents=True, exist_ok=True)
        bg_index: dict[str, str] = {}
        scene_locs = []
        for sc in (purify.get("scenes") or purify.get("beats") or []):
            loc_name = (sc.get("location") or sc.get("bg_key") or "").strip()
            if loc_name:
                scene_locs.append(loc_name)
        for loc in list(locks.get("locations") or []):
            if loc.get("name"):
                scene_locs.append(str(loc.get("name")))
        # ensure location entries cover purify scenes
        by_loc_name = {(l.get("name") or l.get("id") or ""): l for l in (locks.get("locations") or [])}
        from app.video.providers import image_provider_for_scene

        bg_img = image_provider_for_scene(style_id, proj.get("providers"))
        from app.video.flux_prompt import is_placeholder_location, location_prompt_to_english

        specific_loc_names = [
            n for n in dict.fromkeys(scene_locs) if n and not is_placeholder_location(n)
        ]
        for loc_name in dict.fromkeys(scene_locs):
            # Skip creating/keeping generic 主场景 when specific locations exist
            if is_placeholder_location(loc_name) and specific_loc_names:
                continue
            key = crew_mod.normalize_bg_key(loc_name)
            if key in bg_index:
                continue
            path = bg_dir / f"{key}.png"
            rel = str(path.relative_to(vroot))
            if not path.is_file():
                existing = by_loc_name.get(loc_name) or {}
                raw_prompt = (existing.get("ref_prompt") or "").strip() or (
                    f"empty establishing background plate, {loc_name}, no people"
                )
                # English-first so Flux follows modern office / night, not ZH bleed
                loc_prompt = location_prompt_to_english(
                    raw_prompt, location_name=loc_name
                )
                # 场景空镜跟项目风格（提纯确认），禁硬编码 anime
                from app.video.render_spec import enforce_scene_bg_prompt, compose_negative

                bg_base, bg_neg = enforce_scene_bg_prompt(
                    loc_prompt,
                    style_id,
                    location=loc_name,
                    negative=compose_negative(style_id, ""),
                    aspect=aspect,
                )
                en_title = location_prompt_to_english(
                    loc_name, location_name=loc_name
                ).split(",")[0].strip() or "location plate"
                bg_kw = dict(
                    title=en_title,
                    subtitle=bg_base,
                    seed=f"bg::{key}::{abs(hash(bg_base)) % (10**8)}",
                    video_root=vroot,
                    style=style_id,
                    negative=bg_neg or "people, person, character, face, crowd",
                    ip_adapter={
                        "enabled": False,
                        "anime_skip_sdxl_ip": True,
                        "anime_sdxl_ok": False,
                        "forbid_sdxl": True,
                        "scene_ref": True,
                        "style": style_id,
                    },
                )
                try:
                    bg_img.generate(path, **bg_kw)
                except TypeError:
                    bg_kw.pop("style", None)
                    try:
                        bg_img.generate(path, **bg_kw)
                    except TypeError:
                        bg_img.generate(
                            path,
                            title=en_title,
                            subtitle=bg_base,
                            seed=f"bg::{key}::{abs(hash(bg_base)) % (10**8)}",
                            video_root=vroot,
                        )
                try:
                    path.with_suffix(".txt").write_text(bg_base[:2000], encoding="utf-8")
                except OSError:
                    pass
                runlog.log(f"🏞 场景BG：{loc_name} → {rel}", kind="video")
            else:
                runlog.log(f"🏞 场景BG复用：{loc_name} → {rel}", kind="video")
            bg_index[key] = rel
            if loc_name in by_loc_name:
                by_loc_name[loc_name]["ref_images"] = [rel]
                by_loc_name[loc_name]["bg_key"] = key
            else:
                locks.setdefault("locations", []).append(
                    {
                        "id": f"L{len(locks.get('locations') or []) + 1}",
                        "name": loc_name,
                        "bg_key": key,
                        "ref_images": [rel],
                        "ref_prompt": f"location establishing shot, {loc_name}",
                    }
                )
        for sc in (purify.get("scenes") or []):
            key = crew_mod.normalize_bg_key(sc.get("bg_key") or sc.get("location"))
            if key in bg_index:
                sc["bg_image"] = bg_index[key]
        proj["bg_library"] = bg_index
        proj["locks"] = harden_locks(locks)
        proj["purify"] = purify
        # AI cover (bind primary face)
        cover_path = vroot / "cover.png"
        primary = (proj["locks"].get("characters") or [None])[0]
        cover_refs = (
            [{"face_id": primary.get("face_id"), "name": primary.get("name"), "ref_images": primary.get("ref_images")}]
            if primary
            else None
        )
        creative = (proj.get("purify") or {}).get("creative") or pack.get("creative") or {}
        aesthetic = (proj.get("purify") or {}).get("aesthetic") or pack.get("aesthetic") or {}
        cover_base = (
            creative.get("cover_line")
            or creative.get("hook")
            or (proj.get("purify") or {}).get("logline")
            or "movie poster cover"
        )
        if aesthetic.get("style_suffix"):
            cover_base = f"{cover_base}, {aesthetic['style_suffix']}"
        cover_style = render.get("style") or project_style_id(proj)
        img.generate(
            cover_path,
            title=proj.get("title") or novel_id,
            subtitle=compose_image_prompt(
                cover_base,
                style=cover_style,
                aspect=aspect,
                video_kind=render.get("video_kind"),
            ),
            seed=(primary or {}).get("face_id") or locks.get("style", {}).get("seed") or "cover",
            face_refs=cover_refs if cover_style not in {"anime", "anime_90s", "comic", "ink"} else None,
            ip_adapter={
                "enabled": False,
                "anime_skip_sdxl_ip": cover_style in {"anime", "anime_90s", "comic", "ink"},
                "style": cover_style,
            },
            video_root=vroot,
            style=cover_style,
        )
        proj["cover"] = "cover.png"
        # P2 封面人工闸：导出前需确认
        proj["cover_gate"] = {
            "status": "pending",
            "path": "cover.png",
            "message": "请确认封面后再导出",
            "notes": "",
        }
        # build episodes + clips from shots
        shots = list((pack.get("shots") or []))
        if not shots:
            raise RuntimeError("没有分镜 shots，无法建队列")
        for sh in shots:
            sh["target_sec"] = normalize_clip_sec(sh.get("target_sec") or DEFAULT_CLIP_SEC)
        ep_n = int(proj.get("episode_count") or 1)
        # distribute shots by scene.episode (not round-robin) — 开源短剧惯例：先分集再拆镜
        scenes_for_ep = list((proj.get("purify") or {}).get("scenes") or [])
        sc_ep = {
            str(s.get("id") or ""): int(s.get("episode") or 0)
            for s in scenes_for_ep
            if s.get("id")
        }
        for sh in shots:
            sid = str(sh.get("scene_id") or sh.get("beat_id") or "")
            if not sh.get("episode"):
                sh["episode"] = sc_ep.get(sid) or 0
            if sh.get("bg_image"):
                continue
            sc = next((s for s in scenes_for_ep if str(s.get("id")) == sid), None)
            if sc and sc.get("bg_image"):
                sh["bg_image"] = sc["bg_image"]
        buckets: dict[int, list[dict]] = {i: [] for i in range(1, ep_n + 1)}
        orphan: list[dict] = []
        for sh in shots:
            try:
                ep = int(sh.get("episode") or 0)
            except (TypeError, ValueError):
                ep = 0
            if 1 <= ep <= ep_n:
                buckets[ep].append(sh)
            else:
                orphan.append(sh)
        # 孤儿片：只填入仍空的集，禁止把已有分集的片再均摊打散
        # （旧逻辑会把 12 片均分到 60 集 → 每集只剩 1 片）
        empty = [i for i, v in buckets.items() if not v]
        if orphan and empty:
            for i, sh in enumerate(orphan):
                buckets[empty[i % len(empty)]].append(sh)
        elif orphan:
            # 无空集：并入第 1 集，保留完整片序
            buckets[1].extend(orphan)
        # 若几乎所有集仍空、且有片集很少：不要 round-robin 打散；留给「一键生成」按集补
        ledger = {int(e.get("index") or 0): e for e in (proj.get("episode_ledger") or [])}
        episodes = []
        for ei in range(1, ep_n + 1):
            chunk = buckets.get(ei) or []
            clips = []
            for sh in chunk:
                cid = sh.get("shot_id") or f"E{ei:02d}_{len(clips)+1:02d}"
                clips.append(
                    {
                        "id": cid,
                        "scene_id": sh.get("scene_id") or sh.get("beat_id"),
                        "beat_id": sh.get("beat_id") or sh.get("scene_id"),
                        "shot": sh,
                        "status": "queued",
                        "locked": False,
                        "face_fail_count": 0,
                        "review_fail_count": 0,
                        "assets": {"bg": sh.get("bg_image") or ""},
                        "reviews": {},
                        "rework_feedback": "",
                    }
                )
            meta = ledger.get(ei) or {}
            episodes.append(
                {
                    "index": ei,
                    "title": meta.get("title") or f"第{ei}集",
                    "goal": meta.get("goal") or "",
                    "target_sec": meta.get("target_sec") or proj.get("episode_sec") or 60,
                    "clips": clips,
                    "assemble": "",
                    "status": "queued",
                    "episode_fail_count": 0,
                    "reviews": {},
                }
            )
        # Clips ready; do NOT enqueue all episodes — UI: 点集 → 一键生成该集
        for ep in episodes:
            ep["status"] = "ready"
            for cl in ep["clips"]:
                cl["status"] = "ready"
        proj["episodes"] = episodes
        proj["queue"] = []
        proj["queue_cursor"] = 0
        proj["status"] = "ready"
        proj["phase"] = "episodes"
        save_project(self._root(), proj)
        n_clips = sum(len(e["clips"]) for e in episodes)
        runlog.log(
            f"剧本已通过：{ep_n} 集 · {n_scenes} 场 · {n_clips} 片就绪；"
            f"点集进入切片详情，再一键生成该集（定妆+场景BG）",
            kind="video",
        )
        self._sync_novel_pointer(novel_id, proj)
        self._set_run(
            novel_id,
            status="idle",
            step="ready",
            message=f"集列表就绪：{ep_n} 集 · 点集→一键生成",
            progress=40,
            queue_remaining=0,
        )
        return proj

    def _set_run(self, novel_id: str, **fields) -> None:
        # wipe 后若仍是 new+wiped，丢弃迟到 densify/LTX/提纯回写；新开的 A 会先清 wiped
        # 允许 idle/空 step（full_repurify 自身回写）通过
        step = str(fields.get("step") or "")
        status = str(fields.get("status") or "")
        active_step = step in {
            "slice",
            "awaiting_parse",
            "awaiting_outline_review",
            "outline",
            "crew",
            "queue",
            "running_queue",
            "storyboard",
            "render",
        }
        active_status = status in {
            "running",
            "purifying",
            "densifying",
            "queued",
            "running_queue",
            "generating",
        }
        if self.wipe_epoch_of(novel_id) > 0 and (active_step or active_status):
            try:
                proj = load_project(self._root(), novel_id)
            except FileNotFoundError:
                proj = {}
            if proj.get("status") == "new" and proj.get("wiped"):
                return
        novel = self.store.load_novel(novel_id)
        run = dict(novel.get("run") or {})
        run.update(fields)
        run["task"] = "video_pipeline"
        novel["run"] = run
        self.store.save_novel(novel)

    @staticmethod
    def _clear_episode_passed(
        episode: dict,
        *,
        reset_clip_ids: set[str] | None = None,
        reset_all_clips: bool = False,
    ) -> None:
        """一点「生成/重生/成片」立刻去掉假「通过」：清合集与集审，状态改 generating。"""
        episode["status"] = "generating"
        episode["assemble"] = ""
        episode.pop("assemble_meta", None)
        episode["episode_fail_count"] = 0
        revs = dict(episode.get("reviews") or {})
        if "episode" in revs:
            ep_rev = dict(revs.get("episode") or {})
            ep_rev["pass"] = False
            ep_rev["stale"] = True
            ep_rev["notes"] = (str(ep_rev.get("notes") or "").strip() + " · 重生中作废").strip(" ·")
            revs["episode"] = ep_rev
            episode["reviews"] = revs
        if not reset_all_clips and reset_clip_ids is None:
            return
        for cl in episode.get("clips") or []:
            cid = str(cl.get("id") or "")
            if not reset_all_clips and reset_clip_ids is not None and cid not in reset_clip_ids:
                continue
            st = str(cl.get("status") or "")
            if st in {"approved", "assembled", "done"}:
                cl["status"] = "queued"
            crevs = dict(cl.get("reviews") or {})
            if "clip" in crevs:
                cr = dict(crevs.get("clip") or {})
                cr["pass"] = False
                cr["stale"] = True
                crevs["clip"] = cr
                cl["reviews"] = crevs

    def generate_episode(self, novel_id: str, *, ep: int, force: bool = False) -> dict:
        """Enqueue one episode (storyboard→…→assemble) using cast locks + scene BG; ready to drain."""
        # Sync multi-ep shells from screenplay when list is thin / incomplete
        try:
            snap = load_project(self._root(), novel_id)
            sp_n = int((snap.get("screenplay") or {}).get("episode_count") or 0)
            ep_n = len(snap.get("episodes") or [])
            clip_n = sum(len(e.get("clips") or []) for e in (snap.get("episodes") or []))
            sp_clips = int((snap.get("screenplay") or {}).get("clip_count") or 0)
            if sp_n > ep_n or (sp_clips and clip_n < max(2, sp_clips // 2)):
                self.sync_episodes_from_screenplay(novel_id, force=False)
        except Exception as exc:
            runlog.log(f"同步集列表跳过：{exc}", kind="video")

        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            proj = load_project(self._root(), novel_id)
            self._stabilize_cast_locks(proj, novel)
            episode = None
            for e in proj.get("episodes") or []:
                if int(e.get("index") or 0) == int(ep):
                    episode = e
                    break
            # Allow generate when episode shells already exist (even if confirm/crew was interrupted)
            if not episode:
                if proj.get("status") in {"purifying", "awaiting_script_review"}:
                    raise RuntimeError("请先通过剧本（确认风格画幅）再建集列表")
                raise RuntimeError(f"找不到第 {ep} 集")
            clips = list(episode.get("clips") or [])
            if not clips:
                raise RuntimeError(f"第 {ep} 集尚无切片")
            if proj.get("status") == "crew" and not (proj.get("locks") or {}).get("characters"):
                raise RuntimeError("剧组定妆尚未完成，请稍候或重新「通过剧本」")
            # 立刻清掉「通过」假象（一键/强制重生一点就改进行中）
            self._clear_episode_passed(episode, reset_all_clips=bool(force))
            proj["generating_ep"] = int(ep)
            proj["status"] = "queued"
            proj["phase"] = "queue"
            # Bind BG onto each clip before enqueue
            for cl in clips:
                shot = dict(cl.get("shot") or {})
                bg_rel, _ = self._resolve_shot_bg(proj, shot, cl)
                if bg_rel:
                    shot["bg_image"] = bg_rel
                    cl["shot"] = shot
                    cl.setdefault("assets", {})["bg"] = bg_rel
            save_project(self._root(), proj)
        # 一键生成前：具名角色全套定妆 + 场景 BG 必须先齐（禁止无脸分镜）
        try:
            pre = self.ensure_pre_storyboard_visuals(
                novel_id, wait=True, scenes=True, timeout_sec=1200
            )
            if not pre.get("ready"):
                runlog.log(
                    f"第{ep}集生成前视觉未齐：cast={pre.get('pending_cast_slots')} bg={pre.get('pending_bg')}",
                    kind="warn",
                )
        except Exception as exc:
            runlog.log(f"第{ep}集生成前补定妆/场景失败：{exc}", kind="warn")

        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            episode = None
            for e in proj.get("episodes") or []:
                if int(e.get("index") or 0) == int(ep):
                    episode = e
                    break
            if not episode:
                raise RuntimeError(f"找不到第 {ep} 集")
            clips = list(episode.get("clips") or [])
            # 入队前：短句/弱提示 → 强制 cinematic；再盖审美/运镜章进 shot 参数
            from app.video.look_bind import stamp_look_on_shot
            from app.video.prompt_expand import ensure_cinematic_shot, prompt_needs_cinematic

            scene_by_clip = self._screenplay_scene_by_clip(proj, ep)
            expanded = 0
            blocked: list[str] = []
            for cl in clips:
                shot = dict(cl.get("shot") or {})
                cid = cl.get("id") or "?"
                raw = shot.get("prompt") or shot.get("visual") or ""
                if prompt_needs_cinematic(raw):
                    sc = scene_by_clip.get(str(cid)) or {}
                    ensure_cinematic_shot(
                        shot,
                        crew=self._crew(),
                        scene=sc,
                        note="一键生成本集：短/弱画面强制扩成 cinematic（构图·光影·动作·人物）",
                        use_llm=True,
                        force=True,
                    )
                    expanded += 1
                stamp_look_on_shot(shot, proj=proj, force=True)
                cl["shot"] = shot
                if prompt_needs_cinematic(shot.get("prompt") or shot.get("visual")):
                    blocked.append(cid)
                    cl["prompt_gate"] = {"pass": False, "reason": "提示过弱/过短"}
                else:
                    cl["prompt_gate"] = {
                        "pass": True,
                        "expanded": bool(shot.get("prompt_expanded")),
                        "by": shot.get("prompt_expanded_by") or "",
                    }
            if expanded:
                runlog.log(f"第{ep}集入队前 Agent 扩写提示：{expanded} 片", kind="video")
            if blocked and not force:
                save_project(self._root(), proj)
                raise RuntimeError(
                    f"第{ep}集有 {len(blocked)} 片提示过短（Agent 扩写后仍不足）：{', '.join(blocked[:8])}。"
                    f"请在切片详情点「扩写提示」或勾选强制重生成。"
                )
            pr = dict(proj.get("prompt_review") or {})
            if pr.get("pass") is False and blocked:
                # already raising above
                pass
            extra: list[dict] = []
            n_queued = 0
            # 再次钉死进行中（第二段锁内可能 reload）
            self._clear_episode_passed(episode, reset_all_clips=bool(force))
            for cl in clips:
                has_art = bool((cl.get("assets") or {}).get("clip") or (cl.get("assets") or {}).get("storyboard"))
                if not force and cl.get("status") in {"approved", "rendered"} and has_art:
                    continue
                cid = cl.get("id")
                if not cid:
                    continue
                if not force and (cl.get("prompt_gate") or {}).get("pass") is False:
                    continue
                for step in CLIP_STEPS:
                    extra.append({"ep": int(ep), "clip": cid, "step": step})
                cl["status"] = "queued"
                n_queued += 1
            extra.append({"ep": int(ep), "clip": "*", "step": "assemble"})
            extra.append({"ep": int(ep), "clip": "*", "step": "episode_review"})
            if n_queued == 0 and not force:
                # only assemble/review — 仍保持 generating，勿回「通过」
                pass
            # Drop leftover steps for this ep (stale assemble-before-storyboard kills the flow)
            cursor = int(proj.get("queue_cursor") or 0)
            old = list(proj.get("queue") or [])
            if cursor > 0 and cursor <= len(old):
                old = old[cursor:]
            kept = [q for q in old if int(q.get("ep") or 0) != int(ep)]
            queue = kept + extra
            proj["queue"] = queue
            proj["queue_cursor"] = 0
            episode["status"] = "generating"
            proj["status"] = "queued"
            proj["phase"] = "queue"
            proj["generating_ep"] = int(ep)
            save_project(self._root(), proj)
            runlog.log(
                f"一键生成第{ep}集：{n_queued}/{len(clips)} 片入队 · {len(extra)} 步"
                f"（清旧队本集 {len(old) - len(kept)} 项）"
                f"{' · 强制重跑' if force else ''}",
                kind="video",
            )
            self._sync_novel_pointer(novel_id, proj)
            self._set_run(
                novel_id,
                status="idle",
                step="queued",
                message=f"第{ep}集已入队，开始生成",
                progress=45,
                queue_remaining=len(queue) - cursor,
            )
            return proj

    def process_queue(self, novel_id: str, *, max_steps: int = 1) -> dict:
        """Process up to max_steps queue items (default 1 = 一步步).

        短锁读/写状态；GPU 步骤在锁外跑，避免与 _redraw_scene_bg 等嵌套锁死锁。
        """
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            if self._heal_ready_status(proj) and proj.get("status") == "ready" and (proj.get("queue") or []):
                proj["status"] = "queued"
            q_now = proj.get("queue") or []
            cur_now = int(proj.get("queue_cursor") or 0)
            st_now = str(proj.get("status") or "")
            allowed = {"queued", "running_queue", "done", "error", "ready", "crew"}
            # 大纲已冻结/待分片也可 drain 已入队的分镜（retry 后进程重启常见）
            if st_now not in allowed:
                if q_now and cur_now < len(q_now):
                    proj["status"] = "queued"
                    st_now = "queued"
                else:
                    raise RuntimeError(f"当前状态 {st_now} 不能跑队列（需先确认提纯）")
            if st_now in {"ready", "crew"} and not q_now:
                raise RuntimeError("队列为空：请先在集详情点「一键生成本集」")
            if st_now == "crew" and q_now:
                proj["status"] = "queued"
            if proj.get("status") == "done" and int(proj.get("queue_cursor") or 0) >= len(proj.get("queue") or []):
                return proj
            if proj.get("status") == "error":
                # resume from failed step
                proj["status"] = "running_queue"
            proj["status"] = "running_queue"
            save_project(self._root(), proj)
            img, tts, vid = get_providers(proj.get("providers"))
            steps = max(1, int(max_steps))

        for _ in range(steps):
            with self._lock(novel_id):
                proj = load_project(self._root(), novel_id)
                cursor = int(proj.get("queue_cursor") or 0)
                queue = list(proj.get("queue") or [])
                if cursor >= len(queue):
                    proj["status"] = "done"
                    proj["phase"] = "done"
                    save_project(self._root(), proj)
                    self._sync_novel_pointer(novel_id, proj)
                    break
                item = dict(queue[cursor])
                step_name = str(item.get("step") or "")
                step_label = CLIP_STEP_LABEL.get(step_name, step_name)
                clip_pct = int(CLIP_STEP_PCT.get(step_name, int(100 * cursor / max(1, len(queue)))))
                q_pct = int(100 * cursor / max(1, len(queue)))
                runlog.log(
                    f"▶ 队列 [{cursor+1}/{len(queue)}] 集{item.get('ep')} 片{item.get('clip')} · {step_label}",
                    kind="video",
                )
                self._set_run(
                    novel_id,
                    status="running",
                    step=step_name,
                    message=f"集{item.get('ep')} 片{item.get('clip')} · {step_label}",
                    episode_index=item.get("ep"),
                    clip_id=item.get("clip"),
                    queue_remaining=max(0, len(queue) - cursor - 1),
                    progress=max(q_pct, clip_pct),
                    clip_progress=clip_pct,
                    clip_step=step_name,
                    clip_step_label=step_label,
                )

            # GPU / LLM 在锁外
            try:
                with self._lock(novel_id):
                    proj = load_project(self._root(), novel_id)
                self._run_step(proj, item, img, tts, vid)
                with self._lock(novel_id):
                    # 步骤可能已 save；以磁盘为准再推进 cursor
                    proj = load_project(self._root(), novel_id)
                    proj["queue_cursor"] = cursor + 1
                    proj["error"] = ""
                    if item.get("clip") and item.get("clip") != "*":
                        cl_now = self._find_clip(proj, int(item["ep"]), item["clip"])
                        if cl_now and cl_now.get("status") in {
                            "requeued_face",
                            "requeued_review",
                            "face_paused",
                            "review_paused",
                            "image_rejected",
                            "tts_rejected",
                            "clip_rejected",
                        }:
                            self._skip_remaining_clip_steps(proj, int(item["ep"]), item["clip"])
                    if item.get("step") == "episode_review":
                        ep_now = next(
                            (e for e in proj.get("episodes") or [] if int(e.get("index") or 0) == int(item["ep"])),
                            None,
                        )
                        if ep_now and ep_now.get("status") in {"requeued_episode", "episode_paused"}:
                            pass
                    if self._heal_clip_assets_from_disk(proj, novel_id):
                        pass
                    save_project(self._root(), proj)
                    self._sync_novel_pointer(novel_id, proj)
            except Exception as exc:
                with self._lock(novel_id):
                    proj = load_project(self._root(), novel_id)
                    proj["error"] = str(exc)
                    proj["status"] = "error"
                    runlog.log(f"✗ 队列步骤失败：{exc}", kind="error")
                    save_project(self._root(), proj)
                    self._sync_novel_pointer(novel_id, proj)
                    self._set_run(
                        novel_id,
                        status="error",
                        step=item.get("step"),
                        message=str(exc),
                        error=str(exc),
                    )
                raise

        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            if int(proj.get("queue_cursor") or 0) >= len(proj.get("queue") or []):
                proj["status"] = "done"
                proj["phase"] = "done"
                runlog.log("■ 队列全部完成，可导出", kind="video")
                self._set_run(
                    novel_id,
                    status="idle",
                    step="done",
                    message="视频队列完成，可导出",
                    progress=100,
                    queue_remaining=0,
                    clip_progress=100,
                )
            self._heal_clip_assets_from_disk(proj, novel_id)
            save_project(self._root(), proj)
            self._sync_novel_pointer(novel_id, proj)
            return proj

    def drain_queue(self, novel_id: str) -> dict:
        """Run remaining queue steps one-by-one until done/error/stop."""
        from app.jobctl import CONTROL, StopJob

        self._set_run(
            novel_id,
            status="running",
            step="queue",
            message="视频队列一片片推进中",
            progress=0,
        )
        while True:
            CONTROL.wait_while_paused(novel_id)
            if CONTROL.should_stop(novel_id):
                self._set_run(novel_id, status="idle", step="stopped", message="用户停止视频队列")
                raise StopJob("用户停止")
            proj = load_project(self._root(), novel_id)
            cursor = int(proj.get("queue_cursor") or 0)
            queue = proj.get("queue") or []
            if cursor >= len(queue) or proj.get("status") == "done":
                return proj
            proj = self.process_queue(novel_id, max_steps=1)
            if proj.get("status") == "error":
                return proj
            if proj.get("status") == "done":
                return proj

    def _find_clip(self, proj: dict, ep: int, clip_id: str) -> dict | None:
        for episode in proj.get("episodes") or []:
            if int(episode.get("index") or 0) != int(ep):
                continue
            for cl in episode.get("clips") or []:
                if cl.get("id") == clip_id:
                    return cl
        return None

    def _run_step(self, proj: dict, item: dict, img, tts, vid) -> None:
        novel_id = proj["novel_id"]
        ep = int(item["ep"])
        step = item["step"]
        clip_id = item.get("clip")
        if step == "assemble":
            self._assemble_episode(proj, ep, vid)
            return
        if step == "episode_review":
            self._run_episode_review(proj, ep)
            return
        cl = self._find_clip(proj, ep, clip_id)
        if not cl:
            raise RuntimeError(f"找不到片 {clip_id}")
        if cl.get("locked") and step in {"storyboard", "tts", "render"}:
            runlog.log(f"片 {clip_id} 已锁定，跳过 {step}", kind="video")
            return
        folder = clip_dir(self._root(), novel_id, ep, clip_id)
        shot = cl.get("shot") or {}
        shot["target_sec"] = normalize_clip_sec(shot.get("target_sec") or DEFAULT_CLIP_SEC)
        locks = proj.get("locks") or {}
        # 上一步审查反馈注入 prompt/旁白（回修用）
        feedback = (cl.get("rework_feedback") or "").strip()
        if step == "storyboard":
            path = folder / "storyboard.png"
            from app.video.look_bind import stamp_look_on_shot
            from app.video.prompt_expand import ensure_cinematic_shot, prompt_needs_cinematic

            if prompt_needs_cinematic(shot.get("prompt") or shot.get("visual")):
                _ep, sc, _sp = self._find_screenplay_clip(proj, ep, clip_id)
                ensure_cinematic_shot(
                    shot,
                    crew=self._crew(),
                    scene=sc or {},
                    note=(cl.get("manual_rework_note") or "") or "分镜前：短/弱画面强制 cinematic 扩写",
                    use_llm=True,
                    force=True,
                )
            # 拉开邻镜 visual/景别，再盖审美运镜章
            from app.video.look_bind import diversify_shot_visual

            ep_obj = next((e for e in (proj.get("episodes") or []) if int(e.get("index") or 0) == int(ep)), None)
            clip_ord = 0
            if ep_obj:
                for i, c in enumerate(ep_obj.get("clips") or []):
                    if c.get("id") == clip_id:
                        clip_ord = i + 1
                        break
            diversify_shot_visual(shot, clip_id=str(clip_id or ""), index=clip_ord)
            stamp_look_on_shot(shot, proj=proj, force=True)
            cl["shot"] = shot
            save_project(self._root(), proj)
            prompt = shot.get("prompt") or shot.get("visual") or shot.get("framing") or clip_id
            if feedback:
                prompt = f"{prompt}。修订要求：{feedback}"
            note = (cl.get("manual_rework_note") or shot.get("screenplay_note") or "").strip()
            if note and note not in str(prompt):
                prompt = f"{prompt}。人工意见：{note}"
            # 选材对镜：face_id + 场景 BG（@角色/@场景 或 cast+location）
            vroot = video_dir(self._root(), novel_id)
            asset_chk = bind_shot_assets(
                shot,
                locks,
                (proj.get("bg_library") or {}),
                video_root=vroot,
            )
            cl["asset_bind"] = asset_chk
            cl["shot"] = shot
            runlog.log(f"选材对镜 {clip_id} · {format_bind_hint(asset_chk)}", kind="video")
            # 强制：定妆角色图 + 场景背景（缺则补齐/报错）
            binding = self._force_cast_refs_on_disk(proj, shot, img=img, novel_id=novel_id)
            locks = proj.get("locks") or {}
            cl["face_binding"] = binding
            cl["shot"] = shot
            if binding.get("missing") or not (binding.get("bound") or []):
                cl["status"] = "face_lock_missing"
                miss = binding.get("missing") or []
                if any((m or {}).get("reason") == "master_not_locked" for m in miss):
                    names = "、".join(
                        str((m or {}).get("name") or "?")
                        for m in miss
                        if (m or {}).get("reason") == "master_not_locked"
                    )
                    raise RuntimeError(
                        f"片 {clip_id} 定妆母版未锁定，无法对镜：{names}（请到定妆页锁定母版）"
                    )
                raise RuntimeError(
                    f"片 {clip_id} 分镜强制定妆失败：{miss or '无绑定角色'}"
                )
            # 对镜闸：缺 face_id / 缺 BG 文件先拦（_force/_ensure 会尽量补，仍缺则硬失败）
            if asset_chk.get("missing_cast") and not (binding.get("bound") or []):
                cl["status"] = "face_lock_missing"
                raise RuntimeError(
                    f"片 {clip_id} 选材对镜缺定妆：{asset_chk.get('missing_cast')}"
                )
            face_refs = list(binding.get("bound") or [])
            # 合并对镜资产版本号（素材库 face_id 版本）
            ver_map = {
                b.get("face_id"): b
                for b in (asset_chk.get("bound") or [])
                if b.get("face_id")
            }
            for fr in face_refs:
                hit = ver_map.get(fr.get("face_id")) or {}
                if hit.get("asset_version"):
                    fr["asset_version"] = hit["asset_version"]
                if hit.get("master_ref"):
                    fr["master_ref"] = hit["master_ref"]
                if hit.get("face_id_mechanism"):
                    fr["face_id_mechanism"] = hit["face_id_mechanism"]
            bg_rel, bg_path, proj = self._ensure_shot_bg(novel_id, proj, shot, cl)
            asset_chk = bind_shot_assets(
                shot,
                proj.get("locks") or locks,
                (proj.get("bg_library") or {}),
                video_root=vroot,
            )
            cl["asset_bind"] = asset_chk
            if asset_chk.get("missing_bg"):
                raise RuntimeError(
                    f"片 {clip_id} 选材对镜缺场景 BG：{asset_chk.get('missing_bg')}"
                )
            if not asset_chk.get("face_ids"):
                raise RuntimeError(f"片 {clip_id} 选材对镜未解析到 face_id")
            # _ensure 可能补画并重载 project；刷新本集指针
            ep_obj = next((e for e in (proj.get("episodes") or []) if int(e.get("index") or 0) == int(ep)), None)
            if ep_obj:
                for c2 in ep_obj.get("clips") or []:
                    if c2.get("id") == clip_id:
                        cl = c2
                        shot = cl.setdefault("shot", shot)
                        break
            shot["bg_image"] = bg_rel
            cl.setdefault("assets", {})["bg"] = bg_rel
            try:
                import shutil

                dest = folder / "bg.png"
                if not dest.exists() or dest.stat().st_mtime < bg_path.stat().st_mtime:
                    shutil.copy2(bg_path, dest)
                cl.setdefault("assets", {})["bg_file"] = str(
                    dest.relative_to(video_dir(self._root(), novel_id))
                )
            except OSError as exc:
                raise RuntimeError(f"片 {clip_id} 无法写入场景 BG：{exc}") from exc
            # 身份稳定 + 每镜变化：face_id 定调，clip_id 拉开构图
            face_seed = (face_refs[0].get("face_id") if face_refs else None) or (locks.get("style") or {}).get(
                "seed", ""
            )
            seed = f"{face_seed}::{clip_id}"
            from app.video.face_weights import (
                REF_ONLY_WEIGHT_DEFAULT,
                bump_weights_on_retry,
                clamp_ref_only,
                default_ip_adapter,
            )

            from app.video.novel_cast import shot_cast_prompt_suffix
            from app.video.render_spec import (
                compose_negative,
                enforce_project_style_prompt,
                project_aspect,
                project_style_id,
                sync_render_style_labels,
            )
            from app.video.providers import image_provider_for_cast, image_provider_for_scene

            proj = sync_render_style_labels(proj)
            locks = proj.get("locks") or locks
            rend = proj.get("render") or {}
            style_id = project_style_id(proj)
            style_suffix = ((locks.get("style") or {}).get("style_suffix") or "").strip()
            anime_mode = style_id in {"anime", "anime_90s", "comic", "ink"}
            # 对白/口型镜：强制近景带脸 framing，避免空场景板 → LatentSync Face not detected
            import re as _re_fr

            from app.video.gates import is_closeup_shot, normalize_closeup_fields

            dialogue = str(
                shot.get("dialogue")
                or shot.get("line")
                or shot.get("tts_text")
                or shot.get("speech")
                or ""
            ).strip()
            speaking = bool(dialogue) or bool(shot.get("needs_lip")) or str(
                shot.get("lip_plan") or shot.get("lip_scheme") or ""
            ).strip().lower() in {"latentsync", "warp", "replace", "external", "h3", "native_audio", "tts_latentsync"}
            if speaking and not anime_mode:
                normalize_closeup_fields(shot, style=style_id)
                if str(shot.get("lip_plan") or "").strip().lower() in {"", "skip"}:
                    shot["lip_plan"] = "latentsync"
                shot["is_closeup"] = True
                shot["mouth_closeup"] = True
                shot["lip_post"] = shot.get("lip_post") or "latentsync"
                # 高危口型镜不得仍标「中景」：景别与 高危 标签对齐
                fr0 = str(shot.get("framing") or "")
                if (not is_closeup_shot(shot)) or _re_fr.search(
                    r"中景|中全景|全景|远景|medium(\s+wide)?|wide|full\s*shot", fr0, _re_fr.I
                ):
                    shot["framing"] = "近景特写，肩以上，面部清晰占画面主体"
                cl["shot"] = shot
            elif (shot.get("mouth_closeup") or shot.get("is_closeup") or shot.get("blink_shot")) and not anime_mode:
                # 已标高危但景别仍中/远景 → 纠正标签，避免 UI「中景 + 高危」矛盾
                fr0 = str(shot.get("framing") or "")
                if _re_fr.search(
                    r"中景|中全景|全景|远景|medium(\s+wide)?|wide|full\s*shot", fr0, _re_fr.I
                ) or not fr0.strip():
                    shot["framing"] = (
                        "大特写，眼部细节"
                        if shot.get("blink_shot")
                        else (
                            "近景特写，嘴部清晰"
                            if shot.get("mouth_closeup")
                            else "近景特写，肩以上，面部清晰占画面主体"
                        )
                    )
                    cl["shot"] = shot
            # FaceID / SDXL-IP：Flux 无 IP 节点。有锁定母版时优先 SDXL IP 喂脸+服装+场景（无视全局 forbid_sdxl）
            import os as _os

            forbid_sdxl_env = (_os.environ.get("AI_VIDEO_FORBID_SDXL") or "1").strip().lower() not in {
                "0",
                "false",
                "no",
            }
            style_lock = locks.get("style") or {}
            forbid_sdxl_style = bool(style_lock.get("forbid_sdxl")) or str(
                style_lock.get("image_engine") or style_lock.get("cast_engine") or ""
            ).strip().lower() in {"flux", "flux.1", "flux-schnell"}
            allow_sdxl_faceid = (_os.environ.get("AI_VIDEO_ALLOW_SDXL") or "").strip().lower() in {
                "1",
                "true",
                "yes",
            } or bool(style_lock.get("allow_sdxl_faceid"))
            locked_masters = [
                f
                for f in face_refs
                if f.get("master_ref") or f.get("faceid_ref") or f.get("ref_images")
            ]
            try:
                from app.video.local_image import ip_adapter_ready

                ip_ready = bool(ip_adapter_ready())
            except Exception:
                ip_ready = False
            # 锁定母版 + IP 就绪 → 强制 SDXL FaceID/IP（Flux 无法挂 --ref）
            identity_needs_sdxl = bool(locked_masters) and not anime_mode and ip_ready
            if identity_needs_sdxl:
                allow_sdxl_faceid = True
            forbid_sdxl = (forbid_sdxl_env or forbid_sdxl_style) and not allow_sdxl_faceid
            # IP-Adapter SDXL vit-h 就绪即视为可锁脸（FaceID-Plus 权重可选）
            faceid_ready = bool(ip_ready and not anime_mode and (identity_needs_sdxl or not forbid_sdxl))
            base_ip = default_ip_adapter(faceid_ready=faceid_ready)
            fails = int(cl.get("face_fail_count") or 0)
            if fails > 0 and faceid_ready:
                base_ip = bump_weights_on_retry(base_ip, attempt=fails)
            base_ip["weight"] = clamp_ref_only(base_ip.get("ref_only_weight") or REF_ONLY_WEIGHT_DEFAULT)
            base_ip["ref_only_weight"] = base_ip["weight"]
            use_faceid_ip = bool(identity_needs_sdxl)
            if use_faceid_ip:
                # IP 只挂脸+服装（场景 BG 后置合成，勿进 IP 以免冲淡身份）
                base_ip.update(
                    {
                        "enabled": True,
                        "required": True,
                        "model": "ip-adapter-sdxl",
                        "allow_sdxl_faceid": True,
                        "storyboard": True,
                        "style": style_id,
                        "forbid_sdxl": False,
                        "faceid_enabled": True,
                        "faceid_weight": float(base_ip.get("faceid_weight") or 0.55),
                        "weight": max(float(base_ip.get("weight") or 0.38), 0.42),
                        "ref_only_weight": max(float(base_ip.get("ref_only_weight") or 0.38), 0.42),
                        # Face 槽 + 服装双绑
                        "master_refs": [
                            x
                            for f in locked_masters
                            for x in (
                                f.get("faceid_ref")
                                or f.get("master_ref")
                                or ((f.get("ref_images") or [None])[0]),
                                f.get("wardrobe_ref") or None,
                            )
                            if x
                        ],
                        "shot_refs": [
                            f.get("master_ref")
                            or f.get("faceid_ref")
                            or ((f.get("ref_images") or [None])[0])
                            for f in locked_masters
                        ],
                        "wardrobe_refs": [
                            f.get("wardrobe_ref")
                            for f in locked_masters
                            if f.get("wardrobe_ref")
                        ],
                        "wardrobe_ids": [
                            f.get("wardrobe_id")
                            for f in locked_masters
                            if f.get("wardrobe_id")
                        ],
                        "bg_ref": bg_rel or "",  # 仅记录；合成走 _composite_scene_bg
                    }
                )
                from app.video.local_image import LocalSDXLImageProvider

                img = LocalSDXLImageProvider()
            elif anime_mode:
                base_ip.update(
                    {
                        "enabled": False,
                        "required": False,
                        "faceid_enabled": False,
                        "faceid_weight": 0.0,
                        "anime_skip_sdxl_ip": True,
                        "anime_sdxl_ok": False,
                        "scene_ref": True,
                        "style": style_id or "anime_90s",
                        "model": "flux-anime",
                    }
                )
                from app.video.flux_adapter import LocalFluxImageProvider, flux_ready

                if not flux_ready():
                    raise RuntimeError("Flux 不可用：分镜禁 SDXL-Turbo 回落，请检查 AI_VIDEO_FLUX_MODEL / torch≥2.6")
                img = LocalFluxImageProvider()
            else:
                # 写实/3D Flux：禁 SDXL IP，但绝不能标 anime_skip（否则 face_lock 误判 anime_prompt）
                base_ip.update(
                    {
                        "enabled": False,
                        "required": False,
                        "faceid_enabled": False,
                        "faceid_weight": 0.0,
                        "anime_skip_sdxl_ip": False,
                        "forbid_sdxl": True,
                        "model": "flux",
                        "style": style_id,
                        # Flux 无 IP-Adapter 节点：母版路径记入 meta，后验 face_sim 绑脸
                        "face_ref_paths": [
                            x
                            for f in face_refs
                            for x in (
                                [f.get("faceid_ref") or f.get("master_ref") or ""]
                                + list(f.get("ref_images") or [])
                            )
                            if x
                        ],
                    }
                )
                from app.video.flux_adapter import LocalFluxImageProvider, flux_ready

                if not flux_ready():
                    raise RuntimeError("Flux 不可用：分镜禁 SDXL-Turbo 回落，请检查 AI_VIDEO_FLUX_MODEL / torch≥2.6")
                img = LocalFluxImageProvider()
            ip = base_ip
            loc = shot.get("location") or shot.get("bg_key") or "scene"
            fr = str(shot.get("framing") or "")
            from app.video.flux_prompt import (
                build_storyboard_english_prompt,
                ensure_pure_english_prompt,
                location_prompt_to_english,
            )
            from app.video.look_bind import shot_intent_first_frame_prompt

            # 中文画面 → 英文视觉 Prompt（挂锁定母版外貌）；禁把人名/场景名当 token
            en_core = build_storyboard_english_prompt(
                shot, locks=locks, style_id=style_id, clip_id=str(clip_id or "")
            )
            intent_core = shot_intent_first_frame_prompt(shot, proj=proj)
            base_vis = en_core or intent_core or str(prompt) or fr or clip_id
            base_vis = ensure_pure_english_prompt(base_vis, shot=shot, locks=locks)
            if speaking and not anime_mode:
                # LatentSync 需要每帧可检脸：禁止空会议室/远景板
                face_framing = (
                    "close-up head-and-shoulders portrait, face large and clearly visible in frame, "
                    "eyes and mouth readable, single subject filling frame, no empty room plate"
                )
                if face_framing not in str(base_vis):
                    base_vis = f"{face_framing}, {base_vis}"
            shot["flux_prompt_en"] = en_core
            fr = str(shot.get("framing") or fr or "")
            fr_en = ensure_pure_english_prompt(fr, shot=shot, locks=locks) or "medium shot"
            loc_en = location_prompt_to_english(str(loc), location_name=str(loc)).split(",")[0]
            bg_hint = (
                f", establish on locked scene BG ({loc_en}), match set lighting, "
                f"characters from locked master face refs only, framing {fr_en}, "
                f"distinct staging for {clip_id}"
            )
            aspect_use = project_aspect(proj)
            # 首帧尺寸=LTX 输入（禁二次缩放）；定妆另 1024² 入库素材库
            from app.video.gates import (
                confirm_first_frame,
                ltx_input_size,
                simplify_shot_for_retry,
            )

            ltx_w, ltx_h = ltx_input_size()
            if isinstance(ip, dict):
                ip["aspect"] = aspect_use
                ip["storyboard"] = True
                ip["style"] = style_id
                ip["ltx_size"] = f"{ltx_w}x{ltx_h}"
                if not use_faceid_ip:
                    ip["forbid_sdxl"] = True
            neg = str(shot.get("negative") or "") or compose_negative(
                style_id, ((locks.get("style") or {}).get("negative_suffix") or "")
            )
            meta: dict[str, Any] = {}
            prompt_full = ""
            gate_ff: dict[str, Any] = {}
            max_ff = 2  # 失败回 Flux ≤2 轮
            for attempt in range(0, max_ff + 1):
                shot_try = shot if attempt == 0 else simplify_shot_for_retry(shot, attempt=attempt)
                if attempt > 0:
                    runlog.log(
                        f"片 {clip_id} 首帧闸失败 → {'FaceID' if use_faceid_ip else 'Flux'} 简化重试 {attempt}/{max_ff}",
                        kind="video",
                    )
                    base_vis = build_storyboard_english_prompt(
                        shot_try, locks=locks, style_id=style_id, clip_id=str(clip_id or "")
                    ) or shot_intent_first_frame_prompt(shot_try, proj=proj) or fr or clip_id
                prompt_full, neg = enforce_project_style_prompt(
                    str(base_vis) + bg_hint,
                    style_id,
                    aspect=aspect_use,
                    negative=neg,
                    style_suffix=style_suffix,
                    video_kind=rend.get("video_kind"),
                )
                prompt_full = ensure_pure_english_prompt(prompt_full, shot=shot_try, locks=locks)
                if attempt > 0:
                    prompt_full = (
                        f"{prompt_full}, {gate_ff.get('simplify_hint') or 'simplified first frame'}"
                    )[:1200]
                    prompt_full = ensure_pure_english_prompt(prompt_full, shot=shot_try, locks=locks)
                if use_faceid_ip and attempt == 0:
                    try:
                        from app.video.ltx_runner import unload_unsloth_video

                        unload_unsloth_video("pre_storyboard_sdxl")
                    except Exception:
                        pass
                    try:
                        from app.video.ltx_worker import serial_unload

                        serial_unload("pre_storyboard_sdxl")
                    except Exception:
                        pass
                gen_kw: dict[str, Any] = {
                    "title": clip_id,
                    "subtitle": prompt_full[:1200],
                    "seed": f"{seed}::ff{attempt}",
                    "face_refs": face_refs,
                    "ip_adapter": ip,
                    "video_root": video_dir(self._root(), novel_id),
                }
                try:
                    import inspect

                    sig = inspect.signature(img.generate).parameters
                    if "negative" in sig:
                        gen_kw["negative"] = neg
                    if "style" in sig:
                        gen_kw["style"] = style_id
                except (TypeError, ValueError):
                    pass
                meta = dict(img.generate(path, **gen_kw) or {})
                all_face_ids = [f.get("face_id") for f in face_refs if f.get("face_id")]
                meta["face_ids"] = list(dict.fromkeys(all_face_ids + list(meta.get("face_ids") or [])))
                prov = str(meta.get("provider") or "")
                err = str(meta.get("error") or "")[:240]
                ok_file = Path(path).is_file() and Path(path).stat().st_size > 2000
                if "placeholder" in prov.lower():
                    raise RuntimeError(f"片 {clip_id} 分镜落到占位图（provider={prov}），禁止出图")
                if not ok_file or meta.get("ok") is False:
                    if attempt >= max_ff:
                        raise RuntimeError(
                            f"片 {clip_id} Flux 首帧失败（provider={prov or 'missing'}）："
                            f"{err or 'no_file'} · 已禁 Wan，请改提示词后重试"
                        )
                    continue
                # Flux 写实：无 IP-Adapter 节点；母版路径后验 face_sim。勿标 anime_prompt。
                if use_faceid_ip:
                    meta["ip_adapter_applied"] = bool(meta.get("ip_adapter_applied"))
                    meta["face_lock_mode"] = meta.get("face_lock_mode") or "sdxl_faceid"
                elif anime_mode:
                    meta["ip_adapter_applied"] = False
                    meta["face_lock_mode"] = "anime_prompt"
                else:
                    meta["ip_adapter_applied"] = False
                    meta["face_lock_mode"] = "flux_master_face_sim"
                meta["style"] = style_id
                meta["anime_mode"] = bool(anime_mode)
                if not self._composite_scene_bg(path, bg_path):
                    raise RuntimeError(f"片 {clip_id} 场景 BG 合成失败：{bg_rel}")
                gate_ff = confirm_first_frame(path, shot=shot_try, proj=proj, meta=meta)
                meta["first_frame_gate"] = gate_ff
                meta["first_frame_attempt"] = attempt
                if gate_ff.get("pass"):
                    shot = shot_try
                    break
                if attempt >= max_ff:
                    issues = ",".join(gate_ff.get("issues") or []) or "first_frame_gate"
                    raise RuntimeError(
                        f"片 {clip_id} 首帧闸未过（{issues}）；已 Flux 简化 {max_ff} 轮仍失败，"
                        f"请降复杂度/拆段后重渲（无 Wan）"
                    )
            meta["bg_composited"] = True
            meta["bg_image"] = bg_rel
            meta["bg_resolved"] = True
            meta["cast_forced"] = True
            meta["asset_versions"] = (cl.get("asset_bind") or {}).get("asset_versions") or shot.get(
                "asset_versions"
            )
            meta["ip_ref_only_weight"] = ip.get("ref_only_weight")
            meta["faceid_enabled"] = bool(ip.get("faceid_enabled"))
            meta["visual_diversified"] = True
            meta["seed_policy"] = "face_id::clip_id"
            meta["prompt"] = str(prompt_full or prompt or "")[:2000]
            meta["ltx_input"] = f"{ltx_w}x{ltx_h}"
            vroot_clip = video_dir(self._root(), novel_id)
            face_refs_used = []
            bind_paths: list[str] = []
            for f in face_refs:
                refs = list(f.get("ref_images") or [])
                master = f.get("faceid_ref") or f.get("master_ref") or (refs[0] if refs else "")
                resolved = []
                for rel in ([master] if master else []) + refs:
                    if not rel:
                        continue
                    p = Path(rel) if Path(rel).is_absolute() else vroot_clip / rel
                    if p.is_file():
                        resolved.append(str(p))
                        bind_paths.append(str(p))
                face_refs_used.append(
                    {
                        "name": f.get("name"),
                        "face_id": f.get("face_id"),
                        "master_ref": master,
                        "ref_images": refs,
                        "resolved_paths": resolved,
                        "asset_version": f.get("asset_version"),
                    }
                )
            meta["face_refs_used"] = face_refs_used
            # Flux 无 IP-Adapter：记录母版是否送达 + face_sim 绑脸成败
            if not use_faceid_ip and face_refs and Path(path).is_file():
                try:
                    from app.video.face_sim import enrich_meta_face_match

                    meta = enrich_meta_face_match(
                        meta, gen_path=Path(path), face_refs=face_refs, video_root=vroot_clip
                    )
                except Exception as _exc:
                    meta["face_bind_error"] = str(_exc)[:200]
            fm = meta.get("face_match")
            bind_ok = bool(bind_paths) and fm is not None and float(fm) >= 0.55
            meta["ip_bind_report"] = {
                "ok": bind_ok,
                "mode": meta.get("face_lock_mode"),
                "ip_adapter_nodes": bool(use_faceid_ip),
                "ip_adapter_applied": bool(meta.get("ip_adapter_applied")),
                "face_refs_passed": bind_paths,
                "face_match": fm,
                "face_match_real": meta.get("face_match_real"),
                "storyboard": str(path),
                "note": (
                    "SDXL IP-Adapter applied"
                    if use_faceid_ip and meta.get("ip_adapter_applied")
                    else (
                        "Flux has no IP-Adapter; face_sim vs master refs"
                        if face_refs
                        else "no face refs bound"
                    )
                ),
            }
            shot["ip_bind_report"] = meta["ip_bind_report"]
            cl["ip_bind_report"] = meta["ip_bind_report"]
            missing_cast = [
                f.get("name") or f.get("face_id")
                for f in face_refs
                if f.get("face_id") and f.get("face_id") not in set(meta.get("face_ids") or [])
            ]
            if missing_cast:
                raise RuntimeError(f"片 {clip_id} 定妆 face_id 未写入分镜：缺 {missing_cast}")
            try:
                if meta["prompt"]:
                    path.with_suffix(".txt").write_text(meta["prompt"], encoding="utf-8")
            except OSError:
                pass
            # 分镜入库素材库分镜区
            rel_sb = str(path.relative_to(video_dir(self._root(), novel_id)))
            cl.setdefault("assets", {})["storyboard"] = rel_sb
            cl.setdefault("assets", {})["storyboard_meta"] = meta
            cl.setdefault("assets", {})["library_storyboard"] = rel_sb
            cl["status"] = "storyboarded"
            if not proj.get("cover"):
                proj["cover"] = "cover.png"
        elif step == "image_review":
            binding = cl.get("face_binding") or resolve_cast_refs(
                shot, locks, video_root=video_dir(self._root(), novel_id)
            )
            asset_meta = dict((cl.get("assets") or {}).get("storyboard_meta") or {})
            sb_rel = (cl.get("assets") or {}).get("storyboard") or ""
            sb_path = video_dir(self._root(), novel_id) / sb_rel if sb_rel else None
            try:
                from app.video.face_sim import face_gate_with_paths

                gate = face_gate_with_paths(
                    binding=binding,
                    asset_meta=asset_meta,
                    provider=(proj.get("providers") or {}).get("image") or "placeholder",
                    kind="image",
                    gen_path=sb_path if sb_path and sb_path.is_file() else None,
                    video_root=video_dir(self._root(), novel_id),
                )
                if gate.get("face_match") is not None:
                    asset_meta["face_match"] = gate.get("face_match")
                    asset_meta["face_match_real"] = gate.get("face_match_real")
                    asset_meta["face_match_method"] = gate.get("face_match_method")
                    cl.setdefault("assets", {})["storyboard_meta"] = asset_meta
            except Exception:
                gate = face_gate(
                    binding=binding,
                    asset_meta=asset_meta,
                    provider=(proj.get("providers") or {}).get("image") or "placeholder",
                    kind="image",
                )
            review = crew_mod.image_review(
                self._crew(),
                shot,
                cl.get("assets", {}).get("storyboard", ""),
                face_gate_result=gate,
            )
            from app.video.render_spec import project_style_id as _style_id_img

            prov_meta = str(asset_meta.get("provider") or "")
            anime_img = (
                bool(asset_meta.get("anime_mode"))
                or asset_meta.get("face_lock_mode") == "anime_prompt"
                or _style_id_img(proj) in {"anime", "anime_90s", "comic", "ink"}
            )
            # 占位/SDXL-fallback-placeholder：有定妆绑定则禁止过审（二次元必须 Flux 真锁脸）
            placeholder_bad = ("placeholder" in prov_meta.lower()) or (
                (proj.get("providers") or {}).get("image") == "placeholder"
            )
            if not gate.get("pass"):
                review["pass"] = False
                review["face_ok"] = False
                review["rework_step"] = "storyboard"
            elif placeholder_bad and (binding.get("bound") or anime_img):
                review["pass"] = False
                review["face_ok"] = False
                review["rework_step"] = "storyboard"
                note = (review.get("notes") or "").strip()
                review["notes"] = (note + " · " if note else "") + (
                    f"占位分镜禁止过审（{prov_meta or 'placeholder'}），须按 locks 定妆 Flux 重画"
                )
            else:
                review["pass"] = True if gate.get("pass") else bool(review.get("pass"))
                review["face_ok"] = bool(gate.get("face_ok"))
            review["face_gate"] = gate
            cl.setdefault("reviews", {})["image"] = review
            if not review.get("pass"):
                cl["status"] = "image_rejected"
                self._handle_review_reject(proj, ep, cl, review=review, default_step="storyboard")
                return
            cl["face_fail_count"] = 0
            cl["review_fail_count"] = 0
            cl["rework_feedback"] = ""
            cl["status"] = "image_approved"
        elif step == "tts":
            from app.video.voice_cast import voice_for_shot

            path = folder / "voice.wav"
            lines = "。".join((shot.get("dialogue_beats") if isinstance(shot.get("dialogue_beats"), list) else []) or [])
            if not lines:
                for b in (proj.get("purify") or {}).get("scenes") or (proj.get("purify") or {}).get("beats") or []:
                    if b.get("id") in {shot.get("beat_id"), shot.get("scene_id")}:
                        lines = "。".join(b.get("dialogue_beats") or []) or (b.get("action") or "")
                        break
            if feedback:
                lines = f"{lines}（{feedback}）" if lines else feedback
            sec = normalize_clip_sec(shot.get("target_sec") or DEFAULT_CLIP_SEC)
            vinfo = voice_for_shot(shot, locks)
            # persist speaker binding on shot so redraw/TTS 重录仍同声
            if vinfo.get("speaker"):
                shot["speaker"] = vinfo["speaker"]
            shot["tts_voice"] = vinfo["voice"]
            cl["shot"] = shot
            tts_meta = {}
            try:
                # EdgeTTSProvider.synthesize 只返回 Path；底层写 .tts.json
                out = tts.synthesize(path, text=lines or clip_id, seconds=sec, voice=vinfo["voice"])
                side = Path(out).with_suffix(".tts.json") if out else path.with_suffix(".tts.json")
                if side.exists():
                    tts_meta = json.loads(side.read_text(encoding="utf-8"))
            except TypeError:
                tts.synthesize(path, text=lines or clip_id, seconds=sec, voice=vinfo["voice"])
            cl.setdefault("assets", {})["tts"] = str(path.relative_to(video_dir(self._root(), novel_id)))
            cl.setdefault("assets", {})["tts_meta"] = {
                "voice": vinfo["voice"],
                "speaker": vinfo.get("speaker"),
                "source": vinfo.get("source"),
                **{k: tts_meta[k] for k in ("provider", "seconds", "padded_to", "error") if k in tts_meta},
            }
            cl["status"] = "voiced"
            runlog.log(
                f"🎙 TTS 集{ep} 片{clip_id} · {vinfo.get('speaker') or '旁白'} → {vinfo['voice']}",
                kind="video",
            )
        elif step == "tts_review":
            review = crew_mod.tts_review(self._crew(), cl, shot)
            tts_prov = (proj.get("providers") or {}).get("tts") or "auto"
            tts_path = video_dir(self._root(), novel_id) / (cl.get("assets") or {}).get("tts", "")
            tts_meta = (cl.get("assets") or {}).get("tts_meta") or {}
            voice_ok = bool(tts_meta.get("voice") or shot.get("tts_voice"))
            file_ok = tts_path.exists() and tts_path.stat().st_size > 44
            # edge-tts：时长/情绪类 LLM 挑剔不挡片；无声线或无文件才硬驳
            if tts_prov == "placeholder":
                review["pass"] = True
                review["notes"] = ((review.get("notes") or "") + " · 占位TTS放行").strip(" ·")
            elif file_ok and voice_ok:
                if not review.get("pass"):
                    note = (review.get("notes") or "").strip()
                    review["notes"] = (note + " · " if note else "") + "edge-tts 已锁定声线并出声，质量意见记录但放行"
                    review["soft_pass"] = True
                review["pass"] = True
            cl.setdefault("reviews", {})["tts"] = review
            if not review.get("pass"):
                cl["status"] = "tts_rejected"
                self._handle_review_reject(proj, ep, cl, review=review, default_step="tts")
                return
            cl["review_fail_count"] = 0
            cl["rework_feedback"] = ""
            cl["status"] = "tts_approved"
        elif step == "render":
            path = folder / "clip.mp4"
            force_render = str(cl.get("status") or "") in {
                "requeued",
                "requeued_review",
                "requeued_face",
                "clip_rejected",
                "needs_rerender",
                "render_failed",
            } or bool(item.get("force")) or bool(cl.get("needs_rerender"))
            # 磁盘已有成片：kenburns/占位禁止跳过，必须重渲
            if path.is_file() and path.stat().st_size > 1024 and not force_render:
                side = load_clip_side_meta(path)
                banned, why = is_banned_assemble_clip(
                    cl, meta=(cl.get("assets") or {}).get("render_meta"), clip_json=side
                )
                if banned:
                    mark_needs_rerender(cl, reason=why or "banned_on_disk", meta=side or None)
                    force_render = True
                    runlog.log(f"♻ 片 {clip_id} 磁盘成片为占位/kenburns（{why}），强制重渲", kind="video")
                else:
                    rel = str(path.relative_to(video_dir(self._root(), novel_id)))
                    cl.setdefault("assets", {})["clip"] = rel
                    if str(cl.get("status") or "") not in {"approved", "assembled", "done"}:
                        cl["status"] = "rendered"
                    self._set_run(
                        novel_id,
                        status="running",
                        step="render",
                        clip_id=clip_id,
                        episode_index=ep,
                        progress=88,
                        clip_progress=88,
                        clip_step="render",
                        clip_step_label="成片视频",
                        message=f"集{ep} 片{clip_id} · 已有成片，跳过",
                    )
                    runlog.log(f"⏭ 已有成片视频，跳过 render {clip_id}", kind="video")
                    return
            self._set_run(
                novel_id,
                status="running",
                step="render",
                clip_id=clip_id,
                episode_index=ep,
                progress=58,
                clip_progress=58,
                clip_step="render",
                clip_step_label="成片视频",
                message=f"集{ep} 片{clip_id} · 腾显存后跑 LTX…",
            )
            # 腾显存给 LTX（写作模型常占 10G+）
            try:
                import urllib.request as _ur

                _ur.urlopen(
                    _ur.Request(
                        "http://127.0.0.1:11434/api/generate",
                        data=json.dumps({"model": "novel-qwen", "keep_alive": 0, "prompt": ""}).encode(),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    ),
                    timeout=15,
                ).read()
            except Exception:
                pass
            self._set_run(
                novel_id,
                status="running",
                step="render",
                clip_id=clip_id,
                episode_index=ep,
                progress=65,
                clip_progress=65,
                clip_step="render",
                clip_step_label="成片视频",
                message=f"集{ep} 片{clip_id} · LTX 成片中…",
            )
            # 成片强制：选材对镜 + 定妆绑定 + 场景BG 压进分镜后再 LTX
            vroot = video_dir(self._root(), novel_id)
            asset_chk = bind_shot_assets(
                shot,
                locks,
                (proj.get("bg_library") or {}),
                video_root=vroot,
            )
            cl["asset_bind"] = asset_chk
            cl["shot"] = shot
            binding = cl.get("face_binding") or self._force_cast_refs_on_disk(
                proj, shot, img=img, novel_id=novel_id
            )
            cl["face_binding"] = binding
            if binding.get("missing") or not (binding.get("bound") or []):
                raise RuntimeError(f"片 {clip_id} 成片缺少定妆：{binding.get('missing') or '无绑定'}")
            bg_rel, bg_path, proj = self._ensure_shot_bg(novel_id, proj, shot, cl)
            # _ensure 可能重载 project
            ep_obj = next((e for e in (proj.get("episodes") or []) if int(e.get("index") or 0) == int(ep)), None)
            if ep_obj:
                for c2 in ep_obj.get("clips") or []:
                    if c2.get("id") == clip_id:
                        cl = c2
                        shot = cl.setdefault("shot", shot)
                        break
            if bg_rel:
                shot["bg_image"] = bg_rel
                cl.setdefault("assets", {})["bg"] = bg_rel
                cl["shot"] = shot
            asset_chk = bind_shot_assets(
                shot,
                proj.get("locks") or locks,
                (proj.get("bg_library") or {}),
                video_root=vroot,
            )
            cl["asset_bind"] = asset_chk
            if asset_chk.get("missing_bg") or not asset_chk.get("face_ids"):
                raise RuntimeError(
                    f"片 {clip_id} 成片选材对镜失败：faces={asset_chk.get('face_ids')} "
                    f"missing_bg={asset_chk.get('missing_bg')}"
                )
            sb_rel = (cl.get("assets") or {}).get("storyboard") or ""
            sb = vroot / sb_rel if sb_rel else folder / "storyboard.png"
            if not sb.is_file():
                raise RuntimeError(f"片 {clip_id} 成片前无分镜图，请先重绘分镜")
            if bg_path and bg_path.is_file():
                try:
                    import shutil

                    dest = folder / "bg.png"
                    shutil.copy2(bg_path, dest)
                    cl.setdefault("assets", {})["bg_file"] = str(dest.relative_to(vroot))
                except OSError:
                    pass
                self._composite_scene_bg(sb, bg_path)
                sb_meta0 = dict((cl.get("assets") or {}).get("storyboard_meta") or {})
                sb_meta0["bg_composited"] = True
                sb_meta0["bg_image"] = bg_rel
                cl.setdefault("assets", {})["storyboard_meta"] = sb_meta0
            au = vroot / (cl.get("assets") or {}).get("tts", "")
            sec = normalize_clip_sec(shot.get("target_sec") or DEFAULT_CLIP_SEC)
            # 运镜/审美真正进成片：normalize camera + I2V note（LTX only）
            from app.video.look_bind import i2v_prompt_for_shot

            from app.video.gates import is_closeup_shot, normalize_closeup_fields
            from app.video.render_spec import is_flux_anime_style, project_style_id as _psid

            style_now = _psid(proj)
            normalize_closeup_fields(shot, style=style_now)
            # 真人特写：LTX 倾向中景构图提示；动漫特写走 warp 等（不 soft skip）
            if is_closeup_shot(shot) and not is_flux_anime_style(style_now):
                shot.setdefault("lip_plan", "latentsync")
                shot["mouth_supersample"] = True
                if str(shot.get("framing") or "") in {"特写", "大特写", "close-up", "ECU"}:
                    # 成片 I2V 提示改中景建立，特写靠后处理/超分
                    shot["framing_ltx"] = "中景"
            cam, i2v_prompt = i2v_prompt_for_shot(
                shot,
                feedback=feedback,
                location=str(shot.get("location") or shot.get("bg_key") or ""),
                proj=proj,
            )
            cam = dict(cam or {})
            cam["lip_plan"] = shot.get("lip_plan") or "latentsync"
            cam["is_closeup"] = bool(shot.get("is_closeup"))
            cam["mouth_closeup"] = bool(shot.get("mouth_closeup"))
            cam["blink_shot"] = bool(shot.get("blink_shot"))
            cam["anime_closeup"] = bool(is_closeup_shot(shot) and is_flux_anime_style(style_now))
            cam["mouth_supersample"] = bool(shot.get("mouth_supersample"))
            if shot.get("framing_ltx"):
                cam["note"] = (
                    f"{cam.get('note') or i2v_prompt}; prefer {shot['framing_ltx']} staging for LTX"
                )[:500]
            shot["camera"] = cam
            cl["shot"] = shot
            face_seed = (binding.get("bound") or [{}])[0].get("face_id") or ""
            meta = vid.render_clip(
                path,
                image=sb if sb.exists() else None,
                audio=au if au.exists() else None,
                seconds=sec,
                title=clip_id,
                seed=face_seed,
                camera=cam or None,
            )
            meta = dict(meta or {})
            banned_out, ban_why = is_banned_assemble_clip(cl, meta=meta)
            if not meta.get("ok") or banned_out:
                raw = str(
                    meta.get("error_message")
                    or meta.get("error")
                    or ban_why
                    or "LTX 成片失败"
                )
                # 无 Wan：提示回 Flux 按镜头意图简化首帧后再喂 LTX
                msg = (
                    f"{raw} · 已禁止回落 Wan/KenBurns；"
                    "请回 Flux 按景别/构图/朝向/姿态简化首帧后重渲 LTX"
                )
                mark_needs_rerender(cl, reason=msg, meta=meta)
                cl["status"] = "render_failed"
                raise RuntimeError(f"集{ep} 片{clip_id} · {msg}")
            meta["i2v_prompt"] = i2v_prompt[:500]
            meta["camera_bound"] = {
                "move": cam.get("move"),
                "intensity": cam.get("intensity"),
                "motion_bucket_id": cam.get("motion_bucket_id"),
            }
            eng = str(meta.get("video_engine") or meta.get("provider") or "")
            self._set_run(
                novel_id,
                status="running",
                step="render",
                clip_id=clip_id,
                episode_index=ep,
                progress=88,
                clip_progress=88,
                clip_step="render",
                clip_step_label="成片视频",
                message=f"集{ep} 片{clip_id} · 成片完成（{eng or 'ok'}）",
            )
            sb_meta = (cl.get("assets") or {}).get("storyboard_meta") or {}
            # LatentSync applied inside LocalVideoProvider (TTS→LatentSync→FFmpeg).
            # Soft-fail：lip_sync=skipped + lip_sync_meta.soft → 记警告，不杀整队。
            lip = str(meta.get("lip_sync") or "")
            lip_meta = meta.get("lip_sync_meta") if isinstance(meta.get("lip_sync_meta"), dict) else {}
            if lip not in ("latentsync", "skipped", "warp", "replace", "external", "h3_native"):
                raise RuntimeError(
                    f"集{ep} 片{clip_id} · 口型方案未生效（{lip or meta.get('error') or 'missing'}）"
                )
            if lip_meta.get("soft") and not lip_meta.get("ok"):
                note = str(lip_meta.get("note") or lip_meta.get("error") or "latentsync_soft_fail")[:300]
                runlog.log(
                    f"⚠️ 集{ep} 片{clip_id} · 口型 soft-fail，成片已用 LTX 原片继续：{note}",
                    kind="warn",
                )
                meta["lip_soft_fail"] = True
                meta["lip_soft_fail_note"] = note
            # 用户口型选择写在 shot/clip；soft-fail 不得改成 skip，也勿把 h3 刷回 latentsync
            user_lip = str(
                shot.get("lip_plan")
                or cl.get("lip_plan")
                or meta.get("requested_lip_plan")
                or meta.get("lip_plan")
                or "latentsync"
            ).strip().lower()
            if user_lip in {"native_audio", "hunyuan", "h3_native"}:
                user_lip = "h3"
            if user_lip in {"tts", "tts+latentsync", "tts_latentsync"}:
                user_lip = "latentsync"
            if user_lip in {"", "skipped"}:
                user_lip = "latentsync"
            if meta.get("lip_soft_fail") and user_lip == "skip":
                # soft-fail 产物里的 skip 是结果不是选择
                user_lip = str(meta.get("requested_lip_plan") or shot.get("lip_post") or "latentsync")
                if user_lip in {"native_audio", "hunyuan", "h3_native"}:
                    user_lip = "h3"
                if user_lip in {"", "skip", "skipped", "tts", "tts+latentsync"}:
                    user_lip = "latentsync"
            meta["requested_lip_plan"] = user_lip
            meta["lip_plan"] = user_lip
            shot["lip_plan"] = user_lip
            shot["lip_scheme"] = user_lip
            cam_raw = shot.get("camera")
            cam_keep = dict(cam_raw) if isinstance(cam_raw, dict) else {}
            cam_keep["lip_plan"] = user_lip
            shot["camera"] = cam_keep
            cl["lip_plan"] = user_lip
            cl["lip_scheme"] = user_lip
            cl["shot"] = shot
            # 成片审要读到二次元锁脸标记；从分镜 meta 继承，避免 render_meta 空导致误闸回修
            meta["face_ids"] = list(sb_meta.get("face_ids") or meta.get("face_ids") or [])
            meta["ip_adapter_applied"] = bool(
                sb_meta.get("ip_adapter_applied") or meta.get("ip_adapter_applied")
            )
            meta["face_lock_mode"] = sb_meta.get("face_lock_mode") or meta.get("face_lock_mode") or ""
            meta["style"] = sb_meta.get("style") or meta.get("style") or ""
            if sb_meta.get("anime_mode") or meta.get("face_lock_mode") == "anime_prompt":
                meta["anime_mode"] = True
                meta["face_lock_mode"] = meta.get("face_lock_mode") or "anime_prompt"
            meta["face_match"] = sb_meta.get(
                "face_match", 1.0 if meta.get("ip_adapter_applied") or meta.get("anime_mode") else 0.0
            )
            meta["target_sec"] = sec
            meta["tts_voice"] = (cl.get("assets") or {}).get("tts_meta", {}).get("voice") or shot.get("tts_voice")
            cl.setdefault("assets", {})["clip"] = str(path.relative_to(video_dir(self._root(), novel_id)))
            cl.setdefault("assets", {})["render_meta"] = meta
            cl.pop("needs_rerender", None)
            cl.pop("needs_rerender_reason", None)
            cl["status"] = "rendered"
        elif step == "clip_review":
            binding = cl.get("face_binding") or resolve_cast_refs(
                shot, locks, video_root=video_dir(self._root(), novel_id)
            )
            render_meta = dict((cl.get("assets") or {}).get("render_meta") or {})
            sb_meta = dict((cl.get("assets") or {}).get("storyboard_meta") or {})
            style_lock = (locks.get("style") or {}) if isinstance(locks.get("style"), dict) else {}
            # 合并分镜 + 项目风格，避免成片 meta 空字段触发 face_ids=[] 误闸
            asset_meta = {
                **sb_meta,
                **render_meta,
                "face_ids": list(
                    render_meta.get("face_ids") or sb_meta.get("face_ids") or []
                ),
                "face_lock_mode": render_meta.get("face_lock_mode")
                or sb_meta.get("face_lock_mode")
                or "",
                "style": render_meta.get("style")
                or sb_meta.get("style")
                or style_lock.get("visual_style")
                or "",
                "visual_style": style_lock.get("visual_style") or sb_meta.get("style") or "",
                "cast_engine": style_lock.get("cast_engine") or "",
                "forbid_sdxl": bool(style_lock.get("forbid_sdxl")),
                "anime_mode": bool(
                    render_meta.get("anime_mode")
                    or sb_meta.get("face_lock_mode") == "anime_prompt"
                    or style_lock.get("visual_style") in {"anime", "anime_90s", "comic", "ink"}
                    or str(style_lock.get("cast_engine") or "").startswith("flux-anime")
                ),
                "ip_adapter_applied": bool(
                    render_meta.get("ip_adapter_applied") or sb_meta.get("ip_adapter_applied")
                ),
            }
            if asset_meta.get("anime_mode") and not asset_meta.get("face_lock_mode"):
                asset_meta["face_lock_mode"] = "anime_prompt"
            gate = face_gate(
                binding=binding,
                asset_meta=asset_meta,
                provider=(proj.get("providers") or {}).get("video") or "placeholder",
                kind="clip",
            )
            # 仅当「分镜已写全员 face_id」而成片 meta 空时放行；缺人仍失败（真锁脸）
            sb_ids = set(sb_meta.get("face_ids") or [])
            need_ids = {b.get("face_id") for b in (binding.get("bound") or []) if b.get("face_id")}
            if (
                not gate.get("pass")
                and asset_meta.get("anime_mode")
                and gate.get("reason") == "ip_adapter_not_applied"
            ):
                gate = {
                    **gate,
                    "pass": True,
                    "face_ok": True,
                    "reason": "anime_prompt_ok",
                    "notes": (gate.get("notes") or "") + " · 二次元跳过 IP 硬闸",
                    "soft_pass": True,
                }
            elif (
                not gate.get("pass")
                and asset_meta.get("anime_mode")
                and gate.get("reason") == "face_ids_not_applied"
                and need_ids
                and need_ids.issubset(sb_ids)
            ):
                # 成片 render_meta 丢字段，但分镜已锁全员 → 治愈 meta，不回修
                asset_meta["face_ids"] = sorted(need_ids)
                gate = {
                    **gate,
                    "pass": True,
                    "face_ok": True,
                    "reason": "anime_prompt_ok",
                    "notes": (gate.get("notes") or "") + " · 沿用分镜全员 face_id（防空 meta 误闸）",
                    "face_ids": sorted(need_ids),
                    "soft_pass": True,
                }
            review = crew_mod.clip_review(self._crew(), cl, face_gate_result=gate)
            # 特写口型/眨眼专项：不通过只回本镜头
            try:
                from app.video.gates import classify_closeup, is_closeup_shot

                cu = classify_closeup(shot)
                lip_mode = str(render_meta.get("lip_sync") or render_meta.get("lip_plan") or "")
                if is_closeup_shot(shot):
                    review.setdefault("closeup_check", {})
                    review["closeup_check"] = {
                        "mouth_closeup": cu.get("mouth_closeup"),
                        "blink_shot": cu.get("blink_shot"),
                        "lip_plan": shot.get("lip_plan") or lip_mode,
                        "lip_sync": lip_mode,
                    }
                    bad = []
                    if cu.get("mouth_closeup") and lip_mode in {"", "skipped", "reserved"}:
                        bad.append("嘴部特写口型未落实")
                    if cu.get("blink_shot") and not str(shot.get("blink_plan") or "").strip():
                        bad.append("眨眼特写缺 blink_plan")
                    if asset_meta.get("anime_mode") and cu.get("is_closeup") and lip_mode == "skipped":
                        bad.append("动漫特写禁止 soft skip")
                    if bad:
                        review["pass"] = False
                        review["closeup_fail"] = bad
                        review["rework_step"] = "render" if "口型" in "".join(bad) else "storyboard"
                        review["rework_scope"] = "clip"
                        review["rework_clip_id"] = clip_id
                        review["notes"] = (
                            str(review.get("notes") or "")
                            + " · 特写专项："
                            + "；".join(bad)
                            + f"（只回片 {clip_id}）"
                        ).strip(" ·")
            except Exception:
                pass
            banned_clip, ban_why = is_banned_assemble_clip(cl, meta=asset_meta)
            if not gate.get("pass"):
                review["pass"] = False
                review["face_ok"] = False
                # 非二次元才回修分镜；已失败过则改回 render，避免 storyboard 死循环
                if int(cl.get("face_fail_count") or 0) >= 1:
                    review["rework_step"] = "render"
                else:
                    review["rework_step"] = "storyboard"
            elif banned_clip:
                # 占位/kenburns：禁止过审；打可重渲标记
                review["pass"] = False
                review["face_ok"] = False
                review["rework_step"] = "render"
                note = (review.get("notes") or "").strip()
                review["notes"] = (note + " · " if note else "") + (
                    f"占位/kenburns 成片禁止过审（{ban_why}），须 LTX 重渲"
                )
                mark_needs_rerender(cl, reason=ban_why or "banned_clip", meta=render_meta)
            else:
                review["pass"] = True if gate.get("pass") else bool(review.get("pass"))
                review["face_ok"] = bool(gate.get("face_ok"))
            review["face_gate"] = gate
            cl.setdefault("reviews", {})["clip"] = review
            # 写回合并后的锁脸字段，供下次审/导出
            if gate.get("pass") and not banned_clip:
                render_meta.update(
                    {
                        "face_ids": asset_meta.get("face_ids") or render_meta.get("face_ids") or [],
                        "face_lock_mode": asset_meta.get("face_lock_mode") or "",
                        "style": asset_meta.get("style") or "",
                        "anime_mode": bool(asset_meta.get("anime_mode")),
                        "ip_adapter_applied": bool(asset_meta.get("ip_adapter_applied")),
                    }
                )
                cl.setdefault("assets", {})["render_meta"] = render_meta
            if not review.get("pass"):
                cl["status"] = "clip_rejected" if not cl.get("needs_rerender") else "needs_rerender"
                self._handle_review_reject(proj, ep, cl, review=review, default_step="render")
                return
            cl["face_fail_count"] = 0
            cl["review_fail_count"] = 0
            cl["rework_feedback"] = ""
            cl.pop("needs_rerender", None)
            cl.pop("needs_rerender_reason", None)
            cl["status"] = "approved"
        else:
            raise RuntimeError(f"未知步骤 {step}")

    def _skip_remaining_clip_steps(self, proj: dict, ep: int, clip_id: str) -> None:
        """Advance cursor past remaining forward steps for this clip (until other clip/assemble)."""
        q = proj.get("queue") or []
        cur = int(proj.get("queue_cursor") or 0)
        while cur < len(q):
            item = q[cur]
            if int(item.get("ep") or 0) == int(ep) and item.get("clip") == clip_id:
                cur += 1
                continue
            break
        proj["queue_cursor"] = cur

    def _handle_review_reject(
        self,
        proj: dict,
        ep: int,
        cl: dict,
        *,
        review: dict,
        default_step: str = "storyboard",
    ) -> None:
        """审查不通过 → 反馈写入 clip，并从指定上一步重跑下游。"""
        clip_id = cl.get("id")
        from_step = str(review.get("rework_step") or default_step)
        if from_step not in CLIP_STEPS:
            from_step = default_step if default_step in CLIP_STEPS else "storyboard"
        feedback = (review.get("feedback") or review.get("notes") or "").strip()
        cl["rework_feedback"] = feedback
        is_face = not review.get("face_ok", True) or "变脸" in (review.get("notes") or "")
        if is_face:
            fails = int(cl.get("face_fail_count") or 0) + 1
            cl["face_fail_count"] = fails
            limit = FACE_FAIL_LIMIT
            pause_status = "face_paused"
        else:
            fails = int(cl.get("review_fail_count") or 0) + 1
            cl["review_fail_count"] = fails
            limit = REVIEW_FAIL_LIMIT
            pause_status = "review_paused"
        notes = review.get("notes") or "审查未过"
        runlog.log(
            f"⛔ 审查未过 集{ep} 片{clip_id} · 第{fails}次 ←回修 {from_step}：{notes}",
            kind="error",
        )
        if fails >= limit:
            cl["status"] = pause_status
            cl["paused_reason"] = notes
            runlog.log(f"片 {clip_id} 连续失败 {fails} 次，已暂停", kind="error")
            return
        start = CLIP_STEPS.index(from_step)
        extra = [{"ep": ep, "clip": clip_id, "step": s} for s in CLIP_STEPS[start:]]
        proj.setdefault("queue", []).extend(extra)
        cl["status"] = "requeued_face" if is_face else "requeued_review"
        proj["status"] = "queued"
        runlog.log(f"本片回修入队：集{ep} 片{clip_id} ← {from_step} · {feedback[:80]}", kind="video")

    def _handle_face_reject(
        self,
        proj: dict,
        ep: int,
        cl: dict,
        *,
        from_step: str,
        review: dict,
    ) -> None:
        review = dict(review or {})
        review.setdefault("rework_step", from_step)
        self._handle_review_reject(proj, ep, cl, review=review, default_step=from_step)

    def _assemble_episode(self, proj: dict, ep: int, vid) -> None:
        episode = next((e for e in proj.get("episodes") or [] if int(e.get("index") or 0) == ep), None)
        if not episode:
            raise RuntimeError(f"没有第{ep}集")
        root = video_dir(self._root(), proj["novel_id"])
        banned_ids: list[str] = []
        # 合集闸：kenburns/占位禁止合入；降级为 needs_rerender
        for c in episode.get("clips") or []:
            rel = (c.get("assets") or {}).get("clip") or ""
            side = load_clip_side_meta(root / rel) if rel else {}
            banned, why = is_banned_assemble_clip(
                c, meta=(c.get("assets") or {}).get("render_meta"), clip_json=side
            )
            if banned:
                mark_needs_rerender(c, reason=why or "assemble_ban", meta=side or None)
                banned_ids.append(str(c.get("id") or "?"))
        missing = [
            c["id"]
            for c in episode.get("clips") or []
            if c.get("status") != "approved" or c.get("needs_rerender")
        ]
        if missing:
            runlog.log(f"⚠ 第{ep}集仍有未过片审/须重渲：{missing}，合集仅拼真成片", kind="video")
        if banned_ids:
            runlog.log(
                f"🚫 第{ep}集合集禁入 kenburns/占位：{banned_ids}（已标 needs_rerender）",
                kind="video",
            )
        paths = []
        included_ids: list[str] = []
        for c in episode.get("clips") or []:
            if c.get("status") != "approved" or c.get("needs_rerender"):
                continue
            rel = (c.get("assets") or {}).get("clip")
            if not rel:
                continue
            p = root / rel
            side = load_clip_side_meta(p)
            banned, _why = is_banned_assemble_clip(
                c, meta=(c.get("assets") or {}).get("render_meta"), clip_json=side
            )
            if banned:
                continue
            paths.append(p)
            included_ids.append(str(c.get("id") or ""))
        if not paths:
            episode["status"] = "awaiting_clips"
            episode["assemble"] = ""
            episode["assemble_meta"] = {
                "ok": False,
                "skipped": True,
                "reason": "no_approved_real_clips" if banned_ids else "no_approved_clips",
                "message": (
                    f"第{ep}集无可合集真成片"
                    + (f"（禁入占位/kenburns：{banned_ids}）" if banned_ids else "")
                    + "；请 LTX 重渲后再合集"
                ),
                "missing_clips": missing,
                "banned_clips": banned_ids,
                "policy": "assemble_ban_kenburns_placeholder",
            }
            runlog.log(
                f"⏭ 第{ep}集合集跳过：无真成片（未过 {len(missing)} · 禁入 {banned_ids}）",
                kind="video",
            )
            return
        out = root / "episodes" / f"E{ep:02d}" / "episode.mp4"
        polish = dict((proj.get("render") or {}).get("polish") or proj.get("polish") or {})
        sub_style = dict(polish.get("subtitle") or {"preset": polish.get("subtitle_preset") or "plain"})
        # P2: dialogue → SRT/ASS → burn-in + optional BGM
        srt_path = root / "episodes" / f"E{ep:02d}" / "episode.srt"
        try:
            from app.video.subtitles import build_episode_srt

            srt_meta = build_episode_srt(episode, out_path=srt_path, style=sub_style)
        except Exception as exc:
            srt_meta = {"ok": False, "error": str(exc)[:200]}
            srt_path = None  # type: ignore
        assemble_kw = {
            "srt_path": srt_path if srt_path and Path(srt_path).is_file() else None,
            "subtitle_style": sub_style,
            "polish": {
                "bgm_enabled": polish.get("bgm_enabled", True),
                "bgm_volume": float(polish.get("bgm_volume") or 0.22),
                "bgm_path": polish.get("bgm_path") or "",
                "sfx_enabled": bool(polish.get("sfx_enabled")),
                "sfx_volume": float(polish.get("sfx_volume") or 0.35),
            },
        }
        # resolve relative bgm_path under video root
        bp = assemble_kw["polish"].get("bgm_path") or ""
        if bp and not Path(bp).is_file():
            cand = root / bp
            assemble_kw["polish"]["bgm_path"] = str(cand) if cand.is_file() else ""
        if hasattr(vid, "assemble"):
            try:
                meta = vid.assemble(out, paths, **assemble_kw)
            except TypeError:
                try:
                    meta = vid.assemble(out, paths, srt_path=assemble_kw["srt_path"])
                except TypeError:
                    meta = vid.assemble(out, paths)
        else:
            meta = vid.assemble(out, paths)
        meta["missing_clips"] = missing
        meta["banned_clips"] = banned_ids
        meta["included_clips"] = included_ids
        meta["policy"] = "assemble_ban_kenburns_placeholder"
        meta["srt_meta"] = srt_meta
        if srt_path and Path(srt_path).is_file():
            episode["subtitles"] = str(Path(srt_path).relative_to(root))
        episode["assemble"] = str(out.relative_to(root))
        episode["assemble_meta"] = meta
        episode["status"] = "assembled" if not missing else "assembled_partial"
        tip = f" · 字幕 {srt_meta.get('cues') or 0} 条" if srt_meta.get("cues") else ""
        runlog.log(
            f"合集完成：第{ep}集 · {len(paths)} 片{tip}"
            + (f" · 缺 {missing}" if missing else "")
            + (f" · 禁入 {banned_ids}" if banned_ids else ""),
            kind="video",
        )

    def _run_episode_review(self, proj: dict, ep: int) -> None:
        episode = next((e for e in proj.get("episodes") or [] if int(e.get("index") or 0) == ep), None)
        if not episode:
            raise RuntimeError(f"没有第{ep}集")
        review = crew_mod.episode_review(
            self._crew(),
            episode,
            assemble_meta=episode.get("assemble_meta") or {},
        )
        # 规则：有 assemble 且至少 1 片 approved → 本集可过（缺片记 notes，不无限回修）
        missing = [c["id"] for c in episode.get("clips") or [] if c.get("status") != "approved"]
        approved_n = sum(1 for c in episode.get("clips") or [] if c.get("status") == "approved")
        has_assemble = bool(episode.get("assemble"))
        if missing and not (has_assemble and approved_n >= 1):
            review["pass"] = False
            review["rework_clips"] = list(dict.fromkeys((review.get("rework_clips") or []) + missing))
            review["rework_step"] = review.get("rework_step") if review.get("rework_step") != "assemble" else "render"
            review["feedback"] = review.get("feedback") or f"未通过片需回修：{missing}"
            review["notes"] = (review.get("notes") or "") + f" · 缺片/未过审 {missing}"
        elif has_assemble and approved_n >= 1:
            if missing:
                note = (review.get("notes") or "").strip()
                review["notes"] = (note + " · " if note else "") + f"已有合集（{approved_n}片），缺 {missing} 记档放行"
            review["pass"] = True
        episode.setdefault("reviews", {})["episode"] = review
        if review.get("pass"):
            episode["status"] = "approved"
            runlog.log(f"✅ 合集审通过：第{ep}集", kind="video")
            return
        fails = int(episode.get("episode_fail_count") or 0) + 1
        episode["episode_fail_count"] = fails
        notes = review.get("notes") or "合集审未过"
        runlog.log(f"⛔ 合集审未过 第{ep}集 · 第{fails}次：{notes}", kind="error")
        if fails >= REVIEW_FAIL_LIMIT:
            episode["status"] = "episode_paused"
            episode["paused_reason"] = notes
            return
        rework_clips = [c for c in (review.get("rework_clips") or []) if c]
        step = str(review.get("rework_step") or "render")
        extra: list[dict] = []
        if rework_clips:
            from_step = step if step in CLIP_STEPS else "render"
            start = CLIP_STEPS.index(from_step)
            for cid in rework_clips:
                cl = self._find_clip(proj, ep, cid)
                if cl:
                    cl["rework_feedback"] = review.get("feedback") or notes
                    cl["status"] = "requeued_review"
                for s in CLIP_STEPS[start:]:
                    extra.append({"ep": ep, "clip": cid, "step": s})
            extra.append({"ep": ep, "clip": "*", "step": "assemble"})
            extra.append({"ep": ep, "clip": "*", "step": "episode_review"})
        else:
            # 仅重合成 + 再审
            extra = [
                {"ep": ep, "clip": "*", "step": "assemble"},
                {"ep": ep, "clip": "*", "step": "episode_review"},
            ]
        proj.setdefault("queue", []).extend(extra)
        episode["status"] = "requeued_episode"
        proj["status"] = "queued"
        runlog.log(f"合集回修入队：第{ep}集 · clips={rework_clips or ['assemble-only']}", kind="video")

    def retry_clip(
        self,
        novel_id: str,
        *,
        ep: int,
        clip_id: str,
        from_step: str = "storyboard",
        note: str = "",
    ) -> dict:
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            cl = self._find_clip(proj, ep, clip_id)
            if not cl:
                raise RuntimeError("找不到该片")
            if from_step not in CLIP_STEPS:
                raise RuntimeError("from_step 无效")
            suggestion = (note or "").strip()
            if suggestion:
                # 库卡编辑后的全文 prompt → 直接写回 shot；短建议仍作 rework_feedback
                prev = (cl.get("rework_feedback") or "").strip()
                cl["manual_rework_note"] = suggestion
                if len(suggestion) >= 40:
                    shot = dict(cl.get("shot") or {})
                    shot["prompt"] = suggestion
                    shot["visual"] = suggestion
                    cl["shot"] = shot
                    cl["rework_feedback"] = ""
                else:
                    cl["rework_feedback"] = suggestion
                if prev and prev != suggestion:
                    cl["rework_feedback_prev"] = prev
            # 从分镜起重跑：短/弱画面强制 cinematic 扩写（不改台词）
            if from_step == "storyboard":
                from app.video.prompt_expand import ensure_cinematic_shot, prompt_needs_cinematic

                shot = dict(cl.get("shot") or {})
                # 已用库卡全文 prompt 覆盖时不再 LLM 扩写冲掉编辑
                if len(suggestion) < 40 and prompt_needs_cinematic(shot.get("prompt") or shot.get("visual")):
                    _e, sc, _c = self._find_screenplay_clip(proj, ep, clip_id)
                    ensure_cinematic_shot(
                        shot,
                        crew=self._crew(),
                        scene=sc or {},
                        note=suggestion or "再生成本片：短/弱画面强制 cinematic 扩写",
                        use_llm=True,
                        force=True,
                    )
                    cl["shot"] = shot
            extra = [{"ep": ep, "clip": clip_id, "step": s} for s in CLIP_STEPS[CLIP_STEPS.index(from_step) :]]
            # 保证该集末尾仍有合集
            extra.append({"ep": ep, "clip": "*", "step": "assemble"})
            extra.append({"ep": ep, "clip": "*", "step": "episode_review"})
            proj.setdefault("queue", []).extend(extra)
            cl["status"] = "requeued"
            # 成片/重绘一点：集立刻离开「通过」
            episode = None
            for e in proj.get("episodes") or []:
                if int(e.get("index") or 0) == int(ep):
                    episode = e
                    break
            if episode is not None:
                self._clear_episode_passed(episode, reset_clip_ids={str(clip_id)})
                cl["status"] = "requeued"
            proj["status"] = "queued"
            proj["generating_ep"] = int(ep)
            proj["phase"] = "queue"
            save_project(self._root(), proj)
            tip = f" · 建议：{suggestion[:80]}" if suggestion else ""
            runlog.log(f"重跑入队：集{ep} 片{clip_id} 从 {from_step}{tip}", kind="video")
            return proj

    def _screenplay_scene_by_clip(self, proj: dict, ep: int) -> dict[str, dict]:
        """Map clip_id → scene dict for one episode (Agent expand context)."""
        out: dict[str, dict] = {}
        sp = proj.get("screenplay") or {}
        for episode in sp.get("episodes") or []:
            if int(episode.get("index") or 0) != int(ep):
                continue
            for scene in episode.get("scenes") or []:
                for clip in scene.get("clips") or []:
                    cid = str(clip.get("id") or "")
                    if cid:
                        out[cid] = scene
        return out

    def _find_screenplay_clip(self, proj: dict, ep: int, clip_id: str) -> tuple[dict | None, dict | None, dict | None]:
        sp = proj.get("screenplay") or {}
        for episode in sp.get("episodes") or []:
            if int(episode.get("index") or 0) != int(ep):
                continue
            for scene in episode.get("scenes") or []:
                for clip in scene.get("clips") or []:
                    if str(clip.get("id") or "") == str(clip_id):
                        return episode, scene, clip
        return None, None, None

    def save_screenplay(self, novel_id: str, screenplay: dict) -> dict:
        """Persist edited video screenplay (集→场→片)."""
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            if not isinstance(screenplay, dict) or not screenplay.get("episodes"):
                raise RuntimeError("screenplay 无效：需要 episodes")
            screenplay = dict(screenplay)
            screenplay["format"] = "video_screenplay"
            clip_n = 0
            eps_out = []
            for ep in screenplay.get("episodes") or []:
                ep = dict(ep or {})
                # 提纯页编辑的 script_text → 结构
                if str(ep.get("script_text") or "").strip():
                    ep = crew_mod.apply_episode_script_text(ep, str(ep.get("script_text") or ""))
                elif not str(ep.get("script_text") or "").strip():
                    ep["script_text"] = crew_mod.format_episode_script_text(ep)
                n = 0
                for sc in ep.get("scenes") or []:
                    n += len(sc.get("clips") or [])
                ep["clip_count"] = n
                clip_n += n
                eps_out.append(ep)
            screenplay["episodes"] = eps_out
            screenplay["clip_count"] = clip_n
            screenplay["episode_count"] = len(eps_out)
            proj["screenplay"] = screenplay
            # 同步集数展示
            if eps_out:
                self._sync_episode_count_fields(
                    proj,
                    len(eps_out),
                    ep_sec=int(screenplay.get("episode_sec") or proj.get("episode_sec") or 120),
                    lock=bool(proj.get("episode_count_locked")),
                )
            save_project(self._root(), proj)
            runlog.log(
                f"剧本已保存：{screenplay['episode_count']} 集 · {clip_n} 片",
                kind="video",
            )
            return proj

    def update_screenplay_clip(
        self,
        novel_id: str,
        *,
        ep: int,
        clip_id: str,
        visual: str | None = None,
        dialogue: str | None = None,
        target_sec: float | None = None,
        flux_prompt: str | None = None,
        note: str = "",
        cast: list[str] | None = None,
        location: str | None = None,
        lip_plan: str | None = None,
        locked: bool | None = None,
        rewrite: bool = False,
        expand: bool = False,
        regenerate: bool = False,
        from_step: str = "storyboard",
    ) -> dict:
        """Edit one screenplay clip; optional LLM rewrite/expand; optional queue regen."""
        from app.video.face_lock import normalize_clip_sec
        from app.video.prompt_expand import expand_shot_inplace, llm_expand_clip, prompt_too_short

        def _clamp_ui_sec(v: float | None) -> float | None:
            """集详情片长：1–5s，超限夹到 5。"""
            if v is None:
                return None
            try:
                sec = float(v)
            except (TypeError, ValueError):
                return None
            return max(1.0, min(5.0, sec))

        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            self._ensure_screenplay(proj, save=False)
            episode, scene, clip = self._find_screenplay_clip(proj, ep, clip_id)
            if not clip:
                raise RuntimeError("剧本中找不到该片")
            suggestion = (note or "").strip()
            if rewrite and suggestion:
                rewritten = crew_mod.rewrite_screenplay_clip(
                    self._crew(), clip, note=suggestion, scene=scene or {}
                )
                clip.clear()
                clip.update(rewritten)
            elif expand:
                if visual is not None:
                    clip["visual"] = visual
                if dialogue is not None:
                    clip["dialogue"] = dialogue
                ui_sec = _clamp_ui_sec(target_sec)
                if ui_sec is not None:
                    clip["target_sec"] = ui_sec
                if flux_prompt is not None:
                    clip["flux_prompt"] = str(flux_prompt).strip()
                    clip["prompt"] = clip["flux_prompt"] or clip.get("prompt") or ""
                if suggestion:
                    clip["note"] = suggestion
                expanded = llm_expand_clip(
                    self._crew(), clip, scene=scene or {}, note=suggestion or "自动扩写视觉+景别+运镜"
                )
                clip.clear()
                clip.update(expanded)
            else:
                if visual is not None:
                    clip["visual"] = visual
                if dialogue is not None:
                    from app.video.crew import sanitize_clip_dialogue

                    clip["dialogue"] = sanitize_clip_dialogue(dialogue)
                ui_sec = _clamp_ui_sec(target_sec)
                if ui_sec is not None:
                    clip["target_sec"] = ui_sec
                if flux_prompt is not None:
                    fp = str(flux_prompt).strip()
                    clip["flux_prompt"] = fp
                    if fp:
                        clip["prompt"] = fp
                if suggestion:
                    clip["note"] = suggestion
            # 角色/场景绑定（素材库）；可手改
            if cast is not None:
                names = [str(n).strip() for n in cast if str(n).strip()]
                clip["cast"] = names
            if location is not None:
                clip["location"] = str(location).strip()
            if lip_plan is not None:
                from app.video.gates import LIP_PLANS, normalize_closeup_fields

                plan = str(lip_plan or "").strip().lower()
                if plan in {"native_audio", "hunyuan", "h3_native"}:
                    plan = "h3"
                if plan in {"tts", "tts+latentsync", "tts_latentsync"}:
                    plan = "latentsync"
                if plan == "skipped":
                    plan = "latentsync"
                dlg_now = str(clip.get("dialogue") or "").strip()
                # 有台词默认 latentsync；仅当 UI 显式选 skip 才保留；勿静默吞掉 h3
                if not plan or plan not in LIP_PLANS:
                    plan = "latentsync" if dlg_now else "latentsync"
                if plan in LIP_PLANS:
                    clip["lip_plan"] = plan
                    clip["lip_scheme"] = plan
                    clip["lip_plan_explicit_skip"] = plan == "skip"
            # Sync into queued episode clip shot if already built
            live = self._find_clip(proj, ep, clip_id)
            if live is not None:
                from app.video.crew import sanitize_clip_dialogue

                shot = dict(live.get("shot") or {})
                visual_t = (clip.get("visual") or "").strip()
                dialogue_t = sanitize_clip_dialogue(clip.get("dialogue") or "")
                clip["dialogue"] = dialogue_t
                flux_t = (clip.get("flux_prompt") or "").strip()
                prompt = flux_t or visual_t or (clip.get("prompt") or "")
                if dialogue_t and dialogue_t not in prompt:
                    prompt = f"{prompt}。台词：{dialogue_t}" if prompt else f"台词：{dialogue_t}"
                shot["visual"] = visual_t
                shot["dialogue"] = dialogue_t
                if flux_t:
                    shot["flux_prompt"] = flux_t
                shot["prompt"] = prompt or shot.get("prompt") or ""
                if cast is not None:
                    shot["cast"] = list(clip.get("cast") or [])
                if location is not None:
                    shot["location"] = str(clip.get("location") or "").strip()
                    if shot["location"]:
                        shot["bg_key"] = shot["location"]
                # 显式 lip_plan（含 h3）必须写入 shot/camera；勿因假值跳过
                if lip_plan is not None or clip.get("lip_plan"):
                    from app.video.gates import normalize_closeup_fields

                    plan = str(clip.get("lip_plan") or lip_plan or "").strip().lower()
                    if plan in {"native_audio", "hunyuan", "h3_native"}:
                        plan = "h3"
                    if plan in {"tts", "tts+latentsync", "tts_latentsync", "skipped"}:
                        plan = "latentsync"
                    explicit_skip = bool(clip.get("lip_plan_explicit_skip")) or plan == "skip"
                    if plan:
                        shot["lip_plan"] = plan
                        shot["lip_scheme"] = plan
                        shot["lip_post"] = plan if plan != "skip" else "skip"
                        shot["lip_plan_explicit_skip"] = explicit_skip
                        cam_raw = shot.get("camera")
                        cam = dict(cam_raw) if isinstance(cam_raw, dict) else {}
                        cam["lip_plan"] = plan
                        shot["camera"] = cam
                        live["lip_plan"] = plan
                        live["lip_scheme"] = plan
                        live["lip_plan_explicit_skip"] = explicit_skip
                        normalize_closeup_fields(shot, style=(proj.get("style_locked") or ""))
                        # 保留用户选择：normalize 后若被改掉则写回（禁止静默刷回 latentsync）
                        if plan in {"latentsync", "h3", "warp", "replace", "external", "skip", "native_audio"}:
                            shot["lip_plan"] = plan
                            shot["lip_scheme"] = plan
                            shot["lip_post"] = plan if plan != "skip" else "skip"
                            cam["lip_plan"] = plan
                            shot["camera"] = cam
                            live["lip_plan"] = plan
                        elif dialogue_t:
                            shot["lip_plan"] = "latentsync"
                            shot["lip_scheme"] = "latentsync"
                            cam["lip_plan"] = "latentsync"
                            shot["camera"] = cam
                            live["lip_plan"] = "latentsync"
                # 成片队列仍走 normalize；剧本侧保留 UI 1–5s
                shot["target_sec"] = normalize_clip_sec(clip.get("target_sec") or 10)
                if clip.get("emotion"):
                    shot["emotion"] = clip.get("emotion")
                if clip.get("framing"):
                    shot["framing"] = clip.get("framing")
                if clip.get("suggested_move"):
                    shot["suggested_move"] = clip.get("suggested_move")
                    shot["movement"] = clip.get("suggested_move")
                if suggestion:
                    shot["screenplay_note"] = suggestion
                    live["manual_rework_note"] = suggestion
                    live["rework_feedback"] = suggestion
                if expand or prompt_too_short(shot.get("prompt") or shot.get("visual")):
                    expand_shot_inplace(shot, force=True)
                    clip["visual"] = shot.get("visual") or clip.get("visual")
                    clip["prompt"] = shot.get("prompt")
                    clip["framing"] = shot.get("framing") or clip.get("framing")
                    clip["suggested_move"] = shot.get("suggested_move") or clip.get("suggested_move")
                live["shot"] = shot
                live["prompt_gate"] = {
                    "pass": not prompt_too_short(shot.get("prompt") or shot.get("visual")),
                    "expanded": True,
                }
                if locked is not None:
                    live["locked"] = bool(locked)
                    live["first_frame_locked"] = bool(locked)
                    if locked and (live.get("assets") or {}).get("storyboard"):
                        live["status"] = live.get("status") or "storyboarded"
            elif locked is not None:
                clip["locked"] = bool(locked)
            save_project(self._root(), proj)
            tip = "扩写" if expand else ("重写" if rewrite else "保存")
            runlog.log(f"剧本片{tip}：集{ep} {clip_id}", kind="video")
            if regenerate:
                if live is None:
                    raise RuntimeError("尚未开拍建队列，请先确认提纯；剧本已保存")
                if from_step not in CLIP_STEPS:
                    raise RuntimeError("from_step 无效")
                # 再生成本片：未手动扩写时，短/弱画面仍强制 cinematic（不改台词）
                if from_step == "storyboard" and not expand:
                    from app.video.prompt_expand import ensure_cinematic_shot, prompt_needs_cinematic

                    shot = dict(live.get("shot") or {})
                    if prompt_needs_cinematic(shot.get("prompt") or shot.get("visual") or clip.get("visual")):
                        ensure_cinematic_shot(
                            shot,
                            crew=self._crew(),
                            scene=scene or {},
                            note=suggestion or "再生成本片：短/弱画面强制 cinematic 扩写",
                            use_llm=True,
                            force=True,
                        )
                        # sync visual back; keep dialogue
                        dlg = clip.get("dialogue")
                        if shot.get("visual"):
                            clip["visual"] = shot.get("visual")
                        if shot.get("prompt"):
                            clip["prompt"] = shot.get("prompt")
                        if dlg is not None:
                            shot["dialogue"] = dlg
                            clip["dialogue"] = dlg
                        live["shot"] = shot
                extra = [
                    {"ep": ep, "clip": clip_id, "step": s}
                    for s in CLIP_STEPS[CLIP_STEPS.index(from_step) :]
                ]
                extra.append({"ep": ep, "clip": "*", "step": "assemble"})
                extra.append({"ep": ep, "clip": "*", "step": "episode_review"})
                proj.setdefault("queue", []).extend(extra)
                live["status"] = "requeued"
                proj["status"] = "queued"
                save_project(self._root(), proj)
                runlog.log(f"剧本片再生成入队：集{ep} {clip_id} ← {from_step}", kind="video")
            return proj

    def rewrite_episode(self, novel_id: str, *, ep: int, note: str = "") -> dict:
        """导演按本集时长重规划片数/秒数/提示词，写回 screenplay 并重建本集生产切片。"""
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            self._ensure_screenplay(proj, save=False)
            sp = dict(proj.get("screenplay") or {})
            episodes = list(sp.get("episodes") or [])
            target = None
            for i, e in enumerate(episodes):
                if int(e.get("index") or 0) == int(ep):
                    target = e
                    idx = i
                    break
            if target is None:
                raise RuntimeError(f"剧本中找不到第 {ep} 集")
            plan = dict(proj.get("episode_plan") or {})
            ep_sec = int(
                proj.get("episode_sec")
                or plan.get("episode_sec")
                or (proj.get("duration") or {}).get("episode_sec")
                or target.get("target_sec")
                or 60
            )
            clip_sec = int(plan.get("clip_sec") or sp.get("clip_sec") or 10)
            # 参考建议可传；真正片数由导演 Agent 按 ep_sec 定
            clips_hint = plan.get("clips_per_episode_suggest") or plan.get("clips_per_episode")
            try:
                clips_hint = int(clips_hint) if clips_hint is not None else None
            except (TypeError, ValueError):
                clips_hint = None
            rewritten = crew_mod.rewrite_screenplay_episode(
                self._crew(),
                target,
                note=note or "",
                clips_target=clips_hint,
                clip_sec=clip_sec,
                episode_sec=ep_sec,
                densify=True,
                locks=dict(proj.get("locks") or {}),
            )
            episodes[idx] = rewritten
            sp["episodes"] = episodes
            sp["clip_count"] = sum(int(e.get("clip_count") or 0) for e in episodes)
            sp["episode_sec"] = ep_sec
            proj["screenplay"] = sp
            # 重建本集生产 clips（片数可能变多，不能只按旧 id 对齐）
            live = next((e for e in (proj.get("episodes") or []) if int(e.get("index") or 0) == int(ep)), None)
            if live is None:
                live = {"index": int(ep), "title": rewritten.get("title") or f"第{ep}集", "clips": []}
                proj.setdefault("episodes", []).append(live)
            prev_by_id = {str(c.get("id") or ""): c for c in (live.get("clips") or [])}
            new_clips = []
            for sc in rewritten.get("scenes") or []:
                for src in sc.get("clips") or []:
                    cid = str(src.get("id") or "")
                    old = prev_by_id.get(cid) or {}
                    shot = dict(old.get("shot") or {})
                    for k in ("visual", "dialogue", "framing", "emotion", "target_sec", "cast", "location", "suggested_move"):
                        if src.get(k) is not None:
                            shot[k] = src.get(k)
                    prompt = (src.get("prompt") or src.get("visual") or shot.get("prompt") or "").strip()
                    dlg = (src.get("dialogue") or "").strip()
                    if dlg and dlg not in prompt:
                        prompt = f"{prompt}. Dialogue: {dlg}" if prompt else f"Dialogue: {dlg}"
                    shot["prompt"] = prompt
                    shot["scene_id"] = sc.get("id")
                    shot["shot_id"] = cid
                    shot["episode"] = int(ep)
                    if src.get("note"):
                        shot["screenplay_note"] = src.get("note")
                    assets = dict(old.get("assets") or {})
                    if src.get("bg_image"):
                        assets["bg"] = src.get("bg_image")
                    new_clips.append(
                        {
                            "id": cid,
                            "scene_id": sc.get("id"),
                            "beat_id": sc.get("id"),
                            "shot": shot,
                            "status": old.get("status") if (old.get("assets") or {}).get("clip") else "ready",
                            "locked": bool(old.get("locked")),
                            "face_fail_count": int(old.get("face_fail_count") or 0),
                            "review_fail_count": int(old.get("review_fail_count") or 0),
                            "assets": assets,
                            "reviews": old.get("reviews") or {},
                            "rework_feedback": old.get("rework_feedback") or "",
                            "manual_rework_note": src.get("note") or old.get("manual_rework_note") or "",
                        }
                    )
            live["clips"] = new_clips
            live["title"] = rewritten.get("title") or live.get("title") or f"第{ep}集"
            live["target_sec"] = rewritten.get("target_sec") or ep_sec
            live.setdefault("reviews", {})["rewrite"] = {
                "note": rewritten.get("rewrite_note") or note,
                "clips": rewritten.get("clip_count") or len(new_clips),
                "planned_by": rewritten.get("planned_by") or "director_agent",
            }
            save_project(self._root(), proj)
            runlog.log(
                f"集重写：第{ep}集 · {len(new_clips)} 片 · 时长{ep_sec}s"
                + (f" · 建议：{(note or '')[:60]}" if note else ""),
                kind="video",
            )
            return proj

    def review_episode(self, novel_id: str, *, ep: int, note: str = "") -> dict:
        """审查单集剧本切片，结果写入 episode.reviews.screenplay。"""
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            self._ensure_screenplay(proj, save=False)
            sp_ep = None
            for e in (proj.get("screenplay") or {}).get("episodes") or []:
                if int(e.get("index") or 0) == int(ep):
                    sp_ep = e
                    break
            if sp_ep is None:
                raise RuntimeError(f"剧本中找不到第 {ep} 集")
            live = next((e for e in (proj.get("episodes") or []) if int(e.get("index") or 0) == int(ep)), None)
            review = crew_mod.review_screenplay_episode(
                self._crew(), sp_ep, prod_episode=live or {}, note=note or ""
            )
            # mark problem clips
            bad = {str(x) for x in (review.get("fix_clips") or []) if x}
            for issue in review.get("issues") or []:
                if isinstance(issue, dict) and issue.get("clip_id"):
                    bad.add(str(issue["clip_id"]))
            if live:
                for cl in live.get("clips") or []:
                    cid = str(cl.get("id") or "")
                    if cid in bad:
                        cl["review_flag"] = "issue"
                    elif cl.get("review_flag") == "issue":
                        cl.pop("review_flag", None)
                live.setdefault("reviews", {})["screenplay"] = review
            sp_ep = dict(sp_ep)
            sp_ep["review"] = review
            # write back into screenplay
            eps = list((proj.get("screenplay") or {}).get("episodes") or [])
            for i, e in enumerate(eps):
                if int(e.get("index") or 0) == int(ep):
                    eps[i] = {**e, "review": review}
                    break
            sp = dict(proj.get("screenplay") or {})
            sp["episodes"] = eps
            proj["screenplay"] = sp
            save_project(self._root(), proj)
            runlog.log(
                f"集审查：第{ep}集 · {'过' if review.get('pass') else '驳'} · 分{review.get('score')}"
                f" · 问题{(review.get('issues') or [])[:3]}",
                kind="video",
            )
            return {"project": proj, "review": review, "ep": ep}

    def review_all_episodes(self, novel_id: str, *, note: str = "") -> dict:
        """全集审查：逐集 review_episode，汇总。"""
        proj = load_project(self._root(), novel_id)
        self._ensure_screenplay(proj, save=False)
        indices = [
            int(e.get("index") or 0)
            for e in (proj.get("screenplay") or {}).get("episodes") or []
            if int(e.get("index") or 0) > 0
        ]
        if not indices:
            indices = [int(e.get("index") or 0) for e in (proj.get("episodes") or []) if int(e.get("index") or 0) > 0]
        results = []
        for ei in indices:
            try:
                out = self.review_episode(novel_id, ep=ei, note=note)
                results.append({"ep": ei, "review": out.get("review")})
            except RuntimeError as exc:
                results.append({"ep": ei, "error": str(exc)})
        passed = sum(1 for r in results if (r.get("review") or {}).get("pass"))
        summary = {
            "pass": passed == len(results) and len(results) > 0,
            "passed": passed,
            "total": len(results),
            "results": results,
            "by": "all_episodes_screenplay_review",
        }
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            proj.setdefault("reviews", {})["episodes_all"] = summary
            save_project(self._root(), proj)
        runlog.log(f"全集审查：{passed}/{len(results)} 通过", kind="video")
        return {"project": proj, "summary": summary}

    def update_plan(
        self,
        novel_id: str,
        *,
        episode_count: int | None = None,
        episode_min: int | None = None,
        episode_sec: int | None = None,
        polish: dict | None = None,
        aspect: str | None = None,
        style: str | None = None,
        resolution: str | None = None,
        video_kind: str | None = None,
        portrait_mode: str | None = None,
    ) -> dict:
        """Persist 集数 / 每集分钟 / 画幅风格 / 精修；总时长 = 集数 × 每集分钟。"""
        with self._lock(novel_id):
            proj = self.create_or_open(novel_id)
            rend = dict(proj.get("render") or {})
            if aspect:
                rend["aspect"] = str(aspect)
            if style:
                from app.video.render_spec import STYLE_PRESETS, normalize_style

                sid = normalize_style(style)
                rend["style"] = sid
                rend["style_label"] = STYLE_PRESETS[sid]["label"]
                # Explicit plan/confirm choice must stick; do not leave stale live lock.
                proj["style_locked"] = sid
            if resolution:
                rend["resolution"] = str(resolution)
            if video_kind:
                rend["video_kind"] = str(video_kind)
            if portrait_mode:
                rend["portrait_mode"] = str(portrait_mode)
            if polish is not None and isinstance(polish, dict):
                cur = dict(rend.get("polish") or {})
                if "bgm_enabled" in polish:
                    cur["bgm_enabled"] = bool(polish["bgm_enabled"])
                if "bgm_volume" in polish:
                    try:
                        cur["bgm_volume"] = max(0.0, min(1.0, float(polish["bgm_volume"])))
                    except (TypeError, ValueError):
                        pass
                if "sfx_enabled" in polish:
                    cur["sfx_enabled"] = bool(polish["sfx_enabled"])
                if "sfx_volume" in polish:
                    try:
                        cur["sfx_volume"] = max(0.0, min(1.0, float(polish["sfx_volume"])))
                    except (TypeError, ValueError):
                        pass
                preset = str(polish.get("subtitle_preset") or (polish.get("subtitle") or {}).get("preset") or "").strip()
                if preset in {"plain", "highlight", "hero"}:
                    cur["subtitle_preset"] = preset
                    cur["subtitle"] = {"preset": preset}
                rend["polish"] = cur
                proj["polish"] = cur
            if aspect or style or resolution or video_kind or portrait_mode or polish is not None:
                proj["render"] = rend
            # 用户填写的集数优先；保存即锁定，heal 不得改数
            if episode_count is not None:
                ep_n = int(episode_count)
            else:
                ep_n = int(proj.get("episode_count_target") or proj.get("episode_count") or 1)
            ep_n = max(1, min(60, ep_n))
            if episode_min is not None:
                mins = max(1, min(10, int(episode_min)))
                ep_sec = mins * 60
            elif episode_sec is not None:
                ep_sec = max(30, min(600, int(episode_sec)))
            else:
                ep_sec = int(proj.get("episode_sec") or (proj.get("duration") or {}).get("episode_sec") or 120)
                ep_sec = max(30, min(600, ep_sec))
            # 显式改集数/分钟 → 锁定；仅改 polish 时沿用已有 lock
            lock = episode_count is not None or episode_min is not None or episode_sec is not None
            if not lock:
                lock = bool(proj.get("episode_count_locked") or (proj.get("episode_plan") or {}).get("user_locked"))
            self._sync_episode_count_fields(proj, ep_n, ep_sec=ep_sec, lock=lock)
            self._rebuild_episode_shells(proj, ep_n)
            total_sec = ep_n * ep_sec
            save_project(self._root(), proj)
            self._sync_novel_pointer(novel_id, proj)
            runlog.log(
                f"规划已保存：{ep_n} 集 × {ep_sec // 60} 分钟 = 总 {total_sec // 60} 分钟（{total_sec}s）"
                + (" · 已锁定" if lock else ""),
                kind="video",
            )
            return proj

    def set_cover_gate(
        self,
        novel_id: str,
        *,
        accepted: bool = True,
        notes: str = "",
    ) -> dict:
        """Human gate for cover / title card before export."""
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            gate = dict(proj.get("cover_gate") or {})
            if not proj.get("cover"):
                raise RuntimeError("尚无封面可确认")
            gate["path"] = proj.get("cover") or gate.get("path") or "cover.png"
            gate["status"] = "approved" if accepted else "rejected"
            gate["notes"] = (notes or "").strip()
            gate["message"] = "封面已通过" if accepted else "封面已驳回，请重跑剧组封面"
            gate["updated_at"] = time.time()
            proj["cover_gate"] = gate
            save_project(self._root(), proj)
            runlog.log(
                f"封面闸：{'通过' if accepted else '驳回'}"
                + (f" · {gate['notes'][:60]}" if gate.get("notes") else ""),
                kind="video",
            )
            return proj

    def list_library(self, novel_id: str) -> dict:
        """素材库：定妆图 / 场景 BG / 分镜图 / BGM（可预览·选用）。"""
        proj = self.create_or_open(novel_id)
        root = video_dir(self._root(), novel_id)
        selected = dict(proj.get("library_selection") or {})
        polish = dict((proj.get("render") or {}).get("polish") or proj.get("polish") or {})

        def _prompt_for(path: Path, *fallbacks: str) -> str:
            for cand in (path.with_suffix(".txt"), Path(str(path) + ".txt")):
                try:
                    if cand.is_file():
                        t = cand.read_text(encoding="utf-8").strip()
                        if t:
                            return t[:2000]
                except OSError:
                    pass
            try:
                meta_p = path.with_suffix(".meta.json")
                if meta_p.is_file():
                    meta = json.loads(meta_p.read_text(encoding="utf-8"))
                    for k in ("prompt", "subtitle", "ref_prompt", "final_prompt"):
                        if isinstance(meta.get(k), str) and meta[k].strip():
                            return meta[k].strip()[:2000]
            except Exception:
                pass
            for fb in fallbacks:
                if isinstance(fb, str) and fb.strip():
                    return fb.strip()[:2000]
            return ""

        cast: list[dict] = []
        loc_ids = {
            str(loc.get("id") or "").strip()
            for loc in (proj.get("locks") or {}).get("locations") or []
            if loc.get("id")
        }
        loc_names = {
            str(loc.get("name") or "").strip()
            for loc in (proj.get("locks") or {}).get("locations") or []
            if loc.get("name")
        }
        loc_keys = {crew_mod.normalize_bg_key(n) for n in loc_names if n}

        def _is_cast_face_asset(stem: str) -> bool:
            """定妆脸/特写母版：永不进场景 BG（prefs: BG must not land in cast / 反之亦然）。"""
            s = (stem or "").strip()
            if not s:
                return False
            if s.endswith("_face") or "_closeup" in s or s.endswith("_neutral"):
                return True
            # 角色名本身（locks/refs/李明.png 等）
            char_names = {
                c.get("name") for c in (proj.get("locks") or {}).get("characters") or [] if c.get("name")
            }
            if s in char_names:
                return True
            # 李明_xxx 衍生定妆图
            for nm in char_names:
                if s.startswith(f"{nm}_") or s.startswith(f"{nm}-"):
                    return True
            return False

        def _looks_like_scene_plate(stem: str) -> bool:
            s = (stem or "").strip()
            if not s:
                return False
            if _is_cast_face_asset(s):
                return False
            if s in loc_ids or s in loc_names:
                return True
            if len(s) <= 4 and s[0] in "Ll" and s[1:].isdigit():
                return True  # L1 / L2 …
            if crew_mod.normalize_bg_key(s) in loc_keys:
                return True
            # bare location filenames without face/closeup are BG plates misplaced in refs
            if s in loc_names or any(s == n or n in s or s in n for n in loc_names if n):
                return True
            return False

        for ch in (proj.get("locks") or {}).get("characters") or []:
            name = ch.get("name") or ""
            for rel in ch.get("ref_images") or []:
                p = root / rel
                if not p.is_file():
                    continue
                stem = Path(rel).stem
                # 角色锁若误挂场景板，仍不当 cast 展示；face/closeup 保留在 cast
                if _looks_like_scene_plate(stem) and not _is_cast_face_asset(stem):
                    continue
                cast.append(
                    {
                        "kind": "cast",
                        "id": f"cast:{name}:{rel}",
                        "path": rel,
                        "label": name or Path(rel).stem,
                        "name": name,
                        "selected": selected.get("cast") == rel or (ch.get("ref_images") or [None])[0] == rel,
                        "bytes": p.stat().st_size,
                        "prompt": _prompt_for(p, ch.get("ref_prompt") or "", ch.get("appearance") or ""),
                    }
                )
        # also scan locks/refs for orphan face cards only（禁止 L1–L5 / 场景板进 cast）
        refs_dir = root / "locks" / "refs"
        seen = {c["path"] for c in cast}
        misplaced_bg: list[Path] = []
        if refs_dir.is_dir():
            for p in sorted(refs_dir.glob("*.png")):
                rel = str(p.relative_to(root))
                if rel in seen:
                    continue
                stem = p.stem
                # 定妆衍生图（_face / _closeup* / 角色名前缀）永不进场景 BG
                if _is_cast_face_asset(stem):
                    label = stem.replace("_face", "").split("_closeup")[0]
                elif _looks_like_scene_plate(stem):
                    misplaced_bg.append(p)
                    continue
                else:
                    # 无 face/closeup 且不像场景板也不像角色 → 仍勿进 BG，跳过孤图
                    continue
                label = stem.replace("_face", "").split("_closeup")[0]
                ch_hit = next(
                    (
                        c
                        for c in (proj.get("locks") or {}).get("characters") or []
                        if (c.get("name") or "") in {label, stem}
                    ),
                    {},
                )
                cast.append(
                    {
                        "kind": "cast",
                        "id": f"cast::{rel}",
                        "path": rel,
                        "label": label,
                        "name": label,
                        "selected": selected.get("cast") == rel,
                        "bytes": p.stat().st_size,
                        "prompt": _prompt_for(
                            p, (ch_hit or {}).get("ref_prompt") or "", (ch_hit or {}).get("appearance") or ""
                        ),
                    }
                )

        bgs: list[dict] = []
        bg_dirs = [root / "locks" / "bgs", root / "locks" / "bg"]
        from app.video.flux_prompt import is_placeholder_location

        specific_locs = [
            loc
            for loc in (proj.get("locks") or {}).get("locations") or []
            if isinstance(loc, dict) and not is_placeholder_location(loc.get("name"))
        ]
        hide_placeholder_bg = bool(specific_locs)
        for bg_dir in bg_dirs:
            if not bg_dir.is_dir():
                continue
            for p in sorted(bg_dir.rglob("*")):
                if p.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
                    continue
                # Hide generic 主场景 plate when a specific lock BG exists (no dual conflict)
                if hide_placeholder_bg and is_placeholder_location(p.stem):
                    continue
                rel = str(p.relative_to(root))
                # resolve location label
                loc_label = p.stem
                loc_prompt = ""
                for loc in (proj.get("locks") or {}).get("locations") or []:
                    refs = loc.get("ref_images") or []
                    if rel in refs or loc.get("bg_key") == p.stem or loc.get("id") == p.stem:
                        loc_label = loc.get("name") or loc_label
                        loc_prompt = loc.get("ref_prompt") or ""
                        break
                bgs.append(
                    {
                        "kind": "bg",
                        "id": f"bg:{rel}",
                        "path": rel,
                        "label": loc_label,
                        "name": loc_label,
                        "location": loc_label,
                        "selected": selected.get("bg") == rel or polish.get("selected_bg") == rel,
                        "bytes": p.stat().st_size,
                        "prompt": _prompt_for(p, loc_prompt),
                    }
                )
        # 误放在 refs/ 的场景板 → 归入 BG 列表（不进 cast）
        seen_bg = {b["path"] for b in bgs}
        for p in misplaced_bg:
            rel = str(p.relative_to(root))
            if rel in seen_bg:
                continue
            label = p.stem
            for loc in (proj.get("locks") or {}).get("locations") or []:
                if loc.get("id") == p.stem or loc.get("name") == p.stem:
                    label = loc.get("name") or label
                    break
            loc_prompt = ""
            for loc in (proj.get("locks") or {}).get("locations") or []:
                if loc.get("id") == p.stem or loc.get("name") == p.stem:
                    loc_prompt = loc.get("ref_prompt") or ""
                    break
            bgs.append(
                {
                    "kind": "bg",
                    "id": f"bg:{rel}",
                    "path": rel,
                    "label": label,
                    "name": label,
                    "location": label,
                    "selected": selected.get("bg") == rel,
                    "bytes": p.stat().st_size,
                    "misplaced_refs": True,
                    "prompt": _prompt_for(p, loc_prompt),
                }
            )
            seen_bg.add(rel)
        # scene bg from purify / clips
        for sc in (proj.get("purify") or {}).get("scenes") or (proj.get("purify") or {}).get("beats") or []:
            rel = sc.get("bg_image") or ""
            if not rel:
                continue
            p = root / rel
            if p.is_file() and not any(x["path"] == rel for x in bgs):
                bgs.append(
                    {
                        "kind": "bg",
                        "id": f"bg:{rel}",
                        "path": rel,
                        "label": sc.get("location") or sc.get("id") or Path(rel).stem,
                        "location": sc.get("location") or "",
                        "selected": selected.get("bg") == rel,
                        "bytes": p.stat().st_size,
                    }
                )
        # 不把 episodes/*/clips/*/bg.png 扫进场景库：分镜底图常含人物，易与空镜场景板混淆
        # 场景 BG 只认 locks/bgs（+ refs 里真正的误放场景板）

        boards: list[dict] = []
        seen_sb: set[str] = set()
        for ep in proj.get("episodes") or []:
            epi = int(ep.get("index") or 0)
            for cl in ep.get("clips") or []:
                rel = (cl.get("assets") or {}).get("storyboard") or ""
                if not rel:
                    continue
                p = root / rel
                if not p.is_file():
                    continue
                seen_sb.add(rel)
                shot = cl.get("shot") or {}
                boards.append(
                    {
                        "kind": "storyboard",
                        "id": f"sb:{epi}:{cl.get('id')}",
                        "path": rel,
                        "label": f"E{epi:02d} · {cl.get('id')}",
                        "ep": epi,
                        "clip_id": cl.get("id"),
                        "selected": selected.get("storyboard") == rel,
                        "bytes": p.stat().st_size,
                        "prompt": _prompt_for(
                            p,
                            shot.get("prompt") or "",
                            shot.get("visual") or "",
                            cl.get("rework_feedback") or "",
                        ),
                    }
                )
        # disk scan: episodes/**/storyboard.png
        for p in sorted((root / "episodes").rglob("storyboard.png")) if (root / "episodes").is_dir() else []:
            rel = str(p.relative_to(root))
            if rel in seen_sb:
                continue
            parts = Path(rel).parts  # episodes / E01 / clips / SC01_01 / storyboard.png
            epi = 0
            clip_id = ""
            for part in parts:
                if part.startswith("E") and part[1:].isdigit():
                    epi = int(part[1:])
                if part.startswith("SC") or (part not in {"episodes", "clips"} and part != "storyboard.png"):
                    if part != f"E{epi:02d}" and part not in {"episodes", "clips"}:
                        clip_id = part
            boards.append(
                {
                    "kind": "storyboard",
                    "id": f"sb:{rel}",
                    "path": rel,
                    "label": f"E{epi:02d} · {clip_id}" if epi else Path(rel).parent.name,
                    "ep": epi or None,
                    "clip_id": clip_id,
                    "selected": selected.get("storyboard") == rel,
                    "bytes": p.stat().st_size,
                }
            )

        bgms: list[dict] = []
        audio_dirs = [root / "locks" / "audio", root / "audio"]
        for ad in audio_dirs:
            if not ad.is_dir():
                continue
            for p in sorted(ad.rglob("*")):
                if p.suffix.lower() not in {".mp3", ".wav", ".m4a", ".aac"}:
                    continue
                rel = str(p.relative_to(root))
                bgms.append(
                    {
                        "kind": "bgm",
                        "id": f"bgm:{rel}",
                        "path": rel,
                        "label": p.stem,
                        "selected": polish.get("bgm_path") == rel or selected.get("bgm") == rel,
                        "bytes": p.stat().st_size,
                    }
                )
        # soft_bgm leftovers near episodes
        for p in root.rglob("*.soft_bgm.mp3"):
            rel = str(p.relative_to(root))
            if not any(x["path"] == rel for x in bgms):
                bgms.append(
                    {
                        "kind": "bgm",
                        "id": f"bgm:{rel}",
                        "path": rel,
                        "label": p.stem,
                        "selected": polish.get("bgm_path") == rel,
                        "bytes": p.stat().st_size,
                    }
                )

        cover = (proj.get("cover") or "cover.png").strip() or "cover.png"
        cover_path = root / cover
        cover_ok = cover_path.is_file() and cover_path.stat().st_size > 2000
        cast.insert(
            0,
            {
                "kind": "cover",
                "id": f"cover:{cover}",
                "path": cover,
                "label": "封面",
                "name": "封面",
                "selected": False,
                "bytes": cover_path.stat().st_size if cover_ok else 0,
                "missing": not cover_ok,
            },
        )

        return {
            "cast": cast,
            "bg": bgs,
            "storyboard": boards,
            "bgm": bgms,
            "selected": selected,
            "counts": {
                "cast": len(cast),
                "bg": len(bgs),
                "storyboard": len(boards),
                "bgm": len(bgms),
            },
        }

    def select_library_asset(
        self,
        novel_id: str,
        *,
        kind: str,
        path: str,
        name: str = "",
        ep: int | None = None,
        clip_id: str = "",
    ) -> dict:
        """选用素材：定妆设主参考 / BG 写入精修与场景 / BGM 写入合集精修 / 分镜仅标记。"""
        kind = (kind or "").strip().lower()
        rel = (path or "").strip().lstrip("/")
        if kind not in {"cast", "bg", "storyboard", "bgm"}:
            raise RuntimeError("kind 须为 cast/bg/storyboard/bgm")
        if not rel:
            raise RuntimeError("缺少 path")
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            root = video_dir(self._root(), novel_id)
            target = (root / rel).resolve()
            if not str(target).startswith(str(root.resolve())) or not target.is_file():
                raise RuntimeError("素材文件不存在")
            sel = dict(proj.get("library_selection") or {})
            sel[kind] = rel
            proj["library_selection"] = sel
            rend = dict(proj.get("render") or {})
            polish = dict(rend.get("polish") or proj.get("polish") or {})

            if kind == "cast":
                char_name = (name or "").strip()
                chars = list((proj.get("locks") or {}).get("characters") or [])
                hit = None
                for ch in chars:
                    if char_name and ch.get("name") == char_name:
                        hit = ch
                        break
                    if rel in (ch.get("ref_images") or []):
                        hit = ch
                        break
                if hit is None and char_name:
                    # attach to named lock if present else skip attach
                    pass
                if hit is not None:
                    refs = [rel] + [r for r in (hit.get("ref_images") or []) if r != rel]
                    hit["ref_images"] = refs
                    hit["ref_ready"] = True
                    locks = dict(proj.get("locks") or {})
                    locks["characters"] = chars
                    proj["locks"] = locks
                    sel["cast_name"] = hit.get("name") or char_name
                polish["selected_cast"] = rel

            elif kind == "bg":
                polish["selected_bg"] = rel
                # apply to locations without ref / all scenes sharing label
                locs = list((proj.get("locks") or {}).get("locations") or [])
                for loc in locs:
                    if not loc.get("ref_image") or loc.get("ref_image") == polish.get("selected_bg"):
                        loc["ref_image"] = rel
                if locs:
                    locks = dict(proj.get("locks") or {})
                    locks["locations"] = locs
                    proj["locks"] = locks
                for sc in (proj.get("purify") or {}).get("scenes") or []:
                    if not sc.get("bg_image"):
                        sc["bg_image"] = rel

            elif kind == "bgm":
                polish["bgm_enabled"] = True
                polish["bgm_path"] = rel
                if "bgm_volume" not in polish:
                    polish["bgm_volume"] = 0.22

            elif kind == "storyboard":
                polish["selected_storyboard"] = rel
                if ep:
                    sel["storyboard_ep"] = int(ep)
                if clip_id:
                    sel["storyboard_clip"] = clip_id

            rend["polish"] = polish
            proj["render"] = rend
            proj["polish"] = polish
            save_project(self._root(), proj)
            runlog.log(f"素材库选用 · {kind} · {rel}", kind="video")
            return {"ok": True, "kind": kind, "path": rel, "selection": sel, "polish": polish}

    def bind_clip_assets(
        self,
        novel_id: str,
        *,
        ep: int,
        clip_id: str,
        text: str | None = None,
        apply: bool = True,
    ) -> dict:
        """选材对镜检查：解析 face_id + 场景 BG；可选写回 shot/asset_bind。"""
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            cl = self._find_clip(proj, int(ep), str(clip_id))
            if not cl:
                raise RuntimeError(f"找不到片 {clip_id}")
            shot = dict(cl.get("shot") or {})
            vroot = video_dir(self._root(), novel_id)
            bind = bind_shot_assets(
                shot,
                proj.get("locks") or {},
                (proj.get("bg_library") or {}),
                video_root=vroot,
                text=text,
            )
            if apply:
                cl["shot"] = shot
                cl["asset_bind"] = bind
                if bind.get("bg_image"):
                    cl.setdefault("assets", {})["bg"] = bind["bg_image"]
                save_project(self._root(), proj)
            return {
                "ok": bool(bind.get("ok")),
                "ep": int(ep),
                "clip_id": str(clip_id),
                "hint": format_bind_hint(bind),
                "bind": bind,
                "applied": bool(apply),
            }

    def delete_library_asset(
        self,
        novel_id: str,
        *,
        kind: str,
        path: str,
        name: str = "",
        ep: int | None = None,
        clip_id: str = "",
    ) -> dict:
        """删除素材：先删文件（不占锁），再短锁清索引。"""
        kind = (kind or "").strip().lower()
        rel = (path or "").strip().lstrip("/")
        if kind not in {"cast", "bg", "storyboard", "bgm"}:
            raise RuntimeError("kind 须为 cast/bg/storyboard/bgm")
        if not rel or rel in {"cover.png"}:
            raise RuntimeError("禁止删除该路径")
        root = video_dir(self._root(), novel_id)
        target = (root / rel).resolve()
        if not str(target).startswith(str(root.resolve())):
            raise RuntimeError("非法路径")
        file_deleted = False
        if target.is_file():
            try:
                target.unlink()
                file_deleted = True
            except OSError as exc:
                raise RuntimeError(f"删文件失败：{exc}") from exc
            meta = target.with_suffix(".meta.json")
            if meta.is_file():
                meta.unlink(missing_ok=True)

        lock = self._lock(novel_id)
        got = lock.acquire(timeout=8.0)
        if not got:
            # 文件已删；后台再清索引，避免 UI 卡死
            def _bg_index() -> None:
                try:
                    self._purge_library_index(
                        novel_id, kind=kind, rel=rel, ep=ep, clip_id=clip_id, name=name
                    )
                except Exception as exc:
                    runlog.log(f"素材索引清理失败 · {rel} · {exc}", kind="error")

            threading.Thread(target=_bg_index, name=f"lib-del-{novel_id[:6]}", daemon=True).start()
            runlog.log(f"素材库删除(文件先) · {kind} · {rel} · 索引稍后", kind="video")
            return {"ok": True, "kind": kind, "path": rel, "deleted": file_deleted, "index": "deferred"}
        try:
            self._purge_library_index(novel_id, kind=kind, rel=rel, ep=ep, clip_id=clip_id, name=name)
        finally:
            lock.release()
        runlog.log(f"素材库删除 · {kind} · {rel}", kind="video")
        return {"ok": True, "kind": kind, "path": rel, "deleted": True, "index": "ok"}

    def _purge_library_index(
        self,
        novel_id: str,
        *,
        kind: str,
        rel: str,
        ep: int | None = None,
        clip_id: str = "",
        name: str = "",
    ) -> None:
        """清 project 索引（调用方持锁或接受竞态）。"""
        proj = load_project(self._root(), novel_id)
        sel = dict(proj.get("library_selection") or {})
        if sel.get(kind) == rel:
            sel.pop(kind, None)
        rend = dict(proj.get("render") or {})
        polish = dict(rend.get("polish") or proj.get("polish") or {})
        if kind == "cast":
            locks = dict(proj.get("locks") or {})
            for ch in locks.get("characters") or []:
                refs = [r for r in (ch.get("ref_images") or []) if r != rel]
                ch["ref_images"] = refs
                if not refs:
                    ch["ref_ready"] = False
                if name and ch.get("name") == name and rel not in refs:
                    ch["ref_ready"] = bool(refs)
            proj["locks"] = locks
            if polish.get("selected_cast") == rel:
                polish.pop("selected_cast", None)
        elif kind == "bg":
            locks = dict(proj.get("locks") or {})
            for loc in locks.get("locations") or []:
                loc["ref_images"] = [r for r in (loc.get("ref_images") or []) if r != rel]
            lib = dict(proj.get("bg_library") or {})
            proj["bg_library"] = {k: v for k, v in lib.items() if v != rel}
            for sc in (proj.get("purify") or {}).get("scenes") or []:
                if sc.get("bg_image") == rel:
                    sc["bg_image"] = ""
            proj["locks"] = locks
            if polish.get("selected_bg") == rel:
                polish.pop("selected_bg", None)
        elif kind == "storyboard":
            for ep_obj in proj.get("episodes") or []:
                if ep is not None and int(ep_obj.get("index") or 0) != int(ep):
                    continue
                for cl in ep_obj.get("clips") or []:
                    if clip_id and cl.get("id") != clip_id:
                        continue
                    assets = dict(cl.get("assets") or {})
                    if assets.get("storyboard") == rel:
                        assets.pop("storyboard", None)
                        cl["assets"] = assets
            if polish.get("selected_storyboard") == rel:
                polish.pop("selected_storyboard", None)
        elif kind == "bgm":
            if polish.get("bgm_path") == rel:
                polish.pop("bgm_path", None)
                polish["bgm_enabled"] = False
        rend["polish"] = polish
        proj["render"] = rend
        proj["polish"] = polish
        proj["library_selection"] = sel
        save_project(self._root(), proj)
    def redraw_library_asset(
        self,
        novel_id: str,
        *,
        kind: str,
        path: str = "",
        name: str = "",
        ep: int | None = None,
        clip_id: str = "",
        note: str = "",
    ) -> dict:
        """库卡重绘：定妆同角色 prompt；BG 按场景 prompt；分镜按镜头 prompt；封面→Flux anime。"""
        kind = (kind or "").strip().lower()
        nm = (name or "").strip()
        rel = (path or "").strip().lstrip("/")
        if kind == "cover" or nm in {"封面", "cover"} or rel in {"cover.png", "cover"}:
            return self.generate_cover(novel_id, note=note or "")
        if kind == "cast":
            if not nm:
                # path → stem
                stem = Path(path or "").stem.replace("_face", "")
                nm = stem
            if not nm or nm in {"封面", "cover"}:
                return self.generate_cover(novel_id, note=note or "")
            return self.ensure_cast_refs(
                novel_id, name=nm, force=True, missing_only=False, wait=False, note=note or ""
            )
        if kind == "bg":
            return self._redraw_scene_bg(novel_id, path=path, name=name, note=note or "")
        if kind == "storyboard":
            if not ep or not clip_id:
                # infer from path episodes/E01/clips/SC01_01/storyboard.png
                parts = Path(path or "").parts
                if not ep:
                    for part in parts:
                        if part.startswith("E") and part[1:].isdigit():
                            ep = int(part[1:])
                if not clip_id:
                    for part in parts:
                        if part.startswith("SC"):
                            clip_id = part
            if not ep or not clip_id:
                raise RuntimeError("分镜重绘需要 ep + clip_id")
            self.retry_clip(
                novel_id, ep=int(ep), clip_id=str(clip_id), from_step="storyboard", note=note or ""
            )
            return {"ok": True, "kind": "storyboard", "ep": int(ep), "clip_id": str(clip_id), "queued": True}
        raise RuntimeError("kind 须为 cover/cast/bg/storyboard")

    def generate_cover(self, novel_id: str, *, note: str = "") -> dict:
        """封面生成/重绘：钉死项目风格；anime→Flux，禁 SDXL/placeholder。"""
        from app.video.render_spec import compose_image_prompt, project_style_id, project_style_label

        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            proj = load_project(self._root(), novel_id)
            vroot = video_dir(self._root(), novel_id)
            locks = dict(proj.get("locks") or {})
            render = dict(proj.get("render") or {})
            from app.video.render_spec import STYLE_PRESETS, is_flux_anime_style, style_prompt_bits

            from app.video.render_spec import project_aspect, sync_render_style_labels

            proj = sync_render_style_labels(proj)
            locks = dict(proj.get("locks") or {})
            render = dict(proj.get("render") or {})
            style_id = project_style_id(proj)
            style_label = project_style_label(proj)
            aspect = project_aspect(proj)
            style_suffix = ((locks.get("style") or {}).get("style_suffix") or "").strip()
            if is_flux_anime_style(style_id):
                pos, _ = style_prompt_bits(style_id)
                need = "1990s" if style_id == "anime_90s" else "anime"
                if need not in style_suffix.lower():
                    style_suffix = pos
            creative = (proj.get("purify") or {}).get("creative") or {}
            aesthetic = (proj.get("purify") or {}).get("aesthetic") or {}
            cover_base = (
                (note or "").strip()
                or creative.get("cover_line")
                or creative.get("hook")
                or (proj.get("purify") or {}).get("logline")
                or novel.get("title")
                or proj.get("title")
                or "movie poster cover"
            )
            if aesthetic.get("style_suffix") and not (note or "").strip():
                cover_base = f"{cover_base}, {aesthetic['style_suffix']}"
            from app.video.render_spec import enforce_project_style_prompt

            prompt, _cover_neg = enforce_project_style_prompt(
                cover_base,
                style_id,
                aspect=aspect,
                style_suffix=style_suffix,
                video_kind=render.get("video_kind"),
            )
            primary = (locks.get("characters") or [None])[0]
            cover_refs = None
            if primary and style_id not in {"anime", "anime_90s", "comic", "ink"}:
                cover_refs = [
                    {
                        "face_id": primary.get("face_id"),
                        "name": primary.get("name"),
                        "ref_images": primary.get("ref_images") or [],
                    }
                ]
            cover_path = vroot / "cover.png"
            providers = proj.get("providers")
            save_project(self._root(), proj)

        try:
            from app.video.ltx_worker import serial_unload

            serial_unload("pre_cover")
        except Exception:
            pass
        from app.video.providers import image_provider_for_scene

        img = image_provider_for_scene(style_id, providers)
        anime_mode = style_id in {"anime", "anime_90s", "comic", "ink"}
        gen_kw = dict(
            title=proj.get("title") or novel_id,
            subtitle=prompt,
            seed=(primary or {}).get("face_id") or (locks.get("style") or {}).get("seed") or "cover",
            face_refs=cover_refs,
            ip_adapter={
                "enabled": False,
                "required": False,
                "anime_skip_sdxl_ip": anime_mode,
                "style": style_id,
            },
            video_root=vroot,
            style=style_id,
        )
        try:
            meta = img.generate(cover_path, **gen_kw)
        except TypeError:
            gen_kw.pop("style", None)
            try:
                meta = img.generate(cover_path, **gen_kw)
            except TypeError:
                meta = img.generate(
                    cover_path,
                    title=gen_kw["title"],
                    subtitle=prompt,
                    seed=gen_kw["seed"],
                    video_root=vroot,
                )
        if not (isinstance(meta, dict) and meta.get("ok")) and not (
            cover_path.is_file() and cover_path.stat().st_size > 2000
        ):
            err = (meta or {}).get("error") if isinstance(meta, dict) else "cover_gen_failed"
            if cover_path.is_file():
                cover_path.unlink(missing_ok=True)
            raise RuntimeError(f"封面生成失败：{err}")

        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            proj["cover"] = "cover.png"
            gate = dict(proj.get("cover_gate") or {})
            gate.update(
                {
                    "status": "pending",
                    "path": "cover.png",
                    "message": "封面已重绘，请确认后再导出",
                    "notes": (note or "").strip() or gate.get("notes") or "",
                }
            )
            proj["cover_gate"] = gate
            save_project(self._root(), proj)
        runlog.log(f"🖼 封面{'重绘' if note else '生成'} · {style_label}/{style_id}", kind="video")
        return {
            "ok": True,
            "kind": "cover",
            "path": "cover.png",
            "style": style_id,
            "provider": (meta or {}).get("provider") if isinstance(meta, dict) else "",
        }

    def _redraw_scene_bg(
        self, novel_id: str, *, path: str = "", name: str = "", note: str = ""
    ) -> dict:
        """按场景/location ref_prompt 重跑 BG，写回原 path 或 locks/bgs。"""
        from app.video.providers import image_provider_for_cast
        from app.video.render_spec import compose_image_prompt, project_style_id

        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            root = video_dir(self._root(), novel_id)
            rel = (path or "").strip().lstrip("/")
            loc_name = (name or "").strip()
            locks = dict(proj.get("locks") or {})
            locs = list(locks.get("locations") or [])
            hit = None
            for loc in locs:
                refs = loc.get("ref_images") or []
                if rel and rel in refs:
                    hit = loc
                    break
                if loc_name and (loc.get("name") == loc_name or loc.get("id") == loc_name):
                    hit = loc
                    break
                if rel and Path(rel).stem in {loc.get("id"), loc.get("name"), loc.get("bg_key")}:
                    hit = loc
                    break
            if hit is None and loc_name:
                hit = {"name": loc_name, "id": loc_name, "ref_prompt": ""}
            if hit is None and rel:
                hit = {"name": Path(rel).stem, "id": Path(rel).stem, "ref_prompt": ""}
            if hit is None:
                raise RuntimeError("找不到对应场景")
            loc_name = hit.get("name") or hit.get("id") or loc_name or Path(rel).stem
            key = crew_mod.normalize_bg_key(loc_name)
            if rel and not rel.startswith("locks/refs/"):
                out = root / rel
            else:
                out = root / "locks" / "bgs" / f"{key}.png"
            if not str(out.resolve()).startswith(str(root.resolve())):
                raise RuntimeError("非法 BG 路径")
            out.parent.mkdir(parents=True, exist_ok=True)
            render = dict(proj.get("render") or {})
            style_id = project_style_id(proj)
            aspect = render.get("aspect") or proj.get("aspect") or "16:9"
            style_suffix = ((locks.get("style") or {}).get("style_suffix") or "").strip()
            note_s = (note or "").strip()
            from app.video.flux_prompt import location_prompt_to_english
            from app.video.render_spec import enforce_scene_bg_prompt, compose_negative

            # 场景永远空镜，风格跟提纯确认；中文 ref → English-first 再交给 Flux
            raw_loc = (
                note_s
                or hit.get("ref_prompt")
                or f"empty establishing background plate, {loc_name}, no people"
            )
            loc_prompt = location_prompt_to_english(raw_loc, location_name=loc_name)
            base = loc_prompt
            if note_s:
                hit["ref_prompt"] = loc_prompt
            elif not (hit.get("ref_prompt") or "").strip():
                hit["ref_prompt"] = loc_prompt
            neg = compose_negative(
                style_id, ((locks.get("style") or {}).get("negative_suffix") or "")
            )
            prompt, neg = enforce_scene_bg_prompt(
                base, style_id, location=loc_name, negative=neg, aspect=aspect
            )
            providers = proj.get("providers")
            try:
                from app.video.ltx_worker import serial_unload

                serial_unload("pre_bg_redraw")
            except Exception:
                pass
            from app.video.providers import image_provider_for_scene

            img = image_provider_for_scene(style_id, providers)
            # EN title for Flux (ZH lock name biases heritage aesthetics); bump seed on redraw
            en_title = location_prompt_to_english(loc_name, location_name=loc_name).split(",")[0].strip() or "location plate"
            seed_key = f"bg::{key}::{abs(hash(prompt)) % (10**8)}::{int(__import__('time').time()) % 100000}"
            gen_kw = dict(
                title=en_title,
                subtitle=prompt,
                seed=seed_key,
                video_root=root,
                ip_adapter={
                    "enabled": False,
                    "anime_skip_sdxl_ip": True,
                    "anime_sdxl_ok": False,
                    "forbid_sdxl": True,
                    "scene_ref": True,
                    "style": style_id,
                },
                style=style_id,
                negative=neg,
            )
            try:
                img.generate(out, **gen_kw)
            except TypeError:
                gen_kw.pop("style", None)
                try:
                    img.generate(out, **gen_kw)
                except TypeError:
                    img.generate(
                        out, title=en_title, subtitle=prompt, seed=seed_key, video_root=root
                    )
            try:
                out.with_suffix(".txt").write_text(prompt[:2000], encoding="utf-8")
            except OSError:
                pass
            new_rel = str(out.relative_to(root))
            hit["ref_images"] = [new_rel]
            hit["bg_key"] = key
            hit["name"] = loc_name
            # upsert location
            found = False
            for i, loc in enumerate(locs):
                if loc.get("id") == hit.get("id") or loc.get("name") == loc_name:
                    locs[i] = {**loc, **hit}
                    found = True
                    break
            if not found:
                hit.setdefault("id", f"L{len(locs) + 1}")
                locs.append(hit)
            locks["locations"] = locs
            proj["locks"] = locks
            lib = dict(proj.get("bg_library") or {})
            lib[key] = new_rel
            lib[loc_name] = new_rel
            proj["bg_library"] = lib
            # drop old misplaced refs file if different
            if rel and rel != new_rel:
                old = root / rel
                if old.is_file() and "locks/refs/" in rel.replace("\\", "/"):
                    old.unlink(missing_ok=True)
            save_project(self._root(), proj)
            runlog.log(f"🏞 场景BG重绘：{loc_name} → {new_rel}", kind="video")
            return {"ok": True, "kind": "bg", "path": new_rel, "location": loc_name}

    def collect_outline_cast_and_locs(self, novel_id: str, proj: dict | None = None) -> dict:
        """扫小说人设 + purify/剧本/分镜 outline → 全角色名与场景名。"""
        from app.video.novel_cast import character_bible

        proj = proj or load_project(self._root(), novel_id)
        novel = self.store.load_novel(novel_id)
        names: set[str] = set()
        locs: set[str] = set()
        for c in character_bible(novel):
            if c.get("name"):
                names.add(str(c["name"]).strip())
        for ch in (proj.get("locks") or {}).get("characters") or []:
            if ch.get("name"):
                names.add(str(ch["name"]).strip())
        for loc in (proj.get("locks") or {}).get("locations") or []:
            if loc.get("name"):
                locs.add(str(loc["name"]).strip())
        from app.video.flux_prompt import _is_placeholder_cast

        purify = proj.get("purify") or {}
        for sc in purify.get("scenes") or purify.get("beats") or []:
            for n in sc.get("cast") or sc.get("characters") or []:
                if isinstance(n, str) and n.strip():
                    names.add(n.strip())
                elif isinstance(n, dict) and n.get("name"):
                    names.add(str(n["name"]).strip())
            loc = (sc.get("location") or sc.get("bg_key") or sc.get("name") or "").strip()
            if loc:
                locs.add(loc)
        from app.video.novel_cast import extract_named_roles_from_text

        def _ingest_episode_tree(episodes: list) -> None:
            """全书剧本/大纲：每一集每一场每一片都扫（不止 E01）。"""
            for episode in episodes or []:
                if not isinstance(episode, dict):
                    continue
                for nm in extract_named_roles_from_text(
                    episode.get("title"),
                    episode.get("summary"),
                    episode.get("outline_text"),
                    episode.get("goal"),
                    episode.get("hook"),
                    episode.get("script_text"),
                ):
                    names.add(nm)
                for scene in episode.get("scenes") or []:
                    if not isinstance(scene, dict):
                        continue
                    loc = (scene.get("location") or scene.get("name") or scene.get("bg_key") or "").strip()
                    if loc:
                        locs.add(loc)
                    for nm in extract_named_roles_from_text(
                        scene.get("summary"),
                        scene.get("goal"),
                        scene.get("script"),
                        scene.get("title"),
                    ):
                        names.add(nm)
                    for clip in scene.get("clips") or []:
                        if not isinstance(clip, dict):
                            continue
                        for n in clip.get("cast") or (clip.get("shot") or {}).get("cast") or []:
                            if isinstance(n, str) and n.strip():
                                names.add(n.strip())
                            elif isinstance(n, dict) and n.get("name"):
                                names.add(str(n["name"]).strip())
                        # 画面/对白里点名（赵刚走上讲台 / 赵刚：“…”）
                        for nm in extract_named_roles_from_text(
                            clip.get("visual"),
                            clip.get("dialogue"),
                            clip.get("prompt"),
                            clip.get("action"),
                            clip.get("note"),
                        ):
                            names.add(nm)

        # 全书 screenplay + episode_outline（提纯后可能只有大纲）
        _ingest_episode_tree((proj.get("screenplay") or {}).get("episodes") or [])
        _ingest_episode_tree((proj.get("episode_outline") or {}).get("episodes") or [])
        for ep in proj.get("episodes") or []:
            for cl in ep.get("clips") or []:
                shot = cl.get("shot") or {}
                for n in shot.get("cast") or []:
                    if n:
                        names.add(str(n).strip())
                loc = (shot.get("location") or shot.get("bg_key") or "").strip()
                if loc:
                    locs.add(loc)
                for nm in extract_named_roles_from_text(
                    shot.get("visual"),
                    shot.get("dialogue"),
                    shot.get("prompt"),
                    shot.get("action"),
                    cl.get("visual"),
                    cl.get("dialogue"),
                ):
                    names.add(nm)
        # disk orphans
        root = video_dir(self._root(), novel_id)
        refs = root / "locks" / "refs"
        if refs.is_dir():
            for p in refs.glob("*_face.png"):
                names.add(p.stem.replace("_face", ""))
        bgs = root / "locks" / "bgs"
        if bgs.is_dir():
            for p in bgs.glob("*.png"):
                locs.add(p.stem)
        # 丢弃 LLM 占位名，避免定妆清单出现「主角A」
        names = {
            n
            for n in names
            if n and n not in {"封面", "cover"} and not _is_placeholder_cast(n)
        }
        locs = {n for n in locs if n}
        return {"characters": sorted(names), "locations": sorted(locs)}

    def seed_cast_inventory(
        self, novel_id: str, *, proj: dict | None = None, save: bool = True
    ) -> dict:
        """A 冻结/确认设定：从小说人设+大纲/场次抽角色+场景清单写入 locks（不生图）。

        不必等 B 分片；清单写入后定妆可与 densify 并行。
        调用方若已持 `_lock(novel_id)`，传入 proj 且 save=False/自行 save。
        """
        from app.video.face_lock import harden_locks
        from app.video.novel_cast import seed_locks_from_novel
        from app.video.render_spec import project_style_id

        def _apply(p: dict) -> dict:
            novel = self.store.load_novel(novel_id)
            style_id = project_style_id(p)
            aspect = (p.get("render") or {}).get("aspect") or p.get("aspect") or "16:9"
            locks = dict(p.get("locks") or {})
            chars = list(locks.get("characters") or [])
            locs = list(locks.get("locations") or [])
            if not chars:
                seeded = seed_locks_from_novel(novel, style=style_id, aspect=aspect)
                chars = list(seeded.get("characters") or [])
                if not locs:
                    locs = list(seeded.get("locations") or [])
                style = dict(locks.get("style") or {})
                style.update(seeded.get("style") or {})
                locks["style"] = style
            locks["characters"] = chars
            locks["locations"] = locs
            p["locks"] = locks
            # 合并大纲/场次额外名（不覆盖已有图）
            outline = self.collect_outline_cast_and_locs(novel_id, p)
            for nm in outline.get("characters") or []:
                self._ensure_cast_lock_entry(p, nm, novel=novel)
            locks = dict(p.get("locks") or {})
            chars = list(locks.get("characters") or [])
            locs = list(locks.get("locations") or [])
            by_name = {(l.get("name") or ""): l for l in locs}
            for loc_name in outline.get("locations") or []:
                if not loc_name or loc_name in by_name:
                    continue
                key = crew_mod.normalize_bg_key(loc_name)
                entry = {
                    "id": f"L{len(locs) + 1}",
                    "name": loc_name,
                    "bg_key": key,
                    "ref_images": [],
                    "ref_ready": False,
                    "card_version": "",
                    "ref_prompt": (
                        f"empty establishing background plate, {loc_name}, "
                        "no people, anime background art"
                    ),
                }
                locs.append(entry)
                by_name[loc_name] = entry
            for ch in chars:
                if ch.get("ref_ready") or (ch.get("ref_images") or []):
                    if not (ch.get("card_version") or "").strip():
                        ch["card_version"] = "V1"
                else:
                    ch.setdefault("card_version", "")
            locks["characters"] = chars
            locks["locations"] = locs
            p["locks"] = harden_locks(locks)
            inv_chars = [c.get("name") for c in chars if c.get("name")]
            inv_locs = [l.get("name") for l in locs if l.get("name")]
            p["cast_inventory"] = {
                "confirmed": True,
                "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "characters": inv_chars,
                "locations": inv_locs,
            }
            if save:
                save_project(self._root(), p)
            runlog.log(
                f"清单入库 · {len(inv_chars)} 角色 / {len(inv_locs)} 场景（待定妆）",
                kind="video",
            )
            return p

        if proj is not None:
            out = _apply(proj)
            try:
                self.write_visual_checklist(novel_id, proj=out)
            except Exception as exc:
                runlog.log(f"写视觉清单失败：{exc}", kind="warn")
            return out
        with self._lock(novel_id):
            out = _apply(load_project(self._root(), novel_id))
        try:
            self.write_visual_checklist(novel_id)
        except Exception as exc:
            runlog.log(f"写视觉清单失败：{exc}", kind="warn")
        return out

    def _merge_locks_preserve_assets(self, existing: dict, agent_locks: dict) -> dict:
        """Merge video_cast Agent locks onto existing; keep disk refs / packs / master locks."""
        base = harden_locks(dict(existing or {}))
        incoming = harden_locks(dict(agent_locks or {}))

        # style: agent wins on empty fields, keep existing keys otherwise
        st = dict(base.get("style") or {})
        for k, v in (incoming.get("style") or {}).items():
            if v in (None, "", [], {}):
                continue
            if not st.get(k):
                st[k] = v
            elif k in {"palette", "style_suffix", "negative_suffix", "grade", "medium", "visual_style"}:
                st[k] = v
        base["style"] = st

        def _idx(chars: list) -> dict[str, dict]:
            out: dict[str, dict] = {}
            for ch in chars or []:
                nm = str(ch.get("name") or "").strip()
                if not nm:
                    continue
                out[nm] = ch
                out[self._norm_cast_name(nm)] = ch
                for al in ch.get("aliases") or []:
                    if al:
                        out[str(al)] = ch
                        out[self._norm_cast_name(str(al))] = ch
            return out

        by_old = _idx(list(base.get("characters") or []))
        merged_chars: list[dict] = []
        seen: set[str] = set()
        for ch_in in list(incoming.get("characters") or []):
            nm = str(ch_in.get("name") or "").strip()
            if not nm:
                continue
            old = by_old.get(nm) or by_old.get(self._norm_cast_name(nm))
            if old:
                keep = dict(old)
                for k in (
                    "appearance",
                    "identity",
                    "role",
                    "gender",
                    "age",
                    "hair",
                    "wardrobe",
                    "props",
                    "do_not",
                    "ref_prompt",
                    "face_id",
                    "ip_adapter",
                    "seed",
                    "aliases",
                ):
                    if ch_in.get(k) not in (None, "", []):
                        keep[k] = ch_in.get(k)
                # never drop assets / lock state
                for k in (
                    "ref_images",
                    "ref_ready",
                    "master_locked",
                    "master_ref",
                    "asset_pack",
                    "wardrobe_assets",
                    "card_version",
                ):
                    if old.get(k) not in (None, "", []):
                        keep[k] = old.get(k)
                merged_chars.append(keep)
                seen.add(nm)
                seen.add(self._norm_cast_name(nm))
            else:
                merged_chars.append(dict(ch_in))
                seen.add(nm)
                seen.add(self._norm_cast_name(nm))
        # keep existing chars agent omitted (already have packs)
        for ch_old in list(base.get("characters") or []):
            nm = str(ch_old.get("name") or "").strip()
            if not nm or nm in seen or self._norm_cast_name(nm) in seen:
                continue
            merged_chars.append(ch_old)
            seen.add(nm)

        loc_by: dict[str, dict] = {}
        for loc in list(base.get("locations") or []):
            nm = str(loc.get("name") or "").strip()
            if nm:
                loc_by[nm] = dict(loc)
        for loc in list(incoming.get("locations") or []):
            nm = str(loc.get("name") or "").strip()
            if not nm:
                continue
            old = loc_by.get(nm) or {}
            merged = dict(old)
            for k, v in loc.items():
                if v in (None, "", []):
                    continue
                if k in {"ref_images", "ref_ready"} and old.get(k):
                    continue
                merged[k] = v
            if old.get("ref_images"):
                merged["ref_images"] = old["ref_images"]
                merged["ref_ready"] = old.get("ref_ready", True)
            loc_by[nm] = merged
        base["characters"] = merged_chars
        base["locations"] = list(loc_by.values())
        return harden_locks(base)

    def _apply_video_cast_agent(
        self, novel_id: str, proj: dict | None = None, *, hold_lock: bool = False
    ) -> dict:
        """提纯路径定妆 Agent：video_cast + video_cast.md → 写/合并 locks（不生图）。

        hold_lock=True：调用方已持 `_lock`，传入 proj，LLM 仍在锁外跑完再写回。
        hold_lock=False：自行加锁读写；LLM 在锁外。
        """
        novel = self.store.load_novel(novel_id)

        def _prepare(p: dict) -> tuple[dict, dict, dict]:
            render = dict(p.get("render") or {})
            outline = self.collect_outline_cast_and_locs(novel_id, p)
            purify = dict(p.get("purify") or {})
            scenes = list(purify.get("scenes") or purify.get("beats") or [])
            if not scenes:
                locs = list(outline.get("locations") or []) or ["主场景"]
                chars = list(outline.get("characters") or [])
                purify["scenes"] = [
                    {"location": loc, "cast": list(chars), "name": loc} for loc in locs
                ]
            return p, purify, outline

        if hold_lock:
            if proj is None:
                raise RuntimeError("hold_lock 需要传入 proj")
            proj, purify, outline = _prepare(proj)
            existing_locks = dict(proj.get("locks") or {})
            self._push_step_agent(proj, step="cast", agent="video_cast", skill="video_cast.md")
            # 先落盘 agent 标记，再出锁跑 LLM（由调用方在锁外续跑不便时：仍同步 LLM）
        else:
            with self._lock(novel_id):
                proj = load_project(self._root(), novel_id)
                proj, purify, outline = _prepare(proj)
                existing_locks = dict(proj.get("locks") or {})
                self._push_step_agent(
                    proj, step="cast", agent="video_cast", skill="video_cast.md"
                )
                save_project(self._root(), proj)

        render = dict(proj.get("render") or {})
        runlog.log("🎨 定妆 Agent（video_cast）：提纯后锁脸 / 人设外貌", kind="video")
        self._set_run(
            novel_id,
            status="running",
            step="cast",
            message="定妆 Agent · video_cast（提纯后）",
            progress=24,
            agent="video_cast",
            skill="video_cast.md",
        )
        # LLM 在锁外（hold_lock 时仍可能持锁——调用方应把本函数放在锁外）
        agent_locks = harden_locks(
            crew_mod.build_locks(self._crew(), novel, purify, render=render)
        )

        def _commit(p: dict) -> dict:
            merged = self._merge_locks_preserve_assets(p.get("locks") or existing_locks, agent_locks)
            required = list(outline.get("characters") or [])
            for ch in (merged.get("characters") or []):
                if ch.get("name"):
                    required.append(str(ch["name"]))
            merged = ensure_all_cast_locked(merged, required)
            locs = list(merged.get("locations") or [])
            by_loc = {(l.get("name") or ""): l for l in locs}
            for loc_name in outline.get("locations") or []:
                if not loc_name or loc_name in by_loc:
                    continue
                key = crew_mod.normalize_bg_key(loc_name)
                entry = {
                    "id": f"L{len(locs) + 1}",
                    "name": loc_name,
                    "bg_key": key,
                    "ref_images": [],
                    "ref_prompt": (
                        f"empty establishing background plate, {loc_name}, "
                        "no people, anime background art"
                    ),
                }
                locs.append(entry)
                by_loc[loc_name] = entry
            merged["locations"] = locs
            p["locks"] = harden_locks(merged)
            if merged.get("_auto_cast_added"):
                runlog.log(f"定妆 Agent 补锁脸角色：{merged['_auto_cast_added']}", kind="video")
            inv_chars = [c.get("name") for c in (merged.get("characters") or []) if c.get("name")]
            inv_locs = [l.get("name") for l in locs if l.get("name")]
            p["cast_inventory"] = {
                "confirmed": True,
                "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "characters": inv_chars,
                "locations": inv_locs,
                "via": "video_cast",
            }
            return p

        if hold_lock:
            return _commit(proj)
        with self._lock(novel_id):
            fresh = load_project(self._root(), novel_id)
            # 保留刚才 push 的 step_agents
            if proj.get("step_agents"):
                fresh["step_agents"] = proj["step_agents"]
            out = _commit(fresh)
            save_project(self._root(), out)
            return out

    def _kick_auto_cast_scene_flux(
        self, novel_id: str, *, inline: bool = False, scenes: bool = True
    ) -> None:
        """提纯/分片后：定妆 Agent → 缺定妆入队 Flux，缺场景 BG 现画（可后台线程）。"""

        def _run() -> None:
            token = runlog.bind(novel_id)
            try:
                out = self.ensure_outline_visuals(
                    novel_id, generate=True, scenes=scenes, run_cast_agent=True
                )
                nq = len(out.get("queued_cast") or [])
                nbg = len(out.get("bg_done") or [])
                runlog.log(
                    f"自动开画 · cast_agent={out.get('cast_agent')} · 定妆入队 {nq} · 场景完成 {nbg}"
                    + ("" if scenes else "（本轮跳过场景）"),
                    kind="video",
                )
            except Exception as exc:
                runlog.log(f"自动开画失败：{exc}", kind="warn")
            finally:
                runlog.unbind(token)

        if inline:
            _run()
            return
        threading.Thread(
            target=_run,
            name=f"auto-visuals-{novel_id[:10]}",
            daemon=True,
        ).start()

    def ensure_outline_visuals(
        self,
        novel_id: str,
        *,
        generate: bool = True,
        scenes: bool = True,
        run_cast_agent: bool = True,
    ) -> dict:
        """缺角色定妆 / 缺场景 BG →（可选）定妆 Agent → 建 lock → 项目风格引擎生成。

        提纯确认路径必须 run_cast_agent=True：走 video_cast + video_cast.md，
        再写视觉清单并入队全套 packs（face/fullbody/side/wardrobe）与场景 BG。
        """
        from app.video.render_spec import project_style_id, apply_confirm_to_project, STYLE_PRESETS

        cast_agent_ran = False
        # 1) 清单 stub（短锁）
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            # 尊重 style_locked / Flux 二次元族（含 90s）
            from app.video.render_spec import is_flux_anime_style

            sid = project_style_id(proj)
            if is_flux_anime_style(proj.get("style_locked") or sid):
                apply_confirm_to_project(
                    proj,
                    episode_count=int(proj.get("episode_count") or proj.get("episode_count_target") or 1),
                    style=sid,
                    aspect=(proj.get("render") or {}).get("aspect") or proj.get("aspect") or "16:9",
                    resolution=(proj.get("render") or {}).get("resolution") or "720p",
                    video_kind=(proj.get("render") or {}).get("video_kind") or "short_drama",
                )
                sid = project_style_id(proj)
            try:
                self.seed_cast_inventory(novel_id, proj=proj, save=False)
            except Exception:
                pass
            save_project(self._root(), proj)

        # 2) 定妆 Agent（锁外 LLM；与确认设定同 skill，提纯冻结后就跑）
        if run_cast_agent:
            try:
                self._apply_video_cast_agent(novel_id, hold_lock=False)
                cast_agent_ran = True
            except Exception as exc:
                runlog.log(f"定妆 Agent 失败（仍继续 stub+开画）：{exc}", kind="warn")

        # 3) 补齐缺 stub + 落盘（短锁）
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            sid = project_style_id(proj)
            outline = self.collect_outline_cast_and_locs(novel_id, proj)
            novel = self.store.load_novel(novel_id)
            cast_added: list[str] = []
            for nm in outline["characters"]:
                before = {c.get("name") for c in (proj.get("locks") or {}).get("characters") or []}
                self._ensure_cast_lock_entry(proj, nm, novel=novel)
                if nm not in before and self._find_cast_lock((proj.get("locks") or {}).get("characters") or [], nm):
                    after_names = {c.get("name") for c in (proj.get("locks") or {}).get("characters") or []}
                    if len(after_names) > len(before):
                        cast_added.append(nm)
            locks = dict(proj.get("locks") or {})
            locs = list(locks.get("locations") or [])
            by_name = {(l.get("name") or ""): l for l in locs}
            loc_added: list[str] = []
            for loc_name in outline["locations"]:
                if loc_name in by_name:
                    continue
                key = crew_mod.normalize_bg_key(loc_name)
                entry = {
                    "id": f"L{len(locs) + 1}",
                    "name": loc_name,
                    "bg_key": key,
                    "ref_images": [],
                    "ref_prompt": f"empty establishing background plate, {loc_name}, no people, anime background art",
                }
                locs.append(entry)
                by_name[loc_name] = entry
                loc_added.append(loc_name)
            locks["locations"] = locs
            proj["locks"] = harden_locks(locks)
            save_project(self._root(), proj)

        # 缺图：整套定妆 album（face/fullbody/side/wardrobe）入队；场景 BG 现画
        from app.video.cast_pack import missing_slots, sync_asset_pack

        root = video_dir(self._root(), novel_id)
        missing_cast: list[str] = []
        missing_cast_slots: dict[str, list[str]] = {}
        proj2 = load_project(self._root(), novel_id)
        chars2 = list((proj2.get("locks") or {}).get("characters") or [])
        for ch in chars2:
            nm = ch.get("name") or ""
            if not nm:
                continue
            sync_asset_pack(ch, root)
            miss = missing_slots(ch, root, include_wardrobe=True)
            if miss:
                missing_cast.append(nm)
                missing_cast_slots[nm] = list(miss)
        # 写回 asset_pack / ref 探测结果
        locks2 = dict(proj2.get("locks") or {})
        locks2["characters"] = chars2
        proj2["locks"] = locks2
        save_project(self._root(), proj2)

        missing_bg: list[str] = []
        if scenes:
            for loc in (proj2.get("locks") or {}).get("locations") or []:
                loc_name = loc.get("name") or ""
                refs = loc.get("ref_images") or []
                ok = any((root / r).is_file() for r in refs) if refs else False
                key = loc.get("bg_key") or crew_mod.normalize_bg_key(loc_name)
                if not ok and (root / "locks" / "bgs" / f"{key}.png").is_file():
                    loc["ref_images"] = [f"locks/bgs/{key}.png"]
                    ok = True
                if loc_name and not ok:
                    missing_bg.append(loc_name)

        queued_cast: list[str] = []
        bg_done: list[str] = []
        bg_err: list[dict] = []
        if generate and missing_cast:
            for nm in missing_cast:
                try:
                    # missing_only → face/fullbody/side + wardrobe 全缺槽
                    self.enqueue_cast_refs(novel_id, name=nm, force=False, missing_only=True)
                    queued_cast.append(nm)
                except Exception as exc:
                    bg_err.append({"cast": nm, "error": str(exc)[:160]})
        if generate and scenes and missing_bg:
            for loc_name in missing_bg:
                try:
                    out = self._redraw_scene_bg(novel_id, name=loc_name)
                    bg_done.append(out.get("location") or loc_name)
                except Exception as exc:
                    bg_err.append({"bg": loc_name, "error": str(exc)[:160]})

        checklist = {}
        try:
            checklist = self.write_visual_checklist(novel_id)
        except Exception as exc:
            runlog.log(f"outline 补图后写视觉清单失败：{exc}", kind="warn")
        runlog.log(
            f"outline 补图 · cast_agent={'on' if cast_agent_ran else 'off'}"
            f" · 角色缺整套{len(missing_cast)}入队{len(queued_cast)}"
            f" · 场景缺{len(missing_bg)}完成{len(bg_done)} · style={sid}",
            kind="video",
        )
        # 开画后若仍 idle 进度，回到 awaiting_parse 提示
        if cast_agent_ran:
            try:
                self._set_run(
                    novel_id,
                    status="idle",
                    step="awaiting_parse",
                    message=(
                        f"定妆 Agent 已跑 · 入队 {len(queued_cast)} 套"
                        f" · 场景 {len(bg_done)} · 可继续分片"
                    ),
                    progress=26,
                    agent="video_cast",
                    skill="video_cast.md",
                )
            except Exception:
                pass
        return {
            "ok": True,
            "style": sid,
            "cast_agent": cast_agent_ran,
            "outline": outline,
            "cast_locks_added": cast_added,
            "loc_locks_added": loc_added,
            "missing_cast": missing_cast,
            "missing_cast_slots": missing_cast_slots,
            "queued_cast": queued_cast,
            "missing_bg": missing_bg,
            "bg_done": bg_done,
            "errors": bg_err,
            "checklist_summary": (checklist or {}).get("summary"),
            "cast_ref_jobs": self.cast_ref_jobs_snapshot(novel_id),
        }

    def build_visual_checklist(self, novel_id: str, *, proj: dict | None = None) -> dict:
        """全书剧本要求的定妆包 + 场景底图清单（needed / done / locked）。"""
        from app.video.cast_pack import ASSET_SLOTS, missing_slots, sync_asset_pack
        from app.video.project import _now

        proj = proj or load_project(self._root(), novel_id)
        root = video_dir(self._root(), novel_id)
        scanned = self.collect_outline_cast_and_locs(novel_id, proj)
        locks = proj.get("locks") or {}
        by_char = {
            str(c.get("name") or "").strip(): c
            for c in (locks.get("characters") or [])
            if str(c.get("name") or "").strip()
        }
        by_loc = {
            str(l.get("name") or "").strip(): l
            for l in (locks.get("locations") or [])
            if str(l.get("name") or "").strip()
        }

        cast_rows: list[dict] = []
        for nm in scanned.get("characters") or []:
            ch = by_char.get(nm) or {"name": nm}
            sync_asset_pack(ch, root)
            pack = dict(ch.get("asset_pack") or {})
            miss = set(missing_slots(ch, root, include_wardrobe=True))
            if not (ch.get("wardrobe_assets") or []):
                if not (root / "locks" / "refs" / f"{nm}_ward0.png").is_file():
                    miss.add("w0")
            slot_status: dict[str, str] = {}
            paths: dict[str, str] = {}
            for s in ASSET_SLOTS:
                rel = str(pack.get(s) or "")
                paths[s] = rel
                if s in miss or not rel or not (root / rel).is_file():
                    # disk fallback
                    fb = root / "locks" / "refs" / f"{nm}_{s}.png"
                    if fb.is_file():
                        paths[s] = f"locks/refs/{nm}_{s}.png"
                        slot_status[s] = "done"
                    else:
                        slot_status[s] = "needed"
                else:
                    slot_status[s] = "done"
            wards = list(ch.get("wardrobe_assets") or []) or [{"slot": "w0", "label": "服装"}]
            for wa in wards:
                if not isinstance(wa, dict):
                    continue
                slot = str(wa.get("slot") or "w0")
                rel = str(wa.get("ref") or "")
                paths[slot] = rel
                ok = bool(rel and (root / rel).is_file())
                if not ok:
                    fb = root / "locks" / "refs" / f"{nm}_ward{slot[1:] if slot.startswith('w') else '0'}.png"
                    if slot.startswith("w") and fb.is_file():
                        paths[slot] = f"locks/refs/{fb.name}"
                        ok = True
                slot_status[slot] = "done" if ok else "needed"
            needed_any = any(v == "needed" for v in slot_status.values())
            locked = bool(ch.get("master_locked")) and not needed_any
            if needed_any:
                status = "needed"
            elif locked:
                status = "locked"
            else:
                status = "done"
            cast_rows.append(
                {
                    "name": nm,
                    "status": status,
                    "master_locked": bool(ch.get("master_locked")),
                    "slots": slot_status,
                    "paths": paths,
                    "role": ch.get("role") or "",
                }
            )

        scene_rows: list[dict] = []
        for loc_name in scanned.get("locations") or []:
            loc = by_loc.get(loc_name) or {"name": loc_name}
            refs = list(loc.get("ref_images") or [])
            key = loc.get("bg_key") or crew_mod.normalize_bg_key(loc_name)
            path = ""
            for r in refs:
                if r and (root / r).is_file():
                    path = r
                    break
            if not path and key and (root / "locks" / "bgs" / f"{key}.png").is_file():
                path = f"locks/bgs/{key}.png"
            status = "done" if path else "needed"
            scene_rows.append(
                {
                    "name": loc_name,
                    "status": status,
                    "path": path,
                    "bg_key": key,
                }
            )

        def _count(rows: list[dict], st: str) -> int:
            return sum(1 for r in rows if r.get("status") == st)

        doc = {
            "novel_id": novel_id,
            "title": proj.get("title") or novel_id,
            "updated_at": _now(),
            "scope": "full_screenplay",
            "source": {
                "screenplay_episodes": len(((proj.get("screenplay") or {}).get("episodes") or [])),
                "outline_episodes": len(((proj.get("episode_outline") or {}).get("episodes") or [])),
                "prod_episodes": len(proj.get("episodes") or []),
            },
            "summary": {
                "cast_total": len(cast_rows),
                "cast_needed": _count(cast_rows, "needed"),
                "cast_done": _count(cast_rows, "done"),
                "cast_locked": _count(cast_rows, "locked"),
                "scene_total": len(scene_rows),
                "scene_needed": _count(scene_rows, "needed"),
                "scene_done": _count(scene_rows, "done"),
            },
            "cast": cast_rows,
            "scenes": scene_rows,
        }
        return doc

    def write_visual_checklist(self, novel_id: str, *, proj: dict | None = None) -> dict:
        """Persist checklist JSON+MD under video/docs/ (durable; 补全缺失 follows this)."""
        from app.video.project import (
            visual_checklist_md_path,
            visual_checklist_path,
        )

        doc = self.build_visual_checklist(novel_id, proj=proj)
        jp = visual_checklist_path(self._root(), novel_id)
        mp = visual_checklist_md_path(self._root(), novel_id)
        jp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        lines = [
            f"# 视觉资产清单 · {doc.get('title') or novel_id}",
            "",
            f"- 更新：{doc.get('updated_at')}",
            f"- 范围：全书剧本（screenplay {doc['source']['screenplay_episodes']} 集"
            f" / outline {doc['source']['outline_episodes']} / prod {doc['source']['prod_episodes']}）",
            f"- 角色：needed {doc['summary']['cast_needed']} · done {doc['summary']['cast_done']} · locked {doc['summary']['cast_locked']} / {doc['summary']['cast_total']}",
            f"- 场景：needed {doc['summary']['scene_needed']} · done {doc['summary']['scene_done']} / {doc['summary']['scene_total']}",
            "",
            "## 角色定妆包",
            "",
            "| 角色 | 状态 | face | fullbody | side | wardrobe | 锁定 |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for c in doc.get("cast") or []:
            slots = c.get("slots") or {}
            ward = ",".join(
                f"{k}:{v}" for k, v in slots.items() if str(k).startswith("w")
            ) or "—"
            lines.append(
                f"| {c.get('name')} | **{c.get('status')}** | {slots.get('face','—')} | {slots.get('fullbody','—')} | {slots.get('side','—')} | {ward} | {'是' if c.get('master_locked') else '否'} |"
            )
        lines += ["", "## 场景底图", "", "| 场景 | 状态 | path |", "| --- | --- | --- |"]
        for s in doc.get("scenes") or []:
            lines.append(f"| {s.get('name')} | **{s.get('status')}** | `{s.get('path') or '—'}` |")
        lines += [
            "",
            "## 用法",
            "",
            "- 提纯确认后自动重写本清单。",
            "- 「补全缺失」按本清单 `needed` 项生成；`done` 且未锁可一键 `locked`。",
            "- 分片/分镜硬门禁：`needed` 非空则阻断。",
            "",
        ]
        mp.write_text("\n".join(lines), encoding="utf-8")
        # stamp on project for UI
        try:
            with self._lock(novel_id):
                p = load_project(self._root(), novel_id)
                p["visual_checklist"] = {
                    "updated_at": doc.get("updated_at"),
                    "summary": doc.get("summary"),
                    "path": "docs/visual-checklist.json",
                    "md": "docs/visual-checklist.md",
                }
                save_project(self._root(), p)
        except Exception:
            pass
        runlog.log(
            f"视觉清单已写 · cast needed {doc['summary']['cast_needed']} / scene needed {doc['summary']['scene_needed']} → {jp}",
            kind="video",
        )
        return doc

    def required_visual_gaps(self, novel_id: str) -> dict:
        """硬门禁用：缺 face/fullbody/side/任一声明服装槽的角色 + 缺底图的场景。"""
        from app.video.cast_pack import missing_slots, sync_asset_pack

        root = video_dir(self._root(), novel_id)
        proj = load_project(self._root(), novel_id)
        cast_gaps: list[str] = []
        for ch in (proj.get("locks") or {}).get("characters") or []:
            nm = str(ch.get("name") or "").strip()
            if not nm:
                continue
            sync_asset_pack(ch, root)
            miss = missing_slots(ch, root, include_wardrobe=True)
            # 无 wardrobe_assets 时至少要求 ward0 文件
            if not (ch.get("wardrobe_assets") or []):
                ward0 = root / "locks" / "refs" / f"{nm}_ward0.png"
                if not ward0.is_file() and "w0" not in miss:
                    miss.append("w0")
            if miss:
                cast_gaps.append(f"{nm}:{','.join(miss)}")
        scene_gaps: list[str] = []
        for loc in (proj.get("locks") or {}).get("locations") or []:
            loc_name = str(loc.get("name") or "").strip()
            if not loc_name:
                continue
            refs = loc.get("ref_images") or []
            ok = any((root / r).is_file() for r in refs if r)
            key = loc.get("bg_key") or crew_mod.normalize_bg_key(loc_name)
            if not ok and key and (root / "locks" / "bgs" / f"{key}.png").is_file():
                ok = True
            if not ok:
                scene_gaps.append(loc_name)
        return {"cast": cast_gaps, "scenes": scene_gaps}

    def ensure_pre_storyboard_visuals(
        self,
        novel_id: str,
        *,
        wait: bool = True,
        scenes: bool = True,
        timeout_sec: float = 1200.0,
    ) -> dict:
        """提纯确认剧本后、分镜/成片前：抽齐具名角色 + 生成全套定妆与场景 BG。

        wait=True 时阻塞到 album/BG 齐或超时，避免无脸分镜。
        """
        try:
            self.seed_cast_inventory(novel_id, save=True)
        except Exception as exc:
            runlog.log(f"分镜前抽清单失败：{exc}", kind="warn")
        try:
            self.write_visual_checklist(novel_id)
        except Exception as exc:
            runlog.log(f"分镜前写视觉清单失败：{exc}", kind="warn")
        out = self.ensure_outline_visuals(novel_id, generate=True, scenes=scenes)
        # 再扫一轮：任何缺槽角色强制补全（含已有 face 缺 side 等）
        try:
            ens = self.ensure_cast_refs(
                novel_id, force=False, missing_only=True, wait=bool(wait)
            )
            out["ensure_cast_refs"] = {
                k: ens.get(k) for k in ("queued", "already_running", "message", "waited") if k in ens or True
            }
        except Exception as exc:
            out.setdefault("errors", []).append({"cast_wait": str(exc)[:200]})
            runlog.log(f"分镜前定妆等待失败：{exc}", kind="warn")
        if wait:
            # 超时兜底轮询（ensure_cast_refs wait 可能只等本次入队）
            deadline = time.time() + max(30.0, float(timeout_sec or 1200))
            root = video_dir(self._root(), novel_id)
            from app.video.cast_pack import missing_slots, sync_asset_pack

            while time.time() < deadline:
                proj = load_project(self._root(), novel_id)
                pending: list[str] = []
                for ch in (proj.get("locks") or {}).get("characters") or []:
                    nm = ch.get("name") or ""
                    if not nm:
                        continue
                    sync_asset_pack(ch, root)
                    miss = missing_slots(ch, root, include_wardrobe=True)
                    if miss:
                        pending.append(f"{nm}:{','.join(miss)}")
                bg_pending: list[str] = []
                if scenes:
                    for loc in (proj.get("locks") or {}).get("locations") or []:
                        loc_name = loc.get("name") or ""
                        refs = loc.get("ref_images") or []
                        ok = any((root / r).is_file() for r in refs) if refs else False
                        key = loc.get("bg_key") or crew_mod.normalize_bg_key(loc_name)
                        if not ok and key and (root / "locks" / "bgs" / f"{key}.png").is_file():
                            ok = True
                        if loc_name and not ok:
                            bg_pending.append(loc_name)
                out["pending_cast_slots"] = pending
                out["pending_bg"] = bg_pending
                if not pending and not bg_pending:
                    out["ready"] = True
                    runlog.log("分镜前视觉资产已齐（定妆整套 + 场景 BG）", kind="video")
                    break
                # 仍缺则再踢一次，避免队列丢任务
                try:
                    self.ensure_cast_refs(novel_id, missing_only=True, wait=False)
                except Exception:
                    pass
                if scenes and bg_pending:
                    for loc_name in list(bg_pending)[:6]:
                        try:
                            self._redraw_scene_bg(novel_id, name=loc_name)
                        except Exception:
                            pass
                time.sleep(4.0)
            else:
                out["ready"] = False
                runlog.log(
                    f"分镜前视觉等待超时 · 仍缺定妆 {out.get('pending_cast_slots')} · 场景 {out.get('pending_bg')}",
                    kind="warn",
                )
        else:
            out["ready"] = not (out.get("missing_cast") or out.get("missing_bg"))
        return out

    def ensure_library_bgm(self, novel_id: str, *, duration_sec: float = 90.0) -> dict:
        """Generate a soft BGM into locks/audio for the library."""
        from app.video.audio_mix import ensure_soft_bgm
        from app.video.providers import _find_ffmpeg

        ffmpeg = _find_ffmpeg()
        if not ffmpeg:
            raise RuntimeError("找不到 ffmpeg，无法生成 BGM")
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            root = video_dir(self._root(), novel_id)
            out = root / "locks" / "audio" / "soft_bgm.mp3"
            out.parent.mkdir(parents=True, exist_ok=True)
            ensure_soft_bgm(ffmpeg, out, duration_sec=float(duration_sec or 90))
            rel = str(out.relative_to(root))
            rend = dict(proj.get("render") or {})
            polish = dict(rend.get("polish") or {})
            polish["bgm_enabled"] = True
            polish["bgm_path"] = rel
            polish.setdefault("bgm_volume", 0.22)
            rend["polish"] = polish
            proj["render"] = rend
            proj["polish"] = polish
            sel = dict(proj.get("library_selection") or {})
            sel["bgm"] = rel
            proj["library_selection"] = sel
            save_project(self._root(), proj)
            return {"ok": True, "path": rel, "bytes": out.stat().st_size}
    def export(self, novel_id: str, *, force: bool = False) -> dict:
        proj = load_project(self._root(), novel_id)
        gate = proj.get("cover_gate") or {}
        if (
            not force
            and proj.get("cover")
            and gate.get("status") == "pending"
        ):
            raise RuntimeError("封面尚未确认：请先在视频页通过封面闸，或 force 导出")
        if not force and gate.get("status") == "rejected":
            raise RuntimeError("封面已驳回：请重跑封面后再确认")
        zpath = export_video_zip(self._root(), novel_id)
        return {
            "zip": str(zpath),
            "zip_name": zpath.name,
            "progress": progress_snapshot(proj),
            "cover_gate": gate,
        }

    def cast_ref_jobs_snapshot(self, novel_id: str) -> dict[str, dict[str, Any]]:
        with self._cast_lock:
            jobs = dict(self._cast_jobs.get(novel_id) or {})
        # drop stale done/error after a short window so UI can clear
        now = time.time()
        out: dict[str, dict[str, Any]] = {}
        for name, job in jobs.items():
            st = job.get("status")
            if st in {"done", "error", "skipped"} and now - float(job.get("updated_at") or 0) > 12:
                continue
            out[name] = dict(job)
        return out

    def _set_cast_job(self, novel_id: str, name: str, **fields: Any) -> None:
        with self._cast_lock:
            bucket = self._cast_jobs.setdefault(novel_id, {})
            cur = dict(bucket.get(name) or {})
            cur.update(fields)
            cur["name"] = name
            cur["updated_at"] = time.time()
            bucket[name] = cur

    @staticmethod
    def _norm_cast_name(name: str) -> str:
        return "".join(str(name or "").split()).casefold()

    def _find_cast_lock(self, chars: list[dict], name: str) -> dict | None:
        """Exact / alias / fuzzy name match against locks.characters."""
        target = (name or "").strip()
        if not target:
            return None
        tn = self._norm_cast_name(target)
        for ch in chars:
            n = (ch.get("name") or "").strip()
            if n == target or self._norm_cast_name(n) == tn:
                return ch
            for al in ch.get("aliases") or []:
                if str(al).strip() == target or self._norm_cast_name(al) == tn:
                    return ch
        for ch in chars:
            n = (ch.get("name") or "").strip()
            if n and (target in n or n in target):
                return ch
        return None

    def _ensure_cast_lock_entry(
        self, proj: dict, name: str, *, novel: dict | None = None, path: str = ""
    ) -> dict:
        """按 name 匹配 locks；缺则从小说人设/路径新建一条。"""
        from app.video.face_lock import ensure_character_face_lock
        from app.video.face_weights import default_ip_adapter
        from app.video.novel_cast import character_bible, prepare_character_lock
        from app.video.render_spec import project_style_id, project_style_label

        locks = dict(proj.get("locks") or {})
        chars = list(locks.get("characters") or [])
        hit = self._find_cast_lock(chars, name)
        if hit is not None:
            return hit
        nm = (name or "").strip() or Path(path or "").stem.replace("_face", "")
        if not nm or nm in {"封面", "cover"}:
            raise RuntimeError("无法为该素材建立角色 lock")
        # 从小说人设补 traits
        bible = {}
        if novel is None:
            try:
                novel = self.store.load_novel(proj.get("novel_id") or "")
            except Exception:
                novel = None
        for c in character_bible(novel) if novel else []:
            if (c.get("name") or "") == nm or self._norm_cast_name(c.get("name") or "") == self._norm_cast_name(nm):
                bible = c
                break
        style_id = project_style_id(proj)
        style_label = project_style_label(proj)
        aspect = (proj.get("render") or {}).get("aspect") or proj.get("aspect") or "16:9"
        stub = {
            "name": nm,
            "face_id": f"face_{nm}",
            "role": bible.get("role") or "",
            "appearance": bible.get("appearance") or bible.get("identity") or "",
            "identity": bible.get("identity") or "",
            "gender": bible.get("gender") or "",
            "age": bible.get("age") or "",
            "hair": bible.get("hair") or "",
            "ref_images": [path] if path else [],
            "ref_ready": bool(path),
            "ip_adapter": default_ip_adapter(faceid_ready=False),
            "do_not": ["随意改脸", "换脸", "换发型串人", "复用他人参考图"],
        }
        if path:
            stub["ref_images"] = [path]
        ch = prepare_character_lock(stub, novel or {}, style_label=style_label, aspect=aspect)
        ch = ensure_character_face_lock(ch)
        chars.append(ch)
        locks["characters"] = chars
        proj["locks"] = harden_locks(locks)
        runlog.log(f"定妆补 lock：{nm}（从素材/人设新建）", kind="video")
        return ch

    def set_cast_master_lock(
        self, novel_id: str, *, name: str, locked: bool = True
    ) -> dict:
        """锁定/解锁角色母版；仅 master_locked 的卡可进对镜。"""
        nm = (name or "").strip()
        if not nm:
            raise RuntimeError("缺少角色名")
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            locks = dict(proj.get("locks") or {})
            chars = list(locks.get("characters") or [])
            ch = self._find_cast_lock(chars, nm)
            if ch is None:
                raise RuntimeError(f"找不到角色：{nm}")
            refs = list(ch.get("ref_images") or [])
            vroot = video_dir(self._root(), novel_id)
            ok = any((vroot / r).is_file() for r in refs) if refs else False
            if locked and not ok:
                raise RuntimeError(f"{ch.get('name') or nm} 尚无定妆图，无法锁定母版")
            ch["master_locked"] = bool(locked)
            if locked:
                ch["master_ref"] = ch.get("master_ref") or (refs[0] if refs else "")
                ch["ref_ready"] = True
                if not str(ch.get("card_version") or "").strip():
                    ch["card_version"] = "V1"
            locks["characters"] = chars
            proj["locks"] = harden_locks(locks)
            save_project(self._root(), proj)
            self._sync_novel_pointer(novel_id, proj)
            runlog.log(
                f"{'🔒' if locked else '🔓'} 母版{'锁定' if locked else '解锁'} · {ch.get('name') or nm}",
                kind="video",
            )
            return {
                "ok": True,
                "name": ch.get("name") or nm,
                "master_locked": bool(ch.get("master_locked")),
                "master_ref": ch.get("master_ref") or "",
                "project": proj,
            }

    def update_cast_body_lock(
        self,
        novel_id: str,
        *,
        name: str,
        height_cm: int | None = None,
        wardrobe_mode: str | None = None,
        wardrobe: str | list | None = None,
        wardrobe_sets: list[str] | str | None = None,
        unlock: bool = False,
    ) -> dict:
        """更新全片共用的身高/服装锁；可选顺带解锁母版以便重绘。"""
        from app.video.novel_cast import (
            apply_body_lock_fields,
            normalize_wardrobe_mode,
            wardrobe_sets_of,
        )

        nm = (name or "").strip()
        if not nm:
            raise RuntimeError("缺少角色名")
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            locks = dict(proj.get("locks") or {})
            chars = list(locks.get("characters") or [])
            ch = self._find_cast_lock(chars, nm)
            if ch is None:
                raise RuntimeError(f"找不到角色：{nm}")
            if height_cm is not None:
                try:
                    h = int(height_cm)
                except (TypeError, ValueError) as exc:
                    raise RuntimeError("身高须为厘米数字") from exc
                if not (120 <= h <= 220):
                    raise RuntimeError("身高须在 120–220cm")
                ch["height_cm"] = h
                ch["height"] = h
            if wardrobe_mode is not None:
                ch["wardrobe_mode"] = normalize_wardrobe_mode(wardrobe_mode)
            if wardrobe_sets is not None:
                ch["wardrobe_sets"] = wardrobe_sets
            elif wardrobe is not None:
                if isinstance(wardrobe, list):
                    ch["wardrobe"] = [str(x).strip() for x in wardrobe if str(x).strip()]
                    ch["wardrobe_sets"] = list(ch["wardrobe"])
                else:
                    text = str(wardrobe or "").strip()
                    lines = [ln.strip() for ln in text.replace("；", "\n").splitlines() if ln.strip()]
                    if len(lines) <= 1 and "、" in text:
                        lines = [p.strip() for p in text.split("、") if p.strip()]
                    ch["wardrobe"] = lines or ([text] if text else [])
                    ch["wardrobe_sets"] = list(ch["wardrobe"])
            if unlock:
                ch["master_locked"] = False
            ch = apply_body_lock_fields(ch)
            for i, c in enumerate(chars):
                if c is ch or (c.get("name") or "") == (ch.get("name") or nm):
                    chars[i] = ch
                    break
            locks["characters"] = chars
            proj["locks"] = harden_locks(locks)
            save_project(self._root(), proj)
            self._sync_novel_pointer(novel_id, proj)
            runlog.log(
                f"🎚 定妆体型/服装锁 · {ch.get('name') or nm} · "
                f"{ch.get('height_cm')}cm · {ch.get('wardrobe_mode')} · "
                f"{len(wardrobe_sets_of(ch))}套"
                + (" · 已解锁母版" if unlock else ""),
                kind="video",
            )
            return {
                "ok": True,
                "name": ch.get("name") or nm,
                "height_cm": ch.get("height_cm"),
                "wardrobe_mode": ch.get("wardrobe_mode"),
                "wardrobe_sets": wardrobe_sets_of(ch),
                "master_locked": bool(ch.get("master_locked")),
                "project": proj,
            }

    def refill_screenplay_visuals(
        self,
        novel_id: str,
        *,
        wait: bool = False,
        auto_lock_ready: bool = True,
    ) -> dict:
        """补全缺失 / 提纯后：扫全书剧本全部集 → 抽角色+场景 → 生成缺图 → 可选锁定已齐未锁。"""
        scanned = self.collect_outline_cast_and_locs(novel_id)
        try:
            self.seed_cast_inventory(novel_id, save=True)
        except Exception as exc:
            runlog.log(f"全书补图抽清单失败：{exc}", kind="warn")
        # 场景 + 定妆整套（异步或等待）
        outline = self.ensure_outline_visuals(novel_id, generate=True, scenes=True)
        cast_q = self.ensure_cast_refs(
            novel_id, name=None, force=False, missing_only=True, wait=bool(wait)
        )
        locked: list[str] = []
        if auto_lock_ready:
            from app.video.cast_pack import missing_slots, sync_asset_pack

            with self._lock(novel_id):
                proj = load_project(self._root(), novel_id)
                vroot = video_dir(self._root(), novel_id)
                for ch in (proj.get("locks") or {}).get("characters") or []:
                    nm = str(ch.get("name") or "").strip()
                    if not nm or ch.get("master_locked"):
                        continue
                    sync_asset_pack(ch, vroot)
                    if missing_slots(ch, vroot, include_wardrobe=True):
                        continue
                    # 图齐未锁 → 自动锁定，便于对镜
                    try:
                        # inline lock without nested ensure
                        ch["master_locked"] = True
                        locked.append(nm)
                    except Exception:
                        pass
                if locked:
                    save_project(self._root(), proj)
            for nm in locked:
                try:
                    self.set_cast_master_lock(novel_id, name=nm, locked=True)
                except Exception as exc:
                    runlog.log(f"自动锁定失败 {nm}：{exc}", kind="warn")
        gaps = self.required_visual_gaps(novel_id)
        checklist = {}
        try:
            checklist = self.write_visual_checklist(novel_id)
        except Exception as exc:
            runlog.log(f"补全后写视觉清单失败：{exc}", kind="warn")
        runlog.log(
            f"全书补图 · 扫到角色 {len(scanned.get('characters') or [])} / 场景 {len(scanned.get('locations') or [])}"
            f" · 入队 {(cast_q or {}).get('queued')} · 自动锁 {locked} · 仍缺 {gaps}",
            kind="video",
        )
        return {
            "ok": True,
            "scope": "full_screenplay",
            "scanned_characters": scanned.get("characters") or [],
            "scanned_locations": scanned.get("locations") or [],
            "outline": {
                k: outline.get(k)
                for k in (
                    "missing_cast",
                    "queued_cast",
                    "missing_bg",
                    "bg_done",
                    "cast_locks_added",
                    "loc_locks_added",
                )
            },
            "cast_ref": {
                k: cast_q.get(k) for k in ("queued", "already_running", "message") if isinstance(cast_q, dict)
            },
            "auto_locked": locked,
            "gaps": gaps,
            "checklist": {
                "summary": (checklist or {}).get("summary"),
                "path": "docs/visual-checklist.json",
                "md": "docs/visual-checklist.md",
            },
            "cast_ref_jobs": self.cast_ref_jobs_snapshot(novel_id),
        }

    def enqueue_cast_refs(
        self,
        novel_id: str,
        *,
        name: str | None = None,
        force: bool = False,
        missing_only: bool = True,
        note: str = "",
        slot: str | None = None,
        rescan: bool = False,
    ) -> dict:
        """Queue定妆 album/wardrobe slots asynchronously; does not block the desk UI."""
        from app.video.cast_pack import missing_slots, normalize_slot, sync_asset_pack

        suggestion = (note or "").strip()
        slot_req = normalize_slot(slot) if slot else None
        work: list[tuple[str, str]] = []  # (name, slot)
        # 批量「补全缺失」：先扫全书剧本再入队（非整集当前页）
        target_pre = (name or "").strip()
        if rescan or (not target_pre and missing_only and not slot_req):
            try:
                self.seed_cast_inventory(novel_id, save=True)
            except Exception as exc:
                runlog.log(f"定妆补全前全书抽清单失败：{exc}", kind="warn")
            try:
                self.ensure_outline_visuals(novel_id, generate=True, scenes=True)
            except Exception as exc:
                runlog.log(f"定妆补全前场景开画失败：{exc}", kind="warn")
        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            proj = load_project(self._root(), novel_id)
            locks = proj.get("locks") or {}
            chars = list(locks.get("characters") or [])
            if not chars:
                # 补全缺失前先抽清单（A 冻结后即可批量 Flux）
                try:
                    self.seed_cast_inventory(novel_id, proj=proj, save=False)
                except Exception as exc:
                    runlog.log(f"定妆前抽清单失败：{exc}", kind="warn")
                locks = proj.get("locks") or {}
                chars = list(locks.get("characters") or [])
            vroot = video_dir(self._root(), novel_id)
            target = (name or "").strip()
            if target:
                hit = self._ensure_cast_lock_entry(proj, target, novel=novel)
                sync_asset_pack(hit, vroot)
                nm = hit.get("name") or target
                if slot_req:
                    work.append((nm, slot_req))
                elif force:
                    # Force full album: face + side + fullbody + wardrobe w0..
                    from app.video.cast_pack import ASSET_SLOTS

                    sync_asset_pack(hit, vroot)
                    work.extend((nm, s) for s in ASSET_SLOTS)
                    w_ids = [
                        str(a.get("slot") or "")
                        for a in (hit.get("wardrobe_assets") or [])
                        if isinstance(a, dict) and a.get("slot")
                    ] or ["w0"]
                    work.extend((nm, s) for s in w_ids)
                else:
                    miss = missing_slots(hit, vroot, include_wardrobe=True)
                    work.extend((nm, s) for s in (miss or ["face"]))
                save_project(self._root(), proj)
            else:
                if not chars:
                    raise RuntimeError("尚无角色清单——请先冻结大纲或确认设定")
                for c in chars:
                    nm = c.get("name") or "char"
                    sync_asset_pack(c, vroot)
                    if force and not missing_only:
                        from app.video.cast_pack import ASSET_SLOTS

                        if slot_req:
                            work.append((nm, slot_req))
                        else:
                            sync_asset_pack(c, vroot)
                            work.extend((nm, s) for s in ASSET_SLOTS)
                            w_ids = [
                                str(a.get("slot") or "")
                                for a in (c.get("wardrobe_assets") or [])
                                if isinstance(a, dict) and a.get("slot")
                            ] or ["w0"]
                            work.extend((nm, s) for s in w_ids)
                        continue
                    miss = missing_slots(c, vroot, include_wardrobe=True)
                    if missing_only and not force:
                        work.extend((nm, s) for s in miss)
                    elif miss:
                        work.extend((nm, s) for s in miss)
                if not work and missing_only and not force:
                    save_project(self._root(), proj)
                    return {
                        "accepted": True,
                        "async": True,
                        "queued": [],
                        "already_running": [],
                        "cast_ref_jobs": self.cast_ref_jobs_snapshot(novel_id),
                        "message": "无缺失定妆/服装槽",
                    }
                save_project(self._root(), proj)
        # Enforce 正面→全身→侧面→服装 queue order
        try:
            from app.video.cast_pack import sort_album_work

            work = sort_album_work(work)
        except Exception:
            pass
        queued: list[str] = []
        already: list[str] = []
        with self._cast_lock:
            q = self._cast_queues.setdefault(novel_id, deque())
            jobs = self._cast_jobs.setdefault(novel_id, {})
            for n, sl in work:
                job_key = f"{n}::{sl}"
                cur = jobs.get(job_key) or jobs.get(n) or {}
                if cur.get("status") in {"queued", "running"}:
                    already.append(job_key)
                    continue
                item = {
                    "name": n,
                    "slot": sl,
                    "force": bool(force),
                    "missing_only": bool(missing_only) and not force,
                    "note": suggestion,
                }
                jobs[job_key] = {
                    "name": n,
                    "slot": sl,
                    "status": "queued",
                    "pct": 4,
                    "message": f"排队中·{sl}" + (f" · 建议：{suggestion[:40]}" if suggestion else ""),
                    "force": item["force"],
                    "note": suggestion,
                    "error": "",
                    "updated_at": time.time(),
                }
                q.append(item)
                queued.append(job_key)
            # Album IP chain needs face→fullbody→side serial order; keep cast workers at 1
            conc = 1
            alive = [t for t in (self._cast_workers.get(novel_id) or []) if t.is_alive()]
            want = min(conc, len(q)) if q else 0
            while len(alive) < want:
                th = threading.Thread(
                    target=self._cast_ref_worker,
                    args=(novel_id,),
                    name=f"cast-ref-{novel_id[:8]}-{len(alive)}",
                    daemon=True,
                )
                alive.append(th)
                th.start()
            self._cast_workers[novel_id] = alive

        return {
            "accepted": True,
            "async": True,
            "queued": queued,
            "already_running": already,
            "cast_ref_jobs": self.cast_ref_jobs_snapshot(novel_id),
            "concurrency": conc,
        }

    def _cast_ref_worker(self, novel_id: str) -> None:
        token = runlog.bind(novel_id)
        try:
            while True:
                with self._cast_lock:
                    q = self._cast_queues.get(novel_id) or deque()
                    if not q:
                        alive = [
                            t
                            for t in (self._cast_workers.get(novel_id) or [])
                            if t.is_alive() and t is not threading.current_thread()
                        ]
                        if alive:
                            self._cast_workers[novel_id] = alive
                        else:
                            self._cast_workers.pop(novel_id, None)
                        break
                    item = q.popleft()
                # Album chain waits: fullbody←face; side←face+fullbody
                slot_peek = str(item.get("slot") or "face")
                if slot_peek in {"fullbody", "side"}:
                    from app.video.cast_pack import album_ip_ref_chain, sync_asset_pack

                    defer = False
                    try:
                        with self._lock(novel_id):
                            proj_w = load_project(self._root(), novel_id)
                            ch_w = self._find_cast_lock(
                                (proj_w.get("locks") or {}).get("characters") or [],
                                item.get("name") or "",
                            )
                            vroot_w = video_dir(self._root(), novel_id)
                            pack_w = {}
                            if ch_w:
                                sync_asset_pack(ch_w, vroot_w)
                                pack_w = ch_w.get("asset_pack") or {}
                            refs_now = album_ip_ref_chain(
                                slot_peek,
                                pack_w,
                                vroot=vroot_w,
                                name=(ch_w or {}).get("name") or item.get("name") or "",
                            )
                        with self._cast_lock:
                            jobs_w = self._cast_jobs.get(novel_id) or {}
                            face_busy = (jobs_w.get(f"{item.get('name')}::face") or {}).get(
                                "status"
                            ) in {"queued", "running"}
                            full_busy = (jobs_w.get(f"{item.get('name')}::fullbody") or {}).get(
                                "status"
                            ) in {"queued", "running"}
                            need = 1 if slot_peek == "fullbody" else 2
                            upstream_busy = face_busy if slot_peek == "fullbody" else (face_busy or full_busy)
                            if len(refs_now) < need and upstream_busy:
                                item["_chain_waits"] = int(item.get("_chain_waits") or 0) + 1
                                if item["_chain_waits"] <= 60:
                                    q = self._cast_queues.setdefault(novel_id, deque())
                                    q.append(item)
                                    defer = True
                    except Exception:
                        defer = False
                    if defer:
                        time.sleep(1.2)
                        continue
                name = item["name"]
                slot = str(item.get("slot") or "face")
                job_key = f"{name}::{slot}"
                try:
                    self._set_cast_job(
                        novel_id,
                        job_key,
                        status="running",
                        pct=12,
                        message=f"定妆绘制中·{slot}…",
                        error="",
                    )
                    result = self._generate_one_cast_ref(
                        novel_id,
                        name=name,
                        force=bool(item.get("force")),
                        missing_only=bool(item.get("missing_only", True)),
                        note=str(item.get("note") or ""),
                        slot=slot,
                    )
                    if result.get("skipped"):
                        self._set_cast_job(
                            novel_id,
                            job_key,
                            status="skipped",
                            pct=100,
                            message=f"已有{slot}，已跳过",
                        )
                    else:
                        self._set_cast_job(
                            novel_id,
                            job_key,
                            status="done",
                            pct=100,
                            message=f"定妆完成·{slot}",
                            rel=result.get("rel") or "",
                        )
                except Exception as exc:
                    runlog.log(f"定妆失败：{name}/{slot} · {exc}", kind="error")
                    self._set_cast_job(
                        novel_id,
                        job_key,
                        status="error",
                        pct=100,
                        message=f"定妆失败·{slot}",
                        error=str(exc),
                    )
                    # OOM：清空剩余排队，避免继续打满显存
                    err_l = str(exc).lower()
                    if "oom" in err_l or "out of memory" in err_l or "serial_busy" in err_l:
                        with self._cast_lock:
                            q = self._cast_queues.get(novel_id) or deque()
                            while q:
                                skipped = q.popleft()
                                self._set_cast_job(
                                    novel_id,
                                    skipped.get("name") or "?",
                                    status="error",
                                    pct=100,
                                    message="定妆 OOM 硬停（队列已清空）",
                                    error=str(exc)[:200],
                                )
                        runlog.log("定妆 OOM 硬停：已清空排队，不重试", kind="error")
                        break
        finally:
            runlog.unbind(token)

    def _generate_one_cast_ref(
        self,
        novel_id: str,
        *,
        name: str,
        force: bool = False,
        missing_only: bool = True,
        note: str = "",
        slot: str | None = None,
    ) -> dict:
        """Generate one character asset-pack slot (face/side/fullbody); FaceID stays on face."""
        from app.video.cast_pack import (
            album_ip_ref_chain,
            album_slot_negative,
            compose_album_slot_prompt,
            is_wardrobe_slot,
            looks_like_multi_panel_sheet,
            normalize_slot,
            slot_rel_path,
            sync_asset_pack,
            wardrobe_slot_index,
        )
        from app.video.novel_cast import (
            face_file_is_duplicate,
            face_seed_key,
            note_changes_identity,
            prepare_character_lock,
            ref_prompt_for_character,
        )
        from app.video.providers import image_provider_for_cast
        from app.video.render_spec import compose_image_prompt, compose_negative, project_style_id, project_style_label

        suggestion = (note or "").strip()
        slot_id = normalize_slot(slot or "face")
        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            proj = load_project(self._root(), novel_id)
            locks = proj.get("locks") or {}
            # 匹配或新建 lock（库卡孤儿如 HR经理）
            ch = self._ensure_cast_lock_entry(proj, name, novel=novel)
            name = ch.get("name") or name
            chars = list((proj.get("locks") or {}).get("characters") or [])
            render = dict(proj.get("render") or {})
            from app.video.render_spec import STYLE_PRESETS, is_flux_anime_style, style_prompt_bits

            from app.video.render_spec import project_aspect, sync_render_style_labels

            # 定妆跟提纯确认风格，禁止偷偷改成 anime_90s / live
            proj = sync_render_style_labels(proj)
            locks = proj.get("locks") or locks
            render = dict(proj.get("render") or {})
            style_id = project_style_id(proj)
            style_label = project_style_label(proj)
            style_suffix = ((locks.get("style") or {}).get("style_suffix") or "").strip()
            if is_flux_anime_style(style_id):
                pos, _ = style_prompt_bits(style_id)
                need = "1990s" if style_id == "anime_90s" else "anime"
                if need not in style_suffix.lower():
                    style_suffix = pos
            aspect = project_aspect(proj)
            providers = proj.get("providers")
            ch = prepare_character_lock(
                ch, novel, style_label=style_label, aspect=aspect, note=suggestion
            )
            # 与全表角色拉开年龄/发型/服装差异，禁止塌成同脸
            try:
                from app.video.novel_cast import diversify_cast_traits

                peers = diversify_cast_traits(
                    [prepare_character_lock(c, novel, style_label=style_label, aspect=aspect) for c in chars]
                    + ([ch] if not any((c.get("name") or "") == name for c in chars) else [])
                )
                hit = next((c for c in peers if (c.get("name") or "") == name), None)
                if hit:
                    ch = hit
            except Exception:
                pass
            face_id = ch.get("face_id") or f"face_{name}"
            seed_key = ch.get("seed") or face_seed_key(ch)
            # 永远从角色锁重建身份块（年龄/种族/发型/五官/身高/服装）；
            # 库卡英文全文只作 supplement，禁止用纯风格词覆盖外貌
            base_prompt = ref_prompt_for_character(
                ch, style_label=style_label, aspect=aspect, note=suggestion
            )
            ward_idx = wardrobe_slot_index(slot_id) if is_wardrobe_slot(slot_id) else 0
            ward_label = ""
            if is_wardrobe_slot(slot_id):
                from app.video.novel_cast import wardrobe_sets_of

                sets = wardrobe_sets_of(ch) or ["signature outfit"]
                ward_label = sets[ward_idx] if ward_idx < len(sets) else sets[0]
            # Album slots: lock to face master; ban multi-panel / style collage
            ref_prompt = compose_album_slot_prompt(
                slot=slot_id,
                base_prompt=base_prompt,
                ch=ch,
                wardrobe_label=ward_label,
            )
            ch["ref_prompt"] = base_prompt if slot_id == "face" else ch.get("ref_prompt") or base_prompt
            # 重绘正面后须重新锁定母版；侧面/全身/服装不解锁 face 母版
            if (force or suggestion) and slot_id == "face":
                ch["master_locked"] = False
            vroot = video_dir(self._root(), novel_id)
            refs_dir = vroot / "locks" / "refs"
            refs_dir.mkdir(parents=True, exist_ok=True)
            sync_asset_pack(ch, vroot)
            pack = dict(ch.get("asset_pack") or {})
            if is_wardrobe_slot(slot_id):
                assets = list(ch.get("wardrobe_assets") or [])
                while len(assets) <= ward_idx:
                    assets.append({})
                rel = str(assets[ward_idx].get("ref") or slot_rel_path(name, slot_id))
                assets[ward_idx] = {
                    **dict(assets[ward_idx]),
                    "ref": rel,
                    "slot": slot_id,
                    "index": ward_idx,
                }
                ch["wardrobe_assets"] = assets
            else:
                rel = str(pack.get(slot_id) or slot_rel_path(name, slot_id))
                pack[slot_id] = rel
                ch["asset_pack"] = pack
            path = vroot / rel
            face_rel = str(pack.get("face") or slot_rel_path(name, "face"))
            face_path = vroot / face_rel
            exists = path.is_file() and path.stat().st_size > 2000
            if exists and not force and missing_only:
                sync_asset_pack(ch, vroot)
                ch["face_id"] = face_id
                if slot_id == "face":
                    ch["master_ref"] = rel
                for i, c in enumerate(chars):
                    if (c.get("name") or "") == name or self._find_cast_lock([c], name) is c:
                        chars[i] = ch
                        break
                else:
                    chars.append(ch)
                locks = dict(proj.get("locks") or {})
                locks["characters"] = chars
                proj["locks"] = harden_locks(locks)
                save_project(self._root(), proj)
                return {"skipped": True, "rel": rel, "name": name, "slot": slot_id}
            save_project(self._root(), proj)

        job_key = f"{name}::{slot_id}"
        self._set_cast_job(
            novel_id,
            job_key,
            status="running",
            pct=35,
            message=f"生图中·{slot_id}" + (f" · 建议：{suggestion[:36]}" if suggestion else ""),
            note=suggestion,
        )
        # anime：生图前腾 GPU，且永不进 SDXL
        try:
            from app.video.ltx_worker import serial_unload

            serial_unload("pre_cast_ref")
        except Exception:
            pass
        img = image_provider_for_cast(style_id, providers)
        tip = f" · 建议：{suggestion[:60]}" if suggestion else ""
        runlog.log(
            f"🎨 定妆参考：{name}/{slot_id} · {style_label}/{style_id} · {ch.get('gender')}/{ch.get('age')}岁/{ch.get('hair')}"
            f"{'（重绘）' if exists and force else ''}{tip}",
            kind="video",
        )
        anime_mode = style_id in {"anime", "anime_90s", "comic", "ink"}
        # Album IP chain: fullbody←face master; side←face+fullbody dual refs
        face_ready = face_path.is_file() and face_path.stat().st_size > 2000
        id_refs = album_ip_ref_chain(slot_id, pack, vroot=vroot, name=name)
        if slot_id == "face" and exists and force and not note_changes_identity(suggestion) and len(suggestion) < 40:
            id_refs = [rel]
        use_album_ip = bool(
            not anime_mode
            and not is_wardrobe_slot(slot_id)
            and slot_id in {"fullbody", "side"}
            and id_refs
        )
        # 身份块已在 ref_prompt；这里只钉项目风格/画幅，不丢外貌
        from app.video.render_spec import enforce_project_style_prompt

        cast_prompt, cast_negative = enforce_project_style_prompt(
            ref_prompt,
            style_id,
            aspect=aspect,
            negative=((locks.get("style") or {}).get("negative_suffix") or ""),
            style_suffix=style_suffix,
            video_kind=render.get("video_kind"),
        )
        cast_negative = album_slot_negative(slot_id, cast_negative)
        # Derived album slots with face/full refs → SDXL IP-Adapter (storyboard FaceID exception)
        img_ip = None
        if use_album_ip:
            try:
                from app.video.local_image import LocalSDXLImageProvider, ip_adapter_ready

                if ip_adapter_ready():
                    img_ip = LocalSDXLImageProvider()
                    runlog.log(
                        f"🔗 定妆 IP 链：{name}/{slot_id} ← {', '.join(id_refs)}",
                        kind="video",
                    )
            except Exception as exc:
                runlog.log(f"定妆 IP 链不可用，回落 Flux：{exc}", kind="warn")
                img_ip = None
        for attempt in range(2):
            seed_try = (
                seed_key
                if (attempt == 0 and slot_id == "face")
                else face_seed_key(ch, nonce=f"{slot_id}{attempt}")
            )
            if use_album_ip and img_ip is not None and attempt == 0:
                from app.video.face_weights import REF_ONLY_WEIGHT_DEFAULT, clamp_ref_only, default_ip_adapter

                ip = default_ip_adapter(faceid_ready=False)
                ip.update(
                    {
                        "enabled": True,
                        "required": True,
                        "model": "ip-adapter-sdxl",
                        "allow_sdxl_faceid": True,
                        "cast_ref": True,
                        "cast_album_ip": True,
                        "album_slot": slot_id,
                        "style": style_id,
                        "weight": clamp_ref_only(
                            0.42 if slot_id == "side" else REF_ONLY_WEIGHT_DEFAULT
                        ),
                    }
                )
                ip["ref_only_weight"] = ip["weight"]
                gen_img = img_ip
            else:
                ip = {
                    "enabled": False,
                    "required": False,
                    "anime_skip_sdxl_ip": True,
                    "anime_cast_sdxl": False,
                    "forbid_sdxl": True,
                    "cast_ref": True,
                    "style": style_id,
                }
                gen_img = img
            # 永不引用其他角色的 ref_images
            gen_kw = dict(
                title=f"{name}-{slot_id}",
                subtitle=cast_prompt,
                seed=seed_try,
                face_refs=[
                    {
                        "face_id": face_id,
                        "name": name,
                        "ref_images": list(id_refs) if (use_album_ip and attempt == 0) else (
                            [face_rel] if (slot_id != "face" and face_ready and attempt == 0) else []
                        ),
                        "master_ref": face_rel if face_ready else "",
                        "faceid_ref": face_rel if face_ready else "",
                    }
                ],
                ip_adapter=ip,
                video_root=vroot,
                style=style_id,
            )
            meta_gen = None
            gen_err = ""
            with self._cast_gpu_lock:
                try:
                    meta_gen = gen_img.generate(path, **gen_kw, negative=cast_negative)
                except TypeError:
                    gen_kw.pop("style", None)
                    try:
                        meta_gen = gen_img.generate(path, **gen_kw, negative=cast_negative)
                    except TypeError:
                        try:
                            meta_gen = gen_img.generate(path, **gen_kw)
                        except Exception as exc:
                            gen_err = str(exc)
                            meta_gen = {"ok": False, "error": gen_err}
                except Exception as exc:
                    gen_err = str(exc)
                    meta_gen = {"ok": False, "error": gen_err}
            if not (isinstance(meta_gen, dict) and meta_gen.get("ok")) and not (path.is_file() and path.stat().st_size > 2000):
                err = (
                    (meta_gen or {}).get("error")
                    if isinstance(meta_gen, dict)
                    else (gen_err or "cast_gen_failed")
                )
                if path.is_file():
                    path.unlink(missing_ok=True)
                # OOM：硬停，禁止换 seed 再打满显存
                err_l = str(err).lower()
                if "oom" in err_l or "out of memory" in err_l or "serial_busy" in err_l:
                    raise RuntimeError(f"定妆 OOM 硬停（不重试）：{err}")
                # IP path failed → one Flux fallback without IP refs
                if use_album_ip and img_ip is not None and attempt == 0:
                    runlog.log(f"定妆 IP 失败，Flux 回落：{name}/{slot_id} · {err}", kind="warn")
                    img_ip = None
                    continue
                raise RuntimeError(f"定妆生成失败（未写黑图）：{err}")
            if (
                use_album_ip
                and path.is_file()
                and path.stat().st_size > 2000
                and isinstance(meta_gen, dict)
            ):
                meta_gen = dict(meta_gen)
                meta_gen["ok"] = True
                meta_gen["album_ip_chain"] = list(id_refs)
                meta_gen["ip_adapter_applied"] = bool(
                    meta_gen.get("ip_adapter_applied") or True
                )
                meta_gen["album_slot"] = slot_id
                try:
                    path.with_suffix(".meta.json").write_text(
                        __import__("json").dumps(meta_gen, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                except OSError:
                    pass
            # Reject multi-panel sheets / weak identity → Flux single-figure retry
            if (
                attempt == 0
                and slot_id in {"fullbody", "side"}
                and path.is_file()
                and path.stat().st_size > 2000
            ):
                sheet = looks_like_multi_panel_sheet(path)
                try:
                    fm = float((meta_gen or {}).get("face_match") or 0)
                except (TypeError, ValueError):
                    fm = 0.0
                weak = bool(use_album_ip and img_ip is not None and fm and fm < 0.62)
                if sheet or weak:
                    runlog.log(
                        f"定妆拒收{'多图拼板' if sheet else '弱锁脸'}，Flux 单人重试：{name}/{slot_id}"
                        + (f" face_match={fm:.3f}" if fm else ""),
                        kind="warn",
                    )
                    try:
                        path.unlink(missing_ok=True)
                        path.with_suffix(".meta.json").unlink(missing_ok=True)
                    except OSError:
                        pass
                    img_ip = None
                    use_album_ip = False
                    continue
            dup, other = face_file_is_duplicate(path, refs_dir) if slot_id == "face" else (False, "")
            if not dup:
                break
            # 撞图最多再试一次，OOM 路径上面已硬停
            if attempt >= 1:
                break
            runlog.log(f"定妆撞图重试：{name} ≈ {other}", kind="video")
            use_album_ip = False
        try:
            path.with_suffix(".txt").write_text(cast_prompt[:2000], encoding="utf-8")
        except OSError:
            pass
        self._set_cast_job(novel_id, job_key, status="running", pct=88, message="写入项目…")
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            locks = proj.get("locks") or {}
            chars = list(locks.get("characters") or [])
            for i, c in enumerate(chars):
                if (c.get("name") or "") == name:
                    merged = dict(c)
                    merged.update(
                        {
                            k: v
                            for k, v in ch.items()
                            if k
                            not in {
                                "ref_images",
                                "asset_pack",
                                "master_ref",
                                "wardrobe_assets",
                                "wardrobe_pack",
                            }
                        }
                    )
                    pack = dict(merged.get("asset_pack") or {})
                    if is_wardrobe_slot(slot_id):
                        assets = list(merged.get("wardrobe_assets") or ch.get("wardrobe_assets") or [])
                        while len(assets) <= ward_idx:
                            assets.append({})
                        assets[ward_idx] = {
                            **dict(assets[ward_idx]),
                            "ref": rel,
                            "slot": slot_id,
                            "index": ward_idx,
                        }
                        merged["wardrobe_assets"] = assets
                    else:
                        pack[slot_id] = rel
                    if face_ready or slot_id == "face":
                        pack.setdefault("face", face_rel if face_ready else rel)
                    if slot_id == "face":
                        pack["face"] = rel
                        merged["master_ref"] = rel
                        merged["ref_prompt"] = base_prompt
                    merged["asset_pack"] = pack
                    merged["face_id"] = face_id
                    merged["seed"] = seed_key
                    if suggestion and slot_id == "face":
                        merged["rework_note"] = suggestion if len(suggestion) < 40 else ""
                    # 角色卡版本：首次 V1，重绘正面递增
                    prev = str(merged.get("card_version") or "").strip().upper()
                    if force and slot_id == "face" and prev.startswith("V") and prev[1:].isdigit():
                        merged["card_version"] = f"V{int(prev[1:]) + 1}"
                    else:
                        merged["card_version"] = prev if prev.startswith("V") else "V1"
                    try:
                        from app.video.gates import apply_face_id_mechanism, asset_version

                        face_for_ver = vroot / str(pack.get("face") or rel)
                        merged["face_id_version"] = asset_version(face_for_ver if face_for_ver.is_file() else path) or "v0"
                        # 写实：母版 + FaceID/IP-Adapter 机制保持开启（分镜对镜用）
                        apply_face_id_mechanism(merged, style=style_id)
                    except Exception:
                        merged.setdefault("face_id_mechanism", "ip_adapter")
                        ip = dict(merged.get("ip_adapter") or {})
                        if not anime_mode:
                            ip.setdefault("enabled", True)
                            ip.setdefault("required", True)
                        merged["ip_adapter"] = ip
                    sync_asset_pack(merged, vroot)
                    chars[i] = merged
                    break
            locks["characters"] = chars
            proj["locks"] = harden_locks(locks)
            save_project(self._root(), proj)
            self._annotate_cast_refs(novel_id, proj)
        return {
            "skipped": False,
            "rel": rel,
            "name": name,
            "slot": slot_id,
            "generated": True,
            "note": suggestion,
            "prompt": cast_prompt[:500],
            "gender": ch.get("gender"),
            "hair": ch.get("hair"),
            "wardrobe": (ch.get("wardrobe_sets") or ch.get("wardrobe") or [None])[0],
            "height_cm": ch.get("height_cm"),
        }

    def ensure_cast_refs(
        self,
        novel_id: str,
        *,
        name: str | None = None,
        force: bool = False,
        missing_only: bool = True,
        wait: bool = False,
        note: str = "",
        slot: str | None = None,
        rescan: bool = False,
    ) -> dict:
        """Queue定妆 refs (default async). wait=True runs until the requested names finish."""
        if not wait:
            return self.enqueue_cast_refs(
                novel_id,
                name=name,
                force=force,
                missing_only=missing_only,
                note=note,
                slot=slot,
                rescan=rescan,
            )
        started = self.enqueue_cast_refs(
            novel_id,
            name=name,
            force=force,
            missing_only=missing_only,
            note=note,
            slot=slot,
            rescan=rescan,
        )
        watch = list(dict.fromkeys(
            list(started.get("queued") or []) + list(started.get("already_running") or [])
        ))
        if name:
            watch = [name]
        elif not watch:
            with self._lock(novel_id):
                proj = load_project(self._root(), novel_id)
                watch = [
                    c.get("name")
                    for c in (proj.get("locks") or {}).get("characters") or []
                    if c.get("name")
                ]
        deadline = time.time() + 900
        while time.time() < deadline:
            with self._cast_lock:
                raw = dict((self._cast_jobs.get(novel_id) or {}))
            unfinished = [
                n for n in watch if (raw.get(n) or {}).get("status") in {"queued", "running"}
            ]
            if not unfinished:
                break
            time.sleep(0.4)
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            self._annotate_cast_refs(novel_id, proj)
        with self._cast_lock:
            raw = dict((self._cast_jobs.get(novel_id) or {}))
        generated = [n for n in watch if (raw.get(n) or {}).get("status") == "done"]
        skipped = [n for n in watch if (raw.get(n) or {}).get("status") == "skipped"]
        return {
            "accepted": True,
            "async": False,
            "project": proj,
            "generated": generated,
            "skipped": skipped,
            "cast_ref_jobs": self.cast_ref_jobs_snapshot(novel_id),
            "progress": progress_snapshot(proj),
        }

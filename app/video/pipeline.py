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
    ensure_project,
    export_video_zip,
    load_project,
    progress_snapshot,
    save_project,
    video_dir,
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

from app.video.workflow import (
    WorkflowGateError,
    mark_completed,
    require_stage,
    status_payload as workflow_status_payload,
    sync_workflow,
)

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



def _has_episode_shells(proj: dict) -> bool:
    eps = proj.get("episodes") or []
    if not eps:
        return False
    return any((e.get("clips") or []) for e in eps)


def _setting_frozen(proj: dict) -> bool:
    wf = proj.get("workflow") or {}
    return bool(proj.get("setting_confirmed") or (wf.get("freezes") or {}).get("setting_pack"))


def confirmed_cast_names(proj: dict) -> set[str] | None:
    """定妆页允许出现的角色名：冻结时确认的角色清单 + 之后手动添加的角色。

    返回 None 表示该项目还没走「集解析→冻结」（旧流程），不做过滤。
    """
    purify = proj.get("purify") or {}
    outline = proj.get("episode_outline") or {}
    frozen = _setting_frozen(proj)
    via_parse = bool((purify.get("purify_steps") or {}).get("assets_from_outline"))
    if not (frozen or via_parse or outline.get("done")):
        return None
    names: set[str] = set()
    for c in purify.get("characters") or []:
        if isinstance(c, dict) and (c.get("name") or "").strip():
            names.add(c["name"].strip())
    locks = proj.get("locks") or {}
    for key in ("confirmed_cast",):
        for n in locks.get(key) or proj.get(key) or []:
            if isinstance(n, str) and n.strip():
                names.add(n.strip())
    for c in locks.get("characters") or []:
        if isinstance(c, dict) and (c.get("manual") or c.get("source") == "manual"):
            n = (c.get("name") or "").strip()
            if n:
                names.add(n)
    return names


def filter_costume_characters(proj: dict, chars: list) -> list:
    allowed = confirmed_cast_names(proj)
    out = []
    for c in chars or []:
        if not isinstance(c, dict):
            continue
        name = (c.get("name") or "").strip()
        manual = bool(c.get("manual") or c.get("source") == "manual")
        if allowed is None:
            # 旧流程项目：至少去掉占位「主角」
            if name == "主角" and not manual and str(c.get("source") or "") in {"fallback", "placeholder", ""} and not (
                c.get("appearance") or c.get("role")
            ):
                continue
            out.append(c)
            continue
        if name in allowed or manual:
            out.append(c)
    return out


def costume_view_project(proj: dict) -> dict:
    """返回给前端的项目副本：定妆角色列表只保留确认/手动添加的角色（不改磁盘文件）。"""
    import copy

    locks = proj.get("locks") or {}
    chars = list(locks.get("characters") or [])
    kept = filter_costume_characters(proj, chars)
    if len(kept) == len(chars):
        return proj
    view = dict(proj)
    view["locks"] = {**copy.deepcopy({k: v for k, v in locks.items() if k != "characters"}), "characters": kept}
    view["locks"]["costume_hidden"] = [
        (c.get("name") or "") for c in chars if isinstance(c, dict) and c not in kept
    ]
    return view


class VideoPipeline:
    def __init__(self, store: Store, llm_factory: Callable[[str], Any]) -> None:
        self.store = store
        self.llm_factory = llm_factory
        self._locks: dict[str, threading.Lock] = {}
        # Per-novel定妆 jobs: UI stays interactive; only the card shows progress.
        self._cast_lock = threading.Lock()
        self._cast_jobs: dict[str, dict[str, dict[str, Any]]] = {}  # novel_id -> name -> job
        self._cast_queues: dict[str, deque[dict[str, Any]]] = {}
        self._cast_workers: dict[str, threading.Thread] = {}

    def _lock(self, novel_id: str) -> threading.Lock:
        if novel_id not in self._locks:
            self._locks[novel_id] = threading.Lock()
        return self._locks[novel_id]

    def _crew(self) -> crew_mod.CrewLLM:
        return crew_mod.CrewLLM(self.llm_factory)

    def _require_local_model(self) -> None:
        """集解析前强拦截：设置里没有写作模型则直接报错，不走任何硬切兜底。"""
        model = ""
        try:
            llm = self.llm_factory("write")
            model = str(getattr(llm, "model", "") or "").strip()
        except Exception:
            model = ""
        if not model:
            try:
                cfg = self.store.load_settings() or {}
                model = str(cfg.get("model") or "").strip()
            except Exception:
                model = ""
        if not model:
            raise crew_mod.LocalModelUnavailable(crew_mod.NO_LOCAL_MODEL_MSG)

    def _root(self) -> Path:
        return self.store.root

    def status(self, novel_id: str) -> dict:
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
        sync_workflow(proj)
        return {
            "exists": True,
            "eligible": True,
            "project": costume_view_project(proj),
            "progress": progress_snapshot(proj),
            "cast_ref_jobs": self.cast_ref_jobs_snapshot(novel_id),
            "workflow": workflow_status_payload(proj),
        }

    def _ensure_screenplay(self, proj: dict, *, save: bool = False, novel_id: str | None = None) -> dict:
        """Backfill video screenplay from purify when missing (集→场→片)."""
        sp = proj.get("screenplay") or {}
        if sp.get("episodes"):
            return sp
        purify = proj.get("purify") or {}
        if not (purify.get("scenes") or purify.get("beats")):
            return sp
        sp = crew_mod.build_screenplay(
            purify,
            plan=proj.get("episode_plan"),
            ledger=proj.get("episode_ledger"),
        )
        proj["screenplay"] = sp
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
        rel = (
            (shot.get("bg_image") or "").strip()
            or ((cl or {}).get("assets") or {}).get("bg")
            or ((cl or {}).get("assets") or {}).get("bg_file")
            or ""
        )
        lib = dict(proj.get("bg_library") or {})
        # 用磁盘 BG 补全 library（会议室 → 公司会议室.png）
        if bgs_dir.is_dir():
            for p in sorted(bgs_dir.glob("*.png")):
                stem = p.stem
                k = crew_mod.normalize_bg_key(stem)
                lib.setdefault(k, str(p.relative_to(vroot)))
                lib.setdefault(stem, str(p.relative_to(vroot)))
            proj["bg_library"] = lib
        raw_loc = str(shot.get("bg_key") or shot.get("location") or "").strip()
        key = crew_mod.normalize_bg_key(raw_loc)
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
        if path.is_file():
            return rel, path
        # 也可能是绝对或仅文件名
        alt = Path(rel)
        if alt.is_file():
            try:
                return str(alt.relative_to(vroot)), alt
            except ValueError:
                return rel, alt
        if bgs_dir.is_dir():
            hit = bgs_dir / Path(rel).name
            if hit.is_file():
                return str(hit.relative_to(vroot)), hit
        return rel, None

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
            names = [
                c.get("name")
                for c in filter_costume_characters(proj, locks.get("characters") or [])
                if c.get("name")
            ]
            cast = names[:2]
            shot["cast"] = cast
        cast = [
            n
            for n in cast
            if not (
                n == "主角"
                and confirmed_cast_names(proj) is not None
                and "主角" not in (confirmed_cast_names(proj) or set())
            )
        ]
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
            from app.video.prompt_en import english_only, gender_en, visual_en

            img.generate(
                ref_path,
                title=name or safe,
                subtitle=(
                    ref_prompt_for_character(ch)
                    or english_only(
                        f"portrait face reference, {gender_en(gender)} "
                        f"{'woman' if gender_en(gender) == 'female' else 'man'}, "
                        f"hairstyle {visual_en(hair)}, front view"
                    )
                )[:400],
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
        binding = resolve_cast_refs(shot, locks)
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
                ep_n = max(1, min(crew_mod.MAX_EPISODES, target))
            else:
                ep_n = max(1, min(crew_mod.MAX_EPISODES, int(proj.get("episode_count") or sp_n or 1)))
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

    def _annotate_cast_refs(self, novel_id: str, proj: dict) -> None:
        """Mark which character/location lock refs exist on disk (for UI)."""
        vroot = video_dir(self._root(), novel_id)
        locks = proj.get("locks") or {}
        for ch in locks.get("characters") or []:
            ready = [r for r in (ch.get("ref_images") or []) if r and (vroot / r).is_file()]
            ch["ref_ready"] = bool(ready)
            ch["ref_images_ready"] = ready
        for loc in locks.get("locations") or []:
            ready = [r for r in (loc.get("ref_images") or []) if r and (vroot / r).is_file()]
            loc["ref_ready"] = bool(ready)
            loc["ref_images_ready"] = ready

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

    @staticmethod
    def _sync_episode_count_fields(proj: dict, ep_n: int, *, ep_sec: int | None = None, lock: bool = True) -> None:
        """Write episode count everywhere UI/heal read; optionally lock against auto-heal."""
        ep_n = max(1, min(crew_mod.MAX_EPISODES, int(ep_n)))
        if ep_sec is None:
            ep_sec = int(proj.get("episode_sec") or (proj.get("duration") or {}).get("episode_sec") or 60)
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
        clip_sec = int(plan.get("clip_sec") or 6)
        plan["clips_per_episode"] = max(3, min(20, round(ep_sec / max(4, min(8, clip_sec)))))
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
        ep_n = max(1, min(crew_mod.MAX_EPISODES, int(ep_n)))
        if strict is None:
            strict = bool(proj.get("episode_count_locked") or (proj.get("episode_plan") or {}).get("user_locked"))
        existing = {int(e.get("index") or 0): e for e in (proj.get("episodes") or [])}
        outline = proj.get("episode_outline") or (proj.get("purify") or {}).get("episode_outline") or {}
        outline_by = {
            int(e.get("index") or 0): e
            for e in (outline.get("episodes") or [])
            if isinstance(e, dict)
        }
        ledger_by = {
            int(e.get("index") or 0): e
            for e in (proj.get("episode_ledger") or [])
            if isinstance(e, dict)
        }
        episodes = []
        for i in range(1, ep_n + 1):
            prev = existing.get(i) or {}
            o = outline_by.get(i) or {}
            lg = ledger_by.get(i) or {}
            title = o.get("title") or lg.get("title") or prev.get("title") or f"第{i}集"
            episodes.append(
                {
                    **prev,
                    "index": i,
                    "title": title,
                    "summary": o.get("summary") or prev.get("summary") or lg.get("summary") or "",
                    "goal": o.get("core_conflict") or lg.get("goal") or prev.get("goal") or "",
                    "hook": o.get("hook") or lg.get("hook") or prev.get("hook") or "",
                    "target_sec": int(o.get("target_sec") or lg.get("target_sec") or prev.get("target_sec") or proj.get("episode_sec") or 60),
                    "chapters": list(o.get("chapters") or lg.get("chapters") or prev.get("chapters") or []),
                    "source_text": o.get("source_text") if o.get("source_text") is not None else prev.get("source_text") or "",
                    "source_char_count": int(o.get("source_char_count") or prev.get("source_char_count") or 0),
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
            locked_n = max(1, min(crew_mod.MAX_EPISODES, locked_n))
            if len(eps) != locked_n:
                VideoPipeline._rebuild_episode_shells(proj, locked_n, strict=True)
                return True
            return False
        # 未锁定且无壳列表：不强行改 target（等用户保存规划）
        if not eps:
            return False
        return False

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

                sb = folder / "storyboard.png"
                if sb.is_file():
                    rel = str(sb.relative_to(root))
                    if assets.get("storyboard") != rel:
                        assets["storyboard"] = rel
                        changed = True
                    if not paused and rank.get(st, 0) < rank["storyboarded"]:
                        cl["status"] = "storyboarded"
                        st = "storyboarded"
                        changed = True

                voice = folder / "voice.wav"
                if voice.is_file() and voice.stat().st_size > 44:
                    rel_v = str(voice.relative_to(root))
                    if assets.get("tts") != rel_v:
                        assets["tts"] = rel_v
                        changed = True
                    if not paused and rank.get(st, 0) < rank["tts_approved"]:
                        cl["status"] = "tts_approved"
                        st = "tts_approved"
                        changed = True

                mp4 = folder / "clip.mp4"
                if mp4.is_file() and mp4.stat().st_size > 1024:
                    rel = str(mp4.relative_to(root))
                    if assets.get("clip") != rel:
                        assets["clip"] = rel
                        changed = True
                    filmed += 1
                    if not paused and rank.get(st, 0) < rank["rendered"]:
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

            # 合集：仅当本集片全部有成片时才挂回（旧 episode.mp4 不致误勾「通过」）
            ep_mp4 = root / "episodes" / f"E{epi:02d}" / "episode.mp4"
            if (
                ep_mp4.is_file()
                and ep_mp4.stat().st_size > 1024
                and clips
                and filmed >= len(clips)
            ):
                rel_ep = str(ep_mp4.relative_to(root))
                if ep.get("assemble") != rel_ep:
                    ep["assemble"] = rel_ep
                    changed = True
                if ep.get("status") in {None, "", "ready", "planned", "queued", "generating"}:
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


    # ---- workflow stages: 分析小说 → 提纯 → 人物 → 场景 → 分析集 → 生成图片 ----

    def analyze_novel(self, novel_id: str, *, force: bool = False) -> dict:
        """Step 1: 分析小说 — extract cast / locations / logline before purify."""
        from app.video.novel_cast import prepare_character_lock
        from app.video.workflow import mark_completed, sync_workflow

        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            proj = self.create_or_open(novel_id)
            sync_workflow(proj)
            existing = proj.get("novel_analysis") or {}
            if existing.get("done") and not force:
                mark_completed(proj, "analyze_novel")
                save_project(self._root(), proj)
                return {
                    "ok": True,
                    "skipped": True,
                    "novel_analysis": existing,
                    "workflow": workflow_status_payload(proj),
                    "project": costume_view_project(proj),
                }
            runlog.bind(novel_id)
            self._set_run(
                novel_id,
                status="running",
                step="analyze_novel",
                message="分析小说：人物 / 场景 / 主线",
                progress=3,
            )
            meta = novel.get("meta") or {}
            memory = novel.get("memory") or {}
            chars_src = list(memory.get("characters") or [])
            if not chars_src:
                # fall back to architecture / short_story blobs
                for key in ("architecture", "short_story", "setting"):
                    blob = novel.get(key) or meta.get(key) or {}
                    if isinstance(blob, dict) and blob.get("characters"):
                        chars_src = list(blob.get("characters") or [])
                        break
            characters = []
            for raw in chars_src:
                if isinstance(raw, str):
                    ch = {"name": raw.strip()}
                elif isinstance(raw, dict):
                    ch = dict(raw)
                else:
                    continue
                if not (ch.get("name") or "").strip():
                    continue
                ch = prepare_character_lock(
                    ch,
                    novel,
                    style_label=(proj.get("render") or {}).get("style_label") or "真人",
                    aspect=proj.get("aspect") or "16:9",
                )
                characters.append(
                    {
                        "name": ch.get("name"),
                        "role": ch.get("role") or "",
                        "gender": ch.get("gender") or "",
                        "appearance": ch.get("appearance") or ch.get("look") or "",
                        "identity": ch.get("identity") or "",
                        "face_id": ch.get("face_id") or f"face_{ch.get('name')}",
                    }
                )
            # locations from memory or chapter heuristics
            locations = []
            for loc in memory.get("locations") or memory.get("places") or []:
                if isinstance(loc, str) and loc.strip():
                    locations.append({"name": loc.strip()})
                elif isinstance(loc, dict) and (loc.get("name") or "").strip():
                    locations.append({"name": str(loc.get("name")).strip(), "note": loc.get("note") or ""})
            # LLM enrich when possible
            summary = {
                "title": proj.get("title") or meta.get("title") or novel_id,
                "format": meta.get("format") or "",
                "logline": meta.get("logline") or meta.get("synopsis") or "",
                "theme": meta.get("theme") or "",
            }
            try:
                crew = self._crew()
                brief = {
                    "title": summary["title"],
                    "characters": characters[:16],
                    "locations": locations[:16],
                    "meta": {k: meta.get(k) for k in ("format", "genre", "tone", "logline", "synopsis") if meta.get(k)},
                }
                # chapters sample
                chapters = novel.get("chapters") or []
                sample = []
                for chp in chapters[:4]:
                    sample.append(
                        {
                            "n": chp.get("number") or chp.get("n"),
                            "title": chp.get("title") or "",
                            "text": str(chp.get("text") or "")[:800],
                        }
                    )
                prompt = (
                    "你是网文改编短剧的前期分析。根据小说信息提炼：主角/配角名单、关键场景、一句话主线、情绪基调。\n"
                    "硬性：先分析小说，不要写分镜，不要提纯场次表。\n"
                    f"输入：{json.dumps({'brief': brief, 'chapters': sample}, ensure_ascii=False)[:6000]}\n"
                    "输出 JSON："
                    '{"logline":"","tone":"","protagonist":"","characters":[{"name":"","role":"","appearance":""}],'
                    '"locations":[{"name":"","note":""}],"notes":""}'
                )
                data = crew.ask_json(prompt, temperature=0.3, agent="script_extractor") or {}
                if isinstance(data, dict):
                    if data.get("logline"):
                        summary["logline"] = str(data.get("logline"))
                    if data.get("tone"):
                        summary["tone"] = str(data.get("tone"))
                    if data.get("protagonist"):
                        summary["protagonist"] = str(data.get("protagonist"))
                    if isinstance(data.get("characters"), list) and data["characters"]:
                        merged = {c["name"]: c for c in characters if c.get("name")}
                        for c in data["characters"]:
                            if not isinstance(c, dict) or not c.get("name"):
                                continue
                            name = str(c["name"]).strip()
                            prev = merged.get(name) or {"name": name}
                            prev.update({k: c.get(k) for k in ("role", "appearance", "identity", "gender") if c.get(k)})
                            merged[name] = prev
                        characters = list(merged.values())
                    if isinstance(data.get("locations"), list) and data["locations"]:
                        by = {l["name"]: l for l in locations if l.get("name")}
                        for loc in data["locations"]:
                            if isinstance(loc, dict) and loc.get("name"):
                                by[str(loc["name"]).strip()] = {
                                    "name": str(loc["name"]).strip(),
                                    "note": loc.get("note") or "",
                                }
                            elif isinstance(loc, str) and loc.strip():
                                by[loc.strip()] = {"name": loc.strip()}
                        locations = list(by.values())
                    if data.get("notes"):
                        summary["notes"] = str(data.get("notes"))
            except Exception as exc:
                runlog.log(f"分析小说 LLM 弱化：{exc}", kind="video")
            if not characters:
                characters = [{"name": "主角", "role": "男主/女主", "face_id": "face_主角"}]
            analysis = {
                "done": True,
                "summary": summary,
                "characters": characters,
                "locations": locations,
                "updated_at": __import__("datetime").datetime.now(
                    __import__("datetime").timezone.utc
                ).isoformat(timespec="seconds"),
            }
            proj["novel_analysis"] = analysis
            # seed lock stubs (text only, no images)
            locks = dict(proj.get("locks") or {})
            if not locks.get("characters"):
                locks["characters"] = [
                    {
                        "name": c.get("name"),
                        "role": c.get("role") or "",
                        "gender": c.get("gender") or "",
                        "appearance": c.get("appearance") or "",
                        "face_id": c.get("face_id") or f"face_{c.get('name')}",
                        "ref_images": [],
                    }
                    for c in characters
                ]
            if locations and not locks.get("locations"):
                locks["locations"] = [
                    {"id": f"L{i+1}", "name": loc.get("name"), "note": loc.get("note") or "", "ref_images": []}
                    for i, loc in enumerate(locations)
                ]
            proj["locks"] = harden_locks(locks) if locks.get("characters") else locks
            mark_completed(proj, "analyze_novel")
            proj["status"] = proj.get("status") or "new"
            if proj.get("status") == "new":
                proj["status"] = "analyzed"
            save_project(self._root(), proj)
            runlog.log(
                f"分析小说完成：人物 {len(characters)} · 场景 {len(locations)} · {str(summary.get('logline') or '')[:60]}",
                kind="video",
            )
            self._set_run(
                novel_id,
                status="idle",
                step="analyze_novel_done",
                message=f"分析完成 · 人物{len(characters)} · 下一步提纯",
                progress=8,
            )
            return {
                "ok": True,
                "novel_analysis": analysis,
                "workflow": workflow_status_payload(proj),
                "project": costume_view_project(proj),
            }

    def _after_purify_confirmed(self, novel_id: str) -> dict:
        """After human confirms purify: build character lock stubs only (no images / no episodes pack)."""
        from app.video.novel_cast import prepare_character_lock
        from app.video.workflow import mark_completed

        novel = self.store.load_novel(novel_id)
        proj = load_project(self._root(), novel_id)
        render = proj.get("render") or {}
        purify = crew_mod.normalize_purify_scenes(proj.get("purify") or {})
        proj["purify"] = purify
        analysis = proj.get("novel_analysis") or {}
        # 提纯第二步产出的主要角色优先
        purify_chars = list(purify.get("characters") or [])
        runlog.log("提纯已确认 → 准备人物锁（不出图，不建集）", kind="video")
        try:
            locks = harden_locks(
                crew_mod.build_locks(self._crew(), novel, purify, render=render)
            )
        except Exception as exc:
            runlog.log(f"build_locks 弱化：{exc}", kind="video")
            locks = harden_locks(dict(proj.get("locks") or {}))
        # merge analysis characters
        by_name = {c.get("name"): c for c in (locks.get("characters") or []) if c.get("name")}
        for c in purify_chars:
            name = (c.get("name") or "").strip()
            if not name:
                continue
            cur = dict(by_name.get(name) or {"name": name, "ref_images": []})
            for k, v in c.items():
                if v and k not in {"ref_images"}:
                    cur[k] = v
            cur.setdefault("face_id", f"face_{name}")
            by_name[name] = cur
        for c in analysis.get("characters") or []:
            name = (c.get("name") or "").strip()
            if not name:
                continue
            if name not in by_name:
                by_name[name] = {
                    "name": name,
                    "role": c.get("role") or "",
                    "gender": c.get("gender") or "",
                    "appearance": c.get("appearance") or "",
                    "face_id": c.get("face_id") or f"face_{name}",
                    "ref_images": [],
                }
        style_label = render.get("style_label") or "真人"
        aspect = render.get("aspect") or proj.get("aspect") or "16:9"
        chars = []
        for ch in by_name.values():
            ch = prepare_character_lock(ch, novel, style_label=style_label, aspect=aspect)
            ch.setdefault("ref_images", [])
            chars.append(ch)
        locks["characters"] = chars
        confirmed = confirmed_cast_names({**proj, "locks": locks, "setting_confirmed": True})
        if confirmed is not None:
            locks["characters"] = [
                c for c in chars if (c.get("name") or "").strip() in confirmed
                or c.get("manual") or c.get("source") == "manual"
            ]
        # seed locations from purify + analysis (no images yet)
        loc_names = []
        for loc in purify.get("locations") or []:
            n = (loc.get("name") if isinstance(loc, dict) else str(loc or "")).strip()
            if n:
                loc_names.append(n)
        for sc in purify.get("scenes") or purify.get("beats") or []:
            n = (sc.get("location") or sc.get("bg_key") or "").strip()
            if n:
                loc_names.append(n)
        for loc in analysis.get("locations") or []:
            n = (loc.get("name") if isinstance(loc, dict) else str(loc or "")).strip()
            if n:
                loc_names.append(n)
        existing_locs = {
            (l.get("name") or ""): l for l in (locks.get("locations") or []) if l.get("name")
        }
        for name in dict.fromkeys(loc_names):
            if name not in existing_locs:
                existing_locs[name] = {
                    "id": f"L{len(existing_locs) + 1}",
                    "name": name,
                    "bg_key": crew_mod.normalize_bg_key(name),
                    "ref_images": [],
                    "ref_prompt": "empty establishing background plate, cinematic set, no people",
                }
        locks["locations"] = list(existing_locs.values())
        proj["locks"] = harden_locks(locks)
        mark_completed(proj, "purify")
        # purify done → current stage is cast_characters
        proj["status"] = "crew"
        proj["phase"] = "cast_characters"
        save_project(self._root(), proj)
        self._sync_novel_pointer(novel_id, proj)
        self._set_run(
            novel_id,
            status="idle",
            step="cast_characters",
            message="提纯完成 · 请生成主角与人物定妆图",
            progress=28,
        )
        runlog.log(
            f"人物锁就绪（未出图）：{len(chars)} 人 · 场景名 {len(locks.get('locations') or [])} · 下一步生成人物",
            kind="video",
        )
        return proj

    def generate_scene_refs(self, novel_id: str, *, force: bool = False) -> dict:
        """Step 4: 场景参考图 — location BG plates. Requires cast_characters done."""
        from app.video.render_spec import compose_image_prompt
        from app.video.novel_cast import scene_prompt_for_location
        from app.video.workflow import mark_completed, require_completed, require_stage

        require_stage(load_project(self._root(), novel_id), "scene_refs")
        # cast must be completed
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            require_completed(proj, "cast_characters")
            novel = self.store.load_novel(novel_id)
            render = proj.get("render") or {}
            purify = crew_mod.normalize_purify_scenes(proj.get("purify") or {})
            locks = harden_locks(dict(proj.get("locks") or {}))
            aspect = render.get("aspect") or proj.get("aspect") or "16:9"
            vroot = video_dir(self._root(), novel_id)
            bg_dir = vroot / "locks" / "bgs"
            bg_dir.mkdir(parents=True, exist_ok=True)
            img, _, _ = get_providers(proj.get("providers"))
            self._set_run(
                novel_id,
                status="running",
                step="scene_refs",
                message="生成场景参考图…",
                progress=35,
            )
            scene_locs = []
            for sc in purify.get("scenes") or purify.get("beats") or []:
                loc_name = (sc.get("location") or sc.get("bg_key") or "").strip()
                if loc_name:
                    scene_locs.append(loc_name)
            for loc in list(locks.get("locations") or []):
                if loc.get("name"):
                    scene_locs.append(str(loc.get("name")))
            for loc in (proj.get("novel_analysis") or {}).get("locations") or []:
                n = (loc.get("name") if isinstance(loc, dict) else str(loc or "")).strip()
                if n:
                    scene_locs.append(n)
            by_loc_name = {(l.get("name") or l.get("id") or ""): l for l in (locks.get("locations") or [])}
            bg_index = dict(proj.get("bg_library") or {})
            generated = []
            reused = []
            for loc_name in dict.fromkeys(scene_locs):
                key = crew_mod.normalize_bg_key(loc_name)
                path = bg_dir / f"{key}.png"
                rel = str(path.relative_to(vroot))
                if path.is_file() and not force:
                    bg_index[key] = rel
                    reused.append(loc_name)
                else:
                    existing = by_loc_name.get(loc_name) or {}
                    loc_prompt = scene_prompt_for_location(loc_name, existing)
                    img.generate(
                        path,
                        title=loc_name,
                        subtitle=compose_image_prompt(
                            loc_prompt,
                            style=render.get("style"),
                            aspect=aspect,
                            video_kind=render.get("video_kind"),
                        ),
                        seed=f"bg::{key}",
                        video_root=vroot,
                    )
                    bg_index[key] = rel
                    generated.append(loc_name)
                    runlog.log(f"🏞 场景BG：{loc_name} → {rel}", kind="video")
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
                            "ref_prompt": "empty establishing background plate, cinematic set, no people",
                        }
                    )
                    by_loc_name[loc_name] = locks["locations"][-1]
            for sc in purify.get("scenes") or []:
                key = crew_mod.normalize_bg_key(sc.get("bg_key") or sc.get("location"))
                if key in bg_index:
                    sc["bg_image"] = bg_index[key]
            proj["bg_library"] = bg_index
            proj["locks"] = harden_locks(locks)
            proj["purify"] = purify
            mark_completed(proj, "scene_refs")
            proj["phase"] = "episode_parse"
            save_project(self._root(), proj)
            self._set_run(
                novel_id,
                status="idle",
                step="scene_refs_done",
                message=f"场景参考图完成 · 新{len(generated)} · 复用{len(reused)} · 下一步集解析",
                progress=42,
            )
            return {
                "ok": True,
                "generated": generated,
                "reused": reused,
                "bg_library": bg_index,
                "workflow": workflow_status_payload(proj),
                "project": costume_view_project(proj),
            }

    def parse_episodes(self, novel_id: str, *, force: bool = False) -> dict:
        """集解析（提纯之后）：①大纲 ②主角色/主场景 ③原文切 N 份。不拆镜头。"""
        from app.video.workflow import require_stage

        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            proj = load_project(self._root(), novel_id)
            sync_workflow(proj)
            require_stage(proj, "episode_parse")
            existing = proj.get("episode_outline") or {}
            # 旧版无模型时按章节账本兜底生成的大纲（llm_used=False）不算完成，必须重新由大模型生成
            existing_from_llm = existing.get("llm_used") is not False
            if existing.get("done") and existing.get("episodes") and existing_from_llm and not force:
                ep_n = max(
                    1,
                    min(
                        crew_mod.MAX_EPISODES,
                        int(
                            existing.get("episode_count")
                            or proj.get("episode_count_target")
                            or len(existing.get("episodes") or [])
                            or 1
                        ),
                    ),
                )
                self._rebuild_episode_shells(proj, ep_n, strict=True)
                save_project(self._root(), proj)
                return {
                    "ok": True,
                    "skipped": True,
                    "episode_outline": existing,
                    "characters": (proj.get("purify") or {}).get("characters") or [],
                    "locations": (proj.get("purify") or {}).get("locations") or [],
                    "awaiting_setting_confirm": True,
                    "workflow": workflow_status_payload(proj),
                    "project": costume_view_project(proj),
                }

            runlog.bind(novel_id)
            plan = dict(proj.get("episode_plan") or {})
            if not plan.get("episode_count"):
                plan = crew_mod.compute_episode_plan(
                    novel,
                    episode_count=proj.get("episode_count_target"),
                    episode_sec=proj.get("episode_sec"),
                )
            ep_n = max(
                1,
                min(
                    crew_mod.MAX_EPISODES,
                    int(plan.get("episode_count") or proj.get("episode_count") or 1),
                ),
            )
            ep_sec = int(plan.get("episode_sec") or proj.get("episode_sec") or 60)
            note = str(proj.get("director_note") or "")
            self._set_run(
                novel_id,
                status="running",
                step="episode_parse",
                message=f"集解析①大纲 · {ep_n} 集×{ep_sec}s",
                progress=22,
            )
            runlog.log(
                f"集解析三步开始：{ep_n} 集×{ep_sec}s（大纲→主资产→原文切分）",
                kind="video",
            )

            self._require_local_model()
            try:
                parsed = crew_mod.run_episode_parse_steps(
                    self._crew(),
                    novel,
                    episode_target=ep_n,
                    episode_sec=ep_sec,
                    clip_sec=plan.get("clip_sec") or proj.get("clip_sec"),
                    note=note,
                )
            except crew_mod.LocalModelUnavailable as exc:
                # 不保存任何兜底大纲；恢复为空闲并抛出给接口
                runlog.log(f"集解析中断：{exc}", kind="video")
                self._set_run(
                    novel_id,
                    status="error",
                    step="episode_parse",
                    message=str(exc),
                    progress=20,
                )
                raise
            outline = parsed.get("episode_outline") or {}
            purify = dict(proj.get("purify") or {})
            manual_chars = [
                c for c in (purify.get("characters") or []) if isinstance(c, dict) and c.get("manual")
            ]
            parsed_chars = list(parsed.get("characters") or [])
            parsed_names = {(c.get("name") or "").strip() for c in parsed_chars if isinstance(c, dict)}
            parsed_chars.extend(
                c for c in manual_chars if (c.get("name") or "").strip() not in parsed_names
            )
            purify.update(
                {
                    "logline": parsed.get("logline") or purify.get("logline") or "",
                    "style_brief": parsed.get("style_brief") or purify.get("style_brief") or "",
                    "characters": parsed_chars,
                    "locations": parsed.get("locations") or [],
                    "scenes": parsed.get("scenes") or [],
                    "episode_outline": outline,
                    "episode_ledger": parsed.get("episode_ledger") or [],
                    "payoff": parsed.get("payoff") or "",
                    "purify_steps": {
                        **(purify.get("purify_steps") or {}),
                        **(parsed.get("purify_steps") or {}),
                        "plan_saved": True,
                    },
                }
            )
            proj["purify"] = purify
            proj["episode_outline"] = outline
            proj["episode_ledger"] = parsed.get("episode_ledger") or []
            if parsed.get("episode_plan"):
                proj["episode_plan"] = {
                    **(proj.get("episode_plan") or {}),
                    **parsed["episode_plan"],
                    "user_locked": True,
                }
            self._sync_episode_count_fields(proj, ep_n, ep_sec=ep_sec, lock=True)
            self._rebuild_episode_shells(proj, ep_n, strict=True)
            proj["screenplay"] = {
                "logline": purify.get("logline") or "",
                "episode_count": ep_n,
                "episode_sec": ep_sec,
                "clip_count": 0,
                "episodes": [
                    {
                        "index": e.get("index"),
                        "title": e.get("title"),
                        "summary": e.get("summary"),
                        "hook": e.get("hook"),
                        "core_conflict": e.get("core_conflict"),
                        "target_sec": e.get("target_sec") or ep_sec,
                        "chapters": list(e.get("chapters") or []),
                        "clips": [],
                    }
                    for e in (outline.get("episodes") or [])
                    if isinstance(e, dict)
                ],
            }
            proj["status"] = "awaiting_setting_confirm"
            proj["phase"] = "episode_parse_review"
            save_project(self._root(), proj)
            runlog.log(
                f"集解析完成：大纲 {ep_n} 集 · 主角 {len(purify.get('characters') or [])} · "
                f"主场景 {len(purify.get('locations') or [])} · 待确认冻结",
                kind="video",
            )
            self._set_run(
                novel_id,
                status="idle",
                step="awaiting_setting_confirm",
                message="请确认角色/场景清单后冻结设定，进入定妆",
                progress=28,
            )
            return {
                "ok": True,
                "episode_outline": outline,
                "characters": purify.get("characters") or [],
                "locations": purify.get("locations") or [],
                "awaiting_setting_confirm": True,
                "workflow": workflow_status_payload(proj),
                "project": costume_view_project(proj),
            }

    def analyze_episodes(self, novel_id: str, *, force: bool = False) -> dict:
        """切片对镜：按集逐个调用 shot_director（单镜 4–8 秒），禁止一次吞全集。"""
        from app.video.prompt_expand import expand_shot_inplace, prompt_too_short
        from app.video.look_bind import stamp_look_on_shot
        from app.video.workflow import mark_completed, require_completed, require_stage, require_freeze

        with self._lock(novel_id):
            proj0 = load_project(self._root(), novel_id)
            require_stage(proj0, "analyze_episodes")
            require_completed(proj0, "episode_parse")
            require_completed(proj0, "scene_refs")
            require_freeze(proj0, "visual_constitution", trying="analyze_episodes")
            outline0 = proj0.get("episode_outline") or (proj0.get("purify") or {}).get("episode_outline") or {}
            if not (outline0.get("episodes") or outline0.get("done")):
                raise RuntimeError("缺少提纯大纲。请先完成提纯（生成分集大纲）。")
            if _has_episode_shells(proj0) and not force:
                mark_completed(proj0, "analyze_episodes")
                save_project(self._root(), proj0)
                return {
                    "ok": True,
                    "skipped": True,
                    "workflow": workflow_status_payload(proj0),
                    "project": costume_view_project(proj0),
                }

        novel = self.store.load_novel(novel_id)
        proj = load_project(self._root(), novel_id)
        render = proj.get("render") or {}
        purify = dict(proj.get("purify") or {})
        outline = proj.get("episode_outline") or purify.get("episode_outline") or {}
        outline_eps = [e for e in (outline.get("episodes") or []) if isinstance(e, dict)]
        # 把集壳上的 source_text 补回大纲（若大纲缺）
        shell_by = {int(e.get("index") or 0): e for e in (proj.get("episodes") or [])}
        for e in outline_eps:
            ei = int(e.get("index") or 0)
            if not e.get("source_text") and shell_by.get(ei, {}).get("source_text"):
                e["source_text"] = shell_by[ei]["source_text"]
        ep_n = max(1, min(crew_mod.MAX_EPISODES, int(proj.get("episode_count") or len(outline_eps) or 1)))
        if not outline_eps:
            outline_eps = [
                {
                    "index": i,
                    "title": (shell_by.get(i) or {}).get("title") or f"第{i}集",
                    "target_sec": proj.get("episode_sec") or 60,
                    "source_text": (shell_by.get(i) or {}).get("source_text") or "",
                }
                for i in range(1, ep_n + 1)
            ]

        self._set_run(
            novel_id,
            status="running",
            step="analyze_episodes",
            message=f"切片对镜：按集拆镜 1/{ep_n}…",
            progress=48,
        )
        runlog.log("💡 创意 Agent：卖点/钩子/片种包装", kind="video")
        creative = crew_mod.plan_creative(self._crew(), novel, purify, render=render)
        purify["creative"] = creative
        proj["purify"] = purify

        locks_for_manifest = proj.get("locks") or {}
        asset_manifest = {
            "characters": [
                {
                    "name": c.get("name"),
                    "face_id": c.get("face_id") or f"face_{c.get('name')}",
                    "voice_id": c.get("voice_id") or c.get("tts_voice") or "",
                    "clothing_ids": list(c.get("clothing_ids") or []),
                }
                for c in locks_for_manifest.get("characters") or []
                if c.get("name")
            ],
            "scenes": [
                {
                    "name": l.get("name"),
                    "scene_id": l.get("scene_id") or l.get("id") or "",
                }
                for l in locks_for_manifest.get("locations") or []
                if l.get("name")
            ],
        }

        all_shots: list[dict] = []
        descriptions: list[dict] = []
        performance: list[dict] = []
        crew = self._crew()
        crew.agent_name = "shot_director"
        for e in outline_eps:
            ei = int(e.get("index") or 0)
            if ei < 1 or ei > ep_n:
                continue
            self._set_run(
                novel_id,
                status="running",
                step="analyze_episodes",
                message=f"切片对镜：第 {ei}/{ep_n} 集",
                progress=48 + int(40 * ei / max(1, ep_n)),
            )
            runlog.log(f"🎬 shot_director：第 {ei} 集微观切片对镜（单镜 4–8 秒）", kind="video")
            part = crew_mod.write_crew_pack(
                crew,
                novel,
                purify,
                render=render,
                episode_outline=outline,
                asset_manifest=asset_manifest,
                episode=e,
            )
            for sh in part.get("shots") or []:
                sh["episode"] = ei
                all_shots.append(sh)
            descriptions.extend(part.get("descriptions") or [])
            performance.extend(part.get("performance") or [])

        pack = {
            "agent": "shot_director",
            "creative": creative,
            "descriptions": descriptions,
            "performance": performance,
            "shots": all_shots,
            "per_episode": True,
        }
        pack["shots"] = crew_mod.plan_camera_moves(self._crew(), purify, list(pack.get("shots") or []))
        for sh in pack.get("shots") or []:
            if prompt_too_short(sh.get("prompt") or sh.get("visual")):
                expand_shot_inplace(sh, force=True)
        aesthetic = crew_mod.plan_aesthetic(
            self._crew(), novel, purify, list(pack.get("shots") or []), render=render
        )
        pack["aesthetic"] = aesthetic
        purify["aesthetic"] = aesthetic
        from app.video.engine_schedule import AGENT_SLICE_FAIL, enforce_shot_list

        stamped: list[dict] = []
        for sh in pack.get("shots") or []:
            stamp_look_on_shot(sh, proj={"purify": purify, "crew_pack": pack}, force=True)
            bg_rel, _ = self._resolve_shot_bg(proj, sh, {})
            if bg_rel:
                sh["bg_image"] = bg_rel
            stamped.append(sh)
        # Strong validation: MISSING fake IDs, split >8s (no clamp), Python engine override
        try:
            pack["shots"] = enforce_shot_list(
                stamped,
                locks=proj.get("locks") or {},
                bg_library=proj.get("bg_library") or {},
            )
        except RuntimeError as exc:
            if str(exc) == AGENT_SLICE_FAIL:
                raise
            raise
        proj["purify"] = purify
        proj["crew_pack"] = pack
        locks = harden_locks(dict(proj.get("locks") or {}))
        proj["locks"] = locks
        shots = list(pack.get("shots") or [])
        if not shots:
            raise RuntimeError(AGENT_SLICE_FAIL)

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
        for i, sh in enumerate(orphan):
            buckets[(i % ep_n) + 1].append(sh)

        ledger = {int(e.get("index") or 0): e for e in (proj.get("episode_ledger") or [])}
        outline_by = {int(e.get("index") or 0): e for e in outline_eps}
        prev_by_ep = {int(e.get("index") or 0): e for e in (proj.get("episodes") or [])}
        episodes = []
        for ei in range(1, ep_n + 1):
            chunk = buckets.get(ei) or []
            clips = []
            prev_clips = {
                c.get("id"): c for c in (prev_by_ep.get(ei) or {}).get("clips") or [] if c.get("id")
            }
            for sh in chunk:
                cid = sh.get("shot_id") or f"E{ei:02d}_{len(clips)+1:02d}"
                prev = prev_clips.get(cid) or {}
                assets = dict(prev.get("assets") or {})
                if sh.get("bg_image"):
                    assets.setdefault("bg", sh.get("bg_image"))
                clips.append(
                    {
                        "id": cid,
                        "scene_id": sh.get("scene_id") or sh.get("beat_id"),
                        "beat_id": sh.get("beat_id") or sh.get("scene_id"),
                        "shot": sh,
                        "status": prev.get("status") if prev.get("assets", {}).get("storyboard") else "ready",
                        "locked": bool(prev.get("locked")),
                        "face_fail_count": int(prev.get("face_fail_count") or 0),
                        "review_fail_count": int(prev.get("review_fail_count") or 0),
                        "assets": assets,
                        "reviews": prev.get("reviews") or {},
                        "rework_feedback": prev.get("rework_feedback") or "",
                    }
                )
            meta = ledger.get(ei) or {}
            o = outline_by.get(ei) or {}
            prev_ep = prev_by_ep.get(ei) or {}
            episodes.append(
                {
                    "index": ei,
                    "title": o.get("title") or meta.get("title") or prev_ep.get("title") or f"第{ei}集",
                    "summary": o.get("summary") or prev_ep.get("summary") or "",
                    "goal": o.get("core_conflict") or meta.get("goal") or prev_ep.get("goal") or "",
                    "hook": o.get("hook") or meta.get("hook") or prev_ep.get("hook") or "",
                    "target_sec": o.get("target_sec") or meta.get("target_sec") or proj.get("episode_sec") or 60,
                    "chapters": list(o.get("chapters") or meta.get("chapters") or prev_ep.get("chapters") or []),
                    "source_text": o.get("source_text") or prev_ep.get("source_text") or "",
                    "source_char_count": int(o.get("source_char_count") or prev_ep.get("source_char_count") or 0),
                    "clips": clips,
                    "assemble": prev_ep.get("assemble") or "",
                    "status": "ready" if clips else (prev_ep.get("status") or "planned"),
                }
            )
        proj["episodes"] = episodes
        # 同步 screenplay clips
        sp = dict(proj.get("screenplay") or {})
        sp["episode_count"] = ep_n
        sp["episodes"] = [
            {
                "index": e["index"],
                "title": e.get("title"),
                "summary": e.get("summary"),
                "clips": [
                    {
                        "id": c.get("id"),
                        "dialogue": (c.get("shot") or {}).get("dialogue") or "",
                        "visual": (c.get("shot") or {}).get("visual") or "",
                        "target_sec": (c.get("shot") or {}).get("target_sec"),
                    }
                    for c in (e.get("clips") or [])
                ],
            }
            for e in episodes
        ]
        sp["clip_count"] = sum(len(e.get("clips") or []) for e in episodes)
        proj["screenplay"] = sp
        mark_completed(proj, "analyze_episodes")
        proj["phase"] = "generate_images"
        save_project(self._root(), proj)
        runlog.log(
            f"切片对镜完成：{ep_n} 集逐集拆镜 · 共 {sp['clip_count']} 片",
            kind="video",
        )
        self._set_run(
            novel_id,
            status="idle",
            step="analyze_episodes_done",
            message=f"切片对镜完成 · {ep_n} 集 · {sp['clip_count']} 片",
            progress=55,
        )
        return {
            "ok": True,
            "workflow": workflow_status_payload(proj),
            "project": costume_view_project(proj),
            "episode_count": ep_n,
            "clip_count": sp["clip_count"],
        }

    def run_director(
        self,
        novel_id: str,
        *,
        episode_count: int | None = None,
        episode_sec: int | None = None,
        clip_sec: int | None = None,
        note: str = "",
    ) -> dict:
        """提纯：保存用户集数/单集时长规划。不生成分集大纲（下一步集解析）。"""
        from app.video.workflow import mark_completed

        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            proj = self.create_or_open(novel_id)
            sync_workflow(proj)
            require_stage(proj, "purify")
            runlog.bind(novel_id)
            director_note = (note or "").strip()
            user_ep = episode_count if episode_count is not None else proj.get("episode_count_target")
            plan = crew_mod.compute_episode_plan(
                novel,
                episode_count=user_ep,
                episode_sec=episode_sec or proj.get("episode_sec"),
                clip_sec=clip_sec,
            )
            tip = f" · 意见：{director_note[:80]}" if director_note else ""
            runlog.log(
                f"提纯：保存规划 · {plan['episode_count']} 集 × {plan['episode_sec']}s（大纲留给集解析）{tip}",
                kind="video",
            )
            self._set_run(
                novel_id,
                status="running",
                step="director",
                message=f"提纯·保存规划 {plan['episode_count']}集×{plan['episode_sec']}s",
                progress=8,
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
                proj["director_note"] = director_note
            proj["purify"] = purify
            proj["episode_plan"] = {**(proj.get("episode_plan") or {}), **plan, "user_locked": True}
            proj["episode_ledger"] = purify.get("episode_ledger") or []
            if not ((proj.get("workflow") or {}).get("freezes") or {}).get("setting_pack"):
                proj["episode_outline"] = {}
                wf = proj.get("workflow") or {}
                completed = dict(wf.get("completed") or {})
                completed["episode_parse"] = False
                wf["completed"] = completed
                proj["workflow"] = wf
            ep_n = max(1, min(crew_mod.MAX_EPISODES, int(plan["episode_count"])))
            ep_sec = int(plan["episode_sec"])
            total_sec = ep_n * ep_sec
            proj["duration"] = {
                "status": "planned",
                "total_sec": total_sec,
                "episode_sec": ep_sec,
                "clip_sec": plan["clip_sec"],
                "clips_per_episode": plan["clips_per_episode"],
                "suggest": {
                    **(purify.get("duration") or {}),
                    "total_sec_suggest": total_sec,
                    "episode_count": ep_n,
                },
                "confirmed": False,
            }
            self._sync_episode_count_fields(proj, ep_n, ep_sec=ep_sec, lock=True)
            self._rebuild_episode_shells(proj, ep_n, strict=True)
            mark_completed(proj, "purify")
            proj["status"] = "crew"
            proj["phase"] = "episode_parse"
            proj.setdefault("reviews", {})
            proj["reviews"]["script"] = {
                "pass": True,
                "notes": "规划已保存，请进入集解析生成大纲与主资产",
                "by": "plan_gate",
            }
            save_project(self._root(), proj)
            runlog.log(f"提纯规划已保存：{ep_n} 集×{ep_sec}s · 下一步集解析", kind="video")
            self._sync_novel_pointer(novel_id, proj)
            self._set_run(
                novel_id,
                status="idle",
                step="purify_done",
                message="规划已保存 · 下一步：集解析",
                progress=18,
            )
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
        notes: str = "",
    ) -> dict:
        """确认角色/场景清单并冻结设定，进入人物定妆。需已完成集解析大纲。"""
        from app.video.render_spec import apply_confirm_to_project
        from app.video.workflow import mark_completed

        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            outline = proj.get("episode_outline") or {}
            purify = proj.get("purify") or {}
            if not accepted:
                proj["status"] = "awaiting_setting_confirm"
                proj.setdefault("reviews", {}).setdefault("script", {})
                proj["reviews"]["script"]["pass"] = False
                proj["reviews"]["script"]["notes"] = notes or "人驳回，请重新集解析"
                save_project(self._root(), proj)
                return proj
            if not (outline.get("done") and outline.get("episodes")):
                raise RuntimeError("请先完成集解析（生成分集大纲与角色/场景清单）")
            if not (purify.get("characters") or purify.get("locations") or purify.get("scenes")):
                raise RuntimeError("集解析尚未产出角色/场景清单")

            ep_n = max(
                1,
                min(
                    crew_mod.MAX_EPISODES,
                    int(
                        episode_count
                        if episode_count is not None
                        else (
                            proj.get("episode_count_target")
                            or outline.get("episode_count")
                            or proj.get("episode_count")
                            or 1
                        )
                    ),
                ),
            )
            ep_sec = int(
                proj.get("episode_sec")
                or (proj.get("duration") or {}).get("episode_sec")
                or outline.get("episode_sec")
                or 60
            )
            if total_sec and ep_n > 0:
                derived = max(30, min(600, int(round(int(total_sec) / ep_n))))
                if abs(derived - ep_sec) > 5:
                    ep_sec = derived
            computed_total = ep_n * ep_sec
            self._sync_episode_count_fields(proj, ep_n, ep_sec=ep_sec, lock=True)
            self._rebuild_episode_shells(proj, ep_n, strict=True)
            proj.setdefault("duration", {})
            proj["duration"]["confirmed"] = True
            proj["duration"]["status"] = "confirmed"
            proj["duration"]["total_sec"] = computed_total
            proj.setdefault("reviews", {}).setdefault("script", {})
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
            )
            self._sync_episode_count_fields(proj, ep_n, ep_sec=ep_sec, lock=True)
            mark_completed(proj, "episode_parse")
            proj["setting_confirmed"] = True  # 用户点击「冻结设定，进入定妆」
            proj["confirmed_cast"] = [
                (c.get("name") or "").strip()
                for c in (proj.get("purify") or {}).get("characters") or []
                if isinstance(c, dict) and (c.get("name") or "").strip()
            ]
            proj["status"] = "crew"
            proj["phase"] = "cast_characters"
            save_project(self._root(), proj)
            runlog.log(
                f"设定冻结 · 大纲 {ep_n} 集 · 角色 {len(purify.get('characters') or [])} · "
                f"场景 {len(purify.get('locations') or [])} · 进入定妆",
                kind="video",
            )
            self._set_run(
                novel_id,
                status="running",
                step="cast_characters",
                message="设定已冻结 · 准备人物锁（不出图）",
                progress=30,
            )
            return self._after_purify_confirmed(novel_id)

    def _run_crew_and_queue(self, novel_id: str) -> dict:
        from app.video.novel_cast import ref_prompt_for_character
        from app.video.render_spec import compose_image_prompt
        from app.video.novel_cast import scene_prompt_for_location

        novel = self.store.load_novel(novel_id)
        proj = load_project(self._root(), novel_id)
        render = proj.get("render") or {}
        purify = crew_mod.normalize_purify_scenes(proj.get("purify") or {})
        proj["purify"] = purify
        n_scenes = len(purify.get("scenes") or purify.get("beats") or [])
        runlog.log("💡 创意 Agent：卖点/钩子/片种包装", kind="video")
        creative = crew_mod.plan_creative(self._crew(), novel, purify, render=render)
        purify["creative"] = creative
        proj["purify"] = purify
        if creative.get("hook"):
            runlog.log(f"钩子：{str(creative.get('hook'))[:80]}", kind="video")
        runlog.log(f"📝 描述/表演/摄影：按 {n_scenes} 个场景拆镜（含人设）", kind="video")
        pack = crew_mod.write_crew_pack(self._crew(), novel, purify, render=render)
        pack["creative"] = creative
        # Prefer editable screenplay (集→场→片) as shot source when present
        screenplay = proj.get("screenplay") or {}
        if not (screenplay.get("episodes") or []):
            screenplay = crew_mod.build_screenplay(
                purify,
                plan=proj.get("episode_plan"),
                ledger=proj.get("episode_ledger"),
            )
            proj["screenplay"] = screenplay
        sp_shots = crew_mod.shots_from_screenplay(screenplay) if screenplay.get("episodes") else []
        if sp_shots:
            pack["shots"] = sp_shots
            runlog.log(f"📜 剧本落镜：{len(sp_shots)} 片（来自 screenplay）", kind="video")
        runlog.log("🎥 运镜 Agent：为每镜写入 Ken Burns / SVD 参数", kind="video")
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
        runlog.log("🖼 审美 Agent：调色构图 + 审片提示词", kind="video")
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
        runlog.log("🎨 定妆：从小说人设定妆 + IP-Adapter 锁脸", kind="video")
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
        style_label = render.get("style_label") or (locks.get("style") or {}).get("medium") or "真人"
        aspect = render.get("aspect") or proj.get("aspect") or "16:9"
        # character face ref cards (stable seed = face_id)
        img, _, _ = get_providers(proj.get("providers"))
        vroot = video_dir(self._root(), novel_id)
        refs_dir = vroot / "locks" / "refs"
        from app.video.novel_cast import (
            face_file_is_duplicate,
            face_seed_key,
            prepare_character_lock,
        )

        novel_for_cast = novel
        for ch in locks.get("characters") or []:
            ch.update(
                prepare_character_lock(ch, novel_for_cast, style_label=style_label, aspect=aspect)
            )
            name = ch.get("name") or "char"
            face_id = ch.get("face_id") or f"face_{name}"
            seed_key = ch.get("seed") or face_seed_key(ch)
            safe = "".join(c for c in name if c.isalnum() or c in "_-") or "char"
            path = refs_dir / f"{safe}_face.png"
            ref_prompt = ch.get("ref_prompt") or ref_prompt_for_character(
                ch, style_label=style_label, aspect=aspect
            )
            for attempt in range(3):
                seed_try = seed_key if attempt == 0 else face_seed_key(ch, nonce=f"r{attempt}")
                img.generate(
                    path,
                    title=name,
                    subtitle=compose_image_prompt(
                        ref_prompt,
                        style=render.get("style"),
                        aspect=aspect,
                        video_kind=render.get("video_kind"),
                    ),
                    seed=seed_try,
                    face_refs=[{"face_id": face_id, "name": name, "ref_images": []}],
                    ip_adapter={"enabled": False},
                    video_root=vroot,
                )
                dup, other = face_file_is_duplicate(path, refs_dir)
                if not dup:
                    break
                runlog.log(f"定妆撞图重试：{name} ≈ {other}", kind="video")
            ch["ref_images"] = [str(path.relative_to(vroot))]
            ch["face_id"] = face_id
            ch["seed"] = seed_key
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
        for loc_name in dict.fromkeys(scene_locs):
            key = crew_mod.normalize_bg_key(loc_name)
            if key in bg_index:
                continue
            path = bg_dir / f"{key}.png"
            rel = str(path.relative_to(vroot))
            if not path.is_file():
                existing = by_loc_name.get(loc_name) or {}
                loc_prompt = scene_prompt_for_location(loc_name, existing)
                img.generate(
                    path,
                    title=loc_name,
                    subtitle=compose_image_prompt(
                        loc_prompt,
                        style=render.get("style"),
                        aspect=aspect,
                        video_kind=render.get("video_kind"),
                    ),
                    seed=f"bg::{key}",
                    video_root=vroot,
                )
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
                        "ref_prompt": "empty establishing background plate, cinematic set, no people",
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
        img.generate(
            cover_path,
            title=proj.get("title") or novel_id,
            subtitle=compose_image_prompt(
                cover_base,
                style=render.get("style"),
                aspect=aspect,
                video_kind=render.get("video_kind"),
            ),
            seed=(primary or {}).get("face_id") or locks.get("style", {}).get("seed") or "cover",
            face_refs=cover_refs,
            ip_adapter=(primary or {}).get("ip_adapter"),
            video_root=vroot,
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
        # sprinkle orphans across episodes contiguously
        for i, sh in enumerate(orphan):
            buckets[(i % ep_n) + 1].append(sh)
        # if some episode empty, rebalance from fullest
        empty = [i for i, v in buckets.items() if not v]
        if empty and shots:
            flat = [sh for i in range(1, ep_n + 1) for sh in buckets[i]]
            buckets = {i: [] for i in range(1, ep_n + 1)}
            for i, sh in enumerate(flat):
                buckets[(i % ep_n) + 1].append(sh)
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
        novel = self.store.load_novel(novel_id)
        run = dict(novel.get("run") or {})
        run.update(fields)
        run["task"] = "video_pipeline"
        novel["run"] = run
        self.store.save_novel(novel)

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
            sync_workflow(proj)
            # 必须先：模块一→二→三冻结后，才能模块四生成
            require_stage(proj, "generate_images")
            from app.video.workflow import require_completed, require_freeze

            require_completed(proj, "analyze_episodes")
            require_freeze(proj, "shot_table", trying="generate_images")
            require_freeze(proj, "visual_constitution", trying="generate_images")
            self._stabilize_cast_locks(proj, novel)
            episode = None
            for e in proj.get("episodes") or []:
                if int(e.get("index") or 0) == int(ep):
                    episode = e
                    break
            # Allow generate when episode shells already exist (even if confirm/crew was interrupted)
            if not episode:
                if proj.get("status") in {"purifying", "awaiting_script_review", "analyzed", "crew"}:
                    raise RuntimeError("请先按顺序完成：分析小说→提纯→生成人物→场景参考图→分析集")
                raise RuntimeError(f"找不到第 {ep} 集")
            # Bind BG onto each clip before enqueue
            for cl in episode.get("clips") or []:
                shot = dict(cl.get("shot") or {})
                bg_rel, _ = self._resolve_shot_bg(proj, shot, cl)
                if bg_rel:
                    shot["bg_image"] = bg_rel
                    cl["shot"] = shot
                    cl.setdefault("assets", {})["bg"] = bg_rel
            clips = list(episode.get("clips") or [])
            if not clips:
                raise RuntimeError(f"第 {ep} 集尚无切片")
            if proj.get("status") == "crew" and not (proj.get("locks") or {}).get("characters"):
                raise RuntimeError("剧组定妆尚未完成，请稍候或重新「通过剧本」")
            missing_cast = [
                c.get("name")
                for c in (proj.get("locks") or {}).get("characters") or []
                if c.get("name") and not (c.get("ref_images") or [])
            ]
            save_project(self._root(), proj)
        if missing_cast:
            runlog.log(f"第{ep}集生成前补定妆：{missing_cast[:8]}", kind="video")
            try:
                self.ensure_cast_refs(novel_id, missing_only=True, wait=True)
            except Exception as exc:
                runlog.log(f"补定妆未完成（继续生成）：{exc}", kind="video")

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
                # only assemble/review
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
        """Process up to max_steps queue items (default 1 = 一步步)."""
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            if self._heal_ready_status(proj) and proj.get("status") == "ready" and (proj.get("queue") or []):
                proj["status"] = "queued"
            if proj.get("status") not in {"queued", "running_queue", "done", "error", "ready", "crew"}:
                raise RuntimeError(f"当前状态 {proj.get('status')} 不能跑队列（需先确认提纯）")
            if proj.get("status") in {"ready", "crew"} and not (proj.get("queue") or []):
                raise RuntimeError("队列为空：请先在集详情点「一键生成本集」")
            if proj.get("status") == "crew" and (proj.get("queue") or []):
                proj["status"] = "queued"
            if proj.get("status") == "done" and int(proj.get("queue_cursor") or 0) >= len(proj.get("queue") or []):
                return proj
            if proj.get("status") == "error":
                # resume from failed step
                proj["status"] = "running_queue"
            proj["status"] = "running_queue"
            img, tts, vid = get_providers(proj.get("providers"))
            steps = max(1, int(max_steps))
            for _ in range(steps):
                cursor = int(proj.get("queue_cursor") or 0)
                queue = proj.get("queue") or []
                if cursor >= len(queue):
                    proj["status"] = "done"
                    proj["phase"] = "done"
                    break
                item = queue[cursor]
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
                try:
                    self._run_step(proj, item, img, tts, vid)
                    proj["queue_cursor"] = cursor + 1
                    proj["error"] = ""
                    # face reject: skip remaining steps of this clip in the forward queue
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
                            # cursor already advanced; rework steps appended at end
                            pass
                except Exception as exc:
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
                if self._heal_clip_assets_from_disk(proj, novel_id):
                    pass
                save_project(self._root(), proj)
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
            # 审美调色 + 运镜/景别 → 真正写入 prompt / camera / negative
            stamp_look_on_shot(shot, proj=proj, force=True)
            cl["shot"] = shot
            save_project(self._root(), proj)
            prompt = shot.get("prompt") or shot.get("visual") or shot.get("framing") or clip_id
            if feedback:
                prompt = f"{prompt}。修订要求：{feedback}"
            note = (cl.get("manual_rework_note") or shot.get("screenplay_note") or "").strip()
            if note and note not in str(prompt):
                prompt = f"{prompt}。人工意见：{note}"
            # 强制：定妆角色图 + 场景背景（缺则补齐/报错）
            binding = self._force_cast_refs_on_disk(proj, shot, img=img, novel_id=novel_id)
            locks = proj.get("locks") or {}
            cl["face_binding"] = binding
            cl["shot"] = shot
            if binding.get("missing") or not (binding.get("bound") or []):
                cl["status"] = "face_lock_missing"
                raise RuntimeError(
                    f"片 {clip_id} 分镜强制定妆失败：{binding.get('missing') or '无绑定角色'}"
                )
            face_refs = binding.get("bound") or []
            bg_rel, bg_path = self._resolve_shot_bg(proj, shot, cl)
            if not bg_path:
                raise RuntimeError(
                    f"片 {clip_id} 分镜强制场景背景失败：location={shot.get('location') or shot.get('bg_key') or '—'}"
                )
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
            # force same face_id seed so redraw stays on-identity
            seed = (face_refs[0].get("face_id") if face_refs else None) or (locks.get("style") or {}).get("seed", "")
            from app.video.face_weights import (
                REF_ONLY_WEIGHT_DEFAULT,
                bump_weights_on_retry,
                clamp_ref_only,
                default_ip_adapter,
            )

            ip = dict((face_refs[0].get("ip_adapter") if face_refs else None) or {})
            base_ip = default_ip_adapter(faceid_ready=bool(ip.get("faceid_enabled")))
            base_ip.update({k: v for k, v in ip.items() if v is not None})
            # 质检回修：按失败次数抬 RefOnly / FaceID（仍夹区间）
            fails = int(cl.get("face_fail_count") or 0)
            if fails > 0:
                base_ip = bump_weights_on_retry(base_ip, attempt=fails)
            base_ip["weight"] = clamp_ref_only(
                base_ip.get("ref_only_weight") or base_ip.get("weight") or REF_ONLY_WEIGHT_DEFAULT
            )
            base_ip["ref_only_weight"] = base_ip["weight"]
            base_ip.update({"enabled": True, "model": "ip-adapter-sdxl", "required": True})
            ip = base_ip
            from app.video.novel_cast import shot_cast_prompt_suffix
            from app.video.prompt_en import has_cjk
            from app.video.render_spec import compose_image_prompt

            rend = proj.get("render") or {}
            style_id = rend.get("style") or (locks.get("style") or {}).get("visual_style")
            # Flux text prompt: action_desc_en only (+ English cast look). No Face_ID /
            # Scene_ID / Chinese paths — ref images go to IP-Adapter in code.
            action = str(shot.get("action_desc_en") or "").strip()
            if not action or has_cjk(action):
                raise RuntimeError(
                    f"片 {clip_id} 缺少纯英文 action_desc_en，禁止用中文词表翻译凑 Flux 提示词"
                )
            bg_hint = (
                " | establish ON locked scene background plate; match set lighting; "
                "characters from cast face reference images only"
            )
            # Omit bg file path if it contains CJK (would pollute Flux)
            if bg_rel and not has_cjk(str(bg_rel)):
                bg_hint += f"; locked bg plate file={bg_rel}"
            prompt_full = compose_image_prompt(
                action + shot_cast_prompt_suffix(shot, locks) + bg_hint,
                style=style_id,
                aspect=rend.get("aspect") or (locks.get("style") or {}).get("aspect"),
                video_kind=rend.get("video_kind"),
            )
            if has_cjk(prompt_full):
                raise RuntimeError(
                    f"片 {clip_id} Flux 提示词仍含中文，已中止：{prompt_full[:180]}"
                )
            neg = str(shot.get("negative") or "")
            gen_kw: dict[str, Any] = {
                "title": clip_id,
                "subtitle": prompt_full[:1200],
                "seed": seed,
                "face_refs": face_refs,
                "ip_adapter": ip,
                "video_root": video_dir(self._root(), novel_id),
            }
            # 审美 negative_suffix → 生图（provider 支持则生效）
            try:
                import inspect

                if "negative" in inspect.signature(img.generate).parameters:
                    gen_kw["negative"] = neg
            except (TypeError, ValueError):
                pass
            meta = img.generate(path, **gen_kw)
            meta = dict(meta or {})
            if not meta.get("ip_adapter_applied"):
                cl["status"] = "face_lock_missing"
                raise RuntimeError(f"片 {clip_id} 分镜未应用定妆 IP-Adapter，禁止出图")
            # 强制把场景 BG 压进分镜图（成片 LTX 以分镜为输入）
            if self._composite_scene_bg(path, bg_path):
                meta["bg_composited"] = True
            meta["bg_image"] = bg_rel
            meta["bg_resolved"] = True
            meta["cast_forced"] = True
            meta["face_refs_used"] = [
                {"name": f.get("name"), "face_id": f.get("face_id"), "ref_images": f.get("ref_images")}
                for f in face_refs
            ]
            cl.setdefault("assets", {})["storyboard"] = str(path.relative_to(video_dir(self._root(), novel_id)))
            cl.setdefault("assets", {})["storyboard_meta"] = meta
            cl["status"] = "storyboarded"
            self._maybe_mark_images_stage(proj)
            if not proj.get("cover"):
                proj["cover"] = "cover.png"
        elif step == "image_review":
            binding = cl.get("face_binding") or resolve_cast_refs(shot, locks)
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
            if not gate.get("pass"):
                review["pass"] = False
                review["face_ok"] = False
                review["rework_step"] = "storyboard"
            elif str(asset_meta.get("provider") or "").startswith("placeholder") or (
                (proj.get("providers") or {}).get("image") == "placeholder"
            ):
                review["pass"] = True
                note = (review.get("notes") or "").strip()
                review["notes"] = (note + " · " if note else "") + "占位图质量放行（锁脸已过硬闸）"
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
            } or bool(item.get("force"))
            # 磁盘已有成片视频且非强制重跑 → 同步状态并跳过，避免队列卡在重复 render
            if path.is_file() and path.stat().st_size > 1024 and not force_render:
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
            # 成片强制：定妆绑定 + 场景BG 压进分镜后再 LTX
            binding = cl.get("face_binding") or self._force_cast_refs_on_disk(
                proj, shot, img=img, novel_id=novel_id
            )
            cl["face_binding"] = binding
            if binding.get("missing") or not (binding.get("bound") or []):
                raise RuntimeError(f"片 {clip_id} 成片缺少定妆：{binding.get('missing') or '无绑定'}")
            bg_rel, bg_path = self._resolve_shot_bg(proj, shot, cl)
            if bg_rel:
                shot["bg_image"] = bg_rel
                cl.setdefault("assets", {})["bg"] = bg_rel
                cl["shot"] = shot
            sb_rel = (cl.get("assets") or {}).get("storyboard") or ""
            sb = video_dir(self._root(), novel_id) / sb_rel if sb_rel else folder / "storyboard.png"
            if not sb.is_file():
                raise RuntimeError(f"片 {clip_id} 成片前无分镜图，请先重绘分镜")
            if bg_path and bg_path.is_file():
                try:
                    import shutil

                    dest = folder / "bg.png"
                    shutil.copy2(bg_path, dest)
                    cl.setdefault("assets", {})["bg_file"] = str(
                        dest.relative_to(video_dir(self._root(), novel_id))
                    )
                except OSError:
                    pass
                self._composite_scene_bg(sb, bg_path)
                sb_meta0 = dict((cl.get("assets") or {}).get("storyboard_meta") or {})
                sb_meta0["bg_composited"] = True
                sb_meta0["bg_image"] = bg_rel
                cl.setdefault("assets", {})["storyboard_meta"] = sb_meta0
            au = video_dir(self._root(), novel_id) / (cl.get("assets") or {}).get("tts", "")
            sec = normalize_clip_sec(shot.get("target_sec") or DEFAULT_CLIP_SEC)
            # 运镜/审美真正进成片：normalize camera + I2V note（LTX only）
            from app.video.look_bind import i2v_prompt_for_shot

            cam, i2v_prompt = i2v_prompt_for_shot(
                shot,
                feedback=feedback,
                location=str(shot.get("location") or shot.get("bg_key") or ""),
                proj=proj,
            )
            shot["camera"] = cam
            cl["shot"] = shot
            face_seed = (binding.get("bound") or [{}])[0].get("face_id") or ""
            # 模块四：按分镜表引擎调度（H3 对口型 / LTX 空镜）
            engine = (
                (shot.get("engine") if isinstance(shot, dict) else None)
                or (cam or {}).get("engine")
                or (cl.get("engine") if isinstance(cl, dict) else None)
            )
            if isinstance(cam, dict):
                cam = dict(cam)
                cam.setdefault("engine", engine)
                cam.setdefault("dialogue", shot.get("dialogue") or "")
                cam.setdefault("framing", shot.get("framing") or "")
                cam.setdefault("cast", shot.get("cast") or [])
                cam.setdefault("shot_kind", shot.get("shot_kind") or "")
                cam.setdefault("high_risk_closeup", shot.get("high_risk_closeup"))
            meta = vid.render_clip(
                path,
                image=sb if sb.exists() else None,
                audio=au if au.exists() else None,
                seconds=sec,
                title=clip_id,
                seed=face_seed,
                camera=cam or None,
                engine=engine,
            )
            meta = dict(meta or {})
            if not meta.get("ok"):
                msg = str(
                    meta.get("error_message")
                    or meta.get("error")
                    or "LTX 成片失败（已禁止回落 Wan）"
                )
                cl.setdefault("assets", {})["render_meta"] = meta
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
            # P2 lip-sync hook (Wav2Lip when AI_VIDEO_WAV2LIP set)
            try:
                from app.video.lip_sync import apply_lip_sync

                lip = apply_lip_sync(clip_mp4=path, audio=au if au.exists() else None)
                meta["lip_sync"] = lip.get("lip_sync") or ("ok" if lip.get("ok") else "reserved")
                meta["lip_sync_meta"] = lip
            except Exception as exc:
                meta["lip_sync"] = "reserved"
                meta["lip_sync_error"] = str(exc)[:160]
            meta["face_ids"] = list(sb_meta.get("face_ids") or [])
            meta["ip_adapter_applied"] = bool(sb_meta.get("ip_adapter_applied"))
            meta["face_match"] = sb_meta.get("face_match", 1.0 if sb_meta.get("ip_adapter_applied") else 0.0)
            meta["target_sec"] = sec
            meta["tts_voice"] = (cl.get("assets") or {}).get("tts_meta", {}).get("voice") or shot.get("tts_voice")
            cl.setdefault("assets", {})["clip"] = str(path.relative_to(video_dir(self._root(), novel_id)))
            cl.setdefault("assets", {})["render_meta"] = meta
            cl["status"] = "rendered"
        elif step == "clip_review":
            binding = cl.get("face_binding") or resolve_cast_refs(shot, locks)
            asset_meta = (cl.get("assets") or {}).get("render_meta") or {}
            gate = face_gate(
                binding=binding,
                asset_meta=asset_meta,
                provider=(proj.get("providers") or {}).get("video") or "placeholder",
                kind="clip",
            )
            review = crew_mod.clip_review(self._crew(), cl, face_gate_result=gate)
            if not gate.get("pass"):
                review["pass"] = False
                review["face_ok"] = False
                review["rework_step"] = "storyboard"
            elif str(asset_meta.get("provider") or "").startswith("placeholder") or (
                (proj.get("providers") or {}).get("video") == "placeholder"
            ):
                review["pass"] = True
                note = (review.get("notes") or "").strip()
                review["notes"] = (note + " · " if note else "") + "占位成片质量放行（锁脸已过硬闸）"
            else:
                review["pass"] = True if gate.get("pass") else bool(review.get("pass"))
                review["face_ok"] = bool(gate.get("face_ok"))
            review["face_gate"] = gate
            cl.setdefault("reviews", {})["clip"] = review
            if not review.get("pass"):
                cl["status"] = "clip_rejected"
                self._handle_review_reject(proj, ep, cl, review=review, default_step="render")
                return
            cl["face_fail_count"] = 0
            cl["review_fail_count"] = 0
            cl["rework_feedback"] = ""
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
        missing = [c["id"] for c in episode.get("clips") or [] if c.get("status") != "approved"]
        if missing:
            # 不硬崩：标状态并让 episode_review 决定回修；合集跳过缺片时仍尽量合成已通过片
            runlog.log(f"⚠ 第{ep}集仍有未过片审：{missing}，合集仅拼已通过片", kind="video")
        paths = []
        root = video_dir(self._root(), proj["novel_id"])
        for c in episode.get("clips") or []:
            if c.get("status") != "approved":
                continue
            rel = (c.get("assets") or {}).get("clip")
            if rel:
                paths.append(root / rel)
        if not paths:
            # 非致命：跳过合集，引导先生片，队列可继续后续步骤
            episode["status"] = "awaiting_clips"
            episode["assemble"] = ""
            episode["assemble_meta"] = {
                "ok": False,
                "skipped": True,
                "reason": "no_approved_clips",
                "message": f"第{ep}集尚无已通过片，请先「一键生成本集」或跑完分镜→配音→成片后再合集",
                "missing_clips": missing,
            }
            runlog.log(
                f"⏭ 第{ep}集合集跳过：无已通过片（{len(missing)} 片未过）。请先生片。",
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
        meta["srt_meta"] = srt_meta
        if srt_path and Path(srt_path).is_file():
            episode["subtitles"] = str(Path(srt_path).relative_to(root))
        episode["assemble"] = str(out.relative_to(root))
        episode["assemble_meta"] = meta
        episode["status"] = "assembled" if not missing else "assembled_partial"
        tip = f" · 字幕 {srt_meta.get('cues') or 0} 条" if srt_meta.get("cues") else ""
        runlog.log(
            f"合集完成：第{ep}集 · {len(paths)} 片{tip}" + (f" · 缺 {missing}" if missing else ""),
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
                # 人工建议优先；写入 clip，storyboard/tts 步骤会拼进 prompt/台词
                prev = (cl.get("rework_feedback") or "").strip()
                cl["rework_feedback"] = suggestion
                cl["manual_rework_note"] = suggestion
                if prev and prev != suggestion:
                    cl["rework_feedback_prev"] = prev
            # 从分镜起重跑：短/弱画面强制 cinematic 扩写（不改台词）
            if from_step == "storyboard":
                from app.video.prompt_expand import ensure_cinematic_shot, prompt_needs_cinematic

                shot = dict(cl.get("shot") or {})
                if prompt_needs_cinematic(shot.get("prompt") or shot.get("visual")):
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
            proj["status"] = "queued"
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
            for ep in screenplay.get("episodes") or []:
                n = 0
                for sc in ep.get("scenes") or []:
                    n += len(sc.get("clips") or [])
                ep["clip_count"] = n
                clip_n += n
            screenplay["clip_count"] = clip_n
            screenplay["episode_count"] = len(screenplay.get("episodes") or [])
            proj["screenplay"] = screenplay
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
        note: str = "",
        rewrite: bool = False,
        expand: bool = False,
        regenerate: bool = False,
        from_step: str = "storyboard",
    ) -> dict:
        """Edit one screenplay clip; optional LLM rewrite/expand; optional queue regen."""
        from app.video.face_lock import normalize_clip_sec
        from app.video.prompt_expand import expand_shot_inplace, llm_expand_clip, prompt_too_short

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
                if target_sec is not None:
                    clip["target_sec"] = normalize_clip_sec(target_sec)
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
                    clip["dialogue"] = dialogue
                if target_sec is not None:
                    clip["target_sec"] = normalize_clip_sec(target_sec)
                if suggestion:
                    clip["note"] = suggestion
            # Sync into queued episode clip shot if already built
            live = self._find_clip(proj, ep, clip_id)
            if live is not None:
                shot = dict(live.get("shot") or {})
                visual_t = (clip.get("visual") or "").strip()
                dialogue_t = (clip.get("dialogue") or "").strip()
                prompt = visual_t or (clip.get("prompt") or "")
                if dialogue_t and dialogue_t not in prompt:
                    prompt = f"{prompt}. Dialogue: {dialogue_t}" if prompt else f"Dialogue: {dialogue_t}"
                shot["visual"] = visual_t
                shot["dialogue"] = dialogue_t
                shot["prompt"] = prompt or shot.get("prompt") or ""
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
            return {"project": costume_view_project(proj), "review": review, "ep": ep}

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
        return {"project": costume_view_project(proj), "summary": summary}

    def update_plan(
        self,
        novel_id: str,
        *,
        episode_count: int | None = None,
        episode_min: int | None = None,
        episode_sec: int | None = None,
        polish: dict | None = None,
    ) -> dict:
        """Persist 集数 / 每集分钟 / 精修（BGM·字幕）；总时长 = 集数 × 每集分钟。"""
        with self._lock(novel_id):
            proj = self.create_or_open(novel_id)
            if polish is not None and isinstance(polish, dict):
                rend = dict(proj.get("render") or {})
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
                proj["render"] = rend
                proj["polish"] = cur
            # 用户填写的集数优先；保存即锁定，heal 不得改数
            if episode_count is not None:
                ep_n = int(episode_count)
            else:
                ep_n = int(proj.get("episode_count_target") or proj.get("episode_count") or 1)
            ep_n = max(1, min(crew_mod.MAX_EPISODES, ep_n))
            if episode_min is not None:
                mins = max(1, min(10, int(episode_min)))
                ep_sec = mins * 60
            elif episode_sec is not None:
                ep_sec = max(30, min(600, int(episode_sec)))
            else:
                ep_sec = int(proj.get("episode_sec") or (proj.get("duration") or {}).get("episode_sec") or 60)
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

        cast: list[dict] = []
        for ch in (proj.get("locks") or {}).get("characters") or []:
            name = ch.get("name") or ""
            for rel in ch.get("ref_images") or []:
                p = root / rel
                if p.is_file():
                    cast.append(
                        {
                            "kind": "cast",
                            "id": f"cast:{name}:{rel}",
                            "path": rel,
                            "label": name or Path(rel).stem,
                            "name": name,
                            "selected": selected.get("cast") == rel or (ch.get("ref_images") or [None])[0] == rel,
                            "bytes": p.stat().st_size,
                        }
                    )
        # also scan locks/refs for orphans
        refs_dir = root / "locks" / "refs"
        seen = {c["path"] for c in cast}
        if refs_dir.is_dir():
            for p in sorted(refs_dir.glob("*.png")):
                rel = str(p.relative_to(root))
                if rel in seen:
                    continue
                label = p.stem.replace("_face", "")
                cast.append(
                    {
                        "kind": "cast",
                        "id": f"cast::{rel}",
                        "path": rel,
                        "label": label,
                        "name": label,
                        "selected": selected.get("cast") == rel,
                        "bytes": p.stat().st_size,
                    }
                )

        bgs: list[dict] = []
        bg_dirs = [root / "locks" / "bgs", root / "locks" / "bg"]
        for bg_dir in bg_dirs:
            if not bg_dir.is_dir():
                continue
            for p in sorted(bg_dir.rglob("*")):
                if p.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
                    continue
                rel = str(p.relative_to(root))
                bgs.append(
                    {
                        "kind": "bg",
                        "id": f"bg:{rel}",
                        "path": rel,
                        "label": p.stem,
                        "selected": selected.get("bg") == rel or polish.get("selected_bg") == rel,
                        "bytes": p.stat().st_size,
                    }
                )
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
        for ep in proj.get("episodes") or []:
            for cl in ep.get("clips") or []:
                for key in ("bg", "bg_file"):
                    rel = (cl.get("assets") or {}).get(key) or ""
                    if not rel:
                        continue
                    p = root / rel
                    if p.is_file() and not any(x["path"] == rel for x in bgs):
                        bgs.append(
                            {
                                "kind": "bg",
                                "id": f"bg:{rel}",
                                "path": rel,
                                "label": Path(rel).stem,
                                "selected": selected.get("bg") == rel,
                                "bytes": p.stat().st_size,
                            }
                        )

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

        cover = proj.get("cover") or ""
        if cover and (root / cover).is_file():
            cast.insert(
                0,
                {
                    "kind": "cast",
                    "id": f"cover:{cover}",
                    "path": cover,
                    "label": "封面",
                    "name": "封面",
                    "selected": False,
                    "bytes": (root / cover).stat().st_size,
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

    def add_character(
        self,
        novel_id: str,
        *,
        name: str,
        appearance: str = "",
        role: str = "",
        gender: str = "",
        clothing: str = "",
    ) -> dict:
        """手动添加角色到角色清单（集解析页 / 定妆页）。不删除已有角色。

        写入 purify.characters；若已冻结设定（locks 已建立），同步追加到 locks.characters，
        以便定妆直接使用。同名角色已存在时不重复添加。
        """
        from app.video.novel_cast import prepare_character_lock

        nm = (name or "").strip()
        if not nm:
            raise ValueError("角色名不能为空")
        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            proj = load_project(self._root(), novel_id)
            sync_workflow(proj)
            outline = proj.get("episode_outline") or {}
            if not (outline.get("done") and outline.get("episodes")):
                raise RuntimeError("请先完成集解析（生成分集大纲与角色清单），再手动添加角色")
            purify = dict(proj.get("purify") or {})
            chars = list(purify.get("characters") or [])
            locks = dict(proj.get("locks") or {})
            lock_chars = list(locks.get("characters") or [])
            frozen = bool((proj.get("workflow") or {}).get("freezes", {}).get("setting_pack"))
            in_list = any((c.get("name") or "").strip() == nm for c in chars if isinstance(c, dict))
            in_locks = any((c.get("name") or "").strip() == nm for c in lock_chars if isinstance(c, dict))
            added = False
            if not in_list:
                chars.append(
                    {
                        "name": nm,
                        "role": (role or "").strip(),
                        "gender": (gender or "").strip(),
                        "age_range": "",
                        "appearance": (appearance or "").strip(),
                        "clothing": (clothing or "").strip(),
                        "voice_hint": "",
                        "manual": True,
                    }
                )
                added = True
            purify["characters"] = chars
            proj["purify"] = purify
            if frozen or lock_chars:
                if not in_locks:
                    render = proj.get("render") or {}
                    style_label = render.get("style_label") or (locks.get("style") or {}).get("medium") or "真人"
                    aspect = render.get("aspect") or proj.get("aspect") or "16:9"
                    entry = prepare_character_lock(
                        {
                            "name": nm,
                            "role": (role or "").strip(),
                            "gender": (gender or "").strip(),
                            "appearance": (appearance or "").strip(),
                            "clothing": (clothing or "").strip(),
                            "face_id": f"face_{nm}",
                            "ref_images": [],
                            "manual": True,
                            "source": "manual",
                        },
                        novel,
                        style_label=style_label,
                        aspect=aspect,
                    )
                    entry.setdefault("ref_images", [])
                    lock_chars.append(entry)
                    locks["characters"] = lock_chars
                    proj["locks"] = harden_locks(locks)
                    added = True
            save_project(self._root(), proj)
            runlog.log(
                f"手动添加角色：{nm}" + ("" if added else "（已存在，未重复添加）") + ("（冻结后补充）" if frozen else ""),
                kind="video",
            )
            self._annotate_cast_refs(novel_id, proj)
            return {
                "ok": True,
                "added": added,
                "name": nm,
                "characters": purify.get("characters") or [],
                "locks_characters": [
                    c.get("name")
                    for c in filter_costume_characters(
                        proj, (proj.get("locks") or {}).get("characters") or []
                    )
                    if c.get("name")
                ],
                "project": costume_view_project(proj),
                "workflow": workflow_status_payload(proj),
            }

    def enqueue_cast_refs(
        self,
        novel_id: str,
        *,
        name: str | None = None,
        force: bool = False,
        missing_only: bool = True,
        note: str = "",
    ) -> dict:
        """Queue定妆 generation asynchronously; does not block the desk UI."""
        suggestion = (note or "").strip()
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            from app.video.workflow import require_freeze

            sync_workflow(proj)
            require_freeze(proj, "setting_pack", trying="cast_characters")
            locks = proj.get("locks") or {}
            chars = list(locks.get("characters") or [])
            if not chars:
                raise RuntimeError("尚无角色 lock——请先在集解析页点「🔒 冻结设定，进入定妆」")
            target = (name or "").strip()
            if target:
                names = [c.get("name") or "" for c in chars if (c.get("name") or "") == target]
                if not names:
                    raise RuntimeError(f"locks 中找不到角色：{target}")
            else:
                names = [
                    c.get("name") or "char"
                    for c in filter_costume_characters(proj, chars)
                ]

        queued: list[str] = []
        already: list[str] = []
        with self._cast_lock:
            q = self._cast_queues.setdefault(novel_id, deque())
            jobs = self._cast_jobs.setdefault(novel_id, {})
            for n in names:
                cur = jobs.get(n) or {}
                if cur.get("status") in {"queued", "running"}:
                    already.append(n)
                    continue
                item = {
                    "name": n,
                    "force": bool(force),
                    "missing_only": bool(missing_only) and not force,
                    "note": suggestion,
                }
                jobs[n] = {
                    "name": n,
                    "status": "queued",
                    "pct": 4,
                    "message": "排队中…" + (f" · 建议：{suggestion[:40]}" if suggestion else ""),
                    "force": item["force"],
                    "note": suggestion,
                    "error": "",
                    "updated_at": time.time(),
                }
                q.append(item)
                queued.append(n)
            worker = self._cast_workers.get(novel_id)
            need_start = queued and not (worker and worker.is_alive())
            if need_start:
                th = threading.Thread(
                    target=self._cast_ref_worker,
                    args=(novel_id,),
                    name=f"cast-ref-{novel_id[:8]}",
                    daemon=True,
                )
                self._cast_workers[novel_id] = th
                th.start()

        return {
            "accepted": True,
            "async": True,
            "queued": queued,
            "already_running": already,
            "cast_ref_jobs": self.cast_ref_jobs_snapshot(novel_id),
        }

    def _cast_ref_worker(self, novel_id: str) -> None:
        token = runlog.bind(novel_id)
        try:
            while True:
                with self._cast_lock:
                    q = self._cast_queues.get(novel_id) or deque()
                    if not q:
                        self._cast_workers.pop(novel_id, None)
                        break
                    item = q.popleft()
                name = item["name"]
                try:
                    self._set_cast_job(
                        novel_id,
                        name,
                        status="running",
                        pct=12,
                        message="定妆绘制中…",
                        error="",
                    )
                    result = self._generate_one_cast_ref(
                        novel_id,
                        name=name,
                        force=bool(item.get("force")),
                        missing_only=bool(item.get("missing_only", True)),
                        note=str(item.get("note") or ""),
                    )
                    if result.get("skipped"):
                        self._set_cast_job(
                            novel_id,
                            name,
                            status="skipped",
                            pct=100,
                            message="已有定妆，已跳过",
                        )
                    else:
                        self._set_cast_job(
                            novel_id,
                            name,
                            status="done",
                            pct=100,
                            message="定妆完成",
                            rel=result.get("rel") or "",
                        )
                        try:
                            with self._lock(novel_id):
                                proj_done = load_project(self._root(), novel_id)
                                self._maybe_mark_cast_stage(proj_done)
                                save_project(self._root(), proj_done)
                        except Exception:
                            pass
                except Exception as exc:
                    runlog.log(f"定妆失败：{name} · {exc}", kind="error")
                    self._set_cast_job(
                        novel_id,
                        name,
                        status="error",
                        pct=100,
                        message="定妆失败",
                        error=str(exc),
                    )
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
    ) -> dict:
        """Generate one character ref; lock only around project IO, not GPU."""
        from app.video.novel_cast import (
            face_file_is_duplicate,
            face_seed_key,
            note_changes_identity,
            prepare_character_lock,
            ref_prompt_for_character,
        )
        from app.video.render_spec import compose_image_prompt

        suggestion = (note or "").strip()
        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            proj = load_project(self._root(), novel_id)
            locks = proj.get("locks") or {}
            chars = list(locks.get("characters") or [])
            ch = next((c for c in chars if (c.get("name") or "") == name), None)
            if not ch:
                raise RuntimeError(f"locks 中找不到角色：{name}")
            render = dict(proj.get("render") or {})
            style_label = render.get("style_label") or (locks.get("style") or {}).get("medium") or "真人"
            aspect = render.get("aspect") or proj.get("aspect") or "16:9"
            providers = proj.get("providers")
            ch = prepare_character_lock(
                ch, novel, style_label=style_label, aspect=aspect, note=suggestion
            )
            face_id = ch.get("face_id") or f"face_{name}"
            seed_key = ch.get("seed") or face_seed_key(ch)
            ref_prompt = ch.get("ref_prompt") or ref_prompt_for_character(
                ch, style_label=style_label, aspect=aspect, note=suggestion
            )
            vroot = video_dir(self._root(), novel_id)
            refs_dir = vroot / "locks" / "refs"
            refs_dir.mkdir(parents=True, exist_ok=True)
            safe = "".join(c for c in name if c.isalnum() or c in "_-") or "char"
            path = refs_dir / f"{safe}_face.png"
            rel = str(path.relative_to(vroot))
            exists = path.is_file()
            if exists and not force and missing_only:
                ch["ref_images"] = [rel]
                ch["face_id"] = face_id
                for i, c in enumerate(chars):
                    if (c.get("name") or "") == name:
                        chars[i] = ch
                        break
                locks["characters"] = chars
                proj["locks"] = harden_locks(locks)
                save_project(self._root(), proj)
                return {"skipped": True, "rel": rel, "name": name}

        self._set_cast_job(
            novel_id,
            name,
            status="running",
            pct=35,
            message="生图中…" + (f" · 建议：{suggestion[:36]}" if suggestion else ""),
            note=suggestion,
        )
        img, _, _ = get_providers(providers)
        tip = f" · 建议：{suggestion[:60]}" if suggestion else ""
        runlog.log(
            f"🎨 定妆参考：{name} · {ch.get('gender')}/{ch.get('age')}岁/{ch.get('hair')}"
            f"{'（重绘）' if exists and force else ''}{tip}",
            kind="video",
        )
        # identity-changing note → no self-IP (avoid locking wrong gender/hair)
        use_self_ip = bool(exists and force and not note_changes_identity(suggestion))
        for attempt in range(3):
            seed_try = seed_key if attempt == 0 else face_seed_key(ch, nonce=f"r{attempt}")
            img.generate(
                path,
                title=name,
                subtitle=compose_image_prompt(
                    ref_prompt,
                    style=render.get("style"),
                    aspect=aspect,
                    video_kind=render.get("video_kind"),
                ),
                seed=seed_try,
                face_refs=[
                    {
                        "face_id": face_id,
                        "name": name,
                        "ref_images": [rel] if use_self_ip and attempt == 0 else [],
                    }
                ],
                ip_adapter={"enabled": use_self_ip and attempt == 0, "weight": 0.55},
                video_root=vroot,
            )
            dup, other = face_file_is_duplicate(path, refs_dir)
            if not dup:
                break
            runlog.log(f"定妆撞图重试：{name} ≈ {other}", kind="video")
            use_self_ip = False
        self._set_cast_job(novel_id, name, status="running", pct=88, message="写入项目…")
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            locks = proj.get("locks") or {}
            chars = list(locks.get("characters") or [])
            for i, c in enumerate(chars):
                if (c.get("name") or "") == name:
                    merged = dict(c)
                    merged.update(ch)
                    merged["ref_images"] = [rel]
                    merged["face_id"] = face_id
                    merged["seed"] = seed_key
                    if suggestion:
                        merged["rework_note"] = suggestion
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
            "generated": True,
            "note": suggestion,
            "gender": ch.get("gender"),
            "hair": ch.get("hair"),
        }


    def _maybe_mark_cast_stage(self, proj: dict) -> None:
        """If every locked character has ref_images, mark cast_characters completed."""
        chars = [
            c
            for c in filter_costume_characters(proj, (proj.get("locks") or {}).get("characters") or [])
            if c.get("name")
        ]
        if chars and all((c.get("ref_images") or []) for c in chars):
            mark_completed(proj, "cast_characters")
            if proj.get("phase") in {"cast_characters", "crew_pack", "crew"}:
                proj["phase"] = "scene_refs"

    def _maybe_mark_images_stage(self, proj: dict) -> None:
        """If any storyboard exists (or all clips imaged), mark generate_images completed."""
        any_sb = False
        all_ready = True
        clips = 0
        for ep in proj.get("episodes") or []:
            for cl in ep.get("clips") or []:
                clips += 1
                assets = cl.get("assets") or {}
                if assets.get("storyboard"):
                    any_sb = True
                else:
                    st = str(cl.get("status") or "")
                    if st not in {"storyboarded", "voiced", "tts_approved", "rendered", "approved", "assembled", "done"}:
                        all_ready = False
        if clips and (any_sb or all_ready):
            mark_completed(proj, "generate_images")

    def ensure_cast_refs(
        self,
        novel_id: str,
        *,
        name: str | None = None,
        force: bool = False,
        missing_only: bool = True,
        wait: bool = False,
        note: str = "",
    ) -> dict:
        """Queue定妆 refs (default async). wait=True runs until the requested names finish."""
        if not wait:
            return self.enqueue_cast_refs(
                novel_id, name=name, force=force, missing_only=missing_only, note=note
            )
        started = self.enqueue_cast_refs(
            novel_id, name=name, force=force, missing_only=missing_only, note=note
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
            self._maybe_mark_cast_stage(proj)
            save_project(self._root(), proj)
        with self._cast_lock:
            raw = dict((self._cast_jobs.get(novel_id) or {}))
        generated = [n for n in watch if (raw.get(n) or {}).get("status") == "done"]
        skipped = [n for n in watch if (raw.get(n) or {}).get("status") == "skipped"]
        return {
            "accepted": True,
            "async": False,
            "project": costume_view_project(proj),
            "generated": generated,
            "skipped": skipped,
            "cast_ref_jobs": self.cast_ref_jobs_snapshot(novel_id),
            "progress": progress_snapshot(proj),
            "workflow": workflow_status_payload(proj),
        }

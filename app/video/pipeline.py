"""Video pipeline: crew phases + per-clip queue (never generate all at once)."""

from __future__ import annotations

import json
import threading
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

CLIP_STEPS = (
    "storyboard",
    "image_review",
    "tts",
    "tts_review",
    "render",
    "clip_review",
)
REVIEW_FAIL_LIMIT = 2


class VideoPipeline:
    def __init__(self, store: Store, llm_factory: Callable[[str], Any]) -> None:
        self.store = store
        self.llm_factory = llm_factory
        self._locks: dict[str, threading.Lock] = {}

    def _lock(self, novel_id: str) -> threading.Lock:
        if novel_id not in self._locks:
            self._locks[novel_id] = threading.Lock()
        return self._locks[novel_id]

    def _crew(self) -> crew_mod.CrewLLM:
        return crew_mod.CrewLLM(self.llm_factory)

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
        self._annotate_cast_refs(novel_id, proj)
        return {
            "exists": True,
            "eligible": True,
            "project": proj,
            "progress": progress_snapshot(proj),
        }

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
        self._sync_novel_pointer(novel_id, proj)
        return proj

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

    def run_director(self, novel_id: str) -> dict:
        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            proj = self.create_or_open(novel_id)
            runlog.bind(novel_id)
            runlog.log("🎬 导演：开始提纯短篇 + 时长建议", kind="video")
            self._set_run(
                novel_id,
                status="running",
                step="director",
                message="导演提纯 + 时长建议",
                progress=5,
            )
            proj["status"] = "purifying"
            proj["phase"] = "director"
            save_project(self._root(), proj)
            purify = crew_mod.director_purify(self._crew(), novel)
            proj["purify"] = purify
            dur = purify.get("duration") or {}
            proj["duration"] = {
                "status": "suggested",
                "total_sec": int(dur.get("total_sec_suggest") or 60),
                "suggest": dur,
                "confirmed": False,
            }
            proj["status"] = "awaiting_script_review"
            proj["phase"] = "script_review"
            save_project(self._root(), proj)
            review = crew_mod.script_review(self._crew(), purify)
            proj["reviews"]["script"] = {
                "pass": review.get("pass"),
                "notes": review.get("notes") or "",
                "by": "script_reviewer",
                "raw": review,
            }
            save_project(self._root(), proj)
            runlog.log(
                f"提纯完成：{len(purify.get('beats') or [])} 场 · 建议 {proj['duration']['total_sec']}s · AI审={'过' if review.get('pass') else '驳'}",
                kind="video",
            )
            self._sync_novel_pointer(novel_id, proj)
            self._set_run(
                novel_id,
                status="idle",
                step="awaiting_script_review",
                message="请确认提纯与时长后继续",
                progress=20,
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
            if total_sec:
                proj["duration"]["total_sec"] = int(total_sec)
            proj["duration"]["confirmed"] = True
            proj["duration"]["status"] = "confirmed"
            proj["reviews"]["script"]["pass"] = True
            if notes:
                proj["reviews"]["script"]["notes"] = notes
            apply_confirm_to_project(
                proj,
                episode_count=episode_count,
                total_sec=total_sec,
                aspect=aspect,
                resolution=resolution,
                style=style,
                video_kind=video_kind,
            )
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
                message="剧组：描述/表演/摄影 + 定妆 lock",
                progress=30,
            )
            return self._run_crew_and_queue(novel_id)

    def _run_crew_and_queue(self, novel_id: str) -> dict:
        from app.video.novel_cast import ref_prompt_for_character
        from app.video.render_spec import compose_image_prompt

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
        runlog.log("🎥 运镜 Agent：为每镜写入 Ken Burns / SVD 参数", kind="video")
        pack["shots"] = crew_mod.plan_camera_moves(self._crew(), purify, list(pack.get("shots") or []))
        runlog.log("🖼 审美 Agent：调色构图风格一致", kind="video")
        aesthetic = crew_mod.plan_aesthetic(
            self._crew(), novel, purify, list(pack.get("shots") or []), render=render
        )
        pack["aesthetic"] = aesthetic
        purify["aesthetic"] = aesthetic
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
        for ch in locks.get("characters") or []:
            name = ch.get("name") or "char"
            face_id = ch.get("face_id") or f"face_{name}"
            safe = "".join(c for c in name if c.isalnum() or c in "_-") or "char"
            path = refs_dir / f"{safe}_face.png"
            ref_prompt = ch.get("ref_prompt") or ref_prompt_for_character(
                ch, style_label=style_label, aspect=aspect
            )
            img.generate(
                path,
                title=name,
                subtitle=compose_image_prompt(
                    ref_prompt,
                    style=render.get("style"),
                    aspect=aspect,
                    video_kind=render.get("video_kind"),
                ),
                seed=face_id,
                face_refs=[{"face_id": face_id, "name": name, "ref_images": []}],
                ip_adapter=ch.get("ip_adapter"),
                video_root=vroot,
            )
            ch["ref_images"] = [str(path.relative_to(vroot))]
            ch["face_id"] = face_id
        for loc in locks.get("locations") or []:
            lid = loc.get("id") or "L1"
            path = refs_dir / f"{lid}.png"
            loc_prompt = loc.get("ref_prompt") or f"location establishing shot, {loc.get('name') or lid}"
            img.generate(
                path,
                title=loc.get("name") or lid,
                subtitle=compose_image_prompt(
                    loc_prompt,
                    style=render.get("style"),
                    aspect=aspect,
                    video_kind=render.get("video_kind"),
                ),
                seed=lid,
                video_root=vroot,
            )
            loc["ref_images"] = [str(path.relative_to(vroot))]
        proj["locks"] = harden_locks(locks)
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
        # build episodes + clips from shots
        shots = list((pack.get("shots") or []))
        if not shots:
            raise RuntimeError("没有分镜 shots，无法建队列")
        for sh in shots:
            sh["target_sec"] = normalize_clip_sec(sh.get("target_sec") or DEFAULT_CLIP_SEC)
        ep_n = int(proj.get("episode_count") or 1)
        # distribute shots across episodes
        chunks: list[list[dict]] = [[] for _ in range(ep_n)]
        for i, sh in enumerate(shots):
            chunks[i % ep_n].append(sh)
        episodes = []
        for ei, chunk in enumerate(chunks, start=1):
            clips = []
            for sh in chunk:
                cid = sh.get("shot_id") or f"S{len(clips)+1:02d}"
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
                        "assets": {},
                        "reviews": {},
                        "rework_feedback": "",
                    }
                )
            episodes.append(
                {
                    "index": ei,
                    "title": f"第{ei}集",
                    "clips": clips,
                    "assemble": "",
                    "status": "queued",
                    "episode_fail_count": 0,
                    "reviews": {},
                }
            )
        proj["episodes"] = episodes
        # queue: per clip (含逐步审查) → 自动合集 → 合集审
        clip_steps = (
            "storyboard",
            "image_review",
            "tts",
            "tts_review",
            "render",
            "clip_review",
        )
        queue: list[dict] = []
        for ep in episodes:
            for cl in ep["clips"]:
                for step in clip_steps:
                    queue.append({"ep": ep["index"], "clip": cl["id"], "step": step})
            queue.append({"ep": ep["index"], "clip": "*", "step": "assemble"})
            queue.append({"ep": ep["index"], "clip": "*", "step": "episode_review"})
        proj["queue"] = queue
        proj["queue_cursor"] = 0
        proj["status"] = "queued"
        proj["phase"] = "queue"
        save_project(self._root(), proj)
        runlog.log(
            f"队列已建：{ep_n} 集 · {n_scenes} 场景 · {sum(len(e['clips']) for e in episodes)} 片 · "
            f"{len(queue)} 步（审不过回修；每集自动合片）",
            kind="video",
        )
        self._sync_novel_pointer(novel_id, proj)
        self._set_run(
            novel_id,
            status="idle",
            step="queued",
            message=f"队列就绪：{len(queue)} 步，可点「跑队列」",
            progress=40,
            queue_remaining=len(queue),
        )
        return proj

    def _set_run(self, novel_id: str, **fields) -> None:
        novel = self.store.load_novel(novel_id)
        run = dict(novel.get("run") or {})
        run.update(fields)
        run["task"] = "video_pipeline"
        novel["run"] = run
        self.store.save_novel(novel)

    def process_queue(self, novel_id: str, *, max_steps: int = 1) -> dict:
        """Process up to max_steps queue items (default 1 = 一步步)."""
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            if proj.get("status") not in {"queued", "running_queue", "done", "error"}:
                raise RuntimeError(f"当前状态 {proj.get('status')} 不能跑队列（需先确认提纯）")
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
                runlog.log(
                    f"▶ 队列 [{cursor+1}/{len(queue)}] 集{item.get('ep')} 片{item.get('clip')} · {item.get('step')}",
                    kind="video",
                )
                self._set_run(
                    novel_id,
                    status="running",
                    step=item.get("step"),
                    message=f"集{item.get('ep')} 片{item.get('clip')} · {item.get('step')}",
                    episode_index=item.get("ep"),
                    clip_id=item.get("clip"),
                    queue_remaining=max(0, len(queue) - cursor - 1),
                    progress=int(100 * cursor / max(1, len(queue))),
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
                )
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
            prompt = shot.get("prompt") or shot.get("framing") or clip_id
            if feedback:
                prompt = f"{prompt}。修订要求：{feedback}"
            # late-bind any cast still missing a lock (LLM may invent names)
            if shot.get("cast"):
                proj["locks"] = ensure_all_cast_locked(locks, list(shot.get("cast") or []))
                locks = harden_locks(proj["locks"])
                proj["locks"] = locks
                refs_dir = video_dir(self._root(), novel_id) / "locks" / "refs"
                for ch in locks.get("characters") or []:
                    if ch.get("ref_images"):
                        continue
                    name = ch.get("name") or "char"
                    face_id = ch.get("face_id") or f"face_{name}"
                    safe = "".join(c for c in name if c.isalnum() or c in "_-") or "char"
                    ref_path = refs_dir / f"{safe}_face.png"
                    img.generate(
                        ref_path,
                        title=name,
                        subtitle=f"portrait face reference sheet of {name}, consistent face, front view",
                        seed=face_id,
                        face_refs=[{"face_id": face_id, "name": name, "ref_images": []}],
                        ip_adapter=ch.get("ip_adapter"),
                        video_root=video_dir(self._root(), novel_id),
                    )
                    ch["ref_images"] = [str(ref_path.relative_to(video_dir(self._root(), novel_id)))]
                locks = harden_locks(locks)
                proj["locks"] = locks
            binding = resolve_cast_refs(shot, locks)
            cl["face_binding"] = binding
            if binding.get("missing"):
                cl["status"] = "face_lock_missing"
                raise RuntimeError(f"片 {clip_id} 无法锁脸：{binding.get('missing')}")
            face_refs = binding.get("bound") or []
            # force same face_id seed so redraw stays on-identity
            seed = (face_refs[0].get("face_id") if face_refs else None) or (locks.get("style") or {}).get("seed", "")
            ip = (face_refs[0].get("ip_adapter") if face_refs else None) or {
                "enabled": True,
                "model": "ip-adapter-sdxl",
                "weight": 0.85,
            }
            from app.video.novel_cast import shot_cast_prompt_suffix
            from app.video.render_spec import compose_image_prompt

            rend = proj.get("render") or {}
            prompt_full = compose_image_prompt(
                str(prompt) + shot_cast_prompt_suffix(shot, locks),
                style=rend.get("style") or (locks.get("style") or {}).get("visual_style"),
                aspect=rend.get("aspect") or (locks.get("style") or {}).get("aspect"),
                video_kind=rend.get("video_kind"),
            )
            meta = img.generate(
                path,
                title=clip_id,
                subtitle=prompt_full[:400],
                seed=seed,
                face_refs=face_refs,
                ip_adapter=ip,
                video_root=video_dir(self._root(), novel_id),
            )
            cl.setdefault("assets", {})["storyboard"] = str(path.relative_to(video_dir(self._root(), novel_id)))
            cl.setdefault("assets", {})["storyboard_meta"] = meta
            cl["status"] = "storyboarded"
            if not proj.get("cover"):
                proj["cover"] = "cover.png"
        elif step == "image_review":
            binding = cl.get("face_binding") or resolve_cast_refs(shot, locks)
            asset_meta = (cl.get("assets") or {}).get("storyboard_meta") or {}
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
            # 腾显存给 Wan/SVD（写作模型常占 10G+）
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
            sb = video_dir(self._root(), novel_id) / (cl.get("assets") or {}).get("storyboard", "")
            au = video_dir(self._root(), novel_id) / (cl.get("assets") or {}).get("tts", "")
            path = folder / "clip.mp4"
            sec = normalize_clip_sec(shot.get("target_sec") or DEFAULT_CLIP_SEC)
            cam = dict(shot.get("camera") or {}) if isinstance(shot.get("camera"), dict) else {}
            # 人工建议 / 审查反馈 → Wan I2V prompt
            i2v_bits = [
                str(shot.get("prompt") or shot.get("framing") or "").strip(),
                str(cam.get("note") or "").strip(),
                feedback,
            ]
            i2v_prompt = "。".join(b for b in i2v_bits if b)
            if i2v_prompt:
                cam["note"] = i2v_prompt
            meta = vid.render_clip(
                path,
                image=sb if sb.exists() else None,
                audio=au if au.exists() else None,
                seconds=sec,
                title=clip_id,
                seed=(cl.get("face_binding") or {}).get("bound", [{}])[0].get("face_id") or "",
                camera=cam or None,
            )
            sb_meta = (cl.get("assets") or {}).get("storyboard_meta") or {}
            meta["lip_sync"] = "reserved"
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
            raise RuntimeError(f"第{ep}集没有可合集的已通过片")
        out = root / "episodes" / f"E{ep:02d}" / "episode.mp4"
        meta = vid.assemble(out, paths)
        meta["missing_clips"] = missing
        episode["assemble"] = str(out.relative_to(root))
        episode["assemble_meta"] = meta
        episode["status"] = "assembled" if not missing else "assembled_partial"
        runlog.log(f"合集完成：第{ep}集 · {len(paths)} 片" + (f" · 缺 {missing}" if missing else ""), kind="video")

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

    def export(self, novel_id: str) -> dict:
        proj = load_project(self._root(), novel_id)
        zpath = export_video_zip(self._root(), novel_id)
        return {"zip": str(zpath), "zip_name": zpath.name, "progress": progress_snapshot(proj)}

    def ensure_cast_refs(
        self,
        novel_id: str,
        *,
        name: str | None = None,
        force: bool = False,
        missing_only: bool = True,
    ) -> dict:
        """Generate or refresh character定妆参考图 under locks/refs.

        - name: one character; omit = all characters in locks
        - force: regenerate even if file exists
        - missing_only: when not force, only fill gaps (default True)
        """
        from app.video.novel_cast import ref_prompt_for_character
        from app.video.render_spec import compose_image_prompt

        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            locks = proj.get("locks") or {}
            chars = list(locks.get("characters") or [])
            if not chars:
                raise RuntimeError("尚无角色 lock——请先「确认开拍」让剧组定妆，或先跑导演提纯后再确认")
            target = (name or "").strip()
            if target:
                chars = [c for c in chars if (c.get("name") or "") == target]
                if not chars:
                    raise RuntimeError(f"locks 中找不到角色：{target}")

            render = proj.get("render") or {}
            style_label = render.get("style_label") or (locks.get("style") or {}).get("medium") or "真人"
            aspect = render.get("aspect") or proj.get("aspect") or "16:9"
            img, _, _ = get_providers(proj.get("providers"))
            vroot = video_dir(self._root(), novel_id)
            refs_dir = vroot / "locks" / "refs"
            refs_dir.mkdir(parents=True, exist_ok=True)

            generated: list[str] = []
            skipped: list[str] = []
            for ch in chars:
                cname = ch.get("name") or "char"
                face_id = ch.get("face_id") or f"face_{cname}"
                safe = "".join(c for c in cname if c.isalnum() or c in "_-") or "char"
                path = refs_dir / f"{safe}_face.png"
                rel = str(path.relative_to(vroot))
                exists = path.is_file()
                if exists and not force and missing_only:
                    ch["ref_images"] = [rel]
                    ch["face_id"] = face_id
                    skipped.append(cname)
                    continue
                ref_prompt = ch.get("ref_prompt") or ref_prompt_for_character(
                    ch, style_label=style_label, aspect=aspect
                )
                runlog.log(f"🎨 定妆参考：{cname}{'（重绘）' if exists and force else ''}", kind="video")
                img.generate(
                    path,
                    title=cname,
                    subtitle=compose_image_prompt(
                        ref_prompt,
                        style=render.get("style"),
                        aspect=aspect,
                        video_kind=render.get("video_kind"),
                    ),
                    seed=face_id,
                    face_refs=[{"face_id": face_id, "name": cname, "ref_images": []}],
                    ip_adapter=ch.get("ip_adapter"),
                    video_root=vroot,
                )
                ch["ref_images"] = [rel]
                ch["face_id"] = face_id
                generated.append(cname)

            # write back into full locks list (chars may be a filtered subset)
            by_name = {c.get("name"): c for c in (locks.get("characters") or [])}
            for ch in chars:
                by_name[ch.get("name")] = ch
            locks["characters"] = list(by_name.values())
            proj["locks"] = harden_locks(locks)
            save_project(self._root(), proj)
            self._annotate_cast_refs(novel_id, proj)
            return {
                "project": proj,
                "generated": generated,
                "skipped": skipped,
                "progress": progress_snapshot(proj),
            }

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
        return {
            "exists": True,
            "eligible": True,
            "project": proj,
            "progress": progress_snapshot(proj),
        }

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
        runlog.log("📝 描述/表演/摄影：生成分镜包（含人设）", kind="video")
        pack = crew_mod.write_crew_pack(
            self._crew(), novel, proj.get("purify") or {}, render=render
        )
        proj["crew_pack"] = pack
        runlog.log("🎨 定妆：从小说人设定妆 + IP-Adapter 锁脸", kind="video")
        locks = harden_locks(
            crew_mod.build_locks(self._crew(), novel, proj.get("purify") or {}, render=render)
        )
        # every beat/shot cast member must have a face lock (防漏锁→变脸)
        cast_names: list[str] = []
        for b in (proj.get("purify") or {}).get("beats") or []:
            cast_names.extend(b.get("cast") or [])
        for sh in pack.get("shots") or []:
            cast_names.extend(sh.get("cast") or [])
        locks = ensure_all_cast_locked(locks, cast_names)
        if locks.get("_auto_cast_added"):
            runlog.log(f"补全锁脸角色：{locks['_auto_cast_added']}", kind="video")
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
        cover_base = (proj.get("purify") or {}).get("logline") or "movie poster cover"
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
                        "beat_id": sh.get("beat_id"),
                        "shot": sh,
                        "status": "queued",
                        "locked": False,
                        "face_fail_count": 0,
                        "assets": {},
                        "reviews": {},
                    }
                )
            episodes.append(
                {
                    "index": ei,
                    "title": f"第{ei}集",
                    "clips": clips,
                    "assemble": "",
                    "status": "queued",
                }
            )
        proj["episodes"] = episodes
        # queue: per clip steps then assemble
        queue: list[dict] = []
        for ep in episodes:
            for cl in ep["clips"]:
                for step in ("storyboard", "image_review", "tts", "render", "clip_review"):
                    queue.append({"ep": ep["index"], "clip": cl["id"], "step": step})
            queue.append({"ep": ep["index"], "clip": "*", "step": "assemble"})
        proj["queue"] = queue
        proj["queue_cursor"] = 0
        proj["status"] = "queued"
        proj["phase"] = "queue"
        save_project(self._root(), proj)
        runlog.log(
            f"队列已建：{ep_n} 集 · {sum(len(e['clips']) for e in episodes)} 片 · {len(queue)} 步（一片片执行）",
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
                        if cl_now and cl_now.get("status") in {"requeued_face", "face_paused", "image_rejected", "clip_rejected"}:
                            self._skip_remaining_clip_steps(proj, int(item["ep"]), item["clip"])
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
        if step == "storyboard":
            path = folder / "storyboard.png"
            prompt = shot.get("prompt") or shot.get("camera") or clip_id
            # late-bind any cast still missing a lock (LLM may invent names)
            if shot.get("cast"):
                proj["locks"] = ensure_all_cast_locked(locks, list(shot.get("cast") or []))
                locks = proj["locks"]
                refs_dir = video_dir(self._root(), novel_id) / "locks" / "refs"
                for ch in locks.get("characters") or []:
                    if ch.get("ref_images"):
                        continue
                    name = ch.get("name") or "char"
                    face_id = ch.get("face_id") or f"face_{name}"
                    safe = "".join(c for c in name if c.isalnum() or c in "_-") or "char"
                    path = refs_dir / f"{safe}_face.png"
                    img.generate(
                        path,
                        title=name,
                        subtitle=f"portrait face reference sheet of {name}, consistent face, front view",
                        seed=face_id,
                        face_refs=[{"face_id": face_id, "name": name, "ref_images": []}],
                        ip_adapter=ch.get("ip_adapter"),
                        video_root=video_dir(self._root(), novel_id),
                    )
                    ch["ref_images"] = [str(path.relative_to(video_dir(self._root(), novel_id)))]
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
            # face gate never soft-passes; quality soft-pass only for pure placeholder stills
            if not gate.get("pass"):
                review["pass"] = False
                review["face_ok"] = False
            elif str(asset_meta.get("provider") or "").startswith("placeholder") or (
                (proj.get("providers") or {}).get("image") == "placeholder"
            ):
                review["pass"] = True
                note = (review.get("notes") or "").strip()
                review["notes"] = (note + " · " if note else "") + "占位图质量放行（锁脸已过硬闸）"
            else:
                # real image: trust face gate; LLM notes kept but pass if face ok
                review["pass"] = True if gate.get("pass") else bool(review.get("pass"))
                review["face_ok"] = bool(gate.get("face_ok"))
            review["face_gate"] = gate
            cl.setdefault("reviews", {})["image"] = review
            if not review.get("pass"):
                cl["status"] = "image_rejected"
                self._handle_face_reject(proj, ep, cl, from_step="storyboard", review=review)
                return
            cl["face_fail_count"] = 0
            cl["status"] = "image_approved"
        elif step == "tts":
            path = folder / "voice.wav"
            lines = "。".join((shot.get("dialogue_beats") if isinstance(shot.get("dialogue_beats"), list) else []) or [])
            if not lines:
                for b in (proj.get("purify") or {}).get("beats") or []:
                    if b.get("id") == shot.get("beat_id"):
                        lines = "。".join(b.get("dialogue_beats") or []) or (b.get("action") or "")
                        break
            sec = normalize_clip_sec(shot.get("target_sec") or DEFAULT_CLIP_SEC)
            tts.synthesize(path, text=lines or clip_id, seconds=sec)
            cl.setdefault("assets", {})["tts"] = str(path.relative_to(video_dir(self._root(), novel_id)))
            cl["status"] = "voiced"
        elif step == "render":
            sb = video_dir(self._root(), novel_id) / (cl.get("assets") or {}).get("storyboard", "")
            au = video_dir(self._root(), novel_id) / (cl.get("assets") or {}).get("tts", "")
            path = folder / "clip.mp4"
            sec = normalize_clip_sec(shot.get("target_sec") or DEFAULT_CLIP_SEC)
            meta = vid.render_clip(
                path,
                image=sb if sb.exists() else None,
                audio=au if au.exists() else None,
                seconds=sec,
                title=clip_id,
            )
            # propagate face lock into render meta; lip-sync reserved
            sb_meta = (cl.get("assets") or {}).get("storyboard_meta") or {}
            meta["lip_sync"] = "reserved"
            meta["face_ids"] = list(sb_meta.get("face_ids") or [])
            meta["ip_adapter_applied"] = bool(sb_meta.get("ip_adapter_applied"))
            meta["face_match"] = sb_meta.get("face_match", 1.0 if sb_meta.get("ip_adapter_applied") else 0.0)
            meta["target_sec"] = sec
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
                self._handle_face_reject(proj, ep, cl, from_step="storyboard", review=review)
                return
            cl["face_fail_count"] = 0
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

    def _handle_face_reject(
        self,
        proj: dict,
        ep: int,
        cl: dict,
        *,
        from_step: str,
        review: dict,
    ) -> None:
        """Face/consistency fail → requeue this clip (do not advance as approved)."""
        clip_id = cl.get("id")
        fails = int(cl.get("face_fail_count") or 0) + 1
        cl["face_fail_count"] = fails
        notes = review.get("notes") or review.get("face_gate", {}).get("notes") or "变脸/锁脸未过"
        runlog.log(f"⛔ 变脸硬闸未过 集{ep} 片{clip_id} · 第{fails}次：{notes}", kind="error")
        if fails >= FACE_FAIL_LIMIT:
            cl["status"] = "face_paused"
            cl["paused_reason"] = notes
            runlog.log(
                f"片 {clip_id} 连续变脸失败 {fails} 次，已标红暂停（可手动重跑/换参考图）",
                kind="error",
            )
            return
        # auto requeue remaining pipeline for this clip
        order = ["storyboard", "image_review", "tts", "render", "clip_review"]
        start = order.index(from_step) if from_step in order else 0
        extra = [{"ep": ep, "clip": clip_id, "step": s} for s in order[start:]]
        proj.setdefault("queue", []).extend(extra)
        cl["status"] = "requeued_face"
        proj["status"] = "queued"
        runlog.log(f"本片重跑入队：集{ep} 片{clip_id} ← {from_step}（防变脸）", kind="video")

    def _assemble_episode(self, proj: dict, ep: int, vid) -> None:
        episode = next((e for e in proj.get("episodes") or [] if int(e.get("index") or 0) == ep), None)
        if not episode:
            raise RuntimeError(f"没有第{ep}集")
        missing = [c["id"] for c in episode.get("clips") or [] if c.get("status") != "approved"]
        if missing:
            raise RuntimeError(f"第{ep}集尚有未通过片审的片：{missing}，不能合集")
        paths = []
        root = video_dir(self._root(), proj["novel_id"])
        for c in episode.get("clips") or []:
            rel = (c.get("assets") or {}).get("clip")
            if rel:
                paths.append(root / rel)
        out = root / "episodes" / f"E{ep:02d}" / "episode.mp4"
        meta = vid.assemble(out, paths)
        episode["assemble"] = str(out.relative_to(root))
        episode["assemble_meta"] = meta
        episode["status"] = "assembled"
        runlog.log(f"合集完成：第{ep}集 · {len(paths)} 片", kind="video")

    def retry_clip(
        self,
        novel_id: str,
        *,
        ep: int,
        clip_id: str,
        from_step: str = "storyboard",
    ) -> dict:
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            cl = self._find_clip(proj, ep, clip_id)
            if not cl:
                raise RuntimeError("找不到该片")
            order = ["storyboard", "image_review", "tts", "render", "clip_review"]
            if from_step not in order:
                raise RuntimeError("from_step 无效")
            # append steps to queue
            extra = [{"ep": ep, "clip": clip_id, "step": s} for s in order[order.index(from_step) :]]
            proj.setdefault("queue", []).extend(extra)
            cl["status"] = "requeued"
            proj["status"] = "queued"
            save_project(self._root(), proj)
            runlog.log(f"重跑入队：集{ep} 片{clip_id} 从 {from_step}", kind="video")
            return proj

    def export(self, novel_id: str) -> dict:
        proj = load_project(self._root(), novel_id)
        zpath = export_video_zip(self._root(), novel_id)
        return {"zip": str(zpath), "zip_name": zpath.name, "progress": progress_snapshot(proj)}

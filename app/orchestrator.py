"""Chief editor: routes panel actions to role agents + tools."""

from __future__ import annotations

from pathlib import Path

from app.agents.roles import AgentRoster
from app.llm import LocalLLM
from app.quality import chapter_body_chars, count_chars
from app.store import Store
from app.tools.kit import ToolKit

SKILLS_DIR = Path(__file__).resolve().parent / "skills"


class Orchestrator:
    name = "orchestrator"

    def __init__(self, store: Store) -> None:
        self.store = store
        self.tools = ToolKit(store)
        self.agents = AgentRoster(self.llm, self.tools)

    def llm(self, role: str = "write"):
        from app.bailian import RoutedLLM, task_for_role

        cfg = self.store.load_settings()
        write_model = cfg.get("model") or ""
        review_model = (cfg.get("review_model") or "").strip() or write_model
        # 任务路由角色（lightweight / complex / routing / flash / short_term）统一用写作模型参数做本地兜底
        base_role = "review" if role == "review" else "write"
        model = review_model if base_role == "review" else write_model
        local = LocalLLM(
            base_url=cfg["base_url"],
            api_key=cfg["api_key"],
            model=model,
            temperature=float(cfg["temperature"]),
            max_tokens=int(cfg["max_tokens"]),
        )
        # 本地为主；百炼仅做云兜底 / 轻量 / 审片 / 复杂总控聚合（见 app/bailian.py）
        return RoutedLLM(
            local,
            task=task_for_role(role),
            temperature=float(cfg["temperature"]),
            max_tokens=int(cfg["max_tokens"]),
        )

    def system_catalog(self) -> dict:
        skills = sorted(p.name for p in SKILLS_DIR.glob("*.md"))
        return {
            "orchestrator": self.name,
            "agents": self.agents.list_agents(),
            "tools": self.tools.catalog(),
            "skills": skills,
            "wired": True,
            "video": self._video_catalog(),
            "bailian": self._bailian_catalog(),
            "note": "面板按钮经主编调度到专职 Agent；短篇可进视频工作室（剧组流水线）。",
        }

    def _bailian_catalog(self) -> dict:
        """百炼免费额度目录摘要（密钥不展示）。仅云兜底/轻量/审片/少量视觉补充。"""
        try:
            from app import bailian

            snap = bailian.catalog_snapshot()
            return {
                "provider": snap.get("provider"),
                "main_force": snap.get("main_force"),
                "has_api_key": snap.get("has_api_key"),
                "chain": (snap.get("routing") or {}).get("chains") or {},
                "models": [
                    {
                        "id": m.get("id"),
                        "model": m.get("model"),
                        "type": m.get("type"),
                        "role": m.get("role"),
                        "enabled": m.get("enabled"),
                        "available": m.get("available"),
                        "reason": m.get("reason"),
                        "days_left": m.get("days_left"),
                        "quota": m.get("quota"),
                        "stop_when_exhausted": m.get("stop_when_exhausted"),
                    }
                    for m in (snap.get("models") or [])
                ],
                "alerts": (snap.get("alerts") or [])[-5:],
                "stats": snap.get("stats"),
            }
        except Exception as exc:  # noqa: BLE001
            return {"error": str(exc)[:160]}

    def _video_catalog(self) -> dict:
        from app.video.providers import provider_status

        status = provider_status()
        return {
            "pipeline": (
                "分析小说→提纯(保存规划)→集解析(大纲→主资产→原文切分)→人物定妆→场景入库→切片对镜"
                "→切片对镜(微观分镜·单镜4–8秒)→生成合成(首帧/TTS/H3·LTX/审片/合片)"
            ),
            "aspect": "configurable",
            "clip_sec_default": 6,
            "clip_sec_range": [4, 8],
            "eligible": "short_story | short_drama",
            "agents": [
                "script_extractor",
                "vision_translator",
                "shot_director",
                "video_crew",
                "chief_reviewer",
            ],
            "agent_modules": {
                "script_extractor": {"module": "模块一·前置与提纯", "stages": ["analyze_novel", "purify", "episode_parse"]},
                "vision_translator": {"module": "模块二·视觉资产建立", "stages": ["cast_characters", "scene_refs"]},
                "shot_director": {"module": "模块三·核心切片与对镜", "stages": ["analyze_episodes"]},
                "video_crew": {"module": "模块四·视频生成与成片", "stages": ["generate_images"]},
                "chief_reviewer": {"module": "模块四·视频生成与成片", "stages": ["generate_images"]},
            },
            "skills": [
                "novel_analysis.md",
                "script_characters.md",
                "script_worldbuilding.md",
                "episode_planning.md",
                "prompt_translation.md",
                "asset_management.md",
                "video_aesthetic.md",
                "shot_splitting.md",
                "asset_binding.md",
                "engine_dispatch.md",
                "audio_design.md",
                "render_queue.md",
                "video_camera.md",
                "quality_control.md",
                "timeline_merge.md",
            ],
            "retired_agents": [
                "video_director",
                "video_creative",
                "video_camera",
                "video_aesthetic",
                "video_review",
            ],
            "providers": status,
            "face_lock": "IP-Adapter / face_id hard gate",
            "voice_lock": "one_character_one_edge_tts_voice",
            "lip_sync": "reserved",
            "i2v": "ltx-unsloth (hard-fail, no Diffusers/Wan fallback)",
            "flow_steps": [
                "open",
                "confirm",
                "creative",
                "director_scenes",
                "locks_voice",
                "aesthetic",
                "camera",
                "queue_clip_loop",
                "assemble_episode",
                "export",
            ],
        }

    # --- chat / ideation ---
    def chat_agents(self) -> list[dict]:
        from app.agents.chat_agents import list_chat_agents

        return list_chat_agents()

    def chat_reply(
        self,
        chat_id: str,
        user_text: str,
        agent: str = "",
        novel_id: str = "",
        selection: dict | None = None,
    ) -> dict:
        return self.agents.ideation.reply(
            chat_id, user_text, agent=agent, novel_id=novel_id, selection=selection
        )

    def chat_reply_stream(
        self,
        chat_id: str,
        user_text: str,
        agent: str = "",
        novel_id: str = "",
        selection: dict | None = None,
    ):
        return self.agents.ideation.reply_stream(
            chat_id, user_text, agent=agent, novel_id=novel_id, selection=selection
        )

    def create_novel_from_chat(self, chat_id: str, *, format: str = "serial") -> dict:
        from app.formats import FORMAT_SHORT_DRAMA, normalize_format

        fmt = normalize_format(format)
        if fmt == FORMAT_SHORT_DRAMA:
            return self.agents.short_drama.create_novel_from_chat(chat_id, format=FORMAT_SHORT_DRAMA)
        return self.agents.ideation.create_novel_from_chat(chat_id, format=fmt)

    def analyze_idea(self, novel_id: str, note: str = "") -> dict:
        return self.agents.ideation.analyze_idea(novel_id, note=note or "")

    def set_title(self, novel_id: str, title: str) -> dict:
        return self.agents.ideation.set_title(novel_id, title)

    def rename_title_ai(self, novel_id: str, *, note: str = "", apply: bool = True) -> dict:
        return self.agents.ideation.rename_title_ai(novel_id, note=note, apply=apply)

    # --- planning stack ---
    def generate_architecture(self, novel_id: str) -> dict:
        return self.agents.architect.generate(novel_id)

    def sync_short_story_scale(self, novel_id: str, *, expand_chapters: bool = True) -> dict:
        """抬升已有短篇的全书目标/章数，公式：全书字数 = 章数 × 每章字数。"""
        from app.fanqie_rules import as_int, resolve_book_scale

        novel = self.tools.call("get_novel", novel_id=novel_id)
        meta = dict(novel.get("meta") or {})
        fmt = str(meta.get("format") or "").lower()
        if fmt not in {"short", "short_story", "短篇"}:
            return novel

        try:
            settings = self.store.load_settings() or {}
        except Exception:
            settings = {}
        scale = resolve_book_scale(
            chapters=as_int(meta.get("target_chapters"), 0)
            or as_int(meta.get("book_chapters"), 0),
            words_per_chapter=as_int(meta.get("words_per_chapter"), 0),
            target_words=as_int(meta.get("target_words"), 0),
            settings=settings,
            short=True,
        )
        target = int(scale["target_words"])
        need = max(4, int(scale["chapters"]))
        per = int(scale["words_per_chapter"])
        have = len(novel.get("chapters") or [])
        if have < 4:
            need = max(need, 4)
            target = need * per
        meta["format"] = "short_story"
        meta["target_words"] = target
        meta["target_chapters"] = need
        meta["book_chapters"] = need
        meta["words_per_chapter"] = per
        novel["meta"] = meta

        run = dict(novel.get("run") or {})
        done_now = sum(
            1
            for c in (novel.get("chapters") or [])
            if (c.get("text") or c.get("draft") or "").strip()
        )
        old_goal = as_int(run.get("goal_chapters"), 0)
        run["goal_chapters"] = need
        run["words_per_chapter"] = per
        run["words_goal"] = target
        run["done"] = min(done_now, run["goal_chapters"])
        if run.get("task") in {"", None}:
            run["task"] = "short_story"
        if have < need or old_goal != need:
            run["status"] = run.get("status") if run.get("status") == "running" else "idle"
            run["interrupted"] = False
            if run.get("status") != "running":
                run["error"] = ""
            run["message"] = (
                f"短篇目标已同步为约 {target} 字 / {need} 章"
                f"（{need}×{per}，现有 {have} 章，已写 {done_now} 章）。可点「按目标刷新分章」补大纲。"
            )
            if run.get("step") in {"short_done", "done"} and have < need:
                run["step"] = "short_plan"
        novel["run"] = run
        arch = dict(novel.get("architecture") or {})
        arch["target_words"] = target
        arch["chapter_count"] = need
        novel["architecture"] = arch
        ss = dict(novel.get("short_story") or {})
        ss["target_words"] = target
        ss["chapter_count"] = need
        ss["chapter_note"] = (
            f"短篇目标约 {target} 字，规划 {need} 章（{need}×{per}＝{target}）；不是一章写完全书。"
        )
        plan = list(ss.get("chapter_plan") or [])
        for item in plan:
            if isinstance(item, dict):
                item["approx_words"] = per
        ss["chapter_plan"] = plan
        novel["short_story"] = ss
        # 大纲 approx_words 与每章目标对齐
        chapters = list(novel.get("chapters") or [])
        for ch in chapters:
            outline = dict(ch.get("outline") or {})
            outline["approx_words"] = per
            ch["outline"] = outline
        novel["chapters"] = chapters
        self.tools.call("save_novel", novel=novel)

        if expand_chapters and have < need:
            novel = self.agents.short_story.expand_outlines(novel_id, count=need - have)
            novel = self.tools.call("get_novel", novel_id=novel_id)
            run = dict(novel.get("run") or {})
            meta = dict(novel.get("meta") or {})
            need2 = max(
                4,
                as_int(meta.get("target_chapters"), 0),
                len(novel.get("chapters") or []),
            )
            per2 = as_int(meta.get("words_per_chapter"), per) or per
            target2 = need2 * per2
            meta["target_chapters"] = need2
            meta["book_chapters"] = need2
            meta["target_words"] = target2
            meta["words_per_chapter"] = per2
            novel["meta"] = meta
            run["goal_chapters"] = need2
            run["words_per_chapter"] = per2
            run["words_goal"] = target2
            run["done"] = min(
                sum(
                    1
                    for c in (novel.get("chapters") or [])
                    if (c.get("text") or c.get("draft") or "").strip()
                ),
                need2,
            )
            run["message"] = (
                f"短篇目标已同步为约 {target2} 字 / {need2} 章（{need2}×{per2}＝{target2}）。"
            )
            novel["run"] = run
            ss = dict(novel.get("short_story") or {})
            ss["target_words"] = target2
            ss["chapter_count"] = need2
            ss["chapter_note"] = (
                f"短篇目标约 {target2} 字，规划 {need2} 章（{need2}×{per2}＝{target2}）；不是一章写完全书。"
            )
            for item in list(ss.get("chapter_plan") or []):
                if isinstance(item, dict):
                    item["approx_words"] = per2
            novel["short_story"] = ss
            novel = self.tools.call("save_novel", novel=novel)
        return novel

    def plan_short_story(self, novel_id: str) -> dict:
        """刷新短篇设定/分章，并抬升目标与 run.goal。"""
        self.sync_short_story_scale(novel_id, expand_chapters=True)
        novel = self.agents.short_story.plan(novel_id)
        # plan 后再同步一次 goal（以实际 chapters 为准）
        return self.sync_short_story_scale(novel_id, expand_chapters=True)

    def generate_volume(self, novel_id: str) -> dict:
        return self.agents.planner.volume(novel_id, self.agents.architect)

    def generate_arc(self, novel_id: str) -> dict:
        return self.agents.planner.arc(novel_id)

    def generate_outlines(self, novel_id: str, count: int = 3) -> dict:
        novel = self.tools.call("get_novel", novel_id=novel_id)
        fmt = str((novel.get("meta") or {}).get("format") or "").lower()
        if fmt in {"short", "short_story", "短篇"}:
            # 短篇无分卷：按全书目标继续扩章细纲
            return self.agents.short_story.expand_outlines(novel_id, count)
        return self.agents.planner.outlines(novel_id, count)

    # --- chapter loop ---
    def draft_chapter(self, novel_id: str, number: int) -> dict:
        return self.agents.writer.draft(novel_id, number)

    def review_chapter(self, novel_id: str, number: int) -> dict:
        return self.agents.reviewer.review(novel_id, number)

    def revise_chapter(self, novel_id: str, number: int, note: str = "") -> dict:
        return self.agents.writer.revise(novel_id, number, note)

    def commit_chapter(self, novel_id: str, number: int) -> dict:
        return self.agents.memory.commit(novel_id, number)

    def unlock_chapter(self, novel_id: str, number: int) -> dict:
        return self.agents.memory.unlock(novel_id, number)

    @staticmethod
    def _expand_note_from_review(review: dict | None, length: dict | None, *, author_note: str = "") -> str:
        """Feed review/length failures back to Writer as concrete rewrite instructions."""
        bits: list[str] = []
        if (author_note or "").strip():
            bits.append(author_note.strip())
        length = length or {}
        if not length.get("ok"):
            bits.append(length.get("expand_note") or "章长不足，请补写到目标70%以上。")
        review = review if isinstance(review, dict) else {}
        if not review.get("pass"):
            issues = [i for i in (review.get("issues") or []) if isinstance(i, dict)]
            if issues:
                bits.append("审校未通过，请按下列意见补写/重写（不是只润色）：")
                for issue in issues[:6]:
                    typ = issue.get("type") or "问题"
                    detail = issue.get("detail") or ""
                    sug = issue.get("suggestion") or ""
                    bits.append(f"- [{typ}] {detail}" + (f" → {sug}" if sug else ""))
            else:
                bits.append("审校未通过，请补写/重写并保持目标字数。")
        return "\n".join(bits) if bits else "按审校意见补写/重写，保持目标字数。"

    def iterate_chapter(
        self,
        novel_id: str,
        number: int,
        note: str = "",
        rounds: int = 3,
        *,
        parent_task: str | None = None,
    ) -> dict:
        """带建议重写：有 note 必须先喂 Writer 再生成；再审→按 issues 补写。无 note 最多改写 1 轮。
        parent_task：嵌套在全书重写等任务中时，不把 run.task 改成 iterate，也不置 idle。"""
        from app import runlog
        from app.quality import chapter_length_report

        packed = self.tools.call("get_chapter", novel_id=novel_id, number=number)
        chapter = packed["chapter"]
        if not (chapter.get("text") or chapter.get("draft")):
            self.draft_chapter(novel_id, number)

        author = (note or "").strip()
        # 无建议：只允许 1 轮改写（等同「只改写一轮」上限）；有建议：多轮迭代
        if author:
            rounds = max(2, min(int(rounds or 4), 5))
        else:
            rounds = 1
        keep_task = (parent_task or "iterate").strip() or "iterate"
        nested = bool(parent_task)
        self._set_run(
            novel_id,
            status="running",
            task=keep_task,
            step="iterate" if not nested else f"{keep_task}_ch_{number}",
            current_chapter=number,
            error="",
            message=(
                f"按建议重写第{number}章 → 再审（最多{rounds}轮）"
                if author
                else f"无建议·第{number}章最多改写1轮"
            ),
            event=f"开始重写第{number}章" + (f"：{author[:60]}" if author else "（无建议）"),
            live={"phase": "iterate", "detail": f"第{number}章重写启动", "number": number},
            note=author,
        )

        # 过短草稿先自动扩到 floor（字数只计 text/draft 正文）
        packed = self.tools.call("get_chapter", novel_id=novel_id, number=number)
        chapter = packed["chapter"]
        novel = packed["novel"]
        length0 = chapter_length_report(novel, chapter)
        if not length0.get("ok") and not author:
            runlog.log(
                f"第{number}章正文约{length0.get('chars')}字 < 下限{length0.get('floor')}，先自动扩写",
                kind="system",
                chapter=number,
            )
            self.agents.writer.ensure_min_length(novel_id, number, max_rounds=2)

        applied_author_note = False
        # ★ 有建议：强制先 Writer 按 note 重写，禁止「只审查不写」
        if author:
            force_note = (
                "【作者强制重写要求——必须落实到正文，禁止只润色/只审查】\n"
                f"{author}\n"
                "请据此重写完整本章正文；保留已成立情节，把建议写成可见改动。"
            )
            runlog.log(f"第{number}章按作者建议强制重写：{author[:120]}", kind="system", chapter=number)
            self._set_run(
                novel_id,
                step="iterate",
                message=f"第{number}章按建议重写中…",
                live={
                    "phase": "iterate",
                    "detail": f"Writer 按建议重写第{number}章",
                    "number": number,
                },
            )
            self.revise_chapter(novel_id, number, force_note)
            applied_author_note = True

        # 再审一轮，拿到 issues
        self.review_chapter(novel_id, number)
        passed = False
        last_review: dict = {}
        last_length: dict = {}

        for attempt in range(rounds):
            packed = self.tools.call("get_chapter", novel_id=novel_id, number=number)
            chapter = packed["chapter"]
            novel = packed["novel"]
            last_review = chapter.get("review") if isinstance(chapter.get("review"), dict) else {}
            last_length = chapter_length_report(novel, chapter)
            passed = bool(last_review.get("pass")) and bool(last_length.get("ok"))

            if passed:
                # 有建议且本轮尚未喂过 Writer（理论上已强制喂过）→ 结束
                runlog.log(
                    f"第{number}章重写通过（第{attempt + 1}轮检查）"
                    + (f" · 已落实建议" if applied_author_note else ""),
                    kind="review",
                    chapter=number,
                )
                break

            # 无建议且已用完 1 轮改写额度：不再循环
            if not author and attempt >= 0 and applied_author_note:
                break

            expand = self._expand_note_from_review(
                last_review,
                last_length,
                author_note=author if author else "",
            )
            if not author:
                # 无建议：审查未过时允许补写 1 轮
                applied_author_note = True
            n_issues = len(last_review.get("issues") or [])
            runlog.log(
                f"第{number}章审校未过（issues={n_issues}，字数"
                f"{last_length.get('chars')}/{last_length.get('target')}）"
                f" → Writer 重写（{attempt + 1}/{rounds}）"
                + (f" · 建议：{author[:80]}" if author else ""),
                kind="review",
                chapter=number,
            )
            for issue in (last_review.get("issues") or [])[:8]:
                if isinstance(issue, dict):
                    runlog.log(
                        f"│ {issue.get('type')}: {issue.get('detail') or ''} → {issue.get('suggestion') or ''}",
                        kind="review",
                        chapter=number,
                    )
            self._set_run(
                novel_id,
                step="iterate",
                message=f"第{number}章按意见重写中（{attempt + 1}/{rounds}）",
                live={
                    "phase": "iterate",
                    "detail": f"Writer 重写第{number}章（{attempt + 1}/{rounds}）",
                    "number": number,
                },
            )
            self.revise_chapter(novel_id, number, expand)
            self.review_chapter(novel_id, number)
        else:
            # for 正常耗尽未 break
            packed = self.tools.call("get_chapter", novel_id=novel_id, number=number)
            chapter = packed["chapter"]
            novel = packed["novel"]
            last_review = chapter.get("review") if isinstance(chapter.get("review"), dict) else {}
            last_length = chapter_length_report(novel, chapter)
            passed = bool(last_review.get("pass")) and bool(last_length.get("ok"))

        # 以循环结束后的审查结果为准（若 break 于通过，沿用该次审查，不再额外终审翻盘）
        packed = self.tools.call("get_chapter", novel_id=novel_id, number=number)
        chapter = packed["chapter"]
        novel = packed["novel"]
        last_review = chapter.get("review") if isinstance(chapter.get("review"), dict) else last_review
        last_length = chapter_length_report(novel, chapter)
        passed = bool(last_review.get("pass")) and bool(last_length.get("ok"))

        if passed:
            if nested:
                self._set_run(
                    novel_id,
                    status="running",
                    task=keep_task,
                    step=f"{keep_task}_ch_{number}_done",
                    current_chapter=number,
                    error="",
                    message=f"第{number}章重写完成 · 审查通过",
                    event=f"第{number}章重写通过",
                    live={
                        "phase": "iterate_done",
                        "detail": f"第{number}章审查通过",
                        "number": number,
                    },
                )
            else:
                self._set_run(
                    novel_id,
                    status="idle",
                    task="iterate",
                    step="iterate_done",
                    current_chapter=number,
                    error="",
                    message=f"第{number}章迭代完成 · 审查通过",
                    event=f"第{number}章迭代通过",
                    live={
                        "phase": "iterate_done",
                        "detail": f"第{number}章审查通过",
                        "number": number,
                    },
                )
        else:
            issues = [
                f"{i.get('type')}:{i.get('detail')}"
                for i in (last_review.get("issues") or [])[:3]
                if isinstance(i, dict)
            ]
            tip = "；".join(issues) if issues else (last_length.get("reason") or "仍有问题")
            msg = (
                f"第{number}章迭代{rounds}轮后仍未通过审查：{tip}。"
                f"可再点「重写」并附建议继续，或「只改写一轮」。"
            )
            runlog.log(f"⚠ {msg}", kind="review", chapter=number)
            if nested:
                self._set_run(
                    novel_id,
                    status="running",
                    task=keep_task,
                    step=f"{keep_task}_ch_{number}_soft",
                    current_chapter=number,
                    error="",
                    soft_error=msg,
                    message=msg,
                    event=msg,
                    live={
                        "phase": "iterate",
                        "detail": msg,
                        "number": number,
                    },
                )
            else:
                self._set_run(
                    novel_id,
                    status="idle",
                    task="iterate",
                    step="iterate_failed",
                    current_chapter=number,
                    error="",
                    soft_error=msg,
                    message=msg,
                    event=msg,
                    live={
                        "phase": "iterate",
                        "detail": msg,
                        "number": number,
                    },
                )
        return self.tools.call("get_novel", novel_id=novel_id)
    @staticmethod
    def _run_message(fields: dict, prev: dict) -> str:
        step = str(fields.get("step") or prev.get("step") or "")
        chapter = fields.get("current_chapter", prev.get("current_chapter"))
        done = fields.get("done", prev.get("done"))
        goal = fields.get("goal_chapters", prev.get("goal_chapters"))
        task = str(fields.get("task") or prev.get("task") or "")
        status = str(fields.get("status") or prev.get("status") or "")
        labels = {
            "select": "挑选下一章",
            "outline": "生成细纲",
            "draft": "起草正文",
            "iterate": "审查改写",
            "commit": "定稿入库",
            "done": "本章完成",
            "idea": "分析创意",
            "architecture": "生成架构",
            "volume": "规划分卷",
            "arc": "规划故事弧",
            "batch_start": "开始连写",
            "batch_done": "连写完成",
            "resume": "从断点续写",
            "book_start": "开始一键写书",
            "book_resume": "续写全书",
            "book_done": "全书目标已达成",
            "review_start": "开始批量审查",
            "review_done": "批量审查完成",
            "short_start": "开始写短篇",
            "short_plan": "规划短篇分章",
            "short_draft": "分章写正文",
            "short_review": "整篇审校",
            "short_revise": "按审校意见重写",
            "short_commit": "逐章定稿",
            "short_done": "短篇完成",
        }
        if step.startswith("write_"):
            msg = f"正在写第{step.split('_', 1)[1]}章"
        elif step.startswith("chapter_"):
            msg = f"连写第{step.split('_', 1)[1]}章"
        elif step.startswith("checkpoint_"):
            msg = f"已完成检查点 {step.split('_', 1)[1]}"
        else:
            msg = labels.get(step, step or "待命")
        # 短篇的审校/定稿是整篇一起处理的，还印「第1章」会让人以为卡在第 1 章。
        whole_book_step = step in {"short_review", "short_revise", "short_commit"}
        if chapter is not None and "第" not in msg and not whole_book_step:
            msg = f"{msg} · 第{chapter}章"
        if done is not None and goal is not None and not whole_book_step:
            msg = f"{msg} · 进度 {done}/{goal}"
        if task == "write_book" and status == "running" and "全书" not in msg:
            msg = f"全书任务 · {msg}"
        if status == "error":
            err = fields.get("error") or prev.get("error") or "出错"
            msg = f"失败：{err}"
        return msg

    def _push_event(self, run: dict, text: str, *, chapter: int | None = None, step: str = "") -> None:
        from datetime import datetime, timezone

        from app import runlog

        events = list(run.get("events") or [])
        events.append(
            {
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "text": text,
                "chapter": chapter,
                "step": step,
            }
        )
        run["events"] = events[-80:]
        runlog.log(text, kind="step", step=step or "", chapter=chapter)

    def _live_from_chapter(self, chapter: dict | None, *, phase: str, detail: str = "") -> dict:
        chapter = chapter or {}
        outline = chapter.get("outline") or {}
        text = chapter.get("text") or chapter.get("draft") or ""
        return {
            "phase": phase,
            "detail": detail,
            "number": chapter.get("number"),
            "title": chapter.get("title") or "",
            "status": chapter.get("status") or "",
            "beats": (outline.get("beats") or [])[:4],
            "why_new": outline.get("why_new") or "",
            "summary": chapter.get("summary") or "",
            "plan_next": chapter.get("plan_next") or "",
            "text_preview": text[:1600],
            "text_chars": count_chars(text),
            "review_pass": (chapter.get("review") or {}).get("pass")
            if isinstance(chapter.get("review"), dict)
            else None,
        }

    def _set_run(self, novel_id: str, **fields) -> dict:
        from datetime import datetime, timezone

        novel = self.tools.call("get_novel", novel_id=novel_id)
        run = dict(novel.get("run") or {})
        event_text = fields.pop("event", None)
        if "message" not in fields:
            fields["message"] = self._run_message(fields, run)
        run.update(fields)
        if event_text:
            self._push_event(
                run,
                str(event_text),
                chapter=fields.get("current_chapter", run.get("current_chapter")),
                step=str(fields.get("step") or run.get("step") or ""),
            )
        elif fields.get("message") and fields.get("message") != run.get("message"):
            self._push_event(
                run,
                str(fields["message"]),
                chapter=fields.get("current_chapter", run.get("current_chapter")),
                step=str(fields.get("step") or run.get("step") or ""),
            )
        run["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        novel["run"] = run
        return self.tools.call("save_novel", novel=novel)

    def _sync_live(
        self,
        novel_id: str,
        *,
        phase: str,
        detail: str = "",
        number: int | None = None,
        clear_chapter: bool = False,
        **extra,
    ) -> dict:
        novel = self.tools.call("get_novel", novel_id=novel_id)
        # Strip keys we set explicitly so callers cannot double-pass them.
        for key in ("current_chapter", "step", "live", "outputs", "event", "message"):
            extra.pop(key, None)
        if clear_chapter:
            current_chapter = None
        elif number is not None:
            current_chapter = number
        else:
            current_chapter = (novel.get("run") or {}).get("current_chapter")

        chapter = None
        if current_chapter is not None:
            chapter = next(
                (ch for ch in novel.get("chapters") or [] if ch.get("number") == current_chapter),
                None,
            )
        live = self._live_from_chapter(chapter, phase=phase, detail=detail)
        outputs = list((novel.get("run") or {}).get("outputs") or [])
        if phase == "committed" and chapter:
            entry = {
                "number": chapter.get("number"),
                "title": chapter.get("title") or "",
                "summary": chapter.get("summary") or "",
                "preview": (chapter.get("text") or "")[:500],
                "chars": count_chars(chapter.get("text") or ""),
            }
            outputs = [o for o in outputs if o.get("number") != entry["number"]]
            outputs.append(entry)
            outputs = outputs[-12:]
        return self._set_run(
            novel_id,
            current_chapter=current_chapter,
            step=phase,
            live=live,
            outputs=outputs,
            event=detail or live.get("detail") or phase,
            message=detail
            or self._run_message(
                {"step": phase, "current_chapter": current_chapter}, novel.get("run") or {}
            ),
            **extra,
        )

    def auto_next_chapter(
        self,
        novel_id: str,
        *,
        note: str = "",
        auto_commit: bool = False,
        outline_count: int = 1,
        settle: bool = True,
    ) -> dict:
        from app.jobctl import CONTROL, SkipChapter, StopJob

        novel = self.tools.call("get_novel", novel_id=novel_id)
        if not novel.get("architecture"):
            raise RuntimeError("先生成架构。")
        if not novel.get("volumes"):
            raise RuntimeError("先生成分卷。")
        if not novel.get("arcs"):
            self.generate_arc(novel_id)
            novel = self.tools.call("get_novel", novel_id=novel_id)

        self._set_run(
            novel_id,
            status="running",
            step="select",
            note=note,
            auto_commit=auto_commit,
            error="",
        )

        try:
            CONTROL.checkpoint(novel_id)
            # One chapter at a time: drop unused future outlines so planning sees latest commits.
            def _pending(chapters):
                rows = [
                    ch
                    for ch in chapters
                    if ch.get("status") != "committed"
                    and ((ch.get("outline") or {}).get("beats") or ch.get("title"))
                ]
                rows.sort(key=lambda ch: ch["number"])
                return rows

            novel = self.tools.call("prune_future_outlines", novel_id=novel_id, keep_next=True)
            pending = _pending(novel["chapters"])
            if pending:
                target = pending[0]
                next_number = target["number"]
                self._sync_live(
                    novel_id,
                    phase="select",
                    detail=f"选用已有细纲：第{next_number}章《{target.get('title') or ''}》",
                    number=next_number,
                    status="running",
                )
            else:
                self._sync_live(
                    novel_id,
                    phase="outline",
                    detail="正在根据前文摘要生成下一章细纲…",
                    clear_chapter=True,
                    status="running",
                )
                # Always plan exactly the next chapter after the latest committed state.
                self.generate_outlines(novel_id, 1)
                novel = self.tools.call("get_novel", novel_id=novel_id)
                pending = _pending(novel["chapters"])
                if not pending:
                    raise RuntimeError("细纲生成失败。")
                target = pending[0]
                next_number = target["number"]
                self._sync_live(
                    novel_id,
                    phase="outline_done",
                    detail=f"细纲已出：第{next_number}章《{target.get('title') or ''}》",
                    number=next_number,
                    status="running",
                )

            CONTROL.checkpoint(novel_id)
            # Quality gate on selected outline vs recent digests
            from app.prompts import recent_digests
            from app.quality import outline_repetition_report
            from app import runlog as _runlog

            report = outline_repetition_report(target, recent_digests(novel, 8))
            if report.get("repeat"):
                _runlog.log(f"硬闸：已有细纲撞车，丢弃并重规划。{report.get('reason')}", kind="review")
                self.tools.call("prune_future_outlines", novel_id=novel_id, keep_next=False)
                self.generate_outlines(novel_id, 1)
                novel = self.tools.call("get_novel", novel_id=novel_id)
                pending = _pending(novel["chapters"])
                if not pending:
                    raise RuntimeError("细纲重规划失败。")
                target = pending[0]
                next_number = target["number"]

            self._sync_live(
                novel_id,
                phase="draft",
                detail=f"正在起草第{next_number}章正文（参考前文，防重复）…",
                number=next_number,
                status="running",
            )
            CONTROL.checkpoint(novel_id)
            if not (target.get("text") or target.get("draft")):
                self.draft_chapter(novel_id, next_number)
            drafted = self.tools.call("get_novel", novel_id=novel_id)
            drafted_ch = next(
                (ch for ch in drafted.get("chapters") or [] if ch.get("number") == next_number),
                {},
            )
            from app import runlog

            runlog.log_block(
                f"【草稿】第{next_number}章《{drafted_ch.get('title') or ''}》",
                drafted_ch.get("text") or drafted_ch.get("draft") or "",
                kind="output",
                step="draft_done",
                chapter=next_number,
                limit=80,
            )
            beats = (drafted_ch.get("outline") or {}).get("beats") or []
            if beats:
                runlog.log_block(
                    f"【细纲】第{next_number}章",
                    "\n".join(f"- {b}" for b in beats),
                    kind="plan",
                    step="outline",
                    chapter=next_number,
                    limit=20,
                )
            self._sync_live(
                novel_id,
                phase="draft_done",
                detail=f"第{next_number}章草稿已写入，进入审校",
                number=next_number,
                status="running",
            )

            CONTROL.checkpoint(novel_id)
            self._sync_live(
                novel_id,
                phase="iterate",
                detail=f"正在审校/改写第{next_number}章…",
                number=next_number,
                status="running",
            )
            self.iterate_chapter(novel_id, next_number, note=note, rounds=4)
            revised = self.tools.call("get_novel", novel_id=novel_id)
            revised_ch = next(
                (ch for ch in revised.get("chapters") or [] if ch.get("number") == next_number),
                {},
            )
            from app.quality import chapter_length_report

            # review fail → feed reasons to Writer → re-review; never kill write_book.
            extra_rounds = 3
            for attempt in range(extra_rounds + 1):
                review = revised_ch.get("review") if isinstance(revised_ch.get("review"), dict) else {}
                length = chapter_length_report(revised, revised_ch)
                if review or not length.get("ok"):
                    runlog.log(
                        f"【审校】pass={review.get('pass')} issues={len(review.get('issues') or [])}"
                        f" · 字数{length.get('chars')}/{length.get('target')}（下限{length.get('floor')}）"
                        + (f" · 补写轮{attempt}" if attempt else ""),
                        kind="review",
                        step="iterate",
                        chapter=next_number,
                    )
                    for issue in (review.get("issues") or [])[:8]:
                        runlog.log(
                            f"│ {issue.get('type')}: {issue.get('detail') or ''} → {issue.get('suggestion') or ''}",
                            kind="review",
                            step="iterate",
                            chapter=next_number,
                        )
                if length.get("ok") and review.get("pass"):
                    break
                if attempt >= extra_rounds:
                    # Soft-skip under batch/write_book; single-chapter settle still reports error.
                    msg = (
                        length.get("reason")
                        or "审校多次未通过，本章先跳过，全书继续。"
                    )
                    if not settle:
                        runlog.log(f"⚠ {msg}", kind="review", chapter=next_number)
                        try:
                            self.tools.call("prune_future_outlines", novel_id=novel_id, keep_next=False)
                        except Exception:
                            pass
                        return self._set_run(
                            novel_id,
                            status="running",
                            step="skipped",
                            error="",
                            soft_error=msg,
                            current_chapter=next_number,
                            message=f"第{next_number}章审校未过已跳过，继续下一章",
                            event=f"第{next_number}章审校未过已跳过：{msg}",
                            live={
                                "phase": "iterate",
                                "detail": f"第{next_number}章审校未过，已跳过继续全书",
                                "number": next_number,
                            },
                        )
                    raise RuntimeError(msg)
                expand = self._expand_note_from_review(review, length)
                self._sync_live(
                    novel_id,
                    phase="iterate",
                    detail=f"审校未过，正在按意见补写第{next_number}章（第{attempt + 1}次）…",
                    number=next_number,
                    status="running",
                )
                runlog.log(
                    f"↩ 审校未过 → 写作补写/重写（第{attempt + 1}/{extra_rounds}次）",
                    kind="review",
                    chapter=next_number,
                )
                self.revise_chapter(novel_id, next_number, expand)
                self.review_chapter(novel_id, next_number)
                revised = self.tools.call("get_novel", novel_id=novel_id)
                revised_ch = next(
                    (ch for ch in revised.get("chapters") or [] if ch.get("number") == next_number),
                    {},
                )

            review = revised_ch.get("review") if isinstance(revised_ch.get("review"), dict) else {}
            length = chapter_length_report(revised, revised_ch)
            runlog.log_block(
                f"【改写后】第{next_number}章《{revised_ch.get('title') or ''}》",
                revised_ch.get("text") or revised_ch.get("draft") or "",
                kind="output",
                step="iterate_done",
                chapter=next_number,
                limit=80,
            )
            self._sync_live(
                novel_id,
                phase="iterate_done",
                detail=f"第{next_number}章审校通过 · {length.get('chars')}/{length.get('target')}字",
                number=next_number,
                status="running",
            )

            if auto_commit:
                CONTROL.checkpoint(novel_id)
                self._sync_live(
                    novel_id,
                    phase="commit",
                    detail=f"正在定稿第{next_number}章并更新记忆交接…",
                    number=next_number,
                    status="running",
                )
                self.commit_chapter(novel_id, next_number)
                # After commit, clear any leftover ahead outlines for next loop.
                self.tools.call("prune_future_outlines", novel_id=novel_id, keep_next=False)
                committed_novel = self.tools.call("get_novel", novel_id=novel_id)
                committed_ch = next(
                    (
                        ch
                        for ch in committed_novel.get("chapters") or []
                        if ch.get("number") == next_number
                    ),
                    {},
                )
                runlog.log(
                    f"【定稿】第{next_number}章《{committed_ch.get('title') or ''}》摘要：{committed_ch.get('summary') or ''}",
                    kind="commit",
                    step="committed",
                    chapter=next_number,
                )
                handoff = committed_ch.get("handoff") if isinstance(committed_ch.get("handoff"), dict) else {}
                if handoff:
                    runlog.log(
                        f"│ 下一章必须：{handoff.get('next_must_do') or ''}",
                        kind="commit",
                        step="committed",
                        chapter=next_number,
                    )
                    runlog.log(
                        f"│ 未决：{handoff.get('open_question') or ''}",
                        kind="commit",
                        step="committed",
                        chapter=next_number,
                    )
                self._sync_live(
                    novel_id,
                    phase="committed",
                    detail=f"第{next_number}章已定稿",
                    number=next_number,
                    status="running",
                )

            # When nested under auto_run/write_book, keep status=running so the
            # progress poller does not think the whole job finished mid-batch.
            final_status = "idle" if settle else "running"
            self._sync_live(
                novel_id,
                phase="done",
                detail=f"第{next_number}章流程结束",
                number=next_number,
                status=final_status,
                last_finished=next_number,
                event=f"本章完成：第{next_number}章",
            )
            return self.tools.call("get_novel", novel_id=novel_id)
        except SkipChapter as exc:
            from app import runlog

            runlog.log(f"⏭ 跳过当前章：{exc}", kind="system")
            novel = self.tools.call("get_novel", novel_id=novel_id)
            # drop unfinished non-committed chapter so next loop replans
            self.tools.call("prune_future_outlines", novel_id=novel_id, keep_next=False)
            final_status = "idle" if settle else "running"
            return self._set_run(
                novel_id,
                status=final_status,
                step="skipped",
                error="",
                message=f"已跳过一章：{exc}",
                event=f"已跳过一章：{exc}",
            )
        except StopJob as exc:
            from app import runlog

            runlog.log(f"■ 用户停止：{exc}", kind="system")
            return self._set_run(
                novel_id,
                status="idle",
                step="stopped",
                error="",
                message=str(exc),
                event=str(exc),
            )
        except Exception as exc:
            from app import runlog
            from app.agents.base import _short_model_error

            short = _short_model_error(str(exc), limit=180)
            recoverable = any(
                key in short
                for key in (
                    "可解析的 JSON",
                    "JSON",
                    "截断",
                    "模型没有返回",
                    "模型未返回",
                    "JSONDecodeError",
                    "审校未通过",
                    "审校多次未通过",
                    "章长不足",
                    "不得定稿",
                )
            )
            # Nested under write_book/auto_run: soft-skip so the whole book does not die.
            if not settle and recoverable:
                runlog.log(f"⚠ 本章生成失败，跳过并续写下一章：{short}", kind="error")
                try:
                    self.tools.call("prune_future_outlines", novel_id=novel_id, keep_next=False)
                except Exception:
                    pass
                return self._set_run(
                    novel_id,
                    status="running",
                    step="skipped",
                    error="",
                    soft_error=short,
                    message=f"本章失败已跳过：{short}",
                    event=f"本章失败已跳过：{short}",
                )
            self._set_run(novel_id, status="error", error=short, event=f"失败：{short}")
            raise RuntimeError(short) from exc

    def auto_run(
        self,
        novel_id: str,
        *,
        count: int = 3,
        note: str = "",
        auto_commit: bool = True,
        outline_count: int = 1,
        resume: bool = False,
    ) -> dict:
        """Write multiple chapters with per-chapter checkpoints; resume keeps finished list."""
        novel = self.tools.call("get_novel", novel_id=novel_id)
        run = novel.get("run") or {}
        finished: list = []
        if resume:
            finished = list(run.get("finished_chapters") or [])
            from app.fanqie_rules import as_int

            goal = as_int(run.get("goal_chapters"), 0) or as_int(count, 1) or 1
            already = int(run.get("done") or len(finished))
            remaining = max(0, goal - already)
            if remaining <= 0:
                return self._set_run(
                    novel_id,
                    status="idle",
                    step="batch_done",
                    done=already,
                    goal_chapters=goal,
                    finished_chapters=finished,
                    error="",
                )
            count = remaining
            note = note if note.strip() else (run.get("note") or "")
            if "auto_commit" in run:
                auto_commit = bool(run.get("auto_commit"))
            goal_chapters = goal
            base_done = already
        else:
            count = max(1, min(int(count), 10))
            goal_chapters = count
            base_done = 0

        count = max(1, min(int(count), 10))
        from app.jobctl import CONTROL, StopJob
        from app import runlog

        CONTROL.reset(novel_id)
        try:
            self.store.snapshot_novel(novel_id, label="before-autorun")
            runlog.log("已创建写前快照 before-autorun", kind="system")
        except Exception as exc:
            runlog.log(f"快照失败（继续写）：{exc}", kind="error")
        self._set_run(
            novel_id,
            status="running",
            task="auto_run",
            goal_chapters=goal_chapters,
            done=base_done,
            note=note,
            auto_commit=auto_commit,
            error="",
            finished_chapters=list(finished),
            step="resume" if resume else "batch_start",
            message=f"连写启动 · {base_done}/{goal_chapters}",
            event=f"连写启动 · 目标 {goal_chapters} 章",
            events=[],
            live={"phase": "batch_start", "detail": f"连写启动 · {base_done}/{goal_chapters}"},
            outputs=[],
        )
        try:
            wrote = 0
            soft_fails = 0
            for i in range(count):
                CONTROL.checkpoint(novel_id)
                self._set_run(
                    novel_id,
                    status="running",
                    done=base_done + wrote,
                    goal_chapters=goal_chapters,
                    step=f"chapter_{base_done + wrote + 1}",
                    finished_chapters=finished,
                )
                novel = self.auto_next_chapter(
                    novel_id,
                    note=note,
                    auto_commit=auto_commit,
                    outline_count=1,
                    settle=False,
                )
                step = (novel.get("run") or {}).get("step")
                if step == "stopped":
                    break
                if step == "skipped":
                    soft_fails += 1
                    if soft_fails >= 5:
                        from app.agents.base import _short_model_error

                        soft = _short_model_error(
                            str((novel.get("run") or {}).get("soft_error") or "连续多章失败"),
                            limit=160,
                        )
                        return self._set_run(
                            novel_id,
                            status="error",
                            task="auto_run",
                            step="chapter_fail_streak",
                            done=base_done + wrote,
                            goal_chapters=goal_chapters,
                            finished_chapters=finished,
                            error=f"连续{soft_fails}章失败（可续写）。最近：{soft}",
                            message=f"连写暂停：连续{soft_fails}章失败",
                        )
                    continue
                soft_fails = 0
                last = (novel.get("run") or {}).get("last_finished")
                if last is not None and last not in finished:
                    finished.append(last)
                    wrote += 1
                self._set_run(
                    novel_id,
                    status="running",
                    task="auto_run",
                    done=base_done + wrote,
                    goal_chapters=goal_chapters,
                    finished_chapters=list(finished),
                    step=f"checkpoint_{base_done + wrote}",
                    event=f"检查点 {base_done + wrote}/{goal_chapters}",
                )
            return self._set_run(
                novel_id,
                status="idle",
                step="batch_done",
                done=base_done + wrote,
                goal_chapters=goal_chapters,
                finished_chapters=finished,
                error="",
                message=f"连写结束 · {base_done + wrote}/{goal_chapters}",
            )
        except StopJob as exc:
            return self._set_run(
                novel_id,
                status="idle",
                step="stopped",
                done=base_done + len(finished),
                goal_chapters=goal_chapters,
                finished_chapters=finished,
                error="",
                message=str(exc),
                event=str(exc),
            )
        except Exception as exc:
            self._set_run(
                novel_id,
                status="error",
                error=str(exc),
                done=len(finished),
                goal_chapters=goal_chapters,
                finished_chapters=finished,
            )
            raise

    def _active_arc(self, novel: dict) -> dict | None:
        arcs = novel.get("arcs") or []
        return next((a for a in reversed(arcs) if a.get("status") == "active"), arcs[-1] if arcs else None)

    def _ensure_book_plan(self, novel_id: str) -> dict:
        """Make sure architecture → volume → arc exist, and roll arc/volume when due."""
        novel = self.tools.call("get_novel", novel_id=novel_id)
        if not novel.get("idea"):
            try:
                self._set_run(novel_id, step="idea")
                self.analyze_idea(novel_id)
            except Exception:
                pass
            novel = self.tools.call("get_novel", novel_id=novel_id)

        if not novel.get("architecture"):
            self._set_run(novel_id, step="architecture")
            self.generate_architecture(novel_id)
            novel = self.tools.call("get_novel", novel_id=novel_id)

        if not novel.get("volumes"):
            self._set_run(novel_id, step="volume")
            self.generate_volume(novel_id)
            novel = self.tools.call("get_novel", novel_id=novel_id)

        if not novel.get("arcs"):
            self._set_run(novel_id, step="arc")
            self.generate_arc(novel_id)
            novel = self.tools.call("get_novel", novel_id=novel_id)

        active = self._active_arc(novel)
        if active:
            est = max(3, int(active.get("estimated_chapters") or 5))
            arc_done = sum(
                1
                for ch in novel.get("chapters") or []
                if ch.get("arc_index") == active.get("index") and ch.get("status") == "committed"
            )
            if arc_done >= est:
                done_arcs = sum(1 for a in novel.get("arcs") or [] if a.get("status") == "done")
                # roughly a new volume every three finished arcs
                if done_arcs > 0 and done_arcs % 3 == 0:
                    self._set_run(novel_id, step="volume")
                    try:
                        self.generate_volume(novel_id)
                    except Exception:
                        pass
                self._set_run(novel_id, step="arc")
                self.generate_arc(novel_id)
                novel = self.tools.call("get_novel", novel_id=novel_id)
        return novel

    def write_book(
        self,
        novel_id: str,
        *,
        target_chapters: int = 20,
        note: str = "",
        auto_commit: bool = True,
        outline_count: int = 3,
        resume: bool = False,
    ) -> dict:
        """One-click: plan as needed, then write/commit until target chapter count."""
        from app.fanqie_rules import as_int

        target_chapters = max(1, min(as_int(target_chapters, 20), 5000))
        novel = self.tools.call("get_novel", novel_id=novel_id)
        run = novel.get("run") or {}
        finished: list = list(run.get("finished_chapters") or []) if resume else []

        committed = sum(1 for ch in novel.get("chapters") or [] if ch.get("status") == "committed")
        if resume and (run.get("task") or "") == "write_book":
            stored_goal = as_int(run.get("goal_chapters"), 0)
            # Ignore stale goals already reached (e.g. leftover goal=1 after 15 commits).
            if stored_goal > committed:
                target_chapters = max(target_chapters, stored_goal)
            note = note if note.strip() else (run.get("note") or "")
            if "auto_commit" in run:
                auto_commit = bool(run.get("auto_commit"))
        # Hard floor: never start a "write book" whose target is already finished.
        if target_chapters <= committed:
            target_chapters = committed + 1

        if committed >= target_chapters:
            msg = (
                f"已达目标：定稿{committed}章 ≥ 目标{target_chapters}章。"
                f"请把「全书目标」调到大于{committed}后再点一键写书。"
            )
            return self._set_run(
                novel_id,
                status="idle",
                task="write_book",
                step="book_done",
                done=committed,
                goal_chapters=target_chapters,
                finished_chapters=finished,
                error="",
                message=msg,
                event=msg,
                live={"phase": "book_done", "detail": msg},
            )

        from app.jobctl import CONTROL, StopJob
        from app import runlog

        from app.quality import target_words_per_chapter

        wpc = target_words_per_chapter(novel)
        words_goal = int(target_chapters) * int(wpc)

        CONTROL.reset(novel_id)
        try:
            self.store.snapshot_novel(novel_id, label="before-writebook")
            runlog.log("已创建写前快照 before-writebook", kind="system")
        except Exception as exc:
            runlog.log(f"快照失败（继续写）：{exc}", kind="error")

        self._set_run(
            novel_id,
            status="running",
            task="write_book",
            goal_chapters=target_chapters,
            done=committed,
            note=note,
            auto_commit=auto_commit,
            finished_chapters=list(finished),
            words_per_chapter=wpc,
            words_goal=words_goal,
            step="book_start" if not resume else "book_resume",
            error="",
            message=(
                f"全书任务启动 · 已有{committed}章，目标{target_chapters}章"
                f" · 每章约{wpc}字 · 全书目标约{words_goal}字"
            ),
            event=(
                f"全书任务启动 · 已有{committed}章，目标{target_chapters}章"
                f" · 每章约{wpc}字 · 全书目标约{words_goal}字"
            ),
            events=[],  # clear stale failure logs from previous interrupted runs
            live={
                "phase": "book_start",
                "detail": (
                    f"已有{committed}章，目标{target_chapters}章，每章约{wpc}字"
                    f"（全书约{words_goal}字），开始写下一章"
                ),
            },
            outputs=[],
        )

        try:
            soft_fails = 0
            while True:
                CONTROL.checkpoint(novel_id)
                novel = self._ensure_book_plan(novel_id)
                committed = sum(
                    1 for ch in novel.get("chapters") or [] if ch.get("status") == "committed"
                )
                if committed >= target_chapters:
                    break

                words_done = sum(
                    chapter_body_chars(ch)
                    for ch in (novel.get("chapters") or [])
                )
                self._set_run(
                    novel_id,
                    status="running",
                    task="write_book",
                    done=committed,
                    goal_chapters=target_chapters,
                    words_per_chapter=wpc,
                    words_goal=words_goal,
                    words_done=words_done,
                    step=f"write_{committed + 1}",
                    finished_chapters=finished,
                    message=(
                        f"全书写作 · 已定稿{committed}/{target_chapters}章"
                        f" · 已写约{words_done}字 / 目标约{words_goal}字（每章约{wpc}字）"
                    ),
                    live={
                        "phase": "write",
                        "detail": (
                            f"写第{committed + 1}章 · 进度 {committed}/{target_chapters}"
                            f" · 已写约{words_done}/{words_goal}字 · 单章目标{wpc}"
                        ),
                    },
                )
                novel = self.auto_next_chapter(
                    novel_id,
                    note=note,
                    auto_commit=auto_commit,
                    # Sequential control: each chapter is outlined only after prior commit.
                    outline_count=1,
                    settle=False,
                )
                step = (novel.get("run") or {}).get("step")
                if step == "stopped":
                    break
                if step == "skipped":
                    soft_fails += 1
                    if soft_fails >= 5:
                        from app.agents.base import _short_model_error

                        soft = _short_model_error(
                            str((novel.get("run") or {}).get("soft_error") or "连续多章生成失败"),
                            limit=160,
                        )
                        return self._set_run(
                            novel_id,
                            status="error",
                            task="write_book",
                            step="chapter_fail_streak",
                            done=committed,
                            goal_chapters=target_chapters,
                            finished_chapters=finished,
                            error=f"连续{soft_fails}章失败（可点续写）。最近：{soft}",
                            message=f"已暂停全书任务：连续{soft_fails}章失败，可续写",
                            event=f"连续{soft_fails}章失败，任务暂停可续写",
                        )
                    continue
                soft_fails = 0
                last = (novel.get("run") or {}).get("last_finished")
                if last is not None and last not in finished:
                    finished.append(last)

                novel = self.tools.call("get_novel", novel_id=novel_id)
                committed = sum(
                    1 for ch in novel.get("chapters") or [] if ch.get("status") == "committed"
                )
                words_done = sum(
                    chapter_body_chars(ch)
                    for ch in (novel.get("chapters") or [])
                )
                # if not auto-committing, count drafted chapters toward progress too
                if not auto_commit:
                    progressed = sum(
                        1
                        for ch in novel.get("chapters") or []
                        if ch.get("text") or ch.get("draft")
                    )
                    done_val = progressed
                else:
                    done_val = committed

                self._set_run(
                    novel_id,
                    status="running",
                    task="write_book",
                    done=done_val,
                    goal_chapters=target_chapters,
                    words_per_chapter=wpc,
                    words_goal=words_goal,
                    words_done=words_done,
                    finished_chapters=list(finished),
                    step=f"checkpoint_{done_val}",
                    last_finished=last,
                    message=(
                        f"全书写作 · 已定稿{done_val}/{target_chapters}章"
                        f" · 已写约{words_done}字 / 目标约{words_goal}字（每章约{wpc}字）"
                    ),
                )

                if not auto_commit:
                    if done_val >= target_chapters:
                        break
                elif committed >= target_chapters:
                    break

            novel = self.tools.call("get_novel", novel_id=novel_id)
            committed = sum(
                1 for ch in novel.get("chapters") or [] if ch.get("status") == "committed"
            )
            words_done = sum(
                chapter_body_chars(ch)
                for ch in (novel.get("chapters") or [])
            )
            done_final = (
                committed
                if auto_commit
                else max(
                    committed,
                    sum(1 for ch in novel.get("chapters") or [] if ch.get("text") or ch.get("draft")),
                )
            )
            summary = (
                f"全书任务完成 · {done_final}/{target_chapters}章"
                f" · 总字数约{words_done}字"
                f"（目标约{words_goal}字 · 每章约{wpc}字）"
            )
            runlog.log(f"■ {summary}", kind="system")
            return self._set_run(
                novel_id,
                status="idle",
                task="write_book",
                step="book_done",
                done=done_final,
                goal_chapters=target_chapters,
                words_per_chapter=wpc,
                words_goal=words_goal,
                words_done=words_done,
                finished_chapters=finished,
                error="",
                message=summary,
                event=summary,
                live={"phase": "book_done", "detail": summary},
            )
        except StopJob as exc:
            novel = self.tools.call("get_novel", novel_id=novel_id)
            committed = sum(
                1 for ch in novel.get("chapters") or [] if ch.get("status") == "committed"
            )
            return self._set_run(
                novel_id,
                status="idle",
                task="write_book",
                step="stopped",
                done=committed,
                goal_chapters=target_chapters,
                finished_chapters=finished,
                error="",
                message=str(exc),
                event=str(exc),
            )
        except Exception as exc:
            from app.agents.base import _short_model_error

            novel = self.tools.call("get_novel", novel_id=novel_id)
            committed = sum(
                1 for ch in novel.get("chapters") or [] if ch.get("status") == "committed"
            )
            short = _short_model_error(str(exc), limit=180)
            self._set_run(
                novel_id,
                status="error",
                task="write_book",
                error=short,
                done=committed,
                goal_chapters=target_chapters,
                finished_chapters=finished,
            )
            raise RuntimeError(short) from exc

    def review_range(
        self,
        novel_id: str,
        *,
        start: int | None = None,
        end: int | None = None,
        auto_fix: bool = True,
        fix_rounds: int = 2,
        recheck: bool = True,
    ) -> dict:
        """Review chapters in [start, end]; auto-fix then optional second full recheck; log both rounds."""
        from datetime import datetime, timezone

        from app.jobctl import CONTROL, StopJob
        from app.quality import chapter_length_report
        from app import runlog

        novel = self.tools.call("get_novel", novel_id=novel_id)
        chapters = list(novel.get("chapters") or [])
        nums = [int(ch.get("number") or 0) for ch in chapters if ch.get("number")]
        if not nums:
            raise RuntimeError("还没有章节可审查。")
        start_n = int(start) if start is not None else min(nums)
        end_n = int(end) if end is not None else max(nums)
        if end_n < start_n:
            start_n, end_n = end_n, start_n
        rounds = max(1, min(int(fix_rounds or 2), 4))
        do_recheck = bool(recheck) and bool(auto_fix)

        targets = [
            ch
            for ch in chapters
            if start_n <= int(ch.get("number") or 0) <= end_n
            and (ch.get("text") or ch.get("draft") or "").strip()
        ]
        CONTROL.reset(novel_id)
        mode = "审校→修补→二次全检" if do_recheck else ("审校并自动修补" if auto_fix else "批量审查")
        # Progress denominator = chapter count only (never ×2 for recheck rounds).
        n_chaps = len(targets)
        self._set_run(
            novel_id,
            status="running",
            task="review_range",
            goal_chapters=n_chaps,
            done=0,
            step="review_start",
            error="",
            message=f"{mode}第{start_n}-{end_n}章（{n_chaps}章有正文）· 第1轮",
            event=f"{mode}启动 · 第{start_n}-{end_n}章 · 进度按{n_chaps}章计",
            events=[],
            live={
                "phase": "review_start",
                "detail": f"第{start_n}-{end_n}章 · 共{n_chaps}章",
                "auto_fix": bool(auto_fix),
                "recheck": do_recheck,
                "round": 1,
            },
            outputs=[],
            current_chapter=None,
            review_start=start_n,
            review_end=end_n,
            review_auto_fix=bool(auto_fix),
            review_recheck=do_recheck,
        )
        reports: list[dict] = []
        changes: list[dict] = []
        round2_reports: list[dict] = []
        try:
            for idx, ch in enumerate(targets):
                CONTROL.checkpoint(novel_id)
                num = int(ch.get("number") or 0)
                title0 = ch.get("title") or ""
                was_committed = ch.get("status") == "committed"
                runlog.log(f"审查第{num}章《{title0}》…", kind="review", chapter=num)
                self._set_run(
                    novel_id,
                    status="running",
                    task="review_range",
                    current_chapter=num,
                    done=idx,
                    goal_chapters=n_chaps,
                    step=f"review1_{num}",
                    event=f"第1轮审查第{num}章",
                    live={
                        "phase": "review_round1",
                        "detail": f"第1轮 · 第{num}章（{idx}/{n_chaps}）",
                        "auto_fix": bool(auto_fix),
                        "recheck": do_recheck,
                        "round": 1,
                    },
                )
                try:
                    self.review_chapter(novel_id, num)
                except Exception as exc:
                    runlog.log(f"第{num}章审查失败：{exc}", kind="error", chapter=num)
                    reports.append(
                        {
                            "number": num,
                            "title": title0,
                            "pass": False,
                            "issues": [{"type": "系统", "detail": str(exc), "suggestion": "稍后重试"}],
                            "fixed": False,
                            "action": "error",
                        }
                    )
                    changes.append(
                        {
                            "number": num,
                            "title": title0,
                            "action": "审查失败",
                            "before_pass": False,
                            "after_pass": False,
                            "issues_before": [{"type": "系统", "detail": str(exc)}],
                            "issues_after": [{"type": "系统", "detail": str(exc)}],
                            "note": str(exc),
                        }
                    )
                    continue

                packed = self.tools.call("get_chapter", novel_id=novel_id, number=num)
                chapter = packed["chapter"] if isinstance(packed.get("chapter"), dict) else {}
                review = chapter.get("review") if isinstance(chapter.get("review"), dict) else {}
                length = chapter_length_report(packed["novel"], chapter)
                issues_before = [i for i in (review.get("issues") or []) if isinstance(i, dict)]
                first_pass = bool(review.get("pass")) and bool(length.get("ok"))
                passed = first_pass
                action = "通过"
                fixed = False
                issues_after = list(issues_before)
                note_bits: list[str] = []

                if (not first_pass) and auto_fix:
                    runlog.log(
                        f"第{num}章未通过，自动修补（最多{rounds}轮）…",
                        kind="review",
                        chapter=num,
                    )
                    self._set_run(
                        novel_id,
                        status="running",
                        task="review_range",
                        current_chapter=num,
                        step=f"fix_{num}",
                        event=f"正在自动修补第{num}章",
                        live={"phase": "auto_fix", "detail": f"第{num}章自动修补", "auto_fix": True},
                    )
                    if was_committed:
                        try:
                            self.unlock_chapter(novel_id, num)
                            note_bits.append("已解锁定稿")
                        except Exception as exc:
                            note_bits.append(f"解锁失败:{exc}")
                    for r in range(rounds):
                        CONTROL.checkpoint(novel_id)
                        expand = self._expand_note_from_review(review, length)
                        try:
                            self.revise_chapter(novel_id, num, expand)
                        except Exception as exc:
                            note_bits.append(f"第{r + 1}轮改写失败:{exc}")
                            runlog.log(f"第{num}章修补失败：{exc}", kind="error", chapter=num)
                            break
                        try:
                            self.review_chapter(novel_id, num)
                        except Exception as exc:
                            note_bits.append(f"第{r + 1}轮重审失败:{exc}")
                            break
                        packed = self.tools.call("get_chapter", novel_id=novel_id, number=num)
                        chapter = packed["chapter"] if isinstance(packed.get("chapter"), dict) else {}
                        review = chapter.get("review") if isinstance(chapter.get("review"), dict) else {}
                        length = chapter_length_report(packed["novel"], chapter)
                        issues_after = [i for i in (review.get("issues") or []) if isinstance(i, dict)]
                        passed = bool(review.get("pass")) and bool(length.get("ok"))
                        if passed:
                            fixed = True
                            action = f"已修补通过（第{r + 1}轮）"
                            note_bits.append(f"第{r + 1}轮修补后通过")
                            break
                        note_bits.append(f"第{r + 1}轮仍未通过")
                    if not passed:
                        action = "已修补但仍未通过" if "轮" in "".join(note_bits) else "修补未完成"
                    elif was_committed:
                        try:
                            self.commit_chapter(novel_id, num)
                            note_bits.append("已重新定稿")
                            action = action + "·已重定稿"
                        except Exception as exc:
                            note_bits.append(f"重定稿跳过:{exc}")
                            action = action + "·待重定稿"
                    runlog.log(
                        f"第{num}章修补结果：{action}",
                        kind="review",
                        chapter=num,
                    )

                title = chapter.get("title") or title0
                reports.append(
                    {
                        "number": num,
                        "title": title,
                        "pass": passed,
                        "issues": issues_after,
                        "fixed": fixed,
                        "action": action,
                        "was_committed": was_committed,
                        "first_pass": first_pass,
                    }
                )
                if (not first_pass) or fixed:
                    changes.append(
                        {
                            "number": num,
                            "title": title,
                            "action": action,
                            "before_pass": first_pass,
                            "after_pass": passed,
                            "issues_before": issues_before[:8],
                            "issues_after": issues_after[:8],
                            "note": "；".join(note_bits) if note_bits else "",
                            "fixed": fixed,
                        }
                    )

                mark = "通过" if passed else f"有问题×{len(issues_after)}"
                if fixed:
                    mark = f"已自动修补→{mark}"
                runlog.log(f"第{num}章审查{mark}", kind="review", chapter=num)
                show_issues = issues_after if not passed else (issues_before if not first_pass else [])
                for issue in show_issues[:5]:
                    if isinstance(issue, dict):
                        runlog.log(
                            f"  · {issue.get('type')}: {issue.get('detail')}",
                            kind="review",
                            chapter=num,
                        )
                self._set_run(
                    novel_id,
                    status="running",
                    task="review_range",
                    done=idx + 1,
                    goal_chapters=n_chaps,
                    current_chapter=num,
                )

            round1_passed = sum(1 for r in reports if r.get("pass"))
            round1_failed = sum(1 for r in reports if not r.get("pass"))
            fixed_n = sum(1 for r in reports if r.get("fixed"))
            runlog.log(
                f"■ 第1轮结束：通过{round1_passed} / 修补{fixed_n} / 问题{round1_failed}"
                + (" → 开始二次全检" if do_recheck else ""),
                kind="review",
            )

            # --- Round 2: full recheck after patches (review only, no further revise) ---
            if do_recheck:
                runlog.log("—— 第2轮：全书二次全检（修补后复审）——", kind="review")
                self._set_run(
                    novel_id,
                    status="running",
                    task="review_range",
                    step="recheck_start",
                    event="修补完成，开始二次全检（进度仍按章数）",
                    message=f"第2轮二次全检 · 共{n_chaps}章",
                    live={
                        "phase": "review_round2",
                        "detail": f"二次全检 · 共{n_chaps}章",
                        "recheck": True,
                        "round": 2,
                    },
                    goal_chapters=n_chaps,
                    done=0,
                )
                # refresh target stubs (titles may have changed)
                novel = self.tools.call("get_novel", novel_id=novel_id)
                by_num = {
                    int(c.get("number") or 0): c
                    for c in (novel.get("chapters") or [])
                    if c.get("number")
                }
                for idx, ch0 in enumerate(targets):
                    CONTROL.checkpoint(novel_id)
                    num = int(ch0.get("number") or 0)
                    ch = by_num.get(num) or ch0
                    title0 = ch.get("title") or ch0.get("title") or ""
                    runlog.log(f"第2轮复审第{num}章《{title0}》…", kind="review", chapter=num)
                    self._set_run(
                        novel_id,
                        status="running",
                        task="review_range",
                        current_chapter=num,
                        done=idx,
                        goal_chapters=n_chaps,
                        step=f"review2_{num}",
                        event=f"第2轮复审第{num}章",
                        message=f"第2轮二次全检 · {idx}/{n_chaps}",
                        live={
                            "phase": "review_round2",
                            "detail": f"第2轮 · 第{num}章（{idx}/{n_chaps}）",
                            "recheck": True,
                            "round": 2,
                        },
                    )
                    try:
                        self.review_chapter(novel_id, num)
                    except Exception as exc:
                        runlog.log(f"第2轮第{num}章审查失败：{exc}", kind="error", chapter=num)
                        round2_reports.append(
                            {
                                "number": num,
                                "title": title0,
                                "pass": False,
                                "issues": [
                                    {"type": "系统", "detail": str(exc), "suggestion": "稍后重试"}
                                ],
                                "round": 2,
                            }
                        )
                        continue
                    packed = self.tools.call("get_chapter", novel_id=novel_id, number=num)
                    chapter = packed["chapter"] if isinstance(packed.get("chapter"), dict) else {}
                    review = chapter.get("review") if isinstance(chapter.get("review"), dict) else {}
                    length = chapter_length_report(packed["novel"], chapter)
                    issues = [i for i in (review.get("issues") or []) if isinstance(i, dict)]
                    passed = bool(review.get("pass")) and bool(length.get("ok"))
                    round2_reports.append(
                        {
                            "number": num,
                            "title": chapter.get("title") or title0,
                            "pass": passed,
                            "issues": issues,
                            "round": 2,
                            "fixed_in_round1": bool(
                                next((r.get("fixed") for r in reports if r.get("number") == num), False)
                            ),
                        }
                    )
                    mark = "通过" if passed else f"有问题×{len(issues)}"
                    runlog.log(f"第2轮第{num}章{mark}", kind="review", chapter=num)
                    if not passed:
                        for issue in issues[:5]:
                            runlog.log(
                                f"  · {issue.get('type')}: {issue.get('detail')}",
                                kind="review",
                                chapter=num,
                            )
                    self._set_run(
                        novel_id,
                        status="running",
                        task="review_range",
                        done=idx + 1,
                        goal_chapters=n_chaps,
                        current_chapter=num,
                        message=f"第2轮二次全检 · {idx + 1}/{n_chaps}",
                    )

            novel = self.tools.call("get_novel", novel_id=novel_id)
            final_reports = round2_reports if do_recheck and round2_reports else reports
            summary = self.agents.reviewer.summarize_batch(novel, final_reports)
            summary_r1 = self.agents.reviewer.summarize_batch(novel, reports) if do_recheck else summary
            passed_n = sum(1 for r in final_reports if r.get("pass"))
            failed_n = sum(1 for r in final_reports if not r.get("pass"))
            fix_log_md = self._format_review_fix_log(
                novel,
                start_n=start_n,
                end_n=end_n,
                reports=reports,
                changes=changes,
                auto_fix=bool(auto_fix),
                summary=summary if isinstance(summary, dict) else {},
                round2_reports=round2_reports if do_recheck else None,
                summary_round1=summary_r1 if isinstance(summary_r1, dict) else {},
            )
            report = {
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "start": start_n,
                "end": end_n,
                "reviewed": len(final_reports),
                "passed": passed_n,
                "failed": failed_n,
                "fixed": fixed_n,
                "auto_fix": bool(auto_fix),
                "recheck": do_recheck,
                "rounds": 2 if do_recheck else 1,
                "round1": {
                    "passed": round1_passed,
                    "failed": round1_failed,
                    "fixed": fixed_n,
                    "chapters": reports,
                    "summary": summary_r1,
                },
                "round2": {
                    "passed": sum(1 for r in round2_reports if r.get("pass")),
                    "failed": sum(1 for r in round2_reports if not r.get("pass")),
                    "chapters": round2_reports,
                }
                if do_recheck
                else None,
                "chapters": final_reports,
                "changes": changes,
                "summary": summary,
                "fix_log_markdown": fix_log_md,
            }
            novel["batch_review"] = report
            folder = self.store.novel_dir(novel_id)
            md = (summary.get("markdown") if isinstance(summary, dict) else "") or ""
            (folder / "batch_review.md").write_text(md + "\n", encoding="utf-8")
            (folder / "review_fix_log.md").write_text(fix_log_md + "\n", encoding="utf-8")
            self.tools.call("save_novel", novel=novel)
            runlog.log(
                f"■ 全书审校完成（{'两轮' if do_recheck else '一轮'}）："
                f"终检通过{passed_n} / 修补{fixed_n} / 仍有问题{failed_n} — "
                f"{(summary or {}).get('headline') if isinstance(summary, dict) else ''}",
                kind="review",
            )
            runlog.log("—— 修改日志 ——", kind="review")
            for line in fix_log_md.splitlines()[:80]:
                if line.strip():
                    runlog.log(line, kind="review")
            headline = (summary.get("headline") if isinstance(summary, dict) else "") or ""
            return self._set_run(
                novel_id,
                status="idle",
                task="review_range",
                step="review_done",
                done=n_chaps,
                goal_chapters=n_chaps,
                error="",
                message=(
                    f"审校完成（{'两轮' if do_recheck else '一轮'}）："
                    f"终检通过{passed_n}，修补{fixed_n}，仍有问题{failed_n}"
                ),
                event=f"审校完成：{headline}",
                live={
                    "phase": "review_done",
                    "detail": headline,
                    "batch_review": {
                        "passed": passed_n,
                        "failed": failed_n,
                        "fixed": fixed_n,
                        "rounds": 2 if do_recheck else 1,
                        "headline": headline,
                        "auto_fix": bool(auto_fix),
                        "recheck": do_recheck,
                        "chapters": n_chaps,
                    },
                },
            )
        except StopJob as exc:
            return self._set_run(
                novel_id,
                status="idle",
                task="review_range",
                step="stopped",
                error="",
                message=str(exc),
                event=str(exc),
            )
        except Exception as exc:
            self._set_run(
                novel_id,
                status="error",
                task="review_range",
                error=str(exc),
                event=f"失败：{exc}",
            )
            raise

    @staticmethod
    def _format_review_fix_log(
        novel: dict,
        *,
        start_n: int,
        end_n: int,
        reports: list[dict],
        changes: list[dict],
        auto_fix: bool,
        summary: dict,
        round2_reports: list[dict] | None = None,
        summary_round1: dict | None = None,
    ) -> str:
        from datetime import datetime

        meta = novel.get("meta") or {}
        title = meta.get("title") or "未命名"
        passed1 = sum(1 for r in reports if r.get("pass"))
        failed1 = sum(1 for r in reports if not r.get("pass"))
        fixed = sum(1 for r in reports if r.get("fixed"))
        has_r2 = bool(round2_reports)
        passed2 = sum(1 for r in (round2_reports or []) if r.get("pass")) if has_r2 else None
        failed2 = sum(1 for r in (round2_reports or []) if not r.get("pass")) if has_r2 else None
        mode = (
            "审校→自动修补→二次全检"
            if has_r2
            else ("审校→自动修补" if auto_fix else "仅审查")
        )
        lines = [
            f"# 《{title}》全书审校修改日志",
            "",
            f"- 时间：{datetime.now().astimezone().isoformat(timespec='seconds')}",
            f"- 范围：第{start_n}-{end_n}章（有正文 {len(reports)} 章）",
            f"- 模式：{mode}",
            f"- 第1轮：通过 {passed1} · 自动修补成功 {fixed} · 仍有问题 {failed1}"
            + (f" · 总评：{(summary_round1 or {}).get('headline') or '—'}" if has_r2 else ""),
        ]
        if has_r2:
            lines.append(
                f"- 第2轮（终检）：通过 {passed2} · 仍有问题 {failed2} · 总评：{summary.get('headline') or '—'}"
            )
        else:
            lines.append(f"- 结果：通过 {passed1} · 自动修补成功 {fixed} · 仍有问题 {failed1}")
            lines.append(f"- 总评：{summary.get('headline') or '—'}")
        lines += ["", "## 第1轮 · 修改明细", ""]
        if not changes:
            lines.append("第1轮无需修改（全部通过或未开启自动修补）。")
        else:
            for item in changes:
                n = item.get("number")
                lines.append(
                    f"### 第{n}章《{item.get('title') or ''}》— {item.get('action') or ''}"
                )
                before = "通过" if item.get("before_pass") else "未通过"
                after = "通过" if item.get("after_pass") else "未通过"
                lines.append(f"- 审校前：{before} → 修补后：{after}")
                if item.get("note"):
                    lines.append(f"- 处理：{item.get('note')}")
                ib = item.get("issues_before") or []
                if ib:
                    lines.append("- 原问题：")
                    for issue in ib[:6]:
                        if isinstance(issue, dict):
                            sug = issue.get("suggestion") or ""
                            lines.append(
                                f"  - [{issue.get('type') or '问题'}] {issue.get('detail') or ''}"
                                + (f" → {sug}" if sug else "")
                            )
                ia = item.get("issues_after") or []
                if ia and not item.get("after_pass"):
                    lines.append("- 第1轮仍存问题：")
                    for issue in ia[:6]:
                        if isinstance(issue, dict):
                            lines.append(
                                f"  - [{issue.get('type') or '问题'}] {issue.get('detail') or ''}"
                            )
                lines.append("")
        if has_r2:
            lines += ["## 第2轮 · 二次全检", ""]
            for item in round2_reports or []:
                mark = "通过" if item.get("pass") else "未通过"
                tag = " · 曾修补" if item.get("fixed_in_round1") else ""
                lines.append(
                    f"### 第{item.get('number')}章《{item.get('title') or ''}》— {mark}{tag}"
                )
                if not item.get("pass"):
                    for issue in (item.get("issues") or [])[:6]:
                        if isinstance(issue, dict):
                            lines.append(
                                f"  - [{issue.get('type') or '问题'}] {issue.get('detail') or ''}"
                            )
                lines.append("")
        risks = summary.get("top_risks") or []
        if risks:
            lines.append("## 仍需关注")
            lines.append("")
            for risk in risks[:8]:
                lines.append(f"- {risk}")
            lines.append("")
        actions = summary.get("next_actions") or []
        if actions:
            lines.append("## 建议下一步")
            lines.append("")
            for act in actions[:8]:
                lines.append(f"- {act}")
            lines.append("")
        return "\n".join(lines).rstrip() + "\n"

    def fill_short_gaps(self, novel_id: str) -> dict:
        """补齐短篇的空章/残段，不改动已写好的章。"""
        from app.jobctl import CONTROL, StopJob
        from app import runlog

        CONTROL.reset(novel_id)
        novel = self.tools.call("get_novel", novel_id=novel_id)
        goal = self.agents.short_story._short_chapter_goal(novel)
        missing = self.agents.short_story._missing_short_chapters(novel)
        self._set_run(
            novel_id,
            status="running",
            task="short_story",
            step="short_draft",
            goal_chapters=goal,
            done=goal - len(missing),
            current_chapter=missing[0] if missing else 1,
            error="",
            event=f"修补残章：需要补写第 {'、'.join(str(n) for n in missing)} 章" if missing else "没有需要补写的章节",
            live={"phase": "short_draft", "detail": f"补写 {len(missing)} 章"},
        )
        if not missing:
            return self._set_run(
                novel_id,
                status="idle",
                step="short_done",
                message=f"没有空章或残段，{goal} 章均已写成",
            )
        try:
            self.agents.short_story._fill_missing_short_chapters(novel_id)
            self.agents.short_story._ensure_short_chapters_length(novel_id, missing)
            novel = self.tools.call("get_novel", novel_id=novel_id)
            still = self.agents.short_story._missing_short_chapters(novel)
            done = sum(
                1
                for c in novel.get("chapters") or []
                if len(str(c.get("text") or c.get("draft") or "").strip()) >= 300
            )
            if still:
                raise RuntimeError(
                    "仍有章节未补全：第 " + "、".join(str(n) for n in still) + " 章"
                )
            runlog.log(f"■ 残章修补完成，{done}/{goal} 章有正文", kind="system")
            return self._set_run(
                novel_id,
                status="idle",
                task="short_story",
                step="short_done",
                done=done,
                goal_chapters=goal,
                error="",
                message=f"残章修补完成 · {done}/{goal} 章有正文",
                event="残章修补完成",
            )
        except StopJob as exc:
            return self._set_run(novel_id, status="idle", step="stopped", message=str(exc))
        except Exception as exc:
            self._set_run(
                novel_id, status="error", task="short_story", error=str(exc), event=f"修补失败：{exc}"
            )
            raise

    def write_short_story(self, novel_id: str, *, note: str = "", auto_commit: bool = True) -> dict:
        """One-shot Fanqie short story: plan → multi-chapter draft → review → revise → commit."""
        from app.fanqie_rules import (
            DEFAULT_SHORT_TARGET,
            as_int,
            coerce_book_target,
            normalize_short_target,
            suggested_chapter_count,
        )
        from app.jobctl import CONTROL, StopJob
        from app import runlog

        novel0 = self.tools.call("get_novel", novel_id=novel_id)
        meta0 = dict(novel0.get("meta") or {})
        target0 = coerce_book_target(meta0.get("target_words"), fallback=DEFAULT_SHORT_TARGET)
        # 作者/设置里已明确写了章数（如 20），就严格照办。
        # 旧逻辑无条件 max(…, suggested_chapter_count(target0))，
        # 会把 20 章硬抬成 30 章，和「必须按 20 章拆」的总纲直接冲突。
        explicit_goal = as_int(meta0.get("target_chapters"), 0) or as_int(
            meta0.get("book_chapters"), 0
        )
        goal0 = max(4, explicit_goal or suggested_chapter_count(target0))
        CONTROL.reset(novel_id)
        self._set_run(
            novel_id,
            status="running",
            task="short_story",
            goal_chapters=goal0,
            done=0,
            step="short_start",
            error="",
            message=f"番茄短篇写作启动 · 目标约{target0}字/{goal0}章",
            event=f"番茄短篇写作启动（约{target0}字 · {goal0}章）",
            events=[],
            live={"phase": "short_start", "detail": f"规划番茄短篇 · {goal0}章"},
            outputs=[],
            current_chapter=1,
        )
        try:
            novel = self.tools.call("get_novel", novel_id=novel_id)
            meta = dict(novel.get("meta") or {})
            meta["format"] = "short_story"
            meta["target_words"] = coerce_book_target(
                meta.get("target_words"), fallback=DEFAULT_SHORT_TARGET
            )
            explicit = as_int(meta.get("target_chapters"), 0) or as_int(
                meta.get("book_chapters"), 0
            )
            meta["target_chapters"] = max(4, explicit or suggested_chapter_count(meta["target_words"]))
            novel["meta"] = meta
            self.tools.call("save_novel", novel=novel)
            runlog.log(
                f"番茄短篇目标约 {meta['target_words']} 字 · {meta['target_chapters']} 章；"
                f"规范见 fanqie_rules（官方+非官方摘要）",
                kind="system",
            )

            if not novel.get("idea"):
                CONTROL.checkpoint(novel_id)
                self._set_run(novel_id, step="idea", event="分析短篇创意")
                try:
                    self.analyze_idea(novel_id)
                except Exception as exc:
                    runlog.log(f"创意分析跳过：{exc}", kind="system")

            CONTROL.checkpoint(novel_id)
            self._set_run(novel_id, step="short_plan", event="按番茄规范规划短篇分章")
            self.agents.short_story.plan(novel_id)
            novel = self.tools.call("get_novel", novel_id=novel_id)
            meta_now = novel.get("meta") or {}
            explicit_now = as_int(meta_now.get("target_chapters"), 0) or as_int(
                meta_now.get("book_chapters"), 0
            )
            goal = max(
                4,
                len(novel.get("chapters") or []),
                explicit_now or 0,
                # 只有作者没指定章数时，才用字数推算兜底
                (0 if explicit_now else suggested_chapter_count(
                    coerce_book_target(meta_now.get("target_words"), fallback=DEFAULT_SHORT_TARGET)
                )),
            )
            if len(novel.get("chapters") or []) < goal:
                # 规划章数不足时再扩一次
                self.agents.short_story.expand_outlines(novel_id, count=goal)
                novel = self.tools.call("get_novel", novel_id=novel_id)
                goal = max(goal, len(novel.get("chapters") or []))
            self._set_run(novel_id, goal_chapters=goal, done=0)

            CONTROL.checkpoint(novel_id)
            self._set_run(novel_id, step="short_draft", current_chapter=1, event="分章撰写短篇正文")
            self.agents.short_story.draft(novel_id)

            CONTROL.checkpoint(novel_id)
            self._set_run(novel_id, step="short_review", event="按番茄清单审校短篇")
            self.agents.short_story.review(novel_id)
            novel = self.tools.call("get_novel", novel_id=novel_id)
            story_review = novel.get("short_story_review") or {}
            passed = bool(story_review.get("pass"))
            missing_before_review = self.agents.short_story._missing_short_chapters(novel)
            if not passed and not missing_before_review:
                # per-chapter fallback if aggregate missing
                chs = [c for c in novel.get("chapters") or [] if c.get("text")]
                if chs and all((c.get("review") or {}).get("pass") for c in chs):
                    passed = True
            if not passed:
                CONTROL.checkpoint(novel_id)
                # 只在真正有问题的章上返工。以前不管问题出在哪一章，都会把 20 章
                # 全部重写一遍（约 20 次大模型调用），既慢又容易把已经写好的章改坏。
                targets = self.agents.short_story.revision_targets(novel)
                self._set_run(
                    novel_id,
                    step="short_revise",
                    event=(
                        f"按番茄审校意见返工第 {'、'.join(str(n) for n in targets)} 章"
                        if targets
                        else "按番茄审校意见整篇重写"
                    ),
                )
                novel = self.tools.call("get_novel", novel_id=novel_id)
                meta = dict(novel.get("meta") or {})
                issues = (story_review.get("issues") or [])[:8]
                import json as _json

                meta["user_guide"] = (
                    (meta.get("user_guide") or "")
                    + "\n改写要求："
                    + (note or "按短篇审校意见收束结构、字数与平台安全")
                    + "；问题："
                    + _json.dumps(issues, ensure_ascii=False)
                )
                novel["meta"] = meta
                self.tools.call("save_novel", novel=novel)
                if targets:
                    self.agents.short_story.revise_chapters(novel_id, targets)
                else:
                    self.agents.short_story.draft(novel_id)
                self.agents.short_story.review(novel_id)

            novel = self.tools.call("get_novel", novel_id=novel_id)
            text_chapters = [
                c for c in novel.get("chapters") or [] if (c.get("text") or "").strip()
            ]
            skip: list[str] = []
            if auto_commit:
                CONTROL.checkpoint(novel_id)
                self._set_run(
                    novel_id,
                    step="short_commit",
                    event=f"定稿短篇共{len(text_chapters)}章",
                    goal_chapters=len(text_chapters) or 1,
                )
                skip = []
                for ch in text_chapters:
                    try:
                        self.commit_chapter(novel_id, int(ch["number"]))
                    except Exception as exc:
                        # 以前这里只写日志，前端看到的永远是「定稿 0」却不知道为什么。
                        skip.append(f"第{ch.get('number')}章：{exc}")
                        runlog.log(f"第{ch.get('number')}章定稿跳过：{exc}", kind="system")
                if skip:
                    runlog.log(
                        f"■ 有 {len(skip)} 章未能定稿（审校未过或字数不足），已保留正文，可逐章处理后重试定稿。",
                        kind="error",
                    )

            novel = self.tools.call("get_novel", novel_id=novel_id)
            chars = sum(chapter_body_chars(c) for c in novel.get("chapters") or [])
            n = sum(1 for c in novel.get("chapters") or [] if (c.get("text") or "").strip())
            title = (novel.get("meta") or {}).get("title") or ""
            planned = max(
                goal,
                as_int((novel.get("meta") or {}).get("target_chapters"), 0),
                len(novel.get("chapters") or []),
            )
            missing = []
            by_num = {int(c.get("number") or 0): c for c in novel.get("chapters") or []}
            for num in range(1, planned + 1):
                chapter = by_num.get(num) or {}
                if not (chapter.get("text") or chapter.get("draft") or "").strip():
                    missing.append(num)
            if missing:
                detail = "短篇未写满规划的 %s 章，缺少第 %s 章，不能报完成。" % (
                    planned,
                    "、".join(str(n) for n in missing),
                )
                runlog.log("■ " + detail, kind="system")
                raise RuntimeError(detail)
            runlog.log(f"■ 番茄短篇完成：《{title}》{n}章约 {chars} 字", kind="system")
            committed_now = sum(
                1 for c in novel.get("chapters") or [] if c.get("status") == "committed"
            )
            tail = (
                f" · 已定稿 {committed_now} 章"
                if auto_commit
                else ""
            )
            if auto_commit and skip:
                tail = f" · 已定稿 {committed_now} 章（{len(skip)} 章未过审校，正文已保留）"
            return self._set_run(
                novel_id,
                status="idle",
                task="short_story",
                step="short_done",
                done=n,
                goal_chapters=planned or n or 1,
                current_chapter=n or 1,
                error="",
                message=f"短篇完成 · {n}章 · 约{chars}字{tail}",
                event=f"短篇完成 · 《{title}》{tail}",
                commit_skipped=skip[:20],
            )
        except StopJob as exc:
            return self._set_run(
                novel_id,
                status="idle",
                task="short_story",
                step="stopped",
                error="",
                message=str(exc),
                event=str(exc),
            )
        except Exception as exc:
            self._set_run(
                novel_id,
                status="error",
                task="short_story",
                error=str(exc),
                event=f"失败：{exc}",
            )
            raise

    def rewrite_range(
        self,
        novel_id: str,
        *,
        start: int,
        end: int,
        note: str = "",
        auto_commit: bool = True,
    ) -> dict:
        """Unlock chapters [start, end] and rewrite them sequentially."""
        from app.jobctl import CONTROL
        from app import runlog

        start = int(start)
        end = int(end)
        if end < start:
            start, end = end, start
        novel = self.tools.call("get_novel", novel_id=novel_id)
        CONTROL.reset(novel_id)
        try:
            self.store.snapshot_novel(novel_id, label=f"before-rewrite-{start}-{end}")
            runlog.log(f"重写前快照 before-rewrite-{start}-{end}", kind="system")
        except Exception as exc:
            runlog.log(f"快照失败（继续）：{exc}", kind="error")

        kept: list[dict] = []
        for ch in novel.get("chapters") or []:
            num = int(ch.get("number") or 0)
            if start <= num <= end:
                kept.append(
                    {
                        "number": num,
                        "title": "",
                        "outline": {},
                        "draft": "",
                        "text": "",
                        "summary": "",
                        "plan_next": "",
                        "review": None,
                        "handoff": {},
                        "status": "planned",
                        "arc_index": ch.get("arc_index"),
                    }
                )
            else:
                kept.append(ch)
        # ensure placeholder chapters exist for every number in range
        have = {int(ch.get("number") or 0) for ch in kept}
        for num in range(start, end + 1):
            if num not in have:
                kept.append(
                    {
                        "number": num,
                        "title": "",
                        "outline": {},
                        "draft": "",
                        "text": "",
                        "summary": "",
                        "plan_next": "",
                        "review": None,
                        "handoff": {},
                        "status": "planned",
                    }
                )
        kept.sort(key=lambda c: c["number"])
        novel["chapters"] = kept
        novel["memory"]["long_term"] = [
            item
            for item in (novel.get("memory") or {}).get("long_term") or []
            if not (start <= int(item.get("chapter") or 0) <= end)
        ]
        self.tools.call("save_novel", novel=novel)
        runlog.log(f"已清空第{start}-{end}章，开始重写", kind="system")

        CONTROL.reset(novel_id)
        note = note or f"重写第{start}-{end}章，避免与近作重复磨章"
        self._set_run(
            novel_id,
            status="running",
            task="rewrite_range",
            goal_chapters=end,
            done=start - 1,
            note=note,
            auto_commit=auto_commit,
            step="rewrite_start",
            error="",
            message=f"重写第{start}-{end}章",
            event=f"重写第{start}-{end}章",
            events=[],
            live={"phase": "rewrite_start", "detail": f"重写第{start}-{end}章"},
            outputs=[],
        )
        try:
            while True:
                CONTROL.checkpoint(novel_id)
                novel = self.tools.call("get_novel", novel_id=novel_id)
                target = next((ch for ch in novel.get("chapters") or [] if ch.get("number") == end), None)
                if target and target.get("status") == "committed":
                    break
                # if earlier chapter in range still empty, write next pending in range
                pending = [
                    ch
                    for ch in novel.get("chapters") or []
                    if start <= int(ch.get("number") or 0) <= end and ch.get("status") != "committed"
                ]
                if not pending:
                    break
                novel = self.auto_next_chapter(
                    novel_id,
                    note=note,
                    auto_commit=auto_commit,
                    outline_count=1,
                    settle=False,
                )
                if (novel.get("run") or {}).get("step") == "stopped":
                    break
            novel = self.tools.call("get_novel", novel_id=novel_id)
            committed = sum(
                1
                for ch in novel.get("chapters") or []
                if start <= int(ch.get("number") or 0) <= end and ch.get("status") == "committed"
            )
            return self._set_run(
                novel_id,
                status="idle",
                task="rewrite_range",
                step="rewrite_done",
                done=committed,
                goal_chapters=end - start + 1,
                error="",
                message=f"重写完成：第{start}-{end}章中已定稿 {committed} 章",
            )
        except Exception as exc:
            self._set_run(
                novel_id,
                status="error",
                task="rewrite_range",
                error=str(exc),
                event=f"失败：{exc}",
            )
            raise

    def rewrite_all(
        self,
        novel_id: str,
        *,
        note: str = "",
        resume: bool = False,
        soft_skip: bool = True,
        rounds: int = 2,
    ) -> dict:
        """全书重写：对每章有正文的章节，把可选 note 喂给 Writer；失败软跳过，可续跑。"""
        from app.jobctl import CONTROL, SkipChapter, StopJob
        from app import runlog

        novel = self.tools.call("get_novel", novel_id=novel_id)
        run0 = dict(novel.get("run") or {})
        author = (note or "").strip() or str(run0.get("note") or "").strip()

        if resume and (run0.get("task") or "") == "rewrite_all" and run0.get("rewrite_queue"):
            queue = [int(n) for n in (run0.get("rewrite_queue") or []) if int(n or 0) > 0]
            cursor = max(0, int(run0.get("rewrite_cursor") or 0))
            skipped = list(run0.get("rewrite_skipped") or [])
            author = author or str(run0.get("note") or "").strip()
        else:
            targets = [
                int(ch.get("number") or 0)
                for ch in (novel.get("chapters") or [])
                if int(ch.get("number") or 0) > 0
                and (ch.get("text") or ch.get("draft") or "").strip()
            ]
            targets = sorted(set(targets))
            if not targets:
                raise RuntimeError("还没有可重写的正文。请先生成章节正文。")
            queue = targets
            cursor = 0
            skipped = []
            try:
                self.store.snapshot_novel(novel_id, label="before-rewrite-all")
                runlog.log("全书重写前快照 before-rewrite-all", kind="system")
            except Exception as exc:
                runlog.log(f"快照失败（继续）：{exc}", kind="error")

        total = len(queue)
        CONTROL.reset(novel_id)
        self._set_run(
            novel_id,
            status="running",
            task="rewrite_all",
            goal_chapters=total,
            done=min(cursor, total),
            note=author,
            step="rewrite_all_start",
            error="",
            interrupted=False,
            can_resume=False,
            message=f"全书重写 · {cursor}/{total}"
            + (f" · 建议：{author[:40]}" if author else " · 无建议（每章最多改写1轮）"),
            event=f"全书重写启动 · 共{total}章" + (" · 续跑" if resume and cursor else ""),
            **({} if resume and cursor else {"events": [], "outputs": []}),
            live={
                "phase": "rewrite_all",
                "detail": f"队列 {cursor}/{total}",
            },
            rewrite_queue=queue,
            rewrite_cursor=cursor,
            rewrite_skipped=skipped,
            soft_skip=bool(soft_skip),
        )
        runlog.log(
            f"全书重写队列 {total} 章 · 从第{cursor + 1}项起"
            + (f" · 建议：{author[:80]}" if author else " · 无额外建议"),
            kind="system",
        )

        try:
            while cursor < total:
                CONTROL.checkpoint(novel_id)
                num = int(queue[cursor])
                self._set_run(
                    novel_id,
                    status="running",
                    task="rewrite_all",
                    current_chapter=num,
                    done=cursor,
                    goal_chapters=total,
                    step=f"rewrite_all_{num}",
                    rewrite_cursor=cursor,
                    rewrite_queue=queue,
                    rewrite_skipped=skipped,
                    note=author,
                    message=f"全书重写 · 第{num}章（{cursor + 1}/{total}）",
                    event=f"重写第{num}章（{cursor + 1}/{total}）",
                    live={
                        "phase": "rewrite_all",
                        "detail": f"Writer 重写第{num}章 · {cursor + 1}/{total}",
                        "number": num,
                    },
                )
                # 已定稿则先解锁，便于改写落盘
                try:
                    packed = self.tools.call("get_chapter", novel_id=novel_id, number=num)
                    ch = packed.get("chapter") or {}
                    if ch.get("status") == "committed":
                        self.unlock_chapter(novel_id, num)
                except Exception:
                    pass

                try:
                    # 有建议：iterate 会强制先喂 Writer；无建议：最多 1 轮
                    self.iterate_chapter(
                        novel_id,
                        num,
                        note=author,
                        rounds=max(1, min(int(rounds or 2), 4)) if author else 1,
                        parent_task="rewrite_all",
                    )
                    runlog.log(f"✓ 第{num}章重写完成（{cursor + 1}/{total}）", kind="system", chapter=num)
                except SkipChapter:
                    skipped.append(num)
                    runlog.log(f"↷ 软跳过第{num}章（用户/队列）", kind="system", chapter=num)
                except StopJob:
                    self._set_run(
                        novel_id,
                        status="idle",
                        task="rewrite_all",
                        step="rewrite_all_paused",
                        done=cursor,
                        goal_chapters=total,
                        rewrite_cursor=cursor,
                        rewrite_queue=queue,
                        rewrite_skipped=skipped,
                        interrupted=True,
                        can_resume=True,
                        message=f"全书重写已停止 · 进度 {cursor}/{total}，可续写",
                        event="全书重写已停止（可续）",
                        live={"phase": "rewrite_all", "detail": f"已停在 {cursor}/{total}"},
                    )
                    return self.tools.call("get_novel", novel_id=novel_id)
                except Exception as exc:
                    if soft_skip:
                        skipped.append(num)
                        runlog.log(f"↷ 第{num}章重写失败已软跳过：{exc}", kind="error", chapter=num)
                    else:
                        self._set_run(
                            novel_id,
                            status="error",
                            task="rewrite_all",
                            step="rewrite_all_error",
                            done=cursor,
                            goal_chapters=total,
                            rewrite_cursor=cursor,
                            rewrite_queue=queue,
                            rewrite_skipped=skipped,
                            interrupted=True,
                            can_resume=True,
                            error=str(exc),
                            message=f"全书重写失败于第{num}章：{exc}",
                            event=f"失败：第{num}章 {exc}",
                        )
                        raise

                cursor += 1
                self._set_run(
                    novel_id,
                    done=cursor,
                    goal_chapters=total,
                    rewrite_cursor=cursor,
                    rewrite_queue=queue,
                    rewrite_skipped=skipped,
                    status="running",
                    task="rewrite_all",
                )

            skip_n = len(skipped)
            msg = f"全书重写完成 · {total - skip_n}/{total} 章成功"
            if skip_n:
                msg += f" · 软跳过 {skip_n} 章：{skipped[:12]}"
            runlog.log(f"■ {msg}", kind="system")
            return self._set_run(
                novel_id,
                status="idle",
                task="rewrite_all",
                step="rewrite_all_done",
                done=total,
                goal_chapters=total,
                rewrite_cursor=total,
                rewrite_queue=queue,
                rewrite_skipped=skipped,
                interrupted=False,
                can_resume=False,
                error="",
                message=msg,
                event=msg,
                live={"phase": "rewrite_all_done", "detail": msg},
            )
        except StopJob as exc:
            self._set_run(
                novel_id,
                status="idle",
                task="rewrite_all",
                step="rewrite_all_paused",
                rewrite_cursor=cursor,
                rewrite_queue=queue,
                rewrite_skipped=skipped,
                interrupted=True,
                can_resume=True,
                message=f"全书重写已停止 · {cursor}/{total}，可续写",
                event=str(exc),
            )
            return self.tools.call("get_novel", novel_id=novel_id)


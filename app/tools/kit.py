"""File-backed novel tools. Agents call these; they do not invent facts."""

from __future__ import annotations

from typing import Any, Callable

from app.store import Store


class ToolKit:
    """Named tools with effect metadata for the orchestrator catalog."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self._video = None  # bound later to VideoPipeline
        self._specs: dict[str, dict[str, Any]] = {}
        self._register_all()

    def bind_video(self, pipeline) -> None:
        """Attach VideoPipeline so video_* tools work."""
        self._video = pipeline

    def catalog(self) -> list[dict[str, str]]:
        return [
            {
                "name": name,
                "effect": meta["effect"],
                "description": meta["description"],
            }
            for name, meta in sorted(self._specs.items())
        ]

    def call(self, name: str, **kwargs: Any) -> Any:
        if name not in self._specs:
            raise KeyError(f"未知工具：{name}")
        return self._specs[name]["fn"](**kwargs)

    def _add(self, name: str, description: str, effect: str, fn: Callable) -> None:
        self._specs[name] = {
            "description": description,
            "effect": effect,
            "fn": fn,
        }

    def _register_all(self) -> None:
        s = self.store

        self._add("list_novels", "列出书架上的全部书", "read", s.list_novels)
        self._add("create_novel", "用元数据创建一本新书", "write", s.create_novel)
        self._add("get_novel", "读取一本书的完整 JSON", "read", s.load_novel)
        self._add("save_novel", "保存一本书", "write", s.save_novel)
        self._add("get_chat", "读取当前创意对话", "read", s.get_or_create_active_chat)
        self._add("new_chat", "开一段新的创意对话", "write", s.new_chat)
        self._add("load_chat", "按 id 读取对话", "read", s.load_chat)
        self._add("save_chat", "保存对话", "write", s.save_chat)
        self._add(
            "research_creative",
            "按需检索爆款短故事/漫剧写法与读者点（本地+联网）",
            "read",
            self.research_creative,
        )
        self._add("search_local", "本地检索技能/情报/书架", "read", self.search_local)
        self._add("search_web", "联网检索摘要（Bing CN）", "read", self.search_web)

        self._add(
            "get_chapter",
            "取某一章；没有则报错",
            "read",
            self.get_chapter,
        )
        self._add(
            "get_chapter_bundle",
            "写章前打包：细纲、相关人物、伏笔、短记忆、上章结尾",
            "read",
            self.get_chapter_bundle,
        )
        self._add("apply_architecture", "把架构结果写进书况", "write", self.apply_architecture)
        self._add("append_volume", "追加一卷", "write", self.append_volume)
        self._add("append_arc", "追加一弧并结束上一弧", "write", self.append_arc)
        self._add("apply_outlines", "合并细纲到章节表", "write", self.apply_outlines)
        self._add(
            "prune_future_outlines",
            "清掉超前未写细纲，保证每章按定稿后现编",
            "write",
            self.prune_future_outlines,
        )
        self._add("save_draft", "写入章节草稿", "write", self.save_draft)
        self._add("save_review", "写入审查结果", "write", self.save_review)
        self._add("save_revision", "写入改写正文", "write", self.save_revision)
        self._add("unlock_chapter", "解锁已定稿章节", "write", self.unlock_chapter)
        self._add("apply_commit", "定稿并回写人物/背景/伏笔/记忆", "write", self.apply_commit)
        self._add("patch_novel_fields", "手改书的字段", "write", self.patch_novel_fields)

        self._add("video_status", "读短篇视频项目进度", "read", self.video_status)
        self._add("video_open", "打开/创建短篇视频项目", "write", self.video_open)
        self._add("video_run_director", "导演提纯+时长建议", "write", self.video_run_director)
        self._add("video_confirm", "人确认提纯并建剧组队列", "write", self.video_confirm)
        self._add("video_queue_step", "推进视频队列若干步", "write", self.video_queue_step)
        self._add("video_retry_clip", "单片从某步重跑入队", "write", self.video_retry_clip)
        self._add("video_generate_episode", "一键生成某一集", "write", self.video_generate_episode)
        self._add("video_sync_episodes", "从剧本同步集列表", "write", self.video_sync_episodes)
        self._add("video_save_screenplay", "保存可编辑视频剧本", "write", self.video_save_screenplay)
        self._add("video_screenplay_clip", "改写/再生成剧本片", "write", self.video_screenplay_clip)
        self._add("video_export", "打包视频导出 zip", "write", self.video_export)

        # —— 对话总控/短剧工具：真实任务快照、检索（含向量库）、改书改视频、确认卡 ——
        self._add(
            "chat_task_snapshot",
            "读取当前作品真实任务快照（进度/阶段/队列/本地·API/预算/失败/可执行操作）",
            "read",
            self.chat_task_snapshot,
        )
        self._add("chat_recent_logs", "读取当前任务近期输出日志与错误摘要", "read", self.chat_recent_logs)
        self._add(
            "chat_clips_table",
            "读取镜头列表/表格（可按集/状态/引擎/人物/仅失败过滤）",
            "read",
            self.chat_clips_table,
        )
        self._add("chat_clip_detail", "读取单个镜头详情（画面/台词/人物/绑定/预览资源）", "read", self.chat_clip_detail)
        self._add(
            "chat_keyword_search",
            "作品关键词检索（章节/大纲/设定/镜头/历史对话，带出处）",
            "read",
            self.chat_keyword_search,
        )
        self._add(
            "chat_vector_search",
            "作品向量检索（每作品独立向量库，带出处：章节号/镜号/对话位置）",
            "read",
            self.chat_vector_search,
        )
        self._add(
            "chat_hybrid_search",
            "作品混合检索（关键词+向量），精确 ID/编号优先走直接查询",
            "read",
            self.chat_hybrid_search,
        )
        self._add(
            "chat_task_control",
            "任务控制：pause/resume/skip/stop/retry_failed/clear_queue/refresh",
            "write",
            self.chat_task_control,
        )
        self._add(
            "chat_request_confirm",
            "为高风险/批量操作生成确认卡（停任务/清队列/批量重跑/改路由）",
            "write",
            self.chat_request_confirm,
        )
        self._add("chat_patch_book", "修改作品字段/章节（改前自动留快照）", "write", self.chat_patch_book)
        self._add("chat_patch_clip", "修改单个镜头字段（改前自动留快照）", "write", self.chat_patch_clip)
        self._add("chat_update_routing", "修改视频路由策略/单集预算", "write", self.chat_update_routing)
        self._add("chat_reset_circuit", "重置视频 API 熔断器", "write", self.chat_reset_circuit)
        self._add("chat_retry_failed", "重试全部失败镜头", "write", self.chat_task_control_retry)
        self._add("chat_clear_queue", "清空视频队列未执行步骤", "write", self.chat_clear_queue)
        self._add("chat_list_snapshots", "列出作品可撤回快照", "read", self.chat_list_snapshots)

    def get_chapter(self, novel_id: str, number: int) -> dict:
        novel = self.store.load_novel(novel_id)
        for chapter in novel["chapters"]:
            if chapter["number"] == number:
                return {"novel": novel, "chapter": chapter}
        raise RuntimeError(f"没有第 {number} 章细纲。先生成章节目录。")

    def get_chapter_bundle(self, novel_id: str, number: int) -> dict:
        data = self.get_chapter(novel_id, number)
        novel, chapter = data["novel"], data["chapter"]
        names = set((chapter.get("outline") or {}).get("characters") or [])
        characters = [
            item
            for item in novel["memory"].get("characters") or []
            if not names or item.get("name") in names
        ]
        prev = ""
        prev_handoff = None
        for item in novel["chapters"]:
            if item["number"] == number - 1:
                prev = (item.get("text") or "")[-800:]
                if isinstance(item.get("handoff"), dict):
                    prev_handoff = item["handoff"]
                break
        from app.prompts import chapter_digest, recent_digests

        return {
            "novel_id": novel_id,
            "chapter": chapter,
            "characters": characters,
            "world_facts": (novel["memory"].get("world_facts") or [])[-10:],
            "foreshadowing": [
                h
                for h in novel["memory"].get("foreshadowing") or []
                if h.get("status") != "closed"
            ],
            "short_term": novel["memory"].get("short_term") or "",
            "previous_ending": prev,
            "previous_handoff": prev_handoff,
            "recent_chapters": [
                d for d in recent_digests(novel, 8) if d.get("number") != number
            ],
            "related_chapters": self.recommend_related_chapters(novel, number),
            "compass": novel.get("compass") or {},
            "active_arc": next(
                (a for a in reversed(novel.get("arcs") or []) if a.get("status") == "active"),
                (novel.get("arcs") or [None])[-1] if novel.get("arcs") else None,
            ),
        }

    def recommend_related_chapters(self, novel: dict, number: int, limit: int = 5) -> list[dict]:
        """Pick committed chapters by cast/foreshadowing; always keep recent priors."""
        from app.prompts import chapter_digest

        chapter = next((ch for ch in novel["chapters"] if ch["number"] == number), None)
        if not chapter:
            return []
        outline = chapter.get("outline") or {}
        cast = {name for name in (outline.get("characters") or []) if name}
        payoff = " ".join(outline.get("foreshadow_payoff") or [])
        plant = " ".join(outline.get("foreshadow_plant") or [])
        open_hooks = [
            h
            for h in novel["memory"].get("foreshadowing") or []
            if h.get("status") != "closed"
        ]
        scored: list[tuple[int, dict]] = []
        by_number: dict[int, dict] = {}
        for ch in novel["chapters"]:
            if ch["number"] >= number or ch.get("status") != "committed":
                continue
            score = 0
            reasons: list[str] = []
            ch_cast = set((ch.get("outline") or {}).get("characters") or [])
            overlap = cast & ch_cast
            if overlap:
                score += 3 * len(overlap)
                reasons.append("人物:" + ",".join(sorted(overlap)[:3]))
            for person in novel["memory"].get("characters") or []:
                if person.get("name") in cast and number != ch["number"]:
                    if ch["number"] in (person.get("chapters") or []):
                        score += 2
                        reasons.append(f"履历:{person.get('name')}")
            for hook in open_hooks:
                hook_ch = int(hook.get("chapter") or 0)
                content = hook.get("content") or ""
                if hook_ch == ch["number"]:
                    score += 4
                    reasons.append(f"伏笔:{hook.get('id')}")
                elif content and (content in payoff or content in plant):
                    score += 2
                    reasons.append(f"伏笔呼应:{hook.get('id')}")
            # always keep immediate prior chapters visible
            gap = number - ch["number"]
            if gap == 1:
                score += 8
                reasons.append("紧邻上一章")
            elif gap <= 3:
                score += 5
                reasons.append("近章")
            elif gap <= 6:
                score += 2
                reasons.append("近期")
            if ch.get("handoff"):
                score += 1
            if ch.get("summary"):
                score += 1
            if score <= 0:
                continue
            digest = chapter_digest(ch)
            item = {
                "number": ch["number"],
                "title": digest.get("title") or "",
                "summary": digest.get("summary") or "",
                "plan_next": digest.get("plan_next") or "",
                "next_must_do": digest.get("next_must_do") or "",
                "location_hint": digest.get("location_hint") or "",
                "score": score,
                "why": list(dict.fromkeys(reasons))[:4],
            }
            scored.append((score, item))
            by_number[ch["number"]] = item
        scored.sort(key=lambda item: (-item[0], -item[1]["number"]))
        picked = [item[1] for item in scored[:limit]]
        # ensure last 3 committed priors are present even if limit fills with older hits
        priors = [
            ch
            for ch in novel["chapters"]
            if ch["number"] < number and ch.get("status") == "committed"
        ][-3:]
        for ch in priors:
            if any(p["number"] == ch["number"] for p in picked):
                continue
            picked.append(by_number.get(ch["number"]) or {
                **chapter_digest(ch),
                "score": 1,
                "why": ["近章兜底"],
            })
        picked.sort(key=lambda item: item["number"])
        return picked[-limit:]

    def apply_architecture(self, novel_id: str, data: dict) -> dict:
        novel = self.store.load_novel(novel_id)
        if data.get("title"):
            novel["meta"]["title"] = data["title"]
        novel["architecture"] = {
            "core_seed": data.get("core_seed", ""),
            "style_notes": data.get("style_notes", ""),
            "world": data.get("world") or {},
            "characters": data.get("characters") or [],
        }
        if data.get("style_notes"):
            novel["meta"]["style"] = data["style_notes"]
        novel["compass"] = data.get("compass") or novel["compass"]
        first = data.get("first_volume") or {}
        if first:
            novel["volumes"] = [
                {
                    "index": 1,
                    "title": first.get("title", "第一卷"),
                    "theme": first.get("theme", ""),
                    "conflict": first.get("conflict", ""),
                    "events": first.get("events") or [],
                }
            ]
        first_arc = data.get("first_arc") or {}
        if first_arc:
            novel["arcs"] = [
                {
                    "index": 1,
                    "volume_index": 1,
                    "title": first_arc.get("title", "第一弧"),
                    "type": first_arc.get("type", "成长"),
                    "goal": first_arc.get("goal", ""),
                    "estimated_chapters": int(first_arc.get("estimated_chapters") or 5),
                    "key_turns": first_arc.get("key_turns") or [],
                    "status": "active",
                }
            ]
        novel["memory"]["characters"] = [
            {
                "name": item.get("name", ""),
                "role": item.get("role", ""),
                "identity": item.get("identity") or item.get("role") or "",
                "desire": item.get("desire", ""),
                "flaw": item.get("flaw", ""),
                "arc": item.get("arc", ""),
                "state": f"欲望：{item.get('desire', '')}；缺陷：{item.get('flaw', '')}",
                "weight": 5 if item.get("role") == "主角" else 3,
                "chapters": [],
            }
            for item in novel["architecture"]["characters"]
            if item.get("name")
        ]
        world = novel["architecture"].get("world") or {}
        facts = []
        if world.get("setting"):
            facts.append({"id": "W0", "content": f"舞台：{world['setting']}", "chapter": 0})
        for i, rule in enumerate(world.get("rules") or [], start=1):
            facts.append({"id": f"W0-{i}", "content": f"规则：{rule}", "chapter": 0})
        novel["memory"]["world_facts"] = facts
        return self.store.save_novel(novel)

    def append_volume(self, novel_id: str, data: dict) -> dict:
        novel = self.store.load_novel(novel_id)
        novel["volumes"].append(
            {
                "index": len(novel["volumes"]) + 1,
                "title": data.get("title", f"第{len(novel['volumes']) + 1}卷"),
                "theme": data.get("theme", ""),
                "conflict": data.get("conflict", ""),
                "events": data.get("events") or [],
            }
        )
        return self.store.save_novel(novel)

    def append_arc(self, novel_id: str, data: dict) -> dict:
        novel = self.store.load_novel(novel_id)
        for arc in novel.get("arcs") or []:
            if arc.get("status") == "active":
                arc["status"] = "done"
        novel.setdefault("arcs", []).append(
            {
                "index": len(novel["arcs"]) + 1,
                "volume_index": novel["volumes"][-1]["index"],
                "title": data.get("title", f"弧{len(novel['arcs']) + 1}"),
                "type": data.get("type", "成长"),
                "goal": data.get("goal", ""),
                "estimated_chapters": int(data.get("estimated_chapters") or 5),
                "key_turns": data.get("key_turns") or [],
                "status": "active",
            }
        )
        return self.store.save_novel(novel)

    def apply_outlines(self, novel_id: str, chapters_data: list[dict]) -> dict:
        novel = self.store.load_novel(novel_id)
        existing = {ch["number"]: ch for ch in novel["chapters"]}
        active_arc = next(
            (a for a in reversed(novel.get("arcs") or []) if a.get("status") == "active"),
            (novel.get("arcs") or [None])[-1] if novel.get("arcs") else None,
        )
        for item in chapters_data:
            number = int(item["number"])
            chapter = existing.get(number) or {
                "number": number,
                "title": "",
                "outline": {},
                "draft": "",
                "text": "",
                "plan_next": "",
                "review": None,
                "status": "planned",
                "arc_index": active_arc.get("index") if active_arc else None,
            }
            if chapter.get("status") == "committed":
                continue
            chapter["title"] = item.get("title") or chapter["title"]
            chapter["outline"] = {
                "beats": item.get("beats") or [],
                "characters": item.get("characters") or [],
                "foreshadow_plant": item.get("foreshadow_plant") or [],
                "foreshadow_payoff": item.get("foreshadow_payoff") or [],
                "why_new": item.get("why_new") or "",
            }
            chapter["status"] = "planned"
            if active_arc:
                chapter["arc_index"] = active_arc.get("index")
            existing[number] = chapter
        novel["chapters"] = [existing[n] for n in sorted(existing)]
        return self.store.save_novel(novel)

    def prune_future_outlines(self, novel_id: str, keep_next: bool = True) -> dict:
        """Drop uncommitted future outlines so the next chapter is planned after latest commits."""
        novel = self.store.load_novel(novel_id)
        committed_nums = [
            ch["number"] for ch in novel["chapters"] if ch.get("status") == "committed"
        ]
        next_num = (max(committed_nums) + 1) if committed_nums else 1
        keep_numbers = {next_num} if keep_next else set()
        changed = False
        kept: list[dict] = []
        for ch in novel["chapters"]:
            if ch.get("status") == "committed":
                kept.append(ch)
                continue
            has_body = bool(ch.get("text") or ch.get("draft"))
            if has_body or ch["number"] in keep_numbers:
                kept.append(ch)
                continue
            # discard unused ahead-of-time outlines
            changed = True
        if changed:
            novel["chapters"] = kept
            return self.store.save_novel(novel)
        return novel

    def save_draft(self, novel_id: str, number: int, data: dict) -> dict:
        packed = self.get_chapter(novel_id, number)
        novel, chapter = packed["novel"], packed["chapter"]
        new_text = data.get("text", "")
        old_text = str(chapter.get("text") or chapter.get("draft") or "").strip()
        # 最后一道护栏：模型偶尔只回摘要（甚至空串），绝不能用它覆盖已成型的正文。
        # 上层（ShortStoryAgent）还有一层同类判断，这里是兜底，防止别的调用方绕过。
        if old_text and len(str(new_text or "").strip()) < max(400, int(len(old_text) * 0.5)):
            return self.store.save_novel(novel)
        chapter["title"] = data.get("title") or chapter["title"]
        chapter["draft"] = new_text
        chapter["text"] = chapter["draft"]
        chapter["plan_next"] = data.get("plan_next", "")
        chapter["status"] = "drafted"
        chapter["review"] = None
        return self.store.save_novel(novel)

    def save_review(self, novel_id: str, number: int, data: dict) -> dict:
        packed = self.get_chapter(novel_id, number)
        novel, chapter = packed["novel"], packed["chapter"]
        review = {
            "pass": bool(data.get("pass")),
            "issues": data.get("issues") or [],
        }
        if isinstance(data.get("length"), dict):
            review["length"] = data["length"]
        chapter["review"] = review
        chapter["status"] = "reviewed"
        return self.store.save_novel(novel)

    def save_revision(self, novel_id: str, number: int, data: dict) -> dict:
        packed = self.get_chapter(novel_id, number)
        novel, chapter = packed["novel"], packed["chapter"]
        chapter["title"] = data.get("title") or chapter["title"]
        chapter["text"] = data.get("text", "")
        chapter["plan_next"] = data.get("plan_next", chapter.get("plan_next", ""))
        chapter["status"] = "revised"
        return self.store.save_novel(novel)

    def unlock_chapter(self, novel_id: str, number: int) -> dict:
        packed = self.get_chapter(novel_id, number)
        novel, chapter = packed["novel"], packed["chapter"]
        if chapter.get("status") == "committed":
            chapter["status"] = "revised"
        return self.store.save_novel(novel)

    def apply_commit(self, novel_id: str, number: int, data: dict) -> dict:
        from app.quality import chapter_length_report

        packed = self.get_chapter(novel_id, number)
        novel, chapter = packed["novel"], packed["chapter"]
        if not chapter.get("text"):
            raise RuntimeError("这一章还没有正文。")
        # First-time commit: hard gates. Re-commit (already committed) may refresh memory/handoff.
        if chapter.get("status") != "committed":
            length = chapter_length_report(novel, chapter)
            if not length.get("ok"):
                raise RuntimeError(length.get("reason") or "章长不足，不得定稿。")
            review = chapter.get("review") if isinstance(chapter.get("review"), dict) else None
            if not review or not review.get("pass"):
                raise RuntimeError("审校未通过，不得定稿。请先补写/改写并通过审校。")
        chapter["summary"] = data.get("summary", "")
        chapter["status"] = "committed"
        handoff = data.get("handoff") if isinstance(data.get("handoff"), dict) else {}
        chapter["handoff"] = {
            "reader_knows": handoff.get("reader_knows") or [],
            "what_changed": handoff.get("what_changed") or [],
            "open_question": handoff.get("open_question") or "",
            "next_must_do": handoff.get("next_must_do") or data.get("plan_next") or "",
        }
        chapter["pending_updates"] = {
            "character_updates": data.get("character_updates") or [],
            "world_fact_updates": data.get("world_fact_updates") or [],
            "foreshadow_updates": data.get("foreshadow_updates") or [],
            "handoff": chapter["handoff"],
        }
        novel["memory"]["short_term"] = data.get("short_term") or novel["memory"]["short_term"]
        novel["memory"]["last_handoff"] = {
            "chapter": number,
            **chapter["handoff"],
        }
        long_term = [item for item in novel["memory"]["long_term"] if item.get("chapter") != number]
        long_term.append({"chapter": number, "summary": chapter["summary"]})
        novel["memory"]["long_term"] = long_term
        self._merge_characters(novel, data.get("character_updates") or [], number)
        self._merge_facts(novel, data.get("world_fact_updates") or [], number)
        self._merge_hooks(novel, data.get("foreshadow_updates") or [], number)
        return self.store.save_novel(novel)

    def patch_novel_fields(self, novel_id: str, patch: dict) -> dict:
        novel = self.store.load_novel(novel_id)
        if patch.get("meta"):
            novel["meta"].update({k: v for k, v in patch["meta"].items() if v is not None})
        if "architecture" in patch and patch["architecture"] is not None:
            novel["architecture"] = patch["architecture"]
        if "compass" in patch and patch["compass"] is not None:
            novel["compass"] = patch["compass"]
        if "idea" in patch and patch["idea"] is not None:
            novel["idea"] = patch["idea"]
        if patch.get("characters") is not None:
            novel["memory"]["characters"] = patch["characters"]
        if patch.get("world_facts") is not None:
            novel["memory"]["world_facts"] = patch["world_facts"]
        if patch.get("foreshadowing") is not None:
            novel["memory"]["foreshadowing"] = patch["foreshadowing"]
        if patch.get("chapter_number") is not None:
            for chapter in novel["chapters"]:
                if chapter["number"] == patch["chapter_number"]:
                    if patch.get("chapter_text") is not None:
                        chapter["text"] = patch["chapter_text"]
                        if chapter.get("status") == "committed":
                            chapter["status"] = "revised"
                    if patch.get("chapter_title") is not None:
                        chapter["title"] = patch["chapter_title"]
                    if patch.get("chapter_outline") is not None:
                        chapter["outline"] = patch["chapter_outline"]
                    break
        return self.store.save_novel(novel)

    def _merge_characters(self, novel: dict, updates: list[dict], number: int) -> None:
        by_name = {
            item["name"]: item
            for item in novel["memory"].get("characters") or []
            if item.get("name")
        }
        for item in updates:
            name = (item.get("name") or "").strip()
            if not name:
                continue
            current = by_name.get(
                name,
                {
                    "name": name,
                    "role": "",
                    "identity": "",
                    "desire": "",
                    "flaw": "",
                    "arc": "",
                    "state": "",
                    "weight": 1,
                    "chapters": [],
                },
            )
            if item.get("state"):
                current["state"] = item["state"]
            if item.get("identity"):
                current["identity"] = item["identity"]
            if item.get("weight") is not None:
                current["weight"] = item["weight"]
            chapters = list(current.get("chapters") or [])
            if number not in chapters:
                chapters.append(number)
            current["chapters"] = chapters
            by_name[name] = current
        novel["memory"]["characters"] = list(by_name.values())

    def _merge_facts(self, novel: dict, updates: list[dict], number: int) -> None:
        facts = list(novel["memory"].get("world_facts") or [])
        by_id = {item["id"]: item for item in facts if item.get("id")}
        by_content = {item.get("content", "").strip(): item for item in facts}
        for item in updates:
            content = (item.get("content") or "").strip()
            if not content or content in by_content:
                continue
            fact_id = (item.get("id") or "").strip() or f"W{len(by_id) + 1}"
            if fact_id in by_id:
                fact_id = f"W{len(by_id) + 1}"
            entry = {"id": fact_id, "content": content, "chapter": item.get("chapter") or number}
            by_id[fact_id] = entry
            by_content[content] = entry
        novel["memory"]["world_facts"] = list(by_id.values())

    def _merge_hooks(self, novel: dict, updates: list[dict], number: int) -> None:
        by_id = {
            item["id"]: item
            for item in novel["memory"]["foreshadowing"]
            if item.get("id")
        }
        for item in updates:
            hook_id = (item.get("id") or "").strip()
            if not hook_id:
                continue
            current = by_id.get(
                hook_id,
                {"id": hook_id, "content": "", "status": "open", "chapter": number},
            )
            if item.get("content"):
                current["content"] = item["content"]
            if item.get("status") in {"open", "progress", "closed"}:
                current["status"] = item["status"]
            current["chapter"] = item.get("chapter") or number
            by_id[hook_id] = current
        novel["memory"]["foreshadowing"] = list(by_id.values())

    # ---- 对话总控 / 短剧工具 ----
    def chat_task_snapshot(self, novel_id: str = "", chat_id: str = "") -> dict:
        from app import chat_tasks

        chat = None
        if chat_id:
            try:
                chat = self.store.load_chat(chat_id)
            except Exception:
                chat = None
        return chat_tasks.task_snapshot(self.store, novel_id, chat)

    def chat_recent_logs(self, novel_id: str = "", limit: int = 80) -> dict:
        from app import chat_tasks

        return chat_tasks.recent_logs(self.store, novel_id, limit=int(limit or 80))

    def chat_clips_table(self, novel_id: str = "", **kwargs) -> dict:
        from app import chat_tasks

        return chat_tasks.clips_table(self.store, novel_id, **kwargs)

    def chat_clip_detail(self, novel_id: str = "", clip_id: str = "") -> dict:
        from app import chat_tasks

        return chat_tasks.clip_detail(self.store, novel_id, clip_id)

    def chat_keyword_search(self, novel_id: str = "", query: str = "", limit: int = 20) -> list:
        from app import chat_tasks

        return chat_tasks.keyword_search(self.store, novel_id, query, limit=int(limit or 20))

    def chat_vector_search(self, novel_id: str = "", query: str = "", top_k: int = 8) -> list:
        from app import chat_vectors

        return chat_vectors.search(self.store, novel_id, query, top_k=int(top_k or 8))

    def chat_hybrid_search(self, novel_id: str = "", query: str = "", limit: int = 10) -> list:
        from app import chat_tasks

        return chat_tasks.hybrid_search(self.store, novel_id, query, limit=int(limit or 10))

    def chat_task_control(self, novel_id: str = "", action: str = "refresh", **kwargs) -> dict:
        from app import chat_tasks

        return chat_tasks.task_control(
            self.store, novel_id, action, video_pipe=self._video, payload=kwargs or None
        )

    def chat_task_control_retry(self, novel_id: str = "") -> dict:
        return self.chat_task_control(novel_id, "retry_failed")

    def chat_clear_queue(self, novel_id: str = "") -> dict:
        return self.chat_task_control(novel_id, "clear_queue")

    def chat_request_confirm(
        self,
        chat_id: str = "",
        kind: str = "",
        title: str = "",
        summary: str = "",
        novel_id: str = "",
        payload: dict | None = None,
        changes: list | None = None,
        impact: str = "",
        cost: str = "",
        risk: str = "medium",
    ) -> dict:
        from app import chat_confirm

        card = chat_confirm.create_card(
            self.store,
            chat_id=chat_id,
            kind=kind,
            title=title or kind,
            summary=summary,
            novel_id=novel_id,
            payload=payload or {},
            changes=changes or [],
            impact=impact,
            cost=cost,
            risk=risk,
        )
        return chat_confirm.public_card(card)

    def chat_patch_book(self, novel_id: str = "", **fields) -> dict:
        from app import chat_confirm

        self.store.snapshot_novel(novel_id, label="chat-patch-book")
        return chat_confirm.apply_book_patch(self.store, novel_id, fields)

    def chat_patch_clip(self, novel_id: str = "", clip_id: str = "", **fields) -> dict:
        from app import chat_confirm

        self.store.snapshot_novel(novel_id, label="chat-patch-clip")
        payload = {"clip_id": clip_id, **fields}
        return chat_confirm.apply_clip_patch(self.store, novel_id, payload)

    def chat_update_routing(self, **fields) -> dict:
        cfg = self.store.load_settings() or {}
        vr = dict(cfg.get("video_routing") or {})
        applied = []
        for key, val in fields.items():
            if val is not None:
                vr[key] = val
                applied.append(key)
        self.store.save_settings({"video_routing": vr})
        return {"ok": True, "applied": applied}

    def chat_reset_circuit(self) -> dict:
        from app.video.provider_registry import get_routing_runtime

        get_routing_runtime().reset_circuit_breakers()
        return {"ok": True, "message": "已重置熔断器"}

    def chat_list_snapshots(self, novel_id: str = "") -> list:
        return self.store.list_snapshots(novel_id)

    def research_creative(self, query: str = "") -> dict:
        from app.searchkit import research_for_chat

        return research_for_chat(self.store, query or "")

    def search_local(self, query: str = "", limit: int = 8) -> list:
        from app.searchkit import search_local

        return search_local(self.store, query or "", limit=limit)

    def search_web(self, query: str = "", limit: int = 5) -> list:
        from app.searchkit import search_web

        return search_web(query or "", limit=limit)

    def _require_video(self):
        if self._video is None:
            raise RuntimeError("视频流水线未绑定。请重启面板。")
        return self._video

    def video_status(self, novel_id: str) -> dict:
        return self._require_video().status(novel_id)

    def video_open(self, novel_id: str) -> dict:
        return self._require_video().create_or_open(novel_id)

    def video_run_director(
        self,
        novel_id: str,
        episode_count: int | None = None,
        episode_sec: int | None = None,
        note: str = "",
    ) -> dict:
        return self._require_video().run_director(
            novel_id,
            episode_count=episode_count,
            episode_sec=episode_sec,
            note=note or "",
        )

    def video_confirm(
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
        return self._require_video().confirm_script(
            novel_id,
            accepted=accepted,
            total_sec=total_sec,
            episode_count=episode_count,
            aspect=aspect,
            resolution=resolution,
            style=style,
            video_kind=video_kind,
            notes=notes,
        )

    def video_queue_step(self, novel_id: str, *, max_steps: int = 1) -> dict:
        return self._require_video().process_queue(novel_id, max_steps=max_steps)

    def video_retry_clip(
        self,
        novel_id: str,
        *,
        ep: int,
        clip_id: str,
        from_step: str = "storyboard",
        note: str = "",
    ) -> dict:
        return self._require_video().retry_clip(
            novel_id, ep=ep, clip_id=clip_id, from_step=from_step, note=note or ""
        )

    def video_generate_episode(
        self, novel_id: str, *, ep: int, force: bool = False
    ) -> dict:
        return self._require_video().generate_episode(novel_id, ep=ep, force=force)

    def video_sync_episodes(self, novel_id: str, *, force: bool = False) -> dict:
        return self._require_video().sync_episodes_from_screenplay(novel_id, force=force)

    def video_save_screenplay(self, novel_id: str, screenplay: dict) -> dict:
        return self._require_video().save_screenplay(novel_id, screenplay)

    def video_screenplay_clip(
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
        regenerate: bool = False,
        from_step: str = "storyboard",
    ) -> dict:
        return self._require_video().update_screenplay_clip(
            novel_id,
            ep=ep,
            clip_id=clip_id,
            visual=visual,
            dialogue=dialogue,
            target_sec=target_sec,
            note=note or "",
            rewrite=rewrite,
            regenerate=regenerate,
            from_step=from_step,
        )

    def video_export(self, novel_id: str) -> dict:
        return self._require_video().export(novel_id)

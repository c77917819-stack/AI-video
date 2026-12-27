from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Iterator
from zoneinfo import ZoneInfo

from app.agents.base import SKILLS_DIR, Agent
from app.agents.chat_agents import (
    SHORT_DRAMA_SKILLS,
    get_chat_agent,
    mismatch_notice,
    resolve_chat_agent,
)
from app.llm import LLMError
from app.prompts import (
    CHAT_AGENT_SYSTEMS,
    CHAT_SYSTEM,
    SHORT_DRAMA_CHAT_SYSTEM,
    arc_user,
    architecture_user,
    batch_review_summary_user,
    commit_user,
    draft_user,
    idea_user,
    outlines_user,
    rename_title_user,
    review_user,
    revise_user,
    short_story_draft_user,
    short_story_plan_user,
    short_story_review_user,
    summarize_chat_user,
    summarize_short_drama_user,
    volume_user,
)
from app.tools.kit import ToolKit

_TZ_SH = ZoneInfo("Asia/Shanghai")
_CHAT_CONSULT_LOG = Path("/tmp/chat-consult.log")


def _chat_consult_log(msg: str) -> None:
    """Always-on consult trace (panel stdout + /tmp/chat-consult.log)."""
    stamp = datetime.now(_TZ_SH).strftime("%Y-%m-%d %H:%M:%S Asia/Shanghai")
    line = f"[{stamp}] {msg}"
    print(line, flush=True)
    try:
        with _CHAT_CONSULT_LOG.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass
    try:
        from app import runlog

        runlog.log(msg, kind="agent")
    except Exception:
        pass

# 闲聊默认只用 ideation；命中关键词再叠人设/世界观/架构/番茄短篇/检索
_CHAT_SKILL_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("番茄", "短篇", "完结", "分章", "一万字", "短故事"), "short_story.md"),
    (("人设", "人物", "角色", "主角", "配角", "反派"), "characters.md"),
    (("世界观", "设定", "体系", "规则", "修炼", "力量体系"), "worldbuilding.md"),
    (("框架", "架构", "大纲", "卖点", "冲突", "分析创意", "立意", "开书"), "architecture.md"),
    (
        (
            "搜索",
            "查一下",
            "联网",
            "检索",
            "搜一下",
            "新闻",
            "最新",
            "爆款",
            "漫剧",
            "短剧",
            "读者多",
            "为什么火",
            "为什么好看",
            "写法",
            "特性",
            "市场",
            "流行",
            "几点",
            "现在时间",
            "今天几号",
        ),
        "research.md",
    ),
)


class IdeationAgent(Agent):
    name = "ideation"
    skill_file = "ideation.md"
    model_role = "write"
    allowed_tools = (
        "get_chat",
        "load_chat",
        "save_chat",
        "new_chat",
        "create_novel",
        "get_novel",
        "save_novel",
        "research_creative",
        "search_local",
        "search_web",
        # 总控 / 短剧共用的任务、检索、修改工具（方案 §6/§7/§8）
        "chat_task_snapshot",
        "chat_recent_logs",
        "chat_clips_table",
        "chat_clip_detail",
        "chat_keyword_search",
        "chat_vector_search",
        "chat_hybrid_search",
        "chat_task_control",
        "chat_request_confirm",
        "chat_patch_book",
        "chat_patch_clip",
        "chat_update_routing",
        "chat_reset_circuit",
        "chat_retry_failed",
        "chat_clear_queue",
        "chat_list_snapshots",
    )

    @staticmethod
    def _read_skill(name: str) -> str:
        path = SKILLS_DIR / name
        return path.read_text(encoding="utf-8") if path.is_file() else ""

    def _chat_system(self, user_text: str, *, agent: str | None = None) -> tuple[str, list[str]]:
        """按 @选择 的对话 Agent 组装系统提示。

        - short_drama：独立短剧编剧技能（4 个 short_drama_*.md），不挂番茄短篇规范；
        - short_story：番茄短篇规范 + short_story.md；
        - serial / worldbuilding / episode_plan：各自技能，不挂番茄短篇；
        - advisor（未输入 @ 的默认路由）：保持原行为（常驻番茄短篇要点）。
        始终挂系统时钟；联网/检索意图再按需挂 research.md。
        """
        from app.contextkit import clock_block
        from app.fanqie_rules import chat_rules_brief

        meta = resolve_chat_agent(agent, user_text)
        aid = meta["id"]
        text = user_text or ""
        research_keys = ("搜索", "查一下", "联网", "检索", "搜一下", "新闻", "最新", "爆款", "市场", "流行", "写法")

        if aid == "short_drama":
            parts = [SHORT_DRAMA_CHAT_SYSTEM, clock_block()]
            used: list[str] = []
            for name in SHORT_DRAMA_SKILLS:
                body = self._read_skill(name)
                if body:
                    parts.append(f"【独立技能 · {name}】\n{body}")
                    used.append(name)
            if any(k in text for k in research_keys):
                body = self._read_skill("research.md")
                if body:
                    parts.append(f"【按需技能 · research.md】\n{body}")
                    used.append("research.md")
            return "\n\n".join(p for p in parts if p.strip()), used

        if aid == "advisor":
            # 总控：全局意图路由 + 任务/数据工具技能；按关键词按需挂创作技能。
            parts = [
                CHAT_SYSTEM,
                clock_block(),
                self.skill or self._read_skill("ideation.md"),
            ]
            used: list[str] = ["ideation.md"]
            if agent is None:
                # 兼容未显式指定 Agent 的旧调用（默认创意顾问老行为：常驻短篇要点）
                parts.append(chat_rules_brief())
                used.append("short_story.md")
                short_body = self._read_skill("short_story.md")
                if short_body:
                    parts.append(f"【常驻技能 · short_story.md】\n{short_body}")
                for keys, skill_name in _CHAT_SKILL_RULES:
                    if any(k in text for k in keys):
                        body = self._read_skill(skill_name)
                        if body and skill_name not in used:
                            parts.append(f"【按需技能 · {skill_name}】\n{body}")
                            used.append(skill_name)
                return "\n\n".join(p for p in parts if p.strip()), used
            for name in (
                "chat_director.md",
                "task_control.md",
                "book_edit.md",
                "video_edit.md",
                "reply_blocks.md",
                "retrieval_rules.md",
            ):
                body = self._read_skill(name)
                if body and name not in used:
                    parts.append(f"【总控技能 · {name}】\n{body}")
                    used.append(name)
            for keys, skill_name in _CHAT_SKILL_RULES:
                if any(k in text for k in keys):
                    body = self._read_skill(skill_name)
                    if body and skill_name not in used:
                        parts.append(f"【按需技能 · {skill_name}】\n{body}")
                        used.append(skill_name)
                        if skill_name == "short_story.md":
                            parts.append(chat_rules_brief())
            return "\n\n".join(p for p in parts if p.strip()), used

        # 其它明确选中的 Agent（番茄短篇 / 长篇小说 / 世界观人设 / 集数规划）
        parts = [CHAT_AGENT_SYSTEMS.get(aid) or CHAT_SYSTEM, clock_block()]
        used = []
        skill_names = list(meta.get("skills") or [])
        if aid == "short_story":
            parts.append(chat_rules_brief())
        for name in skill_names:
            body = self._read_skill(name)
            if body and name not in used:
                parts.append(f"【{meta['label']}技能 · {name}】\n{body}")
                used.append(name)
        # 只在本 Agent 技能范围内；检索意图额外挂 research.md
        if any(k in text for k in research_keys) and "research.md" not in used:
            body = self._read_skill("research.md")
            if body:
                parts.append(f"【按需技能 · research.md】\n{body}")
                used.append("research.md")
        return "\n\n".join(p for p in parts if p.strip()), used

    def _chat_messages(self, chat: dict, *, system: str) -> list[dict]:
        messages = [{"role": "system", "content": system}]
        for item in chat["messages"][-20:]:
            if item.get("role") in {"user", "assistant"}:
                messages.append({"role": item["role"], "content": item.get("content", "")})
        return messages

    def _research_context(self, user_text: str, *, force: bool = False) -> dict:
        """顾问检索：默认按 needs_research；force/明确「联网」时必搜网页。"""
        from app.contextkit import clock_block
        from app.searchkit import research_for_chat

        store = getattr(self.toolkit, "store", None)
        try:
            return research_for_chat(store, user_text, force=force)
        except Exception as exc:
            return {
                "used": False,
                "query": "",
                "hits": [],
                "brief": clock_block(),
                "skills": [],
                "clock": True,
                "error": f"{type(exc).__name__}: {exc}",
            }

    def _focus_novel(self) -> dict | None:
        store = getattr(self.toolkit, "store", None)
        if not store:
            return None
        try:
            items = store.list_novels() or []
            if not items:
                return None
            return store.load_novel(items[0]["id"])
        except Exception:
            return None

    def _agent_briefs(
        self, user_text: str, *, research: dict, novel: dict | None, agent: str | None = None
    ) -> dict:
        """咨询链路只跑当前 @选中的分析 Agent（默认 Ideation；短剧走 ShortDrama/EpisodePlan）。"""
        from app.fanqie_rules import chat_rules_brief

        agent_meta = resolve_chat_agent(agent, user_text)
        aid = agent_meta["id"]
        brief_key = agent_meta["brief_name"]
        agents: list[str] = [brief_key]
        briefs: dict[str, str] = {}
        timings: list[dict] = []
        meta = (novel or {}).get("meta") or {}
        novel_line = ""
        if novel:
            novel_line = (
                f"在办书：《{meta.get('title') or '未命名'}》·{meta.get('genre') or ''}·"
                f"{meta.get('format') or ''}·主题 {str(meta.get('topic') or '')[:80]}"
            )
        else:
            novel_line = "当前无打开的书（仅对话创意）。"
        research_snip = ""
        if research.get("hits"):
            research_snip = "；".join(
                f"{h.get('title')}" for h in (research.get("hits") or [])[:4] if h.get("title")
            )[:280]
        model_name = ""
        try:
            model_name = str(getattr(self.llm(), "model", "") or "")
        except Exception:
            model_name = ""

        # 总控处理任务/数据/操作类请求时，直接基于真实工具数据答复，不再多跑一轮创意分析 LLM。
        try:
            from app import chat_tasks as _ct

            if aid == "advisor" and (
                _ct.detect_task_intent(user_text)
                or _ct.detect_table_intent(user_text)
                or _ct.detect_action_request(user_text, "")
                or _ct.detect_search_intent(user_text)
            ):
                briefs[brief_key] = "（任务/数据/操作类请求：已由总控直接读取真实数据，无需额外创意分析。）"
                timings.append({"step": "ideation", "model": model_name or "write", "ms": 0, "ok": True, "skipped": True})
                return {
                    "agent": agent_meta,
                    "agents": agents,
                    "briefs": briefs,
                    "novel_line": novel_line,
                    "timings": timings,
                    "models": {"ideation": model_name},
                }
        except Exception:
            pass

        drama_skills = "\n\n".join(
            f"【{name}】\n{self._read_skill(name)}"
            for name in SHORT_DRAMA_SKILLS
            if self._read_skill(name)
        )
        if aid in {"short_drama", "episode_plan"}:
            sys_prompt = (
                "你是 ShortDrama Agent（短剧策划/集数规划分析）。用中文给出要点："
                "①一句话卖点/Logline ②集数 × 每集秒数（默认 20–30 集 × 60–120 秒）"
                "③分集节拍（逐集：标题/摘要/核心冲突/结尾钩子）④主要角色反差与音色建议 "
                "⑤主要场景/画幅风格 ⑥可拍性风险（人数/场景/单镜4–8秒/台词长度）。"
                "禁止写小说章节正文/成段散文，禁止 JSON。"
                + (f"\n\n{drama_skills}" if drama_skills else "")
            )
        elif aid == "short_story":
            sys_prompt = (
                "你是 Ideation Agent（番茄短篇创意分析）。输出中文要点："
                "①立意 ②主冲突 ③调性/风险 ④番茄短篇适配（字数/开篇钩子/分章完结/平台安全）。"
                "禁止写章节正文/开篇试写，禁止 JSON。"
                + f"\n\n{chat_rules_brief()}"
            )
        elif aid == "serial":
            sys_prompt = (
                "你是 Ideation Agent（长篇小说创意分析）。输出中文要点："
                "①立意 ②主冲突 ③调性/风险 ④连载主线与卷弧方向。"
                "禁止写章节正文/开篇试写，禁止 JSON。"
            )
        elif aid == "worldbuilding":
            sys_prompt = (
                "你是 Worldbuilding Agent（世界观/人设分析）。输出中文要点："
                "①世界观规则/势力 ②核心角色外貌服装性格与反差 ③人物关系与冲突。"
                "禁止写章节正文/开篇试写，禁止 JSON。"
            )
        else:
            fanqie = chat_rules_brief()
            sys_prompt = (
                "你是 Ideation Agent（创意分析）。输出中文要点："
                "①立意 ②主冲突 ③调性/风险 ④是否适合番茄短篇（字数/钩子/分章提醒）。"
                "禁止写章节正文/开篇试写，禁止 JSON。"
                + (f"\n\n{self.skill}" if self.skill else "")
                + f"\n\n{fanqie}"
            )

        t0 = time.perf_counter()
        try:
            briefs[brief_key] = self.ask_text(
                [
                    {"role": "system", "content": sys_prompt},
                    {
                        "role": "user",
                        "content": f"作者说：{user_text}\n{novel_line}\n联网摘要：{research_snip or '（暂无）'}",
                    },
                ],
                temperature=0.45,
            ).strip()
            ms = int((time.perf_counter() - t0) * 1000)
            timings.append({"step": "ideation", "model": model_name or "write", "ms": ms, "ok": True})
            _chat_consult_log(
                f"{aid} model={model_name or 'write'} "
                f"ms={ms} chars={len(briefs[brief_key])}"
            )
        except LLMError as exc:
            ms = int((time.perf_counter() - t0) * 1000)
            briefs[brief_key] = f"（{brief_key} 暂不可用：{exc}）"
            timings.append(
                {"step": "ideation", "model": model_name or "write", "ms": ms, "ok": False, "error": str(exc)[:120]}
            )
            _chat_consult_log(
                f"{aid} FAIL model={model_name or 'write'} ms={ms} err={exc}"
            )

        return {
            "agent": agent_meta,
            "agents": agents,
            "briefs": briefs,
            "novel_line": novel_line,
            "timings": timings,
            "models": {"ideation": model_name},
        }

    def _messages_unified(
        self,
        chat: dict,
        *,
        system: str,
        research: dict,
        agent_pack: dict,
        context_extra: str = "",
    ) -> list[dict]:
        from app.contextkit import clock_block

        messages = self._chat_messages(chat, system=system)
        research_brief = (research or {}).get("brief") or clock_block()
        briefs = (agent_pack or {}).get("briefs") or {}
        agent_block = "\n\n".join(
            f"【{name}】\n{text}" for name, text in briefs.items() if text
        )
        web_n = int((research or {}).get("web_hits") or 0)
        explicit = bool((research or {}).get("explicit_web"))
        fact_rule = (
            "作者要真实/联网：禁止「虚构设定」；只依据【联网摘要】；"
            f"本轮网页命中 {web_n} 条；无有效摘要就直说未命中，勿编造。\n"
            if explicit
            else "外部事实以检索为准；未检索到的不要假装网上查过。\n"
        )
        agent_meta = (agent_pack or {}).get("agent") or resolve_chat_agent(None, "")
        aid = agent_meta.get("id") or "advisor"
        label = agent_meta.get("label") or "顾问"
        if aid == "short_drama":
            tip = (
                "【硬流程】已跑：检索摘要（若有）→ 短剧策划分析 → 你答复。\n"
                f"{fact_rule}"
                "你只输出短剧编剧答复正文（不要写进度句、不要输出思考过程、不要写成散文）。\n"
                "【硬性输出：结构化项目底稿】必须按以下 Markdown 小节输出（有则写、无则略）：\n"
                "### 项目类型\n短剧\n"
                "### 集数 / 每集时长\n（如 24 集 × 90 秒）\n"
                "### Logline\n### 分集大纲\n"
                "Markdown 表格：集号 | 标题 | 摘要 | 核心冲突 | 结尾钩子\n"
                "### 主要角色清单\n表格：姓名 | 身份 | 外貌 | 服装 | 性格 | 音色建议\n"
                "### 主要场景清单\n表格：场景 | 视觉 | 光线/时段\n"
                "### 画幅 / 风格建议\n（16:9 / 9:16；真人写实 / 3D国漫）\n"
                "### 每集视觉锚点 / 关键道具 / 核心动作\n"
                "### 下一步\n"
                "单镜 4–8 秒、默认 6 秒；台词短促可配音；强钩子、快节奏、动作可视化、少抽象心理描写；"
                "不写整章正文/成段剧本，不输出 JSON；"
                "提示作者确认后点「根据对话创建短剧」落盘，再进视频工作室走：提纯 → 集解析 → 冻结设定 → 定妆 → 切片对镜。\n\n"
                f"{research_brief}\n\n"
                f"【短剧策划分析】\n{agent_block or '（无）'}\n"
                f"{(agent_pack or {}).get('novel_line') or ''}"
            )
        elif aid == "short_story":
            tip = (
                "【硬流程】已跑：检索摘要（若有）→ 番茄短篇创意分析 → 你答复。\n"
                f"{fact_rule}"
                "你只输出番茄短篇答复正文（不要写进度句、不要输出思考过程）。格式：\n"
                "### 核心冲突\n### 角色要点\n### 短篇结构建议\n### 建议（下一步）\n"
                "短篇规范内联进相关节；禁止开篇/章节正文；"
                "提示作者可点「根据对话创建短篇」落盘。\n\n"
                f"{research_brief}\n\n"
                f"【创意分析】\n{agent_block or '（无）'}\n"
                f"{(agent_pack or {}).get('novel_line') or ''}"
            )
        elif aid == "serial":
            tip = (
                "【硬流程】已跑：检索摘要（若有）→ 长篇小说创意分析 → 你答复。\n"
                f"{fact_rule}"
                "你只输出长篇策划答复正文（不要写进度句、不要输出思考过程）。格式：\n"
                "### 核心冲突\n### 角色要点\n### 主线与卷弧建议\n### 建议（下一步）\n"
                "禁止开篇/章节正文；提示作者可点「根据对话创建书」落盘。\n\n"
                f"{research_brief}\n\n"
                f"【创意分析】\n{agent_block or '（无）'}\n"
                f"{(agent_pack or {}).get('novel_line') or ''}"
            )
        elif aid == "episode_plan":
            tip = (
                "【硬流程】已跑：检索摘要（若有）→ 集数规划分析 → 你答复。\n"
                f"{fact_rule}"
                "你只输出集数规划答复正文（不要写进度句、不要输出思考过程）。格式：\n"
                "### 集数 / 每集时长\n### 分集节奏表（集号 | 标题 | 摘要 | 核心冲突 | 结尾钩子）\n"
                "### 节奏风险\n### 建议（下一步）\n"
                "禁止写整章正文/成段剧本；提示作者确认后可点「根据对话创建短剧」落盘。\n\n"
                f"{research_brief}\n\n"
                f"【集数规划分析】\n{agent_block or '（无）'}\n"
                f"{(agent_pack or {}).get('novel_line') or ''}"
            )
        elif aid == "advisor":
            tip = (
                "【硬流程】你是总控（默认对话 Agent）：先判断作者意图，再依据下方真实数据与检索结果直接答复/执行。\n"
                f"{fact_rule}"
                "你只输出总控答复正文（不要输出思考过程、不要输出 JSON）。规则：\n"
                "1) 先给结论和关键数字（进度/数量/时间/预算等必须来自【真实数据/检索结果】，禁止编造）。\n"
                "2) 任务进度/失败/队列/预算类问题：基于【任务快照】回答；已生成本轮进度条卡片，不要重复贴大段数字表。\n"
                "3) 需要改书/改视频/停任务/清队列：如果下方写明已生成确认卡，告知作者点卡片「确认执行」，不要声称已经执行；"
                "如果写明已直接修改，则确认改动并说明已自动留快照可撤回。\n"
                "4) 创作/写作类问题沿用创作小节（核心冲突/角色/结构/下一步）；需要剧本/短篇/长篇细做时建议切到 @短剧/@短篇/@长篇。\n"
                "5) 检索类问题必须附出处（章节号/镜号/对话位置）。\n\n"
                f"{research_brief}\n"
                f"{context_extra}\n\n"
                f"【总控分析参考】\n{agent_block or '（无）'}\n"
                f"{(agent_pack or {}).get('novel_line') or ''}"
            )
        else:
            tip = (
                "【硬流程】已跑：检索摘要（若有）→ 分析 → 你答复。\n"
                f"{fact_rule}"
                "你只输出答复正文（不要写进度句、不要输出思考过程）。\n\n"
                f"{research_brief}\n\n"
                f"{context_extra}\n\n"
                f"【分析】\n{agent_block or '（无）'}\n"
                f"{(agent_pack or {}).get('novel_line') or ''}"
            )
        tip = tip + self._depth_directive(chat, agent_id=aid)
        messages.insert(1, {"role": "system", "content": tip})
        return messages

    @staticmethod
    def _last_user_len(chat: dict) -> int:
        for item in reversed(chat.get("messages") or []):
            if item.get("role") == "user":
                return len(str(item.get("content") or ""))
        return 0

    def _depth_directive(self, chat: dict, *, agent_id: str | None = None) -> str:
        """作者一次贴几千字总纲时，禁止用三行套话糊弄。

        以前无论输入多长都只回「核心冲突 / 角色要点 / 建议」三小节，
        作者贴了整份项目总纲，得到 900 字模板，等于没读。
        """
        n = self._last_user_len(chat)
        if n < 1200:
            return ""
        if agent_id in {"short_drama", "episode_plan"}:
            return (
                "\n\n【本轮是长文总纲模式｜必须输出可直接进入流水线的结构化短剧底稿，不得压缩成三行】\n"
                f"作者这次输入了 {n} 字，是完整项目总纲。规则：\n"
                "1. 先给一句话判断：这份总纲最值钱的是什么、最适合的短剧结构是什么。\n"
                "2. 给出「项目类型：短剧」「集数 / 每集时长」：默认 20–30 集 × 60–120 秒，"
                "并结合原文体量判断合理集数；写清画幅（9:16 或 16:9）与风格建议（真人写实 / 3D国漫）。\n"
                "3. 输出 Logline（一句话卖点）。\n"
                "4. 必须输出分集大纲 Markdown 表格，正好覆盖 20–30 集"
                "（每集一行：集号｜标题｜摘要｜核心冲突｜结尾钩子）；"
                "标题要具体到事件，禁止「加压推进 / 冲突升级」这种占位词；每集结尾必须有钩子或反转。\n"
                "5. 必须输出主要角色清单表格（姓名｜身份｜外貌｜服装｜性格｜音色建议），"
                "体现高反差与记忆点。\n"
                "6. 必须输出主要场景清单（场景｜视觉｜光线/时段）、"
                "每集视觉锚点 / 关键道具 / 核心动作，并做可拍性检查。\n"
                "7. 最后给下一步：确认后点「根据对话创建短剧」，"
                "进入 提纯 → 集解析 → 冻结设定 → 定妆 → 切片对镜。\n"
                "8. 不要复述原文句子；要给出你自己的判断。按结构化底稿输出，不要写成散文。\n"
            )
        chapters = 20
        try:
            from app.fanqie_rules import as_int

            store = getattr(self.toolkit, "store", None)
            cfg = (store.load_settings() or {}) if store else {}
            chapters = max(4, as_int(cfg.get("book_chapters"), 20) or 20)
        except Exception:
            chapters = 20
        return (
            "\n\n【本轮是长文总纲模式｜必须逐项回应，不得压缩成三行】\n"
            f"作者这次输入了 {n} 字，是完整项目总纲。你的答复必须真的读进去，规则如下：\n"
            "1. 先给一句话判断：这份总纲最值钱的是什么、最危险的是什么。\n"
            "2. 逐条对照作者的「不能破的底线 / 人物 / 意象 / 结构」，指出哪条能立住、"
            "哪条在你的短篇体量里会塌，并说清塌在哪一步。\n"
            "3. 必须给出分章表：正好 "
            f"{chapters} 行，每行写「章号｜暂定标题｜核心事件｜结尾钩子」。"
            "标题要具体到情节，禁止「加压推进 / 冲突升级」这种占位词。\n"
            "4. 明确指出为了适配平台字数，哪些内容必须砍、哪些必须并章。\n"
            "5. 最后给下一步：点哪个按钮、会发生什么、大概花多久。\n"
            "6. 不要复述原文句子；要给出你自己的判断。"
            "总长度不少于 1200 字。宁可长，不要空。\n"
        )

    def _prepare_reply(
        self, text: str, *, agent: str | None = None
    ) -> tuple[str, list[str], dict, dict, list[str]]:
        """联网摘要 → 当前 Agent 分析 → 答复（默认顾问，@短剧 走短剧策划）。"""
        agent_meta = resolve_chat_agent(agent, text)
        system, used = self._chat_system(text, agent=agent_meta["id"])
        t_search = time.perf_counter()
        from app.searchkit import needs_explicit_web

        force_web = needs_explicit_web(text)
        research = self._research_context(text, force=force_web)
        search_ms = int((time.perf_counter() - t_search) * 1000)
        n_hits = len(research.get("hits") or [])
        _chat_consult_log(
            f"search force={int(force_web)} web={research.get('web_hits', 0)} "
            f"local={research.get('local_hits', 0)} ms={search_ms} hits={n_hits} "
            f"query={(research.get('query') or '')[:80]}"
        )
        research.setdefault("timings", [])
        research["timings"].append(
            {
                "step": "search",
                "ms": search_ms,
                "hits": n_hits,
                "web_hits": research.get("web_hits", 0),
                "local_hits": research.get("local_hits", 0),
                "force": force_web,
            }
        )
        if research.get("used") and "research.md" not in used:
            body = self._read_skill("research.md")
            if body:
                system = system + f"\n\n【按需技能 · research.md】\n{body}"
                used.append("research.md")
        # 咨询不再挂 writing.md（正文走创建书/短篇）
        used = [s for s in used if s != "writing.md"]
        novel = self._focus_novel()
        agent_pack = self._agent_briefs(text, research=research, novel=novel, agent=agent_meta["id"])
        for row in agent_pack.get("timings") or []:
            research["timings"].append(row)
        agents = list(agent_pack.get("agents") or [agent_meta["brief_name"]])
        return system, used, research, agent_pack, agents

    # ------------------------------------------------------------------
    # 对话流：真实数据上下文 / 富卡片 / 直接修改 / 排队 / 停止
    # ------------------------------------------------------------------

    def _store(self):
        return getattr(self.toolkit, "store", None)

    @staticmethod
    def _parse_ep_filter(text: str):
        import re as _re

        m = _re.search(r"第\s*(\d+)\s*集", text or "")
        if not m:
            m = _re.search(r"(?:^|[^A-Za-z0-9])E(\d{1,2})(?:_|集|\b)", text or "", _re.I)
        return int(m.group(1)) if m else None

    @staticmethod
    def _detect_direct_book_patch(text: str) -> dict:
        import re as _re

        t = str(text or "")
        patch: dict = {}
        m = _re.search(
            r"(?:书名|标题|名字)\s*(?:改成|改为|换成|设为|叫)\s*[《「『\"']?([^《》「」『』\"'\n，。！？]{1,40})",
            t,
        )
        if m:
            patch["title"] = m.group(1).strip()
        m = _re.search(r"(?:题材|类型)\s*(?:改成|改为|换成|设为)\s*([^\n，。！？]{1,20})", t)
        if m:
            patch["genre"] = m.group(1).strip()
        m = _re.search(r"风格\s*(?:改成|改为|换成|设为)\s*([^\n，。！？]{1,60})", t)
        if m:
            patch["style"] = m.group(1).strip()
        m = _re.search(r"主题\s*(?:改成|改为|换成|设为)\s*([^\n。！？]{1,120})", t)
        if m:
            patch["topic"] = m.group(1).strip()
        m = _re.search(
            r"第\s*(\d+)\s*章.{0,8}(?:正文|内容)?\s*(?:改成|改为|替换为|换成)[：:]?\s*([\s\S]{1,4000})",
            t,
        )
        if m:
            patch["chapter_number"] = int(m.group(1))
            patch["chapter_text"] = m.group(2).strip()
        return patch

    @staticmethod
    def _detect_routing_patch(text: str) -> dict:
        import re as _re

        t = str(text or "")
        patch: dict = {}
        m = _re.search(
            r"预算.{0,10}?(?:改成|改为|设为|调到|设置为)\s*([0-9]+(?:\.[0-9]+)?)",
            t,
        )
        if m:
            try:
                patch["budget_per_episode"] = float(m.group(1))
            except Exception:
                pass
        for key, label in (
            ("allow_complex_api", "复杂镜头直派"),
            ("allow_upgrade", "本地失败升级"),
            ("allow_fallback", "API 失败回退"),
        ):
            if label in t and _re.search(r"关闭|禁用|关掉", t):
                patch[key] = False
            elif label in t and _re.search(r"开启|打开|启用", t):
                patch[key] = True
        return patch

    @staticmethod
    def _detect_clip_patch(text: str) -> dict:
        import re as _re

        try:
            from app import chat_tasks
        except Exception:
            return {}
        cids = chat_tasks.detect_clip_ids(text)
        if not cids:
            return {}
        t = str(text or "")
        patch: dict = {"clip_id": cids[0]}
        m = _re.search(
            r"(?:台词|对白|对话)\s*(?:改成|改为|换成|设为)[：:]?\s*[「\"']?([^\n\"'」]{1,120})",
            t,
        )
        if m:
            patch["dialogue"] = m.group(1).strip()
        m = _re.search(
            r"(?:画面|分镜|镜头描述|视觉)\s*(?:改成|改为|换成|设为)[：:]?\s*([^\n]{1,300})",
            t,
        )
        if m:
            patch["visual"] = m.group(1).strip()
        m = _re.search(r"(?:时长|秒数)\s*(?:改成|改为|设为|调到)\s*([0-9]+(?:\.[0-9]+)?)\s*秒?", t)
        if m:
            try:
                patch["target_sec"] = max(1.0, min(15.0, float(m.group(1))))
            except Exception:
                pass
        return patch if len(patch) > 1 else {}

    def _context_and_blocks(
        self,
        chat: dict,
        text: str,
        agent_id: str,
        novel_id: str,
        chat_id: str,
        selection: dict | None = None,
    ) -> dict:
        """读取真实数据，返回给模型的上下文 + 要展示的富卡片块。"""
        import re as _re

        result = {
            "novel_id": "",
            "context_parts": [],
            "blocks": [],
            "steps": [],
            "snapshot": None,
            "snapshot_name": "",
        }
        store = self._store()
        if not store:
            return result
        try:
            from app import chat_confirm, chat_tasks
        except Exception:
            return result
        nid = chat_tasks.resolve_novel_id(store, novel_id, chat)
        result["novel_id"] = nid
        if not nid:
            result["context_parts"].append(
                "当前对话尚未绑定作品；若作者问任务/书/视频数据，请提示先在书架打开对应作品，禁止编造数字。"
            )
            return result
        is_ctrl = agent_id in {"advisor", "short_drama"}

        # 1) 任务快照（进度条 + 真实数字）
        snap = None
        if is_ctrl:
            try:
                snap = chat_tasks.task_snapshot(store, nid, chat)
                result["snapshot"] = snap
                if (
                    chat_tasks.detect_task_intent(text)
                    or snap.get("active")
                    or snap.get("status") in {"running", "paused", "error"}
                ):
                    result["blocks"].append(chat_tasks.progress_block(snap))
                result["context_parts"].append(
                    "【任务快照（真实数据，必须据此回答，禁止编造）】\n" + chat_tasks.task_progress_text(snap)
                )
                if chat_tasks.detect_task_intent(text):
                    logs = chat_tasks.recent_logs(store, nid, limit=60)
                    tail = "\n".join(
                        f"- {l['ts']} [{l['kind']}] {l['text']}"
                        for l in (logs.get("lines") or [])[-10:]
                    )
                    result["context_parts"].append(
                        f"【近期任务日志摘要】{logs.get('summary') or '（无错误）'}\n{tail}".strip()
                    )
                    result["steps"].append(
                        {
                            "name": "读取任务快照与日志",
                            "status": "done",
                            "ms": 40,
                            "detail": f"{snap.get('status_label')} {snap.get('percent')}% · 失败 {snap.get('failed_count')} 镜",
                        }
                    )
            except Exception as exc:  # noqa: BLE001
                result["context_parts"].append(f"（读取任务快照失败：{exc}）")

        # 2) 镜头列表表格
        if is_ctrl and chat_tasks.detect_table_intent(text):
            ep = self._parse_ep_filter(text)
            failed_only = bool(_re.search(r"失败|报错|出错", text)) and not bool(
                _re.search(r"全部|所有", text)
            )
            engine = (
                "api"
                if ("api" in text.lower() or "线上" in text)
                else ("local" if "本地" in text else "")
            )
            tbl = chat_tasks.clips_table(
                store, nid, ep=ep, only_failed=failed_only, engine=engine, limit=40
            )
            result["blocks"].append({"type": "table", "data": tbl})
            rows_txt = "\n".join(
                " | ".join(str(c) for c in r.get("cells", []))
                for r in (tbl.get("rows") or [])[:25]
            )
            result["context_parts"].append(
                f"【镜头列表（真实数据，共 {tbl.get('total', len(tbl.get('rows') or []))} 条）】\n"
                f"{tbl.get('note', '')}\n{rows_txt}"
            )
            result["steps"].append(
                {"name": "生成镜头列表", "status": "done", "ms": 30, "detail": tbl.get("note", "")}
            )

        # 3) 提到的镜头详情 + 预览
        cids = chat_tasks.detect_clip_ids(text)
        if is_ctrl and cids:
            for cid in cids[:3]:
                detail = chat_tasks.clip_detail(store, nid, cid)
                if detail.get("error"):
                    result["context_parts"].append(f"【镜头 {cid}】未找到：{detail.get('error')}")
                    continue
                result["blocks"].append(chat_tasks.preview_block(detail))
                shot = detail.get("shot") or {}
                result["context_parts"].append(
                    f"【镜头 {cid} 详情】第{detail.get('ep')}集 状态={detail.get('status')} 时长={shot.get('target_sec')}s\n"
                    f"画面：{shot.get('visual')}\n台词：{shot.get('dialogue')}\n"
                    f"人物：{'、'.join(shot.get('cast') or [])}\n"
                    f"引擎：{(detail.get('render_meta') or {}).get('video_engine') or '—'} · "
                    f"重做备注：{detail.get('rework_note') or '—'}"
                )
            result["steps"].append(
                {"name": "读取镜头详情", "status": "done", "ms": 25, "detail": "、".join(cids[:3])}
            )

        # 3b) 左侧当前选中项（章节 / 镜头 / 集）自动注入
        sel = selection if isinstance(selection, dict) else {}
        sel_kind = str(sel.get("kind") or "").strip().lower()
        if sel_kind == "chapter":
            try:
                ch_no = int(sel.get("chapter") or 0)
                novel = store.load_novel(nid)
                ch = next(
                    (c for c in (novel.get("chapters") or []) if int(c.get("number") or 0) == ch_no),
                    None,
                )
                if ch:
                    body_txt = str(ch.get("text") or ch.get("draft") or "").strip()
                    outline_txt = json.dumps(ch.get("outline") or {}, ensure_ascii=False) if ch.get("outline") else ""
                    result["context_parts"].append(
                        f"【当前选中章节】第{ch_no}章《{ch.get('title') or ''}》"
                        + (f" 细纲：{outline_txt[:300]}" if outline_txt else "")
                        + (f"\n正文节选：{body_txt[:1200]}" if body_txt else "\n（正文尚未生成）")
                    )
                    result["steps"].append(
                        {"name": "注入当前选中章节", "status": "done", "ms": 15, "detail": f"第{ch_no}章"}
                    )
            except Exception:
                pass
        elif sel_kind == "clip":
            try:
                sel_cid = str(sel.get("clip_id") or "").strip().upper()
                if sel_cid and sel_cid not in cids:
                    detail = chat_tasks.clip_detail(store, nid, sel_cid)
                    if not detail.get("error"):
                        result["blocks"].append(chat_tasks.preview_block(detail))
                        shot = detail.get("shot") or {}
                        result["context_parts"].append(
                            f"【当前选中镜头】{sel_cid} 第{detail.get('ep')}集 状态={detail.get('status')} 时长={shot.get('target_sec')}s\n"
                            f"画面：{shot.get('visual')}\n台词：{shot.get('dialogue')}\n"
                            f"人物：{'、'.join(shot.get('cast') or [])}"
                        )
                        result["steps"].append(
                            {"name": "注入当前选中镜头", "status": "done", "ms": 15, "detail": sel_cid}
                        )
            except Exception:
                pass
        elif sel_kind == "episode":
            try:
                ep_no = int(sel.get("ep") or 0)
                proj = chat_tasks.load_project(store, nid) or {}
                ep_obj = next(
                    (e for e in (proj.get("episodes") or []) if int(e.get("index") or 0) == ep_no),
                    None,
                )
                if ep_obj:
                    n_clips = len(ep_obj.get("clips") or [])
                    result["context_parts"].append(
                        f"【当前选中集】第{ep_no}集《{ep_obj.get('title') or ''}》 共 {n_clips} 镜 状态={ep_obj.get('status') or '—'}"
                    )
                    result["steps"].append(
                        {"name": "注入当前选中集", "status": "done", "ms": 12, "detail": f"第{ep_no}集"}
                    )
            except Exception:
                pass

        # 4) 向量 + 关键词混合检索（带出处）
        hits = []
        try:
            hits = chat_tasks.hybrid_search(store, nid, text, limit=6)
        except Exception:
            hits = []
        if hits:
            lines = [f"- [{h.get('ref_label')}] {h.get('text')}" for h in hits]
            result["context_parts"].append(
                "【作品检索结果（向量+关键词，结果必须带出处引用）】\n" + "\n".join(lines)
            )
            if is_ctrl and (
                chat_tasks.detect_search_intent(text)
                or _re.search(r"第\s*\d+\s*章|第几章|哪里|在哪|改过|写过", text)
            ):
                result["blocks"].append(chat_tasks.search_block("检索结果（带出处）", hits))
            result["steps"].append(
                {"name": "向量+关键词检索", "status": "done", "ms": 35, "detail": f"命中 {len(hits)} 条"}
            )

        # 5) 高风险 / 批量操作 → 确认卡
        if is_ctrl:
            action_spec = chat_tasks.detect_action_request(text, nid)
            if action_spec:
                try:
                    card = chat_confirm.build_action_card(store, chat_id, action_spec, nid)
                    result["blocks"].append(chat_confirm.public_card(card))
                    result["context_parts"].append(
                        f"【已生成确认卡】{action_spec.get('title')}：请告知作者核对后点「确认执行」，不要声称已经执行。"
                    )
                    result["steps"].append(
                        {
                            "name": "生成操作确认卡",
                            "status": "done",
                            "ms": 10,
                            "detail": str(action_spec.get("title") or ""),
                        }
                    )
                except Exception as exc:  # noqa: BLE001
                    result["context_parts"].append(f"（生成确认卡失败：{exc}）")

            routing_patch = self._detect_routing_patch(text)
            if routing_patch:
                before_cfg = (store.load_settings() or {}).get("video_routing") or {}
                changes = [
                    {"label": k, "before": str(before_cfg.get(k)), "after": str(v)}
                    for k, v in routing_patch.items()
                ]
                card = chat_confirm.create_card(
                    store,
                    chat_id=chat_id,
                    kind="update_routing",
                    title="调整视频路由 / 预算",
                    summary="修改视频路由策略或单集预算上限。",
                    novel_id=nid,
                    payload=routing_patch,
                    changes=changes,
                    impact="仅影响后续新入队的渲染任务；进行中的批次不受影响。",
                    risk="medium",
                )
                result["blocks"].append(chat_confirm.public_card(card))
                result["context_parts"].append(
                    "【已生成确认卡】调整路由/预算：请告知作者核对后点「确认执行」，不要声称已经执行。"
                )
                result["steps"].append(
                    {"name": "生成路由修改确认卡", "status": "done", "ms": 10, "detail": str(routing_patch)}
                )

            if agent_id == "advisor":
                clip_patch = self._detect_clip_patch(text)
                if clip_patch:
                    detail = chat_tasks.clip_detail(store, nid, clip_patch["clip_id"])
                    shot = detail.get("shot") or {}
                    changes = []
                    for key, label in (("visual", "画面"), ("dialogue", "台词"), ("target_sec", "时长")):
                        if key in clip_patch:
                            changes.append(
                                {
                                    "label": f"{clip_patch['clip_id']} {label}",
                                    "before": str(shot.get(key) or ""),
                                    "after": str(clip_patch[key]),
                                }
                            )
                    card = chat_confirm.create_card(
                        store,
                        chat_id=chat_id,
                        kind="patch_clip",
                        title=f"修改镜头 {clip_patch['clip_id']}",
                        summary="修改单个镜头字段（修改前自动留快照）。",
                        novel_id=nid,
                        payload=clip_patch,
                        changes=changes,
                        impact="只改分镜/剧本字段；不重跑不会立刻消耗 GPU。",
                        risk="medium",
                    )
                    result["blocks"].append(chat_confirm.public_card(card))
                    result["context_parts"].append(
                        f"【已生成确认卡】修改镜头 {clip_patch['clip_id']}：请告知作者核对后点「确认执行」，不要声称已经执行。"
                    )

                # 低风险单字段直接修改：改前自动留快照
                patch = self._detect_direct_book_patch(text)
                if patch:
                    try:
                        novel = store.load_novel(nid)
                        old_meta = novel.get("meta") or {}
                        old_chapter = {}
                        ch_no = int(patch.get("chapter_number") or 0)
                        if ch_no:
                            for ch in novel.get("chapters") or []:
                                if int(ch.get("number") or 0) == ch_no:
                                    old_chapter = ch
                                    break
                        snap_meta = store.snapshot_novel(nid, label="chat-direct-patch")
                        applied = chat_confirm.apply_book_patch(store, nid, patch)
                        names = {
                            "title": "书名",
                            "genre": "题材",
                            "style": "风格",
                            "topic": "主题",
                        }
                        changes = []
                        for key, val in patch.items():
                            if key == "chapter_number":
                                continue
                            if key == "chapter_text":
                                changes.append(
                                    {
                                        "label": f"第{ch_no}章正文",
                                        "before": str(old_chapter.get("text") or "")[:60] or "（空）",
                                        "after": str(val)[:80] + ("…" if len(str(val)) > 80 else ""),
                                    }
                                )
                            else:
                                changes.append(
                                    {
                                        "label": names.get(key, key),
                                        "before": str(old_meta.get(key) or "（空）"),
                                        "after": str(val),
                                    }
                                )
                        result["blocks"].append(
                            {
                                "type": "steps",
                                "data": {
                                    "title": "已直接修改并留快照（可撤回）",
                                    "summary": f"快照：{snap_meta.get('snapshot', '')}",
                                    "steps": [
                                        {
                                            "name": f"{c.get('label')}：{c.get('before')} → {c.get('after')}",
                                            "status": "done",
                                            "ms": 0,
                                            "detail": "",
                                        }
                                        for c in changes
                                    ],
                                },
                            }
                        )
                        result["snapshot_name"] = snap_meta.get("snapshot") or ""
                        result["context_parts"].append(
                            f"【已直接修改并留快照】字段：{', '.join(applied.get('applied') or [])}；"
                            f"快照 {snap_meta.get('snapshot', '')}，可撤回。请在答复中确认已改。"
                        )
                        result["steps"].append(
                            {
                                "name": "修改作品数据并留快照",
                                "status": "done",
                                "ms": 30,
                                "detail": ", ".join(applied.get("applied") or []),
                            }
                        )
                        result["snapshot"] = chat_tasks.task_snapshot(store, nid, chat)
                    except Exception as exc:  # noqa: BLE001
                        result["context_parts"].append(f"【直接修改失败】{exc}；请如实告知作者。")
        return result

    def _stream_one_round(
        self,
        chat: dict,
        text: str,
        agent_meta: dict,
        chat_id: str,
        *,
        novel_id: str,
        round_no: int = 0,
        selection: dict | None = None,
    ):
        """执行一轮：检索/分析 → 真实数据上下文 → meta/block/token → 保存。返回结果 dict。"""
        from app import chat_runtime as runtime
        from app.contextkit import answer_clock_plain, is_pure_clock_question

        if is_pure_clock_question(text):
            reply = answer_clock_plain()
            yield {
                "event": "meta",
                "agent": agent_meta["label"],
                "agent_id": agent_meta["id"],
                "agents": [agent_meta["brief_name"]],
                "skills": [],
                "followup": round_no > 0,
                "research": {
                    "used": True,
                    "query": "system_clock_Asia/Shanghai",
                    "sources": ["system_clock:Asia/Shanghai"],
                },
            }
            yield {"event": "token", "text": reply}
            chat["messages"].append(
                {
                    "role": "assistant",
                    "content": reply,
                    "agent": agent_meta["label"],
                    "agent_id": agent_meta["id"],
                    "agents": [agent_meta["brief_name"]],
                    "skills": [],
                    "blocks": [],
                }
            )
            chat["last_research"] = {
                "query": "system_clock_Asia/Shanghai",
                "sources": ["Asia/Shanghai 系统时钟"],
                "clock": True,
            }
            saved = self.use("save_chat", chat=chat)
            return {"chat": saved, "aborted": False, "steps": []}

        from app.searchkit import needs_explicit_web, needs_research, rewrite_query

        # 还没开始输出最终回复时收到的排队消息：并入本轮一起答
        queued = runtime.drain_queue(chat_id)
        if queued:
            merged_msgs = []
            for q in queued:
                item = {"role": "user", "content": q["text"]}
                chat["messages"].append(item)
                merged_msgs.append(item)
            chat["queued_messages"] = []
            self.use("save_chat", chat=chat)
            text = text + "\n" + "\n".join(q["text"] for q in queued)
            yield {"event": "queued_merged", "messages": merged_msgs, "note": "排队消息已并入本轮一起回复"}

        # 短跟进（如「不要虚构，要真实」）拼上一条用户原话再检索
        search_text = text
        if len(rewrite_query(text)) < 8 or (
            needs_research(text)
            and not any(c.isalnum() or ("\u4e00" <= c <= "\u9fff") for c in rewrite_query(text))
        ):
            prev_users = [
                m.get("content") or ""
                for m in (chat.get("messages") or [])
                if m.get("role") == "user"
            ]
            if len(prev_users) >= 2 and "\n" not in str(text) and len(text) < 80:
                search_text = f"{prev_users[-2]}\n{text}"

        force_web = needs_explicit_web(text) or needs_explicit_web(search_text)
        will_search = force_web or needs_research(search_text)
        notice = mismatch_notice(agent_meta["id"], text)
        create_label = agent_meta.get("create_label") or "根据对话创建书"
        flow_word = agent_meta["flow"]
        flow_label = (
            f"本轮：联网摘要 → {flow_word} → 答复"
            if will_search
            else f"本轮：{flow_word} → 答复"
        )
        if runtime.is_aborted(chat_id):
            yield {"event": "stopped", "message": "已停止本轮回复；后台任务与渲染队列未受影响。"}
            return {"chat": self.use("load_chat", chat_id=chat_id), "aborted": True, "steps": []}
        if will_search:
            yield {
                "event": "progress",
                "step": "search",
                "label": "联网摘要",
                "detail": "正在检索并压缩联网摘要…",
                "flow_label": flow_label,
                "pct": 15,
            }
        runtime.set_stage(chat_id, "search")
        system, used = self._chat_system(text, agent=agent_meta["id"])
        t_search = time.perf_counter()
        research = self._research_context(search_text, force=force_web)
        search_ms = int((time.perf_counter() - t_search) * 1000)
        n_hits = len(research.get("hits") or [])
        _chat_consult_log(
            f"search force={int(force_web)} web={research.get('web_hits', 0)} "
            f"local={research.get('local_hits', 0)} ms={search_ms} hits={n_hits} "
            f"query={(research.get('query') or '')[:80]}"
        )
        research["timings"] = [
            {
                "step": "search",
                "ms": search_ms,
                "hits": n_hits,
                "web_hits": research.get("web_hits", 0),
                "local_hits": research.get("local_hits", 0),
                "force": force_web,
            }
        ]
        if research.get("used") and "research.md" not in used:
            body = self._read_skill("research.md")
            if body:
                system = system + f"\n\n【按需技能 · research.md】\n{body}"
                used.append("research.md")
        used = [s for s in used if s != "writing.md"]
        if runtime.is_aborted(chat_id):
            yield {"event": "stopped", "message": "已停止本轮回复；后台任务与渲染队列未受影响。"}
            return {"chat": self.use("load_chat", chat_id=chat_id), "aborted": True, "steps": []}

        yield {
            "event": "progress",
            "step": "ideation",
            "label": flow_word,
            "detail": (
                f"联网摘要就绪（网页{research.get('web_hits', 0)}/共{n_hits}）· {agent_meta['brief_name']} 分析中…"
                if will_search
                else f"{agent_meta['brief_name']} 分析中…"
            ),
            "flow_label": flow_label,
            "pct": 45,
            "ms": search_ms,
        }
        runtime.set_stage(chat_id, "ideation")
        novel = self._focus_novel()
        agent_pack = self._agent_briefs(
            text, research=research, novel=novel, agent=agent_meta["id"]
        )
        for row in agent_pack.get("timings") or []:
            research["timings"].append(row)
        agents = list(agent_pack.get("agents") or [agent_meta["brief_name"]])

        # 真实数据上下文 + 富卡片块（任务快照/表格/预览/确认卡/检索出处）
        ctx = self._context_and_blocks(
            chat,
            text,
            agent_meta["id"],
            novel_id or str(chat.get("novel_id") or ""),
            chat_id,
            selection=selection,
        )
        if ctx.get("novel_id") and not chat.get("novel_id"):
            chat["novel_id"] = ctx["novel_id"]

        yield {
            "event": "progress",
            "step": "reply",
            "label": "答复",
            "detail": f"正在生成{agent_meta['label']}答复…",
            "flow_label": flow_label,
            "pct": 75,
        }
        messages = self._messages_unified(
            chat,
            system=system,
            research=research,
            agent_pack=agent_pack,
            context_extra="\n".join(ctx.get("context_parts") or []),
        )
        model_name = ""
        try:
            model_name = str(getattr(self.llm(), "model", "") or "")
        except Exception:
            pass
        yield {
            "event": "meta",
            "agent": agent_meta["label"],
            "agent_id": agent_meta["id"],
            "agents": agents,
            "skills": used,
            "flow_label": flow_label,
            "followup": round_no > 0,
            "research": {
                "used": bool(research.get("used")),
                "query": research.get("query") or "",
                "sources": [
                    f"{h.get('source')}:{h.get('title')}"
                    for h in (research.get("hits") or [])[:8]
                ],
                "timings": research.get("timings") or [],
                "models": agent_pack.get("models") or {},
                "agent_briefs": {
                    k: (v[:120] + ("…" if len(v) > 120 else ""))
                    for k, v in ((agent_pack.get("briefs") or {}).items())
                },
            },
        }
        blocks = list(ctx.get("blocks") or [])
        for blk in blocks:
            yield {"event": "block", "block": blk}

        # 实时执行步骤卡：先发一版（历史步骤 done + 「生成答复」running），完成后原位更新
        import uuid as _uuid

        steps_block_id = f"steps-{_uuid.uuid4().hex[:8]}"

        def _timing_step_dicts(rows: list[dict]) -> list[dict]:
            out = []
            for row in rows:
                step_key = str(row.get("step") or "")
                step_name = {
                    "search": "联网/本地检索摘要",
                    "ideation": "创意/任务分析",
                    "reply": "生成答复",
                }.get(step_key, step_key or "步骤")
                detail_parts = []
                if row.get("model"):
                    detail_parts.append(f"模型 {row.get('model')}")
                if step_key == "search":
                    detail_parts.append(f"命中 {row.get('hits', 0)}")
                if row.get("skipped"):
                    detail_parts.append("已跳过（任务类直接读取真实数据）")
                out.append(
                    {
                        "name": step_name,
                        "status": "done",
                        "ms": int(row.get("ms") or 0),
                        "detail": " · ".join(detail_parts),
                    }
                )
            return out

        def _build_steps_block(entries: list[dict], *, aborted: bool = False) -> dict:
            total_ms = sum(int(x.get("ms") or 0) for x in entries)
            return {
                "type": "steps",
                "data": {
                    "block_id": steps_block_id,
                    "title": "执行步骤",
                    "summary": " · ".join(
                        [
                            f"{len(entries)} 步",
                            f"共 {total_ms / 1000:.1f}s",
                            f"{agent_meta['label']}",
                        ]
                        + (["已停止"] if aborted else [])
                    ),
                    "steps": entries,
                },
            }

        done_steps = _timing_step_dicts(research.get("timings") or []) + list(ctx.get("steps") or [])
        reply_step = {
            "step_id": "reply",
            "name": "生成答复",
            "status": "running",
            "ms": 0,
            "detail": "正在流式生成…",
        }
        live_steps_block = _build_steps_block(done_steps + [reply_step])
        blocks.append(live_steps_block)
        yield {"event": "block", "block": live_steps_block}

        chunks: list[str] = []
        t_reply = time.perf_counter()
        reply_budget = 8192 if self._last_user_len(chat) >= 1200 else 4096
        notice_prefix = (notice + "\n\n") if notice else ""
        if notice:
            yield {"event": "token", "text": notice_prefix}
        aborted = False
        step_stopped = False
        runtime.set_stage(chat_id, "reply")
        try:
            for delta in self.llm().stream_chat_messages(
                messages, temperature=0.7, max_tokens=reply_budget
            ):
                if runtime.is_aborted(chat_id):
                    aborted = True
                    break
                if runtime.is_step_aborted(chat_id, "reply"):
                    step_stopped = True
                    break
                if not delta:
                    continue
                chunks.append(delta)
                yield {"event": "token", "text": delta}
        except LLMError:
            fallback = (
                "本地模型还没连上。你的话我先记在对话里了。"
                f"可以继续补充人物、冲突和调性；准备好后点「{create_label}」。"
            )
            chunks = [fallback]
            yield {"event": "token", "text": fallback}
        if runtime.is_aborted(chat_id):
            aborted = True
        reply = "".join(chunks).strip()
        if aborted:
            reply = (reply + "\n\n" if reply else "") + "（已停止本轮回复；后台任务与渲染队列未受影响。）"
            yield {"event": "stopped", "message": "已停止本轮回复；后台任务与渲染队列未受影响。"}
        elif step_stopped:
            reply = (reply + "\n\n" if reply else "") + "（已停止「生成答复」步骤，已保留已输出内容。）"
            yield {"event": "step_stopped", "step_id": "reply", "message": "已停止「生成答复」步骤；后台任务与队列未受影响。"}
        elif not reply:
            reply = "……"
        if notice_prefix:
            reply = notice_prefix + reply
        reply_ms = int((time.perf_counter() - t_reply) * 1000)
        _chat_consult_log(
            f"reply_stream model={model_name or 'write'} ms={reply_ms} chars={len(reply)} aborted={int(aborted)}"
        )
        timings = list(research.get("timings") or [])
        timings.append(
            {"step": "reply", "model": model_name or "write", "ms": reply_ms, "ok": True, "stream": True}
        )

        # 折叠执行步骤卡片（原位更新 live 版，保留 block_id）
        reply_detail = []
        if model_name:
            reply_detail.append(f"模型 {model_name}")
        if step_stopped:
            reply_step["status"] = "stopped"
            reply_step["detail"] = " · ".join(reply_detail + ["已停止此步（保留已输出内容）"])
        else:
            reply_step["status"] = "done"
            reply_step["detail"] = " · ".join(reply_detail + ["流式输出"])
        reply_step["ms"] = reply_ms
        steps = done_steps + [reply_step]
        if aborted:
            steps.append({"name": "本轮已停止", "status": "stopped", "ms": 0, "detail": "后台任务未受影响"})
        steps_block = _build_steps_block(steps, aborted=bool(aborted))
        if step_stopped and not aborted:
            steps_block["data"]["summary"] += " · 已停止此步"
        for idx, blk in enumerate(blocks):
            if isinstance(blk, dict) and blk.get("type") == "steps" and (blk.get("data") or {}).get("block_id") == steps_block_id:
                blocks[idx] = steps_block
                break
        else:
            blocks.append(steps_block)
        yield {"event": "block", "block": steps_block}

        chat["last_research"] = {
            "query": research.get("query"),
            "sources": [h.get("title") for h in (research.get("hits") or [])[:8]],
            "agents": agents,
            "agent": agent_meta["label"],
            "agent_id": agent_meta["id"],
            "briefs": agent_pack.get("briefs") or {},
            "timings": timings,
            "models": agent_pack.get("models") or {},
            "flow": "search→ideation→reply",
        }
        chat["messages"].append(
            {
                "role": "assistant",
                "content": reply,
                "agent": agent_meta["label"],
                "agent_id": agent_meta["id"],
                "agents": agents,
                "skills": used,
                "blocks": blocks,
                "stopped": bool(aborted),
            }
        )
        saved = self.use("save_chat", chat=chat)
        return {"chat": saved, "aborted": bool(aborted), "steps": steps}

    def reply(
        self,
        chat_id: str,
        user_text: str,
        *,
        agent: str | None = None,
        novel_id: str = "",
        selection: dict | None = None,
    ) -> dict:
        from app.contextkit import answer_clock_plain, is_pure_clock_question

        text = (user_text or "").strip()
        if not text:
            raise RuntimeError("先说一句你的想法。")
        agent_meta = resolve_chat_agent(agent, text)
        chat = self.use("load_chat", chat_id=chat_id)
        if novel_id and not chat.get("novel_id"):
            chat["novel_id"] = str(novel_id)
        chat["messages"].append({"role": "user", "content": text})
        if is_pure_clock_question(text):
            reply = answer_clock_plain()
            chat["messages"].append(
                {
                    "role": "assistant",
                    "content": reply,
                    "agent": agent_meta["label"],
                    "agent_id": agent_meta["id"],
                    "agents": [agent_meta["brief_name"]],
                    "skills": [],
                    "blocks": [],
                }
            )
            chat["last_research"] = {
                "used": True,
                "query": "system_clock_Asia/Shanghai",
                "clock": True,
            }
            return self.use("save_chat", chat=chat)
        notice = mismatch_notice(agent_meta["id"], text)
        create_label = agent_meta.get("create_label") or "根据对话创建书"
        system, used, research, agent_pack, agents = self._prepare_reply(text, agent=agent_meta["id"])
        ctx = self._context_and_blocks(
            chat,
            text,
            agent_meta["id"],
            novel_id or str(chat.get("novel_id") or ""),
            chat_id,
            selection=selection,
        )
        if ctx.get("novel_id") and not chat.get("novel_id"):
            chat["novel_id"] = ctx["novel_id"]
        messages = self._messages_unified(
            chat,
            system=system,
            research=research,
            agent_pack=agent_pack,
            context_extra="\n".join(ctx.get("context_parts") or []),
        )
        model_name = ""
        try:
            model_name = str(getattr(self.llm(), "model", "") or "")
        except Exception:
            pass
        t_reply = time.perf_counter()
        try:
            reply = self.ask_text(
                messages,
                temperature=0.7,
                max_tokens=8192 if self._last_user_len(chat) >= 1200 else None,
            )
        except LLMError:
            reply = (
                "本地模型还没连上。你的话我先记在对话里了。"
                f"可以继续补充人物、冲突和调性；准备好后点「{create_label}」。"
            )
        reply = ((notice + "\n\n") if notice else "") + (reply or "")
        reply_ms = int((time.perf_counter() - t_reply) * 1000)
        _chat_consult_log(f"reply model={model_name or 'write'} ms={reply_ms} chars={len(reply or '')}")
        timings = list(research.get("timings") or [])
        timings.append({"step": "reply", "model": model_name or "write", "ms": reply_ms, "ok": True})
        blocks = list(ctx.get("blocks") or [])
        chat["last_research"] = {
            "used": bool(research.get("used")),
            "query": research.get("query") or "",
            "sources": [h.get("title") for h in (research.get("hits") or [])[:8]],
            "agents": agents,
            "agent": agent_meta["label"],
            "agent_id": agent_meta["id"],
            "briefs": agent_pack.get("briefs") or {},
            "timings": timings,
            "models": agent_pack.get("models") or {},
            "flow": "search→ideation→reply",
        }
        chat["messages"].append(
            {
                "role": "assistant",
                "content": reply.strip(),
                "agent": agent_meta["label"],
                "agent_id": agent_meta["id"],
                "agents": agents,
                "skills": used,
                "blocks": blocks,
            }
        )
        return self.use("save_chat", chat=chat)

    def reply_stream(
        self,
        chat_id: str,
        user_text: str,
        *,
        agent: str | None = None,
        novel_id: str = "",
        selection: dict | None = None,
    ):
        """流式对话：支持中止当前轮、排队消息并入/补答；完成后统一发 done。"""
        from app import chat_runtime as runtime

        text = (user_text or "").strip()
        if not text:
            yield {"event": "error", "message": "先说一句你的想法。"}
            return
        if runtime.is_stop_command(text):
            runtime.request_stop(chat_id)
            chat = self.use("load_chat", chat_id=chat_id)
            chat["messages"].append({"role": "user", "content": text})
            reply_txt = (
                "已停止当前这一轮回复。后台写作/视频渲染任务不受影响；"
                "如需停止后台任务请说「停止任务」并在确认卡里确认。"
            )
            chat["messages"].append(
                {
                    "role": "assistant",
                    "content": reply_txt,
                    "agent": "总控",
                    "agent_id": "advisor",
                    "agents": ["Ideation"],
                    "skills": [],
                    "blocks": [],
                    "stopped": True,
                }
            )
            saved = self.use("save_chat", chat=chat)
            yield {
                "event": "meta",
                "agent": "总控",
                "agent_id": "advisor",
                "agents": ["Ideation"],
                "skills": [],
                "stop": True,
                "research": {"used": False},
            }
            yield {"event": "token", "text": reply_txt}
            yield {"event": "done", "chat": saved}
            return
        runtime.clear_stop(chat_id)
        agent_meta = resolve_chat_agent(agent, text)
        chat = self.use("load_chat", chat_id=chat_id)
        if novel_id and not chat.get("novel_id"):
            chat["novel_id"] = str(novel_id)
        chat["messages"].append({"role": "user", "content": text})
        self.use("save_chat", chat=chat)
        current_text = text
        current_agent = agent_meta
        saved = chat
        for round_no in range(0, 5):
            result = yield from self._stream_one_round(
                chat,
                current_text,
                current_agent,
                chat_id,
                novel_id=novel_id,
                round_no=round_no,
                selection=selection,
            )
            saved = result.get("chat") or chat
            chat = saved
            if result.get("aborted"):
                break
            # 回复输出期间收到的排队消息：本轮说完后打包一次性补答
            queued = runtime.drain_queue(chat_id)
            if not queued:
                break
            merged_msgs = []
            for q in queued:
                item = {"role": "user", "content": q["text"]}
                chat["messages"].append(item)
                merged_msgs.append(item)
            chat["queued_messages"] = []
            saved = self.use("save_chat", chat=chat)
            yield {
                "event": "followup_start",
                "messages": merged_msgs,
                "chat": saved,
                "note": f"已合并 {len(queued)} 条排队消息，补答中…",
            }
            if round_no >= 3:
                break
            current_text = "\n".join(q["text"] for q in queued)
            current_agent = resolve_chat_agent(queued[-1].get("agent") or agent, current_text)
        yield {"event": "done", "chat": saved}

    def create_novel_from_chat(self, chat_id: str, *, format: str = "serial") -> dict:
        from app.formats import FORMAT_SHORT_DRAMA, FORMAT_SHORT_STORY, normalize_format

        format = normalize_format(format)
        if format == FORMAT_SHORT_DRAMA:
            raise NotImplementedError("short_drama 由 ShortDramaAgent 处理")
        chat = self.use("load_chat", chat_id=chat_id)
        user_bits = [
            item.get("content", "").strip()
            for item in chat.get("messages") or []
            if item.get("role") == "user" and item.get("content", "").strip()
        ]
        if not user_bits:
            raise RuntimeError("先聊几句创意，再创建书。")
        is_short = format == FORMAT_SHORT_STORY
        try:
            from app.fanqie_rules import as_int as _as_int
            cfg_wpc = _as_int((self.toolkit.store.load_settings() or {}).get("words_per_chapter"), 1800)
        except Exception:
            cfg_wpc = 1800
        fallback = {
            "title": "",
            "topic": "\n".join(user_bits[-5:]),
            "genre": "短篇" if is_short else "玄幻",
            "style": "番茄短篇，开篇入题，冲突强，完结干净" if is_short else "网文，节奏明快，对话自然",
            "user_guide": "遵守番茄短篇规范：分章上传、无导流套话、完结闭环" if is_short else "",
            "words_per_chapter": 1000 if is_short else max(1500, min(2000, cfg_wpc or 1800)),
            "idea": {},
            "missing": ["模型未整理，已用对话原文作为主题"],
            "ready": True,
        }
        # 与对话同路径：连载挂 ideation；短篇再叠 short_story Skill
        old_skill = self.skill
        skill_parts = [old_skill or self._read_skill("ideation.md"), self._read_skill("architecture.md")]
        if is_short:
            skill_parts.append(self._read_skill("short_story.md"))
        self.skill = "\n\n".join(p for p in skill_parts if p and p.strip())
        try:
            data = self.ask_json(
                summarize_chat_user(chat["messages"], format="short_story" if is_short else "serial"),
                temperature=0.3,
            )
        except (LLMError, RuntimeError):
            data = fallback
        finally:
            self.skill = old_skill
        topic = (data.get("topic") or "").strip() or fallback["topic"]
        if is_short:
            from app.fanqie_rules import as_int, resolve_book_scale

            cfg = {}
            try:
                cfg = self.toolkit.store.load_settings() or {}
            except Exception:
                cfg = {}
            scale = resolve_book_scale(
                chapters=as_int(data.get("chapter_count") or data.get("target_chapters"), 0)
                or as_int(cfg.get("book_chapters"), 0),
                words_per_chapter=as_int(data.get("words_per_chapter"), 0)
                or as_int(cfg.get("words_per_chapter"), 0)
                or fallback["words_per_chapter"],
                target_words=as_int(data.get("target_words"), 0),
                settings=cfg,
                short=True,
            )
            target = int(scale["target_words"])
            words = int(scale["words_per_chapter"])
            meta_chapter_goal = max(4, int(scale["chapters"]))
        else:
            from app.fanqie_rules import as_int

            target = 0
            words = as_int(data.get("words_per_chapter"), fallback["words_per_chapter"])
            meta_chapter_goal = 0
        meta = {
            "title": (data.get("title") or "").strip(),
            "topic": topic,
            "genre": (data.get("genre") or fallback["genre"]).strip() or fallback["genre"],            "style": (data.get("style") or fallback["style"]).strip(),
            "user_guide": (data.get("user_guide") or fallback["user_guide"] or "").strip(),
            "words_per_chapter": words,
            "target_words": target if is_short else 0,
            "target_chapters": meta_chapter_goal if is_short else 0,
            "book_chapters": meta_chapter_goal if is_short else 0,
            "format": FORMAT_SHORT_STORY if is_short else "serial",
            "idea": data.get("idea") if isinstance(data.get("idea"), dict) else {},
            "chat_id": chat_id,
            # 原始总纲必须留下来。以前只把总纲压成一句 topic 就丢了，
            # 于是分章和写正文时模型看不到设定，只能编「加压推进」这类占位词。
            "source_text": "\n\n".join(user_bits)[:20000],
        }
        novel = self.use("create_novel", meta=meta)
        if isinstance(data.get("idea"), dict):
            novel["idea"] = data["idea"]
            novel = self.use("save_novel", novel=novel)
        chat["draft"] = data
        chat["novel_id"] = novel["id"]
        self.use("save_chat", chat=chat)
        self.use("new_chat")
        return novel

    def analyze_idea(self, novel_id: str, note: str = "") -> dict:
        from app.contextkit import with_clock
        from app.searchkit import needs_research, research_for_chat

        novel = self.use("get_novel", novel_id=novel_id)
        # 分析创意：叠架构 + 人设 + 世界观（短篇再叠番茄规范）
        extras = ["architecture.md", "characters.md", "worldbuilding.md"]
        fmt = ((novel.get("meta") or {}).get("format") or "").lower()
        if fmt in {"short", "short_story", "短篇"}:
            extras.append("short_story.md")
        tip = (note or "").strip()
        topic = ((novel.get("meta") or {}).get("topic") or "") + " " + tip
        research = research_for_chat(
            getattr(self.toolkit, "store", None),
            topic or tip or "短篇爆款写法",
            force=needs_research(topic) or bool(tip),
        )
        if research.get("used") or research.get("brief"):
            extras.append("research.md")
        old = self.skill
        bundle = [old or self._read_skill("ideation.md")]
        for name in extras:
            body = self._read_skill(name)
            if body:
                bundle.append(f"【{name}】\n{body}")
        self.skill = "\n\n".join(bundle)
        prompt = with_clock(idea_user(novel, note=note or ""))
        if research.get("brief"):
            prompt = research["brief"] + "\n\n" + prompt
        try:
            data = self.ask_json(prompt, temperature=0.7)
        finally:
            self.skill = old
        if not isinstance(data, dict):
            data = {}
        if tip:
            data["author_note"] = tip
        if research.get("query"):
            data["research_query"] = research.get("query")
        novel["idea"] = data
        return self.use("save_novel", novel=novel)

    def set_title(self, novel_id: str, title: str) -> dict:
        title = (title or "").strip().strip("《》\"'“”")
        if not title:
            raise RuntimeError("书名不能为空")
        if len(title) > 40:
            raise RuntimeError("书名过长（最多 40 字）")
        novel = self.use("get_novel", novel_id=novel_id)
        meta = dict(novel.get("meta") or {})
        meta["title"] = title
        novel["meta"] = meta
        ss = novel.get("short_story")
        if isinstance(ss, dict):
            ss = dict(ss)
            ss["title"] = title
            novel["short_story"] = ss
        return self.use("save_novel", novel=novel)

    def rename_title_ai(self, novel_id: str, *, note: str = "", apply: bool = True) -> dict:
        from app.searchkit import ground_prompt, novel_research_query

        novel = self.use("get_novel", novel_id=novel_id)
        q = novel_research_query(novel, kind="rename", note=note)
        prompt = ground_prompt(
            rename_title_user(novel, note=note),
            query=q,
            store=getattr(self.toolkit, "store", None),
            force_web=True,
        )
        data = self.ask_json(prompt, temperature=0.85)
        if not isinstance(data, dict):
            data = {}
        title = str(data.get("title") or "").strip().strip("《》\"'“”")
        alts = [
            str(a).strip().strip("《》\"'“”")
            for a in (data.get("alternatives") or [])
            if str(a).strip()
        ]
        if not title and alts:
            title = alts[0]
        if not title:
            raise RuntimeError("模型未给出可用书名")
        result = {
            "id": novel_id,
            "title": title,
            "alternatives": alts[:6],
            "rationale": str(data.get("rationale") or ""),
            "applied": False,
            "novel": novel,
        }
        if apply:
            saved = self.set_title(novel_id, title)
            result["applied"] = True
            result["novel"] = saved
            result["title"] = (saved.get("meta") or {}).get("title") or title
        return result


class ArchitectAgent(Agent):
    name = "architect"
    skill_file = "architecture.md"
    model_role = "write"
    allowed_tools = ("get_novel", "apply_architecture")

    def generate(self, novel_id: str) -> dict:
        novel = self.use("get_novel", novel_id=novel_id)
        data = self.ask_json(architecture_user(novel), temperature=0.9)
        return self.use("apply_architecture", novel_id=novel_id, data=data)


class PlannerAgent(Agent):
    name = "planner"
    skill_file = "planning.md"
    model_role = "write"
    allowed_tools = (
        "get_novel",
        "append_volume",
        "append_arc",
        "apply_outlines",
        "prune_future_outlines",
    )

    def volume(self, novel_id: str, architect: ArchitectAgent) -> dict:
        novel = self.use("get_novel", novel_id=novel_id)
        if not novel["architecture"]:
            raise RuntimeError("先生成小说架构。")
        if not novel["volumes"]:
            return architect.generate(novel_id)
        data = self.ask_json(volume_user(novel), temperature=0.8)
        return self.use("append_volume", novel_id=novel_id, data=data)

    def arc(self, novel_id: str) -> dict:
        novel = self.use("get_novel", novel_id=novel_id)
        if not novel["volumes"]:
            raise RuntimeError("先生成分卷。")
        data = self.ask_json(arc_user(novel), temperature=0.75)
        return self.use("append_arc", novel_id=novel_id, data=data)

    def outlines(self, novel_id: str, count: int = 3) -> dict:
        from app import runlog
        from app.prompts import recent_digests
        from app.quality import outline_repetition_report

        novel = self.use("get_novel", novel_id=novel_id)
        if not novel["volumes"]:
            raise RuntimeError("先生成分卷。")
        if not novel.get("arcs"):
            self.arc(novel_id)
            novel = self.use("get_novel", novel_id=novel_id)
        count = max(1, min(int(count), 10))
        recent = recent_digests(novel, 8)
        chapters_data: list[dict] = []
        for attempt in range(1, 4):
            data = self.ask_json(outlines_user(novel, count), temperature=0.7 + 0.05 * (attempt - 1))
            chapters_data = data.get("chapters") or []
            if not chapters_data:
                continue
            bad = None
            for ch in chapters_data:
                report = outline_repetition_report(ch, recent)
                if report.get("repeat"):
                    bad = report
                    break
            if not bad:
                break
            runlog.log(
                f"[planner] 细纲撞车，第{attempt}次重规划：{bad.get('reason')}",
                kind="review",
            )
            # ask again with stronger anti-repeat note baked into user_guide temporarily
            novel = dict(novel)
            meta = dict(novel.get("meta") or {})
            meta["user_guide"] = (
                (meta.get("user_guide") or "")
                + f"\n硬性：禁止与近作重复。上次被拒原因：{bad.get('reason')}。必须换地点/冲突/信息增量。"
            )
            novel["meta"] = meta
        return self.use(
            "apply_outlines",
            novel_id=novel_id,
            chapters_data=chapters_data,
        )


class WriterAgent(Agent):
    name = "writer"
    skill_file = "writing.md"
    model_role = "write"
    allowed_tools = (
        "get_novel",
        "get_chapter",
        "get_chapter_bundle",
        "save_draft",
        "save_revision",
        "search_web",
        "search_local",
        "research_creative",
    )

    @staticmethod
    def _chapter_token_budget(novel: dict, *, shorter: bool = False) -> int:
        from app.quality import target_words_per_chapter

        words = target_words_per_chapter(novel)
        # Qwen Chinese ≈1.2–2 tok/char; leave headroom for JSON wrappers.
        raw = int(words * (1.6 if shorter else 2.6)) + 1024
        return max(3072, min(16384, raw))

    def _ground_prompt(self, prompt: str, *, note: str = "", novel: dict | None = None) -> str:
        """Inject Asia/Shanghai clock + search_web when facts/trends are needed."""
        from app.searchkit import ground_prompt, needs_research, novel_research_query

        tip = (note or "").strip()
        meta = (novel or {}).get("meta") or {}
        seed = " ".join(
            x for x in (tip, meta.get("topic") or "", meta.get("user_guide") or "") if x
        ).strip()
        query = ""
        if tip and needs_research(seed):
            query = novel_research_query(novel, kind="general", note=tip) or seed[:120]
        return ground_prompt(
            prompt,
            query=query,
            store=getattr(self.toolkit, "store", None),
            force_web=bool(query),
        )

    def draft(self, novel_id: str, number: int) -> dict:
        bundle = self.use("get_chapter_bundle", novel_id=novel_id, number=number)
        novel = self.use("get_novel", novel_id=novel_id)
        chapter = bundle["chapter"]
        note = ((novel.get("meta") or {}).get("user_guide") or "") + " " + str(
            (chapter.get("outline") or {}).get("note") or ""
        )
        data = self.ask_json(
            self._ground_prompt(draft_user(novel, chapter, bundle), note=note, novel=novel),
            temperature=0.9,
            max_tokens=self._chapter_token_budget(novel),
            retries=2,
            shorten_on_retry=False,  # never ask model to shrink below length floor
        )
        self.use("save_draft", novel_id=novel_id, number=number, data=data)
        return self.ensure_min_length(novel_id, number)

    def ensure_min_length(self, novel_id: str, number: int, *, max_rounds: int = 2) -> dict:
        """正文未达 floor 时自动按 expand_note 补写，直到达标或用尽轮次。"""
        from app.quality import chapter_length_report

        last = self.use("get_novel", novel_id=novel_id)
        rounds = max(1, min(int(max_rounds or 2), 4))
        for _ in range(rounds):
            packed = self.use("get_chapter", novel_id=novel_id, number=number)
            chapter = packed["chapter"]
            novel = packed["novel"]
            if not (chapter.get("text") or chapter.get("draft") or "").strip():
                return last
            length = chapter_length_report(novel, chapter)
            if length.get("ok"):
                return last
            note = length.get("expand_note") or (
                f"本章过短（约{length.get('chars')}字），请补写到至少{length.get('floor')}字。"
            )
            data = self.ask_json(
                self._ground_prompt(revise_user(novel, chapter, note), note=note, novel=novel),
                temperature=0.7,
                max_tokens=self._chapter_token_budget(novel),
                retries=2,
                shorten_on_retry=False,
            )
            last = self.use("save_revision", novel_id=novel_id, number=number, data=data)
        return last

    def revise(self, novel_id: str, number: int, note: str = "") -> dict:
        packed = self.use("get_chapter", novel_id=novel_id, number=number)
        chapter = packed["chapter"]
        if not (chapter.get("text") or chapter.get("draft")):
            raise RuntimeError("这一章还没有正文。")
        novel = packed["novel"]
        data = self.ask_json(
            self._ground_prompt(revise_user(novel, chapter, note), note=note or "", novel=novel),
            temperature=0.7,
            max_tokens=self._chapter_token_budget(novel),
            retries=2,
            shorten_on_retry=False,
        )
        self.use("save_revision", novel_id=novel_id, number=number, data=data)
        # 改写后若仍低于 floor，再自动补一轮（与 draft 同源）
        return self.ensure_min_length(novel_id, number, max_rounds=1)


class ReviewerAgent(Agent):
    name = "reviewer"
    skill_file = "review.md"
    model_role = "review"
    allowed_tools = ("get_chapter", "get_novel", "save_review", "save_novel")

    def review(self, novel_id: str, number: int) -> dict:
        from app.quality import chapter_length_report

        packed = self.use("get_chapter", novel_id=novel_id, number=number)
        chapter = packed["chapter"]
        if not (chapter.get("text") or chapter.get("draft")):
            raise RuntimeError("这一章还没有正文。")
        novel = packed["novel"]
        data = self.ask_json(review_user(novel, chapter), temperature=0.2)
        if not isinstance(data, dict):
            data = {"pass": False, "issues": [{"type": "审校", "detail": "审校结果无效", "suggestion": "重审"}]}
        # 字数门禁与侧栏同源：floor=round(0.7*target)；纠正模型乱算
        from app.quality import reconcile_review_length

        length = chapter_length_report(novel, chapter)
        data = reconcile_review_length(data, length)
        return self.use("save_review", novel_id=novel_id, number=number, data=data)

    def summarize_batch(self, novel: dict, chapter_reports: list[dict]) -> dict:
        if not chapter_reports:
            return {
                "headline": "没有可审查的正文",
                "passed": 0,
                "failed": 0,
                "top_risks": [],
                "continuity_notes": [],
                "next_actions": [],
                "markdown": "区间内没有带正文的章节。",
            }
        try:
            return self.ask_json(
                batch_review_summary_user(novel, chapter_reports),
                temperature=0.2,
            )
        except (LLMError, RuntimeError):
            failed = [c for c in chapter_reports if not c.get("pass")]
            lines = [f"# 区间审查（共{len(chapter_reports)}章）", ""]
            for item in chapter_reports:
                mark = "通过" if item.get("pass") else "有问题"
                lines.append(f"- 第{item.get('number')}章《{item.get('title') or ''}》：{mark}")
                for issue in (item.get("issues") or [])[:3]:
                    lines.append(f"  - {issue.get('type')}: {issue.get('detail')}")
            return {
                "headline": f"通过{len(chapter_reports) - len(failed)} / 问题{len(failed)}",
                "passed": len(chapter_reports) - len(failed),
                "failed": len(failed),
                "top_risks": [
                    (i.get("detail") or "")
                    for c in failed[:3]
                    for i in (c.get("issues") or [])[:1]
                ],
                "continuity_notes": [],
                "next_actions": [f"优先处理第{c.get('number')}章" for c in failed[:5]],
                "markdown": "\n".join(lines),
            }


class ShortStoryAgent(Agent):
    name = "short_story"
    skill_file = "short_story.md"
    model_role = "write"
    allowed_tools = (
        "get_novel",
        "save_novel",
        "get_chapter",
        "save_draft",
        "save_revision",
        "save_review",
        "apply_commit",
    )

    @staticmethod
    def _build_chapter_plan(
        *,
        raw_plan: list,
        beats: list,
        need: int,
        per: int,
    ) -> list[dict]:
        """Always produce exactly `need` chapters (≥4). Never keep a 1-chapter whole-book plan."""
        from app.fanqie_rules import as_int

        cleaned: list[dict] = []
        for item in raw_plan or []:
            if isinstance(item, dict):
                cleaned.append(item)
        beat_list = [str(b) for b in (beats or []) if str(b).strip()]
        out = []
        for i in range(need):
            prev = cleaned[i] if i < len(cleaned) else {}
            # 模型没给这一章的标题时，不要拿 beats/默认词（加压推进、冲突升级…）
            # 冒充章名 —— 那会让作者以为细纲已经规划好了。老实标「待规划」。
            raw_title = str(prev.get("title") or "").strip()
            title = raw_title[:30] or f"第{i+1}章（待规划）"
            focus = str(prev.get("focus") or (beat_list[i] if i < len(beat_list) else "") or "")
            hook = str(prev.get("hook") or "")
            row_beats = [str(b) for b in (prev.get("beats") or []) if str(b).strip()]
            out.append(
                {
                    "number": i + 1,
                    "title": title,
                    "focus": focus,
                    "beats": row_beats,
                    "hook": hook,
                    "needs_plan": not bool(raw_title),
                    "approx_words": as_int(prev.get("approx_words"), per) or per,
                }
            )
        return out

    def plan(self, novel_id: str) -> dict:
        from app.fanqie_rules import as_int, resolve_book_scale

        novel = self.use("get_novel", novel_id=novel_id)
        meta0 = dict(novel.get("meta") or {})
        try:
            settings = self.toolkit.store.load_settings() or {}
        except Exception:
            settings = {}
        scale0 = resolve_book_scale(
            chapters=as_int(meta0.get("target_chapters"), 0)
            or as_int(meta0.get("book_chapters"), 0),
            words_per_chapter=as_int(meta0.get("words_per_chapter"), 0),
            target_words=as_int(meta0.get("target_words"), 0),
            settings=settings,
            short=True,
        )
        meta0["target_words"] = int(scale0["target_words"])
        meta0["target_chapters"] = max(4, int(scale0["chapters"]))
        meta0["book_chapters"] = meta0["target_chapters"]
        meta0["words_per_chapter"] = int(scale0["words_per_chapter"])
        novel["meta"] = meta0
        data = self.ask_json(short_story_plan_user(novel), temperature=0.75)
        if not isinstance(data, dict):
            data = {}
        meta = dict(novel.get("meta") or {})
        if data.get("title"):
            meta["title"] = data["title"]
        # 用户章数×每章字数优先；模型不得改写规模
        scale = resolve_book_scale(
            chapters=as_int(meta.get("target_chapters"), 0)
            or as_int(meta.get("book_chapters"), 0)
            or as_int(data.get("chapter_count"), 0),
            words_per_chapter=as_int(meta.get("words_per_chapter"), 0),
            target_words=as_int(meta.get("target_words"), 0),
            settings=settings,
            short=True,
        )
        target = int(scale["target_words"])
        need = max(4, int(scale["chapters"]))
        per = int(scale["words_per_chapter"])
        meta["target_words"] = target
        meta["target_chapters"] = need
        meta["book_chapters"] = need
        meta["words_per_chapter"] = per
        meta["format"] = "short_story"
        novel["meta"] = meta

        # 设定页始终有可展示的 architecture / idea（短篇规划同步写入）
        premise = str(data.get("premise") or meta.get("topic") or "").strip()
        novel["architecture"] = {
            "core_seed": premise,
            "style_notes": str(data.get("tone") or meta.get("style") or ""),
            "world": {"setting": str(data.get("setting") or "")},
            "characters": data.get("characters") if isinstance(data.get("characters"), list) else [],
            "tone": str(data.get("tone") or ""),
            "ending": str(data.get("ending") or ""),
            "theme": str(data.get("theme") or ""),
            "platform": "fanqie",
            "format": "short_story",
            "target_words": target,
            "chapter_count": need,
        }
        idea = novel.get("idea") if isinstance(novel.get("idea"), dict) else {}
        if not idea:
            idea = {}
        if premise and not idea.get("core_conflict"):
            idea = {
                **idea,
                "core_conflict": premise,
                "theme": data.get("theme") or idea.get("theme") or "",
                "hooks": list(data.get("beats") or idea.get("hooks") or [])[:5],
                "audience": "番茄短篇读者",
            }
            novel["idea"] = idea

        chapter_plan = self._build_chapter_plan(
            raw_plan=list(data.get("chapter_plan") or []),
            beats=list(data.get("beats") or []),
            need=need,
            per=per,
        )
        data["chapter_plan"] = chapter_plan
        data["target_words"] = target
        data["chapter_count"] = len(chapter_plan)
        data["chapter_note"] = (
            f"短篇目标约 {target} 字，拆为 {len(chapter_plan)} 章"
            f"（{len(chapter_plan)}×{per}＝{target}）；不是一章写完全书。"
        )
        novel["architecture"]["chapter_count"] = len(chapter_plan)
        novel["architecture"]["target_words"] = target
        novel["short_story"] = data

        # 保留已有正文，仅补齐/刷新规划章
        existing = {
            int(c.get("number") or 0): c
            for c in (novel.get("chapters") or [])
            if int(c.get("number") or 0) > 0
        }
        char_names = [c.get("name") for c in (data.get("characters") or []) if c.get("name")]
        chapters = []
        for item in chapter_plan:
            num = int(item.get("number") or (len(chapters) + 1))
            title = (item.get("title") or f"节点{num}").strip()
            prev = existing.get(num) or {}
            chapters.append(
                {
                    **prev,
                    "number": num,
                    "title": title or prev.get("title") or f"节点{num}",
                    "outline": {
                        "title": title,
                        "summary": item.get("focus") or "",
                        "beats": [str(b) for b in (item.get("beats") or []) if str(b).strip()]
                        or ([item.get("focus") or title]),
                        "hook": item.get("hook") or "",
                        "characters": char_names,
                        "foreshadow_plant": [],
                        "foreshadow_payoff": [],
                        "approx_words": item.get("approx_words") or per,
                    },
                    "draft": prev.get("draft") or "",
                    "text": prev.get("text") or "",
                    "summary": prev.get("summary") or "",
                    "plan_next": prev.get("plan_next") or "",
                    "review": prev.get("review"),
                    "handoff": prev.get("handoff") or {},
                    "status": prev.get("status") or "planned",
                }
            )
        chapters.sort(key=lambda c: c["number"])
        novel["chapters"] = chapters
        return self.use("save_novel", novel=novel)

    def _design_chapters(
        self, novel: dict, *, add_n: int, start_no: int, per: int
    ) -> list[dict]:
        """让模型真的为新增章节设计标题/事件/节拍/章末钩子。

        作者给了长总纲时，这一步是「先出章节大纲」的落点。
        模型失败就返回空列表，调用方会标成「待规划」而不是编造占位标题。
        """
        from app.prompts import json_inline

        meta = novel.get("meta") or {}
        ss = novel.get("short_story") or {}
        source = str(meta.get("source_text") or "")[:12000]
        topic = str(meta.get("topic") or "")
        existing = [
            {
                "number": c.get("number"),
                "title": c.get("title"),
                "summary": ((c.get("outline") or {}).get("summary") or "")[:80],
            }
            for c in (novel.get("chapters") or [])
        ]
        starts = [c.get("title") for c in existing[-6:] if c.get("title")]
        prompt = f"""你在为番茄短篇小说设计接下来的 {add_n} 章大纲（从第 {start_no} 章开始）。

全书主题：{topic}
类型：{meta.get('genre') or ''}
核心冲突：{(novel.get('idea') or {}).get('core_conflict') or ''}
已写/已规划章节（最近几条）：{json_inline(starts)}
作者原始总纲（节选）：
{source or '（无，按主题推演）'}

硬性要求：
- 只输出这 {add_n} 章，不要从第 1 章重来，不要写正文。
- 每章标题必须具体到情节，5–30 字；禁止「加压推进 / 冲突升级 / 信息反转 / 高潮铺垫」这类占位词。
- focus 写清「谁、在哪、做了什么、结果如何」。
- beats 给 2–3 个节拍，按起—转—落排。
- hook 是章末钩子：一句话或一个动作，能让读者点下一章。
- 如果总纲里有重复出现的同一句话或贯穿意象，挑合适的章把它放进去。

输出 JSON：
{{"chapters": [
  {{"number": {start_no}, "title": "", "focus": "", "beats": ["", ""], "hook": ""}}
]}}"""
        try:
            data = self.ask_json(prompt, temperature=0.7, max_tokens=min(8192, 900 * add_n + 800))
        except Exception:
            return []
        rows = data.get("chapters") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            return []
        return [r for r in rows if isinstance(r, dict)]

    def expand_outlines(self, novel_id: str, count: int = 3) -> dict:
        """短篇续细纲：在目标章数未达前继续扩章，不依赖分卷。"""
        from app.fanqie_rules import as_int, resolve_book_scale

        novel = self.use("get_novel", novel_id=novel_id)
        meta = dict(novel.get("meta") or {})
        try:
            settings = self.toolkit.store.load_settings() or {}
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
        meta["target_words"] = target
        meta["target_chapters"] = need
        meta["book_chapters"] = need
        meta["format"] = "short_story"
        meta["words_per_chapter"] = per
        novel["meta"] = meta

        chapters = list(novel.get("chapters") or [])
        have = len(chapters)
        if have >= need:
            # 已达目标：仍允许微调末章细纲，但不增章
            return self.use("save_novel", novel=novel)

        add_n = max(1, min(as_int(count, 3), need - have))
        ss = dict(novel.get("short_story") or {})
        plan = list(ss.get("chapter_plan") or [])
        beats = list(ss.get("beats") or [])
        designed = self._design_chapters(novel, add_n=add_n, start_no=have + 1, per=per)
        for i in range(add_n):
            num = have + i + 1
            row = designed[i] if i < len(designed) else {}
            # 模型没给出可用标题时，就老实标「待规划」，绝不编一个像样的假标题。
            # 旧逻辑会把 beats/defaults 里的「加压推进 / 冲突升级」直接当章节名，
            # 作者看到一排占位词，以为章节已经规划好了。
            title = str(row.get("title") or "").strip() or f"第{num}章（待规划）"
            focus = str(row.get("focus") or "").strip()
            beat_list = [str(b) for b in (row.get("beats") or []) if str(b).strip()]
            hook = str(row.get("hook") or "").strip()
            item = {
                "number": num,
                "title": title[:30],
                "focus": focus,
                "approx_words": per,
                "hook": hook,
                "needs_plan": not bool(row.get("title")),
            }
            plan.append(item)
            chapters.append(
                {
                    "number": num,
                    "title": title[:30],
                    "outline": {
                        "title": title[:30],
                        "summary": focus,
                        "beats": beat_list or ([focus] if focus else []),
                        "hook": hook,
                        "characters": [
                            c.get("name")
                            for c in (ss.get("characters") or [])
                            if c.get("name")
                        ],
                        "foreshadow_plant": [],
                        "foreshadow_payoff": [],
                        "approx_words": per,
                    },
                    "draft": "",
                    "text": "",
                    "summary": "",
                    "plan_next": "",
                    "review": None,
                    "handoff": {},
                    "status": "planned",
                }
            )
        # 若仍不足 need，用完整 rebuild 补齐标题骨架
        if len(chapters) < need:
            plan = self._build_chapter_plan(raw_plan=plan, beats=beats, need=need, per=per)
            existing = {int(c.get("number") or 0): c for c in chapters}
            chapters = []
            for item in plan:
                num = int(item["number"])
                prev = existing.get(num) or {}
                chapters.append(
                    {
                        **prev,
                        "number": num,
                        "title": item.get("title") or prev.get("title") or f"节点{num}",
                        "outline": prev.get("outline")
                        or {
                            "title": item.get("title"),
                            "summary": item.get("focus") or "",
                            "beats": [item.get("focus") or ""],
                            "characters": [],
                            "foreshadow_plant": [],
                            "foreshadow_payoff": [],
                            "approx_words": per,
                        },
                        "draft": prev.get("draft") or "",
                        "text": prev.get("text") or "",
                        "summary": prev.get("summary") or "",
                        "plan_next": prev.get("plan_next") or "",
                        "review": prev.get("review"),
                        "handoff": prev.get("handoff") or {},
                        "status": prev.get("status") or "planned",
                    }
                )
        ss["chapter_plan"] = plan if len(plan) >= need else self._build_chapter_plan(
            raw_plan=plan, beats=beats, need=need, per=per
        )
        for item in ss["chapter_plan"]:
            if isinstance(item, dict):
                item["approx_words"] = per
        ss["target_words"] = target
        ss["chapter_count"] = need
        ss["chapter_note"] = (
            f"短篇目标约 {target} 字，规划 {need} 章（{need}×{per}＝{target}；现有 {len(chapters)} 章）。"
        )
        novel["short_story"] = ss
        arch = dict(novel.get("architecture") or {})
        arch["target_words"] = target
        arch["chapter_count"] = need
        novel["architecture"] = arch
        novel["chapters"] = sorted(chapters, key=lambda c: int(c.get("number") or 0))
        return self.use("save_novel", novel=novel)

    @staticmethod
    def _split_text_across_plan(text: str, plan_items: list[dict]) -> list[dict]:
        """Salvage: one blob → N planned chapters by paragraph chunks."""
        import re

        parts = [p.strip() for p in re.split(r"\n\s*\n+", text or "") if p.strip()]
        n = max(1, len(plan_items))
        if not parts:
            return [
                {"number": int(it.get("number") or i + 1), "title": it.get("title") or f"节点{i+1}", "text": ""}
                for i, it in enumerate(plan_items)
            ]
        # distribute paragraphs round-robin into n buckets preserving order via contiguous slices
        if len(parts) <= n:
            buckets = [[p] for p in parts] + [[] for _ in range(n - len(parts))]
        else:
            size = max(1, len(parts) // n)
            buckets = []
            idx = 0
            for i in range(n):
                take = size if i < n - 1 else len(parts) - idx
                buckets.append(parts[idx : idx + take])
                idx += take
        out = []
        for i, it in enumerate(plan_items):
            out.append(
                {
                    "number": int(it.get("number") or i + 1),
                    "title": it.get("title") or f"节点{i+1}",
                    "text": "\n\n".join(buckets[i]) if i < len(buckets) else "",
                }
            )
        return out

    def draft(self, novel_id: str) -> dict:
        from app.fanqie_rules import DEFAULT_SHORT_TARGET, coerce_book_target

        novel = self.use("get_novel", novel_id=novel_id)
        plan = novel.get("short_story") if isinstance(novel.get("short_story"), dict) else {}
        if not plan or not plan.get("chapter_plan") or len(plan.get("chapter_plan") or []) < 4:
            novel = self.plan(novel_id)
            plan = novel.get("short_story") or {}
        plan_items = [p for p in (plan.get("chapter_plan") or []) if isinstance(p, dict)]
        # Short stories still return multi-chapter JSON; give a large budget + salvage.
        target_words = coerce_book_target(
            plan.get("target_words") or (novel.get("meta") or {}).get("target_words"),
            fallback=DEFAULT_SHORT_TARGET,
        )
        budget = max(4096, min(16384, int(target_words * 2.2) + 1024))
        data = self.ask_json(
            short_story_draft_user(novel, plan),
            temperature=0.85,
            max_tokens=budget,
            retries=2,
            shorten_on_retry=True,
        )
        chapters_data = data.get("chapters") or []
        if not chapters_data and data.get("text"):
            chapters_data = self._split_text_across_plan(str(data.get("text") or ""), plan_items)
        elif len(chapters_data) == 1 and len(plan_items) >= 4:
            # 模型又把全书塞一章：按规划切开
            blob = str(chapters_data[0].get("text") or data.get("text") or "")
            chapters_data = self._split_text_across_plan(blob, plan_items)
        if data.get("title"):
            novel = self.use("get_novel", novel_id=novel_id)
            meta = dict(novel.get("meta") or {})
            meta["title"] = data["title"]
            novel["meta"] = meta
            self.use("save_novel", novel=novel)
        novel = self.use("get_novel", novel_id=novel_id)
        have = {int(c.get("number") or 0) for c in novel.get("chapters") or []}
        # 已有正文的原样记下来：模型这轮可能只回了摘要，不能拿摘要覆盖成稿。
        existing_body = {
            int(c.get("number") or 0): (c.get("text") or c.get("draft") or "").strip()
            for c in novel.get("chapters") or []
        }
        for item in chapters_data:
            num = int(item.get("number") or 0)
            if num and num not in have:
                novel.setdefault("chapters", []).append(
                    {
                        "number": num,
                        "title": item.get("title") or f"第{num}章",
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
                have.add(num)
        novel["chapters"] = sorted(novel.get("chapters") or [], key=lambda c: int(c.get("number") or 0))
        self.use("save_novel", novel=novel)

        last = None
        saved_nums: list[int] = []
        for item in sorted(chapters_data, key=lambda x: int(x.get("number") or 0)):
            num = int(item.get("number") or 0)
            if not num:
                continue
            new_text = str(item.get("text") or "").strip()
            old_text = existing_body.get(num) or ""
            # 护栏：本轮给的字数明显少于已有正文，说明模型回的是摘要/残段。
            # 以前这里直接 save_draft 覆盖，会把写好的 1200 字章节改成 30 字。
            if old_text and len(new_text) < max(400, int(len(old_text) * 0.6)):
                from app import runlog

                runlog.log(
                    f"第{num}章本轮仅返回 {len(new_text)} 字（已有 {len(old_text)} 字），"
                    "判定为摘要/残段，保留原正文",
                    kind="system",
                )
                continue
            last = self.use(
                "save_draft",
                novel_id=novel_id,
                number=num,
                data={
                    "title": item.get("title") or "",
                    "text": item.get("text") or "",
                    "plan_next": "",
                },
            )
            saved_nums.append(num)
        if last is None:
            raise RuntimeError("短篇正文生成失败：没有章节。")
        goal_now = self._short_chapter_goal(self.use("get_novel", novel_id=novel_id))
        self._bump_progress(
            novel_id,
            step="short_draft",
            current=max(saved_nums) if saved_nums else 1,
            goal=goal_now,
        )
        # 批量草稿常被模型写成百来字摘要：逐章自动扩到 floor
        last = self._ensure_short_chapters_length(novel_id, saved_nums)
        # 一次返回可能只写出前几章。缺的规划章要逐章补写，不能带着空章进入审校和完成。
        last = self._fill_missing_short_chapters(novel_id)
        return last

    def _short_chapter_goal(self, novel: dict) -> int:
        from app.fanqie_rules import as_int

        meta = novel.get("meta") or {}
        plan = novel.get("short_story") if isinstance(novel.get("short_story"), dict) else {}
        plan_items = [p for p in (plan.get("chapter_plan") or []) if isinstance(p, dict)]
        numbers = [int(c.get("number") or 0) for c in novel.get("chapters") or []]
        return max(
            1,
            len(plan_items),
            as_int(meta.get("target_chapters"), 0),
            as_int(plan.get("chapter_count"), 0),
            max(numbers) if numbers else 0,
        )

    def _missing_short_chapters(self, novel: dict) -> list[int]:
        # 「残段」（几十字的摘要）等同于没写。只看「是否非空」会把 20 字的碎片
        # 当成已完成，于是补写永远跳过这些章，最后带着残章去审校。
        stub = 300
        goal = self._short_chapter_goal(novel)
        by_num = {int(c.get("number") or 0): c for c in novel.get("chapters") or []}
        missing = []
        for num in range(1, goal + 1):
            chapter = by_num.get(num) or {}
            body = (chapter.get("text") or chapter.get("draft") or "").strip()
            if len(body) < stub:
                missing.append(num)
        return missing

    def _fill_missing_short_chapters(self, novel_id: str) -> dict:
        from app.fanqie_rules import as_int
        from app.jobctl import CONTROL
        from app.quality import length_floor, target_words_per_chapter
        from app import runlog

        novel = self.use("get_novel", novel_id=novel_id)
        missing = self._missing_short_chapters(novel)
        if not missing:
            return novel
        goal = self._short_chapter_goal(novel)
        runlog.log(
            f"短篇正文不足：已有正文的章未覆盖规划的 {goal} 章，开始补写第 {missing[0]}–{missing[-1]} 章（缺 {len(missing)} 章）",
            kind="system",
        )
        plan = novel.get("short_story") if isinstance(novel.get("short_story"), dict) else {}
        plan_by_num = {
            int(item.get("number") or 0): item
            for item in (plan.get("chapter_plan") or [])
            if isinstance(item, dict)
        }
        per = target_words_per_chapter(novel)
        floor = length_floor(per)
        last = novel
        for num in missing:
            CONTROL.checkpoint(novel_id)
            novel = self.use("get_novel", novel_id=novel_id)
            chapters = {int(c.get("number") or 0): c for c in novel.get("chapters") or []}
            if num not in chapters:
                item = plan_by_num.get(num) or {}
                novel.setdefault("chapters", []).append(
                    {
                        "number": num,
                        "title": item.get("title") or f"第{num}章",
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
                novel["chapters"] = sorted(novel["chapters"], key=lambda c: int(c.get("number") or 0))
                self.use("save_novel", novel=novel)
                chapters = {int(c.get("number") or 0): c for c in novel.get("chapters") or []}
            current = chapters.get(num) or {}
            if len((current.get("text") or current.get("draft") or "").strip()) >= 300:
                continue
            prev = chapters.get(num - 1) or {}
            prev_tail = (prev.get("text") or prev.get("draft") or "").strip()[-800:]
            item = plan_by_num.get(num) or {}
            outline = current.get("outline") if isinstance(current.get("outline"), dict) else {}
            title = item.get("title") or outline.get("title") or current.get("title") or f"第{num}章"
            focus = item.get("focus") or outline.get("summary") or ""
            ending = "这是最后一章，必须收束闭环，禁止未完待续。" if num == goal else "不要提前写完全书结局，给下一章留出承接。"
            meta = novel.get("meta") or {}
            prompt = f"""按番茄短篇的分章规划，只写第{num}章正文，不要重写其他章，也不要一次写完全书。
全书规划 {goal} 章，每章目标约 {per} 字，硬性下限 {floor} 字。
本章标题：{title}
本章要点：{focus}
{ending}
上一章结尾：
{prev_tail or "（这是第1章，没有上一章）"}
风格：{meta.get("style") or ""}
作者约束：{meta.get("user_guide") or "无"}
本章正文必须是可独立阅读的完整场景，用对话、动作和环境写满，禁止摘要。

输出 JSON：
{{"title": "{title}", "text": "本章正文"}}"""
            data = self.ask_json(
                prompt,
                temperature=0.85,
                max_tokens=max(3072, min(8192, int(per) * 3 + 512)),
                retries=2,
                shorten_on_retry=False,
            )
            body = str((data or {}).get("text") or "").strip()
            if not body:
                raise RuntimeError(f"短篇第{num}章补写失败：模型没有返回正文。")
            last = self.use(
                "save_draft",
                novel_id=novel_id,
                number=num,
                data={
                    "title": (data or {}).get("title") or title,
                    "text": body,
                    "plan_next": "",
                },
            )
            runlog.log(f"已补写短篇第{num}章", kind="system")
            self._bump_progress(novel_id, step="short_draft", current=num, goal=goal)
        last = self._ensure_short_chapters_length(novel_id, missing)
        novel = self.use("get_novel", novel_id=novel_id)
        still = self._missing_short_chapters(novel)
        if still:
            raise RuntimeError(
                "短篇仍未写满规划章数：缺少第 " + "、".join(str(n) for n in still) + " 章。"
            )
        return last

    @staticmethod
    def _regressed(old_text: str, new_text: str) -> bool:
        """新正文明显短于旧正文 → 视为摘要/残段，不应覆盖成稿。"""
        old_text = (old_text or "").strip()
        new_text = (new_text or "").strip()
        if not old_text:
            return False
        return len(new_text) < max(400, int(len(old_text) * 0.6))

    def revision_targets(self, novel: dict) -> list[int]:
        """算出「真正需要返工」的章号，而不是每次都重写全书。

        判据三条：
          1. 正文为空（缺章）；
          2. 正文低于字数下限；
          3. 审校 issue 明确点名了某一章。
        一条都不命中时返回空列表，交给调用方决定是否整篇重写。
        """
        from app.quality import chapter_length_report

        targets: set[int] = set()
        for num in self._missing_short_chapters(novel):
            targets.add(int(num))
        for ch in novel.get("chapters") or []:
            if not (ch.get("text") or ch.get("draft") or "").strip():
                continue
            try:
                length = chapter_length_report(novel, ch)
            except Exception:
                length = {}
            if not length.get("ok"):
                targets.add(int(ch.get("number") or 0))
        review = novel.get("short_story_review") or {}
        numbers = [int(c.get("number") or 0) for c in novel.get("chapters") or []]
        for issue in review.get("issues") or []:
            if not isinstance(issue, dict):
                continue
            if str(issue.get("severity") or "block") == "suggest":
                continue
            num = int(issue.get("chapter") or 0)
            if num in numbers:
                targets.add(num)
        return sorted(n for n in targets if n in numbers)

    def revise_chapters(self, novel_id: str, numbers: list[int]) -> dict:
        """只返工指定章：先补字数，再按审校意见改写。"""
        from app.jobctl import CONTROL
        from app.quality import chapter_length_report
        from app import runlog

        novel = self.use("get_novel", novel_id=novel_id)
        review = novel.get("short_story_review") or {}
        all_issues = [i for i in (review.get("issues") or []) if isinstance(i, dict)]
        goal = self._short_chapter_goal(novel)
        last = novel
        for num in numbers:
            CONTROL.checkpoint(novel_id)
            novel = self.use("get_novel", novel_id=novel_id)
            packed = self.use("get_chapter", novel_id=novel_id, number=num)
            chapter = packed["chapter"]
            novel = packed["novel"]
            body = (chapter.get("text") or chapter.get("draft") or "").strip()
            length = chapter_length_report(novel, chapter)
            bits: list[str] = []
            for issue in all_issues:
                if str(issue.get("severity") or "block") == "suggest":
                    continue
                if not issue.get("chapter") or int(issue.get("chapter") or 0) == num:
                    detail = issue.get("detail") or ""
                    sug = issue.get("suggestion") or ""
                    if detail or sug:
                        bits.append(f"- [{issue.get('type') or '问题'}] {detail}" + (f" → {sug}" if sug else ""))
            if not length.get("ok"):
                bits.append(
                    length.get("expand_note")
                    or f"本章过短（约{length.get('chars')}字），补写到至少{length.get('floor')}字。"
                )
            note = "按以下意见重写本章（不是润色）：\n" + ("\n".join(bits) if bits else "按审校意见改进")
            if not body:
                # 空章直接走补写，不走改写
                self._fill_missing_short_chapters(novel_id)
                last = self.use("get_novel", novel_id=novel_id)
            else:
                data = self.ask_json(
                    revise_user(novel, chapter, note),
                    temperature=0.75,
                    max_tokens=max(3072, min(8192, int(length.get("target") or 1500) * 3 + 512)),
                    retries=2,
                    shorten_on_retry=False,
                )
                new_text = str((data or {}).get("text") or "")
                if self._regressed(body, new_text):
                    runlog.log(
                        f"第{num}章返工只返回 {len(new_text.strip())} 字（原 {len(body)} 字），"
                        "判定为残段，保留原正文",
                        kind="system",
                    )
                else:
                    last = self.use("save_revision", novel_id=novel_id, number=num, data=data)
            runlog.log(f"已按审校意见返工第{num}章", kind="system")
            # 返工后若仍不达字数下限（模型经常只补几十字），再按字数门禁补一轮。
            last = self._ensure_short_chapters_length(novel_id, [num])
            self._bump_progress(novel_id, step="short_revise", current=num, goal=goal)
        return last

    def _bump_progress(self, novel_id: str, *, step: str, current: int, goal: int) -> None:
        """把真实写作进度回写到 run。

        以前短篇 draft 阶段只在开始时置 done=0，整个阶段结束才更新，
        于是前端一直显示「0/20」，看起来像一章都没写（实际在写）。
        """
        try:
            novel = self.use("get_novel", novel_id=novel_id)
            run = dict(novel.get("run") or {})
            chapters = novel.get("chapters") or []
            # 与 _missing_short_chapters 同口径：几十字的残段不算已写。
            done = sum(
                1
                for c in chapters
                if len(str(c.get("text") or c.get("draft") or "").strip()) >= 300
            )
            run.update(
                {
                    "step": step,
                    "status": "running",
                    "done": done,
                    "current_chapter": current,
                    "goal_chapters": goal,
                    "message": f"{step} · 第{current}章 · 进度 {done}/{goal}",
                }
            )
            novel["run"] = run
            self.use("save_novel", novel=novel)
        except Exception:
            pass

    def _ensure_short_chapters_length(self, novel_id: str, numbers: list[int], *, max_rounds: int = 2) -> dict:
        from app.quality import chapter_length_report

        last = self.use("get_novel", novel_id=novel_id)
        rounds = max(1, min(int(max_rounds or 2), 4))
        for num in numbers:
            for _ in range(rounds):
                packed = self.use("get_chapter", novel_id=novel_id, number=num)
                chapter = packed["chapter"]
                novel = packed["novel"]
                body = (chapter.get("text") or chapter.get("draft") or "").strip()
                if not body:
                    break
                length = chapter_length_report(novel, chapter)
                if length.get("ok"):
                    break
                note = (
                    f"【字数硬指标】本章当前 {length.get('chars')} 字，下限 {length.get('floor')} 字，"
                    f"还差约 {length.get('deficit')} 字。本轮输出必须 ≥ {length.get('floor')} 字"
                    f"（目标 {length.get('target')} 字），这是通过审校的唯一条件。\n"
                    "做法：不要压缩已有情节，在现有场景里展开——加 2~3 段具体对话、加人物的动作与心理、"
                    "加环境细节、加一次明确的代价或阻力。禁止空话注水，禁止重复已有句子。\n"
                    + (length.get("expand_note") or "")
                )
                data = self.ask_json(
                    revise_user(novel, chapter, note),
                    temperature=0.75,
                    max_tokens=max(3072, min(8192, int(length.get("target") or 1000) * 3 + 512)),
                    retries=2,
                    shorten_on_retry=False,
                )
                new_text = str((data or {}).get("text") or "")
                if self._regressed(body, new_text):
                    # 扩写阶段只允许变长；变短就当模型没听懂，跳过这一轮。
                    continue
                last = self.use("save_revision", novel_id=novel_id, number=num, data=data)
                # 下一轮开头会重新 get_chapter，自然拿到新字数并按差额继续催。
        return last


    def _count_tokens(self, text: str) -> int:
        import json
        import urllib.request

        try:
            req = urllib.request.Request(
                "http://127.0.0.1:11434/tokenize",
                data=json.dumps({"content": text or ""}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            tokens = payload.get("tokens")
            if isinstance(tokens, list):
                return len(tokens)
        except Exception:
            pass
        return len(text or "")

    def _review_scope_note(self, batch: list[dict], chapters: list[dict]) -> str:
        nums = [int(ch.get("number") or 0) for ch in batch]
        all_nums = [int(ch.get("number") or 0) for ch in chapters]
        first = min(all_nums) if all_nums else 1
        last = max(all_nums) if all_nums else 1
        bits = [
            "本次只审第 " + "、".join(str(n) for n in nums) + " 章。不要因为没看到其他章就判定缺章。"
        ]
        if first not in nums:
            bits.append("开篇检查只针对全书第1章。本批不含第1章时，不要因开篇未出现而判失败。")
        if last not in nums:
            bits.append("收束检查只针对全书最后一章。本批不含最后一章时，不要因结尾未收束而判失败。")
        return "\n".join(bits)

    def _review_prompt_tokens(self, novel: dict, batch: list[dict], plan: dict, chapters: list[dict]) -> int:
        prompt = short_story_review_user(novel, batch, plan) + "\n\n" + self._review_scope_note(batch, chapters)
        from app.prompts import SYSTEM
        from app.contextkit import clock_block

        system = SYSTEM + "\n\n" + clock_block()
        if self.skill:
            system = system + "\n\n你必须遵守下列技能说明：\n" + self.skill
        # Chat template overhead is small; keep extra room for the reply.
        return self._count_tokens(system) + self._count_tokens(prompt) + 128

    def _ask_short_review(self, novel: dict, batch: list[dict], plan: dict, chapters: list[dict]) -> dict:
        prompt = short_story_review_user(novel, batch, plan) + "\n\n" + self._review_scope_note(batch, chapters)
        try:
            data = self.ask_json(prompt, temperature=0.2, max_tokens=2048, retries=1)
        except Exception as exc:
            message = str(exc)
            if "exceed_context" not in message and "context size" not in message:
                raise
            if len(batch) <= 1:
                raise
            mid = max(1, len(batch) // 2)
            left = self._ask_short_review(novel, batch[:mid], plan, chapters)
            right = self._ask_short_review(novel, batch[mid:], plan, chapters)
            return self._merge_short_reviews([left, right])
        return data if isinstance(data, dict) else {}

    def _merge_short_reviews(self, parts: list[dict]) -> dict:
        merged: dict = {"pass": True, "issues": [], "checklist_notes": []}
        scores: dict = {}
        for part in parts:
            if not isinstance(part, dict):
                continue
            if not bool(part.get("pass")):
                merged["pass"] = False
            for issue in part.get("issues") or []:
                if issue not in merged["issues"]:
                    merged["issues"].append(issue)
            for note in part.get("checklist_notes") or []:
                if note not in merged["checklist_notes"]:
                    merged["checklist_notes"].append(note)
            raw_scores = part.get("fanqie_score")
            if isinstance(raw_scores, dict):
                for key, value in raw_scores.items():
                    try:
                        number = float(value)
                    except (TypeError, ValueError):
                        continue
                    if key not in scores or number < scores[key]:
                        scores[key] = number
        if scores:
            merged["fanqie_score"] = scores
        return merged

    def _normalize_issue_severity(self, issues: list) -> list:
        """给审校问题定级。小模型经常忘写 severity，把「略显拖沓」也算成硬伤。

        规则：显式 block 的保留；显式 suggest 的保留；没写 severity 的，
        按措辞判断——软性建议降级为 suggest，其余默认 block。
        """
        soft_words = (
            "略显",
            "稍显",
            "略",
            "稍",
            "可以",
            "建议",
            "不妨",
            "或许",
            "更",
            "增强",
            "提升",
            "加强",
            "节奏偏慢",
            "略显重复",
        )
        out = []
        for issue in issues or []:
            if not isinstance(issue, dict):
                continue
            item = dict(issue)
            sev = str(item.get("severity") or "").strip().lower()
            if sev not in {"block", "suggest"}:
                text = f"{item.get('detail') or ''}{item.get('suggestion') or ''}"
                sev = "suggest" if any(w in text for w in soft_words) else "block"
            item["severity"] = sev
            out.append(item)
        return out

    def _review_short_story_in_batches(self, novel: dict, chapters: list[dict], plan: dict) -> dict:
        from app import runlog

        # 留出审校 JSON 与 chat 模板的余量。上下文已从 20480 抬到 32768，
        # 这里同步放宽，避免 20 章被切成很多批导致跨章问题看不出来。
        ctx = 32768
        try:
            ctx = int(os.environ.get("AI_VIDEO_LLM_CTX", "32768") or 32768)
        except Exception:
            ctx = 32768
        limit = max(4000, int(ctx * 0.55))
        batches: list[list[dict]] = []
        current: list[dict] = []
        for chapter in chapters:
            trial = current + [chapter]
            if current and self._review_prompt_tokens(novel, trial, plan, chapters) > limit:
                batches.append(current)
                current = [chapter]
            else:
                current = trial
        if current:
            batches.append(current)
        if len(batches) > 1:
            runlog.log(
                f"短篇审校正文超过上下文，改为分 {len(batches)} 批审校",
                kind="agent",
            )
        parts = [self._ask_short_review(novel, batch, plan, chapters) for batch in batches]
        return self._merge_short_reviews(parts)

    def review(self, novel_id: str) -> dict:
        novel = self.use("get_novel", novel_id=novel_id)
        chapters = [
            ch
            for ch in (novel.get("chapters") or [])
            if (ch.get("text") or ch.get("draft") or "").strip()
        ]
        if not chapters:
            raise RuntimeError("短篇还没有正文。")
        plan = novel.get("short_story") if isinstance(novel.get("short_story"), dict) else {}
        data = self._review_short_story_in_batches(novel, chapters, plan)
        if not isinstance(data, dict):
            data = {}
        # 分级：只有 block 级才算不通过。纯润色建议不该触发整篇返工。
        issues = self._normalize_issue_severity(data.get("issues") or [])
        data["issues"] = issues
        blocking = [i for i in issues if i.get("severity") == "block"]
        data["pass"] = not blocking
        suggestions = [i for i in issues if i.get("severity") == "suggest"]
        if suggestions:
            data["suggestions"] = suggestions[:12]
        # attach same review onto every chapter; detail issues stay in batch field
        from app.quality import chapter_length_report, reconcile_review_length

        novel = self.use("get_novel", novel_id=novel_id)
        any_short = False
        for ch in novel.get("chapters") or []:
            if not (ch.get("text") or ch.get("draft") or "").strip():
                continue
            ch_issues = [
                i
                for i in (data.get("issues") or [])
                if not i.get("chapter") or int(i.get("chapter") or 0) in {0, int(ch.get("number") or 0)}
            ]
            length = chapter_length_report(novel, ch)
            if not length.get("ok"):
                any_short = True
            payload = reconcile_review_length(
                {"pass": bool(data.get("pass")), "issues": ch_issues or data.get("issues") or []},
                length,
            )
            self.use(
                "save_review",
                novel_id=novel_id,
                number=int(ch["number"]),
                data=payload,
            )
        novel = self.use("get_novel", novel_id=novel_id)
        if not isinstance(data, dict):
            data = {}
        if any_short:
            data["pass"] = False
        missing = self._missing_short_chapters(novel)
        if missing:
            data["pass"] = False
            issues = list(data.get("issues") or [])
            issues.append(
                {
                    "type": "结构/字数",
                    "severity": "block",
                    "detail": "正文没有写满规划章数，缺少第 " + "、".join(str(n) for n in missing) + " 章。",
                    "suggestion": "按分章规划补写缺失章节后再审校。",
                    "chapter": missing[0],
                }
            )
            data["issues"] = issues
        novel["short_story_review"] = data
        return self.use("save_novel", novel=novel)


class MemoryAgent(Agent):
    name = "memory"
    skill_file = "memory.md"
    model_role = "review"
    allowed_tools = ("get_chapter", "apply_commit", "unlock_chapter")

    def commit(self, novel_id: str, number: int) -> dict:
        from app.quality import chapter_length_report

        packed = self.use("get_chapter", novel_id=novel_id, number=number)
        chapter = packed["chapter"]
        novel = packed["novel"]
        if not chapter.get("text"):
            raise RuntimeError("这一章还没有正文。")
        length = chapter_length_report(novel, chapter)
        if not length.get("ok"):
            raise RuntimeError(length.get("reason") or "章长不足，不得定稿。")
        review = chapter.get("review") if isinstance(chapter.get("review"), dict) else None
        if not review or not review.get("pass"):
            raise RuntimeError("审校未通过，不得定稿。请先补写/改写并通过审校。")
        data = self.ask_json(commit_user(novel, chapter), temperature=0.2)
        return self.use("apply_commit", novel_id=novel_id, number=number, data=data)

    def unlock(self, novel_id: str, number: int) -> dict:
        return self.use("unlock_chapter", novel_id=novel_id, number=number)


# ---------------------------------------------------------------------------
# 妙笔生影 · 视频 5 核心 Agent（四大模块）
#   模块一 前置与提纯（文本）      script_extractor  分析小说 / 提纯 / 集解析（大纲→主资产→原文切分）（大纲→主资产→原文切分）
#   模块二 视觉资产建立（图片）    vision_translator 人物定妆入库 / 场景入库
#   模块三 核心切片与对镜（导演）  shot_director     切片对镜（微观分镜，单镜 4–8 秒）
#   模块四 视频生成与成片（合成）  video_crew + chief_reviewer
# ---------------------------------------------------------------------------


class ScriptExtractorAgent(Agent):
    """剧本提取师：分析小说 → 提纯（保存规划）→ 集解析（大纲→主资产→原文切分）。不拆镜头。"""

    name = "script_extractor"
    label = "剧本提取师"
    skill_files = (
        "novel_analysis.md",
        "script_characters.md",
        "script_worldbuilding.md",
        "episode_planning.md",
    )
    model_role = "write"
    allowed_tools = ("get_novel", "video_status", "video_open", "video_run_director", "video_confirm")

    def purify(self, novel_id: str) -> dict:
        self.use("video_open", novel_id=novel_id)
        return self.use("video_run_director", novel_id=novel_id)


class VisionTranslatorAgent(Agent):
    """视觉翻译官 & 定妆师：中文设定 → 英文 Flux Prompt；定妆/场景入库与风格统一。"""

    name = "vision_translator"
    label = "视觉翻译官&定妆师"
    skill_files = ("prompt_translation.md", "asset_management.md", "video_aesthetic.md")
    model_role = "write"
    allowed_tools = ("get_novel", "video_status")


class ShotDirectorAgent(Agent):
    """分镜导演 & 调度员：单集微观切片（4–8 秒）+ 资产绑定 + 引擎调度 + 声音设计。"""

    name = "shot_director"
    label = "分镜导演&调度员"
    skill_files = (
        "shot_splitting.md",
        "asset_binding.md",
        "engine_dispatch.md",
        "audio_design.md",
    )
    model_role = "write"
    allowed_tools = ("get_novel", "video_status", "video_open")


class VideoCrewAgent(Agent):
    """执行剧组：Flux 首帧 / edge-tts 配音 / H3·LTX 视频；任务队列与运镜。"""

    name = "video_crew"
    label = "执行剧组"
    skill_files = ("render_queue.md", "video_camera.md")
    model_role = "write"
    allowed_tools = (
        "get_novel",
        "video_status",
        "video_queue_step",
        "video_retry_clip",
        "video_export",
    )

    def advance(self, novel_id: str, *, max_steps: int = 1) -> dict:
        return self.use("video_queue_step", novel_id=novel_id, max_steps=max_steps)


class ChiefReviewerAgent(Agent):
    """终审导演：审片风控（脸崩/嘴型/闪烁/手部畸形）+ 合片。"""

    name = "chief_reviewer"
    label = "终审导演"
    skill_files = ("quality_control.md", "timeline_merge.md")
    model_role = "review"
    allowed_tools = (
        "get_novel",
        "video_status",
        "video_queue_step",
        "video_retry_clip",
    )


# 已退役的旧视频角色：保留类名避免旧 import 报错，但不再进入视频花名册。
class VideoDirectorAgent(ScriptExtractorAgent):
    """Retired → script_extractor."""


class VideoCreativeAgent(ScriptExtractorAgent):
    """Retired → script_extractor."""


class VideoCameraAgent(VideoCrewAgent):
    """Retired → video_crew (video_camera.md)."""


class VideoAestheticAgent(VisionTranslatorAgent):
    """Retired → vision_translator (video_aesthetic.md)."""


class VideoReviewAgent(ChiefReviewerAgent):
    """Retired → chief_reviewer."""


class ShortDramaAgent(IdeationAgent):
    """独立短剧编剧 Agent：只做前期策划/编剧，输出结构化项目底稿。

    挂载 4 个独立技能：
    short_drama_planning.md / short_drama_writing.md /
    short_drama_character.md / short_drama_hook.md
    不加载番茄短篇规范，不调度 Flux/H3/切片队列。
    """

    name = "short_drama"
    label = "短剧编剧"
    skill_files = SHORT_DRAMA_SKILLS
    model_role = "write"

    def create_novel_from_chat(self, chat_id: str, *, format: str = "short_drama") -> dict:
        from app.video.short_drama_seed import (
            novel_meta_extras_from_draft,
            novel_payload_extras_from_draft,
            normalize_short_drama_draft,
            seed_video_project,
        )

        chat = self.use("load_chat", chat_id=chat_id)
        user_bits = [
            item.get("content", "").strip()
            for item in chat.get("messages") or []
            if item.get("role") == "user" and item.get("content", "").strip()
        ]
        if not user_bits:
            raise RuntimeError("先聊几句短剧创意，再创建短剧。")

        raw: dict = {}
        # 结构化提取阶段用纯 JSON 指令，避免 4 个编剧技能里的 Markdown 模板干扰模型输出格式
        old_skill = self.skill
        self.skill = (
            "你是短剧底稿整理器：只输出可解析 JSON，不要 Markdown 代码块，不要解释。"
            "严格提取对话里的全部集数（20–30 集逐集输出，不省略）、角色、场景、画幅风格与道具动作。"
        )
        try:
            data = self.ask_json(
                summarize_short_drama_user(chat.get("messages") or []),
                temperature=0.25,
                max_tokens=12000,
                retries=2,
            )
            if isinstance(data, dict):
                raw = data
        except (LLMError, RuntimeError):
            raw = {}
        finally:
            self.skill = old_skill

        draft = normalize_short_drama_draft(
            raw,
            user_bits=user_bits,
            fallback_title="",
        )
        title = draft.get("title") or "未命名短剧"
        ep_n = int(draft.get("episode_count") or 24)
        ep_sec = int(draft.get("episode_sec") or 120)
        meta = {
            "title": title,
            "topic": draft.get("logline") or title,
            "genre": draft.get("genre") or "都市/职场",
            "style": draft.get("style_advice") or "短剧，强钩子，快节奏，可拍摄",
            "user_guide": (
                "短剧编剧底稿：强钩子、快节奏、动作可视化、对话简洁、少抽象心理描写；"
                "每集有反转/悬念；只做前期策划/编剧，不直接调度 Flux/H3/切片队列。"
            ),
            "words_per_chapter": 800,
            "target_words": 0,
            "target_chapters": ep_n,
            "book_chapters": ep_n,
            "format": "short_drama",
            "project_type": "short_drama",
            "episode_count": ep_n,
            "episode_sec": ep_sec,
            "aspect": draft.get("aspect") or "9:16",
            "style_label": draft.get("style_label") or "真人",
            "style_advice": draft.get("style_advice") or "",
            "logline": draft.get("logline") or "",
            "synopsis": draft.get("logline") or "",
            "idea": {
                "hooks": [draft.get("logline")] if draft.get("logline") else [],
                "recommended_route": "短剧编剧底稿 → 视频工作室",
            },
            "chat_id": chat_id,
            "source_text": "\n\n".join(user_bits)[:20000],
            "agent": "short_drama",
        }
        novel = self.use("create_novel", meta=meta)
        # create_novel 只认基础字段；其余结构化底稿/项目扩展在这里补齐
        extras = novel_payload_extras_from_draft(
            draft, user_text="\n\n".join(user_bits), chat_id=chat_id
        )
        merged_meta = dict(novel.get("meta") or {})
        merged_meta.update(novel_meta_extras_from_draft(draft))
        merged_meta["source_text"] = "\n\n".join(user_bits)[:20000]
        merged_meta["idea"] = meta["idea"]
        merged_meta["user_guide"] = meta["user_guide"]
        novel["meta"] = merged_meta
        novel["short_drama"] = extras["short_drama"]
        novel["story_bible"] = extras["story_bible"]
        novel["chapters"] = extras["chapters"]
        novel["memory"] = extras["memory"]
        novel["idea"] = extras["idea"]
        novel["architecture"] = extras["architecture"]
        novel["chat_id"] = chat_id
        novel = self.use("save_novel", novel=novel)

        # 初始化视频项目：project.type=short_drama，阶段直接落在 purify
        seed_video_project(
            self.toolkit.store.root,
            novel["id"],
            draft,
            title=title,
        )

        chat["draft"] = {
            "format": "short_drama",
            "project_type": "short_drama",
            "title": title,
            "episode_count": ep_n,
            "episode_sec": ep_sec,
            "aspect": draft.get("aspect"),
            "style_label": draft.get("style_label"),
        }
        chat["short_drama"] = draft
        chat["novel_id"] = novel["id"]
        self.use("save_chat", chat=chat)
        return novel


class AgentRoster:
    def __init__(self, llm_factory, tools: ToolKit) -> None:
        self.ideation = IdeationAgent(llm_factory, tools)
        self.short_drama = ShortDramaAgent(llm_factory, tools)
        self.architect = ArchitectAgent(llm_factory, tools)
        self.planner = PlannerAgent(llm_factory, tools)
        self.writer = WriterAgent(llm_factory, tools)
        self.reviewer = ReviewerAgent(llm_factory, tools)
        self.short_story = ShortStoryAgent(llm_factory, tools)
        self.memory = MemoryAgent(llm_factory, tools)
        self.script_extractor = ScriptExtractorAgent(llm_factory, tools)
        self.vision_translator = VisionTranslatorAgent(llm_factory, tools)
        self.shot_director = ShotDirectorAgent(llm_factory, tools)
        self.video_crew = VideoCrewAgent(llm_factory, tools)
        self.chief_reviewer = ChiefReviewerAgent(llm_factory, tools)
        # 兼容旧属性名（指向替代它的新 Agent）
        self.video_director = self.script_extractor
        self.video_creative = self.script_extractor
        self.video_camera = self.video_crew
        self.video_aesthetic = self.vision_translator
        self.video_review = self.chief_reviewer

    def list_agents(self) -> list[dict]:
        return [
            agent.info()
            for agent in (
                self.ideation,
                self.short_drama,
                self.architect,
                self.planner,
                self.writer,
                self.reviewer,
                self.short_story,
                self.memory,
                self.script_extractor,
                self.vision_translator,
                self.shot_director,
                self.video_crew,
                self.chief_reviewer,
            )
        ]

    def list_video_agents(self) -> list[dict]:
        """视频工作室花名册：5 个核心 Agent，按四大模块排列。"""
        return [
            agent.info()
            for agent in (
                self.script_extractor,
                self.vision_translator,
                self.shot_director,
                self.video_crew,
                self.chief_reviewer,
            )
        ]

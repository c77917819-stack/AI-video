from __future__ import annotations

import re
import time
from datetime import datetime
from pathlib import Path
from typing import Iterator
from zoneinfo import ZoneInfo

from app.agents.base import SKILLS_DIR, Agent
from app.llm import LLMError
from app.prompts import (
    CHAT_SYSTEM,
    CHAT_SYSTEM_SHORT_DRAMA,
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
        "save_chat_images",
        "new_chat",
        "create_novel",
        "get_novel",
        "save_novel",
        "research_creative",
        "search_local",
        "search_web",
    )

    @staticmethod
    def _read_skill(name: str) -> str:
        path = SKILLS_DIR / name
        return path.read_text(encoding="utf-8") if path.is_file() else ""

    def _chat_agent_kind(self, chat: dict | None = None) -> str:
        """novel | short_drama | writer | topic | benchmark | custom."""
        known = {"novel", "short_drama", "writer", "topic", "benchmark", "custom"}
        kind = str((chat or {}).get("agent_kind") or "").strip()
        if kind in known:
            return kind
        store = getattr(self.toolkit, "store", None)
        if store and hasattr(store, "active_consult_agent"):
            try:
                active = store.active_consult_agent() or {}
                k = str(active.get("kind") or "").strip()
                if k in known:
                    return k
                if str(active.get("id") or "") == getattr(store, "SHORT_DRAMA_AGENT_ID", "short_drama"):
                    return "short_drama"
            except Exception:
                pass
        return "novel"

    def _chat_system(self, user_text: str, *, chat: dict | None = None) -> tuple[str, list[str]]:
        """闲聊：ideation + 常驻番茄短篇要点；短剧 Agent 偏分集节奏；始终挂系统时钟。"""
        from app.contextkit import clock_block
        from app.fanqie_rules import chat_rules_brief

        kind = self._chat_agent_kind(chat)
        system = CHAT_SYSTEM_SHORT_DRAMA if kind == "short_drama" else CHAT_SYSTEM
        parts = [
            system,
            clock_block(),
            self.skill or self._read_skill("ideation.md"),
            chat_rules_brief(),
        ]
        used = ["ideation.md", "short_story.md"]
        # 常驻挂 short_story skill 全文（与 fanqie_rules 同源摘要）
        short_body = self._read_skill("short_story.md")
        if short_body:
            label = "短剧主技能" if kind == "short_drama" else "常驻技能"
            parts.append(f"【{label} · short_story.md】\n{short_body}")
        if kind == "short_drama":
            parts.append(
                "【短剧 Agent 焦点】优先澄清：钩子、人物欲望、单集冲突、分集节奏、目标集数；"
                "引导确认流：选材 → 设定 → 大纲；检索卡片可点进选材；"
                "给可执行的短剧大纲/分集建议；提示作者点「短剧」开写，再到视频提纯。"
            )
        elif kind == "writer":
            parts.append(
                "【编剧模板焦点】抠人物动机、欲望障碍、冲突升级、可演对白与场次节奏；"
                "检索结果可建议作者点选进设定。"
            )
        elif kind == "topic":
            parts.append(
                "【选题模板焦点】找题材切口、卖点、差异化与可拍/可写性；"
                "市场趋势题可检索，卡片点选进设定。"
            )
        elif kind == "benchmark":
            parts.append(
                "【对标模板焦点】拆对标作品的钩子、节奏、人设与可借鉴点；勿整段照抄；"
                "对标条目可点进设定。"
            )
        text = user_text or ""
        for keys, skill_name in _CHAT_SKILL_RULES:
            if any(k in text for k in keys):
                body = self._read_skill(skill_name)
                if body and skill_name not in used:
                    parts.append(f"【按需技能 · {skill_name}】\n{body}")
                    used.append(skill_name)
        return "\n\n".join(p for p in parts if p.strip()), used

    @staticmethod
    def _with_image_refs(text: str, images: list[dict] | None) -> str:
        body = (text or "").strip()
        refs = [img for img in (images or []) if isinstance(img, dict)]
        if not refs:
            return body
        lines = []
        for i, img in enumerate(refs, 1):
            name = str(img.get("name") or f"image_{i}").strip() or f"image_{i}"
            url = str(img.get("url") or "").strip()
            lines.append(f"{i}. {name}" + (f"（{url}）" if url else ""))
        block = "【附图】\n" + "\n".join(lines)
        return f"{body}\n\n{block}".strip() if body else block

    def _chat_messages(self, chat: dict, *, system: str) -> list[dict]:
        messages = [{"role": "system", "content": system}]
        for item in chat["messages"][-20:]:
            if item.get("role") in {"user", "assistant"}:
                content = item.get("content", "")
                if item.get("role") == "user" and item.get("images"):
                    content = self._with_image_refs(content, item.get("images"))
                messages.append({"role": item["role"], "content": content})
        return messages

    def _research_context(
        self, user_text: str, *, force: bool = False, chat: dict | None = None
    ) -> dict:
        """顾问检索：默认按 needs_research；市场趋势按需搜；force/明确「联网」时必搜网页。"""
        from app.contextkit import clock_block
        from app.searchkit import research_for_chat

        store = getattr(self.toolkit, "store", None)
        kind = self._chat_agent_kind(chat)
        try:
            return research_for_chat(store, user_text, force=force, agent_kind=kind)
        except Exception as exc:
            return {
                "used": False,
                "query": "",
                "hits": [],
                "brief": clock_block(),
                "skills": [],
                "clock": True,
                "error": f"{type(exc).__name__}: {exc}",
                "agent_kind": kind,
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

    def _agent_briefs(self, user_text: str, *, research: dict, novel: dict | None) -> dict:
        """咨询链路只跑 Ideation（创意分析）；正文写作走「根据对话创建书/短篇」。"""
        from app.fanqie_rules import chat_rules_brief

        agents: list[str] = ["Ideation"]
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
        fanqie = chat_rules_brief()
        model_name = ""
        try:
            model_name = str(getattr(self.llm(), "model", "") or "")
        except Exception:
            model_name = ""

        t0 = time.perf_counter()
        try:
            briefs["Ideation"] = self.ask_text(
                [
                    {
                        "role": "system",
                        "content": (
                            "你是 Ideation Agent（创意分析）。输出中文要点："
                            "①立意 ②主冲突 ③调性/风险 ④是否适合番茄短篇（字数/钩子/分章提醒）。"
                            "禁止写章节正文/开篇试写，禁止 JSON。"
                            + (f"\n\n{self.skill}" if self.skill else "")
                            + f"\n\n{fanqie}"
                        ),
                    },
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
                f"ideation model={model_name or 'write'} ms={ms} chars={len(briefs['Ideation'])}"
            )
        except LLMError as exc:
            ms = int((time.perf_counter() - t0) * 1000)
            briefs["Ideation"] = f"（Ideation 暂不可用：{exc}）"
            timings.append(
                {"step": "ideation", "model": model_name or "write", "ms": ms, "ok": False, "error": str(exc)[:120]}
            )
            _chat_consult_log(f"ideation FAIL model={model_name or 'write'} ms={ms} err={exc}")

        return {
            "agents": agents,
            "briefs": briefs,
            "novel_line": novel_line,
            "timings": timings,
            "models": {"ideation": model_name},
        }

    def _messages_chat_direct(
        self,
        chat: dict,
        *,
        system: str,
        research: dict | None = None,
        novel_line: str = "",
    ) -> list[dict]:
        """豆包式直出：不塞工序模板；检索仅静默附在上下文。"""
        from app.contextkit import clock_block

        messages = self._chat_messages(chat, system=system)
        research = research or {}
        bits: list[str] = [
            "【对话风格】像即时聊天直接回；短促自然；不要工序条、不要「本轮：…→…」。",
            "禁止进度话；禁止强制 ### 分节。需要建议时口语说即可。",
            "禁止「好的，用户…/我需要…/首先…」思维链；第一句就对作者说。",
        ]
        if research.get("used") or research.get("hits") or research.get("explicit_web"):
            web_n = int(research.get("web_hits") or 0)
            if research.get("explicit_web"):
                bits.append(
                    f"作者要真实/联网：只依据【联网摘要】；网页命中 {web_n} 条；无效就直说未命中。"
                )
            elif research.get("market"):
                bits.append(
                    "作者在问市场/爱看什么/吸引用户：把【检索摘要】收成口语结论"
                    "（题材趋势、为何爱看、可用钩子）；对准番茄或抖音短剧语境；勿整段照抄。"
                )
            else:
                bits.append("外部事实以检索为准；没检索到的别假装查过。")
            bits.append((research.get("brief") or clock_block()).strip())
        elif novel_line:
            bits.append(novel_line)
        if novel_line and (research.get("used") or research.get("hits")):
            bits.append(novel_line)
        messages.insert(1, {"role": "system", "content": "\n\n".join(b for b in bits if b)})
        return messages

    def _prepare_reply(
        self, text: str, *, chat: dict | None = None
    ) -> tuple[str, list[str], dict, dict, list[str]]:
        """默认直出聊天；仅必要时静默搜网（不再每轮跑 Ideation 工序）。"""
        system, used = self._chat_system(text, chat=chat)
        t_search = time.perf_counter()
        from app.searchkit import needs_explicit_web, needs_research

        force_web = needs_explicit_web(text)
        do_search = force_web or needs_research(text)
        if do_search:
            research = self._research_context(text, force=force_web, chat=chat)
        else:
            from app.contextkit import clock_block

            research = {
                "used": False,
                "query": "",
                "hits": [],
                "brief": clock_block(),
                "skills": [],
                "clock": True,
                "web_hits": 0,
                "local_hits": 0,
                "explicit_web": False,
            }
        search_ms = int((time.perf_counter() - t_search) * 1000)
        n_hits = len(research.get("hits") or [])
        _chat_consult_log(
            f"search do={int(do_search)} force={int(force_web)} web={research.get('web_hits', 0)} "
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
                "skipped": not do_search,
            }
        )
        if research.get("used") and "research.md" not in used:
            body = self._read_skill("research.md")
            if body:
                system = system + f"\n\n【按需技能 · research.md】\n{body}"
                used.append("research.md")
        used = [s for s in used if s != "writing.md"]
        novel = self._focus_novel()
        novel_line = ""
        if novel:
            meta = novel.get("meta") or {}
            novel_line = (
                f"在办书：《{meta.get('title') or '未命名'}》·{meta.get('genre') or ''}·"
                f"{meta.get('format') or ''}"
            )
        agent_pack = {
            "agents": ["顾问"],
            "briefs": {},
            "novel_line": novel_line,
            "timings": [],
            "models": {},
        }
        agents = ["顾问"]
        return system, used, research, agent_pack, agents

    def reply(self, chat_id: str, user_text: str, images: list[dict] | None = None) -> dict:
        from app.contextkit import answer_clock_plain, is_pure_clock_question

        text = (user_text or "").strip()
        saved_images = self.use("save_chat_images", chat_id=chat_id, images=images or [])
        if not text and not saved_images:
            raise RuntimeError("先说一句你的想法，或附上图片。")
        chat = self.use("load_chat", chat_id=chat_id)
        user_msg: dict = {"role": "user", "content": text or "（附图）"}
        if saved_images:
            user_msg["images"] = saved_images
        chat["messages"].append(user_msg)
        llm_text = self._with_image_refs(text, saved_images)
        if is_pure_clock_question(text) and not saved_images:
            reply = answer_clock_plain()
            chat["messages"].append(
                {
                    "role": "assistant",
                    "content": reply,
                    "agent": "Ideation",
                    "agents": ["Ideation"],
                    "skills": [],
                }
            )
            chat["last_research"] = {
                "used": True,
                "query": "system_clock_Asia/Shanghai",
                "clock": True,
            }
            return self.use("save_chat", chat=chat)
        system, used, research, agent_pack, agents = self._prepare_reply(llm_text, chat=chat)
        messages = self._messages_chat_direct(
            chat,
            system=system,
            research=research,
            novel_line=str(agent_pack.get("novel_line") or ""),
        )
        model_name = ""
        try:
            model_name = str(getattr(self.llm(), "model", "") or "")
        except Exception:
            pass
        t_reply = time.perf_counter()
        try:
            reply = self.ask_text(messages, temperature=0.75)
        except LLMError:
            reply = (
                "本地模型还没连上，你的话我先记着。"
                "可以继续说人物、冲突或调性；想开写就点「根据对话创建书」。"
            )
        reply_ms = int((time.perf_counter() - t_reply) * 1000)
        try:
            from app.chat_clean import strip_assistant_cot

            reply = strip_assistant_cot(reply) or "……"
        except Exception:
            reply = (reply or "").strip() or "……"
        _chat_consult_log(f"reply model={model_name or 'write'} ms={reply_ms} chars={len(reply or '')}")
        timings = list(research.get("timings") or [])
        timings.append({"step": "reply", "model": model_name or "write", "ms": reply_ms, "ok": True})
        hits = [
            {
                "title": h.get("title") or "",
                "snippet": h.get("snippet") or "",
                "url": h.get("url") or "",
                "source": h.get("source") or "",
            }
            for h in (research.get("hits") or [])[:8]
            if (h.get("title") or h.get("snippet"))
        ]
        chat["last_research"] = {
            "used": bool(research.get("used")),
            "query": research.get("query") or "",
            "sources": [h.get("title") for h in hits],
            "hits": hits,
            "agents": agents,
            "briefs": {},
            "timings": timings,
            "models": {},
            "flow": "chat_direct",
            "cached": bool(research.get("cached")),
            "market": bool(research.get("market")),
        }
        asst: dict = {
            "role": "assistant",
            "content": reply.strip(),
            "agent": "顾问",
            "agents": agents,
            "skills": used,
        }
        if hits:
            asst["research_hits"] = hits
        try:
            from app.choice_cards import build_choice_cards

            asst["choice_cards"] = build_choice_cards(
                reply=reply.strip(),
                hits=hits,
                chat=chat,
                agent_kind=self._chat_agent_kind(chat),
                market=bool(research.get("market")),
            )
        except Exception:
            pass
        chat["messages"].append(asst)
        return self.use("save_chat", chat=chat)

    def reply_stream(self, chat_id: str, user_text: str, images: list[dict] | None = None) -> Iterator[dict]:
        """豆包式直出：尽快流式回话；搜网仅必要时静默，不展示工序条。"""
        from app.contextkit import answer_clock_plain, is_pure_clock_question

        text = (user_text or "").strip()
        saved_images = self.use("save_chat_images", chat_id=chat_id, images=images or [])
        if not text and not saved_images:
            yield {"event": "error", "message": "先说一句你的想法，或附上图片。"}
            return
        chat = self.use("load_chat", chat_id=chat_id)
        user_msg: dict = {"role": "user", "content": text or "（附图）"}
        if saved_images:
            user_msg["images"] = saved_images
        chat["messages"].append(user_msg)
        self.use("save_chat", chat=chat)
        llm_text = self._with_image_refs(text, saved_images)
        if is_pure_clock_question(text) and not saved_images:
            reply = answer_clock_plain()
            yield {"event": "meta", "agents": ["顾问"], "skills": [], "flow": "chat_direct"}
            yield {"event": "token", "text": reply}
            chat["messages"].append(
                {
                    "role": "assistant",
                    "content": reply,
                    "agent": "顾问",
                    "agents": ["顾问"],
                    "skills": [],
                }
            )
            chat["last_research"] = {
                "query": "system_clock_Asia/Shanghai",
                "sources": ["Asia/Shanghai 系统时钟"],
                "clock": True,
                "flow": "chat_direct",
            }
            saved = self.use("save_chat", chat=chat)
            yield {"event": "done", "chat": saved}
            return
        from app.searchkit import needs_explicit_web, needs_research, rewrite_query

        # 短跟进拼上条用户话，便于静默检索（不弹工序 UI）
        search_text = llm_text
        if len(rewrite_query(llm_text)) < 8 or (
            needs_research(llm_text)
            and not any(c.isalnum() or ("\u4e00" <= c <= "\u9fff") for c in rewrite_query(llm_text))
        ):
            prev_users = [
                m.get("content") or ""
                for m in (chat.get("messages") or [])
                if m.get("role") == "user"
            ]
            if len(prev_users) >= 2:
                search_text = f"{prev_users[-2]}\n{llm_text}"

        force_web = needs_explicit_web(text) or needs_explicit_web(search_text)
        # 豆包式直出：默认不卡检索；仅「明确联网」或强需研究时后台搜，并持续 ping 防 UI 挂死
        will_search = force_web or needs_research(search_text)
        # 立刻告诉前端：直出模式，不要工序条；马上进入 typing
        agent_kind = self._chat_agent_kind(chat)
        agent_label = "短剧 Agent" if agent_kind == "short_drama" else "顾问"
        yield {
            "event": "meta",
            "agents": [agent_label],
            "skills": [],
            "flow": "chat_direct",
            "flow_label": "",
            "typing": True,
            "agent_kind": agent_kind,
        }
        yield {"event": "typing", "phase": "start"}

        system, used = self._chat_system(llm_text, chat=chat)
        t_search = time.perf_counter()
        if will_search:
            import concurrent.futures

            research = None
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                fut = pool.submit(
                    lambda: self._research_context(search_text, force=force_web, chat=chat)
                )
                # 最长等待：明确联网 8s，其它 3.5s；超时则降级时钟块，先出字
                deadline = time.perf_counter() + (8.0 if force_web else 3.5)
                while research is None:
                    if fut.done():
                        try:
                            research = fut.result()
                        except Exception as exc:  # noqa: BLE001
                            from app.contextkit import clock_block

                            research = {
                                "used": False,
                                "query": "",
                                "hits": [],
                                "brief": clock_block(),
                                "skills": [],
                                "clock": True,
                                "web_hits": 0,
                                "local_hits": 0,
                                "explicit_web": force_web,
                                "error": f"{type(exc).__name__}: {exc}",
                            }
                        break
                    if time.perf_counter() >= deadline:
                        from app.contextkit import clock_block

                        research = {
                            "used": False,
                            "query": "",
                            "hits": [],
                            "brief": clock_block(),
                            "skills": [],
                            "clock": True,
                            "web_hits": 0,
                            "local_hits": 0,
                            "explicit_web": force_web,
                            "timeout": True,
                        }
                        break
                    yield {"event": "ping", "phase": "search", "t": time.time()}
                    time.sleep(0.28)
        else:
            from app.contextkit import clock_block

            research = {
                "used": False,
                "query": "",
                "hits": [],
                "brief": clock_block(),
                "skills": [],
                "clock": True,
                "web_hits": 0,
                "local_hits": 0,
                "explicit_web": False,
            }
        search_ms = int((time.perf_counter() - t_search) * 1000)
        yield {"event": "typing", "phase": "model"}
        n_hits = len(research.get("hits") or [])
        _chat_consult_log(
            f"stream search do={int(will_search)} force={int(force_web)} "
            f"web={research.get('web_hits', 0)} ms={search_ms} hits={n_hits}"
        )
        research["timings"] = [
            {
                "step": "search",
                "ms": search_ms,
                "hits": n_hits,
                "web_hits": research.get("web_hits", 0),
                "local_hits": research.get("local_hits", 0),
                "force": force_web,
                "skipped": not will_search,
            }
        ]
        if research.get("used") and "research.md" not in used:
            body = self._read_skill("research.md")
            if body:
                system = system + f"\n\n【按需技能 · research.md】\n{body}"
                used.append("research.md")
        used = [s for s in used if s != "writing.md"]

        novel = self._focus_novel()
        novel_line = ""
        if novel:
            meta = novel.get("meta") or {}
            novel_line = (
                f"在办书：《{meta.get('title') or '未命名'}》·{meta.get('genre') or ''}·"
                f"{meta.get('format') or ''}"
            )
        agents = ["顾问"]
        messages = self._messages_chat_direct(
            chat, system=system, research=research, novel_line=novel_line
        )
        model_name = ""
        try:
            model_name = str(getattr(self.llm(), "model", "") or "")
        except Exception:
            pass
        chunks: list[str] = []
        t_reply = time.perf_counter()
        try:
            for delta in self.llm().stream_chat_messages(messages, temperature=0.75, max_tokens=1200):
                if not delta:
                    continue
                chunks.append(delta)
                yield {"event": "token", "text": delta}
        except LLMError:
            fallback = (
                "本地模型还没连上，你的话我先记着。"
                "可以继续说人物、冲突或调性；想开写就点「根据对话创建书」。"
            )
            chunks = [fallback]
            yield {"event": "token", "text": fallback}
        reply = "".join(chunks).strip() or "……"
        try:
            from app.chat_clean import strip_assistant_cot

            reply = strip_assistant_cot(reply) or "……"
        except Exception:
            pass
        reply_ms = int((time.perf_counter() - t_reply) * 1000)
        _chat_consult_log(
            f"reply_stream model={model_name or 'write'} ms={reply_ms} chars={len(reply)}"
        )
        timings = list(research.get("timings") or [])
        timings.append(
            {"step": "reply", "model": model_name or "write", "ms": reply_ms, "ok": True, "stream": True}
        )
        hits = [
            {
                "title": h.get("title") or "",
                "snippet": h.get("snippet") or "",
                "url": h.get("url") or "",
                "source": h.get("source") or "",
            }
            for h in (research.get("hits") or [])[:8]
            if (h.get("title") or h.get("snippet"))
        ]
        chat["last_research"] = {
            "query": research.get("query"),
            "sources": [h.get("title") for h in hits],
            "hits": hits,
            "agents": agents,
            "briefs": {},
            "timings": timings,
            "models": {},
            "flow": "chat_direct",
            "used": bool(research.get("used")),
            "cached": bool(research.get("cached")),
            "market": bool(research.get("market")),
        }
        asst: dict = {
            "role": "assistant",
            "content": reply,
            "agent": "顾问",
            "agents": agents,
            "skills": used,
        }
        if hits:
            asst["research_hits"] = hits
        try:
            from app.choice_cards import build_choice_cards

            asst["choice_cards"] = build_choice_cards(
                reply=reply,
                hits=hits,
                chat=chat,
                agent_kind=self._chat_agent_kind(chat),
                market=bool(research.get("market")),
            )
        except Exception:
            pass
        chat["messages"].append(asst)
        saved = self.use("save_chat", chat=chat)
        yield {"event": "done", "chat": saved}

    def create_novel_from_chat(self, chat_id: str, *, format: str = "serial") -> dict:
        chat = self.use("load_chat", chat_id=chat_id)
        user_bits = [
            item.get("content", "").strip()
            for item in chat.get("messages") or []
            if item.get("role") == "user" and item.get("content", "").strip()
        ]
        # fold consult draft picks / 选材→设定→大纲 into topic seed
        draft0 = chat.get("draft") if isinstance(chat.get("draft"), dict) else {}
        notes = str((draft0 or {}).get("setting_notes") or "").strip()
        flow = (draft0 or {}).get("flow") if isinstance((draft0 or {}).get("flow"), dict) else {}
        for label, key in (("选材", "pick"), ("设定", "setting"), ("大纲", "outline")):
            val = str((flow or {}).get(key) or "").strip()
            if val:
                user_bits.append(f"【{label}】{val}")
        if notes:
            user_bits.append(notes)
        if not user_bits:
            raise RuntimeError("先聊几句创意，再创建书。")
        is_short = (format or "serial").strip().lower() in {
            "short",
            "short_story",
            "short_drama",
            "短篇",
            "短剧",
        }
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
            "genre": (data.get("genre") or fallback["genre"]).strip() or fallback["genre"],
            "style": (data.get("style") or fallback["style"]).strip(),
            "user_guide": (data.get("user_guide") or fallback["user_guide"] or "").strip(),
            "words_per_chapter": words,
            "target_words": target if is_short else 0,
            "target_chapters": meta_chapter_goal if is_short else 0,
            "book_chapters": meta_chapter_goal if is_short else 0,
            "format": "short_story" if is_short else "serial",
            "idea": data.get("idea") if isinstance(data.get("idea"), dict) else {},
            "chat_id": chat_id,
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
        defaults = ["开端入题", "人物加压", "冲突升级", "反转", "高潮", "收束闭环"]
        while len(beat_list) < need:
            beat_list.append(defaults[len(beat_list) % len(defaults)] + f"·{len(beat_list)+1}")
        out = []
        for i in range(need):
            prev = cleaned[i] if i < len(cleaned) else {}
            out.append(
                {
                    "number": i + 1,
                    "title": str(prev.get("title") or beat_list[i] or f"节点{i+1}")[:20],
                    "focus": str(prev.get("focus") or beat_list[i] or ""),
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
                        "beats": [item.get("focus") or title],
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
        defaults = ["加压推进", "冲突升级", "信息反转", "高潮铺垫", "收束闭环"]
        for i in range(add_n):
            num = have + i + 1
            focus = beats[num - 1] if num - 1 < len(beats) else defaults[i % len(defaults)]
            title = f"{focus}"[:20]
            item = {"number": num, "title": title, "focus": focus, "approx_words": per}
            plan.append(item)
            chapters.append(
                {
                    "number": num,
                    "title": title,
                    "outline": {
                        "title": title,
                        "summary": focus,
                        "beats": [focus],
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
        # 批量草稿常被模型写成百来字摘要：逐章自动扩到 floor
        last = self._ensure_short_chapters_length(novel_id, saved_nums)
        return last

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
                note = length.get("expand_note") or (
                    f"本章过短（约{length.get('chars')}字），请用场景/对话/动作补写到至少"
                    f"{length.get('floor')}字（目标约{length.get('target')}字）；禁止只写摘要。"
                )
                data = self.ask_json(
                    revise_user(novel, chapter, note),
                    temperature=0.75,
                    max_tokens=max(3072, min(8192, int(length.get("target") or 1000) * 3 + 512)),
                    retries=2,
                    shorten_on_retry=False,
                )
                last = self.use("save_revision", novel_id=novel_id, number=num, data=data)
        return last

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
        data = self.ask_json(short_story_review_user(novel, chapters, plan), temperature=0.2)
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


class VideoDirectorAgent(Agent):
    """短篇视频：阶段 A 导演场次线索；实际推理在 video.crew / pipeline。"""

    name = "video_director"
    skill_file = "video_director.md"
    model_role = "write"
    allowed_tools = (
        "get_novel",
        "video_status",
        "video_open",
        "video_run_director",
        "video_confirm_outline",
        "video_confirm",
    )

    def purify(self, novel_id: str) -> dict:
        self.use("video_open", novel_id=novel_id)
        return self.use("video_run_director", novel_id=novel_id)


class VideoScreenwriterAgent(Agent):
    """阶段 A：分集大纲（标题/目标/钩子/内容纲要）。"""

    name = "video_screenwriter"
    skill_file = "video_screenwriter.md"
    model_role = "write"
    allowed_tools = ("get_novel", "video_status", "video_open", "video_run_director", "video_confirm_outline")


class VideoSliceAgent(Agent):
    """阶段 B：勾选集 densify 拆片。"""

    name = "video_slice"
    skill_file = "video_slice.md"
    model_role = "write"
    allowed_tools = ("get_novel", "video_status", "video_densify", "video_confirm")


class VideoCastAgent(Agent):
    """定妆锁脸：外貌 / face_id / 参考图 / IP-Adapter。"""

    name = "video_cast"
    skill_file = "video_cast.md"
    model_role = "write"
    allowed_tools = ("get_novel", "video_status", "video_confirm", "video_queue_step")


class VideoCrewAgent(Agent):
    """剧组拆镜 / 队列 / 重跑；生图 TTS 由本机 provider 执行。"""

    name = "video_crew"
    skill_file = "video_crew.md"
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


class VideoCameraAgent(Agent):
    """运镜：场景内每镜推拉摇移 → Ken Burns / I2V 参数（实际由 crew.plan_camera_moves 执行）。"""

    name = "video_camera"
    skill_file = "video_camera.md"
    model_role = "write"
    allowed_tools = ("get_novel", "video_status")


class VideoAestheticAgent(Agent):
    """审美：调色构图风格一致 → locks.style / 分镜 aesthetic（crew.plan_aesthetic）。"""

    name = "video_aesthetic"
    skill_file = "video_aesthetic.md"
    model_role = "review"  # 审片提示走 review_model（novel-qwen / 32B）
    allowed_tools = ("get_novel", "video_status")


class VideoCreativeAgent(Agent):
    """创意：卖点/钩子/片种包装（crew.plan_creative）。"""

    name = "video_creative"
    skill_file = "video_creative.md"
    model_role = "write"
    allowed_tools = ("get_novel", "video_status", "video_open")


class VideoReviewAgent(Agent):
    """逐步审查：图审/声审/片审/合集审；不过回上一步（pipeline 回修环）。"""

    name = "video_review"
    skill_file = "video_review.md"
    model_role = "review"
    allowed_tools = (
        "get_novel",
        "video_status",
        "video_queue_step",
        "video_retry_clip",
    )


class AgentRoster:
    def __init__(self, llm_factory, tools: ToolKit) -> None:
        self.ideation = IdeationAgent(llm_factory, tools)
        self.architect = ArchitectAgent(llm_factory, tools)
        self.planner = PlannerAgent(llm_factory, tools)
        self.writer = WriterAgent(llm_factory, tools)
        self.reviewer = ReviewerAgent(llm_factory, tools)
        self.short_story = ShortStoryAgent(llm_factory, tools)
        self.memory = MemoryAgent(llm_factory, tools)
        self.video_director = VideoDirectorAgent(llm_factory, tools)
        self.video_screenwriter = VideoScreenwriterAgent(llm_factory, tools)
        self.video_slice = VideoSliceAgent(llm_factory, tools)
        self.video_cast = VideoCastAgent(llm_factory, tools)
        self.video_creative = VideoCreativeAgent(llm_factory, tools)
        self.video_camera = VideoCameraAgent(llm_factory, tools)
        self.video_aesthetic = VideoAestheticAgent(llm_factory, tools)
        self.video_crew = VideoCrewAgent(llm_factory, tools)
        self.video_review = VideoReviewAgent(llm_factory, tools)

    def list_agents(self) -> list[dict]:
        return [
            agent.info()
            for agent in (
                self.ideation,
                self.architect,
                self.planner,
                self.writer,
                self.reviewer,
                self.short_story,
                self.memory,
                self.video_director,
                self.video_screenwriter,
                self.video_slice,
                self.video_cast,
                self.video_creative,
                self.video_camera,
                self.video_aesthetic,
                self.video_crew,
                self.video_review,
            )
        ]

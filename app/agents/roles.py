from __future__ import annotations

from app.agents.base import Agent
from app.llm import LLMError
from app.prompts import (
    CHAT_SYSTEM,
    arc_user,
    architecture_user,
    commit_user,
    draft_user,
    idea_user,
    outlines_user,
    review_user,
    revise_user,
    summarize_chat_user,
    volume_user,
)
from app.tools.kit import ToolKit


class IdeationAgent(Agent):
    name = "ideation"
    skill_file = "ideation.md"
    model_role = "write"
    allowed_tools = ("get_chat", "load_chat", "save_chat", "new_chat", "create_novel", "save_novel")

    def reply(self, chat_id: str, user_text: str) -> dict:
        text = (user_text or "").strip()
        if not text:
            raise RuntimeError("先说一句你的想法。")
        chat = self.use("load_chat", chat_id=chat_id)
        chat["messages"].append({"role": "user", "content": text})
        messages = [{"role": "system", "content": CHAT_SYSTEM + "\n\n" + self.skill}]
        for item in chat["messages"][-20:]:
            if item.get("role") in {"user", "assistant"}:
                messages.append({"role": item["role"], "content": item.get("content", "")})
        try:
            reply = self.ask_text(messages, temperature=0.7)
        except LLMError:
            reply = (
                "本地模型还没连上。你的话我先记在对话里了。"
                "可以继续补充人物、冲突和调性；准备好后点「根据对话创建书」。"
            )
        chat["messages"].append({"role": "assistant", "content": reply.strip()})
        return self.use("save_chat", chat=chat)

    def create_novel_from_chat(self, chat_id: str) -> dict:
        chat = self.use("load_chat", chat_id=chat_id)
        user_bits = [
            item.get("content", "").strip()
            for item in chat.get("messages") or []
            if item.get("role") == "user" and item.get("content", "").strip()
        ]
        if not user_bits:
            raise RuntimeError("先聊几句创意，再创建书。")
        fallback = {
            "title": "",
            "topic": "\n".join(user_bits[-5:]),
            "genre": "玄幻",
            "style": "网文，节奏明快，对话自然",
            "user_guide": "",
            "words_per_chapter": 1800,
            "idea": {},
            "missing": ["模型未整理，已用对话原文作为主题"],
            "ready": True,
        }
        try:
            data = self.ask_json(summarize_chat_user(chat["messages"]), temperature=0.3)
        except (LLMError, RuntimeError):
            data = fallback
        topic = (data.get("topic") or "").strip() or fallback["topic"]
        meta = {
            "title": (data.get("title") or "").strip(),
            "topic": topic,
            "genre": (data.get("genre") or "玄幻").strip() or "玄幻",
            "style": (data.get("style") or fallback["style"]).strip(),
            "user_guide": (data.get("user_guide") or "").strip(),
            "words_per_chapter": int(data.get("words_per_chapter") or 1800),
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

    def analyze_idea(self, novel_id: str) -> dict:
        novel = self.use("get_novel", novel_id=novel_id)
        data = self.ask_json(idea_user(novel), temperature=0.7)
        novel["idea"] = data
        return self.use("save_novel", novel=novel)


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
    allowed_tools = ("get_novel", "get_chapter", "get_chapter_bundle", "save_draft", "save_revision")

    def draft(self, novel_id: str, number: int) -> dict:
        bundle = self.use("get_chapter_bundle", novel_id=novel_id, number=number)
        novel = self.use("get_novel", novel_id=novel_id)
        chapter = bundle["chapter"]
        data = self.ask_json(draft_user(novel, chapter, bundle), temperature=0.9)
        return self.use("save_draft", novel_id=novel_id, number=number, data=data)

    def revise(self, novel_id: str, number: int, note: str = "") -> dict:
        packed = self.use("get_chapter", novel_id=novel_id, number=number)
        chapter = packed["chapter"]
        if not (chapter.get("text") or chapter.get("draft")):
            raise RuntimeError("这一章还没有正文。")
        data = self.ask_json(revise_user(packed["novel"], chapter, note), temperature=0.7)
        return self.use("save_revision", novel_id=novel_id, number=number, data=data)


class ReviewerAgent(Agent):
    name = "reviewer"
    skill_file = "review.md"
    model_role = "review"
    allowed_tools = ("get_chapter", "save_review")

    def review(self, novel_id: str, number: int) -> dict:
        packed = self.use("get_chapter", novel_id=novel_id, number=number)
        chapter = packed["chapter"]
        if not (chapter.get("text") or chapter.get("draft")):
            raise RuntimeError("这一章还没有正文。")
        data = self.ask_json(review_user(packed["novel"], chapter), temperature=0.2)
        return self.use("save_review", novel_id=novel_id, number=number, data=data)


class MemoryAgent(Agent):
    name = "memory"
    skill_file = "memory.md"
    model_role = "review"
    allowed_tools = ("get_chapter", "apply_commit", "unlock_chapter")

    def commit(self, novel_id: str, number: int) -> dict:
        packed = self.use("get_chapter", novel_id=novel_id, number=number)
        chapter = packed["chapter"]
        if not chapter.get("text"):
            raise RuntimeError("这一章还没有正文。")
        data = self.ask_json(commit_user(packed["novel"], chapter), temperature=0.2)
        return self.use("apply_commit", novel_id=novel_id, number=number, data=data)

    def unlock(self, novel_id: str, number: int) -> dict:
        return self.use("unlock_chapter", novel_id=novel_id, number=number)


class AgentRoster:
    def __init__(self, llm_factory, tools: ToolKit) -> None:
        self.ideation = IdeationAgent(llm_factory, tools)
        self.architect = ArchitectAgent(llm_factory, tools)
        self.planner = PlannerAgent(llm_factory, tools)
        self.writer = WriterAgent(llm_factory, tools)
        self.reviewer = ReviewerAgent(llm_factory, tools)
        self.memory = MemoryAgent(llm_factory, tools)

    def list_agents(self) -> list[dict]:
        return [
            agent.info()
            for agent in (
                self.ideation,
                self.architect,
                self.planner,
                self.writer,
                self.reviewer,
                self.memory,
            )
        ]

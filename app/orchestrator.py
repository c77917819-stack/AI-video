"""Chief editor: routes panel actions to role agents + tools."""

from __future__ import annotations

from pathlib import Path

from app.agents.roles import AgentRoster
from app.llm import LocalLLM
from app.store import Store
from app.tools.kit import ToolKit

SKILLS_DIR = Path(__file__).resolve().parent / "skills"


class Orchestrator:
    name = "orchestrator"

    def __init__(self, store: Store) -> None:
        self.store = store
        self.tools = ToolKit(store)
        self.agents = AgentRoster(self.llm, self.tools)

    def llm(self, role: str = "write") -> LocalLLM:
        cfg = self.store.load_settings()
        write_model = cfg.get("model") or ""
        review_model = (cfg.get("review_model") or "").strip() or write_model
        model = review_model if role == "review" else write_model
        return LocalLLM(
            base_url=cfg["base_url"],
            api_key=cfg["api_key"],
            model=model,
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
            "note": "面板按钮经主编调度到专职 Agent；Agent 只通过工具读写书稿。",
        }

    # --- chat / ideation ---
    def chat_reply(self, chat_id: str, user_text: str) -> dict:
        return self.agents.ideation.reply(chat_id, user_text)

    def create_novel_from_chat(self, chat_id: str) -> dict:
        return self.agents.ideation.create_novel_from_chat(chat_id)

    def analyze_idea(self, novel_id: str) -> dict:
        return self.agents.ideation.analyze_idea(novel_id)

    # --- planning stack ---
    def generate_architecture(self, novel_id: str) -> dict:
        return self.agents.architect.generate(novel_id)

    def generate_volume(self, novel_id: str) -> dict:
        return self.agents.planner.volume(novel_id, self.agents.architect)

    def generate_arc(self, novel_id: str) -> dict:
        return self.agents.planner.arc(novel_id)

    def generate_outlines(self, novel_id: str, count: int = 3) -> dict:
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

    def iterate_chapter(self, novel_id: str, number: int, note: str = "", rounds: int = 2) -> dict:
        packed = self.tools.call("get_chapter", novel_id=novel_id, number=number)
        chapter = packed["chapter"]
        if not (chapter.get("text") or chapter.get("draft")):
            self.draft_chapter(novel_id, number)
        rounds = max(1, min(int(rounds), 3))
        for i in range(rounds):
            self.review_chapter(novel_id, number)
            packed = self.tools.call("get_chapter", novel_id=novel_id, number=number)
            passed = bool((packed["chapter"].get("review") or {}).get("pass"))
            if passed and not (note.strip() and i == 0):
                break
            self.revise_chapter(novel_id, number, note if i == 0 else "")
        return self.tools.call("get_novel", novel_id=novel_id)

    def _set_run(self, novel_id: str, **fields) -> dict:
        from datetime import datetime, timezone

        novel = self.tools.call("get_novel", novel_id=novel_id)
        run = dict(novel.get("run") or {})
        run.update(fields)
        run["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        novel["run"] = run
        return self.tools.call("save_novel", novel=novel)

    def auto_next_chapter(
        self,
        novel_id: str,
        *,
        note: str = "",
        auto_commit: bool = False,
        outline_count: int = 1,
    ) -> dict:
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
            pending = [
                ch
                for ch in novel["chapters"]
                if ch.get("status") != "committed" and ch.get("outline")
            ]
            if pending:
                target = pending[0]
                next_number = target["number"]
            else:
                self._set_run(novel_id, step="outline", current_chapter=None)
                self.generate_outlines(novel_id, max(1, outline_count))
                novel = self.tools.call("get_novel", novel_id=novel_id)
                pending = [
                    ch
                    for ch in novel["chapters"]
                    if ch.get("status") != "committed" and ch.get("outline")
                ]
                if not pending:
                    raise RuntimeError("细纲生成失败。")
                target = pending[0]
                next_number = target["number"]

            self._set_run(novel_id, current_chapter=next_number, step="draft")
            if not (target.get("text") or target.get("draft")):
                self.draft_chapter(novel_id, next_number)

            self._set_run(novel_id, step="iterate")
            self.iterate_chapter(novel_id, next_number, note=note, rounds=2)

            if auto_commit:
                self._set_run(novel_id, step="commit")
                self.commit_chapter(novel_id, next_number)

            novel = self._set_run(
                novel_id,
                status="idle",
                step="done",
                current_chapter=next_number,
                last_finished=next_number,
            )
            return novel
        except Exception as exc:
            self._set_run(novel_id, status="error", error=str(exc))
            raise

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
            goal = int(run.get("goal_chapters") or count or 1)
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
        self._set_run(
            novel_id,
            status="running",
            goal_chapters=goal_chapters,
            done=base_done,
            note=note,
            auto_commit=auto_commit,
            error="",
            finished_chapters=list(finished),
            step="resume" if resume else "batch_start",
        )
        try:
            for i in range(count):
                self._set_run(
                    novel_id,
                    status="running",
                    done=base_done + i,
                    goal_chapters=goal_chapters,
                    step=f"chapter_{base_done + i + 1}",
                    finished_chapters=finished,
                )
                novel = self.auto_next_chapter(
                    novel_id,
                    note=note,
                    auto_commit=auto_commit,
                    outline_count=outline_count,
                )
                last = (novel.get("run") or {}).get("last_finished")
                if last is not None:
                    finished.append(last)
                self._set_run(
                    novel_id,
                    status="running",
                    done=base_done + i + 1,
                    goal_chapters=goal_chapters,
                    finished_chapters=list(finished),
                    step=f"checkpoint_{base_done + i + 1}",
                )
            return self._set_run(
                novel_id,
                status="idle",
                step="batch_done",
                done=base_done + count,
                goal_chapters=goal_chapters,
                finished_chapters=finished,
                error="",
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

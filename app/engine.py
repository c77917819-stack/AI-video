"""Compatibility facade: panel and tests talk to NovelEngine, which is the orchestrator."""

from __future__ import annotations

from app.orchestrator import Orchestrator
from app.store import Store


class NovelEngine:
    """Backward-compatible entry. All generation goes through agents + tools."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.orch = Orchestrator(store)

    def llm(self):
        return self.orch.llm()

    def system_catalog(self) -> dict:
        return self.orch.system_catalog()

    def chat_reply(
        self,
        chat_id: str,
        user_text: str,
        agent: str = "",
        novel_id: str = "",
        selection: dict | None = None,
    ) -> dict:
        return self.orch.chat_reply(chat_id, user_text, agent=agent, novel_id=novel_id, selection=selection)

    def chat_reply_stream(
        self,
        chat_id: str,
        user_text: str,
        agent: str = "",
        novel_id: str = "",
        selection: dict | None = None,
    ):
        return self.orch.chat_reply_stream(
            chat_id, user_text, agent=agent, novel_id=novel_id, selection=selection
        )

    def chat_agents(self) -> list[dict]:
        return self.orch.chat_agents()

    def create_novel_from_chat(self, chat_id: str, **kwargs) -> dict:
        return self.orch.create_novel_from_chat(chat_id, **kwargs)

    def analyze_idea(self, novel_id: str, note: str = "") -> dict:
        return self.orch.analyze_idea(novel_id, note=note or "")

    def set_title(self, novel_id: str, title: str) -> dict:
        return self.orch.set_title(novel_id, title)

    def rename_title_ai(self, novel_id: str, **kwargs) -> dict:
        return self.orch.rename_title_ai(novel_id, **kwargs)

    def generate_architecture(self, novel_id: str) -> dict:
        return self.orch.generate_architecture(novel_id)

    def plan_short_story(self, novel_id: str) -> dict:
        return self.orch.plan_short_story(novel_id)

    def sync_short_story_scale(self, novel_id: str, **kwargs) -> dict:
        return self.orch.sync_short_story_scale(novel_id, **kwargs)

    def generate_volume(self, novel_id: str) -> dict:
        return self.orch.generate_volume(novel_id)

    def generate_arc(self, novel_id: str) -> dict:
        return self.orch.generate_arc(novel_id)

    def generate_outlines(self, novel_id: str, count: int = 3) -> dict:
        return self.orch.generate_outlines(novel_id, count)

    def draft_chapter(self, novel_id: str, number: int) -> dict:
        return self.orch.draft_chapter(novel_id, number)

    def review_chapter(self, novel_id: str, number: int) -> dict:
        return self.orch.review_chapter(novel_id, number)

    def revise_chapter(self, novel_id: str, number: int, note: str = "") -> dict:
        return self.orch.revise_chapter(novel_id, number, note)

    def commit_chapter(self, novel_id: str, number: int) -> dict:
        return self.orch.commit_chapter(novel_id, number)

    def unlock_chapter(self, novel_id: str, number: int) -> dict:
        return self.orch.unlock_chapter(novel_id, number)

    def iterate_chapter(self, novel_id: str, number: int, note: str = "", rounds: int = 2) -> dict:
        return self.orch.iterate_chapter(novel_id, number, note, rounds)

    def auto_next_chapter(self, novel_id: str, **kwargs) -> dict:
        return self.orch.auto_next_chapter(novel_id, **kwargs)

    def auto_run(self, novel_id: str, **kwargs) -> dict:
        return self.orch.auto_run(novel_id, **kwargs)

    def write_book(self, novel_id: str, **kwargs) -> dict:
        return self.orch.write_book(novel_id, **kwargs)

    def rewrite_range(self, novel_id: str, **kwargs) -> dict:
        return self.orch.rewrite_range(novel_id, **kwargs)

    def rewrite_all(self, novel_id: str, **kwargs) -> dict:
        return self.orch.rewrite_all(novel_id, **kwargs)

    def review_range(self, novel_id: str, **kwargs) -> dict:
        return self.orch.review_range(novel_id, **kwargs)

    def write_short_story(self, novel_id: str, **kwargs) -> dict:
        return self.orch.write_short_story(novel_id, **kwargs)

    def fill_short_gaps(self, novel_id: str) -> dict:
        return self.orch.fill_short_gaps(novel_id)

    def export_fanqie(self, novel_id: str) -> dict:
        from app.fanqie import export_fanqie_package

        return export_fanqie_package(self.store, novel_id)

    def fanqie_checklist(self, novel_id: str) -> dict:
        from app.fanqie import build_checklist

        novel = self.store.load_novel(novel_id)
        return build_checklist(novel)

    def chapter_bundle(self, novel_id: str, number: int) -> dict:
        return self.orch.tools.call("get_chapter_bundle", novel_id=novel_id, number=number)

    # test helpers — same merge rules as Memory tools
    def _merge_characters(self, novel: dict, updates: list[dict], number: int) -> None:
        self.orch.tools._merge_characters(novel, updates, number)

    def _merge_facts(self, novel: dict, updates: list[dict], number: int) -> None:
        self.orch.tools._merge_facts(novel, updates, number)

    def _merge_hooks(self, novel: dict, updates: list[dict], number: int) -> None:
        self.orch.tools._merge_hooks(novel, updates, number)

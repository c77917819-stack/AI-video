"""File-backed multi-novel projects."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


DEFAULT_SETTINGS = {
    "base_url": "http://127.0.0.1:11434/v1",
    "api_key": "ollama",
    "model": "",  # 写作模型
    "review_model": "",  # 审校/定稿模型；空则用写作模型
    "temperature": 0.8,
    "max_tokens": 4096,
}


def empty_memory() -> dict:
    return {
        "short_term": "",
        "long_term": [],
        "characters": [],
        "world_facts": [],
        "foreshadowing": [],
        # legacy aliases kept in sync for older prompts/tests
        "character_state": [],
    }


def normalize_novel(novel: dict) -> dict:
    """Upgrade older novel.json shapes in memory."""
    novel.setdefault("compass", {"ending": "", "active_threads": [], "scale": ""})
    novel.setdefault("architecture", {})
    novel.setdefault("volumes", [])
    novel.setdefault("arcs", [])
    novel.setdefault("chapters", [])
    novel.setdefault("idea", {})
    novel.setdefault(
        "run",
        {
            "status": "idle",
            "step": "",
            "current_chapter": None,
            "error": "",
        },
    )
    memory = novel.setdefault("memory", empty_memory())
    memory.setdefault("short_term", "")
    memory.setdefault("long_term", [])
    memory.setdefault("world_facts", [])
    memory.setdefault("foreshadowing", [])
    memory.setdefault("characters", [])
    memory.setdefault("character_state", [])

    if memory["characters"]:
        memory["character_state"] = [
            {
                "name": c.get("name", ""),
                "state": c.get("state", ""),
                "weight": c.get("weight", 1),
            }
            for c in memory["characters"]
        ]
    elif memory["character_state"]:
        # migrate flat state list into character cards
        arch_chars = {
            c.get("name"): c for c in (novel.get("architecture") or {}).get("characters") or []
        }
        cards = []
        for item in memory["character_state"]:
            name = item.get("name", "")
            base = arch_chars.get(name) or {}
            cards.append(
                {
                    "name": name,
                    "role": base.get("role", ""),
                    "identity": base.get("identity") or base.get("role") or "",
                    "desire": base.get("desire", ""),
                    "flaw": base.get("flaw", ""),
                    "arc": base.get("arc", ""),
                    "state": item.get("state", ""),
                    "weight": item.get("weight", 1),
                    "chapters": item.get("chapters") or [],
                }
            )
        memory["characters"] = cards
    return novel


class Store:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.novels = root / "novels"
        self.novels.mkdir(parents=True, exist_ok=True)
        self.chats = root / "chats"
        self.chats.mkdir(parents=True, exist_ok=True)
        self.settings_path = root / "settings.json"
        self.active_chat_path = root / "active_chat.json"

    def load_settings(self) -> dict:
        if not self.settings_path.exists():
            return dict(DEFAULT_SETTINGS)
        data = json.loads(self.settings_path.read_text(encoding="utf-8"))
        merged = dict(DEFAULT_SETTINGS)
        merged.update(data)
        return merged

    def save_settings(self, data: dict) -> dict:
        current = self.load_settings()
        for key in DEFAULT_SETTINGS:
            if key in data and data[key] is not None:
                current[key] = data[key]
        self.settings_path.write_text(
            json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return current

    def list_novels(self) -> list[dict]:
        items = []
        for path in self.novels.glob("*/novel.json"):
            novel = normalize_novel(json.loads(path.read_text(encoding="utf-8")))
            chapters = novel.get("chapters", [])
            committed = sum(1 for ch in chapters if ch.get("status") == "committed")
            chars = novel["memory"].get("characters") or []
            items.append(
                {
                    "id": novel["id"],
                    "title": novel["meta"].get("title") or "未命名",
                    "genre": novel["meta"].get("genre", ""),
                    "topic": novel["meta"].get("topic", ""),
                    "updated_at": novel.get("updated_at", ""),
                    "chapters": len(chapters),
                    "committed": committed,
                    "characters": len(chars),
                    "has_architecture": bool(novel.get("architecture")),
                }
            )
        items.sort(key=lambda x: x["updated_at"], reverse=True)
        return items

    def create_novel(self, meta: dict) -> dict:
        novel_id = uuid.uuid4().hex[:12]
        novel = {
            "id": novel_id,
            "created_at": _now(),
            "updated_at": _now(),
            "meta": {
                "title": meta.get("title", "").strip(),
                "topic": meta.get("topic", "").strip(),
                "genre": meta.get("genre", "玄幻").strip() or "玄幻",
                "style": meta.get("style", "网文，节奏明快，对话自然").strip(),
                "words_per_chapter": int(meta.get("words_per_chapter") or 1800),
                "user_guide": meta.get("user_guide", "").strip(),
            },
            "idea": meta.get("idea") if isinstance(meta.get("idea"), dict) else {},
            "chat_id": meta.get("chat_id") or "",
            "compass": {"ending": "", "active_threads": [], "scale": ""},
            "architecture": {},
            "volumes": [],
            "arcs": [],
            "chapters": [],
            "memory": empty_memory(),
        }
        self.save_novel(novel)
        return novel

    def get_or_create_active_chat(self) -> dict:
        if self.active_chat_path.exists():
            chat_id = json.loads(self.active_chat_path.read_text(encoding="utf-8")).get("id")
            path = self.chats / f"{chat_id}.json"
            if chat_id and path.exists():
                return json.loads(path.read_text(encoding="utf-8"))
        return self.new_chat()

    def new_chat(self) -> dict:
        chat_id = uuid.uuid4().hex[:12]
        chat = {
            "id": chat_id,
            "created_at": _now(),
            "updated_at": _now(),
            "messages": [
                {
                    "role": "assistant",
                    "content": "先聊你的小说想法。题材、人物、冲突、想要的调性都可以说。聊得差不多了，再点「根据对话创建书」。",
                }
            ],
            "draft": {},
        }
        self.save_chat(chat)
        self.active_chat_path.write_text(
            json.dumps({"id": chat_id}, ensure_ascii=False), encoding="utf-8"
        )
        return chat

    def load_chat(self, chat_id: str) -> dict:
        path = self.chats / f"{chat_id}.json"
        if not path.exists():
            raise FileNotFoundError(chat_id)
        return json.loads(path.read_text(encoding="utf-8"))

    def save_chat(self, chat: dict) -> dict:
        chat["updated_at"] = _now()
        (self.chats / f"{chat['id']}.json").write_text(
            json.dumps(chat, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return chat

    def novel_dir(self, novel_id: str) -> Path:
        path = self.novels / novel_id
        if not (path / "novel.json").exists():
            raise FileNotFoundError(novel_id)
        return path

    def load_novel(self, novel_id: str) -> dict:
        path = self.novel_dir(novel_id) / "novel.json"
        return normalize_novel(json.loads(path.read_text(encoding="utf-8")))

    def save_novel(self, novel: dict) -> dict:
        novel = normalize_novel(novel)
        novel["updated_at"] = _now()
        # keep legacy field synced
        novel["memory"]["character_state"] = [
            {
                "name": c.get("name", ""),
                "state": c.get("state", ""),
                "weight": c.get("weight", 1),
            }
            for c in novel["memory"].get("characters") or []
        ]
        folder = self.novels / novel["id"]
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "novel.json").write_text(
            json.dumps(novel, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        self._export_markdown(novel)
        return novel

    def _export_markdown(self, novel: dict) -> None:
        folder = self.novels / novel["id"] / "manuscript"
        folder.mkdir(parents=True, exist_ok=True)
        meta = novel["meta"]
        lines = [
            f"# {meta.get('title') or '未命名'}",
            "",
            f"> {meta.get('genre', '')} · {meta.get('topic', '')}",
            "",
        ]
        arch = novel.get("architecture") or {}
        if arch.get("core_seed"):
            lines += ["## 核心种子", "", arch["core_seed"], ""]
        chars = novel["memory"].get("characters") or []
        if chars:
            lines += ["## 人物", ""]
            for c in chars:
                lines.append(
                    f"- **{c.get('name')}**（{c.get('role', '')}）{c.get('identity', '')}｜现状：{c.get('state', '')}"
                )
            lines.append("")
        facts = novel["memory"].get("world_facts") or []
        if facts:
            lines += ["## 背景事实", ""]
            for f in facts:
                lines.append(f"- [{f.get('id', '')}] 第{f.get('chapter', '?')}章 {f.get('content', '')}")
            lines.append("")
        for ch in novel.get("chapters", []):
            body = ch.get("text") or ch.get("draft") or ""
            if not body:
                continue
            lines += [f"## 第{ch['number']}章 {ch.get('title', '')}", "", body, ""]
            (folder / f"{ch['number']:03d}.md").write_text(
                f"# 第{ch['number']}章 {ch.get('title', '')}\n\n{body}\n",
                encoding="utf-8",
            )
        (self.novels / novel["id"] / "book.md").write_text(
            "\n".join(lines), encoding="utf-8"
        )

"""File-backed multi-novel projects."""

from __future__ import annotations

import base64
import json
import re
import shutil
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from app.fanqie_rules import as_int

_CHAT_IMAGE_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
_CHAT_IMAGE_MAX_BYTES = 6 * 1024 * 1024
_CHAT_IMAGE_MAX_COUNT = 8


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _chapter_stub(chapter: dict) -> dict:
    body = str(chapter.get("text") or chapter.get("draft") or "")
    return {
        "number": chapter.get("number"),
        "title": chapter.get("title") or "",
        "status": chapter.get("status") or "planned",
        "summary": chapter.get("summary") or "",
        "plan_next": chapter.get("plan_next") or "",
        "arc_index": chapter.get("arc_index"),
        "chars": len(body.strip()),
        "split": True,
    }


DEFAULT_SETTINGS = {
    "base_url": "http://127.0.0.1:11434/v1",
    "api_key": "ollama",
    "model": "",  # 写作模型
    "review_model": "",  # 审校/定稿模型；空则用写作模型
    "temperature": 0.8,
    "max_tokens": 8192,
    # 写作任务参数（面板右侧/顶栏可编辑并保存）
    "outline_count": 1,
    "auto_count": 3,
    "book_chapters": 20,
    "words_per_chapter": 1800,  # 默认章长约 1500–2000，可配置
    "auto_commit": False,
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
    meta = novel.setdefault("meta", {})
    meta.setdefault("format", "serial")
    meta.setdefault("target_words", 0)
    meta.setdefault("target_chapters", 0)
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
        self.consult_agents_path = root / "consult_agents.json"

    # --- consult / 对话开书 agents (default 小说 Agent; 短剧 Agent builtin) ---
    NOVEL_AGENT_ID = "novel"
    NOVEL_AGENT_NAME = "小说 Agent"
    SHORT_DRAMA_AGENT_ID = "short_drama"
    SHORT_DRAMA_AGENT_NAME = "短剧 Agent"

    # 新建 Agent 类型模板（编剧 / 选题 / 对标 / 自定义）
    CONSULT_AGENT_TEMPLATES: dict[str, dict] = {
        "writer": {
            "id": "writer",
            "label": "编剧",
            "kind": "writer",
            "default_name": "编剧 Agent",
            "blurb": "人物动机、冲突推进、对白与场次建议",
        },
        "topic": {
            "id": "topic",
            "label": "选题",
            "kind": "topic",
            "default_name": "选题 Agent",
            "blurb": "题材切口、卖点、差异化与可拍性",
        },
        "benchmark": {
            "id": "benchmark",
            "label": "对标",
            "kind": "benchmark",
            "default_name": "对标 Agent",
            "blurb": "对标作品拆解、钩子节奏、可借鉴点",
        },
        "custom": {
            "id": "custom",
            "label": "自定义",
            "kind": "custom",
            "default_name": "新 Agent",
            "blurb": "自定名称与侧重点",
        },
    }

    def list_consult_agent_templates(self) -> list[dict]:
        return [dict(v) for v in self.CONSULT_AGENT_TEMPLATES.values()]

    def _builtin_agent_stub(self, *, agent_id: str, name: str, kind: str, chat_id: str = "") -> dict:
        return {
            "id": agent_id,
            "name": name,
            "kind": kind,
            "builtin": True,
            "chat_id": chat_id or "",
            "created_at": _now(),
        }

    def _default_consult_agents(self, *, chat_id: str = "", short_chat_id: str = "") -> dict:
        return {
            "active_id": self.NOVEL_AGENT_ID,
            "agents": [
                self._builtin_agent_stub(
                    agent_id=self.NOVEL_AGENT_ID,
                    name=self.NOVEL_AGENT_NAME,
                    kind="novel",
                    chat_id=chat_id or "",
                ),
                self._builtin_agent_stub(
                    agent_id=self.SHORT_DRAMA_AGENT_ID,
                    name=self.SHORT_DRAMA_AGENT_NAME,
                    kind="short_drama",
                    chat_id=short_chat_id or "",
                ),
            ],
        }

    def _read_consult_agents_raw(self) -> dict | None:
        if not self.consult_agents_path.exists():
            return None
        try:
            data = json.loads(self.consult_agents_path.read_text(encoding="utf-8"))
        except Exception:
            return None
        return data if isinstance(data, dict) else None

    def _write_consult_agents(self, data: dict) -> dict:
        self.consult_agents_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return data

    def _agent_kind_of(self, agent: dict | None) -> str:
        if not isinstance(agent, dict):
            return "custom"
        kind = str(agent.get("kind") or "").strip()
        if kind in {"novel", "short_drama", "writer", "topic", "benchmark", "custom"}:
            return kind
        aid = str(agent.get("id") or "")
        if aid == self.NOVEL_AGENT_ID:
            return "novel"
        if aid == self.SHORT_DRAMA_AGENT_ID:
            return "short_drama"
        return "custom"

    def ensure_consult_agents(self) -> dict:
        """Ensure 小说/短剧 builtins exist with independent chats. Default stays 小说."""
        data = self._read_consult_agents_raw()
        if not data:
            # Migrate: keep current active chat under 小说 Agent
            chat = None
            if self.active_chat_path.exists():
                try:
                    cid = json.loads(self.active_chat_path.read_text(encoding="utf-8")).get("id")
                    if cid and (self.chats / f"{cid}.json").exists():
                        chat = self.load_chat(cid)
                except Exception:
                    chat = None
            if not chat:
                chat = self._create_chat_file(
                    agent_name=self.NOVEL_AGENT_NAME,
                    agent_id=self.NOVEL_AGENT_ID,
                    agent_kind="novel",
                    set_active=True,
                )
            short_chat = self._create_chat_file(
                agent_name=self.SHORT_DRAMA_AGENT_NAME,
                agent_id=self.SHORT_DRAMA_AGENT_ID,
                agent_kind="short_drama",
                set_active=False,
            )
            data = self._default_consult_agents(
                chat_id=chat["id"], short_chat_id=short_chat["id"]
            )
            return self._write_consult_agents(data)

        agents = list(data.get("agents") or [])
        by_id = {str(a.get("id")): a for a in agents if isinstance(a, dict) and a.get("id")}

        def _ensure_builtin(agent_id: str, name: str, kind: str, *, insert_at: int) -> None:
            nonlocal agents, by_id
            row = by_id.get(agent_id)
            if not row:
                chat = self._create_chat_file(
                    agent_name=name, agent_id=agent_id, agent_kind=kind, set_active=False
                )
                row = self._builtin_agent_stub(
                    agent_id=agent_id, name=name, kind=kind, chat_id=chat["id"]
                )
                agents.insert(min(insert_at, len(agents)), row)
                by_id[agent_id] = row
            else:
                row["name"] = name
                row["builtin"] = True
                row["kind"] = kind
                if not row.get("chat_id") or not (self.chats / f"{row.get('chat_id')}.json").exists():
                    chat = self._create_chat_file(
                        agent_name=name, agent_id=agent_id, agent_kind=kind, set_active=False
                    )
                    row["chat_id"] = chat["id"]

        _ensure_builtin(self.NOVEL_AGENT_ID, self.NOVEL_AGENT_NAME, "novel", insert_at=0)
        _ensure_builtin(
            self.SHORT_DRAMA_AGENT_ID, self.SHORT_DRAMA_AGENT_NAME, "short_drama", insert_at=1
        )

        # Drop broken refs; ensure every agent has a chat; normalize kind
        fixed: list[dict] = []
        seen: set[str] = set()
        for a in agents:
            if not isinstance(a, dict) or not a.get("id"):
                continue
            aid = str(a.get("id"))
            if aid in seen:
                continue
            seen.add(aid)
            a["kind"] = self._agent_kind_of(a)
            cid = str(a.get("chat_id") or "")
            if not cid or not (self.chats / f"{cid}.json").exists():
                chat = self._create_chat_file(
                    agent_name=str(a.get("name") or "Agent"),
                    agent_id=aid,
                    agent_kind=str(a.get("kind") or "custom"),
                    set_active=False,
                )
                a["chat_id"] = chat["id"]
            fixed.append(a)

        # Keep builtins first: 小说 → 短剧 → others
        def _sort_key(row: dict) -> tuple[int, str]:
            aid = str(row.get("id") or "")
            if aid == self.NOVEL_AGENT_ID:
                return (0, aid)
            if aid == self.SHORT_DRAMA_AGENT_ID:
                return (1, aid)
            return (2, str(row.get("created_at") or aid))

        fixed.sort(key=_sort_key)

        # 对话开书输入区只认小说/短剧；其它岗位 Agent 不进 desk 活跃态
        desk_ids = {self.NOVEL_AGENT_ID, self.SHORT_DRAMA_AGENT_ID}
        active_id = str(data.get("active_id") or self.NOVEL_AGENT_ID)
        if active_id not in desk_ids:
            active_id = self.NOVEL_AGENT_ID
        if active_id not in {str(a.get("id")) for a in fixed}:
            active_id = self.NOVEL_AGENT_ID

        out = {"active_id": active_id, "agents": fixed}
        written = self._write_consult_agents(out)
        # keep active chat file aligned when clamped to 小说
        novel = next((a for a in fixed if str(a.get("id")) == self.NOVEL_AGENT_ID), None)
        if active_id == self.NOVEL_AGENT_ID and novel and novel.get("chat_id"):
            cid = str(novel.get("chat_id"))
            cur = ""
            if self.active_chat_path.exists():
                try:
                    cur = str(json.loads(self.active_chat_path.read_text(encoding="utf-8")).get("id") or "")
                except Exception:
                    cur = ""
            # only force when previous active was a non-desk agent chat
            if not cur:
                self.active_chat_path.write_text(
                    json.dumps({"id": cid}, ensure_ascii=False), encoding="utf-8"
                )
        return written

    def list_consult_agents(self) -> dict:
        """Desk picker agents: only 小说 + 短剧 builtins (default 小说)."""
        data = self.ensure_consult_agents()
        desk_ids = {self.NOVEL_AGENT_ID, self.SHORT_DRAMA_AGENT_ID}
        agents = []
        for a in data.get("agents") or []:
            aid = str(a.get("id") or "")
            if aid not in desk_ids:
                continue
            agents.append(
                {
                    "id": a.get("id"),
                    "name": a.get("name") or "Agent",
                    "kind": self._agent_kind_of(a),
                    "template": str(a.get("template") or self._agent_kind_of(a)),
                    "builtin": True,
                    "chat_id": a.get("chat_id") or "",
                    "created_at": a.get("created_at") or "",
                }
            )
        # stable order
        agents.sort(
            key=lambda x: 0 if x["id"] == self.NOVEL_AGENT_ID else 1 if x["id"] == self.SHORT_DRAMA_AGENT_ID else 2
        )
        active_id = str(data.get("active_id") or self.NOVEL_AGENT_ID)
        if active_id not in desk_ids:
            active_id = self.NOVEL_AGENT_ID
        active = next((x for x in agents if x["id"] == active_id), agents[0] if agents else None)
        return {
            "active_id": active_id,
            "active": active,
            "agents": agents,
            "templates": self.list_consult_agent_templates(),
        }

    def create_consult_agent(self, name: str, *, template: str = "custom") -> dict:
        tpl_id = (template or "custom").strip().lower() or "custom"
        tpl = self.CONSULT_AGENT_TEMPLATES.get(tpl_id) or self.CONSULT_AGENT_TEMPLATES["custom"]
        name = (name or "").strip() or str(tpl.get("default_name") or "新 Agent")
        if len(name) > 40:
            name = name[:40]
        kind = str(tpl.get("kind") or "custom")
        data = self.ensure_consult_agents()
        agent_id = uuid.uuid4().hex[:10]
        chat = self._create_chat_file(
            agent_name=name, agent_id=agent_id, agent_kind=kind, set_active=True
        )
        agent = {
            "id": agent_id,
            "name": name,
            "kind": kind,
            "template": tpl_id,
            "builtin": False,
            "chat_id": chat["id"],
            "created_at": _now(),
        }
        data["agents"].append(agent)
        data["active_id"] = agent_id
        self._write_consult_agents(data)
        return self.list_consult_agents()

    def select_consult_agent(self, agent_id: str) -> dict:
        data = self.ensure_consult_agents()
        agent_id = str(agent_id or "").strip() or self.NOVEL_AGENT_ID
        # 输入区只允许切换小说/短剧
        if agent_id not in {self.NOVEL_AGENT_ID, self.SHORT_DRAMA_AGENT_ID}:
            raise FileNotFoundError(agent_id)
        agent = next((a for a in data["agents"] if str(a.get("id")) == agent_id), None)
        if not agent:
            raise FileNotFoundError(agent_id)
        cid = str(agent.get("chat_id") or "")
        if not cid or not (self.chats / f"{cid}.json").exists():
            chat = self._create_chat_file(
                agent_name=str(agent.get("name") or "Agent"),
                agent_id=str(agent.get("id") or ""),
                agent_kind=self._agent_kind_of(agent),
                set_active=False,
            )
            agent["chat_id"] = chat["id"]
            cid = chat["id"]
        data["active_id"] = agent_id
        self._write_consult_agents(data)
        self.active_chat_path.write_text(
            json.dumps({"id": cid}, ensure_ascii=False), encoding="utf-8"
        )
        return self.list_consult_agents()

    def active_consult_agent(self) -> dict:
        pack = self.list_consult_agents()
        return pack.get("active") or {
            "id": self.NOVEL_AGENT_ID,
            "name": self.NOVEL_AGENT_NAME,
            "kind": "novel",
            "builtin": True,
        }

    def _empty_consult_flow(self) -> dict:
        return {
            "step": "pick",  # pick | setting | outline | done
            "pick": "",
            "setting": "",
            "outline": "",
            "confirmed": {"pick": False, "setting": False, "outline": False},
        }

    def normalize_chat_draft(self, chat: dict) -> dict:
        draft = chat.setdefault("draft", {})
        if not isinstance(draft, dict):
            draft = {}
            chat["draft"] = draft
        picks = draft.get("picks")
        if not isinstance(picks, list):
            picks = []
            draft["picks"] = picks
        flow = draft.get("flow")
        if not isinstance(flow, dict):
            flow = self._empty_consult_flow()
            draft["flow"] = flow
        else:
            flow.setdefault("step", "pick")
            flow.setdefault("pick", "")
            flow.setdefault("setting", "")
            flow.setdefault("outline", "")
            conf = flow.get("confirmed")
            if not isinstance(conf, dict):
                conf = {"pick": False, "setting": False, "outline": False}
                flow["confirmed"] = conf
            else:
                conf.setdefault("pick", False)
                conf.setdefault("setting", False)
                conf.setdefault("outline", False)
        return chat

    def pick_research_into_draft(
        self,
        *,
        title: str = "",
        snippet: str = "",
        url: str = "",
        source: str = "",
    ) -> dict:
        """Click a search card → append into chat.draft.picks / 选材设定."""
        chat = self.normalize_chat_draft(self.get_or_create_active_chat())
        title = (title or "").strip()[:160]
        snippet = (snippet or "").strip()[:400]
        url = (url or "").strip()[:400]
        source = (source or "").strip()[:40]
        if not title and not snippet:
            raise ValueError("卡片没有可写入设定的内容")
        pick = {
            "id": uuid.uuid4().hex[:10],
            "title": title,
            "snippet": snippet,
            "url": url,
            "source": source,
            "picked_at": _now(),
        }
        picks = chat["draft"]["picks"]
        # de-dupe by title+url
        key = (title, url)
        picks[:] = [p for p in picks if (p.get("title"), p.get("url")) != key]
        picks.insert(0, pick)
        chat["draft"]["picks"] = picks[:12]
        flow = chat["draft"]["flow"]
        line = title + (f"：{snippet}" if snippet else "")
        if not flow.get("confirmed", {}).get("pick"):
            flow["pick"] = line[:500]
            flow["step"] = "pick"
        # also stash into setting notes for create-novel summarize
        notes = str(chat["draft"].get("setting_notes") or "")
        stamp = f"【选材】{title}" + (f" — {snippet[:120]}" if snippet else "")
        if stamp not in notes:
            chat["draft"]["setting_notes"] = (notes + ("\n" if notes else "") + stamp).strip()[:4000]
        self.save_chat(chat)
        return chat

    def confirm_consult_flow(self, step: str, *, text: str = "") -> dict:
        """短剧确认流：选材 → 设定 → 大纲。"""
        step = (step or "").strip().lower()
        if step not in {"pick", "setting", "outline"}:
            raise ValueError("步骤须为 pick / setting / outline")
        chat = self.normalize_chat_draft(self.get_or_create_active_chat())
        flow = chat["draft"]["flow"]
        body = (text or "").strip()
        if step == "pick":
            if body:
                flow["pick"] = body[:800]
            if not flow.get("pick"):
                # fallback from picks
                picks = chat["draft"].get("picks") or []
                if picks:
                    p0 = picks[0]
                    flow["pick"] = (
                        f"{p0.get('title') or ''}"
                        + (f"：{p0.get('snippet') or ''}" if p0.get("snippet") else "")
                    )[:800]
            if not flow.get("pick"):
                raise ValueError("先点选检索卡片或填写选材")
            flow["confirmed"]["pick"] = True
            flow["step"] = "setting"
        elif step == "setting":
            if not flow.get("confirmed", {}).get("pick"):
                raise ValueError("请先确认选材")
            if body:
                flow["setting"] = body[:1200]
            if not flow.get("setting"):
                # seed from pick + notes
                seed = flow.get("pick") or ""
                notes = str(chat["draft"].get("setting_notes") or "")
                flow["setting"] = (f"选材：{seed}\n设定要点：{notes}".strip())[:1200]
            flow["confirmed"]["setting"] = True
            flow["step"] = "outline"
        else:  # outline
            if not flow.get("confirmed", {}).get("setting"):
                raise ValueError("请先确认设定")
            if body:
                flow["outline"] = body[:2000]
            if not flow.get("outline"):
                setting = flow.get("setting") or flow.get("pick") or ""
                flow["outline"] = (
                    f"分集大纲草稿（基于设定）：\n"
                    f"1. 开篇钩子 — {setting[:80]}\n"
                    f"2. 中段加码冲突\n"
                    f"3. 反转/兑现\n"
                    f"4. 收束与下集悬念"
                )[:2000]
            flow["confirmed"]["outline"] = True
            flow["step"] = "done"
        chat["draft"]["flow"] = flow
        # assistant system note in messages for visibility
        label = {"pick": "选材", "setting": "设定", "outline": "大纲"}[step]
        content = f"已确认「{label}」。" + (
            "下一步：完善设定。"
            if flow["step"] == "setting"
            else "下一步：确认大纲。"
            if flow["step"] == "outline"
            else "选材→设定→大纲已齐，可点「短篇」开写或继续细化。"
        )
        from app.choice_cards import build_choice_cards

        kind = str(chat.get("agent_kind") or "short_drama")
        flow_msg = {
            "role": "assistant",
            "content": content,
            "agent": "短剧 Agent" if kind == "short_drama" else "顾问",
            "flow_event": {"step": step, "next": flow["step"]},
            # 确认后只挂下一步确认卡（有才出）
            "choice_cards": build_choice_cards(
                reply=content,
                hits=[],
                chat=chat,
                agent_kind=kind,
                market=False,
                mode="flow_only",
            ),
        }
        chat.setdefault("messages", []).append(flow_msg)
        self.save_chat(chat)
        return chat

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
            raw = json.loads(path.read_text(encoding="utf-8"))
            novel = normalize_novel(raw)
            # Prefer chapter-file count when split storage is active.
            chapter_dir = path.parent / "chapters"
            if chapter_dir.exists():
                chapter_files = list(chapter_dir.glob("*.json"))
                chapters_n = len(chapter_files) or len(novel.get("chapters") or [])
                committed = 0
                for stub in novel.get("chapters") or []:
                    if stub.get("status") == "committed":
                        committed += 1
                if not committed and chapter_files:
                    for fp in chapter_files:
                        try:
                            if json.loads(fp.read_text(encoding="utf-8")).get("status") == "committed":
                                committed += 1
                        except Exception:
                            pass
            else:
                chapters = novel.get("chapters", [])
                chapters_n = len(chapters)
                committed = sum(1 for ch in chapters if ch.get("status") == "committed")
            chars = novel["memory"].get("characters") or []
            video = novel["meta"].get("video") or {}
            items.append(
                {
                    "id": novel["id"],
                    "title": novel["meta"].get("title") or "未命名",
                    "genre": novel["meta"].get("genre", ""),
                    "topic": novel["meta"].get("topic", ""),
                    "format": novel["meta"].get("format") or "serial",
                    "updated_at": novel.get("updated_at", ""),
                    "chapters": chapters_n,
                    "committed": committed,
                    "characters": len(chars),
                    "has_architecture": bool(novel.get("architecture")),
                    "video": {
                        "has_project": bool(video.get("has_project")),
                        "cover": video.get("cover") or "",
                        "status": video.get("status") or "",
                    },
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
                "words_per_chapter": as_int(
                    meta.get("words_per_chapter"), DEFAULT_SETTINGS["words_per_chapter"]
                ),
                "target_words": as_int(meta.get("target_words"), 0),
                "target_chapters": as_int(
                    meta.get("target_chapters") or meta.get("book_chapters"), 0
                ),
                "book_chapters": as_int(
                    meta.get("book_chapters") or meta.get("target_chapters"), 0
                ),
                "format": (meta.get("format") or "serial").strip() or "serial",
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
        # Prefer the selected consult agent's chat (default 小说 Agent)
        data = self._read_consult_agents_raw()
        if data:
            active_id = str(data.get("active_id") or self.NOVEL_AGENT_ID)
            agent = next(
                (
                    a
                    for a in (data.get("agents") or [])
                    if isinstance(a, dict) and str(a.get("id")) == active_id
                ),
                None,
            )
            cid = str((agent or {}).get("chat_id") or "")
            if cid and (self.chats / f"{cid}.json").exists():
                self.active_chat_path.write_text(
                    json.dumps({"id": cid}, ensure_ascii=False), encoding="utf-8"
                )
                chat = json.loads((self.chats / f"{cid}.json").read_text(encoding="utf-8"))
                return self.normalize_chat_draft(chat)
        if self.active_chat_path.exists():
            chat_id = json.loads(self.active_chat_path.read_text(encoding="utf-8")).get("id")
            path = self.chats / f"{chat_id}.json"
            if chat_id and path.exists():
                chat = json.loads(path.read_text(encoding="utf-8"))
                return self.normalize_chat_draft(chat)
        return self.new_chat()

    def _create_chat_file(
        self,
        *,
        agent_name: str | None = None,
        agent_id: str | None = None,
        agent_kind: str | None = None,
        set_active: bool = True,
    ) -> dict:
        chat_id = uuid.uuid4().hex[:12]
        kind = (agent_kind or "").strip() or "custom"
        if agent_id == self.NOVEL_AGENT_ID:
            kind = "novel"
        elif agent_id == self.SHORT_DRAMA_AGENT_ID:
            kind = "short_drama"
        label = (agent_name or "").strip()
        if not label:
            if kind == "short_drama":
                label = self.SHORT_DRAMA_AGENT_NAME
            elif kind == "novel":
                label = self.NOVEL_AGENT_NAME
            else:
                label = "Agent"
        if kind == "novel" or label == self.NOVEL_AGENT_NAME:
            greeting = (
                "先聊你的小说想法——题材、人物、冲突、调性都可以说。"
                "对话会挂上创意技能（立意；提到人设/世界观/框架/番茄短篇时再加深）。"
                "聊稳后点「根据对话创建书」开连载，或「根据对话创建短篇」走番茄短篇。"
            )
        elif kind == "short_drama" or label == self.SHORT_DRAMA_AGENT_NAME:
            greeting = (
                "我是短剧 Agent。先把短剧设定聊清：题材钩子、人物欲望、每集冲突、分集节奏与目标集数。"
                "可用下方确认流：选材 → 设定 → 大纲；检索卡片可点进选材。"
                "偏短剧大纲/分集，不直接写长章正文；聊稳后优先点「短篇」走番茄短篇，再到书桌开视频提纯。"
            )
        elif kind == "writer":
            greeting = (
                f"我是「{label}」（编剧模板）。一起抠人物动机、冲突升级与可演对白；"
                "需要市场参考时可问热点，卡片可点进设定。"
            )
        elif kind == "topic":
            greeting = (
                f"我是「{label}」（选题模板）。一起找题材切口、卖点与差异化；"
                "可问「人们爱看什么」，点选检索卡片进设定。"
            )
        elif kind == "benchmark":
            greeting = (
                f"我是「{label}」（对标模板）。拆对标作品的钩子、节奏与可借鉴点；"
                "检索到的对标条目可点进设定。"
            )
        else:
            greeting = f"我是「{label}」。先说你想聊什么；需要开书时仍可点「创建书 / 短篇」。"
        # 问候闲聊不刷选择卡
        greet_msg: dict = {
            "role": "assistant",
            "content": greeting,
        }
        chat = {
            "id": chat_id,
            "created_at": _now(),
            "updated_at": _now(),
            "agent_id": agent_id or "",
            "agent_kind": kind,
            "agent_name": label,
            "messages": [greet_msg],
            "draft": {},
        }
        self.normalize_chat_draft(chat)
        self.save_chat(chat)
        if set_active:
            self.active_chat_path.write_text(
                json.dumps({"id": chat_id}, ensure_ascii=False), encoding="utf-8"
            )
        return chat

    def new_chat(self, *, agent_name: str | None = None) -> dict:
        """Reset the active consult agent's thread (default 小说 Agent)."""
        data = self._read_consult_agents_raw()
        active_id = self.NOVEL_AGENT_ID
        label = agent_name
        kind = "novel"
        if data:
            active_id = str(data.get("active_id") or self.NOVEL_AGENT_ID)
            active = next(
                (a for a in (data.get("agents") or []) if isinstance(a, dict) and str(a.get("id")) == active_id),
                None,
            )
            if active:
                kind = self._agent_kind_of(active)
                if not label:
                    label = str(active.get("name") or self.NOVEL_AGENT_NAME)
        chat = self._create_chat_file(
            agent_name=label, agent_id=active_id, agent_kind=kind, set_active=True
        )
        if data:
            for a in data.get("agents") or []:
                if isinstance(a, dict) and str(a.get("id")) == active_id:
                    a["chat_id"] = chat["id"]
                    break
            self._write_consult_agents(data)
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

    def chat_attachments_dir(self, chat_id: str) -> Path:
        path = self.chats / chat_id / "attachments"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def save_chat_images(self, chat_id: str, images: list[dict] | None) -> list[dict]:
        """Decode base64 chat images to disk; return public refs for bubbles + LLM."""
        out: list[dict] = []
        if not chat_id or not images:
            return out
        folder = self.chat_attachments_dir(chat_id)
        for raw in list(images)[:_CHAT_IMAGE_MAX_COUNT]:
            if not isinstance(raw, dict):
                continue
            data = str(raw.get("data") or "").strip()
            if not data:
                continue
            mime = str(raw.get("mime") or "image/png").split(";")[0].strip().lower()
            if data.startswith("data:"):
                try:
                    header, payload = data.split(",", 1)
                except ValueError:
                    continue
                data = payload
                if ":" in header:
                    maybe = header.split(":", 1)[1].split(";")[0].strip().lower()
                    if maybe in _CHAT_IMAGE_MIME:
                        mime = maybe
            if mime not in _CHAT_IMAGE_MIME:
                continue
            try:
                blob = base64.b64decode(data, validate=False)
            except Exception:
                continue
            if not blob or len(blob) > _CHAT_IMAGE_MAX_BYTES:
                continue
            ext = _CHAT_IMAGE_MIME[mime]
            name = str(raw.get("name") or f"image{ext}").strip() or f"image{ext}"
            safe = re.sub(r"[^\w.\-]+", "_", name, flags=re.UNICODE)[:80] or f"image{ext}"
            if not safe.lower().endswith(ext):
                safe = f"{safe}{ext}"
            fid = uuid.uuid4().hex[:10]
            fname = f"{fid}_{safe}"
            path = folder / fname
            path.write_bytes(blob)
            out.append(
                {
                    "id": fid,
                    "name": name[:120],
                    "mime": "image/jpeg" if mime == "image/jpg" else mime,
                    "url": f"/api/chat/attachments/{chat_id}/{fname}",
                    "path": f"{chat_id}/attachments/{fname}",
                }
            )
        return out

    def resolve_chat_attachment(self, chat_id: str, filename: str) -> Path:
        if not chat_id or not filename or "/" in filename or "\\" in filename or ".." in filename:
            raise FileNotFoundError(filename or chat_id)
        path = (self.chats / chat_id / "attachments" / filename).resolve()
        root = (self.chats / chat_id / "attachments").resolve()
        if not str(path).startswith(str(root)) or not path.is_file():
            raise FileNotFoundError(filename)
        return path

    def novel_dir(self, novel_id: str) -> Path:
        path = self.novels / novel_id
        if not (path / "novel.json").exists():
            raise FileNotFoundError(novel_id)
        return path

    def delete_novel(self, novel_id: str) -> dict:
        """Delete the novel folder (manuscript + video/ + logs under it)."""
        import shutil

        path = self.novels / novel_id
        if not path.exists() or not (path / "novel.json").exists():
            raise FileNotFoundError(novel_id)
        title = ""
        try:
            meta = json.loads((path / "novel.json").read_text(encoding="utf-8")).get("meta") or {}
            title = str(meta.get("title") or "")
        except Exception:
            pass
        has_video = (path / "video" / "project.json").is_file() or (path / "video").is_dir()
        shutil.rmtree(path, ignore_errors=False)
        return {
            "ok": True,
            "id": novel_id,
            "title": title,
            "deleted_video": bool(has_video),
        }

    def chapters_dir(self, novel_id: str) -> Path:
        path = self.novel_dir(novel_id) / "chapters"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _load_chapter_files(self, novel_id: str, stubs: list[dict]) -> list[dict]:
        folder = self.novels / novel_id / "chapters"
        by_num: dict[int, dict] = {}
        for stub in stubs or []:
            num = int(stub.get("number") or 0)
            if num:
                by_num[num] = dict(stub)
        if folder.exists():
            for fp in folder.glob("*.json"):
                try:
                    ch = json.loads(fp.read_text(encoding="utf-8"))
                except Exception:
                    continue
                num = int(ch.get("number") or 0)
                if not num:
                    continue
                by_num[num] = ch
        return [by_num[n] for n in sorted(by_num)]

    def load_novel(self, novel_id: str) -> dict:
        path = self.novel_dir(novel_id) / "novel.json"
        novel = normalize_novel(json.loads(path.read_text(encoding="utf-8")))
        chapters = self._load_chapter_files(novel_id, novel.get("chapters") or [])
        for ch in chapters:
            # 有正文时一律按 text/draft 重算，避免 stub.chars 过期偏小
            body = str(ch.get("text") or ch.get("draft") or "").strip()
            if body:
                ch["chars"] = len(body)
            else:
                try:
                    ch["chars"] = max(0, int(ch.get("chars") or 0))
                except (TypeError, ValueError):
                    ch["chars"] = 0
        novel["chapters"] = chapters
        return novel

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
        chapters_dir = folder / "chapters"
        chapters_dir.mkdir(parents=True, exist_ok=True)

        full_chapters = list(novel.get("chapters") or [])
        keep_numbers = set()
        for ch in full_chapters:
            num = int(ch.get("number") or 0)
            if not num:
                continue
            keep_numbers.add(num)
            ch_path = chapters_dir / f"{num:04d}.json"
            tmp_ch = chapters_dir / f"{num:04d}.json.tmp"
            tmp_ch.write_text(json.dumps(ch, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp_ch.replace(ch_path)
        # drop removed chapter files
        for fp in chapters_dir.glob("*.json"):
            try:
                num = int(fp.stem)
            except ValueError:
                continue
            if num not in keep_numbers:
                fp.unlink(missing_ok=True)

        # novel.json keeps stubs only (texts live in chapters/*.json)
        slim = dict(novel)
        slim["chapters"] = [_chapter_stub(ch) for ch in full_chapters]
        slim["storage"] = {"chapters": "split", "version": 2}
        path = folder / "novel.json"
        tmp = folder / "novel.json.tmp"
        tmp.write_text(json.dumps(slim, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
        self._export_markdown(novel)
        return novel

    def snapshot_novel(self, novel_id: str, *, label: str = "") -> dict:
        """Copy current novel folder into snapshots/ for rollback."""
        src = self.novel_dir(novel_id)
        # ensure chapter files exist
        novel = self.load_novel(novel_id)
        self.save_novel(novel)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        name = f"{stamp}{('-' + label) if label else ''}"
        dest_root = src / "snapshots"
        dest_root.mkdir(parents=True, exist_ok=True)
        dest = dest_root / name
        if dest.exists():
            shutil.rmtree(dest)
        # copy essentials only
        dest.mkdir(parents=True)
        shutil.copy2(src / "novel.json", dest / "novel.json")
        if (src / "chapters").exists():
            shutil.copytree(src / "chapters", dest / "chapters")
        if (src / "book.md").exists():
            shutil.copy2(src / "book.md", dest / "book.md")
        meta = {"id": novel_id, "snapshot": name, "created_at": _now(), "label": label}
        (dest / "snapshot.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return meta

    def export_zip(self, novel_id: str) -> Path:
        novel = self.load_novel(novel_id)
        self._export_markdown(novel)
        folder = self.novel_dir(novel_id)
        title = (novel.get("meta") or {}).get("title") or novel_id
        safe = "".join(ch for ch in title if ch.isalnum() or ch in "._-（）()《》") or novel_id
        out = folder / f"{safe}.zip"
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            book = folder / "book.md"
            if book.exists():
                zf.write(book, arcname=f"{safe}/book.md")
            manuscript = folder / "manuscript"
            if manuscript.exists():
                for fp in sorted(manuscript.glob("*.md")):
                    zf.write(fp, arcname=f"{safe}/manuscript/{fp.name}")
            chapters = folder / "chapters"
            if chapters.exists():
                for fp in sorted(chapters.glob("*.json")):
                    zf.write(fp, arcname=f"{safe}/chapters/{fp.name}")
            zf.write(folder / "novel.json", arcname=f"{safe}/novel.json")
        return out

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

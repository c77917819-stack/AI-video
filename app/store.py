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
                    "content": (
                        "先聊你的小说想法——题材、人物、冲突、调性都可以说。"
                        "对话会挂上创意技能（立意；提到人设/世界观/框架/番茄短篇时再加深）。"
                        "聊稳后点「根据对话创建书」开连载，或「根据对话创建短篇」走番茄短篇。"
                    ),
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

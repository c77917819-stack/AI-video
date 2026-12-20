"""File-backed multi-novel projects."""

from __future__ import annotations

import json
import shutil
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from app.fanqie_rules import as_int
from app.formats import normalize_format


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
    fmt = normalize_format(meta.get("format"))
    meta["format"] = fmt
    meta["project_type"] = fmt
    novel["project_type"] = fmt
    meta.setdefault("target_words", 0)
    meta.setdefault("target_chapters", 0)
    novel.setdefault("compass", {"ending": "", "active_threads": [], "scale": ""})
    novel.setdefault("architecture", {})
    # 故事设定库（Story Bible）：人物卡 + 场景卡；旧项目无此字段时给空壳，由「从小说同步/兼容回填」填充
    sb = novel.get("story_bible")
    if not isinstance(sb, dict):
        novel["story_bible"] = {
            "version": 1,
            "updated_at": "",
            "source": "",
            "characters": [],
            "scenes": [],
            "sync_meta": {},
        }
    else:
        sb.setdefault("version", 1)
        sb.setdefault("updated_at", "")
        sb.setdefault("source", "")
        if not isinstance(sb.get("characters"), list):
            sb["characters"] = []
        if not isinstance(sb.get("scenes"), list):
            sb["scenes"] = []
        if not isinstance(sb.get("sync_meta"), dict):
            sb["sync_meta"] = {}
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
            # 只上报真实存在的封面文件。以前不管文件在不在都回 cover.png，
            # 书架就会拿到一个 404 的 <img>，显示成裂图。
            cover_rel = str(video.get("cover") or "")
            cover_ok = bool(cover_rel) and (path.parent / "video" / cover_rel).is_file()

            def _has_text(ch: dict) -> bool:
                return bool(str(ch.get("text") or ch.get("draft") or "").strip())

            # 「已写」与「定稿」是两件事。以前书架上只显示 committed，
            # 一部 20 章都写完了但没点定稿的短篇会显示「定稿 0/20」，
            # 看起来像一章都没生成。两个数都要给。
            if chapter_dir.exists():
                written = 0
                for fp in chapter_dir.glob("*.json"):
                    try:
                        if _has_text(json.loads(fp.read_text(encoding="utf-8"))):
                            written += 1
                    except Exception:
                        pass
            else:
                written = sum(1 for ch in (novel.get("chapters") or []) if _has_text(ch))
            items.append(
                {
                    "id": novel["id"],
                    "title": novel["meta"].get("title") or "未命名",
                    "genre": novel["meta"].get("genre", ""),
                    "topic": novel["meta"].get("topic", ""),
                    "format": novel["meta"].get("format") or "serial",
                    "project_type": novel["meta"].get("project_type") or novel["meta"].get("format") or "serial",
                    "derived_from": novel["meta"].get("adapted_from") or novel["meta"].get("source_novel_id") or "",
                    "source_format": novel["meta"].get("source_format") or "",
                    "updated_at": novel.get("updated_at", ""),
                    "chapters": chapters_n,
                    "committed": committed,
                    "written": written,
                    "characters": len(chars),
                    "has_architecture": bool(novel.get("architecture")),
                    "video": {
                        "has_project": bool(video.get("has_project")),
                        "cover": cover_rel if cover_ok else "",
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
                "format": normalize_format(meta.get("format")),
                "project_type": normalize_format(meta.get("format")),
                "user_guide": meta.get("user_guide", "").strip(),
            },
            "project_type": normalize_format(meta.get("format")),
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

    def set_active_chat(self, chat_id: str) -> bool:
        """把某个已存在的会话设为当前活跃会话（切书时同步前端对话区）。"""
        cid = (chat_id or "").strip()
        if not cid:
            return False
        path = self.chats / f"{cid}.json"
        if not path.exists():
            return False
        self.active_chat_path.write_text(
            json.dumps({"id": cid}, ensure_ascii=False), encoding="utf-8"
        )
        return True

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
                        "直接说你的想法，或上传剧本/文档/参考图。"
                        "内容解析完成后，会在对话流里生成【项目创建确认卡】：推荐短剧/短篇/长篇，"
                        "可先改集数、单集时长、画幅、风格与年龄段拆分，点卡片类型按钮直接创建并跳转。"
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

    def novel_dir(self, novel_id: str) -> Path:
        path = self.novels / novel_id
        if not (path / "novel.json").exists():
            raise FileNotFoundError(novel_id)
        return path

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
            if not ch.get("chars"):
                ch["chars"] = len(str(ch.get("text") or ch.get("draft") or "").strip())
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

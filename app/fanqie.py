"""番茄小说平台发布准备：本地导出包 + 检查清单（无官方开放 API）。"""

from __future__ import annotations

import json
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from app.fanqie_rules import (
    BANNED_NOISE,
    BOOK_TITLE_SOFT_MAX,
    CHAPTER_SOFT_MAX,
    CHAPTER_SOFT_MIN,
    DEFAULT_SHORT_TARGET,
    SECTION_MAX_CHARS,
    SHORT_STORY_MIN,
    SHORT_STORY_SIGN_FLOOR,
    TITLE_MAX,
    TITLE_MIN,
    RULES_MARKDOWN,
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clean_body(text: str) -> str:
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _chapter_title(ch: dict) -> str:
    num = int(ch.get("number") or 0)
    raw = (ch.get("title") or "").strip()
    raw = re.sub(r"^第\s*\d+\s*章\s*", "", raw)
    if not raw:
        return f"第{num}章"
    return f"第{num}章 {raw}"


def _title_core_len(title: str) -> int:
    raw = re.sub(r"^第\s*\d+\s*章\s*", "", (title or "").strip())
    return len(raw)


def build_checklist(novel: dict) -> dict:
    """Produce a publish-readiness checklist for 番茄小说 manual upload."""
    meta = novel.get("meta") or {}
    title = (meta.get("title") or "").strip()
    fmt = (meta.get("format") or "serial").strip()
    is_short = fmt == "short_story"
    chapters = [
        ch
        for ch in (novel.get("chapters") or [])
        if (ch.get("text") or ch.get("draft") or "").strip()
    ]
    items: list[dict] = []
    risks: list[str] = []

    def add(ok: bool, code: str, label: str, detail: str = "", *, warn: bool = False) -> None:
        items.append(
            {
                "ok": ok,
                "warn": bool(warn and not ok),
                "code": code,
                "label": label,
                "detail": detail,
            }
        )
        if not ok and not warn:
            risks.append(f"{label}：{detail}" if detail else label)
        elif not ok and warn:
            risks.append(f"[提醒] {label}：{detail}" if detail else f"[提醒] {label}")

    add(bool(title), "title", "书名已填写", "请在书况里补书名" if not title else title)
    if title:
        add(
            len(title) <= BOOK_TITLE_SOFT_MAX,
            "title_len",
            f"书名宜短（非官方摘要：约 ≤{BOOK_TITLE_SOFT_MAX} 字）",
            f"当前 {len(title)} 字",
            warn=True,
        )
    add(bool((meta.get("genre") or "").strip()), "genre", "类型/频道已填", meta.get("genre") or "")
    add(
        bool((meta.get("topic") or "").strip()),
        "intro",
        "一句话简介可用作简介素材",
        (meta.get("topic") or "")[:80],
    )
    add(len(chapters) >= 1, "has_text", "至少有一章正文", f"可发布章数 {len(chapters)}")

    short = []
    longish = []
    empty_title = []
    bad_title_len = []
    banned_hits = []
    total_chars = 0
    for ch in chapters:
        body = _clean_body(ch.get("text") or ch.get("draft") or "")
        total_chars += len(body)
        num = int(ch.get("number") or 0)
        soft_min = CHAPTER_SOFT_MIN if is_short else 800
        if len(body) < soft_min:
            short.append(num)
        cap = SECTION_MAX_CHARS if is_short else CHAPTER_SOFT_MAX * 3
        if len(body) > cap:
            longish.append(num)
        raw_title = (ch.get("title") or "").strip()
        if not raw_title:
            empty_title.append(num)
        else:
            tlen = _title_core_len(raw_title)
            if tlen < TITLE_MIN or tlen > TITLE_MAX:
                bad_title_len.append(f"第{num}章({tlen}字)")
        blob = body + "\n" + raw_title
        for hint in BANNED_NOISE:
            if hint in blob:
                banned_hits.append(f"第{num}章含「{hint}」")
                break

    if is_short:
        add(
            total_chars >= SHORT_STORY_MIN,
            "short_total",
            f"短篇总字数 ≥ {SHORT_STORY_MIN}（官方轻量短篇下限参考）",
            f"当前约 {total_chars} 字；默认目标约 {meta.get('target_words') or DEFAULT_SHORT_TARGET}",
            warn=total_chars >= SHORT_STORY_SIGN_FLOOR,
        )
        add(
            total_chars >= SHORT_STORY_SIGN_FLOOR,
            "short_sign_floor",
            f"短故事常见签约门槛约 {SHORT_STORY_SIGN_FLOOR} 字（非官方摘要）",
            f"当前约 {total_chars} 字",
            warn=True,
        )
        add(
            len(chapters) >= 3,
            "short_split",
            "短篇已分章（便于番茄后台逐章上传）",
            f"当前 {len(chapters)} 章",
            warn=True,
        )
        first = chapters[0] if chapters else None
        if first:
            hook = _clean_body(first.get("text") or first.get("draft") or "")[:120]
            add(
                len(hook) >= 40,
                "short_hook",
                "开篇宜尽快入题（官方：约 100 字内点亮点）",
                hook[:80] + ("…" if len(hook) > 80 else ""),
                warn=True,
            )

    add(
        not short,
        "chapter_len",
        f"单章字数建议 ≥ {CHAPTER_SOFT_MIN if is_short else 800}",
        f"偏短：{short[:12]}{'…' if len(short) > 12 else ''}" if short else f"最短章已达标；全书约 {total_chars} 字",
        warn=True,
    )
    add(
        not longish,
        "chapter_cap",
        f"单章不宜过长（短篇参考 ≤{SECTION_MAX_CHARS} 字/节，官方非虚构）",
        f"偏长：{longish[:12]}" if longish else "OK",
        warn=True,
    )
    add(
        not empty_title,
        "chapter_titles",
        "章节标题齐全",
        f"缺标题：{empty_title[:12]}" if empty_title else "OK",
        warn=True,
    )
    add(
        not bad_title_len,
        "title_span",
        f"章节标题核心约 {TITLE_MIN}–{TITLE_MAX} 字（官方后台说明）",
        "；".join(bad_title_len[:8]) if bad_title_len else "OK",
        warn=True,
    )
    add(
        not banned_hits,
        "platform_noise",
        "正文无广告外链/求票求收藏等无关信息（官方内容安全）",
        "；".join(banned_hits[:8]) if banned_hits else "未见常见套话",
        warn=False,
    )

    committed = sum(1 for ch in novel.get("chapters") or [] if ch.get("status") == "committed")
    add(
        committed >= 1 or len(chapters) >= 1,
        "ready_volume",
        "有可上传正文",
        f"定稿 {committed} 章 / 有正文 {len(chapters)} 章",
    )

    add(
        True,
        "api_note",
        "暂无番茄官方开放上传 API",
        "本包供作者后台手动粘贴/分章上传；请遵守平台最新规范",
        warn=False,
    )
    add(
        True,
        "rules_source",
        "规范来源说明",
        "含官方公告要点；社区经验标「非官方摘要」——以后台最新为准",
        warn=False,
    )

    hard_fail = [i for i in items if not i["ok"] and not i.get("warn") and i["code"] not in {"api_note", "rules_source"}]
    ready = len(hard_fail) == 0 and len(chapters) >= 1

    markdown_lines = [
        "# 番茄小说发布检查清单",
        "",
        f"- 书名：{title or '（空）'}",
        f"- 格式：{fmt}{'（短篇）' if is_short else '（连载）'}",
        f"- 有正文章节：{len(chapters)}",
        f"- 总字数约：{total_chars}",
        f"- 就绪：{'是' if ready else '否（先看失败项）'}",
        "",
        "## 检查项",
        "",
    ]
    for item in items:
        if item["code"] in {"api_note", "rules_source"}:
            mark = "ℹ"
        elif item["ok"]:
            mark = "✓"
        elif item.get("warn"):
            mark = "!"
        else:
            mark = "✗"
        markdown_lines.append(f"- {mark} **{item['label']}** — {item.get('detail') or ''}")
    if risks:
        markdown_lines += ["", "## 优先处理", ""]
        for r in risks[:20]:
            markdown_lines.append(f"- {r}")
    markdown_lines += [
        "",
        "## 规范摘要（与 short_story agent 同一套）",
        "",
        RULES_MARKDOWN.strip(),
        "",
        "## 上传步骤（人工）",
        "",
        "1. 打开番茄小说作者后台，新建作品并填写书名/简介/封面/分类。",
        "2. 按 `chapters/` 目录顺序，每章单独粘贴正文（文件名已带章序）。",
        "3. 或使用 `fanqie_book.txt` 全文对照，仍建议分章上传便于更新。",
        "4. 上传前再扫一遍检查清单里的 ! / ✗ 项。",
        "",
        f"生成时间：{_now()}",
    ]

    return {
        "platform": "fanqie",
        "ready": ready,
        "title": title,
        "format": fmt,
        "chapter_count": len(chapters),
        "total_chars": total_chars,
        "items": items,
        "risks": risks,
        "markdown": "\n".join(markdown_lines),
        "note": "暂无番茄官方开放上传 API；规范含官方公告 + 非官方摘要，以后台为准。",
        "generated_at": _now(),
    }


def export_fanqie_package(store, novel_id: str) -> dict:
    """Write Fanqie-oriented folder + zip for manual author-backend upload."""
    novel = store.load_novel(novel_id)
    checklist = build_checklist(novel)
    folder = store.novel_dir(novel_id) / "fanqie_export"
    if folder.exists():
        for fp in folder.rglob("*"):
            if fp.is_file():
                fp.unlink()
    chapters_dir = folder / "chapters"
    chapters_dir.mkdir(parents=True, exist_ok=True)

    meta = novel.get("meta") or {}
    title = (meta.get("title") or "未命名").strip() or "未命名"
    chapters = [
        ch
        for ch in (novel.get("chapters") or [])
        if (ch.get("text") or ch.get("draft") or "").strip()
    ]
    chapters.sort(key=lambda c: int(c.get("number") or 0))

    book_parts = [title, "", f"类型：{meta.get('genre') or ''}", f"简介：{meta.get('topic') or ''}", "", "——", ""]
    manifest = []
    for ch in chapters:
        num = int(ch.get("number") or 0)
        heading = _chapter_title(ch)
        body = _clean_body(ch.get("text") or ch.get("draft") or "")
        body = re.sub(r"^#+\s*", "", body, flags=re.M)
        safe_title = re.sub(r"[\\/:*?\"<>|]+", "_", heading)[:40]
        fname = f"{num:04d}_{safe_title}.txt"
        (chapters_dir / fname).write_text(f"{heading}\n\n{body}\n", encoding="utf-8")
        book_parts += [heading, "", body, "", ""]
        manifest.append(
            {
                "number": num,
                "title": heading,
                "file": f"chapters/{fname}",
                "chars": len(body),
            }
        )

    (folder / "fanqie_book.txt").write_text("\n".join(book_parts).strip() + "\n", encoding="utf-8")
    (folder / "CHECKLIST.md").write_text(checklist["markdown"] + "\n", encoding="utf-8")
    (folder / "RULES.md").write_text(RULES_MARKDOWN.strip() + "\n", encoding="utf-8")
    (folder / "meta.json").write_text(
        json.dumps(
            {
                "platform": "fanqie",
                "title": title,
                "genre": meta.get("genre") or "",
                "intro": meta.get("topic") or "",
                "format": meta.get("format") or "serial",
                "chapter_count": len(chapters),
                "total_chars": checklist["total_chars"],
                "ready": checklist["ready"],
                "api": "none — manual upload package only",
                "rules": "official notices + unofficial summary",
                "generated_at": _now(),
                "chapters": manifest,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (folder / "README.txt").write_text(
        "\n".join(
            [
                "番茄小说发布准备包（本地）",
                "====================",
                "说明：当前没有对接番茄官方开放上传 API。",
                "请把本包内容拿到番茄作者后台，按 CHECKLIST.md 手动建书并分章粘贴。",
                "规范摘要见 RULES.md（官方公告 + 非官方摘要）。",
                "",
                "目录：",
                "- chapters/*.txt  每章一个纯文本文件，按文件名顺序上传",
                "- fanqie_book.txt 全书合并文本，便于校对",
                "- CHECKLIST.md    发布前检查清单",
                "- RULES.md        短篇/网文规范摘要",
                "- meta.json       书名/简介/章清单",
                "",
            ]
        ),
        encoding="utf-8",
    )

    safe = "".join(ch for ch in title if ch.isalnum() or ch in "._-（）()《》") or novel_id
    zip_path = store.novel_dir(novel_id) / f"{safe}-fanqie.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fp in sorted(folder.rglob("*")):
            if fp.is_file():
                zf.write(fp, arcname=f"{safe}-fanqie/{fp.relative_to(folder).as_posix()}")

    novel["fanqie"] = {
        "checklist": checklist,
        "export_dir": str(folder),
        "zip_name": zip_path.name,
        "updated_at": _now(),
    }
    store.save_novel(novel)

    return {
        "id": novel_id,
        "platform": "fanqie",
        "folder": str(folder),
        "zip": str(zip_path),
        "zip_name": zip_path.name,
        "checklist": checklist,
        "note": checklist["note"],
    }

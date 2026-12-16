"""Video pipeline: crew phases + per-clip queue (never generate all at once)."""

from __future__ import annotations

import copy
import json
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app import runlog
from app.store import Store
from app.formats import FORMAT_SERIAL, FORMAT_SHORT_DRAMA, FORMAT_SHORT_STORY, normalize_format
from app.video import crew as crew_mod
from app.video import story_bible as bible_mod
from app.video.project import (
    clip_dir,
    ensure_project,
    export_video_zip,
    load_project,
    progress_snapshot,
    project_exists,
    save_project,
    video_dir,
)
from app.video.face_lock import (
    DEFAULT_CLIP_SEC,
    FACE_FAIL_LIMIT,
    ensure_all_cast_locked,
    face_gate,
    harden_locks,
    normalize_clip_sec,
    resolve_cast_refs,
)
from app.video.providers import get_providers

from app.video.workflow import (
    WorkflowGateError,
    mark_completed,
    require_stage,
    status_payload as workflow_status_payload,
    sync_workflow,
)

CLIP_STEPS = (
    "storyboard",
    "image_review",
    "tts",
    "tts_review",
    "render",
    "clip_review",
)
# 片内步骤进度（点「成片」等时 UI 片级条用）
CLIP_STEP_PCT = {
    "storyboard": 12,
    "image_review": 22,
    "tts": 35,
    "tts_review": 42,
    "render": 55,
    "clip_review": 92,
    "assemble": 96,
    "episode_review": 100,
}
CLIP_STEP_LABEL = {
    "storyboard": "分镜图",
    "image_review": "分镜审",
    "tts": "配音",
    "tts_review": "配音审",
    "render": "成片视频",
    "clip_review": "片审",
    "assemble": "合集",
    "episode_review": "集审",
}
REVIEW_FAIL_LIMIT = 2



def _has_episode_shells(proj: dict) -> bool:
    eps = proj.get("episodes") or []
    if not eps:
        return False
    return any((e.get("clips") or []) for e in eps)


def _setting_frozen(proj: dict) -> bool:
    wf = proj.get("workflow") or {}
    return bool(proj.get("setting_confirmed") or (wf.get("freezes") or {}).get("setting_pack"))


def confirmed_cast_names(proj: dict) -> set[str] | None:
    """定妆页允许出现的角色名：冻结时确认的角色清单 + 之后手动添加的角色。

    返回 None 表示该项目还没走「集解析→冻结」（旧流程），不做过滤。
    """
    purify = proj.get("purify") or {}
    outline = proj.get("episode_outline") or {}
    frozen = _setting_frozen(proj)
    via_parse = bool((purify.get("purify_steps") or {}).get("assets_from_outline"))
    if not (frozen or via_parse or outline.get("done")):
        return None
    names: set[str] = set()
    for c in purify.get("characters") or []:
        if isinstance(c, dict) and (c.get("name") or "").strip():
            names.add(c["name"].strip())
    locks = proj.get("locks") or {}
    for key in ("confirmed_cast",):
        for n in locks.get(key) or proj.get(key) or []:
            if isinstance(n, str) and n.strip():
                names.add(n.strip())
    for c in locks.get("characters") or []:
        if isinstance(c, dict) and (c.get("manual") or c.get("source") == "manual"):
            n = (c.get("name") or "").strip()
            if n:
                names.add(n)
    return names


def filter_costume_characters(proj: dict, chars: list) -> list:
    allowed = confirmed_cast_names(proj)
    out = []
    for c in chars or []:
        if not isinstance(c, dict):
            continue
        name = (c.get("name") or "").strip()
        manual = bool(c.get("manual") or c.get("source") == "manual")
        if allowed is None:
            # 旧流程项目：至少去掉占位「主角」
            if name == "主角" and not manual and str(c.get("source") or "") in {"fallback", "placeholder", ""} and not (
                c.get("appearance") or c.get("role")
            ):
                continue
            out.append(c)
            continue
        if name in allowed or manual:
            out.append(c)
    return out


def costume_view_project(proj: dict) -> dict:
    """返回给前端的项目副本：定妆角色列表只保留确认/手动添加的角色（不改磁盘文件）。

    同时把 locks.locations 的 prompt_en 规范成英文空镜 Prompt：旧项目里
    ref_prompt 可能是中文，界面上的「英文 Prompt」框不能显示中文。
    """
    from app.video.novel_cast import scene_prompt_for_location
    from app.video.prompt_en import has_cjk

    locks = proj.get("locks") or {}
    chars = list(locks.get("characters") or [])
    kept = filter_costume_characters(proj, chars)
    hidden = len(kept) != len(chars)
    locs = []
    locs_changed = False
    for loc in locks.get("locations") or []:
        if isinstance(loc, dict):
            cur = str(loc.get("prompt_en") or "")
            if not cur or has_cjk(cur):
                loc = dict(loc)
                loc["prompt_en"] = scene_prompt_for_location(loc.get("name") or "", loc)
                locs_changed = True
        locs.append(loc)
    if not hidden and not locs_changed:
        return proj
    view = dict(proj)
    view_locks = {k: v for k, v in locks.items() if k != "characters"}
    view_locks["characters"] = kept if hidden else chars
    view_locks["locations"] = locs
    if hidden:
        view_locks["costume_hidden"] = [
            (c.get("name") or "") for c in chars if isinstance(c, dict) and c not in kept
        ]
    view["locks"] = view_locks
    return view


PLACEHOLDER_BG_PROVIDERS = {"placeholder", "flux-first-placeholder", "sdxl-placeholder"}
# 真图 1280x720 一般远大于此；纯色占位 PNG 只有几 KB
PLACEHOLDER_BG_MAX_BYTES = 16000


def bg_asset_info(vroot: Path, rel: str) -> dict:
    """场景 BG 资产体检：读 .meta.json / .txt 侧车，判断是不是"纯色占位图"。

    占位图会显示成一块纯色，UI 必须显式标出来，否则用户以为视觉宪法已冻结。
    """
    info: dict = {"path": rel, "provider": "", "placeholder": False, "bytes": 0, "exists": False}
    if not rel:
        return info
    path = vroot / rel
    info["exists"] = path.is_file()
    if not info["exists"]:
        info["placeholder"] = True
        return info
    try:
        info["bytes"] = path.stat().st_size
    except OSError:
        pass
    meta_path = path.with_suffix(".meta.json")
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            info["provider"] = str(meta.get("provider") or "")
            if meta.get("route"):
                info["route"] = str(meta.get("route"))
        except Exception:
            pass
    if not info["provider"]:
        txt_path = path.with_suffix(".txt")
        if txt_path.is_file():
            try:
                for line in txt_path.read_text(encoding="utf-8").splitlines():
                    if line.startswith("provider="):
                        info["provider"] = line.split("=", 1)[1].strip()
                        break
            except Exception:
                pass
    provider = info["provider"].lower()
    info["placeholder"] = provider in PLACEHOLDER_BG_PROVIDERS or (
        bool(info["bytes"]) and info["bytes"] < PLACEHOLDER_BG_MAX_BYTES
    )
    return info


def scene_asset_summary(locations: list) -> dict:
    """场景入库统计：真实图 / 占位图 / 缺图。"""
    total = len([l for l in locations or [] if isinstance(l, dict)])
    got = placeholder = missing = 0
    for loc in locations or []:
        if not isinstance(loc, dict):
            continue
        rels = [r for r in (loc.get("ref_images_ready") or loc.get("ref_images") or []) if r]
        if not rels:
            missing += 1
            continue
        got += 1
        if loc.get("ref_placeholder"):
            placeholder += 1
    return {
        "total": total,
        "got": got,
        "real": max(0, got - placeholder),
        "placeholder": placeholder,
        "missing": missing,
    }


def _merge_named_items(base: list, incoming: list, *, protect_keys: tuple[str, ...] = ("ref_images",)) -> list[dict]:
    """已有的核心设定优先，incoming 只补缺失字段/追加新名字（不覆盖非空值）。"""
    result: list[dict] = []
    idx: dict[str, dict] = {}
    for item in base or []:
        if not isinstance(item, dict):
            continue
        d = dict(item)
        result.append(d)
        nm = str(d.get("name") or "").strip()
        if nm:
            idx[nm] = d
    for item in incoming or []:
        if not isinstance(item, dict):
            continue
        nm = str(item.get("name") or "").strip()
        if not nm:
            continue
        if nm in idx:
            cur = idx[nm]
            for k, v in item.items():
                if k in protect_keys:
                    continue
                if v not in (None, "", [], {}) and cur.get(k) in (None, "", [], {}):
                    cur[k] = v
        else:
            d = dict(item)
            result.append(d)
            idx[nm] = d
    return result


def _apply_type_metadata(proj: dict, fmt: str, novel: dict | None = None) -> bool:
    """统一项目/视频项目类型字段与来源标记：原生短剧 / 短篇改编 / 长篇改编。"""
    fmt = normalize_format(fmt)
    meta = (novel or {}).get("meta") or {}
    adapted_from = str(
        meta.get("adapted_from") or meta.get("source_novel_id") or proj.get("source_novel_id") or ""
    ).strip()
    before = json.dumps(
        {k: proj.get(k) for k in ("type", "project_type", "derived_project_type", "source", "source_label", "source_format", "source_novel_id", "source_novel_title")},
        ensure_ascii=False,
        sort_keys=True,
    )
    if adapted_from:
        src_fmt = normalize_format(meta.get("source_format") or proj.get("source_format") or FORMAT_SHORT_STORY)
        proj["type"] = FORMAT_SHORT_DRAMA
        proj["project_type"] = FORMAT_SHORT_DRAMA
        proj["derived_project_type"] = FORMAT_SHORT_DRAMA
        proj["source_format"] = src_fmt
        proj["source_novel_id"] = adapted_from
        proj["source_novel_title"] = str(
            meta.get("source_novel_title")
            or meta.get("adapted_from_title")
            or proj.get("source_novel_title")
            or ""
        )
        if src_fmt == FORMAT_SHORT_STORY:
            proj["source"] = "adapted_short_story"
            proj["source_label"] = "短篇改编"
        elif src_fmt == FORMAT_SERIAL:
            proj["source"] = "adapted_serial"
            proj["source_label"] = "长篇改编"
        else:
            proj["source"] = "adapted_short_drama"
            proj["source_label"] = "改编短剧"
    elif fmt == FORMAT_SHORT_DRAMA:
        proj["type"] = FORMAT_SHORT_DRAMA
        proj["project_type"] = FORMAT_SHORT_DRAMA
        proj["derived_project_type"] = FORMAT_SHORT_DRAMA
        proj["source"] = "native_short_drama"
        proj["source_label"] = "原生短剧"
        proj["source_format"] = FORMAT_SHORT_DRAMA
        proj.pop("source_novel_id", None)
        proj.pop("source_novel_title", None)
    else:
        proj["type"] = fmt
        proj["project_type"] = fmt
        proj["derived_project_type"] = fmt
        proj["source"] = "legacy_short_story" if fmt == FORMAT_SHORT_STORY else "serial"
        proj["source_label"] = "短篇（未改编）" if fmt == FORMAT_SHORT_STORY else "长篇"
        proj["source_format"] = fmt
    after = json.dumps(
        {k: proj.get(k) for k in ("type", "project_type", "derived_project_type", "source", "source_label", "source_format", "source_novel_id", "source_novel_title")},
        ensure_ascii=False,
        sort_keys=True,
    )
    return before != after


def _split_text_for_episodes(text: str, n: int) -> list[str]:
    text = str(text or "").strip()
    n = max(1, int(n or 1))
    if n <= 1:
        return [text]
    if not text:
        return ["" for _ in range(n)]
    if len(text) <= n:
        return [text[i] if i < len(text) else "" for i in range(n)]
    parts: list[str] = []
    start = 0
    for i in range(1, n):
        ideal = int(len(text) * i / n)
        window = min(240, max(16, len(text) // (n * 3)))
        pos = ideal
        found = False
        for delta in range(0, window + 1):
            for cand in (ideal + delta, ideal - delta):
                if start < cand < len(text) and text[cand - 1] in "。！？!?\n":
                    pos = cand
                    found = True
                    break
            if found:
                break
        pos = max(start + 1, min(len(text), pos))
        piece = text[start:pos].strip()
        if piece:
            parts.append(piece)
        start = pos
    tail = text[start:].strip()
    if tail:
        parts.append(tail)
    while len(parts) < n:
        parts.append("")
    return parts[:n]


def _source_story_episodes(novel: dict, ep_n: int) -> list[dict]:
    """把原短篇/长篇章节正文切成 ep_n 集改编素材（原项目只读，不改动）。"""
    chapters = [c for c in (novel.get("chapters") or []) if isinstance(c, dict)]
    items: list[tuple[str, str]] = []
    for i, ch in enumerate(chapters, start=1):
        text = str(ch.get("text") or ch.get("draft") or "").strip()
        if text:
            items.append((str(ch.get("title") or f"第{i}章").strip(), text))
    meta = novel.get("meta") or {}
    if not items:
        fallback = str(meta.get("source_text") or meta.get("topic") or meta.get("logline") or meta.get("synopsis") or "").strip()
        if fallback:
            items = [("", fallback)]
    ep_list: list[dict] = []
    if len(items) == ep_n and ep_n > 0:
        for i, (title, text) in enumerate(items, start=1):
            ep_list.append({"index": i, "title": title or f"第{i}集", "text": text})
    else:
        combined = "\n\n".join(f"{t}\n{x}" if t else x for t, x in items).strip()
        chunks = _split_text_for_episodes(combined, ep_n)
        for i, chunk in enumerate(chunks, start=1):
            title = items[0][0] if len(items) == 1 and i == 1 and items[0][0] else f"第{i}集"
            ep_list.append({"index": i, "title": title, "text": chunk})
    for ep in ep_list:
        body = str(ep.get("text") or "").strip()
        ep["summary"] = (body.replace("\n", " ")[:160] if body else f"第{ep['index']}集")
    return ep_list


class VideoPipeline:
    def __init__(self, store: Store, llm_factory: Callable[[str], Any]) -> None:
        self.store = store
        self.llm_factory = llm_factory
        self._locks: dict[str, threading.Lock] = {}
        # Per-novel定妆 jobs: UI stays interactive; only the card shows progress.
        self._cast_lock = threading.Lock()
        self._cast_jobs: dict[str, dict[str, dict[str, Any]]] = {}  # novel_id -> name -> job
        self._cast_queues: dict[str, deque[dict[str, Any]]] = {}
        self._cast_workers: dict[str, threading.Thread] = {}

    def _lock(self, novel_id: str) -> threading.Lock:
        if novel_id not in self._locks:
            self._locks[novel_id] = threading.Lock()
        return self._locks[novel_id]

    def _crew(self) -> crew_mod.CrewLLM:
        return crew_mod.CrewLLM(self.llm_factory)

    def _require_local_model(self) -> None:
        """集解析前强拦截：设置里没有写作模型则直接报错，不走任何硬切兜底。"""
        model = ""
        try:
            llm = self.llm_factory("write")
            model = str(getattr(llm, "model", "") or "").strip()
        except Exception:
            model = ""
        if not model:
            try:
                cfg = self.store.load_settings() or {}
                model = str(cfg.get("model") or "").strip()
            except Exception:
                model = ""
        if not model:
            raise crew_mod.LocalModelUnavailable(crew_mod.NO_LOCAL_MODEL_MSG)

    @staticmethod
    def _require_short_drama_novel(novel: dict, action: str = "该操作") -> str:
        fmt = normalize_format((novel.get("meta") or {}).get("format"))
        if fmt != FORMAT_SHORT_DRAMA:
            label = {FORMAT_SHORT_STORY: "短篇（short_story）", FORMAT_SERIAL: "长篇（serial）"}.get(fmt, fmt)
            raise RuntimeError(
                f"{action}仅适用于短剧（short_drama）项目；当前项目是{label}。"
                "短篇/长篇不能直接当短剧跑分集底稿或视频流水线，请先在书桌点"
                "「将短篇改编为短剧」/「改编为短剧」，创建 derived_project_type=short_drama "
                "的改编项目（原作品完整保留不覆盖）。"
            )
        return fmt

    def _root(self) -> Path:
        return self.store.root

    def status(self, novel_id: str) -> dict:
        if not (self._root() / "novels" / novel_id / "video" / "project.json").exists():
            novel = self.store.load_novel(novel_id)
            fmt = normalize_format((novel.get("meta") or {}).get("format"))
            adapted_from = str((novel.get("meta") or {}).get("adapted_from") or "").strip()
            return {
                "exists": False,
                "eligible": fmt in {FORMAT_SHORT_STORY, FORMAT_SHORT_DRAMA},
                "format": fmt,
                "project_type": fmt,
                "derived_project_type": FORMAT_SHORT_DRAMA if (fmt == FORMAT_SHORT_DRAMA or adapted_from) else fmt,
                "type": FORMAT_SHORT_DRAMA if fmt == FORMAT_SHORT_DRAMA else "",
                "source_label": "",
                "native_video": fmt == FORMAT_SHORT_DRAMA,
                "adaptation_required": fmt != FORMAT_SHORT_DRAMA,
                "progress": None,
            }
        proj = load_project(self._root(), novel_id)
        try:
            _novel_for_type = self.store.load_novel(novel_id)
            _fmt = normalize_format((_novel_for_type.get("meta") or {}).get("format"))
        except Exception:
            _novel_for_type = None
            _fmt = normalize_format(proj.get("type") or FORMAT_SHORT_DRAMA)
        type_changed = _apply_type_metadata(proj, _fmt, _novel_for_type)
        self._ensure_screenplay(proj, save=True, novel_id=novel_id)
        healed = self._heal_ready_status(proj) or type_changed
        if self._heal_inflated_episode_count(proj):
            healed = True
        if self._heal_clip_assets_from_disk(proj, novel_id):
            healed = True
        if proj.get("cover") and not (proj.get("cover_gate") or {}).get("status"):
            proj["cover_gate"] = {
                "status": "pending",
                "path": proj.get("cover"),
                "message": "请确认封面后再导出",
                "notes": "",
            }
            healed = True
        if healed:
            save_project(self._root(), proj)
        try:
            novel = self.store.load_novel(novel_id)
            before = json.dumps(
                [(c.get("name"), c.get("gender"), c.get("hair")) for c in (proj.get("locks") or {}).get("characters") or []],
                ensure_ascii=False,
            )
            self._stabilize_cast_locks(proj, novel)
            after = json.dumps(
                [(c.get("name"), c.get("gender"), c.get("hair")) for c in (proj.get("locks") or {}).get("characters") or []],
                ensure_ascii=False,
            )
            # 故事设定库是唯一真源：把最新库快照镜像到视频项目（供成片阶段读文本卡动态状态）
            _bible = bible_mod.load_bible(novel, proj)
            if (_bible.get("characters") or _bible.get("scenes")) and proj.get("story_bible") != _bible:
                proj["story_bible"] = _bible
                before = "bible_changed"
            if before != after:
                save_project(self._root(), proj)
        except Exception:
            pass
        self._annotate_cast_refs(novel_id, proj)
        sync_workflow(proj)
        return {
            "exists": True,
            "eligible": True,
            "format": _fmt,
            "project_type": proj.get("project_type") or _fmt,
            "derived_project_type": proj.get("derived_project_type") or FORMAT_SHORT_DRAMA,
            "source": proj.get("source") or ("native_short_drama" if _fmt == FORMAT_SHORT_DRAMA else ""),
            "source_label": proj.get("source_label") or ("原生短剧" if _fmt == FORMAT_SHORT_DRAMA else ""),
            "source_novel_id": proj.get("source_novel_id") or "",
            "source_novel_title": proj.get("source_novel_title") or "",
            "native_video": _fmt == FORMAT_SHORT_DRAMA and not proj.get("source_novel_id"),
            "adaptation_required": _fmt != FORMAT_SHORT_DRAMA,
            "project": costume_view_project(proj),
            "progress": progress_snapshot(proj),
            "cast_ref_jobs": self.cast_ref_jobs_snapshot(novel_id),
            "workflow": workflow_status_payload(proj),
            "scene_assets": scene_asset_summary((proj.get("locks") or {}).get("locations") or []),
        }

    def _has_project(self, novel_id: str) -> bool:
        return (self._root() / "novels" / novel_id / "video" / "project.json").exists()

    @staticmethod
    def _bible_summary(bible: dict | None) -> dict:
        b = bible_mod.normalize_story_bible(bible or {})
        chars = b.get("characters") or []
        scenes = b.get("scenes") or []
        return {
            "characters": len(chars),
            "scenes": len(scenes),
            "characters_with_asset": sum(1 for c in chars if bible_mod.card_has_asset(c)),
            "scenes_with_asset": sum(1 for s in scenes if bible_mod.card_has_asset(s)),
            "state_versions": sum(
                len((c.get("dynamic_state") or {}).get("versions") or []) for c in chars + scenes
            ),
            "updated_at": b.get("updated_at") or "",
            "source": b.get("source") or "",
            "last_sync_at": (b.get("sync_meta") or {}).get("last_sync_at") or "",
            "has_bible": bool(chars or scenes),
        }

    def _sync_bible_to_project(self, novel: dict, proj: dict) -> dict:
        """把故事设定库对齐到视频项目：核心设定/锚点/locks 以库为准；不动已有 ref_images。"""
        bible = bible_mod.load_bible(novel, proj)
        if not (bible.get("characters") or bible.get("scenes")):
            return proj
        proj["story_bible"] = bible
        purify = proj.get("purify") or {}
        if purify:
            proj["purify"] = bible_mod.apply_bible_to_purify(purify, bible)
        locks = dict(proj.get("locks") or {})
        if locks:
            if locks.get("characters"):
                cmap = bible_mod.bible_index(bible, "character")
                locks["characters"] = [
                    bible_mod.apply_bible_to_lock(ch, cmap[str(ch.get("name") or "").strip()], kind="character")
                    if str(ch.get("name") or "").strip() in cmap
                    else ch
                    for ch in locks.get("characters") or []
                ]
            if locks.get("locations"):
                smap = bible_mod.bible_index(bible, "scene")
                locks["locations"] = [
                    bible_mod.apply_bible_to_lock(loc, smap[str(loc.get("name") or "").strip()], kind="scene")
                    if str(loc.get("name") or "").strip() in smap
                    else loc
                    for loc in locks.get("locations") or []
                ]
            proj["locks"] = harden_locks(locks)
        return proj

    def _record_bible_asset(self, novel_id: str, kind: str, name: str, *, novel: dict | None = None, proj: dict | None = None, **kw) -> dict:
        """把新生成的定妆图 / 场景图写回故事设定库母版锁（不影响状态版本）。"""
        if novel is None:
            novel = self.store.load_novel(novel_id)
        bible = bible_mod.load_bible(novel, proj)
        if not (bible.get("characters") or bible.get("scenes")):
            return bible
        new_bible, changed = bible_mod.merge_ref_images_into_card(bible, kind=kind, name=name, **kw)
        if changed:
            novel["story_bible"] = new_bible
            self.store.save_novel(novel)
            if proj is not None:
                proj["story_bible"] = new_bible
        return new_bible

    def story_bible_get(self, novel_id: str) -> dict:
        novel = self.store.load_novel(novel_id)
        proj = load_project(self._root(), novel_id) if self._has_project(novel_id) else {}
        bible = bible_mod.load_bible(novel, proj)
        return {"ok": True, "story_bible": bible, "summary": self._bible_summary(bible)}

    def story_bible_save(
        self,
        novel_id: str,
        *,
        story_bible: dict | None = None,
        characters: list[dict] | None = None,
        scenes: list[dict] | None = None,
    ) -> dict:
        """保存故事设定库编辑：已有卡保留 face_id/scene_id/voice_id/ref_images 锁，仅更新文本与锚点。"""
        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            has_proj = self._has_project(novel_id)
            proj = load_project(self._root(), novel_id) if has_proj else {}
            bible = bible_mod.load_bible(novel, proj)
            if isinstance(story_bible, dict):
                incoming = bible_mod.normalize_story_bible(story_bible)
                new_b = bible_mod.normalize_story_bible(bible)
                for kind, key in (("character", "characters"), ("scene", "scenes")):
                    existing_map = bible_mod.bible_index(new_b, kind)
                    for name, inc in bible_mod.bible_index(incoming, kind).items():
                        if name in existing_map:
                            fields = bible_mod.CHAR_ALL_FIELDS if kind == "character" else bible_mod.SCENE_ALL_FIELDS
                            updates = {
                                f: bible_mod.get_field(inc, f)
                                for f in fields
                                if f not in {"face_id", "scene_id", "voice_id"}
                            }
                            new_b = bible_mod.update_card_fields(new_b, kind=kind, name=name, updates=updates)["bible"]
                        else:
                            new_b[key].append(inc)
                bible = new_b
            for kind, cards in (("character", characters), ("scene", scenes)):
                fields = bible_mod.CHAR_ALL_FIELDS if kind == "character" else bible_mod.SCENE_ALL_FIELDS
                for raw in cards or []:
                    if not isinstance(raw, dict):
                        continue
                    nm = str(raw.get("name") or "").strip()
                    if not nm:
                        continue
                    existing = bible_mod.find_card(bible, kind, nm)
                    if existing:
                        updates = {
                            f: raw.get(f)
                            for f in fields
                            if f in raw and f not in {"face_id", "scene_id", "voice_id"}
                        }
                        # 也支持嵌套结构输入（cn / visual_anchor）
                        for f in fields:
                            nested_val = None
                            if f in bible_mod.CHAR_CN_FIELDS or f in bible_mod.SCENE_CN_FIELDS:
                                nested_val = (raw.get("cn") or {}).get(f) if isinstance(raw.get("cn"), dict) else None
                            if f in bible_mod.CHAR_VISUAL_FIELDS or f in bible_mod.SCENE_VISUAL_FIELDS:
                                nested_val = (raw.get("visual_anchor") or {}).get(f) if isinstance(raw.get("visual_anchor"), dict) else None
                            if nested_val is not None and f not in {"face_id", "scene_id", "voice_id"}:
                                updates[f] = nested_val
                        bible = bible_mod.update_card_fields(bible, kind=kind, name=nm, updates=updates)["bible"]
                    else:
                        bible.setdefault("characters" if kind == "character" else "scenes", []).append(
                            bible_mod.normalize_card(raw, kind=kind)
                        )
            bible = bible_mod.normalize_story_bible(bible)
            bible["updated_at"] = bible_mod._now()
            bible["source"] = "manual_edit"
            novel["story_bible"] = bible
            self.store.save_novel(novel)
            if has_proj:
                proj = self._sync_bible_to_project(novel, proj)
                save_project(self._root(), proj)
            return {
                "ok": True,
                "story_bible": bible,
                "summary": self._bible_summary(bible),
            }

    def story_bible_sync(
        self,
        novel_id: str,
        *,
        apply: bool = False,
        resolutions: dict | None = None,
    ) -> dict:
        """校验差异（apply=False）或兼容回填（apply=True，仅补缺失 + 显式确认冲突）。"""
        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            has_proj = self._has_project(novel_id)
            proj = load_project(self._root(), novel_id) if has_proj else {}
            if not apply:
                preview = bible_mod.sync_preview(novel, proj)
                diff = {
                    k: v
                    for k, v in preview.items()
                    if k not in {"story_bible", "merged_bible", "characters_new_cards", "scenes_new_cards", "characters_cards", "scenes_cards", "ok"}
                }
                return {
                    "ok": True,
                    "applied": False,
                    "diff": diff,
                    "story_bible": preview.get("story_bible") or bible_mod.empty_story_bible(),
                    "summary": self._bible_summary(preview.get("story_bible") or {}),
                }
            res = bible_mod.sync_apply(novel, proj, resolutions=resolutions or {})
            novel["story_bible"] = res["story_bible"]
            self.store.save_novel(novel)
            out: dict[str, Any] = {
                "ok": True,
                "applied": True,
                "diff": res["diff"],
                "applied_resolutions": res.get("applied_resolutions") or [],
                "story_bible": res["story_bible"],
                "summary": self._bible_summary(res["story_bible"]),
            }
            if has_proj:
                proj = self._sync_bible_to_project(novel, proj)
                save_project(self._root(), proj)
                out["project"] = costume_view_project(proj)
                try:
                    out["workflow"] = workflow_status_payload(proj)
                except Exception:
                    pass
            return out

    def story_bible_state_version(
        self,
        novel_id: str,
        *,
        kind: str = "character",
        name: str = "",
        action: str = "append",
        version_id: str = "",
        at: str = "",
        label: str = "",
        state: str = "",
        outfit: str = "",
        injury: str = "",
        damage: str = "",
        note: str = "",
        ref_images: list[str] | None = None,
        activate: bool = False,
        **extra: Any,
    ) -> dict:
        """追加/切换动态状态版本（换装/受伤/毁坏），不覆盖基础母版图与 ID。"""
        if kind not in {"character", "scene"}:
            raise ValueError("kind 必须是 character 或 scene")
        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            has_proj = self._has_project(novel_id)
            proj = load_project(self._root(), novel_id) if has_proj else {}
            bible = bible_mod.load_bible(novel, proj)
            if action == "select":
                res = bible_mod.select_state_version(bible, kind=kind, name=name, version_id=version_id)
            else:
                res = bible_mod.append_state_version(
                    bible,
                    kind=kind,
                    name=name,
                    at=at,
                    label=label,
                    state=state,
                    outfit=outfit,
                    injury=injury,
                    damage=damage,
                    note=note,
                    ref_images=ref_images,
                    activate=activate,
                    **extra,
                )
            novel["story_bible"] = res["bible"]
            self.store.save_novel(novel)
            if has_proj:
                proj["story_bible"] = res["bible"]
                save_project(self._root(), proj)
            return {
                "ok": True,
                "card": res["card"],
                "version": res.get("version") or {},
                "story_bible": res["bible"],
                "summary": self._bible_summary(res["bible"]),
            }

    def _ensure_screenplay(self, proj: dict, *, save: bool = False, novel_id: str | None = None) -> dict:
        """Backfill video screenplay from purify when missing (集→场→片)."""
        sp = proj.get("screenplay") or {}
        if sp.get("episodes"):
            return sp
        purify = proj.get("purify") or {}
        if not (purify.get("scenes") or purify.get("beats")):
            return sp
        sp = crew_mod.build_screenplay(
            purify,
            plan=proj.get("episode_plan"),
            ledger=proj.get("episode_ledger"),
        )
        proj["screenplay"] = sp
        if save and novel_id:
            save_project(self._root(), proj)
        return sp

    def _stabilize_cast_locks(self, proj: dict, novel: dict | None = None) -> dict:
        """Re-apply gender/age/hair locks when traits drifted or empty."""
        from app.video.novel_cast import prepare_character_lock

        locks = proj.get("locks") or {}
        chars = list(locks.get("characters") or [])
        if not chars:
            return locks
        render = proj.get("render") or {}
        style_label = render.get("style_label") or (locks.get("style") or {}).get("medium") or "真人"
        aspect = render.get("aspect") or proj.get("aspect") or "16:9"
        changed = False
        _bible = bible_mod.load_bible(novel, proj)
        _cmap = bible_mod.bible_index(_bible, "character")
        for i, ch in enumerate(chars):
            card = _cmap.get(str(ch.get("name") or "").strip())
            if card:
                before_c = json.dumps(ch, ensure_ascii=False, sort_keys=True)
                ch = bible_mod.apply_bible_to_lock(ch, card, kind="character")
                if json.dumps(ch, ensure_ascii=False, sort_keys=True) != before_c:
                    changed = True
            if ch.get("traits_locked") and ch.get("gender") and ch.get("hair") and ch.get("face_id"):
                chars[i] = ch
                continue
            chars[i] = prepare_character_lock(
                ch, novel, style_label=style_label, aspect=aspect, note=ch.get("rework_note") or ""
            )
            changed = True
        if changed:
            locks["characters"] = chars
            proj["locks"] = harden_locks(locks)
        return proj.get("locks") or locks

    def _resolve_shot_bg(
        self, proj: dict, shot: dict, cl: dict | None = None
    ) -> tuple[str, Path | None]:
        """Resolve scene BG relative path + absolute file（库/锁/文件名模糊匹配）。"""
        novel_id = proj.get("novel_id") or ""
        vroot = video_dir(self._root(), novel_id)
        bgs_dir = vroot / "locks" / "bgs"
        rel = (
            (shot.get("bg_image") or "").strip()
            or ((cl or {}).get("assets") or {}).get("bg")
            or ((cl or {}).get("assets") or {}).get("bg_file")
            or ""
        )
        lib = dict(proj.get("bg_library") or {})
        # 用磁盘 BG 补全 library（会议室 → 公司会议室.png）
        if bgs_dir.is_dir():
            for p in sorted(bgs_dir.glob("*.png")):
                stem = p.stem
                k = crew_mod.normalize_bg_key(stem)
                lib.setdefault(k, str(p.relative_to(vroot)))
                lib.setdefault(stem, str(p.relative_to(vroot)))
            proj["bg_library"] = lib
        raw_loc = str(shot.get("bg_key") or shot.get("location") or "").strip()
        key = crew_mod.normalize_bg_key(raw_loc)
        if not rel and key:
            rel = (lib.get(key) or lib.get(raw_loc) or "").strip()
        if not rel and raw_loc:
            # 模糊：location 是「会议室」命中「公司会议室」
            for lk, lv in lib.items():
                if raw_loc in str(lk) or str(lk) in raw_loc or key in str(lk):
                    rel = str(lv).strip()
                    break
        if not rel:
            for loc in (proj.get("locks") or {}).get("locations") or []:
                loc_name = str(loc.get("bg_key") or loc.get("name") or loc.get("id") or "")
                loc_key = crew_mod.normalize_bg_key(loc_name)
                refs = loc.get("ref_images") or []
                if not refs:
                    continue
                if key and (loc_key == key or raw_loc in loc_name or loc_name in raw_loc):
                    rel = str(refs[0])
                    break
                if not key:
                    rel = str(refs[0])
                    break
        if not rel and lib:
            # 最后兜底：库里任一张，避免分镜无场景底
            rel = str(next(iter(lib.values())))
        if not rel:
            return "", None
        path = vroot / rel
        if path.is_file():
            return rel, path
        # 也可能是绝对或仅文件名
        alt = Path(rel)
        if alt.is_file():
            try:
                return str(alt.relative_to(vroot)), alt
            except ValueError:
                return rel, alt
        if bgs_dir.is_dir():
            hit = bgs_dir / Path(rel).name
            if hit.is_file():
                return str(hit.relative_to(vroot)), hit
        return rel, None

    @staticmethod
    def _composite_scene_bg(storyboard: Path, bg_path: Path, *, alpha: float = 0.58) -> bool:
        """【已禁用】alpha 混合会把背景和人物叠成半透明双影/双脸套娃。

        场景背景已经由 Flux Prompt（locked scene environment）与场景 BG 资产
        约束；首帧只保留一种锁脸方式（单人 IP-Adapter / 多人 ReActor），
        这里不再做任何 alpha 合成，直接返回 False（不改写图像）。
        """
        return False

    def _force_cast_refs_on_disk(
        self, proj: dict, shot: dict, *, img, novel_id: str
    ) -> dict:
        """强制 shot.cast 都有定妆图；缺则现画；返回 resolve_cast_refs 结果。"""
        locks = harden_locks(proj.get("locks") or {})
        cast = list(shot.get("cast") or [])
        if not cast:
            # 无名片也绑主角，禁止无脸分镜。
            # 只取 1 个：多取会让「没写 cast 的镜头」被误判成多人同框，
            # 进而触发 ReActor 换脸（多人规则只看 cast 人数）。
            names = [
                c.get("name")
                for c in filter_costume_characters(proj, locks.get("characters") or [])
                if c.get("name")
            ]
            cast = names[:1]
            shot["cast"] = cast
        cast = [
            n
            for n in cast
            if not (
                n == "主角"
                and confirmed_cast_names(proj) is not None
                and "主角" not in (confirmed_cast_names(proj) or set())
            )
        ]
        shot["cast"] = cast
        locks = ensure_all_cast_locked(locks, cast)
        try:
            novel = self.store.load_novel(novel_id)
            locks = self._stabilize_cast_locks(proj, novel)
        except Exception:
            pass
        vroot = video_dir(self._root(), novel_id)
        refs_dir = vroot / "locks" / "refs"
        refs_dir.mkdir(parents=True, exist_ok=True)
        for ch in locks.get("characters") or []:
            name = ch.get("name") or ""
            if name not in cast and not any(name in n or n in name for n in cast):
                continue
            # 校验磁盘上定妆图真实存在
            good = []
            for r in list(ch.get("ref_images") or []):
                p = Path(r) if Path(r).is_absolute() else vroot / r
                if p.is_file() and p.stat().st_size > 800:
                    try:
                        good.append(str(p.relative_to(vroot)))
                    except ValueError:
                        good.append(str(r))
            if good:
                ch["ref_images"] = good
                from app.video.face_weights import REF_ONLY_WEIGHT_DEFAULT, clamp_ref_only

                ch.setdefault("ip_adapter", {})["enabled"] = True
                ch["ip_adapter"]["weight"] = clamp_ref_only(
                    ch.get("ip_adapter", {}).get("weight") or REF_ONLY_WEIGHT_DEFAULT
                )
                ch["ip_adapter"]["ref_only_weight"] = ch["ip_adapter"]["weight"]
                continue
            # 缺图 → 现画定妆
            from app.video.novel_cast import ref_prompt_for_character

            face_id = ch.get("face_id") or f"face_{name or 'char'}"
            safe = "".join(c for c in (name or "char") if c.isalnum() or c in "_-") or "char"
            ref_path = refs_dir / f"{safe}_face.png"
            gender = ch.get("gender") or "男"
            hair = ch.get("hair") or "短发"
            from app.video.prompt_en import english_only, gender_en, visual_en

            img.generate(
                ref_path,
                title=name or safe,
                subtitle=(
                    ref_prompt_for_character(ch)
                    or english_only(
                        f"portrait face reference, {gender_en(gender)} "
                        f"{'woman' if gender_en(gender) == 'female' else 'man'}, "
                        f"hairstyle {visual_en(hair)}, front view"
                    )
                )[:400],
                seed=ch.get("seed") or face_id,
                face_refs=[{"face_id": face_id, "name": name, "ref_images": []}],
                ip_adapter={"enabled": False},
                video_root=vroot,
            )
            ch["ref_images"] = [str(ref_path.relative_to(vroot))]
            from app.video.face_weights import REF_ONLY_WEIGHT_DEFAULT, clamp_ref_only

            ch.setdefault("ip_adapter", {})["enabled"] = True
            ch["ip_adapter"]["weight"] = clamp_ref_only(REF_ONLY_WEIGHT_DEFAULT)
            ch["ip_adapter"]["ref_only_weight"] = ch["ip_adapter"]["weight"]
        try:
            _novel0 = self.store.load_novel(novel_id)
            for _ch in locks.get("characters") or []:
                _nm = str(_ch.get("name") or "").strip()
                _refs = list(_ch.get("ref_images") or [])
                if not _nm or not _refs:
                    continue
                if _nm not in cast and not any(_nm in n or n in _nm for n in cast):
                    continue
                self._record_bible_asset(
                    novel_id,
                    "character",
                    _nm,
                    novel=_novel0,
                    proj=proj,
                    ref_images=_refs,
                    face_id=str(_ch.get("face_id") or ""),
                    fill_visual_if_empty={
                        k: _ch.get(k)
                        for k in ("appearance", "clothing", "description_en", "prompt_en", "ref_prompt")
                    },
                )
        except Exception:
            pass
        locks = harden_locks(locks)
        proj["locks"] = locks
        binding = resolve_cast_refs(shot, locks)
        # 再验磁盘
        missing_disk = []
        for b in list(binding.get("bound") or []):
            ok = False
            for r in b.get("ref_images") or []:
                p = Path(r) if Path(r).is_absolute() else vroot / r
                if p.is_file() and p.stat().st_size > 800:
                    ok = True
                    break
            if not ok:
                missing_disk.append({"name": b.get("name"), "reason": "ref_file_missing"})
        if missing_disk:
            binding.setdefault("missing", []).extend(missing_disk)
            binding["bound"] = [
                b
                for b in (binding.get("bound") or [])
                if not any(m.get("name") == b.get("name") for m in missing_disk)
            ]
        return binding

    def sync_episodes_from_screenplay(self, novel_id: str, *, force: bool = False) -> dict:
        """Rebuild episode/clip shells from screenplay (keeps locks/BG). Used when集列表偏薄."""
        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            proj = load_project(self._root(), novel_id)
            self._ensure_screenplay(proj, save=False)
            self._stabilize_cast_locks(proj, novel)
            sp = proj.get("screenplay") or {}
            shots = crew_mod.shots_from_screenplay(sp) if sp.get("episodes") else []
            if not shots:
                raise RuntimeError("无 screenplay 可同步集列表")
            # attach BG from library / purify scenes
            lib = dict(proj.get("bg_library") or {})
            for loc in (proj.get("locks") or {}).get("locations") or []:
                key = crew_mod.normalize_bg_key(loc.get("bg_key") or loc.get("name"))
                refs = loc.get("ref_images") or []
                if key and refs and key not in lib:
                    lib[key] = str(refs[0])
            proj["bg_library"] = lib
            scenes = list((proj.get("purify") or {}).get("scenes") or [])
            sc_bg = {
                str(s.get("id") or ""): s.get("bg_image") or lib.get(crew_mod.normalize_bg_key(s.get("location")))
                for s in scenes
            }
            for sh in shots:
                sid = str(sh.get("scene_id") or "")
                if not sh.get("bg_image"):
                    sh["bg_image"] = sc_bg.get(sid) or lib.get(crew_mod.normalize_bg_key(sh.get("location"))) or ""
            existing = {int(e.get("index") or 0): e for e in (proj.get("episodes") or [])}
            # 集数以用户目标为准，禁止被章数/散落 shot.episode 抬高
            sp_n = int(sp.get("episode_count") or 0) or len(sp.get("episodes") or [])
            target = int(proj.get("episode_count_target") or 0)
            if target > 0:
                ep_n = max(1, min(crew_mod.MAX_EPISODES, target))
            else:
                ep_n = max(1, min(crew_mod.MAX_EPISODES, int(proj.get("episode_count") or sp_n or 1)))
            proj["episode_count"] = ep_n
            if not target:
                proj["episode_count_target"] = ep_n
            ledger = {int(e.get("index") or 0): e for e in (proj.get("episode_ledger") or [])}
            buckets: dict[int, list[dict]] = {i: [] for i in range(1, ep_n + 1)}
            for sh in shots:
                try:
                    ei = int(sh.get("episode") or 1)
                except (TypeError, ValueError):
                    ei = 1
                ei = min(ep_n, max(1, ei))
                buckets[ei].append(sh)
            episodes = []
            for ei in range(1, ep_n + 1):
                prev = existing.get(ei) or {}
                prev_clips = {c.get("id"): c for c in (prev.get("clips") or [])}
                clips = []
                for sh in buckets.get(ei) or []:
                    cid = sh.get("shot_id") or f"E{ei:02d}_{len(clips)+1:02d}"
                    old = prev_clips.get(cid)
                    if old and not force and (old.get("assets") or {}).get("clip"):
                        # keep rendered clip but refresh shot bg/prompt
                        shot = dict(old.get("shot") or {})
                        shot.update({k: sh.get(k) for k in ("prompt", "dialogue", "visual", "bg_image", "location", "cast", "target_sec") if sh.get(k) is not None})
                        old["shot"] = shot
                        old.setdefault("assets", {})["bg"] = shot.get("bg_image") or old.get("assets", {}).get("bg") or ""
                        clips.append(old)
                        continue
                    clips.append(
                        {
                            "id": cid,
                            "scene_id": sh.get("scene_id") or sh.get("beat_id"),
                            "beat_id": sh.get("beat_id") or sh.get("scene_id"),
                            "shot": sh,
                            "status": "ready",
                            "locked": False,
                            "face_fail_count": 0,
                            "review_fail_count": 0,
                            "assets": {"bg": sh.get("bg_image") or ""},
                            "reviews": {},
                            "rework_feedback": "",
                        }
                    )
                meta = ledger.get(ei) or {}
                episodes.append(
                    {
                        "index": ei,
                        "title": prev.get("title") or meta.get("title") or f"第{ei}集",
                        "goal": prev.get("goal") or meta.get("goal") or "",
                        "target_sec": prev.get("target_sec") or meta.get("target_sec") or proj.get("episode_sec") or 60,
                        "clips": clips,
                        "assemble": prev.get("assemble") or "",
                        "status": prev.get("status") if prev.get("assemble") else "ready",
                        "episode_fail_count": int(prev.get("episode_fail_count") or 0),
                        "reviews": prev.get("reviews") or {},
                    }
                )
            proj["episodes"] = episodes
            if proj.get("status") in {"crew", "queued", "error", "ready", "done"}:
                if proj.get("status") == "crew":
                    proj["status"] = "ready"
                proj["phase"] = "episodes" if proj.get("status") == "ready" else proj.get("phase")
            save_project(self._root(), proj)
            runlog.log(
                f"集列表已同步自剧本：{ep_n} 集 · {sum(len(e['clips']) for e in episodes)} 片 · BG库 {len(lib)}",
                kind="video",
            )
            return proj

    def _annotate_cast_refs(self, novel_id: str, proj: dict) -> None:
        """Mark which character/location lock refs exist on disk (for UI)."""
        vroot = video_dir(self._root(), novel_id)
        locks = proj.get("locks") or {}
        for ch in locks.get("characters") or []:
            ready = [r for r in (ch.get("ref_images") or []) if r and (vroot / r).is_file()]
            ch["ref_ready"] = bool(ready)
            ch["ref_images_ready"] = ready
        for loc in locks.get("locations") or []:
            ready = [r for r in (loc.get("ref_images") or []) if r and (vroot / r).is_file()]
            loc["ref_ready"] = bool(ready)
            loc["ref_images_ready"] = ready
            info = bg_asset_info(vroot, ready[0]) if ready else {}
            if info:
                loc["ref_provider"] = info.get("provider") or ""
                loc["ref_placeholder"] = bool(info.get("placeholder"))
            else:
                loc.pop("ref_provider", None)
                loc.pop("ref_placeholder", None)

    def create_or_open(self, novel_id: str) -> dict:
        novel = self.store.load_novel(novel_id)
        fmt = self._require_short_drama_novel(novel, "视频工作室/视频流水线")
        title = (novel.get("meta") or {}).get("title") or "未命名"
        existed = project_exists(self._root(), novel_id)
        proj = ensure_project(self._root(), novel_id, title=title)
        healed = _apply_type_metadata(proj, fmt, novel)
        if self._heal_ready_status(proj):
            healed = True
        if self._heal_inflated_episode_count(proj):
            healed = True
        if healed:
            save_project(self._root(), proj)
        self._sync_novel_pointer(novel_id, proj)
        return proj

    @staticmethod
    def _sync_episode_count_fields(proj: dict, ep_n: int, *, ep_sec: int | None = None, lock: bool = True) -> None:
        """Write episode count everywhere UI/heal read; optionally lock against auto-heal."""
        ep_n = max(1, min(crew_mod.MAX_EPISODES, int(ep_n)))
        if ep_sec is None:
            ep_sec = int(proj.get("episode_sec") or (proj.get("duration") or {}).get("episode_sec") or 60)
        ep_sec = max(30, min(600, int(ep_sec)))
        total_sec = ep_n * ep_sec
        proj["episode_count"] = ep_n
        proj["episode_count_target"] = ep_n
        proj["episode_sec"] = ep_sec
        if lock:
            proj["episode_count_locked"] = True
        plan = dict(proj.get("episode_plan") or {})
        plan["episode_count"] = ep_n
        plan["episode_sec"] = ep_sec
        plan["total_sec"] = total_sec
        clip_sec = int(plan.get("clip_sec") or 6)
        plan["clips_per_episode"] = max(3, min(20, round(ep_sec / max(4, min(8, clip_sec)))))
        if lock:
            plan["user_locked"] = True
            plan["source"] = plan.get("source") or "user"
        proj["episode_plan"] = plan
        purify = dict(proj.get("purify") or {})
        if purify or lock:
            purify["episode_count_suggest"] = ep_n
            purify["episode_count_target"] = ep_n
            proj["purify"] = purify
        dur = dict(proj.get("duration") or {})
        dur["episode_sec"] = ep_sec
        dur["total_sec"] = total_sec
        sug = dict(dur.get("suggest") or {})
        sug["episode_sec"] = ep_sec
        sug["episode_count"] = ep_n
        sug["total_sec_suggest"] = total_sec
        dur["suggest"] = sug
        proj["duration"] = dur
        sp = dict(proj.get("screenplay") or {})
        if sp:
            sp["episode_count"] = ep_n
            proj["screenplay"] = sp

    @staticmethod
    def _rebuild_episode_shells(proj: dict, ep_n: int, *, strict: bool | None = None) -> None:
        """Ensure episodes[] has exactly 1..ep_n shells when locked/strict; else may keep extras with clips."""
        ep_n = max(1, min(crew_mod.MAX_EPISODES, int(ep_n)))
        if strict is None:
            strict = bool(proj.get("episode_count_locked") or (proj.get("episode_plan") or {}).get("user_locked"))
        existing = {int(e.get("index") or 0): e for e in (proj.get("episodes") or [])}
        outline = proj.get("episode_outline") or (proj.get("purify") or {}).get("episode_outline") or {}
        outline_by = {
            int(e.get("index") or 0): e
            for e in (outline.get("episodes") or [])
            if isinstance(e, dict)
        }
        ledger_by = {
            int(e.get("index") or 0): e
            for e in (proj.get("episode_ledger") or [])
            if isinstance(e, dict)
        }
        episodes = []
        for i in range(1, ep_n + 1):
            prev = existing.get(i) or {}
            o = outline_by.get(i) or {}
            lg = ledger_by.get(i) or {}
            title = o.get("title") or lg.get("title") or prev.get("title") or f"第{i}集"
            episodes.append(
                {
                    **prev,
                    "index": i,
                    "title": title,
                    "summary": o.get("summary") or prev.get("summary") or lg.get("summary") or "",
                    "goal": o.get("core_conflict") or lg.get("goal") or prev.get("goal") or "",
                    "hook": o.get("hook") or lg.get("hook") or prev.get("hook") or "",
                    "target_sec": int(o.get("target_sec") or lg.get("target_sec") or prev.get("target_sec") or proj.get("episode_sec") or 60),
                    "chapters": list(o.get("chapters") or lg.get("chapters") or prev.get("chapters") or []),
                    "source_text": o.get("source_text") if o.get("source_text") is not None else prev.get("source_text") or "",
                    "source_char_count": int(o.get("source_char_count") or prev.get("source_char_count") or 0),
                    "clips": list(prev.get("clips") or []),
                    "status": prev.get("status") or ("ready" if prev.get("clips") else "planned"),
                    "assemble": prev.get("assemble") or "",
                }
            )
        if not strict:
            for idx, ep in existing.items():
                if idx > ep_n and (ep.get("clips") or []):
                    episodes.append(ep)
        episodes.sort(key=lambda e: int(e.get("index") or 0))
        proj["episodes"] = episodes
        # 锁定时 screenplay.episodes 也裁到 ep_n，避免 UI 从剧本侧读出多一集
        sp = dict(proj.get("screenplay") or {})
        if strict and sp:
            sp_eps = list(sp.get("episodes") or [])
            if sp_eps:
                sp["episodes"] = [e for e in sp_eps if 1 <= int(e.get("index") or 0) <= ep_n][:ep_n]
            sp["episode_count"] = ep_n
            proj["screenplay"] = sp

    @staticmethod
    def _heal_inflated_episode_count(proj: dict) -> bool:
        """Only align shells to locked/target count. Never shrink a user-locked plan."""
        eps = list(proj.get("episodes") or [])
        plan = dict(proj.get("episode_plan") or {})
        locked = bool(proj.get("episode_count_locked") or plan.get("user_locked"))
        locked_n = int(proj.get("episode_count_target") or plan.get("episode_count") or 0)
        # 用户锁定：只把列表张数对齐到锁定值（可补空壳），禁止偷偷改成有片数
        if locked and locked_n > 0:
            locked_n = max(1, min(crew_mod.MAX_EPISODES, locked_n))
            if len(eps) != locked_n:
                VideoPipeline._rebuild_episode_shells(proj, locked_n, strict=True)
                return True
            return False
        # 未锁定且无壳列表：不强行改 target（等用户保存规划）
        if not eps:
            return False
        return False

    @staticmethod
    def _heal_ready_status(proj: dict) -> bool:
        """If crew/confirm was interrupted but episode shells already exist → ready/queued."""
        st = proj.get("status") or ""
        eps = proj.get("episodes") or []
        clip_n = sum(len(e.get("clips") or []) for e in eps)
        if st != "crew" or clip_n <= 0:
            return False
        q = proj.get("queue") or []
        if q:
            proj["status"] = "queued"
            proj["phase"] = "queue"
        else:
            proj["status"] = "ready"
            proj["phase"] = "episodes"
            for e in eps:
                if not e.get("assemble") and e.get("status") in {None, "", "queued", "generating", "crew"}:
                    e["status"] = "ready"
        return True

    def _heal_clip_assets_from_disk(self, proj: dict, novel_id: str) -> bool:
        """磁盘资产 → project status/assets 同步（避免步骤条勾完但 0/N、队列仍 render）。"""
        root = video_dir(self._root(), novel_id)
        rank = {
            "": 0,
            "planned": 0,
            "ready": 1,
            "requeued": 1,
            "storyboarded": 2,
            "voiced": 3,
            "tts_approved": 3,
            "rendered": 4,
            "approved": 5,
            "assembled": 6,
            "done": 6,
        }
        changed = False
        for ep in proj.get("episodes") or []:
            epi = int(ep.get("index") or 0)
            if epi <= 0:
                continue
            filmed = 0
            clips = ep.get("clips") or []
            for cl in clips:
                cid = str(cl.get("id") or "")
                if not cid:
                    continue
                folder = clip_dir(self._root(), novel_id, epi, cid)
                assets = cl.setdefault("assets", {})
                st = str(cl.get("status") or "")
                # 暂停/驳回态不自动升级，避免掩盖人工闸
                paused = st in {
                    "face_paused",
                    "review_paused",
                    "image_rejected",
                    "tts_rejected",
                    "clip_rejected",
                    "episode_paused",
                }

                sb = folder / "storyboard.png"
                if sb.is_file():
                    rel = str(sb.relative_to(root))
                    if assets.get("storyboard") != rel:
                        assets["storyboard"] = rel
                        changed = True
                    if not paused and rank.get(st, 0) < rank["storyboarded"]:
                        cl["status"] = "storyboarded"
                        st = "storyboarded"
                        changed = True

                voice = folder / "voice.wav"
                if voice.is_file() and voice.stat().st_size > 44:
                    rel_v = str(voice.relative_to(root))
                    if assets.get("tts") != rel_v:
                        assets["tts"] = rel_v
                        changed = True
                    if not paused and rank.get(st, 0) < rank["tts_approved"]:
                        cl["status"] = "tts_approved"
                        st = "tts_approved"
                        changed = True

                mp4 = folder / "clip.mp4"
                if mp4.is_file() and mp4.stat().st_size > 1024:
                    rel = str(mp4.relative_to(root))
                    if assets.get("clip") != rel:
                        assets["clip"] = rel
                        changed = True
                    filmed += 1
                    # 磁盘已有真成片 → 之前的失败记录是过期噪音，清掉它
                    # （否则界面永远挂着一个红条「渲染失败」）
                    fails = proj.get("queue_failures") or []
                    keep = [
                        f
                        for f in fails
                        if not (int(f.get("ep") or 0) == epi and str(f.get("clip")) == cid)
                    ]
                    if len(keep) != len(fails):
                        proj["queue_failures"] = keep
                        cl.pop("render_error", None)
                        changed = True
                    if not paused and rank.get(st, 0) < rank["rendered"]:
                        cl["status"] = "rendered"
                        st = "rendered"
                        changed = True
                elif assets.get("clip"):
                    # 状态写了成片但磁盘无 MP4 → 清掉，避免假成片
                    assets.pop("clip", None)
                    assets.pop("render_meta", None)
                    if st in {"rendered", "approved", "assembled", "done"} and not paused:
                        cl["status"] = "storyboarded" if (folder / "storyboard.png").is_file() else "ready"
                        changed = True
                    changed = True

                bg = folder / "bg.png"
                if bg.is_file():
                    rel_bg = str(bg.relative_to(root))
                    if assets.get("bg_file") != rel_bg:
                        assets["bg_file"] = rel_bg
                        changed = True

            # 合集：仅当本集片全部有成片时才挂回（旧 episode.mp4 不致误勾「通过」）
            ep_mp4 = root / "episodes" / f"E{epi:02d}" / "episode.mp4"
            if (
                ep_mp4.is_file()
                and ep_mp4.stat().st_size > 1024
                and clips
                and filmed >= len(clips)
            ):
                rel_ep = str(ep_mp4.relative_to(root))
                if ep.get("assemble") != rel_ep:
                    ep["assemble"] = rel_ep
                    changed = True
                if ep.get("status") in {None, "", "ready", "planned", "queued", "generating"}:
                    ep["status"] = "assembled"
                    changed = True
            elif ep.get("assemble") and not (root / str(ep.get("assemble"))).is_file():
                ep["assemble"] = ""
                changed = True
        return changed

    def _sync_novel_pointer(self, novel_id: str, proj: dict) -> None:
        novel = self.store.load_novel(novel_id)
        meta = dict(novel.get("meta") or {})
        meta["video"] = {
            "has_project": True,
            "cover": proj.get("cover") or "",
            "status": proj.get("status"),
            "updated_at": proj.get("updated_at"),
            "episodes": len(proj.get("episodes") or []),
            "clips_done": progress_snapshot(proj).get("clips_done"),
        }
        novel["meta"] = meta
        self.store.save_novel(novel)


    # ---- workflow stages: 分析小说 → 提纯 → 人物 → 场景 → 分析集 → 生成图片 ----

    def analyze_novel(self, novel_id: str, *, force: bool = False) -> dict:
        """Step 1: 分析小说 — extract cast / locations / logline before purify."""
        from app.video.novel_cast import prepare_character_lock
        from app.video.workflow import mark_completed, sync_workflow

        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            proj = self.create_or_open(novel_id)
            sync_workflow(proj)
            existing = proj.get("novel_analysis") or {}
            if existing.get("done") and not force:
                mark_completed(proj, "analyze_novel")
                save_project(self._root(), proj)
                return {
                    "ok": True,
                    "skipped": True,
                    "novel_analysis": existing,
                    "workflow": workflow_status_payload(proj),
                    "project": costume_view_project(proj),
                }
            runlog.bind(novel_id)
            self._set_run(
                novel_id,
                status="running",
                step="analyze_novel",
                message="分析小说：人物 / 场景 / 主线",
                progress=3,
            )
            meta = novel.get("meta") or {}
            memory = novel.get("memory") or {}
            chars_src = list(memory.get("characters") or [])
            if not chars_src:
                # fall back to architecture / short_story blobs
                for key in ("architecture", "short_story", "setting"):
                    blob = novel.get(key) or meta.get(key) or {}
                    if isinstance(blob, dict) and blob.get("characters"):
                        chars_src = list(blob.get("characters") or [])
                        break
            characters = []
            for raw in chars_src:
                if isinstance(raw, str):
                    ch = {"name": raw.strip()}
                elif isinstance(raw, dict):
                    ch = dict(raw)
                else:
                    continue
                if not (ch.get("name") or "").strip():
                    continue
                ch = prepare_character_lock(
                    ch,
                    novel,
                    style_label=(proj.get("render") or {}).get("style_label") or "真人",
                    aspect=proj.get("aspect") or "16:9",
                )
                characters.append(
                    {
                        "name": ch.get("name"),
                        "role": ch.get("role") or "",
                        "gender": ch.get("gender") or "",
                        "appearance": ch.get("appearance") or ch.get("look") or "",
                        "identity": ch.get("identity") or "",
                        "face_id": ch.get("face_id") or f"face_{ch.get('name')}",
                    }
                )
            # locations from memory or chapter heuristics
            locations = []
            for loc in memory.get("locations") or memory.get("places") or []:
                if isinstance(loc, str) and loc.strip():
                    locations.append({"name": loc.strip()})
                elif isinstance(loc, dict) and (loc.get("name") or "").strip():
                    locations.append({"name": str(loc.get("name")).strip(), "note": loc.get("note") or ""})
            # LLM enrich when possible
            summary = {
                "title": proj.get("title") or meta.get("title") or novel_id,
                "format": meta.get("format") or "",
                "logline": meta.get("logline") or meta.get("synopsis") or "",
                "theme": meta.get("theme") or "",
            }
            try:
                crew = self._crew()
                brief = {
                    "title": summary["title"],
                    "characters": characters[:16],
                    "locations": locations[:16],
                    "meta": {k: meta.get(k) for k in ("format", "genre", "tone", "logline", "synopsis") if meta.get(k)},
                }
                # chapters sample
                chapters = novel.get("chapters") or []
                sample = []
                for chp in chapters[:4]:
                    sample.append(
                        {
                            "n": chp.get("number") or chp.get("n"),
                            "title": chp.get("title") or "",
                            "text": str(chp.get("text") or "")[:800],
                        }
                    )
                prompt = (
                    "你是网文改编短剧的前期分析。根据小说信息提炼：主角/配角名单、关键场景、一句话主线、情绪基调。\n"
                    "硬性：先分析小说，不要写分镜，不要提纯场次表。\n"
                    f"输入：{json.dumps({'brief': brief, 'chapters': sample}, ensure_ascii=False)[:6000]}\n"
                    "输出 JSON："
                    '{"logline":"","tone":"","protagonist":"","characters":[{"name":"","role":"","appearance":""}],'
                    '"locations":[{"name":"","note":""}],"notes":""}'
                )
                data = crew.ask_json(prompt, temperature=0.3, agent="script_extractor") or {}
                if isinstance(data, dict):
                    if data.get("logline"):
                        summary["logline"] = str(data.get("logline"))
                    if data.get("tone"):
                        summary["tone"] = str(data.get("tone"))
                    if data.get("protagonist"):
                        summary["protagonist"] = str(data.get("protagonist"))
                    if isinstance(data.get("characters"), list) and data["characters"]:
                        merged = {c["name"]: c for c in characters if c.get("name")}
                        for c in data["characters"]:
                            if not isinstance(c, dict) or not c.get("name"):
                                continue
                            name = str(c["name"]).strip()
                            prev = merged.get(name) or {"name": name}
                            prev.update({k: c.get(k) for k in ("role", "appearance", "identity", "gender") if c.get(k)})
                            merged[name] = prev
                        characters = list(merged.values())
                    if isinstance(data.get("locations"), list) and data["locations"]:
                        by = {l["name"]: l for l in locations if l.get("name")}
                        for loc in data["locations"]:
                            if isinstance(loc, dict) and loc.get("name"):
                                by[str(loc["name"]).strip()] = {
                                    "name": str(loc["name"]).strip(),
                                    "note": loc.get("note") or "",
                                }
                            elif isinstance(loc, str) and loc.strip():
                                by[loc.strip()] = {"name": loc.strip()}
                        locations = list(by.values())
                    if data.get("notes"):
                        summary["notes"] = str(data.get("notes"))
            except Exception as exc:
                runlog.log(f"分析小说 LLM 弱化：{exc}", kind="video")
            if not characters:
                characters = [{"name": "主角", "role": "男主/女主", "face_id": "face_主角"}]
            analysis = {
                "done": True,
                "summary": summary,
                "characters": characters,
                "locations": locations,
                "updated_at": __import__("datetime").datetime.now(
                    __import__("datetime").timezone.utc
                ).isoformat(timespec="seconds"),
            }
            proj["novel_analysis"] = analysis
            # seed lock stubs (text only, no images)
            locks = dict(proj.get("locks") or {})
            if not locks.get("characters"):
                locks["characters"] = [
                    {
                        "name": c.get("name"),
                        "role": c.get("role") or "",
                        "gender": c.get("gender") or "",
                        "appearance": c.get("appearance") or "",
                        "face_id": c.get("face_id") or f"face_{c.get('name')}",
                        "ref_images": [],
                    }
                    for c in characters
                ]
            if locations and not locks.get("locations"):
                locks["locations"] = [
                    {"id": f"L{i+1}", "name": loc.get("name"), "note": loc.get("note") or "", "ref_images": []}
                    for i, loc in enumerate(locations)
                ]
            proj["locks"] = harden_locks(locks) if locks.get("characters") else locks
            mark_completed(proj, "analyze_novel")
            proj["status"] = proj.get("status") or "new"
            if proj.get("status") == "new":
                proj["status"] = "analyzed"
            save_project(self._root(), proj)
            runlog.log(
                f"分析小说完成：人物 {len(characters)} · 场景 {len(locations)} · {str(summary.get('logline') or '')[:60]}",
                kind="video",
            )
            self._set_run(
                novel_id,
                status="idle",
                step="analyze_novel_done",
                message=f"分析完成 · 人物{len(characters)} · 下一步提纯",
                progress=8,
            )
            return {
                "ok": True,
                "novel_analysis": analysis,
                "workflow": workflow_status_payload(proj),
                "project": costume_view_project(proj),
            }

    def _after_purify_confirmed(self, novel_id: str) -> dict:
        """After human confirms purify: build character lock stubs only (no images / no episodes pack)."""
        from app.video.novel_cast import prepare_character_lock
        from app.video.workflow import mark_completed

        novel = self.store.load_novel(novel_id)
        proj = load_project(self._root(), novel_id)
        render = proj.get("render") or {}
        purify = crew_mod.normalize_purify_scenes(proj.get("purify") or {})
        bible = bible_mod.load_bible(novel, proj)
        if bible.get("characters") or bible.get("scenes"):
            purify = bible_mod.apply_bible_to_purify(purify, bible)
            proj["story_bible"] = bible
        proj["purify"] = purify
        analysis = proj.get("novel_analysis") or {}
        # 提纯第二步产出的主要角色优先
        purify_chars = list(purify.get("characters") or [])
        runlog.log("提纯已确认 → 准备人物锁（不出图，不建集）", kind="video")
        try:
            locks = harden_locks(
                crew_mod.build_locks(self._crew(), novel, purify, render=render)
            )
        except Exception as exc:
            runlog.log(f"build_locks 弱化：{exc}", kind="video")
            locks = harden_locks(dict(proj.get("locks") or {}))
        # merge analysis characters
        by_name = {c.get("name"): c for c in (locks.get("characters") or []) if c.get("name")}
        for c in purify_chars:
            name = (c.get("name") or "").strip()
            if not name:
                continue
            cur = dict(by_name.get(name) or {"name": name, "ref_images": []})
            for k, v in c.items():
                if v and k not in {"ref_images"}:
                    cur[k] = v
            cur.setdefault("face_id", f"face_{name}")
            card = bible_mod.find_card(bible, "character", name)
            if card:
                cur = bible_mod.apply_bible_to_lock(cur, card, kind="character")
            by_name[name] = cur
        for c in analysis.get("characters") or []:
            name = (c.get("name") or "").strip()
            if not name:
                continue
            if name not in by_name:
                by_name[name] = {
                    "name": name,
                    "role": c.get("role") or "",
                    "gender": c.get("gender") or "",
                    "appearance": c.get("appearance") or "",
                    "face_id": c.get("face_id") or f"face_{name}",
                    "ref_images": [],
                }
        style_label = render.get("style_label") or "真人"
        aspect = render.get("aspect") or proj.get("aspect") or "16:9"
        chars = []
        for ch in by_name.values():
            ch = prepare_character_lock(ch, novel, style_label=style_label, aspect=aspect)
            ch.setdefault("ref_images", [])
            chars.append(ch)
        locks["characters"] = chars
        confirmed = confirmed_cast_names({**proj, "locks": locks, "setting_confirmed": True})
        if confirmed is not None:
            locks["characters"] = [
                c for c in chars if (c.get("name") or "").strip() in confirmed
                or c.get("manual") or c.get("source") == "manual"
            ]
        # seed locations from purify + analysis (no images yet)
        loc_names = []
        for loc in purify.get("locations") or []:
            n = (loc.get("name") if isinstance(loc, dict) else str(loc or "")).strip()
            if n:
                loc_names.append(n)
        for sc in purify.get("scenes") or purify.get("beats") or []:
            n = (sc.get("location") or sc.get("bg_key") or "").strip()
            if n:
                loc_names.append(n)
        for loc in analysis.get("locations") or []:
            n = (loc.get("name") if isinstance(loc, dict) else str(loc or "")).strip()
            if n:
                loc_names.append(n)
        from app.video.novel_cast import scene_prompt_for_location

        loc_detail = {
            str(loc.get("name")).strip(): loc
            for loc in (purify.get("locations") or [])
            if isinstance(loc, dict) and (loc.get("name") or "").strip()
        }
        existing_locs = {
            (l.get("name") or ""): l for l in (locks.get("locations") or []) if l.get("name")
        }
        names = list(dict.fromkeys(loc_names))
        for name in names:
            prev = dict(existing_locs.get(name) or {})
            detail = dict(loc_detail.get(name) or {})
            merged = {
                "id": prev.get("id") or f"L{len(existing_locs) + 1}",
                "name": name,
                "bg_key": prev.get("bg_key") or crew_mod.normalize_bg_key(name),
                "ref_images": list(prev.get("ref_images") or []),
            }
            # 场景中文空镜描述 / 光影 / 时间 / 英文空镜 Prompt（确认闸里可改）
            for key in ("visual", "lighting", "time_of_day", "prompt_en", "ref_prompt"):
                val = detail.get(key)
                if val:
                    merged[key] = val
            if not merged.get("visual") and prev.get("visual"):
                merged["visual"] = prev["visual"]
            card = bible_mod.find_card(bible, "scene", name)
            if card:
                merged = bible_mod.apply_bible_to_lock(merged, card, kind="scene")
            merged["ref_prompt"] = scene_prompt_for_location(name, merged)
            if not str(merged.get("prompt_en") or "").strip():
                merged["prompt_en"] = merged["ref_prompt"]
            existing_locs[name] = merged
        # locks 里已有、但本次大纲没列到的场景：保留并补齐空镜骨架
        for name, loc in existing_locs.items():
            if name in names:
                continue
            card = bible_mod.find_card(bible, "scene", name)
            if card:
                loc = bible_mod.apply_bible_to_lock(loc, card, kind="scene")
                existing_locs[name] = loc
            if not str(loc.get("prompt_en") or "").strip():
                loc["prompt_en"] = scene_prompt_for_location(name, loc)
            loc["ref_prompt"] = scene_prompt_for_location(name, loc)
        locks["locations"] = list(existing_locs.values())
        proj["locks"] = harden_locks(locks)
        mark_completed(proj, "purify")
        # purify done → current stage is cast_characters
        proj["status"] = "crew"
        proj["phase"] = "cast_characters"
        save_project(self._root(), proj)
        self._sync_novel_pointer(novel_id, proj)
        self._set_run(
            novel_id,
            status="idle",
            step="cast_characters",
            message="提纯完成 · 请生成主角与人物定妆图",
            progress=28,
        )
        runlog.log(
            f"人物锁就绪（未出图）：{len(chars)} 人 · 场景名 {len(locks.get('locations') or [])} · 下一步生成人物",
            kind="video",
        )
        return proj

    def generate_scene_refs(self, novel_id: str, *, force: bool = False, only: list[str] | None = None) -> dict:
        """Step 4: 场景参考图 — location BG plates. Requires cast_characters done.

        only=["场景名"] 时只重绘这些场景（单卡「重绘」按钮），其它已有 BG 复用。
        """
        from app.video.render_spec import compose_image_prompt
        from app.video.novel_cast import scene_prompt_for_location
        from app.video.workflow import mark_completed, require_completed, require_stage

        only_names = [str(n).strip() for n in (only or []) if str(n).strip()]
        only_set = set(only_names)
        only_keys = {crew_mod.normalize_bg_key(n) for n in only_names}
        require_stage(load_project(self._root(), novel_id), "scene_refs")
        # cast must be completed
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            require_completed(proj, "cast_characters")
            novel = self.store.load_novel(novel_id)
            render = proj.get("render") or {}
            purify = crew_mod.normalize_purify_scenes(proj.get("purify") or {})
            locks = harden_locks(dict(proj.get("locks") or {}))
            bible = bible_mod.load_bible(novel, proj)
            if bible.get("scenes"):
                # 场景入库：以故事设定库的场景卡英文锚点为准
                purify = bible_mod.apply_bible_to_purify(purify, bible)
                _smap = bible_mod.bible_index(bible, "scene")
                for _loc in list(locks.get("locations") or []):
                    _card = _smap.get(str(_loc.get("name") or "").strip())
                    if _card:
                        _upd = bible_mod.apply_bible_to_lock(_loc, _card, kind="scene")
                        _loc.clear()
                        _loc.update(_upd)
                proj["story_bible"] = bible
            aspect = render.get("aspect") or proj.get("aspect") or "16:9"
            vroot = video_dir(self._root(), novel_id)
            bg_dir = vroot / "locks" / "bgs"
            bg_dir.mkdir(parents=True, exist_ok=True)
            img, _, _ = get_providers(proj.get("providers"))
            self._set_run(
                novel_id,
                status="running",
                step="scene_refs",
                message="生成场景参考图…",
                progress=35,
            )
            scene_locs = []
            for sc in purify.get("scenes") or purify.get("beats") or []:
                loc_name = (sc.get("location") or sc.get("bg_key") or "").strip()
                if loc_name:
                    scene_locs.append(loc_name)
            for loc in list(locks.get("locations") or []):
                if loc.get("name"):
                    scene_locs.append(str(loc.get("name")))
            for loc in (proj.get("novel_analysis") or {}).get("locations") or []:
                n = (loc.get("name") if isinstance(loc, dict) else str(loc or "")).strip()
                if n:
                    scene_locs.append(n)
            by_loc_name = {(l.get("name") or l.get("id") or ""): l for l in (locks.get("locations") or [])}
            purify_locs = {
                str(l.get("name")).strip(): l
                for l in (purify.get("locations") or [])
                if isinstance(l, dict) and (l.get("name") or "").strip()
            }
            bg_index = dict(proj.get("bg_library") or {})
            generated = []
            reused = []
            if only_set:
                scene_locs = [n for n in scene_locs if n in only_set or crew_mod.normalize_bg_key(n) in only_keys]
            for loc_name in dict.fromkeys(scene_locs):
                key = crew_mod.normalize_bg_key(loc_name)
                path = bg_dir / f"{key}.png"
                rel = str(path.relative_to(vroot))
                force_this = force or key in only_keys
                if path.is_file() and not force_this:
                    bg_index[key] = rel
                    reused.append(loc_name)
                else:
                    # 精简顺序：purify 的中文空镜 + locks 的可编辑英文 Prompt（后者优先）
                    existing = dict(purify_locs.get(loc_name) or {})
                    existing.update(
                        {k: v for k, v in (by_loc_name.get(loc_name) or {}).items() if v not in (None, "", [])}
                    )
                    loc_prompt = scene_prompt_for_location(loc_name, existing)
                    img.generate(
                        path,
                        title=loc_name,
                        subtitle=compose_image_prompt(
                            loc_prompt,
                            style=render.get("style"),
                            aspect=aspect,
                            video_kind=render.get("video_kind"),
                        ),
                        seed=f"bg::{key}",
                        video_root=vroot,
                    )
                    bg_index[key] = rel
                    generated.append(loc_name)
                    runlog.log(f"🏞 场景BG：{loc_name} → {rel}", kind="video")
                info = bg_asset_info(vroot, rel)
                if loc_name in by_loc_name:
                    by_loc_name[loc_name]["ref_images"] = [rel]
                    by_loc_name[loc_name]["bg_key"] = key
                    by_loc_name[loc_name]["ref_provider"] = info.get("provider") or ""
                    by_loc_name[loc_name]["ref_placeholder"] = bool(info.get("placeholder"))
                else:
                    entry = {
                        "id": f"L{len(locks.get('locations') or []) + 1}",
                        "name": loc_name,
                        "bg_key": key,
                        "ref_images": [rel],
                        "ref_provider": info.get("provider") or "",
                        "ref_placeholder": bool(info.get("placeholder")),
                        "prompt_en": str((purify_locs.get(loc_name) or {}).get("prompt_en") or "").strip(),
                    }
                    for k in ("visual", "lighting", "time_of_day"):
                        v = (purify_locs.get(loc_name) or {}).get(k)
                        if v:
                            entry[k] = v
                    if not entry["prompt_en"]:
                        entry["prompt_en"] = scene_prompt_for_location(loc_name, entry)
                    entry["ref_prompt"] = scene_prompt_for_location(loc_name, entry)
                    locks.setdefault("locations", []).append(entry)
                    by_loc_name[loc_name] = locks["locations"][-1]
            for sc in purify.get("scenes") or []:
                key = crew_mod.normalize_bg_key(sc.get("bg_key") or sc.get("location"))
                if key in bg_index:
                    sc["bg_image"] = bg_index[key]
            proj["bg_library"] = bg_index
            proj["locks"] = harden_locks(locks)
            proj["purify"] = purify
            if proj["locks"].get("locations"):
                _bible = bible_mod.load_bible(novel, proj)
                _smap = bible_mod.bible_index(_bible, "scene")
                for _loc in proj["locks"]["locations"]:
                    _nm = str(_loc.get("name") or "").strip()
                    if _nm not in _smap:
                        continue
                    _refs = list(_loc.get("ref_images") or [])
                    if not _refs:
                        continue
                    self._record_bible_asset(
                        novel_id,
                        "scene",
                        _nm,
                        novel=novel,
                        proj=proj,
                        ref_images=_refs,
                        scene_id=str(_loc.get("scene_id") or _loc.get("scene_key") or ""),
                        bg_key=str(_loc.get("bg_key") or crew_mod.normalize_bg_key(_nm)),
                        ref_provider=str(_loc.get("ref_provider") or ""),
                        ref_placeholder=bool(_loc.get("ref_placeholder")),
                        fill_visual_if_empty={k: _loc.get(k) for k in ("visual", "lighting", "time_of_day", "prompt_en", "ref_prompt")},
                    )
            self._annotate_cast_refs(novel_id, proj)
            mark_completed(proj, "scene_refs")
            proj["phase"] = "episode_parse"
            save_project(self._root(), proj)
            assets = scene_asset_summary((proj.get("locks") or {}).get("locations") or [])
            warn = f" · ⚠ 占位图{assets['placeholder']}" if assets.get("placeholder") else ""
            self._set_run(
                novel_id,
                status="idle",
                step="scene_refs_done",
                message=f"场景参考图完成 · 新{len(generated)} · 复用{len(reused)}{warn} · 下一步集解析",
                progress=42,
            )
            return {
                "ok": True,
                "generated": generated,
                "reused": reused,
                "bg_library": bg_index,
                "scene_assets": assets,
                "workflow": workflow_status_payload(proj),
                "project": costume_view_project(proj),
            }

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    def adapt_to_short_drama(
        self,
        novel_id: str,
        *,
        episode_count: int | None = None,
        episode_sec: int | None = None,
        title: str = "",
    ) -> dict:
        """显式改编：short_story / serial → 新的 short_drama 项目。

        - 不修改原项目（原短篇/长篇完整保留）；
        - 新项目 format=short_drama、derived_project_type=short_drama，标记来源（source=adapted_* / source_label）；
        - 继承源项目故事设定库中的 face_id / voice_id / scene_id / ref_images（不丢锁）；
        - 改编从「集解析 → 逐场剧本确认 → 定妆 → 切片」开始，不写小说正文。
        """
        from app.video import short_drama_seed as sd

        with self._lock(novel_id):
            src = self.store.load_novel(novel_id)
            src_meta = dict(src.get("meta") or {})
            src_fmt = normalize_format(src_meta.get("format"))
            if src_fmt == FORMAT_SHORT_DRAMA:
                raise RuntimeError("这已经是短剧（short_drama）项目，无需改编；请直接进入视频流水线。")
            src_title = str(src_meta.get("title") or "未命名").strip()
            src_chapters = [c for c in (src.get("chapters") or []) if isinstance(c, dict)]
            default_ep = len(src_chapters) if len(src_chapters) >= 2 else 4
            ep_n = int(episode_count or default_ep or 4)
            ep_n = max(1, min(crew_mod.MAX_EPISODES, ep_n))
            ep_sec = max(30, min(600, int(episode_sec or sd.DEFAULT_EPISODE_SEC)))
            ep_material = _source_story_episodes(src, ep_n)

            src_proj = None
            if self._has_project(novel_id):
                try:
                    src_proj = load_project(self._root(), novel_id)
                except Exception:
                    src_proj = None
            src_sb = src.get("story_bible") if isinstance(src.get("story_bible"), dict) else {}
            src_chars: list[dict] = []
            src_locs: list[dict] = []
            seen_c: set[str] = set()
            seen_l: set[str] = set()

            def _add_char(raw: Any, default_role: str = "") -> None:
                if isinstance(raw, str):
                    raw = {"name": raw}
                if not isinstance(raw, dict):
                    return
                nm = str(raw.get("name") or "").strip()
                if not nm or nm in seen_c:
                    return
                seen_c.add(nm)
                _asset = raw.get("asset_lock") if isinstance(raw.get("asset_lock"), dict) else {}
                _voice = raw.get("voice_lock") if isinstance(raw.get("voice_lock"), dict) else {}
                src_chars.append(
                    {
                        "name": nm,
                        "role": raw.get("role") or default_role or "角色",
                        "gender": raw.get("gender") or "",
                        "age_range": raw.get("age_range") or "",
                        "appearance": raw.get("appearance") or raw.get("look") or raw.get("description") or "",
                        "clothing": raw.get("clothing") or "",
                        "personality": raw.get("personality") or raw.get("identity") or raw.get("state") or "",
                        "voice_hint": raw.get("voice_hint") or raw.get("voice_id") or "",
                        "contrast": raw.get("contrast") or "",
                        "face_id": str(raw.get("face_id") or _asset.get("face_id") or "").strip(),
                        "voice_id": str(raw.get("voice_id") or _voice.get("voice_id") or "").strip(),
                        "ref_images": list(raw.get("ref_images") or _asset.get("ref_images") or []),
                    }
                )

            def _add_loc(raw: Any) -> None:
                if isinstance(raw, str):
                    raw = {"name": raw}
                if not isinstance(raw, dict):
                    return
                nm = str(raw.get("name") or raw.get("location") or "").strip()
                if not nm or nm in seen_l:
                    return
                seen_l.add(nm)
                _slock = raw.get("scene_lock") if isinstance(raw.get("scene_lock"), dict) else {}
                src_locs.append(
                    {
                        "name": nm,
                        "visual": raw.get("visual") or raw.get("note") or raw.get("description") or "",
                        "lighting": raw.get("lighting") or "",
                        "time_of_day": raw.get("time_of_day") or "",
                        "note": raw.get("note") or raw.get("mood") or "",
                        "scene_id": str(raw.get("scene_id") or raw.get("scene_key") or _slock.get("scene_id") or "").strip(),
                        "bg_key": str(raw.get("bg_key") or _slock.get("bg_key") or "").strip(),
                        "ref_images": list(raw.get("ref_images") or _slock.get("ref_images") or []),
                    }
                )

            for c in src_sb.get("characters") or []:
                _add_char(c)
            for sc in src_sb.get("scenes") or []:
                _add_loc(sc)
            memory = src.get("memory") or {}
            for c in memory.get("characters") or []:
                _add_char(c, "配角")
            for c in memory.get("character_state") or []:
                _add_char(c, "配角")
            for loc in memory.get("locations") or memory.get("places") or []:
                _add_loc(loc)
            arch = src.get("architecture") or {}
            for c in arch.get("characters") or []:
                _add_char(c)
            for loc in arch.get("locations") or ((arch.get("world") or {}).get("locations") if isinstance(arch.get("world"), dict) else []) or []:
                _add_loc(loc)
            ss = src.get("short_story") or {}
            for c in ss.get("characters") or []:
                _add_char(c)
            for loc in ss.get("locations") or []:
                _add_loc(loc)
            sdr = src.get("short_drama") or {}
            for c in sdr.get("characters") or []:
                _add_char(c)
            for loc in sdr.get("locations") or []:
                _add_loc(loc)
            if src_proj:
                locks_src = src_proj.get("locks") or {}
                for c in locks_src.get("characters") or []:
                    _add_char(c)
                for loc in locks_src.get("locations") or []:
                    _add_loc(loc)

            new_title = (title or "").strip() or (
                f"{src_title}（短篇改编）" if src_fmt == FORMAT_SHORT_STORY else f"{src_title}（改编短剧）"
            )
            logline = str(
                src_meta.get("logline") or src_meta.get("synopsis") or src_meta.get("topic") or ""
            ).strip()[:400]
            source_blob = "\n\n".join(str(e.get("text") or "") for e in ep_material)[:20000]
            raw_draft = {
                "title": new_title,
                "project_type": FORMAT_SHORT_DRAMA,
                "format": FORMAT_SHORT_DRAMA,
                "logline": logline,
                "genre": src_meta.get("genre") or "都市/职场",
                "tone": src_meta.get("tone") or "",
                "episode_count": ep_n,
                "episode_sec": ep_sec,
                "aspect": src_meta.get("aspect") or "9:16",
                "style": src_meta.get("style_label") or src_meta.get("style_advice") or src_meta.get("style") or "live",
                "style_advice": src_meta.get("style_advice") or src_meta.get("style") or "9:16 竖屏，真人写实",
                "episodes": [
                    {
                        "index": e["index"],
                        "title": e["title"],
                        "summary": e["summary"],
                        "core_conflict": "",
                        "hook": "",
                        "target_sec": ep_sec,
                        "visual_anchor": "",
                        "key_props": [],
                        "core_actions": [],
                    }
                    for e in ep_material
                ],
                "characters": src_chars,
                "locations": src_locs,
                "missing": [],
                "ready": True,
            }
            draft = sd.normalize_short_drama_draft(raw_draft, user_bits=[source_blob], fallback_title=new_title)
            draft["title"] = new_title
            if not draft.get("logline"):
                draft["logline"] = logline or (ep_material[0].get("summary") if ep_material else "")

            adaptation_kind = "short_story_to_short_drama" if src_fmt == FORMAT_SHORT_STORY else "serial_to_short_drama"
            meta = {
                "title": new_title,
                "topic": draft.get("logline") or new_title,
                "genre": draft.get("genre") or "都市/职场",
                "style": draft.get("style_advice") or "短剧，强钩子，快节奏，可拍摄",
                "user_guide": (
                    "由原作品显式改编为短剧：保留原项目不覆盖；只做短剧分集底稿/逐场剧本/视频，不写小说正文。"
                ),
                "words_per_chapter": 800,
                "target_words": 0,
                "target_chapters": ep_n,
                "book_chapters": ep_n,
                "format": FORMAT_SHORT_DRAMA,
                "project_type": FORMAT_SHORT_DRAMA,
                "derived_project_type": FORMAT_SHORT_DRAMA,
                "adapted_from": novel_id,
                "source_novel_id": novel_id,
                "source_novel_title": src_title,
                "source_format": src_fmt,
                "adaptation": adaptation_kind,
                "episode_count": ep_n,
                "episode_sec": ep_sec,
                "aspect": draft.get("aspect") or "9:16",
                "style_label": draft.get("style_label") or "真人",
                "style_advice": draft.get("style_advice") or "",
                "logline": draft.get("logline") or "",
                "synopsis": draft.get("logline") or "",
                "idea": {
                    "hooks": [draft.get("logline")] if draft.get("logline") else [],
                    "recommended_route": "显式改编 → 集解析 → 逐场剧本确认 → 定妆 → 切片对镜",
                },
                "chat_id": src.get("chat_id") or "",
                "source_text": source_blob,
                "agent": "adaptation",
            }
            new_novel = self.store.create_novel(meta)
            extras = sd.novel_payload_extras_from_draft(
                draft, user_text=source_blob, chat_id=src.get("chat_id") or ""
            )
            merged_meta = dict(new_novel.get("meta") or {})
            merged_meta.update(sd.novel_meta_extras_from_draft(draft))
            for k in (
                "title", "topic", "genre", "style", "user_guide", "format", "project_type",
                "derived_project_type", "adapted_from", "source_novel_id", "source_novel_title",
                "source_format", "adaptation", "episode_count", "episode_sec", "aspect",
                "style_label", "style_advice", "logline", "synopsis", "idea", "chat_id",
                "source_text", "agent",
            ):
                if k in meta:
                    merged_meta[k] = copy.deepcopy(meta[k])
            merged_meta["format"] = FORMAT_SHORT_DRAMA
            merged_meta["project_type"] = FORMAT_SHORT_DRAMA
            merged_meta["derived_project_type"] = FORMAT_SHORT_DRAMA
            merged_meta["adapted_from"] = novel_id
            merged_meta["source_novel_id"] = novel_id
            merged_meta["source_novel_title"] = src_title
            merged_meta["source_format"] = src_fmt
            new_novel["meta"] = merged_meta
            new_novel["project_type"] = FORMAT_SHORT_DRAMA
            new_novel["short_drama"] = extras["short_drama"]
            new_novel["short_drama"]["title"] = new_title
            new_novel["story_bible"] = extras["story_bible"]
            new_novel["chapters"] = [
                {
                    "number": int(e["index"]),
                    "title": e["title"],
                    "status": "planned",
                    "summary": e["summary"],
                    "text": e["text"],
                    "chars": len(e["text"]),
                    "target": len(e["text"]),
                }
                for e in ep_material
            ]
            mem = dict(src.get("memory") or {})
            mem["characters"] = extras["memory"].get("characters") or mem.get("characters") or []
            mem["short_term"] = draft.get("logline") or mem.get("short_term") or ""
            new_novel["memory"] = mem
            new_novel["idea"] = extras["idea"]
            new_novel["architecture"] = extras["architecture"]
            new_novel["adapted_from"] = novel_id
            new_novel["derived_project_type"] = FORMAT_SHORT_DRAMA
            self.store.save_novel(new_novel)

            proj = sd.seed_video_project(self._root(), new_novel["id"], draft, title=new_title)

            # —— 继承源设定库的锁与素材（face_id / voice_id / scene_id / ref_images）——
            seeded_bible = bible_mod.normalize_story_bible(proj.get("story_bible") or extras["story_bible"])
            src_chars_cards = [c for c in (src_sb.get("characters") or []) if isinstance(c, dict) and c.get("name")]
            src_scene_cards = [c for c in (src_sb.get("scenes") or []) if isinstance(c, dict) and c.get("name")]
            if src_chars_cards or src_scene_cards:
                seeded_chars = {str(c.get("name") or ""): c for c in seeded_bible.get("characters") or []}
                merged_chars: list[dict] = []
                used_chars: set[str] = set()
                for sc in src_chars_cards:
                    nm = str(sc.get("name") or "")
                    card = copy.deepcopy(sc)
                    base = seeded_chars.get(nm) or {}
                    for k, v in base.items():
                        if card.get(k) in (None, "", []) and v not in (None, "", []):
                            card[k] = copy.deepcopy(v)
                    _raw_face = str(sc.get("face_id") or (sc.get("asset_lock") or {}).get("face_id") or "").strip()
                    _raw_voice = str(sc.get("voice_id") or (sc.get("voice_lock") or {}).get("voice_id") or "").strip()
                    _raw_refs = list(sc.get("ref_images") or (sc.get("asset_lock") or {}).get("ref_images") or [])
                    card = bible_mod.normalize_card(card, kind="character")
                    if _raw_face:
                        card["face_id"] = _raw_face
                        card.setdefault("asset_lock", {})["face_id"] = _raw_face
                    if _raw_voice:
                        card["voice_id"] = _raw_voice
                        card.setdefault("voice_lock", {})["voice_id"] = _raw_voice
                    if _raw_refs:
                        card["ref_images"] = [str(r) for r in _raw_refs if r]
                        card.setdefault("asset_lock", {})["ref_images"] = list(card["ref_images"])
                    merged_chars.append(card)
                    used_chars.add(nm)
                for nm, base in seeded_chars.items():
                    if nm not in used_chars:
                        merged_chars.append(base)
                seeded_scenes = {str(s.get("name") or ""): s for s in seeded_bible.get("scenes") or []}
                merged_scenes: list[dict] = []
                used_scenes: set[str] = set()
                for sc in src_scene_cards:
                    nm = str(sc.get("name") or "")
                    card = copy.deepcopy(sc)
                    base = seeded_scenes.get(nm) or {}
                    for k, v in base.items():
                        if card.get(k) in (None, "", []) and v not in (None, "", []):
                            card[k] = copy.deepcopy(v)
                    _raw_sid = str(sc.get("scene_id") or sc.get("scene_key") or (sc.get("scene_lock") or {}).get("scene_id") or "").strip()
                    _raw_bg = str(sc.get("bg_key") or (sc.get("scene_lock") or {}).get("bg_key") or "").strip()
                    _raw_srefs = list(sc.get("ref_images") or (sc.get("scene_lock") or {}).get("ref_images") or [])
                    card = bible_mod.normalize_card(card, kind="scene")
                    if _raw_sid:
                        card["scene_id"] = _raw_sid
                        card.setdefault("scene_lock", {})["scene_id"] = _raw_sid
                    if _raw_bg:
                        card["bg_key"] = _raw_bg
                        card.setdefault("scene_lock", {})["bg_key"] = _raw_bg
                    if _raw_srefs:
                        card["ref_images"] = [str(r) for r in _raw_srefs if r]
                        card.setdefault("scene_lock", {})["ref_images"] = list(card["ref_images"])
                    merged_scenes.append(card)
                    used_scenes.add(nm)
                for nm, base in seeded_scenes.items():
                    if nm not in used_scenes:
                        merged_scenes.append(base)
                merged_bible = bible_mod.normalize_story_bible(
                    {
                        **seeded_bible,
                        "source": "adapted_from_source",
                        "characters": merged_chars,
                        "scenes": merged_scenes,
                    }
                )
            else:
                merged_bible = seeded_bible

            # 源视频项目 locks 里的素材锁（若存在）也继承到新项目，不覆盖源项目
            src_locks = (src_proj or {}).get("locks") or {}
            src_lock_chars = {
                str(c.get("name") or "").strip(): c
                for c in (src_locks.get("characters") or [])
                if isinstance(c, dict) and c.get("name")
            }
            src_lock_locs = {
                str(l.get("name") or "").strip(): l
                for l in (src_locks.get("locations") or [])
                if isinstance(l, dict) and l.get("name")
            }
            # 1) 把源锁资产字段回填进卡片，保证故事设定库是唯一真源
            for card in merged_bible.get("characters") or []:
                nm = str(card.get("name") or "")
                src_lock = src_lock_chars.get(nm)
                if not src_lock:
                    continue
                for f in ("face_id", "voice_id", "ref_images", "ref_prompt", "ip_adapter", "clothing", "appearance"):
                    val = src_lock.get(f)
                    if val not in (None, "", [], {}):
                        if f in ("face_id", "voice_id") and str(card.get(f) or "").strip():
                            continue
                        if f == "ref_images" and card.get("ref_images"):
                            continue
                        card[f] = copy.deepcopy(val)
                        if f == "face_id":
                            card.setdefault("asset_lock", {})["face_id"] = copy.deepcopy(val)
                        elif f == "voice_id":
                            card.setdefault("voice_lock", {})["voice_id"] = copy.deepcopy(val)
                        elif f == "ref_images":
                            card.setdefault("asset_lock", {})["ref_images"] = copy.deepcopy(val)
            for card in merged_bible.get("scenes") or []:
                nm = str(card.get("name") or "")
                src_lock = src_lock_locs.get(nm)
                if not src_lock:
                    continue
                for f in ("scene_id", "bg_key", "ref_images", "ref_prompt", "visual", "lighting", "time_of_day"):
                    val = src_lock.get(f)
                    if val not in (None, "", [], {}):
                        if f in ("scene_id", "bg_key") and str(card.get(f) or "").strip():
                            continue
                        if f == "ref_images" and card.get("ref_images"):
                            continue
                        card[f] = copy.deepcopy(val)
                        if f in ("scene_id", "bg_key"):
                            card.setdefault("scene_lock", {})[f] = copy.deepcopy(val)
                        elif f == "ref_images":
                            card.setdefault("scene_lock", {})["ref_images"] = copy.deepcopy(val)
            merged_bible = bible_mod.normalize_story_bible(merged_bible)
            merged_bible["updated_at"] = self._now_iso()
            merged_bible["source"] = "adapted_from_source"
            new_novel["story_bible"] = merged_bible
            self.store.save_novel(new_novel)

            proj["story_bible"] = merged_bible
            purify = dict(proj.get("purify") or {})
            purify = bible_mod.apply_bible_to_purify(purify, merged_bible)
            purify["episodes"] = draft.get("episodes") or purify.get("episodes") or []
            proj["purify"] = purify
            locks = dict(proj.get("locks") or {})
            chars_lock = []
            for entry in locks.get("characters") or []:
                card = bible_mod.find_card(merged_bible, "character", str(entry.get("name") or ""))
                chars_lock.append(
                    bible_mod.apply_bible_to_lock(dict(entry), card, kind="character") if card else dict(entry)
                )
            locs_lock = []
            for entry in locks.get("locations") or []:
                card = bible_mod.find_card(merged_bible, "scene", str(entry.get("name") or ""))
                locs_lock.append(
                    bible_mod.apply_bible_to_lock(dict(entry), card, kind="scene") if card else dict(entry)
                )
            if chars_lock:
                locks["characters"] = chars_lock
            if locs_lock:
                locks["locations"] = locs_lock
            proj["locks"] = locks

            # 每集壳的原文用源作品切出来的真实正文（供集解析/逐场剧本使用）
            ep_by_idx = {int(e["index"]): e for e in ep_material}
            for shell in proj.get("episodes") or []:
                idx = int(shell.get("index") or 0)
                mat = ep_by_idx.get(idx) or {}
                if mat:
                    shell["title"] = mat.get("title") or shell.get("title")
                    shell["summary"] = mat.get("summary") or shell.get("summary")
                    shell["source_text"] = mat.get("text") or shell.get("source_text") or ""
                    shell["source_char_count"] = len(shell["source_text"])
                    shell["chapters"] = [idx]

            _apply_type_metadata(proj, FORMAT_SHORT_DRAMA, new_novel)
            proj["source"] = "adapted_short_story" if src_fmt == FORMAT_SHORT_STORY else "adapted_serial"
            proj["source_label"] = "短篇改编" if src_fmt == FORMAT_SHORT_STORY else "长篇改编"
            proj["source_format"] = src_fmt
            proj["source_novel_id"] = novel_id
            proj["source_novel_title"] = src_title
            proj["derived_project_type"] = FORMAT_SHORT_DRAMA
            proj["adaptation"] = {
                "kind": adaptation_kind,
                "from_novel_id": novel_id,
                "from_title": src_title,
                "from_format": src_fmt,
                "created_at": self._now_iso(),
            }
            # 锁定集数/时长，视为提纯完成；下一步直接进入集解析→逐场剧本
            self._sync_episode_count_fields(proj, ep_n, ep_sec=ep_sec, lock=True)
            plan = dict(proj.get("episode_plan") or {})
            plan["source"] = "adapted_from_source"
            plan["rationale"] = f"显式改编：{ep_n} 集 × {ep_sec} 秒（来源《{src_title}》· {src_fmt}）"
            proj["episode_plan"] = plan
            mark_completed(proj, "purify")
            proj["status"] = "analyzed"
            proj["phase"] = "episode_parse"
            proj["episode_parse_hint"] = "改编项目：请先做集解析，再生成并人工确认逐场剧本，之后才可切片对镜。"
            save_project(self._root(), proj)
            runlog.bind(new_novel["id"])
            runlog.log(
                f"显式改编完成：《{src_title}》({src_fmt}) → 新短剧《{new_title}》 · {ep_n}集×{ep_sec}s · "
                f"derived_project_type=short_drama · 原项目保留",
                kind="video",
            )
            return {
                "ok": True,
                "source_novel_id": novel_id,
                "source_format": src_fmt,
                "source_novel_title": src_title,
                "derived_project_type": FORMAT_SHORT_DRAMA,
                "episode_count": ep_n,
                "episode_sec": ep_sec,
                "novel": new_novel,
                "project": costume_view_project(proj),
                "workflow": workflow_status_payload(proj),
            }

    def update_short_drama(self, novel_id: str, draft_payload: dict) -> dict:
        """书桌/提纯页：保存短剧分集底稿 / 角色场景清单 / 画幅风格集数时长的修改。

        - 只允许 short_drama 项目；
        - 已锁定的 face_id / voice_id / scene_id / bg_key / ref_images 与已有剪辑不丢；
        - 角色/场景文本同步写回故事设定库，再对齐视频项目 locks；
        - 已有逐场剧本标记为待重新确认（设定变了不能直接拿去切片）。
        """
        from app.video import short_drama_seed as sd

        if not isinstance(draft_payload, dict):
            raise ValueError("缺少短剧底稿内容")
        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            meta = dict(novel.get("meta") or {})
            if normalize_format(meta.get("format")) != FORMAT_SHORT_DRAMA:
                raise RuntimeError("仅短剧（short_drama）项目支持编辑分集底稿；短篇/长篇请先显式「改编为短剧」生成新项目（保留原项目）")
            has_proj = self._has_project(novel_id)
            proj = load_project(self._root(), novel_id) if has_proj else None
            cur = dict(novel.get("short_drama") or {})
            merged_raw = {**cur, **draft_payload}

            # 集数变化时先调整 episodes 列表（改集数不依赖模型）
            raw_eps = draft_payload.get("episodes")
            if not isinstance(raw_eps, list):
                raw_eps = list(cur.get("episodes") or [])
            want_n = float(draft_payload.get("episode_count") or 0)
            want_n = int(want_n) if want_n > 0 else 0
            if want_n:
                want_n = max(1, min(sd.MAX_EPISODES, want_n))
                if len(raw_eps) > want_n:
                    raw_eps = raw_eps[:want_n]
                elif len(raw_eps) < want_n:
                    raw_eps = list(raw_eps)
                    for i in range(len(raw_eps) + 1, want_n + 1):
                        raw_eps.append({"index": i, "title": f"第{i}集"})
            merged_raw["episodes"] = raw_eps
            draft = sd.normalize_short_drama_draft(
                merged_raw,
                user_bits=[str(cur.get("source_text") or "")],
                fallback_title=str(cur.get("title") or meta.get("title") or ""),
            )

            ep_n = int(draft.get("episode_count") or len(draft.get("episodes") or []) or 1)
            ep_n = max(1, min(sd.MAX_EPISODES, ep_n))
            ep_sec = max(30, min(600, int(draft.get("episode_sec") or sd.DEFAULT_EPISODE_SEC)))
            aspect = str(draft.get("aspect") or "9:16")
            style = str(draft.get("style") or "live")
            style_label = str(draft.get("style_label") or "真人")
            # 显式提交的画幅/风格优先（避免旧 style_advice 里的“竖屏/横屏”文案盖掉用户新选择）
            from app.video.render_spec import STYLE_PRESETS

            if str(draft_payload.get("aspect") or "") in {"16:9", "9:16", "1:1", "4:3"}:
                aspect = str(draft_payload["aspect"])
            if str(draft_payload.get("style") or "") in STYLE_PRESETS:
                style = str(draft_payload["style"])
                style_label = str(STYLE_PRESETS[style].get("label") or style_label)
            draft["aspect"] = aspect
            draft["style"] = style
            draft["style_label"] = style_label

            # —— 故事设定库合并：已有卡保留锁与资产，只更新文本/锚点；新角色/场景追加卡 ——
            draft_bible = bible_mod.normalize_story_bible(sd.build_story_bible_from_draft(draft))
            bible = bible_mod.load_bible(novel, proj)
            for kind, cards, fields in (
                ("character", draft_bible.get("characters") or [], bible_mod.CHAR_CN_FIELDS + bible_mod.CHAR_VISUAL_FIELDS),
                ("scene", draft_bible.get("scenes") or [], bible_mod.SCENE_CN_FIELDS + bible_mod.SCENE_VISUAL_FIELDS),
            ):
                key = "characters" if kind == "character" else "scenes"
                existing_map = {c.get("name"): c for c in bible.get(key) or []}
                for dc in cards:
                    nm = str(dc.get("name") or "").strip()
                    if not nm:
                        continue
                    if nm in existing_map:
                        updates = {
                            f: dc.get(f)
                            for f in fields
                            if dc.get(f) not in (None, "")
                        }
                        if updates:
                            bible = bible_mod.update_card_fields(
                                bible, kind=kind, name=nm, updates=updates
                            )["bible"]
                        # 缺失的锁字段补上（已有非空锁绝不覆盖）
                        card = bible_mod.find_card(bible, kind, nm)
                        if card is not None:
                            lock_fields = ("face_id", "voice_id") if kind == "character" else ("scene_id", "bg_key")
                            for lf in lock_fields:
                                if not str(bible_mod.get_field(card, lf) or "").strip() and dc.get(lf):
                                    card[lf] = dc.get(lf)
                    else:
                        bible.setdefault(key, []).append(dc)
            bible = bible_mod.normalize_story_bible(bible)
            bible["updated_at"] = self._now_iso()
            bible["source"] = "short_drama_edit"
            novel["story_bible"] = bible
            novel["short_drama"] = draft

            # —— 小说 meta / chapters / memory / architecture ——
            meta.update(
                {
                    "title": draft.get("title") or meta.get("title") or "未命名短剧",
                    "topic": draft.get("logline") or meta.get("topic") or "",
                    "logline": draft.get("logline") or "",
                    "synopsis": draft.get("logline") or meta.get("synopsis") or "",
                    "genre": draft.get("genre") or meta.get("genre") or "",
                    "aspect": aspect,
                    "style_label": style_label,
                    "style": draft.get("style_advice") or meta.get("style") or "",
                    "style_advice": draft.get("style_advice") or "",
                    "episode_count": ep_n,
                    "episode_sec": ep_sec,
                    "target_chapters": ep_n,
                    "book_chapters": ep_n,
                }
            )
            novel["meta"] = meta
            novel["chapters"] = sd.build_chapters_from_draft(draft)
            mem = dict(novel.get("memory") or {})
            mem["characters"] = [
                {
                    "name": c.get("name"),
                    "role": c.get("role") or "",
                    "state": "；".join(x for x in (c.get("personality"), c.get("contrast")) if x) or "初登场",
                    "appearance": c.get("appearance") or "",
                    "clothing": c.get("clothing") or "",
                    "voice_hint": c.get("voice_hint") or "",
                    "weight": 1,
                }
                for c in draft.get("characters") or []
                if c.get("name")
            ]
            mem["short_term"] = draft.get("logline") or mem.get("short_term") or ""
            novel["memory"] = mem
            novel["idea"] = {
                **(novel.get("idea") or {}),
                "hooks": [draft.get("logline")] if draft.get("logline") else (novel.get("idea") or {}).get("hooks") or [],
                "core_conflict": (draft.get("episodes") or [{}])[0].get("core_conflict")
                or (novel.get("idea") or {}).get("core_conflict")
                or "",
                "audience": draft.get("genre") or (novel.get("idea") or {}).get("audience") or "",
                "risks": draft.get("missing") or [],
                "recommended_route": (novel.get("idea") or {}).get("recommended_route")
                or "短剧编剧底稿 → 视频工作室（提纯→集解析→逐场剧本→定妆→切片对镜）",
            }
            self.store.save_novel(novel)

            out_project = None
            if proj is not None:
                proj["short_drama"] = draft
                proj["story_bible"] = bible
                proj["aspect"] = aspect
                render = dict(proj.get("render") or {})
                from app.video.render_spec import resolve_size

                try:
                    w, h = resolve_size(aspect, str(render.get("resolution") or "720p"))
                except Exception:
                    w, h = render.get("width") or 1280, render.get("height") or 720
                render.update(
                    {
                        "aspect": aspect,
                        "style": style,
                        "style_label": style_label,
                        "width": w,
                        "height": h,
                    }
                )
                proj["render"] = render
                locks = dict(proj.get("locks") or {})
                sl = dict(locks.get("style") or {})
                sl.update(
                    {
                        "aspect": aspect,
                        "visual_style": style,
                        "visual_style_label": style_label,
                        "medium": style_label,
                        "size": [w, h],
                    }
                )
                locks["style"] = sl

                # locks.characters：保留已有 face_id / ref_images / voice_id / clothing_ids 等
                old_chars = {
                    str(c.get("name") or "").strip(): c
                    for c in (locks.get("characters") or [])
                    if isinstance(c, dict) and str(c.get("name") or "").strip()
                }
                new_locks_chars: list[dict] = []
                seen_c: set[str] = set()
                for c in draft.get("characters") or []:
                    nm = str(c.get("name") or "").strip()
                    if not nm or nm in seen_c:
                        continue
                    seen_c.add(nm)
                    old = old_chars.get(nm)
                    card = bible_mod.find_card(bible, "character", nm) or {}
                    entry = copy.deepcopy(old) if old else {"name": nm}
                    entry.update(
                        {
                            "name": nm,
                            "role": c.get("role") or entry.get("role") or "",
                            "gender": c.get("gender") or entry.get("gender") or "",
                            "age_range": c.get("age_range") or entry.get("age_range") or "",
                            "appearance": c.get("appearance") or entry.get("appearance") or "",
                            "clothing": c.get("clothing") or entry.get("clothing") or "",
                            "personality": c.get("personality") or entry.get("personality") or "",
                            "voice_hint": c.get("voice_hint") or entry.get("voice_hint") or "",
                            "contrast": c.get("contrast") or entry.get("contrast") or "",
                        }
                    )
                    entry.setdefault("face_id", bible_mod.get_field(card, "face_id") or f"face_{nm}")
                    if card:
                        vid = bible_mod.get_field(card, "voice_id")
                        if vid:
                            entry["voice_id"] = vid
                        de = bible_mod.get_field(card, "description_en")
                        if de:
                            entry["description_en"] = de
                        pe = bible_mod.get_field(card, "prompt_en")
                        if pe and not entry.get("prompt_edited"):
                            entry["prompt_en"] = pe
                    entry.setdefault("ref_images", [])
                    new_locks_chars.append(entry)
                # 保留底稿里没有但已被锁定的角色（不删核心资产）
                for nm, old in old_chars.items():
                    if nm not in seen_c:
                        new_locks_chars.append(old)
                if new_locks_chars:
                    locks["characters"] = new_locks_chars

                old_locs = {
                    str(l.get("name") or "").strip(): l
                    for l in (locks.get("locations") or [])
                    if isinstance(l, dict) and str(l.get("name") or "").strip()
                }
                new_locks_locs: list[dict] = []
                seen_l: set[str] = set()
                for idx_l, loc in enumerate(draft.get("locations") or [], start=1):
                    nm = str(loc.get("name") or "").strip()
                    if not nm or nm in seen_l:
                        continue
                    seen_l.add(nm)
                    old = old_locs.get(nm)
                    card = bible_mod.find_card(bible, "scene", nm) or {}
                    entry = copy.deepcopy(old) if old else {"id": f"L{idx_l}", "name": nm}
                    entry.update(
                        {
                            "name": nm,
                            "visual": loc.get("visual") or entry.get("visual") or "",
                            "lighting": loc.get("lighting") or entry.get("lighting") or "",
                            "time_of_day": loc.get("time_of_day") or entry.get("time_of_day") or "",
                            "note": loc.get("note") or entry.get("note") or "",
                        }
                    )
                    entry.setdefault("bg_key", old.get("bg_key") if old else nm)
                    if card:
                        sid = bible_mod.get_field(card, "scene_id")
                        if sid and not entry.get("scene_id"):
                            entry["scene_id"] = sid
                    entry.setdefault("ref_images", [])
                    new_locks_locs.append(entry)
                for nm, old in old_locs.items():
                    if nm not in seen_l:
                        new_locks_locs.append(old)
                if new_locks_locs:
                    locks["locations"] = new_locks_locs
                proj["locks"] = harden_locks(locks)

                # 集数/时长规划与集壳（保留已有剪辑）
                proj["episode_count"] = ep_n
                proj["episode_count_target"] = ep_n
                proj["episode_sec"] = ep_sec
                plan = dict(proj.get("episode_plan") or {})
                plan.update(
                    {
                        "episode_count": ep_n,
                        "episode_sec": ep_sec,
                        "clip_sec": plan.get("clip_sec") or sd.DEFAULT_CLIP_SEC,
                        "clips_per_episode": plan.get("clips_per_episode")
                        or max(2, min(20, round(ep_sec / sd.DEFAULT_CLIP_SEC))),
                        "total_sec": ep_n * ep_sec,
                        "source": "short_drama_draft",
                        "rationale": f"短剧底稿：{ep_n} 集 × {ep_sec} 秒",
                    }
                )
                proj["episode_plan"] = plan
                dur = dict(proj.get("duration") or {})
                dur.update(
                    {
                        "total_sec": ep_n * ep_sec,
                        "episode_sec": ep_sec,
                        "clip_sec": plan.get("clip_sec"),
                        "clips_per_episode": plan.get("clips_per_episode"),
                    }
                )
                proj["duration"] = dur

                prev_shells = {
                    int(e.get("index") or 0): e
                    for e in (proj.get("episodes") or [])
                    if isinstance(e, dict)
                }
                draft_eps = list(draft.get("episodes") or [])
                shells = []
                for i in range(1, ep_n + 1):
                    de = draft_eps[i - 1] if i - 1 < len(draft_eps) else {"index": i}
                    old = prev_shells.get(i) or {}
                    src_text = sd.episode_source_text({**de, "index": i})
                    shell = copy.deepcopy(old) if old else {}
                    shell.update(
                        {
                            "index": i,
                            "title": de.get("title") or old.get("title") or f"第{i}集",
                            "summary": de.get("summary") or "",
                            "goal": de.get("core_conflict") or "",
                            "hook": de.get("hook") or "",
                            "target_sec": ep_sec,
                            "chapters": [i],
                            "source_text": src_text,
                            "source_char_count": len(src_text),
                            "clips": list(old.get("clips") or []),
                            "status": old.get("status") or ("planned" if not old.get("clips") else old.get("status")),
                            "assemble": old.get("assemble") or "",
                        }
                    )
                    shells.append(shell)
                proj["episodes"] = shells

                purify = dict(proj.get("purify") or {})
                purify.update(
                    {
                        "logline": draft.get("logline") or purify.get("logline") or "",
                        "style_brief": draft.get("style_advice") or purify.get("style_brief") or f"{aspect} · {style_label}",
                        "characters": [
                            {
                                "name": c.get("name"),
                                "role": c.get("role") or "",
                                "gender": c.get("gender") or "",
                                "age_range": c.get("age_range") or "",
                                "appearance": c.get("appearance") or "",
                                "clothing": c.get("clothing") or "",
                                "personality": c.get("personality") or "",
                                "voice_hint": c.get("voice_hint") or "",
                                "contrast": c.get("contrast") or "",
                                "face_id": (bible_mod.find_card(bible, "character", c.get("name")) or {}).get("face_id")
                                or f"face_{c.get('name')}",
                            }
                            for c in draft.get("characters") or []
                            if c.get("name")
                        ],
                        "locations": [
                            {
                                "name": l.get("name"),
                                "visual": l.get("visual") or "",
                                "lighting": l.get("lighting") or "",
                                "time_of_day": l.get("time_of_day") or "",
                                "note": l.get("note") or "",
                                "bg_key": l.get("name"),
                            }
                            for l in draft.get("locations") or []
                            if l.get("name")
                        ],
                        "episodes": draft.get("episodes") or [],
                    }
                )
                proj["purify"] = bible_mod.apply_bible_to_purify(purify, bible)

                outline = proj.get("episode_outline")
                if isinstance(outline, dict) and outline:
                    outline = dict(outline)
                    outline["episode_count"] = ep_n
                    outline["episode_sec"] = ep_sec
                    old_outline = {
                        int(e.get("index") or 0): e
                        for e in (outline.get("episodes") or [])
                        if isinstance(e, dict)
                    }
                    new_ol = []
                    for i in range(1, ep_n + 1):
                        de = draft_eps[i - 1] if i - 1 < len(draft_eps) else {"index": i}
                        oe = copy.deepcopy(old_outline.get(i) or {"index": i})
                        src_text = sd.episode_source_text({**de, "index": i})
                        oe.update(
                            {
                                "index": i,
                                "title": de.get("title") or oe.get("title") or f"第{i}集",
                                "summary": de.get("summary") or "",
                                "core_conflict": de.get("core_conflict") or "",
                                "hook": de.get("hook") or "",
                                "visual_anchor": de.get("visual_anchor") or "",
                                "key_props": list(de.get("key_props") or []),
                                "core_actions": list(de.get("core_actions") or []),
                                "target_sec": ep_sec,
                                "chapters": [i],
                                "source_text": src_text,
                                "source_char_count": len(src_text),
                            }
                        )
                        new_ol.append(oe)
                    outline["episodes"] = new_ol
                    proj["episode_outline"] = outline

                # 设定/底稿改了：已有逐场剧本需重新人工确认
                scripts = []
                for sc in proj.get("episode_scripts") or []:
                    if not isinstance(sc, dict):
                        continue
                    sc = dict(sc)
                    if sc.get("scenes"):
                        sc["confirmed"] = False
                        sc["stale"] = True
                        sc["stale_reason"] = "短剧底稿/设定已修改，请重新确认"
                    scripts.append(sc)
                if scripts:
                    proj["episode_scripts"] = scripts

                save_project(self._root(), proj)
                out_project = costume_view_project(proj)

            return {
                "ok": True,
                "novel": novel,
                "short_drama": draft,
                "story_bible": bible,
                "project": out_project,
            }

    def _episode_brief_for_script(self, novel: dict, proj: dict, ep: int) -> dict:
        """汇总逐场剧本所需的全部输入：本集底稿 + 原文 + 当前锁定角色/场景/画幅风格。"""
        from app.video import short_drama_seed as sd

        ep = int(ep)
        outline = proj.get("episode_outline") or (proj.get("purify") or {}).get("episode_outline") or {}
        outline_ep = next(
            (e for e in (outline.get("episodes") or []) if isinstance(e, dict) and int(e.get("index") or 0) == ep),
            {},
        ) or {}
        shell = next(
            (e for e in (proj.get("episodes") or []) if isinstance(e, dict) and int(e.get("index") or 0) == ep),
            {},
        ) or {}
        ledger = next(
            (e for e in (proj.get("episode_ledger") or []) if isinstance(e, dict) and int(e.get("index") or 0) == ep),
            {},
        ) or {}
        sd_eps = ((novel.get("short_drama") or {}).get("episodes") or [])
        draft_ep = next(
            (e for e in sd_eps if isinstance(e, dict) and int(e.get("index") or 0) == ep),
            {},
        ) or {}
        episode: dict[str, Any] = {"index": ep}
        for src in (outline_ep, shell, ledger, draft_ep):
            for k, v in src.items():
                if v not in (None, "", []) and k not in episode:
                    episode[k] = v
        for k in (
            "title", "summary", "core_conflict", "goal", "hook", "visual_anchor",
            "key_props", "core_actions", "chapters", "target_sec",
        ):
            for src in (outline_ep, draft_ep, shell, ledger):
                if src.get(k) not in (None, "", []) and not episode.get(k):
                    episode[k] = src.get(k)
        if not episode.get("title"):
            episode["title"] = f"第{ep}集"
        if not episode.get("target_sec"):
            episode["target_sec"] = proj.get("episode_sec") or 120
        if not episode.get("source_text"):
            for src in (shell, outline_ep):
                if src.get("source_text"):
                    episode["source_text"] = src.get("source_text")
        if not episode.get("source_text") and draft_ep:
            episode["source_text"] = sd.episode_source_text({**draft_ep, "index": ep})
        return episode

    def generate_episode_script(
        self,
        novel_id: str,
        *,
        ep: int,
        note: str = "",
        force: bool = False,
    ) -> dict:
        """单集逐场剧本（集解析之后、切片对镜之前）：输入底稿+原文+角色场景锁+画幅风格。"""
        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            if normalize_format((novel.get("meta") or {}).get("format")) != FORMAT_SHORT_DRAMA:
                raise RuntimeError(
                    "单集逐场剧本只用于 short_drama 短剧项目；短篇/长篇请先显式「改编为短剧」，"
                    "生成 derived_project_type=short_drama 的新项目（保留原项目不覆盖）。"
                )
            proj = load_project(self._root(), novel_id)
            sync_workflow(proj)
            ep = int(ep or 0)
            if ep < 1:
                raise ValueError("集号必须大于 0")
            outline = proj.get("episode_outline") or (proj.get("purify") or {}).get("episode_outline") or {}
            wf = proj.get("workflow") or {}
            parse_done = bool((wf.get("completed") or {}).get("episode_parse")) or bool(
                outline.get("done") and outline.get("episodes")
            )
            if not parse_done:
                raise RuntimeError("请先完成集解析，再生成单集逐场剧本。")
            ep_n = max(
                1,
                min(
                    crew_mod.MAX_EPISODES,
                    int(proj.get("episode_count") or len(outline.get("episodes") or []) or 1),
                ),
            )
            if ep > ep_n:
                raise ValueError(f"集号超出范围：第 {ep} 集（共 {ep_n} 集）")
            scripts = list(proj.get("episode_scripts") or [])
            existing = next(
                (s for s in scripts if isinstance(s, dict) and int(s.get("episode") or 0) == ep),
                None,
            )
            if existing and existing.get("scenes") and not force:
                return {
                    "ok": True,
                    "skipped": True,
                    "episode": ep,
                    "script": existing,
                    "project": costume_view_project(proj),
                }
            episode = self._episode_brief_for_script(novel, proj, ep)
            purify = dict(proj.get("purify") or {})
            bible = bible_mod.load_bible(novel, proj)
            if bible.get("characters") or bible.get("scenes"):
                purify = bible_mod.apply_bible_to_purify(purify, bible)
                proj["story_bible"] = bible
            render = proj.get("render") or {}
            self._set_run(
                novel_id,
                status="running",
                step="episode_script",
                message=f"逐场剧本：第 {ep} 集（台本/动作/站位/环境音）…",
                progress=34,
            )
            crew = self._crew()
            crew.agent_name = "shot_director"
            runlog.bind(novel_id)
            runlog.log(f"🎬 逐场编剧：第 {ep} 集生成 120 秒逐场剧本（待人工确认后再切片）", kind="video")
            script = crew_mod.write_episode_screenplay(
                crew,
                novel,
                purify,
                episode,
                render=render,
                note=note,
            )
            now = self._now_iso()
            entry = {
                **script,
                "episode": ep,
                "confirmed": False,
                "confirmed_at": "",
                "generated_at": now,
                "note": note,
            }
            scripts = [
                s for s in scripts if not (isinstance(s, dict) and int(s.get("episode") or 0) == ep)
            ]
            scripts.append(entry)
            scripts.sort(key=lambda s: int(s.get("episode") or 0))
            proj["episode_scripts"] = scripts
            save_project(self._root(), proj)
            runlog.log(
                f"逐场剧本完成：第 {ep} 集 · {len(entry.get('scenes') or [])} 场 · "
                f"{sum(len(s.get('shots') or []) for s in entry.get('scenes') or [])} 镜 · {entry.get('duration_sec') or 0}s · 待确认",
                kind="video",
            )
            self._set_run(
                novel_id,
                status="idle",
                step="episode_script_done",
                message=f"第 {ep} 集逐场剧本已生成，请人工确认后再切片对镜",
                progress=40,
            )
            return {
                "ok": True,
                "episode": ep,
                "script": entry,
                "project": costume_view_project(proj),
            }

    def confirm_episode_script(
        self,
        novel_id: str,
        *,
        ep: int,
        accepted: bool = True,
        script: dict | None = None,
        note: str = "",
    ) -> dict:
        """保存/人工确认单集逐场剧本（确认前不允许切片对镜）。"""
        with self._lock(novel_id):
            novel_chk = self.store.load_novel(novel_id)
            if normalize_format((novel_chk.get("meta") or {}).get("format")) != FORMAT_SHORT_DRAMA:
                raise RuntimeError(
                    "单集逐场剧本只用于 short_drama 短剧项目；短篇/长篇请先显式「改编为短剧」。"
                )
            proj = load_project(self._root(), novel_id)
            ep = int(ep or 0)
            if ep < 1:
                raise ValueError("集号必须大于 0")
            scripts = [s for s in (proj.get("episode_scripts") or []) if isinstance(s, dict)]
            idx = next(
                (i for i, s in enumerate(scripts) if int(s.get("episode") or 0) == ep),
                None,
            )
            if idx is None:
                if not isinstance(script, dict):
                    raise RuntimeError(f"第 {ep} 集尚未生成逐场剧本，请先生成。")
                scripts.append({"episode": ep})
                idx = len(scripts) - 1
            entry = dict(scripts[idx])
            if isinstance(script, dict):
                render = proj.get("render") or {}
                ep_sec = int(entry.get("target_sec") or proj.get("episode_sec") or 120)
                merged = {**entry, **script}
                norm = crew_mod.normalize_episode_screenplay(
                    merged,
                    episode=ep,
                    target_sec=ep_sec,
                    aspect=render.get("aspect") or proj.get("aspect") or "9:16",
                    style_label=render.get("style_label") or "真人",
                    title=str(entry.get("title") or f"第{ep}集"),
                )
                if not norm.get("scenes"):
                    raise ValueError("逐场剧本场景不能为空")
                keep_generated = entry.get("generated_at") or ""
                keep_source = entry.get("source") or "manual_edit"
                entry = {**entry, **norm}
                entry["generated_at"] = keep_generated
                entry["source"] = keep_source
            entry["episode"] = ep
            entry["confirmed"] = bool(accepted)
            if accepted:
                entry["confirmed_at"] = self._now_iso()
                entry["stale"] = False
                entry.pop("stale_reason", None)
            else:
                entry["confirmed_at"] = ""
            if note:
                entry["note"] = note
            scripts[idx] = entry
            scripts.sort(key=lambda s: int(s.get("episode") or 0))
            proj["episode_scripts"] = scripts
            save_project(self._root(), proj)
            runlog.bind(novel_id)
            runlog.log(
                f"逐场剧本第 {ep} 集{'已人工确认（允许切片）' if accepted else '已保存（待确认）'}",
                kind="video",
            )
            return {
                "ok": True,
                "episode": ep,
                "confirmed": bool(accepted),
                "script": entry,
                "project": costume_view_project(proj),
            }

    def parse_episodes(self, novel_id: str, *, force: bool = False) -> dict:
        """集解析（提纯之后）：①大纲 ②主角色/主场景 ③原文切 N 份。不拆镜头。"""
        from app.video.workflow import require_stage

        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            self._require_short_drama_novel(novel, "集解析（分集底稿流程）")
            proj = load_project(self._root(), novel_id)
            sync_workflow(proj)
            require_stage(proj, "episode_parse")
            existing = proj.get("episode_outline") or {}
            # 旧版无模型时按章节账本兜底生成的大纲（llm_used=False）不算完成，必须重新由大模型生成
            existing_from_llm = existing.get("llm_used") is not False
            if existing.get("done") and existing.get("episodes") and existing_from_llm and not force:
                ep_n = max(
                    1,
                    min(
                        crew_mod.MAX_EPISODES,
                        int(
                            existing.get("episode_count")
                            or proj.get("episode_count_target")
                            or len(existing.get("episodes") or [])
                            or 1
                        ),
                    ),
                )
                self._rebuild_episode_shells(proj, ep_n, strict=True)
                save_project(self._root(), proj)
                return {
                    "ok": True,
                    "skipped": True,
                    "episode_outline": existing,
                    "characters": (proj.get("purify") or {}).get("characters") or [],
                    "locations": (proj.get("purify") or {}).get("locations") or [],
                    "awaiting_setting_confirm": True,
                    "workflow": workflow_status_payload(proj),
                    "project": costume_view_project(proj),
                }

            runlog.bind(novel_id)
            plan = dict(proj.get("episode_plan") or {})
            if not plan.get("episode_count"):
                plan = crew_mod.compute_episode_plan(
                    novel,
                    episode_count=proj.get("episode_count_target"),
                    episode_sec=proj.get("episode_sec"),
                )
            ep_n = max(
                1,
                min(
                    crew_mod.MAX_EPISODES,
                    int(plan.get("episode_count") or proj.get("episode_count") or 1),
                ),
            )
            ep_sec = int(plan.get("episode_sec") or proj.get("episode_sec") or 60)
            note = str(proj.get("director_note") or "")
            self._set_run(
                novel_id,
                status="running",
                step="episode_parse",
                message=f"集解析①大纲 · {ep_n} 集×{ep_sec}s",
                progress=22,
            )
            runlog.log(
                f"集解析三步开始：{ep_n} 集×{ep_sec}s（大纲→主资产→原文切分）",
                kind="video",
            )

            self._require_local_model()
            try:
                parsed = crew_mod.run_episode_parse_steps(
                    self._crew(),
                    novel,
                    episode_target=ep_n,
                    episode_sec=ep_sec,
                    clip_sec=plan.get("clip_sec") or proj.get("clip_sec"),
                    note=note,
                )
            except crew_mod.LocalModelUnavailable as exc:
                # 不保存任何兜底大纲；恢复为空闲并抛出给接口
                runlog.log(f"集解析中断：{exc}", kind="video")
                self._set_run(
                    novel_id,
                    status="error",
                    step="episode_parse",
                    message=str(exc),
                    progress=20,
                )
                raise
            outline = parsed.get("episode_outline") or {}
            bible = bible_mod.load_bible(novel, proj)
            has_bible_cards = bool(bible.get("characters") or bible.get("scenes"))
            purify = dict(proj.get("purify") or {})
            manual_chars = [
                c for c in (purify.get("characters") or []) if isinstance(c, dict) and c.get("manual")
            ]
            parsed_chars = list(parsed.get("characters") or [])
            parsed_locs = list(parsed.get("locations") or [])
            if has_bible_cards:
                # 集解析优先继承故事设定库：已有核心人设/场景设定与 ID 优先，只补缺失字段；
                # 大纲新发现的主要角色/场景仅追加新卡，绝不覆盖已有卡。
                try:
                    discovered_bible, added_c, added_s = bible_mod.append_discovered_cards(
                        bible,
                        characters=parsed_chars,
                        locations=parsed_locs,
                        source="episode_parse",
                    )
                    if added_c or added_s:
                        bible = discovered_bible
                        novel["story_bible"] = bible
                        self.store.save_novel(novel)
                        runlog.log(
                            "故事设定库追加集解析新发现："
                            + (f"人物 {'、'.join(added_c)} " if added_c else "")
                            + (f"场景 {'、'.join(added_s)}" if added_s else ""),
                            kind="video",
                        )
                except Exception as exc:
                    runlog.log(f"故事设定库追加新卡跳过：{exc}", kind="video")
                base = bible_mod.apply_bible_to_purify({}, bible, preserve_existing_missing=False)
                base_chars = _merge_named_items(
                    base.get("characters") or [],
                    [c for c in manual_chars if c.get("name")],
                )
                final_chars = _merge_named_items(base_chars, parsed_chars)
                final_locs = _merge_named_items(base.get("locations") or [], parsed_locs)
                purify = bible_mod.apply_bible_to_purify(
                    {**purify, "characters": final_chars, "locations": final_locs},
                    bible,
                )
                proj["story_bible"] = bible
            else:
                parsed_names = {(c.get("name") or "").strip() for c in parsed_chars if isinstance(c, dict)}
                parsed_chars.extend(
                    c for c in manual_chars if (c.get("name") or "").strip() not in parsed_names
                )
                final_chars = parsed_chars
                final_locs = parsed_locs
            purify.update(
                {
                    "logline": parsed.get("logline") or purify.get("logline") or "",
                    "style_brief": parsed.get("style_brief") or purify.get("style_brief") or "",
                    "characters": final_chars,
                    "locations": final_locs,
                    "scenes": parsed.get("scenes") or [],
                    "episode_outline": outline,
                    "episode_ledger": parsed.get("episode_ledger") or [],
                    "payoff": parsed.get("payoff") or "",
                    "purify_steps": {
                        **(purify.get("purify_steps") or {}),
                        **(parsed.get("purify_steps") or {}),
                        "plan_saved": True,
                    },
                }
            )
            proj["purify"] = purify
            proj["episode_outline"] = outline
            proj["episode_ledger"] = parsed.get("episode_ledger") or []
            if parsed.get("episode_plan"):
                proj["episode_plan"] = {
                    **(proj.get("episode_plan") or {}),
                    **parsed["episode_plan"],
                    "user_locked": True,
                }
            self._sync_episode_count_fields(proj, ep_n, ep_sec=ep_sec, lock=True)
            self._rebuild_episode_shells(proj, ep_n, strict=True)
            proj["screenplay"] = {
                "logline": purify.get("logline") or "",
                "episode_count": ep_n,
                "episode_sec": ep_sec,
                "clip_count": 0,
                "episodes": [
                    {
                        "index": e.get("index"),
                        "title": e.get("title"),
                        "summary": e.get("summary"),
                        "hook": e.get("hook"),
                        "core_conflict": e.get("core_conflict"),
                        "target_sec": e.get("target_sec") or ep_sec,
                        "chapters": list(e.get("chapters") or []),
                        "clips": [],
                    }
                    for e in (outline.get("episodes") or [])
                    if isinstance(e, dict)
                ],
            }
            proj["status"] = "awaiting_setting_confirm"
            proj["phase"] = "episode_parse_review"
            save_project(self._root(), proj)
            runlog.log(
                f"集解析完成：大纲 {ep_n} 集 · 主角 {len(purify.get('characters') or [])} · "
                f"主场景 {len(purify.get('locations') or [])} · 待确认冻结",
                kind="video",
            )
            self._set_run(
                novel_id,
                status="idle",
                step="awaiting_setting_confirm",
                message="请确认角色/场景清单后冻结设定，进入定妆",
                progress=28,
            )
            return {
                "ok": True,
                "episode_outline": outline,
                "characters": purify.get("characters") or [],
                "locations": purify.get("locations") or [],
                "awaiting_setting_confirm": True,
                "workflow": workflow_status_payload(proj),
                "project": costume_view_project(proj),
            }

    def resplit_source_text(self, novel_id: str) -> dict:
        """只重切原文（不调用模型）：按现有集数把小说正文重新分给各集。

        集解析里也走同一函数，所以重切后与「集解析」结果一致；用于修正
        早期按字数硬切留下的「某集以代码半句开头」这类脏边界。
        """
        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            self._require_short_drama_novel(novel, "原文切分（集解析）")
            proj = self.create_or_open(novel_id)
            plan = dict(proj.get("episode_plan") or {})
            outline = dict(proj.get("episode_outline") or {})
            out_eps = [e for e in (outline.get("episodes") or []) if isinstance(e, dict)]
            ep_n = int(
                plan.get("episode_count")
                or proj.get("episode_count_target")
                or len(out_eps)
                or len(proj.get("episodes") or [])
                or 1
            )
            ep_n = max(1, min(crew_mod.MAX_EPISODES, ep_n))
            rows = crew_mod.assign_source_text_to_episodes(novel, out_eps, ep_n)
            by_idx = {int(r["index"]): r for r in rows}
            total = sum(int(r.get("source_char_count") or 0) for r in rows)

            if out_eps:
                for e in out_eps:
                    hit = by_idx.get(int(e.get("index") or 0))
                    if hit:
                        e["source_text"] = hit["source_text"]
                        e["source_char_count"] = hit["source_char_count"]
                        if not e.get("chapters"):
                            e["chapters"] = hit.get("chapters") or []
                outline["episodes"] = out_eps
                proj["episode_outline"] = outline
            # 大纲缺失时也建集壳（标题/章节由 episode_ledger 兜底），保证切分结果能落盘
            self._rebuild_episode_shells(proj, ep_n, strict=False)

            for shell in proj.get("episodes") or []:
                hit = by_idx.get(int(shell.get("idx") or shell.get("index") or 0))
                if hit:
                    shell["source_text"] = hit["source_text"]
                    shell["source_char_count"] = hit["source_char_count"]

            purify = dict(proj.get("purify") or {})
            purify["purify_steps"] = {
                **(purify.get("purify_steps") or {}),
                "source_text_split": True,
            }
            proj["purify"] = purify
            save_project(self._root(), proj)
            runlog.bind(novel_id)
            runlog.log(f"原文重切：{ep_n} 集 · {total} 字（不调模型）", kind="video")
            return {
                "ok": True,
                "episode_count": ep_n,
                "total_chars": total,
                "episodes": [
                    {
                        "index": r["index"],
                        "chars": r["source_char_count"],
                        "chapters": r.get("chapters") or [],
                        "head": (r.get("source_text") or "").split("\n", 1)[-1][:60],
                    }
                    for r in rows
                ],
                "project": costume_view_project(proj),
                "workflow": workflow_status_payload(proj),
            }

    def analyze_episodes(self, novel_id: str, *, force: bool = False) -> dict:
        """切片对镜：按集逐个调用 shot_director（单镜 4–8 秒），禁止一次吞全集。"""
        from app.video.prompt_expand import expand_shot_inplace, prompt_too_short
        from app.video.look_bind import stamp_look_on_shot
        from app.video.workflow import mark_completed, require_completed, require_stage, require_freeze

        with self._lock(novel_id):
            self._require_short_drama_novel(self.store.load_novel(novel_id), "切片对镜")
            proj0 = load_project(self._root(), novel_id)
            require_stage(proj0, "analyze_episodes")
            require_completed(proj0, "episode_parse")
            require_completed(proj0, "scene_refs")
            require_freeze(proj0, "visual_constitution", trying="analyze_episodes")
            outline0 = proj0.get("episode_outline") or (proj0.get("purify") or {}).get("episode_outline") or {}
            if not (outline0.get("episodes") or outline0.get("done")):
                raise RuntimeError("缺少提纯大纲。请先完成提纯（生成分集大纲）。")
            if _has_episode_shells(proj0) and not force:
                mark_completed(proj0, "analyze_episodes")
                save_project(self._root(), proj0)
                return {
                    "ok": True,
                    "skipped": True,
                    "workflow": workflow_status_payload(proj0),
                    "project": costume_view_project(proj0),
                }

        novel = self.store.load_novel(novel_id)
        proj = load_project(self._root(), novel_id)
        render = proj.get("render") or {}
        purify = dict(proj.get("purify") or {})
        bible = bible_mod.load_bible(novel, proj)
        if bible.get("characters") or bible.get("scenes"):
            # 切片统一继承故事设定库（核心设定 / 锁 / 动态状态版本）
            purify = bible_mod.apply_bible_to_purify(purify, bible)
            proj["story_bible"] = bible
        outline = proj.get("episode_outline") or purify.get("episode_outline") or {}
        outline_eps = [e for e in (outline.get("episodes") or []) if isinstance(e, dict)]
        # 把集壳上的 source_text 补回大纲（若大纲缺）
        shell_by = {int(e.get("index") or 0): e for e in (proj.get("episodes") or [])}
        for e in outline_eps:
            ei = int(e.get("index") or 0)
            if not e.get("source_text") and shell_by.get(ei, {}).get("source_text"):
                e["source_text"] = shell_by[ei]["source_text"]
        ep_n = max(1, min(crew_mod.MAX_EPISODES, int(proj.get("episode_count") or len(outline_eps) or 1)))
        if not outline_eps:
            outline_eps = [
                {
                    "index": i,
                    "title": (shell_by.get(i) or {}).get("title") or f"第{i}集",
                    "target_sec": proj.get("episode_sec") or 60,
                    "source_text": (shell_by.get(i) or {}).get("source_text") or "",
                }
                for i in range(1, ep_n + 1)
            ]
        # 单集逐场剧本闸门（短剧路径）：集解析后、切片对镜前必须人工确认
        fmt = normalize_format((novel.get("meta") or {}).get("format"))
        drama_mode = fmt == FORMAT_SHORT_DRAMA and normalize_format(proj.get("type") or fmt) == FORMAT_SHORT_DRAMA
        script_map: dict[int, dict] = {
            int(s.get("episode") or 0): s
            for s in (proj.get("episode_scripts") or [])
            if isinstance(s, dict) and int(s.get("episode") or 0) > 0
        }
        if drama_mode:
            unconfirmed = []
            for i in range(1, ep_n + 1):
                sc = script_map.get(i) or {}
                if not sc.get("scenes"):
                    unconfirmed.append(f"第{i}集未生成")
                elif not sc.get("confirmed"):
                    unconfirmed.append(f"第{i}集待确认")
            if unconfirmed:
                head = "、".join(unconfirmed[:8])
                more = f" 等共 {len(unconfirmed)} 集" if len(unconfirmed) > 8 else ""
                raise RuntimeError(
                    f"请先完成并人工确认单集逐场剧本后再切片对镜：{head}{more}。"
                    "（切片会继承逐场剧本的 performance_type / body_motion_en / speakers / listeners / "
                    "composition_layout / needs_lipsync / lipsync_target）"
                )

        self._set_run(
            novel_id,
            status="running",
            step="analyze_episodes",
            message=f"切片对镜：按集拆镜 1/{ep_n}…",
            progress=48,
        )
        runlog.log("💡 创意 Agent：卖点/钩子/片种包装", kind="video")
        creative = crew_mod.plan_creative(self._crew(), novel, purify, render=render)
        purify["creative"] = creative
        proj["purify"] = purify

        locks_for_manifest = proj.get("locks") or {}
        if bible.get("characters") or bible.get("scenes"):
            # 素材库资产清单优先取故事设定库（face_id / scene_id / voice_id 唯一真源）
            _lchars = {
                c.get("name"): c
                for c in locks_for_manifest.get("characters") or []
                if c.get("name")
            }
            _llocs = {
                l.get("name"): l
                for l in locks_for_manifest.get("locations") or []
                if l.get("name")
            }
            asset_manifest = {
                "characters": [
                    {
                        "name": c.get("name"),
                        "face_id": bible_mod.get_field(c, "face_id")
                        or _lchars.get(c.get("name"), {}).get("face_id")
                        or f"face_{c.get('name')}",
                        "voice_id": bible_mod.get_field(c, "voice_id")
                        or _lchars.get(c.get("name"), {}).get("voice_id")
                        or _lchars.get(c.get("name"), {}).get("tts_voice")
                        or "",
                        "clothing_ids": list(_lchars.get(c.get("name"), {}).get("clothing_ids") or []),
                        "state_versions": [
                            {
                                "id": v.get("id"),
                                "at": v.get("at") or "",
                                "label": v.get("label") or "",
                            }
                            for v in (c.get("dynamic_state") or {}).get("versions") or []
                        ],
                    }
                    for c in bible.get("characters") or []
                    if c.get("name")
                ],
                "scenes": [
                    {
                        "name": s.get("name"),
                        "scene_id": bible_mod.get_field(s, "scene_id")
                        or _llocs.get(s.get("name"), {}).get("scene_id")
                        or _llocs.get(s.get("name"), {}).get("scene_key")
                        or _llocs.get(s.get("name"), {}).get("id")
                        or "",
                        "bg_key": bible_mod.get_field(s, "bg_key"),
                        "state_versions": [
                            {
                                "id": v.get("id"),
                                "at": v.get("at") or "",
                                "label": v.get("label") or "",
                            }
                            for v in (s.get("dynamic_state") or {}).get("versions") or []
                        ],
                    }
                    for s in bible.get("scenes") or []
                    if s.get("name")
                ],
            }
        else:
            asset_manifest = {
                "characters": [
                    {
                        "name": c.get("name"),
                        "face_id": c.get("face_id") or f"face_{c.get('name')}",
                        "voice_id": c.get("voice_id") or c.get("tts_voice") or "",
                        "clothing_ids": list(c.get("clothing_ids") or []),
                    }
                    for c in locks_for_manifest.get("characters") or []
                    if c.get("name")
                ],
                "scenes": [
                    {
                        "name": l.get("name"),
                        "scene_id": l.get("scene_id") or l.get("id") or "",
                    }
                    for l in locks_for_manifest.get("locations") or []
                    if l.get("name")
                ],
            }

        all_shots: list[dict] = []
        descriptions: list[dict] = []
        performance: list[dict] = []
        crew = self._crew()
        crew.agent_name = "shot_director"
        for e in outline_eps:
            ei = int(e.get("index") or 0)
            if ei < 1 or ei > ep_n:
                continue
            self._set_run(
                novel_id,
                status="running",
                step="analyze_episodes",
                message=f"切片对镜：第 {ei}/{ep_n} 集",
                progress=48 + int(40 * ei / max(1, ep_n)),
            )
            runlog.log(f"🎬 shot_director：第 {ei} 集微观切片对镜（单镜 4–8 秒）", kind="video")
            ep_payload = dict(e)
            sc_entry = script_map.get(ei)
            if sc_entry and sc_entry.get("scenes") and (drama_mode or sc_entry.get("confirmed")):
                ep_payload["scene_script"] = sc_entry
            part = crew_mod.write_crew_pack(
                crew,
                novel,
                purify,
                render=render,
                episode_outline=outline,
                asset_manifest=asset_manifest,
                episode=ep_payload,
            )
            if sc_entry and sc_entry.get("scenes") and (drama_mode or sc_entry.get("confirmed")):
                part["shots"] = crew_mod.inherit_screenplay_fields(
                    list(part.get("shots") or []), sc_entry
                )
            for sh in part.get("shots") or []:
                sh["episode"] = ei
                all_shots.append(sh)
            descriptions.extend(part.get("descriptions") or [])
            performance.extend(part.get("performance") or [])

        pack = {
            "agent": "shot_director",
            "creative": creative,
            "descriptions": descriptions,
            "performance": performance,
            "shots": all_shots,
            "per_episode": True,
        }
        pack["shots"] = crew_mod.plan_camera_moves(self._crew(), purify, list(pack.get("shots") or []))
        for sh in pack.get("shots") or []:
            if prompt_too_short(sh.get("prompt") or sh.get("visual")):
                expand_shot_inplace(sh, force=True)
        aesthetic = crew_mod.plan_aesthetic(
            self._crew(), novel, purify, list(pack.get("shots") or []), render=render
        )
        pack["aesthetic"] = aesthetic
        purify["aesthetic"] = aesthetic
        from app.video.engine_schedule import AGENT_SLICE_FAIL, enforce_shot_list

        stamped: list[dict] = []
        for sh in pack.get("shots") or []:
            stamp_look_on_shot(sh, proj={"purify": purify, "crew_pack": pack}, force=True)
            bg_rel, _ = self._resolve_shot_bg(proj, sh, {})
            if bg_rel:
                sh["bg_image"] = bg_rel
            stamped.append(sh)
        # Strong validation: MISSING fake IDs, split >8s (no clamp), Python engine override
        try:
            pack["shots"] = enforce_shot_list(
                stamped,
                locks=proj.get("locks") or {},
                bg_library=proj.get("bg_library") or {},
            )
        except RuntimeError as exc:
            if str(exc) == AGENT_SLICE_FAIL:
                raise
            raise
        proj["purify"] = purify
        proj["crew_pack"] = pack
        locks = harden_locks(dict(proj.get("locks") or {}))
        proj["locks"] = locks
        shots = list(pack.get("shots") or [])
        if not shots:
            raise RuntimeError(AGENT_SLICE_FAIL)

        buckets: dict[int, list[dict]] = {i: [] for i in range(1, ep_n + 1)}
        orphan: list[dict] = []
        for sh in shots:
            try:
                ep = int(sh.get("episode") or 0)
            except (TypeError, ValueError):
                ep = 0
            if 1 <= ep <= ep_n:
                buckets[ep].append(sh)
            else:
                orphan.append(sh)
        for i, sh in enumerate(orphan):
            buckets[(i % ep_n) + 1].append(sh)

        ledger = {int(e.get("index") or 0): e for e in (proj.get("episode_ledger") or [])}
        outline_by = {int(e.get("index") or 0): e for e in outline_eps}
        prev_by_ep = {int(e.get("index") or 0): e for e in (proj.get("episodes") or [])}
        episodes = []
        for ei in range(1, ep_n + 1):
            chunk = buckets.get(ei) or []
            clips = []
            prev_clips = {
                c.get("id"): c for c in (prev_by_ep.get(ei) or {}).get("clips") or [] if c.get("id")
            }
            for sh in chunk:
                cid = sh.get("shot_id") or f"E{ei:02d}_{len(clips)+1:02d}"
                prev = prev_clips.get(cid) or {}
                assets = dict(prev.get("assets") or {})
                if sh.get("bg_image"):
                    assets.setdefault("bg", sh.get("bg_image"))
                clips.append(
                    {
                        "id": cid,
                        "scene_id": sh.get("scene_id") or sh.get("beat_id"),
                        "beat_id": sh.get("beat_id") or sh.get("scene_id"),
                        "shot": sh,
                        "status": prev.get("status") if prev.get("assets", {}).get("storyboard") else "ready",
                        "locked": bool(prev.get("locked")),
                        "face_fail_count": int(prev.get("face_fail_count") or 0),
                        "review_fail_count": int(prev.get("review_fail_count") or 0),
                        "assets": assets,
                        "reviews": prev.get("reviews") or {},
                        "rework_feedback": prev.get("rework_feedback") or "",
                    }
                )
            meta = ledger.get(ei) or {}
            o = outline_by.get(ei) or {}
            prev_ep = prev_by_ep.get(ei) or {}
            episodes.append(
                {
                    "index": ei,
                    "title": o.get("title") or meta.get("title") or prev_ep.get("title") or f"第{ei}集",
                    "summary": o.get("summary") or prev_ep.get("summary") or "",
                    "goal": o.get("core_conflict") or meta.get("goal") or prev_ep.get("goal") or "",
                    "hook": o.get("hook") or meta.get("hook") or prev_ep.get("hook") or "",
                    "target_sec": o.get("target_sec") or meta.get("target_sec") or proj.get("episode_sec") or 60,
                    "chapters": list(o.get("chapters") or meta.get("chapters") or prev_ep.get("chapters") or []),
                    "source_text": o.get("source_text") or prev_ep.get("source_text") or "",
                    "source_char_count": int(o.get("source_char_count") or prev_ep.get("source_char_count") or 0),
                    "clips": clips,
                    "assemble": prev_ep.get("assemble") or "",
                    "status": "ready" if clips else (prev_ep.get("status") or "planned"),
                }
            )
        proj["episodes"] = episodes
        # 同步 screenplay clips
        sp = dict(proj.get("screenplay") or {})
        sp["episode_count"] = ep_n
        sp["episodes"] = [
            {
                "index": e["index"],
                "title": e.get("title"),
                "summary": e.get("summary"),
                "clips": [
                    {
                        "id": c.get("id"),
                        "dialogue": (c.get("shot") or {}).get("dialogue") or "",
                        "visual": (c.get("shot") or {}).get("visual") or "",
                        "target_sec": (c.get("shot") or {}).get("target_sec"),
                    }
                    for c in (e.get("clips") or [])
                ],
            }
            for e in episodes
        ]
        sp["clip_count"] = sum(len(e.get("clips") or []) for e in episodes)
        proj["screenplay"] = sp
        mark_completed(proj, "analyze_episodes")
        proj["phase"] = "generate_images"
        save_project(self._root(), proj)
        runlog.log(
            f"切片对镜完成：{ep_n} 集逐集拆镜 · 共 {sp['clip_count']} 片",
            kind="video",
        )
        self._set_run(
            novel_id,
            status="idle",
            step="analyze_episodes_done",
            message=f"切片对镜完成 · {ep_n} 集 · {sp['clip_count']} 片",
            progress=55,
        )
        return {
            "ok": True,
            "workflow": workflow_status_payload(proj),
            "project": costume_view_project(proj),
            "episode_count": ep_n,
            "clip_count": sp["clip_count"],
        }

    def run_director(
        self,
        novel_id: str,
        *,
        episode_count: int | None = None,
        episode_sec: int | None = None,
        clip_sec: int | None = None,
        note: str = "",
    ) -> dict:
        """提纯：保存用户集数/单集时长规划。不生成分集大纲（下一步集解析）。"""
        from app.video.workflow import mark_completed

        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            proj = self.create_or_open(novel_id)
            sync_workflow(proj)
            require_stage(proj, "purify")
            runlog.bind(novel_id)
            director_note = (note or "").strip()
            user_ep = episode_count if episode_count is not None else proj.get("episode_count_target")
            plan = crew_mod.compute_episode_plan(
                novel,
                episode_count=user_ep,
                episode_sec=episode_sec or proj.get("episode_sec"),
                clip_sec=clip_sec,
            )
            tip = f" · 意见：{director_note[:80]}" if director_note else ""
            runlog.log(
                f"提纯：保存规划 · {plan['episode_count']} 集 × {plan['episode_sec']}s（大纲留给集解析）{tip}",
                kind="video",
            )
            self._set_run(
                novel_id,
                status="running",
                step="director",
                message=f"提纯·保存规划 {plan['episode_count']}集×{plan['episode_sec']}s",
                progress=8,
            )
            purify = crew_mod.director_purify(
                self._crew(),
                novel,
                episode_target=plan["episode_count"],
                episode_sec=plan["episode_sec"],
                clip_sec=plan["clip_sec"],
                note=director_note,
            )
            bible = bible_mod.load_bible(novel, proj)
            old_purify = proj.get("purify") or {}
            if bible.get("characters") or bible.get("scenes"):
                # 提纯统一继承故事设定库：核心人设/场景与锚点以设定库为准，不重抽覆盖
                purify = bible_mod.apply_bible_to_purify(purify, bible, preserve_existing_missing=True)
                proj["story_bible"] = bible
            else:
                # 尚未建立设定库的旧项目：保留已有 purify 主资产，避免重新提纯冲掉
                for _k in ("characters", "locations"):
                    if old_purify.get(_k) and not purify.get(_k):
                        purify[_k] = old_purify[_k]
            if director_note:
                purify["director_note"] = director_note
                proj["director_note"] = director_note
            proj["purify"] = purify
            proj["episode_plan"] = {**(proj.get("episode_plan") or {}), **plan, "user_locked": True}
            proj["episode_ledger"] = purify.get("episode_ledger") or []
            if not ((proj.get("workflow") or {}).get("freezes") or {}).get("setting_pack"):
                proj["episode_outline"] = {}
                wf = proj.get("workflow") or {}
                completed = dict(wf.get("completed") or {})
                completed["episode_parse"] = False
                wf["completed"] = completed
                proj["workflow"] = wf
            ep_n = max(1, min(crew_mod.MAX_EPISODES, int(plan["episode_count"])))
            ep_sec = int(plan["episode_sec"])
            total_sec = ep_n * ep_sec
            proj["duration"] = {
                "status": "planned",
                "total_sec": total_sec,
                "episode_sec": ep_sec,
                "clip_sec": plan["clip_sec"],
                "clips_per_episode": plan["clips_per_episode"],
                "suggest": {
                    **(purify.get("duration") or {}),
                    "total_sec_suggest": total_sec,
                    "episode_count": ep_n,
                },
                "confirmed": False,
            }
            self._sync_episode_count_fields(proj, ep_n, ep_sec=ep_sec, lock=True)
            self._rebuild_episode_shells(proj, ep_n, strict=True)
            mark_completed(proj, "purify")
            proj["status"] = "crew"
            proj["phase"] = "episode_parse"
            proj.setdefault("reviews", {})
            proj["reviews"]["script"] = {
                "pass": True,
                "notes": "规划已保存，请进入集解析生成大纲与主资产",
                "by": "plan_gate",
            }
            save_project(self._root(), proj)
            runlog.log(f"提纯规划已保存：{ep_n} 集×{ep_sec}s · 下一步集解析", kind="video")
            self._sync_novel_pointer(novel_id, proj)
            self._set_run(
                novel_id,
                status="idle",
                step="purify_done",
                message="规划已保存 · 下一步：集解析",
                progress=18,
            )
            return proj

    def confirm_script(
        self,
        novel_id: str,
        *,
        accepted: bool = True,
        total_sec: int | None = None,
        episode_count: int | None = None,
        aspect: str | None = None,
        resolution: str | None = None,
        style: str | None = None,
        video_kind: str | None = None,
        notes: str = "",
    ) -> dict:
        """确认角色/场景清单并冻结设定，进入人物定妆。需已完成集解析大纲。"""
        from app.video.render_spec import apply_confirm_to_project
        from app.video.workflow import mark_completed

        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            outline = proj.get("episode_outline") or {}
            purify = proj.get("purify") or {}
            if not accepted:
                proj["status"] = "awaiting_setting_confirm"
                proj.setdefault("reviews", {}).setdefault("script", {})
                proj["reviews"]["script"]["pass"] = False
                proj["reviews"]["script"]["notes"] = notes or "人驳回，请重新集解析"
                save_project(self._root(), proj)
                return proj
            if not (outline.get("done") and outline.get("episodes")):
                raise RuntimeError("请先完成集解析（生成分集大纲与角色/场景清单）")
            if not (purify.get("characters") or purify.get("locations") or purify.get("scenes")):
                raise RuntimeError("集解析尚未产出角色/场景清单")

            ep_n = max(
                1,
                min(
                    crew_mod.MAX_EPISODES,
                    int(
                        episode_count
                        if episode_count is not None
                        else (
                            proj.get("episode_count_target")
                            or outline.get("episode_count")
                            or proj.get("episode_count")
                            or 1
                        )
                    ),
                ),
            )
            ep_sec = int(
                proj.get("episode_sec")
                or (proj.get("duration") or {}).get("episode_sec")
                or outline.get("episode_sec")
                or 60
            )
            if total_sec and ep_n > 0:
                derived = max(30, min(600, int(round(int(total_sec) / ep_n))))
                if abs(derived - ep_sec) > 5:
                    ep_sec = derived
            computed_total = ep_n * ep_sec
            self._sync_episode_count_fields(proj, ep_n, ep_sec=ep_sec, lock=True)
            self._rebuild_episode_shells(proj, ep_n, strict=True)
            proj.setdefault("duration", {})
            proj["duration"]["confirmed"] = True
            proj["duration"]["status"] = "confirmed"
            proj["duration"]["total_sec"] = computed_total
            proj.setdefault("reviews", {}).setdefault("script", {})
            proj["reviews"]["script"]["pass"] = True
            if notes:
                proj["reviews"]["script"]["notes"] = notes
            apply_confirm_to_project(
                proj,
                episode_count=ep_n,
                total_sec=computed_total,
                aspect=aspect,
                resolution=resolution,
                style=style,
                video_kind=video_kind,
            )
            self._sync_episode_count_fields(proj, ep_n, ep_sec=ep_sec, lock=True)
            mark_completed(proj, "episode_parse")
            proj["setting_confirmed"] = True  # 用户点击「冻结设定，进入定妆」
            proj["confirmed_cast"] = [
                (c.get("name") or "").strip()
                for c in (proj.get("purify") or {}).get("characters") or []
                if isinstance(c, dict) and (c.get("name") or "").strip()
            ]
            proj["status"] = "crew"
            proj["phase"] = "cast_characters"
            save_project(self._root(), proj)
            runlog.log(
                f"设定冻结 · 大纲 {ep_n} 集 · 角色 {len(purify.get('characters') or [])} · "
                f"场景 {len(purify.get('locations') or [])} · 进入定妆",
                kind="video",
            )
            self._set_run(
                novel_id,
                status="running",
                step="cast_characters",
                message="设定已冻结 · 准备人物锁（不出图）",
                progress=30,
            )
            return self._after_purify_confirmed(novel_id)

    def _run_crew_and_queue(self, novel_id: str) -> dict:
        from app.video.novel_cast import ref_prompt_for_character
        from app.video.render_spec import compose_image_prompt
        from app.video.novel_cast import scene_prompt_for_location

        novel = self.store.load_novel(novel_id)
        proj = load_project(self._root(), novel_id)
        render = proj.get("render") or {}
        purify = crew_mod.normalize_purify_scenes(proj.get("purify") or {})
        proj["purify"] = purify
        n_scenes = len(purify.get("scenes") or purify.get("beats") or [])
        runlog.log("💡 创意 Agent：卖点/钩子/片种包装", kind="video")
        creative = crew_mod.plan_creative(self._crew(), novel, purify, render=render)
        purify["creative"] = creative
        proj["purify"] = purify
        if creative.get("hook"):
            runlog.log(f"钩子：{str(creative.get('hook'))[:80]}", kind="video")
        runlog.log(f"📝 描述/表演/摄影：按 {n_scenes} 个场景拆镜（含人设）", kind="video")
        pack = crew_mod.write_crew_pack(self._crew(), novel, purify, render=render)
        pack["creative"] = creative
        # Prefer editable screenplay (集→场→片) as shot source when present
        screenplay = proj.get("screenplay") or {}
        if not (screenplay.get("episodes") or []):
            screenplay = crew_mod.build_screenplay(
                purify,
                plan=proj.get("episode_plan"),
                ledger=proj.get("episode_ledger"),
            )
            proj["screenplay"] = screenplay
        sp_shots = crew_mod.shots_from_screenplay(screenplay) if screenplay.get("episodes") else []
        if sp_shots:
            pack["shots"] = sp_shots
            runlog.log(f"📜 剧本落镜：{len(sp_shots)} 片（来自 screenplay）", kind="video")
        runlog.log("🎥 运镜 Agent：为每镜写入 Ken Burns / SVD 参数", kind="video")
        pack["shots"] = crew_mod.plan_camera_moves(self._crew(), purify, list(pack.get("shots") or []))
        # 导演/运镜后：短提示先规则扩写一轮，再交审美审
        from app.video.prompt_expand import expand_shot_inplace, prompt_too_short

        pre_short = 0
        for sh in pack.get("shots") or []:
            if prompt_too_short(sh.get("prompt") or sh.get("visual")):
                expand_shot_inplace(sh, force=True)
                pre_short += 1
        if pre_short:
            runlog.log(f"📝 短提示预扩写：{pre_short} 镜（视觉+景别+运镜）", kind="video")
        runlog.log("🖼 审美 Agent：调色构图 + 审片提示词", kind="video")
        aesthetic = crew_mod.plan_aesthetic(
            self._crew(), novel, purify, list(pack.get("shots") or []), render=render
        )
        pack["aesthetic"] = aesthetic
        purify["aesthetic"] = aesthetic
        # 再拧一圈：景别/运镜/调色进每镜 prompt+camera 机器字段
        from app.video.look_bind import stamp_look_on_shot

        for sh in pack.get("shots") or []:
            stamp_look_on_shot(sh, proj={"purify": purify, "crew_pack": pack}, force=True)
        pr = dict((aesthetic or {}).get("prompt_review") or {})
        proj["prompt_review"] = pr
        if pr.get("auto_expanded"):
            runlog.log(f"审美自动扩写：{pr.get('auto_expanded')} 镜", kind="video")
        if pr.get("pass") is False:
            still = pr.get("still_short_ids") or pr.get("short_shot_ids") or []
            runlog.log(
                f"⚠ 提示词审美未过：仍短 {still[:8]} · {str(pr.get('notes') or '')[:120]}",
                kind="video",
            )
            # 再强制扩写一轮；若仍短则标 gate，建集但不放行空壳入队
            for sh in pack.get("shots") or []:
                if (sh.get("shot_id") in still) or prompt_too_short(sh.get("prompt") or sh.get("visual")):
                    expand_shot_inplace(sh, force=True)
            still2 = [
                s.get("shot_id")
                for s in (pack.get("shots") or [])
                if s.get("shot_id") and prompt_too_short(s.get("prompt") or s.get("visual"))
            ]
            pr["still_short_ids"] = still2
            pr["pass"] = len(still2) == 0
            pr["notes"] = (str(pr.get("notes") or "") + (" · 二次扩写后通过" if pr["pass"] else f" · 二次后仍短 {still2[:6]}")).strip(" ·")
            proj["prompt_review"] = pr
            pack["aesthetic"]["prompt_review"] = pr
        else:
            runlog.log("审美提示词：通过", kind="video")
        proj["purify"] = purify
        proj["crew_pack"] = pack
        runlog.log("🎨 定妆：从小说人设定妆 + IP-Adapter 锁脸", kind="video")
        locks = harden_locks(
            crew_mod.build_locks(self._crew(), novel, proj.get("purify") or {}, render=render)
        )
        # every scene/shot cast member must have a face lock (防漏锁→变脸)
        cast_names: list[str] = []
        for sc in (purify.get("scenes") or purify.get("beats") or []):
            cast_names.extend(sc.get("cast") or [])
        for sh in pack.get("shots") or []:
            cast_names.extend(sh.get("cast") or [])
        locks = ensure_all_cast_locked(locks, cast_names)
        if locks.get("_auto_cast_added"):
            runlog.log(f"补全锁脸角色：{locks['_auto_cast_added']}", kind="video")
        locks = harden_locks(locks)  # 含一人一声 tts_voice / voice_map
        vm = locks.get("voice_map") or {}
        if vm:
            runlog.log(
                "🎙 声线锁定：" + "；".join(f"{n}→{v.split('-')[-1]}" for n, v in list(vm.items())[:8]),
                kind="video",
            )
        proj["locks"] = locks
        style_label = render.get("style_label") or (locks.get("style") or {}).get("medium") or "真人"
        aspect = render.get("aspect") or proj.get("aspect") or "16:9"
        # character face ref cards (stable seed = face_id)
        img, _, _ = get_providers(proj.get("providers"))
        vroot = video_dir(self._root(), novel_id)
        refs_dir = vroot / "locks" / "refs"
        from app.video.novel_cast import (
            face_file_is_duplicate,
            face_seed_key,
            prepare_character_lock,
        )

        novel_for_cast = novel
        for ch in locks.get("characters") or []:
            ch.update(
                prepare_character_lock(ch, novel_for_cast, style_label=style_label, aspect=aspect)
            )
            name = ch.get("name") or "char"
            face_id = ch.get("face_id") or f"face_{name}"
            seed_key = ch.get("seed") or face_seed_key(ch)
            safe = "".join(c for c in name if c.isalnum() or c in "_-") or "char"
            path = refs_dir / f"{safe}_face.png"
            ref_prompt = ch.get("ref_prompt") or ref_prompt_for_character(
                ch, style_label=style_label, aspect=aspect
            )
            for attempt in range(3):
                seed_try = seed_key if attempt == 0 else face_seed_key(ch, nonce=f"r{attempt}")
                img.generate(
                    path,
                    title=name,
                    subtitle=compose_image_prompt(
                        ref_prompt,
                        style=render.get("style"),
                        aspect=aspect,
                        video_kind=render.get("video_kind"),
                    ),
                    seed=seed_try,
                    face_refs=[{"face_id": face_id, "name": name, "ref_images": []}],
                    ip_adapter={"enabled": False},
                    video_root=vroot,
                )
                dup, other = face_file_is_duplicate(path, refs_dir)
                if not dup:
                    break
                runlog.log(f"定妆撞图重试：{name} ≈ {other}", kind="video")
            ch["ref_images"] = [str(path.relative_to(vroot))]
            ch["face_id"] = face_id
            ch["seed"] = seed_key
        # Scene BG library: dedupe by bg_key / location (reuse across episodes)
        bg_dir = vroot / "locks" / "bgs"
        bg_dir.mkdir(parents=True, exist_ok=True)
        bg_index: dict[str, str] = {}
        scene_locs = []
        for sc in (purify.get("scenes") or purify.get("beats") or []):
            loc_name = (sc.get("location") or sc.get("bg_key") or "").strip()
            if loc_name:
                scene_locs.append(loc_name)
        for loc in list(locks.get("locations") or []):
            if loc.get("name"):
                scene_locs.append(str(loc.get("name")))
        # ensure location entries cover purify scenes
        by_loc_name = {(l.get("name") or l.get("id") or ""): l for l in (locks.get("locations") or [])}
        for loc_name in dict.fromkeys(scene_locs):
            key = crew_mod.normalize_bg_key(loc_name)
            if key in bg_index:
                continue
            path = bg_dir / f"{key}.png"
            rel = str(path.relative_to(vroot))
            if not path.is_file():
                existing = by_loc_name.get(loc_name) or {}
                loc_prompt = scene_prompt_for_location(loc_name, existing)
                img.generate(
                    path,
                    title=loc_name,
                    subtitle=compose_image_prompt(
                        loc_prompt,
                        style=render.get("style"),
                        aspect=aspect,
                        video_kind=render.get("video_kind"),
                    ),
                    seed=f"bg::{key}",
                    video_root=vroot,
                )
                runlog.log(f"🏞 场景BG：{loc_name} → {rel}", kind="video")
            else:
                runlog.log(f"🏞 场景BG复用：{loc_name} → {rel}", kind="video")
            bg_index[key] = rel
            if loc_name in by_loc_name:
                by_loc_name[loc_name]["ref_images"] = [rel]
                by_loc_name[loc_name]["bg_key"] = key
            else:
                locks.setdefault("locations", []).append(
                    {
                        "id": f"L{len(locks.get('locations') or []) + 1}",
                        "name": loc_name,
                        "bg_key": key,
                        "ref_images": [rel],
                        "ref_prompt": "empty establishing background plate, cinematic set, no people",
                    }
                )
        for sc in (purify.get("scenes") or []):
            key = crew_mod.normalize_bg_key(sc.get("bg_key") or sc.get("location"))
            if key in bg_index:
                sc["bg_image"] = bg_index[key]
        proj["bg_library"] = bg_index
        proj["locks"] = harden_locks(locks)
        proj["purify"] = purify
        # AI cover (bind primary face)
        cover_path = vroot / "cover.png"
        primary = (proj["locks"].get("characters") or [None])[0]
        cover_refs = (
            [{"face_id": primary.get("face_id"), "name": primary.get("name"), "ref_images": primary.get("ref_images")}]
            if primary
            else None
        )
        creative = (proj.get("purify") or {}).get("creative") or pack.get("creative") or {}
        aesthetic = (proj.get("purify") or {}).get("aesthetic") or pack.get("aesthetic") or {}
        cover_base = (
            creative.get("cover_line")
            or creative.get("hook")
            or (proj.get("purify") or {}).get("logline")
            or "movie poster cover"
        )
        if aesthetic.get("style_suffix"):
            cover_base = f"{cover_base}, {aesthetic['style_suffix']}"
        img.generate(
            cover_path,
            title=proj.get("title") or novel_id,
            subtitle=compose_image_prompt(
                cover_base,
                style=render.get("style"),
                aspect=aspect,
                video_kind=render.get("video_kind"),
            ),
            seed=(primary or {}).get("face_id") or locks.get("style", {}).get("seed") or "cover",
            face_refs=cover_refs,
            ip_adapter=(primary or {}).get("ip_adapter"),
            video_root=vroot,
        )
        proj["cover"] = "cover.png"
        # P2 封面人工闸：导出前需确认
        proj["cover_gate"] = {
            "status": "pending",
            "path": "cover.png",
            "message": "请确认封面后再导出",
            "notes": "",
        }
        # build episodes + clips from shots
        shots = list((pack.get("shots") or []))
        if not shots:
            raise RuntimeError("没有分镜 shots，无法建队列")
        for sh in shots:
            sh["target_sec"] = normalize_clip_sec(sh.get("target_sec") or DEFAULT_CLIP_SEC)
        ep_n = int(proj.get("episode_count") or 1)
        # distribute shots by scene.episode (not round-robin) — 开源短剧惯例：先分集再拆镜
        scenes_for_ep = list((proj.get("purify") or {}).get("scenes") or [])
        sc_ep = {
            str(s.get("id") or ""): int(s.get("episode") or 0)
            for s in scenes_for_ep
            if s.get("id")
        }
        for sh in shots:
            sid = str(sh.get("scene_id") or sh.get("beat_id") or "")
            if not sh.get("episode"):
                sh["episode"] = sc_ep.get(sid) or 0
            if sh.get("bg_image"):
                continue
            sc = next((s for s in scenes_for_ep if str(s.get("id")) == sid), None)
            if sc and sc.get("bg_image"):
                sh["bg_image"] = sc["bg_image"]
        buckets: dict[int, list[dict]] = {i: [] for i in range(1, ep_n + 1)}
        orphan: list[dict] = []
        for sh in shots:
            try:
                ep = int(sh.get("episode") or 0)
            except (TypeError, ValueError):
                ep = 0
            if 1 <= ep <= ep_n:
                buckets[ep].append(sh)
            else:
                orphan.append(sh)
        # sprinkle orphans across episodes contiguously
        for i, sh in enumerate(orphan):
            buckets[(i % ep_n) + 1].append(sh)
        # if some episode empty, rebalance from fullest
        empty = [i for i, v in buckets.items() if not v]
        if empty and shots:
            flat = [sh for i in range(1, ep_n + 1) for sh in buckets[i]]
            buckets = {i: [] for i in range(1, ep_n + 1)}
            for i, sh in enumerate(flat):
                buckets[(i % ep_n) + 1].append(sh)
        ledger = {int(e.get("index") or 0): e for e in (proj.get("episode_ledger") or [])}
        episodes = []
        for ei in range(1, ep_n + 1):
            chunk = buckets.get(ei) or []
            clips = []
            for sh in chunk:
                cid = sh.get("shot_id") or f"E{ei:02d}_{len(clips)+1:02d}"
                clips.append(
                    {
                        "id": cid,
                        "scene_id": sh.get("scene_id") or sh.get("beat_id"),
                        "beat_id": sh.get("beat_id") or sh.get("scene_id"),
                        "shot": sh,
                        "status": "queued",
                        "locked": False,
                        "face_fail_count": 0,
                        "review_fail_count": 0,
                        "assets": {"bg": sh.get("bg_image") or ""},
                        "reviews": {},
                        "rework_feedback": "",
                    }
                )
            meta = ledger.get(ei) or {}
            episodes.append(
                {
                    "index": ei,
                    "title": meta.get("title") or f"第{ei}集",
                    "goal": meta.get("goal") or "",
                    "target_sec": meta.get("target_sec") or proj.get("episode_sec") or 60,
                    "clips": clips,
                    "assemble": "",
                    "status": "queued",
                    "episode_fail_count": 0,
                    "reviews": {},
                }
            )
        # Clips ready; do NOT enqueue all episodes — UI: 点集 → 一键生成该集
        for ep in episodes:
            ep["status"] = "ready"
            for cl in ep["clips"]:
                cl["status"] = "ready"
        proj["episodes"] = episodes
        proj["queue"] = []
        proj["queue_cursor"] = 0
        proj["queue_failures"] = []
        proj["status"] = "ready"
        proj["phase"] = "episodes"
        save_project(self._root(), proj)
        n_clips = sum(len(e["clips"]) for e in episodes)
        runlog.log(
            f"剧本已通过：{ep_n} 集 · {n_scenes} 场 · {n_clips} 片就绪；"
            f"点集进入切片详情，再一键生成该集（定妆+场景BG）",
            kind="video",
        )
        self._sync_novel_pointer(novel_id, proj)
        self._set_run(
            novel_id,
            status="idle",
            step="ready",
            message=f"集列表就绪：{ep_n} 集 · 点集→一键生成",
            progress=40,
            queue_remaining=0,
        )
        return proj

    def _set_run(self, novel_id: str, **fields) -> None:
        novel = self.store.load_novel(novel_id)
        run = dict(novel.get("run") or {})
        run.update(fields)
        run["task"] = "video_pipeline"
        novel["run"] = run
        self.store.save_novel(novel)

    def generate_episode(self, novel_id: str, *, ep: int, force: bool = False) -> dict:
        """Enqueue one episode (storyboard→…→assemble) using cast locks + scene BG; ready to drain."""
        # Sync multi-ep shells from screenplay when list is thin / incomplete
        try:
            snap = load_project(self._root(), novel_id)
            sp_n = int((snap.get("screenplay") or {}).get("episode_count") or 0)
            ep_n = len(snap.get("episodes") or [])
            clip_n = sum(len(e.get("clips") or []) for e in (snap.get("episodes") or []))
            sp_clips = int((snap.get("screenplay") or {}).get("clip_count") or 0)
            if sp_n > ep_n or (sp_clips and clip_n < max(2, sp_clips // 2)):
                self.sync_episodes_from_screenplay(novel_id, force=False)
        except Exception as exc:
            runlog.log(f"同步集列表跳过：{exc}", kind="video")

        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            proj = load_project(self._root(), novel_id)
            sync_workflow(proj)
            # 必须先：模块一→二→三冻结后，才能模块四生成
            require_stage(proj, "generate_images")
            from app.video.workflow import require_completed, require_freeze

            require_completed(proj, "analyze_episodes")
            require_freeze(proj, "shot_table", trying="generate_images")
            require_freeze(proj, "visual_constitution", trying="generate_images")
            self._stabilize_cast_locks(proj, novel)
            episode = None
            for e in proj.get("episodes") or []:
                if int(e.get("index") or 0) == int(ep):
                    episode = e
                    break
            # Allow generate when episode shells already exist (even if confirm/crew was interrupted)
            if not episode:
                if proj.get("status") in {"purifying", "awaiting_script_review", "analyzed", "crew"}:
                    raise RuntimeError("请先按顺序完成：分析小说→提纯→生成人物→场景参考图→分析集")
                raise RuntimeError(f"找不到第 {ep} 集")
            # Bind BG onto each clip before enqueue
            for cl in episode.get("clips") or []:
                shot = dict(cl.get("shot") or {})
                bg_rel, _ = self._resolve_shot_bg(proj, shot, cl)
                if bg_rel:
                    shot["bg_image"] = bg_rel
                    cl["shot"] = shot
                    cl.setdefault("assets", {})["bg"] = bg_rel
            clips = list(episode.get("clips") or [])
            if not clips:
                raise RuntimeError(f"第 {ep} 集尚无切片")
            if proj.get("status") == "crew" and not (proj.get("locks") or {}).get("characters"):
                raise RuntimeError("剧组定妆尚未完成，请稍候或重新「通过剧本」")
            missing_cast = [
                c.get("name")
                for c in (proj.get("locks") or {}).get("characters") or []
                if c.get("name") and not (c.get("ref_images") or [])
            ]
            save_project(self._root(), proj)
        if missing_cast:
            runlog.log(f"第{ep}集生成前补定妆：{missing_cast[:8]}", kind="video")
            try:
                self.ensure_cast_refs(novel_id, missing_only=True, wait=True)
            except Exception as exc:
                runlog.log(f"补定妆未完成（继续生成）：{exc}", kind="video")

        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            episode = None
            for e in proj.get("episodes") or []:
                if int(e.get("index") or 0) == int(ep):
                    episode = e
                    break
            if not episode:
                raise RuntimeError(f"找不到第 {ep} 集")
            clips = list(episode.get("clips") or [])
            # 入队前：短句/弱提示 → 强制 cinematic；再盖审美/运镜章进 shot 参数
            from app.video.look_bind import stamp_look_on_shot
            from app.video.prompt_expand import ensure_cinematic_shot, prompt_needs_cinematic

            scene_by_clip = self._screenplay_scene_by_clip(proj, ep)
            expanded = 0
            blocked: list[str] = []
            for cl in clips:
                shot = dict(cl.get("shot") or {})
                cid = cl.get("id") or "?"
                raw = shot.get("prompt") or shot.get("visual") or ""
                if prompt_needs_cinematic(raw):
                    sc = scene_by_clip.get(str(cid)) or {}
                    ensure_cinematic_shot(
                        shot,
                        crew=self._crew(),
                        scene=sc,
                        note="一键生成本集：短/弱画面强制扩成 cinematic（构图·光影·动作·人物）",
                        use_llm=True,
                        force=True,
                    )
                    expanded += 1
                stamp_look_on_shot(shot, proj=proj, force=True)
                cl["shot"] = shot
                if prompt_needs_cinematic(shot.get("prompt") or shot.get("visual")):
                    blocked.append(cid)
                    cl["prompt_gate"] = {"pass": False, "reason": "提示过弱/过短"}
                else:
                    cl["prompt_gate"] = {
                        "pass": True,
                        "expanded": bool(shot.get("prompt_expanded")),
                        "by": shot.get("prompt_expanded_by") or "",
                    }
            if expanded:
                runlog.log(f"第{ep}集入队前 Agent 扩写提示：{expanded} 片", kind="video")
            if blocked and not force:
                save_project(self._root(), proj)
                raise RuntimeError(
                    f"第{ep}集有 {len(blocked)} 片提示过短（Agent 扩写后仍不足）：{', '.join(blocked[:8])}。"
                    f"请在切片详情点「扩写提示」或勾选强制重生成。"
                )
            pr = dict(proj.get("prompt_review") or {})
            if pr.get("pass") is False and blocked:
                # already raising above
                pass
            extra: list[dict] = []
            n_queued = 0
            for cl in clips:
                has_art = bool((cl.get("assets") or {}).get("clip") or (cl.get("assets") or {}).get("storyboard"))
                if not force and cl.get("status") in {"approved", "rendered"} and has_art:
                    continue
                cid = cl.get("id")
                if not cid:
                    continue
                if not force and (cl.get("prompt_gate") or {}).get("pass") is False:
                    continue
                for step in CLIP_STEPS:
                    extra.append({"ep": int(ep), "clip": cid, "step": step})
                cl["status"] = "queued"
                n_queued += 1
            extra.append({"ep": int(ep), "clip": "*", "step": "assemble"})
            extra.append({"ep": int(ep), "clip": "*", "step": "episode_review"})
            if n_queued == 0 and not force:
                # only assemble/review
                pass
            # Drop leftover steps for this ep (stale assemble-before-storyboard kills the flow)
            cursor = int(proj.get("queue_cursor") or 0)
            old = list(proj.get("queue") or [])
            if cursor > 0 and cursor <= len(old):
                old = old[cursor:]
            kept = [q for q in old if int(q.get("ep") or 0) != int(ep)]
            queue = kept + extra
            proj["queue"] = queue
            proj["queue_cursor"] = 0
            proj["queue_failures"] = [
                f for f in (proj.get("queue_failures") or []) if int(f.get("ep") or 0) != int(ep)
            ]
            proj["error"] = ""
            episode["status"] = "generating"
            proj["status"] = "queued"
            proj["phase"] = "queue"
            proj["generating_ep"] = int(ep)
            save_project(self._root(), proj)
            runlog.log(
                f"一键生成第{ep}集：{n_queued}/{len(clips)} 片入队 · {len(extra)} 步"
                f"（清旧队本集 {len(old) - len(kept)} 项）"
                f"{' · 强制重跑' if force else ''}",
                kind="video",
            )
            self._sync_novel_pointer(novel_id, proj)
            self._set_run(
                novel_id,
                status="idle",
                step="queued",
                message=f"第{ep}集已入队，开始生成",
                progress=45,
                queue_remaining=len(queue) - cursor,
            )
            return proj

    def process_queue(self, novel_id: str, *, max_steps: int = 1) -> dict:
        """Process up to max_steps queue items (default 1 = 一步步)."""
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            if self._heal_ready_status(proj) and proj.get("status") == "ready" and (proj.get("queue") or []):
                proj["status"] = "queued"
            if proj.get("status") not in {"queued", "running_queue", "done", "error", "ready", "crew"}:
                raise RuntimeError(f"当前状态 {proj.get('status')} 不能跑队列（需先确认提纯）")
            if proj.get("status") in {"ready", "crew"} and not (proj.get("queue") or []):
                raise RuntimeError("队列为空：请先在集详情点「一键生成本集」")
            if proj.get("status") == "crew" and (proj.get("queue") or []):
                proj["status"] = "queued"
            if proj.get("status") == "done" and int(proj.get("queue_cursor") or 0) >= len(proj.get("queue") or []):
                return proj
            if proj.get("status") == "error":
                # resume from failed step
                proj["status"] = "running_queue"
            proj["status"] = "running_queue"
            img, tts, vid = get_providers(proj.get("providers"))
            steps = max(1, int(max_steps))
            for _ in range(steps):
                cursor = int(proj.get("queue_cursor") or 0)
                queue = proj.get("queue") or []
                if cursor >= len(queue):
                    proj["status"] = "done"
                    proj["phase"] = "done"
                    break
                item = queue[cursor]
                step_name = str(item.get("step") or "")
                step_label = CLIP_STEP_LABEL.get(step_name, step_name)
                # —— 每步前做一次内存体检：紧张就等，不硬上把机器拖死 ——
                if not self._memory_gate(novel_id, proj, item):
                    proj["status"] = "queued"
                    proj["phase"] = "memory_paused"
                    save_project(self._root(), proj)
                    self._sync_novel_pointer(novel_id, proj)
                    runlog.log("⏸ 内存不足，队列已暂停（进度已保存，恢复后可继续）", kind="error")
                    self._set_run(
                        novel_id,
                        status="idle",
                        step="memory_paused",
                        message="内存不足，队列已暂停；释放内存后点恢复继续",
                        queue_remaining=max(0, len(queue) - cursor),
                        progress=int(100 * cursor / max(1, len(queue))),
                    )
                    return proj
                clip_pct = int(CLIP_STEP_PCT.get(step_name, int(100 * cursor / max(1, len(queue)))))
                q_pct = int(100 * cursor / max(1, len(queue)))
                runlog.log(
                    f"▶ 队列 [{cursor+1}/{len(queue)}] 集{item.get('ep')} 片{item.get('clip')} · {step_label}",
                    kind="video",
                )
                self._set_run(
                    novel_id,
                    status="running",
                    step=step_name,
                    message=f"集{item.get('ep')} 片{item.get('clip')} · {step_label}",
                    episode_index=item.get("ep"),
                    clip_id=item.get("clip"),
                    queue_remaining=max(0, len(queue) - cursor - 1),
                    progress=max(q_pct, clip_pct),
                    clip_progress=clip_pct,
                    clip_step=step_name,
                    clip_step_label=step_label,
                )
                try:
                    self._run_step(proj, item, img, tts, vid)
                    proj["queue_cursor"] = cursor + 1
                    proj["error"] = ""
                    # face reject: skip remaining steps of this clip in the forward queue
                    if item.get("clip") and item.get("clip") != "*":
                        cl_now = self._find_clip(proj, int(item["ep"]), item["clip"])
                        if cl_now and cl_now.get("status") in {
                            "requeued_face",
                            "requeued_review",
                            "face_paused",
                            "review_paused",
                            "image_rejected",
                            "tts_rejected",
                            "clip_rejected",
                        }:
                            self._skip_remaining_clip_steps(proj, int(item["ep"]), item["clip"])
                    if item.get("step") == "episode_review":
                        ep_now = next(
                            (e for e in proj.get("episodes") or [] if int(e.get("index") or 0) == int(item["ep"])),
                            None,
                        )
                        if ep_now and ep_now.get("status") in {"requeued_episode", "episode_paused"}:
                            # cursor already advanced; rework steps appended at end
                            pass
                except Exception as exc:
                    proj["error"] = str(exc)
                    runlog.log(f"✗ 队列步骤失败：{exc}", kind="error")
                    fails = list(proj.get("queue_failures") or [])
                    fails.append(
                        {
                            "ep": item.get("ep"),
                            "clip": item.get("clip"),
                            "step": item.get("step"),
                            "error": str(exc)[:300],
                        }
                    )
                    proj["queue_failures"] = fails[-40:]
                    # 单片失败不再整条队列陪葬：跳过该片剩余步骤，继续跑后续任务。
                    # 以前这里直接 raise → status=error → 后面用户入队的「重绘分镜」永远跑不到。
                    if item.get("clip") and item.get("clip") != "*":
                        cl_fail = self._find_clip(proj, int(item["ep"]), str(item["clip"]))
                        if cl_fail is not None:
                            cl_fail["status"] = "error"
                            cl_fail["render_error"] = str(exc)[:300]
                        proj["queue_cursor"] = cursor + 1
                        self._skip_remaining_clip_steps(proj, int(item["ep"]), str(item["clip"]))
                        proj["status"] = "running_queue"
                        self._set_run(
                            novel_id,
                            status="running",
                            step=item.get("step"),
                            message=f"片 {item.get('clip')} 失败已跳过：{str(exc)[:80]}",
                            error=str(exc),
                            episode_index=item.get("ep"),
                            clip_id=item.get("clip"),
                            queue_remaining=max(0, len(queue) - int(proj.get("queue_cursor") or 0)),
                        )
                        save_project(self._root(), proj)
                        continue
                    proj["status"] = "error"
                    save_project(self._root(), proj)
                    self._sync_novel_pointer(novel_id, proj)
                    self._set_run(
                        novel_id,
                        status="error",
                        step=item.get("step"),
                        message=str(exc),
                        error=str(exc),
                    )
                    raise
                if self._heal_clip_assets_from_disk(proj, novel_id):
                    pass
                save_project(self._root(), proj)
            if int(proj.get("queue_cursor") or 0) >= len(proj.get("queue") or []):
                proj["status"] = "done"
                proj["phase"] = "done"
                fails = [f for f in (proj.get("queue_failures") or []) if True]
                if fails:
                    msg = f"队列跑完，但有 {len(fails)} 个步骤失败：{fails[-1].get('clip')} · {str(fails[-1].get('error'))[:60]}"
                    runlog.log(f"■ 队列结束（{len(fails)} 个失败步骤）", kind="error")
                else:
                    msg = "视频队列完成，可导出"
                    runlog.log("■ 队列全部完成，可导出", kind="video")
                self._set_run(
                    novel_id,
                    status="idle",
                    step="done",
                    message=msg,
                    progress=100,
                    queue_remaining=0,
                    clip_progress=100,
                )
            self._heal_clip_assets_from_disk(proj, novel_id)
            save_project(self._root(), proj)
            self._sync_novel_pointer(novel_id, proj)
            return proj

    def _memory_gate(self, novel_id: str, proj: dict, item: dict) -> bool:
        """跑这一步之前先看内存：够就过，不够就短等，等不到返回 False。

        教训：H3 一次加载能把 47G 物理内存 + 5.9G swap 全部吃穿，
        内核开始疯狂换页 → 整机卡死 → OOM killer 杀服务（用户看到「重启」）。
        与其事后救，不如每步前拦一道。
        """
        try:
            from app.video import memguard
        except Exception:
            return True

        step = str(item.get("step") or "")
        # 重活（成片）额外要求更多余量；轻活（分镜/配音）只要机器不濒危
        need = 8.0 if step in {"render", "assemble"} else 3.0
        waited = 0.0
        logged = False
        while True:
            snap = memguard.snapshot()
            risky = snap["pressure"] == "critical" or snap["mem_available_gib"] < need
            if not risky:
                if logged:
                    runlog.log(f"✔ 内存恢复（可用 {snap['mem_available_gib']:.0f}G），队列继续", kind="video")
                return True
            if waited >= 300.0:
                runlog.log(
                    f"✗ 等待 5 分钟内存仍不足（可用 {snap['mem_available_gib']:.0f}G / "
                    f"需要 {need:.0f}G，swap {snap['swap_pct']:.0f}%），暂停队列",
                    kind="error",
                )
                return False
            if not logged:
                runlog.log(
                    f"⏳ 内存紧张（可用 {snap['mem_available_gib']:.0f}G / 需要 {need:.0f}G，"
                    f"swap {snap['swap_pct']:.0f}%），暂停等待…",
                    kind="error",
                )
                self._set_run(
                    novel_id,
                    status="running",
                    step="memory_wait",
                    message=f"内存紧张，等待释放（可用 {snap['mem_available_gib']:.0f}G）",
                )
                logged = True
            time.sleep(10.0)
            waited += 10.0

    def drain_queue(self, novel_id: str) -> dict:
        """Run remaining queue steps one-by-one until done/error/stop."""
        from app.jobctl import CONTROL, StopJob

        self._set_run(
            novel_id,
            status="running",
            step="queue",
            message="视频队列一片片推进中",
            progress=0,
        )
        while True:
            CONTROL.wait_while_paused(novel_id)
            if CONTROL.should_stop(novel_id):
                self._set_run(novel_id, status="idle", step="stopped", message="用户停止视频队列")
                raise StopJob("用户停止")
            proj = load_project(self._root(), novel_id)
            cursor = int(proj.get("queue_cursor") or 0)
            queue = proj.get("queue") or []
            if cursor >= len(queue) or proj.get("status") == "done":
                return proj
            proj = self.process_queue(novel_id, max_steps=1)
            if proj.get("status") == "error":
                return proj
            if proj.get("status") == "done":
                return proj

    def _find_clip(self, proj: dict, ep: int, clip_id: str) -> dict | None:
        for episode in proj.get("episodes") or []:
            if int(episode.get("index") or 0) != int(ep):
                continue
            for cl in episode.get("clips") or []:
                if cl.get("id") == clip_id:
                    return cl
        return None

    def _clip_step_artifact(self, proj: dict, ep: int, clip_id: str, step: str) -> Path | None:
        """该片某步骤的产物是否真的在磁盘上（返回路径），没有则 None。"""
        cl = self._find_clip(proj, ep, clip_id)
        if not cl:
            return None
        assets = cl.get("assets") or {}
        rel = ""
        if step == "storyboard":
            rel = assets.get("storyboard") or ""
        elif step == "tts":
            rel = assets.get("tts") or ""
        elif step == "render":
            rel = assets.get("clip") or assets.get("video") or ""
        if not rel:
            return None
        try:
            path = video_dir(self._root(), proj["novel_id"]) / str(rel)
        except (KeyError, OSError):
            return None
        try:
            return path if path.is_file() and path.stat().st_size > 0 else None
        except OSError:
            return None

    def _ensure_clip_prereqs(
        self, proj: dict, ep: int, clip_id: str, target_step: str, img, tts, vid, *, depth: int = 0
    ) -> list[str]:
        """自动补齐前置步骤：成片发现没分镜 → 先跑分镜；没配音 → 先跑 TTS。

        修 Bug 3：以前 `render` 直接 raise「成片前无分镜图」把整条队列打成 error，
        用户点「成片」永远失败。现在缺什么补什么，补完继续本步，真正做到一键出片。
        """
        if depth > 3 or target_step not in CLIP_STEPS:
            return []
        idx = CLIP_STEPS.index(target_step)
        done: list[str] = []
        for s in CLIP_STEPS[:idx]:
            if s.endswith("_review"):
                continue
            if self._clip_step_artifact(proj, ep, clip_id, s) is not None:
                continue
            runlog.log(f"片 {clip_id} 缺 {CLIP_STEP_LABEL.get(s, s)}，自动补齐", kind="video")
            self._run_step(proj, {"ep": ep, "clip": clip_id, "step": s}, img, tts, vid)
            done.append(s)
        return done

    def _run_step(self, proj: dict, item: dict, img, tts, vid) -> None:
        novel_id = proj["novel_id"]
        ep = int(item["ep"])
        step = item["step"]
        clip_id = item.get("clip")
        if step == "assemble":
            self._assemble_episode(proj, ep, vid)
            return
        if step == "episode_review":
            self._run_episode_review(proj, ep)
            return
        cl = self._find_clip(proj, ep, clip_id)
        if not cl:
            raise RuntimeError(f"找不到片 {clip_id}")
        if cl.get("locked") and step in {"storyboard", "tts", "render"}:
            runlog.log(f"片 {clip_id} 已锁定，跳过 {step}", kind="video")
            return
        # 缺前置（分镜/配音）就自动补，不再让「成片」直接失败把队列锁死
        if step in {"tts", "render"}:
            self._ensure_clip_prereqs(proj, ep, str(clip_id), step, img, tts, vid)
        folder = clip_dir(self._root(), novel_id, ep, clip_id)
        shot = cl.get("shot") or {}
        shot["target_sec"] = normalize_clip_sec(shot.get("target_sec") or DEFAULT_CLIP_SEC)
        locks = proj.get("locks") or {}
        # 上一步审查反馈注入 prompt/旁白（回修用）
        feedback = (cl.get("rework_feedback") or "").strip()
        if step == "storyboard":
            path = folder / "storyboard.png"
            from app.video.look_bind import stamp_look_on_shot
            from app.video.prompt_expand import ensure_cinematic_shot, prompt_needs_cinematic

            if prompt_needs_cinematic(shot.get("prompt") or shot.get("visual")):
                _ep, sc, _sp = self._find_screenplay_clip(proj, ep, clip_id)
                ensure_cinematic_shot(
                    shot,
                    crew=self._crew(),
                    scene=sc or {},
                    note=(cl.get("manual_rework_note") or "") or "分镜前：短/弱画面强制 cinematic 扩写",
                    use_llm=True,
                    force=True,
                )
            # 审美调色 + 运镜/景别 → 真正写入 prompt / camera / negative
            stamp_look_on_shot(shot, proj=proj, force=True)
            cl["shot"] = shot
            save_project(self._root(), proj)
            prompt = shot.get("prompt") or shot.get("visual") or shot.get("framing") or clip_id
            if feedback:
                prompt = f"{prompt}。修订要求：{feedback}"
            note = (cl.get("manual_rework_note") or shot.get("screenplay_note") or "").strip()
            if note and note not in str(prompt):
                prompt = f"{prompt}。人工意见：{note}"
            # 强制：定妆角色图 + 场景背景（缺则补齐/报错）
            binding = self._force_cast_refs_on_disk(proj, shot, img=img, novel_id=novel_id)
            locks = proj.get("locks") or {}
            cl["face_binding"] = binding
            cl["shot"] = shot
            if binding.get("missing") or not (binding.get("bound") or []):
                cl["status"] = "face_lock_missing"
                raise RuntimeError(
                    f"片 {clip_id} 分镜强制定妆失败：{binding.get('missing') or '无绑定角色'}"
                )
            face_refs = binding.get("bound") or []
            # 多人同框（剧本路径可能没走过切片强校验）：这里再归一一次构图/嘴型，
            # 保证 Flux 提示词里有过肩/中远景 + 谁说话/谁闭嘴。
            if len(face_refs) > 1:
                from app.video.multi_person import enforce_multi_person_composition

                enforce_multi_person_composition(
                    shot,
                    cast=[str(f.get("name") or "") for f in face_refs if f.get("name")],
                    face_ids=[str(f.get("face_id") or "") for f in face_refs if f.get("face_id")],
                    name_en={
                        str(f.get("name")): str(f.get("name_en") or "")
                        for f in face_refs
                        if f.get("name")
                    },
                )
                cl["shot"] = shot
            bg_rel, bg_path = self._resolve_shot_bg(proj, shot, cl)
            if not bg_path:
                raise RuntimeError(
                    f"片 {clip_id} 分镜强制场景背景失败：location={shot.get('location') or shot.get('bg_key') or '—'}"
                )
            shot["bg_image"] = bg_rel
            cl.setdefault("assets", {})["bg"] = bg_rel
            try:
                import shutil

                dest = folder / "bg.png"
                if not dest.exists() or dest.stat().st_mtime < bg_path.stat().st_mtime:
                    shutil.copy2(bg_path, dest)
                cl.setdefault("assets", {})["bg_file"] = str(
                    dest.relative_to(video_dir(self._root(), novel_id))
                )
            except OSError as exc:
                raise RuntimeError(f"片 {clip_id} 无法写入场景 BG：{exc}") from exc
            # 表演分级归一：给 Flux 补齐 start_pose_en / composition_layout / gesture 等字段
            from app.video.performance import normalize_performance, start_pose_clause

            normalize_performance(shot)
            # force same face_id seed so redraw stays on-identity
            seed = (face_refs[0].get("face_id") if face_refs else None) or (locks.get("style") or {}).get("seed", "")
            from app.video.face_weights import (
                REF_ONLY_WEIGHT_DEFAULT,
                bump_weights_on_retry,
                clamp_ref_only,
                default_ip_adapter,
            )

            ip = dict((face_refs[0].get("ip_adapter") if face_refs else None) or {})
            base_ip = default_ip_adapter(faceid_ready=bool(ip.get("faceid_enabled")))
            base_ip.update({k: v for k, v in ip.items() if v is not None})
            # 质检回修：按失败次数抬 RefOnly / FaceID（仍夹区间）
            fails = int(cl.get("face_fail_count") or 0)
            if fails > 0:
                base_ip = bump_weights_on_retry(base_ip, attempt=fails)
            base_ip["weight"] = clamp_ref_only(
                base_ip.get("ref_only_weight") or base_ip.get("weight") or REF_ONLY_WEIGHT_DEFAULT
            )
            base_ip["ref_only_weight"] = base_ip["weight"]
            base_ip.update({"enabled": True, "model": "ip-adapter-sdxl", "required": True})
            ip = base_ip
            # 多人同框标记：Flux 不传单张参考脸，改走「Flux 画动作 + ReActor 按位置换脸」
            ip["multi_person"] = bool(shot.get("is_multi_person")) or len(face_refs) > 1
            if ip["multi_person"]:
                ip["multi_person_slots"] = shot.get("face_swap_slots") or []
                if not str(os.environ.get("AI_VIDEO_MULTI_STRICT") or "").strip():
                    ip["multi_person_strict"] = True
            from app.video.novel_cast import shot_cast_prompt_suffix
            from app.video.prompt_en import has_cjk
            from app.video.prompt_guard import sanitize_shot_prompt, sanitize_visual_prompt
            from app.video.render_spec import compose_image_prompt

            rend = proj.get("render") or {}
            style_id = rend.get("style") or (locks.get("style") or {}).get("visual_style")
            # Flux text prompt: action_desc_en only (+ English cast look). No Face_ID /
            # Scene_ID / Chinese paths — ref images go to IP-Adapter in code.
            action = str(shot.get("action_desc_en") or "").strip()
            if not action or has_cjk(action):
                # 老剧本/规则兜底产出的片没有 action_desc_en：现场让导演 Agent 翻一句
                # 纯英文，而不是直接抛错把整个队列打成 error（否则首帧永远出不来）。
                from app.video.crew import ensure_action_desc_en

                _ep2, sc2, _sp2 = self._find_screenplay_clip(proj, ep, clip_id)
                action = ensure_action_desc_en(
                    self._crew(), shot, scene=sc2 or {}, note=feedback or note
                )
                cl["shot"] = shot
                if action:
                    runlog.log(f"片 {clip_id} 现场补齐英文 action_desc_en", kind="video")
            if not action or has_cjk(action):
                raise RuntimeError(
                    f"片 {clip_id} 缺少纯英文 action_desc_en（导演扩写失败），无法出 Flux 首帧"
                )
            # 生图 Prompt 卫生：过滤数字/百分比/时间/中文 UI/预警界面/文字概念，
            # 并按分镜景别强制构图（中景 medium shot / upper body，避免被参考脸拉成大特写）。
            action_clean = sanitize_visual_prompt(action) or action
            if action_clean != action:
                runlog.log(
                    f"🧹 片 {clip_id} 生图 Prompt 已过滤数字/UI/文字概念（{len(action)}→{len(action_clean)}字）",
                    kind="video",
                )
            bg_hint = " | match the locked scene environment and lighting, one continuous real location"
            if len(face_refs) == 1:
                bg_hint += "; only one person in frame, one face only"
            # 眼神与面部肌肉：不写这一句，Flux 会出一张「有五官但不认识任何事」的脸，
            # 演员再会眨眼也只是蜡像在眨眼。情绪从分镜 emotion/台词里取（见 liveness.py）。
            from app.video.liveness import image_expression_suffix

            expr_suffix = image_expression_suffix(shot)
            # 动作起势（start_pose_en）+ 多人左中右站位（composition_layout）：
            # 首帧就画出「谁说话谁起势、听者看向说话人」，不要双手插兜站桩证件照。
            pose_clause = start_pose_clause(shot)
            pose_suffix = f", {pose_clause}" if pose_clause and pose_clause.lower() not in action_clean.lower() else ""
            # 文本卡动态状态（换装/受伤/场景毁坏）英文叠加；图片仍由 face_id/scene_id 母版锁定
            _bible_overlay = bible_mod.shot_bible_overlay_en(proj.get("story_bible") or {}, shot)
            overlay_suffix = f" | current state: {_bible_overlay}" if _bible_overlay else ""
            prompt_core = sanitize_shot_prompt(
                shot,
                action_clean
                + pose_suffix
                + shot_cast_prompt_suffix(shot, locks)
                + bg_hint
                + expr_suffix
                + overlay_suffix,
            )
            prompt_full = compose_image_prompt(
                prompt_core,
                style=style_id,
                aspect=rend.get("aspect") or (locks.get("style") or {}).get("aspect"),
                video_kind=rend.get("video_kind"),
            )
            if has_cjk(prompt_full):
                raise RuntimeError(
                    f"片 {clip_id} Flux 提示词仍含中文，已中止：{prompt_full[:180]}"
                )
            from app.video.look_bind import shot_negative

            neg = shot_negative(shot, proj=proj, style=style_id)
            gen_kw: dict[str, Any] = {
                "title": clip_id,
                "subtitle": prompt_full[:1800],
                "seed": seed,
                "face_refs": face_refs,
                "ip_adapter": ip,
                "video_root": video_dir(self._root(), novel_id),
            }
            # 审美 negative_suffix → 生图（provider 支持则生效；Flux 走 Avoid 尾巴）
            try:
                import inspect

                if "negative" in inspect.signature(img.generate).parameters:
                    gen_kw["negative"] = neg
            except (TypeError, ValueError):
                pass

            # —— 生成 + 画面硬闸：双脸/叠脸重影/乱码文字/首帧身份<0.55 直接拦截并重绘（最多 3 次） ——
            from app.video.vision_guard import (
                FIRST_FRAME_IDENTITY_MIN,
                identity_gate,
                inspect_image,
                repair_first_frame_identity,
            )

            expected_faces = max(1, len(face_refs))
            _vr = video_dir(self._root(), novel_id)
            id_refs: list[dict[str, Any]] = []
            for _f in face_refs:
                for _rel in _f.get("ref_images") or []:
                    _rp = Path(str(_rel))
                    if not _rp.is_absolute():
                        _rp = _vr / _rp
                    if _rp.is_file():
                        id_refs.append({"name": _f.get("name") or _rp.stem, "path": str(_rp)})
                        break
            meta: dict[str, Any] = {}
            guard: dict[str, Any] = {}
            idgate: dict[str, Any] = {}
            guard_ok = False
            for attempt in range(3):
                gen_kw["seed"] = seed if attempt == 0 else f"{seed or clip_id}:guard{attempt}"
                meta = dict(img.generate(path, **gen_kw) or {})
                if meta.get("multi_person_degraded"):
                    # 没装 ReActor：图已出但脸没锁，明确告警（不要静默当成功）
                    msg = (
                        f"片 {clip_id} 多人同框未换脸（{meta.get('face_swap_error') or 'reactor_missing'}）："
                        "画面可能串脸/双胞胎，请装 ReActor 后重绘。"
                    )
                    runlog.log(f"⚠️ {msg}", kind="video")
                    cl.setdefault("assets", {})["multi_person_warning"] = msg
                if not (meta.get("ip_adapter_applied") or meta.get("face_swap_applied")):
                    if not meta.get("multi_person_degraded"):
                        cl["status"] = "face_lock_missing"
                        raise RuntimeError(f"片 {clip_id} 分镜未应用定妆 IP-Adapter，禁止出图")
                # 禁止 alpha 混合，确保没有 bg_composited 标记
                meta["bg_composited"] = False
                guard = inspect_image(
                    path,
                    expected_faces=expected_faces,
                    alpha_composited=bool(meta.get("bg_composited")),
                )
                meta["image_guard"] = guard
                if guard.get("checked") and not guard.get("ok", True):
                    bad_note = guard.get("notes") or str(guard.get("reasons") or [])
                else:
                    # 首帧身份硬闸：face_cos_ref < 0.55 直接拦截，不进 H3
                    idgate = identity_gate(path, id_refs) if id_refs else {"checked": False, "ok": True, "reasons": []}
                    if idgate.get("checked") and not idgate.get("ok"):
                        runlog.log(
                            f"⛔ 首帧身份硬闸 片 {clip_id}（第{attempt + 1}/3 次，"
                            f"min={idgate.get('min_score')} < {FIRST_FRAME_IDENTITY_MIN}）：{idgate.get('reasons')}",
                            kind="error",
                        )
                        if expected_faces == 1:
                            idgate = repair_first_frame_identity(path, id_refs)
                            if idgate.get("repaired"):
                                meta["identity_repaired"] = True
                    meta["identity_gate"] = idgate
                    if not idgate.get("checked") or idgate.get("ok", True):
                        guard_ok = True
                        break
                    bad_note = (
                        f"首帧身份相似度 {idgate.get('min_score')} < {idgate.get('threshold')}"
                        f"（{idgate.get('reasons')}），已拦截不进入 H3"
                    )
                    guard = {"checked": True, "ok": False, "reasons": list(idgate.get("reasons") or []), "notes": bad_note}
                cl["image_guard_fails"] = int(cl.get("image_guard_fails") or 0) + 1
                runlog.log(
                    f"⛔ 首帧画面硬闸拦截 片 {clip_id}（第{attempt + 1}/3 次，{guard.get('reasons')}）：{bad_note}",
                    kind="error",
                )
                try:
                    if path.is_file():
                        path.replace(path.with_name(f"storyboard.rejected{attempt + 1}.png"))
                except OSError:
                    pass

            if not guard_ok:
                cl.setdefault("assets", {})["storyboard_meta"] = meta
                cl["status"] = "image_rejected"
                review = {
                    "pass": False,
                    "face_ok": True,
                    "notes": f"画面硬闸拦截（{guard.get('reasons')}）：{guard.get('notes') or ''}",
                    "feedback": (
                        "首帧出现双脸/半透明叠脸/乱码文字，已自动拦截重绘；"
                        "保持单人单脸、纯视觉描述、无文字数字与 UI 界面，中景按 medium shot / upper body 构图"
                    ),
                    "rework_step": "storyboard",
                    "image_guard": guard,
                }
                cl.setdefault("reviews", {})["image"] = review
                self._handle_review_reject(proj, ep, cl, review=review, default_step="storyboard")
                return
            # 强制把场景 BG 压进分镜图（成片 LTX 以分镜为输入）
            # 注意：alpha 混合已禁用，避免半透明叠脸重影；此调用恒返回 False。
            if self._composite_scene_bg(path, bg_path):
                meta["bg_composited"] = True
            meta["bg_image"] = bg_rel
            meta["bg_resolved"] = True
            meta["cast_forced"] = True
            meta["face_refs_used"] = [
                {"name": f.get("name"), "face_id": f.get("face_id"), "ref_images": f.get("ref_images")}
                for f in face_refs
            ]
            cl.setdefault("assets", {})["storyboard"] = str(path.relative_to(video_dir(self._root(), novel_id)))
            cl.setdefault("assets", {})["storyboard_meta"] = meta
            cl["status"] = "storyboarded"
            self._maybe_mark_images_stage(proj)
            if not proj.get("cover"):
                proj["cover"] = "cover.png"
        elif step == "image_review":
            binding = cl.get("face_binding") or resolve_cast_refs(shot, locks)
            asset_meta = dict((cl.get("assets") or {}).get("storyboard_meta") or {})
            sb_rel = (cl.get("assets") or {}).get("storyboard") or ""
            sb_path = video_dir(self._root(), novel_id) / sb_rel if sb_rel else None
            # 画面硬闸（双脸套娃/半透明叠脸/乱码文字）：老首帧在此补检，未过直接拦截重绘
            try:
                from app.video.vision_guard import inspect_image

                if sb_path is not None and sb_path.is_file():
                    img_guard = inspect_image(
                        sb_path,
                        expected_faces=max(1, len(binding.get("bound") or []) or 1),
                        alpha_composited=bool(asset_meta.get("bg_composited")),
                    )
                    asset_meta["image_guard"] = img_guard
                    cl.setdefault("assets", {})["storyboard_meta"] = asset_meta
            except Exception:
                asset_meta.setdefault("image_guard", {"checked": False, "ok": True, "reasons": []})
            id_gate: dict[str, Any] = {}
            try:
                from app.video.vision_guard import (
                    identity_gate,
                    repair_first_frame_identity,
                )

                _vr = video_dir(self._root(), novel_id)
                _id_refs: list[dict[str, Any]] = []
                for _f in binding.get("bound") or []:
                    for _rel in _f.get("ref_images") or []:
                        _rp = Path(str(_rel))
                        if not _rp.is_absolute():
                            _rp = _vr / _rp
                        if _rp.is_file():
                            _id_refs.append({"name": _f.get("name") or _rp.stem, "path": str(_rp)})
                            break
                if sb_path is not None and sb_path.is_file() and _id_refs:
                    id_gate = identity_gate(sb_path, _id_refs)
                    if id_gate.get("checked") and not id_gate.get("ok"):
                        if max(1, len(binding.get("bound") or [])) == 1:
                            id_gate_fix = repair_first_frame_identity(sb_path, _id_refs)
                            if id_gate_fix.get("repaired"):
                                asset_meta["identity_repaired"] = True
                                id_gate = id_gate_fix
                    asset_meta["identity_gate"] = id_gate
                    cl.setdefault("assets", {})["storyboard_meta"] = asset_meta
            except Exception:
                id_gate = asset_meta.get("identity_gate") or {}
            try:
                from app.video.face_sim import face_gate_with_paths

                gate = face_gate_with_paths(
                    binding=binding,
                    asset_meta=asset_meta,
                    provider=(proj.get("providers") or {}).get("image") or "placeholder",
                    kind="image",
                    gen_path=sb_path if sb_path and sb_path.is_file() else None,
                    video_root=video_dir(self._root(), novel_id),
                )
                if gate.get("face_match") is not None:
                    asset_meta["face_match"] = gate.get("face_match")
                    asset_meta["face_match_real"] = gate.get("face_match_real")
                    asset_meta["face_match_method"] = gate.get("face_match_method")
                    cl.setdefault("assets", {})["storyboard_meta"] = asset_meta
            except Exception:
                gate = face_gate(
                    binding=binding,
                    asset_meta=asset_meta,
                    provider=(proj.get("providers") or {}).get("image") or "placeholder",
                    kind="image",
                )
            review = crew_mod.image_review(
                self._crew(),
                shot,
                cl.get("assets", {}).get("storyboard", ""),
                face_gate_result=gate,
            )
            img_guard = asset_meta.get("image_guard") or {}
            if not gate.get("pass"):
                review["pass"] = False
                review["face_ok"] = False
                review["rework_step"] = "storyboard"
            elif id_gate.get("checked") and not id_gate.get("ok", True):
                review["pass"] = False
                review["face_ok"] = False
                review["rework_step"] = "storyboard"
                review["notes"] = (
                    (review.get("notes") or "")
                    + f" · 首帧身份低于阈值：min={id_gate.get('min_score')} < {id_gate.get('threshold')}"
                ).strip(" ·")
                review["feedback"] = (
                    "首帧人脸与定妆身份不一致（相似度低于阈值），请重绘或用 ReActor 换脸修复后再进入 H3"
                )
                review["identity_gate"] = id_gate
            elif img_guard.get("checked") and not img_guard.get("ok", True):
                review["pass"] = False
                review["rework_step"] = "storyboard"
                review["notes"] = (
                    (review.get("notes") or "")
                    + f" · 画面硬闸：{img_guard.get('notes') or img_guard.get('reasons')}"
                ).strip(" ·")
                review["feedback"] = (
                    "首帧出现双脸/半透明叠脸/乱码文字，按纯视觉描述重绘：单人单脸、"
                    "无文字数字/UI，中景保持 medium shot / upper body"
                )
                review["image_guard"] = img_guard
            elif str(asset_meta.get("provider") or "").startswith("placeholder") or (
                (proj.get("providers") or {}).get("image") == "placeholder"
            ):
                review["pass"] = True
                note = (review.get("notes") or "").strip()
                review["notes"] = (note + " · " if note else "") + "占位图质量放行（锁脸已过硬闸）"
            else:
                review["pass"] = True if gate.get("pass") else bool(review.get("pass"))
                review["face_ok"] = bool(gate.get("face_ok"))
            review["face_gate"] = gate
            cl.setdefault("reviews", {})["image"] = review
            if not review.get("pass"):
                cl["status"] = "image_rejected"
                self._handle_review_reject(proj, ep, cl, review=review, default_step="storyboard")
                return
            cl["face_fail_count"] = 0
            cl["review_fail_count"] = 0
            cl["rework_feedback"] = ""
            cl["status"] = "image_approved"
        elif step == "tts":
            from app.video.voice_cast import voice_for_shot

            path = folder / "voice.wav"
            lines = "。".join((shot.get("dialogue_beats") if isinstance(shot.get("dialogue_beats"), list) else []) or [])
            if not lines:
                for b in (proj.get("purify") or {}).get("scenes") or (proj.get("purify") or {}).get("beats") or []:
                    if b.get("id") in {shot.get("beat_id"), shot.get("scene_id")}:
                        lines = "。".join(b.get("dialogue_beats") or []) or (b.get("action") or "")
                        break
            if feedback:
                lines = f"{lines}（{feedback}）" if lines else feedback
            # 走位/无台词动作镜头：不锁口型，台词（若有）只作为画外音 voiceover_text；
            # 无台词的走位镜头生成等长静音占位（decode 丢弃 H3 音轨，按 audio_policy 混静音/环境）。
            from app.video.performance import ACTION_TYPES, normalize_performance as _norm_perf

            _norm_perf(shot)
            _ptype = str(shot.get("performance_type") or "")
            _is_action = _ptype in ACTION_TYPES
            if _is_action:
                # 走位/动作镜头的台词只认 shot 自己的画外音，不继承场次 beat 的同屏台词
                lines = str(shot.get("voiceover_text") or shot.get("dialogue") or "").strip()
            sec = normalize_clip_sec(shot.get("target_sec") or DEFAULT_CLIP_SEC)
            # 配音时长要对齐「合法帧数」，不是原始秒数：
            # 6.0s = 144 帧非法 → 实际成片是 141 帧（5.875s）。若配音按 6.0s 录，
            # 到出片时会被再裁 0.125s，正好切掉尾音。这里直接按帧数对齐。
            from app.video.h3_frames import plan_frames

            sec_tts = float(plan_frames(sec)["seconds"])
            if _is_action and not lines:
                # 纯动作/走位无画外音：等长静音占位（不进入 H3 成片音轨，decode 丢弃 H3 自生成音）
                vinfo = {"speaker": None, "source": "silence", "voice": (locks.get("narrator_voice") or "")}
                try:
                    subprocess.run(
                        [
                            "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                            "-i", "anullsrc=r=32000:cl=stereo", "-t", f"{sec_tts:.3f}", str(path),
                        ],
                        check=True, capture_output=True, timeout=60,
                    )
                    tts_meta = {"provider": "silence", "seconds": sec_tts}
                except Exception as exc:
                    tts_meta = {"provider": "silence", "error": str(exc)[:120]}
            else:
                vshot = shot
                if _is_action and not shot.get("speakers") and (shot.get("cast") or []):
                    # 画外音优先用同框角色声线，保持全片同角色同声
                    vshot = {**shot, "speaker": str((shot.get("cast") or [""])[0])}
                vinfo = voice_for_shot(vshot, locks)
                # persist speaker binding on shot so redraw/TTS 重录仍同声
                if vinfo.get("speaker") and not _is_action:
                    shot["speaker"] = vinfo["speaker"]
                shot["tts_voice"] = vinfo["voice"]
                cl["shot"] = shot
                tts_meta = {}
                emo = str(shot.get("emotion") or "")
                try:
                    # EdgeTTSProvider.synthesize 只返回 Path；底层写 .tts.json
                    out = tts.synthesize(path, text=lines or clip_id, seconds=sec_tts, voice=vinfo["voice"], emotion=emo)
                    side = Path(out).with_suffix(".tts.json") if out else path.with_suffix(".tts.json")
                    if side.exists():
                        tts_meta = json.loads(side.read_text(encoding="utf-8"))
                except TypeError:
                    # 老 provider 没有 emotion 参数：退回原签名，别让整集配音卡住
                    tts.synthesize(path, text=lines or clip_id, seconds=sec_tts, voice=vinfo["voice"])
            cl.setdefault("assets", {})["tts"] = str(path.relative_to(video_dir(self._root(), novel_id)))
            cl.setdefault("assets", {})["tts_meta"] = {
                "voice": vinfo["voice"],
                "speaker": vinfo.get("speaker"),
                "source": vinfo.get("source"),
                **{
                    k: tts_meta[k]
                    for k in (
                        "provider",
                        "seconds",
                        "padded_to",
                        "error",
                        "prosody",
                        "break_mode",
                        "ref_voice",
                        "emotion",
                        "instruct",
                        "device",
                        "speech_end",
                        "fit",
                        "fallback_from",
                        "cosyvoice_error",
                    )
                    if k in tts_meta
                },
            }
            cl["status"] = "voiced"
            runlog.log(
                f"🎙 TTS 集{ep} 片{clip_id} · {vinfo.get('speaker') or '旁白'} → {vinfo['voice']}",
                kind="video",
            )
        elif step == "tts_review":
            review = crew_mod.tts_review(self._crew(), cl, shot)
            tts_prov = (proj.get("providers") or {}).get("tts") or "auto"
            tts_path = video_dir(self._root(), novel_id) / (cl.get("assets") or {}).get("tts", "")
            tts_meta = (cl.get("assets") or {}).get("tts_meta") or {}
            voice_ok = bool(tts_meta.get("voice") or shot.get("tts_voice"))
            file_ok = tts_path.exists() and tts_path.stat().st_size > 44
            # 静音配音必须硬驳：文件存在、时长为 6 秒，但一个采样点都没声音时，
            # 出片只会得到「对着空气说话」的镜头，还白白烧掉一次 7 分钟的 H3。
            silent = False
            if file_ok:
                try:
                    from app.video.h3_frames import is_silent

                    silent = is_silent(tts_path)
                except Exception:
                    silent = False
            if silent:
                review["pass"] = False
                review["notes"] = "配音整段静音（edge-tts 回落占位），必须重录 TTS"
                review["silent_audio"] = True
                cl.setdefault("assets", {})["tts_meta"] = {**tts_meta, "silent": True}
                runlog.log(
                    f"❌ TTS 集{ep} 片{clip_id} 静音：{tts_meta.get('error') or '未知原因'}，已驳回重录",
                    kind="video",
                )
            # edge-tts：时长/情绪类 LLM 挑剔不挡片；无声线或无文件才硬驳
            if tts_prov == "placeholder":
                review["pass"] = True
                review["notes"] = ((review.get("notes") or "") + " · 占位TTS放行").strip(" ·")
            elif file_ok and voice_ok and not silent:
                if not review.get("pass"):
                    note = (review.get("notes") or "").strip()
                    review["notes"] = (note + " · " if note else "") + "TTS 已锁定声线并出声，质量意见记录但放行"
                    review["soft_pass"] = True
                review["pass"] = True
            cl.setdefault("reviews", {})["tts"] = review
            if not review.get("pass"):
                cl["status"] = "tts_rejected"
                self._handle_review_reject(proj, ep, cl, review=review, default_step="tts")
                return
            cl["review_fail_count"] = 0
            cl["rework_feedback"] = ""
            cl["status"] = "tts_approved"
        elif step == "render":
            path = folder / "clip.mp4"
            force_render = str(cl.get("status") or "") in {
                "requeued",
                "requeued_review",
                "requeued_face",
                "clip_rejected",
            } or bool(item.get("force"))
            # 磁盘已有成片视频且非强制重跑 → 同步状态并跳过，避免队列卡在重复 render
            if path.is_file() and path.stat().st_size > 1024 and not force_render:
                rel = str(path.relative_to(video_dir(self._root(), novel_id)))
                cl.setdefault("assets", {})["clip"] = rel
                if str(cl.get("status") or "") not in {"approved", "assembled", "done"}:
                    cl["status"] = "rendered"
                self._set_run(
                    novel_id,
                    status="running",
                    step="render",
                    clip_id=clip_id,
                    episode_index=ep,
                    progress=88,
                    clip_progress=88,
                    clip_step="render",
                    clip_step_label="成片视频",
                    message=f"集{ep} 片{clip_id} · 已有成片，跳过",
                )
                runlog.log(f"⏭ 已有成片视频，跳过 render {clip_id}", kind="video")
                return
            self._set_run(
                novel_id,
                status="running",
                step="render",
                clip_id=clip_id,
                episode_index=ep,
                progress=58,
                clip_progress=58,
                clip_step="render",
                clip_step_label="成片视频",
                message=f"集{ep} 片{clip_id} · 腾显存后跑 LTX…",
            )
            # 腾显存给 LTX（写作模型常占 10G+）
            try:
                import urllib.request as _ur

                _ur.urlopen(
                    _ur.Request(
                        "http://127.0.0.1:11434/api/generate",
                        data=json.dumps({"model": "novel-qwen", "keep_alive": 0, "prompt": ""}).encode(),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    ),
                    timeout=15,
                ).read()
            except Exception:
                pass
            self._set_run(
                novel_id,
                status="running",
                step="render",
                clip_id=clip_id,
                episode_index=ep,
                progress=65,
                clip_progress=65,
                clip_step="render",
                clip_step_label="成片视频",
                message=f"集{ep} 片{clip_id} · LTX 成片中…",
            )
            # 成片强制：定妆绑定 + 场景BG 压进分镜后再 LTX
            binding = cl.get("face_binding") or self._force_cast_refs_on_disk(
                proj, shot, img=img, novel_id=novel_id
            )
            cl["face_binding"] = binding
            if binding.get("missing") or not (binding.get("bound") or []):
                raise RuntimeError(f"片 {clip_id} 成片缺少定妆：{binding.get('missing') or '无绑定'}")
            bg_rel, bg_path = self._resolve_shot_bg(proj, shot, cl)
            if bg_rel:
                shot["bg_image"] = bg_rel
                cl.setdefault("assets", {})["bg"] = bg_rel
                cl["shot"] = shot
            sb_rel = (cl.get("assets") or {}).get("storyboard") or ""
            sb = video_dir(self._root(), novel_id) / sb_rel if sb_rel else folder / "storyboard.png"
            if not sb.is_file():
                raise RuntimeError(f"片 {clip_id} 成片前无分镜图，请先重绘分镜")
            if bg_path and bg_path.is_file():
                try:
                    import shutil

                    dest = folder / "bg.png"
                    shutil.copy2(bg_path, dest)
                    cl.setdefault("assets", {})["bg_file"] = str(
                        dest.relative_to(video_dir(self._root(), novel_id))
                    )
                except OSError:
                    pass
                # 禁用 alpha 背景混合：它会让画面出现半透明叠脸重影
                sb_meta0 = dict((cl.get("assets") or {}).get("storyboard_meta") or {})
                sb_meta0["bg_image"] = bg_rel
                sb_meta0["bg_composited"] = False
                cl.setdefault("assets", {})["storyboard_meta"] = sb_meta0
            # —— 成片硬闸：只吃审核通过（画面硬闸 pass）的首帧 + 音频 ——
            sb_meta0 = dict((cl.get("assets") or {}).get("storyboard_meta") or {})
            from app.video.vision_guard import inspect_image

            expected_faces = max(1, len((binding or {}).get("bound") or []))
            guard0 = sb_meta0.get("image_guard")
            if not isinstance(guard0, dict) or not guard0.get("checked"):
                guard0 = inspect_image(
                    sb,
                    expected_faces=expected_faces,
                    alpha_composited=bool(sb_meta0.get("bg_composited")),
                )
                sb_meta0["image_guard"] = guard0
                cl.setdefault("assets", {})["storyboard_meta"] = sb_meta0
            img_review = (cl.get("reviews") or {}).get("image") or {}
            if img_review and not img_review.get("pass", True):
                raise RuntimeError(
                    f"片 {clip_id} 首帧未通过图审（{img_review.get('notes') or 'rejected'}），禁止进入视频阶段"
                )
            if guard0.get("checked") and not guard0.get("ok", True):
                raise RuntimeError(
                    f"片 {clip_id} 首帧未通过画面硬闸（{guard0.get('reasons')}：{guard0.get('notes') or ''}），"
                    "已禁止 H3/LTX 视频生成，请先重绘首帧"
                )
            au = video_dir(self._root(), novel_id) / (cl.get("assets") or {}).get("tts", "")
            sec = normalize_clip_sec(shot.get("target_sec") or DEFAULT_CLIP_SEC)
            # 运镜/审美真正进成片：normalize camera + I2V note（LTX only）
            from app.video.look_bind import i2v_prompt_for_shot
            from app.video.performance import normalize_performance

            normalize_performance(shot)
            cam, i2v_prompt = i2v_prompt_for_shot(
                shot,
                feedback=feedback,
                location=str(shot.get("location") or shot.get("bg_key") or ""),
                proj=proj,
            )
            shot["camera"] = cam
            cl["shot"] = shot
            face_seed = (binding.get("bound") or [{}])[0].get("face_id") or ""
            # 模块四：按分镜表引擎调度（H3 对口型 / LTX 空镜）
            engine = (
                (shot.get("engine") if isinstance(shot, dict) else None)
                or (cam or {}).get("engine")
                or (cl.get("engine") if isinstance(cl, dict) else None)
            )
            if isinstance(cam, dict):
                cam = dict(cam)
                cam.setdefault("engine", engine)
                cam.setdefault("dialogue", shot.get("dialogue") or "")
                cam.setdefault("framing", shot.get("framing") or "")
                cam.setdefault("emotion", shot.get("emotion") or "")
                cam.setdefault("cast", shot.get("cast") or [])
                cam.setdefault("shot_kind", shot.get("shot_kind") or "")
                cam.setdefault("high_risk_closeup", shot.get("high_risk_closeup"))
            meta = vid.render_clip(
                path,
                image=sb if sb.exists() else None,
                audio=au if au.exists() else None,
                seconds=sec,
                title=clip_id,
                seed=face_seed,
                camera=cam or None,
                engine=engine,
            )
            meta = dict(meta or {})
            if not meta.get("ok"):
                msg = str(
                    meta.get("error_message")
                    or meta.get("error")
                    or "LTX 成片失败（已禁止回落 Wan）"
                )
                cl.setdefault("assets", {})["render_meta"] = meta
                cl["status"] = "render_failed"
                raise RuntimeError(f"集{ep} 片{clip_id} · {msg}")
            meta["i2v_prompt"] = i2v_prompt[:500]
            meta["camera_bound"] = {
                "move": cam.get("move"),
                "intensity": cam.get("intensity"),
                "motion_bucket_id": cam.get("motion_bucket_id"),
            }
            eng = str(meta.get("video_engine") or meta.get("provider") or "")
            self._set_run(
                novel_id,
                status="running",
                step="render",
                clip_id=clip_id,
                episode_index=ep,
                progress=88,
                clip_progress=88,
                clip_step="render",
                clip_step_label="成片视频",
                message=f"集{ep} 片{clip_id} · 成片完成（{eng or 'ok'}）",
            )
            sb_meta = (cl.get("assets") or {}).get("storyboard_meta") or {}
            # P2 lip-sync hook (Wav2Lip when AI_VIDEO_WAV2LIP set)
            try:
                from app.video.lip_sync import apply_lip_sync

                lip = apply_lip_sync(clip_mp4=path, audio=au if au.exists() else None)
                meta["lip_sync"] = lip.get("lip_sync") or ("ok" if lip.get("ok") else "reserved")
                meta["lip_sync_meta"] = lip
            except Exception as exc:
                meta["lip_sync"] = "reserved"
                meta["lip_sync_error"] = str(exc)[:160]
            meta["face_ids"] = list(sb_meta.get("face_ids") or [])
            meta["ip_adapter_applied"] = bool(sb_meta.get("ip_adapter_applied"))
            meta["face_match"] = sb_meta.get("face_match", 1.0 if sb_meta.get("ip_adapter_applied") else 0.0)
            # H3/LTX 视频阶段只吃审核通过的首帧 + 音频，不再重复注入人物参考图
            meta["reference_policy"] = "first_frame_plus_audio_only"
            meta["reference_inputs"] = ["storyboard_first_frame", "tts_audio"]
            meta["target_sec"] = sec
            meta["tts_voice"] = (cl.get("assets") or {}).get("tts_meta", {}).get("voice") or shot.get("tts_voice")
            cl.setdefault("assets", {})["clip"] = str(path.relative_to(video_dir(self._root(), novel_id)))
            cl.setdefault("assets", {})["render_meta"] = meta
            cl["status"] = "rendered"
        elif step == "clip_review":
            binding = cl.get("face_binding") or resolve_cast_refs(shot, locks)
            asset_meta = (cl.get("assets") or {}).get("render_meta") or {}
            gate = face_gate(
                binding=binding,
                asset_meta=asset_meta,
                provider=(proj.get("providers") or {}).get("video") or "placeholder",
                kind="clip",
            )
            review = crew_mod.clip_review(self._crew(), cl, face_gate_result=gate)
            if not gate.get("pass"):
                review["pass"] = False
                review["face_ok"] = False
                review["rework_step"] = "storyboard"
            elif str(asset_meta.get("provider") or "").startswith("placeholder") or (
                (proj.get("providers") or {}).get("video") == "placeholder"
            ):
                review["pass"] = True
                note = (review.get("notes") or "").strip()
                review["notes"] = (note + " · " if note else "") + "占位成片质量放行（锁脸已过硬闸）"
            else:
                review["pass"] = True if gate.get("pass") else bool(review.get("pass"))
                review["face_ok"] = bool(gate.get("face_ok"))
            review["face_gate"] = gate
            cl.setdefault("reviews", {})["clip"] = review
            if not review.get("pass"):
                cl["status"] = "clip_rejected"
                self._handle_review_reject(proj, ep, cl, review=review, default_step="render")
                return
            cl["face_fail_count"] = 0
            cl["review_fail_count"] = 0
            cl["rework_feedback"] = ""
            cl["status"] = "approved"
        else:
            raise RuntimeError(f"未知步骤 {step}")

    def _skip_remaining_clip_steps(self, proj: dict, ep: int, clip_id: str) -> None:
        """Advance cursor past remaining forward steps for this clip (until other clip/assemble)."""
        q = proj.get("queue") or []
        cur = int(proj.get("queue_cursor") or 0)
        while cur < len(q):
            item = q[cur]
            if int(item.get("ep") or 0) == int(ep) and item.get("clip") == clip_id:
                cur += 1
                continue
            break
        proj["queue_cursor"] = cur

    def _handle_review_reject(
        self,
        proj: dict,
        ep: int,
        cl: dict,
        *,
        review: dict,
        default_step: str = "storyboard",
    ) -> None:
        """审查不通过 → 反馈写入 clip，并从指定上一步重跑下游。"""
        clip_id = cl.get("id")
        from_step = str(review.get("rework_step") or default_step)
        if from_step not in CLIP_STEPS:
            from_step = default_step if default_step in CLIP_STEPS else "storyboard"
        feedback = (review.get("feedback") or review.get("notes") or "").strip()
        cl["rework_feedback"] = feedback
        is_face = not review.get("face_ok", True) or "变脸" in (review.get("notes") or "")
        if is_face:
            fails = int(cl.get("face_fail_count") or 0) + 1
            cl["face_fail_count"] = fails
            limit = FACE_FAIL_LIMIT
            pause_status = "face_paused"
        else:
            fails = int(cl.get("review_fail_count") or 0) + 1
            cl["review_fail_count"] = fails
            limit = REVIEW_FAIL_LIMIT
            pause_status = "review_paused"
        notes = review.get("notes") or "审查未过"
        runlog.log(
            f"⛔ 审查未过 集{ep} 片{clip_id} · 第{fails}次 ←回修 {from_step}：{notes}",
            kind="error",
        )
        if fails >= limit:
            cl["status"] = pause_status
            cl["paused_reason"] = notes
            runlog.log(f"片 {clip_id} 连续失败 {fails} 次，已暂停", kind="error")
            return
        start = CLIP_STEPS.index(from_step)
        extra = [{"ep": ep, "clip": clip_id, "step": s} for s in CLIP_STEPS[start:]]
        proj.setdefault("queue", []).extend(extra)
        cl["status"] = "requeued_face" if is_face else "requeued_review"
        proj["status"] = "queued"
        runlog.log(f"本片回修入队：集{ep} 片{clip_id} ← {from_step} · {feedback[:80]}", kind="video")

    def _handle_face_reject(
        self,
        proj: dict,
        ep: int,
        cl: dict,
        *,
        from_step: str,
        review: dict,
    ) -> None:
        review = dict(review or {})
        review.setdefault("rework_step", from_step)
        self._handle_review_reject(proj, ep, cl, review=review, default_step=from_step)

    def _assemble_episode(self, proj: dict, ep: int, vid) -> None:
        episode = next((e for e in proj.get("episodes") or [] if int(e.get("index") or 0) == ep), None)
        if not episode:
            raise RuntimeError(f"没有第{ep}集")
        missing = [c["id"] for c in episode.get("clips") or [] if c.get("status") != "approved"]
        if missing:
            # 不硬崩：标状态并让 episode_review 决定回修；合集跳过缺片时仍尽量合成已通过片
            runlog.log(f"⚠ 第{ep}集仍有未过片审：{missing}，合集仅拼已通过片", kind="video")
        paths = []
        root = video_dir(self._root(), proj["novel_id"])
        for c in episode.get("clips") or []:
            if c.get("status") != "approved":
                continue
            rel = (c.get("assets") or {}).get("clip")
            if rel:
                paths.append(root / rel)
        if not paths:
            # 非致命：跳过合集，引导先生片，队列可继续后续步骤
            episode["status"] = "awaiting_clips"
            episode["assemble"] = ""
            episode["assemble_meta"] = {
                "ok": False,
                "skipped": True,
                "reason": "no_approved_clips",
                "message": f"第{ep}集尚无已通过片，请先「一键生成本集」或跑完分镜→配音→成片后再合集",
                "missing_clips": missing,
            }
            runlog.log(
                f"⏭ 第{ep}集合集跳过：无已通过片（{len(missing)} 片未过）。请先生片。",
                kind="video",
            )
            return
        out = root / "episodes" / f"E{ep:02d}" / "episode.mp4"
        polish = dict((proj.get("render") or {}).get("polish") or proj.get("polish") or {})
        sub_style = dict(polish.get("subtitle") or {"preset": polish.get("subtitle_preset") or "plain"})
        # P2: dialogue → SRT/ASS → burn-in + optional BGM
        srt_path = root / "episodes" / f"E{ep:02d}" / "episode.srt"
        try:
            from app.video.subtitles import build_episode_srt

            srt_meta = build_episode_srt(episode, out_path=srt_path, style=sub_style)
        except Exception as exc:
            srt_meta = {"ok": False, "error": str(exc)[:200]}
            srt_path = None  # type: ignore
        assemble_kw = {
            "srt_path": srt_path if srt_path and Path(srt_path).is_file() else None,
            "subtitle_style": sub_style,
            "polish": {
                "bgm_enabled": polish.get("bgm_enabled", True),
                "bgm_volume": float(polish.get("bgm_volume") or 0.22),
                "bgm_path": polish.get("bgm_path") or "",
                "sfx_enabled": bool(polish.get("sfx_enabled")),
                "sfx_volume": float(polish.get("sfx_volume") or 0.35),
            },
        }
        # resolve relative bgm_path under video root
        bp = assemble_kw["polish"].get("bgm_path") or ""
        if bp and not Path(bp).is_file():
            cand = root / bp
            assemble_kw["polish"]["bgm_path"] = str(cand) if cand.is_file() else ""
        if hasattr(vid, "assemble"):
            try:
                meta = vid.assemble(out, paths, **assemble_kw)
            except TypeError:
                try:
                    meta = vid.assemble(out, paths, srt_path=assemble_kw["srt_path"])
                except TypeError:
                    meta = vid.assemble(out, paths)
        else:
            meta = vid.assemble(out, paths)
        meta["missing_clips"] = missing
        meta["srt_meta"] = srt_meta
        if srt_path and Path(srt_path).is_file():
            episode["subtitles"] = str(Path(srt_path).relative_to(root))
        episode["assemble"] = str(out.relative_to(root))
        episode["assemble_meta"] = meta
        episode["status"] = "assembled" if not missing else "assembled_partial"
        tip = f" · 字幕 {srt_meta.get('cues') or 0} 条" if srt_meta.get("cues") else ""
        runlog.log(
            f"合集完成：第{ep}集 · {len(paths)} 片{tip}" + (f" · 缺 {missing}" if missing else ""),
            kind="video",
        )

    def _run_episode_review(self, proj: dict, ep: int) -> None:
        episode = next((e for e in proj.get("episodes") or [] if int(e.get("index") or 0) == ep), None)
        if not episode:
            raise RuntimeError(f"没有第{ep}集")
        review = crew_mod.episode_review(
            self._crew(),
            episode,
            assemble_meta=episode.get("assemble_meta") or {},
        )
        # 规则：有 assemble 且至少 1 片 approved → 本集可过（缺片记 notes，不无限回修）
        missing = [c["id"] for c in episode.get("clips") or [] if c.get("status") != "approved"]
        approved_n = sum(1 for c in episode.get("clips") or [] if c.get("status") == "approved")
        has_assemble = bool(episode.get("assemble"))
        if missing and not (has_assemble and approved_n >= 1):
            review["pass"] = False
            review["rework_clips"] = list(dict.fromkeys((review.get("rework_clips") or []) + missing))
            review["rework_step"] = review.get("rework_step") if review.get("rework_step") != "assemble" else "render"
            review["feedback"] = review.get("feedback") or f"未通过片需回修：{missing}"
            review["notes"] = (review.get("notes") or "") + f" · 缺片/未过审 {missing}"
        elif has_assemble and approved_n >= 1:
            if missing:
                note = (review.get("notes") or "").strip()
                review["notes"] = (note + " · " if note else "") + f"已有合集（{approved_n}片），缺 {missing} 记档放行"
            review["pass"] = True
        episode.setdefault("reviews", {})["episode"] = review
        if review.get("pass"):
            episode["status"] = "approved"
            runlog.log(f"✅ 合集审通过：第{ep}集", kind="video")
            return
        fails = int(episode.get("episode_fail_count") or 0) + 1
        episode["episode_fail_count"] = fails
        notes = review.get("notes") or "合集审未过"
        runlog.log(f"⛔ 合集审未过 第{ep}集 · 第{fails}次：{notes}", kind="error")
        if fails >= REVIEW_FAIL_LIMIT:
            episode["status"] = "episode_paused"
            episode["paused_reason"] = notes
            return
        rework_clips = [c for c in (review.get("rework_clips") or []) if c]
        step = str(review.get("rework_step") or "render")
        extra: list[dict] = []
        if rework_clips:
            from_step = step if step in CLIP_STEPS else "render"
            start = CLIP_STEPS.index(from_step)
            for cid in rework_clips:
                cl = self._find_clip(proj, ep, cid)
                if cl:
                    cl["rework_feedback"] = review.get("feedback") or notes
                    cl["status"] = "requeued_review"
                for s in CLIP_STEPS[start:]:
                    extra.append({"ep": ep, "clip": cid, "step": s})
            extra.append({"ep": ep, "clip": "*", "step": "assemble"})
            extra.append({"ep": ep, "clip": "*", "step": "episode_review"})
        else:
            # 仅重合成 + 再审
            extra = [
                {"ep": ep, "clip": "*", "step": "assemble"},
                {"ep": ep, "clip": "*", "step": "episode_review"},
            ]
        proj.setdefault("queue", []).extend(extra)
        episode["status"] = "requeued_episode"
        proj["status"] = "queued"
        runlog.log(f"合集回修入队：第{ep}集 · clips={rework_clips or ['assemble-only']}", kind="video")

    def load_project_public(self, novel_id: str) -> dict:
        """只读读取（启动自检等场景用，不加锁、不写盘）。"""
        try:
            return load_project(self._root(), novel_id)
        except Exception:
            return {}

    def _purge_pending_clip_items(
        self, proj: dict, ep: int, clip_id: str, *, from_step: str | None = None
    ) -> int:
        """从游标往后删掉该片还没跑的步骤（含历史重复项），返回删掉几条。

        修 Bug 1：刷新/连点会让同一片重复入队（曾出现 56 条重复 7 轮），
        旧的 `render` 排在 `storyboard` 前面，成片先跑必然失败并把队列打成 error。
        """
        q = list(proj.get("queue") or [])
        cur = int(proj.get("queue_cursor") or 0)
        keep = q[:cur]
        dropped = 0
        tail_assemble: list[dict] = []
        for item in q[cur:]:
            same_clip = (
                int(item.get("ep") or 0) == int(ep)
                and str(item.get("clip") or "") == str(clip_id)
                and str(item.get("step") or "") in CLIP_STEPS
            )
            if same_clip:
                if from_step and str(item.get("step")) in CLIP_STEPS:
                    pass
                dropped += 1
                continue
            if (
                int(item.get("ep") or 0) == int(ep)
                and str(item.get("clip") or "") == "*"
                and str(item.get("step") or "") in {"assemble", "episode_review"}
            ):
                tail_assemble.append(item)
                continue
            keep.append(item)
        keep.extend(tail_assemble)
        proj["queue"] = keep
        return dropped

    def clear_queue(self, novel_id: str, *, ep: int | None = None) -> dict:
        """清空队列（可按集过滤）：把卡死的 error/重复任务一次清掉，回到可重跑状态。"""
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            q = list(proj.get("queue") or [])
            cur = int(proj.get("queue_cursor") or 0)
            if ep is None:
                dropped = len(q) - cur
                proj["queue"] = q[:cur]
            else:
                keep = q[:cur]
                dropped = 0
                for item in q[cur:]:
                    if int(item.get("ep") or 0) == int(ep):
                        dropped += 1
                        continue
                    keep.append(item)
                proj["queue"] = keep
            proj["error"] = ""
            proj["queue_failures"] = [
                f
                for f in (proj.get("queue_failures") or [])
                if ep is not None and int(f.get("ep") or 0) != int(ep)
            ]
            for e in proj.get("episodes") or []:
                if ep is not None and int(e.get("index") or 0) != int(ep):
                    continue
                for cl in e.get("clips") or []:
                    if cl.get("status") in {"queued", "requeued", "requeued_review", "requeued_face"}:
                        has_art = bool((cl.get("assets") or {}).get("storyboard") or (cl.get("assets") or {}).get("clip"))
                        cl["status"] = "ready" if has_art else "waiting_for_image"
            if proj.get("status") in {"error", "running_queue", "queued"}:
                proj["status"] = "ready"
            save_project(self._root(), proj)
            self._set_run(
                novel_id,
                status="idle",
                step="queue_cleared",
                message=f"队列已清空（丢弃 {dropped} 条）",
                queue_remaining=0,
                error="",
            )
            runlog.bind(novel_id)
            runlog.log(f"队列已清空：丢弃 {dropped} 条待执行任务{'' if ep is None else f'（第{ep}集）'}", kind="video")
            return {
                "ok": True,
                "dropped": dropped,
                "remaining": max(0, len(proj.get("queue") or []) - int(proj.get("queue_cursor") or 0)),
                "project": costume_view_project(proj),
                "workflow": workflow_status_payload(proj),
            }

    def enqueue_storyboards(self, novel_id: str, *, ep: int | None = None, force: bool = False) -> dict:
        """只排「首帧」步骤（storyboard→image_review），不动配音/成片。

        用于一次把整集缺图补齐：Flux 出图耗时长，但不会触发 H3 成片，
        可以纯后台排队跑。
        """
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            eps = [
                e
                for e in (proj.get("episodes") or [])
                if ep is None or int(e.get("index") or 0) == int(ep)
            ]
            if not eps:
                raise RuntimeError(f"找不到第 {ep} 集" if ep else "还没有集列表")
            q = list(proj.get("queue") or [])
            cur = int(proj.get("queue_cursor") or 0)
            pending = {
                (int(i.get("ep") or 0), str(i.get("clip") or ""))
                for i in q[cur:]
                if str(i.get("clip") or "") not in {"", "*"}
            }
            added: list[str] = []
            for episode in eps:
                ei = int(episode.get("index") or 0)
                for cl in episode.get("clips") or []:
                    cid = str(cl.get("id") or "")
                    if not cid:
                        continue
                    has_sb = bool((cl.get("assets") or {}).get("storyboard"))
                    if has_sb and not force:
                        continue
                    if (ei, cid) in pending:
                        continue
                    q.append({"ep": ei, "clip": cid, "step": "storyboard"})
                    q.append({"ep": ei, "clip": cid, "step": "image_review"})
                    cl["status"] = "queued"
                    added.append(cid)
            if not added:
                return {
                    "ok": True,
                    "queued": 0,
                    "message": "所有片都已有首帧",
                    "project": costume_view_project(proj),
                    "workflow": workflow_status_payload(proj),
                }
            proj["queue"] = q
            proj["status"] = "queued"
            proj["error"] = ""
            episode_status = {}
            for episode in eps:
                episode["status"] = "generating"
                episode_status[int(episode.get("index") or 0)] = "generating"
            save_project(self._root(), proj)
            runlog.bind(novel_id)
            label = f"第{ep}集" if ep else "全部集"
            runlog.log(f"首帧排队：{label} {len(added)} 片（只跑分镜，不碰配音/成片）", kind="video")
            self._set_run(
                novel_id,
                status="idle",
                step="queued",
                message=f"{len(added)} 片首帧已入队，后台出图中",
                progress=45,
                queue_remaining=len(q) - cur,
            )
            return {
                "ok": True,
                "queued": len(added),
                "clips": added,
                "remaining": len(q) - cur,
                "project": costume_view_project(proj),
                "workflow": workflow_status_payload(proj),
            }

    def enqueue_renders(self, novel_id: str, *, ep: int | None = None, force: bool = False) -> dict:
        """批量排「成片」：缺配音的先补 TTS（由 _ensure_clip_prereqs 自动做），再出片。"""
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            eps = [
                e
                for e in (proj.get("episodes") or [])
                if ep is None or int(e.get("index") or 0) == int(ep)
            ]
            if not eps:
                raise RuntimeError(f"找不到第 {ep} 集" if ep else "还没有集列表")
            q = list(proj.get("queue") or [])
            cur = int(proj.get("queue_cursor") or 0)
            pending = {
                (int(i.get("ep") or 0), str(i.get("clip") or ""))
                for i in q[cur:]
                if str(i.get("clip") or "") not in {"", "*"}
            }
            added: list[str] = []
            skipped: list[str] = []
            for episode in eps:
                ei = int(episode.get("index") or 0)
                for cl in episode.get("clips") or []:
                    cid = str(cl.get("id") or "")
                    if not cid:
                        continue
                    assets = cl.get("assets") or {}
                    if not assets.get("storyboard") and not force:
                        skipped.append(cid)
                        continue
                    if assets.get("clip") and not force:
                        continue
                    if (ei, cid) in pending:
                        continue
                    q.append({"ep": ei, "clip": cid, "step": "render"})
                    q.append({"ep": ei, "clip": cid, "step": "clip_review"})
                    cl["status"] = "queued"
                    added.append(cid)
            if not added:
                return {
                    "ok": True,
                    "queued": 0,
                    "message": "没有需要出片的片段（都已有成片，或缺首帧）",
                    "skipped": skipped[:20],
                    "project": costume_view_project(proj),
                    "workflow": workflow_status_payload(proj),
                }
            # 尾部补一次合集
            for episode in eps:
                ei = int(episode.get("index") or 0)
                if not any(
                    int(i.get("ep") or 0) == ei and i.get("clip") == "*" and i.get("step") == "assemble"
                    for i in q[cur:]
                ):
                    q.append({"ep": ei, "clip": "*", "step": "assemble"})
                    q.append({"ep": ei, "clip": "*", "step": "episode_review"})
            proj["queue"] = q
            proj["status"] = "queued"
            proj["error"] = ""
            for episode in eps:
                episode["status"] = "generating"
            save_project(self._root(), proj)
            runlog.bind(novel_id)
            runlog.log(
                f"成片排队：{len(added)} 片（缺配音会自动先补 TTS）；跳过无首帧 {len(skipped)} 片",
                kind="video",
            )
            self._set_run(
                novel_id,
                status="idle",
                step="queued",
                message=f"{len(added)} 片成片已入队",
                progress=55,
                queue_remaining=len(q) - cur,
            )
            return {
                "ok": True,
                "queued": len(added),
                "clips": added,
                "skipped": skipped[:20],
                "remaining": len(q) - cur,
                "project": costume_view_project(proj),
                "workflow": workflow_status_payload(proj),
            }

    def retry_clip(
        self,
        novel_id: str,
        *,
        ep: int,
        clip_id: str,
        from_step: str = "storyboard",
        note: str = "",
    ) -> dict:
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            cl = self._find_clip(proj, ep, clip_id)
            if not cl:
                raise RuntimeError("找不到该片")
            if from_step not in CLIP_STEPS:
                raise RuntimeError("from_step 无效")
            suggestion = (note or "").strip()
            if suggestion:
                # 人工建议优先；写入 clip，storyboard/tts 步骤会拼进 prompt/台词
                prev = (cl.get("rework_feedback") or "").strip()
                cl["rework_feedback"] = suggestion
                cl["manual_rework_note"] = suggestion
                if prev and prev != suggestion:
                    cl["rework_feedback_prev"] = prev
            # 从分镜起重跑：短/弱画面强制 cinematic 扩写（不改台词）
            if from_step == "storyboard":
                from app.video.prompt_expand import ensure_cinematic_shot, prompt_needs_cinematic

                shot = dict(cl.get("shot") or {})
                if prompt_needs_cinematic(shot.get("prompt") or shot.get("visual")):
                    _e, sc, _c = self._find_screenplay_clip(proj, ep, clip_id)
                    ensure_cinematic_shot(
                        shot,
                        crew=self._crew(),
                        scene=sc or {},
                        note=suggestion or "再生成本片：短/弱画面强制 cinematic 扩写",
                        use_llm=True,
                        force=True,
                    )
                    cl["shot"] = shot
            extra = [{"ep": ep, "clip": clip_id, "step": s} for s in CLIP_STEPS[CLIP_STEPS.index(from_step) :]]
            # 插在本片原有的待执行位置，而不是盲append到队尾：
            # 否则旧的重叠任务（尤其是排在后面的 render）会先跑、先失败，队列直接锁死。
            dropped = self._purge_pending_clip_items(proj, ep, clip_id)
            q = list(proj.get("queue") or [])
            cur = int(proj.get("queue_cursor") or 0)
            # 历史队列被裁剪后 cursor 可能大于 len(queue)：夹紧，否则新入队的重跑任务
            # 永远落在 cursor 之前，process_queue 直接判 done 不执行。
            if cur > len(q):
                cur = len(q)
                proj["queue_cursor"] = cur
            # 该集已有尾部合集就不再重复追加
            has_assemble = any(
                int(i.get("ep") or 0) == int(ep) and i.get("clip") == "*" and i.get("step") == "assemble"
                for i in q[cur:]
            )
            if not has_assemble:
                extra.append({"ep": ep, "clip": "*", "step": "assemble"})
                extra.append({"ep": ep, "clip": "*", "step": "episode_review"})
            q[cur:cur] = extra
            proj["queue"] = q
            cl["status"] = "requeued"
            cl.pop("render_error", None)
            proj["error"] = ""
            proj["queue_failures"] = [
                f
                for f in (proj.get("queue_failures") or [])
                if not (int(f.get("ep") or 0) == int(ep) and str(f.get("clip")) == str(clip_id))
            ]
            proj["status"] = "queued"
            save_project(self._root(), proj)
            tip = f" · 建议：{suggestion[:80]}" if suggestion else ""
            if dropped:
                runlog.log(f"重跑前清理重复任务 {dropped} 条（集{ep} 片{clip_id}）", kind="video")
            runlog.log(f"重跑入队：集{ep} 片{clip_id} 从 {from_step}{tip}", kind="video")
            return proj

    def _screenplay_scene_by_clip(self, proj: dict, ep: int) -> dict[str, dict]:
        """Map clip_id → scene dict for one episode (Agent expand context)."""
        out: dict[str, dict] = {}
        sp = proj.get("screenplay") or {}
        for episode in sp.get("episodes") or []:
            if int(episode.get("index") or 0) != int(ep):
                continue
            for scene in episode.get("scenes") or []:
                for clip in scene.get("clips") or []:
                    cid = str(clip.get("id") or "")
                    if cid:
                        out[cid] = scene
        return out

    def _find_screenplay_clip(self, proj: dict, ep: int, clip_id: str) -> tuple[dict | None, dict | None, dict | None]:
        sp = proj.get("screenplay") or {}
        for episode in sp.get("episodes") or []:
            if int(episode.get("index") or 0) != int(ep):
                continue
            for scene in episode.get("scenes") or []:
                for clip in scene.get("clips") or []:
                    if str(clip.get("id") or "") == str(clip_id):
                        return episode, scene, clip
        return None, None, None

    def save_screenplay(self, novel_id: str, screenplay: dict) -> dict:
        """Persist edited video screenplay (集→场→片)."""
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            if not isinstance(screenplay, dict) or not screenplay.get("episodes"):
                raise RuntimeError("screenplay 无效：需要 episodes")
            screenplay = dict(screenplay)
            screenplay["format"] = "video_screenplay"
            clip_n = 0
            for ep in screenplay.get("episodes") or []:
                n = 0
                for sc in ep.get("scenes") or []:
                    n += len(sc.get("clips") or [])
                ep["clip_count"] = n
                clip_n += n
            screenplay["clip_count"] = clip_n
            screenplay["episode_count"] = len(screenplay.get("episodes") or [])
            proj["screenplay"] = screenplay
            save_project(self._root(), proj)
            runlog.log(
                f"剧本已保存：{screenplay['episode_count']} 集 · {clip_n} 片",
                kind="video",
            )
            return proj

    def update_screenplay_clip(
        self,
        novel_id: str,
        *,
        ep: int,
        clip_id: str,
        visual: str | None = None,
        dialogue: str | None = None,
        target_sec: float | None = None,
        note: str = "",
        rewrite: bool = False,
        expand: bool = False,
        regenerate: bool = False,
        from_step: str = "storyboard",
    ) -> dict:
        """Edit one screenplay clip; optional LLM rewrite/expand; optional queue regen."""
        from app.video.face_lock import normalize_clip_sec
        from app.video.prompt_expand import expand_shot_inplace, llm_expand_clip, prompt_too_short

        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            self._ensure_screenplay(proj, save=False)
            episode, scene, clip = self._find_screenplay_clip(proj, ep, clip_id)
            if not clip:
                raise RuntimeError("剧本中找不到该片")
            suggestion = (note or "").strip()
            if rewrite and suggestion:
                rewritten = crew_mod.rewrite_screenplay_clip(
                    self._crew(), clip, note=suggestion, scene=scene or {}
                )
                clip.clear()
                clip.update(rewritten)
            elif expand:
                if visual is not None:
                    clip["visual"] = visual
                if dialogue is not None:
                    clip["dialogue"] = dialogue
                if target_sec is not None:
                    clip["target_sec"] = normalize_clip_sec(target_sec)
                if suggestion:
                    clip["note"] = suggestion
                expanded = llm_expand_clip(
                    self._crew(), clip, scene=scene or {}, note=suggestion or "自动扩写视觉+景别+运镜"
                )
                clip.clear()
                clip.update(expanded)
            else:
                if visual is not None:
                    clip["visual"] = visual
                if dialogue is not None:
                    clip["dialogue"] = dialogue
                if target_sec is not None:
                    clip["target_sec"] = normalize_clip_sec(target_sec)
                if suggestion:
                    clip["note"] = suggestion
            # Sync into queued episode clip shot if already built
            live = self._find_clip(proj, ep, clip_id)
            if live is not None:
                shot = dict(live.get("shot") or {})
                visual_t = (clip.get("visual") or "").strip()
                dialogue_t = (clip.get("dialogue") or "").strip()
                prompt = visual_t or (clip.get("prompt") or "")
                if dialogue_t and dialogue_t not in prompt:
                    prompt = f"{prompt}. Dialogue: {dialogue_t}" if prompt else f"Dialogue: {dialogue_t}"
                shot["visual"] = visual_t
                shot["dialogue"] = dialogue_t
                shot["prompt"] = prompt or shot.get("prompt") or ""
                shot["target_sec"] = normalize_clip_sec(clip.get("target_sec") or 10)
                if clip.get("emotion"):
                    shot["emotion"] = clip.get("emotion")
                if clip.get("framing"):
                    shot["framing"] = clip.get("framing")
                if clip.get("suggested_move"):
                    shot["suggested_move"] = clip.get("suggested_move")
                    shot["movement"] = clip.get("suggested_move")
                if suggestion:
                    shot["screenplay_note"] = suggestion
                    live["manual_rework_note"] = suggestion
                    live["rework_feedback"] = suggestion
                if expand or prompt_too_short(shot.get("prompt") or shot.get("visual")):
                    expand_shot_inplace(shot, force=True)
                    clip["visual"] = shot.get("visual") or clip.get("visual")
                    clip["prompt"] = shot.get("prompt")
                    clip["framing"] = shot.get("framing") or clip.get("framing")
                    clip["suggested_move"] = shot.get("suggested_move") or clip.get("suggested_move")
                live["shot"] = shot
                live["prompt_gate"] = {
                    "pass": not prompt_too_short(shot.get("prompt") or shot.get("visual")),
                    "expanded": True,
                }
            save_project(self._root(), proj)
            tip = "扩写" if expand else ("重写" if rewrite else "保存")
            runlog.log(f"剧本片{tip}：集{ep} {clip_id}", kind="video")
            if regenerate:
                if live is None:
                    raise RuntimeError("尚未开拍建队列，请先确认提纯；剧本已保存")
                if from_step not in CLIP_STEPS:
                    raise RuntimeError("from_step 无效")
                # 再生成本片：未手动扩写时，短/弱画面仍强制 cinematic（不改台词）
                if from_step == "storyboard" and not expand:
                    from app.video.prompt_expand import ensure_cinematic_shot, prompt_needs_cinematic

                    shot = dict(live.get("shot") or {})
                    if prompt_needs_cinematic(shot.get("prompt") or shot.get("visual") or clip.get("visual")):
                        ensure_cinematic_shot(
                            shot,
                            crew=self._crew(),
                            scene=scene or {},
                            note=suggestion or "再生成本片：短/弱画面强制 cinematic 扩写",
                            use_llm=True,
                            force=True,
                        )
                        # sync visual back; keep dialogue
                        dlg = clip.get("dialogue")
                        if shot.get("visual"):
                            clip["visual"] = shot.get("visual")
                        if shot.get("prompt"):
                            clip["prompt"] = shot.get("prompt")
                        if dlg is not None:
                            shot["dialogue"] = dlg
                            clip["dialogue"] = dlg
                        live["shot"] = shot
                extra = [
                    {"ep": ep, "clip": clip_id, "step": s}
                    for s in CLIP_STEPS[CLIP_STEPS.index(from_step) :]
                ]
                extra.append({"ep": ep, "clip": "*", "step": "assemble"})
                extra.append({"ep": ep, "clip": "*", "step": "episode_review"})
                proj.setdefault("queue", []).extend(extra)
                live["status"] = "requeued"
                proj["status"] = "queued"
                save_project(self._root(), proj)
                runlog.log(f"剧本片再生成入队：集{ep} {clip_id} ← {from_step}", kind="video")
            return proj

    def rewrite_episode(self, novel_id: str, *, ep: int, note: str = "") -> dict:
        """导演按本集时长重规划片数/秒数/提示词，写回 screenplay 并重建本集生产切片。"""
        with self._lock(novel_id):
            novel_chk = self.store.load_novel(novel_id)
            if normalize_format((novel_chk.get("meta") or {}).get("format")) == FORMAT_SHORT_DRAMA:
                # 短剧：必须先有已人工确认的逐场剧本，不能绕过审稿直接切片
                proj_chk = load_project(self._root(), novel_id)
                sc = next(
                    (
                        x
                        for x in (proj_chk.get("episode_scripts") or [])
                        if isinstance(x, dict) and int(x.get("episode") or 0) == int(ep or 0)
                    ),
                    None,
                )
                if not (sc and sc.get("scenes") and sc.get("confirmed")):
                    raise RuntimeError("短剧切片前请先在「逐场剧本」页生成并人工确认本集剧本。")
            proj = load_project(self._root(), novel_id)
            self._ensure_screenplay(proj, save=False)
            sp = dict(proj.get("screenplay") or {})
            episodes = list(sp.get("episodes") or [])
            target = None
            for i, e in enumerate(episodes):
                if int(e.get("index") or 0) == int(ep):
                    target = e
                    idx = i
                    break
            if target is None:
                raise RuntimeError(f"剧本中找不到第 {ep} 集")
            # 大纲里的「肉」要喂给导演：本集原文（集解析切出来的那一份）、摘要、冲突、
            # 人物/场景清单。只给标题的话导演只能瞎编，或者干脆切出 0 片。
            target = dict(target)
            outline = proj.get("episode_outline") or (proj.get("purify") or {}).get("episode_outline") or {}
            outline_ep = next(
                (e for e in (outline.get("episodes") or []) if int(e.get("index") or 0) == int(ep)), None
            ) or {}
            shell = next(
                (e for e in (proj.get("episodes") or []) if int(e.get("index") or 0) == int(ep)), None
            ) or {}
            for k in ("summary", "core_conflict", "hook", "target_sec", "chapters", "source_text"):
                v = outline_ep.get(k) or shell.get(k)
                if v not in (None, "", []):
                    target.setdefault(k, v)
                    if k == "source_text" or not target.get(k):
                        target[k] = v
            if not target.get("source_text"):
                raise RuntimeError(
                    f"第 {ep} 集没有原文（集解析没切到这一集）。请回「③集解析」重新生成大纲与原文切分。"
                )
            target.setdefault("cast", [c.get("name") for c in (proj.get("locks") or {}).get("characters") or [] if c.get("name")])
            target.setdefault("locations", [l.get("name") for l in (proj.get("locks") or {}).get("locations") or [] if l.get("name")])
            if not (target.get("scenes") or []):
                # 大纲只有摘要：先给它一场壳，让导演有地方往外长片
                target["scenes"] = [
                    {
                        "id": "SC01",
                        "title": outline_ep.get("title") or target.get("title") or f"第{ep}集",
                        "location": (target.get("locations") or [""])[0],
                        "cast": list(target.get("cast") or []),
                        "summary": target.get("summary") or "",
                        "clips": [],
                    }
                ]
            plan = dict(proj.get("episode_plan") or {})
            ep_sec = int(
                proj.get("episode_sec")
                or plan.get("episode_sec")
                or (proj.get("duration") or {}).get("episode_sec")
                or target.get("target_sec")
                or 60
            )
            clip_sec = int(plan.get("clip_sec") or sp.get("clip_sec") or 10)
            # 参考建议可传；真正片数由导演 Agent 按 ep_sec 定
            clips_hint = plan.get("clips_per_episode_suggest") or plan.get("clips_per_episode")
            try:
                clips_hint = int(clips_hint) if clips_hint is not None else None
            except (TypeError, ValueError):
                clips_hint = None
            rewritten = crew_mod.rewrite_screenplay_episode(
                self._crew(),
                target,
                note=note or "",
                clips_target=clips_hint,
                clip_sec=clip_sec,
                episode_sec=ep_sec,
                densify=True,
            )
            if not rewritten.get("densified"):
                raise RuntimeError(
                    "导演 Agent 没返回可用的场次（本地模型未连接或输出为空）。"
                    "请确认设置里的模型在线后再点「生成本集剧本并切片」。"
                )
            episodes[idx] = rewritten
            sp["episodes"] = episodes
            sp["clip_count"] = sum(int(e.get("clip_count") or 0) for e in episodes)
            sp["episode_sec"] = ep_sec
            proj["screenplay"] = sp
            # 重建本集生产 clips（片数可能变多，不能只按旧 id 对齐）
            live = next((e for e in (proj.get("episodes") or []) if int(e.get("index") or 0) == int(ep)), None)
            if live is None:
                live = {"index": int(ep), "title": rewritten.get("title") or f"第{ep}集", "clips": []}
                proj.setdefault("episodes", []).append(live)
            prev_by_id = {str(c.get("id") or ""): c for c in (live.get("clips") or [])}
            new_clips = []
            for sc in rewritten.get("scenes") or []:
                for src in sc.get("clips") or []:
                    cid = str(src.get("id") or "")
                    old = prev_by_id.get(cid) or {}
                    shot = dict(old.get("shot") or {})
                    for k in ("visual", "dialogue", "framing", "emotion", "target_sec", "cast", "location", "suggested_move"):
                        if src.get(k) is not None:
                            shot[k] = src.get(k)
                    prompt = (src.get("prompt") or src.get("visual") or shot.get("prompt") or "").strip()
                    dlg = (src.get("dialogue") or "").strip()
                    if dlg and dlg not in prompt:
                        prompt = f"{prompt}. Dialogue: {dlg}" if prompt else f"Dialogue: {dlg}"
                    shot["prompt"] = prompt
                    shot["scene_id"] = sc.get("id")
                    shot["shot_id"] = cid
                    shot["episode"] = int(ep)
                    if src.get("note"):
                        shot["screenplay_note"] = src.get("note")
                    assets = dict(old.get("assets") or {})
                    if src.get("bg_image"):
                        assets["bg"] = src.get("bg_image")
                    new_clips.append(
                        {
                            "id": cid,
                            "scene_id": sc.get("id"),
                            "beat_id": sc.get("id"),
                            "shot": shot,
                            "status": old.get("status") if (old.get("assets") or {}).get("clip") else "ready",
                            "locked": bool(old.get("locked")),
                            "face_fail_count": int(old.get("face_fail_count") or 0),
                            "review_fail_count": int(old.get("review_fail_count") or 0),
                            "assets": assets,
                            "reviews": old.get("reviews") or {},
                            "rework_feedback": old.get("rework_feedback") or "",
                            "manual_rework_note": src.get("note") or old.get("manual_rework_note") or "",
                        }
                    )
            live["clips"] = new_clips
            live["title"] = rewritten.get("title") or live.get("title") or f"第{ep}集"
            live["target_sec"] = rewritten.get("target_sec") or ep_sec
            live.setdefault("reviews", {})["rewrite"] = {
                "note": rewritten.get("rewrite_note") or note,
                "clips": rewritten.get("clip_count") or len(new_clips),
                "planned_by": rewritten.get("planned_by") or "director_agent",
            }
            save_project(self._root(), proj)
            runlog.log(
                f"集重写：第{ep}集 · {len(new_clips)} 片 · 时长{ep_sec}s"
                + (f" · 建议：{(note or '')[:60]}" if note else ""),
                kind="video",
            )
            return proj

    def review_episode(self, novel_id: str, *, ep: int, note: str = "") -> dict:
        """审查单集剧本切片，结果写入 episode.reviews.screenplay。"""
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            self._ensure_screenplay(proj, save=False)
            sp_ep = None
            for e in (proj.get("screenplay") or {}).get("episodes") or []:
                if int(e.get("index") or 0) == int(ep):
                    sp_ep = e
                    break
            if sp_ep is None:
                raise RuntimeError(f"剧本中找不到第 {ep} 集")
            live = next((e for e in (proj.get("episodes") or []) if int(e.get("index") or 0) == int(ep)), None)
            review = crew_mod.review_screenplay_episode(
                self._crew(), sp_ep, prod_episode=live or {}, note=note or ""
            )
            # mark problem clips
            bad = {str(x) for x in (review.get("fix_clips") or []) if x}
            for issue in review.get("issues") or []:
                if isinstance(issue, dict) and issue.get("clip_id"):
                    bad.add(str(issue["clip_id"]))
            if live:
                for cl in live.get("clips") or []:
                    cid = str(cl.get("id") or "")
                    if cid in bad:
                        cl["review_flag"] = "issue"
                    elif cl.get("review_flag") == "issue":
                        cl.pop("review_flag", None)
                live.setdefault("reviews", {})["screenplay"] = review
            sp_ep = dict(sp_ep)
            sp_ep["review"] = review
            # write back into screenplay
            eps = list((proj.get("screenplay") or {}).get("episodes") or [])
            for i, e in enumerate(eps):
                if int(e.get("index") or 0) == int(ep):
                    eps[i] = {**e, "review": review}
                    break
            sp = dict(proj.get("screenplay") or {})
            sp["episodes"] = eps
            proj["screenplay"] = sp
            save_project(self._root(), proj)
            runlog.log(
                f"集审查：第{ep}集 · {'过' if review.get('pass') else '驳'} · 分{review.get('score')}"
                f" · 问题{(review.get('issues') or [])[:3]}",
                kind="video",
            )
            return {"project": costume_view_project(proj), "review": review, "ep": ep}

    def review_all_episodes(self, novel_id: str, *, note: str = "") -> dict:
        """全集审查：逐集 review_episode，汇总。

        0 片（待填剧本）或模型不可用时不写「审驳」结果，直接报错说明原因，
        避免把「没审成」误存成 30 集全被驳回。
        """
        proj = load_project(self._root(), novel_id)
        self._ensure_screenplay(proj, save=False)
        sp_eps = [
            e
            for e in (proj.get("screenplay") or {}).get("episodes") or []
            if int(e.get("index") or 0) > 0
        ]
        indices = [int(e.get("index") or 0) for e in sp_eps]
        if not indices:
            indices = [int(e.get("index") or 0) for e in (proj.get("episodes") or []) if int(e.get("index") or 0) > 0]
        if not indices:
            raise RuntimeError("还没有可审查的集：请先完成集解析（分集大纲）。")

        def _sp_clip_count(ep: dict) -> int:
            n = len(list(ep.get("clips") or []))
            for sc in ep.get("scenes") or []:
                n += len(list(sc.get("clips") or []))
            return n

        if sp_eps and all(_sp_clip_count(e) == 0 for e in sp_eps):
            raise RuntimeError(
                f"{len(sp_eps)} 集剧本都还是 0 片（待填剧本），没法审查。"
                "请先在「切片对镜」逐集生成本集剧本，再点「全集审查」。"
            )
        # 只审有剧本的集；0 片的集记为 skipped，不算「错误」也不算「驳回」
        ready_idx = [int(e.get("index") or 0) for e in sp_eps if _sp_clip_count(e) > 0] or list(indices)
        skipped = [ei for ei in indices if ei not in set(ready_idx)]
        results = []
        for ei in ready_idx:
            try:
                out = self.review_episode(novel_id, ep=ei, note=note)
                results.append({"ep": ei, "review": out.get("review")})
            except RuntimeError as exc:
                results.append({"ep": ei, "error": str(exc)})
        passed = sum(1 for r in results if (r.get("review") or {}).get("pass"))
        errors = [r for r in results if r.get("error")]
        if errors and len(errors) == len(results):
            # 一集都没审成：通常审查模型没起来。不落盘，直接把原因抛给界面。
            raise RuntimeError(f"全集审查未执行：{errors[0]['error']}")
        summary = {
            "pass": passed == len(results) and len(results) > 0,
            "passed": passed,
            "total": len(results),
            "reviewed": len(results),
            "errors": len(errors),
            "skipped": skipped,
            "skipped_n": len(skipped),
            "results": results,
            "by": "all_episodes_screenplay_review",
        }
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            proj.setdefault("reviews", {})["episodes_all"] = summary
            save_project(self._root(), proj)
        runlog.log(
            f"全集审查：{passed}/{len(results)} 通过"
            + (f" · {len(errors)} 集未审成" if errors else "")
            + (f" · {len(skipped)} 集 0 片跳过" if skipped else ""),
            kind="video",
        )
        return {"project": costume_view_project(proj), "summary": summary}

    def update_plan(
        self,
        novel_id: str,
        *,
        episode_count: int | None = None,
        episode_min: int | None = None,
        episode_sec: int | None = None,
        polish: dict | None = None,
        director_note: str | None = None,
    ) -> dict:
        """Persist 集数 / 每集分钟 / 精修（BGM·字幕）；总时长 = 集数 × 每集分钟。"""
        with self._lock(novel_id):
            proj = self.create_or_open(novel_id)
            if polish is not None and isinstance(polish, dict):
                rend = dict(proj.get("render") or {})
                cur = dict(rend.get("polish") or {})
                if "bgm_enabled" in polish:
                    cur["bgm_enabled"] = bool(polish["bgm_enabled"])
                if "bgm_volume" in polish:
                    try:
                        cur["bgm_volume"] = max(0.0, min(1.0, float(polish["bgm_volume"])))
                    except (TypeError, ValueError):
                        pass
                if "sfx_enabled" in polish:
                    cur["sfx_enabled"] = bool(polish["sfx_enabled"])
                if "sfx_volume" in polish:
                    try:
                        cur["sfx_volume"] = max(0.0, min(1.0, float(polish["sfx_volume"])))
                    except (TypeError, ValueError):
                        pass
                preset = str(polish.get("subtitle_preset") or (polish.get("subtitle") or {}).get("preset") or "").strip()
                if preset in {"plain", "highlight", "hero"}:
                    cur["subtitle_preset"] = preset
                    cur["subtitle"] = {"preset": preset}
                rend["polish"] = cur
                proj["render"] = rend
                proj["polish"] = cur
            if director_note is not None:
                proj["director_note"] = str(director_note).strip()
            # 用户填写的集数优先；保存即锁定，heal 不得改数
            if episode_count is not None:
                ep_n = int(episode_count)
            else:
                ep_n = int(proj.get("episode_count_target") or proj.get("episode_count") or 1)
            ep_n = max(1, min(crew_mod.MAX_EPISODES, ep_n))
            if episode_min is not None:
                mins = max(1, min(10, int(episode_min)))
                ep_sec = mins * 60
            elif episode_sec is not None:
                ep_sec = max(30, min(600, int(episode_sec)))
            else:
                ep_sec = int(proj.get("episode_sec") or (proj.get("duration") or {}).get("episode_sec") or 60)
                ep_sec = max(30, min(600, ep_sec))
            # 显式改集数/分钟 → 锁定；仅改 polish 时沿用已有 lock
            lock = episode_count is not None or episode_min is not None or episode_sec is not None
            if not lock:
                lock = bool(proj.get("episode_count_locked") or (proj.get("episode_plan") or {}).get("user_locked"))
            self._sync_episode_count_fields(proj, ep_n, ep_sec=ep_sec, lock=lock)
            self._rebuild_episode_shells(proj, ep_n)
            total_sec = ep_n * ep_sec
            save_project(self._root(), proj)
            self._sync_novel_pointer(novel_id, proj)
            runlog.log(
                f"规划已保存：{ep_n} 集 × {ep_sec // 60} 分钟 = 总 {total_sec // 60} 分钟（{total_sec}s）"
                + (" · 已锁定" if lock else ""),
                kind="video",
            )
            return proj

    def set_cover_gate(
        self,
        novel_id: str,
        *,
        accepted: bool = True,
        notes: str = "",
    ) -> dict:
        """Human gate for cover / title card before export."""
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            gate = dict(proj.get("cover_gate") or {})
            if not proj.get("cover"):
                raise RuntimeError("尚无封面可确认")
            gate["path"] = proj.get("cover") or gate.get("path") or "cover.png"
            gate["status"] = "approved" if accepted else "rejected"
            gate["notes"] = (notes or "").strip()
            gate["message"] = "封面已通过" if accepted else "封面已驳回，请重跑剧组封面"
            gate["updated_at"] = time.time()
            proj["cover_gate"] = gate
            save_project(self._root(), proj)
            runlog.log(
                f"封面闸：{'通过' if accepted else '驳回'}"
                + (f" · {gate['notes'][:60]}" if gate.get("notes") else ""),
                kind="video",
            )
            return proj

    def list_library(self, novel_id: str) -> dict:
        """素材库：定妆图 / 场景 BG / 分镜图 / BGM（可预览·选用）。"""
        proj = self.create_or_open(novel_id)
        root = video_dir(self._root(), novel_id)
        selected = dict(proj.get("library_selection") or {})
        polish = dict((proj.get("render") or {}).get("polish") or proj.get("polish") or {})

        cast: list[dict] = []
        for ch in (proj.get("locks") or {}).get("characters") or []:
            name = ch.get("name") or ""
            for rel in ch.get("ref_images") or []:
                p = root / rel
                if p.is_file():
                    cast.append(
                        {
                            "kind": "cast",
                            "id": f"cast:{name}:{rel}",
                            "path": rel,
                            "label": name or Path(rel).stem,
                            "name": name,
                            "selected": selected.get("cast") == rel or (ch.get("ref_images") or [None])[0] == rel,
                            "bytes": p.stat().st_size,
                        }
                    )
        # also scan locks/refs for orphans
        refs_dir = root / "locks" / "refs"
        seen = {c["path"] for c in cast}
        if refs_dir.is_dir():
            for p in sorted(refs_dir.glob("*.png")):
                rel = str(p.relative_to(root))
                if rel in seen:
                    continue
                label = p.stem.replace("_face", "")
                cast.append(
                    {
                        "kind": "cast",
                        "id": f"cast::{rel}",
                        "path": rel,
                        "label": label,
                        "name": label,
                        "selected": selected.get("cast") == rel,
                        "bytes": p.stat().st_size,
                    }
                )

        bgs: list[dict] = []
        bg_dirs = [root / "locks" / "bgs", root / "locks" / "bg"]
        for bg_dir in bg_dirs:
            if not bg_dir.is_dir():
                continue
            for p in sorted(bg_dir.rglob("*")):
                if p.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
                    continue
                rel = str(p.relative_to(root))
                bgs.append(
                    {
                        "kind": "bg",
                        "id": f"bg:{rel}",
                        "path": rel,
                        "label": p.stem,
                        "selected": selected.get("bg") == rel or polish.get("selected_bg") == rel,
                        "bytes": p.stat().st_size,
                    }
                )
        # scene bg from purify / clips
        for sc in (proj.get("purify") or {}).get("scenes") or (proj.get("purify") or {}).get("beats") or []:
            rel = sc.get("bg_image") or ""
            if not rel:
                continue
            p = root / rel
            if p.is_file() and not any(x["path"] == rel for x in bgs):
                bgs.append(
                    {
                        "kind": "bg",
                        "id": f"bg:{rel}",
                        "path": rel,
                        "label": sc.get("location") or sc.get("id") or Path(rel).stem,
                        "location": sc.get("location") or "",
                        "selected": selected.get("bg") == rel,
                        "bytes": p.stat().st_size,
                    }
                )
        for ep in proj.get("episodes") or []:
            for cl in ep.get("clips") or []:
                for key in ("bg", "bg_file"):
                    rel = (cl.get("assets") or {}).get(key) or ""
                    if not rel:
                        continue
                    p = root / rel
                    if p.is_file() and not any(x["path"] == rel for x in bgs):
                        bgs.append(
                            {
                                "kind": "bg",
                                "id": f"bg:{rel}",
                                "path": rel,
                                "label": Path(rel).stem,
                                "selected": selected.get("bg") == rel,
                                "bytes": p.stat().st_size,
                            }
                        )

        boards: list[dict] = []
        seen_sb: set[str] = set()
        for ep in proj.get("episodes") or []:
            epi = int(ep.get("index") or 0)
            for cl in ep.get("clips") or []:
                rel = (cl.get("assets") or {}).get("storyboard") or ""
                if not rel:
                    continue
                p = root / rel
                if not p.is_file():
                    continue
                seen_sb.add(rel)
                boards.append(
                    {
                        "kind": "storyboard",
                        "id": f"sb:{epi}:{cl.get('id')}",
                        "path": rel,
                        "label": f"E{epi:02d} · {cl.get('id')}",
                        "ep": epi,
                        "clip_id": cl.get("id"),
                        "selected": selected.get("storyboard") == rel,
                        "bytes": p.stat().st_size,
                    }
                )
        # disk scan: episodes/**/storyboard.png
        for p in sorted((root / "episodes").rglob("storyboard.png")) if (root / "episodes").is_dir() else []:
            rel = str(p.relative_to(root))
            if rel in seen_sb:
                continue
            parts = Path(rel).parts  # episodes / E01 / clips / SC01_01 / storyboard.png
            epi = 0
            clip_id = ""
            for part in parts:
                if part.startswith("E") and part[1:].isdigit():
                    epi = int(part[1:])
                if part.startswith("SC") or (part not in {"episodes", "clips"} and part != "storyboard.png"):
                    if part != f"E{epi:02d}" and part not in {"episodes", "clips"}:
                        clip_id = part
            boards.append(
                {
                    "kind": "storyboard",
                    "id": f"sb:{rel}",
                    "path": rel,
                    "label": f"E{epi:02d} · {clip_id}" if epi else Path(rel).parent.name,
                    "ep": epi or None,
                    "clip_id": clip_id,
                    "selected": selected.get("storyboard") == rel,
                    "bytes": p.stat().st_size,
                }
            )

        bgms: list[dict] = []
        audio_dirs = [root / "locks" / "audio", root / "audio"]
        for ad in audio_dirs:
            if not ad.is_dir():
                continue
            for p in sorted(ad.rglob("*")):
                if p.suffix.lower() not in {".mp3", ".wav", ".m4a", ".aac"}:
                    continue
                rel = str(p.relative_to(root))
                bgms.append(
                    {
                        "kind": "bgm",
                        "id": f"bgm:{rel}",
                        "path": rel,
                        "label": p.stem,
                        "selected": polish.get("bgm_path") == rel or selected.get("bgm") == rel,
                        "bytes": p.stat().st_size,
                    }
                )
        # soft_bgm leftovers near episodes
        for p in root.rglob("*.soft_bgm.mp3"):
            rel = str(p.relative_to(root))
            if not any(x["path"] == rel for x in bgms):
                bgms.append(
                    {
                        "kind": "bgm",
                        "id": f"bgm:{rel}",
                        "path": rel,
                        "label": p.stem,
                        "selected": polish.get("bgm_path") == rel,
                        "bytes": p.stat().st_size,
                    }
                )

        cover = proj.get("cover") or ""
        if cover and (root / cover).is_file():
            cast.insert(
                0,
                {
                    "kind": "cast",
                    "id": f"cover:{cover}",
                    "path": cover,
                    "label": "封面",
                    "name": "封面",
                    "selected": False,
                    "bytes": (root / cover).stat().st_size,
                },
            )

        return {
            "cast": cast,
            "bg": bgs,
            "storyboard": boards,
            "bgm": bgms,
            "selected": selected,
            "counts": {
                "cast": len(cast),
                "bg": len(bgs),
                "storyboard": len(boards),
                "bgm": len(bgms),
            },
        }

    def select_library_asset(
        self,
        novel_id: str,
        *,
        kind: str,
        path: str,
        name: str = "",
        ep: int | None = None,
        clip_id: str = "",
    ) -> dict:
        """选用素材：定妆设主参考 / BG 写入精修与场景 / BGM 写入合集精修 / 分镜仅标记。"""
        kind = (kind or "").strip().lower()
        rel = (path or "").strip().lstrip("/")
        if kind not in {"cast", "bg", "storyboard", "bgm"}:
            raise RuntimeError("kind 须为 cast/bg/storyboard/bgm")
        if not rel:
            raise RuntimeError("缺少 path")
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            root = video_dir(self._root(), novel_id)
            target = (root / rel).resolve()
            if not str(target).startswith(str(root.resolve())) or not target.is_file():
                raise RuntimeError("素材文件不存在")
            sel = dict(proj.get("library_selection") or {})
            sel[kind] = rel
            proj["library_selection"] = sel
            rend = dict(proj.get("render") or {})
            polish = dict(rend.get("polish") or proj.get("polish") or {})

            if kind == "cast":
                char_name = (name or "").strip()
                chars = list((proj.get("locks") or {}).get("characters") or [])
                hit = None
                for ch in chars:
                    if char_name and ch.get("name") == char_name:
                        hit = ch
                        break
                    if rel in (ch.get("ref_images") or []):
                        hit = ch
                        break
                if hit is None and char_name:
                    # attach to named lock if present else skip attach
                    pass
                if hit is not None:
                    refs = [rel] + [r for r in (hit.get("ref_images") or []) if r != rel]
                    hit["ref_images"] = refs
                    hit["ref_ready"] = True
                    locks = dict(proj.get("locks") or {})
                    locks["characters"] = chars
                    proj["locks"] = locks
                    sel["cast_name"] = hit.get("name") or char_name
                polish["selected_cast"] = rel

            elif kind == "bg":
                polish["selected_bg"] = rel
                # apply to locations without ref / all scenes sharing label
                locs = list((proj.get("locks") or {}).get("locations") or [])
                for loc in locs:
                    if not loc.get("ref_image") or loc.get("ref_image") == polish.get("selected_bg"):
                        loc["ref_image"] = rel
                if locs:
                    locks = dict(proj.get("locks") or {})
                    locks["locations"] = locs
                    proj["locks"] = locks
                for sc in (proj.get("purify") or {}).get("scenes") or []:
                    if not sc.get("bg_image"):
                        sc["bg_image"] = rel

            elif kind == "bgm":
                polish["bgm_enabled"] = True
                polish["bgm_path"] = rel
                if "bgm_volume" not in polish:
                    polish["bgm_volume"] = 0.22

            elif kind == "storyboard":
                polish["selected_storyboard"] = rel
                if ep:
                    sel["storyboard_ep"] = int(ep)
                if clip_id:
                    sel["storyboard_clip"] = clip_id

            rend["polish"] = polish
            proj["render"] = rend
            proj["polish"] = polish
            save_project(self._root(), proj)
            runlog.log(f"素材库选用 · {kind} · {rel}", kind="video")
            return {"ok": True, "kind": kind, "path": rel, "selection": sel, "polish": polish}

    def ensure_library_bgm(self, novel_id: str, *, duration_sec: float = 90.0) -> dict:
        """Generate a soft BGM into locks/audio for the library."""
        from app.video.audio_mix import ensure_soft_bgm
        from app.video.providers import _find_ffmpeg

        ffmpeg = _find_ffmpeg()
        if not ffmpeg:
            raise RuntimeError("找不到 ffmpeg，无法生成 BGM")
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            root = video_dir(self._root(), novel_id)
            out = root / "locks" / "audio" / "soft_bgm.mp3"
            out.parent.mkdir(parents=True, exist_ok=True)
            ensure_soft_bgm(ffmpeg, out, duration_sec=float(duration_sec or 90))
            rel = str(out.relative_to(root))
            rend = dict(proj.get("render") or {})
            polish = dict(rend.get("polish") or {})
            polish["bgm_enabled"] = True
            polish["bgm_path"] = rel
            polish.setdefault("bgm_volume", 0.22)
            rend["polish"] = polish
            proj["render"] = rend
            proj["polish"] = polish
            sel = dict(proj.get("library_selection") or {})
            sel["bgm"] = rel
            proj["library_selection"] = sel
            save_project(self._root(), proj)
            return {"ok": True, "path": rel, "bytes": out.stat().st_size}

    def export(self, novel_id: str, *, force: bool = False) -> dict:
        proj = load_project(self._root(), novel_id)
        gate = proj.get("cover_gate") or {}
        if (
            not force
            and proj.get("cover")
            and gate.get("status") == "pending"
        ):
            raise RuntimeError("封面尚未确认：请先在视频页通过封面闸，或 force 导出")
        if not force and gate.get("status") == "rejected":
            raise RuntimeError("封面已驳回：请重跑封面后再确认")
        zpath = export_video_zip(self._root(), novel_id)
        return {
            "zip": str(zpath),
            "zip_name": zpath.name,
            "progress": progress_snapshot(proj),
            "cover_gate": gate,
        }

    def cast_ref_jobs_snapshot(self, novel_id: str) -> dict[str, dict[str, Any]]:
        with self._cast_lock:
            jobs = dict(self._cast_jobs.get(novel_id) or {})
        # drop stale done/error after a short window so UI can clear
        now = time.time()
        out: dict[str, dict[str, Any]] = {}
        for name, job in jobs.items():
            st = job.get("status")
            if st in {"done", "error", "skipped"} and now - float(job.get("updated_at") or 0) > 12:
                continue
            out[name] = dict(job)
        return out

    def _set_cast_job(self, novel_id: str, name: str, **fields: Any) -> None:
        with self._cast_lock:
            bucket = self._cast_jobs.setdefault(novel_id, {})
            cur = dict(bucket.get(name) or {})
            cur.update(fields)
            cur["name"] = name
            cur["updated_at"] = time.time()
            bucket[name] = cur

    def add_character(
        self,
        novel_id: str,
        *,
        name: str,
        appearance: str = "",
        role: str = "",
        gender: str = "",
        clothing: str = "",
    ) -> dict:
        """手动添加角色到角色清单（集解析页 / 定妆页）。不删除已有角色。

        写入 purify.characters；若已冻结设定（locks 已建立），同步追加到 locks.characters，
        以便定妆直接使用。同名角色已存在时不重复添加。
        """
        from app.video.novel_cast import character_prompt_en, prepare_character_lock

        nm = (name or "").strip()
        if not nm:
            raise ValueError("角色名不能为空")
        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            proj = load_project(self._root(), novel_id)
            sync_workflow(proj)
            outline = proj.get("episode_outline") or {}
            if not (outline.get("done") and outline.get("episodes")):
                raise RuntimeError("请先完成集解析（生成分集大纲与角色清单），再手动添加角色")
            purify = dict(proj.get("purify") or {})
            chars = list(purify.get("characters") or [])
            locks = dict(proj.get("locks") or {})
            lock_chars = list(locks.get("characters") or [])
            frozen = bool((proj.get("workflow") or {}).get("freezes", {}).get("setting_pack"))
            in_list = any((c.get("name") or "").strip() == nm for c in chars if isinstance(c, dict))
            in_locks = any((c.get("name") or "").strip() == nm for c in lock_chars if isinstance(c, dict))
            added = False
            if not in_list:
                entry = {
                    "name": nm,
                    "role": (role or "").strip(),
                    "gender": (gender or "").strip(),
                    "age_range": "",
                    "appearance": (appearance or "").strip(),
                    "clothing": (clothing or "").strip(),
                    "voice_hint": "",
                    "manual": True,
                }
                # 手填角色也给一条可编辑的英文定妆 Prompt（固定骨架，按当前画风）
                _render = proj.get("render") or {}
                entry["prompt_en"] = character_prompt_en(
                    entry, style=_render.get("style") or _render.get("style_label") or "live"
                )
                chars.append(entry)
                added = True
            purify["characters"] = chars
            proj["purify"] = purify
            if frozen or lock_chars:
                if not in_locks:
                    render = proj.get("render") or {}
                    style_label = render.get("style_label") or (locks.get("style") or {}).get("medium") or "真人"
                    aspect = render.get("aspect") or proj.get("aspect") or "16:9"
                    entry = prepare_character_lock(
                        {
                            "name": nm,
                            "role": (role or "").strip(),
                            "gender": (gender or "").strip(),
                            "appearance": (appearance or "").strip(),
                            "clothing": (clothing or "").strip(),
                            "face_id": f"face_{nm}",
                            "ref_images": [],
                            "manual": True,
                            "source": "manual",
                        },
                        novel,
                        style_label=style_label,
                        aspect=aspect,
                    )
                    entry.setdefault("ref_images", [])
                    lock_chars.append(entry)
                    locks["characters"] = lock_chars
                    proj["locks"] = harden_locks(locks)
                    added = True
            try:
                bible = bible_mod.load_bible(novel, proj)
                if not bible_mod.find_card(bible, "character", nm):
                    src_entry = {
                        "name": nm,
                        "role": (role or "").strip(),
                        "gender": (gender or "").strip(),
                        "appearance": (appearance or "").strip(),
                        "clothing": (clothing or "").strip(),
                    }
                    bible, _ac, _as = bible_mod.append_discovered_cards(
                        bible, characters=[src_entry], source="manual"
                    )
                    entry_for_p = next(
                        (c for c in chars if (c.get("name") or "").strip() == nm), {}
                    )
                    if entry_for_p.get("prompt_en"):
                        bible = bible_mod.update_card_fields(
                            bible,
                            kind="character",
                            name=nm,
                            updates={"prompt_en": entry_for_p.get("prompt_en")},
                        )["bible"]
                    novel["story_bible"] = bible
                    self.store.save_novel(novel)
                    proj["story_bible"] = bible
            except Exception as exc:
                runlog.log(f"故事设定库追加手动角色跳过：{exc}", kind="video")
            save_project(self._root(), proj)
            runlog.log(
                f"手动添加角色：{nm}" + ("" if added else "（已存在，未重复添加）") + ("（冻结后补充）" if frozen else ""),
                kind="video",
            )
            self._annotate_cast_refs(novel_id, proj)
            return {
                "ok": True,
                "added": added,
                "name": nm,
                "characters": purify.get("characters") or [],
                "locks_characters": [
                    c.get("name")
                    for c in filter_costume_characters(
                        proj, (proj.get("locks") or {}).get("characters") or []
                    )
                    if c.get("name")
                ],
                "project": costume_view_project(proj),
                "workflow": workflow_status_payload(proj),
            }

    def update_prompts(
        self,
        novel_id: str,
        *,
        characters: list[dict] | None = None,
        locations: list[dict] | None = None,
    ) -> dict:
        """保存确认闸 / 定妆页里手改的中文描述与英文生图 Prompt。

        同时写 purify（确认闸展示 + 再次冻结时不被冲掉）和 locks（定妆 / 场景 BG
        实际调用）。英文 Prompt 一律过一遍固定骨架补齐，避免手改后丢 no humans 等词。
        """
        from app.video.novel_cast import (
            character_prompt_en,
            ref_prompt_for_character,
            scene_prompt_en,
            scene_prompt_for_location,
        )

        char_req = {
            str(c.get("name") or "").strip(): c
            for c in (characters or [])
            if isinstance(c, dict) and str(c.get("name") or "").strip()
        }
        loc_req = {
            str(l.get("name") or "").strip(): l
            for l in (locations or [])
            if isinstance(l, dict) and str(l.get("name") or "").strip()
        }
        if not char_req and not loc_req:
            raise ValueError("没有要保存的提示词")
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            render = proj.get("render") or {}
            style_label = render.get("style_label") or "真人"
            aspect = render.get("aspect") or proj.get("aspect") or "16:9"
            purify = dict(proj.get("purify") or {})
            saved: list[str] = []

            def apply_char(ch: dict) -> dict:
                req = char_req.get(str(ch.get("name") or "").strip())
                if not req:
                    return ch
                ch = dict(ch)
                for key in ("appearance", "description_en", "clothing", "prompt_en"):
                    val = req.get(key)
                    if val is not None and str(val).strip():
                        ch[key] = str(val).strip()
                ch["prompt_en"] = character_prompt_en(
                    ch, style=render.get("style") or style_label
                )
                ch["ref_prompt"] = ref_prompt_for_character(
                    ch, style_label=style_label, aspect=aspect
                )
                ch["prompt_edited"] = True
                saved.append(f"角色 {ch.get('name')}")
                return ch

            def apply_loc(loc: dict) -> dict:
                name = str(loc.get("name") or "").strip()
                req = loc_req.get(name)
                if not req:
                    return loc
                loc = dict(loc)
                for key in ("visual", "lighting", "time_of_day", "prompt_en"):
                    val = req.get(key)
                    if val is not None and str(val).strip():
                        loc[key] = str(val).strip()
                loc["prompt_en"] = scene_prompt_en(loc)
                loc["ref_prompt"] = scene_prompt_for_location(name, loc)
                loc["prompt_edited"] = True
                saved.append(f"场景 {name}")
                return loc

            purify["characters"] = [
                apply_char(c) if isinstance(c, dict) else c
                for c in (purify.get("characters") or [])
            ]
            purify["locations"] = [
                apply_loc(l) if isinstance(l, dict) else l
                for l in (purify.get("locations") or [])
            ]
            proj["purify"] = purify

            locks = dict(proj.get("locks") or {})
            if locks.get("characters"):
                locks["characters"] = [
                    apply_char(c) if isinstance(c, dict) else c
                    for c in (locks.get("characters") or [])
                ]
            if locks.get("locations"):
                locks["locations"] = [
                    apply_loc(l) if isinstance(l, dict) else l
                    for l in (locks.get("locations") or [])
                ]
            if locks:
                proj["locks"] = harden_locks(locks)
            # 用户手改的文本/Prompt 同步回故事设定库（核心锁 face_id/scene_id/voice_id/ref_images 不动）
            try:
                _novel = self.store.load_novel(novel_id)
                _bible = bible_mod.load_bible(_novel, proj)
                _changed_bible = False
                for _ch in purify.get("characters") or []:
                    if not isinstance(_ch, dict):
                        continue
                    _nm = str(_ch.get("name") or "").strip()
                    if _nm not in char_req:
                        continue
                    _upd = {
                        k: _ch.get(k)
                        for k in ("appearance", "description_en", "clothing", "prompt_en", "ref_prompt")
                        if _ch.get(k)
                    }
                    if _upd and bible_mod.find_card(_bible, "character", _nm):
                        _bible = bible_mod.update_card_fields(
                            _bible, kind="character", name=_nm, updates=_upd
                        )["bible"]
                        _changed_bible = True
                for _loc in purify.get("locations") or []:
                    if not isinstance(_loc, dict):
                        continue
                    _nm = str(_loc.get("name") or "").strip()
                    if _nm not in loc_req:
                        continue
                    _upd = {
                        k: _loc.get(k)
                        for k in ("visual", "lighting", "time_of_day", "prompt_en", "ref_prompt")
                        if _loc.get(k)
                    }
                    if _upd and bible_mod.find_card(_bible, "scene", _nm):
                        _bible = bible_mod.update_card_fields(
                            _bible, kind="scene", name=_nm, updates=_upd
                        )["bible"]
                        _changed_bible = True
                if _changed_bible:
                    _novel["story_bible"] = _bible
                    self.store.save_novel(_novel)
                    proj["story_bible"] = _bible
            except Exception as exc:
                runlog.log(f"故事设定库同步手改 Prompt 跳过：{exc}", kind="video")
            save_project(self._root(), proj)
            saved = list(dict.fromkeys(saved))
            runlog.log("提示词更新：" + ("、".join(saved) or "无匹配条目"), kind="video")
            return {
                "ok": True,
                "saved": saved,
                "project": costume_view_project(proj),
                "workflow": workflow_status_payload(proj),
            }

    def enqueue_cast_refs(
        self,
        novel_id: str,
        *,
        name: str | None = None,
        force: bool = False,
        missing_only: bool = True,
        note: str = "",
    ) -> dict:
        """Queue定妆 generation asynchronously; does not block the desk UI."""
        suggestion = (note or "").strip()
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            from app.video.workflow import require_freeze

            sync_workflow(proj)
            require_freeze(proj, "setting_pack", trying="cast_characters")
            locks = proj.get("locks") or {}
            chars = list(locks.get("characters") or [])
            if not chars:
                raise RuntimeError("尚无角色 lock——请先在集解析页点「🔒 冻结设定，进入定妆」")
            target = (name or "").strip()
            if target:
                names = [c.get("name") or "" for c in chars if (c.get("name") or "") == target]
                if not names:
                    raise RuntimeError(f"locks 中找不到角色：{target}")
            else:
                names = [
                    c.get("name") or "char"
                    for c in filter_costume_characters(proj, chars)
                ]

        queued: list[str] = []
        already: list[str] = []
        with self._cast_lock:
            q = self._cast_queues.setdefault(novel_id, deque())
            jobs = self._cast_jobs.setdefault(novel_id, {})
            for n in names:
                cur = jobs.get(n) or {}
                if cur.get("status") in {"queued", "running"}:
                    already.append(n)
                    continue
                item = {
                    "name": n,
                    "force": bool(force),
                    "missing_only": bool(missing_only) and not force,
                    "note": suggestion,
                }
                jobs[n] = {
                    "name": n,
                    "status": "queued",
                    "pct": 4,
                    "message": "排队中…" + (f" · 建议：{suggestion[:40]}" if suggestion else ""),
                    "force": item["force"],
                    "note": suggestion,
                    "error": "",
                    "updated_at": time.time(),
                }
                q.append(item)
                queued.append(n)
            worker = self._cast_workers.get(novel_id)
            need_start = queued and not (worker and worker.is_alive())
            if need_start:
                th = threading.Thread(
                    target=self._cast_ref_worker,
                    args=(novel_id,),
                    name=f"cast-ref-{novel_id[:8]}",
                    daemon=True,
                )
                self._cast_workers[novel_id] = th
                th.start()

        return {
            "accepted": True,
            "async": True,
            "queued": queued,
            "already_running": already,
            "cast_ref_jobs": self.cast_ref_jobs_snapshot(novel_id),
        }

    def _cast_ref_worker(self, novel_id: str) -> None:
        token = runlog.bind(novel_id)
        try:
            while True:
                with self._cast_lock:
                    q = self._cast_queues.get(novel_id) or deque()
                    if not q:
                        self._cast_workers.pop(novel_id, None)
                        break
                    item = q.popleft()
                name = item["name"]
                try:
                    self._set_cast_job(
                        novel_id,
                        name,
                        status="running",
                        pct=12,
                        message="定妆绘制中…",
                        error="",
                    )
                    result = self._generate_one_cast_ref(
                        novel_id,
                        name=name,
                        force=bool(item.get("force")),
                        missing_only=bool(item.get("missing_only", True)),
                        note=str(item.get("note") or ""),
                    )
                    if result.get("skipped"):
                        self._set_cast_job(
                            novel_id,
                            name,
                            status="skipped",
                            pct=100,
                            message="已有定妆，已跳过",
                        )
                    else:
                        self._set_cast_job(
                            novel_id,
                            name,
                            status="done",
                            pct=100,
                            message="定妆完成",
                            rel=result.get("rel") or "",
                        )
                        try:
                            with self._lock(novel_id):
                                proj_done = load_project(self._root(), novel_id)
                                self._maybe_mark_cast_stage(proj_done)
                                save_project(self._root(), proj_done)
                        except Exception:
                            pass
                except Exception as exc:
                    runlog.log(f"定妆失败：{name} · {exc}", kind="error")
                    self._set_cast_job(
                        novel_id,
                        name,
                        status="error",
                        pct=100,
                        message="定妆失败",
                        error=str(exc),
                    )
        finally:
            runlog.unbind(token)

    def _generate_one_cast_ref(
        self,
        novel_id: str,
        *,
        name: str,
        force: bool = False,
        missing_only: bool = True,
        note: str = "",
    ) -> dict:
        """Generate one character ref; lock only around project IO, not GPU."""
        from app.video.novel_cast import (
            face_file_is_duplicate,
            face_seed_key,
            note_changes_identity,
            prepare_character_lock,
            ref_prompt_for_character,
        )
        from app.video.render_spec import compose_image_prompt

        suggestion = (note or "").strip()
        with self._lock(novel_id):
            novel = self.store.load_novel(novel_id)
            proj = load_project(self._root(), novel_id)
            locks = proj.get("locks") or {}
            chars = list(locks.get("characters") or [])
            ch = next((c for c in chars if (c.get("name") or "") == name), None)
            if not ch:
                raise RuntimeError(f"locks 中找不到角色：{name}")
            render = dict(proj.get("render") or {})
            style_label = render.get("style_label") or (locks.get("style") or {}).get("medium") or "真人"
            aspect = render.get("aspect") or proj.get("aspect") or "16:9"
            providers = proj.get("providers")
            # 定妆入库：优先读取故事设定库的文本卡（中文设定 + 英文视觉锚点 + 原 face_id）
            bible = bible_mod.load_bible(novel, proj)
            card = bible_mod.find_card(bible, "character", name)
            if card:
                ch = bible_mod.apply_bible_to_lock(ch, card, kind="character")
            ch = prepare_character_lock(
                ch, novel, style_label=style_label, aspect=aspect, note=suggestion
            )
            if card:
                _locked_fid = bible_mod.get_field(card, "face_id")
                if _locked_fid:
                    ch["face_id"] = _locked_fid
                    ch["face_id_locked"] = True
            face_id = ch.get("face_id") or f"face_{name}"
            seed_key = ch.get("seed") or face_seed_key(ch)
            ref_prompt = ch.get("ref_prompt") or ref_prompt_for_character(
                ch, style_label=style_label, aspect=aspect, note=suggestion
            )
            vroot = video_dir(self._root(), novel_id)
            refs_dir = vroot / "locks" / "refs"
            refs_dir.mkdir(parents=True, exist_ok=True)
            safe = "".join(c for c in name if c.isalnum() or c in "_-") or "char"
            path = refs_dir / f"{safe}_face.png"
            rel = str(path.relative_to(vroot))
            exists = path.is_file()
            if exists and not force and missing_only:
                ch["ref_images"] = [rel]
                ch["face_id"] = face_id
                for i, c in enumerate(chars):
                    if (c.get("name") or "") == name:
                        chars[i] = ch
                        break
                locks["characters"] = chars
                proj["locks"] = harden_locks(locks)
                if card:
                    self._record_bible_asset(
                        novel_id, "character", name, novel=novel, proj=proj,
                        ref_images=[rel], face_id=face_id,
                    )
                save_project(self._root(), proj)
                return {"skipped": True, "rel": rel, "name": name}

        self._set_cast_job(
            novel_id,
            name,
            status="running",
            pct=35,
            message="生图中…" + (f" · 建议：{suggestion[:36]}" if suggestion else ""),
            note=suggestion,
        )
        img, _, _ = get_providers(providers)
        tip = f" · 建议：{suggestion[:60]}" if suggestion else ""
        runlog.log(
            f"🎨 定妆参考：{name} · {ch.get('gender')}/{ch.get('age')}岁/{ch.get('hair')}"
            f"{'（重绘）' if exists and force else ''}{tip}",
            kind="video",
        )
        # identity-changing note → no self-IP (avoid locking wrong gender/hair)
        use_self_ip = bool(exists and force and not note_changes_identity(suggestion))
        # 画风漂移保护：旧参考图若是别的画风（比如二次元），自锁会把画风一起带回来
        if use_self_ip:
            from app.video.render_spec import prompt_matches_style

            old_prompt = ""
            try:
                old_meta = json.loads(path.with_suffix(".meta.json").read_text(encoding="utf-8"))
                old_prompt = str(old_meta.get("prompt") or "")
            except Exception:
                old_prompt = ""
            if not prompt_matches_style(old_prompt, render.get("style")):
                use_self_ip = False
                runlog.log(
                    f"定妆重绘：旧图不是「{style_label}」画风，本次不锁旧参考图（避免画风被带回）",
                    kind="video",
                )
        for attempt in range(3):
            seed_try = seed_key if attempt == 0 else face_seed_key(ch, nonce=f"r{attempt}")
            self_ip_on = use_self_ip and attempt == 0
            gen_meta = img.generate(
                path,
                title=name,
                subtitle=compose_image_prompt(
                    ref_prompt,
                    style=render.get("style"),
                    aspect=aspect,
                    video_kind=render.get("video_kind"),
                ),
                seed=seed_try,
                face_refs=[
                    {
                        "face_id": face_id,
                        "name": name,
                        "ref_images": [rel] if self_ip_on else [],
                    }
                ],
                # flux_weight 走 Flux IP-Adapter 自己的刻度（SDXL 的 weight 不通用）
                ip_adapter={
                    "enabled": self_ip_on,
                    "weight": 0.60,
                    "flux_weight": 0.55,
                },
                video_root=vroot,
            )
            provider_name = str((gen_meta or {}).get("provider") or "")
            if "placeholder" in provider_name:
                reason = (
                    (gen_meta or {}).get("error")
                    or (gen_meta or {}).get("flux_error")
                    or (gen_meta or {}).get("comfy_error")
                    or "生图引擎不可用（ComfyUI 未启动 / Flux 依赖缺失）"
                )
                raise RuntimeError(f"定妆出图失败：{reason}")
            dup, other = face_file_is_duplicate(path, refs_dir)
            if not dup:
                break
            runlog.log(f"定妆撞图重试：{name} ≈ {other}", kind="video")
            use_self_ip = False
        self._set_cast_job(novel_id, name, status="running", pct=88, message="写入项目…")
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            locks = proj.get("locks") or {}
            chars = list(locks.get("characters") or [])
            for i, c in enumerate(chars):
                if (c.get("name") or "") == name:
                    merged = dict(c)
                    merged.update(ch)
                    merged["ref_images"] = [rel]
                    merged["face_id"] = face_id
                    merged["seed"] = seed_key
                    if suggestion:
                        merged["rework_note"] = suggestion
                    chars[i] = merged
                    break
            locks["characters"] = chars
            proj["locks"] = harden_locks(locks)
            if card:
                self._record_bible_asset(
                    novel_id,
                    "character",
                    name,
                    novel=novel,
                    proj=proj,
                    ref_images=[rel],
                    face_id=face_id,
                    fill_visual_if_empty={
                        k: ch.get(k)
                        for k in ("appearance", "clothing", "description_en", "prompt_en", "ref_prompt")
                    },
                )
            save_project(self._root(), proj)
            self._annotate_cast_refs(novel_id, proj)
        return {
            "skipped": False,
            "rel": rel,
            "name": name,
            "generated": True,
            "note": suggestion,
            "gender": ch.get("gender"),
            "hair": ch.get("hair"),
        }


    def _maybe_mark_cast_stage(self, proj: dict) -> None:
        """If every locked character has ref_images, mark cast_characters completed."""
        chars = [
            c
            for c in filter_costume_characters(proj, (proj.get("locks") or {}).get("characters") or [])
            if c.get("name")
        ]
        if chars and all((c.get("ref_images") or []) for c in chars):
            mark_completed(proj, "cast_characters")
            if proj.get("phase") in {"cast_characters", "crew_pack", "crew"}:
                proj["phase"] = "scene_refs"

    def _maybe_mark_images_stage(self, proj: dict) -> None:
        """If any storyboard exists (or all clips imaged), mark generate_images completed."""
        any_sb = False
        all_ready = True
        clips = 0
        for ep in proj.get("episodes") or []:
            for cl in ep.get("clips") or []:
                clips += 1
                assets = cl.get("assets") or {}
                if assets.get("storyboard"):
                    any_sb = True
                else:
                    st = str(cl.get("status") or "")
                    if st not in {"storyboarded", "voiced", "tts_approved", "rendered", "approved", "assembled", "done"}:
                        all_ready = False
        if clips and (any_sb or all_ready):
            mark_completed(proj, "generate_images")

    def ensure_cast_refs(
        self,
        novel_id: str,
        *,
        name: str | None = None,
        force: bool = False,
        missing_only: bool = True,
        wait: bool = False,
        note: str = "",
    ) -> dict:
        """Queue定妆 refs (default async). wait=True runs until the requested names finish."""
        if not wait:
            return self.enqueue_cast_refs(
                novel_id, name=name, force=force, missing_only=missing_only, note=note
            )
        started = self.enqueue_cast_refs(
            novel_id, name=name, force=force, missing_only=missing_only, note=note
        )
        watch = list(dict.fromkeys(
            list(started.get("queued") or []) + list(started.get("already_running") or [])
        ))
        if name:
            watch = [name]
        elif not watch:
            with self._lock(novel_id):
                proj = load_project(self._root(), novel_id)
                watch = [
                    c.get("name")
                    for c in (proj.get("locks") or {}).get("characters") or []
                    if c.get("name")
                ]
        deadline = time.time() + 900
        while time.time() < deadline:
            with self._cast_lock:
                raw = dict((self._cast_jobs.get(novel_id) or {}))
            unfinished = [
                n for n in watch if (raw.get(n) or {}).get("status") in {"queued", "running"}
            ]
            if not unfinished:
                break
            time.sleep(0.4)
        with self._lock(novel_id):
            proj = load_project(self._root(), novel_id)
            self._annotate_cast_refs(novel_id, proj)
            self._maybe_mark_cast_stage(proj)
            save_project(self._root(), proj)
        with self._cast_lock:
            raw = dict((self._cast_jobs.get(novel_id) or {}))
        generated = [n for n in watch if (raw.get(n) or {}).get("status") == "done"]
        skipped = [n for n in watch if (raw.get(n) or {}).get("status") == "skipped"]
        return {
            "accepted": True,
            "async": False,
            "project": costume_view_project(proj),
            "generated": generated,
            "skipped": skipped,
            "cast_ref_jobs": self.cast_ref_jobs_snapshot(novel_id),
            "progress": progress_snapshot(proj),
            "workflow": workflow_status_payload(proj),
        }

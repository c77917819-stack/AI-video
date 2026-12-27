"""Per-novel local vector store for chat retrieval (方案 §8).

- 每个作品独立目录：data/novels/<novel_id>/chat_vectors/index.json
- 本机嵌入：字符 n-gram + 词 token 的确定性哈希向量（不联网、无第三方依赖）
- 入库：章节正文、大纲、故事设定、风格设定、分集剧本、分镜/镜头提示词、作品历史对话
- 检索结果必带出处（章节号 / 镜号 / 对话位置）
- 内容变更后自动重建（通过源文件 mtime / updated_at 摘要判断）
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

EMBED_DIM = 384
CHUNK_CHARS = 520
CHUNK_OVERLAP = 80
INDEX_VERSION = 2

try:  # numpy 可选；没有也能跑（纯 Python 点积）
    import numpy as _np  # type: ignore
except Exception:  # noqa: BLE001
    _np = None


def _now_str() -> str:
    return datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# Local deterministic embedding
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]+|[\u4e00-\u9fff]")


def _tokens(text: str) -> list[str]:
    raw = str(text or "").lower()
    toks = _TOKEN_RE.findall(raw)
    out: list[str] = []
    # CJK unigrams + bigrams + trigrams (helps short Chinese queries)
    cjk = [t for t in toks if len(t) == 1 and "\u4e00" <= t <= "\u9fff"]
    for t in toks:
        if t not in cjk:
            out.append(t)
    for i, ch in enumerate(cjk):
        out.append("u:" + ch)
        if i + 1 < len(cjk):
            out.append("b:" + ch + cjk[i + 1])
        if i + 2 < len(cjk):
            out.append("t:" + ch + cjk[i + 1] + cjk[i + 2])
    return out


def embed(text: str, *, dim: int = EMBED_DIM) -> list[float]:
    """Deterministic local hashing embedding (L2-normalized)."""
    vec = [0.0] * dim
    for tok in _tokens(text):
        h = hashlib.md5(tok.encode("utf-8")).digest()
        idx = int.from_bytes(h[:4], "little") % dim
        sign = 1.0 if (h[4] & 1) else -1.0
        weight = 1.0
        if tok.startswith("b:"):
            weight = 1.4
        elif tok.startswith("t:"):
            weight = 1.2
        vec[idx] += sign * weight
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def cosine(a: list[float], b: list[float]) -> float:
    if _np is not None:
        va = _np.asarray(a, dtype="float32")
        vb = _np.asarray(b, dtype="float32")
        denom = float(_np.linalg.norm(va) * _np.linalg.norm(vb)) or 1.0
        return float(_np.dot(va, vb) / denom)
    s = sum((x or 0.0) * (y or 0.0) for x, y in zip(a, b))
    na = math.sqrt(sum((x or 0.0) ** 2 for x in a)) or 1.0
    nb = math.sqrt(sum((y or 0.0) ** 2 for y in b)) or 1.0
    return s / (na * nb)


# ---------------------------------------------------------------------------
# Index paths & digest
# ---------------------------------------------------------------------------


def index_dir(store, novel_id: str) -> Path:
    return Path(store.novels) / str(novel_id) / "chat_vectors"


def index_path(store, novel_id: str) -> Path:
    return index_dir(store, novel_id) / "index.json"


def _safe_read(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _source_digest(store, novel_id: str) -> str:
    """Cheap signature of all indexed sources' mtimes/size; changes trigger rebuild."""
    parts: list[str] = []
    novel_folder = Path(store.novels) / str(novel_id)

    def add_path(p: Path) -> None:
        try:
            st = p.stat()
            parts.append(f"{p.name}:{int(st.st_mtime)}:{st.st_size}")
        except Exception:
            pass

    add_path(novel_folder / "novel.json")
    chapters_dir = novel_folder / "chapters"
    if chapters_dir.is_dir():
        for fp in sorted(chapters_dir.glob("*.json")):
            try:
                st = fp.stat()
                parts.append(f"ch:{fp.name}:{int(st.st_mtime)}:{st.st_size}")
            except Exception:
                pass
    add_path(novel_folder / "video" / "project.json")
    add_path(novel_folder / "video" / "deliverables.json")
    # chats linked to this novel + active chat marker
    chats_dir = Path(store.chats)
    if chats_dir.is_dir():
        for fp in sorted(chats_dir.glob("*.json")):
            d = _safe_read(fp)
            if not isinstance(d, dict):
                continue
            links = {str(d.get("novel_id") or "")} | {
                str(m.get("novel_id") or "") for m in (d.get("messages") or []) if isinstance(m, dict)
            }
            if str(novel_id) in links or d.get("id") == novel_id:
                add_path(fp)
    raw = "\n".join(parts)
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Document extraction
# ---------------------------------------------------------------------------


def _chunks(text: str) -> list[str]:
    t = re.sub(r"[ \t]+", " ", str(text or "")).strip()
    if not t:
        return []
    if len(t) <= CHUNK_CHARS:
        return [t]
    out: list[str] = []
    start = 0
    n = len(t)
    while start < n:
        end = min(n, start + CHUNK_CHARS)
        # try to break on sentence end
        if end < n:
            window = t[start:end]
            cut = max(window.rfind("。"), window.rfind("\n"), window.rfind("；"), window.rfind("！"), window.rfind("？"))
            if cut >= CHUNK_CHARS // 2:
                end = start + cut + 1
        out.append(t[start:end].strip())
        if end >= n:
            break
        start = max(end - CHUNK_OVERLAP, start + 1)
    return [x for x in out if x]


def _add_doc(
    docs: list[dict[str, Any]],
    *,
    kind: str,
    ref: dict[str, Any],
    ref_label: str,
    text: str,
) -> None:
    body = str(text or "").strip()
    if not body:
        return
    for i, chunk in enumerate(_chunks(body)):
        docs.append(
            {
                "kind": kind,
                "ref": ref,
                "ref_label": ref_label,
                "chunk": i,
                "text": chunk,
                "vec": embed(chunk),
            }
        )


def _collect_docs(store, novel_id: str) -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    try:
        novel = store.load_novel(novel_id)
    except Exception:
        novel = None
    if isinstance(novel, dict):
        meta = novel.get("meta") or {}
        title = str(meta.get("title") or "").strip()
        setting_bits = [
            f"书名：{title}",
            f"题材：{meta.get('genre') or ''}",
            f"主题：{meta.get('topic') or ''}",
            f"风格：{meta.get('style') or ''}",
            f"写作要求：{meta.get('user_guide') or ''}",
        ]
        _add_doc(
            docs,
            kind="setting",
            ref={"type": "setting", "field": "meta"},
            ref_label="作品设定 · 书名/题材/风格",
            text="\n".join(x for x in setting_bits if x.split("：", 1)[-1].strip()),
        )
        arch = novel.get("architecture") or {}
        if isinstance(arch, dict) and arch:
            _add_doc(
                docs,
                kind="setting",
                ref={"type": "setting", "field": "architecture"},
                ref_label="故事设定 · 架构",
                text=json.dumps(arch, ensure_ascii=False, indent=2),
            )
        bible = novel.get("story_bible") or {}
        if isinstance(bible, dict) and bible:
            _add_doc(
                docs,
                kind="setting",
                ref={"type": "setting", "field": "story_bible"},
                ref_label="故事设定库",
                text=json.dumps(bible, ensure_ascii=False, indent=2)[:12000],
            )
        memory = novel.get("memory") or {}
        for idx, ch in enumerate(memory.get("characters") or []):
            if isinstance(ch, dict):
                name = ch.get("name") or f"角色{idx + 1}"
                _add_doc(
                    docs,
                    kind="setting",
                    ref={"type": "character", "name": name},
                    ref_label=f"人物设定 · {name}",
                    text="\n".join(
                        str(v)
                        for v in [
                            f"{name}（{ch.get('role') or ''}）{ch.get('identity') or ''}",
                            ch.get("personality") or "",
                            ch.get("appearance") or "",
                            ch.get("state") or "",
                        ]
                        if str(v).strip()
                    ),
                )
        sd = novel.get("short_drama") or {}
        if isinstance(sd, dict) and sd:
            _add_doc(
                docs,
                kind="script",
                ref={"type": "short_drama"},
                ref_label="短剧底稿",
                text=json.dumps(sd, ensure_ascii=False, indent=2)[:16000],
            )
        for ch in novel.get("chapters") or []:
            num = int(ch.get("number") or 0)
            title_ch = str(ch.get("title") or "")
            outline = ch.get("outline") or {}
            if isinstance(outline, dict) and outline:
                _add_doc(
                    docs,
                    kind="outline",
                    ref={"type": "outline", "chapter": num},
                    ref_label=f"第{num}章 细纲" + (f" · {title_ch}" if title_ch else ""),
                    text=json.dumps(outline, ensure_ascii=False),
                )
            body = str(ch.get("text") or ch.get("draft") or "")
            if body.strip():
                _add_doc(
                    docs,
                    kind="chapter",
                    ref={"type": "chapter", "chapter": num, "title": title_ch},
                    ref_label=f"第{num}章" + (f" · {title_ch}" if title_ch else ""),
                    text=body,
                )

    # Video project: episodes / scripts / clips / prompts
    proj_path = Path(store.novels) / str(novel_id) / "video" / "project.json"
    proj = _safe_read(proj_path)
    if isinstance(proj, dict):
        for ep in proj.get("episodes") or []:
            if not isinstance(ep, dict):
                continue
            ep_i = int(ep.get("index") or ep.get("episode_no") or 0)
            ep_title = str(ep.get("title") or "")
            ep_bits = [
                f"第{ep_i}集 {ep_title}",
                str(ep.get("summary") or ""),
                str(ep.get("core") or ""),
                str(ep.get("goal") or ""),
                str(ep.get("hook") or ""),
                str(ep.get("source_text") or "")[:2000],
            ]
            _add_doc(
                docs,
                kind="script",
                ref={"type": "episode", "ep": ep_i, "episode_id": ep.get("episode_id") or ""},
                ref_label=f"第{ep_i}集 · {ep_title or '分集剧本'}",
                text="\n".join(x for x in ep_bits if x.strip()),
            )
            for cl in ep.get("clips") or []:
                if not isinstance(cl, dict):
                    continue
                cid = str(cl.get("id") or "")
                shot = cl.get("shot") or {}
                bits = [
                    f"镜头 {cid}",
                    str(ep.get("title") or ""),
                    f"画面：{shot.get('visual') or ''}",
                    f"台词：{shot.get('dialogue') or ''}",
                    f"人物：{'、'.join(shot.get('cast') or [])}",
                    f"情绪：{shot.get('emotion') or ''}",
                    f"运镜：{shot.get('camera') or ''}",
                    f"动作：{shot.get('body_motion_en') or ''}",
                    f"起始姿态：{shot.get('start_pose_en') or ''}",
                ]
                assets = cl.get("assets") or {}
                prompt = assets.get("video_prompt") or assets.get("prompt") or shot.get("prompt")
                if prompt:
                    bits.append(f"提示词：{prompt}")
                _add_doc(
                    docs,
                    kind="clip",
                    ref={"type": "clip", "clip_id": cid, "ep": ep_i},
                    ref_label=f"镜头 {cid}",
                    text="\n".join(x for x in bits if x.strip() and not x.endswith("：")),
                )

    # Chats linked to this novel
    chats_dir = Path(store.chats)
    if chats_dir.is_dir():
        for fp in sorted(chats_dir.glob("*.json"), key=lambda p: p.stat().st_mtime):
            d = _safe_read(fp)
            if not isinstance(d, dict):
                continue
            linked = str(d.get("novel_id") or "") == str(novel_id) or any(
                str(m.get("novel_id") or "") == str(novel_id)
                for m in (d.get("messages") or [])
                if isinstance(m, dict)
            )
            if not linked:
                continue
            cid = str(d.get("id") or fp.stem)
            title = str(d.get("title") or "").strip()
            for idx, m in enumerate(d.get("messages") or []):
                if not isinstance(m, dict):
                    continue
                role = str(m.get("role") or "")
                content = str(m.get("content") or "").strip()
                if not content or role not in {"user", "assistant"}:
                    continue
                who = "作者" if role == "user" else str(m.get("agent") or "助手")
                _add_doc(
                    docs,
                    kind="chat",
                    ref={
                        "type": "chat",
                        "chat_id": cid,
                        "msg_idx": idx,
                        "novel_id": novel_id,
                    },
                    ref_label=f"历史对话 · {title or cid} · 第{idx + 1}条",
                    text=f"{who}：{content}",
                )
    return docs


# ---------------------------------------------------------------------------
# Build / search
# ---------------------------------------------------------------------------


def build_index(store, novel_id: str, *, force: bool = False) -> dict[str, Any]:
    nid = str(novel_id or "").strip()
    if not nid:
        return {"ok": False, "error": "novel_id 为空", "docs": 0}
    folder = index_dir(store, nid)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "index.json"
    digest = _source_digest(store, nid)
    if not force and path.is_file():
        cur = _safe_read(path)
        if (
            isinstance(cur, dict)
            and cur.get("version") == INDEX_VERSION
            and cur.get("digest") == digest
        ):
            return {
                "ok": True,
                "cached": True,
                "novel_id": nid,
                "docs": len(cur.get("docs") or []),
                "built_at": cur.get("built_at") or "",
            }
    docs = _collect_docs(store, nid)
    payload = {
        "version": INDEX_VERSION,
        "novel_id": nid,
        "digest": digest,
        "built_at": _now_str(),
        "dim": EMBED_DIM,
        "docs": docs,
    }
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    return {
        "ok": True,
        "cached": False,
        "novel_id": nid,
        "docs": len(docs),
        "built_at": payload["built_at"],
    }


def update_index(store, novel_id: str) -> dict[str, Any]:
    """Called after content changes; rebuilds if digest changed."""
    return build_index(store, novel_id, force=False)


def search(
    store,
    novel_id: str,
    query: str,
    *,
    top_k: int = 8,
    kinds: list[str] | None = None,
) -> list[dict[str, Any]]:
    nid = str(novel_id or "").strip()
    q = str(query or "").strip()
    if not nid or not q:
        return []
    build_index(store, nid, force=False)
    path = index_path(store, nid)
    data = _safe_read(path)
    if not isinstance(data, dict):
        return []
    qv = embed(q)
    hits: list[dict[str, Any]] = []
    for doc in data.get("docs") or []:
        if not isinstance(doc, dict):
            continue
        if kinds and doc.get("kind") not in kinds:
            continue
        score = cosine(qv, doc.get("vec") or [])
        if score <= 0:
            continue
        hits.append(
            {
                "score": round(float(score), 4),
                "kind": doc.get("kind"),
                "ref": doc.get("ref") or {},
                "ref_label": doc.get("ref_label") or "",
                "text": str(doc.get("text") or "")[:420],
                "source": "vector",
            }
        )
    hits.sort(key=lambda x: x["score"], reverse=True)
    return hits[: max(1, int(top_k))]


def index_stats(store, novel_id: str) -> dict[str, Any]:
    path = index_path(store, novel_id)
    data = _safe_read(path)
    if not isinstance(data, dict):
        return {"exists": False, "docs": 0, "built_at": ""}
    by_kind: dict[str, int] = {}
    for d in data.get("docs") or []:
        k = str((d or {}).get("kind") or "other")
        by_kind[k] = by_kind.get(k, 0) + 1
    return {
        "exists": True,
        "docs": len(data.get("docs") or []),
        "built_at": data.get("built_at") or "",
        "by_kind": by_kind,
        "dim": data.get("dim") or EMBED_DIM,
    }

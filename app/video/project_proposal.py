"""对话流「项目创建确认卡」：内容解析 → 结构化提案 → 幂等创建 → 直接路由。

设计目标
--------
1. 不再依赖右上角固定的「根据对话创建短剧」按钮作为主入口。
2. 上传文件/图片，或在对话里粘贴剧本/长文后，先把内容解析成一张结构化确认卡：
   推荐类型（short_drama / short_story / serial）、判断依据、元数据（集数、单集时长、
   画幅、风格、导演风格卡）、角色/场景/道具/红线预览、旁白/对白策略。
3. 卡片支持创建前修改：类型、集数、单集时长、画幅、风格、年龄段拆分。
4. 点击卡片类型按钮才真正创建项目：
   - short_drama → 直接进入视频工作室「短剧底稿」页，不进小说书桌，不自动批量生成；
   - short_story → 进入书桌短篇写作页；
   - serial → 进入书桌长篇写作页。
5. 幂等：同一对话 + 同内容 hash 已创建则返回已有项目，不重复建项目。
6. 跨意图二次确认：推荐短剧却选择短篇/长篇时，必须显式 confirm_override。
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.formats import (
    FORMAT_LABELS,
    FORMAT_SERIAL,
    FORMAT_SHORT_DRAMA,
    FORMAT_SHORT_STORY,
    VALID_FORMATS,
    normalize_format,
)
from app.video import doc_import
from app.video import style_bible as style_mod

_CREATE_LOCK = threading.Lock()

_TYPE_LABELS = {
    FORMAT_SHORT_DRAMA: "短剧",
    FORMAT_SHORT_STORY: "短篇",
    FORMAT_SERIAL: "长篇",
}
_TYPE_DESCS = {
    FORMAT_SHORT_DRAMA: "多集分场/分镜/旁白对白，直接进视频工作室短剧底稿",
    FORMAT_SHORT_STORY: "单篇完整故事，进书桌短篇写作页",
    FORMAT_SERIAL: "长篇连载，进书桌长篇写作页",
}
_SUPPORTED_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")
_STYLE_LABELS = {
    "live": "真人写实",
    "3d": "3D",
    "anime": "动漫",
    "comic": "漫画",
    "ink": "水墨",
}


class CrossIntentConfirmRequired(RuntimeError):
    """推荐短剧却选择短篇/长篇：需要二次确认。"""

    code = "cross_intent_confirm"

    def __init__(self, recommended: str, requested: str) -> None:
        self.recommended = recommended
        self.requested = requested
        self.payload = {
            "code": self.code,
            "recommended_type": recommended,
            "requested_type": requested,
            "message": (
                f"内容解析推荐创建为「{_TYPE_LABELS.get(recommended, recommended)}」"
                f"（含分场/分镜/多年龄段角色），你选择了「{_TYPE_LABELS.get(requested, requested)}」。"
                "继续将不会生成短剧底稿与视频流水线，请确认是否仍要创建。"
            ),
            "evidence": "内容包含分场/分镜/多年龄段角色",
        }
        super().__init__(self.payload["message"])


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_name(name: str) -> str:
    base = Path(str(name or "file")).name
    base = re.sub(r"[^\w.\-（）()《》\u4e00-\u9fff]+", "_", base, flags=re.UNICODE)
    return base[:120] or "file"


def _normalize_text_for_hash(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _decode_b64_value(item: dict) -> bytes:
    raw = str(item.get("content_base64") or item.get("data_base64") or item.get("base64") or "")
    if not raw and item.get("text") is not None:
        return str(item.get("text") or "").encode("utf-8")
    if "," in raw and str(raw).strip().startswith("data:"):
        raw = raw.split(",", 1)[1]
    try:
        return base64.b64decode(raw, validate=False)
    except Exception as exc:
        raise ValueError(f"文件 {item.get('filename') or 'upload'} base64 解码失败：{exc}") from exc


def _proposals_root(store_root: Path) -> Path:
    return Path(store_root) / "proposals"


def _index_path(store_root: Path) -> Path:
    return _proposals_root(store_root) / "index.json"


def _load_index(store_root: Path) -> dict:
    p = _index_path(store_root)
    if not p.exists():
        return {"by_key": {}, "by_hash": {}, "by_proposal": {}}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    data.setdefault("by_key", {})
    data.setdefault("by_hash", {})
    data.setdefault("by_proposal", {})
    return data


def _save_index(store_root: Path, index: dict) -> None:
    root = _proposals_root(store_root)
    root.mkdir(parents=True, exist_ok=True)
    p = _index_path(store_root)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


_PROPOSAL_ID_RE = re.compile(r"^prop_[A-Za-z0-9_-]+$")


def _proposal_path(store_root: Path, proposal_id: str) -> Path:
    pid = str(proposal_id or "")
    if not _PROPOSAL_ID_RE.fullmatch(pid):
        raise ValueError(f"非法的项目创建确认卡 ID：{proposal_id}")
    root = _proposals_root(store_root).resolve()
    p = (root / f"{pid}.json").resolve()
    if p.parent != root:
        raise ValueError(f"非法的项目创建确认卡 ID：{proposal_id}")
    return p


def load_proposal(store_root: Path, proposal_id: str) -> dict:
    p = _proposal_path(store_root, proposal_id)
    if not p.exists():
        raise FileNotFoundError(f"找不到项目创建确认卡：{proposal_id}")
    return json.loads(p.read_text(encoding="utf-8"))


def _save_proposal(store_root: Path, proposal: dict) -> dict:
    root = _proposals_root(store_root)
    root.mkdir(parents=True, exist_ok=True)
    p = _proposal_path(store_root, proposal["id"])
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(proposal, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)
    return proposal


def public_proposal(proposal: dict) -> dict:
    """给聊天消息/前端卡片用的公开投影（不把原始全文塞进 chat.json）。"""
    if not isinstance(proposal, dict):
        return {}
    keep = (
        "id",
        "kind",
        "content_hash",
        "chat_id",
        "recommended_type",
        "recommended_label",
        "allowed_types",
        "type_options",
        "reasons",
        "evidence",
        "summary",
        "meta",
        "status",
        "selected_type",
        "novel_id",
        "created_at",
        "updated_at",
        "reused",
    )
    out = {k: copy.deepcopy(proposal.get(k)) for k in keep if k in proposal}
    out["reused"] = bool(proposal.get("reused"))
    return out


def should_propose_from_text(text: str) -> bool:
    """判断对话消息是否像已提供可解析的剧本/小说材料，避免普通闲聊乱弹卡。"""
    t = str(text or "").strip()
    if len(t) < 20:
        return False
    patterns = (
        r"第\s*\d+\s*集",
        r"第\s*\d+\s*场",
        r"^\s*(?:旁白|画外音|对白|台词|动作|画面|场景|道具|合规|红线)\s*[:：]",
        r"(?:^|\n)\s*[^\n：:]{1,12}[:：]\s*[^\n]+",
        r"第\s*\d+\s*章",
        r"分镜|镜头语言|景别|特写|中景|全景|走位",
    )
    score = 0
    for pat in patterns:
        if re.search(pat, t, re.M):
            score += 1
    has_title = bool(re.search(r"《[^》]{1,40}》", t))
    explicit = bool(
        re.search(
            r"创建(?:一个|这个)?(?:短剧|短篇|长篇|项目|书)|新建项目|开书|做成?短剧|写成短剧|"
            r"按这个(?:做|创建|解析)|解析(?:一下|这个|剧本|文件)|做成?项目",
            t,
        )
    )
    if re.search(r"第\s*\d+\s*集|第\s*\d+\s*场", t):
        return True
    if score >= 2 and (len(t) >= 60 or explicit):
        return True
    if has_title and re.search(r"短剧|剧本|分镜|旁白|集", t) and len(t) >= 80:
        return True
    if explicit and len(t) >= 80 and score >= 1:
        return True
    # 长篇连载材料：多章或明确长篇
    chapters = re.findall(r"第\s*\d+\s*章", t)
    if len(chapters) >= 2 and len(t) >= 80:
        return True
    if explicit and re.search(r"长篇小说|长篇连载|连载", t) and len(t) >= 120:
        return True
    return False


def _parse_episode_sec(text: str, p: dict) -> int:
    if p.get("episode_sec"):
        try:
            return max(30, min(1800, int(p["episode_sec"])))
        except Exception:
            pass
    m = re.search(r"每集\s*(?:时长|约|目标)?\s*[:：]?\s*(\d+(?:\.\d+)?)\s*(分钟|min|秒|s)", text, re.I)
    if m:
        val = float(m.group(1))
        if m.group(2).lower() in {"分钟", "min"}:
            val *= 60
        return max(30, min(1800, int(round(val))))
    m2 = re.search(r"(\d+(?:\.\d+)?)\s*(分钟|min|秒|s)\s*[/／]?集", text, re.I)
    if m2:
        val = float(m2.group(1))
        if m2.group(2).lower() in {"分钟", "min"}:
            val *= 60
        return max(30, min(1800, int(round(val))))
    return 300


def _pick_aspect(text: str, p: dict) -> str:
    explicit = str(p.get("aspect") or "").strip()
    if explicit in {"16:9", "9:16", "1:1", "4:3"}:
        return explicit
    if re.search(r"9\s*[:：]\s*16|竖屏|竖版|抖音短剧", text):
        return "9:16"
    if re.search(r"16\s*[:：]\s*9|横屏|横版|电影画幅|年代", text):
        return "16:9"
    if re.search(r"4\s*[:：]\s*3", text):
        return "4:3"
    if re.search(r"1\s*[:：]\s*1", text):
        return "1:1"
    return "16:9"


def _pick_style(text: str, p: dict) -> tuple[str, str]:
    style = str(p.get("style") or "live").strip()
    if style not in _STYLE_LABELS:
        style = "live"
    label = str(p.get("style_label") or "").strip()
    if not label:
        if "年代" in text or "90年代" in text or "90 年代" in text:
            label = "年代写实"
        elif "古装" in text or "古代" in text:
            label = "古装写实"
        elif "悬疑" in text:
            label = "悬疑写实"
        else:
            label = _STYLE_LABELS.get(style, "真人写实")
    return style, label


def _image_ext_ok(filename: str) -> bool:
    return Path(str(filename or "")).suffix.lower() in _SUPPORTED_IMAGE_EXTS


def _title_from(text: str, filename: str, p: dict) -> str:
    title = str(p.get("title") or "").strip()
    if title:
        return title
    m = re.search(r"《([^》]{1,40})》", text or "")
    if m:
        return m.group(1).strip()
    if filename:
        stem = re.sub(r"\.(txt|md|markdown|docx|pdf|json)$", "", Path(filename).stem, flags=re.I)
        if stem.strip():
            return stem.strip()
    return "未命名项目"


def _stage_list(parsed: dict) -> list[dict]:
    out = []
    for c in parsed.get("characters") or []:
        if not isinstance(c, dict):
            continue
        if c.get("type") != "character_stage_card":
            continue
        out.append(
            {
                "id": c.get("id") or "",
                "name": c.get("name") or "",
                "stage": c.get("stage") or "",
                "stage_key": c.get("stage_key") or "",
                "stage_label": c.get("stage_label") or "",
                "role": c.get("role") or "",
                "age_range": c.get("age_range") or "",
                "face_id": c.get("face_id") or "",
                "voice_id": c.get("voice_id") or "",
                "narration_voice_id": c.get("narration_voice_id") or "",
                "clothing": c.get("clothing") or "",
            }
        )
    return out


def _characters_summary(stage_cards: list[dict]) -> list[dict]:
    by_name: dict[str, dict] = {}
    order: list[str] = []
    for c in stage_cards:
        nm = c.get("name") or ""
        if not nm:
            continue
        if nm not in by_name:
            by_name[nm] = {
                "name": nm,
                "role": c.get("role") or "",
                "stages": [],
                "stage_labels": [],
                "stage_keys": [],
                "face_ids": [],
                "voice_ids": [],
                "narration_voice_id": c.get("narration_voice_id") or "",
            }
            order.append(nm)
        rec = by_name[nm]
        if c.get("stage") and c["stage"] not in rec["stages"]:
            rec["stages"].append(c["stage"])
            rec["stage_labels"].append(c.get("stage_label") or c["stage"])
            rec["stage_keys"].append(c.get("stage_key") or "")
        if c.get("face_id"):
            rec["face_ids"].append(c["face_id"])
        if c.get("voice_id"):
            rec["voice_ids"].append(c["voice_id"])
        if not rec.get("narration_voice_id") and c.get("narration_voice_id"):
            rec["narration_voice_id"] = c["narration_voice_id"]
    out = [by_name[n] for n in order]
    for r in out:
        r["stage_count"] = len(r["stages"])
    return out


def _style_preview(style_bible: dict) -> dict:
    sb = style_bible or {}
    sn = sb.get("sound_narration") or {}
    ac = sb.get("art_color") or {}
    return {
        "title": sb.get("title") or "全局导演风格卡",
        "style_tags": list(sb.get("style_tags") or []),
        "custom_tags": list(sb.get("custom_tags") or []),
        "reference_vibe": sb.get("reference_vibe") or "",
        "performance_guide": list(sb.get("performance_guide") or []),
        "camera_language": sb.get("camera_language") or "",
        "art_color": ac.get("summary") or "",
        "sound_narration": sn.get("narration") or "",
        "bgm": sn.get("bgm") or "",
        "ambient": sn.get("ambient") or "",
        "red_lines": list(sb.get("red_lines") or []),
        "confirmed": bool(sb.get("confirmed")),
        "frozen": bool(sb.get("frozen")),
    }


def _build_evidence(text: str, parsed: dict, *, files_meta: list[dict], images_meta: list[dict], p: dict) -> dict:
    eps = [e for e in (parsed.get("episodes") or []) if isinstance(e, dict)]
    ep_count = len(eps)
    scene_count = sum(len(e.get("scenes") or []) for e in eps)
    dcards = list(parsed.get("dialogue_cards") or [])
    vo_count = sum(1 for d in dcards if (d.get("dialogue_mode") or d.get("kind")) == "offscreen_voiceover")
    on_count = sum(1 for d in dcards if (d.get("dialogue_mode") or d.get("kind")) == "onscreen_dialogue")
    action_count = sum(1 for d in dcards if (d.get("dialogue_mode") or d.get("kind")) == "action_no_dialogue")
    stage_cards = _stage_list(parsed)
    chars = _characters_summary(stage_cards)
    multi_age = [c for c in chars if c.get("stage_count", 0) >= 2]
    chapters = len(re.findall(r"第\s*[\d零一二三四五六七八九十百]+\s*章", text or ""))
    ep_heading_count = len(
        re.findall(r"(?:^|\n)\s*(?:#+\s*)?(?:【\s*)?第\s*[零一二三四五六七八九十百\d]+\s*集", text or "", re.M)
    )
    scene_heading_count = len(
        re.findall(r"(?:^|\n)\s*(?:#+\s*)?(?:【\s*)?第\s*[零一二三四五六七八九十百\d]+\s*场", text or "", re.M)
    )
    shot_hits = len(
        re.findall(r"分镜|镜头语言|景别|特写|近景|中景|全景|远景|推镜|拉镜|摇镜|跟拍|走位|切镜|画面\s*[:：]", text or "")
    )
    narration_markers = len(re.findall(r"(?:^|\n)\s*(?:旁白|画外音)\s*[:：]", text or ""))
    dialogue_markers = len(re.findall(r"(?:^|\n)\s*(?:对白|台词)\s*[:：]", text or ""))
    # 仅统计真正的角色台词（排除 主要人物：/地点：/合规： 等说明标签）
    _non_speaker = r"(?:主要人物|人物表|角色表|人物|角色|道具|合规|边界|红线|注意|禁忌|场景|地点|时间|画面|动作|旁白|画外音|内心|独白|备注|说明)"
    speaker_lines = len(
        re.findall(
            r"(?:^|\n)\s*(?!" + _non_speaker + r"\s*[:：])[\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z0-9_·]{0,7}\s*[:：]\s*[^\n]{2,}",
            text or "",
            re.M,
        )
    )
    script_marker_total = len(
        re.findall(
            r"(?:^|\n)\s*(?:第\s*[\d零一二三四五六七八九十百]+\s*[集场]|旁白|画外音|对白|台词|动作|画面|场景|道具|合规|红线)\s*[:：]?",
            text or "",
            re.M,
        )
    )
    volume = len(text or "")
    prose_with_chapters = chapters >= 2 and ep_heading_count < 1 and scene_heading_count < 1
    if prose_with_chapters:
        # 章节体长篇/短篇小说材料：不把「第1章 / 说明标签」误算成同屏对白
        vo_evidence = narration_markers
        on_evidence = dialogue_markers
        action_evidence = 0
    else:
        vo_evidence = vo_count or narration_markers
        on_evidence = on_count if (on_count or not speaker_lines) else min(on_count, speaker_lines)
        action_evidence = action_count
    return {
        "episode_count": ep_count,
        "episode_heading_count": ep_heading_count,
        "scene_heading_count": scene_heading_count,
        "scene_count": scene_count,
        "chapter_count": chapters,
        "shot_hints": shot_hits,
        "narration_count": vo_evidence,
        "narration_marker_count": narration_markers,
        "onscreen_dialogue_count": on_evidence,
        "dialogue_marker_count": dialogue_markers,
        "speaker_lines": speaker_lines,
        "action_count": action_evidence,
        "script_marker_total": script_marker_total,
        "stage_cards": stage_cards,
        "characters": chars,
        "multi_age_characters": multi_age,
        "volume_chars": volume,
        "file_count": len(files_meta),
        "image_count": len(images_meta),
        "files": files_meta,
        "images": images_meta,
        "chapters_explicit": chapters,
        "prose_with_chapters": prose_with_chapters,
        "explicit_serial": bool(re.search(r"长篇小说|长篇连载|网络长篇|\bserial\b", text or "", re.I)),
    }


def _recommend(evidence: dict, p: dict) -> str:
    # 仅显式传入 recommended_type 才强制推荐；guess_project_params_from_text 的
    # project_type 默认值不能当成推荐结果，否则所有材料都会被误判成短剧。
    forced = str(p.get("recommended_type") or "").strip()
    if forced in VALID_FORMATS:
        return forced
    ep = int(evidence.get("episode_count") or 0)
    scenes = int(evidence.get("scene_count") or 0)
    vo = int(evidence.get("narration_count") or 0)
    on = int(evidence.get("onscreen_dialogue_count") or 0)
    shots = int(evidence.get("shot_hints") or 0)
    multi = len(evidence.get("multi_age_characters") or [])
    chapters = int(evidence.get("chapter_count") or 0)
    vol = int(evidence.get("volume_chars") or 0)
    markers = int(evidence.get("script_marker_total") or 0)
    explicit_serial = bool(evidence.get("explicit_serial"))
    ep_head = int(evidence.get("episode_heading_count") or 0)
    scene_head = int(evidence.get("scene_heading_count") or 0)

    # 章节体小说材料（有章标题、无集/场标题）→ 长篇/短篇优先，不误判成短剧
    if chapters >= 4 and ep_head < 2 and scene_head < 2:
        return FORMAT_SERIAL
    if explicit_serial and (chapters >= 2 or vol >= 500) and ep_head < 2 and scene_head < 2:
        return FORMAT_SERIAL

    # 有明确多集/多场/分镜/旁白对白/多年龄段角色证据 → 短剧优先
    script_signal = (
        ep >= 2
        or scenes >= 2
        or ep_head >= 2
        or scene_head >= 2
        or (vo + on) >= 2
        or (multi > 0 and (shots > 0 or markers >= 2))
        or (shots >= 1 and ep >= 1 and scenes >= 1 and markers >= 2)
    )
    if script_signal:
        return FORMAT_SHORT_DRAMA
    # 长篇连载材料：多章 / 明确连载 / 大体积
    if chapters >= 4 or (explicit_serial and vol >= 120) or vol >= 12000:
        return FORMAT_SERIAL
    # 只有图片没有文本时，默认按短剧视觉参考项目推荐（卡片可切换）
    if evidence.get("image_count") and not evidence.get("volume_chars"):
        return FORMAT_SHORT_DRAMA
    return FORMAT_SHORT_STORY


def _build_reasons(evidence: dict, recommended: str) -> list[dict]:
    ep = int(evidence.get("episode_count") or 0)
    scenes = int(evidence.get("scene_count") or 0)
    vo = int(evidence.get("narration_count") or 0)
    on = int(evidence.get("onscreen_dialogue_count") or 0)
    shots = int(evidence.get("shot_hints") or 0)
    multi = evidence.get("multi_age_characters") or []
    chars = evidence.get("characters") or []
    vol = int(evidence.get("volume_chars") or 0)
    files_n = int(evidence.get("file_count") or 0)
    images_n = int(evidence.get("image_count") or 0)
    chapters = int(evidence.get("chapter_count") or 0)

    stage_txt = ""
    if multi:
        bits = []
        for c in multi[:4]:
            bits.append(f"{c.get('name')}（{'/'.join(c.get('stage_labels') or c.get('stages') or [])}）")
        stage_txt = "；".join(bits)
    elif chars:
        stage_txt = "、".join(c.get("name") or "" for c in chars[:6])
    else:
        stage_txt = "未检测到明确多年龄段角色"

    return [
        {
            "key": "episodes",
            "label": "集数 / 分集",
            "value": (f"检测到 {ep} 集" if ep else "未检测到分集标题")
            + (f" · {chapters} 章" if chapters else ""),
            "hit": ep >= 2 or (chapters >= 4 and ep < 2),
        },
        {
            "key": "scenes",
            "label": "分场",
            "value": f"检测到 {scenes} 场" if scenes else "未检测到分场标题",
            "hit": scenes >= 2,
        },
        {
            "key": "shots",
            "label": "分镜线索",
            "value": f"含 {shots} 处分镜/镜头/景别/画面线索" if shots else "未检测到分镜线索",
            "hit": shots > 0,
        },
        {
            "key": "narration_dialogue",
            "label": "旁白 / 对白",
            "value": f"旁白 {vo} 条（画外音）· 同屏短句 {on} 条（对白）",
            "hit": (vo + on) > 0,
        },
        {
            "key": "multi_age",
            "label": "多年龄段角色",
            "value": stage_txt,
            "hit": bool(multi),
        },
        {
            "key": "volume",
            "label": "体量",
            "value": f"原文 {vol} 字 · 文件 {files_n} 个 · 图片 {images_n} 张"
            + (f" · 章节 {chapters} 章" if chapters else ""),
            "hit": vol >= 200 or files_n > 0 or images_n > 0,
        },
    ]


def build_proposal(
    store_root: Path,
    store,
    *,
    chat_id: str = "",
    text: str = "",
    files: list[dict] | None = None,
    images: list[dict] | None = None,
    params: dict | None = None,
) -> dict:
    """解析文本/文件/图片，生成并持久化一张「项目创建确认卡」提案。

    同一 chat_id + 同内容 hash 的提案会复用已有提案（避免重复卡片/重复项目）。
    """
    store_root = Path(store_root)
    files_in = list(files or [])
    images_in = list(images or [])
    p_in = dict(params or {})

    decoded_files: list[dict] = []
    for i, f in enumerate(files_in):
        if not isinstance(f, dict):
            continue
        fname = str(f.get("filename") or f"file_{i + 1}.txt")
        data = _decode_b64_value(f)
        info = doc_import.extract_text(fname, data)
        decoded_files.append(
            {
                "filename": info.get("filename") or fname,
                "ext": info.get("ext") or "",
                "bytes": len(data),
                "text": info.get("text") or "",
                "warnings": info.get("warnings") or [],
                "data": data,
            }
        )

    decoded_images: list[dict] = []
    for i, im in enumerate(images_in):
        if not isinstance(im, dict):
            continue
        fname = str(im.get("filename") or im.get("name") or f"image_{i + 1}.png")
        if not _image_ext_ok(fname):
            # 仍允许上传，但标记类型；前端只传图片
            pass
        data = _decode_b64_value(im)
        decoded_images.append(
            {
                "filename": _safe_name(fname),
                "bytes": len(data),
                "data": data,
                "sha256": hashlib.sha256(data).hexdigest()[:16],
            }
        )

    file_text = "\n\n".join(
        (f"===== 文件：{f['filename']} =====\n" if len(decoded_files) > 1 else "") + f["text"]
        for f in decoded_files
    )
    provided_text = str(text or "")
    combined_text = "\n\n".join(x for x in (file_text, provided_text) if str(x or "").strip())
    if not combined_text.strip():
        # 仅图片：用图片名生成可解析的最小占位材料（不伪造剧情）
        names = "、".join(im["filename"] for im in decoded_images) or "未命名项目"
        combined_text = f"参考图片：{names}"

    # 内容 hash：文本归一化 + 图片字节 hash（同内容同对话幂等）
    hash_src = _normalize_text_for_hash(combined_text)
    if decoded_images:
        hash_src += "|IMG:" + ",".join(im["sha256"] for im in decoded_images)
    content_hash = hashlib.sha256(hash_src.encode("utf-8")).hexdigest()[:32]
    key = f"{chat_id}:{content_hash}" if chat_id else content_hash

    index = _load_index(store_root)
    existing_pid = (index.get("by_key") or {}).get(key)
    if existing_pid:
        try:
            existing = load_proposal(store_root, existing_pid)
            existing["reused"] = True
            # 如果已有项目（by_hash），同步状态
            if not existing.get("novel_id"):
                nid = (index.get("by_hash") or {}).get(content_hash)
                if nid:
                    existing["novel_id"] = nid
                    existing["status"] = "created"
            return existing
        except FileNotFoundError:
            pass

    p = doc_import.guess_project_params_from_text(combined_text, p_in)
    # 显式覆盖优先（卡片预解析参数/测试参数）
    for k in ("title", "episode_count", "episode_sec", "aspect", "style", "style_label", "age_split", "protagonist", "genre", "tone"):
        if p_in.get(k) not in (None, ""):
            p[k] = p_in[k]
    # 重新判定单集时长/画幅（更贴近文本）
    p["episode_sec"] = _parse_episode_sec(combined_text, p)
    p["aspect"] = _pick_aspect(combined_text, p)
    style, style_label = _pick_style(combined_text, p)
    p["style"] = style
    p["style_label"] = style_label
    chapter_count0 = len(re.findall(r"第\s*[\d零一二三四五六七八九十百]+\s*章", combined_text))
    ep_head0 = len(re.findall(r"(?:^|\n)\s*(?:#+\s*)?(?:【\s*)?第\s*[零一二三四五六七八九十百\d]+\s*集", combined_text, re.M))
    scene_head0 = len(re.findall(r"(?:^|\n)\s*(?:#+\s*)?(?:【\s*)?第\s*[零一二三四五六七八九十百\d]+\s*场", combined_text, re.M))
    prose_chapters = chapter_count0 >= 2 and ep_head0 < 1 and scene_head0 < 1
    if prose_chapters and not p_in.get("age_split"):
        p["age_split"] = "1stage"
    age_split = str(p.get("age_split") or "4stages").strip()
    if age_split not in {"4stages", "3stages", "2stages", "1stage"}:
        age_split = "4stages"
    p["age_split"] = age_split
    if not p.get("protagonist"):
        m_pro = re.search(r"(?:主角|男主|女主|主要人物)\s*[:：]\s*([\u4e00-\u9fffA-Za-z0-9_]{1,12})", combined_text)
        if m_pro:
            p["protagonist"] = m_pro.group(1).strip()
        elif "陈默" in combined_text:
            p["protagonist"] = "陈默"

    filename0 = decoded_files[0]["filename"] if decoded_files else "对话文本.txt"
    parsed = doc_import.parse_structure(combined_text, filename=filename0, params=p)
    title = _title_from(combined_text, filename0 if decoded_files else "", p)
    p["title"] = title

    files_meta = [
        {
            "filename": f["filename"],
            "ext": f["ext"],
            "bytes": f["bytes"],
            "chars": len(f["text"]),
            "warnings": f["warnings"],
        }
        for f in decoded_files
    ]
    images_meta = [
        {"filename": im["filename"], "bytes": im["bytes"], "sha256": im["sha256"]}
        for im in decoded_images
    ]
    evidence = _build_evidence(
        combined_text, parsed, files_meta=files_meta, images_meta=images_meta, p=p
    )
    recommended = _recommend(evidence, p)
    reasons = _build_reasons(evidence, recommended)

    ep_detected = len(parsed.get("episodes") or [])
    chapters_n = int(evidence.get("chapter_count") or 0)
    if recommended == FORMAT_SHORT_DRAMA:
        ep_count = int(p_in.get("episode_count") or ep_detected or 4)
    elif recommended == FORMAT_SERIAL:
        ep_count = int(p_in.get("episode_count") or chapters_n or 20)
    else:
        ep_count = int(p_in.get("episode_count") or 1)
    episode_sec = int(p.get("episode_sec") or 300)
    aspect = str(p.get("aspect") or "16:9")
    genre = str(p.get("genre") or ("年代写实生活流" if "年代" in combined_text else "都市/生活"))
    tone = str(p.get("tone") or "草根荒诞悲喜剧 + 温情克制")

    # 全局导演风格卡预览（未确认）
    seed = combined_text[:4000]
    sb = style_mod.default_style_bible(seed_text=seed, params={**p, "episode_count": ep_count, "episode_sec": episode_sec, "aspect": aspect})
    sb_preview = _style_preview(sb)

    stage_cards = evidence["stage_cards"]
    chars_summary = evidence["characters"]
    scenes = []
    for loc in parsed.get("locations") or []:
        if not isinstance(loc, dict):
            continue
        scenes.append(
            {
                "name": loc.get("name") or "",
                "time_of_day": loc.get("time_of_day") or "",
                "visual": loc.get("visual") or "",
                "lighting": loc.get("lighting") or "",
            }
        )
    props = list(parsed.get("key_props") or [])
    red_lines = list(dict.fromkeys(list(parsed.get("compliance") or []) + list(sb.get("red_lines") or [])))
    episodes_preview = []
    for i, ep in enumerate(parsed.get("episodes") or [], start=1):
        episodes_preview.append(
            {
                "index": int(ep.get("index") or i),
                "title": ep.get("title") or f"第{i}集",
                "emotion": ep.get("emotion") or "",
                "hook": ep.get("hook") or "",
                "scenes_count": len(ep.get("scenes") or []),
                "target_sec": int(ep.get("target_sec") or episode_sec),
                "summary": ep.get("summary") or "",
                "source_char_count": int(ep.get("source_char_count") or 0),
                "lazy_scenes": True,
                "confirmed": False,
            }
        )

    vo_count = int(evidence.get("narration_count") or 0)
    on_count = int(evidence.get("onscreen_dialogue_count") or 0)
    summary_line = f"推荐创建为「{_TYPE_LABELS.get(recommended, recommended)}」（{recommended}）："
    if recommended == FORMAT_SHORT_DRAMA:
        summary_line += (
            f"{ep_count} 集 · {evidence.get('scene_count', 0)} 场 · "
            f"旁白 {vo_count} 条（画外音）· 同屏短句 {on_count} 条（对白）"
        )
        if evidence.get("multi_age_characters"):
            summary_line += " · 多年龄段角色：" + "、".join(
                f"{c['name']}({'/'.join(c.get('stages') or [])})" for c in evidence["multi_age_characters"][:3]
            )
    elif recommended == FORMAT_SERIAL:
        summary_line += f"{chapters_n or ep_count} 章 · 原文 {evidence.get('volume_chars', 0)} 字 · 长篇连载结构"
    else:
        summary_line += f"原文 {evidence.get('volume_chars', 0)} 字 · 单篇完整故事"

    meta = {
        "title": title,
        "episode_count": ep_count,
        "episode_sec": episode_sec,
        "aspect": aspect,
        "style": style,
        "style_label": style_label,
        "age_split": age_split,
        "age_split_label": {
            "4stages": "童年 / 少年 / 青年 / 成年（4段）",
            "3stages": "少年 / 青年 / 成年（3段）",
            "2stages": "少年 / 成年（2段）",
            "1stage": "只用成年（1段）",
        }.get(age_split, age_split),
        "genre": genre,
        "tone": tone,
        "protagonist": str(p.get("protagonist") or ""),
        "logline": str(parsed.get("front_matter") or "").strip()[:200] or title,
        "style_bible": sb_preview,
        "characters": chars_summary,
        "stage_cards": stage_cards,
        "scenes": scenes,
        "props": props,
        "red_lines": red_lines,
        "episodes_preview": episodes_preview,
        "dialogue_summary": {
            "narration_count": vo_count,
            "onscreen_dialogue_count": on_count,
            "narration_mode": "offscreen_voiceover",
            "onscreen_dialogue_mode": "onscreen_dialogue",
            "action_count": int(evidence.get("action_count") or 0),
            "narration_policy": "旁白 = 画外音（offscreen_voiceover，needs_lipsync=false，闭口/静音参考，decode 后混入旁白）",
            "dialogue_policy": "同屏短句 = 对白（onscreen_dialogue，needs_lipsync=true，fitted.wav 钉扎口型）",
        },
        "files": files_meta,
        "images": images_meta,
    }

    proposal_id = "prop_" + content_hash[:10] + "_" + uuid.uuid4().hex[:4]
    proposal_dir = _proposals_root(store_root) / proposal_id
    raw_dir = proposal_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    saved_files = []
    for f in decoded_files:
        fp = raw_dir / _safe_name(f["filename"])
        if fp.exists():
            fp = raw_dir / f"{fp.stem}_{uuid.uuid4().hex[:4]}{fp.suffix}"
        fp.write_bytes(f["data"])
        saved_files.append(
            {
                "filename": f["filename"],
                "path": str(fp.relative_to(store_root)),
                "ext": f["ext"],
                "bytes": f["bytes"],
                "chars": len(f["text"]),
            }
        )
    img_dir = proposal_dir / "images"
    saved_images = []
    for im in decoded_images:
        img_dir.mkdir(parents=True, exist_ok=True)
        ip = img_dir / im["filename"]
        if ip.exists():
            ip = img_dir / f"{ip.stem}_{uuid.uuid4().hex[:4]}{ip.suffix}"
        ip.write_bytes(im["data"])
        saved_images.append(
            {
                "filename": im["filename"],
                "path": str(ip.relative_to(store_root)),
                "bytes": im["bytes"],
                "sha256": im["sha256"],
            }
        )
    source_path = proposal_dir / "source.txt"
    source_path.write_text(combined_text, encoding="utf-8")
    meta["files"] = [
        {**m, "raw_path": saved_files[i]["path"] if i < len(saved_files) else ""}
        for i, m in enumerate(meta["files"])
    ]
    meta["images"] = [
        {**m, "path": saved_images[i]["path"] if i < len(saved_images) else ""}
        for i, m in enumerate(meta["images"])
    ]

    type_options = [
        {
            "type": t,
            "label": _TYPE_LABELS[t],
            "desc": _TYPE_DESCS[t],
            "recommended": t == recommended,
        }
        for t in (FORMAT_SHORT_DRAMA, FORMAT_SHORT_STORY, FORMAT_SERIAL)
    ]
    proposal = {
        "id": proposal_id,
        "kind": "project_create",
        "content_hash": content_hash,
        "chat_id": chat_id,
        "recommended_type": recommended,
        "recommended_label": _TYPE_LABELS.get(recommended, recommended),
        "allowed_types": [FORMAT_SHORT_DRAMA, FORMAT_SHORT_STORY, FORMAT_SERIAL],
        "type_options": type_options,
        "reasons": reasons,
        "evidence": evidence,
        "summary": summary_line,
        "meta": meta,
        "status": "pending",
        "selected_type": "",
        "novel_id": "",
        "created_at": _now(),
        "updated_at": _now(),
        "params": p,
        "user_input_text": provided_text[:4000],
        "saved_files": saved_files,
        "saved_images": saved_images,
        "source_path": str(source_path.relative_to(store_root)),
        "parsed_meta": parsed.get("meta") or {},
        "reused": False,
    }
    _save_proposal(store_root, proposal)
    index.setdefault("by_key", {})[key] = proposal_id
    _save_index(store_root, index)
    return proposal


def build_proposal_from_text(
    store_root: Path,
    store,
    *,
    chat_id: str,
    text: str,
    params: dict | None = None,
) -> dict:
    """对话文本解析入口：仅在 should_propose_from_text 命中时由主流程调用。"""
    return build_proposal(store_root, store, chat_id=chat_id, text=text, params=params)


def attach_proposal_to_chat(store, chat: dict, proposal: dict) -> dict:
    """把确认卡挂到会话最后一条 assistant 消息（若该卡尚未出现）。"""
    msgs = chat.setdefault("messages", [])
    pub = public_proposal(proposal)
    for m in msgs:
        if (m.get("project_proposal") or {}).get("id") == pub.get("id"):
            # 已挂过：若状态更新（created）同步一次
            if m["project_proposal"].get("status") != pub.get("status") or (
                pub.get("novel_id") and m["project_proposal"].get("novel_id") != pub.get("novel_id")
            ):
                m["project_proposal"].update(
                    {
                        "status": pub.get("status"),
                        "novel_id": pub.get("novel_id"),
                        "selected_type": pub.get("selected_type"),
                        "updated_at": pub.get("updated_at"),
                    }
                )
                store.save_chat(chat)
            return pub
    # 优先挂到末尾 assistant；若最后是 user 则新建一条 assistant 卡片消息
    target = None
    for m in reversed(msgs):
        if m.get("role") == "assistant":
            target = m
            break
    if target is None or (msgs and msgs[-1] is not target and msgs[-1].get("role") == "user"):
        target = {
            "role": "assistant",
            "content": "已完成内容解析，请在下方【项目创建确认卡】确认项目类型与元数据后直接创建。",
        }
        msgs.append(target)
    target["project_proposal"] = pub
    store.save_chat(chat)
    return pub


def _update_proposal_in_chat(store, proposal: dict) -> None:
    chat_id = proposal.get("chat_id") or ""
    if not chat_id or store is None:
        return
    try:
        chat = store.load_chat(chat_id)
    except Exception:
        return
    changed = False
    pub = public_proposal(proposal)
    for m in chat.get("messages") or []:
        pp = m.get("project_proposal") if isinstance(m, dict) else None
        if isinstance(pp, dict) and pp.get("id") == proposal.get("id"):
            pp.update(
                {
                    "status": pub.get("status") or "created",
                    "selected_type": pub.get("selected_type") or "",
                    "novel_id": pub.get("novel_id") or "",
                    "updated_at": pub.get("updated_at") or _now(),
                }
            )
            changed = True
    # 开书对话与新建作品绑定：之后新开对话归档，旧开书对话会出现在该作品的历史会话里
    if pub.get("status") == "created" and str(pub.get("novel_id") or "").strip():
        nid = str(pub.get("novel_id") or "").strip()
        if not str(chat.get("novel_id") or "").strip():
            chat["novel_id"] = nid
            changed = True
        if isinstance(chat.get("draft"), dict) and not str(chat["draft"].get("novel_id") or "").strip():
            chat["draft"]["novel_id"] = nid
            changed = True
    if changed:
        try:
            store.save_chat(chat)
        except Exception:
            pass


def _read_proposal_files(store_root: Path, proposal: dict) -> list[dict]:
    files: list[dict] = []
    for sf in proposal.get("saved_files") or []:
        fp = Path(store_root) / str(sf.get("path") or "")
        if fp.exists():
            files.append(
                {
                    "filename": sf.get("filename") or fp.name,
                    "content_base64": base64.b64encode(fp.read_bytes()).decode("ascii"),
                }
            )
    if not files:
        sp = Path(store_root) / str(proposal.get("source_path") or "")
        if sp.exists():
            text = sp.read_text(encoding="utf-8")
        else:
            text = json.dumps(proposal.get("meta") or {}, ensure_ascii=False)
        title = str((proposal.get("meta") or {}).get("title") or "对话内容").strip() or "对话内容"
        files = [
            {
                "filename": _safe_name(title + ".txt"),
                "content_base64": base64.b64encode(text.encode("utf-8")).decode("ascii"),
            }
        ]
    return files


def _read_proposal_images(store_root: Path, proposal: dict) -> list[dict]:
    out = []
    for si in proposal.get("saved_images") or []:
        ip = Path(store_root) / str(si.get("path") or "")
        if ip.exists():
            out.append(
                {
                    "filename": si.get("filename") or ip.name,
                    "content_base64": base64.b64encode(ip.read_bytes()).decode("ascii"),
                }
            )
    return out


def _bind_proposal_images(store_root: Path, store, novel_id: str, proposal: dict) -> dict:
    """短剧创建后把确认卡里的参考图落成待确认 Diff（不自动覆盖旧资产）。"""
    from app.video import cards as cards_mod

    images = _read_proposal_images(store_root, proposal)
    if not images:
        return {"saved": [], "diffs": []}
    meta = proposal.get("meta") or {}
    stage_cards = meta.get("stage_cards") or []
    scenes = meta.get("scenes") or []
    bindings = []
    for im in images:
        fn = str(im.get("filename") or "")
        kind, name = "style", "global"
        for sc in stage_cards:
            label = str(sc.get("stage_label") or "")
            nm = str(sc.get("name") or "")
            if label and label in fn:
                kind, name = "character", label
                break
            if nm and nm in fn and str(sc.get("stage") or "") in fn:
                kind, name = "character", nm
                break
        else:
            if kind == "style":
                for sc in scenes:
                    if sc.get("name") and sc["name"] in fn:
                        kind, name = "scene", sc["name"]
                        break
        bindings.append({"card_kind": kind, "card_name": name, "apply_to_all": name == "*"})
    try:
        res = cards_mod.import_images(
            store_root, novel_id, files=images, bindings=bindings, store=store
        )
        return {"saved": res.get("saved") or [], "diffs": res.get("diffs") or []}
    except Exception:
        return {"saved": [], "diffs": []}


def _create_short_drama(
    store_root: Path,
    store,
    proposal: dict,
    meta: dict,
    applied: dict,
) -> tuple[str, dict]:
    from app.video import cards as cards_mod

    files = _read_proposal_files(store_root, proposal)
    params = {
        "title": meta.get("title") or "未命名短剧",
        "episode_count": applied["episode_count"],
        "episode_sec": applied["episode_sec"],
        "aspect": applied["aspect"],
        "style": applied["style"],
        "style_label": applied["style_label"],
        "age_split": applied["age_split"],
        "protagonist": meta.get("protagonist") or "",
        "genre": meta.get("genre") or "年代写实生活流",
        "tone": meta.get("tone") or "草根荒诞悲喜剧 + 温情克制",
        "compliance": list(meta.get("red_lines") or []),
        "project_type": FORMAT_SHORT_DRAMA,
    }
    res = cards_mod.create_imported_drama(
        store_root,
        files=files,
        params=params,
        store=store,
        chat_id=str(proposal.get("chat_id") or ""),
    )
    nid = res.get("novel_id") or res.get("novel", {}).get("id")
    if not nid:
        raise RuntimeError("短剧项目创建失败：未返回项目 ID")
    # 元数据以卡片最终编辑值为准
    try:
        novel = store.load_novel(nid)
        nm = dict(novel.get("meta") or {})
        nm.update(
            {
                "episode_count": applied["episode_count"],
                "episode_sec": applied["episode_sec"],
                "aspect": applied["aspect"],
                "style_label": applied["style_label"],
                "age_split": applied["age_split"],
                "format": FORMAT_SHORT_DRAMA,
                "project_type": FORMAT_SHORT_DRAMA,
            }
        )
        novel["meta"] = nm
        novel["project_type"] = FORMAT_SHORT_DRAMA
        store.save_novel(novel)
    except Exception:
        pass
    img_res = _bind_proposal_images(store_root, store, nid, proposal)
    route = {
        "kind": "video",
        "page": "purify",
        "hash": f"#/book/{nid}/video/purify",
        "label": "视频工作室 · 提纯 / 短剧底稿",
    }
    return nid, {"route": route, "images": img_res, "payload": res}


def _create_desk_project(
    store_root: Path,
    store,
    proposal: dict,
    chosen: str,
    meta: dict,
    applied: dict,
) -> tuple[str, dict]:
    """创建短篇 / 长篇项目（进书桌，不进视频流水线，不自动批量生成）。"""
    from app.fanqie_rules import resolve_book_scale

    source = ""
    sp = Path(store_root) / str(proposal.get("source_path") or "")
    if sp.exists():
        source = sp.read_text(encoding="utf-8")
    is_short = chosen == FORMAT_SHORT_STORY
    title = str(meta.get("title") or "未命名项目")
    logline = str(meta.get("logline") or "").strip()
    try:
        settings = store.load_settings() or {}
    except Exception:
        settings = {}
    if is_short:
        scale = resolve_book_scale(
            chapters=int(applied.get("episode_count") or 4) or 4,
            words_per_chapter=1000,
            target_words=0,
            settings=settings,
            short=True,
        )
        target_words = int(scale["target_words"])
        target_chapters = max(4, int(scale["chapters"]))
        wpc = int(scale["words_per_chapter"])
    else:
        target_words = 0
        target_chapters = max(1, int(applied.get("episode_count") or 20))
        wpc = max(1500, min(2000, int(settings.get("words_per_chapter") or 1800)))
    meta_in = {
        "title": title,
        "topic": logline or (source[:200] if source else title),
        "genre": str(meta.get("genre") or ("短篇" if is_short else "都市")),
        "style": str(meta.get("style_advice") or ("番茄短篇，开篇入题，冲突强，完结干净" if is_short else "网文，节奏明快，对话自然")),
        "words_per_chapter": wpc,
        "target_words": target_words if is_short else 0,
        "target_chapters": target_chapters,
        "book_chapters": target_chapters,
        "format": chosen,
        "user_guide": (
            "遵守番茄短篇规范：分章上传、无导流套话、完结闭环"
            if is_short
            else "长篇连载：强主线、分卷推进、稳定更新"
        ),
        "chat_id": str(proposal.get("chat_id") or ""),
        "idea": {
            "core_conflict": logline[:120],
            "hooks": [logline] if logline else [],
            "source_format": "project_proposal",
        },
        "source_text": source[:60000],
    }
    novel = store.create_novel(meta_in)
    nm = dict(novel.get("meta") or {})
    nm.update(
        {
            "episode_count": applied["episode_count"],
            "episode_sec": applied["episode_sec"],
            "aspect": applied["aspect"],
            "style_label": applied["style_label"],
            "age_split": applied["age_split"],
            "source_text": source[:60000],
        }
    )
    novel["meta"] = nm
    # 章节壳：用解析出的分集标题/摘要做起始章节，不自动写正文、不批量生成
    eps = meta.get("episodes_preview") or []
    chapters = []
    if eps:
        for i, ep in enumerate(eps, start=1):
            chapters.append(
                {
                    "number": int(ep.get("index") or i),
                    "title": ep.get("title") or f"第{i}章",
                    "status": "planned",
                    "summary": ep.get("summary") or "",
                    "text": "",
                }
            )
    else:
        chapters.append(
            {
                "number": 1,
                "title": "第1章",
                "status": "planned",
                "summary": logline[:120],
                "text": "",
            }
        )
    novel["chapters"] = chapters
    # 参考图挂到项目 idea/meta（书桌项目不跑卡片模式）
    imgs = proposal.get("saved_images") or []
    if imgs:
        nm["reference_images"] = [
            {"filename": im.get("filename"), "sha256": im.get("sha256"), "source": "project_proposal"}
            for im in imgs
        ]
        novel["meta"] = nm
    store.save_novel(novel)
    route = {
        "kind": "desk",
        "tab": "text",
        "hash": f"#/book/{novel['id']}",
        "label": "书桌 · 短篇写作页" if is_short else "书桌 · 长篇写作页",
    }
    return novel["id"], {"route": route, "payload": {"novel": novel}}


def create_project_from_proposal(
    store_root: Path,
    store,
    proposal_id: str,
    *,
    project_type: str = "",
    episode_count: int | None = None,
    episode_sec: int | None = None,
    aspect: str | None = None,
    style: str | None = None,
    age_split: str | None = None,
    title: str | None = None,
    confirm_override: bool = False,
) -> dict:
    """点击确认卡类型按钮：幂等创建项目 + 返回直接路由目标。"""
    store_root = Path(store_root)
    with _CREATE_LOCK:
        proposal = load_proposal(store_root, proposal_id)
        recommended = normalize_format(proposal.get("recommended_type") or FORMAT_SHORT_STORY, FORMAT_SHORT_STORY)
        chosen = normalize_format(project_type or recommended, recommended)
        if chosen not in VALID_FORMATS:
            chosen = recommended

        # 跨意图二次确认：推荐短剧 → 短篇/长篇，必须显式确认
        if recommended == FORMAT_SHORT_DRAMA and chosen != FORMAT_SHORT_DRAMA and not confirm_override:
            raise CrossIntentConfirmRequired(recommended, chosen)

        index = _load_index(store_root)
        content_hash = str(proposal.get("content_hash") or "")

        # 幂等 1：该提案已经以「同一目标类型」创建过（跨类型覆盖创建不误复用）
        existing_id = str(proposal.get("novel_id") or "")
        if existing_id:
            try:
                novel = store.load_novel(existing_id)
                existing_fmt = normalize_format((novel.get("meta") or {}).get("format") or proposal.get("selected_type") or chosen)
                if existing_fmt == chosen:
                    return _existing_result(store, novel, proposal, chosen, idempotent=True)
            except FileNotFoundError:
                pass

        # 幂等 2：同内容 hash + 同目标类型已由其他对话/重复点击创建
        hash_nid = (index.get("by_hash_type") or {}).get(f"{content_hash}:{chosen}") or ""
        if not hash_nid:
            legacy = (index.get("by_hash") or {}).get(content_hash)
            if legacy:
                try:
                    legacy_novel = store.load_novel(legacy)
                    if normalize_format((legacy_novel.get("meta") or {}).get("format") or "") == chosen:
                        hash_nid = legacy
                except FileNotFoundError:
                    pass
        if hash_nid:
            try:
                novel = store.load_novel(hash_nid)
                proposal["novel_id"] = hash_nid
                proposal["status"] = "created"
                proposal["selected_type"] = normalize_format((novel.get("meta") or {}).get("format") or chosen)
                proposal["updated_at"] = _now()
                _save_proposal(store_root, proposal)
                index.setdefault("by_proposal", {})[proposal_id] = hash_nid
                index.setdefault("by_hash_type", {})[f"{content_hash}:{chosen}"] = hash_nid
                index.setdefault("by_hash", {})[content_hash] = hash_nid
                _save_index(store_root, index)
                _update_proposal_in_chat(store, proposal)
                return _existing_result(store, novel, proposal, chosen, idempotent=True)
            except FileNotFoundError:
                pass

        meta = copy.deepcopy(proposal.get("meta") or {})
        # 卡片创建前可编辑字段：覆盖提案元数据
        applied = {
            "episode_count": max(1, min(200, int(episode_count or meta.get("episode_count") or 4))),
            "episode_sec": max(30, min(1800, int(episode_sec or meta.get("episode_sec") or 300))),
            "aspect": str(aspect or meta.get("aspect") or "16:9"),
            "style": str(style or meta.get("style") or "live"),
            "style_label": str(meta.get("style_label") or "年代写实"),
            "age_split": str(age_split or meta.get("age_split") or "4stages"),
        }
        if applied["aspect"] not in {"16:9", "9:16", "1:1", "4:3"}:
            applied["aspect"] = "16:9"
        if applied["style"] not in _STYLE_LABELS:
            applied["style"] = "live"
        if applied["style_label"] in {"", "真人写实"} and applied["style"] != "live":
            applied["style_label"] = _STYLE_LABELS.get(applied["style"], "真人写实")
        if applied["age_split"] not in {"4stages", "3stages", "2stages", "1stage"}:
            applied["age_split"] = "4stages"
        if title and str(title).strip():
            meta["title"] = str(title).strip()
        meta.update(applied)

        chat_id = str(proposal.get("chat_id") or "")

        if chosen == FORMAT_SHORT_DRAMA:
            nid, extra = _create_short_drama(store_root, store, proposal, meta, applied)
        else:
            nid, extra = _create_desk_project(store_root, store, proposal, chosen, meta, applied)

        proposal["status"] = "created"
        proposal["selected_type"] = chosen
        proposal["novel_id"] = nid
        proposal["updated_at"] = _now()
        proposal["applied_params"] = applied
        proposal["meta"] = meta
        _save_proposal(store_root, proposal)
        index.setdefault("by_hash", {})[content_hash] = nid
        if content_hash:
            index.setdefault("by_hash_type", {})[f"{content_hash}:{chosen}"] = nid
        index.setdefault("by_proposal", {})[proposal_id] = nid
        if content_hash:
            key = f"{chat_id}:{content_hash}" if chat_id else content_hash
            index.setdefault("by_key", {})[key] = proposal_id
        _save_index(store_root, index)
        _update_proposal_in_chat(store, proposal)

        try:
            novel = store.load_novel(nid)
        except Exception:
            novel = {"id": nid, "meta": {"title": meta.get("title"), "format": chosen}}
        novel_summary = {
            "id": nid,
            "title": (novel.get("meta") or {}).get("title") or meta.get("title") or "",
            "format": normalize_format((novel.get("meta") or {}).get("format") or chosen),
            "project_type": normalize_format((novel.get("meta") or {}).get("format") or chosen),
        }
        return {
            "ok": True,
            "idempotent": False,
            "proposal_id": proposal_id,
            "proposal": public_proposal(proposal),
            "novel_id": nid,
            "novel": novel_summary,
            "format": chosen,
            "format_label": _TYPE_LABELS.get(chosen, chosen),
            "route": extra["route"],
            "applied": applied,
            "images": extra.get("images") or {},
            "auto_batch": False,
        }


def _existing_result(store, novel: dict, proposal: dict, requested: str, *, idempotent: bool) -> dict:
    nid = novel.get("id") or proposal.get("novel_id") or ""
    fmt = normalize_format((novel.get("meta") or {}).get("format") or proposal.get("selected_type") or requested)
    nmeta = novel.get("meta") or {}
    route = (
        {
            "kind": "video",
            "page": "purify",
            "hash": f"#/book/{nid}/video/purify",
            "label": "视频工作室 · 提纯 / 短剧底稿",
        }
        if fmt == FORMAT_SHORT_DRAMA
        else {
            "kind": "desk",
            "tab": "text",
            "hash": f"#/book/{nid}",
            "label": "书桌 · 短篇写作页" if fmt == FORMAT_SHORT_STORY else "书桌 · 长篇写作页",
        }
    )
    return {
        "ok": True,
        "idempotent": bool(idempotent),
        "proposal_id": proposal.get("id") or "",
        "proposal": public_proposal(proposal),
        "novel_id": nid,
        "novel": {
            "id": nid,
            "title": nmeta.get("title") or (proposal.get("meta") or {}).get("title") or "",
            "format": fmt,
            "project_type": fmt,
        },
        "format": fmt,
        "format_label": _TYPE_LABELS.get(fmt, fmt),
        "route": route,
        "applied": proposal.get("applied_params") or {},
        "images": {},
        "auto_batch": False,
    }


def append_preview_messages(store, chat: dict, proposal: dict) -> dict:
    """文件/图片上传解析后，把用户消息 + assistant 确认卡消息写入对话流。"""
    msgs = chat.setdefault("messages", [])
    meta = proposal.get("meta") or {}
    ev = proposal.get("evidence") or {}
    files = meta.get("files") or []
    images = meta.get("images") or []
    if files:
        names = "、".join(f.get("filename") or "" for f in files[:4])
        user_text = f"上传文件：{names}" + (f" 等 {len(files)} 个文件" if len(files) > 1 else "")
    elif images:
        names = "、".join(im.get("filename") or "" for im in images[:4])
        user_text = f"上传图片：{names}" + (f" 等 {len(images)} 张" if len(images) > 1 else "")
    else:
        raw_input = str(proposal.get("user_input_text") or "").strip()
        user_text = raw_input[:2000] if raw_input else "请解析这些内容并生成项目创建确认卡"
    msgs.append({"role": "user", "content": user_text})
    assistant_text = (
        f"解析完成：{proposal.get('summary') or ''}。"
        "请在下方【项目创建确认卡】确认类型与元数据，点类型按钮直接创建并跳转；创建前可先改集数、单集时长、画幅、风格与年龄段拆分。"
    )
    msg = {
        "role": "assistant",
        "content": assistant_text,
        "project_proposal": public_proposal(proposal),
    }
    msgs.append(msg)
    store.save_chat(chat)
    return chat


# ───────────────────────── 流式解析事件（SSE） ─────────────────────────


_STAGE_ORDER = (
    "read",
    "identify",
    "skill",
    "episode_parse",
    "extract_chars",
    "style",
    "recommend",
    "confirm",
)
_STAGE_LABELS = {
    "read": "读取文件/图片",
    "identify": "识别项目类型与体量",
    "skill": "调用编剧技能",
    "episode_parse": "逐集解析（分集/分场/旁白对白）",
    "extract_chars": "抽取角色阶段 / 场景 / 道具",
    "style": "生成全局导演风格卡预览",
    "recommend": "生成推荐依据",
    "confirm": "生成项目创建确认卡",
}


def _model_name(store) -> str:
    try:
        cfg = store.load_settings() or {}
        m = str(cfg.get("model") or "").strip()
        if m:
            return m
    except Exception:
        pass
    import os

    return os.environ.get("AI_VIDEO_MODEL", "Qwen3-32B-Q4_K_M")


def _chunk_text(text: str, size: int = 10) -> list[str]:
    s = str(text or "")
    if not s:
        return []
    step = max(4, int(size))
    return [s[i : i + step] for i in range(0, len(s), step)]


def _emit(events: list[dict], evt: dict) -> None:
    events.append(evt)


def _card_events_for_proposal(proposal: dict) -> list[dict]:
    """把 proposal 拆成渐进出现的结构化卡片事件（不依赖前端解析半截 JSON）。"""
    meta = proposal.get("meta") or {}
    out: list[dict] = []
    for i, ep in enumerate(meta.get("episodes_preview") or [], start=1):
        out.append(
            {
                "event": "card_new",
                "card_type": "episode_card",
                "card": {
                    "id": f"ep_{int(ep.get('index') or i)}",
                    "type": "episode_card",
                    "episode": int(ep.get("index") or i),
                    "title": ep.get("title") or f"第{i}集",
                    "emotion": ep.get("emotion") or "",
                    "hook": ep.get("hook") or "",
                    "scenes_count": int(ep.get("scenes_count") or 0),
                    "target_sec": ep.get("target_sec") or meta.get("episode_sec") or 300,
                    "summary": str(ep.get("summary") or "")[:120],
                    "source_char_count": ep.get("source_char_count") or 0,
                    "lazy_scenes": True,
                    "confirmed": False,
                },
            }
        )
    for sc in meta.get("stage_cards") or []:
        out.append(
            {
                "event": "card_new",
                "card_type": "character_stage_card",
                "card": {**sc, "type": "character_stage_card"},
            }
        )
    for i, sc in enumerate(meta.get("scenes") or [], start=1):
        out.append(
            {
                "event": "card_new",
                "card_type": "scene_card",
                "card": {
                    "id": f"scene_{i:03d}",
                    "type": "scene_card",
                    "name": sc.get("name") or "",
                    "time_of_day": sc.get("time_of_day") or "",
                    "visual": sc.get("visual") or "",
                    "lighting": sc.get("lighting") or "",
                },
            }
        )
    if meta.get("props"):
        out.append(
            {
                "event": "card_new",
                "card_type": "props_card",
                "card": {"id": "props", "type": "props_card", "props": list(meta.get("props") or [])},
            }
        )
    ds = meta.get("dialogue_summary") or {}
    out.append(
        {
            "event": "card_new",
            "card_type": "dialogue_summary_card",
            "card": {
                "id": "dialogue_summary",
                "type": "dialogue_summary_card",
                **ds,
            },
        }
    )
    out.append(
        {
            "event": "card_new",
            "card_type": "style_card",
            "card": {
                "id": "style_global_v1",
                "type": "style_card",
                "confirmed": False,
                "style_bible": meta.get("style_bible") or {},
            },
        }
    )
    return out


def stream_proposal_events(
    store_root: Path,
    store,
    *,
    chat_id: str = "",
    text: str = "",
    files: list[dict] | None = None,
    images: list[dict] | None = None,
    params: dict | None = None,
    append_messages: bool = True,
    retry_stage: str = "",
):
    """SSE 事件生成器：stage/token/progress/card/confirm/error，逐阶段回显+卡片渐进出现。

    结构化结果只通过 card_new / card_patch / confirm_card 下发；token 只放自然语言摘要，
    前端不需要解析半截 JSON。
    """
    import time as _time

    store_root = Path(store_root)
    files = list(files or [])
    images = list(images or [])
    model = _model_name(store)
    stage_idx = _STAGE_ORDER.index(retry_stage) if retry_stage in _STAGE_ORDER else 0
    current_stage = retry_stage if retry_stage in _STAGE_ORDER else "read"

    def should(stage: str) -> bool:
        return _STAGE_ORDER.index(stage) >= stage_idx

    def stage_start(stage: str, label: str = "", detail: str = "", **extra) -> dict:
        return {
            "event": "stage_start",
            "stage": stage,
            "label": label or _STAGE_LABELS.get(stage, stage),
            "detail": detail,
            "retryable": True,
            **extra,
        }

    def stage_end(stage: str, ok: bool = True, summary: str = "", **extra) -> dict:
        return {
            "event": "stage_end",
            "stage": stage,
            "label": _STAGE_LABELS.get(stage, stage),
            "ok": bool(ok),
            "summary": summary,
            **extra,
        }

    chat_obj = None
    try:
        try:
            chat_obj = store.load_chat(chat_id) if chat_id else store.get_or_create_active_chat()
        except FileNotFoundError:
            chat_obj = store.get_or_create_active_chat()
        chat_id = chat_obj.get("id") or ""

        if should("read"):
            current_stage = "read"
            yield stage_start("read", detail=f"文件 {len(files)} 个 · 图片 {len(images)} 张 · 文本 {len(str(text or ''))} 字")
            if files or images:
                names = "、".join(
                    [str(f.get("filename") or "file") for f in files[:3]]
                    + [str(i.get("filename") or "image") for i in images[:3]]
                )
                yield {
                    "event": "progress",
                    "stage": "read",
                    "current": 1,
                    "total": max(1, len(files) + len(images)),
                    "label": "读取上传内容",
                    "detail": names[:120],
                }
            yield stage_end("read", summary=f"已读取文件 {len(files)} 个 / 图片 {len(images)} 张")

        if should("identify"):
            current_stage = "identify"
            yield stage_start("identify", detail="按集/场/旁白/对白/角色阶段识别结构")
            yield stage_end("identify", summary="完成内容结构识别")

        if should("skill"):
            current_stage = "skill"
            yield stage_start("skill", detail="@短剧编剧 · short_drama_planning.md")
            yield {
                "event": "skill_used",
                "agent": "短剧编剧",
                "agent_id": "short_drama",
                "mention": "@短剧编剧",
                "skill": "short_drama_planning.md",
                "skills": [
                    "short_drama_planning.md",
                    "short_drama_character.md",
                    "short_drama_hook.md",
                ],
                "model": model,
                "stream": True,
                "detail": f"调用 @短剧编剧 skill=short_drama_planning.md model={model} (stream=true)",
            }
            yield stage_end("skill", summary=f"已调用 @短剧编剧 · {model}")

        if not (files or images or str(text or "").strip()):
            raise ValueError("没有可解析的内容：请上传文件/图片或在对话里粘贴剧本")

        proposal = build_proposal(
            store_root,
            store,
            chat_id=chat_id,
            text=text,
            files=files,
            images=images,
            params=params,
        )
        meta = proposal.get("meta") or {}
        evidence = proposal.get("evidence") or {}
        rec = proposal.get("recommended_type") or FORMAT_SHORT_STORY
        eps = meta.get("episodes_preview") or []
        ep_total = len(eps) or int(meta.get("episode_count") or 0) or 1

        # 自然语言摘要：token 流式（不塞 JSON）
        intro = f"已完成解析：{proposal.get('summary') or ''}。"
        for chunk in _chunk_text(intro, 12):
            yield {"event": "token", "text": chunk}
            _time.sleep(0.01)

        if should("episode_parse"):
            current_stage = "episode_parse"
            yield stage_start("episode_parse", detail=f"共 {ep_total} 集 · 先出分集主卡骨架（场次详情懒加载）")
            for i, ep in enumerate(eps or [], start=1):
                idx = int(ep.get("index") or i)
                yield {
                    "event": "progress",
                    "stage": "episode_parse",
                    "current": i,
                    "total": ep_total,
                    "label": f"解析第 {i}/{ep_total} 集",
                    "detail": f"{ep.get('title') or f'第{i}集'} · {len(ep.get('scenes') or []) if isinstance(ep.get('scenes'), list) else ep.get('scenes_count', 0)} 场",
                }
                # 先出分集主卡骨架（card_new），再增量补齐情绪/钩子/摘要（card_patch）
                yield {
                    "event": "card_new",
                    "card_type": "episode_card",
                    "card": {
                        "id": f"ep_{idx}",
                        "type": "episode_card",
                        "episode": idx,
                        "title": ep.get("title") or f"第{i}集",
                        "scenes_count": int(ep.get("scenes_count") or 0),
                        "target_sec": ep.get("target_sec") or meta.get("episode_sec") or 300,
                        "lazy_scenes": True,
                        "confirmed": False,
                    },
                }
                _time.sleep(0.015)
                yield {
                    "event": "card_patch",
                    "card_type": "episode_card",
                    "card_id": f"ep_{idx}",
                    "patch": {
                        "emotion": ep.get("emotion") or "",
                        "hook": ep.get("hook") or "",
                        "summary": str(ep.get("summary") or "")[:120],
                        "source_char_count": ep.get("source_char_count") or 0,
                    },
                }
                _time.sleep(0.02)
            yield stage_end("episode_parse", summary=f"已生成 {len(eps)} 张分集主卡（场次懒加载）")

        if should("extract_chars"):
            stages = meta.get("stage_cards") or []
            chars = meta.get("characters") or []
            yield stage_start("extract_chars", detail=f"角色 {len(chars)} · 阶段卡 {len(stages)} · 场景 {len(meta.get('scenes') or [])}")
            for i, sc in enumerate(stages, start=1):
                yield {
                    "event": "card_new",
                    "card_type": "character_stage_card",
                    "card": {**sc, "type": "character_stage_card"},
                }
                yield {
                    "event": "progress",
                    "stage": "extract_chars",
                    "current": i,
                    "total": max(1, len(stages)),
                    "label": "抽取角色阶段卡",
                    "detail": f"{sc.get('stage_label') or sc.get('name') or '角色'} · {sc.get('face_id') or ''}",
                }
                _time.sleep(0.015)
            for i, sc in enumerate(meta.get("scenes") or [], start=1):
                yield {
                    "event": "card_new",
                    "card_type": "scene_card",
                    "card": {
                        "id": f"scene_{i:03d}",
                        "type": "scene_card",
                        "name": sc.get("name") or "",
                        "time_of_day": sc.get("time_of_day") or "",
                        "visual": sc.get("visual") or "",
                        "lighting": sc.get("lighting") or "",
                    },
                }
            if meta.get("props"):
                yield {
                    "event": "card_new",
                    "card_type": "props_card",
                    "card": {"id": "props", "type": "props_card", "props": list(meta.get("props") or [])},
                }
            ds = meta.get("dialogue_summary") or {}
            yield {
                "event": "card_new",
                "card_type": "dialogue_summary_card",
                "card": {"id": "dialogue_summary", "type": "dialogue_summary_card", **ds},
            }
            if not stages:
                yield {"event": "warning", "stage": "extract_chars", "message": "未检测到明确的多年龄段角色，已保留角色总卡/可创建后补充。"}
            yield stage_end("extract_chars", summary=f"角色阶段卡 {len(stages)} 张 · 场景 {len(meta.get('scenes') or [])} 个")

        if should("style"):
            current_stage = "style"
            yield stage_start("style", detail="全局导演风格卡（预览，未确认冻结）")
            yield {
                "event": "card_new",
                "card_type": "style_card",
                "card": {
                    "id": "style_global_v1",
                    "type": "style_card",
                    "confirmed": False,
                    "style_bible": meta.get("style_bible") or {},
                },
            }
            yield stage_end("style", summary="已生成全局导演风格卡预览")

        if should("recommend"):
            current_stage = "recommend"
            yield stage_start("recommend", detail=f"推荐类型：{rec}")
            reasons = proposal.get("reasons") or []
            summary_txt = "；".join(
                f"{r.get('label')}：{r.get('value')}" for r in reasons if r.get("hit")
            ) or proposal.get("summary") or ""
            for chunk in _chunk_text("推荐依据：" + summary_txt + "。", 14):
                yield {"event": "token", "text": chunk}
                _time.sleep(0.01)
            yield {
                "event": "progress",
                "stage": "recommend",
                "current": 1,
                "total": 1,
                "label": "推荐类型",
                "detail": f"{rec}（{_TYPE_LABELS.get(rec, rec)}）",
            }
            yield stage_end("recommend", summary=f"推荐 {rec}（{_TYPE_LABELS.get(rec, rec)}）")

        if should("confirm"):
            current_stage = "confirm"
            yield stage_start("confirm", detail="点击卡片类型按钮才会真正创建项目并跳转")
            pub = public_proposal(proposal)
            yield {"event": "confirm_card", "proposal": pub}
            yield {"event": "stage_end", "stage": "confirm", "label": _STAGE_LABELS.get("confirm"), "ok": True, "summary": "项目创建确认卡已就绪"}

        if append_messages:
            already = any(
                (m.get("project_proposal") or {}).get("id") == proposal.get("id")
                for m in (chat_obj.get("messages") or [])
                if isinstance(m, dict)
            )
            if not already:
                chat_obj = append_preview_messages(store, chat_obj, proposal)
            else:
                # 已存在：确保最后引用是最新的 proposal 状态
                try:
                    chat_obj = store.load_chat(chat_id)
                except Exception:
                    pass
        yield {"event": "done", "chat": chat_obj, "chat_id": chat_id, "proposal": public_proposal(proposal)}
    except Exception as exc:  # noqa: BLE001
        stage = current_stage
        yield {
            "event": "error",
            "stage": stage,
            "message": str(exc)[:300],
            "retryable": True,
            "retry_stage": stage,
            "partial": True,
        }
        yield {"event": "done", "chat": chat_obj, "chat_id": chat_id, "error": True}


_DETAIL_PARSE_CACHE: dict[str, tuple[int, dict]] = {}


def _cached_parse(store_root: Path, proposal: dict, source_path: Path) -> dict:
    key = str(proposal.get("id") or "")
    mtime = 0
    try:
        mtime = int(source_path.stat().st_mtime_ns)
    except OSError:
        pass
    hit = _DETAIL_PARSE_CACHE.get(key)
    if hit and hit[0] == mtime:
        return hit[1]
    source = source_path.read_text(encoding="utf-8") if source_path.exists() else ""
    params = dict(proposal.get("params") or {})
    parsed = doc_import.parse_structure(
        source,
        filename=str((proposal.get("meta") or {}).get("title") or "x.txt"),
        params=params,
    )
    if len(_DETAIL_PARSE_CACHE) > 16:
        _DETAIL_PARSE_CACHE.clear()
    _DETAIL_PARSE_CACHE[key] = (mtime, parsed)
    return parsed


def load_proposal_episode_detail(store_root: Path, proposal_id: str, ep: int) -> dict:
    """懒加载单集场次详情：不把完整四集厚剧本塞进首屏/卡片。"""
    store_root = Path(store_root)
    proposal = load_proposal(store_root, proposal_id)
    sp = store_root / str(proposal.get("source_path") or "")
    parsed = _cached_parse(store_root, proposal, sp)
    ep_i = int(ep)
    target = next(
        (e for e in (parsed.get("episodes") or []) if int(e.get("index") or 0) == ep_i),
        None,
    )
    if not target:
        return {"ok": True, "episode": ep_i, "scenes": [], "dialogue_cards": []}
    scenes = []
    for sc in target.get("scenes") or []:
        scenes.append(
            {
                "scene_no": int(sc.get("scene_no") or 0),
                "title": sc.get("title") or "",
                "location": sc.get("location") or "",
                "time_of_day": sc.get("time_of_day") or "",
                "emotion": sc.get("emotion") or "",
                "action": list(sc.get("action") or [])[:12],
                "visual": list(sc.get("visual") or [])[:8],
                "narration": list(sc.get("narration") or [])[:12],
                "dialogues": list(sc.get("dialogues") or [])[:12],
                "props": list(sc.get("props") or [])[:12],
                "compliance": list(sc.get("compliance") or [])[:8],
                "raw_lines_count": len(sc.get("raw_lines") or []),
            }
        )
    return {
        "ok": True,
        "episode": ep_i,
        "title": target.get("title") or f"第{ep_i}集",
        "emotion": target.get("emotion") or "",
        "hook": target.get("hook") or "",
        "summary": target.get("summary") or "",
        "scenes": scenes,
        "dialogue_cards": list(target.get("dialogue_cards") or []),
    }

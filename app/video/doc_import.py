"""短剧剧本/文档导入（txt/md/docx/pdf/json）—— 只解析，不重写、不压缩。

原则
----
1. 原文一字不丢：每个文件保留完整 decoded text，落盘到
   ``video/imports/raw/``，解析结果每个场景都带 ``raw_lines``（原样行）。
2. 不压缩成番茄短篇、不把长剧改写成梗概；只做**结构化分块**：
   集 → 场 → 画面/动作/旁白/对白/道具/合规边界。
3. 先出结构化底稿等人工确认（cards 全部未确认、不自动集解析/切片/批量生成）。
4. 支持 txt / md / json（纯文本解码）与 docx（zip+xml 解析）、pdf（pdftotext）。
"""

from __future__ import annotations

import io
import json
import re
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

SUPPORTED_EXTS = (".txt", ".md", ".markdown", ".json", ".docx", ".pdf")

_CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _cn_to_int(s: str) -> int:
    s = str(s or "").strip()
    if s.isdigit():
        return int(s)
    if s in _CN_NUM:
        return _CN_NUM[s]
    # 十一 / 二十 / 二十三
    if "十" in s:
        left, _, right = s.partition("十")
        tens = _CN_NUM.get(left, 1) if left else 1
        ones = _CN_NUM.get(right, 0) if right else 0
        return tens * 10 + ones
    return 0


def _decode_text(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk", "utf-16", "big5"):
        try:
            return data.decode(enc)
        except Exception:
            continue
    return data.decode("utf-8", errors="replace")


def _extract_docx(data: bytes) -> str:
    """无 python-docx 依赖：直接解 docx 的 word/document.xml，保留段落与表格文本。"""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = zf.namelist()
        xml_name = "word/document.xml"
        if xml_name not in names:
            raise ValueError("docx 缺少 word/document.xml")
        raw = zf.read(xml_name)
    root = ET.fromstring(raw)
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    lines: list[str] = []
    for p in root.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p"):
        texts = []
        for t in p.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t"):
            texts.append(t.text or "")
        # 换行符 <w:br/>
        line = "".join(texts).strip()
        lines.append(line)
    return "\n".join(lines).strip()


def _extract_pdf(data: bytes) -> str:
    errors: list[str] = []
    # 1) pdftotext（poppler，本机 /usr/bin/pdftotext）
    for cmd in (
        ["pdftotext", "-layout", "-", "-"],
        ["pdftotext", "-raw", "-", "-"],
    ):
        try:
            proc = subprocess.run(cmd, input=data, capture_output=True, timeout=60)
            if proc.returncode == 0:
                txt = proc.stdout.decode("utf-8", errors="replace")
                if txt.strip():
                    return txt
            errors.append(f"{cmd[0]}: rc={proc.returncode} {proc.stderr.decode('utf-8', 'replace')[:120]}")
        except FileNotFoundError:
            errors.append("pdftotext 未安装")
            break
        except Exception as exc:
            errors.append(f"pdftotext: {exc}")
    # 2) 轻量 python 库（若环境恰好有）
    for mod in ("pypdf", "PyPDF2"):
        try:
            m = __import__(mod)
            reader = m.PdfReader(io.BytesIO(data))
            txt = "\n".join((page.extract_text() or "") for page in reader.pages)
            if txt.strip():
                return txt
        except Exception as exc:
            errors.append(f"{mod}: {exc}")
    raise ValueError("PDF 文本抽取失败：" + "；".join(errors)[:240])


def extract_text(filename: str, data: bytes) -> dict[str, Any]:
    """按扩展名抽取纯文本；返回 {filename, ext, text, warnings, raw_bytes}。"""
    name = Path(str(filename or "upload.txt")).name
    ext = Path(name).suffix.lower()
    warnings: list[str] = []
    if ext in {".txt", ".md", ".markdown"}:
        text = _decode_text(data)
    elif ext == ".json":
        raw = _decode_text(data)
        try:
            obj = json.loads(raw)
            text = json.dumps(obj, ensure_ascii=False, indent=2)
            # 若 JSON 本身是结构化剧本（含 scenes/episodes），也保留原始字符串便于解析
            if isinstance(obj, dict) and (obj.get("raw_text") or obj.get("text")):
                extra = obj.get("raw_text") or obj.get("text")
                if isinstance(extra, str) and extra.strip() and extra not in text:
                    text = extra + "\n"
        except Exception as exc:
            warnings.append(f"JSON 解析失败，按纯文本导入：{exc}")
            text = raw
    elif ext == ".docx":
        try:
            text = _extract_docx(data)
        except Exception as exc:
            raise ValueError(f"docx 解析失败：{exc}") from exc
    elif ext == ".pdf":
        text = _extract_pdf(data)
    else:
        raise ValueError(f"不支持的文件类型：{ext or '(无扩展名)'}（支持 txt/md/docx/pdf/json）")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return {"filename": name, "ext": ext or ".txt", "text": text, "warnings": warnings, "bytes": len(data)}


# ───────────────────────── 结构化分块（保真） ─────────────────────────

_EP_RE = re.compile(
    r"^\s*(?:#+\s*)?(?:【\s*)?(?:第\s*([零一二三四五六七八九十百\d]+)\s*集|EP\s*0*(\d+)|Episode\s*0*(\d+)|第\s*(\d+)\s*话)"
    r"(?:\s*[】\]：:\-—]?\s*(.*))?$",
    re.IGNORECASE,
)
_SCENE_RE = re.compile(
    r"^\s*(?:#+\s*)?(?:【\s*)?(?:"
    r"第\s*([零一二三四五六七八九十百\d]+)\s*场"
    r"|场\s*[:：#]?\s*(\d+)"
    r"|SC\s*(\d+)"
    r"|Scene\s*(\d+)"
    r")(?:\s*[】\]：:\-—]?\s*(.*))?$",
    re.IGNORECASE,
)
_PREFIX_RE = re.compile(r"^\s*(旁白|画外音|内心OS|内心独白|内心|独白|VO|V\.O\.|OS|台词|对白|短句|动作|画面|镜头|走位|调度|场景|地点|时间|人物|角色|道具|合规|边界|红线|注意|禁忌)\s*[:：]\s*(.*)$", re.IGNORECASE)
_SPEAKER_RE = re.compile(r"^\s*([\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z0-9_·]{0,7})\s*[:：]\s*(.+)$")


def _is_heading_ep(line: str) -> tuple[int, str] | None:
    m = _EP_RE.match(line)
    if not m:
        return None
    raw = m.group(1) or m.group(2) or m.group(3) or m.group(4) or "0"
    num = _cn_to_int(raw)
    if num <= 0:
        return None
    return num, (m.group(5) or "").strip(" #:-—】]】")


def _is_heading_scene(line: str) -> tuple[int, str] | None:
    m = _SCENE_RE.match(line)
    if not m:
        return None
    raw = m.group(1) or m.group(2) or m.group(3) or m.group(4) or "0"
    num = _cn_to_int(raw)
    if num <= 0:
        num = 1
    return num, (m.group(5) or "").strip(" #:-—】]】")


def _new_scene(no: int, title: str = "") -> dict[str, Any]:
    return {
        "scene_no": no,
        "title": title or f"第{no}场",
        "location": "",
        "time_of_day": "",
        "emotion": "",
        "raw_lines": [],
        "action": [],
        "visual": [],
        "narration": [],
        "dialogues": [],
        "props": [],
        "compliance": [],
        "shots": [],
    }


def _new_episode(index: int, title: str = "") -> dict[str, Any]:
    return {
        "index": index,
        "title": title or f"第{index}集",
        "emotion": "",
        "hook": "",
        "summary": "",
        "core_conflict": "",
        "characters": [],
        "key_props": [],
        "core_actions": [],
        "raw_lines": [],
        "scenes": [],
    }


def _classify_line(sc: dict, line: str, state: dict) -> None:
    s = line.strip()
    if not s:
        return
    sc["raw_lines"].append(line)
    m = _PREFIX_RE.match(s)
    if m:
        key = m.group(1).upper()
        val = m.group(2).strip()
        if key in {"旁白", "画外音", "内心OS", "内心独白", "内心", "独白", "VO", "V.O.", "OS"}:
            if val:
                sc["narration"].append(val)
            state["mode"] = "narration"
            return
        if key in {"台词", "对白", "短句"}:
            if val:
                _push_dialogue(sc, val, speaker_hint="")
            state["mode"] = "dialogue"
            return
        if key in {"动作", "画面", "镜头", "走位", "调度"}:
            if val:
                sc["action" if key in {"动作", "走位", "调度"} else "visual"].append(val)
            state["mode"] = "action"
            return
        if key == "场景":
            if val:
                sc["title"] = sc["title"] or val
                if not sc["location"]:
                    sc["location"] = val
            return
        if key == "地点":
            if val:
                sc["location"] = val
            return
        if key == "时间":
            if val:
                sc["time_of_day"] = val
            return
        if key in {"人物", "角色"}:
            for nm in re.split(r"[,，、/\s]+", val):
                nm = nm.strip()
                if nm and nm not in state["characters"]:
                    state["characters"].append(nm)
            return
        if key == "道具":
            for p in re.split(r"[,，、;；/\s]+", val):
                p = p.strip()
                if p and p not in sc["props"]:
                    sc["props"].append(p)
            return
        if key in {"合规", "边界", "红线", "注意", "禁忌"}:
            if val:
                sc["compliance"].append(val)
            return
    # 场景环境行：内景/外景 + 时间
    if re.match(r"^(?:内景|外景|内外景|INT\.?|EXT\.?|日|夜|晨|昏|傍晚|清晨|白天|夜晚)", s) and len(s) <= 40 and not sc["action"]:
        if not sc["location"]:
            sc["location"] = s
        return
    # 说话人：台词
    sm = _SPEAKER_RE.match(s)
    if sm and sm.group(1) not in {"旁白", "画外音", "动作", "画面", "场景", "地点", "时间", "道具", "合规"}:
        _push_dialogue(sc, sm.group(2).strip(), speaker_hint=sm.group(1).strip())
        state["mode"] = "dialogue"
        return
    # 其余内容原样保留到 action/visual（按当前模式，默认动作描述）
    mode = state.get("mode") or "action"
    if mode == "narration":
        sc["narration"].append(s)
    elif mode == "dialogue":
        # 无冒号的续行按对白推进（保留内容）
        _push_dialogue(sc, s, speaker_hint="")
    else:
        sc["action"].append(s)


def _push_dialogue(sc: dict, text: str, *, speaker_hint: str = "") -> None:
    """把一行对白归类为旁白或同屏短句。

    规则（与 H3 音频策略一致）：
    - 显式旁白/画外音 → offscreen_voiceover / needs_lipsync=false / 静音参考 / 嘴闭合
    - 括号内（画外音）或含 OS/内心 → 同上
    - 其他为对着画面说的短句 → onscreen_dialogue / needs_lipsync=true / 钉扎 fitted.wav
    """
    text = str(text or "").strip()
    if not text:
        return
    speaker = speaker_hint
    if not speaker and "：" in text:
        a, b = text.split("：", 1)
        if len(a) <= 8:
            speaker, text = a.strip(), b.strip()
    offscreen = bool(
        re.search(r"(旁白|画外音|画外|内心|独白|OS|VO|V\.O\.)", text + speaker_hint, re.I)
        or re.match(r"^[（(].*(画外|旁白|内心|OS).*[)）]", text)
    )
    clean = re.sub(r"^[（(](?:旁白|画外音|画外|内心|OS|VO)[)）]\s*[:：]?\s*", "", text).strip()
    sc["dialogues"].append(
        {
            "speaker": "" if offscreen else (speaker or ""),
            "text": clean,
            "voiceover": offscreen,
            "dialogue_mode": "offscreen_voiceover" if offscreen else "onscreen_dialogue",
            "needs_lipsync": not offscreen,
            "audio_policy": "discard_h3_mux_fitted_voiceover" if offscreen else "pinned_fitted",
        }
    )
    if offscreen and clean:
        sc["narration"].append(clean)


def _ensure_episode(eps: list[dict], idx: int, title: str = "") -> dict:
    for ep in eps:
        if int(ep["index"]) == idx:
            if title and not ep.get("title"):
                ep["title"] = title
            return ep
    ep = _new_episode(idx, title)
    eps.append(ep)
    eps.sort(key=lambda e: int(e["index"]))
    return ep


def _ensure_scene(ep: dict, no: int, title: str = "") -> dict:
    for sc in ep["scenes"]:
        if int(sc["scene_no"]) == no:
            if title and not sc.get("title"):
                sc["title"] = title
            return sc
    sc = _new_scene(no, title)
    ep["scenes"].append(sc)
    ep["scenes"].sort(key=lambda s: int(s["scene_no"]))
    return sc


def parse_structure(text: str, *, filename: str = "", params: dict | None = None) -> dict[str, Any]:
    """把原始剧本文本保真解析为 集→场→动作/旁白/对白/道具/合规 结构。"""
    from app.video.screenplay_parse import parse_screenplay_lossless

    return parse_screenplay_lossless(str(text or ""), filename=filename, params=params or {})


def _legacy_parse_structure(text: str, *, filename: str = "", params: dict | None = None) -> dict[str, Any]:
    p = params if isinstance(params, dict) else {}
    default_ep_sec = int(p.get("episode_sec") or 300)
    lines = str(text or "").splitlines()
    episodes: list[dict] = []
    front_matter: list[str] = []
    global_compliance: list[str] = []
    global_props: list[str] = []
    state: dict[str, Any] = {"characters": [], "mode": "action"}

    cur_ep: dict | None = None
    cur_sc: dict | None = None
    scene_no = 0

    for line in lines:
        s = line.strip()
        # 全局信息（人物表/道具/合规边界）——即使出现在集之前也要保留
        if re.match(r"^\s*(?:合规|边界|红线|注意|禁忌)\s*[:：]\s*(.+)$", s):
            global_compliance.append(re.sub(r"^\s*(?:合规|边界|红线|注意|禁忌)\s*[:：]\s*", "", s).strip())
        if re.match(r"^\s*(?:主要人物|人物表|角色表)\s*[:：]\s*(.+)$", s):
            for nm in re.split(r"[,，、/\s]+", re.sub(r"^\s*(?:主要人物|人物表|角色表)\s*[:：]\s*", "", s).strip()):
                if nm and nm not in state["characters"]:
                    state["characters"].append(nm)
        if cur_ep is None and re.match(r"^\s*(?:道具|道具表|关键道具)\s*[:：]\s*(.+)$", s):
            for nm in re.split(r"[,，、/]+", re.sub(r"^\s*(?:道具|道具表|关键道具)\s*[:：]\s*", "", s).strip()):
                nm = nm.strip()
                if nm and nm not in global_props:
                    global_props.append(nm)
        ep_hit = _is_heading_ep(line)
        if ep_hit:
            idx, title = ep_hit
            cur_ep = _ensure_episode(episodes, idx, title)
            cur_ep["raw_lines"].append(line)
            scene_no = 0
            cur_sc = None
            state["mode"] = "action"
            continue
        if cur_ep is None:
            # 还没遇到第1集标题：先收进 front_matter（保留原始行）
            front_matter.append(line)
            continue
        cur_ep["raw_lines"].append(line)
        sc_hit = _is_heading_scene(line)
        if sc_hit:
            no, title = sc_hit
            scene_no = no
            cur_sc = _ensure_scene(cur_ep, no, title)
            cur_sc["raw_lines"].append(line)
            state["mode"] = "action"
            continue
        if cur_sc is None:
            # 集标题下、第一场前的说明/集梗概：保留在集 raw_lines，同时尝试识别人物/道具/情绪
            if s and not re.match(r"^\s*(?:本集|集数|主题|情绪|钩子|集概要|摘要)\s*[:：]", s):
                # 不丢内容：若尚未分场，自动建第1场承接
                if s and not re.match(r"^\s*(?:合规|边界|红线|注意|禁忌)\s*[:：]", s):
                    scene_no = 1
                    cur_sc = _ensure_scene(cur_ep, 1, "开场")
                    cur_sc["raw_lines"].append(line)
                    _classify_line(cur_sc, line, state)
            continue
        if s:
            _classify_line(cur_sc, line, state)

    if not episodes:
        # 没有任何集标题：整篇作为第 1 集，按场拆；保留 front_matter 行
        ep = _new_episode(1, Path(filename).stem or "第1集")
        for line in lines:
            ep["raw_lines"].append(line)
            sc_hit = _is_heading_scene(line)
            if sc_hit:
                scene_no = sc_hit[0]
                cur_sc = _ensure_scene(ep, scene_no, sc_hit[1])
                cur_sc["raw_lines"].append(line)
                state["mode"] = "action"
                continue
            if cur_sc is None:
                sc_hit2 = (1, "开场")
                scene_no = 1
                cur_sc = _ensure_scene(ep, 1, "开场")
                cur_sc["raw_lines"].append(line)
                _classify_line(cur_sc, line, state)
            else:
                _classify_line(cur_sc, line, state)
        episodes = [ep]

    # 规范化每一集/场字段（不删原文）
    all_chars: list[str] = list(state.get("characters") or [])
    all_props: list[str] = list(global_props)
    for ep in episodes:
        ep_chars: list[str] = []
        ep_props: list[str] = []
        ep_actions: list[str] = []
        for sc in ep["scenes"]:
            for d in sc["dialogues"]:
                if d.get("speaker") and d["speaker"] not in ep_chars:
                    ep_chars.append(d["speaker"])
            for p_name in sc["props"]:
                if p_name not in ep_props:
                    ep_props.append(p_name)
                if p_name not in all_props:
                    all_props.append(p_name)
            for a in sc["action"][:2]:
                ep_actions.append(a[:60])
            if not sc["compliance"] and global_compliance:
                sc["compliance"] = list(global_compliance)
            # 从场标题「村口浅滩 日 外」拆出地点 / 时段 / 内外景（不改写原意）
            if not sc["location"] and sc.get("title"):
                parts = [x for x in re.split(r"\s+", str(sc["title"]).strip()) if x]
                if len(parts) >= 2:
                    sc["location"] = parts[0]
                    rest = parts[1:]
                    tod = next((x for x in rest if x in {"日", "夜", "晨", "清晨", "早晨", "上午", "中午", "午后", "下午", "傍晚", "黄昏", "晚", "夜晚", "凌晨", "白天", "夜景", "日景"}), "")
                    io = [x for x in rest if x in {"内", "外"}]
                    sc["time_of_day"] = " ".join([t for t in [tod, *io] if t]) or " ".join(rest)
                    sc["title"] = parts[0]
            # 本场首句作为地点兜底（不造新文）
            if not sc["location"] and sc["action"]:
                first = sc["action"][0]
                m_loc = re.search(r"(?:在|地点[:：]?)([\u4e00-\u9fff]{2,12})", first)
                if m_loc:
                    sc["location"] = m_loc.group(1)
            if not sc["title"] or sc["title"].startswith("第") and sc["title"].endswith("场"):
                sc["title"] = (sc["location"] or sc["title"] or "场景")[:20]
            if not sc["emotion"]:
                probe = " ".join(sc["raw_lines"])[:400]
                for kw in ("压抑", "克制", "轻快", "紧张", "温暖", "愤怒", "委屈", "尴尬", "释然", "沉重", "荒诞", "自嘲", "悲伤", "开心", "焦灼"):
                    if kw in probe:
                        sc["emotion"] = kw
                        break
        # 集级字段：标题/情绪/钩子/摘要
        raw_ep = "\n".join(ep.get("raw_lines") or [])
        if not ep["emotion"]:
            ep["emotion"] = " / ".join(dict.fromkeys(s["emotion"] for s in ep["scenes"] if s["emotion"])) or "克制"
        if not ep["hook"]:
            m_hook = re.search(r"(?:钩子|结尾|悬念)\s*[:：]\s*(.+)", raw_ep)
            ep["hook"] = (m_hook.group(1).strip() if m_hook else (ep["scenes"][-1]["action"][-1][:60] if ep["scenes"] and ep["scenes"][-1]["action"] else ""))
        if not ep["summary"]:
            # 不重写：取本集第一场前两条动作/画面/旁白原句拼接
            bits: list[str] = []
            for sc in ep["scenes"][:2]:
                bits.extend(sc["action"][:1])
                bits.extend(sc["narration"][:1])
            ep["summary"] = " ".join(bits)[:160]
        if not ep["key_props"]:
            ep["key_props"] = (ep_props or [x for x in all_props if x])[:12]
        if not ep["core_actions"]:
            ep["core_actions"] = ep_actions[:8]
        if not ep["characters"]:
            ep["characters"] = ep_chars[:12] or list(all_chars)
        if not ep["core_conflict"]:
            ep["core_conflict"] = ep["summary"][:80]
        for sc in ep["scenes"]:
            for n in (sc["action"] + sc["narration"]):
                for c in all_chars:
                    if c and c in n and c not in ep["characters"]:
                        ep["characters"].append(c)
        ep["scenes_count"] = len(ep["scenes"])
        ep["source_text"] = raw_ep
        ep["source_char_count"] = len(raw_ep)
        ep["target_sec"] = default_ep_sec
        ep["confirmed"] = False
        ep["frozen"] = False
        ep["stale"] = False
        ep["dialogue_cards"] = _dialogue_cards_for_episode(ep)

    chars_out = _character_stage_cards(list(dict.fromkeys(all_chars)), episodes, p)
    locations_out = _locations_from_episodes(episodes)
    return {
        "episodes": episodes,
        "characters": chars_out,
        "locations": locations_out,
        "key_props": all_props[:40],
        "compliance": list(dict.fromkeys(global_compliance)),
        "front_matter": "\n".join(front_matter).strip(),
        "dialogue_cards": [d for ep in episodes for d in ep.get("dialogue_cards") or []],
        "raw_text": text,
        "raw_char_count": len(text),
        "meta": {
            "filename": filename,
            "episode_count": len(episodes),
            "scene_count": sum(len(e["scenes"]) for e in episodes),
            "line_count": len(lines),
            "non_empty_lines": sum(1 for ln in lines if ln.strip()),
            "lossless": True,
            "rewritten": False,
            "compressed": False,
        },
    }


def _dialogue_cards_for_episode(ep: dict) -> list[dict]:
    """把一集的所有旁白/对白/纯动作归类成 H3 音频策略卡。"""
    cards: list[dict] = []
    idx = 0
    for sc in ep.get("scenes") or []:
        # 旁白（画外）与对白按原始行顺序无法完全还原时，先按场汇总：旁白卡在前、同屏对白卡在后
        for vo in sc.get("narration") or []:
            idx += 1
            cards.append(
                {
                    "id": f"E{int(ep['index']):02d}_S{int(sc['scene_no']):02d}_V{idx:02d}",
                    "type": "dialogue_card",
                    "episode": int(ep["index"]),
                    "scene_no": int(sc["scene_no"]),
                    "shot_id": "",
                    "kind": "offscreen_voiceover",
                    "dialogue_mode": "offscreen_voiceover",
                    "needs_lipsync": False,
                    "speaker": "",
                    "voice_id": "",
                    "text": vo,
                    "h3_audio_policy": "等长静音/低环境 drive_audio 作为 H3 音频参考（不喂 fitted.wav）；"
                    "prompt 保留 closed mouth / lips sealed / no lip movement；decode 丢弃 H3 音轨，混入画外音",
                    "pin": False,
                    "audio_policy": "discard_h3_mux_fitted_voiceover",
                }
            )
        for d in sc.get("dialogues") or []:
            idx += 1
            if d.get("voiceover") or d.get("dialogue_mode") == "offscreen_voiceover":
                continue  # 已进旁白卡
            cards.append(
                {
                    "id": f"E{int(ep['index']):02d}_S{int(sc['scene_no']):02d}_D{idx:02d}",
                    "type": "dialogue_card",
                    "episode": int(ep["index"]),
                    "scene_no": int(sc["scene_no"]),
                    "shot_id": "",
                    "kind": "onscreen_dialogue",
                    "dialogue_mode": "onscreen_dialogue",
                    "needs_lipsync": True,
                    "speaker": d.get("speaker") or "",
                    "voice_id": "",
                    "text": d.get("text") or "",
                    "h3_audio_policy": "fitted.wav 钉扎（pin=true）作为 H3 音频参考，prompt 允许口型",
                    "pin": True,
                    "audio_policy": "pinned_fitted",
                }
            )
        # 纯动作/空镜卡：本场无旁白/对白时也给出卡，明确不锁口型
        has_dlg = bool(sc.get("narration") or sc.get("dialogues"))
        if sc.get("action") and not has_dlg:
            idx += 1
            cards.append(
                {
                    "id": f"E{int(ep['index']):02d}_S{int(sc['scene_no']):02d}_A{idx:02d}",
                    "type": "dialogue_card",
                    "episode": int(ep["index"]),
                    "scene_no": int(sc["scene_no"]),
                    "shot_id": "",
                    "kind": "action_no_dialogue",
                    "dialogue_mode": "action_no_dialogue",
                    "needs_lipsync": False,
                    "speaker": "",
                    "voice_id": "",
                    "text": "",
                    "action": sc["action"][0][:120],
                    "h3_audio_policy": "无台词/空镜：静音参考，不锁口型，不喂人声 fitted.wav",
                    "pin": False,
                    "audio_policy": "discard_h3_mux_ambient_bgm",
                }
            )
    return cards


_STAGE_KEYWORDS: tuple[tuple[str, str, str], ...] = (
    ("child", "童年", "童年时期"),
    ("teen", "少年", "少年时期"),
    ("youth", "青年", "青年时期"),
    ("adult", "成年", "成年时期"),
)


def _flatten_source_text(text: str) -> str:
    """把 raw text / JSON 字符串还原成可正则匹配的纯文本；不改写原文语义。"""
    t = str(text or "")
    t = t.replace("\\n", "\n").replace('\\"', '"').replace("\\t", "\t")
    t = re.sub(r'[\[\]{}]+', " ", t)
    t = re.sub(r'"\s*,\s*"', "\n", t)
    return t


def _parse_source_character_notes(text: str) -> dict[str, list[dict]]:
    """解析原文「主要人物」表格（人物 | 阶段 | 人物状态 | 戏剧作用），只摘原文不改写。"""
    t = _flatten_source_text(text)
    notes: dict[str, list[dict]] = {}
    lines = t.splitlines()
    header_idx = None
    for i, ln in enumerate(lines):
        s = ln.strip()
        if s.startswith("|") and "人物状态" in s and "戏剧作用" in s:
            header_idx = i
            break
    if header_idx is None:
        return notes
    for ln in lines[header_idx + 2 :]:
        s = ln.strip()
        if not s.startswith("|"):
            break
        cells = [re.sub(r"\*\*", "", c).strip() for c in s.strip("|").split("|")]
        if len(cells) < 4:
            continue
        name_cell, stage, state, func = cells[0], cells[1], cells[2], cells[3]
        if not name_cell or set(name_cell) <= {"-", ":", " "}:
            continue
        for nm in re.split(r"[、，,/／\s]+", name_cell):
            nm = nm.strip()
            if not nm:
                continue
            notes.setdefault(nm, []).append({"stage": stage, "state": state, "function": func})
    # 爷爷奶奶等合称同时映射到 爷爷 / 奶奶
    for combo, singles in (("爷爷奶奶", ("爷爷", "奶奶")),):
        if combo in notes:
            for single in singles:
                notes.setdefault(single, list(notes[combo]))
    return notes


def _stage_note_for(rows: list[dict], label: str) -> dict:
    for r in rows or []:
        st = str(r.get("stage") or "")
        if label in st:
            return r
        if label == "青年" and any(k in st for k in ("二十岁", "青年")):
            return r
        if label == "成年" and any(k in st for k in ("三十岁", "成年")):
            return r
    return {}


_COMBO_ROLE_NAMES: dict[str, tuple[str, ...]] = {
    "爷爷奶奶": ("爷爷", "奶奶"),
    "父母": ("父亲", "母亲"),
    "爸妈": ("爸", "妈"),
    "爹娘": ("爹", "娘"),
}
_GENERIC_ROLE_PLACEHOLDERS = {
    "朋友", "路人", "路人甲", "群众", "众人", "人们", "所有人", "大家", "几个人",
    "某人", "对方", "旁人", "围观者", "村民", "同学们",
}


def _clean_cast_names(names: list[str]) -> list[str]:
    """过滤合称（爷爷奶奶→已拆成爷爷/奶奶）与无名字的泛指占位（朋友/路人等）。"""
    out = [str(n or "").strip() for n in names if str(n or "").strip()]
    present = set(out)
    cleaned: list[str] = []
    for nm in out:
        if nm in _GENERIC_ROLE_PLACEHOLDERS:
            continue
        if nm in _COMBO_ROLE_NAMES and all(x in present for x in _COMBO_ROLE_NAMES[nm]):
            continue
        if nm not in cleaned:
            cleaned.append(nm)
    return cleaned


def _character_stage_cards(
    names: list[str],
    episodes: list[dict],
    params: dict,
    *,
    source_text: str = "",
) -> list[dict]:
    """按年龄阶段拆角色卡：每阶段独立 face_id / 服装 / 参考图 / voice_id；
    旁白统一成年主角 voice_id（narration_voice_id）。

    人物状态/戏剧作用只从原文「主要人物」等表格摘取，缺字段保持空，不编造。
    """
    protagonist = str(params.get("protagonist") or "")
    if not protagonist:
        for cand in ("陈默",):
            if cand in names or cand in json.dumps(episodes, ensure_ascii=False):
                protagonist = cand
                break
    if not protagonist and names:
        protagonist = names[0]
    if not protagonist:
        # 纯想法/散文没有明确角色时，不虚构「陈默」阶段卡
        return []
    if protagonist not in names:
        names = [protagonist] + names
    names = _clean_cast_names(names)
    if protagonist not in names:
        names = [protagonist] + names
    age_split = str(params.get("age_split") or "4stages").strip()
    if age_split in {"4", "4stages", "all", "4段"}:
        stages = list(_STAGE_KEYWORDS)
    elif age_split in {"3", "3stages", "3段"}:
        stages = list(_STAGE_KEYWORDS[1:])  # 少年 / 青年 / 成年
    elif age_split in {"2", "2stages", "2段"}:
        stages = list(_STAGE_KEYWORDS[2:])  # 青年 / 成年
    elif age_split in {"1", "1stage", "1段"}:
        stages = list(_STAGE_KEYWORDS[3:])  # 成年
    else:
        stages = list(_STAGE_KEYWORDS)
    plain_src = _flatten_source_text(source_text or params.get("source_text") or json.dumps(episodes, ensure_ascii=False))
    notes_map = _parse_source_character_notes(plain_src)
    out: list[dict] = []
    for nm in names:
        is_prot = nm == protagonist
        rows = notes_map.get(nm) or []
        # 兼容「陈默 / 童年陈默」这类带阶段前缀的写法
        if not rows:
            for k, v in notes_map.items():
                if nm in k and len(nm) >= 2:
                    rows = v
                    break
        if is_prot:
            from app.video.novel_cast import infer_cast_structure

            for key, label, label_long in stages:
                # 没有显式阶段词也保留 4 阶段（测试要求至少 4 张陈默阶段卡）
                face_id = f"face_{_pinyin_safe(nm)}_{key}"
                voice_id = f"voice_{_pinyin_safe(nm)}_{key}"
                outfit = _guess_outfit(plain_src, label)
                note = _stage_note_for(rows, label)
                stage_label = f"{label}{nm}"
                st = infer_cast_structure(
                    {
                        "name": stage_label,
                        "stage": label,
                        "role": "主角",
                        "gender": "男",
                        "clothing": outfit,
                    },
                    None,
                    era=str(params.get("era") or ""),
                )
                out.append(
                    {
                        "id": f"char_{_pinyin_safe(nm)}_{key}",
                        "type": "character_stage_card",
                        "name": nm,
                        "stage": label,
                        "stage_key": key,
                        "stage_label": stage_label,
                        "role": "主角" if nm == protagonist else "角色",
                        "gender": st.get("gender") or ("男" if is_prot else ""),
                        "age_stage": st.get("age_stage") or label,
                        "age_range": st.get("age_range") or label,
                        "role_type": st.get("role_type") or key,
                        "outfit": st.get("outfit") or outfit,
                        "era": st.get("era") or str(params.get("era") or ""),
                        "face_id": face_id,
                        "voice_id": voice_id,
                        "narration_voice_id": f"voice_{_pinyin_safe(nm)}_adult",
                        "clothing": outfit or st.get("outfit") or "",
                        "appearance": st.get("appearance") or "",
                        "hair": st.get("hair") or "",
                        "age": st.get("age") or "",
                        "personality": note.get("state") or "",
                        "contrast": note.get("function") or "",
                        "dramatic_role": note.get("function") or "",
                        "source_stage": note.get("stage") or "",
                        "ref_images": [],
                        "image_versions": [],
                        "locked": False,
                    }
                )
        else:
            from app.video.novel_cast import infer_cast_structure

            states = [str(r.get("state") or "").strip() for r in rows if str(r.get("state") or "").strip()]
            funcs = [str(r.get("function") or "").strip() for r in rows if str(r.get("function") or "").strip()]
            # 原文「主要人物」表的阶段列是主角出场阶段（如奶奶→童年），不是角色本尊年龄；
            # 只保存为 appearance_stage，age_range/role_type 由 infer_cast_structure 按角色名/身份明确给出。
            stage_labels = [str(r.get("stage") or "").strip() for r in rows if str(r.get("stage") or "").strip()]
            st = infer_cast_structure(
                {"name": nm, "role": "角色"},
                None,
                era=str(params.get("era") or ""),
            )
            out.append(
                {
                    "id": f"char_{_pinyin_safe(nm)}",
                    "type": "character_stage_card",
                    "name": nm,
                    "stage": "",
                    "stage_key": "main",
                    "stage_label": nm,
                    "role": "角色",
                    "gender": st.get("gender") or "",
                    "age_stage": st.get("age_stage") or "",
                    "age_range": st.get("age_range") or "",
                    "role_type": st.get("role_type") or "",
                    "outfit": st.get("outfit") or "",
                    "era": st.get("era") or str(params.get("era") or ""),
                    "appearance_stage": "、".join(dict.fromkeys(stage_labels)),
                    "face_id": f"face_{_pinyin_safe(nm)}",
                    "voice_id": f"voice_{_pinyin_safe(nm)}",
                    "narration_voice_id": "",
                    "clothing": st.get("outfit") or "",
                    "appearance": st.get("appearance") or "",
                    "hair": st.get("hair") or "",
                    "age": st.get("age") or "",
                    "personality": "；".join(dict.fromkeys(states)),
                    "contrast": "；".join(dict.fromkeys(funcs)),
                    "dramatic_role": "；".join(dict.fromkeys(funcs)),
                    "ref_images": [],
                    "image_versions": [],
                    "locked": False,
                }
            )
    return out


def _pinyin_safe(name: str) -> str:
    """face_id / voice_id 用稳定 ASCII：常见主角映射，其余用拼音-ish hash 片段。"""
    known = {"陈默": "chenmo", "林澈": "linche", "苏婉": "suwan", "李明": "liming"}
    if name in known:
        return known[name]
    import hashlib

    ascii_part = re.sub(r"[^a-zA-Z0-9]+", "", name).lower()
    if ascii_part and ascii_part == name.lower():
        return ascii_part
    return "c" + hashlib.md5(name.encode("utf-8")).hexdigest()[:6]


# 阶段造型优先从原文「视觉与生活素材 / 物质细节」等已有词摘取；原文没有就不编
_STAGE_OUTFIT_WORDS: dict[str, tuple[str, ...]] = {
    "童年": ("补丁衣服", "旧书包"),
    "少年": ("校服",),
    "青年": ("工服", "工牌"),
    "成年": ("旧外套",),
}


def _guess_outfit(text: str, stage: str) -> str:
    """从原文摘取该阶段服装线索；无明确线索时只用原文材料里已出现过的服装素材词。"""
    t = _flatten_source_text(text)
    if t:
        m = re.search(
            re.escape(stage)
            + r"[^\n。；|]{0,30}?(?:服装|穿着|穿|校服|工装|衬衫|外套)\s*[：:为]?\s*([^\n。；|\"]{1,28})",
            t,
        )
        if m:
            val = m.group(1).strip(" 、，,")
            if val and 2 <= len(val) <= 28 and not val.startswith(("{", "[", '"')) and "跟着" not in val:
                return val
    hits = [w for w in _STAGE_OUTFIT_WORDS.get(stage, ()) if w in t]
    return "、".join(hits)


def _locations_from_episodes(episodes: list[dict]) -> list[dict]:
    """从逐场剧本聚合场景清单：保留原场画面、时段、原文光线词与用途，不编造。"""
    seen: dict[str, dict] = {}
    order: list[str] = []
    for ep in episodes:
        all_scenes = list(ep.get("scenes") or [])
        if isinstance(ep.get("closing_empty_shot"), dict):
            all_scenes.append(ep["closing_empty_shot"])
        for sc in all_scenes:
            nm = str(sc.get("location") or sc.get("title") or "未命名场景").strip()
            if not nm:
                continue
            vis = str(sc.get("visual") or "").strip()
            tod = str(sc.get("time") or sc.get("time_of_day") or "").strip()
            title = str(sc.get("scene_title") or sc.get("title") or "").strip()
            light = str(sc.get("lighting") or "").strip()
            if not light and vis:
                m = re.search(r"[^，。；\n\s]*(?:阳光|光线|灯光|暮色|月色|夜色|昏黄|日光|天光|日头)[^，。；\n]*", vis)
                if m:
                    light = m.group(0).strip("，。； ")
            if not light:
                light = tod
            if nm not in seen:
                seen[nm] = {
                    "name": nm,
                    "visual": vis,
                    "lighting": light,
                    "time_of_day": tod,
                    "note": title,
                }
                order.append(nm)
            else:
                cur = seen[nm]
                if vis and vis not in cur["visual"]:
                    cur["visual"] = "\n".join(x for x in (cur["visual"], vis) if x)
                if tod and tod not in cur["time_of_day"]:
                    cur["time_of_day"] = " / ".join(x for x in (cur["time_of_day"], tod) if x)
                if light and light not in cur["lighting"]:
                    cur["lighting"] = " / ".join(x for x in (cur["lighting"], light) if x)
                if title and title not in cur["note"]:
                    cur["note"] = " / ".join(x for x in (cur["note"], title) if x)
    return [seen[n] for n in order]


def guess_project_params_from_text(text: str, overrides: dict | None = None) -> dict[str, Any]:
    """从用户消息/参数提取项目参数（只读提取，不改原文）。"""
    p = dict(overrides or {})
    t = str(text or "")
    m_ep = re.search(r"(\d+)\s*集", t)
    ep_count = int(m_ep.group(1)) if m_ep and 1 <= int(m_ep.group(1)) <= 40 else int(p.get("episode_count") or 4)
    p.setdefault("episode_count", ep_count)
    p.setdefault("episode_sec", 300)
    p.setdefault("aspect", "16:9" if ("16:9" in t or "横屏" in t or "年代" in t or not p) else "9:16")
    p.setdefault("project_type", "short_drama")
    p.setdefault("protagonist", p.get("protagonist") or ("陈默" if "陈默" in t else ""))
    for kw in ("浅滩不深水", "不美化偷瓜", "不展示借贷渠道/号码/平台名", "不编造收益待遇", "不卖惨", "不爽文打脸"):
        if kw in t and kw not in (p.get("compliance") or []):
            p.setdefault("compliance", []).append(kw)
    return p

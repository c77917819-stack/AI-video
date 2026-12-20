"""短剧剧本保真解析器（markdown / 纯文本通用）。

目标：把原始剧本**逐场保真**解析为：

    episodes[]:
      episode_id / title / duration / core / characters / hook / scenes[]
      closing_empty_shot（第四集收尾空镜） / hook_detail / motifs / compliance_notes / raw_lines
    scenes[]:
      scene_id / scene_title / time / location / visual / actions[] /
      dialogue[] / voiceover[] / props[] / continuity / compliance_notes

规则：
- 原文行一律进 raw_lines；不跑 LLM、不压缩、不摘要改写。
- 旁白 = offscreen_voiceover / needs_lipsync=false，保留原句，统一成年主角 voice_id。
- 同屏短句 = onscreen_dialogue / needs_lipsync=true，保留说话人与台词。
- 兼容旧字段名（index/scene_no/title/time_of_day/action/narration/dialogues/compliance）
  供既有卡片/切片代码读取。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

_CN_NUM = {"零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _cn_to_int(s: str) -> int:
    s = str(s or "").strip()
    if s.isdigit():
        return int(s)
    if s in _CN_NUM:
        return _CN_NUM[s]
    if "十" in s:
        left, _, right = s.partition("十")
        tens = _CN_NUM.get(left, 1) if left else 1
        ones = _CN_NUM.get(right, 0) if right else 0
        return tens * 10 + ones
    return 0


def _strip_bullet(s: str) -> str:
    t = str(s or "").strip()
    t = re.sub(r"^(?:[-*•·]\s+|\d+\s*[.、)）]\s*)", "", t).strip()
    return t


def _content(s: str) -> str:
    """去掉 markdown 修饰，仅用于匹配字段/标题；raw_lines 仍保留原始行。"""
    t = str(s or "").strip()
    if not t or t in {"---", "***", "___"}:
        return ""
    t = re.sub(r"^#{1,6}\s*", "", t).strip()
    t = re.sub(r"^>\s*", "", t).strip()
    t = _strip_bullet(t)
    # **时间**：早晨。 / **画面**：...
    m = re.match(r"^\*\*([^*]{1,20})\*\*\s*[:：]?\s*(.*)$", t)
    if m:
        label, val = m.group(1).strip(), m.group(2).strip()
        return f"{label}：{val}" if val else f"{label}："
    t = t.replace("**", "")
    return t.strip()


_EP_RE = re.compile(
    r"^(?:【\s*)?(?:第\s*([零一二三四五六七八九十百\d]+)\s*集|EP\s*0*(\d+)|Episode\s*0*(\d+)|第\s*(\d+)\s*话)"
    r"(?:\s*[】\]：:\-—]?\s*(.*))?$",
    re.IGNORECASE,
)
_SCENE_RE = re.compile(
    r"^(?:【\s*)?(?:"
    r"第\s*([零一二三四五六七八九十百\d]+)\s*场"
    r"|场\s*([零一二三四五六七八九十百\d]+)"
    r"|SC\s*(\d+)"
    r"|Scene\s*(\d+)"
    r")(?:\s*[】\]：:\-—]?\s*(.*))?$",
    re.IGNORECASE,
)
_FIELD_RE = re.compile(r"^([\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z0-9_/· ]{0,14})\s*[:：]\s*(.*)$")
_QUOTE_RE = re.compile(r"^[“\"「『']+(.*?)[”\"」』']*$", re.S)


_FIELD_ALIASES = {
    "时间": "time",
    "画面": "visual",
    "画面/动作": "visual",
    "动作": "action",
    "角色短句": "dialogue",
    "短句": "dialogue",
    "台词": "dialogue",
    "对白": "dialogue",
    "旁白": "narration",
    "画外音": "narration",
    "内心os": "narration",
    "内心独白": "narration",
    "独白": "narration",
    "vo": "narration",
    "v.o.": "narration",
    "os": "narration",
    "场景": "scene",
    "地点": "location",
    "道具": "props",
    "人物": "characters",
    "角色": "characters",
    "合规": "compliance",
    "合规边界": "compliance",
    "边界": "compliance",
    "红线": "compliance",
    "注意": "compliance",
    "禁忌": "compliance",
    "喜剧处理": "compliance",
    "喜剧与安全处理": "compliance",
    "安全处理": "compliance",
    "环境责任": "compliance",
    "现实细节": "compliance",
    "结尾分寸": "compliance",
    "时代细节": "continuity",
    "动作模板": "continuity",
    "连续性": "continuity",
    "转场": "continuity",
    "备注": "notes",
    "旁白结束": "notes",
}

_TIME_WORDS = (
    "清晨",
    "早晨",
    "早上",
    "上午",
    "中午",
    "午后",
    "下午",
    "傍晚",
    "黄昏",
    "夜里",
    "夜晚",
    "深夜",
    "凌晨",
    "白天",
    "日",
    "夜",
    "晨",
)

# 全篇通用道具候选（用于场景回收，避免漏掉未显式标注【道具】行的原文道具）
_CANONICAL_PROPS = [
    "旧书包",
    "书包",
    "补丁衣服",
    "旧衣服",
    "衣裳",
    "湿衣裳",
    "手写作业",
    "作业本",
    "作业",
    "旧书包",
    "老式灯泡",
    "灯泡",
    "铁门环",
    "搪瓷碗",
    "碗",
    "赶集零食",
    "零食",
    "自制木棍",
    "木棍",
    "弹弓",
    "旧自行车",
    "自行车",
    "电话",
    "手机",
    "包裹",
    "西瓜",
    "瓜",
    "甘蔗",
    "鞋子",
    "鞋",
    "弹珠",
    "卡片",
    "草垛",
    "树叶",
    "野果",
    "画笔",
    "校服",
    "试卷",
    "练习册",
    "练习本",
    "纸飞机",
    "书包带",
    "行李袋",
    "行李",
    "工服",
    "工牌",
    "胸牌",
    "换衣柜",
    "工位",
    "电脑",
    "流水线",
    "零件",
    "饭盒",
    "计划本",
    "本子",
    "笔",
    "枕头",
    "账本",
    "账单",
    "还款记录",
    "泡面",
    "摊位布",
    "货品",
    "包装袋",
    "旧外套",
    "外套",
    "闹钟",
    "招工信息",
    "兼职信息",
]

_SPEAKER_STRIP = re.compile(
    r"(小声|大声|低声|轻声|笑着|对着电话|打电话|在电话里|发消息|说道|说|道|喊|问|答|念|嘀咕|自言自语)$"
)

_PROTAGONIST_DEFAULT = "陈默"


def _norm_label(label: str) -> str:
    lab = re.sub(r"\s+", "", str(label or "")).strip()
    return lab.lower()


def _clean_value(v: str) -> str:
    return str(v or "").strip()


def _strip_quotes(text: str) -> str:
    t = str(text or "").strip()
    t = re.sub(r"^[“\"「『]+", "", t)
    t = re.sub(r"[”\"」』]+$", "", t)
    return t.strip()


def _is_episode_heading(raw: str) -> tuple[int, str] | None:
    s = str(raw or "").strip()
    if not s or s.startswith("|"):
        return None
    is_md = s.startswith("#")
    c = _content(s)
    if not c:
        return None
    # 非 markdown 标题：避免把「- 第一集结尾：...」误当集标题
    if not is_md and ("：" in c or ":" in c or len(c) > 46 or re.search(r"(结尾|钩子|开头|剧情|概要|总结)", c)):
        return None
    m = _EP_RE.match(c)
    if not m:
        return None
    num_raw = m.group(1) or m.group(2) or m.group(3) or m.group(4) or "0"
    num = _cn_to_int(num_raw)
    if num <= 0:
        return None
    title = (m.group(5) or "").strip(" #:-—】]")
    return num, title


def _is_scene_heading(raw: str) -> tuple[int, str] | None:
    s = str(raw or "").strip()
    if not s or s.startswith("|"):
        return None
    is_md = s.startswith("#")
    c = _content(s)
    if not c:
        return None
    if not is_md and len(c) > 44:
        return None
    m = _SCENE_RE.match(c)
    if not m:
        return None
    num_raw = m.group(1) or m.group(2) or m.group(3) or m.group(4) or "0"
    num = _cn_to_int(num_raw)
    if num <= 0:
        num = 1
    title = (m.group(5) or "").strip(" #:-—】]")
    return num, title


def _section_of(raw: str) -> tuple[str, int] | None:
    """识别集内/全局 section 标题（返回 (kind, heading_level)）。"""
    s = str(raw or "").strip()
    if not s:
        return None
    lvl = 0
    m_h = re.match(r"^(#{1,6})\s*(.+)$", s)
    if m_h:
        lvl = len(m_h.group(1))
        c = m_h.group(2).strip()
    else:
        c = _strip_bullet(s)
        # 常见的无 markdown 标题行
        if len(c) > 24 or re.search(r"[。！？!?]", c):
            return None
    c_clean = re.sub(r"^[一二三四五六七八九十\d]+\s*[、.．]\s*", "", c).strip()
    c_clean = c_clean.strip("*：: ")
    if not c_clean:
        return None
    if re.search(r"(分集衔接|拍摄表|角色与道具连续性|后续可扩展方向|集间钩子|每集情绪重点)", c_clean):
        return "appendix", lvl or 2
    if re.search(r"(合规与拍摄边界|合规边界|拍摄边界|合规与红线|红线与边界)", c_clean):
        return "front_compliance", lvl or 2
    if re.search(r"(项目资料总览|总体设定|全剧故事线|分集剧本|项目定位|时代与成长环境|主要人物|视觉与生活素材|叙事与节奏)", c_clean):
        return "front_meta", lvl or 2
    if re.match(r"^(本集)?(核心|核心冲突|本集概要|概要)$", c_clean):
        return "core", lvl
    if re.match(r"^(本集)?(人物|人物表|主要人物|角色|角色表)$", c_clean):
        return "ep_characters", lvl
    if re.match(r"^(场景剧本|分场脚本|分场|剧本分场|正文|场次)$", c_clean):
        return "scenes", lvl
    if re.match(r"^(集尾钩子|结尾钩子|本集钩子|钩子)$", c_clean):
        return "hook", lvl
    if re.match(r"^(收尾空镜|结尾空镜|空镜收尾|结尾空镜头)$", c_clean):
        return "closing", lvl
    if re.match(r"^(本集回收母题|回收母题|母题|本集母题)$", c_clean):
        return "motifs", lvl
    return None


def _blank_scene(no: int, title: str = "") -> dict[str, Any]:
    return {
        "scene_no": no,
        "scene_id": "",
        "title": title or f"第{no}场",
        "scene_title": title or f"第{no}场",
        "location": "",
        "time_of_day": "",
        "time": "",
        "emotion": "",
        "visual_lines": [],
        "visual": "",
        "action": [],
        "actions": [],
        "narration": [],
        "voiceover": [],
        "dialogues": [],
        "dialogue": [],
        "props": [],
        "compliance": [],
        "compliance_notes": [],
        "continuity": [],
        "notes": [],
        "characters": [],
        "raw_lines": [],
        "shots": [],
        "kind": "scene",
    }


def _blank_episode(index: int, title: str = "") -> dict[str, Any]:
    return {
        "index": index,
        "episode_id": "",
        "title": title or f"第{index}集",
        "emotion": "",
        "hook": "",
        "hook_detail": {},
        "summary": "",
        "core": "",
        "core_conflict": "",
        "core_lines": [],
        "characters": [],
        "key_props": [],
        "core_actions": [],
        "motifs": [],
        "compliance_notes": [],
        "raw_lines": [],
        "scenes": [],
        "closing_empty_shot": None,
        "duration": 300,
        "duration_sec": 300,
        "target_sec": 300,
    }


class _Parser:
    def __init__(self, text: str, filename: str, params: dict[str, Any]):
        self.text = str(text or "")
        self.params = dict(params or {})
        self.filename = filename
        self.lines = self.text.splitlines()
        self.episodes: list[dict[str, Any]] = []
        self.front_lines: list[str] = []
        self.appendix_lines: list[str] = []
        self.global_compliance: list[str] = []
        self.global_props: list[str] = []
        self.known_names: list[str] = []
        self.compliance_tags: list[str] = []
        self.global_section = "front_meta"
        self.ep: dict[str, Any] | None = None
        self.sc: dict[str, Any] | None = None
        self.target: dict[str, Any] | None = None
        self.section = "front_meta"
        self.mode = "none"
        self.pending_pre_scene: list[str] = []
        self.last_voiceover: dict[str, Any] | None = None
        self.protagonist = str(self.params.get("protagonist") or "")
        self.narration_voice_id = str(
            self.params.get("narration_voice") or self.params.get("narration_voice_id") or ""
        )

    # ── 台词/旁白 ──
    def _speaker_from_prefix(self, prefix: str) -> tuple[str, str]:
        p = str(prefix or "").strip()
        # 已知角色名最长前缀匹配
        for nm in sorted(self.known_names, key=len, reverse=True):
            if nm and p.startswith(nm):
                return nm, p[len(nm) :].strip()
        m = re.match(r"^([\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z0-9_·]{0,7}?)(?:" + _SPEAKER_STRIP.pattern + r")$", p)
        if m:
            return m.group(1), m.group(2)
        # 最多取前 6 个汉字作为说话人，去掉动作后缀
        delivery = ""
        core = p
        while True:
            m2 = _SPEAKER_STRIP.search(core)
            if not m2 or len(core) <= 1:
                break
            delivery = m2.group(0) + delivery
            core = core[: m2.start()].strip()
        if 1 <= len(core) <= 8:
            return core, delivery
        return p[:8], delivery

    def _add_voiceover(self, text: str) -> None:
        t = _strip_quotes(text)
        if not t:
            return
        if self.target is None:
            return
        idx = len(self.target["voiceover"]) + 1
        sc_id = self._scene_id_prefix()
        vo = {
            "id": f"{sc_id}_V{idx:02d}",
            "speaker": "",
            "text": t,
            "voiceover": True,
            "dialogue_mode": "offscreen_voiceover",
            "needs_lipsync": False,
            "pin": False,
            "voice_id": self.narration_voice_id,
            "audio_policy": "discard_h3_mux_fitted_voiceover",
        }
        self.target["voiceover"].append(vo)
        if t not in self.target["narration"]:
            self.target["narration"].append(t)
        self.last_voiceover = vo

    def _add_dialogue(self, speaker: str, text: str, delivery: str = "") -> None:
        t = _strip_quotes(text)
        if not t:
            return
        if self.target is None:
            return
        spk = str(speaker or "").strip()
        if spk in {"旁白", "画外音", "内心OS", "内心独白", "独白", "VO", "V.O.", "OS"}:
            self._add_voiceover(t)
            return
        idx = len(self.target["dialogues"]) + 1
        sc_id = self._scene_id_prefix()
        item = {
            "id": f"{sc_id}_D{idx:02d}",
            "speaker": spk,
            "text": t,
            "voiceover": False,
            "dialogue_mode": "onscreen_dialogue",
            "needs_lipsync": True,
            "pin": True,
            "voice_id": f"voice_{spk}" if spk else "",
            "audio_policy": "pinned_fitted",
        }
        if delivery:
            item["delivery"] = delivery
        self.target["dialogues"].append(item)
        if spk and spk not in self.target["characters"]:
            self.target["characters"].append(spk)
        if spk and spk not in self.known_names:
            self.known_names.append(spk)

    def _scene_id_prefix(self) -> str:
        ep_i = int(self.ep.get("index") or 0) if self.ep else 0
        if self.target is None:
            return f"E{ep_i:02d}_S00"
        no = int(self.target.get("scene_no") or 0)
        kind = self.target.get("kind") or "scene"
        if kind == "closing_empty_shot":
            return f"E{ep_i:02d}_CLOSE"
        if kind == "hook":
            return f"E{ep_i:02d}_HOOK"
        return f"E{ep_i:02d}_S{no:02d}"

    def _parse_dialogue_line(self, line: str, *, default_narration: bool = False) -> bool:
        s = _strip_bullet(str(line or "").strip())
        if not s:
            return False
        # 去掉 markdown 粗体/引号外壳
        s_clean = s.replace("**", "").strip()
        # 旁白/画外音 无冒号也支持：旁白 “...” / 旁白：“...”
        m_narr = re.match(r"^(旁白|画外音|内心OS|内心独白|内心|独白|VO|V\.O\.|OS)\s*[:：]?\s*(.+)$", s_clean, re.I)
        if m_narr:
            self._add_voiceover(m_narr.group(2))
            return True
        if default_narration:
            self._add_voiceover(s_clean)
            return True
        # 角色：台词 / 角色小声：“台词”
        m = re.match(r"^([^：:“”\"「」]{1,14}?)\s*[：:]\s*(.+)$", s_clean)
        if m:
            left, right = m.group(1).strip(), m.group(2).strip()
            if left in {"画面", "动作", "时间", "地点", "场景", "人物", "角色", "道具", "合规", "合规边界"}:
                return False
            speaker, delivery = self._speaker_from_prefix(left)
            self._add_dialogue(speaker, right, delivery)
            return True
        # 无冒号但含引号的台词：角色 “...” 或 “...”
        m2 = re.match(r"^([\u4e00-\u9fffA-Za-z0-9_·]{1,10})\s*[（(]?([^）)]*)[）)]?\s*[“\"「](.+)[”\"」]$", s_clean)
        if m2:
            speaker, delivery = self._speaker_from_prefix(m2.group(1))
            self._add_dialogue(speaker, m2.group(3), delivery)
            return True
        m3 = re.match(r"^[“\"「](.+)[”\"」]$", s_clean)
        if m3:
            self._add_dialogue("", m3.group(1))
            return True
        return False

    def _apply_field(self, label: str, value: str, raw: str) -> bool:
        key = _norm_label(label)
        kind = _FIELD_ALIASES.get(key)
        if not kind:
            return False
        self.mode = "none"
        v = _clean_value(value)
        if kind == "time":
            if self.target is not None and v:
                vv = v.rstrip("。. ")
                self.target["time_of_day"] = vv
                self.target["time"] = vv
            return True
        if kind == "location":
            if self.target is not None and v:
                self.target["location"] = v
            return True
        if kind == "scene":
            if self.target is not None and v:
                if not self.target.get("location"):
                    self.target["location"] = v
                if not self.target.get("title") or str(self.target.get("title")).startswith("第"):
                    self.target["title"] = v
            return True
        if kind == "visual":
            if self.target is not None and v:
                self.target["visual_lines"].append(v)
            self.mode = "visual"
            return True
        if kind == "action":
            if self.target is not None and v:
                self.target["action"].append(v)
            self.mode = "action"
            return True
        if kind == "dialogue":
            if v:
                self._parse_dialogue_line(v)
            self.mode = "dialogue"
            return True
        if kind == "narration":
            if v:
                self._add_voiceover(v)
            # 旁白续行
            self.mode = "narration"
            return True
        if kind == "props":
            if self.target is not None and v:
                for p in re.split(r"[,，、;；/\s]+", v):
                    p = p.strip()
                    if p and p not in self.target["props"]:
                        self.target["props"].append(p)
            self.mode = "props"
            return True
        if kind == "characters":
            if self.ep is not None and v:
                for nm in re.split(r"[,，、/；;\s]+", v):
                    nm = nm.strip()
                    if not nm:
                        continue
                    if nm not in self.ep["characters"]:
                        self.ep["characters"].append(nm)
                    if nm not in self.known_names:
                        self.known_names.append(nm)
            if self.target is not None and v and self.target.get("kind") not in {"hook", "closing_empty_shot"}:
                for nm in re.split(r"[,，、/；;]+", v):
                    nm = nm.strip()
                    if nm and nm not in self.target.setdefault("characters", []):
                        self.target["characters"].append(nm)
            return True
        if kind == "compliance":
            if v and self.target is not None:
                note = f"{label}：{v}" if label not in {"合规", "合规边界", "边界", "红线", "注意", "禁忌"} else v
                if note not in self.target["compliance"]:
                    self.target["compliance"].append(note)
            self.mode = "compliance"
            return True
        if kind == "continuity":
            if v and self.target is not None:
                note = f"{label}：{v}"
                if note not in self.target["continuity"]:
                    self.target["continuity"].append(note)
            self.mode = "continuity"
            return True
        if kind == "notes":
            if v and self.target is not None:
                note = f"{label}：{v}"
                if note not in self.target["notes"]:
                    self.target["notes"].append(note)
            self.mode = "notes"
            return True
        return False

    def _classify(self, raw: str) -> None:
        if self.target is None:
            return
        c = _content(raw)
        if not c:
            return
        # 字段行
        fm = _FIELD_RE.match(c)
        if fm:
            label = fm.group(1).strip()
            if _norm_label(label) in _FIELD_ALIASES:
                self._apply_field(label, fm.group(2), raw)
                return
        # 续行：按当前模式
        # 同一场里切换回「角色：台词」而未再写字段标签（旧纯文本剧本常见）
        if self.mode in {"action", "narration", "visual", "none"}:
            m_sp = re.match(r"^([^：:]{1,14})[：:]\s*(.+)$", c)
            if m_sp:
                left = m_sp.group(1).strip()
                if left not in {"时间", "地点", "场景", "画面", "动作", "人物", "角色", "道具", "合规", "合规边界"} and (
                    left in self.known_names
                    or any(left.startswith(nm) for nm in self.known_names)
                    or re.match(r"^[\u4e00-\u9fff]{1,4}$", left)
                ):
                    if self._parse_dialogue_line(c):
                        self.mode = "dialogue"
                        return
        if self.mode == "visual":
            if self.target.get("visual_lines") is not None:
                self.target["visual_lines"].append(c)
            return
        if self.mode == "action":
            self.target["action"].append(c)
            return
        if self.mode == "dialogue":
            if not self._parse_dialogue_line(c):
                # 不应丢内容：无说话人的短句也保留
                if c and not re.match(r"^[-=]{2,}$", c):
                    self.target["notes"].append(c)
            return
        if self.mode == "narration":
            if c and not c.startswith("#"):
                # 可能是段落下一条旁白：按新旁白原句保留
                self._add_voiceover(c)
            return
        if self.mode == "compliance":
            self.target["compliance"].append(c)
            return
        if self.mode == "continuity":
            self.target["continuity"].append(c)
            return
        if self.mode == "notes":
            self.target["notes"].append(c)
            return
        if self.mode == "props":
            for p in re.split(r"[,，、;；/\s]+", c):
                p = p.strip()
                if p and p not in self.target["props"]:
                    self.target["props"].append(p)
            return
        # 默认：说话人：台词 / 旁白 或动作描述
        if self._parse_dialogue_line(c):
            return
        self.target["action"].append(c)

    def _start_episode(self, idx: int, title: str, raw: str) -> None:
        ep = next((e for e in self.episodes if int(e["index"]) == int(idx)), None)
        if ep is None:
            ep = _blank_episode(idx, title)
            self.episodes.append(ep)
            self.episodes.sort(key=lambda e: int(e["index"]))
        elif title and not ep.get("title"):
            ep["title"] = title
        ep["raw_lines"].append(raw)
        self.ep = ep
        self.sc = None
        self.target = None
        self.section = "scenes"
        self.mode = "none"
        self.pending_pre_scene = []

    def _start_scene(self, no: int, title: str, raw: str) -> None:
        if self.ep is None:
            return
        ep = self.ep
        # 若前面在 section 中尚未建场，容忍非连续场号；按出现顺序保留原始场号
        existing = next((s for s in ep["scenes"] if int(s.get("scene_no") or 0) == int(no)), None)
        if existing is not None:
            sc = existing
        else:
            sc = _blank_scene(no, title or f"第{no}场")
            # 场标题「村口浅滩 日 外」拆地点/时段（不改写原意）
            tt = (title or "").strip()
            if tt:
                parts = [x for x in re.split(r"\s+", tt) if x]
                if len(parts) >= 2 and (parts[0] not in _TIME_WORDS):
                    sc["title"] = parts[0]
                    sc["location"] = parts[0]
                    sc["time_of_day"] = " ".join(parts[1:])
                    sc["time"] = sc["time_of_day"]
                else:
                    sc["title"] = tt
                    for tw in _TIME_WORDS:
                        if tt.startswith(tw) and len(tt) > len(tw):
                            sc["location"] = tt[len(tw) :].strip() or tt
                            sc["time_of_day"] = tw
                            sc["time"] = tw
                            break
            sc["scene_title"] = sc["title"]
            ep["scenes"].append(sc)
            ep["scenes"].sort(key=lambda s: int(s.get("scene_no") or 0))
        sc["raw_lines"].append(raw)
        self.sc = sc
        self.target = sc
        self.section = "scenes"
        self.mode = "none"

    def _ensure_special(self, kind: str) -> dict[str, Any]:
        assert self.ep is not None
        if kind == "hook":
            if not isinstance(self.ep.get("hook_detail"), dict) or not self.ep["hook_detail"]:
                self.ep["hook_detail"] = _blank_scene(0, "集尾钩子")
            self.ep["hook_detail"]["kind"] = "hook"
            self.target = self.ep["hook_detail"]
        else:
            if not isinstance(self.ep.get("closing_empty_shot"), dict):
                self.ep["closing_empty_shot"] = _blank_scene(0, "收尾空镜")
            self.ep["closing_empty_shot"]["kind"] = "closing_empty_shot"
            self.target = self.ep["closing_empty_shot"]
        return self.target

    def parse(self) -> None:
        # 先预扫描已知角色名，帮助台词说话人切分
        self._scan_names()
        if not self.narration_voice_id:
            self.narration_voice_id = "voice_chenmo_adult"

        cur_ep: dict[str, Any] | None = None
        for raw in self.lines:
            s = raw.strip()
            if not s or s in {"---", "***", "___"}:
                if self.ep is not None and self.section == "appendix":
                    self.appendix_lines.append(raw)
                elif self.ep is not None:
                    self.ep["raw_lines"].append(raw)
                continue

            # 全局 appendix（第四集之后）
            if re.match(r"^#{1,2}\s*", s):
                sec = _section_of(raw)
                if sec and sec[0] == "appendix":
                    self.section = "appendix"
                    self.global_section = "appendix"
                    self.sc = None
                    self.target = None
                    self.mode = "none"
                    if self.ep is not None:
                        self.ep["raw_lines"].append(raw)
                    continue

            # 集标题
            ep_hit = _is_episode_heading(raw)
            if ep_hit:
                idx, title = ep_hit
                self._start_episode(idx, title, raw)
                cur_ep = self.ep
                continue

            # 仍在 front matter
            if cur_ep is None:
                # 全局合规/人物/道具提取（按 section）
                sec = _section_of(raw)
                if sec:
                    self.global_section = sec[0]
                    self.front_lines.append(raw)
                    continue
                c = _content(raw)
                # 全局标注行
                m_comp = re.match(r"^(合规边界|合规|边界|红线)\s*[:：]\s*(.+)$", c)
                if m_comp:
                    for item in re.split(r"[；;]+", m_comp.group(2)):
                        item = item.strip()
                        if item and item not in self.global_compliance:
                            self.global_compliance.append(item)
                    self.front_lines.append(raw)
                    continue
                m_chars = re.match(r"^(?:主要人物|人物表|角色表|主要角色阶段)\s*[:：]\s*(.+)$", c)
                if m_chars:
                    for nm in re.split(r"[,，、/；;\s]+", m_chars.group(1)):
                        nm = re.sub(r"[（(].*?[）)]", "", nm).strip()
                        if nm and nm not in self.known_names and len(nm) <= 8:
                            self.known_names.append(nm)
                    self.front_lines.append(raw)
                    continue
                m_props = re.match(r"^(?:道具|道具表|关键道具)\s*[:：]\s*(.+)$", c)
                if m_props:
                    for p in re.split(r"[,，、;；/\s]+", m_props.group(1)):
                        p = p.strip()
                        if p and p not in self.global_props:
                            self.global_props.append(p)
                    self.front_lines.append(raw)
                    continue
                if self.global_section == "front_compliance":
                    cc = _strip_bullet(s).strip("* ")
                    if cc and not cc.startswith("#"):
                        if cc not in self.global_compliance:
                            self.global_compliance.append(cc)
                self.front_lines.append(raw)
                continue

            # 当前在 appendix
            if self.section == "appendix":
                self.appendix_lines.append(raw)
                if cur_ep is not None:
                    cur_ep["raw_lines"].append(raw)
                continue

            # 集内 raw_lines 记录
            cur_ep["raw_lines"].append(raw)

            # 集内 section 标题
            sec = _section_of(raw)
            if sec:
                kind, lvl = sec
                if kind in {"core", "ep_characters", "scenes", "hook", "closing", "motifs"}:
                    self.section = kind
                    self.mode = "none"
                    self.sc = None
                    if kind == "hook":
                        self._ensure_special("hook")
                    elif kind == "closing":
                        self._ensure_special("closing")
                    elif kind == "scenes":
                        self.target = None
                    else:
                        self.target = None
                    continue
                if kind == "appendix":
                    self.section = "appendix"
                    self.sc = None
                    self.target = None
                    continue
                # 其它标题：归入当前 section 的注释，不新建场
                continue

            # 场标题
            sc_hit = _is_scene_heading(raw)
            if sc_hit:
                no, title = sc_hit
                self._start_scene(no, title, raw)
                continue

            c = _content(raw)
            if not c:
                continue

            if self.section == "core":
                cur_ep["core_lines"].append(c)
                continue
            if self.section == "ep_characters":
                for nm in re.split(r"[,，、：:/\s]+", _strip_bullet(c)):
                    nm = nm.strip()
                    if not nm:
                        continue
                    if nm not in cur_ep["characters"]:
                        cur_ep["characters"].append(nm)
                    if len(nm) <= 8 and nm not in self.known_names:
                        self.known_names.append(nm)
                continue
            if self.section == "motifs":
                mb = _strip_bullet(c).strip("* ")
                if mb and not mb.startswith("#"):
                    if mb not in cur_ep["motifs"]:
                        cur_ep["motifs"].append(mb)
                continue
            if self.section in {"hook", "closing"}:
                if self.target is None:
                    self._ensure_special(self.section)
                # 去掉 ** 后的字段行
                fm = _FIELD_RE.match(c)
                if fm and _norm_label(fm.group(1)) in _FIELD_ALIASES:
                    self._apply_field(fm.group(1), fm.group(2), raw)
                else:
                    self._classify(raw)
                continue

            # section == scenes（或默认）
            if self.target is None:
                # 场前一行的说明文字：先暂存；若之后没有场标题则作为隐式第1场
                self.pending_pre_scene.append(raw)
                continue
            self._classify(raw)

        if not self.episodes:
            # 没有任何集标题：整篇按第 1 集，按场拆
            ep = _blank_episode(1, Path(self.filename).stem or "第1集")
            self.ep = ep
            self.episodes = [ep]
            cur_sc = None
            ep["raw_lines"] = list(self.lines)
            for raw in self.lines:
                s = raw.strip()
                if not s:
                    continue
                sc_hit = _is_scene_heading(raw)
                if sc_hit:
                    self._start_scene(sc_hit[0], sc_hit[1], raw)
                    cur_sc = self.sc
                    continue
                if cur_sc is None:
                    # 非场标题行：在首个场前，自动开隐式场
                    self._start_scene(1, "开场", raw)
                    cur_sc = self.sc
                    self.target = cur_sc
                    self._classify(raw)
                else:
                    self.target = cur_sc
                    self._classify(raw)

        # 处理集内「场前说明」：如果一集完全没有场标题，用这些行建隐式场
        for ep in self.episodes:
            if not ep["scenes"] and ep.get("raw_lines"):
                # 收集所有未归属到 core/motifs 的内容行
                self.ep = ep
                self.target = None
                # 重新用 pending 行? 简化：只对无场次旧格式，把 core/其它后剩余行建场
                implicit = _blank_scene(1, "开场")
                implicit["raw_lines"] = [ln for ln in ep["raw_lines"] if ln.strip()]
                ep["scenes"].append(implicit)

    def _scan_names(self) -> None:
        names: list[str] = []
        # markdown 人物表：仅当表头含 人物/角色/姓名/名字 时，把首列当角色名；
        # 避免把「阶段/集数/道具」等普通表格首列误识别成角色。
        in_char_table = False
        for raw in self.lines:
            s = raw.strip()
            if not s.startswith("|"):
                in_char_table = False
                continue
            if s.count("|") < 3:
                continue
            cells = [c.strip() for c in s.strip("|").split("|")]
            if not cells:
                continue
            if cells[0] in {"人物", "角色", "姓名", "名字", "角色名"} or (
                len(cells) >= 2 and cells[1] in {"阶段", "年龄", "年龄阶段", "角色", "定位"}
            ):
                in_char_table = True
                continue
            if in_char_table:
                nm_cell = cells[0]
                if nm_cell in {"人物", "角色", "姓名", "名字", "---"} or "---" in nm_cell:
                    continue
                if len(nm_cell) <= 16 and not re.search(r"\d{4}", nm_cell):
                    for nm in re.split(r"[、,，/；;\s]+", nm_cell):
                        nm = re.sub(r"[（(].*?[）)]", "", nm).strip()
                        if nm and re.match(r"^[\u4e00-\u9fffA-Za-z·]{1,6}$", nm) and nm not in names:
                            names.append(nm)
            m = re.match(r"^(?:主要人物|人物表|角色表|主要角色阶段)\s*[:：]\s*(.+)$", _content(raw))
            if m:
                for nm in re.split(r"[,，、/；;\s]+", m.group(1)):
                    nm = re.sub(r"[（(].*?[）)]", "", nm).strip()
                    if nm and nm not in names and len(nm) <= 8:
                        names.append(nm)
        # 额外常见角色名（避免直接台词前缀被截成「陈默小声」）
        for cand in ("陈默", "爷爷", "奶奶", "二胖", "小磊", "工友", "朋友", "同事", "摊主", "旧友", "老师", "看地人", "组长", "老板"):
            if cand in self.text and cand not in names:
                names.append(cand)
        # 长名优先；去掉被更长名包含的短名（保留 陈默）
        names = sorted(set(names), key=len, reverse=True)
        self.known_names = names
        if not self.protagonist:
            self.protagonist = _PROTAGONIST_DEFAULT

    # ── 后处理 ──
    def finalize(self) -> dict[str, Any]:
        ep_sec = int(self.params.get("episode_sec") or 300)
        full_text = self.text
        # 全局合规标签（语义归一，仍保留原文合规行）
        boundary_tags = _extract_boundary_tags(full_text)
        self.compliance_tags = boundary_tags
        # 全局道具词表
        gprops = list(self.global_props)
        for p in _extract_global_props(self.lines, self.front_lines):
            if p and p not in gprops:
                gprops.append(p)
        for p in _CANONICAL_PROPS:
            if p in full_text and p not in gprops:
                gprops.append(p)
        # 规范化每集
        for ep in self.episodes:
            epi = int(ep.get("index") or 0)
            ep["index"] = epi
            ep["episode_id"] = f"EP{epi:02d}"
            ep["duration"] = ep_sec
            ep["duration_sec"] = ep_sec
            ep["target_sec"] = ep_sec
            core_text = "\n".join(x for x in ep.get("core_lines") or [] if x).strip()
            ep["core"] = core_text
            if not ep.get("summary"):
                first = next((x for x in ep.get("core_lines") or [] if x), "")
                ep["summary"] = (first or "")[:240]
            if not ep.get("core_conflict"):
                ep["core_conflict"] = core_text or ep.get("summary") or ""
            # 场规范化
            for sc in ep.get("scenes") or []:
                self._finalize_scene(sc, epi, ep)
            # 收尾空镜 / 集尾钩子规范化
            if ep.get("hook_detail"):
                hd = ep["hook_detail"]
                hd["scene_id"] = f"EP{epi:02d}_HOOK"
                self._finalize_text_fields(hd)
                hd_vo = hd.get("narration") or []
                hd_act = hd.get("action") or []
                hd_vis = hd.get("visual") or ""
                hook_text = " ".join(hd_vo) if hd_vo else (" ".join(hd_act) if hd_act else hd_vis)
                if hook_text:
                    ep["hook"] = hook_text.strip()
            if ep.get("closing_empty_shot"):
                ce = ep["closing_empty_shot"]
                ce["scene_id"] = f"EP{epi:02d}_CLOSE"
                ce["scene_no"] = len(ep.get("scenes") or []) + 1
                self._finalize_scene(ce, epi, ep, is_closing=True)
            if not ep.get("hook"):
                # 第四集等无单独钩子：取本集最后一条旁白或最后动作，保留原文
                last_vo = ""
                for sc in ep.get("scenes") or []:
                    if sc.get("narration"):
                        last_vo = sc["narration"][-1]
                ep["hook"] = last_vo or (ep.get("core") or "")[:160]
            # 集级角色/道具/动作/合规
            ep_chars: list[str] = list(ep.get("characters") or [])
            ep_props: list[str] = []
            ep_actions: list[str] = []
            for sc in ep.get("scenes") or []:
                for d in sc.get("dialogues") or []:
                    spk = d.get("speaker") or ""
                    if spk and spk not in ep_chars:
                        ep_chars.append(spk)
                for p in sc.get("props") or []:
                    if p not in ep_props:
                        ep_props.append(p)
                for a in (sc.get("action") or [])[:2]:
                    ep_actions.append(str(a)[:80])
            # 主角默认入角色清单（原文明示）
            if self.protagonist and self.protagonist in full_text and self.protagonist not in ep_chars:
                ep_chars.insert(0, self.protagonist)
            ep["characters"] = ep_chars[:24]
            ep["key_props"] = list(dict.fromkeys((gprops or []) + ep_props))[:40]
            ep["core_actions"] = ep_actions[:12]
            ep["compliance_notes"] = list(dict.fromkeys(self.global_compliance + self.compliance_tags))
            ep["scenes_count"] = len(ep.get("scenes") or [])
            ep["source_text"] = "\n".join(ep.get("raw_lines") or [])
            ep["source_char_count"] = len(ep["source_text"])
            emo_kw = next(
                (
                    kw
                    for kw in ("轻快", "克制", "压抑", "紧张", "温暖", "愤怒", "委屈", "尴尬", "释然", "沉重", "荒诞", "自嘲", "悲伤", "慌张")
                    if kw in (" ".join(ep.get("core_lines") or []) + " ".join(ep.get("motifs") or []))
                ),
                "",
            )
            ep["emotion"] = emo_kw or "克制"
            ep["confirmed"] = False
            ep["frozen"] = False
            ep["stale"] = False
        # 角色阶段卡 / 场景清单 / 对白卡（复用 doc_import 既有逻辑，保证同一套字段）
        from app.video import doc_import as _di

        all_chars: list[str] = []
        for ep in self.episodes:
            for c in ep.get("characters") or []:
                if c and c not in all_chars:
                    all_chars.append(c)
        for nm in self.known_names:
            if nm and nm not in all_chars:
                all_chars.append(nm)
        # 过滤非人名/误入的词
        _not_names = {
            "旁白",
            "画外音",
            "内心OS",
            "内心独白",
            "独白",
            "主要人物",
            "主要角色阶段",
            "人物表",
            "角色表",
            "角色",
            "人物",
        }
        all_chars = [
            c
            for c in all_chars
            if re.match(r"^[\u4e00-\u9fffA-Za-z·]{1,8}$", c)
            and c not in _not_names
            and "（" not in c
            and "(" not in c
        ]
        for ep in self.episodes:
            ep["dialogue_cards"] = _di._dialogue_cards_for_episode(ep)
        chars_out = _di._character_stage_cards(all_chars, self.episodes, self.params, source_text=self.text)
        # 统一旁白 voice_id = 成年主角 voice_id
        adult_narration = f"voice_{_di._pinyin_safe(self.protagonist)}_adult" if self.protagonist else self.narration_voice_id
        for c in chars_out:
            if c.get("stage_key") == "adult":
                adult_narration = c.get("narration_voice_id") or adult_narration
        for ep in self.episodes:
            for sc in ep.get("scenes") or []:
                for vo in sc.get("voiceover") or []:
                    vo["voice_id"] = adult_narration
                for vo in (ep.get("hook_detail") or {}).get("voiceover") or []:
                    vo["voice_id"] = adult_narration
                for vo in (ep.get("closing_empty_shot") or {}).get("voiceover") or []:
                    vo["voice_id"] = adult_narration
        locations_out = _di._locations_from_episodes(self.episodes)
        parsed: dict[str, Any] = {
            "episodes": self.episodes,
            "characters": chars_out,
            "locations": locations_out,
            "key_props": gprops[:80],
            "compliance": list(dict.fromkeys(self.global_compliance + self.compliance_tags)),
            "compliance_tags": self.compliance_tags,
            "compliance_raw": list(dict.fromkeys(self.global_compliance)),
            "front_matter": "\n".join(self.front_lines).strip(),
            "appendix": "\n".join(self.appendix_lines).strip(),
            "dialogue_cards": [d for ep in self.episodes for d in ep.get("dialogue_cards") or []],
            "raw_text": self.text,
            "raw_char_count": len(self.text),
            "narration_voice_id": adult_narration,
            "title": _extract_title(self.text, self.filename),
            "logline": _extract_logline(self.text),
            "synopsis": _extract_synopsis(self.text),
        }
        validation = validate_screenplay(parsed, text=self.text, params=self.params)
        parsed["validation"] = validation
        parsed["meta"] = {
            "filename": self.filename,
            "episode_count": len(self.episodes),
            "scene_count": sum(len(e.get("scenes") or []) for e in self.episodes),
            "line_count": len(self.lines),
            "non_empty_lines": sum(1 for ln in self.lines if ln.strip()),
            "lossless": True,
            "rewritten": False,
            "compressed": False,
            "parse_complete": bool(validation.get("ok")),
            "validation_ok": bool(validation.get("ok")),
            "validation_errors": len(validation.get("errors") or []),
            "strict_scene_quotas": bool(validation.get("strict")),
            "narration_voice_id": adult_narration,
        }
        return parsed

    def _finalize_text_fields(self, sc: dict[str, Any]) -> None:
        sc["actions"] = sc["action"]
        sc["dialogue"] = sc["dialogues"]
        sc["visual"] = "\n".join(sc.get("visual_lines") or []).strip()
        sc["time"] = sc.get("time_of_day") or sc.get("time") or ""
        if not sc.get("scene_title"):
            sc["scene_title"] = sc.get("title") or ""

    def _finalize_scene(
        self,
        sc: dict[str, Any],
        epi: int,
        ep: dict[str, Any],
        *,
        is_closing: bool = False,
    ) -> None:
        sc_no = int(sc.get("scene_no") or 0)
        if not sc.get("scene_id"):
            sc["scene_id"] = f"EP{epi:02d}_S{sc_no:02d}"
        if not sc.get("title") or re.match(r"^第\d+场$", str(sc.get("title"))):
            sc["title"] = sc.get("title") or f"第{sc_no}场"
        sc["scene_title"] = sc.get("title") or sc.get("scene_title") or f"第{sc_no}场"
        # 地点/时段兜底（不改写原文：来自标题或画面）
        if not sc.get("location"):
            tt = str(sc.get("title") or "")
            loc = tt
            for tw in _TIME_WORDS:
                if loc.startswith(tw) and len(loc) > len(tw):
                    loc = loc[len(tw) :].strip()
                    if not sc.get("time_of_day"):
                        sc["time_of_day"] = tw
                    break
            sc["location"] = loc or tt or "未定地点"
        if not sc.get("time_of_day"):
            # 尝试从画面/动作里提取时段词（不造新文，只摘取原文已出现的词）
            probe = " ".join([str(sc.get("visual") or ""), " ".join(sc.get("action") or [])])
            for tw in _TIME_WORDS:
                if tw in probe:
                    sc["time_of_day"] = tw
                    break
        self._finalize_text_fields(sc)
        # 场景道具：显式道具 + 原文命中道具词表
        scene_text = "\n".join(
            [
                str(sc.get("title") or ""),
                str(sc.get("visual") or ""),
                "\n".join(sc.get("action") or []),
                "\n".join(sc.get("narration") or []),
                "\n".join(f"{d.get('speaker','')}{d.get('text','')}" for d in sc.get("dialogues") or []),
                "\n".join(sc.get("continuity") or []),
                "\n".join(sc.get("compliance") or []),
            ]
        )
        props = list(sc.get("props") or [])
        for p in _CANONICAL_PROPS:
            if p in scene_text and p not in props:
                props.append(p)
        sc["props"] = props
        # 合规：场景专属 + 全局边界（保留原文；去重）
        scene_comp = list(sc.get("compliance") or [])
        merged_comp = list(dict.fromkeys(scene_comp + self.global_compliance + self.compliance_tags))
        sc["compliance_notes"] = merged_comp
        sc["compliance"] = scene_comp
        # 旁白/对白 canonical alias
        sc["dialogue"] = sc["dialogues"]
        sc["voiceover"] = sc.get("voiceover") or [
            {
                "id": f"{sc['scene_id']}_V{i:02d}",
                "speaker": "",
                "text": t,
                "voiceover": True,
                "dialogue_mode": "offscreen_voiceover",
                "needs_lipsync": False,
                "pin": False,
                "voice_id": self.narration_voice_id,
                "audio_policy": "discard_h3_mux_fitted_voiceover",
            }
            for i, t in enumerate(sc.get("narration") or [], start=1)
        ]
        if is_closing:
            sc["kind"] = "closing_empty_shot"


def _extract_title(text: str, filename: str) -> str:
    m = re.search(r"《([^》]{1,40})》", str(text or ""))
    if m:
        return m.group(1).strip()
    stem = Path(str(filename or "")).stem
    return re.sub(r"\.(txt|md|markdown|docx|pdf|json)$", "", stem, flags=re.I) or "未命名短剧"


def _extract_logline(text: str) -> str:
    """从原文摘取一句话梗概（优先「核心主题」行，其次「一句话梗概/Logline」）；只摘原文不改写。"""
    t = str(text or "")
    for pat in (
        r"^\s*[-*]?\s*\*\*核心主题\*\*\s*[:：]\s*([^\n]+)",
        r"^\s*[-*]?\s*\*\*一句话(?:梗概|简介|概括)\*\*\s*[:：]\s*([^\n]+)",
        r"^\s*[-*]?\s*(?:Logline|logline|故事梗概)\s*[:：]\s*([^\n]+)",
    ):
        m = re.search(pat, t, re.M)
        if m:
            val = re.sub(r"\*\*", "", m.group(1)).strip().strip("。")
            if val:
                return val[:200]
    return ""


def _extract_synopsis(text: str) -> str:
    """从原文「全剧故事线」小节原样摘录第一段，不压缩、不改写。"""
    t = str(text or "")
    m = re.search(r"^#{1,6}\s*[^\n]*(?:全剧故事线|故事大纲|剧情梗概)[^\n]*\n+(.*?)(?=\n#{1,6}\s|\n---|\n\*\*\*|\Z)", t, re.M | re.S)
    if not m:
        return ""
    for para in re.split(r"\n\s*\n", m.group(1).strip()):
        p = para.strip()
        if p and not p.startswith("|") and not p.startswith("#"):
            return p
    return m.group(1).strip()[:1200]


def _extract_boundary_tags(text: str) -> list[str]:
    t = str(text or "")
    tags: list[str] = []
    if "浅滩" in t and ("深水" in t or "不表现深水" in t):
        tags.append("浅滩不深水")
    if re.search(r"(摸瓜|偷瓜|摘西瓜|摘甘蔗|瓜田)", t) and re.search(r"(不美化|避免美化|顽童|长辈教育)", t):
        tags.append("不美化偷瓜")
    if re.search(r"(借贷|高息|信用卡|贷款)", t) and re.search(r"(不展示|不出现|不推荐|渠道|号码|平台名|产品名称)", t):
        tags.append("不展示借贷渠道/号码/平台名")
    if re.search(r"(不编造|不虚构)", t) and re.search(r"(待遇|收益|工资|收入)", t):
        tags.append("不编造收益待遇")
    return tags


def _extract_global_props(lines: list[str], front_lines: list[str]) -> list[str]:
    props: list[str] = []
    in_visual = False
    for raw in list(front_lines) + [ln for ln in lines]:
        s = raw.strip()
        c = _content(raw)
        if not c:
            continue
        if re.match(r"^(视觉与生活素材|物质细节|道具|道具表|关键道具|成年场景|童年游戏与日常|家庭照看|村庄样貌)$", re.sub(r"^[一二三四五六七八九十\d]+\s*[、.．]\s*", "", c)):
            in_visual = True
            continue
        if s.startswith("##"):
            in_visual = False
        # 关键道具表格列
        if s.startswith("|") and s.count("|") >= 3:
            cells = [x.strip() for x in s.strip("|").split("|")]
            if len(cells) >= 2 and "道具" in cells[1]:
                for p in re.split(r"[、/，,；;]+", cells[2] if len(cells) > 2 else ""):
                    p = p.strip()
                    if 2 <= len(p) <= 12 and p not in props:
                        props.append(p)
        # 明确标注行
        for m in re.finditer(r"(?:物质细节|成年场景|童年游戏与日常|道具|关键道具)\*\*\s*[:：]\s*([^\n]+)", raw):
            body = re.sub(r"（[^）]*）|\([^)]*\)", "", m.group(1))
            for p in re.split(r"[、，,；;/：:]+", body):
                p = p.strip("。 .")
                if 2 <= len(p) <= 16 and not p.endswith("等") and p not in props:
                    props.append(p)
        if in_visual and not s.startswith("-") and not s.startswith("**"):
            for p in re.split(r"[、，,；;/]+", re.sub(r"（[^）]*）|\([^)]*\)", "", c)):
                p = p.strip("。 .")
                if 2 <= len(p) <= 14 and p not in props:
                    props.append(p)
    return props


def _looks_like_rich_script(text: str) -> bool:
    t = str(text or "")
    return bool(
        re.search(r"\*\*画面\*\*|\*\*角色短句\*\*|\*\*旁白\*\*|^\s*##\s*本集核心", t, re.M)
        or re.search(r"^\s*#{1,6}\s*场\s*\d+\s*[：:]", t, re.M)
    )


def validate_screenplay(parsed: dict[str, Any], *, text: str = "", params: dict[str, Any] | None = None) -> dict[str, Any]:
    """完整性校验：场次数量、收尾空镜、旁白/对白/道具/合规边界/角色阶段/旁白音色。

    严格配额（第1集>=7，第2集>=3，第3集>=4，第4集>=7+收尾空镜）在：
    - 原始 markdown 完整剧本文本（含 **画面**/**角色短句**/### 场）或
    - params 显式给出 scene_requirements / strict_scene_quotas
    时生效。旧版纯文本简化测试脚本走通用完整性校验，不误伤。
    """
    p = dict(params or {})
    if not parsed.get("compliance"):
        parsed = {
            **parsed,
            "compliance": list(
                dict.fromkeys(
                    list(parsed.get("compliance_rules") or [])
                    + list(parsed.get("compliance_tags") or [])
                    + list(parsed.get("compliance_notes") or [])
                )
            ),
        }
    rich = _looks_like_rich_script(text or parsed.get("raw_text") or "")
    req_raw = p.get("scene_requirements")
    strict = bool(p.get("strict_scene_quotas")) or rich or isinstance(req_raw, dict)
    req_map: dict[int, int] = {}
    if isinstance(req_raw, dict):
        for k, v in req_raw.items():
            try:
                req_map[int(k)] = int(v)
            except Exception:
                continue
    elif strict:
        req_map = {1: 7, 2: 3, 3: 4, 4: 7}
    episodes = [e for e in (parsed.get("episodes") or []) if isinstance(e, dict)]
    by_idx = {int(e.get("index") or 0): e for e in episodes}
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    per_episode: dict[str, dict[str, Any]] = {}

    def add_err(code: str, message: str, *, episode: int | None = None, scene: int | None = None) -> None:
        errors.append({"code": code, "message": message, "episode": episode, "scene": scene})

    def add_warn(code: str, message: str, *, episode: int | None = None, scene: int | None = None) -> None:
        warnings.append({"code": code, "message": message, "episode": episode, "scene": scene})

    if strict and req_map:
        max_idx = max(req_map)
        for epi, need in sorted(req_map.items()):
            if epi not in by_idx:
                add_err("MISSING_EPISODE", f"缺少第{epi}集（原剧本应有该集）", episode=epi)

    for ep in sorted(episodes, key=lambda x: int(x.get("index") or 0)):
        epi = int(ep.get("index") or 0)
        scenes = [s for s in (ep.get("scenes") or []) if isinstance(s, dict)]
        need = req_map.get(epi)
        ep_errs: list[str] = []
        ep_warns: list[str] = []
        if need is not None and len(scenes) < need:
            msg = f"第{epi}集场次不足：要求至少{need}场，实际{len(scenes)}场"
            add_err("SCENE_COUNT_BELOW_REQUIRED", msg, episode=epi)
            ep_errs.append(msg)
        if not scenes:
            msg = f"第{epi}集没有任何场次（解析丢失分场）"
            add_err("NO_SCENES", msg, episode=epi)
            ep_errs.append(msg)
        # 旁白/对白
        vo_total = 0
        dlg_total = 0
        for sc in scenes:
            vos = list(sc.get("voiceover") or []) or list(sc.get("narration") or [])
            dlgs = [d for d in (sc.get("dialogues") or []) if not (d.get("voiceover") or d.get("dialogue_mode") == "offscreen_voiceover")]
            vo_total += len(vos)
            dlg_total += len(dlgs)
            if strict and not vos:
                msg = f"第{epi}集第{sc.get('scene_no')}场缺少旁白（offscreen_voiceover）"
                add_err("SCENE_MISSING_VOICEOVER", msg, episode=epi, scene=int(sc.get("scene_no") or 0))
                ep_errs.append(msg)
            if not sc.get("visual") and not sc.get("action"):
                msg = f"第{epi}集第{sc.get('scene_no')}场缺少画面/动作描述"
                add_warn("SCENE_MISSING_VISUAL_ACTION", msg, episode=epi, scene=int(sc.get("scene_no") or 0))
                ep_warns.append(msg)
        if vo_total == 0:
            msg = f"第{epi}集缺少旁白（offscreen_voiceover / needs_lipsync=false），不能静默通过"
            add_err("MISSING_VOICEOVER", msg, episode=epi)
            ep_errs.append(msg)
        if dlg_total == 0:
            msg = f"第{epi}集缺少同屏短句（onscreen_dialogue）"
            if strict:
                add_err("MISSING_DIALOGUE", msg, episode=epi)
                ep_errs.append(msg)
            else:
                add_warn("MISSING_DIALOGUE", msg, episode=epi)
                ep_warns.append(msg)
        if strict and epi == 4:
            ce = ep.get("closing_empty_shot")
            if not isinstance(ce, dict) or not (ce.get("visual") or ce.get("action") or ce.get("narration")):
                msg = "第4集缺少收尾空镜（closing_empty_shot）"
                add_err("MISSING_CLOSING_EMPTY_SHOT", msg, episode=4)
                ep_errs.append(msg)
        if not (ep.get("key_props") or []):
            msg = f"第{epi}集未保留任何道具"
            add_err("MISSING_PROPS", msg, episode=epi)
            ep_errs.append(msg)
        if not (ep.get("compliance_notes") or parsed.get("compliance")):
            msg = f"第{epi}集未保留合规边界"
            add_err("MISSING_COMPLIANCE", msg, episode=epi)
            ep_errs.append(msg)
        ep["validation"] = {"ok": not ep_errs, "errors": ep_errs, "warnings": ep_warns, "scenes_count": len(scenes), "required_scenes": need}
        per_episode[str(epi)] = {
            "scenes_count": len(scenes),
            "required_scenes": need,
            "closing_empty_shot": bool(ep.get("closing_empty_shot")),
            "voiceover_count": vo_total,
            "dialogue_count": dlg_total,
            "props_count": len(ep.get("key_props") or []),
            "ok": not ep_errs,
            "errors": ep_errs,
        }

    # 全局道具
    if not (parsed.get("key_props") or []):
        add_err("MISSING_GLOBAL_PROPS", "未保留全局道具清单（原文道具丢失）")
    # 合规边界
    comp_blob = "\n".join(parsed.get("compliance") or [])
    if not comp_blob.strip():
        add_err("MISSING_COMPLIANCE", "未保留合规边界（浅滩不深水/不美化偷瓜/借贷展示边界/不编造收益待遇）")
    else:
        required_tags = ["浅滩不深水", "不美化偷瓜", "不展示借贷渠道/号码/平台名", "不编造收益待遇"]
        tags = parsed.get("compliance_tags") or []
        for tag in required_tags:
            semantic_ok = tag in tags or tag in comp_blob
            if not semantic_ok:
                # 旧文本里可能逐字写了规则也算
                if tag == "浅滩不深水":
                    semantic_ok = ("浅滩" in comp_blob and "深水" in comp_blob)
                elif tag == "不美化偷瓜":
                    semantic_ok = bool(re.search(r"(摸瓜|偷瓜|西瓜|甘蔗)", comp_blob)) and bool(re.search(r"(不美化|避免美化|顽童)", comp_blob))
                elif tag == "不展示借贷渠道/号码/平台名":
                    semantic_ok = bool(re.search(r"(借贷|信用卡|高息)", comp_blob)) and bool(re.search(r"(不展示|渠道|号码|平台名|产品名称)", comp_blob))
                elif tag == "不编造收益待遇":
                    semantic_ok = bool(re.search(r"不编造", comp_blob)) and bool(re.search(r"(收益|待遇|工资)", comp_blob))
            if not semantic_ok and strict:
                add_err("MISSING_COMPLIANCE_BOUNDARY", f"合规边界缺失：{tag}")
    # 主角 4 阶段独立资产 + 旁白统一成年主角 voice_id
    protagonist = str(p.get("protagonist") or "")
    chars: list[dict[str, Any]] = []
    for _c in parsed.get("characters") or []:
        if not isinstance(_c, dict):
            continue
        _stages = _c.get("stage_cards") if isinstance(_c.get("stage_cards"), list) else []
        if _stages:
            for _sc in _stages:
                if not isinstance(_sc, dict):
                    continue
                chars.append(
                    {
                        "name": _c.get("name") or "",
                        "stage": _sc.get("stage") or _sc.get("name") or "",
                        "stage_key": _sc.get("stage_key") or "",
                        "face_id": _sc.get("face_id") or "",
                        "voice_id": _sc.get("voice_id") or "",
                        "narration_voice_id": _sc.get("narration_voice_id") or "",
                    }
                )
        else:
            chars.append(_c)
    for _sc in parsed.get("stage_cards") or []:
        if isinstance(_sc, dict) and _sc.get("stage"):
            chars.append(
                {
                    "name": _sc.get("name") or "",
                    "stage": _sc.get("stage") or "",
                    "stage_key": _sc.get("stage_key") or "",
                    "face_id": _sc.get("face_id") or "",
                    "voice_id": _sc.get("voice_id") or "",
                    "narration_voice_id": _sc.get("narration_voice_id") or "",
                }
            )
    if not protagonist:
        for cand in ("陈默",):
            if any((c.get("name") == cand) for c in chars if isinstance(c, dict)):
                protagonist = cand
                break
    if protagonist and strict:
        stages = {c.get("stage") for c in chars if isinstance(c, dict) and c.get("name") == protagonist and c.get("stage")}
        need_stages = {"童年", "少年", "青年", "成年"}
        if not need_stages.issubset(stages):
            missing = "、".join(sorted(need_stages - stages))
            add_err("PROTAGONIST_STAGES_INCOMPLETE", f"主角「{protagonist}」年龄阶段资产不完整，缺少：{missing}")
        adult = next(
            (c for c in chars if isinstance(c, dict) and c.get("name") == protagonist and c.get("stage_key") == "adult"),
            None,
        )
        expected_voice = (adult or {}).get("narration_voice_id") or parsed.get("narration_voice_id") or ""
        if expected_voice:
            bad = []
            for ep in episodes:
                for sc in ep.get("scenes") or []:
                    for vo in sc.get("voiceover") or []:
                        if vo.get("voice_id") and vo.get("voice_id") != expected_voice:
                            bad.append(vo.get("voice_id"))
            if bad:
                add_err("NARRATION_VOICE_NOT_UNIFIED", f"旁白 voice_id 必须统一为成年{protagonist}：{expected_voice}，发现：{', '.join(sorted(set(bad))[:5])}")

    return {
        "ok": not errors,
        "strict": strict,
        "required_scenes": {str(k): v for k, v in sorted(req_map.items())},
        "required_boundaries": ["浅滩不深水", "不美化偷瓜", "不展示借贷渠道/号码/平台名", "不编造收益待遇"],
        "errors": errors,
        "warnings": warnings,
        "per_episode": per_episode,
        "summary": "解析完整：场次/旁白/短句/道具/合规边界均保留" if not errors else f"解析不完整：{len(errors)} 项错误禁止进入下游",
    }


def parse_screenplay_lossless(text: str, *, filename: str = "", params: dict[str, Any] | None = None) -> dict[str, Any]:
    parser = _Parser(text, filename, params or {})
    parser.parse()
    return parser.finalize()

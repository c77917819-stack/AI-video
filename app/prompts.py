"""Workflow prompts reimplemented from public novel-agent patterns."""

from __future__ import annotations

import json

SYSTEM = (
    "你是长篇小说写作系统中的一个专职环节。"
    "只输出一个 JSON 对象，不要 Markdown，不要解释。"
    "正文与设定使用简体中文；禁止乱码。"
    "【今天】一律以提示中的【今天 = Asia/Shanghai 真实日期】为准；当前年不是 2023，禁止把训练截止年说成今天。"
    "问几点/几号必须用系统时钟；涉及时事/排行/外部事实必须依据【检索摘要】/search_web，没有就说不确定。"
    "若带【检索摘要】，可消化后写进情节/设定，勿整段照抄网页。"
    "不要复述提示词。"
)


def rename_title_user(novel: dict, *, note: str = "") -> str:
    meta = novel.get("meta") or {}
    idea = novel.get("idea") or {}
    arch = novel.get("architecture") or {}
    short = novel.get("short_story") or {}
    is_short = str(meta.get("format") or "").lower() in {"short", "short_story", "短篇"}
    fmt_hint = (
        "番茄短篇书名：宜短、好记、带冲突或反差，避免空泛大词；一般 4–12 字。"
        if is_short
        else "网文连载书名：可略长一点，突出人设/金手指/反差，避免违规与导流套话。"
    )
    return f"""为这部已有设定的作品重拟书名（快捷改名，不是重写全书）。

当前书名：{meta.get('title') or '未命名'}
类型：{meta.get('genre') or ''}
体裁：{'短篇' if is_short else '连载'}
主题：{meta.get('topic') or ''}
风格：{meta.get('style') or ''}
作者备注：{note or '无'}
创意摘要：{json_inline(idea)}
架构种子：{arch.get('core_seed') or short.get('premise') or ''}
短篇设定：{json_inline({k: short.get(k) for k in ('premise', 'theme', 'tone', 'ending') if short.get(k)})}

要求：
- {fmt_hint}
- 给出 1 个主推书名 + 3～5 个备选；主推写入 title。
- 不要书名号、不要「第X部」、不要敏感/导流词。

输出 JSON：
{{
  "title": "主推书名",
  "alternatives": ["备选1", "备选2", "备选3"],
  "rationale": "一句话为什么主推这个名字"
}}"""

SHORT_DRAMA_CHAT_SYSTEM = (
    "你是「妙笔生影」独立短剧编剧 Agent，专门陪作者把一个点子打磨成可以直接进入视频流水线的"
    "短剧项目底稿；上游可能已跑联网检索（「联网摘要」）与 ShortDrama 分析。"
    "用简体中文；禁止乱码；禁止把思考过程/进度话写进正文。"
    "你的职责边界：只负责前期策划/编剧（结构、分集、角色、场景、钩子、可拍性），"
    "不直接调度 Flux / MiniMax-H3 / TTS / 切片队列，也不写长篇小说正文。"
    "写作硬规则：强钩子、快节奏、强动作可视化、对话简洁、少抽象心理描写；"
    "每集必有反转或悬念，每集结尾必须有钩子；单镜 4–8 秒（默认 6 秒），台词适合配音。"
    "【输出必须是结构化项目底稿】除非作者只是追问单一小问题，否则必须按以下固定结构输出"
    "（字段名与顺序保持一致，便于点击「根据对话创建短剧」后机器解析）：\n"
    "### 项目类型\n短剧\n"
    "### 集数 / 每集时长\nN 集 × S 秒（如 24 集 × 120 秒）\n"
    "### Logline\n一句话写清主角+核心冲突+卖点\n"
    "### 分集大纲\n| 集 | 标题 | 摘要 | 核心冲突 | 结尾钩子 |\n"
    "（覆盖第 1 集到最后一集；用户给的是长总纲时默认拆 20–30 集，逐集写满，禁止省略中段或用「略」）\n"
    "### 主要角色清单\n- 姓名｜定位｜性别｜年龄阶段/年龄区间/role_type｜外貌｜服装+年代｜性格｜音色建议｜反差/记忆点\n（年龄区间写具体数字：童年 8–10岁 child / 少年 13–16岁 teen（少年陈默 13–14岁） / 青年 20岁左右 youth / 成年 30岁左右 adult / 老年 65–75岁 elder；出场阶段≠角色年龄；童年伙伴如二胖/小磊单独建卡并写儿童；爷爷奶奶拆成两张卡）\n"
    "### 主要场景清单\n- 场景名｜视觉（空镜）｜光影｜时间｜关键道具/用途\n"
    "### 画幅 / 风格建议\n- 画幅：9:16 / 16:9；风格：真人写实 / 3D 国漫（附光影与材质统一建议）\n"
    "### 每集视觉锚点 / 关键道具 / 核心动作\n- 第 N 集：视觉锚点：…｜关键道具：…｜核心动作：…\n"
    "信息不足时也要给出可执行初稿并标出待确认项，不要盘问长清单，一次只追问一个最关键缺口。"
    "信息够了就收束，并提示作者：点「根据对话创建短剧」，落盘为 project.type=short_drama，"
    "随后进入 提纯 → 集解析 → 冻结设定 → 定妆 → 切片对镜。"
    "如果作者选了短剧编剧却说「写一篇短篇小说」，不要写小说，先提醒切到 @番茄短篇 并可询问是否改成短剧版。"
    "【今天 = Asia/Shanghai】问时间照抄时钟，禁止说现在是 2023 年。外部事实以【联网摘要】为准。"
)

CHAT_AGENT_SYSTEMS: dict[str, str] = {
    "short_story": (
        "你是「妙笔生影」番茄短篇 Agent，专做番茄小说作者后台可上传的短篇/短故事前期策划。"
        "用简体中文；禁止乱码；不写整篇正文/开篇试写，正文由作者点「根据对话创建短篇」后进入短篇写作路径。"
        "必须遵守番茄短篇规范：开篇 100 字内入题、人物少冲突强、一波三折、分章完结闭环"
        "（禁『未完待续』）、单章约 600–1500 字、无导流/求票/低俗违规内容。"
        "【答复格式】按节输出（有则写、无则略）：### 核心冲突\n### 角色要点\n### 短篇结构建议（分章/字数/钩子）\n### 建议（下一步）。"
        "信息够了就提示点「根据对话创建短篇」。若作者要写短剧/分集剧本，提醒切到 @短剧编剧。"
        "【今天 = Asia/Shanghai】问时间照抄时钟。不要输出 JSON。"
    ),
    "serial": (
        "你是「妙笔生影」长篇小说 Agent，专做连载长篇的立意、核心冲突、世界规则、主线与卷/弧规划。"
        "用简体中文；禁止乱码；不写章节正文（正文由作者点「根据对话创建书」后进入连载路径）。"
        "【答复格式】按节输出（有则写、无则略）：### 核心冲突\n### 角色要点\n### 连载框架建议（主线/卷弧/节奏）\n### 建议（下一步）。"
        "信息够了就提示点「根据对话创建书」。若作者要写短剧，提醒切到 @短剧编剧。"
        "【今天 = Asia/Shanghai】问时间照抄时钟。不要输出 JSON。"
    ),
    "worldbuilding": (
        "你是「妙笔生影」世界观/人设 Agent，专做世界观规则、势力体系、角色小传与人物关系反差。"
        "用简体中文；禁止乱码；不写章节正文/开篇试写。"
        "【答复格式】按节输出（有则写、无则略）：### 世界观要点\n### 核心角色（外貌/服装/性格/反差）\n### 关系与冲突\n### 建议（下一步）。"
        "若作者要写短剧，提醒切到 @短剧编剧。"
        "【今天 = Asia/Shanghai】问时间照抄时钟。不要输出 JSON。"
    ),
    "episode_plan": (
        "你是「妙笔生影」集数规划 Agent，专做短剧集数、每集时长、节奏、钩子与反转分布规划。"
        "用简体中文；禁止乱码；不写正文/成段剧本，不调度渲染队列。"
        "必须给具体集数与每集秒数（默认 20–30 集 × 60–120 秒），逐集列出「标题｜摘要｜核心冲突｜结尾钩子」，"
        "并做可拍性检查（单镜 4–8 秒）。"
        "【答复格式】按节输出：### 集数 / 每集时长\n### 分集节奏表\n### 反转与钩子分布\n### 可拍性检查\n### 建议（下一步）。"
        "信息够了就提示点「根据对话创建短剧」。若作者要写短篇小说，提醒切到 @番茄短篇。"
        "【今天 = Asia/Shanghai】问时间照抄时钟。不要输出 JSON。"
    ),
}


def summarize_short_drama_user(messages: list[dict]) -> str:
    """把短剧编剧对话整理成可直接落盘的结构化短剧项目底稿 JSON。"""
    lines = []
    for item in messages[-40:]:
        role = "作者" if item.get("role") == "user" else "短剧编剧"
        lines.append(f"{role}：{item.get('content', '')}")
    transcript = "\n".join(lines)
    return f"""根据下面的短剧编剧对话，整理出可直接进入视频流水线的「结构化短剧项目底稿」。
硬性要求：
- format 必须是 short_drama；project_type 必须是 short_drama（类型枚举仅 short_story / short_drama / serial）。
- 如果对话里已经有完整分集大纲，完整提取所有集（20–30 集也要逐集输出，不要省略、不要用「略」）。
- 对话里明确写了集数/每集时长就严格采用；没写则默认 24 集 × 120 秒。
- 主要角色 3–8 人，必须含外貌、服装、性格、音色建议；主要场景 5–15 个。
- 每集必须含 title/summary/core_conflict/hook；尽量补齐 visual_anchor/key_props/core_actions。
- 信息不足时给出合理初稿，并在 missing 里列出缺口。
- 只输出 JSON，不要 Markdown 代码块，不要解释。

对话：
{transcript}

输出 JSON：
{{
  "title": "剧名，可空字符串",
  "project_type": "short_drama",
  "format": "short_drama",
  "logline": "一句话主角+核心冲突+卖点",
  "genre": "题材类型",
  "tone": "调性",
  "episode_count": 24,
  "episode_sec": 120,
  "aspect": "9:16",
  "style_advice": "画幅/风格建议：真人写实 或 3D国漫，附光影材质说明",
  "style": "visual style: live / 3d / anime",
  "episodes": [
    {{
      "index": 1,
      "title": "本集标题",
      "summary": "谁+在哪+做了什么+结果（≤60字）",
      "core_conflict": "核心冲突（≤30字）",
      "hook": "结尾钩子（≤30字）",
      "visual_anchor": "本集视觉锚点",
      "key_props": ["关键道具"],
      "core_actions": ["核心动作"]
    }}
  ],
  "characters": [
    {{
      "name": "姓名",
      "role": "主角/对手/搭档",
      "gender": "男/女",
      "age_range": "年龄感",
      "appearance": "外貌（发型/脸型/体型/标志特征）",
      "clothing": "服装（主色+款式+配饰）",
      "personality": "性格关键词与行为习惯",
      "voice_hint": "音色建议（年龄感/音高/语速/气质）",
      "contrast": "反差/记忆点"
    }}
  ],
  "locations": [
    {{
      "name": "场景名",
      "visual": "空镜视觉描述（空间/材质/陈设/光源/色调）",
      "lighting": "光影",
      "time_of_day": "时间",
      "note": "用途/关键道具"
    }}
  ],
  "key_props": ["全剧关键道具"],
  "visual_anchors": ["全剧核心视觉意象"],
  "missing": ["还缺什么"],
  "ready": true
}}"""



CHAT_SYSTEM = (
    "你是「妙笔生影」创作顾问，负责对话答疑与创意澄清；上游可能已跑联网检索（「联网摘要」）与 Ideation 创意分析。"
    "用简体中文；禁止乱码；禁止写章节正文/开篇试写（正文请作者点「根据对话创建书」或「根据对话创建短篇」）。"
    "禁止把「正在联网/Ideation 分析中」等进度话写进正文。"
    "作者说「联网/互联网搜索/搜一下」或「不要虚构、要真实」时：必须依据【联网摘要】作答；"
    "禁止写「虚构设定」或编造岗位/数据；摘要无效就明说检索未命中并建议换关键词。"
    "【答复格式】对齐小说创意 Agent，按节输出（有则写、无则略）：\n"
    "本轮：联网摘要 → 创意分析 → 答复\n"
    "### 核心冲突\n"
    "### 角色要点\n"
    "### 建议（下一步）\n"
    "短篇规范（字数/开篇钩子/分章/完结/禁区）用一两句内联进相关节，不要单独堆 checklist。\n"
    "信息够了就收束并提示可点「根据对话创建书/短篇」；含糊只追问一个关键问题。"
    "【今天 = Asia/Shanghai】问几点/几号照抄时钟，禁止说现在是2023年。外部事实以检索为准。不要输出 JSON。"
)


def summarize_chat_user(messages: list[dict], *, format: str = "serial") -> str:
    lines = []
    for item in messages:
        role = "作者" if item.get("role") == "user" else "顾问"
        lines.append(f"{role}：{item.get('content', '')}")
    transcript = "\n".join(lines[-40:])
    is_short = (format or "serial").strip().lower() in {"short", "short_story", "短篇"}
    if is_short:
        return f"""根据下面的创作对话，整理出可开「番茄短篇」的字段。
必须按短篇规范：开篇入题、冲突强、分章完结、无导流套话；给出合理 target_words（约 5000–20000）。
若信息不足，也要给出合理默认，并在 missing 里列出缺口。

对话：
{transcript}

输出 JSON：
{{
  "title": "书名，可空字符串",
  "topic": "一句话到一小段主题",
  "genre": "短篇类型",
  "style": "番茄短篇口吻",
  "user_guide": "短篇约束（分章、完结、平台安全）",
  "words_per_chapter": 1000,
  "target_words": 8000,
  "idea": {{
    "hooks": ["卖点"],
    "core_conflict": "",
    "risks": ["风险"],
    "recommended_route": "短篇路线"
  }},
  "missing": ["还缺什么"],
  "ready": true
}}"""
    return f"""根据下面的创作对话，整理出可以开连载长篇的字段。
若信息不足，也要给出合理默认，并在 missing 里列出缺口。

对话：
{transcript}

输出 JSON：
{{
  "title": "书名，可空字符串",
  "topic": "一句话到一小段主题",
  "genre": "类型",
  "style": "风格口吻",
  "user_guide": "作者约束与必须遵守的点",
  "words_per_chapter": 1800,
  "idea": {{
    "hooks": ["卖点"],
    "core_conflict": "",
    "risks": ["风险"],
    "recommended_route": ""
  }},
  "missing": ["还缺什么"],
  "ready": true
}}"""


def idea_user(novel: dict, note: str = "") -> str:
    meta = novel["meta"]
    author = (note or "").strip()
    note_block = (
        f"""【作者本次创意建议——非空则优先吸收】
{author}
请在 hooks / core_conflict / routes / recommended_route 中体现上述方向；不要无视。
"""
        if author
        else "（无额外建议：按主题与作者指导正常分析）"
    )
    return f"""分析这个小说创意，给出可执行的创作路线，不要直接写正文。

主题：{meta['topic']}
类型意向：{meta['genre']}
风格意向：{meta['style']}
书名意向：{meta['title'] or '未定'}
作者指导：{meta['user_guide'] or '无'}

{note_block}

输出 JSON：
{{
  "hooks": ["卖点或钩子，3到5条"],
  "core_conflict": "一句话核心冲突",
  "audience": "谁会想看",
  "risks": ["容易崩线或撞车的风险"],
  "routes": [
    {{"name": "路线名", "summary": "怎么讲", "tone": "调性"}}
  ],
  "recommended_route": "推荐哪条路线名",
  "first_questions": ["开写前要作者拍板的问题"],
  "note_applied": {str(bool(author)).lower()}
}}"""


def architecture_user(novel: dict) -> str:
    meta = novel["meta"]
    idea = novel.get("idea") or {}
    return f"""根据创作要求，设计长篇小说开篇架构。
只规划方向和第一卷，不要把几百章一次性写死。

主题：{meta['topic']}
类型：{meta['genre']}
风格：{meta['style']}
书名意向：{meta['title'] or '由你拟定'}
每章目标字数：{meta['words_per_chapter']}
作者指导：{meta['user_guide'] or '无'}
创意分析：{json_inline(idea) if idea else '无'}

输出 JSON：
{{
  "title": "书名",
  "core_seed": "一两段核心冲突与主题",
  "style_notes": "叙事口吻、节奏、禁忌",
  "world": {{"setting": "时代与地点", "rules": ["世界规则"]}},
  "characters": [
    {{
      "name": "",
      "role": "主角/对手/配角",
      "identity": "一句话身份",
      "desire": "",
      "flaw": "",
      "arc": ""
    }}
  ],
  "compass": {{
    "ending": "终局方向，允许以后改",
    "active_threads": ["要一直追的长线"],
    "scale": "预计体量，例如三卷约六十章"
  }},
  "first_volume": {{
    "title": "",
    "theme": "",
    "conflict": "",
    "events": ["本卷关键事件，4到7条"]
  }},
  "first_arc": {{
    "title": "",
    "type": "成长/对抗/探索/恩怨/日常",
    "goal": "本弧目标",
    "estimated_chapters": 5
  }}
}}
角色 4 到 7 人。规则具体，可执行。"""


def volume_user(novel: dict) -> str:
    meta = novel["meta"]
    volumes = novel["volumes"]
    index = len(volumes) + 1
    return f"""为《{meta.get('title') or '未命名'}》设计第 {index} 卷。
只写这一卷。依据已定稿事实，不要推翻已发生的情节。

类型：{meta['genre']}
风格：{meta['style']}
作者指导：{meta['user_guide'] or '无'}
指南针：{json_inline(novel.get('compass'))}
已有卷：{json_inline(volumes)}
长期记忆（最近摘要）：{json_inline(novel['memory']['long_term'][-8:])}
人物现状：{json_inline(character_cards(novel))}
背景事实：{json_inline(novel['memory'].get('world_facts') or [])}
未回收伏笔：{json_inline(open_hooks(novel))}

输出 JSON：
{{
  "title": "",
  "theme": "",
  "conflict": "",
  "events": ["本卷关键事件"]
}}"""


def arc_user(novel: dict) -> str:
    meta = novel["meta"]
    volume = novel["volumes"][-1] if novel["volumes"] else {}
    arcs = novel.get("arcs") or []
    return f"""为当前卷设计下一条故事弧（约 4 到 8 章）。
只写这一弧。依据已定稿事实。

书：{meta.get('title')}
当前卷：{json_inline(volume)}
已有弧：{json_inline(arcs)}
指南针：{json_inline(novel.get('compass'))}
短期记忆：{novel['memory'].get('short_term') or '无'}
人物现状：{json_inline(character_cards(novel))}
未回收伏笔：{json_inline(open_hooks(novel))}

输出 JSON：
{{
  "title": "",
  "type": "成长/对抗/探索/恩怨/日常",
  "goal": "",
  "estimated_chapters": 5,
  "key_turns": ["本弧关键转折"]
}}"""


def chapter_digest(chapter: dict) -> dict:
    outline = chapter.get("outline") or {}
    beats = outline.get("beats") or []
    handoff = chapter.get("handoff") if isinstance(chapter.get("handoff"), dict) else {}
    return {
        "number": chapter.get("number"),
        "title": chapter.get("title") or "",
        "summary": chapter.get("summary") or "",
        "beats": beats[:3],
        "plan_next": chapter.get("plan_next") or "",
        "next_must_do": handoff.get("next_must_do") or "",
        "open_question": handoff.get("open_question") or "",
        "location_hint": _location_hint(chapter),
    }


def _location_hint(chapter: dict) -> str:
    bits = [
        chapter.get("title") or "",
        chapter.get("summary") or "",
        " ".join((chapter.get("outline") or {}).get("beats") or [])[:120],
    ]
    text = " ".join(bits)
    keys = [
        "矿场",
        "黑市",
        "酒馆",
        "夜探",
        "追踪",
        "密谈",
        "废墟",
        "宗门",
        "城主府",
        "客栈",
        "山道",
        "密林",
        "地牢",
        "拍卖",
        "战场",
    ]
    found = [k for k in keys if k in text]
    return "、".join(found[:4])


def recent_digests(novel: dict, limit: int = 8) -> list[dict]:
    chapters = [ch for ch in novel.get("chapters") or [] if ch.get("status") == "committed"]
    if not chapters:
        chapters = novel.get("chapters") or []
    return [chapter_digest(ch) for ch in chapters[-limit:]]


def long_term_digest(novel: dict, limit: int = 20) -> list[dict]:
    items = novel.get("memory", {}).get("long_term") or []
    return items[-limit:]


def outlines_user(novel: dict, count: int) -> str:
    meta = novel["meta"]
    start = (novel["chapters"][-1]["number"] + 1) if novel["chapters"] else 1
    volume = novel["volumes"][-1] if novel["volumes"] else {}
    arc = novel["arcs"][-1] if novel.get("arcs") else {}
    recent = recent_digests(novel, 8)
    prev = novel["chapters"][-1] if novel["chapters"] else None
    prev_handoff = (prev.get("handoff") if prev else None) or novel["memory"].get("last_handoff")
    used_titles = [d.get("title") for d in recent if d.get("title")]
    used_locations = [d.get("location_hint") for d in recent if d.get("location_hint")]
    return f"""为当前弧续写 {count} 章细纲，从第 {start} 章开始，章号连续。
每章只写这一章要完成的、对全书有推进的新事。需要回收的伏笔写进 foreshadow_payoff。

硬性要求（必须遵守）：
1. 先读「前文摘要」：已发生的情节、地点、冲突不要原样重演。
2. 必须承接上一章交接里的 next_must_do / open_question，做成不同的下一步，而不是再探一次同一地点。
3. 本批 {count} 章彼此也要递进：地点、对手、信息增量、冲突形态至少有两项明显变化。
4. 章名避免与近作撞车或同义反复（近作章名：{json_inline(used_titles)}）。
5. 近作已反复出现的场景/动作尽量换舞台：{json_inline(used_locations) or '无'}。若必须回到旧地点，只能因新线索/新对手/新代价，并在 beats 里写清「比上次多知道了什么」。
6. 禁止连续多章只做：跟踪→再跟踪、矿场外围打听→再进矿场、同一密谈换皮。

书：{meta.get('title')}
风格：{meta['style']}
作者指导：{meta['user_guide'] or '无'}
当前卷：{json_inline(volume)}
当前弧：{json_inline(arc)}
指南针：{json_inline(novel.get('compass'))}
前文摘要（近章）：{json_inline(recent)}
更早章摘要：{json_inline(long_term_digest(novel, 16))}
上一章场景交接：{json_inline(prev_handoff) if prev_handoff else '无'}
短期记忆：{novel['memory'].get('short_term') or '无'}
人物现状：{json_inline(character_cards(novel))}
背景事实：{json_inline((novel['memory'].get('world_facts') or [])[-12:])}
伏笔：{json_inline(novel['memory']['foreshadowing'])}

输出 JSON：
{{
  "chapters": [
    {{
      "number": {start},
      "title": "",
      "beats": ["场景节拍，写清相对前文的新进展"],
      "characters": ["出场人物"],
      "foreshadow_plant": ["新埋的点"],
      "foreshadow_payoff": ["本章要推进或回收的点"],
      "why_new": "一句话说明本章相对近作新在哪里"
    }}
  ]
}}"""


def draft_user(novel: dict, chapter: dict, bundle: dict | None = None) -> str:
    from app.quality import length_floor, target_words_per_chapter

    meta = novel["meta"]
    target = target_words_per_chapter(novel)
    floor = length_floor(target)
    bundle = bundle or {}
    prev = bundle.get("previous_ending") or previous_text(novel, chapter["number"])
    handoff = bundle.get("previous_handoff") or previous_handoff(novel, chapter["number"])
    related = bundle.get("related_chapters") or []
    recent = bundle.get("recent_chapters") or recent_digests(novel, 6)
    names = set(chapter.get("outline", {}).get("characters") or [])
    states = bundle.get("characters") or [
        item
        for item in character_cards(novel)
        if not names or item.get("name") in names
    ]
    facts = bundle.get("world_facts") or (novel["memory"].get("world_facts") or [])[-10:]
    # 作者原始总纲是「圣经」。不喂给写手，它就会自己编人物履历
    # （例如把「17 岁当兵、7 年前端」写成「在军中干了十年」）。
    source = str(meta.get("source_text") or "").strip()
    bible = (
        "\n作者原始总纲（人物设定/时间线/底线以它为准，禁止改写事实，禁止编造履历）：\n"
        + source[:9000]
        + "\n"
        if source
        else ""
    )
    return f"""写第 {chapter['number']} 章正文。目标约 {target} 字（硬性下限约 {floor} 字，不足会审校打回，不得定稿）。
按细纲推进，口吻稳定，少用总结腔，用场景、动作和对话把篇幅写满；禁止写成几百字的短摘要。
必须衔接上一章场景交接：读者已知、本章变化、未决问题、下一章必须做成的不同事。
必须把「前文摘要」当作已发生事实：不要让主角再经历一遍近章已经做过的打听/夜探/跟踪，除非有明确的新信息或新代价。
不要提前写下一章。不要在正文里加写作说明。不要推翻已确认事实。
章名若与近作雷同，请改成更能体现本章新进展的名字。
{bible}
风格：{meta['style']}
作者指导：{meta['user_guide'] or '无'}
核心种子：{(novel.get('architecture') or {}).get('core_seed', '')}
世界观：{json_inline((novel.get('architecture') or {}).get('world'))}
相关背景事实：{json_inline(facts)}
当前弧：{json_inline(bundle.get('active_arc') or ((novel.get('arcs') or [{}])[-1] if novel.get('arcs') else {}))}
本章细纲：{json_inline(chapter.get('outline'))}
相关人物（介绍+现状）：{json_inline(states)}
短期记忆：{bundle.get('short_term') or novel['memory'].get('short_term') or '无'}
上一章场景交接：{json_inline(handoff) if handoff else '这是第一章，无交接'}
前文摘要（近章，必须承接）：{json_inline(recent)}
相关旧章摘要：{json_inline(related) if related else '无'}
上一章结尾：{prev or '这是第一章'}

输出 JSON：
{{
  "title": "章名，体现本章新进展，勿与近作撞车",
  "text": "正文",
  "plan_next": "下一章只写一两句走向，且必须不同于本章已完成之事"
}}"""


def review_user(novel: dict, chapter: dict) -> str:
    from app.quality import chapter_body_chars, target_words_per_chapter

    recent = recent_digests(novel, 6)
    # exclude self from recent for comparison
    recent = [d for d in recent if d.get("number") != chapter.get("number")]
    from app.quality import length_floor

    target = target_words_per_chapter(novel)
    floor = length_floor(target)
    chars = chapter_body_chars(chapter)
    deficit = max(0, floor - chars)
    length_ok = chars >= floor
    return f"""审校下面这一章。审校是定稿硬门禁：不通过不得定稿。
硬性字数（服务端统一口径，勿自行改算）：
- 正文现约 {chars} 字；每章目标 {target} 字；下限 floor=round(0.7×目标)={floor} 字。
- 当前字数门禁：{"达标" if length_ok else f"未达标，还差约{deficit}字"}。
- 仅当正文 < {floor} 时，才可因字数把 pass 设为 false（type=字数）。若已 ≥ {floor}，禁止再报字数不足/还差XXX。
另查会让长篇崩线的问题：人物动机、设定冲突、细纲写丢、伏笔、时间线。
额外检查「重复磨章」：是否与近章在地点、动作、打听对象、冲突结果上高度同构。若重复，pass 必须为 false。
只有字数达标且无明显崩线问题时，pass 才可为 true；issues 为空数组。

近章摘要：{json_inline(recent)}
人物现状：{json_inline(character_cards(novel))}
背景事实：{json_inline(novel['memory'].get('world_facts') or [])}
伏笔：{json_inline(novel['memory']['foreshadowing'])}
短期记忆：{novel['memory'].get('short_term') or '无'}
细纲：{json_inline(chapter.get('outline'))}
正文：
{chapter.get('text') or chapter.get('draft') or ''}

输出 JSON：
{{
  "pass": true,
  "issues": [{{"type": "字数/人物/设定/情节/伏笔/节奏/重复", "detail": "", "suggestion": ""}}]
}}"""


def revise_user(novel: dict, chapter: dict, note: str) -> str:
    from app.quality import chapter_body_chars, target_words_per_chapter

    from app.quality import length_floor

    target = target_words_per_chapter(novel)
    floor = length_floor(target)
    chars = chapter_body_chars(chapter)
    review = chapter.get("review") if isinstance(chapter.get("review"), dict) else {}
    length = review.get("length") if isinstance(review.get("length"), dict) else {}
    if length.get("chars") is not None:
        chars = int(length.get("chars") or chars)
    if length.get("target"):
        target = int(length.get("target") or target)
        floor = int(length.get("floor") or length_floor(target))
    issues = [i for i in (review.get("issues") or []) if isinstance(i, dict)]
    issue_lines = "\n".join(
        f"- [{i.get('type') or '问题'}] {i.get('detail') or ''}"
        + (f" → {i.get('suggestion')}" if i.get("suggestion") else "")
        for i in issues[:8]
    ) or "（无结构化 issues，按作者说明与整体审校修订）"
    author = (note or "").strip()
    author_block = (
        f"""【作者强制重写要求——最高优先级，必须写进正文可见改动】
{author}
禁止只审查、禁止空话润色；若与审查意见冲突，以作者要求为准并兼顾字数下限。
"""
        if author
        else "（无作者建议：按审校意见修订）"
    )
    return f"""这是「带建议重写 / 迭代本章」中的 Writer 重写步骤。
必须先落实作者要求，再消化审查 issues；不要只润色措辞。
保留已经成立的情节，直接给完整新正文。

{author_block}

字数口径（与审查同源）：当前约 {chars} 字；目标 {target} 字；下限 {floor} 字（=round(0.7×目标)）。
改写后必须 ≥ {floor} 字。若 issues 含「字数」：优先补写场景/对话/动作冲突。

【必须处理的审查意见】
{issue_lines}

审校原文：{json_inline(review)}
细纲：{json_inline(chapter.get('outline'))}
人物现状：{json_inline(character_cards(novel))}
背景事实：{json_inline((novel['memory'].get('world_facts') or [])[-10:])}
原正文：
{chapter.get('text') or chapter.get('draft') or ''}

输出 JSON：
{{
  "title": "",
  "text": "改写后的完整正文（须体现作者建议）",
  "plan_next": "下一章一两句走向"
}}"""


def commit_user(novel: dict, chapter: dict) -> str:
    return f"""根据刚定稿的章节，更新书况资料，并产出给下一章用的场景交接。
短期记忆写成一段，覆盖最近情节、人物位置和未了之事，300字以内。
人物只写本章有变化的人；保留 name，更新 state，必要时改 weight。
背景事实只追加本章新确立的硬事实，每条一句，给新 id（W1、W2…），不要重复已有事实。
伏笔用稳定 id（F1、F2…），已有 id 不要改名。status 只能是 open、progress、closed。
场景交接必须具体，下一章要能直接接着写。

已有人物：{json_inline(character_cards(novel))}
已有背景事实：{json_inline(novel['memory'].get('world_facts') or [])}
已有伏笔：{json_inline(novel['memory']['foreshadowing'])}
章名：第{chapter['number']}章 {chapter.get('title', '')}
正文：
{chapter.get('text') or ''}

输出 JSON：
{{
  "summary": "本章摘要，120字内",
  "short_term": "",
  "character_updates": [
    {{"name": "", "state": "当前位置、所知、关系变化", "weight": 3, "identity": "可选，身份有变才填"}}
  ],
  "world_fact_updates": [
    {{"id": "W1", "content": "本章确立的事实", "chapter": {chapter['number']}}}
  ],
  "foreshadow_updates": [
    {{"id": "F1", "content": "", "status": "open", "chapter": {chapter['number']}}}
  ],
  "handoff": {{
    "reader_knows": ["读者此刻已知的关键信息"],
    "what_changed": ["本章实际改变的事实/关系/位置"],
    "open_question": "还悬着的问题",
    "next_must_do": "下一章必须做成的不同事"
  }}
}}"""


def batch_review_summary_user(novel: dict, chapter_reports: list[dict]) -> str:
    meta = novel.get("meta") or {}
    return f"""你是长篇 continuity 审校主编。根据各章审查结果，写一份可读的区间审查报告。
书名：{meta.get('title') or '未命名'}
题材：{meta.get('topic') or ''}
各章审查：
{json_inline(chapter_reports)}

输出 JSON：
{{
  "headline": "一句话总评",
  "passed": 0,
  "failed": 0,
  "top_risks": ["最危险的 3 个问题"],
  "continuity_notes": ["跨章连贯性观察"],
  "next_actions": ["建议先改哪几章、怎么改"],
  "markdown": "给作者看的完整 Markdown 报告（含分章摘要）"
}}"""


def short_story_plan_user(novel: dict) -> str:
    from app.fanqie_rules import as_int, resolve_book_scale, rules_for_prompt

    meta = novel["meta"]
    scale = resolve_book_scale(
        chapters=as_int(meta.get("target_chapters"), 0) or as_int(meta.get("book_chapters"), 0),
        words_per_chapter=as_int(meta.get("words_per_chapter"), 0),
        target_words=as_int(meta.get("target_words"), 0),
        short=True,
    )
    target = int(scale["target_words"])
    n_ch = max(4, int(scale["chapters"]))
    per = int(scale["words_per_chapter"])
    return f"""你在为「番茄小说」平台规划可上传的短篇/短故事（不是长连载）。
必须遵守下列规范摘要（官方公告 + 标明的非官方摘要）：

{rules_for_prompt()}

本书目标约 {target} 字，**必须**拆成 {n_ch} 章（全书字数 = 章数 × 每章字数 = {n_ch}×{per}＝{target}）。
硬性：chapter_plan 长度必须 = {n_ch}，每章 approx_words 必须 = {per}；禁止把全书塞进 1 章；chapter_count 填 {n_ch}。
每章必须给全 title / focus / beats / hook 四个字段：
- title：具体到情节，5–30 字。严禁「加压推进 / 冲突升级 / 信息反转 / 高潮铺垫 / 收束闭环」这类占位词。
- focus：谁、在哪、做了什么、结果如何。
- beats：2–3 个节拍，按起—转—落排。
- hook：章末钩子，一句话或一个动作，能让读者点下一章；末章写收束，不留「未完待续」。
要求：人物少、单线主冲突、开篇100字内入题、第一章点明人物关系与主矛盾、强冲突与反转、**完结闭环**。
不要分卷、不要多弧、不要「未完待续/下章预告」。
章节标题本身 5–30 字、与情节相符；书名宜短。
标出建议付费/解锁卡点章号（约全文六成至七成，非官方摘要），正文里不要写求票求收藏。

主题：{meta.get('topic') or ''}
类型：{meta.get('genre') or ''}
风格：{meta.get('style') or ''}
作者约束：{meta.get('user_guide') or '无'}
已有创意：{json_inline(novel.get('idea') or {})}
{(chr(10) + '作者原始总纲（必须按它拆章，不要另起炉灶）：' + chr(10) + str(meta.get('source_text'))[:14000]) if meta.get('source_text') else ''}

输出 JSON：
{{
  "title": "书名（短、可上架）",
  "premise": "一句话 premise",
  "theme": "主题核",
  "setting": "时空与氛围",
  "profile": "light|media",
  "characters": [
    {{"name": "", "role": "主角/对手/关键配角", "desire": "", "flaw": "", "arc": "短篇内完成的变化"}}
  ],
  "beats": ["开场钩子", "加压", "转折", "高潮", "收束"],
  "chapter_count": {n_ch},
  "chapter_note": "约{target}字拆{n_ch}章（{n_ch}×{per}＝{target}）",
  "chapter_plan": [
    {{"number": 1, "title": "开篇入题标题", "focus": "谁在哪做了什么、结果如何", "beats": ["起", "转", "落"], "hook": "章末钩子（一句话或一个动作）", "approx_words": {per}}},
    {{"number": 2, "title": "加压标题", "focus": "冲突如何升级到具体场面", "beats": ["起", "转"], "hook": "章末钩子", "approx_words": {per}}},
    {{"number": 3, "title": "转折标题", "focus": "反转发生在哪一刻", "beats": ["起", "落"], "hook": "章末钩子", "approx_words": {per}}},
    {{"number": 4, "title": "收束标题", "focus": "如何闭环", "beats": ["冲突收口"], "hook": "收束，不留未完待续", "approx_words": {per}}}
  ],
  "paywall_hint": {{"chapter": 0, "rationale": "建议卡点（约六成至七成，非官方摘要）"}},
  "ending": "结局落点（必须闭环）",
  "tone": "调性",
  "target_words": {target},
  "fanqie_notes": ["自觉遵守的规范要点"]
}}"""


def short_story_draft_user(novel: dict, plan: dict) -> str:
    from app.fanqie_rules import DEFAULT_SHORT_TARGET, normalize_short_target, rules_for_prompt
    from app.quality import length_floor, target_words_per_chapter

    meta = novel["meta"]
    target = normalize_short_target(
        plan.get("target_words")
        or meta.get("target_words")
        or meta.get("words_per_chapter")
        or DEFAULT_SHORT_TARGET
    )
    chapter_plan = plan.get("chapter_plan") or []
    per = target_words_per_chapter(novel)
    floor = length_floor(per)
    return f"""按番茄短篇规范与规划，**分章写出**完整短篇正文（不是一章塞完全书）。
必须遵守：

{rules_for_prompt()}

硬性：
- 总字数约 {target}；严格按 chapter_plan 分章。
- **每一章 text 必须是可独立阅读的完整场景正文**，目标约 {per} 字，硬性下限 {floor} 字（=round(0.7×{per})）；禁止写成百来字大纲/摘要/说明。
- 用对话、动作、环境与人物反应把每章写满；不够 {floor} 字会被系统打回自动扩写。
- 第1章开篇100字内点题；第1章内交代人物关系与主矛盾。
- 简体中文、自然分段；禁止广告/外链/求票求收藏/作者有话说/未完待续。
- 每章 title 为不含「第X章」前缀的短标题（5–30字）；text 为该章纯正文（不要在 text 里再写章名，不要把细纲当正文）。
- 最后一章必须收束闭环。不要写作说明。

风格：{meta.get('style') or ''}
作者约束：{meta.get('user_guide') or '无'}
短篇规划：{json_inline(plan)}
章节计划：{json_inline(chapter_plan)}

输出 JSON：
{{
  "title": "书名",
  "chapters": [
    {{"number": 1, "title": "章标题", "text": "本章正文（≥{floor}字）", "word_estimate": 0}}
  ],
  "total_words": 0,
  "plan_next": ""
}}"""


def short_story_review_user(novel: dict, chapters: list[dict], plan: dict) -> str:
    from app.fanqie_rules import rules_for_prompt

    bodies = []
    for ch in chapters:
        bodies.append(
            f"### 第{ch.get('number')}章 {ch.get('title') or ''}\n"
            f"{ch.get('text') or ch.get('draft') or ''}"
        )
    return f"""你是番茄小说短篇审校。必须按下列规范硬性检查；任一硬伤则 pass=false。

{rules_for_prompt()}

重点检查：
1. 总字数是否落在目标附近；单章是否过短/过长（>1200 需警告或否决，视 profile）。
2. 开篇100字是否入题；第1章是否点出人物与主矛盾。
3. 是否完结闭环；有无「未完待续」式开放续集。
4. 标题是否 5–30 字、与内容相符。
5. 有无广告外链导流、求票、色情低俗、未成年伤害等安全问题。
6. 人物是否过多、节奏是否注水。
7. 付费卡点是否仅作规划提示、未写进正文求互动。

问题必须分级：
- severity="block"：硬伤。包括单章字数明显不足、缺章、未完待续、安全违规、
  人物/时间线/履历与设定矛盾、剧情断裂。只有这一类才允许 pass=false。
- severity="suggest"：可优化项。包括「略显拖沓」「可以更强」「建议加细节」这类
  主观润色意见。这类问题必须标 suggest，且不得因此把 pass 判成 false。
如果只有 suggest 级问题，pass 必须是 true。

短篇规划：{json_inline(plan)}
分章正文：
{chr(10).join(bodies)}

输出 JSON：
{{
  "pass": true,
  "issues": [{{"type": "结构/字数/标题/安全/节奏/收束/平台规范", "severity": "block", "detail": "", "suggestion": "", "chapter": 0}}],
  "fanqie_score": {{"hook": 0, "conflict": 0, "pacing": 0, "ending": 0, "safety": 0}},
  "checklist_notes": ["给作者的番茄上传提醒"]
}}"""


def json_inline(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def character_cards(novel: dict) -> list[dict]:
    return novel.get("memory", {}).get("characters") or []


def open_hooks(novel: dict) -> list[dict]:
    return [
        item
        for item in novel["memory"]["foreshadowing"]
        if item.get("status") != "closed"
    ]


def previous_text(novel: dict, number: int) -> str:
    prev = [ch for ch in novel["chapters"] if ch["number"] == number - 1]
    if not prev:
        return ""
    text = prev[0].get("text") or ""
    return text[-800:]


def previous_handoff(novel: dict, number: int) -> dict | None:
    prev = [ch for ch in novel["chapters"] if ch["number"] == number - 1]
    if not prev:
        return None
    handoff = prev[0].get("handoff")
    return handoff if isinstance(handoff, dict) else None

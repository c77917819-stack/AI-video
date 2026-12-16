"""端到端（剧本级）验证：独立短剧编剧 Agent → structured draft → 视频流水线提纯/集解析。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.agents.chat_agents import SHORT_DRAMA_SKILLS, mismatch_notice, resolve_chat_agent
from app.agents.roles import AgentRoster
from app.store import Store
from app.tools.kit import ToolKit


def _code_veteran_draft() -> dict:
    """《代码老兵》24 集短剧底稿（模拟 @短剧编剧 整理出的结构化项目底稿）。"""
    beats = [
        ("公司解散", "陈兵所在小公司突然解散，他收拾工位带走用了七年的键盘。", "公司没了，下个月房租还在", "他拿出手机，三个招聘 App 同时亮起"),
        ("三天白干", "朋友介绍的小公司让他先干五天，第五天老板说项目暂停。", "白干能不能要到钱", "他关掉聊天框，继续改自己的小程序"),
        ("几千份", "陈兵每天在三个 App 各投几百份简历，连续投了几个月。", "简历投出去没有回音", "手机弹出「已查看」，又暗屏"),
        ("面试个位数", "日历翻过三个月，几千份简历只换来几个面试电话。", "坚持投还是停下来", "唯一一个面试电话打进来，他愣了两秒才接"),
        ("卡学历", "技术面通过，HR 却说系统里学历过不了，递不上去。", "能力过线，学历被系统过滤", "陈兵问「本科 2029 年拿，到时候能重新走吗」，HR 沉默"),
        ("2029", "陈兵自嘲本科 2029 年才拿证，回到出租屋打开自己的教育小程序后台。", "自嘲背后还有没有底气", "后台跳出一条真实用户数据"),
        ("两个App", "前同事介绍一个小活，陈兵翻出自己上架的两个 AI 产品接单。", "没学历的人拿什么证明自己", "客户老板说「你比讲 PPT 的靠谱」"),
        ("AI客服", "陈兵在客户工厂三天跑通 AI 客服部署，老板当场加单。", "交付节点压在一个人身上", "手机上跳出 FDE 岗位面试邀约"),
        ("同事聚会", "前同事聚会，有人转行考公，有人唱衰前端，陈兵只顾夹菜。", "同路人各奔东西", "有人问「你投了多少」，陈兵说「没数，几千吧」"),
        ("不接话", "聚会散场，陈兵不接唱衰的话，回家翻出两年 AI 笔记。", "被时代甩下还是换条路走", "笔记本第一页写着「先跑通，再优化」"),
        ("特批", "FDE 面试，陈兵讲部队先保通再优化的经历，HR 申请学历特批。", "特批机会能不能抓住", "HR 问「你投了我们哪个城市」，陈兵说「三个城市都投了」"),
        ("第一次允许", "入职第一天，工位贴上十项技术栈清单，领导说「你不是有 AI 吗」。", "一个人要顶十项技术栈", "陈兵第一次在 Cursor 里点下 Accept"),
        ("八个栈", "陈兵一天在 Android、iOS、鸿蒙、H5、Python、Java、Go、Vue 之间来回切。", "AI 让活变多而不是变少", "右手食指反复点允许，左手一整天没碰键盘"),
        ("手生了", "深夜陈兵关掉 AI 想手写一段代码，写到一半卡住。", "离开 AI 还会不会写代码", "收藏夹几十个教程，没有一个看完"),
        ("产能翻三倍", "领导宣布 AI 产能翻三倍，每人同时跟三个项目，需求方按 AI 速度排期。", "被 AI 速度绑架的排期", "深夜修完 BUG，他打开招聘 App 看一眼又关掉"),
        ("65美元", "月底 Cursor 账单 65 美元，陈兵自费续费，文件夹里全是「AI 投资回报率」截图。", "提效收益归公司，工具成本归自己", "AI 复盘算出「净节省时间：-8 小时 36 分钟」"),
        ("BUG风暴", "上线前鸿蒙闪退、iOS 丢单、后台超时、Python 静默失败同时爆发。", "AI 生成的代码没人兜底", "同事甩锅「不是你用 AI 生成的吗」"),
        ("没点允许", "陈兵手指悬在允许上方第一次没点下去，关掉 AI 自己查日志。", "这次 BUG 该谁负责", "他定位到 AI 代码里的平台差异问题"),
        ("老周", "小饭馆里老周用吊车打比方：你得知道啥时候不能吊。", "审批员还是程序员", "老周说「我以前是写代码的，现在是 AI 审批员」"),
        ("重新学AI", "陈兵先手写核心逻辑和异常处理，再让 AI 补模板，键盘重新响起来。", "让 AI 写什么由谁决定", "他删掉 AI 生成的一段代码，自己重新敲"),
        ("摆数据", "陈兵摆出全 AI 修 17 个 BUG 花 5 天、半 AI 修 2 个花半天的数据。", "怎么向领导证明 AI 不是银弹", "陈兵问「Cursor 能报吗」，领导说「我问问」"),
        ("带新人", "陈兵带新人小许，删掉 AI 生成的代码亲手示范哪段必须自己写。", "新人该学工具还是学判断", "他说「你得知道哪段该自己写，才有资格点允许」"),
        ("老兵笔记", "陈兵写下老兵 AI 落地笔记，总结验收清单和平台差异。", "学废的比学会的还多", "笔记本最后一行写着「我是 AI 工头，不是擦屁股纸」"),
        ("换枪", "陈兵接到乡村企业 AI 助农项目，重新背起电脑出发。", "下一站能不能站住脚", "画外音：枪换了几代，兵还是兵"),
    ]
    episodes = []
    for i, (title, summary, conflict, hook) in enumerate(beats, start=1):
        episodes.append(
            {
                "index": i,
                "title": title,
                "summary": summary,
                "core_conflict": conflict,
                "hook": hook,
                "visual_anchor": (
                    "手指在键盘与鼠标之间切换" if i in {1, 12, 13, 18, 20, 24} else "出租屋/工位冷光"
                ),
                "key_props": (
                    ["键盘", "手机招聘 App"]
                    if i <= 4
                    else ["Cursor 界面", "十项技术栈清单"]
                    if i <= 16
                    else ["老兵 AI 落地笔记"]
                ),
                "core_actions": ["敲代码", "点允许", "合上电脑"] if i >= 11 else ["投简历", "接电话"],
            }
        )
    return {
        "title": "代码老兵",
        "project_type": "短剧",
        "format": "short_drama",
        "logline": "一个学历特批入职的退伍程序员，在 AI 把技术栈和 BUG 一起塞给他的职场里，学会当 AI 的工头而不是擦屁股纸。",
        "genre": "都市/职场",
        "tone": "轻喜剧+真实痛感",
        "episode_count": 24,
        "episode_sec": 120,
        "aspect": "9:16",
        "style": "live",
        "style_advice": "9:16 竖屏，真人写实，都市实景冷光，部队闪回用旧照片+画外音",
        "episodes": episodes,
        "characters": [
            {
                "name": "陈兵",
                "role": "主角",
                "gender": "男",
                "age_range": "30岁上下",
                "appearance": "寸头，脸偏瘦，眼下有熬夜的青黑，右手食指有鼠标茧",
                "clothing": "深灰连帽卫衣+旧牛仔裤，退伍后留下的军绿色帆布包",
                "personality": "话少、能扛事，嘴上只说「挺好」「行」「收到」",
                "voice_hint": "低沉略哑的青年男声，语速偏慢，句尾短促",
                "contrast": "七年老兵/7年前端，却要自费买工具给 AI 擦屁股",
            },
            {
                "name": "老周",
                "role": "前辈/导师",
                "gender": "男",
                "age_range": "40岁左右",
                "appearance": "微胖，头发稀疏，眼角疲惫但笑起来爽朗",
                "clothing": "洗得发白的格子衬衫，工牌常年挂脖子上",
                "personality": "通透、爱打比方，嘴硬心软",
                "voice_hint": "中低音大叔嗓，带点北方口音，语速慢",
                "contrast": "曾经写代码，现在自称 AI 审批科科员",
            },
            {
                "name": "林岚",
                "role": "HR",
                "gender": "女",
                "age_range": "30岁左右",
                "appearance": "利落短发，淡妆，眼神专业克制",
                "clothing": "白衬衫+黑色西装外套，银色工牌",
                "personality": "流程内尽力帮忙，但不越线",
                "voice_hint": "清亮冷静的女声，语速平稳",
                "contrast": "不是恶人，却亲手说出最冷的沉默",
            },
            {
                "name": "赵主管",
                "role": "领导",
                "gender": "男",
                "age_range": "35岁左右",
                "appearance": "戴黑框眼镜，略发福，走路带风",
                "clothing": "深蓝 Polo 衫，抱着 MacBook",
                "personality": "讲效率数字，不觉得 AI 成本该公司出",
                "voice_hint": "偏快的男中音，喜欢反问句",
                "contrast": "口头禅「你不是有 AI 吗」",
            },
            {
                "name": "小许",
                "role": "新人",
                "gender": "男",
                "age_range": "22岁左右",
                "appearance": "圆脸，戴黑框眼镜，背双肩包",
                "clothing": "浅蓝衬衫+运动鞋，胸前工牌歪着",
                "personality": "勤快、爱问该学哪个工具",
                "voice_hint": "明亮青涩的青年男声",
                "contrast": "像几年前的陈兵",
            },
        ],
        "locations": [
            {
                "name": "出租屋",
                "visual": "十平米单间，折叠桌、双显示器、墙上贴着旧部队合照",
                "lighting": "夜晚台灯暖光+屏幕冷光",
                "time_of_day": "深夜",
                "note": "陈兵投简历和写代码的主场景",
            },
            {
                "name": "公司工位",
                "visual": "开放式办公室，六台显示器同时打开，工位贴十项技术栈清单",
                "lighting": "顶部冷白灯",
                "time_of_day": "白天/加班到深夜",
                "note": "点允许循环、BUG 风暴",
            },
            {
                "name": "会议室",
                "visual": "白板写满 KPI，投影显示产能翻三倍",
                "lighting": "冷白灯+投影蓝光",
                "time_of_day": "上午",
                "note": "面试、汇报、领导施压",
            },
            {
                "name": "小饭馆",
                "visual": "街边苍蝇馆子，塑料桌布，墙上挂着手写菜单",
                "lighting": "暖黄白炽灯",
                "time_of_day": "傍晚",
                "note": "老周吊车比喻、交心戏",
            },
            {
                "name": "客户工厂",
                "visual": "老工厂车间，机器轰鸣，临时拉起的网线和笔记本",
                "lighting": "高窗自然光+机器指示灯",
                "time_of_day": "白天",
                "note": "FDE 部署 AI 客服、助农前史",
            },
            {
                "name": "部队训练场（闪回）",
                "visual": "尘土飞扬的训练场，旧照片质感，迷彩士兵列队",
                "lighting": "过曝日景+褪色",
                "time_of_day": "盛夏白天",
                "note": "先保通再优化、枪出问题责任是持枪人的",
            },
        ],
        "key_props": ["用了七年的机械键盘", "手机招聘 App", "Cursor Accept 按钮", "十项技术栈清单", "老兵 AI 落地笔记"],
        "visual_anchors": ["敲键盘的手", "点允许的手", "三个招聘 App 同时亮起", "凌晨一点打开又关掉的招聘 App"],
        "missing": [],
        "ready": True,
    }


class _FakeLLM:
    model = "fake-short-drama-model"

    def __init__(self, reply: str = "{}") -> None:
        self.reply = reply

    def chat(self, *args, **kwargs) -> str:  # pragma: no cover - not used after monkeypatch
        return self.reply


class ShortDramaAgentIntegrationTests(unittest.TestCase):
    def test_skill_mount_and_intent_boundaries(self):
        meta = resolve_chat_agent("short_drama")
        self.assertEqual(meta["id"], "short_drama")
        self.assertEqual(meta["create_format"], "short_drama")
        self.assertEqual(meta["create_label"], "根据对话创建短剧")
        self.assertEqual(tuple(meta["skills"]), SHORT_DRAMA_SKILLS)

        self.assertIn("番茄短篇", mismatch_notice("short_drama", "帮我写一篇短篇小说"))
        self.assertEqual(mismatch_notice("short_drama", "帮我做短剧"), "")
        self.assertIn("短剧编剧", mismatch_notice("short_story", "帮我写个短剧"))

    def test_short_drama_chat_system_mounts_only_short_drama_skills(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            roster = AgentRoster(lambda role="write": _FakeLLM(), ToolKit(store))
            system, used = roster.ideation._chat_system("@短剧编剧 帮我做《代码老兵》", agent="short_drama")
            self.assertEqual(tuple(used), SHORT_DRAMA_SKILLS)
            for name in SHORT_DRAMA_SKILLS:
                self.assertIn(name, system)
            self.assertNotIn("ideation.md", used)
            self.assertIn("结构化项目底稿", system)

    def test_code_veteran_short_drama_to_video_pipeline(self):
        from app.video.crew import _novel_brief_for_outline
        from app.video.pipeline import VideoPipeline

        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            chat = store.new_chat()
            store.save_chat(
                {
                    **chat,
                    "messages": [
                        {
                            "role": "user",
                            "content": "@短剧编剧 用《代码老兵》总纲做 24 集竖屏真人短剧，每集 120 秒。",
                        }
                    ],
                }
            )
            roster = AgentRoster(lambda role="write": _FakeLLM(), ToolKit(store))
            draft = _code_veteran_draft()
            roster.short_drama.ask_json = lambda *a, **k: draft  # type: ignore[method-assign]

            novel = roster.short_drama.create_novel_from_chat(chat["id"])
            self.assertEqual(novel["meta"]["format"], "short_drama")
            self.assertEqual(novel["meta"]["project_type"], "short_drama")
            self.assertEqual(novel["short_drama"]["episode_count"], 24)
            self.assertEqual(len(novel["short_drama"]["episodes"]), 24)
            self.assertEqual(len(novel["short_drama"]["characters"]), 5)
            self.assertEqual(len(novel["short_drama"]["locations"]), 6)
            self.assertEqual(novel["meta"]["aspect"], "9:16")
            self.assertEqual(novel["meta"]["style_label"], "真人")
            self.assertEqual(len(novel["chapters"]), 24)
            self.assertTrue(novel["story_bible"]["characters"])
            self.assertTrue(novel["story_bible"]["scenes"])

            video = VideoPipeline(store, llm_factory=lambda role: _FakeLLM())
            proj = video.create_or_open(novel["id"])
            self.assertEqual(proj["type"], "short_drama")
            self.assertEqual(proj["episode_count"], 24)
            self.assertEqual(proj["episode_sec"], 120)
            self.assertEqual(proj["phase"], "purify")
            self.assertEqual(proj["render"]["video_kind"], "short_drama")
            self.assertEqual(proj["render"]["aspect"], "9:16")
            self.assertTrue(proj["novel_analysis"]["done"])

            st = video.status(novel["id"])
            self.assertTrue(st["exists"])
            self.assertTrue(st["eligible"])
            self.assertEqual(st["workflow"]["stage"], "purify")

            # 提纯：保存规划并锁定 → 进入集解析阶段
            proj = video.update_plan(novel["id"], episode_count=24, episode_sec=120)
            self.assertTrue(proj.get("episode_count_locked"))
            st2 = video.status(novel["id"])
            self.assertEqual(st2["workflow"]["stage"], "episode_parse")

            # 集解析必须能读到短剧编剧底稿（角色/场景/分集/画幅风格）
            brief = _novel_brief_for_outline(store.load_novel(novel["id"]))
            self.assertIn("短剧编剧底稿", brief)
            self.assertIn("陈兵", brief)
            self.assertIn("出租屋", brief)
            self.assertIn("短剧编剧底稿", brief)

            # 用与底稿一致的解析结果验证 parse_episodes 落盘（不依赖本地 GPU 模型）
            import app.video.crew as crew_mod

            outline_eps = [
                {
                    "index": e["index"],
                    "title": e["title"],
                    "summary": e["summary"],
                    "core_conflict": e["core_conflict"],
                    "hook": e["hook"],
                    "visual_anchor": e.get("visual_anchor", ""),
                    "key_props": e.get("key_props", []),
                    "core_actions": e.get("core_actions", []),
                    "target_sec": 120,
                    "chapters": [e["index"]],
                }
                for e in draft["episodes"]
            ]
            fake_parsed = {
                "episode_outline": {
                    "done": True,
                    "llm_used": True,
                    "episode_count": 24,
                    "episode_sec": 120,
                    "logline": draft["logline"],
                    "style_brief": draft["style_advice"],
                    "episodes": outline_eps,
                },
                "episode_plan": {
                    "episode_count": 24,
                    "episode_sec": 120,
                    "clip_sec": 6,
                    "clips_per_episode": 20,
                },
                "episode_ledger": [
                    {
                        "index": e["index"],
                        "title": e["title"],
                        "goal": e["core_conflict"],
                        "hook": e["hook"],
                        "chapters": [e["index"]],
                        "target_sec": 120,
                        "summary": e["summary"],
                    }
                    for e in draft["episodes"]
                ],
                "characters": draft["characters"],
                "locations": draft["locations"],
                "scenes": [],
                "logline": draft["logline"],
                "style_brief": draft["style_advice"],
                "episode_count": 24,
                "episode_sec": 120,
                "purify_steps": {
                    "outline": True,
                    "assets_from_outline": True,
                    "source_text_split": True,
                    "outline_llm": True,
                    "assets_llm": True,
                },
                "payoff": "换枪",
            }
            orig_parse = crew_mod.run_episode_parse_steps
            orig_require = video._require_local_model
            crew_mod.run_episode_parse_steps = lambda *a, **k: fake_parsed  # type: ignore[assignment]
            video._require_local_model = lambda: None  # type: ignore[method-assign]
            try:
                res = video.parse_episodes(novel["id"])
            finally:
                crew_mod.run_episode_parse_steps = orig_parse  # type: ignore[assignment]
                video._require_local_model = orig_require  # type: ignore[method-assign]

            self.assertTrue(res["ok"])
            self.assertTrue(res["awaiting_setting_confirm"])
            self.assertEqual(len(res["episode_outline"]["episodes"]), 24)
            proj2 = video.load_project_public(novel["id"])
            self.assertEqual(proj2["phase"], "episode_parse_review")
            self.assertEqual(proj2["status"], "awaiting_setting_confirm")
            self.assertTrue(proj2["episode_outline"]["done"])
            self.assertEqual(len(proj2["episodes"]), 24)
            stored = json.loads((Path(tmp) / "novels" / novel["id"] / "novel.json").read_text("utf-8"))
            self.assertEqual(stored["meta"]["format"], "short_drama")

    def test_short_story_path_not_converted(self):
        """原有番茄短篇路径不被改成短剧。"""
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            chat = store.new_chat()
            store.save_chat(
                {
                    **chat,
                    "messages": [{"role": "user", "content": "@番茄短篇 写个都市逆袭短篇"}],
                }
            )
            roster = AgentRoster(lambda role="write": _FakeLLM(), ToolKit(store))
            roster.ideation.ask_json = lambda *a, **k: {  # type: ignore[method-assign]
                "title": "逆袭短篇",
                "topic": "都市逆袭",
                "genre": "都市",
                "style": "番茄短篇",
                "words_per_chapter": 1000,
                "chapter_count": 10,
            }
            novel = roster.ideation.create_novel_from_chat(chat["id"], format="short_story")
            self.assertEqual(novel["meta"]["format"], "short_story")
            self.assertNotIn("type", novel["meta"])
            self.assertFalse((Path(tmp) / "novels" / novel["id"] / "video" / "project.json").exists())


if __name__ == "__main__":
    unittest.main()

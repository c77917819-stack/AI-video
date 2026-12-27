"""200-audience simulation + post-review targeted rewrite helpers (text bypass).

This module never touches image/video models or GPU memory: it only reads project
text state, calls the local text LLM (via ``llm_factory``) in small batches, and
builds deterministic data structures. Pipeline code owns persistence + gates.

Hierarchy:
    audience_director (1)
      -> group leaders (10)
        -> audience personas (200 = 10 x 20)

Three project types stay strictly separated:
    short_drama  -> review by episode / scene / shot (requires scene script fields)
    short_story  -> review by chapter / outline
    serial       -> review by chapter / outline
"""

from __future__ import annotations

import copy
import difflib
import hashlib
import json
import random
import re
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app.formats import (
    FORMAT_SERIAL,
    FORMAT_SHORT_DRAMA,
    FORMAT_SHORT_STORY,
    format_label,
    normalize_format,
)

AUDIENCE_TOTAL = 200
GROUP_COUNT = 10
GROUP_SIZE = 20
DEFAULT_SEED = 20261217
PROFILE_VERSION = 1
MIN_RECHECK_SAMPLE = 20
MAX_RECHECK_SAMPLE = 50
DEFAULT_RECHECK_SAMPLE = 40
MAX_AUTO_ITERATIONS = 2

THINK_BAN = "禁止输出 <think> 或思考过程；只输出一个 JSON 对象，不要 Markdown 代码块。"


# ── 10 groups covering distinct circles ─────────────────────────────────────


def _g(
    gid: str,
    name: str,
    segment: str,
    *,
    age_band: str,
    age_choices: list[int],
    gender_choices: list[tuple[str, int]],
    city_choices: list[tuple[str, int]],
    occupations: list[str],
    scenes: list[str],
    genres: list[str],
    likes: list[str],
    dislikes: list[str],
    tolerances: list[tuple[int, str]],
    pays: list[tuple[int, str]],
    comments: list[tuple[int, str]],
) -> dict[str, Any]:
    return {
        "id": gid,
        "name": name,
        "segment": segment,
        "age_band": age_band,
        "age_choices": age_choices,
        "gender_choices": gender_choices,
        "city_choices": city_choices,
        "occupations": occupations,
        "scenes": scenes,
        "genres": genres,
        "likes": likes,
        "dislikes": dislikes,
        "tolerances": tolerances,
        "pays": pays,
        "comments": comments,
    }


GROUPS: list[dict[str, Any]] = [
    _g(
        "G01",
        "男频·爽文核心",
        "男频 / 下沉 / 强爽点",
        age_band="18-30",
        age_choices=[18, 20, 22, 24, 26, 28, 30],
        gender_choices=[("男", 9), ("女", 1)],
        city_choices=[("三线", 4), ("四线", 4), ("二线", 2)],
        occupations=["外卖员", "快递员", "汽修工", "销售", "小店主", "保安", "工厂技术员", "自由职业"],
        scenes=["通勤地铁刷手机", "下班躺床上连刷", "午休吃饭看两集", "睡前刷到停不下来"],
        genres=["都市逆袭", "战神赘婿", "神豪打脸", "草根崛起", "热血兄弟"],
        likes=["三集内打脸", "当场反转", "身份揭晓", "主角不吃亏", "强冲突开场"],
        dislikes=["憋屈超过两集", "说教", "窝囊废男主", "反派废话多", "苦情拖沓"],
        tolerances=[
            (3, "低：2集无爽点立即划走"),
            (5, "中低：有冲突可看3集"),
            (7, "中：爽点够密能追"),
        ],
        pays=[(3, "低：基本不付费"), (6, "中：爽点密集才考虑")],
        comments=[
            (8, "高：爱在评论区吐槽毒点"),
            (5, "中：偶尔留一句"),
        ],
    ),
    _g(
        "G02",
        "男频·职场都市白领",
        "男频 / 一二线 / 职场逻辑",
        age_band="25-40",
        age_choices=[25, 27, 29, 31, 34, 37, 40],
        gender_choices=[("男", 8), ("女", 2)],
        city_choices=[("一线", 5), ("新一线", 3), ("二线", 2)],
        occupations=["互联网产品经理", "程序员", "咨询顾问", "金融分析师", "律所助理", "创业公司合伙人", "国企职员"],
        scenes=["上下班地铁", "午休工位", "出差酒店", "周末咖啡店"],
        genres=["都市职场", "商战", "悬疑刑侦", "轻科幻", "现实向爽剧"],
        likes=["职场细节真实", "台词有信息量", "反转有铺垫", "智商在线"],
        dislikes=["降智反派", "职场过家家", "逻辑硬伤", "浮夸炫富", "注水台词"],
        tolerances=[
            (4, "中低：逻辑崩了立刻弃"),
            (6, "中：前两集慢热可接受"),
            (8, "高：愿意给铺垫耐心"),
        ],
        pays=[(4, "低：免费可看"), (7, "中高：质量够好愿付费")],
        comments=[
            (7, "高：爱抓逻辑漏洞"),
            (4, "中：偶尔吐槽"),
        ],
    ),
    _g(
        "G03",
        "男频·悬疑科幻硬核",
        "男频 / 学生白领 / 设定控",
        age_band="18-35",
        age_choices=[18, 20, 23, 26, 29, 32, 35],
        gender_choices=[("男", 8), ("女", 2)],
        city_choices=[("一线", 3), ("新一线", 4), ("二线", 3)],
        occupations=["大学生", "研究生", "游戏策划", "工程师", "科研助理", "科幻编辑", "数据分析师"],
        scenes=["宿舍熬夜看剧", "B站/弹幕网站刷切片", "周末连刷", "通勤耳机看剧"],
        genres=["悬疑推理", "科幻", "无限流", "规则怪谈", "犯罪心理"],
        likes=["设定自洽", "线索可回看", "高概念钩子", "氛围感", "智斗"],
        dislikes=["伪悬疑", "强行降智", "挖坑不填", "设定前后矛盾", "廉价惊吓"],
        tolerances=[
            (5, "中：要持续给信息增量"),
            (8, "高：慢热但设定好会追"),
        ],
        pays=[(5, "中：好设定愿开会员"), (8, "高：为口碑内容付费")],
        comments=[
            (8, "高：爱在弹幕做长解析"),
            (5, "中：会指出设定漏洞"),
        ],
    ),
    _g(
        "G04",
        "女频·甜宠情感核心",
        "女频 / 下沉二三线 / 情绪价值",
        age_band="18-30",
        age_choices=[18, 20, 22, 24, 26, 28, 30],
        gender_choices=[("女", 10)],
        city_choices=[("三线", 4), ("四线", 3), ("二线", 3)],
        occupations=["客服", "幼师", "美容师", "行政文员", "服装店店员", "护士", "自由职业"],
        scenes=["通勤路上看两集", "下班追剧解压", "闺蜜一起刷", "睡前刷甜宠切片"],
        genres=["甜宠", "霸总", "先婚后爱", "真假千金", "都市情感"],
        likes=["CP感强", "男主偏爱明确", "情绪拉扯", "名场面台词", "糖点密集"],
        dislikes=["女主受气不还手", "渣男反复纠缠", "误会拖太久", "油腻男主", "玻璃渣太多"],
        tolerances=[
            (3, "低：受气超过一集就弃"),
            (5, "中低：糖点够多能忍"),
            (7, "中：虐后要马上给糖"),
        ],
        pays=[(4, "低：看免费切片为主"), (7, "中高：上头愿付费解锁")],
        comments=[
            (9, "极高：爱嗑CP和发弹幕"),
            (6, "高：会在评论区催更"),
        ],
    ),
    _g(
        "G05",
        "女频·大女主职场",
        "女频 / 一二线白领 / 独立成长",
        age_band="24-40",
        age_choices=[24, 26, 28, 31, 34, 37, 40],
        gender_choices=[("女", 9), ("男", 1)],
        city_choices=[("一线", 4), ("新一线", 4), ("二线", 2)],
        occupations=["市场经理", "设计师", "律师", "创业者", "HR", "品牌公关", "医生"],
        scenes=["午休追剧", "下班地铁", "周末宅家连刷", "健身房跑步机"],
        genres=["大女主", "都市职场", "女性成长", "复仇逆袭", "律政"],
        likes=["女主搞事业", "反套路", "台词利落", "女性互助", "智商在线"],
        dislikes=["恋爱脑", "雌竞", "男主拯救一切", "说教爹味", "工具人女配"],
        tolerances=[
            (4, "中低：人设崩立刻弃"),
            (6, "中：接受慢热但不能降智"),
            (8, "高：人设立住就追"),
        ],
        pays=[(4, "低：挑平台看免费"), (7, "中高：好剧愿开会员")],
        comments=[
            (8, "高：爱讨论人设和三观"),
            (5, "中：偶尔转发金句"),
        ],
    ),
    _g(
        "G06",
        "女频·家庭伦理",
        "女频 / 下沉 / 家庭共鸣",
        age_band="30-55",
        age_choices=[30, 34, 38, 42, 46, 50, 55],
        gender_choices=[("女", 9), ("男", 1)],
        city_choices=[("三线", 4), ("四线", 4), ("二线", 2)],
        occupations=["家庭主妇", "个体户", "超市店长", "小学教师", "会计", "保洁主管", "退休职工"],
        scenes=["做饭时外放看剧", "接孩子等放学", "和邻居一起刷短视频", "晚上收拾完看两集"],
        genres=["家庭伦理", "婆媳", "婚姻真相", "亲情虐恋", "年代情感"],
        likes=["家长里短真实", "强冲突", "善恶有报", "催泪共鸣", "结局解气"],
        dislikes=["三观不正", "出轨洗白", "窝囊不反抗", "节奏太慢", "台词绕"],
        tolerances=[
            (3, "低：三观不合立刻划走"),
            (5, "中低：要当场解气"),
            (7, "中：可接受先苦后甜"),
        ],
        pays=[(3, "低：很少付费"), (6, "中：解气才付费")],
        comments=[
            (8, "高：爱在评论区评理"),
            (6, "中高：会分享给家人"),
        ],
    ),
    _g(
        "G07",
        "学生党·校园二次元",
        "学生 / 年轻网感 / 梗文化",
        age_band="14-24",
        age_choices=[14, 16, 18, 20, 22, 24],
        gender_choices=[("男", 5), ("女", 5)],
        city_choices=[("三线", 3), ("二线", 3), ("一线", 2), ("四线", 2)],
        occupations=["初中生", "高中生", "大学生", "职校学生", "实习助理"],
        scenes=["课间和同学一起看", "放学公交车上", "宿舍熄灯前刷手机", "周末打游戏间隙"],
        genres=["校园", "青春", "二次元", "轻喜剧", "奇幻冒险", "穿书"],
        likes=["有梗", "节奏快", "名场面", "颜值高", "反套路"],
        dislikes=["老气说教", "尴尬台词", "慢节奏", "土味", "强行煽情"],
        tolerances=[
            (2, "极低：30秒不抓人就划走"),
            (4, "低：必须有梗或钩子"),
            (6, "中：设定有趣会追"),
        ],
        pays=[(2, "极低：免费内容为主"), (5, "中低：偶尔为爱发电")],
        comments=[
            (9, "极高：弹幕/评论区玩梗"),
            (6, "高：会截名场面二创"),
        ],
    ),
    _g(
        "G08",
        "下沉·银发家庭",
        "银发 / 三四线 / 通俗强冲突",
        age_band="45-65",
        age_choices=[45, 50, 55, 58, 62, 65],
        gender_choices=[("男", 4), ("女", 6)],
        city_choices=[("四线", 5), ("三线", 4), ("二线", 1)],
        occupations=["退休职工", "务农", "小卖部店主", "保安", "环卫工", "带孙辈长辈"],
        scenes=["电视投屏看", "手机外放看短剧", "公园长椅刷视频", "家里和儿女一起看"],
        genres=["家庭伦理", "年代剧", "苦情逆袭", "乡土", "抗战传奇"],
        likes=["剧情直白", "好人好报", "坏人遭报应", "台词听得清", "冲突明确"],
        dislikes=["剪辑太快", "时间线乱跳", "网络烂梗", "三观不正", "字幕太小"],
        tolerances=[
            (3, "低：看不懂就换台"),
            (5, "中低：要善恶分明"),
            (7, "中：认准一部会追完"),
        ],
        pays=[(2, "极低：免费为主"), (4, "低：极少付费")],
        comments=[
            (7, "高：爱在家庭群转发"),
            (5, "中：偶尔评论骂坏人"),
        ],
    ),
    _g(
        "G09",
        "一线白领·品质剧",
        "一线白领 / 质感与表演",
        age_band="25-40",
        age_choices=[25, 28, 31, 34, 37, 40],
        gender_choices=[("男", 5), ("女", 5)],
        city_choices=[("一线", 7), ("新一线", 3)],
        occupations=["金融从业者", "设计总监", "媒体编辑", "产品负责人", "高校教师", "自由撰稿人"],
        scenes=["投屏客厅看", "周末咖啡馆", "差旅飞机上", "睡前平板看"],
        genres=["品质短剧", "悬疑", "都市现实", "年代质感", "黑色幽默"],
        likes=["电影感", "表演自然", "台词克制", "镜头语言", "逻辑严谨", "美术细节"],
        dislikes=["土味审美", "表演浮夸", "浮夸滤镜", "逻辑降智", "配音出戏"],
        tolerances=[
            (4, "中低：质感差会直接关"),
            (6, "中：可接受慢热"),
            (8, "高：好作品愿意安利"),
        ],
        pays=[(5, "中：为品质愿开会员"), (8, "高：为口碑内容付费")],
        comments=[
            (7, "高：爱写长评/打分"),
            (4, "中：偶尔推荐给朋友"),
        ],
    ),
    _g(
        "G10",
        "资深短剧/网文老饕",
        "老饕 / 全网 / 反套路测试",
        age_band="20-45",
        age_choices=[20, 24, 28, 32, 36, 40, 45],
        gender_choices=[("男", 5), ("女", 5)],
        city_choices=[("一线", 3), ("新一线", 3), ("二线", 2), ("三线", 2)],
        occupations=["短剧编剧", "网文作者", "影视剪辑", "内容运营", "自由职业", "重度剧迷"],
        scenes=["刷切片测评", "连刷同题材多部", "写评论/做吐槽视频", "研究爆款结构"],
        genres=["短剧全品类", "爽文", "悬疑", "女性向", "男频逆袭", "反套路"],
        likes=["反套路", "爽点密度", "钩子精准", "人设立体", "伏笔回收", "每集有钩子"],
        dislikes=["套路撞车", "注水", "毒点", "人设崩", "逻辑漏洞", "烂尾"],
        tolerances=[
            (3, "低：3秒内判断套路"),
            (5, "中低：套路新才继续"),
            (8, "高：好本子会反复研究"),
        ],
        pays=[(4, "低：白嫖测评为主"), (7, "中高：好剧愿付费")],
        comments=[
            (9, "极高：爱做切片吐槽/拆解"),
            (7, "高：会写长评拆结构"),
        ],
    ),
]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _weighted(rng: random.Random, choices: list[tuple[Any, int]]) -> Any:
    total = sum(max(0, int(w)) for _, w in choices)
    if total <= 0:
        return choices[0][0]
    pick = rng.uniform(0, total)
    cur = 0.0
    for val, w in choices:
        cur += max(0, int(w))
        if pick <= cur:
            return val
    return choices[-1][0]


def generate_profiles(seed: int = DEFAULT_SEED) -> dict[str, Any]:
    """Deterministically generate 200 reproducible personas (10 groups x 20)."""
    seed = int(seed)
    rng = random.Random(seed)
    profiles: list[dict[str, Any]] = []
    group_meta: list[dict[str, Any]] = []
    idx = 0
    for grp in GROUPS:
        members: list[dict[str, Any]] = []
        for _ in range(GROUP_SIZE):
            idx += 1
            aid = f"A{idx:03d}"
            age = rng.choice(grp["age_choices"])
            gender = _weighted(rng, grp["gender_choices"])
            city_tier = _weighted(rng, grp["city_choices"])
            occupation = rng.choice(grp["occupations"])
            viewing_scene = rng.choice(grp["scenes"])
            pref_n = rng.choice([2, 2, 3])
            genre_prefs = rng.sample(grp["genres"], k=min(pref_n, len(grp["genres"])))
            likes = rng.sample(grp["likes"], k=min(rng.choice([2, 3]), len(grp["likes"])))
            dislikes = rng.sample(grp["dislikes"], k=min(rng.choice([2, 3]), len(grp["dislikes"])))
            tol_score, tolerance = rng.choice(grp["tolerances"])
            pay_score, pay_willingness = rng.choice(grp["pays"])
            comment_score, comment_tendency = rng.choice(grp["comments"])
            # small persona-specific jitter (deterministic, still reproducible)
            tol_score = max(1, min(10, tol_score + rng.choice([-1, 0, 0, 1])))
            pay_score = max(1, min(10, pay_score + rng.choice([-1, 0, 0, 1])))
            comment_score = max(1, min(10, comment_score + rng.choice([-1, 0, 0, 1])))
            persona = {
                "id": aid,
                "group_id": grp["id"],
                "group_name": grp["name"],
                "age": int(age),
                "age_range": grp["age_band"],
                "gender": gender,
                "city_tier": city_tier,
                "occupation": occupation,
                "viewing_scene": viewing_scene,
                "genre_prefs": genre_prefs,
                "likes": likes,
                "dislikes": dislikes,
                "tolerance": tolerance,
                "tolerance_score": tol_score,
                "pay_willingness": pay_willingness,
                "pay_score": pay_score,
                "comment_tendency": comment_tendency,
                "comment_score": comment_score,
                "persona": (
                    f"{age}岁{gender}性·{city_tier}{occupation}，常在「{viewing_scene}」，"
                    f"偏好{'/'.join(genre_prefs)}；爽点：{'、'.join(likes)}；毒点：{'、'.join(dislikes)}。"
                ),
            }
            members.append(persona)
            profiles.append(persona)
        group_meta.append(
            {
                "id": grp["id"],
                "name": grp["name"],
                "segment": grp["segment"],
                "age_band": grp["age_band"],
                "size": GROUP_SIZE,
                "persona_ids": [m["id"] for m in members],
            }
        )
    return {
        "version": PROFILE_VERSION,
        "seed": seed,
        "count": len(profiles),
        "generated_at": _now_iso(),
        "groups": group_meta,
        "profiles": profiles,
    }


def ensure_profiles(audience_dir: Path, *, seed: int | None = None, force: bool = False) -> dict[str, Any]:
    """Load persisted profiles if seed matches; otherwise regenerate and persist."""
    audience_dir = Path(audience_dir)
    audience_dir.mkdir(parents=True, exist_ok=True)
    path = audience_dir / "profiles.json"
    want_seed = int(seed) if seed is not None else DEFAULT_SEED
    if not force and path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if (
                int(data.get("seed") or -1) == want_seed
                and len(data.get("profiles") or []) == AUDIENCE_TOTAL
                and len(data.get("groups") or []) == GROUP_COUNT
            ):
                data["path"] = str(path)
                return data
        except Exception:
            pass
    data = generate_profiles(want_seed)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    data["path"] = str(path)
    return data


def profiles_summary(data: dict[str, Any]) -> dict[str, Any]:
    return {
        "seed": data.get("seed"),
        "count": len(data.get("profiles") or []),
        "version": data.get("version"),
        "generated_at": data.get("generated_at"),
        "path": data.get("path") or "",
        "groups": data.get("groups") or [],
    }


def group_profiles(data: dict[str, Any], groups: list[str] | None = None) -> dict[str, list[dict[str, Any]]]:
    wanted = {str(g).strip() for g in (groups or []) if str(g).strip()}
    out: dict[str, list[dict[str, Any]]] = {}
    for prof in data.get("profiles") or []:
        gid = str(prof.get("group_id") or "")
        if wanted and gid not in wanted:
            continue
        out.setdefault(gid, []).append(prof)
    return out


def sample_group_profiles(
    data: dict[str, Any],
    sample_n: int = DEFAULT_RECHECK_SAMPLE,
    *,
    seed: int | None = None,
    groups: list[str] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Stratified deterministic sample across the 10 groups (20-50 profiles)."""
    sample_n = max(MIN_RECHECK_SAMPLE, min(MAX_RECHECK_SAMPLE, int(sample_n or DEFAULT_RECHECK_SAMPLE)))
    all_by_group = group_profiles(data, groups)
    gids = [g["id"] for g in GROUPS if g["id"] in all_by_group]
    if not gids:
        return {}
    base = sample_n // len(gids)
    rem = sample_n - base * len(gids)
    seed_val = int(seed if seed is not None else data.get("seed") or DEFAULT_SEED)
    out: dict[str, list[dict[str, Any]]] = {}
    for i, gid in enumerate(gids):
        need = max(1, base + (1 if i < rem else 0))
        members = list(all_by_group.get(gid) or [])
        rng = random.Random(f"{seed_val}:recheck:{gid}")
        rng.shuffle(members)
        out[gid] = members[: min(need, len(members))]
    return out


# ── Manifest building: strict separation of three project types ────────────


def _excerpt(text: Any, limit: int) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(s) <= limit:
        return s
    return s[:limit] + "…"


def _scene_inventory(novel: dict[str, Any], proj: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(name: str, scene_id: str, **kw: Any) -> None:
        nm = str(name or "").strip()
        if not nm:
            return
        key = nm.lower()
        if key in seen:
            return
        seen.add(key)
        out.append(
            {
                "name": nm,
                "scene_id": str(scene_id or ""),
                "bg_key": str(kw.get("bg_key") or ""),
                "lighting": str(kw.get("lighting") or ""),
                "time_of_day": str(kw.get("time_of_day") or ""),
                "visual": _excerpt(kw.get("visual") or kw.get("prompt_en") or "", 220),
                "has_ref": bool(kw.get("has_ref")),
            }
        )

    bible = novel.get("story_bible") or {}
    for sc in bible.get("scenes") or []:
        if isinstance(sc, dict):
            add(
                sc.get("name") or "",
                sc.get("scene_id") or "",
                bg_key=sc.get("bg_key") or "",
                lighting=sc.get("lighting") or "",
                time_of_day=sc.get("time_of_day") or "",
                visual=sc.get("visual_cn") or sc.get("visual") or sc.get("visual_en") or "",
                has_ref=bool(sc.get("ref_images") or []),
            )
    locks_locs = (proj.get("locks") or {}).get("locations") or []
    for loc in locks_locs:
        if isinstance(loc, dict):
            add(
                loc.get("name") or "",
                loc.get("scene_id") or loc.get("scene_key") or loc.get("id") or "",
                bg_key=loc.get("bg_key") or "",
                lighting=loc.get("lighting") or "",
                time_of_day=loc.get("time_of_day") or "",
                visual=loc.get("prompt_en") or loc.get("visual") or "",
                has_ref=bool(loc.get("ref_images") or []),
            )
    purify = proj.get("purify") or {}
    for loc in purify.get("locations") or purify.get("scenes") or []:
        if isinstance(loc, dict):
            add(
                loc.get("name") or loc.get("location") or "",
                loc.get("scene_id") or loc.get("id") or "",
                bg_key=loc.get("bg_key") or "",
                lighting=loc.get("lighting") or "",
                time_of_day=loc.get("time_of_day") or "",
                visual=loc.get("note") or loc.get("visual") or "",
            )
    return out


def _find_inventory_scene(inv: list[dict[str, Any]], location: str) -> dict[str, Any]:
    loc = str(location or "").strip()
    if not loc:
        return {}
    for row in inv:
        if row.get("name") == loc or loc in row.get("name", "") or row.get("name", "") in loc:
            return row
    return {}


def _downstream_summary(proj: dict[str, Any], ep: int | None = None) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for e in proj.get("episodes") or []:
        if not isinstance(e, dict):
            continue
        ei = int(e.get("index") or 0)
        if ep is not None and ei != int(ep):
            continue
        clips = [c for c in (e.get("clips") or []) if isinstance(c, dict)]
        statuses: dict[str, int] = {}
        for c in clips:
            st = str(c.get("status") or "—")
            statuses[st] = statuses.get(st, 0) + 1
        rows.append(
            {
                "episode": ei,
                "clips": len(clips),
                "storyboard_ready": sum(1 for c in clips if (c.get("assets") or {}).get("storyboard")),
                "tts_ready": sum(1 for c in clips if (c.get("assets") or {}).get("tts")),
                "clip_ready": sum(1 for c in clips if (c.get("assets") or {}).get("clip")),
                "stale_clips": sum(1 for c in clips if c.get("stale")),
                "assemble": str(e.get("assemble") or ""),
                "status": str(e.get("status") or ""),
                "clip_statuses": statuses,
            }
        )
    return {"episodes": rows}


def _positioning(novel: dict[str, Any], proj: dict[str, Any], fmt: str) -> dict[str, Any]:
    meta = dict(novel.get("meta") or {})
    sd = novel.get("short_drama") or {}
    rend = proj.get("render") or {}
    pos: dict[str, Any] = {
        "project_type": fmt,
        "project_type_label": format_label(fmt),
        "title": meta.get("title") or sd.get("title") or proj.get("title") or "",
        "genre": meta.get("genre") or sd.get("genre") or "",
        "topic": meta.get("topic") or "",
        "logline": meta.get("logline") or sd.get("logline") or "",
        "synopsis": _excerpt(meta.get("synopsis") or sd.get("logline") or "", 600),
        "style": meta.get("style_advice") or meta.get("style") or rend.get("style") or sd.get("style_label") or "",
        "platform_or_audience": meta.get("target_audience") or meta.get("positioning") or "",
    }
    if fmt == FORMAT_SHORT_DRAMA:
        ep_n = int(sd.get("episode_count") or proj.get("episode_count") or proj.get("episode_count_target") or 1)
        ep_sec = int(sd.get("episode_sec") or proj.get("episode_sec") or 120)
        pos.update(
            {
                "episode_count": ep_n,
                "episode_sec": ep_sec,
                "aspect": sd.get("aspect") or rend.get("aspect") or proj.get("aspect") or "9:16",
                "visual_style": sd.get("style") or rend.get("style") or "live",
                "style_label": sd.get("style_label") or rend.get("style_label") or "",
            }
        )
    else:
        pos.update(
            {
                "target_words": meta.get("target_words") or 0,
                "target_chapters": meta.get("target_chapters") or meta.get("book_chapters") or 0,
                "words_per_chapter": meta.get("words_per_chapter") or 0,
            }
        )
    return pos


def _shot_entry(sh: dict[str, Any], scene_id: str, scene_no: int, idx: int) -> dict[str, Any]:
    shot_id = str(sh.get("shot_id") or sh.get("beat_id") or sh.get("id") or f"{scene_id}_{idx:02d}")
    cont = sh.get("continuity") if isinstance(sh.get("continuity"), dict) else {}
    return {
        "shot_id": shot_id,
        "shot_no": int(sh.get("shot_no") or idx),
        "target_sec": sh.get("target_sec"),
        "framing": str(sh.get("framing") or "中景"),
        "performance_type": str(sh.get("performance_type") or ""),
        "scene_need": str(sh.get("scene_need") or ""),
        "shot_size": str(sh.get("shot_size") or ""),
        "dialogue_mode": str(sh.get("dialogue_mode") or ""),
        "audio_policy": str(sh.get("audio_policy") or ""),
        "cast": list(sh.get("cast") or []),
        "speakers": list(sh.get("speakers") or []),
        "listeners": list(sh.get("listeners") or []),
        "dialogue": _excerpt(sh.get("dialogue") or "", 260),
        "voiceover_text": _excerpt(sh.get("voiceover_text") or "", 200),
        "visual": _excerpt(sh.get("visual") or sh.get("action") or "", 360),
        "action_desc_en": _excerpt(sh.get("action_desc_en") or "", 420),
        "body_motion_en": _excerpt(sh.get("body_motion_en") or "", 260),
        "start_pose_en": _excerpt(sh.get("start_pose_en") or "", 180),
        "end_pose_en": _excerpt(sh.get("end_pose_en") or "", 180),
        "camera_motion_en": _excerpt(sh.get("camera_motion_en") or "", 180),
        "composition_layout": str(sh.get("composition_layout") or ""),
        "continuity": {
            "screen_direction": str(cont.get("screen_direction") or ""),
            "position_match": str(cont.get("position_match") or ""),
            "from_shot": str(cont.get("from_shot") or ""),
            "to_shot": str(cont.get("to_shot") or ""),
        },
        "needs_lipsync": bool(sh.get("needs_lipsync")),
        "lipsync_target": sh.get("lipsync_target") or None,
        "emotion": str(sh.get("emotion") or sh.get("emotion_state") or ""),
        "emotion_key": str(sh.get("emotion_key") or ""),
        "intensity": sh.get("intensity"),
        "pause_ms": sh.get("pause_ms"),
        "speaker": str(sh.get("speaker") or ""),
        "voice_id": str(sh.get("tts_voice") or sh.get("voice_id") or ""),
        "tts_voice": str(sh.get("tts_voice") or sh.get("voice_id") or ""),
        "tts_qc_pass": sh.get("tts_qc_pass"),
        "tts_qc": {
            k: (sh.get("tts_qc") or {}).get(k)
            for k in ("f0_median", "formant_f1", "formant_f2", "rate_cps", "rms_db", "lufs", "tail_rms_db")
            if isinstance(sh.get("tts_qc"), dict) and (sh.get("tts_qc") or {}).get(k) is not None
        },
        "ambient_sfx": str(sh.get("ambient_sfx") or sh.get("ambient_sound") or ""),
        "scene_id": scene_id,
        "scene_no": scene_no,
    }


def _voice_bible_manifest(proj: dict[str, Any]) -> dict[str, Any]:
    """投影项目 Voice Bible：供观众审查「声音出戏/年龄不符/旁白干/音色串角/混音」。"""
    vb = proj.get("voice_bible") if isinstance(proj.get("voice_bible"), dict) else {}
    chars: list[dict[str, Any]] = []
    for name, entry in (vb.get("characters") or {}).items():
        if not isinstance(entry, dict):
            continue
        # Voice Bible 条目字段在顶层；兼容旧结构里嵌套的 preset
        preset = entry.get("preset") if isinstance(entry.get("preset"), dict) else {}
        def _pick(k, default=None):
            v = entry.get(k)
            if v is None or v == "":
                v = preset.get(k, default)
            return v
        chars.append({
            "name": str(name),
            "voice_id": str(_pick("voice_id") or ""),
            "ref_audio": str(_pick("ref_audio") or ""),
            "role_type": str(_pick("role_type") or ""),
            "age_range": str(_pick("age_range") or ""),
            "gender": str(_pick("gender") or ""),
            "personality": _pick("personality") if isinstance(_pick("personality"), list) else [],
            "is_narrator": bool(_pick("is_narrator")),
            "emotion": str(_pick("emotion") or _pick("default_emotion") or ""),
            "rate": _pick("rate"),
            "pitch": _pick("pitch"),
            "formant": _pick("formant"),
            "reverb": _pick("reverb"),
        })
    locks = proj.get("locks") if isinstance(proj.get("locks"), dict) else {}
    return {
        "locked": bool(vb.get("locked")),
        "engine": str(vb.get("engine") or ""),
        "engine_requested": str(vb.get("engine_requested") or ""),
        "mix": vb.get("mix") or {},
        "characters": chars,
        "locks_voice_map": locks.get("voice_map") or {},
        "locks_voice_id_map": locks.get("voice_id_map") or {},
        "summary": str(vb.get("summary") or ""),
    }


def _build_drama_manifest(
    novel: dict[str, Any],
    proj: dict[str, Any],
    *,
    ep: int | None = None,
) -> dict[str, Any]:
    sd = novel.get("short_drama") or {}
    draft_eps = [e for e in (sd.get("episodes") or []) if isinstance(e, dict)]
    scripts = [s for s in (proj.get("episode_scripts") or []) if isinstance(s, dict)]
    script_by_ep = {int(s.get("episode") or 0): s for s in scripts if int(s.get("episode") or 0) > 0}
    outline = proj.get("episode_outline") or (proj.get("purify") or {}).get("episode_outline") or {}
    outline_by_ep = {
        int(e.get("index") or 0): e
        for e in (outline.get("episodes") or [])
        if isinstance(e, dict) and int(e.get("index") or 0) > 0
    }
    draft_by_ep = {int(e.get("index") or 0): e for e in draft_eps if int(e.get("index") or 0) > 0}
    if ep is not None:
        episodes_wanted = [int(ep)]
    else:
        # default: episodes that have a scene script, otherwise draft episodes
        with_script = sorted(script_by_ep.keys())
        episodes_wanted = with_script or sorted(draft_by_ep.keys()) or [1]
    inv = _scene_inventory(novel, proj)
    episodes: list[dict[str, Any]] = []
    missing_scripts: list[int] = []
    for ei in episodes_wanted:
        draft_ep = dict(draft_by_ep.get(ei) or {})
        outline_ep = dict(outline_by_ep.get(ei) or {})
        script = script_by_ep.get(ei) or {}
        raw_scenes = [sc for sc in (script.get("scenes") or []) if isinstance(sc, dict)]
        if not raw_scenes:
            missing_scripts.append(ei)
            continue
        scenes: list[dict[str, Any]] = []
        for si, sc in enumerate(raw_scenes, start=1):
            scene_no = int(sc.get("scene_no") or si)
            scene_id = str(sc.get("scene_id") or f"E{ei:02d}_S{scene_no:02d}")
            loc = str(sc.get("location") or "").strip()
            inv_sc = _find_inventory_scene(inv, loc)
            shots_raw = [sh for sh in (sc.get("shots") or sc.get("clips") or []) if isinstance(sh, dict)]
            # 合并本集已产出的片级配音元数据（tts_voice / speaker / qc），供观众审查声音问题
            live_by_sid: dict[str, dict[str, Any]] = {}
            # 当前剧本镜头内容索引：旧版切片的配音/QC 元数据只有在镜头台词+画面+时长仍一致时才可合并，
            # 否则会把旧版本已废弃的声线/硬质检问题误当成新稿的问题喂给观众。
            cur_content: dict[str, tuple[str, str, float]] = {}
            for sh_raw in shots_raw:
                _sid = str(sh_raw.get("shot_id") or "")
                if _sid:
                    cur_content[_sid] = (
                        str(sh_raw.get("dialogue") or sh_raw.get("voiceover_text") or ""),
                        str(sh_raw.get("visual") or sh_raw.get("action_desc_en") or ""),
                        float(sh_raw.get("target_sec") or 0),
                    )
            for pe in proj.get("episodes") or []:
                if int(pe.get("index") or 0) != ei:
                    continue
                for cl in pe.get("clips") or []:
                    lsh = cl.get("shot") if isinstance(cl.get("shot"), dict) else {}
                    meta_t = (cl.get("assets") or {}).get("tts_meta") if isinstance(cl.get("assets"), dict) else {}
                    sid_keys = {
                        str(lsh.get("shot_id") or ""), str(cl.get("shot_id") or ""),
                        str(lsh.get("id") or ""), str(cl.get("id") or ""),
                    }
                    meta_t = meta_t if isinstance(meta_t, dict) else {}
                    _ck = (str(lsh.get("shot_id") or cl.get("id") or ""))
                    if _ck and _ck in cur_content:
                        _old = (
                            str(lsh.get("dialogue") or lsh.get("voiceover_text") or ""),
                            str(lsh.get("visual") or ""),
                            float(lsh.get("target_sec") or 0),
                        )
                        if _old != cur_content[_ck]:
                            # 镜头已改写过：跳过旧版配音/QC 元数据，避免陈旧问题污染新稿审查
                            continue
                    extra = {
                        "speaker": lsh.get("speaker") or meta_t.get("speaker") or "",
                        "dialogue_mode": lsh.get("dialogue_mode") or meta_t.get("dialogue_mode") or "",
                        "needs_lipsync": lsh.get("needs_lipsync"),
                        "emotion": lsh.get("emotion") or meta_t.get("emotion") or "",
                        "emotion_key": lsh.get("emotion_key") or meta_t.get("emotion") or "",
                        "intensity": lsh.get("intensity"),
                        "pause_ms": lsh.get("pause_ms"),
                        "tts_voice": lsh.get("tts_voice") or meta_t.get("voice") or "",
                        "voice_id": lsh.get("voice_id") or meta_t.get("voice_library_id") or meta_t.get("voice") or "",
                        "tts_qc_pass": lsh.get("tts_qc_pass") if lsh.get("tts_qc_pass") is not None else meta_t.get("qc_pass"),
                        "tts_qc": meta_t.get("qc") or lsh.get("tts_qc") or {},
                    }
                    for k in sid_keys:
                        if k and k not in {"None"}:
                            live_by_sid[k] = extra
            shots = []
            for i, sh in enumerate(shots_raw, start=1):
                ent = _shot_entry(sh, scene_id, scene_no, i)
                live = live_by_sid.get(str(ent.get("shot_id") or "")) or {}
                for k, v in live.items():
                    if v not in (None, "", {}) and ent.get(k) in (None, "", {}):
                        ent[k] = v
                    elif k in {"tts_qc_pass"} and v is not None and ent.get(k) is None:
                        ent[k] = v
                shots.append(ent)
            composition_layout = str(sc.get("composition_layout") or "")
            if not composition_layout and shots:
                composition_layout = shots[0].get("composition_layout") or ""
            scene_cont = sc.get("continuity") if isinstance(sc.get("continuity"), dict) else {}
            scenes.append(
                {
                    "target_id": scene_id,
                    "scene_id": scene_id,
                    "asset_scene_id": str(inv_sc.get("scene_id") or ""),
                    "scene_no": scene_no,
                    "episode": ei,
                    "title": str(sc.get("title") or loc or f"第{scene_no}场"),
                    "location": loc,
                    "time_of_day": str(sc.get("time_of_day") or ""),
                    "lighting": str(sc.get("lighting") or inv_sc.get("lighting") or ""),
                    "emotion": str(sc.get("emotion") or ""),
                    "ambient_sfx": str(sc.get("ambient_sfx") or ""),
                    "composition_layout": composition_layout,
                    "summary": str(sc.get("summary") or ""),
                    "cast": list(sc.get("cast") or []),
                    "continuity": {
                        "screen_direction": str(scene_cont.get("screen_direction") or ""),
                        "position_match": str(scene_cont.get("position_match") or ""),
                    },
                    "locked_scene": {
                        "scene_id": inv_sc.get("scene_id") or "",
                        "name": inv_sc.get("name") or "",
                        "lighting": inv_sc.get("lighting") or "",
                        "time_of_day": inv_sc.get("time_of_day") or "",
                    },
                    "shot_count": len(shots),
                    "shots": shots,
                }
            )
        episodes.append(
            {
                "episode": ei,
                "target_id": f"E{ei:02d}",
                "title": draft_ep.get("title") or outline_ep.get("title") or script.get("title") or f"第{ei}集",
                "episode_sec": draft_ep.get("target_sec") or script.get("target_sec") or proj.get("episode_sec") or 120,
                "draft": {
                    "title": draft_ep.get("title") or "",
                    "summary": draft_ep.get("summary") or "",
                    "core_conflict": draft_ep.get("core_conflict") or "",
                    "hook": draft_ep.get("hook") or "",
                    "visual_anchor": draft_ep.get("visual_anchor") or "",
                    "key_props": list(draft_ep.get("key_props") or []),
                    "core_actions": list(draft_ep.get("core_actions") or []),
                    "target_sec": draft_ep.get("target_sec") or "",
                },
                "outline": {
                    "title": outline_ep.get("title") or "",
                    "summary": outline_ep.get("summary") or "",
                    "hook": outline_ep.get("hook") or "",
                    "core_conflict": outline_ep.get("core_conflict") or "",
                },
                "script_confirmed": bool(script.get("confirmed")),
                "script_stale": bool(script.get("stale")),
                "script_duration_sec": script.get("duration_sec") or sum(
                    float(sh.get("target_sec") or 0) for sc in scenes for sh in sc["shots"]
                ),
                "scene_count": len(scenes),
                "shot_count": sum(len(sc["shots"]) for sc in scenes),
                "scenes": scenes,
                "downstream": _downstream_summary(proj, ei),
            }
        )
    if missing_scripts:
        raise RuntimeError(
            f"短剧观众审查需要逐场剧本（含场景场次、镜头、composition_layout、continuity）。"
            f"第 {', '.join(str(x) for x in missing_scripts)} 集尚未生成逐场剧本，请先生成后再校验。"
        )
    if not episodes:
        raise RuntimeError("短剧还没有可审查的逐场剧本，请先生成逐场剧本。")
    return {
        "project_type": FORMAT_SHORT_DRAMA,
        "project_type_label": format_label(FORMAT_SHORT_DRAMA),
        "review_scope": "short_drama_episode_scene_shot",
        "scope": {"episodes": episodes_wanted},
        "positioning": _positioning(novel, proj, FORMAT_SHORT_DRAMA),
        "scene_inventory": inv,
        "voice_bible": _voice_bible_manifest(proj),
        "episodes": episodes,
        "units": [
            {
                "target_id": sc["target_id"],
                "level": "scene",
                "episode": epi["episode"],
                "scene_id": sc["scene_id"],
                "scene_no": sc["scene_no"],
                "title": sc["title"],
                "location": sc["location"],
            }
            for epi in episodes
            for sc in epi["scenes"]
        ]
        + [
            {"target_id": f"E{epi['episode']:02d}", "level": "episode", "episode": epi["episode"], "title": epi["title"]}
            for epi in episodes
        ],
    }


def _build_novel_manifest(
    novel: dict[str, Any],
    proj: dict[str, Any],
    fmt: str,
    *,
    chapters: list[int] | None = None,
) -> dict[str, Any]:
    meta = dict(novel.get("meta") or {})
    idea = novel.get("idea") or {}
    arch = novel.get("architecture") or {}
    short_story = novel.get("short_story") or {}
    compass = novel.get("compass") or {}
    chapter_objs = [c for c in (novel.get("chapters") or []) if isinstance(c, dict)]
    wanted = {int(n) for n in (chapters or []) if int(n or 0) > 0}
    units: list[dict[str, Any]] = []
    chapter_rows: list[dict[str, Any]] = []
    max_units = 60
    for ch in chapter_objs:
        num = int(ch.get("number") or 0)
        if num <= 0:
            continue
        if wanted and num not in wanted:
            continue
        if not wanted and len(chapter_rows) >= max_units:
            break
        text = str(ch.get("text") or ch.get("draft") or "").strip()
        outline = ch.get("outline") if isinstance(ch.get("outline"), dict) else {}
        summary = str(ch.get("summary") or outline.get("summary") or "").strip()
        row = {
            "target_id": f"CH{num:03d}",
            "level": "chapter",
            "number": num,
            "title": str(ch.get("title") or outline.get("title") or f"第{num}章"),
            "status": str(ch.get("status") or ""),
            "has_text": bool(text),
            "chars": len(text),
            "summary": _excerpt(summary, 500),
            "outline": {
                "summary": _excerpt(outline.get("summary") or "", 500),
                "beats": [_excerpt(b, 200) for b in (outline.get("beats") or [])][:8],
                "hook": _excerpt(outline.get("hook") or outline.get("plan_next") or "", 300),
            },
            "excerpt": _excerpt(text, 1400),
        }
        chapter_rows.append(row)
        units.append(
            {
                "target_id": row["target_id"],
                "level": "chapter",
                "chapter": num,
                "title": row["title"],
                "has_text": row["has_text"],
            }
        )
    # outline units (short_story chapter_plan / serial chapter outlines)
    outline_plan: list[dict[str, Any]] = []
    if fmt == FORMAT_SHORT_STORY:
        for item in (short_story.get("chapter_plan") or []):
            if isinstance(item, dict):
                outline_plan.append(
                    {
                        "number": int(item.get("number") or len(outline_plan) + 1),
                        "title": item.get("title") or "",
                        "focus": _excerpt(item.get("focus") or "", 400),
                        "beats": [_excerpt(b, 180) for b in (item.get("beats") or [])][:8],
                        "hook": _excerpt(item.get("hook") or "", 240),
                    }
                )
    if not outline_plan:
        for ch in chapter_objs:
            outline = ch.get("outline") if isinstance(ch.get("outline"), dict) else {}
            if not outline:
                continue
            if wanted and int(ch.get("number") or 0) not in wanted:
                continue
            outline_plan.append(
                {
                    "number": int(ch.get("number") or len(outline_plan) + 1),
                    "title": ch.get("title") or outline.get("title") or "",
                    "focus": _excerpt(outline.get("summary") or "", 400),
                    "beats": [_excerpt(b, 180) for b in (outline.get("beats") or [])][:8],
                    "hook": _excerpt(outline.get("hook") or "", 240),
                }
            )
    if not units:
        # outline-only project: still allow outline review
        outline_brief = {
            "core_seed": _excerpt(arch.get("core_seed") or "", 800),
            "style_notes": _excerpt(arch.get("style_notes") or "", 400),
            "world": arch.get("world") or {},
            "characters": [
                {"name": c.get("name"), "role": c.get("role"), "arc": _excerpt(c.get("arc") or c.get("identity") or "", 300)}
                for c in (arch.get("characters") or [])
                if isinstance(c, dict)
            ],
            "short_story": {
                "premise": _excerpt(short_story.get("premise") or "", 800),
                "beats": [_excerpt(b, 240) for b in (short_story.get("beats") or [])][:10],
                "chapter_plan": outline_plan[:max_units],
            },
            "compass": {
                "ending": _excerpt(compass.get("ending") or "", 500),
                "active_threads": compass.get("active_threads") or [],
            },
        }
        units.append(
            {
                "target_id": "OUTLINE",
                "level": "outline",
                "title": "全篇大纲",
                "has_text": bool(outline_brief),
            }
        )
    if any(u["level"] == "outline" for u in units) or outline_plan:
        units.append({"target_id": "OUTLINE", "level": "outline", "title": "大纲 / 分章规划"})
    return {
        "project_type": fmt,
        "project_type_label": format_label(fmt),
        "review_scope": "chapter_outline",
        "scope": {"chapters": sorted(wanted) if wanted else [r["number"] for r in chapter_rows]},
        "positioning": _positioning(novel, proj, fmt),
        "outline": {
            "idea": {
                "core_conflict": _excerpt((idea or {}).get("core_conflict") or "", 500),
                "premise": _excerpt((idea or {}).get("premise") or "", 500),
                "selling_points": (idea or {}).get("selling_points") or [],
            },
            "architecture": {
                "core_seed": _excerpt((arch or {}).get("core_seed") or "", 800),
                "style_notes": _excerpt((arch or {}).get("style_notes") or "", 400),
                "characters": [
                    {
                        "name": c.get("name"),
                        "role": c.get("role"),
                        "arc": _excerpt(c.get("arc") or c.get("identity") or "", 260),
                    }
                    for c in ((arch or {}).get("characters") or [])
                    if isinstance(c, dict)
                ],
            },
            "short_story": {
                "premise": _excerpt((short_story or {}).get("premise") or "", 600),
                "beats": [_excerpt(b, 200) for b in ((short_story or {}).get("beats") or [])][:10],
            },
            "chapter_plan": outline_plan,
            "compass": {
                "ending": _excerpt((compass or {}).get("ending") or "", 400),
                "active_threads": (compass or {}).get("active_threads") or [],
            },
        },
        "chapters": chapter_rows,
        "units": units,
    }


def build_manifest(
    novel: dict[str, Any],
    proj: dict[str, Any] | None,
    *,
    ep: int | None = None,
    chapters: list[int] | None = None,
) -> dict[str, Any]:
    fmt = normalize_format((novel.get("meta") or {}).get("format"))
    proj = proj or {}
    if fmt == FORMAT_SHORT_DRAMA:
        return _build_drama_manifest(novel, proj, ep=ep)
    return _build_novel_manifest(novel, proj, fmt, chapters=chapters)


def manifest_digest(manifest: dict[str, Any], max_chars: int = 6800) -> str:
    """Compact text digest for audience prompts (keeps target IDs visible)."""
    pos = manifest.get("positioning") or {}
    lines: list[str] = [
        f"项目类型：{manifest.get('project_type_label')}（{manifest.get('project_type')}）",
        f"定位：片名《{pos.get('title') or '未命名'}》｜题材：{pos.get('genre') or '未定'}｜"
        f"梗概：{_excerpt(pos.get('logline') or pos.get('topic') or '', 180)}｜风格：{pos.get('style') or '—'}",
    ]
    if manifest.get("project_type") == FORMAT_SHORT_DRAMA:
        lines.append(
            f"画幅：{pos.get('aspect') or '—'}｜总集数：{pos.get('episode_count') or '—'}｜"
            f"单集约 {pos.get('episode_sec') or 120}s｜每镜 3–5 秒"
        )
        inv = manifest.get("scene_inventory") or []
        if inv:
            lines.append("锁定场景清单：" + "；".join(
                f"{x.get('name')}(scene_id={x.get('scene_id') or '未锁'}, 光线={x.get('lighting') or '—'}, 时段={x.get('time_of_day') or '—'})"
                for x in inv[:12]
            ))
        vb = manifest.get("voice_bible") or {}
        if vb:
            vchars = vb.get("characters") or []
            if vchars:
                lines.append("Voice Bible 声线锁定：" + "；".join(
                    f"{c.get('name')}→{c.get('voice_id')}({c.get('role_type')}/{c.get('age_range')}/{c.get('gender')}"
                    + ("/旁白" if c.get("is_narrator") else "")
                    + f", rate={c.get('rate')}, pitch={c.get('pitch')}, formant={c.get('formant')})"
                    for c in vchars[:30]
                ))
            mix = vb.get("mix") or {}
            lines.append(
                f"混音策略：dialogue_lufs={mix.get('dialogue_lufs', -18)}｜master_lufs={mix.get('target_lufs', -16)}｜"
                f"BGM ducking={mix.get('ducking', True)}｜引擎={vb.get('engine') or '未设置'}"
            )
            # TTS 硬质检汇总
            bad_qc = []
            for epi in manifest.get("episodes") or []:
                for sc in epi.get("scenes") or []:
                    for sh in sc.get("shots") or []:
                        if sh.get("tts_qc_pass") is False:
                            bad_qc.append(str(sh.get("shot_id")))
            lines.append(
                "配音硬质检：" + ("全部通过" if not bad_qc else f"未通过镜头 {len(bad_qc)} 个：{', '.join(bad_qc[:12])}")
            )
        for epi in manifest.get("episodes") or []:
            d = epi.get("draft") or {}
            lines.append(
                f"\n【第{epi.get('episode')}集 · {epi.get('title')}】目标 {epi.get('script_duration_sec') or epi.get('episode_sec')}s，"
                f"{epi.get('scene_count')}场/{epi.get('shot_count')}镜"
                + ("（逐场剧本已确认）" if epi.get("script_confirmed") else "（逐场剧本待确认）")
            )
            if d.get("summary") or d.get("core_conflict") or d.get("hook"):
                lines.append(
                    f"底稿：摘要={_excerpt(d.get('summary'), 130)}｜核心冲突={_excerpt(d.get('core_conflict'), 100)}｜结尾钩子={_excerpt(d.get('hook'), 100)}"
                )
            for sc in epi.get("scenes") or []:
                lines.append(
                    f"  场{sc.get('scene_no')} [{sc.get('scene_id')}] 地点={sc.get('location') or '—'}｜时段={sc.get('time_of_day') or '—'}｜"
                    f"光线={sc.get('lighting') or '—'}｜构图站位={_excerpt(sc.get('composition_layout') or '—', 130)}｜"
                    f"场摘要={_excerpt(sc.get('summary') or '', 110)}"
                )
                for sh in sc.get("shots") or []:
                    cont = sh.get("continuity") or {}
                    vmode = sh.get("dialogue_mode") or ("offscreen_voiceover" if not sh.get("needs_lipsync") and sh.get("voiceover_text") else "onscreen_dialogue")
                    lines.append(
                        f"    镜[{sh.get('shot_id')}] {sh.get('framing')}/{sh.get('performance_type') or '对话'} "
                        f"{sh.get('target_sec') or '?'}s 站位={_excerpt(sh.get('composition_layout') or '—', 80)} "
                        f"方向={cont.get('screen_direction') or '—'} 承接={cont.get('from_shot') or '—'}→{cont.get('to_shot') or '—'} "
                        f"模式={vmode}｜说话人={sh.get('speaker') or '—'}｜音色={sh.get('voice_id') or '—'}｜情绪={sh.get('emotion') or '—'}"
                        f"｜配音QC={'通过' if sh.get('tts_qc_pass') is True else ('未通过' if sh.get('tts_qc_pass') is False else '未质检')}"
                        f"｜口型={sh.get('lipsync_target') or '无'}｜台词={_excerpt(sh.get('dialogue') or sh.get('voiceover_text') or '（无）', 90)}"
                        f"｜旁白={_excerpt(sh.get('voiceover_text') or '（无）', 70)}｜画面={_excerpt(sh.get('visual') or '', 90)}"
                    )
            dn = (epi.get("downstream") or {}).get("episodes") or []
            if dn:
                one = dn[0]
                lines.append(
                    f"下游摘要：片{one.get('clips')} 首帧{one.get('storyboard_ready')} 配音{one.get('tts_ready')} 视频{one.get('clip_ready')} "
                    f"stale={one.get('stale_clips')} 合集={'有' if one.get('assemble') else '无'}"
                )
    else:
        ol = manifest.get("outline") or {}
        if ol.get("idea") or ol.get("architecture") or ol.get("short_story"):
            lines.append(
                f"大纲：冲突={_excerpt((ol.get('idea') or {}).get('core_conflict'), 150)}｜核心种子={_excerpt((ol.get('architecture') or {}).get('core_seed'), 240)}"
            )
            sp = ol.get("short_story") or {}
            if sp.get("premise") or sp.get("beats"):
                lines.append(f"短篇梗概：{_excerpt(sp.get('premise'), 200)}｜节拍={'; '.join(sp.get('beats') or [])[:260]}")
            plan = ol.get("chapter_plan") or []
            if plan:
                lines.append(
                    "分章规划：" + "；".join(
                        f"第{p.get('number')}章《{p.get('title') or ''}》{_excerpt(p.get('focus') or '', 80)} 钩子={_excerpt(p.get('hook') or '', 60)}"
                        for p in plan[:30]
                    )
                )
        for ch in manifest.get("chapters") or []:
            lines.append(
                f"\n[第{ch.get('number')}章 {ch.get('target_id')}] 《{ch.get('title')}》状态={ch.get('status') or '—'} 字数={ch.get('chars') or 0}"
            )
            if ch.get("summary"):
                lines.append(f"摘要：{_excerpt(ch.get('summary'), 160)}")
            if ch.get("outline") and (ch["outline"].get("beats") or ch["outline"].get("hook")):
                lines.append(
                    f"细纲：节拍={'; '.join(ch['outline'].get('beats') or [])[:200]}｜钩子={_excerpt(ch['outline'].get('hook'), 100)}"
                )
            if ch.get("excerpt"):
                lines.append(f"正文节选：{_excerpt(ch.get('excerpt'), 520)}")
        if not manifest.get("chapters"):
            lines.append("（尚无章节正文，仅按大纲审查）")
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[: max_chars - 90] + "\n……（内容过长已截断，完整字段以项目结构为准）"
    return text


def manifest_fingerprint(manifest: dict[str, Any]) -> str:
    blob = json.dumps(manifest, ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16]


def target_index(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Map valid target IDs -> metadata (supports scene / shot / episode / chapter / outline)."""
    idx: dict[str, dict[str, Any]] = {}
    if manifest.get("project_type") == FORMAT_SHORT_DRAMA:
        for epi in manifest.get("episodes") or []:
            ep = int(epi.get("episode") or 0)
            idx[f"E{ep:02d}"] = {
                "target_id": f"E{ep:02d}",
                "level": "episode",
                "episode": ep,
                "title": epi.get("title") or f"第{ep}集",
            }
            for sc in epi.get("scenes") or []:
                sid = sc.get("scene_id") or sc.get("target_id") or ""
                meta = {
                    "target_id": sid,
                    "level": "scene",
                    "episode": ep,
                    "scene_id": sid,
                    "scene_no": int(sc.get("scene_no") or 0),
                    "title": f"第{ep}集 第{sc.get('scene_no')}场 {sc.get('location') or ''}".strip(),
                    "issue_hint": sc.get("summary") or "",
                }
                idx[sid] = meta
                for sh in sc.get("shots") or []:
                    shid = str(sh.get("shot_id") or "")
                    if not shid:
                        continue
                    idx[shid] = {
                        "target_id": shid,
                        "level": "shot",
                        "episode": ep,
                        "scene_id": sid,
                        "scene_no": int(sc.get("scene_no") or 0),
                        "shot_id": shid,
                        "title": f"第{ep}集 场{sc.get('scene_no')} 镜{sh.get('shot_no') or ''}",
                        "issue_hint": sh.get("dialogue") or sh.get("visual") or "",
                    }
    else:
        idx["OUTLINE"] = {"target_id": "OUTLINE", "level": "outline", "title": "大纲 / 分章规划"}
        for ch in manifest.get("chapters") or []:
            num = int(ch.get("number") or 0)
            idx[f"CH{num:03d}"] = {
                "target_id": f"CH{num:03d}",
                "level": "chapter",
                "chapter": num,
                "title": f"第{num}章 {ch.get('title') or ''}".strip(),
                "issue_hint": ch.get("summary") or "",
            }
        if any(u.get("level") == "outline" for u in manifest.get("units") or []):
            idx.setdefault("OUTLINE", {"target_id": "OUTLINE", "level": "outline", "title": "大纲 / 分章规划"})
    return idx


def _target_catalog_text(manifest: dict[str, Any], *, max_items: int = 140) -> str:
    idx = target_index(manifest)
    rows: list[str] = []
    for tid, meta in idx.items():
        if meta.get("level") == "shot" and len(rows) > max_items:
            continue
        rows.append(f"{tid}｜{meta.get('level')}｜{meta.get('title')}")
        if len(rows) >= max_items:
            break
    return "\n".join(rows)


# ── LLM helpers / audience scoring ───────────────────────────────────────────


def _call_json(
    llm: Any,
    system: str,
    user: str,
    *,
    temperature: float = 0.6,
    max_tokens: int = 2048,
) -> dict[str, Any]:
    from app.jsonutil import extract_json

    text = llm.chat(system, user, temperature=temperature, max_tokens=max_tokens)
    data = extract_json(text)
    if not isinstance(data, dict):
        raise ValueError("模型返回的不是 JSON 对象")
    return data


def _clamp_score(v: Any, default: float = 5.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        x = default
    if x != x:  # NaN
        x = default
    # Models occasionally return 0-100 like school scores; map >10 back to 0-10.
    if x > 10:
        x = x / 10.0
    return round(max(0.0, min(10.0, x)), 1)


def _clean_str_list(v: Any, *, limit: int = 4, item_len: int = 80) -> list[str]:
    if isinstance(v, str):
        items = [x for x in re.split(r"[\n；;]+", v) if x.strip()]
    elif isinstance(v, (list, tuple)):
        items = v
    else:
        items = []
    out: list[str] = []
    for x in items:
        s = str(x or "").strip().strip("-•· ")
        if not s or s in {"无", "none", "null"}:
            continue
        s = _excerpt(s, item_len)
        if s not in out:
            out.append(s)
        if len(out) >= limit:
            break
    return out


def _clean_bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    s = str(v or "").strip().lower()
    if s in {"true", "1", "yes", "y", "继续", "继续看", "追", "留下"}:
        return True
    if s in {"false", "0", "no", "n", "划走", "弃", "退出"}:
        return False
    return True


def _audience_batch_system() -> str:
    return (
        "你是「妙笔生影」的观众模拟评分器。你要分别代入给定的一组观众画像，用他们的审美、容忍度、"
        "吐槽倾向独立评价待审内容。不得互相商量、不得给所有人一样的分。只输出一个 JSON 对象。"
        "毒点=让该观众想划走/出戏/反感的具体问题；爽点=让该观众想继续看的具体高光。要具体到情节/台词/节奏，不要空话。\n"
        "【声音专项审查（短剧必查，小说/短篇voice_issues留空）】你必须像真实观众听成片一样检查声音，"
        "专找这些问题：①声音出戏（机械念稿/情绪与画面不符/配音腔）；②年龄不符（儿童/少年/老年声线年龄感错位）；"
        "③旁白干（第一人称旁白干瘪无回忆质感/无近讲低频与轻空间/和角色同声线）；④音色串角（不同角色共用声线或声纹过近）；"
        "⑤口型声画不同步（同屏对白嘴型和声音对不上）；⑥混音压人声（BGM/环境声盖过台词、响度忽大忽小、齿音/爆音/截断）。"
        "voice_issues 每条必须带镜头/场次ID与具体问题类型；无问题返回空数组。"
        + THINK_BAN
    )


def _audience_batch_user(manifest: dict[str, Any], digest: str, profiles: list[dict[str, Any]]) -> str:
    pos = manifest.get("positioning") or {}
    compact_profiles = []
    for p in profiles:
        compact_profiles.append(
            {
                "audience_id": p.get("id"),
                "group": p.get("group_name"),
                "age": p.get("age"),
                "gender": p.get("gender"),
                "city_tier": p.get("city_tier"),
                "occupation": p.get("occupation"),
                "viewing_scene": p.get("viewing_scene"),
                "genre_prefs": p.get("genre_prefs"),
                "likes": p.get("likes"),
                "dislikes": p.get("dislikes"),
                "tolerance": p.get("tolerance"),
                "pay_willingness": p.get("pay_willingness"),
                "comment_tendency": p.get("comment_tendency"),
            }
        )
    return (
        f"【项目类型】{manifest.get('project_type_label')}（{manifest.get('project_type')}）\n"
        f"【定位】{json.dumps({k: pos.get(k) for k in ('title', 'genre', 'logline', 'style', 'aspect', 'episode_sec')}, ensure_ascii=False)}\n"
        f"【待审内容（带定位ID）】\n{digest}\n\n"
        f"【观众画像（共 {len(compact_profiles)} 人）】\n{json.dumps(compact_profiles, ensure_ascii=False)}\n\n"
        "请严格为每一位观众输出一条结果，字段固定为：\n"
        '{"results":[{"audience_id":"画像里的audience_id","continue_watch":true/false,'
        '"score":0-10的数字,"hook_score":0-10,"pacing_score":0-10,"logic_score":0-10,'
        '"voice_score":0-10,"voice_issues":["声音出戏/年龄不符/旁白干/音色串角/口型不同步/混音压人声：具体镜头ID与问题"],'
        '"toxins":["毒点1","毒点2"],"highlights":["爽点1","爽点2"],"comment":"一句吐槽或建议（第一人称，≤40字）"}]}\n'
        f"必须返回 {len(compact_profiles)} 条，audience_id 必须一一对应，不得缺失、不得合并。"
        "score 是整体推荐分（0-10，可用小数）；hook_score=开场/每集钩子抓人力；pacing_score=节奏；logic_score=逻辑/人设自洽；"
        "voice_score=声音/配音/混音听感（儿童/少年/老年年龄感、旁白质感、角色区分度、口型同步、BGM不压人声）。"
        "若 voice_issues 非空，必须同步写入 toxins（例如「E01_S01_02：旁白干，缺少回忆质感」）。"
        "小说/短篇无配音时 voice_score 给 8 左右、voice_issues 返回空数组。只输出 JSON，不要解释。"
    )


VOICE_ISSUE_TYPES = ("声音出戏", "年龄不符", "旁白干", "音色串角", "口型不同步", "混音压人声")
_VOICE_ISSUE_HINTS = ("声音出戏", "年龄不符", "旁白干", "音色串角", "口型", "混音", "配音", "声线", "旁白")


def _is_voice_issue_type(t: Any) -> bool:
    s = str(t or "")
    return any(k in s for k in VOICE_ISSUE_TYPES) or any(k in s for k in _VOICE_ISSUE_HINTS)


def _voice_issue_type_for(text: str) -> str:
    s = str(text or "")
    if "年龄" in s:
        return "年龄不符"
    if "旁白干" in s or ("旁白" in s and ("未" in s or "独立" in s or "干" in s)):
        return "旁白干"
    if "串角" in s or "共用" in s or "漂移" in s or "Voice Bible" in s:
        return "音色串角"
    if "口型" in s:
        return "口型不同步"
    if "混音" in s or "ducking" in s or "压人声" in s or "响度" in s:
        return "混音压人声"
    return "声音出戏"


def _voice_issues_from_manifest(manifest: dict[str, Any]) -> tuple[float, list[str]]:
    """确定性声音审查启发式（模型不可用/兜底，也随 LLM 结果交叉校验）。

    覆盖：声音出戏/年龄不符/旁白干/音色串角/口型不同步/混音压人声。
    """
    if manifest.get("project_type") != FORMAT_SHORT_DRAMA:
        return 7.5, []
    vb = manifest.get("voice_bible") if isinstance(manifest.get("voice_bible"), dict) else {}
    chars = vb.get("characters") or []
    by_name = {str(c.get("name") or ""): c for c in chars if isinstance(c, dict)}
    by_voice = {str(c.get("voice_id") or ""): c for c in chars if isinstance(c, dict) and c.get("voice_id")}
    narrator_chars = [c for c in chars if c.get("is_narrator")]
    narrator_voice = str((narrator_chars[0] if narrator_chars else {}).get("voice_id") or "")
    issues: list[str] = []

    def add(msg: str) -> None:
        s = _excerpt(msg, 90)
        if s and s not in issues:
            issues.append(s)

    if chars and not vb.get("locked"):
        add("声音出戏：Voice Bible 未冻结锁定，跨集音色有漂移风险")
    if not chars:
        add("声音出戏：尚未生成 Voice Bible，角色声线未按年龄/性别/性格自动分配")

    # 声线串角：不同角色共用 voice_id（旁白独立预设除外；陈默四阶段必须独立）
    voice_to_names: dict[str, list[str]] = {}
    for c in chars:
        vid = str(c.get("voice_id") or "")
        if vid:
            voice_to_names.setdefault(vid, []).append(str(c.get("name") or ""))
    for vid, names in voice_to_names.items():
        if len(names) > 1:
            add(f"音色串角：{'/'.join(names[:3])} 共用声线 {vid}")

    # 年龄/角色标签与声线原型不符
    for c in chars:
        name = str(c.get("name") or "")
        vid = str(c.get("voice_id") or "")
        rt = str(c.get("role_type") or "")
        age = str(c.get("age_range") or "")
        gender = str(c.get("gender") or "")
        if not vid:
            continue
        if rt == "child" and "_child_" not in vid:
            add(f"年龄不符：{name}（{age}）应使用儿童声线，当前 {vid}")
        if rt == "teen" and "_teen_" not in vid:
            add(f"年龄不符：{name}（{age}）应使用少年声线，当前 {vid}")
        if rt == "elder" and "_elder_" not in vid:
            add(f"年龄不符：{name}（{age}）未使用老年预设，当前 {vid}")
        if rt == "elder" and gender == "female" and "_female_" not in vid:
            add(f"年龄不符：{name} 老年女性未使用女声老年预设，当前 {vid}")
        if rt == "elder" and gender == "male" and "_male_" not in vid:
            add(f"年龄不符：{name} 老年男性未使用男声老年预设，当前 {vid}")
        if c.get("is_narrator") and not any(k in vid for k in ("narrator", "memory")):
            add(f"旁白干：旁白 {name} 未使用独立回忆旁白预设，当前 {vid}")

    dialogue_shots = 0
    narration_shots = 0
    qc_bad: list[str] = []
    missing_voice: list[str] = []
    for epi in manifest.get("episodes") or []:
        for sc in epi.get("scenes") or []:
            for sh in sc.get("shots") or []:
                sid = str(sh.get("shot_id") or "shot")
                mode = str(sh.get("dialogue_mode") or "")
                txt = str(sh.get("dialogue") or sh.get("voiceover_text") or "").strip()
                if mode == "offscreen_voiceover":
                    narration_shots += 1
                    vid = str(sh.get("voice_id") or "")
                    if narrator_voice and vid and vid != narrator_voice:
                        add(f"旁白干：旁白镜 {sid} 未用独立旁白声线 {narrator_voice}（当前 {vid}）")
                    if not vid:
                        add(f"旁白干：旁白镜 {sid} 未绑定回忆旁白声线")
                elif txt and (sh.get("needs_lipsync") or not mode or mode == "onscreen_dialogue"):
                    dialogue_shots += 1
                if sh.get("tts_qc_pass") is False:
                    qc_bad.append(sid)
                if txt and (mode in {"offscreen_voiceover", "onscreen_dialogue"} or sh.get("needs_lipsync")):
                    if not str(sh.get("tts_voice") or sh.get("voice_id") or "").startswith("vl_"):
                        missing_voice.append(sid)
    if qc_bad:
        add(f"声音出戏：配音硬质检未通过镜头 {', '.join(qc_bad[:6])}")
    if missing_voice:
        add(f"配音缺失：镜头 {', '.join(missing_voice[:6])} 未绑定声线")
    # 口型策略结构检查：同屏对白必须 needs_lipsync=True/钉扎；旁白必须 false
    lipsync_bad: list[str] = []
    for epi in manifest.get("episodes") or []:
        for sc in epi.get("scenes") or []:
            for sh in sc.get("shots") or []:
                sid = str(sh.get("shot_id") or "shot")
                mode = str(sh.get("dialogue_mode") or "")
                if mode == "offscreen_voiceover" and sh.get("needs_lipsync"):
                    lipsync_bad.append(f"{sid}(旁白误开×口型)")
                if mode == "onscreen_dialogue" and str(sh.get("dialogue") or "").strip() and sh.get("needs_lipsync") is False:
                    lipsync_bad.append(f"{sid}(同屏对白未开×口型)")
    if lipsync_bad:
        add(f"口型不同步：{'、'.join(lipsync_bad[:5])}")
    mix = vb.get("mix") if isinstance(vb.get("mix"), dict) else {}
    if chars and mix.get("ducking") is False:
        add("混音压人声：BGM 未开启人声 ducking")
    if dialogue_shots + narration_shots == 0:
        # 尚未产出镜头级配音：不因“没配音”误杀文本剧本审查，但提示存在风险
        if chars:
            return 7.6, issues[:6]
        return 7.8, issues[:6]
    score = 8.3 - 1.15 * len(issues)
    if not vb.get("locked") and chars:
        score -= 0.4
    return _clamp_score(score), issues[:6]


def _fallback_audience(profile: dict[str, Any], manifest: dict[str, Any], *, seed: int) -> dict[str, Any]:
    """Deterministic text-only fallback when local model is unavailable.

    Clearly tagged by the run-level counter; never pretends to be LLM output.
    """
    fp = manifest_fingerprint(manifest)
    digest = manifest_digest(manifest, max_chars=4000)
    h = hashlib.sha256(f"{seed}:{fp}:{profile.get('id')}".encode("utf-8")).digest()
    rnd = random.Random(int.from_bytes(h[:8], "big"))
    tol = float(profile.get("tolerance_score") or 5)
    # content heuristics
    base = 5.2 + (tol - 5) * 0.18
    if manifest.get("project_type") == FORMAT_SHORT_DRAMA:
        eps = manifest.get("episodes") or []
        shots = [sh for e in eps for sc in (e.get("scenes") or []) for sh in (sc.get("shots") or [])]
        dlg = [str(sh.get("dialogue") or "") for sh in shots if str(sh.get("dialogue") or "").strip()]
        avg_sec = sum(float(sh.get("target_sec") or 4) for sh in shots) / max(1, len(shots))
        if 3.0 <= avg_sec <= 5.2:
            base += 0.3
        if dlg and sum(len(x) for x in dlg) / len(dlg) > 28:
            base += 0.1
        else:
            base -= 0.2
        hook_txt = " ".join(str((e.get("draft") or {}).get("hook") or "") for e in eps)
        if len(hook_txt) >= 8:
            base += 0.4
        if any(bool(e.get("script_confirmed")) for e in eps):
            base += 0.1
    else:
        chs = manifest.get("chapters") or []
        if chs:
            avg_chars = sum(int(c.get("chars") or 0) for c in chs) / len(chs)
            if avg_chars >= 800:
                base += 0.3
            if any(c.get("outline", {}).get("hook") for c in chs):
                base += 0.2
    # genre preference match
    prefs = " ".join(profile.get("genre_prefs") or [])
    proj_genre = str((manifest.get("positioning") or {}).get("genre") or "")
    if proj_genre and any(tok and tok in proj_genre for tok in re.split(r"[/、,，\s]+", prefs)):
        base += 0.5
    jitter = rnd.uniform(-1.0, 1.0)
    score = _clamp_score(base + jitter)
    hook = _clamp_score(score + rnd.uniform(-1.0, 1.0))
    pacing = _clamp_score(score + rnd.uniform(-1.2, 1.0))
    logic = _clamp_score(score + rnd.uniform(-0.8, 1.0))
    cont = score >= 6.0 and rnd.random() < 0.75 or score >= 7.5
    toxins = list(profile.get("dislikes") or [])[:2] or ["节奏不够紧"]
    highlights = list(profile.get("likes") or [])[:2] or ["题材明确"]
    voice_score, voice_issues = _voice_issues_from_manifest(manifest)
    if manifest.get("project_type") == FORMAT_SHORT_DRAMA:
        first_scene = ((manifest.get("episodes") or [{}])[0].get("scenes") or [{}])[0]
        tid = first_scene.get("scene_id") or "E01_S01"
        toxins = [f"{tid}：{toxins[0]}"] + toxins[1:2]
        if voice_issues:
            toxins = voice_issues[:2] + toxins
            # 声音问题也反映到总分与继续观看（观众出戏会划走）
            score = _clamp_score(score - 0.35 * len(voice_issues))
            if voice_score < 5.5:
                cont = cont and (rnd.random() < 0.55)
        elif voice_score >= 8.0:
            score = _clamp_score(score + 0.25)
    comment = f"「{highlights[0]}」有记忆点，但「{toxins[0]}」有点劝退。" if cont else f"看到「{toxins[0]}」就想划走。"
    return {
        "audience_id": profile.get("id"),
        "group_id": profile.get("group_id"),
        "continue_watch": bool(cont),
        "score": score,
        "hook_score": hook,
        "pacing_score": pacing,
        "logic_score": logic,
        "voice_score": voice_score,
        "voice_issues": _clean_str_list(voice_issues, limit=4, item_len=100),
        "toxins": _clean_str_list(toxins, limit=4, item_len=100),
        "highlights": _clean_str_list(highlights, limit=3),
        "comment": _excerpt(comment, 60),
        "source": "fallback",
    }


def _normalize_audience_result(raw: Any, profile: dict[str, Any], manifest: dict[str, Any], seed: int) -> dict[str, Any]:
    fb = _fallback_audience(profile, manifest, seed=seed)
    if not isinstance(raw, dict):
        return fb
    # 模型 voice_issues + 确定性声音审查启发式合并（模型漏报时兜底）
    heur_voice = list(fb.get("voice_issues") or [])
    raw_voice = _clean_str_list(
        raw.get("voice_issues") or raw.get("voice_problems") or raw.get("声音问题") or raw.get("audio_issues"),
        limit=4, item_len=100,
    )
    if manifest.get("project_type") != FORMAT_SHORT_DRAMA:
        voice_issues = raw_voice
    else:
        voice_issues = _clean_str_list(raw_voice + heur_voice, limit=5, item_len=100)
    toxins = _clean_str_list(raw.get("toxins") or raw.get("poisons") or raw.get("毒点") or raw.get("dislikes"), limit=4, item_len=100)
    if voice_issues:
        toxins = _clean_str_list(voice_issues[:2] + toxins, limit=5, item_len=100)
    voice_score_raw = raw.get("voice_score")
    if voice_score_raw is not None:
        voice_score = _clamp_score(voice_score_raw, fb.get("voice_score", 7.5))
    else:
        voice_score = _clamp_score(fb.get("voice_score", 7.5))
    if manifest.get("project_type") == FORMAT_SHORT_DRAMA and heur_voice:
        # 硬性声音缺陷不能靠模型给高分掩盖
        voice_score = min(voice_score, _clamp_score(fb.get("voice_score", 7.5)))
    return {
        "audience_id": profile.get("id"),
        "group_id": profile.get("group_id"),
        "continue_watch": _clean_bool(raw.get("continue_watch", fb["continue_watch"])),
        "score": _clamp_score(raw.get("score"), fb["score"]),
        "hook_score": _clamp_score(raw.get("hook_score"), fb["hook_score"]),
        "pacing_score": _clamp_score(raw.get("pacing_score"), fb["pacing_score"]),
        "logic_score": _clamp_score(raw.get("logic_score"), fb["logic_score"]),
        "voice_score": voice_score,
        "voice_issues": voice_issues,
        "toxins": toxins or fb["toxins"],
        "highlights": _clean_str_list(raw.get("highlights") or raw.get("爽点"), limit=3) or fb["highlights"],
        "comment": _excerpt(raw.get("comment") or raw.get("suggestion") or raw.get("吐槽") or "", 70) or fb["comment"],
        "source": "llm",
    }


def _evaluate_group_batch(
    profiles: list[dict[str, Any]],
    manifest: dict[str, Any],
    digest: str,
    llm: Any,
    *,
    seed: int,
) -> tuple[list[dict[str, Any]], int, list[str]]:
    """Return (results, llm_ok_count, errors). Falls back per-profile if call fails."""
    if not profiles:
        return [], 0, []
    try:
        data = _call_json(
            llm,
            _audience_batch_system(),
            _audience_batch_user(manifest, digest, profiles),
            temperature=0.75,
            max_tokens=2800,
        )
        raw_list = data.get("results") if isinstance(data.get("results"), list) else []
        by_id: dict[str, dict[str, Any]] = {}
        for item in raw_list:
            if isinstance(item, dict) and item.get("audience_id"):
                by_id[str(item["audience_id"]).strip()] = item
        results: list[dict[str, Any]] = []
        llm_ok = 0
        for prof in profiles:
            raw = by_id.get(str(prof.get("id")))
            if raw is not None:
                results.append(_normalize_audience_result(raw, prof, manifest, seed))
                llm_ok += 1
            else:
                results.append(_fallback_audience(prof, manifest, seed=seed))
        return results, llm_ok, []
    except Exception as exc:  # noqa: BLE001
        results = [_fallback_audience(p, manifest, seed=seed) for p in profiles]
        return results, 0, [str(exc)[:220]]


def evaluate_groups(
    profiles_by_group: dict[str, list[dict[str, Any]]],
    manifest: dict[str, Any],
    *,
    llm_factory: Callable[[str], Any],
    batch_size: int = 10,
    concurrency: int = 5,
    seed: int = DEFAULT_SEED,
    use_llm: bool = True,
    progress: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, dict[str, Any]]:
    """Evaluate all groups in bounded concurrency, batching profiles per LLM call.

    Each group's 20 personas are split into batches of ``batch_size`` (default 10)
    and processed sequentially inside that group's worker, while up to
    ``concurrency`` (capped 10) group workers run at once.
    """
    digest = manifest_digest(manifest)
    concurrency = max(1, min(10, int(concurrency or 5)))
    batch_size = max(1, min(20, int(batch_size or 10)))
    gids = sorted(profiles_by_group.keys())
    out: dict[str, dict[str, Any]] = {}

    def work_group(gid: str) -> tuple[str, dict[str, Any]]:
        members = profiles_by_group.get(gid) or []
        results: list[dict[str, Any]] = []
        llm_ok = 0
        errors: list[str] = []
        for start in range(0, len(members), batch_size):
            batch = members[start : start + batch_size]
            if not use_llm:
                res = [_fallback_audience(p, manifest, seed=seed) for p in batch]
                results.extend(res)
                continue
            # 200 观众批量评分：轻量模型路由（百炼 qwen4-35b-a3b；不可用时自动回退 flash/本地）
            llm = llm_factory("lightweight")
            res, ok, errs = _evaluate_group_batch(batch, manifest, digest, llm, seed=seed)
            results.extend(res)
            llm_ok += ok
            errors.extend(errs)
        return gid, {
            "group_id": gid,
            "results": results,
            "llm_ok": llm_ok,
            "fallback": max(0, len(results) - llm_ok),
            "errors": errors[:4],
        }

    if not gids:
        return {}
    with ThreadPoolExecutor(max_workers=min(concurrency, len(gids))) as pool:
        futs = {pool.submit(work_group, gid): gid for gid in gids}
        done = 0
        for fut in as_completed(futs):
            gid, payload = fut.result()
            out[gid] = payload
            done += 1
            if progress:
                n_people = sum(len(v.get("results") or []) for v in out.values())
                progress(
                    {
                        "phase": "audience",
                        "completed_groups": done,
                        "total_groups": len(gids),
                        "completed_audiences": n_people,
                        "message": f"观众评分 {done}/{len(gids)} 组（{n_people} 人）",
                    }
                )
    return out


# ── Group leader reduce ─────────────────────────────────────────────────────


def _top_list(items: list[Any], *, limit: int = 6) -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    for it in items:
        if isinstance(it, dict):
            s = str(it.get("text") or it.get("issue") or "").strip()
        else:
            s = str(it or "").strip()
        if not s:
            continue
        s = _excerpt(s, 80)
        counts[s] = counts.get(s, 0) + 1
    ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return [{"text": k, "count": v} for k, v in ordered[:limit]]


def _stats_from_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    n = max(1, len(results))
    avg = lambda k: round(sum(float(r.get(k) or 0) for r in results) / n, 2) if results else 0.0
    cont = sum(1 for r in results if r.get("continue_watch"))
    return {
        "sample_size": len(results),
        "avg_score": round(avg("score"), 2),
        "avg_hook": round(avg("hook_score"), 2),
        "avg_pacing": round(avg("pacing_score"), 2),
        "avg_logic": round(avg("logic_score"), 2),
        "avg_voice": round(avg("voice_score"), 2),
        "continue_count": cont,
        "continue_rate": round(cont / len(results), 3) if results else 0.0,
    }


def _leader_system() -> str:
    return (
        "你是短剧/小说的观众小组长 Agent（group_leader）。你负责汇总本组观众的轻量评分，"
        "提炼共识/分歧、Top 毒点/爽点，并给出能定位到具体集/章/场/场景/镜头ID的修改建议。"
        "禁止编造不存在的目标ID。只输出一个 JSON 对象，不要 Markdown。" + THINK_BAN
    )


def _leader_user(
    group_id: str,
    group_name: str,
    results: list[dict[str, Any]],
    manifest: dict[str, Any],
    digest: str,
    catalog: str,
) -> str:
    stats = _stats_from_results(results)
    compact = [
        {
            "id": r.get("audience_id"),
            "continue": r.get("continue_watch"),
            "score": r.get("score"),
            "hook": r.get("hook_score"),
            "pacing": r.get("pacing_score"),
            "logic": r.get("logic_score"),
            "voice_score": r.get("voice_score"),
            "voice_issues": r.get("voice_issues"),
            "toxins": r.get("toxins"),
            "highlights": r.get("highlights"),
            "comment": r.get("comment"),
        }
        for r in results
    ]
    return (
        f"【小组】{group_id} · {group_name}\n"
        f"【本组统计】{json.dumps(stats, ensure_ascii=False)}\n"
        f"【待审内容摘要】\n{digest}\n\n"
        f"【可定位目标ID目录】\n{catalog}\n\n"
        f"【本组观众结果】\n{json.dumps(compact, ensure_ascii=False)}\n\n"
        "输出 JSON：\n"
        '{"summary":"本组一句话结论","consensus":["共识1","共识2"],"divergence":["分歧1","分歧2"],'
        '"top_poisons":[{"text":"毒点","count":3}],"top_highlights":[{"text":"爽点","count":3}],'
        '"suggestions":[{"target_id":"必须是目录里的ID","issue_type":"拖沓|缺钩子|反转弱|人设崩|逻辑漏洞|毒点|声音出戏|年龄不符|旁白干|音色串角|口型不同步|混音压人声",'
        '"severity":"high|medium|low","issue":"问题","suggestion":"具体可执行的修改建议"}]}\n'
        "suggestions 给 1-4 条，target_id 必须来自目录；毒点/爽点各 1-5 条。"
        "若有声音问题（声音出戏/年龄不符/旁白干/音色串角/口型不同步/混音压人声）必须单独列一条 suggestion，"
        "建议写明：人工抽听确认后只重生成配音/旁白/混音，不重写剧情画面，并把下游已生成片标记 stale。只输出 JSON。"
    )


def _fallback_leader(group_id: str, group_name: str, results: list[dict[str, Any]], manifest: dict[str, Any]) -> dict[str, Any]:
    stats = _stats_from_results(results)
    idx = target_index(manifest)
    default_tid = next(iter(idx.keys()), "")
    if manifest.get("project_type") == FORMAT_SHORT_DRAMA:
        eps = manifest.get("episodes") or []
        if eps:
            scenes = (eps[0].get("scenes") or [])
            if scenes:
                default_tid = scenes[0].get("scene_id") or default_tid
    toxins = _top_list([x for r in results for x in (r.get("toxins") or [])], limit=5)
    highlights = _top_list([x for r in results for x in (r.get("highlights") or [])], limit=5)
    voice_top = _top_list([x for r in results for x in (r.get("voice_issues") or [])], limit=5)
    suggestions = []
    voice_kw = ("声音出戏", "年龄不符", "旁白干", "音色串角", "口型", "混音", "配音硬质检", "配音缺失", "Voice Bible")
    if voice_top:
        vtxt = voice_top[0]["text"]
        if "旁白" in vtxt or "旁白干" in vtxt:
            vtype = "旁白干"
        elif "年龄" in vtxt:
            vtype = "年龄不符"
        elif "串角" in vtxt or "混音" in vtxt or "口型" in vtxt:
            vtype = "音色串角" if "串角" in vtxt else ("口型不同步" if "口型" in vtxt else "混音压人声")
        else:
            vtype = "声音出戏"
        # 尝试把 voice 问题定位到具体镜头 ID
        import re as _re
        m = _re.search(r"E\d+_S\d+_\d+|E\d+_S\d+|E\d+", vtxt)
        vtid = m.group(0) if (m and m.group(0) in idx) else default_tid
        suggestions.append(
            {
                "target_id": vtid,
                "issue_type": vtype,
                "severity": "high" if stats.get("avg_voice", 10) < 6.0 or stats["continue_rate"] < 0.5 else "medium",
                "issue": vtxt,
                "suggestion": (
                    f"声音问题「{vtxt}」：人工抽听确认后，仅重生成对应配音/旁白/混音（Voice Library 锁声线、DSP后处理、硬质检），"
                    "不改剧情画面；生成新版本并把下游已出片/合集/成片标 stale。"
                ),
                "needs_human_confirm": True,
                "regenerate_scope": "voice",
                "stale_downstream": True,
            }
        )
    if toxins and default_tid and (not voice_top or toxins[0]["text"] != voice_top[0]["text"]):
        suggestions.append(
            {
                "target_id": default_tid,
                "issue_type": "毒点",
                "severity": "high" if stats["continue_rate"] < 0.5 else "medium",
                "issue": toxins[0]["text"],
                "suggestion": f"优先处理「{toxins[0]['text']}」：压缩铺垫、提前冲突/钩子，保留锁定资产与连续性字段。",
            }
        )
    return {
        "group_id": group_id,
        "group_name": group_name,
        **stats,
        "summary": (
            f"均分 {stats['avg_score']}，继续观看率 {round(stats['continue_rate'] * 100)}%，声音均分 {stats.get('avg_voice', 0)}；"
            f"主要毒点：{toxins[0]['text'] if toxins else '未集中'}。"
        ),
        "consensus": [f"共性毒点：{toxins[0]['text']}"] if toxins else [],
        "voice_consensus": [f"共性声音问题：{voice_top[0]['text']}"] if voice_top else [],
        "divergence": [],
        "top_poisons": toxins,
        "top_highlights": highlights,
        "suggestions": suggestions,
        "source": "fallback",
    }


def _normalize_leader(
    raw: dict[str, Any],
    *,
    group_id: str,
    group_name: str,
    results: list[dict[str, Any]],
    manifest: dict[str, Any],
) -> dict[str, Any]:
    fb = _fallback_leader(group_id, group_name, results, manifest)
    idx = target_index(manifest)
    stats = _stats_from_results(results)
    if not isinstance(raw, dict) or not raw:
        return fb
    suggestions: list[dict[str, Any]] = []
    for s in raw.get("suggestions") or []:
        if not isinstance(s, dict):
            continue
        tid = str(s.get("target_id") or s.get("id") or "").strip()
        if not tid:
            # try target object numbers
            if s.get("scene_id"):
                tid = str(s.get("scene_id"))
            elif s.get("shot_id"):
                tid = str(s.get("shot_id"))
            elif s.get("chapter"):
                tid = f"CH{int(s.get('chapter')):03d}"
        if tid and tid not in idx:
            # accept scene_no/episode for drama and normalize
            if manifest.get("project_type") == FORMAT_SHORT_DRAMA and s.get("scene_no"):
                ep = int(s.get("episode") or 1)
                tid = f"E{ep:02d}_S{int(s['scene_no']):02d}"
        if not tid or tid not in idx:
            continue
        meta = idx[tid]
        suggestions.append(
            {
                "target_id": tid,
                "level": meta.get("level"),
                "episode": meta.get("episode"),
                "scene_id": meta.get("scene_id"),
                "scene_no": meta.get("scene_no"),
                "shot_id": meta.get("shot_id"),
                "chapter": meta.get("chapter"),
                "issue_type": str(s.get("issue_type") or "毒点").strip(),
                "severity": str(s.get("severity") or "medium").strip(),
                "issue": _excerpt(s.get("issue") or s.get("reason") or "", 180),
                "suggestion": _excerpt(s.get("suggestion") or s.get("advice") or "", 400),
                **(
                    {
                        "needs_human_confirm": True,
                        "regenerate_scope": "voice",
                        "stale_downstream": True,
                    }
                    if _is_voice_issue_type(s.get("issue_type"))
                    else {}
                ),
            }
        )
    poisons = _clean_top_items(raw.get("top_poisons")) or fb["top_poisons"]
    highlights = _clean_top_items(raw.get("top_highlights")) or fb["top_highlights"]
    out = {
        "group_id": group_id,
        "group_name": group_name,
        **stats,
        "summary": _excerpt(raw.get("summary") or raw.get("conclusion") or fb["summary"], 260),
        "consensus": _clean_str_list(raw.get("consensus"), limit=5, item_len=140) or fb["consensus"],
        "divergence": _clean_str_list(raw.get("divergence"), limit=5, item_len=140),
        "top_poisons": poisons,
        "top_highlights": highlights,
        "suggestions": suggestions[:5] or fb["suggestions"],
        "source": "llm",
    }
    return out


def _clean_top_items(v: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, (list, tuple)):
        return out
    for item in v:
        if isinstance(item, dict):
            s = str(item.get("text") or item.get("issue") or item.get("name") or "").strip()
            try:
                c = int(item.get("count") or 1)
            except (TypeError, ValueError):
                c = 1
        else:
            s = str(item or "").strip()
            c = 1
        if not s:
            continue
        s = _excerpt(s, 80)
        if any(x["text"] == s for x in out):
            continue
        out.append({"text": s, "count": max(1, c)})
        if len(out) >= 6:
            break
    return out


def summarize_leaders(
    results_by_group: dict[str, dict[str, Any]],
    manifest: dict[str, Any],
    *,
    llm_factory: Callable[[str], Any],
    concurrency: int = 5,
    use_llm: bool = True,
    progress: Callable[[dict[str, Any]], None] | None = None,
) -> list[dict[str, Any]]:
    digest = manifest_digest(manifest)
    catalog = _target_catalog_text(manifest)
    gname_by_id = {g["id"]: g["name"] for g in GROUPS}
    concurrency = max(1, min(10, int(concurrency or 5)))
    gids = sorted(results_by_group.keys())
    leaders: dict[str, dict[str, Any]] = {}

    def work(gid: str) -> tuple[str, dict[str, Any]]:
        results = results_by_group.get(gid, {}).get("results") or []
        gname = gname_by_id.get(gid, gid)
        raw: dict[str, Any] = {}
        if use_llm:
            try:
                # 组长汇总：路由/审核聚合角色（decision-model 优先，不可用回退 glm/kimi/本地）
                llm = llm_factory("routing")
                raw = _call_json(
                    llm,
                    _leader_system(),
                    _leader_user(gid, gname, results, manifest, digest, catalog),
                    temperature=0.35,
                    max_tokens=1800,
                )
            except Exception:
                raw = {}
        return gid, _normalize_leader(raw, group_id=gid, group_name=gname, results=results, manifest=manifest)

    if not gids:
        return []
    with ThreadPoolExecutor(max_workers=min(concurrency, len(gids))) as pool:
        futs = {pool.submit(work, gid): gid for gid in gids}
        done = 0
        for fut in as_completed(futs):
            gid, leader = fut.result()
            leaders[gid] = leader
            done += 1
            if progress:
                progress(
                    {
                        "phase": "leaders",
                        "completed_leaders": done,
                        "total_leaders": len(gids),
                        "message": f"小组长汇总 {done}/{len(gids)}",
                    }
                )
    return [leaders[g] for g in sorted(leaders.keys())]


# ── Director final synthesis ────────────────────────────────────────────────


def _director_system() -> str:
    return (
        "你是「妙笔生影」的 audience_director 总控终审 Agent。你汇总 10 个观众小组的结果，"
        "判断项目是爆款/平庸/回炉，定位最需要优先修改的集/章/场/场景/镜头，区分保留项与可改项，"
        "并给出严格可执行、可局部落地的改写方向。禁止编造目标ID，只能引用目录中的ID。"
        "只输出一个 JSON 对象，不要 Markdown。" + THINK_BAN
    )


def _director_user(
    leaders: list[dict[str, Any]],
    manifest: dict[str, Any],
    digest: str,
    catalog: str,
    *,
    mean_score: float,
    continue_rate: float,
) -> str:
    slim = [
        {
            "group": l.get("group_name"),
            "avg_score": l.get("avg_score"),
            "continue_rate": l.get("continue_rate"),
            "avg_hook": l.get("avg_hook"),
            "avg_pacing": l.get("avg_pacing"),
            "avg_logic": l.get("avg_logic"),
            "avg_voice": l.get("avg_voice"),
            "voice_consensus": l.get("voice_consensus"),
            "summary": l.get("summary"),
            "consensus": l.get("consensus"),
            "divergence": l.get("divergence"),
            "top_poisons": l.get("top_poisons"),
            "top_highlights": l.get("top_highlights"),
            "suggestions": l.get("suggestions"),
        }
        for l in leaders
    ]
    voice_vals = [float(l.get("avg_voice") or 0) for l in leaders if l.get("avg_voice") is not None]
    avg_voice = round(sum(voice_vals) / len(voice_vals), 2) if voice_vals else None
    return (
        f"【项目类型】{manifest.get('project_type_label')}（{manifest.get('project_type')}）\n"
        f"【观众统计】均分={mean_score:.2f}/10，继续观看率={round(continue_rate * 100)}%，声音均分={avg_voice if avg_voice is not None else '—'}\n"
        f"【待审内容摘要】\n{digest}\n\n"
        f"【可定位目标ID目录】\n{catalog}\n\n"
        f"【10位小组长汇总】\n{json.dumps(slim, ensure_ascii=False)}\n\n"
        "输出 JSON：\n"
        '{"summary":"总体一句话结论","verdict":"爆款|平庸|回炉","director_score":0-10的数字,'
        '"completion_tendency":"高/中/低及理由","interaction_tendency":"高/中/低及理由",'
        '"priority_targets":[{"target_id":"目录中的ID","issue_type":"拖沓|缺钩子|反转弱|人设崩|逻辑漏洞|毒点|声音出戏|年龄不符|旁白干|音色串角|口型不同步|混音压人声",'
        '"severity":"high|medium|low","reason":"为什么这里有问题","suggestion":"具体修改方向"}],'
        '"rewrite_advice":[{"target_id":"目录中的ID","instruction":"给改写Agent的局部改写指令"}],'
        '"issue_types":["拖沓","缺钩子"],"keep_items":["必须保留的元素"],"editable_items":["允许修改的元素"]}\n'
        "priority_targets 给 1-5 个（按优先级排序），必须指向具体目标ID；"
        "若是短剧，target_id 必须是集/场景/镜头ID；若是短篇/长篇，必须是章节ID或OUTLINE。"
        "【声音问题处理硬规则】若存在「声音出戏/年龄不符/旁白干/音色串角/口型不同步/混音压人声」，"
        "必须单独列出并写明：先人工抽听确认，再仅重生成配音/旁白/混音（锁定 voice_id/ref_audio，DSP 后处理+硬质检），"
        "不重写画面/剧情；产出新版本后把下游已生成片/合集/成片标 stale。"
        "verdict 只能是 爆款、平庸、回炉 三者之一。只输出 JSON。"
    )


def _derive_priority_targets_from_leaders(leaders: list[dict[str, Any]], manifest: dict[str, Any]) -> list[dict[str, Any]]:
    idx = target_index(manifest)
    counts: dict[str, dict[str, Any]] = {}
    for l in leaders:
        for s in l.get("suggestions") or []:
            tid = str(s.get("target_id") or "")
            if tid not in idx:
                continue
            row = counts.setdefault(
                tid,
                {
                    "target_id": tid,
                    "level": idx[tid].get("level"),
                    "episode": idx[tid].get("episode"),
                    "scene_id": idx[tid].get("scene_id"),
                    "scene_no": idx[tid].get("scene_no"),
                    "shot_id": idx[tid].get("shot_id"),
                    "chapter": idx[tid].get("chapter"),
                    "issue_type": s.get("issue_type") or "毒点",
                    "severity": s.get("severity") or "medium",
                    "reason": s.get("issue") or "",
                    "suggestion": s.get("suggestion") or "",
                    **(
                        {
                            "needs_human_confirm": True,
                            "regenerate_scope": "voice",
                            "stale_downstream": True,
                        }
                        if _is_voice_issue_type(s.get("issue_type"))
                        else {}
                    ),
                    "votes": 0,
                },
            )
            row["votes"] += 1
            if (s.get("suggestion") or "") and len(str(s.get("suggestion"))) > len(str(row.get("suggestion") or "")):
                row["suggestion"] = s.get("suggestion") or ""
    sev_rank = {"high": 3, "medium": 2, "low": 1}
    rows = sorted(
        counts.values(),
        key=lambda r: (-int(r.get("votes") or 0), -sev_rank.get(str(r.get("severity") or "medium"), 2)),
    )
    if not rows:
        # pick a sensible default target
        tid = ""
        if manifest.get("project_type") == FORMAT_SHORT_DRAMA:
            eps = manifest.get("episodes") or []
            scenes = (eps[0].get("scenes") or []) if eps else []
            tid = (scenes[0].get("scene_id") if scenes else "") or (f"E{int(eps[0].get('episode') or 1):02d}" if eps else "")
            reason = "观众注意力/钩子需要前置，建议优先检查本场开场与结尾钩子"
            suggestion = "压缩解释性台词，把冲突/钩子提前到前 1-2 个镜头；保留锁定资产、时段光线、构图站位与连续性字段。"
            issue_type = "缺钩子"
        else:
            chs = manifest.get("chapters") or []
            tid = (chs[0].get("target_id") if chs else "") or "OUTLINE"
            reason = "开篇钩子/信息密度不足，建议优先检查第一章"
            suggestion = "强化开篇冲突与章末钩子，保留人物设定与核心主线。"
            issue_type = "缺钩子"
        if tid in idx:
            rows = [
                {
                    "target_id": tid,
                    "level": idx[tid].get("level"),
                    "episode": idx[tid].get("episode"),
                    "scene_id": idx[tid].get("scene_id"),
                    "scene_no": idx[tid].get("scene_no"),
                    "shot_id": idx[tid].get("shot_id"),
                    "chapter": idx[tid].get("chapter"),
                    "issue_type": issue_type,
                    "severity": "high" if manifest.get("project_type") == FORMAT_SHORT_DRAMA else "medium",
                    "reason": reason,
                    "suggestion": suggestion,
                    "votes": 1,
                }
            ]
    for r in rows:
        r.pop("votes", None)
    return rows[:5]


def _normalize_director(
    raw: dict[str, Any],
    leaders: list[dict[str, Any]],
    manifest: dict[str, Any],
    *,
    mean_score: float,
    continue_rate: float,
) -> dict[str, Any]:
    idx = target_index(manifest)
    fb_targets = _derive_priority_targets_from_leaders(leaders, manifest)
    raw = raw if isinstance(raw, dict) else {}
    verdict_raw = str(raw.get("verdict") or "").strip()
    if "爆款" in verdict_raw:
        verdict = "爆款"
    elif "回炉" in verdict_raw or "重做" in verdict_raw or "重写" in verdict_raw:
        verdict = "回炉"
    elif verdict_raw:
        verdict = "平庸"
    else:
        verdict = "爆款" if mean_score >= 7.5 and continue_rate >= 0.65 else ("回炉" if mean_score < 5.8 or continue_rate < 0.35 else "平庸")
    director_score = _clamp_score(raw.get("director_score"), mean_score) if raw else mean_score
    # 综合分 = 观众均分 70% + 总控评判 30%（无总控输出时等同观众均分）
    overall = round(mean_score * 0.7 + director_score * 0.3, 1) if raw else round(mean_score, 1)
    targets: list[dict[str, Any]] = []
    advice_by_tid: dict[str, str] = {}
    for a in raw.get("rewrite_advice") or []:
        if isinstance(a, dict):
            tid = str(a.get("target_id") or "").strip()
            if tid in idx:
                advice_by_tid[tid] = _excerpt(a.get("instruction") or a.get("suggestion") or "", 600)
    for t in raw.get("priority_targets") or []:
        if not isinstance(t, dict):
            continue
        tid = str(t.get("target_id") or t.get("id") or "").strip()
        if not tid:
            if t.get("shot_id"):
                tid = str(t.get("shot_id"))
            elif t.get("scene_id"):
                tid = str(t.get("scene_id"))
            elif t.get("chapter"):
                tid = f"CH{int(t.get('chapter')):03d}"
            elif t.get("episode"):
                tid = f"E{int(t.get('episode')):02d}"
        if not tid or tid not in idx:
            continue
        meta = idx[tid]
        issue_type = str(t.get("issue_type") or "毒点").strip()
        reason = _excerpt(t.get("reason") or t.get("issue") or "", 260)
        suggestion = _excerpt(t.get("suggestion") or "", 500)
        instruction = advice_by_tid.get(tid) or _excerpt(t.get("suggestion") or "", 600)
        voice_like = _is_voice_issue_type(issue_type) or _is_voice_issue_type(reason)
        if voice_like:
            if not any(k in issue_type for k in VOICE_ISSUE_TYPES):
                issue_type = _voice_issue_type_for(reason + " " + issue_type)
            if "人工" not in suggestion:
                suggestion = (suggestion + "；" if suggestion else "") + "需人工抽听确认后仅重生成配音/旁白/混音并标下游 stale"
            if "人工" not in instruction:
                instruction = (instruction + "；" if instruction else "") + "人工确认后重生成配音/旁白/混音、产出新版本并标下游 stale，不改画面剧情"
        item = {
            "target_id": tid,
            "level": meta.get("level"),
            "episode": meta.get("episode"),
            "scene_id": meta.get("scene_id"),
            "scene_no": meta.get("scene_no"),
            "shot_id": meta.get("shot_id"),
            "chapter": meta.get("chapter"),
            "issue_type": issue_type,
            "severity": str(t.get("severity") or "medium").strip().lower(),
            "reason": reason,
            "suggestion": suggestion,
            "instruction": instruction,
            **(
                {"needs_human_confirm": True, "regenerate_scope": "voice", "stale_downstream": True}
                if voice_like
                else {}
            ),
        }
        if item["severity"] not in {"high", "medium", "low"}:
            item["severity"] = "medium"
        if not any(x["target_id"] == tid for x in targets):
            targets.append(item)
    if not targets:
        targets = [
            {
                **t,
                "instruction": advice_by_tid.get(t["target_id"]) or t.get("suggestion") or "",
                **(
                    {"needs_human_confirm": True, "regenerate_scope": "voice", "stale_downstream": True}
                    if _is_voice_issue_type(t.get("issue_type"))
                    else {}
                ),
            }
            for t in fb_targets
        ]
    # 无论模型是否输出声音项，只要观众/启发式发现声音问题，强制补入总控 priority_targets（人工确认后重生成新版本）
    has_voice_target = any(_is_voice_issue_type(t.get("issue_type")) for t in targets)
    if manifest.get("project_type") == FORMAT_SHORT_DRAMA and not has_voice_target:
        v_voice_elems: list[str] = []
        for l in leaders:
            v_voice_elems.extend(l.get("voice_consensus") or [])
            for p in l.get("top_poisons") or []:
                if _is_voice_issue_type(p.get("text")):
                    v_voice_elems.append(str(p.get("text") or ""))
        if v_voice_elems:
            vtid = next((t.get("target_id") for t in fb_targets if _is_voice_issue_type(t.get("issue_type"))), None)
            if not vtid:
                vtid = next(iter(idx.keys()), "")
            if vtid:
                vtxt = v_voice_elems[0]
                targets.append({
                    "target_id": vtid,
                    "level": idx[vtid].get("level"),
                    "episode": idx[vtid].get("episode"),
                    "scene_id": idx[vtid].get("scene_id"),
                    "scene_no": idx[vtid].get("scene_no"),
                    "shot_id": idx[vtid].get("shot_id"),
                    "chapter": idx[vtid].get("chapter"),
                    "issue_type": _voice_issue_type_for(vtxt),
                    "severity": "high",
                    "reason": _excerpt(vtxt, 260),
                    "suggestion": "人工抽听确认后，仅重生成对应配音/旁白/混音（锁定声线+DSP后处理+硬质检），产出新版本并标下游 stale。",
                    "instruction": "人工确认后重生成配音/旁白/混音、产出新版本并标下游 stale，不改画面剧情。",
                    "needs_human_confirm": True,
                    "regenerate_scope": "voice",
                    "stale_downstream": True,
                })
    # global top toxins/highlights = counts across groups + audience raw via leaders
    poison_tally: dict[str, int] = {}
    hi_tally: dict[str, int] = {}
    for l in leaders:
        for item in l.get("top_poisons") or []:
            txt = str(item.get("text") or "").strip()
            if txt:
                poison_tally[txt] = poison_tally.get(txt, 0) + int(item.get("count") or 1)
        for item in l.get("top_highlights") or []:
            txt = str(item.get("text") or "").strip()
            if txt:
                hi_tally[txt] = hi_tally.get(txt, 0) + int(item.get("count") or 1)
    top_poisons = [{"text": k, "count": v} for k, v in sorted(poison_tally.items(), key=lambda kv: (-kv[1], kv[0]))[:8]]
    top_highlights = [{"text": k, "count": v} for k, v in sorted(hi_tally.items(), key=lambda kv: (-kv[1], kv[0]))[:8]]
    return {
        "summary": _excerpt(raw.get("summary") or "", 500) or (
            f"综合 {overall}/10，继续观看率 {round(continue_rate * 100)}%，判定：{verdict}。"
        ),
        "verdict": verdict,
        "verdict_label": {"爆款": "爆款潜质", "平庸": "平庸可优化", "回炉": "建议回炉"}[verdict],
        "director_score": director_score,
        "overall_score": overall,
        "completion_tendency": _excerpt(raw.get("completion_tendency") or "", 220)
        or ("高" if overall >= 7.5 else ("中" if overall >= 6.0 else "低")),
        "interaction_tendency": _excerpt(raw.get("interaction_tendency") or "", 220)
        or ("高" if continue_rate >= 0.6 else ("中" if continue_rate >= 0.4 else "低")),
        "priority_targets": targets[:6],
        "issue_types": _clean_str_list(raw.get("issue_types"), limit=8, item_len=30)
        or sorted({t.get("issue_type") for t in targets if t.get("issue_type")}),
        "keep_items": _clean_str_list(raw.get("keep_items"), limit=10, item_len=120)
        or ["已锁角色/场景资产（face_id/scene_id/voice_id/ref_images）", "画幅/画风/核心设定/人物弧光", "场景连续性、光线时段、构图站位字段"],
        "editable_items": _clean_str_list(raw.get("editable_items"), limit=10, item_len=120)
        or ["台词", "画面/动作描述", "局部节奏与钩子", "情绪与表演提示", "配音/旁白/混音（声音问题需人工抽听确认后重生成新版本，标下游 stale）"],
        "top_poisons": top_poisons,
        "top_highlights": top_highlights,
        "source": "llm" if raw else "fallback",
        "raw_director": raw if raw else {},
    }


def synthesize_director(
    leaders: list[dict[str, Any]],
    results_by_group: dict[str, dict[str, Any]],
    manifest: dict[str, Any],
    *,
    llm_factory: Callable[[str], Any],
    use_llm: bool = True,
) -> dict[str, Any]:
    all_results = [r for g in results_by_group.values() for r in (g.get("results") or [])]
    agg = _stats_from_results(all_results)
    mean_score = float(agg.get("avg_score") or 0.0)
    continue_rate = float(agg.get("continue_rate") or 0.0)
    digest = manifest_digest(manifest, max_chars=5200)
    catalog = _target_catalog_text(manifest)
    raw: dict[str, Any] = {}
    if use_llm:
        try:
            # 总控终审：复杂/长文/总控角色（glm-5.4 / kimi-k3.1-pro 优先，回退本地）
            llm = llm_factory("complex")
            raw = _call_json(
                llm,
                _director_system(),
                _director_user(
                    leaders,
                    manifest,
                    digest,
                    catalog,
                    mean_score=mean_score,
                    continue_rate=continue_rate,
                ),
                temperature=0.25,
                max_tokens=2400,
            )
        except Exception:
            raw = {}
    out = _normalize_director(
        raw,
        leaders,
        manifest,
        mean_score=mean_score,
        continue_rate=continue_rate,
    )
    out.update(
        {
            "audience_avg_score": round(mean_score, 2),
            "overall_score": out.get("overall_score") if out.get("overall_score") is not None else round(mean_score, 1),
            "continue_rate": round(continue_rate, 3),
            "continue_watch_rate": round(continue_rate * 100, 1),
            "avg_hook": agg.get("avg_hook"),
            "avg_pacing": agg.get("avg_pacing"),
            "avg_logic": agg.get("avg_logic"),
            "avg_voice": agg.get("avg_voice"),
            "voice_issue_count": sum(len(r.get("voice_issues") or []) for r in all_results),
            "voice_issues_top": _top_list([x for r in all_results for x in (r.get("voice_issues") or [])], limit=8),
            "voice_regeneration_policy": "声音问题需人工抽听确认后，仅重生成配音/旁白/混音并产出新版本，标下游 stale",
            "audience_count": len(all_results),
            "groups": [
                {
                    **l,
                    "top_poisons": l.get("top_poisons") or [],
                    "top_highlights": l.get("top_highlights") or [],
                }
                for l in leaders
            ],
        }
    )
    return out


# ── Proposal / rewrite helpers ──────────────────────────────────────────────


def _llm_propose_short_drama(
    scene: dict[str, Any],
    epi: dict[str, Any],
    manifest: dict[str, Any],
    shot_id: str | None,
    instruction: str,
    llm: Any,
) -> dict[str, Any]:
    pos = manifest.get("positioning") or {}
    target_shots = [sh for sh in scene.get("shots") or [] if not shot_id or sh.get("shot_id") == shot_id]
    if shot_id and not target_shots:
        raise ValueError(f"找不到镜头 {shot_id}")
    keep = {}
    for sh in target_shots:
        keep[sh.get("shot_id")] = {
            "shot_id": sh.get("shot_id"),
            "shot_no": sh.get("shot_no"),
            "target_sec": sh.get("target_sec"),
            "framing": sh.get("framing"),
            "performance_type": sh.get("performance_type"),
            "scene_need": sh.get("scene_need"),
            "shot_size": sh.get("shot_size"),
            "dialogue_mode": sh.get("dialogue_mode"),
            "audio_policy": sh.get("audio_policy"),
            "cast": sh.get("cast"),
            "speakers": sh.get("speakers"),
            "listeners": sh.get("listeners"),
            "composition_layout": sh.get("composition_layout"),
            "continuity": sh.get("continuity"),
            "needs_lipsync": sh.get("needs_lipsync"),
            "lipsync_target": sh.get("lipsync_target"),
            "start_pose_en": sh.get("start_pose_en"),
            "end_pose_en": sh.get("end_pose_en"),
        }
    system = (
        "你是短剧逐场剧本的精修编剧（local rewrite）。只对指定场景/镜头做局部定向改写，"
        "解决观众指出的毒点/节奏/钩子问题。必须严格保留所有锁定字段，禁止换人、换衣、换场景、跳轴、改时长。"
        "只输出一个 JSON 对象，不要 Markdown。" + THINK_BAN
    )
    user = (
        f"【项目】《{pos.get('title') or ''}》 类型：{pos.get('genre') or ''} 画幅：{pos.get('aspect') or ''} 风格：{pos.get('style') or ''}\n"
        f"【第{epi.get('episode')}集】{epi.get('title') or ''}｜底稿：{json.dumps(epi.get('draft') or {}, ensure_ascii=False)}\n"
        f"【场景上下文】场{scene.get('scene_no')} scene_id={scene.get('scene_id')} 地点={scene.get('location')} "
        f"时段={scene.get('time_of_day')} 光线={scene.get('lighting')} 构图站位={scene.get('composition_layout')} "
        f"场摘要={scene.get('summary')}\n"
        f"【锁定字段（必须原样保留，不得改）】\n{json.dumps(keep, ensure_ascii=False)}\n"
        f"【待改原场景】\n{json.dumps(scene, ensure_ascii=False)}\n"
        f"【观众/总控修改指令】\n{instruction or '增强冲突与钩子，压缩解释性台词，让节奏更紧。'}\n\n"
        "只允许修改每个镜头的这些字段：dialogue（台词）、visual（中文画面/动作）、action_desc_en（英文画面提示）、"
        "emotion（情绪）、ambient_sfx（环境音）、body_motion_en（连续动作）、camera_motion_en（机位）。\n"
        "硬约束：\n"
        "1) 场景数量、场景顺序、scene_id、location、time_of_day、光线、composition_layout、continuity 全部不变；\n"
        "2) 镜头数量、shot_id、target_sec（3–5秒）、framing、performance_type、scene_need、shot_size、dialogue_mode、"
        "audio_policy、cast、speakers、listeners、lipsync_target/needs_lipsync、start_pose_en/end_pose_en 全部不变；\n"
        "3) 原镜头有台词则新台词不能为空；原镜头无台词则保持无台词（需画外音改 visual/emotion 即可）；台词必须仍是原说话人说，"
        "长度与原台词接近（中文约 target_sec*4.5 字以内，不得超长）；\n"
        "4) 不得引入新角色/新场景/新服装/新设定；不得写数字UI/字幕/水印/乱码等文字元素；\n"
        "5) 只对指定镜头做实质改写（若指定 shot_id），其余镜头可原样返回。\n"
        f"输出 JSON：{{\"scene\":{{...改写后的完整场景对象，字段与待改原场景一致...}},\"change_summary\":\"一句话说明改了什么\"}}"
    )
    data = _call_json(llm, system, user, temperature=0.55, max_tokens=3200)
    new_scene = data.get("scene") if isinstance(data.get("scene"), dict) else {}
    return {"scene": new_scene, "change_summary": _excerpt(data.get("change_summary") or "", 240)}


EDITABLE_SCENE_FIELDS = ("summary",)
EDITABLE_SHOT_FIELDS = (
    "dialogue",
    "visual",
    "action_desc_en",
    "prompt",
    "emotion",
    "emotion_state",
    "ambient_sfx",
    "body_motion_en",
    "camera_motion_en",
)
LOCKED_SCENE_FIELDS = (
    "scene_no",
    "scene_id",
    "location",
    "time_of_day",
    "lighting",
    "composition_layout",
    "cast",
    "continuity",
)
LOCKED_SHOT_FIELDS = (
    "shot_id",
    "shot_no",
    "target_sec",
    "framing",
    "performance_type",
    "scene_need",
    "shot_size",
    "dialogue_mode",
    "audio_policy",
    "cast",
    "speakers",
    "listeners",
    "needs_lipsync",
    "lipsync_target",
    "start_pose_en",
    "end_pose_en",
    "composition_layout",
    "continuity",
    "scene_id",
    "scene_no",
    "gesture_level",
    "walk_stage",
    "walk_progression_split",
)


def _speech_char_limit(target_sec: Any, original_dialogue: str) -> int:
    try:
        sec = float(target_sec or 4)
    except (TypeError, ValueError):
        sec = 4.0
    return max(18, int(round(max(3.0, min(5.0, sec)) * 5.2)))


def merge_short_drama_scene_rewrite(
    orig_script_scene: dict[str, Any],
    llm_scene: dict[str, Any],
    *,
    scene_id: str,
    shot_id: str | None = None,
) -> tuple[dict[str, Any], list[str], list[str]]:
    """Merge LLM output into original scene, copying only editable fields.

    Returns (new_scene, applied_fields, warnings). Locked fields cannot drift.
    """
    new_scene = copy.deepcopy(orig_script_scene)
    new_scene["scene_id"] = scene_id
    applied: list[str] = []
    warnings: list[str] = []
    raw_shots = llm_scene.get("shots") if isinstance(llm_scene.get("shots"), list) else []
    by_id: dict[str, dict[str, Any]] = {}
    for i, sh in enumerate(raw_shots):
        if isinstance(sh, dict):
            if sh.get("shot_id"):
                by_id[str(sh["shot_id"])] = sh
            if i < len(orig_script_scene.get("shots") or []) and str(sh.get("shot_id") or "") == "":
                by_id[f"__idx_{i}"] = sh
    for field in EDITABLE_SCENE_FIELDS:
        if field in llm_scene and isinstance(llm_scene.get(field), str):
            val = str(llm_scene.get(field) or "").strip()
            if val and val != str(orig_script_scene.get(field) or ""):
                new_scene[field] = val
                applied.append(f"scene.{field}")
    orig_shots = orig_script_scene.get("shots") or []
    out_shots: list[dict[str, Any]] = []
    for i, osh in enumerate(orig_shots):
        nsh = copy.deepcopy(osh)
        osid = str(osh.get("shot_id") or "")
        if shot_id and osid != shot_id:
            out_shots.append(nsh)
            continue
        raw = by_id.get(osid) or by_id.get(f"__idx_{i}") or {}
        if not isinstance(raw, dict) or not raw:
            warnings.append(f"镜头 {osid} 未返回改写，保留原稿")
            out_shots.append(nsh)
            continue
        for field in EDITABLE_SHOT_FIELDS:
            if field not in raw:
                continue
            val_raw = raw.get(field)
            if field in {"dialogue", "voiceover_text"}:
                val = str(val_raw or "").strip()
                orig_dialogue = str(osh.get("dialogue") or "").strip()
                if orig_dialogue and not val:
                    warnings.append(f"{osid}: 原镜头有台词，模型返回空台词，已保留原台词")
                    continue
                if not orig_dialogue and val:
                    warnings.append(f"{osid}: 原镜头无台词，禁止新增台词，已忽略")
                    continue
                if val:
                    limit = _speech_char_limit(osh.get("target_sec"), orig_dialogue)
                    if len(val) > max(limit, int(len(orig_dialogue) * 1.4)):
                        warnings.append(f"{osid}: 新台词偏长（{len(val)}字 > {limit}字），已保留原台词")
                        continue
                if val != orig_dialogue:
                    nsh["dialogue"] = val
                    applied.append(f"{osid}.dialogue")
            else:
                val = str(val_raw or "").strip()
                if val and val != str(osh.get(field) or ""):
                    nsh[field] = val
                    applied.append(f"{osid}.{field}")
        # Ensure all locked fields remain identical to original by construction
        for lf in LOCKED_SHOT_FIELDS:
            if lf in osh:
                nsh[lf] = copy.deepcopy(osh[lf])
        out_shots.append(nsh)
    new_scene["shots"] = out_shots
    # Lock all scene-level structural fields explicitly
    for lf in LOCKED_SCENE_FIELDS:
        if lf in orig_script_scene:
            new_scene[lf] = copy.deepcopy(orig_script_scene[lf])
    new_scene["scene_id"] = scene_id
    return new_scene, applied, warnings


def _llm_propose_chapter(
    chapter: dict[str, Any],
    manifest: dict[str, Any],
    instruction: str,
    llm: Any,
) -> dict[str, Any]:
    pos = manifest.get("positioning") or {}
    sys = (
        "你是小说精修编辑。只对指定章节做局部改写，解决观众/总控指出的毒点、拖沓、钩子不足等问题。"
        "必须保留核心设定、人物关系与人物弧光、章数、章节编号与前后承接，不得新增/删除主要角色。"
        "只输出一个 JSON 对象，不要 Markdown。" + THINK_BAN
    )
    user = (
        f"【项目】《{pos.get('title') or ''}》 {manifest.get('project_type_label')}｜题材：{pos.get('genre') or ''}｜"
        f"定位：{_excerpt(pos.get('logline') or '', 240)}\n"
        f"【大纲摘要】{json.dumps((manifest.get('outline') or {}).get('architecture') or {}, ensure_ascii=False)[:1200]}\n"
        f"【第{chapter.get('number')}章】标题：{chapter.get('title') or ''}\n"
        f"【原章节正文】\n{_excerpt(chapter.get('text') or chapter.get('draft') or '', 9000)}\n"
        f"【修改指令】\n{instruction or '加强开篇冲突与章末钩子，压缩重复解释，保持人物与主线不变。'}\n\n"
        '输出 JSON：{"number":章号,"title":"章名（可沿用原题）","text":"完整改写后正文","summary":"一句话摘要",'
        '"change_summary":"本次改动摘要"}\n'
        "硬约束：章号不变；正文必须完整可用，不能只给片段；不得改变核心设定与人物弧光；只输出 JSON。"
    )
    data = _call_json(llm, sys, user, temperature=0.6, max_tokens=max(2400, min(8192, len(str(chapter.get("text") or "")) * 4)))
    return {
        "number": int(chapter.get("number") or 0),
        "title": _excerpt(data.get("title") or chapter.get("title") or "", 80),
        "text": str(data.get("text") or "").strip(),
        "summary": _excerpt(data.get("summary") or "", 400),
        "change_summary": _excerpt(data.get("change_summary") or "", 300),
    }


def _llm_propose_outline(
    novel: dict[str, Any],
    manifest: dict[str, Any],
    instruction: str,
    llm: Any,
) -> dict[str, Any]:
    pos = manifest.get("positioning") or {}
    ol = manifest.get("outline") or {}
    fmt = manifest.get("project_type")
    sys = (
        "你是小说/短篇大纲精修编辑。只改写大纲层面的钩子、冲突、节奏和章末悬念，"
        "不改核心设定、人物弧光与章节数量。只输出一个 JSON 对象，不要 Markdown。" + THINK_BAN
    )
    if fmt == FORMAT_SHORT_STORY:
        user = (
            f"【项目】《{pos.get('title') or ''}》 短篇｜题材：{pos.get('genre') or ''}\n"
            f"【当前大纲】\n{json.dumps(ol, ensure_ascii=False)[:6500]}\n"
            f"【修改指令】\n{instruction or '强化每章钩子与反转，压缩拖沓节拍，保留核心设定与人物弧光。'}\n\n"
            '输出 JSON：{"outline":{...新的短篇大纲对象：保持 chapter_plan 章数不变、每章含 number/title/focus/beats/hook...},'
            '"change_summary":"改动摘要"}\n只输出 JSON。'
        )
    else:
        user = (
            f"【项目】《{pos.get('title') or ''}》 长篇｜题材：{pos.get('genre') or ''}\n"
            f"【当前大纲】\n{json.dumps(ol, ensure_ascii=False)[:6500]}\n"
            f"【修改指令】\n{instruction or '强化开篇钩子、主线冲突与章末悬念，保留核心设定、人物弧光与既有章数。'}\n\n"
            '输出 JSON：{"chapter_plan":[{"number":章号,"title":"","focus":"本章核心事件","beats":["..."],"hook":"章末钩子"}],'
            '"architecture_note":"可空，对核心种子/风格的微调说明","change_summary":"改动摘要"}\n'
            "chapter_plan 必须覆盖当前已有规划/细纲的章号，不得新增或删除章号。只输出 JSON。"
        )
    data = _call_json(llm, sys, user, temperature=0.55, max_tokens=3200)
    return {
        "format": fmt,
        "outline": data.get("outline") if isinstance(data.get("outline"), dict) else {},
        "chapter_plan": data.get("chapter_plan") if isinstance(data.get("chapter_plan"), list) else [],
        "architecture_note": _excerpt(data.get("architecture_note") or "", 300),
        "change_summary": _excerpt(data.get("change_summary") or "", 300),
    }


def diff_structures(before: Any, after: Any, *, prefix: str = "", max_changes: int = 160) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []

    def walk(a: Any, b: Any, path: str) -> None:
        if len(changes) >= max_changes:
            return
        if type(a) is not type(b) and not (isinstance(a, (int, float)) and isinstance(b, (int, float))):
            changes.append({"path": path, "before": _excerpt(json.dumps(a, ensure_ascii=False) if not isinstance(a, str) else a, 300),
                            "after": _excerpt(json.dumps(b, ensure_ascii=False) if not isinstance(b, str) else b, 300)})
            return
        if isinstance(a, dict) and isinstance(b, dict):
            keys = list(dict.fromkeys(list(a.keys()) + list(b.keys())))
            for k in keys:
                # 注意：不能跳过 shots/scenes —— 短剧局部改写 99% 改的是镜头字段，
                # 之前跳过 shots 导致 diff.change_count 恒为 0、界面看不到改写效果。
                # 只忽略纯元数据（stale 标记等），让“改了什么”聚焦在内容字段上。
                if k in {"profiles", "stale", "stale_reason", "stale_at", "audience_rewrite", "confirmed", "confirmed_at", "strict_scene_bindings"}:
                    continue
                walk(a.get(k), b.get(k), f"{path}.{k}" if path else str(k))
        elif isinstance(a, list) and isinstance(b, list):
            if a == b:
                return
            if all(isinstance(x, dict) for x in a) and all(isinstance(x, dict) for x in b):
                # align by shot_id/chapter/number
                def key_of(x: dict[str, Any], i: int) -> str:
                    for k in ("shot_id", "chapter", "number", "target_id", "scene_id", "scene_no"):
                        if x.get(k) not in (None, ""):
                            return f"{k}={x.get(k)}"
                    return f"#{i}"
                bmap = {key_of(x, i): x for i, x in enumerate(b)}
                amap = {key_of(x, i): x for i, x in enumerate(a)}
                for k in list(dict.fromkeys(list(amap.keys()) + list(bmap.keys()))):
                    walk(amap.get(k), bmap.get(k), f"{path}[{k}]" if path else f"[{k}]")
            else:
                if a != b:
                    changes.append(
                        {
                            "path": path,
                            "before": _excerpt(json.dumps(a, ensure_ascii=False), 300),
                            "after": _excerpt(json.dumps(b, ensure_ascii=False), 300),
                        }
                    )
        else:
            if a != b:
                changes.append(
                    {
                        "path": path,
                        "before": _excerpt(a if isinstance(a, str) else json.dumps(a, ensure_ascii=False), 300),
                        "after": _excerpt(b if isinstance(b, str) else json.dumps(b, ensure_ascii=False), 300),
                    }
                )

    walk(before, after, prefix)
    return changes


def text_diff(before: str, after: str, *, max_lines: int = 120) -> str:
    a = str(before or "").splitlines()
    b = str(after or "").splitlines()
    lines = list(difflib.unified_diff(a, b, fromfile="before", tofile="after", lineterm="", n=1))
    if len(lines) > max_lines:
        return "\n".join(lines[:max_lines]) + f"\n…（共 {len(lines)} 行差异，已截断）"
    return "\n".join(lines)


def _resolve_target_for_rewrite(
    manifest: dict[str, Any],
    request: dict[str, Any],
) -> dict[str, Any]:
    """Normalize UI/API rewrite target; returns {mode, episodes/scenes/shots or chapters/outline/full}."""
    idx = target_index(manifest)
    fmt = manifest.get("project_type")
    scope = str(request.get("scope") or "local").strip().lower()
    if scope in {"full", "full_drama", "full_book", "all"}:
        if fmt == FORMAT_SHORT_DRAMA:
            return {"mode": "full_drama", "scope": "full"}
        if request.get("outline"):
            return {"mode": "outline", "scope": "full"}
        return {"mode": "full_book", "scope": "full"}
    tid = str(request.get("target_id") or "").strip()
    if tid and tid in idx:
        meta = idx[tid]
        if meta.get("level") == "scene":
            return {
                "mode": "scenes",
                "scope": "local",
                "episode": int(meta.get("episode") or 0),
                "scene_ids": [str(meta.get("scene_id") or tid)],
                "shot_id": "",
                "target_id": tid,
            }
        if meta.get("level") == "shot":
            return {
                "mode": "shots",
                "scope": "local",
                "episode": int(meta.get("episode") or 0),
                "scene_ids": [str(meta.get("scene_id") or "")],
                "shot_id": str(meta.get("shot_id") or tid),
                "target_id": tid,
            }
        if meta.get("level") == "episode":
            return {
                "mode": "episode",
                "scope": "local",
                "episode": int(meta.get("episode") or 0),
                "scene_ids": [],
                "target_id": tid,
            }
        if meta.get("level") == "chapter":
            return {"mode": "chapters", "scope": "local", "chapters": [int(meta.get("chapter") or 0)], "target_id": tid}
        if meta.get("level") == "outline":
            return {"mode": "outline", "scope": "local", "target_id": "OUTLINE"}
    if fmt == FORMAT_SHORT_DRAMA:
        ep = int(request.get("episode") or 0)
        scene_id = str(request.get("scene_id") or "").strip()
        scene_no = request.get("scene_no")
        shot_id = str(request.get("shot_id") or "").strip()
        if not ep and tid:
            m = re.match(r"E(\d+)", tid)
            if m:
                ep = int(m.group(1))
        if not ep:
            raise ValueError("短剧改写必须指定 episode（或 target_id 如 E01_S01）")
        if scene_id:
            if scene_id not in idx:
                raise ValueError(f"场景 {scene_id} 不在当前待审场景目录中")
            meta = idx[scene_id]
            return {
                "mode": "shots" if shot_id else "scenes",
                "scope": "local",
                "episode": ep,
                "scene_ids": [scene_id],
                "shot_id": shot_id,
                "target_id": shot_id or scene_id,
            }
        if scene_no:
            sid = f"E{ep:02d}_S{int(scene_no):02d}"
            if sid not in idx:
                raise ValueError(f"第{ep}集没有第{scene_no}场（{sid}）")
            return {
                "mode": "shots" if shot_id else "scenes",
                "scope": "local",
                "episode": ep,
                "scene_ids": [sid],
                "shot_id": shot_id,
                "target_id": shot_id or sid,
            }
        if shot_id:
            if shot_id not in idx:
                raise ValueError(f"镜头 {shot_id} 不在当前逐场剧本中")
            meta = idx[shot_id]
            return {
                "mode": "shots",
                "scope": "local",
                "episode": int(meta.get("episode") or ep),
                "scene_ids": [str(meta.get("scene_id") or "")],
                "shot_id": shot_id,
                "target_id": shot_id,
            }
        return {"mode": "episode", "scope": "local", "episode": ep, "scene_ids": [], "target_id": f"E{ep:02d}"}
    # novel
    if request.get("outline"):
        return {"mode": "outline", "scope": "local", "target_id": "OUTLINE"}
    chapters_req = request.get("chapters") or []
    if not chapters_req and request.get("chapter"):
        chapters_req = [int(request.get("chapter"))]
    if chapters_req:
        nums = sorted({int(n) for n in chapters_req if int(n or 0) > 0})
        missing = [n for n in nums if f"CH{n:03d}" not in idx]
        if missing:
            raise ValueError(f"章节不在当前待审目录中：{missing}")
        return {"mode": "chapters", "scope": "local", "chapters": nums, "target_id": f"CH{nums[0]:03d}"}
    raise ValueError("短篇/长篇改写必须指定 chapter / chapters 或 outline=true（或 scope=full）")


def build_rewrite_proposal(
    novel: dict[str, Any],
    proj: dict[str, Any] | None,
    manifest: dict[str, Any],
    request: dict[str, Any],
    *,
    llm_factory: Callable[[str], Any],
    proposal_id: str | None = None,
    baseline_run_id: str = "",
) -> dict[str, Any]:
    """Generate a human-confirmable rewrite proposal. Does NOT mutate novel/proj."""
    fmt = manifest.get("project_type")
    target = _resolve_target_for_rewrite(manifest, request)
    instruction = str(request.get("instruction") or "").strip()
    voice_only = bool(
        request.get("voice_only")
        or request.get("regenerate_voice")
        or _is_voice_issue_type(request.get("issue_type"))
        or (fmt == FORMAT_SHORT_DRAMA and instruction and any(k in instruction for k in ("重生成配音", "重录配音", "重生成旁白", "重新配音", "重新混音")))
    )
    proposal_id = proposal_id or f"prop_{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex[:6]}"
    now = _iso_now()
    base = {
        "proposal_id": proposal_id,
        "created_at": now,
        "project_type": fmt,
        "project_type_label": format_label(fmt),
        "target": target,
        "instruction": instruction,
        "baseline_run_id": baseline_run_id,
        "requires_confirmation": True,
        "applied": False,
        "locks_preserved": True,
        "keep_locks": [
            "face_id", "scene_id", "voice_id", "ref_images",
            "aspect/style", "core setting", "character arc",
        ],
    }
    if fmt == FORMAT_SHORT_DRAMA and voice_only:
        # 仅生成「声音重生成建议」：不改剧本文字/画面，人工确认后重生成配音/旁白/混音并标下游 stale
        eps_by_num = {int(e.get("episode") or 0): e for e in manifest.get("episodes") or []}
        mode = target["mode"]
        eps_to_do = sorted(eps_by_num.keys()) if mode == "full_drama" else [int(target.get("episode") or 0)]
        patch_eps: list[dict[str, Any]] = []
        affected_shots: list[dict[str, Any]] = []
        changes: list[dict[str, Any]] = []
        summaries: list[str] = []
        for ep in eps_to_do:
            epi = eps_by_num.get(ep)
            if not epi:
                raise ValueError(f"第{ep}集不在待审目录中")
            scene_ids = (
                [str(sc.get("scene_id") or "") for sc in epi.get("scenes") or []]
                if mode in {"full_drama", "episode"}
                else list(target.get("scene_ids") or [])
            )
            scene_ids = [s for s in scene_ids if s]
            shot_pick = target.get("shot_id") or None
            plan_shots: list[dict[str, Any]] = []
            for sc in epi.get("scenes") or []:
                if str(sc.get("scene_id") or "") not in scene_ids:
                    continue
                for sh in sc.get("shots") or []:
                    if shot_pick and str(sh.get("shot_id") or "") != shot_pick:
                        continue
                    row = {
                        "episode": ep,
                        "scene_id": str(sc.get("scene_id") or ""),
                        "shot_id": str(sh.get("shot_id") or ""),
                        "speaker": str(sh.get("speaker") or ""),
                        "voice_id": str(sh.get("voice_id") or sh.get("tts_voice") or ""),
                        "dialogue_mode": str(sh.get("dialogue_mode") or ""),
                        "needs_lipsync": bool(sh.get("needs_lipsync")),
                        "emotion": str(sh.get("emotion") or ""),
                        "text": _excerpt(str(sh.get("dialogue") or sh.get("voiceover_text") or ""), 90),
                        "action": "regenerate_voice_dsp_qc",
                    }
                    plan_shots.append(row)
                    affected_shots.append(row)
                    changes.append({
                        "path": f"E{ep:02d}.{row['scene_id']}.{row['shot_id']}.配音",
                        "before": f"{row['speaker'] or '旁白'} / {row['voice_id'] or '未绑定'} / {row['text']}",
                        "after": "人工确认后重生成配音：锁 Voice Bible 声线 + DSP 后处理 + 硬质检；旧配音/下游成片标 stale",
                    })
            patch_eps.append({
                "episode": ep,
                "scene_ids": scene_ids,
                "shot_id": shot_pick or "",
                "regenerate_voice": True,
                "voice_instruction": instruction or "声音出戏/年龄不符/旁白干/混音压人声：按 Voice Bible 重生成配音并硬质检",
                "shots": plan_shots,
            })
            summaries.append(f"第{ep}集：重生成配音/旁白/混音 {len(plan_shots)} 镜（不改剧本文字，人工确认后生效）")
        return {
            **base,
            "kind": "voice_regeneration",
            "voice_only": True,
            "requires_human_confirm": True,
            "regenerate_scope": "voice",
            "stale_downstream": True,
            "target": {**target, "summary_label": _target_label(target, manifest)},
            "summary": "；".join(summaries)[:500],
            "before": {"voice_shots": affected_shots[:80]},
            "after": {
                "voice_shots": [
                    {**s, "action": "regenerate_voice_dsp_qc", "stale_downstream": True}
                    for s in affected_shots[:80]
                ]
            },
            "diff": {"changes": changes[:160], "text": "", "change_count": len(changes)},
            "checks": {
                "errors": [],
                "locks_preserved": True,
                "voice_only": True,
                "script_text_unchanged": True,
                "human_confirm_required": True,
            },
            "warnings": [
                "这是声音重生成建议：不改剧本/画面/锁定资产，只重生成配音/旁白/混音并硬质检；确认后将产出新版本并标下游 stale。",
                "请先人工抽听确认声音问题后再点确认应用。",
            ],
            "patch": {
                "kind": fmt,
                "mode": target.get("mode") or "voice",
                "voice_only": True,
                "episodes": patch_eps,
            },
        }
    llm = llm_factory("write")
    if fmt == FORMAT_SHORT_DRAMA:
        scripts = [s for s in (proj.get("episode_scripts") or []) if isinstance(s, dict)] if proj else []
        script_by_ep = {int(s.get("episode") or 0): s for s in scripts if int(s.get("episode") or 0) > 0}
        eps_by_num = {int(e.get("episode") or 0): e for e in manifest.get("episodes") or []}
        mode = target["mode"]
        eps_to_do: list[int]
        if mode == "full_drama":
            eps_to_do = sorted(eps_by_num.keys())
        elif mode == "episode":
            eps_to_do = [int(target.get("episode") or 0)]
        else:
            eps_to_do = [int(target.get("episode") or 0)]
        patch_episodes: list[dict[str, Any]] = []
        changes: list[dict[str, Any]] = []
        summaries: list[str] = []
        warnings: list[str] = []
        for ep in eps_to_do:
            if ep not in eps_by_num:
                raise ValueError(f"第{ep}集不在待审目录中")
            script_entry = script_by_ep.get(ep)
            if not script_entry:
                raise ValueError(f"第{ep}集没有逐场剧本")
            new_entry = copy.deepcopy(script_entry)
            new_entry["scenes"] = [copy.deepcopy(sc) for sc in (script_entry.get("scenes") or [])]
            epi = eps_by_num[ep]
            ep_instruction = instruction
            if not ep_instruction:
                # auto pick director advice for this episode/scene from request metadata or default
                ep_instruction = str(request.get("suggestion") or "").strip()
            if mode in {"full_drama", "episode"}:
                scene_ids = [sc.get("scene_id") for sc in epi.get("scenes") or []]
                shot_id = None
            else:
                scene_ids = list(target.get("scene_ids") or [])
                shot_id = target.get("shot_id") or None
            for sid in scene_ids:
                # find script scene index by scene_id or derive from no
                idx_scene = None
                for i, sc in enumerate(new_entry["scenes"]):
                    scene_no = int(sc.get("scene_no") or i + 1)
                    sc_sid = str(sc.get("scene_id") or f"E{ep:02d}_S{scene_no:02d}")
                    sc["scene_id"] = sc_sid
                    if sc_sid == sid:
                        idx_scene = i
                        break
                if idx_scene is None:
                    raise ValueError(f"第{ep}集逐场剧本里找不到场景 {sid}")
                orig_scene = copy.deepcopy(new_entry["scenes"][idx_scene])
                orig_manifest_scene = next((x for x in epi.get("scenes") or [] if x.get("scene_id") == sid), None)
                # use manifest scene for prompt (compact) but original script scene for merge
                prompt_scene = orig_manifest_scene or {**orig_scene, "scene_id": sid}
                out: dict[str, Any] = {}
                merged: dict[str, Any] = orig_scene
                applied: list[str] = []
                warns: list[str] = []
                for attempt in range(2):
                    ask = ep_instruction
                    if attempt:
                        ask = (
                            (ask + "\n" if ask else "")
                            + "【必须落地改动】上一次返回没有任何可改字段变化。本次请务必实质改写目标镜头的 "
                            "visual / emotion / dialogue（原镜头有台词时保持同一说话人与近似长度）等可改字段，"
                            "不能原样返回；锁定字段照抄原值。"
                        )
                    out = _llm_propose_short_drama(
                        prompt_scene,
                        epi,
                        manifest,
                        shot_id,
                        ask,
                        llm,
                    )
                    llm_scene = out.get("scene") or {}
                    merged, applied, warns = merge_short_drama_scene_rewrite(
                        orig_scene, llm_scene, scene_id=sid, shot_id=shot_id
                    )
                    if applied:
                        break
                if not applied:
                    raise RuntimeError(
                        f"模型没有产出可用的局部改写（场 {sid}"
                        + (f" / 镜 {shot_id}" if shot_id else "")
                        + "）。请检查本地模型是否启动，或调整修改指令后重试。"
                    )
                new_entry["scenes"][idx_scene] = merged
                warnings.extend(warns)
                sc_diff = diff_structures(orig_scene, merged, prefix=f"E{ep:02d}/场{merged.get('scene_no') or idx_scene + 1}")
                changes.extend(sc_diff)
                summaries.append(
                    f"第{ep}集场{merged.get('scene_no') or idx_scene + 1}（{sid}）"
                    + (f" 镜头{shot_id}" if shot_id else "")
                    + f"：{out.get('change_summary') or '局部改写'}"
                )
                # update manifest scene entry (for subsequent validation if full drama multiple scenes? not needed)
            new_entry["scenes"] = [
                {**sc, "scene_id": str(sc.get("scene_id") or f"E{ep:02d}_S{int(sc.get('scene_no') or i + 1):02d}")}
                for i, sc in enumerate(new_entry["scenes"])
            ]
            new_entry["duration_sec"] = script_entry.get("duration_sec") or sum(
                float(sh.get("target_sec") or 0) for sc in new_entry["scenes"] for sh in (sc.get("shots") or [])
            )
            new_entry["strict_scene_bindings"] = True
            patch_episodes.append(
                {
                    "episode": ep,
                    "script_entry": new_entry,
                    "scene_ids": list(scene_ids),
                    "shot_id": shot_id,
                    "mode": mode,
                }
            )
        # Validate structural locks across all patched episodes against originals
        checks = _validate_drama_patch(scripts, patch_episodes, manifest)
        if checks["errors"]:
            raise RuntimeError("改写校验未通过（已拦截，不落盘）：" + "；".join(checks["errors"][:6]))
        return {
            **base,
            "target": {**target, "summary_label": _target_label(target, manifest)},
            "summary": "；".join(summaries)[:500] or "局部改写建议",
            "before": [
                {
                    "episode": p["episode"],
                    "scenes": [
                        sc for sc in (next((s for s in scripts if int(s.get("episode") or 0) == p["episode"]), {}).get("scenes") or [])
                        if str(sc.get("scene_id") or "") in set(p["scene_ids"]) or p["mode"] in {"episode", "full_drama"}
                    ],
                }
                for p in patch_episodes
            ],
            "after": [
                {
                    "episode": p["episode"],
                    "scenes": [
                        sc for sc in (p["script_entry"].get("scenes") or [])
                        if str(sc.get("scene_id") or "") in set(p["scene_ids"]) or p["mode"] in {"episode", "full_drama"}
                    ],
                }
                for p in patch_episodes
            ],
            "diff": {"changes": changes[:160], "text": "", "change_count": len(changes)},
            "checks": checks,
            "warnings": warnings[:20],
            "patch": {"kind": "short_drama", "episodes": patch_episodes},
        }
    # ── short_story / serial ──────────────────────────────────────────────
    mode = target["mode"]
    chapters_in = [c for c in (novel.get("chapters") or []) if isinstance(c, dict)]
    chapter_by_num = {int(c.get("number") or 0): c for c in chapters_in if int(c.get("number") or 0) > 0}
    findings: list[dict[str, Any]] = []
    changes: list[dict[str, Any]] = []
    summaries: list[str] = []
    if mode == "outline":
        out = _llm_propose_outline(novel, manifest, instruction, llm)
        if not out.get("outline") and not out.get("chapter_plan"):
            raise RuntimeError("模型没有产出可用的大纲改写，请确认本地模型可用后重试。")
        before_ol = manifest.get("outline") or {}
        after_ol = out.get("outline") or {}
        changes = diff_structures(before_ol, after_ol, prefix="outline") if after_ol else []
        if not changes and out.get("chapter_plan"):
            changes = diff_structures(
                before_ol.get("chapter_plan") or [],
                out.get("chapter_plan") or [],
                prefix="outline.chapter_plan",
            )
        summary = out.get("change_summary") or "大纲局部改写"
        return {
            **base,
            "target": {**target, "summary_label": "大纲 / 分章规划"},
            "summary": summary[:500],
            "before": {"outline": before_ol},
            "after": {"outline": after_ol or {"chapter_plan": out.get("chapter_plan")}},
            "diff": {"changes": changes[:160], "text": "", "change_count": len(changes)},
            "checks": {"errors": [], "locks_preserved": True},
            "warnings": [],
            "patch": {"kind": fmt, "mode": "outline", "outline": out},
        }
    # chapters
    if mode == "full_book":
        nums = [
            int(c.get("number") or 0)
            for c in chapters_in
            if int(c.get("number") or 0) > 0 and str(c.get("text") or c.get("draft") or "").strip()
        ]
        if not nums:
            # no prose yet → rewrite outline instead
            out = _llm_propose_outline(novel, manifest, instruction, llm)
            before_ol = manifest.get("outline") or {}
            after_ol = out.get("outline") or {}
            return {
                **base,
                "target": {**target, "summary_label": "大纲 / 分章规划"},
                "summary": (out.get("change_summary") or "全书大纲改写")[:500],
                "before": {"outline": before_ol},
                "after": {"outline": after_ol},
                "diff": {"changes": diff_structures(before_ol, after_ol, prefix="outline")[:160], "text": "", "change_count": 0},
                "checks": {"errors": [], "locks_preserved": True},
                "warnings": ["暂无章节正文，改为改写大纲"],
                "patch": {"kind": fmt, "mode": "outline", "outline": out},
            }
        nums = sorted(set(nums))
    else:
        nums = [int(n) for n in (target.get("chapters") or [])]
    new_chapters: list[dict[str, Any]] = []
    for num in nums:
        ch = chapter_by_num.get(num)
        if not ch:
            raise ValueError(f"找不到第{num}章")
        if not str(ch.get("text") or ch.get("draft") or "").strip():
            raise RuntimeError(f"第{num}章还没有正文，无法改正文；可改用 outline=true 改写大纲。")
        out = _llm_propose_chapter(ch, manifest, instruction, llm)
        if not out.get("text"):
            raise RuntimeError(f"第{num}章改写返回空正文，已拦截。请确认本地模型可用后重试。")
        new_ch = {
            "number": num,
            "title": out.get("title") or ch.get("title") or "",
            "text": out["text"],
            "summary": out.get("summary") or ch.get("summary") or "",
        }
        new_chapters.append(new_ch)
        changes.extend(
            [
                {
                    "path": f"第{num}章.正文",
                    "before": _excerpt(ch.get("text") or ch.get("draft") or "", 260),
                    "after": _excerpt(new_ch["text"], 260),
                }
            ]
        )
        if str(ch.get("title") or "") != str(new_ch["title"]):
            changes.append({"path": f"第{num}章.标题", "before": str(ch.get("title") or ""), "after": new_ch["title"]})
        summaries.append(f"第{num}章：{out.get('change_summary') or '局部改写'}")
    # full text diff (truncated)
    diff_text = ""
    for num in nums:
        ch = chapter_by_num.get(num) or {}
        new_ch = next((c for c in new_chapters if c["number"] == num), {})
        diff_text += f"--- 第{num}章 ---\n" + text_diff(
            str(ch.get("text") or ch.get("draft") or ""), str(new_ch.get("text") or ""), max_lines=40
        ) + "\n"
    return {
        **base,
        "target": {**target, "summary_label": "、".join(f"第{n}章" for n in nums)[:120]},
        "summary": "；".join(summaries)[:500],
        "before": {"chapters": [{"number": n, "title": chapter_by_num[n].get("title") or ""} for n in nums]},
        "after": {"chapters": [{"number": c["number"], "title": c["title"]} for c in new_chapters]},
        "diff": {"changes": changes[:160], "text": diff_text[:12000], "change_count": len(changes)},
        "checks": {
            "errors": [],
            "locks_preserved": True,
            "chapter_numbers_unchanged": sorted(nums) == sorted(int(c["number"]) for c in new_chapters),
            "chapter_count_unchanged": len(new_chapters) == len(nums),
        },
        "warnings": [],
        "patch": {"kind": fmt, "mode": "chapters", "chapters": new_chapters},
    }


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _target_label(target: dict[str, Any], manifest: dict[str, Any]) -> str:
    if manifest.get("project_type") == FORMAT_SHORT_DRAMA:
        if target.get("mode") == "full_drama":
            return "全剧"
        if target.get("mode") == "episode":
            return f"第{target.get('episode')}集"
        sid = (target.get("scene_ids") or [""])[0]
        if target.get("shot_id"):
            return f"镜头 {target.get('shot_id')}"
        return f"场 {sid}"
    if target.get("mode") == "outline":
        return "大纲 / 分章规划"
    if target.get("mode") == "full_book":
        return "全书"
    return "、".join(f"第{n}章" for n in (target.get("chapters") or []))


def _validate_drama_patch(
    orig_scripts: list[dict[str, Any]],
    patch_episodes: list[dict[str, Any]],
    manifest: dict[str, Any],
) -> dict[str, Any]:
    errors: list[str] = []
    orig_by_ep = {int(s.get("episode") or 0): s for s in orig_scripts if int(s.get("episode") or 0) > 0}
    inv_names = {str(s.get("name") or "").strip() for s in manifest.get("scene_inventory") or [] if s.get("name")}
    locs_by_scene = {
        (int(epi.get("episode") or 0), str(sc.get("scene_id") or "")): str(sc.get("location") or "").strip()
        for epi in manifest.get("episodes") or []
        for sc in epi.get("scenes") or []
    }
    checked = {"scenes": 0, "shots": 0, "locked_fields": 0}
    for pe in patch_episodes:
        ep = int(pe.get("episode") or 0)
        orig = orig_by_ep.get(ep) or {}
        new = pe.get("script_entry") or {}
        osc = list(orig.get("scenes") or [])
        nsc = list(new.get("scenes") or [])
        if len(osc) != len(nsc):
            errors.append(f"第{ep}集场景数变化 {len(osc)}→{len(nsc)}")
            continue
        for oi, ni in zip(osc, nsc):
            checked["scenes"] += 1
            osid = str(oi.get("scene_id") or f"E{ep:02d}_S{int(oi.get('scene_no') or 1):02d}")
            nsid = str(ni.get("scene_id") or "")
            if nsid != osid:
                errors.append(f"第{ep}集场景ID变化 {osid}→{nsid}")
            for f in ("scene_no", "location", "time_of_day", "composition_layout", "cast"):
                if oi.get(f) != ni.get(f):
                    errors.append(f"{osid}.{f} 被改动（锁定字段）")
                checked["locked_fields"] += 1
            oloc = locs_by_scene.get((ep, osid))
            if oloc and str(ni.get("location") or "").strip() != oloc:
                errors.append(f"{osid} 串场景：地点 {oloc}→{ni.get('location')}")
            ni_loc = str(ni.get("location") or "").strip()
            # 只校验“被改动的”地点：旧数据里场景 location 可能是 scene_001 这类资产ID而非场景清单名，
            # 只要原地保留就不应阻断改写（location 本身已是锁定字段，改动会在上面报错）。
            if inv_names and ni_loc != str(oi.get("location") or "").strip() and ni_loc not in inv_names:
                if not any(ni_loc in x or x in ni_loc for x in inv_names):
                    errors.append(f"{osid} 地点不在场景清单：{ni.get('location')}")
            osh = list(oi.get("shots") or [])
            nsh = list(ni.get("shots") or [])
            if len(osh) != len(nsh):
                errors.append(f"{osid} 镜头数变化 {len(osh)}→{len(nsh)}")
                continue
            for a, b in zip(osh, nsh):
                checked["shots"] += 1
                for f in (
                    "shot_id", "shot_no", "target_sec", "framing", "performance_type",
                    "scene_need", "shot_size", "dialogue_mode", "audio_policy",
                    "cast", "speakers", "listeners", "needs_lipsync", "lipsync_target",
                    "composition_layout", "continuity", "start_pose_en", "end_pose_en",
                ):
                    if a.get(f) != b.get(f):
                        errors.append(f"{a.get('shot_id')}.{f} 被改动（锁定字段）")
                    checked["locked_fields"] += 1
                if str(a.get("dialogue") or "").strip() and not str(b.get("dialogue") or "").strip():
                    errors.append(f"{a.get('shot_id')} 台词被清空")
                if not str(a.get("dialogue") or "").strip() and str(b.get("dialogue") or "").strip():
                    errors.append(f"{a.get('shot_id')} 原无台词却新增台词")
                try:
                    sec = float(b.get("target_sec") or 0)
                    if not (3.0 <= sec <= 5.0):
                        errors.append(f"{a.get('shot_id')} 时长越界 {sec}s")
                except (TypeError, ValueError):
                    errors.append(f"{a.get('shot_id')} 时长无效")
    return {"errors": errors[:20], "locks_preserved": not errors, **checked}


def build_manifest_for_novel(novel: dict[str, Any], proj: dict[str, Any] | None, **kw: Any) -> dict[str, Any]:
    return build_manifest(novel, proj, **kw)

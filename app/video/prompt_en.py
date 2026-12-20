"""Turn Chinese visual descriptions into English for image-model (Flux/SDXL) prompts.

Deterministic, offline, dictionary-based: known phrases are translated longest-first;
any Chinese left over is dropped so the prompt sent to the image model is English only.
"""

from __future__ import annotations

import re
from typing import Any

_CJK_RE = re.compile(
    r"[\u2e80-\u2eff\u3000-\u303f\u3100-\u312f\u31a0-\u31bf\u3400-\u4dbf"
    r"\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef\U00020000-\U0002ebef]"
)


def has_cjk(text: Any) -> bool:
    return bool(_CJK_RE.search(str(text or "")))


def strip_cjk(text: Any) -> str:
    """Remove CJK characters/punctuation and tidy separators."""
    s = _CJK_RE.sub(" ", str(text or ""))
    s = re.sub(r"\s+", " ", s)
    # collapse separators left dangling by removed words
    parts = [p.strip(" ;:|/-") for p in re.split(r"[,，]", s)]
    parts = [p for p in parts if p and re.search(r"[A-Za-z0-9]", p)]
    return ", ".join(parts)


_GENDER_MAP = {
    "男": "male", "男性": "male", "男人": "male", "男生": "male", "male": "male", "man": "male", "m": "male",
    "女": "female", "女性": "female", "女人": "female", "女生": "female", "female": "female", "woman": "female", "f": "female",
}


def gender_en(gender: Any, default: str = "male") -> str:
    g = str(gender or "").strip().lower()
    if g in _GENDER_MAP:
        return _GENDER_MAP[g]
    if "女" in g or "female" in g:
        return "female"
    if "男" in g or "male" in g:
        return "male"
    return default


# Chinese → English visual vocabulary (appearance, hair, clothing, roles, places, light).
LEXICON: dict[str, str] = {
    # gender / age words that may appear inside descriptions
    "男性": "male", "女性": "female", "男人": "man", "女人": "woman", "男孩": "boy", "女孩": "girl",
    "少年": "teenage boy", "少女": "teenage girl", "青年": "young adult", "中年": "middle-aged",
    "老年": "elderly", "老人": "elderly person", "老头": "old man", "老太太": "old woman",
    "岁": "years old", "年龄": "age", "发型": "hairstyle", "性别": "gender",
    # face
    "鹅蛋脸": "oval face", "瓜子脸": "heart-shaped face", "圆脸": "round face", "方脸": "square face",
    "国字脸": "square jaw face", "长脸": "long face", "娃娃脸": "baby face", "瘦脸": "slim face",
    "剑眉": "sharp straight eyebrows", "柳叶眉": "willow-leaf eyebrows", "浓眉": "thick eyebrows",
    "丹凤眼": "upturned phoenix eyes", "桃花眼": "peach-blossom eyes", "杏眼": "large round eyes",
    "细长眼": "narrow eyes", "单眼皮": "monolid eyes", "双眼皮": "double eyelids",
    "高鼻梁": "high nose bridge", "挺拔的鼻梁": "straight nose bridge", "鼻梁": "nose bridge",
    "薄唇": "thin lips", "厚唇": "full lips", "唇红齿白": "rosy lips and white teeth",
    "酒窝": "dimples", "雀斑": "freckles", "疤痕": "scar", "刀疤": "knife scar", "伤疤": "scar",
    "胡茬": "stubble", "络腮胡": "full beard", "胡子": "beard", "胡须": "beard", "山羊胡": "goatee",
    "皱纹": "wrinkles", "黑眼圈": "dark circles under eyes", "痣": "mole",
    "皮肤白皙": "fair skin", "白皙": "fair", "小麦色": "tan", "黝黑": "dark", "苍白": "pale",
    "英俊": "handsome", "帅气": "handsome", "俊朗": "handsome", "清秀": "delicate refined features",
    "漂亮": "pretty", "美丽": "beautiful", "美艳": "stunningly beautiful", "妩媚": "alluring",
    "五官立体": "sculpted facial features", "五官": "facial features", "轮廓分明": "well-defined features",
    "眉眼清冷": "cool aloof eyes and brows", "眉眼": "eyes and brows", "清冷": "cool aloof",
    "冷峻": "stern cold", "冷漠": "cold distant", "温柔": "gentle", "阳光": "sunny cheerful",
    "眼睛": "eyes", "眼神": "gaze", "眉毛": "eyebrows", "鼻子": "nose", "嘴唇": "lips", "脸": "face",
    # body
    "身材纤细": "slender figure", "身材修长": "tall slender figure", "身材高大": "tall sturdy build",
    "身材魁梧": "burly muscular build", "身材匀称": "well-proportioned figure", "身材": "figure",
    "纤细": "slender", "修长": "tall and slender", "高挑": "tall and slender", "高大": "tall",
    "瘦削": "lean thin", "瘦弱": "frail", "消瘦": "gaunt", "魁梧": "burly", "健壮": "athletic",
    "肌肉": "muscular", "微胖": "slightly chubby", "肥胖": "obese", "娇小": "petite",
    # hair
    "黑色长发": "long black hair", "黑色短发": "short black hair", "齐肩直发": "straight shoulder-length hair",
    "齐肩短发": "shoulder-length hair", "及腰长发": "waist-length hair", "披肩长发": "shoulder-length loose hair",
    "中长发": "medium-length hair", "丸子头": "hair bun", "马尾辫": "ponytail", "高马尾": "high ponytail",
    "双马尾": "twin ponytails", "麻花辫": "braids", "辫子": "braid", "寸头": "buzz cut", "板寸": "crew cut",
    "光头": "bald head", "平头": "flat top haircut", "爆炸头": "afro", "大波浪": "big wavy hair",
    "卷发": "curly hair", "微卷": "slightly wavy", "波浪": "wavy", "直发": "straight hair",
    "长发": "long hair", "短发": "short hair", "披肩发": "shoulder-length hair", "齐肩发": "shoulder-length hair",
    "刘海": "bangs", "空气刘海": "airy bangs", "偏分": "side-parted hair", "背头": "slicked-back hair",
    "白发": "white hair", "银发": "silver hair", "灰白": "gray", "花白": "graying",
    "黑发": "black hair", "金发": "blonde hair", "棕发": "brown hair", "红发": "red hair",
    "盘发": "hair updo", "发髻": "hair bun", "头发": "hair",
    # colors
    "黑色": "black", "白色": "white", "红色": "red", "蓝色": "blue", "绿色": "green", "黄色": "yellow",
    "灰色": "gray", "紫色": "purple", "粉色": "pink", "棕色": "brown", "褐色": "brown", "米色": "beige",
    "卡其色": "khaki", "藏青色": "navy blue", "深蓝": "dark blue", "浅蓝": "light blue", "深红": "dark red",
    "金色": "gold", "银色": "silver", "橙色": "orange", "纯黑": "pure black", "纯白": "pure white",
    # clothing
    "白衬衫": "white dress shirt", "衬衫": "dress shirt", "西装外套": "suit jacket", "西装": "business suit",
    "西裤": "dress trousers", "西服": "suit", "领带": "necktie", "领结": "bow tie",
    "连衣裙": "dress", "长裙": "long skirt", "短裙": "short skirt", "裙子": "skirt", "半身裙": "skirt",
    "T恤": "T-shirt", "卫衣": "hoodie", "毛衣": "sweater", "针织衫": "knit sweater", "背心": "vest",
    "夹克": "jacket", "皮夹克": "leather jacket", "风衣": "trench coat", "大衣": "overcoat",
    "羽绒服": "down jacket", "棉袄": "padded coat", "外套": "coat", "马甲": "waistcoat",
    "牛仔裤": "jeans", "休闲裤": "casual trousers", "裤子": "trousers", "短裤": "shorts",
    "制服": "uniform", "校服": "school uniform", "警服": "police uniform", "军装": "military uniform",
    "白大褂": "white lab coat", "护士服": "nurse uniform", "工装": "work clothes", "工作服": "work uniform",
    "旗袍": "qipao dress", "汉服": "hanfu robe", "长袍": "long robe", "古装": "ancient Chinese costume",
    "睡衣": "pajamas", "围裙": "apron", "围巾": "scarf", "帽子": "hat", "鸭舌帽": "baseball cap",
    "眼镜": "glasses", "墨镜": "sunglasses", "耳环": "earrings", "项链": "necklace", "手表": "wristwatch",
    "高跟鞋": "high heels", "皮鞋": "leather shoes", "运动鞋": "sneakers", "靴子": "boots",
    "穿着": "wearing", "身穿": "wearing", "戴着": "wearing", "戴": "wearing", "穿": "wearing",
    "衣服": "clothes", "服装": "outfit", "一身": "dressed in",
    # roles
    "女主角": "female protagonist", "男主角": "male protagonist", "女主": "female lead", "男主": "male lead",
    "主角": "protagonist", "配角": "supporting character", "反派": "antagonist",
    "老板": "boss", "总裁": "CEO", "经理": "manager", "秘书": "secretary", "同事": "colleague",
    "员工": "employee", "职员": "office worker", "医生": "doctor", "护士": "nurse", "警察": "police officer",
    "老师": "teacher", "学生": "student", "司机": "driver", "保安": "security guard", "服务员": "waiter",
    "母亲": "mother", "父亲": "father", "妈妈": "mother", "爸爸": "father", "妻子": "wife", "丈夫": "husband",
    "哥哥": "older brother", "姐姐": "older sister", "弟弟": "younger brother", "妹妹": "younger sister",
    "爷爷": "grandfather", "奶奶": "grandmother", "杀手": "assassin", "侦探": "detective",
    # accessories / expressions / actions often in redraw notes
    "改成": "change to", "改为": "change to", "换成": "change to", "加上": "add", "去掉": "remove",
    "微笑": "smiling", "皱眉": "frowning", "严肃": "serious", "面无表情": "expressionless",
    # places
    "办公室": "office", "会议室": "meeting room", "写字楼": "office building", "公司": "company office",
    "码头": "dock", "港口": "harbor", "海边": "seaside", "海滩": "beach", "船上": "on a boat",
    "街道": "street", "街头": "street", "小巷": "alley", "巷子": "alley", "胡同": "hutong alley",
    "咖啡馆": "cafe", "咖啡店": "coffee shop", "餐厅": "restaurant", "饭店": "restaurant", "酒吧": "bar",
    "酒店": "hotel", "宾馆": "hotel", "客厅": "living room", "卧室": "bedroom", "厨房": "kitchen",
    "浴室": "bathroom", "房间": "room", "家里": "home interior", "家中": "home interior", "公寓": "apartment",
    "别墅": "villa", "老宅": "old mansion", "庭院": "courtyard", "院子": "courtyard", "花园": "garden",
    "学校": "school", "教室": "classroom", "校园": "campus", "图书馆": "library", "医院": "hospital",
    "病房": "hospital ward", "警局": "police station", "警察局": "police station", "监狱": "prison",
    "牢房": "prison cell", "法庭": "courtroom", "车站": "train station", "火车站": "railway station",
    "机场": "airport", "地铁": "subway station", "停车场": "parking lot", "地下车库": "underground garage",
    "天台": "rooftop", "楼顶": "rooftop", "走廊": "corridor", "楼梯": "staircase", "电梯": "elevator",
    "公园": "park", "森林": "forest", "树林": "woods", "山顶": "mountain top",
    "河边": "riverside", "湖边": "lakeside", "田野": "fields", "乡村": "village",
    # 乡村 / 小镇 / 生活场景具体物件（避免只剩一个 riverside / woods）
    "村外小河": "small village river", "小河": "small river", "浅滩": "shallow riverbank",
    "浅水": "shallow clear water", "鹅卵石": "smooth pebbles", "石头": "stones", "水草": "water grass",
    "泥坡": "muddy riverbank slope", "树影": "tree shadows", "瓜田": "watermelon field",
    "西瓜": "watermelons", "瓜棚": "melon shed", "瓜藤": "watermelon vines", "山坡": "hillside",
    "草垛": "haystacks", "麦草垛": "golden haystacks", "晒场": "threshing ground",
    "土路": "dirt path", "村巷": "village lane", "院门": "courtyard gate", "院子": "courtyard",
    "柴火": "firewood stack", "竹椅": "bamboo chair", "晾衣绳": "clothesline",
    "平房": "single-story house", "门槛": "stone threshold", "土狗": "village dog",
    "旧自行车": "old bicycle", "老槐树": "old locust tree", "稻穗": "rice ears",
    "课桌": "desk", "试卷": "test papers", "练习册": "exercise books", "纸飞机": "paper airplane",
    "黑板": "blackboard", "校门": "school gate", "自行车棚": "bicycle shed",
    "流水线": "assembly line", "工位": "workstation", "零件": "metal parts", "车间": "factory workshop",
    "换衣柜": "lockers", "工牌": "ID badge", "胸牌": "name badge", "登记表": "sign-in sheet",
    "值班表": "duty roster", "食堂": "canteen", "饭盒": "lunch box", "宿舍": "dormitory",
    "上下铺": "bunk beds", "路灯": "street lamp", "车站": "bus station", "行李袋": "luggage bag",
    "出租屋": "small rented room", "泡面": "instant noodles", "计划本": "planner notebook",
    "账单": "bills", "摊位": "street stall", "摊位布": "stall cloth", "甘蔗": "sugarcane",
    "卖瓜": "fruit stall selling watermelons", "摊主": "street vendor",
    "灯泡": "light bulb", "昏黄灯泡": "dim yellow light bulb", "木床": "wooden bed",
    "作业": "homework", "作业本": "exercise book", "日历": "wall calendar", "包裹": "parcel",
    "衣服": "clothes", "旧衣裳": "old clothes", "湿衣服": "wet clothes", "晚饭": "dinner",
    "筒子楼": "old apartment building", "小区": "residential compound", "楼道": "stairwell",
    "城市暮色": "city twilight", "楼群": "city buildings", "街边": "street side",
    "小吃摊": "street food stall", "公交站": "bus stop", "公交": "bus",
    "农村": "rural China", "中国农村": "rural China", "九十年代": "1990s", "90年代": "1990s",
    "农村": "countryside", "城市": "city", "商场": "shopping mall", "超市": "supermarket",
    "仓库": "warehouse", "工厂": "factory", "车间": "workshop", "实验室": "laboratory",
    "宫殿": "palace", "皇宫": "imperial palace", "寺庙": "temple", "客栈": "ancient inn",
    "大殿": "great hall", "城堡": "castle", "墓地": "cemetery", "废墟": "ruins", "地下室": "basement",
    "广场": "plaza", "马路": "road", "公路": "highway", "车内": "inside a car", "车厢": "train carriage",
    "舞台": "stage", "后台": "backstage", "摄影棚": "studio", "健身房": "gym",
    # environment / time / light / mood
    "雨夜": "rainy night", "暴雨": "heavy rain", "下雨": "raining", "雨天": "rainy",
    "雪夜": "snowy night", "下雪": "snowing", "雾": "fog", "大雾": "thick fog",
    "夜晚": "night", "夜里": "at night", "晚上": "evening", "深夜": "late night", "黄昏": "dusk",
    "傍晚": "evening", "清晨": "early morning", "早晨": "morning", "白天": "daytime", "正午": "noon",
    "阳光": "sunlight", "月光": "moonlight", "灯光": "lamplight", "霓虹": "neon lights",
    "昏暗": "dimly lit", "黑暗": "dark", "明亮": "bright", "阴暗": "gloomy", "阴沉": "overcast",
    "暖光": "warm light", "冷光": "cold light", "逆光": "backlit", "侧光": "side light",
    "光影": "light and shadow", "光线": "lighting", "灯光昏黄": "dim warm light",
    "破旧": "dilapidated", "废弃": "abandoned", "华丽": "luxurious", "豪华": "luxurious",
    "简约": "minimalist", "现代": "modern", "复古": "vintage", "古朴": "antique",
    "空旷": "spacious empty", "拥挤": "crowded", "安静": "quiet", "热闹": "bustling",
    "紧张": "tense", "压抑": "oppressive", "温馨": "warm cozy", "浪漫": "romantic", "神秘": "mysterious",
    "恐怖": "eerie", "孤独": "lonely", "荒凉": "desolate", "潮湿": "damp", "干净": "clean", "整洁": "tidy",
    
    # sci-fi / tech scenes（概念词不翻出来，Flux 只会画一团色块）
    "全息投影": "holographic projection", "全息屏": "holographic display screen",
    "全息": "holographic", "虚拟DOM界面": "virtual DOM visualization interface",
    "虚拟DOM": "virtual DOM", "虚拟界面": "virtual interface overlay",
    "数据流": "glowing data streams", "数据可视化": "data visualization",
    "服务网格": "service mesh network diagram", "代码裂缝": "glowing code rift",
    "虚拟会议": "virtual meeting", "投影": "projection", "界面": "UI interface overlay",
    "屏幕": "screen", "电脑": "computer", "键盘": "keyboard", "服务器": "server rack",
    "矩阵": "matrix grid", "赛博": "cyberpunk", "霓虹灯": "neon lights",
    "科技感": "high-tech atmosphere", "未来感": "futuristic",
    # style labels
    "真人": "photorealistic live-action", "写实": "realistic", "动漫": "anime", "二次元": "anime",
    "漫画": "comic", "水墨": "ink wash", "三维": "3D",
}

_LEX_KEYS = sorted(LEXICON, key=len, reverse=True)
_LEX_RE = re.compile("|".join(re.escape(k) for k in _LEX_KEYS))

_PUNCT = {
    "，": ", ", "。": ", ", "；": ", ", ";": ", ", "、": ", ", "：": ": ", "！": ", ", "？": ", ",
    "（": " (", "）": ") ", "【": " ", "】": " ", "“": " ", "”": " ", "‘": " ", "’": " ",
}


def visual_en(text: Any) -> str:
    """Translate a Chinese visual description to English; drop untranslated Chinese."""
    s = str(text or "").strip()
    if not s:
        return ""
    if has_cjk(s):
        s = _LEX_RE.sub(lambda m: " " + LEXICON[m.group(0)] + " ", s)
        for k, v in _PUNCT.items():
            s = s.replace(k, v)
    return strip_cjk(s)


def english_only(text: Any) -> str:
    """Final guard for prompts sent to image models: translate, then drop any CJK."""
    return visual_en(text)


def english_only_preserve_ids(text: str) -> str:
    """Strip CJK from Flux prompts but keep Face_ID= / Scene_ID= token values intact."""
    import re

    s = str(text or "")
    held: list[str] = []

    def _hold(match: re.Match) -> str:
        held.append(match.group(0))
        return f"__IDTOKEN{len(held)-1}__"

    s = re.sub(r"(?i)\b(?:Face_ID|Scene_ID)=\S+", _hold, s)
    s = english_only(s)
    for i, tok in enumerate(held):
        s = s.replace(f"__IDTOKEN{i}__", tok)
    return s


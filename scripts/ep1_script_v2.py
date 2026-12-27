#!/usr/bin/env python3
"""Episode 1 v2 screenplay — 1999 年夏天，90 后农村孩子的一整天。

Rewrite goals (per user):
  * 10 分钟、约 155 个 3-5 秒镜头，不再重复同一场戏凑时长
  * 90 年代农村真实生活：黄泥巴土路、光脚、凉席、土坯教室、街机拳皇
  * 斗鸡（下课操场组团、单脚高盘膝、冲撞对方身体）、跳绳
  * 组团打牌、打包（拍纸包）、打硬币
  * 河沟抓鱼、游泳、石桥跳水、四五斤大青鱼
  * 上田里先张望看瓜老汉在不在、悄悄摘瓜被撵、躲进山坳角落分瓜
  * 一群人捡干柴、拾干牛粪烤红薯（七八个孩子一起）
  * 彻底删掉“爷爷奶奶带大 / 留守苦情 / 父母打工电话”叙事
  * 旁白统一成年陈默第一人称回忆（narrator_era=adult），口吻轻快喜庆

Writes into project.json (backup first) and emits a full markdown table.
Does NOT run rendering / TTS / materialize.
"""
from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT / "data/novels/10afea3f247d/video/project.json"
OUT_MD = ROOT / "data/novels/10afea3f247d/video/EP01_黄泥路上的夏天_文案与运镜总表.md"

NARRATOR_VID = "vl_narrator_adult_male_memory"
VOICE = {
    "童年陈默": "vl_child_boy_8_10_naughty",
    "二胖": "vl_child_boy_8_10_bold",
    "小磊": "vl_child_boy_8_10_sly",
    "奶奶": "vl_elder_female_65_70_rural",
    "爷爷": "vl_elder_male_68_75_rural",
    "老师": "vl_adult_male_32_teacher",
    "老板": "vl_adult_male_45_boss",
    "看地人": "vl_elder_male_60_villager",
    "村里大叔": "vl_adult_male_55_village",
    "同学": "vl_teen_boy_15_17_cheerful",
}

PERF = {
    "d": "dialogue_small_action",
    "dc": "dialogue_closeup",
    "dm": "multi_dialogue_small_action",
    "r": "reaction_silent",
    "a": "action_no_dialogue",
    "w": "action_walk_no_dialogue",
    "s": "action_stand_sit_no_dialogue",
}
MOVE_KEY = {
    "fix": "static",
    "push": "push_in",
    "pull": "pull_out",
    "pl": "pan_left",
    "pr": "pan_right",
    "tu": "tilt_up",
    "td": "tilt_down",
    "orbit": "orbit_slow",
}
MOVE_ZH = {
    "fix": "固定",
    "push": "缓推",
    "pull": "缓拉",
    "pl": "左摇",
    "pr": "右摇",
    "tu": "上摇",
    "td": "下摇",
    "orbit": "微环绕",
    "track": "跟拍",
}


def S(tail, sec, mode, who, say, vis, fr, mv, ppl, p, emo, aen, **kw):
    return {
        "tail": tail, "sec": sec, "mode": mode, "who": who, "say": say, "vis": vis,
        "fr": fr, "mv": mv, "ppl": ppl, "p": p, "emo": emo, "aen": aen, **kw,
    }


SCENES = []

# ───────────────────────── S01 清晨·偷溜出门 ─────────────────────────
SCENES.append({
    "title": "清晨·偷溜出门",
    "location": "村里院落", "time_of_day": "清晨", "emotion": "调皮、心虚、兴奋",
    "ambient": "公鸡打鸣、晨风、远处狗吠",
    "summary": "天刚亮，陈默被院外屋顶几声怪鸟叫吵醒，自己穿衣背起书包出门，和二胖会合去打三国街机；路上揣着枕头下摸出的两枚硬币，偷偷翻过院墙踩进黄泥路赶去村口。",
    "shots": [
        S("01", 4, "v", "", "1999年夏天，我十岁。", "晨光斜斜洒进老院，十岁的陈默光着脚从堂屋门槛后探出半个脑袋，院里的鸡扑棱棱散开。", "中景", "push", ["童年陈默"], "r", "怀念", "warm early morning in an old rural Chinese courtyard, barefoot ten-year-old boy peeks out from behind a wooden door, hens scattering, misty sunlight, 1990s film still"),
        S("02", 4, "v", "", "几声怪鸟叫，我自己穿衣背起书包出门——哥们儿正等着我打三国。", "清晨老院子里，屋顶停着两只黑鸟怪叫，陈默一骨碌爬起来，自己套上旧T恤、背起布书包赤脚跨出堂屋门槛往外走；院里的二胖正笑着朝他挥手，叫他一块儿去打三国街机。", "中景", "push", ["童年陈默", "二胖"], "a", "调皮", "medium shot in an old rural Chinese courtyard early morning, a barefoot ten-year-old rural boy in a faded T-shirt and patched shorts with an old canvas schoolbag on his shoulder steps out of a wooden doorway, looking up alert at two black birds calling on the tiled roof, a chubby rural boy about his age in a white undershirt stands in the courtyard smiling and waving at him, warm morning sunlight, photorealistic 1990s film still", motion="0-2s hears the strange bird calls outside and looks up alert, quickly pulls on his clothes and slings the canvas schoolbag onto his shoulder, 2-5s steps out the wooden door and hurries toward the gate where his friend is waiting"),
        S("03", 4, "v", "", "天刚亮，我比鸡起得还早。", "陈默踩在竹凉席上，脸颊还印着一格格凉席印，一边提裤子一边打哈欠。", "中景", "fix", ["童年陈默"], "r", "调皮", "medium shot inside a dim old bedroom, barefoot boy in patched shorts stands on a bamboo sleeping mat, red grid marks on his cheek, yawning and pulling up his trousers, morning light through paper window"),
        S("04", 4, "a", "", "", "陈默摸出枕头下的两枚硬币，攥进手心，咧嘴一笑，眼睛瞟向院墙缺口。", "中景", "fix", ["童年陈默"], "a", "兴奋", "close-up of a ten-year-old rural Chinese boy lifting a bamboo pillow and taking out two small metal coins, clenching them in his fist with a mischievous grin, dim old bedroom"),
        S("05", 3, "d", "童年陈默", "嘘——鸡叫得也太响了。", "院里大公鸡伸长脖子打鸣，陈默竖起手指放在嘴边比了个“嘘”，猫着腰左右张望。", "中近景", "fix", ["童年陈默"], "d", "心虚", "medium close-up, barefoot boy crouching by the courtyard wall with a finger pressed to his lips, a rooster crowing in the background, early morning golden light, humorous expression"),
        S("06", 4, "a", "", "", "陈默贴着墙根，赤脚绕过砖头和水缸，猫着腰一步步溜到矮墙缺口。", "中全景", "fix", ["童年陈默"], "w", "紧张", "wide full-body shot, barefoot rural boy sneaks along the mud-brick courtyard wall on tiptoe, stepping around bricks and a water vat, old courtyard in early morning sunlight", scene_need="walk_in"),
        S("07", 4, "a", "", "", "他踩上墙根破水缸，裤脚被刺藤挂住，使劲一蹬，连滚带爬翻上墙头。", "中全景", "fix", ["童年陈默"], "a", "狼狈", "wide shot, barefoot boy climbs up an old clay water vat beside a low mud-brick wall, one trouser leg snagged on a thorny vine, dust falling, comic effort, morning backlight"),
        S("08", 4, "d", "奶奶", "大清早你爬墙干啥去？", "奶奶端着簸箕从灶房出来，抬头瞅见墙头上的陈默，眼睛一瞪。", "中景", "fix", ["奶奶", "童年陈默"], "d", "严厉", "medium two-shot in an old rural courtyard, elderly Chinese grandmother with gray bun holding a woven dustpan looks up with a stern surprised face, boy sitting on top of the low wall in background, morning sunlight"),
        S("09", 4, "d", "童年陈默", "我……我去看看咱家鸡跑没跑！", "陈默骑在墙头，两手撑着墙，笑得一脸心虚，光脚丫在墙外晃来晃去。", "中景", "fix", ["童年陈默", "奶奶"], "d", "心虚", "medium shot, barefoot boy straddling the top of a mud-brick courtyard wall, both hands braced on the wall, sheepish grin, grandmother below looking up, morning rural courtyard"),
        S("10", 3, "d", "奶奶", "早点回来吃饭！", "奶奶摇了摇头，把簸箕往腰上一顶，转身回灶房。", "中景", "fix", ["奶奶", "童年陈默"], "d", "无奈", "medium shot, elderly rural grandmother shakes her head with a half smile, tucking a woven dustpan under her arm and turning back toward the kitchen, boy perched on wall behind her, warm morning light"),
        S("11", 4, "a", "", "", "陈默从墙头跳下去，一脚踩进墙外黄泥里，拔起脚就往村口跑。", "中全景", "fix", ["童年陈默"], "a", "兴奋", "wide full-body shot, barefoot boy jumps down from a low mud wall and lands in a yellow mud puddle outside, mud splashing, he breaks into a run down a rural dirt path, early morning"),
        S("12", 4, "v", "", "村口小卖部，有台街机在等我。", "晨雾还没散，陈默光脚沿着坑坑洼洼的黄泥小路狂奔，远处村口的老槐树隐约可见。", "远景", "pull", ["童年陈默"], "r", "期待", "wide establishing shot, small barefoot boy runs along a rutted yellow mud village road in early morning mist, old locust tree and low village houses in the distance, warm nostalgic 1990s rural China"),
    ],
})

# ───────────────────────── S02 村口·早起拳皇 ─────────────────────────
SCENES.append({
    "title": "村口·早起拳皇",
    "location": "村口集合与清晨村巷", "time_of_day": "清晨", "emotion": "兴奋、不服、心痒",
    "ambient": "街机按键声、蝉鸣、鸡鸣、自行车铃",
    "summary": "村口小卖部门口摆着一台掉漆的街机，陈默、二胖、小磊抢着打拳皇，被老板举着鸡毛掸子吼散，抓起书包往学校跑。",
    "shots": [
        S("01", 4, "v", "", "村口小卖部门口，摆着一台掉漆的街机。", "老槐树底下的小卖部，门口摆着一台掉了漆的旧街机，屏幕蓝光一闪一闪，三个孩子把机子围得严严实实。", "中景", "push", ["童年陈默", "二胖", "小磊"], "r", "期待", "medium shot, an old peeling arcade cabinet sits outside a small village shop under a big locust tree, three rural Chinese boys crowd around its glowing blue screen, early morning, nostalgic 1990s"),
        S("02", 4, "d", "二胖", "陈默！就等你了，输的买冰棍！", "二胖坐在机子前的砖头上，回头朝陈默招手，脸上满是得意。", "中景", "fix", ["二胖", "童年陈默", "小磊"], "dm", "兴奋", "medium shot, chubby rural Chinese boy sits on a brick in front of an old arcade cabinet, turning back to wave eagerly, thin boy and another boy beside him, village shop background"),
        S("03", 4, "d", "童年陈默", "来就来，我八神庵练会了！", "陈默挤到机子前，从裤兜掏出两枚硬币，啪地拍在机台上，一脸不服。", "中景", "fix", ["童年陈默", "二胖", "小磊"], "dm", "得意", "medium shot, barefoot boy in faded T-shirt squeezes in front of an old arcade cabinet, slapping two small coins onto the control panel with a confident grin, two boys watching, morning light"),
        S("04", 3, "a", "", "", "特写：两枚硬币投进投币口，机箱哐当一声，陈默的手攥住摇杆。", "近景", "fix", ["童年陈默"], "a", "兴奋", "close-up of a child's hand dropping two metal coins into the coin slot of a worn arcade cabinet, then gripping a red ball-top joystick, dim blue screen light, vintage 1990s"),
        S("05", 4, "d", "二胖", "看招！葵花三连！", "二胖猛搓摇杆，另一只手啪啪拍在按键上，脖子都跟着使劲，整个人晃来晃去。", "中景", "fix", ["二胖", "童年陈默", "小磊"], "dm", "激动", "medium shot, chubby boy leans over an old arcade cabinet, furiously wiggling the joystick and slapping the buttons, neck straining, two boys watching closely, village shop morning"),
        S("06", 4, "d", "童年陈默", "哎哎哎——我怎么又倒了！", "陈默双手拍在机台上，瞪着屏幕，一脸不服气，转身就要去掏二胖的口袋。", "中景", "fix", ["童年陈默", "二胖", "小磊"], "dm", "不服", "medium shot, barefoot boy slaps both hands on the arcade control panel and stares at the screen in disbelief, chubby boy grinning beside him, morning blue screen light on their faces"),
        S("07", 4, "d", "老板", "小兔崽子，才几点就嚎，街坊都让你吵醒了！", "老板趿着拖鞋从柜台后探出头，嘴里叼着烟，手里的鸡毛掸子指了指墙上的挂钟。", "中景", "fix", ["老板", "童年陈默", "二胖", "小磊"], "d", "好笑", "medium shot, middle-aged village shop owner in flip-flops leans out from behind a wooden counter, a cigarette in his mouth, pointing a feather duster toward the wall clock, three boys in front of the arcade cabinet"),
        S("08", 4, "d", "二胖", "老板，再赊我俩币，放学还你！", "二胖搓着手凑到柜台前，笑得一脸讨好，陈默和小磊在后面偷笑。", "中景", "fix", ["二胖", "老板", "童年陈默", "小磊"], "dm", "讨好", "medium shot, chubby boy rubs his hands and leans toward a shop counter with a flattering grin, shopkeeper behind the counter unimpressed, two boys giggling behind him, morning daylight"),
        S("09", 4, "d", "老板", "赊你个头！赶紧上学去！", "老板把毛巾往肩上一搭，抄起鸡毛掸子作势要打，孩子们哄笑着往后缩。", "中景", "fix", ["老板", "二胖", "童年陈默", "小磊"], "dm", "好笑", "medium shot, village shop owner slings a towel over his shoulder and raises a feather duster playfully, three rural boys duck and laugh in front of an old arcade cabinet, morning"),
        S("10", 3, "a", "", "", "三个孩子一哄而散，抄起地上的书包、水壶和半根冰棍棍就往外冲。", "中全景", "fix", ["童年陈默", "二胖", "小磊"], "a", "慌乱", "wide shot, three rural Chinese boys snatch up their cloth schoolbags from the dirt ground and scatter out of a village shop entrance, dust rising, morning sunlight, comic energy"),
        S("11", 4, "d", "小磊", "完了完了，预备铃要响了！", "小磊边跑边把书包甩上肩，凉鞋带子拖在地上，跑得书包一颠一颠。", "中景", "fix", ["小磊", "童年陈默", "二胖"], "dm", "慌张", "medium shot, thin rural Chinese boy runs while swinging a canvas schoolbag onto his shoulder, panicked face, sandals flapping, two friends running behind him down a village lane"),
        S("12", 4, "a", "", "", "三人拐进村巷，一脚踩进黄泥路上的水洼，泥点子溅了一裤腿。", "中全景", "fix", ["童年陈默", "二胖", "小磊"], "w", "慌乱", "wide full-body shot, three barefoot boys sprint through a rutted yellow mud village road, splashing through a rainwater puddle, mud spraying onto their trousers, old brick houses around, morning", scene_need="cross_screen"),
        S("13", 4, "v", "", "那条黄泥路，一下雨能陷住半个鞋底。", "远景：三个小小的背影在黄泥路上狂奔，路面坑坑洼洼，两条牛车辙里积着浑黄的雨水。", "远景", "pull", ["童年陈默", "二胖", "小磊"], "r", "怀念", "wide shot from behind, three small rural boys run along a deeply rutted yellow mud road, muddy puddles in the wheel tracks, low grey brick houses and fields, morning haze, 1990s film still"),
    ],
})

# ───────────────────────── S03 黄泥路·上学路上 ─────────────────────────
SCENES.append({
    "title": "黄泥路·上学路上",
    "location": "村口集合与清晨村巷", "time_of_day": "清晨", "emotion": "慌张、打闹、得意",
    "ambient": "脚步踩泥声、水花、书包带晃动、远处预备铃",
    "summary": "三人沿着黄泥路狂奔，二胖的鞋陷进泥里，陈默溅了他一后背泥，一路追打，踩着铃声钻进了校门。",
    "shots": [
        S("01", 4, "a", "", "", "三人沿着黄泥路往学校跑，路面被牛车碾出两道深辙，路边野草沾着露水。", "中全景", "fix", ["童年陈默", "二胖", "小磊"], "w", "急迫", "wide full-body tracking style shot, three rural Chinese boys jog along a rutted yellow mud road between green rice fields, dew on roadside grass, early morning light", scene_need="cross_screen"),
        S("02", 3, "d", "童年陈默", "二胖，你鞋呢？", "陈默边跑边回头，看见二胖一只脚光着，另一只脚趿着凉鞋。", "中景", "fix", ["童年陈默", "二胖", "小磊"], "dm", "好笑", "medium shot while jogging, barefoot boy looks back over his shoulder with a surprised grin, chubby boy behind him running with one sandal missing, yellow mud road, morning"),
        S("03", 4, "d", "二胖", "陷泥里了！别管了，快跑！", "二胖低头一瞅自己的光脚，咧嘴一笑，单脚蹦了两步继续往前跑。", "中景", "fix", ["二胖", "童年陈默", "小磊"], "dm", "不在乎", "medium shot, chubby barefoot boy hops on one foot along a yellow mud road, one sandal in his hand, laughing, two boys running beside him, morning sunlight"),
        S("04", 4, "d", "小磊", "陈默，你作业写了没？", "小磊喘着气问，书包在背后一颠一颠，额头上全是汗。", "中景", "fix", ["小磊", "童年陈默", "二胖"], "dm", "担心", "medium shot, thin rural boy jogs while looking sideways at his friend, canvas schoolbag bouncing on his back, sweaty forehead, muddy village road, morning"),
        S("05", 3, "d", "童年陈默", "写了！昨晚搓麻将前写的。", "陈默拍着胸脯，眼神飘了一下，脚下没停。", "中景", "fix", ["童年陈默", "小磊", "二胖"], "dm", "嘴硬", "medium shot, barefoot boy pats his chest confidently while jogging, eyes darting sideways, two friends running alongside, yellow mud road, morning"),
        S("06", 4, "v", "", "那时候上学全靠两条腿，泥路就是跑道。", "三个孩子跑过田埂，稻子绿得发亮，远处村庄的炊烟一缕一缕升起来。", "全景", "pull", ["童年陈默", "二胖", "小磊"], "w", "怀念", "wide shot, three boys run along an earthen ridge beside bright green rice paddies, village cooking smoke rising in the distance, yellow mud road, golden morning, 1990s rural China", scene_need="cross_screen"),
        S("07", 4, "a", "", "", "陈默故意一脚踩进路边水洼，溅起的黄泥水正好糊上二胖的后背。", "中景", "fix", ["童年陈默", "二胖"], "a", "调皮", "medium shot, barefoot boy stomps into a roadside puddle, yellow muddy water splashes onto the back of the chubby boy in front, comic moment, mud road, morning light"),
        S("08", 4, "d", "二胖", "好你个陈默！看我不踩回来！", "二胖转身就撵，伸长胳膊去抓陈默的书包带子，凉鞋在泥里啪嗒响。", "中景", "fix", ["二胖", "童年陈默", "小磊"], "dm", "不服", "medium shot, chubby boy spins around and lunges after his friend, one hand reaching for the boy's canvas schoolbag strap, barefoot on a yellow mud road, morning"),
        S("09", 4, "a", "", "", "两人在黄泥路上你追我赶，小磊跟在后面笑得直不起腰，书包滑到胳膊弯。", "中全景", "fix", ["童年陈默", "二胖", "小磊"], "w", "欢闹", "wide shot, two rural boys chase each other around a muddy pothole on a yellow dirt road, the third boy follows laughing, schoolbags swinging, morning sunlight, playful chaos", scene_need="cross_screen"),
        S("10", 4, "d", "小磊", "别闹了，校门要关了！", "小磊指着前方土墙围着的学校，急得直蹦，校门口的旧铁门正吱呀呀往里合。", "中景", "fix", ["小磊", "童年陈默", "二胖"], "dm", "焦急", "medium shot, thin boy points ahead desperately at a rural school gate closing in the distance, two friends stop chasing, morning light, yellow mud road"),
        S("11", 4, "a", "", "", "学校铁门半掩，三人一猫腰从门缝钻进去，撞得门口破自行车叮当乱响。", "中全景", "fix", ["童年陈默", "二胖", "小磊"], "a", "慌乱", "wide shot, three boys duck low and squeeze through a half-open iron school gate, bumping an old parked bicycle that rattles, yellow mud on their legs, morning, rural school yard"),
        S("12", 4, "d", "童年陈默", "安全，第一节课是数学。", "陈默贴着走廊墙根站定，长长舒了一口气，回头冲二胖挤了挤眼。", "中景", "fix", ["童年陈默", "二胖", "小磊"], "dm", "庆幸", "medium shot, barefoot boy leans against a weathered school corridor wall, exhaling in relief and winking at his friends, morning sunlight through the corridor, 1990s rural school"),
    ],
})

# ───────────────────────── S04 土坯教室·上课 ─────────────────────────
SCENES.append({
    "title": "土坯教室·上课",
    "location": "教学楼与教室后排", "time_of_day": "上午", "emotion": "无聊、走神、紧张、好笑",
    "ambient": "窗外蝉鸣、粉笔敲黑板、木凳吱呀、旧吊扇声",
    "summary": "闷热的土坯教室里，二胖约陈默下课去操场斗鸡；陈默走神被老师点名念课文，把“知了”念出了声，脑门挨了一记粉笔头。",
    "shots": [
        S("01", 4, "v", "", "教室是土坯房，窗户糊着旧报纸。", "教室全景：斑驳的土墙、开裂的黑板、木板搭在砖头上的课桌，糊着旧报纸的窗户被风吹得哗哗响。", "全景", "pull", ["童年陈默", "二胖", "小磊", "老师"], "r", "怀念", "wide shot inside a 1990s rural Chinese mud-brick classroom, cracked blackboard, rough wooden desks propped on bricks, torn newspaper taped over the windows fluttering in the wind, dusty sunlight beams"),
        S("02", 4, "a", "", "", "陈默坐在后排，课本立在桌上挡住脸，手却在桌肚里偷偷叠着纸包。", "中景", "fix", ["童年陈默"], "a", "无聊", "medium shot, rural Chinese boy sits at a rough wooden desk in the back row, propping an open textbook in front of his face while folding paper under the desk, sunlit dusty classroom"),
        S("03", 4, "d", "二胖", "下课去操场斗鸡不？", "二胖从前面座位扭过头，嘴唇几乎不动地小声问，眼睛却盯着黑板。", "中景", "fix", ["二胖", "童年陈默"], "dm", "鬼祟", "medium close-up, chubby boy twists around in his wooden seat and whispers back toward the rear row, lips barely moving, eyes locked on the blackboard, rural classroom daylight"),
        S("04", 4, "d", "童年陈默", "斗！谁敢跟我单挑？", "陈默眼睛一亮，压低声音，双手在桌下比了个膝盖往前顶的手势。", "中景", "fix", ["童年陈默", "二胖"], "dm", "兴奋", "medium close-up, rural boy's eyes light up as he whispers to the chubby boy in front, making a playful knee-knock gesture under his desk, old classroom, daylight"),
        S("05", 4, "d", "老师", "陈默，把这段课文念一遍。", "讲台上的老师推了推眼镜，用半截粉笔在黑板上敲了两下。", "中景", "fix", ["老师", "童年陈默", "二胖", "小磊"], "d", "严肃", "medium shot, rural Chinese schoolteacher in a faded shirt stands at the blackboard holding chalk, looking toward the back row, wooden desks in foreground, dusty sunlight"),
        S("06", 4, "a", "", "", "陈默腾地站起来，木凳“哐当”倒在地上，后排的二胖和小磊憋笑憋得直抖。", "中景", "fix", ["童年陈默", "二胖", "小磊"], "a", "尴尬", "medium shot, rural boy jumps up from his seat, wooden stool clattering to the floor, two classmates behind him shaking with suppressed laughter, old mud-brick classroom"),
        S("07", 4, "d", "童年陈默", "知了……知了在树上叫……", "陈默捧着课本，拉长了调子念，眼睛却瞟着窗外大槐树上的知了。", "中近景", "fix", ["童年陈默"], "d", "走神", "medium close-up, rural boy stands holding a worn textbook, reading in a drawn-out sing-song voice while glancing sideways at the sunny window, old classroom, dust in the light"),
        S("08", 3, "d", "老师", "什么知了？看黑板！", "老师手里的粉笔头“嗖”地飞出去，精准地敲在陈默脑门上。", "中景", "fix", ["老师", "童年陈默", "二胖", "小磊"], "dm", "严厉", "medium shot, teacher flicks a piece of chalk with a stern face toward the back row, the boy's eyes widen as the chalk flies toward his forehead, classmates watching, old classroom"),
        S("09", 4, "a", "", "", "粉笔头在陈默脑门上弹开，他缩着脖子一吐舌头，二胖和小磊笑得趴在桌上。", "中景", "fix", ["童年陈默", "二胖", "小磊"], "a", "好笑", "medium shot, chalk bounces off a rural boy's forehead, he ducks his head and sticks out his tongue, two boys burst out laughing over their desks, sunlit mud-brick classroom"),
        S("10", 4, "d", "老师", "下课铃一响，谁都不许在教室闹！", "老师用黑板擦重重拍了两下讲台，目光扫过后排，嘴角却忍着一点笑。", "中景", "fix", ["老师", "童年陈默", "二胖", "小磊"], "d", "无奈", "medium shot, rural teacher taps a felt blackboard eraser on the desk, scanning the class with a stern look and a hint of a hidden smile, blackboard behind, morning light"),
        S("11", 3, "a", "", "", "教室后墙的旧挂钟慢慢走到十点，窗外一阵长长的蝉鸣，电铃突然炸响，二胖第一个弹起来。", "中景", "fix", ["二胖", "童年陈默", "小磊"], "a", "兴奋", "medium shot of a chubby rural boy springing up from his wooden desk as a worn school bell rings, other boys turning with excitement, old classroom, bright summer daylight"),
    ],
})

# ───────────────────────── S05 黄泥操场·组团斗鸡 ─────────────────────────
SCENES.append({
    "title": "黄泥操场·组团斗鸡",
    "location": "教学楼与教室后排", "time_of_day": "课间", "emotion": "热血、起哄、得意、不服",
    "ambient": "蝉鸣、长绳抽地声、孩子起哄声、上课电铃",
    "summary": "下课铃一响，男生们冲向黄泥操场组团斗鸡——两边对两边：各自单脚站立，另一腿屈膝抬到腰胯，双手抓住脚踝，面对面轻碰膝盖；脚落地算输。二胖落地认输后大家笑闹，小磊在旁边跳长绳。",
    "shots": [
        S("01", 4, "a", "", "", "铃声一响，几个男孩冲出教室，欢呼着扑向黄泥操场，尘土在光脚板下扬起来。", "中全景", "fix", ["童年陈默", "二胖", "小磊", "同学"], "w", "兴奋", "wide full-body shot, rural boys burst out of a mud-brick school building and run onto a dusty yellow mud playground, bare feet kicking up dust, old locust trees, summer midday", scene_need="cross_screen"),
        S("02", 4, "v", "", "下课十分钟，操场就是我们的战场。", "远景：黄泥操场坑坑洼洼，一半黄土一半野草，几个孩子正分成两拨往操场两头跑。", "远景", "pull", ["童年陈默", "二胖", "小磊", "同学"], "r", "怀念", "wide establishing shot of a 1990s rural school playground, uneven yellow dirt and patches of wild grass, old wooden basketball hoop, boys splitting into two groups in the distance, bright summer sun"),
        S("03", 3, "d", "二胖", "斗鸡！两边对两边，二打二！", "二胖把书包往地上一甩，撸起袖子，大步站到操场中央，朝对面一扬下巴。", "中景", "fix", ["二胖", "童年陈默", "小磊", "同学"], "dm", "热血", "medium shot, chubby rural boy throws his canvas schoolbag onto the yellow dirt and stomps to the center of the playground, sleeves rolled, chin raised, other boys watching around him"),
        S("04", 4, "d", "童年陈默", "我跟小磊一边，二胖跟同学一边！", "陈默把鞋一蹬，光脚踩进还温热的黄泥地，伸手把小磊拽到自己身边。", "中景", "fix", ["童年陈默", "二胖", "小磊", "同学"], "dm", "挑衅", "medium shot, barefoot boy kicks off his sandals, plants his feet on the yellow mud playground and pulls a thin boy beside him, chubby boy and another boy opposite, summer daylight"),
        S("05", 3, "d", "小磊", "老规矩，脚落地算输，出圈也算输！", "小磊叉着腰站在两拨人中间，手里举着一根槐树枝当裁判旗，一脸神气。", "中景", "fix", ["小磊", "童年陈默", "二胖", "同学"], "dm", "神气", "medium shot, thin rural boy stands between two teams with hands on his hips, holding up a locust twig like a referee flag, proud grin, dusty yellow school playground"),
        S("06", 2.5, "a", "", "", "两边对两边站成两排，各自单脚站立，另一腿屈膝抬到腰胯，双手抓住抬起的脚踝和裤脚，面对面抱膝对峙，身体微倾保持平衡，笑着较劲。", "中全景", "fix", ["童年陈默", "小磊", "二胖", "同学"], "a", "专注", "medium-wide full-body shot of four 10-year-old rural Chinese boys facing off on a dusty yellow dirt school playground, each stands on one supporting leg with the other knee bent and lifted to waist height, both hands gripping the raised ankle and trouser cuff, black handmade cloth shoes, playful standoff, natural limbs, five fingers", motion="0-1.2s the four boys settle onto one supporting leg and lift the other knee to waist height, both hands gripping the ankle; 1.2-2.5s they lean slightly toward each other and hold the playful standoff, small balance hops, mouths closed"),
        S("07", 2.5, "a", "", "", "陈默和二胖面对面单脚站立，抬起的膝盖在画面中间轻轻相碰两下，双手仍抓着自己的脚踝，脚不落地，两人笑着较劲。", "中景", "fix", ["童年陈默", "二胖"], "a", "较劲", "medium two-shot of two 10-year-old rural Chinese boys facing each other on a dusty yellow dirt school playground, both stand on one supporting leg with the other knee lifted to waist height, both hands gripping their own raised ankle, raised knees gently meeting at the center, black handmade cloth shoes, playful strained grins, natural limbs, five fingers", motion="0-1.0s both boys hop once on the supporting foot while holding the raised ankle; 1.0-2.5s their raised knees gently bump and press together twice, bodies lean for balance, playful grins, mouths closed, no falling"),
        S("08", 2.0, "a", "", "", "二胖单脚撑着，双手仍抱着抬起的腿，脸涨红，咬牙笑着稳住身体，没有摔倒。", "近景", "fix", ["二胖"], "a", "笑闹", "medium close-up reaction shot of one chubby 10-year-old rural Chinese boy, raised knee held by both hands, faded gray T-shirt, face flushed, teeth clenched in a playful strained laugh, leaning to keep balance, natural hands with five fingers", motion="0-2.0s the chubby boy keeps balancing on one leg, shoulders shake with silent laughter, face scrunches then breaks into a grin, mouth stays closed, no fall"),
        S("09", 2.5, "a", "", "", "二胖笑着把抬起的脚放回黄泥地认输，陈默拍手大笑，小磊拍他肩膀起哄，三人都穿着布鞋，没有人摔倒受伤。", "中全景", "fix", ["童年陈默", "二胖", "小磊"], "a", "笑闹", "medium-wide full-body shot of three 10-year-old rural Chinese boys laughing on a dusty yellow dirt school playground, chubby boy with both feet on the dirt waving in laughing surrender, friends clapping and patting his shoulder, black handmade cloth shoes, no fall, no injury, natural limbs, five fingers", motion="0-1.2s the chubby boy lowers his raised foot onto the dirt and waves one hand in laughing surrender; 1.2-2.5s the thin boy claps and the striped-shirt boy pats his shoulder, all three laugh, nobody falls"),
        S("17", 3, "a", "", "", "操场另一头，小磊和同学甩着长绳跳得正欢，绳子啪嗒啪嗒抽在黄泥地上。", "中全景", "fix", ["小磊", "同学", "童年陈默"], "a", "欢快", "wide shot on a dusty yellow school playground, two rural boys turn a long rope while another boy jumps over it, rope slapping the mud, bare feet hopping, summer sunlight, playful"),
        S("18", 4, "d", "小磊", "上课啦——快跑啊！", "电铃突然响起，孩子们单脚跳着、光脚拎着鞋，乱哄哄往教室冲。", "中全景", "fix", ["小磊", "童年陈默", "二胖", "同学"], "dm", "慌张", "wide shot, school bell ringing, barefoot rural boys scatter across the yellow dirt playground toward an old school building, one still hopping on one leg, carrying sandals, dust rising, summer midday"),
    ],
})

# ───────────────────────── S06 放学晒场·打麻将、打包、打硬币 ─────────────────────────
SCENES.append({
    "title": "放学晒场·打麻将、打包、打硬币",
    "location": "晒场游戏与摔跤", "time_of_day": "放学后", "emotion": "热闹、鬼祟、得逞、耍赖、欢乐",
    "ambient": "麻将牌哗啦搓洗声、纸包拍地声、硬币叮当、笑声",
    "summary": "放学后的晒场上，四个孩子围坐在旧麻袋片上打麻将，两只手哗啦哗啦搓洗牌；二胖偷偷藏牌推倒喊“胡了”诈胡，被小磊一眼抓包刮鼻子；接着拍纸包、砖头上打硬币。",
    "shots": [
        S("01", 4, "v", "", "放学铃一响，晒场就成了我们的天下。", "远景：金色草垛旁，压得平平整整的晒场上，几个孩子围坐在黄泥地中央，书包扔了一地。", "远景", "pull", ["童年陈默", "二胖", "小磊", "同学"], "r", "怀念", "wide establishing shot of a rural threshing ground after school, flat packed yellow earth, golden haystacks, four small boys sitting in a circle on the ground, schoolbags tossed nearby, warm afternoon light"),
        S("02", 4, "a", "", "", "四个孩子围坐在一块旧麻袋片上，中间摊着一副磨得发亮的旧麻将牌，两只手在牌堆里来回搓洗，哗啦哗啦响。", "中景", "fix", ["童年陈默", "二胖", "小磊", "同学"], "a", "兴奋", "medium shot, four rural boys sit cross-legged around an old burlap sack on packed yellow earth, both hands sliding a pile of worn mahjong tiles back and forth to wash and shuffle them by hand, haystacks behind, afternoon sun"),
        S("03", 3, "d", "二胖", "手洗牌啊，谁也别偷看！", "二胖两只手掌在牌堆里哗啦哗啦推着洗牌，下巴抬得老高，一脸神气。", "中景", "fix", ["二胖", "童年陈默", "小磊", "同学"], "dm", "神气", "medium shot, chubby rural boy sits cross-legged on the ground pushing mahjong tiles around with both palms to shuffle them, chin raised proudly, three friends around the sack, haystacks in background"),
        S("04", 3, "d", "小磊", "你洗个牌，老往袖口蹭啥？", "小磊盯着二胖的袖口，眼睛一眯，伸手就要去拽。", "中景", "fix", ["小磊", "二胖", "童年陈默", "同学"], "dm", "起疑", "medium shot, thin rural boy squints suspiciously and reaches toward the chubby boy's sleeve, mahjong tiles scattered on an old sack between them, threshing ground, afternoon sun"),
        S("05", 4, "a", "", "", "四人码牌、摸牌、碰牌，打得有模有样；二胖右手假装摸牌，左手却悄悄把一张牌塞进袖口。", "中景", "fix", ["童年陈默", "二胖", "小磊", "同学"], "a", "鬼祟", "medium shot, four rural boys play mahjong on a burlap sack on yellow dirt, tiles lined up in front of each boy, chubby boy reaches for a tile with his right hand while his left hand sneaks a tile toward his sleeve, friends focused on their hands"),
        S("06", 3, "d", "二胖", "胡了！清一色！刮鼻子！", "二胖哗啦一声把牌推倒，手舞足蹈地蹦起来，笑得一脸得逞。", "中景", "fix", ["二胖", "童年陈默", "小磊", "同学"], "dm", "得意", "medium shot, chubby rural boy pushes his row of mahjong tiles down flat with a triumphant shout, arms raised, beaming with a smug grin, three friends leaning in, haystacks behind"),
        S("07", 4, "d", "小磊", "等等！你这牌……怎么多一张？", "小磊一把按住二胖的牌，一张一张数过去，眉头越皱越紧。", "中景", "fix", ["小磊", "二胖", "童年陈默", "同学"], "dm", "犀利", "medium shot, thin rural boy presses his hand on the chubby boy's face-down mahjong tiles and counts them one by one, frowning, the chubby boy suddenly looking nervous, threshing ground"),
        S("08", 4, "d", "童年陈默", "诈胡！抓到了！快刮鼻子！", "陈默一把撸起二胖的袖子，那张偷藏的麻将牌正从他袖口里滑出来。", "中景", "fix", ["童年陈默", "二胖", "小磊", "同学"], "dm", "兴奋", "medium shot, thin rural boy yanks up the chubby boy's sleeve and a hidden mahjong tile slips out onto the ground, two other boys pointing, chubby boy caught red-handed"),
        S("09", 4, "a", "", "", "二胖被三个人按着刮鼻子，抓耳挠腮地嘿嘿直笑，满场都是起哄声。", "中景", "fix", ["二胖", "童年陈默", "小磊", "同学"], "a", "窘迫", "medium shot, chubby rural boy sits on the yellow dirt scratching his head with an embarrassed laugh while two friends reach playfully toward his nose, mahjong tiles scattered on the sack, haystacks behind"),
        S("10", 4, "v", "", "麻将不算本事，打包才是硬功夫。", "三个孩子挪到晒场另一边，从书包里掏出一摞折好的纸包——方方正正，厚薄不一。", "中景", "fix", ["童年陈默", "二胖", "小磊"], "a", "兴奋", "medium shot, three rural boys sit on the yellow dirt pulling a stack of folded paper packets from canvas schoolbags, square paper packets of different thickness, haystacks, late afternoon light"),
        S("11", 4, "d", "小磊", "看我的！一个包赢你仨！", "小磊把一个纸包平放在地上，高高扬起手里的纸包，鼓足了劲。", "中景", "fix", ["小磊", "童年陈默", "二胖"], "dm", "自信", "medium shot, thin rural boy kneels on packed yellow earth, one paper packet flat on the ground, raising his own folded paper packet high with one hand, determined face, afternoon sun"),
        S("12", 4, "a", "", "", "纸包“啪”地砸在地上，掀起一层黄灰，对面的纸包翻了个面，孩子们齐声起哄。", "中景", "fix", ["童年陈默", "二胖", "小磊"], "a", "兴奋", "medium shot, a folded paper packet slaps hard onto the packed dirt, puff of yellow dust, the paper packet on the ground flips over, boys cheering around, afternoon sunlight"),
        S("13", 4, "d", "二胖", "该我了！我一拍一个准！", "二胖鼓着腮帮子，把纸包拍得震天响，拍完还对着发红的手心直吹气。", "中景", "fix", ["二胖", "童年陈默", "小磊"], "dm", "嘴硬", "medium shot, chubby rural boy slaps a paper packet onto the dirt with all his strength, cheeks puffed, then blows on his red palm, two friends laughing, rural threshing ground"),
        S("14", 5, "d", "童年陈默", "来，打硬币！谁先磕下来归谁。", "陈默在草垛边搬来半块红砖，从兜里掏出几枚一分、两分的硬币，一枚枚叠在砖头上。", "中景", "fix", ["童年陈默", "二胖", "小磊"], "dm", "认真", "medium shot, thin rural boy stacks several small metal coins on half a red brick beside a haystack, other boys crouching close, sunlit yellow threshing ground"),
        S("15", 4, "a", "", "", "三个孩子退到五步开外，轮流用一块磨得发亮的铜板朝砖头上的硬币砸去。", "中全景", "fix", ["童年陈默", "二胖", "小磊"], "a", "专注", "wide shot, three rural boys stand several steps away from a red brick topped with stacked coins, one boy holds a flat metal piece poised to throw, haystacks in background, afternoon sun"),
        S("16", 3, "d", "小磊", "看我的，一发入魂！", "小磊眯起一只眼瞄了半天，铜板甩出去，歪到一边，砖头上的硬币纹丝不动。", "中景", "fix", ["小磊", "童年陈默", "二胖"], "dm", "自信", "medium shot, thin rural boy squints one eye aiming carefully, arm cocked back with a flat metal piece, brick with coins in front of him, two friends watching, afternoon light"),
        S("17", 4, "d", "二胖", "哈哈哈，臭手！瞧我的——当！", "二胖抡圆了胳膊把铜板砸过去，正中砖头，硬币“当啷”掉下来两枚。", "中景", "fix", ["二胖", "童年陈默", "小磊"], "dm", "得意", "medium shot, chubby rural boy swings his arm and hurls a flat metal piece at the brick, coins knocked off and tumbling down, two boys reacting with surprise, threshing ground"),
        S("18", 4, "v", "", "那时候的快乐，几分钱就能赢一下午。", "夕阳把草垛染成金色，二胖扑过去把硬币攥进手心，孩子们的笑声顺着黄泥路飘出去老远。", "全景", "pull", ["童年陈默", "二胖", "小磊"], "r", "怀念", "wide shot at golden hour on a rural threshing ground, chubby boy scoops coins off the dirt into his fist, friends laughing around him, haystacks glowing, long shadows"),
    ],
})

# ───────────────────────── S07 河沟·抓鱼和游泳 ─────────────────────────
SCENES.append({
    "title": "河沟·抓鱼和游泳",
    "location": "河边游泳与玩闹", "time_of_day": "午后", "emotion": "炎热、专注、欢呼、痛快",
    "ambient": "流水声、蝉鸣、水花、喊声、鱼尾拍水、孩子们的笑闹声",
    "summary": "一群孩子光脚扛着抄网摸鱼，陈默一个猛子扎进桥墩，抱出四五斤重的大青鱼；七八个光膀子小孩爬上老石桥，一个接一个往河里跳，扑通扑通水花四溅，嘻嘻哈哈在河里打水仗。",
    "shots": [
        S("01", 4, "v", "", "太阳晒得人发昏，我们扛着抄网往河里跑。", "远景：清亮的河沟在太阳底下泛着白光，老石桥横在水面上，七八个孩子光着脚扛着长柄抄网跑来。", "远景", "pull", ["童年陈默", "二胖", "小磊", "同学"], "w", "期待", "wide establishing shot of a rural Chinese river on a hot summer day, clear water sparkling, old concrete bridge in the distance, a group of seven or eight barefoot rural children running along the bank carrying long-handled scoop nets", scene_need="cross_screen"),
        S("02", 4, "a", "", "", "孩子们把鞋甩在岸边，裤腿卷一截，扛着长柄抄网踩进齐膝深的河水里。", "中全景", "fix", ["童年陈默", "二胖", "小磊", "同学"], "a", "兴奋", "wide shot, a group of barefoot rural children roll up their trousers and wade into a shallow river carrying long-handled scoop nets, sandals left on the bank, summer sunlight sparkling on water"),
        S("03", 4, "d", "村里大叔", "把抄网拿稳，别让鱼钻进草里去！", "村里大叔站在桥下浅水处，光着膀子扶着抄网，笑着指点几个孩子。", "中景", "fix", ["村里大叔", "童年陈默", "二胖", "小磊"], "dm", "爽朗", "medium shot, middle-aged rural man stands waist-deep in a shallow river holding a scoop net, gesturing to boys, summer sun, clear water"),
        S("04", 3, "d", "二胖", "这边有鱼！快抄！", "二胖指着水草边一道黑影，举着抄网一猛子扎过去，水花四溅。", "中景", "fix", ["二胖", "童年陈默", "小磊"], "dm", "兴奋", "medium shot, chubby boy in shallow river points at the water plants and lunges with his scoop net, splashing water, two friends behind him, summer riverbank"),
        S("05", 4, "d", "童年陈默", "我摸到一条！哎——又跑了！", "陈默蹲在石头缝边，手从水下抽出来，一条小鲫鱼从他指缝里一挣，滑回水里。", "中景", "fix", ["童年陈默", "二胖", "小磊"], "dm", "懊恼", "medium shot, thin barefoot boy crouches in a shallow river holding his dripping hands toward a small fish slipping away through his fingers, water splashing, summer sunlight"),
        S("06", 4, "d", "小磊", "笨死了！看我的，浑水摸鱼！", "小磊弯着腰，两只手在水底来回摸，屁股撅得老高，一脸自信。", "中景", "fix", ["小磊", "童年陈默", "二胖"], "dm", "嘴硬", "medium shot, thin boy bends over in shallow river water, both hands groping the muddy riverbed, trousers rolled above his knees, friends watching, summer"),
        S("07", 4, "a", "", "", "小磊脚下一滑，“扑通”一屁股坐进水里，溅起一大片水花，裤子全湿了，周围的伙伴哈哈大笑。", "中全景", "fix", ["小磊", "童年陈默", "二胖", "同学"], "a", "滑稽", "wide shot, thin rural boy slips and plops down into shallow river water, big splash, soaking his rolled-up trousers, several friends around him laughing, summer river"),
        S("08", 4, "d", "二胖", "哈哈哈！鱼没摸到，先洗了个澡！", "二胖笑得直拍水面，水花溅了小磊一脸，小磊抹了把脸也乐了。", "中景", "fix", ["二胖", "小磊", "童年陈默"], "dm", "大笑", "medium shot, chubby barefoot boy in the river laughs and slaps the water, splashing a thin boy sitting in the water, summer daylight"),
        S("09", 4, "v", "", "我们光着脚，一路摸到了石桥底下。", "孩子们拎着抄网，沿着河岸摸到桥墩边的深水处，水面平静得发绿。", "全景", "push", ["童年陈默", "二胖", "小磊", "同学"], "w", "专注", "wide shot, a group of barefoot rural children wade with scoop nets toward the shadow under an old concrete river bridge, deep greenish tranquil water near the bridge pier, reeds along the bank, hot summer day", scene_need="cross_screen"),
        S("10", 4, "d", "童年陈默", "别出声，桥墩底下有条大的！", "陈默伏在桥墩边，盯着水下一道青灰色的长影子，手指竖在嘴边示意同伴安静。", "中近景", "fix", ["童年陈默", "二胖", "小磊"], "dm", "紧张", "medium close-up, barefoot boy crouches by a concrete bridge pier, finger to his lips, eyes fixed on the water, two friends behind him lowering their nets, summer river"),
        S("11", 4, "a", "", "", "陈默深吸一口气，一个猛子扎进绿汪汪的河水里，水面咕嘟咕嘟冒出一串水泡。", "中全景", "track", ["童年陈默", "二胖", "小磊"], "a", "紧张", "wide shot under an old concrete river bridge, barefoot boy in faded shorts takes a breath and dives headfirst into the green river water, splash and bubbles, two friends leaning over the bank watching", motion="the boy bends knees, takes a breath, then dives forward into the water with a compact arc; splash rises and bubbles surface; friends crouch at the bank watching intently", api=True, cam_en="handheld follow shot that tracks the boy's dive into the river, camera dips slightly toward the water surface on splash, droplets in the air, dynamic summer action", scene_need="walk_in"),
        S("12", 4, "a", "", "", "几秒后，陈默哗地钻出水面，双手死死抠住一条大青鱼的鳃，鱼尾拼命拍水。", "中景", "track", ["童年陈默", "二胖", "小磊"], "a", "兴奋", "medium shot in the river, barefoot boy bursts up from the water holding a huge dark green carp with both hands, water streaming from his arms, the fish's tail splashing, two friends on the bank cheering", motion="the boy shoots up out of the water gasping, both hands clamped around a big dark carp, lifting it high as the tail thrashes and sprays droplets; friends jump up excitedly", api=True, cam_en="handheld follow shot rising out of the water with the boy as he lifts the big carp, fish tail splashing, bright sunlight glinting on wet skin, exciting action camera"),
        S("13", 4, "d", "二胖", "我的娘！四五斤的大青鱼！", "二胖凑过来看，眼睛瞪得溜圆，伸手去抱那条扑腾的大鱼，差点被鱼尾拍脸。", "中景", "fix", ["二胖", "童年陈默", "小磊"], "dm", "惊讶", "medium shot, chubby barefoot boy on the riverbank stares wide-eyed at a big dark carp held up by his friend, reaching out to touch it, summer sunlight on the water"),
        S("14", 4, "d", "童年陈默", "抄到鱼喽——今晚吃鱼喽！", "陈默把大青鱼高高举起，水珠顺着胳膊往下淌，笑得眼睛眯成一条缝。", "中景", "fix", ["童年陈默", "二胖", "小磊"], "dm", "欢呼", "medium shot, barefoot boy in wet shorts holds a big dark green carp high above his head, water dripping down his arms, grinning with pure joy, friends cheering, river and bridge behind"),
        S("15", 4, "d", "小磊", "鱼抓着了，该跳桥喽！大伙儿都上桥！", "小磊抹了把脸上的水，朝岸上一群光膀子的伙伴一挥手，带头往老石桥的台阶上跑。", "中全景", "fix", ["小磊", "童年陈默", "二胖", "同学"], "dm", "起哄", "wide shot, thin barefoot boy in wet shorts waves a group of friends toward the stone steps of an old concrete bridge, several barefoot rural children about ten years old scrambling up eagerly, river and summer sun behind"),
        S("16", 4, "a", "", "", "七八个光着膀子的小孩呼啦啦爬上老石桥，脱下的背心扔在桥栏上，挤在桥边探头往下看，又笑又喊。", "全景", "fix", ["童年陈默", "二胖", "小磊", "同学"], "a", "兴奋", "wide shot on an old concrete bridge over a rural river, a group of seven or eight barefoot rural children about ten years old in patched shorts crowd along the bridge railing, shirts tossed over the railing, leaning out to look at the water and laughing excitedly, summer afternoon"),
        S("17", 4, "d", "小磊", "看我的，我从桥上跳一个！", "小磊爬上桥栏，张开双臂，冲着桥下的人使劲招手，一脸神气，身后的伙伴跟着起哄。", "中全景", "fix", ["小磊", "童年陈默", "二胖", "同学"], "dm", "神气", "wide shot, thin barefoot boy stands on the weathered railing of an old concrete bridge, arms spread, waving down at friends, several kids cheering behind him, river sparkling below, summer afternoon"),
        S("18", 4, "a", "", "", "小磊喊了一嗓子从桥栏上一跃而下，“扑通”一声砸进河里，水花溅起老高，桥上的孩子哄堂大笑。", "全景", "track", ["小磊", "童年陈默", "二胖", "同学"], "a", "刺激", "wide shot of an old concrete bridge over a rural river, thin boy in patched shorts leaps from the railing with arms spread and a big grin, friends watching from the bridge and the water below, summer sunlight", motion="the boy springs off the bridge railing, arms spread, falls in a clean arc shouting with joy toward the river; a big white splash erupts when he hits the water; kids on the bridge and in the water laugh and cheer", api=True, cam_en="handheld tracking shot follows the boy's leap from the bridge down to the splash, camera pans down with him, water spray exploding, energetic summer action", scene_need="walk_out"),
        S("19", 4, "d", "二胖", "让开让开！我也跳一个！", "二胖捏着鼻子跑到桥栏边，胖肚子一挺，学着别人的样子往下喊。", "中景", "fix", ["二胖", "童年陈默", "小磊", "同学"], "dm", "兴奋", "medium shot on an old concrete bridge, chubby barefoot rural boy pinches his nose and runs to the railing, belly out, shouting down at the water, friends lined up behind him laughing, summer afternoon"),
        S("20", 4, "a", "", "", "桥上的孩子一个接一个往下跳：扑通！扑通！像下饺子一样砸进河里，水花溅成一片，个个张大嘴嘻嘻哈哈地笑。", "全景", "track", ["童年陈默", "二胖", "小磊", "同学"], "a", "狂欢", "wide shot of an old concrete bridge over a rural river on a hot summer day, a group of seven or eight barefoot rural children about ten years old jump off the bridge railing one after another into the river, multiple big white splashes bursting on the water, kids in midair with arms spread and huge laughing grins, kids bobbing in the water laughing", motion="0-1.2s one child leaps from the railing and hits the water in a big splash; 1.2-3s another child jumps right after, then a third, splashes erupting one after another; 3-4s several kids surface and laugh, spraying water at each other", api=True, cam_en="handheld tracking shot sweeping along the old bridge as kids jump off one after another, camera tilts down to the erupting splashes, dynamic joyful summer energy, water droplets in the air", scene_need="multi_blocking"),
        S("21", 4, "d", "村里大叔", "跳完就上来，别往桥墩那边游！", "村里大叔站在浅水处喊了一声，摇了摇头，脸上却带着笑。", "中景", "fix", ["村里大叔", "童年陈默", "二胖"], "dm", "无奈", "medium shot, middle-aged rural man waist-deep in the river shakes his head with a fond smile, pointing toward the bridge, kids jumping and swimming in background, summer sun"),
        S("22", 4, "a", "", "", "一群孩子在河里扑腾着打水仗，狗刨的、扎猛子的、互相泼水的，水花四溅，嘻嘻哈哈笑成一片。", "中全景", "track", ["童年陈默", "二胖", "小磊", "同学"], "a", "痛快", "wide shot in a rural river, a group of seven or eight barefoot rural children splash water at each other while wading and paddling, chubby boy dog-paddling fast, another diving under, big splashes, sunlight sparkling on water", motion="the kids slap the water and splash each other, chubby boy paddles forward kicking up spray, another ducks under a wave of water, everyone laughing and dodging", api=True, cam_en="handheld tracking shot moves across the splashing water fight, water droplets flying toward the lens, joyful energetic summer action", scene_need="cross_screen"),
        S("23", 4, "v", "", "河心水深两三米，我们泡到嘴唇发白才肯上岸。", "夕阳斜照，河面上几个光溜溜的小身影还在扑腾，岸边的衣服和凉鞋扔了一排。", "远景", "pull", ["童年陈默", "二胖", "小磊", "同学"], "r", "怀念", "wide shot at late afternoon on a rural river, a group of small barefoot children splashing and laughing in the water, old bridge, clothes and sandals scattered on the bank, warm golden light, 1990s summer"),
    ],
})

# ───────────────────────── S08 山坡瓜田·偷西瓜 ─────────────────────────
SCENES.append({
    "title": "山坡瓜田·偷西瓜",
    "location": "上山找西瓜", "time_of_day": "傍晚前", "emotion": "鬼祟、紧张、刺激、想笑",
    "ambient": "热风、蝉鸣、草丛窸窣、脚步、老汉吆喝、狗叫",
    "summary": "一伙孩子摸上坡先蹲在草里张望，见看瓜老汉在窝棚打盹，猫腰溜进瓜田敲瓜听响、悄悄摘瓜，小磊绊倒摔裂西瓜惊动老汉，被举着竹竿撵得连滚带爬，小磊跑丢一只鞋，一伙人抱着瓜钻进山背面另一道山坳。",
    "shots": [
        S("01", 4, "v", "", "二胖说，山那边有片西瓜地。", "土路往山坡上蜿蜒，七八个湿头发的孩子拎着衣服和抄网，猫着腰鬼鬼祟祟往上爬。", "中全景", "fix", ["童年陈默", "二胖", "小磊", "同学"], "w", "鬼祟", "wide shot, a group of seven or eight barefoot rural children with wet hair sneak up a winding dirt path on a green hillside, carrying shirts and a scoop net, watermelon field ahead, late afternoon light", scene_need="walk_in"),
        S("02", 4, "d", "二胖", "我昨天踩好点了，那瓜地没人看！", "二胖拍着胸脯，下巴朝山坡上一片绿油油的瓜地一扬，一脸笃定。", "中景", "fix", ["二胖", "童年陈默", "小磊", "同学"], "dm", "得意", "medium shot, chubby rural boy points toward a green watermelon patch on the hillside, patting his chest confidently, friends beside him, late afternoon"),
        S("03", 4, "d", "小磊", "先看看田里有没有人，别莽撞！", "小磊一把拉住二胖，缩着脖子往瓜田那头的地头窝棚瞟了一眼。", "中景", "fix", ["小磊", "童年陈默", "二胖", "同学"], "dm", "警惕", "medium shot, thin rural boy pulls the chubby boy back and peers toward a small field shelter by the watermelon patch, friends behind him, late afternoon"),
        S("04", 4, "d", "童年陈默", "都蹲下！先别出声，盯住地头窝棚。", "陈默一按手，七八个孩子齐刷刷伏低身子，藏进齐腰深的荒草里。", "中景", "fix", ["童年陈默", "二胖", "小磊", "同学"], "dm", "谨慎", "medium shot, thin barefoot boy crouches low in tall dry grass and signals his friends to stay down, a group of rural children ducking into the grass beside him, watching the watermelon field ahead, late afternoon"),
        S("05", 4, "a", "", "", "一伙人扒着草叶探头张望：田里静悄悄的，地头窝棚里看瓜老汉歪在竹椅上，蒲扇盖在脸上打盹。", "中全景", "fix", ["童年陈默", "二胖", "小磊", "看地人"], "a", "鬼祟", "wide shot, a group of rural children peek through tall grass toward a quiet watermelon field, in a small field shelter an old farmer dozes on a bamboo chair with a fan over his face, late afternoon sun, suspenseful"),
        S("06", 3, "d", "二胖", "嘘——老头打盹呢！没人！", "二胖压着嗓子，眉毛飞起来，一脸捡着便宜的笑。", "中近景", "fix", ["二胖", "童年陈默", "小磊"], "dm", "兴奋", "medium close-up, chubby rural boy whispers excitedly with raised eyebrows, crouched in tall grass, friends beside him, watermelon field blurred behind"),
        S("07", 4, "d", "童年陈默", "猫着腰，别踩瓜藤，悄悄摘！", "陈默往后一招手，带头猫腰钻出草丛，贴着瓜田边的田埂往前挪。", "中景", "fix", ["童年陈默", "二胖", "小磊", "同学"], "dm", "紧张", "medium shot, thin barefoot boy creeps out of tall grass bent low, waving friends forward along a field ridge toward watermelon vines, late afternoon"),
        S("08", 4, "a", "", "", "七八个孩子猫着腰溜进瓜田，贴着藤蔓一步步挪，大气不敢出，眼睛直勾勾盯着地上圆滚滚的大西瓜。", "中全景", "track", ["童年陈默", "二胖", "小磊", "同学"], "a", "鬼祟", "wide shot, a group of seven or eight barefoot rural children creep low into a hillside watermelon field, tiptoeing between the vines with wide eyes fixed on the round striped watermelons, silent and careful, late afternoon light", motion="the children sneaks into the watermelon field in a line, bending low and stepping carefully over the vines, glancing back toward the shelter, then reaching for the melons", cam_en="slow steady handheld tracking shot following the crouching children as they sneak among watermelon vines, suspenseful stealth mood"),
        S("09", 4, "d", "童年陈默", "别光挑大的，先敲敲听响！", "陈默蹲下，抱住一个大西瓜，屈起手指“咚咚”敲了两下，侧着耳朵听。", "中景", "fix", ["童年陈默", "二胖", "小磊"], "dm", "认真", "medium shot, thin rural boy crouches among watermelon vines, holds a big striped watermelon in one arm and knocks on it with his knuckles, listening intently, friends crouching beside him, watermelon field"),
        S("10", 3, "d", "二胖", "这个响！这个熟！", "二胖敲了敲旁边一个条纹亮得发光的瓜，迫不及待抱起来，还扭头冲大伙咧嘴一笑。", "中景", "fix", ["二胖", "童年陈默", "小磊", "同学"], "dm", "兴奋", "medium shot, chubby rural boy knocks on a bright striped watermelon and lifts it eagerly with both hands, grinning back at his friends, crouching in a watermelon field, warm afternoon sun"),
        S("11", 4, "a", "", "", "陈默一拧瓜蒂，二胖小磊各抱一个，旁边的伙伴也一人抄起一个，一伙人抱着瓜弯腰往外撤。", "中全景", "fix", ["童年陈默", "二胖", "小磊", "同学"], "a", "紧张", "wide shot, the barefoot boy twists a watermelon off the vine while his friends each grab a melon, a group of rural children hugging watermelons and creeping back out of the field in a line, late afternoon"),
        S("12", 3, "a", "", "", "小磊抱着瓜转身就跑，脚下一绊，瓜脱手滚进沟里磕成两半，“啪”一声脆响。", "中全景", "fix", ["小磊", "童年陈默", "二胖", "同学"], "a", "惊慌", "wide shot, thin rural boy stumbles while carrying a watermelon at the edge of the field, the melon slips from his arms and rolls into a ditch, cracking in two with a loud sound, friends turning in shock"),
        S("13", 4, "d", "看地人", "站住！谁家的小兔崽子！", "窝棚里的看瓜老汉一个激灵坐起来，掀掉脸上的蒲扇，抄起一根竹竿就追。", "中景", "fix", ["看地人", "童年陈默", "二胖", "小磊"], "dm", "愤怒", "medium shot, weathered old rural farmer jolts awake in a field shelter, throwing off his palm-leaf fan, grabbing a long bamboo pole and glaring toward the watermelon field, vines in foreground"),
        S("14", 4, "d", "二胖", "快跑快跑，他过来了！", "二胖抱起西瓜撒丫子就跑，跑得比谁都快，凉鞋都跑飞了一只。", "中景", "fix", ["二胖", "童年陈默", "小磊", "同学"], "dm", "慌张", "medium shot, chubby rural boy hugs a watermelon and sprints away in panic, one sandal flying off, dust kicking up on the hillside path, friends running behind"),
        S("15", 4, "d", "童年陈默", "别喊，瓜都让你抱掉了！", "陈默一边跑一边回头喊，上坡路跑得喘成风箱，手里也紧紧搂着个瓜。", "中景", "fix", ["童年陈默", "二胖", "小磊"], "dm", "着急", "medium shot, thin rural boy runs while clutching a watermelon and looking back over his shoulder, shouting, hillside dirt path, late afternoon"),
        S("16", 4, "a", "", "", "一伙人抱着瓜连滚带爬冲下山坡，小磊的凉鞋跑丢一只，挂在荆棘上晃荡，老汉举着竹竿在后面紧追。", "全景", "track", ["童年陈默", "二胖", "小磊", "同学"], "a", "惊慌", "wide shot, a group of rural children scramble down a steep dirt slope clutching watermelons, one sandal caught on a thorny bush, dust rising, old farmer with a bamboo pole chasing in the distant background", motion="the children tumble and slide down the dirt slope at full speed, arms full of watermelons, dust billowing behind them; one sandal flies off and snags on a thorn bush", api=True, cam_en="handheld chase camera follows the group scrambling down the hillside path, dynamic shake, dust and flying sandal, exciting chase cinematography", scene_need="walk_out"),
        S("17", 4, "a", "", "", "看瓜老汉追到坡顶，拄着竹竿喘粗气，看着几个小泥鳅跑远，嘴里骂骂咧咧。", "中景", "fix", ["看地人"], "a", "气喘", "medium shot, old rural farmer stands at the top of a dirt slope leaning on a bamboo pole, chest heaving, glaring down the hill, watermelon field and shed behind him, late afternoon"),
        S("18", 4, "a", "", "", "一伙人绕过山脊，一头钻进山背面另一道山坳的乱石荒草里，蹲下来大口喘气，怀里还死死抱着西瓜。", "中全景", "fix", ["童年陈默", "二胖", "小磊", "同学"], "a", "紧张", "wide shot, a group of seven or eight rural children duck into a secluded hollow on the back side of the hill behind rocks and tall wild grass, crouching and panting, still hugging watermelons, dust on their clothes, late afternoon light"),
        S("19", 3, "d", "二胖", "这瓜……甜不甜？", "二胖低头看看怀里的瓜，咽了口唾沫，压着嗓子小声问。", "中近景", "fix", ["二胖", "童年陈默", "小磊"], "dm", "期待", "medium close-up, chubby rural boy crouches behind rocks and wild grass hugging a watermelon, whispering with wide expectant eyes, friends crouched beside him, golden late afternoon light"),
    ],
})

# ───────────────────────── S09 山坳角落·吃瓜与牛粪烤红薯 ─────────────────────────
SCENES.append({
    "title": "山坳角落·吃瓜与牛粪烤红薯",
    "location": "上山找西瓜", "time_of_day": "傍晚前", "emotion": "满足、哄闹、好奇、期待",
    "ambient": "风吹草叶、一群人笑闹、捡柴脚步声、火苗噼啪、蝉鸣",
    "summary": "甩掉看瓜老汉，七八个孩子躲进山背面另一道山坳的乱石荒草角落，陈默一拳砸开西瓜分着啃；二胖出主意烤红薯，一伙人分头在山坡上捡干树枝、拾干牛粪，挖坑生火埋红薯，掰开焦黑外皮，里面金黄流糖，一群人抢着分吃。",
    "shots": [
        S("01", 4, "d", "童年陈默", "先啃一口，跑回去再说！", "陈默把瓜往石头上一磕，一拳砸开，红瓤裂开，汁水顺着指缝往下滴；七八个孩子呼啦围上来蹲成一圈，眼巴巴盯着瓜。", "中景", "push", ["童年陈默", "二胖", "小磊", "同学"], "dm", "痛快", "medium shot in a secluded mountain hollow behind rocks and tall wild grass, thin barefoot boy smashes a watermelon open with his fist, bright red flesh splits and juice drips over his fingers, a group of seven or eight rural children crowding around him with eager eyes, late afternoon light"),
        S("02", 4, "a", "", "", "七八个孩子蹲在山坳草丛里，捧着瓜块埋头啃，瓜汁糊得满脸都是，互相挤着抢着吃。", "中全景", "fix", ["童年陈默", "二胖", "小磊", "同学"], "a", "满足", "wide shot, a group of seven or eight rural children about ten years old squat close together in a secluded grassy hollow among rocks on a hillside, biting into watermelon slices, juice smeared on their cheeks and chins, jostling happily, warm light"),
        S("03", 4, "d", "小磊", "嗯——沙瓤！比供销社卖的还甜！", "小磊啃得满脸红瓤，含糊不清地竖起大拇指，腮帮子鼓得老高，旁边几个孩子跟着点头。", "中景", "fix", ["小磊", "童年陈默", "二胖", "同学"], "dm", "满足", "medium shot, thin rural boy with watermelon juice all over his face gives a thumbs up while chewing, cheeks stuffed, several friends around him nodding, grassy hollow and rocks behind"),
        S("04", 3, "v", "", "小时候的西瓜，真的甜。", "陈默咬着瓜，汁水流到下巴上，眯着眼睛一脸满足；周围一群孩子捧着瓜笑闹。", "中近景", "push", ["童年陈默", "二胖", "小磊", "同学"], "r", "怀念", "medium close-up, rural boy bites into a watermelon slice, juice running down his chin, eyes narrowed in pure contentment, a group of children eating watermelon and laughing around him, warm golden late afternoon bokeh"),
        S("05", 4, "d", "二胖", "我饿了，咱烤红薯吧！我带了俩！", "二胖从裤兜里摸出两个沾着泥的红薯，在大家面前晃了晃，七八个孩子呼啦一下围拢过来。", "中景", "fix", ["二胖", "童年陈默", "小磊", "同学"], "dm", "兴奋", "medium shot, chubby rural boy pulls two mud-covered sweet potatoes from his trouser pocket and holds them up eagerly, a group of seven or eight rural kids crowding around him with excited faces, grassy hollow and hillside behind"),
        S("06", 3, "d", "小磊", "用啥点火？这坡上可没柴火。", "小磊左右看了看，山坳里只有些荒草和乱石，摊了摊手，几个孩子也跟着东张西望。", "中景", "fix", ["小磊", "童年陈默", "二胖", "同学"], "dm", "疑惑", "medium shot, thin rural boy looks around a rocky grassy hollow and shrugs, only wild grass and rocks around, several kids beside him glancing about, late afternoon"),
        S("07", 4, "d", "二胖", "捡柴！捡干牛粪！干牛粪烤红薯最香！", "二胖伸手往山坡下一指，坡上牛粪饼晒得干硬，他一脸认真，大手一挥指挥大家分头去捡。", "中景", "fix", ["二胖", "童年陈默", "小磊", "同学"], "dm", "认真", "medium shot, chubby rural boy points down the slope at piles of dry cow dung cakes in the sun, utterly serious expression, waving a group of friends into action, hillside"),
        S("08", 4, "a", "", "", "七八个孩子撒腿散开：一拨低头在坡上捡干树枝、枯草秆，抱成一大捆往回跑；另一拨端着草帽、拎着旧竹筐，捏着鼻子捡干牛粪。", "全景", "track", ["童年陈默", "二胖", "小磊", "同学"], "a", "热闹", "wide shot on a rural hillside, a group of seven or eight rural children scatter and work together: some stoop to pick up dry twigs and dead grass stalks and carry big bundles back toward a grassy hollow, others hold straw hats and an old bamboo basket, pinching their noses while gathering dry cow dung cakes, warm late afternoon light", motion="0-1.5s the children scatter across the slope and bend down picking up dry twigs and grass stalks; 1.5-4s they carry bundles and straw hats full of dry cow dung cakes back toward the grassy hollow, hurrying and laughing", cam_en="handheld tracking shot panning across the hillside as the group of children gather dry firewood and cow dung, lively movement, warm dust in the air"),
        S("09", 4, "a", "", "", "山坳里，孩子们蹲着扒拉干柴、把干牛粪饼一块块码进草帽；二胖还凑近闻了闻，一脸认真，旁人都笑弯了腰。", "中景", "fix", ["童年陈默", "二胖", "小磊", "同学"], "a", "好笑", "medium shot in a grassy mountain hollow, several rural children squat sorting dry twigs and stacking dry cow dung cakes into straw hats, chubby boy sniffs one seriously, friends around him laughing, comic warm moment"),
        S("10", 4, "d", "小磊", "这味儿……你确定烤出来能吃？", "小磊皱着鼻子，把干牛粪饼放进挖好的土坑里，一脸怀疑，旁边几个孩子也捏着鼻子往后躲。", "中景", "fix", ["小磊", "二胖", "童年陈默", "同学"], "dm", "嫌弃", "medium shot, thin rural boy wrinkles his nose while dropping dry cow dung cakes into a small earthen pit in a grassy hollow, chubby boy kneeling beside him confidently, friends behind pinching their noses, hillside"),
        S("11", 4, "a", "", "", "土坑里干树枝和枯草垫底，干牛粪饼码在上面；陈默划着火柴点着干草，火苗窜起，冒出一缕青烟。", "中景", "fix", ["童年陈默", "二胖", "小磊", "同学"], "a", "专注", "medium shot in a grassy mountain hollow, barefoot boy strikes a match and lights dry twigs and grass in a small earth pit, orange flames catch on dry cow dung cakes, thin smoke rising, friends crouching around watching, late afternoon"),
        S("12", 4, "a", "", "", "七八个孩子轮流把红薯往火堆边凑，有人用树枝拨火，有人往坑里添牛粪饼，火越烧越旺，烤得通红。", "中全景", "fix", ["童年陈默", "二胖", "小磊", "同学"], "a", "热闹", "wide shot, a group of seven or eight rural children crouch around a small smoking earth fire pit in a secluded grassy hollow on a hillside, some poke the fire with twigs, others add dry cow dung cakes, sweet potatoes placed at the edge, flames growing brighter, warm glow on their faces"),
        S("13", 4, "v", "", "火候一到，香味就压过了牛粪味。", "一群孩子围着土坑蹲成一圈，眼巴巴盯着冒烟的炭火，数着数等红薯熟。", "中全景", "fix", ["童年陈默", "二胖", "小磊", "同学"], "r", "期待", "wide shot, a group of seven or eight rural children squat in a tight circle around a small smoking earth fire pit in a grassy hollow, staring at the embers, thin smoke rising, warm late afternoon"),
        S("14", 4, "a", "", "", "二胖用树枝扒出烤得黢黑的红薯，掰成两半，金黄的瓤冒着热气，糖汁滴下来，周围孩子“哇”地围上来。", "近景", "push", ["二胖", "童年陈默", "小磊", "同学"], "a", "惊喜", "close-up, chubby boy's hands use a twig to pull a charred black sweet potato from embers and break it open, steaming golden orange flesh glistening with sugar syrup, a group of friends leaning in in awe, warm light"),
        S("15", 5, "d", "童年陈默", "呼呼——烫烫烫！香！真香！", "陈默两只手倒腾着红薯，啃了一大口，嘴角黑乎乎的，笑得眼睛都没了；七八个孩子抢着分红薯，笑闹成一团。", "中近景", "fix", ["童年陈默", "二胖", "小磊", "同学"], "dm", "满足", "medium close-up, barefoot boy tosses a hot blackened sweet potato between his hands and takes a big bite, golden flesh at the corner of his black-smudged mouth, eyes crinkled in delight, a group of friends grabbing sweet potato pieces and laughing around him"),
    ],
})

# ───────────────────────── S10 傍晚·回家挨训 ─────────────────────────
SCENES.append({
    "title": "傍晚·回家挨训",
    "location": "回家", "time_of_day": "傍晚", "emotion": "心虚、嘴硬、温暖",
    "ambient": "蟋蟀、锅碗声、蒲扇声、收音机",
    "summary": "陈默一身黄泥回到家，奶奶在门口举着扫帚数落，爷爷抽查功课，他答“讲得挺快”；最后大青鱼端上桌，奶奶一边骂一边给他夹鱼肚肉。",
    "shots": [
        S("01", 4, "v", "", "太阳落山，我们才想起该回家。", "夕阳把黄泥路照成橘红色，三个孩子拎着湿衣服、光着脚往村里走，影子拉得老长。", "全景", "pull", ["童年陈默", "二胖", "小磊"], "w", "怀念", "wide shot at sunset, three barefoot rural boys walk home along a golden yellow mud road carrying wet clothes, long shadows stretching behind them, village houses ahead, warm orange sky", scene_need="walk_in"),
        S("02", 4, "a", "", "", "陈默摸到自家门口，裤子半截泥、头发乱成鸡窝，书包鼓鼓囊囊塞着半个瓜。", "中景", "fix", ["童年陈默"], "a", "心虚", "medium shot, barefoot boy with mud-caked shorts and messy hair tiptoes to a half-open wooden courtyard gate, bulging canvas schoolbag on his shoulder, dusk light"),
        S("03", 4, "d", "奶奶", "还知道回来？我以为你在田里过夜呢！", "奶奶叉着腰站在院门口，手里的扫帚把举得老高，嘴上凶得很。", "中景", "fix", ["奶奶", "童年陈默"], "dm", "严厉", "medium shot at a rural courtyard gate at dusk, elderly grandmother with a gray bun stands with hands on hips, raising a broom handle scoldingly, thin boy standing sheepishly in front of her"),
        S("04", 4, "d", "童年陈默", "奶奶，我去看庄稼了，不是故意晚。", "陈默缩着脖子往门里溜，眼睛滴溜溜乱转，脚趾头在泥地上蹭来蹭去。", "中景", "fix", ["童年陈默", "奶奶"], "dm", "心虚", "medium shot, barefoot boy ducks his head and tries to slip past his grandmother at the courtyard gate, eyes darting, muddy feet, dusk warm light"),
        S("05", 4, "d", "奶奶", "看庄稼？我看你是去喂蚊子！", "奶奶嘴上骂着，手里的扫帚却没落下来，先伸手拍掉他肩上的草屑。", "中景", "fix", ["奶奶", "童年陈默"], "dm", "嘴硬心软", "medium shot, elderly rural grandmother raises a broom but instead brushes grass clippings off the boy's shoulder with her other hand, stern face with soft eyes, dusk courtyard"),
        S("06", 4, "a", "", "", "爷爷坐在院里竹椅上摇蒲扇，伸手把桌上一盏煤油灯拨亮，抬眼看了陈默一下。", "中景", "fix", ["爷爷", "童年陈默"], "a", "平静", "medium shot, elderly rural grandfather sits in a bamboo chair under a dim kerosene lamp, gently fanning himself, looking up toward the boy at the courtyard gate, dusk"),
        S("07", 4, "d", "爷爷", "书包放下，今天老师教了啥？", "爷爷慢悠悠开口，手里的蒲扇没停，目光却落在陈默脸上。", "中景", "fix", ["爷爷", "童年陈默"], "dm", "沉稳", "medium shot, elderly rural grandfather in a bamboo chair speaks calmly, fan still waving, boy standing in front of him, warm lamp light, dusk courtyard"),
        S("08", 3, "d", "童年陈默", "讲……讲得挺快的。", "陈默抠着手指头，眼神飘向灶房，脚往后挪了半步。", "中近景", "fix", ["童年陈默", "爷爷"], "dm", "心虚", "medium close-up, barefoot boy scratches his fingers and glances sideways toward the kitchen, guilty expression, warm evening lamp light, courtyard"),
        S("09", 4, "d", "爷爷", "问你学的啥，不是问快慢。", "爷爷眼皮一抬，蒲扇停了半拍，语气不重，却让陈默站直了。", "中景", "fix", ["爷爷", "童年陈默"], "dm", "严肃", "medium shot, elderly grandfather stops fanning and lifts his eyes toward the boy, calm firm expression, kerosene lamp glow, rural courtyard at dusk"),
        S("10", 4, "d", "童年陈默", "哦……就那个，知了，还有……斗鸡！", "陈默一急，把课间斗鸡都喊了出来，说完自己先缩了缩脖子。", "中景", "fix", ["童年陈默", "爷爷", "奶奶"], "dm", "窘迫", "medium shot, barefoot boy blurts out nervously with an awkward shrug, elderly grandfather and grandmother in the courtyard reacting, warm lamp light"),
        S("11", 4, "a", "", "", "奶奶在灶台边“噗嗤”一声笑出来，又板起脸，把一碗白米饭和鱼汤端到小木桌上。", "中景", "fix", ["奶奶", "童年陈默", "爷爷"], "a", "好笑", "medium shot, elderly rural grandmother sets a bowl of white rice and a steaming fish soup on a small wooden table, suppressing a laugh, dusk courtyard, warm lamp"),
        S("12", 4, "d", "奶奶", "斗鸡能当饭吃？赶紧洗手吃饭！", "奶奶把鱼汤往桌上一端，热气腾腾，嘴里数落着，手上却把筷子摆好了。", "中景", "fix", ["奶奶", "童年陈默"], "dm", "数落", "medium shot, elderly grandmother places a steaming bowl of fish soup on the wooden table and nudges the boy toward the washbasin, warm lamp light, rural courtyard evening"),
        S("13", 4, "d", "童年陈默", "哎！这鱼是我抓的！", "陈默凑到桌前，盯着汤里那条大青鱼，眼睛一下子亮了。", "中近景", "fix", ["童年陈默", "奶奶", "爷爷"], "dm", "兴奋", "medium close-up, barefoot boy leans over a small wooden dinner table, eyes shining at a big fish in a steaming enamel bowl, evening lamp light, courtyard"),
        S("14", 4, "a", "", "", "陈默狼吞虎咽地扒饭，奶奶一边数落他裤腿上的泥，一边往他碗里夹鱼肚子的好肉。", "中景", "fix", ["童年陈默", "奶奶"], "a", "温暖", "medium shot, rural boy shovels rice into his mouth at a small wooden table, elderly grandmother picks tender fish belly meat and places it in his bowl, warm kerosene lamp, dusk courtyard"),
        S("15", 3, "d", "爷爷", "慢点吃，别噎着。", "爷爷端起搪瓷缸抿了口水，看着陈默，眼里含着笑。", "中景", "fix", ["爷爷", "童年陈默"], "dm", "慈爱", "medium shot, elderly rural grandfather drinks from an enamel mug and watches the boy with a gentle smile, warm lamp light, evening courtyard"),
        S("16", 4, "v", "", "那时候嫌日子慢，总盼着快点长大。", "昏黄的灯下，一家人围坐在小木桌边，院墙外蟋蟀叫成一片。", "全景", "pull", ["童年陈默", "奶奶", "爷爷"], "r", "温暖", "wide shot of a rural Chinese courtyard dinner at dusk, three family members around a small wooden table under a warm hanging lamp, steam rising from bowls, crickets call in the twilight"),
    ],
})

# ───────────────────────── S11 夜里·凉席与蝉鸣 ─────────────────────────
SCENES.append({
    "title": "夜里·凉席与蝉鸣",
    "location": "床头与父母电话", "time_of_day": "夜里", "emotion": "安静、怀念、温柔",
    "ambient": "蝉鸣、蛙叫、蒲扇轻摇、蛐蛐",
    "summary": "昏黄灯下，奶奶摇着蒲扇赶蚊子，陈默躺在竹凉席上回想这一天的拳皇、斗鸡、摸鱼和西瓜，慢慢睡去。",
    "shots": [
        S("01", 4, "a", "", "", "屋里亮着一只昏黄的白炽灯泡，窗外的月亮挂在树梢，蝉一声一声地叫着。", "中景", "fix", ["童年陈默"], "r", "安静", "medium shot in a dim rural bedroom at night, warm yellow bulb hanging from a cord, thin boy lying on a bamboo mat, window open with moonlight and tree branches outside, summer night"),
        S("02", 4, "a", "", "", "陈默光着膀子躺在竹凉席上，背上压出格子印，奶奶坐在床边一下一下摇着蒲扇。", "中景", "fix", ["童年陈默", "奶奶"], "a", "温柔", "medium shot, barefoot rural boy lies on a bamboo sleeping mat in a dim bedroom, elderly grandmother sits beside the bed gently fanning him, warm yellow bulb light, summer night"),
        S("03", 4, "d", "奶奶", "明儿还起那么早打街机去？", "奶奶摇着蒲扇替他赶蚊子，头也不抬，语气轻轻的。", "中景", "fix", ["奶奶", "童年陈默"], "dm", "温和", "medium shot, elderly rural grandmother sits by the bed waving a palm-leaf fan over the boy, speaking softly without looking up, warm dim bulb light, 1990s rural bedroom"),
        S("04", 3, "d", "童年陈默", "不去了……就随便玩玩。", "陈默翻了个身，把脸埋进枕头里，声音闷闷的，嘴角却翘着。", "中近景", "fix", ["童年陈默", "奶奶"], "dm", "心虚", "medium close-up, boy lies on a bamboo mat and turns his face into the pillow, hiding a small grin, grandmother's fan blur in foreground, warm lamp light"),
        S("05", 4, "d", "奶奶", "快睡吧，明天还得上学。", "奶奶替他把蚊帐边掖好，伸手拉了一下灯绳。", "中景", "fix", ["奶奶", "童年陈默"], "dm", "慈爱", "medium shot, elderly rural grandmother tucks the edge of a mosquito net around the bed and reaches for the light cord, boy lying on bamboo mat, dim bedroom"),
        S("06", 4, "a", "", "", "屋里暗下来，只有月光从窗户缝里漏进来，墙角的蛐蛐叫了两声。", "中景", "fix", ["童年陈默"], "r", "安静", "medium shot of a dim rural bedroom after the light goes out, pale moonlight streams through the window onto a boy lying on a bamboo mat under a mosquito net, summer night"),
        S("07", 4, "v", "", "那天打拳皇、斗鸡、摸鱼、啃西瓜，我一样没落。", "陈默睁着眼睛躺在凉席上，望着黑乎乎的房梁，嘴角慢慢翘起来。", "中近景", "push", ["童年陈默"], "r", "怀念", "medium close-up, rural boy lies awake on a bamboo mat in moonlit darkness, looking up at wooden roof beams with a small content smile, mosquito net edges, summer night"),
        S("08", 4, "v", "", "夜里躺在凉席上，连蝉叫都觉得好听。", "院里的老槐树被风吹得沙沙响，远处传来两声狗叫，蝉鸣一阵接一阵。", "全景", "pull", ["童年陈默"], "r", "宁静", "wide shot of an old rural courtyard at night, moonlight on the mud-brick house, an open window glowing faintly, old locust tree swaying, stars in the deep blue sky"),
        S("09", 3, "a", "", "", "陈默翻了个身，手心还攥着白天赢来的两张画片，呼吸慢慢匀了。", "近景", "fix", ["童年陈默"], "a", "满足", "close-up of a sleeping rural boy on a bamboo mat, one small hand loosely holding two worn illustrated cards, moonlight on his face, summer night, peaceful"),
        S("10", 5, "v", "", "那时候我还不知道，离村子的路，比田埂远多了。", "夜色里的村庄安安静静，一盏昏黄的灯灭了，只剩满天的星和远处的蛙鸣。", "远景", "pull", ["童年陈默"], "r", "怀念", "wide establishing shot of a sleeping rural village at night under a starry sky, dark roofs and trees, a single window light going out, moonlight, cicadas and frogs, nostalgic 1990s"),
        S("11", 4, "a", "", "", "黑屏淡出前，镜头定格在窗外的月亮和树梢上，蝉鸣声渐渐轻了。", "全景", "pull", ["童年陈默"], "r", "余韵", "wide shot through an open wooden window of a rural bedroom, bright full moon above the tree line, mosquito net fluttering slightly, quiet summer night, cinematic closing frame"),
    ],
})

SCENE_CAST = {
    "清晨·偷溜出门": ["童年陈默", "奶奶"],
    "村口·早起拳皇": ["童年陈默", "二胖", "小磊", "老板"],
    "黄泥路·上学路上": ["童年陈默", "二胖", "小磊"],
    "土坯教室·上课": ["童年陈默", "二胖", "小磊", "老师"],
    "黄泥操场·组团斗鸡": ["童年陈默", "二胖", "小磊", "同学"],
    "放学晒场·打麻将、打包、打硬币": ["童年陈默", "二胖", "小磊", "同学"],
    "河沟·抓鱼和游泳": ["童年陈默", "二胖", "小磊", "同学", "村里大叔"],
    "山坡瓜田·偷西瓜": ["童年陈默", "二胖", "小磊", "同学", "看地人"],
    "山坳角落·吃瓜与牛粪烤红薯": ["童年陈默", "二胖", "小磊", "同学"],
    "傍晚·回家挨训": ["童年陈默", "奶奶", "爷爷"],
    "夜里·凉席与蝉鸣": ["童年陈默", "奶奶"],
}


def layout_for(ppl: list[str]) -> str:
    if not ppl:
        return "center:童年陈默"
    n = len(ppl)
    if n == 1:
        return f"center:{ppl[0]}"
    if n == 2:
        return f"left:{ppl[0]} | right:{ppl[1]}"
    if n == 3:
        return f"left:{ppl[0]} | center:{ppl[1]} | right:{ppl[2]}"
    if n == 4:
        return f"left:{ppl[0]} | center-left:{ppl[1]} | center-right:{ppl[2]} | right:{ppl[3]}"
    return "left:" + " | center:".join(ppl[:-1]) + f" | right:{ppl[-1]}"


DEFAULT_MOTION = {
    "dialogue_small_action": "0-1.5s looks at the other person and speaks with small natural hand gestures, 1.5-4s settles with a slight nod and relaxed shoulders",
    "dialogue_closeup": "micro expressions while speaking, natural blinking, slight head nod, shoulders steady",
    "multi_dialogue_small_action": "the speaker makes small upper-body gestures and speaks clearly, the listeners hold still with closed mouths and watch the speaker",
    "reaction_silent": "still reaction with natural blink and a subtle change of brows or smile, no lip movement",
    "action_no_dialogue": "one clear continuous physical action from start to finish, natural full-body movement, stable identity",
    "action_walk_no_dialogue": "natural walking motion across the frame, arms swinging, steady pace, clear full-body motion",
    "action_stand_sit_no_dialogue": "natural standing or sitting motion with smooth weight shift, clear gesture",
}


def default_cam_en(mv: str) -> str:
    return {
        "fix": "static locked-off camera, fixed shot, no camera movement",
        "push": "slow subtle push-in toward the subject, steady camera, no shake",
        "pull": "slow subtle pull-out revealing the surroundings, steady camera",
        "pl": "gentle slow pan left across the scene, steady camera",
        "pr": "gentle slow pan right across the scene, steady camera",
        "tu": "gentle slow tilt up, steady camera",
        "td": "gentle slow tilt down, steady camera",
        "orbit": "slow subtle orbit around the subject, steady camera",
    }.get(mv, "static locked-off camera, fixed shot, no camera movement")


def build_shot(sc_no: int, sc_idx: int, shot_no: int, spec: dict) -> dict:
    sid = f"E01_S{sc_no:02d}_{shot_no:02d}"
    mode = spec["mode"]
    pcode = spec["p"]
    perf = PERF[pcode]
    who = spec["who"] or ""
    say = spec["say"] or ""
    ppl = list(dict.fromkeys(spec["ppl"]))
    is_dialogue = mode == "d"
    is_vo = mode == "v"
    mv = spec["mv"]
    if mv == "track":
        move_key = "static"
    else:
        move_key = MOVE_KEY[mv]
    cam_en = spec.get("cam_en") or (default_cam_en(mv) if mv != "track" else "handheld follow shot, dynamic tracking camera")
    listeners = [p for p in ppl if p != who] if is_dialogue else []
    voice = VOICE.get(who, NARRATOR_VID) if is_dialogue else NARRATOR_VID
    scene_need = spec.get("scene_need") or (
        "cross_screen" if pcode == "w" else ("stand_up_sit_down" if pcode == "s" else "")
    )
    screen_dir = {
        "walk_in": "toward_center", "walk_out": "away_from_center", "cross_screen": "left_to_right",
        "turn_around": "in_place", "stand_up_sit_down": "in_place", "multi_blocking": "left_to_right",
    }.get(scene_need, "in_place")
    shot = {
        "shot_id": sid,
        "dialogue": say if is_dialogue else "",
        "visual": spec["vis"],
        "target_sec": float(spec["sec"]),
        "performance_type": perf,
        "needs_lipsync": bool(is_dialogue),
        "lipsync_target": who if is_dialogue else None,
        "speakers": [who] if is_dialogue else [],
        "listeners": listeners,
        "cast": ppl,
        "emotion": spec["emo"],
        "ambient_sfx": SCENE_AMBIENT[sc_idx],
        "composition_layout": layout_for(ppl),
        "start_pose_en": spec["aen"],
        "end_pose_en": "natural ending pose matching the shot action, same framing and character identity",
        "body_motion_en": spec.get("motion") or DEFAULT_MOTION[perf],
        "camera_motion_en": cam_en,
        "scene_need": scene_need,
        "shot_size": "medium_full" if pcode == "w" else "",
        "dialogue_mode": "onscreen_dialogue" if is_dialogue else ("offscreen_voiceover" if is_vo else "none"),
        "audio_policy": "pinned_fitted" if is_dialogue else ("discard_h3_mux_fitted_voiceover" if is_vo else "discard_h3_mux_ambient_bgm"),
        "voiceover_text": say if is_vo else "",
        "walk_stage": "",
        "walk_progression_split": False,
        "continuity": {"screen_direction": screen_dir, "from_shot": "", "to_shot": "", "position_match": ""},
        "framing": spec["fr"],
        "composition": "single" if len(ppl) == 1 else "multi",
        "ambient_sound": SCENE_AMBIENT[sc_idx],
        "action_desc_en": spec["aen"],
        "performance_type_explicit": True,
        "lipsync_target_face_id": None,
        "gesture_level": "full_body" if pcode in ("a", "w", "s") else ("micro" if pcode in ("r", "dc") else "medium"),
        "shot_no": shot_no,
        "pin": True,
        "is_narration": bool(is_vo),
        "speaker": who if is_dialogue else None,
        "emotion_key": "",
        "intensity": 0.5,
        "rate": 1.0,
        "pause_ms": 240,
        "dialogue_beats": [say] if is_dialogue else [],
        "narration_beats": [say] if is_vo else [],
        "voice_id": voice,
        "tts_voice": voice,
        "narrator_era": "adult" if is_vo else None,
        "suggested_move": mv if mv == "track" else move_key,
        "movement": mv if mv == "track" else move_key,
        "camera_plan": mv,
        "is_api_candidate": bool(spec.get("api")),
    }
    return shot


# ambient line per scene index (must align with SCENES order)
SCENE_AMBIENT = [sc["ambient"] for sc in SCENES]


def main() -> None:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    raw = json.loads(PROJECT.read_text(encoding="utf-8"))
    bak = PROJECT.with_name("project.json.bak-before-ep1-v2-script")
    if not bak.exists():
        shutil.copy2(PROJECT, bak)

    scripts = list(raw.get("episode_scripts") or [])
    old_ep1_idx = next((i for i, x in enumerate(scripts) if isinstance(x, dict) and int(x.get("episode") or 0) == 1), None)
    old_ep1 = scripts[old_ep1_idx] if old_ep1_idx is not None else {}

    scenes_out = []
    all_shots = []
    api_ids = []
    for sc_idx, sc in enumerate(SCENES):
        sc_no = sc_idx + 1
        shots_out = []
        for i, spec in enumerate(sc["shots"], start=1):
            sh = build_shot(sc_no, sc_idx, i, spec)
            shots_out.append(sh)
            all_shots.append(sh)
            if spec.get("api"):
                api_ids.append(sh["shot_id"])
        ppl_all = list(dict.fromkeys([p for s in shots_out for p in s["cast"]]))
        scenes_out.append({
            "scene_no": sc_no,
            "title": sc["title"],
            "location": sc["location"],
            "time_of_day": sc["time_of_day"],
            "emotion": sc["emotion"],
            "ambient_sfx": sc["ambient"],
            "composition_layout": layout_for(ppl_all[:3] if len(ppl_all) > 3 else ppl_all),
            "cast": SCENE_CAST.get(sc["title"]) or ppl_all,
            "summary": sc["summary"],
            "shots": shots_out,
        })

    total_sec = round(sum(float(s["target_sec"]) for s in all_shots), 1)
    title = "黄泥路上的夏天"
    summary = (
        "1999年夏天，十岁的陈默和伙伴二胖、小磊在黄泥路上疯跑了一整天：清早偷跑去村口打拳皇，"
        "捏着铃声冲进土坯教室；课间冲上黄泥操场两边对两边组团斗鸡，抱腿单腿独立、顶肩对撞；"
        "放学后在晒场手搓麻将、二胖诈胡被抓、拍纸包、砖头砸硬币；午后光脚抄网摸鱼、河里游泳跳水，"
        "陈默一个猛子抱出四五斤的大青鱼，七八个孩子从老石桥上一个接一个跳进河里嘻嘻哈哈打水仗；傍晚摸上坡先张望瓜田没人、悄悄摘瓜被看瓜老汉撵得跑丢鞋，"
        "躲进山背面山坳角落跟七八个伙伴分瓜吃、一起捡干柴拾干牛粪烤红薯；太阳落山一身黄泥回家挨奶奶数落，"
        "饭桌上一碗鱼汤热腾腾，夜里躺在凉席上听蝉鸣，慢慢睡着。"
    )
    logline = "90后农村孩子的一整天：拳皇、斗鸡、打包、打硬币、摸鱼、偷瓜、牛粪烤红薯，还有一条黄泥路。"
    new_ep1 = {
        "episode": 1,
        "title": title,
        "target_sec": 600,
        "duration_sec": total_sec,
        "aspect": "16:9",
        "style_label": "真人",
        "logline": logline,
        "summary": summary,
        "note": "v2 修订：90后农村童年真实一日；全篇为黄泥路、拳皇、斗鸡、跳绳、打麻将、打包、打硬币、抓鱼游泳、抓西瓜、牛粪烤红薯等真实童年桥段；去重并补足10分钟新内容。",
        "source": old_ep1.get("source") or "episode_draft+source_text+locks+render",
        "segmented": {"chunks": len(scenes_out), "requested_shots": len(all_shots)},
        "confirmed": False,
        "confirmed_at": "",
        "generated_at": now,
        "stale": False,
        "revision": "ep1_v2_summer_day_20261226",
        "scenes": scenes_out,
    }
    if old_ep1_idx is None:
        scripts.append(new_ep1)
    else:
        scripts[old_ep1_idx] = new_ep1
    raw["episode_scripts"] = scripts

    # Update episode card (clips remain old until user confirms & we materialize)
    eps = list(raw.get("episodes") or [])
    ep1 = next((e for e in eps if int(e.get("index") or 0) == 1), None)
    if ep1 is not None:
        ep1["title"] = title
        ep1["summary"] = summary
        ep1["target_sec"] = 600
        ep1["stale"] = True
        ep1["stale_reason"] = "第1集文案 v2（黄泥路上的夏天）已重写，待确认后重新切片/首帧/配音/视频"
        ep1["stale_at"] = now
    # Sync screenplay summary (clip list stays until materialize)
    sp = raw.get("screenplay") or {}
    for se in sp.get("episodes") or []:
        if int(se.get("index") or 0) == 1:
            se["title"] = title
            se["summary"] = summary
    raw["screenplay"] = sp

    # API whitelist: only the 8 silent action shots (no lipsync) are API candidates
    vr = raw.setdefault("video_routing", {})
    vr["complex_api_whitelist"] = api_ids

    PROJECT.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # ── markdown table for review ──
    lines = []
    lines.append(f"# 第一集 10 分钟文案与逐镜运镜总表（v2）\n")
    lines.append(f"- 集名：**《{title}》**")
    lines.append(f"- 时长：**{total_sec:.0f} 秒（{int(total_sec // 60)} 分 {total_sec % 60:.0f} 秒）**")
    lines.append(f"- 镜头数：**{len(all_shots)}**（3–5 秒/镜）")
    lines.append(f"- 场次数：**{len(scenes_out)}**")
    lines.append(f"- 线上 API 候选（仅这 {len(api_ids)} 个无声大动作镜头，其余全走本地 H3）：{', '.join(api_ids)}\n")
    lines.append("## 一句话故事\n")
    lines.append(logline + "\n")
    lines.append("## 10 分钟故事总览\n")
    lines.append(summary + "\n")
    for sc in scenes_out:
        sc_secs = sum(float(x["target_sec"]) for x in sc["shots"])
        lines.append(f"### 第 {sc['scene_no']} 场 · {sc['title']}（{sc['location']} · {sc['time_of_day']} · {sc_secs:.0f}s · {len(sc['shots'])} 镜）\n")
        lines.append(f"> {sc['summary']}\n")
        lines.append("| 镜号 | 时长 | 角色 · 台词/旁白 | 画面（视觉描述） | 景别 · 运镜 | 表演类型 |")
        lines.append("|---|---|---|---|---|---|")
        for sh in sc["shots"]:
            if sh["dialogue_mode"] == "onscreen_dialogue":
                say = f"**{sh['speaker']}**：{sh['dialogue']}"
            elif sh["dialogue_mode"] == "offscreen_voiceover":
                say = f"旁白：{sh['voiceover_text']}"
            else:
                say = "（无台词·动作/反应）"
            mv_label = "跟拍（API候选）" if sh["is_api_candidate"] else MOVE_ZH.get(str(sh.get("camera_plan") or ""), sh["suggested_move"])
            lines.append(
                f"| {sh['shot_id']} | {sh['target_sec']:.0f}s | {say} | {sh['visual']} | {sh['framing']} · {mv_label} | {sh['performance_type']} |"
            )
        lines.append("")
    OUT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(f"OK clips={len(all_shots)} scenes={len(scenes_out)} total_sec={total_sec}")
    print("API whitelist:", api_ids)
    print("backup:", bak)
    print("md:", OUT_MD)


if __name__ == "__main__":
    main()

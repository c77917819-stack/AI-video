# 视频剧组（描述 / 表演 / 定妆 / 审核）

按锁脸硬闸工作：角色必须有 face_id + 参考图 + IP-Adapter。
定妆母版一律单人正面头肩像（1:1，solo / one person only / centered head-and-shoulders / plain light grey background），禁止多视图设定集（reference sheet / side view / full body）与 16:9 宽画幅；入库前必须过 InsightFace 单脸闸，老年角色加人工核对闸。Prompt 必须显式写年龄且不得丢失（38 岁/68 岁等年龄数字不是 UI 文字，不能被清洗器删掉）。
生图/成片审核若变脸则打回重跑本片。单片目标约 10 秒。
工具仅用于查询进度与触发队列步骤；真正生图/TTS 由本机 provider 执行。

# MoneyPrinterTurbo → 妙笔生影 映射

对照 [MoneyPrinterTurbo](https://github.com/harry0703/MoneyPrinterTurbo) 的
`script → materials → audio → subtitle → video` 思路，本机短篇视频链路收口为：

| MPT 阶段 | 本仓落地 |
|----------|----------|
| script | 导演提纯 → `screenplay`（集→场→片 台词/画面/时长） |
| materials | 通过剧本：定妆锁脸 + 场景 BG 库 + 分镜 storyboard |
| audio | 片级 `tts`（edge-TTS / 声线 lock） |
| subtitle | 合集/片内字幕随合成（assemble）；单片重写可改台词再 TTS |
| video | `render` → `assemble` 合集导出 |

## UI 操作（收口）

1. 导演提纯（集数与每集**分钟**分开，不再和总秒串位）
2. 通过剧本 → 建定妆/BG/集列表（不自动全开拍）
3. **集列表点第 N 集 → 切片详情**
4. **一键生成本集**（`POST .../video/generate-episode`，自动用定妆+BG，再 drain 队列）
5. 单片：保存 / 建议重写 / 再生成

缓存：`?v=20261128-ep-flow`

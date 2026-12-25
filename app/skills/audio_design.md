# 声音设计（分镜导演）

- **TTS 引擎**：统一使用 IndexTTS2（主）/ CosyVoice2（备），已弃用 edge-tts；不生成音频文件，由执行剧组按 Voice Bible 调用。
- **一人一声**：按角色清单分配 `voice_id`（来自素材库 / Voice Bible）；同一角色跨场景保持同一 `voice_id`，情绪只改韵律与起伏、不换音色。
- **每镜必填**：`emotion`（具体情绪词，禁止留空）、`ambient_sound` / `ambient_sfx`（环境音效提示词，如 `水声、欢笑声`、`雨声`、`键盘敲击声`）。
- **情绪参考映射（IndexTTS2 `emo_audio_prompt`，必填对应项）**：
  - 兴奋 / 大笑 / 激动 → `assets/emotion_refs/happy_high.wav`
  - 愉快 / 开心 / 轻松 → `assets/emotion_refs/happy_low.wav`
  - 调皮 / 机灵 / 调侃 → `assets/emotion_refs/comic_lively.wav`
  - 惊讶 → `assets/emotion_refs/surprise.wav`
  - 愤怒 → `assets/emotion_refs/angry.wav`；悲伤 / 无奈 → `assets/emotion_refs/sad.wav`
  同一场里「兴奋」与「愉快」不得共用同一个情绪参考，否则情绪层次拉不开。
- **环境音与 BGM 映射（合片层必填铺底）**：
  - 环境床按场景取 `assets/ambient/<kind>.wav`：河边/溪水/桥/滩=`riverside`，院落=`rural_courtyard`，村巷/集市=`village_day`，教室=`classroom`，工厂/车间=`factory`，办公室=`office`，出租屋/卧室=`rented_room`，饭馆/街道=`restaurant`。
  - BGM 默认 `assets/bgm/nostalgic_rural.wav`（低音量铺底）。
  - 环境声/BGM 不能缺失成「纯数字静音」；合片层整段连续铺底，人声 ducking，首尾淡入淡出。
- **混音规格**：统一导出 48 kHz、`-16 LUFS`、真峰值 `-1.5 dBTP`，保留环境声真立体声（左右声道不得完全一致）。
- **段落响度平衡**：同一集内对白段与动作段响度要接近，避免某一段比另一段轻 10–15 LU；真峰值不超过 `-1.5 dBTP`。
- **变调克制**：童声等角色预设的 `pitch`/`formant` 接近 0；避免在已变调 TTS 上再叠 `asetrate/atempo` 大幅变调；高频 EQ ≤ +1.5 dB（3.5 kHz +4 dB 会让辅音发尖发糊，ASR 会把「抄网」听成「钞网」、「砸起」听成「假起」）。

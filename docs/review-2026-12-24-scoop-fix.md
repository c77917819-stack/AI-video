# 审片与改进日志（2026-12-24 · 第一集河边抓鱼修正版）

- **审查对象**：`artifacts/demo_scoop_fix_2026-12-24/combined_latest.mp4`（4 镜头合并，共 16.0s，1344×768，24 fps，H.264 / AAC 32 kHz）
- **对应镜头**：`E01_S06_05`、`E01_S06_08`、`E01_S06_11`、`E01_S06_12`（`artifacts/h3-scoop-fix-2026-12-24/runs_v3`，8 步去噪）
- **状态**：问题已定位，待后续按清单修改并重跑验证。

---

## 一、现状问题汇总

### 1. 声音问题
- **尾音被硬裁截断**：`E01_S06_12` 旁白到 `4.14s` 才结束，但 `scripts/h3_resident_batch.py` 按固定 `target_sec = 4.0` 裁剪，导致最后一句「上手就能抓起来」末尾 `0.14s` 被直接切掉（结尾电平仍在约 `-19 dB`）。
- **中间存在接近 2 秒的纯数字静音**：`E01_S06_08`（`speech_end = 2.26s`）和 `E01_S06_11`（`speech_end = 2.34s`）塞进固定 4 秒镜头，后半段全部补成 `-inf dB` 静音（成片静音段：`3.54–4.27s`、`6.30–8.29s`、`10.36–12.28s`）。
- **缺少环境声、BGM 与音效**：`clip_job.json` 中 `ambient_audio` / `bgm_audio` / `sfx_audio` 均为空，且 H3 自带音频被丢弃，静音段完全死寂（仓库内已有 `assets/ambient/riverside.wav` 和 `assets/bgm/nostalgic_rural.wav` 未接入）。
- **童声变调偏重、情绪参考未拉开**：
  - 4 个镜头使用 `vl_child_boy_8_10_naughty`（IndexTTS2），但在 `app/video/voice_post.py` 里又叠加了 `asetrate=36000,atempo=0.88889`（+12.5% 变调）和 `3500 Hz +4 dB` EQ，导致部分字词辅音发尖发糊（ASR 把「大人…抄网…捞」听成「但人…钞网…漏」，「砸起」听成「假起」，「上手」听成「双手」）。
  - 第 1、4 镜标为「兴奋」，第 2、3 镜标为「愉快」，但 4 镜实际 `emo_audio_prompt` 全部用了同一个 `assets/emotion_refs/happy_low.wav`（`emo_alpha = 0.55`），情绪层次没有拉开。
- **响度与声道规格**：当前整体响度 `-17.9 LUFS`、真峰值 `-7.3 dBFS`、32 kHz 伪立体声（左右声道完全一致），略显单薄。

### 2. 文字与文画一致性问题
四句旁白依次为：
1. `E01_S06_05`：「大人小孩都在河里抓鱼，用抄网在水里捞，」
2. `E01_S06_08`：「我们光着脚在岸边摸鱼，」
3. `E01_S06_11`：「砸起的水花比人还高；」
4. `E01_S06_12`：「还有人一个猛子扎进水里追鱼，上手就能抓起来；」

- `E01_S06_08` 文案写「光着脚在岸边摸鱼」，画面却是大人和孩子站在河里用抄网捞鱼。
- `E01_S06_11` 文案写「砸起的水花比人还高」，画面水面平静，仅有抄网带起的轻微水波。
- `E01_S06_05` 在 `project.json` 中的旧 `visual` 仍写着「陈默从桥上跳进河里」，与修正后的抄网捞鱼画面未同步。
- 成片未烧录字幕，旁白文字仅显示在 `player.html`。

### 3. 画面与表演问题
- **道具消失（`E01_S06_05`）**：约 `2.0s` 处男孩手中的长柄抄网完全消失，结尾又重新出现。
- **水下抓鱼动作与情绪缺失（`E01_S06_12`）**：
  - 鱼偏小且几乎悬停，最后仅右手松松搭在鱼身上、左手垂在下方，缺少**双手从两侧合拢抓牢挣扎河鱼**的真实感。
  - 全程面无表情，缺少「**屏息靠近的紧张专注 → 双手抓住鱼瞬间惊喜大笑**」的情绪转折（受限于单一情绪标签以及画外音模板里的 `只做自然微表情 / natural micro-expression`）。
  - 开头约 `12.1s` 头发处有鱼形伪影，约 `13.0s` 耳朵两侧出现不自然的发亮球形气泡。
- **剪辑节奏与分辨率**：固定每 4 秒硬切，配合短旁白后的静止空白显得拖沓；首帧为 `1024×576`，成片为 `1344×768`，存在一次放大。

---

## 二、待办修改清单

### A. 声音管线（最高优先）
1. **`scripts/h3_resident_batch.py`**：裁剪时长改为 `max(target_sec, speech_end + 0.25)`（不超过生成总长），并加 20–30 ms 尾淡出，彻底避免切尾。
2. **短句镜头时长与静音处理**：短旁白镜头按 `speech_end + 0.4s` 动态收短（约 3.0–3.2s），或允许合片阶段跨镜头连续衔接。
3. **环境音与 BGM 铺底（`scripts/publish_player.py` / `app/video/audio_mix.py`）**：在合片层整段铺底 `assets/ambient/riverside.wav` 和低音量 `assets/bgm/nostalgic_rural.wav`，加人声闪避（ducking）与首尾淡入淡出，导出统一 `48 kHz`、`-16 LUFS`（真峰值 `-1.5 dBFS`）、保留环境声真立体声。
4. **童声后处理与情绪参考（`app/video/voice_post.py` / `app/video/tts_emotion.py`）**：降低童声预设 `vl_child_boy_8_10_naughty` 的 `pitch`/`formant` 变调系数至接近 `0`；「兴奋」情绪改用 `assets/emotion_refs/happy_high.wav` 或 `comic_lively.wav`，与「愉快」区分开。

### B. 画面提示词与水下镜表演
5. **`app/video/h3_prompt.py` / `app/video/performance.py`**：
   - 支持两段式情绪与动作转折（如 `E01_S06_12`：`0–1.8s` 屏息紧盯、身体前倾逼近一条巴掌以上的活鱼 → `1.8–4.2s` 双手从两侧迅速合拢捧住挣扎的鱼，眉眼弯起露出惊喜大笑，气泡涌起）。
   - 画外音防对口型约束改为仅禁止「张口说话」，去掉压平表情的 `只做自然微表情 / natural micro-expression`。
   - 清理水下镜头中冲突的通用后缀（如 `sharp natural brick and fabric textures`、`浅滩不深水`）。

### C. 项目 Skill 与审片 Agent 规则
6. **`app/skills/shot_splitting.md`**：增加「旁白字数与时长联动」（4 秒镜 ≤ 14–16 字，超 18 字拆镜或加长 `target_sec`）及「文画逐句核对」规则。
7. **`app/skills/audio_design.md`**：从旧的 `edge-tts` 更新为 IndexTTS2 / CosyVoice2，规定环境音、BGM 与情绪参考的必填映射。
8. **`app/skills/quality_control.md` & `app/skills/video_review.md`**：将旧规则（4–8 秒、edge-tts 嘴型）更新为当前规范（3–5 秒、画外音闭口），新增三道硬闸门：防尾音截断（`duration >= speech_end + 0.25s`）、长静音报警（>1.2s 无底噪）、道具连续性与文画一致检查。
9. **`app/skills/timeline_merge.md`**：补充合片层环境声/BGM 连续铺底、ducking 与字幕烧录规范。

### D. 文案与镜头重跑
10. 对齐 `E01_S06_05/08/11/12` 的旁白、`visual` 与画面（修正第 2、3 镜文画不一致，更新第 4 镜双手抓鱼与情绪转折），按需重跑水下镜或全部 4 镜并发布新预览。

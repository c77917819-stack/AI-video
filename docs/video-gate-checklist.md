# 视频闸门清单（一集一镜冒烟）

链路：**定妆锁 → 分镜 Flux 对镜 → LTX 成片 → TTS/唇形/合集**。

## 0. 定妆锁（前置）

- [x] `style_locked` 已钉（dc33=`3d`）
- [x] 角色 `master_locked=true` + `master_ref` 存在磁盘（李明 face）
- [x] 相册序：**正面 → 全身 → 侧面**（`ASSET_SLOTS`）；全身/侧面单人成图，禁多图拼板
- [x] 全身 IP ← 正面；侧面 IP ← 正面+全身（SDXL 拼板拒收后 Flux 单人回落）；服装槽独立
- [x] 场景 BG 在 `locks/bgs/` / `bg_library`（办公室主场景）

## 1. 选材对镜

- [x] `POST .../clip/bind-assets` 得 `face_ids=["face_李明"]`，无 `missing_cast` / `missing_bg`
- [x] shot 写入 `bg_image`、`face_id`、可选 `wardrobe_ref`；`ltx_input=768x512`
- [x] 未锁定母版 → 硬失败（「定妆母版未锁定，无法对镜」）

## 2. 分镜 Flux

- [x] `retry`/`queue` 从 `storyboard` 起跑
- [x] 英文 Flux / SDXL FaceID 对镜；挂锁定母版
- [x] 出 `episodes/E01/clips/SC01_01/storyboard.png` + meta（**768×512**，对齐 LTX）
- [x] 首帧失败 ≤2 轮简化重试

**已修断点**：Storyboard SDXL 默认 1280×720 ≠ LTX 768×512 → `local_image` 改用 `ltx_input_size()`（commit `3d557ce`）。

## 3. LTX 成片

- [x] 再绑对镜；首帧=分镜图；分辨率=LTX 输入
- [x] 串行卸模后 LTX；无 Wan → `clip.ltx_raw.mp4`
- [x] 出 `clip.mp4`（SOFT mux；见口型断点）

## 4. TTS / 唇形 / 合集

- [x] EdgeTTS 出 `voice.wav` / `voice.mp3`
- [ ] 质检：`quality≈100*face_match`，&lt;70 重生（本轮未单测）
- [x] LatentSync：**deps OK**（torchao==0.15.0 + insightface/onnxruntime 等）；SC01_01 真唇完成：空会议室分镜→人脸近景 framing；`clip.latentsync.mp4` → mux `clip.mp4`；panel `AI_VIDEO_LATENTSYNC_SOFT=0`
- [ ] assemble / episode_review（一镜冒烟未跑合集）

## 冒烟命令

```bash
# 定妆锁确认后：
curl -X POST .../video/clip/bind-assets -d '{"ep":1,"clip_id":"SC01_01"}'
curl -X POST .../video/retry -d '{"ep":1,"clip_id":"SC01_01","from_step":"storyboard"}'
# 或: python artifacts/_smoke_one_clip.py
```

断点记入 `artifacts/smoke-one-clip-dc33.json` 与 coordinator internal 报告。

## dc33 / SC01_01 冒烟结果（Asia/Shanghai 2026-12-02）

| 闸 | 结果 |
|---|---|
| 定妆锁 | pass |
| bind-assets | pass |
| 分镜对镜 | pass（768×512） |
| TTS | pass |
| LTX | pass（raw → mux `clip.mp4` ≈3MB） |
| LatentSync | **断点·环境** |
| 深色 SPA | 已合入（`#121212` / `#1e1e1e` / `#2d2d2d` + cyan/purple） |
| 相册链 | 李明 face/full/side/ward0 齐；侧面单人 |

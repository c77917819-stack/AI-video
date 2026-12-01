# 视频闸门清单（一集一镜冒烟）

链路：**定妆锁 → 分镜 Flux 对镜 → LTX 成片 → TTS/唇形/合集**。

## 0. 定妆锁（前置）

- [ ] `style_locked` 已钉（提纯确认风格，全链路一致）
- [ ] 角色 `master_locked=true` + `master_ref` 存在磁盘
- [ ] 相册序：**正面 → 全身 → 侧面**（`ASSET_SLOTS`）；全身/侧面单人成图，禁多图拼板
- [ ] 全身 IP ← 正面；侧面 IP ← 正面+全身；服装槽独立
- [ ] 场景 BG 在 `locks/bgs/` / `bg_library`

## 1. 选材对镜

- [ ] `POST .../clip/bind-assets` 得 `face_ids`，无 `missing_cast` / `missing_bg`
- [ ] shot 写入 `bg_image`、`face_id`、可选 `wardrobe_ref`
- [ ] 未锁定母版 → 硬失败（「定妆母版未锁定，无法对镜」）

## 2. 分镜 Flux

- [ ] `retry`/`queue` 从 `storyboard` 起跑
- [ ] 英文 Flux prompt；挂锁定母版（写实/3D 可走 SDXL FaceID 例外；二次元 Flux prompt-lock）
- [ ] 出 `episodes/epXX/<clip>/storyboard.png` + meta
- [ ] 首帧失败 ≤2 轮简化重试

## 3. LTX 成片

- [ ] 再绑对镜；首帧=分镜图；分辨率=LTX 输入
- [ ] 串行卸模后 LTX；无 Wan
- [ ] 出 `clip.mp4`（或等价成片资产）

## 4. TTS / 唇形 / 合集

- [ ] EdgeTTS（或配置引擎）出 wav
- [ ] 质检：`quality≈100*face_match`，&lt;70 重生（见 face_weights）
- [ ] LatentSync 可选；`AI_VIDEO_LATENTSYNC_SOFT` 二次元可软过
- [ ] assemble / episode_review

## 冒烟命令

```bash
# 定妆锁确认后：
curl -X POST .../video/clip/bind-assets -d '{"ep":1,"clip_id":"SC01_01"}'
curl -X POST .../video/retry -d '{"ep":1,"clip_id":"SC01_01","from_step":"storyboard"}'
# 或: python artifacts/_smoke_one_clip.py
```

断点记入 `artifacts/smoke-one-clip-*.json` 与 coordinator internal 报告。

# 选材对镜（素材库 → 分镜/成片）

小云雀式强制引用：出图前必须绑好**定妆 face_id（含资产版本）**与**场景 BG 版本**。素材库贯穿定妆入库→对镜→分镜入库。

## 规则

1. 画面可写 `@角色名`、`@场景:地点` / `@BG:地点`；无 @ 则按 `shot.cast` + `location` 自动 resolve。
2. 定妆：`face_id` + `master_ref` + `face_id_version`；机制默认母版+IP-Adapter（`AI_VIDEO_FACE_ID_MECHANISM=lora` 可切）。
3. 场景：`bg_library` / `locks/bgs/*.png` → `shot.bg_image` + `bg_asset_version`。
4. 对镜返回 `asset_versions`（cast/bg/aspect/ltx_input）；未绑定禁出片。
5. 首帧：分辨率=LTX 输入；失败回 Flux 简化 ≤2 轮；无 Wan。
6. **缺锁先补再入库**：缺定妆/BG 现画写入素材库。禁止 placeholder 冒充锁脸。

## 入口

- 面板：②定妆入库 → 素材库 → ③对镜·分镜·成片
- API：`POST .../video/clip/bind-assets`
- 管线：`bind_shot_assets` + 首帧闸 `confirm_first_frame`

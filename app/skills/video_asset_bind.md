# 选材对镜（素材库 → 分镜/成片）

小云雀式强制引用：出图前必须绑好**定妆 face_id**与**场景 BG**。

## 规则

1. 画面可写 `@角色名`、`@场景:地点` / `@BG:地点`；无 @ 则按 `shot.cast` + `location` 自动 resolve。
2. 定妆：`locks.characters[].face_id` + `ref_images`（`locks/refs/*_face.png`）。
3. 场景：`bg_library` / `locks/bgs/*.png` → `shot.bg_image`，分镜合成压底。
4. **缺锁先补再出图**：缺定妆则现画；缺 BG 则按 location 补画。禁止 placeholder 冒充锁脸。
5. 多人同镜：全员 `face_id` 写入 meta；二次元走 Flux prompt-lock。

## 入口

- 面板：定妆 → 素材库「选用」；集详情「选材对镜」条
- API：`POST .../video/clip/bind-assets`
- 管线：storyboard / render 步内自动 `bind_shot_assets` + `_force_cast_refs` + `_ensure_shot_bg`

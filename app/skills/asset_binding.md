# 对镜：绑定素材库资产 ID（分镜导演）

每个镜头的 JSON 必须写明用到的资产，且 ID 必须来自素材库清单，禁止编造。

## 必填
- `face_id` / `face_ids`：出场角色的 Face_ID（如 `face_李明`）。
- `scene_id`：场景资产 Scene_ID（如 `办公室_V1`）。
- `clothing_id`：角色服装 ID（如有）。
- `voice_id`：说话角色的 Voice_ID（有台词时）。

## 示例
> 镜头 1，主角出场，用 `face_李明`，场景 `办公室_V1`。

若素材库中找不到对应资产，写 `"asset_missing": true` 并注明缺哪个，不要用别人的资产代替。

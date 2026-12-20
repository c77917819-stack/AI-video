# 资产入库（锁定 Face_ID / Scene_ID / 服装 ID）

视觉翻译官负责把定妆与场景结果登记进素材库**资产层**。

## 规则
- 每个角色一个稳定 `face_id`（如 `face_李明`）；定妆母版是**一张干净裁切的单人正脸头肩像**（solo / one person only / centered head-and-shoulders / plain light grey background）。
- **禁止把多视图设定集（reference sheet / 正脸+侧脸+全身拼图）当定妆母版**：多视图会产生双脸、半脸裁切、拼图，导致后续锁脸串脸。侧面/全身槽位如需使用，必须从单脸母版或分镜中派生，绝不放进同一个定妆 Prompt 同时生成。
- 定妆入库前必须过机检硬闸：InsightFace `face_count == 1`；空图、边缘裁切、脸占比异常（<1.5% 或 >62%）、双脸、叠脸、多视图一律丢弃重抽。
- 老年角色（奶奶/爷爷等，`role_type=elder`）机检通过后进入**人工核对闸**：皱纹/年龄/发型相符才点「通过入库」，不符点「退回重抽」。
- 多阶段主角（如童年/少年/青年/成年陈默）**每个阶段独立 `face_id`、独立 `ref_image`、独立 `seed` 与 Prompt**，互不共用参考图；Prompt 里写清该阶段的视觉年龄与服装。
- 角色卡必须带结构化字段：`age_stage`、`age_range`（角色真实年龄区间，不是出场集数阶段）、`role_type`（child/teen/youth/adult/elder）、`gender`、`outfit`、`era`。
- 每个角色一个稳定 `voice_id`（edge-tts 声线），一人一声。
- 每套服装一个 `clothing_id`，生成首帧时强制绑定，防止衣服乱变。
- 每个场景一个稳定 `scene_id`（如 `办公室_V1`），绑定 BG 图。
- 入库后进入【视觉宪法冻结】：人物长相、服装、场景色调全剧不变。全局设定（角色/场景清单）冻结后，必须先完成定妆和场景入库（视觉宪法冻结），方可进入后续的【切片对镜】环节。
- 不改剧情，不拆镜头。

## 输出
```json
{"characters": [{"name": "", "face_id": "", "voice_id": "", "age_stage": "", "age_range": "", "role_type": "", "gender": "", "outfit": "", "era": "", "clothing_ids": [], "ref_slots": {}}], "scenes": [{"name": "", "scene_id": "", "bg_image": ""}]}
```

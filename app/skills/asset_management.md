# 资产入库（锁定 Face_ID / Scene_ID / 服装 ID）

视觉翻译官负责把定妆与场景结果登记进素材库**资产层**。

## 规则
- 每个角色一个稳定 `face_id`（如 `face_李明`），绑定多角度槽位：frontal / side / full_body / expression；可挂专属 LoRA。
- 每个角色一个稳定 `voice_id`（edge-tts 声线），一人一声。
- 每套服装一个 `clothing_id`，生成首帧时强制绑定，防止衣服乱变。
- 每个场景一个稳定 `scene_id`（如 `办公室_V1`），绑定 BG 图。
- 入库后进入【视觉宪法冻结】：人物长相、服装、场景色调全剧不变。全局设定（角色/场景清单）冻结后，必须先完成定妆和场景入库（视觉宪法冻结），方可进入后续的【切片对镜】环节。
- 不改剧情，不拆镜头。

## 输出
```json
{"characters": [{"name": "", "face_id": "", "voice_id": "", "clothing_ids": [], "ref_slots": {}}], "scenes": [{"name": "", "scene_id": "", "bg_image": ""}]}
```

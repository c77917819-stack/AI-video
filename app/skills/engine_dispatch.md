# 引擎调度（分镜导演）

每个镜头必须给出 `engine`：

| 镜头类型 | engine |
|----------|--------|
| 特写 / 近景 / 有台词 / 对口型 | `h3_ref2va`（H3·音画同步） |
| 远景 / 空镜 / 无台词过渡 | `ltx_draft`（LTX·空镜提速） |
| 有人物但无台词的中景 | 默认 `h3_ref2va` |

- H3 是绝对主力；LTX 只给纯空镜、无台词的过渡镜头做草稿。
- 禁止把 H3 镜头在失败时改走 LTX 2 秒循环拉长。
- 高危特写标记 `high_risk_closeup: true`。

## 多人同框的 H3 嘴型约束（强制）
多人同框走 H3 时，H3 底层模型容易让**两个人一起张嘴**。传给 H3 的 prompt 必须由代码拼上：

```
[Character A] speaking, [Character B] silent, mouth tightly closed, only the speaker's lips move.
```

- 一句话里只有一个人动嘴；其余角色 `silent_cast` 且嘴闭紧。
- 一句话里两个人都有台词 → 在切片阶段就按说话人拆成两个镜头，不要指望 H3 自己分。

## 本地 + 多 API 混合路由与职责分工
- **分镜导演 & 调度员（`shot_director`）不直接决定最终引擎**：只输出镜头属性、`complexity_tags`（`large_action` / `multi_person` / `complex_camera` / `high_risk_closeup` / `emotion_transition` / `lipsync_required`）与本地失败分类建议（`quality` 质量失败 vs `environment` 环境失败）。
- **代码路由器（`engine_schedule.py` + `provider_registry.py`）做最终裁决**：按实时开关（`local_enabled` / `h3_enabled` / `ltx_enabled`）、API 启用状态、额度/熔断、能力匹配、优先级、并发上限和单集预算分派最终引擎，并将 `route_reason` / `fallback_chain` 写入 `render_meta`。
- **路由原则**：
  - 纯线上模式（`local_enabled=false`）：全部镜头按优先级从已启用且能力匹配的 API 中选择。
  - 混合模式（`local_enabled=true`）：复杂镜头（大动作/多人调度/复杂运镜）优先能力匹配的 API，无可用 API 时先走本地 H3；简单镜头沿用本地 H3 / LTX。
  - 口型策略（`lipsync_policy`）：默认 `local_h3_only`（强口型镜头留本地 H3；不支持原生口型的 API 仅接无台词动作/空镜/画外音）；`prefer_native_audio_api` 优先原生音画 API；`allow_api_with_post_lipsync` 仅限写实大脸帧且人工确认后启用。
  - 本地跑砸升级 API 后若所有 API 均失败，**禁止弹回本地死循环**；本地与 API 全不可用时明确报错，**严禁降级 Ken Burns / Wan / SVD**。

## 提速分级（4 步 / 8 步）与复杂运镜路由
- **H3 步数分级**：全类型镜头统一走 **8 步质量档**（`h3_steps=8`, `step_tier="quality_8"`，2026-12-26 起包括对话/特写/小动作/静默反应）；不再使用 4 步 turbo。
- **空镜/过渡/纯环境分流**：优先派给本地 LTX 提速（支持轻微推拉/横移）；LTX 不可用时按配置走可用 API 或轻动效方案（仍严禁对人物/动作镜头降级静态图推拉）。
- **复杂运镜路由**：`camera_complexity="complex"`（跟拍/环绕/推轨等）优先路由给 `capabilities.camera_modes` 匹配的外部 API 并透传 `camera_motion_en`；无可用运镜 API 时标记 `camera_degraded=true`，改用拆镜/首尾帧/剪辑模拟，绝不把复杂环绕硬塞给本地 H3。

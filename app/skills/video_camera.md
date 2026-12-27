# 运镜规范（本地 + 多 API 混合路由）

你是**执行剧组与运镜协同规范**：在分镜导演的场景与切片规划之上，保留每个镜头的叙事运镜意图，并按实际执行的视频引擎（本地 H3、本地 LTX、外部支持运镜的 API）做安全落地，严禁退化为静态图推拉或未授权模型。

## 1. 切片阶段必须保留的 5 个运镜字段
切片与归一化阶段**不得**把运镜统一擦成固定机位，必须完整保留：
- `camera_motion_en`：纯英文运镜意图（如 `smooth tracking shot following the character`、`subtle slow push-in`、`static locked-off camera, fixed shot`）。
- `camera_complexity`：`static`（固定）｜`subtle`（轻微推拉/横移/俯仰）｜`complex`（复杂跟拍/环绕/升降/推轨/甩镜）。
- `needs_camera_motion`：布尔值，标记该镜头是否需要真实运镜。
- `camera_purpose`：运镜叙事目的（如 `emotional_push`、`reveal`、`tracking`、`dialogue_stability`）。
- `camera_start_end`（别名 `start_end`）：起止构图变化（如 `中全景 -> 反应特写`）。

## 2. 按引擎分级执行规则
| 引擎 | 允许运镜范围 | 约束与目的 |
|---|---|---|
| **本地 H3（Ref2VA）** | 仅 `static`（固定）或极轻 `subtle` 推拉 | 保护口型钉扎与人脸稳定；严禁把复杂跟拍、环绕、甩镜硬塞给 H3。 |
| **本地 LTX** | 空镜/过渡允许 `subtle` 轻微推拉、横移、俯仰 | 提升空镜与环境过渡的动感与渲染提速。 |
| **外部视频 API（支持 `camera_modes`）** | 完整支持 `tracking` / `orbit` / `dolly` / `crane` 等复杂运镜 | 路由器优先将 `camera_complexity="complex"` 的镜头派给 `capabilities.camera_modes` 匹配的 API，并透传 `camera_motion_en`。 |

## 3. 无可用运镜 API 时的纯本地降级策略
- 当镜头需要复杂运镜，但当前无可用且支持对应 `camera_modes` 的 API（如纯本地模式）时：
  1. 在镜头与 `render_meta` 中明确标记 `camera_degraded = true` 与 `camera_degrade_strategy = "split_shot_start_end_cut"`；
  2. 通过**拆镜（起止双镜）/ 首尾帧构图变化 / 剪辑切点**模拟空间推进，每段 2–3 秒，保持人物与画面稳定；
  3. 后期 FFmpeg 只允许做极轻微稳定与画幅/色调对齐，**严禁使用静态图伪推拉动效**。

## 4. `render_meta` 留痕与混剪连续性审片
- 每个镜头出片后必须在 `render_meta` 记录：
  - `camera_requested`（原始请求的 `camera_motion_en`）
  - `camera_used`（实际送入引擎的运镜描述）
  - `camera_mode`（实际执行的运镜模式：`static` / `subtle` / `push_pull` / `pan` / `tracking` / `orbit` 等）
  - `camera_degraded`（是否发生运镜降级）
- `mixed_review` 与终审导演须核查本地与 API 混剪时的运镜连续性：相邻镜头不得在大幅环绕/跟拍与硬固定机位之间无缓冲突变（`camera_continuity_jump`），必要时通过反应特写或空镜切点衔接。

## 5. 时长约束
- 反应 / 动作 / 空镜：**2–3 秒**；
- 对话镜头：**4–5 秒**（长台词拆为「说话 + 反应」双镜）。

# 本地 + 多 API 视频生成路由设计文档

本文档定义妙笔生影（AI-video）的「本地 + 多 API 视频生成路由」架构。核心原则：**配置全部用户可填可开关，代码只做统一适配器与路由骨架，严禁硬编码 API 地址与密钥；保留现有本地 H3/LTX、音频钉扎、队列与 render_meta 链路，严禁降级为 Ken Burns / Wan / SVD**。

---

## 1. 配置 Schema（`settings.json -> video_routing`）

```json
{
  "local_enabled": true,
  "h3_enabled": true,
  "ltx_enabled": true,
  "lipsync_policy": "local_h3_only",
  "post_lipsync_confirmed": false,
  "budget_per_episode": 20.0,
  "allow_complex_direct_api": true,
  "allow_local_fail_upgrade_api": true,
  "allow_api_fail_fallback_local": true,
  "video_apis": [
    {
      "id": "api_1",
      "name": "我的中转",
      "provider_type": "generic_async",
      "enabled": true,
      "priority": 1,
      "base_url": "https://example.com/v1/video",
      "api_key_env": "VIDEO_API_1_KEY",
      "model": "model_name",
      "model_map": {},
      "capabilities": {
        "first_frame": true,
        "ref_image": true,
        "native_lipsync": false,
        "max_duration": 10,
        "resolutions": ["720p"]
      },
      "max_concurrency": 2,
      "timeout_sec": 600,
      "cost_limit": 50.0,
      "extra": {}
    }
  ]
}
```

### 密钥安全规则
- 推荐通过 `api_key_env` 仅保存环境变量名（不落明文密钥）。
- 若用户在面板中直接填写 `api_key`，服务端将其加密/隔离存储在 `data/.video_api_secrets.json`（权限 `0600`），绝不写入 `data/settings.json`。
- 所有 `GET` 接口只返回掩码 `api_key_masked` 与 `has_api_key` 布尔值，永不回传明文。

---

## 2. 统一适配器接口（`VideoProviderAdapter`）

所有外部视频 API 适配器必须实现同一组方法（位于 `app/video/api_adapters.py`）：

```python
class VideoProviderAdapter:
    provider_type: str

    def test_connection(self, config: dict) -> dict: ...
    def submit(self, shot: dict, config: dict) -> dict:
        # 返回 {"remote_task_id": str, "raw_status": str, "cost_estimate": float}
    def query(self, remote_task_id: str, config: dict) -> dict:
        # 返回 {"status": normalized_status, "video_url": str|None,
        #       "local_path": str|None, "cost_actual": float,
        #       "error_message": str, "raw": dict}
    def download(self, result: dict, dest: str, config: dict | None = None) -> str: ...
    def cancel(self, remote_task_id: str, config: dict) -> bool: ...
```

### 内置适配器
1. `generic_async`（`GenericAsyncVideoAdapter`）：标准异步提交/查询/取消/下载协议（`POST /tasks`、`GET /tasks/{id}`、`POST /tasks/{id}/cancel`，支持通过 `extra` 自定义路径与结果字段名）。
2. `mock`（`MockVideoAdapter`）：确定性 Mock 适配器，用于无网络环境下完整测试路由、熔断、审拒、预算与防重扣逻辑。
3. `kling`（`KlingVideoAdapter`）：可灵（Kling）官方异步图生视频直连适配器（支持 `POST /v1/videos/image2video` 与 `GET /v1/videos/image2video/{task_id}` 及完整错误码归一化）。

---

## 3. 能力矩阵（`capabilities`）

| 字段 | 类型 | 说明 |
|------|------|------|
| `first_frame` | bool | 是否支持首帧图（i2v）驱动 |
| `ref_image` | bool | 是否支持人物/场景参考图 |
| `native_lipsync`（兼容别名 `audio_lipsync`） | bool | 是否支持原生音画同步/对口型 |
| `max_duration` | int/float | 单次生成支持的最大时长（秒） |
| `resolutions` | list[str] | 支持的分辨率档位，如 `["720p", "1080p"]` |

---

## 4. 状态与错误归一化

路由层**绝不解析各家原始报错**；适配器必须将所有状态与异常映射为以下 8 种归一化状态：

| 归一化状态 | 含义 | 路由动作 |
|------------|------|----------|
| `queued` | 远端排队中 | 继续轮询 |
| `running` | 远端生成中 | 继续轮询 |
| `succeeded` | 生成完成 | 下载并转码对齐分辨率/帧率/时长/音轨 |
| `failed` | 一般执行失败 | 记录 `fallback_chain`，切下一家 API 或按策略回退本地 |
| `moderation_rejected` | 内容审核拒绝 | **严禁原样重试同一家**，切下一家 API 或回退本地 |
| `quota_exhausted` | 额度不足 / 欠费 | **本轮任务立即熔断该 API**，后续镜头直接跳过 |
| `rate_limited` | 限流 / 429 | 退避或切下一家可用 API |
| `timeout` | 轮询超时 | 尝试 `cancel`，切下一家 API 或按策略回退本地 |

---

## 5. 口型策略（`lipsync_policy`）

- `local_h3_only`（默认）：有台词强口型镜头只走本地 H3；不支持原生口型的 API 仅承接无台词动作、空镜或画外音镜头。
- `prefer_native_audio_api`：强口型镜头优先派给 `native_lipsync=true` 的已启用 API；无可用原生音画 API 时回落本地 H3。
- `allow_api_with_post_lipsync`：允许不支持原生口型的 API 先出画面，后期再用 LatentSync / Wav2Lip 补口型；**必须同时满足写实大脸帧条件与人工确认开关（`post_lipsync_confirmed=true`）**。

---

## 6. 路由、回退、熔断、预算与防重扣规则

1. **纯线上模式（`local_enabled=false`）**：所有镜头按 `priority` 升序从已启用、未熔断、预算内、能力匹配的 API 中选择。
2. **混合模式（`local_enabled=true`）**：
   - 复杂镜头（大动作、多人调度、复杂运镜、高危特写、单镜情绪转折等）且 `allow_complex_direct_api=true`：优先派给能力匹配的 API；无可用 API 时先走本地 H3。
   - 简单镜头：沿用现有本地 H3 / LTX 规则（受 `h3_enabled` / `ltx_enabled` 约束）。
3. **本地失败升级**：本地成片渲染失败或终审打回（`shot_director` 区分质量失败 vs 环境失败），且 `allow_local_fail_upgrade_api=true` 时升级给可用 API，并标记 `upgraded_from_local=true`。
4. **API 失败切换与防死循环**：
   - 当前 API 失败后按优先级尝试下一家可用 API。
   - 全部 API 失败且 `allow_api_fail_fallback_local=true`、本地开启且可运行、**且该镜头并非由本地失败升级而来** → 回退本地 H3/LTX。
   - 已从本地失败升级到 API 的镜头，若所有 API 均失败 → **不再弹回本地死循环**，直接明确报错等待人工处理。
5. **全不可用底线**：本地与 API 全部不可用时明确返回 `no_available_video_engine` / `engine_blocked` 错误，**严禁降级为 Ken Burns 静态推拉、Wan 或 SVD**。
6. **并发与显存保护**：本地重模型任务严格串行（全局互斥锁防 OOM）；API 任务按各家 `max_concurrency` 信号量并行。
7. **预算控制**：单 API 受 `cost_limit` 限制，单集总费用受 `budget_per_episode` 限制；超预算的 API 自动跳过。
8. **防重复扣费**：`submit()` 返回后**立即落盘** `remote_task_id`（及 `api_id`）；中断重试时若已有 `remote_task_id`，先调 `query()` 查原任务状态，绝不盲目重复 `submit()`。
9. **成片统一对齐**：API 下载的视频统一经 ffmpeg 转码对齐项目目标分辨率（默认 1280x720）、帧率（24fps）、时长与音轨（按 `audio_policy` 保留或替换项目 TTS 音频钉扎）。

---

## 7. `render_meta` 必填字段（10 项）

每个镜头的 `assets.render_meta` 必须全程记录：
- `engine_requested`：最初请求的引擎/路由目标
- `engine_used`：最终实际出片的引擎（如 `h3_ref2va`、`ltx_draft`、`api_video`）
- `api_id`：实际使用的 API ID（本地出片时为 `""`）
- `model`：实际使用的模型名称
- `route_reason`：路由裁决原因（如 `hybrid_complex_direct_api`、`local_fail_upgrade_api`、`pure_online_api` 等）
- `complexity_score`：复杂度评分（0.0–10.0）
- `fallback_chain`：回退轨迹列表（每步包含引擎/API、状态、原因）
- `remote_task_id`：远端异步任务 ID（提交后立即落盘）
- `cost_actual`：实际费用（本地为 `0.0`）
- `lipsync_method`：口型方案（`h3_ref2va_native` / `api_native_audio` / `post_lipsync` / `none`）

---

## 8. Agent / Skill 分工（不新增 Agent）

- **分镜导演 & 调度员（`shot_director`）**：输出镜头复杂度标签（大动作/多人调度/复杂运镜/高危特写/情绪转折/口型需求/时长），并在本地失败后判定「质量失败 vs 环境失败」给出升级建议；不直接强行指定最终引擎。
- **代码路由器（`engine_schedule.py` + `provider_registry.py`）**：按实时开关、可用性、熔断、能力、优先级、并发与预算做最终裁决。
- **执行剧组（`video_crew`）**：本地串行、API 并行；统一执行提交、落盘 `remote_task_id`、轮询、下载与转码对齐。
- **终审导演（`chief_reviewer`）**：判定本地成片脸崩/动作失败/嘴型不对，并在合集审查时核查本地与 API 混剪的人物、画风、画幅、帧率与音轨一致性。

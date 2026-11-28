# 开源 AI 导演 / 漫剧管线调研（可复用清单）

结论：**不能整仓接入**（Mastra/Nuxt/Venice/Celery/云 API 栈与本项目 FastAPI+本地 Wan/SDXL 不合）。**提炼规则改本地导演**。

| Repo / Skill | 星级/定位 | 与本项目可复用点 | 能否直接接 |
|---|---|---|---|
| [zenstory-ai/drama-skills](https://github.com/zenstory-ai/drama-skills) | Agent Skill：原著→分集大纲→分镜 | **先分集账本再写场**；别把章数直接当集数；每集 goal/hook/locations | 规则 ✅ / 整套 ❌ |
| [wushaojun321/ai-short-film](https://github.com/wushaojun321/ai-short-film) | 剧本→分集→资产→分镜→视频 | **Episode Splitting 先于 Storyboard**；场景资产注册表；人审门 | 规则 ✅ |
| [owenvip/ai-drama](https://github.com/owenvip/ai-drama) | 小说章→剧本→资产去重→10–15s 镜 | **场景板去重复用**；单镜约 10–15s | 规则 ✅ |
| [calderbuild/continuum](https://github.com/calderbuild/continuum) | AI Showrunner 竖屏微剧 | Series Bible 锁脸；Showrunner→Writer→Storyboard | 思路 ✅ / Wan 云 ❌ |
| [dramaclaw/dramaclaw](https://github.com/dramaclaw/dramaclaw) | 虾导+虾集漫剧产线 | 章节切分、节拍、跨集场景资产库 | 规则 ✅ / 画布栈 ❌ |
| [mediago-dev/mediago-drama](https://github.com/mediago-dev/mediago-drama) | 文档驱动漫剧 Agent | `scene-writer` 可复用场景设定；分镜含时长 | Skill 思路 ✅ |
| [chenpipi0807/ReelAgent](https://github.com/chenpipi0807/ReelAgent) | 摄取→生图→分镜→视频 | 分集+角色+**场景注册表**一并产出 | 规则 ✅ |
| [appolloqin/huohuo-drama](https://github.com/appolloqin/huohuo-drama) | Mastra 短剧 Agent | `drama_storyboard_breakdown`；cast/scene extract | 规则 ✅ |
| [Mdz-Bigdata/short-drama](https://github.com/Mdz-Bigdata/short-drama) | 8-Agent 工业化 | **分集账本→再逐集分镜**；镜长受模型上限约束 | 规则 ✅ |
| [LuoJiangYong/muse-video-skill](https://github.com/LuoJiangYong/muse-video-skill) | 虚拟剧组 Skill | 导演/编剧/摄影分工提示词 | Skill 可参考 |

## 落地到本仓库的规则

1. **两段式导演**：`compute_episode_plan`（全书、默认 60s/集、算片数与片时长）→ 分集账本 → 再拆场/镜。
2. **多章绝不塌成 1 集**；UI 可改目标集数 / 每集秒数后再提纯。
3. **单片约 8–12s**；每集片数 ≈ episode_sec / clip_sec。
4. **场景 BG 图库**：按 `bg_key`/`location` 去重生成，跨集复用。
5. **定妆**：人设强制性别/年龄/发型；独立 seed；禁复用同图；建议可改性别发型（异步）。

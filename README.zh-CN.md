[English](README.md) | [中文说明](README.zh-CN.md)

# 妙笔生影（`AI-video`）

**AI 短剧与网文生影工作台** —— 从创意对话、剧本导入、长短篇写作、200 观众市场模拟改写，到角色定妆锁脸、配音与视频合成的一体化浏览器工作台。

> **源码可见声明（保留所有权利 / All Rights Reserved）：** 本仓库仅允许在 GitHub 上公开查阅与个人非商业学习评估。未经版权方事先书面许可，禁止修改、二次开发、分发或用于任何商业用途。详见 [LICENSE](LICENSE)。

---

## 界面截图与演示视频

### 成片片段（5 秒，含配音）

下面这段片段由妙笔生影端到端生成（H3 视频 + TTS 配音）。GitHub README 不支持内嵌播放 MP4，因此这里先放一张动图预览；带声音的完整片段请点这里打开：[`docs/media/demo.mp4`](docs/media/demo.mp4)。

[![成片片段预览](docs/media/demo.gif)](docs/media/demo.mp4)

### 对话卡片模式

共用 `project.json`：项目对话、导入卡、风格卡闸门与分集卡片并排展示。

![对话卡片模式](docs/media/screenshot-card-mode.png)

### 视频工作台 · 集列表与批量渲染

展示 H3 批量渲染进度、队列、分集管线阶段与切片列表。

![视频工作台集列表](docs/media/screenshot-video-studio.png)

### 视频工作台 · 切片详情

单切片预览、分镜提示词、台词、片长控制以及重写 / 重跑操作。

![视频工作台切片详情](docs/media/screenshot-clip-detail.png)

### 视频工作台 · 定妆（人物入库与锁脸）

角色阶段定妆卡：年龄阶段拆分（少年/青年/成年）与 Flux + IP-Adapter 锁脸，人物一致性校验。

![视频工作台定妆](docs/media/screenshot-cast-lock.png)

### 视频工作台 · 第一集生产进度

批量渲染仪表盘：首帧完成、编码完成、去噪完成、解码出片、审片通过等环节拆分，叠加当前镜头、单镜耗时与真实 ETA。

![视频工作台第一集生产进度](docs/media/screenshot-production-progress.png)

---

## 核心能力

### 1. 多 Agent 写作与短剧编剧链路
生成链路已接线为 `面板按钮 → 主编 Orchestrator → 专职 Agent → Tool 读写书稿`：

| Agent | Skill | 主要工具 |
| --- | --- | --- |
| `ideation` | `ideation.md` | `chat` / `create_novel` |
| `architect` | `architecture.md` | `apply_architecture` |
| `planner` | `planning.md` | `append_volume` / `append_arc` / `apply_outlines` |
| `writer` | `writing.md` | `get_chapter_bundle` / `save_draft` / `save_revision` |
| `reviewer` | `review.md` | `save_review` |
| `memory` | `memory.md` | `apply_commit` |

- 定稿自动产出场景交接 `handoff`，下一章写作强制注入，并支持按人物与伏笔推荐相关旧章摘要（`/chapters/{n}/bundle`）。
- 写作模型与审校/定稿模型可分开配置（`model` / `review_model`）。
- 连写多章与一键写完全书（`/api/novels/{id}/write-book`）支持断点续跑、暂停/跳过，以及 Markdown / ZIP 导出。

### 2. 对话卡片模式与全局风格卡
- 与纯聊天、写作书桌、视频工作台共用同一份 `project.json` 数据。
- 支持上传剧本/文档（`.txt`、`.md`、`.docx`、`.pdf`、`.json`）与参考图，自动生成【项目创建确认卡】并支持元数据编辑后一键建项。
- 内置全局风格卡、澄清卡、分集卡、角色卡、场景卡与待确认差异面板。

### 3. 200 观众市场模拟与定向改写闭环
- 支持按固定 seed 生成/复用 **200 观众画像**（`profiles.json`）。
- 对分集、章节或大纲运行本地大模型观众评测，输出留存/钩子诊断与高优先级改写目标。
- 支持单目标定向改写、一键改写建议生成与改写后复测闭环。

### 4. 视频工作室全流程
支持原生短剧（`short_drama`）与短篇改编（`short_story`）：

```
对话 / 剧本导入
  → 短剧底稿 / 导演提纯（人工确认）
  → 分批集解析 → 逐场剧本
  → 200 观众校验与改写闭环
  → 角色定妆锁脸（Flux + IP-Adapter）→ 场景入库
  → 切片对镜与固定机位约束
  → 角色声线库与配音（CosyVoice2 / Edge-TTS）
  → 视频生成（H3 / LTX / ComfyUI）与音轨混音
  → 成片合集与 ZIP 导出
```

- **变脸硬闸**：角色一致性不达标时自动重跑，连续失败暂停供手动重绘/重跑。
- **中英双语 Web 界面**：顶栏内置 **EN / 中文** 切换按钮（默认跟随浏览器语言或英文，自动记忆在 `localStorage`），并支持亮色/暗色主题切换。

---

## 快速启动

```bash
git clone https://github.com/c77917819-stack/AI-video.git
cd AI-video

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# 按本机环境按需修改 .env 中的路径与密钥

python -m app.main
```

浏览器打开 `http://127.0.0.1:8765`。

运行测试：

```bash
python -m unittest discover -s tests -v
```

---

## 本地模型配置（Ollama）

推荐 **Ollama + Qwen2.5:14B**（或 `qwen2.5:32b`）：

```bash
# 启动 Ollama
bash scripts/start-ollama.sh

# 拉取写作模型
ollama pull qwen2.5:14b

# 可选：将面板默认设置切到本地 Qwen
python3 scripts/use-local-qwen.py
```

也可在页面右上角「模型设置」中手动填写：
- **接口 Base URL**：`http://127.0.0.1:11434/v1`
- **密钥 API Key**：`ollama`
- **写作 / 审校模型**：`qwen2.5:14b` 或 `novel-qwen`

---

## 环境变量配置

详见 [`.env.example`](.env.example)，包含 LLM 上下文长度、ComfyUI / Flux 锁脸、H3 / LTX 视频生成、CosyVoice2 / Edge-TTS 配音以及可选的联网检索配置。

---

## 协议与版权

**源码可见 — 保留所有权利（All Rights Reserved）。**

Copyright (c) 2026 c77917819-stack. All Rights Reserved.

本仓库仅授权个人在 GitHub 上查阅与非商业学习研究。未经版权方事先书面许可，禁止修改代码、创作衍生作品、二次分发、再许可或用于任何商业用途。完整条款见 [LICENSE](LICENSE)。

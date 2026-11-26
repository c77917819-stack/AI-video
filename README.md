# 小说写作面板（Web）

浏览器写作面板。流程：**先对话 → 根据对话创建书 → 书况/写作**。

生成链路已接线为：

`面板按钮 → 主编 Orchestrator → 专职 Agent → Tool 读写书稿`

| Agent | Skill | 主要工具 |
| --- | --- | --- |
| ideation | ideation.md | chat / create_novel |
| architect | architecture.md | apply_architecture |
| planner | planning.md | append_volume / append_arc / apply_outlines |
| writer | writing.md | get_chapter_bundle / save_draft / save_revision |
| reviewer | review.md | save_review |
| memory | memory.md | apply_commit |

在页面「模型设置」里可看 `/api/system` 目录：Agent、Tool、Skill 是否已接线。

长篇增强（已落地）：

- 定稿产出场景交接 `handoff`，下一章写作强制注入
- 写作模型 / 审校定稿模型可分开（`model` / `review_model`）
- 写章时按人物与伏笔推荐 2～3 条相关旧章摘要（`/chapters/{n}/bundle`）
- 连写多章带 `run` 断点；失败后可「从断点继续」
- 一键写完全书：`/api/novels/{id}/write-book`（自动架构/卷/弧 + 连写到目标章数，可续跑）
- 导出全书 Markdown：`/api/novels/{id}/export` → `book.md`

## 启动

```bash
cd /home/vipuser/Projects/AI-video
source .venv/bin/activate
python -m app.main
```

打开 http://127.0.0.1:8765

```bash
python -m unittest discover -s tests -v
```

## 本地开源模型（写小说）

本机推荐 **Ollama + Qwen2.5:14B**（中文长篇；V100 32GB 很轻松，也可再拉 `qwen2.5:32b`）。

```bash
# 启动 Ollama（CUDA）
bash scripts/start-ollama.sh

# 拉取写作模型（约 9GB；国内可用 ModelScope，见下方）
~/.local/bin/ollama pull qwen2.5:14b
# 或导入本地 GGUF 为 novel-qwen：
#   ollama create novel-qwen -f scripts/novel-modelfile

# 把面板设置切到本地
python3 scripts/use-local-qwen.py
```

面板「模型设置」也可手改：

- Base URL：`http://127.0.0.1:11434/v1`
- API Key：`ollama`
- 模型 / 审校模型：`novel-qwen` 或 `qwen2.5:14b`

云端 DeepSeek 与本地可随时在设置里切换。

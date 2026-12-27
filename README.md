[English](README.md) | [中文说明](README.zh-CN.md)

# Miaobi Studio (`AI-video`)

**AI Short-Drama & Story-to-Video Workbench** — an end-to-end browser workspace for turning ideas, scripts, and novels into structured short dramas, character/scene bibles, voiced episodes, and rendered video clips.

> **Source-Available Notice (All Rights Reserved):** This repository is publicly visible for viewing and personal, non-commercial study only. Modifying, creating derivative works, redistributing, or using this software commercially is prohibited without prior written permission. See [LICENSE](LICENSE).

---

## Demo & Screenshots

### Rendered Clip (5s, with audio)

The clip below was generated end-to-end inside Miaobi Studio (H3 video + TTS audio). GitHub README does not play MP4 inline, so an animated preview is shown first — open the full clip with sound here: [`docs/media/demo.mp4`](docs/media/demo.mp4).

[![Rendered short-drama clip preview](docs/media/demo.gif)](docs/media/demo.mp4)

### Dialogue Card Mode

Shared `project.json` workspace: project-bound chat, import cards, style gate, and episode cards side by side.

![Dialogue Card Mode](docs/media/screenshot-card-mode.png)

### Video Studio — Episode List & Batch Rendering

Batch H3 rendering progress, queue, pipeline stages per episode, and clip list.

![Video Studio Episode List](docs/media/screenshot-video-studio.png)

### Video Studio — Clip Detail

Per-clip preview, storyboard prompt, dialogue, shot length controls, and regenerate / retry actions.

![Video Studio Clip Detail](docs/media/screenshot-clip-detail.png)

### Video Studio — Cast & Costume Lock

Stage-based character cards (teen / young / adult) with Flux + IP-Adapter face-lock and identity consistency checks.

![Video Studio Cast Lock](docs/media/screenshot-cast-lock.png)

### Video Studio — Episode Production Progress

Batch rendering dashboard: first-frame, encode, denoise, decode, and review throughput breakdown with current shot, per-shot latency, and real ETA.

![Video Studio Production Progress](docs/media/screenshot-production-progress.png)

---

## Key Capabilities

### 1. Multi-Agent Story & Short-Drama Authoring
The authoring pipeline routes UI actions through an **Orchestrator** to specialized agents, skills, and tools:

| Agent | Skill | Primary Tools |
| --- | --- | --- |
| `ideation` | `ideation.md` | `chat`, `create_novel` |
| `architect` | `architecture.md` | `apply_architecture` |
| `planner` | `planning.md` | `append_volume`, `append_arc`, `apply_outlines` |
| `writer` | `writing.md` | `get_chapter_bundle`, `save_draft`, `save_revision` |
| `reviewer` | `review.md` | `save_review` |
| `memory` | `memory.md` | `apply_commit` |

- **Long-form continuity**: Finalized chapters emit scene `handoff` summaries injected into subsequent chapters, plus character/foreshadowing recall (`/chapters/{n}/bundle`).
- **Split model support**: Configure separate `model` (writing) and `review_model` (review/finalization) endpoints.
- **Resumable batch runs**: Multi-chapter and full-book generation (`/api/novels/{id}/write-book`) support checkpoints, pause/resume, skip, and Markdown/ZIP export.

### 2. Dialogue Card Mode & Style Bible
- Unified `project.json` workspace shared across **Chat**, **Cards**, **Writing Desk**, and **Video Studio**.
- Upload scripts/documents (`.txt`, `.md`, `.docx`, `.pdf`, `.json`) or reference images to generate a **Project Creation Confirmation Card** with editable metadata and type selection.
- Global **Style Bible** card, clarification cards, episode cards, character cards, and scene cards with pending-diff confirmation.

### 3. 200-Audience Market Simulation & Targeted Rewrite
- Generates or reuses a deterministic-seed panel of **200 audience personas** (`profiles.json`).
- Runs LLM-backed audience evaluations across episodes, chapters, or outlines, surfacing retention/hook metrics and prioritized rewrite targets.
- Supports targeted and one-click rewrite proposals with before/after recheck loops.

### 4. Video Studio Pipeline
End-to-end production flow for short dramas (`short_drama`) and short stories (`short_story`):

```
Idea / Script Import
  -> Short-Drama Draft / Purification (Human Confirmation)
  -> Episode Parsing (batched) -> Scene-by-Scene Scripts
  -> 200-Audience Verification & Rewrite Loop
  -> Cast & Costume Lock (Flux + IP-Adapter Face-Lock) -> Scene Library
  -> Shot Breakdown & Fixed-Camera Framing
  -> TTS Voice Bible (CosyVoice2 / Edge-TTS) & Audio Post-Processing
  -> Video Generation (H3 / LTX / ComfyUI) & Audio Mixing
  -> Episode Assembly & ZIP Export
```

- **Identity consistency gate**: Face-lock verification automatically retries drifting shots and pauses after consecutive failures for manual redraw/rerun.
- **Bilingual Web UI**: Built-in **EN / 中文** language switcher in the top bar (defaults to browser language or English, persisted in `localStorage`) alongside Light/Dark theme switching.

---

## Quick Start

### Prerequisites
- Python 3.10+
- `ffmpeg` (for audio/video muxing and processing)
- An OpenAI-compatible LLM endpoint (e.g., local **Ollama** with `qwen2.5:14b` or a cloud API)
- Optional GPU stack for local image/video/TTS generation (ComfyUI, Flux + IP-Adapter, H3/LTX, CosyVoice2)

### Installation & Run

```bash
git clone https://github.com/c77917819-stack/AI-video.git
cd AI-video

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# Edit .env with your local paths and API keys as needed

python -m app.main
```

Open `http://127.0.0.1:8765` in your browser.

### Running Tests

```bash
python -m unittest discover -s tests -v
```

---

## Local LLM Setup (Ollama)

For local Chinese/English story and script generation, **Ollama + Qwen2.5:14B** (or `qwen2.5:32b`) is recommended:

```bash
# Start Ollama
bash scripts/start-ollama.sh

# Pull a writing model
ollama pull qwen2.5:14b

# Optionally switch panel settings to local Qwen
python3 scripts/use-local-qwen.py
```

Or configure directly in the Web UI under **Model Settings**:
- **Base URL**: `http://127.0.0.1:11434/v1`
- **API Key**: `ollama`
- **Writing / Review Model**: `qwen2.5:14b` (or `novel-qwen`)

---

## Configuration

See [`.env.example`](.env.example) for all supported environment variables, including:
- **LLM & Context**: `AI_VIDEO_LLM_CTX`
- **Image Generation / Face-Lock**: `COMFYUI_URL`, `AI_VIDEO_COMFYUI`, `AI_VIDEO_IMAGE`, `AI_VIDEO_FLUX_MODEL`, `AI_VIDEO_FLUX_IP_WEIGHT`
- **Video Generation**: `AI_VIDEO_VIDEO`, `AI_VIDEO_H3_ROOT`, `AI_VIDEO_H3_PYTHON`, `AI_VIDEO_LTX`, `AI_VIDEO_LTX_GGUF`
- **TTS & Audio**: `AI_VIDEO_TTS`, `AI_VIDEO_TTS_ENGINE`
- **Optional Web Search**: `TAVILY_API_KEY`

---

## Key API Endpoints

```text
GET  /api/system                         # Agent, Tool, and Skill wiring catalog
POST /api/novels/{id}/write-book         # Automated book generation (resumable)
GET  /api/novels/{id}/export             # Export full book Markdown
POST /api/novels/{id}/video/open         # Initialize/open Video Studio project
POST /api/novels/{id}/video/director     # Director purification & timing
POST /api/novels/{id}/video/confirm      # Confirm plan {accepted, total_sec, episode_count}
POST /api/novels/{id}/video/queue        # Drain shot generation queue {drain: true}
POST /api/novels/{id}/video/retry        # Retry clip {ep, clip_id, from_step}
GET  /api/novels/{id}/video/export.zip   # Export assembled video package
```

---

## License

**Source-Available — All Rights Reserved.**

Copyright (c) 2026 c77917819-stack. All Rights Reserved.

You may view and study the source code on GitHub for personal, non-commercial evaluation only. You may **not** modify, create derivative works from, redistribute, sublicense, or use this software for commercial purposes without prior written permission. See [LICENSE](LICENSE) for full terms.

"""妙笔生影 · 视频 5 核心 Agent 与阶段映射（供 CrewLLM 注入技能文本）。"""

from __future__ import annotations

from app.agents.base import load_skill_texts

VIDEO_AGENT_SKILLS: dict[str, tuple[str, ...]] = {
    "script_extractor": (
        "novel_analysis.md",
        "script_characters.md",
        "script_worldbuilding.md",
        "episode_planning.md",
    ),
    "vision_translator": ("prompt_translation.md", "asset_management.md", "video_aesthetic.md"),
    "shot_director": (
        "shot_splitting.md",
        "asset_binding.md",
        "engine_dispatch.md",
        "audio_design.md",
    ),
    "video_crew": ("render_queue.md", "video_camera.md"),
    "chief_reviewer": ("quality_control.md", "timeline_merge.md"),
}

VIDEO_AGENT_LABELS: dict[str, str] = {
    "script_extractor": "剧本提取师",
    "vision_translator": "视觉翻译官&定妆师",
    "shot_director": "分镜导演&调度员",
    "video_crew": "执行剧组",
    "chief_reviewer": "终审导演",
}


def agent_skill_block(agent_name: str) -> str:
    return load_skill_texts(VIDEO_AGENT_SKILLS.get(agent_name or "", ()))

#!/usr/bin/env python3
"""Point the writing desk at local Ollama Qwen for novel writing."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = ROOT / "data" / "settings.json"

LOCAL = {
    "base_url": "http://127.0.0.1:11434/v1",
    "api_key": "ollama",
    # novel-qwen = local Qwen2.5-14B Instruct (GGUF) imported via scripts/novel-modelfile
    # also works with stock tag "qwen2.5:14b" after `ollama pull`
    "model": "novel-qwen",
    "review_model": "novel-qwen",
    "temperature": 0.85,
    "max_tokens": 8192,
}


def main() -> None:
    data = {}
    if SETTINGS.exists():
        data = json.loads(SETTINGS.read_text(encoding="utf-8"))
    data.update(LOCAL)
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("settings ->", data["base_url"], data["model"])


if __name__ == "__main__":
    main()

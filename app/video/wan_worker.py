"""Wan2.1-I2V-14B worker — resolves weights on /mnt/models-extra; runs when ready."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")


def resolve_wan_root() -> Path | None:
    candidates = [
        Path(os.environ.get("AI_VIDEO_WAN_MODEL") or ""),
        Path("/mnt/models-extra/modelscope/models/Wan-AI--Wan2.1-I2V-14B-480P"),
        Path.home() / "Models" / "wan2.1-i2v-14b-480p",
        Path.home() / "Models" / "modelscope" / "models" / "Wan-AI--Wan2.1-I2V-14B-480P",
    ]
    for root in candidates:
        if not root or not root.is_dir():
            continue
        # complete download: no .incomplete shards + has config
        incompletes = list(root.glob("*.incomplete")) + list(root.glob("**/*.incomplete"))
        if incompletes:
            continue
        if (root / "config.json").exists() or (root / "configuration.json").exists():
            # need at least one diffusion shard
            shards = list(root.glob("diffusion_pytorch_model*.safetensors")) + list(
                root.glob("**/diffusion_pytorch_model*.safetensors")
            )
            if shards:
                return root
    return None


def wan_ready() -> bool:
    return resolve_wan_root() is not None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--prompt", default="cinematic motion, natural camera move")
    ap.add_argument("--frames", type=int, default=33)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--motion", type=float, default=0.5)
    args = ap.parse_args()

    root = resolve_wan_root()
    if root is None:
        print(json.dumps({"ok": False, "error": "wan_weights_missing_or_incomplete"}))
        return 2

    # Best-effort: try DiffSynth/Wan pipeline if installed; else report ready-but-unwired
    try:
        import torch
        from PIL import Image
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"deps: {exc}", "model": str(root)}))
        return 3

    # Prefer official wan pipeline if importable
    try:
        # Placeholder path: many installs use `wan` package; keep graceful
        import importlib

        wan_mod = None
        for name in ("wan", "wanx", "diffsynth"):
            try:
                wan_mod = importlib.import_module(name)
                break
            except Exception:
                continue
        if wan_mod is None:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "error": "wan_runtime_not_installed",
                        "model": str(root),
                        "hint": "weights ready; install Wan/DiffSynth runtime to enable I2V",
                    }
                )
            )
            return 4

        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "wan_pipeline_stub",
                    "model": str(root),
                    "device": "cuda" if torch.cuda.is_available() else "cpu",
                    "hint": "runtime detected but full I2V call not yet bound; falling back to SVD",
                }
            )
        )
        return 5
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc), "model": str(root)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())

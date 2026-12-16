"""把 MiniMax-H3 的 4 步 turbo LoRA 转成 diffusers 能用的形式。

为什么需要转换
--------------
量化版（ComfyUI）能 4 步出片，靠的是
``minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors``。
但它的权重名是 ComfyUI 的剪枝架构命名，diffusers 直接加载会全部对不上：

    LoRA (ComfyUI)                              diffusers
    diffusion_model.blocks.N.attn.qkv_proj  →   transformer_blocks.N.attn.to_q/to_k/to_v
    diffusion_model.blocks.N.attn.out_proj  →   transformer_blocks.N.attn.to_out.0
    diffusion_model.blocks.N.mlp.fc1        →   transformer_blocks.N.ff.net.0.proj
    diffusion_model.blocks.N.mlp.fc2        →   transformer_blocks.N.ff.net.2
    diffusion_model.token_refiner.blocks.N  →   token_refiner.refiner_blocks.N.*（同上）

关键在于 qkv 是「融合」的：ComfyUI 把 q/k/v 三个投影拼成一个 Linear，
所以 LoRA 的 ``lora_B`` 是 ``[3*7168, rank]``。而 diffusers 是三个独立投影。

切分正确性有源码依据（``/data5/ComfyUI/comfy/ldm/minimax/model.py``）：

    self.qkv_proj = operations.Linear(hidden, inner * 3, bias=False)
    q, k, v = self.qkv_proj(x).split(self.heads * self.head_dim, dim=-1)

``split`` 沿最后一维**连续**切三段，因此权重行 ``0:inner`` = q、
``inner:2*inner`` = k、``2*inner:3*inner`` = v。把 ``lora_B`` 按行照此切三段，
就是精确等价的拆分（不是近似）。

alpha 也一致：qkv 的 alpha=24/rank=384、其余 alpha=8/rank=128，
缩放都是 0.0625，说明整个 LoRA 用的是同一档 alpha/rank。

用法
----
    from app.video.h3_turbo_lora import merge_turbo_lora
    stats = merge_turbo_lora(pipe.transformer_ref, LORA_PATH, strength=1.0)
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import torch

__all__ = ["LORA_SOURCE", "merge_turbo_lora", "plan_merge"]

LORA_SOURCE = Path(
    "/data4/MiniMax-H3-quant/loras/minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors"
)

_PREFIX = "diffusion_model."

# ComfyUI 子模块 → diffusers 子模块。None 表示需要把融合的 qkv 拆成三份。
_MODULE_MAP: dict[str, str | None] = {
    "attn.qkv_proj": None,
    "attn.out_proj": "attn.to_out.0",
    "mlp.fc1": "ff.net.0.proj",
    "mlp.fc2": "ff.net.2",
}

_QKV_TARGETS = ("attn.to_q", "attn.to_k", "attn.to_v")

# 按 LoRA 键名拆出 (区域, 块号, ComfyUI 子模块)
_KEY_RE = re.compile(
    r"^(?:diffusion_model\.)?"
    r"(?P<area>blocks|token_refiner\.blocks)\.(?P<idx>\d+)\.(?P<mod>.+?)"
    r"\.(?P<kind>lora_A|lora_B|alpha)(?:\.weight)?$"
)


def _diffusers_key(area: str, idx: int, sub: str) -> str:
    if area == "blocks":
        return f"transformer_blocks.{idx}.{sub}"
    return f"token_refiner.refiner_blocks.{idx}.{sub}"


def plan_merge(lora_path: Path | str = LORA_SOURCE) -> dict:
    """只读 LoRA 头，列出将要写入的模块。不加载大模型，可单独用于自检。"""
    from safetensors import safe_open

    groups: dict[tuple[str, int, str], dict] = {}
    with safe_open(str(lora_path), "pt") as f:
        for key in f.keys():
            m = _KEY_RE.match(key)
            if not m:
                continue
            area, idx, mod = m.group("area"), int(m.group("idx")), m.group("mod")
            groups.setdefault((area, idx, mod), {})[m.group("kind")] = key

    targets: list[dict] = []
    for (area, idx, mod), kinds in sorted(groups.items()):
        if mod not in _MODULE_MAP:
            continue
        sub = _MODULE_MAP[mod]
        rec = {
            "area": area,
            "idx": idx,
            "comfy_mod": mod,
            "a_key": kinds.get("lora_A"),
            "b_key": kinds.get("lora_B"),
            "alpha_key": kinds.get("alpha"),
            "split": sub is None,
        }
        if sub is None:
            rec["targets"] = [_diffusers_key(area, idx, t) for t in _QKV_TARGETS]
        else:
            rec["targets"] = [_diffusers_key(area, idx, sub)]
        targets.append(rec)
    return {"lora": str(lora_path), "modules": targets, "count": len(targets)}


def _lora_delta(a: torch.Tensor, b: torch.Tensor, alpha: float, rank: int) -> torch.Tensor:
    """算 delta = (alpha/rank) * (B @ A)，返回 float32。

    大矩阵乘法统一用 float32 做：bf16 在 CPU 上累加会掉精度，而合并是一次性的，
    这里花一点时间换稳定更划算。算完立刻转回目标 dtype 并释放。
    """
    scale = float(alpha) / float(rank)
    aa = a.to(torch.float32)
    bb = b.to(torch.float32)
    delta = bb @ aa
    delta.mul_(scale)
    return delta


def merge_turbo_lora(
    transformer: torch.nn.Module,
    lora_path: Path | str = LORA_SOURCE,
    *,
    strength: float = 1.0,
    log=print,
) -> dict:
    """把 turbo LoRA 直接合并进 transformer 权重（原地修改）。

    合并而不是挂 adapter：这个 LoRA 是「永远开启」的蒸馏 LoRA，合进去推理时不必
    额外算 LoRA 分支，也不会因为 offload 把 adapter 搬到别的设备而失效。

    Args:
        transformer: diffusers 的 ``MiniMaxH3Transformer3DModel``。
        strength: 缩放系数，1.0 为原强度。用于 A/B 测试。
        log: 日志回调，接收 (event, **kwargs)。

    Returns:
        dict: 合并统计（模块数、修正的相对幅度等），便于判断是否真的合上了。
    """
    from safetensors.torch import load_file

    lora_path = Path(lora_path)
    if not lora_path.is_file():
        raise FileNotFoundError(f"turbo LoRA 不存在：{lora_path}")

    plan = plan_merge(lora_path)
    log("lora_plan", modules=plan["count"], file=str(lora_path))

    sd = load_file(str(lora_path), device="cpu")
    # 权重名索引：把 module 对象映射成它当前持有的参数
    by_name = dict(transformer.named_parameters())

    merged = 0
    skipped: list[str] = []
    rel_norms: list[float] = []

    for rec in plan["modules"]:
        a_key, b_key = rec["a_key"], rec["b_key"]
        if not a_key or not b_key:
            continue
        a = sd.get(a_key)
        b = sd.get(b_key)
        if a is None or b is None:
            skipped.append(f"{rec['area']}.{rec['idx']}.{rec['comfy_mod']}:missing")
            continue
        alpha = 0.0
        if rec.get("alpha_key") and rec["alpha_key"] in sd:
            alpha = float(sd[rec["alpha_key"]].item())
        rank = int(a.shape[0])

        # qkv 融合：lora_B 的行按 [q; k; v] 连续三段切分（见模块 docstring 的源码依据）
        chunks = rec["targets"]
        if rec["split"]:
            inner = b.shape[0] // len(chunks)
            b_parts = [b[i * inner:(i + 1) * inner] for i in range(len(chunks))]
        else:
            b_parts = [b]

        for target, b_part in zip(chunks, b_parts):
            param = by_name.get(f"{target}.weight")
            if param is None:
                skipped.append(f"{target}:no_param")
                continue
            delta = _lora_delta(a, b_part, alpha, rank)
            delta.mul_(float(strength))
            with torch.no_grad():
                w = param.data
                base_norm = float(w.float().norm())
                # 在权重所在设备上合并，避免整块权重来回搬
                d = delta.to(device=w.device, dtype=torch.float32)
                if w.dtype != torch.float32:
                    w32 = w.float()
                    w32.add_(d)
                    param.data = w32.to(w.dtype)
                else:
                    w.add_(d)
                if base_norm > 0:
                    rel_norms.append(float(d.norm()) / base_norm)
            del delta, d
            merged += 1

    del sd
    stats = {
        "merged_tensors": merged,
        "skipped": skipped[:20],
        "skipped_count": len(skipped),
        "strength": float(strength),
        "rel_delta_mean": round(sum(rel_norms) / len(rel_norms), 5) if rel_norms else 0.0,
        "rel_delta_max": round(max(rel_norms), 5) if rel_norms else 0.0,
    }
    log("lora_merged", **stats)
    return stats


if __name__ == "__main__":  # 自检：只读头，不加载模型
    print(json.dumps(plan_merge()["count"], ensure_ascii=False))
    p = plan_merge()
    print("模块数:", p["count"])
    for rec in p["modules"][:3]:
        print(" ", rec["area"], rec["idx"], rec["comfy_mod"], "→", rec["targets"])

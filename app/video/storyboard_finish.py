"""分镜首帧成片前收尾：压高光 + 轻锐化。

为什么需要
----------
Flux 生成的首帧经常在背景/墙面留下过曝高光（luma > 235，部分分块可达 18%+）。
H3 4 步 turbo 扩散在这些高反差高光上来回摆动，成片就会出现「闪闪发光」、
光斑呼吸/闪烁并被洗白人物五官。H3 的提示词无法可靠压掉已经画进首帧的高光，
所以在首帧进 H3 之前做一次确定性收尾：

1. 高光软肩（软拐点 172 → 上限 216）：把 >235 的死白全部收回，保留中灰层次；
2. 轻量 USM（radius=1.4, percent=55, threshold=2）：提升人物五官/衣物的
   微对比清晰度，让 H3 编码时有更干净的高频细节可保。

只依赖 Pillow，不引入 numpy，保证 Web 进程的 .venv 里也能跑。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image, ImageFilter

_KNEE = 172.0
_MAX_OUT = 216.0
_USM_RADIUS = 1.4
_USM_PERCENT = 55
_USM_THRESHOLD = 2


def _build_curve() -> list[int]:
    import math

    lut: list[int] = []
    span = _MAX_OUT - _KNEE
    for v in range(256):
        if v <= _KNEE:
            out = float(v)
        else:
            out = _KNEE + span * (1.0 - math.exp(-(v - _KNEE) / span))
        lut.append(int(round(max(0.0, min(255.0, out)))))
    return lut


_LUT = _build_curve()


def tame_storyboard_highlights(path: str | Path) -> dict[str, Any]:
    """原地处理分镜首帧：高光软肩 + 轻量 USM。返回可写入 meta 的摘要。"""
    p = Path(path)
    if not p.is_file():
        return {"applied": False, "reason": "missing"}
    try:
        with Image.open(p) as im:
            rgb = im.convert("RGB")
            toned = rgb.point(_LUT * 3)
            sharp = toned.filter(
                ImageFilter.UnsharpMask(
                    radius=_USM_RADIUS, percent=_USM_PERCENT, threshold=_USM_THRESHOLD
                )
            )
            tmp = p.with_name(p.stem + ".finish.tmp.png")
            sharp.save(tmp, format="PNG")
            tmp.replace(p)
        return {
            "applied": True,
            "highlight_knee": _KNEE,
            "highlight_max": _MAX_OUT,
            "unsharp": {"radius": _USM_RADIUS, "percent": _USM_PERCENT, "threshold": _USM_THRESHOLD},
        }
    except Exception as exc:  # 收尾失败不阻断出图，退回原始首帧
        return {"applied": False, "error": f"{type(exc).__name__}: {exc}"[:200]}

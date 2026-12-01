"""Strip assistant chain-of-thought / think-aloud before showing or saving consult chat."""

from __future__ import annotations

import re

_THINK_BLOCK = re.compile(r"<think>[\s\S]*?</think>", re.I)
_THINK_OPEN = re.compile(r"<think>", re.I)
_FENCE = re.compile(r"```(?:thinking|reasoning|thought)[\s\S]*?```", re.I)
_FLOW = re.compile(
    r"^\s*本轮：\s*(?:联网摘要\s*→\s*)?创意分析\s*→\s*答复\s*",
    re.M,
)
_COT_LEAD = re.compile(
    r"^(?:"
    r"好的[，,]?\s*用户|"
    r"用户(?:现在|说|提到|希望|已经|可能|打招呼|选择|提供)|"
    r"我需要(?:先|确认|理解|分析|补充)|"
    r"首先[，,]?\s*(?:用户|我|确认|理解)|"
    r"接下来[，,]?\s*(?:我|需要|考虑)|"
    r"让我(?:先|分析|看看)|"
    r"作为[「\"].{0,40}顾问|"
    r"根据之前的对话|"
    r"需要(?:确认|分析|考虑)用户|"
    r"另外[，,]?\s*用户"
    r")"
)
_META_MARKERS = (
    "用户可能",
    "用户希望",
    "我需要",
    "需要确认",
    "需要分析",
    "首先，用户",
    "接下来，",
    "根据之前的对话",
)


def strip_assistant_cot(text: str) -> str:
    """Remove think tags and Chinese think-aloud monologue; keep the user-facing reply."""
    t = str(text or "")
    t = _THINK_BLOCK.sub("", t)
    t = _FENCE.sub("", t)
    m_open = _THINK_OPEN.search(t)
    if m_open:
        t = t[: m_open.start()]
    t = _FLOW.sub("", t)
    t = t.replace("\uFFFD", "")
    t = re.sub(r"[\u0000-\u0008\u000B\u000C\u000E-\u001F]", "", t)

    parts = [p.strip() for p in re.split(r"\n\s*\n+", t) if p.strip()]
    if not parts:
        return ""

    def _is_cot_para(p: str) -> bool:
        if _COT_LEAD.match(p):
            return True
        hits = sum(1 for k in _META_MARKERS if k in p)
        # Meta monologue usually talks about 用户, not 你
        if hits >= 2 and not re.search(r"(^|[。！？\n])\s*你", p[:80]):
            return True
        return False

    i = 0
    while i < len(parts) - 1 and _is_cot_para(parts[i]):
        i += 1

    # Single blob that is pure CoT with a short spoken line at the end
    if i == 0 and len(parts) == 1 and _is_cot_para(parts[0]):
        spoken = re.search(
            r"(?:^|\n)((?:嗨|你好|嘿|嗯|可以|当然|行|好啊|这样|如果|关于|咱们|你想)[^\n]*)\s*$",
            parts[0],
        )
        if spoken:
            return spoken.group(1).strip()
        return ""

    return "\n\n".join(parts[i:]).strip()

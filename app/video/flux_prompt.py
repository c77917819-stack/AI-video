"""Flux 生图 Prompt：禁止空壳词缀；默认中文（主体/动作/环境）。"""

from __future__ import annotations

import re
from typing import Any

# 仅有这些、或缺主体画面时视为空壳
_SHELL_TOKENS = {
    "high detail",
    "consistent character identity",
    "flux still frame",
    "still frame for flux",
    "flux still",
    "cinematic shot",
    "cinematic close-up",
    "cinematic closeup",
    "closed mouth",
    "lips sealed",
    "eyes open",
    "neutral expression",
    "mouth detail",
    "eye detail",
    "high quality",
    "masterpiece",
    "best quality",
    "8k",
    "ultra detailed",
    "自然光",
    "电影感",
    "闭嘴首帧",
    "稳定姿势",
}


def _norm_list(v: Any) -> list[str]:
    if isinstance(v, str):
        parts = re.split(r"[,，、/\s]+", v)
        return [p.strip() for p in parts if p.strip()]
    if isinstance(v, (list, tuple)):
        out: list[str] = []
        for x in v:
            if isinstance(x, dict):
                n = str(x.get("name") or x.get("id") or "").strip()
                if n:
                    out.append(n)
            else:
                s = str(x or "").strip()
                if s:
                    out.append(s)
        return out
    return []


def is_shell_flux_prompt(text: str | None) -> bool:
    """空 / 过短 / 只剩通用词缀 → 空壳，须重拼。"""
    raw = str(text or "").strip()
    if not raw:
        return True
    parts = [p.strip().lower() for p in re.split(r"[,;|/，、]+", raw) if p.strip()]
    if not parts:
        return True
    substance = [p for p in parts if p not in _SHELL_TOKENS and not re.fullmatch(r"cinematic\s+\w[\w\s-]*", p)]
    joined = " ".join(substance).strip()
    if not joined:
        return True
    if len(joined) < 12 and not re.search(r"[\u4e00-\u9fff]", joined):
        if re.fullmatch(r"(extreme\s+)?(close-?up|medium|full|wide)\s*(shot)?", joined):
            return True
    return False


def _framing_zh(framing: str) -> str:
    fr = str(framing or "").strip()
    if not fr:
        return "中景"
    # 已有中文景别直接用
    for zh in ("大特写", "特写", "近景", "中近景", "中景", "中全景", "全景", "远景", "大远景"):
        if zh in fr:
            return zh
    return fr


def _cast_looks_zh(names: list[str], locks: dict | None) -> list[str]:
    chars = (locks or {}).get("characters") or []
    by_name = {
        str(c.get("name") or "").strip(): c
        for c in chars
        if isinstance(c, dict) and c.get("name")
    }
    bits: list[str] = []
    for n in names[:4]:
        ch = by_name.get(n) or {}
        look = str(
            ch.get("look")
            or ch.get("appearance")
            or ch.get("identity")
            or ch.get("visual")
            or ""
        ).strip()
        if look:
            bits.append(f"{n}（{look[:80]}）")
        else:
            bits.append(n)
    return bits


def build_flux_prompt(
    clip: dict | None,
    *,
    scene: dict | None = None,
    style_label: str = "",
    style_suffix: str = "",
    locks: dict | None = None,
    force: bool = False,
) -> str:
    """默认中文：主体 / 动作 / 环境（+景别·情绪·闭嘴首帧）。"""
    cl = dict(clip or {})
    sc = dict(scene or {})
    existing = str(cl.get("flux_prompt") or "").strip()
    if existing and not force and not is_shell_flux_prompt(existing):
        return existing

    visual = str(cl.get("visual") or cl.get("action") or cl.get("prompt") or "").strip()
    framing = str(cl.get("framing") or "").strip()
    emotion = str(cl.get("emotion") or "").strip()
    dialogue = str(cl.get("dialogue") or "").strip()
    location = str(cl.get("location") or sc.get("location") or sc.get("title") or "").strip()
    cast = _norm_list(cl.get("cast") or sc.get("cast") or [])

    blob = f"{framing} {visual} {emotion}"
    closeup = bool(
        cl.get("is_closeup")
        or cl.get("mouth_closeup")
        or re.search(r"特写|大特写|close.?up|\bCU\b|近景脸|嘴|眼", blob, re.I)
    )

    bits: list[str] = []
    bits.append(_framing_zh(framing))

    look_bits = _cast_looks_zh(cast, locks)
    if look_bits:
        bits.append("主体：" + "、".join(look_bits))
    elif cast:
        bits.append("主体：" + "、".join(cast[:4]))

    if visual:
        bits.append("动作：" + visual)
    elif dialogue:
        bits.append(f"动作：角色反应，潜台词「{dialogue[:60]}」")
    else:
        bits.append("动作：主体清晰可读，空间关系明确")

    if location:
        bits.append("环境：" + location)
    if emotion:
        bits.append("情绪：" + emotion)

    if not re.search(r"光|影|灯|夜|雨|晨|昏|neon|light|shadow", blob, re.I):
        bits.append("自然光影")

    if closeup:
        bits.append("中性表情，闭嘴睁眼，首帧静帧")
    else:
        bits.append("闭嘴首帧，姿势稳定")

    if style_label:
        bits.append(str(style_label).strip())
    suf = str(style_suffix or "").strip()
    if suf and suf not in "，".join(bits):
        bits.append(suf)

    out = "，".join(b for b in bits if b)
    if is_shell_flux_prompt(out):
        out = (
            f"{_framing_zh(framing)}，"
            f"主体：{('、'.join(cast[:2]) if cast else '角色')}，"
            f"动作：{visual or '清晰主体与空间关系'}，"
            f"环境：{location or '故事场景'}，闭嘴首帧"
        )
    return out


def fill_episode_flux_prompts(
    episode: dict,
    *,
    locks: dict | None = None,
    style_label: str = "",
    style_suffix: str = "",
    refill_shells: bool = True,
) -> dict:
    """为本集各片补全 / 重写空壳 flux_prompt；分片时自动绑角色/场景。"""
    ep = dict(episode)
    scenes_out = []
    for sc in ep.get("scenes") or []:
        sc2 = dict(sc)
        sc_cast = _norm_list(sc2.get("cast") or [])
        sc_loc = str(sc2.get("location") or sc2.get("title") or "").strip()
        clips_out = []
        for cl in sc2.get("clips") or []:
            cl2 = dict(cl)
            # 分片自动绑：缺则从场次继承，可手改后保存覆盖
            if not _norm_list(cl2.get("cast")) and sc_cast:
                cl2["cast"] = list(sc_cast)
            if not str(cl2.get("location") or "").strip() and sc_loc:
                cl2["location"] = sc_loc
            cur = str(cl2.get("flux_prompt") or "").strip()
            need = (not cur) or (refill_shells and is_shell_flux_prompt(cur))
            if need:
                fp = build_flux_prompt(
                    cl2,
                    scene=sc2,
                    style_label=style_label,
                    style_suffix=style_suffix,
                    locks=locks,
                    force=True,
                )
                cl2["flux_prompt"] = fp
                old_p = str(cl2.get("prompt") or "").strip()
                if (not old_p) or is_shell_flux_prompt(old_p):
                    cl2["prompt"] = fp
            clips_out.append(cl2)
        sc2["clips"] = clips_out
        scenes_out.append(sc2)
    ep["scenes"] = scenes_out
    return ep

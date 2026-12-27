"""首帧换脸（storyboard ReActor）入 H3 队列前的身份/质量门控。

规则：
  - 首帧 ReActor 必须在 H3 入队前完成并通过 identity_gate（cos >= 0.55）；
  - 未通过的镜头不送 H3，待重抽/重换后再入队；
  - 明确失败/跳过（reactor_status=skipped 或 identity_gate.ok=false）一律拦截；
  - 老流程仅 FLUX IP-Adapter 未走 ReActor 的镜头标记 legacy_ip_adapter_only 放行，保持历史批次兼容；
  - 跳过原因统一写入 reactor_status / skipped_reason，供 render_meta 原样记录。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DEFAULT_IDENTITY_MIN = 0.55


def _read_meta(storyboard_path: str | Path) -> dict[str, Any]:
    p = Path(storyboard_path)
    meta_path = p.with_suffix(".meta.json")
    if not meta_path.is_file():
        return {}
    try:
        d = json.loads(meta_path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _refs_from_meta(meta: dict[str, Any], refs: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    if refs:
        return [r for r in refs if isinstance(r, dict) and (r.get("path") or r.get("ref_path"))]
    out: list[dict[str, Any]] = []
    # 老/新流程的 ReActor 换脸记录里带完整 swaps（含 ref / name），优先于单个 face_ref
    swap = meta.get("face_swap")
    if isinstance(swap, dict):
        for sw in swap.get("swaps") or []:
            if isinstance(sw, dict) and sw.get("ref"):
                out.append({"name": sw.get("name") or Path(str(sw["ref"])).stem, "path": str(sw["ref"])})
        if out:
            return out
    for key in ("face_refs", "refs"):
        for r in meta.get(key) or []:
            if isinstance(r, dict) and (r.get("path") or r.get("ref_path")):
                out.append({"name": r.get("name") or Path(str(r.get("path") or r.get("ref_path"))).stem, "path": str(r.get("path") or r.get("ref_path"))})
    if not out:
        fr = meta.get("face_ref")
        if isinstance(fr, str) and fr:
            out.append({"name": Path(fr).stem, "path": fr})
        elif isinstance(fr, list):
            for x in fr:
                if isinstance(x, str) and x:
                    out.append({"name": Path(x).stem, "path": x})
                elif isinstance(x, dict) and x.get("path"):
                    out.append({"name": x.get("name") or Path(str(x["path"])).stem, "path": str(x["path"])})
    return out


def storyboard_swap_ready(
    clip_or_storyboard: dict[str, Any] | str | Path,
    *,
    refs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """判断某个镜头首帧是否已完成 ReActor 且过身份门控。

    返回 {ready, reactor_status, skipped_reason, identity_ok, min_sim, source}。
    """
    if isinstance(clip_or_storyboard, dict):
        sb = clip_or_storyboard.get("storyboard") or clip_or_storyboard.get("first_frame") or ""
        if not sb:
            assets = clip_or_storyboard.get("assets") or {}
            sb = assets.get("storyboard") or assets.get("first_frame") or ""
        inline_meta = clip_or_storyboard.get("storyboard_meta") or {}
    else:
        sb = str(clip_or_storyboard)
        inline_meta = {}
    if not sb:
        return {
            "ready": False,
            "reactor_status": "missing_storyboard",
            "skipped_reason": "storyboard_missing",
            "identity_ok": False,
            "min_sim": None,
            "source": "introspect",
        }
    disk_meta = _read_meta(sb)
    meta = {**inline_meta, **disk_meta} if (inline_meta or disk_meta) else {}
    reactor_status = str(meta.get("reactor_status") or "")
    skipped_reason = str(meta.get("skipped_reason") or "")
    ig = meta.get("identity_gate") or {}
    min_sim = ig.get("min_score", ig.get("min_sim", meta.get("min_sim")))
    need_swap = meta.get("face_swap_required")

    # 1) 明确跳过/失败 → 拦截
    if reactor_status in ("skipped", "waiting_for_gpu", "failed_identity_gate"):
        return {
            "ready": False,
            "reactor_status": reactor_status,
            "skipped_reason": skipped_reason or reactor_status,
            "identity_ok": False,
            "min_sim": min_sim,
            "source": "meta",
        }
    if ig.get("ok") is False or ig.get("passed") is False:
        return {
            "ready": False,
            "reactor_status": reactor_status or "failed_identity_gate",
            "skipped_reason": skipped_reason or str(ig.get("skipped_reason") or "identity_gate_failed"),
            "identity_ok": False,
            "min_sim": min_sim,
            "source": "meta",
        }
    # 2) 显式身份门控通过 → 放行
    if ig.get("ok") is True or ig.get("passed") is True:
        return {
            "ready": True,
            "reactor_status": reactor_status or "swapped_verified",
            "skipped_reason": "",
            "identity_ok": True,
            "min_sim": min_sim,
            "source": "meta",
        }
    if reactor_status in ("swapped", "swapped_verified", "partial") and min_sim is not None:
        ok = float(min_sim) >= DEFAULT_IDENTITY_MIN
        return {
            "ready": ok,
            "reactor_status": reactor_status if ok else "failed_identity_gate",
            "skipped_reason": "" if ok else f"identity_below_threshold:{float(min_sim):.3f}",
            "identity_ok": ok,
            "min_sim": min_sim,
            "source": "meta_min_score",
        }
    # 3) 已做 ReActor 但缺门控记录 → 现场跑 CPU identity_gate 补齐
    swap_done = bool(meta.get("face_swap_applied") or (isinstance(meta.get("face_swap"), dict) and meta["face_swap"].get("ok")))
    if swap_done:
        # 历史批次兼容：老流程（未标记 face_swap_required、也没有新门控字段）的首帧是此前流水线
        # 已验收通过的图，不能重启 H3 时为了补跑身份门控把它们整批拦掉（老 meta 的 face_ref
        # 可能只记了 1 个参考，现场重跑会误报 face_count_mismatch）。只对新流程/显式要求严格要求。
        if need_swap is not True and not reactor_status and not ig:
            return {
                "ready": True,
                "reactor_status": "legacy_face_swap_ok",
                "skipped_reason": "",
                "identity_ok": True,
                "min_sim": min_sim,
                "source": "legacy_meta",
            }
        rlist = _refs_from_meta(meta, refs)
        if rlist:
            try:
                from app.video.vision_guard import identity_gate

                res = identity_gate(sb, rlist, threshold=DEFAULT_IDENTITY_MIN)
                ok = bool(res.get("ok") or res.get("passed"))
                score = res.get("min_score", res.get("min_sim"))
                return {
                    "ready": ok,
                    "reactor_status": "swapped_verified" if ok else "failed_identity_gate",
                    "skipped_reason": "" if ok else ",".join(str(x) for x in (res.get("reasons") or [])) or "identity_gate_failed",
                    "identity_ok": ok,
                    "min_sim": score,
                    "source": "live_identity_gate",
                    "gate": res,
                }
            except Exception as exc:
                return {
                    "ready": False,
                    "reactor_status": "failed_identity_gate",
                    "skipped_reason": f"identity_gate_error:{type(exc).__name__}",
                    "identity_ok": False,
                    "min_sim": None,
                    "source": "live_error",
                }
        return {
            "ready": False,
            "reactor_status": "pending_identity_gate",
            "skipped_reason": "identity_gate_missing",
            "identity_ok": False,
            "min_sim": min_sim,
            "source": "meta",
        }
    # 4) 新流程要求首帧必须换脸但还没换 → 拦截
    if need_swap is True:
        return {
            "ready": False,
            "reactor_status": "pending_first_frame_swap",
            "skipped_reason": "first_frame_swap_not_done",
            "identity_ok": False,
            "min_sim": min_sim,
            "source": "meta",
        }
    # 5) 老流程：仅 FLUX IP-Adapter，无 ReActor 记录，历史兼容放行
    return {
        "ready": True,
        "reactor_status": "legacy_ip_adapter_only",
        "skipped_reason": "",
        "identity_ok": bool(meta.get("ip_adapter_applied")),
        "min_sim": meta.get("face_match"),
        "source": "legacy_meta",
    }


def annotate_storyboard_meta(
    storyboard_path: str | Path,
    *,
    reactor_status: str,
    skipped_reason: str = "",
    identity_gate: dict[str, Any] | None = None,
    swap_stage: str = "first_frame",
    gate: dict[str, Any] | None = None,
    face_swap_required: bool | None = None,
) -> dict[str, Any]:
    """把首帧换脸结果写回 storyboard.meta.json（保留其它字段），供入队门控与 render_meta 读取。"""
    p = Path(storyboard_path)
    meta_path = p.with_suffix(".meta.json")
    meta = _read_meta(p)
    meta["reactor_status"] = reactor_status
    meta["skipped_reason"] = skipped_reason
    meta["face_swap_stage"] = swap_stage
    if face_swap_required is not None:
        meta["face_swap_required"] = bool(face_swap_required)
    if identity_gate is not None:
        meta["identity_gate"] = identity_gate
    if gate is not None:
        meta["reactor_gate"] = gate
    tmp = meta_path.with_name(meta_path.name + ".tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(meta_path)
    return meta

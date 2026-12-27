"""ComfyUI ReActor 换脸 —— 多人同框的正解。

为什么不在 Flux 阶段硬塞两张脸：
- `ApplyIPAdapterFlux` 只有一路 `image` 输入（`is_input_list=false`），
  串两个 IP-Adapter 会把两张脸混成「双胞胎 / 缝合怪」；
- 正确做法是「Flux 只画动作，脸由 ReActor 按画面位置逐一替换」，
  100% 不串脸，也 100% 保持同一画风。

本模块只做两件事：
1. 探测 ComfyUI 里有没有装 ReActor（没装就给安装指引，绝不假装换过脸）；
2. 按 `/object_info` 动态拼工作流（节点参数随 ReActor 版本变化，不写死）。

换脸顺序约定：`cast` 顺序 = 画面从左到右，`input_faces_index` 取 0、1、2…
"""

from __future__ import annotations

import json
import os
import time
import urllib.request
from pathlib import Path
from typing import Any

# 不同版本 / 分支的类名。优先 Opt 版：它能把「脸位排序」显式设成 left-right，
# 而基础版 ReActorFaceSwap 写死 large-small（按脸面积降序）——OTS 镜头里前景大脸
# 会被排到 index 0，导致主角和前景人物的脸互换。
REACTOR_NODE_CANDIDATES = ("ReActorFaceSwapOpt", "ReActorFaceSwap", "ReActor_FaceSwap")

# Opt 版通过 ReActorOptions 节点传脸位参数，基础版走扁平字段
_OPTIONS_NODE = "ReActorOptions"

INSTALL_COMMANDS = (
    "cd ${AI_VIDEO_COMFYUI_ROOT:-/data5/ComfyUI}/custom_nodes && "
    "git clone https://github.com/Gourieff/ComfyUI-ReActor.git && "
    "cd ComfyUI-ReActor && python -m pip install -r requirements.txt"
)

_INFO_CACHE: dict[str, dict[str, Any]] = {"at": 0.0, "node": "", "info": {}}


def _base_url(base: str | None = None) -> str:
    if base:
        return base.rstrip("/")
    try:
        from app.video.flux_adapter import comfy_base_url

        return comfy_base_url()
    except Exception:
        return (
            os.environ.get("COMFYUI_URL")
            or os.environ.get("AI_VIDEO_COMFYUI")
            or "http://127.0.0.1:8188"
        ).rstrip("/")


def _object_info(node: str, base: str, *, timeout: float = 4.0) -> dict:
    try:
        with urllib.request.urlopen(f"{base}/object_info/{node}", timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        return data or {}
    except Exception:
        return {}


def reactor_info(base: str | None = None, *, ttl: float = 30.0) -> dict:
    """返回 {'node': 类名, 'info': {...}}；没装返回 {}。结果缓存 30 秒。"""
    now = time.time()
    if _INFO_CACHE["info"] and now - float(_INFO_CACHE["at"]) < ttl:
        return {"node": _INFO_CACHE["node"], "info": _INFO_CACHE["info"]}
    base = _base_url(base)
    for name in REACTOR_NODE_CANDIDATES:
        info = _object_info(name, base)
        if info.get(name):
            _INFO_CACHE.update({"at": now, "node": name, "info": info[name]})
            return {"node": name, "info": info[name]}
    _INFO_CACHE.update({"at": now, "node": "", "info": {}})
    return {}


def face_swap_available(base: str | None = None) -> bool:
    return bool(reactor_info(base).get("node"))


def install_hint() -> str:
    return (
        "多人同框需要 ComfyUI ReActor 换脸节点（Flux 只画动作、脸按位置替换）。"
        "未检测到 ReActorFaceSwap，请安装后重启 ComfyUI：\n"
        f"  {INSTALL_COMMANDS}\n"
        "不想自动装也可以先设 AI_VIDEO_MULTI_STRICT=0 让队列跑完（画面会标记 multi_person_degraded）。"
    )


# --- 工作流拼装 ---------------------------------------------------------------

# 这些大写 token 是「值类型」而非「节点连线类型」，不能当成必须接节点
_PRIMITIVE_TYPES = {"BOOLEAN", "INT", "FLOAT", "STRING"}


def _wire_spec(spec: list | None) -> bool:
    """该输入是不是必须接节点（IMAGE/MASK/LATENT/FACE_MODEL…）。"""
    if not isinstance(spec, list) or not spec:
        return False
    head = spec[0]
    if isinstance(head, list):  # combo 下拉框
        return False
    token = str(head)
    if token in _PRIMITIVE_TYPES:
        return False
    return token.isupper()


def _default_value(spec: list | None) -> Any:
    if not isinstance(spec, list) or not spec:
        return ""
    head = spec[0]
    opts = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
    if isinstance(head, list):
        return head[0] if head else ""
    if head == "BOOLEAN":
        return bool(opts.get("default", True))
    if head in {"INT", "FLOAT"}:
        return opts.get("default", 0)
    if head == "STRING":
        return opts.get("default", "")
    return opts.get("default", "")


# 语义化覆盖：只在节点确有该字段时生效
_OVERRIDES_BASE = {
    "enabled": True,
    "source_faces_index": "0",
    "source_faces_order": "left-right",
    "input_faces_order": "left-right",
    "detect_gender_input": "no",
    "detect_gender_source": "no",
    "console_log_level": 1,
    "face_restore_visibility": 1.0,
    "codeformer_weight": 0.4,
}

# OTS / 双人同框必须从左到右数脸，与 cast 顺序对齐
FACES_ORDER = "left-right"


def _options_inputs(sw: dict[str, Any], idx: int) -> dict[str, Any]:
    """ReActorOptions 节点的入参：脸位 + 排序 + 日志级别。"""
    return {
        "input_faces_order": FACES_ORDER,
        "input_faces_index": str(sw.get("input_faces_index", idx)),
        "detect_gender_input": "no",
        "source_faces_order": FACES_ORDER,
        "source_faces_index": str(sw.get("source_faces_index", 0)),
        "detect_gender_source": "no",
        "console_log_level": 1,
        "restore_swapped_only": True,
    }


def build_reactor_workflow(
    *,
    image_name: str,
    swaps: list[dict[str, Any]],
    base: str | None = None,
    filename_prefix: str = "panel_reactor",
) -> dict:
    """Flux 结果 + N 个角色参考图 → 依次按 input_faces_index 替换。

    swaps: [{"source_name": "face_liming.png", "input_faces_index": 0}, ...]
    """
    info = reactor_info(base)
    node_name = info.get("node")
    if not node_name:
        raise RuntimeError(install_hint())

    spec = info.get("info") or {}
    required = dict((spec.get("input") or {}).get("required") or {})
    optional = dict((spec.get("input") or {}).get("optional") or {})
    fields = {**optional, **required}

    wf: dict[str, Any] = {
        "10": {"class_type": "LoadImage", "inputs": {"image": image_name}},
    }

    prev: list | None = ["10", 0]
    use_options = node_name.endswith("Opt")
    for i, sw in enumerate(swaps):
        src_id = f"1{i + 1}"  # 11,12,…（10 是 Flux 成图）
        wf[src_id] = {"class_type": "LoadImage", "inputs": {"image": sw.get("source_name")}}
        opt_ref: list | None = None
        if use_options:
            opt_id = f"3{i + 1}"  # 31,32,… 每步一份脸位配置
            wf[opt_id] = {"class_type": _OPTIONS_NODE, "inputs": _options_inputs(sw, i)}
            opt_ref = [opt_id, 0]
        swap_id = f"2{i + 1}"  # 21,22,…（逐张脸串行替换）
        inputs: dict[str, Any] = {}
        for key, field_spec in fields.items():
            if key in {"input_image"}:
                inputs[key] = prev
            elif key in {"source_image"}:
                inputs[key] = [src_id, 0]
            elif key in {"options"} and opt_ref is not None:
                inputs[key] = opt_ref
            elif key in {"input_faces_index"}:
                inputs[key] = str(sw.get("input_faces_index", i))
            elif key in {"source_faces_index"}:
                inputs[key] = str(sw.get("source_faces_index", 0))
            elif key in _OVERRIDES_BASE and not _wire_spec(field_spec):
                inputs[key] = _OVERRIDES_BASE[key]
            elif _wire_spec(field_spec):
                continue  # 不认识的必需节点输入留空（ComfyUI 会明确报缺参）
            else:
                inputs[key] = _default_value(field_spec)
        wf[swap_id] = {"class_type": node_name, "inputs": inputs}
        prev = [swap_id, 0]

    wf["90"] = {
        "class_type": "SaveImage",
        "inputs": {"images": prev, "filename_prefix": filename_prefix},
    }
    return wf


def swap_faces_in_image(
    path: Path,
    *,
    swaps: list[dict[str, Any]],
    base: str | None = None,
    timeout: float = 600.0,
    tag: str = "swap",
    gate: bool = True,
    expected_faces: int | None = None,
    swap_stage: str = "first_frame",
    gpu_lock_holder: str | None = None,
    gpu_wait: bool = True,
    gpu_timeout: float | None = None,
    min_face_h_ratio: float | None = None,
    max_yaw: float | None = None,
) -> dict:
    """对已生成的图就地换脸。swaps: [{"ref_path": Path, "input_faces_index": 0}, ...]

    固化规则：
      - 换前过 reactor_gate（face_count / 脸高 >= 0.18 / |yaw| < 35°），不合格跳过并记 skipped_reason；
      - 必须拿到全局 GPU 互斥锁才启动 ReActor；H3 去噪/decode 期间排队 waiting_for_gpu；
      - 默认走首帧阶段 swap_stage="first_frame"；成片逐帧修复传 swap_stage="post_clip"。
    """
    import os as _os

    from app.video.comfy_control import ensure_comfy_running
    from app.video.gpu_lock import acquire_gpu
    from app.video.flux_adapter import _comfy_submit_and_fetch, _comfy_upload_image
    from app.video.reactor_gate import (
        REACTOR_MAX_YAW_DEG,
        REACTOR_MIN_FACE_H_RATIO,
        gate_for_swap,
        resolve_min_face_h_ratio,
    )

    path = Path(path)
    base = _base_url(base)
    if not path.is_file():
        raise RuntimeError(f"换脸输入图不存在：{path}")
    if not swaps:
        return {"ok": False, "error": "no_swaps", "message": "没有需要替换的脸"}

    # ── 1) ReActor 前检脸（纯 CPU，可在等待 GPU 前完成） ──
    gate_res: dict[str, Any] = {}
    if gate:
        gate_res = gate_for_swap(
            str(path),
            swaps=swaps,
            expected_faces=expected_faces,
            min_face_h_ratio=(
                resolve_min_face_h_ratio(swap_stage, expected_faces if expected_faces is not None else len(swaps))
                if min_face_h_ratio is None
                else float(min_face_h_ratio)
            ),
            max_yaw=REACTOR_MAX_YAW_DEG if max_yaw is None else float(max_yaw),
        )
        if not gate_res.get("ok_to_swap"):
            return {
                "ok": False,
                "skipped": True,
                "route": "reactor-face-swap",
                "reactor_status": "skipped",
                "skipped_reason": str(gate_res.get("skipped_reason") or "gate_rejected"),
                "swap_stage": swap_stage,
                "gate": gate_res,
                "path": str(path),
            }
        allowed = set(int(x) for x in (gate_res.get("allowed_indices") or []))
    else:
        allowed = None

    # ── 2) 全局 GPU 互斥锁：H3 占用时排队 waiting_for_gpu，不启动 ComfyUI 提交 ──
    holder = gpu_lock_holder or f"reactor:{tag}"
    if gpu_timeout is None:
        try:
            gpu_timeout = float(_os.environ.get("AI_VIDEO_GPU_WAIT_SEC", "7200"))
        except Exception:
            gpu_timeout = 7200.0
    lease = acquire_gpu(holder, reason=f"reactor-face-swap:{tag}", wait=bool(gpu_wait), timeout=gpu_timeout)
    if lease is None:
        return {
            "ok": False,
            "waiting_for_gpu": True,
            "reactor_status": "waiting_for_gpu",
            "skipped_reason": "gpu_busy_timeout" if gpu_wait else "gpu_busy",
            "swap_stage": swap_stage,
            "gate": gate_res,
            "path": str(path),
        }
    try:
        started = ensure_comfy_running()
        if not started.get("ok"):
            return {
                "ok": False,
                "error": "comfy_not_available",
                "detail": started,
                "reactor_status": "comfy_unavailable",
                "skipped_reason": "comfy_not_available",
                "swap_stage": swap_stage,
                "gate": gate_res,
                "path": str(path),
            }
        image_name = _comfy_upload_image(base, path, f"reactor_in_{tag}{path.suffix.lower() or '.png'}")
        payload: list[dict[str, Any]] = []
        applied: list[dict[str, Any]] = []
        skipped_faces: list[dict[str, Any]] = list(gate_res.get("skipped_faces") or [])
        for i, sw in enumerate(swaps):
            face_idx = int(sw.get("input_faces_index", i))
            if allowed is not None and face_idx not in allowed:
                continue
            ref = Path(sw.get("ref_path") or "")
            if not ref.is_file():
                applied.append({"index": i, "skipped": "ref_missing", "ref": str(ref)})
                skipped_faces.append({"index": face_idx, "reason": "ref_missing"})
                continue
            up = _comfy_upload_image(base, ref, f"reactor_src_{tag}_{i}{ref.suffix.lower() or '.png'}")
            payload.append({"source_name": up, "input_faces_index": face_idx})
            applied.append({"index": i, "ref": str(ref), "name": sw.get("name"), "input_faces_index": face_idx})
        if not payload:
            return {
                "ok": False,
                "skipped": True,
                "route": "reactor-face-swap",
                "reactor_status": "skipped",
                "skipped_reason": str(gate_res.get("skipped_reason") or "no_ref_uploaded"),
                "swaps": applied,
                "swap_stage": swap_stage,
                "gate": gate_res,
                "path": str(path),
            }

        wf = build_reactor_workflow(
            image_name=image_name, swaps=payload, base=base, filename_prefix=f"panel_reactor_{tag}"
        )
        tmp = path.with_name(path.stem + "_swap" + path.suffix)
        _comfy_submit_and_fetch(base=base, workflow=wf, path=tmp, timeout=timeout, tag=f"reactor-{tag}")
        if not tmp.is_file() or tmp.stat().st_size < 800:
            raise RuntimeError("ReActor 换脸没有产出有效图片")
        _os.replace(tmp, path)
        partial = bool(skipped_faces) or str(gate_res.get("reactor_status") or "") == "partial"
        return {
            "ok": True,
            "route": "reactor-face-swap",
            "node": reactor_info(base).get("node"),
            "swaps": applied,
            "path": str(path),
            "reactor_status": "partial" if partial else (str(gate_res.get("reactor_status") or "swapped")),
            "skipped_reason": str(gate_res.get("skipped_reason") or ""),
            "skipped_faces": skipped_faces,
            "swap_stage": swap_stage,
            "gate": gate_res,
            "gpu_waited_sec": getattr(lease, "waited_sec", 0.0),
        }
    finally:
        lease.release()

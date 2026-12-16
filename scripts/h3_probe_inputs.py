#!/usr/bin/env python3
"""提交前预检：把工作流每个节点的入参按 ComfyUI 的真实规则展开，核对 execute 签名。

为什么需要它
------------
ComfyUI 的 `/prompt` 校验只看「必填项在不在、值在不在候选列表里」。像
Autogrow 这种动态输入，校验阶段对多余的扁平键是**静默忽略**的，直到执行
才抛 `got an unexpected keyword argument`——而那时往往已经占着显卡跑了几分钟。

这个脚本用 ComfyUI 自己的 get_finalized_class_inputs + build_nested_inputs
把入参还原成最终传给 execute 的 kwargs，再用 inspect 比对签名，纯 CPU、
不占显存、不入队。

必须用 ComfyUI 的 Python 运行（需要能 import comfy）：
  /data5/ai-video-torch26/bin/python scripts/h3_probe_inputs.py

工作流从 stdin 读（JSON），或由 --build 用默认参数现场构造。
"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import sys
from pathlib import Path

COMFY_ROOT = Path("/data5/ComfyUI")
if str(COMFY_ROOT) not in sys.path:
    sys.path.insert(0, str(COMFY_ROOT))

from comfy_api.latest import _io  # noqa: E402


def load_node_classes() -> dict:
    """收集全部 v3 扩展节点。

    H3 及其它新节点不是注册在 nodes.NODE_CLASS_MAPPINGS 里的，而是各
    comfy_extras 模块通过 `comfy_entrypoint()` 暴露出来。这里把 comfy_extras
    下所有带该入口的模块都扫一遍，否则 RandomNoise / SaveVideo / H3 这些
    都会被误判成「未知节点」。
    """
    import importlib
    import pkgutil

    import nodes as comfy_nodes
    import comfy_extras as extras_pkg

    classes = dict(getattr(comfy_nodes, "NODE_CLASS_MAPPINGS", {}))
    for info in pkgutil.iter_modules(extras_pkg.__path__):
        name = f"comfy_extras.{info.name}"
        try:
            mod = importlib.import_module(name)
        except Exception:
            continue
        entry = getattr(mod, "comfy_entrypoint", None)
        if entry is None:
            continue
        try:
            ext = asyncio.run(entry())
            for n in asyncio.run(ext.get_node_list()):
                try:
                    classes[n.define_schema().node_id] = n
                except Exception:
                    continue
        except Exception:
            continue
    return classes


def check_workflow(wf: dict, classes: dict) -> list[str]:
    errors: list[str] = []
    for nid, node in wf.items():
        ct = node.get("class_type")
        cls = classes.get(ct)
        if cls is None:
            errors.append(f"[{nid}] 未知节点类型 {ct}")
            continue
        inputs = node.get("inputs") or {}
        if not issubclass(cls, _io._ComfyNodeBaseInternal):
            continue  # v1 节点签名是 **kwargs，无需检查
        try:
            ci, _hidden, v3 = _io.get_finalized_class_inputs(cls.INPUT_TYPES(), inputs)
            kwargs = _io.build_nested_inputs(dict(inputs), v3)
        except Exception as exc:
            errors.append(f"[{nid} {ct}] 入参展开失败：{exc}")
            continue

        fn = getattr(cls, "execute", None) or getattr(cls, "execute_", None)
        if fn is None:
            errors.append(f"[{nid} {ct}] 没有 execute 方法")
            continue
        sig = inspect.signature(fn)
        params = set(sig.parameters)
        accepts_kwargs = any(p.kind == p.VAR_KEYWORD for p in sig.parameters.values())
        if accepts_kwargs:
            continue
        extra = sorted(set(kwargs) - params)
        if extra:
            errors.append(
                f"[{nid} {ct}] execute 不接受这些关键字：{extra}（签名允许：{sorted(params)}）"
            )
    return errors


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workflow", default="", help="工作流 JSON 文件；省略则从 stdin 读")
    args = ap.parse_args()

    # 注意：必须以 ComfyUI 目录为工作目录运行。ComfyUI 自己的 nodes.py 里
    # `from app import governance`，如果 cwd 在项目根目录，会先命中我们项目的
    # app 包（没有 governance），直接 ImportError。
    if args.workflow:
        wf = json.loads(Path(args.workflow).read_text(encoding="utf-8"))
    else:
        wf = json.load(sys.stdin)

    classes = load_node_classes()
    errors = check_workflow(wf, classes)
    if errors:
        print("INPUT_PROBE_FAIL")
        for e in errors:
            print("  -", e)
        return 1
    print(f"INPUT_PROBE_OK 节点 {len(wf)} 个，入参与 execute 签名全部对得上")
    return 0


if __name__ == "__main__":
    sys.exit(main())

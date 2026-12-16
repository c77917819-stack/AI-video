#!/usr/bin/env python3
"""H3 量化工作流自检：先只验证结构，再（可选）真跑一小段。

为什么要分两步
--------------
H3 一次推理要吃掉 45G 显存、几十秒到几分钟。如果工作流本身写错（节点名、
输入形状、动态下拉值形状），等跑完才报错代价太大。

ComfyUI 的 /prompt 会**先校验再入队**，校验不过直接返回 400 且不占用显存。
所以第一关故意把 unet_name 写成一个不存在的名字：这样一定校验失败、一定
不入队，但错误信息会同时暴露「其它节点有没有问题」。

  1) 结构校验（不占显存）：确认 SaveVideo / CreateVideo / AddGuide 参数形状对
  2) 真实推理（--run）：用真权重跑 124 帧（5s）最小样片

用法：
  python scripts/h3_selftest.py            # 仅结构校验
  python scripts/h3_selftest.py --run      # 结构 OK 后真跑一段
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.video import h3_comfy  # noqa: E402


def post_prompt(wf: dict) -> tuple[int, dict]:
    req = urllib.request.Request(
        h3_comfy.comfy_base_url() + "/prompt",
        data=json.dumps({"prompt": wf, "client_id": "h3-selftest"}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(body)
        except Exception:
            return exc.code, {"raw": body[:1500]}


def summarize(err: dict) -> list[str]:
    out: list[str] = []
    for node_id, node in (err.get("node_errors") or {}).items():
        ct = node.get("class_type")
        for e in node.get("errors") or []:
            out.append(f"  [{node_id} {ct}] {e.get('type')}: {e.get('message')} | {e.get('details')}")
    for e in err.get("error", {}).get("errors") or []:
        out.append(f"  [global] {e.get('type')}: {e.get('message')} | {e.get('details')}")
    if not out:
        out.append("  " + json.dumps(err, ensure_ascii=False)[:1200])
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", action="store_true", help="结构 OK 后真跑一段 5s 样片")
    ap.add_argument("--image", default="", help="首帧图；不给就自动找一张")
    ap.add_argument("--audio", default="", help="TTS 音频；不给就自动找一段")
    ap.add_argument("--seconds", type=float, default=5.0)
    args = ap.parse_args()

    st = h3_comfy.quant_status()
    print(f"量化权重：ready={st['ready']} root={st['root']}")
    for role, meta in (st.get("files") or {}).items():
        flag = "✓" if meta["ok"] else "·"
        print(f"  {flag} {role:10} {meta['pct']:>5}%  {meta['bytes']}/{meta['want']}")
    if not st.get("ready"):
        print(f"! 权重未齐，缺：{st.get('missing')}")
        return 2
    if not h3_comfy.comfy_online():
        print(f"! ComfyUI 不在线（{h3_comfy.comfy_base_url()}），先跑 scripts/h3_switch.sh video")
        return 2

    frames = h3_comfy.snap_frames(args.seconds)
    # 先把真实素材推进 input 目录：否则 LoadImage / LoadAudio 会因名字不在下拉
    # 列表里报 value_not_in_list，和「故意写坏的 unet_name」混在一起难分辨。
    img = Path(args.image) if args.image else _find_image()
    aud = Path(args.audio) if args.audio else _find_audio()
    img_name = h3_comfy.push_input(img)
    aud_name = h3_comfy.push_input(aud)
    print(f"素材：{img.name} → {img_name}；{aud.name} → {aud_name}")

    wf = h3_comfy.build_workflow(
        image_name=img_name,
        audio_name=aud_name,
        prompt="a person talking to camera, natural lip sync",
        width=768,
        height=1344,
        frames=frames,
        seed=1,
    )
    # 故意写坏 unet_name：保证校验失败、绝不入队，只借错误列表检查其它节点
    wf["1"]["inputs"]["unet_name"] = "__nonexistent_probe__.safetensors"

    print("\n[1/2] 结构校验（不会入队）…")
    code, err = post_prompt(wf)
    lines = summarize(err)
    real = [ln for ln in lines if "unet_name" not in ln and "nonexistent" not in ln]
    if real:
        print("✗ 除了预期的 unet_name 以外还有问题：")
        print("\n".join(real))
        return 1
    print("✓ 结构校验通过（只报了我们故意写坏的 unet_name）：")
    print("\n".join(lines))

    print("\n[2/3] 入参签名预检（ComfyUI 进程内，不占显存）…")
    import subprocess
    import tempfile

    probe_wf = dict(wf)
    probe_wf["1"] = {
        "class_type": "UNETLoader",
        "inputs": {
            "unet_name": h3_comfy.quant_status()["files"]["unet"]["rel"].split("/")[-1],
            "weight_dtype": "default",
        },
    }
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
        json.dump(probe_wf, fh, ensure_ascii=False)
        probe_path = fh.name
    probe_py = "/data5/ai-video-torch26/bin/python"
    probe = subprocess.run(
        [probe_py, str(ROOT / "scripts" / "h3_probe_inputs.py"), "--workflow", probe_path],
        cwd="/data5/ComfyUI",  # 必须在 ComfyUI 目录下跑，否则它 import 到我们项目的 app 包
        capture_output=True,
        text=True,
        timeout=600,
    )
    probe_out = (probe.stdout or "") + (probe.stderr or "")
    if "INPUT_PROBE_OK" not in probe_out:
        print("✗ 入参签名预检失败：")
        print("\n".join(ln for ln in probe_out.splitlines() if "INPUT_PROBE" in ln or ln.strip().startswith("-")))
        return 1
    print("✓ 入参签名预检通过")

    if not args.run:
        print("\n结构没问题。要真跑样片加 --run（会独占显存几十秒到几分钟）。")
        return 0

    print("\n[3/3] 真实推理 …")
    res = h3_comfy.generate(
        img,
        aud,
        Path("/data4/h3_selftest.mp4"),
        prompt="a person talking to camera, natural lip sync",
        seconds=args.seconds,
        seed=7,
        width=768,
        height=1344,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def _find_image() -> Path:
    for pat in ("*.png", "*.jpg"):
        for p in sorted(Path("/data4").rglob(pat))[:400]:
            if p.stat().st_size > 20_000:
                return p
    raise SystemExit("找不到可用首帧图，请用 --image 指定")


def _find_audio() -> Path:
    for pat in ("*.wav", "*.mp3"):
        for p in sorted(Path("/data4").rglob(pat))[:400]:
            if p.stat().st_size > 4_000:
                return p
    raise SystemExit("找不到可用音频，请用 --audio 指定")


if __name__ == "__main__":
    raise SystemExit(main())

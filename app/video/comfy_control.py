"""ComfyUI 显存/进程控制：H3 重计算前卸载模型、清缓存；ReActor 需要时按需拉起。"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COMFY_URL = os.environ.get("COMFY_URL", "http://127.0.0.1:8188").rstrip("/")
SWITCH_SCRIPT = ROOT / "scripts" / "h3_switch.sh"


def _post(path: str, payload: dict | None = None, timeout: float = 15.0) -> tuple[bool, str]:
    url = COMFY_URL + path
    data = json.dumps(payload or {}).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return True, (r.read().decode("utf-8", "ignore") or "")[:200]
    except Exception as exc:
        return False, f"{type(exc).__name__}: {str(exc)[:160]}"


def comfy_up(timeout: float = 3.0) -> bool:
    try:
        with urllib.request.urlopen(COMFY_URL + "/system_stats", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def comfy_stats(timeout: float = 5.0) -> dict:
    try:
        with urllib.request.urlopen(COMFY_URL + "/system_stats", timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "ignore"))
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:120]}"}


def free_comfy_models(timeout: float = 15.0) -> dict:
    """让 ComfyUI 卸载已加载模型并清空显存缓存（不杀进程，重启快）。"""
    if not comfy_up(timeout=2.0):
        return {"ok": True, "skipped": "comfy_not_running"}
    ok, msg = _post("/free", {"unload_models": True, "free_memory": True}, timeout=timeout)
    if not ok:
        return {"ok": False, "error": msg}
    # 稍等显存归还
    time.sleep(0.8)
    st = comfy_stats()
    devs = st.get("devices") if isinstance(st, dict) else None
    vram_free = None
    if isinstance(devs, list) and devs:
        vram_free = devs[0].get("vram_free")
    return {"ok": True, "unload_models": True, "free_memory": True, "vram_free": vram_free}


def _comfy_pids() -> list[int]:
    """找出监听 ComfyUI 端口/运行 main.py 的进程号。"""
    pids: list[int] = []
    try:
        r = subprocess.run(["ss", "-ltnp"], capture_output=True, text=True, timeout=5)
        for line in (r.stdout or "").splitlines():
            if ":8188" in line and "pid=" in line:
                for chunk in line.split("pid=")[1:]:
                    num = ""
                    for ch in chunk:
                        if ch.isdigit():
                            num += ch
                        else:
                            break
                    if num:
                        pids.append(int(num))
    except Exception:
        pass
    if pids:
        return sorted(set(pids))
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            cmd = (p / "cmdline").read_bytes().decode("utf-8", "ignore")
        except Exception:
            continue
        if "ComfyUI" in cmd and "main.py" in cmd:
            pids.append(int(p.name))
    return sorted(set(pids))


def stop_comfy(wait_sec: float = 20.0) -> dict:
    """彻底停掉 ComfyUI 释放其全部显存占用（H3 80G 紧张时使用）。"""
    pids = _comfy_pids()
    if not pids:
        return {"ok": True, "stopped": []}
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except Exception:
            pass
    deadline = time.time() + wait_sec
    while time.time() < deadline:
        if not comfy_up(timeout=1.0):
            break
        time.sleep(0.5)
    still_up = comfy_up(timeout=1.0)
    return {"ok": not still_up, "stopped": pids, "still_up": still_up}


def ensure_comfy_running(timeout_sec: float = 240.0) -> dict:
    """ReActor 拿到 GPU 锁后若 ComfyUI 不在，按需拉起（h3_switch.sh video 切换）。"""
    if comfy_up(timeout=2.0):
        return {"ok": True, "started": False}
    if not SWITCH_SCRIPT.is_file():
        return {"ok": False, "started": False, "error": "switch_script_missing"}
    try:
        r = subprocess.run(["bash", str(SWITCH_SCRIPT), "video"], capture_output=True, text=True, timeout=timeout_sec)
    except Exception as exc:
        return {"ok": False, "started": False, "error": f"{type(exc).__name__}: {str(exc)[:160]}"}
    deadline = time.time() + 60.0
    while time.time() < deadline:
        if comfy_up(timeout=1.5):
            return {"ok": True, "started": True, "rc": r.returncode}
        time.sleep(1.0)
    return {"ok": False, "started": True, "rc": r.returncode, "error": "comfy_not_ready"}


def prepare_comfy_for_h3() -> dict:
    """H3 阶段开始前：卸载 ComfyUI 模型清缓存；可选彻底停进程（AI_VIDEO_COMFY_STOP_DURING_H3=1）。"""
    stop_flag = os.environ.get("AI_VIDEO_COMFY_STOP_DURING_H3", "0") not in ("0", "false", "False", "no", "")
    out = {"free": free_comfy_models()}
    if stop_flag:
        out["stop"] = stop_comfy()
    return out

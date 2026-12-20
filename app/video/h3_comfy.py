"""MiniMax-H3 Ref2VA / 对口型成片：ComfyUI 量化路径。

为什么要有这个模块
------------------
原来 `h3_worker.generate_ref2va()` 走 diffusers 全精度 modular 权重，实测
需要约 86.8 GiB **主机内存**（transformer_ref 62G + vae 9.8G + audio 0.6G
都要读进进程），本机只有 47G，物理上跑不起来，只能靠看门狗杀掉。

量化权重（Comfy-Org/MiniMax-H3）把这件事变成了可能：
  transformer w6a8      14.9 G
  text encoder int8     25.3 G
  video vae int8         2.6 G
  audio vae fp32         0.6 G
  turbo lora             1.8 G
ComfyUI 分阶段加载到显存，主机内存峰值远低于 diffusers 直载。

工作流参数照抄 ComfyUI 官方蓝图
`/data5/ComfyUI/blueprints/Image to Video (MiniMax H3).json`：
  res_multistep / simple / 4 步 / denoise 1 / lora strength 1 / 24fps。
不自己发明参数，避免「看起来跑了但画质不对」。

对口型怎么来
------------
`MiniMaxH3AddGuide` 可以把一段音频锚定到第 N 帧，音频经 audio_vae 编码后
进入 conditioning，于是嘴型跟着 TTS 波形走。这是原生音画联合建模，
不是后处理贴嘴。首帧用 Flux 出的定妆图，保证人物外观一致。
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ENGINE_ID = "h3_ref2va_comfy"

# 量化权重清单：角色 → (相对路径, 精确字节数)
# 字节数是 ModelScope 仓库返回的真实值，用来判断「下完了」而不是「文件存在」。
QUANT_FILES: dict[str, tuple[str, int]] = {
    "unet": ("diffusion_models/minimax_h3_ref2va_pruned_w6a8.safetensors", 15983746636),
    "clip": ("text_encoders/qwen3vl_32b_minimax_h3_int8_convrot.safetensors", 27141342152),
    "vae_audio": ("vae/minimax_h3_audio_vae_fp32.safetensors", 605254808),
    "lora": ("loras/minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors", 1956193000),
}

# 视频 VAE 有两个版本，按顺序取第一个完整的：
#
#   1) fp16（官方蓝图用的就是这个）——普通 fp16 解码，纯 PyTorch kernel
#   2) int8_convrot——体积小一半，但解码走 `detect_k_anchor` 这套 convrot
#      自定义 kernel，**要求 CUDA 13 运行时**。本机驱动 550.127.05 最高只到
#      CUDA 12.4，用它会在 VAEDecode 直接抛
#      「detect_k_anchor kernel launch failed: CUDA driver version is
#      insufficient for CUDA runtime version」——注意采样阶段是正常的，
#      只有最后解码这一步炸，很容易误以为是模型或工作流的问题。
#
# 所以这里默认优先 fp16：宁可多占 2.4G 磁盘和显存，也不碰 convrot。
VAE_VIDEO_CANDIDATES: list[tuple[str, int]] = [
    ("vae/minimax_h3_video_vae_fp16.safetensors", 5207808496),
    ("vae/minimax_h3_video_vae_int8_convrot.safetensors", 2811065184),
]

QUANT_ROOT_CANDIDATES = [
    Path(os.environ.get("AI_VIDEO_H3_QUANT") or ""),
    Path("/data4/MiniMax-H3-quant"),
    Path("/data5/MiniMax-H3-quant"),
]

FRAME_GRID_STEP = 17
FRAME_GRID_OFFSET = 5


def quant_root() -> Path | None:
    for p in QUANT_ROOT_CANDIDATES:
        if p and str(p) and (p / "diffusion_models").is_dir():
            return p.resolve()
    return None


def cuda_driver_version() -> tuple[int, int]:
    """读 NVIDIA 驱动版本，返回 (主, 次)。拿不到返回 (0, 0)。"""
    try:
        import subprocess

        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip().splitlines()
        if out:
            parts = out[0].strip().split(".")
            return int(parts[0]), int(parts[1]) if len(parts) > 1 else 0
    except Exception:
        pass
    return 0, 0


def convrot_supported() -> bool:
    """convrot 自定义 kernel 需要 CUDA 13 运行时；CUDA 13 需要 580+ 驱动。

    本机 550.127.05 只能到 CUDA 12.4，用 int8_convrot 的 VAE 会在解码时抛
    「detect_k_anchor kernel launch failed」。所以这里按驱动版本明确判定，
    不做「先试试看」——那要浪费掉一次完整的 4 分钟推理才在最后一步失败。
    """
    major, _minor = cuda_driver_version()
    return major >= 580


def _bytes_with_parts(path: Path) -> int:
    """文件已下字节：正式文件优先，否则累加 .parts 分片目录。

    下载器是「16 片并行下到 xxx.safetensors.parts/000.part…，全部齐了才拼成
    正式文件」。只看正式文件会让整个下载过程都显示 0%，状态完全不可信。
    """
    if path.is_file():
        return path.stat().st_size
    parts = path.with_name(path.name + ".parts")
    if parts.is_dir():
        total = 0
        for p in parts.glob("*.part"):
            try:
                total += p.stat().st_size
            except OSError:
                pass
        return total
    return 0


def pick_vae_video(root: Path | None = None) -> tuple[str, int, int] | None:
    """选视频 VAE：返回 (相对路径, 实际字节, 期望字节)，按 fp16 → int8 顺序。

    驱动不支持 convrot 时直接跳过 int8 版本——即使它已经下载完整。
    """
    root = root or quant_root()
    if root is None:
        return None
    allow_convrot = convrot_supported()
    for rel, want in VAE_VIDEO_CANDIDATES:
        if "int8_convrot" in rel and not allow_convrot:
            continue
        p = root / rel
        got = p.stat().st_size if p.is_file() else 0
        if got == want:
            return rel, got, want
    return None


def quant_blocked_reason() -> str:
    """量化路径是否有「权重齐全但注定算错」的硬阻塞。空字符串表示没阻塞。

    为什么必须在入口就拦住
    ----------------------
    text encoder 是 `qwen3vl_32b_minimax_h3_int8_convrot.safetensors`，走的是
    convrot 自定义 kernel，要求 CUDA 13 运行时（580+ 驱动）。本机驱动
    550.127.05 只到 CUDA 12.4，kernel 不报错但算出来的 hidden state 是垃圾：

        low-frequency ratio 7.18%    （正常画面 23-30%）
        InsightFace faces   0        （整片零人脸）
        corr_lag0          ~0        （嘴动与声音无关）

    即「跑完不报错、出的是纯噪声」。实测四种组合（有无 AddGuide、LoRA 开关、
    4/8 步）都是同一特征；同一张图同一句提示词换 diffusers 全精度就正常。
    因此这里宁可报阻塞，也不能让它产出假成功的片子。
    """
    if convrot_supported():
        return ""
    major, _minor = cuda_driver_version()
    return (
        f"量化权重带 int8_convrot，要求 CUDA 13 运行时（驱动 580+）；"
        f"本机驱动 {major}.x 只到 CUDA 12.4，text encoder 会算出错误条件、"
        f"整片输出噪声。请改用 diffusers 全精度路径，或升级驱动后重试。"
    )


def quant_status() -> dict:
    """逐文件核对字节数。只有全部精确匹配、且没有硬阻塞才算 ready。"""
    root = quant_root()
    if root is None:
        return {
            "ok": False,
            "ready": False,
            "root": "",
            "error": "quant_weights_missing",
            "files": {},
            "missing": list(QUANT_FILES) + ["vae_video"],
        }
    files: dict[str, dict] = {}
    missing: list[str] = []
    have_bytes = 0
    for role, (rel, want) in QUANT_FILES.items():
        p = root / rel
        got = _bytes_with_parts(p)
        ok = p.is_file() and p.stat().st_size == want
        files[role] = {
            "path": str(p),
            "rel": rel,
            "bytes": got,
            "want": want,
            "ok": ok,
            "pct": round(100.0 * got / want, 1) if want else 0.0,
        }
        have_bytes += min(got, want)
        if not ok:
            missing.append(role)

    picked = pick_vae_video(root)
    if picked is not None:
        rel, got, want = picked
        files["vae_video"] = {
            "path": str(root / rel),
            "rel": rel,
            "bytes": got,
            "want": want,
            "ok": True,
            "pct": 100.0,
            "convrot": "int8_convrot" in rel,
        }
        have_bytes += got
    else:
        # 没任何一个是可用的完整文件：报告「我们要用的那个」的进度，
        # 不要把因驱动不支持而废弃的 convrot 版本显示成 100% 误导人。
        allow_convrot = convrot_supported()
        pool = [
            (rel, want)
            for rel, want in VAE_VIDEO_CANDIDATES
            if allow_convrot or "int8_convrot" not in rel
        ] or [VAE_VIDEO_CANDIDATES[0]]
        best_rel, best_want, best_got = pool[0][0], pool[0][1], 0
        for rel, want in pool:
            got = _bytes_with_parts(root / rel)
            if got / max(1, want) > best_got / max(1, best_want):
                best_rel, best_want, best_got = rel, want, got
        files["vae_video"] = {
            "path": str(root / best_rel),
            "rel": best_rel,
            "bytes": best_got,
            "want": best_want,
            "ok": False,
            "pct": round(100.0 * best_got / best_want, 1) if best_want else 0.0,
            "convrot": "int8_convrot" in best_rel,
        }
        missing.append("vae_video")

    blocked = quant_blocked_reason()
    if blocked:
        # 权重齐全也不能跑：convrot 量化权重在 CUDA 13 之前会算出错误结果。
        # 关键是**不能**返回 ready——否则上游会走量化路径，产出一部「看起来
        # 生成成功、实际全是噪点、还标记 ok=True」的片子，比直接失败更糟。
        return {
            "ok": False,
            "ready": False,
            "root": str(root),
            "error": "quant_requires_cuda13",
            "error_message": blocked,
            "files": files,
            "missing": [],
            "blocked": True,
            "have_gib": round(have_bytes / 1024**3, 2),
        }

    return {
        "ok": not missing,
        "ready": not missing,
        "root": str(root),
        "error": None if not missing else "quant_weights_incomplete",
        "files": files,
        "missing": missing,
        "have_gib": round(have_bytes / 1024**3, 2),
    }


def h3_comfy_ready() -> bool:
    """权重齐 + ComfyUI 在线 才算能跑。"""
    st = quant_status()
    if not st.get("ready"):
        return False
    return comfy_online()


def comfy_base_url() -> str:
    return (
        os.environ.get("COMFYUI_URL")
        or os.environ.get("AI_VIDEO_COMFYUI")
        or "http://127.0.0.1:8188"
    ).rstrip("/")


def comfy_online(timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(comfy_base_url() + "/system_stats", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def snap_frames(seconds: float, *, fps: int = 24, minimum: int = 5) -> int:
    """把秒数吸附到模型只接受的 17k+5 帧栅格。

    官方蓝图用的是 73 帧（3 秒），所以短片段完全合法；早先这里写死
    下限 124 帧（5 秒），会把 3 秒的请求悄悄拉成 5.17 秒，音频却还是 3 秒，
    结果「后半段没声音、嘴型停住」。下限由调用方按需给。
    """
    raw = max(FRAME_GRID_OFFSET, int(round(max(0.2, float(seconds)) * fps)))
    rem = raw % FRAME_GRID_STEP
    frames = raw + ((FRAME_GRID_OFFSET - rem) % FRAME_GRID_STEP)
    return max(minimum, min(362, frames))


def detect_family(unet_name: str = "") -> str:
    """按 unet 文件名判断权重属于哪个家族。

    ComfyUI 的 H3 有两套互不相同的 conditioning 节点，混用会「能跑但不对」：
      * ref2va  → MiniMaxH3ReferenceToVideo（参考图/参考音频 → 视频）
      * fl2va   → MiniMaxH3ImageToVideo（首帧/尾帧 → 视频）
    采样阶段两者都不会报错，所以混用极难察觉，只能在选节点这一步做对。
    """
    name = (unet_name or "").lower()
    if "ref2va" in name or "ref2v" in name:
        return "ref2va"
    if "fl2va" in name or "fl2v" in name:
        return "fl2va"
    # 认不出就按 ref2va 处理：我们的权重就是这一族
    return "ref2va"


def compose_ref2va_prompt(prompt: str, *, has_image: bool = True, has_audio: bool = True) -> str:
    """把用户的画面描述补成 ref2va 能识别的 prompt。

    ref2va 的参考素材**不是隐式生效**的：文本编码器按 `<Picture i>` /
    `<Audio j>` 标记把参考项插进 token 序列（见 node 里 `clip.tokenize(prompt,
    minimax_ref_items=...)`）。prompt 里不提这些标记，模型就不知道要用参考
    音频去对口型，出来的片子嘴型靠瞎猜。
    """
    p = (prompt or "").strip() or "a person talking to camera, medium shot"
    low = p.lower()
    extra: list[str] = []
    if has_image and "<picture" not in low:
        extra.append("The person and the setting come from <Picture 1>; keep the same face, hair, clothing and background throughout.")
    if has_audio and "<audio" not in low:
        extra.append("The person speaks the line in <Audio 1>: lip movements, mouth shapes and speaking rhythm must follow <Audio 1> exactly.")
    if not extra:
        return p[:1800]
    return (p + "\n\n" + " ".join(extra))[:1800]


def build_workflow(
    *,
    image_name: str,
    audio_name: str,
    prompt: str,
    width: int,
    height: int,
    frames: int,
    seed: int = 0,
    steps: int = 4,
    filename_prefix: str = "h3/ref2va",
    unet: str = "",
    clip: str = "",
    vae_video: str = "",
    vae_audio: str = "",
    lora: str = "",
    lora_strength: float = 1.0,
    family: str = "",
    ref_image_size: str = "match",
    pin_audio: bool = True,
) -> dict:
    """组装 ComfyUI API 格式工作流（dict 键就是节点 id）。

    一次推理的完整链路：
      UNET/CLIP/VAE 加载 → LoraLoaderModelOnly(4 步蒸馏) → 条件构造 →
      RandomNoise + KSamplerSelect + BasicScheduler + BasicGuider →
      SamplerCustomAdvanced → VAEDecode / VAEDecodeAudio → CreateVideo → SaveVideo
    采样器与步数照抄官方蓝图（res_multistep / simple / 4 步），不自己发明。
    """
    st = quant_status()
    names = {role: Path(info["rel"]).name for role, info in (st.get("files") or {}).items()}
    unet_name = unet or names.get("unet", "")
    fam = family or detect_family(unet_name)

    wf: dict[str, Any] = {
        # —— 模型加载 ——
        "1": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": unet_name, "weight_dtype": "default"},
        },
        "2": {
            "class_type": "CLIPLoader",
            "inputs": {
                "clip_name": clip or names.get("clip", ""),
                "type": "minimax",
                "device": "default",
            },
        },
        "3": {
            "class_type": "VAELoader",
            "inputs": {"vae_name": vae_video or names.get("vae_video", "")},
        },
        "4": {
            "class_type": "VAELoader",
            "inputs": {"vae_name": vae_audio or names.get("vae_audio", "")},
        },
        "5": {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {
                "model": ["1", 0],
                "lora_name": lora or names.get("lora", ""),
                "strength_model": float(lora_strength),
            },
        },
        # —— 素材 ——
        "10": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "11": {"class_type": "LoadAudio", "inputs": {"audio": audio_name}},
    }

    if fam == "ref2va":
        # ref2va：首帧图 = <Picture 1>，TTS = <Audio 1>。
        #
        # 注意 ref_images / ref_audios 这两个 Autogrow 输入的**键名必须带前缀点号**：
        # `ref_images.ref_image_0`、`ref_audios.ref_audio_0`。
        # 写成扁平的 `ref_image_0` 时，校验阶段不会报错（Autogrow 的子输入都是
        # 可选，未知键被忽略），但执行阶段会把 ref_image_0 当关键字参数直接传给
        # execute()，于是报
        # `MiniMaxH3ReferenceToVideo.execute() got an unexpected keyword argument`。
        # 这是一个「看起来提交成功、跑起来才炸」的坑，已用 ComfyUI 的
        # get_finalized_class_inputs + build_nested_inputs 实测确认。
        wf["20"] = {
            "class_type": "MiniMaxH3ReferenceToVideo",
            "inputs": {
                "clip": ["2", 0],
                "vae": ["3", 0],
                "audio_vae": ["4", 0],
                "prompt": compose_ref2va_prompt(prompt),
                "width": int(width),
                "height": int(height),
                "length": int(frames),
                "ref_image_size": ref_image_size,
                "ref_images.ref_image_0": ["10", 0],
                "ref_audios.ref_audio_0": ["11", 0],
            },
        }
        cond, latent = ["20", 0], ["20", 1]
        if pin_audio:
            # 关键一步：ref2va 的参考音频只是「声线参考」，模型会自己重新生成一段
            # 语音，嘴型跟着它自己那段走。而我们的成片要铺 TTS 原声，两者对不上
            # 就会变成「嘴在动但口型不对」。
            # AddGuide 把同一段 TTS 编码成 audio_latent 锚定在第 0 帧，等于给它一条
            # 逐帧对齐的音频轨，生成结果才会真的跟着这句台词开口。
            wf["21"] = {
                "class_type": "MiniMaxH3AddGuide",
                "inputs": {
                    "positive": ["20", 0],
                    "latent": ["20", 1],
                    "vae": ["3", 0],
                    "audio_vae": ["4", 0],
                    "audio": ["11", 0],
                    "frame_idx": 0,
                },
            }
            cond = ["21", 0]
    else:
        # fl2va：首帧走 first_frame，音频用 AddGuide 锚定到第 0 帧。
        wf["20"] = {
            "class_type": "MiniMaxH3ImageToVideo",
            "inputs": {
                "clip": ["2", 0],
                "vae": ["3", 0],
                "prompt": prompt,
                "width": int(width),
                "height": int(height),
                "length": int(frames),
                "first_frame": ["10", 0],
            },
        }
        wf["21"] = {
            "class_type": "MiniMaxH3AddGuide",
            "inputs": {
                "positive": ["20", 0],
                "latent": ["20", 1],
                "vae": ["3", 0],
                "audio_vae": ["4", 0],
                "audio": ["11", 0],
                "frame_idx": 0,
            },
        }
        cond, latent = ["21", 0], ["20", 1]

    wf.update(
        {
            # —— 采样：官方蓝图 res_multistep / simple / 4 步 ——
            "30": {"class_type": "RandomNoise", "inputs": {"noise_seed": int(seed) & 0xFFFFFFFF}},
            "31": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "res_multistep"}},
            "32": {
                "class_type": "BasicScheduler",
                "inputs": {
                    "model": ["5", 0],
                    "scheduler": "simple",
                    "steps": int(steps),
                    "denoise": 1.0,
                },
            },
            "33": {"class_type": "BasicGuider", "inputs": {"model": ["5", 0], "conditioning": cond}},
            "34": {
                "class_type": "SamplerCustomAdvanced",
                "inputs": {
                    "noise": ["30", 0],
                    "guider": ["33", 0],
                    "sampler": ["31", 0],
                    "sigmas": ["32", 0],
                    "latent_image": latent,
                },
            },
            # —— 解码与封装 ——
            "40": {"class_type": "VAEDecode", "inputs": {"samples": ["34", 0], "vae": ["3", 0]}},
            "41": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["34", 0], "vae": ["4", 0]}},
            "50": {
                "class_type": "CreateVideo",
                "inputs": {"images": ["40", 0], "fps": 24.0, "audio": ["41", 0]},
            },
            "60": {
                "class_type": "SaveVideo",
                "inputs": {
                    "video": ["50", 0],
                    "filename_prefix": filename_prefix,
                    "format": "mp4",
                    "codec": "h264",
                },
            },
        }
    )
    return wf


def probe_audio(path: Path) -> dict:
    """读音频的采样率/声道/时长。wav 用标准库，其它格式退回 ffprobe。

    为什么要单独查：H3 的音频 VAE 是 32kHz，ComfyUI 虽然会自动重采样，
    但**音频比视频短**这种情况它不会补：后面几帧就没有声音驱动，嘴会停住。
    提前算清楚比生成完再发现好。
    """
    path = Path(path)
    info: dict = {"path": str(path), "exists": path.is_file(), "bytes": 0}
    if not info["exists"]:
        return info
    info["bytes"] = path.stat().st_size
    if path.suffix.lower() == ".wav":
        try:
            import wave

            with wave.open(str(path), "rb") as w:
                sr = w.getframerate()
                frames = w.getnframes()
                ch = w.getnchannels()
                info.update(
                    {
                        "sample_rate": sr,
                        "channels": ch,
                        "seconds": round(frames / sr, 3) if sr else 0.0,
                    }
                )
                return info
        except Exception as exc:
            info["error"] = f"wav 解析失败：{exc}"
    # 非 wav：用 ffprobe
    try:
        import subprocess

        out = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=sample_rate,channels:format=duration",
                "-of",
                "json",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout
        import json as _json

        d = _json.loads(out or "{}")
        st = (d.get("streams") or [{}])[0]
        info["sample_rate"] = int(st.get("sample_rate") or 0)
        info["channels"] = int(st.get("channels") or 0)
        info["seconds"] = round(float((d.get("format") or {}).get("duration") or 0), 3)
    except Exception as exc:
        info["error"] = f"ffprobe 失败：{exc}"
    return info


def push_input(src: Path, *, subdir: str = "", base: str | None = None) -> str:
    """把本地文件放进 ComfyUI 的 input 目录，返回节点里该填的名字。

    **必须放顶层，不能放子目录**：`LoadImage` 和 `LoadAudio` 的下拉选项都是
    `os.listdir(input_dir)` 里挑 `isfile` 的条目，子目录里的文件根本不会出现在
    选项列表中，提交时会被 `value_not_in_list` 直接拒绝。这一点很隐蔽——文件
    明明就在 input 目录里，只是多套了一层目录。

    名字里带内容哈希：同一次任务重复提交复用同一个文件，不同素材不会互相覆盖。
    """
    src = Path(src)
    if not src.is_file():
        raise RuntimeError(f"待上传文件不存在：{src}")
    digest = _file_digest(src)
    unique = f"aivideo_{digest}{src.suffix.lower() or '.bin'}"
    root = comfy_input_dir()
    if root is not None:
        dest = (root / subdir / unique) if subdir else (root / unique)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.is_file() or dest.stat().st_size != src.stat().st_size:
            shutil.copyfile(src, dest)
        return f"{subdir}/{unique}" if subdir else unique

    # 没有本地目录权限时退回 HTTP
    base = (base or comfy_base_url()).rstrip("/")
    return _upload_http(base, src, unique, subdir)


def _file_digest(src: Path) -> str:
    """大文件只哈希首尾各 1MB + 大小，足够区分不同素材，又不至于读整盘。"""
    import hashlib

    h = hashlib.sha1()
    size = src.stat().st_size
    with open(src, "rb") as fh:
        h.update(fh.read(1024 * 1024))
        if size > 2 * 1024 * 1024:
            fh.seek(-1024 * 1024, os.SEEK_END)
            h.update(fh.read(1024 * 1024))
    h.update(str(size).encode())
    return h.hexdigest()[:12]


def comfy_input_dir() -> Path | None:
    for cand in (
        os.environ.get("AI_VIDEO_COMFYUI_INPUT"),
        "/data5/ComfyUI/input",
        "/data4/ComfyUI/input",
    ):
        if cand and Path(cand).is_dir():
            return Path(cand)
    return None


def _upload_http(base: str, src: Path, unique: str, subdir: str = "") -> str:
    import uuid

    boundary = "----aivideo" + uuid.uuid4().hex
    data = src.read_bytes()
    ctype = "audio/wav" if src.suffix.lower() == ".wav" else "application/octet-stream"
    parts = [
        (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; "
            f"filename=\"{unique}\"\r\nContent-Type: {ctype}\r\n\r\n"
        ).encode()
        + data
        + b"\r\n"
    ]
    fields = [("overwrite", "true"), ("type", "input")]
    if subdir:
        fields.append(("subfolder", subdir))
    for k, v in fields:
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
        )
    body = b"".join(parts) + f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        base + "/upload/image",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=180) as r:
        info = json.loads(r.read().decode("utf-8"))
    sub = info.get("subfolder") or ""
    name = info.get("name") or unique
    return f"{sub}/{name}" if sub else name


def submit(workflow: dict, *, tag: str = "h3") -> str:
    base = comfy_base_url()
    req = urllib.request.Request(
        base + "/prompt",
        data=json.dumps({"prompt": workflow, "client_id": f"aivideo-{tag}"}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            sub = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:800]
        raise RuntimeError(f"ComfyUI 拒绝 H3 工作流：{detail}") from None
    pid = sub.get("prompt_id")
    if not pid:
        raise RuntimeError(f"ComfyUI 未返回 prompt_id：{str(sub)[:400]}")
    return str(pid)


def wait(pid: str, *, timeout: float = 2400.0, interval: float = 3.0) -> dict:
    base = comfy_base_url()
    deadline = time.time() + float(timeout)
    entry: dict = {}
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(base + f"/history/{pid}", timeout=30) as r:
                hist = json.loads(r.read().decode("utf-8"))
        except Exception:
            time.sleep(interval)
            continue
        entry = hist.get(pid) or {}
        status = entry.get("status") or {}
        if entry.get("outputs") or status.get("completed") or status.get("status_str") == "error":
            break
        time.sleep(interval)
    else:
        raise RuntimeError(f"ComfyUI H3 超时（{int(timeout)}s），prompt_id={pid}")

    status = entry.get("status") or {}
    if status.get("status_str") == "error":
        msgs = [m for m in (status.get("messages") or []) if m and m[0] == "execution_error"]
        raise RuntimeError(f"ComfyUI H3 执行失败：{json.dumps(msgs, ensure_ascii=False)[:800]}")
    return entry


def fetch_video(entry: dict, out_path: Path) -> dict:
    """从 history 里取第一个视频产物，下载到 out_path。"""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cands: list[dict] = []
    for node_out in (entry.get("outputs") or {}).values():
        for key in ("images", "videos", "gifs"):
            for item in node_out.get(key) or []:
                if isinstance(item, dict) and item.get("filename"):
                    cands.append(item)
    if not cands:
        raise RuntimeError(f"ComfyUI 完成但没有视频产物：{json.dumps(entry.get('outputs') or {}, ensure_ascii=False)[:600]}")
    # 优先取 mp4
    cands.sort(key=lambda it: 0 if str(it.get("filename", "")).lower().endswith(".mp4") else 1)
    item = cands[0]
    q = urllib.parse.urlencode(
        {
            "filename": item.get("filename"),
            "subfolder": item.get("subfolder") or "",
            "type": item.get("type") or "output",
        }
    )
    with urllib.request.urlopen(comfy_base_url() + "/view?" + q, timeout=600) as r:
        blob = r.read()
    if len(blob) < 2000:
        raise RuntimeError("ComfyUI 视频产物下载为空")
    out_path.write_bytes(blob)
    return {"file": item.get("filename"), "subfolder": item.get("subfolder") or "", "bytes": len(blob)}


def _image_size(path: Path) -> tuple[int, int] | None:
    """不依赖 PIL 读图片尺寸（主进程 .venv 里没有 PIL，而画布推导要在这里跑）。

    支持 PNG / JPEG（工作流里的首帧和分镜都是这两种）。解析失败返回 None，
    由调用方回落到 16:9。
    """
    try:
        data = Path(path).read_bytes()[:65536]
    except Exception:
        return None
    if len(data) < 24:
        return None

    # PNG: 8 字节签名 + 4 长度 + "IHDR" + 宽4 + 高4（大端）
    if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        w = int.from_bytes(data[16:20], "big")
        h = int.from_bytes(data[20:24], "big")
        return (w, h) if w > 0 and h > 0 else None

    # JPEG: 逐段找 SOF0-SOF15（排除 C4/C8/CC），段内依次是 精度1/高2/宽2
    if data[:2] == b"\xff\xd8":
        i = 2
        n = len(data)
        while i + 9 < n:
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            seg_len = int.from_bytes(data[i + 2:i + 4], "big")
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                h = int.from_bytes(data[i + 5:i + 7], "big")
                w = int.from_bytes(data[i + 7:i + 9], "big")
                return (w, h) if w > 0 and h > 0 else None
            if seg_len <= 0:
                break
            i += 2 + seg_len
    return None


def canvas_for_image(image: Path, *, short_edge: int = 768, max_long: int = 1344) -> tuple[int, int]:
    """按首帧图的长宽比选 H3 画布，返回 (width, height)。

    为什么不能写死尺寸
    ------------------
    这个函数原来没有，`generate()` 的默认值是 **768x1344 竖屏**。而项目出片是
    16:9 横屏 1280x720，于是 H3 会按竖画幅生成：人脸被压在窄画幅里、后期还要
    再裁一刀，脸上像素更少。「一拉远脸就糊」里有一半是这个原因。

    H3 的画布要求宽高都是 32 的倍数（VAE 空间压缩 × patch）。
    短边取 768 是模型的原生尺度，长边最多 1344（原生上限），再长只会更慢更吃内存。
    """
    size = _image_size(image)
    if not size:
        return 1344, 768
    iw, ih = size
    if iw <= 0 or ih <= 0:
        return 1344, 768

    unit = 32
    ratio = iw / ih
    if ratio >= 1.0:
        h = short_edge
        w = int(round(short_edge * ratio / unit)) * unit
        w = max(h, min(max_long, w))
    else:
        w = short_edge
        h = int(round(short_edge / ratio / unit)) * unit
        h = max(w, min(max_long, h))
    return w, h


def generate(
    image: Path,
    audio: Path,
    out_mp4: Path,
    *,
    audio_ref: Path | None = None,
    prompt: str = "",
    seconds: float = 6.0,
    seed: int = 0,
    width: int | None = None,
    height: int | None = None,
    steps: int = 4,
    timeout: float | None = None,
    audio_mode: str = "tts",
    frames: int | None = None,
    pin_audio: bool = True,
    lora_strength: float = 1.0,
) -> dict:
    """首帧 + TTS 音频 → 带口型的 mp4。失败抛异常，由上层决定怎么报错。

    audio_mode 决定成片音轨用哪一条：

    * ``"tts"``（默认）——用我们自己的 edge-tts 原声替换模型生成的音轨。
      ref2va 是音视频联合建模，嘴型是按参考音频走的；但 4 步蒸馏出来的
      音轨只是「像在说话」，未必字字清楚。既然口型本来就跟着 TTS 走，
      直接把 TTS 铺回去，观众听到的和嘴型天然一致，台词也可控。
    * ``"generated"``——保留模型自己生成的音轨，用于对比/调试。
    """
    st = quant_status()
    if not st.get("ready"):
        miss = st.get("missing") or []
        detail = ""
        if "vae_video" in miss:
            # 这个缺项最容易让人误判成「权重没下完」，实际往往是驱动不够
            major, minor = cuda_driver_version()
            detail = (
                f"；视频 VAE 需要 fp16 版（int8_convrot 需要 CUDA 13 运行时，"
                f"本机驱动 {major}.{minor} 只到 CUDA 12.4，用它会在解码时失败）"
            )
        raise RuntimeError(
            "H3 量化权重未就绪：缺 "
            + "、".join(miss)
            + f"（根目录 {st.get('root') or '未找到'}）"
            + detail
        )
    if not comfy_online():
        raise RuntimeError(f"ComfyUI 不在线（{comfy_base_url()}），H3 量化路径需要它加载权重")
    # 权重齐了但没挂进 ComfyUI 的 models 目录时，VAELoader 的选项里就没有这个名字，
    # 提交会被 value_not_in_list 拒掉。每次推理前校正一遍软链，省掉人工步骤。
    try:
        setup_comfy_models()
    except Exception as exc:
        raise RuntimeError(f"把量化权重挂进 ComfyUI 失败：{str(exc)[:300]}") from None
    image = Path(image)
    audio = Path(audio)
    if width is None or height is None:
        # 没显式指定就按首帧图定画布，避免横屏项目被塞进竖画幅
        width, height = canvas_for_image(image)
    frames = snap_frames(seconds) if frames is None else int(frames)
    # audio_ref：喂给 H3 的参考音频（needs_lipsync=false 时是等长低底噪驱动音频）；
    # audio：成片要铺的真实配音（画外音/对白），仅在 audio_mode="tts" 时混回成片。
    ref_audio = Path(audio_ref) if audio_ref else audio
    aud_info = probe_audio(ref_audio)
    video_seconds = frames / 24.0
    if aud_info.get("seconds") and aud_info["seconds"] + 0.15 < video_seconds:
        # 不阻断：模型会把没有音频的尾段当成静音继续生成，画面仍然完整。
        # 但要明确告诉调用方「口型只覆盖前 N 秒」，否则会被当成模型不准。
        aud_info["shorter_than_video"] = round(video_seconds - aud_info["seconds"], 2)
    img_name = push_input(image)
    aud_name = push_input(ref_audio)
    wf = build_workflow(
        image_name=img_name,
        audio_name=aud_name,
        prompt=(prompt or "cinematic talking shot, natural lip sync, medium shot")[:1500],
        width=width,
        height=height,
        frames=frames,
        seed=int(seed or 0),
        steps=max(1, min(8, int(steps or 4))),
        pin_audio=pin_audio,
        lora_strength=float(lora_strength),
        filename_prefix="h3/ref2va",
    )
    pid = submit(wf)
    entry = wait(pid, timeout=float(timeout or os.environ.get("AI_VIDEO_H3_TIMEOUT") or 2400))
    got = fetch_video(entry, Path(out_mp4))

    remux: dict = {}
    if audio_mode == "tts":
        remux = mux_tts_audio(Path(out_mp4), audio, seconds=frames / 24.0)
        if not remux.get("ok"):
            # 不抛：片子本身是好的，只是音轨还是模型生成的
            remux = {"ok": False, "error": remux.get("error") or "remux_failed"}

    return {
        "ok": True,
        "provider": ENGINE_ID,
        "video_engine": ENGINE_ID,
        # 视频阶段只吃审核通过的首帧 + 音频，不重复注入人物参考图
        "reference_policy": "first_frame_plus_audio_only",
        "reference_inputs": ["first_frame", "tts_audio"],
        "prompt_id": pid,
        "path": str(out_mp4),
        "frames": frames,
        "fps": 24,
        "seconds": round(frames / 24.0, 2),
        "audio_mode": audio_mode,
        "remux": remux,
        "output": got,
        "audio": aud_info,
        "quant": {"root": st.get("root"), "have_gib": st.get("have_gib")},
    }


def mux_tts_audio(video: Path, audio: Path, *, seconds: float) -> dict:
    """把 TTS 原声铺回成片，覆盖模型生成的音轨。

    为什么不是「用模型自己的音轨就好」：ref2va 的音轨是联合生成的，4 步蒸馏
    下常常是「像在说话」的含糊音节，台词不可控。而口型本身就是按参考音频走
    的，所以把同一段 TTS 铺回去，嘴型和声音天然同步，还顺带保住了台词的准确性。

    处理细节：
      * 音频短于画面 → 补静音到画面长度（否则播放器会在结尾卡住）
      * 音频长于画面 → 截断到画面长度
      * 只重封装不重编码视频，避免二次压缩
    """
    video = Path(video)
    audio = Path(audio)
    if not video.is_file():
        return {"ok": False, "error": "video_missing"}
    if not audio.is_file():
        return {"ok": False, "error": "audio_missing"}
    tmp = video.with_name(video.stem + ".mux.mp4")
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(video),
        "-i",
        str(audio),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-af",
        f"apad=whole_dur={max(0.5, float(seconds)):.3f},atrim=0:{max(0.5, float(seconds)):.3f}",
        "-shortest",
        str(tmp),
    ]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if p.returncode != 0 or not tmp.is_file() or tmp.stat().st_size < 2000:
            tmp.unlink(missing_ok=True)
            return {"ok": False, "error": (p.stderr or "ffmpeg_failed")[-400:]}
        tmp.replace(video)
        return {"ok": True, "audio": str(audio), "seconds": round(float(seconds), 2)}
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        return {"ok": False, "error": str(exc)[:300]}


def setup_comfy_models(*, comfy_root: Path | None = None, link: bool = True) -> dict:
    """把量化权重挂进 ComfyUI 的 models 目录（软链，不做拷贝）。

    量化权重在 /data4，ComfyUI 在 /data5，用软链避免再占 45G 磁盘。
    """
    root = comfy_root or Path(os.environ.get("AI_VIDEO_COMFYUI_ROOT") or "/data5/ComfyUI")
    qroot = quant_root()
    if qroot is None:
        return {"ok": False, "error": "quant_root_missing"}
    models = root / "models"
    if not models.is_dir():
        return {"ok": False, "error": f"ComfyUI models 目录不存在：{models}"}
    sub = {
        "unet": "diffusion_models",
        "clip": "text_encoders",
        "vae_video": "vae",
        "vae_audio": "vae",
        "lora": "loras",
    }
    done: list[str] = []
    skipped: list[str] = []
    targets: list[tuple[str, str, int]] = [
        (role, rel, want) for role, (rel, want) in QUANT_FILES.items()
    ]
    # 视频 VAE 两个版本都挂上（下全的话），选哪个由 build_workflow 决定
    for rel, want in VAE_VIDEO_CANDIDATES:
        targets.append(("vae_video", rel, want))
    for role, rel, _want in targets:
        src = qroot / rel
        if not src.is_file():
            if role == "vae_video":
                continue  # 备用版本没下不算错
            skipped.append(f"{role}: 源文件不存在 {src}")
            continue
        dest_dir = models / sub[role]
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / Path(rel).name
        try:
            # 已经是正确指向就不动：避免每次推理都 churn 一遍符号链接
            if dest.is_symlink():
                try:
                    if Path(os.readlink(dest)).resolve() == src.resolve():
                        done.append(str(dest))
                        continue
                except OSError:
                    pass
            if dest.is_symlink() or dest.exists():
                dest.unlink()
            if link:
                dest.symlink_to(src)
            else:
                shutil.copy2(src, dest)
            done.append(str(dest))
        except Exception as exc:
            skipped.append(f"{role}: {exc}")
    return {"ok": not skipped, "linked": done, "skipped": skipped, "comfy_models": str(models)}

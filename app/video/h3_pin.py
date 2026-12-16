"""H3 音频钉扎：让嘴型跟着我们的 TTS 走，而不是模型自己编的语音。

问题
----
ref2va 的参考音频只是**声线参考**。模型会另外生成一段语音，嘴型跟着它自己
生成的那段走。成片要铺的是 edge-tts 原声，于是「嘴在动、但口型对不上」——
实测嘴动与声音相关性 -0.17（基本无关）。

ComfyUI 那边靠 `MiniMaxH3AddGuide` 把 TTS 的音频 latent 当 keyframe 钉进音轨，
所以口型精确。diffusers 的全精度管路没有这个节点。

做法
----
不改 diffusers 源码。去噪循环里音频 latent 是独立变量
（`block_state.audio_latents`，前 `num_condition_audio_rows` 行是参考音频、
后面是目标音轨），每步把目标行覆盖成 TTS 的编码结果即可，等效钉扎。

实测效果（8 步，同一提示词）：

    无钉扎  嘴动/背景 0.73x   嘴动-声音相关 -0.17
    有钉扎  嘴动/背景 3.00x   嘴动-声音相关  0.51

两个必须注意的细节（都踩过）
--------------------------
1. 参考音频行数在 `block_state.num_condition_audio_rows`，不是
   `num_reference_audio_rows`。取错会返回 0，把参考音频那 414 行也覆盖成
   静音，参考音色直接丢光。
2. 音轨是 channel-major 双声道：目标段 = 2 声道 × N 帧。单声道 TTS 要按声道
   平铺（`repeat(channels, 1)`），不能直接铺。
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import torch

__all__ = ["AudioPinner", "install_audio_pin"]


class AudioPinner:
    """把一条 TTS 音频钉进 H3 的目标音轨。

    延迟到第一次去噪调用时才编码：那时 ``components.audio_vae`` 已加载完毕，
    且正好是显存编排脚本刚把 VAE 摆好的时刻。
    """

    def __init__(self, audio_path: str | Path, *, log=None) -> None:
        self.audio_path = Path(audio_path)
        self._rows: torch.Tensor | None = None
        self._log = log or (lambda *a, **k: None)
        self._reported = False
        self.error: str | None = None
        # 成功施加的步数；调用方据此判断「口型可信」还是「钉扎没生效」
        self.applied = 0

    # -- 编码 ---------------------------------------------------------------
    def _build_rows(self, audio_vae) -> torch.Tensor:
        """返回 ``(channels, frames, dim)`` 的归一化音频 latent。

        注意：``fitted.wav`` 当前是双声道但左右相同（dual-mono）；旧实现先
        flatten 成 414 行再 ``rows[:207]``，碰巧取到左声道并复制给双声道。
        这里改为按声道保留，避免以后换真立体声时静默丢掉右声道。
        """
        from diffusers.modular_pipelines.minimax_h3 import MiniMaxH3AudioReference

        ref = MiniMaxH3AudioReference.from_file(str(self.audio_path))
        # 编排脚本会在 encode 时才把模块搬上 cuda，此刻查到的 device 是过期的。
        # 这里自己搬一次，读完真实 device/dtype 再编码。
        was_cpu = next(audio_vae.parameters()).device.type == "cpu"
        audio_vae.to("cuda")
        p = next(audio_vae.parameters())
        dev, vdt = p.device, p.dtype
        try:
            with torch.no_grad():
                # 与 diffusers encoders.py 里参考音频的编码方式保持一致：
                # (channels, samples) -> [:, None] -> (channels, 1, samples)
                wav = ref.audio.to(dev, dtype=vdt)
                if wav.ndim == 1:
                    wav = wav[None]
                posterior = audio_vae.encode(wav[:, None], return_dict=False)[0]
                latents = posterior.mode().float().cpu().transpose(1, 2)  # (ch, frames, dim)
                mean = torch.tensor(audio_vae.config.latents_mean).view(1, 1, -1)
                std = torch.tensor(audio_vae.config.latents_std).view(1, 1, -1)
                rows = (latents - mean) / std
        finally:
            # 别把 audio VAE 留在显存里；钉扎是在第一个去噪步懒加载的，
            # 否则后续每条片都要少一块可用显存（gpu_blocks 更易 OOM）。
            if was_cpu:
                audio_vae.to("cpu")
                torch.cuda.empty_cache()
        raw = rows.contiguous().numpy()
        self.rows_md5 = hashlib.md5(raw.tobytes()).hexdigest()
        self._log("pin_rows_built", rows=int(rows.shape[0] * rows.shape[1]),
                  channels=int(rows.shape[0]), frames=int(rows.shape[1]),
                  dim=int(rows.shape[2]), sr=getattr(ref, "sample_rate", None),
                  audio=str(self.audio_path), rows_md5=self.rows_md5)
        return rows

    # -- 施加 ---------------------------------------------------------------
    def apply(self, components, block_state) -> None:
        audio = block_state.audio_latents
        nref = int(getattr(block_state, "num_condition_audio_rows", 0) or 0)
        total = int(audio.shape[0])
        target = total - nref
        if target <= 0:
            return
        channels = int(getattr(components, "audio_channels", 1) or 1)
        if self._rows is None:
            self._rows = self._build_rows(components.audio_vae)
        per = target // channels
        if per <= 0:
            return
        rows = self._rows  # (input_channels, frames, dim)
        out = []
        for ch in range(channels):
            # 单声道源平铺到每个声道；立体声源按声道取，缺失的声道退回第 0 声道。
            rc = rows[ch] if ch < rows.shape[0] else rows[0]
            if rc.shape[0] >= per:
                part = rc[:per]
            else:
                # 音频比画面短：尾部补静音（各维零 = 均值），不要重复末帧否则会嗡嗡响
                part = torch.cat([rc, torch.zeros(per - rc.shape[0], rc.shape[1], dtype=rc.dtype)], dim=0)
            out.append(part)
        pinned = torch.cat(out, dim=0).to(device=audio.device, dtype=audio.dtype)
        audio[nref:nref + target] = pinned
        self.applied += 1
        if not self._reported:
            self._reported = True
            self._log("pin_applied", nref_rows=nref, target_rows=target, channels=channels,
                      rows_per_channel=per, total_rows=total,
                      audio=str(self.audio_path), rows_md5=getattr(self, "rows_md5", None),
                      dtype=str(audio.dtype), device=str(audio.device))

    def __call__(self, components, block_state) -> None:
        try:
            self.apply(components, block_state)
        except Exception as exc:  # 钉扎失败不能拖垮整次生成
            if self.error is None:
                self.error = f"{type(exc).__name__}: {exc}"[:200]
                self._log("pin_error", err=self.error)


def install_audio_pin(audio_path: str | Path, *, log=None) -> AudioPinner:
    """给 ``MiniMaxH3Ref2VALoopDenoiser.__call__`` 装上钉扎，返回 pinner。

    失败时会记在 ``pinner.error`` / ``pinner.applied``，调用方可以据此决定
    是否把这条片子的口型标成不可信。
    """
    import diffusers.modular_pipelines.minimax_h3.denoise as dn

    pinner = AudioPinner(audio_path, log=log)
    cls = dn.MiniMaxH3Ref2VALoopDenoiser
    orig = cls.__call__

    def patched(self, components, block_state, i, t):
        pinner(components, block_state)
        return orig(self, components, block_state, i, t)

    cls.__call__ = patched
    pinner.installed = True  # type: ignore[attr-defined]
    return pinner

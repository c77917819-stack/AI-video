# 短剧目标链（用户确认口径）

更新：2026-11-28 21:47（Asia/Shanghai）  
**下载闸：等用户确认后再下**（FaceID / LTX Q5_K_M / LatentSync 均未开下）  
**硬约束：严格串行卸模；质检在 LTX 之后**

## 目标管线（严格串行）

```
Qwen → JSON（分镜/定妆/运镜）
  → SDXL：ReferenceOnly 0.3–0.45 + FaceID 0.5–0.6
  → 【卸模】释放 SDXL/IP/FaceID
  → LTX（Q5_K_M）同场 2–3 镜连戏
  → 【卸模】释放 LTX
  → 质检（LTX 后；<70 重生 / 调权重 / 降级）
  → EdgeTTS SSML → LatentSync（唇形）
  → 【卸模】释放 LatentSync
  → FFmpeg（拼轨/合集/导出）
```

### 显存纪律 · 严格串行卸模
- **同刻只驻留一个大模**（Qwen 文本 / SDXL / LTX / LatentSync 互斥）。
- 每阶段结束：**unload → `torch.cuda.empty_cache()` → 再 load 下一阶段**；禁止双模叠卡。
- 质检重生若回 SDXL：先卸 LTX，再载 SDXL；再进 LTX 前再卸 SDXL。
- Ollama/Qwen 与生图/成片错峰：成片前可停用大上下文占显，避免和 LTX 抢 40GB。

机位：A800 40GB · 盘紧 · 现网 Wan/SVD/KenBurns 兜底，**LTX 落地前不替换**。

---

## 1. 锁脸权重

| 层 | 作用 | 区间 | 默认 |
|----|------|------|------|
| **ReferenceOnly** | 轮廓 / 服饰 / 画风（弱） | **0.30–0.45** | **0.38** |
| **FaceID** | 五官（主锁） | **0.50–0.60** | **0.55** |
| 定妆 | 正面平光头肩 | — | 已写入 `ref_prompt` |

FaceID 权重未下时：只跑 RefOnly，禁止假装双层。

---

## 2. LTX · Q5_K_M · 同场 2–3 镜

| 项 | 口径 |
|----|------|
| 量化档 | **Q5_K_M**（盘/显存友好；确认后再下） |
| 连戏 | **同场 2–3 镜**（不一次拉满 4+；last_frame / 多 cut prompt） |
| motion | `motion_scale` **0.2–0.4** |
| 双人 | IC-LoRA 另项，确认后可选 |
| 引擎序 | **LTX → Wan1.3B → SVD → KenBurns** |

---

## 3. 质检（挂在 LTX 之后）

- **时序固定：LTX 成片 → 卸模 → 质检**；不以分镜图审替代成片质检（分镜可另有轻量闸）。
- `quality = round(100 * face_match)`；**<70 重生**（回 SDXL 调 Ref/FaceID 再跑 LTX，全程串行卸模）。
- 回修：FaceID ↑≤0.60 / Ref ↑≤0.45；换正面平光定妆
- 再失败 → SVD→KenBurns；`FACE_FAIL_LIMIT` 超限人工
- 质检通过后才进 EdgeTTS SSML → LatentSync

---

## 4. 唇形 + 配音

| 组件 | 口径 | 状态 |
|------|------|------|
| **LatentSync** | 成片唇形（质检后） | 等确认再下 |
| **EdgeTTS + SSML** | 一人一声；SSML 控停顿/重音/语速 | TTS 已有 edge；**SSML 待接** |
| 链序 | TTS(SSML) 出 wav → LatentSync(视频+wav) → FFmpeg | 以实现契约为准 |
| 兜底 | LTX 原生音画 / Wav2Lip 钩 | 失败不挡导出 |

---

## 5. 确认后再下的清单

1. FaceID-PlusV2 SDXL + insightface/buffalo_l  
2. **LTX Q5_K_M**（+ 可选 IC-LoRA）  
3. **LatentSync** 权重  

确认前：只改计划/常量，**不开下载**。

## 并行
- Qwen3-32B → 重建 `novel-qwen` → 导演升级（不挡上列）

## 下载进行中（2026-11-28 21:56 Asia/Shanghai）

- **LTX-2.5 Distilled I2V GGUF Q5_K_M**（用户已确认）
- 路径：`/mnt/models-extra/ltx-2.5/distilled/ltx-2.5-22b-distilled-Q5_K_M.gguf`
- 软链：`/home/vipuser/Models/ltx-2.5/distilled/`
- 源：`hf-mirror.com/unsloth/LTX-2.5-GGUF/.../Q5_K_M.gguf`（约 15.63 GB）
- 限速 **1.5 MB/s**，避让 Qwen3-32B wget
- 盘：`/mnt/models-extra`（~17G 可用，与系统盘分离）

### 下载策略更新（用户确认）
- 32B **完成后** 全力下 LTX：解除 `--limit-rate`，换 **ModelScope** 源加速。
- 看守脚本：`scripts/ltx-fullspeed-after-32b.sh`（`/tmp/ltx-after-32b-watch.log`）。


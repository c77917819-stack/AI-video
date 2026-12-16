# 引擎调度（分镜导演）

每个镜头必须给出 `engine`：

| 镜头类型 | engine |
|----------|--------|
| 特写 / 近景 / 有台词 / 对口型 | `h3_ref2va`（H3·音画同步） |
| 远景 / 空镜 / 无台词过渡 | `ltx_draft`（LTX·空镜提速） |
| 有人物但无台词的中景 | 默认 `h3_ref2va` |

- H3 是绝对主力；LTX 只给纯空镜、无台词的过渡镜头做草稿。
- 禁止把 H3 镜头在失败时改走 LTX 2 秒循环拉长。
- 高危特写标记 `high_risk_closeup: true`。

## 多人同框的 H3 嘴型约束（强制）
多人同框走 H3 时，H3 底层模型容易让**两个人一起张嘴**。传给 H3 的 prompt 必须由代码拼上：

```
[Character A] speaking, [Character B] silent, mouth tightly closed, only the speaker's lips move.
```

- 一句话里只有一个人动嘴；其余角色 `silent_cast` 且嘴闭紧。
- 一句话里两个人都有台词 → 在切片阶段就按说话人拆成两个镜头，不要指望 H3 自己分。

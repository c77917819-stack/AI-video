from __future__ import annotations

from pathlib import Path

from app.jsonutil import extract_json
from app.llm import LocalLLM
from app.prompts import SYSTEM
from app.tools.kit import ToolKit

SKILLS_DIR = Path(__file__).resolve().parent.parent / "skills"


def _short_model_error(text: str, *, limit: int = 160) -> str:
    one = " ".join((text or "").split())
    if len(one) <= limit:
        return one
    return one[: limit - 1] + "…"


def load_skill_texts(names) -> str:
    """Read and concatenate skill .md files, each headed by its file name."""
    names = [str(n) for n in (names or [])]
    multi = len(names) > 1
    parts: list[str] = []
    for name in names:
        path = SKILLS_DIR / str(name)
        if not path.exists():
            continue
        body = path.read_text(encoding="utf-8").strip()
        if not body:
            continue
        parts.append(f"【技能 · {name}】\n{body}" if multi else body)
    return "\n\n".join(parts)


class Agent:
    name: str = "agent"
    skill_file: str = ""
    # Multiple skill files for one agent (video matrix). When set, takes precedence
    # over the single skill_file; skill_file is kept for backward compatibility.
    skill_files: tuple[str, ...] = ()
    label: str = ""
    allowed_tools: tuple[str, ...] = ()
    # write | review — which settings model slot to use
    model_role: str = "write"

    def __init__(self, llm_factory, toolkit: ToolKit) -> None:
        self._llm_factory = llm_factory
        self.toolkit = toolkit
        self.skill = self._load_skill()

    def skill_names(self) -> list[str]:
        names: list[str] = []
        for n in tuple(self.skill_files or ()) or ((self.skill_file,) if self.skill_file else ()):
            n = str(n or "").strip()
            if n and n not in names:
                names.append(n)
        return names

    def _load_skill(self) -> str:
        return load_skill_texts(self.skill_names())

    def llm(self) -> LocalLLM:
        return self._llm_factory(self.model_role)

    def ask_json(
        self,
        prompt: str,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        retries: int = 2,
        shorten_on_retry: bool = True,
    ) -> dict:
        """Call model and parse JSON. Retries with larger budget / shorter ask on truncate."""
        from app import runlog

        from app.contextkit import clock_block

        system = SYSTEM + "\n\n" + clock_block()
        if self.skill:
            system = system + "\n\n你必须遵守下列技能说明：\n" + self.skill

        llm = self.llm()
        base_budget = int(max_tokens) if max_tokens is not None else int(llm.max_tokens or 4096)
        budgets = [max(512, min(16384, base_budget))]
        for _ in range(max(0, int(retries))):
            nxt = min(16384, int(budgets[-1] * 1.75) + 512)
            if nxt > budgets[-1]:
                budgets.append(nxt)
            else:
                # Budget is already at the cap, but a parse failure still deserves another try.
                budgets.append(budgets[-1])

        last_text = ""
        last_exc: Exception | None = None
        for attempt, budget in enumerate(budgets, start=1):
            use_prompt = prompt
            if attempt > 1 and shorten_on_retry:
                use_prompt = (
                    prompt
                    + "\n\n【重试约束】上次 JSON 被截断或无法解析。"
                    + "请输出完整可解析的 JSON；正文仍须达到目标字数的至少 75%，"
                    + "必要时略压缩描写但不可缩成短摘要。"
                    + "必须一次写完并正确闭合所有引号与花括号，不要 markdown 代码围栏。"
                )
            runlog.log(
                f"[{self.name}] 调用模型生成 JSON…（尝试{attempt}/{len(budgets)}，max_tokens={budget}）",
                kind="agent",
            )
            try:
                last_text = llm.chat(system, use_prompt, temperature=temperature, max_tokens=budget)
            except Exception as exc:
                last_exc = exc
                runlog.log(f"[{self.name}] 模型调用失败：{_short_model_error(str(exc))}", kind="error")
                continue

            runlog.log(f"[{self.name}] 模型返回 {len(last_text or '')} 字，解析中", kind="agent")
            try:
                data = extract_json(last_text)
            except Exception as exc:
                last_exc = exc
                runlog.log(f"[{self.name}] JSON 解析失败：{_short_model_error(str(exc), limit=120)}", kind="error")
                continue

            truncated = bool(data.pop("_truncated", False)) if isinstance(data, dict) else False
            text_body = ""
            if isinstance(data, dict):
                text_body = str(data.get("text") or "")
                if not text_body and isinstance(data.get("chapters"), list):
                    text_body = " ".join(str(c.get("text") or "") for c in data["chapters"] if isinstance(c, dict))

            # Partial salvage too short → retry; usable partial → accept
            if truncated and attempt < len(budgets) and len(text_body.strip()) < 120:
                runlog.log(f"[{self.name}] 截断正文过短，加大 token 重试", kind="agent")
                last_exc = ValueError("截断 JSON 正文过短")
                continue

            if truncated:
                runlog.log(
                    f"[{self.name}] 已从截断 JSON 抢救出可用字段（正文 {len(text_body)} 字）",
                    kind="agent",
                )
            preview = str(data)[:240].replace("\n", " ")
            runlog.log(
                f"[{self.name}] 解析成功：{preview}{'…' if len(str(data)) > 240 else ''}",
                kind="agent",
            )
            return data

        if not (last_text or "").strip() and last_exc is not None:
            snippet = _short_model_error(str(last_exc), limit=160)
            raise RuntimeError(f"模型调用失败。摘要：{snippet}")
        snippet = _short_model_error(last_text or (str(last_exc) if last_exc else ""), limit=160)
        raise RuntimeError(f"模型没有返回可解析的 JSON（已自动重试）。摘要：{snippet}")

    def ask_text(
        self, messages: list[dict], *, temperature: float | None = None, max_tokens: int | None = None
    ) -> str:
        from app import runlog

        runlog.log(f"[{self.name}] 调用模型生成文本…", kind="agent")
        text = self.llm().chat_messages(messages, temperature=temperature, max_tokens=max_tokens)
        runlog.log(f"[{self.name}] 文本返回 {len(text or '')} 字", kind="agent")
        return text

    def use(self, tool_name: str, **kwargs):
        from app import runlog

        allowed = self.__class__.allowed_tools
        if allowed and tool_name not in allowed:
            raise RuntimeError(f"{self.name} 不能调用工具 {tool_name}")
        skip = {"get_novel", "get_chapter", "get_chapter_bundle", "load_chat", "get_chat"}
        if tool_name not in skip:
            nice = {
                k: v
                for k, v in kwargs.items()
                if k not in {"novel", "data", "chat"} or not isinstance(v, (dict, list))
            }
            runlog.log(f"[{self.name}] 工具 {tool_name} {nice}", kind="tool")
        return self.toolkit.call(tool_name, **kwargs)

    def info(self) -> dict:
        names = self.skill_names()
        return {
            "name": self.name,
            "label": self.label or self.name,
            "skill": self.skill_file or (names[0] if names else ""),
            "skills": names,
            "tools": list(self.__class__.allowed_tools),
            "model_role": self.model_role,
        }

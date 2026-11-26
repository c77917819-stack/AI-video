from __future__ import annotations

from pathlib import Path

from app.jsonutil import extract_json
from app.llm import LocalLLM
from app.prompts import SYSTEM
from app.tools.kit import ToolKit

SKILLS_DIR = Path(__file__).resolve().parent.parent / "skills"


class Agent:
    name: str = "agent"
    skill_file: str = ""
    allowed_tools: tuple[str, ...] = ()
    # write | review — which settings model slot to use
    model_role: str = "write"

    def __init__(self, llm_factory, toolkit: ToolKit) -> None:
        self._llm_factory = llm_factory
        self.toolkit = toolkit
        self.skill = self._load_skill()

    def _load_skill(self) -> str:
        if not self.skill_file:
            return ""
        path = SKILLS_DIR / self.skill_file
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def llm(self) -> LocalLLM:
        return self._llm_factory(self.model_role)

    def ask_json(self, prompt: str, *, temperature: float | None = None) -> dict:
        from app import runlog

        system = SYSTEM
        if self.skill:
            system = SYSTEM + "\n\n你必须遵守下列技能说明：\n" + self.skill
        runlog.log(f"[{self.name}] 调用模型生成 JSON…", kind="agent")
        text = self.llm().chat(system, prompt, temperature=temperature)
        runlog.log(f"[{self.name}] 模型返回 {len(text or '')} 字，解析中", kind="agent")
        try:
            data = extract_json(text)
        except Exception as exc:
            runlog.log(f"[{self.name}] JSON 解析失败：{exc}", kind="error")
            raise RuntimeError(f"模型没有返回可解析的 JSON：{text[:400]}") from exc
        preview = str(data)[:240].replace("\n", " ")
        runlog.log(f"[{self.name}] 解析成功：{preview}{'…' if len(str(data)) > 240 else ''}", kind="agent")
        return data

    def ask_text(self, messages: list[dict], *, temperature: float | None = None) -> str:
        from app import runlog

        runlog.log(f"[{self.name}] 调用模型生成文本…", kind="agent")
        text = self.llm().chat_messages(messages, temperature=temperature)
        runlog.log(f"[{self.name}] 文本返回 {len(text or '')} 字", kind="agent")
        return text

    def use(self, tool_name: str, **kwargs):
        from app import runlog

        allowed = self.__class__.allowed_tools
        if allowed and tool_name not in allowed:
            raise RuntimeError(f"{self.name} 不能调用工具 {tool_name}")
        skip = {"get_novel", "get_chapter", "get_chapter_bundle", "load_chat", "get_chat"}
        if tool_name not in skip:
            nice = {k: v for k, v in kwargs.items() if k not in {"novel", "data", "chat"} or not isinstance(v, (dict, list))}
            runlog.log(f"[{self.name}] 工具 {tool_name} {nice}", kind="tool")
        return self.toolkit.call(tool_name, **kwargs)

    def info(self) -> dict:
        return {
            "name": self.name,
            "skill": self.skill_file,
            "tools": list(self.__class__.allowed_tools),
            "model_role": self.model_role,
        }

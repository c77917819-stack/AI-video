"""OpenAI-compatible chat client for a local model (Ollama, LM Studio, vLLM)."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from typing import Any


class LLMError(RuntimeError):
    pass


class LocalLLM:
    def __init__(
        self,
        base_url: str = "http://127.0.0.1:11434/v1",
        api_key: str = "ollama",
        model: str = "",
        temperature: float = 0.8,
        max_tokens: int = 4096,
        timeout: int = 300,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key or "ollama"
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout

    def chat(
        self,
        system: str,
        user: str,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        return self.chat_messages(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=temperature,
            max_tokens=max_tokens,
        )

    def chat_json(
        self,
        messages: list[dict],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> dict:
        from app.jsonutil import extract_json

        text = self.chat_messages(messages, temperature=temperature, max_tokens=max_tokens)
        try:
            return extract_json(text)
        except (ValueError, json.JSONDecodeError) as exc:
            raise LLMError(f"模型未返回可用 JSON：{(text or '')[:180]}") from exc

    def chat_messages(
        self,
        messages: list[dict],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        if not self.model:
            raise LLMError("还没有选择模型。先在设置里填写，或点击「获取模型」。")
        token_budget = int(max_tokens) if max_tokens is not None else int(self.max_tokens)
        # Keep within a sane ceiling; Ollama maps this to num_predict.
        token_budget = max(256, min(token_budget, 16384))
        payload = {
            "model": self.model,
            "temperature": self.temperature if temperature is None else temperature,
            "max_tokens": token_budget,
            "messages": messages,
        }
        url = f"{self.base_url}/chat/completions"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )

        result: dict[str, Any] = {"body": None, "error": None}

        def worker() -> None:
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    result["body"] = json.loads(resp.read().decode("utf-8"))
            except Exception as exc:  # noqa: BLE001 - funnel into result
                result["error"] = exc

        thread = threading.Thread(target=worker, name="llm-call", daemon=True)
        thread.start()
        started = time.time()
        last_beat = 0
        while thread.is_alive():
            thread.join(timeout=1.0)
            waited = int(time.time() - started)
            if waited and waited - last_beat >= 5:
                last_beat = waited
                try:
                    from app import runlog

                    runlog.log(
                        f"…模型生成中（{self.model}）已等待 {waited}s",
                        kind="heartbeat",
                    )
                except Exception:
                    pass
        if result["error"] is not None:
            exc = result["error"]
            if isinstance(exc, urllib.error.HTTPError):
                detail = exc.read().decode("utf-8", errors="replace")[:500]
                raise LLMError(f"模型接口 {exc.code}：{detail}") from exc
            if isinstance(exc, urllib.error.URLError):
                raise LLMError(
                    f"连不上本地模型 {self.base_url}。请先启动 Ollama 或兼容服务。({exc.reason})"
                ) from exc
            raise LLMError(str(exc)) from exc
        body = result["body"]
        try:
            return body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"模型响应格式无法识别：{body}") from exc

    def list_models(self) -> list[str]:
        url = f"{self.base_url}/models"
        req = urllib.request.Request(
            url,
            headers={"Authorization": f"Bearer {self.api_key}"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
            raise LLMError(f"获取模型失败 {exc.code}：{detail}") from exc
        except urllib.error.URLError as exc:
            raise LLMError(
                f"连不上 {self.base_url}。本地模型服务还没启动。({exc.reason})"
            ) from exc
        data: Any = body.get("data", body.get("models", []))
        names: list[str] = []
        if isinstance(data, list):
            for item in data:
                if isinstance(item, str):
                    names.append(item)
                elif isinstance(item, dict):
                    name = item.get("id") or item.get("name")
                    if name:
                        names.append(str(name))
        return names

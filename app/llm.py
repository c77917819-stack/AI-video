"""OpenAI-compatible chat client for a local model (Ollama, LM Studio, vLLM)."""

from __future__ import annotations

import codecs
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

    def _token_budget(self, max_tokens: int | None) -> int:
        token_budget = int(max_tokens) if max_tokens is not None else int(self.max_tokens)
        return max(256, min(token_budget, 16384))

    def chat_messages(
        self,
        messages: list[dict],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        if not self.model:
            raise LLMError("还没有选择模型。先在设置里填写，或点击「获取模型」。")
        from app.contextkit import inject_system_messages

        messages = inject_system_messages(list(messages or []))
        token_budget = self._token_budget(max_tokens)
        payload = {
            "model": self.model,
            "temperature": self.temperature if temperature is None else temperature,
            "max_tokens": token_budget,
            "messages": messages,
            # Qwen3 关思考：Ollama 认 think，llama.cpp/llama-server 只认
            # chat_template_kwargs.enable_thinking。两个都发，否则思考模型会把
            # 正文全写进 reasoning_content，content 为空 → JSON 解析失败。
            "think": False,
            "chat_template_kwargs": {"enable_thinking": False},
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
            raise self._wrap_http_error(result["error"])
        body = result["body"]
        try:
            return self._message_text(body["choices"][0]["message"])
        except (KeyError, IndexError, TypeError, LLMError) as exc:
            raise LLMError(f"模型响应格式无法识别：{body}") from exc

    def stream_chat_messages(
        self,
        messages: list[dict],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ):
        """Yield content token deltas from an OpenAI-compatible streaming chat API."""
        if not self.model:
            raise LLMError("还没有选择模型。先在设置里填写，或点击「获取模型」。")
        from app.contextkit import inject_system_messages

        messages = inject_system_messages(list(messages or []))
        payload = {
            "model": self.model,
            "temperature": self.temperature if temperature is None else temperature,
            "max_tokens": self._token_budget(max_tokens),
            "messages": messages,
            "stream": True,
            "think": False,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        url = f"{self.base_url}/chat/completions"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
                "Accept": "text/event-stream",
            },
            method="POST",
        )
        try:
            resp = urllib.request.urlopen(req, timeout=self.timeout)
        except Exception as exc:  # noqa: BLE001
            raise self._wrap_http_error(exc) from exc

        with resp:
            # Incremental UTF-8: never decode mid-character byte cuts (was causing ��).
            decoder = codecs.getincrementaldecoder("utf-8")("replace")
            buf = ""
            # 流式必须用 read1（有多少读多少）；resp.read(4096) 会等满 4KB 或 EOF，
            # 导致整段回复攒到结束才一次性出现（对话看起来「一下全出来」）。
            read_chunk = getattr(resp, "read1", None) or resp.read
            while True:
                chunk = read_chunk(4096)
                if not chunk:
                    buf += decoder.decode(b"", final=True)
                    break
                buf += decoder.decode(chunk)
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    line = line.strip()
                    if not line:
                        continue
                    if line.startswith(":"):
                        continue
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        return
                    try:
                        obj = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    choices = obj.get("choices") or []
                    if not choices:
                        continue
                    delta_obj = choices[0].get("delta") or {}
                    # 只取正文。Qwen3 若没关掉思考，思维链会进 reasoning_content；
                    # 把它当正文吐给前端，用户看到的全是「好的，我现在需要处理…」
                    # 这种模型自言自语。宁可少显示，也不能把思考当答案。
                    delta = delta_obj.get("content") or ""
                    if delta:
                        yield str(delta)
            # Flush any trailing complete SSE line left without final \n
            line = buf.strip()
            if line.startswith("data:"):
                data = line[5:].strip()
                if data and data != "[DONE]":
                    try:
                        obj = json.loads(data)
                        delta_obj = ((obj.get("choices") or [{}])[0].get("delta") or {})
                        delta = delta_obj.get("content") or ""
                        if delta:
                            yield str(delta)
                    except json.JSONDecodeError:
                        pass

    @staticmethod
    def _message_text(message: dict | None) -> str:
        """只认 content。

        Qwen3 若没关掉思考，会把正文写进 reasoning_content 而 content 为空。
        以前这里回落到 reasoning，结果把模型自言自语当成答复存进对话。
        现在直接报错，让上层看到真实原因（并在 ask_json 里重试）。
        """
        msg = message or {}
        content = str(msg.get("content") or "").strip()
        if content:
            return content
        for key in ("reasoning", "reasoning_content"):
            if str(msg.get(key) or "").strip():
                raise LLMError(
                    "模型把回答写进了思考通道（reasoning_content），正文为空。"
                    "请确认 llama-server 的 --jinja 已开启，且请求带了 "
                    "chat_template_kwargs.enable_thinking=false。"
                )
        raise LLMError(f"模型返回空内容：{msg}")

    @staticmethod
    def _wrap_http_error(exc: Exception) -> LLMError:
        if isinstance(exc, urllib.error.HTTPError):
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            return LLMError(f"模型接口 {exc.code}：{detail}")
        if isinstance(exc, urllib.error.URLError):
            return LLMError(f"连不上本地模型服务。({exc.reason})")
        return LLMError(str(exc))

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

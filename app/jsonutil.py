"""Extract a JSON object from a model response (fences + truncated repair)."""

from __future__ import annotations

import json
import re
from typing import Any


def _strip_fences(text: str) -> str:
    raw = text.strip()
    # Complete ```json ... ``` or ``` ... ```
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw, re.IGNORECASE)
    if fenced:
        return fenced.group(1).strip()
    # Truncated opening fence: ```json\n{...
    open_fence = re.match(r"```(?:json)?\s*\n?([\s\S]*)", raw, re.IGNORECASE)
    if open_fence and "{" in open_fence.group(1):
        return open_fence.group(1).strip()
    return raw


def _unescape_partial(s: str) -> str:
    """Best-effort unescape for a possibly truncated JSON string body."""
    out: list[str] = []
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s):
            nxt = s[i + 1]
            mapping = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\", "/": "/"}
            if nxt in mapping:
                out.append(mapping[nxt])
                i += 2
                continue
            if nxt == "u" and i + 5 < len(s):
                hexpart = s[i + 2 : i + 6]
                if re.fullmatch(r"[0-9a-fA-F]{4}", hexpart):
                    out.append(chr(int(hexpart, 16)))
                    i += 6
                    continue
            out.append(nxt)
            i += 2
            continue
        if ch == "\\" and i == len(s) - 1:
            break  # dangling escape at truncation
        out.append(ch)
        i += 1
    return "".join(out)


def _repair_truncated_object(blob: str) -> str:
    """Close open strings / braces / brackets so json.loads can succeed."""
    s = blob.rstrip()
    # Drop trailing incomplete escape
    if s.endswith("\\"):
        s = s[:-1]

    in_string = False
    escape = False
    stack: list[str] = []
    i = 0
    while i < len(s):
        ch = s[i]
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if stack and stack[-1] == ch:
                stack.pop()
        i += 1

    if in_string:
        # Remove dangling backslash before closing
        if s.endswith("\\"):
            s = s[:-1]
        s += '"'

    # Trailing comma before we close containers
    s = re.sub(r",\s*$", "", s)

    # Bare key without value: "plan_next":   or "foo":
    s = re.sub(r',?\s*"[^"\\]*(?:\\.[^"\\]*)*"\s*:\s*$', "", s)
    s = re.sub(r",\s*$", "", s)

    while stack:
        s += stack.pop()
    return s


def _regex_chapter_fields(blob: str) -> dict[str, Any] | None:
    """Last-resort: pull title/text (and friends) from truncated chapter JSON."""
    title_m = re.search(r'"title"\s*:\s*"((?:\\.|[^"\\])*)"', blob)
    # text may be unclosed
    text_m = re.search(r'"text"\s*:\s*"((?:\\.|[^"\\])*)', blob)
    if not text_m and not title_m:
        return None
    data: dict[str, Any] = {}
    if title_m:
        data["title"] = _unescape_partial(title_m.group(1))
    if text_m:
        data["text"] = _unescape_partial(text_m.group(1)).rstrip()
        data["_truncated"] = True
    plan_m = re.search(r'"plan_next"\s*:\s*"((?:\\.|[^"\\])*)"', blob)
    if plan_m:
        data["plan_next"] = _unescape_partial(plan_m.group(1))
    # short-story chapters array: at least recover partial first chapter texts if present
    if '"chapters"' in blob and "chapters" not in data:
        chapters = []
        for m in re.finditer(
            r'\{\s*"number"\s*:\s*(\d+)\s*,\s*"title"\s*:\s*"((?:\\.|[^"\\])*)"\s*,\s*"text"\s*:\s*"((?:\\.|[^"\\])*)',
            blob,
        ):
            chapters.append(
                {
                    "number": int(m.group(1)),
                    "title": _unescape_partial(m.group(2)),
                    "text": _unescape_partial(m.group(3)).rstrip(),
                }
            )
        if chapters:
            data["chapters"] = chapters
            data["_truncated"] = True
    return data if data else None


def extract_json(text: str) -> dict:
    if not text or not str(text).strip():
        raise ValueError("模型返回为空")
    raw = _strip_fences(str(text))
    start = raw.find("{")
    if start < 0:
        raise ValueError("未找到 JSON 对象")
    blob = raw[start:]

    candidates: list[str] = []
    end = blob.rfind("}")
    if end > 0:
        candidates.append(blob[: end + 1])
    candidates.append(blob)
    candidates.append(_repair_truncated_object(blob))

    seen: set[str] = set()
    last_err: Exception | None = None
    for cand in candidates:
        if not cand or cand in seen:
            continue
        seen.add(cand)
        try:
            data = json.loads(cand)
        except json.JSONDecodeError as exc:
            last_err = exc
            continue
        if isinstance(data, dict):
            return data
        last_err = ValueError("模型返回的不是 JSON 对象")

    fallback = _regex_chapter_fields(blob)
    if fallback:
        return fallback

    raise ValueError(f"JSON 解析失败：{last_err or 'unknown'}")

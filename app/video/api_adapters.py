"""Unified external video API provider adapters and normalized error mapping.

Routing layer NEVER parses provider-specific raw errors. Every adapter maps
HTTP/provider responses into one of the 8 normalized statuses:
  queued | running | succeeded | failed |
  moderation_rejected | quota_exhausted | rate_limited | timeout
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from app.video.routing_config import resolve_api_key

STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_SUCCEEDED = "succeeded"
STATUS_FAILED = "failed"
STATUS_MODERATION_REJECTED = "moderation_rejected"
STATUS_QUOTA_EXHAUSTED = "quota_exhausted"
STATUS_RATE_LIMITED = "rate_limited"
STATUS_TIMEOUT = "timeout"

NORMALIZED_STATUSES = {
    STATUS_QUEUED,
    STATUS_RUNNING,
    STATUS_SUCCEEDED,
    STATUS_FAILED,
    STATUS_MODERATION_REJECTED,
    STATUS_QUOTA_EXHAUSTED,
    STATUS_RATE_LIMITED,
    STATUS_TIMEOUT,
}

TERMINAL_FAILURE_STATUSES = {
    STATUS_FAILED,
    STATUS_MODERATION_REJECTED,
    STATUS_QUOTA_EXHAUSTED,
    STATUS_RATE_LIMITED,
    STATUS_TIMEOUT,
}


def _find_ffmpeg() -> str | None:
    candidates = [
        shutil.which("ffmpeg"),
        str(Path.home() / ".local" / "bin" / "ffmpeg"),
        "/usr/bin/ffmpeg",
    ]
    try:
        import imageio_ffmpeg

        candidates.insert(0, imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        pass
    for c in candidates:
        if c and Path(c).exists():
            return c
    return None


def _encode_image_data_uri(image_path: str | Path | None) -> str:
    if not image_path:
        return ""
    p = Path(image_path)
    if not p.is_file():
        return ""
    ext = p.suffix.lower().lstrip(".")
    mime = "image/jpeg" if ext in {"jpg", "jpeg"} else ("image/webp" if ext == "webp" else "image/png")
    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def _encode_image_b64(image_path: str | Path | None) -> str:
    if not image_path:
        return ""
    p = Path(image_path)
    if not p.is_file():
        return ""
    return base64.b64encode(p.read_bytes()).decode("ascii")


def normalize_error_status(
    *,
    http_status: int | None = None,
    code: str | int | None = None,
    message: str = "",
) -> str:
    """Normalize HTTP status / provider error code / message to unified status."""
    msg = f"{code or ''} {message or ''}".lower()
    if http_status == 402 or any(
        k in msg
        for k in (
            "quota",
            "insufficient_balance",
            "insufficient balance",
            "insufficient_quota",
            "out of credit",
            "billing",
            "payment required",
            "balance not enough",
            "欠费",
            "余额不足",
            "额度不足",
        )
    ):
        return STATUS_QUOTA_EXHAUSTED
    if http_status == 429 or any(
        k in msg for k in ("rate limit", "rate_limit", "too many requests", "qps", "限流")
    ):
        return STATUS_RATE_LIMITED
    if any(
        k in msg
        for k in (
            "moderation",
            "safety",
            "policy_violation",
            "content_policy",
            "nsfw",
            "sensitive",
            "审核",
            "违规",
            "风险内容",
        )
    ):
        return STATUS_MODERATION_REJECTED
    if http_status in {408, 504} or "timeout" in msg or "timed out" in msg or "超时" in msg:
        return STATUS_TIMEOUT
    return STATUS_FAILED


def normalize_raw_status(raw_status: Any, *, message: str = "", code: Any = None) -> str:
    s = str(raw_status or "").strip().lower()
    if s in NORMALIZED_STATUSES:
        return s
    if s in {"pending", "submitted", "created", "waiting", "in_queue", "queued", "preparing", "queueing"}:
        return STATUS_QUEUED
    if s in {"processing", "in_progress", "generating", "running", "rendering"}:
        return STATUS_RUNNING
    if s in {"succeed", "succeeded", "success", "completed", "done", "finished"}:
        return STATUS_SUCCEEDED
    if s in {"rejected", "blocked", "censored", "moderation_failed", "safety_rejected"}:
        return STATUS_MODERATION_REJECTED
    if s in {"quota_exceeded", "insufficient_quota", "out_of_quota", "billing_error"}:
        return STATUS_QUOTA_EXHAUSTED
    if s in {"throttled", "rate_limit", "too_many_requests"}:
        return STATUS_RATE_LIMITED
    if s in {"timed_out", "expired"}:
        return STATUS_TIMEOUT
    if s in {"error", "failed", "failure", "canceled", "cancelled"}:
        return normalize_error_status(code=code, message=message)
    return STATUS_RUNNING if not message else normalize_error_status(code=code, message=message)


def _http_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
    timeout: float = 30.0,
) -> tuple[int, dict[str, Any], str]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req_headers = {"Accept": "application/json"}
    if data is not None:
        req_headers["Content-Type"] = "application/json"
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw) if raw.strip() else {}
            except Exception:
                parsed = {"raw_text": raw[:500]}
            return int(resp.status), (parsed if isinstance(parsed, dict) else {"data": parsed}), ""
    except urllib.error.HTTPError as exc:
        raw = ""
        try:
            raw = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        try:
            parsed = json.loads(raw) if raw.strip() else {}
        except Exception:
            parsed = {"raw_text": raw[:500]}
        err_msg = str(
            (parsed.get("message") if isinstance(parsed, dict) else None)
            or (parsed.get("error") if isinstance(parsed, dict) else None)
            or raw[:300]
            or exc.reason
        )
        return int(exc.code), (parsed if isinstance(parsed, dict) else {}), err_msg
    except TimeoutError as exc:
        return 408, {}, f"timeout: {exc}"
    except Exception as exc:
        return 0, {}, str(exc)[:300]


def _extract_nested(obj: Any, dotted_path: str) -> Any:
    cur = obj
    for part in dotted_path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit():
            idx = int(part)
            cur = cur[idx] if 0 <= idx < len(cur) else None
        else:
            return None
    return cur


class VideoProviderAdapter(ABC):
    """Unified interface for all external video generation API adapters."""

    provider_type: str = "base"

    @abstractmethod
    def test_connection(self, config: dict[str, Any]) -> dict[str, Any]:
        """Verify endpoint reachability and credentials. Returns {ok, status, message}."""

    @abstractmethod
    def submit(self, shot: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
        """Submit async video generation task.

        Returns:
            {
              "ok": bool,
              "remote_task_id": str,
              "raw_status": str,
              "status": normalized_status,
              "cost_estimate": float,
              "error_message": str,
              "raw": dict,
            }
        """

    @abstractmethod
    def query(self, remote_task_id: str, config: dict[str, Any]) -> dict[str, Any]:
        """Poll async video generation task.

        Returns normalized status in NORMALIZED_STATUSES:
            {
              "status": normalized_status,
              "video_url": str | None,
              "local_path": str | None,
              "cost_actual": float,
              "error_message": str,
              "raw": dict,
            }
        """

    @abstractmethod
    def download(self, result: dict[str, Any], dest: str, config: dict[str, Any] | None = None) -> str:
        """Download or copy finished video to dest path. Returns dest path string."""

    @abstractmethod
    def cancel(self, remote_task_id: str, config: dict[str, Any]) -> bool:
        """Best-effort cancel of remote async task."""


class GenericAsyncVideoAdapter(VideoProviderAdapter):
    """Standard async HTTP video protocol adapter.

    Default endpoints (overridable via config["extra"]):
      - POST {base_url}/tasks
      - GET  {base_url}/tasks/{id}
      - POST {base_url}/tasks/{id}/cancel
      - GET  {base_url}/health  (or GET {base_url}/models for test_connection)
    Auth: Authorization: Bearer <api_key>
    """

    provider_type = "generic_async"

    def _headers(self, config: dict[str, Any]) -> dict[str, str]:
        data_root = config.get("_data_root")
        key = resolve_api_key(config, data_root=Path(data_root) if data_root else None)
        headers: dict[str, str] = {}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        extra_headers = (config.get("extra") or {}).get("headers")
        if isinstance(extra_headers, dict):
            for k, v in extra_headers.items():
                if str(k).strip():
                    headers[str(k)] = str(v)
        return headers

    def test_connection(self, config: dict[str, Any]) -> dict[str, Any]:
        base = str(config.get("base_url") or "").strip().rstrip("/")
        if not base:
            return {"ok": False, "status": STATUS_FAILED, "message": "缺少 base_url"}
        extra = config.get("extra") or {}
        health_path = str(extra.get("health_path") or "/health").strip()
        if not health_path.startswith("/"):
            health_path = "/" + health_path
        code, body, err = _http_json(
            f"{base}{health_path}",
            method="GET",
            headers=self._headers(config),
            timeout=10.0,
        )
        if 200 <= code < 300:
            return {"ok": True, "status": STATUS_SUCCEEDED, "message": f"连接成功 (HTTP {code})", "raw": body}
        # Fallback: try /models or base_url HEAD/GET if /health returned 404
        if code == 404:
            code2, body2, err2 = _http_json(
                f"{base}/models",
                method="GET",
                headers=self._headers(config),
                timeout=10.0,
            )
            if 200 <= code2 < 300:
                return {"ok": True, "status": STATUS_SUCCEEDED, "message": f"连接成功 (HTTP {code2})", "raw": body2}
            code, err = code2, err2
        norm = normalize_error_status(http_status=code, message=err)
        return {"ok": False, "status": norm, "message": f"连接失败 (HTTP {code}): {err}"}

    def submit(self, shot: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
        base = str(config.get("base_url") or "").strip().rstrip("/")
        if not base:
            return {
                "ok": False,
                "remote_task_id": "",
                "raw_status": "missing_base_url",
                "status": STATUS_FAILED,
                "cost_estimate": 0.0,
                "error_message": "缺少 base_url",
                "raw": {},
            }
        extra = config.get("extra") or {}
        submit_path = str(extra.get("submit_path") or "/tasks").strip()
        if not submit_path.startswith("/"):
            submit_path = "/" + submit_path

        model = str(config.get("model") or "").strip()
        model_map = config.get("model_map") or {}
        perf = str(shot.get("performance_type") or "").strip()
        if perf and perf in model_map:
            model = str(model_map[perf])

        cam_motion = str(shot.get("camera_motion_en") or "").strip()
        prompt_text = str(shot.get("i2v_prompt") or shot.get("action_desc_en") or shot.get("visual") or "").strip()
        if cam_motion and cam_motion.lower() not in prompt_text.lower() and str(shot.get("camera_complexity") or "") != "static":
            prompt_text = f"{prompt_text}, {cam_motion}".strip(", ")
        payload: dict[str, Any] = {
            "model": model,
            "prompt": prompt_text,
            "duration": float(shot.get("target_sec") or shot.get("seconds") or 4.0),
            "resolution": (config.get("capabilities") or {}).get("resolutions", ["720p"])[0],
        }
        if cam_motion:
            payload["camera_motion_en"] = cam_motion
        if shot.get("camera_complexity"):
            payload["camera_complexity"] = str(shot.get("camera_complexity"))
        if shot.get("camera_purpose"):
            payload["camera_purpose"] = str(shot.get("camera_purpose"))
        if shot.get("camera_start_end") or shot.get("start_end"):
            payload["camera_start_end"] = str(shot.get("camera_start_end") or shot.get("start_end"))
        img_path = shot.get("first_frame_path") or shot.get("image_path")
        if img_path and (config.get("capabilities") or {}).get("first_frame", True):
            payload["first_frame_image"] = _encode_image_data_uri(img_path)
        audio_path = shot.get("audio_path")
        if audio_path and (config.get("capabilities") or {}).get("native_lipsync", False):
            payload["audio_path"] = str(audio_path)

        code, body, err = _http_json(
            f"{base}{submit_path}",
            method="POST",
            headers=self._headers(config),
            payload=payload,
            timeout=min(60.0, float(config.get("timeout_sec") or 600)),
        )
        if not (200 <= code < 300):
            norm = normalize_error_status(
                http_status=code,
                code=body.get("code") if isinstance(body, dict) else None,
                message=err,
            )
            return {
                "ok": False,
                "remote_task_id": "",
                "raw_status": str(code),
                "status": norm,
                "cost_estimate": 0.0,
                "error_message": err or f"HTTP {code}",
                "raw": body,
            }

        id_field = str(extra.get("task_id_field") or "task_id")
        task_id = str(
            _extract_nested(body, id_field)
            or body.get("id")
            or body.get("task_id")
            or _extract_nested(body, "data.task_id")
            or _extract_nested(body, "data.id")
            or ""
        ).strip()
        raw_status = str(body.get("status") or _extract_nested(body, "data.status") or "queued")
        cost_est = float(body.get("cost_estimate") or extra.get("cost_per_call") or 0.0)
        if not task_id:
            return {
                "ok": False,
                "remote_task_id": "",
                "raw_status": raw_status,
                "status": STATUS_FAILED,
                "cost_estimate": 0.0,
                "error_message": "API 未返回 task_id",
                "raw": body,
            }
        return {
            "ok": True,
            "remote_task_id": task_id,
            "raw_status": raw_status,
            "status": normalize_raw_status(raw_status),
            "cost_estimate": cost_est,
            "error_message": "",
            "raw": body,
        }

    def query(self, remote_task_id: str, config: dict[str, Any]) -> dict[str, Any]:
        base = str(config.get("base_url") or "").strip().rstrip("/")
        extra = config.get("extra") or {}
        query_tmpl = str(extra.get("query_path") or "/tasks/{id}").strip()
        path = query_tmpl.replace("{id}", str(remote_task_id))
        if not path.startswith("/"):
            path = "/" + path
        code, body, err = _http_json(
            f"{base}{path}",
            method="GET",
            headers=self._headers(config),
            timeout=30.0,
        )
        if not (200 <= code < 300):
            norm = normalize_error_status(
                http_status=code,
                code=body.get("code") if isinstance(body, dict) else None,
                message=err,
            )
            return {
                "status": norm,
                "video_url": None,
                "local_path": None,
                "cost_actual": 0.0,
                "error_message": err or f"HTTP {code}",
                "raw": body,
            }
        status_field = str(extra.get("status_field") or "status")
        url_field = str(extra.get("video_url_field") or "video_url")
        raw_status = (
            _extract_nested(body, status_field)
            or body.get("status")
            or _extract_nested(body, "data.status")
            or ""
        )
        err_msg = str(
            body.get("error_message")
            or body.get("error")
            or _extract_nested(body, "data.error_message")
            or ""
        )
        norm = normalize_raw_status(raw_status, message=err_msg, code=body.get("code"))
        video_url = (
            _extract_nested(body, url_field)
            or body.get("video_url")
            or _extract_nested(body, "result.video_url")
            or _extract_nested(body, "data.video_url")
        )
        cost_actual = float(
            body.get("cost_actual")
            or body.get("cost")
            or _extract_nested(body, "data.cost")
            or extra.get("cost_per_call")
            or 0.0
        )
        return {
            "status": norm,
            "video_url": str(video_url) if video_url else None,
            "local_path": None,
            "cost_actual": cost_actual,
            "error_message": err_msg,
            "raw": body,
        }

    def download(self, result: dict[str, Any], dest: str, config: dict[str, Any] | None = None) -> str:
        dest_p = Path(dest)
        dest_p.parent.mkdir(parents=True, exist_ok=True)
        local_src = result.get("local_path")
        if local_src and Path(local_src).is_file():
            shutil.copyfile(local_src, dest_p)
            return str(dest_p)
        video_url = str(result.get("video_url") or "").strip()
        if not video_url:
            raise RuntimeError("API 结果缺少 video_url，无法下载")
        headers = self._headers(config or {}) if config else {}
        req = urllib.request.Request(video_url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=180.0) as resp, dest_p.open("wb") as fh:
            shutil.copyfileobj(resp, fh)
        return str(dest_p)

    def cancel(self, remote_task_id: str, config: dict[str, Any]) -> bool:
        base = str(config.get("base_url") or "").strip().rstrip("/")
        if not base or not remote_task_id:
            return False
        extra = config.get("extra") or {}
        cancel_tmpl = str(extra.get("cancel_path") or "/tasks/{id}/cancel").strip()
        path = cancel_tmpl.replace("{id}", str(remote_task_id))
        if not path.startswith("/"):
            path = "/" + path
        code, _, _ = _http_json(
            f"{base}{path}",
            method="POST",
            headers=self._headers(config),
            payload={},
            timeout=10.0,
        )
        return 200 <= code < 300


class KlingVideoAdapter(VideoProviderAdapter):
    """Real direct adapter for 可灵 (Kling) official async image2video API.

    Credentials:
      - Reads from api_key_env or encrypted secret store (zero hardcoded keys).
      - Supports either direct Bearer token OR 'access_key:secret_key' (HS256 JWT).
    Default base_url: https://api.klingai.com
    Endpoints:
      - POST /v1/videos/image2video
      - GET  /v1/videos/image2video/{task_id}
    """

    provider_type = "kling"
    DEFAULT_BASE_URL = "https://api.klingai.com"

    @staticmethod
    def _b64url(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")

    def _build_token(self, raw_key: str) -> str:
        if ":" not in raw_key:
            return raw_key
        ak, sk = raw_key.split(":", 1)
        ak, sk = ak.strip(), sk.strip()
        now = int(time.time())
        header = self._b64url(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
        payload = self._b64url(
            json.dumps({"iss": ak, "exp": now + 1800, "nbf": now - 5}, separators=(",", ":")).encode("utf-8")
        )
        sig = hmac.new(sk.encode("utf-8"), f"{header}.{payload}".encode("ascii"), hashlib.sha256).digest()
        return f"{header}.{payload}.{self._b64url(sig)}"

    def _headers(self, config: dict[str, Any]) -> dict[str, str]:
        data_root = config.get("_data_root")
        raw_key = resolve_api_key(config, data_root=Path(data_root) if data_root else None)
        headers: dict[str, str] = {}
        if raw_key:
            headers["Authorization"] = f"Bearer {self._build_token(raw_key)}"
        return headers

    def _base(self, config: dict[str, Any]) -> str:
        return str(config.get("base_url") or self.DEFAULT_BASE_URL).strip().rstrip("/")

    @staticmethod
    def _map_kling_error(http_status: int, code: Any, message: str) -> str:
        try:
            ci = int(code)
        except (TypeError, ValueError):
            ci = None
        # Kling official error codes:
        # 1100/1101/1102 = account/balance/resource pack exhausted
        # 1300/1301 = content policy / moderation rejected
        # 1302/1303 = QPS / concurrency rate limit
        if ci in {1100, 1101, 1102}:
            return STATUS_QUOTA_EXHAUSTED
        if ci in {1300, 1301}:
            return STATUS_MODERATION_REJECTED
        if ci in {1302, 1303}:
            return STATUS_RATE_LIMITED
        return normalize_error_status(http_status=http_status, code=code, message=message)

    def test_connection(self, config: dict[str, Any]) -> dict[str, Any]:
        data_root = config.get("_data_root")
        raw_key = resolve_api_key(config, data_root=Path(data_root) if data_root else None)
        if not raw_key:
            return {"ok": False, "status": STATUS_FAILED, "message": "未配置可灵 API Key（请设置 api_key_env 或填写密钥）"}
        base = self._base(config)
        code, body, err = _http_json(
            f"{base}/v1/videos/image2video?pageNum=1&pageSize=1",
            method="GET",
            headers=self._headers(config),
            timeout=10.0,
        )
        if 200 <= code < 300 and int(body.get("code") or 0) == 0:
            return {"ok": True, "status": STATUS_SUCCEEDED, "message": "可灵 API 连接成功", "raw": body}
        norm = self._map_kling_error(code, body.get("code"), err or str(body.get("message") or ""))
        return {"ok": False, "status": norm, "message": f"可灵连接失败 (HTTP {code}): {err or body.get('message', '')}"}

    def submit(self, shot: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
        base = self._base(config)
        extra = config.get("extra") or {}
        model = str(config.get("model") or "kling-v1-6").strip()
        dur = float(shot.get("target_sec") or shot.get("seconds") or 5.0)
        # Kling supports 5 or 10 seconds
        kling_dur = "10" if dur > 6.5 else "5"
        payload: dict[str, Any] = {
            "model_name": model,
            "mode": str(extra.get("mode") or "std"),
            "duration": kling_dur,
            "prompt": (
                (lambda _p, _c: f"{_p}, {_c}".strip(", ") if (_c and _c.lower() not in _p.lower() and str(shot.get("camera_complexity") or "") != "static") else _p)(
                    str(shot.get("i2v_prompt") or shot.get("action_desc_en") or shot.get("visual") or "").strip(),
                    str(shot.get("camera_motion_en") or "").strip(),
                )
            ),
            "cfg_scale": float(extra.get("cfg_scale") or 0.5),
        }
        img_path = shot.get("first_frame_path") or shot.get("image_path")
        if img_path:
            payload["image"] = _encode_image_b64(img_path)

        code, body, err = _http_json(
            f"{base}/v1/videos/image2video",
            method="POST",
            headers=self._headers(config),
            payload=payload,
            timeout=60.0,
        )
        api_code = body.get("code")
        if not (200 <= code < 300) or (api_code is not None and int(api_code) != 0):
            msg = err or str(body.get("message") or f"HTTP {code}")
            norm = self._map_kling_error(code, api_code, msg)
            return {
                "ok": False,
                "remote_task_id": "",
                "raw_status": str(api_code if api_code is not None else code),
                "status": norm,
                "cost_estimate": 0.0,
                "error_message": msg,
                "raw": body,
            }
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        task_id = str(data.get("task_id") or "").strip()
        raw_status = str(data.get("task_status") or "submitted")
        cost_est = float(extra.get("cost_per_call") or (0.35 if kling_dur == "5" else 0.70))
        return {
            "ok": bool(task_id),
            "remote_task_id": task_id,
            "raw_status": raw_status,
            "status": normalize_raw_status(raw_status) if task_id else STATUS_FAILED,
            "cost_estimate": cost_est,
            "error_message": "" if task_id else "可灵未返回 task_id",
            "raw": body,
        }

    def query(self, remote_task_id: str, config: dict[str, Any]) -> dict[str, Any]:
        base = self._base(config)
        extra = config.get("extra") or {}
        code, body, err = _http_json(
            f"{base}/v1/videos/image2video/{remote_task_id}",
            method="GET",
            headers=self._headers(config),
            timeout=30.0,
        )
        api_code = body.get("code")
        if not (200 <= code < 300) or (api_code is not None and int(api_code) != 0):
            msg = err or str(body.get("message") or f"HTTP {code}")
            norm = self._map_kling_error(code, api_code, msg)
            return {
                "status": norm,
                "video_url": None,
                "local_path": None,
                "cost_actual": 0.0,
                "error_message": msg,
                "raw": body,
            }
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        raw_status = str(data.get("task_status") or "")
        status_msg = str(data.get("task_status_msg") or "")
        norm = normalize_raw_status(raw_status, message=status_msg)
        videos = (data.get("task_result") or {}).get("videos") or []
        video_url = videos[0].get("url") if (videos and isinstance(videos[0], dict)) else None
        cost_actual = float(extra.get("cost_per_call") or 0.35) if norm == STATUS_SUCCEEDED else 0.0
        return {
            "status": norm,
            "video_url": str(video_url) if video_url else None,
            "local_path": None,
            "cost_actual": cost_actual,
            "error_message": status_msg,
            "raw": body,
        }

    def download(self, result: dict[str, Any], dest: str, config: dict[str, Any] | None = None) -> str:
        dest_p = Path(dest)
        dest_p.parent.mkdir(parents=True, exist_ok=True)
        video_url = str(result.get("video_url") or "").strip()
        if not video_url:
            raise RuntimeError("可灵结果缺少 video_url")
        req = urllib.request.Request(video_url, method="GET")
        with urllib.request.urlopen(req, timeout=180.0) as resp, dest_p.open("wb") as fh:
            shutil.copyfileobj(resp, fh)
        return str(dest_p)

    def cancel(self, remote_task_id: str, config: dict[str, Any]) -> bool:
        # Kling public API does not expose a cancel endpoint; return False cleanly
        return False


class MinimaxVideoAdapter(VideoProviderAdapter):
    """Direct adapter for MiniMax Hailuo classic image-to-video API (China).

    Protocol (platform.minimaxi.com docs):
      - POST {base}/v1/video_generation
      - GET  {base}/v1/query/video_generation?task_id=...
      - GET  {base}/v1/files/retrieve?file_id=...  -> file.download_url
    Auth: HTTP Bearer API Key.
    Default base_url: https://api.minimaxi.com (also accepts api.minimax.cn / api.minimax.chat).
    Classic Hailuo video_generation has no public cancel endpoint; cancel() returns False.
    """

    provider_type = "minimax"
    DEFAULT_BASE_URL = "https://api.minimaxi.com"

    def _base(self, config: dict[str, Any]) -> str:
        return str(config.get("base_url") or self.DEFAULT_BASE_URL).strip().rstrip("/") or self.DEFAULT_BASE_URL

    def _headers(self, config: dict[str, Any]) -> dict[str, str]:
        data_root = config.get("_data_root")
        raw_key = resolve_api_key(config, data_root=Path(data_root) if data_root else None)
        headers: dict[str, str] = {}
        if raw_key:
            headers["Authorization"] = f"Bearer {raw_key}"
        return headers

    @staticmethod
    def _base_resp(body: dict[str, Any]) -> tuple[int | None, str]:
        br = body.get("base_resp") if isinstance(body.get("base_resp"), dict) else {}
        code_raw = br.get("status_code")
        try:
            code = int(code_raw) if code_raw is not None else None
        except (TypeError, ValueError):
            code = None
        msg = str(br.get("status_msg") or "").strip()
        return code, msg

    @staticmethod
    def _map_minimax_error(http_status: int, code: Any, message: str) -> str:
        try:
            ci = int(code)
        except (TypeError, ValueError):
            ci = None
        # MiniMax official error codes (video / file APIs):
        # 1001 timeout; 1002 / 1039 rate limit; 1004 / 2049 auth;
        # 1008 insufficient balance; 1026 / 1027 sensitive content.
        if ci in {1008}:
            return STATUS_QUOTA_EXHAUSTED
        if ci in {1026, 1027}:
            return STATUS_MODERATION_REJECTED
        if ci in {1002, 1039}:
            return STATUS_RATE_LIMITED
        if ci in {1001}:
            return STATUS_TIMEOUT
        return normalize_error_status(http_status=http_status, code=code, message=message)

    @staticmethod
    def _map_minimax_status(raw_status: str, *, message: str = "", code: Any = None) -> str:
        s = str(raw_status or "").strip()
        low = s.lower()
        if low in {"preparing", "queueing", "queued", "pending", "submitted"}:
            return STATUS_QUEUED
        if low in {"processing", "running", "generating"}:
            return STATUS_RUNNING
        if low in {"success", "succeeded", "completed", "done"}:
            return STATUS_SUCCEEDED
        if low in {"fail", "failed", "failure", "error"}:
            return MinimaxVideoAdapter._map_minimax_error(200, code, message or s)
        return normalize_raw_status(raw_status, message=message, code=code)

    @staticmethod
    def _pick_duration_resolution(model: str, shot: dict[str, Any], extra: dict[str, Any]) -> tuple[int, str]:
        """Choose shortest cheapest legal combo for the model.

        MiniMax-Hailuo-2.3 / 2.3-Fast: 768P 6|10, 1080P 6 only.
        MiniMax-Hailuo-02: 512P/768P 6|10, 1080P 6.
        Other I2V models: 720P 6 only.
        """
        m = (model or "").strip()
        requested_sec = float(shot.get("target_sec") or shot.get("seconds") or extra.get("duration") or 6)
        requested_res = str(extra.get("resolution") or shot.get("resolution") or "").strip().upper()

        if "Hailuo-02" in m:
            # Prefer 512P @ 6s when allowed (lowest cost)
            if requested_res in {"1080P", "1080"}:
                return 6, "1080P"
            if requested_res in {"768P", "768"}:
                dur = 10 if requested_sec > 8 else 6
                return dur, "768P"
            dur = 10 if requested_sec > 8 else 6
            return dur, "512P"

        if "Hailuo-2.3" in m or "Hailuo-2.3-Fast" in m or "2.3-Fast" in m or "2.3" in m:
            if requested_res in {"1080P", "1080"}:
                return 6, "1080P"
            dur = 10 if requested_sec > 8 else 6
            return dur, "768P"

        # I2V-01* and others: 720P / 6s only
        return 6, "720P"

    @staticmethod
    def _camera_directive(shot: dict[str, Any]) -> str:
        """Map camera_motion_en / camera fields to MiniMax [指令] when useful."""
        complexity = str(shot.get("camera_complexity") or "").strip().lower()
        motion = str(shot.get("camera_motion_en") or "").strip()
        if complexity in {"static", ""} and not motion:
            return "[固定]"
        low = motion.lower()
        mapping = [
            (("push in", "dolly in", "zoom in", "推进"), "[推进]"),
            (("pull out", "dolly out", "zoom out", "拉远"), "[拉远]"),
            (("pan left", "左摇"), "[左摇]"),
            (("pan right", "右摇"), "[右摇]"),
            (("tilt up", "上摇"), "[上摇]"),
            (("tilt down", "下摇"), "[下摇]"),
            (("track", "follow", "跟随"), "[跟随]"),
            (("crane up", "上升"), "[上升]"),
            (("crane down", "下降"), "[下降]"),
            (("truck left", "左移"), "[左移]"),
            (("truck right", "右移"), "[右移]"),
            (("handheld", "shake", "晃动"), "[晃动]"),
        ]
        for keys, directive in mapping:
            if any(k in low for k in keys):
                return directive
        if complexity in {"complex", "dynamic"} and motion:
            return ""  # keep natural language motion in prompt
        return "[固定]"

    def test_connection(self, config: dict[str, Any]) -> dict[str, Any]:
        data_root = config.get("_data_root")
        raw_key = resolve_api_key(config, data_root=Path(data_root) if data_root else None)
        if not raw_key:
            return {
                "ok": False,
                "status": STATUS_FAILED,
                "message": "未配置 MiniMax API Key（请设置 api_key_env 或填写密钥）",
            }
        base = self._base(config)
        # Query a nonexistent task: valid auth returns base_resp about invalid task_id
        # without creating a billed generation.
        code, body, err = _http_json(
            f"{base}/v1/query/video_generation?task_id=0",
            method="GET",
            headers=self._headers(config),
            timeout=15.0,
        )
        api_code, api_msg = self._base_resp(body)
        # Auth failures
        if api_code in {1004, 2049} or code in {401, 403}:
            return {
                "ok": False,
                "status": STATUS_FAILED,
                "message": f"MiniMax 鉴权失败: {api_msg or err or code}",
                "raw": body,
            }
        if code == 0 and err:
            return {"ok": False, "status": STATUS_FAILED, "message": f"MiniMax 连接失败: {err}", "raw": body}
        # Any other response from the query endpoint means the host accepted the key shape.
        if 200 <= code < 300 or api_code is not None:
            return {
                "ok": True,
                "status": STATUS_SUCCEEDED,
                "message": "MiniMax API 连接成功（查询接口可达）",
                "raw": {"http_status": code, "base_resp": body.get("base_resp"), "status": body.get("status")},
            }
        norm = self._map_minimax_error(code, api_code, err or api_msg)
        return {
            "ok": False,
            "status": norm,
            "message": f"MiniMax 连接失败 (HTTP {code}): {err or api_msg}",
            "raw": body,
        }

    def submit(self, shot: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
        base = self._base(config)
        extra = config.get("extra") if isinstance(config.get("extra"), dict) else {}
        model = str(config.get("model") or "MiniMax-Hailuo-2.3-Fast").strip()
        duration, resolution = self._pick_duration_resolution(model, shot, extra)

        prompt_core = str(
            shot.get("i2v_prompt")
            or shot.get("action_desc_en")
            or shot.get("visual")
            or shot.get("prompt")
            or "cinematic still life, gentle ambient motion, no people talking"
        ).strip()
        cam = self._camera_directive(shot)
        # Append camera directive if not already present
        if cam and cam not in prompt_core:
            prompt = f"{prompt_core} {cam}".strip()
        else:
            prompt = prompt_core
        prompt = prompt[:2000]

        payload: dict[str, Any] = {
            "model": model,
            "prompt": prompt,
            "duration": int(duration),
            "resolution": resolution,
            "prompt_optimizer": bool(extra.get("prompt_optimizer", True)),
        }
        if "fast_pretreatment" in extra:
            payload["fast_pretreatment"] = bool(extra.get("fast_pretreatment"))

        img_path = shot.get("first_frame_path") or shot.get("image_path")
        if not img_path:
            return {
                "ok": False,
                "remote_task_id": "",
                "raw_status": "missing_first_frame",
                "status": STATUS_FAILED,
                "cost_estimate": 0.0,
                "error_message": "MiniMax 图生视频需要 first_frame_path / image_path",
                "raw": {},
            }
        payload["first_frame_image"] = _encode_image_data_uri(img_path)

        code, body, err = _http_json(
            f"{base}/v1/video_generation",
            method="POST",
            headers=self._headers(config),
            payload=payload,
            timeout=60.0,
        )
        api_code, api_msg = self._base_resp(body)
        if not (200 <= code < 300) or (api_code is not None and api_code != 0):
            msg = err or api_msg or str(body.get("message") or f"HTTP {code}")
            norm = self._map_minimax_error(code, api_code, msg)
            return {
                "ok": False,
                "remote_task_id": "",
                "raw_status": str(api_code if api_code is not None else code),
                "status": norm,
                "cost_estimate": 0.0,
                "error_message": msg,
                "raw": body,
            }

        task_id = str(body.get("task_id") or "").strip()
        # Do NOT invent pricing. Only pass through explicit cost_per_call from extra if set.
        cost_est = 0.0
        if extra.get("cost_per_call") is not None:
            try:
                cost_est = float(extra.get("cost_per_call") or 0.0)
            except (TypeError, ValueError):
                cost_est = 0.0
        return {
            "ok": bool(task_id),
            "remote_task_id": task_id,
            "raw_status": "submitted",
            "status": STATUS_QUEUED if task_id else STATUS_FAILED,
            "cost_estimate": cost_est,
            "error_message": "" if task_id else "MiniMax 未返回 task_id",
            "raw": body,
            "request_meta": {"model": model, "duration": duration, "resolution": resolution},
        }

    def query(self, remote_task_id: str, config: dict[str, Any]) -> dict[str, Any]:
        base = self._base(config)
        extra = config.get("extra") if isinstance(config.get("extra"), dict) else {}
        code, body, err = _http_json(
            f"{base}/v1/query/video_generation?task_id={urllib.parse.quote(str(remote_task_id))}",
            method="GET",
            headers=self._headers(config),
            timeout=30.0,
        )
        api_code, api_msg = self._base_resp(body)
        if not (200 <= code < 300):
            msg = err or api_msg or f"HTTP {code}"
            norm = self._map_minimax_error(code, api_code, msg)
            return {
                "status": norm,
                "video_url": None,
                "local_path": None,
                "file_id": None,
                "cost_actual": 0.0,
                "error_message": msg,
                "raw": body,
            }
        # Auth / billing / moderation reported via base_resp even on HTTP 200
        if api_code is not None and api_code != 0:
            msg = api_msg or err or f"base_resp {api_code}"
            norm = self._map_minimax_error(code, api_code, msg)
            return {
                "status": norm,
                "video_url": None,
                "local_path": None,
                "file_id": None,
                "cost_actual": 0.0,
                "error_message": msg,
                "raw": body,
            }

        raw_status = str(body.get("status") or "")
        norm = self._map_minimax_status(raw_status, message=api_msg, code=api_code)
        file_id = body.get("file_id")
        file_id_s = str(file_id).strip() if file_id not in (None, "") else None

        video_url = None
        if norm == STATUS_SUCCEEDED and file_id_s:
            # Resolve download URL via files/retrieve
            f_code, f_body, f_err = _http_json(
                f"{base}/v1/files/retrieve?file_id={urllib.parse.quote(str(file_id_s))}",
                method="GET",
                headers=self._headers(config),
                timeout=30.0,
            )
            f_api_code, f_api_msg = self._base_resp(f_body)
            if 200 <= f_code < 300 and (f_api_code is None or f_api_code == 0):
                fobj = f_body.get("file") if isinstance(f_body.get("file"), dict) else {}
                video_url = str(fobj.get("download_url") or "").strip() or None
            else:
                return {
                    "status": self._map_minimax_error(f_code, f_api_code, f_err or f_api_msg or "file retrieve failed"),
                    "video_url": None,
                    "local_path": None,
                    "file_id": file_id_s,
                    "cost_actual": 0.0,
                    "error_message": f_err or f_api_msg or "files/retrieve failed",
                    "raw": {"query": body, "retrieve": f_body},
                }

        cost_actual = 0.0
        # Prefer API-returned cost fields if present; never invent.
        for key in ("cost", "cost_amount", "amount", "total_tokens"):
            if key in body and body.get(key) not in (None, ""):
                try:
                    cost_actual = float(body.get(key))
                    break
                except (TypeError, ValueError):
                    pass
        if cost_actual == 0.0 and extra.get("cost_per_call") is not None and norm == STATUS_SUCCEEDED:
            try:
                cost_actual = float(extra.get("cost_per_call") or 0.0)
            except (TypeError, ValueError):
                cost_actual = 0.0

        return {
            "status": norm,
            "video_url": video_url,
            "local_path": None,
            "file_id": file_id_s,
            "cost_actual": cost_actual,
            "error_message": api_msg if norm != STATUS_SUCCEEDED else "",
            "raw": body,
            "video_width": body.get("video_width"),
            "video_height": body.get("video_height"),
        }

    def download(self, result: dict[str, Any], dest: str, config: dict[str, Any] | None = None) -> str:
        dest_p = Path(dest)
        dest_p.parent.mkdir(parents=True, exist_ok=True)
        local_src = result.get("local_path")
        if local_src and Path(local_src).is_file():
            shutil.copyfile(local_src, dest_p)
            return str(dest_p)

        video_url = str(result.get("video_url") or "").strip()
        cfg = config or {}
        # If only file_id is present, resolve download_url first
        if not video_url and result.get("file_id"):
            base = self._base(cfg)
            f_code, f_body, f_err = _http_json(
                f"{base}/v1/files/retrieve?file_id={urllib.parse.quote(str(result.get('file_id')))}",
                method="GET",
                headers=self._headers(cfg),
                timeout=30.0,
            )
            fobj = f_body.get("file") if isinstance(f_body.get("file"), dict) else {}
            video_url = str(fobj.get("download_url") or "").strip()
            if not video_url:
                raise RuntimeError(f"MiniMax files/retrieve 未返回 download_url: {f_err or f_body}")

        if not video_url:
            raise RuntimeError("MiniMax 结果缺少 video_url / file_id，无法下载")

        # download_url may be relative without scheme
        if video_url.startswith("//"):
            video_url = "https:" + video_url
        elif video_url.startswith("www."):
            video_url = "https://" + video_url

        req = urllib.request.Request(video_url, method="GET")
        with urllib.request.urlopen(req, timeout=180.0) as resp, dest_p.open("wb") as fh:
            shutil.copyfileobj(resp, fh)
        return str(dest_p)

    def cancel(self, remote_task_id: str, config: dict[str, Any]) -> bool:
        # Classic Hailuo /v1/video_generation has no public cancel endpoint.
        return False


class MockVideoAdapter(VideoProviderAdapter):
    """Deterministic mock video adapter for testing routing without network calls.

    Configurable via config["extra"]:
      - mock_submit_status: normalized status if submit itself fails (e.g. quota_exhausted)
      - mock_query_sequence: list of statuses returned on consecutive query() calls
                             default: ["succeeded"]
      - mock_cost: float (default 1.0)
      - mock_error_message: str
      - mock_test_ok: bool (default True)
      - mock_delay_sec: float (default 0.0)
    Tracks submit_calls and query_calls in class-level stats keyed by api_id for tests.
    """

    provider_type = "mock"
    _stats: dict[str, dict[str, Any]] = {}
    _tasks: dict[str, dict[str, Any]] = {}

    @classmethod
    def reset_mock_state(cls) -> None:
        cls._stats.clear()
        cls._tasks.clear()

    @classmethod
    def get_mock_stats(cls, api_id: str) -> dict[str, Any]:
        return dict(cls._stats.get(api_id) or {"submit_count": 0, "query_count": 0, "cancel_count": 0})

    def _rec(self, api_id: str) -> dict[str, Any]:
        return self._stats.setdefault(
            api_id,
            {
                "submit_count": 0,
                "query_count": 0,
                "cancel_count": 0,
                "task_ids": [],
                "camera_motions": [],
                "submitted_shots": [],
            },
        )

    def test_connection(self, config: dict[str, Any]) -> dict[str, Any]:
        extra = config.get("extra") or {}
        ok = bool(extra.get("mock_test_ok", True))
        return {
            "ok": ok,
            "status": STATUS_SUCCEEDED if ok else STATUS_FAILED,
            "message": "Mock API 连接正常" if ok else str(extra.get("mock_error_message") or "Mock 连接失败"),
        }

    def submit(self, shot: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
        api_id = str(config.get("id") or "mock")
        extra = config.get("extra") or {}
        rec = self._rec(api_id)
        rec["submit_count"] += 1
        cam_en = str(shot.get("camera_motion_en") or "").strip()
        rec["camera_motions"].append(cam_en)
        rec["submitted_shots"].append(
            {
                "shot_id": str(shot.get("shot_id") or shot.get("id") or ""),
                "camera_motion_en": cam_en,
                "camera_complexity": str(shot.get("camera_complexity") or ""),
                "camera_purpose": str(shot.get("camera_purpose") or ""),
                "camera_start_end": str(shot.get("camera_start_end") or shot.get("start_end") or ""),
            }
        )

        delay = float(extra.get("mock_delay_sec") or 0.0)
        if delay > 0:
            time.sleep(delay)

        submit_fail = str(extra.get("mock_submit_status") or "").strip()
        if submit_fail and submit_fail not in {STATUS_QUEUED, STATUS_RUNNING, STATUS_SUCCEEDED}:
            return {
                "ok": False,
                "remote_task_id": "",
                "raw_status": submit_fail,
                "status": normalize_raw_status(submit_fail),
                "cost_estimate": 0.0,
                "error_message": str(extra.get("mock_error_message") or f"mock submit {submit_fail}"),
                "raw": {"mock": True},
            }

        task_id = f"mock_{api_id}_{rec['submit_count']}"
        rec["task_ids"].append(task_id)
        seq = list(extra.get("mock_query_sequence") or [STATUS_SUCCEEDED])
        self._tasks[task_id] = {
            "api_id": api_id,
            "seq": seq,
            "idx": 0,
            "cost": float(extra.get("mock_cost") if extra.get("mock_cost") is not None else 1.0),
            "error_message": str(extra.get("mock_error_message") or ""),
        }
        return {
            "ok": True,
            "remote_task_id": task_id,
            "raw_status": STATUS_QUEUED,
            "status": STATUS_QUEUED,
            "cost_estimate": float(extra.get("mock_cost") if extra.get("mock_cost") is not None else 1.0),
            "error_message": "",
            "raw": {"mock": True, "task_id": task_id},
        }

    def query(self, remote_task_id: str, config: dict[str, Any]) -> dict[str, Any]:
        api_id = str(config.get("id") or "mock")
        extra = config.get("extra") or {}
        rec = self._rec(api_id)
        rec["query_count"] += 1

        task = self._tasks.get(remote_task_id)
        if task is None:
            # Support resuming a pre-persisted remote_task_id in tests
            seq = list(extra.get("mock_query_sequence") or [STATUS_SUCCEEDED])
            task = {
                "api_id": api_id,
                "seq": seq,
                "idx": 0,
                "cost": float(extra.get("mock_cost") if extra.get("mock_cost") is not None else 1.0),
                "error_message": str(extra.get("mock_error_message") or ""),
            }
            self._tasks[remote_task_id] = task

        seq = task["seq"]
        idx = min(task["idx"], len(seq) - 1)
        st = normalize_raw_status(seq[idx])
        task["idx"] += 1

        return {
            "status": st,
            "video_url": f"mock://{remote_task_id}.mp4" if st == STATUS_SUCCEEDED else None,
            "local_path": None,
            "cost_actual": float(task["cost"]) if st == STATUS_SUCCEEDED else 0.0,
            "error_message": task["error_message"] or (f"mock {st}" if st != STATUS_SUCCEEDED else ""),
            "raw": {"mock": True, "remote_task_id": remote_task_id, "step": idx},
        }

    def download(self, result: dict[str, Any], dest: str, config: dict[str, Any] | None = None) -> str:
        dest_p = Path(dest)
        dest_p.parent.mkdir(parents=True, exist_ok=True)
        # Write a small deterministic placeholder mp4 payload (unit tests don't require full ffmpeg)
        dest_p.write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isomMOCKVIDEO")
        return str(dest_p)

    def cancel(self, remote_task_id: str, config: dict[str, Any]) -> bool:
        api_id = str(config.get("id") or "mock")
        self._rec(api_id)["cancel_count"] += 1
        return True


def transcode_api_clip(
    src_path: str | Path,
    dest_path: str | Path,
    *,
    width: int = 1280,
    height: int = 720,
    fps: int = 24,
    seconds: float | None = None,
    audio: Path | None = None,
    audio_policy: str = "replace_with_tts",
) -> dict[str, Any]:
    """Align downloaded API video to project resolution, fps, duration, and audio track.

    audio_policy:
      - 'replace_with_tts': strip API audio and mux project TTS audio if present (preserves audio pinning)
      - 'keep_api_audio': keep API native audio track
      - 'mute': strip audio
    """
    src = Path(src_path)
    dst = Path(dest_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = _find_ffmpeg()
    if not ffmpeg or not src.is_file() or src.stat().st_size < 128:
        # Mock or minimal test file: copy as-is without failing
        if src.resolve() != dst.resolve():
            shutil.copyfile(src, dst)
        return {
            "transcoded": False,
            "reason": "mock_or_no_ffmpeg",
            "width": width,
            "height": height,
            "fps": fps,
            "audio_policy": audio_policy,
            "pix_fmt": "yuv420p",
            "colorspace": "bt709",
            "color_range": "tv",
        }

    tmp_out = dst.with_suffix(".aligned.mp4")
    has_tts = bool(audio and Path(audio).is_file() and Path(audio).stat().st_size > 44)
    # Match local H3 output: 1280x720@24, yuv420p, bt709 / tv range
    # to avoid local↔API mixed-cut jumps in resolution/fps/tone.
    pix_fmt = "yuv420p"
    colorspace = "bt709"
    color_range = "tv"
    vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,fps={fps},format={pix_fmt}"
    )
    cmd = [ffmpeg, "-y", "-i", str(src)]
    if audio_policy == "replace_with_tts" and has_tts:
        cmd += ["-i", str(audio)]
    if seconds and seconds > 0.3:
        cmd += ["-t", f"{float(seconds):.3f}"]
    cmd += [
        "-vf", vf,
        "-pix_fmt", pix_fmt,
        "-colorspace", colorspace,
        "-color_primaries", colorspace,
        "-color_trc", colorspace,
        "-color_range", color_range,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
    ]
    if audio_policy == "replace_with_tts" and has_tts:
        cmd += ["-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-ar", "48000", "-ac", "2", "-shortest"]
    elif audio_policy == "keep_api_audio":
        cmd += ["-c:a", "aac", "-ar", "48000", "-ac", "2"]
    else:
        cmd += ["-an"]
    cmd.append(str(tmp_out))

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if proc.returncode == 0 and tmp_out.is_file() and tmp_out.stat().st_size > 0:
        shutil.move(str(tmp_out), str(dst))
        return {
            "transcoded": True,
            "width": width,
            "height": height,
            "fps": fps,
            "seconds": seconds,
            "audio_policy": audio_policy,
            "tts_muxed": bool(audio_policy == "replace_with_tts" and has_tts),
            "pix_fmt": pix_fmt,
            "colorspace": colorspace,
            "color_primaries": colorspace,
            "color_trc": colorspace,
            "color_range": color_range,
        }
    if tmp_out.exists():
        tmp_out.unlink(missing_ok=True)
    if src.resolve() != dst.resolve():
        shutil.copyfile(src, dst)
    return {
        "transcoded": False,
        "reason": f"ffmpeg_rc_{proc.returncode}",
        "stderr": (proc.stderr or "")[-300:],
        "width": width,
        "height": height,
        "fps": fps,
        "audio_policy": audio_policy,
        "pix_fmt": pix_fmt,
        "colorspace": colorspace,
        "color_range": color_range,
    }


ADAPTER_CLASSES: dict[str, type[VideoProviderAdapter]] = {
    GenericAsyncVideoAdapter.provider_type: GenericAsyncVideoAdapter,
    MockVideoAdapter.provider_type: MockVideoAdapter,
    KlingVideoAdapter.provider_type: KlingVideoAdapter,
    MinimaxVideoAdapter.provider_type: MinimaxVideoAdapter,
}


def get_adapter(provider_type: str) -> VideoProviderAdapter:
    pt = str(provider_type or "generic_async").strip().lower()
    cls = ADAPTER_CLASSES.get(pt)
    if cls is None:
        raise ValueError(f"不支持的视频 API 适配器类型: {pt}")
    return cls()

"""Video routing configuration schema, validation, and secret masking.

Zero hardcoded API keys. Inline API keys entered in UI are stored in an
isolated local secret file (0600) and never written in plaintext to settings.json
or returned unmasked by GET endpoints.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path
from typing import Any

VALID_LIPSYNC_POLICIES = (
    "local_h3_only",
    "prefer_native_audio_api",
    "allow_api_with_post_lipsync",
)

VALID_PROVIDER_TYPES = (
    "generic_async",
    "mock",
    "kling",
    "minimax",
)

DEFAULT_API_CAPABILITIES: dict[str, Any] = {
    "first_frame": True,
    "ref_image": False,
    "native_lipsync": False,
    "max_duration": 10,
    "resolutions": ["720p"],
}

DEFAULT_VIDEO_ROUTING: dict[str, Any] = {
    "local_enabled": True,
    "h3_enabled": True,
    "ltx_enabled": True,
    "lipsync_policy": "local_h3_only",
    "post_lipsync_confirmed": False,
    "budget_per_episode": 20.0,
    "allow_complex_direct_api": True,
    "allow_local_fail_upgrade_api": True,
    "allow_api_fail_fallback_local": True,
    # 本地优先配额保护：复杂镜头默认 3.0 分即可直连 API；
    # 线上额度紧张时可提高 complex_api_min_score，或用 complex_api_whitelist 只放行指定镜头。
    "complex_api_min_score": 3.0,
    "complex_api_whitelist": [],
    "video_apis": [],
}


def default_video_routing() -> dict[str, Any]:
    return copy.deepcopy(DEFAULT_VIDEO_ROUTING)


def mask_secret(value: str | None) -> str:
    s = str(value or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "*" * len(s)
    return f"{s[:4]}{'*' * min(12, len(s) - 8)}{s[-4:]}"


def _secret_dir(data_root: Path | None = None) -> Path:
    if data_root is not None:
        return Path(data_root)
    return Path(__file__).resolve().parents[2] / "data"


class VideoApiSecretStore:
    """Isolated local encrypted secret store for UI-entered API keys."""

    def __init__(self, data_root: Path | None = None) -> None:
        self.root = _secret_dir(data_root)
        self.key_path = self.root / ".video_api_secret.key"
        self.store_path = self.root / ".video_api_secrets.json"

    def _ensure_key(self) -> bytes:
        self.root.mkdir(parents=True, exist_ok=True)
        if self.key_path.exists():
            raw = self.key_path.read_bytes().strip()
            if len(raw) >= 32:
                return raw[:32]
        key = secrets.token_bytes(32)
        self.key_path.write_bytes(key)
        try:
            os.chmod(self.key_path, 0o600)
        except OSError:
            pass
        return key

    def _xor_stream(self, data: bytes, key: bytes, nonce: bytes) -> bytes:
        out = bytearray(len(data))
        counter = 0
        pos = 0
        while pos < len(data):
            block = hashlib.sha256(key + nonce + counter.to_bytes(4, "big")).digest()
            take = min(len(block), len(data) - pos)
            for i in range(take):
                out[pos + i] = data[pos + i] ^ block[i]
            pos += take
            counter += 1
        return bytes(out)

    def _encrypt(self, plaintext: str) -> str:
        key = self._ensure_key()
        nonce = secrets.token_bytes(16)
        raw = plaintext.encode("utf-8")
        ct = self._xor_stream(raw, key, nonce)
        mac = hmac.new(key, nonce + ct, hashlib.sha256).digest()
        return base64.urlsafe_b64encode(nonce + mac + ct).decode("ascii")

    def _decrypt(self, token: str) -> str:
        if not token:
            return ""
        try:
            key = self._ensure_key()
            blob = base64.urlsafe_b64decode(token.encode("ascii"))
            if len(blob) < 48:
                return ""
            nonce, mac, ct = blob[:16], blob[16:48], blob[48:]
            expected = hmac.new(key, nonce + ct, hashlib.sha256).digest()
            if not hmac.compare_digest(mac, expected):
                return ""
            return self._xor_stream(ct, key, nonce).decode("utf-8")
        except Exception:
            return ""

    def _load_map(self) -> dict[str, str]:
        if not self.store_path.exists():
            return {}
        try:
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_map(self, mapping: dict[str, str]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.store_path.write_text(
            json.dumps(mapping, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        try:
            os.chmod(self.store_path, 0o600)
        except OSError:
            pass

    def set_key(self, api_id: str, plaintext: str) -> None:
        aid = str(api_id or "").strip()
        if not aid:
            return
        mapping = self._load_map()
        val = str(plaintext or "").strip()
        if not val:
            mapping.pop(aid, None)
        else:
            mapping[aid] = self._encrypt(val)
        self._save_map(mapping)

    def get_key(self, api_id: str) -> str:
        aid = str(api_id or "").strip()
        if not aid:
            return ""
        token = self._load_map().get(aid, "")
        return self._decrypt(token) if token else ""

    def delete_key(self, api_id: str) -> None:
        aid = str(api_id or "").strip()
        if not aid:
            return
        mapping = self._load_map()
        if aid in mapping:
            mapping.pop(aid, None)
            self._save_map(mapping)


def resolve_api_key(api_cfg: dict[str, Any], *, data_root: Path | None = None) -> str:
    """Resolve API key: prefer env var (api_key_env), fallback to encrypted secret store."""
    env_name = str(api_cfg.get("api_key_env") or "").strip()
    if env_name:
        env_val = str(os.environ.get(env_name) or "").strip()
        if env_val:
            return env_val
    aid = str(api_cfg.get("id") or "").strip()
    if aid:
        stored = VideoApiSecretStore(data_root).get_key(aid)
        if stored:
            return stored
    return ""


def _as_bool(val: Any, default: bool) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    s = str(val).strip().lower()
    if s in {"1", "true", "yes", "on"}:
        return True
    if s in {"0", "false", "no", "off"}:
        return False
    return default


def _as_float(val: Any, default: float, *, min_v: float = 0.0) -> float:
    if val is None or val == "":
        return default
    try:
        out = float(val)
        return max(min_v, out)
    except (TypeError, ValueError):
        return default


def _as_int(val: Any, default: int, *, min_v: int = 1, max_v: int = 100000) -> int:
    if val is None or val == "":
        return default
    try:
        out = int(val)
        return max(min_v, min(max_v, out))
    except (TypeError, ValueError):
        return default


def normalize_capabilities(raw: Any) -> dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    # Accept both native_lipsync and audio_lipsync alias
    if "native_lipsync" in src:
        native_lip = _as_bool(src.get("native_lipsync"), False)
    else:
        native_lip = _as_bool(src.get("audio_lipsync"), False)
    res_raw = src.get("resolutions")
    if isinstance(res_raw, str):
        resolutions = [r.strip() for r in res_raw.split(",") if r.strip()]
    elif isinstance(res_raw, list):
        resolutions = [str(r).strip() for r in res_raw if str(r).strip()]
    else:
        resolutions = ["720p"]
    if not resolutions:
        resolutions = ["720p"]
    max_dur = _as_float(
        src.get("max_duration") if "max_duration" in src else src.get("duration"),
        10.0,
        min_v=1.0,
    )
    cam_raw = src.get("camera_modes")
    if isinstance(cam_raw, str):
        camera_modes = [c.strip().lower() for c in cam_raw.split(",") if c.strip()]
    elif isinstance(cam_raw, list):
        camera_modes = [str(c).strip().lower() for c in cam_raw if str(c).strip()]
    else:
        camera_modes = []
    return {
        "first_frame": _as_bool(src.get("first_frame"), True),
        "ref_image": _as_bool(src.get("ref_image"), False),
        "native_lipsync": native_lip,
        "max_duration": max_dur,
        "resolutions": resolutions,
        "camera_modes": camera_modes,
    }


def normalize_video_api(
    raw: dict[str, Any],
    *,
    index: int = 1,
    data_root: Path | None = None,
    persist_inline_secret: bool = False,
) -> dict[str, Any]:
    src = dict(raw or {})
    aid = str(src.get("id") or f"api_{index}").strip() or f"api_{index}"
    name = str(src.get("name") or src.get("label") or aid).strip() or aid
    ptype = str(src.get("provider_type") or "generic_async").strip().lower()
    if ptype not in VALID_PROVIDER_TYPES:
        ptype = "generic_async"

    # Never keep plaintext api_key in settings.json; optionally persist to encrypted secret store
    inline_key = str(src.get("api_key") or "").strip()
    if persist_inline_secret and inline_key and not set(inline_key) <= {"*"}:
        VideoApiSecretStore(data_root).set_key(aid, inline_key)
    elif persist_inline_secret and src.get("clear_api_key"):
        VideoApiSecretStore(data_root).delete_key(aid)

    model_map = src.get("model_map")
    if not isinstance(model_map, dict):
        model_map = {}
    extra = src.get("extra")
    if not isinstance(extra, dict):
        extra = {}

    return {
        "id": aid,
        "name": name,
        "provider_type": ptype,
        "enabled": _as_bool(src.get("enabled"), True),
        "priority": _as_int(src.get("priority"), index, min_v=1, max_v=999),
        "base_url": str(src.get("base_url") or "").strip().rstrip("/"),
        "api_key_env": str(src.get("api_key_env") or "").strip(),
        "model": str(src.get("model") or "").strip(),
        "model_map": {str(k): str(v) for k, v in model_map.items() if str(k).strip()},
        "capabilities": normalize_capabilities(src.get("capabilities")),
        "max_concurrency": _as_int(src.get("max_concurrency"), 2, min_v=1, max_v=32),
        "timeout_sec": _as_int(src.get("timeout_sec"), 600, min_v=10, max_v=3600),
        "cost_limit": _as_float(src.get("cost_limit"), 50.0, min_v=0.0),
        "extra": extra,
    }


def normalize_video_routing(
    raw: Any,
    *,
    data_root: Path | None = None,
    persist_inline_secrets: bool = False,
) -> dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    policy = str(src.get("lipsync_policy") or "local_h3_only").strip()
    if policy not in VALID_LIPSYNC_POLICIES:
        policy = "local_h3_only"

    apis_raw = src.get("video_apis")
    apis: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    if isinstance(apis_raw, list):
        for idx, item in enumerate(apis_raw, start=1):
            if not isinstance(item, dict):
                continue
            norm = normalize_video_api(
                item,
                index=idx,
                data_root=data_root,
                persist_inline_secret=persist_inline_secrets,
            )
            aid = norm["id"]
            if aid in seen_ids:
                aid = f"{aid}_{idx}"
                norm["id"] = aid
            seen_ids.add(aid)
            apis.append(norm)

    apis.sort(key=lambda x: (int(x.get("priority") or 999), str(x.get("id") or "")))

    return {
        "local_enabled": _as_bool(src.get("local_enabled"), True),
        "h3_enabled": _as_bool(src.get("h3_enabled"), True),
        "ltx_enabled": _as_bool(src.get("ltx_enabled"), True),
        "lipsync_policy": policy,
        "post_lipsync_confirmed": _as_bool(src.get("post_lipsync_confirmed"), False),
        "budget_per_episode": _as_float(src.get("budget_per_episode"), 20.0, min_v=0.0),
        "allow_complex_direct_api": _as_bool(src.get("allow_complex_direct_api"), True),
        "allow_local_fail_upgrade_api": _as_bool(src.get("allow_local_fail_upgrade_api"), True),
        "allow_api_fail_fallback_local": _as_bool(src.get("allow_api_fail_fallback_local"), True),
        "complex_api_min_score": _as_float(src.get("complex_api_min_score"), 3.0, min_v=0.0),
        "complex_api_whitelist": [
            str(x).strip()
            for x in (src.get("complex_api_whitelist") or [])
            if str(x).strip()
        ] if isinstance(src.get("complex_api_whitelist"), (list, tuple)) else [],
        "video_apis": apis,
    }


def sanitize_video_routing_for_response(
    cfg: dict[str, Any],
    *,
    data_root: Path | None = None,
) -> dict[str, Any]:
    """Return a response-safe copy of video_routing with masked API keys only."""
    norm = normalize_video_routing(cfg, data_root=data_root, persist_inline_secrets=False)
    out = copy.deepcopy(norm)
    for api in out["video_apis"]:
        resolved = resolve_api_key(api, data_root=data_root)
        env_name = str(api.get("api_key_env") or "").strip()
        env_present = bool(env_name and str(os.environ.get(env_name) or "").strip())
        stored_present = bool(VideoApiSecretStore(data_root).get_key(api["id"]))
        api["has_api_key"] = bool(resolved)
        api["api_key_source"] = "env" if env_present else ("secret_store" if stored_present else "none")
        api["api_key_masked"] = mask_secret(resolved)
        api.pop("api_key", None)
    return out

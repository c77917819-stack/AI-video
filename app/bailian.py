"""阿里云百炼（DashScope）免费额度多模型目录 + 路由。

定位：**只做云兜底 / 轻量 / 审片 / 少量视觉补充，不替代本地主力**。
  - 写作主力：本地 Qwen3-32B（Ollama / 11434）
  - 画面主力：本地 Flux + IP-Adapter + ReActor
  - 视频主力：本地 H3 / LTX + 付费视频 API（本批百炼模型里没有视频模型）
  - 配音主力：本地 CosyVoice2 / 参考音频或高质量商业 TTS

路由约定（详见 DEFAULT_CATALOG 与 CHAINS）：
  - LLM 兜底：deepseek-v4.1-flash-1214（80 天）优先 flash 兜底
  - 轻量 / 摘要 / 200 观众：qwen4-35b-a3b
  - 复杂 / 长文 / 总控：glm-5.4、kimi-k3.1-pro
  - 路由 / 审核聚合：decision-model（端点不可用时自动回退 glm/kimi）
  - 短期：deepseek-v4.1-flash-1017（22 天，到期自动跳过）
  - 视觉：wan2.7-image / wan2.7-image-pro 仅少量首帧/修图/兜底/A-B；
    qwen-image-2.1-pro / turbo 仅单条测试；主力仍 Flux
  - 多模态：qwen3.5-omni-plus 仅抽关键帧审片/质检（不整段视频、与 H3 错峰）；
    qwen3.5-omni-plus-realtime 仅互动
  - 语音：sambert-zhide-v1 仅备用/草稿/群演

安全与额度：
  - 密钥只从环境变量 DASHSCOPE_API_KEY（或 ~/.config/ai-video/aliyun.env）读取，
    不写入日志、状态文件或 API 响应；
  - 用完即停（stop_when_exhausted）保持开启：剩余额度 <= 0 或 403
    AllocationQuota.FreeTierOnly 时自动标记耗尽，跳过该模型并告警；
  - 到期模型自动跳过并告警；
  - 403 自动回退：本链路下一模型 → 本地 Qwen3-32B。
"""

from __future__ import annotations

import base64
import codecs
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data" / "bailian"
CATALOG_PATH = DATA_DIR / "catalog.json"
STATE_PATH = DATA_DIR / "state.json"
USAGE_PATH = DATA_DIR / "usage.jsonl"
CACHE_DIR = DATA_DIR / "cache"
KEY_FILE = Path.home() / ".config" / "ai-video" / "aliyun.env"

API_BASE = "https://dashscope.aliyuncs.com"
COMPAT_BASE = f"{API_BASE}/compatible-mode/v1"
IMAGE_URL = f"{API_BASE}/api/v1/services/aigc/multimodal-generation/generation"

PROVIDER = "aliyun_bailian"
LOCAL_MAIN = "local Qwen3-32B（写作）/ Flux（首帧）/ H3·LTX（视频）/ CosyVoice2（配音）"

_LOCK = threading.RLock()
_SEMS: dict[str, threading.Semaphore] = {}
_LAST_CALL: dict[str, float] = {}
_KEY_CACHE: dict[str, Any] = {"mtime": None, "key": ""}


class BailianError(RuntimeError):
    pass


class BailianQuotaExhausted(BailianError):
    """模型免费额度耗尽 / 用完即停触发。"""

    def __init__(self, model_id: str, message: str = "") -> None:
        self.model_id = model_id
        super().__init__(message or f"{model_id} 免费额度已耗尽（AllocationQuota.FreeTierOnly）")


class BailianModelUnavailable(BailianError):
    """模型未开通 / 端点不可用 / 已到期。"""


# ── 默认目录（额度/到期以 2026-12-26 控制台为准）──────────────────────────────

def _m(**kw: Any) -> dict[str, Any]:
    base = {
        "enabled": True,
        "stop_when_exhausted": True,
        "single_test_only": False,
        "interactive_only": False,
        "max_concurrency": 2,
        "min_interval_sec": 0.0,
        "thinking": "off",  # off=发 enable_thinking=false；on=不传/true（如 glm-5.4 强制思考）
        "max_tokens_cap": 8192,
        "note": "",
    }
    base.update(kw)
    return base


DEFAULT_MODELS: list[dict[str, Any]] = [
    # ── LLM ────────────────────────────────────────────────────────────────
    _m(
        id="deepseek_v4_1_flash_1214",
        model="deepseek-v4.1-flash-1214",
        type="llm",
        role="flash_fallback",
        task_tags=["fallback", "flash", "short_term"],
        priority=10,
        expires_at="2027-03-16",
        quota={"total": 1_000_000, "used": 0, "unit": "tokens", "reset": None},
        max_concurrency=4,
        note="80 天；优先 flash 云兜底（先开启）",
    ),
    _m(
        id="qwen4_35b_a3b",
        model="qwen4-35b-a3b",
        type="llm",
        role="lightweight",
        task_tags=["lightweight", "summary", "audience", "200观众"],
        priority=20,
        expires_at="2027-03-05",
        quota={"total": 1_000_000, "used": 0, "unit": "tokens", "reset": None},
        max_concurrency=4,
        min_interval_sec=0.05,
        note="69 天；轻量 / 摘要 / 200 观众批量评分（缓存 + 并发限流）",
    ),
    _m(
        id="glm_5_4",
        model="glm-5.4",
        type="llm",
        role="complex",
        task_tags=["complex", "long_text", "master", "总控"],
        priority=30,
        expires_at="2027-03-05",
        quota={"total": 1_000_000, "used": 0, "unit": "tokens", "reset": None},
        thinking="on",
        max_concurrency=2,
        note="69 天；复杂 / 长文 / 总控；该模型强制思考（enable_thinking 只能为 true）",
    ),
    _m(
        id="kimi_k3_1_pro",
        model="kimi-k3.1-pro",
        type="llm",
        role="complex",
        task_tags=["complex", "long_text", "master", "总控"],
        priority=31,
        expires_at="2027-02-02",
        quota={"total": 1_000_000, "used": 0, "unit": "tokens", "reset": None},
        max_concurrency=2,
        note="38 天；复杂 / 长文 / 总控（glm-5.4 备选）",
    ),
    _m(
        id="decision_model",
        model="decision-model",
        type="llm",
        role="routing",
        task_tags=["routing", "review_aggregation", "路由", "审核聚合"],
        priority=5,
        expires_at="2027-02-24",
        quota={"total": 1_000_000, "used": 0, "unit": "tokens", "reset": None},
        max_concurrency=2,
        note="60 天；路由 / 审核聚合首选；当前兼容端点返回 url error 时自动跳过并回退 glm/kimi",
    ),
    _m(
        id="deepseek_v4_1_flash_1017",
        model="deepseek-v4.1-flash-1017",
        type="llm",
        role="short_term",
        task_tags=["short_term", "flash"],
        priority=40,
        expires_at="2027-01-17",
        quota={"total": 1_000_000, "used": 0, "unit": "tokens", "reset": None},
        max_concurrency=4,
        note="22 天；短期使用，到期自动跳过并告警",
    ),
    # ── 视觉（少量补充，主力仍 Flux）──────────────────────────────────────
    _m(
        id="wan2_7_image_pro",
        model="wan2.7-image-pro",
        type="image",
        role="vision_supplement",
        task_tags=["storyboard_supplement", "retouch", "fallback", "ab_test"],
        priority=10,
        expires_at="2027-01-15",
        quota={"total": 50, "used": 1, "unit": "images", "reset": None},
        max_concurrency=1,
        note="20 天；50 次；少量首帧 / 修图 / 兜底 / A-B（已用 1 次实测）",
    ),
    _m(
        id="wan2_7_image",
        model="wan2.7-image",
        type="image",
        role="vision_supplement",
        task_tags=["storyboard_supplement", "retouch", "fallback", "ab_test", "single_test"],
        priority=11,
        expires_at="2027-01-15",
        quota={"total": 50, "used": 1, "unit": "images", "reset": None},
        max_concurrency=1,
        note="20 天；50 次；少量首帧 / 修图 / 兜底 / A-B（已用 1 次实测）",
    ),
    _m(
        id="qwen_image_2_1_pro",
        model="qwen-image-2.1-pro",
        type="image",
        role="vision_single_test",
        task_tags=["single_test"],
        priority=90,
        expires_at="2027-01-01",
        quota={"total": 10, "used": 1, "unit": "images", "reset": None},
        single_test_only=True,
        max_concurrency=1,
        note="6 天；10 次；仅做单条测试（已用 1 次实测）",
    ),
    _m(
        id="qwen_image_2_1_turbo",
        model="qwen-image-2.1-turbo",
        type="image",
        role="vision_single_test",
        task_tags=["single_test"],
        priority=91,
        expires_at="2027-01-01",
        quota={"total": 10, "used": 0, "unit": "images", "reset": None},
        single_test_only=True,
        max_concurrency=1,
        note="6 天；10 次；仅做单条测试",
    ),
    # ── 多模态（抽关键帧审片 / 质检）────────────────────────────────────────
    _m(
        id="qwen3_5_omni_plus",
        model="qwen3.5-omni-plus",
        type="multimodal",
        role="keyframe_review",
        task_tags=["keyframe_review", "quality_check", "审片", "质检"],
        priority=10,
        expires_at="2027-01-15",
        quota={"total": 1_000_000, "used": 0, "unit": "tokens", "reset": None},
        max_concurrency=2,
        note="20 天；仅抽关键帧审片/质检，不整段视频输入，与 H3 错峰",
    ),
    _m(
        id="qwen3_5_omni_plus_realtime",
        model="qwen3.5-omni-plus-realtime",
        type="multimodal_realtime",
        role="realtime_interactive",
        task_tags=["realtime", "interactive"],
        priority=95,
        expires_at="2027-01-15",
        quota={"total": 1_000_000, "used": 0, "unit": "tokens", "reset": None},
        interactive_only=True,
        enabled=False,
        max_concurrency=1,
        note="20 天；仅实时互动；批处理不自动调用（默认关闭）",
    ),
    # ── 语音（备用/草稿/群演；主角/旁白仍 CosyVoice2 或高质量商业 TTS）────────
    _m(
        id="sambert_zhide_v1",
        model="sambert-zhide-v1",
        type="tts",
        role="tts_backup",
        task_tags=["backup", "draft", "群演"],
        priority=100,
        expires_at=None,
        quota={"total": 30000, "used": 0, "unit": "chars/month", "reset": "monthly"},
        max_concurrency=1,
        min_interval_sec=0.2,
        note="30K 字/月（每月 1 日重置，长期有效）；仅备用/草稿/群演",
    ),
]

# role → 任务链：每项为 "local" 或模型 id
ROLE_TASKS = {
    "light": "lightweight",
    "lightweight": "lightweight",
    "summary": "lightweight",
    "audience": "lightweight",
    "complex": "complex",
    "long": "complex",
    "master": "complex",
    "routing": "routing",
    "decision": "routing",
    "router": "routing",
    "review_agg": "routing",
    "flash": "flash",
    "short_term": "short_term",
}

CHAINS: dict[str, list[str]] = {
    # 本地为主；本地失败才依次走 flash → 轻量 → 复杂/总控 → 短期
    "local_primary": [
        "local",
        "deepseek_v4_1_flash_1214",
        "qwen4_35b_a3b",
        "glm_5_4",
        "kimi_k3_1_pro",
        "deepseek_v4_1_flash_1017",
    ],
    "lightweight": [
        "qwen4_35b_a3b",
        "deepseek_v4_1_flash_1214",
        "local",
        "glm_5_4",
        "kimi_k3_1_pro",
    ],
    "complex": [
        "glm_5_4",
        "kimi_k3_1_pro",
        "local",
        "deepseek_v4_1_flash_1214",
        "qwen4_35b_a3b",
    ],
    "routing": [
        "decision_model",
        "glm_5_4",
        "kimi_k3_1_pro",
        "local",
        "deepseek_v4_1_flash_1214",
        "qwen4_35b_a3b",
    ],
    "flash": [
        "deepseek_v4_1_flash_1214",
        "qwen4_35b_a3b",
        "local",
        "deepseek_v4_1_flash_1017",
    ],
    "short_term": [
        "deepseek_v4_1_flash_1017",
        "deepseek_v4_1_flash_1214",
        "qwen4_35b_a3b",
        "local",
    ],
}

CACHEABLE_TASKS = {"lightweight"}
CACHE_TTL_SEC = int(os.environ.get("AI_VIDEO_BAILIAN_CACHE_TTL_HOURS") or 24) * 3600


# ── 基础工具 ───────────────────────────────────────────────────────────────

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _today() -> date:
    return datetime.now().date()


def _days_left(expires_at: str | None) -> int | None:
    if not expires_at:
        return None
    try:
        y, m, d = (int(x) for x in str(expires_at).split("-")[:3])
        return (date(y, m, d) - _today()).days
    except Exception:
        return None


def _atomic_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp.{os.getpid()}.{threading.get_ident()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _default_catalog_doc() -> dict[str, Any]:
    return {
        "version": 1,
        "provider": PROVIDER,
        "updated_at": _now_iso(),
        "main_force": LOCAL_MAIN,
        "quota_policy": {
            "stop_when_exhausted": True,
            "on_403_freetier_only": "mark_exhausted + fallback_local_or_next",
            "on_expired": "skip + alert",
            "cache_ttl_hours": CACHE_TTL_SEC // 3600,
        },
        "routing": {
            "roles": ROLE_TASKS,
            "chains": CHAINS,
            "notes": {
                "local_primary": "本地 Qwen3-32B 为主，失败才走云兜底（deepseek flash 优先）",
                "lightweight": "轻量/摘要/200观众 → qwen4-35b-a3b（缓存+限流）",
                "complex": "复杂/长文/总控 → glm-5.4 / kimi-k3.1-pro",
                "routing": "路由/审核聚合 → decision-model（不可用回退 glm/kimi）",
                "flash": "flash 兜底 → deepseek-v4.1-flash-1214",
                "short_term": "短期 → deepseek-v4.1-flash-1017（22 天，到期跳过）",
            },
        },
        "models": DEFAULT_MODELS,
    }


def _load_catalog_doc() -> dict[str, Any]:
    """加载目录文件；首次自动生成，新增默认模型自动合并。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    doc = _read_json(CATALOG_PATH, None)
    if not isinstance(doc, dict) or not isinstance(doc.get("models"), list):
        doc = _default_catalog_doc()
        _atomic_json(CATALOG_PATH, doc)
        return doc
    # 合并新增默认模型（用户手动改过的字段保留）
    by_id = {str(m.get("id")): m for m in doc["models"] if isinstance(m, dict) and m.get("id")}
    changed = False
    for dm in DEFAULT_MODELS:
        if dm["id"] not in by_id:
            doc["models"].append(json.loads(json.dumps(dm)))
            changed = True
        else:
            for k, v in dm.items():
                if k not in by_id[dm["id"]]:
                    by_id[dm["id"]][k] = v
                    changed = True
    # 默认策略保持开启
    doc.setdefault("provider", PROVIDER)
    doc.setdefault("main_force", LOCAL_MAIN)
    doc.setdefault("quota_policy", _default_catalog_doc()["quota_policy"])
    doc.setdefault("routing", _default_catalog_doc()["routing"])
    if changed:
        doc["updated_at"] = _now_iso()
        _atomic_json(CATALOG_PATH, doc)
    return doc


def _load_state() -> dict[str, Any]:
    st = _read_json(STATE_PATH, None)
    if not isinstance(st, dict):
        st = {}
    st.setdefault("models", {})
    st.setdefault("alerts", [])
    st.setdefault("stats", {"calls": 0, "cache_hits": 0, "fallbacks": 0, "by_model": {}})
    return st


def _save_state(st: dict[str, Any]) -> None:
    _atomic_json(STATE_PATH, st)


def _add_alert(
    st: dict[str, Any],
    *,
    level: str,
    code: str,
    message: str,
    model_id: str = "",
    dedupe_key: str = "",
    notify: bool = True,
) -> None:
    alerts = st.setdefault("alerts", [])
    if dedupe_key:
        for a in alerts[-200:]:
            if str(a.get("dedupe_key") or "") == dedupe_key:
                return
    item = {
        "at": _now_iso(),
        "level": level,
        "code": code,
        "model": model_id,
        "message": message,
        "dedupe_key": dedupe_key,
    }
    alerts.append(item)
    if len(alerts) > 300:
        del alerts[:-300]
    if notify:
        try:
            from app import runlog

            runlog.log(f"⚠ 百炼额度告警[{code}] {message}", kind="error")
        except Exception:
            pass


def resolve_api_key() -> str:
    """读取百炼密钥：环境变量优先，其次 ~/.config/ai-video/aliyun.env（不落盘/不外泄）。"""
    for name in ("DASHSCOPE_API_KEY", "ALIYUN_DASHSCOPE_API_KEY"):
        v = str(os.environ.get(name) or "").strip()
        if v:
            return v
    try:
        if KEY_FILE.is_file():
            mtime = KEY_FILE.stat().st_mtime
            if _KEY_CACHE.get("mtime") == mtime and _KEY_CACHE.get("key"):
                return str(_KEY_CACHE["key"])
            txt = KEY_FILE.read_text(encoding="utf-8")
            key = ""
            for line in txt.splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                m = re.match(r"^(?:export\s+)?(DASHSCOPE_API_KEY|ALIYUN_DASHSCOPE_API_KEY)\s*=\s*(.+)$", line)
                if m:
                    val = m.group(2).strip().strip("'\"")
                    if val:
                        key = val
                        break
            if key:
                _KEY_CACHE.update({"mtime": mtime, "key": key})
                return key
    except Exception:
        pass
    return ""


def api_key_status() -> dict[str, Any]:
    env_ok = bool(str(os.environ.get("DASHSCOPE_API_KEY") or os.environ.get("ALIYUN_DASHSCOPE_API_KEY") or "").strip())
    return {
        "has_api_key": bool(resolve_api_key()),
        "api_key_source": "env" if env_ok else ("file" if resolve_api_key() else "none"),
        "key_file_exists": KEY_FILE.is_file(),
    }


# ── 模型可用性 / 状态 ──────────────────────────────────────────────────────

def _get_model_entry(doc: dict[str, Any], model_id: str) -> dict[str, Any] | None:
    for m in doc.get("models") or []:
        if str(m.get("id")) == str(model_id):
            return m
    return None


def _mstate(st: dict[str, Any], model_id: str) -> dict[str, Any]:
    return st.setdefault("models", {}).setdefault(model_id, {})


def _quota_period(spec: dict[str, Any]) -> str:
    q = spec.get("quota") or {}
    if q.get("reset") == "monthly":
        return datetime.now().strftime("%Y-%m")
    return ""


def _remaining(spec: dict[str, Any], ms: dict[str, Any]) -> int | None:
    total = (spec.get("quota") or {}).get("total")
    if total is None:
        return None
    try:
        total_i = int(total)
    except Exception:
        return None
    used = int(ms.get("used") or (spec.get("quota") or {}).get("used") or 0)
    return max(0, total_i - used)


def _sync_spec_used(spec: dict[str, Any], ms: dict[str, Any]) -> None:
    """catalog 里手动配置了 used（例如初始已用次数）时，同步到状态文件。"""
    q = spec.get("quota") or {}
    cur = ms.get("used")
    base = int(q.get("used") or 0)
    if cur is None:
        ms["used"] = base
    elif int(cur) < base:
        ms["used"] = base


def model_available(model_id: str, *, task: str = "", doc: dict[str, Any] | None = None, st: dict[str, Any] | None = None) -> tuple[bool, str]:
    """判断模型当前能否调用；到期/耗尽/停用/单条测试限制都在这里拦。"""
    doc = doc or _load_catalog_doc()
    st = st or _load_state()
    spec = _get_model_entry(doc, model_id)
    if not spec:
        return False, "not_in_catalog"
    if spec.get("enabled") is False:
        return False, "disabled"
    if not spec.get("model"):
        return False, "no_model_name"
    dl = _days_left(spec.get("expires_at"))
    if dl is not None and dl < 0:
        return False, "expired"
    if spec.get("single_test_only") and task != "single_test":
        return False, "single_test_only"
    if spec.get("interactive_only") and task != "realtime":
        return False, "interactive_only"
    ms = _mstate(st, model_id)
    _sync_spec_used(spec, ms)
    if ms.get("exhausted"):
        return False, "exhausted"
    if spec.get("stop_when_exhausted", True):
        rem = _remaining(spec, ms)
        if rem is not None and rem <= 0:
            return False, "exhausted"
    # 临时不可用冷却（如 decision-model 端点 url error）
    cool_until = float(ms.get("cooldown_until") or 0.0)
    if cool_until and time.time() < cool_until:
        return False, "cooldown"
    return True, "ok"


def _refresh_availability_alerts(doc: dict[str, Any], st: dict[str, Any]) -> None:
    """扫描到期/耗尽，自动告警并（用完即停时）跳过。"""
    for spec in doc.get("models") or []:
        mid = str(spec.get("id"))
        if not mid:
            continue
        dl = _days_left(spec.get("expires_at"))
        if dl is not None and dl < 0:
            _add_alert(
                st,
                level="warn",
                code="expired",
                model_id=mid,
                message=f"{mid}（{spec.get('model')}）已于 {spec.get('expires_at')} 到期，自动跳过",
                dedupe_key=f"expired:{mid}:{spec.get('expires_at')}",
            )
        ms = _mstate(st, mid)
        _sync_spec_used(spec, ms)
        if spec.get("stop_when_exhausted", True):
            rem = _remaining(spec, ms)
            if rem is not None and rem <= 0 and not ms.get("exhausted"):
                ms["exhausted"] = True
                ms["exhausted_at"] = _now_iso()
                ms["disabled_reason"] = "quota_exhausted"
            if ms.get("exhausted"):
                _add_alert(
                    st,
                    level="warn",
                    code="quota_exhausted",
                    model_id=mid,
                    message=f"{mid}（{spec.get('model')}）额度耗尽，已用完即停并跳过",
                    dedupe_key=f"exhausted:{mid}",
                )


def catalog_snapshot() -> dict[str, Any]:
    """对外（面板/接口）展示的安全目录：不含任何密钥值。"""
    with _LOCK:
        doc = _load_catalog_doc()
        st = _load_state()
        # 月度重置在读取时检查
        for spec in doc.get("models") or []:
            mid = str(spec.get("id"))
            q = spec.get("quota") or {}
            if q.get("reset") == "monthly":
                ms = _mstate(st, mid)
                period = _quota_period(spec)
                if ms.get("period") and ms.get("period") != period:
                    ms["used"] = 0
                    ms["exhausted"] = False
                    ms.pop("exhausted_at", None)
                    ms.pop("disabled_reason", None)
                if ms.get("period") != period:
                    ms["period"] = period
        _refresh_availability_alerts(doc, st)
        _save_state(st)
        models: list[dict[str, Any]] = []
        for spec in doc.get("models") or []:
            mid = str(spec.get("id"))
            ms = _mstate(st, mid)
            _sync_spec_used(spec, ms)
            ok, reason = model_available(mid, doc=doc, st=st)
            q = dict(spec.get("quota") or {})
            total = q.get("total")
            used = int(ms.get("used") or 0)
            models.append(
                {
                    "id": mid,
                    "model": spec.get("model"),
                    "type": spec.get("type"),
                    "role": spec.get("role"),
                    "task_tags": list(spec.get("task_tags") or []),
                    "enabled": bool(spec.get("enabled", True)),
                    "stop_when_exhausted": bool(spec.get("stop_when_exhausted", True)),
                    "single_test_only": bool(spec.get("single_test_only")),
                    "interactive_only": bool(spec.get("interactive_only")),
                    "expires_at": spec.get("expires_at"),
                    "days_left": _days_left(spec.get("expires_at")),
                    "quota": {
                        "total": total,
                        "used": used,
                        "remaining": (
                            0
                            if ms.get("exhausted") and spec.get("stop_when_exhausted", True)
                            else _remaining(spec, ms)
                        ),
                        "unit": q.get("unit"),
                        "reset": q.get("reset"),
                    },
                    "available": ok,
                    "reason": reason,
                    "exhausted": bool(ms.get("exhausted")),
                    "calls": int(ms.get("calls") or 0),
                    "last_used_at": ms.get("last_used_at") or "",
                    "last_error": str(ms.get("last_error") or "")[:200],
                    "note": spec.get("note") or "",
                    "priority": spec.get("priority"),
                }
            )
        stats = st.get("stats") or {}
        return {
            "provider": PROVIDER,
            "main_force": doc.get("main_force") or LOCAL_MAIN,
            "base_url": COMPAT_BASE,
            **api_key_status(),
            "quota_policy": doc.get("quota_policy") or {},
            "routing": doc.get("routing") or {"roles": ROLE_TASKS, "chains": CHAINS},
            "models": sorted(models, key=lambda x: (str(x.get("type")), int(x.get("priority") or 99))),
            "alerts": list((st.get("alerts") or [])[-30:]),
            "stats": {
                "calls": int(stats.get("calls") or 0),
                "cache_hits": int(stats.get("cache_hits") or 0),
                "fallbacks": int(stats.get("fallbacks") or 0),
                "by_model": dict(stats.get("by_model") or {}),
                "usage_log_lines": _usage_line_count(),
            },
            "updated_at": _now_iso(),
        }


def _usage_line_count() -> int:
    try:
        with USAGE_PATH.open("rb") as fh:
            return sum(1 for _ in fh)
    except Exception:
        return 0


# ── 用量统计 / 告警写入 ────────────────────────────────────────────────────

def _record_usage(
    model_id: str,
    *,
    ok: bool,
    usage: dict[str, Any] | None = None,
    kind: str = "chat",
    detail: str = "",
) -> None:
    with _LOCK:
        doc = _load_catalog_doc()
        spec = _get_model_entry(doc, model_id) or {}
        st = _load_state()
        ms = _mstate(st, model_id)
        _sync_spec_used(spec, ms)
        q = spec.get("quota") or {}
        unit = str(q.get("unit") or "")
        delta = 0
        if ok:
            if unit.startswith("tokens"):
                u = usage or {}
                try:
                    delta = int(u.get("total_tokens") or 0)
                except Exception:
                    delta = 0
                if delta <= 0 and detail:
                    delta = max(1, len(detail) // 2)
            elif unit.startswith("images"):
                delta = 1
            elif unit.startswith("chars"):
                delta = len(detail or "")
            ms["used"] = int(ms.get("used") or 0) + delta
            ms["calls"] = int(ms.get("calls") or 0) + 1
            ms["last_used_at"] = _now_iso()
            ms.pop("last_error", None)
        stats = st.setdefault("stats", {})
        if ok:
            stats["calls"] = int(stats.get("calls") or 0) + 1
            bm = stats.setdefault("by_model", {})
            bm[model_id] = int(bm.get(model_id) or 0) + 1
        _save_state(st)
        entry = {
            "at": _now_iso(),
            "provider": PROVIDER,
            "model_id": model_id,
            "model": spec.get("model"),
            "kind": kind,
            "ok": bool(ok),
            "delta": delta,
            "unit": unit,
            "usage": usage or {},
            "detail": (detail or "")[:160],
        }
        try:
            USAGE_PATH.parent.mkdir(parents=True, exist_ok=True)
            with USAGE_PATH.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except Exception:
            pass


def _mark_exhausted(model_id: str, reason: str) -> None:
    with _LOCK:
        doc = _load_catalog_doc()
        spec = _get_model_entry(doc, model_id) or {}
        total = (spec.get("quota") or {}).get("total")
        st = _load_state()
        ms = _mstate(st, model_id)
        if total is not None:
            try:
                ms["used"] = max(int(ms.get("used") or 0), int(total))
            except Exception:
                pass
        ms["exhausted"] = True
        ms["exhausted_at"] = ms.get("exhausted_at") or _now_iso()
        ms["disabled_reason"] = reason
        ms["last_error"] = reason
        _add_alert(
            st,
            level="warn",
            code="quota_exhausted",
            model_id=model_id,
            message=f"{model_id} 免费额度耗尽（{reason}），已用完即停并跳过，自动回退下一模型/本地",
            dedupe_key=f"exhausted:{model_id}",
        )
        _save_state(st)


def _mark_unavailable(model_id: str, error: str, *, cooldown_sec: float = 3600.0) -> None:
    with _LOCK:
        st = _load_state()
        ms = _mstate(st, model_id)
        ms["last_error"] = str(error)[:240]
        ms["unavailable_at"] = _now_iso()
        ms["cooldown_until"] = time.time() + float(cooldown_sec)
        _add_alert(
            st,
            level="warn",
            code="model_unavailable",
            model_id=model_id,
            message=f"{model_id} 暂不可用：{str(error)[:120]}；已回退下一模型/本地",
            dedupe_key=f"unavailable:{model_id}:{int(time.time() // max(60, cooldown_sec))}",
        )
        _save_state(st)


def _mark_fallback(from_model: str, to_model: str, reason: str) -> None:
    with _LOCK:
        st = _load_state()
        stats = st.setdefault("stats", {})
        stats["fallbacks"] = int(stats.get("fallbacks") or 0) + 1
        _add_alert(
            st,
            level="info",
            code="fallback",
            model_id=from_model,
            message=f"{from_model} 失败（{reason[:80]}）→ 回退 {to_model}",
            dedupe_key=f"fallback:{from_model}:{to_model}:{int(time.time() // 300)}",
            notify=False,
        )
        _save_state(st)


class _RateSlot:
    """_rate_gate 返回的占用槽：请求结束必须 release()，否则并发信号量会永久泄漏。"""

    __slots__ = ("_sem",)

    def __init__(self, sem: threading.Semaphore) -> None:
        self._sem = sem

    def release(self) -> None:
        sem = self._sem
        if sem is not None:
            self._sem = None
            sem.release()

    def __enter__(self) -> "_RateSlot":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.release()


def _rate_gate(spec: dict[str, Any]) -> _RateSlot:
    mid = str(spec.get("id"))
    max_conc = max(1, int(spec.get("max_concurrency") or 2))
    with _LOCK:
        sem = _SEMS.get(mid)
        if sem is None:
            sem = threading.Semaphore(max_conc)
            _SEMS[mid] = sem
    sem.acquire()
    min_int = float(spec.get("min_interval_sec") or 0.0)
    if min_int > 0:
        with _LOCK:
            now = time.time()
            last = _LAST_CALL.get(mid, 0.0)
            wait = max(0.0, min_int - (now - last))
            _LAST_CALL[mid] = now + wait
        if wait > 0:
            time.sleep(wait)
    return _RateSlot(sem)


def _classify_error(code: int | None, body: str) -> tuple[str, str]:
    txt = body or ""
    low = txt.lower()
    if "allocationquota.freetieronly" in low or "free quota" in low or "freetieronly" in low:
        return "quota_exhausted", "AllocationQuota.FreeTierOnly"
    if "not activated" in low or "url error" in low or "model not exist" in low or "not found" in low:
        return "unavailable", txt[:180]
    if code == 429 or "rate limit" in low or "throttl" in low:
        return "rate_limited", txt[:180]
    if code in (401, 403):
        return "auth_or_quota", txt[:180]
    return "error", txt[:180]


def _http_post_json(url: str, payload: dict[str, Any], *, timeout: float, key: str) -> tuple[int, str]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        raise BailianError(f"{type(exc).__name__}: {str(exc)[:180]}") from exc


# ── 原子模型调用 ───────────────────────────────────────────────────────────

def _build_chat_payload(spec: dict[str, Any], messages: list[dict], temperature: float, max_tokens: int) -> dict[str, Any]:
    mt = max(64, min(int(max_tokens or 1024), int(spec.get("max_tokens_cap") or 8192)))
    payload: dict[str, Any] = {
        "model": spec.get("model"),
        "messages": messages,
        "temperature": float(temperature),
        "max_tokens": mt,
    }
    if str(spec.get("thinking") or "off") == "off":
        payload["enable_thinking"] = False
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    else:
        # glm-5.4 等强制思考模型：不传 enable_thinking（服务端默认 true）
        pass
    return payload


def call_chat_model(
    model_id: str,
    messages: list[dict],
    *,
    temperature: float = 0.6,
    max_tokens: int = 1024,
    timeout: float | None = None,
    task: str = "",
) -> str:
    """单次调用百炼 OpenAI 兼容 chat；额度/到期门禁 + 统计 + 错误分类。"""
    return str(
        call_chat_model_meta(
            model_id,
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=timeout,
            task=task,
        ).get("text")
        or ""
    )


def call_chat_model_meta(
    model_id: str,
    messages: list[dict],
    *,
    temperature: float = 0.6,
    max_tokens: int = 1024,
    timeout: float | None = None,
    task: str = "",
) -> dict[str, Any]:
    """同 call_chat_model，但返回文本 + usage 等元信息。"""
    with _LOCK:
        doc = _load_catalog_doc()
        st = _load_state()
        ok, reason = model_available(model_id, task=task, doc=doc, st=st)
        spec = _get_model_entry(doc, model_id) or {}
    if not ok:
        if reason == "exhausted":
            raise BailianQuotaExhausted(model_id, f"{model_id} 已标记额度耗尽")
        raise BailianModelUnavailable(f"{model_id} 不可用：{reason}")
    key = resolve_api_key()
    if not key:
        raise BailianError("未配置 DASHSCOPE_API_KEY")
    payload = _build_chat_payload(spec, messages, temperature, max_tokens)
    timeout = float(timeout or os.environ.get("AI_VIDEO_BAILIAN_TIMEOUT") or 120)
    slot = _rate_gate(spec)
    t0 = time.time()
    try:
        code, body = _http_post_json(f"{COMPAT_BASE}/chat/completions", payload, timeout=timeout, key=key)
    finally:
        slot.release()
    elapsed = round(time.time() - t0, 2)
    if code >= 400:
        kind, msg = _classify_error(code, body)
        _record_usage(model_id, ok=False, kind="chat", detail=msg)
        if kind == "quota_exhausted":
            _mark_exhausted(model_id, f"HTTP {code} {msg}")
            raise BailianQuotaExhausted(model_id, f"HTTP {code} {msg}")
        if kind in {"unavailable", "rate_limited"}:
            _mark_unavailable(model_id, f"HTTP {code} {msg}", cooldown_sec=600.0 if kind == "rate_limited" else 3600.0)
            raise BailianModelUnavailable(f"{model_id} HTTP {code} {msg}")
        raise BailianError(f"{model_id} HTTP {code} {msg}")
    data = json.loads(body or "{}")
    choices = data.get("choices") or []
    msg_obj = (choices[0].get("message") if choices else {}) or {}
    content = str(msg_obj.get("content") or "").strip()
    if not content:
        rc = str(msg_obj.get("reasoning_content") or "").strip()
        if rc:
            raise BailianError(f"{model_id} 正文为空（仅返回 reasoning_content，{len(rc)} 字）")
        raise BailianError(f"{model_id} 返回空内容")
    _record_usage(model_id, ok=True, usage=data.get("usage") or {}, kind="chat", detail=content)
    return {"text": content, "usage": data.get("usage") or {}, "elapsed": elapsed, "model_id": model_id, "model": spec.get("model")}


def call_chat_model_stream(
    model_id: str,
    messages: list[dict],
    *,
    temperature: float = 0.6,
    max_tokens: int = 1024,
    timeout: float | None = None,
    task: str = "",
):
    """流式调用百炼 OpenAI 兼容 chat（SSE）；逐块 yield 正文增量。

    门禁/统计/错误分类与 call_chat_model_meta 一致；失败在首个 token 前抛出，
    由 RoutedLLM 决定是否切下一个模型。使用 read1 避免 4KB 缓冲导致「一次性整段输出」。
    """
    with _LOCK:
        doc = _load_catalog_doc()
        st = _load_state()
        ok, reason = model_available(model_id, task=task, doc=doc, st=st)
        spec = _get_model_entry(doc, model_id) or {}
    if not ok:
        if reason == "exhausted":
            raise BailianQuotaExhausted(model_id, f"{model_id} 已标记额度耗尽")
        raise BailianModelUnavailable(f"{model_id} 不可用：{reason}")
    key = resolve_api_key()
    if not key:
        raise BailianError("未配置 DASHSCOPE_API_KEY")
    payload = _build_chat_payload(spec, messages, temperature, max_tokens)
    payload["stream"] = True
    timeout = float(timeout or os.environ.get("AI_VIDEO_BAILIAN_TIMEOUT") or 120)
    req = urllib.request.Request(
        f"{COMPAT_BASE}/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
            "Accept": "text/event-stream",
        },
        method="POST",
    )
    slot = _rate_gate(spec)
    t0 = time.time()
    resp = None
    try:
        try:
            resp = urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            body = exc.read().decode("utf-8", "replace")
            kind, msg = _classify_error(code, body)
            _record_usage(model_id, ok=False, kind="chat", detail=msg)
            if kind == "quota_exhausted":
                _mark_exhausted(model_id, f"HTTP {code} {msg}")
                raise BailianQuotaExhausted(model_id, f"HTTP {code} {msg}") from exc
            if kind in {"unavailable", "rate_limited"}:
                _mark_unavailable(model_id, f"HTTP {code} {msg}", cooldown_sec=600.0 if kind == "rate_limited" else 3600.0)
                raise BailianModelUnavailable(f"{model_id} HTTP {code} {msg}") from exc
            raise BailianError(f"{model_id} HTTP {code} {msg}") from exc
        except BailianError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise BailianError(f"{type(exc).__name__}: {str(exc)[:180]}") from exc
        read_chunk = getattr(resp, "read1", None) or resp.read
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        buf = ""
        pieces: list[str] = []
        usage: dict[str, Any] = {}

        def _consume(line: str):
            nonlocal usage
            line = line.strip()
            if not line or line.startswith(":") or not line.startswith("data:"):
                return None
            data = line[5:].strip()
            if not data or data == "[DONE]":
                return None
            try:
                obj = json.loads(data)
            except json.JSONDecodeError:
                return None
            if obj.get("usage"):
                usage = obj.get("usage") or usage
            choices = obj.get("choices") or []
            if not choices:
                return None
            delta_obj = choices[0].get("delta") or {}
            piece = str(delta_obj.get("content") or "")
            return piece or None

        while True:
            chunk = read_chunk(4096)
            if not chunk:
                buf += decoder.decode(b"", final=True)
                break
            buf += decoder.decode(chunk)
            while "\n" in buf:
                line, buf = buf.split("\n", 1)
                piece = _consume(line)
                if piece:
                    pieces.append(piece)
                    yield piece
        piece = _consume(buf.strip())
        if piece:
            pieces.append(piece)
            yield piece
        text = "".join(pieces).strip()
        if not text:
            raise BailianError(f"{model_id} 流式返回为空")
        elapsed = round(time.time() - t0, 2)
        _record_usage(model_id, ok=True, usage=usage, kind="chat", detail=text)
        self_info = {"text": text, "usage": usage, "elapsed": elapsed, "model_id": model_id, "model": spec.get("model")}
        return self_info
    finally:
        slot.release()
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass


# ── 缓存（200 观众分批评分）────────────────────────────────────────────────

def _cache_key(model_id: str, messages: list[dict], temperature: float, max_tokens: int) -> str:
    blob = json.dumps(
        {"m": model_id, "msgs": messages, "t": round(float(temperature), 4), "mt": int(max_tokens)},
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _cache_get(key: str) -> str | None:
    p = CACHE_DIR / f"{key}.json"
    if not p.is_file():
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        if time.time() - float(d.get("created_at") or 0) > CACHE_TTL_SEC:
            return None
        return str(d.get("text") or "") or None
    except Exception:
        return None


def _cache_put(key: str, model_id: str, text: str) -> None:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        _atomic_json(
            CACHE_DIR / f"{key}.json",
            {"created_at": time.time(), "model_id": model_id, "text": text},
        )
    except Exception:
        pass


# ── 路由 LLM（给 Orchestrator.llm(role) 用）─────────────────────────────────

def task_for_role(role: str | None) -> str:
    r = str(role or "").strip().lower()
    if not r:
        return "local_primary"
    if r in ROLE_TASKS:
        return ROLE_TASKS[r]
    return "local_primary"


class RoutedLLM:
    """本地为主 + 百炼兜底/按任务路由的 LLM 外观（兼容 LocalLLM 接口）。"""

    def __init__(
        self,
        local: Any | None,
        *,
        task: str = "local_primary",
        temperature: float = 0.8,
        max_tokens: int = 4096,
        timeout: int = 300,
    ) -> None:
        self.local = local
        self.task = task
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.last_route: dict[str, Any] = {}

    # ---- 兼容 LocalLLM 的只读属性 ----
    @property
    def model(self) -> str:
        if self.local is not None:
            m = str(getattr(self.local, "model", "") or "").strip()
            if m:
                return m
        return ""

    @property
    def base_url(self) -> str:
        return str(getattr(self.local, "base_url", "") or "")

    @property
    def api_key(self) -> str:
        return str(getattr(self.local, "api_key", "") or "")

    def list_models(self) -> list[str]:
        if self.local is not None and hasattr(self.local, "list_models"):
            return list(self.local.list_models())
        return []

    def _local_ready(self) -> bool:
        if self.local is None:
            return False
        return bool(str(getattr(self.local, "model", "") or "").strip())

    def _chain(self) -> list[str]:
        return list(CHAINS.get(self.task) or CHAINS["local_primary"])

    def chat_messages(
        self,
        messages: list[dict],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        temp = self.temperature if temperature is None else float(temperature)
        mt = self.max_tokens if max_tokens is None else int(max_tokens)
        from app.llm import LLMError

        chain = self._chain()
        errors: list[str] = []
        tried: list[str] = []
        cacheable = self.task in CACHEABLE_TASKS and str(os.environ.get("AI_VIDEO_BAILIAN_CACHE") or "1") not in {"0", "false", "off"}
        for item in chain:
            tried.append(item)
            if item == "local":
                if not self._local_ready():
                    continue
                try:
                    text = self.local.chat_messages(messages, temperature=temp, max_tokens=mt)
                    self.last_route = {"task": self.task, "used": "local", "tried": tried}
                    return text
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"local: {str(exc)[:120]}")
                    continue
            # 云端候选：先查门禁
            ok, reason = model_available(item, task=self.task)
            if not ok:
                errors.append(f"{item}: {reason}")
                if reason in {"expired", "exhausted"}:
                    with _LOCK:
                        st2 = _load_state()
                        doc2 = _load_catalog_doc()
                        sp2 = _get_model_entry(doc2, item) or {}
                        if reason == "expired":
                            _add_alert(
                                st2,
                                level="warn",
                                code="expired",
                                model_id=item,
                                message=f"{item}（{sp2.get('model')}）已于 {sp2.get('expires_at')} 到期，自动跳过",
                                dedupe_key=f"expired:{item}:{sp2.get('expires_at')}",
                            )
                        else:
                            _add_alert(
                                st2,
                                level="warn",
                                code="quota_exhausted",
                                model_id=item,
                                message=f"{item}（{sp2.get('model')}）额度耗尽，已用完即停并跳过",
                                dedupe_key=f"exhausted:{item}",
                            )
                        _save_state(st2)
                continue
            if cacheable:
                ckey = _cache_key(item, messages, temp, mt)
                hit = _cache_get(ckey)
                if hit is not None:
                    with _LOCK:
                        st = _load_state()
                        st.setdefault("stats", {})["cache_hits"] = int((st.get("stats") or {}).get("cache_hits") or 0) + 1
                        _save_state(st)
                    self.last_route = {"task": self.task, "used": item, "tried": tried, "cache_hit": True}
                    return hit
            try:
                text = call_chat_model(item, messages, temperature=temp, max_tokens=mt, task=self.task)
                if cacheable:
                    _cache_put(_cache_key(item, messages, temp, mt), item, text)
                if errors:
                    prev = tried[tried.index(item) - 1] if tried.index(item) > 0 else "local"
                    _mark_fallback(prev, item, errors[-1])
                self.last_route = {"task": self.task, "used": item, "tried": tried}
                return text
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{item}: {str(exc)[:160]}")
                continue
        self.last_route = {"task": self.task, "used": "", "tried": tried, "errors": errors[-4:]}
        raise LLMError(f"所有模型均不可用（task={self.task}）：" + "；".join(errors[-4:]))

    def chat(
        self,
        system: str,
        user: str,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        return self.chat_messages(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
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
        except Exception as exc:  # noqa: BLE001
            from app.llm import LLMError

            raise LLMError(f"模型未返回可用 JSON：{(text or '')[:180]}") from exc

    def stream_chat_messages(self, messages: list[dict], *, temperature: float | None = None, max_tokens: int | None = None):
        """主线对话流式：本地可用走本地 SSE；本地不可用/失败时云端同样走 SSE，
        逐块产出 token（不再等整段回答完成才一次性输出）。"""
        from app.llm import LLMError

        temp = self.temperature if temperature is None else float(temperature)
        mt = int(self.max_tokens if max_tokens is None else max_tokens)
        chain = self._chain()
        errors: list[str] = []
        tried: list[str] = []
        yielded = False
        for item in chain:
            tried.append(item)
            if item == "local":
                if not self._local_ready():
                    continue
                try:
                    for delta in self.local.stream_chat_messages(messages, temperature=temp, max_tokens=mt):
                        if delta:
                            yielded = True
                            yield delta
                    if not yielded:
                        raise LLMError("local 流式返回为空")
                    self.last_route = {"task": self.task, "used": "local", "tried": tried, "stream": True}
                    return
                except Exception as exc:  # noqa: BLE001
                    if yielded:
                        return  # 已输出部分内容，不能再换模型重答
                    errors.append(f"local: {str(exc)[:120]}")
                    continue
            ok, reason = model_available(item, task=self.task)
            if not ok:
                errors.append(f"{item}: {reason}")
                continue
            try:
                for delta in call_chat_model_stream(item, messages, temperature=temp, max_tokens=mt, task=self.task):
                    if delta:
                        yielded = True
                        yield delta
                if not yielded:
                    raise LLMError("模型流式返回为空")
                if errors:
                    prev = tried[tried.index(item) - 1] if tried.index(item) > 0 else "local"
                    _mark_fallback(prev, item, errors[-1])
                self.last_route = {"task": self.task, "used": item, "tried": tried, "stream": True}
                return
            except Exception as exc:  # noqa: BLE001
                if yielded:
                    # 已经输出给前端一部分，不能换模型重来（会重复/错乱）
                    return
                errors.append(f"{item}: {str(exc)[:160]}")
                continue
        self.last_route = {"task": self.task, "used": "", "tried": tried, "errors": errors[-4:]}
        raise LLMError(f"所有模型均不可用（task={self.task}）：" + "；".join(errors[-4:]))


# ── 视觉：少量首帧/修图/兜底/A-B（主力仍 Flux）──────────────────────────────

def generate_image(
    prompt: str,
    out_path: str | Path,
    *,
    model_id: str | None = None,
    size: str = "1344*768",
    task: str = "single_test",
    timeout: float | None = None,
    meta_dir: str | Path | None = None,
) -> dict[str, Any]:
    """调用百炼图片模型并下载图片。默认 wan2.7-image；qwen-image 仅允许 single_test。"""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    mid = model_id or ("wan2_7_image" if task != "single_test" else "qwen_image_2_1_pro")
    with _LOCK:
        doc = _load_catalog_doc()
        st = _load_state()
        ok, reason = model_available(mid, task=task, doc=doc, st=st)
        spec = _get_model_entry(doc, mid) or {}
    if not ok:
        if reason == "exhausted":
            raise BailianQuotaExhausted(mid, f"{mid} 已标记额度耗尽")
        raise BailianModelUnavailable(f"{mid} 不可用：{reason}")
    if spec.get("type") != "image":
        raise BailianError(f"{mid} 不是图片模型")
    key = resolve_api_key()
    if not key:
        raise BailianError("未配置 DASHSCOPE_API_KEY")
    payload = {
        "model": spec.get("model"),
        "input": {"messages": [{"role": "user", "content": [{"text": prompt}]}]},
        "parameters": {"size": size, "n": 1, "prompt_extend": False, "watermark": False},
    }
    timeout = float(timeout or os.environ.get("AI_VIDEO_BAILIAN_IMAGE_TIMEOUT") or 180)
    slot = _rate_gate(spec)
    t0 = time.time()
    try:
        code, body = _http_post_json(IMAGE_URL, payload, timeout=timeout, key=key)
    finally:
        slot.release()
    if code >= 400:
        kind, msg = _classify_error(code, body)
        _record_usage(mid, ok=False, kind="image", detail=msg)
        if kind == "quota_exhausted":
            _mark_exhausted(mid, f"HTTP {code} {msg}")
            raise BailianQuotaExhausted(mid, f"HTTP {code} {msg}")
        if kind == "unavailable":
            _mark_unavailable(mid, f"HTTP {code} {msg}")
            raise BailianModelUnavailable(f"{mid} HTTP {code} {msg}")
        raise BailianError(f"{mid} HTTP {code} {msg}")
    data = json.loads(body or "{}")
    url = ""
    try:
        content = data["output"]["choices"][0]["message"]["content"]
        for part in content:
            if isinstance(part, dict) and part.get("image"):
                url = str(part["image"])
                break
    except Exception:
        pass
    if not url:
        _record_usage(mid, ok=False, kind="image", detail="no_image_url")
        raise BailianError(f"{mid} 未返回图片 URL：{body[:200]}")
    tmp = out.with_name(out.name + ".tmp")
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        tmp.write_bytes(resp.read())
    os.replace(tmp, out)
    elapsed = round(time.time() - t0, 2)
    _record_usage(mid, ok=True, kind="image", detail=prompt)
    meta = {
        "ok": True,
        "provider": PROVIDER,
        "model_id": mid,
        "model": spec.get("model"),
        "task": task,
        "size": size,
        "prompt": prompt,
        "path": str(out),
        "elapsed": elapsed,
        "created_at": _now_iso(),
    }
    try:
        md = Path(meta_dir) if meta_dir else out.parent
        md.mkdir(parents=True, exist_ok=True)
        (md / (out.stem + ".meta.json")).write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    return meta


# ── 多模态：关键帧审片 / 质检（单帧，不整段视频）────────────────────────────

DEFAULT_KEYFRAME_PROMPT = (
    "这是一条90年代中国农村题材短剧的分镜关键帧。请只输出一个 JSON 对象，不要 Markdown，不要多余文字：\n"
    '{"score": 0-10 的整数, "era_ok": true/false 是否符合1990年代中国农村, "faces": 检测到的清晰人脸数量, '
    '"text_artifact": true/false 是否出现乱码/字幕/UI/水印, "ghosting": true/false 是否有半透明叠影, '
    '"issues": ["问题1","问题2"], "summary": "30字内中文评语"}\n'
    "评语要具体指出画面内容与明显瑕疵；没问题是 issues=[]、summary 写图片内容即可。"
)


def review_keyframe(
    image_path: str | Path,
    *,
    prompt: str = "",
    model_id: str = "qwen3_5_omni_plus",
    max_tokens: int = 500,
    temperature: float = 0.2,
    timeout: float | None = None,
) -> dict[str, Any]:
    """抽单张关键帧做审片/质检（qwen3.5-omni-plus）；不接收视频路径。"""
    p = Path(image_path)
    if not p.is_file():
        raise BailianError(f"关键帧文件不存在：{p}")
    ext = p.suffix.lower()
    if ext in {".mp4", ".mov", ".webm", ".avi", ".mkv"}:
        raise BailianError("多模态审片只抽关键帧图片，不整段视频塞入（与 H3 错峰）")
    mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}.get(ext, "image/png")
    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
    from app.jsonutil import extract_json

    messages = [
        {
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                {"type": "text", "text": (prompt or DEFAULT_KEYFRAME_PROMPT).strip()},
            ],
        }
    ]
    with _LOCK:
        doc = _load_catalog_doc()
        st = _load_state()
        ok, reason = model_available(model_id, task="keyframe_review", doc=doc, st=st)
        spec = _get_model_entry(doc, model_id) or {}
    if not ok:
        if reason == "exhausted":
            raise BailianQuotaExhausted(model_id, f"{model_id} 已标记额度耗尽")
        raise BailianModelUnavailable(f"{model_id} 不可用：{reason}")
    key = resolve_api_key()
    if not key:
        raise BailianError("未配置 DASHSCOPE_API_KEY")
    payload = {
        "model": spec.get("model") or "qwen3.5-omni-plus",
        "messages": messages,
        "temperature": float(temperature),
        "max_tokens": int(max_tokens),
        "enable_thinking": False,
    }
    timeout = float(timeout or os.environ.get("AI_VIDEO_BAILIAN_TIMEOUT") or 120)
    slot = _rate_gate(spec)
    t0 = time.time()
    try:
        code, body = _http_post_json(f"{COMPAT_BASE}/chat/completions", payload, timeout=timeout, key=key)
    finally:
        slot.release()
    elapsed = round(time.time() - t0, 2)
    if code >= 400:
        kind, msg = _classify_error(code, body)
        _record_usage(model_id, ok=False, kind="keyframe_review", detail=msg)
        if kind == "quota_exhausted":
            _mark_exhausted(model_id, f"HTTP {code} {msg}")
            raise BailianQuotaExhausted(model_id, f"HTTP {code} {msg}")
        if kind == "unavailable":
            _mark_unavailable(model_id, f"HTTP {code} {msg}")
            raise BailianModelUnavailable(f"{model_id} HTTP {code} {msg}")
        raise BailianError(f"{model_id} HTTP {code} {msg}")
    data = json.loads(body or "{}")
    msg_obj = (((data.get("choices") or [{}])[0].get("message")) or {})
    content = str(msg_obj.get("content") or "").strip()
    if not content:
        raise BailianError(f"{model_id} 返回空内容")
    _record_usage(model_id, ok=True, usage=data.get("usage") or {}, kind="keyframe_review", detail=content)
    try:
        parsed = extract_json(content)
    except Exception:
        parsed = {}
    return {
        "ok": True,
        "provider": PROVIDER,
        "model_id": model_id,
        "model": spec.get("model"),
        "image": str(p),
        "content": content,
        "parsed": parsed if isinstance(parsed, dict) else {},
        "usage": data.get("usage") or {},
        "elapsed": elapsed,
    }


# ── 语音：sambert 备用/草稿/群演（403 自动标记耗尽并回退提示）─────────────────

def tts_sambert(
    text: str,
    out_path: str | Path,
    *,
    voice: str = "zhide",
    sample_rate: int = 48000,
    model_id: str = "sambert_zhide_v1",
    timeout: float | None = None,
) -> dict[str, Any]:
    """sambert-zhide-v1 备用 TTS。额度耗尽时标记耗尽 + 告警 + 返回 fallback=local_cosyvoice2 提示。"""
    with _LOCK:
        doc = _load_catalog_doc()
        st = _load_state()
        spec = _get_model_entry(doc, model_id) or {}
        q = spec.get("quota") or {}
        if q.get("reset") == "monthly":
            ms = _mstate(st, model_id)
            period = _quota_period(spec)
            if ms.get("period") and ms.get("period") != period:
                ms["used"] = 0
                ms["exhausted"] = False
                ms.pop("exhausted_at", None)
                ms.pop("disabled_reason", None)
            ms["period"] = period
            _save_state(st)
        ok, reason = model_available(model_id, task="tts_backup", doc=doc, st=st)
    if not ok:
        if reason == "exhausted":
            raise BailianQuotaExhausted(model_id, f"{model_id} 已标记额度耗尽（备用 TTS 不可用，请走本地 CosyVoice2）")
        raise BailianModelUnavailable(f"{model_id} 不可用：{reason}")
    key = resolve_api_key()
    if not key:
        raise BailianError("未配置 DASHSCOPE_API_KEY")
    try:
        import dashscope
        from dashscope.audio.tts import SpeechSynthesizer
    except Exception as exc:  # noqa: BLE001
        raise BailianError(f"未安装 dashscope SDK：{exc}") from exc
    dashscope.api_key = key
    slot = _rate_gate(spec)
    t0 = time.time()
    try:
        res = SpeechSynthesizer.call(
            model=str(spec.get("model") or model_id),
            text=text,
            format="wav",
            sample_rate=int(sample_rate),
            timeout_millis=int(float(timeout or 60) * 1000),
        )
    finally:
        slot.release()
    elapsed = round(time.time() - t0, 2)
    raw = res.get_response() if hasattr(res, "get_response") else ""
    try:
        resp = json.loads(raw) if isinstance(raw, str) else (raw or {})
    except Exception:
        resp = {"raw": str(raw)[:300]}
    st_code = resp.get("status_code")
    code_str = str(resp.get("code") or "")
    if st_code not in (None, 200) or code_str:
        msg = f"status={st_code} code={code_str} {str(resp.get('message') or '')[:160]}"
        _record_usage(model_id, ok=False, kind="tts", detail=msg)
        kind, _ = _classify_error(int(st_code) if str(st_code).isdigit() else 403, raw if isinstance(raw, str) else json.dumps(resp))
        if kind == "quota_exhausted" or "AllocationQuota.FreeTierOnly" in code_str or st_code == 44:
            _mark_exhausted(model_id, f"status={st_code} {code_str}".strip())
            raise BailianQuotaExhausted(model_id, msg)
        _mark_unavailable(model_id, msg)
        raise BailianModelUnavailable(f"{model_id} {msg}")
    audio = res.get_audio_data() if hasattr(res, "get_audio_data") else None
    if not audio:
        _record_usage(model_id, ok=False, kind="tts", detail="empty_audio")
        raise BailianError(f"{model_id} 返回空音频")
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(audio)
    _record_usage(model_id, ok=True, kind="tts", detail=text)
    return {
        "ok": True,
        "provider": PROVIDER,
        "model_id": model_id,
        "model": spec.get("model"),
        "voice": voice,
        "path": str(out),
        "bytes": len(audio),
        "elapsed": elapsed,
        "fallback": "local_cosyvoice2",
    }


def tts_backup_with_fallback(text: str, out_path: str | Path, **kwargs: Any) -> dict[str, Any]:
    """备用 TTS 入口：sambert 失败/额度耗尽时不花钱，返回应回退到本地 CosyVoice2 的结果。"""
    try:
        return tts_sambert(text, out_path, **kwargs)
    except BailianQuotaExhausted as exc:
        return {
            "ok": False,
            "provider": PROVIDER,
            "model_id": getattr(exc, "model_id", "sambert_zhide_v1"),
            "error": str(exc),
            "fallback": "local_cosyvoice2",
            "message": "sambert 免费额度已耗尽（用完即停），主角/旁白请继续用本地 CosyVoice2 参考音频或高质量商业 TTS",
        }
    except BailianModelUnavailable as exc:
        return {
            "ok": False,
            "provider": PROVIDER,
            "model_id": "sambert_zhide_v1",
            "error": str(exc),
            "fallback": "local_cosyvoice2",
            "message": "sambert 暂不可用，回退本地 CosyVoice2",
        }


__all__ = [
    "BailianError",
    "BailianQuotaExhausted",
    "BailianModelUnavailable",
    "RoutedLLM",
    "ROLE_TASKS",
    "CHAINS",
    "catalog_snapshot",
    "model_available",
    "call_chat_model",
    "call_chat_model_meta",
    "task_for_role",
    "resolve_api_key",
    "api_key_status",
    "generate_image",
    "review_keyframe",
    "tts_sambert",
    "tts_backup_with_fallback",
    "DEFAULT_KEYFRAME_PROMPT",
]

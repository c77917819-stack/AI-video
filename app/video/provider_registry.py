"""Video Provider Registry, Runtime Circuit-Breaker, Budget, Concurrency, and Execution."""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app.video.api_adapters import (
    STATUS_FAILED,
    STATUS_MODERATION_REJECTED,
    STATUS_QUEUED,
    STATUS_QUOTA_EXHAUSTED,
    STATUS_RATE_LIMITED,
    STATUS_RUNNING,
    STATUS_SUCCEEDED,
    STATUS_TIMEOUT,
    TERMINAL_FAILURE_STATUSES,
    get_adapter,
    transcode_api_clip,
)
from app.video.engine_schedule import (
    ENGINE_API,
    ENGINE_H3,
    ENGINE_LTX,
    classify_local_failure,
    route_video_shot,
)
from app.video.routing_config import normalize_video_routing

# Strictly serialize local heavy video renders (H3/LTX) to prevent OOM
_LOCAL_RENDER_LOCK = threading.Lock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def build_render_meta(
    base: dict[str, Any] | None = None,
    *,
    engine_requested: str = "",
    engine_used: str = "",
    api_id: str = "",
    model: str = "",
    route_reason: str = "",
    complexity_score: float = 0.0,
    fallback_chain: list[dict[str, Any]] | None = None,
    remote_task_id: str = "",
    cost_actual: float = 0.0,
    lipsync_method: str = "none",
    camera_requested: str = "",
    camera_used: str = "",
    camera_mode: str = "static",
    camera_degraded: bool = False,
    camera_degrade_strategy: str = "",
    h3_steps: int | None = None,
    step_tier: str = "",
    face_swap_stage: str = "",
    reactor_status: str = "",
    skipped_reason: str = "",
    post_clip_face_repair: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Ensure all required render_meta fields (routing + camera + step tiering) are consistently populated."""
    meta = dict(base or {})
    meta["engine_requested"] = engine_requested
    meta["engine_used"] = engine_used
    meta["api_id"] = api_id
    meta["model"] = model
    meta["route_reason"] = route_reason
    meta["complexity_score"] = round(float(complexity_score or 0.0), 2)
    meta["fallback_chain"] = list(fallback_chain or [])
    meta["remote_task_id"] = str(remote_task_id or "")
    meta["cost_actual"] = round(float(cost_actual or 0.0), 4)
    meta["lipsync_method"] = str(lipsync_method or "none")
    meta["camera_requested"] = str(camera_requested or meta.get("camera_requested") or "")
    meta["camera_used"] = str(camera_used or meta.get("camera_used") or "")
    meta["camera_mode"] = str(camera_mode or meta.get("camera_mode") or "static")
    meta["camera_degraded"] = bool(camera_degraded if camera_degraded is not None else meta.get("camera_degraded", False))
    if camera_degrade_strategy or meta.get("camera_degrade_strategy"):
        meta["camera_degrade_strategy"] = str(camera_degrade_strategy or meta.get("camera_degrade_strategy") or "")
    if h3_steps is not None:
        meta["h3_steps"] = int(h3_steps)
    if step_tier:
        meta["step_tier"] = str(step_tier)
    # 换脸阶段/门控原因统一落盘：既不重复扣算力，也方便前端审计
    meta["face_swap_stage"] = str(face_swap_stage or meta.get("face_swap_stage") or "none")
    meta["reactor_status"] = str(reactor_status or meta.get("reactor_status") or "none")
    meta["skipped_reason"] = str(skipped_reason or meta.get("skipped_reason") or "")
    if post_clip_face_repair is not None:
        meta["post_clip_face_repair"] = dict(post_clip_face_repair)
    elif "post_clip_face_repair" not in meta:
        meta["post_clip_face_repair"] = {}
    return meta


class VideoRoutingRuntime:
    """In-memory runtime state for circuit breakers, call stats, budgets, and API semaphores."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tripped: dict[str, dict[str, Any]] = {}
        self._stats: dict[str, dict[str, Any]] = {}
        self._episode_spend: dict[str, float] = {}
        self._api_spend: dict[str, float] = {}
        self._semaphores: dict[str, tuple[int, threading.Semaphore]] = {}

    def reset(self) -> None:
        with self._lock:
            self._tripped.clear()
            self._stats.clear()
            self._episode_spend.clear()
            self._api_spend.clear()
            self._semaphores.clear()

    def reset_circuit_breakers(self) -> None:
        with self._lock:
            self._tripped.clear()

    def trip_api(self, api_id: str, reason: str) -> None:
        with self._lock:
            self._tripped[api_id] = {
                "api_id": api_id,
                "reason": str(reason)[:240],
                "tripped_at": _now_iso(),
            }
            st = self._stats.setdefault(
                api_id,
                {
                    "calls": 0,
                    "succeeded": 0,
                    "failed": 0,
                    "quota_tripped": 0,
                    "moderation_rejected": 0,
                    "cost_total": 0.0,
                    "last_error": "",
                    "last_called_at": "",
                },
            )
            st["quota_tripped"] += 1
            st["last_error"] = str(reason)[:240]

    def is_tripped(self, api_id: str) -> bool:
        with self._lock:
            return api_id in self._tripped

    def tripped_ids(self) -> set[str]:
        with self._lock:
            return set(self._tripped.keys())

    def get_episode_spend(self, episode_key: str) -> float:
        with self._lock:
            return float(self._episode_spend.get(episode_key) or 0.0)

    def get_api_spend_map(self) -> dict[str, float]:
        with self._lock:
            return dict(self._api_spend)

    def record_call(
        self,
        api_id: str,
        *,
        status: str,
        cost: float = 0.0,
        episode_key: str = "",
        error: str = "",
    ) -> None:
        with self._lock:
            st = self._stats.setdefault(
                api_id,
                {
                    "calls": 0,
                    "succeeded": 0,
                    "failed": 0,
                    "quota_tripped": 0,
                    "moderation_rejected": 0,
                    "cost_total": 0.0,
                    "last_error": "",
                    "last_called_at": "",
                },
            )
            st["calls"] += 1
            st["last_called_at"] = _now_iso()
            if status == STATUS_SUCCEEDED:
                st["succeeded"] += 1
            else:
                st["failed"] += 1
                if error:
                    st["last_error"] = str(error)[:240]
                if status == STATUS_MODERATION_REJECTED:
                    st["moderation_rejected"] += 1
            if cost > 0:
                st["cost_total"] = round(float(st["cost_total"]) + float(cost), 4)
                self._api_spend[api_id] = round(float(self._api_spend.get(api_id) or 0.0) + float(cost), 4)
                if episode_key:
                    self._episode_spend[episode_key] = round(
                        float(self._episode_spend.get(episode_key) or 0.0) + float(cost), 4
                    )

    def get_semaphore(self, api_id: str, max_concurrency: int) -> threading.Semaphore:
        limit = max(1, int(max_concurrency or 1))
        with self._lock:
            existing = self._semaphores.get(api_id)
            if existing is not None and existing[0] == limit:
                return existing[1]
            sem = threading.Semaphore(limit)
            self._semaphores[api_id] = (limit, sem)
            return sem

    def get_status_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "circuit_breakers": dict(self._tripped),
                "stats": {k: dict(v) for k, v in self._stats.items()},
                "episode_spend": dict(self._episode_spend),
                "api_spend": dict(self._api_spend),
            }


_GLOBAL_RUNTIME = VideoRoutingRuntime()


def get_routing_runtime() -> VideoRoutingRuntime:
    return _GLOBAL_RUNTIME


def _run_single_api_attempt(
    *,
    api_cfg: dict[str, Any],
    shot: dict[str, Any],
    dest_path: Path,
    audio: Path | None,
    seconds: float,
    lipsync_method: str,
    existing_task_id: str = "",
    persist_task_cb: Callable[[dict[str, Any]], None] | None = None,
    poll_interval_sec: float = 0.05,
    runtime: VideoRoutingRuntime | None = None,
    data_root: Path | None = None,
) -> dict[str, Any]:
    """Execute one API attempt with semaphore, anti-double-billing, polling, download & transcode."""
    rt = runtime or _GLOBAL_RUNTIME
    aid = str(api_cfg.get("id") or "")
    ptype = str(api_cfg.get("provider_type") or "generic_async")
    adapter = get_adapter(ptype)
    cfg_for_call = dict(api_cfg)
    if data_root is not None:
        cfg_for_call["_data_root"] = str(data_root)

    sem = rt.get_semaphore(aid, int(api_cfg.get("max_concurrency") or 2))
    timeout_sec = float(api_cfg.get("timeout_sec") or 600.0)
    remote_task_id = str(existing_task_id or "").strip()

    with sem:
        # Anti-double-billing: if remote_task_id already persisted for this API, query FIRST!
        if not remote_task_id:
            sub = adapter.submit(shot, cfg_for_call)
            if not sub.get("ok") or not sub.get("remote_task_id"):
                return {
                    "ok": False,
                    "status": str(sub.get("status") or STATUS_FAILED),
                    "remote_task_id": "",
                    "cost_actual": 0.0,
                    "error_message": str(sub.get("error_message") or "API submit failed"),
                }
            remote_task_id = str(sub["remote_task_id"]).strip()
            # Persist remote_task_id immediately before polling
            if persist_task_cb is not None:
                persist_task_cb(
                    {
                        "api_id": aid,
                        "model": str(api_cfg.get("model") or ""),
                        "remote_task_id": remote_task_id,
                    }
                )

        # Poll until terminal status or timeout
        deadline = time.monotonic() + timeout_sec
        q_res: dict[str, Any] = {}
        while True:
            q_res = adapter.query(remote_task_id, cfg_for_call)
            st = str(q_res.get("status") or STATUS_FAILED)
            if st == STATUS_SUCCEEDED:
                break
            if st in TERMINAL_FAILURE_STATUSES:
                return {
                    "ok": False,
                    "status": st,
                    "remote_task_id": remote_task_id,
                    "cost_actual": float(q_res.get("cost_actual") or 0.0),
                    "error_message": str(q_res.get("error_message") or f"API {st}"),
                }
            if time.monotonic() >= deadline:
                try:
                    adapter.cancel(remote_task_id, cfg_for_call)
                except Exception:
                    pass
                return {
                    "ok": False,
                    "status": STATUS_TIMEOUT,
                    "remote_task_id": remote_task_id,
                    "cost_actual": 0.0,
                    "error_message": f"API 轮询超时 ({timeout_sec:.0f}s)",
                }
            if st in {STATUS_QUEUED, STATUS_RUNNING}:
                if poll_interval_sec > 0:
                    time.sleep(poll_interval_sec)

        # Download & align transcode
        raw_dl = dest_path.with_suffix(".api_raw.mp4")
        adapter.download(q_res, str(raw_dl), cfg_for_call)
        audio_policy = "keep_api_audio" if lipsync_method == "api_native_audio" else "replace_with_tts"
        tc = transcode_api_clip(
            raw_dl,
            dest_path,
            width=1280,
            height=720,
            fps=24,
            seconds=seconds,
            audio=audio,
            audio_policy=audio_policy,
        )
        try:
            if raw_dl.exists() and raw_dl.resolve() != dest_path.resolve():
                raw_dl.unlink(missing_ok=True)
        except Exception:
            pass

        return {
            "ok": True,
            "status": STATUS_SUCCEEDED,
            "remote_task_id": remote_task_id,
            "cost_actual": float(q_res.get("cost_actual") or 0.0),
            "error_message": "",
            "transcode": tc,
        }


def execute_routed_render(
    *,
    path: Path,
    shot: dict[str, Any],
    image: Path | None,
    audio: Path | None,
    seconds: float,
    routing_cfg: dict[str, Any] | None,
    local_render_fn: Callable[[str], dict[str, Any]],
    episode_key: str = "",
    existing_render_meta: dict[str, Any] | None = None,
    persist_task_cb: Callable[[dict[str, Any]], None] | None = None,
    upgraded_from_local: bool = False,
    h3_runnable: bool | None = None,
    ltx_runnable: bool | None = None,
    runtime: VideoRoutingRuntime | None = None,
    poll_interval_sec: float = 0.05,
    data_root: Path | None = None,
) -> dict[str, Any]:
    """Full routed video render with fallback, circuit-breaker, budget, and anti-double-billing.

    Guarantees:
      - Local renders strictly serialized via _LOCAL_RENDER_LOCK.
      - API renders run concurrently up to each API's max_concurrency.
      - Quota exhaustion trips circuit breaker for the rest of this run.
      - Moderation rejection never blind-retries the same API.
      - Already-upgraded-from-local shots NEVER bounce back to local (anti-loop).
      - All-unavailable raises explicit failure, NEVER Ken Burns / Wan / SVD.
      - Always returns all 10 required render_meta fields.
    """
    rt = runtime or _GLOBAL_RUNTIME
    cfg = normalize_video_routing(routing_cfg, data_root=data_root)
    from app.video.camera import normalize_camera_fields
    sh = normalize_camera_fields(dict(shot or {}))
    if image is not None:
        sh.setdefault("first_frame_path", str(image))
    if audio is not None:
        sh.setdefault("audio_path", str(audio))
    sh.setdefault("target_sec", float(seconds))

    prev_meta = dict(existing_render_meta or {})
    fallback_chain: list[dict[str, Any]] = []
    excluded_apis: set[str] = set()
    is_upgraded = bool(upgraded_from_local)

    first_decision = route_video_shot(
        sh,
        cfg,
        h3_runnable=h3_runnable,
        ltx_runnable=ltx_runnable,
        tripped_api_ids=rt.tripped_ids(),
        excluded_api_ids=excluded_apis,
        episode_spend=rt.get_episode_spend(episode_key),
        api_spend=rt.get_api_spend_map(),
        upgraded_from_local=is_upgraded,
    )
    engine_requested = first_decision["engine"] or "none"
    comp_score = float((first_decision.get("complexity") or {}).get("complexity_score") or 0.0)

    decision = first_decision
    tried_local = bool(is_upgraded)

    while True:
        if not decision.get("ok") or decision.get("blocked"):
            return build_render_meta(
                {
                    "ok": False,
                    "error": decision.get("error") or "no_available_video_engine",
                    "error_message": decision.get("error_message") or "无可用视频引擎（禁止降级 Ken Burns）",
                    "provider": "none",
                    "video_engine": "",
                    "skipped_apis": decision.get("skipped_apis") or [],
                },
                engine_requested=engine_requested,
                engine_used="",
                api_id="",
                model="",
                route_reason=str(decision.get("route_reason") or "all_engines_unavailable"),
                complexity_score=comp_score,
                fallback_chain=fallback_chain,
                remote_task_id="",
                cost_actual=0.0,
                lipsync_method="none",
            )

        eng = decision["engine"]

        # ---- Local Execution Path (strictly serialized) ----
        if eng in (ENGINE_H3, ENGINE_LTX):
            tried_local = True
            with _LOCAL_RENDER_LOCK:
                local_meta = dict(local_render_fn(eng) or {})
            if local_meta.get("ok"):
                return build_render_meta(
                    local_meta,
                    engine_requested=engine_requested,
                    engine_used=eng,
                    api_id="",
                    model=str(local_meta.get("video_engine") or eng),
                    route_reason=str(decision.get("route_reason") or "local"),
                    complexity_score=comp_score,
                    fallback_chain=fallback_chain,
                    remote_task_id="",
                    cost_actual=0.0,
                    lipsync_method=str(decision.get("lipsync_method") or "none"),
                    camera_requested=str(decision.get("camera_requested") or ""),
                    camera_used=str(decision.get("camera_used") or ""),
                    camera_mode=str(decision.get("camera_mode") or "static"),
                    camera_degraded=bool(decision.get("camera_degraded", False)),
                    camera_degrade_strategy=str(decision.get("camera_degrade_strategy") or ""),
                    h3_steps=decision.get("h3_steps"),
                    step_tier=str(decision.get("step_tier") or ""),
                )

            # Local failed -> classify and optionally upgrade to API
            cls = classify_local_failure(local_meta)
            fallback_chain.append(
                {
                    "engine": eng,
                    "api_id": "",
                    "status": "failed",
                    "failure_kind": cls["kind"],
                    "reason": cls["reason"],
                }
            )
            if cfg.get("allow_local_fail_upgrade_api", True):
                is_upgraded = True
                decision = route_video_shot(
                    sh,
                    cfg,
                    h3_runnable=False if eng == ENGINE_H3 else h3_runnable,
                    ltx_runnable=False if eng == ENGINE_LTX else ltx_runnable,
                    tripped_api_ids=rt.tripped_ids(),
                    excluded_api_ids=excluded_apis,
                    episode_spend=rt.get_episode_spend(episode_key),
                    api_spend=rt.get_api_spend_map(),
                    upgraded_from_local=True,
                )
                continue

            return build_render_meta(
                local_meta,
                engine_requested=engine_requested,
                engine_used=eng,
                api_id="",
                model=eng,
                route_reason=str(decision.get("route_reason") or "local_failed"),
                complexity_score=comp_score,
                fallback_chain=fallback_chain,
                remote_task_id="",
                cost_actual=0.0,
                lipsync_method="none",
            )

        # ---- External API Execution Path ----
        if eng == ENGINE_API:
            api_cfg = decision["api_config"]
            aid = str(api_cfg["id"])
            model_name = str(api_cfg.get("model") or "")
            lip_method = str(decision.get("lipsync_method") or "none")

            # Resume existing remote_task_id if it belongs to this same api_id (anti-double-billing)
            reuse_tid = ""
            if str(prev_meta.get("api_id") or "") == aid and str(prev_meta.get("remote_task_id") or "").strip():
                reuse_tid = str(prev_meta["remote_task_id"]).strip()

            res = _run_single_api_attempt(
                api_cfg=api_cfg,
                shot=sh,
                dest_path=path,
                audio=audio,
                seconds=seconds,
                lipsync_method=lip_method,
                existing_task_id=reuse_tid,
                persist_task_cb=persist_task_cb,
                poll_interval_sec=poll_interval_sec,
                runtime=rt,
                data_root=data_root,
            )

            st = str(res.get("status") or STATUS_FAILED)
            cost_actual = float(res.get("cost_actual") or 0.0)
            rt.record_call(
                aid,
                status=st,
                cost=cost_actual,
                episode_key=episode_key,
                error=str(res.get("error_message") or ""),
            )

            if res.get("ok"):
                return build_render_meta(
                    {
                        "ok": True,
                        "provider": f"api:{api_cfg.get('provider_type')}",
                        "video_engine": f"api:{aid}",
                        "path": str(path),
                        "seconds": seconds,
                        "transcode": res.get("transcode") or {},
                    },
                    engine_requested=engine_requested,
                    engine_used=ENGINE_API,
                    api_id=aid,
                    model=model_name,
                    route_reason=str(decision.get("route_reason") or "api"),
                    complexity_score=comp_score,
                    fallback_chain=fallback_chain,
                    remote_task_id=str(res.get("remote_task_id") or ""),
                    cost_actual=cost_actual,
                    lipsync_method=lip_method,
                    camera_requested=str(decision.get("camera_requested") or ""),
                    camera_used=str(decision.get("camera_used") or ""),
                    camera_mode=str(decision.get("camera_mode") or "static"),
                    camera_degraded=bool(decision.get("camera_degraded", False)),
                    camera_degrade_strategy=str(decision.get("camera_degrade_strategy") or ""),
                    h3_steps=None,
                    step_tier="api",
                )

            # API failed: record in fallback_chain & never blind-retry same API
            excluded_apis.add(aid)
            if st == STATUS_QUOTA_EXHAUSTED:
                rt.trip_api(aid, str(res.get("error_message") or "quota_exhausted"))

            fallback_chain.append(
                {
                    "engine": ENGINE_API,
                    "api_id": aid,
                    "model": model_name,
                    "status": st,
                    "remote_task_id": str(res.get("remote_task_id") or ""),
                    "reason": str(res.get("error_message") or st),
                }
            )

            # Try next eligible API first
            next_api_decision = route_video_shot(
                sh,
                cfg,
                h3_runnable=h3_runnable,
                ltx_runnable=ltx_runnable,
                tripped_api_ids=rt.tripped_ids(),
                excluded_api_ids=excluded_apis,
                episode_spend=rt.get_episode_spend(episode_key),
                api_spend=rt.get_api_spend_map(),
                upgraded_from_local=True,  # check remaining APIs first
            )
            if next_api_decision.get("ok") and next_api_decision.get("engine") == ENGINE_API:
                next_api_decision["route_reason"] = f"api_fail_switch_next({st})"
                decision = next_api_decision
                continue

            # All APIs exhausted!
            # Anti-loop: if shot was already upgraded from local (or already tried local), DO NOT bounce back!
            if is_upgraded or tried_local:
                return build_render_meta(
                    {
                        "ok": False,
                        "error": "api_upgrade_all_failed",
                        "error_message": (
                            f"本地失败升级 API 后，所有可用 API 均失败（最后错误: {st}），"
                            "已禁止弹回本地死循环与 Ken Burns 降级"
                        ),
                        "provider": "none",
                        "video_engine": "",
                    },
                    engine_requested=engine_requested,
                    engine_used="",
                    api_id=aid,
                    model=model_name,
                    route_reason="upgraded_from_local_all_apis_failed",
                    complexity_score=comp_score,
                    fallback_chain=fallback_chain,
                    remote_task_id=str(res.get("remote_task_id") or ""),
                    cost_actual=cost_actual,
                    lipsync_method="none",
                )

            # Otherwise, if fallback to local is allowed and local is enabled, try local
            if cfg.get("allow_api_fail_fallback_local", True) and cfg.get("local_enabled", True):
                local_fb = route_video_shot(
                    sh,
                    {**cfg, "video_apis": []},
                    h3_runnable=h3_runnable,
                    ltx_runnable=ltx_runnable,
                    tripped_api_ids=rt.tripped_ids(),
                    excluded_api_ids=excluded_apis,
                    episode_spend=rt.get_episode_spend(episode_key),
                    api_spend=rt.get_api_spend_map(),
                    upgraded_from_local=False,
                )
                if local_fb.get("ok") and local_fb.get("engine") in (ENGINE_H3, ENGINE_LTX):
                    local_fb["route_reason"] = f"api_fail_fallback_local({st})"
                    decision = local_fb
                    continue

            return build_render_meta(
                {
                    "ok": False,
                    "error": "no_available_video_engine",
                    "error_message": (
                        f"所有可用视频 API 均失败（最后错误: {st}），且未开启或不可回退本地引擎（严禁降级 Ken Burns）"
                    ),
                    "provider": "none",
                    "video_engine": "",
                },
                engine_requested=engine_requested,
                engine_used="",
                api_id=aid,
                model=model_name,
                route_reason="all_apis_failed_no_local_fallback",
                complexity_score=comp_score,
                fallback_chain=fallback_chain,
                remote_task_id=str(res.get("remote_task_id") or ""),
                cost_actual=cost_actual,
                lipsync_method="none",
            )

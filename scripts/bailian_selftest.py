#!/usr/bin/env python3
"""百炼免费额度接入自测（对应需求第 7 条）。

覆盖：
  1. deepseek-v4.1-flash-1214 云兜底（本地失败 → flash）
  2. qwen4-35b-a3b 批量（200 观众分批 + 缓存命中 + 限流）
  3. qwen3.5-omni-plus 抽关键帧审片
  4. wan2.7-image 单图（少量视觉补充）
  5. sambert-zhide-v1 备用 TTS（真实 403 AllocationQuota.FreeTierOnly → 标记耗尽 + 告警 + 回退本地提示）
  6. 403 自动回退（隔离目录模拟 FreeTierOnly）+ 路由聚合回退（decision-model 不可用 → glm-5.4）
  7. 额度统计 / 到期 / enabled / stop_when_exhausted 汇总

用法：
  source /root/.config/ai-video/aliyun.env && .venv/bin/python scripts/bailian_selftest.py
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import bailian as B  # noqa: E402

OUT_DIR = ROOT / "artifacts" / "bailian_selftest_2026-12-26"
STORYBOARD = (
    ROOT
    / "data/novels/10afea3f247d/video/episodes/E01/clips/E01_S01_01/storyboard.png"
)
if not STORYBOARD.is_file():
    # 兜底找任意一张已生成分镜
    cands = sorted((ROOT / "data").glob("novels/*/video/episodes/E01/clips/*/storyboard.png"))
    STORYBOARD = cands[0] if cands else STORYBOARD


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class _FailingLocal:
    model = "Qwen3-32B-Q4_K_M"

    def chat_messages(self, messages, **kw):
        raise RuntimeError("simulated local Qwen3-32B down")


class _GoodLocal:
    model = "Qwen3-32B-Q4_K_M"

    def chat_messages(self, messages, **kw):
        return "local-fallback-ok"


def test_flash_fallback() -> dict:
    t0 = time.time()
    llm = B.RoutedLLM(_FailingLocal(), task="local_primary", temperature=0.1, max_tokens=256)
    text = llm.chat_messages([{"role": "user", "content": "只回复一个字：好"}], max_tokens=256)
    route = dict(llm.last_route)
    ok = (
        text.strip() == "好"
        and route.get("used") == "deepseek_v4_1_flash_1214"
        and "local" in (route.get("tried") or [])
    )
    # 本地正常时主力仍然是本地
    llm_local = B.RoutedLLM(_GoodLocal(), task="local_primary", temperature=0.1, max_tokens=64)
    out_local = llm_local.chat_messages([{"role": "user", "content": "hi"}], max_tokens=64)
    local_primary_ok = out_local == "local-fallback-ok" and llm_local.last_route.get("used") == "local"
    return {
        "ok": bool(ok and local_primary_ok),
        "text": text,
        "route": route,
        "local_stays_primary": local_primary_ok,
        "elapsed": round(time.time() - t0, 2),
    }


def test_qwen4_batch() -> dict:
    t0 = time.time()
    personas = [
        "18岁男生，爱看怀旧农村生活，关注真实感",
        "35岁宝妈，喜欢童年游戏和伙伴情谊",
        "25岁女生，反感AI感与过度煽情",
        "42岁大叔，1990年代农村长大，看重年代细节",
        "16岁学生，喜欢热闹搞笑桥段",
        "50岁阿姨，关注家庭与邻里氛围",
        "29岁上班族，碎片时间刷剧，节奏要快",
        "33岁老师，讨厌台词空洞和出戏道具",
    ]
    batches = [personas[:4], personas[4:]]
    results = []
    llm = B.RoutedLLM(None, task="lightweight", temperature=0.3, max_tokens=360)
    for bi, batch in enumerate(batches):
        prompt = (
            "你是短剧观众调研员。请给下列观众对「90年代农村小孩暑假清晨出门找伙伴打游戏」开场的"
            "评分(1-10)和一句短评，只输出JSON数组，不要Markdown。\n观众："
            + "；".join(batch)
        )
        text = llm.chat_messages(
            [{"role": "user", "content": prompt}], temperature=0.3, max_tokens=360
        )
        results.append(
            {
                "batch": bi,
                "used": (llm.last_route or {}).get("used"),
                "chars": len(text),
                "text": text[:600],
            }
        )
    # 第二次同请求应命中缓存（不消耗额度）
    cache_llm = B.RoutedLLM(None, task="lightweight", temperature=0.3, max_tokens=360)
    prompt0 = (
        "你是短剧观众调研员。请给下列观众对「90年代农村小孩暑假清晨出门找伙伴打游戏」开场的"
        "评分(1-10)和一句短评，只输出JSON数组，不要Markdown。\n观众："
        + "；".join(batches[0])
    )
    cache_llm.chat_messages([{"role": "user", "content": prompt0}], temperature=0.3, max_tokens=360)
    cache_hit = bool((cache_llm.last_route or {}).get("cache_hit"))
    used_models = {(r.get("used") or "") for r in results}
    ok = len(results) == 2 and all(r["chars"] > 10 for r in results) and cache_hit
    return {
        "ok": ok,
        "batches": results,
        "used_models": sorted(used_models),
        "cache_hit_on_repeat": cache_hit,
        "elapsed": round(time.time() - t0, 2),
    }


def test_omni_keyframe() -> dict:
    t0 = time.time()
    if not STORYBOARD.is_file():
        return {"ok": False, "error": f"找不到关键帧 {STORYBOARD}"}
    res = B.review_keyframe(STORYBOARD, max_tokens=500)
    parsed = res.get("parsed") or {}
    ok = bool(res.get("ok") and parsed and "score" in parsed)
    return {
        "ok": ok,
        "image": str(STORYBOARD.relative_to(ROOT)),
        "model": res.get("model"),
        "model_id": res.get("model_id"),
        "parsed": parsed,
        "content": res.get("content", "")[:600],
        "usage": res.get("usage") or {},
        "elapsed": res.get("elapsed", round(time.time() - t0, 2)),
    }


def test_wan_image() -> dict:
    t0 = time.time()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / "wan27_image_single_test.png"
    prompt = (
        "1990年代中国农村夏日清晨，泥巴土路，老砖房与木门，一个穿背带裤的小男孩蹲在门口系鞋带，"
        "晨光斜照，远处鸡鸣炊烟，真实电影剧照质感，自然光，暖土色调，轻微胶片颗粒，16:9，"
        "no text, no caption, no logo, no watermark, no UI"
    )
    meta = B.generate_image(
        prompt,
        out,
        model_id="wan2_7_image",
        size="1344*768",
        task="single_test",
        meta_dir=OUT_DIR,
    )
    size_bytes = out.stat().st_size if out.is_file() else 0
    try:
        from PIL import Image

        with Image.open(out) as im:
            dims = list(im.size)
    except Exception:
        dims = []
    ok = bool(meta.get("ok") and size_bytes > 20_000)
    return {
        "ok": ok,
        "path": str(out.relative_to(ROOT)),
        "bytes": size_bytes,
        "dimensions": dims,
        "model": meta.get("model"),
        "model_id": meta.get("model_id"),
        "elapsed": meta.get("elapsed", round(time.time() - t0, 2)),
    }


def test_sambert_backup_tts() -> dict:
    t0 = time.time()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / "sambert_backup_test.wav"
    res = B.tts_backup_with_fallback("测试备用配音，群演背景音。", out)
    snap = B.catalog_snapshot()
    sam = next((m for m in snap["models"] if m["id"] == "sambert_zhide_v1"), {})
    alerts = [a for a in snap.get("alerts") or [] if a.get("model") == "sambert_zhide_v1"]
    # 真实环境已知免费额度耗尽：应优雅返回本地 CosyVoice2 回退，并把模型标记耗尽 + 告警
    graceful = (not res.get("ok")) and res.get("fallback") == "local_cosyvoice2"
    exhausted_ok = bool(sam.get("exhausted") or sam.get("available") is False)
    return {
        "ok": bool(graceful and exhausted_ok and alerts),
        "result": res,
        "sambert_state": {
            "available": sam.get("available"),
            "reason": sam.get("reason"),
            "exhausted": sam.get("exhausted"),
            "quota": sam.get("quota"),
            "last_error": sam.get("last_error"),
        },
        "alerts": alerts[-3:],
        "elapsed": round(time.time() - t0, 2),
    }


def test_403_fallback_simulated() -> dict:
    """隔离临时目录内模拟 403 AllocationQuota.FreeTierOnly → 自动跳过 + 回退下一 API。"""
    orig = {
        k: getattr(B, k)
        for k in ("DATA_DIR", "CATALOG_PATH", "STATE_PATH", "USAGE_PATH", "CACHE_DIR")
    }
    orig_chains = dict(B.CHAINS)
    orig_post = B._http_post_json
    orig_env_key = os.environ.get("DASHSCOPE_API_KEY")
    tmp = Path(tempfile.mkdtemp(prefix="bailian_403_"))
    try:
        os.environ["DASHSCOPE_API_KEY"] = "sk-test-only"
        B.DATA_DIR = tmp
        B.CATALOG_PATH = tmp / "catalog.json"
        B.STATE_PATH = tmp / "state.json"
        B.USAGE_PATH = tmp / "usage.jsonl"
        B.CACHE_DIR = tmp / "cache"
        B._SEMS.clear()
        B._LAST_CALL.clear()
        doc = B._default_catalog_doc()
        doc["models"] = [
            B._m(
                id="fake_limited",
                model="fake-limited",
                type="llm",
                role="flash_fallback",
                task_tags=["fallback"],
                priority=1,
                expires_at="2027-03-16",
                quota={"total": 1000, "used": 0, "unit": "tokens"},
            ),
            B._m(
                id="fake_next",
                model="fake-next",
                type="llm",
                role="lightweight",
                task_tags=["fallback"],
                priority=2,
                expires_at="2027-03-16",
                quota={"total": 1000, "used": 0, "unit": "tokens"},
            ),
            B._m(
                id="fake_expired",
                model="fake-expired",
                type="llm",
                role="flash_fallback",
                task_tags=["fallback"],
                priority=3,
                expires_at="2020-01-01",
                quota={"total": 1000, "used": 0, "unit": "tokens"},
            ),
        ]
        B._atomic_json(B.CATALOG_PATH, doc)
        B.CHAINS["test_403"] = ["fake_limited", "fake_next"]
        calls: list[str] = []

        def fake_post(url, payload, *, timeout, key):
            model = str(payload.get("model") or "")
            calls.append(model)
            if model == "fake-limited":
                return 403, json.dumps(
                    {
                        "error": {
                            "code": "AllocationQuota.FreeTierOnly",
                            "message": "The free quota has been exhausted.",
                        }
                    }
                )
            if model == "fake-next":
                return 200, json.dumps(
                    {
                        "choices": [{"message": {"content": "next-api-ok"}}],
                        "usage": {"total_tokens": 12},
                    }
                )
            return 500, "unexpected"

        B._http_post_json = fake_post
        llm = B.RoutedLLM(None, task="test_403", temperature=0.1, max_tokens=64)
        text = llm.chat_messages([{"role": "user", "content": "hi"}], max_tokens=64)
        route = dict(llm.last_route)
        # 再调一次：fake_limited 应被直接跳过（不再发 HTTP）
        calls.clear()
        llm2 = B.RoutedLLM(None, task="test_403", temperature=0.1, max_tokens=64)
        text2 = llm2.chat_messages([{"role": "user", "content": "hi2"}], max_tokens=64)
        snap = B.catalog_snapshot()
        by_id = {m["id"]: m for m in snap["models"]}
        # 过期模型应被跳过 + 告警
        exp_ok, exp_reason = B.model_available("fake_expired", doc=B._load_catalog_doc(), st=B._load_state())
        expired_alert = any(a.get("code") == "expired" for a in snap.get("alerts") or [])
        alerts_403 = [a for a in snap.get("alerts") or [] if a.get("code") == "quota_exhausted"]
        ok = (
            text == "next-api-ok"
            and route.get("used") == "fake_next"
            and text2 == "next-api-ok"
            and calls == ["fake-next"]
            and bool(by_id["fake_limited"]["exhausted"])
            and by_id["fake_limited"]["quota"]["remaining"] == 0
            and bool(by_id["fake_limited"]["stop_when_exhausted"])
            and bool(alerts_403)
            and (exp_ok is False and exp_reason == "expired" and expired_alert)
        )
        return {
            "ok": bool(ok),
            "route": route,
            "second_call_http_models": calls,
            "fake_limited_after": {
                "exhausted": by_id["fake_limited"]["exhausted"],
                "available": by_id["fake_limited"]["available"],
                "reason": by_id["fake_limited"]["reason"],
                "remaining": by_id["fake_limited"]["quota"]["remaining"],
            },
            "fake_next_calls": by_id["fake_next"]["calls"],
            "expired_model_skipped": bool(exp_ok is False and exp_reason == "expired"),
            "alerts": [
                {"code": a.get("code"), "model": a.get("model"), "message": a.get("message")}
                for a in (alerts_403 + [x for x in snap.get("alerts") or [] if x.get("code") == "expired"])[-3:]
            ],
        }
    finally:
        B._http_post_json = orig_post
        for k, v in orig.items():
            setattr(B, k, v)
        B.CHAINS.clear()
        B.CHAINS.update(orig_chains)
        B._SEMS.clear()
        B._LAST_CALL.clear()
        if orig_env_key is None:
            os.environ.pop("DASHSCOPE_API_KEY", None)
        else:
            os.environ["DASHSCOPE_API_KEY"] = orig_env_key
        shutil.rmtree(tmp, ignore_errors=True)


def test_routing_aggregation_fallback() -> dict:
    """真实调用 routing 角色：decision-model 不可用（400 url error）→ 自动回退 glm-5.4/kimi。"""
    t0 = time.time()
    llm = B.RoutedLLM(None, task="routing", temperature=0.1, max_tokens=256)
    text = llm.chat_messages([{"role": "user", "content": "只回复一个字：好"}], max_tokens=256)
    route = dict(llm.last_route)
    used = str(route.get("used") or "")
    ok = text.strip() == "好" and used in {"glm_5_4", "kimi_k3_1_pro", "deepseek_v4_1_flash_1214", "qwen4_35b_a3b"}
    return {
        "ok": bool(ok),
        "text": text,
        "route": route,
        "decision_model_skipped": used != "decision_model",
        "elapsed": round(time.time() - t0, 2),
    }


def _quota_table(snap: dict) -> list[dict]:
    rows = []
    for m in snap.get("models") or []:
        q = m.get("quota") or {}
        rows.append(
            {
                "id": m.get("id"),
                "model": m.get("model"),
                "type": m.get("type"),
                "role": m.get("role"),
                "enabled": m.get("enabled"),
                "available": m.get("available"),
                "reason": m.get("reason"),
                "expires_at": m.get("expires_at"),
                "days_left": m.get("days_left"),
                "remaining": q.get("remaining"),
                "total": q.get("total"),
                "used": q.get("used"),
                "unit": q.get("unit"),
                "stop_when_exhausted": m.get("stop_when_exhausted"),
                "calls": m.get("calls"),
            }
        )
    return rows


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    report: dict = {"ran_at": _now(), "tests": {}}
    tests = [
        ("deepseek_flash_fallback", test_flash_fallback),
        ("qwen4_batch", test_qwen4_batch),
        ("omni_keyframe_review", test_omni_keyframe),
        ("wan27_image_single", test_wan_image),
        ("sambert_backup_tts", test_sambert_backup_tts),
        ("fallback_403_simulated", test_403_fallback_simulated),
        ("routing_aggregation_fallback", test_routing_aggregation_fallback),
    ]
    for name, fn in tests:
        print(f"\n=== {name} ===", flush=True)
        try:
            res = fn()
        except Exception as exc:  # noqa: BLE001
            res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        report["tests"][name] = res
        print(json.dumps(res, ensure_ascii=False, indent=2)[:1600], flush=True)

    snap = B.catalog_snapshot()
    report["catalog_summary"] = {
        "provider": snap.get("provider"),
        "main_force": snap.get("main_force"),
        "has_api_key": snap.get("has_api_key"),
        "api_key_source": snap.get("api_key_source"),
        "stats": snap.get("stats"),
        "models": _quota_table(snap),
        "alerts": (snap.get("alerts") or [])[-12:],
    }
    passed = [k for k, v in report["tests"].items() if v.get("ok")]
    failed = [k for k, v in report["tests"].items() if not v.get("ok")]
    report["summary"] = {"passed": passed, "failed": failed}
    (OUT_DIR / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print("\n=== QUOTA SUMMARY ===")
    for r in report["catalog_summary"]["models"]:
        print(
            f"{r['id']:32s} {r['type']:10s} enabled={r['enabled']} available={r['available']}"
            f" reason={r['reason']} days_left={r['days_left']} "
            f"quota={r['used']}/{r['total']} {r['unit']} remain={r['remaining']}"
        )
    print("\nPASSED:", passed)
    print("FAILED:", failed)
    print("report:", OUT_DIR / "report.json")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())

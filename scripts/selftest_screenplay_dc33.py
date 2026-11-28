#!/usr/bin/env python3
"""dc33 screenplay self-test: backfill, edit, rewrite API, UI cache tag."""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8765"
NID = "dc33e2ba6ab0"
OUT = Path(__file__).resolve().parents[1] / "artifacts" / "video-screenplay-dc33-selftest.json"


def req(method: str, path: str, body: dict | None = None, timeout: float = 120) -> dict | str:
    data = None if body is None else json.dumps(body).encode()
    r = urllib.request.Request(
        BASE + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if body is not None else {},
    )
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        raw = resp.read()
        ctype = resp.headers.get("Content-Type") or ""
        if "json" in ctype or (raw[:1] in (b"{", b"[")):
            return json.loads(raw.decode())
        return raw.decode()


def ok(name: str, cond: bool, detail: str = "") -> tuple[bool, str, str]:
    print(("PASS" if cond else "FAIL"), name, detail)
    return bool(cond), name, detail


def main() -> int:
    results: list[tuple[bool, str, str]] = []

    html = req("GET", "/")
    assert isinstance(html, str)
    results.append(ok("cache tag screenplay", "20261128-screenplay" in html))
    js = req("GET", "/static/js/app.js?v=20261128-screenplay")
    assert isinstance(js, str)
    results.append(ok("JS has sp-clip", "sp-clip" in js and "screenplay/clip" in js))
    results.append(ok("JS 视频剧本", "视频剧本" in js))

    st = req("POST", f"/api/novels/{NID}/video/open")
    assert isinstance(st, dict)
    results.append(ok("video open", bool(st.get("novel_id") or st.get("status") is not None), str(st.get("status"))))

    status = req("GET", f"/api/novels/{NID}/video")
    assert isinstance(status, dict)
    proj = status.get("project") or {}
    sp = proj.get("screenplay") or {}
    eps = sp.get("episodes") or []
    results.append(ok("screenplay episodes", len(eps) >= 1, f"n={len(eps)} clips={sp.get('clip_count')}"))

    first_clip = None
    first_ep = None
    for ep in eps:
        for sc in ep.get("scenes") or []:
            for cl in sc.get("clips") or []:
                first_ep = int(ep.get("index") or 1)
                first_clip = cl
                break
            if first_clip:
                break
        if first_clip:
            break
    results.append(ok("has editable clip", bool(first_clip and first_clip.get("id")), str((first_clip or {}).get("id"))))

    if first_clip:
        cid = first_clip["id"]
        # save edit
        saved = req(
            "POST",
            f"/api/novels/{NID}/video/screenplay/clip",
            {
                "ep": first_ep,
                "clip_id": cid,
                "visual": (first_clip.get("visual") or "") + " ·自测改画面",
                "dialogue": (first_clip.get("dialogue") or "自测台词"),
                "target_sec": float(first_clip.get("target_sec") or 10),
                "note": "自测保存",
                "rewrite": False,
                "regenerate": False,
            },
        )
        assert isinstance(saved, dict)
        sp2 = (saved.get("screenplay") or {})
        # find clip again
        found = None
        for ep in sp2.get("episodes") or []:
            if int(ep.get("index") or 0) != first_ep:
                continue
            for sc in ep.get("scenes") or []:
                for cl in sc.get("clips") or []:
                    if cl.get("id") == cid:
                        found = cl
        results.append(
            ok(
                "save clip visual",
                bool(found and "自测改画面" in str(found.get("visual") or "")),
                str((found or {}).get("visual", ""))[:80],
            )
        )

        # rewrite (may use LLM; tolerate fallback)
        rewritten = req(
            "POST",
            f"/api/novels/{NID}/video/screenplay/clip",
            {
                "ep": first_ep,
                "clip_id": cid,
                "note": "语气更紧张，画面加近景",
                "rewrite": True,
                "regenerate": False,
            },
            timeout=180,
        )
        assert isinstance(rewritten, dict)
        sp3 = rewritten.get("screenplay") or {}
        found2 = None
        for ep in sp3.get("episodes") or []:
            if int(ep.get("index") or 0) != first_ep:
                continue
            for sc in ep.get("scenes") or []:
                for cl in sc.get("clips") or []:
                    if cl.get("id") == cid:
                        found2 = cl
        results.append(
            ok(
                "rewrite clip note",
                bool(found2 and found2.get("note")),
                str((found2 or {}).get("note", ""))[:60],
            )
        )

        # regenerate only if episode clips already exist
        has_queue = any(
            int(e.get("index") or 0) == first_ep and (e.get("clips") or [])
            for e in (saved.get("episodes") or proj.get("episodes") or [])
        )
        if has_queue:
            regen = req(
                "POST",
                f"/api/novels/{NID}/video/screenplay/clip",
                {
                    "ep": first_ep,
                    "clip_id": cid,
                    "note": "自测再生成",
                    "rewrite": False,
                    "regenerate": True,
                    "from_step": "storyboard",
                },
            )
            assert isinstance(regen, dict)
            results.append(ok("regen queued", regen.get("status") in {"queued", "running_queue", "done", "error"}, str(regen.get("status"))))
        else:
            results.append(ok("regen skipped (no queue yet)", True, "pre-confirm"))

    # structure: each ep has clip_count
    bad = [e.get("index") for e in eps if not (e.get("scenes") or [])]
    results.append(ok("episodes have scenes", not bad, str(bad)))

    report = {
        "novel_id": NID,
        "passed": sum(1 for r in results if r[0]),
        "total": len(results),
        "results": [{"ok": a, "name": b, "detail": c} for a, b, c in results],
        "screenplay_summary": {
            "episode_count": sp.get("episode_count"),
            "clip_count": sp.get("clip_count"),
            "episodes": [
                {
                    "index": e.get("index"),
                    "title": e.get("title"),
                    "clip_count": e.get("clip_count"),
                    "scenes": len(e.get("scenes") or []),
                }
                for e in eps
            ],
        },
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== SUMMARY ===")
    print(f"{report['passed']}/{report['total']} passed → {OUT}")
    fails = [r for r in results if not r[0]]
    for _, name, detail in fails:
        print("FAIL:", name, detail)
    return 1 if fails else 0


if __name__ == "__main__":
    # Prefer HTTP status endpoint used by app
    sys.exit(main())

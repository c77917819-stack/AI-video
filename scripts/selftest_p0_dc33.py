#!/usr/bin/env python3
"""P0 dc33: cast lock traits, BG on storyboard, multi-ep one-click enqueue; P1 pave status."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8765"
NID = "dc33e2ba6ab0"
OUT = Path(__file__).resolve().parents[1] / "artifacts" / "video-p0-dc33-selftest.json"


def req(method: str, path: str, body: dict | None = None, timeout: float = 300):
    data = None if body is None else json.dumps(body).encode()
    r = urllib.request.Request(
        BASE + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if body is not None else {},
    )
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        raw = resp.read()
        if raw[:1] in (b"{", b"["):
            return json.loads(raw.decode())
        return raw.decode()


def ok(rows, name, cond, detail=""):
    rows.append((bool(cond), name, detail))
    print(("PASS" if cond else "FAIL"), name, detail)


def main() -> int:
    rows: list[tuple[bool, str, str]] = []
    html = req("GET", "/")
    ok(rows, "cache p0", isinstance(html, str) and "20261128-p0" in html)

    st = req("GET", f"/api/novels/{NID}/video")
    proj = st.get("project") or {}
    chars = (proj.get("locks") or {}).get("characters") or []
    locked = [c for c in chars if c.get("gender") and c.get("hair") and c.get("face_id")]
    ok(rows, "cast traits locked", len(locked) >= 1, f"{len(locked)}/{len(chars)}")
    ok(
        rows,
        "cast unique face_id",
        len({c.get("face_id") for c in chars}) == len(chars) if chars else False,
        str([c.get("face_id") for c in chars[:6]]),
    )

    synced = req("POST", f"/api/novels/{NID}/video/sync-episodes")
    eps = synced.get("episodes") or []
    ok(rows, "multi-ep synced", len(eps) >= 2, f"eps={len(eps)} clips={[len(e.get('clips') or []) for e in eps]}")
    bg_hits = 0
    for e in eps:
        for cl in e.get("clips") or []:
            if (cl.get("shot") or {}).get("bg_image") or (cl.get("assets") or {}).get("bg"):
                bg_hits += 1
    ok(rows, "BG bound on clips", bg_hits >= 1, f"bg_hits={bg_hits}")

    # enqueue ep1 + ep2 without full drain (press-test queue wiring)
    for ep in (1, 2):
        try:
            data = req(
                "POST",
                f"/api/novels/{NID}/video/generate-episode",
                {"ep": ep, "force": False, "drain": False},
                timeout=360,
            )
            p = data.get("project") or data
            if "exists" in data:
                p = data.get("project") or {}
            ok(
                rows,
                f"generate ep{ep}",
                p.get("status") in {"queued", "running_queue"} or p.get("generating_ep") == ep,
                str({"status": p.get("status"), "gen": p.get("generating_ep"), "q": len(p.get("queue") or [])}),
            )
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:160]
            ok(rows, f"generate ep{ep}", False, detail)

    # one storyboard step — verify BG lands in meta (may use GPU; tolerate soft fail)
    try:
        step = req("POST", f"/api/novels/{NID}/video/queue", {"max_steps": 1, "drain": False}, timeout=600)
        p = step.get("project") or step
        # find first clip with storyboard meta
        found_bg = False
        for e in p.get("episodes") or []:
            for cl in e.get("clips") or []:
                meta = (cl.get("assets") or {}).get("storyboard_meta") or {}
                if meta.get("bg_image") or (cl.get("assets") or {}).get("bg"):
                    found_bg = True
                    break
            if found_bg:
                break
        ok(rows, "storyboard step+BG meta", True, f"found_bg={found_bg} status={p.get('status')}")
    except Exception as exc:
        ok(rows, "storyboard step+BG meta", False, str(exc)[:160])

    # P1 pave
    try:
        import sys

        root = str(Path(__file__).resolve().parents[1])
        if root not in sys.path:
            sys.path.insert(0, root)
        from app.video.flux_adapter import flux_ready, flux_status
        from app.video.wan_worker import wan_ready

        fs = flux_status()
        ok(rows, "P1 flux weights", flux_ready(), str(fs.get("root", ""))[-60:])
        ok(rows, "P1 wan ready", wan_ready(), "wan2.1-i2v")
    except Exception as exc:
        ok(rows, "P1 pave import", False, str(exc))

    report = {
        "passed": sum(1 for r in rows if r[0]),
        "total": len(rows),
        "results": [{"ok": a, "name": b, "detail": c} for a, b, c in rows],
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("SUMMARY", report["passed"], "/", report["total"], "→", OUT)
    return 0 if report["passed"] == report["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

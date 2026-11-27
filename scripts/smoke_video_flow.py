#!/usr/bin/env python3
"""冒烟：按 video-flow-steps 跑一集（placeholder 加速，验证流程接线）。"""
from __future__ import annotations

import json
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

STEPS = [
    "1_open",
    "2_confirm",
    "3_creative",
    "4_director_scenes",
    "5_locks_voice",
    "6_aesthetic",
    "7_camera",
    "8_queue_clip_loop",
    "9_assemble_episode",
    "10_export",
]


def main() -> int:
    from app.store import Store
    from app.video import crew as crew_mod
    from app.video.pipeline import VideoPipeline, CLIP_STEPS
    from app.video.project import save_project, load_project

    report: dict = {"steps": {}, "ok": True, "errors": []}

    def mark(key: str, passed: bool, detail: str = "") -> None:
        report["steps"][key] = {"pass": passed, "detail": detail}
        if not passed:
            report["ok"] = False
            report["errors"].append(f"{key}: {detail}")

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        store = Store(root)
        novel = store.create_novel(
            {
                "topic": "雨夜对峙",
                "genre": "都市",
                "format": "short_story",
                "title": "雨夜钩子",
            }
        )
        novel["chapters"] = [
            {
                "number": 1,
                "title": "终章",
                "status": "committed",
                "text": "林澈在雨夜与苏婉对峙，揭开旧案真相，最终选择放过彼此。" * 6,
                "outline": {"beats": ["对峙", "揭秘", "收束"]},
            }
        ]
        novel["memory"] = {
            "characters": [
                {"name": "林澈", "role": "男主", "appearance": "清瘦短发"},
                {"name": "苏婉", "role": "女主", "appearance": "长发冷静"},
            ]
        }
        store.save_novel(novel)
        pipe = VideoPipeline(store, llm_factory=lambda role: None)

        # 1 open
        try:
            proj = pipe.create_or_open(novel["id"])
            mark("1_open", True, f"project={proj.get('status')}")
        except Exception as exc:
            mark("1_open", False, str(exc))
            _write(report)
            return 1

        # 4 director scenes (also seeds purify for confirm)
        try:
            purify = crew_mod.director_purify(crew_mod.CrewLLM(lambda r: None), store.load_novel(novel["id"]))
            scenes = purify.get("scenes") or []
            mark(
                "4_director_scenes",
                bool(scenes) and all(s.get("target_sec") for s in scenes),
                f"scenes={len(scenes)} ids={[s.get('id') for s in scenes]}",
            )
        except Exception as exc:
            mark("4_director_scenes", False, str(exc))
            purify = {"scenes": [], "beats": [], "duration": {"total_sec_suggest": 30}}

        # seed project for confirm + placeholder providers + silent crew
        class FakeCrew:
            def ask_json(self, *a, **k):
                return {}

        pipe._crew = lambda: FakeCrew()  # type: ignore
        proj = load_project(root, novel["id"])
        proj["purify"] = purify
        proj["duration"] = {
            "status": "suggested",
            "total_sec": int((purify.get("duration") or {}).get("total_sec_suggest") or 30),
            "confirmed": False,
            "suggest": purify.get("duration") or {},
        }
        proj["reviews"] = {"script": {"pass": True, "notes": "smoke"}}
        proj["providers"] = {"image": "placeholder", "tts": "placeholder", "video": "placeholder"}
        save_project(root, proj)

        # 2 confirm → triggers creative/crew/aesthetic/camera/locks/queue
        try:
            proj = pipe.confirm_script(
                novel["id"],
                accepted=True,
                total_sec=30,
                episode_count=1,
                aspect="16:9",
                resolution="720p",
                style="live",
                video_kind="short_drama",
            )
            mark(
                "2_confirm",
                bool((proj.get("render") or {}).get("confirmed")) or bool(proj.get("episode_count")),
                f"status={proj.get('status')} eps={proj.get('episode_count')} q={len(proj.get('queue') or [])}",
            )
        except Exception as exc:
            mark("2_confirm", False, f"{exc}\n{traceback.format_exc()[-800:]}")
            _write(report)
            return 1

        proj = load_project(root, novel["id"])
        purify = proj.get("purify") or {}
        pack = proj.get("crew_pack") or {}
        locks = proj.get("locks") or {}

        # 3 creative
        creative = purify.get("creative") or pack.get("creative") or {}
        mark("3_creative", bool(creative.get("hook") or creative.get("selling_points")), str(creative)[:200])

        # 5 locks + voice（要求角色声线互异）
        vm = locks.get("voice_map") or {}
        chars = locks.get("characters") or []
        voices = [c.get("tts_voice") for c in chars if c.get("tts_voice")]
        distinct = len(voices) == len(set(voices)) and bool(voices)
        face_ok = all(c.get("face_id") and c.get("ip_adapter", {}).get("enabled") for c in chars)
        mark(
            "5_locks_voice",
            bool(vm) and distinct and face_ok,
            f"voice_map={vm} faces={[(c.get('name'), c.get('face_id')) for c in chars]}",
        )

        # 6 aesthetic
        aes = purify.get("aesthetic") or pack.get("aesthetic") or {}
        mark("6_aesthetic", bool(aes.get("style_suffix")), str(aes.get("style_suffix") or aes)[:180])

        # 7 camera
        shots = pack.get("shots") or []
        cam_ok = bool(shots) and all(isinstance(s.get("camera"), dict) and s["camera"].get("move") for s in shots)
        mark(
            "7_camera",
            cam_ok,
            f"shots={len(shots)} moves={[((s.get('camera') or {}).get('move')) for s in shots[:6]]}",
        )

        # 8 queue loop — drain until assemble/review or error
        try:
            # ensure queue has expected steps
            q = proj.get("queue") or []
            has_tts_review = any(i.get("step") == "tts_review" for i in q)
            has_ep_review = any(i.get("step") == "episode_review" for i in q)
            steps_ok = has_tts_review and has_ep_review and set(CLIP_STEPS).issubset({i.get("step") for i in q if i.get("clip") != "*"})
            # process all
            while True:
                p = load_project(root, novel["id"])
                if p.get("status") in {"done", "error"}:
                    break
                cur = int(p.get("queue_cursor") or 0)
                if cur >= len(p.get("queue") or []):
                    break
                pipe.process_queue(novel["id"], max_steps=1)
            p = load_project(root, novel["id"])
            clips = (p.get("episodes") or [{}])[0].get("clips") or []
            approved = [c for c in clips if c.get("status") == "approved"]
            # tts voice recorded
            tts_voices = [(c.get("id"), (c.get("assets") or {}).get("tts_meta", {}).get("voice")) for c in clips]
            mark(
                "8_queue_clip_loop",
                steps_ok and len(approved) == len(clips) and p.get("status") in {"done", "queued", "running_queue"},
                f"status={p.get('status')} approved={len(approved)}/{len(clips)} tts={tts_voices} qsteps_ok={steps_ok}",
            )
        except Exception as exc:
            mark("8_queue_clip_loop", False, f"{exc}\n{traceback.format_exc()[-600:]}")

        # 9 assemble
        try:
            p = load_project(root, novel["id"])
            ep0 = (p.get("episodes") or [{}])[0]
            assemble = ep0.get("assemble") or ""
            ep_rev = (ep0.get("reviews") or {}).get("episode") or {}
            mark(
                "9_assemble_episode",
                bool(assemble) and ep0.get("status") in {"assembled", "assembled_partial", "approved"},
                f"assemble={assemble} status={ep0.get('status')} ep_review_pass={ep_rev.get('pass')}",
            )
        except Exception as exc:
            mark("9_assemble_episode", False, str(exc))

        # 10 export
        try:
            z = pipe.export(novel["id"])
            mark("10_export", Path(z["zip"]).exists(), z.get("zip_name") or str(z.get("zip")))
        except Exception as exc:
            mark("10_export", False, str(exc))

    _write(report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 2


def _write(report: dict) -> None:
    out = ROOT / "artifacts" / "video_flow_smoke.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())

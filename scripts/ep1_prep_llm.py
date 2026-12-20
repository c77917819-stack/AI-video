#!/usr/bin/env python3
"""Episode 1 pre-production LLM batch (text mode, before ComfyUI takes the GPU).

Generates and caches:
  * pure-English character look descriptions (fixing corrupted prompt_en)
  * pure-English `action_desc_en` for every confirmed screenplay shot

Output: /tmp/ep1_prep.json (resumable). Uses llama-server OpenAI API, 2 workers.
"""
from __future__ import annotations

import json
import re
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PROJECT = ROOT / "data/novels/10afea3f247d/video/project.json"
OUT = Path("/tmp/ep1_prep.json")
BASE_URL = "http://127.0.0.1:11434/v1"
MODEL = "Qwen3-32B-Q4_K_M"

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
BAD_RE = re.compile(
    r"(?:\d+\s*%|\b\d{1,3}:\d{2}\b|\bwarning\b|\berror\b|\balert\b|\bUI\b|\bHUD\b|\boverlay\b|"
    r"\bprogress\s*bar\b|\bsubtitle\b|\bcaption\b|\bscreen\s*text\b|\bwatermark\b)",
    re.IGNORECASE,
)


def chat(system: str, user: str, *, max_tokens: int = 200, temperature: float = 0.35) -> str:
    payload = {
        "model": MODEL,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "think": False,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    req = urllib.request.Request(
        BASE_URL + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer ollama"},
        method="POST",
    )
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=240) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            msg = body["choices"][0]["message"]
            content = str(msg.get("content") or "").strip()
            if not content:
                raise RuntimeError(f"empty content: {str(msg)[:200]}")
            return content
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"LLM failed: {last_err}")


def extract_text_json(raw: str, key: str) -> str:
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.S)
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict) and obj.get(key):
            return str(obj[key]).strip()
    except Exception:
        pass
    m = re.search(r"\{.*\}", raw, re.S)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict) and obj.get(key):
                return str(obj[key]).strip()
        except Exception:
            pass
    return raw.strip().strip('"').strip()


def main() -> None:
    project = json.loads(PROJECT.read_text(encoding="utf-8"))
    script = next(x for x in project.get("episode_scripts") or [] if int(x.get("episode") or 0) == 1)
    state = {}
    if OUT.is_file():
        try:
            state = json.loads(OUT.read_text(encoding="utf-8"))
        except Exception:
            state = {}
    state.setdefault("casts", {})
    state.setdefault("actions", {})

    locks = project.get("locks") or {}
    chars = {c.get("name"): c for c in locks.get("characters") or [] if c.get("name")}
    locs = {l.get("name"): l for l in locks.get("locations") or [] if l.get("name")}

    needed_chars = ["童年陈默", "奶奶", "爷爷", "二胖", "小磊", "村里大叔", "村里大婶"]

    def save() -> None:
        tmp = OUT.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(OUT)

    # ---- 1) cast look descriptions ----
    def cast_task(name: str) -> tuple[str, str]:
        c = chars.get(name) or {}
        user = (
            "Write one pure-English visual description of this rural-Chinese short-drama character's locked look "
            "for an image generation prompt (who they are + age + hair + face + clothing). "
            "Keep it under 40 English words. No Chinese characters, no digits, no names, no UI/text concepts.\n"
            f"name: {name}\nage: {c.get('age')}\ngender: {c.get('gender')}\n"
            f"appearance: {c.get('appearance')}\nclothing: {c.get('clothing')}\nhair: {c.get('hair')}\n"
            f"role: {c.get('role')}\n"
            'Output JSON only: {"description_en": "..."}'
        )
        for attempt in range(2):
            raw = chat(
                "You output strict JSON only, no markdown, no thinking.",
                user,
                max_tokens=160,
                temperature=0.3,
            )
            text = extract_text_json(raw, "description_en")
            if text and not CJK_RE.search(text):
                return name, text
        return name, f"{c.get('age') or ''}-year-old Chinese rural person, natural everyday clothing"

    todo_casts = [n for n in needed_chars if n not in state["casts"]]
    if todo_casts:
        print(f"[cast] generating {len(todo_casts)}", flush=True)
        with ThreadPoolExecutor(max_workers=2) as pool:
            for fut in as_completed([pool.submit(cast_task, n) for n in todo_casts]):
                try:
                    n, txt = fut.result()
                    state["casts"][n] = txt
                    print(f"[cast] {n}: {txt[:90]}", flush=True)
                except Exception as exc:
                    print(f"[cast] FAIL {exc}", flush=True)
                save()

    cast_en = state["casts"]

    # ---- 2) shot action_desc_en ----
    shots: list[dict] = []
    for sc in script.get("scenes") or []:
        loc = str(sc.get("location") or "")
        for sh in sc.get("shots") or []:
            shot = dict(sh)
            shot["_location"] = loc
            shots.append(shot)

    def map_cast(names: list[str]) -> list[str]:
        out = []
        for n in names or []:
            nm = str(n)
            if nm == "陈默":
                nm = "童年陈默"
            out.append(nm)
        return out

    def action_task(sh: dict) -> tuple[str, str]:
        sid = str(sh.get("shot_id") or "")
        cast = map_cast(sh.get("cast") or [])
        cast_bits = "; ".join(f"{c} = {cast_en.get(c, c)}" for c in cast)
        loc = str(sh.get("_location") or "")
        loc_row = locs.get(loc) or {}
        loc_en = str(loc_row.get("prompt_en") or loc_row.get("visual") or loc)[:220]
        ptype = str(sh.get("performance_type") or "")
        needs_lip = bool(sh.get("needs_lipsync"))
        speaker = ""
        sp = list(sh.get("speakers") or [])
        if sp:
            speaker = map_cast(sp)[0]
        elif sh.get("lipsync_target"):
            speaker = map_cast([sh.get("lipsync_target")])[0]
        lip_clause = (
            "this shot has on-screen dialogue by "
            + (speaker or "the speaker")
            + ": show that speaker's mouth slightly open mid-speech and other people listening with mouths closed; "
            if needs_lip
            else "this shot is silent/action: nobody needs to speak, mouths closed, show the body action clearly; "
        )
        user = (
            "Write ONE pure-English visual sentence for the FIRST FRAME of a live-action short-drama shot, "
            "for a Flux image prompt. Show the same-frame people, their locked looks (briefly), the location, "
            "what each person is doing / their posture / expression, and camera framing/composition. "
            "Under 48 English words. Hard rules: only English (no Chinese/pinyin); NO digits, percentages, "
            "clocks, captions, subtitles, signs, UI/HUD/overlay/warning text; no dialogue/quotes; "
            "match framing (medium shot / upper body when framing is medium); "
            "single-person shot says 'single person, one face only'; "
            + lip_clause
            + 'Output JSON only: {"action_desc_en": "..."}\n'
            f"shot_id: {sid}\nperformance_type: {ptype}\n"
            f"framing: {sh.get('framing')}\nshot_size: {sh.get('shot_size')}\n"
            f"composition_layout: {sh.get('composition_layout')}\n"
            f"location: {loc}\nlocation_look: {loc_en}\n"
            f"cast_looks: {cast_bits}\n"
            f"visual_cn: {sh.get('visual')}\n"
            f"start_pose_en: {sh.get('start_pose_en')}\n"
            f"body_motion_en: {sh.get('body_motion_en')}\n"
            f"camera_motion_en: {sh.get('camera_motion_en')}\n"
            f"emotion: {sh.get('emotion')}\n"
        )
        for attempt in range(2):
            raw = chat(
                "You output strict JSON only, no markdown, no thinking.",
                user,
                max_tokens=180,
                temperature=0.4 + 0.15 * attempt,
            )
            text = extract_text_json(raw, "action_desc_en")
            text = " ".join(text.split())
            if text and not CJK_RE.search(text) and not BAD_RE.search(text) and len(text.split()) <= 60:
                return sid, text
        pose = str(sh.get("start_pose_en") or "").strip()
        fallback = pose or "medium shot, single person, one face only, clear composition, natural lighting"
        if cast and cast[0] in cast_en and "person" not in fallback.lower():
            fallback = f"{cast_en[cast[0]]}, {fallback}"
        fallback = CJK_RE.sub("", fallback)
        fallback = BAD_RE.sub("", fallback)
        return sid, " ".join(fallback.split())[:400]

    todo_actions = [sh for sh in shots if str(sh.get("shot_id") or "") not in state["actions"]]
    print(f"[action] {len(shots)} shots, todo {len(todo_actions)}", flush=True)
    if todo_actions:
        done = 0
        lock = threading.Lock()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futs = {pool.submit(action_task, sh): sh for sh in todo_actions}
            for fut in as_completed(futs):
                sid = str(futs[fut].get("shot_id") or "?")
                try:
                    k, txt = fut.result()
                    with lock:
                        state["actions"][k] = txt
                        done += 1
                        if done % 8 == 0 or done == len(todo_actions):
                            save()
                            print(f"[action] {done}/{len(todo_actions)} {k}: {txt[:80]}", flush=True)
                except Exception as exc:
                    with lock:
                        done += 1
                        print(f"[action] FAIL {sid}: {exc}", flush=True)
    save()
    print(f"[done] casts={len(state['casts'])} actions={len(state['actions'])}", flush=True)


if __name__ == "__main__":
    main()

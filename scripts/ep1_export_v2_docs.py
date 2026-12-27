#!/usr/bin/env python3
"""Export Episode 1 v2: master script + per-clip production copy."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT / "data/novels/10afea3f247d/video/project.json"
OUT = ROOT / "data/novels/10afea3f247d/video/EP01_黄泥路上的夏天_总文案与逐镜生产文案.md"

MOVE_ZH = {
    "fix": "固定机位（静镜）",
    "push": "缓推",
    "pull": "缓拉",
    "pl": "左摇",
    "pr": "右摇",
    "tu": "上摇",
    "td": "下摇",
    "orbit": "微环绕",
    "track": "跟拍（手持动态）",
    "static": "固定机位",
    "push_in": "缓推",
    "pull_out": "缓拉",
    "pan_left": "左摇",
    "pan_right": "右摇",
    "tilt_up": "上摇",
    "tilt_down": "下摇",
    "orbit_slow": "微环绕",
}
PERF_ZH = {
    "dialogue_small_action": "对白·小动作",
    "dialogue_closeup": "对白·近景微表情",
    "multi_dialogue_small_action": "多人对白·小动作",
    "reaction_silent": "静默反应",
    "action_no_dialogue": "无声动作",
    "action_walk_no_dialogue": "无声走位",
    "action_stand_sit_no_dialogue": "无明显走位动作",
}


def main() -> None:
    proj = json.loads(PROJECT.read_text(encoding="utf-8"))
    ep_script = next(s for s in proj["episode_scripts"] if int(s.get("episode") or 0) == 1)
    scenes = ep_script["scenes"]
    shots_all = [sh for sc in scenes for sh in sc["shots"]]
    total_sec = sum(float(sh["target_sec"]) for sh in shots_all)

    L: list[str] = []
    L.append(f"# 第一集《{ep_script['title']}》总文案 + 逐镜生产文案（v2 定稿待确认）\n")
    L.append(f"- 时长：**{total_sec:.0f} 秒（10 分 04 秒）** ｜ 场景：**{len(scenes)} 场** ｜ 镜头：**{len(shots_all)} 镜**（3–5 秒/镜）")
    L.append("- 版本：`ep1_v2_summer_day_20261226`（含斗鸡“两边对两边·抱腿独立·顶肩”修订）\n")
    L.append("---\n")
    L.append("# 第一部分 · 总文案（通读/配音底稿）\n")
    L.append("> 第一人称：成年陈默回忆 1999 年夏天的童年。旁白轻快喜庆，不卖苦情。\n")

    # master narrative script
    for sc in scenes:
        sec = sum(float(x["target_sec"]) for x in sc["shots"])
        L.append(f"## 第 {sc['scene_no']} 场 · {sc['title']}")
        L.append(f"**时间**：{sc['time_of_day']} ｜ **地点**：{sc['location']} ｜ **时长**：{sec:.0f} 秒 ｜ **{len(sc['shots'])} 镜**\n")
        L.append(f"> {sc['summary']}\n")
        L.append("**本场剧本：**\n")
        for sh in sc["shots"]:
            dm = sh.get("dialogue_mode")
            visual = sh.get("visual") or ""
            if dm == "onscreen_dialogue":
                who = sh.get("speaker") or ""
                say = sh.get("dialogue") or ""
                L.append(f"- *（画面：{visual}）*  \n  **{who}**：「{say}」")
            elif dm == "offscreen_voiceover":
                say = sh.get("voiceover_text") or ""
                L.append(f"- *（画面：{visual}）*  \n  **旁白**：「{say}」")
            else:
                L.append(f"- *（动作/反应：{visual}）*")
        L.append("")

    L.append("---\n")
    L.append("# 第二部分 · 逐镜生产文案（156 镜）\n")
    L.append("> 每镜即一条 3–5 秒生成单元：台词/旁白 + 画面动作 + 景别运镜 + 表演类型 + 生产用英文动作/镜头提示。\n")
    for sc in scenes:
        sec = sum(float(x["target_sec"]) for x in sc["shots"])
        L.append(f"## 第 {sc['scene_no']} 场 · {sc['title']}（{len(sc['shots'])} 镜 / {sec:.0f}s）\n")
        for sh in sc["shots"]:
            sid = sh["shot_id"]
            dm = sh.get("dialogue_mode")
            if dm == "onscreen_dialogue":
                voice = f"【对白·{sh.get('speaker')}】{sh.get('dialogue')}"
            elif dm == "offscreen_voiceover":
                voice = f"【旁白】{sh.get('voiceover_text')}"
            else:
                voice = "【无台词】"
            mv = MOVE_ZH.get(str(sh.get("camera_plan") or sh.get("suggested_move") or "fix"), str(sh.get("camera_plan") or "固定"))
            api = " · 线上API" if sh.get("is_api_candidate") else ""
            perf = PERF_ZH.get(str(sh.get("performance_type") or ""), str(sh.get("performance_type") or ""))
            L.append(f"### {sid}（{float(sh['target_sec']):.0f}s）")
            L.append(f"- **台词/旁白**：{voice}")
            L.append(f"- **画面**：{sh.get('visual')}")
            L.append(f"- **景别**：{sh.get('framing') or '中景'} ｜ **运镜**：{mv}{api} ｜ **表演**：{perf} ｜ **构图**：{sh.get('composition_layout')}")
            L.append(f"- **人物**：{', '.join(sh.get('cast') or [])}")
            if sh.get("ambient_sfx"):
                L.append(f"- **环境声**：{sh.get('ambient_sfx')}")
            L.append(f"- **生产动作提示（EN）**：`{sh.get('action_desc_en') or ''}`")
            L.append(f"- **动作过程（EN）**：`{sh.get('body_motion_en') or ''}`")
            L.append(f"- **镜头提示（EN）**：`{sh.get('camera_motion_en') or ''}`")
            L.append("")

    OUT.write_text("\n".join(L) + "\n", encoding="utf-8")
    print("wrote", OUT, "lines", len(L), "shots", len(shots_all), "sec", total_sec)


if __name__ == "__main__":
    main()

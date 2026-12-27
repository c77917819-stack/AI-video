"""Mixed local + API cut consistency audit for chief_reviewer."""

from __future__ import annotations

from typing import Any

REQUIRED_RENDER_META_FIELDS = (
    "engine_requested",
    "engine_used",
    "api_id",
    "model",
    "route_reason",
    "complexity_score",
    "fallback_chain",
    "remote_task_id",
    "cost_actual",
    "lipsync_method",
)


def audit_mixed_cut_consistency(clips: list[dict[str, Any]]) -> dict[str, Any]:
    """Audit an episode's clips for local/API mixed-cut consistency.

    Checks:
      1. render_meta completeness (all 10 required fields present)
      2. Mixed-engine detection (local H3/LTX + external API in same episode)
      3. Character face_id / face_match consistency across local vs API clips
      4. Resolution / aspect ratio / fps alignment across clips
      5. Pixel format / colorspace / color_range alignment (tone jump)
      6. Style consistency marker if recorded
    """
    issues: list[dict[str, Any]] = []
    engines_used: set[str] = set()
    api_ids: set[str] = set()
    resolutions: set[tuple[int, int]] = set()
    fps_set: set[int] = set()
    color_sigs: set[tuple[str, str, str]] = set()
    face_scores_by_char: dict[str, list[tuple[str, str, float]]] = {}
    camera_seq: list[dict[str, Any]] = []
    _aggressive_modes = {"orbit", "tracking", "whip", "crane", "dolly", "fpv"}

    for cl in clips or []:
        cid = str(cl.get("id") or "?")
        rm = (cl.get("assets") or {}).get("render_meta") or {}
        if not isinstance(rm, dict) or not rm:
            continue

        eng = str(rm.get("engine_used") or rm.get("video_engine") or rm.get("provider") or "").strip()
        if eng:
            engines_used.add(eng)
        aid = str(rm.get("api_id") or "").strip()
        if aid:
            api_ids.add(aid)

        missing = [k for k in REQUIRED_RENDER_META_FIELDS if k not in rm]
        if missing:
            issues.append(
                {
                    "clip_id": cid,
                    "severity": "warn",
                    "code": "render_meta_incomplete",
                    "message": f"镜头 {cid} render_meta 缺少字段: {', '.join(missing)}",
                }
            )

        # Resolution & fps alignment check
        align = rm.get("transcode") if isinstance(rm.get("transcode"), dict) else {}
        w = int(align.get("width") or rm.get("width") or 0)
        h = int(align.get("height") or rm.get("height") or 0)
        if w > 0 and h > 0:
            resolutions.add((w, h))
        fps = int(align.get("fps") or rm.get("fps") or 0)
        if fps > 0:
            fps_set.add(fps)
        pix = str(align.get("pix_fmt") or rm.get("pix_fmt") or "").strip().lower()
        csp = str(align.get("colorspace") or rm.get("colorspace") or "").strip().lower()
        cr = str(align.get("color_range") or rm.get("color_range") or "").strip().lower()
        if pix or csp or cr:
            color_sigs.add((pix or "unknown", csp or "unknown", cr or "unknown"))

        # Character face_match across engines
        fids = rm.get("face_ids") or []
        fmatch = rm.get("face_match")
        if isinstance(fids, list) and fmatch is not None:
            try:
                score = float(fmatch)
            except (TypeError, ValueError):
                score = 1.0
            for fid in fids:
                face_scores_by_char.setdefault(str(fid), []).append((cid, eng or "unknown", score))

        # Camera continuity metadata collection
        cam_mode = str(rm.get("camera_mode") or "").strip().lower()
        cam_deg = bool(rm.get("camera_degraded"))
        shot_kind = str(cl.get("shot_kind") or rm.get("shot_kind") or "").strip().lower()
        if cam_mode or "camera_degraded" in rm:
            camera_seq.append(
                {
                    "clip_id": cid,
                    "engine": eng or "unknown",
                    "camera_mode": cam_mode or "static",
                    "camera_degraded": cam_deg,
                    "camera_degrade_strategy": str(rm.get("camera_degrade_strategy") or ""),
                    "shot_kind": shot_kind,
                }
            )

        # Style drift flag (if vision/review flagged style mismatch)
        if rm.get("style_drift") or (cl.get("reviews") or {}).get("clip", {}).get("style_drift"):
            issues.append(
                {
                    "clip_id": cid,
                    "severity": "error",
                    "code": "style_drift",
                    "message": f"镜头 {cid}（{eng}/{aid or 'local'}）存在画风跳变",
                }
            )

    has_api = bool(api_ids) or ("api_video" in engines_used)
    has_local = any(e in engines_used for e in ("h3_ref2va", "ltx_draft", "h3_comfy", "h3_diffusers"))
    mixed = bool(has_api and has_local)

    if len(resolutions) > 1:
        issues.append(
            {
                "clip_id": "",
                "severity": "error",
                "code": "resolution_mismatch",
                "message": f"本集混剪分辨率不一致: {sorted(resolutions)}，须统一转码对齐",
            }
        )
    if len(fps_set) > 1:
        issues.append(
            {
                "clip_id": "",
                "severity": "error",
                "code": "fps_mismatch",
                "message": f"本集混剪帧率不一致: {sorted(fps_set)}，须统一转码对齐",
            }
        )
    if len(color_sigs) > 1:
        issues.append(
            {
                "clip_id": "",
                "severity": "error",
                "code": "color_mismatch",
                "message": (
                    f"本集混剪色彩参数不一致: {sorted(color_sigs)}，"
                    "须统一转码为 yuv420p / bt709 / tv（与本地 H3 对齐）"
                ),
            }
        )

    # Check character identity drop between local and API clips
    if mixed:
        for fid, entries in face_scores_by_char.items():
            scores = [s for _, _, s in entries]
            if scores and (max(scores) - min(scores) > 0.35 or min(scores) < 0.5):
                low_clips = [c for c, _, s in entries if s < 0.5 or (max(scores) - s > 0.35)]
                issues.append(
                    {
                        "clip_id": low_clips[0] if low_clips else "",
                        "severity": "error",
                        "code": "character_identity_jump",
                        "message": f"角色 {fid} 在本地与 API 混剪片段中人脸相似度跳变（低分镜头: {', '.join(low_clips)}）",
                    }
                )

    # Check mixed-cut camera continuity across adjacent clips
    for i in range(len(camera_seq) - 1):
        prev_c = camera_seq[i]
        curr_c = camera_seq[i + 1]
        pm = prev_c["camera_mode"]
        cm = curr_c["camera_mode"]
        is_buffer = curr_c["shot_kind"] in ("reaction", "empty", "cutaway", "prop", "transition")
        cross_engine = prev_c["engine"] != curr_c["engine"]
        # Abrupt jump between aggressive complex move (orbit/tracking/whip/crane/dolly) and hard static
        # across engines (or without a reaction/cutaway buffer)
        if ((pm in _aggressive_modes and cm == "static") or (pm == "static" and cm in _aggressive_modes)) and not is_buffer:
            if cross_engine or (pm in {"orbit", "whip"} or cm in {"orbit", "whip"}):
                issues.append(
                    {
                        "clip_id": curr_c["clip_id"],
                        "severity": "error",
                        "code": "camera_continuity_jump",
                        "message": (
                            f"相邻镜头 {prev_c['clip_id']}({pm}, {prev_c['engine']}) → "
                            f"{curr_c['clip_id']}({cm}, {curr_c['engine']}) 运镜幅度突变，"
                            "请在中间插入反应/空镜缓冲或统一运镜衔接"
                        ),
                    }
                )
        elif pm in _aggressive_modes and cm in _aggressive_modes and pm != cm and cross_engine:
            issues.append(
                {
                    "clip_id": curr_c["clip_id"],
                    "severity": "error",
                    "code": "camera_continuity_jump",
                    "message": (
                        f"跨引擎混剪相邻镜头 {prev_c['clip_id']}({pm}) → {curr_c['clip_id']}({cm}) "
                        "运镜方向/模式冲突"
                    ),
                }
            )

    errors = [x for x in issues if x.get("severity") == "error"]
    return {
        "pass": len(errors) == 0,
        "mixed": mixed,
        "engines_used": sorted(engines_used),
        "api_ids": sorted(api_ids),
        "issues": issues,
        "summary": (
            "混剪一致性核查通过"
            if len(errors) == 0
            else f"混剪一致性核查发现 {len(errors)} 项硬问题"
        ),
    }

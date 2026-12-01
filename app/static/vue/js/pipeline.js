export const PAGES = [
  { id: "purify", label: "提纯" },
  { id: "cast", label: "定妆" },
  { id: "assets", label: "素材库" },
  { id: "episodes", label: "集列表" },
  { id: "export", label: "导出" },
];

/** 侧栏管线节点悬停文案（用户 2026-11-30） */
export const PIPE_TIPS = {
  outline: "编剧与市场校验（文本阶段）",
  slice: "切分镜头与动作复杂度评估",
  confirm: "角色/场景清单与画幅锁定（冻结主资产）",
  cast: "Flux 出图入库，绑定 Face_ID 与首帧",
  queue: "LTX/Hunyuan 动态化 + TTS + 口型合成",
  done: "全部完成，可导出成片包",
};

/** Agent / Skill 侧栏展示：不直接露英文 id */
export const AGENT_ZH = {
  video_slice: "分片分析",
  video_director: "导演",
  video_screenwriter: "编剧",
  video_review: "审片",
  video_cast: "定妆",
  video_crew: "剧组包装",
  video_camera: "运镜",
  video_aesthetic: "审美",
  video_creative: "创意",
  human: "人工确认",
};

export const SKILL_ZH = {
  video_slice: "分片技能",
  "video_slice.md": "分片技能",
  video_director: "导演技能",
  "video_director.md": "导演技能",
  video_screenwriter: "编剧技能",
  "video_screenwriter.md": "编剧技能",
  video_review: "审片技能",
  "video_review.md": "审片技能",
  video_cast: "定妆技能",
  "video_cast.md": "定妆技能",
  video_crew: "剧组技能",
  "video_crew.md": "剧组技能",
  "purify-two-phase": "提纯两阶段",
  "purify-two-phase.md": "提纯两阶段",
};

export function agentLabelZh(name) {
  const raw = String(name || "").trim();
  if (!raw) return "";
  const key = raw.replace(/\.md$/i, "");
  return AGENT_ZH[raw] || AGENT_ZH[key] || (looksEnglishId(raw) ? "视频任务" : raw);
}

export function skillLabelZh(name) {
  const raw = String(name || "").trim();
  if (!raw) return "";
  const bare = raw.replace(/\.md$/i, "");
  return SKILL_ZH[raw] || SKILL_ZH[bare] || SKILL_ZH[`${bare}.md`] || (looksEnglishId(bare) ? "技能" : bare);
}

function looksEnglishId(s) {
  return /^[a-z][a-z0-9_./-]*$/i.test(String(s || ""));
}

/** 侧栏 agent chip：分片分析 · 分片技能 · 消息 */
export function formatAgentLine({ agent, skill, message } = {}) {
  const a = agentLabelZh(agent);
  const s = skillLabelZh(skill);
  const msg = String(message || "").trim();
  // 避免 agent/skill 汉化后完全重复占两格
  const parts = [];
  if (a) parts.push(a);
  if (s && s !== a) parts.push(s);
  if (msg) parts.push(msg);
  return parts.join(" · ");
}

export const FLOW = [
  { id: "purify", label: "①提纯" },
  { id: "cast", label: "②定妆" },
  { id: "bind", label: "③集列表" },
  { id: "render", label: "④导出" },
];

export function statusLabelOf(st) {
  const s = String(st || "");
  if (s === "awaiting_outline_review") return "等待审核分集大纲";
  if (s === "awaiting_parse") return "待勾选解析集";
  if (s === "awaiting_script_review") return "待确认设定";
  if (s === "purifying") return "分集规划中";
  if (s === "densifying") return "分片分析中";
  if (s === "crew") return "定妆包装中";
  if (s === "ready") return "待成片队列";
  if (s === "queued" || s === "running_queue" || s === "generating") return "成片队列进行中";
  if (s === "done") return "已完成";
  if (s === "error") return "出错";
  return s || "—";
}

export function pageUnlocked(pageId, proj, progress, opts = {}) {
  const st = String(proj?.status || "");
  // 分集规划中只锁非提纯 Tab；B 分片(densifying)时定妆/素材库/集列表可并行
  if (st === "purifying" && pageId !== "purify") return false;

  const confirmed = !!(
    proj?.duration?.confirmed ||
    proj?.render?.confirmed ||
    ["crew", "ready", "queued", "running_queue", "generating", "done"].includes(st)
  );
  const inventoryReady = !!(
    proj?.cast_inventory?.confirmed ||
    proj?.outline_confirmed ||
    (proj?.locks?.characters || []).length > 0 ||
    (proj?.cast_inventory?.characters || []).length > 0 ||
    ["awaiting_parse", "densifying", "awaiting_script_review"].includes(st)
  );
  const hasOutline = !!((proj?.episode_outline || proj?.screenplay || {}).episodes || []).length;
  const hasEps = (proj?.episodes || []).length > 0;
  const densified =
    confirmed ||
    ["awaiting_script_review", "crew", "ready", "queued", "running_queue", "generating", "done"].includes(st) ||
    String(proj?.phase || "") === "slice" ||
    String(proj?.screenplay?.phase || "") === "densified";
  const filmed = Number(progress?.clips_filmed || 0) > 0;
  switch (pageId) {
    case "purify":
      return true;
    case "cast":
    case "assets":
      // A 冻结出清单后即可进；可与 B 分片并行
      return densified || confirmed || hasEps || inventoryReady;
    case "episodes":
    case "episode":
      // 大纲待审也可进集列表；B 进行中仍可看
      return hasOutline || hasEps || confirmed || densified || inventoryReady;
    case "export":
      return st === "done" || filmed || ["ready", "queued", "running_queue", "generating"].includes(st);
    default:
      return true;
  }
}

/** 继续跑队列：按阶段改名或隐藏 */
export function drainButton(proj) {
  const st = String(proj?.status || "");
  if (["queued", "running_queue", "generating"].includes(st)) {
    return { show: true, label: "继续成片队列" };
  }
  if (st === "ready") {
    return { show: true, label: "开始成片队列" };
  }
  if (st === "crew") {
    return { show: true, label: "继续定妆包装" };
  }
  return { show: false, label: "" };
}

export function pageToFlow(page) {
  if (page === "purify") return "purify";
  if (page === "cast" || page === "assets") return "cast";
  if (page === "episodes" || page === "episode") return "bind";
  return "render";
}

export function flowState(page, proj) {
  const st = proj?.status || "";
  const confirmed = !!(
    proj?.duration?.confirmed ||
    proj?.render?.confirmed ||
    ["crew", "ready", "queued", "running_queue", "generating", "done"].includes(st)
  );
  const hasLocks = (proj?.locks?.characters || []).length > 0;
  const hasEps = (proj?.episodes || []).length > 0;
  const done = {
    purify: confirmed || st === "awaiting_outline_review" || st === "awaiting_parse" || st === "densifying" || st === "awaiting_script_review",
    cast: confirmed && (hasLocks || ["ready", "queued", "running_queue", "generating", "done"].includes(st)),
    bind: hasEps && ["ready", "queued", "running_queue", "generating", "done"].includes(st),
    render: st === "done",
  };
  const cur = pageToFlow(page);
  return FLOW.map((s) => ({
    ...s,
    state: s.id === cur ? "current" : done[s.id] ? "done" : "todo",
  }));
}

export function defaultParseEps(proj, epN) {
  const saved = Array.isArray(proj?.parse_episodes)
    ? proj.parse_episodes.map(Number).filter((n) => n > 0)
    : Array.isArray(proj?.render?.parse_episodes)
      ? proj.render.parse_episodes.map(Number).filter((n) => n > 0)
      : [];
  if (saved.length) return saved;
  // 优先勾有正文的大纲集，避免默认全选 52 空壳卡在 0/52
  const outlineEps =
    (proj?.episode_outline || proj?.screenplay || {}).episodes || [];
  const rich = outlineEps
    .map((ep) => ({
      i: Number(ep?.index || 0),
      text: String(ep?.outline_text || ep?.script_text || ep?.goal || "").trim(),
    }))
    .filter((x) => x.i > 0 && x.text && !/^推进主线/.test(x.text))
    .map((x) => x.i);
  if (rich.length) return rich;
  const fromPurify = [
    ...new Set(
      ((proj?.purify || {}).scenes || [])
        .map((sc) => Number(sc?.episode || 0))
        .filter((n) => n > 0)
    ),
  ].sort((a, b) => a - b);
  if (fromPurify.length) return fromPurify;
  const n = Math.max(1, Math.min(60, Number(epN) || 1));
  return Array.from({ length: n }, (_, i) => i + 1);
}

/** 可读剧本文本（对齐后端 format_episode_script_text） */
export function formatEpisodeScriptText(ep) {
  const row = ep && typeof ep === "object" ? ep : {};
  const existing = String(row.script_text || "").trim();
  if (existing) return existing;
  const lines = [];
  const title = String(row.title || `第${row.index || "?"}集`).trim();
  const goal = String(row.goal || "").trim();
  const hook = String(row.hook || "").trim();
  lines.push(`【${title}】`);
  if (goal) lines.push(`目标：${goal}`);
  if (hook) lines.push(`钩子：${hook}`);
  for (const sc of row.scenes || []) {
    if (!sc || typeof sc !== "object") continue;
    const sid = sc.id || "场";
    const loc = sc.location || "";
    const st = sc.title || sid;
    lines.push("");
    lines.push(`■ ${sid} · ${st}` + (loc ? `（${loc}）` : ""));
    const clips = Array.isArray(sc.clips) ? sc.clips : [];
    if (!clips.length) {
      const act = String(sc.action || "").trim();
      if (act) lines.push(`画面：${act}`);
      for (const d of sc.dialogue_beats || []) {
        if (String(d || "").trim()) lines.push(`对白：${d}`);
      }
      continue;
    }
    for (const cl of clips) {
      if (!cl || typeof cl !== "object") continue;
      const ord = cl.ord ?? "";
      const vis = String(cl.visual || cl.action || "").trim();
      const dlg = String(cl.dialogue || "").trim();
      const sec = cl.target_sec;
      let head = ord !== "" ? `镜${ord}` : "镜";
      if (sec) head += `（${sec}s）`;
      if (vis) lines.push(`${head} 画面：${vis}`);
      if (dlg) lines.push(`${head} 对白：${dlg}`);
      if (!vis && !dlg) lines.push(`${head}：（空）`);
    }
  }
  return lines.join("\n").trim();
}

/** 景别档：以 framing 文首为准，勿被陈旧 is_closeup/mouth 标志盖过。 */
export function framingShotClass(framing) {
  const fr = String(framing || "").trim();
  if (!fr) return "";
  const head = fr.split(/[，,、/|]/)[0].trim();
  const zh = framingZh(fr);
  if (/大特写|extreme\s*close|\bECU\b/i.test(head) || zh === "大特写") return "ecu";
  if (
    /^(特写|近景特写|大近景)/i.test(head) ||
    /close[\s-]?up|\bCU\b/i.test(head) ||
    zh === "特写"
  ) {
    return "cu";
  }
  if (/^(近景|中近景)/i.test(head) || zh === "近景" || zh === "中近景") return "mcu";
  if (
    /^(中景|中全景|全景|远景|大远景)/i.test(head) ||
    /medium(\s+wide)?\s*shot|wide\s*shot|full\s*shot|long\s*shot/i.test(head) ||
    ["中景", "中全景", "全景", "远景", "大远景"].includes(zh)
  ) {
    return "wide";
  }
  return "";
}

/** 用户口型选择（勿把 soft-fail 的 skipped 当成「跳过口型」）。 */
export function clipUserLipPlan(clip) {
  const sh = clip?.shot || clip || {};
  const rm = (clip?.assets || {}).render_meta || {};
  const hasDlg = !!(
    String(sh.dialogue || clip?.dialogue || sh.line || "").trim()
  );
  const softFail = !!(rm.lip_soft_fail || (rm.lip_sync_meta || {}).soft);
  let plan = String(sh.lip_plan || "").trim().toLowerCase();
  if (!plan || plan === "skipped" || (softFail && plan === "skip" && !sh.lip_plan_explicit_skip)) {
    plan = String(clip?.lip_plan || "").trim().toLowerCase();
  }
  if (!plan || plan === "skipped" || (softFail && plan === "skip" && !clip?.lip_plan_explicit_skip)) {
    plan = String(rm.requested_lip_plan || rm.lip_plan || "").trim().toLowerCase();
  }
  if (plan === "skipped" || (softFail && plan === "skip" && !sh.lip_plan_explicit_skip && !clip?.lip_plan_explicit_skip)) {
    plan = "latentsync";
  }
  if (plan === "native_audio" || plan === "hunyuan" || plan === "h3_native") plan = "h3";
  if (plan === "tts" || plan === "tts+latentsync" || plan === "tts_latentsync") plan = "latentsync";
  if (!plan || plan === "skipped") plan = hasDlg ? "latentsync" : "latentsync";
  return plan;
}

export function clipEngineOf(clip) {
  const sh = clip?.shot || clip || {};
  const a = clip?.assets || {};
  const rm = a.render_meta || {};
  const eng = String(rm.video_engine || rm.provider || rm.i2v || clip?.provider || "").toLowerCase();
  const lip = clipUserLipPlan(clip);
  if (lip === "h3" || /hunyuan|h3/.test(eng)) {
    return { id: "h3", label: "H3 / Hunyuan", lip: "h3" };
  }
  if (/ltx/.test(eng) || eng) {
    return { id: "ltx", label: eng ? `LTX · ${eng}` : "LTX", lip: lip || "latentsync" };
  }
  return { id: "ltx", label: "LTX", lip: lip || "latentsync" };
}

/** 下发 Comfy/Flux 的英文 prompt：优先已存英文字段，其次可推算。 */
export function clipFluxPromptEn(clip, opts = {}) {
  const sh = clip?.shot || clip || {};
  const meta = (clip?.assets || {}).storyboard_meta || {};
  const storedRaw = String(sh.flux_prompt_en || meta.prompt || clip?.flux_prompt_en || "").trim();
  // 已存纯英文（可含角色专名汉字）优先
  if (storedRaw && !isShellFluxPrompt(storedRaw)) {
    const cjkOnly = storedRaw.replace(/[^\u4e00-\u9fff]/g, "");
    const latin = storedRaw.replace(/[\u4e00-\u9fff]+/g, " ").trim();
    if (latin.length >= 24) return storedRaw; // 主体已是英文
  }
  const fpRaw = String(sh.flux_prompt || clip?.flux_prompt || "").trim();
  if (fpRaw && !isShellFluxPrompt(fpRaw)) {
    const latin = fpRaw.replace(/[\u4e00-\u9fff]+/g, " ").replace(/\s{2,}/g, " ").trim();
    if (latin.length >= 24 && !/[\u4e00-\u9fff]{8,}/.test(fpRaw)) return fpRaw;
  }
  return suggestFluxPrompt(clip, { ...opts, force: true }) || storedRaw || fpRaw;
}

/** 片内步骤（与后端 CLIP_STEPS / CLIP_STEP_PCT 对齐） */
export const CLIP_STEPS = [
  "storyboard",
  "image_review",
  "tts",
  "tts_review",
  "render",
  "clip_review",
];
export const CLIP_STEP_PCT = {
  storyboard: 12,
  image_review: 22,
  tts: 35,
  tts_review: 42,
  render: 55,
  clip_review: 92,
  assemble: 96,
  episode_review: 100,
};
export const CLIP_STEP_LABEL = {
  storyboard: "分镜图",
  image_review: "分镜审",
  tts: "配音",
  tts_review: "配音审",
  render: "成片视频",
  clip_review: "片审",
  assemble: "合集",
  episode_review: "集审",
};

/**
 * 本片进度：
 * - 未轮到（pending 但非 current）→ waiting，不显示假的 storyboard 8%
 * - 进行中 → pct 按已完成 CLIP_STEPS 推进（storyboard→…→clip_review）
 * opts: { ep, progress, queueJobs, queueAhead }
 */
export function clipProgressOf(clip, opts = {}) {
  const cl = clip || {};
  const id = String(cl.id || "");
  const ep = Number(opts.ep || 0);
  const prog = opts.progress || {};
  const cp = prog.clip_progress || null;
  const cur = prog.current || {};
  const jobs = Array.isArray(opts.queueJobs) ? opts.queueJobs : [];
  const ahead = Number(opts.queueAhead);
  const isCurrent =
    !!id &&
    ((cp && String(cp.clip) === id && Number(cp.ep) === ep) ||
      (String(cur.clip || "") === id && Number(cur.ep || cur.episode || 0) === ep));
  const waiting = !isCurrent && jobs.length > 0;
  const nSteps = CLIP_STEPS.length || 6;

  if (waiting) {
    const aheadN = Number.isFinite(ahead) && ahead >= 0 ? ahead : null;
    const bits = [`本片 ${id || "—"}`, "排队等待"];
    if (aheadN != null) bits.push(`前方 ${aheadN} 步`);
    bits.push(`本片待跑 ${jobs.length} 步`);
    const head = prog.current || {};
    if (head.clip && head.clip !== "*") {
      bits.push(`当前 ${head.clip}·${CLIP_STEP_LABEL[head.step] || head.step || ""}`);
    }
    return {
      pct: 0,
      step: "",
      stepLabel: "排队等待",
      status: "waiting",
      isCurrent: false,
      waiting: true,
      queueJobs: jobs.length,
      queueAhead: aheadN,
      steps: CLIP_STEPS.map((s) => ({
        id: s,
        label: CLIP_STEP_LABEL[s] || s,
        state: "todo",
      })),
      text: bits.filter(Boolean).join(" · "),
    };
  }

  let step = "";
  if (isCurrent && cp?.step) step = String(cp.step);
  else if (isCurrent && cur.step) step = String(cur.step);
  else if (jobs[0]?.step) step = String(jobs[0].step);

  const idx = CLIP_STEPS.indexOf(step);
  // 已完成步数 = 当前步之前；当前步计半格 → pct 随 CLIP_STEPS 推进
  let pct = 0;
  if (idx >= 0) {
    pct = Math.round((100 * (idx + 0.5)) / nSteps);
  } else if (isCurrent && cp?.pct != null && Number.isFinite(Number(cp.pct))) {
    pct = Math.round(Number(cp.pct));
  } else if (isCurrent) {
    pct = 4;
  }
  // 与后端 CLIP_STEP_PCT 对齐取较大值，避免回退
  const band = Number(CLIP_STEP_PCT[step]);
  if (Number.isFinite(band) && band > pct) pct = band;
  pct = Math.max(0, Math.min(99, Math.round(pct)));

  const stepLabel = CLIP_STEP_LABEL[step] || step || (isCurrent ? "生成中" : "—");
  const steps =
    (cp?.steps && isCurrent ? cp.steps : null) ||
    CLIP_STEPS.map((s, i) => ({
      id: s,
      label: CLIP_STEP_LABEL[s] || s,
      state: idx < 0 ? "todo" : i < idx ? "done" : i === idx ? "current" : "todo",
    }));

  const st = String(cl.status || "").trim() || (isCurrent ? "running" : "queued");
  const bits = [`本片 ${id || "—"}`, st, stepLabel];
  if (isCurrent) bits.push("进行中");
  bits.push(`${pct}%`);

  return {
    pct,
    step,
    stepLabel,
    status: st,
    isCurrent,
    waiting: false,
    queueJobs: jobs.length,
    steps,
    text: bits.join(" · "),
  };
}

export function clipRiskTags(clip) {
  const sh = clip?.shot || clip || {};
  const b = clip?.asset_bind || {};
  const fr = String(sh.framing || clip.framing || "");
  const shotClass = framingShotClass(fr);
  const wide = shotClass === "wide";
  // 中景/全景/远景：不因陈旧 is_closeup/mouth_closeup 打高危
  const frBlob = fr;
  const mouthFlag = !!(sh.mouth_closeup || b.mouth_closeup);
  const eyeFlag = !!(sh.blink_shot || b.blink_shot);
  const mouth =
    !wide && (mouthFlag || (/嘴|口型|mouth/i.test(frBlob) && shotClass !== ""));
  const eye = !wide && (eyeFlag || (/眼|眨眼|eye|blink/i.test(frBlob) && /特写|近景|close/i.test(fr)));
  const extreme = shotClass === "ecu" || /大特写|extreme\s*close|\bECU\b/i.test(fr);
  const closeup =
    !wide &&
    (shotClass === "cu" ||
      shotClass === "mcu" ||
      extreme ||
      mouth ||
      eye ||
      (!shotClass && !!(sh.is_closeup || b.is_closeup) && /特写|close.?up|\bCU\b|近景/i.test(fr)));

  const tags = [];
  // 高危（原「限」）：仅真实特写档 · 大特写/嘴/眼；中景走 LTX 不打高危
  if (extreme) tags.push({ id: "ecu", label: "高危·大特写", tone: "danger" });
  if (mouth && (shotClass === "cu" || shotClass === "ecu" || shotClass === "mcu")) {
    tags.push({ id: "mouth", label: "高危·嘴", tone: "danger" });
  }
  if (eye && (shotClass === "cu" || shotClass === "ecu" || shotClass === "mcu")) {
    tags.push({ id: "eye", label: "高危·眼", tone: "danger" });
  }
  if (closeup && !extreme && !mouth && !eye && (shotClass === "cu" || shotClass === "mcu")) {
    tags.push({ id: "cu", label: shotClass === "mcu" ? "近景" : "特写", tone: "warn" });
  }

  if (clip?.needs_rerender) tags.push({ id: "rerender", label: "须重渲", tone: "danger" });
  if (b.ok === false) tags.push({ id: "bind", label: "缺绑", tone: "danger" });
  return tags;
}

export function isCloseupClip(clip) {
  const sh = clip?.shot || clip || {};
  const fr = String(sh.framing || clip?.framing || "");
  if (framingShotClass(fr) === "wide") return false;
  const tags = clipRiskTags(clip);
  if (tags.some((t) => ["cu", "ecu", "mouth", "eye"].includes(t.id))) return true;
  const sc = framingShotClass(fr);
  return sc === "cu" || sc === "ecu" || sc === "mcu";
}

export function isHighRiskCloseup(clip) {
  // 仅大特写/嘴/眼红标触发 Hunyuan 建议；普通「特写/近景」橙标不弹 Hunyuan 横幅
  return clipRiskTags(clip).some((t) => ["ecu", "mouth", "eye"].includes(t.id));
}

/** 集/片状态汉化 */
export const EP_STATUS_ZH = {
  planned: "已规划",
  planning: "规划中",
  script: "剧本",
  ready: "待生成",
  generating: "生成中",
  storyboarded: "已分镜",
  voiced: "已配音",
  rendered: "已成片",
  approved: "已通过",
  assembled: "已合集",
  done: "完成",
  error: "出错",
  failed: "失败",
};

export function epStatusZh(st) {
  const s = String(st || "").trim();
  if (!s || s === "—") return "—";
  return EP_STATUS_ZH[s] || EP_STATUS_ZH[s.toLowerCase()] || (/^[a-z_]+$/i.test(s) ? "进行中" : s);
}

const FLUX_SHELL_TOKENS = new Set([
  "high detail",
  "consistent character identity",
  "flux still frame",
  "still frame for flux",
  "cinematic shot",
  "cinematic close-up",
  "cinematic closeup",
  "closed mouth",
  "lips sealed",
  "eyes open",
  "neutral expression",
  "mouth detail",
  "eye detail",
  "high quality",
  "masterpiece",
  "best quality",
  "8k",
  "ultra detailed",
]);

const FRAMING_EN = {
  大特写: "extreme close-up",
  特写: "close-up",
  近景: "close medium shot",
  中近景: "medium close-up",
  中景: "medium shot",
  中全景: "medium wide shot",
  全景: "full shot",
  远景: "wide shot",
  大远景: "extreme wide shot",
};

/** 空壳：空/过短/只剩通用词缀 */
export function isShellFluxPrompt(text) {
  const raw = String(text || "").trim();
  if (!raw) return true;
  const parts = raw
    .split(/[,;|/]+/)
    .map((p) => p.trim().toLowerCase())
    .filter(Boolean);
  if (!parts.length) return true;
  const substance = parts.filter(
    (p) => !FLUX_SHELL_TOKENS.has(p) && !/^cinematic\s+\w[\w\s-]*$/i.test(p)
  );
  const joined = substance.join(" ").trim();
  if (!joined) return true;
  if (joined.length < 24 && !/[\u4e00-\u9fff]/.test(joined)) {
    if (/^(extreme\s+)?(close-?up|medium|full|wide)\s*(shot)?$/i.test(joined)) return true;
  }
  return false;
}

function framingEn(framing) {
  const fr = String(framing || "").trim();
  if (!fr) return "cinematic medium shot";
  for (const [zh, en] of Object.entries(FRAMING_EN)) {
    if (fr.includes(zh)) return en;
  }
  if (/[a-zA-Z]/.test(fr)) return /shot|close/i.test(fr) ? fr : `cinematic ${fr}`;
  return `cinematic shot (${fr})`;
}

function castNamesOf(clip) {
  const sh = clip?.shot || clip || {};
  const raw = sh.cast || clip?.cast || [];
  if (typeof raw === "string") {
    return raw.split(/[,，、/\s]+/).map((s) => s.trim()).filter(Boolean);
  }
  if (Array.isArray(raw)) {
    return raw
      .map((x) => (typeof x === "object" ? String(x?.name || x?.id || "").trim() : String(x || "").trim()))
      .filter(Boolean);
  }
  return [];
}

function framingZh(framing) {
  const fr = String(framing || "").trim();
  if (!fr) return "中景";
  for (const zh of ["大特写", "特写", "近景", "中近景", "中景", "中全景", "全景", "远景", "大远景"]) {
    if (fr.includes(zh)) return zh;
  }
  return fr;
}

/** 前端下发框：去掉汉字，避免看起来像中文直接喂 Flux/Comfy。 */
export function stripCjkPrompt(s) {
  return String(s || "")
    .replace(/[\u4e00-\u9fff]+/g, " ")
    .replace(/[，。；：、！？「」『』（）【】]/g, " ")
    .replace(/\s{2,}/g, " ")
    .replace(/\s+,/g, ",")
    .replace(/,\s*,+/g, ",")
    .replace(/^[\s,]+|[\s,]+$/g, "");
}

/**
 * 分镜英文视觉 Prompt（中文画面→英文；+景别·情绪·闭嘴首帧）。
 * 禁止空壳；已有非空壳英文则保留。opts: { styleLabel, styleSuffix, force, cast, location }
 */
export function suggestFluxPrompt(clip, opts = {}) {
  const sh = clip?.shot || clip || {};
  const existing = String(sh.flux_prompt_en || sh.flux_prompt || clip?.flux_prompt || "").trim();
  if (
    existing &&
    !opts.force &&
    !isShellFluxPrompt(existing) &&
    !/[\u4e00-\u9fff]/.test(existing)
  ) {
    return existing;
  }

  const visual = String(sh.visual || clip?.visual || clip?.action || "").trim();
  const framing = String(sh.framing || clip?.framing || "").trim();
  const emotion = String(sh.emotion || clip?.emotion || "").trim();
  const dialogue = String(sh.dialogue || clip?.dialogue || "").trim();
  const location = String(
    opts.location || sh.location || clip?.location || clip?.scene_title || ""
  ).trim();
  const cast = Array.isArray(opts.cast) && opts.cast.length ? opts.cast : castNamesOf(clip);
  const closeup = isCloseupClip(clip);
  const styleLabel = String(opts.styleLabel || "").trim();
  const styleSuffix = String(opts.styleSuffix || "").trim();

  const bits = [];
  bits.push(`${framingEn(framing)} cinematic still`);
  // 角色名可保留（身份锚点）；其余字段去汉字，避免整段中文下发
  if (cast.length) bits.push(`cast: ${cast.slice(0, 4).join(", ")}`);
  const actionEn = stripCjkPrompt(visual);
  if (actionEn) bits.push(`action: ${actionEn}`);
  else if (dialogue) {
    const dlgEn = stripCjkPrompt(dialogue) || "spoken line";
    bits.push(`action: character reacts, subtext "${dlgEn.slice(0, 60)}"`);
  } else bits.push("action: clear subject, readable spatial relation");
  const locEn = stripCjkPrompt(location) || location;
  // 场景名可保留专名；若全是汉字则用 generic office/interior
  if (location) {
    bits.push(`location: ${/[\u4e00-\u9fff]/.test(location) && !stripCjkPrompt(location) ? "scene interior" : locEn || "scene interior"}`);
  }
  const moodEn = stripCjkPrompt(emotion);
  if (moodEn) bits.push(`mood: ${moodEn}`);
  const blob = `${framing} ${visual} ${emotion}`;
  if (!/光|影|灯|夜|雨|晨|昏|neon|light|shadow/i.test(blob)) bits.push("natural lighting");
  if (closeup) bits.push("neutral expression, closed mouth, eyes open, still first frame");
  else bits.push("closed mouth first frame, stable pose");
  if (styleLabel) {
    const sl = stripCjkPrompt(styleLabel);
    if (sl) bits.push(sl);
  }
  const suffixEn = stripCjkPrompt(styleSuffix);
  if (suffixEn && !bits.join(", ").includes(suffixEn)) bits.push(suffixEn);
  bits.push("no Chinese text, no watermark, no ghosting");
  // 不整段 strip：保留 cast 专名；仅清洗各非-cast 字段已在上面完成
  return bits.filter(Boolean).join(", ");
}

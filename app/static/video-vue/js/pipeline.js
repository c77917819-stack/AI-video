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
      return densified || confirmed || hasEps || inventoryReady;
    case "episodes":
    case "episode":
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
  const n = Math.max(1, Math.min(60, Number(epN) || 1));
  return Array.from({ length: n }, (_, i) => i + 1);
}

function framingShotClassLite(framing) {
  const fr = String(framing || "").trim();
  const head = fr.split(/[，,、/|]/)[0].trim();
  if (/大特写|extreme\s*close|\bECU\b/i.test(head)) return "ecu";
  if (/^(特写|近景特写)/i.test(head) || /close[\s-]?up|\bCU\b/i.test(head)) return "cu";
  if (/^(近景|中近景)/i.test(head)) return "mcu";
  if (/^(中景|中全景|全景|远景|大远景)/i.test(head) || /medium(\s+wide)?\s*shot|wide\s*shot/i.test(head)) {
    return "wide";
  }
  if (fr.includes("中景") || fr.includes("全景") || fr.includes("远景")) return "wide";
  if (fr.includes("大特写")) return "ecu";
  if (fr.includes("特写")) return "cu";
  return "";
}

export function clipRiskTags(clip) {
  const sh = clip?.shot || clip || {};
  const b = clip?.asset_bind || {};
  const fr = String(sh.framing || clip.framing || "");
  const shotClass = framingShotClassLite(fr);
  const wide = shotClass === "wide";
  const tags = [];
  // 中景/全景：不因陈旧 is_closeup/mouth 打高危
  if (!wide && (shotClass === "ecu" || /大特写/i.test(fr))) {
    tags.push({ id: "ecu", label: "高危·大特写", tone: "danger" });
  } else if (!wide && (sh.mouth_closeup || b.mouth_closeup) && (shotClass === "cu" || shotClass === "ecu" || shotClass === "mcu")) {
    tags.push({ id: "mouth", label: "高危·嘴", tone: "danger" });
  } else if (!wide && (sh.blink_shot || b.blink_shot) && (shotClass === "cu" || shotClass === "ecu" || shotClass === "mcu")) {
    tags.push({ id: "eye", label: "高危·眼", tone: "danger" });
  } else if (!wide && (shotClass === "cu" || shotClass === "mcu")) {
    tags.push({ id: "cu", label: shotClass === "mcu" ? "近景" : "特写", tone: "warn" });
  }
  if (clip?.needs_rerender) tags.push({ id: "rerender", label: "须重渲", tone: "danger" });
  if (b.ok === false) tags.push({ id: "bind", label: "缺绑", tone: "danger" });
  return tags;
}

export const PAGES = [
  { id: "purify", label: "提纯" },
  { id: "cast", label: "定妆" },
  { id: "assets", label: "素材库" },
  { id: "episodes", label: "集列表" },
  { id: "export", label: "导出" },
];

export const FLOW = [
  { id: "purify", label: "①提纯" },
  { id: "cast", label: "②定妆" },
  { id: "bind", label: "③对镜·分镜" },
  { id: "render", label: "④成片" },
];

export function pageToFlow(page) {
  if (page === "purify") return "purify";
  if (page === "cast" || page === "assets") return "cast";
  if (page === "episodes") return "bind";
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
    purify: confirmed,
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

async function parseError(res) {
  let detail = res.statusText || "请求失败";
  try {
    const data = await res.json();
    detail = data.detail || data.message || data.error || detail;
    if (Array.isArray(detail)) detail = detail.map((d) => d.msg || JSON.stringify(d)).join("; ");
  } catch (_) {}
  return String(detail);
}

export async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    ...opts,
  });
  if (!res.ok) throw new Error(await parseError(res));
  if (res.status === 204) return null;
  const ct = res.headers.get("content-type") || "";
  if (ct.includes("application/json")) return res.json();
  return res.text();
}

export async function waitJob(novelId, { timeoutMs = 45 * 60 * 1000 } = {}) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeoutMs) {
    const novel = await api(`/api/novels/${novelId}`);
    const run = novel?.run || {};
    if (!run.job_alive && run.status !== "running" && run.status !== "purifying") {
      if (run.status === "error") throw new Error(run.error || run.message || "任务失败");
      return novel;
    }
    await new Promise((r) => setTimeout(r, 1200));
  }
  throw new Error("任务等待超时");
}

export function assetUrl(novelId, rel) {
  if (!rel) return "";
  if (/^https?:\/\//.test(rel) || rel.startsWith("/")) return rel;
  return `/api/novels/${novelId}/video/file?path=${encodeURIComponent(rel)}`;
}

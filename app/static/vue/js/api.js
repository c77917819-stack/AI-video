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
    // Prefer video endpoint: attaches job_alive and heals stale purifying/running.
    let video = null;
    try {
      video = await api(`/api/novels/${novelId}/video`);
    } catch (_) {
      video = null;
    }
    const novel = await api(`/api/novels/${novelId}`);
    const run = novel?.run || {};
    const alive = video?.job_alive === true || run.job_alive === true;
    // Job thread gone → stop waiting (do not hang on stale run.status=running/purifying).
    if (!alive) {
      if (run.status === "error" || video?.project?.status === "error") {
        throw new Error(run.error || run.message || video?.progress?.error || "任务失败");
      }
      return novel;
    }
    await new Promise((r) => setTimeout(r, 1200));
  }
  throw new Error("任务等待超时");
}

export function assetUrl(novelId, rel) {
  if (!rel) return "";
  if (/^https?:\/\//.test(rel) || rel.startsWith("/")) return rel;
  const enc = String(rel).split("/").map(encodeURIComponent).join("/");
  return `/api/novels/${novelId}/video/asset/${enc}?t=${Date.now()}`;
}

/** Strip chain-of-thought / think blocks for consult UI (never show reasoning). */
export function cleanChatText(s) {
  let t = String(s ?? "");
  // Complete think / reasoning fences
  t = t.replace(/<think>[\s\S]*?<\/think>/gi, "");
  t = t.replace(/<\/?redacted_reasoning>/gi, "");
  t = t.replace(/```(?:thinking|reasoning|thought)[\s\S]*?```/gi, "");
  // Unclosed think while streaming — hide from opener onward
  const openThink = t.search(/<think>/i);
  if (openThink >= 0) t = t.slice(0, openThink);
  // Chinese / English CoT labels (line or prefix)
  t = t.replace(/^\s*本轮：\s*联网摘要\s*→\s*创意分析\s*→\s*答复\s*/u, "");
  t = t.replace(/^\s*本轮：\s*创意分析\s*→\s*答复\s*/u, "");
  t = t.replace(/(^|\n)\s*(?:思考过程|思维链|推理过程|内部思考|Chain of Thought|Reasoning)\s*[:：][\s\S]*?(?=\n\s*\n|$)/gi, "$1");
  t = t.replace(/\uFFFD+/g, "");
  t = t.replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F]/g, "");
  return t.trimStart();
}

/** SSE chat stream; onToken / onDone / onError / onTyping / onMeta（豆包式逐字） */
export async function streamChat(message, images = [], hooks = {}) {
  const payloadImages = (images || [])
    .filter((x) => x && x.data)
    .map((x) => ({ name: x.name || "image.png", mime: x.mime || "image/png", data: x.data }));
  const body = { message, images: payloadImages };
  const res = await fetch("/api/chat/message/stream", {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(body),
    cache: "no-store",
  });
  if (!res.ok || !res.body) {
    const data = await res.json().catch(() => ({}));
    throw new Error(
      typeof data.detail === "string" ? data.detail : data.detail ? JSON.stringify(data.detail) : res.statusText
    );
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buf = "";
  let gotToken = false;
  let gotDone = false;
  let chat = null;

  const dispatch = (evt) => {
    if (!evt || typeof evt !== "object") return;
    const kind = evt.event || "";
    if (kind === "token" && evt.text) {
      gotToken = true;
      hooks.onToken?.(evt.text);
    } else if (kind === "done") {
      gotDone = true;
      chat = evt.chat || null;
      hooks.onDone?.(chat);
    } else if (kind === "error") {
      throw new Error(evt.message || "对话失败");
    } else if (kind === "typing" || kind === "ping") {
      hooks.onTyping?.(evt);
    } else if (kind === "meta") {
      hooks.onMeta?.(evt);
      if (evt.typing) hooks.onTyping?.(evt);
    }
  };

  const consumeFrame = (frame) => {
    for (let raw of String(frame || "").split("\n")) {
      raw = raw.replace(/\r$/, "").trim();
      if (!raw || raw.startsWith(":") || !raw.startsWith("data:")) continue;
      try {
        dispatch(JSON.parse(raw.slice(5).trim()));
      } catch (_) {
        /* ignore incomplete JSON */
      }
    }
  };

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    while (true) {
      const sep = buf.indexOf("\n\n");
      if (sep < 0) break;
      consumeFrame(buf.slice(0, sep));
      buf = buf.slice(sep + 2);
    }
  }
  if (buf.trim()) consumeFrame(buf);

  if (!gotToken && !gotDone) throw new Error("流式无内容");
  return { gotToken, chat };
}

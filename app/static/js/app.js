(() => {
  let novels = [];
  let chat = null;
  let current = null;
  let tab = "status";
  let selectedChapter = null;
  let progressTimer = null;
  let progressLog = [];
  let jobWaiting = false;
  let streamEs = null;
  let streamSeq = 0;
  let streamNovelId = null;
  let videoState = null;
  let inVideoStudio = false;
  let videoSelectedEp = null; // 切片详情集号
  let videoSelectedClipId = null; // 切片详情当前选中片
  let videoStudioView = "purify"; // purify | cast | assets | episodes | detail | export
  let videoLibraryCache = null;
  let videoPageHistory = []; // stack of prior pages for ← 返回
  /** 提纯页未保存草稿：避免重渲染把输入冲回旧锁定值 */
  let videoPlanDraft = null; // { episode_count, episode_min, note } | null
  /** 全链路：A分集→B分片→确认→定妆→对镜分镜→成片 */
  const VIDEO_FLOW_STEPS = [
    { id: "purify", label: "①提纯", library: false },
    { id: "cast", label: "②定妆", library: true },
    { id: "bind", label: "③对镜·分镜", library: true },
    { id: "render", label: "④成片", library: false },
  ];
  const VIDEO_PIPE_LABEL = {
    outline: "A·分集",
    slice: "B·分片",
    confirm: "确认设定",
    cast: "定妆",
    queue: "成片队列",
    done: "完成",
  };
  const VIDEO_PAGES = [
    ["purify", "①提纯"],
    ["cast", "②定妆入库"],
    ["assets", "素材库"],
    ["episodes", "③对镜·分镜·成片"],
    ["export", "导出"],
  ];
  const VIDEO_PAGE_BACK = {
    purify: null,
    cast: "purify",
    assets: "cast",
    episodes: "assets",
    export: "episodes",
    detail: "episodes",
  };
  let castRefPollTimer = null;
  let castRefRefreshing = false;
  const LONG_ACTS = new Set([
    "autorun",
    "resume",
    "writebook",
    "writebook-resume",
    "shortstory",
    "review-range",
    "review-book",
    "rewrite-all",
    "rewrite-all-resume",
    "video-director",
    "video-confirm",
    "video-queue",
  ]);

  const $ = (id) => document.getElementById(id);
  const status = (text, kind = "") => {
    // Never toast huge truncated model dumps
    if (typeof text === "string" && text.length > 220) {
      text = text.slice(0, 200).replace(/\s+/g, " ") + "…";
    }
    $("status").textContent = text;
    $("status").className = kind;
  };
  const esc = (s) =>
    String(s ?? "").replace(/[&<>"']/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])
    );

  function ideaHasContent(idea) {
    if (!idea || typeof idea !== "object") return false;
    if (idea.core_conflict || idea.recommended_route || idea.audience) return true;
    if (Array.isArray(idea.hooks) && idea.hooks.length) return true;
    if (Array.isArray(idea.routes) && idea.routes.length) return true;
    return Object.keys(idea).some((k) => {
      const v = idea[k];
      if (v == null || v === "") return false;
      if (Array.isArray(v)) return v.length > 0;
      if (typeof v === "object") return Object.keys(v).length > 0;
      return true;
    });
  }

  function architectureHasContent(arch) {
    if (!arch || typeof arch !== "object") return false;
    if (arch.core_seed || arch.style_notes || arch.tone || arch.ending || arch.theme) return true;
    if (arch.world && (arch.world.setting || (arch.world.rules || []).length)) return true;
    if (Array.isArray(arch.characters) && arch.characters.length) return true;
    return Object.keys(arch).some((k) => {
      const v = arch[k];
      if (v == null || v === "") return false;
      if (Array.isArray(v)) return v.length > 0;
      if (typeof v === "object") return Object.keys(v).length > 0;
      return true;
    });
  }

  /** 设定页始终拼出 idea + architecture（短篇可回落 short_story） */
  function resolveIdeaArch(novel) {
    const n = novel || {};
    let idea = n.idea && typeof n.idea === "object" ? { ...n.idea } : {};
    let arch = n.architecture && typeof n.architecture === "object" ? { ...n.architecture } : {};
    const ss = n.short_story && typeof n.short_story === "object" ? n.short_story : null;
    if (ss) {
      if (!idea.core_conflict && ss.premise) idea.core_conflict = ss.premise;
      if (!idea.theme && ss.theme) idea.theme = ss.theme;
      if ((!idea.hooks || !idea.hooks.length) && Array.isArray(ss.beats) && ss.beats.length) {
        idea.hooks = ss.beats.slice(0, 6);
      }
      if (!arch.core_seed) arch.core_seed = ss.premise || "";
      if (!arch.style_notes && ss.tone) arch.style_notes = ss.tone;
      if (!arch.tone && ss.tone) arch.tone = ss.tone;
      if (!arch.ending && ss.ending) arch.ending = ss.ending;
      if (!arch.theme && ss.theme) arch.theme = ss.theme;
      if (!arch.world) arch.world = {};
      if (!arch.world.setting && ss.setting) arch.world.setting = ss.setting;
      if ((!arch.characters || !arch.characters.length) && Array.isArray(ss.characters)) {
        arch.characters = ss.characters;
      }
      if (ss.target_words) arch.target_words = ss.target_words;
      if (ss.chapter_count || (ss.chapter_plan || []).length) {
        arch.chapter_count = ss.chapter_count || ss.chapter_plan.length;
      }
      if (ss.chapter_note) arch.chapter_note = ss.chapter_note;
    }
    return { idea, arch, shortStory: ss };
  }

  function formatIdeaPreview(idea) {
    const lines = [];
    if (idea.hooks?.length) lines.push("钩子：\n" + idea.hooks.map((h) => "· " + h).join("\n"));
    if (idea.recommended_route) lines.push("推荐路线：" + idea.recommended_route);
    if (idea.routes?.length) {
      lines.push(
        "路线：\n" +
          idea.routes
            .map((r) => `· ${r.name || ""}：${r.summary || ""}（${r.tone || ""}）`)
            .join("\n")
      );
    }
    if (idea.risks?.length) lines.push("风险：\n" + idea.risks.map((r) => "· " + r).join("\n"));
    return lines.join("\n\n") || JSON.stringify(idea, null, 2);
  }

  function formatArchPreview(arch, compass) {
    const world = arch.world || {};
    const lines = [];
    if (arch.style_notes) lines.push("风格：" + arch.style_notes);
    if (world.setting) lines.push("舞台：" + world.setting);
    if (world.rules?.length) lines.push("规则：\n" + world.rules.map((r) => "· " + r).join("\n"));
    if (arch.characters?.length) {
      lines.push(
        "人物：\n" +
          arch.characters
            .map((c) => `· ${c.name || ""}（${c.role || ""}）`)
            .join("\n")
      );
    }
    if (compass?.ending) lines.push("终局方向：" + compass.ending);
    return lines.join("\n\n") || JSON.stringify(arch, null, 2);
  }

  function formatApiDetail(detail) {
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      return detail
        .map((e) => {
          if (typeof e === "string") return e;
          const loc = (e.loc || []).filter((x) => x !== "body" && x !== "query");
          const field = loc[loc.length - 1] || "";
          if (field === "words_per_chapter") {
            return `「每章字数」须在 800～5000（这是正文目标字数，不是章数）。当前：${e.input}`;
          }
          return e.msg || JSON.stringify(e);
        })
        .join("；");
    }
    if (detail && typeof detail === "object") return JSON.stringify(detail);
    return String(detail || "请求失败");
  }

  /** 读「每章字数」：禁止把章数误写入；默认 1800，最小 800。 */
  function readWordsPerChapter() {
    const el = $("words-per-chapter");
    const bookEl = $("book-chapters");
    const autoEl = $("auto-count");
    const raw = Number(el?.value);
    const bookCh = Number(bookEl?.value);
    const autoCh = Number(autoEl?.value);
    if (!Number.isFinite(raw)) {
      throw new Error("「每章字数」请填写数字，默认 1800，最少 800（正文目标字数，不是章数）。");
    }
    if (raw < 800) {
      let tip = `「每章字数」至少 800（建议 1500–2000）。当前填了 ${raw}`;
      if (raw === bookCh || raw === autoCh || (raw >= 1 && raw <= 200)) {
        tip += "，像是「章数」——请改到「全书目标章数 / 连写章数」，字数栏请填例如 1800。";
      } else {
        tip += "。";
      }
      throw new Error(tip);
    }
    if (raw > 5000) {
      throw new Error(`「每章字数」不能超过 5000（当前 ${raw}）。`);
    }
    return Math.round(raw);
  }

  async function api(path, options = {}) {
    let res;
    try {
      res = await fetch(path, {
        headers: { "Content-Type": "application/json" },
        ...options,
      });
    } catch (err) {
      throw new Error("连不上写作服务（网络中断或面板未启动），请刷新后重试");
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(formatApiDetail(data.detail) || res.statusText || "请求失败");
    }
    return data;
  }

  function shortModelName(raw) {
    let s = String(raw || "").trim();
    // 误把 base_url 填进模型名时，不展示成「链接」
    if (/^https?:\/\//i.test(s) || s.includes("/v1")) return "";
    s = s.replace(/:latest$/i, "");
    return s;
  }

  function syncModelChip(extra = {}) {
    const chip = $("model-chip");
    if (!chip) return;
    const model = shortModelName($("model")?.value) || shortModelName(extra.model) || "";
    const review = shortModelName($("review-model")?.value);
    const connected = extra.connected;
    if (connected === false) {
      chip.textContent = model ? `${model} · 未连通` : "模型未连接";
      chip.classList.toggle("is-offline", true);
      chip.classList.toggle("is-online", false);
      chip.title = extra.error || "Ollama / 模型接口不可用";
      return;
    }
    if (!model) {
      chip.textContent = connected ? "未选择模型" : "模型加载中…";
      chip.classList.toggle("is-offline", !connected);
      chip.classList.toggle("is-online", !!connected);
      chip.title = "";
      return;
    }
    const label = review && review !== model ? `${model} / 审校:${review}` : model;
    chip.textContent = connected === true ? label : `${label} · 检测中`;
    chip.classList.toggle("is-online", connected === true);
    chip.classList.toggle("is-offline", connected === false);
    chip.title = connected === true ? "本地模型已连接" : "正在检测模型连接…";
  }

  async function refreshModelStatus() {
    const configured = shortModelName($("model")?.value) || "novel-qwen";
    syncModelChip({ model: configured });
    try {
      const data = await api("/api/models");
      const models = Array.isArray(data?.models) ? data.models : [];
      const list = $("model-list");
      if (list) {
        list.innerHTML = models.map((m) => `<option>${esc(m)}</option>`).join("");
      }
      // 设置里若空或填了 URL，回填可用模型名（优先 novel-qwen）
      const pick =
        models.find((m) => shortModelName(m) === configured) ||
        models.find((m) => /novel-qwen/i.test(String(m))) ||
        models[0] ||
        "";
      if (pick && (!$("model")?.value || !shortModelName($("model").value))) {
        $("model").value = shortModelName(pick) || pick;
      } else if (pick && shortModelName($("model").value) !== shortModelName(pick)) {
        // 保持用户配置的短名；仅当列表含同名前缀时同步 chip
      }
      if ($("model") && !shortModelName($("model").value) && pick) {
        $("model").value = shortModelName(pick) || pick;
      }
      syncModelChip({
        connected: models.length > 0,
        model: shortModelName($("model")?.value) || shortModelName(pick) || configured,
      });
      return models;
    } catch (err) {
      syncModelChip({
        connected: false,
        model: configured,
        error: err.message || "模型列表失败",
      });
      return [];
    }
  }

  function setHashQuiet(next, { replace = false } = {}) {
    const want = next || "#/";
    if (location.hash === want) return;
    if (replace) {
      const url = `${location.pathname}${location.search}${want}`;
      history.replaceState(null, "", url);
      return;
    }
    location.hash = want;
  }

  /** 视频子页 hash：#/book/{id}/video/{purify|cast|library|episodes|episode/N|export} */
  function videoHashFor(bookId, page, ep) {
    const id = bookId || current?.id;
    if (!id) return "";
    let seg = page || "purify";
    if (seg === "assets") seg = "library";
    if (seg === "detail") {
      const n = Number(ep || videoSelectedEp || 0);
      if (n > 0) return `#/book/${id}/video/episode/${n}`;
      return `#/book/${id}/video/episodes`;
    }
    if (!["purify", "cast", "library", "episodes", "export"].includes(seg)) seg = "purify";
    return `#/book/${id}/video/${seg}`;
  }

  function parseVideoHash(hash) {
    const h = String(hash || location.hash || "");
    const m = h.match(
      /^#\/book\/([a-zA-Z0-9]+)\/video(?:\/(purify|cast|library|assets|episodes|export|episode)(?:\/(\d+))?)?\/?$/
    );
    if (!m) return null;
    let page = m[2] || "purify";
    const ep = m[3] ? Number(m[3]) : null;
    if (page === "assets") page = "library";
    if (page === "episode") {
      return { id: m[1], page: "detail", ep: ep && ep > 0 ? ep : null };
    }
    const view = page === "library" ? "assets" : page;
    return { id: m[1], page: view, ep: null };
  }

  function syncVideoHash({ push = true } = {}) {
    if (!current?.id || !inVideoStudio) return;
    const want = videoHashFor(current.id, videoStudioView, videoSelectedEp);
    if (!want || location.hash === want) return;
    setHashQuiet(want, { replace: !push });
  }

  function showHome() {
    stopWatchRun();
    stopStream();
    stopCastRefPoll();
    current = null;
    selectedChapter = null;
    inVideoStudio = false;
    videoState = null;
    $("home").classList.remove("hidden");
    $("desk").classList.remove("open");
    if ($("video-studio")) {
      $("video-studio").hidden = true;
      $("video-studio").classList.remove("open");
    }
    $("view-tag").textContent = "妙笔生影 · 对话开书";
    if ($("task-progress")) $("task-progress").hidden = true;
    renderBooks();
    renderChat();
    setHashQuiet("#/");
  }

  function showDesk({ syncHash = true } = {}) {
    stopCastRefPoll();
    inVideoStudio = false;
    $("home").classList.add("hidden");
    $("desk").classList.add("open");
    if ($("video-studio")) {
      $("video-studio").hidden = true;
      $("video-studio").classList.remove("open");
    }
    $("view-tag").textContent = current.meta.title || "写作中";
    syncBookTitleUI();
    const committed = (current.chapters || []).filter((c) => c.status === "committed").length;
    const fmt = (current.meta.format || "serial") === "short_story" ? "短篇" : "连载";
    $("book-meta").textContent = `${fmt} · ${current.meta.genre} · 定稿 ${committed}/${(current.chapters || []).length}`;
    renderBookCover();
    renderVideoEntry();
    renderChapters();
    renderToolbar();
    renderPanel();
    renderContext();
    renderProgress(current.run);
    maybeWatchRun();
    if (syncHash && current?.id) setHashQuiet(`#/book/${current.id}`);
  }

  function syncBookTitleUI(title) {
    if (!current) return;
    const t = (title != null ? title : current.meta?.title) || "";
    const display = t || "未命名";
    if ($("book-title")) $("book-title").textContent = display;
    if ($("view-tag") && $("desk")?.classList.contains("open") && !inVideoStudio) {
      $("view-tag").textContent = t || "写作中";
    }
    const input = $("book-title-input");
    if (input && document.activeElement !== input) input.value = t;
  }

  async function saveBookTitleManual() {
    if (!current) return;
    const title = ($("book-title-input")?.value || "").trim();
    if (!title) {
      status("请先填写书名", "err");
      return;
    }
    status("正在保存书名…");
    const res = await api(`/api/novels/${current.id}/title`, {
      method: "POST",
      body: JSON.stringify({ title, ai: false }),
    });
    current = res.novel || current;
    if (res.title && current.meta) current.meta.title = res.title;
    syncBookTitleUI(res.title);
    renderPanel();
    status(`书名已改为《${res.title}》`, "ok");
    refreshBooks().catch(() => {});
  }

  async function saveBookTitleAi() {
    if (!current) return;
    const note = window.prompt("AI 改名偏好（可留空）", "") ?? "";
    status("AI 正在起名…");
    const res = await api(`/api/novels/${current.id}/title`, {
      method: "POST",
      body: JSON.stringify({ ai: true, apply: true, note: note.trim() }),
    });
    current = res.novel || current;
    if (res.title && current.meta) current.meta.title = res.title;
    syncBookTitleUI(res.title);
    renderPanel();
    const alts = (res.alternatives || []).filter(Boolean).slice(0, 4);
    const hint = $("book-title-hint");
    if (hint) {
      hint.textContent = alts.length
        ? `已采用《${res.title}》 · 备选：${alts.join(" / ")}`
        : res.rationale || `已采用《${res.title}》`;
    }
    status(`AI 书名：《${res.title}》`, "ok");
    refreshBooks().catch(() => {});
  }

  function coverUrl(novelId, cover) {
    if (!cover) return "";
    const enc = String(cover)
      .split("/")
      .map((p) => encodeURIComponent(p))
      .join("/");
    return `/api/novels/${novelId}/video/asset/${enc}?t=${Date.now()}`;
  }

  function renderBookCover() {
    const wrap = $("book-cover-wrap");
    const img = $("book-cover");
    if (!wrap || !img || !current) return;
    const cover = current.meta?.video?.cover || "";
    if (cover) {
      wrap.hidden = false;
      img.src = coverUrl(current.id, cover);
    } else {
      wrap.hidden = true;
      img.removeAttribute("src");
    }
  }

  function renderVideoEntry() {
    const row = $("video-entry-row");
    if (!row || !current) return;
    const isShort = (current.meta?.format || "") === "short_story";
    if (!isShort) {
      row.innerHTML = `<button type="button" class="ghost" disabled title="MVP 仅短篇">生成视频</button>
        <span class="muted" style="font-size:12px">仅短篇可做视频</span>`;
      return;
    }
    const has = !!(current.meta?.video?.has_project);
    row.innerHTML = `<button type="button" class="primary" id="open-video">${has ? "编辑视频" : "生成视频"}</button>
      <a class="ghost" id="open-video-vue" style="padding:0.45rem 0.8rem;border:1px solid var(--line,#b7c4cd);border-radius:10px;text-decoration:none;color:inherit" href="/#/book/${encodeURIComponent(current.id)}/video/purify">Vue 工作室</a>`;
    const btn = $("open-video");
    if (btn) btn.onclick = () => openVideoStudio().catch((e) => status(e.message, "err"));
  }

  async function openVideoStudio({ syncHash = true, page = null, ep = null } = {}) {
    if (!current) return;
    if (page) {
      videoStudioView = page === "library" ? "assets" : page;
      if (videoStudioView === "detail") {
        videoSelectedEp = ep != null ? Number(ep) : videoSelectedEp;
      } else if (page) {
        videoSelectedEp = null;
        videoSelectedClipId = null;
      }
    }
    if (!["purify", "cast", "assets", "episodes", "export", "detail"].includes(videoStudioView)) {
      videoStudioView = "purify";
    }
    const want = videoHashFor(current.id, videoStudioView, videoSelectedEp);
    // 已在本工作室且 hash 已对齐：只刷新，避免 hashchange 自跳循环
    if (inVideoStudio && !$("video-studio")?.hidden && location.hash === want) {
      await refreshVideo();
      syncVideoTopNav();
      return;
    }
    const alreadyOpen = inVideoStudio && !$("video-studio")?.hidden;
    if (!alreadyOpen) {
      await api(`/api/novels/${current.id}/video/open`, { method: "POST" });
      videoPageHistory = [];
    }
    inVideoStudio = true;
    $("home").classList.add("hidden");
    $("desk").classList.remove("open");
    $("video-studio").hidden = false;
    $("video-studio").classList.add("open");
    $("view-tag").textContent = "视频工作室";
    $("video-title").textContent = current.meta.title || "未命名";
    if (syncHash) setHashQuiet(want, { replace: !page });
    await refreshVideo();
    syncVideoTopNav();
    maybeWatchRun();
  }

  async function refreshVideo() {
    if (!current) return;
    videoState = await api(`/api/novels/${current.id}/video`);
    const st = videoState?.project?.status || videoState?.progress?.status || "";
    const left = Number(videoState?.progress?.queue_remaining || 0) || 0;
    if (["queued", "running_queue", "purifying"].includes(st) || left > 0 || current?.run?.job_alive) {
      connectStream(current.id);
      maybeWatchRun();
    }
    renderVideoStudio();
  }

  function syncVideoSideChrome() {
    const studio = $("video-studio");
    if (!studio) return;
    // 子路由（定妆/素材/集列表/详情/导出）收起左侧钉栏，只留顶栏导航
    const sub =
      videoStudioView === "cast" ||
      videoStudioView === "assets" ||
      videoStudioView === "episodes" ||
      videoStudioView === "detail" ||
      videoStudioView === "export";
    studio.classList.toggle("video-studio--sub", sub);
    const nav = $("video-top-nav");
    if (!nav) return;
    let desk = nav.querySelector("[data-video-desk]");
    if (sub) {
      if (!desk) {
        desk = document.createElement("button");
        desk.type = "button";
        desk.className = "ghost video-top-desk";
        desk.dataset.videoDesk = "1";
        desk.textContent = "← 回书桌";
        nav.insertBefore(desk, nav.firstChild);
      }
      desk.onclick = () => $("video-back")?.click();
      desk.hidden = false;
    } else if (desk) {
      desk.hidden = true;
    }
  }

  function syncVideoTopNav() {
    const nav = $("video-top-nav");
    if (!nav) return;
    syncVideoSideChrome();
    const active = videoStudioView === "detail" ? "episodes" : videoStudioView;
    nav.querySelectorAll("[data-vpage]").forEach((btn) => {
      const on = btn.dataset.vpage === active;
      btn.classList.toggle("is-on", on);
      btn.classList.toggle("primary", on);
      btn.classList.toggle("ghost", !on);
      btn.setAttribute("aria-current", on ? "page" : "false");
      // 顶栏静态按钮：每次同步时重绑，保证可点跳页
      btn.onclick = () => goVideoPage(btn.dataset.vpage || "purify");
    });
  }

  function goVideoPage(page, { push = true, ep = null } = {}) {
    const next = page || "purify";
    if (push && videoStudioView && videoStudioView !== next) {
      videoPageHistory.push({
        view: videoStudioView,
        ep: videoSelectedEp,
      });
      if (videoPageHistory.length > 40) videoPageHistory.shift();
    }
    videoStudioView = next;
    if (next === "detail") {
      if (ep != null && Number(ep) !== Number(videoSelectedEp)) videoSelectedClipId = null;
      videoSelectedEp = ep != null ? Number(ep) : videoSelectedEp;
    } else {
      videoSelectedEp = null;
      videoSelectedClipId = null;
    }
    const before = location.hash;
    syncVideoHash({ push });
    // hash 变了且 push：交给 hashchange→routeFromHash；否则本地点染
    if (!push || location.hash === before) renderVideoStudio();
  }

  function ensureVideoHashSynced() {
    if (!inVideoStudio || !current?.id) return;
    const want = videoHashFor(current.id, videoStudioView, videoSelectedEp);
    if (want && location.hash !== want) setHashQuiet(want, { replace: true });
  }

  function videoPageBack() {
    // 优先浏览器历史（hash 路由），保证前进/后退与顶栏一致
    const parsed = parseVideoHash(location.hash);
    if (parsed && current?.id === parsed.id) {
      const fallback = VIDEO_PAGE_BACK[videoStudioView];
      if (fallback) {
        goVideoPage(fallback, { push: true });
        return;
      }
      $("video-back")?.click();
      return;
    }
    const prev = videoPageHistory.pop();
    if (prev && prev.view) {
      videoStudioView = prev.view;
      videoSelectedEp = prev.view === "detail" ? prev.ep : null;
      if (prev.view !== "detail") videoSelectedClipId = null;
      syncVideoHash({ push: true });
      renderVideoStudio();
      return;
    }
    const fallback = VIDEO_PAGE_BACK[videoStudioView];
    if (fallback) {
      goVideoPage(fallback, { push: false });
      return;
    }
    // 提纯页：回书桌
    $("video-back")?.click();
  }

  function videoPageHeader(title, { backLabel = "返回" } = {}) {
    return `<header class="video-page-head">
      <button type="button" class="ghost video-page-back" data-video-page-back>← ${esc(backLabel)}</button>
      <div class="video-page-head-copy">
        <p class="video-page-kicker">妙笔生影 · 视频</p>
        <h2 class="video-page-title">${title}</h2>
      </div>
    </header>`;
  }

  function videoFlowStrip(activePage) {
    const map = {
      purify: "purify",
      cast: "cast",
      assets: "cast",
      episodes: "bind",
      detail: "bind",
      export: "render",
    };
    const cur = map[activePage] || "purify";
    const idx = Math.max(
      0,
      VIDEO_FLOW_STEPS.findIndex((s) => s.id === cur)
    );
    // 用项目状态推「已完成」：确认后定妆及之后才算 purify done
    const st = videoState?.project?.status || "";
    const confirmed = !!(
      videoState?.project?.duration?.confirmed ||
      videoState?.project?.render?.confirmed ||
      ["crew", "ready", "queued", "running_queue", "generating", "done"].includes(st)
    );
    const hasLocks = ((videoState?.project?.locks?.characters || []).length || 0) > 0;
    const hasEps = ((videoState?.project?.episodes || []).length || 0) > 0;
    const doneById = {
      purify: confirmed,
      cast: confirmed && (hasLocks || ["ready", "queued", "running_queue", "generating", "done"].includes(st)),
      bind: hasEps && ["ready", "queued", "running_queue", "generating", "done"].includes(st),
      render: st === "done",
    };
    const steps = VIDEO_FLOW_STEPS.map((s, i) => {
      let cls = "is-todo";
      if (i === idx) cls = "is-on is-current";
      else if (doneById[s.id] || i < idx) cls = "is-done";
      const lib = s.library ? `<span class="flow-lib" title="素材库">库</span>` : "";
      const mark = cls.includes("is-done") ? "✓" : cls.includes("is-on") ? "●" : "○";
      return `<li class="video-flow-step ${cls}" data-flow="${s.id}">
        <span class="flow-idx" aria-hidden="true">${mark}</span>
        <span class="flow-label">${esc(s.label)}${lib}</span>
      </li>`;
    }).join("");
    const pct = Number(videoState?.progress?.pipeline_pct);
    const pctTxt = Number.isFinite(pct) ? ` · ${Math.round(pct)}%` : "";
    return `<div class="video-flow-rail" aria-label="视频全链路">
      <ol class="video-flow-strip">${steps}</ol>
      <p class="muted video-flow-note">当前 ${esc(VIDEO_FLOW_STEPS[idx]?.label || "")}${esc(pctTxt)}</p>
    </div>`;
  }

  function renderSidePipelineProgress(prog, proj) {
    const steps = Array.isArray(prog?.pipeline_steps) && prog.pipeline_steps.length
      ? prog.pipeline_steps
      : null;
    const pct = Number(prog?.pipeline_pct);
    const st = proj?.status || prog?.status || "—";
    const run = (current && current.run) || {};
    const agent = run.agent || prog?.current_agent || "";
    const skill = run.skill || prog?.current_skill || "";
    const busy = ["running", "purifying", "densifying", "crew"].includes(run.status || st) || !!run.job_alive;
    let stepsHtml = "";
    if (steps) {
      stepsHtml = `<ol class="side-pipe-steps" aria-label="管线步骤">
        ${steps
          .map((s) => {
            const state = s.state || "todo";
            const mark = state === "done" ? "✓" : state === "current" ? "●" : "○";
            return `<li class="side-pipe-step is-${esc(state)}"><span class="side-pipe-mark">${mark}</span><span>${esc(
              s.label || VIDEO_PIPE_LABEL[s.id] || s.id
            )}</span></li>`;
          })
          .join("")}
      </ol>`;
    }
    const agentLine =
      busy && (agent || skill || run.message)
        ? `<p class="side-pipe-agent">${esc(agent || "Agent")}${skill ? ` · ${esc(String(skill).replace(/\.md$/, ""))}` : ""}${
            run.message ? `<br/><span class="muted">${esc(run.message)}</span>` : ""
          }</p>`
        : agent
          ? `<p class="side-pipe-agent muted">近：${esc(agent)}</p>`
          : "";
    const pctLine = Number.isFinite(pct)
      ? `<div class="side-pipe-pct"><i style="width:${Math.max(0, Math.min(100, Math.round(pct))}%"></i><span>${Math.round(pct)}%</span></div>`
      : "";
    return `${pctLine}
      <p class="side-pipe-status">状态 <strong>${esc(st)}</strong>${
        Number(prog?.clips_total || 0)
          ? ` · 片 ${esc(prog.clips_done || 0)}/${esc(prog.clips_total)}`
          : ""
      }</p>
      ${stepsHtml}
      ${agentLine}`;
  }

  function videoPageTabs(active) {
    return `<nav class="video-page-tabs" aria-label="本页分页">
      ${VIDEO_PAGES.map(
        ([id, label]) =>
          `<button type="button" class="${id === active ? "primary is-on" : "ghost"}" data-vpage="${id}">${label}</button>`
      ).join("")}
    </nav>`;
  }


  /** Sync #task-progress-video strip from project progress (queue / error / idle). */
  function syncVideoTaskBar(prog, proj, queueBusy, extra = {}) {
    const bar = $("task-progress-video");
    if (!bar) return;
    prog = prog || {};
    const st = (proj && proj.status) || prog.status || "";
    const done = Number(prog.clips_done || prog.clips_filmed || 0) || 0;
    const total = Number(prog.clips_total || 0) || 0;
    const left = Number(prog.queue_remaining || 0) || 0;
    const qPct = Number(prog.queue_pct);
    const pipePct = Number(prog.pipeline_pct);
    const run = (current && current.run) || {};
    const runBusy = !!(
      extra.forceBusy ||
      (run.job_alive &&
        ["running", "purifying", "densifying", "crew"].includes(run.status || st))
    );
    const purifying =
      st === "purifying" ||
      st === "densifying" ||
      ["director", "outline", "slice"].includes(run.step) ||
      ["director", "outline", "slice", "confirm"].includes(extra.phase);
    const casting = st === "crew" || run.step === "cast" || extra.phase === "confirm";
    const busy =
      !!queueBusy ||
      ["queued", "running_queue", "purifying", "densifying", "crew"].includes(st) ||
      runBusy ||
      ((purifying || casting) && run.job_alive);
    const err = !!(prog.error || st === "error" || run.status === "error" || extra.error);
    const pct =
      Number.isFinite(pipePct) && busy
        ? Math.min(100, Math.max(0, Math.round(pipePct)))
        : Number.isFinite(qPct) && left > 0
          ? Math.min(100, Math.max(0, Math.round(qPct)))
          : total > 0
            ? Math.min(100, Math.round((Math.min(done, total) / total) * 100))
            : busy
              ? 12
              : st === "done"
                ? 100
                : 0;
    const show = busy || err || left > 0 || done > 0 || !!prog.current || !!extra.forceShow;
    bar.hidden = !show;
    bar.classList.toggle("is-running", busy && !err);
    bar.classList.toggle("is-error", err);
    const title = $("video-task-title");
    const pctEl = $("video-task-pct");
    const fill = $("video-task-fill");
    const meta = $("video-task-meta");
    const agent = run.agent || prog.current_agent || "";
    const skill = run.skill || prog.current_skill || "";
    if (title) {
      title.textContent = err
        ? "视频任务 · 出错"
        : purifying || extra.phase === "director" || extra.phase === "outline"
          ? agent
            ? `${agent} 进行中`
            : "提纯 / 分片进行中"
          : casting
            ? agent
              ? `${agent} 进行中`
              : "定妆包装进行中"
            : busy
              ? "视频队列进行中"
              : "视频队列";
    }
    if (pctEl) {
      pctEl.textContent =
        total > 0 ? `${pct}% · ${done}/${total}` : busy ? `${pct || "…"}%` : err ? "错误" : "—";
    }
    if (fill) fill.style.width = `${pct}%`;
    if (meta) {
      const cur = prog.current
        ? `当前：集${prog.current.ep} 片${prog.current.clip} · ${prog.current.step}`
        : "";
      meta.textContent =
        [
          extra.message || "",
          agent ? `Agent ${agent}` : "",
          skill ? `Skill ${String(skill).replace(/\.md$/, "")}` : "",
          prog.error || run.error || "",
          run.message || "",
          cur,
          left ? `队列剩余 ${left}` : "",
          st ? `状态 ${st}` : "",
        ]
          .filter(Boolean)
          .join(" · ") || "待命";
    }
    // 右侧：剩余队列条目
    const qN = $("video-task-queue-n");
    const qList = $("video-task-queue-list");
    if (qN || qList) {
      const queue = Array.isArray(proj?.queue) ? proj.queue : [];
      const cursor = Math.max(0, Number(prog.queue_cursor || proj?.queue_cursor || 0) || 0);
      const rest = queue.slice(cursor);
      if (qN) qN.textContent = String(rest.length);
      if (qList) {
        const STEP_LABEL = {
          storyboard: "分镜图",
          image_review: "分镜审",
          tts: "配音",
          tts_review: "配音审",
          render: "成片视频",
          clip_review: "片审",
          assemble: "合集",
          episode_review: "集审",
        };
        const maxShow = 40;
        const rows = rest.slice(0, maxShow).map((it, i) => {
          const step = STEP_LABEL[it.step] || it.step || "—";
          const clip = it.clip === "*" ? "整集" : it.clip || "—";
          const on = i === 0 ? " is-on" : "";
          return `<li class="video-task-qitem${on}"><span class="vq-i">${cursor + i + 1}</span><span class="vq-body">集${esc(
            it.ep
          )} · ${esc(clip)} · ${esc(step)}</span></li>`;
        });
        if (rest.length > maxShow) {
          rows.push(`<li class="video-task-qitem muted">…还有 ${rest.length - maxShow} 步</li>`);
        }
        qList.innerHTML = rows.length ? rows.join("") : `<li class="video-task-qitem muted">队列空</li>`;
      }
    }
    // 输出流默认收起；点标题切换
    const streamWrap = $("video-task-stream-wrap");
    const streamToggle = $("video-task-stream-toggle");
    const streamBox = $("video-task-stream");
    if (streamWrap && streamToggle && !streamWrap.dataset.inited) {
      streamWrap.dataset.inited = "1";
      streamWrap.classList.add("is-collapsed");
      if (streamBox) streamBox.hidden = true;
      streamToggle.setAttribute("aria-expanded", "false");
      streamToggle.onclick = () => {
        const open = streamWrap.classList.toggle("is-collapsed") === false;
        // classList.toggle returns true if class is now present; is-collapsed present = closed
        const expanded = !streamWrap.classList.contains("is-collapsed");
        streamToggle.setAttribute("aria-expanded", expanded ? "true" : "false");
        if (streamBox) streamBox.hidden = !expanded;
      };
    }
  }

  function renderVideoStudio() {
    if (!videoState || !current) return;
    const prog = videoState.progress || {};
    const proj = videoState.project;
    const cover = prog.cover || proj?.cover || current.meta?.video?.cover || "";
    const box = $("video-cover-box");
    const img = $("video-cover-img");
    if (cover) {
      box.hidden = false;
      img.src = coverUrl(current.id, cover);
    } else {
      box.hidden = true;
    }
    const rend = proj?.render || {};
    const aspectLabel = rend.aspect || proj?.aspect || "16:9";
    const styleLabel = rend.style_label || rend.style || "待选风格";
    const epList = proj?.episodes || [];
    const clipTotal = epList.reduce((n, ep) => n + ((ep.clips || []).length || 0), 0);
    // 侧栏「集数」在算出 epSuggest 后再写入，避免用假 60

    const st = proj?.status || "";
    // crew = 通过剧本后定妆中/中断；有集列表即可进详情一键生成
    const canGenerate =
      ["ready", "queued", "running_queue", "done", "error", "crew", "generating"].includes(st) &&
      epList.length > 0;
    const qLeft = Number(prog.queue_remaining || 0) || 0;
    const queueBusy = ["queued", "running_queue"].includes(st) || qLeft > 0;
    const needConfirm = ["awaiting_script_review", "awaiting_outline_review", "awaiting_parse"].includes(st);
    // 侧栏全集流程按钮常显，避免阶段切换后「消失」
    const actions = [
      [
        "分集规划",
        "director",
        st === "awaiting_outline_review" || !st || st === "purifying" ? "primary" : "ghost",
        false,
      ],
      [
        needConfirm || st === "awaiting_script_review" ? "确定进入下一步" : "再次确认设定",
        "confirm",
        st === "awaiting_script_review" ? "primary" : "ghost",
        !videoState.exists,
      ],
      ["继续跑队列", "drain", queueBusy ? "primary" : "ghost", !videoState.exists],
      ["只跑 1 步", "step", "ghost", !videoState.exists],
      ["导出视频包", "export", "ghost", !videoState.exists],
    ];
    $("video-actions").innerHTML =
      actions
        .map(
          ([label, act, cls, dis]) =>
            `<button type="button" class="${cls}" data-vact="${act}" ${dis ? "disabled" : ""}>${label}</button>`
        )
        .join("") +
      `<nav class="video-side-jumps video-page-nav" aria-label="视频工作室分页">
         <button type="button" class="ghost" data-vpage="purify">①提纯</button>
         <button type="button" class="ghost" data-vpage="cast">②定妆</button>
         <button type="button" class="ghost" data-vpage="assets">素材库</button>
         <button type="button" class="ghost" data-vpage="episodes">③对镜·分镜</button>
         <button type="button" class="ghost" data-vpage="export">导出</button>
       </nav>`;
    $("video-actions").querySelectorAll("[data-vact]").forEach((btn) => {
      btn.onclick = () => runVideoAction(btn.dataset.vact).catch((e) => status(e.message, "err"));
    });
    $("video-actions").querySelectorAll("[data-vpage]").forEach((btn) => {
      btn.onclick = () => goVideoPage(btn.dataset.vpage || "purify");
    });
    // highlight active page in side nav + top nav
    $("video-actions").querySelectorAll("[data-vpage]").forEach((btn) => {
      const on =
        btn.dataset.vpage === videoStudioView ||
        (videoStudioView === "detail" && btn.dataset.vpage === "episodes");
      btn.classList.toggle("primary", on);
      btn.classList.toggle("ghost", !on);
      btn.classList.toggle("is-on", on);
    });
    syncVideoTopNav();
    syncVideoTaskBar(prog, proj, queueBusy);

    const panel = $("video-panel");
    if (!proj) {
      $("video-meta").textContent = `${aspectLabel} · ${styleLabel} · 未建项目`;
      $("video-progress").innerHTML = renderSidePipelineProgress({}, null);
      panel.innerHTML = `<p class="lede">提纯 → 定妆 → 对镜分镜 → 成片。先定集数跑分集规划，确认后进定妆。</p>`;
      return;
    }

    const purify = proj.purify || {};
    const scenes = purify.scenes || purify.beats || [];
    const screenplay = proj.screenplay || {};
    const spEps = Array.isArray(screenplay.episodes) ? screenplay.episodes : [];
    const plan0 = proj.episode_plan || purify.episode_plan || {};
    const dur = proj.duration || {};
    const durSug = dur.suggest || purify.duration || {};
    // 集数：锁定/目标优先，严格跟用户保存值；不在前端偷偷压成「有片数」
    const epsWithClips = (epList || []).filter((e) => ((e.clips || []).length || 0) > 0).length;
    const purifySuggest = Number(purify.episode_count_target || purify.episode_count_suggest || 0) || 0;
    const userLocked = !!(proj.episode_count_locked || plan0.user_locked);
    let planFromRationale = 0;
    {
      const m = String(plan0.rationale || "").match(/规划为\s*(\d+)\s*集/);
      if (m) planFromRationale = Number(m[1]) || 0;
    }
    const lockedN = Number(proj.episode_count_target || plan0.episode_count || 0) || 0;
    const rawStored = Number(
      proj.episode_count_target || plan0.episode_count || screenplay.episode_count || proj.episode_count || 0
    ) || 0;
    let epSuggest = userLocked && lockedN > 0 ? lockedN : rawStored || purifySuggest || planFromRationale || epsWithClips || 1;
    epSuggest = Math.max(1, Math.min(60, epSuggest));
    const chapN = Number(plan0.chapter_count || (current?.chapters || []).length || 0) || 0;
    let shortSpanHint = "";
    if (userLocked && lockedN >= 8) {
      if (epsWithClips > 0 && epsWithClips < lockedN) {
        shortSpanHint = `篇幅偏短：目前仅 ${epsWithClips} 集有片，仍按你锁定的 ${lockedN} 集建列表（不改数）。`;
      } else if (chapN > 0 && lockedN > chapN * 3) {
        shortSpanHint = `篇幅偏短：全书约 ${chapN} 章却规划 ${lockedN} 集，仍按你填的集数执行（不改数）。`;
      }
    }
    $("video-meta").textContent = `${aspectLabel} · ${styleLabel} · ${epSuggest}集 · ${clipTotal || prog.clips_total || 0}片 · ${videoState.exists ? proj?.status || "已建" : "未建"}`;
    $("video-progress").innerHTML = renderSidePipelineProgress(prog, proj);
    const epSecDef = Number(proj.episode_sec || plan0.episode_sec || dur.episode_sec || durSug.episode_sec || 120) || 120;
    const epMinDef = Math.max(1, Math.min(10, Math.round(epSecDef / 60) || 2));
    const clipsEpDef =
      Number(plan0.clips_per_episode || durSug.clips_per_episode || Math.round(epSecDef / 10)) || 6;
    const clipSecDef = Number(plan0.clip_sec || screenplay.clip_sec || durSug.clip_sec_default || 10) || 10;
    const spClipTotal =
      Number(screenplay.clip_count || 0) ||
      spEps.reduce((n, e) => n + Number(e.clip_count || 0), 0);
    const review = proj.reviews?.script || {};
    const rend0 = proj.render || {};
    const epInputVal =
      videoPlanDraft && videoPlanDraft.episode_count != null
        ? Math.max(1, Math.min(60, Number(videoPlanDraft.episode_count) || 1))
        : epSuggest;
    const epMinInputVal =
      videoPlanDraft && videoPlanDraft.episode_min != null
        ? Math.max(1, Math.min(10, Number(videoPlanDraft.episode_min) || 1))
        : epMinDef;
    const totalMinHint = epInputVal * epMinInputVal;
    const directorNoteDraft =
      videoPlanDraft && videoPlanDraft.note != null ? String(videoPlanDraft.note) : String(proj.director_note || "");
    const directorNotePrev = esc(directorNoteDraft);

    const EP_STEPS = ["规划", "剧本", "分镜图", "成片视频", "通过"];
    const epPipelineSteps = (prod, sp) => {
      const clips = (prod && prod.clips) || [];
      const spScenes = (sp && sp.scenes) || [];
      const spClipN =
        Number(sp?.clip_count || 0) ||
        spScenes.reduce((a, s) => a + ((s.clips || []).length || 0), 0);
      const hasScript =
        spClipN > 0 ||
        clips.some((c) => {
          const sh = c.shot || {};
          return !!(sh.visual || sh.prompt || sh.dialogue || c.visual);
        });
      const sbN = clips.filter(
        (c) =>
          c.assets?.storyboard ||
          ["storyboarded", "voiced", "tts_approved", "queued", "tts", "rendered", "approved", "assembled"].includes(
            c.status
          )
      ).length;
      const filmN = clips.filter(
        (c) => c.assets?.clip || ["rendered", "approved", "assembled"].includes(c.status)
      ).length;
      const passN = clips.filter((c) => ["approved", "assembled"].includes(c.status)).length;
      const assembled = !!(prod && prod.assemble);
      const n = clips.length;
      // 须整集齐套才勾，禁止「有1片成片就勾成片/通过」
      const done = [
        true,
        hasScript,
        n > 0 && sbN >= n,
        n > 0 && (filmN >= n || assembled),
        assembled || (n > 0 && passN >= n),
      ];
      let currentIdx = done.findIndex((d) => !d);
      if (currentIdx < 0) currentIdx = EP_STEPS.length - 1;
      return { steps: EP_STEPS, done, currentIdx, sbN, filmN, passN, spClipN, clipN: clips.length };
    };
    const renderEpSteps = (pipe) => {
      const { steps, currentIdx } = pipe;
      return `<ol class="ep-steps" aria-label="本集进度">
        ${steps
          .map((label, i) => {
            const cls = i < currentIdx ? "is-done" : i === currentIdx ? "is-current" : "is-todo";
            const mark = i < currentIdx ? "✓" : i === currentIdx ? "●" : "○";
            return `<li class="ep-step ${cls}" title="${esc(label)}"><span class="ep-step-mark">${mark}</span><span class="ep-step-label">${esc(
              label
            )}</span></li>`;
          })
          .join("")}
      </ol>`;
    };

    // Detail view: L/R — left preview+timeline, right 画面/台词编辑
    if (videoStudioView === "detail" && videoSelectedEp != null && videoSelectedEp > 0) {
      const epn = Number(videoSelectedEp);
      const prodEp = epList.find((e) => Number(e.index) === epn);
      const spEp = spEps.find((e) => Number(e.index) === epn);
      const prodClips = (prodEp && prodEp.clips) || [];
      // 统一片列表：优先生产切片；否则展平剧本片
      const unified = [];
      if (prodClips.length) {
        prodClips.forEach((cl, i) => {
          const shot = cl.shot || {};
          unified.push({
            id: String(cl.id || `C${i + 1}`),
            ord: i + 1,
            status: cl.status || "—",
            visual: shot.visual || shot.prompt || shot.action || "",
            dialogue: shot.dialogue || "",
            framing: shot.framing || "",
            target_sec: Number(shot.target_sec || clipSecDef) || 10,
            note: cl.manual_rework_note || cl.rework_feedback || shot.note || "",
            storyboard: cl.assets?.storyboard || "",
            clip: cl.assets?.clip || "",
            provider: (cl.assets?.render_meta || {}).provider || "",
            renderError:
              (cl.assets?.render_meta || {}).error_message ||
              (cl.assets?.render_meta || {}).error ||
              "",
            hasProd: true,
          });
        });
      } else {
        let ord = 0;
        for (const sc of spEp?.scenes || []) {
          for (const cl of sc.clips || []) {
            ord += 1;
            unified.push({
              id: String(cl.id || `S${ord}`),
              ord,
              status: "剧本",
              visual: cl.visual || cl.action || "",
              dialogue: cl.dialogue || "",
              framing: cl.framing || "",
              target_sec: Number(cl.target_sec || clipSecDef) || 10,
              note: cl.note || "",
              storyboard: "",
              clip: "",
              provider: "",
              hasProd: false,
              scene_id: sc.id || "",
              scene_title: sc.title || "",
            });
          }
        }
      }
      if (!unified.length && Number(spEp?.clip_count || 0) > 0) {
        // screenplay 仅有计数无 scenes.clips 时占位
        for (let i = 1; i <= Math.min(60, Number(spEp.clip_count)); i++) {
          unified.push({
            id: `E${epn}_${i}`,
            ord: i,
            status: "规划",
            visual: "",
            dialogue: "",
            framing: "",
            target_sec: clipSecDef,
            note: "",
            storyboard: "",
            clip: "",
            provider: "",
            hasProd: false,
          });
        }
      }
      if (!videoSelectedClipId || !unified.some((c) => c.id === videoSelectedClipId)) {
        videoSelectedClipId = unified[0]?.id || null;
      }
      const selected = unified.find((c) => c.id === videoSelectedClipId) || unified[0] || null;
      const nClips = unified.length;
      const title = (prodEp && prodEp.title) || (spEp && spEp.title) || `第 ${epn} 集`;
      const genEnabled = canGenerate && prodClips.length > 0;

      const isVideoAsset = (p) => !!p && /\.(mp4|webm|mov)(\?|$)/i.test(String(p));
      const isImageAsset = (p) => !!p && /\.(png|jpe?g|webp|gif)(\?|$)/i.test(String(p));
      const clipMediaLabel = (cl) => {
        const hasVid = isVideoAsset(cl.clip);
        const hasSb = isImageAsset(cl.storyboard) || (!!cl.storyboard && !isVideoAsset(cl.storyboard));
        if (hasVid && hasSb) return "分镜图+成片视频";
        if (hasVid) return "成片视频";
        if (hasSb) return "分镜图";
        return cl.status || "无素材";
      };

      let tAcc = 0;
      const clipRailHtml = unified.length
        ? `<nav class="clip-rail" aria-label="本集全部切片">
            <div class="clip-rail-head muted">全部 ${unified.length} 片 · 点选编辑</div>
            <div class="clip-rail-list">${unified
              .map((cl) => {
                const sec = Number(cl.target_sec || 10) || 10;
                const start = tAcc;
                tAcc += sec;
                const on = selected && cl.id === selected.id;
                const mark = clipMediaLabel(cl);
                const art = isVideoAsset(cl.clip) || isImageAsset(cl.storyboard) || !!cl.storyboard;
                return `<button type="button" class="clip-rail-item${on ? " is-on" : ""}${art ? " has-art" : ""}" data-tl-clip="${esc(cl.id)}" aria-current="${on ? "true" : "false"}">
                  <span class="cr-ord">${cl.ord}</span>
                  <span class="cr-body">
                    <span class="cr-id">${esc(cl.id)}</span>
                    <span class="cr-meta muted">${esc(mark)} · ${sec}s · ${start.toFixed(0)}–${tAcc.toFixed(0)}s</span>
                  </span>
                </button>`;
              })
              .join("")}</div>
          </nav>`
        : `<p class="muted detail-empty">本集尚无切片</p>`;

      const previewHtml = (() => {
        if (!selected) {
          return `<div class="detail-preview-empty muted">选择左侧时间线中的切片</div>`;
        }
        const clipPath = isVideoAsset(selected.clip) ? selected.clip : "";
        const sbPath = selected.storyboard || (!clipPath && isImageAsset(selected.clip) ? selected.clip : "");
        const prov = selected.provider;
        const renderErr = String(selected.renderError || "").trim();
        if (clipPath) {
          return `<figure class="detail-preview-media">
            <video src="${coverUrl(current.id, clipPath)}" controls playsinline preload="metadata"></video>
            <figcaption>成片视频${prov ? ` · ${esc(prov)}` : ""} · ${esc(selected.id)}</figcaption>
          </figure>`;
        }
        if (renderErr) {
          return `<div class="detail-preview-empty">
            <strong>${esc(selected.id)}</strong>
            <span class="err">${esc(renderErr)}</span>
          </div>`;
        }
        if (sbPath) {
          return `<figure class="detail-preview-media">
            <img src="${coverUrl(current.id, sbPath)}" alt="分镜图" />
            <figcaption>分镜图 · ${esc(selected.id)}</figcaption>
          </figure>`;
        }
        return `<div class="detail-preview-empty">
          <strong>${esc(selected.id)}</strong>
          <span class="muted">暂无分镜图 / 成片视频</span>
        </div>`;
      })();

      const editorHtml = (() => {
        if (!selected) {
          return `<p class="muted">无可编辑切片</p>`;
        }
        const sec = Number(selected.target_sec || 10) || 10;
        const prodBits = selected.hasProd
          ? `<div class="clip-actions detail-edit-actions clip-lr-actions">
              <button type="button" class="ghost" data-retry="${epn}:${esc(selected.id)}:storyboard">重绘</button>
              <button type="button" class="ghost" data-retry="${epn}:${esc(selected.id)}:tts">TTS</button>
              <button type="button" class="ghost" data-retry="${epn}:${esc(selected.id)}:render">成片</button>
            </div>
            <div class="clip-progress" data-clip-progress hidden>
              <div class="clip-progress-track"><div class="clip-progress-bar" style="width:0%"></div></div>
              <div class="clip-progress-meta">
                <span class="clip-progress-pct">0%</span>
                <span class="clip-progress-label"></span>
              </div>
            </div>`
          : "";
        return `<article class="detail-editor sp-clip clip-card" data-ep="${epn}" data-clip="${esc(selected.id)}" data-sp-ep="${epn}" data-sp-clip="${esc(selected.id)}">
          <header class="detail-editor-head">
            <span class="clip-ord">#${selected.ord}</span>
            <strong class="clip-id">${esc(selected.id)}</strong>
            <span class="muted clip-status">${esc(clipMediaLabel(selected))} · ${esc(selected.status)}${selected.framing ? ` · ${esc(selected.framing)}` : ""}</span>
          </header>
          <div class="clip-lr">
            <div class="clip-lr-main" aria-label="画面台词">
              <label class="sp-field"><span class="sp-label">画面</span><textarea class="sp-visual detail-visual" rows="3">${esc(selected.visual)}</textarea></label>
              <label class="sp-field"><span class="sp-label">台词</span><textarea class="sp-dialogue detail-dialogue" rows="2">${esc(selected.dialogue)}</textarea></label>
            </div>
            <aside class="clip-lr-side" aria-label="片长建议操作">
              <div class="clip-lr-dur">
                <span class="sp-label">片长</span>
                <input class="sp-sec" type="number" min="8" max="12" value="${esc(sec)}" aria-label="片长秒" />
                <span class="muted">秒</span>
              </div>
              <label class="sp-field"><span class="sp-label">建议</span><textarea class="sp-note clip-note" rows="2" placeholder="构图、光线、动作…">${esc(selected.note)}</textarea></label>
              <div class="clip-lr-actions">
                <button type="button" class="primary" data-sp-act="save">保存</button>
                <button type="button" class="ghost" data-sp-act="expand">扩写</button>
                <button type="button" class="ghost" data-sp-act="rewrite">重写</button>
                ${genEnabled || selected.hasProd ? `<button type="button" class="ghost" data-sp-act="regen">再生</button>` : ""}
              </div>
              ${prodBits}
            </aside>
          </div>
        </article>`;
      })();

      const cleanTitle = String(title || "")
        .replace(/^第\s*\d+\s*集\s*[·•\-—]?\s*/u, "")
        .trim();
      const statusLabel = prodEp?.status || (canGenerate ? "ready" : "剧本");
      const detailPipe = epPipelineSteps(prodEp, spEp);
      const detailStepsHtml = renderEpSteps(detailPipe);
      const actionBits = genEnabled
        ? `<button type="button" class="primary" data-gen-ep="${epn}">一键生成本集</button>
           <button type="button" class="ghost" data-gen-ep="${epn}" data-gen-force="1">强制重生成</button>`
        : st === "awaiting_script_review" || st === "purifying"
          ? `<span class="muted">先回「提纯」通过剧本</span>`
          : !unified.length
            ? `<span class="muted">本集尚无切片</span>`
            : `<span class="muted">状态 ${esc(st || "—")}</span>`;
      const assembleBit = prodEp?.assemble
        ? `<a class="button-link ghost" href="${coverUrl(current.id, prodEp.assemble)}" target="_blank" rel="noopener">打开合集</a>`
        : "";
      const bindHints = (prodEp?.clips || [])
        .map((c) => {
          const b = c.asset_bind || {};
          const sh = c.shot || {};
          const faces = (b.face_ids || []).join(",") || "—";
          const bg = b.bg_image || c.assets?.bg || "—";
          const lip = b.lip_plan || sh.lip_plan || "—";
          const flags = [
            b.mouth_closeup || sh.mouth_closeup ? "嘴CU" : "",
            b.blink_shot || sh.blink_shot ? "眨眼" : "",
          ]
            .filter(Boolean)
            .join("/") || "—";
          const bad = c.needs_rerender
            ? " · 须重渲"
            : b.ok === false
              ? " · 缺绑"
              : "";
          return `<span class="muted">${esc(c.id)}: face[${esc(faces)}] BG=${esc(String(bg).slice(0, 28))} 口型=${esc(lip)} ${esc(flags)}${esc(bad)}</span>`;
        })
        .slice(0, 8)
        .join(" · ");
      const bindStrip = `<p class="muted video-bind-strip" title="选材对镜">对镜 · face/BG/版本 · 眨眼·嘴部特写·口型方案 · ${bindHints || "尚未绑定"}</p>`;

      // 本集剧本：场次大纲 + 各片画面/台词摘要（可折叠）
      const scriptScenes = spEp?.scenes || [];
      let scriptBody = "";
      if (scriptScenes.length) {
        scriptBody = scriptScenes
          .map((sc, si) => {
            const clips = sc.clips || [];
            const clipLines = clips.length
              ? `<ol class="ep-script-clips">${clips
                  .map((cl, ci) => {
                    const vis = String(cl.visual || cl.action || "").trim();
                    const dlg = String(cl.dialogue || "").trim();
                    return `<li>
                      <strong>${esc(cl.id || `片${ci + 1}`)}</strong>
                      ${cl.framing ? `<span class="muted"> · ${esc(cl.framing)}</span>` : ""}
                      <div class="ep-script-vis">${esc(vis || "（无画面）")}</div>
                      ${dlg ? `<div class="ep-script-dlg">「${esc(dlg.slice(0, 160))}」</div>` : ""}
                    </li>`;
                  })
                  .join("")}</ol>`
              : `<p class="muted">本场尚无片</p>`;
            return `<section class="ep-script-scene">
              <h4>${esc(sc.id || `场${si + 1}`)} · ${esc(sc.title || sc.location || "场次")}</h4>
              ${sc.summary || sc.goal ? `<p class="muted">${esc(String(sc.summary || sc.goal).slice(0, 200))}</p>` : ""}
              ${sc.location ? `<p class="muted">地点：${esc(sc.location)}</p>` : ""}
              ${clipLines}
            </section>`;
          })
          .join("");
      } else if (unified.length) {
        scriptBody = `<ol class="ep-script-clips">${unified
          .map((cl) => {
            const vis = String(cl.visual || "").trim();
            const dlg = String(cl.dialogue || "").trim();
            return `<li>
              <strong>${esc(cl.id)}</strong>
              <div class="ep-script-vis">${esc(vis || "（无画面）")}</div>
              ${dlg ? `<div class="ep-script-dlg">「${esc(dlg.slice(0, 160))}」</div>` : ""}
            </li>`;
          })
          .join("")}</ol>`;
      } else {
        scriptBody = `<p class="muted">本集尚无剧本场次——请回提纯「通过剧本」，或在集列表点「重写」生成本集剧本。</p>`;
      }
      const scriptHtml = `<details class="ep-script-panel">
        <summary>本集剧本 · ${esc(scriptScenes.length || 0)} 场 · ${esc(nClips)} 片</summary>
        <div class="ep-script-body">${scriptBody}</div>
      </details>`;

      panel.innerHTML = `
        <div class="video-page video-detail-page">
          <header class="video-detail-head">
            <button type="button" class="ghost video-detail-back" data-video-back-list>← 返回集列表</button>
            <div class="video-detail-heading">
              <h2 class="video-page-title">第 ${epn} 集${cleanTitle ? ` · ${esc(cleanTitle)}` : ""}</h2>
              <p class="muted video-detail-sub">${esc(nClips)} 片 · ${esc(statusLabel)} · 当前「${esc(
                EP_STEPS[detailPipe.currentIdx] || "规划"
              )}」</p>
              ${detailStepsHtml}
            </div>
            <div class="video-detail-actions row">${actionBits}${assembleBit}</div>
          </header>
          ${bindStrip}
          ${scriptHtml}
          <div class="detail-split">
            <aside class="detail-left" aria-label="全部切片">
              ${clipRailHtml}
            </aside>
            <div class="detail-work" style="display:grid;grid-template-columns:minmax(220px,40%) minmax(0,1fr);grid-template-areas:'preview edit';align-items:stretch;min-width:0;min-height:0">
              <section class="detail-preview-pane" style="grid-area:preview;min-width:0;min-height:0" aria-label="预览">
                <div class="detail-preview">${previewHtml}</div>
              </section>
              <section class="detail-right" style="grid-area:edit;min-width:0;min-height:0" aria-label="画面台词建议">
                ${editorHtml}
              </section>
            </div>
          </div>
        </div>`;

      bindVideoDetailHandlers(panel, epn);
      ensureVideoHashSynced();
      return;
    }

    // —— Paged views: purify | cast | episodes | export (detail handled above) ——
    const page = ["purify", "cast", "assets", "episodes", "export"].includes(videoStudioView)
      ? videoStudioView
      : "purify";
    if (videoStudioView !== page && videoStudioView !== "detail") videoStudioView = page;

    const aspectDef = rend0.aspect || proj.aspect || "16:9";
    const resDef = rend0.resolution || "720p";
    const styleDef = rend0.style || "live";
    const kindDef = rend0.video_kind || "short_drama";
    const polish0 = rend0.polish || proj.polish || {};
    const subPreset = polish0.subtitle_preset || (polish0.subtitle || {}).preset || "plain";
    const bgmOn = polish0.bgm_enabled !== false;
    const sfxOn = !!polish0.sfx_enabled;
    const bgmVol = Number(polish0.bgm_volume != null ? polish0.bgm_volume : 0.22);
    const sfxVol = Number(polish0.sfx_volume != null ? polish0.sfx_volume : 0.35);

    // 顶栏 #video-top-nav 已是唯一分页导航，面板内不再重复 tabs
    const pageNav = (_active) => "";

    const byProd = Object.fromEntries(
      (epList || []).map((ep) => [Number(ep.index || 0), ep]).filter(([i]) => i > 0)
    );
    const bySp = Object.fromEntries(
      (spEps || []).map((ep) => [Number(ep.index || 0), ep]).filter(([i]) => i > 0)
    );
    // 列表张数 = 锁定/规划集数；锁定后绝不因旧 screenplay/薄壳多出一张
    const listN = epSuggest;
    const listSource = [];
    const clipStatusHint = (clips) => {
      const c = clips || [];
      if (!c.length) return { done: 0, n: 0, hint: "尚无切片", statusLabel: "空壳" };
      const tallies = {};
      for (const cl of c) {
        const s = cl.status || "—";
        tallies[s] = (tallies[s] || 0) + 1;
      }
      const done = c.filter((x) => ["approved", "rendered", "assembled"].includes(x.status)).length;
      const sb = tallies.storyboarded || 0;
      const queued = tallies.queued || 0;
      const ready = tallies.ready || 0;
      const bits = [];
      if (done) bits.push(`${done}通过`);
      if (sb) bits.push(`${sb}分镜`);
      if (queued) bits.push(`${queued}排队`);
      if (ready) bits.push(`${ready}就绪`);
      const hint = bits.length ? bits.join(" · ") : `${c.length}片`;
      let statusLabel = c[0].status || "—";
      if (done === c.length) statusLabel = "已过审";
      else if (queued) statusLabel = "生成中";
      else if (sb) statusLabel = "分镜中";
      else if (ready === c.length) statusLabel = "待生成";
      return { done, n: c.length, hint, statusLabel, tallies };
    };
    for (let i = 1; i <= listN; i++) {
      const prod = byProd[i];
      const sp = bySp[i];
      const pipe = epPipelineSteps(prod, sp);
      const stepLabel = EP_STEPS[pipe.currentIdx] || "规划";
      if (prod && ((prod.clips || []).length || prod.assemble || prod.status === "generating")) {
        const stInfo = clipStatusHint(prod.clips || []);
        listSource.push({
          idx: i,
          title: prod.title || sp?.title || `第${i}集`,
          n: stInfo.n,
          done: stInfo.done,
          status: prod.assemble ? "已合集" : stInfo.statusLabel || prod.status || "—",
          assemble: prod.assemble,
          ready: stInfo.n > 0,
          clickable: true,
          pipe,
          stepLabel,
          hint: prod.assemble_meta?.skipped
            ? "尚无已通过片 · 请先生片"
            : prod.assemble
              ? "可打开合集"
              : stInfo.hint + " · 点击进入",
        });
      } else if (sp) {
        const n = pipe.spClipN;
        listSource.push({
          idx: i,
          title: sp.title || `第${i}集`,
          n,
          done: 0,
          status: n ? "剧本" : "规划",
          assemble: "",
          ready: false,
          clickable: true,
          pipe,
          stepLabel,
          hint: n ? `${n} 剧本片 · 当前「${stepLabel}」` : `待填剧本 · 当前「${stepLabel}」`,
        });
      } else if (prod) {
        listSource.push({
          idx: i,
          title: prod.title || `第${i}集`,
          n: 0,
          done: 0,
          status: prod.status === "planned" ? "规划" : prod.status || "空",
          assemble: "",
          ready: false,
          clickable: true,
          pipe,
          stepLabel,
          hint: `尚无切片 · 当前「${stepLabel}」`,
        });
      } else {
        listSource.push({
          idx: i,
          title: `第${i}集`,
          n: 0,
          done: 0,
          status: "规划",
          assemble: "",
          ready: false,
          clickable: true,
          pipe,
          stepLabel,
          hint: `按规划占位 · 当前「${stepLabel}」`,
        });
      }
    }
    // 有明确目标/锁定时列表严格 = listN；否则才兜底挂规划外成片
    for (const prod of epList || []) {
      if (userLocked || lockedN > 0) break;
      const i = Number(prod.index || 0);
      if (i <= listN || i <= 0) continue;
      if (!((prod.clips || []).length || prod.assemble)) continue;
      const stInfo = clipStatusHint(prod.clips || []);
      listSource.push({
        idx: i,
        title: prod.title || `第${i}集`,
        n: stInfo.n,
        done: stInfo.done,
        status: prod.assemble ? "已合集" : stInfo.statusLabel || prod.status || "—",
        assemble: prod.assemble,
        ready: stInfo.n > 0,
        clickable: true,
        hint: stInfo.hint + " · 点击进入",
      });
    }
    listSource.sort((a, b) => a.idx - b.idx);

    const castChars = proj.locks?.characters || [];
    const castJobs = videoState.cast_ref_jobs || {};
    const castMissing = castChars.filter((c) => {
      if (c.ref_ready != null) return !c.ref_ready;
      return !(c.ref_images || []).length;
    });
    const castCards = castChars.length
      ? castChars
          .map((c) => {
            const name = c.name || "角色";
            const job = castJobs[name] || {};
            const jobBusy = job.status === "running" || job.status === "queued";
            const refs =
              Array.isArray(c.ref_images_ready) && c.ref_images_ready.length
                ? c.ref_images_ready
                : c.ref_ready === false
                  ? []
                  : (c.ref_images || []).filter(Boolean);
            const ready = refs.length > 0;
            const src = ready ? coverUrl(current.id, refs[0]) : "";
            const media = src
              ? `<button type="button" class="cast-thumb" data-cast-zoom="${esc(refs[0])}" data-cast-name="${esc(name)}" title="放大" ${jobBusy ? "disabled" : ""}>
                   <img src="${src}" alt="定妆 ${esc(name)}" loading="lazy" /></button>`
              : `<div class="cast-thumb cast-thumb-empty"><span>${jobBusy ? "绘制中…" : "缺定妆"}</span></div>`;
            const pct = Math.max(0, Math.min(100, Number(job.pct) || (jobBusy ? 8 : 0)));
            const progress =
              jobBusy || job.status === "error"
                ? `<div class="cast-progress ${job.status === "error" ? "is-error" : "is-busy"}" data-cast-progress="${esc(name)}">
                     <div class="cast-progress-track"><div class="cast-progress-bar" style="width:${pct}%"></div></div>
                     <span class="cast-progress-label">${esc(job.message || "")}${job.error ? ` · ${esc(job.error)}` : ""}</span></div>`
                : `<div class="cast-progress" data-cast-progress="${esc(name)}" hidden>
                     <div class="cast-progress-track"><div class="cast-progress-bar" style="width:0%"></div></div>
                     <span class="cast-progress-label"></span></div>`;
            const notePrev = esc(
              c.rework_note || c.ref_prompt || c.prompt || c.appearance || job.note || ""
            );
            return `<article class="cast-card ${jobBusy ? "is-casting" : ""}" data-cast-name="${esc(name)}">
              ${media}
              <div class="cast-meta">
                <strong>${esc(name)}</strong>
                <label class="cast-note-label muted">重绘建议 / prompt<textarea class="cast-note" rows="3" placeholder="从 locks/meta 回填；可改后重绘" ${jobBusy ? "disabled" : ""}>${notePrev}</textarea></label>
                ${progress}
                <div class="row cast-actions">
                  <button type="button" class="${ready ? "ghost" : "primary"}" data-cast-ref="${esc(name)}" data-cast-force="1" ${jobBusy ? "disabled" : ""}>${ready ? "重绘定妆" : "生成定妆图"}</button>
                </div>
              </div>
            </article>`;
          })
          .join("")
      : `<p class="muted">通过剧本后出现定妆；生成集时会自动使用。</p>`;

    const coverGate = proj.cover_gate || {};
    const coverGateSt = coverGate.status || (proj.cover ? "pending" : "");

    let bodyHtml = "";
    if (page === "purify") {
      const basis = videoState.novel_basis || {};
      const planWord = Number(basis.word_count || plan0.word_count || 0) || 0;
      const planCh = Number(basis.chapter_count || plan0.chapter_count || chapN || 0) || 0;
      const planRationale = String(basis.rationale || plan0.rationale || "").trim();
      const styleBrief = String(purify.style_brief || "").trim();
      const payoff = String(purify.payoff || "").trim();
      const lockChars = castChars || [];
      const lockLocs = (proj.locks?.locations || []).filter((l) => (l.name || l.bg_key) && (l.name || l.bg_key) !== "bg");
      const confirmedGate = !!(
        rend0.confirmed ||
        proj.duration?.confirmed ||
        ["crew", "ready", "queued", "running_queue", "generating", "done"].includes(st)
      );
      const portraitDef = rend0.portrait_mode || proj.portrait_mode || "basic";
      const parseEpsSaved = Array.isArray(proj.parse_episodes)
        ? proj.parse_episodes.map(Number).filter((n) => n > 0)
        : Array.isArray(rend0.parse_episodes)
          ? rend0.parse_episodes.map(Number).filter((n) => n > 0)
          : [];
      const parseEpsDefault = parseEpsSaved.length
        ? parseEpsSaved
        : Array.from({ length: epInputVal }, (_, i) => i + 1);
      const cuDens = basis.closeup_density || purify.closeup_density || videoState.closeup_density || {};
      const cuOver = !!cuDens.over_threshold;
      const cuRatioPct = cuDens.ratio != null ? Math.round(Number(cuDens.ratio) * 100) : null;
      const basisHtml = `<div class="video-basis-card video-section">
        <div class="section-h video-section-h" style="margin:0 0 6px">提纯依据 · 小说体量</div>
        <p class="video-plan-lead" style="margin:0">全书 <strong>${esc(planCh || "—")}</strong> 章 · 约 <strong>${esc(planWord || "—")}</strong> 字 → 规划 <strong>${esc(epInputVal)}</strong> 集 × <strong>${esc(epMinInputVal)}</strong> 分钟。字数取正文 text/draft，缺则用 summary/chars；约 220 字/分钟估体量，用户锁定集数优先。</p>
        ${planRationale ? `<p class="muted" style="margin:6px 0 0">算法说明：${esc(planRationale)}</p>` : ""}
        <p class="video-closeup-density ${cuOver ? "is-alert" : ""}" style="margin:8px 0 0">
          特写密度 ${cuRatioPct != null ? `<strong>${esc(cuRatioPct)}%</strong>` : "—"}
          （嘴 ${esc(cuDens.mouth_count != null ? cuDens.mouth_count : "—")} / 眨眼 ${esc(cuDens.blink_count != null ? cuDens.blink_count : "—")} / 场 ${esc(cuDens.total != null ? cuDens.total : scenes.length || "—")}）
          ${cuOver ? " · <strong class=\"err\">超阈标红</strong>" : ""}
          ${cuDens.plan_ab ? `<br/><span class="muted">A/B：${esc(cuDens.plan_ab)}</span>` : ""}
        </p>
      </div>`;
      const spEpList = Array.isArray(spEps) ? spEps : [];
      const epScriptPanels =
        spEpList.length > 0
          ? spEpList
              .map((ep) => {
                const idx = Number(ep.index || 0) || 0;
                const sec = Math.round(Number(ep.target_sec || epSecDef) || epSecDef);
                const clipsN = Number(ep.clip_count || 0) || (ep.scenes || []).reduce((n, s) => n + ((s.clips || []).length || 0), 0);
                const text = String(ep.script_text || "").trim();
                return `<details class="ep-script-panel video-ep-script" data-sp-ep="${idx}" open>
                  <summary>第 ${esc(idx)} 集 · ${esc(ep.title || "")} · ${esc(sec)}s · ${esc(clipsN)} 片</summary>
                  <div class="ep-script-body">
                    <p class="muted" style="margin:0 0 6px">目标：${esc(ep.goal || "—")} · 钩子：${esc(ep.hook || "—")}</p>
                    <label class="muted" style="display:block;margin:0 0 4px">本集剧本文本（可编辑）</label>
                    <textarea class="cast-note video-ep-script-text" data-ep-script="${idx}" rows="10" placeholder="画面 / 对白…">${esc(text)}</textarea>
                  </div>
                </details>`;
              })
              .join("")
          : `<p class="muted">尚无按集剧本。请「运行导演提纯」——完成后这里按集列出可编辑剧本文本。</p>`;
      const resultTextHtml = `<div class="video-purify-result video-section" style="margin-top:14px">
            <div class="section-h video-section-h">设定与分集剧本 · 确认前可改</div>
            <p class="video-plan-lead">规划 <strong>${esc(epSuggest)}</strong> 集 × <strong>${esc(epMinDef)}</strong> 分钟。提纯后必须出现每集剧本文本；改完点「保存剧本」再确认进入下一步。</p>
            ${purify.logline || screenplay.logline ? `<p><strong>Logline</strong>：${esc(String(purify.logline || screenplay.logline))}</p>` : ""}
            ${styleBrief ? `<p><strong>风格简述</strong>：${esc(styleBrief)}</p>` : ""}
            ${payoff ? `<p><strong>收束</strong>：${esc(payoff)}</p>` : ""}
            ${review.notes ? `<p class="muted">审注：${esc(review.notes)}</p>` : ""}
            <div class="row" style="gap:8px;flex-wrap:wrap;margin:8px 0">
              <button type="button" class="primary" data-save-screenplay id="v-btn-save-screenplay" ${spEpList.length ? "" : "disabled"}>保存剧本</button>
              <span class="muted" style="font-size:12px">共 ${esc(spEpList.length)} 集 · ${esc(spClipTotal || 0)} 片</span>
            </div>
            <div class="video-ep-script-list">${epScriptPanels}</div>
            <details class="ep-script-panel" style="margin-top:10px">
              <summary>场次速览 · ${esc(scenes.length)} 场</summary>
              <div class="ep-script-body">${scenes
                .slice(0, 24)
                .map((s, si) => {
                  const cast = Array.isArray(s.cast) ? s.cast.join("、") : "";
                  const dlg = Array.isArray(s.dialogue_beats)
                    ? s.dialogue_beats.filter(Boolean).slice(0, 4).join(" / ")
                    : String(s.dialogue || "");
                  const act = String(s.action || s.summary || s.visual || "").trim();
                  return `<section class="ep-script-scene">
                    <h4>${esc(s.id || `场${si + 1}`)} · E${esc(s.episode || "?")} · ${esc(s.title || s.location || "场次")}</h4>
                    <p class="muted">地点：${esc(s.location || s.bg_key || "—")} · ${esc(s.target_sec || s.approx_sec || "—")}s</p>
                    ${cast ? `<p class="muted">出演：${esc(cast)}</p>` : ""}
                    ${act ? `<p class="ep-script-vis">${esc(act.slice(0, 280))}</p>` : ""}
                    ${dlg ? `<p class="ep-script-dlg">「${esc(dlg.slice(0, 200))}」</p>` : ""}
                  </section>`;
                })
                .join("") || `<p class="muted">无场次表</p>`}</div>
            </details>
          </div>`;
      const assetsPreviewHtml = confirmedGate
        ? `<div class="video-purify-next video-section" style="margin-top:14px">
            <div class="section-h video-section-h">已确认设定</div>
            <p class="video-plan-lead">状态 <strong>${esc(st || "—")}</strong> · 定妆 ${esc(lockChars.length)} · 场景 ${esc(lockLocs.length)} · 立绘 ${esc(rend0.portrait_mode_label || portraitDef)}</p>
            <div class="row" style="gap:8px;flex-wrap:wrap;margin-top:8px">
              <button type="button" class="primary" data-vpage="cast">去定妆 →</button>
              <button type="button" class="ghost" data-vpage="episodes">对镜·分镜 →</button>
            </div>
            <details class="ep-script-panel" style="margin-top:10px">
              <summary>定妆角色速览（${esc(lockChars.length)}）</summary>
              <ul class="video-scene-list">${
                lockChars.length
                  ? lockChars
                      .slice(0, 8)
                      .map((c) => {
                        const ready = (c.ref_images_ready || c.ref_images || []).length > 0 || c.ref_ready;
                        const desc = String(c.appearance || c.ref_prompt || "").slice(0, 100);
                        return `<li><strong>${esc(c.name || "角色")}</strong>${ready ? " · 有图" : " · 缺图"} — ${esc(desc || "（无描述）")}</li>`;
                      })
                      .join("")
                  : `<li class="muted">剧组打包中…</li>`
              }</ul>
            </details>
            <details class="ep-script-panel">
              <summary>场景 BG（${esc(lockLocs.length)}）</summary>
              <ul class="video-scene-list">${
                lockLocs.length
                  ? lockLocs
                      .slice(0, 16)
                      .map((l) => {
                        const nm = l.name || l.bg_key || "场景";
                        const ready = (l.ref_images || []).length > 0 || l.ref_image || l.bg_image;
                        const desc = String(l.ref_prompt || l.mood || "").slice(0, 160);
                        return `<li><strong>${esc(nm)}</strong>${ready ? " · 有图" : " · 缺图"} — ${esc(desc || "（无描述）")}</li>`;
                      })
                      .join("")
                  : `<li class="muted">确认后按场次 location 补 BG</li>`
              }</ul>
            </details>
          </div>`
        : `<div class="video-purify-assets is-deferred" style="margin-top:14px">
            <div class="section-h">主角 / 场景素材</div>
            <p class="muted">确认「立绘版型 · 画幅 · 按集范围 · 片种/风格/分辨率」并点<strong>确定进入下一步</strong>后，才拆角色/场景并写出图描述。</p>
          </div>`;
      const epChecks = Array.from({ length: Math.max(1, epInputVal) }, (_, i) => {
        const n = i + 1;
        const on = parseEpsDefault.includes(n);
        return `<label class="v-parse-ep"><input type="checkbox" name="v-parse-ep" value="${n}"${on ? " checked" : ""}/> <span>第 ${n} 集</span></label>`;
      }).join("");
      bodyHtml = `
        <div class="video-page video-purify-card">
          ${videoPageHeader("提纯 · 规划", { backLabel: "回书桌" })}
          ${videoFlowStrip("purify")}
          ${basisHtml}
          <section class="video-section video-plan-section">
          <div class="section-h video-section-h" style="margin-top:14px">导演提纯 · 规划</div>
          <p class="video-plan-lead">集数与每集<strong>分钟</strong>分开设置（短集默认 <strong>2</strong> 分钟/集）。总时长 = 集数 × 每集分钟。改完先「保存规划」再提纯。</p>
          <div class="video-plan-grid">
            <label class="video-plan-field">目标集数
              <input id="v-ep-target" name="episode_count" type="number" min="1" max="60" value="${esc(epInputVal)}" />
              <span class="plan-unit">集</span>
            </label>
            <label class="video-plan-field">每集时长
              <input id="v-ep-min" name="episode_min" type="number" min="1" max="10" value="${esc(epMinInputVal)}" />
              <span class="plan-unit">分钟</span>
            </label>
            <p class="video-plan-total" id="v-ep-plan-hint">总时长 <strong>${esc(totalMinHint)}</strong> 分钟（${esc(epInputVal)}×${esc(epMinInputVal)}）· 约 ${esc(clipsEpDef)} 片/集 · 片约 ${esc(clipSecDef)} 秒</p>
          </div>
          <label class="cast-note-label muted">提纯意见（可选）
            <textarea id="v-director-note" class="cast-note" rows="2" placeholder="节奏/强调场次…">${directorNotePrev}</textarea>
          </label>
          <div class="row" style="gap:8px;flex-wrap:wrap;margin:8px 0">
            <button type="button" class="primary" data-save-plan id="v-btn-save-plan">保存规划</button>
            <button type="button" class="ghost" data-vact="director" id="v-btn-director" title="编剧+导演分集规划">分集规划</button>
            <button type="button" class="ghost danger" data-full-repurify id="v-btn-full-repurify" title="清空规划/分镜成片/任务/定妆与素材库后从头">全部重新提纯</button>
          </div>
          <p class="muted" style="font-size:12px;margin:0 0 8px">A 分集规划 → 勾选解析集分片 → 确认设定 → 定妆。集 ${esc(epSuggest)} · 片 ${esc(spClipTotal || "—")} · 场 ${esc(scenes.length)}${review.pass == null ? "" : ` · AI审 ${review.pass ? "过" : "驳"}`}</p>
          ${resultTextHtml}
          </section>
          <section class="video-section video-slice-section" style="margin-top:14px">
            <div class="section-h video-section-h">B · 解析范围 · 分片</div>
            <p class="muted" style="margin:0 0 6px">勾选要做分片分析的集（确认设定前建议先分片）。改目标集数后勾选框会同步。</p>
            <div class="v-parse-eps" id="v-parse-eps">${epChecks}</div>
            <div class="row" style="gap:8px;margin-top:6px;flex-wrap:wrap">
              <button type="button" class="ghost" data-parse-all>全选</button>
              <button type="button" class="ghost" data-parse-none>清空</button>
              <button type="button" class="ghost" data-vact="densify" id="v-btn-densify">分片分析</button>
            </div>
            <p class="muted" id="v-parse-hint" style="margin:6px 0 0;font-size:12px">请至少勾选 1 集再分片</p>
          </section>
          <section class="video-confirm-card video-confirm-gate video-section" style="margin-top:14px">
            <div class="section-h video-section-h">确认设定 · 进入定妆</div>
            <p class="muted">${
              confirmedGate
                ? `已确认 · <strong>${esc(st || "—")}</strong> · 点下方进定妆，或改参数后再次确认。`
                : "核对版型 / 画幅 / 片种风格。确认后切到定妆页并开始锁脸包装。"
            }</p>
            <p class="video-plan-total" id="v-confirm-plan-sync">规划：<strong id="v-confirm-ep-ro">${esc(epInputVal)}</strong> 集 × <strong id="v-confirm-min-ro">${esc(epMinInputVal)}</strong> 分钟 = 总 <strong id="v-confirm-total-hint">${esc(epInputVal * epMinInputVal)}</strong> 分钟 · 解析集 <strong id="v-confirm-parse-ro">${esc((parseEpsDefault.length ? parseEpsDefault : []).join("、") || "—")}</strong></p>
            ${shortSpanHint ? `<p class="muted">${esc(shortSpanHint)}</p>` : ""}
            <fieldset class="v-gate-fieldset">
              <legend>立绘版型</legend>
              <div class="v-gate-radios" id="v-portrait-mode">
                <label class="v-gate-radio"><input type="radio" name="v-portrait" value="full_body"${portraitDef === "full_body" ? " checked" : ""}/> 人物立绘<span class="muted">全身</span></label>
                <label class="v-gate-radio"><input type="radio" name="v-portrait" value="basic"${portraitDef === "basic" || !portraitDef ? " checked" : ""}/> 基础角色<span class="muted">头肩</span></label>
                <label class="v-gate-radio"><input type="radio" name="v-portrait" value="face_body_split"${portraitDef === "face_body_split" ? " checked" : ""}/> 脸身分离<span class="muted">头肩+三视</span></label>
              </div>
            </fieldset>
            <div class="row" style="flex-wrap:wrap;gap:10px;margin-top:8px">
              <label>画幅 <span class="req">必选</span>
                <select id="v-aspect" style="margin-left:6px">
                  <option value="16:9"${aspectDef === "16:9" ? " selected" : ""}>16:9</option>
                  <option value="9:16"${aspectDef === "9:16" ? " selected" : ""}>9:16</option>
                  <option value="1:1"${aspectDef === "1:1" ? " selected" : ""}>1:1</option>
                  <option value="4:3"${aspectDef === "4:3" ? " selected" : ""}>4:3</option>
                </select>
              </label>
              <label>分辨率
                <select id="v-resolution" style="margin-left:6px">
                  <option value="720p"${resDef === "720p" ? " selected" : ""}>720p</option>
                  <option value="1080p"${resDef === "1080p" ? " selected" : ""}>1080p</option>
                </select>
              </label>
              <label>片种
                <select id="v-video-kind" style="margin-left:6px">
                  <option value="short_drama"${kindDef === "short_drama" ? " selected" : ""}>短剧</option>
                  <option value="trailer"${kindDef === "trailer" ? " selected" : ""}>预告</option>
                  <option value="recap"${kindDef === "recap" ? " selected" : ""}>速览</option>
                  <option value="highlight"${kindDef === "highlight" ? " selected" : ""}>高光</option>
                </select>
              </label>
              <label>风格
                <select id="v-style" style="margin-left:6px">
                  <option value="live"${styleDef === "live" ? " selected" : ""}>真人</option>
                  <option value="anime"${styleDef === "anime" ? " selected" : ""}>二次元</option>
                  <option value="anime_90s"${styleDef === "anime_90s" ? " selected" : ""}>90s二次元</option>
                  <option value="3d"${styleDef === "3d" ? " selected" : ""}>3D</option>
                  <option value="comic"${styleDef === "comic" ? " selected" : ""}>漫画</option>
                  <option value="ink"${styleDef === "ink" ? " selected" : ""}>水墨</option>
                </select>
              </label>
            </div>
            <div class="row video-confirm-actions" style="gap:8px;flex-wrap:wrap;margin-top:12px">
              ${
                confirmedGate
                  ? `<button type="button" class="primary" data-vpage="cast">去定妆 →</button>
                     <button type="button" class="ghost" data-vact="confirm">再次确认设定</button>`
                  : `<button type="button" class="primary" data-vact="confirm">确定进入下一步</button>
                     <button type="button" class="ghost" data-vpage="cast" disabled title="确认后才可进定妆">去定妆 →</button>`
              }
            </div>
          </section>
          ${assetsPreviewHtml}
        </div>`;
    } else if (page === "cast") {
      bodyHtml = `
        <div class="video-page video-cast-card">
          ${videoPageHeader("②定妆入库", { backLabel: "返回提纯" })}
          ${videoFlowStrip("cast")}
          <div class="row between" style="align-items:center;gap:8px;flex-wrap:wrap">
            <div class="section-h" style="margin:0">定妆母版 → 素材库 · ${esc(castChars.length)} 人 · 缺 ${esc(castMissing.length)}</div>
            <div class="row" style="gap:8px">
              <button type="button" class="ghost" data-vpage="assets">打开素材库</button>
              <button type="button" class="ghost" data-vpage="episodes">对镜·分镜·成片 →</button>
            </div>
          </div>
          <p class="muted">Flux.1-schnell ~4 步 · 母版 1024×1024 · face_id=母版+IP-Adapter（主角可切 LoRA）。生成后写入素材库，供③对镜 / ④分镜引用版本号。</p>
          <div class="cast-grid">${castCards}</div>
          <div class="row cast-toolbar" style="gap:8px;flex-wrap:wrap;margin-top:10px">
            <button type="button" class="primary" data-cast-ref-all-missing>补全缺失定妆入库</button>
            <button type="button" class="ghost" data-cast-ref-all-force>全部重绘入库</button>
          </div>
        </div>`;
    } else if (page === "assets") {
      bodyHtml = `<div class="video-page" id="v-library-page">
          ${videoPageHeader("素材库（贯穿 ②–④）", { backLabel: "返回定妆入库" })}
          ${videoFlowStrip("assets")}
        <div class="row between" style="align-items:center;gap:8px;flex-wrap:wrap">
          <div class="section-h" style="margin:0">定妆 · 场景BG · 分镜首帧 · 版本号</div>
          <div class="row" style="gap:8px;flex-wrap:wrap">
            <button type="button" class="ghost" data-lib-refresh>刷新</button>
            <button type="button" class="primary" data-lib-ensure-visuals>补齐定妆/场景入库</button>
            <button type="button" class="ghost" data-lib-make-bgm>生成轻底乐</button>
            <button type="button" class="ghost" data-vpage="episodes">对镜·分镜·成片 →</button>
          </div>
        </div>
        <p class="muted">②定妆入库写角色/BG；③对镜绑资产版本；④分镜首帧仍进素材库分镜区。点缩略图预览，点「选用」绑定本项目。</p>
        <div id="v-library-body" class="lib-loading muted">加载素材库…</div>
      </div>`;
    } else if (page === "episodes") {
      const reviewAll = proj.reviews?.episodes_all;
      const reviewAllHint = reviewAll
        ? `<p class="muted">全集审查：${esc(reviewAll.passed || 0)}/${esc(reviewAll.total || 0)} 通过${
            reviewAll.pass ? " · 全过" : ""
          }</p>`
        : "";
      bodyHtml = listSource.length
        ? `<div class="video-page">
            ${videoPageHeader("③对镜 · ④分镜入库 · ⑤成片", { backLabel: "返回素材库" })}
            ${videoFlowStrip("episodes")}
            <div class="row between" style="align-items:center;gap:8px;flex-wrap:wrap">
              <div class="section-h" style="margin:0">集列表 · 规划 ${esc(epSuggest)} 集 · 展示 ${esc(listSource.length)}</div>
              <div class="row" style="gap:8px;flex-wrap:wrap">
                <button type="button" class="ghost" data-ep-review-all>全集审查</button>
                <button type="button" class="ghost" data-vpage="assets">← 素材库</button>
                <button type="button" class="ghost" data-vpage="export">导出 →</button>
              </div>
            </div>
            <p class="video-plan-lead">进集：先选材对镜（绑素材库版本）→ 分镜首帧入库 → LTX 成片。未对镜禁出片。</p>
            ${reviewAllHint}
            <div class="video-ep-list">
            ${listSource
              .map((ep) => {
                const doneLabel = ep.n ? `${ep.done}/${ep.n} 片` : "0 片";
                const prod = byProd[ep.idx] || {};
                const rev = (prod.reviews || {}).screenplay || (bySp[ep.idx] || {}).review || null;
                const revLine = rev
                  ? `<div class="ep-review-out ${rev.pass ? "ok" : "bad"}">${rev.pass ? "审过" : "审驳"} · 分${esc(
                      rev.score ?? "—"
                    )} · ${esc(String(rev.notes || "").slice(0, 120))}${
                      (rev.issues || []).length
                        ? ` · 问题${(rev.issues || []).length}：${esc(
                            (rev.issues || [])
                              .slice(0, 3)
                              .map((i) => (i.clip_id || "") + (i.severity ? "/" + i.severity : ""))
                              .join("；")
                          )}`
                        : ""
                    }</div>`
                  : `<div class="ep-review-out muted" data-ep-review-slot="${ep.idx}"></div>`;
                const pipeHtml = renderEpSteps(ep.pipe || epPipelineSteps(byProd[ep.idx], bySp[ep.idx]));
                return `<div class="ep-card ep-card-nav" data-ep-card="${ep.idx}">
                  <button type="button" class="ep-card-head" data-enter-ep="${ep.idx}" title="进入第 ${ep.idx} 集">
                    <span class="ep-card-title">第 ${ep.idx} 集 · ${esc((ep.title || "").replace(/^第\d+集\s*[·•]?\s*/, "") || ep.title)} · ${esc(ep.stepLabel || ep.status)}</span>
                    <span class="ep-card-meta">${doneLabel} · ${esc(ep.hint)} →</span>
                  </button>
                  ${pipeHtml}
                  <div class="ep-card-tools">
                    <input type="text" class="ep-note-input" data-ep-note="${ep.idx}" placeholder="可选建议（重写/审查）" />
                    <button type="button" class="ghost" data-ep-rewrite="${ep.idx}">重写</button>
                    <button type="button" class="ghost" data-ep-review="${ep.idx}">审查</button>
                  </div>
                  ${revLine}
                </div>`;
              })
              .join("")}
            </div>
          </div>`
        : `<div class="video-page">${videoPageHeader("集列表", { backLabel: "返回" })}
            <p class="video-plan-lead">尚无集——先到「提纯」设集数并保存规划。</p>
            <button type="button" class="primary" data-vpage="purify">← 去提纯</button></div>`;
    } else {
      // export
      bodyHtml = `
        <div class="video-page video-confirm-card">
          ${videoPageHeader("导出", { backLabel: "返回集列表" })}
          <div class="row between" style="align-items:center;gap:8px;flex-wrap:wrap">
            <div class="section-h" style="margin:0">导出 · 精修 · 封面闸</div>
            <button type="button" class="ghost" data-vpage="episodes">← 集列表</button>
          </div>
          <p class="muted">合集时烧字幕并混 BGM；导出前确认封面。</p>
          <div class="video-plan-grid" style="margin-top:8px">
            <label class="check-row"><input type="checkbox" id="v-bgm-on" ${bgmOn ? "checked" : ""}/> BGM 底乐</label>
            <label class="video-plan-field">BGM 音量
              <input id="v-bgm-vol" type="number" min="0" max="1" step="0.05" value="${esc(bgmVol)}" />
            </label>
            <label class="check-row"><input type="checkbox" id="v-sfx-on" ${sfxOn ? "checked" : ""}/> 片头音效</label>
            <label class="video-plan-field">字幕样式
              <select id="v-sub-preset">
                <option value="plain"${subPreset === "plain" ? " selected" : ""}>素底</option>
                <option value="highlight"${subPreset === "highlight" ? " selected" : ""}>金句高亮</option>
                <option value="hero"${subPreset === "hero" ? " selected" : ""}>霸屏</option>
              </select>
            </label>
          </div>
          <div class="row" style="gap:8px;flex-wrap:wrap;margin:10px 0">
            <button type="button" class="primary" data-save-polish>保存精修</button>
            <button type="button" class="ghost" data-vact="export">导出视频包</button>
          </div>
          <div class="section-h">封面闸</div>
          <p class="muted">状态：${esc(coverGateSt || (proj.cover ? "pending" : "无封面"))} · Flux anime 可随时生成/重绘</p>
          <label class="cast-note-label muted">意见（可选）
            <textarea id="v-cover-note" class="cast-note" rows="2" placeholder="构图/文案/色调…">${esc(coverGate.notes || "")}</textarea>
          </label>
          <div class="row" style="gap:8px;flex-wrap:wrap;margin-top:8px">
            <button type="button" class="primary" data-cover-redraw="1">${proj.cover ? "重绘封面" : "生成封面"}</button>
            ${
              proj.cover
                ? `<button type="button" class="primary" data-cover-gate="1">通过封面</button>
                   <button type="button" class="ghost" data-cover-gate="0">驳回封面</button>`
                : ""
            }
          </div>
        </div>`;
    }

    panel.innerHTML = `${pageNav(page)}${bodyHtml}`;

    const syncEpPlanHint = () => {
      const hint = $("v-ep-plan-hint");
      const n = Math.max(1, Math.min(60, Number($("v-ep-target")?.value || epSuggest) || 1));
      const mins = Math.max(1, Math.min(10, Number($("v-ep-min")?.value || epMinDef) || 2));
      const note = ($("v-director-note")?.value || "").trim();
      const parseEps = readParseEpisodes();
      videoPlanDraft = { episode_count: n, episode_min: mins, note, parse_episodes: parseEps };
      const sec = mins * 60;
      const per = Math.max(3, Math.min(12, Math.round(sec / 10)));
      if (hint)
        hint.innerHTML = `总时长 <strong>${n * mins}</strong> 分钟（${n}×${mins}）· 约 ${per} 片/集 · 片约 ${Math.round(sec / per)} 秒`;
      const roEp = $("v-confirm-ep-ro");
      const roMin = $("v-confirm-min-ro");
      const roTotal = $("v-confirm-total-hint");
      if (roEp) roEp.textContent = String(n);
      if (roMin) roMin.textContent = String(mins);
      if (roTotal) roTotal.textContent = String(n * mins);
      // 目标集数变化 → 重建勾选框（保留已勾且仍合法的集）
      const box = $("v-parse-eps");
      if (box && box.querySelectorAll('input[name="v-parse-ep"]').length !== n) {
        rebuildParseEpCheckboxes(n, { keepChecked: true });
      } else {
        syncParseGate();
      }
    };
    $("v-ep-target")?.addEventListener("input", syncEpPlanHint);
    $("v-ep-min")?.addEventListener("input", syncEpPlanHint);
    $("v-director-note")?.addEventListener("input", syncEpPlanHint);
    panel.querySelectorAll('input[name="v-parse-ep"]').forEach((el) => {
      el.addEventListener("change", syncParseGate);
    });
    syncParseGate();

    panel.querySelectorAll("[data-vpage]").forEach((btn) => {
      btn.onclick = () => goVideoPage(btn.dataset.vpage || "purify");
    });
    panel.querySelectorAll("[data-video-page-back]").forEach((btn) => {
      btn.onclick = () => videoPageBack();
    });
    panel.querySelectorAll("[data-save-plan]").forEach((btn) => {
      btn.onclick = () => saveVideoPlan().catch((e) => status(e.message, "err"));
    });
    panel.querySelectorAll("[data-save-polish]").forEach((btn) => {
      btn.onclick = () => saveVideoPolish().catch((e) => status(e.message, "err"));
    });
    panel.querySelectorAll("[data-full-repurify]").forEach((btn) => {
      btn.onclick = () => runFullRepurify().catch((e) => status(e.message, "err"));
    });
    panel.querySelectorAll("[data-save-screenplay]").forEach((btn) => {
      btn.onclick = () => saveVideoScreenplay().catch((e) => status(e.message, "err"));
    });
    panel.querySelectorAll("[data-vact]").forEach((btn) => {
      btn.onclick = () => runVideoAction(btn.dataset.vact).catch((e) => status(e.message, "err"));
    });
    panel.querySelectorAll("[data-parse-all]").forEach((btn) => {
      btn.onclick = () => {
        panel.querySelectorAll('input[name="v-parse-ep"]').forEach((el) => {
          el.checked = true;
        });
        syncParseGate();
        status("已全选解析集", "ok");
      };
    });
    panel.querySelectorAll("[data-parse-none]").forEach((btn) => {
      btn.onclick = () => {
        panel.querySelectorAll('input[name="v-parse-ep"]').forEach((el) => {
          el.checked = false;
        });
        syncParseGate();
        status("已清空解析集勾选 — 提纯已禁用", "err");
      };
    });
    panel.querySelectorAll("[data-enter-ep]").forEach((btn) => {
      btn.onclick = () => goVideoPage("detail", { ep: Number(btn.dataset.enterEp) });
    });
    panel.querySelectorAll("[data-ep-rewrite]").forEach((btn) => {
      btn.onclick = async () => {
        const ep = Number(btn.dataset.epRewrite);
        const card = btn.closest("[data-ep-card]");
        const note = (card?.querySelector(`[data-ep-note="${ep}"]`)?.value || "").trim();
        try {
          setBusy(true);
          await api(`/api/novels/${current.id}/video/episode/rewrite`, {
            method: "POST",
            body: JSON.stringify({ ep, note }),
          });
          status(`第 ${ep} 集已重写${note ? "（含建议）" : ""}`, "ok");
          videoStudioView = "episodes";
          await refreshVideo();
        } catch (err) {
          status(err.message, "err");
        } finally {
          setBusy(false);
        }
      };
    });
    panel.querySelectorAll("[data-ep-review]").forEach((btn) => {
      btn.onclick = async () => {
        const ep = Number(btn.dataset.epReview);
        const card = btn.closest("[data-ep-card]");
        const note = (card?.querySelector(`[data-ep-note="${ep}"]`)?.value || "").trim();
        try {
          setBusy(true);
          const data = await api(`/api/novels/${current.id}/video/episode/review`, {
            method: "POST",
            body: JSON.stringify({ ep, note }),
          });
          const rev = data.review || {};
          status(
            `第 ${ep} 集审查：${rev.pass ? "通过" : "未过"} · 分${rev.score ?? "—"}`,
            rev.pass ? "ok" : "err"
          );
          videoStudioView = "episodes";
          await refreshVideo();
        } catch (err) {
          status(err.message, "err");
        } finally {
          setBusy(false);
        }
      };
    });
    panel.querySelector("[data-ep-review-all]")?.addEventListener("click", async () => {
      try {
        setBusy(true);
        const data = await api(`/api/novels/${current.id}/video/episode/review`, {
          method: "POST",
          body: JSON.stringify({ all: true }),
        });
        const s = data.summary || {};
        status(`全集审查：${s.passed || 0}/${s.total || 0} 通过`, s.pass ? "ok" : "err");
        videoStudioView = "episodes";
        await refreshVideo();
      } catch (err) {
        status(err.message, "err");
      } finally {
        setBusy(false);
      }
    });
    panel.querySelectorAll("[data-cover-gate]").forEach((btn) => {
      btn.onclick = async () => {
        const accepted = btn.dataset.coverGate === "1";
        const notes = ($("v-cover-note")?.value || "").trim();
        try {
          setBusy(true);
          await api(`/api/novels/${current.id}/video/cover-gate`, {
            method: "POST",
            body: JSON.stringify({ accepted, notes }),
          });
          status(accepted ? "封面已通过" : "封面已驳回", accepted ? "ok" : "err");
          await refreshVideo();
        } catch (err) {
          status(err.message, "err");
        } finally {
          setBusy(false);
        }
      };
    });
    panel.querySelectorAll("[data-cover-redraw]").forEach((btn) => {
      btn.onclick = async () => {
        const notes = ($("v-cover-note")?.value || "").trim();
        const wasGen = (btn.textContent || "").includes("生成");
        btn.disabled = true;
        btn.textContent = wasGen ? "生成中…" : "重绘中…";
        try {
          setBusy(true);
          await api(`/api/novels/${current.id}/video/library/redraw`, {
            method: "POST",
            body: JSON.stringify({ kind: "cover", path: "cover.png", name: "封面", note: notes }),
          });
          status(`封面已${wasGen ? "生成" : "重绘"}（Flux anime）`, "ok");
          await refreshVideo();
        } catch (err) {
          status(err.message, "err");
          btn.disabled = false;
          btn.textContent = wasGen ? "生成封面" : "重绘封面";
        } finally {
          setBusy(false);
        }
      };
    });

    bindCastHandlers(panel, castJobs);
    if (page === "assets") {
      loadVideoLibrary(panel).catch((e) => status(e.message, "err"));
    }
    ensureVideoHashSynced();
  }

  async function loadVideoLibrary(panel) {
    if (!current) return;
    const box = panel.querySelector("#v-library-body") || $("v-library-body");
    if (!box) return;
    box.innerHTML = `<p class="muted">加载素材库…</p>`;
    const data = await api(`/api/novels/${current.id}/video/library`);
    videoLibraryCache = data;
    const sections = [
      ["cast", "定妆图", data.cast || []],
      ["bg", "场景 BG", data.bg || []],
      ["storyboard", "分镜图", data.storyboard || []],
      ["bgm", "BGM", data.bgm || []],
    ];
    const counts = data.counts || {};
    const renderCard = (item) => {
      const kind = item.kind;
      const isCover = kind === "cover" || item.label === "封面" || item.path === "cover.png";
      const missing = !!item.missing;
      const src = coverUrl(current.id, item.path);
      const isAudio = kind === "bgm";
      const showPrompt = ["cast", "bg", "storyboard", "cover"].includes(kind) || isCover;
      const promptVal = item.prompt || "";
      const media = isAudio
        ? `<audio controls preload="metadata" src="${src}" class="lib-audio"></audio>`
        : missing
          ? `<div class="lib-thumb lib-thumb-empty muted">无封面</div>`
          : `<button type="button" class="lib-thumb" data-lib-preview="${esc(item.path)}" data-lib-title="${esc(item.label || "")}">
             <img src="${src}" alt="${esc(item.label || "")}" loading="lazy" /></button>`;
      return `<article class="lib-card ${item.selected ? "is-selected" : ""}${missing ? " is-missing" : ""}" data-lib-kind="${esc(isCover ? "cover" : kind)}" data-lib-path="${esc(item.path)}" data-lib-name="${esc(item.name || item.label || "")}" data-lib-ep="${esc(item.ep || "")}" data-lib-clip="${esc(item.clip_id || "")}">
        ${media}
        <div class="lib-meta">
          <strong>${esc(item.label || item.path)}</strong>
          <span class="muted">${esc(isCover ? "cover" : kind)}${item.selected ? " · 已选用" : ""}${missing ? " · 缺图" : ""}</span>
          ${
            showPrompt
              ? `<label class="lib-prompt-label muted">prompt
                   <textarea class="lib-prompt cast-note" rows="3" data-lib-prompt placeholder="原 prompt；编辑后点重绘">${esc(promptVal)}</textarea>
                 </label>`
              : ""
          }
          <div class="row lib-actions">
            ${isAudio || missing ? "" : `<button type="button" class="ghost" data-lib-preview="${esc(item.path)}" data-lib-title="${esc(item.label || "")}">预览</button>`}
            ${isCover ? "" : `<button type="button" class="primary" data-lib-select>选用</button>`}
            ${
              isCover
                ? `<button type="button" class="primary" data-lib-redraw>${missing ? "生成" : "重绘"}</button>`
                : ["cast", "bg", "storyboard"].includes(kind)
                  ? `<button type="button" class="ghost" data-lib-redraw>重绘</button>
                     <button type="button" class="ghost danger" data-lib-delete>删除</button>`
                  : ""
            }
            ${kind === "storyboard" && item.ep ? `<button type="button" class="ghost" data-enter-ep="${esc(item.ep)}">看该集</button>` : ""}
          </div>
        </div>
      </article>`;
    };
    box.innerHTML = sections
      .map(([key, title, items]) => {
        const n = counts[key] != null ? counts[key] : items.length;
        return `<section class="lib-section">
          <div class="section-h">${title} · ${esc(n)}</div>
          ${
            items.length
              ? `<div class="lib-grid">${items.map(renderCard).join("")}</div>`
              : `<p class="muted">${
                  key === "bgm"
                    ? "尚无 BGM — 可点「生成轻底乐」"
                    : key === "cast"
                      ? "尚无定妆 — 先通过剧本或定妆页生成"
                      : "暂无"
                }</p>`
          }
        </section>`;
      })
      .join("");

    panel.querySelector("[data-lib-refresh]")?.addEventListener("click", () => {
      loadVideoLibrary(panel).catch((e) => status(e.message, "err"));
    });
    panel.querySelector("[data-lib-ensure-visuals]")?.addEventListener("click", async () => {
      try {
        status("正在扫 outline 补定妆/场景…", "ok");
        const out = await api(`/api/novels/${current.id}/video/library/ensure-visuals`, {
          method: "POST",
          body: "{}",
        });
        status(
          out.message ||
            `补图已启动 · 定妆缺${(out.missing_cast || []).length} · 场景缺${(out.missing_bg || []).length}`,
          "ok"
        );
        ensureCastRefPoll();
        setTimeout(() => loadVideoLibrary(panel).catch(() => {}), 2500);
      } catch (err) {
        status(err.message, "err");
      }
    });
    panel.querySelector("[data-lib-make-bgm]")?.addEventListener("click", async () => {
      try {
        setBusy(true);
        const out = await api(`/api/novels/${current.id}/video/library/bgm`, { method: "POST", body: "{}" });
        status(`已生成 BGM：${out.path || ""}`, "ok");
        await loadVideoLibrary(panel);
      } catch (err) {
        status(err.message, "err");
      } finally {
        setBusy(false);
      }
    });
    panel.querySelectorAll("[data-lib-preview]").forEach((btn) => {
      btn.onclick = () => openCastLightbox(coverUrl(current.id, btn.dataset.libPreview), btn.dataset.libTitle || "");
    });
    panel.querySelectorAll("[data-lib-select]").forEach((btn) => {
      btn.onclick = async () => {
        const card = btn.closest(".lib-card");
        if (!card) return;
        try {
          setBusy(true);
          await api(`/api/novels/${current.id}/video/library/select`, {
            method: "POST",
            body: JSON.stringify({
              kind: card.dataset.libKind,
              path: card.dataset.libPath,
              name: card.dataset.libName || "",
              ep: card.dataset.libEp ? Number(card.dataset.libEp) : null,
              clip_id: card.dataset.libClip || "",
            }),
          });
          status(`已选用：${card.dataset.libName || card.dataset.libPath}`, "ok");
          await loadVideoLibrary(panel);
          await refreshVideo();
        } catch (err) {
          status(err.message, "err");
        } finally {
          setBusy(false);
        }
      };
    });
    panel.querySelectorAll("[data-lib-redraw]").forEach((btn) => {
      btn.onclick = async () => {
        const card = btn.closest(".lib-card");
        if (!card) return;
        const kind = card.dataset.libKind || "";
        const label = card.dataset.libName || card.dataset.libPath || "";
        const isCover = kind === "cover" || label === "封面";
        const wasGenerate = (btn.textContent || "").includes("生成");
        btn.disabled = true;
        btn.textContent = isCover ? (wasGenerate ? "生成中…" : "重绘中…") : "重绘中…";
        try {
          const promptEl = card.querySelector("[data-lib-prompt]");
          const note = (promptEl?.value || "").trim();
          const out = await api(`/api/novels/${current.id}/video/library/redraw`, {
            method: "POST",
            body: JSON.stringify({
              kind: isCover ? "cover" : kind,
              path: card.dataset.libPath || "",
              name: card.dataset.libName || "",
              ep: card.dataset.libEp ? Number(card.dataset.libEp) : null,
              clip_id: card.dataset.libClip || "",
              note,
            }),
          });
          if (isCover) {
            status(`封面已${wasGenerate ? "生成" : "重绘"}（Flux anime）`, "ok");
            await loadVideoLibrary(panel);
            await refreshVideo().catch(() => {});
          } else if (kind === "cast") {
            const jobs = out.cast_ref_jobs || {};
            if (videoState) videoState.cast_ref_jobs = jobs;
            ensureCastRefPoll();
            status(`已排队重绘定妆：${label}${note ? "（含编辑 prompt）" : ""}`, "ok");
          } else if (kind === "storyboard") {
            status(`已入队重绘分镜：${label}${note ? "（含编辑 prompt）" : ""}`, "ok");
            await refreshVideo().catch(() => {});
          } else {
            status(`已重绘场景：${label}${note ? "（含编辑 prompt）" : ""}`, "ok");
            await loadVideoLibrary(panel);
          }
        } catch (err) {
          status(err.message, "err");
          btn.disabled = false;
          btn.textContent = wasGenerate ? "生成" : "重绘";
        }
      };
    });
    panel.querySelectorAll("[data-lib-delete]").forEach((btn) => {
      btn.onclick = () => {
        const card = btn.closest(".lib-card");
        if (!card) return;
        const kind = card.dataset.libKind || "";
        const path = card.dataset.libPath || "";
        const label = card.dataset.libName || path || "";
        if (!window.confirm(`删除「${label}」？此操作不可撤销。`)) return;
        // 乐观：立刻从 UI 去掉，后台删文件+索引
        const section = card.closest(".lib-section");
        card.remove();
        if (section) {
          const h = section.querySelector(".section-h");
          const left = section.querySelectorAll(".lib-card").length;
          if (h) {
            const title = (h.textContent || "").split("·")[0].trim();
            h.textContent = `${title} · ${left}`;
          }
          if (!left) {
            const grid = section.querySelector(".lib-grid");
            if (grid) grid.replaceWith(Object.assign(document.createElement("p"), { className: "muted", textContent: "暂无" }));
          }
        }
        if (videoLibraryCache && kind && Array.isArray(videoLibraryCache[kind])) {
          videoLibraryCache[kind] = videoLibraryCache[kind].filter((it) => it.path !== path);
          if (videoLibraryCache.counts) {
            videoLibraryCache.counts[kind] = Math.max(0, (videoLibraryCache.counts[kind] || 1) - 1);
          }
        }
        status(`已删除：${label}`, "ok");
        api(`/api/novels/${current.id}/video/library/delete`, {
          method: "POST",
          body: JSON.stringify({
            kind,
            path,
            name: card.dataset.libName || "",
            ep: card.dataset.libEp ? Number(card.dataset.libEp) : null,
            clip_id: card.dataset.libClip || "",
          }),
        }).catch((err) => status(`删除未完全同步：${err.message}`, "err"));
      };
    });
    panel.querySelectorAll("[data-enter-ep]").forEach((btn) => {
      btn.onclick = () => goVideoPage("detail", { ep: Number(btn.dataset.enterEp) });
    });
  }

  function bindVideoDetailHandlers(panel, epn) {
    panel.querySelectorAll("[data-vpage]").forEach((btn) => {
      btn.onclick = () => goVideoPage(btn.dataset.vpage || "episodes");
    });
    panel.querySelectorAll("[data-video-page-back]").forEach((btn) => {
      btn.onclick = () => videoPageBack();
    });
    panel.querySelector("[data-video-back-list]")?.addEventListener("click", () => {
      goVideoPage("episodes", { push: false });
    });

    panel.querySelectorAll("[data-gen-ep]").forEach((btn) => {
      btn.onclick = async () => {
        const ep = Number(btn.dataset.genEp);
        const force = btn.dataset.genForce === "1";
        try {
          setBusy(true);
          connectStream(current.id, { reset: true });
          maybeWatchRun();
          const data = await api(`/api/novels/${current.id}/video/generate-episode`, {
            method: "POST",
            body: JSON.stringify({ ep, force, drain: true }),
          });
          status(force ? `第 ${ep} 集强制重生成中…` : `第 ${ep} 集生成中…`, "ok");
          if (data?.run || data?.job_alive !== undefined) {
            current = { ...current, run: data.run || current.run };
            await waitForJob(current.id);
            current = await api("/api/novels/" + current.id);
          }
          videoStudioView = "detail";
          videoSelectedEp = ep;
          await refreshVideo();
        } catch (err) {
          status(err.message, "err");
        } finally {
          setBusy(false);
        }
      };
    });

    panel.querySelectorAll("[data-sp-act]").forEach((btn) => {
      btn.onclick = async () => {
        const card = btn.closest(".sp-clip");
        if (!card) return;
        const ep = Number(card.dataset.spEp);
        const clipId = card.dataset.spClip;
        const act = btn.dataset.spAct;
        const visual = card.querySelector(".sp-visual")?.value ?? "";
        const dialogue = card.querySelector(".sp-dialogue")?.value ?? "";
        const targetSec = Number(card.querySelector(".sp-sec")?.value || 10);
        const note = (card.querySelector(".sp-note")?.value || "").trim();
        if (act === "rewrite" && !note) {
          status("请先填写重写建议", "err");
          return;
        }
        try {
          setBusy(true);
          await api(`/api/novels/${current.id}/video/screenplay/clip`, {
            method: "POST",
            body: JSON.stringify({
              ep,
              clip_id: clipId,
              visual,
              dialogue,
              target_sec: targetSec,
              note,
              rewrite: act === "rewrite",
              expand: act === "expand",
              regenerate: act === "regen",
              from_step: "storyboard",
            }),
          });
          videoStudioView = "detail";
          videoSelectedEp = ep;
          status(
            act === "expand"
              ? `已扩写提示：${clipId}`
              : act === "rewrite"
                ? `已重写：${clipId}`
                : act === "regen"
                  ? `已入队再生成：${clipId}`
                  : `已保存：${clipId}`,
            "ok"
          );
          await refreshVideo();
        } catch (err) {
          status(err.message, "err");
        } finally {
          setBusy(false);
        }
      };
    });

    panel.querySelectorAll("[data-tl-clip]").forEach((btn) => {
      btn.onclick = () => {
        const id = btn.dataset.tlClip;
        if (!id || id === videoSelectedClipId) return;
        videoSelectedClipId = id;
        videoStudioView = "detail";
        videoSelectedEp = epn;
        renderVideoStudio();
        requestAnimationFrame(() => {
          panel.querySelector(`.clip-rail-item.is-on`)?.scrollIntoView({ block: "nearest" });
        });
      };
    });
    panel.querySelector(".clip-rail-item.is-on")?.scrollIntoView({ block: "nearest" });

    panel.querySelectorAll("[data-retry]").forEach((btn) => {
      btn.onclick = async () => {
        const [ep, clip, step] = btn.dataset.retry.split(":");
        const row = btn.closest(".clip-card");
        const note = (row?.querySelector(".clip-note")?.value || "").trim();
        const progEl = row?.querySelector("[data-clip-progress]");
        const setClipProg = (pct, label, { err = false } = {}) => {
          if (!progEl) return;
          progEl.hidden = false;
          progEl.classList.toggle("is-error", !!err);
          progEl.classList.toggle("is-busy", !err);
          const bar = progEl.querySelector(".clip-progress-bar");
          const pctEl = progEl.querySelector(".clip-progress-pct");
          const lab = progEl.querySelector(".clip-progress-label");
          const n = Math.max(0, Math.min(100, Math.round(Number(pct) || 0)));
          if (bar) bar.style.width = `${n}%`;
          if (pctEl) pctEl.textContent = `${n}%`;
          if (lab) lab.textContent = label || "";
        };
        const STEP_HINT = {
          storyboard: "分镜图",
          tts: "配音",
          render: "成片视频",
        };
        try {
          setBusy(true);
          setClipProg(6, `${STEP_HINT[step] || step} · 入队…`);
          connectStream(current.id, { reset: true });
          maybeWatchRun();
          const data = await api(`/api/novels/${current.id}/video/retry`, {
            method: "POST",
            body: JSON.stringify({ ep: Number(ep), clip_id: clip, from_step: step, note }),
          });
          status(note ? `已按建议重跑：${clip}` : `已重跑入队：${clip}`, "ok");
          setClipProg(12, `${STEP_HINT[step] || step} · 队列启动`);
          if (data?.run || data?.job_alive) {
            current = { ...current, run: data.run || current.run };
            await waitForJob(current.id, {
              onTick: (snap) => {
                const run = snap?.run || {};
                const pct = Number(run.clip_progress != null ? run.clip_progress : run.progress) || 0;
                const msg =
                  run.clip_step_label ||
                  run.message ||
                  (run.clip_id ? `片${run.clip_id} · ${run.step || ""}` : "");
                setClipProg(Math.max(12, pct), msg || "进行中…");
                syncVideoTaskBar(videoState?.progress, videoState?.project, true, {
                  forceBusy: true,
                  forceShow: true,
                  message: msg,
                });
              },
            });
            current = await api("/api/novels/" + current.id);
            setClipProg(100, "本片步骤完成");
          }
          videoStudioView = "detail";
          videoSelectedEp = Number(ep);
          videoSelectedClipId = clip;
          await refreshVideo();
        } catch (err) {
          setClipProg(100, err.message || "失败", { err: true });
          status(err.message, "err");
        } finally {
          setBusy(false);
        }
      };
    });
  }

  function bindCastHandlers(panel, castJobs) {
    panel.querySelectorAll("[data-cast-zoom]").forEach((btn) => {
      btn.onclick = () => {
        const path = btn.dataset.castZoom;
        const name = btn.dataset.castName || "";
        if (path) openCastLightbox(coverUrl(current.id, path), name);
      };
    });
    panel.querySelectorAll("[data-cast-ref]").forEach((btn) => {
      btn.onclick = () => {
        const card = btn.closest(".cast-card");
        const note = (card?.querySelector(".cast-note")?.value || "").trim();
        enqueueCastRef(
          {
            name: btn.dataset.castRef,
            force: btn.dataset.castForce === "1",
            missing_only: btn.dataset.castForce !== "1",
            note,
          },
          note ? `已排队定妆：${btn.dataset.castRef}（含建议）` : `已排队定妆：${btn.dataset.castRef}`
        );
      };
    });
    const missBtn = panel.querySelector("[data-cast-ref-all-missing]");
    if (missBtn) {
      missBtn.onclick = () =>
        enqueueCastRef({ force: false, missing_only: true, note: "" }, "已排队：补全缺失定妆");
    }
    const forceAll = panel.querySelector("[data-cast-ref-all-force]");
    if (forceAll) {
      forceAll.onclick = () => {
        if (!window.confirm("全部角色重绘定妆？将逐个排队，其它操作仍可点。")) return;
        enqueueCastRef({ force: true, missing_only: false, note: "" }, "已排队：全部重绘定妆");
      };
    }
    if (Object.values(castJobs || {}).some((j) => j && (j.status === "running" || j.status === "queued"))) {
      ensureCastRefPoll();
    }
  }

  async function enqueueCastRef(payload, okMsg) {
    if (!current) return;
    try {
      // Do NOT setBusy — only the target card shows progress; sidebar stays clickable.
      const res = await api(`/api/novels/${current.id}/video/cast-ref`, {
        method: "POST",
        body: JSON.stringify({ ...payload, wait: false }),
      });
      const jobs = res.cast_ref_jobs || {};
      if (videoState) videoState.cast_ref_jobs = jobs;
      const q = res.queued || [];
      const already = res.already_running || [];
      status(
        okMsg ||
          (q.length
            ? `定妆已排队：${q.join("、")}`
            : already.length
              ? `已在进行：${already.join("、")}`
              : "定妆任务已受理"),
        "ok"
      );
      patchCastJobUI(jobs);
      ensureCastRefPoll();
    } catch (err) {
      status(err.message, "err");
    }
  }

  function patchCastJobUI(jobs) {
    const panel = $("video-panel");
    if (!panel || !jobs) return;
    Object.entries(jobs).forEach(([name, job]) => {
      const card = [...panel.querySelectorAll(".cast-card")].find((el) => el.dataset.castName === name);
      if (!card) return;
      const busy = job.status === "running" || job.status === "queued";
      card.classList.toggle("is-casting", busy);
      const prog = card.querySelector("[data-cast-progress]");
      if (prog) {
        if (busy || job.status === "error") {
          prog.hidden = false;
          prog.classList.toggle("is-busy", busy);
          prog.classList.toggle("is-error", job.status === "error");
          const bar = prog.querySelector(".cast-progress-bar");
          const label = prog.querySelector(".cast-progress-label");
          const pct = Math.max(0, Math.min(100, Number(job.pct) || (busy ? 8 : 0)));
          if (bar) bar.style.width = `${pct}%`;
          if (label) {
            label.textContent = `${job.message || (busy ? "定妆中…" : "")}${job.error ? ` · ${job.error}` : ""}`;
          }
        } else if (job.status === "done" || job.status === "skipped") {
          prog.hidden = false;
          prog.classList.remove("is-error");
          prog.classList.add("is-busy");
          const bar = prog.querySelector(".cast-progress-bar");
          const label = prog.querySelector(".cast-progress-label");
          if (bar) bar.style.width = "100%";
          if (label) label.textContent = job.message || "完成";
        }
      }
      card.querySelectorAll("[data-cast-ref]").forEach((b) => {
        b.disabled = busy;
      });
      const thumb = card.querySelector(".cast-thumb");
      if (thumb && thumb.tagName === "BUTTON") thumb.disabled = busy;
    });
  }

  async function refreshOneCastCard(name) {
    if (!current || !name || !videoState?.project) return;
    const panel = $("video-panel");
    if (!panel) return;
    const card = [...panel.querySelectorAll(".cast-card")].find((el) => el.dataset.castName === name);
    if (!card) return;
    const ch = (videoState.project.locks?.characters || []).find((c) => c.name === name);
    if (!ch) return;
    const refs =
      Array.isArray(ch.ref_images_ready) && ch.ref_images_ready.length
        ? ch.ref_images_ready
        : (ch.ref_images || []).filter(Boolean);
    if (!refs.length) return;
    const src = coverUrl(current.id, refs[0]);
    let thumb = card.querySelector(".cast-thumb");
    if (!thumb || thumb.classList.contains("cast-thumb-empty")) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "cast-thumb";
      btn.dataset.castZoom = refs[0];
      btn.dataset.castName = name;
      btn.title = "点击放大";
      btn.innerHTML = `<img alt="定妆 ${esc(name)}" loading="lazy" />`;
      if (thumb) thumb.replaceWith(btn);
      else card.insertBefore(btn, card.firstChild);
      thumb = btn;
      btn.onclick = () => openCastLightbox(coverUrl(current.id, refs[0]), name);
    } else {
      thumb.dataset.castZoom = refs[0];
    }
    const img = thumb.querySelector("img");
    if (img) img.src = src;
    const prog = card.querySelector("[data-cast-progress]");
    if (prog) {
      setTimeout(() => {
        prog.hidden = true;
        prog.classList.remove("is-busy", "is-error");
      }, 800);
    }
    card.classList.remove("is-casting");
    card.querySelectorAll("[data-cast-ref]").forEach((b) => {
      b.disabled = false;
      if (b.classList.contains("primary")) {
        b.classList.remove("primary");
        b.classList.add("ghost");
        b.textContent = "重绘定妆";
      }
    });
  }

  function ensureCastRefPoll() {
    if (castRefPollTimer) return;
    castRefPollTimer = setInterval(() => {
      pollCastRefJobs().catch(() => {});
    }, 1200);
    pollCastRefJobs().catch(() => {});
  }

  function stopCastRefPoll() {
    if (castRefPollTimer) {
      clearInterval(castRefPollTimer);
      castRefPollTimer = null;
    }
  }

  async function pollCastRefJobs() {
    if (!current || !inVideoStudio || castRefRefreshing) return;
    castRefRefreshing = true;
    try {
      const prev = { ...(videoState?.cast_ref_jobs || {}) };
      const data = await api(`/api/novels/${current.id}/video`);
      videoState = data;
      const jobs = data.cast_ref_jobs || {};
      patchCastJobUI(jobs);
      const finished = Object.keys(prev).filter((name) => {
        const was = prev[name];
        const now = jobs[name];
        const wasBusy = was && (was.status === "running" || was.status === "queued");
        const nowBusy = now && (now.status === "running" || now.status === "queued");
        return wasBusy && !nowBusy;
      });
      for (const name of finished) {
        const st = (jobs[name] || prev[name] || {}).status;
        if (st === "done" || st === "skipped" || !jobs[name]) {
          await refreshOneCastCard(name);
        } else if (st === "error") {
          status(`定妆失败：${name}`, "err");
        }
      }
      // 素材库页：定妆完成后替换缩略图
      if (finished.length && videoStudioView === "assets") {
        const libPanel = $("video-panel");
        if (libPanel?.querySelector("#v-library-body")) {
          await loadVideoLibrary(libPanel).catch(() => {});
        }
      }
      const active = Object.values(jobs).some((j) => j && (j.status === "running" || j.status === "queued"));
      if (!active) {
        stopCastRefPoll();
        // soft reconcile project locks without locking the whole desk
        if (finished.length) status(`定妆完成：${finished.join("、")}`, "ok");
      }
    } catch (err) {
      // keep polling; transient errors shouldn't freeze the desk
      console.warn("cast-ref poll", err);
    } finally {
      castRefRefreshing = false;
    }
  }

  function openCastLightbox(src, title) {
    if (!src) return;
    let box = document.getElementById("cast-lightbox");
    if (!box) {
      box = document.createElement("div");
      box.id = "cast-lightbox";
      box.className = "cast-lightbox";
      box.innerHTML = `<button type="button" class="cast-lightbox-close" aria-label="关闭">×</button>
        <figure><img alt="" /><figcaption></figcaption></figure>`;
      document.body.appendChild(box);
      const close = () => {
        box.hidden = true;
        box.classList.remove("on");
      };
      box.addEventListener("click", (e) => {
        if (e.target === box || e.target.classList.contains("cast-lightbox-close")) close();
      });
      document.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && box.classList.contains("on")) close();
      });
    }
    const img = box.querySelector("img");
    const cap = box.querySelector("figcaption");
    img.src = src;
    img.alt = title || "定妆";
    cap.textContent = title || "";
    box.hidden = false;
    box.classList.add("on");
  }

  function readVideoPlanInputs() {
    const fromDraft = videoPlanDraft || {};
    const epN = Math.max(
      1,
      Math.min(
        60,
        Number($("v-ep-target")?.value || fromDraft.episode_count || 1) || 1
      )
    );
    const epMin = Math.max(
      1,
      Math.min(10, Number($("v-ep-min")?.value || fromDraft.episode_min || 2) || 2)
    );
    const note = String($("v-director-note")?.value ?? fromDraft.note ?? "").trim();
    return { epN, epMin, note };
  }

  function readParseEpisodes() {
    return Array.from(document.querySelectorAll('input[name="v-parse-ep"]:checked'))
      .map((el) => Number(el.value))
      .filter((n) => n > 0)
      .sort((a, b) => a - b);
  }

  function rebuildParseEpCheckboxes(epN, { keepChecked = true } = {}) {
    const box = $("v-parse-eps");
    if (!box) return;
    const n = Math.max(1, Math.min(60, Number(epN) || 1));
    const prev = keepChecked ? new Set(readParseEpisodes()) : new Set();
    // 若无勾选且 keep：默认全选新范围
    const useAll = keepChecked && prev.size === 0;
    box.innerHTML = Array.from({ length: n }, (_, i) => {
      const idx = i + 1;
      const on = useAll || prev.has(idx) || (!keepChecked && true);
      return `<label class="v-parse-ep"><input type="checkbox" name="v-parse-ep" value="${idx}"${on ? " checked" : ""}/> <span>第 ${idx} 集</span></label>`;
    }).join("");
    box.querySelectorAll('input[name="v-parse-ep"]').forEach((el) => {
      el.addEventListener("change", syncParseGate);
    });
    syncParseGate();
  }

  function syncParseGate() {
    const selected = readParseEpisodes();
    const ok = selected.length > 0;
    const hint = $("v-parse-hint");
    if (hint) {
      hint.textContent = ok
        ? `已选 ${selected.length} 集：${selected.join("、")}`
        : "请至少勾选 1 集再分片分析";
      hint.classList.toggle("err", !ok);
    }
    const dens = $("v-btn-densify");
    if (dens && !dens.dataset.busy) {
      dens.disabled = !ok;
      dens.title = ok ? "切片 Agent 分片分析" : "须先勾选解析范围";
    }
    const dir = $("v-btn-director");
    if (dir && !dir.dataset.busy) {
      dir.disabled = false;
      dir.title = "编剧+导演分集规划（阶段A）";
    }
    const ro = $("v-confirm-parse-ro");
    if (ro) ro.textContent = selected.length ? selected.join("、") : "—";
    if (videoPlanDraft) videoPlanDraft.parse_episodes = selected;
    else if (selected.length) videoPlanDraft = { ...(videoPlanDraft || {}), parse_episodes: selected };
  }

  async function saveVideoScreenplay() {
    if (!current) {
      status("请先打开一本书", "err");
      return null;
    }
    const base = structuredClone
      ? structuredClone(videoState?.project?.screenplay || {})
      : JSON.parse(JSON.stringify(videoState?.project?.screenplay || {}));
    let eps = Array.isArray(base.episodes) ? base.episodes : [];
    if (!eps.length) {
      status("尚无分集剧本，请先运行导演提纯", "err");
      return null;
    }
    const texts = {};
    document.querySelectorAll("[data-ep-script]").forEach((el) => {
      const idx = Number(el.dataset.epScript || 0);
      if (idx > 0) texts[idx] = String(el.value || "");
    });
    eps = eps.map((ep) => {
      const idx = Number(ep.index || 0);
      const next = { ...ep };
      if (texts[idx] != null) next.script_text = texts[idx];
      return next;
    });
    const payload = {
      ...base,
      format: "video_screenplay",
      episode_count: eps.length,
      episodes: eps,
    };
    const btn = $("v-btn-save-screenplay");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "保存中…";
    }
    status(`正在保存 ${eps.length} 集剧本…`);
    try {
      const saved = await api(`/api/novels/${current.id}/video/screenplay`, {
        method: "PUT",
        body: JSON.stringify({ screenplay: payload }),
      });
      videoState = {
        ...(videoState || {}),
        exists: true,
        project: saved,
        progress: videoState?.progress || {},
      };
      status(`剧本已保存：${(saved.screenplay || {}).episode_count || eps.length} 集`, "ok");
      await refreshVideo();
      return saved;
    } catch (err) {
      status(err.message || "保存剧本失败", "err");
      throw err;
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = "保存剧本";
      }
    }
  }

  async function saveVideoPlan() {
    if (!current) {
      status("请先打开一本书", "err");
      return null;
    }
    const { epN, epMin } = readVideoPlanInputs();
    const btn = $("v-btn-save-plan");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "保存中…";
    }
    setBusy(true);
    status(`正在保存规划：${epN} 集…`);
    try {
      const saved = await api(`/api/novels/${current.id}/video/plan`, {
        method: "POST",
        body: JSON.stringify({ episode_count: epN, episode_min: epMin }),
      });
      const got = Number(saved?.episode_count_target || saved?.episode_count || 0) || 0;
      const epsN = (saved?.episodes || []).length;
      if (got !== epN) {
        throw new Error(`保存后服务端集数为 ${got || "?"}，不是你填的 ${epN}`);
      }
      videoPlanDraft = null;
      videoState = {
        ...(videoState || {}),
        exists: true,
        project: saved,
        progress: videoState?.progress || {},
      };
      status(`规划已锁定：${epN} 集 × ${epMin} 分钟（列表 ${epsN}）`, "ok");
      videoStudioView = "episodes";
      videoSelectedEp = null;
      syncVideoHash({ push: true });
      await refreshVideo();
      const shown = Number(videoState?.project?.episode_count_target || 0) || 0;
      if (shown !== epN) {
        status(`已保存 ${epN} 集，但刷新仍显示 ${shown}——请强刷后再试`, "err");
      }
      return saved;
    } catch (err) {
      status(err.message || "保存规划失败", "err");
      return null;
    } finally {
      setBusy(false);
      if (btn) {
        btn.disabled = false;
        btn.textContent = "保存规划";
      }
    }
  }


  async function saveVideoPolish() {
    if (!current) return;
    const body = {
      bgm_enabled: !!$("v-bgm-on")?.checked,
      bgm_volume: Number($("v-bgm-vol")?.value || 0.22),
      sfx_enabled: !!$("v-sfx-on")?.checked,
      sfx_volume: 0.35,
      subtitle_preset: $("v-sub-preset")?.value || "plain",
    };
    setBusy(true);
    try {
      await api(`/api/novels/${current.id}/video/plan`, {
        method: "POST",
        body: JSON.stringify(body),
      });
      status("精修已保存（合集时生效）", "ok");
      videoStudioView = "export";
      await refreshVideo();
    } finally {
      setBusy(false);
    }
  }

  async function runFullRepurify() {
    if (!current) return;
    const ok1 = window.confirm(
      "将清空：\n" +
        "· 规划（分集计划/导演意见/提纯大纲）\n" +
        "· 分镜/成片（episodes、封面、导出包）\n" +
        "· 任务队列\n" +
        "· 定妆与素材库资产（locks）\n\n" +
        "保留：小说正文。\n\n确定继续？"
    );
    if (!ok1) return;
    const phrase = window.prompt('二次确认：请输入「全部重新提纯」', "");
    if (phrase !== "全部重新提纯") {
      status("已取消：确认语不匹配", "err");
      return;
    }
    const parseEps = readParseEpisodes();
    let runDir = window.confirm("清空后是否立刻运行导演提纯？\n（取消=只清空，稍后再点「运行导演提纯」）");
    if (runDir && !parseEps.length) {
      status("立刻提纯须先勾选解析范围；已改为只清空", "err");
      runDir = false;
    }
    const { epN, epMin, note } = readVideoPlanInputs();
    setBusy(true);
    try {
      connectStream(current.id, { reset: true });
      maybeWatchRun();
      const data = await api(`/api/novels/${current.id}/video/full-repurify`, {
        method: "POST",
        body: JSON.stringify({
          confirm: "全部重新提纯",
          keep_library: false,
          run_director: !!runDir,
          episode_count: epN,
          episode_min: epMin,
          note: note || "",
          parse_episodes: parseEps,
        }),
      });
      const nDel = (data.deleted || []).length;
      status(
        `已全部重新提纯：清 ${nDel} 项` + (runDir ? " · 导演提纯已启动" : " · 可再点「运行导演提纯」"),
        "ok"
      );
      if (data?.run || data?.job_alive) {
        current = { ...current, run: data.run || current.run };
        if (runDir) await waitForJob(current.id);
      }
      videoStudioView = "purify";
      videoSelectedEp = null;
      current = await api("/api/novels/" + current.id);
      await refreshVideo();
    } finally {
      setBusy(false);
    }
  }

  async function runVideoAction(act) {
    if (!current) {
      status("请先打开一本书再操作视频", "err");
      return;
    }
    // 立刻给反馈，避免「点了没反应」
    if (act === "director") status("已点「分集规划」…");
    else if (act === "densify") status("已点「分片分析」…");
    else if (act === "confirm") status("已点「确定进入下一步」…");
    else if (act === "drain") status("已点「继续跑队列」…");
    if (act === "export") {
      await api(`/api/novels/${current.id}/video/export`, { method: "POST" });
      window.open(`/api/novels/${current.id}/video/export.zip`, "_blank");
      status("视频导出包已开始下载", "ok");
      return;
    }
    if (act === "step") {
      setBusy(true);
      try {
        await api(`/api/novels/${current.id}/video/queue`, {
          method: "POST",
          body: JSON.stringify({ max_steps: 1, drain: false }),
        });
        status("已执行 1 步", "ok");
        await refreshVideo();
      } finally {
        setBusy(false);
      }
      return;
    }
    let path = "";
    let body = {};
    let label = "";
    if (act === "director") {
      path = `/api/novels/${current.id}/video/director`;
      label = "分集规划";
      const { epN, epMin, note } = readVideoPlanInputs();
      const parseEps = readParseEpisodes();
      const dirBtns = document.querySelectorAll('[data-vact="director"]');
      dirBtns.forEach((b) => {
        if (!b.dataset.label) b.dataset.label = b.textContent;
        b.dataset.busy = "1";
        b.disabled = true;
        b.textContent = "规划中…";
      });
      syncVideoTaskBar(videoState?.progress, videoState?.project, false, {
        forceBusy: true,
        forceShow: true,
        phase: "outline",
        message: `先保存规划 ${epN} 集…`,
      });
      status(`分集规划：先保存 ${epN} 集…`);
      try {
        const saved = await api(`/api/novels/${current.id}/video/plan`, {
          method: "POST",
          body: JSON.stringify({ episode_count: epN, episode_min: epMin }),
        });
        videoPlanDraft = null;
        videoState = {
          ...(videoState || {}),
          exists: true,
          project: saved,
          progress: videoState?.progress || {},
        };
        status(`规划已锁定 ${epN} 集，启动编剧+导演…`, "ok");
        syncVideoTaskBar(videoState?.progress, saved, false, {
          forceBusy: true,
          forceShow: true,
          phase: "outline",
          message: `分集规划 · ${epN} 集`,
        });
      } catch (err) {
        dirBtns.forEach((b) => {
          b.disabled = false;
          delete b.dataset.busy;
          b.textContent = b.dataset.label || "分集规划";
        });
        syncParseGate();
        syncVideoTaskBar(videoState?.progress, videoState?.project, false, {
          forceShow: true,
          error: true,
          message: err.message || "保存规划失败",
        });
        status(err.message || "保存规划失败，规划未启动", "err");
        return;
      }
      body = {
        episode_count: epN,
        episode_min: epMin,
        note,
        parse_episodes: parseEps.length ? parseEps : undefined,
      };
    } else if (act === "densify") {
      path = `/api/novels/${current.id}/video/densify`;
      label = "分片分析";
      const parseEps = readParseEpisodes();
      if (!parseEps.length) {
        status("请先勾选解析范围（至少 1 集）再分片", "err");
        syncParseGate();
        return;
      }
      const densBtns = document.querySelectorAll('[data-vact="densify"]');
      densBtns.forEach((b) => {
        if (!b.dataset.label) b.dataset.label = b.textContent;
        b.dataset.busy = "1";
        b.disabled = true;
        b.textContent = "分片中…";
      });
      syncVideoTaskBar(videoState?.progress, videoState?.project, false, {
        forceBusy: true,
        forceShow: true,
        phase: "slice",
        message: `分片 · 集 ${parseEps.join("、")}`,
      });
      body = { parse_episodes: parseEps, note: readVideoPlanInputs().note || "" };
    } else if (act === "confirm") {
      path = `/api/novels/${current.id}/video/confirm`;
      label = "确认设定→定妆";
      const { epN, epMin } = readVideoPlanInputs();
      // 先读完提纯页表单，再切 tab（切页会卸掉 DOM）
      const portrait =
        document.querySelector('input[name="v-portrait"]:checked')?.value ||
        $("v-portrait-mode")?.querySelector("input:checked")?.value ||
        videoState?.project?.render?.portrait_mode ||
        "basic";
      const parseEps = Array.from(document.querySelectorAll('input[name="v-parse-ep"]:checked'))
        .map((el) => Number(el.value))
        .filter((n) => n > 0);
      const aspectVal = $("v-aspect")?.value || videoState?.project?.render?.aspect || "16:9";
      const resVal = $("v-resolution")?.value || videoState?.project?.render?.resolution || "720p";
      const styleVal = $("v-style")?.value || videoState?.project?.render?.style || "live";
      const kindVal = $("v-video-kind")?.value || videoState?.project?.render?.video_kind || "short_drama";
      body = {
        accepted: true,
        episode_count: epN,
        total_sec: epN * epMin * 60,
        aspect: aspectVal,
        resolution: resVal,
        style: styleVal,
        video_kind: kindVal,
        portrait_mode: portrait,
        parse_episodes: parseEps.length ? parseEps : undefined,
      };
      const confirmBtns = document.querySelectorAll('[data-vact="confirm"]');
      confirmBtns.forEach((b) => {
        if (!b.dataset.label) b.dataset.label = b.textContent;
        b.disabled = true;
        b.textContent = "确认中…";
      });
      syncVideoTaskBar(videoState?.progress, videoState?.project, false, {
        forceBusy: true,
        forceShow: true,
        phase: "confirm",
        message: `确认设定 · ${epN} 集…`,
      });
      try {
        status(`确认设定：先锁定 ${epN} 集规划…`);
        const saved = await api(`/api/novels/${current.id}/video/plan`, {
          method: "POST",
          body: JSON.stringify({ episode_count: epN, episode_min: epMin }),
        });
        videoPlanDraft = null;
        videoState = {
          ...(videoState || {}),
          exists: true,
          project: saved,
          progress: videoState?.progress || {},
        };
      } catch (err) {
        confirmBtns.forEach((b) => {
          b.disabled = false;
          b.textContent = b.dataset.label || "确定进入下一步";
        });
        status(err.message || "保存规划失败", "err");
        return;
      }
      // 立刻切到定妆 tab（hash 同步），避免「点了还停在提纯」
      goVideoPage("cast", { push: true });
      syncVideoTaskBar(videoState?.progress, videoState?.project, false, {
        forceBusy: true,
        forceShow: true,
        phase: "confirm",
        message: `定妆包装中 · ${epN} 集…`,
      });
    } else if (act === "drain") {
      path = `/api/novels/${current.id}/video/queue`;
      label = "跑视频队列";
      body = { drain: true, max_steps: 1 };
    } else return;

    try {
      connectStream(current.id, { reset: true });
      maybeWatchRun();
      const data = await run(label, path, { method: "POST", body: JSON.stringify(body) });
      if (data?.run || data?.job_alive !== undefined) {
        current = { ...current, ...(data.id ? data : {}), run: data.run || current.run };
        if (act === "director") {
          syncVideoTaskBar(videoState?.progress, videoState?.project, false, {
            forceBusy: true,
            forceShow: true,
            phase: "director",
            message: (data.run && data.run.message) || "导演提纯进行中…",
          });
        }
        await waitForJob(current.id);
        current = await api("/api/novels/" + current.id);
        if (current?.run?.status === "error") {
          throw new Error(current.run.error || current.run.message || "任务失败");
        }
      }
      await refreshVideo();
      if (act === "director") {
        goVideoPage("purify", { push: false });
        const n = Number(videoState?.project?.episode_count_target || 0) || 0;
        status(`分集规划完成 · 锁定 ${n} 集 · 可勾选解析集分片`, "ok");
      } else if (act === "densify") {
        goVideoPage("purify", { push: false });
        status(`分片完成 · 可确认设定进定妆`, "ok");
      } else if (act === "confirm") {
        // 保持定妆页（已在请求前切过）；再刷一次保证状态/进度条更新
        goVideoPage("cast", { push: false });
        status("已进入定妆 · 锁脸包装进行中或已就绪", "ok");
      } else {
        status(label + "完成", "ok");
      }
      renderBookCover();
    } catch (err) {
      status(err.message || label + "失败", "err");
      syncVideoTaskBar(videoState?.progress, videoState?.project, false, {
        forceShow: true,
        error: true,
        message: err.message || label + "失败",
      });
      await refreshVideo().catch(() => {});
    } finally {
      if (act === "director") {
        document.querySelectorAll('[data-vact="director"]').forEach((b) => {
          delete b.dataset.busy;
          b.disabled = false;
          b.textContent = b.dataset.label || "分集规划";
        });
        syncParseGate();
      }
      if (act === "densify") {
        document.querySelectorAll('[data-vact="densify"]').forEach((b) => {
          delete b.dataset.busy;
          b.disabled = false;
          b.textContent = b.dataset.label || "分片分析";
        });
        syncParseGate();
      }
      if (act === "confirm") {
        document.querySelectorAll('[data-vact="confirm"]').forEach((b) => {
          b.disabled = false;
          b.textContent = b.dataset.label || "确定进入下一步";
        });
      }
    }
  }

  function taskTitle(run) {
    const task = run?.task || "";
    if (task === "write_book") return "一键写完全书";
    if (task === "review_range") return "全书审校修补";
    if (task === "short_story") return "短篇写作";
    if (task === "rewrite_range") return "批量重写";
    if (task === "rewrite_all") return "全书重写";
    if (task === "video_pipeline") return "视频流水线";
    if (run?.goal_chapters) return "连写任务";
    if (run?.status === "running") return "写作任务";
    return "任务进度";
  }

  function pushProgressLog(line) {
    if (!line) return;
    if (progressLog[progressLog.length - 1] === line) return;
    progressLog.push(line);
    progressLog = progressLog.slice(-40);
  }

  function stopStream() {
    if (streamEs) {
      try {
        streamEs.close();
      } catch (_) {}
      streamEs = null;
    }
  }

  function streamBoxes() {
    return [$("task-stream"), $("video-task-stream")].filter(Boolean);
  }

  function appendStreamRow(row) {
    const boxes = streamBoxes();
    if (!boxes.length || !row) return;
    const seq = Number(row.seq || 0);
    // 后台 runlog.clear 后 seq 从 1 重计；若不重置会把新日志全部丢掉 → 输出流空白
    if (seq > 0 && streamSeq > 0 && seq + 2 < streamSeq) {
      streamSeq = 0;
      boxes.forEach((b) => {
        b.textContent = "";
      });
    }
    if (seq && seq <= streamSeq && row.kind !== "end") return;
    if (seq) streamSeq = Math.max(streamSeq, seq);
    const kind = row.kind || "info";
    const at = (row.at || "").replace("T", " ").replace(/\+00:00$/, "Z");
    const text = `${at ? at + " " : ""}${row.text || ""}`;
    for (const box of boxes) {
      const line = document.createElement("div");
      line.className = `stream-line kind-${kind}`;
      line.textContent = text;
      box.appendChild(line);
      while (box.childNodes.length > 800) box.removeChild(box.firstChild);
      box.scrollTop = box.scrollHeight;
    }
  }

  function connectStream(novelId, { reset = false } = {}) {
    if (!novelId) return;
    if (reset) {
      streamSeq = 0;
      streamBoxes().forEach((b) => {
        b.textContent = "";
      });
      stopStream();
    }
    if (streamEs && streamNovelId === novelId) return;
    stopStream();
    streamNovelId = novelId;
    const panel = $("task-progress");
    if (panel) panel.hidden = false;
    const vbar = $("task-progress-video");
    if (vbar) vbar.hidden = false;
    const url = `/api/novels/${novelId}/stream?after=${streamSeq}`;
    streamEs = new EventSource(url);
    streamEs.onmessage = (ev) => {
      try {
        appendStreamRow(JSON.parse(ev.data));
      } catch (_) {}
    };
    streamEs.addEventListener("ping", () => {});
    streamEs.onerror = () => {
      // browser will retry EventSource; if job ended, pullRun will stop watch
    };
  }

  function phaseLabel(phase) {
    const map = {
      select: "选章",
      outline: "写细纲",
      outline_done: "细纲完成",
      draft: "起草正文",
      draft_done: "草稿完成",
      iterate: "审校改写",
      iterate_done: "改写完成",
      commit: "定稿",
      committed: "已定稿",
      done: "完成",
      batch_start: "开始连写",
      book_start: "开始写书",
      review_start: "全书审校",
      review_done: "审校修补完成",
      short_start: "短篇启动",
      short_plan: "短篇规划",
      short_draft: "短篇正文",
      short_review: "短篇审校",
      short_done: "短篇完成",
    };
    return map[phase] || phase || "—";
  }

  function setTaskBarExpanded(expanded) {
    const panel = $("task-progress");
    const body = $("task-progress-body");
    const toggle = $("task-progress-toggle");
    const hint = $("task-progress-toggle-hint");
    if (!panel) return;
    panel.classList.toggle("collapsed", !expanded);
    if (body) body.hidden = !expanded;
    if (toggle) toggle.setAttribute("aria-expanded", expanded ? "true" : "false");
    if (hint) hint.textContent = expanded ? "收起（正文在下方）" : "展开控制 · 详情在右侧栏";
  }

  function renderProgress(run, stats, snap) {
    const panel = $("task-progress");
    const side = $("task-progress-side-body");
    if (!panel || !side) return;
    run = run || current?.run || {};
    snap = snap || {};
    const live = snap.live || run.live || {};
    const outputs = snap.outputs || run.outputs || snap.recent_chapters || [];
    const currentCh = snap.current_chapter || null;
    const done = Number(run.done || 0);
    const goal = Number(run.goal_chapters || 0);
    const busy = !!run.job_alive || run.status === "running";
    const pct =
      goal > 0
        ? Math.min(100, Math.round((Math.min(done, goal) / goal) * 100))
        : run.status === "idle" && (run.step === "book_done" || run.step === "short_done")
          ? 100
          : 0;
    const goalHint =
      goal > 0 && done >= goal && !busy
        ? `目标${goal}已达成（现有${done}章）。把「全书目标」调高后再写。`
        : "";
    // 已完成的 100% 任务默认只留细条/侧栏，不霸屏
    const finishedQuiet =
      !busy &&
      run.status !== "error" &&
      !run.interrupted &&
      ((goal > 0 && done >= goal) || ["short_done", "book_done", "done", "idle"].includes(String(run.step || "")));
    const show =
      busy ||
      run.status === "error" ||
      (!finishedQuiet && goal > 0 && !!(run.step || run.message)) ||
      (!finishedQuiet && !!live.text_preview) ||
      (!finishedQuiet && outputs && outputs.length) ||
      (busy && !!($("task-stream") && $("task-stream").childNodes.length));
    // 完成态仍显示一条 100% 摘要，方便知道任务结束，但不展开
    const showStrip = show || (finishedQuiet && (goal > 0 || run.message || run.step));
    panel.hidden = !showStrip;
    panel.classList.toggle("is-running", busy);
    panel.classList.toggle("is-error", run.status === "error");
    if (!busy || finishedQuiet) setTaskBarExpanded(false);
    $("task-progress-title").textContent = taskTitle(run);
    $("task-progress-pct").textContent = goal > 0 ? `${pct}% · ${done}/${goal}` : busy ? "进行中" : "—";
    $("task-progress-fill").style.width = `${pct}%`;
    const msg = live.detail || run.message || run.step || (busy ? "写作中…" : "待命");
    const chapter =
      (live.number != null ? `当前第${live.number}章` : "") ||
      (run.current_chapter != null ? `当前第${run.current_chapter}章` : "");
    const wpc = Number(run.words_per_chapter || stats?.words_per_chapter || current?.meta?.words_per_chapter || 0);
    const wordsGoal = Number(run.words_goal || stats?.words_goal || (goal > 0 && wpc ? goal * wpc : 0));
    const wordsDone = Number(run.words_done || stats?.words || 0);
    const wordsLine =
      wpc > 0
        ? `每章目标约${wpc}字` +
          (wordsGoal > 0 ? ` · 全书目标约${wordsGoal}字` : "") +
          (wordsDone > 0 ? ` · 已写约${wordsDone}字` : "")
        : wordsDone > 0
          ? `已写约${wordsDone}字`
          : "";
    const statsLine = stats
      ? `书内 ${stats.committed} 定稿 / ${stats.drafted} 有正文 / 共 ${stats.chapters} 章${
          stats.words != null ? ` / 约${stats.words}字` : ""
        }`
      : "";
    $("task-progress-meta").textContent = [
      msg,
      goalHint,
      goal > 0 ? `进度 ${done}/${goal} 章` : "",
      wordsLine,
      chapter,
      live.title ? `《${live.title}》` : "",
    ]
      .filter(Boolean)
      .join(" · ");

    // Offer explicit续写 when worker is dead after interrupt (toolbar may be easy to miss).
    let resumeBar = document.getElementById("task-resume-bar");
    const body = $("task-progress-body");
    if (!resumeBar && body) {
      resumeBar = document.createElement("div");
      resumeBar.id = "task-resume-bar";
      resumeBar.className = "row";
      resumeBar.style.cssText = "margin-top:8px;gap:8px;flex-wrap:wrap";
      body.insertBefore(resumeBar, body.firstChild);
    }
    // Only show「续写中断」for real worker death / service restart — not review/length soft fails.
    const errText = String(run.error || "");
    const reallyInterrupted =
      !!run.interrupted ||
      (run.status === "error" && /中断|服务重启|进程退出|进程不在运行|续写继续|点「续写」/.test(errText));
    const canResumePanel = !busy && reallyInterrupted && !run.job_alive;
    if (resumeBar) {
      if (canResumePanel) {
        resumeBar.hidden = false;
        resumeBar.innerHTML = `<button type="button" class="primary" id="task-resume-job">续写中断的任务</button>
          <span class="muted" style="font-size:12px">进度保留，点此继续</span>`;
        const btn = $("task-resume-job");
        if (btn) btn.onclick = () => relaunchInterruptedJob();
        setTaskBarExpanded(true);
      } else {
        resumeBar.hidden = true;
        resumeBar.innerHTML = "";
      }
    }

    const phases = ["outline", "draft", "iterate", "commit", "committed"];
    const phaseNow = live.phase || run.step || "";
    const phaseBox = $("task-progress-phases");
    if (phaseBox) {
      phaseBox.innerHTML = phases
        .map((p) => {
          const on =
            phaseNow === p ||
            phaseNow === `${p}_done` ||
            (p === "committed" && ["committed", "done"].includes(phaseNow));
          const passed =
            phases.indexOf(p) < phases.findIndex((x) => phaseNow.startsWith(x)) ||
            ["committed", "done"].includes(phaseNow);
          return `<span class="phase-chip ${on ? "on" : ""} ${passed && !on ? "done" : ""}">${esc(phaseLabel(p))}</span>`;
        })
        .join("");
    }

    const beats = (live.beats || currentCh?.beats || []).map((b) => `<li>${esc(b)}</li>`).join("");
    const textPreview = live.text_preview || currentCh?.text || "";
    const extra = $("task-progress-extra");
    if (extra) {
      extra.innerHTML = `
        ${beats ? `<div class="live-beats"><div class="live-text-h">本章细纲</div><ul>${beats}</ul></div>` : ""}
        ${
          textPreview
            ? `<div class="live-text"><div class="live-text-h">正在写的内容${live.text_chars ? `（${live.text_chars}字）` : ""}</div><pre>${esc(String(textPreview).slice(0, 600))}</pre></div>`
            : busy
              ? `<div class="live-text muted">正文生成中；完整输出流在右侧栏。</div>`
              : ""
        }
      `;
    }

    if (!showStrip) {
      side.innerHTML = `<span class="muted">当前没有进行中的写作任务。</span>`;
      return;
    }
    side.innerHTML = `
      <div><strong>${esc(taskTitle(run))}</strong><span class="pct">${goal > 0 ? `${done}/${goal}（${pct}%）` : busy ? "进行中" : ""}</span></div>
      <div>${esc(msg)}</div>
      ${chapter ? `<div class="muted">${esc(chapter)}${live.title ? " · " + esc(live.title) : ""}</div>` : ""}
      <div class="muted">阶段：${esc(phaseLabel(phaseNow))}</div>
      ${statsLine ? `<div class="muted">${esc(statsLine)}</div>` : ""}
      ${textPreview ? `<div class="side-preview"><strong>正文摘录</strong><pre>${esc(String(textPreview).slice(0, 900))}</pre></div>` : ""}
      ${run.error ? `<div class="muted">错误：${esc(run.error)}</div>` : ""}
      <div class="muted">下方为任务输出流；中间「设定/大纲/写作」正文始终可看。</div>
    `;
  }

  function stopWatchRun() {
    if (progressTimer) {
      clearInterval(progressTimer);
      progressTimer = null;
    }
  }

  async function pullRun(novelId) {
    const snap = await api(`/api/novels/${novelId}/run`);
    if (!current || current.id !== novelId) return snap;
    current.run = snap.run || {};
    // Fallback: if EventSource missed lines, hydrate from poll snapshot.
    for (const row of snap.stream || []) appendStreamRow(row);
    connectStream(novelId);
    renderProgress(snap.run, snap.stats, snap);
    if (snap.stats && current.meta) {
      const fmt = (current.meta.format || "serial") === "short_story" ? "短篇" : "连载";
      $("book-meta").textContent = `${fmt} · ${current.meta.genre} · 定稿 ${snap.stats.committed}/${snap.stats.chapters}${
        snap.stats.words != null ? ` · 约${snap.stats.words}字` : ""
      }`;
    }
    // Keep chapter list in sync while one-click / autorun writes chapters.
    if (snap.chapter_index) applyChapterIndex(snap.chapter_index);
    const run = snap.run || {};
    const liveNo = snap.live?.number || run.current_chapter;
    if (liveNo != null && selectedChapter !== liveNo) {
      selectedChapter = liveNo;
    }
    renderChapters();
    // Live-update writing tab only — 绝不强制跳离设定/大纲等页
    if (snap.current_chapter && snap.current_chapter.text) {
      const liveText = snap.current_chapter.text || "";
      if (tab === "text" && $("edit-text")) {
        if ($("edit-text").value !== liveText) $("edit-text").value = liveText;
        const titleNode = document.querySelector("#panel .editor-title span, #panel .section-h");
        if (titleNode && snap.current_chapter.title) {
          if (titleNode.tagName === "SPAN") {
            titleNode.textContent = `第${snap.current_chapter.number}章`;
          }
        }
      } else if (tab === "text" && !$("edit-text")) {
        selectedChapter = snap.current_chapter.number;
        renderPanel();
      }
    }
    if (snap.stats && snap.stats.suggested_goal) {
      const goalInput = Number($("book-chapters").value) || 0;
      if (goalInput && goalInput < snap.stats.committed) {
        $("book-chapters").value = snap.stats.suggested_goal;
      }
    }
    if (run.status === "running" && run.job_alive) {
      status((snap.live && snap.live.detail) || run.message || "写作进行中…");
    } else if (run.status === "error") {
      status(run.error || run.message || "任务中断", "err");
    }
    return snap;
  }

  function maybeWatchRun() {
    stopWatchRun();
    if (!current) return;
    const run = current.run || {};
    // Only trust a live worker; heal stale running via /run.
    if (!run.job_alive) {
      renderProgress(run, null, { live: run.live, events: run.events, outputs: run.outputs });
      if (run.status === "running") {
        pullRun(current.id).catch(() => {});
      }
      // keep stream connected briefly to drain remaining lines
      connectStream(current.id);
      return;
    }
    connectStream(current.id);
    progressTimer = setInterval(() => {
      pullRun(current.id).catch((err) => status(err.message || "进度刷新失败", "err"));
    }, 1000);
    pullRun(current.id).catch((err) => status(err.message || "进度刷新失败", "err"));
  }

  async function waitForJob(novelId, { onTick } = {}) {
    jobWaiting = true;
    try {
      for (;;) {
        let snap;
        try {
          snap = await pullRun(novelId);
        } catch (err) {
          status(err.message || "网络中断，重试进度…", "err");
          await new Promise((r) => setTimeout(r, 1500));
          continue;
        }
        if (typeof onTick === "function") {
          try {
            onTick(snap);
          } catch (_) {}
        }
        const run = snap.run || {};
        // Background worker is source of truth; chapter steps may briefly set idle.
        if (!run.job_alive) return snap;
        await new Promise((r) => setTimeout(r, 1000));
      }
    } finally {
      jobWaiting = false;
    }
  }

  function renderBooks() {
    $("book-grid").innerHTML =
      novels
        .map((item) => {
          const cover = item.video?.cover
            ? `<img class="book-card-cover" src="${coverUrl(item.id, item.video.cover)}" alt="" />`
            : "";
          const vpill = item.video?.has_project
            ? `<span class="pill">视频 ${esc(item.video.status || "已建")}</span>`
            : "";
          return `
        <div class="book-card" data-id="${item.id}">
          ${cover}
          <strong>${esc(item.title)}</strong>
          <div class="muted">${esc(item.format === "short_story" ? "短篇" : "连载")} · ${esc(item.genre)}</div>
          <div class="muted">${esc((item.topic || "").slice(0, 48))}</div>
          <div><span class="pill">定稿 ${item.committed}/${item.chapters}</span>${vpill}</div>
        </div>`;
        })
        .join("") || `<p class="empty">还没有书。先在右边对话。</p>`;
    document.querySelectorAll(".book-card").forEach((node) => {
      node.onclick = () => openNovel(node.dataset.id);
    });
  }

  function cleanChatText(s) {
    return String(s ?? "")
      .replace(/<think>[\s\S]*?<\/think>/gi, "")
      .replace(/<\/?think>/gi, "")
      .replace(/^\s*本轮：\s*联网摘要\s*→\s*创意分析\s*→\s*答复\s*/u, "")
      .replace(/^\s*本轮：\s*创意分析\s*→\s*答复\s*/u, "")
      .replace(/\uFFFD+/g, "")
      .replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F]/g, "");
  }

  // 豆包式直出：不再展示「联网摘要→创意分析→答复」工序条
  function setChatSkills(_skills, _research, _agents, _flowLabel) {
    const el = $("chat-skills");
    if (!el) return;
    el.hidden = true;
    el.textContent = "";
  }

  function setChatFlowProgress(_evt) {
    // no-op：进度条已弃用，避免「分析中」卡住感
    clearChatFlowProgress();
  }

  function clearChatFlowProgress() {
    const wrap = $("chat-flow-steps");
    const detail = $("chat-flow-detail");
    if (wrap) {
      wrap.hidden = true;
      wrap.querySelectorAll(".chat-flow-step").forEach((node) => {
        node.classList.remove("is-active", "is-done");
      });
    }
    if (detail) detail.textContent = "";
    const skills = $("chat-skills");
    if (skills) {
      skills.hidden = true;
      skills.textContent = "";
    }
  }

  function assistantWho() {
    return "顾问";
  }

  function makeChatMsgEl(m, i, streamIdx) {
    const isUser = m.role === "user";
    const el = document.createElement("article");
    el.className =
      "chat-msg " +
      (isUser ? "chat-msg--user" : "chat-msg--assistant") +
      (streamIdx === i ? " chat-msg--streaming" : "");
    el.dataset.idx = String(i);
    el.dataset.role = isUser ? "user" : "assistant";

    const role = document.createElement("div");
    role.className = "chat-msg__role";
    role.textContent = isUser ? "你" : assistantWho();

    const text = document.createElement("div");
    text.className = "chat-msg__text";
    const body = cleanChatText(m.content || "");
    const imgs = Array.isArray(m.images) ? m.images.filter((x) => x && (x.url || x.data)) : [];
    text.textContent = body || (streamIdx === i ? "…" : imgs.length ? "" : "");

    el.append(role, text);
    if (imgs.length) {
      const row = document.createElement("div");
      row.className = "chat-msg__images";
      imgs.forEach((img) => {
        const href = img.url || img.data || "";
        if (!href) return;
        const a = document.createElement("a");
        a.href = href;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.title = img.name || "图片";
        const pic = document.createElement("img");
        pic.src = href;
        pic.alt = img.name || "附图";
        a.appendChild(pic);
        row.appendChild(a);
      });
      if (row.childNodes.length) el.appendChild(row);
    }
    return el;
  }

  function renderChat(opts = {}) {
    const log = $("chat-log");
    if (!log) return;
    const messages = chat?.messages || [];
    const streamIdx = opts.streamIdx;
    const frag = document.createDocumentFragment();
    messages.forEach((m, i) => frag.appendChild(makeChatMsgEl(m, i, streamIdx)));
    log.replaceChildren(frag);
    log.scrollTop = log.scrollHeight;
  }

  function paintChatStream(idx) {
    const log = $("chat-log");
    const m = chat?.messages?.[idx];
    if (!log || !m) {
      renderChat({ streamIdx: idx });
      return;
    }
    let el = log.querySelector(`.chat-msg[data-idx="${idx}"]`);
    if (!el) {
      renderChat({ streamIdx: idx });
      el = log.querySelector(`.chat-msg[data-idx="${idx}"]`);
    }
    if (!el) return;
    el.classList.add("chat-msg--streaming");
    // 只改唯一正文节点；禁止追加兄弟节点
    let text = el.querySelector(":scope > .chat-msg__text");
    if (!text) {
      text = document.createElement("div");
      text.className = "chat-msg__text";
      el.appendChild(text);
    }
    // 清掉误入的多余正文节点 / 裸文本
    [...el.children].forEach((child) => {
      if (child.classList.contains("chat-msg__text") && child !== text) child.remove();
      if (child.classList.contains("bubble-body") || child.classList.contains("who")) child.remove();
    });
    [...el.childNodes].forEach((n) => {
      if (n.nodeType === Node.TEXT_NODE) n.remove();
    });
    text.textContent = cleanChatText(m.content || "") || "…";
    log.scrollTop = log.scrollHeight;
  }

  function applyChapterIndex(index) {
    if (!current || !Array.isArray(index)) return false;
    const prevBy = Object.fromEntries((current.chapters || []).map((c) => [Number(c.number), c]));
    const next = index
      .filter((s) => Number(s.number) > 0)
      .map((stub) => {
        const n = Number(stub.number);
        const prev = prevBy[n] || {};
        return {
          ...prev,
          number: n,
          title: stub.title != null ? stub.title : prev.title || "",
          status: stub.status || prev.status || "",
          summary: stub.summary != null ? stub.summary : prev.summary || "",
          chars: (() => {
            const body = countChars(
              (stub.text != null ? stub.text : prev.text) ||
                (stub.draft != null ? stub.draft : prev.draft) ||
                ""
            );
            if (body > 0) return body;
            return stub.chars != null ? stub.chars : prev.chars;
          })(),
          target: stub.target != null ? stub.target : prev.target,
          floor: stub.floor != null ? stub.floor : prev.floor,
          length_ok: stub.length_ok != null ? stub.length_ok : prev.length_ok,
          length_summary: stub.length_summary || prev.length_summary || "",
          text: prev.text || "",
          draft: prev.draft || "",
          outline: prev.outline || {},
        };
      })
      .sort((a, b) => a.number - b.number);
    const same =
      next.length === (current.chapters || []).length &&
      next.every((ch, i) => {
        const p = current.chapters[i];
        return p && p.number === ch.number && p.title === ch.title && p.status === ch.status;
      });
    current.chapters = next;
    return !same;
  }

  /** 与后端 quality.count_chars / chapter_body_chars 同源：优先正文，不用过期 stub.chars。 */
  function countChars(text) {
    return String(text || "").trim().length;
  }

  function chapterCharCount(ch) {
    if (!ch) return 0;
    const body = countChars(ch.text || ch.draft || "");
    if (body > 0) return body;
    const n = Number(ch.chars);
    return Number.isFinite(n) && n > 0 ? n : 0;
  }

  function chapterLengthInfo(ch) {
    const meta = current?.meta || {};
    const fmt = String(meta.format || "serial").toLowerCase();
    let target = Number(ch?.target || meta.words_per_chapter || 1800);
    if (!Number.isFinite(target) || target <= 0) target = 1800;
    if (fmt === "short_story" || fmt === "short" || fmt === "短篇") {
      target = Math.max(600, Math.min(1500, target));
    } else {
      target = Math.max(800, Math.min(5000, target));
    }
    const fromReview = ch?.review?.length;
    if (fromReview && fromReview.target) {
      target = Number(fromReview.target) || target;
    }
    const floor = Number(fromReview?.floor) || Math.max(1, Math.round(target * 0.7));
    // 只计 text/draft 正文；有正文时以正文为准，不信过期 review/stub
    const bodyChars = countChars(ch?.text || ch?.draft || "");
    const chars = bodyChars > 0 ? bodyChars : chapterCharCount(ch);
    const ok = chars >= floor;
    const deficit = Math.max(0, floor - chars);
    return {
      chars,
      target,
      floor,
      ok,
      deficit,
      summary: `正文${chars}字 · 目标${target}字 · 下限${floor}字（70%）${
        ok ? " · 达标" : ` · 未达标还差约${deficit}字`
      }`,
    };
  }

  function renderChapters() {
    const list = current?.chapters || [];
    if (!selectedChapter && list.length) selectedChapter = list[0].number;
    $("chapter-list").innerHTML =
      list
        .map((ch) => {
          const len = chapterLengthInfo(ch);
          const status = ch.status || "";
          const countLabel = len.chars > 0 ? ` · ${len.chars}字` : "";
          const gate =
            len.chars > 0 ? (len.ok ? " · 字数达标" : ` · 未达下限${len.floor}`) : "";
          return `
        <div class="chapter-item ${selectedChapter === ch.number ? "active" : ""}" data-n="${ch.number}">
          <strong>第${ch.number}章 ${esc(ch.title || "")}</strong>
          <div class="muted">${esc(status)}${countLabel}${gate}</div>
        </div>`;
        })
        .join("") || `<p class="empty">还没有章节</p>`;
    document.querySelectorAll(".chapter-item").forEach((node) => {
      node.onclick = async () => {
        selectedChapter = Number(node.dataset.n);
        tab = "text";
        syncTabs();
        renderChapters();
        renderToolbar();
        await loadBundle(selectedChapter);
        renderPanel();
        renderContext();
      };
    });
  }

  function chapter() {
    return (current?.chapters || []).find((ch) => ch.number === selectedChapter) || null;
  }

  function syncTabs() {
    document.querySelectorAll(".tabs button").forEach((b) => {
      b.classList.toggle("on", b.dataset.tab === tab);
    });
  }

  function renderToolbar() {
    const isShort = (current?.meta?.format || "") === "short_story";
    // 按当前 tab 给专属主按钮；全局「一键写…」只作次要入口，不独占设定/大纲
    const buttons = {
      status: isShort
        ? [
            ["分析创意", "idea"],
            ["按目标刷新分章", "short-expand"],
            ["刷新设定", "short-plan"],
            ["一键写短篇", "shortstory"],
            ["全书重写", "rewrite-all"],
            ["全书审校", "review-book"],
            ["番茄发布包", "fanqie"],
            ["导出MD", "export"],
          ]
        : [
            ["分析创意", "idea"],
            ["生成架构", "architecture"],
            ["下一卷", "volume"],
            ["下一弧", "arc"],
            ["续细纲", "outlines"],
            ["一键写完全书", "writebook"],
            ["全书重写", "rewrite-all"],
            ["全书审校", "review-book"],
            ["番茄发布包", "fanqie"],
            ["导出MD", "export"],
          ],
      idea: isShort
        ? [["分析创意", "idea"], ["刷新设定", "short-plan"], ["一键写短篇", "shortstory"]]
        : [["分析创意", "idea"], ["生成架构", "architecture"], ["一键写完全书", "writebook"]],
      // 设定 tab：专属主按钮必须在前；全局一键写放最后且非主色
      arch: isShort
        ? [
            ["生成/刷新框架", "architecture"],
            ["刷新设定", "short-plan"],
            ["按目标刷新分章", "short-expand"],
            ["分析创意", "idea"],
            ["一键写短篇", "shortstory"],
          ]
        : [
            ["生成/刷新框架", "architecture"],
            ["刷新设定", "architecture"],
            ["分析创意", "idea"],
            ["下一卷", "volume"],
            ["一键写完全书", "writebook"],
          ],
      plan: isShort
        ? [
            ["续细纲", "outlines"],
            ["按目标刷新分章", "short-expand"],
            ["刷新短篇大纲", "short-plan"],
            ["生成本章正文", "draft"],
            ["审查本章", "review"],
            ["一键写短篇", "shortstory"],
            ["导出MD", "export"],
          ]
        : [
            ["续细纲", "outlines"],
            ["下一卷", "volume"],
            ["下一弧", "arc"],
            ["生成本章正文", "draft"],
            ["一键写完全书", "writebook"],
            ["全书审校", "review-book"],
            ["导出MD", "export"],
          ],
      text: isShort
        ? [
            ["生成", "draft"],
            ["重写", "iterate"],
            ["审查", "review"],
            ["改写", "revise"],
            ["定稿", "commit"],
            ["解锁", "unlock"],
            ["章节阅读", "read-chapter"],
            ["续细纲", "outlines"],
            ["一键写短篇", "shortstory"],
            ["全书重写", "rewrite-all"],
            ["全书审校", "review-book"],
            ["番茄发布包", "fanqie"],
            ["导出MD", "export"],
          ]
        : [
            ["生成", "draft"],
            ["重写", "iterate"],
            ["审查", "review"],
            ["改写", "revise"],
            ["章节阅读", "read-chapter"],
            ["自动下一章", "auto"],
            ["连写多章", "autorun"],
            ["续细纲", "outlines"],
            ["一键写完全书", "writebook"],
            ["全书重写", "rewrite-all"],
            ["全书审校", "review-book"],
            ["定稿", "commit"],
            ["解锁", "unlock"],
            ["番茄发布包", "fanqie"],
            ["导出MD", "export"],
          ],
      memory: [
        ["定稿刷新记忆", "commit"],
        isShort ? ["刷新短篇设定", "short-plan"] : ["生成/刷新框架", "architecture"],
        isShort ? ["一键写短篇", "shortstory"] : ["一键写完全书", "writebook"],
        ["番茄发布包", "fanqie"],
        ["导出MD", "export"],
      ],
    };
    const run = current?.run || {};
    const committed = (current.chapters || []).filter((c) => c.status === "committed").length;
    const goal = Number(run.goal_chapters || 0);
    const done = Number(run.done || 0);
    const task = run.task || "";
    // Do NOT compare batch goal to total committed chapters (that hid续写 after interrupt).
    const errStr = String(run.error || "");
    const hardInterrupt =
      !!run.interrupted || /中断|服务重启|进程退出|进程不在运行|续写继续|点「续写」/.test(errStr);
    const canResume =
      ((run.status === "error" || run.status === "idle") &&
        !run.job_alive &&
        (hardInterrupt ||
          (task === "auto_run" && goal > 0 && done < goal) ||
          (task === "write_book" && goal > 0 && committed < Math.max(goal, committed + 1)) ||
          (task === "short_story" && goal > 0 && done < goal) ||
          (task === "rewrite_all" && goal > 0 && done < goal))) ||
      (!!run.can_resume &&
        (hardInterrupt ||
          (task === "short_story" && goal > 0 && done < goal) ||
          (task === "rewrite_all" && goal > 0 && done < goal)));
    if (canResume && (tab === "text" || tab === "status" || tab === "plan")) {
      const label =
        task === "write_book"
          ? `继续写下一章（${committed}/${Math.max(goal, committed + 1)}）`
          : task === "auto_run"
            ? `从断点继续连写（${done}/${goal || "?"}）`
            : task === "rewrite_all"
              ? `续跑全书重写（${done}/${goal || "?"}）`
              : hardInterrupt
                ? "续写中断的任务"
                : "继续任务";
      const act =
        task === "write_book"
          ? "writebook-resume"
          : task === "auto_run"
            ? "resume"
            : task === "short_story"
              ? "shortstory"
              : task === "rewrite_all"
                ? "rewrite-all-resume"
                : "resume-job";
      (buttons[tab] || buttons.text).splice(tab === "text" ? 7 : 0, 0, [label, act]);
    }
    if (goal > 0 && committed >= goal && task === "write_book" && (tab === "status" || tab === "text")) {
      (buttons[tab] || buttons.text).splice(0, 0, ["目标已达成·调高后再写", "bump-goal"]);
    }
    // 设定/大纲页：专属动作用主色；全局一键写仅 ghost，避免「只剩一键写短篇」观感
    const tabPrimary = {
      arch: new Set(["architecture", "short-plan", "short-expand"]),
      plan: new Set(["outlines", "short-plan", "short-expand", "volume", "arc"]),
      idea: new Set(["idea", "short-plan", "architecture"]),
      text: new Set([
        "draft",
        "iterate",
        "commit",
        "auto",
        "autorun",
        "resume",
        "writebook",
        "writebook-resume",
        "rewrite-all",
        "rewrite-all-resume",
      ]),
      status: new Set([
        "idea",
        "architecture",
        "short-plan",
        "short-expand",
        "outlines",
        "writebook",
        "shortstory",
        "rewrite-all",
        "rewrite-all-resume",
      ]),
      memory: new Set(["commit", "architecture", "short-plan"]),
    };
    const fallbackPrimary = new Set([
      "commit",
      "architecture",
      "short-plan",
      "short-expand",
      "outlines",
      "auto",
      "autorun",
      "resume",
      "writebook",
      "writebook-resume",
      "draft",
    ]);
    const primary = tabPrimary[tab] || fallbackPrimary;
    $("toolbar").innerHTML = (buttons[tab] || [])
      .map(([label, act]) => {
        const isPrimary = primary.has(act) && act !== "shortstory" && !(tab === "arch" && act === "shortstory");
        // 设定页把「一键写短篇」强制降为次要
        const cls =
          tab === "arch" && (act === "shortstory" || act === "writebook")
            ? "ghost"
            : isPrimary
              ? "primary"
              : "ghost";
        return `<button data-act="${act}" class="${cls}">${label}</button>`;
      })
      .join("");
    $("toolbar").querySelectorAll("button").forEach((btn) => {
      btn.onclick = () => runAction(btn.dataset.act);
    });
  }

  async function loadBundle(number) {
    if (!current || !number) {
      window.__lastBundle = null;
      return null;
    }
    try {
      window.__lastBundle = await api(
        `/api/novels/${current.id}/chapters/${number}/bundle`
      );
      const full = window.__lastBundle?.chapter;
      if (full && Number(full.number) > 0) {
        const n = Number(full.number);
        const list = current.chapters || [];
        const idx = list.findIndex((c) => Number(c.number) === n);
        if (idx >= 0) current.chapters[idx] = { ...list[idx], ...full };
        else current.chapters = [...list, full].sort((a, b) => a.number - b.number);
      }
    } catch (_) {
      window.__lastBundle = null;
    }
    return window.__lastBundle;
  }

  function renderContext() {
    const mem = current?.memory || {};
    const ch = chapter();
    const chars = (mem.characters || []).slice(0, 4);
    const bundle = window.__lastBundle || {};
    const handoff = bundle.previous_handoff || mem.last_handoff || {};
    const related = bundle.related_chapters || [];
    const prevCh = (current?.chapters || []).find(
      (c) => ch && c.number === ch.number - 1
    );
    const planNext = prevCh?.plan_next || handoff.next_must_do || "";
    const run = current?.run || {};
    const runLine =
      run.status && run.status !== "idle"
        ? `${run.status} · ${run.step || ""}${
            run.current_chapter != null ? ` · 第${run.current_chapter}章` : ""
          }${run.done != null && run.goal_chapters != null ? ` · ${run.done}/${run.goal_chapters}` : ""}${
            run.error ? ` · ${run.error}` : ""
          }`
        : run.finished_chapters?.length
          ? `上次连写完成：第${(run.finished_chapters || []).join("、")}章`
          : run.last_finished
            ? `上次完成第${run.last_finished}章`
            : "空闲";
    $("context-panel").innerHTML = `
      <div class="info-block">
        <strong>主题</strong>
        <div class="muted">${esc(current?.meta?.topic || "")}</div>
      </div>
      <div class="info-block">
        <strong>当前章</strong>
        <div class="muted">${ch ? `第${ch.number}章 ${ch.title || ""} · ${ch.status}` : "未选章"}</div>
      </div>
      <div class="info-block">
        <strong>字数（与审查同源）</strong>
        <div class="muted">${ch ? esc(chapterLengthInfo(ch).summary) : "未选章"}</div>
      </div>
      <div class="info-block">
        <strong>运行断点</strong>
        <div class="muted">${esc(runLine)}</div>
      </div>
      <div class="info-block">
        <strong>上一章走向</strong>
        <div class="muted">${esc(planNext || "定稿后写入")}</div>
      </div>
      <div class="info-block">
        <strong>上一章交接</strong>
        <div class="muted">${esc(
          handoff.next_must_do || handoff.open_question
            ? `未决：${handoff.open_question || ""}｜下一章必须：${handoff.next_must_do || ""}`
            : "定稿后写入"
        )}</div>
      </div>
      <div class="info-block">
        <strong>相关旧章</strong>
        <div class="muted">${
          related.length
            ? related
                .map((r) => `第${r.number}章 ${r.title}（${(r.why || []).join("；")}）`)
                .join("\n")
            : "选章后自动推荐"
        }</div>
      </div>
      <div class="info-block">
        <strong>人物快照</strong>
        <div class="muted">${chars.map((c) => `${c.name}：${c.state || ""}`).join("\n") || "生成架构后出现"}</div>
      </div>`;
  }

  function renderPanel() {
    const panel = $("panel");
    if (!current) return;
    const mem = current.memory || {};

    if (tab === "status") {
      const chars = mem.characters || [];
      const facts = mem.world_facts || [];
      const hooks = mem.foreshadowing || [];
      const vol = (current.volumes || []).slice(-1)[0];
      const arc =
        (current.arcs || []).filter((a) => a.status === "active").slice(-1)[0] ||
        (current.arcs || []).slice(-1)[0];
      const br = current.batch_review;
      const brChanges = Array.isArray(br?.changes) ? br.changes : [];
      const brJump =
        brChanges.length || (br?.chapters || []).some((c) => c && (c.fixed || !c.pass))
          ? `<div class="row" style="flex-wrap:wrap;gap:6px;margin:8px 0">
              ${(brChanges.length
                ? brChanges
                : (br.chapters || []).filter((c) => c && (c.fixed || !c.pass))
              )
                .slice(0, 24)
                .map((c) => {
                  const n = c.number;
                  const mark = c.fixed ? "已修" : c.after_pass || c.pass ? "通过" : "待看";
                  return `<button type="button" class="ghost" data-goto-ch="${n}">第${n}章·${mark}</button>`;
                })
                .join("")}
            </div>`
          : "";
      const brBlock = br
        ? `<div class="section-h">最近全书审校</div>
        <p class="muted">第${br.start}-${br.end}章 · 终检通过 ${br.passed} / 修补 ${br.fixed || 0} / 仍有问题 ${br.failed}${br.rounds === 2 || br.recheck ? " · 两轮（修补后再全检）" : br.auto_fix === false ? " · 仅审查" : " · 自动修补"} · ${esc(br.at || "")}</p>
        ${brJump}
        <pre>${esc(br.fix_log_markdown || br.summary?.markdown || br.summary?.headline || JSON.stringify(br.summary || {}, null, 2))}</pre>`
        : "";
      const fq = current.fanqie?.checklist;
      const fqBlock = fq
        ? `<div class="section-h">番茄发布准备</div>
        <p class="muted">${fq.ready ? "检查清单：可准备上传" : "检查清单：还有待处理项"} · 暂无官方 API</p>
        <pre>${esc(fq.markdown || "")}</pre>`
        : `<div class="section-h">番茄发布准备</div><p class="muted">点工具栏「番茄发布包」导出分章纯文本 + 检查清单（手动上传作者后台）</p>`;
      const shortPlan = current.short_story
        ? `<div class="section-h">短篇规划</div><pre>${esc(JSON.stringify(current.short_story, null, 2))}</pre>`
        : "";
      const vmeta = current.meta?.video;
      const videoBlock =
        (current.meta.format || "") === "short_story"
          ? `<div class="section-h">视频</div>
             <p class="muted">${vmeta?.has_project ? `项目状态：${esc(vmeta.status || "")}` : "尚未生成视频项目"} · 16:9</p>
             <div class="row"><button type="button" class="primary" id="status-open-video">${vmeta?.has_project ? "编辑视频" : "生成视频"}</button></div>`
          : `<div class="section-h">视频</div><p class="muted">MVP 仅短篇可生成视频</p>`;
      const { idea, arch, shortStory } = resolveIdeaArch(current);
      const hasIdea = ideaHasContent(idea);
      const hasArch = architectureHasContent(arch);
      const ideaBlock = `<div class="section-h">创意分析 <button type="button" class="ghost" id="goto-idea" style="margin-left:8px;padding:2px 8px;font-size:12px">打开创意页</button></div>
           ${
             hasIdea
               ? `<p><strong>核心冲突</strong>：${esc(idea.core_conflict || "（见详情）")}</p>
           <pre>${esc(formatIdeaPreview(idea))}</pre>`
               : `<p class="muted">还没有。点工具栏「分析创意」；一键写短篇/写书也会自动分析。</p>`
           }`;
      const shortNote =
        shortStory && (shortStory.chapter_note || shortStory.chapter_count || (shortStory.chapter_plan || []).length)
          ? `<p class="muted">${esc(
              shortStory.chapter_note ||
                `短篇约 ${shortStory.target_words || "?"} 字 · ${
                  shortStory.chapter_count || (shortStory.chapter_plan || []).length
                } 章（约千字一章，不是一章写完全书）`
            )}</p>`
          : "";
      const archBlock = `<div class="section-h">框架 / 设定 <button type="button" class="ghost" id="goto-arch" style="margin-left:8px;padding:2px 8px;font-size:12px">打开设定页</button></div>
           ${shortNote}
           ${
             hasArch
               ? `<p><strong>核心种子</strong>：${esc(arch.core_seed || "（见详情）")}</p>
           <pre>${esc(formatArchPreview(arch, current.compass))}</pre>`
               : `<p class="muted">还没有。点工具栏「生成架构」；短篇一键写作会写入设定。</p>`
           }`;
      panel.innerHTML = `
        <div class="section-h">${esc(current.meta.title || "未命名")}</div>
        <p class="muted">${(current.meta.format || "") === "short_story" ? "短篇" : "连载"} · ${esc(current.meta.genre)} · ${esc(current.meta.topic)}</p>
        ${videoBlock}
        ${ideaBlock}
        ${archBlock}
        ${shortPlan}
        ${brBlock}
        ${fqBlock}
        <div class="section-h">指南针</div>
        <pre>${esc(current.compass?.ending || JSON.stringify(current.compass || {}, null, 2) || "尚未生成")}</pre>
        <div class="section-h">进度</div>
        <pre>${esc(
          `${vol ? `卷：${vol.title}｜${vol.conflict}` : "还没有卷"}\n${
            arc ? `弧：${arc.title}（${arc.type}）目标：${arc.goal}` : "还没有弧"
          }`
        )}</pre>
        <div class="section-h">人物介绍</div>
        <div class="char-grid">
          ${
            chars
              .map(
                (c) => `
            <div class="char-card">
              <strong>${esc(c.name)}</strong>
              <span class="pill">${esc(c.role || "")}</span>
              <div class="muted">${esc(c.identity || "")}</div>
              <div>欲望：${esc(c.desire || "")}</div>
              <div>缺陷：${esc(c.flaw || "")}</div>
              <div style="margin-top:6px"><strong>现状</strong>：${esc(c.state || "")}</div>
            </div>`
              )
              .join("") || "<p class='empty'>点工具栏「生成架构」后出现人物卡</p>"
          }
        </div>
        <div class="section-h">背景事实</div>
        <pre>${esc(facts.map((f) => `${f.id} · 第${f.chapter}章 · ${f.content}`).join("\n") || "暂无")}</pre>
        <div class="section-h">伏笔</div>
        <pre>${esc(hooks.map((h) => `${h.id} [${h.status}] ${h.content}`).join("\n") || "暂无")}</pre>`;
      const openV = $("status-open-video");
      if (openV) openV.onclick = () => openVideoStudio().catch((e) => status(e.message, "err"));
      if ($("goto-idea"))
        $("goto-idea").onclick = () => {
          tab = "idea";
          syncTabs();
          renderToolbar();
          renderPanel();
        };
      if ($("goto-arch"))
        $("goto-arch").onclick = () => {
          tab = "arch";
          syncTabs();
          renderToolbar();
          renderPanel();
        };
      panel.querySelectorAll("[data-goto-ch]").forEach((btn) => {
        btn.onclick = async () => {
          const n = Number(btn.dataset.gotoCh);
          if (!n) return;
          selectedChapter = n;
          tab = "text";
          syncTabs();
          renderChapters();
          renderToolbar();
          renderPanel();
          try {
            await loadBundle(n);
            renderContext();
            status(`已跳到第${n}章`, "ok");
          } catch (err) {
            status(err.message, "err");
          }
        };
      });
      return;
    }

    if (tab === "idea") {
      const { idea } = resolveIdeaArch(current);
      const hasIdea = ideaHasContent(idea);
      const prevIdeaNote = esc(idea?.author_note || ($("idea-note") && $("idea-note").value) || "");
      panel.innerHTML = `
        <div class="section-h">创意分析</div>
        <p class="muted">${hasIdea ? "已生成并落盘（含短篇 premise 回落）。也可在「书况 / 设定」页看。" : "还没有创意分析。"}</p>
        <div class="rewrite-inline" id="idea-suggest-box">
          <div class="section-h">创意建议（可选）</div>
          <p class="muted">非必填。有内容会喂给创意 Agent；空则按主题照常分析。</p>
          <textarea id="idea-note" rows="3" placeholder="例如：偏克苏鲁；主角更狠；结局要闭环；少后宫">${prevIdeaNote}</textarea>
          <div class="row" style="margin-top:8px;gap:8px;flex-wrap:wrap">
            <button type="button" class="primary" id="btn-idea-analyze" data-act="idea">分析创意</button>
          </div>
        </div>
        <pre>${hasIdea ? esc(JSON.stringify(idea, null, 2)) : "填写上方建议（可空）后点「分析创意」；一键写书 / 写短篇也会自动分析。"}</pre>
        <label>作者指导</label>
        <textarea id="edit-guide">${esc(current.meta.user_guide || "")}</textarea>
        <div class="row"><button id="save-guide" class="ghost">保存指导</button></div>`;
      $("save-guide").onclick = async () => {
        current = await api("/api/novels/" + current.id, {
          method: "PUT",
          body: JSON.stringify({ meta: { user_guide: $("edit-guide").value } }),
        });
        status("指导已保存", "ok");
      };
      if ($("btn-idea-analyze")) {
        $("btn-idea-analyze").onclick = () => runAction("idea");
      }
      return;
    }

    if (tab === "arch") {
      // 设定页始终同时展示 idea + architecture（短篇从 short_story 回落）
      const { idea, arch, shortStory } = resolveIdeaArch(current);
      const hasIdea = ideaHasContent(idea);
      const hasArch = architectureHasContent(arch);
      const isShort = (current?.meta?.format || "") === "short_story";
      const archChars = (arch.characters || [])
        .map(
          (c) =>
            `${c.name || "？"}（${c.role || ""}）：${c.identity || c.arc || ""} · 欲 ${c.desire || ""} · 缺 ${c.flaw || ""}`
        )
        .join("\n");
      const wpcArch = Number(current.meta?.words_per_chapter || 1000) || 1000;
      const tc =
        Number(
          current.meta?.target_chapters ||
            current.meta?.book_chapters ||
            shortStory?.chapter_count ||
            (shortStory?.chapter_plan || []).length ||
            arch.chapter_count ||
            0
        ) || 0;
      // 全书字数 = 章数 × 每章字数
      const tw =
        tc > 0
          ? tc * wpcArch
          : Number(shortStory?.target_words || arch.target_words || current.meta?.target_words || 10000) ||
            10000;
      const tcShow = tc > 0 ? tc : Math.max(4, Math.round(tw / wpcArch));
      const chapterHint = isShort
        ? `<div class="section-h">全书目标（可改）</div>
        <p class="muted">${esc(
          (shortStory && shortStory.chapter_note) ||
            arch.chapter_note ||
            `全书字数 = 章数 × 每章字数（${tcShow}×${wpcArch}＝${tcShow * wpcArch}）。`
        )}</p>
        <div class="row" style="gap:8px;flex-wrap:wrap;align-items:end;margin:8px 0">
          <label style="min-width:120px">全书目标字数
            <input id="arch-target-words" type="number" min="5000" max="70000" step="1000" value="${tcShow * wpcArch}" />
          </label>
          <label style="min-width:120px">目标章数
            <input id="arch-target-chapters" type="number" min="4" max="40" step="1" value="${tcShow}" />
          </label>
          <button type="button" class="primary" id="arch-save-targets">保存目标</button>
          <button type="button" class="primary" id="arch-apply-plan">按目标刷新分章</button>
        </div>
        <p class="muted">每章参考约 ${esc(String(wpcArch))} 字 · ${tcShow}×${wpcArch}＝${tcShow * wpcArch} · 现有 ${(current.chapters || []).length} 章</p>`
        : "";
      const shortPlanBlock =
        shortStory
          ? `<div class="section-h">短篇规划（原文）</div><pre>${esc(JSON.stringify(shortStory, null, 2))}</pre>`
          : isShort
            ? `<div class="section-h">短篇规划</div><p class="muted">点上方「刷新设定」或「按目标刷新分章」生成。</p>`
            : "";
      panel.innerHTML = `
        <div class="section-h">设定 / 框架</div>
        <div class="row" style="gap:8px;flex-wrap:wrap;margin:0 0 10px">
          <button type="button" class="primary" id="arch-btn-framework" data-act="architecture">生成/刷新框架</button>
          <button type="button" class="primary" id="arch-btn-setting" data-act="${isShort ? "short-plan" : "architecture"}">刷新设定</button>
          <button type="button" class="ghost" id="arch-btn-idea" data-act="idea">分析创意</button>
        </div>
        <p class="muted">本页固定展示创意（idea）与架构（architecture）${isShort ? "；短篇另含全书目标字数/章数" : ""}。</p>
        ${chapterHint}
        <div class="section-h">创意 idea</div>
        <p class="muted">${hasIdea ? "已落盘" : "尚未生成 — 点工具栏「分析创意」"}</p>
        <pre>${esc(hasIdea ? JSON.stringify(idea, null, 2) : "（空）")}</pre>
        <div class="section-h">核心种子</div><pre>${esc(arch.core_seed || (hasArch ? "（空）" : "点「生成架构」或「一键写短篇」"))}</pre>
        <div class="section-h">风格备注</div><pre>${esc(arch.style_notes || arch.tone || "无")}</pre>
        <div class="section-h">世界</div><pre>${esc(JSON.stringify(arch.world || {}, null, 2))}</pre>
        <div class="section-h">结局 / 主题</div><pre>${esc(
          `结局：${arch.ending || "—"}\n主题：${arch.theme || "—"}`
        )}</pre>
        <div class="section-h">架构人物</div><pre>${esc(archChars || "无")}</pre>
        <div class="section-h">architecture 全文</div><pre>${esc(
          hasArch ? JSON.stringify(arch, null, 2) : "（空）"
        )}</pre>
        ${shortPlanBlock}
        <div class="section-h">指南针</div><pre>${esc(JSON.stringify(current.compass || {}, null, 2))}</pre>`;
      panel.querySelectorAll("[data-act]").forEach((btn) => {
        btn.onclick = () => runAction(btn.dataset.act);
      });
      const saveTargets = $("arch-save-targets");
      if (saveTargets) {
        saveTargets.onclick = async () => {
          try {
            let tc = Number($("arch-target-chapters")?.value || 0);
            let twIn = Number($("arch-target-words")?.value || 0);
            let wpc = Number(current.meta?.words_per_chapter || readWordsPerChapter() || 1000);
            if (!Number.isFinite(wpc) || wpc < 600) wpc = 1000;
            wpc = Math.max(600, Math.min(1500, wpc));
            if (!Number.isFinite(tc) || tc < 4) {
              tc = Number.isFinite(twIn) && twIn >= 5000 ? Math.max(4, Math.round(twIn / wpc)) : 4;
            }
            if (tc > 40) tc = 40;
            // 全书字数 = 章数 × 每章字数（优先于手填总字数）
            const tw = tc * wpc;
            if ($("arch-target-words")) $("arch-target-words").value = String(tw);
            current = await api("/api/novels/" + current.id, {
              method: "PUT",
              body: JSON.stringify({
                meta: {
                  ...current.meta,
                  target_words: tw,
                  target_chapters: tc,
                  book_chapters: tc,
                  words_per_chapter: wpc,
                  format: "short_story",
                },
              }),
            });
            current = await api(`/api/novels/${current.id}/short-expand`, { method: "POST" });
            if ($("book-chapters")) $("book-chapters").value = String(tc);
            if ($("words-per-chapter")) $("words-per-chapter").value = String(wpc);
            status(`已保存并同步目标：${tc}×${wpc}＝${tw} 字`, "ok");
            renderToolbar();
            renderChapters();
            renderPanel();
            renderProgress(current.run);
          } catch (err) {
            status(err.message, "err");
          }
        };
      }
      const applyPlan = $("arch-apply-plan");
      if (applyPlan) {
        applyPlan.onclick = async () => {
          try {
            setBusy(true);
            let tc = Number($("arch-target-chapters")?.value || 0);
            let wpc = Number(current.meta?.words_per_chapter || readWordsPerChapter() || 1000);
            if (!Number.isFinite(wpc) || wpc < 600) wpc = 1000;
            wpc = Math.max(600, Math.min(1500, wpc));
            if (!Number.isFinite(tc) || tc < 4) tc = 4;
            if (tc > 40) tc = 40;
            const tw = tc * wpc;
            await api("/api/novels/" + current.id, {
              method: "PUT",
              body: JSON.stringify({
                meta: {
                  ...current.meta,
                  target_words: tw,
                  target_chapters: tc,
                  book_chapters: tc,
                  words_per_chapter: wpc,
                  format: "short_story",
                },
              }),
            });
            current = await api(`/api/novels/${current.id}/short-expand`, { method: "POST" });
            const goal = current.run?.goal_chapters || tc;
            const n = (current.chapters || []).length;
            if ($("book-chapters")) $("book-chapters").value = String(goal);
            status(`已按目标刷新分章：${n} 章 · ${goal}×${wpc}＝${goal * wpc}`, "ok");
            tab = "plan";
            syncTabs();
            renderToolbar();
            renderChapters();
            renderPanel();
            renderProgress(current.run);
          } catch (err) {
            status(err.message, "err");
          } finally {
            setBusy(false);
          }
        };
      }
      return;
    }

    if (tab === "plan") {
      const volumes = (current.volumes || [])
        .map((v) => `第${v.index}卷 ${v.title}\n${v.conflict}\n${(v.events || []).map((e) => "· " + e).join("\n")}`)
        .join("\n\n");
      const arcs = (current.arcs || [])
        .map((a) => `弧${a.index} [${a.status}] ${a.title}（${a.type}）\n目标：${a.goal}`)
        .join("\n\n");
      const chapters = (current.chapters || [])
        .map((ch) => `第${ch.number}章 ${ch.title} [${ch.status}]\n${(ch.outline?.beats || []).map((b) => "· " + b).join("\n")}`)
        .join("\n\n");
      const isShortPlan = (current?.meta?.format || "") === "short_story";
      panel.innerHTML = `
        <div class="row" style="gap:8px;flex-wrap:wrap;margin:0 0 10px">
          <button type="button" class="primary" data-act="outlines">续细纲</button>
          ${
            isShortPlan
              ? `<button type="button" class="primary" data-act="short-plan">刷新短篇大纲</button>`
              : `<button type="button" class="ghost" data-act="volume">下一卷</button>
                 <button type="button" class="ghost" data-act="arc">下一弧</button>`
          }
          <button type="button" class="ghost" data-act="draft">生成本章正文</button>
        </div>
        <div class="section-h">分卷</div><pre>${esc(volumes || (isShortPlan ? "短篇不分卷" : "还没有"))}</pre>
        <div class="section-h">故事弧</div><pre>${esc(arcs || (isShortPlan ? "短篇不走多弧" : "还没有"))}</pre>
        <div class="section-h">细纲</div><pre>${esc(chapters || "还没有 — 点「续细纲」按全书目标扩章")}</pre>`;
      panel.querySelectorAll("[data-act]").forEach((btn) => {
        btn.onclick = () => runAction(btn.dataset.act);
      });
      return;
    }

    if (tab === "text") {
      const ch = chapter();
      if (!ch) {
        panel.innerHTML = "<p class='empty'>还没有章节。用工具栏「自动下一章」或先续细纲。</p>";
        return;
      }
      const issues = (ch.review?.issues || [])
        .map((i) => `${i.type}：${i.detail} → ${i.suggestion}`)
        .join("\n");
      const lenInfo = chapterLengthInfo(ch);
      const sideNote = ($("note") && $("note").value) || "";
      panel.innerHTML = `
        <div class="editor-title">
          <span>第${ch.number}章</span>
          <input id="edit-title" value="${esc(ch.title || "")}" />
        </div>
        <p class="muted">${esc(ch.status)}${ch.review ? (ch.review.pass ? " · 审查通过" : " · 审查有问题") : ""} · <span id="text-length-live">${esc(lenInfo.summary)}</span></p>
        <label>细纲</label>
        <pre>${esc((ch.outline?.beats || []).join("\n") || "无")}</pre>
        <label>正文（可改）</label>
        <textarea id="edit-text">${esc(ch.text || ch.draft || "")}</textarea>
        <div class="rewrite-inline" id="chapter-rewrite-box">
          <div class="section-h">带建议重写</div>
          <p class="muted">填写建议后点「重写」：审查→按意见补写→再审。全书逐章可用「全书重写」（可选同一建议）。</p>
          <textarea id="rewrite-note" rows="3" placeholder="例如：开场再紧一点；对话再冲一点；把反转藏到段末">${esc(sideNote)}</textarea>
          <div class="row" style="margin-top:8px;gap:8px;flex-wrap:wrap">
            <button type="button" class="primary" id="btn-rewrite-suggest">重写</button>
            <button type="button" class="ghost" id="btn-revise-suggest">只改写一轮</button>
            <button type="button" class="ghost" id="btn-rewrite-all">全书重写</button>
            <button type="button" class="ghost" id="save-text">保存手改</button>
          </div>
        </div>
        <div class="section-h">下一章走向</div>
        <pre>${esc(ch.plan_next || "生成/定稿后出现")}</pre>
        <div class="section-h">审查</div>
        <pre>${esc((ch.review?.length?.summary ? ch.review.length.summary + "\n" : "") + (issues || "还没有审查"))}</pre>`;
      if ($("save-text")) $("save-text").onclick = saveText;
      const syncNote = () => {
        const box = $("rewrite-note");
        if (box && $("note")) $("note").value = box.value;
      };
      if ($("rewrite-note")) {
        $("rewrite-note").addEventListener("input", syncNote);
      }
      if ($("btn-rewrite-suggest")) {
        $("btn-rewrite-suggest").onclick = () => {
          syncNote();
          const tip = (($("rewrite-note") && $("rewrite-note").value) || "").trim();
          if (!tip) {
            status("「重写」请先填写建议；无建议请用「只改写一轮」。", "err");
            $("rewrite-note")?.focus();
            return;
          }
          runAction("iterate");
        };
      }
      if ($("btn-revise-suggest")) {
        $("btn-revise-suggest").onclick = () => {
          syncNote();
          runAction("revise");
        };
      }
      if ($("btn-rewrite-all")) {
        $("btn-rewrite-all").onclick = () => {
          syncNote();
          runAction("rewrite-all");
        };
      }
      const ta = $("edit-text");
      const live = $("text-length-live");
      if (ta && live) {
        const refreshLen = () => {
          const meta = current?.meta || {};
          let target = Number(meta.words_per_chapter || lenInfo.target || 1800);
          const fmt = String(meta.format || "").toLowerCase();
          if (fmt === "short_story" || fmt === "short") target = Math.max(600, Math.min(1500, target));
          else target = Math.max(800, Math.min(5000, target));
          const floor = Math.max(1, Math.round(target * 0.7));
          const chars = countChars(ta.value);
          const ok = chars >= floor;
          live.textContent = `正文${chars}字 · 目标${target}字 · 下限${floor}字（70%）${
            ok ? " · 达标" : ` · 未达标还差约${floor - chars}字`
          }`;
        };
        ta.addEventListener("input", refreshLen);
      }
      return;
    }

    panel.innerHTML = `
      <div class="section-h">短期记忆</div><pre>${esc(mem.short_term || "定稿后写入")}</pre>
      <div class="section-h">长期摘要</div><pre>${esc((mem.long_term || []).map((x) => `第${x.chapter}章 ${x.summary}`).join("\n") || "无")}</pre>
      <div class="section-h">人物现状</div><pre>${esc((mem.characters || []).map((x) => `${x.name}｜${x.state}`).join("\n") || "无")}</pre>
      <div class="section-h">背景事实</div><pre>${esc((mem.world_facts || []).map((x) => `${x.id} ${x.content}`).join("\n") || "无")}</pre>
      <div class="section-h">伏笔</div><pre>${esc((mem.foreshadowing || []).map((x) => `${x.id} [${x.status}] ${x.content}`).join("\n") || "无")}</pre>`;
  }

  async function refreshBooks() {
    novels = await api("/api/novels");
    renderBooks();
  }

  async function refreshChat() {
    chat = await api("/api/chat");
    renderChat();
  }

  async function openNovel(id, { syncHash = true } = {}) {
    current = await api("/api/novels/" + id);
    selectedChapter = current.chapters?.[0]?.number ?? null;
    tab = "status";
    syncTabs();
    await loadBundle(selectedChapter);
    showDesk({ syncHash });
    status("已打开《" + (current.meta.title || "未命名") + "》", "ok");
  }

  async function saveText() {
    const ch = chapter();
    if (!ch) return;
    current = await api("/api/novels/" + current.id, {
      method: "PUT",
      body: JSON.stringify({
        chapter_number: ch.number,
        chapter_title: $("edit-title").value,
        chapter_text: $("edit-text").value,
      }),
    });
    renderChapters();
    status("正文已保存", "ok");
  }

  function setBusy(on) {
    document.querySelectorAll("button").forEach((b) => {
      if (
        b.id === "open-settings" ||
        b.id === "close-settings" ||
        b.id === "list-models" ||
        b.id === "save-settings"
      ) {
        return;
      }
      // 提纯/确认进行中的按钮保留文案，仅保持 disabled
      if (on && (b.dataset.vact === "director" || b.dataset.vact === "confirm") && b.disabled) {
        return;
      }
      b.disabled = !!on;
    });
  }

  async function run(label, path, options) {
    status(label + "…");
    setBusy(true);
    try {
      const data = await api(path, options);
      return data;
    } finally {
      if (!jobWaiting) setBusy(false);
    }
  }

  function openChapterReader() {
    const ch = chapter();
    if (!ch) {
      status("请先在左侧选一章", "err");
      return;
    }
    const live = $("edit-text")?.value;
    const body = (live != null && String(live).length ? live : ch.text || ch.draft || "").trim();
    const title = ($("edit-title")?.value || ch.title || "").trim() || `第${ch.number}章`;
    let box = document.getElementById("chapter-reader");
    if (!box) {
      box = document.createElement("div");
      box.id = "chapter-reader";
      box.className = "chapter-reader";
      box.hidden = true;
      box.innerHTML = `<div class="chapter-reader-panel" role="dialog" aria-modal="true" aria-labelledby="chapter-reader-title">
        <header class="chapter-reader-head">
          <strong id="chapter-reader-title">章节阅读</strong>
          <button type="button" class="ghost chapter-reader-close" aria-label="关闭">关闭</button>
        </header>
        <div class="chapter-reader-meta muted" id="chapter-reader-meta"></div>
        <pre class="chapter-reader-body" id="chapter-reader-body"></pre>
      </div>`;
      document.body.appendChild(box);
      const close = () => {
        box.hidden = true;
      };
      box.querySelector(".chapter-reader-close").onclick = close;
      box.addEventListener("click", (e) => {
        if (e.target === box) close();
      });
      document.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && !box.hidden) close();
      });
    }
    $("chapter-reader-title").textContent = `第${ch.number}章 · ${title}`;
    $("chapter-reader-meta").textContent = body
      ? `${body.replace(/\s+/g, "").length} 字 · 状态 ${ch.status || "—"}`
      : "尚无正文";
    $("chapter-reader-body").textContent = body || "（本章还没有正文）";
    box.hidden = false;
    $("chapter-reader-body").scrollTop = 0;
  }

  async function runAction(act) {
    if (!current) return status("先打开一本书", "err");
    if (act === "read-chapter") {
      openChapterReader();
      return;
    }
    if (act === "export") {
      window.open(`/api/novels/${current.id}/export`, "_blank");
      status("已开始导出 Markdown", "ok");
      return;
    }
    if (act === "bump-goal") {
      const committed = (current.chapters || []).filter((c) => c.status === "committed").length;
      const next = Math.max(committed + 1, Number($("book-chapters").value) || 0);
      $("book-chapters").value = next;
      status(`全书目标已设为 ${next}，可再点一键写书`, "ok");
      return;
    }
    if (act === "resume-job") {
      return relaunchInterruptedJob();
    }
    if (act === "fanqie") {
      try {
        setBusy(true);
        const data = await api(`/api/novels/${current.id}/fanqie/export`, { method: "POST" });
        window.open(`/api/novels/${current.id}/fanqie/export.zip`, "_blank");
        current = await api("/api/novels/" + current.id);
        showDesk();
        const ready = data.checklist?.ready ? "检查清单通过" : "检查清单有待处理项";
        status(`番茄发布包已导出（${ready}，暂无官方 API）`, "ok");
      } catch (err) {
        status(err.message, "err");
      } finally {
        setBusy(false);
      }
      return;
    }
    const ch = chapter();
    const note = $("note").value;
    const map = {
      idea: [
        "分析创意",
        `/api/novels/${current.id}/idea`,
        {
          method: "POST",
          body: JSON.stringify({
            note: (($("idea-note") && $("idea-note").value) || "").trim(),
          }),
        },
      ],
      architecture: ["生成/刷新框架", `/api/novels/${current.id}/architecture`, { method: "POST" }],
      "short-plan": ["刷新短篇设定/大纲", `/api/novels/${current.id}/short-plan`, { method: "POST" }],
      "short-expand": ["按目标刷新分章", `/api/novels/${current.id}/short-expand`, { method: "POST" }],
      volume: ["生成下一卷", `/api/novels/${current.id}/volume`, { method: "POST" }],
      arc: ["生成下一弧", `/api/novels/${current.id}/arc`, { method: "POST" }],
      outlines: [
        "续写细纲",
        `/api/novels/${current.id}/outlines`,
        { method: "POST", body: JSON.stringify({ count: Number($("outline-count").value) }) },
      ],
      draft: ch && ["生成正文", `/api/novels/${current.id}/chapters/${ch.number}/draft`, { method: "POST" }],
      review: ch && ["审查", `/api/novels/${current.id}/chapters/${ch.number}/review`, { method: "POST" }],
      revise: ch && [
        "改写",
        `/api/novels/${current.id}/chapters/${ch.number}/revise`,
        {
          method: "POST",
          body: JSON.stringify({
            note: (($("rewrite-note") && $("rewrite-note").value) || note || "").trim(),
          }),
        },
      ],
      iterate: ch && [
        "重写",
        `/api/novels/${current.id}/chapters/${ch.number}/iterate`,
        {
          method: "POST",
          body: JSON.stringify({
            note: (($("rewrite-note") && $("rewrite-note").value) || note || "").trim(),
            rounds: 4,
          }),
        },
      ],
      commit: ch && ["定稿", `/api/novels/${current.id}/chapters/${ch.number}/commit`, { method: "POST" }],
      unlock: ch && ["解锁", `/api/novels/${current.id}/chapters/${ch.number}/unlock`, { method: "POST" }],
      auto: [
        "自动下一章",
        `/api/novels/${current.id}/auto-next`,
        {
          method: "POST",
          body: JSON.stringify({
            note,
            auto_commit: $("auto-commit").checked,
            outline_count: 1,
          }),
        },
      ],
      autorun: [
        "连写多章",
        `/api/novels/${current.id}/auto-run`,
        {
          method: "POST",
          body: JSON.stringify({
            count: Number($("auto-count").value) || 3,
            note,
            auto_commit: $("auto-commit").checked,
            outline_count: 1,
            resume: false,
          }),
        },
      ],
      resume: [
        "从断点继续",
        `/api/novels/${current.id}/auto-run`,
        {
          method: "POST",
          body: JSON.stringify({
            count: Number($("auto-count").value) || 3,
            note,
            auto_commit: $("auto-commit").checked,
            outline_count: 1,
            resume: true,
          }),
        },
      ],
      writebook: [
        "一键写完全书",
        `/api/novels/${current.id}/write-book`,
        {
          method: "POST",
          body: JSON.stringify({
            target_chapters: Math.max(
              Number($("book-chapters").value) || 20,
              ((current.chapters || []).filter((c) => c.status === "committed").length || 0) + 1
            ),
            note,
            auto_commit: true,
            // 每章定稿后再编下一章细纲，避免一批细纲写穿导致重复磨章
            outline_count: 1,
            resume: false,
          }),
        },
      ],
      "writebook-resume": [
        "继续写下一章",
        `/api/novels/${current.id}/write-book`,
        {
          method: "POST",
          body: JSON.stringify({
            target_chapters: Math.max(
              Number($("book-chapters").value) || 20,
              ((current.chapters || []).filter((c) => c.status === "committed").length || 0) + 1
            ),
            note,
            auto_commit: true,
            outline_count: 1,
            resume: true,
          }),
        },
      ],
      shortstory: [
        "一键写短篇",
        `/api/novels/${current.id}/short-story`,
        {
          method: "POST",
          body: JSON.stringify({ note, auto_commit: true }),
        },
      ],
      "review-book": [
        "全书审校修补",
        `/api/novels/${current.id}/review-range`,
        { method: "POST", body: JSON.stringify({ auto_fix: true, fix_rounds: 2, recheck: true }) },
      ],
      "rewrite-all": [
        "全书重写",
        `/api/novels/${current.id}/rewrite-all`,
        {
          method: "POST",
          body: JSON.stringify({
            note: (($("rewrite-note") && $("rewrite-note").value) || note || "").trim(),
            resume: false,
            soft_skip: true,
            rounds: 2,
          }),
        },
      ],
      "rewrite-all-resume": [
        "续跑全书重写",
        `/api/novels/${current.id}/rewrite-all`,
        {
          method: "POST",
          body: JSON.stringify({
            note: (($("rewrite-note") && $("rewrite-note").value) || note || "").trim(),
            resume: true,
            soft_skip: true,
            rounds: 2,
          }),
        },
      ],
      "review-range": [
        "区间审校修补",
        `/api/novels/${current.id}/review-range`,
        {
          method: "POST",
          body: JSON.stringify({
            start: Number($("review-from")?.value) || 1,
            end: Number($("review-to")?.value) || 1,
            auto_fix: true,
            fix_rounds: 2,
            recheck: true,
          }),
        },
      ],
    };
    const spec = map[act];
    if (!spec) return status("先选一章", "err");
    if (act === "iterate") {
      const tip = (($("rewrite-note") && $("rewrite-note").value) || ($("note") && $("note").value) || "").trim();
      if (!tip) return status("「重写」需填写建议；无建议请用「只改写一轮」。", "err");
    }
    if (act === "rewrite-all") {
      const tip = (($("rewrite-note") && $("rewrite-note").value) || ($("note") && $("note").value) || "").trim();
      const nCh = (current.chapters || []).filter((c) => (c.text || c.draft || "").trim()).length;
      const msg = tip
        ? `将对约 ${nCh} 章有正文的章节逐章重写，并把建议喂给 Writer：\n「${tip.slice(0, 80)}${tip.length > 80 ? "…" : ""}」\n可随时跳过/停止后续跑。继续？`
        : `将对约 ${nCh} 章有正文的章节逐章改写一轮（无额外建议）。可随时跳过/停止。继续？`;
      if (!confirm(msg)) return;
    }
    try {
      progressLog = [];
      const started = await run(spec[0], spec[1], spec[2]);
      current = started;
      if (LONG_ACTS.has(act)) {
        connectStream(current.id, { reset: true });
        renderProgress(current.run, null);
        status(spec[0] + "已开始，输出流实时刷新", "ok");
        setBusy(true);
        await waitForJob(current.id);
        current = await api("/api/novels/" + current.id);
      }
      const drafted = [...(current.chapters || [])].reverse().find((c) => c.text || c.draft);
      if (
        drafted &&
        [
          "draft",
          "review",
          "revise",
          "iterate",
          "auto",
          "autorun",
          "resume",
          "writebook",
          "writebook-resume",
          "shortstory",
          "commit",
          "unlock",
        ].includes(act)
      ) {
        selectedChapter = drafted.number;
        if (act !== "commit") tab = "text";
      }
      // 创意/架构生成后切到对应页，避免内容已落盘却仍停在书况空白感
      if (act === "idea") tab = "idea";
      else if (act === "architecture" || act === "short-plan") tab = "arch";
      else if (act === "short-expand" || act === "outlines" || act === "volume" || act === "arc") tab = "plan";
      else if (
        act === "commit" ||
        act === "writebook" ||
        act === "writebook-resume" ||
        act === "shortstory" ||
        act === "review-book" ||
        act === "review-range"
      ) {
        tab = "status";
      }
      syncTabs();
      await refreshBooks();
      // Always re-fetch novel so chapter list reflects drafts/commits even for short acts
      current = await api("/api/novels/" + current.id);
      await loadBundle(selectedChapter);
      showDesk();
      const finalRun = current.run || {};
      if (finalRun.status === "error") status(finalRun.error || spec[0] + "失败", "err");
      else if (act === "iterate") {
        const chNow = (current.chapters || []).find((c) => c.number === selectedChapter);
        const ok = !!(chNow?.review?.pass) && finalRun.step === "iterate_done";
        const msg =
          finalRun.message ||
          (ok ? "迭代完成 · 审查通过" : "迭代结束仍有审查问题，可再点「迭代本章」");
        status(msg, ok ? "ok" : "err");
      } else status(spec[0] + "完成", "ok");
    } catch (err) {
      try {
        current = await api("/api/novels/" + current.id);
        renderProgress(current.run);
        renderChapters();
        renderContext();
      } catch (_) {}
      status(err.message, "err");
    } finally {
      setBusy(false);
    }
  }

  function readSettings() {
    return {
      base_url: $("base-url").value,
      api_key: $("api-key").value,
      model: $("model").value,
      review_model: $("review-model").value,
      temperature: Number($("temperature").value),
      max_tokens: Number($("max-tokens").value),
      outline_count: Number($("outline-count").value) || 3,
      auto_count: Number($("auto-count").value) || 3,
      book_chapters: Number($("book-chapters").value) || 20,
      words_per_chapter: readWordsPerChapter(),
      auto_commit: !!$("auto-commit").checked,
    };
  }

  function fillWritePrefs(s) {
    if (!$("outline-count")) return;
    $("outline-count").value = s.outline_count ?? 1;
    $("auto-count").value = s.auto_count ?? 3;
    $("book-chapters").value = s.book_chapters ?? 20;
    // 字数与章数严格分开；落盘值若异常（像章数）则回退默认 1800
    if ($("words-per-chapter")) {
      let wpc = Number(s.words_per_chapter);
      if (!Number.isFinite(wpc) || wpc < 800 || wpc > 5000) wpc = 1800;
      $("words-per-chapter").value = wpc;
    }
    $("auto-commit").checked = !!s.auto_commit;
    syncWritePrefsToModal();
  }

  function syncWritePrefsToModal() {
    const map = [
      ["outline-count", "m-outline-count"],
      ["auto-count", "m-auto-count"],
      ["book-chapters", "m-book-chapters"],
      ["words-per-chapter", "m-words-per-chapter"],
      ["review-from", "m-review-from"],
      ["review-to", "m-review-to"],
      ["rewrite-from", "m-rewrite-from"],
      ["rewrite-to", "m-rewrite-to"],
    ];
    for (const [src, dst] of map) {
      if ($(src) && $(dst)) $(dst).value = $(src).value;
    }
    if ($("auto-commit") && $("m-auto-commit")) $("m-auto-commit").checked = !!$("auto-commit").checked;
  }

  function syncWritePrefsFromModal() {
    const map = [
      ["m-outline-count", "outline-count"],
      ["m-auto-count", "auto-count"],
      ["m-book-chapters", "book-chapters"],
      ["m-words-per-chapter", "words-per-chapter"],
      ["m-review-from", "review-from"],
      ["m-review-to", "review-to"],
      ["m-rewrite-from", "rewrite-from"],
      ["m-rewrite-to", "rewrite-to"],
    ];
    for (const [src, dst] of map) {
      if ($(src) && $(dst)) $(dst).value = $(src).value;
    }
    if ($("m-auto-commit") && $("auto-commit")) $("auto-commit").checked = !!$("m-auto-commit").checked;
  }

  function openDeskModal(id) {
    syncWritePrefsToModal();
    document.querySelectorAll(".desk-modal").forEach((el) => {
      el.hidden = true;
    });
    const box = document.getElementById(`modal-${id}`);
    if (box) box.hidden = false;
  }

  function closeDeskModals() {
    syncWritePrefsFromModal();
    document.querySelectorAll(".desk-modal").forEach((el) => {
      el.hidden = true;
    });
  }

  function fillSettings(s) {
    $("base-url").value = s.base_url;
    $("api-key").value = s.api_key;
    $("model").value = s.model || "";
    $("review-model").value = s.review_model || "";
    $("temperature").value = s.temperature;
    $("max-tokens").value = s.max_tokens;
    fillWritePrefs(s);
    syncModelChip();
  }

  const CHAT_ATTACH_MAX = 8;
  const CHAT_ATTACH_MAX_BYTES = 6 * 1024 * 1024;
  let chatPendingImages = [];

  function renderChatAttachPreview() {
    const box = $("chat-attach-preview");
    if (!box) return;
    box.replaceChildren();
    if (!chatPendingImages.length) {
      box.hidden = true;
      return;
    }
    box.hidden = false;
    chatPendingImages.forEach((item, idx) => {
      const wrap = document.createElement("div");
      wrap.className = "chat-attach-thumb";
      const img = document.createElement("img");
      img.src = item.preview || item.data;
      img.alt = item.name || "待发图片";
      const del = document.createElement("button");
      del.type = "button";
      del.title = "移除";
      del.setAttribute("aria-label", "移除图片");
      del.textContent = "×";
      del.onclick = () => {
        chatPendingImages.splice(idx, 1);
        renderChatAttachPreview();
      };
      wrap.append(img, del);
      box.appendChild(wrap);
    });
  }

  function fileToChatImage(file) {
    return new Promise((resolve, reject) => {
      if (!file || !String(file.type || "").startsWith("image/")) {
        reject(new Error("只支持图片文件"));
        return;
      }
      if (file.size > CHAT_ATTACH_MAX_BYTES) {
        reject(new Error(`图片过大（≤${Math.floor(CHAT_ATTACH_MAX_BYTES / 1024 / 1024)}MB）`));
        return;
      }
      const reader = new FileReader();
      reader.onload = () => {
        resolve({
          id: `${Date.now()}_${Math.random().toString(36).slice(2, 8)}`,
          name: file.name || "image.png",
          mime: file.type || "image/png",
          data: String(reader.result || ""),
          preview: String(reader.result || ""),
        });
      };
      reader.onerror = () => reject(new Error("读取图片失败"));
      reader.readAsDataURL(file);
    });
  }

  async function addChatAttachFiles(fileList) {
    const files = [...(fileList || [])];
    if (!files.length) return;
    const room = CHAT_ATTACH_MAX - chatPendingImages.length;
    if (room <= 0) return status(`最多附 ${CHAT_ATTACH_MAX} 张图`, "err");
    const take = files.slice(0, room);
    try {
      const next = [];
      for (const f of take) next.push(await fileToChatImage(f));
      chatPendingImages = chatPendingImages.concat(next);
      renderChatAttachPreview();
      if (files.length > room) status(`已截断到 ${CHAT_ATTACH_MAX} 张`, "err");
    } catch (err) {
      status(err.message || "添加图片失败", "err");
    }
  }

  function collectImageFilesFromDataTransfer(dt) {
    if (!dt) return [];
    const out = [];
    const seen = new Set();
    const pushFile = (f) => {
      if (!f || !String(f.type || "").startsWith("image/")) return;
      // clipboard 里 files + items 常是同一张，name/lastModified 可能不一致 → 用 size+type 去重
      const key = `${f.size}|${f.type}|${f.name || ""}`;
      if (seen.has(key)) return;
      seen.add(key);
      out.push(f);
    };
    const fromFiles = dt.files ? [...dt.files].filter((f) => f && String(f.type || "").startsWith("image/")) : [];
    if (fromFiles.length) {
      fromFiles.forEach(pushFile);
      return out;
    }
    if (dt.items && dt.items.length) {
      [...dt.items].forEach((item) => {
        if (item.kind === "file" && String(item.type || "").startsWith("image/")) {
          try {
            pushFile(item.getAsFile());
          } catch (_) {}
        }
      });
    }
    return out;
  }

  async function sendChatStreaming(message, images = []) {
    // progress → 步骤条 only；气泡等 token 再流式填充
    const payloadImages = (images || [])
      .filter((x) => x && x.data)
      .map((x) => ({ name: x.name || "image.png", mime: x.mime || "image/png", data: x.data }));
    if (!chat) chat = { messages: [] };
    chat.messages = chat.messages || [];
    const optimistic = {
      role: "user",
      content: message || (payloadImages.length ? "（附图）" : ""),
    };
    if (payloadImages.length) {
      optimistic.images = payloadImages.map((x) => ({
        name: x.name,
        mime: x.mime,
        url: x.data,
      }));
    }
    chat.messages.push(optimistic);
    chat.messages.push({ role: "assistant", content: "…", agent: "顾问" });
    const assistantIdx = chat.messages.length - 1;
    renderChat({ streamIdx: assistantIdx });
    clearChatFlowProgress();
    status("对方正在输入…");
    setBusy(true);
    let gotToken = false;
    let gotDone = false;
    const body = { message, images: payloadImages };
    try {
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
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        while (true) {
          const nl = buf.indexOf("\n");
          if (nl < 0) break;
          let line = buf.slice(0, nl);
          buf = buf.slice(nl + 1);
          line = line.replace(/\r$/, "").trim();
          if (!line || line.startsWith(":") || !line.startsWith("data:")) continue;
          let evt;
          try {
            evt = JSON.parse(line.slice(5).trim());
          } catch (_) {
            continue;
          }
          if (evt.event === "progress") {
            // 忽略工序进度（直出聊天）
            clearChatFlowProgress();
          } else if (evt.event === "meta") {
            clearChatFlowProgress();
            if (!gotToken) status("对方正在输入…");
          } else if (evt.event === "token" && evt.text) {
            if (!gotToken) {
              gotToken = true;
              chat.messages[assistantIdx].content = "";
              status("");
            }
            chat.messages[assistantIdx].content += evt.text;
            paintChatStream(assistantIdx);
          } else if (evt.event === "done") {
            gotDone = true;
            if (evt.chat) chat = evt.chat;
            const msgs = chat.messages || [];
            for (const m of msgs) {
              if (m?.role === "assistant" && typeof m.content === "string") {
                m.content = cleanChatText(m.content);
              }
            }
            clearChatFlowProgress();
            renderChat();
          } else if (evt.event === "error") {
            throw new Error(evt.message || "对话失败");
          }
        }
      }
      if (!gotToken && !gotDone) {
        throw new Error("流式无内容");
      }
      status(gotToken ? "已流式回复" : "已回复", "ok");
    } catch (err) {
      if (!gotToken) {
        try {
          if (chat?.messages?.[assistantIdx]?.role === "assistant") chat.messages.pop();
          if (chat?.messages?.length && chat.messages[chat.messages.length - 1]?.role === "user") {
            chat.messages.pop();
          }
          chat = await api("/api/chat/message", {
            method: "POST",
            body: JSON.stringify(body),
          });
          clearChatFlowProgress();
          renderChat();
          status("已回复", "ok");
        } catch (err2) {
          status(err2.message || err.message, "err");
        }
      } else {
        status(err.message || "流式中断", "err");
        try {
          chat = await api("/api/chat");
          renderChat();
        } catch (_) {}
      }
    } finally {
      setBusy(false);
    }
  }

  if ($("chat-attach") && $("chat-attach-input")) {
    $("chat-attach").onclick = () => $("chat-attach-input").click();
    $("chat-attach-input").addEventListener("change", async (e) => {
      await addChatAttachFiles(e.target.files);
      e.target.value = "";
    });
  }

  $("chat-send").onclick = async () => {
    const message = $("chat-text").value.trim();
    const images = chatPendingImages.slice();
    if (!message && !images.length) return status("先输入想法或添加图片", "err");
    $("chat-text").value = "";
    chatPendingImages = [];
    renderChatAttachPreview();
    await sendChatStreaming(message, images);
  };

  $("chat-text").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      $("chat-send").click();
    }
  });

  // Ctrl/Cmd+V：只在 .chat-input 绑一次（勿再绑 #chat-text，否则冒泡会加两遍）
  const chatInputRoot = document.querySelector(".chat-input");
  if (chatInputRoot) {
    chatInputRoot.addEventListener("paste", async (e) => {
      const dt = e.clipboardData;
      if (!dt) return;
      const files = collectImageFilesFromDataTransfer(dt);
      if (!files.length) return;
      e.preventDefault();
      e.stopPropagation();
      await addChatAttachFiles(files);
    });
    // 拖拽图片进输入区
    const clearDrag = () => chatInputRoot.classList.remove("is-dragover");
    ["dragenter", "dragover"].forEach((ev) => {
      chatInputRoot.addEventListener(ev, (e) => {
        const types = [...(e.dataTransfer?.types || [])];
        if (!types.includes("Files")) return;
        e.preventDefault();
        e.stopPropagation();
        if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
        chatInputRoot.classList.add("is-dragover");
      });
    });
    ["dragleave", "dragend"].forEach((ev) => {
      chatInputRoot.addEventListener(ev, (e) => {
        if (e.target === chatInputRoot || !chatInputRoot.contains(e.relatedTarget)) clearDrag();
      });
    });
    chatInputRoot.addEventListener("drop", async (e) => {
      clearDrag();
      const dt = e.dataTransfer;
      if (!dt) return;
      const files = collectImageFilesFromDataTransfer(dt);
      if (!files.length) return;
      e.preventDefault();
      e.stopPropagation();
      await addChatAttachFiles(files);
    });
  }

  $("create-from-chat").onclick = async () => {
    try {
      const novel = await run("根据对话创建书", "/api/chat/create-novel", {
        method: "POST",
        body: JSON.stringify({ format: "serial" }),
      });
      await refreshBooks();
      await refreshChat();
      await openNovel(novel.id);
      tab = "status";
      syncTabs();
      renderToolbar();
      renderPanel();
      status("书已创建。书况页可看创意/框架摘要；先「分析创意」再「生成架构」，或直接「一键写完全书」。", "ok");
    } catch (err) {
      status(err.message, "err");
    }
  };

  $("create-short-from-chat").onclick = async () => {
    try {
      // Same path as 根据对话创建书 — uses active chat + short_story Skill on server
      const novel = await run("根据对话创建短篇", "/api/chat/create-novel", {
        method: "POST",
        body: JSON.stringify({ format: "short_story" }),
      });
      await refreshBooks();
      await refreshChat();
      await openNovel(novel.id);
      tab = "status";
      syncTabs();
      renderToolbar();
      renderPanel();
      status("短篇已根据对话创建（番茄规范）。可「分析创意」或「一键写短篇」。", "ok");
    } catch (err) {
      status(err.message, "err");
    }
  };

  $("new-chat").onclick = async () => {
    chat = await api("/api/chat/new", { method: "POST" });
    renderChat();
    status("已开新对话", "ok");
  };

  $("back").onclick = () => {
    showHome();
    status("回到对话开书");
  };

  if ($("book-title-save")) {
    $("book-title-save").onclick = () => saveBookTitleManual().catch((e) => status(e.message, "err"));
  }
  if ($("book-title-ai")) {
    $("book-title-ai").onclick = () => saveBookTitleAi().catch((e) => status(e.message, "err"));
  }
  if ($("book-title-input")) {
    $("book-title-input").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        saveBookTitleManual().catch((err) => status(err.message, "err"));
      }
    });
  }
  if ($("task-progress-toggle")) {
    $("task-progress-toggle").onclick = () => {
      const panel = $("task-progress");
      if (!panel || panel.hidden) return;
      setTaskBarExpanded(panel.classList.contains("collapsed"));
    };
  }
  // 默认折叠，避免任务卡占满设定/大纲
  setTaskBarExpanded(false);

  document.querySelectorAll(".tabs button").forEach((btn) => {
    btn.onclick = () => {
      tab = btn.dataset.tab;
      syncTabs();
      renderToolbar();
      renderPanel();
      renderContext();
    };
  });

  async function loadSystemCatalog() {
    try {
      const data = await api("/api/system");
      const agents = (data.agents || [])
        .map((a) => `${a.name} ← ${a.skill} · 工具 ${a.tools.length} 个`)
        .join("\n");
      $("system-catalog").textContent =
        `主编：${data.orchestrator}（已接线）\n` +
        `Agent ${data.agents.length} · Tool ${data.tools.length} · Skill ${data.skills.length}\n\n` +
        agents +
        `\n\n技能：${(data.skills || []).join(", ")}`;
    } catch (err) {
      $("system-catalog").textContent = err.message;
    }
  }

  $("open-settings").onclick = () => {
    $("settings-drawer").classList.add("open");
    loadSystemCatalog();
  };
  $("close-settings").onclick = () => $("settings-drawer").classList.remove("open");
  $("settings-drawer").onclick = (e) => {
    if (e.target === $("settings-drawer")) $("settings-drawer").classList.remove("open");
  };

  $("save-settings").onclick = async () => {
    try {
      fillSettings(await api("/api/settings", { method: "PUT", body: JSON.stringify(readSettings()) }));
      status("模型设置已保存", "ok");
    } catch (err) {
      status(err.message, "err");
    }
  };

  $("save-write-prefs").onclick = async () => {
    try {
      syncWritePrefsFromModal();
      const wpc = readWordsPerChapter();
      const bookCh = Number($("book-chapters").value) || 20;
      const autoCh = Number($("auto-count").value) || 3;
      const wordsGoal = bookCh * wpc;
      fillWritePrefs(
        await api("/api/settings", {
          method: "PUT",
          body: JSON.stringify({
            outline_count: Number($("outline-count").value) || 1,
            auto_count: autoCh,
            book_chapters: bookCh,
            words_per_chapter: wpc,
            auto_commit: !!$("auto-commit").checked,
          }),
        })
      );
      // Sync current book: 全书字数 = 章数 × 每章字数
      if (current?.id && current?.meta) {
        const isShort = ["short", "short_story", "短篇"].includes(
          String(current.meta.format || "").toLowerCase()
        );
        current = await api(`/api/novels/${current.id}`, {
          method: "PUT",
          body: JSON.stringify({
            meta: {
              ...current.meta,
              words_per_chapter: wpc,
              book_chapters: bookCh,
              target_chapters: bookCh,
              ...(isShort ? { target_words: wordsGoal } : {}),
            },
          }),
        });
        if (isShort) {
          current = await api(`/api/novels/${current.id}/short-expand`, { method: "POST" });
        }
        renderContext();
        renderProgress(current.run);
        renderChapters();
        renderPanel();
      }
      closeDeskModals();
      status(`写作参数已保存（${bookCh}×${wpc}＝${wordsGoal} 字）`, "ok");
    } catch (err) {
      status(err.message, "err");
    }
  };

  document.querySelectorAll("[data-open-modal]").forEach((btn) => {
    btn.onclick = () => openDeskModal(btn.dataset.openModal);
  });
  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.onclick = () => closeDeskModals();
  });
  document.querySelectorAll(".desk-modal").forEach((box) => {
    box.addEventListener("click", (e) => {
      if (e.target === box) closeDeskModals();
    });
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    const open = [...document.querySelectorAll(".desk-modal")].find((el) => !el.hidden);
    if (open) closeDeskModals();
  });

  async function relaunchInterruptedJob() {
    if (!current) return status("先打开一本书", "err");
    const run = current.run || {};
    const task = run.task || "";
    // Prefer dedicated writing endpoints when we know the task; job-control resume also relaunches.
    if (task === "write_book") return runAction("writebook-resume");
    if (task === "auto_run") return runAction("resume");
    if (task === "short_story") return runAction("shortstory");
    if (task === "rewrite_all") return runAction("rewrite-all-resume");
    try {
      progressLog = [];
      connectStream(current.id, { reset: true });
      setBusy(true);
      const data = await api(`/api/novels/${current.id}/job-control`, {
        method: "POST",
        body: JSON.stringify({ action: "resume" }),
      });
      if (data.run) current.run = data.run;
      if (!data.relaunched && !data.job_alive) {
        status(data.detail || "没有可续写的任务", "err");
        return;
      }
      renderProgress(current.run, null, data);
      status("续写已启动，任务流刷新中…", "ok");
      maybeWatchRun();
      await waitForJob(current.id);
      current = await api("/api/novels/" + current.id);
      showDesk();
      status("续写结束", "ok");
    } catch (err) {
      status(err.message, "err");
    } finally {
      setBusy(false);
    }
  }

  document.querySelectorAll("#task-controls [data-job]").forEach((btn) => {
    btn.onclick = async () => {
      if (!current) return status("先打开一本书", "err");
      const action = btn.dataset.job;
      // Dead worker: 「继续」= 真正续写拉起，而不是只清 pause 标志
      if (action === "resume" && !(current.run && current.run.job_alive)) {
        return relaunchInterruptedJob();
      }
      try {
        const data = await api(`/api/novels/${current.id}/job-control`, {
          method: "POST",
          body: JSON.stringify({ action }),
        });
        status(`已发送：${action}`, data.job_alive ? "ok" : "");
        if (data.relaunched) {
          if (data.run) current.run = data.run;
          maybeWatchRun();
          await waitForJob(current.id);
          current = await api("/api/novels/" + current.id);
          showDesk();
        } else {
          connectStream(current.id);
        }
      } catch (err) {
        status(err.message, "err");
      }
    };
  });

  async function startReviewJob(label, body) {
    if (!current) return status("先打开一本书", "err");
    try {
      progressLog = [];
      connectStream(current.id, { reset: true });
      setBusy(true);
      const started = await api(`/api/novels/${current.id}/review-range`, {
        method: "POST",
        body: JSON.stringify(body),
      });
      current = { ...current, run: started.run || started };
      renderProgress(current.run, null, started);
      status(label + "已开始", "ok");
      await waitForJob(current.id);
      current = await api("/api/novels/" + current.id);
      tab = "status";
      syncTabs();
      showDesk();
      status(label + "结束", "ok");
    } catch (err) {
      status(err.message, "err");
    } finally {
      setBusy(false);
    }
  }

  $("review-range").onclick = () => {
    syncWritePrefsFromModal();
    closeDeskModals();
    return startReviewJob("区间审校修补", {
      start: Number($("review-from").value) || 1,
      end: Number($("review-to").value) || 1,
      auto_fix: true,
      fix_rounds: 2,
      recheck: true,
    });
  };

  $("review-book").onclick = () => {
    closeDeskModals();
    return startReviewJob("全书审校修补", { auto_fix: true, fix_rounds: 2, recheck: true });
  };

  $("fanqie-checklist").onclick = async () => {
    if (!current) return status("先打开一本书", "err");
    closeDeskModals();
    try {
      const data = await api(`/api/novels/${current.id}/fanqie/checklist`);
      current.fanqie = { ...(current.fanqie || {}), checklist: data };
      tab = "status";
      syncTabs();
      renderPanel();
      status(data.ready ? "检查清单：可准备上传" : "检查清单：还有待处理项", data.ready ? "ok" : "");
    } catch (err) {
      status(err.message, "err");
    }
  };

  $("fanqie-export").onclick = async () => {
    if (!current) return status("先打开一本书", "err");
    closeDeskModals();
    try {
      setBusy(true);
      const data = await api(`/api/novels/${current.id}/fanqie/export`, { method: "POST" });
      window.open(`/api/novels/${current.id}/fanqie/export.zip`, "_blank");
      current = await api("/api/novels/" + current.id);
      tab = "status";
      syncTabs();
      showDesk();
      status(`番茄发布包已就绪（${data.checklist?.ready ? "清单通过" : "清单有提醒"}）`, "ok");
    } catch (err) {
      status(err.message, "err");
    } finally {
      setBusy(false);
    }
  };

  async function startRewriteAll(resume) {
    if (!current) return status("先打开一本书", "err");
    const tip = (($("rewrite-note") && $("rewrite-note").value) || ($("note") && $("note").value) || "").trim();
    const nCh = (current.chapters || []).filter((c) => (c.text || c.draft || "").trim()).length;
    if (!resume) {
      const msg = tip
        ? `将对约 ${nCh} 章有正文的章节逐章重写，并把建议喂给 Writer：\n「${tip.slice(0, 80)}${tip.length > 80 ? "…" : ""}」\n可随时跳过/停止后续跑。继续？`
        : `将对约 ${nCh} 章有正文的章节逐章改写一轮（无额外建议）。可随时跳过/停止。继续？`;
      if (!confirm(msg)) return;
    }
    try {
      progressLog = [];
      connectStream(current.id, { reset: true });
      setBusy(true);
      const started = await api(`/api/novels/${current.id}/rewrite-all`, {
        method: "POST",
        body: JSON.stringify({ note: tip, resume: !!resume, soft_skip: true, rounds: 2 }),
      });
      current = { ...current, run: started.run || started };
      renderProgress(current.run, null, started);
      status(resume ? "全书重写续跑已开始" : "全书重写已开始", "ok");
      await waitForJob(current.id);
      current = await api("/api/novels/" + current.id);
      showDesk();
      status("全书重写结束", "ok");
    } catch (err) {
      status(err.message, "err");
    } finally {
      setBusy(false);
    }
  }

  if ($("rewrite-all"))
    $("rewrite-all").onclick = () => {
      closeDeskModals();
      return startRewriteAll(false);
    };
  if ($("rewrite-all-resume"))
    $("rewrite-all-resume").onclick = () => {
      closeDeskModals();
      return startRewriteAll(true);
    };

  $("rewrite-range").onclick = async () => {
    if (!current) return status("先打开一本书", "err");
    syncWritePrefsFromModal();
    closeDeskModals();
    const start = Number($("rewrite-from").value) || 1;
    const end = Number($("rewrite-to").value) || start;
    if (!confirm(`将清空并重写第 ${start}-${end} 章，且先自动快照。继续？`)) return;
    try {
      progressLog = [];
      connectStream(current.id, { reset: true });
      setBusy(true);
      const started = await api(`/api/novels/${current.id}/rewrite-range`, {
        method: "POST",
        body: JSON.stringify({
          start,
          end,
          note: $("note").value,
          auto_commit: true,
        }),
      });
      current = { ...current, run: started.run || started };
      renderProgress(current.run, null, started);
      status("批量重写已开始", "ok");
      await waitForJob(current.id);
      current = await api("/api/novels/" + current.id);
      showDesk();
      status("批量重写结束", "ok");
    } catch (err) {
      status(err.message, "err");
    } finally {
      setBusy(false);
    }
  };

  $("snapshot-now").onclick = async () => {
    if (!current) return status("先打开一本书", "err");
    try {
      const snap = await api(`/api/novels/${current.id}/snapshot`, { method: "POST" });
      status(`快照已保存：${snap.snapshot}`, "ok");
    } catch (err) {
      status(err.message, "err");
    }
  };

  $("export-zip").onclick = () => {
    if (!current) return status("先打开一本书", "err");
    window.open(`/api/novels/${current.id}/export.zip`, "_blank");
    status("已开始导出 ZIP", "ok");
  };

  $("list-models").onclick = async () => {
    try {
      await api("/api/settings", { method: "PUT", body: JSON.stringify(readSettings()) });
    } catch (_) {
      /* still try list */
    }
    try {
      const models = await refreshModelStatus();
      if (models[0] && $("model")) {
        const prefer =
          models.find((m) => /novel-qwen/i.test(String(m))) || models[0];
        $("model").value = shortModelName(prefer) || prefer;
        syncModelChip({ connected: true, model: shortModelName($("model").value) });
      }
      status(models.length ? `已连接：${shortModelName($("model")?.value) || models[0]}` : "接口通了，但没有模型", models.length ? "ok" : "err");
    } catch (err) {
      syncModelChip({ connected: false, error: err.message });
      status(err.message, "err");
    }
  };

  $("model-list").onchange = () => {
    if ($("model-list").value) {
      $("model").value = $("model-list").value;
      syncModelChip();
    }
  };

  async function routeFromHash() {
    const videoRoute = parseVideoHash(location.hash);
    if (videoRoute) {
      const { id, page, ep } = videoRoute;
      // 裸 #/.../video → 规范到 /purify（replace，不堆历史）
      if (/^#\/book\/[a-zA-Z0-9]+\/video\/?$/.test(location.hash)) {
        setHashQuiet(videoHashFor(id, "purify"), { replace: true });
      }
      // 已在目标页：避免 hashchange 循环
      if (
        inVideoStudio &&
        current?.id === id &&
        !$("video-studio")?.hidden &&
        videoStudioView === page &&
        (page !== "detail" || Number(videoSelectedEp) === Number(ep))
      ) {
        return;
      }
      // 勿经 showDesk 改写 hash
      if (!current || current.id !== id) await openNovel(id, { syncHash: false });
      else {
        $("desk").classList.remove("open");
      }
      videoStudioView = page;
      if (page === "detail") {
        videoSelectedEp = ep != null ? Number(ep) : videoSelectedEp;
      } else {
        videoSelectedEp = null;
        videoSelectedClipId = null;
      }
      await openVideoStudio({ syncHash: false, page, ep });
      return;
    }
    // 仅书桌：不要用前缀匹配，否则会吃掉 /video
    const match = location.hash.match(/^#\/book\/([a-zA-Z0-9]+)\/?$/);
    if (match) {
      const id = match[1];
      if (!inVideoStudio && current?.id === id && $("desk")?.classList.contains("open")) return;
      await openNovel(id, { syncHash: false });
      return;
    }
    if (!location.hash || location.hash === "#" || location.hash === "#/") {
      showHome();
      return;
    }
  }

  if ($("video-back")) {
    $("video-back").onclick = () => {
      if (current) showDesk({ syncHash: true });
      else showHome();
    };
  }

  window.addEventListener("hashchange", () => {
    routeFromHash().catch((err) => status(err.message, "err"));
  });

  (async () => {
    try {
      $("model-chip") && ($("model-chip").textContent = "模型加载中…");
      $("status") && ($("status").textContent = "加载中…");
      fillSettings(await api("/api/settings"));
      // 模型状态与书架分开：互不影响
      await refreshModelStatus().catch(() => syncModelChip({ connected: false }));
      try {
        await refreshBooks();
      } catch (bookErr) {
        status(`书架加载失败：${bookErr.message}`, "err");
      }
      try {
        await refreshChat();
      } catch (_) {
        /* chat optional at boot */
      }
      await routeFromHash();
      const chip = $("model-chip")?.textContent || "";
      status(chip.includes("未连") ? "面板已开，模型未连通 — 可开「模型设置」重试" : "先对话，再创建书");
    } catch (err) {
      syncModelChip({ connected: false, error: err.message });
      status(err.message, "err");
    }
  })();
})();

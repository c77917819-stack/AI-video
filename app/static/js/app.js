(() => {
  const _tr = (s, en) => (window.I18N ? window.I18N.t(s, en) : s);
  function relDisplayPath(p) {
    const s = String(p || "").replace(/\\/g, "/").trim();
    if (!s) return "";
    const m = s.match(/\/data\/novels\/[^/]+\/(.+)$/);
    if (m) return m[1];
    const m2 = s.match(/\/(video\/.+|audience\/.+|profiles\.json)$/);
    if (m2) return m2[1];
    return s.replace(/^\/home\/[^/]+\/Projects\/[^/]+\//, "");
  }
  let novels = [];
  let chat = null;
  let current = null;
  const HOME_CHAT_ID_KEY = "mb-home-chat-id";
  let homeChatId = "";
  try {
    homeChatId = String(localStorage.getItem(HOME_CHAT_ID_KEY) || "").trim();
  } catch (_) {}
  function persistHomeChatId(id) {
    try {
      if (id) localStorage.setItem(HOME_CHAT_ID_KEY, id);
      else localStorage.removeItem(HOME_CHAT_ID_KEY);
    } catch (_) {}
  }
  function isHomeVisible() {
    const home = document.getElementById("home");
    if (!home || home.classList.contains("hidden")) return false;
    if (document.body.classList.contains("card-mode-open")) return false;
    if (document.getElementById("desk")?.classList.contains("open")) return false;
    if (document.getElementById("video-studio")?.classList.contains("open")) return false;
    return true;
  }
  function rememberHomeChat() {
    if (!isHomeVisible()) return;
    if (current?.id) return; // 已经打开项目（即将进入卡片/书桌/视频）时不能把项目对话记成首页会话
    const cid = String(chat?.id || "").trim();
    if (!cid) return;
    homeChatId = cid;
    persistHomeChatId(cid);
  }
  async function ensureHomeChat() {
    const curId = String(chat?.id || "").trim();
    if (homeChatId) {
      if (homeChatId !== curId) {
        try {
          await refreshChat(homeChatId);
          return;
        } catch (_) {
          homeChatId = "";
          persistHomeChatId("");
        }
      } else {
        syncChatAgentScope();
        renderChat();
        return;
      }
    }
    // 没有记录过首页会话：当前会话若未绑定作品就直接沿用
    if (curId && !String(chat?.novel_id || "").trim()) {
      homeChatId = curId;
      persistHomeChatId(curId);
      syncChatAgentScope();
      renderChat();
      return;
    }
    // 当前会话绑定了项目（例如全局 active_chat 指向了卡片/项目对话）：新建独立的未绑定首页会话
    try {
      // 不归档当前项目会话；只建一段空白首页会话
      chat = await api("/api/chat/new?archive=0", { method: "POST" });
      homeChatId = String(chat?.id || "");
      persistHomeChatId(homeChatId);
      syncChatAgentScope();
      renderChat();
      updateChatStreamUI();
    } catch (_) {
      syncChatAgentScope();
      renderChat();
    }
  }
  let lastOpenedNovelId = ""; // 记住最近打开的作品，供顶栏模式切换续接（进书架或新对话后失效）
  let lastOpenedNovelFormat = "";
  let modeSwitchActive = "";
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
  let videoEpFilter = "all"; // all | todo | done —— 集列表筛选
  let videoScriptEp = null; // 短剧：单集逐场剧本当前选中集
  /** 提纯页未保存草稿：避免重渲染把输入冲回旧锁定值 */
  let videoPlanDraft = null; // { episode_count, episode_min, note } | null
  let audienceState = null;
  let audiencePollTimer = null;
  let audienceForm = {};
  let audienceOneclickBusy = false; // 一键改写进行中（防止重复点击/重渲染后误触发）
  let audiencePendingMsg = ""; // 单次改写建议生成中（等待本地模型返回时的可见进度提示）
    const VIDEO_PAGES = [
    ["draft", "短剧底稿"],
    ["analyze", "①分析小说"],
    ["purify", "②提纯"],
    ["episode_parse", "③集解析"],
    ["scripts", "③½逐场剧本"],
    ["cast", "④人物入库"],
    ["scenes", "⑤场景入库"],
    ["episodes", "⑥切片对镜"],
    ["images", "⑦生成合成"],
    ["audience", "观众校验"],
    ["export", "导出"],
  ];
  const VIDEO_PAGE_BACK = {
    purify: "analyze",
    episode_parse: "purify",
    scripts: "episode_parse",
    cast: "episode_parse",
    scenes: "cast",
    assets: "scenes",
    episodes: "scenes",
    images: "episodes",
    export: "episodes",
    detail: "episodes",
    audience: "scripts",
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
  let statusTimer = 0;
  const status = (text, kind = "") => {
    // Never toast huge truncated model dumps
    if (typeof text === "string" && text.length > 220) {
      text = text.slice(0, 200).replace(/\s+/g, " ") + "…";
    }
    const el = $("status");
    if (!el) return;
    el.textContent = text || "";
    el.className = text ? `${kind || ""} is-show`.trim() : "";
    clearTimeout(statusTimer);
    if (text) {
      statusTimer = setTimeout(() => {
        el.classList.remove("is-show");
      }, kind === "err" ? 8000 : 5000);
    }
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

  function syncModelChip() {
    const model = $("model").value || _tr("未选择模型");
    const review = $("review-model").value;
    $("model-chip").textContent = review && review !== model ? _tr(`${model} / 审校:${review}`) : model;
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
    let seg = page || "analyze";
    if (seg === "assets") seg = "library";
    if (seg === "detail") {
      const n = Number(ep || videoSelectedEp || 0);
      if (n > 0) return `#/book/${id}/video/episode/${n}`;
      return `#/book/${id}/video/episodes`;
    }
    if (!["draft", "analyze", "purify", "cast", "scenes", "library", "episode_parse", "scripts", "episodes", "images", "audience", "export"].includes(seg)) seg = "purify";
    return `#/book/${id}/video/${seg}`;
  }

  function parseVideoHash(hash) {
    const h = String(hash || location.hash || "");
    const m = h.match(
      /^#\/book\/([a-zA-Z0-9]+)\/video(?:\/(draft|analyze|purify|cast|scenes|library|assets|episode_parse|scripts|episodes|images|audience|export|episode)(?:\/(\d+))?)?\/?$/
    );
    if (!m) return null;
    let page = m[2] || "analyze";
    const ep = m[3] ? Number(m[3]) : null;
    if (page === "assets" || page === "library") page = "scenes";
    if (page === "images") page = "images";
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

  async function showHome() {
    stopWatchRun();
    stopStream();
    stopCastRefPoll();
    status("");
    current = null;
    selectedChapter = null;
    inVideoStudio = false;
    videoState = null;
    $("home").classList.remove("hidden");
    $("shelf")?.setAttribute("hidden", "");
    $("desk").classList.remove("open");
    if ($("video-studio")) {
      $("video-studio").hidden = true;
      $("video-studio").classList.remove("open");
    }
    hideCardShell();
    sideChatOpen = false;
    $("project-chat-drawer")?.setAttribute("hidden", "");
    syncModeSwitch("chat");
    if (typeof updateProjectChatToggle === "function") updateProjectChatToggle();
    if (typeof syncChatAgentScope === "function" && chatAgents.length) syncChatAgentScope();
    $("view-tag").textContent = "妙笔生影 · 对话开书";
    if ($("task-progress")) $("task-progress").hidden = true;
    renderBooks();
    // 首页恢复独立的对话会话：不能在卡片/书桌/视频之间共用项目的 chat
    await ensureHomeChat();
    syncModeSwitchVisibility();
    setHashQuiet("#/");
  }

  /** 没有项目上下文（书架页 / 未绑定新对话）时隐藏顶栏模式切换，避免出现不可用的「卡片/书桌/视频」 */
  function syncModeSwitchVisibility() {
    const sw = $("mode-switch");
    if (!sw) return;
    const shelf = $("shelf");
    const onShelf = !!(shelf && !shelf.hidden);
    const hasProjectCtx = !!(current?.id || (!onShelf && lastOpenedNovelId));
    sw.hidden = onShelf || !hasProjectCtx;
  }

  /* —— 书架：顶栏入口 → #/shelf —— */
  let shelfFilter = "all";
  let shelfQuery = "";

  function shelfItemMatches(item) {
    const k = formatKey(item.format);
    if (shelfFilter === "short_story" && k !== "short_story") return false;
    if (shelfFilter === "short_drama" && k !== "short_drama") return false;
    if (shelfFilter === "serial" && k !== "serial") return false;
    if (shelfFilter === "video" && !item.video?.has_project) return false;
    const q = shelfQuery.trim().toLowerCase();
    if (!q) return true;
    const hay = [item.title, item.genre, item.topic, formatZh(item.format)]
      .map((x) => String(x || "").toLowerCase())
      .join(" ");
    return hay.includes(q);
  }

  function renderShelf() {
    const grid = $("shelf-grid");
    if (!grid) return;
    const items = novels.filter(shelfItemMatches);
    const nShort = novels.filter((x) => formatKey(x.format) === "short_story").length;
    const nDrama = novels.filter((x) => formatKey(x.format) === "short_drama").length;
    const nSerial = novels.filter((x) => formatKey(x.format) === "serial").length;
    const sub = $("shelf-sub");
    if (sub) {
      sub.textContent = novels.length
        ? `共 ${novels.length} 本 · 长篇 ${nSerial} · 短篇 ${nShort} · 短剧 ${nDrama}${
            items.length !== novels.length ? ` · 当前筛选 ${items.length} 本` : ""
          }`
        : "书架还是空的：回对话聊出想法再创建书。";
    }
    grid.innerHTML =
      items
        .map((item) => {
          const fkey = formatKey(item.format);
          const isAdapted = !!(item.derived_from || (fkey === "short_drama" && item.source_format === "short_story"));
          const adaptedName = item.source_format === "serial" ? "长篇改编" : "短篇改编";
          const adaptedPill = isAdapted ? `<span class="pill pill-adapted">${adaptedName}</span>` : "";
          // 后端声称有 cover，但文件可能未生成或被清理 → 图片加载失败时切换到占位块，
          // 避免书架出现一张裂开的图。
          const blank = `<div class="shelf-card-cover is-blank" aria-hidden="true"${item.video?.cover ? " hidden" : ""}><span>${esc((item.title || "未命名").slice(0, 6))}</span></div>`;
          const coverImg = item.video?.cover
            ? `<img class="shelf-card-cover" src="${coverUrl(item.id, item.video.cover)}" alt="" loading="lazy" onerror="this.hidden=true;if(this.nextElementSibling)this.nextElementSibling.hidden=false" />`
            : "";
          const cover = `${coverImg}${blank}`;
          const committed = Number(item.committed) || 0;
          const written = Number(item.written) || 0;
          const total = Number(item.chapters) || 0;
          const pct = total ? Math.round((Math.max(written, committed) / Math.max(1, total)) * 100) : 0;
          const vstatusMap = {
            new: "未开始",
            done: "已完成",
            draft: "草稿",
            purifying: "提纯中",
            awaiting_setting_confirm: "待冻结设定",
            awaiting_script_review: "待确认剧本",
            awaiting_cast_confirm: "待确认定妆",
            queued: "排队中",
            running_queue: "生成中",
            running: "生成中",
            error: "出错",
          };
          const vstatusRaw = item.video?.status || "已建";
          const vpill = item.video?.has_project
            ? `<span class="pill is-video">视频 ${esc(vstatusMap[vstatusRaw] || vstatusRaw)}</span>`
            : "";
          const task = item.task || {};
          const taskActive = !!task.active || task.status === "paused";
          const taskPill =
            taskActive || Number(task.failed_count) > 0
              ? `<span class="pill shelf-task-pill ${task.status === "error" ? "is-err" : task.status === "paused" ? "is-warn" : "is-run"}" title="${esc(
                  (task.label || "") + (task.current ? " · " + task.current : "") + (task.eta_hours ? " · 预计 " + task.eta_hours + "h" : "")
                )}">${esc(task.label || task.status || "任务")}${
                  task.percent != null ? " " + Number(task.percent) + "%" : ""
                }${Number(task.failed_count) > 0 ? " · 失败 " + task.failed_count : ""}</span>`
              : "";
          return `<article class="shelf-card" data-shelf-id="${esc(item.id)}" tabindex="0" role="button" aria-label="打开《${esc(item.title || "未命名")}》">
            ${cover}
            <div class="shelf-card-body">
              <strong class="shelf-card-title">${esc(item.title || "未命名")}</strong>
              <div class="shelf-card-sub muted">${esc(formatZh(item.format))} · ${esc(item.genre || "未分类")}</div>
              <div class="shelf-card-topic muted">${esc((item.topic || "").slice(0, 60) || "（暂无主题）")}</div>
              <div class="shelf-card-progress" title="${fkey === "short_drama" ? `分集 ${total}` : `已写 ${written}/${total} · 定稿 ${committed}`}">
                <span class="shelf-card-bar"><i style="width:${fkey === "short_drama" ? (written ? 100 : 0) : pct}%"></i></span>
                <span class="shelf-card-progress-text">${fkey === "short_drama" ? `分集 ${total} · 底稿 ${written ? "已填" : "待填"}` : `已写 ${written}/${total} · 定稿 ${committed}`}</span>
              </div>
              <div class="shelf-card-pills">${formatBadgeHtml(item.format)}${adaptedPill}${vpill}${taskPill}</div>
            </div>
            <div class="shelf-card-actions">
              <button type="button" class="primary" data-shelf-open="${esc(item.id)}">${fkey === "short_drama" ? "进入短剧台" : "继续写"}</button>
              <button type="button" class="ghost" data-shelf-chat="${esc(item.id)}" title="打开这部作品的项目对话">对话</button>
              ${
                fkey === "short_story" || fkey === "serial"
                  ? `<button type="button" class="ghost" data-shelf-adapt="${esc(item.id)}">改编为短剧</button>`
                  : `<button type="button" class="ghost" data-shelf-cards="${esc(item.id)}">对话卡片</button>`
              }
            </div>
          </article>`;
        })
        .join("") ||
      `<p class="empty shelf-empty">${
        novels.length ? "没有符合条件的作品，换个筛选或关键词。" : "书架还是空的。回对话聊出想法，点「根据对话创建书」放在这里。"
      }</p>`;

    grid.querySelectorAll("[data-shelf-id]").forEach((card) => {
      const open = () => openNovel(card.dataset.shelfId).catch((e) => status(e.message, "err"));
      card.onclick = (evt) => {
        if (evt.target.closest("button")) return;
        open();
      };
      card.onkeydown = (evt) => {
        if (evt.key === "Enter" || evt.key === " ") {
          evt.preventDefault();
          open();
        }
      };
    });
    grid.querySelectorAll("[data-shelf-open]").forEach((btn) => {
      btn.onclick = () => openNovel(btn.dataset.shelfOpen).catch((e) => status(e.message, "err"));
    });
    grid.querySelectorAll("[data-shelf-chat]").forEach((btn) => {
      btn.onclick = async () => {
        try {
          await openNovel(btn.dataset.shelfChat);
          await openProjectChat(true);
        } catch (e) {
          status(e.message, "err");
        }
      };
    });
    grid.querySelectorAll("[data-shelf-adapt]").forEach((btn) => {
      btn.onclick = async () => {
        try {
          await openNovel(btn.dataset.shelfAdapt);
          openAdaptModal();
        } catch (e) {
          status(e.message, "err");
        }
      };
    });
    grid.querySelectorAll("[data-shelf-cards]").forEach((btn) => {
      btn.onclick = () =>
        openCardMode({ syncHash: true, novelId: btn.dataset.shelfCards }).catch((e) => status(e.message, "err"));
    });
  }

  function showShelf() {
    stopWatchRun();
    stopStream();
    stopCastRefPoll();
    status("");
    hideCardShell();
    current = null;
    lastOpenedNovelId = "";
    lastOpenedNovelFormat = "";
    syncModeSwitch("");
    selectedChapter = null;
    inVideoStudio = false;
    videoState = null;
    $("home").classList.add("hidden");
    $("desk").classList.remove("open");
    if ($("video-studio")) {
      $("video-studio").hidden = true;
      $("video-studio").classList.remove("open");
    }
    if ($("task-progress")) $("task-progress").hidden = true;
    const shelf = $("shelf");
    if (shelf) shelf.removeAttribute("hidden");
    $("view-tag").textContent = "书架";
    renderShelf();
    syncModeSwitchVisibility();
    setHashQuiet("#/shelf");
  }

  function showDesk({ syncHash = true } = {}) {
    // 严格分工：书桌只给 short_story / serial；short_drama 一律重定向到短剧台
    if (current && formatKey(current.meta?.format) === "short_drama") {
      openVideoStudio({ syncHash, page: "draft" }).catch((e) => status(e.message, "err"));
      return;
    }
    stopCastRefPoll();
    status("");
    inVideoStudio = false;
    hideCardShell();
    syncModeSwitch("desk");
    $("home").classList.add("hidden");
    $("shelf")?.setAttribute("hidden", "");
    $("desk").classList.add("open");
    if ($("video-studio")) {
      $("video-studio").hidden = true;
      $("video-studio").classList.remove("open");
    }
    if (typeof updateProjectChatToggle === "function") updateProjectChatToggle();
    $("view-tag").textContent = current.meta.title || "写作中";
    syncBookTitleUI();
    const committed = (current.chapters || []).filter((c) => c.status === "committed").length;
    const fk = formatKey(current.meta.format);
    const badge = $("book-format-badge");
    if (badge) {
      badge.hidden = false;
      badge.className = `format-badge format-${fk}`;
      badge.textContent = formatZh(fk);
      badge.title = `项目类型：${formatZh(fk)}（${fk}）`;
    }
    $("book-meta").textContent = `${formatZh(fk)} · ${current.meta.genre} · 定稿 ${committed}/${(current.chapters || []).length}`;
    if ($("desk")) $("desk").dataset.format = fk;
    if ($("chapter-panel-title")) $("chapter-panel-title").textContent = "章节";
    document.querySelectorAll(".write-prefs-block").forEach((el) => {
      el.hidden = false;
    });
    renderBookCover();
    renderVideoEntry();
    renderChapters();
    renderToolbar();
    renderPanel();
    renderContext();
    renderProgress(current.run);
    maybeWatchRun();
    syncModeSwitchVisibility();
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

  function formatKey(fmt) {
    const f = String(fmt || "").toLowerCase();
    if (f === "short_drama" || f === "短剧") return "short_drama";
    if (f === "short_story" || f === "short" || f === "短篇" || f === "短故事") return "short_story";
    return "serial";
  }

  function isVideoFormat(fmt) {
    return formatKey(fmt) === "short_drama";
  }

  function formatZh(fmt) {
    const k = formatKey(fmt);
    if (k === "short_drama") return "短剧";
    if (k === "short_story") return "短篇";
    return "长篇";
  }

  function formatBadgeHtml(fmt) {
    const k = formatKey(fmt);
    return `<span class="format-badge format-${k}">${formatZh(k)}</span>`;
  }

  let adaptSourceNovelId = null;

  function openAdaptModal() {
    if (!current) return;
    const fk = formatKey(current.meta?.format);
    if (fk === "short_drama") {
      openVideoStudio().catch((e) => status(e.message, "err"));
      return;
    }
    adaptSourceNovelId = current.id;
    const title = current.meta?.title || "未命名";
    const isShort = fk === "short_story";
    $("adapt-drama-title").textContent = isShort ? "将短篇改编为短剧" : "将长篇改编为短剧";
    $("adapt-drama-desc").innerHTML = isShort
      ? `将把《${esc(title)}》显式改编为新的短剧项目（derived_project_type=short_drama，来源标记为「短篇改编」）。原短篇保留不覆盖；改编先走 集解析 → 逐场剧本扩写并人工确认 → 定妆/场景 → 切片对镜。`
      : `《${esc(title)}》是长篇（serial），不直接进入视频流水线。将新建短剧改编项目（derived_project_type=short_drama，来源标记为「长篇改编」），原长篇完整保留；改编先走 集解析 → 逐场剧本扩写并人工确认 → 定妆/场景 → 切片对镜。`;
    const chapN = (current.chapters || []).length;
    const defEp = Math.max(1, Math.min(60, chapN >= 2 ? chapN : 4));
    $("adapt-ep-count").value = String(defEp);
    $("adapt-ep-sec").value = "120";
    const err = $("adapt-drama-err");
    if (err) { err.hidden = true; err.textContent = ""; }
    openDeskModal("adapt-drama");
    const btn = $("adapt-confirm");
    if (btn) {
      btn.disabled = false;
      btn.textContent = "确认改编为短剧 →";
      btn.onclick = async () => {
        const srcId = adaptSourceNovelId || current?.id;
        if (!srcId) return;
        const epCount = Math.max(1, Math.min(200, Number($("adapt-ep-count").value) || 0));
        const epSec = Math.max(30, Math.min(600, Number($("adapt-ep-sec").value) || 0));
        if (!epCount || !epSec) {
          if (err) { err.hidden = false; err.textContent = "请填写有效的集数与每集时长（30–600 秒）。"; }
          return;
        }
        btn.disabled = true;
        btn.textContent = "正在创建改编短剧项目…";
        try {
          const data = await api(`/api/novels/${srcId}/video/adapt-drama`, {
            method: "POST",
            body: JSON.stringify({ episode_count: epCount, episode_sec: epSec }),
          });
          closeDeskModals();
          await refreshBooks();
          const newId = data.novel?.id;
          if (newId) {
            // openNovel 对 short_drama 自动分流到短剧台；改编项目下一步从集解析开始
            await openNovel(newId, { page: "episode_parse" });
            status(`已创建改编短剧项目（derived_project_type=short_drama，来源：${data.project?.source_label || "改编"}）· 原作品保留，已进入短剧台`, "ok");
          }
        } catch (e2) {
          if (err) { err.hidden = false; err.textContent = e2.message || "改编失败"; }
          status(e2.message || "改编失败", "err");
        } finally {
          btn.disabled = false;
          btn.textContent = "确认改编为短剧 →";
        }
      };
    }
  }

  function renderVideoEntry() {
    const row = $("video-entry-row");
    if (!row || !current) return;
    const fk = formatKey(current.meta?.format);
    if (fk === "short_drama") {
      const has = !!(current.meta?.video?.has_project);
      row.innerHTML = `<button type="button" class="primary" id="open-video">${has ? "进入视频流水线" : "进入视频流水线"}</button>
        <span class="muted" style="font-size:12px">短剧原生直达：提纯→集解析→逐场剧本→定妆→切片→合成</span>`;
      const btn = $("open-video");
      if (btn) btn.onclick = () => openVideoStudio().catch((e) => status(e.message, "err"));
      return;
    }
    if (fk === "short_story") {
      row.innerHTML = `<button type="button" class="primary" id="open-video">将短篇改编为短剧</button>
        <span class="muted" style="font-size:12px">原短篇保留；新建 derived_project_type=short_drama 改编项目，先集解析/逐场剧本再切片</span>`;
      const btn = $("open-video");
      if (btn) btn.onclick = () => openAdaptModal();
      return;
    }
    row.innerHTML = `<button type="button" class="ghost" id="open-video">改编为短剧</button>
      <span class="muted" style="font-size:12px">长篇不直接显示视频入口；如需视频走「改编为短剧」（保留原长篇）</span>`;
    const btn = $("open-video");
    if (btn) btn.onclick = () => openAdaptModal();
  }

  async function openVideoStudio({ syncHash = true, page = null, ep = null } = {}) {
    if (!current) return;
    if (formatKey(current.meta?.format) !== "short_drama") {
      // 视频入口闸门：short_story / serial 不能原生直达，必须显式改编为 short_drama
      if ($("video-studio")) {
        $("video-studio").hidden = true;
        $("video-studio").classList.remove("open");
      }
      inVideoStudio = false;
      if (current?.id) setHashQuiet(`#/book/${current.id}`, { replace: true });
      showDesk({ syncHash: false });
      status("短篇/长篇不直接进入视频流水线：请先确认「改编为短剧」（原作品保留，新建 short_drama 改编项目）。");
      openAdaptModal();
      return;
    }
    if (page) {
      videoStudioView = page === "library" ? "assets" : page;
      if (videoStudioView === "detail") {
        videoSelectedEp = ep != null ? Number(ep) : videoSelectedEp;
      } else if (page) {
        videoSelectedEp = null;
        videoSelectedClipId = null;
      }
    }
    if (!["draft", "analyze", "purify", "cast", "scenes", "assets", "episode_parse", "scripts", "episodes", "images", "audience", "export", "detail"].includes(videoStudioView)) {
      videoStudioView = "draft";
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
    hideCardShell();
    syncModeSwitch("video");
    $("home").classList.add("hidden");
    $("shelf")?.setAttribute("hidden", "");
    $("desk").classList.remove("open");
    syncModeSwitchVisibility();
    $("video-studio").hidden = false;
    $("video-studio").classList.add("open");
    $("view-tag").textContent = "视频工作室";
    $("video-title").textContent = current.meta.title || "未命名";
    const backBtn = $("video-back");
    if (backBtn) {
      backBtn.textContent = formatKey(current.meta?.format) === "short_drama" ? "← 返回书架" : "← 回书桌";
    }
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
      videoStudioView === "draft" ||
      videoStudioView === "analyze" ||
      videoStudioView === "purify" ||
      videoStudioView === "cast" ||
      videoStudioView === "scenes" ||
      videoStudioView === "assets" ||
      videoStudioView === "episode_parse" ||
      videoStudioView === "scripts" ||
      videoStudioView === "episodes" ||
      videoStudioView === "images" ||
      videoStudioView === "audience" ||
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
        desk.textContent =
          formatKey(current?.meta?.format) === "short_drama" ? "← 返回书架" : "← 回书桌";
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
    // 素材库在内部复用 scenes 视图，顶栏按钮 data-vpage 是 assets，需要做别名映射
    // 否则点进素材库后顶栏不会高亮当前页。
    const active =
      videoStudioView === "detail"
        ? "episodes"
        : videoStudioView === "scenes" || videoStudioView === "library"
          ? "assets"
          : videoStudioView;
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
    let next = page || "analyze";
    if (next === "assets" || next === "library") next = "scenes";
    // 四模块门禁：未完成上一步不能进下一步页
    const wf = videoState?.workflow || videoState?.project?.workflow || {};
    const completed = { ...(wf.completed || {}) };
    const order = wf.order || ["analyze_novel", "purify", "episode_parse", "cast_characters", "scene_refs", "analyze_episodes", "generate_images"];
    const pageNeed = {
      draft: null,
      analyze: null,
      purify: "analyze_novel",
      cast: "setting_pack",
      scenes: "cast_characters",
      episode_parse: "purify",
      scripts: "episode_parse",
      episodes: "episode_parse",
      images: "analyze_episodes",
      // 切片详情就是「切片对镜」的工作台，不能反过来要求 analyze_episodes 已完成，
      // 否则集列表永远点不进去（0 片时死锁）。进入门槛与模块三一致：场景入库完成即可。
      detail: "scene_refs",
      export: "analyze_episodes",
      audience: null,
    };
    const need = pageNeed[next];
    if (need) {
      const idx = order.indexOf(need);
      // setting_pack 是「集解析后的冻结闸门」，不在阶段顺序 order 里，必须单独判 freezes，
      // 否则静态顶栏点「定妆」会在未冻结设定时被放进去（进去后所有按钮又被后端拒绝）。
      const blocked =
        need === "setting_pack"
          ? !((wf.freezes || {}).setting_pack)
          : idx >= 0 && order.slice(0, idx + 1).some((s) => !completed[s]);
      // also infer from artifacts when completed flags stale
      const inferredOk = (() => {
        if (need === "analyze_novel") return !!(videoState?.project?.novel_analysis?.done || videoState?.project?.novel_analysis?.characters?.length);
        if (need === "purify") return !!(videoState?.project?.episode_count_locked || videoState?.project?.episode_plan?.user_locked || (videoState?.project?.reviews?.script?.pass && videoState?.project?.duration?.confirmed));
        if (need === "cast_characters") {
          const chars = videoState?.project?.locks?.characters || [];
          return chars.length && chars.every((c) => (c.ref_images || []).length);
        }
        if (need === "scene_refs") return !!(videoState?.project?.bg_library && Object.keys(videoState.project.bg_library).length);
        if (need === "episode_parse") return !!(videoState?.project?.episode_outline?.done) || !!completed.analyze_episodes;
        if (need === "setting_pack") return !!(wf.freezes?.setting_pack);
        if (need === "analyze_episodes") return !!completed.analyze_episodes;
        return true;
      })();
      if (blocked && !inferredOk && !completed[need]) {
        if (need === "setting_pack") {
          status("请先在集解析页点「🔒 冻结设定，进入定妆」", "err");
          // 直接退回集解析页，避免停在打不开的定妆页
          next = "episode_parse";
        } else {
          const labels = { analyze_novel: "分析小说", purify: "提纯", episode_parse: "集解析", cast_characters: "人物入库", scene_refs: "场景入库", analyze_episodes: "切片对镜", generate_images: "生成合成" };
          status(`请先完成「${labels[need] || need}」再进入此步`, "err");
          return;
        }
      }
    }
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
    syncVideoHash({ push });
    // 先改内部页再改 hash 时，hashchange 会认为已经在目标页而直接返回。
    // 这里必须自己重绘，否则地址变了、画面还停在原页，看起来像点击没反应。
    renderVideoStudio();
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

  function videoPageHeader() {
    // 顶栏 #video-top-nav 已提供全部页面切换，面板内不再重复「← 返回 / 标题」子头
    return "";
  }

  function videoPageTabs(active) {
    return `<nav class="video-page-tabs" aria-label="本页分页">
      ${VIDEO_PAGES.map(
        ([id, label]) =>
          `<button type="button" class="${id === active ? "primary is-on" : "ghost"}" data-vpage="${id}">${label}</button>`
      ).join("")}
    </nav>`;
  }


  /** 视频进度面板 HTML（renderVideoStudio 与 H3 进度轮询共用） */
  function videoProgressHtml(proj, prog, epSuggest, clipTotal) {
    prog = prog || {};
    proj = proj || {};
    const hbView = proj.h3_batch || {};
    const total = Number(prog.clips_total || clipTotal || 0) || 0;
    const epN = epSuggest != null ? epSuggest : Number(proj.episode_count_target || (proj.episodes || []).length || 0) || 0;
    return `状态 <strong>${esc(hbView.active ? "H3 本地渲染中" : proj.status || "")}</strong><br/>
         集 ${esc(epN)} · 片 ${esc(hbView.active ? hbView.finished || prog.clips_done || 0 : prog.clips_done || 0)}/${esc(total)}<br/>
         ${hbView.active ? esc(hbView.message || "") : `队列剩余 ${esc(prog.queue_remaining ?? "—")} · 游标 ${esc(prog.queue_cursor ?? 0)}`}
         ${hbView.active ? "" : prog.current ? `<br/>当前：集${esc(prog.current.ep)} 片${esc(prog.current.clip)} · ${esc(prog.current.step)}` : ""}
         ${prog.error && !hbView.active ? `<br/><span class="err">${esc(prog.error)}</span>` : ""}`;
  }

  /** Sync #task-progress-video strip from project progress (queue / error / idle). */
  const VIDEO_TASK_COLLAPSED_KEY = "mb-video-task-collapsed";
  function syncVideoTaskBar(prog, proj, queueBusy, extra = {}) {
    const bar = $("task-progress-video");
    if (!bar) return;
    prog = prog || {};
    const st = (proj && proj.status) || prog.status || "";
    // 本地 H3 常驻批量（scripts/sync_ep1_h3_status.py 每 20 秒刷进 project.h3_batch）
    const hb = (proj && proj.h3_batch) || {};
    const hbActive = !!hb.active;
    const hbTotal = Number(hb.total || prog.clips_total || 0) || 0;
    const done = hbActive ? Number(hb.finished || 0) || 0 : Number(prog.clips_done || prog.clips_filmed || 0) || 0;
    const total = hbActive ? hbTotal : Number(prog.clips_total || 0) || 0;
    const left = Number(prog.queue_remaining || 0) || 0;
    const qPct = Number(prog.queue_pct);
    const run = (current && current.run) || {};
    const runBusy = !!(extra.forceBusy || (run.job_alive && ["running", "purifying"].includes(run.status || st)));
    const purifying = st === "purifying" || run.step === "director" || extra.phase === "director";
    const busy =
      hbActive || !!queueBusy || ["queued", "running_queue", "purifying"].includes(st) || runBusy || purifying && run.job_alive;
    const err = !!(
      (hbActive ? hb.error : prog.error || st === "error" || run.status === "error") || extra.error
    );
    const hbPct = Number.isFinite(Number(hb.percent)) ? Number(hb.percent) : null;
    const pct = hbActive && hbPct != null
      ? Math.min(100, Math.max(0, Math.round(hbPct)))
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
    if (title) {
      title.textContent = err
        ? "视频任务 · 出错"
        : hbActive
          ? "H3 本地渲染中"
          : purifying || extra.phase === "director"
            ? "导演提纯进行中"
            : busy
              ? "视频队列进行中"
              : "视频队列";
    }
    if (pctEl) {
      pctEl.textContent = hbActive && hbTotal > 0
        ? `${pct}% · ${done}/${total}`
        : total > 0 ? `${pct}% · ${done}/${total}` : busy ? "进行中" : err ? "错误" : "—";
    }
    if (fill) fill.style.width = `${pct}%`;
    if (meta) {
      const cur = prog.current
        ? `当前：集${prog.current.ep} 片${prog.current.clip} · ${prog.current.step}`
        : "";
      const metaParts =
        hbActive
          ? [extra.message || "", hb.message || "", run.message || ""]
          : [
              extra.message || "",
              prog.error || run.error || "",
              run.message || "",
              cur,
              left ? `队列剩余 ${left}` : "",
              st ? `状态 ${st}` : "",
            ];
      meta.textContent = [...new Set(metaParts.filter(Boolean))].join(" · ") || "待命";
    }
    // 右侧：剩余条目（H3 批量运行时显示待渲染镜头；否则显示 app 队列）
    const qN = $("video-task-queue-n");
    const qList = $("video-task-queue-list");
    if (qN || qList) {
      const queue = Array.isArray(proj?.queue) ? proj.queue : [];
      const cursor = Math.max(0, Number(prog.queue_cursor || proj?.queue_cursor || 0) || 0);
      const rest = queue.slice(cursor);
      if (hbActive) {
        const pending = Array.isArray(hb.pending) ? hb.pending : [];
        const curClip = (hb.current && hb.current.clip) || "";
        if (qN) qN.textContent = String(hb.remaining != null ? hb.remaining : pending.length);
        if (qList) {
          const maxShow = 40;
          const rows = pending.slice(0, maxShow).map((cid, i) => {
            const isCur = cid === curClip || (i === 0 && curClip);
            const on = i === 0 ? " is-on" : "";
            const label = isCur && curClip ? `当前 · ${hb.current.n ? hb.current.n + " " : ""}${cid}` : cid;
            return `<li class="video-task-qitem${on}"><span class="vq-i">${i + 1}</span><span class="vq-body">集1 · ${esc(
              label
            )} · ${esc(hb.stage === "decode" ? "解码" : hb.stage === "encode" ? "编码" : "去噪")}</span></li>`;
          });
          const more = Number(hb.pending_more || 0);
          if (more > 0) rows.push(`<li class="video-task-qitem muted">…还有 ${more} 镜待渲染</li>`);
          qList.innerHTML = rows.length ? rows.join("") : `<li class="video-task-qitem muted">渲染中…</li>`;
        }
      } else {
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
    // 右上角「收起/展开」按钮：位于视频工作区卡片最顶部；收起后只留任务标题+百分比一条，露出下方功能区
    const collapseBtn = $("video-task-collapse");
    if (collapseBtn) {
      if (!collapseBtn.dataset.inited) {
        collapseBtn.dataset.inited = "1";
        collapseBtn.onclick = () => {
          const next = !bar.classList.contains("is-collapsed");
          try {
            localStorage.setItem(VIDEO_TASK_COLLAPSED_KEY, next ? "1" : "0");
          } catch (_) {}
          applyVideoTaskCollapsed(next);
        };
      }
      collapseBtn.hidden = !show;
    }
    applyVideoTaskCollapsed();
  }

  function applyVideoTaskCollapsed(force) {
    const bar = $("task-progress-video");
    const btn = $("video-task-collapse");
    if (!bar) return;
    let collapsed;
    if (force != null) collapsed = !!force;
    else {
      try {
        collapsed = localStorage.getItem(VIDEO_TASK_COLLAPSED_KEY) === "1";
      } catch (_) {
        collapsed = false;
      }
    }
    bar.classList.toggle("is-collapsed", collapsed);
    if (btn) {
      btn.setAttribute("aria-expanded", collapsed ? "false" : "true");
      btn.textContent = collapsed ? "▾ 展开任务" : "▴ 收起任务";
      btn.title = collapsed ? "展开视频任务卡片" : "收起视频任务卡片，露出下方功能区";
    }
  }

  function splitScriptNames(raw) {
    return String(raw || "")
      .split(/[，,、;；\/\n]+/)
      .map((x) => x.trim())
      .filter(Boolean);
  }

  function collectEpisodeScriptFromPanel(panel, ep) {
    const editor = panel.querySelector(".script-editor");
    if (!editor) return null;
    const scenes = [...editor.querySelectorAll("[data-ss-scene]")].map((scEl) => {
      const sf = (k) => scEl.querySelector(`[data-ss-scene-field="${k}"]`)?.value ?? "";
      const shots = [...scEl.querySelectorAll("[data-ss-shot]")].map((shEl) => {
        const val = (k) => shEl.querySelector(`[data-ss-field="${k}"]`)?.value ?? "";
        const speakers = splitScriptNames(val("speakers"));
        const listeners = splitScriptNames(val("listeners"));
        const castRaw = splitScriptNames(val("cast"));
        const cast = castRaw.length ? castRaw : [...new Set([...speakers, ...listeners])];
        const lipBox = shEl.querySelector('[data-ss-field="needs_lipsync"]');
        const needsLip = !!(lipBox && lipBox.checked);
        const lipRaw = String(val("lipsync_target") || "").trim();
        const contVal = (k) => shEl.querySelector(`[data-ss-cont="${k}"]`)?.value ?? "";
        return {
          shot_id: String(shEl.dataset.shotId || val("shot_id") || "").trim(),
          dialogue: String(val("dialogue") || "").trim(),
          visual: String(val("visual") || "").trim(),
          target_sec:
            Number(val("target_sec")) ||
            (["action_walk_no_dialogue", "action_turn_no_dialogue", "action_stand_sit_no_dialogue"].includes(
              String(val("performance_type") || "")
            )
              ? 3
              : 6),
          performance_type: String(val("performance_type") || "dialogue"),
          needs_lipsync: needsLip,
          lipsync_target: needsLip ? lipRaw || speakers[0] || null : null,
          speakers,
          listeners,
          cast,
          emotion: String(val("emotion_state") || "").trim(),
          ambient_sfx: String(val("ambient_sfx") || "").trim(),
          composition_layout: String(val("composition_layout") || "").trim(),
          start_pose_en: String(val("start_pose_en") || "").trim(),
          end_pose_en: String(val("end_pose_en") || "").trim(),
          body_motion_en: String(val("body_motion_en") || "").trim(),
          camera_motion_en: String(val("camera_motion_en") || "").trim(),
          scene_need: String(val("scene_need") || "").trim(),
          shot_size: String(val("shot_size") || "").trim(),
          dialogue_mode: String(val("dialogue_mode") || "").trim(),
          audio_policy: String(val("audio_policy") || "").trim(),
          voiceover_text: String(val("voiceover_text") || "").trim(),
          walk_stage: String(shEl.dataset.walkStage || "").trim(),
          walk_progression_split: shEl.dataset.walkSplit === "1",
          continuity: {
            screen_direction: String(contVal("screen_direction") || "").trim(),
            from_shot: String(contVal("from_shot") || "").trim(),
            to_shot: String(contVal("to_shot") || "").trim(),
            position_match: String(contVal("position_match") || "").trim(),
          },
        };
      });
      return {
        title: String(sf("title") || "").trim(),
        location: String(sf("location") || "").trim(),
        time_of_day: String(sf("time_of_day") || "").trim(),
        emotion: String(sf("emotion") || "").trim(),
        ambient_sfx: String(sf("ambient_sfx") || "").trim(),
        composition_layout: String(sf("composition_layout") || "").trim(),
        summary: String(sf("summary") || "").trim(),
        shots,
      };
    });
    return { episode: Number(ep), scenes };
  }

  function bindEpisodeScriptHandlers(panel) {
    panel.querySelectorAll("[data-ss-ep]").forEach((btn) => {
      btn.onclick = () => {
        videoScriptEp = Number(btn.dataset.ssEp) || 1;
        renderVideoStudio();
      };
    });
    panel.querySelectorAll("[data-ss-generate]").forEach((btn) => {
      btn.onclick = async () => {
        const ep = Number(btn.dataset.ssGenerate) || 1;
        const force = btn.dataset.ssForce === "1";
        const oldText = btn.textContent;
        btn.disabled = true;
        btn.textContent = "生成中（逐场编剧）…";
        try {
          setBusy(true);
          await api(`/api/novels/${current.id}/video/episode-script/generate`, {
            method: "POST",
            body: JSON.stringify({ ep, force }),
          });
          videoScriptEp = ep;
          videoStudioView = "scripts";
          status(`第 ${ep} 集逐场剧本已生成 · 请检查后点「保存并人工确认」再切片`, "ok");
          await refreshVideo();
        } catch (e) {
          status(e.message, "err");
        } finally {
          setBusy(false);
          btn.disabled = false;
          btn.textContent = oldText;
        }
      };
    });
    panel.querySelectorAll("[data-ss-save]").forEach((btn) => {
      btn.onclick = async () => {
        const ep = Number(btn.dataset.ssSave) || 1;
        const accepted = btn.dataset.ssAccepted === "1";
        const script = collectEpisodeScriptFromPanel(panel, ep);
        if (!script || !script.scenes.length) {
          status("逐场剧本为空：请先生成逐场剧本", "err");
          return;
        }
        const oldText = btn.textContent;
        btn.disabled = true;
        btn.textContent = "保存中…";
        try {
          setBusy(true);
          await api(`/api/novels/${current.id}/video/episode-script/confirm`, {
            method: "POST",
            body: JSON.stringify({ ep, accepted, script }),
          });
          videoScriptEp = ep;
          videoStudioView = "scripts";
          status(accepted ? `第 ${ep} 集逐场剧本已人工确认，可切片对镜` : `第 ${ep} 集逐场剧本已保存为草稿（待确认）`, "ok");
          await refreshVideo();
        } catch (e) {
          status(e.message, "err");
        } finally {
          setBusy(false);
          btn.disabled = false;
          btn.textContent = oldText;
        }
      };
    });
    panel.querySelectorAll("[data-ss-draft-save]").forEach((btn) => {
      btn.onclick = async () => {
        const wrap = btn.closest("[data-ss-draft-scene]");
        if (!wrap) return;
        const ep = Number(videoScriptEp) || 1;
        const scNo = Number(wrap.dataset.ssDraftScene) || 0;
        const fields = {};
        wrap.querySelectorAll("[data-ss-draft-field]").forEach((el) => {
          fields[el.dataset.ssDraftField] = el.value;
        });
        const oldText = btn.textContent;
        btn.disabled = true;
        btn.textContent = "保存中…";
        try {
          setBusy(true);
          await api(`/api/novels/${current.id}/cards/action`, {
            method: "POST",
            body: JSON.stringify({ action: "edit_scene", payload: { episode: ep, scene_no: scNo, fields } }),
          });
          videoScriptEp = ep;
          videoStudioView = "scripts";
          status(`第 ${ep} 集第 ${scNo} 场已写回同一 project.json（分集底稿/卡片模式/逐场剧本同步）`, "ok");
          await refreshVideo();
        } catch (e) {
          status(e.message, "err");
        } finally {
          setBusy(false);
          btn.disabled = false;
          btn.textContent = oldText;
        }
      };
    });
  }

  // 「✨ 生成本集剧本并切片」在集列表页与详情页都会出现，统一在这里绑定，
  // 否则集列表页的按钮没有 click handler，点下去毫无反应。
  function bindEpisodeScriptSliceHandlers(panel) {
    panel.querySelectorAll("[data-gen-script-ep]").forEach((btn) => {
      if (btn.dataset.sliceBound === "1") return;
      btn.dataset.sliceBound = "1";
      btn.onclick = async () => {
        const ep = Number(btn.dataset.genScriptEp);
        const card = btn.closest("[data-ep-card]");
        const label = btn.innerHTML;
        const isDrama = formatKey(current?.meta?.format) === "short_drama";
        const scripts = (videoState?.project?.episode_scripts || []).filter((x) => x && typeof x === "object");
        const cur = scripts.find((x) => Number(x.episode) === ep);
        const epConfirmed = !!(cur && Array.isArray(cur.scenes) && cur.scenes.length && cur.confirmed);
        btn.disabled = true;
        btn.innerHTML = "生成中…";
        card?.classList.add("is-casting");
        try {
          setBusy(true);
          connectStream(current.id, { reset: true });
          if (isDrama && !epConfirmed) {
            // 短剧必须先有已人工确认的逐场剧本，再切片对镜；
            // 列表页这个按钮在没有逐场剧本（或旧草稿明显不全）时负责先生成逐场剧本，再引导到确认页。
            const scList = Array.isArray(cur?.scenes) ? cur.scenes : [];
            // 已有逐场剧本就直接送去人工确认，不要因为模型写得比目标时长短就反复重抽；
            // 只有完全没有剧本时才调用模型生成。
            const needGen = scList.length === 0;
            let genScript = cur;
            if (needGen) {
              status(`第 ${ep} 集：正在生成完整逐场剧本（台本/动作/站位/环境音）…`, "ok");
              const res = await api(`/api/novels/${current.id}/video/episode-script/generate`, {
                method: "POST",
                body: JSON.stringify({ ep, force: false, note: "" }),
              });
              genScript = res?.script || genScript;
            }
            videoScriptEp = ep;
            videoStudioView = "scripts";
            const scNow = Array.isArray(genScript?.scenes) ? genScript.scenes : [];
            const nShots = scNow.reduce((n, sc) => n + (Array.isArray(sc?.shots) ? sc.shots.length : 0), 0);
            const dSec = Number(genScript?.duration_sec || 0);
            const detail = nShots ? `（${nShots} 镜${dSec ? ` / 约 ${Math.round(dSec)} 秒` : ""}）` : "";
            status(`第 ${ep} 集逐场剧本已生成${detail}，请在「逐场剧本」里检查后点「保存并人工确认」，确认后再切片对镜`, "ok");
            await refreshVideo();
            return;
          }
          status(`第 ${ep} 集：读原文 → 导演扩写台词动作 → 切片…（约 1–2 分钟）`, "ok");
          const res = await api(`/api/novels/${current.id}/video/episode/script`, {
            method: "POST",
            body: JSON.stringify({ ep, note: "" }),
          });
          const n = Number(res.clip_count || 0);
          videoStudioView = "detail";
          videoSelectedEp = ep;
          videoSelectedClipId = null;
          status(n ? `第 ${ep} 集已切出 ${n} 片` : `第 ${ep} 集剧本已生成，但还没切片`, n ? "ok" : "err");
          await refreshVideo();
        } catch (err) {
          status(err.message || "本集剧本生成失败", "err");
        } finally {
          btn.disabled = false;
          btn.innerHTML = label;
          card?.classList.remove("is-casting");
          setBusy(false);
        }
      };
    });
  }

  function videoSourceInfo(proj) {
    const srcLabel = String(proj?.source_label || videoState?.source_label || "").trim();
    const sourceId = String(
      proj?.source_novel_id || current?.meta?.adapted_from || videoState?.source_novel_id || ""
    ).trim();
    const sourceTitle = String(
      proj?.source_novel_title || current?.meta?.source_novel_title || ""
    );
    const sourceFormat = String(proj?.source_format || current?.meta?.source_format || "").trim();
    let label = srcLabel;
    if (!label) {
      if (sourceId) label = sourceFormat === "serial" ? "长篇改编" : "短篇改编";
      else label = "原生短剧";
    }
    const adapted = /改编/.test(label) || !!sourceId;
    return { label, adapted, sourceId, sourceTitle, sourceFormat };
  }

  function syncVideoSourceBadge(proj) {
    const info = videoSourceInfo(proj);
    const top = $("video-source-top");
    if (top) top.hidden = false;
    const badge = $("video-source-badge");
    if (badge) {
      badge.className = `format-badge ${info.adapted ? "format-adapted" : "format-short_drama"}`;
      badge.textContent = info.adapted ? info.label : "原生短剧";
      badge.title = info.adapted ? `来源：${info.label}` : "来源：原生短剧（短剧编剧底稿直达）";
    }
    const note = $("video-source-note");
    if (note) {
      note.innerHTML = info.adapted
        ? `来源：${esc(info.label)} · 原《${esc(info.sourceTitle || "原作品")}》保留不覆盖 · 改编先走集解析 → 逐场剧本 → 切片`
        : "来源：原生短剧 · short_drama 原生直达（提纯→集解析→逐场剧本确认→定妆→切片→合成）";
    }
    const side = $("video-source-side");
    if (side) {
      side.innerHTML = `<span class="format-badge format-short_drama">短剧</span> <span class="format-badge ${info.adapted ? "format-adapted" : "format-short_drama"}">${esc(info.adapted ? info.label : "原生短剧")}</span>`;
    }
  }

  // ── 200人观众模拟 + 审查后改写面板（短剧台 / 书桌共用；文本旁路）──────────

  function audFmtRate(run) {
    if (!run) return "—";
    if (run.continue_watch_rate != null && !Number.isNaN(Number(run.continue_watch_rate))) {
      return `${Number(run.continue_watch_rate).toFixed(1)}%`;
    }
    const r = Number(run.continue_rate);
    if (Number.isNaN(r)) return "—";
    return `${Math.round((r <= 1 ? r * 100 : r))}%`;
  }

  function audFmtScore(v, digits = 1) {
    const n = Number(v);
    return Number.isFinite(n) ? n.toFixed(digits) : "—";
  }

  function audVerdictClass(v) {
    if (v === "爆款") return "is-hit";
    if (v === "回炉") return "is-rework";
    return "is-mediocre";
  }

  function audParseChapters(input) {
    const out = [];
    String(input || "")
      .split(/[,，\s]+/)
      .map((x) => x.trim())
      .filter(Boolean)
      .forEach((tok) => {
        const m = tok.match(/^(\d+)\s*[-~～]\s*(\d+)$/);
        if (m) {
          const a = Number(m[1]);
          const b = Number(m[2]);
          const lo = Math.min(a, b);
          const hi = Math.max(a, b);
          for (let i = lo; i <= hi && i - lo < 200; i += 1) out.push(i);
        } else {
          const n = Number(tok);
          if (Number.isInteger(n) && n > 0) out.push(n);
        }
      });
    return Array.from(new Set(out)).sort((a, b) => a - b);
  }

  function audEnsureForm(st) {
    const nid = current?.id || "";
    if (!audienceForm || audienceForm.novelId !== nid) {
      audienceForm = {
        novelId: nid,
        targetId: "",
        mode: "",
        instruction: "",
        ep: "",
        chapters: "",
        groups: "",
        leaderOnly: false,
        sampleN: 40,
        gateNote: "",
        applyNote: "",
      };
    }
    const eps = st?.scope_options?.episodes || [];
    if (!audienceForm.ep && eps.length) audienceForm.ep = String(eps[0].episode || "");
    if (!audienceForm.sampleN) audienceForm.sampleN = 40;
  }

  function audDiffHtml(diff) {
    const d = diff || {};
    const changes = Array.isArray(d.changes) ? d.changes : [];
    if (!changes.length && !d.text) return `<p class="muted">无文本 diff（可能是结构/字段级改写）。</p>`;
    const rows = changes
      .slice(0, 60)
      .map(
        (c) => `<div class="aud-diff-row">
          <div class="aud-diff-path">${esc(c.path || "")}</div>
          <div class="aud-diff-cols">
            <div class="aud-diff-before"><span class="aud-diff-tag">改前</span><pre>${esc(String(c.before ?? ""))}</pre></div>
            <div class="aud-diff-after"><span class="aud-diff-tag">改后</span><pre>${esc(String(c.after ?? ""))}</pre></div>
          </div>
        </div>`
      )
      .join("");
    const text = d.text ? `<details class="aud-diff-text"><summary>查看完整文本 diff</summary><pre>${esc(d.text)}</pre></details>` : "";
    return `${rows}${text}`;
  }

  function audienceInnerHtml(st) {
    const fmt = st.project_type || "";
    const isDrama = fmt === "short_drama";
    const run = st.latest_run || {};
    const gate = st.gate || {};
    const job = st.job || {};
    const running = !!job.running;
    const busyMsg = st.video_busy || "";
    const opts = st.scope_options || {};
    const episodes = opts.episodes || [];
    const targets = run.targets || [];
    const profiles = st.profiles || {};
    const stale = st.stale_summary || {};
    const pending = st.pending_proposal || {};
    const versions = st.versions || [];
    const lastRecheck = st.last_recheck || {};
    const form = audienceForm;
    const activeTarget = run.priority_targets || [];
    const jobPct = Math.max(0, Math.min(100, Number(job.progress?.percent || 0)));
    const isFmt = (fmtLabel) => `<span class="format-badge format-${esc(fmt)}">${esc(fmtLabel)}</span>`;
    const fmtLabel = isDrama ? "短剧 short_drama" : fmt === "serial" ? "长篇 serial" : "短篇 short_story";
    const unitLabel = isDrama ? "集 / 场 / 场景 / 镜头" : "章 / 大纲";

    let html = "";
    html += `<div class="aud-head">
      <div class="aud-head-main">
        <div class="aud-title">200人观众市场校验 <span class="muted">· 1 总控 → 10 组长 → 200 观众（每组20人）</span></div>
        <div class="aud-sub">${isFmt(fmtLabel)} · 审查粒度：${esc(unitLabel)} · 文本旁路（CPU/本地文本模型，不占 H3/Flux 显存）</div>
      </div>
      <div class="aud-head-stats">
        <span class="aud-stat">画像 <strong>${esc(profiles.count ?? 0)}</strong> 人</span>
        <span class="aud-stat">Seed <strong>${esc(profiles.seed ?? 20261217)}</strong></span>
        <span class="aud-stat">可复用 JSON <code>${esc(relDisplayPath(profiles.path || st.profiles_file || ""))}</code></span>
      </div>
    </div>`;

    if (busyMsg) {
      html += `<div class="aud-alert is-warn"><strong>⏸ 与视频任务错峰</strong><span>${esc(busyMsg)}</span></div>`;
    }
    if (audiencePendingMsg) {
      html += `<div class="aud-alert is-run">
        <div class="aud-job-head"><strong>⏳ 正在生成改写建议…</strong><span>本地文本模型生成中（文本旁路，不占视频显存）</span></div>
        <div class="aud-progress"><i class="aud-progress-indet"></i></div>
        <div class="aud-job-msg">${esc(audiencePendingMsg)}</div>
      </div>`;
    }
    if (job && (job.running || job.message || job.error)) {
      const cls = job.error ? "is-err" : job.running ? "is-run" : "is-ok";
      const isOneclick = job.kind === "oneclick";
      const jobTitle = isOneclick
        ? (running ? "⚡ 一键改写进行中" : job.error ? "⛔ 一键改写失败" : "✅ 最近一次一键改写")
        : (running ? "⏳ 观众任务进行中" : job.error ? "⛔ 任务失败" : "✅ 最近一次观众任务");
      const stepIcon = (s) => (s === "done" ? "✅" : s === "error" ? "⚠️" : s === "running" ? "⏳" : "⚪");
      const stepsHtml = isOneclick && Array.isArray(job.steps) && job.steps.length
        ? `<ol class="aud-step-list">${job.steps
            .map(
              (st, i) => `<li class="aud-step is-${esc(st.status || "pending")}">
                <span class="aud-step-ico">${stepIcon(st.status)}</span>
                <span class="aud-step-main"><strong>${esc(st.target_id || `#${i + 1}`)}</strong>${st.issue_type ? ` <span class="aud-badge">${esc(st.issue_type)}</span>` : ""}${st.status === "running" ? ` <span class="muted">（${i + 1}/${esc(job.progress?.total || job.steps.length)}）生成中…</span>` : ""}${st.message ? ` <span class="muted">${esc(st.message)}</span>` : ""}</span>
              </li>`
            )
            .join("")}</ol>`
        : "";
      html += `<div class="aud-alert ${cls}">
        <div class="aud-job-head">
          <strong>${jobTitle}</strong>
          <span>${esc(job.kind || "")} · ${esc(job.run_id || "")}${isOneclick && job.progress?.total ? ` · ${esc(job.progress.done || 0)}/${esc(job.progress.total)}` : ""}</span>
        </div>
        <div class="aud-progress"><i style="width:${jobPct}%"></i></div>
        <div class="aud-job-msg">${esc(job.error || job.progress?.message || job.message || "")}</div>
        ${stepsHtml}
      </div>`;
    }

    // ⚡ 最近一次一键改写结果（每项版本 + 摘要 + 可展开 diff）
    const lastOne = st.last_oneclick || {};
    if (lastOne && ((lastOne.applied || []).length || (lastOne.errors || []).length)) {
      const ocApplied = lastOne.applied || [];
      const ocErrors = lastOne.errors || [];
      html += `<div class="aud-card aud-oneclick-result">
        <div class="aud-target-head-row">
          <div class="section-h">⚡ 最近一次一键改写结果（${esc(ocApplied.length)} 项已应用${ocErrors.length ? ` · ${esc(ocErrors.length)} 项失败` : ""}）</div>
          <span class="muted">${esc(lastOne.finished_at || lastOne.created_at || "")} · 版本 ${esc((lastOne.version_ids || []).join(" → ") || "—")}</span>
        </div>
        ${
          ocErrors.length
            ? `<div class="aud-alert is-warn"><strong>未生效项</strong><span>${ocErrors.map((e) => `${esc(e.target_id || "")}：${esc(e.error || "")}`).join("；")}</span></div>`
            : ""
        }
        ${
          ocApplied.length
            ? `<div class="aud-target-list">${ocApplied
                .map(
                  (a) => `<div class="aud-target-card sev-${esc(String(a.severity || "medium").toLowerCase())}">
                    <div class="aud-target-head">
                      <strong class="aud-tid">${esc(a.target_id || "")}</strong>
                      ${a.issue_type ? `<span class="aud-badge">${esc(a.issue_type)}</span>` : ""}
                      <span class="aud-badge">${esc(a.version_id || "新版本")}</span>
                      <span class="aud-badge">变更 ${esc(a.change_count ?? 0)} 处</span>
                      <span class="muted">${esc(a.proposal_id || "")}</span>
                    </div>
                    ${a.summary ? `<div>${esc(a.summary)}</div>` : ""}
                    ${(a.warnings || []).length ? `<div class="muted">提示：${esc((a.warnings || []).join("；"))}</div>` : ""}
                    ${a.diff && (a.diff.change_count || a.diff.text || (a.diff.changes || []).length) ? `<details class="aud-details"><summary>查看改写前后 diff（${esc(a.diff.change_count ?? 0)} 处）</summary><div class="aud-diff-wrap">${audDiffHtml(a.diff)}</div></details>` : `<div class="muted">本次无可见文本差异</div>`}
                  </div>`
                )
                .join("")}</div>`
            : ""
        }
        <p class="muted">一键改写已写入新版本并把下游切片/首帧/配音/视频标 stale；仍需在下方闸门点「一键抽样复检」+「人工确认改写稿并放行」。</p>
      </div>`;
    } else {
      // 单次改写/人工采用后的最近改写结果（复用版本快照里的 diff，默认展开，确保“改了什么”一眼可见）
      const lastRewriteVer = versions
        .slice()
        .reverse()
        .find((v) => v && (v.kind === "rewrite" || (v.diff && (v.diff.change_count || v.diff.text || (v.diff.changes || []).length))));
      if (lastRewriteVer) {
        const lvDiff = lastRewriteVer.diff || {};
        const lvTarget = lastRewriteVer.target || {};
        const lvLabel = lvTarget.summary_label || lvTarget.target_id || lvTarget.mode || "局部改写";
        html += `<div class="aud-card aud-oneclick-result aud-rewrite-result">
          <div class="aud-target-head-row">
            <div class="section-h">✍️ 最近一次改写结果（版本 ${esc(lastRewriteVer.version_id || "")}）</div>
            <span class="muted">${esc(lastRewriteVer.created_at || "")} · 当前版本 ${esc(st.active_version || "—")}</span>
          </div>
          <div class="aud-target-head" style="margin-bottom:4px">
            <span class="aud-badge">${esc(lvLabel)}</span>
            <span class="aud-badge">变更 ${esc(lvDiff.change_count ?? 0)} 处</span>
            <span class="aud-badge">stale 切片 ${esc(lastRewriteVer.stale_marked?.clips ?? 0)}</span>
          </div>
          ${lastRewriteVer.summary ? `<div>${esc(lastRewriteVer.summary)}</div>` : ""}
          ${(lastRewriteVer.warnings || []).length ? `<div class="muted">提示：${esc((lastRewriteVer.warnings || []).join("；"))}</div>` : ""}
          ${(lastRewriteVer.diff && (lastRewriteVer.diff.change_count || lastRewriteVer.diff.text || (lastRewriteVer.diff.changes || []).length))
            ? `<details class="aud-details" open><summary>查看改写前后 diff（${esc(lvDiff.change_count ?? 0)} 处）</summary><div class="aud-diff-wrap">${audDiffHtml(lvDiff)}</div></details>`
            : `<div class="muted">该版本没有可见文本差异（可能只调整了结构字段）</div>`}
          <p class="muted">改写已写入版本快照；需在下方闸门完成「一键抽样复检」+「人工确认改写稿并放行」后才能继续首帧/视频生成。</p>
        </div>`;
      }
    }

    html += `<div class="aud-card">
      <div class="section-h">① 跑观众审查（分层 map-reduce：分批 10 人/次 × 5 并发 → 10 组长 → 1 总控）</div>
      <div class="aud-form-grid">
        ${
          isDrama
            ? `<label class="aud-field">审查集（按集/场/场景/镜头，不走小说正文）
                <select id="aud-ep">
                  ${episodes
                    .map(
                      (e) => `<option value="${esc(e.episode)}"${String(form.ep) === String(e.episode) ? " selected" : ""}>第${esc(e.episode)}集 · ${e.has_script ? `${esc(e.scene_count)}场/${esc(e.shot_count)}镜${e.script_confirmed ? " · 已确认" : " · 待确认"}` : "暂无逐场剧本"}</option>`
                    )
                    .join("")}
                </select>
              </label>`
            : `<label class="aud-field">审查章节范围（留空=全书/全部大纲章节）
                <input id="aud-chapters" type="text" placeholder="例如 1-3 或 1,2,5；大纲审查可只改大纲" value="${esc(form.chapters || "")}" />
              </label>`
        }
        <label class="aud-field">抽样重跑/仅审查组（可选，G01–G10）
          <input id="aud-groups" type="text" placeholder="例如 G01,G04；留空=10组全跑" value="${esc(form.groups || "")}" />
        </label>
        <label class="aud-check">
          <input id="aud-leader-only" type="checkbox" ${form.leaderOnly ? "checked" : ""} />
          只让 10 组长复核（复用上次观众评分，省算力）
        </label>
      </div>
      <div class="row aud-actions">
        <button type="button" class="primary" data-aud-act="simulate" ${running || busyMsg ? "disabled" : ""}>${form.leaderOnly ? "让 10 组长复核上次结果" : "跑 200 人观众审查"}</button>
        <button type="button" class="ghost" data-aud-act="profiles" ${running ? "disabled" : ""}>生成/复用 200 观众画像（固定 seed）</button>
        <span class="muted">画像含年龄/性别/城市线级/职业/场景/偏好/爽点/毒点/容忍度/付费意愿/吐槽倾向，落盘 JSON 可复用。</span>
      </div>
    </div>`;

    // Latest run summary
    if (run && run.run_id) {
      const scopeText = isDrama
        ? `第 ${esc((run.scope?.episodes || [run.scope?.episode]).filter(Boolean).join("、") || "—")} 集`
        : (run.scope?.outline ? "大纲/分章规划" : `第 ${esc((run.scope?.chapters || []).slice(0, 12).join("、") || "—")} 章`);
      html += `<div class="aud-card aud-result-card">
        <div class="aud-result-top">
          <div class="aud-score-box">
            <div class="aud-score-num">${audFmtScore(run.overall_score)}<small>/10</small></div>
            <div class="aud-verdict ${audVerdictClass(run.verdict)}">${esc(run.verdict_label || run.verdict || "—")}</div>
          </div>
          <div class="aud-metrics">
            <div class="aud-metric"><span>继续观看率</span><strong>${audFmtRate(run)}</strong></div>
            <div class="aud-metric"><span>钩子 Hook</span><strong>${audFmtScore(run.avg_hook_score ?? run.avg_hook)}</strong></div>
            <div class="aud-metric"><span>节奏 Pacing</span><strong>${audFmtScore(run.avg_pacing_score ?? run.avg_pacing)}</strong></div>
            <div class="aud-metric"><span>逻辑 Logic</span><strong>${audFmtScore(run.avg_logic_score ?? run.avg_logic)}</strong></div>
            <div class="aud-metric"><span>完播倾向</span><strong>${esc(run.completion_tendency || "—")}</strong></div>
            <div class="aud-metric"><span>互动倾向</span><strong>${esc(run.interaction_tendency || "—")}</strong></div>
          </div>
        </div>
        <p class="aud-summary">${esc(run.summary || "")}</p>
        <p class="muted">Run ${esc(run.run_id)} · ${esc(run.created_at || "")} · 范围：${scopeText} · 观众 ${esc(run.audience_count ?? 0)} 人 · 本地模型 ${esc(run.llm_ok_count ?? 0)} / 兜底 ${esc(run.fallback_count ?? 0)} · ${esc(run.kind || "")}</p>
        <div class="aud-two-col">
          <div class="aud-list-box">
            <div class="section-h">Top 毒点</div>
            ${(run.top_poisons || run.top_toxins || []).length ? `<ul class="aud-list aud-poison">${(run.top_poisons || run.top_toxins || []).map((x) => `<li><strong>${esc(x.count ?? 1)}×</strong> ${esc(x.text || x)}</li>`).join("")}</ul>` : `<p class="muted">暂无</p>`}
          </div>
          <div class="aud-list-box">
            <div class="section-h">Top 爽点 / 亮点</div>
            ${(run.top_highlights || []).length ? `<ul class="aud-list aud-highlight">${(run.top_highlights || []).map((x) => `<li><strong>${esc(x.count ?? 1)}×</strong> ${esc(x.text || x)}</li>`).join("")}</ul>` : `<p class="muted">暂无</p>`}
          </div>
        </div>
        <div class="aud-target-head-row">
          <div class="section-h">总控优先修改目标（定位到${esc(unitLabel)}）</div>
          ${
            activeTarget.length
              ? `<button type="button" class="primary aud-oneclick-btn" data-aud-act="oneclick" ${running || busyMsg || audienceOneclickBusy ? "disabled" : ""} title="按优先级（高→中→低）依次为总控目标生成改写建议并采用">⚡ 一键改写（${Math.min(activeTarget.length, 5)} 项）</button>`
              : ""
          }
        </div>
        ${
          activeTarget.length
            ? `<div class="aud-target-list">${activeTarget
                .map(
                  (t) => `<div class="aud-target-card sev-${esc(String(t.severity || "medium").toLowerCase())}">
                    <div class="aud-target-head">
                      <strong class="aud-tid">${esc(t.target_id || "")}</strong>
                      <span class="aud-badge">${esc(t.issue_type || "毒点")}</span>
                      <span class="aud-sev">${esc(String(t.severity || "medium").toLowerCase() === "high" ? "高" : String(t.severity || "medium").toLowerCase() === "low" ? "低" : "中")}</span>
                      <button type="button" class="ghost aud-mini-btn" data-aud-pick="${esc(t.target_id || "")}" data-aud-suggestion="${esc((t.suggestion || t.instruction || t.reason || "").slice(0, 900))}">填入改写目标</button>
                      <button type="button" class="primary aud-mini-btn" data-aud-act="propose-target" data-aud-propose-target="${esc(t.target_id || "")}" data-aud-suggestion="${esc((t.suggestion || t.instruction || t.reason || "").slice(0, 900))}" ${running || busyMsg || audienceOneclickBusy ? "disabled" : ""}>生成该目标改写建议</button>
                    </div>
                    ${t.reason ? `<div class="muted">问题：${esc(t.reason)}</div>` : ""}
                    ${t.suggestion ? `<div>建议：${esc(t.suggestion)}</div>` : ""}
                  </div>`
                )
                .join("")}</div>`
            : `<p class="muted">本次总控没有定位到具体目标；可在下方手动选择目标 ID（${isDrama ? "E01 / E01_S01 / E01_S01_01" : "CH001 / OUTLINE"}）。</p>`
        }
        <div class="section-h">10 组分布</div>
        <div class="aud-groups-grid">${(run.groups || [])
          .map(
            (g) => `<div class="aud-group-card">
              <div class="aud-group-head"><strong>${esc(g.group_id || "")} ${esc(g.group_name || "")}</strong><span>${audFmtScore(g.avg_score)} · ${audFmtRate(g)}</span></div>
              <div class="muted">样本 ${esc(g.sample_size ?? 20)} 人 · 继续 ${esc(g.continue_count ?? "—")} 人</div>
              ${(g.top_poisons || []).length ? `<div class="aud-mini-label">毒点</div><ul class="aud-list aud-poison">${(g.top_poisons || []).slice(0, 3).map((x) => `<li>${esc(x.text || x)}${x.count ? ` <em>×${esc(x.count)}</em>` : ""}</li>`).join("")}</ul>` : ""}
              ${(g.top_highlights || []).length ? `<div class="aud-mini-label">爽点</div><ul class="aud-list aud-highlight">${(g.top_highlights || []).slice(0, 3).map((x) => `<li>${esc(x.text || x)}${x.count ? ` <em>×${esc(x.count)}</em>` : ""}</li>`).join("")}</ul>` : ""}
              ${(g.suggestions || []).length ? `<div class="aud-mini-label">建议</div><div class="muted">${esc((g.suggestions || []).slice(0, 2).map((s) => `${s.target_id || ""} ${s.issue || ""} ${s.suggestion || s.issue || ""}`.trim()).join("；"))}</div>` : ""}
            </div>`
          )
          .join("")}</div>
        <details class="aud-details"><summary>保留项 vs 可改项</summary>
          <div class="muted">保留：${esc((run.keep_items || run.preserve_items || []).join("；") || "已锁角色/场景资产、face_id/scene_id/voice_id/ref_images、画幅风格、核心设定、人物弧光、集数/时长")}</div>
          <div class="muted">可改：${esc((run.editable_items || []).join("；") || "台词、画面/动作描述、局部节奏与钩子")}</div>
        </details>
      </div>`;
    } else {
      html += `<div class="aud-card"><p class="muted">尚未跑观众审查。选择范围后点「跑 200 人观众审查」。短剧按集/场/场景/镜头审查（携带 scene_id、场景清单、composition_layout、continuity）；短篇/长篇按章节/大纲审查。</p></div>`;
    }

    // Gate + recheck + confirm
    if (gate && Object.keys(gate).length) {
      const blocked = !!gate.blocked;
      const canConfirm = !running && !busyMsg && !(gate.requires_recheck && !gate.recheck_passed);
      html += `<div class="aud-card aud-gate-card ${blocked ? "is-locked" : "is-released"}">
        <div class="aud-gate-head">
          <strong>${blocked ? "🔒 改写闸门锁定中" : "✅ 改写闸门已放行"}</strong>
          <span class="aud-badge">版本 ${esc(gate.version_id || st.active_version || "v1")}</span>
          <span class="aud-badge">迭代 ${esc(gate.iteration ?? st.iteration ?? 0)}/${esc(gate.max_auto_iterations ?? st.max_auto_iterations ?? 2)}</span>
          <span class="aud-badge">${gate.recheck_passed ? "复检通过" : gate.requires_recheck ? "待抽样复检" : "无需复检"}</span>
          <span class="aud-badge">${gate.confirm_passed || gate.force_passed ? "人工已确认" : "待人工确认"}</span>
        </div>
        <p class="aud-gate-reason">${esc(gate.reason || "")}</p>
        <p class="muted">改写后下游切片/首帧/配音/视频标记 stale：当前 stale 切片 <strong>${esc(stale.clips_stale ?? 0)}</strong>/${esc(stale.clips_total ?? 0)}，stale 集 ${esc((stale.episodes || []).join("、") || "—")}。未放行前禁止进入首帧生成/H3 批量/合片。</p>
        ${
          lastRecheck && lastRecheck.run_id
            ? `<div class="aud-recheck-box ${lastRecheck.passed ? "is-ok" : "is-err"}">
                <strong>最近复检：${lastRecheck.passed ? "通过" : "未通过"}</strong>
                <span>${audFmtScore(lastRecheck.overall_score)}（基线 ${audFmtScore(lastRecheck.baseline_score)}，Δ ${Number(lastRecheck.score_delta ?? 0) >= 0 ? "+" : ""}${audFmtScore(lastRecheck.score_delta, 2)}）· 抽样 ${esc(lastRecheck.sample_count ?? 0)} 观众 + 10 组长 · ${esc(lastRecheck.verdict_label || "")}</span>
                <div class="muted">${esc((lastRecheck.pass_reasons || []).join("；"))}</div>
              </div>`
            : ""
        }
        <div class="aud-form-grid">
          <label class="aud-field">抽样复检人数（10 组长 + 20–50 观众，不跑满 200）
            <input id="aud-sample-n" type="number" min="20" max="50" value="${esc(form.sampleN || 40)}" />
          </label>
          <label class="aud-field">人工确认 / 强制通过备注
            <input id="aud-gate-note" type="text" placeholder="例如：确认改写方向，允许重生成首帧" value="${esc(form.gateNote || "")}" />
          </label>
        </div>
        <div class="row aud-actions">
          <button type="button" class="primary" data-aud-act="recheck" ${running || busyMsg ? "disabled" : ""}>一键抽样复检（10组长+${esc(form.sampleN || 40)}观众）</button>
          <button type="button" class="primary" data-aud-act="confirm" ${canConfirm ? "" : "disabled"} title="${gate.requires_recheck && !gate.recheck_passed ? "需先完成抽样复检" : "人工确认改写稿并放行"}">人工确认改写稿并放行</button>
          <button type="button" class="ghost" data-aud-act="force-pass" ${running || busyMsg ? "disabled" : ""}>人工强制通过</button>
          ${gate.needs_human || gate.max_iterations_reached ? `<span class="aud-alert-inline">自动迭代已达上限：请人工拍板（强制通过 / 回滚 / 再次手动改写）</span>` : ""}
        </div>
      </div>`;
    }

    // Proposal form
    html += `<div class="aud-card">
      <div class="section-h">② 审查后改写（必须人工确认后执行，不静默覆盖）</div>
      <p class="muted">默认局部改写：只改问题${isDrama ? "集/场/场景/镜头（只改逐场剧本/切片字段，不写小说正文）" : "章/大纲"}；可选${isDrama ? "整集/全剧改写" : "大纲/全书改写"}。改写白名单只允许台词、画面/动作、情绪/表演提示；已锁 face_id / scene_id / voice_id / ref_images、场景清单、光线/时段、composition_layout、continuity、集数/时长、画幅风格全部锁定。</p>
      <div class="aud-form-grid">
        <label class="aud-field">定位目标（target_id）
          <select id="aud-target">
            <option value="">（不指定，按审查集/模式自动）</option>
            ${
              isDrama
                ? `<optgroup label="整集（保持集数/时长）">${episodes
                    .filter((e) => e.has_script)
                    .map((e) => {
                      const eid = `E${String(e.episode || "").padStart(2, "0")}`;
                      return `<option value="${esc(eid)}"${String(form.targetId || "") === eid ? " selected" : ""}>${esc(eid)} · 第${esc(e.episode)}集（整集改写 · ${esc(e.scene_count ?? 0)}场/${esc(e.shot_count ?? 0)}镜）</option>`;
                    })
                    .join("")}</optgroup>`
                : ""
            }
            ${
              targets.length
                ? `<optgroup label="总控定位目标">${targets
                    .map((t) => `<option value="${esc(t.target_id || "")}"${String(form.targetId || "") === String(t.target_id || "") ? " selected" : ""}>${esc(t.target_id || "")}${t.label ? ` · ${esc(t.label)}` : ""}</option>`)
                    .join("")}</optgroup>`
                : ""
            }
          </select>
        </label>
        <label class="aud-field">改写范围模式
          <select id="aud-mode">
            <option value=""${form.mode === "" ? " selected" : ""}>自动按目标（局部优先）</option>
            ${
              isDrama
                ? `<option value="scene"${form.mode === "scene" ? " selected" : ""}>局部：选中场景/镜头</option>
                   <option value="episode"${form.mode === "episode" ? " selected" : ""}>整集改写（保持集数/时长）</option>
                   <option value="full_drama"${form.mode === "full_drama" ? " selected" : ""}>全剧改写（保持每集时长/资产锁）</option>`
                : `<option value="chapters"${form.mode === "chapters" ? " selected" : ""}>局部：选中章节</option>
                   <option value="outline"${form.mode === "outline" ? " selected" : ""}>大纲/分章规划改写</option>
                   <option value="full_book"${form.mode === "full_book" ? " selected" : ""}>全书改写</option>`
            }
          </select>
        </label>
        <label class="aud-field aud-wide">修改指令 / 观众毒点建议
          <textarea id="aud-instruction" rows="3" placeholder="${isDrama ? "例如：第2场钩子太弱、台词拖沓；保留原场景/站位/光线，只加强冲突和结尾反转。" : "例如：第2章节奏拖沓、结尾缺钩子；保留人物弧光与核心设定，强化冲突与章末悬念。"}">${esc(form.instruction || "")}</textarea>
        </label>
      </div>
      <div class="row aud-actions">
        <button type="button" class="primary" data-aud-act="propose" ${running || busyMsg ? "disabled" : ""}>生成改写建议（只出 diff，不改正文）</button>
      </div>
    </div>`;

    // Pending proposal
    if (pending && pending.proposal_id) {
      html += `<div class="aud-card aud-proposal-card">
        <div class="aud-target-head">
          <strong>待人工确认改写建议</strong>
          <span class="aud-badge">${esc(pending.proposal_id)}</span>
          <span class="aud-badge">${pending.locks_preserved ? "锁定项已保留" : "锁定校验异常"}</span>
        </div>
        <p>${esc(pending.summary || "")}</p>
        <p class="muted">目标：${esc(pending.target?.summary_label || pending.target?.target_id || pending.target?.mode || "—")} · 变更 ${esc(pending.diff?.change_count ?? 0)} 处 · 必须人工确认才落盘</p>
        ${(pending.warnings || []).length ? `<div class="aud-alert is-warn"><strong>提示</strong><span>${esc((pending.warnings || []).join("；"))}</span></div>` : ""}
        <div class="aud-diff-wrap">${audDiffHtml(pending.diff)}</div>
        <div class="aud-form-grid">
          <label class="aud-field aud-wide">采用备注（可选）
            <input id="aud-apply-note" type="text" placeholder="例如：采用局部改写，复检后重生成首帧" value="${esc(form.applyNote || "")}" />
          </label>
        </div>
        <div class="row aud-actions">
          <button type="button" class="primary" data-aud-act="apply-proposal" ${running || busyMsg ? "disabled" : ""}>人工确认采用并改写（生成新版本 + 下游标 stale）</button>
          <button type="button" class="ghost" data-aud-act="reject-proposal" ${running || busyMsg ? "disabled" : ""}>驳回建议</button>
        </div>
      </div>`;
    }

    // Versions
    html += `<div class="aud-card">
      <div class="section-h">③ 版本与回滚（v2/v3 快照，旧版可回滚，diff 可查）</div>
      ${
        versions.length
          ? `<div class="aud-version-list">${versions
              .map(
                (v) => `<div class="aud-version-row ${v.version_id === st.active_version ? "is-active" : ""}">
                  <div class="aud-version-head">
                    <strong>${esc(v.version_id || "")}</strong>
                    <span class="aud-badge">${v.version_id === st.active_version ? "当前版本" : esc(v.status || "")}</span>
                    ${v.recheck_status ? `<span class="aud-badge">${v.recheck_status === "passed" ? "复检通过" : "复检未通过"}</span>` : ""}
                    <span class="muted">${esc(v.created_at || "")} · ${esc(v.label || "")}</span>
                    <span class="muted">变更 ${esc(v.diff?.change_count ?? 0)} 处 · stale 切片 ${esc(v.stale_marked?.clips ?? 0)}</span>
                    <button type="button" class="ghost aud-mini-btn" data-aud-rollback="${esc(v.version_id || "")}" ${v.version_id === st.active_version ? "disabled" : ""}>回滚到此版本</button>
                  </div>
                  ${v.summary ? `<div class="muted">${esc(v.summary)}</div>` : ""}
                  ${v.diff && (v.diff.changes?.length || v.diff.text) ? `<details class="aud-details"><summary>查看该版本 diff</summary><div class="aud-diff-wrap">${audDiffHtml(v.diff)}</div></details>` : ""}
                </div>`
              )
              .join("")}</div>`
          : `<p class="muted">尚无版本快照：首次采用改写建议时会自动保存 v1 基线，再生成 v2。</p>`
      }
    </div>`;

    return html;
  }

  async function audienceCall(path, body, okMsg) {
    const id = current?.id;
    if (!id) throw new Error("未打开项目");
    try {
      const data = await api(`/api/novels/${id}${path}`, {
        method: "POST",
        body: JSON.stringify(body || {}),
      });
      if (okMsg) status(okMsg, "ok");
      await audienceRefresh();
      return data;
    } catch (err) {
      status(err.message || String(err), "err");
      await audienceRefresh().catch(() => {});
      throw err;
    }
  }

  function audienceRenderNow() {
    const root = $("audience-panel-root");
    if (root && audienceState) {
      root.innerHTML = audienceInnerHtml(audienceState);
      audienceBind(root);
    }
  }

  function audienceBind(root) {
    if (!root) return;
    const bindText = (id, key) => {
      const el = root.querySelector(`#${id}`);
      if (!el) return;
      const ev = el.tagName === "SELECT" ? "change" : "input";
      el.addEventListener(ev, () => {
        audienceForm[key] = el.type === "checkbox" ? el.checked : el.value;
      });
    };
    bindText("aud-ep", "ep");
    bindText("aud-chapters", "chapters");
    bindText("aud-groups", "groups");
    bindText("aud-leader-only", "leaderOnly");
    bindText("aud-sample-n", "sampleN");
    bindText("aud-gate-note", "gateNote");
    bindText("aud-target", "targetId");
    bindText("aud-mode", "mode");
    bindText("aud-instruction", "instruction");
    bindText("aud-apply-note", "applyNote");

    const st = audienceState || {};
    const isDrama = st.project_type === "short_drama";

    root.querySelectorAll("[data-aud-pick]").forEach((btn) => {
      btn.onclick = () => {
        audienceForm.targetId = btn.dataset.audPick || "";
        audienceForm.instruction = btn.dataset.audSuggestion || audienceForm.instruction || "";
        audienceForm.mode = "";
        const rootNow = $("audience-panel-root");
        if (rootNow) {
          const newHtml = audienceInnerHtml(audienceState || {});
          rootNow.innerHTML = newHtml;
          audienceBind(rootNow);
        }
        status(`已填入改写目标 ${audienceForm.targetId}，可编辑指令后点「生成改写建议」`, "ok");
      };
    });

    root.querySelectorAll("[data-aud-act]").forEach((btn) => {
      btn.onclick = async () => {
        if (btn.disabled || audienceOneclickBusy) return;
        const act = btn.dataset.audAct || "";
        try {
          if (act === "profiles") {
            btn.disabled = true;
            await audienceCall("/audience/profiles", {}, "已生成/复用 200 个观众画像（固定 seed，落盘 JSON）");
          } else if (act === "simulate") {
            const body = { concurrency: 5, batch_size: 10, use_llm: true, leader_only: !!audienceForm.leaderOnly };
            if (isDrama) {
              const epn = Number(audienceForm.ep || root.querySelector("#aud-ep")?.value || 0);
              if (epn > 0) body.ep = epn;
            } else {
              const chs = audParseChapters(audienceForm.chapters);
              if (chs.length) body.chapters = chs;
            }
            const gs = String(audienceForm.groups || "")
              .split(/[,，\s]+/)
              .map((x) => x.trim().toUpperCase())
              .filter((x) => /^G\d{1,2}$/.test(x));
            if (gs.length) body.groups = gs;
            btn.disabled = true;
            status(body.leader_only ? "正在让 10 位组长复核上次观众结果（不重跑 200 人）…" : "已启动 200 人观众审查（文本旁路，分批 5 并发，不占视频显存）…", "");
            const res = await audienceCall("/audience/simulate", body, body.leader_only ? "已启动组长复核，结果落盘后可继续查看" : "已启动 200 人观众审查，结果自动落盘可续跑");
            const jid = res?.job?.run_id || "";
            status(`${body.leader_only ? "组长复核" : "200 人观众审查"}进行中${jid ? `（${jid}）` : ""}…`, "");
          } else if (act === "recheck") {
            const n = Math.max(20, Math.min(50, Number(audienceForm.sampleN || 40) || 40));
            btn.disabled = true;
            status(`正在抽样复检：10 组长 + ${n} 观众（不跑满 200 人）…`, "");
            await audienceCall("/audience/recheck", { sample_n: n, use_llm: true }, `已启动抽样复检（${n} 观众 + 10 组长）`);
          } else if (act === "propose") {
            const body = {
              target_id: String(audienceForm.targetId || "").trim(),
              mode: String(audienceForm.mode || "").trim(),
              instruction: String(audienceForm.instruction || "").trim(),
            };
            if (isDrama) {
              const epn = Number(audienceForm.ep || root.querySelector("#aud-ep")?.value || 0);
              if (epn > 0 && !body.target_id) body.episode = epn;
            } else {
              const chs = audParseChapters(audienceForm.chapters);
              if (chs.length && !body.target_id) body.chapters = chs;
              if (body.mode === "outline") body.outline = true;
            }
            btn.disabled = true;
            audiencePendingMsg = `目标：${body.target_id || "按当前集自动定位"} · 正在生成局部改写建议（本地模型约需 1–2 分钟）；生成后会出现「待人工确认改写建议」卡片，展示改前/改后 diff。`;
            audienceRenderNow();
            status("正在调用本地文本模型生成局部改写建议（只出 diff，不改正文/不占视频显存）…", "");
            let proposeOk = false;
            try {
              await audienceCall("/audience/rewrite/propose", body, "改写建议已生成：请核对 diff 后人工确认采用或驳回");
              proposeOk = true;
            } finally {
              audiencePendingMsg = "";
              if (!proposeOk) await audienceRefresh().catch(() => {});
              else audienceRenderNow();
            }
          } else if (act === "propose-target") {
            const tid = btn.dataset.audProposeTarget || "";
            const sug = btn.dataset.audSuggestion || "";
            const body = { target_id: tid, mode: "", instruction: sug };
            if (!isDrama && tid.toUpperCase() === "OUTLINE") body.outline = true;
            btn.disabled = true;
            audiencePendingMsg = `目标：${tid} · 正在按总控定位生成改写建议（本地模型约需 1–2 分钟）；生成后会出现「待人工确认改写建议」卡片，展示改前/改后 diff。`;
            audienceRenderNow();
            status(`正在按总控定位 ${tid} 生成改写建议…`, "");
            let proposeOk = false;
            try {
              await audienceCall("/audience/rewrite/propose", body, `已生成 ${tid} 的改写建议，请查看 diff 后人工确认`);
              proposeOk = true;
            } finally {
              audiencePendingMsg = "";
              if (!proposeOk) await audienceRefresh().catch(() => {});
              else audienceRenderNow();
            }
          } else if (act === "oneclick") {
            if (audienceOneclickBusy) return;
            const targets = ((audienceState?.latest_run?.priority_targets) || []).filter((t) => t && String(t.target_id || "").trim());
            const rank = { high: 0, medium: 1, low: 2 };
            const ordered = targets
              .slice()
              .sort((a, b) => (rank[String(a.severity || "medium").toLowerCase()] ?? 1) - (rank[String(b.severity || "medium").toLowerCase()] ?? 1));
            const maxTargets = Math.min(ordered.length, 5);
            if (!maxTargets) {
              status("暂无总控优先修改目标，请先跑 200 人观众审查", "err");
              return;
            }
            const preview = ordered
              .slice(0, maxTargets)
              .map((t) => `${String(t.severity || "medium").toLowerCase() === "high" ? "高" : String(t.severity || "medium").toLowerCase() === "low" ? "低" : "中"}·${t.target_id}`)
              .join("、");
            if (
              !window.confirm(
                `一键改写：将按优先级依次为以下 ${maxTargets} 个总控目标生成改写建议并直接采用（每项生成一个新版本，下游切片/首帧/配音/视频标记 stale）：\n\n${preview}\n\n完成后仍需「抽样复检 + 人工确认」才放行。是否继续？`
              )
            )
              return;
            audienceOneclickBusy = true;
            btn.disabled = true;
            status(`⚡ 一键改写已启动（${maxTargets} 项：${preview}），正在后台按优先级逐条生成并应用，进度会自动刷新（每条约 1–2 分钟，不占视频显存）…`, "");
            const body = {
              max_targets: maxTargets,
              mode: String(audienceForm.mode || "").trim(),
              instruction: String(audienceForm.instruction || "").trim(),
              note: String(audienceForm.applyNote || "").trim() || "一键改写",
            };
            if (isDrama) {
              const epn = Number(audienceForm.ep || root.querySelector("#aud-ep")?.value || 0);
              if (epn > 0) body.ep = epn;
            } else {
              const chs = audParseChapters(audienceForm.chapters);
              if (chs.length) body.chapters = chs;
            }
            try {
              await audienceCall("/audience/rewrite/oneclick", body, "");
            } finally {
              audienceOneclickBusy = false;
              await audienceRefresh().catch(() => {});
            }
          } else if (act === "apply-proposal") {
            const pid = audienceState?.pending_proposal?.proposal_id || "";
            if (!pid) return;
            if (!window.confirm("确认采用该改写建议？\n\n将生成新版本（v2/v3）并立即把相关切片/首帧/配音/视频标记 stale；未重新确认/复检前禁止首帧/H3批量/合片。")) return;
            btn.disabled = true;
            await audienceCall(
              "/audience/rewrite/confirm",
              { proposal_id: pid, accepted: true, note: String(audienceForm.applyNote || "").trim() },
              "已应用改写：新版本已生成，下游相关切片/首帧/配音/视频已标 stale 并锁定闸门"
            );
          } else if (act === "reject-proposal") {
            const pid = audienceState?.pending_proposal?.proposal_id || "";
            if (!pid) return;
            if (!window.confirm("确认驳回该改写建议？不会改动任何内容。")) return;
            await audienceCall("/audience/rewrite/confirm", { proposal_id: pid, accepted: false, note: "人工驳回" }, "已驳回改写建议（未改动正文）");
          } else if (act === "confirm") {
            if (!window.confirm("确认人工采用改写稿并放行闸门？\n\n下游 stale 切片/首帧/配音/视频仍需重新生成/重审，不会自动恢复为通过。")) return;
            await audienceCall("/audience/confirm", { note: String(audienceForm.gateNote || "").trim() }, "人工确认完成，闸门已放行；请重新生成/重审 stale 下游资产");
          } else if (act === "force-pass") {
            if (!window.confirm("确认人工强制通过？\n\n用于复检未通过或迭代达上限时由人拍板；下游 stale 资产仍需重生成/重审。")) return;
            await audienceCall("/audience/force-pass", { note: String(audienceForm.gateNote || "").trim() }, "已人工强制通过并放行闸门");
          } else if (act === "rollback") {
            // handled by separate rollback buttons
          }
        } catch (_) {
          // audienceCall already surfaced error + refreshed
        } finally {
          btn.disabled = false;
        }
      };
    });

    root.querySelectorAll("[data-aud-rollback]").forEach((btn) => {
      btn.onclick = async () => {
        const vid = btn.dataset.audRollback || "";
        if (!vid) return;
        if (!window.confirm(`确认回滚到 ${vid}？\n\n将恢复该版本保存的剧本/章节内容与闸门状态（可再次回滚，版本历史保留）。`)) return;
        btn.disabled = true;
        try {
          await audienceCall("/audience/rewrite/rollback", { version_id: vid, note: "" }, `已回滚到 ${vid}`);
        } catch (_) {
          btn.disabled = false;
        }
      };
    });
  }

  async function audienceRefresh() {
    const id = current?.id;
    if (!id) return;
    if (audiencePollTimer) {
      clearTimeout(audiencePollTimer);
      audiencePollTimer = null;
    }
    try {
      const prevJob = audienceState && audienceState.job ? audienceState.job : null;
      const prevPendingId = (audienceState && audienceState.pending_proposal && audienceState.pending_proposal.proposal_id) || "";
      const prevActiveVer = (audienceState && audienceState.active_version) || "";
      const st = await api(`/api/novels/${id}/audience/status`);
      if (!current || current.id !== id) return;
      audienceState = st;
      audEnsureForm(st);
      const root = $("audience-panel-root");
      if (root) {
        root.innerHTML = audienceInnerHtml(st);
        audienceBind(root);
      }
      // 任务由“进行中”转为完成时给一次结果提示（一键改写 / 观众审查）
      const jobNow = st.job || {};
      if (prevJob && prevJob.running && !jobNow.running && prevJob.run_id === jobNow.run_id) {
        if (jobNow.kind === "oneclick") {
          const res = jobNow.result || {};
          const okN = (res.applied || []).length;
          const errs = res.errors || [];
          const failNote = errs.length ? `，${errs.length} 项失败（${errs.map((x) => x.target_id).join("、")}）` : "";
          status(
            okN
              ? `⚡ 一键改写完成：${okN} 项已应用${failNote}。结果与 diff 见页面顶部「最近一次一键改写结果」卡片；请抽样复检 + 人工确认`
              : `一键改写未生效${errs[0] ? `：${errs[0].error}` : ""}`,
            okN ? "ok" : "err"
          );
          setTimeout(() => {
            const card = root && root.querySelector(".aud-oneclick-result");
            if (card) card.scrollIntoView({ behavior: "smooth", block: "start" });
          }, 120);
        } else if (jobNow.kind && jobNow.kind !== "oneclick" && !jobNow.error) {
          status(jobNow.message || "观众任务完成", "ok");
        }
      }
      // 单独生成改写建议后，自动滚到 diff 确认卡片
      const pendNow = (st.pending_proposal && st.pending_proposal.proposal_id) || "";
      if (pendNow && pendNow !== prevPendingId && root) {
        setTimeout(() => {
          const card = root.querySelector(".aud-proposal-card");
          if (card) card.scrollIntoView({ behavior: "smooth", block: "center" });
        }, 120);
      }
      // 改写被采用生成新版本后，自动滚到“最近一次改写结果”卡片（diff 默认展开）
      if (root && st.active_version && prevActiveVer && st.active_version !== prevActiveVer) {
        setTimeout(() => {
          const card = root.querySelector(".aud-rewrite-result") || root.querySelector(".aud-oneclick-result");
          if (card) card.scrollIntoView({ behavior: "smooth", block: "start" });
        }, 150);
      }
      if (st.job && st.job.running && current && current.id === id) {
        audiencePollTimer = setTimeout(() => {
          audienceRefresh().catch(() => {});
        }, 1500);
      }
    } catch (err) {
      const root = $("audience-panel-root");
      if (root) {
        root.innerHTML = `<div class="aud-alert is-err"><strong>加载观众校验失败</strong><span>${esc(err.message || String(err))}</span></div>`;
      }
    }
  }

  function mountAudiencePanel() {
    const root = $("audience-panel-root");
    if (!root) return;
    root.innerHTML = `<p class="muted">加载观众校验状态…</p>`;
    audienceRefresh().catch((e) => status(e.message || String(e), "err"));
  }

  function renderVideoStudio() {
    if (typeof updateSideChatContext === "function") updateSideChatContext();
    if (!videoState || !current) return;
    const prog = videoState.progress || {};
    const proj = videoState.project;
    syncVideoSourceBadge(proj);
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
    // 侧栏全集流程按钮常显，避免阶段切换后「消失」
    const wfDone = videoState?.workflow?.completed || videoState?.project?.workflow?.completed || {};
    const isDramaStudio = formatKey(current?.meta?.format) === "short_drama";
    const scriptMapSide = new Map(
      (proj?.episode_scripts || [])
        .filter((x) => x && typeof x === "object")
        .map((x) => [Number(x.episode) || 0, x])
    );
    const epNForScripts =
      Number(proj?.episode_count_target || proj?.episode_plan?.episode_count || proj?.episode_count || 0) || 1;
    let scriptsAllConfirmed = true;
    if (isDramaStudio && proj) {
      for (let i = 1; i <= epNForScripts; i += 1) {
        const sc = scriptMapSide.get(i);
        if (!(sc && Array.isArray(sc.scenes) && sc.scenes.length && sc.confirmed)) {
          scriptsAllConfirmed = false;
          break;
        }
      }
    }
    const actions = [
      ["分析小说", "analyze_novel", !wfDone.analyze_novel ? "primary" : "ghost", !videoState.exists && !current?.id],
      ["导演提纯", "director", wfDone.analyze_novel && st !== "awaiting_script_review" ? (st === "purifying" || !wfDone.purify ? "primary" : "ghost") : "ghost", !wfDone.analyze_novel],
      ["集解析（分集规划）", "episode_parse", wfDone.purify && !wfDone.episode_parse ? "primary" : "ghost", !wfDone.purify],
      [
        st === "awaiting_setting_confirm" ? "冻结设定，进入定妆" : "确认设定集（已冻结可再点）",
        "confirm",
        st === "awaiting_setting_confirm" ? "primary" : "ghost",
        !wfDone.purify || !videoState.exists,
      ],
      ["人物定妆入库", "cast_refs", videoState?.workflow?.freezes?.setting_pack && !wfDone.cast_characters ? "primary" : "ghost", !videoState?.workflow?.freezes?.setting_pack],
      ["场景入库", "scene_refs", wfDone.cast_characters && !wfDone.scene_refs ? "primary" : "ghost", !wfDone.cast_characters],
      [
        isDramaStudio && !scriptsAllConfirmed ? "切片对镜（需先确认逐场剧本）" : "切片对镜",
        "analyze_episodes",
        wfDone.scene_refs && scriptsAllConfirmed && !wfDone.analyze_episodes ? "primary" : "ghost",
        !wfDone.scene_refs || !scriptsAllConfirmed,
      ],
      ["继续跑队列", "drain", queueBusy ? "primary" : "ghost", !wfDone.analyze_episodes],
      ["清空队列（卡死救援）", "clear_queue", st === "error" ? "primary" : "ghost", !(qLeft > 0 || st === "error")],
      ["导出视频包", "export", "ghost", !wfDone.analyze_episodes],
    ];
    $("video-actions").innerHTML =
      actions
        .map(
          ([label, act, cls, dis]) =>
            `<button type="button" class="${cls}" data-vact="${act}" ${dis ? "disabled" : ""}>${label}</button>`
        )
        .join("") +
      `<nav class="video-side-jumps video-page-nav" aria-label="视频工作室分页">
         <button type="button" class="ghost" data-vpage="draft">短剧底稿</button>
         <button type="button" class="ghost" data-vpage="analyze">①分析小说</button>
         <button type="button" class="ghost" data-vpage="purify">②提纯</button>
         <button type="button" class="ghost" data-vpage="episode_parse">③集解析</button>
         <button type="button" class="ghost" data-vpage="scripts">③½逐场剧本</button>
         <button type="button" class="ghost" data-vpage="cast">④人物入库</button>
         <button type="button" class="ghost" data-vpage="scenes">⑤场景入库</button>
         <button type="button" class="ghost" data-vpage="episodes">⑥切片对镜</button>
         <button type="button" class="ghost" data-vpage="images">⑦生成合成</button>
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
      $("video-progress").textContent = "脚本→素材(定妆/BG)→配音→合成 · 点集进详情一键生成";
      panel.innerHTML = `<p class="lede">对照短视频流水线：脚本(提纯)→素材(定妆/BG/分镜)→配音→合成。操作：通过剧本 → 点第 N 集进详情 → 一键生成本集 → 单片改/重写。</p>`;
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
    epSuggest = Math.max(1, Math.min(200, epSuggest));
    const chapN = Number(plan0.chapter_count || (current?.chapters || []).length || 0) || 0;
    let shortSpanHint = "";
    if (userLocked && lockedN >= 8) {
      if (epsWithClips > 0 && epsWithClips < lockedN) {
        shortSpanHint = `篇幅偏短：目前仅 ${epsWithClips} 集有片，仍按你锁定的 ${lockedN} 集建列表（不改数）。`;
      } else if (chapN > 0 && lockedN > chapN * 3) {
        shortSpanHint = `篇幅偏短：全书约 ${chapN} 章却规划 ${lockedN} 集，仍按你填的集数执行（不改数）。`;
      }
    }
    const hbView = proj?.h3_batch || {};
    $("video-meta").textContent = `${aspectLabel} · ${styleLabel} · ${epSuggest}集 · ${clipTotal || prog.clips_total || 0}片 · 锁脸 · ${hbView.active ? "H3本地渲染中" : videoState.exists ? proj?.status || "已建" : "未建项目"}`;
    $("video-progress").innerHTML = videoState.exists
      ? videoProgressHtml(proj, prog, epSuggest, clipTotal)
      : "脚本→素材(定妆/BG)→配音→合成 · 点集进详情一键生成";
    const epSecDef = Number(proj.episode_sec || plan0.episode_sec || dur.episode_sec || durSug.episode_sec || 60) || 60;
    const epMinDef = Math.max(1, Math.min(10, Math.round(epSecDef / 60) || 1));
    const clipsEpDef =
      Number(plan0.clips_per_episode || durSug.clips_per_episode || Math.round(epSecDef / 10)) || 6;
    const clipSecDef = Number(plan0.clip_sec || screenplay.clip_sec || durSug.clip_sec_default || 6) || 6;
    const spClipTotal =
      Number(screenplay.clip_count || 0) ||
      spEps.reduce((n, e) => n + Number(e.clip_count || 0), 0);
    const review = proj.reviews?.script || {};
    const rend0 = proj.render || {};
    const epInputVal =
      videoPlanDraft && videoPlanDraft.episode_count != null
        ? Math.max(1, Math.min(200, Number(videoPlanDraft.episode_count) || 1))
        : epSuggest;
    const epMinInputVal =
      videoPlanDraft && videoPlanDraft.episode_min != null
        ? Math.max(1, Math.min(10, Number(videoPlanDraft.episode_min) || 1))
        : epMinDef;
    const totalMinHint = epInputVal * epMinInputVal;
    const purifyWfDone =
      (videoState?.workflow || proj.workflow || {}).completed || {};
    const purifyAnalyzeMissing =
      !purifyWfDone.analyze_novel && !(proj.novel_analysis?.done || proj.novel_analysis?.characters?.length);
    const directorNoteDraft =
      videoPlanDraft && videoPlanDraft.note != null ? String(videoPlanDraft.note) : String(proj.director_note || "");
    const directorNotePrev = esc(directorNoteDraft);

    const EP_STEPS = ["规划", "剧本", "分镜图", "成片视频", "通过"];
    const epPipelineSteps = (prod, sp) => {
      const clips = (prod && prod.clips) || [];
      const spScenes = (sp && sp.scenes) || [];
      const spClipN =
        Number(sp?.clip_count || 0) ||
        spScenes.reduce((a, s) => a + (((s.shots || s.clips) || []).length || 0), 0);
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

    // 走位阶段中文标签（逐场剧本与详情页共用，必须定义在分支外）
    const WALK_STAGE_LABEL = { walk: "走位走两步", arrive: "到达中景", talk: "特写说话" };
    // Detail view: L/R — left preview+timeline, right 画面/台词编辑
    if (videoStudioView === "detail" && videoSelectedEp != null && videoSelectedEp > 0) {
      const epn = Number(videoSelectedEp);
      const prodEp = epList.find((e) => Number(e.index) === epn);
      // 兼容旧 screenplay（scenes[].clips）与新 episode_scripts（scenes[].shots）
      const spEpFromScript = (() => {
        const es = scriptMapSide.get(epn);
        if (!es || !Array.isArray(es.scenes)) return null;
        return {
          index: epn,
          title: es.title || "",
          clip_count: es.scenes.reduce((a, s) => a + (((s.shots || s.clips) || []).length || 0), 0),
          scenes: es.scenes.map((sc, i) => ({
            id: sc.id || `场${i + 1}`,
            title: sc.title || sc.location || "",
            location: sc.location || "",
            summary: sc.summary || "",
            goal: sc.goal || "",
            shots: sc.shots || sc.clips || [],
            clips: sc.shots || sc.clips || [],
          })),
        };
      })();
      const spEp = spEps.find((e) => Number(e.index) === epn) || spEpFromScript;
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
            ptype: shot.performance_type || "",
            scene_need: shot.scene_need || "",
            shot_size: shot.shot_size || "",
            walk_stage: shot.walk_stage || "",
            dialogue_mode: shot.dialogue_mode || "",
            audio_policy: shot.audio_policy || "",
            voiceover_text: shot.voiceover_text || "",
            start_pose_en: shot.start_pose_en || "",
            end_pose_en: shot.end_pose_en || "",
            body_motion_en: shot.body_motion_en || "",
            camera_motion_en: shot.camera_motion_en || "",
            continuity: shot.continuity || null,
            note: cl.manual_rework_note || cl.rework_feedback || shot.note || "",
            storyboard: cl.assets?.storyboard || "",
            clip: cl.assets?.clip || "",
            provider: (cl.assets?.render_meta || {}).provider || "",
            engine_used:
              (cl.assets?.render_meta || {}).engine_used ||
              (cl.assets?.render_meta || {}).video_engine ||
              "",
            api_id: (cl.assets?.render_meta || {}).api_id || "",
            route_reason: (cl.assets?.render_meta || {}).route_reason || "",
            cost_actual: Number((cl.assets?.render_meta || {}).cost_actual || 0),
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
          for (const cl of (sc.shots || sc.clips) || []) {
            ord += 1;
            unified.push({
              id: String(cl.shot_id || cl.id || `S${ord}`),
              ord,
              status: "剧本",
              visual: cl.visual || cl.action || cl.prompt || "",
              dialogue: cl.dialogue || "",
              framing: cl.framing || "",
              target_sec: Number(cl.target_sec || clipSecDef) || 10,
              ptype: cl.performance_type || "",
              scene_need: cl.scene_need || "",
              shot_size: cl.shot_size || "",
              walk_stage: cl.walk_stage || "",
              dialogue_mode: cl.dialogue_mode || "",
              audio_policy: cl.audio_policy || "",
              voiceover_text: cl.voiceover_text || "",
              start_pose_en: cl.start_pose_en || "",
              end_pose_en: cl.end_pose_en || "",
              body_motion_en: cl.body_motion_en || "",
              camera_motion_en: cl.camera_motion_en || "",
              continuity: cl.continuity || null,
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
        for (let i = 1; i <= Math.min(200, Number(spEp.clip_count)); i++) {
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
      // 本集原文：集解析已经把原文切成 N 份（episodes[].source_text），
      // 这里是「切片对镜」的输入。0 片时也要看得见内容，否则点进来像空页。
      const outlineEps = (proj.episode_outline || purify.episode_outline || {}).episodes || [];
      const outlineEp = outlineEps.find((e) => Number(e.index) === epn) || {};
      const epSource = String((prodEp && prodEp.source_text) || outlineEp.source_text || "").trim();
      const epSummary = String(outlineEp.summary || (prodEp && prodEp.summary) || "").trim();
      const epConflict = String(outlineEp.core_conflict || (prodEp && prodEp.goal) || "").trim();
      const epHook = String(outlineEp.hook || (prodEp && prodEp.hook) || "").trim();
      const epChapters = (outlineEp.chapters || (prodEp && prodEp.chapters) || []).join("、");
      const epOutlineRow = outlineEp || {};

      const isVideoAsset = (p) => !!p && /\.(mp4|webm|mov)(\?|$)/i.test(String(p));
      const isImageAsset = (p) => !!p && /\.(png|jpe?g|webp|gif)(\?|$)/i.test(String(p));
      const clipMediaLabel = (cl) => {
        const hasVid = isVideoAsset(cl.clip);
        const hasSb = isImageAsset(cl.storyboard) || (!!cl.storyboard && !isVideoAsset(cl.storyboard));
        if (hasVid && hasSb) return "分镜图+成片视频";
        if (hasVid) return "成片视频";
        if (hasSb) return "分镜图";
        // 状态机对齐：磁盘上没有首帧，就不能显示 ready/就绪，否则用户以为有图
        if (["ready", "queued", "requeued", "generating"].includes(String(cl.status || ""))) {
          return "待生图";
        }
        return cl.status || "待生图";
      };
      const clipHasArt = (cl) => isVideoAsset(cl.clip) || isImageAsset(cl.storyboard) || !!cl.storyboard;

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
                const art = clipHasArt(cl);
                const warn = !art;
                // 时间线要能「看懂这一片拍的是什么」：缩略图 + 画面摘要 + 台词摘句
                const sbRaw = isVideoAsset(cl.storyboard) ? "" : cl.storyboard;
                const thumb = sbRaw
                  ? `<img class="cr-thumb" src="${coverUrl(current.id, sbRaw)}" alt="" loading="lazy" />`
                  : `<span class="cr-thumb cr-thumb-empty" aria-hidden="true">无图</span>`;
                const visTxt = String(cl.visual || "").replace(/\s+/g, " ").trim();
                const dlgTxt = String(cl.dialogue || "").replace(/\s+/g, " ").trim();
                const summary = visTxt || dlgTxt || (art ? "（无画面描述）" : "还没有首帧，点「生成首帧」");
                const dlgLine = dlgTxt && visTxt ? `<span class="cr-dlg">「${esc(dlgTxt.slice(0, 28))}」</span>` : "";
                return `<button type="button" class="clip-rail-item${on ? " is-on" : ""}${art ? " has-art" : ""}${warn ? " is-noart" : ""}" data-tl-clip="${esc(cl.id)}" aria-current="${on ? "true" : "false"}" title="${esc(`${cl.id} · ${mark} · ${sec}s`)}">
                  <span class="cr-ord">${cl.ord}</span>
                  ${thumb}
                  <span class="cr-body">
                    <span class="cr-top">
                      <span class="cr-id">${esc(cl.id)}</span>
                      <span class="cr-dur muted">${sec}s</span>
                    </span>
                    <span class="cr-sum${warn ? " is-warn" : ""}">${esc(summary.slice(0, 46))}</span>
                    <span class="cr-meta muted">${esc(mark)} · ${start.toFixed(0)}–${tAcc.toFixed(0)}s</span>
                    ${cl.engine_used ? "<span class=\"cr-route-meta muted\">" + esc(cl.engine_used) + (cl.api_id ? "/" + esc(cl.api_id) : "") + (cl.route_reason ? " · " + esc(cl.route_reason) : "") + (cl.cost_actual > 0 ? " · ¥" + cl.cost_actual.toFixed(2) : "") + "</span>" : ""}
                    ${dlgLine}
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
          const routeParts = [];
          if (selected.engine_used) routeParts.push("引擎:" + selected.engine_used);
          if (selected.api_id) routeParts.push("API:" + selected.api_id);
          if (selected.route_reason) routeParts.push("路由:" + selected.route_reason);
          if (selected.cost_actual > 0) routeParts.push("费用:" + selected.cost_actual.toFixed(2));
          const routeHtml = routeParts.length ? "<div class=\"muted\">" + esc(routeParts.join(" · ")) + "</div>" : "";
          return `<figure class="detail-preview-media">
            <video src="${coverUrl(current.id, clipPath)}" controls playsinline preload="metadata"></video>
            <figcaption>成片视频${prov ? ` · ${esc(prov)}` : ""} · ${esc(selected.id)}${routeHtml}</figcaption>
          </figure>`;
        }
        if (renderErr && !sbPath) {
          return `<div class="detail-preview-empty">
            <strong>${esc(selected.id)}</strong>
            <span class="err">${esc(renderErr)}</span>
          </div>`;
        }
        if (sbPath) {
          return `<figure class="detail-preview-media">
            <img src="${coverUrl(current.id, sbPath)}" alt="分镜图" />
            <figcaption>分镜图 · ${esc(selected.id)}${renderErr ? ` · <span class="err">成片未出：${esc(renderErr)}</span>` : ""}</figcaption>
          </figure>`;
        }
        return `<div class="detail-preview-empty">
          <strong>${esc(selected.id)}</strong>
          <span class="muted">还没有首帧：点右下「生成首帧」让 Flux 出图（会自动补分镜→配音→成片）</span>
          ${selected.hasProd ? `<button type="button" class="primary" data-retry="${epn}:${esc(selected.id)}:storyboard">生成首帧</button>` : ""}
        </div>`;
      })();

      const editorHtml = (() => {
        if (!selected) {
          return `<p class="muted">无可编辑切片</p>`;
        }
        const sec = Number(selected.target_sec || 10) || 10;
        const sbReady = isImageAsset(selected.storyboard) || (!!selected.storyboard && !isVideoAsset(selected.storyboard));
        const prodBits = selected.hasProd
          ? `<div class="clip-actions detail-edit-actions clip-lr-actions">
              <button type="button" class="${sbReady ? "ghost" : "primary"}" data-retry="${epn}:${esc(selected.id)}:storyboard" title="${sbReady ? "重绘：用 Flux + IP-Adapter 重新生成这一片的首帧图（换脸前先改「建议」能带进去）" : "生成首帧：这一片还没有图，点它让 Flux 出图（自动补分镜→配音→成片）"}">${sbReady ? "重绘" : "生成首帧"}</button>
              <button type="button" class="ghost" data-retry="${epn}:${esc(selected.id)}:tts" title="TTS：用 CosyVoice2-0.5B（不可用时回退 edge-tts）把「台词」重新合成配音，时长随台词变化">TTS</button>
              <button type="button" class="ghost" data-retry="${epn}:${esc(selected.id)}:render" ${sbReady ? "" : "disabled title=\"还没有分镜图：先点「生成首帧」\""} title="${sbReady ? "成片：首帧 + 配音 → 视频模型出这一片；缺配音会自动先补" : "还没有分镜图，无法出片"}">成片</button>
            </div>
            ${sbReady ? "" : `<p class="muted clip-prereq-hint">该片还没出首帧（Flux）。点「生成首帧」会入队 storyboard→配音→成片；也可直接点「成片」，后端会自动补齐分镜。</p>`}
            <div class="clip-progress" data-clip-progress hidden>
              <div class="clip-progress-track"><div class="clip-progress-bar" style="width:0%"></div></div>
              <div class="clip-progress-meta">
                <span class="clip-progress-pct">0%</span>
                <span class="clip-progress-label"></span>
              </div>
            </div>`
          : "";
        const cont = selected.continuity && typeof selected.continuity === "object" ? selected.continuity : null;
        const walkMetaRows = [
          selected.ptype ? ["表演类型", `${selected.ptype}`] : null,
          selected.walk_stage ? ["走位阶段", selected.walk_stage === "walk" ? "走位走两步" : selected.walk_stage === "arrive" ? "到达中景" : selected.walk_stage === "talk" ? "特写说话" : selected.walk_stage] : null,
          selected.scene_need ? ["走位需求", selected.scene_need] : null,
          selected.shot_size ? ["景别档位", selected.shot_size] : null,
          selected.dialogue_mode ? ["对白模式", selected.dialogue_mode] : null,
          selected.audio_policy ? ["音轨策略", selected.audio_policy] : null,
          selected.voiceover_text ? ["画外音", selected.voiceover_text] : null,
          cont && cont.screen_direction ? ["画面方向", cont.screen_direction] : null,
          cont && (cont.from_shot || cont.to_shot) ? ["衔接镜头", `${cont.from_shot || "—"} → ${cont.to_shot || "—"}`] : null,
          cont && cont.position_match ? ["站位匹配", cont.position_match] : null,
          selected.start_pose_en ? ["起步姿态 start_pose", selected.start_pose_en] : null,
          selected.end_pose_en ? ["到达姿态 end_pose", selected.end_pose_en] : null,
          selected.body_motion_en ? ["动作时间轴", selected.body_motion_en] : null,
        ].filter(Boolean);
        const walkMetaHtml = walkMetaRows.length
          ? `<details class="clip-walk-meta"><summary>走位 / 表演元数据${selected.ptype ? ` · ${esc(selected.ptype)}` : ""}${selected.walk_stage ? ` · ${esc(selected.walk_stage)}` : ""}</summary><dl>${walkMetaRows
              .map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(String(v))}</dd></div>`)
              .join("")}</dl></details>`
          : "";
        return `<article class="detail-editor sp-clip clip-card" data-ep="${epn}" data-clip="${esc(selected.id)}" data-sp-ep="${epn}" data-sp-clip="${esc(selected.id)}">
          <header class="detail-editor-head">
            <span class="clip-ord">#${selected.ord}</span>
            <strong class="clip-id">${esc(selected.id)}</strong>
            <span class="muted clip-status">${esc(clipMediaLabel(selected))} · ${esc(selected.status)}${selected.framing ? ` · ${esc(selected.framing)}` : ""}${selected.walk_stage ? ` · 走位:${esc(selected.walk_stage)}` : ""}</span>
          </header>
          ${walkMetaHtml}
          <div class="clip-lr">
            <div class="clip-lr-main" aria-label="画面台词">
              <label class="sp-field sp-fill sp-fill-visual"><span class="sp-label">画面</span><textarea class="sp-visual detail-visual" rows="6">${esc(selected.visual)}</textarea></label>
              <label class="sp-field sp-fill sp-fill-dialogue"><span class="sp-label">台词</span><textarea class="sp-dialogue detail-dialogue" rows="3">${esc(selected.dialogue)}</textarea></label>
            </div>
            <aside class="clip-lr-side" aria-label="片长建议操作">
              <div class="clip-lr-meta">
                <div class="clip-lr-dur">
                  <span class="sp-label">片长</span>
                  <input class="sp-sec" type="number" min="8" max="12" value="${esc(sec)}" aria-label="片长秒" />
                  <span class="muted">秒</span>
                </div>
                <label class="sp-field clip-lr-note"><span class="sp-label">建议</span><textarea class="sp-note clip-note" rows="2" placeholder="构图、光线、动作…（可先写建议再点右侧按钮）">${esc(selected.note)}</textarea></label>
              </div>
              <div class="clip-lr-actions">
                <button type="button" class="primary" data-sp-act="save" title="保存：把改过的「画面 / 台词 / 片长 / 建议」写回剧本，不动已生成的图，不重新生成">保存</button>
                <button type="button" class="ghost" data-sp-act="expand" title="扩写：只补画面描述（构图、光线、动作、景别、运镜），台词一个字都不改；提示词太短时也用它">扩写</button>
                <button type="button" class="ghost" data-sp-act="rewrite" title="重写：按「建议」里写的意见，让导演重写这一片的画面和台词（必须先填建议）">重写</button>
                ${genEnabled || selected.hasProd ? `<button type="button" class="ghost" data-sp-act="regen" title="再生：保存修改后立刻入队，从首帧起重跑这一片（分镜→配音→成片）">再生</button>` : ""}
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
            ? // 0 片时不能只留一句「尚无切片」，否则点进来是死页：就地生成剧本
              `<button type="button" class="primary" data-gen-script-ep="${epn}">生成本集剧本</button>
               <span class="muted">本集尚无切片（0 片）</span>`
            : `<span class="muted">状态 ${esc(st || "—")}</span>`;
      const assembleBit = prodEp?.assemble
        ? `<a class="button-link ghost" href="${coverUrl(current.id, prodEp.assemble)}" target="_blank" rel="noopener">打开合集</a>`
        : "";

      // 本集剧本：场次大纲 + 各片画面/台词摘要（可折叠）
      const scriptScenes = spEp?.scenes || [];
      let scriptBody = "";
      if (scriptScenes.length) {
        scriptBody = scriptScenes
          .map((sc, si) => {
            const clips = (sc.shots || sc.clips) || [];
            const clipLines = clips.length
              ? `<ol class="ep-script-clips">${clips
                  .map((cl, ci) => {
                    const vis = String(cl.visual || cl.action || cl.prompt || "").trim();
                    const dlg = String(cl.dialogue || "").trim();
                    const vo = String(cl.voiceover_text || "").trim();
                    const cont = cl.continuity && typeof cl.continuity === "object" ? cl.continuity : null;
                    const metaBits = [
                      cl.framing,
                      cl.performance_type,
                      cl.walk_stage ? `走位:${WALK_STAGE_LABEL[cl.walk_stage] || cl.walk_stage}` : "",
                      cl.scene_need,
                      cl.shot_size,
                      cl.target_sec ? `${cl.target_sec}s` : "",
                      cl.dialogue_mode,
                      cl.audio_policy,
                    ].filter(Boolean);
                    const contBits = cont
                      ? [
                          cont.screen_direction ? `方向:${cont.screen_direction}` : "",
                          cont.from_shot ? `承接:${cont.from_shot}` : "",
                          cont.to_shot ? `接续:${cont.to_shot}` : "",
                          cont.position_match ? `站位:${cont.position_match}` : "",
                        ].filter(Boolean)
                      : [];
                    return `<li>
                      <strong>${esc(cl.shot_id || cl.id || `片${ci + 1}`)}</strong>
                      ${metaBits.length ? `<span class="muted"> · ${esc(metaBits.join(" · "))}</span>` : ""}
                      ${contBits.length ? `<div class="ep-script-cont muted">${esc(contBits.join(" ｜ "))}</div>` : ""}
                      <div class="ep-script-vis">${esc(vis || "（无画面）")}</div>
                      ${vo ? `<div class="ep-script-dlg">画外音：「${esc(vo.slice(0, 160))}」</div>` : ""}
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
        scriptBody = `<p class="muted">本集还没有切片：点上方「生成本集剧本」，或回集列表点「切片对镜」按集批量生成（每片 4–8 秒）。</p>`;
      }
      const epSrcHtml = epSource
        ? `<details class="ep-source-panel" ${nClips ? "" : "open"}>
            <summary>本集原文 · ${esc(epSource.length)} 字${epChapters ? ` · 第 ${esc(epChapters)} 章` : ""}</summary>
            <div class="ep-source-body">
              ${
                epSummary || epConflict || epHook
                  ? `<div class="ep-source-meta">
                       ${epSummary ? `<p><b>概要</b><span>${esc(epSummary)}</span></p>` : ""}
                       ${epConflict ? `<p><b>冲突</b><span>${esc(epConflict)}</span></p>` : ""}
                       ${epHook ? `<p><b>钩子</b><span>${esc(epHook)}</span></p>` : ""}
                     </div>`
                  : ""
              }
              <pre class="ep-source-text">${esc(epSource)}</pre>
            </div>
          </details>`
        : `<details class="ep-source-panel is-empty">
            <summary>本集原文 · 缺失</summary>
            <div class="ep-source-body"><p class="muted">这一集没有原文。回「③集解析」重新生成大纲与原文切分。</p></div>
          </details>`;
      const scriptHtml = `<details class="ep-script-panel">
        <summary>本集剧本 · ${esc(scriptScenes.length || 0)} 场 · ${esc(nClips)} 片</summary>
        <div class="ep-script-body">${scriptBody}</div>
      </details>`;

      panel.innerHTML = `
        <div class="video-page video-detail-page">
          <header class="video-detail-head">
            <div class="video-detail-heading">
              <h2 class="video-page-title">第 ${epn} 集${cleanTitle ? ` · ${esc(cleanTitle)}` : ""}</h2>
              <p class="muted video-detail-sub">${esc(nClips)} 片 · ${esc(statusLabel)} · 当前「${esc(
                EP_STEPS[detailPipe.currentIdx] || "规划"
              )}」</p>
              ${detailStepsHtml}
            </div>
            <div class="video-detail-actions row">${actionBits}${assembleBit}</div>
          </header>
          ${epSrcHtml}
          ${scriptHtml}
          <div class="detail-split">
            <aside class="detail-left" aria-label="全部切片">
              ${clipRailHtml}
            </aside>
            <div class="detail-work" style="display:grid;grid-template-columns:minmax(200px,34%) minmax(0,1fr);grid-template-areas:'preview edit';align-items:stretch;min-width:0;min-height:0">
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
    const page = ["draft", "analyze", "purify", "cast", "scenes", "assets", "episode_parse", "scripts", "episodes", "images", "audience", "export"].includes(videoStudioView)
      ? videoStudioView
      : "draft";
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
    const outlineEps = (proj.episode_outline || {}).episodes || [];
    const byOutline = Object.fromEntries(
      outlineEps.map((ep) => [Number(ep.index || 0), ep]).filter(([i]) => i > 0)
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
      const epScript = scriptMapSide.get(i);
      const pipe = epPipelineSteps(prod, sp || (epScript ? { scenes: epScript.scenes } : null));
      const stepLabel = EP_STEPS[pipe.currentIdx] || "规划";
      if (prod && ((prod.clips || []).length || prod.assemble || prod.status === "generating")) {
        const stInfo = clipStatusHint(prod.clips || []);
        listSource.push({
          idx: i,
          title: byOutline[i]?.title || prod.title || sp?.title || `第${i}集`,
          summary: byOutline[i]?.summary || prod.summary || "",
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
      } else if (sp || byOutline[i] || epScript) {
        let scriptN = 0;
        let walkN = 0;
        for (const sc of (sp || epScript)?.scenes || []) {
          for (const sh of (sc.shots || sc.clips) || []) {
            scriptN += 1;
            if (
              ["action_walk_no_dialogue", "action_turn_no_dialogue", "action_stand_sit_no_dialogue"].includes(
                String(sh.performance_type || "")
              )
            ) {
              walkN += 1;
            }
          }
        }
        const n = pipe.spClipN || scriptN;
        const ou = byOutline[i] || {};
        listSource.push({
          idx: i,
          title: ou.title || sp?.title || epScript?.title || `第${i}集`,
          summary: ou.summary || "",
          n,
          done: 0,
          status: n ? "剧本" : "规划",
          assemble: "",
          ready: false,
          clickable: true,
          pipe,
          stepLabel,
          hint: n
            ? `${n} 剧本片${walkN ? ` · 含走位拆镜 ${walkN} 镜` : ""} · 当前「${stepLabel}」`
            : `原文已就绪 · 待切片对镜`,
        });
      } else if (prod) {
        listSource.push({
          idx: i,
          title: byOutline[i]?.title || prod.title || `第${i}集`,
          summary: byOutline[i]?.summary || prod.summary || "",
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
        const ou = byOutline[i] || {};
        listSource.push({
          idx: i,
          title: ou.title || `第${i}集`,
          summary: ou.summary || "",
          n: 0,
          done: 0,
          status: ou.title ? "大纲" : "规划",
          assemble: "",
          ready: false,
          clickable: true,
          pipe,
          stepLabel,
          hint: ou.summary
            ? `${String(ou.summary).slice(0, 80)} · 当前「${stepLabel}」`
            : `按规划占位 · 当前「${stepLabel}」`,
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
            const pendingRef = job.status === "review" ? (job.pending_rel || job.rel || "") : "";
            const showRef = ready ? refs[0] : pendingRef;
            const src = showRef ? coverUrl(current.id, showRef) : "";
            const media = src
              ? `<button type="button" class="cast-thumb ${pendingRef ? "is-pending" : ""}" data-cast-zoom="${esc(showRef)}" data-cast-name="${esc(name)}" title="${pendingRef ? "待人工核对 · 点击放大" : "放大"}" ${jobBusy ? "disabled" : ""}>
                   <img src="${src}" alt="定妆 ${esc(name)}" loading="lazy" />${pendingRef ? `<span class="cast-pending-tag">待人工核对年龄</span>` : ""}</button>`
              : `<div class="cast-thumb cast-thumb-empty"><span>${job.status === "error" ? "生成失败" : jobBusy ? "绘制中…" : "缺定妆"}</span></div>`;
            const pct = Math.max(0, Math.min(100, Number(job.pct) || (jobBusy ? 8 : 0)));
            const progKind = job.status === "error" ? "is-error" : (job.status === "review" ? "is-review" : "is-busy");
            const progress =
              jobBusy || job.status === "error" || job.status === "review"
                ? `<div class="cast-progress ${progKind}" data-cast-progress="${esc(name)}">
                     <div class="cast-progress-track"><div class="cast-progress-bar" style="width:${pct}%"></div></div>
                     <span class="cast-progress-label">${esc(job.message || "")}${job.error ? ` · ${esc(job.error)}` : ""}</span></div>`
                : `<div class="cast-progress" data-cast-progress="${esc(name)}" hidden>
                     <div class="cast-progress-track"><div class="cast-progress-bar" style="width:0%"></div></div>
                     <span class="cast-progress-label"></span></div>`;
            const reviewActions = job.status === "review"
              ? `<div class="row cast-actions cast-review-actions">
                   <button type="button" class="primary" data-cast-review="approve" data-cast-review-name="${esc(name)}">通过入库</button>
                   <button type="button" class="ghost" data-cast-review="reject" data-cast-review-name="${esc(name)}">退回重抽（年龄不符）</button>
                 </div>` : "";
            const gateInfo = job.metrics && Object.keys(job.metrics).length
              ? `脸数 ${job.metrics.faces} · 脸高占比 ${job.metrics.face_h_ratio} · 脸面积 ${job.metrics.face_area_ratio}`
              : "";
            const debugInfo = `<details class="cast-debug">
                <summary>排查信息（实际 Prompt / Seed / Face_ID / Ref）</summary>
                <div class="cast-debug-body">
                  <div><b>年龄阶段：</b>${esc(job.age_stage || c.age_stage || "—")}（${esc(job.role_type || c.role_type || "—")} / ${esc(job.age_range || c.age_range || "—")}）</div>
                  <div><b>Seed：</b><code>${esc(job.seed || c.seed || "")}</code></div>
                  <div><b>Face_ID：</b><code>${esc(job.face_id || c.face_id || "")}</code></div>
                  <div><b>Ref：</b><code>${esc(job.rel || pendingRef || refs[0] || "")}</code></div>
                  ${gateInfo ? `<div><b>硬闸：</b>${esc(gateInfo)}</div>` : ""}
                  <div><b>实际 Prompt：</b><pre>${esc(job.prompt || c.ref_prompt || c.prompt_en || "")}</pre></div>
                </div>
              </details>`;
            const notePrev = esc(c.rework_note || job.note || "");
            return `<article class="cast-card ${jobBusy ? "is-casting" : ""}" data-cast-name="${esc(name)}">
              ${media}
              <div class="cast-meta">
                <strong>${esc(name)}</strong>
                <details class="cast-prompt" data-prompt-kind="character" data-prompt-name="${esc(name)}">
                  <summary>英文定妆 Prompt（可改）</summary>
                  <textarea class="cast-prompt-en" rows="4" spellcheck="false" data-prompt-en ${jobBusy ? "disabled" : ""}>${esc(c.prompt_en || c.ref_prompt || "")}</textarea>
                  <div class="row" style="gap:6px;margin-top:4px;align-items:center">
                    <button type="button" class="ghost" data-prompt-save ${jobBusy ? "disabled" : ""}>保存 Prompt</button>
                    <span class="muted prompt-save-hint" data-prompt-hint></span>
                  </div>
                </details>
                <div class="cast-struct muted">${esc([c.age_stage, c.age_range, c.role_type, c.gender, c.outfit || c.clothing, c.era].filter(Boolean).join(" · "))}</div>
                ${debugInfo}
                <label class="cast-note-label muted">重绘建议<textarea class="cast-note" rows="2" ${jobBusy ? "disabled" : ""}>${notePrev}</textarea></label>
                ${progress}
                ${reviewActions}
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
    const wf = videoState?.workflow || {};
    const wfSteps = (wf.steps || []).map((s) => {
      const mark = s.done ? "✓" : s.current ? "●" : "○";
      return `<li class="wf-step ${s.done ? "is-done" : ""} ${s.current ? "is-current" : ""}"><span>${mark}</span> ${esc(s.label || s.id)}</li>`;
    }).join("");
    const wfBar = wfSteps
      ? `<ol class="wf-modules" aria-label="四模块进度">${wfSteps}</ol>
         <p class="muted">闸门：设定集 ${wf.freezes?.setting_pack ? "已冻" : "未冻"} · 视觉宪法 ${wf.freezes?.visual_constitution ? "已冻" : "未冻"} · 分镜表 ${wf.freezes?.shot_table ? "已冻" : "未冻"}</p>`
      : "";

    if (page === "audience") {
      bodyHtml = `<div class="video-page audience-page">
        ${videoPageHeader("观众市场校验 + 审查后改写（文本旁路 · 不占 H3/Flux 显存）", { backLabel: "返回" })}
        <div id="audience-panel-root"><p class="muted">加载观众校验状态…</p></div>
      </div>`;
    } else if (page === "draft") {
      bodyHtml = `<div class="video-page video-draft-page">
        ${videoPageHeader("短剧底稿（分集表 / 角色 / 场景 / 画幅风格）", { backLabel: "返回书架" })}
        ${wfBar}
        <p class="lede">短剧台只给 short_drama：这里维护分集底稿、角色/场景清单与画幅风格；不走逐章小说正文。保存后依次走 提纯 → 集解析 → 冻结设定 → 定妆 → 逐场剧本确认 → 切片对镜 → 生成合成 → 导出。</p>
        <div class="row video-draft-actions">
          <button type="button" class="primary" data-vpage="purify">下一步：提纯 →</button>
          <button type="button" class="ghost" data-vpage="episode_parse">集解析 →</button>
          <button type="button" class="ghost" data-vpage="scripts">逐场剧本 →</button>
          <button type="button" class="ghost" data-vpage="assets">素材库</button>
          <button type="button" class="ghost" data-vpage="episodes">集列表</button>
          <button type="button" class="ghost" data-vpage="export">导出</button>
        </div>
        ${dramaDraftBodyHtml()}
      </div>`;
    } else if (page === "analyze") {
      const na = proj.novel_analysis || {};
      const chars = na.characters || [];
      const locs = na.locations || [];
      const sum = na.summary || {};
      bodyHtml = `
        <div class="video-page video-analyze-card">
          ${videoPageHeader("①分析小说", { backLabel: "返回" })}
          ${wfBar}
          <p class="lede">模块一前置：用 Qwen 读完全文，抽出世界观、冲突、人物清单、场景清单与 Voice_ID 草稿。确认后再提纯。</p>
          <div class="row" style="gap:8px;flex-wrap:wrap;margin:10px 0">
            <button type="button" class="primary" data-vact="analyze_novel">${na.done ? "重新分析小说" : "开始分析小说"}</button>
            <button type="button" class="ghost" data-vpage="purify" ${na.done ? "" : "disabled"}>下一步：提纯 →</button>
          </div>
          <div class="video-analyze-summary">
            <p><strong>主线</strong>：${esc(sum.logline || "（尚未分析）")}</p>
            <p><strong>基调</strong>：${esc(sum.tone || "—")} · <strong>主角</strong>：${esc(sum.protagonist || "—")}</p>
          </div>
          <div class="section-h">人物清单 · ${chars.length}</div>
          <ul class="video-scene-list">${chars.length ? chars.map((c) => `<li><strong>${esc(c.name || "")}</strong> · ${esc(c.role || "")} · ${esc(c.appearance || "")}</li>`).join("") : "<li class=\"muted\">暂无</li>"}</ul>
          <div class="section-h">场景清单 · ${locs.length}</div>
          <ul class="video-scene-list">${locs.length ? locs.map((l) => `<li><strong>${esc(l.name || "")}</strong> · ${esc(l.note || "")}</li>`).join("") : "<li class=\"muted\">暂无</li>"}</ul>
        </div>`;
    } else if (page === "purify") {
      const srcOutlineEps = (proj.episode_outline?.episodes || []).filter((e) => e && e.index);
      const srcRows = srcOutlineEps
        .map((e) => {
          const chList = (Array.isArray(e.chapters) ? e.chapters : [])
            .map((x) => String(x || "").trim())
            .filter(Boolean);
          return {
            idx: Number(e.index),
            title: String(e.title || ""),
            chapters: chList.join("、"),
            chapterList: chList,
            chars: Number(e.source_char_count || String(e.source_text || "").length || 0),
            head: String(e.source_text || "")
              .split("\n")
              .filter((l) => l && !l.startsWith("## "))
              .join(" ")
              .trim()
              .slice(0, 48),
          };
        })
        .sort((a, b) => a.idx - b.idx);
      const srcGot = srcRows.filter((r) => r.chars > 0);
      const srcTotal = srcGot.reduce((a, r) => a + r.chars, 0);
      const srcShow = srcGot.slice(0, 30);
      const srcSplitHtml = `
        <div class="src-split-card">
          <div class="row between" style="align-items:center;gap:8px;flex-wrap:wrap">
            <div class="section-h" style="margin:0">分集原文切分 · ${esc(srcGot.length)}/${esc(epInputVal)} 集${srcTotal ? ` · ${esc(srcTotal)} 字` : ""}</div>
            <button type="button" class="ghost" data-resplit-src>${srcGot.length ? "重新切分原文" : "预切原文"}（不调模型）</button>
          </div>
          <p class="muted" style="margin:6px 0 10px">
            提纯只锁「集数 × 每集秒数」，<strong>不动正文</strong>；把正文按 章 → 段 → 句 切给各集是「③集解析」做的
            （同一套切分器：不重复、不遗漏、不劈开句子和代码块）。下面就是每集实际分到的原文。
          </p>
          ${
            srcGot.length
              ? `<div class="src-split-table">
                  <div class="src-split-row src-split-head"><span>集</span><span>章节</span><span>字数</span><span>正文首句</span></div>
                  ${srcShow
                    .map(
                      (r) => `<div class="src-split-row">
                        <span class="src-split-idx">E${String(r.idx).padStart(2, "0")}</span>
                        <span class="src-split-chapters">${
                          r.chapterList.length
                            ? r.chapterList.map((c) => `<span class="src-split-chip">${esc(c)}</span>`).join("")
                            : `<span class="muted">—</span>`
                        }</span>
                        <span class="src-split-chars">${esc(r.chars)}</span>
                        <span class="src-split-head-txt">${esc(r.head || "—")}</span>
                      </div>`
                    )
                    .join("")}
                  ${srcGot.length > srcShow.length ? `<p class="muted" style="margin:6px 0 0">还有 ${esc(srcGot.length - srcShow.length)} 集，去「集列表」逐集看。</p>` : ""}
                </div>`
              : `<p class="muted">还没有切分。点右上「预切原文」可以先看每集分到哪几章、多少字（不调用模型）。</p>`
          }
        </div>`;
      bodyHtml = `
        <div class="video-page video-purify-card">
          ${videoPageHeader("提纯 · 规划", { backLabel: "返回短剧台" })}
          <div class="section-h">导演提纯 · 规划</div>
          <p class="video-plan-lead">集数与每集<strong>分钟</strong>分开设置（每集 1–10 分钟，短剧常用 2–3 分钟）。总时长 = 集数 × 每集分钟。本页只保存规划；分集大纲在下一步「集解析」生成。可用「重新调整集数」改到最多 200 集。</p>
          <div class="video-plan-grid">
            <label class="video-plan-field">目标集数
              <input id="v-ep-target" name="episode_count" type="number" min="1" max="200" value="${esc(epInputVal)}" />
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
          ${
            purifyAnalyzeMissing
              ? `<div class="purify-gate-note" id="v-purify-analyze-note">
                  <span>尚未完成「分析小说」。可以先保存规划；进入「集解析」前需要先完成分析小说。</span>
                  <button type="button" class="ghost" data-vpage="analyze">去分析小说 →</button>
                </div>`
              : ""
          }
          <div class="row purify-plan-actions" style="gap:8px;flex-wrap:wrap;margin:8px 0;align-items:center">
            <button type="button" class="primary" data-save-plan id="v-btn-save-plan">保存规划</button>
            <button type="button" class="ghost" id="v-btn-replan" title="修改上方集数或每集分钟，再点「保存规划」">重新调整集数</button>
            <span class="purify-plan-saved muted" id="v-plan-saved-state">${
              proj.episode_count_locked || proj.episode_plan?.user_locked
                ? `已保存：${esc(proj.episode_count_target || proj.episode_count || "—")} 集 × ${esc(Math.max(1, Math.round(Number(proj.episode_sec || 60) / 60)))} 分钟${proj.director_note ? ` · 意见：${esc(String(proj.director_note).slice(0, 60))}` : ""}`
                : "尚未保存规划"
            }</span>
          </div>
          <p class="purify-action-msg" id="v-purify-msg" role="status" hidden></p>
          ${srcSplitHtml}
          <p class="video-ep-stats">
            <strong>${esc(epSuggest)} 集</strong>（已存） · 输入 <strong>${esc(epInputVal)}</strong> 集 · 每集 ${esc(epMinInputVal)} 分钟 · 总 ${esc(totalMinHint)} 分钟
            · 剧本 ${esc(spClipTotal || "—")} 片 · 场次 ${esc(scenes.length)}
            ${review.pass == null ? "" : ` · AI审 ${review.pass ? "通过" : "需留意"}`}
          </p>
          ${purify.logline || screenplay.logline ? `<p class="muted">Logline：${esc(String(purify.logline || screenplay.logline).slice(0, 160))}</p>` : ""}
          ${review.notes ? `<p class="muted">审注：${esc(review.notes)}</p>` : ""}
          ${
            scenes.length
              ? `<ul class="video-scene-list">${scenes
                  .slice(0, 12)
                  .map(
                    (s) =>
                      `<li>${esc(s.id || s.beat_id || "")} ${esc(s.title || s.summary || s.location || "").slice(0, 80)}</li>`
                  )
                  .join("")}</ul>`
              : ""
          }
          <div class="video-confirm-card" style="margin-top:14px">
            <div class="section-h">通过剧本 · 片种/风格/画幅</div>
            <p class="muted">${
              st === "awaiting_script_review"
                ? "确认后生成定妆与集列表；不会自动开拍——请到「集列表」进集再生。"
                : `当前状态 <strong>${esc(st || "—")}</strong> · 可改参数后再次确认。`
            }</p>
            <p class="video-plan-total" id="v-confirm-plan-sync">将按上方规划：<strong id="v-confirm-ep-ro">${esc(epInputVal)}</strong> 集 × <strong id="v-confirm-min-ro">${esc(epMinInputVal)}</strong> 分钟 = 总 <strong id="v-confirm-total-hint">${esc(epInputVal * epMinInputVal)}</strong> 分钟（只读同步，改集数请改上方）</p>
            ${shortSpanHint ? `<p class="muted">${esc(shortSpanHint)}</p>` : ""}
            <div class="row" style="flex-wrap:wrap;gap:8px;margin-top:8px">
              <label>片种
                <select id="v-video-kind" style="margin-left:6px">
                  <option value="short_drama"${kindDef === "short_drama" ? " selected" : ""}>短剧场次</option>
                  <option value="trailer"${kindDef === "trailer" ? " selected" : ""}>预告片</option>
                  <option value="recap"${kindDef === "recap" ? " selected" : ""}>剧情速览</option>
                  <option value="highlight"${kindDef === "highlight" ? " selected" : ""}>高光混剪</option>
                </select>
              </label>
              <label>风格
                <select id="v-style" style="margin-left:6px">
                  <option value="live"${styleDef === "live" ? " selected" : ""}>真人</option>
                  <option value="3d"${styleDef === "3d" ? " selected" : ""}>3D</option>
                  <option value="anime"${styleDef === "anime" ? " selected" : ""}>动漫</option>
                  <option value="comic"${styleDef === "comic" ? " selected" : ""}>漫画</option>
                  <option value="ink"${styleDef === "ink" ? " selected" : ""}>水墨</option>
                </select>
              </label>
              <label>画幅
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
            </div>
            <div class="row" style="gap:8px;flex-wrap:wrap;margin-top:10px">
              <button type="button" class="primary purify-next-btn" data-vpage="episode_parse">下一步：集解析 →</button>
              ${
                purifyAnalyzeMissing
                  ? `<span class="muted purify-next-hint">需先完成「分析小说」</span>`
                  : !(proj.episode_count_locked || proj.episode_plan?.user_locked)
                    ? `<span class="muted purify-next-hint">需先点上方「保存规划」</span>`
                    : ""
              }
            </div>
          </div>
        </div>`;
    } else if (page === "cast") {
      bodyHtml = `
        <div class="video-page video-cast-card">
          ${videoPageHeader("④人物定妆入库", { backLabel: "返回集解析" })}
          <div class="row between cast-top-bar" style="align-items:center;gap:8px;flex-wrap:wrap">
            <div class="section-h" style="margin:0">定妆 / 场景 BG · ${esc(castChars.length)} 人 · 缺 ${esc(castMissing.length)}</div>
            <div class="row" style="gap:8px;flex-wrap:wrap">
              <button type="button" class="primary" data-cast-ref-all-missing>补全缺失定妆</button>
              <button type="button" class="ghost" data-cast-ref-all-force>全部重绘定妆</button>
              <button type="button" class="ghost" data-manual-char-toggle="cast">+ 手动添加角色</button>
              <button type="button" class="primary" data-vpage="scenes">下一步：场景入库 →</button>
            </div>
          </div>
          <p class="muted">定妆主路径 Flux 直调；有人脸参考时 SDXL+IP 锁脸。生成集时自动引用。</p>
          <div class="cast-style-bar">
            <span class="css-k">画风</span><strong>${esc(styleLabel)}</strong>
            <span class="css-k">画幅</span><span>${esc(aspectLabel)}</span>
            <span class="css-k">分辨率</span><span>${esc(rend.resolution || "720p")}</span>
            <span class="cast-style-note">重绘会按当前画风重画；旧图若画风不一致，不会被当成锁脸参考图。</span>
          </div>
          ${castTaskFlowHtml(castJobs)}
          <div class="cast-grid">${castCards}</div>
        </div>`;
    } else if (page === "scenes") {
      const locs = proj.locks?.locations || [];
      const bgLib = proj.bg_library || {};
      const bgN = Object.keys(bgLib).length;
      const realN = locs.filter((l) => (l.ref_images_ready || l.ref_images || []).length && !l.ref_placeholder).length;
      const phN = locs.filter((l) => (l.ref_images_ready || l.ref_images || []).length && l.ref_placeholder).length;
      const missN = locs.filter((l) => !(l.ref_images_ready || l.ref_images || []).length).length;
      const doneN = locs.length - missN;
      const allReady = locs.length > 0 && missN === 0;
      const providerLabel = (l) => {
        const p = String(l.ref_provider || "").toLowerCase();
        if (!p) return "已入库";
        if (p.includes("placeholder")) return "占位图";
        if (p.includes("flux")) return "Flux";
        if (p.includes("sdxl")) return "SDXL";
        return p;
      };
      const locCards = locs.length
        ? locs
            .map((l) => {
              const name = l.name || "";
              const refs = l.ref_images_ready || l.ref_images || [];
              const has = refs.length > 0;
              const isPh = has && !!l.ref_placeholder;
              const src = has ? coverUrl(current.id, refs[0]) : "";
              const chips = [
                l.lighting ? `光 ${l.lighting}` : "",
                l.time_of_day ? l.time_of_day : "",
                l.mood ? l.mood : "",
              ].filter(Boolean);
              const media = has
                ? `<button type="button" class="scene-thumb" data-scene-zoom="${esc(refs[0])}" data-scene-name="${esc(name)}" title="点击放大">
                     <img src="${src}" alt="场景 ${esc(name)}" loading="lazy" />
                     <span class="scene-badge ${isPh ? "is-warn" : "is-real"}">${esc(providerLabel(l))}</span>
                   </button>`
                : `<div class="scene-thumb scene-thumb-empty"><span>缺场景图</span></div>`;
              return `<article class="scene-card ${isPh ? "is-placeholder" : ""}" data-scene-name="${esc(name)}">
                ${media}
                <div class="scene-meta">
                  <div class="scene-title">
                    <strong>${esc(name || "(未命名场景)")}</strong>
                    <span class="scene-id">${esc(l.scene_id || l.scene_key || l.id || l.bg_key || "")}</span>
                  </div>
                  ${chips.length ? `<div class="scene-chips">${chips.map((c) => `<span class="scene-chip">${esc(c)}</span>`).join("")}</div>` : ""}
                  <details class="cast-prompt" data-prompt-kind="location" data-prompt-name="${esc(name)}">
                    <summary>英文空镜 Prompt（可改）</summary>
                    <textarea class="cast-prompt-en" rows="4" spellcheck="false" data-prompt-en>${esc(l.prompt_en || l.ref_prompt || "")}</textarea>
                    <div class="row" style="gap:6px;margin-top:4px;align-items:center">
                      <button type="button" class="ghost" data-prompt-save>保存 Prompt</button>
                      <span class="muted prompt-save-hint" data-prompt-hint></span>
                    </div>
                  </details>
                  <div class="row scene-actions">
                    <button type="button" class="ghost" data-scene-regen="${esc(name)}">${has ? "重绘此场景" : "生成此场景"}</button>
                    <button type="button" class="ghost" data-scene-copy="${esc(name)}">复制 Prompt</button>
                  </div>
                </div>
              </article>`;
            })
            .join("")
        : `<p class="muted">尚无场景清单。请先完成集解析与人物入库。</p>`;
      const alert =
        phN > 0
          ? `<div class="scene-alert">
               <strong>⚠ 有 ${phN} 张是占位色块</strong>
               <span>本机没有可用的图像后端（Flux / SDXL / ComfyUI 均未就绪），入库只写了一张纯色 PNG。当前这些 BG 不能当视觉宪法用：要么接通图像模型后点「重绘」，要么继续往下走但首帧会是色块。</span>
             </div>`
          : missN > 0
            ? `<div class="scene-alert is-info"><strong>还有 ${missN} 个场景没图</strong><span>点卡片上的「生成此场景」或上方「补齐缺失场景」。</span></div>`
            : locs.length
              ? `<div class="scene-alert is-ok"><strong>✓ 全部场景已入库</strong><span>BG 已锁定，可进入切片对镜。</span></div>`
              : "";
      bodyHtml = `
        <div class="video-page video-scenes-card">
          ${videoPageHeader("⑤场景入库", { backLabel: "返回人物" })}
          ${wfBar}
          <p class="lede">模块二：按场景清单用 Flux 生成空镜 BG（empty scene, no humans），锁定 Scene_ID。未做完禁止切片。</p>
          <div class="scene-stats">
            <div class="scene-stat"><b>${esc(locs.length)}</b><span>场景</span></div>
            <div class="scene-stat is-ok"><b>${esc(realN)}</b><span>真实图</span></div>
            <div class="scene-stat ${phN ? "is-warn" : ""}"><b>${esc(phN)}</b><span>占位图</span></div>
            <div class="scene-stat ${missN ? "is-bad" : ""}"><b>${esc(missN)}</b><span>缺图</span></div>
          </div>
          <div class="scene-progress" title="入库进度 ${esc(doneN)}/${esc(locs.length)}">
            <div class="scene-progress-bar" style="width:${locs.length ? Math.round((doneN / locs.length) * 100) : 0}%"></div>
          </div>
          ${alert}
          <div class="row" style="gap:8px;flex-wrap:wrap;margin:10px 0">
            <button type="button" class="primary" data-scene-run="${phN ? "placeholder" : missN ? "missing" : "all"}">${
              phN
                ? `重绘占位场景（${phN}）`
                : missN
                  ? `补齐缺失场景（${missN}）`
                  : `全部重绘（${locs.length}）`
            }</button>
            ${
              phN || missN
                ? `<button type="button" class="ghost" data-scene-run="all">全部重绘</button>`
                : ""
            }
            <button type="button" class="ghost" data-vpage="episodes" ${allReady ? "" : "disabled"} title="${allReady ? "" : "还有场景没图"}">下一步：切片对镜 →</button>
          </div>
          <p class="muted">已入库 BG：${esc(bgN)} · 场景条目：${esc(locs.length)}</p>
          <div class="scene-grid">${locCards}</div>
        </div>`;
    } else if (page === "episode_parse") {
      const outline = proj.episode_outline || {};
      const oeps = outline.episodes || [];
      const parseDone = !!outline.done && oeps.length > 0;
      const chars = (() => {
        const list = [...(purify.characters || [])];
        const seen = new Set(list.map((c) => (c?.name || "").trim()));
        // 冻结后 locks 里的角色（含后续手动补充）也展示出来
        for (const c of proj.locks?.characters || []) {
          if (!(c?.manual || c?.source === "manual")) continue;
          const nm = (c?.name || "").trim();
          if (nm && !seen.has(nm)) {
            seen.add(nm);
            list.push(c);
          }
        }
        return list;
      })();
      const locs = purify.locations || (purify.scenes || []).map((s) => ({ name: s.location || s.title, visual: s.visual || s.action || "" }));
      const frozen = !!wf.freezes?.setting_pack;
      const rows = oeps
        .map(
          (e) => `<tr>
            <td>第 ${esc(e.index)} 集</td>
            <td>${esc(e.title || "")}</td>
            <td>${esc(e.target_sec || "")} 秒</td>
            <td>${esc(e.summary || e.core_conflict || "")}</td>
            <td>${esc(e.hook || "")}</td>
            <td>${esc((e.chapters || []).join("、"))}</td>
          </tr>`
        )
        .join("");
      const charList = chars.length
        ? `<div class="prompt-cards">${chars
            .map((c) =>
              promptBoxHtml({
                kind: "character",
                name: c.name || "",
                meta: [c.role, c.gender, c.age_range].filter(Boolean).join(" · "),
                zh: c.appearance || c.description_en || "",
                en: c.prompt_en || c.description_en || "",
              })
            )
            .join("")}</div>`
        : `<p class="muted">尚无角色清单</p>`;
      const locList = locs.length
        ? `<div class="prompt-cards">${locs
            .map((l) =>
              promptBoxHtml({
                kind: "location",
                name: l.name || l.location || "",
                meta: [l.lighting, l.time_of_day].filter(Boolean).join(" · "),
                zh: l.visual || "",
                en: l.prompt_en || l.ref_prompt || "",
              })
            )
            .join("")}</div>`
        : `<p class="muted">尚无场景清单</p>`;
      bodyHtml = `
        <div class="video-page video-episode-parse-card">
          ${videoPageHeader("③集解析（大纲 · 主资产 · 原文切分）", { backLabel: "返回提纯" })}
          ${wfBar}
          <p class="lede">提纯之后 · 剧本提取师：①按目标集数生成大纲 ②从大纲提取主要角色/场景 ③原文切成 N 份。确认清单后冻结，再进定妆。不拆镜头。</p>
          <div class="row" style="gap:8px;flex-wrap:wrap;margin:10px 0">
            <button type="button" class="primary" data-vact="episode_parse">${parseDone ? "重新集解析" : "开始集解析"}</button>
            ${
              frozen
                ? `<button type="button" class="freeze-big-btn freeze-inline is-frozen" data-vpage="cast">✅ 设定已冻结 · 进入定妆 →</button>`
                : `<button type="button" class="freeze-big-btn freeze-inline" data-vact="confirm" ${parseDone ? "" : "disabled"} title="${parseDone ? "确认下方角色清单与场景清单后冻结；冻结前不能生成定妆图" : "完成集解析后才能冻结设定"}">🔒 冻结设定，进入定妆 →</button>`
            }
            <button type="button" class="ghost" data-vpage="scripts" ${parseDone ? "" : "disabled"} title="${parseDone ? "" : "需先完成集解析"}">下一步：逐场剧本 →</button>
            <button type="button" class="ghost" data-vpage="cast" ${frozen ? "" : "disabled"} title="${frozen ? "" : "需先冻结设定"}">下一步：人物入库 →</button>
            <button type="button" class="ghost" data-vpage="episodes" ${parseDone ? "" : "disabled"}>查看集列表</button>
            <button type="button" class="ghost" data-prompt-save-all ${parseDone ? "" : "disabled"}>保存全部提示词</button>
          </div>
          ${
            frozen
              ? ""
              : `<p class="muted" style="margin:-4px 0 10px">${parseDone ? "确认下方角色清单与场景清单后点上方「🔒 冻结设定，进入定妆 →」；冻结前不能生成定妆图。" : "完成集解析后才能冻结设定。"}</p>`
          }
          <div class="section-h">分集大纲（${esc(oeps.length)} 集）</div>
          ${
            oeps.length
              ? `<table class="episode-outline-table"><thead><tr><th>集</th><th>标题</th><th>时长</th><th>摘要/冲突</th><th>结尾钩子</th><th>章节</th></tr></thead><tbody>${rows}</tbody></table>`
              : `<p class="muted">尚无分集大纲。提纯保存规划后，在本页点「开始集解析」。</p>`
          }
          <div class="section-h" style="margin-top:14px">角色清单（确认闸）</div>
          ${charList}
          ${parseDone ? manualAddCharacterHtml("parse") : ""}
          <div class="section-h" style="margin-top:14px">场景清单（确认闸）</div>
          ${locList}
        </div>`;
    } else if (page === "scripts") {
      const outline = proj.episode_outline || {};
      const oeps = outline.episodes || [];
      const parseDone = !!outline.done && oeps.length > 0;
      const scriptsList = (proj.episode_scripts || []).filter((x) => x && typeof x === "object");
      const byEp = new Map(scriptsList.map((x) => [Number(x.episode) || 0, x]));
      const draftEps = ((proj.short_drama || {}).episodes || []).filter((x) => x && typeof x === "object");
      const draftByEp = new Map(draftEps.map((x) => [Number(x.index) || 0, x]));
      const epN = Math.max(1, Math.min(200, epSuggest || oeps.length || draftEps.length || 1));
      if (!videoScriptEp || Number(videoScriptEp) < 1 || Number(videoScriptEp) > epN) {
        let pick = 1;
        for (let i = 1; i <= epN; i += 1) {
          const sc = byEp.get(i);
          if (!(sc && Array.isArray(sc.scenes) && sc.scenes.length && sc.confirmed)) {
            pick = i;
            break;
          }
        }
        videoScriptEp = pick;
      }
      const epIdx = Number(videoScriptEp);
      const cur = byEp.get(epIdx) || null;
      const draftEp = draftByEp.get(epIdx) || null;
      const epsForList = oeps.length
        ? oeps
        : draftEps.length
        ? draftEps.map((e) => ({ index: e.index, title: e.title || `第${e.index}集`, summary: e.core || e.summary || "" }))
        : Array.from({ length: epN }, (_, i) => ({ index: i + 1, title: `第${i + 1}集`, summary: "" }));
      const scriptPill = (sc) => {
        if (!sc || !Array.isArray(sc.scenes) || !sc.scenes.length) return `<span class="ep-pill">未生成</span>`;
        if (sc.confirmed) return `<span class="ep-pill is-ok">已确认</span>`;
        return `<span class="ep-pill is-warn">${sc.stale ? "设定已改·待重确认" : "待确认"}</span>`;
      };
      const confirmedN = epsForList.filter((e) => {
        const sc = byEp.get(Number(e.index));
        return !!(sc && Array.isArray(sc.scenes) && sc.scenes.length && sc.confirmed);
      }).length;
      const PTYPES = [
        ["dialogue_closeup", "特写说话"],
        ["dialogue_small_action", "中景说话+小动作"],
        ["multi_dialogue_small_action", "多人同框说话"],
        ["reaction_silent", "无台词反应"],
        ["action_no_dialogue", "无台词动作"],
        ["action_walk_no_dialogue", "走位·行走"],
        ["action_turn_no_dialogue", "走位·转身"],
        ["action_stand_sit_no_dialogue", "状态·坐姿/站姿"],
        ["dialogue", "对白（旧）"],
        ["action", "动作（旧）"],
        ["silent_action", "无声动作（旧）"],
        ["reaction", "反应（旧）"],
        ["group", "群像（旧）"],
        ["monologue", "独白（旧）"],
        ["voiceover", "旁白（旧）"],
      ];
      const WALK_PT = new Set([
        "action_walk_no_dialogue",
        "action_turn_no_dialogue",
        "action_stand_sit_no_dialogue",
      ]);
      const SCENE_NEED_OPTS = [
        ["", "（非走位）"],
        ["walk_in", "入画 walk_in"],
        ["walk_out", "出画 walk_out"],
        ["cross_screen", "横穿 cross_screen"],
        ["stand_up_sit_down", "坐姿/站姿状态 stand_up_sit_down"],
        ["turn_around", "原地转身 turn_around"],
        ["multi_blocking", "多走位 multi_blocking"],
      ];
      const SHOT_SIZE_OPTS = [
        ["", "（默认）"],
        ["medium_full", "中全景 medium_full"],
        ["full_body", "全景 full_body"],
      ];
      const DIALOGUE_MODE_OPTS = [
        ["", "（自动）"],
        ["none", "无对白 none"],
        ["offscreen_voiceover", "画外音 offscreen_voiceover"],
        ["on_screen", "同屏口型 on_screen"],
      ];
      const AUDIO_POLICY_OPTS = [
        ["", "（自动）"],
        ["pinned_fitted", "钉扎配音 pinned_fitted"],
        ["discard_h3_mux_fitted_voiceover", "丢弃H3+画外音"],
        ["discard_h3_mux_ambient_bgm", "丢弃H3+环境音"],
        ["discard_h3_mux_silence", "丢弃H3+静音"],
      ];
      const SCREEN_DIR_OPTS = [
        ["", "（自动）"],
        ["left_to_right", "左→右"],
        ["right_to_left", "右→左"],
        ["toward_center", "向中心"],
        ["away_from_center", "离中心"],
        ["in_place", "原地"],
      ];
      const optList = (base, cur) => {
        const v = String(cur || "");
        if (v && !base.some(([x]) => x === v)) return [[v, v], ...base];
        return base;
      };
      const optsHtml = (list, cur) =>
        list
          .map(([v, lab]) => `<option value="${esc(v)}"${String(cur || "") === v ? " selected" : ""}>${esc(lab)}</option>`)
          .join("");
      const layoutVal = (v) => (Array.isArray(v) ? v.join("；") : String(v || ""));
      const sceneEditorHtml =
        cur && Array.isArray(cur.scenes) && cur.scenes.length
          ? cur.scenes
              .map((sc, si) => {
                const ptype = sc.performance_type || sc.shots?.[0]?.performance_type || "dialogue";
                return `<div class="script-scene" data-ss-scene="${si}">
                  <div class="script-scene-head">
                    <strong>第${si + 1}场</strong>
                    <input class="script-in" data-ss-scene-field="title" value="${esc(sc.title || "")}" placeholder="场标题" />
                    <input class="script-in" data-ss-scene-field="location" value="${esc(sc.location || "")}" placeholder="场景/地点" />
                    <input class="script-in" data-ss-scene-field="time_of_day" value="${esc(sc.time_of_day || "")}" placeholder="时间（日/夜/晨…）" />
                    <input type="hidden" data-ss-scene-field="summary" value="${esc(sc.summary || "")}" />
                  </div>
                  <div class="script-scene-meta">
                    <label>情绪基调<input class="script-in" data-ss-scene-field="emotion" value="${esc(sc.emotion || "")}" /></label>
                    <label>环境音<input class="script-in" data-ss-scene-field="ambient_sfx" value="${esc(sc.ambient_sfx || "")}" /></label>
                    <label>多人站位<input class="script-in" data-ss-scene-field="composition_layout" value="${esc(layoutVal(sc.composition_layout))}" /></label>
                  </div>
                  ${(sc.shots || [])
                    .map((sh, hi) => {
                      const pt = String(sh.performance_type || ptype || "dialogue");
                      const isWalk = WALK_PT.has(pt);
                      const opts = optList(PTYPES, pt);
                      const shId = String(sh.shot_id || sh.id || "");
                      const walkStage = String(sh.walk_stage || "");
                      const cont = sh.continuity && typeof sh.continuity === "object" ? sh.continuity : {};
                      const walkBadge = walkStage
                        ? `<span class="ep-pill">${esc(WALK_STAGE_LABEL[walkStage] || walkStage)}</span>`
                        : "";
                      return `<div class="script-shot" data-ss-shot="${hi}" data-shot-id="${esc(shId)}" data-walk-stage="${esc(walkStage)}" data-walk-split="${sh.walk_progression_split ? "1" : "0"}">
                        <div class="script-shot-head">
                          <div class="script-shot-title">
                            <strong>#${hi + 1}${shId ? ` · ${esc(shId)}` : ""}</strong>
                            <span class="ep-pill">${esc(sh.framing || "中景")}</span>
                            ${walkBadge}
                          </div>
                          <div class="script-shot-controls">
                            <label class="script-duration">时长（秒）<input class="script-num" type="number" min="${isWalk ? 2 : 4}" max="${isWalk ? 4 : 8}" step="0.5" data-ss-field="target_sec" value="${esc(sh.target_sec ?? (isWalk ? 3 : 6))}" /></label>
                            <label class="script-ptype">表演类型
                              <select class="script-in" data-ss-field="performance_type" title="${esc(pt)}">${opts
                                .map(([v, lab]) => `<option value="${esc(v)}"${pt === v ? " selected" : ""}>${esc(lab)} (${esc(v)})</option>`)
                                .join("")}</select>
                            </label>
                            <label>对口型角色<input class="script-in" data-ss-field="lipsync_target" value="${esc(sh.lipsync_target || "")}" placeholder="角色名，留空自动取说话人" /></label>
                            <label class="check-row"><input type="checkbox" data-ss-field="needs_lipsync" ${sh.needs_lipsync ? "checked" : ""} />需要对口型</label>
                          </div>
                        </div>
                        <div class="script-shot-grid">
                          <label>角色（逗号分隔）<input class="script-in" data-ss-field="cast" value="${esc((sh.cast || []).join("，"))}" /></label>
                          <label>说话人（逗号分隔）<input class="script-in" data-ss-field="speakers" value="${esc((sh.speakers || []).join("，"))}" /></label>
                          <label>倾听人（逗号分隔）<input class="script-in" data-ss-field="listeners" value="${esc((sh.listeners || []).join("，"))}" /></label>
                          <label>情绪状态<input class="script-in" data-ss-field="emotion_state" value="${esc(sh.emotion || sh.emotion_state || "")}" /></label>
                          <label>环境音<input class="script-in" data-ss-field="ambient_sfx" value="${esc(sh.ambient_sfx || sc.ambient_sfx || "")}" /></label>
                        </div>
                        <div class="script-shot-grid script-grid-2">
                          <label>走位需求 scene_need<select class="script-in" data-ss-field="scene_need">${optsHtml(optList(SCENE_NEED_OPTS, sh.scene_need), sh.scene_need)}</select></label>
                          <label>景别档位 shot_size<select class="script-in" data-ss-field="shot_size">${optsHtml(optList(SHOT_SIZE_OPTS, sh.shot_size), sh.shot_size)}</select></label>
                          <label>对白模式 dialogue_mode<select class="script-in" data-ss-field="dialogue_mode">${optsHtml(optList(DIALOGUE_MODE_OPTS, sh.dialogue_mode), sh.dialogue_mode)}</select></label>
                          <label>音轨策略 audio_policy<select class="script-in" data-ss-field="audio_policy">${optsHtml(optList(AUDIO_POLICY_OPTS, sh.audio_policy), sh.audio_policy)}</select></label>
                        </div>
                        <label>台词<textarea class="script-ta" rows="2" data-ss-field="dialogue">${esc(sh.dialogue || "")}</textarea></label>
                        <label>画外音 voiceover_text<textarea class="script-ta" rows="2" data-ss-field="voiceover_text">${esc(sh.voiceover_text || "")}</textarea></label>
                        <label>画面 / 动作描述（中文）<textarea class="script-ta" rows="2" data-ss-field="visual">${esc(sh.visual || "")}</textarea></label>
                        <div class="script-shot-grid">
                          <label>起势动作 start_pose_en<input class="script-in" data-ss-field="start_pose_en" value="${esc(sh.start_pose_en || "")}" /></label>
                          <label>到达姿态 end_pose_en<input class="script-in" data-ss-field="end_pose_en" value="${esc(sh.end_pose_en || "")}" /></label>
                          <label>连续动作 body_motion_en<input class="script-in" data-ss-field="body_motion_en" value="${esc(sh.body_motion_en || "")}" /></label>
                          <label>机位 camera_motion_en<input class="script-in" data-ss-field="camera_motion_en" value="${esc(sh.camera_motion_en || "")}" /></label>
                          <label>站位 composition_layout<input class="script-in" data-ss-field="composition_layout" value="${esc(layoutVal(sh.composition_layout || sc.composition_layout))}" /></label>
                        </div>
                        <div class="script-shot-grid script-cont-grid">
                          <label>画面方向 screen_direction<select class="script-in" data-ss-cont="screen_direction">${optsHtml(optList(SCREEN_DIR_OPTS, cont.screen_direction), cont.screen_direction)}</select></label>
                          <label>承接镜头 from_shot<input class="script-in" data-ss-cont="from_shot" value="${esc(cont.from_shot || "")}" /></label>
                          <label>接续镜头 to_shot<input class="script-in" data-ss-cont="to_shot" value="${esc(cont.to_shot || "")}" /></label>
                          <label>站位匹配 position_match<input class="script-in" data-ss-cont="position_match" value="${esc(cont.position_match || "")}" /></label>
                        </div>
                      </div>`;
                    })
                    .join("")}
                </div>`;
              })
              .join("")
          : `<p class="muted">点「生成逐场剧本」生成本集约 ${esc(epSecDef)} 秒逐场稿；生成后可逐场/逐镜编辑再人工确认。</p>`;
      const draftScenes = draftEp && Array.isArray(draftEp.scenes) ? draftEp.scenes : [];
      const draftSyncHtml = draftEp
        ? `<details class="script-draft-sync" open>
            <summary class="row between" style="align-items:center;gap:8px;flex-wrap:wrap">
              <strong>📖 分集底稿逐场（与对话卡片模式同一 project.json 真源，编辑同步）</strong>
              <span class="ep-pill">${esc(draftScenes.length)} 场</span>
              <span class="ep-pill">${esc(draftEp.duration || draftEp.target_sec || epSecDef)}s</span>
              <span class="ep-pill">旁白 ${esc(draftScenes.reduce((n, s) => n + ((s.voiceover || []).length || (s.narration || []).length || 0), 0))} · 短句 ${esc(draftScenes.reduce((n, s) => n + ((s.dialogue || s.dialogues || []).length), 0))}</span>
              ${draftEp.validation && draftEp.validation.ok === false ? `<span class="ep-pill is-warn">⛔ 解析校验标红 ${esc((draftEp.validation.errors || []).length)} 项</span>` : `<span class="ep-pill is-ok">解析完整</span>`}
            </summary>
            <p class="muted" style="margin:8px 0 10px">核心：${esc(draftEp.core || draftEp.core_conflict || "—")} · 钩子：${esc(draftEp.hook || "—")}</p>
            <div class="sd-draft-list" style="display:grid;gap:8px">
            ${draftScenes
              .map((sc) => {
                const dsp = sc.dialogue || sc.dialogues || [];
                const voArr = sc.voiceover || [];
                const voText = voArr.length
                  ? voArr.map((v) => (typeof v === "string" ? v : v.text || "")).filter(Boolean).join("\n")
                  : (sc.narration || []).join("\n");
                const dlgText = dsp
                  .map((d) => (typeof d === "string" ? d : d.speaker ? `${d.speaker}：${d.text || ""}` : d.text || ""))
                  .join("\n");
                const acts = (sc.actions || sc.action || []).join("\n");
                const vis = Array.isArray(sc.visual) ? sc.visual.join("\n") : sc.visual || "";
                return `<details class="script-scene" data-ss-draft-scene="${esc(sc.scene_no)}">
                  <summary><strong>第${esc(sc.scene_no)}场 · ${esc(sc.scene_title || sc.title || "场景")}</strong>
                    <span class="ep-pill">${esc(sc.location || "未定地点")}</span>
                    <span class="ep-pill">${esc(sc.time || sc.time_of_day || "时段未定")}</span>
                    <span class="ep-pill">旁白 ${esc(voText ? voText.split("\n").length : 0)} · 短句 ${esc(dsp.length)} · 道具 ${esc((sc.props || []).length)}</span>
                  </summary>
                  <div style="display:grid;gap:8px;margin-top:8px">
                    <div class="script-scene-head">
                      <label>场名<input class="script-in" data-ss-draft-field="scene_title" value="${esc(sc.scene_title || sc.title || "")}" /></label>
                      <label>地点<input class="script-in" data-ss-draft-field="location" value="${esc(sc.location || "")}" /></label>
                      <label>时段<input class="script-in" data-ss-draft-field="time" value="${esc(sc.time || sc.time_of_day || "")}" /></label>
                    </div>
                    <label>画面 visual<textarea class="script-ta" rows="3" data-ss-draft-field="visual">${esc(vis)}</textarea></label>
                    <label>动作 actions（每行一条）<textarea class="script-ta" rows="3" data-ss-draft-field="actions">${esc(acts)}</textarea></label>
                    <label>旁白 voiceover（offscreen_voiceover / needs_lipsync=false / 严格保留原文）<textarea class="script-ta" rows="2" data-ss-draft-field="voiceover">${esc(voText)}</textarea></label>
                    <label>同屏短句 dialogue（角色：台词 → onscreen_dialogue / needs_lipsync=true）<textarea class="script-ta" rows="3" data-ss-draft-field="dialogue">${esc(dlgText)}</textarea></label>
                    <div class="script-scene-head">
                      <label>道具 props<input class="script-in" data-ss-draft-field="props" value="${esc((sc.props || []).join("、"))}" /></label>
                      <label>连续性<input class="script-in" data-ss-draft-field="continuity" value="${esc((sc.continuity || []).join("；"))}" /></label>
                      <label>合规边界<input class="script-in" data-ss-draft-field="compliance_notes" value="${esc((sc.compliance_notes || sc.compliance || []).join("；"))}" /></label>
                    </div>
                    <div class="cm-actions">
                      <button type="button" class="primary" data-ss-draft-save="${esc(sc.scene_no)}">保存本场（写回同一 project.json）</button>
                    </div>
                  </div>
                </details>`;
              })
              .join("")}
            </div>
          </details>`
        : "";
      const allConfirmed = confirmedN === epsForList.length && epsForList.length > 0;
      bodyHtml = `<div class="video-page video-scripts-card">
        ${videoPageHeader("③½单集逐场剧本（人工确认后才可切片对镜）", { backLabel: "返回集解析" })}
        ${wfBar}
        <p class="lede">集解析后、切片对镜前：按约 ${esc(epSecDef)} 秒生成逐场剧本，必须包含台词、说话人与倾听人、角色起势/连续动作、多人左中右站位、情绪状态与环境音。走位镜头（walk_in / walk_out / turn_around）自动拆成「中全景走 1–2 步停住(2–4s) → 中景到达/停住 → 特写说话/反应(有台词才拆)」；stand_up_sit_down 按“已坐稳/已站定”的稳定状态镜头出片（只做小幅自然微动作 + 画外音，不做完整起坐过渡）。所有走位镜头带 scene_need / shot_size / start_pose_en / end_pose_en / continuity / audio_policy。人工确认后切片对镜会硬继承 performance_type / body_motion_en / speakers / listeners / composition_layout / needs_lipsync / lipsync_target 及全部走位字段。</p>
        ${!parseDone ? `<p class="muted">当前未完成集解析：下方仍同步显示分集底稿逐场原文（不压缩）；集解析/生成逐场分镜仍被闸门锁定。</p>` : ""}
        <div class="script-summary-row">
          <span class="ep-pill">共 ${epsForList.length} 集</span>
          <span class="ep-pill ${allConfirmed ? "is-ok" : "is-warn"}">已确认 ${confirmedN}/${epsForList.length}</span>
          <button type="button" class="ghost" data-vpage="episode_parse">← 回集解析</button>
          <button type="button" class="primary" data-vpage="episodes" ${allConfirmed ? "" : "disabled"} title="${allConfirmed ? "" : "需所有集逐场剧本生成并人工确认后才能切片对镜"}">下一步：切片对镜 →</button>
        </div>
        <div class="script-layout">
          <aside class="script-ep-list" aria-label="选集">
            ${epsForList
              .map((e) => {
                const i = Number(e.index);
                const sc = byEp.get(i);
                const epTitle = (oeps.find((x) => Number(x.index) === i) || byEp.get(i) || {}).title || "";
                return `<button type="button" class="script-ep-item${i === epIdx ? " is-on" : ""}" data-ss-ep="${i}">
                  <span class="script-ep-no">第${i}集</span>
                  <span class="script-ep-title">${esc(epTitle)}</span>
                  ${scriptPill(sc)}
                </button>`;
              })
              .join("")}
          </aside>
          <section class="script-editor">
            <div class="script-editor-head">
              <strong>第${epIdx}集 · ${esc((oeps.find((e) => Number(e.index) === epIdx) || {}).title || cur?.title || "")}</strong>
              ${scriptPill(cur)}
              <span class="muted">${cur ? `约 ${esc(cur.duration_sec || 0)}s · ${(cur.scenes || []).length} 场` : "尚未生成"}</span>
              <span class="spacer"></span>
              <button type="button" class="ghost" data-ss-generate="${epIdx}" data-ss-force="${cur && (cur.scenes || []).length ? "1" : "0"}" ${parseDone ? "" : "disabled"}>${cur && (cur.scenes || []).length ? "重新生成逐场剧本" : "生成逐场剧本"}</button>
              <button type="button" class="ghost" data-ss-save="${epIdx}" data-ss-accepted="0" ${cur && (cur.scenes || []).length ? "" : "disabled"}>保存草稿（待确认）</button>
              <button type="button" class="primary" data-ss-save="${epIdx}" data-ss-accepted="1" ${cur && (cur.scenes || []).length ? "" : "disabled"}>保存并人工确认（允许切片）</button>
            </div>
            ${draftSyncHtml}
            ${sceneEditorHtml}
          </section>
        </div>
      </div>`;
    } else if (page === "images") {
      bodyHtml = `
        <div class="video-page">
          ${videoPageHeader("⑥生成与合成", { backLabel: "返回切片" })}
          ${wfBar}
          <p class="lede">模块四：按分镜表批量出 Flux 首帧 → Edge-TTS（Voice_ID）→ H3/LTX 成片 → 审片合片。请从集列表进入某一集，点「一键生成本集」。</p>
          <div class="row" style="gap:8px;flex-wrap:wrap">
            <button type="button" class="primary" data-vpage="episodes">打开集列表生成 →</button>
            <button type="button" class="ghost" data-vpage="export">导出</button>
          </div>
        </div>`;
    } else if (page === "assets") {
      bodyHtml = `<div class="video-page" id="v-library-page">
          ${videoPageHeader("素材库（资产层）", { backLabel: "返回场景" })}
        <div class="row between" style="align-items:center;gap:8px;flex-wrap:wrap">
          <div class="section-h" style="margin:0">定妆图 · 场景BG · 分镜 · BGM</div>
          <div class="row" style="gap:8px;flex-wrap:wrap">
            <button type="button" class="ghost" data-lib-refresh>刷新</button>
            <button type="button" class="ghost" data-lib-make-bgm>生成轻底乐</button>
            <button type="button" class="ghost" data-vpage="episodes">集列表 →</button>
          </div>
        </div>
        <p class="muted">定妆图 · 场景 BG · 分镜图 · BGM。点缩略图预览，点「选用」写入本项目。</p>
        <div id="v-library-body" class="lib-loading muted">加载素材库…</div>
      </div>`;
    } else if (page === "episodes") {
      const reviewAll = proj.reviews?.episodes_all;
      const reviewAllHint = reviewAll
        ? `<p class="ep-summary-note">全集审查：${esc(reviewAll.passed || 0)}/${esc(
            reviewAll.total || 0
          )} 通过${reviewAll.pass ? " · 全过" : ""}${
            Number(reviewAll.skipped_n || 0) ? ` · ${esc(reviewAll.skipped_n)} 集 0 片未审` : ""
          }</p>`
        : "";
      const epCardState = (ep) => {
        const p = ep.pipe || {};
        const allDone = Array.isArray(p.done) && p.done.length > 0 && p.done.every(Boolean);
        if (ep.assemble || allDone) return "done";
        if ((ep.n || 0) > 0 || (p.sbN || 0) > 0 || (p.filmN || 0) > 0) return "active";
        if ((p.spClipN || 0) > 0) return "script";
        return "idle";
      };
      const totalClips = listSource.reduce((a, e) => a + (Number(e.n) || 0), 0);
      const passedClips = listSource.reduce((a, e) => a + (Number(e.done) || 0), 0);
      const doneEps = listSource.filter((e) => epCardState(e) === "done").length;
      const filters = [
        ["all", "全部", listSource.length],
        ["todo", "未完成", listSource.length - doneEps],
        ["done", "已完成", doneEps],
      ];
      const matchFilter = (state) =>
        videoEpFilter === "all" || (videoEpFilter === "done" ? state === "done" : state !== "done");
      bodyHtml = listSource.length
        ? `<div class="video-page v-episodes-page">
            <div class="ep-head">
              <div class="ep-head-main">
                <p class="ep-head-sub">规划 ${esc(epSuggest)} 集 · 展示 ${esc(listSource.length)} 集 · 共 ${esc(totalClips)} 片 · 已过 ${esc(passedClips)}</p>
              </div>
              <div class="ep-head-actions">
                <button type="button" class="ghost" data-ep-review-all>全集审查</button>
                <button type="button" class="ghost" data-vpage="assets">素材库</button>
                <button type="button" class="ghost" data-vpage="export">导出 →</button>
              </div>
            </div>
            ${reviewAllHint}
            <div class="ep-toolbar">
              <div class="ep-filters" role="tablist" aria-label="筛选集">
                ${filters
                  .map(
                    ([id, label, n]) =>
                      `<button type="button" class="ep-filter${videoEpFilter === id ? " is-on" : ""}" data-ep-filter="${id}" role="tab" aria-selected="${videoEpFilter === id}">${label}<span class="ep-filter-n">${esc(n)}</span></button>`
                  )
                  .join("")}
              </div>
              <p class="ep-toolbar-hint">点任意一集看「本集原文」与切片；「切片对镜」按集把原文拆成 4–8 秒的片。</p>
            </div>
            <div class="video-ep-list">
            ${listSource
              .map((ep) => {
                const prod = byProd[ep.idx] || {};
                const rev = (prod.reviews || {}).screenplay || (bySp[ep.idx] || {}).review || null;
                const revNotes = String((rev && rev.notes) || "");
                // 旧版 bug 会写「规则审：模型不可用」的假驳回；读旧项目时按「未审成」显示
                const revNotRun = /模型不可用|审查未执行/.test(revNotes);
                const revLine = rev
                  ? `<div class="ep-review-out ${revNotRun ? "warn" : rev.pass ? "ok" : "bad"}">${
                      revNotRun ? "未审成" : rev.pass ? "审过" : "审驳"
                    } · 分${esc(rev.score ?? "—")} · ${esc(revNotes.slice(0, 120))}${
                      (rev.issues || []).length
                        ? ` · 问题${(rev.issues || []).length}：${esc(
                            (rev.issues || [])
                              .slice(0, 3)
                              .map((i) => (i.clip_id || "") + (i.severity ? "/" + i.severity : ""))
                              .join("；")
                          )}`
                        : ""
                    }</div>`
                  : "";
                const pipe = ep.pipe || epPipelineSteps(byProd[ep.idx], bySp[ep.idx]);
                const pipeHtml = renderEpSteps(pipe);
                const state = epCardState({ ...ep, pipe });
                const pipeDone = (pipe.done || []).filter(Boolean).length;
                const pipePct = Math.round((pipeDone / Math.max(1, (pipe.steps || []).length)) * 100);
                const totalN = Number(ep.n) || 0;
                const doneN = Number(ep.done) || 0;
                const clipPct = totalN ? Math.round((doneN / totalN) * 100) : 0;
                const progressHtml = totalN
                  ? `<span class="ep-progress" title="本集 ${doneN}/${totalN} 片已通过"><span class="ep-progress-bar"><i style="width:${clipPct}%"></i></span><span class="ep-progress-text">${doneN}/${totalN}</span></span>`
                  : `<span class="ep-progress is-empty" title="管线完成度 ${pipePct}%">0 片</span>`;
                const cleanTitle = esc((ep.title || "").replace(/^第\d+集\s*[·•]?\s*/, "") || ep.title || `第${ep.idx}集`);
                // 当前阶段已经用小胶囊表示，hint 里重复的「当前「x」」去掉
                const cleanHint = esc(String(ep.hint || "").replace(/\s*·?\s*当前「[^」]*」\s*$/, ""));
                // 本集原文（集解析切出来的那一份）与摘要：列表里就要看得见「有内容」，
                // 否则 0 片时卡片只剩「待填剧本」，像根本没有集。
                const ouRow = byOutline[ep.idx] || {};
                const srcText = String((byProd[ep.idx] || {}).source_text || ouRow.source_text || "").trim();
                const sumText = String(ep.summary || ouRow.summary || "").trim();
                const srcLine = srcText
                  ? `<span class="ep-card-src" title="${esc(srcText.slice(0, 300))}">
                       <span class="ep-card-chars">原文 ${srcText.length} 字</span>
                       ${sumText ? `<span class="ep-card-sum">${esc(sumText.slice(0, 50))}${sumText.length > 50 ? "…" : ""}</span>` : ""}
                     </span>`
                  : `<span class="ep-card-src is-empty"><span class="ep-card-chars is-warn">无本集原文</span><span class="ep-card-sum">回「③集解析」重新切分</span></span>`;
                return `<article class="ep-card ep-card-nav is-${state}" data-ep-card="${ep.idx}" data-ep-state="${state}" ${
                  matchFilter(state) ? "" : "hidden"
                }>
                  <button type="button" class="ep-card-head" data-enter-ep="${ep.idx}" title="进入第 ${ep.idx} 集">
                    <span class="ep-card-no">${String(ep.idx).padStart(2, "0")}</span>
                    <span class="ep-card-main">
                      <span class="ep-card-title">${cleanTitle}</span>
                      <span class="ep-card-sub">
                        <span class="ep-pill is-${state}">${esc(ep.stepLabel || ep.status || "")}</span>
                        <span class="ep-card-hint">${cleanHint}</span>
                      </span>
                      ${srcLine}
                    </span>
                    ${progressHtml}
                    <span class="ep-card-go" aria-hidden="true">›</span>
                  </button>
                  ${pipeHtml}
                  ${
                    totalN
                      ? ""
                      : `<div class="ep-card-cta">
                           <button type="button" class="primary ep-gen-script" data-gen-script-ep="${ep.idx}">
                             ✨ 生成本集剧本并切片
                           </button>
                           <span class="ep-card-cta-hint">用「本集原文 + 大纲」让导演扩写台词动作，再拆成 4–8 秒的片</span>
                         </div>`
                  }
                  <details class="ep-tools">
                    <summary><span class="ep-tools-label">重写 / 审查</span><span class="ep-tools-hint">可先写建议再执行</span></summary>
                    <div class="ep-tools-body">
                      <input type="text" class="ep-note-input" data-ep-note="${ep.idx}" placeholder="可选建议，例如：悬念再压一压" />
                      <button type="button" class="ghost" data-ep-rewrite="${ep.idx}">按建议重写</button>
                      <button type="button" class="ghost" data-ep-review="${ep.idx}">审查本集</button>
                    </div>
                  </details>
                  ${revLine}
                </article>`;
              })
              .join("")}
            </div>
          </div>`
        : `<div class="video-page">${videoPageHeader("⑥切片对镜 / 集列表", { backLabel: "返回" })}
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
          ${
            proj.cover
              ? `<div class="section-h">封面闸</div>
                 <p class="muted">状态：${esc(coverGateSt || "—")} · ${esc(coverGate.message || "确认封面后再导出")}</p>
                 <label class="cast-note-label muted">意见（可选）
                   <textarea id="v-cover-note" class="cast-note" rows="2" placeholder="构图/文案/色调…">${esc(coverGate.notes || "")}</textarea>
                 </label>
                 <div class="row" style="gap:8px;flex-wrap:wrap;margin-top:8px">
                   <button type="button" class="primary" data-cover-gate="1">通过封面</button>
                   <button type="button" class="ghost" data-cover-gate="0">驳回封面</button>
                 </div>`
              : `<p class="muted">尚无封面——通过剧本并跑剧组后会出现。</p>`
          }
        </div>`;
    }

    panel.innerHTML = `${pageNav(page)}${bodyHtml}`;

    if (page === "audience") {
      mountAudiencePanel();
    }

    const syncEpPlanHint = () => {
      const hint = $("v-ep-plan-hint");
      const tEl = $("v-ep-target");
      const mEl = $("v-ep-min");
      const rawN = Number(tEl?.value || 0);
      const rawM = Number(mEl?.value || 0);
      const n = Math.max(1, Math.min(200, rawN > 0 ? rawN : epSuggest));
      const mins = Math.max(1, Math.min(10, rawM > 0 ? rawM : epMinDef));
      // 输入越界时把输入框一起夹回合法范围，避免「框里写 20、下面按 10 算」的歧义
      if (tEl && tEl.value !== "" && Number.isFinite(rawN) && rawN !== n) tEl.value = String(n);
      if (mEl && mEl.value !== "" && Number.isFinite(rawM) && rawM !== mins) mEl.value = String(mins);
      const note = ($("v-director-note")?.value || "").trim();
      videoPlanDraft = { episode_count: n, episode_min: mins, note };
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
    };
    $("v-ep-target")?.addEventListener("input", syncEpPlanHint);
    $("v-ep-min")?.addEventListener("input", syncEpPlanHint);
    $("v-director-note")?.addEventListener("input", syncEpPlanHint);

    panel.querySelectorAll("[data-vpage]").forEach((btn) => {
      btn.onclick = () => goVideoPage(btn.dataset.vpage || "analyze");
    });
    panel.querySelectorAll("[data-vact]").forEach((btn) => {
      btn.onclick = () => runVideoAction(btn.dataset.vact).catch((e) => status(e.message, "err"));
    });
    panel.querySelectorAll("[data-video-page-back]").forEach((btn) => {
      btn.onclick = () => videoPageBack();
    });
    panel.querySelectorAll("[data-save-plan]").forEach((btn) => {
      btn.onclick = () => saveVideoPlan().catch((e) => status(e.message, "err"));
    });
    panel.querySelectorAll("[data-resplit-src]").forEach((btn) => {
      btn.onclick = async () => {
        try {
          setBusy(true);
          btn.disabled = true;
          btn.textContent = "切分中…";
          const data = await api(`/api/novels/${current.id}/video/source-split`, {
            method: "POST",
            body: JSON.stringify({}),
          });
          const n = (data.episodes || []).filter((e) => e.chars > 0).length;
          status(`原文已重切：${n} 集 · ${data.total_chars || 0} 字（未调用模型）`, "ok");
          purifyMsg(`原文已重切：${n} 集 · ${data.total_chars || 0} 字`, "ok");
          await refreshVideo();
        } catch (err) {
          status(err.message, "err");
          purifyMsg(err.message, "err");
        } finally {
          setBusy(false);
        }
      };
    });
    const replanBtn = $("v-btn-replan");
    if (replanBtn) {
      replanBtn.onclick = () => {
        const inp = $("v-ep-target");
        if (!inp) return;
        inp.focus();
        inp.select?.();
        inp.classList.add("is-attention");
        setTimeout(() => inp.classList.remove("is-attention"), 1600);
        const msg = "请修改上方「目标集数」或「每集时长」，然后点「保存规划」。";
        status(msg);
        purifyMsg(msg);
      };
    }
    panel.querySelectorAll("[data-save-polish]").forEach((btn) => {
      btn.onclick = () => saveVideoPolish().catch((e) => status(e.message, "err"));
    });
    panel.querySelectorAll("[data-vact]").forEach((btn) => {
      btn.onclick = () => runVideoAction(btn.dataset.vact).catch((e) => status(e.message, "err"));
    });
    bindManualAddCharacter(panel);
    bindEpisodeScriptHandlers(panel);
    bindEpisodeScriptSliceHandlers(panel);
    bindDramaDraftHandlers(panel);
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
    panel.querySelectorAll("[data-ep-filter]").forEach((btn) => {
      btn.onclick = () => {
        videoEpFilter = btn.dataset.epFilter || "all";
        panel.querySelectorAll("[data-ep-filter]").forEach((b) => {
          const on = b.dataset.epFilter === videoEpFilter;
          b.classList.toggle("is-on", on);
          b.setAttribute("aria-selected", on ? "true" : "false");
        });
        panel.querySelectorAll("[data-ep-card]").forEach((card) => {
          const st = card.dataset.epState || "idle";
          const show =
            videoEpFilter === "all" || (videoEpFilter === "done" ? st === "done" : st !== "done");
          card.hidden = !show;
        });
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
        const rows = s.results || [];
        const errs = rows.filter((r) => r && r.error);
        const skippedN = Number(s.skipped_n || 0);
        if (errs.length && errs.length === rows.length) {
          // 全部没审成（多为模型不可用）——不要把「0/30」当成剧本全被驳回
          status(`全集审查未执行：${errs[0].error}`, "err");
        } else {
          const bits = [`全集审查：${s.passed || 0}/${s.total || 0} 通过`];
          if (skippedN) bits.push(`${skippedN} 集 0 片未审（先生成本集剧本）`);
          if (errs.length) bits.push(`${errs.length} 集未审成（${errs[0].ep}：${errs[0].error}）`);
          status(bits.join(" · "), s.pass ? "ok" : "err");
        }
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

    bindCastHandlers(panel, castJobs);
    bindSceneHandlers(panel);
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
      const src = coverUrl(current.id, item.path);
      const isAudio = kind === "bgm";
      const media = isAudio
        ? `<audio controls preload="metadata" src="${src}" class="lib-audio"></audio>`
        : `<button type="button" class="lib-thumb" data-lib-preview="${esc(item.path)}" data-lib-title="${esc(item.label || "")}">
             <img src="${src}" alt="${esc(item.label || "")}" loading="lazy" /></button>`;
      return `<article class="lib-card ${item.selected ? "is-selected" : ""}" data-lib-kind="${esc(kind)}" data-lib-path="${esc(item.path)}" data-lib-name="${esc(item.name || item.label || "")}" data-lib-ep="${esc(item.ep || "")}" data-lib-clip="${esc(item.clip_id || "")}">
        ${media}
        <div class="lib-meta">
          <strong>${esc(item.label || item.path)}</strong>
          <span class="muted">${esc(kind)}${item.selected ? " · 已选用" : ""}</span>
          <div class="row lib-actions">
            ${isAudio ? "" : `<button type="button" class="ghost" data-lib-preview="${esc(item.path)}" data-lib-title="${esc(item.label || "")}">预览</button>`}
            <button type="button" class="primary" data-lib-select>选用</button>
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
    bindManualAddCharacter(panel);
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

    bindEpisodeScriptSliceHandlers(panel);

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
        updateSideChatContext();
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
    bindPromptEditors(panel);
    panel.querySelectorAll("[data-cast-zoom]").forEach((btn) => {
      btn.onclick = () => {
        const path = btn.dataset.castZoom;
        const name = btn.dataset.castName || "";
        if (path) openCastLightbox(coverUrl(current.id, path), name);
      };
    });
    panel.querySelectorAll("[data-cast-ref]").forEach((btn) => {
      btn.onclick = async () => {
        const card = btn.closest(".cast-card");
        // 先把改过的英文 Prompt 落盘，再排队定妆——保证出图用的是框里的 Prompt
        const promptBox = card?.querySelector("[data-prompt-kind]");
        if (promptBox) {
          const ok = await savePromptBox(promptBox, { silent: true });
          if (!ok) {
            status("提示词保存失败，未开始定妆", "err");
            return;
          }
        }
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

  // —— ⑤场景入库：单卡重绘 / 补齐 / 放大 / 复制 Prompt ——
  function bindSceneHandlers(panel) {
    if (!panel) return;
    panel.querySelectorAll("[data-scene-zoom]").forEach((btn) => {
      btn.onclick = () =>
        openCastLightbox(coverUrl(current.id, btn.dataset.sceneZoom), btn.dataset.sceneName || "场景");
    });
    panel.querySelectorAll("[data-scene-regen]").forEach((btn) => {
      btn.onclick = () => regenerateOneScene(btn);
    });
    panel.querySelectorAll("[data-scene-copy]").forEach((btn) => {
      btn.onclick = async () => {
        const card = btn.closest("[data-scene-name]");
        const text = card?.querySelector("[data-prompt-en]")?.value || "";
        if (!text) {
          status("这张场景还没有英文 Prompt", "err");
          return;
        }
        try {
          await navigator.clipboard.writeText(text);
          status("Prompt 已复制", "ok");
        } catch {
          status("浏览器不允许复制，请手动选中文本框", "err");
        }
      };
    });
    panel.querySelectorAll("[data-scene-run]").forEach((btn) => {
      btn.onclick = async () => {
        if (!current) return;
        const mode = btn.dataset.sceneRun || "missing";
        const locs = videoState?.project?.locks?.locations || [];
        const has = (l) => (l.ref_images_ready || l.ref_images || []).length > 0;
        let names = [];
        if (mode === "placeholder") names = locs.filter((l) => has(l) && l.ref_placeholder).map((l) => l.name);
        else if (mode === "missing") names = locs.filter((l) => !has(l)).map((l) => l.name);
        names = names.filter(Boolean);
        if (mode !== "all" && !names.length) return;
        if (mode === "all" && !window.confirm(`全部重绘 ${locs.length} 个场景？会覆盖现有 BG。`)) return;
        setBusy(true);
        status(
          mode === "all" ? `全部重绘场景（${locs.length}）…` : `生成场景：${names.length} 个…`,
          "ok"
        );
        try {
          const body = mode === "all" ? { force: true } : { names, force: true };
          const res = await api(`/api/novels/${current.id}/video/scene-refs`, {
            method: "POST",
            body: JSON.stringify(body),
          });
          const assets = res.scene_assets || {};
          if (assets.placeholder) {
            status(`完成，但 ${assets.placeholder} 张仍是占位图：本机图像模型未就绪`, "err");
          } else if (assets.missing) {
            status(`完成，还有 ${assets.missing} 个场景没图`, "err");
          } else {
            status(`场景入库完成：新 ${(res.generated || []).length} 个 · 复用 ${(res.reused || []).length} 个`, "ok");
          }
          await refreshVideo();
        } catch (err) {
          status(err.message || "场景入库失败", "err");
        } finally {
          setBusy(false);
        }
      };
    });
  }

  async function regenerateOneScene(btn) {
    if (!current) return;
    const name = btn.dataset.sceneRegen || "";
    if (!name) return;
    const card = btn.closest("[data-scene-name]");
    // 先把框里的 Prompt 落盘，保证重绘用的是用户改过的英文
    const box = card?.querySelector("[data-prompt-kind]");
    if (box) {
      const ok = await savePromptBox(box, { silent: true });
      if (!ok) {
        status("提示词保存失败，未开始重绘", "err");
        return;
      }
    }
    const label = btn.textContent;
    btn.disabled = true;
    btn.textContent = "生成中…";
    card?.classList.add("is-casting");
    status(`重绘场景：${name}…`, "ok");
    try {
      const res = await api(`/api/novels/${current.id}/video/scene-refs`, {
        method: "POST",
        body: JSON.stringify({ names: [name], force: true }),
      });
      const row = ((res.project?.locks?.locations) || []).find((l) => (l.name || "") === name);
      if (row?.ref_placeholder) {
        status(`已出图但仍是占位色块：本机没有 Flux/SDXL，接上模型再重绘`, "err");
      } else {
        status(`场景已重绘：${name}`, "ok");
      }
      await refreshVideo();
    } catch (err) {
      status(err.message || "重绘失败", "err");
    } finally {
      btn.disabled = false;
      btn.textContent = label;
      card?.classList.remove("is-casting");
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

  function castTaskFlowHtml(jobs) {
    const entries = Object.entries(jobs || {})
      .filter(([, j]) => j && typeof j === "object")
      .map(([k, j], idx) => ({ ...j, name: j.name || k, _idx: idx }));
    if (!entries.length) return "";
    const rank = { running: 0, queued: 1, review: 2, error: 3, done: 4, skipped: 5 };
    entries.sort((a, b) => {
      const ra = rank[a.status] ?? 9;
      const rb = rank[b.status] ?? 9;
      if (ra !== rb) return ra - rb;
      return a._idx - b._idx;
    });
    const running = entries.filter((j) => j.status === "running");
    const queued = entries.filter((j) => j.status === "queued");
    const failed = entries.filter((j) => j.status === "error");
    const done = entries.filter((j) => j.status === "done" || j.status === "skipped");
    const active = running.length + queued.length;
    const cur = running[0] || queued[0] || null;
    const curPct = cur ? Math.max(0, Math.min(100, Number(cur.pct) || (cur.status === "queued" ? 4 : 12))) : 0;
    const LABEL = {
      running: "⏳ 进行中",
      queued: "⚪ 排队中",
      error: "⚠️ 失败",
      done: "✅ 完成",
      skipped: "✅ 已有",
    };
    const rowsHtml = entries
      .map((j) => {
        const st = j.status || "queued";
        const pct = Math.max(0, Math.min(100, Number(j.pct) || (st === "queued" ? 4 : st === "running" ? 12 : 0)));
        const detail =
          st === "error"
            ? j.error || j.message || "生成失败"
            : st === "running"
              ? j.message || "定妆绘制中…"
              : st === "queued"
                ? j.message || "排队中…"
                : j.message || "";
        return `<li class="ctf-item is-${esc(st)}" data-ctf-name="${esc(j.name)}">
            <span class="ctf-name">${esc(j.name)}</span>
            <span class="ctf-chip">${esc(LABEL[st] || st)}${st === "running" ? ` ${esc(pct)}%` : ""}</span>
            <div class="ctf-bar" aria-hidden="true"><i style="width:${pct}%"></i></div>
            <span class="ctf-msg" title="${esc(detail)}">${esc(detail)}</span>
          </li>`;
      })
      .join("");
    return `<section id="cast-task-flow" class="cast-task-flow ${active ? "is-active" : "is-idle"}" aria-label="定妆任务流">
        <div class="ctf-head">
          <strong>🎨 定妆任务流</strong>
          <span class="ctf-sum">${active ? `进行中 ${running.length} · 排队 ${queued.length}` : "队列空闲"} · 完成 ${done.length} · 失败 ${failed.length}</span>
        </div>
        ${
          cur
            ? `<div class="ctf-now">
                <div class="ctf-now-track"><i style="width:${curPct}%"></i></div>
                <span class="ctf-now-label">当前：${esc(cur.name)} · ${esc(cur.message || (cur.status === "queued" ? "排队中…" : "定妆绘制中…"))}</span>
              </div>`
            : ""
        }
        <ol class="ctf-list">${rowsHtml}</ol>
      </section>`;
  }

  function patchCastTaskFlow(jobs) {
    const panel = $("video-panel");
    if (!panel) return;
    const cur = panel.querySelector("#cast-task-flow");
    const html = castTaskFlowHtml(jobs);
    if (!cur) {
      if (!html) return;
      const grid = panel.querySelector(".cast-grid");
      if (grid) grid.insertAdjacentHTML("beforebegin", html);
      return;
    }
    if (!html) {
      cur.remove();
      return;
    }
    cur.outerHTML = html;
  }

  function patchCastJobUI(jobs) {
    const panel = $("video-panel");
    if (!panel || !jobs) return;
    patchCastTaskFlow(jobs);
    Object.entries(jobs).forEach(([name, job]) => {
      const card = [...panel.querySelectorAll(".cast-card")].find((el) => el.dataset.castName === name);
      if (!card) return;
      const busy = job.status === "running" || job.status === "queued";
      card.classList.toggle("is-casting", busy);
      card.classList.toggle("is-cast-error", job.status === "error");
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
      if (thumb && thumb.classList.contains("cast-thumb-empty")) {
        const span = thumb.querySelector("span");
        if (span) span.textContent = job.status === "error" ? "生成失败" : busy ? "绘制中…" : "缺定妆";
      }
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


  // —— 所见即所得：中文描述 + 可编辑英文 Flux Prompt ——
  function promptBoxHtml({ kind, name, meta = "", zh = "", en = "" }) {
    const isChar = kind !== "location";
    return `<article class="prompt-box" data-prompt-kind="${esc(kind)}" data-prompt-name="${esc(name)}">
        <div class="prompt-box-head">
          <strong>${esc(name || "(未命名)")}</strong>
          ${meta ? `<span class="prompt-box-meta muted">${esc(meta)}</span>` : ""}
          <span class="prompt-box-tag">${isChar ? "定妆 Prompt" : "空镜 Prompt"}</span>
        </div>
        <label class="prompt-field">
          <span class="prompt-field-label">${
            isChar ? "中文详细描述（参考，生图以下方英文 Prompt 为准）" : "中文空镜描述（参考，生图以下方英文 Prompt 为准）"
          }</span>
          <textarea rows="3" data-prompt-zh placeholder="${
            isChar ? "年龄 / 性别 / 体型 / 发型 / 五官 / 服装 / 神态" : "空间 / 材质 / 陈设 / 光源 / 色调"
          }">${esc(zh || "")}</textarea>
        </label>
        <label class="prompt-field">
          <span class="prompt-field-label">${
            isChar
              ? "英文 Flux 定妆 Prompt（可直接改，改完点保存再生成）"
              : "英文 Flux 空镜 Prompt（可直接改，必须保留 empty scene, no humans）"
          }</span>
          <textarea rows="5" class="prompt-en" data-prompt-en spellcheck="false" placeholder="${
            isChar
              ? "character design sheet, front view, looking at viewer, solo, plain grey background, neutral expression, closed mouth, ..."
              : "empty scene, no humans, ..., cinematic lighting, photorealistic, depth of field, 8k"
          }">${esc(en || "")}</textarea>
        </label>
        <div class="row prompt-box-actions">
          <button type="button" class="ghost" data-prompt-save>保存提示词</button>
          <span class="muted prompt-save-hint" data-prompt-hint></span>
        </div>
      </article>`;
  }

  function collectPromptPayload(box) {
    if (!box || !current) return null;
    const kind = box.dataset.promptKind;
    const name = (box.dataset.promptName || "").trim();
    if (!name) return null;
    const zh = (box.querySelector("[data-prompt-zh]")?.value || "").trim();
    const en = (box.querySelector("[data-prompt-en]")?.value || "").trim();
    if (kind === "location") {
      return { characters: [], locations: [{ name, visual: zh, prompt_en: en }] };
    }
    return { characters: [{ name, appearance: zh, prompt_en: en }], locations: [] };
  }

  async function savePromptBox(box, { silent = false } = {}) {
    const payload = collectPromptPayload(box);
    if (!payload) return false;
    const btn = box.querySelector("[data-prompt-save]");
    const hint = box.querySelector("[data-prompt-hint]");
    if (btn) btn.disabled = true;
    try {
      const res = await api(`/api/novels/${current.id}/video/prompts`, {
        method: "POST",
        body: JSON.stringify(payload),
      });
      if (videoState && res.project) videoState.project = res.project;
      const name = box.dataset.promptName;
      const rows =
        (payload.characters.length ? res.project?.purify?.characters : res.project?.purify?.locations) || [];
      const row = rows.find((x) => (x.name || "") === name);
      const enBox = box.querySelector("[data-prompt-en]");
      // 回写后端补齐过固定骨架的 Prompt（front view / no humans 等）
      if (row && enBox && row.prompt_en) enBox.value = row.prompt_en;
      if (hint) hint.textContent = "已保存";
      if (!silent) status(`已保存提示词：${name}`, "ok");
      return true;
    } catch (err) {
      if (hint) hint.textContent = "保存失败";
      if (!silent) status(err.message || "保存提示词失败", "err");
      return false;
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function bindPromptEditors(panel) {
    panel.querySelectorAll("[data-prompt-save]").forEach((btn) => {
      btn.onclick = () => {
        const box = btn.closest("[data-prompt-kind]");
        if (box) savePromptBox(box).catch(() => {});
      };
    });
    panel.querySelectorAll("[data-prompt-save-all]").forEach((btn) => {
      btn.onclick = async () => {
        const boxes = [...panel.querySelectorAll("[data-prompt-kind]")];
        const payload = { characters: [], locations: [] };
        boxes.forEach((box) => {
          const p = collectPromptPayload(box);
          if (!p) return;
          payload.characters.push(...p.characters);
          payload.locations.push(...p.locations);
        });
        if (!payload.characters.length && !payload.locations.length) return;
        btn.disabled = true;
        try {
          const res = await api(`/api/novels/${current.id}/video/prompts`, {
            method: "POST",
            body: JSON.stringify(payload),
          });
          if (videoState && res.project) videoState.project = res.project;
          status(
            `已保存 ${payload.characters.length + payload.locations.length} 条提示词（已补齐固定骨架）`,
            "ok"
          );
        } catch (err) {
          status(err.message || "保存提示词失败", "err");
        } finally {
          btn.disabled = false;
        }
      };
    });
  }

  function manualAddCharacterHtml(where) {
    return `<div class="manual-char-add" data-manual-char-box="${esc(where)}">
        <button type="button" class="ghost" data-manual-char-toggle="${esc(where)}">+ 手动添加角色</button>
      </div>`;
  }

document.addEventListener("click", async (ev) => {
  const btn = ev.target && ev.target.closest ? ev.target.closest("[data-cast-review]") : null;
  if (!btn || !current) return;
  const name = btn.dataset.castReviewName || "";
  const approve = btn.dataset.castReview === "approve";
  if (!name) return;
  btn.disabled = true;
  try {
    const res = await api(`/api/novels/${current.id}/video/cast-review`, {
      method: "POST",
      body: JSON.stringify({ name, approve }),
    });
    if (res.project) videoState.project = res.project;
    videoState.cast_ref_jobs = res.cast_ref_jobs || videoState.cast_ref_jobs;
    render();
    status(approve ? `已人工通过并入库：${name}` : `已退回重抽：${name}`, approve ? "ok" : "err");
  } catch (err) {
    status(`人工核对失败：${err.message || err}`, "err");
    btn.disabled = false;
  }
});

  function openManualCharacterModal() {
    if (!current) return;
    let modal = document.getElementById("manual-char-modal");
    if (!modal) {
      modal = document.createElement("div");
      modal.id = "manual-char-modal";
      modal.className = "desk-modal manual-char-modal";
      modal.hidden = true;
      modal.innerHTML = `<div class="desk-modal-panel manual-char-dialog" role="dialog" aria-modal="true" aria-labelledby="manual-char-title">
          <div class="desk-modal-head">
            <strong id="manual-char-title">➕ 手动添加角色</strong>
            <button type="button" class="ghost manual-char-x" data-manual-char-close aria-label="关闭">×</button>
          </div>
          <p class="muted manual-char-tip">大纲漏掉的重要角色可在此补充；冻结后、定妆页也能随时添加，已有角色不会被删除。</p>
          <label class="manual-char-field">角色名（必填）
            <input type="text" data-manual-char-name placeholder="例如：少年陈默 / 二胖" maxlength="40" />
          </label>
          <label class="manual-char-field">外貌描述（用于定妆）
            <input type="text" data-manual-char-appearance placeholder="年龄 / 身高体型 / 发型 / 五官 / 服装" maxlength="300" />
          </label>
          <label class="manual-char-field">身份/角色（可选）
            <input type="text" data-manual-char-role placeholder="例如：主角好友 / 反派" maxlength="60" />
          </label>
          <div class="row manual-char-actions" style="gap:8px;justify-content:flex-end;margin-top:12px">
            <button type="button" class="ghost" data-manual-char-close>取消</button>
            <button type="button" class="primary" data-manual-char-save>添加角色</button>
          </div>
        </div>`;
      document.body.appendChild(modal);
      modal.addEventListener("click", (e) => {
        if (e.target === modal) closeManualCharacterModal();
      });
      modal.querySelectorAll("[data-manual-char-close]").forEach((b) => {
        b.onclick = () => closeManualCharacterModal();
      });
      modal.querySelector("[data-manual-char-name]")?.addEventListener("keydown", (e) => {
        if (e.key === "Enter") modal.querySelector("[data-manual-char-save]")?.click();
      });
      modal.querySelector("[data-manual-char-save]").onclick = async () => {
        const btn = modal.querySelector("[data-manual-char-save]");
        const name = (modal.querySelector("[data-manual-char-name]")?.value || "").trim();
        const appearance = (modal.querySelector("[data-manual-char-appearance]")?.value || "").trim();
        const role = (modal.querySelector("[data-manual-char-role]")?.value || "").trim();
        if (!name) {
          status("请填写角色名", "err");
          modal.querySelector("[data-manual-char-name]")?.focus();
          return;
        }
        if (btn) {
          btn.disabled = true;
          btn.textContent = "添加中…";
        }
        try {
          const res = await api(`/api/novels/${current.id}/video/characters`, {
            method: "POST",
            body: JSON.stringify({ name, appearance, role }),
          });
          closeManualCharacterModal();
          await refreshVideo();
          status(
            res?.added === false ? `角色「${name}」已在清单中` : `已添加角色「${name}」，可在定妆页生成定妆图`,
            "ok"
          );
        } catch (err) {
          status(err.message || "添加角色失败", "err");
        } finally {
          if (btn) {
            btn.disabled = false;
            btn.textContent = "添加角色";
          }
        }
      };
      document.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && modal && !modal.hidden) closeManualCharacterModal();
      });
    }
    modal.querySelectorAll("input").forEach((inp) => {
      inp.value = "";
    });
    modal.hidden = false;
    modal.classList.add("on");
    setTimeout(() => modal.querySelector("[data-manual-char-name]")?.focus(), 0);
  }

  function closeManualCharacterModal() {
    const modal = document.getElementById("manual-char-modal");
    if (!modal) return;
    modal.hidden = true;
    modal.classList.remove("on");
  }

  function bindManualAddCharacter(panel) {
    panel.querySelectorAll("[data-manual-char-toggle]").forEach((btn) => {
      btn.onclick = () => openManualCharacterModal();
    });
  }

  function readVideoPlanInputs() {
    const fromDraft = videoPlanDraft || {};
    const epN = Math.max(
      1,
      Math.min(
        200,
        Number($("v-ep-target")?.value || fromDraft.episode_count || 1) || 1
      )
    );
    const epMin = Math.max(
      1,
      Math.min(10, Number($("v-ep-min")?.value || fromDraft.episode_min || 1) || 1)
    );
    const note = String($("v-director-note")?.value ?? fromDraft.note ?? "").trim();
    return { epN, epMin, note };
  }

  function purifyMsg(text, kind = "") {
    const el = $("v-purify-msg");
    if (!el) return;
    el.hidden = !text;
    el.textContent = text || "";
    el.classList.toggle("is-err", kind === "err");
    el.classList.toggle("is-ok", kind === "ok");
  }

  async function saveVideoPlan() {
    if (!current) {
      status("请先打开一本书", "err");
      return null;
    }
    const { epN, epMin, note } = readVideoPlanInputs();
    const btn = $("v-btn-save-plan");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "保存中…";
    }
    setBusy(true);
    status(`正在保存规划：${epN} 集…`);
    purifyMsg(`正在保存规划：${epN} 集 × ${epMin} 分钟…`);
    try {
      const saved = await api(`/api/novels/${current.id}/video/plan`, {
        method: "POST",
        body: JSON.stringify({ episode_count: epN, episode_min: epMin, director_note: note }),
      });
      const got = Number(saved?.episode_count_target || saved?.episode_count || 0) || 0;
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
      // 留在提纯页，保存结果直接显示在按钮下方
      videoStudioView = "purify";
      await refreshVideo();
      const shown = Number(videoState?.project?.episode_count_target || 0) || 0;
      const savedMin = Math.max(1, Math.round(Number(videoState?.project?.episode_sec || epMin * 60) / 60));
      if (shown !== epN) {
        const msg = `已保存 ${epN} 集，但刷新仍显示 ${shown}——请强刷后再试`;
        status(msg, "err");
        purifyMsg(msg, "err");
      } else {
        const wfDone = (videoState?.workflow || videoState?.project?.workflow || {}).completed || {};
        const msg =
          `规划已保存：${epN} 集 × ${savedMin} 分钟 = 总 ${epN * savedMin} 分钟。` +
          (wfDone.analyze_novel ? "下一步：点下方「下一步：集解析 →」。" : "注意：尚未完成「分析小说」，进入集解析前请先完成分析小说。");
        status(`规划已锁定：${epN} 集 × ${savedMin} 分钟`, "ok");
        purifyMsg(msg, "ok");
      }
      return saved;
    } catch (err) {
      const msg = err.message || "保存规划失败";
      status(msg, "err");
      purifyMsg(msg, "err");
      return null;
    } finally {
      setBusy(false);
      const b2 = $("v-btn-save-plan");
      if (b2) {
        b2.disabled = false;
        b2.textContent = "保存规划";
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

  async function runVideoAction(act) {
    if (!current) return;
    if (act === "export") {
      await api(`/api/novels/${current.id}/video/export`, { method: "POST" });
      window.open(`/api/novels/${current.id}/video/export.zip`, "_blank");
      status("视频导出包已开始下载", "ok");
      return;
    }
    if (act === "clear_queue") {
      try {
        setBusy(true);
        const data = await api(`/api/novels/${current.id}/video/queue/clear`, {
          method: "POST",
          body: JSON.stringify({}),
        });
        status(`队列已清空：丢弃 ${data.dropped ?? 0} 条待执行任务`, "ok");
        await refreshVideo();
      } catch (err) {
        status(err.message, "err");
      } finally {
        setBusy(false);
      }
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
    if (act === "analyze_novel") {
      path = `/api/novels/${current.id}/video/analyze-novel`;
      label = "分析小说";
      body = {};
      status("分析小说中…", "ok");
    } else if (act === "scene_refs") {
      path = `/api/novels/${current.id}/video/scene-refs`;
      label = "场景入库";
      body = {};
      status("场景入库中…", "ok");
    } else if (act === "episode_parse") {
      path = `/api/novels/${current.id}/video/episode-parse`;
      label = "集解析";
      body = {};
      status("集解析中（宏观分集规划）…", "ok");
    } else if (act === "analyze_episodes") {
      path = `/api/novels/${current.id}/video/analyze-episodes`;
      label = "切片对镜";
      body = {};
      status("分集切片对镜中…", "ok");
    } else if (act === "cast_refs") {
      path = `/api/novels/${current.id}/video/cast-ref`;
      label = "人物定妆入库";
      body = { missing_only: true, force: false, wait: false };
      status("人物定妆入库排队…", "ok");
      goVideoPage("cast", { push: true });
    } else if (act === "director") {
      path = `/api/novels/${current.id}/video/director`;
      label = "导演提纯";
      const { epN, epMin, note } = readVideoPlanInputs();
      const dirBtns = document.querySelectorAll('[data-vact="director"]');
      dirBtns.forEach((b) => {
        if (!b.dataset.label) b.dataset.label = b.textContent;
        b.disabled = true;
        b.textContent = "提纯中…";
      });
      syncVideoTaskBar(videoState?.progress, videoState?.project, false, {
        forceBusy: true,
        forceShow: true,
        phase: "director",
        message: `先保存规划 ${epN} 集…`,
      });
      status(`导演提纯：先保存 ${epN} 集规划…`);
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
        status(`规划已锁定 ${epN} 集，启动导演提纯…`, "ok");
        syncVideoTaskBar(videoState?.progress, saved, false, {
          forceBusy: true,
          forceShow: true,
          phase: "director",
          message: `导演提纯 · ${epN} 集`,
        });
      } catch (err) {
        dirBtns.forEach((b) => {
          b.disabled = false;
          b.textContent = b.dataset.label || "运行导演提纯";
        });
        syncVideoTaskBar(videoState?.progress, videoState?.project, false, {
          forceShow: true,
          error: true,
          message: err.message || "保存规划失败",
        });
        status(err.message || "保存规划失败，提纯未启动", "err");
        return;
      }
      body = { episode_count: epN, episode_min: epMin, note };
    } else if (act === "confirm") {
      path = `/api/novels/${current.id}/video/confirm`;
      label = "确认设定集并冻结";
      // 集解析页没有集数输入框：沿用提纯保存的规划，避免被重置为 1 集
      const savedProj = videoState?.project || {};
      const savedEpN = Number(savedProj.episode_count_target || savedProj.episode_plan?.episode_count || savedProj.episode_count || 0) || 0;
      const savedEpSec = Number(savedProj.episode_sec || savedProj.episode_plan?.episode_sec || savedProj.duration?.episode_sec || 0) || 0;
      const hasPlanInputs = !!$("v-ep-target");
      let { epN, epMin } = readVideoPlanInputs();
      if (!hasPlanInputs && savedEpN > 0) {
        epN = savedEpN;
        epMin = savedEpSec > 0 ? Math.max(1, Math.round(savedEpSec / 60)) : epMin;
      }
      body = {
        accepted: true,
        episode_count: epN,
        total_sec: !hasPlanInputs && savedEpN > 0 && savedEpSec > 0 ? epN * savedEpSec : epN * epMin * 60,
        aspect: $("v-aspect")?.value || "16:9",
        resolution: $("v-resolution")?.value || "720p",
        style: $("v-style")?.value || "live",
        video_kind: $("v-video-kind")?.value || "short_drama",
      };
      try {
        const saved = await api(`/api/novels/${current.id}/video/plan`, {
          method: "POST",
          body: JSON.stringify(
            !hasPlanInputs && savedEpN > 0
              ? { episode_count: epN, episode_sec: savedEpSec || epMin * 60 }
              : { episode_count: epN, episode_min: epMin }
          ),
        });
        videoPlanDraft = null;
        videoState = {
          ...(videoState || {}),
          exists: true,
          project: saved,
          progress: videoState?.progress || {},
        };
      } catch (err) {
        status(err.message || "保存规划失败", "err");
        return;
      }
      videoStudioView = "cast";
      videoSelectedEp = null;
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
        videoStudioView = "purify";
        renderVideoStudio();
        const n = Number(videoState?.project?.episode_count_target || 0) || 0;
        status(`导演提纯完成 · 锁定 ${n} 集 · 请确认设定集冻结`, "ok");
        goVideoPage("purify", { push: false });
      } else if (act === "analyze_novel") {
        goVideoPage("purify", { push: true });
        status("分析小说完成 · 进入提纯", "ok");
      } else if (act === "confirm") {
        // 模块一冻结后 → 模块二人物入库
        goVideoPage("cast", { push: true });
        status("设定集已冻结 · 请生成人物定妆入库", "ok");
      } else if (act === "cast_refs") {
        goVideoPage("cast", { push: false });
        status("人物定妆已入队 · 全部完成后再场景入库", "ok");
      } else if (act === "scene_refs") {
        goVideoPage("scenes", { push: true });
        status("场景入库完成 · 视觉宪法已冻结，下一步切片对镜", "ok");
      } else if (act === "episode_parse") {
        goVideoPage("episode_parse", { push: false });
        status("集解析完成 · 请确认角色/场景清单后冻结设定，进入定妆", "ok");
      } else if (act === "analyze_episodes") {
        goVideoPage("episodes", { push: true });
        status("切片对镜完成 · 可生成首帧/成片", "ok");
      } else {
        status(label + "完成", "ok");
      }
      renderBookCover();
    } catch (err) {
      const errMsg = err.message || label + "失败";
      status(errMsg, "err");
      syncVideoTaskBar(videoState?.progress, videoState?.project, false, {
        forceShow: true,
        error: true,
        message: errMsg,
      });
      if (act === "episode_parse" && errMsg.includes("未检测到本地大模型")) {
        window.alert(errMsg);
      }
      await refreshVideo().catch(() => {});
    } finally {
      if (act === "director") {
        document.querySelectorAll('[data-vact="director"]').forEach((b) => {
          b.disabled = false;
          if (b.dataset.label) b.textContent = b.dataset.label;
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
      const fk = formatKey(current.meta.format);
      if (fk !== "short_drama") {
        $("book-meta").textContent = `${formatZh(fk)} · ${current.meta.genre} · 定稿 ${snap.stats.committed}/${snap.stats.chapters}${
          snap.stats.words != null ? ` · 约${snap.stats.words}字` : ""
        }`;
      }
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
            ? `<img class="book-card-cover" src="${coverUrl(item.id, item.video.cover)}" alt="" onerror="this.style.display='none'" />`
            : "";
          const vpill = item.video?.has_project
            ? `<span class="pill">视频 ${esc(item.video.status || "已建")}</span>`
            : "";
          return `
        <div class="book-card" data-id="${item.id}">
          ${cover}
          <strong>${esc(item.title)}</strong>
          <div class="muted">${esc(formatZh(item.format))} · ${esc(item.genre)}</div>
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
      .replace(/\uFFFD+/g, "")
      .replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F]/g, "");
  }

  /** 助手回复的轻量 Markdown 渲染（先转义再套标签，禁止原始 HTML 注入）。 */
  function mdInline(raw) {
    const codes = [];
    let s = esc(String(raw ?? ""));
    s = s.replace(/`([^`\n]+)`/g, (_, code) => {
      codes.push(`<code>${code}</code>`);
      return `\u0000C${codes.length - 1}\u0000`;
    });
    s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+|mailto:[^\s)]+)\)/g, (_, label, url) => {
      return `<a href="${url}" target="_blank" rel="noopener noreferrer">${label}</a>`;
    });
    s = s.replace(/\*\*([^*\n]+?)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/__([^_\n]+?)__/g, "<strong>$1</strong>");
    s = s.replace(/(^|[^*])\*([^*\n]+?)\*(?!\*)/g, "$1<em>$2</em>");
    s = s.replace(/~~([^~\n]+?)~~/g, "<del>$1</del>");
    s = s.replace(/\u0000C(\d+)\u0000/g, (_, i) => codes[Number(i)] || "");
    return s;
  }

  function renderChatMarkdown(src) {
    const lines = String(src ?? "").replace(/\r\n?/g, "\n").split("\n");
    const out = [];
    let para = [];
    let listType = "";
    const flushPara = () => {
      if (!para.length) return;
      out.push(`<p>${para.map(mdInline).join("<br>")}</p>`);
      para = [];
    };
    const closeList = () => {
      if (!listType) return;
      out.push(`</${listType}>`);
      listType = "";
    };
    const openList = (tag) => {
      if (listType && listType !== tag) closeList();
      if (!listType) {
        out.push(`<${tag}>`);
        listType = tag;
      }
    };
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (/^\s*```/.test(line)) {
        flushPara();
        closeList();
        const buf = [];
        i++;
        while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) {
          buf.push(lines[i]);
          i++;
        }
        i++; // 跳过结束围栏
        out.push(`<pre class="chat-md-code"><code>${esc(buf.join("\n"))}</code></pre>`);
        continue;
      }
      if (!line.trim()) {
        flushPara();
        closeList();
        i++;
        continue;
      }
      const head = line.match(/^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/);
      if (head) {
        flushPara();
        closeList();
        const lvl = Math.min(6, head[1].length + 2);
        out.push(`<h${lvl}>${mdInline(head[2])}</h${lvl}>`);
        i++;
        continue;
      }
      if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) {
        flushPara();
        closeList();
        out.push("<hr>");
        i++;
        continue;
      }
      if (/^\s*>\s?/.test(line)) {
        flushPara();
        closeList();
        const buf = [];
        while (i < lines.length) {
          const q = lines[i].match(/^\s*>\s?(.*)$/);
          if (!q) break;
          buf.push(q[1]);
          i++;
        }
        out.push(`<blockquote>${buf.map(mdInline).join("<br>")}</blockquote>`);
        continue;
      }
      const ul = line.match(/^\s*[-*+]\s+(.*)$/);
      if (ul) {
        flushPara();
        openList("ul");
        out.push(`<li>${mdInline(ul[1])}</li>`);
        i++;
        continue;
      }
      const ol = line.match(/^\s*(\d+)[.)]\s+(.*)$/);
      if (ol) {
        flushPara();
        openList("ol");
        out.push(`<li>${mdInline(ol[2])}</li>`);
        i++;
        continue;
      }
      if (listType && /^\s{2,}\S/.test(line)) {
        out.push(`<li class="chat-md-cont">${mdInline(line.trim())}</li>`);
        i++;
        continue;
      }
      closeList();
      para.push(line);
      i++;
    }
    flushPara();
    closeList();
    return out.join("");
  }

  const CHAT_FLOW_ORDER = ["search", "ideation", "reply"];
  const CHAT_FLOW_LABEL = "本轮：联网摘要 → 创意分析 → 答复";

  function setChatSkills(skills, research, agents, flowLabel) {
    const el = $("chat-skills");
    if (!el) return;
    const label = flowLabel || research?.flow_label || CHAT_FLOW_LABEL;
    el.hidden = false;
    el.classList.remove("muted");
    el.textContent = label;
  }

  function setChatFlowProgress(evt) {
    const wrap = $("chat-flow-steps");
    const detail = $("chat-flow-detail");
    if (!wrap) return;
    const step = String(evt?.step || "");
    const idx = CHAT_FLOW_ORDER.indexOf(step);
    wrap.hidden = false;
    wrap.querySelectorAll(".chat-flow-step").forEach((node) => {
      const key = node.getAttribute("data-step");
      const at = CHAT_FLOW_ORDER.indexOf(key);
      node.classList.toggle("is-active", key === step);
      node.classList.toggle("is-done", idx >= 0 && at >= 0 && at < idx);
    });
    if (detail) {
      const pct = evt?.pct != null ? ` ${evt.pct}%` : "";
      detail.textContent = `${evt?.detail || evt?.label || "处理中…"}${pct}`;
    }
    if (evt?.flow_label) setChatSkills([], {}, [], evt.flow_label);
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
  }

  const CHAT_AGENT_FALLBACK = [
    {
      id: "advisor",
      label: "总控",
      mention: "@总控",
      aliases: ["总控", "总控台", "顾问", "创意顾问", "ideation", "advisor", "chief", "controller"],
      desc: "默认总控：任务调度 / 进度查询 / 改书改视频 / 确认卡",
      flow: "总控",
      create_format: "serial",
      create_label: "根据对话创建书",
      primary: true,
      quick: true,
    },
    {
      id: "short_drama",
      label: "短剧",
      mention: "@短剧",
      aliases: ["短剧", "短剧编剧", "写短剧", "short_drama", "shortdrama"],
      desc: "短剧：剧本 / 分镜 / 镜头提示词 / 视频路由 / 重跑",
      flow: "短剧",
      create_format: "short_drama",
      create_label: "根据对话创建短剧",
      primary: true,
      quick: true,
    },
    {
      id: "short_story",
      label: "短篇",
      mention: "@短篇",
      aliases: ["短篇", "番茄短篇", "短篇小说", "short_story"],
      desc: "短篇：番茄短篇规则 / 钩子 / 节奏 / 成稿",
      flow: "短篇",
      create_format: "short_story",
      create_label: "根据对话创建短篇",
      primary: true,
      quick: true,
    },
    {
      id: "serial",
      label: "长篇",
      mention: "@长篇",
      aliases: ["长篇", "长篇小说", "连载", "serial"],
      desc: "长篇：世界观 / 人设弧光 / 卷章框架 / 长篇连载",
      flow: "长篇",
      create_format: "serial",
      create_label: "根据对话创建书",
      primary: true,
      quick: true,
    },
    {
      id: "worldbuilding",
      label: "世界观/人设",
      mention: "@世界观人设",
      aliases: ["世界观人设", "世界观/人设", "世界观", "人设", "worldbuilding"],
      desc: "世界观体系 / 角色小传 / 人物关系与反差（@ 提及可用）",
      flow: "世界观/人设",
      create_format: "serial",
      create_label: "根据对话创建书",
      primary: false,
      quick: false,
    },
    {
      id: "episode_plan",
      label: "集数规划",
      mention: "@集数规划",
      aliases: ["集数规划", "集数", "分集", "分集规划", "剧集", "episode_plan"],
      desc: "集数 / 每集时长 / 钩子与反转节奏（@ 提及可用）",
      flow: "集数规划",
      create_format: "short_drama",
      create_label: "根据对话创建短剧",
      primary: false,
      quick: false,
    },
  ];
  let chatAgents = CHAT_AGENT_FALLBACK.slice();
  let activeChatAgentId = "advisor";
  let mentionState = { open: false, items: [], index: 0, start: -1, end: -1 };
  const CHAT_AGENT_STORAGE_KEY = "mb-chat-agent";
  const CHAT_AGENT_SCOPES_KEY = "mb-chat-agent-scopes";

  function chatAgentById(id) {
    const key = String(id || "").trim();
    return (
      chatAgents.find((a) => a.id === key || a.label === key || (a.mention || "") === key) ||
      null
    );
  }

  /** Agent 选择按场景隔离：首页新对话 / 项目对话（书桌·视频·侧栏）/ 卡片页互不串选。 */
  function chatAgentScopeKey() {
    const homeVisible = $("home") && !$("home").classList.contains("hidden");
    if (!homeVisible) {
      if (inCardMode) return "card";
      if (inVideoStudio || $("desk")?.classList.contains("open") || sideChatOpen) return "side";
      return "home-bound";
    }
    return isChatBoundToNovel() ? "home-bound" : "home-new";
  }

  function scopeDefaultChatAgent(scope) {
    return scope === "home-new" || scope === "card" ? "short_drama" : "advisor";
  }

  function loadScopedChatAgent() {
    const scope = chatAgentScopeKey();
    let saved = "";
    try {
      const map = JSON.parse(localStorage.getItem(CHAT_AGENT_SCOPES_KEY) || "{}") || {};
      saved = String(map[scope] || "").trim();
    } catch (_) {}
    let id = saved && chatAgentById(saved) ? saved : scopeDefaultChatAgent(scope);
    if (scope === "home-new" && id === "advisor") id = "short_drama";
    activeChatAgentId = id;
    return scope;
  }

  function syncChatAgentScope() {
    loadScopedChatAgent();
    if (chatAgents.length) renderChatAgentBar();
  }

  function persistChatAgent(id) {
    const key = String(id || "").trim();
    if (!key) return;
    const scope = chatAgentScopeKey();
    if (scope === "home-new" && key === "advisor") key = "short_drama";
    activeChatAgentId = key;
    try {
      const map = JSON.parse(localStorage.getItem(CHAT_AGENT_SCOPES_KEY) || "{}") || {};
      map[scope] = key;
      localStorage.setItem(CHAT_AGENT_SCOPES_KEY, JSON.stringify(map));
      localStorage.setItem(CHAT_AGENT_STORAGE_KEY, key);
    } catch (_) {}
  }

  function restoreStoredChatAgent() {
    try {
      const saved = String(localStorage.getItem(CHAT_AGENT_STORAGE_KEY) || "").trim();
      if (saved && (chatAgentById(saved) || saved === "advisor")) activeChatAgentId = saved;
    } catch (_) {}
  }

  restoreStoredChatAgent();

  function chatAgentLabel(name) {
    const s = String(name || "").trim();
    if (!s) return "总控";
    if (s === "Ideation" || s === "ideation") return "总控";
    if (s === "ShortDrama" || s === "short_drama") return "短剧";
    const hit = chatAgentById(s);
    if (hit) return hit.label;
    if (s === "advisor" || s === "controller" || s === "chief" || s === "顾问") return "总控";
    return s;
  }

  function assistantWho(m) {
    const raw = m && m.agent;
    const label = chatAgentLabel(raw);
    if (!label || label === "总控") {
      const unboundHome = (typeof isChatBoundToNovel === "function" && typeof current !== "undefined") && !isChatBoundToNovel();
      if (!raw && unboundHome) return "助手";
    }
    return label || "总控";
  }

  function chatAgentByToken(tok) {
    const raw = String(tok || "").trim().replace(/^@/, "").toLowerCase();
    if (!raw) return null;
    const compact = raw.replace(/[\s/／·]+/g, "");
    return (
      chatAgents.find((x) => {
        const names = [x.id, x.label, String(x.mention || "").replace(/^@/, ""), ...(x.aliases || [])];
        return names.some((n) => {
          const v = String(n || "").trim().replace(/^@/, "").toLowerCase();
          return v && (v === raw || v.replace(/[\s/／·]+/g, "") === compact);
        });
      }) || null
    );
  }

  function selectedChatAgentFromText(text) {
    const s = String(text || "");
    const re = /@([^\s@，。！？,.!?:：;；]+)/g;
    let m;
    let hit = null;
    while ((m = re.exec(s))) {
      const a = chatAgentByToken(m[1]);
      if (a) hit = a;
    }
    return hit;
  }

  /** 当前会话是否已关联作品（书架卡片/书桌/视频/卡片页的项目对话）。
   *  首页还没关联作品的新对话不提供「总控」：总控用于管理已建好的作品。 */
  function isChatBoundToNovel() {
    if (current?.id) return true;
    return !!(chat && String(chat.novel_id || "").trim());
  }

  function currentChatAgent() {
    const ta = $("chat-text");
    const hit = selectedChatAgentFromText(ta ? ta.value : "");
    if (hit && (hit.id !== "advisor" || isChatBoundToNovel() || !inHomeChatContext())) {
      activeChatAgentId = hit.id;
      return hit;
    }
    const unboundHome = inHomeChatContext() && !isChatBoundToNovel();
    let agent = chatAgentById(activeChatAgentId);
    if (unboundHome && (!agent || agent.id === "advisor")) {
      agent = chatAgentById("short_drama");
    }
    return (
      agent ||
      chatAgentById(unboundHome ? "short_drama" : "advisor") ||
      chatAgents[0] ||
      CHAT_AGENT_FALLBACK[CHAT_AGENT_FALLBACK.length - 1]
    );
  }

  function inHomeChatContext() {
    const home = $("home");
    return !!(home && !home.classList.contains("hidden"));
  }

  /** 发送消息时使用的缺省 Agent：首页未关联作品时不用总控，退回短剧。 */
  function activeChatAgentOrDefault() {
    let agent = chatAgentById(activeChatAgentId);
    if (inHomeChatContext() && !isChatBoundToNovel() && (!agent || agent.id === "advisor")) {
      agent = chatAgentById("short_drama");
    }
    return agent || chatAgentById("short_drama") || chatAgentById("advisor") || chatAgents[0];
  }

  function updateCreateButtons(activeAgent) {
    const primary = $("create-from-chat");
    const secondary = $("create-short-from-chat");
    const agent = activeAgent || currentChatAgent();
    if (!agent) return;
    const fmt = agent.create_format || "serial";
    const fallbackLabel =
      fmt === "short_drama"
        ? "根据对话创建短剧"
        : fmt === "short_story"
        ? "根据对话创建短篇"
        : "根据对话创建书";
    const label = agent.create_label || fallbackLabel;
    if (primary) {
      primary.textContent = label;
      primary.dataset.format = fmt;
      primary.dataset.agent = agent.id;
      primary.title = `当前 Agent：${agent.label} → ${label}`;
    }
    if (secondary) {
      // 选短剧编剧 / 番茄短篇时，主按钮已经对应当前 Agent，隐藏旧的短篇快捷按钮避免误点
      const hide = fmt === "short_drama" || fmt === "short_story";
      secondary.hidden = hide;
      secondary.style.display = hide ? "none" : "";
      secondary.textContent = "根据对话创建短篇";
    }
  }

  function dropdownChatAgents(opts = {}) {
    const order = ["advisor", "short_drama", "short_story", "serial", "worldbuilding", "episode_plan"];
    let list = chatAgents.slice().sort((a, b) => {
      const ia = order.indexOf(a.id);
      const ib = order.indexOf(b.id);
      return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
    });
    // 首页未关联作品的新对话不提供总控；总控只在已关联作品的项目对话里出现
    if (opts.forHome && !isChatBoundToNovel()) {
      list = list.filter((a) => a.id !== "advisor");
    }
    return list;
  }

  function closeChatAgentDropdowns() {
    document.querySelectorAll(".chat-agent-menu").forEach((m) => {
      m.hidden = true;
    });
    document.querySelectorAll(".chat-agent-trigger").forEach((t) => {
      t.setAttribute("aria-expanded", "false");
    });
  }

  function selectChatAgent(agent) {
    if (!agent) return;
    persistChatAgent(agent.id);
    closeChatAgentDropdowns();
    syncChatAgentBarState();
  }

  document.addEventListener("click", (e) => {
    const t = e.target;
    if (!(t instanceof Element) || !t.closest(".chat-agent-select")) closeChatAgentDropdowns();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeChatAgentDropdowns();
  });

  function renderChatAgentBar() {
    const targets = [
      { bar: $("chat-agent-bar"), curId: "chat-agent-current", defaultAgent: "short_drama", forHome: true },
      { bar: $("side-chat-agent-bar"), curId: "side-chat-agent-current", defaultAgent: "advisor" },
      { bar: $("card-chat-agent-bar"), curId: "card-chat-agent-current", defaultAgent: "short_drama", compact: true },
    ];
    for (const cfg of targets) {
      const bar = cfg.bar;
      if (!bar) continue;
      const list = dropdownChatAgents({ forHome: !!cfg.forHome });
      bar.innerHTML =
        (cfg.compact ? "" : `<span class="chat-agent-bar__label">对话 Agent</span>`) +
        `<div class="chat-agent-select">` +
        `<button type="button" class="chat-agent-trigger" aria-haspopup="listbox" aria-expanded="false" title="点击选择对话 Agent；选择后对后续消息持续生效，无需每条消息重复 @">` +
        `<span class="chat-agent-trigger__label">@总控</span>` +
        `<span class="chat-agent-trigger__caret" aria-hidden="true">▾</span>` +
        `</button>` +
        `<div class="chat-agent-menu" role="listbox" aria-label="选择对话 Agent" hidden>` +
        list
          .map(
            (a) =>
              `<button type="button" class="chat-agent-option" role="option" aria-selected="false" data-agent="${esc(
                a.id
              )}" title="${esc(a.desc || "")}">` +
              `<span class="chat-agent-option__label">${esc(a.mention || "@" + a.label)}</span>` +
              `<span class="chat-agent-option__desc">${esc(a.desc || "")}</span>` +
              `</button>`
          )
          .join("") +
        `</div>` +
        `</div>` +
        (cfg.compact ? "" : `<span id="${cfg.curId}" class="chat-agent-current"></span>`);
      const trigger = bar.querySelector(".chat-agent-trigger");
      const menu = bar.querySelector(".chat-agent-menu");
      if (trigger && menu) {
        trigger.addEventListener("click", (e) => {
          e.stopPropagation();
          const willOpen = menu.hidden;
          closeChatAgentDropdowns();
          if (willOpen) {
            menu.hidden = false;
            trigger.setAttribute("aria-expanded", "true");
          }
        });
        menu.querySelectorAll(".chat-agent-option").forEach((btn) => {
          btn.addEventListener("click", (e) => {
            e.stopPropagation();
            selectChatAgent(chatAgentById(btn.dataset.agent));
          });
        });
      }
    }
    syncChatAgentBarState();
    updateMentionMenu();
  }

  function syncChatAgentBarState() {
    const active = currentChatAgent();
    const activeId = active ? active.id : "advisor";
    document.querySelectorAll(".chat-agent-trigger").forEach((btn) => {
      const label = btn.querySelector(".chat-agent-trigger__label");
      if (label && active) label.textContent = active.mention || `@${active.label}`;
      btn.title =
        `当前对话 Agent：${active ? active.label : "总控"}（点击切换；选择后持续生效，无需每条消息重复 @）`;
    });
    document.querySelectorAll(".chat-agent-option").forEach((btn) => {
      const on = btn.dataset.agent === activeId;
      btn.classList.toggle("is-on", on);
      btn.setAttribute("aria-selected", on ? "true" : "false");
    });
    document.querySelectorAll(".chat-agent-current").forEach((cur) => {
      if (cur && active) cur.textContent = `当前：${active.label} · ${active.create_label || ""}`;
    });
    const cardTitle = $("card-chat-title");
    if (cardTitle) cardTitle.textContent = "对话";
    updateCreateButtons(active);
  }

  function hideMentionMenu() {
    const menu = $("chat-mention-menu");
    mentionState = { open: false, items: [], index: 0, start: -1, end: -1 };
    if (menu) {
      menu.hidden = true;
      menu.replaceChildren();
    }
  }

  function renderMentionMenu() {
    const menu = $("chat-mention-menu");
    if (!menu) return;
    if (!mentionState.open) {
      menu.hidden = true;
      menu.replaceChildren();
      return;
    }
    if (!mentionState.items.length) {
      menu.innerHTML = `<div class="chat-mention-empty">没有匹配的 Agent，试试 @总控 / @短剧 / @短篇 / @长篇</div>`;
    } else {
      menu.innerHTML = mentionState.items
        .map(
          (a, i) =>
            `<button type="button" class="chat-mention-item${
              i === mentionState.index ? " is-active" : ""
            }" role="option" data-agent="${esc(a.id)}"><span class="chat-mention-item__label">${esc(
              a.mention || "@" + a.label
            )}</span><span class="chat-mention-item__desc">${esc(a.desc || "")}</span></button>`
        )
        .join("");
    }
    menu.hidden = false;
    menu.querySelectorAll(".chat-mention-item").forEach((btn) => {
      btn.addEventListener("mousedown", (e) => e.preventDefault());
      btn.addEventListener("click", () => pickMentionItem(btn.dataset.agent));
    });
  }

  function pickMentionItem(id) {
    const agent = chatAgentById(id);
    const ta = $("chat-text");
    if (!agent || !ta) return;
    persistChatAgent(agent.id);
    const start = mentionState.start >= 0 ? mentionState.start : ta.selectionStart ?? 0;
    const end = mentionState.end >= 0 ? mentionState.end : start;
    const mention = agent.mention || `@${agent.label}`;
    const before = ta.value.slice(0, start);
    const after = ta.value.slice(end).replace(/^\s+/, "");
    const sep = before && !/\s$/.test(before) ? " " : "";
    ta.value = `${before}${sep}${mention} ${after}`;
    const pos = (before + sep + mention + " ").length;
    ta.focus();
    ta.setSelectionRange(pos, pos);
    hideMentionMenu();
    syncChatAgentBarState();
  }

  function updateMentionMenu() {
    const ta = $("chat-text");
    if (!ta) return;
    const pos = ta.selectionStart ?? 0;
    const before = ta.value.slice(0, pos);
    const at = before.lastIndexOf("@");
    if (at < 0) {
      hideMentionMenu();
      return;
    }
    const query = before.slice(at + 1);
    if (/[\s@，。！？,.!?:：;；]/.test(query)) {
      hideMentionMenu();
      return;
    }
    const q = query.trim().toLowerCase();
    const homeUnbound = inHomeChatContext() && !isChatBoundToNovel();
    const items = chatAgents.filter((a) => {
      if (homeUnbound && a.id === "advisor") return false;
      const hay = [
        a.id,
        a.label,
        a.mention,
        String(a.mention || "").replace(/^@/, ""),
        ...(a.aliases || []),
      ]
        .join(" ")
        .toLowerCase();
      return !q || hay.includes(q);
    });
    const prev = mentionState.index || 0;
    mentionState = {
      open: true,
      items,
      index: items.length ? Math.min(prev, items.length - 1) : 0,
      start: at,
      end: pos,
    };
    renderMentionMenu();
  }

  async function loadChatAgents() {
    try {
      const data = await api("/api/chat/agents");
      if (Array.isArray(data.agents) && data.agents.length) {
        chatAgents = data.agents;
        if (!chatAgentById(activeChatAgentId)) {
          activeChatAgentId = chatAgentById(data.default) ? data.default : "advisor";
        }
      }
    } catch (_) {}
    renderChatAgentBar();
  }

  const PROPOSAL_TYPE_LABELS = {
    short_drama: "短剧",
    short_story: "短篇",
    serial: "长篇",
  };
  const PROPOSAL_STYLE_OPTIONS = [
    ["live", "真人"],
    ["3d", "3D"],
    ["anime", "动漫"],
    ["comic", "漫画"],
    ["ink", "水墨"],
  ];
  const PROPOSAL_ASPECT_OPTIONS = ["16:9", "9:16", "1:1", "4:3"];
  const PROPOSAL_AGE_OPTIONS = [
    ["4stages", "童年 / 少年 / 青年 / 成年（4段）"],
    ["3stages", "少年 / 青年 / 成年（3段）"],
    ["2stages", "少年 / 成年（2段）"],
    ["1stage", "只用成年（1段）"],
  ];

  function proposalTypeLabel(t) {
    return PROPOSAL_TYPE_LABELS[t] || t || "项目";
  }

  function proposalCardHtml(p) {
    const meta = p.meta || {};
    const reasons = p.reasons || [];
    const sb = meta.style_bible || {};
    const chars = meta.characters || [];
    const stages = meta.stage_cards || [];
    const scenes = meta.scenes || [];
    const props = meta.props || [];
    const reds = meta.red_lines || [];
    const ds = meta.dialogue_summary || {};
    const ev = p.evidence || {};
    const created = p.status === "created" && p.novel_id;
    const rec = p.recommended_type || "short_story";
    const recLabel = proposalTypeLabel(rec);
    const typeOptions =
      Array.isArray(p.type_options) && p.type_options.length
        ? p.type_options
        : ["short_drama", "short_story", "serial"].map((t) => ({
            type: t,
            label: proposalTypeLabel(t),
            desc: "",
            recommended: t === rec,
          }));
    const reasonHtml = reasons
      .map(
        (r) =>
          `<div class="proposal-reason ${r.hit ? "is-hit" : ""}">
            <strong>${r.hit ? "✓" : "—"} ${esc(r.label || r.key || "")}</strong>
            <span>${esc(r.value || "")}</span>
          </div>`
      )
      .join("");
    const charChips = chars.length
      ? chars
          .map((c) => {
            const stg = (c.stages || []).length
              ? `（${(c.stages || []).join("/")} · ${c.stage_count || (c.stages || []).length}段）`
              : "";
            return `<span class="proposal-chip proposal-chip--stage">${esc(c.name || "角色")}${esc(stg)}</span>`;
          })
          .join("")
      : `<span class="muted">未检测到角色</span>`;
    const stageChips = stages.length
      ? stages
          .slice(0, 12)
          .map(
            (c) =>
              `<span class="proposal-chip proposal-chip--stage" title="${esc(
                `${c.face_id || ""} · ${c.voice_id || ""}${c.narration_voice_id ? ` · 旁白 ${c.narration_voice_id}` : ""}`
              )}">${esc(c.stage_label || c.name || "")}${c.clothing ? ` · ${esc(String(c.clothing).slice(0, 16))}` : ""}</span>`
          )
          .join("")
      : "";
    const sceneChips = scenes.length
      ? scenes
          .map(
            (s) =>
              `<span class="proposal-chip">${esc(s.name || "场景")}${
                s.time_of_day ? ` · ${esc(s.time_of_day)}` : ""
              }</span>`
          )
          .join("")
      : `<span class="muted">未检测到场景</span>`;
    const propChips = props.length
      ? props.map((x) => `<span class="proposal-chip">${esc(x)}</span>`).join("")
      : `<span class="muted">未检测到道具</span>`;
    const redChips = reds.length
      ? reds.map((x) => `<span class="proposal-chip proposal-chip--red">${esc(x)}</span>`).join("")
      : `<span class="muted">无</span>`;
    const tagChips = (sb.style_tags || [])
      .map((x) => `<span class="proposal-chip">${esc(x)}</span>`)
      .join("");
    const aspectOpts = PROPOSAL_ASPECT_OPTIONS.map(
      (a) => `<option value="${a}" ${a === (meta.aspect || "16:9") ? "selected" : ""}>${a}</option>`
    ).join("");
    const styleOpts = PROPOSAL_STYLE_OPTIONS.map(
      ([v, l]) =>
        `<option value="${v}" ${v === (meta.style || "live") ? "selected" : ""}>${l}</option>`
    ).join("");
    const ageOpts = PROPOSAL_AGE_OPTIONS.map(
      ([v, l]) =>
        `<option value="${v}" ${v === (meta.age_split || "4stages") ? "selected" : ""}>${l}</option>`
    ).join("");
    const typeButtonTitle = (t, label) => {
      if (t === "short_drama") return "确认按短剧创建并进入短剧台";
      if (t === "short_story") return "按短篇创建";
      if (t === "serial") return "按长篇创建";
      return "创建" + label;
    };
    const typeButtons = typeOptions
      .map((opt) => {
        const t = opt.type;
        const label = opt.label || proposalTypeLabel(t);
        const isRec = t === rec;
        return `<button type="button" class="proposal-type-btn ${isRec ? "is-recommended" : ""}" data-proposal-type="${esc(
          t
        )}" ${created ? "disabled" : ""}>
          <strong>${isRec ? "★ " : ""}${esc(typeButtonTitle(t, label))}（${esc(t)}）</strong>
          <small>${esc(opt.desc || "")}</small>
        </button>`;
      })
      .join("");
    const fieldGrid = created
      ? ""
      : `<div class="proposal-card__grid">
          <label class="proposal-field">集数
            <input data-pf="episode_count" type="number" min="1" max="200" value="${esc(
              meta.episode_count ?? 4
            )}" />
          </label>
          <label class="proposal-field">单集时长（秒）
            <input data-pf="episode_sec" type="number" min="30" max="1800" value="${esc(
              meta.episode_sec ?? 300
            )}" />
          </label>
          <label class="proposal-field">画幅
            <select data-pf="aspect">${aspectOpts}</select>
          </label>
          <label class="proposal-field">风格
            <select data-pf="style">${styleOpts}</select>
          </label>
          <label class="proposal-field">年龄段拆分
            <select data-pf="age_split">${ageOpts}</select>
          </label>
        </div>`;
    const createdBlock = created
      ? `<div class="proposal-card__created">
          <span>已创建${esc(proposalTypeLabel(p.selected_type || rec))}《${esc(meta.title || p.novel_id)}》</span>
          <button type="button" class="primary" data-proposal-enter data-novel-id="${esc(
            p.novel_id
          )}" data-project-type="${esc(p.selected_type || rec)}">${
            (p.selected_type || rec) === "short_drama"
              ? "进入短剧台（提纯 / 短剧底稿）→"
              : (p.selected_type || rec) === "short_story"
              ? "进入书桌短篇写作页 →"
              : "进入书桌长篇写作页 →"
          }</button>
        </div>`
      : "";
    return `
      <div class="proposal-card__head">
        <h4>【项目创建确认卡】</h4>
        <span class="proposal-card__badge">推荐：${esc(recLabel)} · ${esc(rec)}</span>
        ${created ? `<span class="proposal-card__badge is-warn">已创建 · 幂等</span>` : ""}
        ${meta.files && meta.files.length ? `<span class="proposal-card__badge">文件 ${meta.files.length}</span>` : ""}
        ${meta.images && meta.images.length ? `<span class="proposal-card__badge">图片 ${meta.images.length}</span>` : ""}
      </div>
      <div class="proposal-card__summary">${esc(p.summary || "")}</div>
      <div class="proposal-card__reasons">${reasonHtml}</div>
      ${fieldGrid}
      <div class="proposal-policy">
        <strong>旁白/对白策略：</strong>${esc(ds.narration_policy || "旁白 = 画外音")}<br/>
        <strong>同屏短句：</strong>${esc(ds.dialogue_policy || "同屏短句 = 对白")}<br/>
        旁白 <strong>${esc(ds.narration_count ?? 0)}</strong> 条 · 同屏短句 <strong>${esc(
      ds.onscreen_dialogue_count ?? 0
    )}</strong> 条 · 纯动作/空镜 <strong>${esc(ds.action_count ?? 0)}</strong> 条
      </div>
      <details class="proposal-card__section" open>
        <summary>全局导演风格卡预览（未确认，创建后在短剧台确认冻结）</summary>
        <div class="proposal-card__chips">${tagChips || `<span class="muted">默认风格</span>`}</div>
        <div class="proposal-kv">
          <div><strong>参考气质（仅内部理解，不进 prompt）：</strong>${esc(sb.reference_vibe || "—")}</div>
          <div><strong>美术色彩：</strong>${esc(sb.art_color || "—")}</div>
          <div><strong>镜头语言：</strong>${esc(sb.camera_language || "—")}</div>
          <div><strong>声音旁白：</strong>${esc(sb.sound_narration || "—")}${
            sb.bgm ? ` ｜ BGM：${esc(sb.bgm)}` : ""
          }</div>
        </div>
      </details>
      <details class="proposal-card__section" open>
        <summary>角色 / 场景 / 道具 / 红线预览</summary>
        <div class="proposal-kv">
          <div><strong>角色（${esc(chars.length)}）：</strong><div class="proposal-card__chips">${charChips}</div></div>
          ${
            stageChips
              ? `<div><strong>角色阶段卡（${esc(stages.length)}）：</strong><div class="proposal-card__chips">${stageChips}</div></div>`
              : ""
          }
          <div><strong>场景（${esc(scenes.length)}）：</strong><div class="proposal-card__chips">${sceneChips}</div></div>
          <div><strong>道具（${esc(props.length)}）：</strong><div class="proposal-card__chips">${propChips}</div></div>
          <div><strong>红线 / 合规约束（${esc(reds.length)}）：</strong><div class="proposal-card__chips">${redChips}</div></div>
        </div>
      </details>
      ${
        meta.episodes_preview && meta.episodes_preview.length
          ? `<details class="proposal-card__section" data-proposal-eps>
              <summary>分集主卡骨架（${esc(meta.episodes_preview.length)} 集 · 场次详情懒加载）</summary>
              <div class="proposal-ep-list">
                ${meta.episodes_preview
                  .map(
                    (ep) => `<div class="proposal-ep-row" data-ep-row="${esc(ep.index)}">
                      <div class="proposal-ep-head">
                        <strong>第 ${esc(ep.index)} 集 · ${esc(ep.title || "")}</strong>
                        <span class="proposal-chip">${esc(ep.scenes_count || 0)} 场</span>
                        <span class="proposal-chip">${esc(ep.emotion || "未标情绪")}</span>
                        <span class="proposal-chip">${esc(ep.target_sec || meta.episode_sec || 300)} 秒</span>
                        <button type="button" class="ghost" data-proposal-ep="${esc(ep.index)}">加载场次详情</button>
                      </div>
                      <div class="muted proposal-ep-meta">${esc(ep.hook ? "钩子：" + ep.hook : "")} ${esc(
                        ep.summary ? " · 摘要：" + ep.summary : ""
                      )}</div>
                      <div class="proposal-ep-detail" data-ep-detail="${esc(ep.index)}" hidden></div>
                    </div>`
                  )
                  .join("")}
              </div>
            </details>`
          : ""
      }
      ${createdBlock}
      <div class="proposal-card__types">${typeButtons}</div>
      <div class="proposal-card__footer">
        <span class="proposal-card__status" data-proposal-status>${
          created
            ? "已创建，重复点击不会重复建项目（幂等）"
            : "点上面任类型按钮直接创建并跳转；创建前可先改元数据。短剧 → 视频工作室短剧底稿；短篇/长篇 → 书桌写作页。"
        }</span>
        <span class="muted">内容 hash：${esc(String(p.content_hash || "").slice(0, 10))} · 同一对话/同内容幂等</span>
      </div>
    `;
  }

  function confirmCrossIntentChoice(proposal, targetType) {
    return new Promise((resolve) => {
      const rec = proposal.recommended_type || "short_drama";
      const recLabel = proposalTypeLabel(rec);
      const targetLabel = proposalTypeLabel(targetType);
      const overlay = document.createElement("div");
      overlay.className = "proposal-confirm-overlay";
      overlay.innerHTML = `<div class="proposal-confirm-dialog" role="dialog" aria-modal="true">
        <h4>跨意图二次确认</h4>
        <p>内容解析推荐创建为「${esc(recLabel)}」（${esc(rec)}），因为检测到内容包含<strong>分场 / 分镜 / 多年龄段角色</strong>等短剧结构。</p>
        <p>你选择的是「${esc(targetLabel)}」（${esc(targetType)}）：创建后<strong>不会</strong>生成短剧底稿，也不会接入视频流水线，而是进入书桌写作页。</p>
        <p>确定仍要创建为「${esc(targetLabel)}」吗？</p>
        <div class="row">
          <button type="button" class="ghost" data-ci-cancel>返回改选${esc(recLabel)}</button>
          <button type="button" class="primary" data-ci-ok>仍创建为${esc(targetLabel)}</button>
        </div>
      </div>`;
      const close = (val) => {
        overlay.remove();
        document.removeEventListener("keydown", onKey);
        resolve(val);
      };
      const onKey = (e) => {
        if (e.key === "Escape") close(false);
      };
      overlay.querySelector("[data-ci-cancel]").onclick = () => close(false);
      overlay.querySelector("[data-ci-ok]").onclick = () => close(true);
      overlay.addEventListener("click", (e) => {
        if (e.target === overlay) close(false);
      });
      document.addEventListener("keydown", onKey);
      document.body.appendChild(overlay);
      overlay.querySelector("[data-ci-ok]").focus();
    });
  }

  function collectProposalEdits(card, proposal) {
    const meta = proposal.meta || {};
    const val = (name) => card.querySelector(`[data-pf="${name}"]`)?.value;
    const ep = Number(val("episode_count"));
    const sec = Number(val("episode_sec"));
    return {
      episode_count: Number.isFinite(ep) && ep > 0 ? Math.round(ep) : meta.episode_count,
      episode_sec: Number.isFinite(sec) && sec > 0 ? Math.round(sec) : meta.episode_sec,
      aspect: val("aspect") || meta.aspect || "16:9",
      style: val("style") || meta.style || "live",
      age_split: val("age_split") || meta.age_split || "4stages",
    };
  }

  async function routeProposalCreated(res, proposal) {
    const nid = res?.novel_id || res?.novel?.id || proposal?.novel_id;
    if (!nid) return;
    await refreshBooks();
    const fmt = res?.format || res?.novel?.format || proposal?.selected_type || proposal?.recommended_type;
    const route = res?.route || {};
    if (fmt === "short_drama" || route.kind === "video") {
      await openNovel(nid, { page: route.page || "purify" });
      status("短剧已创建：直接进入视频工作室「提纯 / 短剧底稿」页，不进小说书桌，不自动批量生成。", "ok");
    } else {
      await openNovel(nid);
      tab = "text";
      syncTabs();
      renderToolbar();
      renderPanel();
      status(
        fmt === "short_story"
          ? "短篇已创建：直接进入书桌短篇写作页（不自动批量生成）。"
          : "长篇已创建：直接进入书桌长篇写作页（不自动批量生成）。",
        "ok"
      );
    }
  }

  async function createFromProposalCard(card, btn) {
    const proposal = card._proposal;
    if (!proposal || card._creating) return;
    const targetType = btn?.dataset?.proposalType || proposal.recommended_type || "short_story";
    const rec = proposal.recommended_type || "short_drama";
    let confirmOverride = false;
    if (rec === "short_drama" && targetType !== "short_drama") {
      const ok = await confirmCrossIntentChoice(proposal, targetType);
      if (!ok) return;
      confirmOverride = true;
    }
    const edits = collectProposalEdits(card, proposal);
    const statusEl = card.querySelector("[data-proposal-status]");
    const allBtns = Array.from(card.querySelectorAll("[data-proposal-type]"));
    card._creating = true;
    allBtns.forEach((b) => {
      b.disabled = true;
      b.classList.toggle("is-creating", b === btn);
    });
    if (statusEl) {
      statusEl.textContent = `正在创建${proposalTypeLabel(targetType)}项目…`;
      statusEl.classList.remove("is-err");
    }
    try {
      const res = await api("/api/chat/proposal/create", {
        method: "POST",
        body: JSON.stringify({
          proposal_id: proposal.id,
          project_type: targetType,
          episode_count: edits.episode_count,
          episode_sec: edits.episode_sec,
          aspect: edits.aspect,
          style: edits.style,
          age_split: edits.age_split,
          confirm_override: confirmOverride,
        }),
      });
      const nextProposal = res.proposal || {
        ...proposal,
        status: "created",
        selected_type: res.format,
        novel_id: res.novel_id,
      };
      card._proposal = nextProposal;
      card._creating = false;
      try {
        await refreshChat();
      } catch (_) {}
      try {
        await routeProposalCreated(res, nextProposal);
      } catch (routeErr) {
        status(routeErr.message || "项目已创建，但跳转失败", "err");
      }
    } catch (err) {
      card._creating = false;
      allBtns.forEach((b) => {
        b.disabled = false;
        b.classList.remove("is-creating");
      });
      if (statusEl) {
        statusEl.textContent = "创建失败：" + (err.message || "未知错误");
        statusEl.classList.add("is-err");
      }
      status(err.message || "创建失败", "err");
    }
  }

  async function loadProposalEpisodeDetail(card, ep, btn) {
    const pid = card._proposal?.id;
    if (!pid || !ep) return;
    const box = card.querySelector(`[data-ep-detail="${ep}"]`);
    if (!box) return;
    if (box.dataset.loaded === "1") {
      box.hidden = !box.hidden;
      if (btn) btn.textContent = box.hidden ? "加载场次详情" : "收起场次详情";
      return;
    }
    if (btn) {
      btn.disabled = true;
      btn.textContent = "加载中…";
    }
    box.hidden = false;
    box.innerHTML = `<p class="muted">正在懒加载第 ${esc(ep)} 集场次详情…</p>`;
    try {
      const data = await api(`/api/chat/proposal/${encodeURIComponent(pid)}/episode/${encodeURIComponent(ep)}`);
      const scenes = data.scenes || [];
      box.innerHTML = scenes.length
        ? scenes
            .map((sc) => {
              const narr = (sc.narration || []).map((x) => `<li>旁白：${esc(x)}</li>`).join("");
              const dlgs = (sc.dialogues || [])
                .map((d) => {
                  const vo = d.voiceover || d.dialogue_mode === "offscreen_voiceover";
                  return `<li>${vo ? "画外音" : "对白"}${d.speaker ? `（${esc(d.speaker)}）` : ""}：${esc(d.text || "")}</li>`;
                })
                .join("");
              const acts = (sc.action || []).slice(0, 4).map((x) => `<li>动作：${esc(x)}</li>`).join("");
              return `<div class="proposal-scene-detail">
                <div class="proposal-scene-title"><strong>第${esc(sc.scene_no)}场 · ${esc(sc.title || sc.location || "")}</strong>
                  <span class="proposal-chip">${esc(sc.location || "")}${sc.time_of_day ? " · " + esc(sc.time_of_day) : ""}</span>
                  ${sc.emotion ? `<span class="proposal-chip">${esc(sc.emotion)}</span>` : ""}
                </div>
                <ul class="proposal-scene-lines">${acts}${dlgs}${narr}</ul>
              </div>`;
            })
            .join("") + `<p class="muted">场次详情按需加载，未一次性写入首屏四集厚剧本。</p>`
        : `<p class="muted">该集暂无场次明细。</p>`;
      box.dataset.loaded = "1";
      if (btn) btn.textContent = "收起场次详情";
    } catch (err) {
      box.innerHTML = `<p class="proposal-card__status is-err">加载失败：${esc(err.message || "")}</p>`;
      if (btn) {
        btn.disabled = false;
        btn.textContent = "重试加载";
      }
    }
  }

  function makeProposalCardEl(proposal) {
    const card = document.createElement("section");
    card.className = "proposal-card";
    card.dataset.proposalId = proposal?.id || "";
    card.dataset.recommendedType = proposal?.recommended_type || "";
    card._proposal = proposal || {};
    card.innerHTML = proposalCardHtml(proposal || {});
    card.addEventListener("click", (e) => {
      const typeBtn = e.target.closest("[data-proposal-type]");
      if (typeBtn && card.contains(typeBtn)) {
        e.preventDefault();
        createFromProposalCard(card, typeBtn);
        return;
      }
      const epBtn = e.target.closest("[data-proposal-ep]");
      if (epBtn && card.contains(epBtn)) {
        e.preventDefault();
        loadProposalEpisodeDetail(card, epBtn.dataset.proposalEp, epBtn);
        return;
      }
      const enterBtn = e.target.closest("[data-proposal-enter]");
      if (enterBtn && card.contains(enterBtn)) {
        e.preventDefault();
        const nid = enterBtn.dataset.novelId || card._proposal?.novel_id;
        const fmt = enterBtn.dataset.projectType || card._proposal?.selected_type;
        if (!nid) return;
        routeProposalCreated(
          { novel_id: nid, format: fmt, route: fmt === "short_drama" ? { kind: "video", page: "purify" } : { kind: "desk" } },
          card._proposal
        ).catch((err) => status(err.message || "打开项目失败", "err"));
      }
    });
    return card;
  }

  let chatStreamState = { active: false, chatId: "", assistantIdx: -1, stopRequested: false };
  /** 切换会话/新开对话时递增；旧流式请求的回包据此丢弃，避免把旧回复写回新会话。 */
  let chatStreamEpoch = 0;
  let sideChatOpen = false;

  /** 切换会话前：中止并停掉仍在进行的流式回复，重置流式 UI 状态。 */
  async function resetChatStreamForSwitch() {
    const wasActive = !!chatStreamState.active;
    const oldChatId = chatStreamState.chatId || chat?.id || "";
    chatStreamEpoch += 1;
    if (chatStreamAbort) {
      try {
        chatStreamAbort.abort();
      } catch (_) {}
    }
    chatStreamAbort = null;
    chatStreamState = { active: false, chatId: "", assistantIdx: -1, stopRequested: false, detached: false };
    clearChatFlowProgress();
    setChatQueueCount(0);
    updateChatStreamUI();
    if (wasActive && oldChatId) {
      try {
        await api("/api/chat/stop", {
          method: "POST",
          body: JSON.stringify({ chat_id: oldChatId }),
        });
      } catch (_) {}
    }
  }

  const TASK_ACTION_LABELS = {
    pause: { label: "暂停" },
    resume: { label: "继续" },
    skip: { label: "跳过当前" },
    stop: { label: "停止任务", danger: true },
    retry_failed: { label: "重试失败镜头", danger: false },
    clear_queue: { label: "清空队列", danger: true },
    refresh: { label: "刷新状态" },
  };

  function mkEl(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = String(text);
    return e;
  }

  function mkBtn(label, cls, onClick) {
    const b = mkEl("button", cls || "ghost chat-mini-btn", label);
    b.type = "button";
    if (onClick) b.onclick = onClick;
    return b;
  }

  function appendBlockToLastAssistant(block) {
    if (!chat) chat = { messages: [] };
    chat.messages = chat.messages || [];
    let last = null;
    for (let i = chat.messages.length - 1; i >= 0; i--) {
      if (chat.messages[i]?.role === "assistant") {
        last = chat.messages[i];
        break;
      }
    }
    if (!last) {
      last = { role: "assistant", content: "", agent: "总控", blocks: [] };
      chat.messages.push(last);
    }
    last.blocks = Array.isArray(last.blocks) ? last.blocks : [];
    last.blocks.push(block);
  }

  function updateConfirmCardLocal(confirmId, patch) {
    for (const m of chat?.messages || []) {
      for (const b of m.blocks || []) {
        if (b && b.type === "confirm" && b.data && b.data.confirm_id === confirmId) {
          Object.assign(b.data, patch || {});
        }
      }
    }
  }

  async function runConfirmDecision(confirmId, decision, btnWrap) {
    if (!confirmId) return;
    if (btnWrap) btnWrap.querySelectorAll("button").forEach((b) => (b.disabled = true));
    status(decision === "cancel" ? "正在取消…" : "正在执行…");
    try {
      const res = await api("/api/chat/confirm", {
        method: "POST",
        body: JSON.stringify({ confirm_id: confirmId, decision }),
      });
      const statusVal = res.status || res.card?.data?.status || "";
      updateConfirmCardLocal(confirmId, {
        status: statusVal,
        message: res.message || res.card?.data?.message || "",
        snapshot: res.snapshot || res.card?.data?.snapshot || "",
        result: res.result,
      });
      const cid = chat?.id || "";
      if (cid) {
        try {
          chat = await api("/api/chat?chat_id=" + encodeURIComponent(cid));
        } catch (_) {}
      }
      renderChat();
      status(res.message || (decision === "cancel" ? "已取消" : "已执行"), res.ok ? "ok" : "err");
      const nid = res.card?.data?.novel_id || "";
      await refreshCurrentView(nid && current?.id === nid ? nid : "");
    } catch (err) {
      if (btnWrap) btnWrap.querySelectorAll("button").forEach((b) => (b.disabled = false));
      status(err.message || "操作失败", "err");
    }
  }

  async function chatTaskAction(action, novelId, payload) {
    const cid = chat?.id || "";
    const nid = novelId || current?.id || chat?.novel_id || "";
    try {
      const res = await api("/api/chat/task-action", {
        method: "POST",
        body: JSON.stringify({ chat_id: cid, novel_id: nid, action, payload: payload || {} }),
      });
      if (res.need_confirm && res.card) {
        appendBlockToLastAssistant(res.card);
        renderChat();
        status(res.message || "已生成确认卡，请确认后执行", "ok");
        return;
      }
      if (res.ok === false && (res.error || res.message)) {
        return status(res.error || res.message, "err");
      }
      if (res.snapshot) {
        const snap = res.snapshot;
        let updated = false;
        for (const m of chat?.messages || []) {
          for (const b of m.blocks || []) {
            if (
              b &&
              b.type === "progress" &&
              (b.data?.novel_id === snap.novel_id || !b.data?.novel_id || b.data?.novel_id === nid)
            ) {
              b.data = snap;
              updated = true;
            }
          }
        }
        if (!updated) appendBlockToLastAssistant({ type: "progress", data: snap });
        renderChat();
      }
      status(res.message || (res.ok ? "已执行" : "操作完成"), res.ok === false ? "err" : "ok");
    } catch (err) {
      status(err.message || "任务操作失败", "err");
    }
  }

  async function previewChatClip(novelId, clipId) {
    const nid = novelId || current?.id || chat?.novel_id || "";
    if (!nid || !clipId) return;
    try {
      const det = await api(
        `/api/chat/clip-detail?novel_id=${encodeURIComponent(nid)}&clip_id=${encodeURIComponent(clipId)}`
      );
      const block = {
        type: "preview",
        data: {
          title: `镜头 ${det.clip_id} · 第${det.ep || "?"}集`,
          clip_id: det.clip_id,
          ep: det.ep,
          novel_id: nid,
          visual: det.shot?.visual || "",
          dialogue: det.shot?.dialogue || "",
          media: det.previews || [],
          note: "单镜重跑后可在此预览分镜首帧/成片。",
        },
      };
      appendBlockToLastAssistant(block);
      renderChat();
      status(`已加载镜头 ${clipId} 预览`, "ok");
    } catch (err) {
      status(err.message || "预览失败", "err");
    }
  }

  function buildProgressBlock(d) {
    const wrap = mkEl("div", "chat-block chat-block-progress");
    const head = mkEl("div", "chat-block__head");
    head.append(mkEl("strong", "chat-block__title", d.title ? `任务进度 · ${d.title}` : "任务进度"));
    const st = String(d.status || "idle");
    const badgeCls =
      st === "running" ? "is-run" : st === "paused" ? "is-warn" : st === "error" ? "is-err" : st === "done" ? "is-ok" : "is-idle";
    head.append(mkEl("span", `chat-badge ${badgeCls}`, d.status_label || "空闲"));
    head.append(mkEl("span", "chat-block__pct", `${Number(d.percent) || 0}%`));
    wrap.append(head);
    if (d.message) wrap.append(mkEl("p", "chat-block__sub", d.message));
    const bar = mkEl("div", "chat-progress-bar");
    const fill = mkEl("div", "chat-progress-fill");
    fill.style.width = `${Math.max(0, Math.min(100, Number(d.percent) || 0))}%`;
    bar.append(fill);
    wrap.append(bar);
    if (d.active || d.control?.pause) {
      const tags = mkEl("div", "chat-progress-tags");
      if (d.control?.pause) tags.append(mkEl("span", "chat-tag is-warn", "已暂停"));
      if (d.control?.skip) tags.append(mkEl("span", "chat-tag is-warn", "将跳过当前"));
      if (d.control?.stop) tags.append(mkEl("span", "chat-tag is-err", "停止中"));
      if (tags.childNodes.length) wrap.append(tags);
    }
    const nowBits = [];
    if (d.current) nowBits.push("当前：" + d.current + (d.current_step ? ` · ${d.current_step}` : ""));
    if (d.denoise) nowBits.push("去噪：" + d.denoise);
    if (d.decode) nowBits.push("解码/审片：" + d.decode);
    if (nowBits.length) wrap.append(mkEl("div", "chat-progress-now", nowBits.join(" ｜ ")));
    const grid = mkEl("div", "chat-progress-grid");
    const failedIds = Array.isArray(d.failed_ids) ? d.failed_ids : [];
    const failedText = d.failed_count
      ? `${d.failed_count}（${failedIds.slice(0, 4).join("、")}${failedIds.length > 4 ? "…" : ""}）`
      : "0";
    const cells = [
      ["镜头完成", `${Number(d.finished) || 0}/${Number(d.total) || 0}`],
      ["队列剩余", String(Number(d.queue_remaining) || 0)],
      ["失败镜头", failedText],
      ["引擎", `本地 ${Number(d.local_count) || 0} / API ${Number(d.api_count) || 0}`],
      ["预算/费用", `${d.budget?.cap != null ? "上限 ¥" + d.budget.cap : "未设上限"} · 已用 ¥${Number(d.cost) || 0}`],
      ["更新时间", d.updated_human || d.updated_at || "—"],
    ];
    for (const [k, v] of cells) {
      const c = mkEl("div", "chat-progress-cell");
      c.append(mkEl("span", "k", k), mkEl("span", "v", v));
      grid.append(c);
    }
    wrap.append(grid);
    const actWrap = mkEl("div", "chat-block__actions");
    const actions = Array.isArray(d.actions) && d.actions.length ? d.actions : ["refresh"];
    for (const a of actions) {
      const meta = TASK_ACTION_LABELS[a] || { label: a };
      actWrap.append(
        mkBtn(meta.label, "chat-mini-btn" + (meta.danger ? " is-danger" : ""), () => chatTaskAction(a, d.novel_id))
      );
    }
    wrap.append(actWrap);
    return wrap;
  }

  function buildTableBlock(d) {
    const wrap = mkEl("div", "chat-block chat-block-table");
    const head = mkEl("div", "chat-block__head");
    head.append(mkEl("strong", "chat-block__title", d.title || "数据表"));
    if (d.total != null) head.append(mkEl("span", "chat-badge is-idle", `共 ${d.total} 条`));
    wrap.append(head);
    const rows = Array.isArray(d.rows) ? d.rows : [];
    const cols = Array.isArray(d.columns) ? d.columns : [];
    if (!rows.length) {
      wrap.append(mkEl("p", "chat-block__sub muted", d.note || "暂无数据"));
      return wrap;
    }
    const scroll = mkEl("div", "chat-table-scroll");
    const table = mkEl("table", "chat-table");
    const actsEnabled = Array.isArray(d.actions)
      ? d.actions.includes("preview") || d.actions.includes("rerun") || d.actions.includes("switch_api")
      : false;
    const failedIds = rows.map((r) => r.clip_id).filter((cid) => cid && rows.find((r) => r.clip_id === cid)?.failed);
    const batchSwitchIds = Array.isArray(d.actions) && d.actions.includes("switch_api")
      ? Array.from(new Set(rows.filter((r) => r.clip_id && (r.failed || failedIds.includes(r.clip_id))).map((r) => r.clip_id)))
      : [];
    if (Array.isArray(d.actions) && d.actions.includes("switch_api") && batchSwitchIds.length > 1) {
      head.append(
        mkBtn("失败镜切 API", "chat-mini-btn is-warn", (e) => {
          e.stopPropagation();
          chatTaskAction("switch_api", d.novel_id || current?.id || chat?.novel_id, { clip_ids: batchSwitchIds });
        })
      );
    }
    const thead = mkEl("thead");
    const trh = mkEl("tr");
    cols.forEach((c) => trh.append(mkEl("th", "", c)));
    if (actsEnabled) trh.append(mkEl("th", "", "操作"));
    thead.append(trh);
    table.append(thead);
    const tbody = mkEl("tbody");
    rows.forEach((row) => {
      const tr = mkEl("tr");
      if (row.failed) tr.classList.add("is-failed");
      const cells = Array.isArray(row.cells) ? row.cells : cols.map((c) => row[c] ?? "");
      cells.forEach((cell) => {
        const td = mkEl("td");
        td.textContent = cell != null && typeof cell === "object" ? JSON.stringify(cell) : String(cell ?? "—");
        tr.append(td);
      });
      if (actsEnabled) {
        const td = mkEl("td", "chat-table-actions");
        const cid = row.clip_id || "";
        if (d.actions.includes("preview") && cid) {
          td.append(
            mkBtn("预览", "chat-mini-btn", (e) => {
              e.stopPropagation();
              previewChatClip(d.novel_id || current?.id || chat?.novel_id, cid);
            })
          );
        }
        if (d.actions.includes("rerun") && cid) {
          td.append(
            mkBtn(row.failed ? "重跑" : "重跑", "chat-mini-btn is-danger", (e) => {
              e.stopPropagation();
              chatTaskAction("retry_clip", d.novel_id || current?.id || chat?.novel_id, { clip_ids: [cid] });
            })
          );
        }
        if (d.actions.includes("switch_api") && cid) {
          td.append(
            mkBtn("切换 API", "chat-mini-btn is-warn", (e) => {
              e.stopPropagation();
              chatTaskAction("switch_api", d.novel_id || current?.id || chat?.novel_id, { clip_ids: [cid] });
            })
          );
        }
        tr.append(td);
      }
      tbody.append(tr);
    });
    table.append(tbody);
    scroll.append(table);
    wrap.append(scroll);
    if (d.note) wrap.append(mkEl("p", "chat-block__foot muted", d.note));
    if (Array.isArray(d.sources) && d.sources.length) {
      wrap.append(mkEl("p", "chat-block__foot muted", "来源：" + d.sources.join(" / ")));
    }
    return wrap;
  }

  function buildPreviewBlock(d) {
    const wrap = mkEl("div", "chat-block chat-block-preview");
    const head = mkEl("div", "chat-block__head");
    head.append(mkEl("strong", "chat-block__title", d.title || `镜头 ${d.clip_id || ""}`));
    if (d.clip_id) head.append(mkEl("span", "chat-badge is-idle", d.clip_id));
    wrap.append(head);
    if (d.visual) wrap.append(mkEl("p", "chat-preview-visual", d.visual));
    if (d.dialogue) wrap.append(mkEl("p", "chat-preview-dialogue", "台词：" + d.dialogue));
    const media = Array.isArray(d.media) ? d.media : [];
    if (media.length) {
      const grid = mkEl("div", "chat-preview-media");
      for (const m of media) {
        if (!m || !m.url) continue;
        const fig = mkEl("figure", "chat-preview-item");
        const isVideo = m.kind === "video" || /\.mp4(\?|$)/i.test(m.url);
        if (isVideo) {
          const v = mkEl("video");
          v.controls = true;
          v.preload = "metadata";
          v.src = m.url;
          fig.append(v);
        } else {
          const img = mkEl("img");
          img.loading = "lazy";
          img.src = m.url;
          img.alt = m.label || "预览";
          fig.append(img);
        }
        fig.append(mkEl("figcaption", "muted", m.label || (isVideo ? "视频" : "图片")));
        grid.append(fig);
      }
      wrap.append(grid);
    } else if (d.note) {
      wrap.append(mkEl("p", "chat-block__sub muted", d.note));
    }
    const actWrap = mkEl("div", "chat-block__actions");
    if (d.clip_id) {
      actWrap.append(
        mkBtn("重跑此镜", "chat-mini-btn is-danger", () =>
          chatTaskAction("retry_clip", d.novel_id || current?.id || chat?.novel_id, { clip_ids: [d.clip_id] })
        )
      );
      actWrap.append(
        mkBtn("切换 API 重跑", "chat-mini-btn is-warn", () =>
          chatTaskAction("switch_api", d.novel_id || current?.id || chat?.novel_id, { clip_ids: [d.clip_id] })
        )
      );
    }
    if (actWrap.childNodes.length) wrap.append(actWrap);
    return wrap;
  }

  function buildStepsBlock(d) {
    const det = mkEl("details", "chat-block chat-block-steps");
    const sum = mkEl("summary", "chat-steps-summary");
    sum.append(mkEl("strong", "", d.title || "执行步骤"));
    if (d.summary) sum.append(mkEl("span", "muted", " · " + d.summary));
    det.append(sum);
    const ol = mkEl("ol", "chat-steps-list");
    for (const st of Array.isArray(d.steps) ? d.steps : []) {
      const li = mkEl("li", "chat-step");
      const dotCls =
        st.status === "running"
          ? "is-run"
          : st.status === "pending"
            ? "is-idle"
            : st.status === "stopped"
              ? "is-warn"
              : st.status === "error"
                ? "is-err"
                : "is-ok";
      const dot = mkEl("span", "chat-step__dot " + dotCls);
      const main = mkEl("div", "chat-step__main");
      const top = mkEl("div", "chat-step__top");
      top.append(mkEl("span", "chat-step__name", st.name || "步骤"));
      if (st.status === "running") top.append(mkEl("span", "chat-badge is-run", "进行中"));
      if (st.status === "stopped") top.append(mkEl("span", "chat-badge is-warn", "已停止"));
      if (st.ms) top.append(mkEl("span", "chat-step__ms muted", st.ms >= 1000 ? `${(st.ms / 1000).toFixed(1)}s` : `${st.ms}ms`));
      if (st.status === "running" && st.step_id) {
        const stopBtn = mkBtn("停止此步", "chat-mini-btn is-danger chat-step-stop", (e) => {
          e.stopPropagation();
          stopChatStep(st.step_id, stopBtn);
        });
        top.append(stopBtn);
      }
      main.append(top);
      if (st.detail) main.append(mkEl("div", "chat-step__detail muted", st.detail));
      li.append(dot, main);
      ol.append(li);
    }
    det.append(ol);
    return det;
  }

  function buildConfirmBlock(d) {
    const wrap = mkEl("div", `chat-block chat-block-confirm risk-${esc(d.risk || "medium")}`);
    const head = mkEl("div", "chat-block__head");
    head.append(mkEl("strong", "chat-block__title", d.title || "请确认操作"));
    const riskLabel = d.risk === "high" ? "高风险" : d.risk === "low" ? "低风险" : "中风险";
    head.append(mkEl("span", "chat-badge " + (d.risk === "high" ? "is-err" : "is-warn"), riskLabel));
    const statusVal = String(d.status || "pending");
    const stLabel = statusVal === "confirmed" ? "已执行" : statusVal === "cancelled" ? "已取消" : statusVal === "failed" ? "失败" : "待确认";
    const stCls = statusVal === "confirmed" ? "is-ok" : statusVal === "cancelled" ? "is-idle" : statusVal === "failed" ? "is-err" : "is-warn";
    head.append(mkEl("span", `chat-badge ${stCls}`, stLabel));
    wrap.append(head);
    if (d.summary) wrap.append(mkEl("p", "chat-confirm-summary", d.summary));
    const changes = Array.isArray(d.changes) ? d.changes : [];
    if (changes.length) {
      const ul = mkEl("ul", "chat-confirm-changes");
      for (const c of changes) {
        const li = mkEl("li");
        const label = c.label || c.field || c.key || "";
        const before = c.before != null ? String(c.before) : "";
        const after = c.after != null ? String(c.after) : "";
        li.textContent = label
          ? `${label}：${before ? before + " → " : ""}${after}`
          : `${before}${before && after ? " → " : ""}${after}`;
        ul.append(li);
      }
      wrap.append(ul);
    }
    const metaBits = [];
    if (d.impact) metaBits.push("影响：" + d.impact);
    if (d.cost) metaBits.push("费用：" + d.cost);
    if (metaBits.length) wrap.append(mkEl("p", "chat-confirm-meta", metaBits.join(" ｜ ")));
    if (statusVal === "pending") {
      const actions = mkEl("div", "chat-block__actions chat-confirm-actions");
      const okBtn = mkBtn("确认执行", "primary chat-mini-btn", () => runConfirmDecision(d.confirm_id, "confirm", actions));
      const cancelBtn = mkBtn("取消", "ghost chat-mini-btn", () => runConfirmDecision(d.confirm_id, "cancel", actions));
      actions.append(okBtn, cancelBtn);
      wrap.append(actions);
      wrap.append(mkEl("p", "chat-block__foot muted", "确认后才会执行；执行前自动保存作品快照，可撤回。"));
    } else {
      const msg = d.message || (statusVal === "confirmed" ? "已执行完成。" : statusVal === "cancelled" ? "已取消，未做任何修改。" : "执行失败。");
      wrap.append(mkEl("p", "chat-confirm-result", msg));
      const snapName = d.snapshot || d.result?.snapshot || "";
      if (snapName) wrap.append(mkEl("p", "chat-block__foot muted", "已留快照：" + snapName));
    }
    return wrap;
  }

  const SUGGEST_IGNORE = new Set([
    "停止本轮",
    "发送",
    "继续",
    "暂停",
    "重试",
    "刷新状态",
    "确认执行",
    "取消",
    "下一步",
    "根据对话创建",
    "新开对话",
    "历史对话",
  ]);

  /** 从助手回复里提取「可点击选项」短语；只生成建议卡，不在这里放创建项目按钮。 */
  function extractReplySuggestions(content) {
    const text = cleanChatText(content || "");
    if (!text) return null;
    const options = [];
    const cueRe = /(回一句|回我|回复|告诉我|选一个|选哪个|选择|定一个|确认一下|还是)/;
    const pairRe = /[「『“"][^」』”"]+[」』”"]\s*(或|还是|\/|｜)\s*[「『“"]/;
    const quoteRe = /[「『“"]([^「」『』“”"\n]{2,24})[」』”"]/g;
    for (const sent of text.split(/[。！？!?\n]+/)) {
      const quotes = [];
      let m;
      quoteRe.lastIndex = 0;
      while ((m = quoteRe.exec(sent))) quotes.push(m[1].trim());
      if (!quotes.length) continue;
      if (!cueRe.test(sent) && !pairRe.test(sent)) continue;
      for (const q of quotes) {
        if (!q || options.includes(q)) continue;
        if (SUGGEST_IGNORE.has(q) || /^根据对话创建/.test(q)) continue;
        if (q.length > 18 || /[，,；;。！？]| vs | × /.test(q)) continue;
        if (sent.includes(`点「${q}」`) || sent.includes(`点"${q}"`)) continue;
        options.push(q);
      }
    }
    if (!options.length) return null;
    return {
      type: "suggest",
      data: {
        title: "下一步建议",
        options: options.slice(0, 4),
        hint: "点选项可直接发送；也可以在输入框里补充其他要求。",
      },
    };
  }

  function buildSuggestBlock(d, ctx = {}) {
    const picked = String(ctx.picked || d.picked || "");
    const wrap = mkEl("div", "chat-block chat-block-suggest");
    const head = mkEl("div", "chat-block__head");
    head.append(mkEl("strong", "chat-block__title", d.title || "下一步建议"));
    head.append(mkEl("span", "chat-badge is-ok", "建议卡"));
    wrap.append(head);
    const options = Array.isArray(d.options) ? d.options.filter(Boolean) : [];
    if (options.length) {
      const row = mkEl("div", "chat-suggest-options");
      for (const opt of options) {
        const label = typeof opt === "string" ? opt : opt?.label || opt?.text || "";
        if (!label) continue;
        const btn = mkBtn(label, "chat-suggest-btn", () => {
          if (picked) return;
          row.querySelectorAll("button").forEach((b) => (b.disabled = true));
          btn.classList.add("is-picked");
          if (typeof ctx.onPick === "function") ctx.onPick(label);
          sendSuggestedReply(label);
        });
        btn.title = picked === label ? "已作为回复发送" : "点击直接把这句话发出去";
        if (picked) {
          if (picked === label) {
            btn.classList.add("is-picked");
            btn.textContent = label + " ✓";
          } else {
            btn.disabled = true;
          }
        }
        row.append(btn);
      }
      if (row.childElementCount) wrap.append(row);
    }
    if (d.hint) wrap.append(mkEl("p", "chat-block__foot muted", d.hint));
    return wrap;
  }

  /** 当前真正可见的对话输入框（卡片模式 / 项目抽屉 / 主对话）。 */
  function activeChatComposer() {
    const cands = [
      [$("card-chat-text"), $("card-chat-send")],
      [$("side-chat-text"), $("side-chat-send")],
      [$("chat-text"), $("chat-send")],
    ];
    for (const [ta, btn] of cands) {
      if (ta && btn && ta.offsetParent !== null && !btn.disabled) return [ta, btn];
    }
    for (const [ta, btn] of cands) {
      if (ta && btn) return [ta, btn];
    }
    return [null, null];
  }

  function sendSuggestedReply(text) {
    const msg = String(text || "").trim();
    if (!msg) return;
    const [ta, btn] = activeChatComposer();
    if (!ta || !btn) return;
    ta.value = msg;
    ta.dispatchEvent(new Event("input", { bubbles: true }));
    btn.click();
  }

  function renderBlockEl(block) {
    if (!block || typeof block !== "object") return mkEl("div");
    const d = block.data && typeof block.data === "object" ? block.data : block;
    switch (block.type) {
      case "progress":
        return buildProgressBlock(d);
      case "table":
        return buildTableBlock(d);
      case "steps":
        return buildStepsBlock(d);
      case "confirm":
        return buildConfirmBlock(d);
      case "preview":
        return buildPreviewBlock(d);
      case "suggest":
        return buildSuggestBlock(d);
      default: {
        const wrap = mkEl("div", "chat-block");
        wrap.append(mkEl("pre", "chat-block__raw", JSON.stringify(block, null, 2)));
        return wrap;
      }
    }
  }

  function makeChatMsgEl(m, i, streamIdx) {
    const isUser = m.role === "user";
    const blocks = !isUser && Array.isArray(m.blocks) ? m.blocks : [];
    const el = document.createElement("article");
    el.className =
      "chat-msg " +
      (isUser ? "chat-msg--user" : "chat-msg--assistant") +
      (streamIdx === i ? " chat-msg--streaming" : "") +
      (m.project_proposal && !isUser ? " chat-msg--has-proposal" : "") +
      (blocks.length ? " chat-msg--rich" : "") +
      (m._localQueued || m.queued ? " chat-msg--queued" : "");
    el.dataset.idx = String(i);
    el.dataset.role = isUser ? "user" : "assistant";

    const role = document.createElement("div");
    role.className = "chat-msg__role";
    role.textContent =
      (isUser ? "你" : assistantWho(m)) + (m._localQueued || m.queued ? " · 排队中" : "");

    const stepsNodes = [];
    const otherNodes = [];
    blocks.forEach((b, bi) => {
      const node = renderBlockEl(b);
      if (node && node.dataset) node.dataset.bi = String(bi);
      if (b && b.type === "steps") stepsNodes.push(node);
      else otherNodes.push(node);
    });

    // 最新一条助手回复若给出可直接选的选项/下一步按钮，自动渲染成可点击「建议卡」
    const hasSuggestBlock = blocks.some((b) => b && b.type === "suggest");
    const isLatestAssistant =
      !isUser && i === (Array.isArray(chat?.messages) ? chat.messages.length : 0) - 1;
    if (isLatestAssistant && !hasSuggestBlock) {
      const sug = extractReplySuggestions(m.content || "");
      if (sug) {
        const node = buildSuggestBlock(sug.data, {
          picked: m._suggestPicked || "",
          onPick: (lbl) => {
            m._suggestPicked = lbl;
          },
        });
        if (node && node.dataset) node.dataset.bi = "suggest";
        otherNodes.push(node);
      }
    }

    const text = document.createElement("div");
    text.className = "chat-msg__text";
    const body = cleanChatText(m.content || "");
    if (isUser) {
      text.textContent = body || (streamIdx === i ? "…" : blocks.length ? "" : "");
    } else {
      text.classList.add("chat-msg__text--md");
      text.innerHTML = renderChatMarkdown(body) || (streamIdx === i ? "…" : "");
    }
    if (!body && blocks.length && !isUser) text.hidden = true;

    // 执行步骤卡放在回复正文上方（其余富内容块仍在正文下方）
    el.append(role);
    if (stepsNodes.length) {
      const stepsBox = mkEl("div", "chat-msg__blocks chat-msg__blocks--steps");
      stepsNodes.forEach((n) => stepsBox.append(n));
      el.append(stepsBox);
    }
    el.append(text);
    if (otherNodes.length) {
      const box = mkEl("div", "chat-msg__blocks");
      otherNodes.forEach((n) => box.append(n));
      el.append(box);
    }
    if (!isUser && m.project_proposal) {
      el.appendChild(makeProposalCardEl(m.project_proposal));
    }
    return el;
  }

  function fillChatLog(log, opts = {}) {
    if (!log) return;
    const messages = chat?.messages || [];
    const streamIdx = opts.streamIdx;
    const frag = document.createDocumentFragment();
    messages.forEach((m, i) => frag.appendChild(makeChatMsgEl(m, i, streamIdx)));
    if (!messages.length) {
      const hint = document.createElement("p");
      hint.className = "muted";
      hint.textContent = "直接说想法，或上传剧本/参考图；输入 @ 可选择 总控 / 短剧 / 短篇 / 长篇。";
      log.replaceChildren(hint);
      return;
    }
    log.replaceChildren(frag);
    log.scrollTop = log.scrollHeight;
  }

  const chatPollState = { timer: null, busy: false };

  function ensureChatPolling() {
    if (chatPollState.timer) return;
    chatPollState.timer = setInterval(() => {
      pollChatBlocks().catch(() => {});
    }, 5000);
  }

  function patchRenderedBlock(i, bi, block) {
    document.querySelectorAll(`.chat-msg[data-idx="${i}"] .chat-block[data-bi="${bi}"]`).forEach((old) => {
      try {
        const node = renderBlockEl(block);
        if (node && node.dataset) node.dataset.bi = String(bi);
        old.replaceWith(node);
      } catch (_) {}
    });
  }

  async function pollChatBlocks() {
    if (document.hidden || chatPollState.busy || chatStreamState?.active) return;
    const msgs = chat?.messages || [];
    if (!msgs.length) return;
    const progressByNovel = new Map();
    const confirmItems = [];
    msgs.forEach((m, i) => {
      if (!m || m.role === "user" || !Array.isArray(m.blocks)) return;
      m.blocks.forEach((b, bi) => {
        if (!b || !b.data) return;
        if (b.type === "progress") {
          const nid = b.data.novel_id || chat?.novel_id || current?.id || "";
          if (!nid) return;
          if (!progressByNovel.has(nid)) progressByNovel.set(nid, []);
          progressByNovel.get(nid).push({ i, bi, b });
        } else if (b.type === "confirm" && b.data.confirm_id && (b.data.status || "pending") === "pending") {
          confirmItems.push({ i, bi, b });
        }
      });
    });
    if (!progressByNovel.size && !confirmItems.length) return;
    chatPollState.busy = true;
    try {
      const watched = [
        "percent", "status", "status_label", "finished", "total", "message", "current",
        "current_step", "denoise", "decode", "failed_count", "queue_remaining", "updated_at",
        "updated_human", "eta_hours", "active", "failed_ids",
      ];
      for (const [nid, items] of progressByNovel) {
        try {
          const res = await api(`/api/chat/task-snapshot?novel_id=${encodeURIComponent(nid)}`);
          const snap = res?.snapshot;
          if (!snap) continue;
          for (const { i, bi, b } of items) {
            const prev = b.data || {};
            const merged = { ...snap, novel_id: nid };
            const changed = watched.some((k) => JSON.stringify(prev[k] ?? null) !== JSON.stringify(merged[k] ?? null));
            if (!changed) continue;
            const nb = { type: "progress", data: merged };
            if (chat.messages?.[i]?.blocks) chat.messages[i].blocks[bi] = nb;
            patchRenderedBlock(i, bi, nb);
          }
        } catch (_) {}
      }
      for (const item of confirmItems) {
        const { i, bi, b } = item;
        try {
          const res = await api(`/api/chat/confirm-status?confirm_id=${encodeURIComponent(b.data.confirm_id)}`);
          const card = res?.card?.data || res?.card;
          if (!card || !card.status || card.status === (b.data.status || "pending")) continue;
          const nb = { ...b, data: { ...b.data, ...card } };
          if (chat.messages?.[i]?.blocks) chat.messages[i].blocks[bi] = nb;
          patchRenderedBlock(i, bi, nb);
        } catch (_) {}
      }
    } finally {
      chatPollState.busy = false;
    }
  }

  function renderChat(opts = {}) {
    fillChatLog($("chat-log"), opts);
    fillChatLog($("side-chat-log"), opts);
    if (typeof renderCardChat === "function" && inCardMode) renderCardChat();
    ensureChatPolling();
  }

  function paintChatStream(idx) {
    const m = chat?.messages?.[idx];
    if (!m) {
      renderChat({ streamIdx: idx });
      return;
    }
    let painted = false;
    for (const id of ["chat-log", "side-chat-log"]) {
      const log = $(id);
      if (!log) continue;
      const el = log.querySelector(`.chat-msg[data-idx="${idx}"]`);
      if (!el) {
        renderChat({ streamIdx: idx });
        return;
      }
      el.classList.add("chat-msg--streaming");
      let text = el.querySelector(":scope > .chat-msg__text");
      if (!text) {
        text = mkEl("div", "chat-msg__text");
        el.insertBefore(
          text,
          el.querySelector(".chat-msg__blocks:not(.chat-msg__blocks--steps)") || null
        );
      }
      const body = cleanChatText(m.content || "");
      text.hidden = false;
      if (m.role === "user") {
        text.classList.remove("chat-msg__text--md");
        text.textContent = body || "…";
      } else {
        text.classList.add("chat-msg__text--md");
        text.innerHTML = renderChatMarkdown(body) || "…";
      }
      log.scrollTop = log.scrollHeight;
      painted = true;
    }
    if (!painted) renderChat({ streamIdx: idx });
    if (typeof renderCardChat === "function" && inCardMode) renderCardChat();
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
    if (typeof updateSideChatContext === "function") updateSideChatContext();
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
        updateSideChatContext();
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

  function isDramaNovel() {
    return formatKey(current?.meta?.format) === "short_drama";
  }

  function syncTabs() {
    // 书桌只给 short_story / serial：分页常显，不再用隐藏分页混入短剧
    document.querySelectorAll(".tabs button").forEach((b) => {
      b.hidden = false;
      b.classList.toggle("on", b.dataset.tab === tab);
    });
  }

  function renderToolbar() {
    const isShort = formatKey(current?.meta?.format) === "short_story";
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
      bible: [],
      audience: [],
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
    // 每页只留一个主色动作，其余为次要，避免一排都是高亮
    const tabPrimaryOrder = {
      status: ["idea", "short-expand", "short-plan", "architecture", "outlines", "writebook"],
      idea: ["idea", "architecture", "short-plan"],
      arch: ["architecture", "short-plan", "short-expand"],
      bible: [],
      plan: ["draft", "outlines", "short-expand", "short-plan", "volume", "arc"],
      audience: [],
      text: ["draft", "iterate", "commit", "auto", "autorun"],
      memory: ["commit", "architecture", "short-plan"],
    };
    const RESUME_ACTS = new Set([
      "resume",
      "resume-job",
      "writebook-resume",
      "rewrite-all-resume",
    ]);
    // 全局/低频动作收进「更多」，工具栏只留本页真正相关的动作
    const OVERFLOW_ACTS = new Set([
      "rewrite-all",
      "rewrite-all-resume",
      "review-book",
      "fanqie",
      "export",
      "writebook",
      "writebook-resume",
      "shortstory",
      "unlock",
      "bump-goal",
      "read-chapter",
      "outlines",
    ]);
    const ACT_TITLES = {
      idea: "按对话与设定重新分析创意",
      architecture: "生成 / 刷新设定与框架",
      "short-plan": "刷新短篇设定与目标",
      "short-expand": "按目标章数重新分章",
      outlines: "续写下一章细纲",
      volume: "追加下一卷",
      arc: "追加下一弧",
      draft: "按细纲生成本章正文",
      iterate: "重写本章（保留旧稿）",
      review: "审查本章",
      revise: "按建议改写本章",
      commit: "定稿并写入记忆",
      unlock: "解锁本章以便重写",
      auto: "自动开下一章",
      autorun: "连写多章",
      shortstory: "一键写完全部短篇章节",
      writebook: "一键写完全书",
      "writebook-resume": "继续写全书",
      "rewrite-all": "全书重写（保留正文）",
      "rewrite-all-resume": "续跑全书重写",
      "review-book": "全书审校",
      fanqie: "导出番茄发布包",
      export: "导出全书 Markdown",
      "read-chapter": "整章阅读模式",
      resume: "从断点继续连写",
      "resume-job": "继续上次任务",
      "bump-goal": "调高目标后再写",
    };
    const all = buttons[tab] || buttons.text || [];
    // 恢复/续跑按钮是恢复主路径，不藏进「更多」
    const keepVisible = new Set(["resume", "resume-job", "writebook-resume", "rewrite-all-resume"]);
    const main = all.filter(([, act]) => !OVERFLOW_ACTS.has(act) || keepVisible.has(act));
    const more = all.filter(([, act]) => OVERFLOW_ACTS.has(act) && !keepVisible.has(act));
    // 主色动作：有恢复任务时优先恢复，否则每页取第一个专属动作
    const order = tabPrimaryOrder[tab] || [];
    const resumeAct = main.find(([, act]) => RESUME_ACTS.has(act))?.[1];
    const primaryAct =
      resumeAct ||
      order.map((want) => main.find(([, act]) => act === want)?.[1]).find(Boolean) ||
      main[0]?.[1];
    const btnHtml = ([label, act]) => {
      const cls = act === primaryAct ? "primary" : "ghost";
      return `<button type="button" data-act="${act}" class="${cls}" title="${esc(ACT_TITLES[act] || label)}">${label}</button>`;
    };
    const TAB_SCOPE = {
      status: "书况",
      idea: "创意",
      arch: "设定 / 框架",
      plan: "大纲",
      text: "写作",
      memory: "记忆",
    };
    $("toolbar").innerHTML = `
      <span class="toolbar-scope">${esc(TAB_SCOPE[tab] || "本页")}</span>
      <div class="toolbar-main">${main.map(btnHtml).join("")}</div>
      ${
        more.length
          ? `<div class="toolbar-more">
              <button type="button" class="ghost toolbar-more-btn" data-toolbar-more aria-expanded="false" aria-haspopup="menu">更多 ▾</button>
              <div class="toolbar-menu" role="menu" hidden>
                ${more
                  .map(
                    ([label, act]) =>
                      `<button type="button" role="menuitem" data-act="${act}" title="${esc(
                        ACT_TITLES[act] || label
                      )}">${label}</button>`
                  )
                  .join("")}
              </div>
            </div>`
          : ""
      }
    `;
    const moreBtn = $("toolbar").querySelector("[data-toolbar-more]");
    const menu = $("toolbar").querySelector(".toolbar-menu");
    const closeMenu = () => {
      if (!menu || menu.hidden) return;
      menu.hidden = true;
      moreBtn?.setAttribute("aria-expanded", "false");
    };
    window.__closeToolbarMenu = closeMenu;
    moreBtn?.addEventListener("click", (e) => {
      e.stopPropagation();
      const willOpen = menu.hidden;
      if (window.__closeToolbarMenu) window.__closeToolbarMenu();
      menu.hidden = !willOpen;
      moreBtn.setAttribute("aria-expanded", willOpen ? "true" : "false");
    });
    if (menu) menu.addEventListener("click", (e) => e.stopPropagation());
    $("toolbar").querySelectorAll("[data-act]").forEach((btn) => {
      btn.onclick = () => {
        closeMenu();
        runAction(btn.dataset.act);
      };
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

  // ── 故事设定库（Story Bible）───────────────────────────────────────────────
  const BIBLE_CHAR_CN = ["role", "gender", "age_range", "appearance", "clothing", "voice_hint", "identity", "desire", "flaw", "arc"];
  const BIBLE_CHAR_VISUAL = ["description_en", "prompt_en", "ref_prompt"];
  const BIBLE_SCENE_CN = ["visual", "lighting", "time_of_day", "mood"];
  const BIBLE_SCENE_VISUAL = ["prompt_en", "ref_prompt"];

  function bibleKind(card, fallback = "character") {
    return card && card.kind ? card.kind : fallback;
  }

  function bibleGet(card, field) {
    const kind = bibleKind(card);
    if (kind === "character") {
      if (BIBLE_CHAR_CN.includes(field)) return (card.cn && card.cn[field]) || card[field] || "";
      if (BIBLE_CHAR_VISUAL.includes(field)) return (card.visual_anchor && card.visual_anchor[field]) || card[field] || "";
      if (field === "face_id") return (card.asset_lock && card.asset_lock.face_id) || card.face_id || "";
      if (field === "voice_id") return (card.voice_lock && card.voice_lock.voice_id) || card.voice_id || "";
    } else {
      if (BIBLE_SCENE_CN.includes(field)) return (card.cn && card.cn[field]) || card[field] || "";
      if (BIBLE_SCENE_VISUAL.includes(field)) return (card.visual_anchor && card.visual_anchor[field]) || card[field] || "";
      if (field === "scene_id") return (card.scene_lock && card.scene_lock.scene_id) || card.scene_id || "";
      if (field === "bg_key") return card.bg_key || (card.scene_lock && card.scene_lock.bg_key) || "";
    }
    return card[field] || "";
  }

  function bibleRefs(card) {
    const kind = bibleKind(card);
    const lock = kind === "character" ? card.asset_lock || {} : card.scene_lock || {};
    return lock.ref_images || card.ref_images || [];
  }

  function bibleAssetUrl(rel) {
    const parts = String(rel || "").split("/").map((x) => encodeURIComponent(x));
    return `/api/novels/${encodeURIComponent(current.id)}/video/asset/${parts.join("/")}`;
  }

  function bibleVersionText(v, kind) {
    const bits = [];
    if (v.at) bits.push(`【${v.at}】`);
    if (v.label) bits.push(v.label);
    const detail = [];
    if (v.state) detail.push(`状态：${v.state}`);
    if (kind === "character") {
      if (v.outfit) detail.push(`服装：${v.outfit}`);
      if (v.injury) detail.push(`伤情：${v.injury}`);
    } else if (v.damage) detail.push(`毁坏：${v.damage}`);
    if (v.note) detail.push(v.note);
    return bits.join(" ") + (detail.length ? " — " + detail.join("；") : "");
  }

  function bibleCardHtml(card, kind) {
    const name = card.name || "";
    const refs = bibleRefs(card);
    const ds = card.dynamic_state || {};
    const versions = ds.versions || [];
    const active = ds.active_version_id || "";
    const thumbs = refs.length
      ? `<div class="bible-thumbs">${refs
          .map((r) => `<img src="${bibleAssetUrl(r)}" alt="${esc(name)} 定妆/场景图" loading="lazy" />`)
          .join("")}</div>`
      : `<div class="bible-kv">尚未生成${kind === "character" ? "定妆图" : "场景图"}（母版资产未入库）</div>`;
    if (kind === "character") {
      const fields = [
        ["appearance", "中文设定 · 外貌/气质"],
        ["clothing", "中文设定 · 常穿服装"],
        ["description_en", "英文视觉锚点 · 外貌速写"],
        ["prompt_en", "英文视觉锚点 · 生图 Prompt"],
      ];
      return `<div class="bible-card" data-bible-card data-kind="character" data-name="${esc(name)}">
        <div class="bible-card-head">
          <strong>${esc(name)}</strong>
          <span class="muted">${esc(bibleGet(card, "role") || "角色")}</span>
          <span class="bible-chip ${refs.length ? "on" : ""}">face_id: ${esc(bibleGet(card, "face_id") || "待定")}</span>
          <span class="bible-chip ${bibleGet(card, "voice_id") ? "on" : ""}">voice: ${esc(bibleGet(card, "voice_id") || "待定")}</span>
        </div>
        ${thumbs}
        <div class="bible-kv">性别/年龄：${esc(bibleGet(card, "gender") || "—")} / ${esc(bibleGet(card, "age_range") || "—")} · 定位：${esc(bibleGet(card, "role") || "—")}</div>
        ${fields
          .map(
            ([f, label]) =>
              `<label class="bible-field">${label}<textarea rows="2" data-bible-field="${f}">${esc(bibleGet(card, f))}</textarea></label>`
          )
          .join("")}
        ${bibleStatesHtml(card, "character", versions, active)}
        <div class="bible-card-actions">
          <button type="button" class="primary" data-bible-save>保存修改</button>
          <button type="button" class="ghost" data-bible-add-state>＋ 追加状态版本</button>
        </div>
      </div>`;
    }
    const fields = [
      ["visual", "中文场景设定"],
      ["lighting", "光影"],
      ["time_of_day", "时间"],
      ["prompt_en", "英文视觉锚点 · 空镜 Prompt"],
    ];
    return `<div class="bible-card" data-bible-card data-kind="scene" data-name="${esc(name)}">
      <div class="bible-card-head">
        <strong>${esc(name)}</strong>
        <span class="bible-chip ${refs.length ? "on" : ""}">scene_id: ${esc(bibleGet(card, "scene_id") || "待定")}</span>
        <span class="bible-chip">bg_key: ${esc(bibleGet(card, "bg_key") || "—")}</span>
      </div>
      ${thumbs}
      ${fields
        .map(
          ([f, label]) =>
            `<label class="bible-field">${label}<textarea rows="2" data-bible-field="${f}">${esc(bibleGet(card, f))}</textarea></label>`
        )
        .join("")}
      ${bibleStatesHtml(card, "scene", versions, active)}
      <div class="bible-card-actions">
        <button type="button" class="primary" data-bible-save>保存修改</button>
        <button type="button" class="ghost" data-bible-add-state>＋ 追加状态版本</button>
      </div>
    </div>`;
  }

  function bibleStatesHtml(card, kind, versions, active) {
    const base = (card.dynamic_state && card.dynamic_state.base) || "常态";
    const rows = versions.length
      ? versions
          .map((v) => {
            const isActive = active && active === v.id;
            return `<div class="bible-state-row">
              <div class="bible-state-main">${esc(v.id || "")} ${esc(bibleVersionText(v, kind))} ${
                isActive ? '<span class="bible-chip on">当前生效</span>' : ""
              }${v.ref_images && v.ref_images.length ? ` <span class="bible-chip">版本图 ${v.ref_images.length}</span>` : ""}</div>
              ${
                isActive
                  ? ""
                  : `<button type="button" class="ghost" data-bible-select-version="${esc(v.id || "")}">设为当前</button>`
              }
            </div>`;
          })
          .join("")
      : `<div class="bible-kv">暂无状态版本（换装 / 受伤 / 毁坏用追加版本，不覆盖基础母版图）</div>`;
    return `<div class="bible-states">
      <div class="bible-kv">动态时间线状态 · 基础：${esc(base)} · 共 ${versions.length} 个版本</div>
      ${rows}
    </div>`;
  }

  function renderBiblePanel(panel) {
    const bible = (current && current.story_bible) || {};
    const chars = bible.characters || [];
    const scenes = bible.scenes || [];
    const withAsset = chars.filter((c) => bibleRefs(c).length).length + scenes.filter((s) => bibleRefs(s).length).length;
    const lastSync = (bible.sync_meta && bible.sync_meta.last_sync_at) || bible.updated_at || "";
    const nothing = !chars.length && !scenes.length;
    panel.innerHTML = `
      <div class="section-h">故事设定库（Story Bible）</div>
      <p class="muted">统一保存人物卡 / 场景卡：中文设定 + 英文视觉锚点 + face_id/scene_id/voice_id 锁 + 动态时间线状态。后续提纯、集解析、定妆、切片优先继承本库；图片资产锁外观，文本卡锁动态状态（换装/受伤/毁坏只追加版本，不覆盖母版图）。</p>
      <div class="bible-toolbar">
        <button type="button" class="ghost" id="bible-diff-btn">校验差异</button>
        <button type="button" class="primary" id="bible-sync-btn">从小说同步/兼容回填</button>
      </div>
      <p class="bible-summary muted">人物卡 ${chars.length} · 场景卡 ${scenes.length} · 已入库图片资产 ${withAsset} · ${
        lastSync ? `最近更新 ${esc(lastSync)}` : "尚未同步/更新"
      }</p>
      ${
        nothing
          ? `<div class="bible-diff-empty">故事设定库还是空的。点【校验差异】可先查看旧项目里已有的角色/场景/face_id/scene_id/voice_id 会如何回填；点【从小说同步/兼容回填】会弹出 Diff 确认（不自动覆盖已有设定）。</div>`
          : ""
      }
      <div class="section-h">人物卡 <span class="muted" style="font-weight:400">（${chars.length}）</span></div>
      <div class="bible-grid">${
        chars.length ? chars.map((c) => bibleCardHtml(c, "character")).join("") : '<div class="bible-diff-empty">暂无人物卡。可从旧项目同步回填，或在视频工作室手动添加角色。</div>'
      }</div>
      <div class="section-h">场景卡 <span class="muted" style="font-weight:400">（${scenes.length}）</span></div>
      <div class="bible-grid">${
        scenes.length ? scenes.map((s) => bibleCardHtml(s, "scene")).join("") : '<div class="bible-diff-empty">暂无场景卡。可从旧项目同步回填。</div>'
      }</div>`;

    const diffBtn = $("bible-diff-btn");
    if (diffBtn) diffBtn.onclick = () => runBibleStoryDiff("preview");
    const syncBtn = $("bible-sync-btn");
    if (syncBtn) syncBtn.onclick = () => runBibleStoryDiff("sync");

    panel.querySelectorAll("[data-bible-card]").forEach((el) => {
      const kind = el.dataset.kind || "character";
      const name = el.dataset.name || "";
      const saveBtn = el.querySelector("[data-bible-save]");
      if (saveBtn) {
        saveBtn.onclick = async () => {
          const payload = { name };
          el.querySelectorAll("[data-bible-field]").forEach((ta) => {
            payload[ta.dataset.bibleField] = ta.value;
          });
          try {
            const body = kind === "character" ? { characters: [payload] } : { scenes: [payload] };
            const res = await api(`/api/novels/${current.id}/story-bible`, {
              method: "PUT",
              body: JSON.stringify(body),
            });
            if (res.story_bible) current.story_bible = res.story_bible;
            renderPanel();
            status(`已保存${kind === "character" ? "人物卡" : "场景卡"}：${name}（face_id/scene_id/母版图锁保持不变）`, "ok");
          } catch (err) {
            status(err.message, "err");
          }
        };
      }
      const addBtn = el.querySelector("[data-bible-add-state]");
      if (addBtn) {
        addBtn.onclick = async () => {
          const at = (window.prompt("状态发生的时间点（如：第3集 / 第5章 / 雨夜）", "") || "").trim();
          const label = (window.prompt("状态版本名称（如：换装·黑西装 / 左臂受伤 / 办公室被砸）", "") || "").trim();
          if (!label) return;
          const state = (window.prompt("状态描述（中文，文本卡锁定动态状态）", "") || "").trim();
          let outfit = "";
          let injury = "";
          let damage = "";
          if (kind === "character") {
            outfit = (window.prompt("服装变化（可空）", "") || "").trim();
            injury = (window.prompt("受伤情况（可空）", "") || "").trim();
          } else {
            damage = (window.prompt("毁坏/场景变化（可空）", "") || "").trim();
          }
          try {
            const res = await api(`/api/novels/${current.id}/story-bible/state-version`, {
              method: "POST",
              body: JSON.stringify({ kind, name, at, label, state, outfit, injury, damage }),
            });
            if (res.story_bible) current.story_bible = res.story_bible;
            renderPanel();
            status(`已追加状态版本：${name} · ${label}（基础母版图与 ID 未改动）`, "ok");
          } catch (err) {
            status(err.message, "err");
          }
        };
      }
      el.querySelectorAll("[data-bible-select-version]").forEach((btn) => {
        btn.onclick = async () => {
          try {
            const res = await api(`/api/novels/${current.id}/story-bible/state-version`, {
              method: "POST",
              body: JSON.stringify({
                kind,
                name,
                action: "select",
                version_id: btn.dataset.bibleSelectVersion || "",
              }),
            });
            if (res.story_bible) current.story_bible = res.story_bible;
            renderPanel();
            status(`已切换 ${name} 生效状态版本`, "ok");
          } catch (err) {
            status(err.message, "err");
          }
        };
      });
    });
  }

  async function runBibleStoryDiff(mode = "preview") {
    if (!current) return status("先打开一本书", "err");
    try {
      status(mode === "sync" ? "扫描旧项目数据并生成回填差异…" : "校验旧项目数据与故事设定库差异…", "ok");
      const res = await api(`/api/novels/${current.id}/story-bible/sync`, {
        method: "POST",
        body: JSON.stringify({ apply: false }),
      });
      openBibleDiffModal(res.diff || {}, mode);
    } catch (err) {
      status(err.message, "err");
    }
  }

  function openBibleDiffModal(diff, mode) {
    const sum = diff.summary || {};
    const plans = [...(diff.characters || []), ...(diff.scenes || [])];
    const hint = $("bible-diff-hint");
    const body = $("bible-diff-body");
    const actions = $("bible-diff-actions");
    if (!body || !actions) return;
    if (hint) {
      hint.textContent =
        mode === "sync"
          ? "兼容回填策略：已有核心设定与已有视觉资产优先、只补缺失字段、冲突不自动覆盖（需勾选确认才替换）；已有定妆图/场景图的角色保留原 face_id / scene_id。"
          : "校验差异（只读预览）：以下是将要补全的缺失字段、新建卡片与冲突项。点「去回填确认」可在弹窗里逐项确认后再落盘。";
    }
    const conflicts = diff.conflicts || [];
    const newPlans = plans.filter((p) => p.action === "new");
    const fillPlans = plans.filter((p) => p.action !== "new" && (p.fills || []).length);
    const html = [];

    html.push(`<div class="bible-diff-item">
      <strong>扫描结果</strong>
      <div class="bible-diff-row">扫描来源：已有故事设定库 人物 ${sum.existing_characters || 0} / 场景 ${sum.existing_scenes || 0}；章节 ${(sum.sources || {}).chapters || 0}；
      锁定人物 ${(sum.sources || {}).lock_characters || 0}、锁定场景 ${(sum.sources || {}).lock_locations || 0}、声线映射 ${(sum.sources || {}).voice_map || 0}、BG 库 ${(sum.sources || {}).bg_library || 0}</div>
      <div class="bible-diff-row">将新增：人物 ${sum.new_characters || 0}、场景 ${sum.new_scenes || 0} · 补全缺失字段 ${sum.fills || 0} · 冲突项 ${sum.conflicts || 0}（其中锁定保留 ${sum.locked_conflicts || 0}）</div>
      ${
        (sum.preserved_face_ids || []).length
          ? `<div class="bible-diff-row">保留原 face_id：${esc((sum.preserved_face_ids || []).join("、"))}</div>`
          : ""
      }
      ${
        (sum.preserved_scene_ids || []).length
          ? `<div class="bible-diff-row">保留原 scene_id：${esc((sum.preserved_scene_ids || []).join("、"))}</div>`
          : ""
      }
      ${sum.preserved_assets ? `<div class="bible-diff-row">已有图片资产受保护（不覆盖、不重生成 ID）：${sum.preserved_assets} 张卡</div>` : ""}
    </div>`);

    if (newPlans.length) {
      html.push(`<div class="bible-diff-section"><strong>新增卡片（${newPlans.length}）</strong>${newPlans
        .map(
          (p) => `<div class="bible-diff-item"><strong>${esc(p.name)}</strong>
            <span class="bible-chip">${p.action === "new" ? "新卡" : ""}</span>
            <div class="bible-diff-row">${esc(
              (p.fills || [])
                .map((f) => `${f.label || f.field}：${String(f.value || "").slice(0, 120)}`)
                .join(" ｜ ") || "无字段（仅名字占位，后续可在卡片里补）"
            )}</div>
            ${p.preserved && (p.preserved.face_id || p.preserved.scene_id) ? `<div class="bible-diff-row">锁定：${esc(p.preserved.face_id || p.preserved.scene_id)}</div>` : ""}
          </div>`
        )
        .join("")}</div>`);
    }

    if (fillPlans.length) {
      html.push(`<div class="bible-diff-section"><strong>只补缺失字段（${fillPlans.length} 张卡）</strong>${fillPlans
        .map(
          (p) => `<div class="bible-diff-item"><strong>${esc(p.name)}</strong> <span class="bible-chip">${p.action === "existing" ? "已有卡" : ""}</span>
            ${(p.preserved && (p.preserved.face_id || p.preserved.scene_id))
              ? `<span class="bible-chip on">保留 ${esc(p.preserved.face_id || p.preserved.scene_id)}</span>`
              : ""}
            <div class="bible-diff-row">${esc(
              (p.fills || []).map((f) => `${f.label || f.field} ← ${String(f.value || "").slice(0, 160)}（来自 ${f.from || "扫描"}）`).join("；")
            )}</div>
          </div>`
        )
        .join("")}</div>`);
    }

    if (conflicts.length) {
      html.push(`<div class="bible-diff-section"><strong>冲突项（默认保留已有核心设定，不自动覆盖）</strong>${conflicts
        .map((c) => {
          const locked = !!c.locked;
          return `<div class="bible-diff-item">
            <strong>${esc(c.key)}</strong>
            <div class="bible-diff-row"><span class="bible-diff-old">已有：${esc(c.existing || "（空）")}</span></div>
            <div class="bible-diff-row"><span class="bible-diff-new">来源（${esc(c.from || "扫描")}）：${esc(c.source || "（空）")}</span></div>
            <label class="bible-conflict-label ${locked ? "locked" : ""}">
              <input type="checkbox" data-bible-resolution="${esc(c.key)}" ${locked ? "disabled" : ""} />
              <span>${locked ? esc(c.reason || "已锁定，保留原值") : `勾选后用来源替换已有「${esc(c.label || c.field)}」（默认不勾选＝保留已有）`}</span>
            </label>
          </div>`;
        })
        .join("")}</div>`);
    }

    if (!newPlans.length && !fillPlans.length && !conflicts.length) {
      html.push(`<div class="bible-diff-empty">没有检测到需要回填的差异，故事设定库已与现有小说/视频项目对齐。</div>`);
    }
    body.innerHTML = html.join("");

    actions.innerHTML = "";
    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "ghost";
    closeBtn.textContent = "关闭";
    closeBtn.onclick = () => closeDeskModals();
    actions.appendChild(closeBtn);
    const hasWork = !!(newPlans.length || fillPlans.length || conflicts.length);
    if (!hasWork) {
      openDeskModal("bible-diff");
      return;
    }
    if (mode === "preview") {
      const goBtn = document.createElement("button");
      goBtn.type = "button";
      goBtn.className = "primary";
      goBtn.textContent = "去回填确认";
      goBtn.onclick = () => openBibleDiffModal(diff, "sync");
      actions.appendChild(goBtn);
    } else {
      const applyBtn = document.createElement("button");
      applyBtn.type = "button";
      applyBtn.className = "primary";
      applyBtn.id = "bible-diff-apply";
      applyBtn.textContent = `确认回填（补全 ${sum.fills || 0} 项` + (sum.conflicts ? ` · 冲突替换已勾选 ${document.querySelectorAll("[data-bible-resolution]:checked").length} 项` : "") + "）";
      applyBtn.onclick = async () => {
        const resolutions = {};
        document.querySelectorAll("[data-bible-resolution]").forEach((cb) => {
          if (cb.checked && !cb.disabled) resolutions[cb.dataset.bibleResolution] = "use_source";
        });
        applyBtn.disabled = true;
        try {
          const res = await api(`/api/novels/${current.id}/story-bible/sync`, {
            method: "POST",
            body: JSON.stringify({ apply: true, resolutions }),
          });
          if (res.story_bible) current.story_bible = res.story_bible;
          closeDeskModals();
          renderPanel();
          const b = res.story_bible || {};
          status(
            `故事设定库回填完成：人物 ${(b.characters || []).length} · 场景 ${(b.scenes || []).length}（保留原 face_id/scene_id 与已有资产）`,
            "ok"
          );
        } catch (err) {
          applyBtn.disabled = false;
          status(err.message, "err");
        }
      };
      actions.appendChild(applyBtn);
    }
    openDeskModal("bible-diff");
  }

  function splitDramaList(v) {
    return String(v || "")
      .split(/[，,、\n]/)
      .map((x) => x.trim())
      .filter(Boolean);
  }

  function collectDramaDraft(root) {
    const panel = root || $("video-panel") || document;
    const sd = current?.short_drama || {};
    const episodes = [];
    panel.querySelectorAll("[data-sd-ep]").forEach((row) => {
      const val = (k) => row.querySelector(`[data-sd="${k}"]`)?.value ?? "";
      episodes.push({
        index: Number(row.dataset.sdEp),
        title: val("title").trim(),
        summary: val("summary").trim(),
        core_conflict: val("core_conflict").trim(),
        hook: val("hook").trim(),
        visual_anchor: val("visual_anchor").trim(),
        key_props: splitDramaList(val("key_props")),
        core_actions: splitDramaList(val("core_actions")),
        target_sec: Number(val("target_sec")) || Number(panel.querySelector("#sd-ep-sec")?.value) || 120,
      });
    });
    const characters = [];
    panel.querySelectorAll("[data-sd-char]").forEach((row) => {
      const val = (k) => row.querySelector(`[data-sd-c="${k}"]`)?.value ?? "";
      characters.push({
        name: row.dataset.sdChar,
        role: val("role").trim(),
        gender: val("gender").trim(),
        age_range: val("age_range").trim(),
        appearance: val("appearance").trim(),
        clothing: val("clothing").trim(),
        personality: val("personality").trim(),
        voice_hint: val("voice_hint").trim(),
        contrast: val("contrast").trim(),
      });
    });
    const locations = [];
    panel.querySelectorAll("[data-sd-loc]").forEach((row) => {
      const val = (k) => row.querySelector(`[data-sd-l="${k}"]`)?.value ?? "";
      locations.push({
        name: row.dataset.sdLoc,
        visual: val("visual").trim(),
        lighting: val("lighting").trim(),
        time_of_day: val("time_of_day").trim(),
        note: val("note").trim(),
      });
    });
    return {
      title: (panel.querySelector("#sd-title")?.value || sd.title || "").trim(),
      logline: (panel.querySelector("#sd-logline")?.value || sd.logline || "").trim(),
      genre: (panel.querySelector("#sd-genre")?.value || sd.genre || "").trim(),
      aspect: panel.querySelector("#sd-aspect")?.value || sd.aspect || "9:16",
      style: panel.querySelector("#sd-style")?.value || sd.style || "live",
      episode_count: Number(panel.querySelector("#sd-ep-count")?.value) || episodes.length || Number(sd.episode_count) || 1,
      episode_sec: Number(panel.querySelector("#sd-ep-sec")?.value) || Number(sd.episode_sec) || 120,
      episodes,
      characters,
      locations,
    };
  }

  async function saveDramaDraft(root) {
    if (!current || !isDramaNovel()) return;
    const panel = root || $("video-panel") || document;
    const draft = collectDramaDraft(panel);
    status("保存短剧底稿…");
    const res = await api(`/api/novels/${current.id}/short-drama`, {
      method: "PUT",
      body: JSON.stringify({ draft }),
    });
    current = res.novel || (await api("/api/novels/" + current.id));
    if (res.project && videoState) videoState.project = res.project;
    if ($("video-title")) $("video-title").textContent = current.meta?.title || "未命名";
    await refreshVideo();
    status("短剧底稿已保存（已有 face_id / voice_id / scene_id / 定妆图保持不变）", "ok");
  }

  function dramaDraftBodyHtml() {
    const sd = (current.short_drama && Object.keys(current.short_drama).length
      ? current.short_drama
      : videoState?.project?.short_drama) || {};
    const bible = current.story_bible || videoState?.project?.story_bible || {};
    const bChars = new Map((bible.characters || []).map((c) => [c.name, c]));
    const bScenes = new Map((bible.scenes || []).map((c) => [c.name, c]));
    const episodes = Array.isArray(sd.episodes) && sd.episodes.length
      ? sd.episodes
      : (current.chapters || [])
          .filter((c) => c && c.number)
          .map((c) => ({ index: c.number, title: c.title || `第${c.number}集`, summary: c.summary || "" }));
    const chars = Array.isArray(sd.characters) && sd.characters.length
      ? sd.characters
      : [...bChars.values()].map((c) => ({ name: c.name, role: c.role || "", appearance: c.appearance || "", clothing: c.clothing || "", voice_hint: c.voice_hint || "" }));
    const locs = Array.isArray(sd.locations) && sd.locations.length
      ? sd.locations
      : [...bScenes.values()].map((s) => ({ name: s.name, visual: s.visual || "", lighting: s.lighting || "", time_of_day: s.time_of_day || "", note: s.mood || "" }));
    const epSec = Number(sd.episode_sec || current.meta?.episode_sec || 120) || 120;
    const epCount = Number(sd.episode_count || episodes.length || 1) || 1;
    const aspect = sd.aspect || current.meta?.aspect || "9:16";
    const style = sd.style || "live";
    const styleOpts = [["live", "真人"], ["3d", "3D"], ["anime", "动漫"], ["comic", "漫画"], ["ink", "水墨"]];
    const aspectOpts = ["9:16", "16:9", "1:1", "4:3"];
    const epHtml = episodes
      .map(
        (ep) => `<details class="sd-ep" data-sd-ep="${esc(ep.index)}">
          <summary><strong>第 ${esc(ep.index)} 集 · ${esc(ep.title || "")}</strong>
            <span class="muted">${esc(ep.core_conflict || ep.summary || "")}</span>
            <span class="sd-ep-hook">${esc(ep.hook || "")}</span>
          </summary>
          <div class="sd-grid">
            <label>标题<input data-sd="title" value="${esc(ep.title || "")}" /></label>
            <label>时长(秒)<input data-sd="target_sec" type="number" min="30" max="600" value="${esc(ep.target_sec || epSec)}" /></label>
            <label class="sd-wide">摘要<textarea data-sd="summary" rows="2">${esc(ep.summary || "")}</textarea></label>
            <label class="sd-wide">核心冲突<textarea data-sd="core_conflict" rows="1">${esc(ep.core_conflict || "")}</textarea></label>
            <label class="sd-wide">结尾钩子<textarea data-sd="hook" rows="1">${esc(ep.hook || "")}</textarea></label>
            <label>视觉锚点<input data-sd="visual_anchor" value="${esc(ep.visual_anchor || "")}" /></label>
            <label>关键道具（逗号分隔）<input data-sd="key_props" value="${esc((ep.key_props || []).join("，"))}" /></label>
            <label class="sd-wide">核心动作（逗号分隔）<input data-sd="core_actions" value="${esc((ep.core_actions || []).join("，"))}" /></label>
          </div>
        </details>`
      )
      .join("");

    const charHtml = chars.length
      ? chars
          .map((c) => {
            const bc = bChars.get(c.name) || {};
            const faceId = bc.face_id || c.face_id || "";
            const voiceId = bc.voice_id || c.voice_id || "";
            return `<div class="sd-card" data-sd-char="${esc(c.name)}">
              <div class="row between sd-card-head">
                <strong>${esc(c.name)}</strong>
                <span class="muted sd-lock">face_id ${esc(faceId || "未锁")} · voice_id ${esc(voiceId || "未锁")}</span>
              </div>
              <div class="sd-grid">
                <label>定位<input data-sd-c="role" value="${esc(c.role || "")}" /></label>
                <label>性别<input data-sd-c="gender" value="${esc(c.gender || "")}" /></label>
                <label>年龄<input data-sd-c="age_range" value="${esc(c.age_range || "")}" /></label>
                <label>声线<input data-sd-c="voice_hint" value="${esc(c.voice_hint || "")}" /></label>
                <label class="sd-wide">中文设定/外貌<textarea data-sd-c="appearance" rows="2">${esc(c.appearance || "")}</textarea></label>
                <label class="sd-wide">服装<textarea data-sd-c="clothing" rows="1">${esc(c.clothing || "")}</textarea></label>
                <label>性格<input data-sd-c="personality" value="${esc(c.personality || "")}" /></label>
                <label>反差记忆点<input data-sd-c="contrast" value="${esc(c.contrast || "")}" /></label>
              </div>
            </div>`;
          })
          .join("")
      : `<p class="muted">尚无角色清单</p>`;

    const locHtml = locs.length
      ? locs
          .map((l) => {
            const bs = bScenes.get(l.name) || {};
            const sceneId = bs.scene_id || l.scene_id || "";
            return `<div class="sd-card" data-sd-loc="${esc(l.name)}">
              <div class="row between sd-card-head">
                <strong>${esc(l.name)}</strong>
                <span class="muted sd-lock">scene_id ${esc(sceneId || "未锁")}</span>
              </div>
              <div class="sd-grid">
                <label class="sd-wide">视觉<textarea data-sd-l="visual" rows="2">${esc(l.visual || "")}</textarea></label>
                <label>光线<input data-sd-l="lighting" value="${esc(l.lighting || "")}" /></label>
                <label>时段<input data-sd-l="time_of_day" value="${esc(l.time_of_day || "")}" /></label>
                <label class="sd-wide">用途/备注<input data-sd-l="note" value="${esc(l.note || "")}" /></label>
              </div>
            </div>`;
          })
          .join("")
      : `<p class="muted">尚无场景清单</p>`;

    return `<div class="drama-panel">
      <div class="section-h">短剧项目底稿（不走逐章写正文，只维护分集底稿与拍摄设定）</div>
      <div class="sd-grid">
        <label>剧名<input id="sd-title" value="${esc(sd.title || current.meta?.title || "")}" /></label>
        <label>题材<input id="sd-genre" value="${esc(sd.genre || current.meta?.genre || "")}" /></label>
        <label class="sd-wide">一句话梗概 / Logline<textarea id="sd-logline" rows="2">${esc(sd.logline || current.meta?.logline || "")}</textarea></label>
      </div>
      <div class="section-h">画幅 / 风格 / 集数 / 时长</div>
      <div class="row sd-settings" style="gap:12px;flex-wrap:wrap;align-items:flex-end">
        <label>画幅
          <select id="sd-aspect">${aspectOpts.map((a) => `<option value="${a}"${a === aspect ? " selected" : ""}>${a}</option>`).join("")}</select>
        </label>
        <label>视觉风格
          <select id="sd-style">${styleOpts.map(([v, label]) => `<option value="${v}"${v === style ? " selected" : ""}>${label}</option>`).join("")}</select>
        </label>
        <label>目标集数
          <input id="sd-ep-count" type="number" min="1" max="200" value="${esc(epCount)}" />
        </label>
        <label>每集时长(秒)
          <input id="sd-ep-sec" type="number" min="30" max="600" value="${esc(epSec)}" />
        </label>
        <span class="muted">总时长约 ${esc(epCount * epSec)} 秒 · 切片由视频流水线生成</span>
      </div>
      <div class="section-h">分集底稿（${esc(episodes.length)} 集 · 可见可改）</div>
      <div class="sd-ep-list">${epHtml || `<p class="muted">尚无分集底稿</p>`}</div>
      <div class="section-h">角色清单（${esc(chars.length)} 人 · 中文设定 / 英文视觉锚点 / 服装 / face_id / voice_id）</div>
      <div class="sd-card-list">${charHtml}</div>
      <div class="section-h">场景清单（${esc(locs.length)} 个 · 视觉 / 光线时段 / scene_id）</div>
      <div class="sd-card-list">${locHtml}</div>
      <div class="row" style="gap:8px;flex-wrap:wrap;margin-top:16px">
        <button type="button" class="primary" data-sd-save>保存底稿修改</button>
      </div>
      <p class="muted" style="margin-top:6px">已锁定的 face_id / voice_id / scene_id / 定妆图不会因改底稿被覆盖；改动后已有逐场剧本会标为待重新确认。</p>
    </div>`;
  }

  function bindDramaDraftHandlers(panel) {
    panel.querySelectorAll("[data-sd-save]").forEach((btn) => {
      btn.onclick = () => saveDramaDraft(panel).catch((e) => status(e.message, "err"));
    });
  }

  function renderPanel() {
    const panel = $("panel");
    if (!current) return;
    const mem = current.memory || {};

    if (tab === "bible") {
      renderBiblePanel(panel);
      return;
    }

    if (tab === "audience") {
      panel.innerHTML = `<div class="audience-page" id="audience-panel-root"><p class="muted">加载观众校验状态…</p></div>`;
      mountAudiencePanel();
      return;
    }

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
      const fkStatus = formatKey(current.meta.format);
      const videoBlock =
        fkStatus === "short_story"
          ? `<div class="section-h">视频（需显式改编）</div>
             <p class="muted">短篇（short_story）不直接当短剧跑视频；如需视频请点「将短篇改编为短剧」：保留原短篇，新建 derived_project_type=short_drama 的改编项目，先集解析/逐场剧本再切片。</p>
             <div class="row"><button type="button" class="primary" id="status-open-video">将短篇改编为短剧</button></div>`
          : `<div class="section-h">视频（长篇需改编）</div>
             <p class="muted">长篇（serial）保留长篇写作，不直接显示视频入口；如需视频请走「改编为短剧」。</p>
             <div class="row"><button type="button" class="ghost" id="status-open-video">改编为短剧</button></div>`;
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
        <p class="muted">${formatZh(current.meta.format)} · ${esc(current.meta.genre)} · ${esc(current.meta.topic)}</p>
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
      if (openV) {
        openV.onclick = () => openAdaptModal();
      }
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
    renderShelf();
  }

  async function refreshCurrentView(forceNovelId = "") {
    try {
      await refreshBooks();
    } catch (_) {}
    const nid = forceNovelId || current?.id || "";
    if (!nid) return;
    if (forceNovelId && current?.id && forceNovelId !== current.id) return;
    try {
      current = await api("/api/novels/" + nid);
    } catch (_) {
      return;
    }
    if (inVideoStudio) {
      try {
        await refreshVideo();
      } catch (_) {}
      updateSideChatContext();
      return;
    }
    if (inCardMode) {
      try {
        await refreshCards();
      } catch (_) {}
      updateSideChatContext();
      return;
    }
    if ($("desk")?.classList.contains("open")) {
      const chapters = current.chapters || [];
      if (selectedChapter == null || !chapters.some((c) => c.number === selectedChapter)) {
        selectedChapter = chapters[0]?.number ?? null;
      }
      try {
        await loadBundle(selectedChapter);
      } catch (_) {}
      renderChapters();
      renderToolbar();
      renderPanel();
      renderContext();
    }
    updateSideChatContext();
  }

  async function refreshChat(chatId = "") {
    const cid = String(chatId || "").trim();
    // 切到别的会话前，先把旧会话仍在跑的流式请求停掉并丢弃回包
    if (chatStreamState.active && cid && cid !== chatStreamState.chatId) {
      await resetChatStreamForSwitch();
    }
    chat = await api("/api/chat" + (cid ? `?chat_id=${encodeURIComponent(cid)}` : ""));
    if (chatAgents.length) syncChatAgentScope();
    if (chat?.running && !chatStreamState.active && chat?.id) {
      // 页面刷新/重连时：服务端仍在本轮回复，显示停止按钮并允许排队，不假装本地有流
      chatStreamState = { active: true, chatId: chat.id, assistantIdx: -1, stopRequested: false, detached: true };
      updateChatStreamUI();
      const qn = Array.isArray(chat.queue) ? chat.queue.length : 0;
      if (qn) setChatQueueCount(qn);
    }
    renderChat();
  }

  async function restoreLastOpenedNovel() {
    if (current?.id) return current;
    if (!lastOpenedNovelId) return null;
    try {
      await openNovel(lastOpenedNovelId, { syncHash: false, autoRoute: false });
      return current || null;
    } catch (e) {
      lastOpenedNovelId = "";
      return null;
    }
  }

  async function openNovel(id, { syncHash = true, page = null, autoRoute = true } = {}) {
    rememberHomeChat();
    current = await api("/api/novels/" + id);
    lastOpenedNovelId = current?.id || id || "";
    lastOpenedNovelFormat = formatKey(current?.meta?.format);
    // 切书时若项目对话抽屉开着，先收起，避免抽屉仍显示上一部作品的会话
    if (sideChatOpen) {
      sideChatOpen = false;
      $("project-chat-drawer")?.setAttribute("hidden", "");
      updateChatStreamUI();
    }
    // 对话区跟随当前作品：切到该作品绑定的 chat_id（避免显示另一部书的会话）
    await refreshChat(current?.chat_id || current?.meta?.chat_id || "");
    selectedChapter = current.chapters?.[0]?.number ?? null;
    // 严格分工：short_drama 不进书桌，直接进入短剧台（默认「短剧底稿」页）
    if (formatKey(current.meta?.format) === "short_drama") {
      if (!autoRoute) return;
      await openVideoStudio({ syncHash, page: page || "draft" });
      status("已打开短剧台《" + (current.meta.title || "未命名") + "》", "ok");
      return;
    }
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
      if (b.id === "open-settings" || b.id === "close-settings" || b.id === "theme-toggle" || b.id === "lang-toggle") return;
      // 对话输入/发送/停止/历史/项目对话抽屉始终可用（非阻塞流式回复）
      if (b.closest("#chat-input-wrap, .chat-agent-bar, #project-chat-drawer, #chat-history-panel, .card-chat-input")) return;
      b.disabled = !!on;
    });
    if (!on) syncModeSwitch(modeSwitchActive);
  }

  /* —— 暗黑模式 —— */
  function applyTheme(theme) {
    const dark = theme === "dark";
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    const btn = $("theme-toggle");
    if (btn) {
      btn.textContent = _tr(dark ? "亮色" : "暗色");
      btn.setAttribute("aria-pressed", dark ? "true" : "false");
      btn.title = _tr(dark ? "切换到亮色模式" : "切换到暗黑模式");
    }
  }

  function initLang() {
    const btn = $("lang-toggle");
    if (!btn || !window.I18N) return;
    btn.onclick = () => {
      const next = window.I18N.toggleLang();
      applyTheme(document.documentElement.dataset.theme || "light");
      syncModelChip();
      status(next === "en" ? "Switched to English" : "已切换为中文", "ok");
    };
    window.I18N.onChange(() => {
      applyTheme(document.documentElement.dataset.theme || "light");
      syncModelChip();
    });
  }

  function initTheme() {
    const saved = localStorage.getItem("mb-theme");
    const prefersDark =
      window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
    const theme = saved === "dark" || saved === "light" ? saved : prefersDark ? "dark" : "light";
    applyTheme(theme);
    $("theme-toggle").onclick = () => {
      const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      localStorage.setItem("mb-theme", next);
      applyTheme(next);
      status(next === "dark" ? "已切换到暗黑模式" : "已切换到亮色模式", "ok");
    };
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

  let chatStreamAbort = null;

  function chatNovelId() {
    return current?.id || chat?.novel_id || "";
  }

  function updateChatStreamUI() {
    const active = !!chatStreamState.active;
    const pairs = [
      [$("chat-send"), $("chat-stop")],
      [$("side-chat-send"), $("side-chat-stop")],
      [$("card-chat-send"), $("card-chat-stop")],
    ];
    for (const [send, stop] of pairs) {
      if (stop) stop.hidden = !active;
      if (send) {
        send.textContent = active ? "排队" : "发送";
        send.title = active ? "当前回复进行中：点击把消息加入队列，稍后自动补答" : "";
      }
    }
  }

  function setChatQueueCount(n) {
    const count = Math.max(0, Number(n) || 0);
    for (const q of [$("chat-queue-bar"), $("side-chat-queue-bar")]) {
      if (!q) continue;
      if (count > 0) {
        q.hidden = false;
        q.textContent = `已排队 ${count} 条消息：当前回复结束后自动补答（「停止本轮」只中止当前对话，不影响后台渲染/写作）`;
      } else {
        q.hidden = true;
        q.textContent = "";
      }
    }
  }

  function isStopCommandText(text) {
    const t = String(text || "").trim();
    return /^(停|停止|取消|停止本轮|停止回复|取消回复|\/stop|stop|cancel)$/i.test(t);
  }

  async function stopChatTurn() {
    if (!chatStreamState.active) return status("当前没有进行中的回复", "ok");
    chatStreamState.stopRequested = true;
    status("正在停止本轮回复（后台任务不受影响）…");
    const wasDetached = !!chatStreamState.detached;
    try {
      await api("/api/chat/stop", {
        method: "POST",
        body: JSON.stringify({ chat_id: chatStreamState.chatId || chat?.id || "" }),
      });
      if (wasDetached) {
        chatStreamState.active = false;
        chatStreamState.stopRequested = false;
        chatStreamState.detached = false;
        updateChatStreamUI();
        setChatQueueCount(0);
        try {
          chat = await api("/api/chat" + (chat?.id ? `?chat_id=${encodeURIComponent(chat.id)}` : ""));
          renderChat();
        } catch (_) {}
        status("已停止当前回复（后台任务与渲染队列未受影响）", "ok");
      }
    } catch (err) {
      if (chatStreamAbort) {
        try {
          chatStreamAbort.abort();
        } catch (_) {}
      }
      status("停止请求失败：" + (err.message || "未知错误"), "err");
    }
  }

  async function stopChatStep(stepId, btn) {
    const sid = String(stepId || "").trim();
    if (!sid) return;
    if (btn) {
      btn.disabled = true;
      btn.textContent = "停止中…";
    }
    try {
      const res = await api("/api/chat/step-stop", {
        method: "POST",
        body: JSON.stringify({ chat_id: chatStreamState.chatId || chat?.id || "", step_id: sid }),
      });
      if (res && res.step_stopped) status("已请求停止该步骤（后台任务不受影响）", "ok");
      else status("该步骤当前未在运行", "ok");
    } catch (err) {
      if (btn) {
        btn.disabled = false;
        btn.textContent = "停止此步";
      }
      status(err.message || "停止步骤失败", "err");
    }
  }

  function queueChatMessage(message, agentId = "", agentLabel = "总控") {
    if (!chat) chat = { messages: [] };
    chat.messages = chat.messages || [];
    const optimistic = { role: "user", content: message, _localQueued: true };
    chat.messages.push(optimistic);
    renderChat({ streamIdx: chatStreamState.assistantIdx >= 0 ? chatStreamState.assistantIdx : undefined });
    setChatQueueCount(1);
    status("当前回复进行中：消息已排队，稍后自动补答", "ok");
    const chatId = chat?.id || "";
    api("/api/chat/queue", {
      method: "POST",
      body: JSON.stringify({ message, agent: agentId || "", chat_id: chatId, novel_id: chatNovelId() }),
    })
      .then((res) => {
        if (res?.queued) {
          setChatQueueCount(Number(res.count) || 1);
          return;
        }
        // 竞态兜底：服务端本轮刚好已结束 → 撤回乐观占位，等本地流收尾后按普通消息发送
        if (chat?.messages) {
          const idx = chat.messages.indexOf(optimistic);
          if (idx >= 0) chat.messages.splice(idx, 1);
          renderChat({
            streamIdx: chatStreamState.assistantIdx >= 0 ? chatStreamState.assistantIdx : undefined,
          });
        }
        setChatQueueCount(0);
        const retry = () => {
          if (chatStreamState.active) {
            setTimeout(retry, 80);
            return;
          }
          sendChatStreaming(message, agentId, agentLabel);
        };
        setTimeout(retry, 80);
      })
      .catch(() => {
        if (chat?.messages) {
          const idx = chat.messages.indexOf(optimistic);
          if (idx >= 0) chat.messages.splice(idx, 1);
          renderChat();
        }
        setChatQueueCount(0);
        status("排队请求失败，请稍后重试", "err");
      });
  }

  async function sendChatStreaming(message, agentId = "", agentLabel = "总控") {
    const stopCmd = isStopCommandText(message);
    if (stopCmd) {
      await stopChatTurn();
      return;
    }
    if (!chat) chat = { messages: [] };
    if (chatStreamState.active && chatStreamState.detached) {
      // 重连后的“分离态”：先确认服务端本轮是否仍在跑；已结束则恢复普通发送
      try {
        const live = await api("/api/chat" + (chat?.id ? `?chat_id=${encodeURIComponent(chat.id)}` : ""));
        if (!live.running) {
          chat = live;
          chatStreamState.active = false;
          chatStreamState.detached = false;
          updateChatStreamUI();
          setChatQueueCount(0);
        }
      } catch (_) {}
    }
    if (chatStreamState.active) {
      // 当前有回复在生成：不阻塞输入，直接入队，等本轮结束自动补答
      queueChatMessage(message, agentId, agentLabel);
      return;
    }
    const chatId = chat?.id || "";
    const novelId = chatNovelId();
    const streamEpoch = chatStreamEpoch;
    const isCurrentStream = () => streamEpoch === chatStreamEpoch && (chat?.id || "") === chatId;
    chat.messages = chat.messages || [];
    chat.messages.push({ role: "user", content: message });
    chat.messages.push({ role: "assistant", content: "", agent: agentLabel || "总控", agent_id: agentId || "", blocks: [] });
    let assistantIdx = chat.messages.length - 1;
    chatStreamState = { active: true, chatId, assistantIdx, stopRequested: false, detached: false };
    chatStreamAbort = typeof AbortController !== "undefined" ? new AbortController() : null;
    updateChatStreamUI();
    setChatQueueCount(0);
    renderChat({ streamIdx: assistantIdx });
    setChatSkills([], {}, [], CHAT_FLOW_LABEL);
    setChatFlowProgress({ step: "search", label: "检索", detail: "正在读取项目数据 / 检索上下文…", pct: 5 });
    status("对话中…（可继续输入排队，或点「停止本轮」）");
    let gotToken = false;
    let gotDone = false;
    let endedStopped = false;
    try {
      const res = await fetch("/api/chat/message/stream", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
        body: JSON.stringify({
          message,
          agent: agentId || "",
          chat_id: chatId,
          novel_id: novelId,
          selection: currentProjectSelection() || {},
        }),
        cache: "no-store",
        signal: chatStreamAbort ? chatStreamAbort.signal : undefined,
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
      let stale = false;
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
          // 已切到别的会话/新开对话：丢弃旧会话的流式回包
          if (!isCurrentStream()) {
            stale = true;
            try {
              reader.cancel();
            } catch (_) {}
            break;
          }
          if (evt.event === "progress") {
            setChatFlowProgress(evt);
            status(evt.detail || evt.label || "对话中…");
          } else if (evt.event === "meta") {
            if (evt.agent && chat.messages[assistantIdx]) {
              chat.messages[assistantIdx].agent = evt.agent;
            }
            setChatSkills(evt.skills || [], evt.research, evt.agents || [], evt.flow_label);
            setChatFlowProgress({
              step: "reply",
              label: "答复",
              detail: "开始流式答复…",
              pct: 80,
              flow_label: evt.flow_label || CHAT_FLOW_LABEL,
            });
          } else if (evt.event === "block" && evt.block) {
            const m = chat.messages[assistantIdx];
            if (m) {
              m.blocks = Array.isArray(m.blocks) ? m.blocks : [];
              const bid = evt.block?.data?.block_id;
              const prevIdx = bid
                ? m.blocks.findIndex((b) => b && b.data && b.data.block_id === bid)
                : -1;
              if (prevIdx >= 0) m.blocks[prevIdx] = evt.block;
              else m.blocks.push(evt.block);
              renderChat({ streamIdx: assistantIdx });
            }
          } else if (evt.event === "step_stopped") {
            status(evt.message || "已停止该步骤（后台任务不受影响）", "ok");
          } else if (evt.event === "token" && evt.text) {
            gotToken = true;
            chat.messages[assistantIdx].content += evt.text;
            paintChatStream(assistantIdx);
          } else if (evt.event === "queued") {
            // 页面刷新等场景：服务端已在跑，本轮没有活动连接；提示排队并允许停止
            const qn = Number(evt.queued) || 1;
            if (!chatStreamState.active) {
              chatStreamState = { active: true, chatId: chatId || evt.chat?.id || "", assistantIdx, stopRequested: false, detached: false };
              updateChatStreamUI();
            }
            setChatQueueCount(qn);
          } else if (evt.event === "queued_merged") {
            setChatQueueCount(0);
            for (const mm of evt.messages || []) {
              const localIdx = (chat.messages || []).findIndex((x) => x && x._localQueued && x.content === mm.content);
              if (localIdx >= 0) delete chat.messages[localIdx]._localQueued;
              else if (!(chat.messages || []).some((x) => x && x.role === "user" && x.content === mm.content)) {
                chat.messages.push({ role: "user", content: mm.content });
              }
            }
            renderChat({ streamIdx: assistantIdx });
          } else if (evt.event === "followup_start") {
            setChatQueueCount(0);
            if (evt.chat) chat = evt.chat;
            chat.messages = chat.messages || [];
            chat.messages.push({ role: "assistant", content: "", agent: "总控", agent_id: "", blocks: [] });
            assistantIdx = chat.messages.length - 1;
            chatStreamState.assistantIdx = assistantIdx;
            gotToken = false;
            setChatFlowProgress({ step: "reply", label: "补答", detail: evt.note || "排队消息补答中…", pct: 45 });
            renderChat({ streamIdx: assistantIdx });
            status(evt.note || "正在补答排队消息…");
          } else if (evt.event === "stopped") {
            endedStopped = true;
            status(evt.message || "已停止本轮回复；后台任务未受影响", "ok");
          } else if (evt.event === "proposal" && evt.proposal) {
            if (chat.messages[assistantIdx]) {
              chat.messages[assistantIdx].project_proposal = evt.proposal;
              renderChat({ streamIdx: assistantIdx });
            }
          } else if (evt.event === "done") {
            if (evt.queued_only) continue;
            gotDone = true;
            if (evt.chat) chat = evt.chat;
            const msgs = chat.messages || [];
            for (const m of msgs) {
              if (m?.role === "assistant" && typeof m.content === "string") m.content = cleanChatText(m.content);
            }
            clearChatFlowProgress();
            setChatQueueCount(0);
            setChatSkills([], chat.last_research, ["Ideation"], CHAT_FLOW_LABEL);
            renderChat();
          } else if (evt.event === "error") {
            throw new Error(evt.message || "对话失败");
          }
        }
        if (stale) break;
      }
      if (stale) return;
      if (!gotToken && !gotDone && !endedStopped) {
        throw new Error("流式无内容");
      }
      if (endedStopped) status("已停止本轮回复（后台任务与渲染队列未受影响）", "ok");
      else status(gotToken ? "已流式回复" : "已回复", "ok");
    } catch (err) {
      if (streamEpoch !== chatStreamEpoch) return; // 已切换会话：丢弃旧请求错误
      const wasStopped = chatStreamState.stopRequested || endedStopped;
      if (!gotToken && !wasStopped) {
        try {
          if (chat?.messages?.[assistantIdx]?.role === "assistant") chat.messages.pop();
          if (chat?.messages?.length && chat.messages[chat.messages.length - 1]?.role === "user") {
            chat.messages.pop();
          }
          chat = await api("/api/chat/message", {
            method: "POST",
            body: JSON.stringify({ message, agent: agentId || "", chat_id: chatId, novel_id: novelId }),
          });
          clearChatFlowProgress();
          setChatQueueCount(0);
          renderChat();
          setChatSkills([], chat.last_research, ["Ideation"], CHAT_FLOW_LABEL);
          status("已回复（非流式兜底）", "ok");
        } catch (err2) {
          status(err2.message || err.message, "err");
        }
      } else {
        status(
          wasStopped ? "已停止本轮回复（后台任务与渲染队列未受影响）" : err.message || "流式中断",
          wasStopped ? "ok" : "err"
        );
        try {
          chat = await api("/api/chat" + (chatId ? `?chat_id=${encodeURIComponent(chatId)}` : ""));
          renderChat();
        } catch (_) {}
      }
    } finally {
      if (streamEpoch === chatStreamEpoch) {
        chatStreamState.active = false;
        chatStreamState.stopRequested = false;
        chatStreamAbort = null;
        updateChatStreamUI();
        setChatQueueCount(0);
      }
    }
  }

  function looksLikeProposalText(text) {
    const t = String(text || "").trim();
    if (t.length < 20) return false;
    return /(第\s*[0-9零一二三四五六七八九十百]+\s*[集场章幕]|主要人物\s*[:：]|合规边界|分场|分镜|旁白\s*[:：]|画外音|(?:^|\n)\s*(?:EP|SC)\d{1,3})/.test(t);
  }

  $("chat-send").onclick = async () => {
    const message = $("chat-text").value.trim();
    if (!message) return status("先输入想法", "err");
    const picked = selectedChatAgentFromText(message);
    if (picked) persistChatAgent(picked.id);
    const active = picked || activeChatAgentOrDefault();
    $("chat-text").value = "";
    hideMentionMenu();
    syncChatAgentBarState();
    if (isStopCommandText(message)) {
      await stopChatTurn();
      $("chat-text").focus();
      return;
    }
    // 回复生成中：不阻塞输入，自动入队，等本轮说完后补答
    if (chatStreamState.active) {
      queueChatMessage(message, active ? active.id : "", active ? active.label : "总控");
      $("chat-text").focus();
      return;
    }
    // 粘贴的剧本/长文材料：走流式解析（分阶段过程回显 + 卡片渐进出现 + 最终确认卡），不让前端解析半截 JSON
    if (looksLikeProposalText(message)) {
      await previewProjectProposal([], [], { text: message });
      return;
    }
    await sendChatStreaming(
      message,
      active ? active.id : "",
      active ? active.label : "总控"
    );
    $("chat-text").focus();
  };

  $("chat-text").addEventListener("input", () => {
    updateMentionMenu();
    syncChatAgentBarState();
  });
  $("chat-text").addEventListener("click", () => updateMentionMenu());
  $("chat-text").addEventListener("blur", () => setTimeout(hideMentionMenu, 140));
  $("chat-text").addEventListener("keydown", (e) => {
    if (mentionState.open) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        if (mentionState.items.length) {
          mentionState.index = (mentionState.index + 1) % mentionState.items.length;
          renderMentionMenu();
        }
        return;
      }
      if (e.key === "ArrowUp") {
        e.preventDefault();
        if (mentionState.items.length) {
          mentionState.index =
            (mentionState.index - 1 + mentionState.items.length) % mentionState.items.length;
          renderMentionMenu();
        }
        return;
      }
      if ((e.key === "Enter" || e.key === "Tab") && mentionState.items.length) {
        e.preventDefault();
        pickMentionItem(mentionState.items[mentionState.index].id);
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        hideMentionMenu();
        return;
      }
    }
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      $("chat-send").click();
    }
  });

  async function createNovelFromChatWithFormat(fmtOverride, labelOverride) {
    const agent = currentChatAgent();
    const fmt = fmtOverride || agent?.create_format || "serial";
    const label =
      labelOverride ||
      agent?.create_label ||
      (fmt === "short_drama"
        ? "根据对话创建短剧"
        : fmt === "short_story"
        ? "根据对话创建短篇"
        : "根据对话创建书");
    try {
      const novel = await run(label, "/api/chat/create-novel", {
        method: "POST",
        body: JSON.stringify({ format: fmt, agent: fmtOverride ? "" : agent?.id || "", chat_id: chat?.id || "" }),
      });
      await refreshBooks();
      await refreshChat();
      if (fmt === "short_drama") {
        // 短剧不进书桌：直接跳短剧台「短剧底稿」页
        await openNovel(novel.id, { page: "draft" });
        status(
          "短剧已根据对话创建：project.type=short_drama，已生成结构化底稿并直接进入短剧台「短剧底稿」。",
          "ok"
        );
      } else {
        await openNovel(novel.id);
        tab = "status";
        syncTabs();
        renderToolbar();
        renderPanel();
        if (fmt === "short_story") {
          status("短篇已根据对话创建（番茄规范）。可「分析创意」或「一键写短篇」。", "ok");
        } else {
          status("书已创建。书况页可看创意/框架摘要；先「分析创意」再「生成架构」，或直接「一键写完全书」。", "ok");
        }
      }
    } catch (err) {
      status(err.message, "err");
    }
  }

  $("create-from-chat").onclick = () => createNovelFromChatWithFormat();

  $("create-short-from-chat").onclick = async () => {
    try {
      // 显式短篇路径：保留原番茄短篇创建（不覆盖已有短篇/长篇项目）
      const novel = await run("根据对话创建短篇", "/api/chat/create-novel", {
        method: "POST",
        body: JSON.stringify({ format: "short_story", chat_id: chat?.id || "" }),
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
    // 先停掉/丢弃旧会话仍在进行的流式回复，避免旧回包把旧消息写回新会话
    await resetChatStreamForSwitch();
    chat = await api("/api/chat/new", { method: "POST" });
    homeChatId = String(chat?.id || "");
    persistHomeChatId(homeChatId);
    lastOpenedNovelId = "";
    lastOpenedNovelFormat = "";
    if (current) {
      current.chat_id = "";
    }
    setChatQueueCount(0);
    syncChatAgentScope();
    syncModeSwitchVisibility();
    renderChat();
    updateChatStreamUI();
    $("chat-skills") && ($("chat-skills").hidden = true);
    // 新会话回到顶部，避免停留在旧会话滚下去的位置导致标题栏被顶栏遮住
    try {
      window.scrollTo(0, 0);
      document.scrollingElement && (document.scrollingElement.scrollTop = 0);
      if ($("chat-log")) $("chat-log").scrollTop = 0;
    } catch (_) {}
    if (!$("chat-history-panel")?.hidden) loadChatHistory();
    status("已开新对话（上一段会话已归档到历史对话）", "ok");
  };

  function currentProjectSelection() {
    if (!current?.id) return null;
    if (inVideoStudio) {
      if (videoStudioView === "detail" && videoSelectedClipId) {
        return { kind: "clip", clip_id: videoSelectedClipId, ep: videoSelectedEp ?? null };
      }
      if (videoSelectedEp != null) return { kind: "episode", ep: Number(videoSelectedEp) };
      return null;
    }
    if (!inCardMode && selectedChapter != null) {
      return { kind: "chapter", chapter: Number(selectedChapter) };
    }
    return null;
  }

  function updateSideChatContext() {
    const el = $("side-chat-context");
    if (!el) return;
    const drawer = $("project-chat-drawer");
    const sel = currentProjectSelection();
    if (!sel || (drawer && drawer.hidden)) {
      el.hidden = true;
      el.textContent = "";
      return;
    }
    if (sel.kind === "chapter") {
      el.textContent = `对话已关联左侧选中：第 ${sel.chapter} 章`;
    } else if (sel.kind === "clip") {
      el.textContent = `对话已关联左侧选中：镜头 ${sel.clip_id}${sel.ep ? ` · 第${sel.ep}集` : ""}`;
    } else if (sel.kind === "episode") {
      el.textContent = `对话已关联左侧选中：第 ${sel.ep} 集`;
    } else {
      el.hidden = true;
      el.textContent = "";
      return;
    }
    el.hidden = false;
  }

  function updateProjectChatToggle() {
    const btn = $("toggle-project-chat");
    if (!btn) return;
    const can = !!(current?.id && (inVideoStudio || $("desk")?.classList.contains("open") || inCardMode));
    btn.hidden = !can;
    updateSideChatContext();
  }

  async function openProjectChat(forceOpen = true) {
    if (!current?.id) return status("请先打开一部作品", "err");
    const drawer = $("project-chat-drawer");
    if (!drawer) return;
    sideChatOpen = !!forceOpen;
    drawer.hidden = !sideChatOpen;
    updateSideChatContext();
    if (!sideChatOpen) return;
    syncChatAgentScope();
    $("side-chat-title").textContent = "项目对话 · " + (current.meta?.title || "未命名");
    $("side-chat-sub").textContent =
      formatZh(formatKey(current.meta?.format)) + (current.chat_id ? "" : " · 首次发送后自动绑定");
    try {
      const boundId = current.chat_id || current.meta?.chat_id || "";
      if (boundId) {
        if (!chat || chat.id !== boundId) chat = await api("/api/chat?chat_id=" + encodeURIComponent(boundId));
      } else if (chat && chat.novel_id === current.id) {
        // 已绑定当前作品
      } else if (chat && !chat.novel_id) {
        // 延续刚开书前的对话：把当前会话绑定到这部作品
        try {
          const res = await api("/api/chat/link", {
            method: "POST",
            body: JSON.stringify({ chat_id: chat.id, novel_id: current.id }),
          });
          if (res?.chat) chat = res.chat;
        } catch (_) {}
        current.chat_id = chat?.id || "";
      } else {
        chat = await api(`/api/chat/new?novel_id=${encodeURIComponent(current.id)}`, { method: "POST" });
        current.chat_id = chat.id;
      }
    } catch (err) {
      status("打开项目对话失败：" + (err.message || "未知错误"), "err");
    }
    renderChatAgentBar();
    renderChat({
      streamIdx:
        chatStreamState.active && chatStreamState.chatId === (chat?.id || "")
          ? chatStreamState.assistantIdx
          : undefined,
    });
    updateChatStreamUI();
    setTimeout(() => $("side-chat-text")?.focus(), 30);
  }

  async function sendSideChat() {
    const ta = $("side-chat-text");
    const raw = (ta?.value || "").trim();
    if (!raw) return status("先输入指令", "err");
    const picked = selectedChatAgentFromText(raw);
    if (picked) persistChatAgent(picked.id);
    const active = picked || activeChatAgentOrDefault();
    ta.value = "";
    syncChatAgentBarState();
    if (isStopCommandText(raw)) {
      await stopChatTurn();
      ta.focus();
      return;
    }
    await sendChatStreaming(raw, active ? active.id : "", active ? active.label : "总控");
    ta.focus();
  }

  function toggleChatHistory(force) {
    const panel = $("chat-history-panel");
    if (!panel) return;
    const open = force != null ? !!force : panel.hidden;
    panel.hidden = !open;
    if (open) loadChatHistory();
  }

  function fmtHistoryTime(s) {
    if (!s) return "";
    const d = new Date(s);
    if (Number.isNaN(d.getTime())) return String(s);
    const p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  }

  async function loadChatHistory() {
    const list = $("chat-history-list");
    if (!list) return;
    const filterNovel = sideChatOpen && current?.id ? current.id : "";
    const sub = $("chat-history-sub");
    if (sub) {
      sub.textContent = filterNovel
        ? `当前作品：${current?.meta?.title || filterNovel}`
        : `全部会话 · 当前作品：${current?.meta?.title || "未打开"}`;
    }
    list.innerHTML = `<p class="muted">加载中…</p>`;
    try {
      const data = await api(
        `/api/chat/list?limit=80${filterNovel ? `&novel_id=${encodeURIComponent(filterNovel)}` : ""}`
      );
      const chats = data.chats || [];
      if (!chats.length) {
        list.innerHTML = `<p class="muted">暂无历史对话${filterNovel ? "（当前作品还没有其他会话）" : ""}。每次点「新开对话」都会把上一段自动归档到这里。</p>`;
        return;
      }
      list.innerHTML = chats
        .map(
          (c) => `<button type="button" class="chat-history-item${c.active ? " is-active" : ""}" data-chat-id="${esc(
            c.id
          )}">
            <span class="chat-history-item__head">
              <span class="chat-history-item__title">${esc(c.title || "新对话")}</span>
              ${c.active ? `<span class="chat-badge is-ok">当前</span>` : c.archived ? `<span class="chat-badge is-idle">已归档</span>` : ""}
            </span>
            <span class="chat-history-item__meta">${esc(fmtHistoryTime(c.updated_at))} · ${Number(c.message_count) || 0} 条${
              c.novel_id ? " · 已绑定作品" : " · 未绑定"
            }</span>
            <span class="chat-history-item__preview">${esc((c.preview || "").slice(0, 90))}</span>
          </button>`
        )
        .join("");
      list.querySelectorAll(".chat-history-item").forEach((btn) => {
        btn.onclick = () => openChatSession(btn.dataset.chatId);
      });
    } catch (err) {
      list.innerHTML = `<p class="muted">历史加载失败：${esc(err.message || "")}</p>`;
    }
  }

  async function openChatSession(id) {
    if (!id) return;
    try {
      if (id !== (chat?.id || "")) await resetChatStreamForSwitch();
      chat = await api("/api/chat?chat_id=" + encodeURIComponent(id));
      if (isHomeVisible()) {
        homeChatId = String(chat?.id || id);
        persistHomeChatId(homeChatId);
      }
      if (chat?.novel_id && current?.id === chat.novel_id) {
        try {
          current = await api("/api/novels/" + current.id);
        } catch (_) {}
      }
      syncChatAgentScope();
      renderChat();
      toggleChatHistory(false);
      const firstUser = (chat.messages || []).find((m) => m && m.role === "user" && m.content);
      status("已切换历史对话：" + ((firstUser && firstUser.content) || "新对话").slice(0, 26), "ok");
    } catch (err) {
      status("加载会话失败：" + (err.message || "未知错误"), "err");
    }
  }

  if ($("card-chat-stop")) $("card-chat-stop").onclick = () => stopChatTurn();
  if ($("chat-stop")) $("chat-stop").onclick = () => stopChatTurn();
  if ($("side-chat-stop")) $("side-chat-stop").onclick = () => stopChatTurn();
  if ($("chat-history-btn")) $("chat-history-btn").onclick = () => toggleChatHistory();
  if ($("chat-history-close")) $("chat-history-close").onclick = () => toggleChatHistory(false);
  if ($("side-chat-history")) $("side-chat-history").onclick = () => toggleChatHistory(true);
  if ($("side-chat-close")) $("side-chat-close").onclick = () => openProjectChat(false);
  if ($("toggle-project-chat")) $("toggle-project-chat").onclick = () => openProjectChat(!sideChatOpen);
  if ($("side-chat-send")) $("side-chat-send").onclick = () => sendSideChat();
  if ($("side-chat-new")) {
    $("side-chat-new").onclick = async () => {
      if (!current?.id) return status("请先打开一部作品", "err");
      try {
        await resetChatStreamForSwitch();
        chat = await api(`/api/chat/new?novel_id=${encodeURIComponent(current.id)}`, { method: "POST" });
        current.chat_id = chat.id;
        setChatQueueCount(0);
        syncChatAgentBarState();
        renderChat();
        updateChatStreamUI();
        status("已为当前作品新开对话（上一段已归档）", "ok");
      } catch (err) {
        status(err.message || "新开对话失败", "err");
      }
    };
  }
  if ($("side-chat-text")) {
    $("side-chat-text").addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        sendSideChat();
      }
    });
    $("side-chat-text").addEventListener("input", () => syncChatAgentBarState());
  }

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

  let _vrConfig = null;
  let _vrRuntime = null;
  function _syncPostLipConfirmVis() {
    const sel = $("vr-lipsync-policy");
    const wrap = $("vr-post-lip-wrap");
    if (sel && wrap) wrap.style.display = sel.value === "allow_api_with_post_lipsync" ? "flex" : "none";
  }
  function renderVideoRoutingPanel() {
    if (!_vrConfig || !$("vr-local-enabled")) return;
    $("vr-local-enabled").checked = !!_vrConfig.local_enabled;
    $("vr-h3-enabled").checked = !!_vrConfig.h3_enabled;
    $("vr-ltx-enabled").checked = !!_vrConfig.ltx_enabled;
    $("vr-lipsync-policy").value = _vrConfig.lipsync_policy || "local_h3_only";
    $("vr-post-lipsync-confirmed").checked = !!_vrConfig.post_lipsync_confirmed;
    _syncPostLipConfirmVis();
    $("vr-allow-complex").checked = !!_vrConfig.allow_complex_direct_api;
    $("vr-allow-upgrade").checked = !!_vrConfig.allow_local_fail_upgrade_api;
    $("vr-allow-fallback").checked = !!_vrConfig.allow_api_fail_fallback_local;
    $("vr-budget-ep").value = _vrConfig.budget_per_episode ?? 20;
    const apis = _vrConfig.video_apis || [];
    const cbs = (_vrRuntime && _vrRuntime.circuit_breakers) || {};
    const stats = (_vrRuntime && _vrRuntime.stats) || {};
    const listEl = $("vr-api-list");
    if (!apis.length) {
      listEl.innerHTML = "<div class=\"muted\">暂无配置的视频 API，点「+ 新增 API」添加。</div>";
    } else {
      listEl.innerHTML = apis.map((a) => {
        const tripped = cbs[a.id];
        const st = stats[a.id] || {};
        const caps = a.capabilities || {};
        const capTags = [caps.first_frame ? "首帧" : "", caps.ref_image ? "参考图" : "", caps.native_lipsync ? "原生口型" : "", caps.max_duration ? (caps.max_duration + "s") : ""].filter(Boolean).join(" / ");
        const keyTxt = a.api_key_env ? ("ENV:" + a.api_key_env + (a.has_api_key ? " ✓" : " (未设)")) : (a.api_key_masked ? ("Key:" + a.api_key_masked) : "未配密钥");
        const badgeCls = tripped ? "vr-badge-tripped" : (a.enabled ? "vr-badge-on" : "");
        const badgeTxt = tripped ? "已熔断" : (a.enabled ? "已启用" : "已关闭");
        const statTxt = st.calls ? (" · 调用 " + st.calls + " (成 " + (st.succeeded || 0) + "/败 " + (st.failed || 0) + ", 费 " + (st.cost_total || 0).toFixed(2) + ")") : "";
        return "<div class=\"vr-api-card\">" +
          "<div class=\"row between\"><strong>#" + a.priority + " " + esc(a.name) + " <span class=\"muted\">(" + esc(a.provider_type) + ")</span></strong>" +
          "<span class=\"vr-badge " + badgeCls + "\">" + badgeTxt + "</span></div>" +
          "<div class=\"muted vr-api-meta\">" + esc(a.model || "默认模型") + " · 并发 " + a.max_concurrency + " · 上限 " + a.cost_limit + " · " + esc(keyTxt) + "</div>" +
          "<div class=\"muted vr-api-meta\">能力：" + esc(capTags || "—") + statTxt + "</div>" +
          "<div class=\"row vr-api-actions\">" +
          "<button type=\"button\" class=\"ghost\" data-vr-test=\"" + esc(a.id) + "\">测试连接</button>" +
          "<button type=\"button\" class=\"ghost\" data-vr-edit=\"" + esc(a.id) + "\">编辑</button>" +
          "<button type=\"button\" class=\"ghost\" data-vr-del=\"" + esc(a.id) + "\">删除</button>" +
          "</div></div>";
      }).join("");
      listEl.querySelectorAll("[data-vr-test]").forEach((btn) => {
        btn.onclick = async () => {
          const aid = btn.getAttribute("data-vr-test");
          try {
            const res = await api("/api/video-routing/apis/" + encodeURIComponent(aid) + "/test", { method: "POST" });
            status(aid + ": " + (res.message || (res.ok ? "连接成功" : "连接失败")), res.ok ? "ok" : "err");
          } catch (err) { status(err.message, "err"); }
        };
      });
      listEl.querySelectorAll("[data-vr-edit]").forEach((btn) => {
        btn.onclick = () => {
          const aid = btn.getAttribute("data-vr-edit");
          const item = (_vrConfig.video_apis || []).find((x) => x.id === aid);
          if (item) openVideoApiForm(item);
        };
      });
      listEl.querySelectorAll("[data-vr-del]").forEach((btn) => {
        btn.onclick = async () => {
          const aid = btn.getAttribute("data-vr-del");
          try {
            const res = await api("/api/video-routing/apis/" + encodeURIComponent(aid), { method: "DELETE" });
            _vrConfig = res.config; renderVideoRoutingPanel(); status("已删除视频 API: " + aid, "ok");
          } catch (err) { status(err.message, "err"); }
        };
      });
    }
    const rtEl = $("vr-runtime-status");
    if (rtEl) {
      const cbKeys = Object.keys(cbs);
      const stKeys = Object.keys(stats);
      if (!cbKeys.length && !stKeys.length) {
        rtEl.textContent = "运行正常 · 暂无熔断与外部 API 调用记录";
      } else {
        const lines = [];
        if (cbKeys.length) {
          lines.push("【已熔断 API】");
          cbKeys.forEach((k) => lines.push("- " + k + ": " + cbs[k].reason + " (" + cbs[k].tripped_at + ")"));
        }
        if (stKeys.length) {
          lines.push("【调用统计】");
          stKeys.forEach((k) => { const s = stats[k]; lines.push("- " + k + ": 总 " + s.calls + " · 成 " + s.succeeded + " · 败 " + s.failed + " · 审拒 " + s.moderation_rejected + " · 费用 " + (s.cost_total || 0).toFixed(2)); });
        }
        rtEl.textContent = lines.join("\n");
      }
    }
  }
  function openVideoApiForm(item = null) {
    const f = $("vr-api-form"); if (!f) return;
    f.style.display = "block";
    $("vr-form-title").textContent = item ? ("编辑视频 API：" + item.id) : "新增视频 API";
    $("vr-f-id").value = item ? item.id : ("api_" + (((_vrConfig && _vrConfig.video_apis) || []).length + 1));
    $("vr-f-name").value = item ? item.name : "";
    $("vr-f-type").value = item ? item.provider_type : "generic_async";
    $("vr-f-priority").value = item ? item.priority : (((_vrConfig && _vrConfig.video_apis) || []).length + 1);
    $("vr-f-base-url").value = item ? (item.base_url || "") : "";
    $("vr-f-key-env").value = item ? (item.api_key_env || "") : "";
    $("vr-f-key").value = "";
    $("vr-f-model").value = item ? (item.model || "") : "";
    $("vr-f-enabled").checked = item ? !!item.enabled : true;
    const caps = (item && item.capabilities) || {};
    $("vr-f-cap-ff").checked = caps.first_frame !== false;
    $("vr-f-cap-ref").checked = !!caps.ref_image;
    $("vr-f-cap-lip").checked = !!caps.native_lipsync;
    $("vr-f-max-dur").value = caps.max_duration ?? 10;
    $("vr-f-res").value = (caps.resolutions || ["720p"]).join(",");
    $("vr-f-conc").value = item ? item.max_concurrency : 2;
    $("vr-f-timeout").value = item ? item.timeout_sec : 600;
    $("vr-f-cost-limit").value = item ? item.cost_limit : 50;
  }
  async function loadVideoRouting() {
    try {
      const data = await api("/api/video-routing");
      _vrConfig = data.config; _vrRuntime = data.runtime; renderVideoRoutingPanel();
    } catch (err) { if ($("vr-runtime-status")) $("vr-runtime-status").textContent = err.message; }
  }
  if ($("vr-lipsync-policy")) $("vr-lipsync-policy").onchange = _syncPostLipConfirmVis;
  if ($("vr-new-api")) $("vr-new-api").onclick = () => openVideoApiForm(null);
  if ($("vr-form-cancel")) $("vr-form-cancel").onclick = () => { $("vr-api-form").style.display = "none"; };
  if ($("vr-save-policy")) {
    $("vr-save-policy").onclick = async () => {
      try {
        const payload = Object.assign({}, _vrConfig || {}, {
          local_enabled: !!$("vr-local-enabled").checked,
          h3_enabled: !!$("vr-h3-enabled").checked,
          ltx_enabled: !!$("vr-ltx-enabled").checked,
          lipsync_policy: $("vr-lipsync-policy").value,
          post_lipsync_confirmed: !!$("vr-post-lipsync-confirmed").checked,
          allow_complex_direct_api: !!$("vr-allow-complex").checked,
          allow_local_fail_upgrade_api: !!$("vr-allow-upgrade").checked,
          allow_api_fail_fallback_local: !!$("vr-allow-fallback").checked,
          budget_per_episode: Number($("vr-budget-ep").value) || 0,
        });
        const res = await api("/api/video-routing", { method: "PUT", body: JSON.stringify(payload) });
        _vrConfig = res.config; _vrRuntime = res.runtime; renderVideoRoutingPanel(); status("视频路由策略已保存", "ok");
      } catch (err) { status(err.message, "err"); }
    };
  }
  if ($("vr-form-save")) {
    $("vr-form-save").onclick = async () => {
      try {
        const aid = ($("vr-f-id").value || "").trim() || ("api_" + Date.now());
        const body = {
          id: aid,
          name: ($("vr-f-name").value || "").trim() || aid,
          provider_type: $("vr-f-type").value,
          enabled: !!$("vr-f-enabled").checked,
          priority: Number($("vr-f-priority").value) || 1,
          base_url: ($("vr-f-base-url").value || "").trim(),
          api_key_env: ($("vr-f-key-env").value || "").trim(),
          model: ($("vr-f-model").value || "").trim(),
          capabilities: {
            first_frame: !!$("vr-f-cap-ff").checked,
            ref_image: !!$("vr-f-cap-ref").checked,
            native_lipsync: !!$("vr-f-cap-lip").checked,
            max_duration: Number($("vr-f-max-dur").value) || 10,
            resolutions: ($("vr-f-res").value || "720p").split(",").map((s) => s.trim()).filter(Boolean),
          },
          max_concurrency: Number($("vr-f-conc").value) || 2,
          timeout_sec: Number($("vr-f-timeout").value) || 600,
          cost_limit: Number($("vr-f-cost-limit").value) || 50,
        };
        const rawKey = ($("vr-f-key").value || "").trim();
        if (rawKey) body.api_key = rawKey;
        const res = await api("/api/video-routing/apis/" + encodeURIComponent(aid), { method: "PUT", body: JSON.stringify(body) });
        _vrConfig = res.config; $("vr-api-form").style.display = "none"; renderVideoRoutingPanel(); status("视频 API " + aid + " 已保存", "ok");
      } catch (err) { status(err.message, "err"); }
    };
  }
  if ($("vr-reset-cb")) {
    $("vr-reset-cb").onclick = async () => {
      try {
        const res = await api("/api/video-routing/circuit-breakers/reset", { method: "POST" });
        _vrRuntime = res.runtime; renderVideoRoutingPanel(); status("已重置所有 API 熔断状态", "ok");
      } catch (err) { status(err.message, "err"); }
    };
  }
  $("open-settings").onclick = () => {
    $("settings-drawer").classList.add("open");
    loadSystemCatalog();
    loadVideoRouting();
  };
  // 点工具栏外任意处收起「更多」菜单
  document.addEventListener("click", () => {
    if (window.__closeToolbarMenu) window.__closeToolbarMenu();
  });
  initTheme();
  initLang();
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
    await api("/api/settings", { method: "PUT", body: JSON.stringify(readSettings()) });
    try {
      const data = await api("/api/models");
      $("model-list").innerHTML = data.models.map((m) => `<option>${esc(m)}</option>`).join("");
      if (data.models[0]) $("model").value = data.models[0];
      syncModelChip();
      status(data.models.length ? "已读到本地模型" : "接口通了，但没有模型", "ok");
    } catch (err) {
      status(err.message, "err");
    }
  };

  $("model-list").onchange = () => {
    if ($("model-list").value) {
      $("model").value = $("model-list").value;
      syncModelChip();
    }
  };

  /* ───────────────────────── 对话卡片模式 / 全局导演风格卡 ───────────────────────── */
  let inCardMode = false;
  let cardState = null;
  let cardExpandedEp = null;
  let cardDialogueFilter = "all";
  let cardImageTarget = null;
  let cardClarDraft = {};

  function assetUrl(novelId, rel) {
    if (!novelId || !rel) return "";
    const enc = String(rel)
      .split("/")
      .map((p) => encodeURIComponent(p))
      .join("/");
    return `/api/novels/${novelId}/video/asset/${enc}?t=${Date.now()}`;
  }

  function readFilesBase64(fileList) {
    const files = Array.from(fileList || []);
    return Promise.all(
      files.map(
        (f) =>
          new Promise((resolve, reject) => {
            const r = new FileReader();
            r.onload = () => {
              const s = String(r.result || "");
              const idx = s.indexOf(",");
              resolve({ filename: f.name || "upload.bin", content_base64: idx >= 0 ? s.slice(idx + 1) : s });
            };
            r.onerror = () => reject(new Error("读取文件失败：" + (f.name || "")));
            r.readAsDataURL(f);
          })
      )
    );
  }

  function splitCardList(v) {
    return Array.from(
      new Set(
        String(v || "")
          .split(/[,，;；、\n]+/)
          .map((x) => x.trim())
          .filter(Boolean)
      )
    );
  }

  function modeContext() {
    if (current?.id) {
      return { id: current.id, format: formatKey(current.meta?.format) };
    }
    const shelf = $("shelf");
    const onShelf = !!(shelf && !shelf.hidden);
    if (!onShelf && lastOpenedNovelId) {
      return { id: lastOpenedNovelId, format: lastOpenedNovelFormat || "serial", remembered: true };
    }
    return null;
  }

  function syncModeSwitch(mode) {
    modeSwitchActive = mode;
    const ctx = modeContext();
    const drama = !!(ctx && ctx.format === "short_drama");
    const novel = !!(ctx && ctx.format !== "short_drama");
    document.querySelectorAll("#mode-switch [data-mode]").forEach((b) => {
      const m = b.dataset.mode;
      const on = m === mode;
      b.classList.toggle("is-on", on);
      b.setAttribute("aria-pressed", on ? "true" : "false");
      if (!b.dataset.baseTitle) b.dataset.baseTitle = b.getAttribute("title") || "";
      let disabled = false;
      let title = b.dataset.baseTitle;
      if (m === "desk") {
        disabled = !ctx || drama;
        if (!ctx) title = "请先在书架打开一部作品";
        else if (drama) title = "短剧不进书桌，请用卡片或视频";
      } else if (m === "video") {
        disabled = !ctx;
        if (!ctx) title = "请先在书架打开一部作品";
        else if (novel) title = "短篇/长篇需先改编为短剧";
      } else if (m === "cards") {
        disabled = novel;
        if (novel) title = "对话卡片用于短剧项目";
      }
      b.disabled = disabled;
      b.title = title;
      if (m === "video") {
        const label = novel ? _tr("改编短剧", "Adapt") : _tr("视频", "Video");
        if (b.textContent !== label) b.textContent = label;
      }
    });
    if (typeof updateProjectChatToggle === "function") updateProjectChatToggle();
  }

  function hideCardShell() {
    inCardMode = false;
    document.body.classList.remove("card-mode-open");
    const box = $("card-mode");
    if (box) {
      box.hidden = true;
      box.classList.remove("open");
    }
  }

  function enterCardShell() {
    stopCastRefPoll();
    status("");
    inVideoStudio = false;
    inCardMode = true;
    $("home").classList.add("hidden");
    $("shelf")?.setAttribute("hidden", "");
    $("desk").classList.remove("open");
    if ($("video-studio")) {
      $("video-studio").hidden = true;
      $("video-studio").classList.remove("open");
    }
    const box = $("card-mode");
    if (box) {
      box.hidden = false;
      box.classList.add("open");
    }
    document.body.classList.add("card-mode-open");
    $("view-tag").textContent = "对话卡片模式";
    syncModeSwitch("cards");
    syncModeSwitchVisibility();
    syncChatAgentScope();
    initCardColResizer();
  }

  const CARD_CHAT_W_KEY = "mb-card-chat-width";

  function initCardColResizer() {
    const layout = document.querySelector(".card-layout");
    const handle = $("card-col-resizer");
    if (!layout || !handle) return;
    // 恢复上次拖拽宽度
    try {
      const saved = Number(localStorage.getItem(CARD_CHAT_W_KEY) || 0);
      if (saved >= 260) layout.style.setProperty("--card-chat-w", `${saved}px`);
    } catch (_) {}
    if (handle.dataset.inited) return;
    handle.dataset.inited = "1";
    const clampW = (w) => {
      const total = layout.getBoundingClientRect().width || 0;
      const min = 280;
      const max = Math.max(min, total - 360);
      return Math.min(max, Math.max(min, w));
    };
    const onMove = (e) => {
      const left = layout.getBoundingClientRect().left;
      const w = clampW(e.clientX - left);
      layout.style.setProperty("--card-chat-w", `${w}px`);
    };
    const onUp = () => {
      handle.classList.remove("is-dragging");
      document.body.classList.remove("card-col-resizing");
      document.removeEventListener("pointermove", onMove);
      document.removeEventListener("pointerup", onUp);
      const w = parseFloat(layout.style.getPropertyValue("--card-chat-w") || "0");
      if (w >= 260) {
        try {
          localStorage.setItem(CARD_CHAT_W_KEY, String(Math.round(w)));
        } catch (_) {}
      }
    };
    handle.addEventListener("pointerdown", (e) => {
      if (e.button != null && e.button !== 0) return;
      e.preventDefault();
      handle.classList.add("is-dragging");
      document.body.classList.add("card-col-resizing");
      document.addEventListener("pointermove", onMove);
      document.addEventListener("pointerup", onUp);
    });
    handle.addEventListener("dblclick", () => {
      layout.style.removeProperty("--card-chat-w");
      try {
        localStorage.removeItem(CARD_CHAT_W_KEY);
      } catch (_) {}
    });
  }

  function applyCardsPayload(data) {
    if (!data || typeof data !== "object") return;
    cardState = data;
    renderCardHeader();
    renderPendingDiffs();
    renderCardDeck();
    renderCardChat();
  }

  async function openCardMode({ syncHash = true, novelId = null, ep = null } = {}) {
    rememberHomeChat();
    if (novelId && (!current || current.id !== novelId)) {
      current = await api("/api/novels/" + novelId);
      if (current?.id) {
        lastOpenedNovelId = current.id;
        lastOpenedNovelFormat = formatKey(current?.meta?.format);
      }
    }
    if (current?.id) {
      lastOpenedNovelId = current.id;
      lastOpenedNovelFormat = formatKey(current?.meta?.format);
      // 卡片始终显示项目自己绑定的对话，不能沿用首页/其他会话
      const boundChatId = String(current.chat_id || current?.meta?.chat_id || "").trim();
      if (boundChatId && String(chat?.id || "") !== boundChatId) {
        await refreshChat(boundChatId);
      }
    }
    enterCardShell();
    if (ep != null) cardExpandedEp = Number(ep) || null;
    const hashWant = current?.id ? `#/book/${current.id}/cards` : "#/cards";
    if (syncHash) setHashQuiet(hashWant);
    $("card-title").textContent = current?.meta?.title
      ? `《${current.meta.title}》· 对话卡片`
      : "对话卡片 · 上传剧本开书";
    const ov = $("card-open-video");
    if (ov) ov.hidden = !current?.id;
    renderCardChat();
    if (current?.id) {
      await refreshCards(cardExpandedEp);
    } else {
      cardState = null;
      renderCardHeader();
      renderPendingDiffs();
      renderCardDeck();
    }
  }

  async function refreshCards(ep = cardExpandedEp) {
    if (!current?.id) return;
    const q = ep != null ? `?ep=${encodeURIComponent(ep)}` : "";
    const data = await api(`/api/novels/${current.id}/cards${q}`);
    cardClarDraft = {};
    applyCardsPayload(data);
  }

  function renderCardHeader() {
    const gate = cardState?.gate || {};
    const el = $("card-gate");
    if (!el) return;
    if (!current?.id) {
      el.className = "card-gate muted";
      el.textContent = "尚未选择/导入项目：点右上角「导入剧本」上传 txt/md/docx/pdf/json，或从书架打开短剧项目。";
      return;
    }
    const parseTag = gate.parse_ok === false ? ` · ⛔ 解析不完整(${(gate.parse_errors || []).length}项标红)` : " · 解析完整";
    if (gate.downstream_blocked) {
      el.className = "card-gate is-blocked";
      el.textContent = `⛔ 下游已锁定：${gate.block_reason || "请先确认全局导演风格卡与澄清选项"}${parseTag}（未确认/解析不完整禁止提纯/集解析/逐场剧本/切片/生成）`;
    } else {
      el.className = "card-gate is-ok";
      el.textContent = `✅ 风格卡已确认冻结 · 澄清已确认${parseTag} · 已确认分集 ${gate.episodes_confirmed?.join("、") || "无"}/${gate.episodes_total ?? "—"}；未确认冻结的分集卡仍禁止切片。`;
    }
  }

  function renderPendingDiffs() {
    const box = $("card-pending");
    if (!box) return;
    const diffs = cardState?.pending_image_diffs || {};
    const list = Object.values(diffs).filter((d) => d && !d.confirmed);
    if (!list.length) {
      box.hidden = true;
      box.innerHTML = "";
      return;
    }
    box.hidden = false;
    const nid = current?.id;
    const rows = list
      .map((d) => {
        const newHtml = (d.new_files || [])
          .map(
            (f) => `<div>
              <img class="cm-thumb" src="${esc(assetUrl(nid, f.path))}" alt="${esc(f.filename || "")}" onerror="this.hidden=true" />
              <div class="cm-thumb-path">v${esc(f.version)} · ${esc(f.filename || "")}</div>
            </div>`
          )
          .join("");
        return `<div class="cm-diff-row" data-diff-id="${esc(d.id)}">
          <div><strong>图片 Diff 待确认</strong> · 绑定目标：${esc(d.target_kind)} / ${esc(d.target_name)} · 新增 ${esc(d.change_count ?? (d.new_files || []).length)} 张 · 旧图 ${esc((d.old_ref_images || []).length)} 张（不覆盖）</div>
          <div class="cm-diff-cols">
            <div class="cm-diff-col"><span class="cm-badge">旧参考图（保留）</span><div class="cm-thumb-row">${
              (d.old_ref_images || []).length
                ? (d.old_ref_images || [])
                    .map(
                      (p) => `<div><img class="cm-thumb" src="${esc(assetUrl(nid, p))}" alt="" onerror="this.hidden=true" /><div class="cm-thumb-path">${esc(p)}</div></div>`
                    )
                    .join("")
                : `<span class="cm-note">无旧图（首次绑定）</span>`
            }</div></div>
            <div class="cm-diff-col"><span class="cm-badge is-warn">确认后追加的新版本</span><div class="cm-thumb-row">${newHtml}</div></div>
          </div>
          <div class="cm-actions">
            <button type="button" class="primary" data-diff-accept="${esc(d.id)}">确认采用（追加版本，不覆盖旧图）</button>
            <button type="button" class="ghost" data-diff-reject="${esc(d.id)}">丢弃本次上传</button>
          </div>
        </div>`;
      })
      .join("");
    box.innerHTML = `<h4>🖼 多图上传版本 Diff（确认后才吸附到角色/场景/风格卡）</h4>${rows}`;
    box.querySelectorAll("[data-diff-accept]").forEach((btn) => {
      btn.onclick = async () => {
        try {
          status("写入参考图版本…");
          const data = await api(`/api/novels/${current.id}/cards/image-diffs/${encodeURIComponent(btn.dataset.diffAccept)}`, {
            method: "POST",
            body: JSON.stringify({ accepted: true }),
          });
          applyCardsPayload(data);
          status("已追加新版本参考图（旧图保留），并同步到故事设定库与锁脸资产。", "ok");
        } catch (err) {
          status(err.message || "确认失败", "err");
        }
      };
    });
    box.querySelectorAll("[data-diff-reject]").forEach((btn) => {
      btn.onclick = async () => {
        try {
          const data = await api(`/api/novels/${current.id}/cards/image-diffs/${encodeURIComponent(btn.dataset.diffReject)}`, {
            method: "POST",
            body: JSON.stringify({ accepted: false }),
          });
          applyCardsPayload(data);
          status("已丢弃本次图片 Diff，旧参考图未改动。", "ok");
        } catch (err) {
          status(err.message || "操作失败", "err");
        }
      };
    });
  }

  async function uploadImagesToCard(kind, name, fileList) {
    if (!current?.id) return status("请先打开或导入一个短剧项目", "err");
    const files = await readFilesBase64(fileList);
    if (!files.length) return;
    const targetName = name || (kind === "style" ? "global" : "*");
    status(`上传 ${files.length} 张图片到 ${kind}:${targetName}（生成版本号与 Diff，不自动覆盖）…`);
    try {
      const data = await api(`/api/novels/${current.id}/cards/import-images`, {
        method: "POST",
        body: JSON.stringify({
          files,
          bindings: [{ card_kind: kind, card_name: targetName, apply_to_all: targetName === "*" }],
        }),
      });
      cardImageTarget = null;
      applyCardsPayload(data);
      status("图片已上传并生成版本 Diff：请在上方黄色区域确认采用或丢弃。", "ok");
    } catch (err) {
      status(err.message || "图片上传失败", "err");
    }
  }

  function proposalStreamCardHtml(card) {
    const t = card?.type || "";
    if (t === "episode_card") {
      return `<div class="ps-card ps-card--ep" data-ps-card="${esc(card.id || "")}">
        <div class="ps-card-head"><strong>第 ${esc(card.episode)} 集 · ${esc(card.title || "")}</strong>
          <span class="proposal-chip">${esc(card.scenes_count || 0)} 场</span></div>
        <div class="ps-card-meta">${esc(card.emotion || "情绪待定")} ${card.hook ? " · 钩子：" + esc(String(card.hook).slice(0, 36)) : ""}</div>
        <div class="ps-card-sub muted">标题 / 情绪 / 钩子 / 场次数骨架 · 场次详情懒加载</div>
      </div>`;
    }
    if (t === "character_stage_card") {
      return `<div class="ps-card ps-card--char" data-ps-card="${esc(card.id || "")}">
        <div class="ps-card-head"><strong>${esc(card.stage_label || card.name || "角色")}</strong>
          <span class="proposal-chip proposal-chip--stage">${esc(card.stage || "")}</span></div>
        <div class="ps-card-meta">${esc(card.face_id || "")} · ${esc(card.voice_id || "")}</div>
        <div class="ps-card-sub muted">${esc(String(card.clothing || "").slice(0, 40))}</div>
      </div>`;
    }
    if (t === "scene_card") {
      return `<div class="ps-card ps-card--scene" data-ps-card="${esc(card.id || "")}">
        <div class="ps-card-head"><strong>场景 · ${esc(card.name || "")}</strong>
          <span class="proposal-chip">${esc(card.time_of_day || "")}</span></div>
        <div class="ps-card-sub muted">${esc(String(card.visual || card.lighting || "").slice(0, 50))}</div>
      </div>`;
    }
    if (t === "props_card") {
      return `<div class="ps-card ps-card--props" data-ps-card="${esc(card.id || "props")}">
        <div class="ps-card-head"><strong>道具</strong></div>
        <div class="proposal-card__chips">${(card.props || []).map((x) => `<span class="proposal-chip">${esc(x)}</span>`).join("")}</div>
      </div>`;
    }
    if (t === "dialogue_summary_card") {
      return `<div class="ps-card ps-card--dlg" data-ps-card="${esc(card.id || "dialogue_summary")}">
        <div class="ps-card-head"><strong>旁白 / 对白策略</strong></div>
        <div class="ps-card-meta">旁白（画外音）${esc(card.narration_count ?? 0)} · 同屏短句（对白）${esc(card.onscreen_dialogue_count ?? 0)} · 纯动作/空镜 ${esc(card.action_count ?? 0)}</div>
      </div>`;
    }
    if (t === "style_card") {
      const sb = card.style_bible || {};
      return `<div class="ps-card ps-card--style" data-ps-card="${esc(card.id || "style_global_v1")}">
        <div class="ps-card-head"><strong>全局导演风格卡</strong><span class="proposal-card__badge">未确认</span></div>
        <div class="proposal-card__chips">${(sb.style_tags || []).map((x) => `<span class="proposal-chip">${esc(x)}</span>`).join("")}</div>
        <div class="ps-card-sub muted">${esc(String(sb.art_color || "").slice(0, 60))}</div>
      </div>`;
    }
    return "";
  }

  async function previewProjectProposal(files, images, opts = {}) {
    const fileList = files || [];
    const imageList = images || [];
    const inputText = String(opts?.text || "").trim();
    if (!fileList.length && !imageList.length && !inputText) return null;
    const retryStage = opts?.retry_stage || "";
    const log = $("chat-log");
    if (!log) return null;
    if (!retryStage) {
      const u = document.createElement("article");
      u.className = "chat-msg chat-msg--user";
      u.innerHTML = `<div class="chat-msg__role">你</div><div class="chat-msg__text">${
        fileList.length
          ? esc(`上传文件：${fileList.map((f) => f.filename || "文件").slice(0, 4).join("、")}${fileList.length > 1 ? ` 等 ${fileList.length} 个` : ""}`)
          : imageList.length
          ? esc(`上传图片：${imageList.map((f) => f.filename || "图片").slice(0, 4).join("、")}${imageList.length > 1 ? ` 等 ${imageList.length} 张` : ""}`)
          : esc(inputText.slice(0, 2000))
      }</div>`;
      log.appendChild(u);
    }
    const wrap = document.createElement("div");
    wrap.className = "proposal-live-wrap";
    const article = document.createElement("article");
    article.className = "chat-msg chat-msg--assistant chat-msg--has-proposal chat-msg--proposal-stream";
    article.innerHTML = `<div class="chat-msg__role">短剧编剧 · 流式解析</div>
      <div class="proposal-process" data-ps-process>
        <div class="proposal-process__head"><strong>解析过程</strong><span class="proposal-process__model" data-ps-model>模型：…</span></div>
        <ol class="proposal-timeline" data-ps-timeline></ol>
        <div class="proposal-progress" data-ps-progress hidden></div>
      </div>
      <div class="chat-msg__text" data-ps-text>${retryStage ? "重试阶段：" + esc(retryStage) + "…" : "…"}</div>
      <div class="proposal-stream-cards" data-ps-cards></div>`;
    wrap.appendChild(article);
    log.appendChild(wrap);
    log.scrollTop = log.scrollHeight;

    const timelineEl = article.querySelector("[data-ps-timeline]");
    const progressEl = article.querySelector("[data-ps-progress]");
    const textEl = article.querySelector("[data-ps-text]");
    const cardsEl = article.querySelector("[data-ps-cards]");
    const modelEl = article.querySelector("[data-ps-model]");
    const stages = [];
    const stageMap = {};
    const cardStates = {};
    const cardKey = (card) => String(card?.id || card?.episode || card?.stage_label || card?.name || "card");
    const paintCard = (card, { append = false } = {}) => {
      const key = cardKey(card);
      cardStates[key] = { ...(cardStates[key] || {}), ...card };
      const html = proposalStreamCardHtml(cardStates[key]);
      if (!html) return;
      const tmp = document.createElement("div");
      tmp.innerHTML = html;
      const fresh = tmp.firstElementChild;
      if (!fresh) return;
      const old = cardsEl.querySelector(`[data-ps-card="${key.replace(/["\\]/g, "")}"]`);
      if (old && old.parentNode === cardsEl) cardsEl.replaceChild(fresh, old);
      else if (append) cardsEl.appendChild(fresh);
    };
    let streamText = retryStage ? "" : "";
    let confirmProposal = null;
    let lastError = null;
    const scrollBottom = () => {
      try {
        log.scrollTop = log.scrollHeight;
      } catch (_) {}
    };
    const renderStages = () => {
      timelineEl.innerHTML = stages
        .map((st) => {
          const mark = st.status === "done" ? "✓" : st.status === "error" ? "✕" : st.status === "running" ? "…" : "○";
          return `<li class="proposal-tl-item is-${esc(st.status)}">
            <span class="proposal-tl-mark">${mark}</span>
            <span class="proposal-tl-body">
              <strong>${esc(st.label || st.stage)}</strong>
              ${st.detail ? `<span class="proposal-tl-detail">${esc(st.detail)}</span>` : ""}
              ${st.summary ? `<span class="proposal-tl-summary">${esc(st.summary)}</span>` : ""}
            </span>
          </li>`;
        })
        .join("");
    };
    const upsertStage = (stage, patch) => {
      let st = stageMap[stage];
      if (!st) {
        st = { stage, label: patch.label || stage, detail: "", summary: "", status: "running" };
        stageMap[stage] = st;
        stages.push(st);
      }
      Object.assign(st, patch);
      if (!patch.label && st.label === stage) {
        // keep
      }
      renderStages();
    };

    status(retryStage ? `正在重试阶段：${retryStage}…` : "正在流式解析内容（过程回显 + 卡片渐进出现）…");
    setBusy(true);
    let finalChat = null;
    try {
      const resp = await fetch("/api/chat/proposal/stream", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          files: fileList,
          images: imageList,
          text: inputText,
          chat_id: chat?.id || "",
          retry_stage: retryStage,
        }),
      });
      if (!resp.ok || !resp.body) {
        let msg = `HTTP ${resp.status}`;
        try {
          const j = await resp.json();
          msg = j.detail?.message || j.detail || msg;
        } catch (_) {}
        throw new Error(String(msg));
      }
      const reader = resp.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buf = "";
      const handleEvt = (evt) => {
        if (!evt || !evt.event) return;
        if (evt.event === "stage_start") {
          upsertStage(evt.stage, {
            label: evt.label || evt.stage,
            detail: evt.detail || "",
            summary: "",
            status: "running",
          });
          progressEl.hidden = false;
          progressEl.textContent = `▶ ${evt.label || evt.stage}${evt.detail ? " · " + evt.detail : ""}`;
        } else if (evt.event === "stage_end") {
          upsertStage(evt.stage, {
            label: evt.label || stageMap[evt.stage]?.label || evt.stage,
            status: evt.ok === false ? "error" : "done",
            summary: evt.summary || "",
          });
        } else if (evt.event === "skill_used") {
          const model = evt.model || "本地模型";
          modelEl.textContent = `模型：${model} · 流式 stream=true`;
          upsertStage("skill", {
            label: "@短剧编剧 Skill",
            detail: `${evt.mention || "@短剧编剧"} · ${evt.skill || ""} · ${model}`,
            status: "running",
          });
        } else if (evt.event === "token" && evt.text) {
          streamText += evt.text;
          textEl.textContent = streamText;
        } else if (evt.event === "progress") {
          progressEl.hidden = false;
          progressEl.textContent = `第 ${evt.current ?? "?"}/${evt.total ?? "?"} · ${evt.label || ""}${evt.detail ? " · " + evt.detail : ""}`;
          if (evt.stage) upsertStage(evt.stage, { ...(stageMap[evt.stage] || {}) , detail: evt.detail || stageMap[evt.stage]?.detail || "" });
        } else if (evt.event === "card_new" && evt.card) {
          paintCard(evt.card, { append: true });
          scrollBottom();
        } else if (evt.event === "card_patch" && evt.card_id) {
          const cur = cardStates[evt.card_id] || { id: evt.card_id, type: evt.card_type || "" };
          paintCard({ ...cur, ...(evt.patch || {}) });
          scrollBottom();
        } else if (evt.event === "warning") {
          const st = stageMap[evt.stage] || { stage: evt.stage, label: evt.stage, status: "running" };
          st.summary = `⚠ ${evt.message || "警告"}`;
          renderStages();
        } else if (evt.event === "error") {
          lastError = evt;
          if (evt.stage) {
            upsertStage(evt.stage, { status: "error", summary: evt.message || "解析失败" });
          }
          progressEl.hidden = false;
          progressEl.innerHTML = `<span class="is-err">✕ ${esc(evt.message || "解析失败")}</span>
            ${evt.retryable ? `<button type="button" class="ghost" data-ps-retry="${esc(evt.retry_stage || evt.stage || "read")}">重试该阶段</button>` : ""}`;
        } else if (evt.event === "confirm_card" && evt.proposal) {
          confirmProposal = evt.proposal;
        } else if (evt.event === "done") {
          if (evt.chat) finalChat = evt.chat;
          if (evt.proposal) confirmProposal = evt.proposal || confirmProposal;
        }
      };
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf("\n\n")) >= 0) {
          const raw = buf.slice(0, idx).trim();
          buf = buf.slice(idx + 2);
          if (!raw) continue;
          const lines = raw.split("\n").filter((ln) => ln.startsWith("data:"));
          for (const ln of lines) {
            try {
              handleEvt(JSON.parse(ln.replace(/^data:\s?/, "")));
            } catch (_) {}
          }
        }
      }
      // 处理重试按钮
      article.querySelectorAll("[data-ps-retry]").forEach((btn) => {
        btn.onclick = () => {
          wrap.remove();
          previewProjectProposal(fileList, imageList, { text: inputText, retry_stage: btn.dataset.psRetry || retryStage || "read" });
        };
      });
      if (lastError && !confirmProposal) {
        status(`解析失败：${lastError.message || "未知错误"}（可重试该阶段）`, "err");
        return null;
      }
      setBusy(false);
      if (finalChat) chat = finalChat;
      else chat = await api("/api/chat" + (chat?.id ? `?chat_id=${encodeURIComponent(chat.id)}` : ""));
      if (confirmProposal) {
        const finalWrap = document.createElement("div");
        finalWrap.className = "proposal-final-card";
        finalWrap.appendChild(makeProposalCardEl(confirmProposal));
        article.appendChild(finalWrap);
      }
      progressEl.hidden = false;
      progressEl.textContent = confirmProposal
        ? "✓ 解析完成：请在上方【项目创建确认卡】选择类型直接创建并跳转"
        : "✓ 解析完成";
      article.querySelectorAll("[data-ps-retry]").forEach((x) => x.remove());
      scrollBottom();
      const lastCard = article.querySelector(".proposal-final-card .proposal-card");
      if (lastCard) {
        try {
          lastCard.scrollIntoView({ block: "nearest", behavior: "smooth" });
        } catch (_) {}
      }
      status("解析完成：过程与分集/角色/风格卡已渐进出现，请在【项目创建确认卡】选择类型直接创建并跳转。", "ok");
      return { ok: true, proposal: confirmProposal, chat };
    } catch (err) {
      setBusy(false);
      lastError = { message: err.message || "解析失败", retry_stage: retryStage || "read", retryable: true };
      progressEl.hidden = false;
      progressEl.innerHTML = `<span class="is-err">✕ ${esc(err.message || "解析失败")}</span>
        <button type="button" class="ghost" data-ps-retry="${esc(retryStage || "read")}">重试该阶段</button>`;
      article.querySelectorAll("[data-ps-retry]").forEach((btn) => {
        btn.onclick = () => {
          wrap.remove();
          previewProjectProposal(fileList, imageList, { text: inputText, retry_stage: btn.dataset.psRetry || "read" });
        };
      });
      status(err.message || "解析失败", "err");
      return null;
    } finally {
      setBusy(false);
    }
  }

  async function importScriptFiles(fileList) {
    const files = await readFilesBase64(fileList);
    if (!files.length) return;
    // 新项目入口：先解析出【项目创建确认卡】，不直接建项目/不进书桌/不自动批量
    if (!(current?.id && inCardMode)) {
      await previewProjectProposal(files, []);
      return;
    }
    // 已在卡片模式打开现有项目：追加导入到该项目（仍走保真解析 + 卡片确认）
    status("正在导入剧本（保真解析，不重写不压缩）…");
    setBusy(true);
    try {
      const payload = await api(`/api/novels/${current.id}/cards/import-files`, {
        method: "POST",
        body: JSON.stringify({ files, params: { project_type: "short_drama" } }),
      });
      const nid = payload.novel_id || current?.id;
      if (!nid) throw new Error("导入后没有返回项目 ID");
      await refreshBooks();
      current = await api("/api/novels/" + nid);
      cardExpandedEp = null;
      cardState = payload;
      await openCardMode({ syncHash: true, novelId: nid });
      status(
        "剧本已导入：原文保真保留；已生成全局导演风格卡 / 澄清确认卡 / 分集主卡 / 角色阶段卡。请先确认风格卡与澄清选项，再确认分集卡，之后才可集解析、逐场剧本与切片。",
        "ok"
      );
    } catch (err) {
      status(err.message || "导入失败", "err");
    } finally {
      setBusy(false);
    }
  }

  function renderCardChat() {
    const log = $("card-chat-log");
    if (!log) return;
    const messages = chat?.messages || [];
    const frag = document.createDocumentFragment();
    messages.forEach((m, i) => frag.appendChild(makeChatMsgEl(m, i)));
    if (!messages.length) {
      const hint = document.createElement("p");
      hint.className = "muted";
      hint.textContent = "这里与纯聊天共用同一会话；右侧卡片与聊天/书桌/视频工作台共用同一 project.json 数据。";
      log.replaceChildren(hint);
      return;
    }
    log.replaceChildren(frag);
    log.scrollTop = log.scrollHeight;
  }

  function cmField(label, inner) {
    return `<div class="cm-field"><span class="cm-label">${esc(label)}</span>${inner}</div>`;
  }

  function renderImportCard(c) {
    const files = (c.files || [])
      .map(
        (f) =>
          `<span class="cm-badge">${esc(f.filename)} · ${esc(f.ext)} · ${esc(f.chars)}字 · ${esc(f.bytes)}B</span>`
      )
      .join("");
    const st = c.stats || {};
    const val = c.parse_validation || {};
    const errs = c.validation_errors || val.errors || [];
    const parseOk = c.parse_ok !== false && !(val && val.ok === false);
    return `<article class="cm-card cm-card--import" data-card-id="import">
      <div class="cm-card-head">
        <h3>📄 文件 / 剧本导入卡</h3>
        <span class="cm-badge is-ok">原文保真 · 未压缩 · 未改写</span>
        ${parseOk ? `<span class="cm-badge is-ok">解析完整校验通过</span>` : `<span class="cm-badge is-warn">⛔ 解析不完整：禁止进入下游</span>`}
        <span class="spacer"></span>
        <span class="cm-badge">${esc(st.episode_count ?? 0)} 集 · ${esc(st.scene_count ?? 0)} 场 · ${esc(st.non_empty_lines ?? 0)} 行</span>
      </div>
      <div class="cm-card-sub">${esc(c.title || "")} · ${esc(String(c.imported_at || "").replace("T", " ").slice(0, 19))}</div>
      <div class="cm-chips">${files}</div>
      ${(c.compliance_tags || []).length ? `<div class="cm-chips">${(c.compliance_tags || []).map((x) => `<span class="cm-badge">${esc(x)}</span>`).join("")}</div>` : ""}
      ${
        errs.length
          ? `<div class="cm-note" style="color:#b42318;font-weight:600">标红项（${errs.length}）：<br/>${errs
              .slice(0, 12)
              .map((e) => `· ${esc(typeof e === "object" ? e.message || JSON.stringify(e) : e)}`)
              .join("<br/>")}</div>`
          : `<div class="cm-note">${esc(c.note || "原文原样落盘；先出结构化底稿等人工确认，不自动创建成功、不自动跑批量。")}</div>`
      }
    </article>`;
  }

  function collectStyleFromCard(card) {
    const root = document.querySelector('[data-card-id="style"]');
    const sb = JSON.parse(JSON.stringify(card?.style_bible || cardState?.style_bible || {}));
    if (!root) return sb;
    const activeTags = Array.from(root.querySelectorAll("[data-style-tag].is-on")).map((x) => x.dataset.styleTag);
    const customTags = splitCardList(root.querySelector('[data-style-custom]')?.value || "");
    sb.style_tags = Array.from(new Set([...activeTags, ...customTags]));
    sb.custom_tags = customTags;
    sb.reference_vibe = root.querySelector('[data-style-vibe]')?.value || "";
    sb.performance_guide = splitCardList(root.querySelector('[data-style-guide]')?.value || "");
    sb.camera_language = root.querySelector('[data-style-camera]')?.value || "";
    const ac = { ...(sb.art_color || {}) };
    ["summary", "rural", "classroom", "factory", "rental_room", "city"].forEach((k) => {
      const el = root.querySelector(`[data-style-art="${k}"]`);
      if (el) ac[k] = el.value || "";
    });
    sb.art_color = ac;
    const sn = { ...(sb.sound_narration || {}) };
    ["narration", "bgm", "ambient"].forEach((k) => {
      const el = root.querySelector(`[data-style-sound="${k}"]`);
      if (el) sn[k] = el.value || "";
    });
    sb.sound_narration = sn;
    return sb;
  }

  function renderStyleCard(c) {
    const sb = c.style_bible || cardState?.style_bible || {};
    const allTags = Array.from(
      new Set([
        "草根荒诞悲喜剧",
        "年代写实",
        "温情克制",
        "爽剧快节奏",
        "小人物成长",
        "生活流",
        "冷幽默",
        "怀旧质感",
        ...(sb.style_tags || []),
      ])
    );
    const tagsHtml = allTags
      .map(
        (t) =>
          `<button type="button" class="cm-chip ${(sb.style_tags || []).includes(t) ? "is-on" : ""}" data-style-tag="${esc(
            t
          )}" aria-pressed="${(sb.style_tags || []).includes(t) ? "true" : "false"}">${esc(t)}</button>`
      )
      .join("");
    const art = sb.art_color || {};
    const sn = sb.sound_narration || {};
    const reds = (sb.red_lines || []).map((r) => `<span class="cm-chip is-red">🚫 ${esc(r)}</span>`).join("");
    const ex = sb.exec || {};
    const exText = JSON.stringify(
      {
        flux: ex.flux || "",
        h3: ex.h3 || "",
        negative: ex.negative || "",
        voice: ex.voice || {},
        bgm: ex.bgm || {},
        ambient: ex.ambient || {},
        edit: ex.edit || {},
      },
      null,
      2
    );
    const statusBadge = sb.frozen
      ? `<span class="cm-badge is-ok">已确认冻结</span>`
      : sb.confirmed
      ? `<span class="cm-badge is-ok">已确认</span>`
      : `<span class="cm-badge is-warn">待确认（下游闸门锁定）</span>`;
    const leak = c.director_name_leak
      ? `<div class="cm-error">⚠ 检测到可执行字段里残留导演/电影名，请保存或重新确认以自动擦除。</div>`
      : "";
    return `<article class="cm-card ${sb.frozen ? "is-frozen" : "is-blocked"}" data-card-id="style">
      <div class="cm-card-head">
        <h3>🎬 全局导演风格卡（项目级 style_bible）</h3>
        ${statusBadge}
        <span class="spacer"></span>
        <span class="cm-badge">下游：集解析 / 逐场 / Flux / H3 / CosyVoice2 / BGM / 剪辑 全部继承</span>
      </div>
      <div class="cm-note">${esc(c.note || "")} <strong>参考气质仅内部理解，不进入生图/视频/语音 prompt。</strong></div>
      ${leak}
      <div class="cm-grid">
        <div class="cm-field" style="grid-column:1/-1">
          <span class="cm-label">1. 风格标签（可多选/自定义）</span>
          <div class="cm-chips" data-style-tags>${tagsHtml}</div>
          <input data-style-custom type="text" placeholder="自定义标签，逗号分隔" value="${esc((sb.custom_tags || []).join("，"))}" />
        </div>
        ${cmField(
          "2. 参考气质（仅内部理解，不进 prompt）",
          `<textarea data-style-vibe rows="2">${esc(sb.reference_vibe || "")}</textarea>`
        )}
        ${cmField(
          "3. 表演指导（顿号/逗号分隔）",
          `<textarea data-style-guide rows="2">${esc((sb.performance_guide || []).join("、"))}</textarea>`
        )}
        <div class="cm-field" style="grid-column:1/-1">
          <span class="cm-label">4. 镜头语言</span>
          <textarea data-style-camera rows="2">${esc(sb.camera_language || "")}</textarea>
        </div>
        <div class="cm-field" style="grid-column:1/-1">
          <span class="cm-label">5. 美术色彩</span>
          <textarea data-style-art="summary" rows="2">${esc(art.summary || "")}</textarea>
        </div>
        ${cmField("乡村/年代", `<input data-style-art="rural" value="${esc(art.rural || "")}" />`)}
        ${cmField("教室", `<input data-style-art="classroom" value="${esc(art.classroom || "")}" />`)}
        ${cmField("工厂", `<input data-style-art="factory" value="${esc(art.factory || "")}" />`)}
        ${cmField("出租屋", `<input data-style-art="rental_room" value="${esc(art.rental_room || "")}" />`)}
        ${cmField("城市", `<input data-style-art="city" value="${esc(art.city || "")}" />`)}
        <div class="cm-field" style="grid-column:1/-1">
          <span class="cm-label">6. 声音旁白</span>
          <textarea data-style-sound="narration" rows="2">${esc(sn.narration || "")}</textarea>
        </div>
        ${cmField("BGM（人声 ducking）", `<textarea data-style-sound="bgm" rows="2">${esc(sn.bgm || "")}</textarea>`)}
        ${cmField("环境音", `<textarea data-style-sound="ambient" rows="2">${esc(sn.ambient || "")}</textarea>`)}
        <div class="cm-field" style="grid-column:1/-1">
          <span class="cm-label">7. 红线（不可被分集微调覆盖）</span>
          <div class="cm-chips">${reds}</div>
        </div>
      </div>
      <details>
        <summary class="cm-card-sub">已翻译为可执行字段（Flux / H3 / CosyVoice2 / BGM / 剪辑；不含导演名）</summary>
        <pre class="cm-readonly">${esc(exText)}</pre>
      </details>
      <div class="cm-actions">
        <button type="button" class="primary" data-style-confirm>${sb.confirmed ? "重新确认并冻结风格" : "确认并冻结导演风格"}</button>
        <button type="button" class="ghost" data-style-save>保存调整</button>
        ${sb.frozen ? `<button type="button" class="ghost" data-style-unfreeze>解冻以修改</button>` : ""}
        <span class="cm-note">确认后未冻结的分集卡可微调语气/节奏/镜头/色彩/声音；全局标签与红线锁定。</span>
      </div>
    </article>`;
  }

  function renderClarificationCard(c) {
    const tabs = c.tabs || [];
    const rows = tabs
      .map((t) => {
        const cur = cardClarDraft[t.id] ?? t.value ?? "";
        const opts = (t.options || [])
          .map(
            (o) =>
              `<button type="button" class="cm-chip ${String(o.id) === String(cur) ? "is-on" : ""}" data-clar-tab="${esc(
                t.id
              )}" data-clar-value="${esc(o.id)}">${esc(o.label)}</button>`
          )
          .join("");
        return `<div class="cm-field" style="grid-column:1/-1">
          <span class="cm-label">${esc(t.label || t.id)}${t.required ? "（必选）" : ""} · ${esc(t.question || "")}</span>
          <div class="cm-chips">${opts}</div>
        </div>`;
      })
      .join("");
    return `<article class="cm-card ${c.confirmed ? "is-frozen" : "is-blocked"}" data-card-id="clarification">
      <div class="cm-card-head">
        <h3>❓ 澄清确认卡（后端硬闸门）</h3>
        ${c.confirmed ? `<span class="cm-badge is-ok">已确认</span>` : `<span class="cm-badge is-warn">未确认：禁止集解析/逐场/切片/生图</span>`}
        <span class="spacer"></span>
        <span class="cm-badge">年龄段拆分 · 每集时长 · 画幅 · 旁白音色</span>
      </div>
      <div class="cm-grid">${rows}</div>
      <div class="cm-actions">
        <button type="button" class="primary" data-clar-confirm>确认澄清选项 → 解锁下游闸门</button>
        <span class="cm-note">${esc(c.note || "")}</span>
      </div>
    </article>`;
  }

  function renderEpisodeCard(c) {
    const ep = Number(c.episode);
    const frozen = !!c.frozen;
    const dis = frozen ? " disabled" : "";
    const sb = cardState?.style_bible || {};
    const styleOk = !!sb.confirmed;
    const expanded = Number(cardExpandedEp) === ep;
    const ov = c.episode_style || {};
    const badges = [
      frozen
        ? `<span class="cm-badge is-ok">已确认冻结</span>`
        : c.confirmed
        ? `<span class="cm-badge is-ok">已确认</span>`
        : `<span class="cm-badge is-warn">待确认</span>`,
      c.stale ? `<span class="cm-badge is-warn">下游 stale 待重算</span>` : "",
      `<span class="cm-badge">${esc(c.scenes_count ?? (c.scenes || []).length)} 场</span>`,
      `<span class="cm-badge">${esc(c.duration ?? c.target_sec ?? 0)}s</span>`,
      c.validation && c.validation.ok === false
        ? `<span class="cm-badge is-warn">⛔ 本集校验标红：${esc((c.validation.errors || []).length)} 项</span>`
        : "",
      `<span class="cm-badge of-characters">角色：${esc((c.characters || []).join("、") || "—")}</span>`,
    ].join("");

    let scenesHtml = "";
    if (!expanded || c.lazy_scenes) {
      scenesHtml = `<div class="cm-note">${expanded ? "正在加载场次…" : "折叠中：点「展开场次」懒加载本集场次卡（场次、画面、动作、旁白、短句可编辑/排序/增删）。"}</div>`;
    } else if (!(c.scenes || []).length) {
      scenesHtml = `<div class="cm-note">本集还没有场次，可在下方「新增场次」或导入完整剧本。</div>`;
    } else {
      scenesHtml = (c.scenes || [])
        .map((sc) => {
          const dlgList = sc.dialogue || sc.dialogues || [];
          const voList = sc.voiceover || [];
          const dlgText = dlgList
            .map((d) => (typeof d === "string" ? d : d.speaker ? `${d.speaker}：${d.text || ""}` : d.text || ""))
            .join("\n");
          const voText = voList.length
            ? voList.map((d) => (typeof d === "string" ? d : d.text || "")).filter(Boolean).join("\n")
            : (sc.narration || []).join("\n");
          const actList = sc.actions || sc.action || [];
          const visText = Array.isArray(sc.visual) ? sc.visual.join("\n") : sc.visual || "";
          return `<details class="cm-scene-card" data-scene-card data-scene-no="${esc(sc.scene_no)}">
            <summary>
              <span>场 ${esc(sc.scene_no)} · ${esc(sc.scene_title || sc.title || "场景")}</span>
              <span class="cm-badge">${esc(sc.location || "未定地点")}</span>
              <span class="cm-badge">${esc(sc.time || sc.time_of_day || "时段未定")}</span>
              ${sc.emotion ? `<span class="cm-badge">${esc(sc.emotion)}</span>` : ""}
              <span class="cm-badge">旁白 ${esc(voText ? voText.split("\n").length : 0)} · 对白 ${esc(dlgList.length)} · 道具 ${esc((sc.props || []).length)}</span>
              <span class="spacer" style="flex:1"></span>
              <button type="button" class="ghost" data-scene-up ${dis} title="上移">↑</button>
              <button type="button" class="ghost" data-scene-down ${dis} title="下移">↓</button>
              <button type="button" class="ghost" data-scene-del ${dis} title="删除本场">删除</button>
            </summary>
            <div class="cm-scene-body">
              <div class="cm-grid">
                ${cmField("场名 scene_title", `<input data-scene-field="scene_title" value="${esc(sc.scene_title || sc.title || "")}"${dis} />`)}
                ${cmField("地点 location", `<input data-scene-field="location" value="${esc(sc.location || "")}"${dis} />`)}
                ${cmField("时段 time", `<input data-scene-field="time" value="${esc(sc.time || sc.time_of_day || "")}"${dis} />`)}
                ${cmField("情绪", `<input data-scene-field="emotion" value="${esc(sc.emotion || "")}"${dis} />`)}
              </div>
              <div class="cm-field">
                <span class="cm-label">画面 visual（原文画面描述，不压缩）</span>
                <textarea data-scene-field="visual" rows="3"${dis}>${esc(visText)}</textarea>
              </div>
              <div class="cm-field">
                <span class="cm-label">动作 actions（每行一条，逐行保真）</span>
                <textarea data-scene-field="actions" rows="3"${dis}>${esc(actList.join("\n"))}</textarea>
              </div>
              <div class="cm-field">
                <span class="cm-label">旁白 voiceover（每行一条 → offscreen_voiceover / needs_lipsync=false / 统一成年陈默 voice_id）</span>
                <textarea data-scene-field="voiceover" rows="2"${dis}>${esc(voText)}</textarea>
              </div>
              <div class="cm-field">
                <span class="cm-label">同屏短句 dialogue（每行「角色：台词」→ onscreen_dialogue / needs_lipsync=true / 钉扎 fitted.wav）</span>
                <textarea data-scene-field="dialogue" rows="3"${dis}>${esc(dlgText)}</textarea>
              </div>
              <div class="cm-grid">
                ${cmField("道具 props（每行/逗号分隔）", `<input data-scene-field="props" value="${esc((sc.props || []).join("、"))}"${dis} />`)}
                ${cmField("连续性 continuity", `<input data-scene-field="continuity" value="${esc((sc.continuity || []).join("；"))}"${dis} />`)}
                ${cmField("合规边界 compliance_notes", `<input data-scene-field="compliance_notes" value="${esc((sc.compliance_notes || sc.compliance || []).join("；"))}"${dis} />`)}
              </div>
              ${
                (sc.raw_lines || []).length
                  ? `<details><summary class="cm-card-sub">原文保真行（${esc((sc.raw_lines || []).length)} 行）</summary><pre class="cm-raw-lines">${esc(
                      (sc.raw_lines || []).join("\n")
                    )}</pre></details>`
                  : ""
              }
              <div class="cm-actions">
                <button type="button" class="primary" data-scene-save ${dis}>保存本场修改</button>
                <span class="cm-note">保存后写回同一 project.json / novel.json；逐场剧本页同步显示，下游切片与首帧标 stale。</span>
              </div>
            </div>
          </details>`;
        })
        .join("");
    }

    const styleFields = `
      <div class="cm-field" style="grid-column:1/-1;margin-top:4px">
        <span class="cm-label">本集风格微调卡（继承全局风格卡与红线，只允许改语气/节奏/镜头/色彩/声音）</span>
      </div>
      ${cmField("语气微调 tone_tweak", `<input data-ep-style="tone_tweak" value="${esc(ov.tone_tweak || "")}" placeholder="如：更轻快 / 更克制沉重"${styleOk ? "" : " disabled"} />`)}
      ${cmField("节奏微调 pace_tweak", `<input data-ep-style="pace_tweak" value="${esc(ov.pace_tweak || "")}" placeholder="如：开场更快 / 停顿更长"${styleOk ? "" : " disabled"} />`)}
      ${cmField("镜头微调 camera_tweak", `<input data-ep-style="camera_tweak" value="${esc(ov.camera_tweak || "")}"${styleOk ? "" : " disabled"} />`)}
      ${cmField("色彩微调 color_tweak", `<input data-ep-style="color_tweak" value="${esc(ov.color_tweak || "")}" placeholder="英文视觉词，如 summer golden light"${styleOk ? "" : " disabled"} />`)}
      ${cmField("声音微调 sound_tweak", `<input data-ep-style="sound_tweak" value="${esc(ov.sound_tweak || "")}"${styleOk ? "" : " disabled"} />`)}
      <div class="cm-field" style="grid-column:1/-1">
        <div class="cm-actions">
          <button type="button" class="ghost" data-ep-style-save data-ep="${ep}"${styleOk ? "" : " disabled"}>保存本集微调</button>
          <span class="cm-note">${
            styleOk
              ? `全局锁定：${esc((sb.style_tags || []).join(" / "))} · 红线 ${esc((sb.red_lines || []).length)} 条不可改`
              : "请先确认并冻结全局导演风格卡，才能保存/派生分集微调。"
          }</span>
        </div>
      </div>`;

    return `<article class="cm-card ${frozen ? "is-frozen" : ""}" data-card-id="ep_${ep}" data-ep-card="${ep}">
      <div class="cm-card-head">
        <h3>📚 第 ${ep} 集主卡 · ${esc(c.title || "")}</h3>
        ${badges}
        <span class="spacer"></span>
        <button type="button" class="ghost" data-ep-toggle data-ep="${ep}">${expanded ? "收起场次" : "展开场次"}</button>
      </div>
      <div class="cm-grid">
        ${cmField("标题 title", `<input data-ep-field="title" value="${esc(c.title || "")}"${dis} />`)}
        ${cmField("时长 duration(秒)", `<input type="number" min="2" max="600" data-ep-field="duration" value="${esc(c.duration ?? c.target_sec ?? 0)}"${dis} />`)}
        ${cmField("情绪基调", `<input data-ep-field="emotion" value="${esc(c.emotion || "")}"${dis} />`)}
        ${cmField("钩子 hook", `<input data-ep-field="hook" value="${esc(c.hook || "")}"${dis} />`)}
        <div class="cm-field" style="grid-column:1/-1">
          <span class="cm-label">本集核心 core（保留原文核心，不压成摘要）</span>
          <textarea data-ep-field="core" rows="2"${dis}>${esc(c.core || c.core_conflict || "")}</textarea>
        </div>
        <div class="cm-field" style="grid-column:1/-1">
          <span class="cm-label">本集概要 summary（仅作索引；逐场以 scenes 为准）</span>
          <textarea data-ep-field="summary" rows="2"${dis}>${esc(c.summary || "")}</textarea>
        </div>
      </div>
      ${
        c.validation && c.validation.ok === false
          ? `<div class="cm-note" style="color:#b42318;font-weight:600">⛔ 第 ${ep} 集解析标红：${(c.validation.errors || [])
              .map((x) => esc(typeof x === "object" ? x.message || JSON.stringify(x) : x))
              .join("；")}</div>`
          : ""
      }
      <div class="cm-ep-summary">
        <span><strong>道具：</strong>${esc((c.props || []).join("、") || "—")}</span>
        <span><strong>动作：</strong>${esc((c.core_actions || []).slice(0, 3).join(" / ") || "—")}</span>
      </div>
      <div class="cm-grid">${styleFields}</div>
      <div class="cm-actions">
        <button type="button" class="ghost" data-ep-save data-ep="${ep}"${dis}>保存本集修改</button>
        ${
          frozen
            ? `<button type="button" class="ghost" data-ep-unfreeze data-ep="${ep}">解冻修改</button>`
            : `<button type="button" class="primary" data-ep-confirm data-ep="${ep}">确认并冻结第 ${ep} 集</button>`
        }
        ${frozen ? "" : `<button type="button" class="ghost" data-ep-delete data-ep="${ep}">删除本集</button>`}
        <span class="cm-note">确认冻结后写回 project.json / novel.json；未冻结的分集卡才可编辑排序。</span>
      </div>
      <div class="cm-scenes">${scenesHtml}</div>
      ${
        expanded && !frozen
          ? `<details class="cm-scene-card" data-add-scene-box="${ep}">
              <summary>＋ 新增场次</summary>
              <div class="cm-scene-body">
                <div class="cm-grid">
                  ${cmField("场名", `<input data-new-scene="title" placeholder="如：村口浅滩" />`)}
                  ${cmField("地点", `<input data-new-scene="location" placeholder="如：村口浅滩" />`)}
                  ${cmField("时段", `<input data-new-scene="time_of_day" placeholder="日 / 夜 / 傍晚" />`)}
                  ${cmField("情绪", `<input data-new-scene="emotion" placeholder="如：荒诞自嘲" />`)}
                </div>
                <div class="cm-field">
                  <span class="cm-label">画面 / 动作（每行一条）</span>
                  <textarea data-new-scene="action" rows="2"></textarea>
                </div>
                <div class="cm-actions">
                  <button type="button" class="ghost" data-scene-add data-ep="${ep}">新增到第 ${ep} 集</button>
                </div>
              </div>
            </details>`
          : ""
      }
    </article>`;
  }

  function renderCharacterCard(c) {
    const nid = current?.id;
    const imgs = (c.ref_images || [])
      .map(
        (rel) =>
          `<div><img class="cm-thumb" src="${esc(assetUrl(nid, rel))}" alt="${esc(c.stage_label || c.name || "")}" onerror="this.hidden=true" /><div class="cm-thumb-path">${esc(rel)}</div></div>`
      )
      .join("");
    const vers = (c.image_versions || []).length;
    return `<article class="cm-card" data-card-id="char_${esc(c.stage_key || c.name || "")}">
      <div class="cm-card-head">
        <h3>🧑 ${esc(c.stage_label || c.name || "角色")}</h3>
        ${c.stage ? `<span class="cm-badge is-warn">${esc(c.stage)}</span>` : ""}
        ${c.role ? `<span class="cm-badge">${esc(c.role)}</span>` : ""}
        ${c.locked ? `<span class="cm-badge is-ok">已锁定参考图</span>` : `<span class="cm-badge">待上传参考图</span>`}
        <span class="spacer"></span>
        ${vers ? `<span class="cm-badge">${esc(vers)} 个图片版本</span>` : ""}
      </div>
      <div class="cm-ep-summary">
        <span><strong>face_id：</strong><code>${esc(c.face_id || "—")}</code></span>
        <span><strong>voice_id：</strong><code>${esc(c.voice_id || "—")}</code></span>
        ${c.narration_voice_id ? `<span><strong>旁白统一声线：</strong><code>${esc(c.narration_voice_id)}</code></span>` : ""}
        ${c.age_range ? `<span><strong>年龄：</strong>${esc(c.age_range)}</span>` : ""}
      </div>
      <div class="cm-note"><strong>服装：</strong>${esc(c.clothing || "—")}</div>
      <div class="cm-thumb-row">${imgs || `<span class="cm-note">暂无参考图</span>`}</div>
      <div class="cm-actions">
        <label class="ghost file-btn">🖼 上传/更换参考图（带版本+Diff）
          <input class="cm-img-input" type="file" accept="image/*" multiple hidden data-img-kind="character" data-img-name="${esc(c.stage_label || c.name || "")}" />
        </label>
        <span class="cm-note">旧图不自动覆盖；上传后在上方黄色 Diff 区确认采用/丢弃。</span>
      </div>
    </article>`;
  }

  function renderSceneCard(c) {
    const nid = current?.id;
    if (c.kind === "props_era") {
      return `<article class="cm-card" data-card-id="props_era">
        <div class="cm-card-head">
          <h3>🗓 道具 / 年代 / 画风参考卡</h3>
          <span class="cm-badge">${esc(c.era || "")}</span>
          <span class="spacer"></span>
          <span class="cm-badge">${esc((c.ref_images || []).length)} 张参考图</span>
        </div>
        <div class="cm-note"><strong>道具：</strong>${esc((c.props || []).join("、") || "—")}</div>
        <div class="cm-note"><strong>合规边界：</strong>${esc((c.compliance_rules || []).join("；") || "—")}</div>
        <div class="cm-note"><strong>美术色彩：</strong>${esc((c.art_color || {}).summary || "")}</div>
        <div class="cm-thumb-row">${(c.ref_images || [])
          .map(
            (rel) =>
              `<div><img class="cm-thumb" src="${esc(assetUrl(nid, rel))}" alt="" onerror="this.hidden=true" /><div class="cm-thumb-path">${esc(rel)}</div></div>`
          )
          .join("")}</div>
        <div class="cm-actions">
          <label class="ghost file-btn">🖼 上传年代/画风参考图
            <input class="cm-img-input" type="file" accept="image/*" multiple hidden data-img-kind="style" data-img-name="global" />
          </label>
        </div>
      </article>`;
    }
    const imgs = (c.ref_images || [])
      .map(
        (rel) =>
          `<div><img class="cm-thumb" src="${esc(assetUrl(nid, rel))}" alt="${esc(c.name || "")}" onerror="this.hidden=true" /><div class="cm-thumb-path">${esc(rel)}</div></div>`
      )
      .join("");
    return `<article class="cm-card" data-card-id="scene_${esc(c.scene_id || c.name || "")}">
      <div class="cm-card-head">
        <h3>🏞 ${esc(c.name || "场景")}</h3>
        <span class="cm-badge">scene_id：${esc(c.scene_id || "—")}</span>
        ${c.time_of_day ? `<span class="cm-badge">${esc(c.time_of_day)}</span>` : ""}
        <span class="spacer"></span>
        <span class="cm-badge">${esc((c.image_versions || []).length)} 个图片版本</span>
      </div>
      <div class="cm-note"><strong>画面：</strong>${esc(c.visual || "—")}</div>
      <div class="cm-note"><strong>光线：</strong>${esc(c.lighting || "—")}${c.note ? ` · ${esc(c.note)}` : ""}</div>
      <div class="cm-thumb-row">${imgs || `<span class="cm-note">暂无参考图</span>`}</div>
      <div class="cm-actions">
        <label class="ghost file-btn">🖼 上传/更换场景图（带版本+Diff）
          <input class="cm-img-input" type="file" accept="image/*" multiple hidden data-img-kind="scene" data-img-name="${esc(c.name || "")}" />
        </label>
        <span class="cm-note">本地场景资产可先在「视频工作台」生成；上传图需 Diff 确认后才写入 scene 卡。</span>
      </div>
    </article>`;
  }

  function renderDialogueSection(cards) {
    const list = cards.filter((c) => c.type === "dialogue_card");
    if (!list.length) return "";
    const filters = [
      ["all", "全部"],
      ["offscreen_voiceover", "旁白·画外（嘴不动）"],
      ["onscreen_dialogue", "同屏对白（需口型）"],
      ["action_no_dialogue", "纯动作/空镜"],
    ];
    const counts = { all: list.length, offscreen_voiceover: 0, onscreen_dialogue: 0, action_no_dialogue: 0 };
    list.forEach((d) => {
      counts[d.dialogue_mode || "action_no_dialogue"] = (counts[d.dialogue_mode || "action_no_dialogue"] || 0) + 1;
    });
    const filterHtml = filters
      .map(
        ([k, label]) =>
          `<button type="button" class="cm-chip ${cardDialogueFilter === k ? "is-on" : ""}" data-dlg-filter="${k}">${esc(label)} ${esc(counts[k] || 0)}</button>`
      )
      .join("");
    const shown = list.filter((d) => cardDialogueFilter === "all" || (d.dialogue_mode || "action_no_dialogue") === cardDialogueFilter);
    const byEp = {};
    shown.forEach((d) => {
      const ep = Number(d.episode || 0);
      (byEp[ep] = byEp[ep] || []).push(d);
    });
    const groups = Object.keys(byEp)
      .sort((a, b) => Number(a) - Number(b))
      .map((ep) => {
        const rows = byEp[ep]
          .map((d) => {
            const mode = d.dialogue_mode || "action_no_dialogue";
            const badge =
              mode === "offscreen_voiceover"
                ? `<span class="cm-badge is-kind-vo">旁白·画外 offscreen_voiceover</span>`
                : mode === "onscreen_dialogue"
                ? `<span class="cm-badge is-kind-on">同屏对白 onscreen_dialogue</span>`
                : `<span class="cm-badge is-kind-act">纯动作/空镜 action_no_dialogue</span>`;
            const lip = d.needs_lipsync
              ? `<span class="cm-badge is-kind-on">needs_lipsync=true · pin=true</span>`
              : `<span class="cm-badge is-kind-vo">needs_lipsync=false · pin=false · 嘴闭合</span>`;
            const txt =
              mode === "action_no_dialogue"
                ? esc(d.action || "（动作镜头，无台词）")
                : esc(d.text || "");
            return `<div class="cm-dialogue-row">
              <div class="cm-card-head" style="gap:6px">${badge}${lip}
                <span class="spacer"></span>
                <span class="cm-badge">场 ${esc(d.scene_no ?? "—")}</span>
                ${d.speaker ? `<span class="cm-badge">说话人：${esc(d.speaker)}</span>` : ""}
                ${d.voice_id ? `<span class="cm-badge">voice_id：${esc(d.voice_id)}</span>` : ""}
              </div>
              <div class="cm-dlg-text">${txt}</div>
              <div class="cm-dlg-policy">H3 音频策略：${esc(d.h3_audio_policy || d.audio_policy || "")}</div>
            </div>`;
          })
          .join("");
        return `<div><div class="cm-card-sub" style="margin:6px 0 4px"><strong>第 ${esc(ep)} 集</strong> · ${esc(
          byEp[ep].length
        )} 张旁白/对白卡</div>${rows}</div>`;
      })
      .join("");
    return `<article class="cm-card" data-card-id="dialogue">
      <div class="cm-card-head">
        <h3>🎙 旁白 / 对白卡</h3>
        <span class="cm-badge">旁白→等长静音参考+闭口约束</span>
        <span class="cm-badge is-kind-on">同屏对白→fitted.wav 钉扎</span>
        <span class="spacer"></span>
        <span class="cm-badge">共 ${esc(list.length)} 张</span>
      </div>
      <div class="cm-chips">${filterHtml}</div>
      <div class="cm-dialogue-scroll">${groups || `<div class="cm-note">当前筛选下没有卡片</div>`}</div>
    </article>`;
  }

  function renderAudienceCard(c) {
    const pending = c.pending || {};
    const versions = Array.isArray(c.versions) ? c.versions : [];
    const verOpts = versions
      .map((v) => {
        const id = v.id || v.version_id || v.version || "";
        return `<option value="${esc(id)}">${esc(id || "版本")} ${esc(v.label || v.summary || "")}</option>`;
      })
      .join("");
    const poison = (c.poison_points || [])
      .map((p) => `<li>${esc(typeof p === "string" ? p : p.text || p.point || JSON.stringify(p))}</li>`)
      .join("");
    const sweet = (c.sweet_points || [])
      .map((p) => `<li>${esc(typeof p === "string" ? p : p.text || p.point || JSON.stringify(p))}</li>`)
      .join("");
    return `<article class="cm-card" data-card-id="audience">
      <div class="cm-card-head">
        <h3>👥 200 观众 / 改写建议卡</h3>
        ${c.total_score != null || c.score != null ? `<span class="cm-badge is-ok">总分 ${esc(c.total_score ?? c.score)}</span>` : `<span class="cm-badge">尚未跑观众审查</span>`}
        <span class="cm-badge">版本 ${esc(c.active_version || "v1")} · ${esc(versions.length)} 个历史版本</span>
        <span class="spacer"></span>
        <span class="cm-badge">文本旁路 · 不占 H3/Flux 显存</span>
      </div>
      ${poison ? `<div class="cm-note"><strong>毒点：</strong><ul class="aud-list aud-poison">${poison}</ul></div>` : ""}
      ${sweet ? `<div class="cm-note"><strong>爽点：</strong><ul class="aud-list aud-highlight">${sweet}</ul></div>` : ""}
      ${
        pending.proposal_id
          ? `<div class="cm-readonly">待确认改写建议：${esc(pending.summary || "")}
Diff 变更数：${esc(pending.change_count ?? "—")}（采用后生成新版本，不覆盖原稿；下游切片/首帧标 stale）</div>`
          : `<div class="cm-note">${esc(c.note || "")}</div>`
      }
      <div class="cm-actions">
        ${pending.proposal_id ? `<button type="button" class="primary" data-aud-adopt="${esc(pending.proposal_id)}">采用改写（生成新版本，下游标 stale）</button>` : ""}
        ${
          versions.length
            ? `<select data-aud-version style="width:auto;min-width:140px">${verOpts}</select><button type="button" class="ghost" data-aud-rollback>回滚到所选版本</button>`
            : ""
        }
        <button type="button" class="ghost" data-aud-recheck>抽样复检</button>
        <span class="cm-note">${esc(c.note || "")}</span>
      </div>
    </article>`;
  }

  function renderQueueCard(c) {
    const items = (c.items || [])
      .slice(0, 12)
      .map(
        (it) =>
          `<span class="cm-badge">${esc(it.state || "")} · E${esc(it.ep ?? "?")} · ${esc(it.clip || "")} · ${esc(it.step || "")}</span>`
      )
      .join("");
    return `<article class="cm-card" data-card-id="queue">
      <div class="cm-card-head">
        <h3>🧾 任务队列卡</h3>
        <span class="cm-badge">${esc(c.status || "idle")}</span>
        <span class="cm-badge">进度 ${esc(c.done ?? 0)}/${esc(c.total ?? 0)}</span>
        ${c.running ? `<span class="cm-badge is-warn">运行中</span>` : `<span class="cm-badge">未在跑批量</span>`}
        <span class="spacer"></span>
        <span class="cm-badge">auto_batch=${c.auto_batch ? "true" : "false"}</span>
      </div>
      <div class="cm-note">${esc(c.note || "")}</div>
      <div class="cm-chips">${items || `<span class="cm-note">队列为空（不会自动批量生成）</span>`}</div>
    </article>`;
  }

  function renderCardDeck() {
    const deck = $("card-deck");
    if (!deck) return;
    if (!current?.id || !cardState) {
      deck.innerHTML = `<article class="cm-card">
        <div class="cm-card-head"><h3>📄 上传剧本开始「对话开书」</h3><span class="cm-badge">保真导入</span></div>
        <div class="cm-note">支持 <strong>txt / md / docx / pdf / json</strong>。导入后：原文一字不改落盘 → 自动生成「全局导演风格卡 + 澄清确认卡 + 4 集主卡 + 角色阶段卡」→ 人工确认后才进入集解析、逐场剧本、切片对白、Flux/H3 生成。<br/>不会自动创建成功、不会直接跑批量，也不会把长剧压缩成番茄短篇。</div>
        <div class="cm-actions">
          <label class="ghost file-btn">📄 选择剧本文件导入
            <input id="card-landing-file" type="file" accept=".txt,.md,.docx,.pdf,.json" multiple hidden />
          </label>
        </div>
      </article>`;
      const inp = $("card-landing-file");
      if (inp) {
        inp.onchange = async (e) => {
          const fs = Array.from(e.target.files || []);
          e.target.value = "";
          await importScriptFiles(fs);
        };
      }
      return;
    }
    const cards = cardState.cards || [];
    const importCards = cards.filter((c) => c.type === "import_card");
    const styleCard = cards.find((c) => c.type === "style_card");
    const clarCard = cards.find((c) => c.type === "clarification_card");
    const epCards = cards.filter((c) => c.type === "episode_card");
    const charCards = cards.filter((c) => c.type === "character_stage_card");
    const sceneCards = cards.filter((c) => c.type === "scene_card" && c.kind !== "props_era");
    const propsCard = cards.find((c) => c.type === "scene_card" && c.kind === "props_era");
    const audienceCard = cards.find((c) => c.type === "audience_card");
    const queueCard = cards.find((c) => c.type === "task_queue_card");
    const html = [
      ...importCards.map(renderImportCard),
      styleCard ? renderStyleCard(styleCard) : "",
      clarCard ? renderClarificationCard(clarCard) : "",
      `<div class="cm-section-title">分集主卡（折叠摘要 / 展开可编辑场次 · 可排序 · 可确认冻结）</div>`,
      `<div class="cm-grid" style="grid-template-columns:1fr">${epCards.map(renderEpisodeCard).join("")}</div>`,
      `<div class="cm-section-title">角色阶段卡（童年 / 少年 / 青年 / 成年各自独立 face_id、服装、参考图；旁白统一成年主角 voice_id）</div>`,
      `<div class="cm-grid">${charCards.map(renderCharacterCard).join("")}</div>`,
      `<div class="cm-section-title">场景 / 道具 / 年代风格卡</div>`,
      `<div class="cm-grid">${sceneCards.map(renderSceneCard).join("")}${propsCard ? renderSceneCard(propsCard) : ""}</div>`,
      renderDialogueSection(cards),
      audienceCard ? renderAudienceCard(audienceCard) : "",
      queueCard ? renderQueueCard(queueCard) : "",
    ]
      .filter(Boolean)
      .join("");
    deck.innerHTML = html;
    bindCardDeckEvents(deck);
  }

  function bindCardDeckEvents(deck) {
    const nid = current?.id;
    if (!nid) return;
    const runAction = async (action, payload, okMsg) => {
      status("保存卡片到项目…");
      const data = await api(`/api/novels/${nid}/cards/action`, {
        method: "POST",
        body: JSON.stringify({ action, payload: payload || {} }),
      });
      cardClarDraft = {};
      applyCardsPayload(data);
      if (okMsg) status(okMsg, "ok");
    };
    const guard = (fn) => async (ev) => {
      try {
        await fn(ev);
      } catch (err) {
        status(err.message || "操作失败", "err");
      }
    };

    // —— 风格卡 ——
    const styleCard = cardState?.cards?.find((c) => c.type === "style_card");
    deck.querySelectorAll("[data-style-tag]").forEach((chip) => {
      chip.onclick = () => {
        chip.classList.toggle("is-on");
        chip.setAttribute("aria-pressed", chip.classList.contains("is-on") ? "true" : "false");
      };
    });
    deck.querySelectorAll("[data-style-save]").forEach((btn) => {
      btn.onclick = guard(async () => {
        const sb = collectStyleFromCard(styleCard);
        await runAction("edit_style", { style_bible: sb }, "风格卡调整已保存（未确认前仍锁定下游）");
      });
    });
    deck.querySelectorAll("[data-style-confirm]").forEach((btn) => {
      btn.onclick = guard(async () => {
        const sb = collectStyleFromCard(styleCard);
        status("确认并冻结全局导演风格卡…");
        const data = await api(`/api/novels/${nid}/style-bible/confirm`, {
          method: "POST",
          body: JSON.stringify({ style_bible: sb }),
        });
        applyCardsPayload(data);
        status("全局导演风格卡已确认并冻结：字段已同步到 Flux/H3/CosyVoice2/BGM/剪辑；导演名已从可执行 prompt 中擦除。", "ok");
      });
    });
    deck.querySelectorAll("[data-style-unfreeze]").forEach((btn) => {
      btn.onclick = guard(async () => {
        await runAction("unfreeze_style", {}, "风格卡已解冻，可调整后重新确认");
      });
    });

    // —— 澄清卡 ——
    deck.querySelectorAll("[data-clar-tab]").forEach((chip) => {
      chip.onclick = () => {
        const tid = chip.dataset.clarTab;
        const val = chip.dataset.clarValue;
        cardClarDraft[tid] = val;
        deck
          .querySelectorAll(`[data-clar-tab="${CSS.escape(tid)}"]`)
          .forEach((x) => x.classList.toggle("is-on", x.dataset.clarValue === val));
      };
    });
    deck.querySelectorAll("[data-clar-confirm]").forEach((btn) => {
      btn.onclick = guard(async () => {
        const values = { ...cardClarDraft };
        await runAction("confirm_clarifications", { values }, "澄清选项已确认并写回项目参数");
      });
    });

    // —— 分集主卡操作 ——
    deck.querySelectorAll("[data-ep-toggle]").forEach((btn) => {
      btn.onclick = guard(async () => {
        const ep = Number(btn.dataset.ep);
        cardExpandedEp = Number(cardExpandedEp) === ep ? null : ep;
        await refreshCards(cardExpandedEp);
      });
    });
    deck.querySelectorAll("[data-ep-save]").forEach((btn) => {
      btn.onclick = guard(async () => {
        const ep = Number(btn.dataset.ep);
        const root = deck.querySelector(`[data-card-id="ep_${ep}"]`);
        const fields = {};
        root.querySelectorAll("[data-ep-field]").forEach((el) => {
          fields[el.dataset.epField] = el.value;
        });
        await runAction("edit_episode", { episode: ep, fields }, `第 ${ep} 集主卡已保存（下游标 stale）`);
      });
    });
    deck.querySelectorAll("[data-ep-confirm]").forEach((btn) => {
      btn.onclick = guard(async () => {
        const ep = Number(btn.dataset.ep);
        await runAction("confirm_episode", { episode: ep }, `第 ${ep} 集已确认并冻结`);
      });
    });
    deck.querySelectorAll("[data-ep-unfreeze]").forEach((btn) => {
      btn.onclick = guard(async () => {
        const ep = Number(btn.dataset.ep);
        await runAction("unfreeze_episode", { episode: ep }, `第 ${ep} 集已解冻`);
      });
    });
    deck.querySelectorAll("[data-ep-delete]").forEach((btn) => {
      btn.onclick = guard(async () => {
        const ep = Number(btn.dataset.ep);
        if (!confirm(`确认删除第 ${ep} 集主卡？（仅删除底稿卡，不影响已导出文件）`)) return;
        await runAction("delete_episode", { episode: ep }, `第 ${ep} 集已删除`);
      });
    });
    deck.querySelectorAll("[data-ep-style-save]").forEach((btn) => {
      btn.onclick = guard(async () => {
        const ep = Number(btn.dataset.ep);
        const root = deck.querySelector(`[data-card-id="ep_${ep}"]`);
        const tweak = {};
        root.querySelectorAll("[data-ep-style]").forEach((el) => {
          if (el.value.trim()) tweak[el.dataset.epStyle] = el.value.trim();
        });
        status("保存本集风格微调…");
        const data = await api(`/api/novels/${nid}/style-bible/episode`, {
          method: "POST",
          body: JSON.stringify({ episode: ep, tweak }),
        });
        cardState = data;
        cardExpandedEp = ep;
        applyCardsPayload(data);
        status(`第 ${ep} 集微调已保存：继承全局风格与红线，下游已标 stale。`, "ok");
      });
    });

    // —— 场次卡操作 ——
    const sceneOrderFromDom = (ep) => {
      const root = deck.querySelector(`[data-card-id="ep_${ep}"]`);
      if (!root) return [];
      return Array.from(root.querySelectorAll("[data-scene-card]")).map((el) => Number(el.dataset.sceneNo));
    };
    deck.querySelectorAll("[data-scene-save]").forEach((btn) => {
      btn.onclick = guard(async () => {
        const scEl = btn.closest("[data-scene-card]");
        const ep = Number(scEl.closest("[data-ep-card]")?.dataset.epCard || 0);
        const scNo = Number(scEl.dataset.sceneNo);
        const fields = {};
        scEl.querySelectorAll("[data-scene-field]").forEach((el) => {
          fields[el.dataset.sceneField] = el.value;
        });
        await runAction("edit_scene", { episode: ep, scene_no: scNo, fields }, `第 ${ep} 集第 ${scNo} 场已保存`);
      });
    });
    deck.querySelectorAll("[data-scene-del]").forEach((btn) => {
      btn.onclick = guard(async (ev) => {
        ev.preventDefault();
        const scEl = btn.closest("[data-scene-card]");
        const ep = Number(scEl.closest("[data-ep-card]")?.dataset.epCard || 0);
        const scNo = Number(scEl.dataset.sceneNo);
        if (!confirm(`删除第 ${ep} 集第 ${scNo} 场？`)) return;
        await runAction("delete_scene", { episode: ep, scene_no: scNo }, `已删除第 ${scNo} 场`);
      });
    });
    deck.querySelectorAll("[data-scene-up], [data-scene-down]").forEach((btn) => {
      btn.onclick = guard(async (ev) => {
        ev.preventDefault();
        const scEl = btn.closest("[data-scene-card]");
        const ep = Number(scEl.closest("[data-ep-card]")?.dataset.epCard || 0);
        const order = sceneOrderFromDom(ep);
        const idx = order.indexOf(Number(scEl.dataset.sceneNo));
        const to = btn.hasAttribute("data-scene-up") ? idx - 1 : idx + 1;
        if (idx < 0 || to < 0 || to >= order.length) return;
        [order[idx], order[to]] = [order[to], order[idx]];
        await runAction("reorder_scenes", { episode: ep, order }, "场次顺序已调整");
      });
    });
    deck.querySelectorAll("[data-scene-add]").forEach((btn) => {
      btn.onclick = guard(async () => {
        const ep = Number(btn.dataset.ep);
        const box = deck.querySelector(`[data-add-scene-box="${ep}"]`);
        const get = (k) => box?.querySelector(`[data-new-scene="${k}"]`)?.value || "";
        const action = get("action").split("\n").map((x) => x.trim()).filter(Boolean);
        await runAction(
          "add_scene",
          {
            episode: ep,
            title: get("title"),
            location: get("location"),
            time_of_day: get("time_of_day"),
            emotion: get("emotion"),
            action,
          },
          `第 ${ep} 集已新增一场`
        );
      });
    });

    // —— 图片上传输入 ——
    deck.querySelectorAll(".cm-img-input").forEach((inp) => {
      inp.onchange = async (e) => {
        const fs = Array.from(e.target.files || []);
        e.target.value = "";
        await uploadImagesToCard(inp.dataset.imgKind || "character", inp.dataset.imgName || "", fs);
      };
    });

    // —— 旁白/对白筛选 ——
    deck.querySelectorAll("[data-dlg-filter]").forEach((btn) => {
      btn.onclick = () => {
        cardDialogueFilter = btn.dataset.dlgFilter || "all";
        renderCardDeck();
      };
    });

    // —— 200 观众卡 ——
    deck.querySelectorAll("[data-aud-adopt]").forEach((btn) => {
      btn.onclick = guard(async () => {
        status("采用改写，生成新版本并标记下游 stale…");
        await api(`/api/novels/${nid}/audience/rewrite/confirm`, {
          method: "POST",
          body: JSON.stringify({ proposal_id: btn.dataset.audAdopt, accepted: true }),
        });
        await refreshCards(cardExpandedEp);
        status("改写已采用：生成新版本（原稿保留），下游切片/首帧已标 stale。", "ok");
      });
    });
    deck.querySelectorAll("[data-aud-rollback]").forEach((btn) => {
      btn.onclick = guard(async () => {
        const sel = deck.querySelector("[data-aud-version]");
        const vid = sel?.value || "";
        if (!vid) return status("请选择要回滚的版本", "err");
        await api(`/api/novels/${nid}/audience/rewrite/rollback`, {
          method: "POST",
          body: JSON.stringify({ version_id: vid, note: "卡片模式回滚" }),
        });
        await refreshCards(cardExpandedEp);
        status(`已回滚到版本 ${vid}`, "ok");
      });
    });
    deck.querySelectorAll("[data-aud-recheck]").forEach((btn) => {
      btn.onclick = guard(async () => {
        status("抽样复检中…");
        await api(`/api/novels/${nid}/audience/recheck`, {
          method: "POST",
          body: JSON.stringify({ sample_n: 40 }),
        });
        await refreshCards(cardExpandedEp);
        status("复检完成", "ok");
      });
    });
  }

  async function handleCardActionSafe(fn) {
    try {
      await fn();
    } catch (err) {
      status(err.message || "操作失败", "err");
    }
  }

  if ($("card-back")) {
    $("card-back").onclick = () => {
      showHome();
      status("回到对话开书");
    };
  }
  if ($("card-refresh")) {
    $("card-refresh").onclick = () =>
      handleCardActionSafe(async () => {
        await refreshBooks();
        if (current?.id) {
          current = await api("/api/novels/" + current.id);
          await refreshCards(cardExpandedEp);
        } else {
          await openCardMode({ syncHash: true });
        }
        status("卡片已刷新（同一 project.json 真源）", "ok");
      });
  }
  if ($("card-open-video")) {
    $("card-open-video").onclick = () =>
      handleCardActionSafe(async () => {
        if (!current?.id) return status("请先打开或导入一个短剧项目", "err");
        if (formatKey(current.meta?.format) !== "short_drama") {
          return status("仅短剧项目可进入视频工作台；短篇/长篇请先在书桌显式改编为短剧。", "err");
        }
        await openVideoStudio({ page: "draft" });
      });
  }
  if ($("card-file-input")) {
    $("card-file-input").onchange = async (e) => {
      const fs = Array.from(e.target.files || []);
      e.target.value = "";
      await importScriptFiles(fs);
    };
  }
  if ($("card-image-input")) {
    $("card-image-input").onchange = async (e) => {
      const fs = Array.from(e.target.files || []);
      e.target.value = "";
      const kind = cardImageTarget?.card_kind || "character";
      const name = cardImageTarget?.card_name || "*";
      await uploadImagesToCard(kind, name, fs);
    };
  }
  if ($("chat-script-file")) {
    $("chat-script-file").onchange = async (e) => {
      const fs = Array.from(e.target.files || []);
      e.target.value = "";
      await importScriptFiles(fs);
    };
  }
  if ($("chat-image-file")) {
    $("chat-image-file").onchange = async (e) => {
      const fs = Array.from(e.target.files || []);
      e.target.value = "";
      if (!fs.length) return;
      const images = await readFilesBase64(fs);
      await previewProjectProposal([], images);
    };
  }
  if ($("card-chat-send")) {
    $("card-chat-send").onclick = async () => {
      const ta = $("card-chat-text");
      const message = (ta?.value || "").trim();
      if (!message) return status("先输入想法", "err");
      if (ta) ta.value = "";
      if (isStopCommandText(message)) {
        await stopChatTurn();
        return;
      }
      const picked = selectedChatAgentFromText(message);
      if (picked) persistChatAgent(picked.id);
      const active = picked || activeChatAgentOrDefault();
      await sendChatStreaming(message, active ? active.id : "short_drama", active ? active.label : "短剧");
      ta?.focus();
    };
  }
  if ($("card-chat-text")) {
    $("card-chat-text").addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        $("card-chat-send")?.click();
      }
    });
  }
  async function ensureModeContextNovel() {
    if (current?.id) return current;
    const shelf = $("shelf");
    if (shelf && !shelf.hidden) return null;
    if (!lastOpenedNovelId) return null;
    return restoreLastOpenedNovel();
  }

  document.querySelectorAll("#mode-switch [data-mode]").forEach((btn) => {
    btn.onclick = () =>
      handleCardActionSafe(async () => {
        const mode = btn.dataset.mode;
        if (btn.disabled) return;
        if (mode === "chat") {
          // 回到对话开书，但不丢掉刚打开的作品：从对话再点卡片/书桌/视频仍回到那部作品。
          // 进书架或点「新对话」才会清掉这份续接。
          await showHome();
          return;
        }
        if (mode === "cards") {
          const ctx = await ensureModeContextNovel();
          if (ctx?.id && formatKey(ctx.meta?.format) !== "short_drama") {
            showDesk({ syncHash: true });
            return status("对话卡片用于短剧项目。短篇/长篇请在书桌继续写。", "err");
          }
          await openCardMode({ syncHash: true });
          return;
        }
        if (mode === "desk") {
          const ctx = await ensureModeContextNovel();
          if (!ctx?.id) {
            return status("请先在书架点开一部作品，再进书桌", "err");
          }
          if (formatKey(ctx.meta?.format) === "short_drama") {
            await openCardMode({ syncHash: true });
            return status("短剧项目不进传统书桌：已切到对话卡片模式。", "ok");
          }
          showDesk({ syncHash: true });
          return;
        }
        if (mode === "video") {
          const ctx = await ensureModeContextNovel();
          if (!ctx?.id) {
            return status("请先在书架点开一部作品，再进视频工作台", "err");
          }
          if (formatKey(ctx.meta?.format) !== "short_drama") {
            showDesk({ syncHash: true });
            status("短篇/长篇不直接进入视频流水线：请先确认「改编为短剧」（原作品保留，新建 short_drama 改编项目）。");
            openAdaptModal();
            return;
          }
          await openVideoStudio({ page: "draft" });
        }
      });
  });

  async function routeFromHash() {
    // 书架：#/shelf
    if (/^#\/shelf\/?$/.test(location.hash)) {
      if ($("shelf") && !$("shelf").hidden) {
        renderShelf();
        return;
      }
      showShelf();
      return;
    }
    // 对话卡片模式（独立落地 / 项目卡片）
    if (/^#\/cards\/?$/.test(location.hash)) {
      if (inCardMode && !current && !$("card-mode")?.hidden) return;
      await openCardMode({ syncHash: false });
      return;
    }
    const cardMatch = location.hash.match(/^#\/book\/([a-zA-Z0-9]+)\/cards\/?$/);
    if (cardMatch) {
      const id = cardMatch[1];
      if (inCardMode && current?.id === id && !$("card-mode")?.hidden) return;
      if (!current || current.id !== id) await openNovel(id, { syncHash: false, autoRoute: false });
      await openCardMode({ syncHash: false });
      return;
    }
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
      // 勿经 showDesk 改写 hash；短剧也不要先自动跳草稿页，等本分支按目标 video 页打开
      if (!current || current.id !== id) await openNovel(id, { syncHash: false, autoRoute: false });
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
      // 直接用链接打开定妆页：未冻结设定则退回集解析
      if (
        page === "cast" &&
        videoState?.exists &&
        !((videoState?.workflow || videoState?.project?.workflow || {}).freezes || {}).setting_pack
      ) {
        status("请先在集解析页点「🔒 冻结设定，进入定妆」", "err");
        videoStudioView = "episode_parse";
        syncVideoHash({ push: false, replace: true });
        renderVideoStudio();
      }
      return;
    }
    // 书桌路由（含 /desk 兼容）；不要用前缀匹配，否则会吃掉 /video
    const match = location.hash.match(/^#\/book\/([a-zA-Z0-9]+)(?:\/desk)?\/?$/);
    if (match) {
      const id = match[1];
      // 书桌路由拦截：short_drama 访问 #/book/{id} 或 #/book/{id}/desk 时重定向到短剧台
      if (inVideoStudio && current?.id === id && isDramaNovel()) {
        await openVideoStudio({ syncHash: true, page: "draft" });
        return;
      }
      if (!inVideoStudio && current?.id === id && $("desk")?.classList.contains("open")) {
        if (/\/desk\/?$/.test(location.hash)) setHashQuiet(`#/book/${id}`, { replace: true });
        return;
      }
      await openNovel(id, { syncHash: true, page: "draft" });
      return;
    }
    if (!location.hash || location.hash === "#" || location.hash === "#/") {
      await showHome();
      return;
    }
  }

  if ($("video-back")) {
    $("video-back").onclick = () => {
      if (!current) {
        showHome();
        return;
      }
      // 短剧台顶部保留「返回书架」；书桌只给 short_story / serial
      if (formatKey(current.meta?.format) === "short_drama") {
        refreshBooks()
          .then(() => showShelf())
          .catch(() => showShelf());
        return;
      }
      showDesk({ syncHash: true });
    };
  }

  /* 顶栏「书架」入口 + 书架页交互 */
  if ($("open-shelf")) {
    $("open-shelf").onclick = () => {
      if ($("shelf") && !$("shelf").hidden) renderShelf();
      else showShelf();
    };
  }
  if ($("shelf-back")) $("shelf-back").onclick = () => showHome();
  if ($("shelf-new-chat")) {
    $("shelf-new-chat").onclick = () => {
      showHome();
      $("chat-text")?.focus();
    };
  }
  if ($("shelf-search")) {
    $("shelf-search").oninput = () => {
      shelfQuery = $("shelf-search").value || "";
      renderShelf();
    };
  }
  document.querySelectorAll("[data-shelf-filter]").forEach((btn) => {
    btn.onclick = () => {
      shelfFilter = btn.dataset.shelfFilter || "all";
      document.querySelectorAll("[data-shelf-filter]").forEach((b) => {
        const on = b.dataset.shelfFilter === shelfFilter;
        b.classList.toggle("is-on", on);
        b.setAttribute("aria-selected", on ? "true" : "false");
      });
      renderShelf();
    };
  });

  window.addEventListener("hashchange", () => {
    routeFromHash().catch((err) => status(err.message, "err"));
  });

  (async () => {
    try {
      fillSettings(await api("/api/settings"));
      await loadChatAgents();
      await refreshBooks();
      await refreshChat();
      await routeFromHash();
      const atHome = !location.hash || location.hash === "#" || location.hash === "#/";
      if (atHome) status("先对话，再创建书");
    } catch (err) {
      status(err.message, "err");
    }
  })();

  // 本地 H3 常驻批量进度轮询：每 15 秒拉一次 /video，只更新任务条/进度面板，不重绘当前子页
  let __h3PollBusy = false;
  setInterval(async () => {
    if (__h3PollBusy || !current?.id || !videoState?.exists) return;
    const hb = videoState?.project?.h3_batch || {};
    if (!hb.active && hb.stage !== "done") return;
    __h3PollBusy = true;
    try {
      const v = await api(`/api/novels/${current.id}/video`);
      videoState = v;
      syncVideoTaskBar(v.progress, v.project, false);
      const vp = $("video-progress");
      if (vp && videoState?.exists) {
        vp.innerHTML = videoProgressHtml(v.project, v.progress, null, null);
      }
    } catch (err) {
      // 轮询失败静默，避免打扰当前操作
    } finally {
      __h3PollBusy = false;
    }
  }, 15000);
})();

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
  const LONG_ACTS = new Set(["autorun", "resume", "writebook", "writebook-resume"]);

  const $ = (id) => document.getElementById(id);
  const status = (text, kind = "") => {
    $("status").textContent = text;
    $("status").className = kind;
  };
  const esc = (s) =>
    String(s ?? "").replace(/[&<>"']/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])
    );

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
      throw new Error(
        typeof data.detail === "string"
          ? data.detail
          : JSON.stringify(data.detail || res.statusText)
      );
    }
    return data;
  }

  function syncModelChip() {
    const model = $("model").value || "未选择模型";
    const review = $("review-model").value;
    $("model-chip").textContent = review && review !== model ? `${model} / 审校:${review}` : model;
  }

  function showHome() {
    stopWatchRun();
    stopStream();
    current = null;
    selectedChapter = null;
    $("home").classList.remove("hidden");
    $("desk").classList.remove("open");
    $("view-tag").textContent = "对话开书";
    if ($("task-progress")) $("task-progress").hidden = true;
    renderBooks();
    renderChat();
    location.hash = "#/";
  }

  function showDesk() {
    $("home").classList.add("hidden");
    $("desk").classList.add("open");
    $("view-tag").textContent = current.meta.title || "写作中";
    $("book-title").textContent = current.meta.title || "未命名";
    const committed = (current.chapters || []).filter((c) => c.status === "committed").length;
    $("book-meta").textContent = `${current.meta.genre} · 定稿 ${committed}/${(current.chapters || []).length}`;
    renderChapters();
    renderToolbar();
    renderPanel();
    renderContext();
    renderProgress(current.run);
    maybeWatchRun();
    location.hash = `#/book/${current.id}`;
  }

  function taskTitle(run) {
    if ((run?.task || "") === "write_book") return "一键写完全书";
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

  function appendStreamRow(row) {
    const box = $("task-stream");
    if (!box || !row) return;
    const seq = Number(row.seq || 0);
    if (seq && seq <= streamSeq && row.kind !== "end") return;
    if (seq) streamSeq = Math.max(streamSeq, seq);
    const kind = row.kind || "info";
    const at = (row.at || "").replace("T", " ").replace("+00:00", "Z");
    const line = document.createElement("div");
    line.className = `stream-line kind-${kind}`;
    line.textContent = `${at ? at + " " : ""}${row.text || ""}`;
    box.appendChild(line);
    while (box.childNodes.length > 800) box.removeChild(box.firstChild);
    box.scrollTop = box.scrollHeight;
  }

  function connectStream(novelId, { reset = false } = {}) {
    if (!novelId) return;
    if (reset) {
      streamSeq = 0;
      const box = $("task-stream");
      if (box) box.textContent = "";
    }
    if (streamEs && streamNovelId === novelId) return;
    stopStream();
    streamNovelId = novelId;
    const panel = $("task-progress");
    if (panel) panel.hidden = false;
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
    };
    return map[phase] || phase || "—";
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
        : run.status === "idle" && run.step === "book_done"
          ? 100
          : 0;
    const goalHint =
      goal > 0 && done >= goal && !busy
        ? `目标${goal}已达成（现有${done}章）。把「全书目标」调高后再写。`
        : "";
    const show =
      busy ||
      run.status === "error" ||
      (goal > 0 && !!(run.step || run.message)) ||
      !!live.text_preview ||
      (outputs && outputs.length) ||
      !!($("task-stream") && $("task-stream").childNodes.length);
    panel.hidden = !show;
    panel.classList.toggle("is-running", busy);
    panel.classList.toggle("is-error", run.status === "error");
    $("task-progress-title").textContent = taskTitle(run);
    $("task-progress-pct").textContent = goal > 0 ? `${pct}% · ${done}/${goal}` : busy ? "进行中" : "—";
    $("task-progress-fill").style.width = `${pct}%`;
    const msg = live.detail || run.message || run.step || (busy ? "写作中…" : "待命");
    const chapter =
      (live.number != null ? `当前第${live.number}章` : "") ||
      (run.current_chapter != null ? `当前第${run.current_chapter}章` : "");
    const statsLine = stats
      ? `书内 ${stats.committed} 定稿 / ${stats.drafted} 有正文 / 共 ${stats.chapters} 章`
      : "";
    $("task-progress-meta").textContent = [msg, goalHint, chapter, live.title ? `《${live.title}》` : ""]
      .filter(Boolean)
      .join(" · ");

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
            ? `<div class="live-text"><div class="live-text-h">正在写的内容${live.text_chars ? `（${live.text_chars}字）` : ""}</div><pre>${esc(textPreview)}</pre></div>`
            : busy
              ? `<div class="live-text muted">正文生成中，输出流会逐行出现…</div>`
              : ""
        }
      `;
    }

    if (!show) {
      side.innerHTML = `<span class="muted">当前没有进行中的写作任务。</span>`;
      return;
    }
    side.innerHTML = `
      <div><strong>${esc(taskTitle(run))}</strong><span class="pct">${goal > 0 ? `${done}/${goal}（${pct}%）` : busy ? "进行中" : ""}</span></div>
      <div>${esc(msg)}</div>
      ${chapter ? `<div class="muted">${esc(chapter)}${live.title ? " · " + esc(live.title) : ""}</div>` : ""}
      <div class="muted">阶段：${esc(phaseLabel(phaseNow))}</div>
      ${statsLine ? `<div class="muted">${esc(statsLine)}</div>` : ""}
      ${textPreview ? `<div class="side-preview"><strong>正文摘录</strong><pre>${esc(textPreview.slice(0, 900))}</pre></div>` : ""}
      ${run.error ? `<div class="muted">错误：${esc(run.error)}</div>` : ""}
      <div class="muted">下方「任务输出流」会逐行显示后台过程。</div>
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
      $("book-meta").textContent = `${current.meta.genre} · 定稿 ${snap.stats.committed}/${snap.stats.chapters}`;
    }
    const run = snap.run || {};
    const liveNo = snap.live?.number || run.current_chapter;
    if (liveNo != null && selectedChapter !== liveNo) {
      selectedChapter = liveNo;
      renderChapters();
    } else {
      renderChapters();
    }
    // Live-update writing tab with full text while a chapter is being produced.
    if (snap.current_chapter && snap.current_chapter.text) {
      const liveText = snap.current_chapter.text || "";
      if (tab !== "text") {
        // keep user on writing tab during auto jobs so they can follow along
        if (run.job_alive) {
          tab = "text";
          selectedChapter = snap.current_chapter.number;
          syncTabs();
          renderToolbar();
          renderPanel();
        }
      }
      if (tab === "text" && $("edit-text")) {
        if ($("edit-text").value !== liveText) $("edit-text").value = liveText;
        const titleNode = document.querySelector("#panel .section-h");
        if (titleNode && snap.current_chapter.title) {
          titleNode.textContent = `第${snap.current_chapter.number}章 ${snap.current_chapter.title}`;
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

  async function waitForJob(novelId) {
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
        .map(
          (item) => `
        <div class="book-card" data-id="${item.id}">
          <strong>${esc(item.title)}</strong>
          <div class="muted">${esc(item.genre)}</div>
          <div class="muted">${esc((item.topic || "").slice(0, 48))}</div>
          <div><span class="pill">定稿 ${item.committed}/${item.chapters}</span></div>
        </div>`
        )
        .join("") || `<p class="empty">还没有书。先在右边对话。</p>`;
    document.querySelectorAll(".book-card").forEach((node) => {
      node.onclick = () => openNovel(node.dataset.id);
    });
  }

  function renderChat() {
    const log = $("chat-log");
    const messages = chat?.messages || [];
    log.innerHTML = messages
      .map(
        (m) => `
      <div class="bubble ${m.role === "user" ? "user" : "assistant"}">
        <span class="who">${m.role === "user" ? "你" : "顾问"}</span>
        ${esc(m.content)}
      </div>`
      )
      .join("");
    log.scrollTop = log.scrollHeight;
  }

  function renderChapters() {
    const list = current?.chapters || [];
    if (!selectedChapter && list.length) selectedChapter = list[0].number;
    $("chapter-list").innerHTML =
      list
        .map(
          (ch) => `
        <div class="chapter-item ${selectedChapter === ch.number ? "active" : ""}" data-n="${ch.number}">
          <strong>第${ch.number}章 ${esc(ch.title || "")}</strong>
          <div class="muted">${esc(ch.status)}</div>
        </div>`
        )
        .join("") || `<p class="empty">还没有章节</p>`;
    document.querySelectorAll(".chapter-item").forEach((node) => {
      node.onclick = async () => {
        selectedChapter = Number(node.dataset.n);
        tab = "text";
        syncTabs();
        renderChapters();
        renderToolbar();
        renderPanel();
        await loadBundle(selectedChapter);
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
    const buttons = {
      status: [
        ["一键写完全书", "writebook"],
        ["分析创意", "idea"],
        ["生成架构", "architecture"],
        ["下一卷", "volume"],
        ["下一弧", "arc"],
        ["导出MD", "export"],
      ],
      idea: [["分析创意", "idea"], ["一键写完全书", "writebook"]],
      arch: [["生成架构", "architecture"], ["一键写完全书", "writebook"]],
      plan: [
        ["下一卷", "volume"],
        ["下一弧", "arc"],
        ["续细纲", "outlines"],
        ["一键写完全书", "writebook"],
      ],
      text: [
        ["生成", "draft"],
        ["审查", "review"],
        ["改写", "revise"],
        ["迭代本章", "iterate"],
        ["自动下一章", "auto"],
        ["连写多章", "autorun"],
        ["一键写完全书", "writebook"],
        ["定稿", "commit"],
        ["解锁", "unlock"],
        ["导出MD", "export"],
      ],
      memory: [
        ["定稿刷新记忆", "commit"],
        ["一键写完全书", "writebook"],
        ["导出MD", "export"],
      ],
    };
    const run = current?.run || {};
    const committed = (current.chapters || []).filter((c) => c.status === "committed").length;
    const goal = Number(run.goal_chapters || 0);
    const canResume =
      (run.status === "error" || run.status === "idle") &&
      goal > committed;
    if (canResume && (tab === "text" || tab === "status" || tab === "plan")) {
      const label =
        (run.task || "") === "write_book"
          ? `继续写下一章（${committed}/${goal}）`
          : "从断点继续连写";
      const act = (run.task || "") === "write_book" ? "writebook-resume" : "resume";
      (buttons[tab] || buttons.text).splice(tab === "text" ? 7 : 0, 0, [label, act]);
    }
    if (goal > 0 && committed >= goal && (tab === "status" || tab === "text")) {
      (buttons[tab] || buttons.text).splice(0, 0, ["目标已达成·调高后再写", "bump-goal"]);
    }
    const primary = new Set([
      "commit",
      "architecture",
      "auto",
      "autorun",
      "resume",
      "writebook",
      "writebook-resume",
    ]);
    $("toolbar").innerHTML = (buttons[tab] || [])
      .map(
        ([label, act]) =>
          `<button data-act="${act}" class="${primary.has(act) ? "primary" : "ghost"}">${label}</button>`
      )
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
      panel.innerHTML = `
        <div class="section-h">${esc(current.meta.title || "未命名")}</div>
        <p class="muted">${esc(current.meta.genre)} · ${esc(current.meta.topic)}</p>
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
      return;
    }

    if (tab === "idea") {
      panel.innerHTML = `
        <div class="section-h">创意分析</div>
        <pre>${current.idea?.core_conflict ? esc(JSON.stringify(current.idea, null, 2)) : "可点工具栏「分析创意」"}</pre>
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
      return;
    }

    if (tab === "arch") {
      const arch = current.architecture || {};
      panel.innerHTML = `
        <div class="section-h">核心种子</div><pre>${esc(arch.core_seed || "还没有架构")}</pre>
        <div class="section-h">世界</div><pre>${esc(JSON.stringify(arch.world || {}, null, 2))}</pre>
        <div class="section-h">指南针</div><pre>${esc(JSON.stringify(current.compass || {}, null, 2))}</pre>`;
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
      panel.innerHTML = `
        <div class="section-h">分卷</div><pre>${esc(volumes || "还没有")}</pre>
        <div class="section-h">故事弧</div><pre>${esc(arcs || "还没有")}</pre>
        <div class="section-h">细纲</div><pre>${esc(chapters || "还没有")}</pre>`;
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
      panel.innerHTML = `
        <div class="editor-title">
          <span>第${ch.number}章</span>
          <input id="edit-title" value="${esc(ch.title || "")}" />
        </div>
        <p class="muted">${esc(ch.status)}${ch.review ? (ch.review.pass ? " · 审查通过" : " · 审查有问题") : ""}</p>
        <label>细纲</label>
        <pre>${esc((ch.outline?.beats || []).join("\n") || "无")}</pre>
        <label>正文（可改）</label>
        <textarea id="edit-text">${esc(ch.text || ch.draft || "")}</textarea>
        <div class="section-h">下一章走向</div>
        <pre>${esc(ch.plan_next || "生成/定稿后出现")}</pre>
        <div class="section-h">审查</div>
        <pre>${esc(issues || "还没有审查")}</pre>
        <div class="row"><button id="save-text" class="ghost">保存手改</button></div>`;
      $("save-text").onclick = saveText;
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

  async function openNovel(id) {
    current = await api("/api/novels/" + id);
    selectedChapter = current.chapters?.[0]?.number ?? null;
    tab = "status";
    syncTabs();
    await loadBundle(selectedChapter);
    showDesk();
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
      if (b.id === "open-settings" || b.id === "close-settings") return;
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

  async function runAction(act) {
    if (!current) return status("先打开一本书", "err");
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
    const ch = chapter();
    const note = $("note").value;
    const map = {
      idea: ["分析创意", `/api/novels/${current.id}/idea`, { method: "POST" }],
      architecture: ["生成架构", `/api/novels/${current.id}/architecture`, { method: "POST" }],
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
        { method: "POST", body: JSON.stringify({ note }) },
      ],
      iterate: ch && [
        "迭代本章",
        `/api/novels/${current.id}/chapters/${ch.number}/iterate`,
        { method: "POST", body: JSON.stringify({ note, rounds: 2 }) },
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
    };
    const spec = map[act];
    if (!spec) return status("先选一章", "err");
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
          "commit",
          "unlock",
        ].includes(act)
      ) {
        selectedChapter = drafted.number;
        if (act !== "commit") tab = "text";
      }
      if (act === "architecture" || act === "commit" || act === "writebook" || act === "writebook-resume") {
        tab = "status";
      }
      syncTabs();
      await refreshBooks();
      await loadBundle(selectedChapter);
      showDesk();
      const finalRun = current.run || {};
      if (finalRun.status === "error") status(finalRun.error || spec[0] + "失败", "err");
      else status(spec[0] + "完成", "ok");
    } catch (err) {
      try {
        current = await api("/api/novels/" + current.id);
        renderProgress(current.run);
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
      auto_commit: !!$("auto-commit").checked,
    };
  }

  function fillWritePrefs(s) {
    if (!$("outline-count")) return;
    $("outline-count").value = s.outline_count ?? 3;
    $("auto-count").value = s.auto_count ?? 3;
    $("book-chapters").value = s.book_chapters ?? 20;
    $("auto-commit").checked = !!s.auto_commit;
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

  $("chat-send").onclick = async () => {
    const message = $("chat-text").value.trim();
    if (!message) return status("先输入想法", "err");
    try {
      chat = await run("对话中", "/api/chat/message", {
        method: "POST",
        body: JSON.stringify({ message }),
      });
      $("chat-text").value = "";
      renderChat();
      status("已回复", "ok");
    } catch (err) {
      status(err.message, "err");
    }
  };

  $("chat-text").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      $("chat-send").click();
    }
  });

  $("create-from-chat").onclick = async () => {
    try {
      const novel = await run("根据对话创建书", "/api/chat/create-novel", { method: "POST" });
      await refreshBooks();
      await refreshChat();
      await openNovel(novel.id);
      status("书已创建，可生成架构", "ok");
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
    fillSettings(await api("/api/settings", { method: "PUT", body: JSON.stringify(readSettings()) }));
    status("模型设置已保存", "ok");
  };

  $("save-write-prefs").onclick = async () => {
    try {
      fillWritePrefs(
        await api("/api/settings", {
          method: "PUT",
          body: JSON.stringify({
            outline_count: Number($("outline-count").value) || 3,
            auto_count: Number($("auto-count").value) || 3,
            book_chapters: Number($("book-chapters").value) || 20,
            auto_commit: !!$("auto-commit").checked,
          }),
        })
      );
      status("写作参数已保存", "ok");
    } catch (err) {
      status(err.message, "err");
    }
  };

  document.querySelectorAll("#task-controls [data-job]").forEach((btn) => {
    btn.onclick = async () => {
      if (!current) return status("先打开一本书", "err");
      try {
        const data = await api(`/api/novels/${current.id}/job-control`, {
          method: "POST",
          body: JSON.stringify({ action: btn.dataset.job }),
        });
        status(`已发送：${btn.dataset.job}`, data.job_alive ? "ok" : "");
        connectStream(current.id);
      } catch (err) {
        status(err.message, "err");
      }
    };
  });

  $("rewrite-range").onclick = async () => {
    if (!current) return status("先打开一本书", "err");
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

  async function routeFromHash() {
    const match = location.hash.match(/^#\/book\/([a-zA-Z0-9]+)/);
    if (match) {
      await openNovel(match[1]);
      return;
    }
    showHome();
  }

  window.addEventListener("hashchange", () => {
    routeFromHash().catch((err) => status(err.message, "err"));
  });

  (async () => {
    try {
      fillSettings(await api("/api/settings"));
      await refreshBooks();
      await refreshChat();
      await routeFromHash();
      status("先对话，再创建书");
    } catch (err) {
      status(err.message, "err");
    }
  })();
})();

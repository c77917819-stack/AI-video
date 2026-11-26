(() => {
  let novels = [];
  let chat = null;
  let current = null;
  let tab = "status";
  let selectedChapter = null;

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
    const res = await fetch(path, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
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
    current = null;
    selectedChapter = null;
    $("home").classList.remove("hidden");
    $("desk").classList.remove("open");
    $("view-tag").textContent = "对话开书";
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
    location.hash = `#/book/${current.id}`;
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
        ["分析创意", "idea"],
        ["生成架构", "architecture"],
        ["下一卷", "volume"],
        ["下一弧", "arc"],
        ["导出MD", "export"],
      ],
      idea: [["分析创意", "idea"]],
      arch: [["生成架构", "architecture"]],
      plan: [
        ["下一卷", "volume"],
        ["下一弧", "arc"],
        ["续细纲", "outlines"],
      ],
      text: [
        ["生成", "draft"],
        ["审查", "review"],
        ["改写", "revise"],
        ["迭代本章", "iterate"],
        ["自动下一章", "auto"],
        ["连写多章", "autorun"],
        ["定稿", "commit"],
        ["解锁", "unlock"],
        ["导出MD", "export"],
      ],
      memory: [
        ["定稿刷新记忆", "commit"],
        ["导出MD", "export"],
      ],
    };
    const run = current?.run || {};
    const canResume =
      run.status === "error" &&
      Number(run.goal_chapters || 0) > Number(run.done || 0);
    if (canResume && (tab === "text" || tab === "status")) {
      (buttons[tab] || buttons.text).splice(
        tab === "text" ? 6 : 0,
        0,
        ["从断点继续", "resume"]
      );
    }
    const primary = new Set(["commit", "architecture", "auto", "autorun", "resume"]);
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

  async function run(label, path, options) {
    status(label + "…");
    document.querySelectorAll("button").forEach((b) => (b.disabled = true));
    try {
      const data = await api(path, options);
      return data;
    } finally {
      document.querySelectorAll("button").forEach((b) => (b.disabled = false));
    }
  }

  async function runAction(act) {
    if (!current) return status("先打开一本书", "err");
    if (act === "export") {
      window.open(`/api/novels/${current.id}/export`, "_blank");
      status("已开始导出 Markdown", "ok");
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
    };
    const spec = map[act];
    if (!spec) return status("先选一章", "err");
    try {
      const data = await run(spec[0], spec[1], spec[2]);
      current = data;
      const drafted = [...(current.chapters || [])].reverse().find((c) => c.text || c.draft);
      if (
        drafted &&
        ["draft", "review", "revise", "iterate", "auto", "autorun", "resume", "commit", "unlock"].includes(
          act
        )
      ) {
        selectedChapter = drafted.number;
        if (act !== "commit") tab = "text";
      }
      if (act === "architecture" || act === "commit") tab = "status";
      syncTabs();
      await refreshBooks();
      await loadBundle(selectedChapter);
      showDesk();
      status(spec[0] + "完成", "ok");
    } catch (err) {
      try {
        current = await api("/api/novels/" + current.id);
        renderContext();
      } catch (_) {}
      status(err.message, "err");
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
    };
  }

  function fillSettings(s) {
    $("base-url").value = s.base_url;
    $("api-key").value = s.api_key;
    $("model").value = s.model || "";
    $("review-model").value = s.review_model || "";
    $("temperature").value = s.temperature;
    $("max-tokens").value = s.max_tokens;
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

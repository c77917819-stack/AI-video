/* Miaobi Studio (AI-video) — Bilingual EN / ZH i18n runtime */
(() => {
  const STORAGE_KEY = "miaobi_lang";

  const EN_DICT = {
    // Brand & Topbar
    "妙笔生影": "Miaobi Studio",
    "妙笔生影 · 对话开书": "Miaobi Studio · Ideation Chat",
    "对话开书": "Ideation Chat",
    "书架": "Library",
    "主导航": "Main Navigation",
    "打开书架": "Open Library",
    "工作模式": "Workspace Mode",
    "对话": "Chat",
    "纯聊天开书": "Start a story via freeform chat",
    "卡片": "Cards",
    "对话卡片模式：与聊天/书桌/视频共用同一 project 数据": "Card Mode: shares the same project.json with Chat, Desk, and Video Studio",
    "书桌": "Desk",
    "写作书桌": "Writing Desk",
    "视频": "Video",
    "视频工作台": "Video Studio",
    "视频工作室": "Video Studio",
    "模型未连接": "Model disconnected",
    "未选择模型": "No model selected",
    "暗色": "Dark",
    "亮色": "Light",
    "切换暗黑模式": "Switch to dark mode",
    "切换到暗黑模式": "Switch to dark mode",
    "切换到亮色模式": "Switch to light mode",
    "已切换到暗黑模式": "Switched to dark mode",
    "已切换到亮色模式": "Switched to light mode",
    "模型设置": "Model Settings",
    "模型设置已保存": "Model settings saved",
    "关闭": "Close",
    "取消": "Cancel",
    "保存": "Save",
    "刷新": "Refresh",
    "删除": "Delete",
    "确认": "Confirm",
    "加载中…": "Loading…",
    "待命": "Idle",
    "运行中": "Running",
    "暂停": "Pause",
    "继续": "Resume",
    "停止": "Stop",
    "发送": "Send",

    // Home / Chat
    "妙笔生影 · 从想法到书与影像": "Miaobi Studio · From Idea to Story & Video",
    "先对话，再开书生影": "Chat First, Then Write & Produce",
    "直接聊想法，或上传剧本/文档/参考图；解析完成后会在对话流里生成【项目创建确认卡】，点卡片里的类型即可直接创建并进入短剧台或书桌。右上角仅保留兜底手动创建。":
      "Share your story idea or upload scripts, docs, or reference images. Once parsed, a Project Confirmation Card appears in chat—pick a format to create and jump straight into Video Studio or the Writing Desk.",
    "新开对话": "New Chat",
    "手动创建（兜底）": "Manual Create (Fallback)",
    "兜底入口：不经过内容解析，直接按当前 Agent 手动创建": "Fallback: create directly with the current Agent without parsing",
    "根据对话创建": "Create from Chat",
    "根据对话创建短篇": "Create Short Story from Chat",
    "联网摘要": "Web Summary",
    "创意分析": "Ideation",
    "答复": "Reply",
    "选择对话 Agent": "Select Chat Agent",
    "@ 选择 Agent": "@ Select Agent",
    "@短剧编剧": "@Short-Drama Writer",
    "短剧策划/编剧：结构化项目底稿": "Short-drama planner & writer: structured drama draft",
    "@番茄短篇": "@Short Story",
    "番茄短篇：开篇入题 / 冲突强 / 分章完结": "Short story: fast hook, strong conflict, complete arc",
    "@长篇小说": "@Serial Novel",
    "长篇小说：立意 / 主冲突 / 卷弧框架": "Serial novel: theme, main conflict, volume & arc outline",
    "@世界观人设": "@Worldbuilding",
    "世界观/人设：规则 / 角色小传 / 关系反差": "Worldbuilding & cast: rules, bios, character dynamics",
    "@集数规划": "@Episode Planner",
    "集数规划：集数 / 每集时长 / 钩子反转": "Episode planning: count, duration, hooks & twists",
    "@顾问": "@Advisor",
    "默认路由：创意澄清与方向建议": "Default router: idea clarification & creative direction",
    "Agent 候选": "Agent Suggestions",
    "📄 上传剧本/文档（txt/md/docx/pdf/json）": "📄 Upload Script / Doc (txt/md/docx/pdf/json)",
    "🖼 上传图片/参考图": "🖼 Upload Image / Reference",
    "解析后先在对话流生成【项目创建确认卡】（推荐类型/判断依据/元数据可改），点卡片类型按钮直接创建并跳转；不自动批量生成。":
      "After parsing, a Project Confirmation Card is generated in chat with editable metadata and format choices—no automatic batch runs.",
    "说想法、粘贴剧本或上传文件/图片；解析后会在对话流生成【项目创建确认卡】。输入 @ 选择 Agent，↑↓ + 回车选择，回车发送……":
      "Describe an idea, paste a script, or upload files/images. Type @ to pick an Agent, Enter to send…",

    // Shelf
    "书架 · 全部作品": "Library · All Projects",
    "我的书架": "My Library",
    "← 回对话": "← Back to Chat",
    "搜书名 / 题材 / 主题…": "Search title / genre / theme…",
    "搜索书架": "Search library",
    "筛选作品": "Filter projects",
    "全部": "All",
    "短篇": "Short Story",
    "短剧": "Short Drama",
    "长篇": "Serial Novel",
    "有视频": "Has Video",

    // Desk
    "当前书": "Current Book",
    "封面": "Cover",
    "未命名": "Untitled",
    "书名": "Title",
    "保存书名": "Save Title",
    "AI改名": "AI Rename",
    "可手改，或点 AI 按设定重起名": "Edit manually or let AI suggest a title from your bible",
    "章节": "Chapters",
    "写作中": "Writing",
    "书况": "Overview",
    "创意": "Concept",
    "设定/框架": "Architecture",
    "故事设定": "Story Bible",
    "大纲": "Outline",
    "写作": "Write",
    "记忆": "Memory",
    "观众校验": "Audience Check",
    "任务进度": "Task Progress",
    "展开详情 → 右侧栏": "Expand Details → Sidebar",
    "跳过当前章": "Skip Chapter",
    "任务进度 / 输出流": "Task Progress / Stream",
    "当前没有进行中的写作任务。": "No active writing task.",
    "本页工具": "Page Tools",
    "上方分页切换书况/创意/设定/大纲/写作；批量与参数进弹框，不堆在一页。":
      "Switch Overview / Concept / Architecture / Outline / Write above; batch actions and parameters open in modals.",
    "写作参数": "Writing Parameters",
    "批量审查/重写": "Batch Review / Rewrite",
    "批量审查 / 重写": "Batch Review / Rewrite",
    "发布/导出": "Publish / Export",
    "发布 / 导出": "Publish / Export",
    "改写/重写建议": "Rewrite Suggestions",
    "例如：反转再藏深一点；正文页也可「带建议重写」": "e.g., Hide the twist deeper; you can also rewrite with notes on the chapter view",
    "现场摘要": "Live Context",
    "正文已保存": "Chapter text saved",

    // Video Studio
    "← 返回书架": "← Back to Library",
    "16:9 · 短剧": "16:9 · Short Drama",
    "视频封面": "Video Cover",
    "进度": "Progress",
    "尚未建项目": "Project not initialized",
    "操作": "Actions",
    "原生短剧": "Original Short Drama",
    "视频工作室顶栏分页": "Video Studio Navigation",
    "短剧底稿": "Drama Draft",
    "提纯": "Purify",
    "集解析": "Episode Parse",
    "逐场剧本": "Scene Scripts",
    "定妆": "Cast Lock",
    "素材库": "Assets",
    "集列表": "Episodes",
    "导出": "Export",
    "①分析小说": "1. Analyze",
    "②提纯": "2. Purify",
    "③集解析": "3. Episodes",
    "③½逐场剧本": "3.5 Scenes",
    "④人物入库": "4. Cast Lock",
    "⑤场景入库": "5. Scenes",
    "⑥切片对镜": "6. Shots",
    "⑦生成合成": "7. Render",
    "视频任务": "Video Task",
    "任务输出流": "Task Output Stream",
    "队列剩余": "Queue Remaining",

    // Card Mode
    "对话卡片模式 · 与纯聊天 / 书桌 / 视频工作台共用同一 project.json 数据":
      "Card Mode · Shares project.json with Chat, Writing Desk, and Video Studio",
    "对话卡片": "Dialogue Cards",
    "📄 导入剧本": "📄 Import Script",
    "🖼 上传图片": "🖼 Upload Image",
    "视频工作台 →": "Video Studio →",
    "对话 · @短剧编剧": "Chat · @Short-Drama Writer",
    "继续和 @短剧编剧 对话；回车发送，Shift+回车换行…": "Continue chatting with @Short-Drama Writer; Enter to send, Shift+Enter for newline…",
    "加载卡片中…": "Loading cards…",
    "📄 文件 / 剧本导入卡": "📄 Script / File Import Card",
    "🎬 全局导演风格卡（项目级 style_bible）": "🎬 Global Style Bible Card",
    "全局导演风格卡": "Global Style Bible Card",
    "❓ 澄清确认卡（后端硬闸门）": "❓ Clarification Card (Hard Gate)",
    "🗓 道具 / 年代 / 画风参考卡": "🗓 Props / Era / Art Reference Card",
    "🎙 旁白 / 对白卡": "🎙 Narration / Dialogue Card",
    "👥 200 观众 / 改写建议卡": "👥 200-Audience / Rewrite Card",
    "🧾 任务队列卡": "🧾 Task Queue Card",
    "🖼 多图上传版本 Diff（确认后才吸附到角色/场景/风格卡）": "🖼 Multi-Image Upload Diff (Confirm to Bind)",
    "确认澄清选项 → 解锁下游闸门": "Confirm Clarification → Unlock Downstream",
    "确认采用（追加版本，不覆盖旧图）": "Confirm & Append (Keep Previous)",
    "丢弃本次上传": "Discard Upload",
    "保存本场修改": "Save Scene",
    "保存本集微调": "Save Episode Overrides",
    "保存本集修改": "Save Episode",
    "保存调整": "Save Changes",
    "解冻修改": "Unfreeze to Edit",
    "解冻以修改": "Unfreeze to Edit",
    "删除本集": "Delete Episode",
    "＋ 新增场次": "+ Add Scene",
    "保真导入": "Lossless Import",
    "待确认": "Pending Confirmation",
    "待确认（下游闸门锁定）": "Pending (Downstream Locked)",
    "未确认": "Unconfirmed",
    "未确认：禁止集解析/逐场/切片/生图": "Unconfirmed: downstream steps locked",
    "已确认": "Confirmed",
    "已确认冻结": "Confirmed & Frozen",
    "已锁定参考图": "Reference Locked",
    "待上传参考图": "Awaiting Reference",
    "暂无参考图": "No Reference Image",
    "队列为空（不会自动批量生成）": "Queue empty (no auto batch run)",
    "未在跑批量": "No batch running",
    "尚未跑观众审查": "No audience check run yet",
    "抽样复检": "Sample Recheck",
    "重试该阶段": "Retry Stage",
    "当前筛选下没有卡片": "No cards match current filter",
    "解析完整校验通过": "Parse integrity check passed",
    "⛔ 解析不完整：禁止进入下游": "⛔ Incomplete Parse: Downstream Blocked",
    "图片 Diff 待确认": "Image Diff Pending",
    "下游 stale 待重算": "Downstream Stale",
    "回滚到所选版本": "Rollback to Selected Version",
    "采用改写（生成新版本，下游标 stale）": "Apply Rewrite (New Version, Marks Downstream Stale)",
    "1. 风格标签（可多选/自定义）": "1. Style Tags (Multi-select / Custom)",
    "4. 镜头语言": "4. Camera Language",
    "5. 美术色彩": "5. Art & Color Palette",
    "6. 声音旁白": "6. Audio & Narration",
    "7. 红线（不可被分集微调覆盖）": "7. Hard Constraints (Non-Overridable)",

    // Audience Simulation Panel
    "200人观众市场校验": "200-Audience Market Simulation",
    "· 1 总控 → 10 组长 → 200 观众（每组20人）": "· 1 Director → 10 Leads → 200 Personas (20/group)",
    "可复用 JSON": "Reusable JSON",
    "短剧 short_drama": "Short Drama (short_drama)",
    "长篇 serial": "Serial Novel (serial)",
    "短篇 short_story": "Short Story (short_story)",
    "生成/复用 200 观众画像（固定 seed）": "Generate / Reuse 200 Personas (Fixed Seed)",
    "生成该目标改写建议": "Generate Rewrite Proposal",
    "填入改写目标": "Fill Rewrite Target",
    "人工确认改写稿并放行": "Approve Rewrite & Pass Gate",
    "人工强制通过": "Force Pass (Manual)",
    "⏸ 与视频任务错峰": "⏸ Staggered with Video Task",
    "⏳ 正在生成改写建议…": "⏳ Generating Rewrite Proposal…",
    "本地文本模型生成中（文本旁路，不占视频显存）": "Generating via local text LLM (text bypass, no video VRAM used)",
    "⚡ 一键改写进行中": "⚡ One-Click Rewrite Running",
    "⛔ 一键改写失败": "⛔ One-Click Rewrite Failed",
    "✅ 最近一次一键改写": "✅ Latest One-Click Rewrite",
    "钩子 Hook": "Hook",
    "节奏 Pacing": "Pacing",
    "逻辑 Logic": "Logic",
    "爽点": "Payoff",
    "毒点": "Drop-off Risks",
    "完播倾向": "Completion Intent",
    "继续观看率": "Continue Rate",
    "互动倾向": "Engagement",
    "10 组分布": "10-Group Breakdown",
    "Top 爽点 / 亮点": "Top Highlights / Payoffs",
    "Top 毒点": "Top Drop-off Risks",
    "保留项 vs 可改项": "Keep vs. Revise",
    "未生效项": "Unapplied Items",
    "建议": "Suggestion",
    "暂无": "None",
    "本次无可见文本差异": "No visible text diff",
    "自动迭代已达上限：请人工拍板（强制通过 / 回滚 / 再次手动改写）":
      "Auto-iteration limit reached: please decide manually (Force Pass / Rollback / Manual Rewrite)",

    // Modals & Settings
    "将短篇改编为短剧": "Adapt Story to Short Drama",
    "短剧集数": "Episodes",
    "每集时长（秒）": "Duration / Ep (sec)",
    "确认改编为短剧 →": "Confirm Adaptation →",
    "续细纲（章）": "Next Outlines (ch.)",
    "连写章数": "Auto-Write Chapters",
    "全书目标章数": "Target Total Chapters",
    "每章字数（正文）": "Words per Chapter",
    "默认 1800 · 最少 800 · 勿填章数": "Default 1800 · Min 800 · Word count, not chapters",
    "自动定稿": "Auto-Finalize",
    "保存参数": "Save Parameters",
    "批量审查": "Batch Review",
    "从第": "From",
    "到第": "To",
    "章": "ch.",
    "区间审查": "Review Range",
    "全书审查": "Review Full Book",
    "全书重写": "Rewrite Full Book",
    "保留正文，按建议逐章重写；可跳过/停止。与下方「清空并重写」不同。":
      "Preserves prose and rewrites chapter by chapter using your notes; skippable & stoppable.",
    "续跑全书重写": "Resume Full Rewrite",
    "批量重写（清空）": "Batch Rewrite (Clear & Redo)",
    "解锁并重写该范围": "Unlock & Rewrite Range",
    "番茄规范约束写作；导出分章纯文本 + 检查清单。暂无官方上传 API。":
      "Exports chapter plain text and publishing checklist. No official upload API.",
    "发布检查清单": "Publish Checklist",
    "导出番茄发布包": "Export Publishing Pack",
    "手动快照": "Manual Snapshot",
    "导出 ZIP": "Export ZIP",
    "故事设定库 · 校验差异 / 兼容回填": "Story Bible · Diff & Backfill",
    "接口": "API Base URL",
    "密钥": "API Key",
    "写作模型": "Writing Model",
    "审校/定稿模型（可空）": "Review / Finalize Model (optional)",
    "可另选更稳的模型": "Optional stronger model for review",
    "温度 / tokens": "Temperature / Max Tokens",
    "获取模型": "Fetch Models",
    "已接线系统": "Wired System Catalog",
  };

  const PATTERNS = [
    [/^第\s*(\d+)\s*集$/, "Ep. $1"],
    [/^第\s*(\d+)\s*章$/, "Ch. $1"],
    [/^⚡\s*一键改写（(\d+)\s*项）$/, "⚡ One-Click Rewrite ($1 items)"],
    [/^(.+?)\s*\/\s*审校:(.+)$/, "$1 / Review: $2"],
    [/^画像\s*(\d+)\s*人$/, "Profiles: $1"],
    [/^观众\s*(\d+)\s*人$/, "Audience: $1"],
    [/^共\s*(\d+)\s*集$/, "$1 episodes"],
    [/^共\s*(\d+)\s*章$/, "$1 chapters"],
    [/^本地模型\s*(\d+)\s*\/\s*兜底\s*(\d+)$/, "Local LLM $1 / Fallback $2"],
  ];

  function detectLang() {
    try {
      const saved = localStorage.getItem(STORAGE_KEY);
      if (saved === "en" || saved === "zh") return saved;
    } catch (_) {}
    const nav =
      (typeof navigator !== "undefined" && (navigator.language || navigator.userLanguage)) || "";
    return /^zh\b/i.test(nav) ? "zh" : "en";
  }

  let currentLang = detectLang();
  const listeners = new Set();
  const origTextMap = new WeakMap();
  const origAttrMap = new WeakMap();
  let applying = false;
  let rafId = 0;

  function translateText(raw, enFallback) {
    if (typeof raw !== "string" || !raw) return raw;
    if (currentLang === "zh") return raw;
    const trimmed = raw.trim();
    if (!trimmed) return raw;
    let mapped = EN_DICT[trimmed];
    if (!mapped && typeof enFallback === "string" && enFallback) {
      mapped = enFallback;
    }
    if (!mapped) {
      for (let i = 0; i < PATTERNS.length; i++) {
        const [re, rep] = PATTERNS[i];
        if (re.test(trimmed)) {
          mapped = trimmed.replace(re, rep);
          break;
        }
      }
    }
    if (!mapped) return raw;
    const lead = raw.match(/^\s*/)[0];
    const trail = raw.match(/\s*$/)[0];
    return lead + mapped + trail;
  }

  function t(zhOrKey, enFallback) {
    return translateText(zhOrKey, enFallback);
  }

  function isSkippedNode(node) {
    let el = node && node.nodeType === 1 ? node : node && node.parentElement;
    while (el) {
      const tag = el.tagName;
      if (
        tag === "SCRIPT" ||
        tag === "STYLE" ||
        tag === "TEXTAREA" ||
        tag === "INPUT" ||
        tag === "PRE" ||
        tag === "CODE"
      ) {
        return true;
      }
      if (
        el.hasAttribute &&
        (el.hasAttribute("data-no-i18n") ||
          el.classList.contains("md-body") ||
          el.classList.contains("chapter-body") ||
          el.classList.contains("novel-text"))
      ) {
        return true;
      }
      el = el.parentElement;
    }
    return false;
  }

  function getAttrStore(el) {
    let store = origAttrMap.get(el);
    if (!store) {
      store = {};
      origAttrMap.set(el, store);
    }
    return store;
  }

  function applyAttr(el, attr, explicitKey) {
    const store = getAttrStore(el);
    if (!(attr in store)) {
      const initial = explicitKey || el.getAttribute(attr);
      if (initial) store[attr] = initial;
    }
    const orig = store[attr];
    if (!orig) return;
    const next = currentLang === "zh" ? orig : translateText(orig);
    if (el.getAttribute(attr) !== next) {
      el.setAttribute(attr, next);
    }
  }

  function applyDom(root) {
    if (typeof document === "undefined") return;
    const target = root || document.body;
    if (!target) return;
    applying = true;
    try {
      const els = target.querySelectorAll
        ? target.querySelectorAll(
            "[data-i18n], [data-i18n-placeholder], [data-i18n-title], [data-i18n-aria]"
          )
        : [];
      for (let i = 0; i < els.length; i++) {
        const el = els[i];
        const k = el.getAttribute("data-i18n");
        if (k) {
          const store = getAttrStore(el);
          if (!("__text" in store)) store.__text = k;
          const next = currentLang === "zh" ? store.__text : translateText(store.__text);
          if (el.textContent !== next) el.textContent = next;
        }
        const kp = el.getAttribute("data-i18n-placeholder");
        if (kp) applyAttr(el, "placeholder", kp);
        const kt = el.getAttribute("data-i18n-title");
        if (kt) applyAttr(el, "title", kt);
        const ka = el.getAttribute("data-i18n-aria");
        if (ka) applyAttr(el, "aria-label", ka);
      }

      const attrEls = target.querySelectorAll
        ? target.querySelectorAll("[title], [placeholder], [aria-label]")
        : [];
      for (let i = 0; i < attrEls.length; i++) {
        const el = attrEls[i];
        if (el.id === "lang-toggle" || el.hasAttribute("data-no-i18n")) continue;
        if (el.hasAttribute("title") && !el.hasAttribute("data-i18n-title")) {
          applyAttr(el, "title");
        }
        if (el.hasAttribute("placeholder") && !el.hasAttribute("data-i18n-placeholder")) {
          applyAttr(el, "placeholder");
        }
      }

      const walker = document.createTreeWalker(target, NodeFilter.SHOW_TEXT, null);
      let node;
      while ((node = walker.nextNode())) {
        if (isSkippedNode(node)) continue;
        const parent = node.parentElement;
        if (parent && (parent.id === "lang-toggle" || parent.hasAttribute("data-i18n"))) continue;
        const val = node.nodeValue;
        if (!val || !val.trim()) continue;
        let orig = origTextMap.get(node);
        if (orig === undefined) {
          if (EN_DICT[val.trim()] || PATTERNS.some(([re]) => re.test(val.trim()))) {
            orig = val;
            origTextMap.set(node, orig);
          } else {
            continue;
          }
        }
        const next = currentLang === "zh" ? orig : translateText(orig);
        if (node.nodeValue !== next) {
          node.nodeValue = next;
        }
      }
    } finally {
      applying = false;
    }
  }

  function syncChrome() {
    if (typeof document === "undefined") return;
    document.documentElement.lang = currentLang === "zh" ? "zh-CN" : "en";
    document.documentElement.dataset.lang = currentLang;
    document.title = currentLang === "zh" ? "妙笔生影" : "Miaobi Studio";
    const btn = document.getElementById("lang-toggle");
    if (btn) {
      btn.textContent = currentLang === "zh" ? "EN" : "中文";
      btn.setAttribute(
        "title",
        currentLang === "zh" ? "Switch to English" : "切换到中文"
      );
      btn.setAttribute(
        "aria-label",
        currentLang === "zh" ? "Switch language to English" : "切换界面语言为中文"
      );
      btn.setAttribute("aria-pressed", currentLang === "en" ? "true" : "false");
    }
  }

  function setLang(lang) {
    const next = lang === "zh" ? "zh" : "en";
    currentLang = next;
    try {
      localStorage.setItem(STORAGE_KEY, next);
    } catch (_) {}
    syncChrome();
    applyDom(typeof document !== "undefined" ? document.body : null);
    listeners.forEach((fn) => {
      try {
        fn(next);
      } catch (_) {}
    });
    if (typeof window !== "undefined" && typeof CustomEvent === "function") {
      window.dispatchEvent(new CustomEvent("miaobi:langchange", { detail: { lang: next } }));
    }
    return next;
  }

  function toggleLang() {
    return setLang(currentLang === "zh" ? "en" : "zh");
  }

  function onChange(fn) {
    if (typeof fn === "function") listeners.add(fn);
    return () => listeners.delete(fn);
  }

  function scheduleApply() {
    if (applying || rafId) return;
    if (typeof requestAnimationFrame === "function") {
      rafId = requestAnimationFrame(() => {
        rafId = 0;
        applyDom(document.body);
      });
    } else {
      applyDom(document.body);
    }
  }

  function initObserver() {
    if (typeof document === "undefined" || typeof MutationObserver === "undefined") return;
    if (!document.body) return;
    const obs = new MutationObserver(() => {
      if (!applying && currentLang === "en") scheduleApply();
    });
    obs.observe(document.body, { childList: true, subtree: true });
  }

  const api = {
    getLang: () => currentLang,
    setLang,
    toggleLang,
    t,
    applyDom,
    onChange,
    dict: EN_DICT,
  };

  if (typeof window !== "undefined") {
    window.I18N = api;
  } else if (typeof globalThis !== "undefined") {
    globalThis.I18N = api;
  }

  if (typeof document !== "undefined") {
    syncChrome();
    const boot = () => {
      syncChrome();
      applyDom(document.body);
      initObserver();
    };
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", boot, { once: true });
    } else {
      boot();
    }
  }
})();

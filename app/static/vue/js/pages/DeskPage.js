import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { api, waitJob, assetUrl } from "../api.js";
import Modal from "../components/Modal.js";

const TABS = [
  { id: "status", label: "书况" },
  { id: "idea", label: "创意" },
  { id: "arch", label: "设定/框架" },
  { id: "plan", label: "大纲" },
  { id: "text", label: "写作" },
  { id: "memory", label: "记忆" },
];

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
]);

function pretty(v) {
  if (v == null) return "";
  if (typeof v === "string") return v;
  try {
    return JSON.stringify(v, null, 2);
  } catch (_) {
    return String(v);
  }
}

/** 与后端 quality.count_chars 同源：strip 后长度；有正文时不信过期 stub.chars */
function countChars(text) {
  return String(text || "").trim().length;
}

function chapterBody(ch) {
  return String(ch?.text || ch?.draft || "");
}

function chapterChars(ch) {
  if (!ch) return 0;
  const body = countChars(chapterBody(ch));
  if (body > 0) return body;
  const n = Number(ch.chars);
  return Number.isFinite(n) && n > 0 ? n : 0;
}

export default {
  name: "DeskPage",
  components: { Modal },
  props: {
    toast: { type: Function, default: null },
  },
  emits: ["busy", "title"],
  setup(props, { emit }) {
    const route = useRoute();
    const router = useRouter();
    const novelId = computed(() => String(route.params.id || ""));
    const novel = ref(null);
    const tab = ref(String(route.query.tab || "status"));
    const selectedChapter = ref(null);
    const editTitle = ref("");
    const editText = ref("");
    const note = ref("");
    const ideaNote = ref("");
    const bookTitle = ref("");
    const busy = ref(false);
    const pollTimer = ref(null);
    const streamLines = ref([]);

    const prefs = ref({
      outline_count: 1,
      auto_count: 3,
      book_chapters: 20,
      words_per_chapter: 1800,
      auto_commit: false,
      review_from: 1,
      review_to: 20,
      rewrite_from: 8,
      rewrite_to: 15,
    });
    const modal = ref(""); // prefs | batch | publish | reader
    const readerBody = ref("");
    const readerTitle = ref("");
    const readerMeta = ref("");
    const readerChapter = ref(null);

    const meta = computed(() => novel.value?.meta || {});
    const chapters = computed(() => novel.value?.chapters || []);
    const run = computed(() => novel.value?.run || {});
    const isShort = computed(() => meta.value.format === "short_story");
    const chapter = computed(() =>
      chapters.value.find((c) => Number(c.number) === Number(selectedChapter.value)) || null
    );
    const cover = computed(() =>
      novel.value?.video?.cover ? assetUrl(novelId.value, novel.value.video.cover) : ""
    );

    const jobPct = computed(() => {
      const r = run.value;
      const goal = Number(r.goal_chapters || 0);
      const done = Number(r.done || 0);
      if (goal > 0) return Math.min(100, Math.round((Math.min(done, goal) / goal) * 100));
      return r.job_alive ? 12 : 0;
    });
    const taskShow = computed(
      () => !!run.value.job_alive || run.value.status === "running" || run.value.status === "error"
    );

    function tip(t, k = "") {
      props.toast?.(t, k);
    }
    function setBusy(on) {
      busy.value = !!on;
      emit("busy", !!on);
    }

    async function load() {
      if (!novelId.value) return;
      novel.value = await api(`/api/novels/${novelId.value}`);
      bookTitle.value = novel.value?.meta?.title || "";
      emit("title", bookTitle.value || "写作中");
      if (!selectedChapter.value && chapters.value.length) {
        const last = [...chapters.value].reverse().find((c) => c.text || c.draft) || chapters.value[0];
        selectedChapter.value = last.number;
      }
      syncEditor();
    }

    function syncEditor() {
      const ch = chapter.value;
      editTitle.value = ch?.title || "";
      editText.value = ch?.text || ch?.draft || "";
    }

    function setTab(id) {
      tab.value = id;
      router.replace({ name: "desk", params: { id: novelId.value }, query: { tab: id } });
    }

    async function openChapterModal(n) {
      const num = Number(n);
      selectedChapter.value = num;
      let ch = chapters.value.find((c) => Number(c.number) === num) || null;
      // 列表可能仍带旧 stub；bundle 拉真实正文再核对字数
      try {
        const bundle = await api(`/api/novels/${novelId.value}/chapters/${num}/bundle`);
        if (bundle?.chapter) {
          ch = { ...(ch || {}), ...bundle.chapter };
          const list = [...(novel.value.chapters || [])];
          const idx = list.findIndex((c) => Number(c.number) === num);
          if (idx >= 0) list[idx] = { ...list[idx], ...ch, chars: chapterChars(ch) };
          else list.push({ ...ch, chars: chapterChars(ch) });
          novel.value = { ...novel.value, chapters: list.sort((a, b) => a.number - b.number) };
        }
      } catch (_) {
        /* keep stub */
      }
      const body = chapterBody(ch).trim();
      const chars = chapterChars(ch);
      readerChapter.value = ch;
      readerTitle.value = `第${num}章 · ${ch?.title || editTitle.value || "未命名"}`;
      readerMeta.value = body
        ? `正文 ${chars} 字 · 状态 ${ch?.status || "—"}`
        : `尚无正文 · 状态 ${ch?.status || "—"}`;
      readerBody.value = body || "（本章还没有正文）";
      modal.value = "reader";
      syncEditor();
    }

    function selectChapter(n) {
      openChapterModal(n);
    }

    function editFromReader() {
      modal.value = "";
      setTab("text");
      syncEditor();
    }

    async function saveText() {
      if (!chapter.value) return;
      novel.value = await api(`/api/novels/${novelId.value}`, {
        method: "PUT",
        body: JSON.stringify({
          chapter_number: chapter.value.number,
          chapter_title: editTitle.value,
          chapter_text: editText.value,
        }),
      });
      tip("正文已保存", "ok");
    }

    async function saveTitle(ai = false) {
      const out = await api(`/api/novels/${novelId.value}/title`, {
        method: "POST",
        body: JSON.stringify(ai ? { ai: true, apply: true } : { title: bookTitle.value }),
      });
      if (out?.novel) novel.value = out.novel;
      else await load();
      bookTitle.value = novel.value?.meta?.title || out?.title || bookTitle.value;
      emit("title", bookTitle.value);
      tip(ai ? "AI 已改名" : "书名已保存", "ok");
    }

    const toolbar = computed(() => {
      const short = isShort.value;
      const map = {
        status: short
          ? [
              ["分析创意", "idea"],
              ["刷新设定", "short-plan"],
              ["一键写短篇", "shortstory"],
              ["全书审校", "review-book"],
              ["导出MD", "export"],
            ]
          : [
              ["分析创意", "idea"],
              ["生成架构", "architecture"],
              ["续细纲", "outlines"],
              ["一键写完全书", "writebook"],
              ["全书审校", "review-book"],
              ["导出MD", "export"],
            ],
        idea: short
          ? [["分析创意", "idea"], ["刷新设定", "short-plan"], ["一键写短篇", "shortstory"]]
          : [["分析创意", "idea"], ["生成架构", "architecture"], ["一键写完全书", "writebook"]],
        arch: short
          ? [
              ["生成/刷新框架", "architecture"],
              ["刷新设定", "short-plan"],
              ["按目标刷新分章", "short-expand"],
            ]
          : [
              ["生成/刷新框架", "architecture"],
              ["分析创意", "idea"],
              ["下一卷", "volume"],
              ["一键写完全书", "writebook"],
            ],
        plan: short
          ? [
              ["续细纲", "outlines"],
              ["按目标刷新分章", "short-expand"],
              ["生成本章正文", "draft"],
              ["一键写短篇", "shortstory"],
            ]
          : [
              ["续细纲", "outlines"],
              ["下一卷", "volume"],
              ["下一弧", "arc"],
              ["生成本章正文", "draft"],
              ["一键写完全书", "writebook"],
            ],
        text: short
          ? [
              ["生成", "draft"],
              ["重写", "iterate"],
              ["审查", "review"],
              ["改写", "revise"],
              ["定稿", "commit"],
              ["解锁", "unlock"],
              ["章节阅读", "read-chapter"],
              ["一键写短篇", "shortstory"],
            ]
          : [
              ["生成", "draft"],
              ["重写", "iterate"],
              ["审查", "review"],
              ["改写", "revise"],
              ["章节阅读", "read-chapter"],
              ["自动下一章", "auto"],
              ["连写多章", "autorun"],
              ["一键写完全书", "writebook"],
              ["定稿", "commit"],
              ["解锁", "unlock"],
            ],
        memory: [
          ["定稿刷新记忆", "commit"],
          short ? ["刷新短篇设定", "short-plan"] : ["生成/刷新框架", "architecture"],
          ["导出MD", "export"],
        ],
      };
      return map[tab.value] || map.status;
    });

    function primaryAct(act) {
      const set = new Set([
        "idea",
        "architecture",
        "short-plan",
        "short-expand",
        "outlines",
        "draft",
        "iterate",
        "commit",
        "auto",
        "autorun",
        "writebook",
        "writebook-resume",
        "volume",
        "arc",
      ]);
      return set.has(act);
    }

    /** 工具栏分行：本章动作 / 全书与导出，避免一排挤满 */
    const toolbarGroups = computed(() => {
      const chapterActs = new Set([
        "draft",
        "iterate",
        "review",
        "revise",
        "commit",
        "unlock",
        "read-chapter",
        "idea",
        "architecture",
        "short-plan",
        "short-expand",
        "outlines",
        "volume",
        "arc",
      ]);
      const items = toolbar.value || [];
      const main = items.filter(([, act]) => chapterActs.has(act));
      const more = items.filter(([, act]) => !chapterActs.has(act));
      const groups = [];
      if (main.length) groups.push({ id: "main", label: tab.value === "text" ? "本章" : "本页", items: main });
      if (more.length) groups.push({ id: "more", label: "全书 / 导出", items: more });
      if (!groups.length && items.length) groups.push({ id: "all", label: "", items });
      return groups;
    });

    async function runAction(act) {
      if (!novel.value) return tip("先打开一本书", "err");
      if (act === "read-chapter") {
        if (!chapter.value) return tip("请先选一章", "err");
        await openChapterModal(chapter.value.number);
        return;
      }
      if (act === "export") {
        window.open(`/api/novels/${novelId.value}/export`, "_blank");
        tip("已开始导出 Markdown", "ok");
        return;
      }
      if (act === "fanqie") {
        setBusy(true);
        try {
          await api(`/api/novels/${novelId.value}/fanqie/export`, { method: "POST" });
          window.open(`/api/novels/${novelId.value}/fanqie/export.zip`, "_blank");
          await load();
          tip("番茄发布包已导出", "ok");
        } catch (e) {
          tip(e.message, "err");
        } finally {
          setBusy(false);
        }
        return;
      }

      const ch = chapter.value;
      const n = note.value;
      const p = prefs.value;
      const map = {
        idea: ["分析创意", `/api/novels/${novelId.value}/idea`, { note: ideaNote.value.trim() }],
        architecture: ["生成/刷新框架", `/api/novels/${novelId.value}/architecture`, {}],
        "short-plan": ["刷新短篇设定", `/api/novels/${novelId.value}/short-plan`, {}],
        "short-expand": ["按目标刷新分章", `/api/novels/${novelId.value}/short-expand`, {}],
        volume: ["生成下一卷", `/api/novels/${novelId.value}/volume`, {}],
        arc: ["生成下一弧", `/api/novels/${novelId.value}/arc`, {}],
        outlines: [
          "续写细纲",
          `/api/novels/${novelId.value}/outlines`,
          { count: Number(p.outline_count) || 1 },
        ],
        draft: ch && ["生成正文", `/api/novels/${novelId.value}/chapters/${ch.number}/draft`, {}],
        review: ch && ["审查", `/api/novels/${novelId.value}/chapters/${ch.number}/review`, {}],
        revise: ch && [
          "改写",
          `/api/novels/${novelId.value}/chapters/${ch.number}/revise`,
          { note: n },
        ],
        iterate: ch && [
          "重写",
          `/api/novels/${novelId.value}/chapters/${ch.number}/iterate`,
          { note: n, rounds: 4 },
        ],
        commit: ch && ["定稿", `/api/novels/${novelId.value}/chapters/${ch.number}/commit`, {}],
        unlock: ch && ["解锁", `/api/novels/${novelId.value}/chapters/${ch.number}/unlock`, {}],
        auto: [
          "自动下一章",
          `/api/novels/${novelId.value}/auto-next`,
          { note: n, auto_commit: !!p.auto_commit, outline_count: 1 },
        ],
        autorun: [
          "连写多章",
          `/api/novels/${novelId.value}/auto-run`,
          {
            count: Number(p.auto_count) || 3,
            note: n,
            auto_commit: !!p.auto_commit,
            outline_count: 1,
            resume: false,
          },
        ],
        resume: [
          "从断点继续",
          `/api/novels/${novelId.value}/auto-run`,
          {
            count: Number(p.auto_count) || 3,
            note: n,
            auto_commit: !!p.auto_commit,
            outline_count: 1,
            resume: true,
          },
        ],
        writebook: [
          "一键写完全书",
          `/api/novels/${novelId.value}/write-book`,
          {
            target_chapters: Math.max(
              Number(p.book_chapters) || 20,
              chapters.value.filter((c) => c.status === "committed").length + 1
            ),
            note: n,
            auto_commit: true,
            outline_count: 1,
            resume: false,
          },
        ],
        "writebook-resume": [
          "继续写下一章",
          `/api/novels/${novelId.value}/write-book`,
          {
            target_chapters: Math.max(
              Number(p.book_chapters) || 20,
              chapters.value.filter((c) => c.status === "committed").length + 1
            ),
            note: n,
            auto_commit: true,
            outline_count: 1,
            resume: true,
          },
        ],
        shortstory: ["一键写短篇", `/api/novels/${novelId.value}/short-story`, { note: n, auto_commit: true }],
        "review-book": [
          "全书审校",
          `/api/novels/${novelId.value}/review-range`,
          { auto_fix: true, fix_rounds: 2, recheck: true },
        ],
        "rewrite-all": [
          "全书重写",
          `/api/novels/${novelId.value}/rewrite-all`,
          { note: n, resume: false, soft_skip: true, rounds: 2 },
        ],
        "rewrite-all-resume": [
          "续跑全书重写",
          `/api/novels/${novelId.value}/rewrite-all`,
          { note: n, resume: true, soft_skip: true, rounds: 2 },
        ],
        "review-range": [
          "区间审校",
          `/api/novels/${novelId.value}/review-range`,
          {
            start: Number(p.review_from) || 1,
            end: Number(p.review_to) || 1,
            auto_fix: true,
            fix_rounds: 2,
            recheck: true,
          },
        ],
      };
      const spec = map[act];
      if (!spec) return tip("先选一章", "err");
      if (act === "iterate" && !n.trim()) return tip("「重写」需填写建议", "err");
      if (act === "rewrite-all" && !confirm("将对有正文的章节逐章重写，可随时停止。继续？")) return;

      setBusy(true);
      tip(spec[0] + "…");
      streamLines.value = [];
      try {
        novel.value = await api(spec[1], {
          method: "POST",
          body: JSON.stringify(spec[2] || {}),
        });
        if (LONG_ACTS.has(act)) {
          tip(spec[0] + "已开始", "ok");
          await waitJob(novelId.value);
          await load();
        } else {
          await load();
        }
        const drafted = [...chapters.value].reverse().find((c) => c.text || c.draft);
        if (
          drafted &&
          ["draft", "review", "revise", "iterate", "auto", "autorun", "resume", "writebook", "shortstory", "commit"].includes(
            act
          )
        ) {
          selectedChapter.value = drafted.number;
          if (act !== "commit") setTab("text");
        }
        if (act === "idea") setTab("idea");
        else if (act === "architecture" || act === "short-plan") setTab("arch");
        else if (["short-expand", "outlines", "volume", "arc"].includes(act)) setTab("plan");
        tip(spec[0] + "完成", "ok");
      } catch (e) {
        tip(e.message, "err");
        await load().catch(() => {});
      } finally {
        setBusy(false);
      }
    }

    async function jobControl(action) {
      try {
        await api(`/api/novels/${novelId.value}/job-control`, {
          method: "POST",
          body: JSON.stringify({ action }),
        });
        await load();
        tip(`已${action}`, "ok");
      } catch (e) {
        tip(e.message, "err");
      }
    }

    async function openVideo() {
      await api(`/api/novels/${novelId.value}/video/open`, { method: "POST", body: "{}" }).catch(() => {});
      router.push({ name: "video-purify", params: { id: novelId.value } });
    }

    async function batchRewriteClear() {
      if (!confirm(`将清空并重写第 ${prefs.value.rewrite_from}-${prefs.value.rewrite_to} 章。继续？`)) return;
      modal.value = "";
      setBusy(true);
      try {
        await api(`/api/novels/${novelId.value}/rewrite-range`, {
          method: "POST",
          body: JSON.stringify({
            start: Number(prefs.value.rewrite_from) || 1,
            end: Number(prefs.value.rewrite_to) || 1,
            note: note.value,
            auto_commit: true,
          }),
        });
        await waitJob(novelId.value);
        await load();
        tip("批量重写结束", "ok");
      } catch (e) {
        tip(e.message, "err");
      } finally {
        setBusy(false);
      }
    }

    async function snapshot() {
      const snap = await api(`/api/novels/${novelId.value}/snapshot`, { method: "POST" });
      tip(`快照：${snap.snapshot}`, "ok");
    }

    const statusText = computed(() => {
      const n = novel.value;
      if (!n) return "";
      const committed = chapters.value.filter((c) => c.status === "committed").length;
      return `${isShort.value ? "短篇" : "连载"} · ${committed}/${chapters.value.length} 定稿 · ${run.value.status || "idle"}`;
    });

    const ideaJson = computed(() => pretty(novel.value?.idea || novel.value?.short_story || {}));
    const archJson = computed(() => pretty(novel.value?.architecture || {}));
    const planJson = computed(() => {
      const vols = novel.value?.volumes || [];
      const arcs = novel.value?.arcs || [];
      const outlines = chapters.value.map((c) => ({
        number: c.number,
        title: c.title,
        outline: c.outline,
        status: c.status,
      }));
      return pretty({ volumes: vols.slice(-3), arcs: arcs.slice(-3), chapters: outlines });
    });
    const memoryJson = computed(() => pretty(novel.value?.memory || {}));
    const statusBlocks = computed(() => {
      const mem = novel.value?.memory || {};
      return {
        topic: meta.value.topic || "",
        chars: (mem.characters || []).slice(0, 8),
        facts: (mem.world_facts || []).slice(0, 8),
        hooks: (mem.foreshadowing || []).slice(0, 8),
        br: novel.value?.batch_review || null,
      };
    });

    watch(
      () => route.params.id,
      async (id) => {
        if (!id) return;
        selectedChapter.value = null;
        await load().catch((e) => tip(e.message, "err"));
      }
    );
    watch(
      () => route.query.tab,
      (t) => {
        if (t && String(t) !== tab.value) tab.value = String(t);
      }
    );
    watch(chapter, syncEditor);

    onMounted(async () => {
      try {
        const s = await api("/api/settings");
        prefs.value = {
          ...prefs.value,
          outline_count: s.outline_count ?? 1,
          auto_count: s.auto_count ?? 3,
          book_chapters: s.book_chapters ?? 20,
          words_per_chapter: s.words_per_chapter ?? 1800,
          auto_commit: !!s.auto_commit,
        };
      } catch (_) {}
      await load().catch((e) => tip(e.message, "err"));
      pollTimer.value = setInterval(() => {
        if (busy.value || run.value.job_alive) load().catch(() => {});
      }, 4000);
    });
    onUnmounted(() => {
      if (pollTimer.value) clearInterval(pollTimer.value);
    });

    async function savePrefs() {
      try {
        await api("/api/settings", {
          method: "PUT",
          body: JSON.stringify({
            ...(await api("/api/settings")),
            outline_count: Number(prefs.value.outline_count) || 1,
            auto_count: Number(prefs.value.auto_count) || 3,
            book_chapters: Number(prefs.value.book_chapters) || 20,
            words_per_chapter: Number(prefs.value.words_per_chapter) || 1800,
            auto_commit: !!prefs.value.auto_commit,
          }),
        });
        tip("写作参数已保存", "ok");
        modal.value = "";
      } catch (e) {
        tip(e.message, "err");
      }
    }

    return {
      TABS,
      novelId,
      novel,
      tab,
      setTab,
      chapters,
      selectedChapter,
      selectChapter,
      editTitle,
      editText,
      note,
      ideaNote,
      bookTitle,
      busy,
      meta,
      cover,
      run,
      jobPct,
      taskShow,
      chapter,
      toolbar,
      toolbarGroups,
      primaryAct,
      runAction,
      pretty,
      jobControl,
      saveText,
      saveTitle,
      openVideo,
      statusText,
      ideaJson,
      archJson,
      planJson,
      memoryJson,
      statusBlocks,
      prefs,
      modal,
      readerBody,
      readerTitle,
      batchRewriteClear,
      snapshot,
      savePrefs,
      chapterChars,
      editFromReader,
      readerMeta,
      goHome: () => router.push({ name: "home" }),
    };
  },
  template: `
  <div id="desk" class="open vue-desk">
    <aside id="nav">
      <button type="button" class="ghost back-btn" @click="goHome">← 回对话</button>
      <div class="book-head">
        <div class="panel-title">当前书</div>
        <div v-if="cover" class="book-cover-wrap">
          <img :src="cover" alt="封面" />
        </div>
        <strong>{{ bookTitle || '未命名' }}</strong>
        <div class="book-title-edit">
          <input v-model="bookTitle" maxlength="40" placeholder="书名" />
          <div class="row book-title-actions">
            <button type="button" class="ghost" @click="saveTitle(false)">保存书名</button>
            <button type="button" class="ghost" @click="saveTitle(true)">AI改名</button>
          </div>
        </div>
        <p class="muted book-run-status" :class="{ 'is-error': run.status === 'error' }">{{ statusText }}</p>
        <div class="row" style="margin-top:8px;gap:8px;flex-wrap:wrap">
          <button type="button" class="primary" :disabled="busy" @click="openVideo">视频工作室</button>
        </div>
      </div>
      <div class="panel-title">章节</div>
      <div id="chapter-list" class="stack chapter-stack">
        <button
          v-for="c in chapters"
          :key="c.number"
          type="button"
          class="chapter-item"
          :class="{ on: Number(selectedChapter) === Number(c.number) }"
          @click="selectChapter(c.number)"
        >
          <strong>第{{ c.number }}章 {{ c.title || '' }}</strong>
          <span class="muted">{{ c.status || '—' }} · {{ chapterChars(c) }}字</span>
        </button>
        <p v-if="!chapters.length" class="empty">尚无章节</p>
      </div>
    </aside>

    <section class="workspace">
      <div class="workspace-chrome">
        <div class="tabs">
          <button v-for="t in TABS" :key="t.id" type="button" :class="{ on: tab === t.id }" @click="setTab(t.id)">{{ t.label }}</button>
        </div>
        <div class="toolbar-groups">
          <div v-for="g in toolbarGroups" :key="g.id" class="toolbar-group">
            <span v-if="g.label" class="toolbar-group-label">{{ g.label }}</span>
            <div class="toolbar">
              <button
                v-for="[label, act] in g.items"
                :key="act"
                type="button"
                :class="primaryAct(act) ? 'primary' : 'ghost'"
                :disabled="busy"
                @click="runAction(act)"
              >{{ label }}</button>
            </div>
          </div>
        </div>
        <div
          v-if="taskShow"
          class="task-progress task-progress-compact"
          :class="{ 'is-error': run.status === 'error', 'is-running': run.status === 'running' || run.job_alive }"
        >
          <div class="task-progress-toggle-main" style="display:flex;justify-content:space-between;gap:8px">
            <strong>{{ run.message || run.step || '任务进度' }}</strong>
            <span>{{ jobPct }}% · {{ run.done || 0 }}/{{ run.goal_chapters || '—' }}</span>
          </div>
          <div class="task-progress-bar"><i :style="{ width: jobPct + '%' }"></i></div>
          <div class="task-controls row" style="gap:8px;margin-top:10px;flex-wrap:wrap">
            <button type="button" class="ghost" @click="jobControl('pause')">暂停</button>
            <button type="button" class="ghost" @click="jobControl('resume')">继续</button>
            <button type="button" class="ghost" @click="jobControl('skip')">跳过</button>
            <button type="button" class="ghost" @click="jobControl('stop')">停止</button>
          </div>
        </div>
      </div>

      <div id="panel" class="panel-scroll">
        <template v-if="tab === 'status'">
          <div class="section-h">书况</div>
          <p class="muted">{{ statusBlocks.topic || '主题待定' }}</p>
          <div class="section-h">人物快照</div>
          <pre>{{ statusBlocks.chars.length ? prettyList(statusBlocks.chars) : '生成架构后出现' }}</pre>
          <div class="section-h">世界事实</div>
          <pre>{{ statusBlocks.facts.length ? joinLines(statusBlocks.facts) : '—' }}</pre>
          <div class="section-h">伏笔</div>
          <pre>{{ statusBlocks.hooks.length ? prettyList(statusBlocks.hooks) : '—' }}</pre>
          <template v-if="statusBlocks.br">
            <div class="section-h">最近全书审校</div>
            <pre>{{ statusBlocks.br.fix_log_markdown || (statusBlocks.br.summary && statusBlocks.br.summary.markdown) || pretty(statusBlocks.br) }}</pre>
          </template>
        </template>
        <template v-else-if="tab === 'idea'">
          <label>创意备注</label>
          <textarea v-model="ideaNote" placeholder="可选：补充题材/受众偏好"></textarea>
          <div class="section-h">创意 JSON</div>
          <pre class="panel-pre">{{ ideaJson }}</pre>
        </template>
        <template v-else-if="tab === 'arch'">
          <div class="section-h">设定 / 框架</div>
          <pre class="panel-pre">{{ archJson }}</pre>
        </template>
        <template v-else-if="tab === 'plan'">
          <div class="section-h">大纲 / 卷弧 / 细纲</div>
          <pre class="panel-pre">{{ planJson }}</pre>
        </template>
        <template v-else-if="tab === 'text'">
          <div v-if="!chapter" class="empty">左侧选一章开始写作</div>
          <template v-else>
            <label>标题</label>
            <input v-model="editTitle" />
            <label>正文</label>
            <textarea v-model="editText" class="chapter-editor" rows="18"></textarea>
            <div class="row" style="margin-top:8px;gap:8px">
              <button type="button" class="primary" :disabled="busy" @click="saveText">保存正文</button>
            </div>
          </template>
        </template>
        <template v-else-if="tab === 'memory'">
          <div class="section-h">记忆</div>
          <pre class="panel-pre">{{ memoryJson }}</pre>
        </template>
      </div>
    </section>

    <aside id="context">
      <div class="context-block controls write-prefs-block">
        <div class="panel-title">本页工具</div>
        <p class="muted write-page-hint">分页切换书况/创意/设定/大纲/写作；批量与参数进弹框。</p>
        <div class="write-tool-jumps">
          <button type="button" class="ghost" @click="modal='prefs'">写作参数</button>
          <button type="button" class="ghost" @click="modal='batch'">批量审查/重写</button>
          <button type="button" class="ghost" @click="modal='publish'">发布/导出</button>
        </div>
        <label>改写/重写建议</label>
        <textarea v-model="note" class="note-box" placeholder="例如：反转再藏深一点"></textarea>
      </div>
      <div class="context-block">
        <div class="panel-title">现场摘要</div>
        <div class="stack context-stack">
          <div class="info-block"><strong>主题</strong><div class="muted">{{ meta.topic || '—' }}</div></div>
          <div class="info-block"><strong>当前章</strong><div class="muted">{{ chapter ? ('第'+chapter.number+'章 '+ (chapter.title||'') +' · '+ chapter.status) : '未选章' }}</div></div>
          <div class="info-block"><strong>运行</strong><div class="muted">{{ run.status || 'idle' }} · {{ run.message || run.step || '' }}</div></div>
        </div>
      </div>
    </aside>

    <Modal :open="modal==='prefs'" title="写作参数" @close="modal=''">
      <div class="write-prefs modal-prefs">
        <label>续细纲（章）<input v-model.number="prefs.outline_count" type="number" min="1" max="10" /></label>
        <label>连写章数<input v-model.number="prefs.auto_count" type="number" min="1" max="10" /></label>
        <label>全书目标章数<input v-model.number="prefs.book_chapters" type="number" min="1" max="5000" /></label>
        <label>每章字数<input v-model.number="prefs.words_per_chapter" type="number" min="800" max="5000" step="100" /></label>
        <label class="check-row"><input v-model="prefs.auto_commit" type="checkbox" /> 自动定稿</label>
      </div>
      <template #footer>
        <button type="button" class="primary" @click="savePrefs">保存参数</button>
        <button type="button" class="ghost" @click="modal=''">取消</button>
      </template>
    </Modal>

    <Modal :open="modal==='batch'" title="批量审查 / 重写" @close="modal=''">
      <div class="rewrite-box">
        <div class="panel-title">批量审查</div>
        <div class="rewrite-row">
          <label>从第</label><input v-model.number="prefs.review_from" type="number" min="1" />
          <label>到第</label><input v-model.number="prefs.review_to" type="number" min="1" />
        </div>
        <div class="row" style="margin-top:8px;gap:8px;flex-wrap:wrap">
          <button type="button" class="ghost" @click="modal=''; runAction('review-range')">区间审查</button>
          <button type="button" class="ghost" @click="modal=''; runAction('review-book')">全书审查</button>
        </div>
        <div class="panel-title" style="margin-top:14px">全书重写</div>
        <div class="row" style="gap:8px;flex-wrap:wrap">
          <button type="button" class="primary" @click="modal=''; runAction('rewrite-all')">全书重写</button>
          <button type="button" class="ghost" @click="modal=''; runAction('rewrite-all-resume')">续跑全书重写</button>
        </div>
        <div class="panel-title" style="margin-top:14px">批量重写（清空）</div>
        <div class="rewrite-row">
          <label>从第</label><input v-model.number="prefs.rewrite_from" type="number" min="1" />
          <label>到第</label><input v-model.number="prefs.rewrite_to" type="number" min="1" />
        </div>
        <button type="button" class="ghost" style="margin-top:8px" @click="batchRewriteClear">解锁并重写该范围</button>
      </div>
    </Modal>

    <Modal :open="modal==='publish'" title="发布 / 导出" @close="modal=''">
      <p class="muted">番茄规范约束写作；导出分章纯文本。暂无官方上传 API。</p>
      <div class="row" style="gap:8px;flex-wrap:wrap;margin-top:8px">
        <button type="button" class="ghost" @click="runAction('fanqie')">导出番茄发布包</button>
        <button type="button" class="ghost" @click="snapshot">手动快照</button>
        <button type="button" class="ghost" @click="windowOpenZip">导出 ZIP</button>
        <button type="button" class="ghost" @click="runAction('export')">导出 MD</button>
      </div>
    </Modal>

    <Modal :open="modal==='reader'" :title="readerTitle" wide @close="modal=''">
      <p class="muted chapter-reader-meta">{{ readerMeta }}</p>
      <pre class="chapter-reader-body">{{ readerBody }}</pre>
      <template #footer>
        <div class="modal-actions">
          <div class="modal-actions-secondary"></div>
          <div class="modal-actions-primary">
            <button type="button" class="ghost" @click="modal=''">关闭</button>
            <button type="button" class="primary" @click="editFromReader">在写作页编辑</button>
          </div>
        </div>
      </template>
    </Modal>
  </div>
  `,
  methods: {
    pretty,
    chapterChars,
    joinLines(arr) {
      return (arr || []).map((x) => (typeof x === "string" ? x : pretty(x))).join("\n");
    },
    prettyList(arr) {
      return (arr || [])
        .map((x) => (typeof x === "string" ? x : x.name ? `${x.name}：${x.state || x.why || ""}` : pretty(x)))
        .join("\n");
    },
    windowOpenZip() {
      window.open(`/api/novels/${this.novelId}/export.zip`, "_blank");
      this.modal = "";
    },
  },
};

import { createApp, computed, ref, watch, onMounted, onUnmounted } from "vue";
import { createRouter, createWebHashHistory } from "vue-router";
import { api, waitJob } from "./api.js";
import { PAGES, FLOW, flowState } from "./pipeline.js";
import PurifyPage from "./pages/PurifyPage.js";
import CastPage from "./pages/CastPage.js";
import AssetsPage from "./pages/AssetsPage.js";
import EpisodesPage from "./pages/EpisodesPage.js";
import ExportPage from "./pages/ExportPage.js";

function parseBoot() {
  const q = new URLSearchParams(location.search);
  const fromQ = q.get("id") || q.get("novel") || "";
  const hash = location.hash || "";
  const m = hash.match(/#\/book\/([a-zA-Z0-9]+)/);
  return fromQ || (m ? m[1] : "") || localStorage.getItem("videoVueNovelId") || "";
}

const idProps = (r) => ({ novelId: r.params.id });
const routes = [
  { path: "/", redirect: () => ({ path: `/book/${parseBoot() || "none"}/purify` }) },
  { path: "/book/:id/purify", name: "purify", component: PurifyPage, props: idProps },
  { path: "/book/:id/cast", name: "cast", component: CastPage, props: idProps },
  { path: "/book/:id/assets", name: "assets", component: AssetsPage, props: idProps },
  { path: "/book/:id/episodes", name: "episodes", component: EpisodesPage, props: idProps },
  { path: "/book/:id/export", name: "export", component: ExportPage, props: idProps },
];

const router = createRouter({
  history: createWebHashHistory(),
  routes,
});

const App = {
  name: "VideoStudioApp",
  setup() {
    const novelId = ref(parseBoot());
    const novel = ref(null);
    const video = ref(null);
    const busy = ref(false);
    const toast = ref({ text: "", kind: "" });
    const pollTimer = ref(null);
    const bootId = ref(novelId.value || "");

    const project = computed(() => video.value?.project || null);
    const progress = computed(() => video.value?.progress || {});
    const page = computed(() => router.currentRoute.value.name || "purify");
    const flow = computed(() => flowState(page.value, project.value));
    const pipePct = computed(() => Number(progress.value.pipeline_pct) || 0);
    const run = computed(() => novel.value?.run || {});
    const agentLine = computed(() => {
      const r = run.value;
      const p = progress.value;
      const agent = r.agent || p.current_agent || "";
      const skill = r.skill || p.current_skill || "";
      if (!agent && !r.message) return "";
      return [agent, skill ? String(skill).replace(/\.md$/, "") : "", r.message || ""]
        .filter(Boolean)
        .join(" · ");
    });
    const taskShow = computed(
      () =>
        busy.value ||
        !!run.value.job_alive ||
        ["purifying", "densifying", "crew", "queued", "running_queue"].includes(project.value?.status || "")
    );

    function setToast(text, kind = "") {
      toast.value = { text: String(text || "").slice(0, 220), kind };
    }

    async function loadNovel() {
      if (!novelId.value || novelId.value === "none") return;
      novel.value = await api(`/api/novels/${novelId.value}`);
    }

    async function loadVideo() {
      if (!novelId.value || novelId.value === "none") return;
      video.value = await api(`/api/novels/${novelId.value}/video`);
      if (!video.value?.exists) {
        await api(`/api/novels/${novelId.value}/video/open`, { method: "POST", body: "{}" });
        video.value = await api(`/api/novels/${novelId.value}/video`);
      }
    }

    async function refresh() {
      await Promise.all([loadNovel(), loadVideo()]);
    }

    function go(name) {
      if (!novelId.value || novelId.value === "none") return;
      router.push({ name, params: { id: novelId.value } });
    }

    async function runJob(label, path, body) {
      busy.value = true;
      setToast(`${label}…`);
      try {
        const data = await api(path, {
          method: "POST",
          body: JSON.stringify(body || {}),
        });
        if (data?.run || data?.job_alive !== undefined) {
          await waitJob(novelId.value);
        }
        await refresh();
        setToast(`${label}完成`, "ok");
        return data;
      } catch (e) {
        setToast(e.message || `${label}失败`, "err");
        throw e;
      } finally {
        busy.value = false;
        await refresh().catch(() => {});
      }
    }

    async function onPlan(p) {
      await api(`/api/novels/${novelId.value}/video/plan`, {
        method: "POST",
        body: JSON.stringify({ episode_count: p.episode_count, episode_min: p.episode_min }),
      });
      await refresh();
      setToast("规划已保存", "ok");
    }

    async function onOutline(p) {
      await onPlan(p);
      await runJob("分集规划", `/api/novels/${novelId.value}/video/director`, {
        episode_count: p.episode_count,
        episode_min: p.episode_min,
        note: p.note || "",
        parse_episodes: p.parse_episodes?.length ? p.parse_episodes : undefined,
      });
    }

    async function onDensify(p) {
      if (!p.parse_episodes?.length) {
        setToast("请先勾选解析集", "err");
        return;
      }
      await runJob("分片分析", `/api/novels/${novelId.value}/video/densify`, {
        parse_episodes: p.parse_episodes,
        note: p.note || "",
      });
    }

    async function onConfirm(p) {
      // 先切定妆路由，再跑确认（避免停在提纯）
      go("cast");
      await onPlan(p);
      await runJob("确认设定→定妆", `/api/novels/${novelId.value}/video/confirm`, {
        accepted: true,
        episode_count: p.episode_count,
        total_sec: p.episode_count * p.episode_min * 60,
        aspect: p.aspect,
        resolution: p.resolution,
        style: p.style,
        video_kind: p.video_kind,
        portrait_mode: p.portrait_mode,
        parse_episodes: p.parse_episodes?.length ? p.parse_episodes : undefined,
      });
      go("cast");
    }

    async function onCastRef(opts) {
      await runJob("定妆生图", `/api/novels/${novelId.value}/video/cast-ref`, {
        missing_only: !!opts?.missing_only,
        force: !!opts?.force,
        wait: false,
      });
    }

    async function onGenerate(ep) {
      await runJob(`生成第${ep}集`, `/api/novels/${novelId.value}/video/generate-episode`, {
        episode: ep,
        drain: true,
      });
    }

    async function onDrain() {
      await runJob("跑队列", `/api/novels/${novelId.value}/video/queue`, { drain: true, max_steps: 1 });
    }

    async function onExport() {
      await runJob("导出", `/api/novels/${novelId.value}/video/export`, {});
      window.open(`/api/novels/${novelId.value}/video/export.zip`, "_blank");
    }

    async function onHeal(ep) {
      await runJob(
        "修复片数",
        `/api/novels/${novelId.value}/video/heal-clips${ep ? `?ep=${ep}` : ""}`,
        {}
      );
    }

    async function boot() {
      const id = (bootId.value || "").trim();
      if (!id) {
        setToast("请输入小说 id", "err");
        return;
      }
      novelId.value = id;
      localStorage.setItem("videoVueNovelId", id);
      await refresh();
      go(page.value === "purify" ? "purify" : page.value);
      router.replace({ name: "purify", params: { id } });
    }

    watch(
      () => router.currentRoute.value.params.id,
      (id) => {
        if (id && id !== "none" && id !== novelId.value) {
          novelId.value = id;
          localStorage.setItem("videoVueNovelId", id);
          refresh().catch((e) => setToast(e.message, "err"));
        }
      }
    );

    onMounted(async () => {
      if (novelId.value && novelId.value !== "none") {
        try {
          await refresh();
          if (router.currentRoute.value.params.id !== novelId.value) {
            router.replace({ name: "purify", params: { id: novelId.value } });
          }
        } catch (e) {
          setToast(e.message || "加载失败", "err");
        }
      }
      pollTimer.value = setInterval(() => {
        if (taskShow.value || busy.value) refresh().catch(() => {});
      }, 4000);
    });
    onUnmounted(() => {
      if (pollTimer.value) clearInterval(pollTimer.value);
    });

    return {
      PAGES,
      FLOW,
      novelId,
      bootId,
      novel,
      project,
      progress,
      busy,
      toast,
      page,
      flow,
      pipePct,
      agentLine,
      taskShow,
      run,
      boot,
      go,
      onPlan,
      onOutline,
      onDensify,
      onConfirm,
      onCastRef,
      onGenerate,
      onDrain,
      onExport,
      onHeal,
      deskHref: computed(() => (novelId.value ? `/#/book/${novelId.value}` : "/")),
      classicHref: computed(() =>
        novelId.value ? `/#/book/${novelId.value}/video/purify` : "/"
      ),
      title: computed(() => novel.value?.meta?.title || novelId.value || "未选书"),
      metaLine: computed(() => {
        const r = project.value?.render || {};
        const n = project.value?.episode_count_target || project.value?.episode_count || "—";
        const clips = progress.value.clips_total || 0;
        return `${r.aspect || "16:9"} · ${r.style_label || r.style || "风格"} · ${n}集 · ${clips}片 · ${project.value?.status || "—"}`;
      }),
    };
  },
  template: `
  <div v-if="!novelId || novelId === 'none'" class="boot">
    <div class="boot-card">
      <h1>妙笔生影 · Vue 工作室</h1>
      <p class="page-lead">输入小说 id，或从书桌打开后带 ?id=</p>
      <label class="field">小说 ID
        <input v-model="bootId" placeholder="如 dc33e2ba6ab0" @keyup.enter="boot" />
      </label>
      <div class="row" style="margin-top:0.75rem">
        <button class="primary" @click="boot">进入工作室</button>
        <a href="/">回首页</a>
      </div>
      <p v-if="toast.text" class="toast" :class="toast.kind">{{ toast.text }}</p>
    </div>
  </div>
  <div v-else class="studio">
    <aside class="side">
      <a class="back" :href="deskHref">← 回书桌</a>
      <div>
        <p class="brand-name">妙笔生影</p>
        <p class="brand-sub">Vue 视频工作室</p>
      </div>
      <p class="book-title">{{ title }}</p>
      <p class="book-meta">{{ metaLine }}</p>
      <div class="side-label">进度</div>
      <div class="pipe-pct">
        <div class="track"><i :style="{ width: Math.max(0, Math.min(100, pipePct)) + '%' }"></i></div>
        <span>{{ Math.round(pipePct) || 0 }}%</span>
      </div>
      <ol class="pipe-steps">
        <li v-for="s in (progress.pipeline_steps || [])" :key="s.id" class="pipe-step" :class="'is-' + (s.state || 'todo')">
          <span class="pipe-mark">{{ s.state === 'done' ? '✓' : s.state === 'current' ? '●' : '○' }}</span>
          <span>{{ s.label }}</span>
        </li>
      </ol>
      <p v-if="agentLine" class="agent-chip">{{ agentLine }}</p>
      <div class="side-label">页面</div>
      <nav class="side-nav">
        <button v-for="p in PAGES" :key="p.id" type="button" :class="{ 'is-on': page === p.id }" @click="go(p.id)">{{ p.label }}</button>
      </nav>
      <a class="back" :href="classicHref" style="margin-top:0.5rem;font-size:0.8rem">经典工作室</a>
    </aside>
    <div class="main">
      <header class="top">
        <div class="top-brand">
          <strong>妙笔生影</strong>
          <span>一镜成影</span>
        </div>
        <nav class="top-nav">
          <button v-for="p in PAGES" :key="p.id" type="button" :class="{ 'is-on': page === p.id }" @click="go(p.id)">{{ p.label }}</button>
        </nav>
        <div class="toast" :class="toast.kind">{{ toast.text || (busy ? '进行中…' : '') }}</div>
      </header>
      <div class="taskbar" :class="{ hidden: !taskShow }">
        <div class="taskbar-h">
          <span>{{ run.message || agentLine || '视频任务' }}</span>
          <span>{{ Math.round(pipePct) || 0 }}%</span>
        </div>
        <div class="bar"><i :style="{ width: Math.max(4, Math.min(100, pipePct || 12)) + '%' }"></i></div>
        <p class="taskbar-meta">{{ project?.status || '—' }} · {{ progress.clips_done || 0 }}/{{ progress.clips_total || 0 }} 片</p>
      </div>
      <div class="panel">
        <ul class="flow-rail">
          <li v-for="s in flow" :key="s.id" :class="'is-' + s.state">{{ s.label }}</li>
        </ul>
        <router-view
          :novel-id="novelId"
          :project="project"
          :progress="progress"
          :busy="busy"
          @plan="onPlan"
          @outline="onOutline"
          @densify="onDensify"
          @confirm="onConfirm"
          @goto="go"
          @cast-ref="onCastRef"
          @generate="onGenerate"
          @drain="onDrain"
          @export="onExport"
          @heal="onHeal"
        />
      </div>
    </div>
  </div>
  `,
};

const app = createApp(App);
app.use(router);
app.mount("#app");

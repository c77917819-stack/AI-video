import { createApp, computed, onMounted, ref } from "vue";
import { createRouter, createWebHashHistory } from "vue-router";
import { api } from "./api.js";
import HomePage from "./pages/HomePage.js?v=20261203-genvideo";
import ShelfPage from "./pages/ShelfPage.js?v=20261203-genvideo";
import DeskPage from "./pages/DeskPage.js?v=20261203-genvideo";
import VideoShell from "./pages/VideoShell.js?v=20261203-genvideo";
import PurifyPage from "./pages/video/PurifyPage.js?v=20261203-genvideo";
import CastPage from "./pages/video/CastPage.js?v=20261203-genvideo";
import AssetsPage from "./pages/video/AssetsPage.js?v=20261203-genvideo";
import EpisodesPage from "./pages/video/EpisodesPage.js?v=20261203-genvideo";
import EpisodeDetailPage from "./pages/video/EpisodeDetailPage.js?v=20261203-genvideo";
import ExportPage from "./pages/video/ExportPage.js?v=20261203-genvideo";
import Modal from "./components/Modal.js?v=20261203-genvideo";

const idProps = (r) => ({ novelId: r.params.id });

const routes = [
  { path: "/", name: "home", component: HomePage },
  { path: "/shelf", name: "shelf", component: ShelfPage },
  { path: "/books", redirect: { name: "shelf" } },
  { path: "/book/:id", name: "desk", component: DeskPage, props: true },
  {
    path: "/book/:id/video",
    component: VideoShell,
    props: true,
    children: [
      { path: "", redirect: (to) => ({ name: "video-purify", params: { id: to.params.id } }) },
      { path: "purify", name: "video-purify", component: PurifyPage, props: idProps },
      { path: "cast", name: "video-cast", component: CastPage, props: idProps },
      { path: "assets", name: "video-assets", component: AssetsPage, props: idProps },
      { path: "episodes", name: "video-episodes", component: EpisodesPage, props: idProps },
      { path: "episodes/:ep", name: "video-episode", component: EpisodeDetailPage, props: idProps },
      { path: "export", name: "video-export", component: ExportPage, props: idProps },
    ],
  },
  // 兼容旧 Vue 工作室 hash：#/book/:id/purify
  { path: "/book/:id/purify", redirect: (to) => ({ name: "video-purify", params: { id: to.params.id } }) },
  { path: "/book/:id/cast", redirect: (to) => ({ name: "video-cast", params: { id: to.params.id } }) },
  { path: "/book/:id/assets", redirect: (to) => ({ name: "video-assets", params: { id: to.params.id } }) },
  { path: "/book/:id/episodes", redirect: (to) => ({ name: "video-episodes", params: { id: to.params.id } }) },
  {
    path: "/book/:id/episodes/:ep",
    redirect: (to) => ({ name: "video-episode", params: { id: to.params.id, ep: to.params.ep } }),
  },
  { path: "/book/:id/export", redirect: (to) => ({ name: "video-export", params: { id: to.params.id } }) },
];

const router = createRouter({
  history: createWebHashHistory(),
  routes,
});

const App = {
  name: "MiaobiApp",
  components: { Modal },
  setup() {
    const novels = ref([]);
    const busy = ref(false);
    const toast = ref({ text: "", kind: "" });
    const viewTag = ref("对话开书");
    const modelChip = ref("模型未连接");
    const modelChipState = ref("offline"); // online | offline | idle
    const settingsOpen = ref(false);
    const settings = ref({
      base_url: "http://127.0.0.1:11434/v1",
      api_key: "ollama",
      model: "",
      review_model: "",
      temperature: 0.8,
      max_tokens: 4096,
    });
    const modelList = ref([]);
    const systemCatalog = ref("加载中…");

    const routeName = computed(() => router.currentRoute.value.name || "home");
    const hideChrome = computed(() => {
      const path = String(router.currentRoute.value.path || "");
      const name = String(routeName.value || "");
      return name.startsWith("video-") || path.includes("/video");
    });

    function setToast(text, kind = "") {
      toast.value = { text: String(text || "").slice(0, 220), kind };
    }

    async function refreshBooks() {
      novels.value = (await api("/api/novels")) || [];
    }

    async function loadSettings() {
      settings.value = { ...settings.value, ...(await api("/api/settings")) };
      syncChip();
    }

    function syncChip(extra = {}) {
      if (extra.connected === false) {
        modelChip.value = extra.error ? `未连 · ${String(extra.error).slice(0, 40)}` : "模型未连接";
        modelChipState.value = "offline";
        return;
      }
      if (extra.connected === true) {
        const m = settings.value.model || "";
        modelChip.value = m ? `模型 ${m}` : "模型未选";
        modelChipState.value = m ? "online" : "idle";
        return;
      }
      const m = settings.value.model || "";
      modelChip.value = m ? `模型 ${m}` : "模型未选";
      modelChipState.value = m ? "idle" : "offline";
    }

    async function refreshModels() {
      try {
        await api("/api/settings", { method: "PUT", body: JSON.stringify(settings.value) });
      } catch (_) {}
      try {
        const models = await api("/api/models");
        const list = Array.isArray(models) ? models : models?.models || models?.data || [];
        modelList.value = list.map((m) => (typeof m === "string" ? m : m.id || m.name)).filter(Boolean);
        if (modelList.value[0] && !settings.value.model) {
          settings.value.model = modelList.value.find((x) => /novel-qwen/i.test(x)) || modelList.value[0];
        }
        syncChip({ connected: true });
        setToast(modelList.value.length ? "模型已连接" : "接口通了但无模型", modelList.value.length ? "ok" : "err");
      } catch (e) {
        syncChip({ connected: false, error: e.message });
        setToast(e.message, "err");
      }
    }

    async function saveSettings() {
      try {
        settings.value = await api("/api/settings", {
          method: "PUT",
          body: JSON.stringify(settings.value),
        });
        syncChip();
        setToast("设置已保存", "ok");
        settingsOpen.value = false;
      } catch (e) {
        setToast(e.message, "err");
      }
    }

    async function loadSystem() {
      try {
        const sys = await api("/api/system");
        systemCatalog.value = JSON.stringify(sys, null, 2);
      } catch (e) {
        systemCatalog.value = e.message || "加载失败";
      }
    }

    function onTitle(t) {
      viewTag.value = t || "写作中";
    }

    onMounted(async () => {
      try {
        await loadSettings();
        await refreshModels().catch(() => syncChip({ connected: false }));
        await refreshBooks().catch((e) => setToast(`书架：${e.message}`, "err"));
        loadSystem();
        // 兼容 /?id= /video-vue?id= 直达视频工作室
        const q = new URLSearchParams(location.search);
        const bootId = (q.get("id") || q.get("novel") || "").trim();
        const hash = location.hash || "";
        if (bootId && (!hash || hash === "#" || hash === "#/")) {
          await router.replace({ name: "video-purify", params: { id: bootId } });
        } else if (routeName.value === "home") {
          viewTag.value = "对话开书";
        }
      } catch (e) {
        setToast(e.message, "err");
      }
    });

    watchRoute();
    function watchRoute() {
      router.afterEach((to) => {
        if (to.name === "home") viewTag.value = "对话开书";
        else if (to.name === "shelf") viewTag.value = "书架";
        else if (String(to.name || "").startsWith("video-")) viewTag.value = "视频工作室";
      });
    }

    return {
      novels,
      busy,
      toast,
      viewTag,
      modelChip,
      modelChipState,
      settingsOpen,
      settings,
      modelList,
      systemCatalog,
      hideChrome,
      setToast,
      refreshBooks,
      refreshModels,
      saveSettings,
      onTitle,
      onBusy: (v) => {
        busy.value = !!v;
      },
      pickModel: () => {
        if (modelList.value.length && settings.value.model) return;
      },
      onModelSelect: (e) => {
        if (e.target.value) settings.value.model = e.target.value;
      },
      goShelf: () => router.push({ name: "shelf" }),
      goHome: () => router.push({ name: "home" }),
      isShelf: computed(() => routeName.value === "shelf"),
      isHome: computed(() => routeName.value === "home"),
    };
  },
  template: `
  <div class="vue-root" :class="{ 'is-video': hideChrome }">
    <header v-show="!hideChrome" class="topbar">
      <div class="brand" role="button" tabindex="0" @click="goHome" @keyup.enter="goHome" title="回对话">
        <div class="brand-mark" aria-hidden="true"></div>
        <div>
          <h1>妙笔生影</h1>
          <span class="tag">{{ viewTag }}</span>
        </div>
      </div>
      <div class="top-actions">
        <button type="button" class="ghost top-nav-btn" :class="{ 'is-on': isHome }" @click="goHome">对话</button>
        <button type="button" class="ghost top-nav-btn" :class="{ 'is-on': isShelf }" @click="goShelf">书架</button>
        <span
          class="model-chip"
          :class="{ 'is-online': modelChipState === 'online', 'is-offline': modelChipState === 'offline' }"
          :title="modelChip"
        >{{ modelChip }}</span>
        <button type="button" class="ghost" @click="settingsOpen = true">模型设置</button>
        <div id="status" :class="toast.kind">{{ toast.text || (busy ? '进行中…' : '就绪') }}</div>
      </div>
    </header>
    <div id="app-main">
      <router-view
        :novels="novels"
        :toast="setToast"
        @refresh-books="refreshBooks"
        @busy="onBusy"
        @title="onTitle"
      />
    </div>

    <Modal :open="settingsOpen" title="模型设置" @close="settingsOpen = false">
      <label>接口<input v-model="settings.base_url" /></label>
      <label>密钥<input v-model="settings.api_key" /></label>
      <label>写作模型<input v-model="settings.model" placeholder="deepseek-chat / novel-qwen" /></label>
      <label>审校/定稿模型<input v-model="settings.review_model" placeholder="可空" /></label>
      <label>温度 / tokens</label>
      <div class="row" style="gap:8px">
        <input v-model.number="settings.temperature" type="number" step="0.1" />
        <input v-model.number="settings.max_tokens" type="number" />
      </div>
      <div class="row" style="gap:8px;margin-top:10px;flex-wrap:wrap">
        <button type="button" class="primary" @click="saveSettings">保存</button>
        <button type="button" class="ghost" @click="refreshModels">获取模型</button>
      </div>
      <select style="margin-top:8px;width:100%" @change="onModelSelect">
        <option value="">从列表选择…</option>
        <option v-for="m in modelList" :key="m" :value="m">{{ m }}</option>
      </select>
      <div class="panel-title spaced" style="margin-top:12px">已接线系统</div>
      <pre class="catalog muted">{{ systemCatalog }}</pre>
    </Modal>
  </div>
  `,
};

const app = createApp(App);
app.use(router);
app.mount("#app");

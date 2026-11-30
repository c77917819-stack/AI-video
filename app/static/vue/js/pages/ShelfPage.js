import { computed, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { api, assetUrl } from "../api.js";
import { statusLabelOf } from "../pipeline.js";
import Modal from "../components/Modal.js";

const PAGE_SIZE_OPTIONS = [8, 12, 24, 48];
const DELETE_PHRASE = "删除本书";

export default {
  name: "ShelfPage",
  components: { Modal },
  props: {
    novels: { type: Array, default: () => [] },
    toast: { type: Function, default: null },
  },
  emits: ["refresh-books", "busy"],
  setup(props, { emit }) {
    const route = useRoute();
    const router = useRouter();
    const loading = ref(false);
    const items = ref([]);
    const q = ref(String(route.query.q || ""));
    const page = ref(Math.max(1, Number(route.query.page) || 1));
    const pageSize = ref(
      PAGE_SIZE_OPTIONS.includes(Number(route.query.size)) ? Number(route.query.size) : 12
    );
    const showDelete = ref(false);
    const deleteTarget = ref(null);
    const deletePhrase = ref("");
    const deleting = ref(false);

    function tip(text, kind = "") {
      props.toast?.(text, kind);
    }

    async function load() {
      loading.value = true;
      emit("busy", true);
      try {
        const list = (await api("/api/novels")) || [];
        items.value = Array.isArray(list) ? list : [];
        emit("refresh-books");
      } catch (e) {
        tip(e.message || "书架加载失败", "err");
      } finally {
        loading.value = false;
        emit("busy", false);
      }
    }

    const filtered = computed(() => {
      const needle = q.value.trim().toLowerCase();
      let list = items.value.slice();
      if (needle) {
        list = list.filter((b) => {
          const title = String(b.title || "").toLowerCase();
          const topic = String(b.topic || "").toLowerCase();
          const genre = String(b.genre || "").toLowerCase();
          const id = String(b.id || "").toLowerCase();
          return title.includes(needle) || topic.includes(needle) || genre.includes(needle) || id.includes(needle);
        });
      }
      return list;
    });

    const total = computed(() => filtered.value.length);
    const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize.value) || 1));
    const pageSafe = computed(() => Math.min(Math.max(1, page.value), totalPages.value));
    const pageItems = computed(() => {
      const start = (pageSafe.value - 1) * pageSize.value;
      return filtered.value.slice(start, start + pageSize.value);
    });
    const rangeLabel = computed(() => {
      if (!total.value) return "0 本";
      const start = (pageSafe.value - 1) * pageSize.value + 1;
      const end = Math.min(total.value, pageSafe.value * pageSize.value);
      return `${start}–${end} / 共 ${total.value} 本`;
    });
    const deleteOk = computed(() => deletePhrase.value.trim() === DELETE_PHRASE);

    function syncQuery() {
      const query = {};
      if (q.value.trim()) query.q = q.value.trim();
      if (pageSafe.value > 1) query.page = String(pageSafe.value);
      if (pageSize.value !== 12) query.size = String(pageSize.value);
      router.replace({ name: "shelf", query });
    }

    function coverOf(item) {
      return item?.video?.cover ? assetUrl(item.id, item.video.cover) : "";
    }

    function openBook(id) {
      router.push({ name: "desk", params: { id } });
    }

    function openVideo(id) {
      router.push({ name: "video-purify", params: { id } });
    }

    function openDelete(item) {
      deleteTarget.value = item;
      deletePhrase.value = "";
      showDelete.value = true;
    }

    async function confirmDelete() {
      if (!deleteOk.value || !deleteTarget.value?.id || deleting.value) return;
      const id = deleteTarget.value.id;
      const title = deleteTarget.value.title || id;
      deleting.value = true;
      tip(`正在删除「${title}」…`);
      try {
        const out = await api(`/api/novels/${id}/delete`, {
          method: "POST",
          body: JSON.stringify({ confirm: DELETE_PHRASE }),
        });
        showDelete.value = false;
        deleteTarget.value = null;
        items.value = items.value.filter((b) => b.id !== id);
        emit("refresh-books");
        tip(
          `已删除「${title}」` + (out?.deleted_video ? " · 含视频产物" : ""),
          "ok"
        );
        if (pageSafe.value > totalPages.value) page.value = totalPages.value;
        syncQuery();
      } catch (e) {
        tip(e.message || "删除失败", "err");
      } finally {
        deleting.value = false;
      }
    }

    function searchNow() {
      page.value = 1;
      syncQuery();
    }

    function clearSearch() {
      q.value = "";
      page.value = 1;
      syncQuery();
    }

    function goPage(n) {
      page.value = Math.min(Math.max(1, n), totalPages.value);
      syncQuery();
    }

    function onSizeChange() {
      page.value = 1;
      syncQuery();
    }

    watch(
      () => props.novels,
      (list) => {
        if (Array.isArray(list) && list.length && !items.value.length) items.value = list.slice();
      },
      { immediate: true }
    );

    watch([pageSafe, totalPages], () => {
      if (page.value !== pageSafe.value) page.value = pageSafe.value;
    });

    onMounted(() => {
      load();
    });

    function videoStatus(item) {
      return statusLabelOf(item?.video?.status) || item?.video?.status || "已建";
    }
    return {
      videoStatus,
      PAGE_SIZE_OPTIONS,
      DELETE_PHRASE,
      loading,
      q,
      page,
      pageSize,
      pageItems,
      total,
      totalPages,
      pageSafe,
      rangeLabel,
      showDelete,
      deleteTarget,
      deletePhrase,
      deleteOk,
      deleting,
      coverOf,
      openBook,
      openVideo,
      openDelete,
      confirmDelete,
      searchNow,
      clearSearch,
      goPage,
      onSizeChange,
      load,
      goHome: () => router.push({ name: "home" }),
    };
  },
  template: `
  <div class="shelf-page">
    <header class="shelf-head">
      <div>
        <p class="eyebrow">妙笔生影 · 书架</p>
        <h2 class="shelf-title">全部书目</h2>
        <p class="lede">按书名搜索，分页浏览；点卡片进书桌，可直达视频工作室。</p>
      </div>
      <div class="shelf-head-actions">
        <button type="button" class="ghost" @click="goHome">← 回对话</button>
        <button type="button" class="ghost" :disabled="loading" @click="load">刷新</button>
      </div>
    </header>

    <div class="shelf-toolbar">
      <form class="shelf-search" @submit.prevent="searchNow">
        <label class="sr-only" for="shelf-q">书名搜索</label>
        <input
          id="shelf-q"
          v-model="q"
          type="search"
          placeholder="搜索书名 / 题材 / 类型 / id"
          autocomplete="off"
        />
        <button type="submit" class="primary">搜索</button>
        <button v-if="q" type="button" class="ghost" @click="clearSearch">清除</button>
      </form>
      <div class="shelf-meta">
        <span class="muted">{{ rangeLabel }}</span>
        <label class="shelf-size">
          每页
          <select v-model.number="pageSize" @change="onSizeChange">
            <option v-for="n in PAGE_SIZE_OPTIONS" :key="n" :value="n">{{ n }}</option>
          </select>
        </label>
      </div>
    </div>

    <div v-if="loading && !pageItems.length" class="shelf-empty muted">加载中…</div>
    <div v-else-if="!pageItems.length" class="shelf-empty">
      {{ q ? '没有匹配的书。试试别的关键词，或回对话开一本。' : '还没有书。先回对话开书。' }}
    </div>

    <div v-else class="shelf-grid">
      <article
        v-for="item in pageItems"
        :key="item.id"
        class="shelf-card"
        role="button"
        tabindex="0"
        @click="openBook(item.id)"
        @keyup.enter="openBook(item.id)"
      >
        <div class="shelf-cover" :class="{ 'is-empty': !coverOf(item) }">
          <img v-if="coverOf(item)" :src="coverOf(item)" :alt="item.title || '封面'" />
          <span v-else class="shelf-cover-fallback">{{ (item.title || '未').slice(0, 1) }}</span>
        </div>
        <div class="shelf-card-body">
          <h3>{{ item.title || '未命名' }}</h3>
          <p class="muted">{{ item.format === 'short_story' ? '短篇' : '连载' }} · {{ item.genre || '—' }}</p>
          <p class="shelf-topic muted">{{ (item.topic || '').slice(0, 64) || '暂无题材摘要' }}</p>
          <div class="shelf-pills">
            <span class="pill">定稿 {{ item.committed || 0 }}/{{ item.chapters || 0 }}</span>
            <span v-if="item.video?.has_project" class="pill">视频 {{ videoStatus(item) }}</span>
          </div>
          <div class="shelf-card-actions" @click.stop>
            <button type="button" class="primary" @click="openBook(item.id)">书桌</button>
            <button type="button" class="ghost" @click="openVideo(item.id)">视频</button>
            <button type="button" class="danger" @click="openDelete(item)">删除</button>
          </div>
        </div>
      </article>
    </div>

    <nav v-if="totalPages > 1" class="shelf-pager" aria-label="分页">
      <button type="button" class="ghost" :disabled="pageSafe <= 1" @click="goPage(pageSafe - 1)">上一页</button>
      <span class="shelf-page-num">第 {{ pageSafe }} / {{ totalPages }} 页</span>
      <button type="button" class="ghost" :disabled="pageSafe >= totalPages" @click="goPage(pageSafe + 1)">下一页</button>
    </nav>

    <Modal :open="showDelete" title="删除本书 · 二次确认" @close="showDelete = false">
      <p class="shelf-del-warn">此操作不可撤销。将永久删除：</p>
      <ul class="shelf-del-scope">
        <li><strong>书</strong> — 「{{ deleteTarget?.title || '未命名' }}」正文、章节、书桌数据</li>
        <li><strong>视频产物</strong> — 该书写下 video/ 规划、分镜、成片、定妆与素材库</li>
      </ul>
      <p class="muted-line">书 id：{{ deleteTarget?.id || '—' }}</p>
      <label class="field">请输入确认语「{{ DELETE_PHRASE }}」
        <input v-model="deletePhrase" type="text" autocomplete="off" :placeholder="DELETE_PHRASE" />
      </label>
      <template #footer>
        <div class="modal-actions">
          <div class="modal-actions-secondary"></div>
          <div class="modal-actions-primary">
            <button class="ghost" type="button" @click="showDelete = false">取消</button>
            <button class="danger" type="button" :disabled="!deleteOk || deleting" @click="confirmDelete">确认删除</button>
          </div>
        </div>
      </template>
    </Modal>
  </div>
  `,
};

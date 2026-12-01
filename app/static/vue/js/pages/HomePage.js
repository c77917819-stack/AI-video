import { computed, nextTick, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { api, cleanChatText, streamChat, assetUrl } from "../api.js";

const CHAT_ATTACH_MAX = 8;
const CHAT_ATTACH_MAX_BYTES = 6 * 1024 * 1024;

export default {
  name: "HomePage",
  props: {
    novels: { type: Array, default: () => [] },
    toast: { type: Function, default: null },
  },
  emits: ["refresh-books", "busy"],
  setup(props, { emit }) {
    const router = useRouter();
    const chat = ref({ messages: [] });
    const draft = ref("");
    const pending = ref([]);
    const sending = ref(false);
    const logEl = ref(null);

    const messages = computed(() => chat.value?.messages || []);

    function tip(text, kind = "") {
      props.toast?.(text, kind);
    }

    async function refreshChat() {
      chat.value = (await api("/api/chat")) || { messages: [] };
      for (const m of chat.value.messages || []) {
        if (m?.role === "assistant" && typeof m.content === "string") {
          m.content = cleanChatText(m.content);
        }
      }
      await scrollLog();
    }

    async function scrollLog() {
      await nextTick();
      if (logEl.value) logEl.value.scrollTop = logEl.value.scrollHeight;
    }

    function coverOf(item) {
      return item?.video?.cover ? assetUrl(item.id, item.video.cover) : "";
    }

    async function openBook(id) {
      await router.push({ name: "desk", params: { id } });
    }

    async function newChat() {
      chat.value = await api("/api/chat/new", { method: "POST" });
      tip("已开新对话", "ok");
    }

    async function createNovel(format) {
      emit("busy", true);
      tip(format === "short_story" ? "根据对话创建短篇…" : "根据对话创建书…");
      try {
        const novel = await api("/api/chat/create-novel", {
          method: "POST",
          body: JSON.stringify({ format }),
        });
        emit("refresh-books");
        await refreshChat();
        await openBook(novel.id);
        tip(format === "short_story" ? "短篇已创建" : "书已创建", "ok");
      } catch (e) {
        tip(e.message, "err");
      } finally {
        emit("busy", false);
      }
    }

    function fileToImage(file) {
      return new Promise((resolve, reject) => {
        if (!file || !String(file.type || "").startsWith("image/")) {
          reject(new Error("只支持图片"));
          return;
        }
        if (file.size > CHAT_ATTACH_MAX_BYTES) {
          reject(new Error("图片过大（≤6MB）"));
          return;
        }
        const reader = new FileReader();
        reader.onload = () =>
          resolve({
            name: file.name || "image.png",
            mime: file.type || "image/png",
            data: String(reader.result || ""),
          });
        reader.onerror = () => reject(new Error("读取图片失败"));
        reader.readAsDataURL(file);
      });
    }

    async function addFiles(fileList) {
      const files = [...(fileList || [])].filter((f) => f && String(f.type || "").startsWith("image/"));
      if (!files.length) return;
      const room = CHAT_ATTACH_MAX - pending.value.length;
      if (room <= 0) return tip(`最多附 ${CHAT_ATTACH_MAX} 张`, "err");
      try {
        const next = [];
        for (const f of files.slice(0, room)) next.push(await fileToImage(f));
        pending.value = pending.value.concat(next);
      } catch (e) {
        tip(e.message, "err");
      }
    }

    function onPaste(e) {
      const items = [...(e.clipboardData?.items || [])];
      const files = items
        .filter((i) => i.kind === "file" && String(i.type || "").startsWith("image/"))
        .map((i) => i.getAsFile())
        .filter(Boolean);
      if (!files.length) return;
      e.preventDefault();
      addFiles(files);
    }

    function onDrop(e) {
      e.preventDefault();
      addFiles(e.dataTransfer?.files);
    }

    async function send() {
      const message = draft.value.trim();
      const images = pending.value.slice();
      if (!message && !images.length) return tip("先输入想法或添加图片", "err");
      draft.value = "";
      pending.value = [];
      if (!chat.value) chat.value = { messages: [] };
      chat.value.messages = chat.value.messages || [];
      const optimistic = {
        role: "user",
        content: message || (images.length ? "（附图）" : ""),
        images: images.map((x) => ({ name: x.name, mime: x.mime, url: x.data })),
      };
      chat.value.messages.push(optimistic);
      chat.value.messages.push({
        role: "assistant",
        content: "",
        agent: "顾问",
        typing: true,
      });
      const idx = chat.value.messages.length - 1;
      sending.value = true;
      emit("busy", true);
      tip("对方正在输入…");
      await scrollLog();
      let scrollScheduled = false;
      const scheduleScroll = () => {
        if (scrollScheduled) return;
        scrollScheduled = true;
        requestAnimationFrame(() => {
          scrollScheduled = false;
          scrollLog();
        });
      };
      let gotToken = false;
      try {
        const result = await streamChat(message, images, {
          onTyping: () => {
            const m = chat.value.messages[idx];
            if (m && !m.content) m.typing = true;
          },
          onToken: (t) => {
            gotToken = true;
            const m = chat.value.messages[idx];
            if (!m) return;
            m._raw = (m._raw || m.content || "") + t;
            const visible = cleanChatText(m._raw);
            m.content = visible;
            // Keep typing dots while model dumps hidden CoT
            m.typing = !visible;
            scheduleScroll();
          },
          onDone: (c) => {
            if (!c) return;
            // Keep live streamed bubble if server chat lags; otherwise swap cleaned history
            const streamed = String(chat.value.messages[idx]?.content || "");
            chat.value = c;
            for (const m of chat.value.messages || []) {
              if (m?.role === "assistant" && typeof m.content === "string") {
                m.content = cleanChatText(m.content);
                m.typing = false;
              }
            }
            const last = (chat.value.messages || []).filter((m) => m.role === "assistant").pop();
            if (last && streamed && (!last.content || last.content.length < streamed.length * 0.5)) {
              last.content = cleanChatText(streamed);
            }
          },
        });
        gotToken = gotToken || !!result?.gotToken;
        tip("已回复", "ok");
      } catch (err) {
        // 已有逐字内容时不要整段回退非流式（会像卡住重来）
        if (gotToken) {
          const m = chat.value.messages[idx];
          if (m) m.typing = false;
          tip(err.message || "连接中断，已保留已输出内容", "err");
        } else {
          try {
            chat.value.messages.pop();
            chat.value.messages.pop();
            chat.value = await api("/api/chat/message", {
              method: "POST",
              body: JSON.stringify({
                message,
                images: images.map((x) => ({ name: x.name, mime: x.mime, data: x.data })),
              }),
            });
            tip("已回复", "ok");
          } catch (e2) {
            tip(e2.message || err.message, "err");
            await refreshChat().catch(() => {});
          }
        }
      } finally {
        const m = chat.value.messages[idx];
        if (m) m.typing = false;
        sending.value = false;
        emit("busy", false);
        await scrollLog();
      }
    }

    onMounted(() => refreshChat().catch((e) => tip(e.message, "err")));

    watch(messages, () => scrollLog(), { deep: true });

    return {
      chat,
      draft,
      pending,
      sending,
      logEl,
      messages,
      coverOf,
      openBook,
      newChat,
      createNovel,
      send,
      addFiles,
      onPaste,
      onDrop,
      removePending: (i) => pending.value.splice(i, 1),
      clean: cleanChatText,
    };
  },
  template: `
  <div id="home" class="vue-home">
    <section class="chat-panel">
      <div class="chat-header chat-header--compact">
        <div class="chat-header-brand" aria-label="妙笔生影">
          <strong class="chat-brand">妙笔生影</strong>
          <span class="chat-brand-sub">顾问</span>
        </div>
        <div class="chat-header-actions">
          <button type="button" class="ghost" @click="newChat">新开对话</button>
          <button type="button" class="primary" :disabled="sending" @click="createNovel('serial')">创建书</button>
          <button type="button" class="ghost" :disabled="sending" @click="createNovel('short_story')">短篇</button>
        </div>
      </div>
      <div ref="logEl" class="chat-log" role="log" aria-live="polite">
        <article
          v-for="(m, i) in messages"
          :key="i"
          class="chat-msg"
          :class="m.role === 'user' ? 'chat-msg--user' : 'chat-msg--assistant'"
        >
          <div class="chat-msg__role">{{ m.role === 'user' ? '你' : '顾问' }}</div>
          <div class="chat-msg__text" :class="{ 'is-typing': m.typing && !m.content }">
            <template v-if="m.typing && !m.content">
              <span class="chat-typing" aria-label="对方正在输入">
                <i></i><i></i><i></i>
              </span>
            </template>
            <template v-else>{{ clean(m.content) || (m.images?.length ? '' : '') }}</template>
            <span v-if="m.typing && m.content" class="chat-caret" aria-hidden="true"></span>
          </div>
          <div v-if="m.images?.length" class="chat-msg__images">
            <a v-for="(img, j) in m.images" :key="j" :href="img.url || img.data" target="_blank" rel="noopener">
              <img :src="img.url || img.data" :alt="img.name || '附图'" />
            </a>
          </div>
        </article>
      </div>
      <div class="chat-input" @paste="onPaste" @dragover.prevent @drop="onDrop">
        <div v-if="pending.length" class="chat-attach-preview">
          <div v-for="(p, i) in pending" :key="i" class="chat-attach-thumb">
            <img :src="p.data" :alt="p.name" />
            <button type="button" @click="removePending(i)" aria-label="移除">×</button>
          </div>
        </div>
        <div class="chat-compose">
          <label class="chat-attach-btn" title="添加图片">
            <input type="file" accept="image/*" multiple hidden @change="addFiles($event.target.files); $event.target.value=''" />
            <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><path fill="currentColor" d="M5 3h14a3 3 0 0 1 3 3v12a3 3 0 0 1-3 3H5a3 3 0 0 1-3-3V6a3 3 0 0 1 3-3Z"/></svg>
          </label>
          <textarea v-model="draft" placeholder="先说你的想法……也可 Ctrl+V 粘贴或拖入图片"
            @keydown.enter.exact.prevent="send"></textarea>
          <button type="button" :disabled="sending" @click="send">发送</button>
        </div>
      </div>
    </section>
    <aside class="rail">
      <div class="panel-title">书架</div>
      <div class="stack book-grid-scroll">
        <div v-if="!novels.length" class="empty">还没有书。先在左边对话。</div>
        <button
          v-for="item in novels"
          :key="item.id"
          type="button"
          class="book-card"
          @click="openBook(item.id)"
        >
          <img v-if="coverOf(item)" class="book-card-cover" :src="coverOf(item)" alt="" />
          <strong>{{ item.title }}</strong>
          <div class="muted">{{ item.format === 'short_story' ? '短篇' : '连载' }} · {{ item.genre || '' }}</div>
          <div class="muted">{{ (item.topic || '').slice(0, 48) }}</div>
          <div>
            <span class="pill">定稿 {{ item.committed }}/{{ item.chapters }}</span>
            <span v-if="item.video?.has_project" class="pill">视频 {{ item.video.status || '已建' }}</span>
          </div>
        </button>
      </div>
    </aside>
  </div>
  `,
};

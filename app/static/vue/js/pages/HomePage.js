import { computed, nextTick, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { api, cleanChatText, streamChat, assetUrl } from "../api.js";

const CHAT_ATTACH_MAX = 8;
const CHAT_ATTACH_MAX_BYTES = 6 * 1024 * 1024;
const DESK_AGENT_IDS = new Set(["novel", "short_drama"]);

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
    const agents = ref([
      { id: "novel", name: "小说 Agent", kind: "novel", builtin: true },
      { id: "short_drama", name: "短剧 Agent", kind: "short_drama", builtin: true },
    ]);
    const activeAgentId = ref("novel");
    const agentMenuOpen = ref(false);
    const pickingCard = ref("");
    const confirmingStep = ref("");
    const flowDismissed = ref(false);
    const flowPeekOpen = ref(false);

    const messages = computed(() => chat.value?.messages || []);
    const activeAgent = computed(
      () =>
        agents.value.find((a) => a.id === activeAgentId.value) ||
        agents.value[0] || {
          id: "novel",
          name: "小说 Agent",
          kind: "novel",
          builtin: true,
        }
    );
    const chatDraft = computed(() => chat.value?.draft || {});
    const consultFlow = computed(() => chatDraft.value?.flow || { step: "pick", confirmed: {} });
    const draftPicks = computed(() =>
      Array.isArray(chatDraft.value?.picks) ? chatDraft.value.picks : []
    );
    const flowComplete = computed(() => {
      const c = consultFlow.value?.confirmed || {};
      return (
        Boolean(c.pick && c.setting && c.outline) || String(consultFlow.value?.step || "") === "done"
      );
    });
    const flowHasWork = computed(
      () =>
        activeAgent.value?.kind === "short_drama" ||
        Boolean(consultFlow.value?.pick) ||
        Boolean(consultFlow.value?.confirmed?.pick) ||
        draftPicks.value.length > 0
    );
    // 未完成才常驻；全部确认后默认收起；可手动关闭
    const showDramaFlow = computed(() => {
      if (flowDismissed.value && !flowPeekOpen.value) return false;
      if (flowComplete.value && !flowPeekOpen.value) return false;
      return flowHasWork.value;
    });
    const showFlowCollapsed = computed(
      () =>
        flowHasWork.value &&
        (flowComplete.value || flowDismissed.value) &&
        !flowPeekOpen.value &&
        !showDramaFlow.value
    );

    function dismissFlow() {
      flowDismissed.value = true;
      flowPeekOpen.value = false;
    }

    function reopenFlow() {
      flowDismissed.value = false;
      flowPeekOpen.value = true;
    }

    function collapseFlow() {
      flowPeekOpen.value = false;
      if (flowComplete.value) flowDismissed.value = false;
    }

    watch(flowComplete, (done, was) => {
      if (done && !was) {
        // 刚全部确认：自动收起
        flowPeekOpen.value = false;
      }
    });

    watch(activeAgentId, () => {
      flowDismissed.value = false;
      flowPeekOpen.value = false;
    });

    function tip(text, kind = "") {
      props.toast?.(text, kind);
    }

    function onlyDeskAgents(list) {
      const rows = (Array.isArray(list) ? list : []).filter((a) => DESK_AGENT_IDS.has(a?.id));
      const byId = Object.fromEntries(rows.map((a) => [a.id, a]));
      return [
        byId.novel || { id: "novel", name: "小说 Agent", kind: "novel", builtin: true },
        byId.short_drama || {
          id: "short_drama",
          name: "短剧 Agent",
          kind: "short_drama",
          builtin: true,
        },
      ];
    }

    async function refreshAgents() {
      const pack = (await api("/api/chat/agents")) || {};
      agents.value = onlyDeskAgents(pack.agents);
      let nextId = pack.active_id || pack.active?.id || "novel";
      if (!DESK_AGENT_IDS.has(nextId)) nextId = "novel";
      activeAgentId.value = nextId;
      if (pack.active_id && !DESK_AGENT_IDS.has(pack.active_id)) {
        try {
          const fixed = await api("/api/chat/agents/select", {
            method: "POST",
            body: JSON.stringify({ id: "novel" }),
          });
          agents.value = onlyDeskAgents(fixed.agents);
          activeAgentId.value = fixed.active_id || "novel";
        } catch {
          /* keep local novel */
        }
      }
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

    async function selectAgent(id) {
      if (!DESK_AGENT_IDS.has(id)) return;
      if (!id || id === activeAgentId.value) {
        agentMenuOpen.value = false;
        return;
      }
      try {
        const pack = await api("/api/chat/agents/select", {
          method: "POST",
          body: JSON.stringify({ id }),
        });
        agents.value = onlyDeskAgents(pack.agents);
        activeAgentId.value = DESK_AGENT_IDS.has(pack.active_id) ? pack.active_id : id;
        agentMenuOpen.value = false;
        await refreshChat();
        tip(`已切换到 ${activeAgent.value?.name || "Agent"}`, "ok");
      } catch (e) {
        tip(e.message, "err");
      }
    }

    async function pickResearchCard(hit, lockKey = "") {
      if (!hit) return;
      const key = lockKey || `${hit.title || ""}|${hit.url || ""}|${hit.snippet || ""}`;
      // 允许同一张卡的外层 pickChoiceCard 已持锁；勿因 pickingCard 已设而空返回
      if (pickingCard.value && pickingCard.value !== key) return;
      pickingCard.value = key;
      try {
        const title = String(hit.title || "").replace(/[*#`]+/g, "").trim();
        const snippet = String(hit.snippet || "").replace(/[*#`]+/g, "").trim();
        if (!title && !snippet) {
          tip("这张检索卡没有可写入的内容", "err");
          return;
        }
        const next = await api("/api/chat/draft/pick", {
          method: "POST",
          body: JSON.stringify({
            title: title || snippet.slice(0, 40),
            snippet,
            url: hit.url || "",
            source: hit.source || "",
          }),
        });
        chat.value = next || chat.value;
        // 点进选材后若确认流被收起，自动展开以便推进
        if (flowComplete.value === false) {
          flowDismissed.value = false;
          flowPeekOpen.value = false;
        }
        tip("已写入选材/设定", "ok");
        await scrollLog();
      } catch (e) {
        tip(e.message || "点选失败", "err");
      } finally {
        pickingCard.value = "";
      }
    }

    function flowStepDone(step) {
      return Boolean(consultFlow.value?.confirmed?.[step]);
    }

    function flowStepActive(step) {
      const cur = consultFlow.value?.step || "pick";
      if (cur === "done") return false;
      return cur === step;
    }

    async function confirmFlowStep(step) {
      if (!step || confirmingStep.value) return;
      confirmingStep.value = step;
      try {
        const text = String(consultFlow.value?.[step] || "").trim();
        const next = await api("/api/chat/flow/confirm", {
          method: "POST",
          body: JSON.stringify({ step, text }),
        });
        chat.value = next || chat.value;
        const labels = { pick: "选材", setting: "设定", outline: "大纲" };
        tip(`已确认${labels[step] || step}`, "ok");
        await scrollLog();
      } catch (e) {
        tip(e.message, "err");
      } finally {
        confirmingStep.value = "";
      }
    }

    function cardsOf(m) {
      if (Array.isArray(m?.choice_cards) && m.choice_cards.length) return m.choice_cards;
      // 有检索命中但未挂 choice_cards 时，仍提供可点检索卡（写入选材）
      if (Array.isArray(m?.research_hits) && m.research_hits.length) {
        return m.research_hits.slice(0, 4).map((hit, i) => ({
          id: `hit_${i}_${hit.title || i}`,
          kind: "research",
          title: String(hit.title || "检索条目").replace(/[*#`]+/g, "").trim() || "检索条目",
          subtitle: "检索 · 点进选材/设定",
          text: hit.title || "",
          action: "pick",
          payload: hit,
        }));
      }
      return [];
    }

    async function pickChoiceCard(card) {
      if (!card || sending.value) return;
      if (pickingCard.value) return;
      const kind = card.kind || "";
      const action =
        card.action || (kind === "research" ? "pick" : kind === "flow" ? "flow" : "send");
      const key = card.id || `${kind}|${card.title}`;
      try {
        if (action === "pick" || kind === "research") {
          const p = card.payload || {};
          await pickResearchCard(
            {
              title: p.title || card.title || "",
              snippet: p.snippet || "",
              url: p.url || "",
              source: p.source || kind || "",
            },
            key
          );
          return;
        }
        if (action === "flow") {
          pickingCard.value = key;
          try {
            const step = card.payload?.step || "pick";
            await confirmFlowStep(step);
          } finally {
            pickingCard.value = "";
          }
          return;
        }
        // send / optimize / topic / hook / next → 写入对话并继续
        const text = String(card.text || card.title || "")
          .replace(/\*\*/g, "")
          .trim();
        if (!text) return tip("这张卡片没有可发送的内容", "err");
        draft.value = text;
        await send();
        tip(kind === "optimize" ? "已选优化方向，继续改…" : "已写入对话", "ok");
      } catch (e) {
        tip(e.message || "点选失败", "err");
        pickingCard.value = "";
      }
    }

    function kindTag(a) {
      if (!a) return "";
      if (a.id === "novel") return "默认";
      if (a.kind === "short_drama") return "短剧";
      return "";
    }

    function cardKindLabel(kind) {
      const map = {
        research: "检索",
        topic: "题材",
        hook: "钩子",
        optimize: "优化",
        flow: "确认流",
        next: "下一步",
      };
      return map[kind] || "选项";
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
      flowDismissed.value = false;
      flowPeekOpen.value = false;
      tip("已开新对话", "ok");
    }

    async function createNovel(format) {
      emit("busy", true);
      const drama = activeAgent.value?.kind === "short_drama";
      const shortLabel = drama ? "短剧" : "短篇";
      const isShort = format === "short_story" || format === "short_drama";
      tip(isShort ? `根据对话创建${shortLabel}…` : "根据对话创建书…");
      try {
        const novel = await api("/api/chat/create-novel", {
          method: "POST",
          // 短剧 Agent 仍走 short_story 开书链路，仅文案区分
          body: JSON.stringify({ format: isShort ? "short_story" : format }),
        });
        emit("refresh-books");
        await refreshChat();
        await openBook(novel.id);
        tip(isShort ? `${shortLabel}已创建` : "书已创建", "ok");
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
            m.typing = !visible;
            scheduleScroll();
          },
          onDone: (c) => {
            if (!c) return;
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

    onMounted(() => {
      Promise.all([refreshAgents(), refreshChat()]).catch((e) => tip(e.message, "err"));
      if (typeof window !== "undefined") {
        window.__miaobiOpenAgentMenu = () => {
          agentMenuOpen.value = true;
        };
      }
    });

    watch(messages, () => scrollLog(), { deep: true });

    return {
      chat,
      draft,
      pending,
      sending,
      logEl,
      messages,
      agents,
      activeAgentId,
      activeAgent,
      agentMenuOpen,
      pickingCard,
      confirmingStep,
      consultFlow,
      draftPicks,
      flowComplete,
      showDramaFlow,
      showFlowCollapsed,
      dismissFlow,
      reopenFlow,
      collapseFlow,
      coverOf,
      openBook,
      newChat,
      createNovel,
      send,
      addFiles,
      onPaste,
      onDrop,
      selectAgent,
      pickResearchCard,
      pickChoiceCard,
      cardsOf,
      cardKindLabel,
      confirmFlowStep,
      flowStepDone,
      flowStepActive,
      kindTag,
      removePending: (i) => pending.value.splice(i, 1),
      clean: cleanChatText,
      roleLabel: (m) => (m.role === "user" ? "你" : activeAgent.value?.name || "顾问"),
    };
  },
  template: `
  <div id="home" class="vue-home" @click="agentMenuOpen = false">
    <section class="chat-panel">
      <div class="chat-header chat-header--compact">
        <div class="chat-header-brand" aria-label="妙笔生影">
          <strong class="chat-brand">妙笔生影</strong>
          <span class="chat-brand-sub">顾问</span>
        </div>
        <div class="chat-header-actions">
          <button type="button" class="ghost" @click="newChat">新开对话</button>
          <template v-if="activeAgent.kind === 'short_drama'">
            <button type="button" class="primary" :disabled="sending" @click="createNovel('short_drama')" title="根据对话创建短剧（短篇开书链路）">短剧</button>
            <button type="button" class="ghost" :disabled="sending" @click="createNovel('serial')">创书</button>
          </template>
          <template v-else>
            <button type="button" class="primary" :disabled="sending" @click="createNovel('serial')">创书</button>
            <button type="button" class="ghost" :disabled="sending" @click="createNovel('short_story')">短篇</button>
          </template>
        </div>
      </div>
      <div v-if="showFlowCollapsed" class="consult-flow-collapsed">
        <span>{{ flowComplete ? '确认流已完成 · 选材→设定→大纲' : '确认流已收起' }}</span>
        <button type="button" class="ghost" @click="reopenFlow">{{ flowComplete ? '查看' : '展开' }}</button>
      </div>
      <div v-else-if="showDramaFlow" class="consult-flow" aria-label="短剧确认流">
        <div class="consult-flow__head">
          <div class="consult-flow__title">确认流 · 选材 → 设定 → 大纲{{ flowComplete ? '（已完成）' : '' }}</div>
          <div class="consult-flow__actions">
            <button v-if="flowComplete" type="button" class="ghost consult-flow__close" @click="collapseFlow" aria-label="收起">收起</button>
            <button v-else type="button" class="ghost consult-flow__close" @click="dismissFlow" aria-label="关闭确认流">关闭</button>
          </div>
        </div>
        <div class="consult-flow__steps">
          <article class="consult-flow-card" :class="{ 'is-on': flowStepActive('pick'), 'is-done': flowStepDone('pick') }">
            <header>① 选材</header>
            <p>{{ consultFlow.pick || (draftPicks[0] && (draftPicks[0].title + (draftPicks[0].snippet ? '：' + draftPicks[0].snippet : ''))) || '点选下方卡片进选材，或聊出题材钩子后确认' }}</p>
            <button type="button" class="primary" :disabled="confirmingStep === 'pick' || flowStepDone('pick')" @click="confirmFlowStep('pick')">
              {{ flowStepDone('pick') ? '已确认' : '确认选材' }}
            </button>
          </article>
          <article class="consult-flow-card" :class="{ 'is-on': flowStepActive('setting'), 'is-done': flowStepDone('setting'), 'is-locked': !flowStepDone('pick') }">
            <header>② 设定</header>
            <p>{{ consultFlow.setting || '确认选材后，整理人物欲望 / 每集冲突 / 目标集数' }}</p>
            <button type="button" class="primary" :disabled="!flowStepDone('pick') || confirmingStep === 'setting' || flowStepDone('setting')" @click="confirmFlowStep('setting')">
              {{ flowStepDone('setting') ? '已确认' : '确认设定' }}
            </button>
          </article>
          <article class="consult-flow-card" :class="{ 'is-on': flowStepActive('outline'), 'is-done': flowStepDone('outline'), 'is-locked': !flowStepDone('setting') }">
            <header>③ 大纲</header>
            <p>{{ consultFlow.outline || (activeAgent.kind === 'short_drama' ? '确认设定后生成分集大纲草稿，可再点「短剧」开写' : '确认设定后生成分集大纲草稿，可再点「短篇」开写') }}</p>
            <button type="button" class="primary" :disabled="!flowStepDone('setting') || confirmingStep === 'outline' || flowStepDone('outline')" @click="confirmFlowStep('outline')">
              {{ flowStepDone('outline') ? '已确认' : '确认大纲' }}
            </button>
          </article>
        </div>
      </div>
      <div ref="logEl" class="chat-log" role="log" aria-live="polite">
        <article
          v-for="(m, i) in messages"
          :key="i"
          class="chat-msg"
          :class="m.role === 'user' ? 'chat-msg--user' : 'chat-msg--assistant'"
        >
          <div class="chat-msg__role">{{ roleLabel(m) }}</div>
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
          <div v-if="cardsOf(m).length" class="choice-cards" aria-label="可点选卡片" @click.stop>
            <button
              v-for="card in cardsOf(m)"
              :key="card.id || card.title"
              type="button"
              class="choice-card"
              :class="'choice-card--' + (card.kind || 'next')"
              :disabled="sending || !!pickingCard"
              @click.stop.prevent="pickChoiceCard(card)"
            >
              <span class="choice-card__kind">{{ cardKindLabel(card.kind) }}</span>
              <strong class="choice-card__title">{{ card.title }}</strong>
              <span v-if="card.subtitle" class="choice-card__sub">{{ card.subtitle }}</span>
            </button>
          </div>
        </article>
      </div>
      <div class="chat-input" @paste="onPaste" @dragover.prevent @drop="onDrop">
        <div class="chat-agent-bar" @click.stop>
          <button
            type="button"
            class="chat-agent-pill"
            :class="{ 'is-open': agentMenuOpen }"
            :aria-expanded="agentMenuOpen ? 'true' : 'false'"
            aria-haspopup="listbox"
            @click.stop="agentMenuOpen = !agentMenuOpen"
          >
            <span class="chat-agent-pill__dot" aria-hidden="true"></span>
            <span class="chat-agent-pill__name">{{ activeAgent.name }}</span>
            <span class="chat-agent-pill__caret" aria-hidden="true">▾</span>
          </button>
          <div class="chat-agent-quick" aria-label="内置 Agent 快捷切换">
            <button
              v-for="a in agents"
              :key="a.id"
              type="button"
              class="chat-agent-quick__btn"
              :class="{ 'is-on': a.id === activeAgentId }"
              @click="selectAgent(a.id)"
            >{{ a.id === 'novel' ? '小说' : '短剧' }}</button>
          </div>
          <div v-if="agentMenuOpen" class="chat-agent-menu" role="listbox">
            <div class="chat-agent-menu__hint">对话开书 · 仅小说 / 短剧</div>
            <button
              v-for="a in agents"
              :key="a.id"
              type="button"
              class="chat-agent-option"
              :class="{ 'is-on': a.id === activeAgentId }"
              role="option"
              :aria-selected="a.id === activeAgentId ? 'true' : 'false'"
              @click="selectAgent(a.id)"
            >
              <span>{{ a.name }}</span>
              <span v-if="kindTag(a)" class="chat-agent-option__tag">{{ kindTag(a) }}</span>
            </button>
          </div>
        </div>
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
          <textarea v-model="draft" placeholder="先说你的想法……也可点上方卡片少打字；Ctrl+V 粘贴或拖入图片"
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

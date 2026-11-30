import { computed, onMounted, reactive, ref, watch } from "vue";
import { api, assetUrl } from "../../api.js";

export default {
  name: "AssetsPage",
  props: {
    novelId: { type: String, required: true },
    busy: { type: Boolean, default: false },
    toast: { type: Function, default: null },
  },
  emits: ["goto", "busy"],
  setup(props, { emit }) {
    const lib = ref(null);
    const err = ref("");
    const working = ref("");
    const prompts = reactive({});

    function tip(t, k = "") {
      props.toast?.(t, k);
    }

    function syncPrompts(list, prefix) {
      for (const item of list || []) {
        const key = `${prefix}:${item.path || item.id || item.name || ""}`;
        if (!key.endsWith(":")) {
          if (prompts[key] == null) {
            prompts[key] = String(item.prompt || item.ref_prompt || "");
          }
        }
      }
    }

    async function load() {
      err.value = "";
      try {
        lib.value = await api(`/api/novels/${props.novelId}/video/library`);
        syncPrompts(lib.value?.cast || [], "cast");
        syncPrompts(lib.value?.bg || [], "bg");
        syncPrompts(lib.value?.storyboard || [], "storyboard");
      } catch (e) {
        err.value = e.message || "加载素材库失败";
      }
    }

    onMounted(load);
    watch(() => props.novelId, load);

    const casts = computed(() => lib.value?.cast || lib.value?.characters || []);
    const bgs = computed(() => lib.value?.bg || lib.value?.backgrounds || lib.value?.locations || []);
    const boards = computed(() => lib.value?.storyboard || lib.value?.storyboards || lib.value?.frames || []);

    function pkey(kind, item) {
      return `${kind}:${item.path || item.id || item.name || ""}`;
    }

    async function redraw(kind, item) {
      const key = pkey(kind, item);
      const note = String(prompts[key] || "").trim();
      working.value = key;
      emit("busy", true);
      tip(kind === "cast" ? `定妆重绘 · ${item.name || item.label || ""}…` : "素材重绘中…");
      try {
        await api(`/api/novels/${props.novelId}/video/library/redraw`, {
          method: "POST",
          body: JSON.stringify({
            kind,
            path: item.path || "",
            name: item.name || item.label || "",
            ep: item.ep || undefined,
            clip_id: item.clip_id || "",
            note,
          }),
        });
        tip("已提交重绘（Flux~4步）", "ok");
        await load();
      } catch (e) {
        tip(e.message || "重绘失败", "err");
        err.value = e.message || "重绘失败";
      } finally {
        working.value = "";
        emit("busy", false);
      }
    }

    return {
      lib,
      err,
      casts,
      bgs,
      boards,
      prompts,
      working,
      load,
      pkey,
      redraw,
      url: (p) => assetUrl(props.novelId, p),
      busyAll: computed(() => props.busy || !!working.value),
    };
  },
  template: `
  <div>
    <h2 class="page-h">素材库</h2>
    <p class="page-lead">定妆 · 场景 BG · 分镜首帧。每张可查看/修改绘画提示词后重新绘画（Flux ~4 步）。</p>
    <div class="row" style="margin-bottom:1rem">
      <button class="ghost" :disabled="busyAll" @click="load">刷新</button>
      <button class="ghost" @click="$emit('goto','cast')">← 定妆</button>
      <button class="ghost" @click="$emit('goto','episodes')">对镜·分镜 →</button>
    </div>
    <p v-if="err" class="toast err">{{ err }}</p>

    <section class="block">
      <h3>定妆 {{ casts.length }}</h3>
      <div class="cast-grid">
        <article class="cast-card cast-card-edit" v-for="(c,i) in casts" :key="c.path || c.name || i">
          <img :src="url(c.path || c.image || (c.images||[])[0])" alt="" />
          <div class="body">
            <h4>{{ c.name || c.label || c.id || "角色" }}</h4>
            <label class="field cast-prompt-field">绘画提示词
              <textarea rows="3" v-model="prompts[pkey('cast', c)]" :disabled="busyAll" placeholder="外貌 / 服装 / 画风…"></textarea>
            </label>
            <div class="row cast-card-actions">
              <button type="button" class="primary" :disabled="busyAll || c.kind==='cover'" @click="redraw('cast', c)">
                {{ working === pkey('cast', c) ? '重绘中…' : '重新绘画' }}
              </button>
            </div>
          </div>
        </article>
      </div>
      <p v-if="!casts.length" class="empty">暂无定妆图</p>
    </section>

    <section class="block">
      <h3>场景 BG {{ bgs.length }}</h3>
      <div class="cast-grid">
        <article class="cast-card cast-card-edit" v-for="(b,i) in bgs" :key="b.path || b.name || i">
          <img :src="url(b.path || b.image || (b.images||[])[0])" alt="" />
          <div class="body">
            <h4>{{ b.name || b.bg_key || b.label || b.id || "场景" }}</h4>
            <label class="field cast-prompt-field">绘画提示词
              <textarea rows="3" v-model="prompts[pkey('bg', b)]" :disabled="busyAll" placeholder="场景 / 空镜 / 画风…"></textarea>
            </label>
            <div class="row cast-card-actions">
              <button type="button" class="primary" :disabled="busyAll" @click="redraw('bg', b)">
                {{ working === pkey('bg', b) ? '重绘中…' : '重新绘画' }}
              </button>
            </div>
          </div>
        </article>
      </div>
      <p v-if="!bgs.length" class="empty">暂无场景图</p>
    </section>

    <section class="block">
      <h3>分镜 {{ boards.length }}</h3>
      <p v-if="!boards.length" class="empty">暂无分镜首帧</p>
      <div class="cast-grid" v-else>
        <article class="cast-card cast-card-edit" v-for="(s,i) in boards.slice(0,24)" :key="s.id || s.path || i">
          <img :src="url(s.path || s.image)" alt="" />
          <div class="body">
            <h4>{{ s.label || s.id || s.shot_id || ("镜"+(i+1)) }}</h4>
            <label class="field cast-prompt-field">绘画提示词
              <textarea rows="3" v-model="prompts[pkey('storyboard', s)]" :disabled="busyAll" placeholder="镜头视觉描述…"></textarea>
            </label>
            <div class="row cast-card-actions">
              <button type="button" class="primary" :disabled="busyAll" @click="redraw('storyboard', s)">
                {{ working === pkey('storyboard', s) ? '重绘中…' : '重新绘画' }}
              </button>
            </div>
          </div>
        </article>
      </div>
    </section>
  </div>
  `,
};

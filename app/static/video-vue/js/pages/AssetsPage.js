import { computed, onMounted, ref, watch } from "vue";
import { api, assetUrl } from "../../api.js";

export default {
  name: "AssetsPage",
  props: {
    novelId: { type: String, required: true },
  },
  emits: ["goto"],
  setup(props) {
    const lib = ref(null);
    const err = ref("");
    async function load() {
      err.value = "";
      try {
        lib.value = await api(`/api/novels/${props.novelId}/video/library`);
      } catch (e) {
        err.value = e.message || "加载素材库失败";
      }
    }
    onMounted(load);
    watch(() => props.novelId, load);
    const casts = computed(() => lib.value?.cast || lib.value?.characters || []);
    const bgs = computed(() => lib.value?.bg || lib.value?.backgrounds || lib.value?.locations || []);
    const boards = computed(() => lib.value?.storyboard || lib.value?.storyboards || lib.value?.frames || []);
    return {
      lib,
      err,
      casts,
      bgs,
      boards,
      load,
      url: (p) => assetUrl(props.novelId, p),
    };
  },
  template: `
  <div>
    <h2 class="page-h">素材库</h2>
    <p class="page-lead">定妆 · 场景 BG · 分镜首帧，贯穿后续对镜与成片。</p>
    <div class="row" style="margin-bottom:1rem">
      <button class="ghost" @click="load">刷新</button>
      <button class="ghost" @click="$emit('goto','cast')">← 定妆</button>
      <button class="ghost" @click="$emit('goto','episodes')">对镜·分镜 →</button>
    </div>
    <p v-if="err" class="toast err">{{ err }}</p>
    <section class="block">
      <h3>定妆 {{ casts.length }}</h3>
      <div class="cast-grid">
        <article class="cast-card" v-for="(c,i) in casts" :key="c.name || i">
          <img :src="url(c.path || c.image || (c.images||[])[0])" alt="" />
          <div class="body"><h4>{{ c.name || c.id || "角色" }}</h4><p>{{ c.version || "" }}</p></div>
        </article>
      </div>
      <p v-if="!casts.length" class="empty">暂无定妆图</p>
    </section>
    <section class="block">
      <h3>场景 BG {{ bgs.length }}</h3>
      <div class="cast-grid">
        <article class="cast-card" v-for="(b,i) in bgs" :key="b.name || b.id || i">
          <img :src="url(b.path || b.image || (b.images||[])[0])" alt="" />
          <div class="body"><h4>{{ b.name || b.bg_key || b.id || "场景" }}</h4></div>
        </article>
      </div>
      <p v-if="!bgs.length" class="empty">暂无场景图</p>
    </section>
    <section class="block">
      <h3>分镜 {{ boards.length }}</h3>
      <p v-if="!boards.length" class="empty">暂无分镜首帧</p>
      <div class="cast-grid" v-else>
        <article class="cast-card" v-for="(s,i) in boards.slice(0,24)" :key="s.id || i">
          <img :src="url(s.path || s.image)" alt="" />
          <div class="body"><h4>{{ s.id || s.shot_id || ("镜"+(i+1)) }}</h4></div>
        </article>
      </div>
    </section>
  </div>
  `,
};

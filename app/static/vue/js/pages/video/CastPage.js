import { computed } from "vue";
import { assetUrl } from "../../api.js";

export default {
  name: "CastPage",
  props: {
    novelId: { type: String, required: true },
    project: { type: Object, default: null },
    busy: { type: Boolean, default: false },
  },
  emits: ["cast-ref", "goto"],
  setup(props, { emit }) {
    const chars = computed(() => props.project?.locks?.characters || []);
    const missing = computed(() =>
      chars.value.filter((c) => !(c.ref_images_ready || c.ref_images || []).length && !c.ref_ready)
    );
    function img(c) {
      const refs = c.ref_images_ready || c.ref_images || [];
      const path = refs[0] || c.ref_image || "";
      return assetUrl(props.novelId, path);
    }
    return {
      chars,
      missing,
      img,
      refill: () => emit("cast-ref", { missing_only: true }),
      redraw: () => emit("cast-ref", { force: true }),
      goAssets: () => emit("goto", "assets"),
      goEps: () => emit("goto", "episodes"),
    };
  },
  template: `
  <div>
    <h2 class="page-h">定妆入库</h2>
    <p class="page-lead">角色母版 → 素材库。Flux 生图 · face_id + IP-Adapter 锁脸。缺图 {{ missing.length }} / 共 {{ chars.length }}。</p>
    <div class="row" style="margin-bottom:1rem">
      <button class="primary" :disabled="busy || !missing.length" @click="refill">补全缺失</button>
      <button class="ghost" :disabled="busy || !chars.length" @click="redraw">全部重绘</button>
      <button class="ghost" @click="goAssets">素材库</button>
      <button class="ghost" @click="goEps">对镜·分镜 →</button>
    </div>
    <div v-if="!chars.length" class="empty">尚无定妆角色。请先在提纯页确认设定。</div>
    <div class="cast-grid" v-else>
      <article class="cast-card" v-for="c in chars" :key="c.name || c.face_id">
        <img :src="img(c)" :alt="c.name || '角色'" @error="$event.target.style.opacity=0.25" />
        <div class="body">
          <h4>{{ c.name || "角色" }}</h4>
          <p>{{ (c.ref_images_ready || c.ref_images || []).length || c.ref_ready ? "有图" : "缺图" }} · {{ (c.appearance || c.ref_prompt || "").slice(0, 72) || "—" }}</p>
        </div>
      </article>
    </div>
  </div>
  `,
};

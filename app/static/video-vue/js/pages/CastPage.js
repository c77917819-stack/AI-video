import { computed, reactive, watch } from "vue";
import { assetUrl } from "../../api.js";

export default {
  name: "CastPage",
  props: {
    novelId: { type: String, required: true },
    project: { type: Object, default: null },
    busy: { type: Boolean, default: false },
  },
  emits: ["cast-ref", "cast-master-lock", "cast-body-lock", "goto"],
  setup(props, { emit }) {
    const chars = computed(() => props.project?.locks?.characters || []);
    const locs = computed(() => props.project?.locks?.locations || []);
    const inv = computed(() => props.project?.cast_inventory || null);
    const missing = computed(() =>
      chars.value.filter((c) => !(c.ref_images_ready || c.ref_images || []).length && !c.ref_ready)
    );
    const unlocked = computed(() =>
      chars.value.filter((c) => hasImg(c) && !c.master_locked)
    );
    const prompts = reactive({});

    function syncPrompts(list) {
      for (const c of list || []) {
        const key = c.name || c.face_id;
        if (!key) continue;
        // 始终跟盘上 ref_prompt（英文模板）；重绘后刷新
        prompts[key] = String(c.ref_prompt || "").trim() || String(prompts[key] || "");
      }
    }
    watch(chars, (list) => syncPrompts(list), { immediate: true, deep: true });

    function img(c) {
      const refs = c.ref_images_ready || c.ref_images || [];
      const path = refs[0] || c.ref_image || "";
      return assetUrl(props.novelId, path);
    }

    function keyOf(c) {
      return c.name || c.face_id || "";
    }

    function hasImg(c) {
      return !!(c.ref_ready || (c.ref_images_ready || c.ref_images || []).length);
    }

    function versionLabel(c) {
      const v = String(c.card_version || c.asset_version || "").trim();
      if (v) return v.toUpperCase().startsWith("V") ? v.toUpperCase() : v;
      return hasImg(c) ? "V1" : "待生成";
    }

    function lockState(c) {
      if (!hasImg(c)) return "无图";
      return c.master_locked ? "母版已锁 · 可对镜" : "未锁 · 不可对镜";
    }

    function redrawOne(c) {
      const key = keyOf(c);
      if (!key) return;
      // 母版已锁也可重绘：先解锁再 force（后端 force 也会 unlock）
      if (c.master_locked) {
        emit("cast-body-lock", {
          name: c.name || key,
          unlock: true,
          redraw: true,
          note: String(prompts[key] || "").trim(),
        });
        return;
      }
      emit("cast-ref", {
        name: c.name || key,
        force: true,
        missing_only: false,
        note: String(prompts[key] || "").trim(),
      });
    }

    function toggleLock(c) {
      const key = keyOf(c);
      if (!key || !hasImg(c)) return;
      emit("cast-master-lock", {
        name: c.name || key,
        locked: !c.master_locked,
      });
    }

    return {
      chars,
      locs,
      inv,
      missing,
      unlocked,
      prompts,
      img,
      keyOf,
      hasImg,
      versionLabel,
      lockState,
      redrawOne,
      toggleLock,
      refill: () => emit("cast-ref", { missing_only: true }),
      redrawAll: () => emit("cast-ref", { force: true, missing_only: false }),
      goAssets: () => emit("goto", "assets"),
      goEps: () => emit("goto", "episodes"),
      goPurify: () => emit("goto", "purify"),
    };
  },
  template: `
  <div>
    <h2 class="page-h">定妆入库</h2>
    <p class="page-lead">中文名→英文外貌 · 强制正面/闭嘴/中性/睁眼/灰底 · 风格跟项目。有图后须「锁定母版」才可对镜。缺图 {{ missing.length }} · 未锁 {{ unlocked.length }} / 共 {{ chars.length }}。</p>
    <div class="row" style="margin-bottom:1rem">
      <button class="primary" :disabled="busy || !chars.length || !missing.length" @click="refill">补全缺失</button>
      <button class="ghost" :disabled="busy || !chars.length" @click="redrawAll">全部重绘</button>
      <button class="ghost" @click="goAssets">素材库</button>
      <button class="ghost" @click="goEps">对镜·分镜 →</button>
    </div>
    <div v-if="!chars.length" class="empty cast-empty">
      <p>尚无角色清单。请先在提纯页冻结大纲或确认设定。</p>
      <button type="button" class="primary" @click="goPurify">去确认设定</button>
    </div>
    <template v-else>
      <h3 class="cast-sec-h">角色 · {{ chars.length }}</h3>
      <div class="cast-grid">
        <article class="cast-card cast-card-edit" v-for="c in chars" :key="keyOf(c)" :class="{ 'is-master-locked': !!c.master_locked }">
          <div class="cast-card-media">
            <img :src="img(c)" :alt="c.name || '角色'" @error="$event.target.style.opacity=0.25" />
            <span class="cast-ver" :class="{ 'is-pending': !hasImg(c), 'is-locked': !!c.master_locked }">{{ versionLabel(c) }}</span>
          </div>
          <div class="body">
            <h4>{{ c.name || "角色" }}</h4>
            <p class="muted">{{ lockState(c) }} · Flux~4步</p>
            <label class="field cast-prompt-field">绘画提示词（英文外貌）
              <textarea
                rows="3"
                v-model="prompts[keyOf(c)]"
                :disabled="busy"
                placeholder="front facing, closed mouth, neutral, open eyes, grey bg…"
              ></textarea>
            </label>
            <div class="row cast-card-actions">
              <button type="button" class="primary" :disabled="busy || !keyOf(c)" @click="redrawOne(c)">{{ c.master_locked ? "解锁并重绘" : "重新绘画" }}</button>
              <button
                type="button"
                class="ghost"
                :disabled="busy || !hasImg(c)"
                @click="toggleLock(c)"
              >{{ c.master_locked ? "解锁母版" : "锁定母版" }}</button>
            </div>
          </div>
        </article>
      </div>
      <h3 class="cast-sec-h" style="margin-top:1.25rem">场景 · {{ locs.length }}</h3>
      <ul v-if="locs.length" class="cast-loc-list">
        <li v-for="loc in locs" :key="loc.id || loc.name">
          <strong>{{ loc.name || "场景" }}</strong>
          <span class="muted">{{ (loc.ref_images_ready || loc.ref_images || []).length || loc.ref_ready ? "有底图" : "待生成底图" }}</span>
        </li>
      </ul>
      <p v-else class="muted-line">暂无场景名（大纲/场次补齐后会写入）</p>
    </template>
  </div>
  `,
};

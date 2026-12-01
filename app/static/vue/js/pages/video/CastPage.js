import { computed, onMounted, onUnmounted, reactive, watch } from "vue";
import { assetUrl } from "../../api.js";

const BODY_SLOTS = [
  { id: "face", label: "正面" },
  { id: "side", label: "侧面" },
  { id: "fullbody", label: "全身" },
];

export default {
  name: "CastPage",
  props: {
    novelId: { type: String, required: true },
    project: { type: Object, default: null },
    busy: { type: Boolean, default: false },
  },
  emits: ["cast-ref", "cast-master-lock", "cast-body-lock", "scene-bg", "goto"],
  setup(props, { emit }) {
    const chars = computed(() => props.project?.locks?.characters || []);
    const locs = computed(() => props.project?.locks?.locations || []);
    const inv = computed(() => props.project?.cast_inventory || null);
    const missing = computed(() => chars.value.filter((c) => !hasImg(c)));
    const missingLocs = computed(() => locs.value.filter((l) => !hasLocImg(l)));
    const unlocked = computed(() =>
      chars.value.filter((c) => hasImg(c) && !c.master_locked)
    );
    const prompts = reactive({});
    const locPrompts = reactive({});
    const heights = reactive({});
    const wardrobeModes = reactive({});
    const wardrobeTexts = reactive({});
    const lightbox = reactive({ open: false, src: "", title: "" });

    function syncPrompts(list) {
      for (const c of list || []) {
        const key = c.name || c.face_id;
        if (!key) continue;
        prompts[key] = String(c.ref_prompt || "").trim() || String(prompts[key] || "");
        const h = Number(c.height_cm || c.height || 0);
        if (h >= 120 && h <= 220) heights[key] = h;
        else if (heights[key] == null) heights[key] = c.gender === "女" ? 165 : 175;
        wardrobeModes[key] = c.wardrobe_mode === "多套" ? "多套" : "统一";
        const sets = Array.isArray(c.wardrobe_sets)
          ? c.wardrobe_sets
          : Array.isArray(c.wardrobe)
            ? c.wardrobe
            : [];
        const joined = sets
          .map((x) => String(x || "").trim())
          .filter(Boolean)
          .join("；");
        wardrobeTexts[key] = joined || String(wardrobeTexts[key] || "");
      }
    }
    function syncLocPrompts(list) {
      for (const loc of list || []) {
        const key = locKey(loc);
        if (!key) continue;
        locPrompts[key] =
          String(loc.ref_prompt || "").trim() || String(locPrompts[key] || "");
      }
    }
    watch(chars, (list) => syncPrompts(list), { immediate: true, deep: true });
    watch(locs, (list) => syncLocPrompts(list), { immediate: true, deep: true });

    function readyRefs(c) {
      if (Array.isArray(c.ref_images_ready)) return c.ref_images_ready;
      if (c.ref_ready === false) return [];
      return c.ref_images || [];
    }

    function packOf(c) {
      return c.asset_pack || {};
    }

    function albumSlots(c) {
      const pack = packOf(c);
      const ready = c.asset_pack_ready || {};
      const body = BODY_SLOTS.map((s) => ({
        id: s.id,
        label: s.label,
        path: pack[s.id] || "",
        ready: !!(ready[s.id] || (pack[s.id] && readyRefs(c).includes(pack[s.id]))),
        kind: "body",
      }));
      const wards = Array.isArray(c.wardrobe_assets) ? c.wardrobe_assets : [];
      const wardSlots = wards.map((w, i) => ({
        id: w.slot || `w${i}`,
        label: w.label || `衣${i + 1}`,
        path: w.ref || "",
        ready: !!(ready[w.slot || `w${i}`] || (w.ref && readyRefs(c).includes(w.ref))),
        kind: "wardrobe",
        wardrobe_id: w.id || "",
      }));
      // ensure at least one wardrobe slot shown from text
      if (!wardSlots.length) {
        wardSlots.push({
          id: "w0",
          label: "服装",
          path: "",
          ready: false,
          kind: "wardrobe",
          wardrobe_id: "",
        });
      }
      return [...body, ...wardSlots];
    }

    function slotImg(c, slot) {
      const path = slot.path || (slot.id === "face" ? c.master_ref : "") || "";
      return path ? assetUrl(props.novelId, path) : "";
    }

    function img(c) {
      const pack = packOf(c);
      const path = pack.face || readyRefs(c)[0] || c.ref_image || c.master_ref || "";
      return assetUrl(props.novelId, path);
    }

    function locKey(loc) {
      return loc.name || loc.bg_key || loc.id || "";
    }

    function locReadyRefs(loc) {
      if (Array.isArray(loc.ref_images_ready)) return loc.ref_images_ready;
      if (loc.ref_ready === false) return [];
      return loc.ref_images || [];
    }

    function locImg(loc) {
      const refs = locReadyRefs(loc);
      const path = refs[0] || loc.ref_image || loc.bg_image || "";
      return assetUrl(props.novelId, path);
    }

    function keyOf(c) {
      return c.name || c.face_id || "";
    }

    function hasImg(c) {
      const pack = packOf(c);
      const ready = c.asset_pack_ready || {};
      if (ready.face) return true;
      if (pack.face && readyRefs(c).includes(pack.face)) return true;
      if (typeof c.ref_ready === "boolean") return !!c.ref_ready && readyRefs(c).length > 0;
      return readyRefs(c).length > 0;
    }

    function hasLocImg(loc) {
      if (typeof loc.ref_ready === "boolean") {
        return !!loc.ref_ready && locReadyRefs(loc).length > 0;
      }
      return locReadyRefs(loc).length > 0;
    }

    function locState(loc) {
      return hasLocImg(loc) ? "有底图" : "待生成底图";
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

    function persistBody(c, { unlock = false, redraw = false, slot = "face" } = {}) {
      const key = keyOf(c);
      if (!key) return;
      emit("cast-body-lock", {
        name: c.name || key,
        height_cm: Number(heights[key]) || undefined,
        wardrobe_mode: wardrobeModes[key] || "统一",
        wardrobe: String(wardrobeTexts[key] || "").trim(),
        unlock: !!(unlock || (redraw && slot === "face" && c.master_locked)),
        redraw: !!redraw,
        slot,
        note: String(prompts[key] || "").trim(),
      });
    }

    function openLightbox(src, title) {
      if (!src) return;
      lightbox.src = src;
      lightbox.title = title || "";
      lightbox.open = true;
    }

    function closeLightbox() {
      lightbox.open = false;
      lightbox.src = "";
      lightbox.title = "";
    }

    function onLightboxKey(e) {
      if (e.key === "Escape" && lightbox.open) closeLightbox();
    }

    onMounted(() => document.addEventListener("keydown", onLightboxKey));
    onUnmounted(() => document.removeEventListener("keydown", onLightboxKey));

    function onAlbumSlotClick(c, slot) {
      const src = slotImg(c, slot);
      if (slot?.ready && src) {
        openLightbox(src, `${c.name || "角色"} · ${slot.label || slot.id}`);
        return;
      }
      redrawSlot(c, slot);
    }

    function redrawSlot(c, slot, ev) {
      if (ev?.stopPropagation) ev.stopPropagation();
      const key = keyOf(c);
      if (!key || !slot?.id) return;
      const needUnlock = slot.id === "face" && c.master_locked;
      if (needUnlock) {
        persistBody(c, { unlock: true, redraw: true, slot: slot.id });
        return;
      }
      // persist height/wardrobe text silently before drawing clothing/body slots
      persistBody(c, { unlock: false, redraw: false, slot: slot.id });
      emit("cast-ref", {
        name: c.name || key,
        force: true,
        missing_only: false,
        slot: slot.id,
        note: String(prompts[key] || "").trim(),
      });
    }

    function redrawOne(c) {
      redrawSlot(c, { id: "face", label: "正面" });
    }

    function previewLoc(loc) {
      if (!hasLocImg(loc)) return;
      openLightbox(locImg(loc), loc.name || "场景");
    }

    function redrawLoc(loc) {
      const key = locKey(loc);
      if (!key) return;
      emit("scene-bg", {
        name: loc.name || key,
        path: (locReadyRefs(loc)[0] || (loc.ref_images || [])[0] || "") || "",
        note: String(locPrompts[key] || "").trim(),
        force: !hasLocImg(loc),
      });
    }

    function toggleLock(c) {
      const key = keyOf(c);
      if (!key || !hasImg(c)) return;
      // lock path: persist body fields then toggle
      persistBody(c, { unlock: false, redraw: false });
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
      missingLocs,
      unlocked,
      prompts,
      locPrompts,
      heights,
      wardrobeModes,
      wardrobeTexts,
      albumSlots,
      slotImg,
      img,
      locImg,
      locKey,
      keyOf,
      hasImg,
      hasLocImg,
      locState,
      versionLabel,
      lockState,
      lightbox,
      openLightbox,
      closeLightbox,
      onAlbumSlotClick,
      redrawSlot,
      redrawOne,
      redrawLoc,
      previewLoc,
      toggleLock,
      refill: () => {
        emit("cast-ref", { missing_only: true });
        if (missingLocs.value.length) {
          for (const loc of missingLocs.value) redrawLoc(loc);
        }
      },
      redrawAll: () => emit("cast-ref", { force: true, missing_only: false, slot: "face" }),
      goAssets: () => emit("goto", "assets"),
      goEps: () => emit("goto", "episodes"),
      goPurify: () => emit("goto", "purify"),
    };
  },
  template: `
  <div>
    <h2 class="page-h">定妆入库</h2>
    <p class="page-lead">资产包：正面/侧面/全身 + 服装参考图。分镜按景别选槽；FaceID 用正面，服装用 wardrobe_id 双绑。缺图 {{ missing.length }} · 场景缺图 {{ missingLocs.length }} · 未锁 {{ unlocked.length }} / 共 {{ chars.length }}。</p>
    <div class="row" style="margin-bottom:1rem">
      <button class="primary" :disabled="busy || (!missing.length && !missingLocs.length)" @click="refill">补全缺失</button>
      <button class="ghost" :disabled="busy || !chars.length" @click="redrawAll">全部重绘正面</button>
      <button class="ghost" @click="goAssets">素材库</button>
      <button class="ghost" @click="goEps">对镜·分镜 →</button>
    </div>
    <div v-if="!chars.length" class="empty cast-empty">
      <p>尚无角色清单。请先在提纯页「确认冻结进 B」或「确认设定」；分片启动时也会自动抽取角色+场景。</p>
      <button type="button" class="primary" @click="goPurify">回提纯 · 冻结/确认</button>
    </div>
    <template v-else>
      <h3 class="cast-sec-h">角色 · {{ chars.length }}</h3>
      <div class="cast-grid cast-grid-compact">
        <article class="cast-card cast-card-edit cast-card-compact" v-for="c in chars" :key="keyOf(c)" :class="{ 'is-master-locked': !!c.master_locked }">
          <div class="cast-album" role="group" :aria-label="(c.name || '角色') + ' 资产包'">
            <div
              v-for="slot in albumSlots(c)"
              :key="slot.id"
              class="cast-album-slot"
              :class="{ 'is-ready': slot.ready, 'is-wardrobe': slot.kind === 'wardrobe' }"
              role="button"
              tabindex="0"
              :title="slot.ready ? ('点击放大 · ' + slot.label) : ('生成 · ' + slot.label)"
              @click="onAlbumSlotClick(c, slot)"
              @keydown.enter.prevent="onAlbumSlotClick(c, slot)"
              @keydown.space.prevent="onAlbumSlotClick(c, slot)"
            >
              <img v-if="slot.ready && slotImg(c, slot)" :src="slotImg(c, slot)" :alt="slot.label" @error="$event.target.style.opacity=0.25" />
              <div v-else class="cast-album-ph">{{ slot.ready ? slot.label : '待生成' }}</div>
              <span class="cast-album-tag">{{ slot.label }}</span>
              <button
                v-if="slot.ready"
                type="button"
                class="cast-album-redraw"
                :disabled="busy || !keyOf(c)"
                :title="'重绘 · ' + slot.label"
                @click="redrawSlot(c, slot, $event)"
              >↻</button>
            </div>
            <span class="cast-ver" :class="{ 'is-pending': !hasImg(c), 'is-locked': !!c.master_locked }">{{ versionLabel(c) }}</span>
          </div>
          <div class="cast-card-below">
            <div class="cast-card-meta">
              <div class="cast-card-head">
                <h4>{{ c.name || "角色" }}</h4>
                <p class="muted">{{ lockState(c) }} · FaceID+服装双绑</p>
              </div>
              <div class="row cast-body-row">
                <label class="field cast-h-field">身高
                  <input type="number" min="120" max="220" v-model.number="heights[keyOf(c)]" :disabled="busy" />
                </label>
                <label class="field cast-w-field">服装
                  <select v-model="wardrobeModes[keyOf(c)]" :disabled="busy">
                    <option value="统一">统一</option>
                    <option value="多套">多套</option>
                  </select>
                </label>
                <label class="field cast-w-text">描述
                  <input
                    type="text"
                    v-model="wardrobeTexts[keyOf(c)]"
                    :disabled="busy"
                    placeholder="深色夹克 / 多套用；分隔"
                  />
                </label>
              </div>
            </div>
            <div class="cast-card-actions">
              <button type="button" class="primary" :disabled="busy || !keyOf(c)" @click="redrawOne(c)">
                {{ c.master_locked ? "解锁重绘正面" : "重绘正面" }}
              </button>
              <button
                type="button"
                class="ghost"
                :disabled="busy || !hasImg(c)"
                @click="toggleLock(c)"
              >{{ c.master_locked ? "解锁" : "锁定" }}</button>
            </div>
          </div>
          <details class="cast-prompt-fold">
            <summary>绘画提示词（默认折叠）</summary>
            <label class="field cast-prompt-field">
              <textarea
                rows="3"
                v-model="prompts[keyOf(c)]"
                :disabled="busy"
                placeholder="front facing, closed mouth, neutral, open eyes, grey bg…"
              ></textarea>
            </label>
          </details>
        </article>
      </div>
      <h3 class="cast-sec-h" style="margin-top:1.25rem">场景 · {{ locs.length }}</h3>
      <div v-if="locs.length" class="cast-grid cast-grid-compact">
        <article class="cast-card cast-card-edit cast-card-compact" v-for="loc in locs" :key="locKey(loc)">
          <div
            class="cast-card-media"
            :class="{ 'is-previewable': hasLocImg(loc) }"
            :title="hasLocImg(loc) ? '点击放大预览' : ''"
            @click="previewLoc(loc)"
          >
            <img v-if="hasLocImg(loc)" :src="locImg(loc)" :alt="loc.name || '场景'" @error="$event.target.style.opacity=0.25" />
            <div v-else class="cast-media-ph">待生成</div>
            <span class="cast-ver" :class="{ 'is-pending': !hasLocImg(loc) }">{{ locState(loc) }}</span>
          </div>
          <div class="cast-card-below">
            <div class="cast-card-meta">
              <div class="cast-card-head">
                <h4>{{ loc.name || "场景" }}</h4>
                <p class="muted">{{ locState(loc) }} · 项目风格空镜</p>
              </div>
            </div>
            <div class="cast-card-actions">
              <button type="button" class="primary" :disabled="busy || !locKey(loc)" @click="redrawLoc(loc)">
                {{ hasLocImg(loc) ? "重新绘画" : "生成底图" }}
              </button>
            </div>
          </div>
          <details class="cast-prompt-fold">
            <summary>场景提示词（默认折叠）</summary>
            <label class="field cast-prompt-field">
              <textarea
                rows="2"
                v-model="locPrompts[locKey(loc)]"
                :disabled="busy"
                placeholder="empty establishing background, no people…"
              ></textarea>
            </label>
          </details>
        </article>
      </div>
      <p v-else class="muted-line">暂无场景名（大纲/场次补齐后会写入）</p>
    </template>
    <div
      v-if="lightbox.open"
      class="cast-lightbox on"
      role="dialog"
      aria-modal="true"
      :aria-label="lightbox.title || '定妆预览'"
      @click.self="closeLightbox"
    >
      <button type="button" class="cast-lightbox-close" aria-label="关闭" @click="closeLightbox">×</button>
      <figure>
        <img :src="lightbox.src" :alt="lightbox.title || '定妆'" />
        <figcaption>{{ lightbox.title }}</figcaption>
      </figure>
    </div>
  </div>
  `,
};

import { computed, reactive, watch } from "vue";
import { assetUrl } from "../../api.js";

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

    function syncPrompts(list) {
      for (const c of list || []) {
        const key = c.name || c.face_id;
        if (!key) continue;
        // 始终跟盘上 ref_prompt（英文模板）；重绘后刷新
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
      // Prefer disk-verified ready list when present (incl. empty array)
      if (Array.isArray(c.ref_images_ready)) return c.ref_images_ready;
      if (c.ref_ready === false) return [];
      return c.ref_images || [];
    }

    function img(c) {
      const refs = readyRefs(c);
      const path = refs[0] || c.ref_image || c.master_ref || "";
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
      return c.master_locked ? "母版已锁 · 可对镜 · 重绘会先解锁" : "未锁 · 不可对镜";
    }

    function bodyHint(c) {
      const key = keyOf(c);
      const h = heights[key] || c.height_cm || "—";
      const mode = wardrobeModes[key] || c.wardrobe_mode || "统一";
      return `${h}cm · 服装${mode}（全片共用）`;
    }

    function saveBody(c, { unlock = false, redraw = false } = {}) {
      const key = keyOf(c);
      if (!key) return;
      emit("cast-body-lock", {
        name: c.name || key,
        height_cm: Number(heights[key]) || undefined,
        wardrobe_mode: wardrobeModes[key] || "统一",
        wardrobe: String(wardrobeTexts[key] || "").trim(),
        unlock: !!(unlock || redraw || c.master_locked),
        redraw: !!redraw,
        note: String(prompts[key] || "").trim(),
      });
    }

    function redrawOne(c) {
      const key = keyOf(c);
      if (!key) return;
      // 母版已锁：先存体型/服装并解锁，再 force 重绘（后端也会 unlock）
      if (c.master_locked) {
        saveBody(c, { unlock: true, redraw: true });
        return;
      }
      emit("cast-ref", {
        name: c.name || key,
        force: true,
        missing_only: false,
        note: String(prompts[key] || "").trim(),
      });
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
      img,
      locImg,
      locKey,
      keyOf,
      hasImg,
      hasLocImg,
      locState,
      versionLabel,
      lockState,
      bodyHint,
      saveBody,
      redrawOne,
      redrawLoc,
      toggleLock,
      refill: () => {
        emit("cast-ref", { missing_only: true });
        if (missingLocs.value.length) {
          for (const loc of missingLocs.value) redrawLoc(loc);
        }
      },
      redrawAll: () => emit("cast-ref", { force: true, missing_only: false }),
      goAssets: () => emit("goto", "assets"),
      goEps: () => emit("goto", "episodes"),
      goPurify: () => emit("goto", "purify"),
    };
  },
  template: `
  <div>
    <h2 class="page-h">定妆入库</h2>
    <p class="page-lead">中文名→英文外貌 · 强制正面/闭嘴/中性/睁眼/灰底 · 风格跟项目。提纯/分片完成后会自动开画缺图（不必先点补全）。有图后须「锁定母版」才可对镜；已锁也可重绘（会先解锁）。身高/服装写入全片锁，各集共用。缺图 {{ missing.length }} · 场景缺图 {{ missingLocs.length }} · 未锁 {{ unlocked.length }} / 共 {{ chars.length }}。</p>
    <div class="row" style="margin-bottom:1rem">
      <button class="primary" :disabled="busy || (!missing.length && !missingLocs.length)" @click="refill">补全缺失</button>
      <button class="ghost" :disabled="busy || !chars.length" @click="redrawAll">全部重绘</button>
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
          <div class="cast-card-top">
            <div class="cast-card-media">
              <img v-if="hasImg(c)" :src="img(c)" :alt="c.name || '角色'" @error="$event.target.style.opacity=0.25" />
              <div v-else class="cast-media-ph">待生成</div>
              <span class="cast-ver" :class="{ 'is-pending': !hasImg(c), 'is-locked': !!c.master_locked }">{{ versionLabel(c) }}</span>
            </div>
            <div class="body">
              <div class="cast-card-head">
                <h4>{{ c.name || "角色" }}</h4>
                <p class="muted">{{ lockState(c) }}</p>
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
                    placeholder="深色夹克 / 多套用换行"
                  />
                </label>
              </div>
              <div class="row cast-card-actions">
                <button type="button" class="primary" :disabled="busy || !keyOf(c)" @click="redrawOne(c)">
                  {{ c.master_locked ? "解锁并重绘" : "重新绘画" }}
                </button>
                <button type="button" class="ghost" :disabled="busy || !keyOf(c)" @click="saveBody(c)">保存体型</button>
                <button
                  type="button"
                  class="ghost"
                  :disabled="busy || !hasImg(c)"
                  @click="toggleLock(c)"
                >{{ c.master_locked ? "解锁" : "锁定" }}</button>
              </div>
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
          <div class="cast-card-top">
            <div class="cast-card-media">
              <img v-if="hasLocImg(loc)" :src="locImg(loc)" :alt="loc.name || '场景'" @error="$event.target.style.opacity=0.25" />
              <div v-else class="cast-media-ph">待生成</div>
              <span class="cast-ver" :class="{ 'is-pending': !hasLocImg(loc) }">{{ locState(loc) }}</span>
            </div>
            <div class="body">
              <div class="cast-card-head">
                <h4>{{ loc.name || "场景" }}</h4>
                <p class="muted">{{ locState(loc) }} · 项目风格空镜</p>
              </div>
              <div class="row cast-card-actions">
                <button type="button" class="primary" :disabled="busy || !locKey(loc)" @click="redrawLoc(loc)">
                  {{ hasLocImg(loc) ? "重新绘画" : "生成底图" }}
                </button>
              </div>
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
  </div>
  `,
};

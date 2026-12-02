import { computed, onMounted, onUnmounted, reactive, ref, watch } from "vue";
import { assetUrl } from "../../api.js";

const BODY_SLOTS = [
  { id: "face", label: "正面" },
  { id: "fullbody", label: "全身" },
  { id: "side", label: "侧面" },
];

export default {
  name: "CastPage",
  props: {
    novelId: { type: String, required: true },
    project: { type: Object, default: null },
    busy: { type: Boolean, default: false },
    jobAlive: { type: Boolean, default: false },
    toast: { type: Function, default: null },
  },
  emits: ["cast-ref", "cast-master-lock", "cast-body-lock", "scene-bg", "refill-visuals", "goto"],
  setup(props, { emit }) {
    const chars = computed(() => props.project?.locks?.characters || []);
    const locs = computed(() => props.project?.locks?.locations || []);
    const inv = computed(() => props.project?.cast_inventory || null);
    const missing = computed(() => chars.value.filter((c) => !hasImg(c)));
    const missingLocs = computed(() => locs.value.filter((l) => !hasLocImg(l)));
    const unlocked = computed(() =>
      chars.value.filter((c) => hasImg(c) && !c.master_locked)
    );
    /** 正面有了但 album 槽（全身/侧面/服装）未齐 */
    const incompletePacks = computed(() =>
      chars.value.filter((c) => hasImg(c) && albumSlots(c).some((s) => !s.ready))
    );
    /** 图齐但未锁 → 可一键锁定进对镜 */
    const readyUnlocked = computed(() =>
      unlocked.value.filter((c) => albumSlots(c).every((s) => s.ready))
    );
    const checklistSummary = computed(() => props.project?.visual_checklist?.summary || null);
    const canRefill = computed(
      () =>
        chars.value.length > 0 ||
        locs.value.length > 0 ||
        missing.value.length > 0 ||
        missingLocs.value.length > 0 ||
        incompletePacks.value.length > 0 ||
        readyUnlocked.value.length > 0
    );
    const refillLabel = computed(() => {
      const sum = checklistSummary.value;
      const need =
        Number(sum?.cast_needed || 0) +
        Number(sum?.scene_needed || 0) +
        missing.value.length +
        incompletePacks.value.length +
        missingLocs.value.length;
      const lockN = readyUnlocked.value.length || Number(sum?.cast_done || 0);
      if (need > 0 && readyUnlocked.value.length > 0) return "补全缺失并锁定";
      if (need > 0) return "补全缺失 · 全书";
      if (readyUnlocked.value.length > 0) return `锁定已齐 · ${readyUnlocked.value.length}`;
      return "重扫全书清单";
    });
    const refillTitle = computed(() => {
      const sum = checklistSummary.value;
      const bits = ["按全书剧本 visual-checklist（非仅当前集）"];
      if (sum) {
        bits.push(
          `清单 角色 needed ${sum.cast_needed || 0}/locked ${sum.cast_locked || 0} · 场景 needed ${sum.scene_needed || 0}`
        );
      }
      if (missing.value.length) bits.push(`缺正面 ${missing.value.length}`);
      if (incompletePacks.value.length) bits.push(`资产包未齐 ${incompletePacks.value.length}`);
      if (missingLocs.value.length) bits.push(`场景缺图 ${missingLocs.value.length}`);
      if (readyUnlocked.value.length) bits.push(`已齐未锁 ${readyUnlocked.value.length}`);
      return bits.join(" · ");
    });
    const STYLE_LABELS = {
      live: "真人",
      "3d": "3D",
      anime: "二次元",
      anime_90s: "90年代二次元",
      comic: "漫画",
      ink: "水墨",
    };
    const styleLockedId = computed(() => {
      const p = props.project || {};
      const raw =
        p.style_locked ||
        p.render?.style ||
        p.locks?.style?.visual_style ||
        "";
      return String(raw || "").trim().toLowerCase();
    });
    const styleLockedLabel = computed(() => {
      const p = props.project || {};
      const fromRender = String(p.render?.style_label || "").trim();
      const fromLocks = String(p.locks?.style?.visual_style_label || p.locks?.style?.medium || "").trim();
      const id = styleLockedId.value;
      if (fromRender) return fromRender;
      if (fromLocks) return fromLocks;
      if (id && STYLE_LABELS[id]) return STYLE_LABELS[id];
      return id ? id.toUpperCase() : "未锁定";
    });
    const styleLockedChip = computed(() => {
      const id = styleLockedId.value;
      const label = styleLockedLabel.value;
      if (!id && label === "未锁定") return "风格未锁定";
      const idShow = id === "3d" ? "3D" : id || "";
      return idShow && label && label.toLowerCase() !== idShow.toLowerCase()
        ? `风格锁定 · ${label}（${idShow}）`
        : `风格锁定 · ${label || idShow}`;
    });
    const prompts = reactive({});
    const locPrompts = reactive({});
    const heights = reactive({});
    const wardrobeModes = reactive({});
    const wardrobeTexts = reactive({});
    const lightbox = reactive({
      open: false,
      src: "",
      title: "",
      prompt: "",
      metaLine: "",
      loadingMeta: false,
      kind: "", // cast | loc
      name: "",
      slotId: "",
      slotLabel: "",
      relPath: "",
      canRegen: false,
      regenerating: false,
      regenNote: "",
    });
    const regenSawBusy = ref(false);
    let regenWatchTimer = 0;

    function tip(msg, kind) {
      if (typeof props.toast === "function") props.toast(msg, kind);
    }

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

    function relSibling(rel, suffix) {
      const raw = String(rel || "").trim();
      if (!raw) return "";
      const i = raw.lastIndexOf(".");
      const base = i > 0 ? raw.slice(0, i) : raw;
      return `${base}${suffix}`;
    }

    function formatMetaLine(meta) {
      if (!meta || typeof meta !== "object") return "";
      const bits = [];
      if (meta.provider) bits.push(String(meta.provider));
      if (meta.width && meta.height) bits.push(`${meta.width}×${meta.height}`);
      if (meta.steps != null) bits.push(`steps ${meta.steps}`);
      if (meta.seed != null && meta.seed !== "") bits.push(`seed ${meta.seed}`);
      if (meta.luma != null) bits.push(`luma ${meta.luma}`);
      if (meta.face_lock_mode) bits.push(String(meta.face_lock_mode));
      else if (meta.flux_note) bits.push(String(meta.flux_note).slice(0, 48));
      if (meta.ip_adapter_applied) bits.push("IP on");
      return bits.filter(Boolean).join(" · ");
    }

    async function loadLightboxSidecars(relPath, fallbackPrompt) {
      lightbox.loadingMeta = true;
      lightbox.prompt = String(fallbackPrompt || "").trim();
      lightbox.metaLine = "";
      try {
        const txtRel = relSibling(relPath, ".txt");
        const metaRel = relSibling(relPath, ".meta.json");
        const jobs = [];
        if (txtRel) {
          jobs.push(
            fetch(assetUrl(props.novelId, txtRel), { cache: "no-store" })
              .then((r) => (r.ok ? r.text() : ""))
              .then((t) => {
                const s = String(t || "").trim();
                if (s) lightbox.prompt = s.slice(0, 4000);
              })
              .catch(() => {})
          );
        }
        if (metaRel) {
          jobs.push(
            fetch(assetUrl(props.novelId, metaRel), { cache: "no-store" })
              .then((r) => (r.ok ? r.json() : null))
              .then((m) => {
                if (!m) return;
                lightbox.metaLine = formatMetaLine(m);
                if (!lightbox.prompt) {
                  for (const k of ["prompt", "subtitle", "ref_prompt", "final_prompt"]) {
                    if (typeof m[k] === "string" && m[k].trim()) {
                      lightbox.prompt = m[k].trim().slice(0, 4000);
                      break;
                    }
                  }
                }
              })
              .catch(() => {})
          );
        }
        await Promise.all(jobs);
      } finally {
        lightbox.loadingMeta = false;
      }
    }

    function openLightbox(opts = {}) {
      const src = opts.src || "";
      if (!src && !opts.allowEmpty) return;
      lightbox.src = src;
      lightbox.title = opts.title || "";
      lightbox.kind = opts.kind || "";
      lightbox.name = opts.name || "";
      lightbox.slotId = opts.slotId || "";
      lightbox.slotLabel = opts.slotLabel || "";
      lightbox.relPath = opts.relPath || "";
      lightbox.canRegen = !!opts.canRegen;
      lightbox.prompt = String(opts.fallbackPrompt || "").trim();
      lightbox.metaLine = "";
      lightbox.regenerating = false;
      lightbox.regenNote = "";
      regenSawBusy.value = false;
      if (regenWatchTimer) {
        clearTimeout(regenWatchTimer);
        regenWatchTimer = 0;
      }
      lightbox.open = true;
      if (lightbox.relPath) loadLightboxSidecars(lightbox.relPath, lightbox.prompt);
    }

    function closeLightbox() {
      lightbox.open = false;
      lightbox.src = "";
      lightbox.title = "";
      lightbox.prompt = "";
      lightbox.metaLine = "";
      lightbox.loadingMeta = false;
      lightbox.kind = "";
      lightbox.name = "";
      lightbox.slotId = "";
      lightbox.slotLabel = "";
      lightbox.relPath = "";
      lightbox.canRegen = false;
      lightbox.regenerating = false;
      lightbox.regenNote = "";
      regenSawBusy.value = false;
      if (regenWatchTimer) {
        clearTimeout(regenWatchTimer);
        regenWatchTimer = 0;
      }
    }

    function currentLightboxAsset() {
      if (lightbox.kind === "loc" && lightbox.name) {
        const loc = locs.value.find((l) => locKey(l) === lightbox.name || l.name === lightbox.name);
        if (!loc) return { src: "", rel: lightbox.relPath || "" };
        const rel = (locReadyRefs(loc)[0] || (loc.ref_images || [])[0] || "") || lightbox.relPath || "";
        return { src: rel ? assetUrl(props.novelId, rel) : "", rel };
      }
      if (lightbox.kind === "cast" && lightbox.name && lightbox.slotId) {
        const c = chars.value.find((x) => keyOf(x) === lightbox.name || x.name === lightbox.name);
        if (!c) return { src: "", rel: lightbox.relPath || "" };
        const slot = albumSlots(c).find((s) => s.id === lightbox.slotId) || {
          id: lightbox.slotId,
          path: "",
        };
        const rel =
          slot.path ||
          (slot.id === "face" ? c.master_ref : "") ||
          lightbox.relPath ||
          "";
        return { src: rel ? assetUrl(props.novelId, rel) : "", rel };
      }
      return { src: "", rel: lightbox.relPath || "" };
    }

    function finishLightboxRegen(ok, errMsg) {
      if (!lightbox.regenerating) return;
      lightbox.regenerating = false;
      lightbox.regenNote = "";
      regenSawBusy.value = false;
      if (regenWatchTimer) {
        clearTimeout(regenWatchTimer);
        regenWatchTimer = 0;
      }
      const label = lightbox.slotLabel || lightbox.title || "定妆";
      if (!ok) {
        tip(errMsg || `重新生成失败 · ${label}`, "err");
        return;
      }
      const next = currentLightboxAsset();
      if (next.rel) lightbox.relPath = next.rel;
      if (next.src) lightbox.src = next.src;
      if (lightbox.relPath) loadLightboxSidecars(lightbox.relPath, lightbox.prompt);
      tip(`重新生成完成 · ${label}`, "ok");
    }

    function beginLightboxRegen(note) {
      lightbox.regenerating = true;
      lightbox.regenNote = note || "排队生成中…";
      regenSawBusy.value = !!(props.busy || props.jobAlive);
      tip(lightbox.regenNote);
      if (regenWatchTimer) clearTimeout(regenWatchTimer);
      // If parent never flips busy (emit dropped), clear stuck loading
      regenWatchTimer = setTimeout(() => {
        if (lightbox.regenerating && !props.busy && !props.jobAlive && !regenSawBusy.value) {
          finishLightboxRegen(false, "重新生成未启动，请重试");
        }
      }, 8000);
    }

    function onLightboxKey(e) {
      if (e.key === "Escape" && lightbox.open) closeLightbox();
    }

    onMounted(() => document.addEventListener("keydown", onLightboxKey));
    onUnmounted(() => {
      document.removeEventListener("keydown", onLightboxKey);
      if (regenWatchTimer) {
        clearTimeout(regenWatchTimer);
        regenWatchTimer = 0;
      }
    });

    function onAlbumSlotClick(c, slot) {
      const key = keyOf(c);
      const rel =
        slot?.path ||
        (slot?.id === "face" ? c.master_ref || packOf(c).face : "") ||
        "";
      const src = slotImg(c, slot);
      if (slot?.ready && src) {
        openLightbox({
          src,
          title: `${c.name || "角色"} · ${slot.label || slot.id}`,
          kind: "cast",
          name: c.name || key,
          slotId: slot.id,
          slotLabel: slot.label || slot.id,
          relPath: rel,
          canRegen: !!key,
          fallbackPrompt: String(prompts[key] || c.ref_prompt || "").trim(),
        });
        return;
      }
      // empty slot → still open panel with regen, or kick generate
      if (key && slot?.id) {
        openLightbox({
          src: "",
          title: `${c.name || "角色"} · ${slot.label || slot.id}（待生成）`,
          kind: "cast",
          name: c.name || key,
          slotId: slot.id,
          slotLabel: slot.label || slot.id,
          relPath: rel || `locks/refs/${(c.name || key)}_${slot.id === "w0" ? "ward0" : slot.id}.png`,
          canRegen: true,
          allowEmpty: true,
          fallbackPrompt: String(prompts[key] || c.ref_prompt || "").trim(),
        });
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

    function regenFromLightbox() {
      if (!lightbox.canRegen || props.busy || lightbox.regenerating) return;
      const label = lightbox.slotLabel || lightbox.title || "定妆";
      beginLightboxRegen(`重新生成 · ${label}…`);
      if (lightbox.kind === "loc" && lightbox.name) {
        const loc = locs.value.find((l) => locKey(l) === lightbox.name || l.name === lightbox.name);
        if (loc) redrawLoc(loc);
        else finishLightboxRegen(false, "场景不存在");
        return;
      }
      if (lightbox.kind === "cast" && lightbox.name && lightbox.slotId) {
        const c = chars.value.find((x) => keyOf(x) === lightbox.name || x.name === lightbox.name);
        if (c) redrawSlot(c, { id: lightbox.slotId, label: lightbox.slotLabel || lightbox.slotId });
        else {
          emit("cast-ref", {
            name: lightbox.name,
            force: true,
            missing_only: false,
            slot: lightbox.slotId,
            note: String(prompts[lightbox.name] || "").trim(),
          });
        }
        return;
      }
      finishLightboxRegen(false, "无法重新生成");
    }

    watch(
      () => [props.busy, props.jobAlive],
      ([busy, alive], [prevBusy, prevAlive]) => {
        if (!lightbox.regenerating) return;
        if (busy || alive) {
          regenSawBusy.value = true;
          lightbox.regenNote = `生成中…${lightbox.slotLabel ? " · " + lightbox.slotLabel : ""}`;
          tip(lightbox.regenNote);
          return;
        }
        if (regenSawBusy.value || prevBusy || prevAlive) {
          finishLightboxRegen(true);
        }
      }
    );

    watch(
      () => props.project,
      () => {
        if (!lightbox.open || !lightbox.regenerating) return;
        const next = currentLightboxAsset();
        // While regenerating, only refresh when we already saw busy and job settled;
        // mid-flight path flicker is ignored until busy falls.
        if (!props.busy && !props.jobAlive && regenSawBusy.value && next.src) {
          finishLightboxRegen(true);
        }
      },
      { deep: true }
    );

    function redrawOne(c) {
      redrawSlot(c, { id: "face", label: "正面" });
    }

    function previewLoc(loc) {
      if (!hasLocImg(loc)) return;
      const key = locKey(loc);
      const rel = (locReadyRefs(loc)[0] || (loc.ref_images || [])[0] || "") || "";
      openLightbox({
        src: locImg(loc),
        title: loc.name || "场景",
        kind: "loc",
        name: key,
        slotId: "",
        slotLabel: "场景",
        relPath: rel,
        canRegen: !!key,
        fallbackPrompt: String(locPrompts[key] || loc.ref_prompt || "").trim(),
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
      styleLockedId,
      styleLockedLabel,
      styleLockedChip,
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
      regenFromLightbox,
      redrawOne,
      redrawLoc,
      previewLoc,
      toggleLock,
      refill: () => {
        // 全书剧本清单：扫全部分集角色/场景 → 补 needed → 锁定已齐未锁
        emit("refill-visuals", { scope: "full_screenplay" });
      },
      redrawAll: () => emit("cast-ref", { force: true, missing_only: false, slot: "face" }),
      goAssets: () => emit("goto", "assets"),
      goEps: () => emit("goto", "episodes"),
      goPurify: () => emit("goto", "purify"),
      incompletePacks,
      readyUnlocked,
      canRefill,
      refillLabel,
      refillTitle,
    };
  },
  template: `
  <div>
    <h2 class="page-h">定妆入库</h2>
    <p class="page-lead">资产包：正面/侧面/全身 + 服装参考图（全书剧本清单，非仅 E01）。缺图 {{ missing.length }} · 包未齐 {{ incompletePacks.length }} · 场景缺图 {{ missingLocs.length }} · 已齐未锁 {{ readyUnlocked.length }} · 未锁 {{ unlocked.length }} / 共 {{ chars.length }}。清单：docs/visual-checklist.md。「补全缺失」= 按清单扫全书 needed 并锁定已齐。</p>
    <div class="cast-style-lock-row" aria-label="项目风格锁定（只读）">
      <span class="cast-style-lock-chip" :title="'style_locked=' + (styleLockedId || '—')">{{ styleLockedChip }}</span>
      <span class="muted cast-style-lock-hint">只读 · 跟提纯确认，定妆/场景重绘跟此锁定</span>
    </div>
    <div class="row" style="margin-bottom:1rem">
      <button class="primary" :disabled="busy || !canRefill" :title="refillTitle" @click="refill">{{ refillLabel }}</button>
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
                <p class="muted">{{ lockState(c) }} · FaceID+服装双绑 · {{ styleLockedLabel }}</p>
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
                <p class="muted">{{ locState(loc) }} · {{ styleLockedChip }} · 空镜</p>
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
      <div class="cast-lightbox-panel" @click.stop>
        <figure class="cast-lightbox-media" :class="{ 'is-loading': lightbox.regenerating }">
          <img
            v-if="lightbox.src"
            :src="lightbox.src"
            :alt="lightbox.title || '定妆'"
            :class="{ 'is-dim': lightbox.regenerating }"
          />
          <div v-else class="cast-lightbox-empty">尚无成图 · 可点重新生成</div>
          <div
            v-if="lightbox.regenerating"
            class="cast-lightbox-loading"
            role="status"
            aria-live="polite"
          >{{ lightbox.regenNote || '生成中…' }}</div>
          <figcaption>{{ lightbox.title }}</figcaption>
        </figure>
        <aside class="cast-lightbox-side">
          <div class="cast-lightbox-style" aria-label="项目风格锁定（只读）">
            <strong>项目风格</strong>
            <p><span class="cast-style-lock-chip">{{ styleLockedChip }}</span> <span class="muted">只读</span></p>
          </div>
          <div class="cast-lightbox-meta" v-if="lightbox.metaLine || lightbox.loadingMeta">
            <strong>生成信息</strong>
            <p>{{ lightbox.loadingMeta ? '读取中…' : lightbox.metaLine }}</p>
          </div>
          <div class="cast-lightbox-prompt">
            <strong>绘画提示词</strong>
            <pre>{{ lightbox.loadingMeta && !lightbox.prompt ? '读取中…' : (lightbox.prompt || '（无旁路 prompt / meta）') }}</pre>
          </div>
          <div class="cast-lightbox-actions">
            <button
              type="button"
              class="primary"
              :disabled="busy || lightbox.regenerating || !lightbox.canRegen"
              :aria-busy="lightbox.regenerating ? 'true' : 'false'"
              @click="regenFromLightbox"
            >{{ lightbox.regenerating
              ? ('生成中…' + (lightbox.slotLabel ? ' · ' + lightbox.slotLabel : ''))
              : ('重新生成' + (lightbox.slotLabel ? ' · ' + lightbox.slotLabel : ''))
            }}</button>
            <button type="button" class="ghost" @click="closeLightbox">关闭</button>
          </div>
        </aside>
      </div>
    </div>
  </div>
  `,
};

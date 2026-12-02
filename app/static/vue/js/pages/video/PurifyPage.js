import { computed, ref, watch } from "vue";
import Modal from "../../components/Modal.js";
import { defaultParseEps, formatEpisodeScriptText, statusLabelOf } from "../../pipeline.js";

const CONFIRM_PHRASE = "全部重新提纯";

export default {
  name: "PurifyPage",
  components: { Modal },
  props: {
    novelId: { type: String, required: true },
    project: { type: Object, default: null },
    progress: { type: Object, default: () => ({}) },
    busy: { type: Boolean, default: false },
    jobAlive: { type: Boolean, default: false },
    toast: { type: Function, default: null },
  },
  emits: ["plan", "outline", "densify", "confirm", "goto", "full-repurify", "cancel-job", "confirm-outline"],
  setup(props, { emit }) {
    const proj = computed(() => props.project || {});
    const plan = computed(() => proj.value.episode_plan || {});
    const dur = computed(() => proj.value.duration || {});
    const epN = ref(
      Number(proj.value.episode_count_target || plan.value.episode_count || proj.value.episode_count || 1) || 1
    );
    const epMin = ref(
      Math.max(
        1,
        Math.min(
          10,
          Math.round(
            Number(proj.value.episode_sec || plan.value.episode_sec || dur.value.episode_sec || 120) / 60
          ) || 2
        )
      )
    );
    // 意见框不预填 director_note（避免 full-repurify 等内部备注）；仅 placeholder
    const note = ref("");
    const parseEps = ref(defaultParseEps(proj.value, epN.value));
    function defaultClipSec(p) {
      const raw = Number(
        p?.duration?.clip_sec || p?.episode_plan?.clip_sec || p?.duration?.clip_sec_default || 5
      );
      const n = Number.isFinite(raw) ? Math.round(raw) : 5;
      return Math.max(1, Math.min(5, n || 5));
    }
    const clipSec = ref(defaultClipSec(proj.value));
    const portrait = ref(proj.value.render?.portrait_mode || "basic");
    const aspect = ref(proj.value.render?.aspect || "16:9");
    const resolution = ref(proj.value.render?.resolution || "720p");
    const style = ref(
      proj.value.style_locked || proj.value.render?.style || "live"
    );
    const videoKind = ref(proj.value.render?.video_kind || "short_drama");

    const showParse = ref(false);
    const showConfirm = ref(false);
    const showOutline = ref(false);
    const showScript = ref(false);
    const showPlanRun = ref(false);
    const showWipe = ref(false);
    const wipePhrase = ref("");
    const wipeRunDirector = ref(false);

    function tip(t, k = "") {
      props.toast?.(t, k);
    }

    watch(
      () => props.project,
      (p) => {
        if (!p) return;
        // 弹框打开时勿用服务端值覆盖用户正在改的字段（含确认设定）
        if (!showPlanRun.value && !showWipe.value && !showParse.value && !showConfirm.value) {
          epN.value = Number(p.episode_count_target || p.episode_plan?.episode_count || p.episode_count || epN.value) || 1;
          const sec = Number(p.episode_sec || p.episode_plan?.episode_sec || p.duration?.episode_sec || 120) || 120;
          epMin.value = Math.max(1, Math.min(10, Math.round(sec / 60) || 2));
          aspect.value = p.render?.aspect || aspect.value;
          style.value = p.style_locked || p.render?.style || style.value;
          resolution.value = p.render?.resolution || resolution.value;
          videoKind.value = p.render?.video_kind || videoKind.value;
          portrait.value = p.render?.portrait_mode || portrait.value;
          clipSec.value = defaultClipSec(p);
        }
        parseEps.value = defaultParseEps(p, epN.value);
      }
    );

    const st = computed(() => proj.value.status || "");
    const phase = computed(() => proj.value.phase || "");
    // 提纯进行中（purifying/densifying 或任务存活）：锁规划类操作
    const purifyRunning = computed(
      () =>
        props.busy ||
        props.jobAlive ||
        ["purifying", "densifying"].includes(st.value)
    );
    /** B 分片进行中：绝不渲染 A 表单 */
    const isBPhase = computed(
      () =>
        st.value === "densifying" ||
        phase.value === "slice" ||
        (proj.value.densify_progress || props.progress?.densify_progress || {}).status === "running"
    );
    const isARunning = computed(() => st.value === "purifying" || (props.jobAlive && !isBPhase.value && st.value !== "densifying"));
    /** A 大纲已出（可审/可看）；完成前只允许点「分集规划」 */
    const aOutlineDone = computed(() => {
      if (isARunning.value || st.value === "purifying") return false;
      if (
        [
          "awaiting_outline_review",
          "awaiting_parse",
          "densifying",
          "awaiting_script_review",
          "crew",
          "ready",
          "queued",
          "running_queue",
          "generating",
          "done",
        ].includes(st.value)
      ) {
        return true;
      }
      const eps =
        (proj.value.episode_outline || {}).episodes ||
        (proj.value.screenplay || {}).episodes ||
        [];
      return Array.isArray(eps) && eps.length > 0 && !!proj.value.outline_confirmed;
    });
    /** B 区：须 A 大纲完成且已冻结进可分片（或更后） */
    const bUnlocked = computed(() => {
      if (!aOutlineDone.value || isARunning.value) return false;
      if (proj.value.outline_confirmed) return true;
      return [
        "awaiting_parse",
        "densifying",
        "awaiting_script_review",
        "crew",
        "ready",
        "queued",
        "running_queue",
        "generating",
        "done",
      ].includes(st.value);
    });
    /** 跑着时隐藏「全部重新提纯」 */
    const hideWipe = computed(() => isBPhase.value || isARunning.value || purifyRunning.value);
    // A 未完成 / B 未解锁时强制关掉越权弹层
    watch(
      [aOutlineDone, bUnlocked, isARunning],
      ([outlineOk, bOk, aRun]) => {
        if (!outlineOk || aRun) {
          showOutline.value = false;
          showScript.value = false;
        }
        if (!bOk) {
          showParse.value = false;
          showConfirm.value = false;
        }
      }
    );
    const confirmed = computed(() =>
      !!(
        proj.value.duration?.confirmed ||
        proj.value.render?.confirmed ||
        ["crew", "ready", "queued", "running_queue", "generating", "done"].includes(st.value)
      )
    );
    const episodes = computed(() => (proj.value.screenplay || proj.value.episode_outline || {}).episodes || []);
    const outlineEps = computed(() => {
      const raw =
        (proj.value.episode_outline || {}).episodes ||
        (proj.value.screenplay || {}).episodes ||
        [];
      return raw;
    });
    /** 提纯后可读剧本：优先 screenplay，其次用 purify.scenes 拼一场本 */
    const scriptEps = computed(() => {
      const spEps = (proj.value.screenplay || {}).episodes || [];
      const withBody = spEps.filter(
        (ep) =>
          String(ep?.script_text || "").trim() ||
          (ep?.scenes || []).length ||
          String(ep?.outline_text || "").trim()
      );
      if (withBody.length) {
        return withBody.map((ep) => ({
          ...ep,
          _script: formatEpisodeScriptText(ep),
        }));
      }
      const scenes = (proj.value.purify || {}).scenes || [];
      if (!scenes.length) return [];
      const byEp = new Map();
      for (const sc of scenes) {
        const ei = Number(sc?.episode || 1) || 1;
        if (!byEp.has(ei)) {
          byEp.set(ei, {
            index: ei,
            title: sc.title || `第${ei}集`,
            scenes: [],
          });
        }
        const row = byEp.get(ei);
        if (sc.title && (!row.title || row.title.startsWith("第"))) row.title = sc.title;
        row.scenes.push(sc);
      }
      return [...byEp.values()]
        .sort((a, b) => a.index - b.index)
        .map((ep) => ({ ...ep, _script: formatEpisodeScriptText(ep) }));
    });
    const hasScript = computed(() => scriptEps.value.length > 0);
    const frozenEpCount = computed(
      () =>
        outlineEps.value.length ||
        Number(proj.value.episode_count_target || proj.value.episode_count || epN.value) ||
        0
    );
    const densifyProg = computed(() => {
      const d = proj.value.densify_progress || props.progress?.densify_progress || null;
      if (d && (d.episodes || []).length) return d;
      // 后端尚未写 densify_progress 时的最小兜底
      if (!isBPhase.value) return null;
      const parse = listParse(proj.value);
      const rows = parse.map((ei) => {
        const ep = outlineEps.value.find((e) => Number(e.index) === ei) || {};
        const clips = clipCountOf(ep);
        const densified = ep.phase === "densified" || clips > 0;
        return {
          index: ei,
          title: ep.title || `第${ei}集`,
          state: densified ? "done" : "pending",
          clip_count: clips,
          summary: String(ep.outline_text || ep.goal || "").slice(0, 200),
        };
      });
      const done = rows.filter((r) => r.state === "done").length;
      const cur = rows.find((r) => r.state !== "done") || rows[0];
      return {
        status: "running",
        total: rows.length,
        done,
        current: cur?.index || 0,
        current_title: cur?.title || "",
        episodes: rows,
      };
    });
    const densifyHeadline = computed(() => {
      const d = densifyProg.value;
      if (!d) return "";
      if (d.status === "done") return `分片完成 · ${d.done}/${d.total}`;
      const cur = d.current || "—";
      return `正在解析第${cur}集 · 已完成 ${d.done || 0}/${d.total || 0}`;
    });
    const outlineReview = computed(() => proj.value.reviews?.outline || proj.value.reviews?.script || {});
    const totalMin = computed(() => (Number(epN.value) || 1) * (Number(epMin.value) || 2));
    const parseLabel = computed(() =>
      parseEps.value.length ? `已选 ${parseEps.value.length} 集` : "未选解析集"
    );
    const wipeOk = computed(() => wipePhrase.value.trim() === CONFIRM_PHRASE);
    const statusHint = computed(() => {
      if (isBPhase.value) return "分片分析进行中 · 可取消；完成后确认设定进定妆";
      if (isARunning.value || (purifyRunning.value && st.value === "purifying")) {
        return "分集规划进行中 · 仅可取消；大纲未完成前不可查看大纲/剧本或进 B";
      }
      if (st.value === "awaiting_outline_review") return "等待审核分集大纲 · 可查看大纲并冻结进 B；B 区仍锁定";
      if (!aOutlineDone.value) return "请先点「分集规划」；大纲完成前查看大纲/剧本与 B 区不可用";
      if (st.value === "awaiting_parse") return "大纲已冻结 · 可选择解析集做分片";
      if (st.value === "awaiting_script_review") return "分片已完成 · 可确认设定进定妆";
      return "";
    });
    const statusZh = computed(() => statusLabelOf(st.value));

    function guardOutlineView() {
      if (!aOutlineDone.value) {
        tip("请先完成分集规划，再查看大纲", "err");
        return false;
      }
      return true;
    }
    function guardScriptView() {
      if (!aOutlineDone.value) {
        tip("请先完成分集规划，再查看剧本", "err");
        return false;
      }
      if (!hasScript.value) {
        tip("尚无剧本", "err");
        return false;
      }
      return true;
    }
    function guardB(action) {
      if (!bUnlocked.value) {
        tip(
          aOutlineDone.value
            ? "请先确认冻结大纲进 B，再" + (action || "操作 B 区")
            : "请先完成分集规划，再" + (action || "操作 B 区"),
          "err"
        );
        return false;
      }
      return true;
    }
    function openOutline() {
      if (!guardOutlineView()) return;
      showOutline.value = true;
    }
    function openScript() {
      if (!guardScriptView()) return;
      showScript.value = true;
    }

    function listParse(p) {
      const raw = p?.parse_episodes || p?.render?.parse_episodes || [];
      const arr = Array.isArray(raw) ? raw.map(Number).filter((n) => n > 0) : [];
      if (arr.length) return arr;
      return outlineEps.value.map((e) => Number(e.index)).filter((n) => n > 0);
    }
    function clipCountOf(ep) {
      if (!ep) return 0;
      const n = Number(ep.clip_count || 0);
      if (n) return n;
      return (ep.scenes || []).reduce((a, s) => a + ((s.clips || []).length || 0), 0);
    }
    function densifyStateLabel(row) {
      if (row.state === "done") return `完成 · ${row.clip_count || 0} 片`;
      if (row.state === "running") return "解析中…";
      return "排队中";
    }
    function openEpDetail(ei) {
      emit("goto", "episode", ei);
    }

    function clampClipSec(v) {
      const n = Math.round(Number(v));
      if (!Number.isFinite(n)) return 5;
      return Math.max(1, Math.min(5, n));
    }
    function onClipSecBlur() {
      clipSec.value = clampClipSec(clipSec.value);
    }
    function payloadBase() {
      return {
        episode_count: Number(epN.value) || 1,
        episode_min: Number(epMin.value) || 2,
        note: note.value || "",
        parse_episodes: [...parseEps.value].sort((a, b) => a - b),
        clip_sec: clampClipSec(clipSec.value),
        portrait_mode: portrait.value,
        aspect: aspect.value,
        resolution: resolution.value,
        style: style.value,
        video_kind: videoKind.value,
      };
    }

    function toggleAll(on) {
      const max = Math.max(1, Math.min(60, Number(epN.value) || 1));
      parseEps.value = on ? Array.from({ length: max }, (_, i) => i + 1) : [];
    }

    function openWipe() {
      wipePhrase.value = "";
      wipeRunDirector.value = false;
      showWipe.value = true;
      tip("请确认清空范围，并填写新集数/分钟/画幅/风格");
    }

    function openPlanRun() {
      if (purifyRunning.value) {
        tip("提纯进行中，请先取消或全部重新提纯", "err");
        return;
      }
      showPlanRun.value = true;
      tip("请确认集数、分钟、画幅与风格");
    }

    function savePlanFromModal() {
      if (purifyRunning.value) return;
      showPlanRun.value = false;
      tip("正在保存规划…");
      emit("plan", payloadBase());
    }

    function confirmPlanRun() {
      if (purifyRunning.value) {
        tip("提纯进行中，请先取消", "err");
        return;
      }
      showPlanRun.value = false;
      tip("开始分集规划…");
      emit("outline", payloadBase());
    }

    function cancelJob() {
      tip("正在取消提纯任务…");
      emit("cancel-job");
    }

    function runWipe() {
      if (!wipeOk.value) return;
      const body = {
        confirm: CONFIRM_PHRASE,
        keep_library: false,
        // 阶段 A 不依赖解析集；勾选即开跑
        run_director: !!wipeRunDirector.value,
        ...payloadBase(),
      };
      showWipe.value = false;
      showPlanRun.value = false;
      showParse.value = false;
      showConfirm.value = false;
      showOutline.value = false;
      tip(wipeRunDirector.value ? "已确认清空 · 正在重新提纯…" : "已确认清空…");
      emit("full-repurify", body);
    }

    return {
      CONFIRM_PHRASE,
      epN,
      epMin,
      note,
      parseEps,
      clipSec,
      onClipSecBlur,
      portrait,
      aspect,
      resolution,
      style,
      videoKind,
      st,
      statusZh,
      purifyRunning,
      isBPhase,
      isARunning,
      hideWipe,
      densifyProg,
      densifyHeadline,
      densifyStateLabel,
      openEpDetail,
      frozenEpCount,
      episodeSecFallback: computed(() => (Number(epMin.value) || 2) * 60),
      statusHint,
      confirmed,
      episodes,
      outlineEps,
      scriptEps,
      hasScript,
      outlineReview,
      totalMin,
      parseLabel,
      showParse,
      showConfirm,
      showOutline,
      showScript,
      showPlanRun,
      showWipe,
      wipePhrase,
      wipeRunDirector,
      wipeOk,
      toggleAll,
      openWipe,
      openPlanRun,
      savePlanFromModal,
      confirmPlanRun,
      cancelJob,
      runWipe,
      aOutlineDone,
      bUnlocked,
      openOutline,
      openScript,
      freezeOutline: () => {
        if (!aOutlineDone.value || purifyRunning.value) {
          tip("大纲未就绪，无法冻结", "err");
          return;
        }
        emit("confirm-outline", { accepted: true });
      },
      rejectOutline: () => {
        if (!aOutlineDone.value || purifyRunning.value) {
          tip("大纲未就绪", "err");
          return;
        }
        emit("confirm-outline", { accepted: false, notes: note.value || "退回重写" });
      },
      runDensify: () => {
        if (purifyRunning.value) {
          tip("提纯进行中，请先取消或全部重新提纯", "err");
          return;
        }
        if (!guardB("分片分析")) return;
        if (!parseEps.value.length) {
          showParse.value = true;
          return;
        }
        showParse.value = false;
        emit("densify", payloadBase());
      },
      openParse: () => {
        if (!guardB("选择解析集")) return;
        showParse.value = true;
      },
      openConfirm: () => {
        if (purifyRunning.value) {
          tip("提纯进行中，请先取消或全部重新提纯", "err");
          return;
        }
        if (!guardB("确认设定")) return;
        showConfirm.value = true;
      },
      runConfirm: () => {
        if (!guardB("确认设定")) return;
        showConfirm.value = false;
        emit("confirm", payloadBase());
      },
      goCast: () => {
        if (!bUnlocked.value) {
          tip("请先完成 A 大纲与确认设定", "err");
          return;
        }
        emit("goto", "cast");
      },
    };
  },
  template: `
  <div class="page-purify">
    <div v-if="!hideWipe" class="wipe-banner">
      <div class="wipe-banner-text">
        <strong>全部重新提纯</strong>
        <p>清空规划、分镜/成片、任务、定妆与素材库后从头再来。小说正文保留。</p>
      </div>
      <button type="button" class="danger wipe-banner-btn" @click="openWipe">全部重新提纯</button>
    </div>

    <h2 class="page-h">提纯</h2>
    <p class="page-lead">A 分集规划 → B 勾选集分片 → 确认设定进定妆。集数/风格在弹框确认后再跑。</p>
    <p v-if="statusHint" class="muted-line" :class="{ 'purify-lock-hint': purifyRunning }">{{ statusHint }}</p>
    <p class="muted-line">状态
      <strong :class="{ 'status-tag status-tag-flash': st === 'awaiting_outline_review', 'status-tag status-tag-run': st === 'densifying' || st === 'purifying' }">{{ statusZh }}</strong>
      · {{ aspect }} · {{ style }}
    </p>

    <!-- B 进行中：A 只读冻结卡，主区 B 工作台 -->
    <template v-if="isBPhase">
      <section class="block outline-frozen-card">
        <h3>A · 分集规划</h3>
        <p class="frozen-line"><strong>分集规划已冻结 · {{ frozenEpCount }}集</strong></p>
        <p class="muted-line">{{ epN }} 集 × {{ epMin }} 分钟 · {{ aspect }} · {{ style }} · 大纲已锁定，B 分片进行中不可改规划。</p>
        <div class="row">
          <button class="ghost" type="button" @click="openOutline" :disabled="!aOutlineDone || !outlineEps.length">查看大纲</button>
          <button class="ghost" type="button" @click="openScript" :disabled="!aOutlineDone || !hasScript">查看剧本</button>
          <button class="ghost" type="button" @click="cancelJob">取消分片</button>
        </div>
      </section>

      <section class="block densify-bench">
        <h3>B · 分片分析</h3>
        <p class="densify-headline">{{ densifyHeadline }}</p>
        <div class="densify-track" aria-hidden="true">
          <i :style="{ width: Math.max(4, Math.min(100, densifyProg ? (100 * (densifyProg.done || 0) / Math.max(1, densifyProg.total || 1)) : 4)) + '%' }"></i>
        </div>
        <div class="densify-ep-list">
          <article
            v-for="row in (densifyProg?.episodes || [])"
            :key="row.index"
            class="densify-ep-row"
            :class="'is-' + (row.state || 'pending')"
          >
            <div class="densify-ep-main">
              <strong>第 {{ row.index }} 集</strong>
              <span>{{ row.title || '—' }}</span>
              <span class="densify-ep-state">{{ densifyStateLabel(row) }}</span>
            </div>
            <p v-if="row.summary" class="muted-line densify-ep-sum">{{ row.summary }}</p>
            <div class="row densify-ep-actions">
              <button
                type="button"
                class="ghost"
                :disabled="!(row.clip_count > 0 || row.state === 'done')"
                @click="openEpDetail(row.index)"
              >查看切片</button>
              <button type="button" class="ghost" @click="openEpDetail(row.index)">单集详情</button>
            </div>
          </article>
        </div>
      </section>
    </template>

    <template v-else>
      <section class="block" :class="{ 'is-locked': purifyRunning }">
        <h3>A · 分集规划</h3>
        <p class="muted-line">当前 {{ epN }} 集 × {{ epMin }} 分钟 = 总 {{ totalMin }} 分钟 · {{ parseLabel }}</p>
        <label class="field">意见（可选）
          <textarea rows="2" v-model="note" :disabled="purifyRunning" placeholder="节奏 / 强调 / 人物侧重…（勿填内部备注）"></textarea>
        </label>
        <div class="row">
          <button class="primary" type="button" :disabled="purifyRunning" @click="openPlanRun">分集规划…</button>
          <button class="ghost" type="button" @click="openOutline" :disabled="!aOutlineDone || purifyRunning || !episodes.length" :title="!aOutlineDone ? '大纲未完成' : ''">查看大纲</button>
          <button class="ghost" type="button" @click="openScript" :disabled="!aOutlineDone || !hasScript" :title="!aOutlineDone ? '大纲未完成' : ''">查看剧本</button>
          <button v-if="st === 'awaiting_outline_review'" class="ghost" type="button" :disabled="purifyRunning || !aOutlineDone" @click="rejectOutline">退回重写</button>
          <button v-if="st === 'awaiting_outline_review'" class="primary" type="button" :disabled="purifyRunning || !aOutlineDone" @click="freezeOutline">确认冻结进 B</button>
          <button v-if="purifyRunning" class="ghost" type="button" @click="cancelJob">取消提纯</button>
        </div>
        <div v-if="st === 'awaiting_outline_review' && outlineEps.length" class="outline-review-list">
          <details v-for="ep in outlineEps.slice(0, 40)" :key="ep.index" class="outline-review-item">
            <summary>第 {{ ep.index }} 集 · {{ ep.title || '—' }} · {{ Math.round(ep.target_sec || episodeSecFallback) }}s</summary>
            <p class="muted-line">{{ ep.outline_text || ep.goal || ep.hook || '（无摘要）' }}</p>
          </details>
        </div>
        <p v-if="outlineReview.notes" class="muted-line">审注：{{ outlineReview.notes }}</p>
      </section>

      <section class="block" :class="{ 'is-locked': purifyRunning || !bUnlocked }" :aria-disabled="!bUnlocked ? 'true' : 'false'">
        <h3>B · 分片 · 确认</h3>
        <p v-if="!bUnlocked" class="muted-line purify-lock-hint">A 大纲完成并冻结前，B 区不可用。</p>
        <p v-else>勾选解析集、确认画幅风格均在弹框内完成，避免本页堆满。</p>
        <div class="row">
          <button class="ghost" type="button" :disabled="purifyRunning || !bUnlocked" @click="openParse" :title="!bUnlocked ? '请先完成并冻结 A 大纲' : ''">选择解析集…</button>
          <button class="ghost" type="button" @click="openScript" :disabled="!aOutlineDone || !hasScript">查看剧本</button>
          <button class="primary" :disabled="purifyRunning || !bUnlocked" @click="runDensify" :title="!bUnlocked ? '请先完成并冻结 A 大纲' : ''">分片分析</button>
          <button class="primary" :disabled="purifyRunning || !bUnlocked" @click="openConfirm" :title="!bUnlocked ? '请先完成并冻结 A 大纲' : ''">{{ confirmed ? "再次确认…" : "确定进入下一步…" }}</button>
          <button v-if="confirmed && !purifyRunning && bUnlocked" class="ghost" @click="goCast">去定妆 →</button>
        </div>
      </section>
    </template>

    <Modal :open="showPlanRun" title="分集规划 · 确认参数" @close="showPlanRun = false">
      <p class="muted-line">确认集数、每集分钟、画幅与风格后再开始分集规划。</p>
      <div class="wipe-plan-grid">
        <label class="field">目标集数
          <input type="number" min="1" max="60" v-model.number="epN" />
        </label>
        <label class="field">每集（分钟）
          <input type="number" min="1" max="10" v-model.number="epMin" />
        </label>
        <label class="field">画幅
          <select v-model="aspect"><option>16:9</option><option>9:16</option><option>1:1</option><option>4:3</option></select>
        </label>
        <label class="field">风格
          <select v-model="style">
            <option value="live">1 · 真人</option>
            <option value="anime">2 · 二次元</option>
            <option value="anime_90s">3 · 90s二次元</option>
            <option value="3d">4 · 3D</option>
            <option value="comic">5 · 漫画</option>
            <option value="ink">6 · 水墨</option>
          </select>
        </label>
      </div>
      <p class="muted-line">将规划 {{ epN }} 集 × {{ epMin }} 分钟 = 总 {{ totalMin }} 分钟 · {{ aspect }} · {{ style }}</p>
      <label class="field">意见（可选）
        <textarea rows="2" v-model="note" placeholder="节奏 / 强调 / 人物侧重…"></textarea>
      </label>
      <template #footer>
        <div class="modal-actions">
          <div class="modal-actions-secondary">
            <button class="ghost" type="button" @click="savePlanFromModal">仅保存规划</button>
          </div>
          <div class="modal-actions-primary">
            <button class="ghost" type="button" @click="showPlanRun = false">取消</button>
            <button class="primary" type="button" @click="confirmPlanRun">确认并开始分集规划</button>
          </div>
        </div>
      </template>
    </Modal>

    <Modal :open="showWipe" title="全部重新提纯 · 确认清空" wide @close="showWipe = false">
      <p class="wipe-warn">此操作不可撤销。将按以下范围清空后回到可重新提纯状态：</p>
      <ul class="wipe-scope">
        <li><strong>规划</strong> — 分集计划、导演意见、提纯/剧本大纲与审注</li>
        <li><strong>分镜 / 成片</strong> — episodes 分镜、clips、episode.mp4、封面、导出包</li>
        <li><strong>任务</strong> — 生产队列与进行中的视频任务（先停后清）</li>
        <li><strong>定妆与素材库</strong> — locks 定妆图、场景 BG、库选态与相关资产</li>
      </ul>
      <p class="muted-line">保留：小说正文。清空后按下方新规划开跑（未确认）。</p>
      <div class="wipe-plan-grid">
        <label class="field">目标集数
          <input type="number" min="1" max="60" v-model.number="epN" />
        </label>
        <label class="field">每集（分钟）
          <input type="number" min="1" max="10" v-model.number="epMin" />
        </label>
        <label class="field">画幅
          <select v-model="aspect"><option>16:9</option><option>9:16</option><option>1:1</option><option>4:3</option></select>
        </label>
        <label class="field">风格
          <select v-model="style">
            <option value="live">1 · 真人</option>
            <option value="anime">2 · 二次元</option>
            <option value="anime_90s">3 · 90s二次元</option>
            <option value="3d">4 · 3D</option>
            <option value="comic">5 · 漫画</option>
            <option value="ink">6 · 水墨</option>
          </select>
        </label>
      </div>
      <p class="muted-line">新规划约 {{ totalMin }} 分钟 · {{ aspect }} · {{ style }}</p>
      <label class="field">请输入确认语「{{ CONFIRM_PHRASE }}」
        <input v-model="wipePhrase" type="text" autocomplete="off" :placeholder="CONFIRM_PHRASE" />
      </label>
      <label class="check-row wipe-check">
        <input v-model="wipeRunDirector" type="checkbox" />
        <span>清空后立刻跑分集规划（须已选解析集；否则只清空并写入新规划）</span>
      </label>
      <template #footer>
        <div class="modal-actions">
          <div class="modal-actions-secondary"></div>
          <div class="modal-actions-primary">
            <button class="ghost" type="button" @click="showWipe = false">取消</button>
            <button class="danger" type="button" :disabled="busy || !wipeOk" @click="runWipe">确认清空并重新提纯</button>
          </div>
        </div>
      </template>
    </Modal>

    <Modal :open="showParse" title="选择解析集" wide @close="showParse = false">
      <div class="parse-modal-head">
        <p class="muted-line">勾选要做分片分析的集。列表可滚动；已选 {{ parseEps.length }} 集。</p>
        <label class="parse-clip-sec field">
          <span>每片多少秒</span>
          <input
            type="number"
            min="1"
            max="5"
            step="1"
            v-model.number="clipSec"
            @blur="onClipSecBlur"
            @change="onClipSecBlur"
          />
          <span class="muted">默认 4–5 · max 5</span>
        </label>
      </div>
      <div class="parse-ep-grid scroll-box" role="group" aria-label="解析集列表">
        <label v-for="n in Math.max(1, Math.min(60, epN || 1))" :key="n" class="parse-ep-item">
          <input type="checkbox" :value="n" v-model="parseEps" />
          <span>第 {{ n }} 集</span>
        </label>
      </div>
      <template #footer>
        <div class="modal-actions">
          <div class="modal-actions-secondary">
            <button class="ghost" type="button" @click="toggleAll(true)">全选</button>
            <button class="ghost" type="button" @click="toggleAll(false)">清空</button>
          </div>
          <div class="modal-actions-primary">
            <button class="ghost" type="button" @click="showParse = false">取消</button>
            <button class="primary" type="button" :disabled="!parseEps.length" @click="runDensify">开始分片</button>
          </div>
        </div>
      </template>
    </Modal>

    <Modal :open="showConfirm" title="确认设定 · 进入定妆" @close="showConfirm = false">
      <p class="muted-line">核对后确认；将立刻切到定妆页并启动锁脸包装。</p>
      <div class="row" style="margin:0.5rem 0">
        <label class="field">立绘
          <select v-model="portrait">
            <option value="basic">基础头肩</option>
            <option value="full_body">全身立绘</option>
            <option value="face_body_split">脸身分离</option>
          </select>
        </label>
        <label class="field">画幅
          <select v-model="aspect"><option>16:9</option><option>9:16</option><option>1:1</option><option>4:3</option></select>
        </label>
        <label class="field">分辨率
          <select v-model="resolution"><option>720p</option><option>1080p</option></select>
        </label>
        <label class="field">片种
          <select v-model="videoKind">
            <option value="short_drama">短剧</option>
            <option value="trailer">预告</option>
            <option value="recap">速览</option>
            <option value="highlight">高光</option>
          </select>
        </label>
        <label class="field">风格
          <select v-model="style">
            <option value="live">1 · 真人</option>
            <option value="anime">2 · 二次元</option>
            <option value="anime_90s">3 · 90s二次元</option>
            <option value="3d">4 · 3D</option>
            <option value="comic">5 · 漫画</option>
            <option value="ink">6 · 水墨</option>
          </select>
        </label>
      </div>
      <p class="muted-line">规划 {{ epN }}×{{ epMin }} 分钟 · {{ parseLabel }}</p>
      <template #footer>
        <div class="row">
          <button class="ghost" type="button" @click="showConfirm = false">取消</button>
          <button class="primary" type="button" :disabled="busy" @click="runConfirm">确认并去定妆</button>
        </div>
      </template>
    </Modal>

    <Modal :open="showOutline" title="分集大纲" wide @close="showOutline = false">
      <div class="scroll-box outline-scroll">
        <details v-for="ep in episodes" :key="ep.index" class="script-ep" :open="ep.index <= 2">
          <summary>第 {{ ep.index }} 集 · {{ ep.title || "" }} · {{ ep.clip_count || 0 }} 片</summary>
          <p class="muted-line">目标：{{ ep.goal || "—" }} · 钩子：{{ ep.hook || "—" }}</p>
          <pre class="outline-pre">{{ ep.outline_text || ep.script_text || "（空）" }}</pre>
        </details>
        <p v-if="!episodes.length" class="empty">尚无大纲，请先分集规划。</p>
      </div>
      <template #footer>
        <button class="ghost" type="button" @click="showOutline = false">关闭</button>
      </template>
    </Modal>

    <Modal :open="showScript" title="提纯剧本" wide @close="showScript = false">
      <p class="muted-line">按集阅读提纯后的场次 / 画面 / 对白。共 {{ scriptEps.length }} 集有剧本。</p>
      <div class="scroll-box outline-scroll script-scroll">
        <details v-for="ep in scriptEps" :key="'sp-' + ep.index" class="script-ep" :open="Number(ep.index) <= 2">
          <summary>第 {{ ep.index }} 集 · {{ ep.title || "—" }} · {{ (ep.scenes || []).length || 0 }} 场 · {{ ep.clip_count || 0 }} 片</summary>
          <pre class="outline-pre script-pre">{{ ep._script || "（空）" }}</pre>
        </details>
        <p v-if="!scriptEps.length" class="empty">尚无剧本。请先完成分集规划或分片分析。</p>
      </div>
      <template #footer>
        <button class="ghost" type="button" @click="showScript = false">关闭</button>
      </template>
    </Modal>
  </div>
  `,
};

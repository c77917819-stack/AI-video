import { computed, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { assetUrl } from "../../api.js?v=20261203-genvideo";
import {
  clipEngineOf,
  clipFluxPromptEn,
  clipProgressOf,
  clipRiskTags,
  clipUserLipPlan,
  epStatusZh,
  isHighRiskCloseup,
  isShellFluxPrompt,
  stripCjkPrompt,
  suggestFluxPrompt,
  statusLabelOf,
} from "../../pipeline.js?v=20261203-genvideo";
import Modal from "../../components/Modal.js?v=20261203-genvideo";

const EP_STEPS = ["规划", "剧本", "分镜图", "成片视频", "通过"];
const REPARSE_SECS = [3, 4, 5];

function isVideoAsset(p) {
  return !!p && /\.(mp4|webm|mov)(\?|$)/i.test(String(p));
}
function isImageAsset(p) {
  return !!p && /\.(png|jpe?g|webp|gif)(\?|$)/i.test(String(p));
}
/** Plan/edit clamp：单片约 8–12s（与后端 normalize_clip_sec 对齐），勿再锁死 ≤5。 */
function clampClipSec(v, fallback = 10) {
  const n = Number(v);
  if (!Number.isFinite(n) || n <= 0) return fallback;
  return Math.max(1, Math.min(12, Math.round(n)));
}
/** 展示片长：优先成片真实秒数（render_meta / duration_sec），否则用规划 target_sec。 */
function clipDurationSec(cl, fallback = 10) {
  if (!cl) return fallback;
  const rm = (cl.raw && cl.raw.assets && cl.raw.assets.render_meta) || (cl.assets && cl.assets.render_meta) || {};
  for (const key of ["seconds", "duration", "duration_sec"]) {
    const n = Number(rm[key]);
    if (Number.isFinite(n) && n > 0) return Math.round(n * 10) / 10;
  }
  for (const key of ["duration_sec", "target_sec"]) {
    const n = Number(cl[key]);
    if (Number.isFinite(n) && n > 0) return Math.round(n * 10) / 10;
  }
  const shot = (cl.raw && cl.raw.shot) || cl.shot || {};
  const planned = Number(shot.target_sec);
  if (Number.isFinite(planned) && planned > 0) return Math.round(planned * 10) / 10;
  return fallback;
}
function castListOf(v) {
  if (typeof v === "string") {
    return v.split(/[,，、/\s]+/).map((s) => s.trim()).filter(Boolean);
  }
  if (Array.isArray(v)) {
    return v
      .map((x) => (typeof x === "object" ? String(x?.name || x?.id || "").trim() : String(x || "").trim()))
      .filter(Boolean);
  }
  return [];
}
/** 台词字段只放对白；剧情钩子/占位文案清空。 */
function sanitizeDialogueUi(text) {
  const s = String(text || "").trim();
  if (!s) return "";
  if (
    /^(集尾留钩|闭环收束|本集对白待填|对白待填|待填对白|推进对白|推进本集主线|本集主线推进|无对白|（无对白）|\(无对白\))$/.test(
      s
    )
  ) {
    return "";
  }
  return s;
}

export default {
  name: "EpisodeDetailPage",
  components: { Modal },
  props: {
    novelId: { type: String, required: true },
    project: { type: Object, default: null },
    progress: { type: Object, default: null },
    busy: { type: Boolean, default: false },
    jobAlive: { type: Boolean, default: false },
  },
  emits: ["generate", "goto", "retry-clip", "save-clip", "densify", "lock-frame"],
  setup(props, { emit }) {
    const route = useRoute();
    const router = useRouter();
    const selectedId = ref("");
    const previewMediaSec = ref(null);
    const draft = ref({
      visual: "",
      dialogue: "",
      note: "",
      target_sec: 10,
      flux_prompt: "",
      cast: "",
      location: "",
      lip_plan: "latentsync",
    });
    const LIP_PLAN_OPTS = [
      { id: "latentsync", label: "TTS + LatentSync（默认）" },
      { id: "h3", label: "H3 / Hunyuan 原生音画" },
      { id: "skip", label: "跳过口型" },
    ];
    const showReparse = ref(false);
    const reparseSec = ref(5);
    const lipDirty = ref(false);
    const fluxBusy = ref(false);
    const fluxBusyClip = ref("");
    const fluxBusyBaselineSb = ref(""); // regen 时旧分镜路径；有图也不能立刻清 loading
    const fluxBusySawActive = ref(false); // 点过之后须看到 busy/queued 再允许结束
    const GEN_STATUSES = new Set([
      "requeued",
      "queued",
      "generating",
      "running",
      "storyboarding",
      "pending",
    ]);

    function queueCursor() {
      const c = Number(props.project?.queue_cursor ?? props.progress?.queue_cursor ?? 0);
      return Number.isFinite(c) && c > 0 ? c : 0;
    }
    function pendingQueue() {
      const q = props.project?.queue || [];
      return q.slice(queueCursor());
    }
    /** 仅未跑完的队列项（cursor 及之后）；勿把已完成历史项算成「生成中」。 */
    function clipQueueJobs(clipId) {
      return pendingQueue().filter(
        (j) =>
          String(j?.clip || "") === String(clipId || "") &&
          Number(j?.ep || j?.episode || 0) === Number(epn.value)
      );
    }
    /** 本片首个 pending 任务之前还有多少步（其他片/合集）。 */
    function clipQueueAhead(clipId) {
      const pending = pendingQueue();
      const idx = pending.findIndex(
        (j) =>
          String(j?.clip || "") === String(clipId || "") &&
          Number(j?.ep || j?.episode || 0) === Number(epn.value)
      );
      return idx < 0 ? 0 : idx;
    }
    function clipIsGenerating(cl) {
      if (!cl) return false;
      if (fluxBusy.value && fluxBusyClip.value === cl.id) return true;
      // 只认：本片仍在 pending 队列，或 progress.current 正是本片
      if (clipQueueJobs(cl.id).length) return true;
      const cur = props.progress?.current || {};
      const isCur =
        String(cur.clip || "") === String(cl.id) &&
        Number(cur.ep || cur.episode || 0) === Number(epn.value) &&
        String(cur.clip || "") !== "*";
      if (isCur && (props.busy || props.jobAlive || props.project?.status === "running_queue")) {
        return true;
      }
      return false;
    }
    function clipIsWaiting(cl) {
      if (!cl || !clipIsGenerating(cl)) return false;
      return !!clipProgressInfo(cl).waiting;
    }
    function clipDisplayMark(cl) {
      if (!cl) return "无素材";
      if (clipIsGenerating(cl)) return clipIsWaiting(cl) ? "排队等待" : "生成中";
      if (cl.locked) return "已锁定首帧";
      const hasVid = isVideoAsset(cl.clip);
      const hasSb = isImageAsset(cl.storyboard) || (!!cl.storyboard && !isVideoAsset(cl.storyboard));
      if (hasVid && hasSb) return "分镜图+成片视频";
      if (hasVid) return "成片视频";
      if (hasSb) return "分镜图";
      const st = String(cl.status || "").trim().toLowerCase();
      // 陈旧 queued/requeued：未在 pending 队列则不显示成生成中
      if (["requeued", "queued", "pending", "requeued_review", "requeued_face", "generating", "running"].includes(st)) {
        return hasSb || hasVid ? "待更新" : "待生成";
      }
      return epStatusZh(cl.status) || cl.status || "无素材";
    }
    function clipProgressInfo(cl) {
      if (!cl) {
        return {
          pct: 4,
          step: "",
          stepLabel: "生成中",
          status: "running",
          isCurrent: false,
          queueJobs: 0,
          steps: [],
          text: "生成中…",
        };
      }
      return clipProgressOf(cl, {
        ep: epn.value,
        progress: props.progress || {},
        queueJobs: clipQueueJobs(cl.id),
        queueAhead: clipQueueAhead(cl.id),
      });
    }
    function clipProgressText(cl) {
      return clipProgressInfo(cl).text;
    }

    const epn = computed(() => Math.max(1, Number(route.params.ep) || 1));
    const prodEp = computed(
      () => (props.project?.episodes || []).find((e) => Number(e.index) === epn.value) || null
    );
    const spEp = computed(() => {
      const eps =
        (props.project?.screenplay || {}).episodes ||
        (props.project?.episode_outline || {}).episodes ||
        [];
      return eps.find((e) => Number(e.index) === epn.value) || null;
    });
    const clipSec = computed(() =>
      clampClipSec(
        props.project?.duration?.clip_sec ||
          props.project?.duration?.clip_sec_default ||
          props.project?.episode_plan?.clip_sec ||
          10,
        10
      )
    );

    const castOptions = computed(() => {
      const chars = props.project?.locks?.characters || [];
      const fromLocks = chars
        .map((c) => {
          const name = String(c.name || "").trim();
          if (!name) return null;
          const ver = String(c.card_version || "").trim() || (c.ref_ready || (c.ref_images || []).length ? "V1" : "待生成");
          return { name, ver, label: `${name} · ${ver}` };
        })
        .filter(Boolean);
      // 清单为空时，兜底用剧本/分镜里出现的名字，避免下拉全空
      if (fromLocks.length) return fromLocks;
      const names = new Set();
      for (const cl of clipsFallbackNames().cast) names.add(cl);
      return [...names].filter(Boolean).map((name) => ({ name, ver: "待入库", label: `${name} · 待入库` }));
    });
    const locOptions = computed(() => {
      const locs = props.project?.locks?.locations || [];
      const fromLocks = locs
        .map((l) => {
          const name = String(l.name || "").trim();
          if (!name) return null;
          const ready = !!(l.ref_ready || (l.ref_images || []).length);
          return { name, ver: ready ? "V1" : "待生成", label: `${name} · ${ready ? "V1" : "待生成"}` };
        })
        .filter(Boolean);
      if (fromLocks.length) return fromLocks;
      const names = new Set();
      for (const loc of clipsFallbackNames().loc) names.add(loc);
      return [...names].filter(Boolean).map((name) => ({ name, ver: "待入库", label: `${name} · 待入库` }));
    });

    function clipsFallbackNames() {
      const cast = [];
      const loc = [];
      const pushCast = (v) => {
        for (const n of castListOf(v)) if (n) cast.push(n);
      };
      for (const cl of prodEp.value?.clips || []) {
        pushCast(cl?.shot?.cast || cl?.cast);
        const l = String(cl?.shot?.location || cl?.location || "").trim();
        if (l) loc.push(l);
      }
      for (const sc of spEp.value?.scenes || []) {
        pushCast(sc?.cast);
        if (sc?.location) loc.push(String(sc.location).trim());
        for (const cl of sc?.clips || []) {
          pushCast(cl?.cast);
          if (cl?.location) loc.push(String(cl.location).trim());
        }
      }
      return { cast, loc };
    }

    function mapBindName(name, options, kind) {
      const raw = String(name || "").trim();
      const opts = options || [];
      if (!opts.length) return raw;
      if (opts.some((o) => o.name === raw)) return raw;
      // 占位名（主角A/路人B）→ 清单首位
      if (!raw || /^(主角|配角|路人|角色|人物|男主|女主)/.test(raw)) {
        if (/^(路人|配角)/.test(raw) && opts.length > 1) return opts[opts.length - 1].name;
        return opts[0].name;
      }
      const hit = opts.find((o) => o.name.includes(raw) || raw.includes(o.name));
      return hit?.name || (kind === "loc" ? opts[0].name : opts[0].name);
    }

    const clips = computed(() => {
      const unified = [];
      const prodClips = prodEp.value?.clips || [];
      if (prodClips.length) {
        prodClips.forEach((cl, i) => {
          const shot = cl.shot || {};
          const row = {
            raw: cl,
            id: String(cl.id || `C${i + 1}`),
            ord: i + 1,
            status: cl.status || "—",
            visual: shot.visual || shot.prompt || shot.action || "",
            dialogue: sanitizeDialogueUi(shot.dialogue || cl.dialogue || ""),
            framing: shot.framing || "",
            cast: castListOf(shot.cast || cl.cast),
            location: String(shot.location || cl.location || "").trim(),
            target_sec: clipDurationSec(
              {
                duration_sec: cl.duration_sec,
                target_sec: shot.target_sec || cl.target_sec,
                assets: cl.assets,
                shot,
              },
              clipSec.value
            ),
            note: cl.manual_rework_note || cl.rework_feedback || shot.note || "",
            flux_prompt: shot.flux_prompt || cl.flux_prompt || "",
            flux_prompt_en: String(
              shot.flux_prompt_en || (cl.assets?.storyboard_meta || {}).prompt || ""
            ).trim(),
            lip_plan: clipUserLipPlan(cl),
            lipSoftFail: !!(cl.assets?.render_meta || {}).lip_soft_fail,
            storyboard: cl.assets?.storyboard || "",
            clip: cl.assets?.clip || "",
            locked: !!(cl.locked || cl.first_frame_locked),
            provider: (cl.assets?.render_meta || {}).provider || "",
            engine: clipEngineOf(cl),
            renderError:
              (cl.assets?.render_meta || {}).error_message ||
              (cl.assets?.render_meta || {}).error ||
              "",
            hasProd: true,
            risks: clipRiskTags(cl),
          };
          row.highRisk = isHighRiskCloseup(cl);
          unified.push(row);
        });
        return unified;
      }
      let ord = 0;
      for (const sc of spEp.value?.scenes || []) {
        for (const cl of sc.clips || []) {
          ord += 1;
          const row = {
            raw: { ...cl, cast: cl.cast || sc.cast, location: cl.location || sc.location },
            id: String(cl.id || `S${ord}`),
            ord,
            status: "剧本",
            visual: cl.visual || cl.action || "",
            dialogue: sanitizeDialogueUi(cl.dialogue || ""),
            framing: cl.framing || "",
            cast: castListOf(cl.cast || sc.cast),
            location: String(cl.location || sc.location || "").trim(),
            target_sec: clampClipSec(cl.target_sec || clipSec.value, clipSec.value),
            note: cl.note || "",
            flux_prompt: cl.flux_prompt || "",
            lip_plan: String(cl.lip_plan || "latentsync").trim() || "latentsync",
            storyboard: "",
            clip: "",
            locked: !!cl.locked,
            provider: "",
            renderError: "",
            hasProd: false,
            risks: clipRiskTags(cl),
            scene_title: sc.title || sc.location || "",
          };
          row.highRisk = isHighRiskCloseup(cl);
          unified.push(row);
        }
      }
      if (!unified.length && Number(spEp.value?.clip_count || 0) > 0) {
        const n = Math.min(60, Number(spEp.value.clip_count));
        for (let i = 1; i <= n; i++) {
          unified.push({
            raw: null,
            id: `E${epn.value}_${i}`,
            ord: i,
            status: "规划",
            visual: "",
            dialogue: "",
            framing: "",
            cast: [],
            location: "",
            target_sec: clipSec.value,
            note: "",
            flux_prompt: "",
            storyboard: "",
            clip: "",
            locked: false,
            provider: "",
            renderError: "",
            hasProd: false,
            risks: [],
            highRisk: false,
          });
        }
      }
      return unified;
    });

    const selected = computed(
      () => clips.value.find((c) => c.id === selectedId.value) || clips.value[0] || null
    );

    watch(
      clips,
      (list) => {
        if (!list.length) {
          selectedId.value = "";
          return;
        }
        if (!list.some((c) => c.id === selectedId.value)) {
          selectedId.value = list[0].id;
        }
        // 生图/成片进行中：有旧分镜也不能清 loading；等状态离开队列且任务结束
        if (fluxBusy.value && fluxBusyClip.value) {
          maybeClearFluxBusy(list.find((c) => c.id === fluxBusyClip.value));
        }
      },
      { immediate: true }
    );

    function clearFluxBusy() {
      fluxBusy.value = false;
      fluxBusyClip.value = "";
      fluxBusyBaselineSb.value = "";
      fluxBusySawActive.value = false;
    }
    function maybeClearFluxBusy(hit) {
      if (!fluxBusy.value || !fluxBusyClip.value) return;
      if (!hit) {
        clearFluxBusy();
        return;
      }
      const active =
        clipStatusActive(hit) ||
        clipQueueJobs(hit.id).length > 0 ||
        props.busy ||
        props.jobAlive;
      if (active) {
        fluxBusySawActive.value = true;
        return;
      }
      // 尚未进入 busy/queued：保留 loading（避免一点击就被旧 storyboard 清掉）
      if (!fluxBusySawActive.value) return;
      const sb = String(hit.storyboard || "");
      const baseline = String(fluxBusyBaselineSb.value || "");
      if (!baseline && !sb) return;
      clearFluxBusy();
    }

    watch(
      () => [props.busy, props.jobAlive],
      ([b, alive]) => {
        if ((b || alive) && fluxBusy.value) fluxBusySawActive.value = true;
        if (!b && !alive && fluxBusy.value) {
          maybeClearFluxBusy(clips.value.find((c) => c.id === fluxBusyClip.value));
        }
      }
    );

    const renderLock = computed(() => {
      const r = props.project?.render || {};
      return {
        style: String(r.style_label || r.style || "—").trim() || "—",
        aspect: String(r.aspect || props.project?.aspect || "16:9").trim() || "16:9",
        resolution: String(r.resolution || "—").trim() || "—",
        locked: !!(r.confirmed || props.project?.duration?.confirmed),
      };
    });
    const fluxOpts = computed(() => {
      const r = props.project?.render || {};
      const locks = props.project?.locks || {};
      return {
        styleLabel: String(r.style_label || r.style || "").trim(),
        styleSuffix: String((locks.style || {}).style_suffix || "").trim(),
      };
    });

    watch(selectedId, () => {
      lipDirty.value = false;
    });

    watch(
      selected,
      (cl) => {
        if (!cl) return;
        const raw = cl.raw || cl;
        const cast = cl.cast || [];
        const location = cl.location || "";
        // 编辑框展示「将下发的英文」；中文画面单独在 visual
        let fp = clipFluxPromptEn(
          {
            ...raw,
            framing: cl.framing,
            flux_prompt: cl.flux_prompt,
            flux_prompt_en: cl.flux_prompt_en,
          },
          { ...fluxOpts.value, cast, location }
        );
        // 若仍大段中文（非仅角色名），强制重写为英文骨架
        const cjkRun = (fp.match(/[\u4e00-\u9fff]{6,}/g) || []).join("");
        if (!fp || isShellFluxPrompt(fp) || cjkRun.length >= 6) {
          fp =
            suggestFluxPrompt(raw, {
              ...fluxOpts.value,
              force: true,
              cast,
              location,
            }) || stripCjkPrompt(fp);
        }
        const lipRaw = clipUserLipPlan({
          ...(raw || {}),
          lip_plan: cl.lip_plan,
          shot: raw?.shot || { lip_plan: cl.lip_plan, dialogue: cl.dialogue },
          assets: raw?.assets,
          dialogue: cl.dialogue,
        });
        const lip =
          lipRaw === "h3" || lipRaw === "native_audio" || lipRaw === "hunyuan"
            ? "h3"
            : lipRaw === "skip"
              ? "skip"
              : "latentsync";
        const keepLip = lipDirty.value ? draft.value.lip_plan : lip;
        draft.value = {
          visual: cl.visual || "",
          dialogue: sanitizeDialogueUi(cl.dialogue || ""),
          note: cl.note || "",
          target_sec: clampClipSec(clipDurationSec(cl, clipSec.value), clipSec.value),
          flux_prompt: fp,
          cast: mapBindName(cast[0] || "", castOptions.value, "cast"),
          location: mapBindName(location || "", locOptions.value, "loc"),
          lip_plan: keepLip || lip,
        };
      },
      { immediate: true }
    );

    const selectedEngine = computed(() => {
      const cl = selected.value;
      if (!cl) return { id: "ltx", label: "LTX", lip: "latentsync" };
      return cl.engine || clipEngineOf(cl.raw || cl);
    });
    const selectedPromptEn = computed(() => {
      const cl = selected.value;
      if (!cl) return "";
      return String(draft.value.flux_prompt || cl.flux_prompt_en || "").trim();
    });

    const title = computed(() => {
      const raw = prodEp.value?.title || spEp.value?.title || "";
      return String(raw).replace(/^第\s*\d+\s*集\s*[·•\-—]?\s*/u, "").trim();
    });
    const summary = computed(
      () =>
        String(
          spEp.value?.outline_text ||
            spEp.value?.goal ||
            spEp.value?.hook ||
            prodEp.value?.summary ||
            ""
        ).trim()
    );
    const durationSec = computed(() => {
      const sum = (clips.value || []).reduce(
        (a, c) => a + (Number(clipDurationSec(c, clipSec.value)) || 0),
        0
      );
      if (sum > 0) return sum;
      return (
        Number(spEp.value?.target_sec || prodEp.value?.target_sec || props.project?.episode_sec || 120) ||
        120
      );
    });

    const pipe = computed(() => {
      const list = clips.value;
      const n = list.length;
      const hasScript =
        list.some((c) => !!(c.visual || c.dialogue)) || Number(spEp.value?.clip_count || 0) > 0;
      const sbN = list.filter((c) =>
        c.storyboard ||
        ["storyboarded", "voiced", "rendered", "approved", "assembled"].includes(c.status)
      ).length;
      const filmN = list.filter((c) =>
        c.clip || ["rendered", "approved", "assembled"].includes(c.status)
      ).length;
      const passN = list.filter((c) => ["approved", "assembled"].includes(c.status)).length;
      const assembled = !!prodEp.value?.assemble;
      const done = [
        true,
        hasScript,
        n > 0 && sbN >= n,
        n > 0 && (filmN >= n || assembled),
        assembled || (n > 0 && passN >= n),
      ];
      let currentIdx = done.findIndex((d) => !d);
      if (currentIdx < 0) currentIdx = EP_STEPS.length - 1;
      return { steps: EP_STEPS, done, currentIdx };
    });

    const globalPhaseLabel = computed(() => {
      const st = String(props.project?.status || "");
      const phase = String(props.project?.phase || props.project?.screenplay?.phase || "");
      if (st === "densifying" || phase === "densifying") return "分片分析中";
      if (
        ["awaiting_script_review", "crew", "ready", "queued", "running_queue", "generating", "done"].includes(
          st
        ) ||
        phase === "densified" ||
        phase === "slice"
      ) {
        return "分片已冻结";
      }
      if (st === "awaiting_outline_review" || st === "purifying") return "分集规划";
      if (st === "awaiting_parse") return "待分片";
      const zh = statusLabelOf(st);
      return zh && zh !== "—" ? zh : "本集";
    });
    const epStageLabel = computed(() => pipe.value.steps[pipe.value.currentIdx] || "规划");
    const headingLine = computed(() => {
      const name = title.value ? ` · ${title.value}` : "";
      return `第 ${epn.value} 集（${globalPhaseLabel.value} · 当前：${epStageLabel.value}）${name}`;
    });
    const statusLine = computed(() => {
      const raw = prodEp.value?.status || (clips.value.length ? "script" : "planned");
      return epStatusZh(raw);
    });

    const railMeta = computed(() => {
      let tAcc = 0;
      return clips.value.map((cl) => {
        const sec = clipDurationSec(cl, clipSec.value);
        const start = tAcc;
        tAcc += sec;
        const hasVid = isVideoAsset(cl.clip);
        const hasSb = isImageAsset(cl.storyboard) || (!!cl.storyboard && !isVideoAsset(cl.storyboard));
        const generating = clipIsGenerating(cl);
        const waiting = generating && clipIsWaiting(cl);
        return {
          ...cl,
          mark: clipDisplayMark(cl),
          generating,
          waiting,
          // 列表：进行中=生成中；仅排队=排队等待；其余用素材真相
          statusShow: generating ? (waiting ? "排队等待" : "生成中") : clipDisplayMark(cl),
          start,
          end: tAcc,
          hasArt: hasVid || hasSb || !!cl.storyboard,
        };
      });
    });

    const selectedGenerating = computed(() => clipIsGenerating(selected.value));
    const selectedProgress = computed(() => clipProgressInfo(selected.value));
    const selectedProgressText = computed(() => selectedProgress.value.text);

    const preview = computed(() => {
      const cl = selected.value;
      if (!cl) return { kind: "empty", text: "选择左侧切片" };
      // 生成/排队中优先 loading，勿被旧成片/旧分镜盖住
      if (clipIsGenerating(cl)) {
        const info = clipProgressInfo(cl);
        return {
          kind: "loading",
          text: info.text,
          id: cl.id,
          pct: info.pct,
          step: info.step,
          stepLabel: info.stepLabel,
          status: info.status,
          isCurrent: info.isCurrent,
          waiting: !!info.waiting,
          queueAhead: info.queueAhead,
          steps: info.steps,
        };
      }
      if (isVideoAsset(cl.clip)) {
        const sec = clipDurationSec(cl, clipSec.value);
        return {
          kind: "video",
          src: assetUrl(props.novelId, cl.clip),
          caption: `成片视频${cl.provider ? ` · ${cl.provider}` : ""} · ${cl.id} · ${sec}s`,
          durationSec: sec,
        };
      }
      if (cl.renderError) return { kind: "error", text: cl.renderError, id: cl.id };
      if (cl.storyboard) {
        return {
          kind: "image",
          src: assetUrl(props.novelId, cl.storyboard),
          caption: `分镜图 · ${cl.id}${cl.locked ? " · 已锁定" : ""}`,
        };
      }
      return { kind: "empty", text: "暂无分镜图 / 成片视频", id: cl.id };
    });

    const scriptScenes = computed(() => spEp.value?.scenes || []);
    const canGen = computed(() => !!(prodEp.value?.clips || []).length);
    const selectedHighRisk = computed(() => !!(selected.value && selected.value.highRisk));
    const hasStoryboard = computed(() => !!(selected.value && selected.value.storyboard));
    const isFrameLocked = computed(() => !!(selected.value && selected.value.locked));

    function selectClip(id) {
      selectedId.value = id;
      previewMediaSec.value = null;
    }
    function onPreviewMeta(ev) {
      const d = Number(ev?.target?.duration);
      previewMediaSec.value = Number.isFinite(d) && d > 0 ? Math.round(d * 10) / 10 : null;
    }
    function back() {
      router.push({ name: "video-episodes", params: { id: props.novelId } });
    }
    function onSecInput() {
      draft.value.target_sec = clampClipSec(draft.value.target_sec, clipSec.value);
    }
    function payloadBase() {
      const cl = selected.value;
      if (!cl) return null;
      const sec = clampClipSec(draft.value.target_sec, clipSec.value);
      draft.value.target_sec = sec;
      const castName = String(draft.value.cast || "").trim();
      const dlg = sanitizeDialogueUi(draft.value.dialogue);
      draft.value.dialogue = dlg;
      const hasDlg = !!dlg;
      const lip = String(draft.value.lip_plan || "").trim();
      return {
        ep: epn.value,
        clip_id: cl.id,
        visual: draft.value.visual,
        dialogue: dlg,
        note: draft.value.note,
        target_sec: sec,
        flux_prompt: draft.value.flux_prompt,
        cast: castName ? [castName] : [],
        location: String(draft.value.location || "").trim(),
        // 用户显式选了口型方案就下发（含 h3）；勿因无台词漏传被刷回默认
        lip_plan: lip
          ? lip
          : hasDlg
            ? "latentsync"
            : undefined,
      };
    }
    function saveClip() {
      // 仅持久化本镜编辑字段，绝不带 _thenStoryboard / regenerate
      const p = payloadBase();
      if (!p) return;
      const { _thenStoryboard, regenerate, hasProd, unlock, locked, ...rest } = p;
      emit("save-clip", rest);
    }
    function onLipPlanChange() {
      lipDirty.value = true;
      const p = payloadBase();
      if (!p) return;
      const { _thenStoryboard, regenerate, hasProd, unlock, locked, ...rest } = p;
      emit("save-clip", {
        ...rest,
        lip_plan: String(draft.value.lip_plan || "latentsync").trim() || "latentsync",
      });
    }
    function polishFlux() {
      const cl = selected.value;
      if (!cl) return;
      const castName = String(draft.value.cast || "").trim();
      const location = String(draft.value.location || "").trim();
      const raw = {
        ...(cl.raw || cl),
        visual: draft.value.visual,
        dialogue: draft.value.dialogue,
        framing: cl.framing,
        cast: castName ? [castName] : cl.cast || [],
        location: location || cl.location || "",
      };
      draft.value.flux_prompt =
        suggestFluxPrompt(raw, {
          ...fluxOpts.value,
          force: true,
          cast: castName ? [castName] : cl.cast || [],
          location: location || cl.location || "",
        }) || draft.value.flux_prompt;
    }
    function setEngine(next) {
      const cl = selected.value;
      if (!cl || selectedGenerating.value) return;
      const id = String(next || "").toLowerCase() === "h3" ? "h3" : "ltx";
      draft.value.lip_plan = id === "h3" ? "h3" : "latentsync";
      lipDirty.value = true;
      // 高危特写切引擎后立刻重跑分镜+成片路径
      const p = payloadBase();
      if (!p) return;
      fluxBusy.value = true;
      fluxBusyClip.value = cl.id;
      fluxBusyBaselineSb.value = String(cl.storyboard || "");
      fluxBusySawActive.value = false;
      emit("save-clip", {
        ...p,
        lip_plan: draft.value.lip_plan,
        locked: false,
        unlock: true,
        _thenStoryboard: true,
        hasProd: !!cl.hasProd,
        note: id === "h3" ? "切 H3/Hunyuan 原生音画并重生成" : "切 LTX + LatentSync 并重生成",
      });
    }
    function genStoryboard() {
      const cl = selected.value;
      const p = payloadBase();
      if (!cl || !p) return;
      if (cl.locked) {
        // 锁定后须先解锁再重生成——由「重新生成」路径处理
        return;
      }
      if (clipIsGenerating(cl)) return;
      fluxBusy.value = true;
      fluxBusyClip.value = cl.id;
      fluxBusyBaselineSb.value = String(cl.storyboard || "");
      fluxBusySawActive.value = false;
      emit("save-clip", { ...p, _thenStoryboard: true, hasProd: !!cl.hasProd });
    }
    function regenStoryboard() {
      const cl = selected.value;
      const p = payloadBase();
      if (!cl || !p) return;
      if (clipIsGenerating(cl)) return;
      fluxBusy.value = true;
      fluxBusyClip.value = cl.id;
      fluxBusyBaselineSb.value = String(cl.storyboard || "");
      fluxBusySawActive.value = false;
      emit("save-clip", {
        ...p,
        locked: false,
        _thenStoryboard: true,
        hasProd: !!cl.hasProd,
        unlock: true,
      });
    }
    function lockFrame() {
      const cl = selected.value;
      const p = payloadBase();
      if (!cl || !p || !cl.storyboard) return;
      emit("lock-frame", { ...p, locked: true });
    }
    function retry(step) {
      const cl = selected.value;
      if (!cl?.hasProd) return;
      emit("retry-clip", { ep: epn.value, clip_id: cl.id, step });
    }
    /** 本镜成片：TTS→render（尊重已存 lip_plan / 定妆绑定）；不跑整集一键。 */
    function genVideo(clipOrId) {
      const id = typeof clipOrId === "string" ? clipOrId : clipOrId?.id;
      const cl =
        (id && clips.value.find((c) => c.id === id)) || selected.value;
      if (!cl?.hasProd) return;
      if (!(cl.storyboard || (cl.id === selected.value?.id && hasStoryboard.value))) {
        return;
      }
      if (clipIsGenerating(cl)) return;
      const isSelected = selected.value && cl.id === selected.value.id;
      const p = isSelected ? payloadBase() : null;
      const hasDlg = !!(
        String((p && p.dialogue) || cl.dialogue || "").trim()
      );
      // 有台词从 tts 起；无台词直接 render（仍走本镜队列，非整集）
      const step = hasDlg ? "tts" : "render";
      fluxBusy.value = true;
      fluxBusyClip.value = cl.id;
      fluxBusyBaselineSb.value = String(cl.storyboard || "");
      fluxBusySawActive.value = false;
      emit("retry-clip", {
        ep: epn.value,
        clip_id: cl.id,
        step,
        persist: !!p,
        visual: p?.visual ?? cl.visual,
        dialogue: p?.dialogue ?? cl.dialogue,
        note: p?.note || "本镜生成视频",
        target_sec: p?.target_sec ?? cl.target_sec,
        flux_prompt: p?.flux_prompt ?? cl.flux_prompt,
        cast: p?.cast,
        location: p?.location ?? cl.location,
        lip_plan: p?.lip_plan ?? cl.lip_plan,
      });
    }
    function onRailGenVideo(cl, ev) {
      ev?.stopPropagation?.();
      ev?.preventDefault?.();
      genVideo(cl);
    }
    function openReparse() {
      reparseSec.value = clipSec.value <= 5 ? clipSec.value : 5;
      if (!REPARSE_SECS.includes(reparseSec.value)) reparseSec.value = 5;
      showReparse.value = true;
    }
    function confirmReparse() {
      const sec = clampClipSec(reparseSec.value, 5);
      showReparse.value = false;
      emit("densify", {
        parse_episodes: [epn.value],
        clip_sec: sec,
        note: `重新解析第${epn.value}集 · 每片${sec}s`,
      });
    }
    function onBindChange() {
      // 手改角色/场景后可即时润色中文 prompt（不强制）
      if (!draft.value.flux_prompt || isShellFluxPrompt(draft.value.flux_prompt)) {
        polishFlux();
      }
    }

    return {
      epn,
      title,
      headingLine,
      statusLine,
      renderLock,
      summary,
      durationSec,
      clips,
      railMeta,
      selected,
      draft,
      preview,
      previewMediaSec,
      onPreviewMeta,
      pipe,
      scriptScenes,
      canGen,
      prodEp,
      selectedHighRisk,
      selectedEngine,
      selectedPromptEn,
      setEngine,
      showReparse,
      reparseSec,
      REPARSE_SECS,
      LIP_PLAN_OPTS,
      castOptions,
      locOptions,
      hasStoryboard,
      isFrameLocked,
      fluxBusy,
      selectedGenerating,
      selectedProgress,
      selectedProgressText,
      selectClip,
      back,
      saveClip,
      retry,
      onSecInput,
      openReparse,
      confirmReparse,
      clipRiskTags,
      sanitizeDialogueUi,
      polishFlux,
      genStoryboard,
      regenStoryboard,
      genVideo,
      onRailGenVideo,
      lockFrame,
      onBindChange,
      onLipPlanChange,
      gen: () => emit("generate", epn.value),
      genForce: () => emit("generate", epn.value, { force: true }),
    };
  },
  template: `
  <div class="video-page video-detail-page">
    <header class="video-detail-head">
      <button type="button" class="ghost video-detail-back" @click="back">← 返回集列表</button>
      <div class="video-detail-heading">
        <h2 class="video-page-title page-h" style="margin:0">{{ headingLine }}</h2>
        <p class="muted video-detail-sub">{{ clips.length }} 片 · {{ Math.round(durationSec) }}s · {{ statusLine }} · 当前「{{ pipe.steps[pipe.currentIdx] }}」</p>
        <p class="muted-line ep-render-lock" title="确认设定后锁定，集详情只读">
          风格 {{ renderLock.style }} · 画幅 {{ renderLock.aspect }} · 分辨率 {{ renderLock.resolution }}
          <span class="ep-lock-tag">{{ renderLock.locked ? '已锁定' : '待确认设定' }}</span>
        </p>
        <ol class="ep-steps" aria-label="本集进度">
          <li v-for="(label, i) in pipe.steps" :key="label" class="ep-step" :class="i < pipe.currentIdx ? 'is-done' : i === pipe.currentIdx ? 'is-current' : 'is-todo'">
            <span class="ep-step-mark">{{ i < pipe.currentIdx ? '✓' : i === pipe.currentIdx ? '●' : '○' }}</span>
            <span class="ep-step-label">{{ label }}</span>
          </li>
        </ol>
        <p v-if="summary" class="muted-line" style="margin-top:0.35rem">摘要：{{ summary.slice(0, 220) }}{{ summary.length > 220 ? '…' : '' }}</p>
      </div>
      <div class="video-detail-actions row">
        <button v-if="canGen" class="primary" type="button" :disabled="busy" title="入队本集分镜→成片并跑队列" @click="gen">自动化一键生成</button>
        <button v-if="canGen" class="ghost" type="button" :disabled="busy" @click="genForce">强制重生成</button>
        <a v-if="prodEp?.assemble" class="ghost" style="padding:0.55rem 0.95rem;border:1px solid var(--line);border-radius:10px;text-decoration:none;color:inherit"
           :href="'/api/novels/' + novelId + '/video/asset/' + encodeURIComponent(prodEp.assemble)" target="_blank" rel="noopener">打开合集</a>
        <span v-if="!canGen && !clips.length" class="muted">本集尚无切片</span>
      </div>
    </header>

    <details class="ep-script-panel" :open="!!scriptScenes.length">
      <summary class="ep-script-summary">
        <span class="ep-script-summary-l">本集剧本 · {{ scriptScenes.length }} 场 · {{ clips.length }} 片</span>
        <span class="ep-script-summary-actions row">
          <button
            v-if="canGen"
            type="button"
            class="primary ep-auto-gen-btn"
            :disabled="busy"
            title="入队本集分镜→成片并跑队列"
            @click.stop.prevent="gen"
          >自动化一键生成</button>
          <button
            type="button"
            class="ghost ep-reparse-btn"
            :disabled="busy"
            @click.stop.prevent="openReparse"
          >重新解析本集</button>
        </span>
      </summary>
      <div class="ep-script-body">
        <section v-for="(sc, si) in scriptScenes" :key="sc.id || si" class="ep-script-scene">
          <h4>{{ sc.id || ('场'+(si+1)) }} · {{ sc.title || sc.location || '场次' }}</h4>
          <p v-if="sc.summary || sc.goal" class="muted">{{ String(sc.summary || sc.goal).slice(0, 200) }}</p>
          <ol v-if="(sc.clips||[]).length" class="ep-script-clips">
            <li v-for="(cl, ci) in sc.clips" :key="cl.id || ci">
              <strong>{{ cl.id || ('片'+(ci+1)) }}</strong>
              <span v-if="cl.framing" class="muted"> · {{ cl.framing }}</span>
              <span v-if="clipRiskTags(cl).length" class="risk-tags">
                <span v-for="t in clipRiskTags(cl)" :key="t.id" class="risk-tag" :class="'tone-' + t.tone">{{ t.label }}</span>
              </span>
              <div class="ep-script-vis">{{ cl.visual || cl.action || '（无画面）' }}</div>
              <div v-if="sanitizeDialogueUi(cl.dialogue)" class="ep-script-dlg">「{{ sanitizeDialogueUi(cl.dialogue).slice(0, 160) }}」</div>
            </li>
          </ol>
          <p v-else class="muted">本场尚无片</p>
        </section>
        <p v-if="!scriptScenes.length" class="muted">本集尚无剧本场次——请回提纯确认，或待分片分析完成。</p>
      </div>
    </details>

    <div class="detail-split">
      <aside class="detail-left" aria-label="全部切片">
        <nav v-if="railMeta.length" class="clip-rail">
          <div class="clip-rail-head muted">全部 {{ railMeta.length }} 片 · 点选编辑</div>
          <div class="clip-rail-list">
            <div
              v-for="cl in railMeta"
              :key="cl.id"
              class="clip-rail-item"
              :class="{ 'is-on': selected && selected.id === cl.id, 'has-art': cl.hasArt, 'is-high-risk': cl.highRisk, 'is-locked': cl.locked, 'is-generating': cl.generating }"
              role="button"
              tabindex="0"
              @click="selectClip(cl.id)"
              @keydown.enter.prevent="selectClip(cl.id)"
              @keydown.space.prevent="selectClip(cl.id)"
            >
              <span class="cr-ord">{{ cl.ord }}</span>
              <span class="cr-body">
                <span class="cr-id">{{ cl.id }}<span v-if="cl.locked" class="cr-lock-check" title="已锁定首帧">✓</span></span>
                <span class="cr-meta muted">{{ cl.statusShow }} · {{ cl.target_sec }}s · {{ Math.round(cl.start) }}–{{ Math.round(cl.end) }}s</span>
                <span v-if="cl.risks.length" class="risk-tags">
                  <span v-for="t in cl.risks" :key="t.id" class="risk-tag" :class="'tone-' + t.tone">{{ t.label }}</span>
                </span>
              </span>
              <button
                v-if="cl.hasProd && cl.storyboard"
                type="button"
                class="btn-sec cr-gen-video"
                :disabled="busy || cl.generating || isFrameLocked"
                title="只生成本镜成片（TTS→视频），非整集一键"
                @click="onRailGenVideo(cl, $event)"
              >生成视频</button>
            </div>
          </div>
        </nav>
        <p v-else class="muted detail-empty">本集尚无切片</p>
      </aside>

      <div class="detail-work" style="display:grid;grid-template-columns:minmax(220px,40%) minmax(0,1fr);grid-template-areas:'preview edit';align-items:stretch;min-width:0">
        <section class="detail-preview-pane" style="grid-area:preview;min-width:0" aria-label="预览">
          <div class="detail-preview">
            <figure v-if="preview.kind==='video'" class="detail-preview-media">
              <video
                :src="preview.src"
                controls
                playsinline
                preload="metadata"
                @loadedmetadata="onPreviewMeta"
              ></video>
              <figcaption>{{ preview.caption }}<template v-if="previewMediaSec"> · 播放器 {{ previewMediaSec }}s</template></figcaption>
            </figure>
            <figure v-else-if="preview.kind==='image'" class="detail-preview-media">
              <img :src="preview.src" alt="分镜图" />
              <figcaption>{{ preview.caption }}</figcaption>
            </figure>
            <div v-else-if="preview.kind==='loading'" class="detail-preview-empty detail-preview-loading" aria-busy="true">
              <strong v-if="preview.id">{{ preview.id }}</strong>
              <span class="flux-spin" aria-hidden="true"></span>
              <span class="clip-prog-step">
                <template v-if="preview.waiting">排队等待<template v-if="preview.queueAhead != null"> · 前方 {{ preview.queueAhead }} 步</template></template>
                <template v-else>{{ preview.stepLabel || '生成中' }} · {{ preview.status }}<template v-if="preview.isCurrent"> · 进行中</template></template>
              </span>
              <div
                class="clip-prog-bar"
                :class="{ 'is-waiting': preview.waiting }"
                role="progressbar"
                :aria-valuenow="preview.waiting ? 0 : (preview.pct || 0)"
                aria-valuemin="0"
                aria-valuemax="100"
              >
                <i :style="{ width: (preview.waiting ? 0 : Math.max(4, Math.min(100, preview.pct || 4))) + '%' }"></i>
              </div>
              <span class="clip-prog-pct">{{ preview.waiting ? '等待中' : (Math.round(preview.pct || 0) + '%') }}</span>
              <ol v-if="!preview.waiting && preview.steps && preview.steps.length" class="clip-prog-steps">
                <li
                  v-for="s in preview.steps"
                  :key="s.id"
                  :class="'is-' + (s.state || 'todo')"
                >{{ s.label }}</li>
              </ol>
              <span class="muted clip-prog-meta">{{ preview.text }}</span>
            </div>
            <div v-else-if="preview.kind==='error'" class="detail-preview-empty">
              <strong>{{ preview.id }}</strong>
              <span class="err">{{ preview.text }}</span>
            </div>
            <div v-else class="detail-preview-empty">
              <strong v-if="preview.id">{{ preview.id }}</strong>
              <span class="muted">{{ preview.text }}</span>
            </div>
          </div>
        </section>

        <section class="detail-right" style="grid-area:edit;min-width:0" aria-label="画面台词建议">
          <article v-if="selected" class="detail-editor sp-clip clip-card" :class="{ 'is-high-risk': selectedHighRisk, 'is-locked': isFrameLocked }">
            <header class="detail-editor-head">
              <span class="clip-ord">#{{ selected.ord }}</span>
              <strong class="clip-id">{{ selected.id }}</strong>
              <span class="muted clip-status">{{ selected.status }}<template v-if="selected.framing"> · {{ selected.framing }}</template><template v-if="selected.engine"> · {{ selected.engine.label }}</template><template v-if="isFrameLocked"> · 已锁定 ✓</template><template v-if="selectedGenerating"> · {{ selectedProgressText }}</template></span>
              <span v-if="selected.risks.length" class="risk-tags">
                <span v-for="t in selected.risks" :key="t.id" class="risk-tag" :class="'tone-' + t.tone">{{ t.label }}</span>
              </span>
            </header>
            <div v-if="selectedHighRisk" class="clip-risk-banner" role="status">
              ⚠️ 高危特写（景别={{ selected.framing || '特写' }}）：当前引擎 {{ selectedEngine.label }}。
              可切换 LTX ↔ H3 后重生成，或局部重绘/超分。
              <div class="row clip-engine-switch" style="margin-top:0.45rem;gap:0.4rem;flex-wrap:wrap">
                <button type="button" class="ghost" :class="{ 'is-on': selectedEngine.id === 'ltx' }" :disabled="busy || selectedGenerating" @click="setEngine('ltx')">LTX + LatentSync</button>
                <button type="button" class="ghost" :class="{ 'is-on': selectedEngine.id === 'h3' }" :disabled="busy || selectedGenerating" @click="setEngine('h3')">H3 / Hunyuan 原生</button>
              </div>
            </div>
            <div v-else class="clip-engine-line muted" style="margin:0.35rem 0 0.5rem;font-size:0.78rem">
              成片引擎：{{ selectedEngine.label }}
              <template v-if="String(selected.framing || '').includes('中景')"> · 景别中景，不按高危特写处理</template>
            </div>

            <div class="clip-bind-row">
              <label class="sp-field field clip-bind-field"><span class="sp-label">角色（素材库）</span>
                <select v-model="draft.cast" :disabled="busy || isFrameLocked" @change="onBindChange">
                  <option value="">— 未绑定 —</option>
                  <option v-for="o in castOptions" :key="o.name" :value="o.name">{{ o.label }}</option>
                </select>
              </label>
              <label class="sp-field field clip-bind-field"><span class="sp-label">场景（素材库）</span>
                <select v-model="draft.location" :disabled="busy || isFrameLocked" @change="onBindChange">
                  <option value="">— 未绑定 —</option>
                  <option v-for="o in locOptions" :key="o.name" :value="o.name">{{ o.label }}</option>
                </select>
              </label>
            </div>

            <div class="clip-lr">
              <div class="clip-lr-main">
                <label class="sp-field field"><span class="sp-label">画面（中文可编）</span>
                  <textarea class="sp-visual detail-visual" rows="3" v-model="draft.visual" :disabled="busy || isFrameLocked"></textarea>
                </label>
                <label class="sp-field field"><span class="sp-label">下发英文 · Comfy/Flux（实际送模；勿只填中文）</span>
                  <textarea class="sp-flux detail-flux" rows="4" v-model="draft.flux_prompt" :disabled="busy || isFrameLocked" placeholder="medium shot cinematic still, cast: …, action: …"></textarea>
                  <span class="muted" style="display:block;margin-top:0.25rem;font-size:0.78rem">
                    上框=中文画面；本框=纯英文下发。润色会按景别重写英文。
                  </span>
                </label>
                <div class="row clip-flux-tools">
                  <button type="button" class="ghost" :disabled="busy || isFrameLocked" @click="polishFlux">润色英文</button>
                </div>
                <label class="sp-field field"><span class="sp-label">台词</span>
                  <textarea class="sp-dialogue detail-dialogue" rows="2" v-model="draft.dialogue" :disabled="busy || isFrameLocked" placeholder="只填角色对白，勿写剧情钩子"></textarea>
                </label>
                <label v-if="String(draft.dialogue || '').trim() || draft.lip_plan === 'h3'" class="sp-field field lip-plan-field">
                  <span class="sp-label">口型 / 音频方案</span>
                  <select v-model="draft.lip_plan" :disabled="busy || isFrameLocked" @change="onLipPlanChange">
                    <option v-for="o in LIP_PLAN_OPTS" :key="o.id" :value="o.id">{{ o.label }}</option>
                  </select>
                  <span class="muted" style="display:block;margin-top:0.25rem;font-size:0.78rem">
                    H3=原生音画；TTS+LatentSync=先配音再贴口型。写入 shot.lip_plan。
                  </span>
                  <span
                    v-if="selected && selected.lipSoftFail"
                    class="muted"
                    style="display:block;margin-top:0.2rem;font-size:0.75rem;color:#fbbf24"
                  >
                    上次成片口型 soft-fail（已用 LTX 原片），上方仍是你的方案，不是「跳过」。
                  </span>
                </label>
              </div>
              <aside class="clip-lr-side">
                <div class="clip-lr-dur">
                  <span class="sp-label">片长</span>
                  <input
                    class="sp-sec"
                    type="number"
                    min="1"
                    max="12"
                    step="1"
                    v-model.number="draft.target_sec"
                    :disabled="busy || isFrameLocked"
                    @change="onSecInput"
                    @blur="onSecInput"
                  />
                  <span class="muted">秒（成片按实长；规划 8–12）</span>
                </div>
                <label class="sp-field field"><span class="sp-label">建议</span>
                  <textarea class="sp-note clip-note" rows="2" v-model="draft.note" :disabled="busy || isFrameLocked" placeholder="构图、光线、动作…"></textarea>
                </label>
                <div class="clip-lr-actions row">
                  <button
                    type="button"
                    class="btn-sec clip-save-btn" data-ui="force2"
                    :disabled="busy || isFrameLocked"
                    title="仅写入本镜编辑（画面/英文/片长/台词/口型），不触发生成"
                    @click="saveClip"
                  >保存</button>
                </div>
                <div class="clip-flux-actions">
                  <button
                    v-if="!hasStoryboard"
                    type="button"
                    class="primary"
                    :disabled="busy || selectedGenerating || isFrameLocked"
                    @click="genStoryboard"
                  >{{ selectedGenerating ? '生成中…' : '生成分镜图(Flux)' }}</button>
                  <template v-else>
                    <button
                      type="button"
                      class="ghost"
                      :disabled="busy || selectedGenerating"
                      @click="regenStoryboard"
                    >{{ selectedGenerating ? '生成中…' : '重新生成分镜' }}</button>
                    <p v-if="selectedGenerating" class="muted clip-gen-progress" style="margin:0.35rem 0 0;font-size:0.78rem">{{ selectedProgressText }}</p>
                    <button
                      type="button"
                      class="primary"
                      :disabled="busy || selectedGenerating || isFrameLocked || !hasStoryboard"
                      @click="lockFrame"
                    >{{ isFrameLocked ? '已锁定首帧' : '确认并锁定首帧' }}</button>
                  </template>
                  <button
                    v-if="selected.hasProd && hasStoryboard"
                    type="button"
                    class="btn-sec clip-gen-video-btn"
                    data-ui="gen-video"
                    :disabled="busy || selectedGenerating || isFrameLocked"
                    title="只生成本镜成片：保存编辑后入队 TTS→视频（尊重 lip_plan）。非整集一键。"
                    @click="genVideo()"
                  >{{ selectedGenerating ? '生成中…' : '生成视频' }}</button>
                  <p v-else-if="selected.hasProd && !hasStoryboard" class="muted" style="margin:0.25rem 0 0;font-size:0.75rem">先生成分镜图，再点「生成视频」</p>
                </div>
                <div v-if="selected.hasProd" class="clip-actions detail-edit-actions clip-lr-actions row" style="margin-top:0.4rem">
                  <button type="button" class="ghost" :disabled="busy || isFrameLocked || selectedGenerating" @click="retry('tts')">仅 TTS</button>
                  <button type="button" class="ghost" :disabled="busy || isFrameLocked || selectedGenerating" @click="retry('render')">仅成片步</button>
                </div>
              </aside>
            </div>
          </article>
          <p v-else class="muted">无可编辑切片</p>
        </section>
      </div>
    </div>

    <Modal :open="showReparse" title="重新解析本集" @close="showReparse = false">
      <p class="muted-line">仅重跑第 {{ epn }} 集分片。请选择每片秒数（默认 ≤5）。</p>
      <div class="reparse-sec-opts" role="radiogroup" aria-label="每片秒数">
        <label v-for="s in REPARSE_SECS" :key="s" class="reparse-sec-opt" :class="{ 'is-on': reparseSec === s }">
          <input type="radio" name="reparse-sec" :value="s" v-model.number="reparseSec" />
          <span>{{ s }} 秒</span>
        </label>
      </div>
      <template #footer>
        <div class="modal-actions">
          <div class="modal-actions-secondary"></div>
          <div class="modal-actions-primary">
            <button class="ghost" type="button" @click="showReparse = false">取消</button>
            <button class="primary" type="button" :disabled="busy" @click="confirmReparse">确认重跑本集</button>
          </div>
        </div>
      </template>
    </Modal>
  </div>
  `,
};

import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { api, waitJob } from "../api.js";
import { PAGES, FLOW, flowState } from "../pipeline.js";

export default {
  name: "VideoShell",
  props: {
    toast: { type: Function, default: null },
  },
  emits: ["busy", "title"],
  setup(props, { emit }) {
    const route = useRoute();
    const router = useRouter();
    const novelId = computed(() => String(route.params.id || ""));
    const novel = ref(null);
    const video = ref(null);
    const busy = ref(false);
    const pollTimer = ref(null);

    const project = computed(() => video.value?.project || null);
    const progress = computed(() => video.value?.progress || {});
    const page = computed(() => {
      const n = route.name || "";
      if (String(n).startsWith("video-")) return String(n).slice(6);
      return "purify";
    });
    const flow = computed(() => flowState(page.value, project.value));
    const pipePct = computed(() => Number(progress.value.pipeline_pct) || 0);
    const run = computed(() => novel.value?.run || {});
    const agentLine = computed(() => {
      const r = run.value;
      const p = progress.value;
      const agent = r.agent || p.current_agent || "";
      const skill = r.skill || p.current_skill || "";
      if (!agent && !r.message) return "";
      return [agent, skill ? String(skill).replace(/\.md$/, "") : "", r.message || ""]
        .filter(Boolean)
        .join(" · ");
    });
    const taskShow = computed(() => {
      if (busy.value || !!run.value.job_alive) return true;
      const st = project.value?.status || "";
      // 假进度：状态还在跑但进程已死 → 不显示任务条
      if (!run.value.job_alive && ["purifying", "densifying", "crew", "queued", "running_queue", "generating"].includes(st)) {
        return false;
      }
      return ["purifying", "densifying", "crew", "queued", "running_queue", "generating"].includes(st);
    });

    function tip(t, k = "") {
      props.toast?.(t, k);
    }
    function setBusy(on) {
      busy.value = !!on;
      emit("busy", !!on);
    }

    async function refresh() {
      if (!novelId.value) return;
      const [n, v] = await Promise.all([
        api(`/api/novels/${novelId.value}`),
        api(`/api/novels/${novelId.value}/video`),
      ]);
      novel.value = n;
      video.value = v;
      if (!v?.exists) {
        await api(`/api/novels/${novelId.value}/video/open`, { method: "POST", body: "{}" });
        video.value = await api(`/api/novels/${novelId.value}/video`);
      }
      emit("title", n?.meta?.title || "视频工作室");
    }

    function go(name) {
      router.push({ name: `video-${name}`, params: { id: novelId.value } });
    }

    async function runJob(label, path, body) {
      setBusy(true);
      tip(`${label}…`);
      try {
        const data = await api(path, { method: "POST", body: JSON.stringify(body || {}) });
        if (data?.run || data?.job_alive !== undefined) await waitJob(novelId.value);
        await refresh();
        tip(`${label}完成`, "ok");
        return data;
      } catch (e) {
        tip(e.message || `${label}失败`, "err");
        throw e;
      } finally {
        setBusy(false);
        await refresh().catch(() => {});
      }
    }

    async function onPlan(p) {
      await api(`/api/novels/${novelId.value}/video/plan`, {
        method: "POST",
        body: JSON.stringify({
          episode_count: p.episode_count,
          episode_min: p.episode_min,
          aspect: p.aspect,
          style: p.style,
          resolution: p.resolution,
          video_kind: p.video_kind,
          portrait_mode: p.portrait_mode,
        }),
      });
      await refresh();
      tip("规划已保存", "ok");
    }
    async function onOutline(p) {
      await onPlan(p);
      await runJob("分集规划", `/api/novels/${novelId.value}/video/director`, {
        episode_count: p.episode_count,
        episode_min: p.episode_min,
        note: p.note || "",
        parse_episodes: p.parse_episodes?.length ? p.parse_episodes : undefined,
      });
    }
    async function onDensify(p) {
      if (!p.parse_episodes?.length) return tip("请先勾选解析集", "err");
      await runJob("分片分析", `/api/novels/${novelId.value}/video/densify`, {
        parse_episodes: p.parse_episodes,
        note: p.note || "",
      });
    }
    async function onConfirm(p) {
      go("cast");
      await onPlan(p);
      await runJob("确认设定→定妆", `/api/novels/${novelId.value}/video/confirm`, {
        accepted: true,
        episode_count: p.episode_count,
        total_sec: p.episode_count * p.episode_min * 60,
        aspect: p.aspect,
        resolution: p.resolution,
        style: p.style,
        video_kind: p.video_kind,
        portrait_mode: p.portrait_mode,
        parse_episodes: p.parse_episodes?.length ? p.parse_episodes : undefined,
      });
      go("cast");
    }
    async function onCastRef(opts) {
      await runJob("定妆生图", `/api/novels/${novelId.value}/video/cast-ref`, {
        missing_only: !!opts?.missing_only,
        force: !!opts?.force,
        wait: false,
      });
    }
    async function onGenerate(ep) {
      await runJob(`生成第${ep}集`, `/api/novels/${novelId.value}/video/generate-episode`, {
        episode: ep,
        drain: true,
      });
    }
    async function onDrain() {
      await runJob("跑队列", `/api/novels/${novelId.value}/video/queue`, { drain: true, max_steps: 1 });
    }
    async function onExport() {
      await runJob("导出", `/api/novels/${novelId.value}/video/export`, {});
      window.open(`/api/novels/${novelId.value}/video/export.zip`, "_blank");
    }
    async function onHeal(ep) {
      await runJob(
        "修复片数",
        `/api/novels/${novelId.value}/video/heal-clips${ep ? `?ep=${ep}` : ""}`,
        {}
      );
    }

    async function onFullRepurify(p) {
      const runDir = !!p?.run_director && !!(p.parse_episodes || []).length;
      setBusy(true);
      tip("全部重新提纯：清空中…");
      try {
        const data = await api(`/api/novels/${novelId.value}/video/full-repurify`, {
          method: "POST",
          body: JSON.stringify({
            confirm: "全部重新提纯",
            keep_library: false,
            run_director: runDir,
            episode_count: p?.episode_count,
            episode_min: p?.episode_min,
            note: p?.note || "",
            parse_episodes: p?.parse_episodes?.length ? p.parse_episodes : undefined,
            aspect: p?.aspect,
            style: p?.style,
            resolution: p?.resolution,
            video_kind: p?.video_kind,
            portrait_mode: p?.portrait_mode,
          }),
        });
        const nDel = (data?.deleted || []).length;
        tip(
          `已全部重新提纯：清 ${nDel} 项` + (runDir ? " · 分集规划已启动" : " · 可再点「分集规划」"),
          "ok"
        );
        if (runDir && (data?.run || data?.job_alive)) {
          await waitJob(novelId.value);
        }
        await refresh();
        go("purify");
      } catch (e) {
        tip(e.message || "全部重新提纯失败", "err");
        await refresh().catch(() => {});
      } finally {
        setBusy(false);
      }
    }

    watch(novelId, () => refresh().catch((e) => tip(e.message, "err")));
    onMounted(async () => {
      try {
        await refresh();
      } catch (e) {
        tip(e.message, "err");
      }
      pollTimer.value = setInterval(() => {
        if (taskShow.value || busy.value) refresh().catch(() => {});
      }, 4000);
    });
    onUnmounted(() => {
      if (pollTimer.value) clearInterval(pollTimer.value);
    });

    return {
      PAGES,
      FLOW,
      novelId,
      project,
      progress,
      busy,
      page,
      flow,
      pipePct,
      agentLine,
      taskShow,
      run,
      tip,
      go,
      onPlan,
      onOutline,
      onDensify,
      onConfirm,
      onCastRef,
      onGenerate,
      onDrain,
      onExport,
      onHeal,
      onFullRepurify,
      deskHref: computed(() => `/#/book/${novelId.value}`),
      title: computed(() => novel.value?.meta?.title || novelId.value || "未选书"),
      metaLine: computed(() => {
        const r = project.value?.render || {};
        const n = project.value?.episode_count_target || project.value?.episode_count || "—";
        const clips = progress.value.clips_total || 0;
        return `${r.aspect || "16:9"} · ${r.style_label || r.style || "风格"} · ${n}集 · ${clips}片 · ${project.value?.status || "—"}`;
      }),
    };
  },
  template: `
  <div class="studio">
    <aside class="side">
      <a class="back" :href="deskHref">← 回书桌</a>
      <div>
        <p class="brand-name">妙笔生影</p>
        <p class="brand-sub">视频工作室</p>
      </div>
      <p class="book-title">{{ title }}</p>
      <p class="book-meta">{{ metaLine }}</p>
      <div class="side-label">进度</div>
      <div class="pipe-pct">
        <div class="track"><i :style="{ width: Math.max(0, Math.min(100, pipePct)) + '%' }"></i></div>
        <span>{{ Math.round(pipePct) || 0 }}%</span>
      </div>
      <ol class="pipe-steps">
        <li v-for="s in (progress.pipeline_steps || [])" :key="s.id" class="pipe-step" :class="'is-' + (s.state || 'todo')">
          <span class="pipe-mark">{{ s.state === 'done' ? '✓' : s.state === 'current' ? '●' : '○' }}</span>
          <span>{{ s.label }}</span>
        </li>
      </ol>
      <p v-if="agentLine && taskShow" class="agent-chip">{{ agentLine }}</p>
    </aside>
    <div class="main">
      <header class="top">
        <div class="top-brand">
          <strong>妙笔生影</strong>
          <span>一镜成影</span>
        </div>
        <nav class="top-nav">
          <button v-for="p in PAGES" :key="p.id" type="button" :class="{ 'is-on': page === p.id }" @click="go(p.id)">{{ p.label }}</button>
        </nav>
      </header>
      <div class="taskbar" :class="{ hidden: !taskShow }">
        <div class="taskbar-h">
          <span>{{ run.message || agentLine || '视频任务' }}</span>
          <span>{{ Math.round(pipePct) || 0 }}%</span>
        </div>
        <div class="bar"><i :style="{ width: Math.max(4, Math.min(100, pipePct || 12)) + '%' }"></i></div>
        <p class="taskbar-meta">{{ project?.status || '—' }} · {{ progress.clips_done || 0 }}/{{ progress.clips_total || 0 }} 片</p>
      </div>
      <div class="panel">
        <ul class="flow-rail">
          <li v-for="s in flow" :key="s.id" :class="'is-' + s.state">{{ s.label }}</li>
        </ul>
        <router-view
          :novel-id="novelId"
          :project="project"
          :progress="progress"
          :busy="busy"
          :toast="tip"
          @plan="onPlan"
          @outline="onOutline"
          @densify="onDensify"
          @confirm="onConfirm"
          @goto="go"
          @cast-ref="onCastRef"
          @generate="onGenerate"
          @drain="onDrain"
          @export="onExport"
          @heal="onHeal"
          @full-repurify="onFullRepurify"
        />
      </div>
    </div>
  </div>
  `,
};

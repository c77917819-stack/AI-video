import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { api, waitJob } from "../api.js";
import {
  PAGES,
  FLOW,
  PIPE_TIPS,
  flowState,
  statusLabelOf,
  pageUnlocked,
  formatAgentLine,
} from "../pipeline.js";
import Modal from "../components/Modal.js";

const WIPE_PHRASE = "全部重新提纯";

export default {
  name: "VideoShell",
  components: { Modal },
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
    const showWipeVideo = ref(false);
    const wipePhrase = ref("");
    const wiping = ref(false);

    const project = computed(() => video.value?.project || null);
    const progress = computed(() => video.value?.progress || {});
    const page = computed(() => {
      const n = route.name || "";
      if (n === "video-episode") return "episode";
      if (String(n).startsWith("video-")) return String(n).slice(6);
      return "purify";
    });
    // 单集详情页不因 densifying 被踢回提纯
    const stayOnEpisode = computed(() => page.value === "episode");
    const flow = computed(() => flowState(page.value, project.value));
    const pipePct = computed(() => Number(progress.value.pipeline_pct) || 0);
    const run = computed(() => novel.value?.run || {});
    const statusLabel = computed(() => statusLabelOf(project.value?.status));
    const statusFlash = computed(() => project.value?.status === "awaiting_outline_review");
    function canGo(pageId) {
      return pageUnlocked(pageId, project.value, progress.value, {
        jobAlive: !!run.value.job_alive,
        busy: busy.value,
      });
    }
    const agentLine = computed(() => {
      // 仅任务真正在跑时展示；agent/skill 一律中文，不露英文 id
      if (!run.value.job_alive && !busy.value) return "";
      const r = run.value;
      const p = progress.value;
      const agent = r.agent || p.current_agent || "";
      const skill = r.skill || p.current_skill || "";
      if (!agent && !r.message) return "";
      return formatAgentLine({ agent, skill, message: r.message || "" });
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
    const wipeOk = computed(() => wipePhrase.value.trim() === WIPE_PHRASE);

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

    function go(name, ep) {
      const pageId = name === "episode" ? "episodes" : name;
      // B 工作台允许进单集详情看切片；其它误导 Tab 仍锁
      const allowEpDetail =
        name === "episode" &&
        (project.value?.status === "densifying" || project.value?.phase === "slice");
      if (!allowEpDetail && !canGo(pageId)) {
        tip(
          project.value?.status === "densifying"
            ? "分片分析进行中，请先等待或取消"
            : project.value?.status === "purifying"
              ? "分集规划进行中，请先等待或取消"
              : "当前阶段尚未解锁该页",
          "err"
        );
        return;
      }
      if (name === "episode" && ep) {
        router.push({ name: "video-episode", params: { id: novelId.value, ep: String(ep) } });
        return;
      }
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
    async function onConfirmOutline(p) {
      const accepted = p?.accepted !== false;
      tip(accepted ? "确认冻结大纲…" : "退回重写…");
      try {
        await api(`/api/novels/${novelId.value}/video/confirm-outline`, {
          method: "POST",
          body: JSON.stringify({ accepted, notes: p?.notes || "" }),
        });
        await refresh();
        tip(accepted ? "大纲已冻结 · 可勾选集分片" : "已退回 · 请改意见后重新分集规划", "ok");
        if (!accepted) {
          // 退回后可再跑分集规划
        }
      } catch (e) {
        tip(e.message || "大纲确认失败", "err");
      }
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
      const label = opts?.name ? `定妆重绘 · ${opts.name}` : "定妆生图";
      await runJob(label, `/api/novels/${novelId.value}/video/cast-ref`, {
        name: opts?.name || undefined,
        missing_only: opts?.force ? false : !!opts?.missing_only,
        force: !!opts?.force,
        wait: false,
        note: opts?.note || "",
      });
    }
    async function onCastMasterLock(opts) {
      const nm = opts?.name || "";
      const locked = !!opts?.locked;
      const label = locked ? `锁定母版 · ${nm}` : `解锁母版 · ${nm}`;
      await runJob(label, `/api/novels/${novelId.value}/video/cast-master-lock`, {
        name: nm,
        locked,
      });
    }
    async function onCastBodyLock(opts) {
      const nm = opts?.name || "";
      const label = opts?.redraw ? `解锁重绘 · ${nm}` : `体型/服装锁 · ${nm}`;
      await runJob(label, `/api/novels/${novelId.value}/video/cast-body-lock`, {
        name: nm,
        height_cm: opts?.height_cm || undefined,
        wardrobe_mode: opts?.wardrobe_mode || undefined,
        wardrobe: opts?.wardrobe || undefined,
        unlock: !!(opts?.unlock || opts?.redraw),
      });
      if (opts?.redraw) {
        await runJob(`定妆重绘 · ${nm}`, `/api/novels/${novelId.value}/video/cast-ref`, {
          name: nm,
          missing_only: false,
          force: true,
          wait: false,
          note: opts?.note || "",
        });
      }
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

    async function onCancelJob() {
      tip("正在取消…");
      try {
        await api(`/api/novels/${novelId.value}/job-control`, {
          method: "POST",
          body: JSON.stringify({ action: "stop" }),
        });
        // 等线程退出后 refresh 会 heal 假 purifying
        for (let i = 0; i < 40; i++) {
          await new Promise((r) => setTimeout(r, 250));
          await refresh().catch(() => {});
          if (!run.value.job_alive) break;
        }
        tip("已取消提纯 · 状态已回写", "ok");
      } catch (e) {
        tip(e.message || "取消失败", "err");
        await refresh().catch(() => {});
      }
    }

    function openWipeVideo() {
      wipePhrase.value = "";
      showWipeVideo.value = true;
      tip("请确认清空视频素材（小说正文保留）");
    }

    async function confirmWipeVideo() {
      if (!wipeOk.value || wiping.value) return;
      wiping.value = true;
      showWipeVideo.value = false;
      tip("正在清空视频素材…");
      try {
        // 停任务后 full-repurify：清视频产物，回首次提纯页（不删书）
        await api(`/api/novels/${novelId.value}/job-control`, {
          method: "POST",
          body: JSON.stringify({ action: "stop" }),
        }).catch(() => {});
        const data = await api(`/api/novels/${novelId.value}/video/full-repurify`, {
          method: "POST",
          body: JSON.stringify({
            confirm: WIPE_PHRASE,
            keep_library: false,
            run_director: false,
          }),
        });
        await refresh();
        go("purify");
        tip(`视频素材已清空 · ${((data?.deleted || []).length || 0)} 项 · 回到提纯`, "ok");
      } catch (e) {
        tip(e.message || "清空视频失败", "err");
        await refresh().catch(() => {});
      } finally {
        wiping.value = false;
      }
    }

    async function onFullRepurify(p) {
      // 阶段 A 不依赖解析集；勾选「立刻跑」即开导演
      const runDir = !!p?.run_director;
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
        await refresh();
        go("purify");
        const nDel = (data?.deleted || []).length;
        const alive = !!(data?.job_alive || run.value.job_alive);
        if (runDir && alive) {
          tip(`已清空 ${nDel} 项 · 分集规划进行中…`, "ok");
          await waitJob(novelId.value);
          await refresh();
          const st = project.value?.status || "";
          tip(
            st === "awaiting_outline_review"
              ? "分集规划完成 · 请确认大纲"
              : st === "purifying"
                ? "分集规划未完成 · 可取消或全部重新提纯"
                : `已回写状态：${st || "就绪"}`,
            "ok"
          );
        } else {
          tip(
            runDir
              ? `已清空 ${nDel} 项 · 分集规划未拉起，请再点「分集规划」`
              : `已清空 ${nDel} 项 · 请确认参数后点「分集规划」`,
            "ok"
          );
        }
      } catch (e) {
        tip(e.message || "全部重新提纯失败", "err");
        await refresh().catch(() => {});
      } finally {
        setBusy(false);
        await refresh().catch(() => {});
      }
    }

    watch(novelId, () => refresh().catch((e) => tip(e.message, "err")));
    watch([page, project, () => run.value.job_alive, busy], () => {
      if (stayOnEpisode.value) return;
      // 分片/规划进行中若停在误导 Tab，拉回提纯
      const pg = page.value;
      if (pg && pg !== "purify" && !canGo(pg)) {
        router.replace({ name: "video-purify", params: { id: novelId.value } });
      }
    });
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
      PIPE_TIPS,
      canGo,
      statusFlash,
      WIPE_PHRASE,
      novelId,
      project,
      progress,
      busy,
      page,
      flow,
      pipePct,
      agentLine,
      statusLabel,
      taskShow,
      run,
      tip,
      go,
      onPlan,
      onOutline,
      onDensify,
      onConfirmOutline,
      onConfirm,
      onCastRef,
      onCastMasterLock,
      onCastBodyLock,
      onGenerate,
      onDrain,
      onExport,
      onHeal,
      onCancelJob,
      onFullRepurify,
      openWipeVideo,
      confirmWipeVideo,
      showWipeVideo,
      wipePhrase,
      wipeOk,
      wiping,
      jobAlive: computed(() => !!run.value.job_alive),
      deskHref: computed(() => `/#/book/${novelId.value}`),
      title: computed(() => novel.value?.meta?.title || novelId.value || "未选书"),
      metaLine: computed(() => {
        const r = project.value?.render || {};
        const n = project.value?.episode_count_target || project.value?.episode_count || "—";
        const clips = progress.value.clips_total || 0;
        const styleShow =
          r.style_label ||
          project.value?.style_locked ||
          r.style ||
          "风格";
        return `${r.aspect || "16:9"} · ${styleShow} · ${n}集 · ${clips}片 · ${statusLabel.value}`;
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
      <p class="side-status">
        <span v-if="statusFlash" class="status-tag status-tag-flash">{{ statusLabel }}</span>
        <span v-else>{{ statusLabel }}</span>
      </p>
      <ol class="pipe-steps">
        <li
          v-for="s in (progress.pipeline_steps || [])"
          :key="s.id"
          class="pipe-step"
          :class="'is-' + (s.state || 'todo')"
          :title="PIPE_TIPS[s.id] || s.tip || s.label"
        >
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
          <button
            v-for="p in PAGES"
            :key="p.id"
            type="button"
            :class="{ 'is-on': page === p.id || (p.id === 'episodes' && page === 'episode'), 'is-locked': !canGo(p.id) }"
            :disabled="!canGo(p.id)"
            :title="!canGo(p.id) ? (project?.status === 'densifying' ? '分片分析进行中' : project?.status === 'purifying' ? '分集规划进行中' : '尚未解锁') : p.label"
            @click="go(p.id)"
          >{{ p.label }}</button>
        </nav>
        <div class="top-actions">
          <button type="button" class="danger top-del" :disabled="wiping" @click="openWipeVideo">删除</button>
        </div>
      </header>
      <div class="taskbar" :class="{ hidden: !taskShow }">
        <div class="taskbar-h">
          <span>{{ run.message || agentLine || '视频任务' }}</span>
          <span>{{ Math.round(pipePct) || 0 }}%</span>
        </div>
        <div class="bar"><i :style="{ width: Math.max(4, Math.min(100, pipePct || 12)) + '%' }"></i></div>
        <p class="taskbar-meta">{{ statusLabel }} · {{ progress.clips_done || 0 }}/{{ progress.clips_total || 0 }} 片</p>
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
          :job-alive="jobAlive"
          :toast="tip"
          @plan="onPlan"
          @outline="onOutline"
          @densify="onDensify"
          @confirm="onConfirm"
          @goto="go"
          @cast-ref="onCastRef"
          @cast-master-lock="onCastMasterLock"
          @cast-body-lock="onCastBodyLock"
          @generate="onGenerate"
          @drain="onDrain"
          @export="onExport"
          @heal="onHeal"
          @cancel-job="onCancelJob"
          @full-repurify="onFullRepurify"
          @confirm-outline="onConfirmOutline"
        />
      </div>
    </div>

    <Modal :open="showWipeVideo" title="删除视频素材 · 二次确认" @close="showWipeVideo = false">
      <p class="wipe-warn">将清空本书视频工作室产物，回到首次提纯页。小说正文保留。</p>
      <ul class="wipe-scope">
        <li><strong>规划</strong> — 分集计划、大纲、审注</li>
        <li><strong>分镜 / 成片</strong> — clips、episode.mp4、封面</li>
        <li><strong>任务</strong> — 生产队列</li>
        <li><strong>定妆与素材库</strong> — locks 与库选态</li>
      </ul>
      <label class="field">请输入确认语「{{ WIPE_PHRASE }}」
        <input v-model="wipePhrase" type="text" autocomplete="off" :placeholder="WIPE_PHRASE" />
      </label>
      <template #footer>
        <div class="modal-actions">
          <div class="modal-actions-secondary"></div>
          <div class="modal-actions-primary">
            <button class="ghost" type="button" @click="showWipeVideo = false">取消</button>
            <button class="danger" type="button" :disabled="!wipeOk || wiping" @click="confirmWipeVideo">确认删除视频</button>
          </div>
        </div>
      </template>
    </Modal>
  </div>
  `,
};

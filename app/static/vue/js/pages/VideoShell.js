import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { api, waitJob } from "../api.js?v=20261203-genvideo";
import {
  PAGES,
  FLOW,
  PIPE_TIPS,
  flowState,
  statusLabelOf,
  pageUnlocked,
  formatAgentLine,
} from "../pipeline.js?v=20261203-genvideo";
import Modal from "../components/Modal.js?v=20261203-genvideo";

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
    const tipText = ref("");
    const tipKind = ref("");
    let tipTimer = null;
    const SIDE_KEY = "video-studio-side-collapsed";
    const sideCollapsed = ref(
      (() => {
        try {
          return localStorage.getItem(SIDE_KEY) === "1";
        } catch {
          return false;
        }
      })()
    );
    function toggleSide() {
      sideCollapsed.value = !sideCollapsed.value;
      try {
        localStorage.setItem(SIDE_KEY, sideCollapsed.value ? "1" : "0");
      } catch {
        /* ignore */
      }
    }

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
    const run = computed(() => novel.value?.run || {});
    // novel.run.job_alive 与 /video 顶层 job_alive 任一为真都算在跑
    const jobAlive = computed(
      () => !!(run.value.job_alive || video.value?.job_alive)
    );
    // 直播进度：A 提纯优先 purify_progress / run.progress，避免 new 假卡 ~8%
    const pipePct = computed(() => {
      const st = String(project.value?.status || "");
      const pp =
        progress.value?.purify_progress ||
        project.value?.purify_progress ||
        null;
      const livePp = Number(pp?.pct);
      if (
        (st === "purifying" || String(pp?.status || "") === "running") &&
        Number.isFinite(livePp) &&
        livePp > 0
      ) {
        return Math.min(18, livePp);
      }
      const runP = Number(run.value?.progress);
      if (
        (st === "purifying" || jobAlive.value) &&
        Number.isFinite(runP) &&
        runP > 0 &&
        runP <= 30
      ) {
        return Math.max(Number(progress.value.pipeline_pct) || 0, runP);
      }
      const raw = Number(progress.value.pipeline_pct);
      if (st === "new" || project.value?.wiped) return Number.isFinite(raw) ? raw : 0;
      return Number.isFinite(raw) ? raw : 0;
    });
    const statusLabel = computed(() => statusLabelOf(project.value?.status));
    const statusFlash = computed(() => project.value?.status === "awaiting_outline_review");
    function canGo(pageId) {
      return pageUnlocked(pageId, project.value, progress.value, {
        jobAlive: !!jobAlive.value,
        busy: busy.value,
      });
    }
    const agentLine = computed(() => {
      // 清空视频时不并排展示「成片中 / agent」
      if (wiping.value) return "";
      // 仅任务真正在跑时展示；agent/skill 一律中文，不露英文 id
      if (!jobAlive.value && !busy.value) return "";
      const r = run.value;
      const p = progress.value;
      const agent = r.agent || p.current_agent || "";
      const skill = r.skill || p.current_skill || "";
      if (!agent && !r.message) return "";
      return formatAgentLine({ agent, skill, message: r.message || "" });
    });
    const taskShow = computed(() => {
      // 删除/清空进行中：只留 toast，不并排 LTX 任务条
      if (wiping.value) return false;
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
      tipText.value = String(t || "");
      tipKind.value = k || "";
      props.toast?.(t, k);
      // 视频页隐藏书桌顶栏 #status，壳内自显 toast
      if (tipTimer) clearTimeout(tipTimer);
      tipTimer = setTimeout(() => {
        tipText.value = "";
        tipKind.value = "";
      }, 3200);
    }
    function setBusy(on) {
      busy.value = !!on;
      emit("busy", !!on);
    }

    async function refresh() {
      if (!novelId.value) return;
      // shell 瘦身 payload；集详情附带 ?ep= 懒加载该集较完整 clips
      const epQ =
        page.value === "episode" && route.params.ep
          ? `&ep=${encodeURIComponent(String(route.params.ep))}`
          : "";
      const videoUrl = `/api/novels/${novelId.value}/video?view=shell${epQ}`;
      const [n, v] = await Promise.all([
        api(`/api/novels/${novelId.value}`),
        api(videoUrl),
      ]);
      novel.value = n;
      video.value = v;
      if (!v?.exists) {
        await api(`/api/novels/${novelId.value}/video/open`, { method: "POST", body: "{}" });
        video.value = await api(`/api/novels/${novelId.value}/video?view=shell${epQ}`);
      }
      emit("title", n?.meta?.title || "视频工作室");
    }

    function go(name, ep) {
      const pageId = name === "episode" ? "episodes" : name;
      // 单集详情：仅 clip_count>0 可进；片 0 由列表 toast「尚无切片」拦截
      const allowEpDetail = name === "episode" && !!ep;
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
      const body = {
        parse_episodes: p.parse_episodes,
        note: p.note || "",
      };
      if (p.clip_sec != null && p.clip_sec !== "") {
        const sec = Math.max(1, Math.min(12, Math.round(Number(p.clip_sec) || 10)));
        body.clip_sec = sec;
      }
      await runJob("分片分析", `/api/novels/${novelId.value}/video/densify`, body);
    }
    async function onSaveClip(p) {
      const thenSb = !!p?._thenStoryboard;
      tip(thenSb ? "保存并生成分镜…" : "保存片…");
      // 重新生成：立刻 busy，避免保存→入队之间按钮仍可点、预览仍播旧成片
      if (thenSb) setBusy(true);
      try {
        const body = {
          ep: p.ep,
          clip_id: p.clip_id,
          visual: p.visual,
          dialogue: p.dialogue,
          note: p.note || "",
          target_sec: p.target_sec,
          flux_prompt: p.flux_prompt,
          cast: Array.isArray(p.cast) ? p.cast : undefined,
          location: p.location != null ? p.location : undefined,
        };
        // 始终下发用户口型选择（含 skip）；勿因假值漏传导致后端保留旧 skip
        if (p.lip_plan != null && String(p.lip_plan).trim() !== "") {
          body.lip_plan = String(p.lip_plan).trim();
        }
        if (p.locked === false || p.unlock) body.locked = false;
        if (p.locked === true) body.locked = true;
        await api(`/api/novels/${novelId.value}/video/screenplay/clip`, {
          method: "POST",
          body: JSON.stringify(body),
        });
        await refresh();
        if (thenSb) {
          // 仅有剧本片时先 sync 出生产 clips，再入队分镜
          let hasProd = !!p.hasProd;
          if (!hasProd) {
            tip("同步集列表…");
            try {
              await api(`/api/novels/${novelId.value}/video/sync-episodes`, {
                method: "POST",
                body: JSON.stringify({ force: false }),
              });
              await refresh();
              const ep = (project.value?.episodes || []).find((e) => Number(e.index) === Number(p.ep));
              hasProd = !!(ep?.clips || []).some((c) => String(c.id) === String(p.clip_id));
            } catch (syncErr) {
              tip(syncErr.message || "同步集列表失败", "err");
              return;
            }
          }
          if (hasProd) {
            await runJob("生成分镜图(Flux)", `/api/novels/${novelId.value}/video/retry`, {
              ep: p.ep,
              clip_id: p.clip_id,
              from_step: "storyboard",
              note: p.note || "集详情 Flux 分镜",
            });
          } else {
            tip("尚无生产切片 · 请先确认设定或同步集列表", "err");
          }
        } else {
          tip("已保存本镜编辑", "ok");
        }
      } catch (e) {
        tip(e.message || "保存失败", "err");
      } finally {
        if (thenSb) {
          setBusy(false);
          await refresh().catch(() => {});
        }
      }
    }
    async function onLockFrame(p) {
      tip("锁定首帧…");
      try {
        await api(`/api/novels/${novelId.value}/video/screenplay/clip`, {
          method: "POST",
          body: JSON.stringify({
            ep: p.ep,
            clip_id: p.clip_id,
            visual: p.visual,
            dialogue: p.dialogue,
            note: p.note || "",
            target_sec: p.target_sec,
            flux_prompt: p.flux_prompt,
            cast: Array.isArray(p.cast) ? p.cast : undefined,
            location: p.location != null ? p.location : undefined,
            lip_plan: p.lip_plan || undefined,
            locked: true,
          }),
        });
        await refresh();
        tip("已锁定首帧", "ok");
      } catch (e) {
        tip(e.message || "锁定失败", "err");
      }
    }
    async function onRetryClip(p) {
      const step = String(p.step || "storyboard").trim() || "storyboard";
      const clipId = String(p.clip_id || "").trim();
      const isShotVideo = step === "tts" || step === "render";
      const label = isShotVideo
        ? `生成视频 · ${clipId || "本镜"}`
        : `重试 · ${step}`;
      // 本镜生成视频：先落盘编辑（含 lip_plan / 台词），再入队 TTS→成片
      if (p.persist) {
        tip(`保存并${isShotVideo ? "生成视频" : "重试"}…`);
        try {
          const body = {
            ep: p.ep,
            clip_id: p.clip_id,
            visual: p.visual,
            dialogue: p.dialogue,
            note: p.note || "",
            target_sec: p.target_sec,
            flux_prompt: p.flux_prompt,
            cast: Array.isArray(p.cast) ? p.cast : undefined,
            location: p.location != null ? p.location : undefined,
          };
          if (p.lip_plan != null && String(p.lip_plan).trim() !== "") {
            body.lip_plan = String(p.lip_plan).trim();
          }
          await api(`/api/novels/${novelId.value}/video/screenplay/clip`, {
            method: "POST",
            body: JSON.stringify(body),
          });
          await refresh();
        } catch (e) {
          tip(e.message || "保存失败，已取消生成", "err");
          return;
        }
      }
      await runJob(label, `/api/novels/${novelId.value}/video/retry`, {
        ep: p.ep,
        clip_id: p.clip_id,
        from_step: step,
        note: p.note || (isShotVideo ? "本镜生成视频" : ""),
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
        tip(
          accepted
            ? "大纲已冻结 · 定妆/场景已自动开画 · 可勾选集分片"
            : "已退回 · 请改意见后重新分集规划",
          "ok"
        );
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
      const slot = opts?.slot || undefined;
      const slotTip = slot ? `·${slot}` : "";
      const label = opts?.name ? `定妆重绘 · ${opts.name}${slotTip}` : "定妆生图";
      await runJob(label, `/api/novels/${novelId.value}/video/cast-ref`, {
        name: opts?.name || undefined,
        missing_only: opts?.force ? false : !!opts?.missing_only,
        force: !!opts?.force,
        wait: false,
        note: opts?.note || "",
        slot: slot || undefined,
        rescan: !opts?.name && !!opts?.missing_only,
      });
    }
    async function onRefillVisuals() {
      tip("按全书剧本清单补齐定妆/场景…");
      await runJob(
        "全书补全缺失",
        `/api/novels/${novelId.value}/video/visual-checklist/refill`,
        {}
      );
      await refresh().catch(() => {});
    }
    async function onSceneBg(opts) {
      const nm = opts?.name || "";
      const label = nm ? `场景底图 · ${nm}` : "场景底图";
      await runJob(label, `/api/novels/${novelId.value}/video/library/redraw`, {
        kind: "bg",
        name: nm,
        path: opts?.path || "",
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
        const slot = opts?.slot || "face";
        await runJob(`定妆重绘 · ${nm}·${slot}`, `/api/novels/${novelId.value}/video/cast-ref`, {
          name: nm,
          missing_only: false,
          force: true,
          wait: false,
          note: opts?.note || "",
          slot,
        });
      }
    }
    async function onGenerate(ep, opts = {}) {
      const n = Number(ep) || 0;
      await runJob(`生成第${n}集`, `/api/novels/${novelId.value}/video/generate-episode`, {
        ep: n,
        episode: n,
        force: !!opts?.force,
        drain: true,
      });
    }
    /** 有切片的集全部入队（同 generate-episode），最后统一 drain。 */
    async function onGenerateAll(eps) {
      const fromArg = Array.isArray(eps)
        ? eps.map((n) => Number(n) || 0).filter((n) => n > 0)
        : [];
      const list =
        fromArg.length > 0
          ? fromArg
          : (project.value?.episodes || [])
              .filter((e) => (e.clips || []).length > 0)
              .map((e) => Number(e.index) || 0)
              .filter((n) => n > 0);
      if (!list.length) {
        tip("没有可生成的集（需有切片）", "err");
        return;
      }
      setBusy(true);
      tip(`全部生成：${list.length} 集入队…`);
      try {
        for (let i = 0; i < list.length; i++) {
          const n = list[i];
          tip(`全部生成：入队第${n}集（${i + 1}/${list.length}）…`);
          await api(`/api/novels/${novelId.value}/video/generate-episode`, {
            method: "POST",
            body: JSON.stringify({ ep: n, episode: n, force: false, drain: false }),
          });
        }
        tip("全部生成·跑队列…");
        const data = await api(`/api/novels/${novelId.value}/video/queue`, {
          method: "POST",
          body: JSON.stringify({ drain: true, max_steps: 1 }),
        });
        if (data?.run || data?.job_alive !== undefined) await waitJob(novelId.value);
        await refresh();
        tip(`全部生成完成：${list.length} 集`, "ok");
      } catch (e) {
        tip(e.message || "全部生成失败", "err");
      } finally {
        setBusy(false);
        await refresh().catch(() => {});
      }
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
      // 立刻清本地假进度，避免 toast「正在清空」与 LTX 任务条并存
      if (run.value) {
        run.value = {
          ...run.value,
          job_alive: false,
          status: "idle",
          step: "idle",
          message: "",
          agent: "",
          skill: "",
          progress: 0,
        };
      }
      tip("正在清空视频素材…");
      try {
        // stop 已 force-detach；full-repurify 再清盘并回到首次提纯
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
      wiping.value = true;
      setBusy(true);
      if (run.value) {
        run.value = {
          ...run.value,
          job_alive: false,
          status: "idle",
          step: "idle",
          message: "",
          agent: "",
          skill: "",
          progress: 0,
        };
      }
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
        // 清空结束：放开 taskbar/轮询，让 A·分集规划直播 %
        wiping.value = false;
        // 立刻点亮 A·分集规划（服务端 arm_outline_purify 后 refresh 应已是 purifying）
        if (runDir && (alive || project.value?.status === "purifying")) {
          if (run.value) {
            run.value = {
              ...run.value,
              job_alive: true,
              status: "running",
              step: "outline",
              message: run.value.message || "A·分集规划启动…",
              progress: Number(run.value.progress) || 2,
              agent: run.value.agent || "video_director",
              skill: run.value.skill || "video_director.md",
            };
          }
          tip(`已清空 ${nDel} 项 · A·分集规划进行中…`, "ok");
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
        wiping.value = false;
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
        // 集详情 / 任务在跑：勤刷新，预览进度条才能更新
        if (taskShow.value || busy.value || jobAlive.value || stayOnEpisode.value) {
          refresh().catch(() => {});
        }
      }, 2000);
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
      tipText,
      tipKind,
      sideCollapsed,
      toggleSide,
      go,
      onPlan,
      onOutline,
      onDensify,
      onSaveClip,
      onLockFrame,
      onRetryClip,
      onConfirmOutline,
      onConfirm,
      onCastRef,
      onRefillVisuals,
      onSceneBg,
      onCastMasterLock,
      onCastBodyLock,
      onGenerate,
      onGenerateAll,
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
      jobAlive,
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
  <div class="studio" :class="{ 'side-collapsed': sideCollapsed }">
    <aside class="side" :aria-expanded="sideCollapsed ? 'false' : 'true'">
      <div class="side-head">
        <a class="back" :href="deskHref" :title="sideCollapsed ? '回书桌' : undefined">{{ sideCollapsed ? '←' : '← 回书桌' }}</a>
        <button
          type="button"
          class="ghost side-toggle"
          :title="sideCollapsed ? '展开步骤栏' : '收起步骤栏'"
          :aria-label="sideCollapsed ? '展开步骤栏' : '收起步骤栏'"
          @click="toggleSide"
        >{{ sideCollapsed ? '»' : '«' }}</button>
      </div>
      <div class="side-brand" v-show="!sideCollapsed">
        <p class="brand-name">妙笔生影</p>
        <p class="brand-sub">视频工作室</p>
      </div>
      <p class="book-title" v-show="!sideCollapsed">{{ title }}</p>
      <p class="book-meta" v-show="!sideCollapsed">{{ metaLine }}</p>
      <div class="side-label side-label-row">
        <span v-show="!sideCollapsed">进度</span>
        <span v-show="sideCollapsed" class="side-pct-mini" :title="statusLabel + ' · ' + Math.round(pipePct) + '%'">{{ Math.round(pipePct) || 0 }}%</span>
      </div>
      <div class="pipe-pct" v-show="!sideCollapsed">
        <div class="track"><i :style="{ width: Math.max(0, Math.min(100, pipePct)) + '%' }"></i></div>
        <span>{{ Math.round(pipePct) || 0 }}%</span>
      </div>
      <p class="side-status" v-show="!sideCollapsed">
        <span v-if="statusFlash" class="status-tag status-tag-flash">{{ statusLabel }}</span>
        <span v-else>{{ statusLabel }}</span>
      </p>
      <ol class="pipe-steps">
        <li
          v-for="s in (progress.pipeline_steps || [])"
          :key="s.id"
          class="pipe-step"
          :class="'is-' + (s.state || 'todo')"
          :title="(PIPE_TIPS[s.id] || s.tip || s.label) + (sideCollapsed ? ' · ' + s.label : '')"
        >
          <span class="pipe-mark">{{ s.state === 'done' ? '✓' : s.state === 'current' ? '●' : '○' }}</span>
          <span class="pipe-step-label">{{ s.label }}</span>
        </li>
      </ol>
      <p v-if="agentLine && taskShow && !sideCollapsed" class="agent-chip">{{ agentLine }}</p>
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
            :title="!canGo(p.id) ? (project?.status === 'purifying' ? '分集规划进行中' : '尚未解锁') : p.label"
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
        <div class="bar"><i :style="{ width: Math.max(0, Math.min(100, pipePct)) + '%' }"></i></div>
        <p class="taskbar-meta">{{ statusLabel }} · {{ progress.clips_done || 0 }}/{{ progress.clips_total || 0 }} 片</p>
      </div>
      <div class="panel">
        <p v-if="tipText" class="toast studio-toast" :class="tipKind" role="status">{{ tipText }}</p>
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
          @refill-visuals="onRefillVisuals"
          @scene-bg="onSceneBg"
          @cast-master-lock="onCastMasterLock"
          @cast-body-lock="onCastBodyLock"
          @generate="onGenerate"
          @generate-all="onGenerateAll"
          @drain="onDrain"
          @export="onExport"
          @heal="onHeal"
          @cancel-job="onCancelJob"
          @full-repurify="onFullRepurify"
          @confirm-outline="onConfirmOutline"
          @save-clip="onSaveClip"
          @lock-frame="onLockFrame"
          @retry-clip="onRetryClip"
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

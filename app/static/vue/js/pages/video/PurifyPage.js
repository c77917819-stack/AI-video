import { computed, ref, watch } from "vue";
import Modal from "../../components/Modal.js";
import { defaultParseEps } from "../../pipeline.js";

const CONFIRM_PHRASE = "全部重新提纯";

export default {
  name: "PurifyPage",
  components: { Modal },
  props: {
    novelId: { type: String, required: true },
    project: { type: Object, default: null },
    progress: { type: Object, default: () => ({}) },
    busy: { type: Boolean, default: false },
    toast: { type: Function, default: null },
  },
  emits: ["plan", "outline", "densify", "confirm", "goto", "full-repurify"],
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
    const portrait = ref(proj.value.render?.portrait_mode || "basic");
    const aspect = ref(proj.value.render?.aspect || "16:9");
    const resolution = ref(proj.value.render?.resolution || "720p");
    const style = ref(proj.value.render?.style || "live");
    const videoKind = ref(proj.value.render?.video_kind || "short_drama");

    const showParse = ref(false);
    const showConfirm = ref(false);
    const showOutline = ref(false);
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
        // 弹框打开时勿用服务端值覆盖用户正在改的字段
        if (!showPlanRun.value && !showWipe.value) {
          epN.value = Number(p.episode_count_target || p.episode_plan?.episode_count || p.episode_count || epN.value) || 1;
          const sec = Number(p.episode_sec || p.episode_plan?.episode_sec || p.duration?.episode_sec || 120) || 120;
          epMin.value = Math.max(1, Math.min(10, Math.round(sec / 60) || 2));
          aspect.value = p.render?.aspect || aspect.value;
          style.value = p.render?.style || style.value;
          resolution.value = p.render?.resolution || resolution.value;
          videoKind.value = p.render?.video_kind || videoKind.value;
          portrait.value = p.render?.portrait_mode || portrait.value;
        }
        parseEps.value = defaultParseEps(p, epN.value);
      }
    );

    const st = computed(() => proj.value.status || "");
    const confirmed = computed(() =>
      !!(
        proj.value.duration?.confirmed ||
        proj.value.render?.confirmed ||
        ["crew", "ready", "queued", "running_queue", "generating", "done"].includes(st.value)
      )
    );
    const episodes = computed(() => (proj.value.screenplay || proj.value.episode_outline || {}).episodes || []);
    const outlineReview = computed(() => proj.value.reviews?.outline || proj.value.reviews?.script || {});
    const totalMin = computed(() => (Number(epN.value) || 1) * (Number(epMin.value) || 2));
    const parseLabel = computed(() =>
      parseEps.value.length ? `已选 ${parseEps.value.length} 集` : "未选解析集"
    );
    const wipeOk = computed(() => wipePhrase.value.trim() === CONFIRM_PHRASE);

    function payloadBase() {
      return {
        episode_count: Number(epN.value) || 1,
        episode_min: Number(epMin.value) || 2,
        note: note.value || "",
        parse_episodes: [...parseEps.value].sort((a, b) => a - b),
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
      showPlanRun.value = true;
      tip(props.busy ? "任务进行中也可改参数；确认后将重新开跑" : "请确认集数、分钟、画幅与风格");
    }

    function savePlanFromModal() {
      showPlanRun.value = false;
      tip("正在保存规划…");
      emit("plan", payloadBase());
    }

    function confirmPlanRun() {
      showPlanRun.value = false;
      tip(props.busy ? "将按新参数重新开跑分集规划…" : "开始分集规划…");
      emit("outline", payloadBase());
    }

    function runWipe() {
      if (!wipeOk.value) return;
      const body = {
        confirm: CONFIRM_PHRASE,
        keep_library: false,
        run_director: !!wipeRunDirector.value,
        ...payloadBase(),
      };
      if (wipeRunDirector.value && !parseEps.value.length) {
        body.run_director = false;
      }
      showWipe.value = false;
      emit("full-repurify", body);
    }

    return {
      CONFIRM_PHRASE,
      epN,
      epMin,
      note,
      parseEps,
      portrait,
      aspect,
      resolution,
      style,
      videoKind,
      st,
      confirmed,
      episodes,
      outlineReview,
      totalMin,
      parseLabel,
      showParse,
      showConfirm,
      showOutline,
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
      runWipe,
      runDensify: () => {
        if (!parseEps.value.length) {
          showParse.value = true;
          return;
        }
        showParse.value = false;
        emit("densify", payloadBase());
      },
      openConfirm: () => {
        showConfirm.value = true;
      },
      runConfirm: () => {
        showConfirm.value = false;
        emit("confirm", payloadBase());
      },
      goCast: () => emit("goto", "cast"),
    };
  },
  template: `
  <div class="page-purify">
    <div class="wipe-banner">
      <div class="wipe-banner-text">
        <strong>全部重新提纯</strong>
        <p>清空规划、分镜/成片、任务、定妆与素材库后从头再来。小说正文保留。</p>
      </div>
      <button type="button" class="danger wipe-banner-btn" @click="openWipe">全部重新提纯</button>
    </div>

    <h2 class="page-h">提纯</h2>
    <p class="page-lead">A 分集规划 → B 勾选集分片 → 确认设定进定妆。集数/风格在弹框确认后再跑。</p>

    <section class="block">
      <h3>A · 分集规划</h3>
      <p class="muted-line">当前 {{ epN }} 集 × {{ epMin }} 分钟 = 总 {{ totalMin }} 分钟 · {{ aspect }} · {{ style }} · 状态 <strong>{{ st || "—" }}</strong> · {{ parseLabel }}</p>
      <label class="field">意见（可选）
        <textarea rows="2" v-model="note" placeholder="节奏 / 强调 / 人物侧重…（勿填内部备注）"></textarea>
      </label>
      <div class="row">
        <button class="primary" type="button" @click="openPlanRun">分集规划…</button>
        <button class="ghost" type="button" @click="showOutline = true" :disabled="!episodes.length">查看大纲</button>
      </div>
      <p v-if="outlineReview.notes" class="muted-line">审注：{{ outlineReview.notes }}</p>
    </section>

    <section class="block">
      <h3>B · 分片 · 确认</h3>
      <p>勾选解析集、确认画幅风格均在弹框内完成，避免本页堆满。</p>
      <div class="row">
        <button class="ghost" type="button" @click="showParse = true">选择解析集…</button>
        <button class="primary" :disabled="busy" @click="runDensify">分片分析</button>
        <button class="primary" :disabled="busy" @click="openConfirm">{{ confirmed ? "再次确认…" : "确定进入下一步…" }}</button>
        <button v-if="confirmed" class="ghost" @click="goCast">去定妆 →</button>
      </div>
    </section>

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
            <option value="live">真人</option>
            <option value="anime">二次元</option>
            <option value="anime_90s">90s二次元</option>
            <option value="3d">3D</option>
            <option value="comic">漫画</option>
            <option value="ink">水墨</option>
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
            <option value="live">真人</option>
            <option value="anime">二次元</option>
            <option value="anime_90s">90s二次元</option>
            <option value="3d">3D</option>
            <option value="comic">漫画</option>
            <option value="ink">水墨</option>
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
      <p class="muted-line">勾选要做分片分析的集。列表可滚动；已选 {{ parseEps.length }} 集。</p>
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
            <option value="live">真人</option>
            <option value="anime">二次元</option>
            <option value="anime_90s">90s二次元</option>
            <option value="3d">3D</option>
            <option value="comic">漫画</option>
            <option value="ink">水墨</option>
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
  </div>
  `,
};

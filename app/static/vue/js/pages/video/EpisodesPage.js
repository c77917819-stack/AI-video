import { computed } from "vue";
import { epStatusZh } from "../../pipeline.js?v=20261203-genvideo";

export default {
  name: "EpisodesPage",
  props: {
    novelId: { type: String, required: true },
    project: { type: Object, default: null },
    busy: { type: Boolean, default: false },
    toast: { type: Function, default: null },
  },
  emits: ["generate", "generate-all", "drain", "goto", "heal"],
  setup(props, { emit }) {
    const planned = computed(() => {
      const n = Number(
        props.project?.episode_count_target ||
          props.project?.episode_count ||
          props.project?.episode_plan?.episode_count ||
          0
      );
      return Math.max(0, n || 0);
    });

    const thin = computed(() => {
      const prod = props.project?.episodes || [];
      const e1 = prod.find((e) => Number(e.index) === 1) || prod[0];
      if (!e1) return false;
      const n = (e1.clips || []).length;
      const sp = (props.project?.screenplay?.episodes || []).find(
        (e) => Number(e.index) === Number(e1.index)
      );
      const scenes = (sp?.scenes || []).length;
      return scenes > 1 && n > 0 && n < scenes;
    });

    /** 合并生产集 + 剧本/大纲；planned/片0 也可进详情 */
    const rows = computed(() => {
      const by = new Map();
      const outline =
        (props.project?.episode_outline || {}).episodes ||
        (props.project?.screenplay || {}).episodes ||
        [];
      const screen = (props.project?.screenplay || {}).episodes || [];
      const prod = props.project?.episodes || [];

      const ensure = (idx) => {
        const i = Number(idx) || 0;
        if (i < 1) return null;
        if (!by.has(i)) {
          by.set(i, {
            index: i,
            title: "",
            status: "planned",
            clip_count: 0,
            assemble: "",
            hasProd: false,
          });
        }
        return by.get(i);
      };

      for (const e of outline) {
        const row = ensure(e.index);
        if (!row) continue;
        row.title = e.title || row.title;
        if (!row.clip_count) {
          const n =
            Number(e.clip_count || 0) ||
            (e.scenes || []).reduce((a, s) => a + ((s.clips || []).length || 0), 0);
          row.clip_count = n;
        }
        if (row.clip_count > 0 && row.status === "planned") row.status = "script";
      }
      for (const e of screen) {
        const row = ensure(e.index);
        if (!row) continue;
        row.title = e.title || row.title;
        const n =
          Number(e.clip_count || 0) ||
          (e.scenes || []).reduce((a, s) => a + ((s.clips || []).length || 0), 0);
        if (n) row.clip_count = n;
        if (n > 0 && row.status === "planned") row.status = "script";
      }
      for (const e of prod) {
        const row = ensure(e.index);
        if (!row) continue;
        row.title = e.title || row.title;
        row.status = e.status || row.status;
        const prodN = (e.clips || []).length;
        // 生产片数为 0 时保留剧本/大纲已统计的 clip_count，避免误判「尚无切片」
        row.clip_count = Math.max(Number(row.clip_count || 0), prodN);
        row.assemble = e.assemble || "";
        row.hasProd = prodN > 0 || !!e.assemble;
      }

      const maxIdx = Math.max(
        planned.value,
        ...[...by.keys()],
        0
      );
      // 规划集数有但尚未写入大纲/生产时，仍列出可点进详情的占位行
      for (let i = 1; i <= maxIdx; i++) ensure(i);

      return [...by.values()]
        .sort((a, b) => a.index - b.index)
        .map((r) => ({
          ...r,
          statusZh: epStatusZh(r.status),
        }));
    });

    function openEp(ep) {
      const n = Number(ep?.index || ep) || 0;
      if (n < 1) return;
      const clips = Number(ep?.clip_count || 0);
      if (clips <= 0) {
        // VideoShell tip → 顶栏 #status；无 toast 时 console 兜底可见
        if (typeof props.toast === "function") props.toast("尚无切片", "err");
        else console.warn("尚无切片");
        return;
      }
      emit("goto", "episode", n);
    }

    const canGenerateAll = computed(() => rows.value.some((r) => r.hasProd));

    return {
      rows,
      planned,
      thin,
      canGenerateAll,
      openEp,
      gen: (ep, ev) => {
        ev?.stopPropagation?.();
        emit("generate", ep);
      },
      genAll: () => {
        const eps = rows.value.filter((r) => r.hasProd).map((r) => r.index);
        emit("generate-all", eps);
      },
      drain: () => emit("drain"),
      heal: () => emit("heal", 1),
    };
  },
  template: `
  <div>
    <h2 class="page-h">集列表</h2>
    <p class="page-lead">规划 {{ planned || rows.length }} 集 · 展示 {{ rows.length }}。有切片的整行可进详情；片 0 点按提示「尚无切片」。</p>
    <div class="row" style="margin-bottom:0.85rem">
      <button class="primary" :disabled="busy" @click="drain">继续跑队列</button>
      <button
        class="primary"
        type="button"
        :disabled="busy || !canGenerateAll"
        title="有切片的集全部入队（分镜→成片），与单集「一键生成」同源"
        @click="genAll"
      >全部生成</button>
      <button v-if="thin" class="ghost" :disabled="busy" @click="heal">修复：一场一片</button>
      <button class="ghost" @click="$emit('goto','cast')">← 定妆</button>
      <button class="ghost" @click="$emit('goto','export')">导出 →</button>
    </div>
    <div v-if="!rows.length" class="empty">尚无集。请先分集规划或确认设定。</div>
    <div class="ep-list" v-else>
      <div
        class="ep-row ep-row-link"
        v-for="ep in rows"
        :key="ep.index"
        :class="{ 'is-empty': !(ep.clip_count > 0) }"
        :role="ep.clip_count > 0 ? 'link' : 'button'"
        :tabindex="0"
        :title="ep.clip_count > 0 ? ('打开第 ' + ep.index + ' 集详情') : '尚无切片'"
        @click="openEp(ep)"
        @keydown.enter.prevent="openEp(ep)"
        @keydown.space.prevent="openEp(ep)"
      >
        <strong>第 {{ ep.index }} 集</strong>
        <div>
          <div>{{ ep.title || "—" }}</div>
          <div class="meta">状态 {{ ep.statusZh }} · 片 {{ ep.clip_count }} {{ ep.assemble ? "· 已合集" : "" }}</div>
        </div>
        <button
          class="ghost"
          type="button"
          :disabled="busy || !ep.hasProd"
          :title="ep.hasProd ? '一键生成本集' : '尚无生产切片'"
          @click="gen(ep.index, $event)"
        >一键生成</button>
      </div>
    </div>
  </div>
  `,
};

import { computed } from "vue";

export default {
  name: "EpisodesPage",
  props: {
    novelId: { type: String, required: true },
    project: { type: Object, default: null },
    busy: { type: Boolean, default: false },
  },
  emits: ["generate", "drain", "goto", "heal"],
  setup(props, { emit }) {
    const eps = computed(() => props.project?.episodes || []);
    const planned = computed(
      () =>
        Number(props.project?.episode_count_target || props.project?.episode_count || eps.value.length) ||
        eps.value.length
    );
    const thin = computed(() => {
      const e1 = eps.value.find((e) => Number(e.index) === 1) || eps.value[0];
      if (!e1) return false;
      const n = (e1.clips || []).length;
      const sp = (props.project?.screenplay?.episodes || []).find((e) => Number(e.index) === Number(e1.index));
      const scenes = (sp?.scenes || []).length;
      return scenes > 1 && n > 0 && n < scenes;
    });
    return {
      eps,
      planned,
      thin,
      gen: (ep) => emit("generate", ep),
      drain: () => emit("drain"),
      heal: () => emit("heal", 1),
    };
  },
  template: `
  <div>
    <h2 class="page-h">集列表</h2>
    <p class="page-lead">规划 {{ planned }} 集 · 展示 {{ eps.length }}。列表可滚动；点一键生成推进该集。</p>
    <div class="row" style="margin-bottom:0.85rem">
      <button class="primary" :disabled="busy" @click="drain">继续跑队列</button>
      <button v-if="thin" class="ghost" :disabled="busy" @click="heal">修复：一场一片</button>
      <button class="ghost" @click="$emit('goto','cast')">← 定妆</button>
      <button class="ghost" @click="$emit('goto','export')">导出 →</button>
    </div>
    <div v-if="!eps.length" class="empty">尚无集列表。请先确认设定。</div>
    <div class="ep-list" v-else>
      <div class="ep-row" v-for="ep in eps" :key="ep.index">
        <strong>第 {{ ep.index }} 集</strong>
        <div>
          <div>{{ ep.title || "—" }}</div>
          <div class="meta">状态 {{ ep.status || "—" }} · 片 {{ (ep.clips||[]).length }} {{ ep.assemble ? "· 已合集" : "" }}</div>
        </div>
        <button class="ghost" :disabled="busy" @click="gen(ep.index)">一键生成</button>
      </div>
    </div>
  </div>
  `,
};
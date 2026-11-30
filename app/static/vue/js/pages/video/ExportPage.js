import { computed } from "vue";
import { statusLabelOf } from "../../pipeline.js";

export default {
  name: "ExportPage",
  props: {
    novelId: { type: String, required: true },
    project: { type: Object, default: null },
    busy: { type: Boolean, default: false },
  },
  emits: ["export", "goto"],
  setup(props) {
    return {
      statusZh: computed(() => statusLabelOf(props.project?.status)),
    };
  },
  template: `
  <div>
    <h2 class="page-h">导出</h2>
    <p class="page-lead">打包成片、分镜与定妆参考为 zip。</p>
    <section class="block">
      <h3>当前状态</h3>
      <p>项目状态 <strong>{{ statusZh }}</strong> · 集数 {{ (project?.episodes||[]).length }}</p>
      <div class="row">
        <button class="primary" :disabled="busy" @click="$emit('export')">导出视频包</button>
        <a class="ghost" style="padding:0.55rem 0.95rem;border:1px solid var(--line);border-radius:10px;text-decoration:none;color:inherit"
           :href="'/api/novels/' + novelId + '/video/export.zip'" target="_blank" rel="noopener">直接下载 zip</a>
        <button class="ghost" @click="$emit('goto','episodes')">← 集列表</button>
      </div>
    </section>
  </div>
  `,
};

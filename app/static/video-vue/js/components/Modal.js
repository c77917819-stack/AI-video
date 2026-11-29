export default {
  name: "Modal",
  props: {
    open: { type: Boolean, default: false },
    title: { type: String, default: "" },
    wide: { type: Boolean, default: false },
  },
  emits: ["close"],
  template: `
  <teleport to="body">
    <div v-if="open" class="modal-root" @click.self="$emit('close')">
      <div class="modal-card" :class="{ wide }">
        <header class="modal-h">
          <h3>{{ title }}</h3>
          <button type="button" class="ghost modal-x" @click="$emit('close')" aria-label="关闭">×</button>
        </header>
        <div class="modal-body">
          <slot />
        </div>
        <footer v-if="$slots.footer" class="modal-f">
          <slot name="footer" />
        </footer>
      </div>
    </div>
  </teleport>
  `,
};

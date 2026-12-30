<script setup lang="ts">
import AppIcon from './AppIcon.vue'

defineProps<{
  open: boolean
  meta?: string
}>()

const emit = defineEmits<{
  (e: 'update:open', value: boolean): void
}>()
</script>

<template>
  <div class="disclosure" :class="{ 'is-open': open }">
    <button
      type="button"
      class="disclosure-head"
      :aria-expanded="open"
      @click="emit('update:open', !open)"
    >
      <span class="disclosure-caret"><AppIcon name="chevronRight" :size="14" /></span>
      <span class="disclosure-title"><slot name="title" /></span>
      <span v-if="meta || $slots.meta" class="disclosure-meta">
        <slot name="meta">{{ meta }}</slot>
      </span>
    </button>
    <div v-show="open" class="disclosure-body">
      <slot />
    </div>
  </div>
</template>

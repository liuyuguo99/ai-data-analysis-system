<script setup lang="ts">
defineProps<{
  title: string
  desc?: string
}>()
</script>

<template>
  <header class="page-header">
    <div class="page-header-main">
      <h1 class="page-title">
        <slot name="title">{{ title }}</slot>
        <slot name="title-extra" />
      </h1>
      <p v-if="desc || $slots.desc" class="page-desc">
        <slot name="desc">{{ desc }}</slot>
      </p>
    </div>
    <div v-if="$slots.actions" class="page-actions">
      <slot name="actions" />
    </div>
  </header>
</template>

<style scoped>
.page-header-main {
  min-width: 0;
}

.page-title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
</style>

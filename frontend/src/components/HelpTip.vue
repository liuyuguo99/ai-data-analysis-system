<script setup lang="ts">
import { computed } from 'vue'
import { TERM_HELP } from '../lib/glossary'

const props = defineProps<{
  term?: string
  text?: string
  label?: string
}>()

const help = computed(() => {
  if (props.term && TERM_HELP[props.term]) return TERM_HELP[props.term]
  return null
})

const title = computed(() => props.label || help.value?.title || '说明')
const desc = computed(() => props.text || help.value?.desc || '')
const aria = computed(() => `${title.value}：${desc.value}`)
</script>

<template>
  <el-tooltip
    placement="top"
    :show-after="120"
    :hide-after="60"
    popper-class="help-tooltip"
    :content="desc"
  >
    <span class="help-tip" tabindex="0" role="note" :aria-label="aria">?</span>
  </el-tooltip>
</template>

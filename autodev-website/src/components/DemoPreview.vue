<script setup lang="ts">
import { ref, watch, nextTick } from 'vue'
import UiIcon from './UiIcon.vue'
import { tabKeys } from './tabKeys'
const props = defineProps<{ open: boolean; initial?: number }>()
const emit = defineEmits<{ close: [] }>()
const dialog = ref<HTMLDialogElement>(), current = ref(0)
const chapters = [
  ['AI 自动开发引擎', '从任务总览出发，掌握每一项需求的执行状态。', '/images/hero-01.webp'],
  ['从需求到任务', '读取 TFS 需求，建立可验证的验收清单，准备隔离研发工作区。', '/images/hero-02.webp'],
  ['从代码到验证', '结合项目上下文研发代码，执行项目配置的测试与构建命令。', '/images/hero-03.webp'],
  ['从构建到交付', '按项目策略提交审核、构建产物，集中查看交付结果。', '/images/hero-04.webp']
]
watch(() => props.open, async open => { await nextTick(); if (open) { current.value = props.initial || 0; dialog.value?.showModal() } else dialog.value?.close() })
</script>
<template><dialog ref="dialog" class="preview-dialog" @cancel="emit('close')" @click="($event.target === dialog) && emit('close')"><div class="preview-content"><button class="close-button" aria-label="关闭产品演示" @click="emit('close')"><UiIcon name="close" /></button><div class="preview-stage" id="preview-panel" role="tabpanel" :aria-labelledby="`preview-tab-${current}`"><img :src="chapters[current]![2]" :alt="chapters[current]![0]" /><div><p class="eyebrow">PRODUCT TOUR · {{ String(current + 1).padStart(2, '0') }} / 04</p><h2>{{ chapters[current]![0] }}</h2></div></div><div class="preview-description"><p>{{ chapters[current]![1] }}</p><span>静态演示预览 · 视频准备中</span></div><div class="preview-chapters" role="tablist" aria-label="演示章节"><button v-for="(chapter, i) in chapters" :key="chapter[0]" role="tab" :id="`preview-tab-${i}`" aria-controls="preview-panel" :tabindex="current === i ? 0 : -1" @keydown="tabKeys($event, i, chapters.length, n => current = n)" :aria-selected="current === i" @click="current = i">0{{ i + 1 }} <span>{{ chapter[0] }}</span></button></div><RouterLink to="/product" class="text-link" @click="emit('close')">深入了解产品能力 <UiIcon name="arrow" :size="18" /></RouterLink></div></dialog></template>

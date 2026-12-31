<script setup lang="ts">
import { watch, nextTick } from 'vue'
import { useRoute } from 'vue-router'
import GlobalNav from './components/GlobalNav.vue'
import SiteFooter from './components/SiteFooter.vue'
const route = useRoute()
watch(() => route.path, async () => {
  await nextTick()
  document.querySelector<HTMLElement>('main')?.focus({ preventScroll: true })
})
</script>
<template><a class="skip-link" href="#main-content">跳转到主要内容</a><GlobalNav /><main id="main-content" tabindex="-1"><RouterView /></main><SiteFooter /></template>

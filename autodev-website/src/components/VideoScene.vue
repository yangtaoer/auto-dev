<script setup lang="ts">
import { ref, onMounted, onBeforeUnmount } from 'vue'
const props = defineProps<{ id: string; poster: string; video?: string; first?: boolean }>()
const section = ref<HTMLElement>(), film = ref<HTMLVideoElement>()
let observer: IntersectionObserver | undefined
onMounted(() => {
  observer = new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (entry.isIntersecting) section.value?.classList.add('is-visible')
      const video = film.value
      if (!video || !props.video) continue
      if (entry.isIntersecting && !matchMedia('(prefers-reduced-motion: reduce)').matches) {
        if (!video.src) video.src = props.video
        video.play().catch(() => {})
      } else video.pause()
    }
  }, { threshold: .16 })
  if (section.value) observer.observe(section.value)
})
onBeforeUnmount(() => observer?.disconnect())
</script>
<template><section :id="id" ref="section" class="video-scene" :class="{ 'is-visible': first }"><img class="scene-background" :src="poster" alt="" :loading="first ? 'eager' : 'lazy'" :fetchpriority="first ? 'high' : 'auto'" width="1672" height="941" /><video v-if="video" ref="film" class="scene-film" :poster="poster" muted loop playsinline preload="metadata" @loadeddata="film?.classList.add('ready')"></video><div class="scene-mask"></div><div class="scene-inner"><slot /></div></section></template>

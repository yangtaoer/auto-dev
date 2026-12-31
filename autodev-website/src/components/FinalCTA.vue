<script setup lang="ts">
import { consoleUrl } from '../config'
import UiIcon from './UiIcon.vue'
</script>
<template>
  <section class="final-cta"><img src="/images/final-cta.webp" alt="橙色晨光穿过深黑山脉" loading="lazy" width="1672" height="941" /><div class="final-shade"></div><div class="final-copy"><p class="eyebrow">LET’S BUILD<br />A BRIGHTER TOMORROW</p><h2>与 AI 一起，<br />创造更大的可能</h2><p class="body-copy">从一个想法开始，<br />构建属于你的下一个伟大产品。</p><a class="button" :href="consoleUrl">立即体验 <UiIcon name="arrow" :size="20" /></a></div></section>
</template>

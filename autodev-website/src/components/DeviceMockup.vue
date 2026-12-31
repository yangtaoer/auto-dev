<script setup lang="ts">
withDefaults(defineProps<{ priority?: boolean }>(), { priority: false })
</script>
<template><figure class="device"><img src="/images/laptop.webp" alt="AutoDev 真实任务总览界面：任务统计、正在运行任务、最近任务；展示数据为示例" :loading="priority ? 'eager' : 'lazy'" :fetchpriority="priority ? 'high' : 'auto'" width="1536" height="1024" /><figcaption class="sr-only">基于实际 AutoDev 控制台生成的产品设备展示，使用演示数据。</figcaption></figure></template>

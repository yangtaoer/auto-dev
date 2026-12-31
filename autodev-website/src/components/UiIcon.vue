<script setup lang="ts">
withDefaults(defineProps<{ name: string; size?: number }>(), { size: 24 })
const paths: Record<string, string> = {
  arrow: 'M4 12h15m-6-6 6 6-6 6',
  play: 'm9 5 11 7-11 7V5Z',
  task: 'M8 3H5v18h14V7l-4-4H8Zm6 0v5h5M8 12h8M8 16h6',
  code: 'm8 6-6 6 6 6m8-12 6 6-6 6m-3-15-2 18',
  box: 'm12 2 9 5v10l-9 5-9-5V7l9-5Zm0 10v10M3 7l9 5 9-5M7 4.5l10 5.8v5',
  launch: 'm14 5 7-2-2 7-9 9-5-5 9-9Zm-9 9-3 1 3-7 6-1m-1 12-1 3 7-3 1-6M3 21l3-3m8-9h.01',
  users: 'M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2m15-18a4 4 0 0 1 0 8m5 10v-2a4 4 0 0 0-3-3.87M13 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z',
  insight: 'm12 2 9 5v10l-9 5-9-5V7l9-5Zm4 10a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z',
  check: 'm5 12 4 4 10-10',
  shield: 'M12 2 3 6v6c0 5 9 10 9 10s9-5 9-10V6l-9-4Zm-4 10 3 3 5-6',
  cloud: 'M5 17a5 5 0 0 1 0-10 7 7 0 0 1 13-1 5 5 0 0 1 1 11H5Z',
  close: 'm6 6 12 12M6 18 18 6',
  search: 'm21 21-5-5M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0Z',
  copy: 'M9 9h12v12H9V9ZM5 15H3V3h12v2',
  github: 'M9 19c-4 1-4-2-6-2m12 5v-4c0-1 .1-2-1-3 4-.5 7-2 7-6a5 5 0 0 0-1.5-3.5A5 5 0 0 0 19 2s-2 0-4 1a15 15 0 0 0-6 0C7 2 5 2 5 2a5 5 0 0 0-.5 3.5A5 5 0 0 0 3 9c0 4 3 5.5 7 6-1 1-1 2-1 3v4'
}
</script>
<template><svg :width="size" :height="size" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path :d="paths[name] || paths.arrow" /></svg></template>

<script setup lang="ts">
import { ref, watch, nextTick, onBeforeUnmount, onMounted } from 'vue'
import { useRoute } from 'vue-router'
import { consoleUrl } from '../config'
import UiIcon from './UiIcon.vue'
const route = useRoute()
const menu = ref(false)
const menuButton = ref<HTMLButtonElement>()
const panel = ref<HTMLElement>()
const links = [['/product', '产品能力'], ['/solutions', '解决方案'], ['/cases', '场景案例'], ['/pricing', '定价'], ['/docs', '文档'], ['/about', '关于我们']]
watch(() => route.path, () => { menu.value = false })
watch(menu, async open => {
  document.body.classList.toggle('menu-open', open)
  document.querySelector('main')?.toggleAttribute('inert', open)
  document.querySelector('footer')?.toggleAttribute('inert', open)
  await nextTick()
  if (open) panel.value?.querySelector<HTMLElement>('a')?.focus()
})
function close() { menu.value = false; nextTick(() => menuButton.value?.focus()) }
function keydown(e: KeyboardEvent) {
  if (e.key === 'Escape') close()
  if (e.key !== 'Tab' || !menu.value) return
  const items = [menuButton.value!, ...(panel.value?.querySelectorAll<HTMLElement>('a,button') || [])]
  const first = items[0], last = items[items.length - 1]
  if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus() }
  if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus() }
}
function onResize() { if (innerWidth >= 768 && menu.value) menu.value = false }
onMounted(() => addEventListener('resize', onResize))
onBeforeUnmount(() => { removeEventListener('resize', onResize); document.body.classList.remove('menu-open') })
</script>
<template>
  <header class="global-nav" @keydown="keydown">
    <div class="nav-inner">
      <RouterLink class="brand" to="/" aria-label="AutoDev 首页"><img src="/brand/logo.png" alt="" width="66" height="29" /><b>AutoDev</b></RouterLink>
      <nav class="desktop-links" aria-label="主导航"><RouterLink v-for="[path, label] in links" :key="path" :to="path" :class="{ selected: route.path.startsWith(path) }">{{ label }}</RouterLink></nav>
      <div class="nav-actions"><a :href="consoleUrl" class="login-link">登录</a><RouterLink to="/demo" class="button button-small">预约演示 <UiIcon name="arrow" :size="16" /></RouterLink></div>
      <button ref="menuButton" class="menu-toggle" :aria-expanded="menu" aria-controls="mobile-menu" :aria-label="menu ? '关闭菜单' : '打开菜单'" @click="menu = !menu"><span :class="{ opened: menu }"></span><span :class="{ opened: menu }"></span></button>
    </div>
    <nav v-if="menu" id="mobile-menu" ref="panel" class="mobile-menu" aria-label="移动端主导航">
      <p class="eyebrow">AUTOMATE. BUILD. DELIVER.</p>
      <RouterLink v-for="([path, label], i) in links" :key="path" :to="path"><small>0{{ i + 1 }}</small>{{ label }}<UiIcon name="arrow" /></RouterLink>
      <div class="mobile-actions"><a :href="consoleUrl" class="button button-outline">登录平台</a><RouterLink to="/demo" class="button">预约演示 <UiIcon name="arrow" /></RouterLink></div>
    </nav>
  </header>
</template>

import { createApp } from 'vue'
import { createRouter, createWebHistory } from 'vue-router'
import App from './App.vue'
import HomePage from './pages/HomePage.vue'
import './style.css'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', component: HomePage, meta: { title: '让 AI 成为你的自动开发引擎' } },
    { path: '/product', component: () => import('./pages/ProductPage.vue'), meta: { title: '产品能力' } },
    { path: '/solutions', component: () => import('./pages/SolutionsPage.vue'), meta: { title: '解决方案' } },
    { path: '/cases', component: () => import('./pages/CasesPage.vue'), meta: { title: '场景案例' } },
    { path: '/pricing', component: () => import('./pages/PricingPage.vue'), meta: { title: '定价' } },
    { path: '/docs/:slug?', component: () => import('./pages/DocsPage.vue'), meta: { title: '文档' } },
    { path: '/about', component: () => import('./pages/AboutPage.vue'), meta: { title: '关于我们' } },
    { path: '/demo', component: () => import('./pages/DemoPage.vue'), meta: { title: '预约演示' } },
    { path: '/privacy', component: () => import('./pages/PrivacyPage.vue'), meta: { title: '隐私说明' } },
    { path: '/:pathMatch(.*)*', component: () => import('./pages/NotFoundPage.vue'), meta: { title: '页面未找到' } }
  ],
  scrollBehavior(to, from, saved) {
    if (saved) return saved
    if (to.hash) return { el: to.hash, top: 90, behavior: 'smooth' }
    if (to.path === from.path) return
    return { top: 0 }
  }
})
router.afterEach(to => { document.title = `AutoDev — ${String(to.meta.title)}` })
createApp(App).use(router).mount('#app')

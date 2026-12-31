<script setup lang="ts">
import { ref, onMounted, onBeforeUnmount } from 'vue'
import VideoScene from '../components/VideoScene.vue'
import DeviceMockup from '../components/DeviceMockup.vue'
import UiIcon from '../components/UiIcon.vue'
import FinalCTA from '../components/FinalCTA.vue'
import DemoPreview from '../components/DemoPreview.vue'
import { consoleUrl } from '../config'
const current = ref(0), inStory = ref(true), previewOpen = ref(false), previewChapter = ref(0)
const scenes = ['engine', 'idea', 'validation', 'deploy']
const caps = [['task', '智能任务拆解', '理解需求，生成可执行研发任务。'], ['code', '代码自动生成', '基于上下文生成高质量代码。'], ['box', '测试与构建', '自动测试、构建与质量验证。'], ['launch', '一键部署交付', '快速发布，创造真实业务价值。']]
let observer: IntersectionObserver | undefined
let motion: MediaQueryList, viewport: MediaQueryList
function watchDemo(i = 0) { previewChapter.value = i; previewOpen.value = true }
function syncSnap() {
  const story = document.querySelector('.story-container')
  if (!story) return
  const bottom = story.getBoundingClientRect().bottom
  inStory.value = bottom > innerHeight * .45
  document.documentElement.classList.toggle('story-snap', bottom > innerHeight + 2 && viewport.matches && !motion.matches)
}
onMounted(() => {
  motion = matchMedia('(prefers-reduced-motion: reduce)'); viewport = matchMedia('(min-width: 768px)')
  syncSnap()
  observer = new IntersectionObserver(entries => {
    for (const entry of entries) if (entry.isIntersecting) current.value = scenes.indexOf(entry.target.id)
  }, { threshold: .55 })
  scenes.forEach(id => { const el = document.getElementById(id); if (el) observer!.observe(el) })
  addEventListener('scroll', syncSnap, { passive: true }); addEventListener('resize', syncSnap)
  motion.addEventListener('change', syncSnap)
})
onBeforeUnmount(() => { observer?.disconnect(); removeEventListener('scroll', syncSnap); removeEventListener('resize', syncSnap); motion?.removeEventListener('change', syncSnap); document.documentElement.classList.remove('story-snap') })
</script>
<template>
  <div class="story-container">
    <aside class="section-indicator" :class="{ hidden: !inStory }" aria-label="品牌故事章节"><span>0{{ current + 1 }} <i>/ 04</i></span><a v-for="(scene, i) in scenes" :key="scene" :href="`#${scene}`" :class="{ active: current === i }" :aria-label="`前往第 ${i + 1} 屏`" :aria-current="current === i ? 'step' : undefined"></a></aside>
    <VideoScene id="engine" poster="/images/hero-complete.webp" first>
      <div class="scene-copy hero-copy"><p class="eyebrow">AI × DEVELOPMENT</p><h1>让 AI 成为你的<br /><em>自动开发引擎</em></h1><p class="body-copy">从需求到交付，AutoDev 让软件开发更简单、更高效。<br class="desktop-break" />用 AI 驱动任务拆解、代码生成、测试构建与自动交付，<br class="desktop-break" />释放每一个开发者的创造力。</p><div class="actions"><a :href="consoleUrl" class="button">立即体验 <UiIcon name="arrow" :size="20" /></a><button class="button button-outline" @click="watchDemo(0)">观看产品视频 <UiIcon name="play" :size="16" /></button></div><p class="hero-note">更少重复劳动 <span>·</span> 更快交付价值 <span>·</span> 让想法变成产品</p></div>
      <p class="sr-only">设备展示基于 AutoDev 真实控制台，使用演示数据。</p>
      <div class="scene-signature">IDEAS<br />TO<br />IMPACT</div><div class="scene-bottom"><span>SCROLL TO EXPLORE <b>↓</b></span><span>BUILD A MORE<br />CREATIVE TOMORROW</span></div>
    </VideoScene>
    <VideoScene id="idea" poster="/images/hero-02.webp">
      <div class="scene-copy"><p class="eyebrow">FROM IDEA TO TASKS</p><h2>从需求到任务</h2><p class="body-copy">AI 深度理解需求，<br />自动拆解为可执行的研发任务，<br />让复杂的想法变得清晰、可落地。</p><button class="button button-outline" @click="watchDemo(1)">观看演示 <UiIcon name="play" :size="16" /></button></div>
      <div class="requirement-visual scene-visual"><div class="requirement-panel"><div class="panel-chrome"><span class="tiny-dot"></span><span>AUTODEV · REQUIREMENT</span><span>⌘</span></div><p class="requirement-input">一个在线教育平台<br /><span>支持课程、学习、支付和社区功能</span></p><div class="analysis-row"><UiIcon name="task" /><div><b>需求理解</b><span>AI 分析并提取核心需求</span></div><UiIcon name="check" :size="16" /></div><div class="analysis-row"><UiIcon name="code" /><div><b>任务拆解</b><span>自动生成可执行研发任务</span></div><UiIcon name="check" :size="16" /></div><div class="analysis-row"><UiIcon name="shield" /><div><b>规划明确</b><span>建立清晰与可验证的验收项</span></div><UiIcon name="check" :size="16" /></div><div class="panel-foot"><i></i>需求已理解，开始构建可能</div></div><svg class="task-connectors" viewBox="0 0 120 320" preserveAspectRatio="none" aria-hidden="true"><path d="M0 160C65 160 45 40 120 40M0 160C65 160 45 120 120 120M0 160C65 160 45 200 120 200M0 160C65 160 45 280 120 280" /></svg><div class="task-nodes"><div v-for="(node, i) in ['产品需求分析', '用户模块开发', '课程与支付开发', '测试用例生成']" :key="node" :style="{ '--index': i }"><i></i><span>{{ node }}</span><small>0{{ i + 1 }}</small></div></div><p class="visual-caption">一个想法。清晰的下一步。</p></div>
      <div class="scene-bottom"><span>01 IDEA → STRUCTURED TASKS</span><span>CLARITY<br />BEFORE CODE</span></div>
    </VideoScene>
    <VideoScene id="validation" poster="/images/hero-03.webp">
      <div class="scene-copy"><p class="eyebrow">FROM CODE TO VALIDATION</p><h2>从代码到验证</h2><p class="body-copy">基于任务自动生成高质量代码，<br />并完成测试、构建与质量验证，<br />确保每一次变更稳定可靠。</p><button class="button button-outline" @click="watchDemo(2)">观看演示 <UiIcon name="play" :size="16" /></button></div>
      <div class="code-visual scene-visual"><div class="code-window"><div class="panel-chrome"><span class="window-dots">● ● ●</span><span>course.service.ts</span><span>⌘</span></div><div class="code-body"><div class="file-tree"><span>⌄ src</span><span>› components</span><span>› pages</span><span>› utils</span><span class="active-file">⌄ services</span><span>› tests</span></div><pre aria-label="示例课程服务代码"><code><span class="code-purple">import</span> { Course } <span class="code-purple">from</span> <span class="code-orange">'./models'</span>

<span class="code-purple">export async function</span> <span class="code-yellow">getCourses</span>() {
  <span class="code-purple">const</span> courses = <span class="code-purple">await</span> db.course
    .<span class="code-yellow">findMany</span>({
      where: { published: <span class="code-green">true</span> },
      orderBy: { createdAt: <span class="code-orange">'desc'</span> }
    })

  <span class="code-purple">return</span> courses.<span class="code-yellow">map</span>(course =&gt; ({
    id: course.id,
    title: course.title,
    lessons: course.lessons
  }))
}</code></pre></div><div class="code-status"><span><i></i>代码生成完成</span><span>TypeScript · UTF-8</span></div></div><div class="quality-panel"><p>QUALITY CHECKS <span>4 / 4</span></p><div v-for="item in ['运行测试', '构建项目', '代码检查', '安全扫描']" :key="item"><i><UiIcon name="check" :size="13" /></i><span>{{ item }}</span><b>通过</b></div><small>示意流程 · 检查项按项目配置</small></div></div>
      <div class="scene-bottom"><span>ENGINEERED FOR CONFIDENCE</span><span>EVERY CHANGE.<br />VERIFIED.</span></div>
    </VideoScene>
    <VideoScene id="deploy" poster="/images/hero-04.webp">
      <div class="scene-copy"><p class="eyebrow">FROM BUILD TO DEPLOY</p><h2>从构建到交付</h2><p class="body-copy">一键完成部署发布，<br />让优秀的产品快速到达用户手中，<br />从想法到价值，只需要更少的时间。</p><button class="button button-outline" @click="watchDemo(3)">观看演示 <UiIcon name="play" :size="16" /></button></div>
      <div class="deploy-visual scene-visual"><svg class="deploy-path" viewBox="0 0 800 440" aria-hidden="true"><path d="M60 360Q190 210 370 215T710 85" /></svg><div v-for="(item, i) in [['box', 'Build', '构建'], ['cloud', 'Deploy', '部署'], ['launch', 'Launch', '上线']]" :key="item[1]" class="deploy-node" :class="`deploy-node-${i}`"><span><UiIcon :name="item[0]!" :size="28" /></span><div><b>{{ item[1] }}</b><small>{{ item[2] }}</small></div></div></div>
      <div class="scene-bottom"><span>FROM COMMIT TO REAL IMPACT</span><span>A FASTER<br />BRIGHTER TOMORROW</span></div>
    </VideoScene>
  </div>
  <section class="product-showcase paper"><div class="container product-layout"><div class="product-copy"><p class="eyebrow orange">PRODUCT</p><h2>强大，<br />但依然简单</h2><p>为开发者而生的 AI 协同开发平台。<br />清晰的任务流、完整的研发链路，<br />让复杂的软件工程变得简单高效。</p><a :href="consoleUrl" class="button">立即体验 <UiIcon name="arrow" :size="20" /></a></div><DeviceMockup /><div class="product-benefits"><div v-for="item in [['task', '任务管理', '从需求到执行，全流程可视化'], ['users', '实时协作', '人机协同，高效推进'], ['insight', '数据洞察', '研发效率，一目了然']]" :key="item[1]"><UiIcon :name="item[0]!" :size="28" /><div><h3>{{ item[1] }}</h3><p>{{ item[2] }}</p></div></div></div></div></section>
  <section class="capability-section"><div class="container"><p class="eyebrow orange">CORE CAPABILITIES</p><h2>AI 驱动，完整研发闭环</h2><div class="capability-grid"><RouterLink v-for="(cap, i) in caps" :key="cap[1]" :to="`/product#${['requirements', 'development', 'validation', 'delivery'][i]}`"><div class="capability-top"><UiIcon :name="cap[0]!" :size="42" /><span>0{{ i + 1 }}</span></div><h3>{{ cap[1] }}</h3><p>{{ cap[2] }}</p><UiIcon class="capability-arrow" name="arrow" :size="20" /></RouterLink></div></div></section>
  <section class="stats-section paper"><div class="container"><p class="eyebrow orange">MORE POSSIBILITIES</p><h2>他们正在用 AutoDev<br />创造更大的可能</h2><div class="stats-grid"><div v-for="item in [['10x', '研发效率提升'], ['80%+', '重复工作减少'], ['50%+', '研发成本降低'], ['1000+', '自动任务运行']]" :key="item[0]"><strong>{{ item[0] }}</strong><span>{{ item[1] }}</span></div></div><p class="stats-note">愿景指标，用于展示自动化潜力；非已验证的客户统计，实际效果取决于项目与工作流。</p></div></section>
  <FinalCTA /><DemoPreview :open="previewOpen" :initial="previewChapter" @close="previewOpen = false" />
</template>

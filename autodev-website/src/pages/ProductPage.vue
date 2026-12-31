<script setup lang="ts">
import UiIcon from '../components/UiIcon.vue'
import FinalCTA from '../components/FinalCTA.vue'
import { consoleUrl } from '../config'
const features = [
  { id: 'requirements', n: '01', label: 'UNDERSTAND', title: '想法清晰，\n研发才有方向。', image: 'hero-02', text: '从一个 TFS 需求编号开始。AutoDev 读取需求内容，识别关联项目，把目标转化为可执行、可验证的研发任务。', items: ['识别项目与交付策略', '建立逐项验收账本', '在隔离工作区准备研发'] },
  { id: 'development', n: '02', label: 'BUILD', title: '理解上下文，\n写出有用的代码。', image: 'hero-03', text: '在你的真实项目中工作。DevCore 结合已有代码、项目约定和历史经验实现需求，持续记录每一步执行过程。', items: ['结合仓库上下文与项目经验', '按需求控制代码变更范围', '支持多项目联合研发'] },
  { id: 'validation', n: '03', label: 'VERIFY', title: '每一次变更，\n都有据可查。', image: 'hero-03', text: '运行项目配置的测试与构建命令，将结果关联到验收项。遇到缺项继续补齐，重要冲突则交由人来判断。', items: ['测试、构建与验收证据关联', '重要风险进入人工确认', '保留工作区与会话继续执行'] },
  { id: 'delivery', n: '04', label: 'DELIVER', title: '研发的终点，\n是价值的交付。', image: 'hero-04', text: '按项目策略完成提交、PR 审核和构建发版，把安装包、SQL、配置与交付结果归集到同一个任务。', items: ['本机打包、自动审核、人工审核', '同项目合并发版与产物归集', '验收反馈、返修与代码回退'] }
]
</script>
<template>
  <section class="page-hero product-page-hero"><img class="page-hero-bg" src="/images/hero-complete.webp" alt="" /><div class="container"><p class="eyebrow">AUTODEV / PRODUCT</p><h1>一个平台。<br /><em>完整的研发闭环。</em></h1><p class="page-intro">让需求、代码与交付连成一条清晰的路径。<br />让开发者，把注意力留给真正重要的创造。</p><div class="actions"><a :href="consoleUrl" class="button">立即体验 <UiIcon name="arrow" :size="18" /></a><a href="#requirements" class="text-link">探索产品能力 <span>↓</span></a></div></div></section>
  <nav class="product-subnav" aria-label="产品章节"><div class="container"><a v-for="item in features" :key="item.id" :href="`#${item.id}`">{{ item.n }} <span>{{ { requirements: '需求理解', development: '代码研发', validation: '质量验证', delivery: '自动交付' }[item.id] }}</span></a></div></nav>
  <section v-for="(item, i) in features" :id="item.id" :key="item.id" class="feature-story" :class="{ paper: i % 2 === 0, reverse: i % 2 === 1 }"><div class="container feature-layout"><div class="feature-copy"><p class="eyebrow orange">{{ item.n }} / {{ item.label }}</p><h2>{{ item.title }}</h2><p>{{ item.text }}</p><ul><li v-for="point in item.items" :key="point"><UiIcon name="check" :size="17" />{{ point }}</li></ul><RouterLink :to="i === 3 ? '/docs/delivery' : '/docs/workflow'" class="text-link">了解工作方式 <UiIcon name="arrow" :size="18" /></RouterLink></div><div class="feature-art"><img :src="`/images/${item.image}.webp`" alt="" loading="lazy" /><span>{{ item.n }}</span><p>{{ item.label }}<small>AUTOMATED DEVELOPMENT WITH AI</small></p></div></div></section>
  <section class="analysis-feature container"><p class="eyebrow orange">BEYOND DEVELOPMENT</p><h2>问题，也值得被理解。</h2><p>切换到问题分析任务，结合代码、配置、日志和开发数据库进行只读核验。<br />输出带有证据链、影响范围与建议动作的分析报告。</p><RouterLink to="/docs/analysis" class="text-link">了解问题分析 <UiIcon name="arrow" :size="18" /></RouterLink></section><FinalCTA />
</template>

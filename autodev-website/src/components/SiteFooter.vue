<script setup lang="ts">
import { repositoryUrl } from '../config'
import UiIcon from './UiIcon.vue'
</script>
<template>
  <footer class="site-footer">
    <div class="container footer-main">
      <div class="footer-brand"><RouterLink to="/" class="brand"><img src="/brand/logo.png" alt="" width="66" height="29" /><b>AutoDev</b></RouterLink><p>让开发更简单，<br />让创意更快落地。</p></div>
      <nav aria-label="底部产品导航"><h3>产品能力</h3><RouterLink to="/product#requirements">任务拆解</RouterLink><RouterLink to="/product#development">代码生成</RouterLink><RouterLink to="/product#validation">测试构建</RouterLink><RouterLink to="/product#delivery">交付发布</RouterLink></nav>
      <nav aria-label="底部解决方案导航"><h3>解决方案</h3><RouterLink to="/solutions#enterprise">企业研发</RouterLink><RouterLink to="/solutions#platform">内部平台</RouterLink><RouterLink to="/solutions#delivery">自动化交付</RouterLink><RouterLink to="/solutions#organization">AI 研发组织</RouterLink></nav>
      <nav aria-label="支持与服务"><h3>支持与服务</h3><RouterLink to="/docs">帮助文档</RouterLink><RouterLink to="/docs/api">API 文档</RouterLink><RouterLink to="/demo">联系我们</RouterLink><RouterLink to="/privacy">隐私说明</RouterLink></nav>
      <div class="footer-social"><a :href="repositoryUrl" target="_blank" rel="noopener noreferrer" aria-label="AutoDev GitHub 仓库"><UiIcon name="github" /> GitHub <span>↗</span></a><p>IDEAS TO IMPACT.</p></div>
    </div>
    <div class="container footer-bottom"><span>© 2026 AutoDev.</span><span>让 AI 推动更美好的软件世界。</span><span class="footer-motto">AUTOMATE. BUILD. DELIVER.</span></div>
  </footer>
</template>

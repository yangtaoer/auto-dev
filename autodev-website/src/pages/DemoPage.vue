<script setup lang="ts">
import { reactive, ref } from 'vue'
import { useRoute } from 'vue-router'
import UiIcon from '../components/UiIcon.vue'
const route = useRoute()
const form = reactive({ name: '', email: '', company: '', teamSize: '1–10 人', message: String(route.query.solution || ''), consent: false, website: '' })
const sending = ref(false), error = ref(''), receipt = ref('')
let idempotencyKey = crypto.randomUUID()
async function submit() {
  if (sending.value) return
  sending.value = true; error.value = ''
  try {
    const response = await fetch('/api/demo', { method: 'POST', headers: { 'Content-Type': 'application/json', 'Idempotency-Key': idempotencyKey }, body: JSON.stringify(form), signal: AbortSignal.timeout(15000) })
    const result = await response.json()
    if (!response.ok) throw new Error(result.message || '提交暂未完成，请稍后重试。')
    receipt.value = result.id
  } catch (e) {
    error.value = e instanceof Error && !/fetch|JSON|abort|timeout/i.test(e.message) ? e.message : '暂时无法提交，填写内容已保留。请稍后重试。'
  } finally { sending.value = false }
}
function downloadReceipt() {
  const text = `AutoDev 演示申请\n预约编号：${receipt.value}\n姓名：${form.name}\n工作邮箱：${form.email}\n团队：${form.company}\n规模：${form.teamSize}\n需求：${form.message}\n\n申请已保存，演示时间待双方确认。`
  const url = URL.createObjectURL(new Blob([text], { type: 'text/plain;charset=utf-8' }))
  const a = document.createElement('a'); a.href = url; a.download = `AutoDev-${receipt.value}.txt`; a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000)
}
</script>
<template><section class="demo-page"><img class="demo-background" src="/images/hero-02.webp" alt="" /><div class="container demo-layout"><div class="demo-copy"><p class="eyebrow">AUTODEV / LET’S TALK</p><h1>从一个想法，<br /><em>开始下一步。</em></h1><p>一起看看 AutoDev，<br />如何融入你的研发工作流。</p><div class="demo-agenda"><p><span>01</span>了解你的团队与工程环境</p><p><span>02</span>演示从需求到交付的完整过程</p><p><span>03</span>讨论适合你的接入方式</p></div><span class="demo-tagline">AUTOMATE. BUILD. DELIVER.</span></div><div class="demo-form-wrap"><div v-if="receipt" class="demo-success" role="status"><span class="success-mark"><UiIcon name="check" :size="34" /></span><p class="eyebrow orange">REQUEST RECEIVED</p><h2>已收到你的申请。</h2><p>申请已保存，演示时间仍待双方确认。<br />请保留预约编号以便后续核对。</p><div class="receipt"><span>预约编号</span><b>{{ receipt }}</b></div><button class="button" @click="downloadReceipt">保存申请回执 <UiIcon name="arrow" :size="18" /></button><RouterLink to="/product" class="text-link">先了解产品能力 →</RouterLink></div><form v-else class="demo-form" @submit.prevent="submit"><p class="eyebrow orange">BOOK A DEMO</p><h2>预约产品演示</h2><p class="form-intro">留下一点信息，让沟通更有针对性。</p><div class="form-row"><label>你的称呼 <input v-model.trim="form.name" name="name" autocomplete="name" required maxlength="60" placeholder="怎么称呼你" /></label><label>工作邮箱 <input v-model.trim="form.email" name="email" type="email" autocomplete="email" required maxlength="160" placeholder="you@company.com" /></label></div><div class="form-row"><label>团队或公司 <input v-model.trim="form.company" name="company" autocomplete="organization" required maxlength="120" placeholder="你的团队名称" /></label><label>团队规模 <select v-model="form.teamSize" name="teamSize"><option>1–10 人</option><option>11–50 人</option><option>51–200 人</option><option>200 人以上</option></select></label></div><label>你希望了解什么 <textarea v-model.trim="form.message" name="message" rows="4" maxlength="2000" placeholder="例如：接入现有 TFS 项目、自动测试构建，或多项目联合交付。"></textarea></label><div class="form-honeypot" aria-hidden="true"><label>Website<input v-model="form.website" name="website" tabindex="-1" autocomplete="off" /></label></div><label class="consent"><input v-model="form.consent" name="consent" type="checkbox" required /><span>我已阅读<RouterLink to="/privacy">隐私说明</RouterLink>，同意用于本次演示沟通。</span></label><p v-if="error" class="form-error" role="alert">{{ error }}</p><button type="submit" class="button" :disabled="sending">{{ sending ? '正在提交…' : '提交演示申请' }}<UiIcon name="arrow" :size="18" /></button><p class="form-note">提交申请后，由双方进一步确认演示时间。</p></form></div></div></section></template>

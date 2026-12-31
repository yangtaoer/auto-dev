<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute } from 'vue-router'
import UiIcon from '../components/UiIcon.vue'
import { consoleUrl, repositoryUrl } from '../config'
const route = useRoute(), search = ref(''), copied = ref(false)
const articles = [
  { slug: 'start', title: '快速开始', group: '开始使用', description: '接入平台、发起需求与查看交付', sections: [
    { title: '从一个真实需求开始', text: 'AutoDev 由云端控制台与本机 DevCore 执行器组成。管理员完成项目接入后，项目经理可以通过 TFS 需求编号发起自主研发或问题分析任务。' },
    { title: '01 · 准备账号与项目', text: '由管理员创建平台账号，并在本机执行器中维护项目预设：代码仓库、基础分支、TFS 项目、构建命令和交付策略。预设同步至云端只读项目目录。' },
    { title: '02 · 发起自主研发', text: '登录控制台，点击“发起自主研发”，输入 TFS 需求编号并选择通知收件人。提交成功后打开任务详情，系统读取需求并自动识别项目与交付策略。' },
    { title: '03 · 跟进与验收', text: '在任务详情中查看交付概览、需求拆解、研发过程、合并发版和验收反馈。交付后验证结果；未通过时可记录反馈，再选择继续修复。' }
  ] },
  { slug: 'workflow', title: '自主研发工作流', group: '产品指南', description: '需求拆解、研发、验证与人工确认', sections: [
    { title: '需求准入与拆解', text: '系统读取 TFS 需求描述，识别项目、检查历史实现并建立验收账本。每一项需求与变更文件、测试结果和证据关联。信息不足时进入待补充状态。' },
    { title: '隔离研发与验证', text: '本机执行器准备临时工作区，在项目约定与上下文内完成代码变更。测试和构建由项目配置决定，平台不会把缺少验证的任务标记为已经验证。' },
    { title: '遇到需要判断的情况', text: '重要代码或业务冲突、重大安全隐患、受保护代码边界等情况进入“等待人工确认”。管理员可以补充判断依据，并使用原工作区、原会话继续执行。' },
    { title: '多项目协作', text: '需求可以关联多个标准项目。各项目形成独立研发子任务，分别完成代码、审核与交付，最终汇总更新需求和交付产物；单次最多支持 5 个项目。' }
  ] },
  { slug: 'delivery', title: '交付与验收', group: '产品指南', description: '交付策略、产物、验收、返修与回退', sections: [
    { title: '三种交付方式', text: '项目可配置本机打包交付、专用账号自动审核后交付、产品部人工审核后交付。审核类项目保留 PR 合并步骤，并根据项目设置执行构建或发版。' },
    { title: '查看交付产物', text: '从任务详情的交付概览获取安装包、SQL、配置及适用的交付记录。实际产物以项目白名单为准。启用 OSS 时，默认下载链接与产物保留期为 3 天，应及时下载。' },
    { title: '验收反馈与返修', text: '提出人选择“验证通过”或“验证不通过”。未通过时可选填失败项与说明，交付版本自动关联。提交反馈不会自动开始研发，点击继续修复才会启动返修。' },
    { title: '取消与代码回退', text: '取消会停止当前执行并处理尚未合并的 PR。已交付代码任务可申请生成反向提交进行回退，保留后续其他需求的改动；该操作不会自动回滚数据库或部署环境。' }
  ] },
  { slug: 'analysis', title: '问题分析', group: '产品指南', description: '只读核验、证据链与分析报告', sections: [
    { title: '选择问题分析任务', text: '从控制台点击“问题分析”，提供 TFS 编号、问题现象及可用的补充信息。系统结合项目代码、配置、日志和本机 DM7 开发数据库进行只读核验。' },
    { title: '理解分析结果', text: '分析报告包含根本原因、可信度、证据链、影响范围、数据库核验记录和建议动作。结论应区分代码、数据与环境证据，并标注尚未确认的部分。' },
    { title: '补充与继续', text: '信息不足时进入“待补充分析信息”。提交人补充后继续原分析会话；报告完成后可下载 Markdown 文件，报告路径会回填至 TFS。' },
    { title: '明确执行边界', text: '问题分析中的零代码改动是正常结果。此类任务不会提交代码、创建 PR、构建或发版。需要修复时，应另外明确代码研发任务。' }
  ] },
  { slug: 'deployment', title: '部署与执行器', group: '工程接入', description: '控制台、本机执行器与项目配置', sections: [
    { title: '云端控制台 + 本机执行器', text: '云端提供用户、任务状态、审计与交付入口。本机执行器持有研发环境，通过 HTTPS 主动轮询云端，不需要在开发电脑上开放公网入站端口。' },
    { title: '准备运行环境', text: '云端使用 Docker Compose 运行控制台；本机 Windows 执行器需要 Python、受支持的 Node.js、代码仓库与项目构建工具。详细版本以仓库当前安装文档与锁定依赖为准。' },
    { title: '连接项目', text: '通过本机项目预设维护 TFS 范围、仓库路径、基础分支、审核方式、构建校验命令与产物规则。凭据在本机配置，避免写入项目仓库。模型服务的数据使用遵循实际供应商与账号设置。' },
    { title: '断线与恢复', text: '本机离线时，新任务保留在云端队列；重新上线后继续领取排队任务。已经进入研发或提交阶段的异常任务会保留现场，恢复前需要核对已有分支、提交与 PR 状态。' }
  ] },
  { slug: 'api', title: 'API 参考', group: '工程接入', description: '认证会话、看板、项目与任务读取', sections: [
    { title: '认证与权限', text: '平台 API 与登录控制台共享会话认证。管理员与项目经理可访问的数据范围不同；执行器接口使用独立令牌。请先在授权的测试环境完成集成验证。' },
    { title: '读取接口', text: 'GET /api/me 返回当前用户；GET /api/dashboard 返回授权范围内的看板；GET /api/projects 返回项目目录；GET /api/requests/{request_id} 返回任务详情；GET /api/requests/{request_id}/acceptance 返回验收信息。' },
    { title: '写入接口', text: 'POST /api/requests 发起任务；POST /api/requests/{request_id}/supplement 补充信息；POST /api/requests/{request_id}/acceptance/feedback 提交验收反馈。请求字段、权限和并发约束以当前版本 OpenAPI 定义及代码为准。' },
    { title: '接口版本与完整定义', text: '开发环境可访问平台 /docs 与 /openapi.json 查看完整接口定义。正式生产配置默认禁用这些文档入口；请从与部署版本一致的代码进行集成。' }
  ] }
]
const filtered = computed(() => articles.filter(a => `${a.title}${a.description}${a.sections.map(s => s.text).join('')}`.includes(search.value.trim())))
const article = computed(() => articles.find(a => a.slug === (route.params.slug || 'start')))
const code = 'GET /api/requests/123\nAccept: application/json\nCookie: <登录后取得的有效会话 Cookie>'
async function copy() { try { await navigator.clipboard.writeText(code); copied.value = true; setTimeout(() => copied.value = false, 2000) } catch { copied.value = false } }
</script>
<template><section class="docs-page paper"><div class="container docs-top"><div><p class="eyebrow orange">AUTODEV / DOCUMENTATION</p><h1>开始构建。</h1></div><a :href="consoleUrl" class="text-link">打开控制台 <UiIcon name="arrow" :size="18" /></a></div><div class="container docs-layout"><aside class="docs-sidebar"><label class="docs-search"><UiIcon name="search" :size="17" /><input v-model="search" type="search" placeholder="搜索文档" aria-label="搜索文档" /></label><nav aria-label="文档目录"><template v-for="group in ['开始使用', '产品指南', '工程接入']" :key="group"><p v-if="filtered.some(a => a.group === group)">{{ group }}</p><RouterLink v-for="item in filtered.filter(a => a.group === group)" :key="item.slug" :to="`/docs/${item.slug}`" :class="{ 'active-doc': article?.slug === item.slug }">{{ item.title }}<span>↗</span></RouterLink></template><p v-if="!filtered.length" class="no-results">没有找到相关文档。<button @click="search = ''">清除搜索</button></p></nav><a :href="`${repositoryUrl}/blob/main/README.md`" target="_blank" rel="noopener noreferrer" class="docs-source">在 GitHub 查看完整指南 ↗</a></aside><article v-if="article" class="docs-article"><p class="docs-breadcrumb">文档 / {{ article.group }} / {{ article.title }}</p><h2>{{ article.title }}</h2><p class="article-description">{{ article.description }}</p><section v-for="(section, i) in article.sections" :id="`section-${i}`" :key="section.title"><h3>{{ section.title }}</h3><p>{{ section.text }}</p></section><div v-if="article.slug === 'api'" class="docs-code"><div><span>请求示例 · 只读</span><button @click="copy"><UiIcon name="copy" :size="14" />{{ copied ? '已复制' : '复制' }}</button></div><pre>{{ code }}</pre></div><div class="docs-next"><RouterLink :to="`/docs/${articles[(articles.indexOf(article) + 1) % articles.length]!.slug}`"><small>继续阅读</small>{{ articles[(articles.indexOf(article) + 1) % articles.length]!.title }} <UiIcon name="arrow" :size="20" /></RouterLink></div></article><article v-else class="docs-article"><p class="eyebrow orange">DOCUMENT NOT FOUND</p><h2>未找到这篇文档。</h2><p>从左侧目录选择文章，或回到快速开始。</p><RouterLink to="/docs" class="text-link">查看快速开始 →</RouterLink></article><nav v-if="article" class="docs-toc" aria-label="文章章节"><p>本页内容</p><a v-for="(section, i) in article.sections" :key="section.title" :href="`#section-${i}`">{{ section.title }}</a></nav></div></section></template>

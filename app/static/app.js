const USER = window.__USER__;
const phoneView = document.body.dataset.phoneView;
const state = { projects: [], projectGuideSignature:'', users: [], notificationUsers:[], analytics:null, dashboard: {active:[],recent:[],counts:{},runners:[],stats:{}}, recentFilters:{keyword:'',project_key:'',status:''}, records:{items:[],page:1,pageSize:10,total:0,totalPages:1,filters:{keyword:'',task_type:'',project_key:'',status:'',requester_id:'',date_from:'',date_to:''}}, selectedRequest:null, selectedTerminal:false, selectedIntake:null, routingGeneration:0, continuationDrafts:new Map(), orbExperience:{initialized:false,runs:new Map(),pending:[],detailSteps:new Map(),activitySignature:'',activityIndex:0}, live:{requestId:null,watcherId:null,cursor:0,generation:0,timer:null} };
const MODE = {
  routing:['自动识别中','正在读取 TFS 需求并识别项目与交付策略。'],
  local_package:['本地打包交付','提交到最新目标分支后构建，交付业务系统包；SQL 和必要配置有变更时自动随附。'],
  sichuan_auto_review:['四川审核后交付','创建 PR 并自动审核；合并后按本次选择生成交付产物。'],
  sichuan_review_local_package:['四川审核后本地打包交付','创建 PR 并由四川审核自动合并；随后仅对本次修改的端进行本地打包。'],
  product_manual_review:['产品审核后交付','等待产品审核合并；完成后按本次选择生成交付产物。']
};
const STATUS = {routing:'项目识别中',joint_running:'联合研发中',waiting_runner:'等待执行器上线',queued:'等待执行',validating:'准入校验',developing:'DevCore 研发中',submitting:'提交代码',building:'本地构建',releasing:'自动发版',waiting_input:'待补充信息',waiting_merge:'等待 PR 合并',capturing:'截取 PR 页面',delivering:'汇总交付',delivered:'已交付',waiting_approval:'等待人工确认',rejected:'准入驳回',failed:'执行失败',cancelled:'已取消'};
const ANALYSIS_STATUS = {routing:'项目识别中',joint_running:'联合分析中',waiting_runner:'等待执行器上线',queued:'等待分析',validating:'问题准入校验',developing:'DevCore 分析中',waiting_input:'待补充分析信息',delivering:'生成分析报告',delivered:'分析完成',waiting_approval:'等待人工确认',rejected:'准入驳回',failed:'分析失败',cancelled:'已取消'};
const TERMINAL = new Set(['delivered','failed','rejected','cancelled']);
STATUS.waiting_release='等待同项目合并发版';
STATUS.waiting_retry='连接恢复后自动重试';
ANALYSIS_STATUS.waiting_retry=STATUS.waiting_retry;
STATUS.waiting_analysis_sync=ANALYSIS_STATUS.waiting_analysis_sync='分析完成，待同步交付';
STATUS.runner_disconnected=ANALYSIS_STATUS.runner_disconnected='执行器离线，待核对';
STATUS.waiting_stage_recovery=ANALYSIS_STATUS.waiting_stage_recovery='等待阶段恢复';
const escapeHtml = (value='') => String(value).replace(/[&<>'"]/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[c]));
const editorialIcon = name => globalThis.AutoDevThemeIcons?.markup(name) || `<svg class="ui-icon" aria-hidden="true"><use href="/static/editorial-icons.svg#${name}"></use></svg>`;
const fmt = value => value ? new Intl.DateTimeFormat('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}).format(new Date(value)) : '—';
const fmtStepTime = value => value ? new Intl.DateTimeFormat('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}).format(new Date(value)) : '—';
const fmtDuration = value => {const seconds=Number(value);if(value==null||!Number.isFinite(seconds)||seconds<0)return '—';if(seconds===0)return '不足 1 秒';if(seconds<60)return `${Math.max(1,Math.round(seconds))} 秒`;const minutes=Math.floor(seconds/60),hours=Math.floor(minutes/60),days=Math.floor(hours/24);if(days)return `${days} 天 ${hours%24} 小时`;if(hours)return `${hours} 小时 ${minutes%60} 分`;return `${minutes} 分`;};
const stepTiming = step => {if(!step.started_at)return '<div class="timeline-times pending-time"><span>尚未开启</span></div>';const finished=step.finished_at?`<span>完成 <time>${escapeHtml(fmtStepTime(step.finished_at))}</time></span>`:'<span class="running-time">正在运行</span>';return `<div class="timeline-times"><span>开启 <time>${escapeHtml(fmtStepTime(step.started_at))}</time></span>${finished}<strong>耗时 ${escapeHtml(fmtDuration(step.duration_seconds))}</strong></div>`};
const REVIEW_MODES = new Set(['sichuan_auto_review','product_manual_review']);
const DELIVERY_OPTION_LABELS = {merge_screenshot:'代码合并截图',license_request:'License 申请',auto_release:'自动发版'};
const visibleArtifacts = (artifacts,deliveryMode='',deliveryOptions=null) => {const allowed=new Set(['package','release_artifact','sql','config','rollback_note','analysis_report','business_logic_diagram','menu_link']);return (artifacts||[]).filter(a=>allowed.has(a.kind)&&String(a.name||'').split(/[\\/]/).pop().toLowerCase()!=='delivery-validation-manifest.json'&&!(a.kind==='config'&&/(?:^|[/\\])pom\.xml$|(?:mapper|mapping|\.view|\.form)\.xml$/i.test(String(a.name||''))))};
const isMergeScreenshot = artifact => artifact?.kind==='merge_screenshot';
const isReleaseArtifact = artifact => artifact?.kind==='release_artifact';
const isAnalysisReport = artifact => artifact?.kind==='analysis_report';
const isGovernanceReport = artifact => ['verification_report','delivery_manifest'].includes(artifact?.kind);
const artifactPreviewUrl = artifact => artifact.external_url||`/api/artifacts/${artifact.id}?preview=true`;
const artifactOpenUrl = artifact => artifact.external_url||`/api/artifacts/${artifact.id}`;
const artifactRepository = artifact => {const name=String(artifact?.name||'');const marker=name.indexOf(' · PR #');return marker>0?name.slice(0,marker):'代码仓库'};
const artifactPrNumber = artifact => String(artifact?.name||'').match(/PR #(\d+)/)?.[1]||'';
const artifactFileName = artifact => String(artifact?.name||'').split(/[\\/]/).filter(Boolean).pop()||'交付文件';
function diagramPreviewAttributes(id, explanation='') {
  const url=`/api/artifacts/${encodeURIComponent(id)}`;
  return `data-preview-kind="business-logic" data-preview-url="${url}?preview=true" data-download-url="${url}" data-preview-title="业务逻辑图" data-preview-description="${escapeHtml(explanation)}"`;
}
function artifactFileTag(artifact) {
  const title=escapeHtml(artifact.name), name=escapeHtml(artifactFileName(artifact));
  if (artifact.kind==='menu_link') {
    const path=escapeHtml(artifact.external_url||artifact.name);
    return `<button type="button" class="artifact-link menu-link-copy" data-menu-link="${path}" title="复制菜单链接 ${path}" aria-label="复制菜单链接 ${path}"><span>菜单链接</span><code>${path}</code><span>复制</span></button>`;
  }
  const icon=editorialIcon(artifact.kind==='sql'?'code':artifact.kind==='package'?'cube':'clipboard');
  if (artifact.kind==='business_logic_diagram') {
    return `<button type="button" class="artifact-link artifact-file-link artifact-preview-trigger artifact-diagram-link" ${diagramPreviewAttributes(artifact.id,artifact.explanation)} title="${title}" aria-haspopup="dialog">${icon}<span class="artifact-file-name">${name}</span><span class="artifact-preview-label" aria-hidden="true">预览</span></button>`;
  }
  if (artifact.previewable && artifact.id) {
    return `<button type="button" class="artifact-link artifact-file-link artifact-text-preview-trigger" data-artifact-id="${escapeHtml(artifact.id)}" data-preview-title="${name}" title="${title}" aria-label="预览 ${title}" aria-haspopup="dialog">${icon}<span class="artifact-file-name">${name}</span><span class="artifact-preview-label" aria-hidden="true">预览</span></button>`;
  }
  return `<a class="artifact-link artifact-file-link" href="${escapeHtml(artifactOpenUrl(artifact))}" target="_blank" rel="noopener" title="${title}" aria-label="下载 ${title}" onclick="event.stopPropagation()">${icon}<span class="artifact-file-name">${name}</span><span class="artifact-file-arrow" aria-hidden="true">↗</span></a>`;
}
function artifactLinks(artifacts, deliveryMode='', deliveryOptions=null) {
  return visibleArtifacts(artifacts,deliveryMode,deliveryOptions).map(artifact=>{
    const url=escapeHtml(artifactOpenUrl(artifact)), title=escapeHtml(artifact.name);
    if (isReleaseArtifact(artifact)) {
      return `<a class="artifact-link release-link" href="${url}" target="_blank" rel="noopener" title="${title}" onclick="event.stopPropagation()">发版产物 ↗</a>`;
    }
    if (isAnalysisReport(artifact) && !artifact.previewable) {
      return `<a class="artifact-link analysis-report-link" href="${url}" target="_blank" rel="noopener" title="${title}" onclick="event.stopPropagation()">问题分析报告 ↗</a>`;
    }
    return artifactFileTag(artifact);
  }).join('');
}
const requestDuration = record => {
  if (Number.isFinite(record.duration_seconds)) return record.duration_seconds;
  if (record.record_type !== 'intake' && !record.intake_id) return null;
  const start = Date.parse(record.created_at), finish = record.completed_at ? Date.parse(record.completed_at) : Date.now();
  return Number.isFinite(start) && Number.isFinite(finish) ? Math.max(0, (finish - start) / 1000) : null;
};
const requestPullRequests = record => {const states=Array.isArray(record.repository_states)?record.repository_states:[];const items=states.filter(item=>item.pr_url).map(item=>({repository:item.repository_short_name||item.name||'代码仓库',id:item.pr_id,url:item.pr_url,merged:!!item.merge_commit}));if(!items.length&&record.pr_url)items.push({repository:'主仓库',id:record.pr_id,url:record.pr_url,merged:!!record.merge_commit});return items};
const pendingPrLinks = record => record.status==='waiting_merge'?requestPullRequests(record).map(item=>`<a class="artifact-link pr-link" href="${escapeHtml(item.url)}" target="_blank" rel="noopener" onclick="event.stopPropagation()">${escapeHtml(item.repository)} · PR #${escapeHtml(item.id)} ↗</a>`).join(''):'';
const deliveryLinks = record => (pendingPrLinks(record)+artifactLinks(record.artifacts,record.delivery_mode,record.delivery_options))||'<span class="muted">—</span>';
const delay = milliseconds => new Promise(resolve=>setTimeout(resolve,milliseconds));
const engineText = value => String(value??'').replace(/codex/gi,match=>match===match.toUpperCase()?'DEVCORE':'DevCore');
const tfsBase = record => record?.tfs_collection_url||record?.policy_snapshot?.tfs_collection_url||state.projects.find(p=>p.id===record?.project_id)?.tfs_collection_url||state.projects[0]?.tfs_collection_url||'';
const tfsUrl = (record,workItemId=record?.work_item_id) => {const base=tfsBase(record);return base&&workItemId?`${base.replace(/\/$/,'')}/_workitems/edit/${encodeURIComponent(workItemId)}`:''};
const tfsLink = (record,label=`#${record?.work_item_id||''}`,className='tfs-work-link') => {const url=tfsUrl(record);return url?`<a class="${className}" href="${escapeHtml(url)}" target="_blank" rel="noopener" onclick="event.stopPropagation()">${escapeHtml(label)} ↗</a>`:`<span>${escapeHtml(label)}</span>`};
const jointBadge = record => Number(record?.joint_project_count)>1?`<span class="joint-badge">联合 ${Number(record.joint_project_index)||1}/${Number(record.joint_project_count)}</span>`:'';
const isAnalysisTask = record => record?.task_type==='analysis';
const taskTypeLabel = record => isAnalysisTask(record)?'问题分析':'自主研发';
const taskStatus = (record,status=runVisualStatus(record)) => (status===runVisualStatus(record)&&record.status_label)||(isAnalysisTask(record)?ANALYSIS_STATUS:STATUS)[status]||status;
const taskModeLabel = record => isAnalysisTask(record)?'问题分析':(MODE[record?.delivery_mode]?.[0]||record?.delivery_mode||'自主研发');

function bindArtifactPreviews(root=document){
  root.querySelectorAll('.artifact-preview-trigger').forEach(button=>{button.onclick=event=>{event.stopPropagation();openArtifactPreview(button.dataset)}});
  root.querySelectorAll('.artifact-text-preview-trigger').forEach(button=>{button.onclick=event=>{event.stopPropagation();openTextArtifactPreview(button)}});
}
function bindMenuLinks(root=document){root.querySelectorAll('.menu-link-copy').forEach(button=>{button.onclick=async event=>{event.stopPropagation();try{await navigator.clipboard.writeText(button.dataset.menuLink);toast('菜单链接已复制')}catch(_){toast(`菜单链接：${button.dataset.menuLink}`)}}})}
function openArtifactPreview({previewUrl,downloadUrl,previewTitle,previewRepository,previewKind,previewDescription}) {
  const overlay=document.querySelector('#artifact-preview'),image=document.querySelector('#artifact-preview-image');
  const diagram=previewKind==='business-logic';
  const title=previewTitle||(diagram?'业务逻辑图':'PR 合并截图');
  const status=document.querySelector('#artifact-preview-loading-text');
  document.querySelector('#artifact-preview-kicker').hidden=diagram;
  document.querySelector('#artifact-preview-title').textContent=title;
  document.querySelector('#artifact-preview-repository').textContent=diagram?'':(previewRepository||'代码仓库');
  const description=document.querySelector('#artifact-preview-description');
  description.textContent=diagram?(previewDescription||''):'';
  description.hidden=!description.textContent;
  document.querySelector('#artifact-preview-note').textContent=diagram?'': '截图由本机执行器在 PR 已合并页面生成';
  document.querySelector('#artifact-preview-download').href=downloadUrl||previewUrl;
  status.textContent=diagram?'正在加载业务逻辑图':'正在加载真实 PR 页面截图';
  image.alt=title;
  image.classList.remove('loaded');
  image.onload=()=>image.classList.add('loaded');
  image.onerror=()=>{status.textContent='图片暂时无法预览，可重试或下载原图。'};
  image.src=previewUrl;
  overlay.hidden=false;
  document.body.classList.add('preview-open');
  document.querySelector('#close-artifact-preview').focus();
}
function closeArtifactPreview(){const overlay=document.querySelector('#artifact-preview'),image=document.querySelector('#artifact-preview-image');if(overlay.hidden)return;overlay.hidden=true;image.onload=null;image.onerror=null;image.classList.remove('loaded');image.removeAttribute('src');document.body.classList.remove('preview-open')}

let textPreviewRequest;
async function openTextArtifactPreview(button) {
  const dialog=document.querySelector('#text-artifact-preview');
  const content=document.querySelector('#text-artifact-content');
  const status=document.querySelector('#text-artifact-status');
  const url=`/api/artifacts/${encodeURIComponent(button.dataset.artifactId)}`;
  textPreviewRequest?.abort();
  const request=textPreviewRequest=new AbortController();
  document.querySelector('#text-artifact-title').textContent=button.dataset.previewTitle;
  document.querySelector('#text-artifact-download').href=url;
  content.textContent='';
  content.hidden=true;
  status.textContent='正在读取文件…';
  dialog.showModal();
  try {
    const response=await fetch(`${url}?preview=true`,{signal:request.signal});
    if (!response.ok) {
      const error=await response.json().catch(()=>({}));
      throw new Error(error.detail||'暂时无法读取文件');
    }
    if (!response.headers.get('Content-Type')?.startsWith('text/plain')) throw new Error('暂时无法读取文件');
    const text=await response.text();
    if (request.signal.aborted || !dialog.open) return;
    content.textContent=text;
    content.hidden=!text;
    content.scrollTop=0;
    status.textContent=response.headers.get('X-AutoDev-Preview-Truncated')==='true'
      ? '仅显示文件开头，下载可查看完整内容。' : (text?'':'文件内容为空');
  } catch(error) {
    if (!request.signal.aborted && dialog.open) status.textContent=error.message||'暂时无法读取文件';
  }
}

async function api(url, options={}) {
  // Bound read requests only. A timeout must not imply a write was cancelled.
  const controller=(!options.method||options.method==='GET')&&!options.signal?new AbortController():null;
  const timeout=controller?setTimeout(()=>controller.abort(),30000):null;
  try {
    const response = await fetch(url,{...options,headers:{'Content-Type':'application/json',...(options.headers||{})},...(controller?{signal:controller.signal}:{})});
    if (response.status===401) { if (phoneView) location.reload(); else location.href='/login'; throw new Error('登录已过期'); }
    const data = await response.json().catch(error=>{if(controller?.signal.aborted)throw error;return {}});
    if (!response.ok) throw new Error(data.detail || '请求失败');
    return data;
  } catch(error) {if(controller?.signal.aborted)throw new Error('读取超时，请检查网络后重试。');throw error;}
  finally {if(timeout)clearTimeout(timeout);}
}
function toast(message){const el=document.querySelector('#toast');el.textContent=message;el.classList.add('show');setTimeout(()=>el.classList.remove('show'),2600)}

function logWorkspaceAction(view,operation='open',target){
  if (USER.permissions?.[view] && view!=='audit') {
    api('/api/me/workspace-event',{method:'POST',body:JSON.stringify({view,operation,target})}).catch(()=>{});
  }
}
function switchView(name){
  if(name!=='access' && !phoneView && USER.permissions?.[name==='project-detail'?'projects':name]===false) {toast('当前账号未开放此功能');return;}
  document.querySelectorAll('.view').forEach(x=>x.classList.toggle('active',x.id===`view-${name}`));
  const selectedView = name === 'project-detail' ? 'projects' : name;
  document.querySelectorAll('.nav-item').forEach(item => {
    const selected = item.dataset.view === selectedView;
    item.classList.toggle('active', selected);
    if (selected) {
      item.setAttribute('aria-current', 'page');
      const group = item.closest('.sidebar-nav-group');
      if (group) group.open = true;
    } else item.removeAttribute('aria-current');
  });
  document.querySelector('#project-breadcrumb').hidden=name!=='project-detail';
  document.body.classList.toggle('ledger-lock',name==='requests'||name==='experiences');
  const titles={access:'工作台',dashboard:'任务总览',daily:'每日填报',requests:'交付记录','system-releases':'系统发版',projects:'自主项目',analytics:'统计看板',users:'账号管理',audit:'审计日志',experiences:'项目经验',models:'研发设置',skills:'技能共享',workshop:'创意工坊','project-detail':'项目详情'};
  document.querySelector('#view-title').textContent=titles[name];
  if (phoneView) document.querySelector('#mobile-module-title').textContent=titles[name];
  document.title=`${titles[name]} · AutoDev`;
  document.body.dataset.view=name;
  document.dispatchEvent(new CustomEvent('autodev:view',{detail:name}));
  closeSidebarTasks(false);
  if (!phoneView && name!=='project-detail') logWorkspaceAction(selectedView);
  openWorkspaceView(name);
}

let refreshPromise=null, workspaceLoaded=false, recordsGeneration=0, recordsPending=false, detailGeneration=0, detailPending=false;
let catalogAt=0, catalogPromise=null, usersPromise=null, recipientsPromise=null;
const viewReads=new Map();
const viewLoading={
  requests:['table','正在读取交付记录'], projects:['cards','正在读取自主项目'],
  'project-detail':['cards','正在读取项目仓库'], analytics:['analytics','正在读取统计看板'],
  users:['table','正在读取账号列表'],
};
function measureMenu(name, started) {
  requestAnimationFrame(()=>performance.measure(`autodev:menu:${name}`,{start:started,end:performance.now()}));
}
function openWorkspaceView(name) {
  const started=performance.now();
  return readWorkspaceView(name).then(()=>measureMenu(name,started)).catch(()=>{});
}
function readProjectCatalog(force=false) {
  if(USER.permissions?.projects===false)return Promise.resolve();
  if(catalogPromise)return catalogPromise;
  if(!force&&catalogAt&&Date.now()-catalogAt<60000)return Promise.resolve();
  catalogPromise=api('/api/projects').then(data=>{
    state.projects=data.projects||[];
    catalogAt=Date.now();
    renderProjectGuide();
    renderRecordFilterOptions();
    window.ProjectLearning?.syncProjects();
  }).finally(()=>{catalogPromise=null;});
  return catalogPromise;
}
function readUsers() {
  if(USER.permissions?.users===false)return Promise.resolve();
  if(USER.role!=='admin')return Promise.resolve();
  if(!usersPromise){
    usersPromise=api('/api/users').then(data=>{
      state.users=data.users||[];
      renderRecordFilterOptions();
    }).finally(()=>{usersPromise=null;});
  }
  return usersPromise;
}
function readRecipients() {
  if(!recipientsPromise){
    recipientsPromise=api('/api/notification-recipients').then(data=>{
      state.notificationUsers=data.users||[];
      if(!document.querySelector('#request-modal').hidden)renderRequestEmailOptions(false);
    }).finally(()=>{recipientsPromise=null;});
  }
  return recipientsPromise;
}
function readWorkspaceView(name,force=false) {
  if(viewReads.has(name))return viewReads.get(name);
  if(name==='dashboard'){
    if(workspaceLoaded){renderDashboard();return Promise.resolve();}
    return refresh();
  }
  const read = async () => {
    if(name==='audit')return window.AuditLog?.open();
    if(name==='daily')return window.DailyReports?.open();
    if(name==='experiences'){await readProjectCatalog();return window.ProjectLearning?.open();}
    if(name==='models')return window.ModelSettings?.open();
    if(name==='skills'&&!phoneView)return window.SharedSkills?.open();
    if(name==='workshop')return window.CreativeWorkshop?.open();
    if(name==='system-releases')return window.SystemRelease?.open();
    if(name==='requests'){
      const supportingReads=Promise.allSettled([readProjectCatalog(),readUsers()]);
      await loadDeliveryRecords();
      await supportingReads;
    }else if(name==='projects'||name==='project-detail'){
      await readProjectCatalog(force);
      if(name==='projects')renderProjects();
    }else if(name==='analytics'){
      state.analytics=await api('/api/admin/analytics');
      renderAnalytics();
    }else if(name==='users'){
      await readUsers();
      renderUsers();
    }
  };
  const spec=viewLoading[name];
  const loader=spec&&name!=='requests'?LoadingUI.begin(`#view-${name}`,{kind:spec[0],label:spec[1],preserve:workspaceLoaded}):null;
  const promise=read().then(()=>loader?.finish()).catch(error=>{
    loader?.fail(error,()=>openWorkspaceView(name));
    throw error;
  }).finally(()=>viewReads.delete(name));
  viewReads.set(name,promise);
  return promise;
}
function refresh({background=false}={}){
  if(refreshPromise)return refreshPromise;
  const loader=!workspaceLoaded&&!background?LoadingUI.begin('#view-dashboard',{kind:'dashboard',label:'正在准备任务总览'}):null;
  refreshPromise=refreshWorkspace(background).then(()=>{
    workspaceLoaded=true;
    loader?.finish();
    if(document.querySelector('#view-dashboard').classList.contains('loading-failed'))LoadingUI.cancel('#view-dashboard');
  }).catch(error=>{
    loader?.fail(error,()=>refresh().catch(()=>{}));
    throw error;
  }).finally(()=>{refreshPromise=null;});
  return refreshPromise;
}
async function refreshWorkspace(background=false){
  if (phoneView) {
    if (background && document.querySelector('dialog[open]')) return;
    if (!background && phoneView !== 'task') await readWorkspaceView(document.body.dataset.view, true);
    if (state.selectedRequest && !state.selectedTerminal && !detailPending) await refreshDetail(state.selectedRequest,true);
    return;
  }
  if(USER.permissions?.dashboard===false){
    const summary=await api('/api/dashboard?statistics_only=1');
    window.WorkspaceStatistics?.render(summary);
    if(document.body.dataset.view==='dashboard') {
      const entry=document.querySelector('.nav-item[data-view]');
      switchView(entry?.dataset.view||'access');
    }else if(!background)await readWorkspaceView(document.body.dataset.view,true);
    return;
  }
  state.dashboard=await api('/api/dashboard?compact=1');
  renderDashboard();
  if(!catalogAt||Date.now()-catalogAt>60000)readProjectCatalog().catch(()=>{});
  if(!background){
    const view=document.body.dataset.view;
    if(view&&view!=='dashboard')await readWorkspaceView(view,true);
  }else if(document.body.dataset.view==='requests'&&!recordsPending){
    const recordsVersion=recordsGeneration, recordsUrl=deliveryRecordsUrl();
    const records=await api(recordsUrl);
    if(!recordsPending&&recordsVersion===recordsGeneration&&recordsUrl===deliveryRecordsUrl()){
      applyDeliveryRecords(records);
      renderAllTable();
    }
  }
  if(state.selectedRequest&&!state.selectedTerminal&&!detailPending)refreshDetail(state.selectedRequest,true);
}
const ORB_RUNNING_STATUSES=new Set(['routing','validating','developing','submitting','building','releasing','capturing','delivering']);
function renderSidebarOrbActivity(activeRuns){
  const panel=document.querySelector('#orb-activity-console'),task=document.querySelector('#orb-current-task'),output=document.querySelector('#orb-current-output'),counter=document.querySelector('#orb-task-index');if(!panel||!task||!output||!counter)return;
  const runs=(activeRuns||[]).filter(Boolean),experience=state.orbExperience,signature=runs.map(activeRunKey).join('|');
  panel.hidden=!runs.length;
  panel.setAttribute('aria-label','查看进行中的任务（'+runs.length+'）');
  panel.querySelector('#orb-task-count').textContent='任务 '+runs.length;
  const expanded=panel.getAttribute('aria-expanded')==='true';
  if(signature!==experience.activitySignature){experience.activitySignature=signature;experience.activityIndex=0}else if(runs.length>1&&!expanded&&!panel.matches(':hover,:focus-within'))experience.activityIndex=(experience.activityIndex+1)%runs.length;
  if(expanded&&runs.length)renderSidebarTaskList();
  panel.dataset.active=String(runs.length>0);
  if(!runs.length){closeSidebarTasks(false);panel.setAttribute('aria-expanded','false');counter.textContent='暂无任务';task.textContent='';output.textContent='';return}
  const index=Math.min(experience.activityIndex,runs.length-1),run=runs[index],workItem=run.work_item_id?`TFS #${run.work_item_id}`:'运行任务',project=String(run.project_name||'项目识别中').trim();
  counter.textContent=`任务 ${index+1}/${runs.length}`;task.textContent=`${workItem} · ${project}`;output.textContent=engineText(String(run.current_activity||taskStatus(run,runVisualStatus(run))||'等待执行器反馈').trim());
}
function sidebarTaskRuns(){return state.dashboard.active.length?state.dashboard.active:state.dashboard.recent.slice(0,12)}
function renderSidebarTaskList(){
  const list=document.querySelector('#sidebar-task-list');if(!list)return;
  const runs=sidebarTaskRuns(),existing=new Map([...list.querySelectorAll('[data-task-key]')].map(button=>[button.dataset.taskKey,button]));
  document.querySelector('#sidebar-task-title').textContent=state.dashboard.active.length?'进行中的任务':'最近任务';
  document.querySelector('#sidebar-task-count').textContent=`${runs.length} 项`;
  list.querySelector('.sidebar-task-empty')?.remove();
  const keys=new Set();
  runs.forEach((run,index)=>{
    const key=activeRunKey(run),visualStatus=runVisualStatus(run);keys.add(key);
    let button=existing.get(key);
    if(!button){button=document.createElement('button');button.type='button';button.className='sidebar-task-option';button.dataset.taskKey=key;button.innerHTML='<span class="sidebar-task-meta"><b></b><small></small></span><strong></strong><span class="sidebar-task-output"></span><span class="sidebar-task-bottom"><i></i><span>打开任务 ↗</span></span>';}
    button.querySelector('.sidebar-task-meta b').textContent=run.project_name||'项目识别中';
    button.querySelector('.sidebar-task-meta small').textContent=run.work_item_id?`#${run.work_item_id}`:'待识别';
    button.querySelector('strong').textContent=run.title||'正在读取 TFS 需求并识别项目…';
    button.querySelector('.sidebar-task-output').textContent=engineText(run.current_activity||taskStatus(run,visualStatus)||'等待执行器反馈');
    button.querySelector('.sidebar-task-bottom i').textContent=taskStatus(run,visualStatus);
    button.dataset.status=visualStatus;
    button.setAttribute('aria-label',`打开任务 ${run.work_item_id||''} · ${run.project_name||'项目识别中'}`);
    button.onclick=()=>{closeSidebarTasks();const result=run.record_type==='intake'||run.intake_id?openRoutingDetail(run.intake_id||run.id,run.work_item_id,visualStatus,run.task_type):openDetail(run.id);Promise.resolve(result).catch(error=>toast(error.message));};
    const position=list.children[index];if(position!==button)list.insertBefore(button,position||null);
  });
  existing.forEach((button,key)=>{if(!keys.has(key)){const focused=button===document.activeElement;button.remove();if(focused)document.querySelector('#close-sidebar-tasks').focus();}});
  if(!runs.length){const empty=document.createElement('p');empty.className='sidebar-task-empty';empty.textContent='暂无任务。发起研发后，可在这里随时打开任务。';list.append(empty);}
}
function closeSidebarTasks(restoreFocus=true){
  const panel=document.querySelector('#sidebar-task-popover'),trigger=document.querySelector('#orb-activity-console');if(!panel||panel.hidden)return;
  panel.hidden=true;trigger?.setAttribute('aria-expanded','false');if(restoreFocus)trigger?.focus();
}
function toggleSidebarTasks(){
  const panel=document.querySelector('#sidebar-task-popover'),trigger=document.querySelector('#orb-activity-console');if(!panel||!trigger||trigger.hidden||!state.dashboard.active.length)return;
  if(!panel.hidden){closeSidebarTasks();return}
  renderSidebarTaskList();panel.hidden=false;trigger.setAttribute('aria-expanded','true');
  (panel.querySelector('.sidebar-task-option')||document.querySelector('#close-sidebar-tasks')).focus();
}
function syncSidebarOrbState(activeRuns,runners){
  renderSidebarOrbActivity(activeRuns);
  const character=window.sidebarCharacter;if(!character)return;
  const runs=activeRuns||[],statuses=runs.map(runVisualStatus);
  let characterState='curious';
  if(statuses.some(status=>['failed','rejected'].includes(status)))characterState='error';
  else if(statuses.includes('waiting_approval'))characterState='blocked';
  else if(statuses.some(status=>['waiting_input','waiting_merge','waiting_runner'].includes(status)))characterState='listening';
  else if(statuses.includes('routing'))characterState='reading';
  else if(statuses.some(status=>['validating','queued'].includes(status)))characterState='thinking';
  else if(statuses.some(status=>['submitting','capturing','delivering','releasing'].includes(status)))characterState='delivering';
  else if(statuses.includes('building'))characterState='building';
  else if(runs.length)characterState='working';
  else if(!(runners||[]).some(runner=>runner.online))characterState='sleeping';
  character.setRunning(statuses.some(status=>ORB_RUNNING_STATUSES.has(status)));
  character.setState(characterState);
}
function orbMotionReduced(){return ['static','reduced'].includes(document.documentElement.dataset.motion)||window.matchMedia('(prefers-reduced-motion: reduce)').matches}
function orbSignalLayer(){let layer=document.querySelector('#orb-signal-layer');if(!layer){layer=document.createElement('div');layer.id='orb-signal-layer';layer.className='orb-signal-layer';layer.setAttribute('aria-hidden','true');document.body.appendChild(layer)}return layer}
function deliveryTokenLabels(record){const labels=[];const aliases={sql:'SQL',config:'CONFIG',release_artifact:'RELEASE',menu_link:'菜单',analysis_report:'REPORT'};visibleArtifacts(record?.artifacts,record?.delivery_mode,record?.delivery_options).forEach(item=>{let label=aliases[item.kind];if(item.kind==='package')label=String(item.name||'').split('.').pop().toUpperCase()||'BUILD';if(label&&!labels.includes(label))labels.push(label)});return (labels.length?labels:['DONE']).slice(0,3)}
function releaseDeliveryTokens(target,record){if(orbMotionReduced()||!target?.isConnected)return;const rect=target.getBoundingClientRect(),layer=orbSignalLayer();deliveryTokenLabels(record).forEach((label,index)=>{const token=document.createElement('b');token.className='orb-delivery-token';token.textContent=label;token.style.left=`${rect.left+Math.min(rect.width*.24,106)+index*9}px`;token.style.top=`${rect.top+Math.min(rect.height*.48,42)}px`;layer.appendChild(token);const drift=(index-1)*34;const animation=token.animate([{transform:'translate3d(0,10px,0) scale(.6)',opacity:0},{transform:`translate3d(${drift*.35}px,-28px,0) scale(1)`,opacity:1,offset:.32},{transform:`translate3d(${drift}px,-7px,0) scale(.92)`,opacity:1,offset:.76},{transform:`translate3d(${drift}px,4px,0) scale(.82)`,opacity:0}],{duration:1250+index*90,delay:index*90,easing:'cubic-bezier(.2,.75,.24,1)',fill:'forwards'});animation.onfinish=()=>token.remove()})}
function collectOrbTransitions(runs) {
  const experience = state.orbExperience;
  const current = new Map();
  for (const run of runs) {
    const key = activeRunKey(run);
    const status = runVisualStatus(run);
    current.set(key, status);
    if (!experience.initialized || experience.runs.get(key) === status) continue;
    const blocked = ['waiting_approval', 'waiting_input', 'waiting_stage_recovery', 'runner_disconnected'].includes(status);
    const type = !experience.runs.has(key) ? 'dispatch' : blocked ? 'blocked' : 'progress';
    experience.pending.push({key, type, record: run});
  }
  if (experience.initialized) {
    for (const key of experience.runs.keys()) {
      if (current.has(key)) continue;
      const record = state.dashboard.recent.find(item => activeRunKey(item) === key);
      if (!record) continue;
      const status = runVisualStatus(record);
      if (status === 'delivered') experience.pending.push({key, type: 'success', record});
      if (['failed', 'rejected'].includes(status)) experience.pending.push({key, type: 'blocked', record});
    }
  }
  experience.runs = current;
  experience.initialized = true;
}

function flushOrbTransitions() {
  const {pending} = state.orbExperience;
  if (!pending.length) return;
  const priorities = {success: 4, blocked: 3, dispatch: 2, progress: 1};
  const event = pending.sort((a, b) => priorities[b.type] - priorities[a.type])[0];
  pending.length = 0;
  requestAnimationFrame(() => {
    if (document.hidden || document.body.dataset.view !== 'dashboard' || document.body.classList.contains('task-dialog-open')) return;
    const selector = '[data-run-key="' + CSS.escape(event.key) + '"]';
    const card = document.querySelector('#active-runs ' + selector);
    const row = document.querySelector('#recent-table ' + selector);
    const target = card || (row?.getClientRects().length ? row : document.querySelector('#dashboard-recent > summary'));
    const character = window.sidebarCharacter;
    if (event.type === 'success') {
      character?.celebrateOnce(target);
      window.AutoDevMotion?.burst(target, true);
      if (target === row) releaseDeliveryTokens(target, event.record);
    } else if (event.type === 'blocked') character?.alertOnce(target);
    else if (event.type === 'dispatch') character?.dispatchOnce(target);
    else character?.progressOnce(target);
  });
}
let dashboardHasCards = null;
function syncDashboardFold(hasCards){
  // Only change the default on transitions, so polling respects a manual toggle.
  if (dashboardHasCards === hasCards) return;
  dashboardHasCards = hasCards;
  document.getElementById('dashboard-recent').open = !hasCards;
}
function renderDashboard(){
  const {active: cards, runners = []} = state.dashboard;
  window.WorkspaceStatistics.render(state.dashboard);
  const online = runners.some(runner => runner.online);
  const status = document.querySelector('#runner-status');
  status.classList.toggle('offline', !online);
  status.querySelector('span').textContent = online ? '执行器在线' : '执行器离线';
  document.body.classList.toggle('has-active-runs',cards.length>0);
  syncSidebarOrbState(cards,runners);
  flushOrbTransitions();
  if(document.body.dataset.view && document.body.dataset.view!=='dashboard')return;
  const activeEl=document.querySelector('#active-runs'),activePipeline=document.querySelector('#active-pipeline');
  activePipeline.hidden=!cards.length;
  syncDashboardFold(cards.length>0);
  renderActiveRuns(activeEl,cards);
  document.querySelector('#active-summary').textContent=cards.length+' 个任务';
  renderRecentTasks();
}
function recentProjectKey(record){return record.project_id!=null?`id:${record.project_id}`:record.project_key?`key:${record.project_key}`:`name:${record.project_name||'项目识别中'}`}
function filterRecentRuns(recent,filters=state.recentFilters){
  const terms=String(filters.keyword||'').trim().toLocaleLowerCase().split(/\s+/).filter(Boolean);
  return recent.filter(record=>{
    if(filters.project_key&&recentProjectKey(record)!==filters.project_key)return false;
    if(filters.status&&runVisualStatus(record)!==filters.status)return false;
    const text=[`TFS #${record.work_item_id||''}`,record.title,record.project_name,record.current_activity,record.requester_name,taskStatus(record),taskTypeLabel(record)].join(' ').toLocaleLowerCase();
    return terms.every(term=>text.includes(term));
  });
}
function renderRecentFilterOptions(recent){
  const filters=state.recentFilters,projectControl=document.querySelector('#recent-project-filter'),statusControl=document.querySelector('#recent-status-filter');
  const projects=new Map(recent.map(record=>[recentProjectKey(record),record.project_name||'项目识别中']));
  if(filters.project_key&&!projects.has(filters.project_key))projects.set(filters.project_key,projectControl?.querySelector(':scope > button b')?.textContent||'所选项目');
  const statuses=new Map(recent.map(record=>{const status=runVisualStatus(record);return [status,STATUS[status]||taskStatus(record,status)]}));
  if(filters.status&&!statuses.has(filters.status))statuses.set(filters.status,STATUS[filters.status]||filters.status);
  setLedgerSelectOptions(projectControl,[['','全部项目'],...projects],filters.project_key,value=>{filters.project_key=value;renderRecentTasks()});
  setLedgerSelectOptions(statusControl,[['','全部状态'],...statuses],filters.status,value=>{filters.status=value;renderRecentTasks()});
}
function renderRecentTasks(){
  const recent=state.dashboard.recent.slice(0,12),filtered=filterRecentRuns(recent),active=Object.values(state.recentFilters).some(value=>String(value).trim());
  renderRecentFilterOptions(recent);
  const summary=document.querySelector('#recent-summary'),table=document.querySelector('#recent-table');
  if(summary)summary.textContent=active?`筛选出 ${filtered.length} / ${recent.length} 条近期任务`:`共 ${recent.length} 条近期任务，按更新时间排序`;
  if(table)table.innerHTML=filtered.map(recentRow).join('')||`<tr><td colspan="9" class="muted">${active?'没有符合条件的近期任务':'暂无记录'}</td></tr>`;
  const reset=document.querySelector('#reset-recent-filters');if(reset)reset.disabled=!active;
  bindRows();
}
function activeRunKey(r){return `${r.record_type==='intake'||r.intake_id?'intake':'request'}:${r.intake_id||r.id}`}
function runVisualStatus(r){return r.display_status||r.status}
function openRun(run) {
  if (run.record_type==='intake'||run.intake_id) return openRoutingDetail(run.intake_id||run.id,run.work_item_id,'routing',run.task_type);
  return openDetail(run.id);
}

const cardWriting = new WeakMap();
const passiveCardStatuses = new Set(['waiting_input','waiting_approval','waiting_stage_recovery','waiting_runner','runner_disconnected','queued']);
function writeCardProgress(card,text){
  const previous=cardWriting.get(card);
  const output=card.querySelector('.execution-card-text');
  const motion=document.documentElement.dataset.motion;
  const animate=card.dataset.live==='true'&&motion!=='static'&&!window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  if(previous?.text===text){
    if(!animate&&previous.frame){
      cancelAnimationFrame(previous.frame);
      previous.frame=0;
      output.textContent=text;
      card.classList.remove('is-typing');
    }
    return;
  }
  if(previous?.frame)cancelAnimationFrame(previous.frame);
  const entry={text,frame:0};
  cardWriting.set(card,entry);
  card.querySelector('.execution-card-announcement').textContent=text;
  output.title=text;
  card.classList.remove('is-typing');
  if(!animate||!text){
    output.textContent=text;
    return;
  }
  const characters=Array.from(text);
  const prefix=previous&&text.startsWith(output.textContent)?Array.from(output.textContent).length:1;
  const remaining=characters.length-prefix;
  const duration=motion==='reduced'
    ?Math.min(1450,Math.max(400,remaining*22))
    :Math.min(2350,Math.max(550,remaining*34));
  const started=performance.now();
  output.textContent=characters.slice(0,prefix).join('');
  card.classList.add('is-typing');
  function frame(now){
    if(!card.isConnected)return;
    const shown=Math.min(characters.length,prefix+Math.floor(Math.max(0,now-started)/duration*remaining));
    output.textContent=characters.slice(0,shown).join('');
    if(shown<characters.length)entry.frame=requestAnimationFrame(frame);
    else{entry.frame=0;card.classList.remove('is-typing');}
  }
  entry.frame=requestAnimationFrame(frame);
}

function renderActiveRuns(container,runs) {
  const remaining=new Map([...container.children].map(card=>[card.dataset.runKey,card]));
  runs.forEach((run,index)=>{
    const key=activeRunKey(run),status=runVisualStatus(run),phases=TaskWorkflow.stages(run);
    const stage=phases.find(node=>node.active);
    let card=remaining.get(key);
    const isNew = !card;
    remaining.delete(key);
    if(!card){
      card=document.createElement('article');
      card.className='execution-card';
      card.dataset.runKey=key;
      card.style.setProperty('--execution-stagger',`-${(index%9)*.53}s`);
      card.innerHTML=`<div class="execution-card-heading"><div><span></span><h3></h3></div>
        <div class="execution-card-orb" aria-hidden="true">
          <i class="execution-orbit"></i>${TaskWorkflow.asset('current-stage',46)}<i class="execution-orbit front"></i>
        </div></div>
        <div class="execution-card-body">
          <div class="execution-card-meta"><span></span><span></span></div>
          <div class="execution-card-progress"><b>最新进展</b><div class="execution-card-line">
            <span class="execution-card-ellipsis" aria-hidden="true"><i></i><i></i><i></i></span>
            <p class="execution-card-text" aria-hidden="true"></p><span class="sr-only execution-card-announcement" aria-live="polite"></span>
          </div></div>
          <div class="execution-card-footer"><div><time></time><small hidden></small></div><button type="button" class="btn btn-secondary">查看详情 ↗</button></div>
          <div class="execution-card-route"></div>
        </div>`;
    }
    const position=container.children[index];
    if(position!==card)container.insertBefore(card,position||null);
    card.dataset.status=status;
    card.dataset.live=String(run.runner_online!==false&&!passiveCardStatuses.has(status));
    const title=run.title||'正在识别需求';
    card.querySelector('h3').textContent=title;
    card.querySelector('h3').title=title;
    card.querySelector('.execution-card-heading span').textContent=stage?`${stage.label} · ${stage.statusLabel}`:taskStatus(run,status);
    const [number,project]=card.querySelectorAll('.execution-card-meta span');
    number.innerHTML=tfsLink(run,`#${run.work_item_id}`);
    project.textContent=run.project_name||taskModeLabel(run);
    project.title=project.textContent;
    const progress=run.task_progress||{};
    const updated=progress.at||run.updated_at;
    const timestamp=card.querySelector('time');
    timestamp.textContent=updated?`更新于 ${fmt(updated)}`:'';
    timestamp.dateTime=updated||'';
    const heartbeat=card.querySelector('.execution-card-footer small');
    heartbeat.hidden=!run.execution_heartbeat_at;
    heartbeat.textContent=run.execution_heartbeat_at?`执行器心跳 ${fmt(run.execution_heartbeat_at)}`:'';
    card.querySelector('.execution-card-footer button').onclick=()=>Promise.resolve(openRun(run)).catch(error=>toast(error.message));
    const route=card.querySelector('.execution-card-route');
    const markup=TaskWorkflow.miniRoute(phases);
    if (route._routeMarkup !== markup) {
      route.innerHTML = markup;
      route._routeMarkup = markup;
      if (!isNew) window.AutoDevMotion?.advance(card);
    }
    if (isNew) window.AutoDevMotion?.reveal(card, index);
    writeCardProgress(card,TaskWorkflow.concise(engineText(TaskWorkflow.summary(run)||taskStatus(run,status)),240));
  });
  collectOrbTransitions(runs);
  remaining.forEach(card=>{
    const writer=cardWriting.get(card);
    if(writer?.frame)cancelAnimationFrame(writer.frame);
    card.remove();
  });
}
function recentRow(r,index=0){
  const intake=r.record_type==='intake'||r.intake_id,visualStatus=runVisualStatus(r),title=r.title||'等待读取',activity=engineText(r.current_activity||'—');
  const number=String(index+1).padStart(2,'0'),url=tfsUrl(r),indexCell=url?`<a href="${escapeHtml(url)}" target="_blank" rel="noopener" title="打开 TFS #${r.work_item_id}" onclick="event.stopPropagation()">${number}</a>`:number;
  return `<tr class="clickable-row" data-run-key="${escapeHtml(activeRunKey(r))}" ${intake?`data-intake-id="${r.intake_id||r.id}" data-work-item-id="${r.work_item_id}" data-task-type="${escapeHtml(r.task_type||'development')}"`:`data-id="${r.id}"`}><td class="row-index">${indexCell}</td><td class="demand-cell" title="TFS #${r.work_item_id} · ${escapeHtml(title)}"><span>${escapeHtml(title)}</span>${jointBadge(r)}</td><td title="${escapeHtml(r.project_name)}">${escapeHtml(r.project_name)}</td><td title="${escapeHtml(taskModeLabel(r))}">${escapeHtml(taskModeLabel(r))}</td><td><span class="status-dot" data-status="${visualStatus}">${escapeHtml(taskStatus(r,visualStatus))}</span></td><td><span class="activity-cell" title="${escapeHtml(activity)}">${escapeHtml(activity)}</span></td><td class="duration-cell">${fmtDuration(requestDuration(r))}</td><td>${fmt(r.updated_at)}</td><td><button class="recent-open" type="button" aria-label="查看任务 ${r.work_item_id} 详情" title="查看任务详情">${editorialIcon('more')}</button></td></tr>`;
}
function renderAllTable(){
  const data=state.records.items||[];
  const el=document.querySelector('#all-table');if(!el)return;
  el.innerHTML=data.map((r,index)=>{const intake=r.record_type==='intake'||r.intake_id,visualStatus=runVisualStatus(r);return `<tr class="clickable-row" ${intake?`data-intake-id="${r.intake_id||r.id}" data-work-item-id="${r.work_item_id}" data-task-type="${escapeHtml(r.task_type||'development')}"`:`data-id="${r.id}"`}><td>${String((state.records.page-1)*state.records.pageSize+index+1).padStart(2,'0')}</td><td class="demand-cell" title="${escapeHtml(r.title||'等待读取')}"><span>${escapeHtml(r.title||'等待读取')}</span>${jointBadge(r)}</td><td title="${escapeHtml(r.project_name)}">${escapeHtml(r.project_name)}</td><td>${tfsLink(r,`#${r.work_item_id}`)}</td><td>${escapeHtml(taskTypeLabel(r))}</td><td><span class="status-dot" data-status="${visualStatus}">${escapeHtml(taskStatus(r,visualStatus))}</span></td><td>${escapeHtml(r.requester_name)}</td><td>${fmt(r.created_at)}</td><td>${fmt(r.completed_at)}</td><td class="duration-cell">${fmtDuration(requestDuration(r))}</td><td><div class="artifact-links">${deliveryLinks(r)}</div></td><td><button class="recent-open" type="button" aria-label="查看任务 ${r.work_item_id} 详情">${editorialIcon('more')}</button></td></tr>`}).join('')||'<tr><td colspan="12" class="muted">没有符合条件的记录</td></tr>';bindRows();bindArtifactPreviews(el);bindMenuLinks(el);
  renderRecordPagination();
}

function deliveryRecordsUrl(){const query=new URLSearchParams({compact:'1',page:String(state.records.page||1),page_size:String(state.records.pageSize||10)});Object.entries(state.records.filters||{}).forEach(([key,value])=>{if(String(value??'').trim())query.set(key,String(value).trim())});return `/api/delivery-records?${query}`}
function applyDeliveryRecords(result){const pagination=result?.pagination||{};state.records.items=result?.items||[];state.records.page=Number(pagination.page)||1;state.records.pageSize=Number(pagination.page_size)||10;state.records.total=Number(pagination.total)||0;state.records.totalPages=Number(pagination.total_pages)||1}
async function loadDeliveryRecords(page=state.records.page){
  state.records.page=Math.max(1,Number(page)||1);
  recordsPending=true;
  const generation=++recordsGeneration,loader=LoadingUI.begin(document.querySelector('.delivery-table'),{kind:'table',label:'正在读取交付记录',preserve:workspaceLoaded});
  try{const result=await api(deliveryRecordsUrl());if(generation!==recordsGeneration)return;applyDeliveryRecords(result);renderAllTable();loader.finish();}
  catch(error){if(generation===recordsGeneration)loader.fail(error,()=>loadDeliveryRecords(state.records.page));}
  finally{if(generation===recordsGeneration)recordsPending=false;}
}
const RECORD_FILTER_OPTIONS={
  task_type:[['','全部类型'],['development','自主研发'],['analysis','问题分析']],
  status:[['','全部状态'],['waiting_merge','等待 PR 合并'],['waiting_input','待补充信息'],['developing','研发中'],['delivered','已交付'],['failed','执行失败'],['rejected','准入驳回'],['cancelled','已取消']]
};
function closeLedgerPopovers(except=null){document.querySelectorAll('.ledger-select.open,.ledger-date.open').forEach(control=>{if(control===except)return;control.classList.remove('open');const panel=control.querySelector('.ledger-select-menu,.ledger-calendar'),button=control.querySelector(':scope > button');if(panel)panel.hidden=true;if(button)button.setAttribute('aria-expanded','false')})}
function setLedgerSelectValue(control,value){const input=control.querySelector('input'),button=control.querySelector(':scope > button'),option=control.querySelector(`.ledger-select-menu [data-value="${CSS.escape(String(value??''))}"]`),fallback=control.querySelector('.ledger-select-menu [data-value=""]');input.value=String(value??'');button.querySelector('b').textContent=(option||fallback)?.textContent||'全部';control.querySelectorAll('[role="option"]').forEach(item=>item.setAttribute('aria-selected',String(item===option)));}
function setLedgerSelectOptions(control,options,value='',onChange=null){if(!control)return;control._onLedgerSelectChange=onChange;const signature=JSON.stringify(options);if(control.dataset.signature!==signature){control.dataset.signature=signature;const menu=control.querySelector('.ledger-select-menu');menu.innerHTML=options.map(([optionValue,label])=>`<button type="button" role="option" data-value="${escapeHtml(optionValue)}">${escapeHtml(label)}</button>`).join('');menu.querySelectorAll('[data-value]').forEach(option=>option.onclick=event=>{event.stopPropagation();setLedgerSelectValue(control,option.dataset.value);closeLedgerPopovers();control._onLedgerSelectChange?.(option.dataset.value,control)})}setLedgerSelectValue(control,value);if(control.dataset.ready)return;control.dataset.ready='1';const button=control.querySelector(':scope > button'),menu=control.querySelector('.ledger-select-menu');button.onclick=event=>{event.stopPropagation();const opening=!control.classList.contains('open');closeLedgerPopovers(control);control.classList.toggle('open',opening);menu.hidden=!opening;button.setAttribute('aria-expanded',String(opening))};}
function localDate(value){const match=/^(\d{4})-(\d{2})-(\d{2})$/.exec(String(value||''));return match?new Date(Number(match[1]),Number(match[2])-1,Number(match[3])):null}
function dateIso(date){return `${date.getFullYear()}-${String(date.getMonth()+1).padStart(2,'0')}-${String(date.getDate()).padStart(2,'0')}`}
function ledgerDateLabel(value){const date=localDate(value);return date?`${date.getFullYear()}年${date.getMonth()+1}月${date.getDate()}日`:'选择日期'}
function setLedgerDateValue(control,value){const input=control.querySelector('input'),button=control.querySelector(':scope > button');input.value=value||'';button.querySelector('b').textContent=ledgerDateLabel(input.value);const selected=localDate(input.value);if(selected)control._viewDate=new Date(selected.getFullYear(),selected.getMonth(),1);if(control.classList.contains('open'))renderLedgerCalendar(control)}
function positionLedgerCalendar(control){const panel=control.querySelector('.ledger-calendar'),button=control.querySelector(':scope > button');control.classList.remove('open-up');const availableBelow=window.innerHeight-button.getBoundingClientRect().bottom-12;if(panel.getBoundingClientRect().height>availableBelow&&button.getBoundingClientRect().top>panel.getBoundingClientRect().height+12)control.classList.add('open-up')}
function renderLedgerCalendar(control){const panel=control.querySelector('.ledger-calendar'),selected=control.querySelector('input').value,today=new Date(),view=control._viewDate||new Date(today.getFullYear(),today.getMonth(),1),first=new Date(view.getFullYear(),view.getMonth(),1),offset=(first.getDay()+6)%7,start=new Date(view.getFullYear(),view.getMonth(),1-offset),days=[];for(let index=0;index<42;index+=1){const day=new Date(start.getFullYear(),start.getMonth(),start.getDate()+index),value=dateIso(day);days.push(`<button type="button" class="${day.getMonth()!==view.getMonth()?'outside ':''}${value===selected?'selected ':''}${value===dateIso(today)?'today':''}" data-date="${value}" aria-label="${day.getFullYear()}年${day.getMonth()+1}月${day.getDate()}日"><span>${day.getDate()}</span></button>`)}panel.innerHTML=`<div class="ledger-calendar-head"><button type="button" data-month="-1" aria-label="上个月">←</button><b>${view.getFullYear()} / ${String(view.getMonth()+1).padStart(2,'0')}</b><button type="button" data-month="1" aria-label="下个月">→</button></div><div class="ledger-calendar-week"><span>一</span><span>二</span><span>三</span><span>四</span><span>五</span><span>六</span><span>日</span></div><div class="ledger-calendar-days">${days.join('')}</div><div class="ledger-calendar-foot"><button type="button" data-today>今天</button><button type="button" data-clear>清空</button></div>`;panel.querySelectorAll('[data-month]').forEach(button=>button.onclick=event=>{event.stopPropagation();control._viewDate=new Date(view.getFullYear(),view.getMonth()+Number(button.dataset.month),1);renderLedgerCalendar(control)});panel.querySelectorAll('[data-date]').forEach(button=>button.onclick=event=>{event.stopPropagation();setLedgerDateValue(control,button.dataset.date);closeLedgerPopovers()});panel.querySelector('[data-today]').onclick=event=>{event.stopPropagation();setLedgerDateValue(control,dateIso(new Date()));closeLedgerPopovers()};panel.querySelector('[data-clear]').onclick=event=>{event.stopPropagation();setLedgerDateValue(control,'');closeLedgerPopovers()};}
function initLedgerDate(control,value=''){if(!control)return;setLedgerDateValue(control,value);if(control.dataset.ready)return;control.dataset.ready='1';const button=control.querySelector(':scope > button'),panel=control.querySelector('.ledger-calendar');button.onclick=event=>{event.stopPropagation();const opening=!control.classList.contains('open');closeLedgerPopovers(control);control.classList.toggle('open',opening);panel.hidden=!opening;button.setAttribute('aria-expanded',String(opening));if(opening){renderLedgerCalendar(control);positionLedgerCalendar(control)}};panel.onclick=event=>event.stopPropagation();}
function renderRecordFilterOptions(){
  // Unsaved filter choices are a draft too: polling updates choices, not their selected value.
  const selection=(selector,key)=>{const control=document.querySelector(selector);return control?.dataset.ready?control.querySelector('input').value:state.records.filters[key];};
  setLedgerSelectOptions(document.querySelector('[data-filter-select="task_type"]'),RECORD_FILTER_OPTIONS.task_type,selection('[data-filter-select="task_type"]','task_type'));
  setLedgerSelectOptions(document.querySelector('[data-filter-select="status"]'),RECORD_FILTER_OPTIONS.status,selection('[data-filter-select="status"]','status'));
  setLedgerSelectOptions(document.querySelector('#record-project-filter'),[['','全部项目'],...state.projects.map(project=>[project.project_key,project.name])],selection('#record-project-filter','project_key'));
  setLedgerSelectOptions(document.querySelector('#record-requester-filter'),[['','全部提交人'],...state.users.map(user=>[String(user.id),user.display_name])],selection('#record-requester-filter','requester_id'));
  initLedgerDate(document.querySelector('[data-filter-date="date_from"]'),selection('[data-filter-date="date_from"]','date_from'));
  initLedgerDate(document.querySelector('[data-filter-date="date_to"]'),selection('[data-filter-date="date_to"]','date_to'));
}
function resetRecordFilterControls(){document.querySelectorAll('[data-filter-select]').forEach(control=>setLedgerSelectValue(control,''));document.querySelectorAll('[data-filter-date]').forEach(control=>setLedgerDateValue(control,''));closeLedgerPopovers()}
function renderRecordPagination(){const pagination=document.querySelector('#record-pagination'),total=document.querySelector('#record-total');if(!pagination)return;const page=state.records.page,totalPages=state.records.totalPages;if(total)total.textContent=`共 ${state.records.total} 条`;const pages=[];for(let value=Math.max(1,page-2);value<=Math.min(totalPages,page+2);value+=1)pages.push(value);pagination.innerHTML=`<span>第 ${page} / ${totalPages} 页</span><div><button type="button" data-page="${page-1}" ${page<=1?'disabled':''}>← 上一页</button>${pages.map(value=>`<button type="button" data-page="${value}" class="${value===page?'active':''}">${value}</button>`).join('')}<button type="button" data-page="${page+1}" ${page>=totalPages?'disabled':''}>下一页 →</button></div>`;pagination.querySelectorAll('[data-page]').forEach(button=>button.onclick=()=>loadDeliveryRecords(button.dataset.page).catch(error=>toast(error.message)))}
function bindRows(){document.querySelectorAll('.clickable-row').forEach(el=>el.onclick=()=>el.dataset.intakeId?openRoutingDetail(el.dataset.intakeId,el.dataset.workItemId,'routing',el.dataset.taskType):openDetail(el.dataset.id))}

function safeRepositoryUrl(value){try{const url=new URL(String(value));return ['http:','https:'].includes(url.protocol)?url.href:'#'}catch{return '#'}}
function projectSymbol(project){const name=String(project.name||'');return /APP/i.test(name)?'phone':/巡航/.test(name)?'building':/省调/.test(name)?'layers':'network'}
function projectPolicies(project){
  const quality=project.quality_profile||{},artifact=project.artifact_policy||{};
  return [['历史复用',quality.history_reuse],['验收账本',quality.require_acceptance_ledger],['关联接口',Boolean(quality.companion_repositories?.length)],['SQL / DM7',Boolean(quality.sql)],['自动验证',Boolean(quality.visual?.required_for_frontend)],['交付白名单',Boolean(artifact.allowed_user_facing_kinds?.length)]]
    .filter(([,enabled])=>enabled).map(([label])=>label);
}
function renderProjects(){
  const el=document.querySelector('#project-grid');if(!el)return;
  el.innerHTML=state.projects.length?state.projects.map((p,index)=>{const aliases=(p.routing_title_keywords||[]).map(value=>String(value).trim()).filter(Boolean),repositories=Object.entries(p.repository_tfs_paths||{}),gates=projectPolicies(p);return `<article class="project-card alias-project-card"><div class="project-head"><span class="project-symbol tone-${index%4}">${editorialIcon(projectSymbol(p))}</span><div class="project-identity"><h3>${escapeHtml(p.name)}</h3><p title="${escapeHtml(aliases.join('、'))}">别名：${escapeHtml(aliases.join('、')||'暂未配置')}</p></div><span class="project-configured"><i></i>已配置</span></div><div class="project-connections"><div><span>交付方式</span><b>${editorialIcon('cube')}${escapeHtml(MODE[p.delivery_mode]?.[0]||p.delivery_mode)}</b></div><div><span>代码仓库（TFS）· ${repositories.length} 个</span><button type="button" data-project-detail="${escapeHtml(p.project_key)}" title="查看全部仓库路径">${editorialIcon('network')}<span>${escapeHtml(repositories[0]?.[1]||'本机尚未解析到 TFS origin')}</span>${editorialIcon('chevron-right')}</button></div></div><div class="project-quality"><span>质量策略</span>${gates.length?gates.map(label=>`<b>${escapeHtml(label)}</b>`).join(''):'<span class="muted">采用项目默认规则</span>'}</div></article>`}).join(''):'<div class="empty-state catalog-empty"><b>项目目录正在等待本机同步</b><span>请确认本机执行器在线；项目预设同步后会自动出现在这里。</span></div>';
  el.querySelectorAll('[data-project-detail]').forEach(button=>button.onclick=()=>openProjectDetail(button.dataset.projectDetail));
  document.getElementById('mobile-project-query')?.dispatchEvent(new Event('input'));
}
function openProjectDetail(key){
  const project=state.projects.find(item=>item.project_key===key),content=document.querySelector('#project-detail-content');if(!project||!content)return;
  const repositories=Object.entries(project.repository_tfs_paths||{}),aliases=project.routing_title_keywords||[];
  logWorkspaceAction('projects','open',project.id);
  switchView('project-detail');document.querySelector('#view-title').textContent=project.name;document.querySelector('#project-breadcrumb b').textContent=project.name;document.title=`${project.name} · AutoDev`;
  content.innerHTML=`<div class="project-detail-top"><section class="project-detail-card"><h3>${editorialIcon('clipboard')}项目信息</h3><dl><div><dt>项目标识</dt><dd>${escapeHtml(project.project_key)}</dd></div><div><dt>项目别名</dt><dd>${escapeHtml(aliases.join('、')||'暂未配置')}</dd></div><div><dt>交付方式</dt><dd>${escapeHtml(MODE[project.delivery_mode]?.[0]||project.delivery_mode)}</dd></div><div><dt>默认目标分支</dt><dd>${escapeHtml(project.base_branch||'未同步')}</dd></div></dl></section><section class="project-detail-card"><h3>${editorialIcon('cube')}项目治理</h3><div class="project-quality">${projectPolicies(project).map(label=>`<b>${escapeHtml(label)}</b>`).join('')||'<span>采用项目默认规则</span>'}</div><dl><div><dt>本地执行器</dt><dd>${escapeHtml(project.runner_id||'未同步')}</dd></div><div><dt>最近同步</dt><dd>${fmt(project.updated_at)}</dd></div><div><dt>配置来源</dt><dd>本机项目目录 · 只读</dd></div></dl></section></div><section class="project-detail-card"><h3>${editorialIcon('network')}仓库信息 <small>${repositories.length} 个</small></h3><div class="project-repository-list">${repositories.map(([name,url],index)=>`<article><span class="repository-number">${String(index+1).padStart(2,'0')}</span><div><b>${escapeHtml(name)}</b><a href="${escapeHtml(safeRepositoryUrl(url))}" target="_blank" rel="noopener">${escapeHtml(url)} ↗</a></div><span class="repository-branch" title="开发目标分支">${escapeHtml(project.repository_base_branches?.[name]||project.base_branch||'未同步分支')}</span></article>`).join('')||'<p class="muted">尚未同步仓库路径，请等待执行器上线。</p>'}</div></section>`;
}
function renderProjectGuide(){
  const guide=document.querySelector('#project-guide'),list=document.querySelector('#project-guide-list'),count=document.querySelector('#project-guide-count');
  if(!guide||!list||!count)return;
  const projects=state.projects||[];
  count.textContent=String(projects.length).padStart(2,'0');
  const signature=JSON.stringify(projects.map(p=>[p.project_key,p.name,p.routing_title_keywords]));
  if(signature===state.projectGuideSignature)return;
  state.projectGuideSignature=signature;
  list.innerHTML=projects.length?projects.map((p,index)=>{
    const aliases=(p.routing_title_keywords||[]).map(value=>String(value).trim()).filter(Boolean);
    return `<article class="project-guide-item"><span>${String(index+1).padStart(2,'0')}</span><div><strong>${escapeHtml(p.name)}</strong><div class="guide-aliases">${(aliases.length?aliases:[p.name]).map(alias=>`<code>【${escapeHtml(alias)}】</code>`).join('')}</div><a class="qa-guide-link" href="/project-qa?project=${encodeURIComponent(p.project_key)}">${editorialIcon('message')} 问这个项目</a></div></article>`;
  }).join(''):'<div class="project-guide-empty">项目目录正在等待本机执行器同步</div>';
}
function renderAnalytics(){
  if(USER.role!=='admin'||!state.analytics)return;
  const a=state.analytics,o=a.overview||{},trend=a.daily_trend||[],sum=key=>trend.reduce((total,item)=>total+(Number(item[key])||0),0),waiting=(a.status_distribution||[]).find(item=>item.name==='waiting_merge')?.value||0;
  const kpis=[['近 14 天新建',sum('created'),'clipboard'],['近 14 天交付',sum('delivered'),'check'],['运行中',o.active||0,'code'],['等待合并',waiting,'layers']];
  document.querySelector('#analytics-kpis').innerHTML=kpis.map(([label,value,icon],index)=>`<article class="analytics-kpi"><span class="project-symbol tone-${index}">${editorialIcon(icon)}</span><div><span>${label}</span><b>${escapeHtml(value)}<small> 个</small></b></div></article>`).join('');
  renderAnalyticsColumns('#analytics-status',a.status_distribution||[],value=>STATUS[value]||value);
  renderAnalyticsDonut('#analytics-mode',a.mode_distribution||[],value=>MODE[value]?.[0]||value);
  renderAnalyticsDonut('#analytics-requesters',a.requester_distribution||[],value=>value);
  renderAnalyticsTrend(trend);
  document.querySelector('#analytics-projects').innerHTML=`<div class="analytics-project-head"><span>项目</span><span>任务</span><span>交付</span><span>失败</span><span>平均耗时</span></div>${(a.project_distribution||[]).map(item=>`<div class="analytics-project-row"><b>${escapeHtml(item.name)}</b><span>${item.total}</span><span>${item.delivered}</span><span>${item.failed}</span><span>${fmtDuration(item.avg_duration_seconds)}</span></div>`).join('')||'<p class="muted">暂无项目任务数据</p>'}`;
}
const CHART_COLORS=['#48b899','#ff7646','#f4bc59','#62a1bd','#829891','#b8cfa9','#c78e78'];
function renderAnalyticsColumns(selector,items,labeler){
  const el=document.querySelector(selector),max=Math.max(1,...items.map(item=>Number(item.value)||0));
  el.classList.add('status-columns');
  el.innerHTML=items.map((item,index)=>`<div class="status-column"><b>${Number(item.value)||0}</b><i style="height:${Math.max(0,Number(item.value)||0)/max*145}px;background:${CHART_COLORS[index%CHART_COLORS.length]}"></i><span>${escapeHtml(labeler(item.name))}</span></div>`).join('')||'<p class="muted">暂无状态数据</p>';
}
function renderAnalyticsDonut(selector,items,labeler){
  const el=document.querySelector(selector),total=items.reduce((n,item)=>n+(Number(item.value)||0),0);el.classList.add('donut-chart');
  if(!total){el.innerHTML='<p class="muted">暂无分布数据</p>';return}
  let offset=0;const stops=items.map((item,index)=>{const start=offset;offset+=(Number(item.value)||0)/total*100;return `${CHART_COLORS[index%CHART_COLORS.length]} ${start}% ${offset}%`});
  el.innerHTML=`<div class="donut-ring" aria-hidden="true" style="background:conic-gradient(${stops.join(',')})"><span><b>${total}</b><small>任务</small></span></div><ul>${items.map((item,index)=>`<li><i style="background:${CHART_COLORS[index%CHART_COLORS.length]}"></i><span>${escapeHtml(labeler(item.name))}</span><b>${Number(item.value)||0}</b></li>`).join('')}</ul>`;
}
function renderAnalyticsTrend(trend){
  const el=document.querySelector('#analytics-trend');if(!trend.length){el.innerHTML='<p class="muted">暂无近 14 天的任务数据</p>';return}
  const keys=['created','delivered','failed'],names=['新建任务','交付任务','失败任务'],colors=['#ff713d','#42b998','#8199a7'];
  const max=Math.max(1,...trend.flatMap(item=>keys.map(key=>Number(item[key])||0))),ceiling=Math.max(4,Math.ceil(max/4)*4),x=index=>42+index*680/Math.max(1,trend.length-1),y=value=>178-(Number(value)||0)/ceiling*144;
  const guides=Array.from({length:5},(_,i)=>`<line x1="42" y1="${34+i*36}" x2="728" y2="${34+i*36}" stroke="#e2e9e3"/><text x="28" y="${39+i*36}" text-anchor="end">${ceiling*(4-i)/4}</text>`).join('');
  const series=keys.map((key,index)=>`<polyline pathLength="1" points="${trend.map((item,i)=>`${x(i)},${y(item[key])}`).join(' ')}" fill="none" stroke="${colors[index]}" stroke-width="2.5" stroke-linejoin="round"/>${trend.map((item,i)=>`<circle cx="${x(i)}" cy="${y(item[key])}" r="3" fill="${colors[index]}"><title>${escapeHtml(item.day)} · ${names[index]} ${Number(item[key])||0}</title></circle>`).join('')}`).join('');
  el.innerHTML=`<div class="trend-legend">${names.map((name,i)=>`<span><i style="background:${colors[i]}"></i>${name}</span>`).join('')}</div><svg class="trend-line-chart" viewBox="0 0 750 210" role="img" aria-label="近14天任务趋势；下方可展开逐日数据">${guides}${series}${trend.map((item,i)=>i%2===0||i===trend.length-1?`<text x="${x(i)}" y="203" text-anchor="middle">${escapeHtml(String(item.day).slice(5))}</text>`:'').join('')}</svg><details class="chart-source"><summary>查看逐日数据</summary><div>${trend.map(item=>`<p>${escapeHtml(item.day)}：新建 ${Number(item.created)||0} · 交付 ${Number(item.delivered)||0} · 失败 ${Number(item.failed)||0}</p>`).join('')}</div></details>`;
}
function renderAnalyticsBars(selector,items,labeler){const el=document.querySelector(selector);if(!el)return;const max=Math.max(1,...items.map(item=>Number(item.value)||0));el.innerHTML=items.map(item=>`<div class="analytics-bar"><div><span>${escapeHtml(labeler(item.name))}</span><b>${Number(item.value)||0}</b></div><i><em style="width:${(Number(item.value)||0)/max*100}%"></em></i></div>`).join('')||'<p class="muted">暂无数据</p>'}
function renderUsers(){
  const el=document.querySelector('#users-table');
  if(!el)return;
  const value=id=>document.getElementById(id)?.value.trim().toLowerCase()||'';
  const [term,role,active,pat]=['user-search','user-role-filter','user-status-filter','user-pat-filter'].map(value);
  const matches=state.users.filter(u=>
    (!term||[u.username,u.display_name,...u.emails||[u.email]].join(' ').toLowerCase().includes(term))&&
    (!role||u.role===role)&&(!active||String(u.active)===active)&&(!pat||String(!!u.pats?.length)===pat));
  document.querySelector('#user-count').textContent=matches.length+' / '+state.users.length;
  const date=v=>v?new Date(v).toLocaleDateString('zh-CN',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'}).replaceAll('/','-'):'暂无';
  const lines=(a,b)=>'<div class="account-stack"><span>'+a+'</span><small>'+b+'</small></div>';
  el.innerHTML=matches.map(u=>{
    const self=u.id===USER.id;
    const avatar='<span class="account-avatar">'+escapeHtml((u.display_name||u.username).slice(0,1))+'</span>';
    const name=lines('<b>'+escapeHtml(u.display_name)+'</b>',escapeHtml(u.username)+(self?' · 本人':''));
    const status='<span class="status-dot" data-status="'+(u.active?'delivered':'cancelled')+'">'+(u.active?'启用':'停用')+'</span>';
    const emails=(u.emails||[u.email]).map(v=>'<div>'+escapeHtml(v)+'</div>').join('');
    const masks=(u.pats||[]).map(p=>lines('<code>'+escapeHtml(p.masked)+'</code>',date(p.updated_at))).join('')||'<span class="muted">未配置</span>';
    const id=Number(u.id);
    if (phoneView) return MobileModules.userRow(u, {avatar,name,status,emails,masks,date,self});
    return '<tr><td><div class="account-name">'+avatar+name+'</div></td>'+
      '<td>'+lines(u.role==='admin'?'管理员':'项目经理',status)+'</td>'+
      '<td class="account-emails">'+emails+'</td><td>'+masks+'</td>'+
      '<td>'+(u.role==='admin'||u.qa_local_access?'允许':'未开放')+'</td>'+
      '<td class="account-number">'+Number(u.delivered||0)+' / '+Number(u.tasks||0)+'</td>'+
      '<td class="account-number">'+Number(u.stories||0)+'</td>'+
      '<td>'+lines(date(u.last_request_at),date(u.created_at))+'</td>'+
      '<td><div class="row-actions"><button class="text-action edit-user" data-id="'+id+'">编辑</button>'+
      (self?'':'<button class="text-action" data-manage-rights="'+id+'">权限</button>')+
      '<button class="text-action toggle-user '+(u.active?'danger':'success')+'" data-id="'+id+'" '+(self?'disabled title="不能停用当前账号"':'')+'>'+(u.active?'禁用':'启用')+'</button></div></td></tr>';
  }).join('')||'<tr><td colspan="9" class="user-none">没有符合条件的账号</td></tr>';
  el.querySelectorAll('.edit-user').forEach(btn=>btn.onclick=()=>openUser(state.users.find(u=>u.id===Number(btn.dataset.id))));
  el.querySelectorAll('.toggle-user').forEach(btn=>btn.onclick=()=>toggleUser(state.users.find(u=>u.id===Number(btn.dataset.id))));
}
document.querySelectorAll('.user-filters input,.user-filters select').forEach(x=>x.addEventListener('input',renderUsers));
document.querySelector('#clear-user-filters')?.addEventListener('click',()=>{
  document.querySelectorAll('.user-filters input,.user-filters select').forEach(x=>x.value='');renderUsers();
});
document.addEventListener('autodev:pat-changed',()=>{
  if(document.body.dataset.view==='users')readUsers().then(renderUsers).catch(err=>toast(err.message));
});
function renderRequestEmailOptions(reset=true){const el=document.querySelector('#request-email-options');if(!el)return;const checked=reset?new Set(USER.emails||[]):new Set([...el.querySelectorAll('input:checked')].map(x=>x.value)),seen=new Set();const groups=(state.notificationUsers||[]).map(user=>{const own=Number(user.id)===Number(USER.id),emails=(user.emails||[]).filter(email=>{const key=String(email).toLowerCase();if(seen.has(key))return false;seen.add(key);return true});if(!emails.length)return '';return `<section class="recipient-group ${own?'current':''}"><header><span>${own?'当前账号':'项目经理'}</span><b>${escapeHtml(user.display_name)}</b><small>@${escapeHtml(user.username)}</small></header><div class="recipient-emails">${emails.map((email,index)=>`<label class="mail-choice"><input type="checkbox" name="notification_emails" value="${escapeHtml(email)}" ${(reset?own:checked.has(email))?'checked':''}><span><b>${escapeHtml(email)}</b><small>${index===0?'主邮箱':'备用邮箱'}</small></span><i>✓</i></label>`).join('')}</div></section>`}).join('');el.innerHTML=groups||'<div class="mail-empty">当前没有可选择的通知邮箱，请联系管理员。</div>'}

async function waitForRouting(intakeId,onUpdate=null){
  for(let attempt=0;attempt<120;attempt+=1){
    const intake=(await api(`/api/intakes/${intakeId}`)).intake;
    if(onUpdate)onUpdate(intake);
    if(intake.status==='routed')return intake;
    if(intake.status==='failed')throw new Error(intake.error_message||'未能自动识别该需求所属项目');
    await delay(1000);
  }
  return null;
}

function addOptimisticIntake(intakeId,workItemId,runnerOnline=true,deliveryOptions=['auto_release'],taskType='development'){
  const now=new Date().toISOString();
  const analysis=taskType==='analysis',intake={id:intakeId,intake_id:intakeId,record_type:'intake',work_item_id:workItemId,title:analysis?'正在读取 TFS 问题并识别分析项目…':'正在读取 TFS 需求并识别项目…',project_name:'项目识别中',requester_name:USER.display_name,delivery_mode:'routing',task_type:taskType,delivery_options:deliveryOptions,status:runnerOnline?'routing':'waiting_runner',runner_online:runnerOnline,current_activity:runnerOnline?(analysis?'分析任务已提交，等待执行器扫描':'任务已提交，等待执行器扫描'):'执行器当前离线。任务已登记，待执行器上线后继续',created_at:now,updated_at:now,completed_at:null,duration_seconds:null,artifacts:[]};
  state.dashboard.active=[intake,...state.dashboard.active.filter(item=>item.id!==intakeId)];
  state.dashboard.recent=[intake,...state.dashboard.recent.filter(item=>item.id!==intakeId)].slice(0,40);
  const countKey=runnerOnline?'routing':'waiting_runner';state.dashboard.counts[countKey]=(state.dashboard.counts[countKey]||0)+1;
  if(state.dashboard.stats){state.dashboard.stats.total=(state.dashboard.stats.total||0)+1;state.dashboard.stats.today_total=(state.dashboard.stats.today_total||0)+1;state.dashboard.stats.running=(state.dashboard.stats.running||0)+1}

  switchView('dashboard');renderDashboard();
}

function showDetailDrawer(){TaskDialog.open();document.querySelector('#detail-backdrop').hidden=false;document.querySelector('#detail-drawer').classList.add('open');document.querySelector('#detail-drawer').setAttribute('aria-hidden','false')}
function renderRoutingState(intakeId,workItemId,status='routing',message='',taskType='development',stageTimings={}){
  if(state.selectedIntake!==intakeId)return;
  const offline=status==='waiting_runner',analysis=taskType==='analysis';
  const record={work_item_id:workItemId};
  const head=`<div class="detail-head routing-head"><p class="detail-caption">任务详情 <small>RUN / ${escapeHtml(intakeId.slice(0,8))}</small></p><h2>${tfsLink(record,`#${workItemId}`)} <span>${offline?'等待执行器上线':`正在识别${analysis?'分析':'研发'}项目`}</span><i class="status-dot" data-status="${offline?'queued':'developing'}">${offline?'已进入安全队列':'识别中'}</i></h2><div class="detail-meta"><span>${editorialIcon('cube')}所属项目 <b>待识别</b></span><span>${analysis?'问题分析':'自主研发'}</span><span>任务已成功发起</span></div></div>`;
  const note=escapeHtml(message||(offline?`任务不会丢失，执行器上线后会自动领取并继续${analysis?'分析':'研发'}。`:`系统会自动识别所属项目与${analysis?'分析范围':'交付策略'}，识别完成后此处直接切换为任务详情。`));
  const overview=`<section class="routing-summary"><div class="routing-summary-icon">${editorialIcon(offline?'clock':'network')}</div><div><h3>${offline?'已进入安全队列':'正在识别项目'}</h3><p>${note}</p><ol class="routing-steps"><li data-state="done"><i>✓</i><b>已提交</b><small>任务已保存</small></li><li data-state="${offline?'active':'done'}"><i>${offline?'2':'✓'}</i><b>等待执行器</b><small>${offline?'上线后自动继续':'执行器已领取'}</small></li><li data-state="${offline?'pending':'active'}"><i>3</i><b>识别项目</b><small>${offline?'等待执行器上线':'读取需求与项目规则'}</small></li></ol></div></section><div class="routing-facts"><section><h3>任务信息</h3><p>TFS #${workItemId}</p><p>${analysis?'问题分析':'自主研发'} · 项目识别完成后显示交付策略</p></section><section><h3>项目识别依据</h3><p>使用需求标题、内容和项目别名确认范围，不会在识别前启动业务代码修改。</p></section></div>`;
  const phases=TaskWorkflow.stages({record_type:'intake',status:offline?'waiting_runner':'routing',task_type:taskType,task_trace:{stage_timings:stageTimings}});
  document.querySelector('#detail-content').innerHTML=TaskDialog.render(`intake-${intakeId}`,head,[['intake','识别需求',overview]],phases,'intake');
  TaskDialog.bind();
}
async function openRoutingDetail(intakeId,workItemId,initialStatus='routing',taskType='development'){
  detailGeneration+=1;detailPending=false;LoadingUI.cancel('#detail-content');
  state.selectedIntake=intakeId;state.selectedRequest=null;state.selectedTerminal=false;
  const generation=++state.routingGeneration;
  showDetailDrawer();renderRoutingState(intakeId,workItemId,initialStatus,'',taskType);
  try{
    const routed=await waitForRouting(intakeId,intake=>renderRoutingState(intakeId,workItemId,intake.display_status,intake.display_message,intake.task_type||taskType,intake.stage_timings));
    if(generation!==state.routingGeneration||state.selectedIntake!==intakeId)return;
    const requestId=routed?.result_request_id;
    if(requestId){state.selectedIntake=null;const analysis=(routed.task_type||taskType)==='analysis';toast(routed.joint?`已归类为 ${routed.children.length} 个项目，联合${analysis?'分析':'研发'}已启动`:`项目已识别，${analysis?'问题分析':'研发'}任务进入队列`);await refresh();await openDetail(requestId)}
    else document.querySelector('#detail-content').innerHTML='<div class="error-box">任务仍在后台排队，请稍后从任务总览中查看。</div>';
  }catch(err){
    if(generation!==state.routingGeneration)return;
    const record={work_item_id:workItemId};
    document.querySelector('#detail-content').innerHTML=`<div class="detail-head"><p class="eyebrow">识别失败 / ROUTING FAILED</p><h2>${tfsLink(record,`#${workItemId}`)} · 项目识别失败</h2></div><div class="error-box">${escapeHtml(err.message)}</div><div class="detail-actions"><button class="btn btn-secondary" id="retry-new-run">重新发起</button></div>`;
    document.querySelector('#retry-new-run')?.addEventListener('click',()=>{closeDetail();openRequestModal(taskType)});
  }
}
async function openDetail(id,stage=null){
  window.ProjectLearning?.willOpenRequest(id);state.routingGeneration+=1;state.selectedIntake=null;state.selectedRequest=id;state.selectedTerminal=false;
  showDetailDrawer();
  await refreshDetail(id);
  if(state.selectedRequest===id&&stage){
    TaskDialog.select(stage,true);
  }
}
async function refreshDetail(id,silent=false){
  if(silent&&detailPending)return;
  const generation=++detailGeneration;detailPending=true;
  const loader=silent?null:LoadingUI.begin('#detail-content',{kind:'detail',label:'正在打开任务详情'});
  const drawer=document.querySelector('#detail-drawer'),content=drawer.querySelector('#detail-content');
  const eventList=content.querySelector('.event-list');
  const contentScroll=silent?content.scrollTop:0,eventScroll=silent&&eventList?eventList.scrollTop:0;
  try{
    const d=(await api(`/api/requests/${id}`)).request;if(state.selectedRequest!==id||generation!==detailGeneration)return;
    const active=document.activeElement,continuationFocused=silent&&active?.id==='continuation-prompt';
    const focusedTab=silent&&active?.dataset?.taskTab;
    const focusedAction=silent&&active?.dataset?.taskAction;
    const focusedDisclosure=silent&&active?.matches?.('details[data-task-disclosure] > summary')&&active.parentElement.dataset.taskDisclosure;
    const learningFocused=silent&&active?.closest?.('.request-learning-panel');
    const supplementFocused=silent&&active?.matches?.('.supplement-answer');
    const followupFocused=silent&&active?.id==='followup-question';
    const supplementDrafts=silent?[...drawer.querySelectorAll('#supplement-form .supplement-answer')].map(input=>({id:input.dataset.id,value:input.value})):[];
    const selectionStart=continuationFocused||learningFocused||supplementFocused||followupFocused?active.selectionStart:null,selectionEnd=continuationFocused||learningFocused||supplementFocused||followupFocused?active.selectionEnd:null,textareaScroll=continuationFocused||learningFocused||supplementFocused||followupFocused?active.scrollTop:0;
    renderDetail(d);
    if(!silent)content.scrollTop=0;
    supplementDrafts.forEach(draft=>{const input=drawer.querySelector(`.supplement-answer[data-id="${CSS.escape(draft.id)}"]`);if(input)input.value=draft.value;});
    LoadingUI.cancel('#detail-content');
    if(silent)requestAnimationFrame(()=>{
      if(generation!==detailGeneration||state.selectedRequest!==id)return;
      content.scrollTop=contentScroll;
      const refreshedEvents=document.querySelector('#detail-content .event-list');if(refreshedEvents)refreshedEvents.scrollTop=eventScroll;
      const prompt=continuationFocused?document.querySelector('#continuation-prompt'):followupFocused?drawer.querySelector('#followup-question'):supplementFocused?drawer.querySelector(`.supplement-answer[data-id="${CSS.escape(active.dataset.id)}"]`):learningFocused&&active.isConnected?active:null;
      if(prompt){prompt.focus({preventScroll:true});if(selectionStart!==null&&typeof prompt.setSelectionRange==='function')prompt.setSelectionRange(selectionStart,selectionEnd);prompt.scrollTop=textareaScroll;}
      else if(focusedTab)document.querySelector(`[data-task-tab="${focusedTab}"]`)?.focus({preventScroll:true});
      else if(focusedAction)drawer.querySelector(`[data-task-action="${CSS.escape(focusedAction)}"]`)?.focus({preventScroll:true});
      else if(focusedDisclosure)drawer.querySelector(`[data-task-disclosure="${CSS.escape(focusedDisclosure)}"] > summary`)?.focus({preventScroll:true});
    });
  }catch(e){if(!silent&&generation===detailGeneration&&state.selectedRequest===id)loader.fail(e,()=>openDetail(id));}
  finally{if(generation===detailGeneration)detailPending=false;}
}
function renderAnalysisPanel(d){
  const result=d.analysis_result&&typeof d.analysis_result==='object'?d.analysis_result:{},hasResult=Object.keys(result).length>0;
  if(!isAnalysisTask(d)||!hasResult)return '';
  const confidence={high:['高可信','high'],medium:['中可信','medium'],low:['低可信','low']}[result.confidence]||['待确认','low'];
  const evidence=(result.evidence||[]).map((item,index)=>`<article class="analysis-evidence"><span>${String(index+1).padStart(2,'0')}</span><div><b>${escapeHtml(item.source||item.kind||'证据')}</b><small>${escapeHtml(({code:'代码',database:'数据库',log:'日志',tfs:'TFS',configuration:'配置',inference:'推断'})[item.kind]||item.kind||'证据')}</small><p>${escapeHtml(engineText(item.detail||'—'))}</p></div></article>`).join('')||'<p class="muted">暂无可复核证据。</p>';
  const list=(values,empty='无')=>(values||[]).length?`<ul>${values.map(item=>`<li>${escapeHtml(engineText(item))}</li>`).join('')}</ul>`:`<p class="muted">${empty}</p>`;
  return `<section class="analysis-report-panel"><header><div><p class="eyebrow">问题分析报告 / ROOT CAUSE REPORT</p><h3>${escapeHtml(engineText(result.summary||d.result_summary||'问题分析已完成'))}</h3></div><div class="analysis-verdicts"><span data-confidence="${escapeHtml(result.confidence||'low')}">${confidence[0]}</span><span>${result.is_data_issue?'数据问题':'非数据问题'}</span><span>${result.code_change_needed?'建议转研发':'无需代码改造'}</span></div></header><div class="root-cause-card"><span>ROOT CAUSE</span><b>根本原因</b><p>${escapeHtml(engineText(result.root_cause||'尚未形成唯一根因'))}</p></div><div class="analysis-grid"><div class="analysis-column evidence-column"><h4>证据链 <small>EVIDENCE</small></h4>${evidence}</div><div class="analysis-column"><h4>建议动作 <small>NEXT ACTIONS</small></h4>${list(result.recommended_actions,'暂无后续动作')}<h4>影响范围 <small>IMPACT</small></h4>${list(result.affected_scope,'暂无明确影响范围')}<h4>数据库核验 <small>DATABASE</small></h4>${list(result.database_operations,'未执行数据库核验')}</div></div>${(result.risks||[]).length?`<div class="analysis-risks"><b>分析限制与风险</b>${list(result.risks)}</div>`:''}</section>`;
}
function renderGovernancePanel(d){
  const history=Array.isArray(d.history_context)?d.history_context:[],ledger=Array.isArray(d.acceptance_ledger)?d.acceptance_ledger:[],gate=d.quality_gate_result&&typeof d.quality_gate_result==='object'?d.quality_gate_result:{},checks=Array.isArray(gate.checks)?gate.checks:[],analysis=d.analysis_result&&typeof d.analysis_result==='object'?d.analysis_result:{},invariants=Array.isArray(gate.business_invariants)?gate.business_invariants:(Array.isArray(analysis.business_invariants)?analysis.business_invariants:[]),conflicts=Array.isArray(analysis.historical_conflicts)?analysis.historical_conflicts:[];
  if(!history.length&&!ledger.length&&!checks.length&&!invariants.length&&!conflicts.length&&!analysis.environment)return '';
  const historyCards=history.slice(0,6).map((item,index)=>`<article class="governance-history"><span>${String(index+1).padStart(2,'0')}</span><div><b>${escapeHtml(item.task_type==='analysis'?'问题分析':'自主研发')} · ${escapeHtml(STATUS[item.status]||ANALYSIS_STATUS[item.status]||item.status||'—')}</b><p>${escapeHtml(engineText(item.result_summary||'暂无结论摘要'))}</p><small>${escapeHtml(item.id||'')} ${item.pr_url?` · PR #${escapeHtml(item.pr_id||'—')}`:''}</small></div></article>`).join('');
  const ledgerCards=ledger.map(item=>`<article class="acceptance-ledger-item" data-status="${escapeHtml(item.status||'partial')}"><header><span>${escapeHtml(item.id||'AC')}</span><b>${escapeHtml(item.status==='completed'?'已完成':item.status==='not_applicable'?'不适用':item.status==='blocked'?'阻塞':'部分完成')}</b></header><h4>${escapeHtml(engineText(item.criterion||'未命名验收项'))}</h4><p>${(item.files||[]).length?escapeHtml(item.files.join(' · ')):'未登记文件'}</p><small>${(item.tests||item.evidence||[]).slice(0,2).map(value=>escapeHtml(engineText(value))).join(' / ')||'未登记测试证据'}</small></article>`).join('');
  const gateRows=checks.map(item=>`<article class="quality-check" data-status="${escapeHtml(item.status||'warning')}"><i></i><div><b>${escapeHtml(item.name||item.id||'质量检查')}</b><p>${escapeHtml(engineText(item.detail||'—'))}</p></div><span>${escapeHtml(item.status==='passed'?'通过':item.status==='blocked'?'阻断':'提醒')}</span></article>`).join('');
  const invariantRows=invariants.map(item=>`<article class="invariant-row" data-status="${escapeHtml(item.status||'unverified')}"><b>${escapeHtml(item.name||'业务不变量')}</b><span>${escapeHtml(item.status==='verified'?'已验证':item.status==='not_applicable'?'不适用':'未验证')}</span><p>期望 ${escapeHtml(engineText(item.expected||'—'))} · 实际 ${escapeHtml(engineText(item.actual||'—'))}</p><small>${escapeHtml(engineText(item.evidence||item.source||'未提供证据'))}</small></article>`).join('');
  const environment=analysis.environment||{},environmentCard=Object.keys(environment).length?`<article class="analysis-environment"><span>ENVIRONMENT</span><b>${escapeHtml(environment.label||'未标注环境')}</b><p>${escapeHtml(engineText(environment.data_source||'未标注数据源'))}</p><small>${escapeHtml(environment.observed_at||'未标注观察时间')} · ${environment.verified?'已验证':'未验证'}</small></article>`:'';
  const conflictCards=conflicts.map(item=>`<article class="history-conflict"><b>历史结论差异 · ${escapeHtml(item.request_id||'未知任务')}</b><p>${escapeHtml(engineText(item.conflict||'—'))}</p><small>${escapeHtml(engineText(item.resolution||item.evidence||'尚未说明取舍依据'))}</small></article>`).join('');
  return `<section class="governance-panel"><header><div><p class="eyebrow">研发治理 / DELIVERY ASSURANCE</p><h3>经验门禁与可回滚证据</h3></div><span data-status="${escapeHtml(gate.status||'pending')}">${escapeHtml(gate.status==='passed'?'门禁通过':gate.status==='blocked'?'门禁阻断':gate.status==='warning'?'有提醒':'采集中')}</span></header>${environmentCard}${conflictCards?`<div class="governance-block"><h4>历史结论差异 <small>CONTRADICTIONS</small></h4>${conflictCards}</div>`:''}${historyCards?`<div class="governance-block"><h4>同需求历史 <small>HISTORY REUSE</small></h4><div class="governance-history-grid">${historyCards}</div></div>`:''}${ledgerCards?`<div class="governance-block"><h4>验收项账本 <small>ACCEPTANCE LEDGER</small></h4><div class="acceptance-ledger-grid">${ledgerCards}</div></div>`:''}${invariantRows?`<div class="governance-block"><h4>业务数据不变量 <small>DATA INVARIANTS</small></h4>${invariantRows}</div>`:''}${gateRows?`<div class="governance-block"><h4>自动质量门禁 <small>QUALITY GATES</small></h4>${gateRows}</div>`:''}</section>`;
}
function taskDisclosure(label, body, id, value = '') {
  if (!body) return '';
  return `<details class="workflow-disclosure" data-task-disclosure="${id}">
    <summary><b>${escapeHtml(label)}</b>${value ? `<span>${escapeHtml(value)}</span>` : ''}</summary>
    <div class="workflow-fold-body">${body}</div>
  </details>`;
}

function taskReceipt(event) {
  return event?.message ? `<div class="workflow-receipt"><p>${escapeHtml(event.message)}</p><time>${fmt(event.at)}</time></div>` : '';
}

function renderSonarRepairs(attempts){
  if(!attempts?.length)return '';
  const labels={started:'修复中',validated:'本地验证通过',submitted:'已推送复验',retry:'等待自动重试',needs_review:'修复待核对',merged:'已合并'};
  const body=attempts.map(item=>{
    const latest=item.timeline.at(-1);
    const title=`PR #${item.pr_id} · 第 ${item.attempt} 次 · ${labels[latest?.status]||'已记录'}`;
    const facts=[item.repository,item.build_id&&`Build #${item.build_id}`, ...(item.rules||[])].filter(Boolean).join(' · ');
    const receipts=item.timeline.map(entry=>taskReceipt(entry)).join('');
    return `<details class="sonar-repair-entry"><summary>${escapeHtml(title)}<small>${fmt(latest?.at)}</small></summary>
      <p>${escapeHtml(facts)}</p>${item.diagnostics?`<pre class="workflow-error-log">${escapeHtml(item.diagnostics)}</pre>`:''}
      ${receipts}${latest?.commit?`<code>${escapeHtml(latest.commit)}</code>`:''}</details>`;
  }).join('');
  return taskDisclosure('Sonar 自动修复记录',body,'sonar-repairs',`${attempts.length} 次`);
}

function renderStageOutput(d,node){
  const prefixes={
    intake:/^(request\.created|runner\.claimed|tfs\.(validated|attachments_))/,
    requirement:/^(workspace\.|development\.requirements)/,
    development:/^(development\.|devcore\.reply|devcore\.summary|pr\.java)/,
    submit:/^(git\.|verification\.|pr\.created)/,
    merge:/^pr\./,release:/^(build\.|release\.)/,deploy:/^deployment\./,
    delivery:/^(delivery\.|mail\.|tfs\.delivery)/,
  };
  const stepCodes={intake:'validate',requirement:'prepare',development:'develop',submit:'submit',release:'release',delivery:'deliver'};
  const rows=(d.events||[]).filter(event=>{
    if(event.event_type==='build.output'&&node.active&&['submit','release','merge'].includes(node.id))return true;
    if(prefixes[node.id]?.test(event.event_type))return true;
    if(event.event_type!=='task.step'||!stepCodes[node.id])return false;
    try{
      const meta=typeof event.metadata==='string'?JSON.parse(event.metadata):event.metadata;
      return meta?.step===stepCodes[node.id];
    }catch{return false;}
  });
  if(!rows.length)return '';
  const entries=rows.map(event=>taskReceipt({message:event.message,at:event.created_at})).join('');
  return taskDisclosure('阶段输出',entries,`stage-output-${node.id}`,`${rows.length} 条`);
}

function mergeScreenshots(artifacts) {
  const gallery = artifacts.filter(isMergeScreenshot).map(artifact => {
    const name = escapeHtml(artifact.name);
    const previewUrl = escapeHtml(artifactPreviewUrl(artifact));
    const downloadUrl = escapeHtml(artifactOpenUrl(artifact));
    const repository = escapeHtml(artifactRepository(artifact));
    return `<article class="merge-screenshot-card">
      <button type="button" class="merge-screenshot-preview artifact-preview-trigger" data-preview-url="${previewUrl}"
        data-download-url="${downloadUrl}" data-preview-title="${name}" data-preview-repository="${repository}">
        <span class="screenshot-frame"><img src="${previewUrl}" alt="${name}" loading="lazy" decoding="async"></span>
        <span class="screenshot-meta"><b>${repository}</b><small>PR #${escapeHtml(artifactPrNumber(artifact))}</small></span>
      </button>
      <a class="merge-screenshot-download" href="${downloadUrl}" target="_blank" rel="noopener" download>下载截图 ↘</a>
    </article>`;
  }).join('');
  return gallery ? `<div class="merge-screenshot-grid">${gallery}</div>` : '';
}

function taskRepositoryList(repositories, mode) {
  return repositories.map(repo => {
    const name = escapeHtml(repo.name || repo.repository_short_name || 'Git 仓库');
    const hash = mode === 'merge' ? repo.merge_commit : repo.commit_hash;
    if (!hash) return '';
    const branches = [repo.branch,repo.base_branch].filter(Boolean).map(escapeHtml).join(' → ');
    return `<article class="workflow-repo-line"><div><b>${name}</b><code title="${escapeHtml(hash)}">${escapeHtml(hash.slice(0,12))}</code></div>
      ${branches?`<small>${branches}</small>`:''}</article>`;
  }).join('');
}

function renderCompletionItems(detail) {
  const ledger = Array.isArray(detail.acceptance_ledger) ? detail.acceptance_ledger : [];
  const human = detail.acceptance_progress?.items || [];
  const manual = {passed:'人工通过',failed:'人工未通过',unverified:'待人工验证'};
  const implementation = {completed:'已实现',partial:'部分完成',blocked:'受阻',not_applicable:'不适用'};
  if (!ledger.length && !human.length) return '';
  const base = human.length ? human : ledger;
  const hasChangedFiles = TaskWorkflow.counts(detail).files > 0;
  return `<ol class="workflow-evidence">${base.map(item => {
    const checks = [...new Set([...(item.tests || []), ...(item.evidence || [])])].filter(Boolean);
    const first = checks[0];
    const more = checks.slice(1).map(check=>`<li>${escapeHtml(check)}</li>`).join('');
    const receipt = hasChangedFiles && item.files?.length ? `<button type="button" class="text-button" data-task-switch="development" data-task-expand="changed-files">核对改动文件 →</button>` : '';
    const development = implementation[item.development_status || item.status];
    const feedback = detail.status === 'delivered' ? (manual[item.human_status] || manual.unverified) : '';
    return `<li><div class="workflow-evidence-head"><b>${escapeHtml(item.criterion)}</b>
       <div class="workflow-evidence-status">${development?`<span>${development}</span>`:''}${feedback?`<span data-result="${escapeHtml(item.human_status || '')}">${feedback}</span>`:''}</div></div>
       ${first ? `<p>${escapeHtml(first)}</p>` : ''}
       ${taskDisclosure('验证证据', more ? `<ul>${more}</ul>` : '', `evidence-${escapeHtml(item.id)}`)}
       ${receipt}</li>`;
  }).join('')}</ol>`;
}

const TASK_BRIEF_LIMIT = 120;

function businessLogicAction(detail) {
  if (!detail.can_generate_business_logic) return '';
  const job=detail.business_logic_diagram||{};
  if (job.status==='completed' && job.artifact_id) {
    return `<button class="btn btn-secondary artifact-preview-trigger" type="button" aria-haspopup="dialog" ${diagramPreviewAttributes(job.artifact_id,job.explanation)}>查看业务逻辑图</button>`;
  }
  const busy=['queued','running'].includes(job.status);
  const label=job.status==='failed'?'重新生成业务逻辑图':job.status==='queued'?'业务逻辑图已排队':busy?'正在生成业务逻辑图':'生成业务逻辑图';
  return `<button class="btn btn-secondary" type="button" data-business-logic-request ${busy?'disabled aria-busy="true"':''}>${label}</button>`;
}

function businessLogicExplanation(job) {
  if (!job) return '';
  if (job.status==='failed') return `<p class="workflow-diagram-message" role="status">${escapeHtml(job.error_message||'业务逻辑图生成失败，可重新生成。')}</p>`;
  if (job.status!=='completed') return '';
  const failed=['failed','uncertain'].includes(job.mail_status);
  return `<div class="workflow-diagram-description"><b>业务逻辑说明</b><p>${escapeHtml(job.explanation)}</p>
    ${failed?`<div class="workflow-diagram-mail"><span role="status">${escapeHtml(job.mail_error||'邮件通知未完成')}</span><button type="button" class="btn btn-secondary" data-business-logic-request="mail">重发邮件</button></div>`:''}</div>`;
}

function bindBusinessLogicActions(detail) {
  document.querySelectorAll('#detail-content [data-business-logic-request]:not([disabled])').forEach(button=>{
    button.onclick=async ()=>{
      button.disabled=true;
      const retryMail=button.dataset.businessLogicRequest==='mail';
      try {
        await api(`/api/requests/${encodeURIComponent(detail.id)}/business-logic-diagram`,
          {method:'POST',body:JSON.stringify({retry_mail:retryMail})});
        if (state.selectedRequest===detail.id) {
          state.selectedTerminal=false;
          await refreshDetail(detail.id,true);
          toast(retryMail?'邮件已排队':'业务逻辑图已排队');
        }
      } catch(error) {
        if (state.selectedRequest===detail.id) toast(error.message);
      } finally { button.disabled=false; }
    };
  });
}

function renderTaskBrief(detail, note, {analysis, isDelivered, isJoint, current, artifactCount, services}) {
  const status = detail.display_status || detail.status;
  const attention = ['failed','rejected','waiting_approval','waiting_input','runner_disconnected','waiting_stage_recovery'].includes(status);
  const title = isDelivered
    ? (analysis ? '分析结论' : isJoint ? '当前项目交付摘要' : '交付摘要')
    : attention ? '当前待处理' : '任务进展';
  const fact = (label, value, phase, expand = '') => `<button type="button" class="workflow-brief-fact"
    data-task-switch="${phase}" ${expand?`data-task-expand="${expand}"`:''}>
    <span><small>${escapeHtml(label)}</small><b>${escapeHtml(value)}</b></span>${editorialIcon('arrow-right')}
  </button>`;
  const changes = TaskWorkflow.counts(detail);
  const verified = services.filter(service=>service.readiness_status==='verified').length;
  const deploymentLabel = verified&&verified===services.length
    ?`${verified} 个已验证`
    :`${services.length} 个入口${verified?` · ${verified} 个已验证`:''}`;
  const acceptance = detail.acceptance_progress || {};
  const verdict = TaskWorkflow.ACCEPTANCE[acceptance.status] || '待验收';
  const acceptanceCount = acceptance.summary || {};
  const completedChecks = acceptanceCount.passed ? ` · ${acceptanceCount.passed}/${acceptanceCount.total} 项` : '';
  const facts = [
    !isDelivered&&current?fact('当前节点',current.label,current.id):'',
    changes.files?fact('实际改动',`${changes.repos} 个仓库 · ${changes.files} 个文件`,'development','changed-files'):'',
    artifactCount?fact(analysis?'分析报告':'交付产物',`${artifactCount} 项可查看`,'delivery'):'',
    services.length?fact('部署入口',deploymentLabel,'deploy'):'',
    isDelivered?fact('人工验收',verdict+completedChecks,'acceptance'):'',
  ].join('');
  const next = detail.handoff;
  const showNext = next && next.lane !== 'executing';
  const diagramAction = businessLogicAction(detail);
  const target = next?.stage || current?.id;
  const actionFocus = next?.label === '查看异常' ? 'data-task-expand="failure-detail"'
    : next?.label === '补充信息' ? 'data-focus-supplement' : '';
  const actionAttributes=next?.operation?`data-stage-recovery="${escapeHtml(next.operation)}"`:
    `data-task-switch="${escapeHtml(target||'')}" ${actionFocus}`;
  return `<section class="workflow-brief" data-tone="${isDelivered?'delivered':attention?'attention':'progress'}" aria-labelledby="task-brief-title">
    <div class="workflow-brief-main">
      ${isDelivered?TaskWorkflow.asset('delivery-parcel',42):''}
      <div class="workflow-brief-copy">
        <h3 id="task-brief-title">${title}</h3>
        ${note?`<p>${escapeHtml(TaskWorkflow.concise(note,TASK_BRIEF_LIMIT))}</p>`:''}
        ${note.length>TASK_BRIEF_LIMIT?`<button class="text-button" type="button" data-task-switch="overview" data-task-expand="full-summary">查看完整总结 →</button>`:''}
      </div>
    </div>
    ${facts?`<div class="workflow-brief-facts">${facts}</div>`:''}
    ${showNext||diagramAction?`<div class="workflow-next-action"><div>
        <b>${escapeHtml(detail.status_label||taskStatus(detail))}</b>
        ${showNext?`<span>处理人 ${escapeHtml(next.actor)}${next.confirmed_at?` · 最近确认 ${fmtStepTime(next.confirmed_at)}`:''}</span>`:''}
      </div><div class="workflow-brief-actions">${diagramAction}${showNext&&(target||next.operation)?`<button type="button" class="btn btn-primary" ${actionAttributes}>${escapeHtml(next.label)} ${editorialIcon('arrow-right')}</button>`:''}</div></div>`:''}
  </section>`;
}

let displayedDetail = null;
function loadTaskStage(stage) {
  const detail = displayedDetail;
  if (!detail || !state.selectedRequest) return;
  if (stage === 'acceptance') window.ProjectLearning?.renderRequest(detail);
  if (stage === 'followup') {
    window.RequestFollowups?.mount(detail, {actorId: USER.id, onOverview: () => {
      TaskDialog.select(document.querySelector('#task-tab-overview') ? 'overview' : 'delivery', true);
    }});
  }
}
document.addEventListener('autodev:task-stage', event => loadTaskStage(event.detail.stage));

function renderDetail(d){
  displayedDetail=d;
  const jointChildren=Array.isArray(d.joint_children)?d.joint_children:[];
  const isJoint=jointChildren.length>1, jointStatus=d.joint_status||d.status;
  const analysis=isAnalysisTask(d);
  const isDelivered=d.status==='delivered';
  const controlBusy=(d.controls||[]).some(control=>['pending','running','waiting_merge'].includes(control.status));
  const diagram=d.business_logic_diagram||{};
  const diagramBusy=['queued','running'].includes(diagram.status)||['queued','claimed','sending'].includes(diagram.mail_status);
  state.selectedTerminal=!controlBusy&&!diagramBusy&&(TERMINAL.has(jointStatus)||jointStatus==='waiting_input');
  if(d.status!=='waiting_approval')state.continuationDrafts.delete(d.id);

  const phases=TaskWorkflow.stages(d), selected=TaskWorkflow.currentStage(d);
  const events=d.task_trace?.milestones||{}, release=d.task_trace?.release||{};
  const repositories=Array.isArray(d.repository_states)?d.repository_states:[];
  const deliveryArtifacts=visibleArtifacts(d.artifacts,d.delivery_mode,d.delivery_options);
  const services=(Array.isArray(d.deployment_services)?d.deployment_services:[])
    .filter(service=>window.AutoDevDeploymentLinks?.safeUrl(service?.url));
  const deploymentServices=window.AutoDevDeploymentLinks?.section(services)||'';
  const reportSync=analysis&&d.current_step==='deliver'&&deliveryArtifacts.some(isAnalysisReport)&&['failed','waiting_analysis_sync'].includes(d.status);
  const recovery=d.stage_recovery;
  const retry=d.can_manage_request!==false&&!isJoint&&!recovery&&(d.status==='failed'||reportSync)?`<button type="button" class="btn btn-secondary" id="retry-run">${reportSync?'重试报告同步':'重新发起'}</button>`:'';
  const continuation=USER.role==='admin'&&(d.status==='waiting_approval'||d.can_continue_in_place)?renderContinuationPanel(d):'';
  const supplement=d.can_manage_request!==false&&d.status==='waiting_input'?renderSupplementPanel(d):'';
  const blocker=d.status==='waiting_approval'?renderBlockerSummary(d):'';
  const failureMessage = d.error_message || (d.status === 'failed'
    ? (d.steps||[]).find(step=>step.status==='failed' && step.message)?.message || '任务未保存详细异常信息。' : '');
  const failure=failureMessage&&!['waiting_approval','waiting_input'].includes(d.status)?taskDisclosure('展开技术详情',
    `<pre class="workflow-error-log">${escapeHtml(engineText(failureMessage))}</pre>`,'failure-detail'):'';
  const actions=TaskActions.render(d);
  const live=d.status==='developing'?'<button type="button" class="btn btn-secondary" id="open-devcore-stream">打开实时会话 ↗</button>':'';
  const simulate=USER.role==='admin'&&d.status==='waiting_merge'&&d.policy_snapshot?.simulation_mode?'<button type="button" class="btn btn-secondary" id="simulate-merge">模拟 PR 已合并</button>':'';
  const actionNeeded=d.status==='waiting_approval'?d.blocker_summary?.reason||d.error_message:
    ['failed','rejected','waiting_input'].includes(d.status)?d.error_message:'';
  const latest=engineText(actionNeeded||TaskWorkflow.summary(d)||d.current_activity||events['delivery.completed']?.message||'').trim();
  const completion=renderCompletionItems(d);
  const techEvents=(d.events||[]).filter(event=>!['devcore.reply','devcore.summary','workspace.plan_recorded'].includes(event.event_type));
  const historyMarkup=techEvents.map(e=>`<article class="event"><b>${escapeHtml(engineText(e.event_type))} · ${fmt(e.created_at)}</b><p>${escapeHtml(engineText(e.message))}</p></article>`).join('');
  const steps=(d.steps||[]).filter(step=>step.started_at||step.message).map(step=>`
    <article class="timeline-item ${escapeHtml(step.status)}">
      <span class="timeline-mark" aria-hidden="true"></span>
      <div class="timeline-copy">
        <b>${escapeHtml(engineText(step.name))}</b>
        ${step.message?`<span class="timeline-message">${escapeHtml(engineText(step.message))}</span>`:''}
        ${stepTiming(step)}
      </div>
    </article>`).join('');
  const operations=taskDisclosure('执行记录',steps+historyMarkup,'execution',techEvents.length?`${techEvents.length} 条近期记录`:'');
  const routingEvidence=(d.classification_summary||[]).filter(item=>item.matched_terms?.length).map(item=>{
    const child=jointChildren.find(record=>record.project_key===item.project_key);
    return child?`<li>${escapeHtml(child.project_name)} · ${escapeHtml(item.matched_terms.join('、'))}</li>`:'';
  }).join('');
  const joint=isJoint?`<section class="workflow-panel joint-delivery-panel"><header><h3>联合${analysis?'分析':'交付'} · ${jointChildren.length} 个项目</h3>
    <span class="status-dot" data-status="${escapeHtml(jointStatus)}">${escapeHtml((analysis?ANALYSIS_STATUS:STATUS)[jointStatus]||'处理中')}</span></header>
    <div class="workflow-projects">${jointChildren.map(child=>`<button type="button" class="btn btn-secondary" aria-pressed="${child.id===d.id}" data-joint-child-id="${escapeHtml(child.id)}">${escapeHtml(child.project_name)} · ${escapeHtml(child.status_label)}</button>`).join('')}</div></section>`:'';
  const head=`<header class="detail-head workflow-detail-head">
    <div class="detail-caption"><span>任务详情</span>
      ${actions.rollback||actions.menu?`<div class="workflow-header-actions">${actions.rollback}
        ${actions.menu?`<details class="workflow-actions" data-task-disclosure="actions"><summary>更多操作</summary><div>${actions.menu}</div></details>`:''}
      </div>`:''}
    </div>
    <h2>${tfsLink(d,`#${d.work_item_id}`)} <span>${escapeHtml(d.title||'读取需求中')}</span><i class="status-dot" data-status="${escapeHtml(d.display_status||d.status)}">${escapeHtml(d.status_label)}</i></h2>
    <div class="detail-meta"><span>${editorialIcon('cube')}${escapeHtml(d.project_name)}</span><span>${escapeHtml(taskTypeLabel(d))} · ${escapeHtml(taskModeLabel(d))}</span><span>${d.completed_at?'完成于':'创建于'} ${fmt(d.completed_at||d.created_at)} · ${fmtDuration(requestDuration(d))}</span></div>
  </header>`;
  const brief=renderTaskBrief(d,latest,{
    analysis,isDelivered,isJoint,services,artifactCount:deliveryArtifacts.length,current:phases.find(node=>node.id===selected),
  });
  const fullSummary=latest.length>TASK_BRIEF_LIMIT
    ?taskDisclosure('完整总结',`<p class="workflow-result-note">${escapeHtml(latest)}</p>`,'full-summary'):'';
  const overview=fullSummary+(completion?`<section class="workflow-panel"><h3>逐项完成与验证</h3>${completion}</section>`:'')+joint;

  const intake=taskReceipt(events['tfs.validated'])+taskReceipt(events['tfs.attachments_partial']||events['tfs.attachments_prepared'])+
    taskDisclosure('项目归类依据',routingEvidence?`<ul>${routingEvidence}</ul>`:'','routing-evidence')+
    taskDisclosure('任务资料',`<dl class="workflow-facts"><dt>运行编号</dt><dd><code>${escapeHtml(d.id)}</code></dd><dt>创建时间</dt><dd>${fmt(d.created_at)}</dd>${d.completed_at?`<dt>完成时间</dt><dd>${fmt(d.completed_at)}</dd>`:''}</dl>`,'intake-facts');
  const criteria=d.acceptance_progress?.items||[];
  const requirements=`${criteria.length?`<section class="workflow-panel"><h3>验收范围</h3><ol class="task-points">${criteria.map(item=>`<li>${escapeHtml(item.criterion)}</li>`).join('')}</ol></section>`:''}
    ${taskDisclosure('需求原文',d.requirement_summary?`<div class="task-requirement-copy">${escapeHtml(d.requirement_summary)}</div>`:'','requirement-source')}
    ${analysis?'':TaskDialog.repositoryPlan(d)}<div id="task-experience-context"></div>`;
  const development=`${(d.assistant_replies||[]).length||d.result_summary||live?TaskDialog.conversation(d,live):''}
    ${renderAnalysisPanel(d)}${TaskDialog.changedFiles(repositories)}
    ${taskDisclosure('验证明细与历史依据',renderGovernancePanel(d),'governance')}${operations}`;
  const submit=(taskRepositoryList(repositories,'submit')||
    (d.commit_hash?`<div class="workflow-repo-line"><code>${escapeHtml(d.commit_hash)}</code>${d.branch_name?`<small>${escapeHtml(d.branch_name)}</small>`:''}</div>`:''))+taskReceipt(events['git.pushed']);
  const prSources=isJoint?jointChildren.flatMap(child=>requestPullRequests(child).map(pr=>({...pr,project:child.project_name}))):requestPullRequests(d);
  const prLinks=prSources.filter(pr=>window.AutoDevDeploymentLinks?.safeUrl(pr.url)).map(pr=>
    `<a class="workflow-link" href="${escapeHtml(pr.url)}" target="_blank" rel="noopener">${pr.project?`${escapeHtml(pr.project)} / `:''}${escapeHtml(pr.repository)} · PR #${escapeHtml(pr.id)}${pr.merged?' · 已合并':''} ↗</a>`).join('');
  const currentCheckStates=repositories.filter(repo=>!repo.merge_commit).map(repo=>repo.pr_validation?.check_status).filter(Boolean);
  const validationFailed=d.status==='waiting_merge'&&(!currentCheckStates.length||currentCheckStates.includes('failed'));
  const merge=`${prLinks}${taskReceipt(events['pr.merged'])}${validationFailed?taskReceipt(events['pr.validation_failed']):''}${renderSonarRepairs(d.sonar_repairs)}${taskDisclosure('合并记录与目标分支',taskRepositoryList(repositories.filter(repo=>repo.merge_commit),'merge'),'merge-commits')}${taskDisclosure('PR 合并截图',mergeScreenshots(d.artifacts||[]),'merge-screenshots')}${simulate}`;
  const builds=(release.deliveries||[release]).filter(item=>item.build_id);
  const build=builds.map(item=>`<div class="workflow-receipt"><b>${item.pipeline_name?`${escapeHtml(item.pipeline_name)} · `:''}Build #${escapeHtml(item.build_id)}</b>
    <span>${item.result==='succeeded'?'构建成功':item.result==='failed'?'构建失败':item.result==='unconfirmed'?'结果待核对':''}</span>
    ${item.results_url?`<a class="workflow-link" href="${escapeHtml(item.results_url)}" target="_blank" rel="noopener">查看构建 ↗</a>`:''}</div>`).join('')
    ||taskReceipt(events['build.completed']||events['release.started']);
  const deployment=deploymentServices;
  const delivery=`${deliveryArtifacts.length||d.business_logic_diagram?`<section class="workflow-panel"><h3>${analysis?'分析报告':'交付产物'}</h3><div class="workflow-artifacts">${artifactLinks(deliveryArtifacts,d.delivery_mode,d.delivery_options)}</div>${businessLogicExplanation(d.business_logic_diagram)}</section>`:''}
    ${taskReceipt(events['tfs.delivery_completed'])}${taskReceipt(events['mail.delivery_sent'])}
    ${taskDisclosure('通知收件人',(d.notification_emails||[]).length?`<p>${d.notification_emails.map(escapeHtml).join('、')}</p>`:'','notification')}`;
  const maps={intake,requirement:requirements,development,submit,merge,release:build,deploy:deployment,delivery,acceptance:'<div id="task-acceptance-mount"></div>'};
  const responsive=phases.map(node=>{
    const current=node.id===selected;
    const context=current?`${blocker}${failure}${supplement}${continuation}${retry}`:'';
    return [node.id,node.label,`<div class="workflow-content"><div class="workflow-stage-head"><h3>${escapeHtml(node.label)}</h3><span data-phase="${node.state}">${escapeHtml(node.statusLabel)}${node.note?` · ${escapeHtml(node.note)}`:''}</span></div>${context}${maps[node.id]||''}${renderStageOutput(d,node)}</div>`];
  });
  const panels=overview?[['overview','完成轨迹',`<div class="workflow-content">${overview}</div>`],...responsive]:responsive;
  if(d.can_followup)panels.push(['followup','需求追问','<div id="task-followup-mount"></div>']);
  let initialPanel=isDelivered?(overview?'overview':'delivery'):selected;
  if (phoneView) {
    initialPanel = MobileModules.addTimeline(d, panels, phases, brief, selected);
  }
  document.querySelector('#detail-content').innerHTML=TaskDialog.render(d.id,head,panels,phases,initialPanel,brief);
  TaskDialog.bind();
  TaskActions.bind(d);
  if (phoneView) MobileModules.bindTask(d);
  document.querySelectorAll('[data-task-switch]').forEach(button=>button.onclick=()=>{
    TaskDialog.select(button.dataset.taskSwitch,true);
    if(button.hasAttribute('data-focus-supplement'))document.querySelector('#supplement-form textarea')?.focus();
    if(button.dataset.taskExpand){
      const panel=document.querySelector('#detail-drawer .task-tab-panel:not([hidden])');
      const detail=panel?.querySelector(`[data-task-disclosure="${CSS.escape(button.dataset.taskExpand)}"]`);
      if(detail){
        detail.open=true;
        detail.querySelector('summary')?.focus({preventScroll:true});
        detail.scrollIntoView({block:'nearest'});
      }
    }
  });
  window.ProjectLearning?.renderContext(d);
  loadTaskStage(document.querySelector('#detail-content .task-tab-panel:not([hidden])')?.dataset.panel);
  bindArtifactPreviews(document.querySelector('#detail-content'));
  bindBusinessLogicActions(d);
  bindMenuLinks(document.querySelector('#detail-content'));
  document.querySelectorAll('[data-joint-child-id]').forEach(button=>button.onclick=()=>openDetail(button.dataset.jointChildId));
  document.querySelector('#open-devcore-stream')?.addEventListener('click',()=>openDevCoreStream(d.id,d.work_item_id,d));
  document.querySelector('#simulate-merge')?.addEventListener('click',async()=>{try{await api(`/api/requests/${d.id}/simulate-merge`,{method:'POST'});toast('已模拟合并，正在生成交付物');await refresh()}catch(e){toast(e.message)}});
  document.querySelectorAll('#retry-run,#retry-delivery').forEach(button=>button.addEventListener('click',async()=>{if(!await TaskActions.confirmRetry(d,reportSync))return;button.disabled=true;try{const result=await api(`/api/requests/${d.id}/${reportSync?'retry-analysis-sync':'retry'}`,{method:'POST'});toast(result.reuse_report?'已安排报告同步，不重新执行分析':'已重新发起，任务进入队列');await refresh();await openDetail(result.id)}catch(e){toast(e.message);button.disabled=false}}));
  document.querySelector('[data-stage-recovery]')?.addEventListener('click',async event=>{
    const button=event.currentTarget,action=button.dataset.stageRecovery;
    if(!recovery||recovery.pending||action!==recovery.action||!await TaskActions.confirmRetry(d,action==='retry-analysis-sync',recovery))return;
    button.disabled=true;
    try{
      const request=action==='retry-analysis-sync'?'retry-analysis-sync':'recover-stage';
      await api(`/api/requests/${d.id}/${request}`,{method:'POST',body:JSON.stringify({action})});
      toast('原任务已进入恢复队列');
      state.selectedTerminal=false;
      await openDetail(d.id,recovery.stage);
      refresh().catch(()=>{});
    }catch(error){toast(error.message);button.disabled=false;}
  });
  document.querySelector('#continuation-prompt')?.addEventListener('input',event=>state.continuationDrafts.set(d.id,event.currentTarget.value));
  document.querySelector('#continuation-form')?.addEventListener('submit',async event=>{event.preventDefault();const form=event.currentTarget,button=form.querySelector('button[type="submit"]'),error=form.querySelector('.continuation-error'),prompt=form.elements.prompt.value.trim();error.hidden=true;if(phoneView&&!await window.mobileConfirm('继续执行并保留现场？将沿用当前工作区和会话。','确认继续'))return;if(!form.isConnected)return;button.disabled=true;try{await api(`/api/requests/${d.id}/continue`,{method:'POST',body:JSON.stringify({prompt})});state.continuationDrafts.delete(d.id);toast('已继续执行，将复用原工作区和 DevCore 会话');state.selectedTerminal=false;await refresh();await openDetail(d.id)}catch(e){error.textContent=e.message;error.hidden=false;button.disabled=false}});
  document.querySelector('#supplement-form')?.addEventListener('submit',async event=>{event.preventDefault();const form=event.currentTarget,button=form.querySelector('button[type="submit"]'),error=form.querySelector('.supplement-error');const answers=[...form.querySelectorAll('.supplement-answer')].map(input=>({id:input.dataset.id,answer:input.value.trim()})).filter(item=>item.answer);error.hidden=true;button.disabled=true;try{await api(`/api/requests/${d.id}/supplement`,{method:'POST',body:JSON.stringify({answers})});toast(`补充信息已提交，任务重新进入${isAnalysisTask(d)?'分析':'研发'}队列`);state.selectedTerminal=false;await refresh();await openDetail(d.id)}catch(e){error.textContent=e.message;error.hidden=false;button.disabled=false}});
}
function renderBlockerSummary(d){const summary=d.blocker_summary||{},reason=summary.reason||d.error_message||'研发遇到尚未解决的问题。',decision=summary.decision_required||'';return `<section class="blocker-brief" role="alert"><header><span>${decision?'BLOCKED / DECISION REQUIRED':'RECOVERY / AUTO POLICY'}</span><b>${decision||phoneView?'任务已暂停，等待你的判断':'普通技术问题无需人工审批'}</b></header><div class="blocker-brief-grid" ${decision?'':'style="grid-template-columns:1fr"'}><article class="blocker-reason"><span>01 / 当前情况</span><p>${escapeHtml(engineText(reason))}</p></article>${decision?`<article class="blocker-decision"><span>02 / 需要你判断</span><p>${escapeHtml(engineText(decision))}</p></article>`:''}</div></section>`}
function renderContinuationPanel(d){const draft=state.continuationDrafts.get(d.id)||'';return `<section class="continuation-panel"><div class="continuation-marker"><span>ADMIN RECOVERY</span><b>继续尝试解决当前阻塞</b><p>不会新建任务。系统将采用最新项目门禁，复用当前隔离工作区与 DevCore 会话继续研发。</p></div><form id="continuation-form" class="continuation-form"><label for="continuation-prompt"><b>给 DevCore 的判断依据与补充提示</b><small>可选；可补充业务边界和排查线索，普通技术问题由 DevCore 自主判断。输入内容会在任务自动刷新期间保留，提交后再清除。</small></label><textarea id="continuation-prompt" name="prompt" maxlength="6000" placeholder="例如：请复用当前工作区继续排查，并以构建、测试、路由断言和部署检查作为验收证据。">${escapeHtml(draft)}</textarea><p class="form-error continuation-error" hidden></p><button type="submit" class="btn btn-primary">继续执行并保留现场 ↗</button></form></section>`}
function renderSupplementPanel(d){const analysis=isAnalysisTask(d),existing=new Map((d.supplement_answers||[]).map(item=>[String(item.id||''),String(item.answer||'')]));const requests=(d.supplement_requests||[]).filter(item=>item&&item.id&&item.question);const fields=requests.map((item,index)=>`<label class="supplement-item"><span class="supplement-index">${String(index+1).padStart(2,'0')}</span><span class="supplement-copy"><b>${escapeHtml(engineText(item.question))}${item.required===false?'<em>可选</em>':'<em>必填</em>'}</b>${item.reason?`<small>为什么需要：${escapeHtml(engineText(item.reason))}</small>`:''}${item.suggested_answer?`<i>填写提示：${escapeHtml(engineText(item.suggested_answer))}</i>`:''}<textarea class="supplement-answer" data-id="${escapeHtml(item.id)}" placeholder="请在这里填写明确的业务口径、数据来源或规则…" ${item.required===false?'':'required'}>${escapeHtml(existing.get(String(item.id))||'')}</textarea></span></label>`).join('');return `<section class="supplement-panel"><div class="supplement-signal"><span>INPUT REQUIRED</span><b>需要补充信息后继续${analysis?'分析':'研发'}</b><p>任务已暂停。提交后会继续原隔离工作区和 DevCore 会话。</p></div><div class="supplement-conclusion"><span>当前${analysis?'分析':'研发'}结论</span><p>${escapeHtml(engineText(d.result_summary||'DevCore 已完成当前分析，请根据下列问题补充信息。'))}</p></div><form id="supplement-form" class="supplement-form">${fields||'<p class="muted">待补充问题正在生成，请稍后刷新。</p>'}<p class="form-error supplement-error" hidden></p><button type="submit" class="btn btn-primary" ${fields?'':'disabled'}>提交补充并继续${analysis?'分析':'研发'} ↗</button></form></section>`}
async function openDevCoreStream(requestId, workItemId, record = {}) {
  closeDevCoreStream();
  const live = state.live, generation = ++live.generation, analysis = isAnalysisTask(record);
  live.requestId = requestId;

  const panel = document.querySelector('#devcore-stream-panel');
  panel.classList.add('open');
  panel.setAttribute('aria-hidden', 'false');
  document.querySelector('#devcore-stream-eyebrow').textContent = analysis ? '实时问题分析' : '实时研发会话';
  document.querySelector('#devcore-stream-title').innerHTML = `${tfsLink(record, `TFS #${workItemId}`)} · ${analysis?'分析':'研发'}过程`;
  const replies = document.querySelector('#devcore-replies');
  appendDevCoreSystem('正在连接本机 DevCore 会话…');
  try {
    const result = await api(`/api/requests/${requestId}/devcore-watch/start`, {method:'POST'});
    if (generation !== live.generation) return;
    live.watcherId = result.watcher_id;
    live.cursor = result.cursor || 0;
    replies.replaceChildren();
    appendDevCoreSystem('等待新的 AI 回复', 'active');
    pollDevCoreStream(generation);
  } catch (error) {
    if (generation !== live.generation) return;
    replies.replaceChildren();
    appendDevCoreSystem(error.message, 'error');
  }
}

async function pollDevCoreStream(generation) {
  const live = state.live;
  if (generation !== live.generation || !live.watcherId) return;
  try {
    const result = await api(`/api/requests/${live.requestId}/devcore-watch/${live.watcherId}?after=${live.cursor}`);
    if (generation !== live.generation) return;
    live.cursor = result.cursor || live.cursor;
    (result.events || []).forEach(appendDevCoreEvent);
    live.timer = setTimeout(() => pollDevCoreStream(generation), 650);
  } catch (error) {
    if (generation !== live.generation) return;
    appendDevCoreSystem(error.message, 'error');
    live.watcherId = null;
  }
}

function appendDevCoreEvent(event) {
  const kind = event.kind || 'status';
  if (kind === 'status') return;
  const assistant = kind === 'assistant';
  const box = document.querySelector(assistant ? '#devcore-replies' : '#devcore-operations');
  const execution = document.querySelector('#devcore-execution');
  if (!assistant) execution.hidden = false;
  else box.querySelector('.chat-system.active')?.remove();
  const group = event.group || `seq-${event.seq}`;
  let bubble = box.lastElementChild;
  if (!event.delta || bubble?.dataset.group !== group || bubble?.dataset.kind !== kind) {
    bubble = document.createElement('article');
    bubble.className = `chat-message ${kind}`;
    bubble.dataset.group = group;
    bubble.dataset.kind = kind;
    const labels = {assistant:event.final?'本轮总结':'AI 回复', reasoning:'分析摘要', command:'终端执行', file:'文件变更', plan:'计划'};
    const label = document.createElement('div');
    label.className = 'chat-label';
    const name = document.createElement('span');
    name.textContent = labels[kind] || '执行过程';
    const time = document.createElement('time');
    time.textContent = new Date(event.at).toLocaleTimeString('zh-CN', {hour12:false});
    label.append(name, time);
    bubble.append(label, document.createElement(event.format === 'markdown' ? 'div' : 'pre'));
    box.appendChild(bubble);
    if (box.children.length > 140) box.firstElementChild.remove();
  }
  const content = bubble.lastElementChild;
  if (event.format === 'markdown' && !event.delta) {
    content.className = 'chat-rendered';
    content.innerHTML = TaskDialog.replyMarkup(engineText(event.content));
  } else {
    content.textContent += engineText(event.content || '');
  }
  const scroll = assistant ? document.querySelector('#devcore-chat') : box;
  if (assistant || execution.open) scroll.scrollTop = scroll.scrollHeight;
}

function appendDevCoreSystem(message, type = 'status') {
  const replies = document.querySelector('#devcore-replies'), element = document.createElement('div');
  element.className = `chat-system ${type}`;
  element.innerHTML = `<i></i><span>${escapeHtml(engineText(message))}</span>`;
  replies.appendChild(element);
}

function closeDevCoreStream() {
  const live = state.live, requestId = live.requestId, watcherId = live.watcherId;
  live.generation += 1;
  if (live.timer) clearTimeout(live.timer);
  Object.assign(live, {timer:null, watcherId:null, requestId:null, cursor:0});
  const panel = document.querySelector('#devcore-stream-panel');
  panel.classList.remove('open');
  panel.setAttribute('aria-hidden', 'true');
  document.querySelector('#devcore-replies').replaceChildren();
  document.querySelector('#devcore-operations').replaceChildren();
  const execution = document.querySelector('#devcore-execution');
  execution.hidden = true;
  execution.open = false;
  if (requestId && watcherId) fetch(`/api/requests/${requestId}/devcore-watch/${watcherId}/stop`,
    {method:'POST', headers:{'Content-Type':'application/json'}, keepalive:true}).catch(()=>{});
}

function closeDetail(){window.RequestFollowups?.stop();state.routingGeneration+=1;detailGeneration+=1;detailPending=false;LoadingUI.cancel('#detail-content');state.selectedIntake=null;state.selectedRequest=null;state.selectedTerminal=false;closeDevCoreStream();document.querySelector('#detail-backdrop').hidden=true;document.querySelector('#detail-drawer').classList.remove('open');document.querySelector('#detail-drawer').setAttribute('aria-hidden','true');TaskDialog.close()}

function addEmailRow(value=''){const editor=document.querySelector('#user-email-editor'),row=document.createElement('div');row.className='email-row';row.innerHTML=`<span class="email-order">${String(editor.children.length+1).padStart(2,'0')}</span><input type="email" class="user-email-input" value="${escapeHtml(value)}" placeholder="name@example.com" required><button type="button" title="移除邮箱">×</button>`;row.querySelector('button').onclick=()=>{if(editor.children.length===1){row.querySelector('input').value='';return}row.remove();[...editor.children].forEach((item,index)=>item.querySelector('.email-order').textContent=String(index+1).padStart(2,'0'))};editor.appendChild(row)}
function syncQaAccess(form) {
  form.elements.qa_local_access.disabled = form.elements.role.value === 'admin';
}
function openUser(user = null) {
  if(user?.id)logWorkspaceAction('users','open',user.id);
  const form = document.querySelector('#user-form');
  form.reset();
  form.elements.id.value = user?.id || '';
  form.elements.username.value = user?.username || '';
  form.elements.display_name.value = user?.display_name || '';
  form.elements.role.value = user?.role || 'pm';
  form.elements.active.checked = user?.active ?? true;
  form.elements.qa_local_access.checked = user?.qa_local_access ?? false;
  form.elements.password.required = !user;
  form.elements.password.value = '';
  form.elements.role.disabled = user?.id === USER.id;
  form.elements.active.disabled = user?.id === USER.id;
  syncQaAccess(form);
  document.querySelector('#user-modal-title').textContent = user ? '编辑账号' : '新建内部账号';
  document.querySelector('#password-label').textContent = user ? '重置密码（留空不修改）' : '初始密码';
  document.querySelector('#save-user').textContent = user ? '保存修改' : '创建账号';
  document.querySelector('#user-email-editor').replaceChildren();
  (user?.emails || ['']).forEach(addEmailRow);
  document.querySelector('#user-error').hidden = true;
  const modal = document.querySelector('#user-modal');
  modal.dataset.mode = user ? 'edit' : 'create';
  modal.hidden = false;
}
async function toggleUser(user){if(!user||user.id===USER.id)return;if(user.active&&!await (window.mobileConfirm || window.confirm)(`确认禁用账号“${user.display_name}”？禁用后该账号会立即退出登录。`))return;try{await api(`/api/users/${user.id}`,{method:'PUT',body:JSON.stringify({username:user.username,display_name:user.display_name,emails:user.emails||[user.email],role:user.role,active:!user.active})});toast(user.active?'账号已禁用':'账号已启用');await refresh()}catch(err){toast(err.message)}}
function closeModals(){document.querySelectorAll('.modal-backdrop').forEach(x=>x.hidden=true)}

let auditSearchDelay;
document.addEventListener('change',event=>{
  const el=event.target;
  if(el.matches?.('.user-filters select,.recent-filters select'))logWorkspaceAction(document.body.dataset.view,'filter');
});
document.addEventListener('input',event=>{
  if(!event.target.matches?.('#recent-keyword,#user-search,#project-search,#experience-search'))return;
  const view=document.body.dataset.view;
  clearTimeout(auditSearchDelay);
  if(event.target.value.trim())auditSearchDelay=setTimeout(()=>logWorkspaceAction(view,'search'),550);
});
document.querySelectorAll('.nav-item[data-view]').forEach(btn=>btn.onclick=()=>switchView(btn.dataset.view));
document.querySelectorAll('[data-view-link]').forEach(btn=>btn.onclick=()=>switchView(btn.dataset.viewLink));
document.querySelector('#orb-activity-console').addEventListener('click',toggleSidebarTasks);
document.querySelector('#close-sidebar-tasks').addEventListener('click',()=>closeSidebarTasks());
document.querySelector('#sidebar-task-popover').addEventListener('keydown',event=>{
  if(event.key==='Escape'){event.preventDefault();event.stopPropagation();closeSidebarTasks();return}
  if(!['ArrowDown','ArrowUp','Home','End'].includes(event.key))return;
  const buttons=[...event.currentTarget.querySelectorAll('.sidebar-task-option')];if(!buttons.length)return;
  event.preventDefault();const index=buttons.indexOf(document.activeElement),next=event.key==='Home'?0:event.key==='End'?buttons.length-1:(index+(event.key==='ArrowDown'?1:-1)+buttons.length)%buttons.length;buttons[next].focus();
});
document.addEventListener('pointerdown',event=>{if(!event.target.closest('#sidebar-task-popover,#orb-activity-console'))closeSidebarTasks(false)});
document.addEventListener('focusin',event=>{if(!event.target.closest('#sidebar-task-popover,#orb-activity-console'))closeSidebarTasks(false)});
window.addEventListener('resize',()=>{if(window.innerWidth<=900)closeSidebarTasks(false)});
document.querySelectorAll('[data-close]').forEach(btn=>btn.onclick=closeModals);
document.querySelector('#detail-backdrop').onclick=closeDetail;document.querySelector('#close-detail').onclick=closeDetail;
document.querySelector('#close-devcore-stream').onclick=closeDevCoreStream;
document.querySelector('#close-artifact-preview').onclick=closeArtifactPreview;
document.querySelector('#artifact-preview').onclick=event=>{if(event.target===event.currentTarget)closeArtifactPreview()};
const textPreviewDialog=document.querySelector('#text-artifact-preview');
document.querySelector('#close-text-artifact-preview').onclick=()=>textPreviewDialog.close();
textPreviewDialog.addEventListener('close',()=>{if(!textPreviewDialog.open)textPreviewRequest?.abort()});
function requestAction(){
  const form=document.querySelector('#request-form');
  const analysis=form.elements.task_type.value==='analysis';
  const field=form.elements.work_item_id;
  field.required=analysis;
  field.placeholder=analysis?'输入 TFS 用户情景编号':'已有编号可直接输入';
  document.querySelector('#request-intake').hidden=analysis||!!field.value;
  document.querySelector('#request-submit-button').textContent=analysis?'开始问题分析 ↗':field.value?'确认并进入队列 ↗':'前往需求助手 →';
}
function setRequestTaskType(taskType='development'){
  const form=document.querySelector('#request-form'),analysis=taskType==='analysis',radio=form.querySelector(`[name="task_type"][value="${taskType}"]`);
  if(radio)radio.checked=true;
  document.querySelector('#request-modal-eyebrow').textContent=analysis?'问题诊断 / NEW ANALYSIS RUN':'新研发任务 / NEW DEVELOPMENT RUN';
  document.querySelector('#request-modal-description').textContent=analysis?'输入 TFS 用户情景编号，系统会结合代码、TFS 附件、配置、日志和本机开发库形成可复核的问题分析报告。':'已有 TFS 编号可直接发起研发。还没建单时，可先用需求助手整理需求，创建后带回编号。';
  document.querySelector('#request-delivery-block').hidden=analysis;
  document.querySelector('#analysis-mode-note').hidden=!analysis;
  requestAction();
  document.querySelector('#request-modal').classList.toggle('analysis-mode',analysis);
}
function openRequestModal(taskType='development',workItem=''){
  const form=document.querySelector('#request-form');
  form.reset();
  form.elements.work_item_id.value=workItem;
  setRequestTaskType(taskType);
  if(!state.notificationUsers.length)state.notificationUsers=[USER];
  renderRequestEmailOptions(true);
  document.querySelector('#request-error').hidden=true;
  document.querySelector('#request-modal').hidden=false;
  readRecipients().catch(()=>{});
  setTimeout(()=>form.querySelector('[name="work_item_id"]').focus(),0);
}
document.querySelector('#request-form [name="work_item_id"]').addEventListener('input',requestAction);
function openCreatedStory(){
  const match=/^#develop\/([1-9]\d{0,9})$/.exec(location.hash);
  if(!match||Number(match[1])>2147483647)return;
  history.replaceState(history.state,'',location.pathname+location.search);
  openRequestModal('development',match[1]);
}
window.addEventListener('hashchange',openCreatedStory);
openCreatedStory();
document.querySelector('#open-request').onclick=()=>openRequestModal();
document.querySelectorAll('[name="task_type"]').forEach(input=>input.addEventListener('change',()=>setRequestTaskType(input.value)));
document.querySelector('#logout').onclick=async()=>{await api('/api/auth/logout',{method:'POST'});location.replace('/login')};
function updateRecentKeyword(event){if(event.isComposing)return;state.recentFilters.keyword=event.currentTarget.value;renderRecentTasks()}
document.querySelector('#recent-keyword')?.addEventListener('input',updateRecentKeyword);
document.querySelector('#recent-keyword')?.addEventListener('compositionend',updateRecentKeyword);
document.querySelector('#recent-filters')?.addEventListener('submit',event=>{event.preventDefault();state.recentFilters.keyword=document.querySelector('#recent-keyword')?.value||'';closeLedgerPopovers();renderRecentTasks()});
document.querySelector('#reset-recent-filters')?.addEventListener('click',()=>{state.recentFilters={keyword:'',project_key:'',status:''};const keyword=document.querySelector('#recent-keyword');if(keyword)keyword.value='';closeLedgerPopovers();renderRecentTasks()});
document.querySelector('#record-filters')?.addEventListener('submit',event=>{event.preventDefault();const data=new FormData(event.currentTarget),dateFrom=String(data.get('date_from')||''),dateTo=String(data.get('date_to')||'');if(dateFrom&&dateTo&&dateFrom>dateTo){toast('开始日期不能晚于结束日期');return}state.records.filters={keyword:String(data.get('keyword')||'').trim(),task_type:String(data.get('task_type')||''),project_key:String(data.get('project_key')||''),status:String(data.get('status')||''),requester_id:String(data.get('requester_id')||''),date_from:dateFrom,date_to:dateTo};closeLedgerPopovers();loadDeliveryRecords(1).catch(error=>toast(error.message))});
document.querySelector('#reset-record-filters')?.addEventListener('click',()=>{const form=document.querySelector('#record-filters');form.reset();resetRecordFilterControls();state.records.filters={keyword:'',task_type:'',project_key:'',status:'',requester_id:'',date_from:'',date_to:''};loadDeliveryRecords(1).catch(error=>toast(error.message))});
document.addEventListener('click',()=>closeLedgerPopovers());
document.querySelector('#new-user')?.addEventListener('click',()=>openUser());
document.querySelector('#add-user-email')?.addEventListener('click',()=>addEmailRow());

document.querySelector('#request-form').addEventListener('submit',async e=>{e.preventDefault();const form=e.currentTarget,error=document.querySelector('#request-error'),button=form.querySelector('button[type="submit"]');error.hidden=true;const taskType=form.elements.task_type.value;
if(taskType==='development'&&!form.elements.work_item_id.value){
  location.assign(document.querySelector('#request-intake').href);return;
}
const data={work_item_id:Number(form.elements.work_item_id.value),task_type:taskType,notification_emails:[...new Set([...form.querySelectorAll('[name="notification_emails"]:checked')].map(input=>input.value))],delivery_options:taskType==='analysis'?[]:[...new Set([...form.querySelectorAll('[name="delivery_options"]:checked')].map(input=>input.value))]};if(!data.notification_emails.length){error.textContent='请至少选择一个通知邮箱';error.hidden=false;return}if(taskType==='development'&&!data.delivery_options.length){error.textContent='请至少选择一种交付产物';error.hidden=false;return}button.disabled=true;try{const result=await api('/api/requests',{method:'POST',body:JSON.stringify(data)});closeModals();form.reset();if(result.routing){addOptimisticIntake(result.id,data.work_item_id,result.runner_online!==false,data.delivery_options,taskType);toast(result.message||'提交成功，任务已进入运行看板');openRoutingDetail(result.id,data.work_item_id,result.status,taskType)}else{toast(result.message||(taskType==='analysis'?'问题分析任务已进入队列':'研发任务已进入队列'));await refresh();await openDetail(result.id)}}catch(err){form.elements.work_item_id.value=data.work_item_id;setRequestTaskType(taskType);document.querySelector('#request-modal').hidden=false;error.textContent=err.message;error.hidden=false}finally{button.disabled=false}});
document.querySelector('#user-form [name="role"]')?.addEventListener('change', event => syncQaAccess(event.currentTarget.form));
document.querySelector('#user-form')?.addEventListener('submit', async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const error = document.querySelector('#user-error');
  const id = Number(form.elements.id.value) || null;
  const emails = [...form.querySelectorAll('.user-email-input')].map(input => input.value.trim()).filter(Boolean);
  error.hidden = true;
  const data = {
    username: form.elements.username.value.trim(),
    display_name: form.elements.display_name.value.trim(),
    emails,
    role: form.elements.role.value,
    active: form.elements.active.checked,
    qa_local_access: !form.elements.qa_local_access.disabled && form.elements.qa_local_access.checked,
  };
  if (form.elements.password.value) data.password = form.elements.password.value;
  try {
    const result = await api(id ? `/api/users/${id}` : '/api/users', {
      method: id ? 'PUT' : 'POST', body: JSON.stringify(data),
    });
    if (result.user.id === USER.id) Object.assign(USER, result.user);
    closeModals();
    form.reset();
    toast(id ? '账号已更新' : '账号已创建');
    await refresh();
  } catch (err) {
    error.textContent = err.message;
    error.hidden = false;
  }
});

const clockFormat=new Intl.DateTimeFormat('zh-CN',{dateStyle:'medium',timeStyle:'medium',hour12:false});
setInterval(()=>{if(!document.hidden)document.querySelector('#clock').textContent=clockFormat.format(new Date())},1000);
if (!phoneView) refresh().then(()=>measureMenu('dashboard',0)).catch(()=>{});
let workspacePoll=null;
function scheduleWorkspacePoll(){clearTimeout(workspacePoll);if(document.hidden)return;
  const interval=state.dashboard.active.length||state.selectedRequest&&!state.selectedTerminal?5000:15000;
  workspacePoll=setTimeout(async()=>{try{await refresh({background:true});}catch(_){}finally{scheduleWorkspacePoll();}},interval);
}
scheduleWorkspacePoll();
document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh({background:true}).catch(()=>{});scheduleWorkspacePoll();});
window.addEventListener('pagehide',()=>clearTimeout(workspacePoll));
window.addEventListener('beforeunload',()=>{const live=state.live;if(live.requestId&&live.watcherId)fetch(`/api/requests/${live.requestId}/devcore-watch/${live.watcherId}/stop`,{method:'POST',keepalive:true})});
window.addEventListener('keydown',event=>{if(event.key!=='Escape'||textPreviewDialog.open)return;if(!document.querySelector('#artifact-preview').hidden)closeArtifactPreview();else closeLedgerPopovers()});

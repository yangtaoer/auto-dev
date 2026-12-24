'use strict';

const $ = id => document.getElementById(id);
const text = (id, value) => { $(id).textContent = value ?? ''; };
const node = (tag, value, name) => {
  const el = document.createElement(tag);
  if (name) el.className = name;
  if (value != null) el.textContent = value;
  return el;
};
const readable = value => String(value || '').replace(/codex/gi, 'DevCore');
const time = (value, date = false) => {
  if (!value) return '—';
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return '—';
  return (date ? d.toLocaleDateString('zh-CN') + ' ' : '') + d.toTimeString().slice(0, 8);
};
let seq = 0;
const pending = new Map();
function call(action, options = {}) {
  const id = ++seq;
  return new Promise((resolve, reject) => {
    pending.set(id, {resolve, reject});
    window.ipc.postMessage(JSON.stringify({id, action, ...options}));
  });
}
window.receive = message => {
  if ('generation' in message) return streamResult(message);
  const handler = pending.get(message.id);
  if (!handler) return;
  pending.delete(message.id);
  if (message.error) handler.reject(new Error(message.error));
  else handler.resolve(message.data);
};

const statuses = {
  queued:'排队中', validating:'校验中', developing:'研发中', submitting:'提交中',
  building:'构建中', releasing:'发版中', capturing:'生成凭证', delivering:'交付中',
  waiting_input:'待补充', waiting_approval:'待确认', waiting_merge:'待合并',
  waiting_release:'待发版', waiting_retry:'等待重试', waiting_analysis_sync:'待同步',
  waiting_stage_recovery:'待恢复', delivered:'已完成', rejected:'已驳回',
  failed:'执行失败', cancelled:'已取消'
};
const isAnalysis = task => task.task_type === 'analysis';
function status(task) {
  const labels = isAnalysis(task) ? {developing:'分析中', failed:'分析失败', delivered:'分析完成', delivering:'发送报告'} : {};
  return labels[task.status] || statuses[task.status] || task.status || '未知';
}
function phase(task) {
  if (task.status === 'delivered') return 'done';
  if (['failed','rejected'].includes(task.status)) return 'error';
  if (['queued','cancelled'].includes(task.status)) return 'idle';
  if (task.status?.startsWith('waiting_')) return 'wait';
  return statuses[task.status] ? 'active' : 'idle';
}
function selectTasks(tasks, filter, query, current) {
  const q = query.trim().toLowerCase();
  return tasks.filter(t => (filter === 'all' || phase(t) === filter) &&
    [t.title, t.project_name, t.requester_name, '#' + t.work_item_id, t.id]
      .some(v => String(v ?? '').toLowerCase().includes(q)))
    .sort((a,b) => Number(current.includes(b.id)) - Number(current.includes(a.id)));
}

let info, health, tasks = [], selected, detail, tab = 'session', filter = 'all';
let refreshing = false, checking = false, controlling = false, loadingLogs = false;
let detailSeq = 0, detailKey, taskError = '', detailError = '', lastList;
let generation = 0, watching = null, group = null;
let notificationTimer;
function notify(message, error = false) {
  clearTimeout(notificationTimer);
  text('notice', message);
  $('notice').title = message;
  $('notice').classList.toggle('error', error);
  notificationTimer = setTimeout(() => {text('notice',''); $('notice').title = '';}, error ? 9000 : 4500);
}

function drawHealth() {
  const online = !!health;
  const busy = online && (health.state === 'working' || health.active_count > 0 || health.current_request_ids?.length);
  const machine = health?.runner_id || info.runner || 'AutoDev';
  text('machine', machine);
  $('machine').title = machine + (online ? ' · PID ' + health.pid + ' · ' + health.version : '');
  $('connection').className = online ? 'up' : 'down';
  text('online', online ? '在线' : '离线');
  text('state', controlling ? '操作中' : !online ? (info.configured ? '未连接' : '待配置') :
    busy ? '运行中' + (health.active_count > 1 ? ' · ' + health.active_count : '') : '空闲');
  $('state').title = health?.system_release_active_count ? '正在执行系统发版' : $('state').textContent;
  const left = health?.remaining;
  const valid = Number.isFinite(left) && left >= 0 && left <= 100;
  text('remaining', valid ? '剩余 ' + left + '%' : '额度未知');
  document.querySelector('progress').value = valid ? left : 0;
  $('start').hidden = online;
  $('start').disabled = controlling || !info.configured;
  for (const id of ['restart','stop']) {
    $(id).hidden = !online;
    $(id).disabled = controlling || !!busy || !info.configured;
    $(id).title = busy ? '有任务正在运行，请在空闲后操作' : '';
  }
}
async function checkHealth() {
  if (checking) return;
  checking = true;
  const previous = health;
  try { health = await call('health'); }
  catch { health = null; }
  finally { checking = false; }
  drawHealth();
  if (health?.pid !== previous?.pid || previous === undefined) {
    if (health) refresh();
    else { drawList(); drawHeading(); }
    if (!health && !selected && tab === 'session') switchTab('logs');
    if (health && !previous && !selected && tab === 'logs') switchTab('session');
  } else if (JSON.stringify(health?.current_request_ids) !== JSON.stringify(previous?.current_request_ids)) {
    refresh();
  }
  updateWatch();
}

async function refresh() {
  if (refreshing) return;
  if (!health) { checkHealth(); if (tab === 'logs') refreshLogs(); return; }
  refreshing = true;
  $('refresh').classList.add('busy');
  const pid = health.pid;
  try {
    const data = await call('tasks');
    if (health?.pid !== pid) return;
    tasks = data;
    taskError = '';
    drawList();
    fetchDetail();
  } catch (e) {
    taskError = '任务读取失败 · ' + e.message;
    notify(taskError, true);
    drawList();
  } finally {
    refreshing = false;
    $('refresh').classList.remove('busy');
  }
}
function drawList() {
  const visible = selectTasks(tasks, filter, $('search').value, health?.current_request_ids || []);
  const previous = selected?.id;
  selected = visible.find(t => t.id === previous) || visible[0];
  const rows = visible.map(t => [t.id,t.title,t.work_item_id,t.project_name,t.status,t.task_type]);
  const signature = JSON.stringify([rows, taskError, !!health]);
  if (signature !== lastList) {
    lastList = signature;
    const items = visible.map(t => {
      const button = node('button', null, 'task');
      button.dataset.id = t.id;
      button.title = t.title || '正在读取需求';
      button.append(node('strong',button.title,'truncate'),node('span',status(t),'badge ' + phase(t)),
        node('small','#' + (t.work_item_id || '—') + ' · ' + (t.project_name || '未归类'),'truncate'));
      button.onclick = () => choose(t.id);
      return button;
    });
    const empty = tasks.length ? '未找到匹配的任务' : !health ? '连接执行器后显示任务' :
      taskError || '暂无任务';
    $('list').replaceChildren(...(items.length ? items : [node('p', empty, 'empty')]));
  }
  if (previous !== selected?.id) changeTask();
  else drawHeading();
}
function choose(id) {
  if (selected?.id === id) return;
  selected = tasks.find(t => t.id === id);
  changeTask();
}
function changeTask() {
  detail = null;
  detailError = '';
  detailKey = null;
  detailSeq++;
  $('session').replaceChildren();
  $('detail').replaceChildren();
  group = null;
  if (tab !== 'logs') tab = selected && phase(selected) !== 'active' ? 'detail' : 'session';
  drawHeading();
  switchTab(tab);
  fetchDetail();
}
async function fetchDetail() {
  if (!selected || !health) return;
  const task = selected.id;
  const key = [task,selected.updated_at,selected.status,selected.current_step,selected.current_activity].join('|');
  if (key === detailKey) return;
  detailKey = key;
  const current = ++detailSeq;
  try {
    const data = await call('detail', {task});
    if (current !== detailSeq) return;
    detail = data;
    detailError = '';
  } catch (e) {
    if (current !== detailSeq) return;
    detailKey = null;
    detailError = '任务详情暂不可用 · ' + e.message;
  }
  drawHeading();
  drawDetail();
}

function drawHeading() {
  const t = selected;
  $('byline').hidden = !t;
  $('intro').hidden = !!t;
  $('steps').hidden = !t;
  $('type').hidden = !t;
  if (!t) {
    text('number','AutoDev');
    text('project', '本机执行器');
    text('title', !info.configured ? '需要配置执行器' : !health ? '执行器未连接' :
      tasks.length ? '没有匹配的任务' : taskError ? '暂时无法获取任务' : '等待任务');
    text('intro', !info.configured ? '请运行 local-runner\\install.ps1 并完成 .env.runner 配置。' :
      !health ? '点击上方「启动」连接本机执行器。你也可以先检查下方日志。' :
      tasks.length ? '试试其他关键词，或切换到「全部」。' :
      taskError || '新任务会在这里自动显示。');
    $('title').title = '';
    return;
  }
  for (const b of $('list').querySelectorAll('button')) b.setAttribute('aria-current', b.dataset.id === t.id);
  const joint = t.joint_project_count > 1 ? ' · 联合 ' + t.joint_project_index + '/' + t.joint_project_count : '';
  text('number', 'TFS #' + (t.work_item_id || '—'));
  text('project', (t.project_name || '未归类') + joint);
  text('type', isAnalysis(t) ? '问题分析' : '自主研发');
  text('title', t.title || '正在读取需求…');
  text('branch', detail?.branch_name || '暂无分支');
  text('author', t.requester_name || '—');
  text('activity', [status(t), readable(t.current_activity)].filter(Boolean).join(' · '));
  for (const key of ['project','title','branch','activity']) $(key).title = $(key).textContent;
  const names = {validate:'准入校验',prepare:'准备环境',develop:isAnalysis(t)?'问题分析':'代码研发',
    clarify:'补充信息',submit:'提交代码',release:'构建发版',deliver:isAnalysis(t)?'分析报告':'交付'};
  const steps = detail?.steps || [];
  $('steps').hidden = !steps.length;
  $('steps').replaceChildren(...steps.map(step => {
    const item = node('li', null, step.status);
    const mark = {completed:'✓', failed:'!', skipped:'–'}[step.status] || '';
    const label = {completed:'已完成',failed:'失败',running:'进行中',skipped:'已跳过',pending:'待执行'}[step.status] || '';
    item.title = [step.name,label,readable(step.message)].filter(Boolean).join(' · ');
    item.append(node('i',mark),node('span', names[step.step_code] || step.name));
    return item;
  }));
}

function drawDetail() {
  const box = $('detail');
  const contents = [];
  const add = (value, name) => contents.push(node('div',readable(value),name));
  const heading = value => add(value,'detail-heading');
  if (detailError) add(detailError);
  if (!selected) add('从左侧选择任务查看详情。','muted');
  else if (!detail && !detailError) add(health ? '正在获取任务详情…' : '重新连接后可查看详情。','muted');
  if (detail) {
    const d = detail;
    if (d.error_message) {heading('异常信息'); add(d.error_message);}
    if (d.result_summary) {heading(isAnalysis(selected) ? '分析结论' : '研发结论'); add(d.result_summary);}
    const analysis = d.analysis_result || {};
    if (analysis.root_cause) {
      heading('根因与证据');
      add(analysis.root_cause);
      const yesNo = v => v == null ? '—' : v ? '是' : '否';
      add('可信度 ' + (analysis.confidence ?? '—') + ' · 数据问题 ' + yesNo(analysis.is_data_issue) +
          ' · 建议转研发 ' + yesNo(analysis.code_change_needed),'muted');
      for (const e of analysis.evidence || []) add([e.source,e.detail].filter(Boolean).join(' · '));
      for (const action of analysis.recommended_actions || []) add('• ' + action);
    }
    if (d.supplement_requests?.length) {
      heading('补充信息');
      for (const q of d.supplement_requests) add([q.question,q.reason,q.suggested_answer].filter(Boolean).join('\n'));
    }
    heading('任务记录');
    add([status(selected), d.id, time(d.created_at,true)].join('  ·  '));
    if (d.pr_url) add(d.pr_url);
    if (d.steps?.length) heading('执行步骤');
    for (const step of d.steps || []) {
      const label = {completed:'完成',failed:'失败',running:'执行中',skipped:'跳过',pending:'待执行'}[step.status] || step.status;
      add([time(step.started_at),step.name,label,step.duration_seconds != null ? step.duration_seconds + ' 秒' : ''].filter(Boolean).join('  '));
      if (step.message) add('  ' + step.message,'muted');
    }
    if (d.events?.length) heading('最近事件');
    for (const e of d.events || []) add(time(e.created_at) + '   ' + e.message);
  }
  const position = box.scrollTop;
  box.replaceChildren(...contents);
  box.scrollTop = position;
}

function switchTab(next) {
  tab = next;
  for (const b of $('tabs').children) {
    const active = b.dataset.tab === tab;
    $(b.dataset.tab).hidden = !active;
    b.setAttribute('aria-pressed',active);
  }
  text('source', {session:'DevCore', detail:'任务详情', logs:'runner.log'}[tab]);
  $('follow-label').hidden = tab === 'detail';
  text('console-state', tab === 'logs' ? '最近 700 行' : '');
  if (tab === 'detail') drawDetail();
  if (tab === 'logs') refreshLogs();
  updateWatch();
  scrollOutput();
}
function updateWatch() {
  const target = tab === 'session' && health && selected && !document.hidden &&
    (phase(selected) === 'active' || health.current_request_ids?.includes(selected.id)) ? selected.id : null;
  if (target !== watching) {
    watching = target;
    group = null;
    window.ipc.postMessage(JSON.stringify({id:0,action:'watch',task:target,generation:++generation}));
    if (target) {
      text('console-state','连接中…');
      if (!$('session').querySelector('.line')) $('session').replaceChildren();
    }
    $('session').classList.remove('streaming');
  }
  if (!watching && tab === 'session') {
    text('console-state', health ? '未采集' : '离线');
    if (!$('session').querySelector('.line')) {
      $('session').replaceChildren(node('div',!health ? '等待本机执行器上线…' : !selected ? '等待任务进入执行阶段…' :
        '当前没有实时输出。会话不保留历史记录，可在「任务详情」查看步骤和结论。','muted'));
    }
  }
  document.querySelector('.bar').classList.toggle('live',
    tab === 'logs' ? !!health : tab === 'session' && $('session').classList.contains('streaming'));
}
function streamResult(msg) {
  if (generation !== msg.generation || !watching || watching !== selected?.id) return;
  const output = $('session');
  const live = !msg.error;
  output.classList.toggle('streaming',live);
  document.querySelector('.bar').classList.toggle('live', live);
  text('console-state',live ? '实时' : '会话断开，正在重连…');
  if (!live) { group = null; return; }
  if (!output.querySelector('.line') && !msg.events.length) {
    if (!output.querySelector('.muted')) output.replaceChildren(node('div','已连接，等待新的会话输出…','muted'));
    return;
  }
  if (!output.querySelector('.line')) output.replaceChildren();
  for (const event of msg.events) {
    const value = readable(event.content);
    if (!value) continue;
    const key = JSON.stringify([event.group,event.kind]);
    if (event.delta && event.group && group === key && output.lastElementChild) {
      output.lastElementChild.lastElementChild.append(value);
    } else {
      const line = node('div',null,'line ' + event.kind);
      const stamp = node('time',time(event.at));
      const body = node('span',(event.kind === 'command' ? '> ' : '') + value);
      line.append(stamp,body);
      output.append(line);
    }
    group = key;
    while (output.childElementCount > 700) output.firstElementChild.remove();
    const tail = output.lastElementChild.lastElementChild;
    if (tail.textContent.length > 128000) tail.textContent = '…' + tail.textContent.slice(-96000);
  }
  if (msg.events.length) scrollOutput();
}
function scrollOutput() {
  if (tab !== 'detail' && $('follow').checked) $(tab).scrollTop = $(tab).scrollHeight;
}
async function refreshLogs() {
  if (loadingLogs || tab !== 'logs') return;
  loadingLogs = true;
  try {
    const value = readable(await call('logs'));
    if ($('logs').textContent !== value) {
      const top = $('logs').scrollTop;
      text('logs',value);
      $('logs').scrollTop = top;
      scrollOutput();
    }
  } catch (e) {text('logs',e.message);}
  finally {loadingLogs = false;}
}
function copyOutput() {
  const value = $(tab).innerText;
  if (!value.trim()) return notify('当前没有可复制的内容。');
  const area = node('textarea');
  area.value = value;
  area.style.cssText = 'position:fixed;left:-9999px';
  document.body.append(area);
  area.select();
  const ok = document.execCommand('copy');
  area.remove();
  notify(ok ? '已复制当前输出' : '请选中文本并按 Ctrl+C 复制', !ok);
}

let operation;
function confirmControl(next) {
  operation = next;
  text('question', next === 'stop' ? '停止本机执行器？' : '重启本机执行器？');
  text('warning', next === 'stop' ? '停止后暂时无法接收新任务。若已配置计划任务，Windows 可能会在下次定时检查时自动恢复运行。' :
    '重启会暂时断开本机连接。有任务正在执行时会取消操作。');
  text('accept', next === 'stop' ? '停止执行器' : '重启执行器');
  $('confirm').showModal();
}
async function control(operation) {
  if (controlling) return;
  controlling = true;
  drawHealth();
  try {notify(await call('control',{operation}));}
  catch (e) {notify(e.message,true);}
  finally {controlling = false; drawHealth(); checkHealth();}
}

let projects = [], editing = false;
function editProject() {
  const item = projects[$('projects').selectedIndex];
  $('keywords').value = item?.aliases?.join('\n') || '';
  $('save').disabled = !item;
  $('keywords').disabled = !item;
  $('projects').disabled = !item;
  text('edit-status',item ? '每行一个别名。保存后会随下一次心跳同步。' : '本机尚未配置项目。');
}
async function openEditor() {
  $('projects').replaceChildren();
  $('keywords').value = '';
  $('save').disabled = $('keywords').disabled = true;
  text('edit-status','正在读取项目…');
  $('editor').showModal();
  try {
    projects = await call('aliases');
    for (const item of projects) $('projects').add(new Option(item.name || item.key,item.key));
    editProject();
  } catch (e) {text('edit-status',e.message);}
}
async function saveAliases() {
  const item = projects[$('projects').selectedIndex];
  if (!item || editing) return;
  editing = true;
  $('projects').disabled = $('keywords').disabled = $('save').disabled = $('close-editor').disabled = true;
  try {
    const aliases = $('keywords').value.split(/\r?\n/);
    const updated = await call('saveAliases',{key:item.key, previous:item.aliases || [], aliases});
    $('editor').close();
    notify('已保存 ' + updated.length + ' 个别名，等待执行器同步。');
  } catch (e) {text('edit-status',e.message);}
  finally {
    editing = false;
    $('keywords').disabled = $('save').disabled = $('close-editor').disabled = false;
    $('projects').disabled = $('keywords').value !== (item.aliases || []).join('\n');
  }
}

async function init() {
  info = await call('info');
  text('address','127.0.0.1:' + info.port);
  $('address').title = 'AutoDev 桌面端 ' + info.version;
  $('refresh').onclick = () => {detailKey = null;refresh();};
  $('search').oninput = drawList;
  for (const button of $('filters').children) button.onclick = () => {
    filter = button.dataset.filter;
    for (const other of $('filters').children) other.setAttribute('aria-pressed',other === button);
    drawList();
  };
  for (const button of $('tabs').children) button.onclick = () => switchTab(button.dataset.tab);
  $('start').onclick = () => control('start');
  $('restart').onclick = () => confirmControl('restart');
  $('stop').onclick = () => confirmControl('stop');
  $('cancel').onclick = () => $('confirm').close();
  $('accept').onclick = () => {$('confirm').close();control(operation);};
  $('aliases').onclick = openEditor;
  $('projects').onchange = editProject;
  $('keywords').oninput = () => {
    const item = projects[$('projects').selectedIndex];
    const dirty = item && $('keywords').value !== (item.aliases || []).join('\n');
    $('projects').disabled = !!dirty;
    text('edit-status',dirty ? '切换项目前请保存别名，或点击取消放弃本次编辑。' : '每行一个别名。保存后会随下一次心跳同步。');
  };
  $('save').onclick = saveAliases;
  $('close-editor').onclick = () => $('editor').close();
  $('editor').oncancel = event => {if (editing) event.preventDefault();};
  $('editor').onkeydown = event => {
    if (event.ctrlKey && event.key.toLowerCase() === 's') {event.preventDefault();$('save').click();}
  };
  $('copy').onclick = copyOutput;
  $('follow').onchange = scrollOutput;
  document.addEventListener('visibilitychange', () => {updateWatch();if (!document.hidden) checkHealth();});
  document.addEventListener('keydown', event => {
    if (event.ctrlKey && event.key.toLowerCase() === 'f' && !document.querySelector('dialog[open]')) {
      event.preventDefault(); $('search').focus(); $('search').select();
    }
  });
  switchTab('session');
  await checkHealth();
  setInterval(checkHealth,2500);
  setInterval(() => {if (health && !document.hidden) refresh();},5000);
  setInterval(() => {if (!document.hidden) refreshLogs();},4000);
}
init().catch(e => notify(e.message,true));

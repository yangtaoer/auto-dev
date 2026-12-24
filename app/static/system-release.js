(function () {
  const view = document.querySelector('#view-system-releases');
  if (!view) return;

  const endpoint = '/api/system-releases';
  const form = view.querySelector('#system-release-form');
  const picker = view.querySelector('#system-release-picker');
  const search = view.querySelector('#system-release-search');
  const choices = view.querySelector('#system-release-choices');
  const picked = view.querySelector('#system-release-picked');
  const submit = view.querySelector('#system-release-submit');
  const notice = view.querySelector('#system-release-feedback');
  const history = view.querySelector('#system-release-history');
  const columnCount = history.closest('table').tHead.rows[0].cells.length;
  const nav = document.querySelector('button[data-view="system-releases"]');
  const dialog = view.querySelector('#system-release-detail');
  const closeButton = view.querySelector('#system-release-close');
  const detailTitle = view.querySelector('#system-release-detail-title');
  const detailContent = view.querySelector('#system-release-detail-content');

  const mobile = document.body.classList.contains('release-mobile');
  let data = {targets: [], releases: []};
  const selection = new Set();
  let signature = '', historyMarkup = '', detailMarkup = '';
  let pending = null, detailRead = null, detailId = null;
  let detailTrigger = null;
  let timer = null, attempt = null, submitting = false;
  let noticeTimer;
  let formMessage = '', loadError = '';

  const active = () => document.body.dataset.view === 'system-releases';
  const targetId = target => target.runner_id + '/' + target.key;
  const selected = () => data.targets.filter(target => selection.has(targetId(target)));
  const channelName = {tfs: 'TFS 管道', local: '本地打包', demo: '演示'};
  const targetName = (name, component) => component ? name + ' · ' + component : name;
  const branchList = record => record?.branches?.join('、') || '—';
  const statuses = {queued: '等待执行', succeeded: '发版成功', failed: '发版失败', interrupted: '待核对'};
  const stages = {build: '构建中', verify: '校验中', upload: '上传中', deploy: '部署中'};
  const isRunning = release => release.status === 'queued' || release.status === 'running';
  const detailOpen = () => dialog.hasAttribute('open');

  const releaseDate = new Intl.DateTimeFormat('zh-CN', {
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
    hourCycle: 'h23', timeZone: 'Asia/Shanghai',
  });
  const releaseFullDate = new Intl.DateTimeFormat('zh-CN', {
    dateStyle: 'medium', timeStyle: 'medium', timeZone: 'Asia/Shanghai',
  });
  const releaseClock = new Intl.DateTimeFormat('zh-CN', {
    hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23', timeZone: 'Asia/Shanghai',
  });
  const format = (value, formatter) => {
    const time = new Date(value);
    return !value || Number.isNaN(time.valueOf()) ? '—' : formatter.format(time);
  };
  const escape = value => String(value ?? '').replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[char]);
  const displayDate = value => format(value, releaseDate);
  const displayTime = value => format(value, mobile ? releaseClock : releaseFullDate);

  async function request(url, options = {}) {
    if (!mobile) return api(url, options);
    const controller = options.method ? null : new AbortController();
    const timeout = controller ? setTimeout(() => controller.abort(), 15000) : null;
    try {
      const response = await fetch(url, {
        ...options, signal: controller?.signal, cache: 'no-store', credentials: 'same-origin',
        headers: options.body ? {'Content-Type': 'application/json'} : {},
      });
      if (response.status === 401) {
        location.reload();
        throw new Error('登录已失效，请重新登录。');
      }
      const result = await response.json().catch(() => null);
      if (!response.ok || !result) {
        throw new Error(typeof result?.detail === 'string' ? result.detail : '发版服务暂不可用，请重试。');
      }
      return result;
    } catch (error) {
      if (error.name === 'AbortError') throw new Error('读取超时，请检查网络后重试。');
      if (error instanceof TypeError) throw new Error('连接失败，请检查网络后重试。');
      throw error;
    } finally {
      clearTimeout(timeout);
    }
  }

  function badge(status, label) {
    return `<span class="system-release-state" data-status="${escape(status)}">${escape(label)}</span>`;
  }

  function packageBadge(release) {
    if (release.status === 'running' && release.packages?.length) return badge('succeeded', '已发包');
    const label = release.status === 'running' ? stages[release.stage]
      : release.status === 'succeeded' && release.channel ? (release.simulated ? '演示完成' : '已发包') : statuses[release.status];
    return badge(release.status, label || '执行中');
  }

  function deploymentBadge(release) {
    const status = release.deployment?.status;
    const outcomes = {
      deployed: ['succeeded', '部署成功'], failed: ['failed', '部署失败'],
      unknown: ['interrupted', '部署待核对'], external: ['queued', 'TFS 状态待查'],
    };
    if (outcomes[status]) return badge(...outcomes[status]);
    if (status === 'none' || !release.has_deployment) return '';
    if (release.status === 'running' && release.stage === 'deploy') return badge('running', '部署中');
    if (isRunning(release)) return badge('queued', '待部署');
    return release.environment?.includes('TFS 自动部署') ? badge('queued', 'TFS 状态待查')
      : badge('queued', '部署结果待查');
  }

  function newId() {
    if (crypto.randomUUID) return crypto.randomUUID();
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
    return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-');
  }

  function renderSelection() {
    const targets = selected();
    const distinct = values => [...new Set(values)].join('、') || '—';
    view.querySelector('#system-release-branches').textContent = distinct(targets.flatMap(target => target.branches));
    view.querySelector('#system-release-environment').textContent = distinct(targets.map(target => target.environment));
    picked.textContent = targets.length === 1 ? targetName(targets[0].name, targets[0].component)
      : targets.length ? `已选 ${targets.length} 项` : '选择打包目标';
    submit.disabled = submitting || !targets.length || targets.some(target => target.active);
    submit.querySelector('span').textContent = submitting ? '正在发起…' : targets.length > 1 ? `开始发版（${targets.length}）` : '开始发版';
    if (mobile && !submitting) submit.querySelector('span').textContent = targets.length > 1 ? `核对并发版（${targets.length}）` : '核对并发版';
    const message = formMessage || loadError || (targets.some(target => target.active) ? '部分选项已有任务，请调整选择。' : '');
    notice.textContent = message;
    notice.classList.toggle('system-release-error', Boolean(formMessage || loadError));
    notice.hidden = !message;
  }

  function renderTargets() {
    const query = search.value.trim().toLocaleLowerCase();
    for (const id of selection) {
      if (!data.targets.some(target => targetId(target) === id)) selection.delete(id);
    }
    const targets = data.targets.filter(target => [target.name, target.component, target.pipeline_name, channelName[target.channel]]
      .some(value => String(value || '').toLocaleLowerCase().includes(query)));
    const options = JSON.stringify([targets, submitting]);
    if (options === signature) return;
    signature = options;
    const focused = document.activeElement?.dataset.packageId;
    choices.innerHTML = targets.length ? targets.map(target => {
      const id = targetId(target);
      const label = targetName(target.name, target.component);
      const meta = [channelName[target.channel], branchList(target), target.pipeline_name].filter(Boolean).join(' · ');
      return `<label class="system-release-choice">
        <input type="checkbox" name="package" data-package-id="${escape(id)}"
               ${selection.has(id) ? 'checked' : ''} ${target.active || submitting ? 'disabled' : ''}>
        <span><b>${escape(label)}</b><small>${escape(meta)}${target.active ? ' · 任务进行中' : ''}</small></span>
      </label>`;
    }).join('') : `<p>${data.targets.length ? '没有匹配的打包目标' : '等待执行器同步打包目标'}</p>`;
    if (focused) [...choices.querySelectorAll('[data-package-id]')].find(node => node.dataset.packageId === focused)?.focus();
  }

  function historyNotice(message) {
    return `<tr role="row"><td colspan="${columnCount}">${escape(message)}</td></tr>`;
  }

  function historyFocus(id, action) {
    const row = history.querySelector(`[data-release-row="${CSS.escape(id)}"]`);
    return row?.querySelector(`[data-release-action="${CSS.escape(action)}"]`)
      || row?.querySelector('[data-release-action="detail"]');
  }

  function render() {
    renderTargets();
    renderSelection();
    const now = Date.now();
    const markup = data.releases.length ? data.releases.map(release => historyRow(release, now)).join('')
      : historyNotice('暂无发版记录');
    if (markup !== historyMarkup) {
      const focused = document.activeElement;
      const id = focused?.closest('[data-release-row]')?.dataset.releaseRow;
      const action = focused?.dataset.releaseAction;
      historyMarkup = markup;
      history.innerHTML = markup;
      if (id && action) historyFocus(id, action)?.focus({preventScroll: true});
    }
  }

  function safeLink(value) {
    if (!value) return '';
    try {
      const url = new URL(value);
      return ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password ? url.href : '';
    } catch (_) {
      return '';
    }
  }

  function link(value, label, title = '', action = '') {
    const url = safeLink(value);
    if (!url) return '';
    return `<a href="${escape(url)}" target="_blank" rel="noopener noreferrer"
      ${title ? `title="${escape(title)}"` : ''} ${action ? `data-release-action="${escape(action)}"` : ''}>${escape(label)}</a>`;
  }

  function historyButton(release, label, action) {
    const accessible = action === 'detail' ? `查看 ${targetName(release.project_name, release.component)} 发版详情` : label;
    return `<button class="text-button" type="button" data-release-id="${escape(release.id)}"
      data-release-action="${action}" aria-label="${escape(accessible)}">${escape(label)}</button>`;
  }

  function releaseTime(value) {
    return `<time datetime="${escape(value)}" title="${escape(format(value, releaseFullDate))}">${escape(displayDate(value))}</time>`;
  }

  function duration(release, now) {
    const start = Date.parse(release.started_at);
    const end = release.completed_at ? Date.parse(release.completed_at) : (release.status === 'running' ? now : NaN);
    if (!Number.isFinite(start) || !Number.isFinite(end) || end < start) return '';
    const seconds = Math.floor((end - start) / 1000);
    const minutes = Math.floor(seconds / 60);
    const hours = Math.floor(minutes / 60);
    if (hours) return `${hours} 小时 ${minutes % 60} 分`;
    return minutes ? `${minutes} 分 ${seconds % 60} 秒` : (seconds ? `${seconds} 秒` : '不足 1 秒');
  }

  function bytesLabel(bytes) {
    if (!(bytes > 0)) return '';
    const units = ['B', 'KB', 'MB', 'GB', 'TB'];
    const index = Math.min(units.length - 1, Math.floor(Math.log(bytes) / Math.log(1024)));
    return `${(bytes / 1024 ** index).toLocaleString('zh-CN', {maximumFractionDigits: 1})} ${units[index]}`;
  }

  const isExpired = (asset, now) => Boolean(asset.expires_at) && Date.parse(asset.expires_at) <= now;

  function historyArtifacts(release, now) {
    const builds = (release.builds || []).filter(build => build.id);
    const packages = release.packages || [];
    const valid = packages.filter(asset => !isExpired(asset, now) && safeLink(asset.url));
    const expired = packages.filter(asset => isExpired(asset, now)).length;
    const tfsArtifacts = [...new Set(builds.map(build => safeLink(build.artifacts_url)).filter(Boolean))];
    const buildNumbers = builds.slice(0, 2).map((build, index) => {
      const label = `Build #${build.id}`;
      return link(build.results_url, label, build.pipeline || '', `build-${index}`) || `<span>${escape(label)}</span>`;
    });
    if (builds.length > 2) buildNumbers.push(historyButton(release, `+${builds.length - 2} 构建`, 'builds'));
    const links = [];
    if (valid.length === 1) links.push(link(valid[0].url, 'OSS 下载', valid[0].name, 'oss'));
    if (valid.length > 1) links.push(historyButton(release, `${valid.length} 个 OSS 包`, 'oss'));
    if (tfsArtifacts.length === 1) links.push(link(tfsArtifacts[0], 'TFS 产物', '', 'tfs'));
    if (tfsArtifacts.length > 1) links.push(historyButton(release, `${tfsArtifacts.length} 份 TFS 产物`, 'tfs'));
    if (expired) links.push(`<span class="system-release-history-note">${valid.length ? `${expired} 个包已到期` : 'OSS 已到期'}</span>`);
    const size = bytesLabel(packages.reduce((total, asset) => total + (Number.isFinite(asset.size) ? asset.size : 0), 0));
    return [
      buildNumbers.length ? `<div class="system-release-history-links system-release-build-numbers">${buildNumbers.join('')}</div>` : '',
      links.length ? `<div class="system-release-history-links">${links.join('')}</div>` : '',
      size ? `<small class="system-release-kind">${packages.length} 个包 · ${size}</small>` : '',
    ].join('') || '—';
  }

  function historyRow(release, now) {
    const name = targetName(release.project_name, release.component);
    const channel = channelName[release.channel] || (release.simulated ? channelName.demo : channelName.tfs);
    const pipeline = release.pipeline_name || (release.builds?.length === 1 ? release.builds[0].pipeline : '');
    const source = [channel, pipeline].filter(Boolean).join(' · ');
    const elapsed = duration(release, now);
    const deployment = deploymentBadge(release);
    const cell = (column, label, html) => `<td role="cell" data-column="${column}">
      ${label ? `<span class="system-release-mobile-label" aria-hidden="true">${label}</span>` : ''}${html}</td>`;
    return `<tr role="row" data-release-row="${escape(release.id)}">
      ${cell('target', '', `<strong>${escape(name)}</strong><small class="system-release-kind" title="${escape(source)}">${escape(source)}</small>`)}
      ${cell('branch', '来源分支', `<span>${escape(branchList(release))}</span>`)}
      ${cell('owner', '发起人', `<span>${escape(release.requester || '—')}</span>
        ${release.runner_id ? `<small class="system-release-kind" title="执行器">${escape(release.runner_id)}</small>` : ''}`)}
      ${cell('time', '', `<div>发起 ${releaseTime(release.created_at)}</div>
        ${release.completed_at ? `<div class="system-release-kind">完成 ${releaseTime(release.completed_at)}</div>` : ''}
        ${elapsed ? `<small class="system-release-kind">耗时 ${elapsed}</small>` : ''}`)}
      ${cell('state', '', packageBadge(release)
        + (release.activity ? `<small class="system-release-history-note" title="${escape(release.activity)}">${escape(release.activity)}</small>` : ''))}
      ${cell('deployment', '部署环境', `<span>${escape(release.environment || '—')}</span>
        ${deployment ? `<div class="system-release-deployment-status" title="${escape(release.deployment?.message || '')}">${deployment}</div>` : ''}`)}
      ${cell('files', '构建与产物', historyArtifacts(release, now))}
      ${cell('action', '', historyButton(release, '查看详情', 'detail'))}
    </tr>`;
  }

  function renderDetail(release) {
    detailTitle.textContent = targetName(release.project_name, release.component) + ' · 发版详情';
    const builds = release.builds.map(build => {
      const services = build.deployments.map(service => link(
        service.url, service.environment ? `打开${service.environment}` : 'TFS 部署地址', service.notice,
      )).join('');
      return `<li>
        <b>${escape(build.pipeline || '发版流水线')}</b> · Build #${escape(build.id)}
        <div class="system-release-build-links">${link(build.results_url, '查看构建')}${link(build.artifacts_url, 'TFS 管道产物')}${services}</div>
      </li>`;
    }).join('');
    const output = release.output.map(entry => `<li>
      <time datetime="${escape(entry.at)}">${escape(displayTime(entry.at))}</time>${escape(entry.message)}
    </li>`).join('');
    const packages = (release.packages || []).map(asset => {
      const expired = isExpired(asset, Date.now());
      return `<li><b>${escape(asset.name)}</b>${asset.size ? ` · ${bytesLabel(asset.size)}` : ''} ·
        ${expired ? '下载已到期' : link(asset.url, 'OSS 下载（7 天）')}</li>`;
    }).join('');
    const markup = `
      <div class="system-release-summary">${packageBadge(release)}${deploymentBadge(release)}
        <span>${escape(branchList(release))}</span><span>${escape(release.environment)}</span>
        <span>${escape(release.requester)} · ${escape(displayDate(release.created_at))}</span>
      </div>
      ${release.error_message ? `<p class="system-release-message system-release-error">${escape(release.error_message)}</p>` : ''}
      ${release.deployment?.message ? `<p class="system-release-message">${escape(release.deployment.message)}</p>` : ''}
      ${packages ? `<section><h3>交付包</h3><ul class="system-release-builds">${packages}</ul></section>` : ''}
      ${builds ? `<section><h3>流水线与产物</h3><ul class="system-release-builds">${builds}</ul></section>` : ''}
      ${!release.deployment?.message && release.status === 'succeeded' && release.environment.includes('TFS 自动部署')
        ? '<p class="system-release-message muted">TFS 部署由项目配置触发，进度以 TFS 为准。</p>' : ''}
      ${output ? `<section><h3>执行进度</h3><ul class="system-release-output">${output}</ul></section>` : ''}`;
    if (markup !== detailMarkup) {
      detailMarkup = markup;
      detailContent.innerHTML = markup;
    }
  }

  function refreshDetail() {
    const id = detailId;
    if (!id || !detailOpen()) return Promise.resolve();
    if (detailRead?.id === id) return detailRead.promise;
    const reading = {id, promise: null};
    detailRead = reading;
    reading.promise = request(`${endpoint}/${id}`).then(({release}) => {
      if (detailRead === reading && detailId === id && detailOpen()) renderDetail(release);
    }).catch(error => {
      if (detailRead === reading && detailId === id && !detailMarkup) detailContent.textContent = error.message;
    }).finally(() => {
      if (detailRead === reading) detailRead = null;
    });
    return reading.promise;
  }

  function schedule() {
    clearTimeout(timer);
    if (active() && !document.hidden) {
      const busy = data.releases.some(isRunning) || data.targets.some(target => target.active);
      timer = setTimeout(open, busy ? 3500 : 15000);
    }
  }

  function open() {
    if (pending) return pending;
    pending = request(endpoint).then(result => {
      const running = new Set(data.releases.filter(isRunning).map(release => release.id));
      data = {...result, targets: result.targets || []};
      loadError = '';
      render();
      const completed = data.releases.find(item => running.has(item.id) && item.status === 'succeeded');
      if (completed && active() && !detailOpen()) {
        const row = history.querySelector(`[data-release-row="${CSS.escape(completed.id)}"]`);
        window.AutoDevMotion?.burst(row?.querySelector('[data-column="state"]'));
      }
    }).catch(error => {
      loadError = error.message;
      renderSelection();
      if (!historyMarkup) history.innerHTML = historyNotice('发版记录暂时无法读取');
    }).finally(() => {
      pending = null;
      schedule();
    });
    void refreshDetail();
    return pending;
  }

  search.addEventListener('input', renderTargets);
  choices.addEventListener('change', event => {
    const id = event.target.dataset.packageId;
    if (!id) return;
    if (event.target.checked) selection.add(id);
    else selection.delete(id);
    formMessage = '';
    renderSelection();
  });
  document.addEventListener('pointerdown', event => {
    if (picker.open && !form.contains(event.target)) picker.open = false;
  });
  picker.addEventListener('keydown', event => {
    if (event.key === 'Escape') { picker.open = false; picker.querySelector('summary').focus(); }
  });

  form.addEventListener('submit', async event => {
    event.preventDefault();
    const targets = selected();
    if (!targets.length || targets.some(target => target.active) || submitting) return;
    const picks = targets.map(target => ({target_key: target.key, runner_id: target.runner_id, plan_sha256: target.plan_sha256}));
    if (mobile) {
      const confirm = document.getElementById('mobile-release-confirm');
      if (confirm.open) return;
      confirm.querySelector('p').textContent = targets.map(target =>
        [targetName(target.name, target.component), '来源分支 · ' + branchList(target),
          '部署环境 · ' + (target.environment || '—')].join('\n')).join('\n\n');
      confirm.returnValue = '';
      confirm.showModal();
      await new Promise(resolve => confirm.addEventListener('close', resolve, {once: true}));
      if (confirm.returnValue !== 'confirm') return;
      const current = selected();
      if (current.length !== picks.length || current.some((target, i) => target.active ||
          target.key !== picks[i].target_key || target.runner_id !== picks[i].runner_id ||
          target.plan_sha256 !== picks[i].plan_sha256)) {
        formMessage = '打包目标已更新，请重新核对。';
        renderSelection();
        return;
      }
    }
    if (!attempt || JSON.stringify(attempt.targets) !== JSON.stringify(picks)) {
      attempt = {id: newId(), targets: picks};
    }
    submitting = true;
    formMessage = '';
    renderTargets();
    renderSelection();
    try {
      const {releases} = await request(endpoint + '/batches', {method: 'POST', body: JSON.stringify(attempt)});
      attempt = null;
      for (const target of targets) target.active = true;
      const identifiers = new Set(releases.map(release => release.id));
      data.releases = [...releases, ...data.releases.filter(item => !identifiers.has(item.id))];
      selection.clear();
      picker.open = false;
      render();
      if (mobile) {
        const notice = document.getElementById('notice');
        notice.textContent = `已提交 ${releases.length} 项发版`;
        clearTimeout(noticeTimer);
        noticeTimer = setTimeout(() => { notice.textContent = ''; }, 4000);
      } else {
        toast(`已提交 ${releases.length} 项发版`);
      }
    } catch (error) {
      formMessage = error.message;
    } finally {
      submitting = false;
      renderTargets();
      renderSelection();
      if (pending) await pending;
      if (active()) void open();
    }
  });

  function showDetail(id, trigger = null) {
    detailId = id;
    detailTrigger = trigger;
    detailMarkup = '';
    detailTitle.textContent = '发版详情';
    detailContent.textContent = '正在读取发版详情…';
    if (typeof dialog.showModal === 'function') {
      if (!detailOpen()) dialog.showModal();
    } else {
      dialog.classList.add('system-release-dialog-fallback');
      dialog.setAttribute('open', '');
      closeButton.focus();
    }
    void refreshDetail();
  }

  function detailClosed() {
    if (active() && detailTrigger) {
      const trigger = detailTrigger.isConnected ? detailTrigger : historyFocus(detailId, detailTrigger.dataset.releaseAction);
      trigger?.focus({preventScroll: true});
    }
    detailId = null;
    detailTrigger = null;
  }

  function closeDetail() {
    if (!detailOpen()) return;
    if (typeof dialog.close === 'function') dialog.close();
    else {
      dialog.removeAttribute('open');
      detailClosed();
    }
  }

  history.addEventListener('click', event => {
    const trigger = event.target.closest('[data-release-id]');
    if (trigger) showDetail(trigger.dataset.releaseId, trigger);
  });
  closeButton.addEventListener('click', closeDetail);
  dialog.addEventListener('close', detailClosed);
  dialog.addEventListener('keydown', event => {
    if (event.key === 'Escape' && dialog.classList.contains('system-release-dialog-fallback')) closeDetail();
  });

  document.addEventListener('autodev:view', () => {
    if (active()) {
      nav?.setAttribute('aria-current', 'page');
    } else {
      nav?.removeAttribute('aria-current');
      clearTimeout(timer);
      closeDetail();
    }
  });
  document.addEventListener('visibilitychange', () => {
    if (active() && !document.hidden) void open();
    else clearTimeout(timer);
  });
  window.addEventListener('pagehide', () => clearTimeout(timer));
  if (mobile) {
    document.getElementById('system-release-refresh').addEventListener('click', open);
    window.addEventListener('pageshow', event => { if (event.persisted) void open(); });
    void open();
  }
  window.SystemRelease = {open};
  const requested = new URLSearchParams(location.search).get('release') || '';
  if (/^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i.test(requested)) {
    if (!mobile) switchView('system-releases');
    showDetail(requested);
  }
})();

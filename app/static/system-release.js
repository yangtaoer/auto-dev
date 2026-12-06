(function () {
  const view = document.querySelector('#view-system-releases');
  if (!view) return;

  const endpoint = '/api/system-releases';
  const form = view.querySelector('#system-release-form');
  const select = form.elements.project_id;
  const submit = view.querySelector('#system-release-submit');
  const notice = view.querySelector('#system-release-feedback');
  const history = view.querySelector('#system-release-history');
  const nav = document.querySelector('button[data-view="system-releases"]');
  const dialog = view.querySelector('#system-release-detail');
  const closeButton = view.querySelector('#system-release-close');
  const detailTitle = view.querySelector('#system-release-detail-title');
  const detailContent = view.querySelector('#system-release-detail-content');

  const mobile = document.body.classList.contains('release-mobile');
  let data = {projects: [], releases: []};
  let signature = '', historyMarkup = '', detailMarkup = '';
  let pending = null, detailRead = null, detailId = null;
  let detailTrigger = null;
  let timer = null, attempt = null, submitting = false;
  let noticeTimer;
  let formMessage = '', loadError = '';

  const active = () => document.body.dataset.view === 'system-releases';
  const selected = () => data.projects.find(project => String(project.id) === select.value);
  const branchList = record => record?.branches.join('、') || '—';
  const statuses = {queued: '等待执行', succeeded: '发版成功', failed: '发版失败', interrupted: '待核对'};
  const stages = {build: '构建中', verify: '校验中', deploy: '部署中'};
  const isRunning = release => release.status === 'queued' || release.status === 'running';
  const detailOpen = () => dialog.hasAttribute('open');

  const releaseDate = new Intl.DateTimeFormat('zh-CN', {
    dateStyle: 'short', timeStyle: 'short', timeZone: 'Asia/Shanghai',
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
  const displayDate = value => mobile ? format(value, releaseDate) : fmt(value);
  const displayTime = value => mobile ? format(value, releaseClock) : fmtStepTime(value);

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

  function badge(release) {
    const label = release.status === 'running' ? stages[release.stage] : statuses[release.status];
    return `<span class="system-release-state" data-status="${escape(release.status)}">${escape(label || '执行中')}</span>`;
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
    const project = selected();
    view.querySelector('#system-release-branches').textContent = branchList(project);
    view.querySelector('#system-release-environment').textContent = project?.environment || '—';
    select.disabled = submitting || data.projects.length === 0;
    submit.disabled = submitting || !project || project.active;
    submit.querySelector('span').textContent = submitting ? '正在发起…' : '开始发版';
    const message = formMessage || loadError || (project?.active ? '该系统已有发版任务。' : '');
    notice.textContent = message;
    notice.classList.toggle('system-release-error', Boolean(formMessage || loadError));
    notice.hidden = !message;
  }

  function render() {
    const options = JSON.stringify(data.projects.map(project => [project.id, project.name]));
    if (options !== signature) {
      const previous = select.value;
      signature = options;
      select.replaceChildren(
        new Option(data.projects.length ? '请选择系统' : '暂无已配置发版的系统', ''),
        ...data.projects.map(project => new Option(project.name, project.id)),
      );
      if (data.projects.some(project => String(project.id) === previous)) select.value = previous;
    }
    renderSelection();
    const markup = data.releases.length ? data.releases.map(release => `
      <tr>
        <td>${escape(release.project_name)}</td>
        <td>${escape(branchList(release))}</td>
        <td><time datetime="${escape(release.created_at)}">${escape(displayDate(release.created_at))}</time></td>
        <td>${badge(release)}</td>
        <td><button class="text-button" type="button" data-release-id="${escape(release.id)}"
          aria-label="${escape(`查看 ${release.project_name} 发版详情`)}">查看详情</button></td>
      </tr>`).join('') : '<tr><td colspan="5">暂无发版记录</td></tr>';
    if (markup !== historyMarkup) {
      const focusedId = document.activeElement?.dataset.releaseId;
      historyMarkup = markup;
      history.innerHTML = markup;
      if (focusedId) history.querySelector(`[data-release-id="${CSS.escape(focusedId)}"]`)?.focus();
    }
  }

  function link(value, label, title = '') {
    if (!value) return '';
    try {
      const url = new URL(value);
      if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) return '';
      return `<a href="${escape(url.href)}" target="_blank" rel="noopener noreferrer"
        ${title ? `title="${escape(title)}"` : ''}>${escape(label)}</a>`;
    } catch (_) {
      return '';
    }
  }

  function renderDetail(release) {
    detailTitle.textContent = `${release.project_name} · 发版详情`;
    const builds = release.builds.map(build => {
      const services = build.deployments.map(service => link(
        service.url, service.environment ? `打开${service.environment}` : 'TFS 部署地址', service.notice,
      )).join('');
      return `<li>
        <b>${escape(build.pipeline || '发版流水线')}</b> · Build #${escape(build.id)}
        <div class="system-release-build-links">${link(build.results_url, '查看构建')}${link(build.artifacts_url, '查看产物')}${services}</div>
      </li>`;
    }).join('');
    const output = release.output.map(entry => `<li>
      <time datetime="${escape(entry.at)}">${escape(displayTime(entry.at))}</time>${escape(entry.message)}
    </li>`).join('');
    const markup = `
      <div class="system-release-summary">${badge(release)}
        <span>${escape(branchList(release))}</span><span>${escape(release.environment)}</span>
        <span>${escape(release.requester)} · ${escape(displayDate(release.created_at))}</span>
      </div>
      ${release.error_message ? `<p class="system-release-message system-release-error">${escape(release.error_message)}</p>` : ''}
      ${builds ? `<section><h3>流水线与产物</h3><ul class="system-release-builds">${builds}</ul></section>` : ''}
      ${release.status === 'succeeded' && release.environment.includes('TFS 自动部署')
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
      const busy = data.releases.some(isRunning) || data.projects.some(project => project.active);
      timer = setTimeout(open, busy ? 3500 : 15000);
    }
  }

  function open() {
    if (pending) return pending;
    pending = request(endpoint).then(result => {
      data = result;
      loadError = '';
      render();
    }).catch(error => {
      loadError = error.message;
      renderSelection();
      if (!historyMarkup) history.innerHTML = '<tr><td colspan="5">发版记录暂时无法读取</td></tr>';
    }).finally(() => {
      pending = null;
      schedule();
    });
    void refreshDetail();
    return pending;
  }

  select.addEventListener('change', () => {
    formMessage = '';
    renderSelection();
  });

  form.addEventListener('submit', async event => {
    event.preventDefault();
    const project = selected();
    if (!project || project.active || submitting) return;
    if (!attempt || attempt.project_id !== project.id || attempt.plan_sha256 !== project.plan_sha256) {
      attempt = {id: newId(), project_id: project.id, plan_sha256: project.plan_sha256};
    }
    submitting = true;
    formMessage = '';
    renderSelection();
    try {
      const {release} = await request(endpoint, {method: 'POST', body: JSON.stringify(attempt)});
      attempt = null;
      if (isRunning(release)) project.active = true;
      data.releases = [release, ...data.releases.filter(item => item.id !== release.id)];
      render();
      if (mobile) {
        const notice = document.getElementById('notice');
        notice.textContent = '系统发版已提交';
        clearTimeout(noticeTimer);
        noticeTimer = setTimeout(() => { notice.textContent = ''; }, 4000);
      } else {
        toast('系统发版已提交');
      }
    } catch (error) {
      formMessage = error.message;
    } finally {
      submitting = false;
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
    detailId = null;
    if (active()) detailTrigger?.focus();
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

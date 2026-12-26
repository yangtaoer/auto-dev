// The signed-in workspace and its two assistant pages share one native session.
(() => {
  'use strict';
  if (!window.autoDevDesktop || !window.ipc || window !== top) return;
  const post = (action, data = {}) => window.ipc.postMessage(JSON.stringify({action, ...data}));
  function mount() {
    const user = window.__USER__;
    if (!user) {
      post('signedOut');
      return;
    }
    const key = 'autodev.desktop.' + user.id;
    const prefs = {popup: true, voice: false, tray: false};
    try {
      const saved = JSON.parse(localStorage.getItem(key));
      for (const name of Object.keys(prefs)) {
        if (typeof saved?.[name] === 'boolean') prefs[name] = saved[name];
      }
    } catch { /* Invalid preferences should never block login. */ }

    const trigger = document.createElement('button');
    trigger.id = 'desktop-settings';
    trigger.type = 'button';
    trigger.title = '桌面偏好设置 (Ctrl + ,)';
    trigger.setAttribute('aria-label', '桌面偏好设置');
    trigger.setAttribute('aria-haspopup', 'dialog');
    trigger.innerHTML = `<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.65" aria-hidden="true">
      <rect x="2" y="3.5" width="20" height="14" rx="3"/><path d="M12 18v3m-4 0h8M5.5 14h13"/></svg>`;
    const version = document.querySelector('.top-actions .platform-version');
    if (version) version.replaceWith(trigger);
    else document.querySelector('#open-appearance')?.before(trigger);

    const box = document.createElement('dialog');
    box.id = 'desktop-panel';
    box.setAttribute('aria-labelledby', 'desktop-title');
    box.innerHTML = `
      <header><div><small>AUTODEV &nbsp; / &nbsp; WINDOWS</small><h2 id="desktop-title">桌面偏好设置</h2></div>
        <button type="button" data-dismiss aria-label="关闭设置">×</button></header>
      <section>
        <label><span><b>任务弹窗</b><small>任务交付、失败或需要处理时提醒我</small></span><input type="checkbox" role="switch" name="popup"></label>
        <label><span><b>中文语音播报</b><small>仅播报任务状态，不读出项目和需求内容</small></span><input type="checkbox" role="switch" name="voice"></label>
        <button type="button" data-preview>试听语音</button>
        <p role="status" hidden></p>
        <label><span><b>关闭窗口后驻留托盘</b><small>继续接收提醒，右键托盘图标可彻底退出</small></span><input type="checkbox" role="switch" name="tray"></label>
      </section>
      <div class="desktop-keys"><span>偏好设置 <kbd>Ctrl ,</kbd></span><span>发起任务 <kbd>Ctrl N</kbd></span><span>交付记录 <kbd>Ctrl 2</kbd></span></div>
      <footer><span></span><a href="/official/#windows" target="_blank" rel="noopener">查看下载 ↗</a></footer>`;
    const toast = document.createElement('aside');
    toast.id = 'desktop-notice';
    toast.hidden = true;
    toast.setAttribute('role', 'status');
    toast.innerHTML = '<div><b>任务提醒</b><p></p></div><button type="button" data-open>查看</button><button type="button" data-dismiss aria-label="关闭提醒">×</button>';
    const network = document.createElement('button');
    network.id = 'desktop-offline';
    network.type = 'button';
    network.textContent = '连接中断，正在自动重连 · 立即重试';
    network.hidden = true;
    document.body.append(box, toast, network);

    const save = () => {
      try { localStorage.setItem(key, JSON.stringify(prefs)); } catch { /* keep in memory */ }
      post('preferences', {tray: prefs.tray});
    };
    const status = box.querySelector('p');
    box.querySelectorAll('input').forEach(input => {
      input.checked = prefs[input.name];
      input.onchange = () => {
        prefs[input.name] = input.checked;
        status.hidden = true;
        save();
      };
    });
    post('preferences', {tray: prefs.tray});
    const settings = () => { if (!box.open) box.showModal(); };
    trigger.onclick = settings;
    box.querySelector('[data-dismiss]').onclick = () => box.close();
    box.querySelector('[data-preview]').onclick = () => {
      status.hidden = true;
      post('previewVoice');
    };
    const noVoice = () => {
      prefs.voice = false;
      box.querySelector('[name="voice"]').checked = false;
      status.textContent = '没有可用的中文语音。可在 Windows 语言设置中安装简体中文语音包。';
      status.hidden = false;
      save();
    };
    const installed = window.autoDevDesktop;
    const showVersion = server => {
      box.querySelector('footer span').textContent = '客户端 ' + installed + (server && server !== installed ? ' · 服务端 ' + server : '');
      trigger.classList.toggle('has-update', !!server && server !== installed);
    };
    showVersion();

    let timer;
    const open = id => {
      toast.hidden = true;
      if (typeof window.openDetail === 'function') window.openDetail(id);
      else location.assign('/?request=' + encodeURIComponent(id));
    };
    const notice = (text, id) => {
      toast.querySelector('p').textContent = text;
      toast.querySelector('[data-open]').onclick = () => open(id);
      toast.hidden = false;
      clearTimeout(timer);
      timer = setTimeout(() => { toast.hidden = true; }, 12000);
    };
    toast.querySelector('[data-dismiss]').onclick = () => { toast.hidden = true; };

    let pending = false, renew = true;
    async function poll() {
      if (pending) return;
      pending = true;
      try {
        const response = await fetch('/api/desktop/pulse' + (renew ? '?renew=true' : ''), {
          cache: 'no-store', signal: AbortSignal.timeout(10000),
        });
        if (response.status === 401) {
          post('signedOut');
          location.replace('/login');
          return;
        }
        if (!response.ok) throw new Error('offline');
        const {account, role, tasks, version} = await response.json();
        if (account !== user.id || role !== user.role) {
          post('signedOut');
          location.reload();
          return;
        }
        showVersion(version);
        network.hidden = true;
        renew = false;
        post('snapshot', {account, role, tasks, voice: prefs.voice, popup: prefs.popup});
      } catch {
        network.hidden = false;
      } finally { pending = false; }
    }
    network.onclick = poll;
    window.addEventListener('offline', () => { network.hidden = false; });
    window.addEventListener('online', poll);
    window.addEventListener('pageshow', event => { if (event.persisted) poll(); });

    document.addEventListener('keydown', event => {
      if (event.key === 'Escape' && !event.isComposing && !document.querySelector('dialog[open]')) {
        document.querySelector('#request-modal:not([hidden]) .modal-close')?.click();
        return;
      }
      if (!event.ctrlKey || event.altKey || event.metaKey || event.shiftKey || event.isComposing || event.repeat) return;
      if (document.querySelector('dialog[open],.modal-backdrop:not([hidden])')) return;
      const actions = {Comma: trigger, KeyN: document.querySelector('#open-request'),
        Digit1: document.querySelector('.nav-item[data-view="dashboard"]'),
        Digit2: document.querySelector('.nav-item[data-view="requests"]')};
      const target = actions[event.code];
      if (target) { event.preventDefault(); target.click(); }
    });
    window.desktopUI = Object.freeze({poll, settings, notice, noVoice, open});
    poll();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount, {once:true});
  else mount();
})();

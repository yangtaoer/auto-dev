(() => {
  'use strict';

  function versionCode(version) {
    const parts = /^(\d+)\.(\d{1,3})(?:-Beta\.|\.)(\d{1,3})$/.exec(version || '');
    if (!parts) return 0;
    const code = Number(parts[1]) * 1000000 + Number(parts[2]) * 1000 + Number(parts[3]);
    return Number.isSafeInteger(code) && code <= 2100000000 ? code : 0;
  }

  const agent = navigator.userAgent || '';
  // New Android builds own their own verified updater, even outside the WebView.
  if (/\bAutoDevUpdater\/1\b/.test(agent)) return;
  const native = /\bAutoDevNative\/([^\s]+)/.exec(agent)?.[1];
  const installed = native || document.querySelector('meta[name="autodev-version"]')?.content;
  const code = versionCode(installed);
  if (!code) return;
  const android = Boolean(native && /Android/i.test(agent) && !/OpenHarmony|HarmonyOS|AutoDevHarmony/i.test(agent));
  const platform = android ? 'android' : 'web';
  const storageKey = 'autodev.update.later.' + (native ? 'app' : 'web');
  const deferFor = 4 * 60 * 60 * 1000;
  let dialog, lastCheck = 0, checking = false, deferred;

  function remindLater(version) {
    deferred = {version, until: Date.now() + deferFor};
    try { localStorage.setItem(storageKey, JSON.stringify(deferred)); } catch { /* In-memory preference still works. */ }
  }

  function postponed(version) {
    try { deferred = JSON.parse(localStorage.getItem(storageKey)) || deferred; } catch { /* Storage may be disabled. */ }
    const remaining = deferred?.until - Date.now();
    return deferred?.version === version && remaining > 0 && remaining <= deferFor;
  }

  function offer(update) {
    const panel = document.createElement('dialog');
    panel.className = 'mobile-version-prompt';
    panel.setAttribute('aria-labelledby', 'mobile-version-title');
    panel.setAttribute('aria-describedby', 'mobile-version-description');
    const icon = document.createElement('img');
    icon.src = '/static/brand/autodev-mark-64.png';
    icon.alt = '';
    const title = document.createElement('h2');
    title.id = 'mobile-version-title';
    title.textContent = '发现新版本 ' + update.version;
    const detail = document.createElement('p');
    detail.id = 'mobile-version-description';
    detail.textContent = native
      ? '当前版本 ' + installed + '。' + (android ? '是否下载最新安装包？' : '是否前往发布页获取更新？')
      : '工作台已更新。是否重新加载？未发送的内容可能会丢失。';
    const actions = document.createElement('div');
    const later = document.createElement('button');
    later.type = 'button';
    later.textContent = '稍后再说';
    const accept = document.createElement(native ? 'a' : 'button');
    accept.className = 'mobile-version-go';
    if (native) {
      // A real, user-activated link lets existing native clients open their system browser.
      accept.href = android ? update.download_path : '/official/#download';
      accept.textContent = android ? '立即更新' : '查看更新';
    } else {
      accept.type = 'button';
      accept.textContent = '立即刷新';
    }
    const dismiss = () => {
      remindLater(update.version_code);
      panel.close();
    };
    later.addEventListener('click', dismiss);
    panel.addEventListener('cancel', event => { event.preventDefault(); dismiss(); });
    panel.addEventListener('close', () => {
      panel.remove();
      if (dialog === panel) dialog = null;
    });
    accept.addEventListener('click', () => {
      if (!native) location.reload();
      else {
        // Keep the anchor attached until the host handles the navigation.
        setTimeout(() => { if (panel.open) panel.close(); }, 0);
      }
    });
    actions.append(later, accept);
    panel.append(icon, title, detail, actions);
    document.body.append(panel);
    dialog = panel;
    if (typeof panel.showModal === 'function') panel.showModal();
    else {
      panel.setAttribute('open', '');
      panel.close = () => { panel.remove(); dialog = null; };
    }
  }

  async function check() {
    if (document.visibilityState !== 'visible' || checking || dialog || Date.now() - lastCheck < 60000) return;
    checking = true;
    lastCheck = Date.now();
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 12000);
    try {
      const response = await fetch('/api/mobile/update?platform=' + platform + '&version_code=' + code,
        {cache: 'no-store', signal: controller.signal});
      if (!response.ok) return;
      const {update} = await response.json();
      if (!update || update.version_code <= code || versionCode(update.version) !== update.version_code
          || postponed(update.version_code) || document.visibilityState !== 'visible') return;
      if (android && update.download_path !== '/official/downloads/AutoDev-' + update.version + '-Android-debug.apk') return;
      offer(update);
    } catch {
      // An offline workspace will retry at the next opportunity.
      lastCheck = 0;
    } finally {
      clearTimeout(timer);
      checking = false;
    }
  }

  document.addEventListener('visibilitychange', check);
  window.addEventListener('pageshow', check);
  window.addEventListener('online', check);
  setInterval(check, 5 * 60 * 1000);
  void check();
})();

(() => {
  'use strict';

  const current = document.querySelector('meta[name="autodev-version"]')?.content;
  const parts = /^(\d+)\.(\d+)-Beta\.(\d+)$/.exec(current || '');
  if (!parts) return;
  const code = Number(parts[1]) * 1000000 + Number(parts[2]) * 1000 + Number(parts[3]);
  let lastCheck = 0;
  let announced;

  async function check() {
    if (document.visibilityState !== 'visible' || Date.now() - lastCheck < 60000) return;
    lastCheck = Date.now();
    try {
      const response = await fetch('/api/mobile/update?platform=web&version_code=' + code, {cache: 'no-store'});
      if (!response.ok) return;
      const {update} = await response.json();
      if (!update || update.version_code <= code || announced === update.version_code) return;
      announced = update.version_code;
      const notice = document.createElement('div');
      notice.className = 'mobile-version-notice';
      notice.setAttribute('role', 'status');
      notice.textContent = '新版 ' + update.version + ' 已发布，下次打开工作台时自动加载。';
      document.body.append(notice);
      setTimeout(() => notice.remove(), 7500);
    } catch {
      // Version checks are independent of the signed-in workspace.
    }
  }

  document.addEventListener('visibilitychange', check);
  window.addEventListener('pageshow', check);
  setInterval(check, 5 * 60 * 1000);
  void check();
})();

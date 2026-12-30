/* Brand films stay configurable; the sidebar awaits the new editorial film. */
(() => {
  'use strict';
  const videos = [...document.querySelectorAll('[data-brand-video]')];
  if (!videos.length) return;
  const motion = matchMedia('(prefers-reduced-motion: reduce)');
  const narrow = matchMedia('(max-width: 650px)');
  const split = video => video.closest('.login-shell')?.dataset.loginLayout === 'split';
  const connection = navigator.connection;
  const allowed = value => typeof value === 'string' && /^\/static\/media\/[\w./-]+$/.test(value) && !value.includes('..');
  const assets = globalThis.__MEDIA_ASSETS__?.assets || {};
  const failed = new Set();
  const mediaURL = source => failed.has(source) ? source : (globalThis.AutoDevMedia?.url(source) || source);
  let disposed = false;
  let preparing = false;
  let prepared = false;
  function prepareCache() {
    // Bound first-use startup. Private browsing, HTTP and denied storage still play directly.
    preparing = true;
    const workers = navigator.serviceWorker;
    const ready = workers.register('/login-film-sw.js', {scope:'/login'}).then(() => {
      if (!workers.controller) return new Promise(resolve => {
        workers.addEventListener('controllerchange', resolve, {once:true});
      });
    });
    Promise.race([ready, new Promise(resolve => setTimeout(resolve, 900))]).catch(() => {}).then(() => {
      preparing = false;
      prepared = true;
      sync();
    });
  }
  function sync() {
    if (disposed) return;
    videos.forEach(video => {
      const stage = video.closest('[data-film-stage]');
      const shell = video.closest('.login-shell');
      const fallback = shell?.querySelector('[data-film-fallback]');
      if (fallback) fallback.hidden = split(video) || (shell.dataset.loginLayout === 'delivery-line' && !!video.getAttribute('src') && !stage?.classList.contains('film-failed') && !motion.matches);
      const pause = document.hidden || motion.matches || connection?.saveData || !video.getAttribute('src')
        || (split(video) && (narrow.matches || stage?.classList.contains('film-failed')));
      if (pause) video.pause();
      else if (split(video) && !prepared && navigator.serviceWorker) {
        if (!preparing) prepareCache();
      }
      else video.play().catch(() => video.closest('[data-film-stage]')?.classList.add('film-static'));
    });
  }
  videos.forEach(video => {
    video.muted = true;
    video.addEventListener('loadeddata', () => {
      video.closest('[data-film-stage]')?.classList.add('film-ready');
      video.closest('[data-film-stage]')?.classList.remove('film-failed');
      sync();
    });
    const recover = () => {
      video.closest('[data-film-stage]')?.classList.remove('film-ready');
      if (disposed) return;
      if (split(video)) {
        navigator.serviceWorker?.controller?.postMessage({failedFilm:video.src});
      }
      const original = Object.keys(assets).find(source => allowed(source) && assets[source] === video.getAttribute('src'));
      if (!split(video) && original && !failed.has(original)) {
        failed.add(original); globalThis.AutoDevMedia?.fail(original);
        video.src = original;
        const poster = Object.keys(assets).find(source => allowed(source) && assets[source] === video.getAttribute('poster'));
        if (poster) {
          failed.add(poster); globalThis.AutoDevMedia?.fail(poster); video.poster = poster;
        }
        sync(); return;
      }
      video.closest('[data-film-stage]')?.classList.add('film-failed');
      sync();
    };
    video.addEventListener('error', recover);
    // A fast network failure can precede this deferred script's event binding.
    if (video.error) recover();
    if (video.readyState >= 2) video.closest('[data-film-stage]')?.classList.add('film-ready');
  });
  sync();
  // The login response already selected one immutable OSS object and its poster.
  const configurable = videos.filter(video => !split(video));
  if (configurable.length) fetch('/static/brand-media.json', {cache:'no-cache'}).then(response => response.ok ? response.json() : {}).then(config => {
    if (disposed) return;
    configurable.forEach(video => {
      const media = config[video.dataset.brandVideo] || {};
      if (allowed(media.poster) && video.getAttribute('poster') !== mediaURL(media.poster)) video.poster = mediaURL(media.poster);
      if (allowed(media.src)) {
        const shell = video.closest('.login-shell');
        if (shell && media.layout === 'delivery-line') shell.dataset.loginLayout = 'delivery-line';
        if (video.getAttribute('src') !== mediaURL(media.src)) video.src = mediaURL(media.src);
        video.hidden = false;
      }
    });
    sync();
  }).catch(() => {});
  document.addEventListener('visibilitychange', sync);
  if (videos.some(split)) narrow.addEventListener('change', sync);
  motion.addEventListener('change', sync);
  connection?.addEventListener?.('change', sync);
  addEventListener('pagehide', () => {
    disposed = true;
    videos.forEach(video => video.pause());
    document.removeEventListener('visibilitychange', sync);
    narrow.removeEventListener('change', sync);
    motion.removeEventListener('change', sync);
    connection?.removeEventListener?.('change', sync);
  }, {once:true});
  if (videos.some(split)) addEventListener('pageshow', event => {
    if (event.persisted) location.reload();
  });
})();

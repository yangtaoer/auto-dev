(() => {
  'use strict';
  const fmt = value => value ? new Intl.DateTimeFormat('zh-CN', {
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
  }).format(new Date(value)) : '—';
  function escapeHtml(value) {
    const span = document.createElement('span');
    span.textContent = String(value ?? '');
    return span.innerHTML;
  }

  function renderDashboardStatistics({stats, counts, runners}){
    const metrics = document.getElementById('metrics');
    const values = {
      ...stats,
      attention: (counts.failed || 0) + (counts.waiting_approval || 0) + (counts.waiting_input || 0),
    };
    const numbers = Array.from(metrics.querySelectorAll('[data-stat]'), item => {
      const value = values[item.dataset.stat] ?? 0;
      item.querySelector('b').textContent = value.toLocaleString('zh-CN');
      return value;
    });
    const quota = document.getElementById('devcore-quota');
    if (quota) numbers.push(renderDevCoreQuota(quota, runners || []));
    window.AutoDevMotion?.metrics(metrics, numbers);
  }
  function renderDevCoreQuota(quota, runners){
    const runner = runners.find(r => r.online && r.devcore_usage?.available)
      || runners.find(r => r.devcore_usage?.available);
    const usage = runner?.devcore_usage;
    const primary = usage?.primary || {};
    const remaining = primary.remaining_percent ?? (Number.isFinite(primary.used_percent) ? 100 - primary.used_percent : null);
    const percent = Number.isFinite(remaining) ? Math.min(100, Math.max(0, remaining)) : null;
    const label = percent == null ? '—' : `${percent}%`;
    quota.querySelector('button b').textContent = label;
    quota.style.setProperty('--remaining', `${percent ?? 0}%`);
    const details = quota.querySelector('#quota-details');
    if (!runner) {
      details.innerHTML = '<strong>套餐信息暂不可用</strong><small>执行器上线后自动同步</small>';
      return label;
    }
    const credits = usage.credits || {};
    const reset = primary.resets_at ? fmt(primary.resets_at * 1000) : '—';
    const plan = usage.plan_type ? `${String(usage.plan_type).toUpperCase()} 套餐` : '—';
    details.innerHTML = `
      <div><strong>研发容量</strong><span>${escapeHtml(plan)}</span></div>
      <div>套餐剩余<b>${label}</b></div>
      <div class="quota-bar" aria-hidden="true"></div>
      <div>执行器<span>${escapeHtml(runner.runner_id)}</span></div>
      <div>周期重置<span>${reset}</span></div>
      <div>额外余额<span>${credits.unlimited ? '无限' : escapeHtml(credits.balance ?? '0')}</span></div>
      <small>更新于 ${fmt(usage.updated_at)}</small>`;
    return label;
  }

  function bindQuotaDetails(quota){
    if (!quota) return;
    const button = quota.querySelector('button');
    const details = quota.querySelector('#quota-details');
    let pinned = false;
    function show(open){
      if (!open) pinned = false;
      button.setAttribute('aria-expanded', String(open));
      details.hidden = !open;
    }
    quota.addEventListener('pointerenter', e => { if (e.pointerType === 'mouse') show(true); });
    quota.addEventListener('pointerleave', () => { if (!pinned) show(false); });
    button.addEventListener('click', () => { pinned = !pinned; show(pinned); });
    document.addEventListener('pointerdown', e => { if (!details.hidden && !quota.contains(e.target)) show(false); });
    document.addEventListener('keydown', e => { if (e.key === 'Escape') show(false); });
    button.addEventListener('blur', () => show(false));
    document.addEventListener('autodev:view', () => show(false));
  }

  bindQuotaDetails(document.getElementById('devcore-quota'));
  window.WorkspaceStatistics = {render: renderDashboardStatistics};
  // The main workspace supplies its existing dashboard poll. Only standalone pages poll here.
  if (!document.currentScript.hasAttribute('data-poll')) return;
  let timer, pending;
  async function refresh() {
    clearTimeout(timer);
    if (document.hidden || pending) return;
    pending = new AbortController();
    const timeout = setTimeout(() => pending.abort(), 12000);
    let interval = 15000;
    try {
      const response = await fetch('/api/dashboard?statistics_only=1', {signal: pending.signal, cache: 'no-store'});
      if (!response.ok) throw new Error();
      const data = await response.json();
      renderDashboardStatistics(data);
      if (data.stats.running) interval = 5000;
      document.getElementById('metrics').removeAttribute('title');
    } catch {
      document.getElementById('metrics').title = '统计信息暂时无法更新，将自动重试';
    } finally {
      clearTimeout(timeout);
      pending = null;
      if (!document.hidden) timer = setTimeout(refresh, interval);
    }
  }
  document.addEventListener('visibilitychange', refresh);
  window.addEventListener('pagehide', () => { clearTimeout(timer); pending?.abort(); });
  window.addEventListener('pageshow', event => { if (event.persisted) refresh(); });
  refresh();
})();

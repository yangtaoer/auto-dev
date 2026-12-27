(() => {
  const toggle = document.querySelector('.rail-toggle');
  if (!toggle) return;
  const chat = !!toggle.closest('.chat-rail');
  const key = 'autodev.menu.' + toggle.dataset.user;
  const groups = [...document.querySelectorAll('.sidebar-nav-group')];
  const links = [...document.querySelectorAll('nav .nav-item')];
  const labels = links.map(link => link.lastElementChild.textContent.trim());
  const hint = document.createElement('div');
  hint.className = 'rail-hint';
  hint.hidden = true;
  hint.setAttribute('aria-hidden','true');
  document.body.appendChild(hint);
  function hide() { hint.hidden = true; }
  links.forEach((link,i) => {
    link.setAttribute('aria-label', labels[i]);
    function reveal() {
      if (!document.body.classList.contains('rail-small')) return;
      const pos = link.getBoundingClientRect();
      hint.textContent = labels[i];
      hint.style.top = (pos.top + pos.height / 2) + 'px';
      hint.style.left = (pos.right + 14) + 'px';
      hint.hidden = false;
    }
    link.addEventListener('mouseenter',reveal);
    link.addEventListener('focus',reveal);
    for (const event of ['blur','mouseleave','click']) link.addEventListener(event,hide);
  });
  document.addEventListener('scroll', hide, true);
  document.addEventListener('keydown',e => {if(e.key==='Escape')hide();});
  function setCompact(compact) {
    hide();
    document.body.classList.toggle('rail-small',compact);
    toggle.setAttribute('aria-expanded',String(!compact));
    toggle.setAttribute('aria-label',toggle.title = compact ? '展开菜单' : '收起菜单');
    for (const group of groups) {
      if (compact) {
        group.dataset.wasOpen = String(group.open);
        group.open = true;
      } else if (group.dataset.wasOpen !== undefined) {
        group.open = group.dataset.wasOpen === 'true' || !!group.querySelector('.active');
      }
    }
    const current = links.find(link=>link.classList.contains('active') || link.hasAttribute('aria-current'));
    current?.scrollIntoView({block:'nearest'});
  }
  let compact = false;
  try { compact = localStorage.getItem(key) === '1'; } catch {}
  setCompact(chat || compact);
  toggle.onclick = () => {
    const next = !document.body.classList.contains('rail-small');
    setCompact(next);
    if (!chat) try { localStorage.setItem(key,next ? '1' : '0'); } catch {}
  };
  window.addEventListener('pageshow',e => { if (chat && e.persisted) setCompact(true); });
  if (!chat) {
    const view = new URLSearchParams(location.search).get('view');
    const target = links.find(link => link.dataset.view === view);
    if (target) target.click();
    document.addEventListener('autodev:view',e=>{
      const addr = new URL(location.href);
      if (!addr.searchParams.has('view')) return;
      addr.searchParams.set('view', e.detail === 'project-detail' ? 'projects' : e.detail);
      history.replaceState(history.state,'',addr);
    });
  }
})();

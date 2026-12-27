(() => {
  const account = window.__USER__;
  if (!account?.permissions) return;
  const can = key => key === 'tasks' ? can('dashboard') || can('requests') : account.permissions[key] !== false;
  const dialog = document.querySelector('#rights-editor');
  if (dialog) {
    const form = dialog.querySelector('form');
    const host = dialog.querySelector('[data-permissions]');
    const alert = dialog.querySelector('[role=alert]');
    const save = form.querySelector('[type=submit]');
    let current, saving = false;
    async function edit(id) {
      if (saving || !can('users')) return;
      try {
        const result = await api('/api/users/'+id+'/permissions');
        current = result;
        dialog.querySelector('h2').textContent = result.name + ' · 菜单与操作权限';
        const checks = new Map(), groups = new Map();
        host.replaceChildren();
        alert.textContent = '';
        for (const item of result.items) {
          if (!groups.has(item.group)) {
            const section = document.createElement('fieldset');
            const legend = document.createElement('legend');
            legend.textContent = item.group;
            section.append(legend);
            host.append(section);
            groups.set(item.group,section);
          }
          const label = document.createElement('label');
          const input = document.createElement('input');
          input.type='checkbox';
          input.name=item.key;
          input.checked=item.enabled;
          checks.set(item.key,input);
          label.append(input,document.createTextNode(item.label));
          groups.get(item.group).append(label);
        }
        function sync() {
          for (const item of result.items) {
            const el = checks.get(item.key);
            el.disabled = !!item.parent && !checks.get(item.parent)?.checked;
            el.parentElement.classList.toggle('unavailable',el.disabled);
          }
        }
        form.onchange=sync;
        sync();
        dialog.showModal();
        host.scrollTop=0;
      } catch(e) {toast(e.message);}
    }
    document.addEventListener('click',e=>{
      const button = e.target.closest('[data-manage-rights]');
      if (button) edit(Number(button.dataset.manageRights));
    });
    dialog.querySelector('[data-dismiss]').onclick=()=>{if(!saving)dialog.close();};
    dialog.addEventListener('cancel',e=>{if(saving)e.preventDefault();});
    form.onsubmit=async e=>{
      e.preventDefault();
      if (!current || saving) return;
      saving = save.disabled = true;
      try {
        const disabled = [...host.querySelectorAll('input:not(:checked)')].map(input=>input.name);
        await api('/api/users/'+current.id+'/permissions',{method:'PUT',body:JSON.stringify({disabled,revision:current.revision})});
        dialog.close();
        toast('权限已保存，三端同步生效');
      } catch(error){alert.textContent=error.message;}
      finally {saving=save.disabled=false;}
    };
  }
  // Refresh stale navigation after a remote edit, including on an existing session.
  let checking = false;
  async function verify() {
    if (checking || document.hidden) return;
    checking=true;
    try {
      const res=await fetch('/api/me',{cache:'no-store'});
      if(res.status===401){location.reload();return;}
      if(!res.ok)return;
      const {user}=await res.json();
      if(user.id!==account.id || user.role!==account.role || user.permission_revision!==account.permission_revision) location.reload();
    } catch {} finally {checking=false;}
  }
  window.addEventListener('pageshow',e=>{if(e.persisted)verify();});
  document.addEventListener('visibilitychange',verify);
  setInterval(verify,20000);
})();

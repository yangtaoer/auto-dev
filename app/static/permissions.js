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
    const tabs = dialog.querySelector('[data-role-tabs]');
    const note = dialog.querySelector('[data-policy-note]');
    const counter = dialog.querySelector('[data-visible-count]');
    const accountNote = note.textContent;
    let current = null, saving = false, loading = false, sequence = 0;
    const checked = new Map();
    function sync() {
      if (!current) return;
      let changes = 0, visible = 0;
      for (const item of current.items) {
        const el = checked.get(item.key);
        const blocked = item.locked || item.inherited || (item.parent && !checked.get(item.parent)?.checked);
        el.disabled = Boolean(blocked || loading || saving);
        el.parentElement.classList.toggle('unavailable', Boolean(blocked));
        if (el.checked) visible++;
        if (el.checked !== item.enabled) changes++;
      }
      if (tabs) {
        counter.textContent = '显示 ' + visible + ' / ' + current.items.length;
        for (const button of tabs.querySelectorAll('button')) {
          button.disabled = loading || saving;
          button.setAttribute('aria-pressed', String(current.roleMode && button.dataset.roleChoice === current.role));
        }
      }
      save.disabled = saving || loading;
      current.dirty = changes > 0;
    }
    async function edit(path, roleMode) {
      if (saving || loading || !can('users')) return;
      if (roleMode && !account.can_manage_role_menus) return;
      if (dialog.open && current?.dirty) {
        alert.textContent = '本角色的修改尚未保存。请先保存，或取消后重新选择角色。';
        return;
      }
      const token = ++sequence;
      loading = true;
      sync();
      try {
        const result = await api(path);
        if (token !== sequence) return;
        current = {...result, roleMode, path};
        dialog.querySelector('h2').textContent = result.name + (roleMode ? ' · 角色菜单' : ' · 菜单与操作权限');
        if (tabs) tabs.hidden = !roleMode;
        save.textContent = roleMode ? '保存角色菜单' : '保存权限';
        note.textContent = roleMode
          ? '适用于当前 ' + result.count + ' 个账号及以后加入此角色的账号。取消勾选将隐藏菜单并停用对应功能。个人限制仍然保留。隐藏每日填报会暂停自动计划。'
          : accountNote;
        checked.clear();
        const groups = new Map();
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
          input.type = 'checkbox';
          input.name = item.key;
          input.checked = item.enabled;
          checked.set(item.key,input);
          label.append(input,document.createTextNode(item.label));
          if (item.locked || item.inherited) {
            const tag = document.createElement('small');
            tag.textContent = item.locked ? '始终保留' : '角色已隐藏';
            label.append(tag);
          }
          groups.get(item.group).append(label);
        }
        if (!dialog.open) dialog.showModal();
        host.scrollTop=0;
      } catch(e) {
        if (token === sequence) {
          if (dialog.open) alert.textContent = e.message;
          else toast(e.message);
        }
      } finally {
        if (token === sequence) {loading = false; sync();}
      }
    }
    const rolePath = role => '/api/admin/roles/' + encodeURIComponent(role) + '/menus';
    form.onchange = () => {alert.textContent=''; sync();};
    document.addEventListener('click', e => {
      const person = e.target.closest('[data-manage-rights]');
      if (person) edit('/api/users/' + Number(person.dataset.manageRights) + '/permissions',false);
      if (e.target.closest('[data-role-menus]')) edit(rolePath('pm'),true);
      const role = e.target.closest('[data-role-choice]')?.dataset.roleChoice;
      if (role && current?.roleMode && current.role !== role) edit(rolePath(role),true);
    });
    dialog.querySelector('[data-dismiss]').onclick=()=>{if(!saving)dialog.close();};
    dialog.addEventListener('cancel',e=>{if(saving)e.preventDefault();});
    dialog.addEventListener('close',()=>{sequence++; loading=false; current=null;});
    form.onsubmit=async e=>{
      e.preventDefault();
      if (!current || saving || loading) return;
      const policy = current;
      const disabled = policy.items.filter(i=>!i.locked && !i.inherited && !checked.get(i.key).checked).map(i=>i.key);
      saving = true;
      sync();
      try {
        await api(policy.path,{method:'PUT',body:JSON.stringify({disabled,revision:policy.revision})});
        dialog.close();
        toast(policy.roleMode ? policy.name+'的角色菜单已保存' : '权限已保存，三端同步生效');
        if (policy.roleMode && policy.role === account.role && policy.dirty) verify();
      } catch(error){alert.textContent=error.message;}
      finally {saving = false; sync();}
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

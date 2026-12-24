(() => {
  'use strict';
  const el = id => document.getElementById(id);
  const root = el('personal-pat');
  if (!root) return;
  const menu=el('profile-menu'), trigger=el('profile-trigger');
  const url='/api/me/story-pat', field=el('pat-input'), select=el('pat-runner'), consent=el('pat-intranet');
  let account=null, busy=false;
  const active=()=>account?.workers.find(w=>w.runner===select.value);
  function display(){
    const worker=active();
    field.value='';consent.checked=false;
    el('pat-consent').hidden=!worker?.intranet;
    consent.required=!!worker?.intranet;
    el('remove-pat').hidden=!worker?.configured;
    const link=el('pat-link');
    link.hidden=true;link.removeAttribute('href');
    if(worker?.collections?.length){
      try{
        const base=new URL(worker.collections[0]);
        if(['https:','http:'].includes(base.protocol)&&!base.username&&!base.password){
          base.search='';base.hash='';base.pathname=base.pathname.replace(/\/$/,'')+'/_usersSettings/tokens';
          link.href=base.href;link.hidden=false;
        }
      }catch{}
    }
    el('save-pat').textContent=worker?.configured?'更换 PAT':'加密保存';
    el('save-pat').disabled=!worker?.spki||!window.crypto?.subtle;
    field.disabled=el('save-pat').disabled;
    const info=worker?.configured?'已配置 · '+new Date(worker.updated_at).toLocaleDateString('zh-CN'):'未配置';
    el('pat-status').textContent=!window.crypto?.subtle?'请通过 HTTPS 使用支持安全加密的浏览器':
      !worker?.spki?'等待执行器同步加密公钥':worker.changed?'执行器密钥已变更，请重新设置个人 PAT':info;
  }
  async function load(method='GET',values){
    const res=await fetch(url,{method,cache:'no-store',headers:{'Content-Type':'application/json','X-Story-Intent':'personal'},body:values?JSON.stringify(values):undefined});
    if(!res.ok)throw Error('无法更新个人设置，请刷新重试');
    account=await res.json();
    const selected=select.value;
    select.replaceChildren(...account.workers.map(w=>new Option(w.runner,w.runner)));
    if(account.workers.some(w=>w.runner===selected))select.value=selected;
    el('pat-selection').hidden=account.workers.length<2;
    display();
  }
  function error(){el('pat-message').textContent='操作失败。请检查连接或刷新页面后重试。';}
  async function change(remove){
    const w=active();
    if(!w||busy)return;
    if(remove&&!await (window.mobileConfirm || window.confirm)('移除本人保存的 PAT？下次核对时将使用平台服务账号。'))return;
    busy=true;el('pat-message').textContent='';select.disabled=true;
    try{
      if(remove)await load('DELETE',{runner:w.runner});
      else{
        const pat=field.value.trim();
        field.value='';
        if(!/^[\w.~-]{16,160}$/.test(pat)){el('pat-message').textContent='请检查 PAT 格式。';return;}
        if(w.intranet&&!consent.checked){el('pat-message').textContent='保存前请确认内网 HTTP 连接方式。';return;}
        const encoder=new TextEncoder();
        const publicKey=await crypto.subtle.importKey('spki',Uint8Array.from(atob(w.spki),c=>c.charCodeAt(0)),{name:'RSA-OAEP',hash:'SHA-256'},false,['encrypt']);
        const clear=encoder.encode(JSON.stringify({user:account.user,runner:w.runner,collections:w.collections,intranet:consent.checked,pat}));
        const ciphertext=await crypto.subtle.encrypt({name:'RSA-OAEP',label:encoder.encode('AutoDev story PAT v1')},publicKey,clear);
        clear.fill(0);
        await load('PUT',{runner:w.runner,key_id:w.key_id,suffix:pat.slice(-4),envelope:btoa(String.fromCharCode(...new Uint8Array(ciphertext)))});
      }
      root.close();
      document.dispatchEvent(new CustomEvent('autodev:pat-changed'));
      if(typeof window.toast==='function')window.toast(remove?'个人 PAT 已移除':'个人 PAT 已加密保存，录入前将核对创建身份');
    }catch{error();}
    finally{busy=false;field.value='';select.disabled=false;}
  }
  select.onchange=display;
  el('pat-form').onsubmit=e=>{e.preventDefault();change(false);};
  el('remove-pat').onclick=()=>change(true);
  function toggleMenu(open){
    if(!menu||!trigger)return;
    menu.hidden=!open;
    trigger.setAttribute('aria-expanded',String(open));
    if(open){
      const rect=trigger.getBoundingClientRect();
      menu.style.top=(rect.bottom+8)+'px';
      menu.style.right=Math.max(10,Math.min(innerWidth-menu.offsetWidth-10,innerWidth-rect.right))+'px';
    }
  }
  if(menu&&trigger){
    trigger.addEventListener('click',()=>toggleMenu(menu.hidden));
    document.addEventListener('click',e=>{
      if(!menu.hidden&&!menu.contains(e.target)&&!trigger.contains(e.target))toggleMenu(false);
    });
    document.addEventListener('keydown',e=>{
      if(e.key==='Escape'&&!menu.hidden){toggleMenu(false);trigger.focus();}
    });
    window.addEventListener('resize',()=>toggleMenu(false));
  }
  async function open(){
    if(busy||root.open)return;
    toggleMenu(false);
    el('pat-message').textContent='';el('pat-status').textContent='读取中…';
    account=null;display();root.showModal();
    try{await load();if(root.open)field.focus();}catch{error();}
  }
  document.querySelectorAll('[data-pat-open]').forEach(b=>b.onclick=open);
  root.querySelectorAll('[data-pat-close]').forEach(b=>b.onclick=()=>root.close());
  root.addEventListener('close',()=>{field.value='';consent.checked=false;});
  el('paste-pat').onclick=async()=>{
    try{
      const value=await navigator.clipboard.readText();
      if(root.open&&!field.disabled){field.value=value.trim();field.focus();}
    }catch{field.focus();el('pat-message').textContent='请在令牌输入框中手动粘贴。';}
  };
  function deepLink(){
    if(location.hash==='#my-tfs'){
      history.replaceState(null,'',location.pathname+location.search);
      open();
    }
  }
  window.addEventListener('hashchange',deepLink);
  window.addEventListener('DOMContentLoaded',deepLink);
  window.addEventListener('pagehide',()=>{field.value='';});
})();

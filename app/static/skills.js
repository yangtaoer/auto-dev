(() => {
  const root = document.getElementById('view-skills');
  if (!root) return;
  const $ = key => root.querySelector(key);
  const mayShare=window.__USER__?.permissions?.['skill-share']!==false;
  if(!mayShare){$('#skill-add').hidden=true;$('.skills-board header').hidden=true;}
  const endpoint = '/api/shared-skills';
  const form = $('#skill-form'), modal = $('#skill-detail');
  const status = $('#skill-feedback'), search = $('#skill-search');
  let items = [], active, version = 0, timer;
  const node = (tag,text,cls='') => {
    const el = document.createElement(tag);
    el.textContent = text;
    el.className = cls;
    return el;
  };
  const button = (text,fn,cls) => {
    const el = node('button',text,cls);
    el.type = 'button';
    el.onclick = fn;
    return el;
  };
  const waiting = item => ['queued','reading'].includes(item.state);
  const source = s => decodeURI(s.replace('https://github.com/',''));
  function show(item) {
    active = item;
    const published = item.state === 'shared';
    $('#skill-heading').textContent = published ? '技能详情' : '核对技能 · ' + item.engine;
    $('#skill-source').textContent = source(item.source);
    $('#skill-source').href = item.source;
    for (const field of ['name','description','usage']) {
      form.elements[field].value = item[field];
      form.elements[field].readOnly = !item.mine || !mayShare;
    }
    $('#skill-form [type=submit]').hidden = !item.mine || !mayShare;
    $('#skill-form [type=submit]').textContent = published ? '保存修改' : '确认分享';
    $('#skill-remove').hidden = !item.can_remove;
    $('#skill-form [role=alert]').textContent = '';
    modal.showModal();
    modal.scrollTop = 0;
  }
  function render() {
    const query = search.value.trim().toLowerCase();
    const pool = items.filter(x => x.state==='shared');
    const filtered = pool.filter(x => [x.author,x.name,x.description,x.usage,x.source].some(s=>s.toLowerCase().includes(query)));
    $('#skill-count').textContent = filtered.length;
    const library = $('#skill-library');
    library.replaceChildren();
    for (const item of filtered) {
      const card = button('',()=>show(item),'skill-card');
      card.append(node('small',source(item.source).split('/').slice(0,2).join('/')),
                  node('strong',item.name),node('p',item.description),
                  node('span',item.author+' 分享  ·  查看用法  →'));
      library.append(card);
    }
    if (!filtered.length) library.append(node('p',query?'没有匹配的技能，换个关键词试试。':'还没有人分享技能。粘贴第一个链接，生成可编辑的预览。','skill-empty'));
  }
  function stage() {
    const drafts = $('#skill-staging');
    drafts.replaceChildren();
    for (const item of items.filter(x=>mayShare&&x.state!=='shared')) {
      const row = node('article','');
      const meta = node('div','');
      meta.append(node('strong',item.name || source(item.url)),
                  node('p',item.warning || (waiting(item) ? '正在整理 GitHub 文档…' : item.state==='choose' ? '找到多个技能，请选择需要整理的文件。' : item.description)));
      row.append(meta);
      if (item.state==='preview') row.append(button('核对并分享',()=>show(item),'skill-main'));
      if (item.state==='failed') row.append(button('重试',()=>add(item.url,item)));
      if (item.state==='choose') {
        const select = document.createElement('select');
        select.setAttribute('aria-label','选择技能');
        for (const c of item.candidates) select.add(new Option(c.name,c.url));
        meta.append(select);
        row.append(button('生成所选预览',()=>add(select.value)));
      }
      row.append(button('移除',()=>remove(item)));
      drafts.append(row);
    }
  }
  const visible = () => !document.hidden && root.classList.contains('active');
  async function open() {
    clearTimeout(timer);
    const current = ++version;
    try {
      const data = await api(endpoint);
      if (version!==current) return;
      items = data.items;
      render();
      stage();
      status.textContent = items.some(x=>x.state!=='shared')?'以下预览仅自己可见，保留七天。':'';
    } catch(e) { status.textContent = e.message; }
    if (version===current && items.some(waiting) && visible()) timer=setTimeout(open,2300);
  }
  let busy = false;
  async function write(task) {
    if (busy) return;
    busy = true;
    try {
      await task();
      await open();
    } catch(e) {
      (modal.open ? $('#skill-form [role=alert]') : status).textContent=e.message;
    } finally { busy=false; }
  }
  const discard = item => api(endpoint+'/'+item.id,{method:'DELETE'});
  function remove(item) {
    if (!confirm(item.state==='shared'?'从团队技能库移除这个技能？':'移除这条私人预览？')) return;
    write(async()=>{await discard(item);modal.close();});
  }
  function add(url,failed) {
    write(async()=>{
      await api(endpoint,{method:'POST',body:JSON.stringify({url})});
      if (failed) await discard(failed);
      if ($('#skill-add input').value.trim()===url) $('#skill-add').reset();
    });
  }
  $('#skill-add').onsubmit = e=>{e.preventDefault();add($('#skill-add input').value.trim());};
  form.onsubmit = e=>{
    e.preventDefault();
    const item = active;
    if (!item.mine || !mayShare) return;
    write(async()=>{
      await api(endpoint+'/'+item.id,{method:'PUT',body:JSON.stringify(Object.fromEntries(new FormData(form)))});
      modal.close();
      search.value='';
      toast('团队技能库已更新');
    });
  };
  $('#skill-copy').onclick = async()=>{
    const field = form.elements.usage;
    try { await navigator.clipboard.writeText(field.value);toast('已复制用法'); }
    catch {field.select();$('#skill-form [role=alert]').textContent='使用方法已选中，可按 Ctrl+C 复制。';}
  };
  $('[data-dismiss]').onclick = ()=>modal.close();
  $('#skill-remove').onclick = ()=>remove(active);
  $('#skill-refresh').onclick = open;
  search.oninput = render;
  document.addEventListener('autodev:view',()=>{if(!visible())clearTimeout(timer);});
  document.addEventListener('visibilitychange',()=>{if(visible())open();else clearTimeout(timer);});
  window.SharedSkills = {open};
})();

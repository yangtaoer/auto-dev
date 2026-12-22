(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const api = '/api/stories';
  const phone = matchMedia('(max-width:750px)');
  const q = $('query');
  const node = (tag, text, cls) => {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text != null) el.textContent = text;
    return el;
  };
  const checkbox = (id, title) => {
    const label = node('label', null, 'confirmCheck'), box = node('input');
    box.type = 'checkbox'; box.id = id; box.required = true;
    label.append(box, title); return label;
  };
  const link = (title, href) => {
    const a = node('a',title);
    if (/^https?:\/\//i.test(href)||href==='/#my-tfs') a.href = href;
    a.target='_blank'; a.rel='noopener noreferrer'; return a;
  };
  const button = (label,fn,cls='flat') => {
    const el=node('button',label,cls); el.type='button'; el.onclick=fn; return el;
  };
  let projects=[], drafts=[], draft=null, generation=0, channel, retry, toastTimer, sending=false, loading=true;
  let currentText='', lastDoc=null, changed=false, routing=null, stagedFiles=[];
  const memory='story-'+window.__USER__.id+'-';
  const busy=()=>sending||['queued','running'].includes(draft?.job?.status);
  const frozen=()=>Boolean(draft?.locked||draft?.created_item);
  function toast(t) {
    $('toast').textContent=t; $('toast').hidden=false;
    clearTimeout(toastTimer); toastTimer=setTimeout(()=>$('toast').hidden=true,4200);
  }
  function error(failure) {
    const msg=failure.message||'连接中断，请检查网络后重试';
    const dlg=document.querySelector('.story dialog[open] .problem');
    if(dlg) dlg.textContent=msg;
    else if($('work').dataset.page==='review') $('reviewError').textContent=msg;
    else { $('notice').hidden=false; $('notice').textContent=msg; }
  }
  async function request(url,method='GET',data) {
    const init={method,cache:'no-store'};
    if(data instanceof FormData) init.body=data;
    else if(data){init.body=JSON.stringify(data);init.headers={'Content-Type':'application/json'};}
    const res=await fetch(url,init);
    if(res.status===401){location.assign('/login?story=1');throw Error('请重新登录');}
    const result=await res.json();
    if(!res.ok) throw Error(typeof result.detail==='string'?result.detail:'请核对输入内容后重试');
    return result;
  }
  function rail(open) {
    $('shell').dataset.history=open?'open':'closed';
    $('scrim').hidden=!phone.matches||!open;
    $('rail').setAttribute('aria-expanded',String(open));
  }
  $('rail').onclick=()=>rail($('shell').dataset.history==='closed');
  $('quickNew').onclick=()=>$('new').click();
  $('scrim').onclick=()=>rail(false);
  phone.addEventListener('change',()=>rail(false));
  window.addEventListener('resize',()=>{
    if(draft&&$('work').dataset.page==='chat'&&$('dialogue').querySelector('.choose')){
      requestAnimationFrame(()=>$('dialogue').scrollTop=$('dialogue').scrollHeight);
    }
  });
  rail(false);
  function panel(mode) {
    $('work').dataset.panel=mode;
    $('chatTab').setAttribute('aria-pressed',String(mode==='chat'));
    $('draftTab').setAttribute('aria-pressed',String(mode==='draft'));
  }
  $('chatTab').onclick=()=>panel('chat');
  $('draftTab').onclick=()=>panel('draft');
  function historyList() {
    const target=$('history'), term=$('qa-search').value.trim().toLowerCase();
    target.replaceChildren();
    for (const item of drafts) {
      if(![item.title,item.created_item||'',item.project_key].join(' ').toLowerCase().includes(term)) continue;
      const name=item.title.replace(/^【[^】]+】/,'')||'新需求';
      const b=button('',()=>openDraft(item.id),'qa-history-item');
      const icon=document.querySelector('.paperTop svg');
      b.append(icon.cloneNode(true),node('span',(item.created_item?'#'+item.created_item+' ':'')+name));
      b.title=item.title; b.setAttribute('aria-current',String(item.id===draft?.id));
      target.append(b);
    }
    if(!target.childElementCount)target.append(node('p',term?'无匹配需求':'尚无草稿','qa-history-note'));
  }
  $('qa-search').oninput=historyList;
  async function index() {
    const data=await request(api);
    drafts=data.drafts; projects=data.projects;
    historyList(); controls();
    if(!projects.length)error(Error('当前没有可用项目，请联系管理员同步项目目录。'));
  }
  function remember() {
    sessionStorage.setItem(memory+(draft?.id||'new'),q.value);
  }
  function resize() {
    q.style.height='auto'; q.style.height=Math.min(q.scrollHeight,innerHeight*.18)+'px';
  }
  function controls() {
    const disabled=busy()||frozen()||loading;
    $('send').hidden=busy();
    $('send').disabled=$('attach').disabled=$('research').disabled=$('import').disabled=disabled||!projects.length;
    document.querySelectorAll('.choose button,.choice input,#projectQuestion button,#files button').forEach(b=>b.disabled=disabled);
    $('stop').hidden=!busy()||sending||draft?.job?.kind==='create';
    $('edit').disabled=disabled;
    $('preview').disabled=disabled||!!draft?.blockers?.length||!!draft?.files?.length||!!stagedFiles.length;
    $('preview').title=draft?.blockers?.join('，')||'核对 TFS 录入信息';
    $('create').disabled=disabled;
    $('new').disabled=sending;
    $('saved').textContent=draft?(busy()?'处理中…':draft.created_item?'已创建 TFS':'✓ 已自动保存'):'';
    q.placeholder=routing?'直接回复项目名称，如“成都网络发令”':draft?'补充业务细节，也可以粘贴截图…':'描述客户的想法，或直接粘贴截图…';
    $('send').querySelector('span').textContent=routing?'确认项目':draft?'发送':'开始梳理';
    q.disabled=disabled;
    $('composer').hidden=frozen()&&!busy()&&!!draft?.created_item;
  }
  function closeStream() {
    channel?.close();clearTimeout(retry);channel=null;
  }
  function reset() {
    closeStream();generation++;lastDoc=null;changed=false;currentText='';routing=null;stagedFiles=[];
    $('projectQuestion').hidden=true;
    $('notice').hidden=true;$('research').checked=false;
    rail(false);
    panel('chat');
  }
  function restoreInput() {
    q.value=sessionStorage.getItem(memory+(draft?.id||'new'))||'';
    resize();
  }
  async function openDraft(id,fromHistory=false) {
    if(sending)return;
    reset();const read=generation;
    try {
      const d=id?await request(api+'/'+id):null;
      if(read!==generation)return;
      draft=d;
      if(!fromHistory){
        const url=new URL(location.href);
        if(id)url.searchParams.set('draft',id);else url.searchParams.delete('draft');
        history.pushState({},'',url);
      }
      restoreInput();loading=false;render();
      if(busy())watch();
      else if(d?.review?.id&&d.job?.kind==='review'&&d.job.status==='completed')showReview();
    }catch(e){error(e);}
  }
  window.addEventListener('popstate',()=>openDraft(new URL(location.href).searchParams.get('draft'),true));
  $('new').onclick=()=>{sessionStorage.removeItem(memory+'new');openDraft(null).then(()=>q.focus());};
  q.oninput=()=>{if(!routing)remember();resize();};
  q.onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing&&!phone.matches){e.preventDefault();$('sendForm').requestSubmit();}};

  function askProject(answer,original) {
    routing=original;
    $('work').dataset.page='identify';
    $('projectQuestion').hidden=false;
    $('originalRequest').textContent=original.kind==='import'?'导入 TFS #'+original.extra.item:original.text||'已添加附件';
    $('clarifyProject').textContent=answer.question;
    const list=$('candidateProjects');
    list.replaceChildren();
    const candidates=projects.filter(p=>answer.candidates.includes(p.project_key));
    function choices(items){
      list.replaceChildren(...items.map(p=>button(p.name,()=>submit(original.kind,original.text,original.extra,p.project_key),'projectChoice')));
    }
    if(candidates.length)choices(candidates);
    list.append(button('查看全部项目',()=>choices(projects)));
    if($('importDialog').open)$('importDialog').close();
    q.value='';controls();resize();requestAnimationFrame(()=>q.focus());
  }
  $('reviseRequest').onclick=()=>{
    if(!routing)return;
    const old=routing;
    q.value=old.text;routing=null;$('projectQuestion').hidden=true;
    render();remember();q.focus();
    if(old.kind==='import')$('importDialog').showModal();
  };
  function docView() {
    const target=$('doc'),d=draft.document;
    target.replaceChildren();
    $('docHeading').textContent='TFS 需求草稿';
    const pending=draft.pending;
    $('badge').textContent=pending.length?pending.length+' 项待确认':draft.created_item?'已创建':draft.blockers.length?'整理中':'可核对';
    $('badge').className=draft.blockers.length?'pending':'';
    $('badge').hidden=false;
    if(draft.created_item) target.append(link('已创建 TFS #'+draft.created_item+' ↗',draft.item_url));
    if(draft.locked&&!draft.created_item&&!busy())target.append(node('p','创建结果未确认，请联系管理员核对，避免重复创建。','pendingText'));
    if(!d.title)target.append(node('p',busy()?'正在整理第一版草稿…':'可以继续对话，也可以点击编辑直接填写。'));
    else target.append(node('h2',d.title));
    for (const [key,name] of [['background','需求背景'],['scope','适用范围']]){
      if(!d[key])continue;
      target.append(node('h3',name),node('p',d[key],changed&&lastDoc?.[key]!==d[key]?'changed':''));
    }
    const list=node('ol');
    for(const line of d.checks||[])list.append(node('li',line,changed&&!lastDoc?.checks?.includes(line)?'changed':''));
    if(list.children.length)target.append(node('h3','需求与验收'),list);
    if(pending.length)target.append(node('div','待确认　'+pending.join('\n'),'pendingText'));
    if(d.title&&draft.blockers.length&&!pending.length)target.append(node('div',draft.blockers.join('，'),'pendingText'));
    $('draftTab').textContent='需求草稿'+(pending.length?' ('+pending.length+')':'');
    $('actions').querySelector('[data-copy]').disabled=!d.title;
  }
  function questionView(el,ask) {
    el.append(node('div',ask.text,'question'));
    let picked=[];
    for(const value of ask.options||[]){
      const label=node('label',null,'choice'),input=node('input');
      input.type=ask.multiple?'checkbox':'radio';input.name='answer';input.value=value;
      input.onchange=()=>{picked=[...el.querySelectorAll('input:checked')].map(x=>x.value);};
      label.append(input,value);el.append(label);
    }
    const row=node('div',null,'choose');
    row.append(button('暂时跳过',()=>submit('ask','暂时跳过')));
    row.append(button(ask.options?.length?'确认答案 →':'输入答案 ↓',()=>{
      const val=[picked.join('、'),q.value.trim()].filter(Boolean).join('。');
      if(val)submit('ask',val);else{q.focus();toast('请选择答案或直接输入补充说明');}
    },'primary'));
    el.append(row);
  }
  function conversation() {
    const list=$('dialogue');
    list.replaceChildren();
    draft.messages.forEach((m,i)=>{
      if(m.role==='user'){
        const b=node('div',m.text,'userText');
        if(m.files?.length)b.append(node('div','附件　'+m.files.join('、')));
        list.append(b);return;
      }
      const wrapper=node('div',null,'response'),el=node('div');
      wrapper.append(node('span',null,'orange-avatar'),el);
      el.append(node('strong','DevCore'));
      if(m.skills?.length)el.append(node('small',m.skills.join(' / ')));
      el.append(node('p',m.text));
      const active=i===draft.messages.length-1;
      if(active&&draft.sources?.length){
        const details=node('details',null,'sources');
        details.append(node('summary','参考资料与依据  ('+draft.sources.length+')'));
        for(const s of draft.sources)details.append(node('p',s.ref+'　'+s.fact));
        el.append(details);
      }
      if(m.question){
        if(active&&!busy()&&!frozen()&&draft.pending.includes(m.question.text))questionView(el,m.question);
        else el.append(node('p',m.question.text));
      }
      list.append(wrapper);
    });
    if(busy()){
      if(currentText)list.append(node('div',currentText,'userText'));
      const response=node('div',null,'response'),state=node('div',null,'progressText');
      state.id='live';state.setAttribute('role','status');state.textContent=draft.job?.progress||'正在处理…';
      response.append(node('span',null,'orange-avatar'),state);list.append(response);
    }
    list.scrollTop=list.scrollHeight;
  }
  function render() {
    $('work').dataset.page=draft?'chat':'start';
    showFiles();
    $('notice').hidden=true;
    if(draft){
      conversation();docView();
      if(draft.job?.status==='failed'&&!busy())error(Error(draft.job.progress));
    }
    historyList();controls();resize();
  }
  async function ensure(projectKey) {
    if(draft)return;
    rail(false);
    draft=await request(api,'POST',{project_key:projectKey});
    sessionStorage.removeItem(memory+'new');remember();
    const url=new URL(location.href);url.searchParams.set('draft',draft.id);history.replaceState({},'',url);
    drafts.unshift(draft);
  }
  function showFiles(){
    const files=$('files');files.replaceChildren();
    for(const f of draft?.files||[])files.append(button(f.name+(f.note?' ('+f.note+')':'')+' ×',()=>removeFile(f.id),''));
    stagedFiles.forEach((file,i)=>files.append(button(file.name+' ×',()=>{if(!busy()){stagedFiles.splice(i,1);showFiles();controls();}},'')));
  }
  async function uploadPending(){
    while(stagedFiles.length){
      const body=new FormData();body.append('file',stagedFiles[0]);
      draft=await request(api+'/'+draft.id+'/assets?revision='+draft.revision,'POST',body);
      stagedFiles.shift();showFiles();
    }
  }
  async function watch() {
    closeStream();
    const g=generation,id=draft.id;
    async function reload() {
      if(g!==generation)return;
      closeStream();
      try{
        const fresh=await request(api+'/'+id);
        if(g!==generation)return;
        changed=!!lastDoc&&fresh.revision!==draft.revision;
        draft=fresh;
        if(fresh.job?.status==='completed'){
          currentText='';q.value='';remember();
        }else if(fresh.job?.status==='failed'&&currentText){
          q.value=currentText;remember();
        }
        render();
        if(busy()){watch();return;}
        if(fresh.job?.kind==='review'&&fresh.job.status==='completed')showReview();
        if(fresh.created_item)panel('draft');
        if(fresh.job?.kind==='review'&&fresh.job.status==='failed')panel('chat');
        index().catch(error);
      }catch(e){if(g===generation){error(e);retry=setTimeout(reload,3500);}}
    }
    const es=new EventSource(api+'/'+id+'/events');channel=es;
    es.onmessage=e=>{
      if(g!==generation||channel!==es)return;
      const msg=JSON.parse(e.data);
      if(!['running','queued'].includes(msg.status)){reload();return;}
      if($('live'))$('live').textContent=msg.partial||msg.progress;
    };
    es.onerror=()=>{if(g===generation&&es===channel){closeStream();retry=setTimeout(reload,1500);}};
  }
  async function submit(kind,text='',extra={},confirmedKey='') {
    if(busy()||frozen()||loading)return;
    $('notice').hidden=true;
    if(kind==='ask'&&$('research').checked)kind='research';
    sending=true;controls();
    try{
      if(!draft){
        let key=confirmedKey;
        const original=routing||{kind,text,extra};
        if(!key){
          let answer=await request(api+'/identify','POST',{text,files:routing?[]:stagedFiles.map(f=>f.name),item:extra.item});
          if(!answer.project_key&&!answer.candidates.length&&!routing&&stagedFiles.length){
            const form=new FormData();
            stagedFiles.forEach(f=>form.append('files',f));
            answer=await request(api+'/identify-material','POST',form);
          }
          if(!answer.project_key){askProject(answer,original);return;}
          key=answer.project_key;
        }
        ({kind,text,extra}=original);
        q.value=text;routing=null;$('projectQuestion').hidden=true;
        await ensure(key);
      }
      if(stagedFiles.length)await uploadPending();
      const payload={kind,id:crypto.randomUUID(),revision:draft.revision,text,...extra};
      lastDoc=draft.document;
      draft=await request(api+'/'+draft.id+'/jobs','POST',payload);
      if($('importDialog').open)$('importDialog').close();
      if($('featureDialog').open)$('featureDialog').close();
      currentText=text;changed=false;$('research').checked=false;q.value='';
      sending=false;panel('chat');render();watch();
    }catch(e){
      if(draft&&$('work').dataset.page!=='review')render();
      if(kind==='create'){
        $('create').disabled=true;
        toast('请刷新核对提交状态，避免重复创建');
      }
      error(e);
    }finally{sending=false;controls();}
  }
  $('stop').onclick=async()=>{
    if(!draft||sending)return;
    try{await request(api+'/'+draft.id+'/stop','POST',{});}catch(e){error(e);}
  };
  $('sendForm').onsubmit=e=>{
    e.preventDefault();
    if(!q.value.trim()&&(routing||(!draft?.files.length&&!stagedFiles.length))){q.focus();return;}
    submit('ask',q.value.trim());
  };
  function addFiles(input) {
    if(busy()||frozen()||loading||!input?.length)return;
    $('attachments').value='';
    if(input.length+stagedFiles.length+(draft?.files.length||0)>6){error(Error('每轮最多 6 份附件'));return;}
    if(input.some(f=>!f.size||f.size>12*1024*1024)){error(Error('请选择非空且不超过 12 MB 的文件'));return;}
    if(input.some(f=>!$('attachments').accept.split(',').includes('.'+f.name.split('.').pop().toLowerCase()))){
      error(Error('请添加图片、PDF、Office 文档或文本文件'));return;
    }
    stagedFiles.push(...input);$('notice').hidden=true;showFiles();controls();
  }
  async function removeFile(id) {
    if(busy())return;
    try{draft=await request(api+'/'+draft.id+'/assets/'+id+'?revision='+draft.revision,'DELETE');render();}catch(e){error(e);}
  }
  $('attach').onclick=()=>$('attachments').click();
  $('attachments').onchange=e=>addFiles([...e.target.files]);
  q.onpaste=e=>{if(e.clipboardData.files.length){e.preventDefault();addFiles([...e.clipboardData.files]);}};
  $('sendForm').ondragover=e=>{e.preventDefault();$('sendForm').classList.add('dragging');};
  $('sendForm').ondragleave=()=>$('sendForm').classList.remove('dragging');
  $('sendForm').ondrop=e=>{e.preventDefault();$('sendForm').classList.remove('dragging');addFiles([...e.dataTransfer.files]);};
  document.querySelectorAll('[data-close]').forEach(b=>b.onclick=()=>b.closest('dialog').close());
  $('import').onclick=()=>{$('item').value='';$('importDialog').showModal();};
  $('importForm').onsubmit=e=>{e.preventDefault();submit('import','',{item:Number($('item').value)});};
  $('edit').onclick=()=>{
    const d=draft.document;
    for(const name of ['title','background','scope'])$(name).value=d[name]||'';
    $('checks').value=(d.checks||[]).join('\n');
    $('resolved').checked=false;$('resolveBox').hidden=!draft.pending.length;
    $('editor').querySelector('.problem').textContent='';
    $('editor').showModal();
  };
  $('editForm').onsubmit=async e=>{
    e.preventDefault();if(busy())return;
    const doc={checks:$('checks').value.split('\n')};
    for(const key of ['title','background','scope'])doc[key]=$(key).value;
    try{
      lastDoc=draft.document;
      draft=await request(api+'/'+draft.id,'PATCH',{revision:draft.revision,document:doc,resolved:$('resolved').checked});
      changed=true;$('editor').close();render();index().catch(error);toast('修改已保存');
    }catch(ex){error(ex);}
  };
  $('preview').onclick=()=>{
    $('featureDialog').querySelector('.problem').textContent='';
    $('feature').value=draft.review?.feature?.id||'';
    $('featureDialog').showModal();
    $('feature').focus();
  };
  $('featureForm').onsubmit=e=>{
    e.preventDefault();
    const id=Number($('feature').value);
    if(!Number.isSafeInteger(id)||id<1||id>2147483647){error(Error('请填写有效的特性编号'));return;}
    submit('review','',{feature_id:id});
  };
  $('back').onclick=()=>{render();panel('chat');};
  for(const b of document.querySelectorAll('[data-copy]'))b.onclick=async()=>{
    const d=draft.document;
    const content=[d.title,'','需求背景',d.background,'','适用范围',d.scope,'','需求与验收',
      ...d.checks.map((s,i)=>(i+1)+'. '+s),...(draft.pending.length?['','待确认',...draft.pending]:[])].join('\n');
    try{await navigator.clipboard.writeText(content);toast('已复制标题和描述');}
    catch{const text=node('textarea');text.value=content;document.body.append(text);text.select();
      const ok=document.execCommand('copy');text.remove();toast(ok?'已复制':'剪贴板不可用，请选择正文复制');}
  };
  function showReview() {
    const r=draft.review;
    $('work').dataset.page='review';$('docHeading').textContent='用户情景';$('badge').hidden=true;
    $('reviewState').textContent='✓ 已完成需求确认';$('reviewError').textContent='';
    const el=$('inputs'),checks=$('reviewChecks'),more=node('details');
    more.append(node('summary','日期、负责人及产品信息'));el.replaceChildren();
    el.append(node('label','所属项目'),node('div',draft.project));
    const parent=r.feature, identity=r.identity;
    el.append(node('label','所属特性'),link('#'+parent.id+' '+parent.title+' ↗',parent.url),
      node('div',parent.state+' · '+parent.area,'featureMeta'));
    el.append(button('更换特性',()=>$('preview').click()));
    el.append(node('label','TFS 创建人'),node('div',identity.name+(identity.personal?' · 本人 PAT':' · 平台服务账号')));
    el.append(link('设置个人 PAT ↗','/#my-tfs'));
    for(const [k,v] of Object.entries(r.fields)){
      const label=node('label',k==='区域路径'?'区域':k==='迭代路径'?'迭代':k);
      const choices=r.choices[k];
      const field=node(choices?'select':'input');
      if(choices){
        if(!v)field.add(new Option('请选择',''));
        for(const opt of choices)field.add(new Option(opt.split('\\').pop(),opt));
      }else if(k.endsWith('日期'))field.type='date';
      field.name=k;field.required=true;field.value=v;field.maxLength=180;
      field.addEventListener('invalid',()=>{if(more.contains(field))more.open=true;});
      label.append(field);
      (['区域路径','迭代路径','产品名称'].includes(k)?el:more).append(label);
    }
    el.append(more);
    const iteration=$('confirm').elements.namedItem('迭代路径');
    if(iteration)iteration.onchange=()=>{
      const dates=r.dates?.[iteration.value];
      if(!dates)return;
      const start=$('confirm').elements.namedItem('开始日期'),end=$('confirm').elements.namedItem('目标日期');
      if(start&&end){start.value=dates[0];end.value=dates[1];more.open=true;}
    };
    checks.replaceChildren(node('b','提交检查'),node('p','项目与范围已确认'),node('p',draft.document.checks.length+' 条验收标准'),node('p','没有待确认事项'));
    if(parent.state==='已关闭')checks.append(checkbox('closedFeature','该特性已关闭，确认仍挂在此特性下'));
    if(r.duplicates.length){
      checks.append(node('h3','相似的未完成需求'));
      for(const dup of r.duplicates){const row=node('div');row.append(link('#'+dup.id+' '+dup.title+'（'+dup.state+'）',dup.url));checks.append(row);}
      checks.append(checkbox('allowDuplicate','已核对相似需求，仍需新建'));
    }else checks.append(node('p','未发现高度相似的活动需求'));
    if(draft.imported_id)checks.append(checkbox('asNew','另建新单，保留原 TFS #'+draft.imported_id));
    $('work').scrollTop=0;$('doc').scrollTop=0;$('fields').scrollTop=0;$('fieldScroll').scrollTop=0;
  }
  $('confirm').onsubmit=e=>{
    e.preventDefault();
    const fields=Object.fromEntries(new FormData(e.target));
    const r=draft.review;
    if(!confirm('将以 '+r.identity.name+' 的身份，在特性 #'+r.feature.id+'「'+r.feature.title+'」下新建用户情景。确认创建？'))return;
    submit('create','',{review_id:r.id,feature_id:r.feature.id,closed_feature:!!$('closedFeature')?.checked,confirmed:true,allow_duplicate:!!$('allowDuplicate')?.checked,
          as_new:!!$('asNew')?.checked,fields});
  };
  index().then(()=>openDraft(new URL(location.href).searchParams.get('draft'),true)).catch(error);
  setInterval(()=>{if(!document.hidden&&!busy())index().catch(()=>{});},30000);
})();

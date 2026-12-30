(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const api = '/api/stories';
  const mobile = document.body.classList.contains('qa-mobile');
  const phone = matchMedia('(max-width:750px)');
  const split = matchMedia('(min-width:981px)');
  const q = $('query');
  // Older embedded browsers support getRandomValues but not randomUUID.
  function jobId(){
    if(crypto.randomUUID)return crypto.randomUUID();
    const bytes=crypto.getRandomValues(new Uint8Array(16));
    bytes[6]=(bytes[6]&15)|64;
    bytes[8]=(bytes[8]&63)|128;
    const hex=Array.from(bytes,n=>n.toString(16).padStart(2,'0')).join('');
    return [hex.slice(0,8),hex.slice(8,12),hex.slice(12,16),hex.slice(16,20),hex.slice(20)].join('-');
  }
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
  let waitClock, startedAt;
  let focused='', batchId='', answerDrafts=new Map();
  const writer=new window.StoryWriter({follow:nearLatest,scroll:scrollToLatest});
  const paperWriter=new window.StoryWriter({draft:true});
  function finishTyping(){
    writer.finish();paperWriter.finish();
  }
  document.addEventListener('visibilitychange',()=>{if(document.hidden)finishTyping();});
  document.addEventListener('autodev:appearance',finishTyping);
  $('doc').addEventListener('pointerdown',()=>paperWriter.finish());
  $('doc').addEventListener('wheel',()=>paperWriter.finish(),{passive:true});
  const memory='story-'+window.__USER__.id+'-';
  let folded=localStorage.getItem(memory+'folded')==='1';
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
    if(res.status===401){
      if(mobile)location.reload();else location.assign('/login?story=1');
      throw Error('请重新登录');
    }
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
    if(draft&&$('work').dataset.page==='chat'&&$('currentQuestion')){
      requestAnimationFrame(()=>{
        scrollToLatest();
        if(document.activeElement===q)q.scrollIntoView({block:'nearest'});
      });
    }
  });
  rail(false);
  if(mobile){
    const viewport=window.visualViewport;
    const fit=()=>{
      const typing=document.activeElement?.matches('textarea,input:not([type=radio],[type=checkbox],[type=file])');
      const height=viewport?.height||innerHeight;
      const keyboard=typing&&(innerHeight-height>100||height<550)&&(!viewport||viewport.scale===1);
      document.body.classList.toggle('qa-keyboard',!!keyboard);
      if(keyboard)document.body.style.setProperty('--qa-app-height',Math.round(height)+'px');
      else document.body.style.removeProperty('--qa-app-height');
    };
    viewport?.addEventListener('resize',fit);
    window.addEventListener('focusin',fit);
    window.addEventListener('focusout',()=>requestAnimationFrame(fit));
    window.addEventListener('pageshow',e=>{
      if(e.persisted)location.reload();
    });
    document.addEventListener('autodev:pat-changed',()=>{
      if($('work').dataset.page==='review'&&!busy()){
        // The old review is bound to the previous TFS identity.
        panel('chat');render();submit('review');
      }else toast('个人 PAT 设置已更新');
    });
  }
  document.addEventListener('autodev:appearance',()=>{
    const follow=nearLatest();
    resize();
    if(follow)scrollToLatest();
  });
  function panel(mode) {
    const reopen=mode==='chat'&&$('work').dataset.panel==='draft'&&!$('chat').clientHeight;
    $('work').dataset.panel=mode;
    $('chatTab').setAttribute('aria-pressed',String(mode==='chat'));
    $('draftTab').setAttribute('aria-pressed',String(mode==='draft'));
    if(reopen)scrollToLatest();
  }
  $('chatTab').onclick=()=>panel('chat');
  $('draftTab').onclick=()=>panel('draft');
  function paperLayout(){
    const closed=split.matches&&folded&&$('work').dataset.page==='chat'&&!draft?.created_item;
    $('work').dataset.folded=String(closed);
    $('expandPaper').hidden=!closed;
    $('collapsePaper').hidden=!split.matches||!!draft?.created_item||$('work').dataset.page!=='chat';
  }
  function foldPaper(value){
    const follow=nearLatest();
    folded=value;
    localStorage.setItem(memory+'folded',value?'1':'0');
    paperLayout();resize();
    if(follow)scrollToLatest();
    $(value?'expandPaper':'collapsePaper').focus({preventScroll:true});
  }
  $('collapsePaper').onclick=()=>foldPaper(true);
  $('expandPaper').onclick=()=>foldPaper(false);
  split.addEventListener('change',()=>{paperLayout();resize();});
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
    sessionStorage.setItem(memory+(draft?.id||'new'),draft?.pending.length?'':q.value);
    if(!draft)return;
    const key=memory+draft.id+'-pending';
    if(!draft.pending.length){sessionStorage.removeItem(key);return;}
    sessionStorage.setItem(key,JSON.stringify({revision:draft.revision,focused,batchId,notes:[...answerDrafts]}));
  }
  function resize() {
    q.style.height='auto'; q.style.height=Math.min(q.scrollHeight,innerHeight*.18)+'px';
  }
  function controls() {
    const disabled=busy()||frozen()||loading;
    const answering=!!$('currentQuestion')&&!busy();
    $('work').classList.toggle('answering',answering);
    $('send').hidden=busy();
    $('send').disabled=disabled||!projects.length;
    $('attachments').disabled=$('attach').disabled=$('research').disabled=$('import').disabled=answering||$('send').disabled;
    const answer=answering?answerText():'';
    if(answering&&(!answer||($('customAnswer').checked&&!q.value.trim())))$('send').disabled=true;
    q.setCustomValidity(answer.length>12000?'回答超过 12000 字，请精简后发送。':'');
    document.querySelectorAll('.choice input,#customAnswer,.showPending,#projectQuestion button,#files button').forEach(b=>b.disabled=disabled);
    $('prevCard').disabled=disabled||!answering||draft.pending.indexOf(focused)<=0;
    $('nextCard').disabled=disabled||!answering||draft.pending.indexOf(focused)>=draft.pending.length-1;
    $('badge').disabled=disabled||!draft?.pending.length;
    document.querySelectorAll('.pendingItem').forEach(b=>b.disabled=disabled);
    $('stop').hidden=!busy()||sending||draft?.job?.kind==='create';
    $('edit').disabled=disabled;
    $('preview').disabled=disabled||!!draft?.blockers?.length||!!draft?.files?.length||!!stagedFiles.length;
    if($('reviewStory'))$('reviewStory').hidden=$('preview').disabled;
    if(mobile)$('mobilePat').disabled=busy();
    $('preview').title=draft?.blockers?.join('，')||'核对 TFS 录入信息';
    $('create').disabled=disabled;
    $('new').disabled=sending;
    $('saved').textContent=draft&&!busy()?(draft.created_item?'已创建 TFS':answering?'回答暂存于本页':'✓ 已自动保存'):'';
    q.placeholder=busy()?'等待回复…':routing?'直接回复项目名称，如“成都网络发令”':answering?
      ($('customMark').hidden?'自定义输入，填写你的回答…':$('customAnswer').type==='checkbox'?'输入其他选项，可与上方选项一起发送…':'输入你的回答…'):
      draft?'补充业务细节，也可以粘贴截图…':'描述客户的想法，或直接粘贴截图…';
    q.setAttribute('aria-label',answering?'自定义输入':routing?'回复项目名称':'输入需求');
    if(answering)q.setAttribute('aria-describedby','currentQuestion');else q.removeAttribute('aria-describedby');
    $('send').querySelector('span').textContent=routing?'确认项目':answering?'确认':draft?'发送':'开始梳理';
    q.disabled=disabled;
    $('composer').hidden=frozen()&&!busy()&&!!draft?.created_item;
  }
  function closeStream() {
    channel?.close();clearTimeout(retry);channel=null;
  }
  function reset() {
    finishTyping();
    $('toast').hidden=true;
    focused='';batchId='';answerDrafts.clear();
    closeStream();generation++;lastDoc=null;changed=false;currentText='';routing=null;stagedFiles=[];
    clearInterval(waitClock);startedAt=null;
    $('projectQuestion').hidden=true;
    $('notice').hidden=true;$('research').setAttribute('aria-pressed','false');
    rail(false);
    panel('chat');
  }
  function restoreInput() {
    q.value=sessionStorage.getItem(memory+(draft?.id||'new'))||'';
    if(draft?.pending.length){
      const raw=sessionStorage.getItem(memory+draft.id+'-pending');
      if(raw){
        const state=JSON.parse(raw);
        if(state.revision==null||state.revision===draft.revision){
          focused=state.focused;
          answerDrafts=new Map(state.notes);
          batchId=state.batchId||'';
          if(batchId&&!busy()&&draft.pending.every(confirmed))retryCard(draft.job?.id===batchId);
        }else{
          sessionStorage.removeItem(memory+draft.id+'-pending');
          q.value='';
        }
      }
      if(draft.job?.answer_to)focused=draft.job.answer_to;
      if(focused&&!draft.pending.includes(focused))q.value='';
      syncPending();
    }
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
      restoreInput();loading=false;
      if(busy()){currentText=d.job.text||'';q.value='';}
      render();
      if(busy())watch();
      else if(mobile&&d?.created_item)panel('draft');
      else if(d?.review?.id&&d.job?.kind==='review'&&d.job.status==='completed')showReview();
    }catch(e){error(e);}
  }
  window.addEventListener('popstate',()=>openDraft(new URL(location.href).searchParams.get('draft'),true));
  $('new').onclick=()=>{sessionStorage.removeItem(memory+'new');openDraft(null).then(()=>q.focus());};
  q.oninput=()=>{
    if($('currentQuestion')){
      $('customAnswer').checked=!!q.value;
      saveAnswer(q.value);controls();
    }else if(!routing)remember();
    resize();
  };
  $('research').onclick=()=>{
    const b=$('research');
    b.setAttribute('aria-pressed',String(b.getAttribute('aria-pressed')!=='true'));
  };
  q.onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing&&!mobile&&!phone.matches){e.preventDefault();$('sendForm').requestSubmit();}};

  function askProject(answer,original) {
    clearInterval(waitClock);$('dialogue').replaceChildren();
    routing=original;
    $('work').dataset.page='identify';
    $('projectQuestion').hidden=false;
    paperLayout();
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
  function syncPending(){
    const {pending,messages}=draft;
    for(const text of answerDrafts.keys())if(!pending.includes(text))answerDrafts.delete(text);
    if(pending.includes(focused))return;
    const preferred=messages[messages.length-1]?.question?.text;
    focused=pending.includes(preferred)?preferred:pending[0]||'';
  }
  function currentAsk(){
    // New responses describe every card. Existing drafts may only have a
    // question attached to an older message, or just the pending text.
    for(let i=draft.messages.length-1;i>=0;i--){
      const message=draft.messages[i];
      const card=message.cards?.find(c=>c.text===focused);
      if(card)return card;
      if(message.question?.text===focused&&message.question.options?.length)return message.question;
    }
    const binary=(focused.match(/是否/g)||[]).length===1&&!/还是|或者|分别|哪些|如何|什么|哪个|[？?].+/.test(focused);
    return {text:focused,options:binary?['是','否']:[]};
  }
  const confirmed=text=>answerDrafts.get(text)?.confirmed||'';
  function markPending(){
    const total=draft.pending.length;
    if(!total)return;
    const done=draft.pending.filter(confirmed).length, count=total-done;
    $('remaining').textContent=count?'剩余 '+count+' 张待确认':'全部已确认';
    $('confirmedCount').textContent='已确认 '+done+' / '+total;
    const meter=$('cardProgress');
    meter.title=$('confirmedCount').textContent+'，剩余 '+count+' 张';
    meter.setAttribute('aria-valuemax',total);
    meter.setAttribute('aria-valuenow',done);
    meter.setAttribute('aria-valuetext',meter.title);
    meter.replaceChildren(...draft.pending.map(text=>node('i',null,confirmed(text)?'complete':text===focused?'current':'')));
    if($('currentQuestion'))$('composer').dataset.depth=Math.max(1,Math.min(3,count));
    $('badge').textContent=count?count+' 项待确认':'正在汇总';
    $('draftTab').textContent='需求草稿'+(count?' ('+count+')':'');
    document.querySelectorAll('.pendingItem').forEach((row,i)=>{
      const text=draft.pending[i];
      row.setAttribute('aria-current',String(text===focused));
      row.querySelector('.itemState').textContent=confirmed(text)?'已确认':text===focused?'回答中':'待确认';
    });
  }
  function selectPending(text){
    if(busy()||frozen()||!draft.pending.includes(text))return;
    finishTyping();
    const previous=draft.pending.indexOf(focused);
    focused=text;
    q.value='';
    panel('chat');
    questionView(draft.pending.indexOf(focused)<previous?-1:1);
    remember();controls();resize();scrollToLatest();
    $('currentQuestion').focus({preventScroll:true});
  }
  $('prevCard').onclick=()=>selectPending(draft.pending[draft.pending.indexOf(focused)-1]);
  $('nextCard').onclick=()=>selectPending(draft.pending[draft.pending.indexOf(focused)+1]);
  function showPending(){
    if(!$('pendingList'))return;
    if(split.matches&&folded)foldPaper(false);
    finishTyping();panel('draft');
    const row=$('pendingList').querySelector('[aria-current="true"]')||$('pendingList').querySelector('button');
    $('pendingList').scrollIntoView({block:'start'});
    row?.focus({preventScroll:true});
    row?.scrollIntoView({block:'nearest'});
  }
  $('badge').onclick=document.querySelector('.showPending').onclick=showPending;
  function pendingList(target){
    const box=node('section',null,'pendingList');
    box.id='pendingList';
    box.setAttribute('aria-label','待确认事项');
    box.append(node('h3','待确认事项'));
    draft.pending.forEach((text,i)=>{
      const row=button('',()=>selectPending(text),'pendingItem');
      row.append(node('span',String(i+1).padStart(2,'0'),'itemNumber'),document.createTextNode(text),node('span','','itemState'));
      box.append(row);
    });
    target.append(box);markPending();
  }
  function documentSections(target,d,previous) {
    for(const [key,name] of [['background','需求背景'],['scope','适用范围']]){
      if(!d[key])continue;
      target.append(node('h3',name),node('p',d[key],previous&&previous[key]!==d[key]?'changed':''));
    }
    const list=node('ol');
    for(const line of d.checks||[])list.append(node('li',line,previous&&!previous.checks?.includes(line)?'changed':''));
    if(list.children.length)target.append(node('h3','需求与验收'),list);
  }
  function docView(animate) {
    const target=$('doc'),d=draft.document;
    paperWriter.cancel();
    target.replaceChildren();
    $('docHeading').textContent='TFS 需求草稿';
    const pending=draft.pending;
    $('badge').textContent=pending.length?pending.length+' 项待确认':draft.created_item?'已创建':draft.blockers.length?'整理中':'可核对';
    $('badge').title=pending.length?'查看全部待确认事项':'';
    $('badge').className=draft.blockers.length?'pending':'';
    $('badge').hidden=false;
    $('preview').hidden=!!draft.created_item;
    $('develop').hidden=!draft.created_item;
    if(draft.created_item){
      target.append(link('已创建 TFS #'+draft.created_item+' ↗',draft.item_url));
      $('develop').onclick=()=>{
        location.assign((mobile?'/mobile/#submit/':'/#develop/')+draft.created_item);
      };
    }
    if(draft.locked&&!draft.created_item&&!busy())target.append(node('p','创建结果未确认，请联系管理员核对，避免重复创建。','pendingText'));
    if(!d.title)target.append(node('p',busy()?'正在整理第一版草稿…':'可以继续对话，也可以点击编辑直接填写。'));
    else target.append(node('h2',d.title));
    documentSections(target,d,changed?(lastDoc||{}):null);
    if(pending.length)pendingList(target);
    if(d.title&&draft.blockers.length&&!pending.length)target.append(node('div',draft.blockers.join('，'),'pendingText'));
    if(!pending.length)$('draftTab').textContent='需求草稿';
    $('actions').querySelector('[data-copy]').disabled=!d.title;
    if(animate&&target.clientHeight){
      const updates=Array.from(target.querySelectorAll(lastDoc?.title?'.changed':':scope > h3,.changed'));
      if(d.title&&d.title!==lastDoc?.title)updates.unshift(target.querySelector('h2'));
      paperWriter.start(updates.map(el=>({el,text:el.textContent})));
    }
  }
  const selected=()=>Array.from($('presets').querySelectorAll('input:checked'),el=>el.value);
  function answerText(){
    if(!$('currentQuestion'))return q.value.trim();
    const values=selected();
    if(q.value.trim()&&($('customAnswer').checked||$('customMark').hidden))values.push(q.value.trim());
    return values.join('、');
  }
  function saveAnswer(text=answerDrafts.get(focused)?.text||''){
    const wasConfirmed=confirmed(focused);
    batchId='';
    answerDrafts.set(focused,{selected:selected(),custom:$('customAnswer').checked,text});
    if(wasConfirmed)markPending();
    remember();
  }
  function confirmCard(value){
    if(!value||busy()||frozen()||!draft.pending.includes(focused))return;
    const {pending}=draft;
    answerDrafts.get(focused).confirmed=value;
    const start=pending.indexOf(focused)+1;
    const next=pending.slice(start).concat(pending.slice(0,start)).find(text=>!confirmed(text));
    if(next){
      selectPending(next);
      return;
    }
    // A lost POST response can be retried with the same id. Editing a card
    // invalidates that id, as does a terminal failure reported by the server.
    if(!batchId)batchId=jobId();
    remember();
    const pending_answers=pending.map((text,index)=>({index,answer:confirmed(text)}));
    submit('ask','',{id:batchId,pending_answers});
  }
  function retryCard(terminal){
    if(terminal)batchId='';
    const note=answerDrafts.get(focused);
    if(note)delete note.confirmed;
  }
  function changeChoice(){
    const custom=$('customAnswer').checked;
    q.value=custom?answerDrafts.get(focused)?.text||'':'';
    saveAnswer();controls();resize();
    if(custom&&this===$('customAnswer'))q.focus();
  }
  $('customAnswer').onchange=changeChoice;
  function questionView(direction=0){
    const active=!!focused&&!!draft&&!busy()&&!frozen();
    const form=$('sendForm'),body=$('cardBody'),custom=$('customAnswer');
    $('work').classList.toggle('answering',active);
    $('cardHead').hidden=$('cardPrompt').hidden=!active;
    $('presets').replaceChildren();$('cardPrompt').replaceChildren();
    $('customMark').hidden=$('presets').hidden=true;
    custom.checked=false;
    q.rows=active?1:2;
    delete $('composer').dataset.depth;
    if(!active){
      $('answers').removeAttribute('role');$('answers').removeAttribute('aria-labelledby');
      return;
    }
    const ask=currentAsk(),count=draft.pending.length,index=draft.pending.indexOf(focused);
    const options=[...new Set((ask.options||[]).filter(s=>s&&!/^(其他|其它|自定义(回答|输入)?|暂时跳过)$/.test(s)))];
    const multi=ask.multiple===true;
    const title=node('h3',ask.text,'question');
    title.id='currentQuestion';title.tabIndex=-1;
    $('cardPrompt').append(node('span',options.length?(multi?'多选':'单选'):'填写','singleTag'),title);
    $('cardNav').hidden=count===1;
    $('cardPosition').textContent=(index+1)+' / '+count;
    $('cardPosition').setAttribute('aria-label','当前是第 '+(index+1)+' 张，共 '+count+' 张');
    $('answers').setAttribute('role',multi||!options.length?'group':'radiogroup');
    $('answers').setAttribute('aria-labelledby',title.id);
    $('customMark').hidden=$('presets').hidden=!options.length;
    let note=answerDrafts.get(focused)??q.value;
    if(typeof note==='string'){
      // Restore text saved by versions that used the composer for preset answers.
      const preset=options.includes(note);
      note={selected:preset?[note]:[],custom:!!note&&!preset,text:preset?'':note};
    }
    const picked=note.selected||[];
    if(picked.some(s=>!options.includes(s))||(!multi&&picked.length>1)){
      note={selected:[],custom:true,text:[...picked,note.custom&&note.text].filter(Boolean).join('、')};
    }
    custom.type=multi?'checkbox':'radio';
    for(const value of options){
      const label=node('label',null,'choice'),input=node('input');
      input.type=custom.type;input.name='answer';input.value=value;
      input.checked=note.selected.includes(value);
      input.onchange=changeChoice;
      input.onkeydown=e=>{
        if(e.key==='Enter'&&!e.isComposing){
          e.preventDefault();
          if(!input.checked)input.click();
          if(!$('send').disabled)form.requestSubmit();
        }
      };
      label.append(input,node('span',value));$('presets').append(label);
    }
    answerDrafts.set(focused,note);
    custom.checked=note.custom;
    q.value=note.custom?note.text:'';
    markPending();
    body.scrollTop=0;
    if(direction&&body.animate&&document.documentElement.dataset.motion==='full'&&!matchMedia('(prefers-reduced-motion: reduce)').matches){
      const timing={duration:280,easing:'cubic-bezier(.2,.75,.22,1)'};
      body.animate([{opacity:.1,transform:'translateX('+direction*30+'px)'},{opacity:1,transform:'none'}],timing);
      $('composer').animate([{transform:'translateY(-7px) scale(.985)'},{transform:'none'}],timing);
    }
  }
  function nearLatest(){
    const el=$('dialogue');
    return el.scrollHeight-el.scrollTop-el.clientHeight<60;
  }
  function scrollToLatest(){
    $('dialogue').scrollTop=$('dialogue').scrollHeight;
  }
  function progress(message,partial=''){
    if(!$('live'))return;
    const follow=nearLatest();
    $('live').textContent=message||'正在处理';
    if(partial){
      $('partial').hidden=false;
      writer.snapshot($('partial'),partial);
    }
    if(follow)scrollToLatest();
  }
  function waitingTurn(list,stage){
    const job=sending?null:draft.job;
    if(currentText||['ask','research'].includes(job?.kind)){
      list.append(node('div',currentText||'已发送附件','userText'));
    }
    list.append($('waitingTurn').content.cloneNode(true));
    progress(stage||job?.progress,job?.partial);
    if(startedAt==null)startedAt=performance.now()-(job?.elapsed_seconds||0)*1000;
    const elapsed=$('elapsed');
    const tick=()=>{
      const seconds=Math.floor((performance.now()-startedAt)/1000);
      elapsed.textContent=seconds?seconds+' 秒':'';
    };
    tick();waitClock=setInterval(tick,1000);
  }
  function userMessage(m) {
    const bubble=node('div',m.text,'userText');
    if(m.answers?.length){
      const detail=node('details',null,'batchAnswers');
      detail.append(node('summary','查看确认明细'));
      m.answers.forEach(({question,answer},index)=>{
        detail.append(node('b',(index+1)+'. '+question),node('p',answer));
      });
      bubble.append(detail);
    }
    if(m.files?.length)bubble.append(node('div','附件　'+m.files.join('、')));
    return bubble;
  }
  function conversation(follow=true,stage='',animate=false) {
    const list=$('dialogue');
    const top=list.scrollTop;
    const seed=$('partial')?.textContent||'';
    writer.cancel();
    clearInterval(waitClock);
    list.replaceChildren();
    let answer;
    draft?.messages.forEach((m,i)=>{
      if(m.role==='user'){
        list.append(userMessage(m));return;
      }
      const wrapper=node('div',null,'response'),el=node('div');
      wrapper.append(node('span',null,'orange-avatar'),el);
      el.append(node('strong','DevCore'));
      if(m.skills?.length)el.append(node('small',m.skills.join(' / ')));
      const active=i===draft.messages.length-1;
      const reply=node('p',m.text);
      el.append(reply);
      if (!mobile && m.text) window.autoDevVoice?.addReader?.(el, m.text);
      if(active)answer=reply;
      if(active&&draft.sources?.length){
        const details=node('details',null,'sources');
        details.append(node('summary','参考资料与依据  ('+draft.sources.length+')'));
        for(const s of draft.sources)details.append(node('p',s.ref+'　'+s.fact));
        el.append(details);
      }
      if(!(active&&draft.pending.length)&&!draft.messages[i+1]?.answers){
        const answered=draft.messages[i+1]?.answer_to;
        if(answered||m.question)el.append(node('p',answered||m.question.text));
      }
      if(mobile&&active&&!busy()&&!frozen()&&!draft.blockers.length){
        const action=button('核对并提交到 TFS →',()=>$('preview').click(),'primary');
        action.id='reviewStory';el.append(action);
      }
      list.append(wrapper);
    });
    questionView(animate?1:0);
    if(busy())waitingTurn(list,stage);
    else if(animate&&answer){
      const turn=answer.parentElement;
      const parts=[{el:answer,text:answer.textContent}];
      turn.classList.add('typingTurn');
      writer.start(parts,seed,()=>turn.classList.remove('typingTurn'));
    }
    list.scrollTop=follow?list.scrollHeight:top;
  }
  function render(follow=true,animate=false) {
    $('work').dataset.page=draft?'chat':'start';
    paperLayout();
    showFiles();
    $('notice').hidden=true;
    if(draft){
      syncPending();
      conversation(follow,'',animate);docView(animate);
      if(draft.job?.status==='failed'&&!busy())error(Error(draft.job.progress));
    }else{
      clearInterval(waitClock);$('dialogue').replaceChildren();questionView();
    }
    historyList();controls();resize();
    if(follow)scrollToLatest();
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
        const sameJob=fresh.job?.id===draft.job?.id;
        if(sameJob&&['running','queued'].includes(fresh.job?.status)){
          draft=fresh;progress(fresh.job.progress,fresh.job.partial);watch();return;
        }
        const animate=sameJob&&fresh.job?.status==='completed'&&['ask','research'].includes(fresh.job.kind);
        changed=!!lastDoc&&fresh.revision!==draft.revision;
        draft=fresh;
        if(fresh.job?.status==='completed'){
          answerDrafts.clear();batchId='';focused='';
          syncPending();q.value='';remember();
        }else if(fresh.job?.status==='failed'&&batchId){
          retryCard(true);q.value='';remember();
        }else if(fresh.job?.status==='failed'&&currentText){
          q.value=currentText;remember();
        }
        if(!busy()){currentText='';startedAt=null;}
        render(nearLatest(),animate);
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
      progress(msg.progress,msg.partial);
    };
    es.onerror=()=>{if(g===generation&&es===channel){closeStream();retry=setTimeout(reload,1500);}};
  }
  async function submit(kind,text='',extra={},confirmedKey='') {
    if(busy()||frozen()||loading)return;
    finishTyping();
    $('toast').hidden=true;
    $('notice').hidden=true;
    const batch=extra.pending_answers;
    if(!batch&&kind==='ask'&&$('research').getAttribute('aria-pressed')==='true')kind='research';
    const isAnswer=kind==='ask'||kind==='research';
    const unsent=q.value;
    sending=true;startedAt=performance.now();
    if(isAnswer){
      currentText=batch?(batch.length===1?batch[0].answer:'已确认 '+batch.length+' 项需求'):(routing?.text||text)||'已发送附件';
      q.value='';resize();
      $('projectQuestion').hidden=true;
      if(!draft)$('work').dataset.page='starting';
      conversation(true,batch?'正在汇总确认结果':draft?'正在发送消息':'正在识别项目');
    }
    controls();
    try{
      if(!draft){
        let key=confirmedKey;
        const original=routing||{kind,text,extra};
        if(!key){
          let answer=await request(api+'/identify','POST',{text,files:routing?[]:stagedFiles.map(f=>f.name),item:extra.item});
          if(!answer.project_key&&!answer.candidates.length&&!routing&&stagedFiles.length){
            progress('正在从附件中识别项目');
            const form=new FormData();
            stagedFiles.forEach(f=>form.append('files',f));
            answer=await request(api+'/identify-material','POST',form);
          }
          if(!answer.project_key){askProject(answer,original);return;}
          key=answer.project_key;
        }
        ({kind,text,extra}=original);
        routing=null;$('projectQuestion').hidden=true;
        progress('正在准备需求草稿');
        await ensure(key);
      }
      if(!batch&&stagedFiles.length){progress('正在上传附件');await uploadPending();}
      const payload={kind,id:extra.id||jobId(),revision:draft.revision,text,...extra};
      lastDoc=draft.document;
      draft=await request(api+'/'+draft.id+'/jobs','POST',payload);
      if($('importDialog').open)$('importDialog').close();
      if($('epicDialog').open)$('epicDialog').close();
      if(batch&&draft.job.status==='completed'){
        answerDrafts.clear();batchId='';focused='';
      }
      if(batch&&draft.job.status==='failed')retryCard(true);
      currentText=draft.job.text||'';changed=false;$('research').setAttribute('aria-pressed','false');q.value='';remember();
      sending=false;panel('chat');render();
      if(busy())watch();
    }catch(e){
      sending=false;
      if(isAnswer){
        if(batch)retryCard(false);
        q.value=routing||batch?unsent:text;
        if(!routing)remember();
      }
      if(routing){
        clearInterval(waitClock);$('dialogue').replaceChildren();
        $('work').dataset.page='identify';$('projectQuestion').hidden=false;resize();
      }else if($('work').dataset.page!=='review')render();
      if(kind==='create'){
        $('create').disabled=true;
        toast('请刷新核对提交状态，避免重复创建');
      }
      error(e);
    }finally{
      sending=false;
      if(!busy()){startedAt=null;currentText='';}
      controls();
    }
  }
  $('stop').onclick=async()=>{
    if(!draft||sending)return;
    try{await request(api+'/'+draft.id+'/stop','POST',{});}catch(e){error(e);}
  };
  $('sendForm').onsubmit=e=>{
    e.preventDefault();
    const value=answerText();
    if($('send').disabled||!value&&(routing||(!draft?.files.length&&!stagedFiles.length))){q.focus();return;}
    if($('currentQuestion')){confirmCard(value);return;}
    submit('ask',value);
  };
  function addFiles(input) {
    if(busy()||frozen()||loading||$('currentQuestion')||!input?.length)return;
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
  $('sendForm').ondragover=e=>{e.preventDefault();if(!$('currentQuestion'))$('sendForm').classList.add('dragging');};
  $('sendForm').ondragleave=()=>$('sendForm').classList.remove('dragging');
  $('sendForm').ondrop=e=>{e.preventDefault();$('sendForm').classList.remove('dragging');addFiles([...e.dataTransfer.files]);};
  document.querySelectorAll('[data-close]').forEach(b=>b.onclick=()=>b.closest('dialog').close());
  $('import').onclick=()=>{$('item').value='';$('importDialog').showModal();};
  $('importForm').onsubmit=e=>{e.preventDefault();submit('import','',{item:Number($('item').value)});};
  const editor=$('editor'),checks=$('checks');
  function sizeEditor(){
    if(!editor.open)return;
    const field=$('title');
    field.style.height='auto';
    field.style.height=(field.scrollHeight+2)+'px';
    $('checkLines').style.width=checks.clientWidth+'px';
  }
  function editCounts(){
    for(const id of ['title','background','scope']){
      $(id+'Count').textContent=$(id).value.length+' / '+$(id).maxLength;
    }
    sizeEditor();
  }
  // Mirror line wrapping in an inert gutter. A wrapped criterion gets one
  // number, and the original textarea retains native multiline editing.
  function numberChecks(){
    let count=0;
    const lines=checks.value.split('\n').map(text=>{
      const line=node('div',text);
      if(text.trim())line.dataset.line=++count;
      return line;
    });
    $('checkLines').replaceChildren(...lines);
    $('checksCount').textContent=count+' / 40 项';
    checks.setCustomValidity(count>40?'验收清单最多 40 项，请按功能拆分。':'');
    $('checkLines').style.width=checks.clientWidth+'px';
    syncNumbers();
  }
  function syncNumbers(){
    $('checkLines').style.transform='translateY('+(-checks.scrollTop)+'px)';
  }
  checks.addEventListener('scroll',syncNumbers,{passive:true});
  checks.oninput=numberChecks;
  for(const id of ['title','background','scope'])$(id).oninput=editCounts;
  new ResizeObserver(sizeEditor).observe($('editBody'));
  new ResizeObserver(()=>{$('checkLines').style.width=checks.clientWidth+'px';}).observe(checks);
  $('expandEditor').onclick=()=>{
    const expanded=editor.classList.toggle('expanded');
    $('expandEditor').setAttribute('aria-pressed',String(expanded));
    $('expandEditor').querySelector('span').textContent=expanded?'还原':'全屏';
    sizeEditor();
  };
  $('edit').onclick=()=>{
    finishTyping();
    const d=draft.document;
    for(const name of ['title','background','scope'])$(name).value=d[name]||'';
    checks.value=(d.checks||[]).join('\n');
    $('editorProject').textContent=draft.project;
    const ref=$('editReference');
    ref.hidden=!draft.pending.length;ref.open=false;
    ref.querySelector('summary').textContent='对照待确认事项（'+draft.pending.length+'）';
    ref.querySelector('ol').replaceChildren(...draft.pending.map(text=>{
      const li=node('li',text);
      if(confirmed(text))li.append(node('p','已确认 · '+confirmed(text)));
      return li;
    }));
    $('resolved').checked=false;$('resolveBox').hidden=!draft.pending.length;
    editor.querySelector('.problem').textContent='';
    editor.showModal();
    $('editHeading').focus({preventScroll:true});
    for(const el of editor.querySelectorAll('textarea,#editBody'))el.scrollTop=0;
    editCounts();numberChecks();
  };
  $('editForm').onsubmit=async e=>{
    e.preventDefault();if(busy())return;
    const save=e.currentTarget.querySelector('[type=submit]');
    if(save.disabled)return;
    const doc={checks:checks.value.split('\n').filter(line=>line.trim())};
    for(const key of ['title','background','scope'])doc[key]=$(key).value;
    save.disabled=true;
    try{
      lastDoc=draft.document;
      draft=await request(api+'/'+draft.id,'PATCH',{revision:draft.revision,document:doc,resolved:$('resolved').checked});
      if($('resolved').checked){q.value='';answerDrafts.clear();focused='';}
      batchId='';remember();
      changed=true;editor.close();render();index().catch(error);toast('修改已保存');
    }catch(ex){error(ex);}finally{save.disabled=false;}
  };
  $('preview').onclick=()=>submit('review');
  $('epicForm').onsubmit=e=>{
    e.preventDefault();
    submit('review','',{epic_fields:Object.fromEntries(new FormData(e.target))});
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
    if(r.needs_epic){
      $('epicForm').reset();
      $('epicHelp').textContent='未找到“'+draft.project+'”对应的长篇故事。补充立项资料后，系统会再次查重，按需创建长篇故事和专属特性。用户情景仍需你确认后才会提交。';
      $('epicForm').elements.namedItem('项目名称').value=draft.project;
      $('epicDialog').showModal();
      return;
    }
    $('work').dataset.page='review';paperLayout();$('docHeading').textContent='用户情景';$('badge').hidden=true;
    $('reviewState').textContent='✓ 已完成需求确认';$('reviewError').textContent='';
    const el=$('inputs'),checks=$('reviewChecks'),more=node('details');
    more.append(node('summary','日期、负责人及产品信息'));el.replaceChildren();
    el.append(node('label','所属项目'),node('div',draft.project));
    const parent=r.feature, identity=r.identity;
    el.append(node('label','所属特性'),link('#'+parent.id+' '+parent.title+' ↗',parent.url),
      node('div',parent.state+' · '+parent.area,'featureMeta'));
    if(parent.epic)el.append(node('label','长篇故事'),link('#'+parent.epic.id+' '+parent.epic.title+' ↗',parent.epic.url));
    el.append(node('label','TFS 创建人'),node('div',identity.name+(identity.personal?' · 本人 PAT':' · 平台服务账号')));
    el.append(mobile?button('设置个人 PAT',()=>$('mobilePat').click(),'flat patAction'):link('设置个人 PAT ↗','/#my-tfs'));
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
    submit('create','',{review_id:r.id,confirmed:true,allow_duplicate:!!$('allowDuplicate')?.checked,
          as_new:!!$('asNew')?.checked,fields});
  };
  // Keep the administrator's own draft, pending answers and event stream separate.
  function reviewDetail(target,{conversation,document:doc,messages,pending,activity},timeLabel) {
    const kinds={ask:'梳理需求',research:'深入核实',import:'导入 TFS',review:'提交前核对',create:'创建 TFS'};
    const states={queued:'排队中',running:'处理中',failed:'未完成',completed:'已完成'};
    const summary=node('div',null,'reviewSummary');
    if(doc.title||pending.length){
      const paper=node('details');
      paper.append(node('summary',conversation.created_item?'已提交的需求':'当前需求草稿'));
      if(doc.title)paper.append(node('h3',doc.title));
      documentSections(paper,doc);
      if(pending.length){
        const list=node('ol');
        for(const question of pending)list.append(node('li',question));
        paper.append(node('h3','待确认事项'),list);
      }
      paper.open=!messages.length;
      summary.append(paper);
    }
    if(activity.length){
      const log=node('details');
      log.append(node('summary','使用记录（'+activity.length+'）'));
      for(const job of activity){
        const event=node('div',null,'reviewEvent');
        event.append(node('time',timeLabel(job.created_at)),node('span',kinds[job.kind]||job.kind),
          node('span',states[job.status]||job.status));
        log.append(event);
      }
      log.open=!messages.length;
      summary.append(log);
    }
    target.replaceChildren(summary);
    if(conversation.imported_id)target.append(node('p','导入自 TFS #'+conversation.imported_id,'qa-review-note'));
    if(!messages.length)target.append(node('p','这条需求暂无已保存的对话。','qa-review-note'));
    let turns=0;
    messages.forEach((m,i)=>{
      if(m.role==='user'){
        target.append(userMessage(m));
        return;
      }
      turns++;
      const response=node('div',null,'response'),body=node('div');
      body.append(node('strong','DevCore'),node('p',m.text));
      const next=messages[i+1];
      const question=next?.answer_to||m.question;
      if(question&&!next?.answers?.length)body.append(node('p',question,'reviewQuestion'));
      response.append(node('span',null,'orange-avatar'),body);
      target.append(response);
    });
    return turns;
  }
  if($('qa-review')){
    window.initConversationReview({
      request,button,element:(tag,cls,text)=>node(tag,text,cls),workspace:$('work'),
      subject:'需求',endpoint:api+'/review/conversations',renderDetail:reviewDetail,
      labels:{created:'已创建',draft:'草稿',locked:'待核对',pending:'待确认',queued:'排队中',running:'处理中'},
    });
    if(new URLSearchParams(location.search).get('review')==='1')$('qa-review-toggle').click();
  }
  index().then(()=>openDraft(new URL(location.href).searchParams.get('draft'),true)).catch(error);
  setInterval(()=>{if(!document.hidden&&!busy())index().catch(()=>{});},30000);
})();

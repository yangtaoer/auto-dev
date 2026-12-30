(() => {
  'use strict';

  const $ = id => document.getElementById(id);
  const shell = $('qa-shell');
  const chat = $('qa-chat');
  const thread = $('qa-thread');
  const turns = $('qa-turns');
  const question = $('qa-question');
  const reviewPanel = $('qa-review');
  const overlay = matchMedia('(max-width: 750px)');
  const appUrl = shell.dataset.baseUrl || '/project-qa';
  const apiUrl = '/api/project-qa/conversations';
  const mobileWorkspace = document.body.classList.contains('qa-mobile');
  const viewport = mobileWorkspace && window.visualViewport;
  if (viewport) {
    const fitApp = () => {
      const typing = [question, $('qa-search'), $('qa-review-search')].includes(document.activeElement);
      const keyboard = typing && window.innerHeight - viewport.height > 110 && viewport.scale === 1;
      shell.parentElement.classList.toggle('qa-keyboard', keyboard);
      if (keyboard) shell.parentElement.style.setProperty('--qa-app-height', Math.round(viewport.height) + 'px');
      else shell.parentElement.style.removeProperty('--qa-app-height');
    };
    viewport.addEventListener('resize', fitApp);
    window.addEventListener('focusin', fitApp);
    window.addEventListener('focusout', () => requestAnimationFrame(fitApp));
  }
  const storageKey = 'autodev.project-qa.' + window.__USER__.id;
  const activeStatuses = new Set(['queued', 'running', 'stopping']);
  const maxBytes = Number(shell.dataset.maxBytes);
  const maxFiles = Number(shell.dataset.maxFiles);
  const draftsInMemory = new Map();
  let view;
  let pollTimer;
  let historyTimer;
  let historyVersion = 0;
  let historyItems = [];
  let historyGroups = [];
  const closedGroups = new Set();
  const waitingForAnswer = new Map();
  const startedAt = new Intl.DateTimeFormat('zh-CN', {
    dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Shanghai',
  });
  let answerPoll;
  let noticeTimer;
  let editing;
  let previewVersion = 0;
  let previewTrigger = null;

  function element(tag, className, label) {
    const item = document.createElement(tag);
    if (className) item.className = className;
    if (label != null) item.textContent = label;
    return item;
  }

  function icon(name, local = false) {
    const namespace = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(namespace, 'svg');
    svg.setAttribute('class', 'qa-icon');
    svg.setAttribute('aria-hidden', 'true');
    const use = document.createElementNS(namespace, 'use');
    use.setAttribute('href', local ? '#qa-' + name + '-icon' : '/static/editorial-icons.svg#' + name);
    svg.append(use);
    return svg;
  }

  function button(label, callback, className = 'qa-control', symbol = null) {
    const target = element('button', className, label);
    target.type = 'button';
    if (symbol) target.prepend(icon(...symbol));
    target.addEventListener('click', callback);
    return target;
  }

  function announce(text) {
    $('qa-live').textContent = text;
  }

  function observeAnswer(conversationId, turnId, status) {
    if (!turnId) return;
    if (activeStatuses.has(status)) {
      waitingForAnswer.set(conversationId, turnId);
      if (!answerPoll) answerPoll = setTimeout(checkAnswers, 5000);
    } else if (waitingForAnswer.get(conversationId) === turnId) {
      waitingForAnswer.delete(conversationId);
      if (status !== 'completed') return;
      const notice = $('qa-completion');
      notice.hidden = false;
      notice.textContent = '回答完成';
      clearTimeout(noticeTimer);
      noticeTimer = setTimeout(() => { notice.hidden = true; notice.textContent = ''; }, 4000);
      if (document.hidden && window.Notification?.permission === 'granted') {
        try { new Notification('AutoDev', {body: '回答完成', tag: 'qa-' + turnId}); } catch (_) { /* 用站内提醒。 */ }
      }
    }
  }

  async function checkAnswers() {
    try {
      await Promise.all([...waitingForAnswer.keys()].filter(id => id !== view?.id).map(async id => {
        try {
          const {turns: messages} = await request(apiUrl + '/' + id);
          const latest = messages.at(-1);
          if (latest) observeAnswer(id, latest.id, latest.status);
        } catch (error) {
          if (error.status === 404) waitingForAnswer.delete(id);
        }
      }));
    } finally {
      answerPoll = waitingForAnswer.size ? setTimeout(checkAnswers, 5000) : null;
    }
  }

  async function request(url, method = 'GET', body) {
    const response = await fetch(url, {
      method, cache: 'no-store', credentials: 'same-origin',
      headers: body == null ? {} : {'Content-Type': 'application/json'},
      body: body == null ? undefined : JSON.stringify(body),
    });
    if (response.status === 401) {
      location.reload();
      throw new Error('登录已失效，请重新登录。');
    }
    if (response.status === 204) return {};
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const error = new Error(typeof data.detail === 'string' ? data.detail : '请求未完成，请稍后重试。');
      error.status = response.status;
      throw error;
    }
    return data;
  }

  function uuid() {
    if (crypto.randomUUID) return crypto.randomUUID();
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = bytes[6] & 15 | 64;
    bytes[8] = bytes[8] & 63 | 128;
    const hex = Array.from(bytes, n => n.toString(16).padStart(2, '0')).join('');
    return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-');
  }

  function readStorage() {
    try { return JSON.parse(localStorage.getItem(storageKey)) || {drafts: {}}; }
    catch { return {drafts: {}}; }
  }

  function saveDraft(target) {
    const saved = readStorage();
    const references = [...target.files.values()].filter(file => file.reference).map(file => file.asset);
    const hasDraft = Boolean(target.text || target.files.size || target.imagegen);
    if (hasDraft) {
      saved.drafts[target.id] = {
        text: target.text, project: target.project, imagegen: target.imagegen, references,
        sendKey: target.sendKey, saved: target.saved, updated: Date.now(),
      };
      saved.last = target.id;
    } else {
      delete saved.drafts[target.id];
      if (saved.last === target.id) delete saved.last;
    }
    saved.drafts = Object.fromEntries(Object.entries(saved.drafts).sort((a, b) => b[1].updated - a[1].updated).slice(0, 24));
    try { localStorage.setItem(storageKey, JSON.stringify(saved)); }
    catch { /* The current tab still has the draft. */ }
  }

  function address(target, push = false) {
    const url = new URL(appUrl, location.origin);
    if (target.saved) url.searchParams.set('conversation', target.id);
    else if (target.project) url.searchParams.set('project', target.project);
    const path = url.pathname + url.search;
    if (path !== location.pathname + location.search) {
      history[push ? 'pushState' : 'replaceState']({}, '', path);
    }
  }

  function setAlert(text) {
    $('qa-alert').textContent = text;
    $('qa-alert').hidden = !text;
  }

  function setHistory(open) {
    shell.dataset.history = open ? 'open' : 'closed';
    $('qa-toggle-history').setAttribute('aria-expanded', String(open));
    $('qa-toggle-history').setAttribute('aria-label', open ? '收起历史对话' : '展开历史对话');
    $('qa-scrim').hidden = !open || !overlay.matches;
    $('qa-history').inert = !open;
  }

  function activate(id, isSaved = false, project = '', push = false) {
    clearTimeout(pollTimer);
    if (!reviewPanel || reviewPanel.hidden) closePreview(false);
    setAlert('');
    const saved = readStorage().drafts[id] || {};
    const target = draftsInMemory.get(id) || {
      id, project: saved.project ?? project,
      text: saved.text || '', imagegen: Boolean(saved.imagegen), sendKey: saved.sendKey || null,
      files: new Map((saved.references || []).map(asset => [asset.id, {
        id: asset.id, filename: asset.filename, status: 'ready', reference: true, asset,
      }])),
      saved: isSaved || Boolean(saved.saved), turns: [], nodes: new Map(), reading: 0,
    };
    draftsInMemory.set(id, target);
    view = target;
    turns.replaceChildren();
    target.nodes.clear();
    thread.scrollTop = 0;
    question.value = target.text;
    address(target, push);
    renderTurns(target, true);
    renderDraft(target);
    drawHistory();
    if (overlay.matches) setHistory(false);
    if (target.saved) loadConversation(target, true);
  }

  async function ensureSaved(target) {
    if (target.saved) return;
    if (!target.creating) {
      target.creating = request(apiUrl, 'POST', {id: target.id, project_key: target.project})
        .then(() => {
          target.saved = true;
          saveDraft(target);
          if (view === target) address(target);
          loadHistory();
        }).finally(() => { target.creating = null; });
    }
    await target.creating;
  }

  async function loadHistory(append = false) {
    const version = ++historyVersion;
    const params = new URLSearchParams({search: $('qa-search').value.trim()});
    if (append) params.set('offset', String(historyItems.length));
    try {
      const data = await request(apiUrl + '?' + params);
      if (version !== historyVersion) return;
      historyItems = append ? [...new Map([...historyItems, ...data.conversations].map(item => [item.id, item])).values()]
        : data.conversations;
      historyGroups = data.groups || [];
      for (const item of historyItems) observeAnswer(item.id, item.latest_turn_id, item.latest_status);
      drawHistory(data.has_more);
    } catch (error) {
      if (version === historyVersion && !historyItems.length) drawHistory(false, error.message);
    }
  }

  let historyHasMore = false;
  function drawHistory(hasMore = historyHasMore, error = '') {
    historyHasMore = hasMore;
    const list = $('qa-history-list');
    const scroll = list.scrollTop;
    const sections = new Map();
    const focused = document.activeElement?.dataset.qaHistoryKey;
    list.replaceChildren();
    for (const group of historyGroups) {
      if ($('qa-search').value && !historyItems.some(item => item.group_id === group.id)) continue;
      const section = element('details', 'qa-history-group');
      section.open = !closedGroups.has(group.id);
      const heading = element('summary', '', group.name);
      section.append(heading);
      section.addEventListener('toggle', () => {
        if (!section.isConnected) return;
        if (section.open) closedGroups.delete(group.id);
        else closedGroups.add(group.id);
      });
      sections.set(group.id, section);
      list.append(section);
    }
    const ungrouped = historyItems.some(item => !sections.has(item.group_id));
    if (ungrouped) list.append(element('h2', 'qa-history-label', '最近对话'));
    for (const item of historyItems) {
      const entry = element('div', 'qa-history-row');
      const row = button('', () => activate(item.id, true, item.project_key, true), 'qa-history-item');
      row.append(icon('message'), element('span', '', item.title));
      const created = new Date(item.created_at || item.updated_at);
      row.title = [item.title, item.project_name, '发起于 ' + startedAt.format(created)].filter(Boolean).join('\n');
      row.dataset.qaHistoryKey = item.id;
      row.setAttribute('aria-current', String(item.id === view?.id));
      if (activeStatuses.has(item.latest_status)) {
        const dot = element('i', 'qa-active-dot');
        dot.title = '有正在处理的消息';
        row.append(dot);
      }
      const edit = button('⋯', event => openEditor(item, event.currentTarget), 'qa-history-edit');
      edit.title = '编辑会话';
      edit.dataset.qaHistoryKey = 'edit-' + item.id;
      edit.setAttribute('aria-label', '编辑会话 ' + item.title);
      entry.append(row, edit);
      (sections.get(item.group_id) || list).append(entry);
    }
    if (!historyItems.length) {
      const empty = $('qa-search').value ? '没有匹配的对话。' : '还没有历史对话。';
      list.append(element('p', 'qa-history-note', error || empty));
    }
    if (error) list.append(button('重试加载', () => loadHistory()));
    if (hasMore) list.append(button('更多对话', () => loadHistory(true)));
    list.scrollTop = scroll;
    if (focused) [...list.querySelectorAll('[data-qa-history-key]')].find(node => node.dataset.qaHistoryKey === focused)?.focus();
  }

  function openEditor(item, trigger) {
    const dialog = $('qa-organize');
    editing = {item, trigger};
    $('qa-organize-title').textContent = item ? '编辑会话' : '新建分组';
    $('qa-organize-label').textContent = item ? '会话标题' : '分组名称';
    $('qa-organize-name').value = item?.title || '';
    $('qa-organize-name').maxLength = item ? 100 : 48;
    $('qa-organize-group-field').hidden = !item;
    $('qa-organize-group').replaceChildren(new Option('未分组', ''), ...historyGroups.map(g => new Option(g.name, g.id)));
    $('qa-organize-group').value = item?.group_id || '';
    $('qa-organize-error').hidden = true;
    if (typeof dialog.showModal === 'function') dialog.showModal();
    else dialog.setAttribute('open', '');
    $('qa-organize-name').focus();
  }

  function closeEditor() {
    const dialog = $('qa-organize');
    if (typeof dialog.close === 'function') dialog.close();
    else {
      dialog.removeAttribute('open');
      restoreEditorFocus();
    }
  }

  function restoreEditorFocus() {
    editing?.trigger?.focus();
    editing = null;
  }

  function schedule(target, delay = 1800) {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(() => loadConversation(target), delay);
  }

  async function loadConversation(target, scroll = false) {
    const version = ++target.reading;
    try {
      const data = await request(apiUrl + '/' + target.id);
      if (view !== target || version !== target.reading) return;
      const oldStatus = target.turns.at(-1)?.status;
      target.turns = data.turns;
      const confirmed = target.sendKey && data.turns.find(turn => turn.id === target.sendKey);
      if (confirmed && !target.sending) {
        if (target.text.trim() === confirmed.question) {
          target.text = '';
          question.value = '';
        }
        for (const input of confirmed.inputs) target.files.delete(input.id);
        target.sendKey = null;
        target.imagegen = false;
      }
      target.project = data.conversation.project_key;
      const drafts = new Map(data.draft_assets.map(asset => [asset.id, asset]));
      for (const [id, file] of target.files) {
        if (!file.reference && file.status === 'ready' && !drafts.has(id) && !target.sending) target.files.delete(id);
      }
      for (const [id, asset] of drafts) {
        if (!target.files.has(id)) target.files.set(id, {id, filename: asset.filename, status: 'ready', asset});
      }
      if (target.unreachable) setAlert('');
      target.unreachable = false;
      renderTurns(target, scroll);
      renderDraft(target);
      saveDraft(target);
      const status = target.turns.at(-1)?.status;
      const latest = target.turns.at(-1);
      if (latest) observeAnswer(target.id, latest.id, status);
      if (status !== oldStatus && status) {
        if (activeStatuses.has(oldStatus) && status !== 'completed' && !activeStatuses.has(status)) announce('当前回复已结束。');
        loadHistory();
      }
      if (target.turns.some(turn => activeStatuses.has(turn.status))) schedule(target);
    } catch (error) {
      if (view !== target || version !== target.reading) return;
      target.unreachable = true;
      setAlert(error.status === 404 ? error.message : '对话暂时无法同步，正在重连。');
      if (error.status !== 404) schedule(target, 3500);
    }
  }

  function assetUrl(target, asset, suffix = '') {
    const url = apiUrl + '/' + target.id + '/assets/' + asset.id + suffix;
    return target.readOnly ? url + (suffix.includes('?') ? '&' : '?') + 'review=1' : url;
  }

  function saveImage(target, asset, trigger) {
    if (target !== view) return;
    if (target.files.size >= maxFiles && !target.files.has(asset.id)) {
      setAlert('请先移除一个附件，再引用这张图。');
      return;
    }
    target.files.set(asset.id, {id: asset.id, filename: asset.filename, status: 'ready', reference: true, asset});
    target.imagegen = true;
    target.sendKey = null;
    if (!overlay.matches) question.focus();
    else if (trigger) announce('已引用此图，请输入修改要求。');
    renderDraft(target);
    saveDraft(target);
  }

  function attachmentCard(target, file, editable) {
    const failed = file.status === 'failed' || file.status === 'remove-failed';
    const card = element('div', 'qa-attachment-card' + (failed ? ' is-failed' : ''));
    const asset = file.asset;
    const name = asset?.filename || file.filename;
    const fileButton = editable && file.status !== 'ready' ? element('div', 'qa-attachment-open')
      : button('', event => openAsset(target, asset, event.currentTarget), 'qa-attachment-open');
    fileButton.title = name;
    const thumbUrl = asset?.mime.startsWith('image/') ? assetUrl(target, asset) : file.thumbnail;
    if (thumbUrl) {
      const img = element('img');
      img.alt = '';
      img.src = thumbUrl;
      img.loading = 'lazy';
      fileButton.append(img);
    } else {
      fileButton.append(icon('file', true));
    }
    const labels = element('span', 'qa-attachment-text');
    labels.append(element('span', 'qa-file-name', name));
    if (editable) {
      let label = '已上传';
      if (file.reference) label = '引用图片';
      if (file.status === 'uploading') label = '上传中 ' + (file.progress || 0) + '%';
      if (file.status === 'removing') label = '正在移除';
      if (failed) label = file.error;
      labels.append(element('span', 'qa-file-state', label));
      if (file.status === 'uploading') {
        const progress = element('progress');
        progress.max = 100;
        progress.value = file.progress || 0;
        progress.setAttribute('aria-label', name + ' 上传进度');
        labels.append(progress);
      }
    }
    fileButton.append(labels);
    card.append(fileButton);
    if (editable && failed) {
      const removeFailed = file.status === 'remove-failed';
      card.append(button(removeFailed ? '重试移除' : '重试', () => {
        if (removeFailed) removeFile(target, file);
        else uploadFile(target, file);
      }));
    }
    if (editable && file.status !== 'removing') {
      const remove = button('', () => removeFile(target, file), 'qa-control qa-icon-only', ['close', true]);
      remove.setAttribute('aria-label', '移除 ' + name);
      card.append(remove);
    }
    return card;
  }

  function canSend(target) {
    return !target.sending && !target.turns.some(turn => activeStatuses.has(turn.status))
      && [...target.files.values()].every(file => file.status === 'ready')
      && Boolean(target.text.trim() || target.files.size);
  }

  function syncComposer(target) {
    $('qa-imagegen').setAttribute('aria-pressed', String(target.imagegen));
    $('qa-send').disabled = !canSend(target);
    const busy = target.turns.some(turn => activeStatuses.has(turn.status));
    question.placeholder = target.turns.length ? '继续追问，或说明想修改哪里…' : '输入问题，或描述你想生成的图…';
    $('qa-send').title = busy ? '当前回复完成后可发送' : '发送（Enter）';
  }

  function renderDraft(target) {
    if (view !== target) return;
    const row = $('qa-draft-assets');
    row.replaceChildren(...[...target.files.values()].map(item => attachmentCard(target, item, true)));
    row.hidden = !row.childElementCount;
    const failed = [...target.files.values()].some(file => file.status === 'failed' || file.status === 'remove-failed');
    $('qa-attachment-hint').textContent = failed ? '重试上传，或移除失败附件后发送。' : '';
    $('qa-attachment-hint').hidden = !failed;
    syncComposer(target);
  }

  function xhrUpload(target, file) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open('PUT', assetUrl(target, file));
      xhr.timeout = 90_000;
      xhr.upload.onprogress = event => {
        if (!event.lengthComputable || file.status !== 'uploading') return;
        const percent = Math.floor(100 * event.loaded / event.total);
        if (percent !== file.progress) {
          file.progress = percent;
          renderDraft(target);
        }
      };
      xhr.onload = () => {
        let data = {};
        try { data = JSON.parse(xhr.responseText); } catch { /* handled as an invalid response below */ }
        if (xhr.status === 201 && data.asset) resolve(data.asset);
        else reject(new Error(typeof data.detail === 'string' ? data.detail : '上传失败，请重试。'));
      };
      xhr.onerror = xhr.ontimeout = () => reject(new Error('上传连接中断，请重试。'));
      const body = new FormData();
      body.append('file', file.file);
      xhr.send(body);
    });
  }

  async function uploadFile(target, file) {
    if (file.uploading || !file.file) return;
    file.uploading = true;
    file.status = 'uploading';
    file.progress = 0;
    renderDraft(target);
    try {
      await ensureSaved(target);
      if (file.status !== 'removing') file.asset = await xhrUpload(target, file);
      if (file.status !== 'removing') {
        file.status = 'ready';
        file.file = null;
        if (file.thumbnail) URL.revokeObjectURL(file.thumbnail);
        file.thumbnail = '';
      }
    } catch (error) {
      if (file.status !== 'removing') {
        file.status = 'failed';
        file.error = error.message;
      }
    } finally {
      file.uploading = false;
      if (file.status === 'removing') await removeFile(target, file);
      renderDraft(target);
      saveDraft(target);
    }
  }

  async function removeFile(target, file) {
    file.status = 'removing';
    target.sendKey = null;
    renderDraft(target);
    if (file.uploading) return;
    try {
      if (!file.reference && target.saved) await request(assetUrl(target, file), 'DELETE');
      if (file.thumbnail) URL.revokeObjectURL(file.thumbnail);
      target.files.delete(file.id);
    } catch (error) {
      file.status = 'remove-failed';
      file.error = error.message;
    }
    saveDraft(target);
    renderDraft(target);
  }

  function addFiles(list) {
    const target = view;
    setAlert('');
    for (const blob of list) {
      if (target.files.size >= maxFiles) {
        setAlert('每条消息最多添加 ' + maxFiles + ' 个附件。');
        break;
      }
      if (!blob.size || blob.size > maxBytes) {
        setAlert(blob.name + ' 文件为空或超过 ' + maxBytes / (1024 * 1024) + ' MB。');
        continue;
      }
      const file = {id: uuid(), filename: blob.name, file: blob, status: 'uploading'};
      if (/^image\/(png|jpeg|webp)$/.test(blob.type)) file.thumbnail = URL.createObjectURL(blob);
      target.files.set(file.id, file);
      target.sendKey = null;
      uploadFile(target, file);
    }
    saveDraft(target);
    renderDraft(target);
  }

  async function send(event) {
    event.preventDefault();
    const target = view;
    if (!canSend(target)) return;
    target.sending = true;
    setAlert('');
    const files = [...target.files.values()].map(file => file.id);
    const payload = {
      id: target.sendKey || uuid(), question: target.text, project_key: target.project,
      assets: files, imagegen: target.imagegen,
    };
    target.sendKey = payload.id;
    saveDraft(target);
    renderDraft(target);
    try {
      await ensureSaved(target);
      const response = await request(apiUrl + '/' + target.id + '/turns', 'POST', payload);
      for (const id of files) target.files.delete(id);
      if (target.text === payload.question) target.text = '';
      target.sendKey = null;
      target.imagegen = false;
      target.turns = [...target.turns.filter(turn => turn.id !== response.turn.id), response.turn];
      observeAnswer(target.id, response.turn.id, response.turn.status);
      if (view === target) {
        question.value = target.text;
        renderTurns(target, true);
        loadConversation(target, true);
        question.focus();
      }
      loadHistory();
    } catch (error) {
      if (view === target) setAlert(error.message);
    } finally {
      target.sending = false;
      saveDraft(target);
      renderDraft(target);
    }
  }

  function markdown(turn) {
    const body = element('div', 'qa-answer');
    const labels = '(?:已核对|已核实|已确认|待核对|待核实|待确认|推测判断|推测)';
    const answer = turn.answer.split(/(\x60\x60\x60[\s\S]*?(?:\x60\x60\x60|$))/g).map((part, index) => index % 2 ? part : part
      .replace(new RegExp('^(?:#{1,6}[ \\t]+)?(?:\\*\\*|__)?' + labels
        + '(?:\\*\\*|__)?(?:[：:](?:\\*\\*|__)?[^\\S\\r\\n]*|[^\\S\\r\\n]+|$)', 'gm'), '')
    ).join('');
    if (window.marked && window.DOMPurify) {
      body.innerHTML = window.DOMPurify.sanitize(window.marked.parse(answer, {async: false}), {
        FORBID_TAGS: ['img', 'video', 'audio', 'svg', 'iframe', 'form', 'input', 'button', 'style'],
        FORBID_ATTR: ['style', 'srcset'],
      });
      for (const link of body.querySelectorAll('a')) {
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
      }
    } else {
      body.append(element('p', '', answer));
    }
    for (const heading of body.querySelectorAll('h1,h2,h3,h4,h5,h6')) {
      if (!/^(参考资料|参考来源|引用来源|参考链接|参考文献|资料来源|引用资料)[:：]?$/.test(heading.textContent.trim())) continue;
      let next = heading.nextElementSibling;
      while (next && !/^H[1-6]$/.test(next.tagName)) {
        const following = next.nextElementSibling;
        next.remove();
        next = following;
      }
      heading.remove();
    }
    const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    for (const text of nodes) {
      if (text.parentElement.closest('code,pre')) continue;
      text.data = text.data.replace(/\[\d{1,2}(?:[,，、]\s*\d{1,2})*\]/g, '');
    }
    return body;
  }

  function resultCard(target, asset) {
    const result = element('figure', 'qa-result');
    const preview = button('', event => openAsset(target, asset, event.currentTarget), 'qa-result-preview');
    preview.setAttribute('aria-label', '查看 ' + asset.filename + ' 大图');
    const image = element('img');
    image.alt = asset.filename;
    image.src = assetUrl(target, asset);
    image.loading = 'lazy';
    preview.append(image);
    const footer = element('figcaption', 'qa-result-foot');
    const filename = element('span', 'qa-result-name', asset.filename);
    filename.prepend(icon('image', true));
    const actions = element('div', 'qa-result-actions');
    const download = element('a', 'qa-control', '下载');
    download.href = assetUrl(target, asset, '?download=1');
    download.download = asset.filename;
    if (!target.readOnly) actions.append(button('基于此图修改', event => saveImage(target, asset, event.currentTarget)));
    actions.append(
      button('查看大图', event => openAsset(target, asset, event.currentTarget)),
      download,
    );
    footer.append(filename, actions);
    result.append(preview, footer);
    return result;
  }

  async function act(target, turn, action) {
    setAlert('');
    try {
      await request(apiUrl + '/' + target.id + '/turns/' + turn.id + '/actions', 'POST', {action, attempt: turn.attempt});
      if (view === target) await loadConversation(target);
    } catch (error) {
      if (view === target) setAlert(error.message);
    }
  }

  function makeTurn(target, turn) {
    const group = element('article', 'qa-turn');
    const user = element('div', 'qa-user-message');
    if (target.readOnly) {
      const meta = element('div', 'qa-review-question-meta');
      meta.append(element('strong', '', '提问'));
      const date = new Date(turn.created_at);
      if (Number.isFinite(date.getTime())) {
        const time = element('time', '', startedAt.format(date));
        time.dateTime = turn.created_at;
        meta.append(time);
      }
      user.append(meta);
    }
    if (turn.inputs.length) {
      const attachments = element('div', 'qa-attachment-row');
      attachments.append(...turn.inputs.map(asset => attachmentCard(target, {asset}, false)));
      user.append(attachments);
    }
    if (turn.question) user.append(element('p', '', turn.question));
    const assistant = element('div', 'qa-response');
    const orb = element('span', 'qa-orb orange-avatar');
    orb.setAttribute('aria-hidden', 'true');
    const content = element('div', 'qa-response-content');
    const header = element('div', 'qa-response-head');
    header.append(element('strong', '', 'DevCore'));
    const busy = activeStatuses.has(turn.status);
    const isImage = turn.mode === 'image';
    const progress = turn.progress || (turn.status === 'queued' ? '等待执行器接收' : '正在处理');
    if (busy || isImage || turn.status !== 'completed') {
      const label = busy ? progress : {completed: '已生成', failed: '未完成', stopped: '已停止'}[turn.status];
      const status = element('span', 'qa-status' + (isImage ? ' is-image' : '') + (busy ? ' is-running' : '')
        + (turn.status === 'failed' ? ' is-failed' : ''), (isImage ? '图像生成 · ' : '') + label);
      header.append(status);
    }
    if (!target.readOnly && busy && turn.status !== 'stopping') {
      const stop = button(turn.status === 'queued' ? '取消' : '停止', () => act(target, turn, 'stop'),
        'qa-control', ['stop', true]);
      header.append(stop);
    }
    content.append(header);
    if (turn.answer) content.append(markdown(turn));
    if (!target.readOnly && !busy && turn.answer) window.autoDevVoice?.addReader?.(header, turn.answer);
    content.append(...turn.assets.map(asset => resultCard(target, asset)));
    if (turn.status === 'failed' || turn.status === 'stopped') {
      const recovery = element('div', 'qa-recovery');
      recovery.append(element('span', '', turn.error_message || '本轮已停止。'));
      if (!target.readOnly) recovery.append(button(isImage ? '重试生成' : '重试回答', () => act(target, turn, 'retry')));
      content.append(recovery);
    }
    assistant.append(orb, content);
    group.append(user, assistant);
    return group;
  }

  function renderTurns(target, scroll = false) {
    $('qa-welcome').hidden = target.turns.length > 0;
    chat.classList.toggle('is-empty', !target.turns.length);
    const atBottom = thread.scrollHeight - thread.scrollTop - thread.clientHeight < 105;
    for (const turn of target.turns) {
      const {updated_at, ...display} = turn;
      const signature = JSON.stringify(display);
      const previous = target.nodes.get(turn.id);
      if (previous?.signature === signature) continue;
      const card = makeTurn(target, turn);
      if (previous) previous.card.replaceWith(card);
      else turns.append(card);
      if (previous && activeStatuses.has(previous.status) && turn.status === 'completed') {
        window.AutoDevMotion?.reveal(card.querySelector('.qa-response'));
      } else if (!previous && activeStatuses.has(turn.status)) {
        window.AutoDevMotion?.reveal(card.querySelector('.qa-user-message'));
      }
      target.nodes.set(turn.id, {card, signature, status: turn.status});
    }
    if (scroll || atBottom) thread.scrollTop = thread.scrollHeight;
    syncComposer(target);
  }

  function showPreview(title, trigger) {
    if ($('qa-preview').hidden) previewTrigger = trigger;
    const version = ++previewVersion;
    $('qa-preview-title').textContent = title;
    $('qa-preview').hidden = false;
    shell.dataset.preview = 'open';
    $('qa-zoom').hidden = true;
    $('qa-download').hidden = true;
    $('qa-preview-body').replaceChildren();
    $('qa-preview-body').scrollTop = 0;
    updatePreviewInert();
    $('qa-close-preview').focus();
    return version;
  }

  function closePreview(restore = true) {
    previewVersion += 1;
    $('qa-preview').hidden = true;
    shell.dataset.preview = 'closed';
    updatePreviewInert();
    const fallback = reviewPanel && !reviewPanel.hidden ? $('qa-review-thread') : question;
    if (restore) (previewTrigger?.isConnected ? previewTrigger : fallback).focus();
    previewTrigger = null;
  }

  function updatePreviewInert() {
    const blocked = overlay.matches && !$('qa-preview').hidden;
    chat.inert = blocked;
    if (reviewPanel) reviewPanel.inert = blocked;
  }

  async function openAsset(target, asset, trigger) {
    const version = showPreview(asset.filename, trigger);
    const download = $('qa-download');
    download.href = assetUrl(target, asset, '?download=1');
    download.download = asset.filename;
    download.hidden = false;
    const body = $('qa-preview-body');
    if (asset.mime.startsWith('image/')) {
      const stage = element('div', 'qa-preview-stage is-fit');
      const image = element('img');
      image.alt = asset.filename;
      image.addEventListener('error', () => {
        if (version !== previewVersion) return;
        $('qa-zoom').hidden = true;
        body.replaceChildren(element('p', 'qa-history-note', '图片暂时无法预览，可尝试下载原图。'));
      });
      image.src = assetUrl(target, asset);
      stage.append(image);
      body.append(stage);
      $('qa-zoom').value = 'fit';
      $('qa-zoom').hidden = false;
      return;
    }
    body.append(element('p', 'qa-history-note', '正在读取预览…'));
    try {
      const data = await request(assetUrl(target, asset, '/preview'));
      if (version !== previewVersion) return;
      body.replaceChildren();
      if (data.note || !data.text) body.append(element('p', 'qa-history-note', data.note || '可下载原文件查看。'));
      if (data.text) body.append(element('pre', 'qa-preview-text', data.text));
    } catch (error) {
      if (version === previewVersion) body.replaceChildren(element('p', 'qa-history-note', error.message));
    }
  }

  function updateAccent(event) {
    const theme = event?.detail?.theme || window.__THEME__;
    const color = theme?.tokens?.['skin-accent'] || '';
    if (!/^#[0-9a-f]{6}$/i.test(color)) return;
    const lightness = [1, 3, 5].map(start => parseInt(color.slice(start, start + 2), 16) / 255)
      .map(value => value <= .04045 ? value / 12.92 : ((value + .055) / 1.055) ** 2.4);
    const luminance = .2126 * lightness[0] + .7152 * lightness[1] + .0722 * lightness[2];
    document.body.style.setProperty('--qa-accent-ink', luminance > .179 ? '#160e0b' : '#ffffff');
  }

  function toggleAttachments(open) {
    $('qa-attachment-menu').hidden = !open;
    $('qa-attach').setAttribute('aria-expanded', String(open));
    if (open) $('qa-pick-image').focus();
  }

  $('qa-search').addEventListener('input', () => {
    clearTimeout(historyTimer);
    historyTimer = setTimeout(() => loadHistory(), 220);
  });
  $('qa-toggle-history').addEventListener('click', () => setHistory(shell.dataset.history !== 'open'));
  $('qa-scrim').addEventListener('click', () => setHistory(false));
  $('qa-new').addEventListener('click', () => {
    activate(uuid(), false, '', true);
    question.focus();
  });
  $('qa-new-group').addEventListener('click', event => openEditor(null, event.currentTarget));
  $('qa-organize-cancel').addEventListener('click', closeEditor);
  $('qa-organize').addEventListener('close', restoreEditorFocus);
  $('qa-organize-form').addEventListener('submit', async event => {
    event.preventDefault();
    const name = $('qa-organize-name').value.trim();
    const action = editing;
    const submit = $('qa-organize-save');
    const error = $('qa-organize-error');
    if (!action || !name || submit.disabled) return;
    submit.disabled = true;
    error.hidden = true;
    try {
      if (action.item) {
        await request(apiUrl + '/' + action.item.id, 'PATCH', {
          title: name, group_id: $('qa-organize-group').value || null,
        });
      } else {
        await request('/api/project-qa/groups', 'POST', {name});
      }
      if (editing === action) closeEditor();
      await loadHistory();
    } catch (failure) {
      if (editing === action) {
        error.textContent = failure.message;
        error.hidden = false;
      }
    } finally {
      submit.disabled = false;
    }
  });
  overlay.addEventListener('change', event => {
    if (event.matches) setHistory(false);
    updatePreviewInert();
  });
  $('qa-form').addEventListener('submit', send);
  question.addEventListener('input', () => {
    view.text = question.value;
    view.sendKey = null;
    saveDraft(view);
    syncComposer(view);
  });
  question.addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229 && !overlay.matches) {
      event.preventDefault();
      if (canSend(view)) $('qa-form').requestSubmit();
    }
  });
  $('qa-imagegen').addEventListener('click', () => {
    view.imagegen = !view.imagegen;
    view.sendKey = null;
    saveDraft(view);
    syncComposer(view);
  });
  $('qa-attach').addEventListener('click', () => toggleAttachments($('qa-attachment-menu').hidden));
  for (const [pick, input] of [['qa-pick-image', 'qa-image-input'], ['qa-pick-file', 'qa-file-input']]) {
    $(pick).addEventListener('click', () => {
      toggleAttachments(false);
      $(input).click();
    });
    $(input).addEventListener('change', () => {
      addFiles(Array.from($(input).files));
      $(input).value = '';
    });
  }
  const form = $('qa-form');
  form.addEventListener('dragover', event => {
    if (!event.dataTransfer.types.includes('Files')) return;
    event.preventDefault();
    form.classList.add('is-dragging');
  });
  form.addEventListener('dragleave', event => {
    if (!form.contains(event.relatedTarget)) form.classList.remove('is-dragging');
  });
  form.addEventListener('drop', event => {
    if (!event.dataTransfer.files.length) return;
    event.preventDefault();
    form.classList.remove('is-dragging');
    addFiles(Array.from(event.dataTransfer.files));
  });
  question.addEventListener('paste', event => {
    const pasted = Array.from(event.clipboardData.files);
    if (pasted.length) {
      event.preventDefault();
      addFiles(pasted);
    }
  });
  $('qa-close-preview').addEventListener('click', () => closePreview());
  $('qa-zoom').addEventListener('change', () => {
    const stage = $('qa-preview-body').querySelector('.qa-preview-stage');
    const image = stage?.querySelector('img');
    if (!image) return;
    const level = $('qa-zoom').value;
    stage.classList.toggle('is-fit', level === 'fit');
    image.style.width = level === 'fit' ? '' : image.naturalWidth * Number(level) + 'px';
  });
  document.addEventListener('click', event => {
    if (!$('qa-attachment-menu').hidden && !event.target.closest('.qa-attach-actions')) toggleAttachments(false);
  });
  document.addEventListener('keydown', event => {
    if (event.key !== 'Escape' || document.querySelector('dialog[open]')) return;
    if (!$('qa-attachment-menu').hidden) {
      toggleAttachments(false);
      $('qa-attach').focus();
    } else if (!$('qa-preview').hidden) closePreview();
    else if (overlay.matches && shell.dataset.history === 'open') setHistory(false);
  });
  document.addEventListener('autodev:appearance', updateAccent);
  window.addEventListener('pagehide', () => { if (view) saveDraft(view); });
  if (mobileWorkspace) {
    window.addEventListener('pageshow', event => {
      if (event.persisted) void request('/api/mobile/session').catch(() => {});
    });
  }

  function openFromUrl() {
    const params = new URLSearchParams(location.search);
    const conversation = params.get('conversation');
    const project = params.get('project') || '';
    activate(conversation || uuid(), Boolean(conversation), project);
  }

  window.addEventListener('popstate', () => openFromUrl());
  setHistory(false);
  updateAccent();
  if (reviewPanel) window.initConversationReview({
    request, closePreview, element, button, workspace: $('qa-chat'),
    subject: '问答', endpoint: '/api/project-qa/review/conversations',
    renderDetail(transcript, {conversation, turns}) {
      const target = {id: conversation.id, readOnly: true};
      transcript.replaceChildren(...turns.map(turn => makeTurn(target, turn)));
      return turns.length;
    },
  });
  const initial = new URLSearchParams(location.search);
  if (mobileWorkspace && reviewPanel && initial.get('review') === '1') $('qa-review-toggle').click();
  openFromUrl();
  const initialView = view;
  void loadHistory().then(() => {
    if (initial.has('conversation') || initial.has('project') || view !== initialView ||
        view.saved || view.text || view.imagegen || view.files.size) return;
    const recent = historyItems[0];
    if (recent) activate(recent.id, true, recent.project_key);
    else if (readStorage().last) activate(readStorage().last);
  });
})();

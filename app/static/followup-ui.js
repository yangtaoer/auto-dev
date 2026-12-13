/* A task owns the chat and its draft. Desktop and mobile share the same controls. */
window.RequestFollowups = (() => {
  'use strict';
  const sessions = new Map();
  const dateFormat = new Intl.DateTimeFormat('zh-CN', {
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
    hourCycle: 'h23', timeZone: 'Asia/Shanghai',
  });
  const prompts = [
    ['实现逻辑', '这次交付的主要实现逻辑是什么？'],
    ['影响范围', '这次改动影响了哪些页面或接口？'],
    ['怎么验收', '这次交付可以按哪些步骤验收？'],
  ];
  const labels = {queued: '已排队', running: '正在回答', completed: '已回答', failed: '回答失败'};
  const busy = session => session.items.some(item => item.status === 'queued' || item.status === 'running');
  let active = null;
  let timer = null;

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  }

  function button(text, className, action) {
    const control = element('button', className, text);
    control.type = 'button';
    control.onclick = action;
    return control;
  }

  function markdown(target, text) {
    if (!window.marked || !window.DOMPurify) {
      target.textContent = text;
      return;
    }
    target.innerHTML = window.DOMPurify.sanitize(window.marked.parse(String(text || ''), {gfm: true}), {
      USE_PROFILES: {html: true},
      FORBID_TAGS: ['style', 'form', 'input', 'button', 'iframe', 'video', 'audio', 'img'],
      FORBID_ATTR: ['style', 'id', 'name'],
    });
    target.querySelectorAll('a').forEach(link => {
      const raw = link.getAttribute('href') || '';
      if (!/^(https?:\/\/|mailto:|#|\/(?!\/))/i.test(raw)) link.removeAttribute('href');
      else { link.target = '_blank'; link.rel = 'noopener noreferrer'; }
    });
    target.querySelectorAll('table, pre').forEach(content => {
      const isTable = content.tagName === 'TABLE';
      const region = isTable ? element('div', 'followup-table-scroll') : content;
      region.tabIndex = 0;
      region.setAttribute('role', 'region');
      region.setAttribute('aria-label', isTable ? '表格，可横向滚动' : '代码，可横向滚动');
      if (isTable) { content.replaceWith(region); region.append(content); }
    });
  }

  function elapsed(item) {
    const start = Date.parse(item.started_at);
    const seconds = item.status === 'running' && Number.isFinite(start)
      ? Math.max(0, Math.floor((Date.now() - start) / 1000))
      : Math.max(0, Math.floor(item.elapsed_seconds || 0));
    return seconds >= 60 ? Math.floor(seconds / 60) + ' 分 ' + seconds % 60 + ' 秒' : seconds + ' 秒';
  }

  function replyState(item) {
    return (labels[item.status] || '') + (item.started_at ? ' · ' + elapsed(item) : '');
  }

  function syncComposer(view) {
    const {input, submit, status, session} = view;
    const inProgress = busy(session);
    submit.disabled = !session.loaded || !session.canSubmit || inProgress || session.sending || !session.draft.trim();
    submit.textContent = session.sending ? '发送中…' : '发送';
    input.disabled = session.loaded && !session.canSubmit;
    const message = session.sendError || session.readError ||
      (session.loaded && !session.canSubmit ? '此任务当前不可追问。' :
        session.notice || (inProgress ? '当前问题回答后可继续发送，输入会保留。' : ''));
    if (status.textContent !== message) status.textContent = message;
    status.dataset.error = String(Boolean(session.sendError || session.readError));
    status.hidden = !message;
  }

  function resizeInput(input) {
    input.style.height = 'auto';
    input.style.height = input.scrollHeight + 2 + 'px';
  }

  function setDraft(view, value, focus = false) {
    view.session.draft = value.slice(0, 6000);
    if (view.input.value !== view.session.draft) view.input.value = view.session.draft;
    view.session.sendError = '';
    view.session.notice = '';
    resizeInput(view.input);
    syncComposer(view);
    if (focus) {
      view.input.focus({preventScroll: true});
      view.input.setSelectionRange(view.input.value.length, view.input.value.length);
    }
  }

  function createTurn(view, item) {
    const turn = element('article', 'followup-turn');
    turn.dataset.followupId = item.id;
    const question = element('div', 'followup-question');
    const questionMeta = element('div', 'followup-meta');
    const actor = item.actor_id != null && item.actor_id === view.actorId ? '我' : (item.actor_name || '提问');
    questionMeta.append(element('b', '', actor));
    const when = Date.parse(item.created_at);
    if (Number.isFinite(when)) {
      const timestamp = element('time', '', dateFormat.format(when));
      timestamp.dateTime = item.created_at;
      questionMeta.append(timestamp);
    }
    question.append(questionMeta, element('p', '', item.question));

    const answer = element('div', 'followup-answer');
    answer.dataset.state = item.status;
    const mark = element('img', 'followup-mark');
    mark.src = '/static/brand/autodev-mark-64.png';
    mark.alt = '';
    const content = element('div', 'followup-answer-content');
    const meta = element('div', 'followup-meta followup-reply-meta');
    const time = element('span', 'followup-state', replyState(item));
    meta.append(element('b', '', 'AutoDev'), time);
    const body = element('div', 'followup-markdown');
    content.append(meta, body);
    if (item.status === 'completed') {
      markdown(body, item.answer);
      if (window.navigator?.clipboard?.writeText) {
        const copy = button('复制回答', 'followup-action', async () => {
          try {
            await window.navigator.clipboard.writeText(item.answer || '');
            view.session.notice = '回答已复制';
          } catch {
            view.session.notice = '复制未完成，可选中回答文字后复制。';
          }
          if (active === view) syncComposer(view);
        });
        meta.append(copy);
      }
    } else {
      body.classList.add('followup-feedback');
      if (item.status === 'failed') {
        body.textContent = item.error_message || '这次回答未完成，可以重新提问。';
        content.append(button('重新提问', 'followup-action', () => {
          const draft = view.session.draft.trim();
          setDraft(view, draft && draft !== item.question ? draft + '\n\n' + item.question : item.question, true);
        }));
      } else {
        body.textContent = item.status === 'queued' && !view.session.online
          ? '执行器暂时离线，已保存问题，上线后会自动回答。'
          : item.progress || (item.status === 'queued' ? '等待执行器处理。' : '正在查阅这次交付的记录。');
      }
    }
    answer.append(mark, content);
    turn.append(question, answer);
    return {turn, time, item};
  }

  function showEmpty(view, kind) {
    if (view.empty === kind) return;
    view.empty = kind;
    view.turns.clear();
    const state = element('div', 'followup-empty');
    const messages = {
      loading: '正在加载追问记录…',
      error: '暂时无法读取追问记录',
      unavailable: '此任务当前不可追问',
      ready: '想了解这次交付？',
    };
    state.append(element('p', '', messages[kind]));
    if (kind === 'error') state.append(button('重新加载', 'followup-action', () => refresh(view)));
    if (kind === 'ready') {
      const suggestions = element('div', 'followup-prompts');
      for (const [label, prompt] of prompts) {
        suggestions.append(button(label, 'followup-prompt', () => {
          const draft = view.session.draft.trim();
          setDraft(view, draft ? draft + '\n\n' + prompt : prompt, true);
        }));
      }
      state.append(suggestions);
    }
    view.log.replaceChildren(state);
  }

  function rememberScroll(view) {
    const {log, session, jump} = view;
    if (!log.clientHeight || !session.items.length) {
      jump.hidden = true;
      return;
    }
    session.scroll = log.scrollTop;
    session.latest = log.scrollHeight - log.clientHeight - log.scrollTop < 56;
    session.hasPosition = true;
    jump.hidden = session.latest;
  }

  function revealLatestTurn(view) {
    const {log, session, turns} = view;
    const newest = turns.get(session.items.at(-1).id).turn;
    if (newest.offsetHeight > log.clientHeight) {
      const padding = parseFloat(getComputedStyle(log).paddingTop) || 0;
      log.scrollTop += newest.getBoundingClientRect().top - log.getBoundingClientRect().top - padding;
    } else {
      log.scrollTop = log.scrollHeight;
    }
  }

  function syncLog(view) {
    const {session, log, turns} = view;
    if (!session.items.length) {
      showEmpty(view, session.readError ? 'error' : !session.loaded ? 'loading' : session.canSubmit ? 'ready' : 'unavailable');
      view.jump.hidden = true;
      return;
    }
    if (view.empty) { view.empty = ''; log.replaceChildren(); }
    const entries = new Set(session.items.map(item => item.id));
    for (const [id, entry] of turns) {
      if (!entries.has(id)) { entry.turn.remove(); turns.delete(id); }
    }
    session.items.forEach((item, index) => {
      let entry = turns.get(item.id);
      const key = JSON.stringify([item.status, item.actor_name, item.question, item.answer, item.progress,
        item.error_message, item.started_at, item.completed_at, item.status === 'queued' && session.online]);
      if (entry?.key !== key) {
        const answered = entry && ['running', 'queued'].includes(entry.item.status) && item.status === 'completed';
        entry?.turn.remove();
        entry = {...createTurn(view, item), key};
        turns.set(item.id, entry);
        if (answered) window.AutoDevMotion?.reveal(entry.turn.querySelector('.followup-answer'));
      } else {
        entry.item = item;
      }
      const next = log.children[index] || null;
      if (next !== entry.turn) log.insertBefore(entry.turn, next);
    });
    if (!session.hasPosition || view.revealReply) revealLatestTurn(view);
    else if (session.latest) log.scrollTop = log.scrollHeight;
    else if (!view.restoredScroll) log.scrollTop = session.scroll;
    view.revealReply = false;
    view.restoredScroll = true;
    rememberScroll(view);
  }

  function render(view) {
    if (active !== view || !view.root.isConnected) return;
    syncComposer(view);
    syncLog(view);
  }

  async function refresh(view) {
    const {session} = view;
    if (view.loading || session.sending) return;
    const revision = session.revision;
    view.loading = true;
    try {
      const data = await api('/api/requests/' + encodeURIComponent(session.id) + '/followups');
      if (active !== view || revision !== session.revision) return;
      const wasBusy = busy(session);
      session.items = data.items || [];
      session.online = data.runner_online !== false;
      session.canSubmit = data.can_submit !== false;
      session.loaded = true;
      session.readError = '';
      if (wasBusy && session.items.at(-1)?.status === 'completed') {
        session.notice = '回答已完成';
        view.revealReply = session.latest;
      }
      render(view);
    } catch (error) {
      if (active !== view || revision !== session.revision || view.onSessionError?.(error)) return;
      session.readError = error.status === 403 || error.status === 404 ? error.message : '暂时无法同步，正在重试。';
      if (error.status === 403 || error.status === 404) {
        session.canSubmit = false;
        session.loaded = true;
      }
      render(view);
    } finally {
      view.loading = false;
    }
  }

  function submissionKey() {
    return window.crypto.randomUUID?.() || Array.from(window.crypto.getRandomValues(new Uint8Array(16)),
      value => value.toString(16).padStart(2, '0')).join('');
  }

  async function send(view, event) {
    event.preventDefault();
    const {session} = view;
    const draft = session.draft;
    const question = draft.trim();
    if (!question || !session.canSubmit || !session.loaded || session.sending || busy(session)) return;
    if (session.attempt?.question !== question) session.attempt = {question, key: submissionKey()};
    session.revision++;
    session.sending = true;
    session.sendError = '';
    session.notice = '';
    syncComposer(view);
    try {
      const {item} = await api('/api/requests/' + encodeURIComponent(session.id) + '/followups', {
        method: 'POST', body: JSON.stringify({question, idempotency_key: session.attempt.key}),
      });
      if (!session.items.some(previous => previous.id === item.id)) session.items.push(item);
      session.latest = true;
      if (session.draft === draft) {
        session.draft = '';
        if (active?.session === session) setDraft(active, '');
      }
      session.attempt = null;
    } catch (error) {
      if (active?.session === session && active.onSessionError?.(error)) return;
      session.sendError = error.message || '发送失败，已保留这条问题。';
    } finally {
      session.sending = false;
      if (active?.session === session) {
        render(active);
        void refresh(active);
      }
    }
  }

  function stop({clear = false} = {}) {
    clearInterval(timer);
    timer = null;
    if (active) {
      rememberScroll(active);
      active.observer?.disconnect();
    }
    active = null;
    if (clear) sessions.clear();
  }

  function mount(detail, options = {}) {
    const root = document.getElementById('task-followup-mount');
    if (!root) return;
    if (active?.root === root && active.session.id === detail.id) return;
    stop();
    let session = sessions.get(detail.id);
    if (!session) {
      session = {id: detail.id, items: [], draft: '', online: true, loaded: false, canSubmit: true,
        latest: true, scroll: 0, revision: 0, sending: false, notice: '', readError: '', sendError: ''};
      sessions.set(session.id, session);
    }
    for (const [id, previous] of sessions) {
      if (previous === session || previous.sending) continue;
      previous.items = [];
      previous.loaded = false;
      if (sessions.size > 20) sessions.delete(id);
    }
    root.dataset.requestId = detail.id;
    root.innerHTML = `<section class="followup-workspace" aria-labelledby="followup-title">
      <header class="followup-heading">
        <h2 id="followup-title" tabindex="-1"><svg aria-hidden="true"><use href="/static/editorial-icons.svg#message"></use></svg>需求追问</h2>
        <button type="button" class="followup-action followup-overview" hidden>交付摘要</button>
      </header>
      <div class="followup-log-wrap">
        <div class="followup-messages" tabindex="0" role="region" aria-label="追问记录"></div>
        <button type="button" class="followup-jump" hidden>回到最新 <span aria-hidden="true">↓</span></button>
      </div>
      <form class="followup-composer">
        <label class="followup-sr-only" for="followup-question">追问内容</label>
        <div class="followup-input-row">
          <textarea id="followup-question" rows="1" maxlength="6000" placeholder="对这次交付还有什么问题？" aria-describedby="followup-status" required></textarea>
          <button type="submit" class="followup-send" disabled>发送</button>
        </div>
        <div class="followup-composer-bottom">
          <span id="followup-status" class="followup-status" role="status" hidden></span>
          <span class="followup-shortcut">Ctrl / ⌘ + Enter 发送</span>
        </div>
      </form>
    </section>`;
    const view = {root, session, actorId: options.actorId, onSessionError: options.onSessionError, turns: new Map(),
      log: root.querySelector('.followup-messages'), jump: root.querySelector('.followup-jump'),
      input: root.querySelector('textarea'), status: root.querySelector('.followup-status'),
      submit: root.querySelector('[type=submit]'), loading: false};
    active = view;
    const overview = root.querySelector('.followup-overview');
    overview.hidden = !options.onOverview;
    overview.onclick = options.onOverview;
    const form = root.querySelector('form');
    form.onsubmit = event => send(view, event);
    view.input.value = session.draft;
    view.input.oninput = () => setDraft(view, view.input.value);
    view.input.onkeydown = event => {
      if (!event.isComposing && event.keyCode !== 229 && (event.ctrlKey || event.metaKey) && event.key === 'Enter') {
        event.preventDefault();
        if (!view.submit.disabled) form.requestSubmit();
      }
    };
    view.log.onscroll = () => rememberScroll(view);
    view.jump.onclick = () => {
      view.log.focus({preventScroll: true});
      view.log.scrollTop = view.log.scrollHeight;
      rememberScroll(view);
    };
    render(view);
    requestAnimationFrame(() => { if (active === view) resizeInput(view.input); });
    if (window.ResizeObserver) {
      view.observer = new window.ResizeObserver(() => {
        if (active !== view || !view.log.clientHeight) return;
        if (session.latest) view.log.scrollTop = view.log.scrollHeight;
        rememberScroll(view);
      });
      view.observer.observe(view.log);
    }
    void refresh(view);
    timer = setInterval(() => {
      if (!view.root.isConnected) {
        if (active === view) stop();
        return;
      }
      if (document.hidden || view.root.closest('[hidden]')) return;
      void refresh(view);
      for (const entry of view.turns.values()) {
        if (entry.item.status === 'running') entry.time.textContent = replyState(entry.item);
      }
    }, 3000);
  }

  return {mount, stop, markdown};
})();

(() => {
  'use strict';

  window.initConversationReview = ({
    request, element, button, workspace, endpoint, subject, renderDetail,
    closePreview = () => {}, labels = {},
  }) => {
    const $ = id => document.getElementById(id);
    const panel = $('qa-review');
    const toggle = $('qa-review-toggle');
    const search = $('qa-review-search');
    const user = $('qa-review-user');
    const list = $('qa-review-list');
    const more = $('qa-review-more');
    const context = $('qa-review-context');
    const title = $('qa-review-conversation-title');
    const reader = $('qa-review-thread');
    const transcript = $('qa-review-turns');
    const compact = matchMedia('(max-width: 820px)');
    const date = new Intl.DateTimeFormat('zh-CN', {
      month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
      hourCycle: 'h23', timeZone: 'Asia/Shanghai',
    });
    const statusLabel = {
      completed: '已回答', queued: '等待回答', running: '回答中', stopping: '正在停止',
      stopped: '已停止', failed: '未完成', ...labels,
    };
    let items = [];
    let offset = 0;
    let selected;
    let listRequest = 0;
    let detailRequest = 0;
    let debounce;

    const initial = name => Array.from(name.trim())[0] || '问';
    function timeLabel(value) {
      const parsed = new Date(value);
      return value && Number.isFinite(parsed.getTime()) ? date.format(parsed) : '';
    }
    const rowFor = id => list.querySelector(`[data-review-id="${CSS.escape(id)}"]`);

    function note(id, message) {
      const node = $(id);
      node.hidden = !message;
      node.textContent = message;
    }

    function highlight() {
      for (const row of list.querySelectorAll('[data-review-id]')) {
        row.setAttribute('aria-current', String(row.dataset.reviewId === selected?.id));
      }
    }

    function clearReader() {
      detailRequest += 1;
      selected = null;
      closePreview(false);
      panel.dataset.panel = 'list';
      context.hidden = true;
      transcript.replaceChildren();
      note('qa-review-thread-status', `选择一条会话查看${subject}详情。`);
      highlight();
    }

    function describe(item, turnCount) {
      title.textContent = item.title;
      $('qa-review-avatar').textContent = initial(item.owner_name);
      const started = timeLabel(item.created_at);
      $('qa-review-conversation-meta').textContent = [
        `${item.owner_name} @${item.owner_username}`, item.project_name,
        started && `发起 ${started}`, turnCount ? `${turnCount} 轮对话` : '',
        item.created_item ? `TFS #${item.created_item}` : '',
      ].filter(Boolean).join(' · ');
    }

    async function openConversation(item, focus = false) {
      const version = ++detailRequest;
      selected = item;
      closePreview(false);
      context.hidden = false;
      panel.dataset.panel = 'detail';
      describe(item);
      highlight();
      transcript.replaceChildren();
      note('qa-review-thread-status', `正在读取${subject}…`);
      reader.scrollTop = 0;
      if (focus && compact.matches) title.focus({preventScroll: true});
      try {
        const data = await request(endpoint + '/' + item.id);
        if (panel.hidden || version !== detailRequest) return;
        const count = renderDetail(transcript, data, timeLabel);
        describe(data.conversation, count);
        note('qa-review-thread-status', transcript.childElementCount ? '' : `还没有可审阅的${subject}。`);
      } catch (error) {
        if (version === detailRequest) note('qa-review-thread-status', error.message);
      }
    }

    function conversationRow(item) {
      const line = element('li');
      const row = button('', () => openConversation(item, true), 'qa-review-item');
      row.dataset.reviewId = item.id;
      const avatar = element('span', 'qa-review-avatar', initial(item.owner_name));
      avatar.setAttribute('aria-hidden', 'true');
      const text = element('span', 'qa-review-item-text');
      const byline = element('span', 'qa-review-byline');
      const updated = element('time', '', timeLabel(item.updated_at));
      updated.dateTime = item.updated_at;
      byline.append(element('span', 'qa-review-owner', `${item.owner_name} @${item.owner_username}`), updated);
      text.append(byline, element('strong', 'qa-review-item-title', item.title));
      if (item.preview && item.preview.trim() !== item.title.trim()) {
        text.append(element('span', 'qa-review-excerpt', item.preview));
      }
      const facts = element('span', 'qa-review-item-facts');
      const state = element('span', 'qa-review-item-status', statusLabel[item.latest_status] || '');
      state.dataset.status = item.latest_status;
      facts.append(state);
      if (item.created_item) facts.append(element('span', '', '#' + item.created_item));
      if (item.project_name) facts.append(element('span', 'qa-review-project', item.project_name));
      text.append(facts);
      row.append(avatar, text);
      line.append(row);
      return line;
    }

    async function loadList(append = false) {
      const version = ++listRequest;
      const params = new URLSearchParams({search: search.value.trim(), offset: String(append ? offset : 0)});
      if (user.value) params.set('owner_id', user.value);
      more.disabled = true;
      note('qa-review-list-status', append ? '' : '正在读取会话…');
      try {
        const data = await request(endpoint + '?' + params);
        if (panel.hidden || version !== listRequest) return;
        if (!append) {
          const selectedUser = user.value;
          const options = data.owners.map(owner => new Option(
            `${owner.display_name} @${owner.username}（${owner.conversation_count}）`, String(owner.id),
          ));
          user.replaceChildren(new Option('全部用户', ''), ...options);
          user.value = options.some(option => option.value === selectedUser) ? selectedUser : '';
          items = data.conversations;
          list.replaceChildren(...items.map(conversationRow));
          $('qa-review-list-scroll').scrollTop = 0;
          const current = items.find(item => item.id === selected?.id);
          if (!compact.matches && items.length) void openConversation(current || items[0]);
          else if (current && panel.dataset.panel === 'detail') void openConversation(current);
          else if (!current) clearReader();
        } else {
          const existing = new Set(items.map(item => item.id));
          const next = data.conversations.filter(item => !existing.has(item.id));
          items.push(...next);
          list.append(...next.map(conversationRow));
          if (next.length) rowFor(next[0].id)?.focus({preventScroll: true});
        }
        offset = (append ? offset : 0) + data.conversations.length;
        more.hidden = !data.has_more;
        highlight();
        note('qa-review-list-status', items.length ? ''
          : (data.owners.length ? '没有匹配的会话。' : `暂无其他用户的${subject}记录。`));
      } catch (error) {
        if (version === listRequest) note('qa-review-list-status', error.message);
      } finally {
        if (version === listRequest) more.disabled = false;
      }
    }

    function refilter() {
      listRequest += 1;
      clearTimeout(debounce);
      clearReader();
      items = [];
      list.replaceChildren();
      more.hidden = true;
      note('qa-review-list-status', '正在读取会话…');
      debounce = setTimeout(() => void loadList(), 220);
    }

    toggle.addEventListener('click', () => {
      const open = panel.hidden;
      closePreview(false);
      panel.hidden = !open;
      workspace.hidden = open;
      panel.closest('.qa-shell').dataset.review = open ? 'open' : 'closed';
      toggle.setAttribute('aria-expanded', String(open));
      $('qa-review-toggle-label').textContent = open ? '我的' + subject : subject + '审阅';
      if (open) {
        if (!compact.matches) search.focus();
        else $('qa-review-refresh').focus({preventScroll: true});
        void loadList();
      } else {
        clearTimeout(debounce);
        listRequest += 1;
        clearReader();
        items = [];
        list.replaceChildren();
        user.replaceChildren(new Option('全部用户', ''));
        search.value = '';
        more.hidden = true;
      }
    });
    search.addEventListener('input', refilter);
    user.addEventListener('change', refilter);
    more.addEventListener('click', () => void loadList(true));
    $('qa-review-refresh').addEventListener('click', () => {
      clearTimeout(debounce);
      void loadList();
    });
    $('qa-review-back').addEventListener('click', () => {
      closePreview(false);
      panel.dataset.panel = 'list';
      (selected && rowFor(selected.id) || $('qa-review-refresh')).focus();
    });
    compact.addEventListener('change', event => {
      if (!panel.hidden && !event.matches && !selected && items.length) void openConversation(items[0]);
    });
  };
})();

/* Read-only investigation. The only mutation is the current reviewer's acknowledgement. */
window.AuditLog = (() => {
  'use strict';
  const root = document.getElementById('view-audit');
  const $ = (name) => root.querySelector('#audit-' + name);
  const esc = (s) =>
    String(s ?? '').replace(
      /[&<>"']/g,
      (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])
    );
  const icon = (id) => '<svg aria-hidden="true"><use href="/static/editorial-icons.svg#' + id + '"/></svg>';
  const roles = { admin: '管理员', pm: '项目经理' };
  const today = () => new Date(Date.now() + 28800000).toISOString().slice(0, 10);
  function initial() {
    return {
      mode: 'all',
      day: today(),
      actor: '',
      q: '',
      kind: '',
      client: '',
      hour: null,
      type: '',
      id: '',
      label: '',
      unread: false,
    };
  }
  let state = initial(),
    data = { people: [], items: [] },
    selected,
    prior = null,
    gen = 0,
    timer,
    grouped = true,
    oldest = false;
  const expanded = new Set();
  const event = (id) => data.items.find((e) => e.id === Number(id));
  const avatar = (name, id) =>
    `<i class="au-avatar c${Number(id || 0) % 5}">${esc(Array.from(name || '系')[0])}</i>`;
  function summary(e) {
    return [e.title, e.subject !== e.module ? e.subject : ''].filter(Boolean).join(' · ');
  }
  function updateScope() {
    for (const b of root.querySelectorAll('[data-mode]'))
      b.setAttribute('aria-pressed', String(state.mode === b.dataset.mode));
    for (const k of ['client', 'kind', 'day']) $(k).value = state[k];
    if (document.activeElement !== $('query')) $('query').value = state.q;
    const people = data.people;
    const current = people.find((p) => String(p.id) === state.actor);
    const pinned = people.slice(0, 4);
    if (current && !pinned.includes(current)) pinned.splice(3, 1, current);
    const person = (p) =>
      `<button type="button" data-person="${p.id}" aria-pressed="${String(p.id) === state.actor}">${avatar(
        p.name,
        p.id
      )}${esc(p.name)} <small>${p.n}</small></button>`;
    $('people').innerHTML =
      state.mode === 'object'
        ? `<button data-do="back">‹ 返回轨迹</button><strong>${icon('shield')}${esc(
            state.label || '选择追踪对象'
          )}</strong>`
        : `<button data-person="" aria-pressed="${state.actor === ''}">${icon(
            'user'
          )}全部人员</button>${pinned.map(person).join('')}
      <select id="audit-more" aria-label="选择其他人员"><option value="">更多人员</option><option value="0" ${
        state.actor === '0' ? 'selected' : ''
      }>系统及未验证用户</option>${people
            .map(
              (p) =>
                `<option value="${p.id}" ${String(p.id) === state.actor ? 'selected' : ''}>${esc(
                  p.name
                )} · #${p.id} ${p.active ? '' : '· 已停用'}</option>`
            )
            .join('')}</select>`;
  }
  function ruler() {
    const values = data.histogram || [],
      peak = Math.max(1, ...(data.quarters || []));
    const slot = selected
      ? Number(selected.time.slice(0, 2)) * 4 + Math.floor(Number(selected.time.slice(3, 5)) / 15)
      : -1;
    const active = state.hour ?? (selected ? Number(selected.time.slice(0, 2)) : -1);
    $('ruler').innerHTML = `<button data-do="day" title="显示当天所有时段"><b>${
      state.hour == null ? '全天轨迹' : String(state.hour).padStart(2, '0') + ':00 时段 ×'
    }</b>
      <span>${data.total} 条 · 北京时间</span></button><div class="au-hours">${values
      .map(
        (n, h) => `<button data-hour="${h}" aria-pressed="${state.hour === h}" class="${
          h === active ? 'au-current' : ''
        }" title="${h}:00 – ${h}:59　${n} 条" aria-label="${h} 时，${n} 条操作">
      <div class="au-ticks">${data.quarters
        .slice(4 * h, 4 * h + 4)
        .map(
          (v, j) =>
            `<i style="height:${v ? Math.round(4 + Math.sqrt(v / peak) * 23) : 2}px" class="${
              4 * h + j === slot ? 'au-pin' : v ? '' : 'au-zero'
            }"></i>`
        )
        .join('')}</div><span>${h % 2 ? '' : String(h).padStart(2, '0') + ':00'}</span></button>`
      )
      .join('')}</div>`;
  }
  const badge = (e) => `<span class="au-result ${e.result}">${esc(e.result_text)}</span>`;
  const detailLink = (e) =>
    `<button class="au-sub" data-detail="${e.id}">${icon('clipboard')}查看记录详情</button>`;
  function details(e) {
    if (!e) return '';
    const details = [
      ['操作时间', e.at],
      ['来源', e.client + (e.ip ? ' · ' + e.ip : '')],
      ['业务模块', e.module],
      ['操作对象', e.subject],
      ['对象编号', e.target_id],
      ['请求结果', e.code ? `${e.code} · ${e.duration} ms` : ''],
      ['操作说明', e.summary],
    ].filter(([, value]) => value);
    const who = e.actor_id
      ? `<button class="au-link" data-person="${e.actor_id}">${esc(e.actor)}</button>`
      : esc(e.actor);
    return `<div class="au-card-top"><b>操作详情</b><small>#${e.id}</small>${badge(e)}</div>
      <div class="au-details">
        <div class="au-who">${avatar(e.actor, e.actor_id)}${who}<small>${
      roles[e.role] || ''
    }</small><strong>${esc(e.title)}</strong></div>
        ${e.changes
          .map(
            (c) =>
              `<div class="au-change"><b>${esc(c.label)}</b><del>${esc(
                c.before
              )}</del><span>→</span><ins>${esc(c.after)}</ins></div>`
          )
          .join('')}
        ${
          e.reason || e.effect
            ? `<p class="au-impact">${icon('shield')}<span><b>${e.reason ? '原因' : '连带影响'}</b> ${esc(
                e.reason || e.effect
              )}</span></p>`
            : ''
        }
        <dl>${details.map(([k, v]) => `<div><dt>${k}</dt><dd>${esc(v)}</dd></div>`).join('')}</dl>
        <div class="au-actions">${detailLink(e)}${
      e.focus
        ? `<button data-mark="${e.id}" ${e.reviewed ? 'disabled' : ''}>${
            e.reviewed ? '✓ 已阅' : '标记已阅'
          }</button>`
        : ''
    }</div>
        <div class="au-original" hidden></div>
        ${
          e.target_id && state.mode !== 'object'
            ? `<button data-track="${e.id}" class="au-primary">追踪${
                e.target_type === 'user' ? '此账号' : e.target_type === 'project' ? '此项目' : '此对象'
              } ${icon('arrow-right')}</button>`
            : ''
        }
      </div>`;
  }
  const more = () => (data.next ? '<button data-do="more" class="au-more">加载更早记录 ↓</button>' : '');
  function feed() {
    const list = oldest ? [...data.items].reverse() : data.items;
    const chunks = [];
    for (const e of list) {
      const tail = chunks.at(-1),
        prev = tail?.at(-1);
      if (
        prev &&
        e.category === 'read' &&
        e.result === 'ok' &&
        e.actor_id === prev.actor_id &&
        e.action === prev.action &&
        e.title === prev.title &&
        e.client === prev.client &&
        e.module === prev.module &&
        prev.result === 'ok' &&
        Math.abs(Date.parse(tail[0].created_at) - Date.parse(e.created_at)) < 300000
      )
        tail.push(e);
      else chunks.push([e]);
    }
    const card = (e, n = 0) => `<button data-event="${e.id}" aria-pressed="${
      e.id === selected?.id
    }" class="au-event">
        <time>${e.time}</time>${avatar(e.actor, e.actor_id)}
        <span class="au-desc"><b>${esc(e.actor)}　${esc(e.title)}${n > 1 ? ' × ' + n : ''}</b>
        <small>${esc(
          [e.module, e.subject !== e.module ? e.subject : '', e.client, e.effect || e.reason || e.summary]
            .filter(Boolean)
            .join(' · ')
        )}</small></span>
        ${badge(e)}<span class="au-chevron">›</span></button>`;
    return `<div class="au-card-top"><b>${esc(
      state.actor
        ? data.people.find((p) => String(p.id) === state.actor)?.name || '系统及未验证用户'
        : '全部人员'
    )}的操作轨迹</b><small>${data.items.length} / ${data.total}</small>
      <button data-do="order">${oldest ? '正序' : '最新在前'} ⇅</button></div>
      <div class="au-list">${oldest ? more() : ''}${chunks
      .map((group) => {
        if (group.length < 2) return card(group[0]);
        const key = group[0].id,
          open = expanded.has(key) || group.some((e) => selected?.id === e.id && e.id !== key);
        return `<div class="au-group">${card(
          group[0],
          group.length
        )}<button class="au-disclose" data-expand="${key}" aria-expanded="${open}">${
          open ? '收起' : '展开'
        } ${group.length} 条相邻记录</button>${
          open
            ? group
                .slice(1)
                .map((e) => card(e))
                .join('')
            : ''
        }</div>`;
      })
      .join('')}${oldest ? '' : more()}</div>`;
  }
  function sequence() {
    const list = [...data.items].reverse();
    return `<section class="au-card au-sequence"><div class="au-card-top"><b>对象操作过程</b><small>${
      list.length
    } / ${data.total}</small><button data-do="back">← 返回</button></div>
      <div class="au-nodes">${more()}${list
      .map(
        (e) => `<button data-event="${e.id}" aria-pressed="${selected?.id === e.id}" class="${e.result}">
        <time>${e.time}</time><i>${icon(
          e.result === 'denied'
            ? 'lock'
            : e.result === 'failed'
            ? 'eye-off'
            : e.category === 'read'
            ? 'eye'
            : 'shield'
        )}</i>
        <b>${esc(e.title)}</b><span>${esc(e.actor)} · ${esc(e.result_text)}</span></button>`
      )
      .join('')}</div></section>`;
  }
  function focus() {
    const groups = new Map();
    for (const e of data.items) {
      const key = grouped && e.target_id ? JSON.stringify([e.focus, e.target_type, e.target_id]) : e.id;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(e);
    }
    return `<div class="au-card-top"><b>重点操作</b><small>${
      data.total
    } 条</small><label><input type="checkbox" data-check="group" ${
      grouped ? 'checked' : ''
    }>合并相同对象</label>
      <label><input type="checkbox" data-check="unread" ${state.unread ? 'checked' : ''}>仅未读</label>
      <button data-do="rules">关注规则</button></div><p class="au-rules" hidden>重点展示权限与设置变更、删除、发版、回退、取消、失败和被拒绝的操作。合并只作用于已加载的同一类记录，已阅状态仅对本人可见。</p>
      <div class="au-focus">${[...groups.values()]
        .map((items) => {
          const e = items[0],
            pending = items.filter((x) => !x.reviewed);
          return `<article class="au-card"><div class="au-card-top"><b>${icon('shield')} ${esc(
            e.focus || e.module
          )}</b><small>${items.length} 条</small>${badge(e)}</div>
          <h3>${esc(summary(e))}</h3>
          <div class="au-mini">${items
            .map(
              (x) =>
                `<button data-focus="${x.id}"><time>${x.time}</time><span>${esc(x.actor)} · ${esc(
                  x.title
                )}</span>›</button>`
            )
            .join('')}</div>
          ${e.reason || e.effect ? `<p class="au-impact">${esc(e.reason || e.effect)}</p>` : ''}
          <div class="au-actions"><button class="au-primary" ${e.target_id ? 'data-track' : 'data-focus'}="${
            e.id
          }">${e.target_id ? '查看完整过程' : '查看操作'} →</button>
          <button data-mark="${pending.map((x) => x.id).join(',')}" ${pending.length ? '' : 'disabled'}>${
            pending.length ? '标记已阅' : '✓ 已阅'
          }</button></div></article>`;
        })
        .join('')}</div>${more()}`;
  }
  function paint() {
    updateScope();
    ruler();
    const content = $('content');
    const scroll = content.querySelector('.au-list')?.scrollTop || 0;
    const empty =
      '<div class="au-empty">' +
      icon('clock') +
      '<b>当前范围暂无操作记录</b><button data-do="reset">返回今天的全部人员</button></div>';
    if (state.mode === 'focus') content.innerHTML = focus() + (data.items.length ? '' : empty);
    else if (!data.items.length) content.innerHTML = empty;
    else if (state.mode === 'object') {
      content.innerHTML = sequence() + `<div class="au-card au-wide-detail">${details(selected)}</div>`;
      const active = content.querySelector('[aria-pressed=true]');
      const rail = content.querySelector('.au-nodes');
      if (active)
        rail.scrollLeft = active.offsetLeft - rail.offsetLeft - (rail.clientWidth - active.clientWidth) / 2;
    } else {
      content.innerHTML = `<div class="au-grid"><div class="au-card">${feed()}</div><aside class="au-card au-proof">${details(
        selected
      )}</aside></div>`;
      content.querySelector('.au-list').scrollTop = scroll;
    }
  }
  async function load(append = false, pick = 0) {
    clearTimeout(timer);
    const ticket = ++gen,
      query = new URLSearchParams({ day: state.day, limit: 80 });
    for (const [key, val] of Object.entries({
      q: state.q,
      kind: state.kind === 'all' ? '' : state.kind,
      client: state.client,
      actor_id: state.actor,
      target_type: state.type,
      target_id: state.id,
      hour: state.hour,
      mode: state.mode === 'focus' ? 'focus' : '',
      include_sync: state.kind === 'all' ? '1' : '',
      unread: state.unread ? '1' : '',
      before: append ? data.next : '',
    })) {
      if (val !== '' && val != null) query.set(key, val);
    }
    root.setAttribute('aria-busy', 'true');
    $('message').textContent = '读取操作记录…';
    if (!append) expanded.clear();
    try {
      const next = await api('/api/admin/audit?' + query);
      if (ticket !== gen) return;
      if (append) next.items = data.items.concat(next.items);
      data = next;
      selected = event(pick || (append ? selected?.id : null)) || data.items[0];
      $('message').textContent = '';
      paint();
      if (!append) {
        const box = root.querySelector('.au-list');
        if (box) {
          box.scrollTop = 0;
          const picked = box.querySelector('[aria-pressed="true"]');
          if (pick && picked)
            box.scrollTop = Math.max(
              0,
              picked.getBoundingClientRect().top - box.getBoundingClientRect().top - 60
            );
        }
      }
    } catch (err) {
      if (ticket !== gen) return;
      data = { items: [], people: [], total: 0 };
      selected = null;
      $('content').replaceChildren();
      $('ruler').replaceChildren();
      $('people').replaceChildren();
      $('message').textContent = err.message || '无法读取记录，请刷新重试';
    } finally {
      if (gen === ticket) root.removeAttribute('aria-busy');
    }
  }
  function person(id) {
    prior = null;
    state = { ...initial(), day: state.day, actor: id };
    load();
  }
  function track(e) {
    if (!e?.target_id) {
      toast('请先选择有对象编号的记录');
      return;
    }
    prior = { state: { ...state }, pick: e.id };
    state = {
      ...initial(),
      day: state.day,
      mode: 'object',
      type: e.target_type,
      id: e.target_id,
      label: e.subject,
    };
    load(false, e.id);
  }
  function back() {
    const prev = prior;
    prior = null;
    state = prev?.state || { ...initial(), day: state.day };
    load(false, prev?.pick);
  }
  root.addEventListener('click', async (ev) => {
    const b = ev.target.closest('button');
    if (!b || !root.contains(b)) return;
    const d = b.dataset;
    if (d.mode) {
      if (d.mode === state.mode) return;
      if (d.mode === 'object')
        return track(selected?.target_id ? selected : data.items.find((e) => e.target_id));
      if (d.mode === 'all' && state.mode === 'object' && prior?.state.mode === 'all') return back();
      prior = null;
      state = { ...initial(), day: state.day, mode: d.mode };
      return load();
    }
    if ('person' in d) return person(d.person);
    if (d.hour != null) {
      state.hour = state.hour === Number(d.hour) ? null : Number(d.hour);
      return load();
    }
    if (d.track) return track(event(d.track));
    if (d.focus) {
      const e = event(d.focus);
      if (e?.target_id) return track(e);
      state = {
        ...initial(),
        day: state.day,
        actor: e.actor_id ? String(e.actor_id) : '0',
        kind: e.category,
      };
      return load(false, e.id);
    }
    if (d.expand) {
      const id = Number(d.expand);
      if (b.getAttribute('aria-expanded') === 'true') {
        expanded.delete(id);
        selected = event(id);
      } else expanded.add(id);
      return paint();
    }
    if (d.event) {
      selected = event(d.event);
      paint();
      if (matchMedia('(max-width: 820px)').matches)
        root.querySelector('.au-proof,.au-wide-detail')?.scrollIntoView({ block: 'start' });
      return;
    }
    if (d.detail) {
      const host = root.querySelector('.au-original');
      if (!host.hidden) {
        host.hidden = true;
        b.innerHTML = icon('clipboard') + '查看记录详情';
        return;
      }
      b.disabled = true;
      try {
        const { item: e } = await api('/api/admin/audit/' + d.detail);
        host.textContent = [
          e.method + ' ' + e.route,
          e.action,
          '事件 #' + e.id,
          e.target_type + ' · ' + (e.target_id || '未记录'),
        ].join('\n');
        host.hidden = false;
        b.textContent = '收起记录详情';
      } catch (err) {
        toast(err.message);
      } finally {
        b.disabled = false;
      }
      return;
    }
    if (d.mark) {
      const ids = d.mark.split(',').map(Number);
      b.disabled = true;
      try {
        await api('/api/admin/audit/review', { method: 'POST', body: JSON.stringify({ ids }) });
        ids.forEach((id) => {
          const e = event(id);
          if (e) e.reviewed = true;
        });
        if (state.unread) load();
        else paint();
      } catch (err) {
        toast(err.message);
        b.disabled = false;
      }
      return;
    }
    switch (d.do) {
      case 'reset':
        state = initial();
        prior = null;
        oldest = false;
        return load();
      case 'refresh':
        return load(false, selected?.id);
      case 'day':
        state.hour = null;
        return load();
      case 'back':
        return back();
      case 'order':
        oldest = !oldest;
        paint();
        root.querySelector('.au-list').scrollTop = 0;
        return;
      case 'rules': {
        const el = root.querySelector('.au-rules');
        el.hidden = !el.hidden;
        return;
      }
      case 'more':
        b.disabled = true;
        return load(true);
    }
  });
  $('query').addEventListener('input', (ev) => {
    clearTimeout(timer);
    state.q = ev.target.value.trim();
    timer = setTimeout(() => load(), 300);
  });
  $('query').addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') load();
  });
  root.addEventListener('change', (ev) => {
    const el = ev.target;
    if (el.id === 'audit-more') return person(el.value);
    if (el.dataset.check === 'group') {
      grouped = el.checked;
      paint();
      return;
    }
    if (el.dataset.check === 'unread') {
      state.unread = el.checked;
      return load();
    }
    const key = el.id.slice(6);
    if (['day', 'client', 'kind'].includes(key)) {
      if (key === 'day' && (!el.value || !el.validity.valid)) return;
      state[key] = el.value;
      state.hour = null;
      load();
    }
  });
  $('day').max = today();
  return { open: () => load(false, selected?.id) };
})();

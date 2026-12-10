const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const rootPath = path.join(__dirname, '../../app/static');
const source = fs.readFileSync(path.join(rootPath, 'followup-ui.js'), 'utf8');
const marked = require(path.join(rootPath, 'vendor/markdown/marked.umd.js'));

function harness(api) {
  class Node {
    constructor(tag = 'div') {
      this.tagName = tag.toUpperCase();
      this.children = [];
      this.dataset = {};
      this.attributes = {};
      this.classList = {add() {}};
      this.style = {};
      this.scrollHeight = 500;
      this.clientHeight = 300;
      this.scrollTop = 0;
      this.isConnected = true;
      this.value = '';
      this.textContent = '';
    }
    append(...nodes) { nodes.forEach(node => this.insertBefore(node, null)); }
    insertBefore(node, next) {
      node.remove();
      const index = next ? this.children.indexOf(next) : this.children.length;
      this.children.splice(index, 0, node);
      node.parent = this;
    }
    remove() {
      if (this.parent) this.parent.children.splice(this.parent.children.indexOf(this), 1);
      this.parent = null;
    }
    replaceChildren(...nodes) {
      this.children.forEach(node => { node.parent = null; });
      this.children = [];
      this.append(...nodes);
    }
    querySelectorAll() { return []; }
    closest() { return null; }
    focus() { this.focused = true; }
    setSelectionRange() {}
    setAttribute(name, value) { this.attributes[name] = value; }
    getAttribute(name) { return this.attributes[name]; }
    removeAttribute(name) { delete this.attributes[name]; }
  }
  const root = new Node(), chat = new Node(), input = new Node('textarea'), form = new Node('form');
  const submit = new Node('button'), jump = new Node('button'), overview = new Node('button'), status = new Node();
  root.querySelector = key => ({
    '.followup-messages': chat, '.followup-jump': jump, textarea: input, form,
    '[type=submit]': submit, '.followup-status': status, '.followup-overview': overview,
  })[key];
  form.requestSubmit = () => form.onsubmit({preventDefault() {}});
  form.submitWith = event => input.onkeydown({preventDefault() {}, ...event});
  let interval;
  let key = 0;
  const sanitizer = [];
  const clipboard = [];
  const window = {
    marked,
    DOMPurify: {sanitize(html, options) { sanitizer.push({html, options}); return html; }},
    crypto: {randomUUID: () => 'idempotency-key-' + ++key},
    navigator: {clipboard: {async writeText(text) { clipboard.push(text); }}},
  };
  vm.runInNewContext(source, {
    window, document: {getElementById: () => root, createElement: tag => new Node(tag)},
    api, setInterval: fn => (interval = fn, 1), clearInterval: () => { interval = null; },
    requestAnimationFrame: fn => fn(), Date,
  });
  return {ui: window.RequestFollowups, root, chat, input, form, submit, jump, status, sanitizer, clipboard,
    poll: () => interval?.(), Node};
}

const flush = () => new Promise(resolve => setImmediate(resolve));
const answer = (status = 'completed', id = 'answer-one') => ({
  id, status, actor_id: 3, actor_name: '项目经理', question: '保存在哪？', answer: '## 结论\n\n**按用户保存**。',
  started_at: '2026-10-10T01:00:00Z', created_at: '2026-10-10T01:00:00Z', elapsed_seconds: 65,
});

function write(h, content) {
  h.input.value = content;
  h.input.oninput();
}

test('polling and tab selection keep the composer, draft, earlier messages and reading position', async () => {
  let items = [answer()];
  const h = harness(async () => ({items, runner_online: true}));
  h.ui.mount({id: 'task-one'});
  await flush();
  assert.equal(h.chat.scrollTop, h.chat.scrollHeight);
  const currentTurn = h.chat.children[0];
  h.chat.scrollTop = 30;
  h.chat.onscroll();
  write(h, '还有一个问题，还没写完');
  h.input.focus();
  items = [answer(), answer('queued', 'answer-two')];
  h.poll();
  await flush();
  h.ui.mount({id: 'task-one'});
  assert.equal(h.chat.children[0], currentTurn);
  assert.equal(h.root.querySelector('textarea'), h.input);
  assert.equal(h.input.value, '还有一个问题，还没写完');
  assert.equal(h.input.focused, true);
  assert.equal(h.chat.scrollTop, 30);
  assert.equal(h.jump.hidden, false);
  h.jump.onclick();
  assert.equal(h.chat.scrollTop, 500);
  assert.equal(h.jump.hidden, true);
});

test('questions show Beijing time, answers preserve Markdown and can be copied', async () => {
  const h = harness(async () => ({items: [answer()], runner_online: true}));
  h.ui.mount({id: 'task-one'}, {actorId: 3});
  await flush();
  const [question, response] = h.chat.children[0].children;
  assert.equal(question.children[0].children[0].textContent, '我');
  assert.match(question.children[0].children[1].textContent, /09:00/);
  assert.equal(question.children[1].textContent, '保存在哪？');
  const [meta, content] = response.children[1].children;
  assert.match(meta.children[1].textContent, /已回答 · 1 分 5 秒/);
  assert.match(content.innerHTML, /<strong>按用户保存<\/strong>/);
  await meta.children[2].onclick();
  assert.deepEqual(h.clipboard, [answer().answer]);
  assert.equal(h.status.textContent, '回答已复制');
  assert.ok(h.sanitizer[0].options.FORBID_TAGS.includes('iframe'));
  assert.ok(h.sanitizer[0].options.FORBID_ATTR.includes('style'));
});

test('suggestions fill the composer without sending; shortcuts do not interrupt Chinese IME input', async () => {
  const posts = [];
  const h = harness(async (_url, options) => {
    if (options?.method === 'POST') {
      posts.push(JSON.parse(options.body));
      return {item: answer('queued')};
    }
    return {items: [], runner_online: true};
  });
  h.ui.mount({id: 'task-one'});
  await flush();
  assert.equal(h.submit.disabled, true);
  write(h, '关于统计');
  const prompt = h.chat.children[0].children[1].children[0];
  prompt.onclick();
  assert.match(h.input.value, /^关于统计\n\n.*实现逻辑/);
  assert.equal(posts.length, 0);
  h.form.submitWith({key: 'Enter', ctrlKey: true, isComposing: true});
  h.form.submitWith({key: 'Enter', metaKey: true, keyCode: 229});
  assert.equal(posts.length, 0);
  h.form.submitWith({key: 'Enter', ctrlKey: true});
  await flush();
  assert.equal(posts.length, 1);
});

test('send failures preserve drafts and reuse the idempotency key for an unchanged retry', async () => {
  const attempts = [];
  const h = harness(async (_url, options) => {
    if (options?.method === 'POST') {
      attempts.push(JSON.parse(options.body));
      throw new Error('网络不可用');
    }
    return {items: [], runner_online: true};
  });
  h.ui.mount({id: 'task-one'});
  await flush();
  write(h, '请解释实现');
  await h.form.requestSubmit();
  await flush();
  assert.equal(h.input.value, '请解释实现');
  assert.equal(h.status.textContent, '网络不可用');
  assert.equal(h.submit.disabled, false);
  await h.form.requestSubmit();
  assert.deepEqual(attempts[1], attempts[0]);
});

test('older reads cannot erase a new question, and sending cannot erase newer typing', async () => {
  let resolvePost, resolveOld;
  let gets = 0, posts = 0;
  const h = harness(async (_url, options) => {
    if (options?.method === 'POST') {
      posts++;
      return new Promise(resolve => { resolvePost = resolve; });
    }
    if (++gets === 2) return new Promise(resolve => { resolveOld = resolve; });
    return {items: [], runner_online: true};
  });
  h.ui.mount({id: 'task-one'});
  await flush();
  h.poll();
  write(h, '原始问题');
  const sent = h.form.requestSubmit();
  await h.form.requestSubmit();
  write(h, '下一条问题');
  resolvePost({item: answer('queued')});
  await sent;
  resolveOld({items: [], runner_online: true});
  await flush();
  assert.equal(posts, 1);
  assert.equal(h.input.value, '下一条问题');
  assert.equal(h.submit.disabled, true);
  assert.equal(h.chat.children[0].dataset.followupId, 'answer-one');
});

test('leaving a task suppresses stale replies and reopening restores drafts only for that task', async () => {
  let resolveOld;
  const h = harness(async url => url.includes('task-one')
    ? await new Promise(resolve => { resolveOld = resolve; })
    : {items: [], runner_online: true});
  h.ui.mount({id: 'task-one'});
  write(h, '任务一的草稿');
  h.ui.mount({id: 'task-two'});
  await flush();
  resolveOld({items: [answer()], runner_online: true});
  await flush();
  assert.equal(h.root.dataset.requestId, 'task-two');
  assert.equal(h.chat.children[0].className, 'followup-empty');
  assert.equal(h.input.value, '');
  h.ui.mount({id: 'task-one'});
  assert.equal(h.input.value, '任务一的草稿');
  h.ui.stop({clear: true});
  h.ui.mount({id: 'task-one'});
  assert.equal(h.input.value, '');
});

test('an unavailable task cannot send even when opened directly', async () => {
  const h = harness(async (_url, options) => {
    assert.notEqual(options?.method, 'POST');
    return {items: [], runner_online: true, can_submit: false};
  });
  h.ui.mount({id: 'task-one'});
  await flush();
  assert.equal(h.input.disabled, true);
  write(h, '即使填入文字也不可发送');
  await h.form.requestSubmit();
  assert.equal(h.submit.disabled, true);
});

test('Markdown keeps lists, tables and fenced code and limits link protocols', () => {
  const h = harness(async () => ({items: []})), target = new h.Node();
  const links = ['javascript:alert(1)', 'file:///private', '//tracking.invalid', 'C:/work/file.py',
    'https://example.com', '#note', '/report/1'].map(href => {
    const link = new h.Node('a');
    link.setAttribute('href', href);
    return link;
  });
  target.querySelectorAll = selector => selector === 'a' ? links : [];
  h.ui.markdown(target, '## 结论\n\n1. 保存\n   - 用户维度\n\n| 字段 | 含义 |\n|---|---|\n| USERID | 用户 |\n\n```sql\nSELECT * FROM T_A_USERLIKE;\n```\n\n[说明](https://example.com)');
  for (const opening of [/<ol>/, /<ul>/, /<table>/, /<pre><code class="language-sql">/]) {
    assert.match(target.innerHTML, opening);
  }
  links.slice(0, 4).forEach(link => assert.equal(link.getAttribute('href'), undefined));
  links.slice(4).forEach(link => assert.equal(link.rel, 'noopener noreferrer'));
});

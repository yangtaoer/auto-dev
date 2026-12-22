const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const read = name => fs.readFileSync(path.join(__dirname, '../../app/static', name), 'utf8');

test('a background refresh updates the topbar without drawing hidden dashboard cards', () => {
  const source = read('app.js');
  const status = {classList: {toggle() {}}, querySelector: () => status};
  const drawn = [];
  const state = {dashboard: {active: [], runners: []}};
  const context = {
    window: {WorkspaceStatistics: {render: data => drawn.push(data)}},
    document: {
      body: {dataset: {view: 'users'}, classList: {toggle() {}}},
      querySelector(selector) {
        assert.equal(selector, '#runner-status');
        return status;
      },
    },
    state, syncSidebarOrbState() {}, flushOrbTransitions() {},
  };
  vm.runInNewContext(source.slice(source.indexOf('function renderDashboard()'),
    source.indexOf('function recentProjectKey(')), context);
  context.renderDashboard();
  assert.equal(status.textContent, '执行器离线');
  context.document.body.dataset.view = 'project-detail';
  state.dashboard = {active: [{}], runners: [{online: true}]};
  context.renderDashboard();
  assert.equal(status.textContent, '执行器在线');
  assert.equal(drawn.length, 2);
  assert.equal(drawn[1], state.dashboard);
});

test('standalone pages poll totals only and suspend refresh while hidden', async () => {
  const counts = {failed: 2, waiting_approval: 1, waiting_input: 4};
  const value = {};
  const metrics = {
    querySelectorAll: () => [{dataset: {stat: 'attention'}, querySelector: () => value}],
    removeAttribute() {},
  };
  const listeners = {};
  const document = {
    currentScript: {hasAttribute: name => name === 'data-poll'},
    getElementById: id => id === 'metrics' ? metrics : null,
    addEventListener(name, fn) { listeners[name] = fn; },
  };
  const requests = [];
  let timer;
  vm.runInNewContext(read('workspace-statistics.js'), {
    document, window: {addEventListener() {}}, AbortController,
    setTimeout(fn, delay) { timer = {fn, delay}; return timer; },
    clearTimeout(id) { if (timer === id) timer = null; },
    async fetch(url) {
      requests.push(url);
      return {ok: true, json: async () => ({stats: {running: 1}, counts})};
    },
  });
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(requests, ['/api/dashboard?statistics_only=1']);
  assert.equal(value.textContent, '7');
  assert.equal(timer.delay, 5000);
  document.hidden = true;
  await listeners.visibilitychange();
  assert.equal(timer, null);
  counts.failed = 0;
  document.hidden = false;
  await listeners.visibilitychange();
  assert.equal(value.textContent, '5');
  assert.equal(requests.length, 2);
});

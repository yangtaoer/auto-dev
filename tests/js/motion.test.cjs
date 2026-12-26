const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../../app/static/motion.js'), 'utf8');

function scene() {
  const events = {};
  const document = {
    hidden: false,
    documentElement: {dataset: {motion: 'full'}},
    addEventListener(type, callback) { events[type] = callback; },
    getElementById: () => null,
  };
  const window = {};
  const media = {matches: false, addEventListener(_type, callback) { events.osMotion = callback; }};
  // No canvas API, frame scheduler or observers are needed, even in full-motion mode.
  vm.runInNewContext(source, {window, document, matchMedia: () => media});
  return {api: window.AutoDevMotion, document, events, media};
}

test('no background drawing on page load, task progress or theme changes', () => {
  const s = scene();
  let moved = 0;
  for (const mode of ['full', 'reduced', 'static', 'full']) {
    s.document.documentElement.dataset.motion = mode;
    s.events['autodev:appearance']();
    s.api.advance({querySelector: () => ({animate() { moved++; return {cancel() { this.oncancel(); }}; }})});
    assert.equal(s.document.documentElement.dataset.effects, mode);
  }
  assert.equal(moved, 2);
  assert.equal(s.events.pointermove, undefined);
  assert.equal(s.events['autodev:view'], undefined);
});

test('static, reduced, hidden and OS preferences cancel finite effects', () => {
  const s = scene();
  let started = 0, cancelled = 0;
  const item = {animate() { started++; return {cancel() { cancelled++; this.oncancel(); }}; }};
  s.api.reveal(item);
  s.document.documentElement.dataset.motion = 'reduced';
  s.events['autodev:appearance']();
  s.api.reveal(item);
  assert.equal(started, 1);
  assert.equal(cancelled, 1);
  s.document.documentElement.dataset.motion = 'full';
  s.media.matches = true;
  s.events.osMotion();
  assert.equal(s.document.documentElement.dataset.effects, 'static');
  s.media.matches = false;
  s.events.osMotion();
  s.api.reveal(item);
  s.document.hidden = true;
  s.events.visibilitychange();
  s.api.reveal(item);
  assert.equal(started, 2);
  assert.equal(cancelled, 2);
});

test('only new and changed metric values move when the dashboard refreshes', () => {
  const s = scene();
  const played = [];
  const numbers = [0, 1, 2].map(i => ({
    getClientRects: () => [{}],
    animate() { played.push(i); return {}; },
  }));
  const group = {dataset: {}, querySelectorAll: () => numbers};
  s.api.metrics(group, [9, 7, 3]);
  s.api.metrics(group, [9, 7, 3]);
  s.api.metrics(group, [9, 7, 4]);
  assert.deepEqual(played, [0, 1, 2, 2]);
});

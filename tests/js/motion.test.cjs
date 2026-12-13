const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../../app/static/motion.js'), 'utf8');

function scene() {
  const events = {};
  const frames = new Map();
  let time = 0;
  let observer;
  let count = 0;
  const gradient = {addColorStop() {}};
  const context = new Proxy({
    clearRect() { count++; },
    createLinearGradient: () => gradient,
    createRadialGradient: () => gradient,
  }, {get: (target, key) => target[key] ?? (() => {})});
  const canvas = {
    clientWidth: 380, clientHeight: 78,
    dataset: {ribbon: 'halo'}, getContext: () => context,
  };
  const document = {
    hidden: false,
    documentElement: {dataset: {motion: 'full'}},
    addEventListener(type, callback) { events[type] = callback; },
    querySelectorAll: selector => selector === '[data-ribbon]' ? [canvas] : [],
    querySelector: () => null,
    getElementById: () => null,
  };
  const window = {addEventListener() {}, devicePixelRatio: 3};
  const media = {matches: false, addEventListener(_type, callback) { events.osMotion = callback; }};
  const sandbox = {
    window, document, matchMedia: () => media,
    getComputedStyle: () => ({getPropertyValue: () => ''}),
    requestAnimationFrame(callback) { frames.set(++time, callback); return time; },
    cancelAnimationFrame(id) { frames.delete(id); },
    IntersectionObserver: class { constructor(fn) { observer = fn; } observe() {} },
    ResizeObserver: class { observe() {} },
  };
  vm.runInNewContext(source, sandbox);
  return {
    api: window.AutoDevMotion, document, events, frames, media, canvas, renders: () => count,
    visible(value) { observer([{target: canvas, isIntersecting: value}]); },
    tick(now) {
      const pending = [...frames.values()];
      frames.clear();
      pending.forEach(draw => draw(now));
    },
  };
}

test('one bounded animation clock stops for offscreen or hidden scenes and restarts once', () => {
  const s = scene();
  s.visible(true);
  s.visible(true);
  assert.equal(s.frames.size, 1);
  s.tick(100);
  s.tick(115);
  assert.equal(s.renders(), 1);
  s.tick(135);
  assert.equal(s.renders(), 2);
  assert.equal(s.canvas.width, 760);
  s.visible(false);
  s.tick(170);
  assert.equal(s.frames.size, 0);
  s.visible(true);
  s.document.hidden = true;
  s.events.visibilitychange();
  assert.equal(s.frames.size, 0);
  s.document.hidden = false;
  s.events.visibilitychange();
  assert.equal(s.frames.size, 1);
});

test('static and reduced modes render a still, cancel current effects and honor OS preference', () => {
  const s = scene();
  let started = 0, cancelled = 0;
  const item = {animate() { started++; return {cancel() { cancelled++; this.oncancel(); }}; }};
  s.visible(true);
  s.api.reveal(item);
  s.document.documentElement.dataset.motion = 'reduced';
  s.events['autodev:appearance']();
  s.api.reveal(item);
  s.tick(100);
  assert.equal(started, 1);
  assert.equal(cancelled, 1);
  assert.equal(s.frames.size, 0);
  s.document.documentElement.dataset.motion = 'full';
  s.media.matches = true;
  s.events.osMotion();
  s.tick(200);
  assert.equal(s.document.documentElement.dataset.effects, 'static');
  assert.equal(s.frames.size, 0);
  s.media.matches = false;
  s.events.osMotion();
  s.tick(260);
  assert.equal(s.document.documentElement.dataset.effects, 'full');
  assert.equal(s.frames.size, 1);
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

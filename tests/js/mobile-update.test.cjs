const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../../app/static/mobile-update.js'), 'utf8');
const flush = () => new Promise(resolve => setImmediate(resolve));

function manifest(revision) {
  const version = '1.0-Beta.' + revision;
  return {version, version_code: 1000000 + revision, download_path: '/official/downloads/AutoDev-' + version + '-Android-debug.apk'};
}

function run(agent, release, storage = new Map()) {
  let now = Date.now();
  const requests = [], dialogs = [];
  const listeners = {};
  class Element {
    constructor(tag) {
      this.tag = tag;
      this.children = [];
      this.events = {};
    }
    append(...items) { this.children.push(...items); }
    addEventListener(type, fn) { this.events[type] = fn; }
    setAttribute() {}
    showModal() { this.open = true; }
    close() { this.open = false; this.events.close(); }
    remove() { dialogs.splice(dialogs.indexOf(this), 1); }
  }
  const register = (name, callback) => { listeners[name] = callback; };
  const document = {
    body: {append: item => dialogs.push(item)}, visibilityState: 'visible', addEventListener: register,
    querySelector: () => ({content: '1.0-Beta.73'}), createElement: tag => new Element(tag),
  };
  let refreshed = false;
  vm.runInNewContext(source, {
    window: {addEventListener: register}, document, navigator: {userAgent: agent},
    localStorage: {getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value)},
    location: {reload: () => { refreshed = true; }},
    setTimeout, clearTimeout, AbortController, setInterval: callback => { listeners.timer = callback; },
    Date: {now: () => now},
    fetch: async url => {
      requests.push(url);
      return {ok: true, json: async () => ({update: release})};
    },
  });
  return {requests, dialogs, document, refreshed: () => refreshed,
    advance: ms => { now += ms; return listeners.timer(); }};
}

test('legacy Android compares the installed package even when the hosted workspace is current', async () => {
  const release = manifest(73);
  const check = run('Android AutoDevNative/1.0-Beta.72', release);
  await flush();
  assert.equal(check.requests[0], '/api/mobile/update?platform=android&version_code=1000072');
  const dialog = check.dialogs[0];
  assert.ok(dialog.open);
  assert.match(dialog.children[2].textContent, /1.0-Beta.72/);
  assert.equal(dialog.children[3].children[1].href, release.download_path);
  await check.advance(300000);
  assert.equal(check.dialogs.length, 1);
});

test('later survives a workspace navigation, expires after four hours and only covers that version', async () => {
  const storage = new Map();
  const agent = 'Android AutoDevNative/1.0-Beta.72';
  const first = run(agent, manifest(73), storage);
  await flush();
  first.dialogs[0].children[3].children[0].events.click();
  assert.equal(first.dialogs.length, 0);
  const reopened = run(agent, manifest(73), storage);
  const newer = run(agent, manifest(74), storage);
  await flush();
  assert.equal(reopened.dialogs.length, 0);
  assert.equal(newer.dialogs.length, 1);
  await reopened.advance(4 * 60 * 60 * 1000 + 1);
  assert.equal(reopened.dialogs.length, 1);
});

test('Android native updater owns its prompt, and current or invalid packages produce no action', async () => {
  const native = run('Android AutoDevNative/1.0-Beta.73 AutoDevUpdater/1', manifest(74));
  const current = run('Android AutoDevNative/1.0-Beta.73', manifest(73));
  const unsafe = run('Android AutoDevNative/1.0-Beta.72', {...manifest(73), download_path: 'https://example.invalid/download.apk'});
  const inconsistent = run('Android AutoDevNative/1.0-Beta.72', {...manifest(73), version_code: 1000074});
  await flush();
  assert.equal(native.requests.length, 0);
  for (const check of [native, current, unsafe, inconsistent]) assert.equal(check.dialogs.length, 0);
});

test('iOS and Harmony use the product release page; a web update requires confirmation', async () => {
  for (const agent of ['iPhone AutoDevNative/1.0.72', 'OpenHarmony AutoDevNative/1.0-Beta.72 AutoDevHarmony/1']) {
    const check = run(agent, manifest(73));
    await flush();
    assert.equal(check.requests[0], '/api/mobile/update?platform=web&version_code=1000072');
    assert.equal(check.dialogs[0].children[3].children[1].href, '/official/#download');
  }
  const web = run('Mozilla', manifest(74));
  await flush();
  assert.equal(web.refreshed(), false);
  web.dialogs[0].children[3].children[1].events.click();
  assert.equal(web.refreshed(), true);
});

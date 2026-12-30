const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.join(__dirname, '../../app/static');
const {login} = require(path.join(root, 'brand-media.json'));
const {base_url} = require(path.join(root, 'media-manifest.json'));
const urls = login.clips.map(c => base_url + '/autodev-static/v1/login/' + c.id + '.' + c.sha256.slice(0,20) + '.mp4');
const script = new vm.Script(fs.readFileSync(path.join(root, 'login-film-sw.js'), 'utf8'));

function worker() {
  const listeners = {}, cache = new Map(), downloads = [];
  const store = {
    match:async url => cache.get(url), put:async (url, value) => cache.set(url,value),
    keys:async () => [...cache.keys()].map(url=>({url})),
    delete:async key => cache.delete(key.url || key),
  };
  script.runInNewContext({
    self: {addEventListener:(type, handler) => {listeners[type] = handler;}},
    caches:{open:async () => store},
    fetch:async (url, options) => {
      downloads.push({url,options});
      return {url, clone:() => ({url})};
    },
  });
  async function request(url, fields={}) {
    let result, pending;
    listeners.fetch({
      request:{url, method:'GET', destination:'video', mode:'no-cors', ...fields},
      respondWith:p => {result = p;}, waitUntil:p => {pending = p;},
    });
    await pending;
    return result;
  }
  return {cache, downloads, listeners, request};
}

test('cache is per immutable OSS clip and never requests the unselected film', async () => {
  const {cache, downloads, request, listeners} = worker();
  for (const url of urls) {
    assert.equal((await request(url)).url, url);
    assert.equal((await request(url)).url, url);
  }
  assert.deepEqual(downloads.map(d=>d.url), urls);
  assert.ok(downloads.every(d=>d.options.credentials==='omit' && !d.options.headers));
  const updated = urls[0].replace(/[0-9a-f]{20}\.mp4$/, 'a'.repeat(20) + '.mp4');
  await request(updated);
  assert.deepEqual([...cache.keys()], [urls[1],updated]);
  await new Promise(resolve => listeners.message({data:{failedFilm:updated},waitUntil:resolve}));
  assert.deepEqual([...cache.keys()], [urls[1]]);
});

test('never cache login, credentials, signed links or unrelated movies', async () => {
  const {cache, downloads, request} = worker();
  for (const value of ['/login','/api/auth/login',urls[0]+'?signature=x',urls[0].replace(base_url,'https://other.example')]) {
    assert.equal(await request(value),undefined);
  }
  assert.equal(await request(urls[0],{method:'POST'}),undefined);
  assert.equal(await request(urls[0],{destination:'document'}),undefined);
  assert.equal(cache.size,0);
  assert.equal(downloads.length,0);
});

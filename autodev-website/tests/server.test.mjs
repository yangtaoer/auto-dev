import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, mkdir, writeFile, readdir, readFile, rm, utimes } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { randomUUID } from 'node:crypto'
import { createWebsiteServer } from '../server.mjs'

async function fixture(t, options = {}) {
  const dir = await mkdtemp(join(tmpdir(), 'autodev-website-test-'))
  const dist = join(dir, 'dist'), dataDir = join(dir, 'private')
  await mkdir(dist); await writeFile(join(dist, 'index.html'), '<html lang="zh-CN">AutoDev test</html>')
  const server = createWebsiteServer({ dist, dataDir, ...options })
  await new Promise(done => server.listen(0, '127.0.0.1', done))
  const url = `http://127.0.0.1:${server.address().port}`
  t.after(async () => { await new Promise(done => server.close(done)); await rm(dir, { recursive: true, force: true }) })
  const payload = { name: '测试用户', email: 'qa@example.com', company: '演示团队', teamSize: '1–10 人', message: '只用于本地自动测试', consent: true, website: '' }
  const post = (data = payload, key = randomUUID(), origin = url) => fetch(`${url}/api/demo`, { method: 'POST', headers: { 'Content-Type': 'application/json', Origin: origin, 'Idempotency-Key': key }, body: JSON.stringify(data) })
  return { url, post, payload, dataDir, dist }
}

test('demo persists only validated lead fields; retry returns the same receipt', async t => {
  const { post, payload, dataDir } = await fixture(t)
  const key = randomUUID()
  const response = await post({ ...payload, unexpected: 'must not store' }, key)
  assert.equal(response.status, 201)
  const first = await response.json()
  assert.match(first.id, /^AD-/)
  const second = await post(payload, key)
  assert.equal(second.status, 200); assert.deepEqual(await second.json(), first)
  const files = await readdir(dataDir); assert.equal(files.length, 1)
  const lead = JSON.parse(await readFile(join(dataDir, files[0]), 'utf8'))
  assert.equal(lead.name, payload.name); assert.equal(lead.status, 'pending'); assert.equal(lead.unexpected, undefined)
  assert.equal((await post({ ...payload, name: '不同请求' }, key)).status, 409)
})
test('concurrent retries create exactly one lead', async t => {
  const { post, payload, dataDir } = await fixture(t)
  const key = randomUUID()
  const responses = await Promise.all(Array.from({ length: 8 }, () => post(payload, key)))
  assert.equal(responses.filter(r => r.status === 201).length, 1)
  const ids = await Promise.all(responses.map(async r => (await r.json()).id))
  assert.equal(new Set(ids).size, 1); assert.equal((await readdir(dataDir)).length, 1)
})
test('invalid fields, consent, spam trap and cross-origin requests are rejected', async t => {
  const { post, payload } = await fixture(t)
  for (const patch of [{ email: 'invalid' }, { name: '' }, { company: '' }, { consent: false }, { message: 'x'.repeat(2001) }, { teamSize: 'bad' }, { website: 'spam' }]) assert.equal((await post({ ...payload, ...patch })).status, 422)
  assert.equal((await post(null)).status, 422)
  assert.equal((await post(payload, randomUUID(), 'https://another.example')).status, 403)
  assert.equal((await post(payload, '../../escape')).status, 400)
})
test('oversized bodies are refused and repeated submissions are rate limited', async t => {
  const { post, payload } = await fixture(t, { rateLimit: 2 })
  assert.equal((await post({ ...payload, message: 'x'.repeat(15000) })).status, 413)
  assert.equal((await post()).status, 201); assert.equal((await post()).status, 201)
  assert.equal((await post()).status, 429)
})
test('SPA deep links work and private records/missing assets never fall through to files', async t => {
  const { url, post, dist } = await fixture(t)
  await post()
  for (const path of ['/', '/product', '/docs/api', '/demo']) {
    const response = await fetch(url + path); assert.equal(response.status, 200); assert.match(await response.text(), /AutoDev test/)
  }
  for (const path of ['/api/leads', '/images/missing.webp', '/.env', '/private/record.json', '/unknown-route']) assert.equal((await fetch(url + path)).status, 404)
  await mkdir(join(dist, 'assets')); await writeFile(join(dist, 'assets', 'code.js'), 'test')
  const script = await fetch(url + '/assets/code.js'); assert.match(script.headers.get('cache-control'), /immutable/)
  const page = await fetch(url); assert.equal(page.headers.get('cache-control'), 'no-cache'); assert.match(page.headers.get('content-security-policy'), /frame-ancestors 'none'/)
})
test('expired lead files are pruned without touching other files', async t => {
  const { post, dataDir } = await fixture(t)
  await post()
  const file = join(dataDir, (await readdir(dataDir))[0])
  const old = new Date(Date.now() - 91 * 86400000)
  await utimes(file, old, old)
  await writeFile(join(dataDir, 'operator-notes.txt'), 'Keep')
  assert.equal((await post()).status, 201)
  const files = await readdir(dataDir)
  assert.equal(files.filter(f => f.startsWith('lead-')).length, 1)
  assert.ok(files.includes('operator-notes.txt'))
})

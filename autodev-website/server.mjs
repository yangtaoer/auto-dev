import { createServer } from 'node:http'
import { readFile, stat, mkdir, writeFile, readdir, unlink } from 'node:fs/promises'
import { resolve, extname, sep, dirname } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { createHash, randomUUID } from 'node:crypto'

const root = dirname(fileURLToPath(import.meta.url))
const mime = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.webp': 'image/webp', '.png': 'image/png', '.svg': 'image/svg+xml', '.ico': 'image/x-icon', '.json': 'application/json; charset=utf-8', '.txt': 'text/plain; charset=utf-8', '.mp4': 'video/mp4', '.webm': 'video/webm', '.woff2': 'font/woff2' }
const knownPage = /^\/(?:product|solutions|cases|pricing|about|demo|privacy|docs(?:\/(?:start|workflow|delivery|analysis|deployment|api))?)?\/?$/
const teams = new Set(['1–10 人', '11–50 人', '51–200 人', '200 人以上'])
const uuidPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i

export function createWebsiteServer(options = {}) {
  const dist = resolve(options.dist || process.env.SITE_DIST || resolve(root, 'dist'))
  const dataDir = resolve(options.dataDir || process.env.SITE_DATA_DIR || resolve(root, 'data'))
  const publicOrigin = options.publicOrigin || process.env.SITE_PUBLIC_ORIGIN
  const rate = new Map()
  const inflight = new Map()
  const retention = 90 * 86400000
  const maxRequests = options.rateLimit ?? 8

  function json(res, status, body) {
    res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' })
    res.end(JSON.stringify(body))
  }
  async function prune() {
    const now = Date.now()
    for (const [key, value] of rate) if (value.until < now) rate.delete(key)
    await mkdir(dataDir, { recursive: true, mode: 0o700 })
    for (const name of await readdir(dataDir)) {
      if (!/^lead-[0-9a-f]{64}\.json$/.test(name)) continue
      const path = resolve(dataDir, name)
      const info = await stat(path).catch(() => null)
      if (info && now - info.mtimeMs > retention) await unlink(path).catch(() => {})
    }
  }
  async function demo(req, res) {
    const expected = publicOrigin || `http://${req.headers.host}`
    if (req.headers.origin !== expected) return json(res, 403, { message: '请从本站预约页面提交。' })
    if (!req.headers['content-type']?.startsWith('application/json')) return json(res, 415, { message: '请求格式不正确。' })
    const key = req.headers['idempotency-key']
    if (typeof key !== 'string' || !uuidPattern.test(key)) return json(res, 400, { message: '申请标识无效，请刷新后重试。' })
    const chunks = []
    let size = 0
    try {
      for await (const chunk of req) {
        size += chunk.length
        if (size > 12288) { json(res, 413, { message: '填写内容过长，请精简后重试。' }); return }
        chunks.push(chunk)
      }
    } catch { return json(res, 400, { message: '请求未完整接收，请重试。' }) }
    let input
    try { input = JSON.parse(Buffer.concat(chunks).toString('utf8')) } catch { return json(res, 400, { message: '请求格式不正确。' }) }
    if (!input || typeof input !== 'object' || Array.isArray(input)) return json(res, 422, { message: '请检查必填信息。' })
    if (input.website) return json(res, 422, { message: '无法接收该申请。' })
    for (const [field, max] of [['name', 60], ['email', 160], ['company', 120], ['message', 2000]]) {
      if (typeof input[field] !== 'string' || input[field].length > max || /[\u0000-\u0008\u000b\u000c\u000e-\u001f]/.test(input[field])) return json(res, 422, { message: '请检查必填信息与输入长度。' })
      input[field] = input[field].trim()
    }
    if (!input.name || !input.company || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(input.email) || !teams.has(input.teamSize) || input.consent !== true) return json(res, 422, { message: '请填写有效的姓名、工作邮箱、团队信息，并阅读隐私说明。' })
    const payload = { name: input.name, email: input.email, company: input.company, teamSize: input.teamSize, message: input.message, consent: true }
    const fingerprint = createHash('sha256').update(JSON.stringify(payload)).digest('hex')
    const digest = createHash('sha256').update(key).digest('hex')
    // Serialise concurrent retries with the same request key, including on first creation.
    const previous = inflight.get(digest)
    let release
    const current = new Promise(done => { release = done })
    inflight.set(digest, current)
    if (previous) await previous
    try {
      const file = resolve(dataDir, `lead-${digest}.json`)
      const existing = await readFile(file, 'utf8').then(JSON.parse).catch(e => { if (e.code === 'ENOENT') return null; throw e })
      if (existing) {
        if (existing.fingerprint !== fingerprint) return json(res, 409, { message: '这次申请已保存且内容不同。请刷新后重新填写。' })
        return json(res, 200, { id: existing.id })
      }
      const ip = req.socket.remoteAddress || 'unknown'
      const now = Date.now(), bucket = rate.get(ip)
      if (bucket && bucket.until > now && bucket.count >= maxRequests) return json(res, 429, { message: '提交较频繁，请稍后重试。' })
      if (bucket && bucket.until > now) bucket.count++
      else rate.set(ip, { count: 1, until: now + 3600000 })
      await prune()
      const lead = { id: `AD-${randomUUID().slice(0, 13).toUpperCase()}`, createdAt: new Date().toISOString(), status: 'pending', fingerprint, ...payload }
      await writeFile(file, JSON.stringify(lead, null, 2), { encoding: 'utf8', flag: 'wx', mode: 0o600 })
      json(res, 201, { id: lead.id })
    } finally { if (inflight.get(digest) === current) inflight.delete(digest); release() }
  }
  return createServer(async (req, res) => {
    res.setHeader('X-Content-Type-Options', 'nosniff')
    res.setHeader('Referrer-Policy', 'strict-origin-when-cross-origin')
    res.setHeader('Permissions-Policy', 'camera=(), microphone=(), geolocation=()')
    res.setHeader('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; media-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
    try {
      const pathname = decodeURIComponent(new URL(req.url, 'http://localhost').pathname)
      if (pathname === '/healthz') return json(res, 200, { status: 'ok', service: 'autodev-website' })
      if (pathname === '/api/demo' && req.method === 'POST') return await demo(req, res)
      if (!['GET', 'HEAD'].includes(req.method)) return json(res, 405, { message: 'Method not allowed' })
      if (pathname.startsWith('/api/') || /(^|\/)\./.test(pathname) || pathname.includes('\\')) return json(res, 404, { message: 'Not found' })
      let file = resolve(dist, `.${pathname}`)
      if (file !== dist && !file.startsWith(dist + sep)) return json(res, 404, { message: 'Not found' })
      let info = await stat(file).catch(() => null), statusCode = 200
      if (!info?.isFile()) {
        if (extname(pathname)) return json(res, 404, { message: 'Not found' })
        file = resolve(dist, 'index.html')
        statusCode = knownPage.test(pathname) ? 200 : 404
      }
      const bytes = await readFile(file)
      const type = mime[extname(file)] || 'application/octet-stream'
      res.writeHead(statusCode, { 'Content-Type': type, 'Content-Length': bytes.length,
        'Cache-Control': pathname.startsWith('/assets/') ? 'public, max-age=31536000, immutable' : extname(file) === '.html' ? 'no-cache' : 'public, max-age=3600' })
      res.end(req.method === 'HEAD' ? undefined : bytes)
    } catch (error) {
      if (!res.headersSent) json(res, error instanceof URIError ? 400 : 500, { message: '服务暂不可用，请稍后重试。' })
      else res.end()
    }
  })
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  const port = Number(process.env.PORT || 4173)
  createWebsiteServer().listen(port, process.env.HOST || '127.0.0.1', () => console.log(`AutoDev website ready at http://${process.env.HOST || '127.0.0.1'}:${port}`))
}

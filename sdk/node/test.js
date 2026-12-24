import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { createServer } from 'node:http'
import { once } from 'node:events'
import { afterEach, beforeEach, test } from 'node:test'
import express from 'express'
import { captureException, captureMessage, expressErrorHandler, flush, init } from './index.js'

let gateway, dsn, received, status

beforeEach(async () => {
  received = []
  status = 202
  gateway = createServer(async (req, res) => {
    let body = ''
    for await (const chunk of req) body += chunk
    received.push({ url: req.url, auth: req.headers.authorization, events: JSON.parse(body).events })
    res.writeHead(status).end('{}')
  }).listen(0, '127.0.0.1')
  await once(gateway, 'listening')
  dsn = `http://tops_key@127.0.0.1:${gateway.address().port}`
})
afterEach(() => { gateway.closeAllConnections(); gateway.close() })

const events = () => received.flatMap((r) => r.events)

test('sends exceptions and messages in one batch', async () => {
  init({ dsn, environment: 'prod', release: '1.2.3' })
  captureException(new TypeError('boom'), { orderId: 7 })
  captureMessage('low stock', 'warning')
  assert.equal(received.length, 0, 'capturing does not wait for the network')
  assert.equal(await flush(), true)
  assert.equal(received.length, 1)
  assert.deepEqual([received[0].url, received[0].auth], ['/v1/events', 'Bearer tops_key'])
  const [error, message] = events()
  assert.deepEqual([error.type, error.message, error.severity], ['TypeError', 'boom', 'error'])
  assert.match(error.stack, /test\.js/)
  assert.deepEqual(error.context, { environment: 'prod', release: '1.2.3', node: process.version, orderId: 7 })
  assert.deepEqual([message.type, message.severity], ['message', 'warning'])
})

test('sends on its own timer', async () => {
  init({ dsn, flushInterval: 20 })
  captureMessage('hi')
  for (let i = 0; i < 100 && !received.length; i++) await new Promise((r) => setTimeout(r, 20))
  assert.equal(events().length, 1)
})

test('odd input never throws', async () => {
  init({ dsn })
  const cycle = {}
  cycle.self = cycle
  const hostile = new Error('x')
  Object.defineProperty(hostile, 'stack', { get() { throw new Error('gotcha') } })
  for (const value of [undefined, null, '', 0, Symbol('s'), 10n, cycle, {}, Object.create(null), hostile]) captureException(value, cycle)
  captureException(new Error('big'), { blob: 'x'.repeat(100_000) })
  captureMessage(undefined)
  await flush()
  assert.ok(events().every((e) => typeof e.message === 'string' && e.message && JSON.stringify(e).length < 25_000))
})

test('a missing or bad dsn turns the SDK off', async (t) => {
  const warn = t.mock.method(console, 'warn', () => {})
  for (const bad of [undefined, '', 'nonsense', 'http://no-key.example']) {
    init({ dsn: bad })
    captureException(new Error('x'))
    assert.equal(await flush(), true)
  }
  assert.equal(warn.mock.callCount(), 4)
})

test('keeps events while the gateway fails and drops what it refuses', async () => {
  init({ dsn })
  status = 503
  captureMessage('keep me')
  assert.equal(await flush(200), false)
  status = 202
  assert.equal(await flush(3000), true)
  assert.equal(received.at(-1).events[0].message, 'keep me')

  status = 400
  captureMessage('refused')
  assert.equal(await flush(), true)
})

test('the queue is bounded', async () => {
  init({ dsn })
  for (let i = 0; i < 1500; i++) captureMessage(`m${i}`)
  await flush(5000)
  assert.equal(events().length, 1000)
  assert.equal(events()[0].message, 'm500')
})

test('Express middleware reports server errors and passes them on', async () => {
  init({ dsn })
  const app = express()
  app.get('/users/:id', () => { throw new Error('db down') })
  app.get('/teapot', () => { throw Object.assign(new Error('short and stout'), { status: 418 }) })
  app.use(expressErrorHandler())
  app.use((err, _req, res, _next) => res.status(err.status ?? 500).send(err.message))
  const server = app.listen(0)
  await once(server, 'listening')
  const get = (path) => fetch(`http://127.0.0.1:${server.address().port}${path}`)
  assert.equal(await (await get('/users/ann@example.com')).text(), 'db down')
  assert.equal((await get('/teapot')).status, 418)
  await flush()
  assert.equal(events().length, 1)
  assert.deepEqual([events()[0].context.method, events()[0].context.route], ['GET', '/users/:id'])
  server.closeAllConnections()
  server.close()
})

test('does not keep the process alive', async () => {
  const code = `import { init, captureMessage } from './index.js'; init({ dsn: 'http://k@127.0.0.1:1' }); captureMessage('x')`
  const child = spawn(process.execPath, ['--input-type=module', '-e', code], { cwd: import.meta.dirname })
  const [exit] = await once(child, 'exit', { signal: AbortSignal.timeout(5000) })
  assert.equal(exit, 0)
})

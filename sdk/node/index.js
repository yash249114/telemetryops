const MAX_QUEUE = 1000 // oldest events go first when the gateway is unreachable
const MAX_BATCH = 100
const MAX_TEXT = 8000
const MAX_CONTEXT = 5000

let client = null

/** Starts sending. Without a valid dsn the SDK stays off and the app runs as before. */
export function init({ dsn, environment, release, flushInterval = 2000 } = {}) {
  clearInterval(client?.timer)
  client = null
  try {
    const url = new URL(dsn)
    const key = decodeURIComponent(url.username)
    if (!key) throw new Error('it has no key')
    const defaults = { environment, release, node: process.version }
    client = { endpoint: `${url.protocol}//${url.host}/v1/events`, key, defaults, queue: [], sending: null, retryAt: 0, failures: 0 }
    client.timer = setInterval(send, flushInterval, client)
    client.timer.unref() // never keeps the app alive
  } catch (err) {
    console.warn(`[telemetryops] disabled, the dsn is not valid: ${err.message}`)
  }
}

export function captureException(error, context, severity = 'error') {
  try {
    const isError = error instanceof Error
    enqueue({
      type: String((isError && error.name) || 'Error'),
      message: isError ? error.message || error.name : text(error),
      stack: isError ? String(error.stack ?? '') : undefined,
      severity,
      context,
    })
  } catch {} // telemetry must never throw into the app
}

export function captureMessage(message, severity = 'info', context) {
  try {
    enqueue({ type: 'message', message: String(message), severity, context })
  } catch {}
}

/** Express error middleware. Add it after the routes; it passes every error on. */
export function expressErrorHandler() {
  return (err, req, _res, next) => {
    const status = err?.status ?? err?.statusCode ?? 500
    // The matched route, not the URL: a URL can hold personal data.
    if (status >= 500) captureException(err, { method: req?.method, route: req?.route?.path })
    next(err)
  }
}

/** Waits until queued events are sent, or the time is up. Call it before the process exits. */
export async function flush(timeout = 2000) {
  const c = client
  if (!c) return true
  const end = Date.now() + timeout
  while (c.queue.length || c.sending) {
    const left = end - Date.now()
    if (left <= 0) return false
    await Promise.race([send(c), new Promise((done) => setTimeout(done, Math.min(left, 50)))])
  }
  return true
}

function text(value) {
  if (typeof value === 'string') return value || 'Unknown error'
  try {
    return JSON.stringify(value) ?? String(value)
  } catch {
    return 'Unknown error'
  }
}

function enqueue(event) {
  if (!client) return
  let context = { ...client.defaults, ...event.context }
  try {
    // Serialized now, so later changes, cycles and huge objects cannot hurt.
    if (JSON.stringify(context).length > MAX_CONTEXT) context = { ...client.defaults, note: 'context was too large' }
    else context = JSON.parse(JSON.stringify(context))
  } catch {
    context = { ...client.defaults, note: 'context could not be serialized' }
  }
  if (client.queue.length >= MAX_QUEUE) client.queue.shift()
  client.queue.push({
    ...event,
    type: event.type.slice(0, 100),
    message: event.message.slice(0, MAX_TEXT) || 'Unknown error',
    stack: event.stack?.slice(0, MAX_TEXT),
    context,
    timestamp: new Date().toISOString(),
  })
}

function send(c) {
  if (c.sending) return c.sending
  if (!c.queue.length || Date.now() < c.retryAt) return Promise.resolve()
  c.sending = post(c, c.queue.splice(0, MAX_BATCH)).finally(() => { c.sending = null })
  return c.sending
}

async function post(c, events) {
  let retry = true
  try {
    const res = await fetch(c.endpoint, {
      method: 'POST',
      headers: { authorization: `Bearer ${c.key}`, 'content-type': 'application/json' },
      body: JSON.stringify({ events }),
      signal: AbortSignal.timeout(5000),
      redirect: 'error',
    })
    await res.arrayBuffer()
    if (res.ok) {
      c.failures = 0
      return
    }
    retry = res.status === 429 || res.status >= 500 // anything else would fail again
  } catch {} // offline; try again later
  if (!retry) return
  c.queue.unshift(...events)
  c.queue.splice(0, c.queue.length - MAX_QUEUE)
  c.retryAt = Date.now() + Math.min(60_000, 1000 * 2 ** c.failures++)
}

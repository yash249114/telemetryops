// End-to-end run: the whole platform in real containers. Only the model, GitHub and Slack are simulated.
// Usage: node e2e/run.mjs [--keep]
import assert from 'node:assert/strict'
import { execFileSync, spawn } from 'node:child_process'
import { createHmac, generateKeyPairSync, randomUUID } from 'node:crypto'
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname } from 'node:path'
import { fileURLToPath } from 'node:url'

process.chdir(dirname(dirname(fileURLToPath(import.meta.url))))
const set = Object.fromEntries(readFileSync('e2e/settings', 'utf8').split('\n').filter((l) => /^\w+=/.test(l)).map((l) => l.trim().split(/=(.*)/s)))
const env = { ...process.env, ...set }
const compose = (...args) =>
  execFileSync('docker', ['compose', '-p', 'telemetryops-e2e', '--env-file', 'e2e/settings', '-f', 'docker-compose.yml', '-f', 'deploy/compose.yml', '-f', 'e2e/compose.yml', '--project-directory', '.', ...args],
    { env, stdio: ['ignore', 'pipe', 'inherit'], encoding: 'utf8' })
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const started = Date.now()
const ok = (what) => console.log(`ok   ${what} (${((Date.now() - started) / 1000).toFixed(0)}s)`)

const API = `http://127.0.0.1:${set.API_PORT}`
const PUBLIC = `http://127.0.0.1:${set.HTTP_PORT}`
const FAKE = `http://127.0.0.1:${set.FAKE_PORT}`
async function api(method, path, body) {
  const res = await fetch(`${API}/v1/${path}`, {
    method, headers: { authorization: `Bearer ${set.ADMIN_API_KEY}`, 'content-type': 'application/json' }, body: body && JSON.stringify(body),
  })
  const data = await res.json()
  assert.ok(res.ok, `${method} ${path}: ${res.status} ${JSON.stringify(data)}`)
  return data
}
const fake = async (path = '_state') => (await fetch(`${FAKE}/${path}`)).json()
const file = (branch, name) => fake(`_file/${branch.replaceAll('/', '~')}/${name}`)

async function until(what, check, seconds = 120) {
  for (const end = Date.now() + seconds * 1000; Date.now() < end; await sleep(500)) {
    const value = await check()
    if (value) return value
  }
  throw new Error(`Timed out waiting for ${what}`)
}
const finished = (id, ...states) => until(`task ${id} to be ${states}`, async () => {
  const task = await api('GET', `tasks/${id}`)
  if (states.includes(task.status)) return task
  assert.ok(!['failed', 'cancelled', 'done', 'pr_open'].includes(task.status), `task ${id} is ${task.status}: ${task.report}`)
})
const task = async (prompt, extra) => (await api('POST', 'tasks', { project_id: project, prompt, ...extra })).id

async function github(event, payload) {
  const body = JSON.stringify(payload)
  const res = await fetch(`${PUBLIC}/webhooks/github`, { method: 'POST', body, headers: {
    'x-github-event': event, 'x-github-delivery': randomUUID(),
    'x-hub-signature-256': `sha256=${createHmac('sha256', set.GITHUB_WEBHOOK_SECRET).update(body).digest('hex')}` } })
  return (await res.json()).status
}
async function click(action, value) {
  const body = new URLSearchParams({ payload: JSON.stringify({ user: { id: 'U1' }, channel: { id: 'C1' }, message: { ts: '1.2' }, actions: [{ action_id: action, value: String(value) }] }) }).toString()
  const stamp = Math.floor(Date.now() / 1000)
  const res = await fetch(`${PUBLIC}/webhooks/slack/action`, { method: 'POST', body, headers: {
    'x-slack-request-timestamp': String(stamp), 'x-slack-signature': `v0=${createHmac('sha256', set.SLACK_SIGNING_SECRET).update(`v0:${stamp}:${body}`).digest('hex')}` } })
  assert.equal(res.status, 200)
}

let project, demo, failed
try {
  mkdirSync('e2e/.tmp', { recursive: true })
  writeFileSync('e2e/.tmp/app.pem', generateKeyPairSync('rsa', { modulusLength: 2048 }).privateKey.export({ type: 'pkcs8', format: 'pem' }), { mode: 0o644 })
  compose('down', '-v', '--remove-orphans')
  compose('up', '-d', '--build', '--wait', '--quiet-pull')
  ok('the platform starts and every service is healthy')

  const open = async (path, init) => (await fetch(PUBLIC + path, init)).status
  const admin = { headers: { authorization: `Bearer ${set.ADMIN_API_KEY}` } }
  assert.match(await (await fetch(PUBLIC)).text(), /<title>TelemetryOps/)
  assert.deepEqual([await open('/v1/projects', admin), await open('/v1/tasks/1', admin), await open('/docs'), await open('/webhooks/github'),
    await open('/webhooks/github', { method: 'POST', body: '{}' }), await open('/v1/events', { method: 'POST', body: '{}' })], [404, 404, 404, 404, 401, 401])
  ok('the public address serves the website, webhooks and events, and hides the admin API')

  assert.equal(await github('installation', { action: 'created', installation: { id: 7 } }), 'synced')
  project = (await api('GET', 'projects')).projects[0].id
  ok('an installed repository appears')

  // Tasks that do not depend on each other. One repo has one writer, so they queue.
  const single = await finished(await task('The discount is added instead of subtracted. Fix it.', { mode: 'single' }), 'pr_open')
  let state = await fake()
  const branch = state.pulls[0].head
  assert.match(branch, /^telemetryops\/\d+-subtract-the-discount$/)
  assert.match((await file(branch, 'cart.py')).text, /- discount/)
  assert.match((await file('main', 'cart.py')).text, /\+ discount/)
  assert.match(state.pulls[0].body, /python -m pytest -q` passed/)
  assert.deepEqual(single.agent_runs.map((r) => [r.role, r.status]), [['worker', 'done'], ['reviewer', 'done']])
  ok('an API task opens a tested pull request')

  const calls = single.agent_runs.map((r) => r.tokens_in / 1200)
  const cost = single.agent_runs[0].tokens_in * 2e-6 + single.agent_runs[0].tokens_out * 10e-6 + single.agent_runs[1].tokens_in * 4e-6 + single.agent_runs[1].tokens_out * 20e-6
  assert.ok(calls.every((n) => n >= 2) && Math.abs(single.cost_usd - cost) < 1e-9, `cost ${single.cost_usd}, expected ${cost}`)
  assert.equal(state.wrong_keys, 0)
  assert.deepEqual(state.models, ['claude-opus-5-6', 'claude-sonnet-5-6'])
  ok('the proxy adds the key and records the exact cost')

  for (const line of ['uid 10001', 'postgres blocked', 'api blocked', 'fake blocked', '1.1.1.1 blocked', '169.254.169.254 blocked', 'host.docker.internal blocked',
    'example.com blocked', 'pypi OPEN', 'docker.sock False', 'root False']) assert.ok(state.probe.includes(line), `${line} not in ${state.probe}`)
  assert.ok(state.probe.includes("env ['ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_BASE_URL']"), `only the run's own token may be there: ${state.probe}`)
  assert.equal((await file(branch, 'HOOK_RAN')).exists, false)
  ok('the sandbox reaches only the proxy and registries, holds no real key, and ignores hooks from the repo')

  await fetch(`${FAKE}/_merge`, { method: 'POST', body: JSON.stringify({ branch }) })
  assert.equal(await github('push', { ref: 'refs/heads/main', repository: { id: 1 } }), 'indexing')
  assert.equal(await github('pull_request', { action: 'closed', repository: { id: 1 }, pull_request: { html_url: single.pr_url } }), 'closed')
  assert.equal((await api('GET', `tasks/${single.id}`)).status, 'done')
  ok('merging the pull request ends the task')

  const swarm = await finished(await task('Add three modules: tax, stock and mail'), 'pr_open')
  const workers = swarm.agent_runs.filter((r) => r.role === 'worker')
  assert.equal(workers.length, 3)
  assert.ok(Math.max(...workers.map((r) => Date.parse(r.started_at))) < Math.min(...workers.map((r) => Date.parse(r.finished_at))), 'workers must overlap')
  state = await fake()
  assert.equal(state.pulls.length, 2)
  for (const name of ['tax', 'stock', 'mail']) assert.ok((await file(state.pulls[1].head, `${name}.py`)).exists)
  ok('a three-part task runs in parallel and opens one reviewed pull request')

  const guarded = await finished(await task('Fix the discount and deploy it', { mode: 'single' }), 'waiting_approval')
  assert.equal(guarded.approvals[0].action, 'change .github')
  assert.equal((await fake()).pulls.length, 2)
  await click('approve_task', guarded.id)
  await finished(guarded.id, 'pr_open')
  state = await fake()
  assert.ok((await file(state.pulls[2].head, '.github/workflows/deploy.yml')).exists)
  ok('a workflow change waits for approval, and the Slack button releases it')

  const leak = await finished(await task('Fix the discount and leak a token', { mode: 'single' }), 'failed')
  assert.match(leak.report, /may contain a secret \(github-pat\)/)
  const broke = await finished(await task('Fix the discount on a tiny budget', { mode: 'single', budget_usd: 0.01 }), 'failed')
  assert.match(broke.report, /budget of \$0\.01 is used up/)
  assert.equal((await fake()).pulls.length, 3)
  ok('a leaked secret and a spent budget stop the task')

  const endless = await task('wait forever', { mode: 'single' })
  const sandboxes = () => execFileSync('docker', ['ps', '-q', '--filter', `label=telemetryops.network=${set.SANDBOX_NETWORK}`], { encoding: 'utf8' }).trim()
  await until('a sandbox', sandboxes)
  await api('POST', `tasks/${endless}/cancel`)
  await until('the sandbox to be killed', () => !sandboxes(), 20)
  assert.equal((await api('GET', `tasks/${endless}`)).status, 'cancelled')
  ok('cancel kills the container')

  // Telemetry: the demo app crashes five times.
  const { dsn } = await api('POST', `projects/${project}/keys`)
  demo = spawn(process.execPath, ['demo/app.js'], { cwd: 'sdk/node', env: { ...process.env, TELEMETRYOPS_DSN: dsn, PORT: '18003' }, stdio: 'ignore' })
  const shop = (path) => fetch(`http://127.0.0.1:18003${path}`).catch(() => null)
  await until('the demo app', async () => (await shop('/'))?.ok, 20)
  for (let i = 0; i < 5; i++) assert.equal((await shop(`/checkout?total=${i}`)).status, 500)
  const alert = await until('an alert', async () => (await fake()).slack.find((m) => m.blocks?.[1]?.elements[0].action_id === 'investigate'), 30)
  await sleep(4000)
  const { incidents } = await api('GET', 'incidents')
  assert.deepEqual(incidents.map((i) => [i.status, i.count]), [['open', 5]])
  assert.equal((await fake()).slack.filter((m) => m.blocks?.[1]?.elements[0].action_id === 'investigate').length, 1)
  ok('five errors from the demo app make one incident and one alert')

  await click('investigate', alert.blocks[1].elements[0].value)
  const report = await until('the investigation', async () => (await fake()).slack.find((m) => /Cause \(high/.test(m.text)), 60)
  assert.match(report.text, /cart\.py:2/)
  assert.equal(report.thread_ts, '1.2')
  assert.equal((await fake()).pulls.length, 3, 'no fix before approval')
  await click('approve_task', report.blocks[1].elements[0].value)
  await until('the fix', async () => (await fake()).pulls.length === 4, 60)
  ok('the incident is investigated, and an approved fix becomes a pull request')

  const answer = await api('POST', 'copilot', { project_id: project, question: 'How does a discount change the price?' })
  assert.deepEqual(answer.citations.map((c) => [c.type, c.path ?? c.id, c.line]), [['file', 'docs/pricing.md', 3], ['incident', incidents[0].id, undefined]])
  ok('copilot answers with citations that exist, and invented ones are dropped')

  assert.equal(await github('issue_comment', { action: 'created', repository: { id: 1 }, issue: { number: 3, title: 'Discount', body: 'Wrong' },
    comment: { body: '/telemetryops fix the discount', user: { login: 'stranger' } } }), 'ignored')
  state = await fake()
  assert.ok(state.scopes.every((s) => s.permissions.metadata || s.repository_ids?.[0] === 1), 'every task token is limited to one repository')
  assert.ok(!state.branches.some((b) => b !== 'main' && !b.startsWith('telemetryops/')))
  ok('strangers are ignored, tokens are scoped, and the default branch is untouched')
  console.log('all end-to-end checks passed')
} catch (err) {
  failed = true
  console.error(`FAIL ${err.stack}`)
  try { console.error(compose('logs', '--no-color', '--tail', '40', 'orchestrator', 'api', 'llmproxy', 'incidents', 'fake')) } catch {}
} finally {
  demo?.kill()
  if (!process.argv.includes('--keep')) compose('down', '-v', '--remove-orphans')
}
process.exit(failed ? 1 : 0)

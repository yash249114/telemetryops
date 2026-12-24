<p align="center">
  <img src="assets/banner.svg" alt="TelemetryOps: from stack trace to pull request. A ringed planet in space, and a signal that travels from error to incident, cause, approval and pull request." width="100%">
</p>

<p align="center">
  <a href="https://github.com/yash249114/telemetryops/actions/workflows/ci.yml"><img src="https://github.com/yash249114/telemetryops/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI status on main"></a>
  <img src="https://img.shields.io/badge/Python-3.12-ff8442?labelColor=0a0d12" alt="Python 3.12">
  <img src="https://img.shields.io/badge/Go-1.26-ff8442?labelColor=0a0d12" alt="Go 1.26">
  <img src="https://img.shields.io/badge/Node.js-22-ff8442?labelColor=0a0d12" alt="Node.js 22">
  <img src="https://img.shields.io/badge/PostgreSQL-16-ff8442?labelColor=0a0d12" alt="PostgreSQL 16">
  <img src="https://img.shields.io/badge/Docker-Compose-ff8442?labelColor=0a0d12" alt="Docker Compose">
</p>

<p align="center">
  <a href="#start-it">Start it</a> &nbsp;|&nbsp;
  <a href="#how-a-crash-becomes-a-pull-request">How it works</a> &nbsp;|&nbsp;
  <a href="#what-the-agent-cannot-do">Safety</a> &nbsp;|&nbsp;
  <a href="#host-it">Host it</a> &nbsp;|&nbsp;
  <a href="#api">API</a> &nbsp;|&nbsp;
  <a href="#tests">Tests</a>
</p>

TelemetryOps is an AIOps platform and a coding agent in one Docker Compose stack. Your app sends its errors. Five of the same kind within five minutes become one incident and one Slack alert. An agent then looks for the cause in your own code, cites the lines, and waits. When you approve, it writes the fix, runs your tests in a sandbox, has a second agent review the diff, and opens a pull request.

You can also hand it work directly, from a GitHub comment, a Slack command or the API.

## See it run

<p align="center">
  <img src="assets/e2e.svg" alt="Output of the end-to-end run. Fifteen checks pass, from starting the platform to an approved fix." width="100%">
</p>

This is the output of `node e2e/run.mjs`. The containers, the database, the git pushes and the agent runtime are real. The model, GitHub and Slack are simulated, so it needs no account and costs nothing.

## How a crash becomes a pull request

```mermaid
flowchart LR
  app([Your app]) -->|errors| gateway
  gateway --> db[(Postgres)]
  db --> incidents[incident engine]
  incidents -->|one alert| slack([Slack])
  slack -->|Investigate, Approve| api
  github([GitHub]) -->|comments, failed CI| api
  api -->|task| db
  db --> orchestrator
  orchestrator -->|starts| sandbox
  sandbox -->|only way out| llmproxy
  llmproxy --> model([Claude API])
  sandbox -->|patch| orchestrator
  orchestrator -->|pull request| github

  classDef hot fill:#ff8442,stroke:#ff8442,color:#160a03
  classDef part fill:#141a22,stroke:#4a5868,color:#eaf0f6
  classDef out fill:#050609,stroke:#8fb8e8,color:#eaf0f6
  class sandbox hot
  class gateway,db,incidents,api,orchestrator,llmproxy part
  class app,slack,github,model out
```

| Part | Written in | Job |
|---|---|---|
| [`services/gateway`](services/gateway) | Go | Takes event batches from the SDK, checks the key, limits the rate |
| [`services/incidents`](services/incidents) | Go | Groups errors by fingerprint, opens and resolves incidents, sends the alert |
| [`services/api`](services/api) | Python | REST API, plus signed webhooks from GitHub and Slack |
| [`services/orchestrator`](services/orchestrator) | Python | Runs the agents, tests and scans the result, publishes the pull request |
| [`services/llmproxy`](services/llmproxy) | Go | Holds the model key, enforces budgets, blocks everything else |
| [`sandbox`](sandbox) | Python | The container each agent works in, with the Claude Agent SDK |
| [`sdk/node`](sdk/node) | JavaScript | Reports errors from Node.js apps, without dependencies |
| [`web`](web) | JavaScript | The animated website |

### One agent or a swarm

A planner reads the task first. A clear fix goes to one agent. Work that splits goes to several, up to `MAX_AGENTS` at a time, and no two of them may touch the same file. The orchestrator merges their patches in dependency order. Then the full test suite runs in a fresh sandbox, and a reviewer that has not seen the earlier work reads the diff. A failure goes back to the agent that owns it, twice at most.

## What the agent cannot do

| It cannot | Because |
|---|---|
| Read a real key | The proxy adds the model key outside the sandbox. The agent has a token for its own run only, which ends with the run. |
| Reach your network | The sandbox network has no route out. The proxy lets through the model and the npm, PyPI and Go registries. |
| Push code | A separate publisher pushes the branch. It never pushes to the default branch. |
| Leak a secret in a pull request | gitleaks scans every diff, and a finding stops the task. |
| Spend past the budget | The proxy reserves the worst case before each request. The default is $2 per task. |
| Change risky files alone | `.github/`, deploy and infrastructure files, migrations, dependencies and more than 10 deletions wait for your approval. |
| Follow hooks from your repo | Claude settings, hooks and MCP servers from the repo are not loaded, and its text is treated as data. |

Two limits to know. The orchestrator mounts the Docker socket, which is root on the host, so give the stack a machine of its own. Package registries also accept uploads, so the sandbox limits where data can go but does not make a leak impossible. [`docs/decisions.md`](docs/decisions.md) has the reasoning.

## Start it

You need Docker Engine 28 or newer, with Compose.

1. Copy `.env.example` to `.env`. Set `POSTGRES_PASSWORD` and `ADMIN_API_KEY` to long random values, with letters and digits only.
2. Start everything:
   ```sh
   docker compose up -d --build --wait
   ```
3. Check it:
   ```sh
   curl http://127.0.0.1:8000/healthz
   ```

The stack now runs, but the agents need two more things:

- **GitHub**: follow [`docs/github-app.md`](docs/github-app.md) and install the app on the repos you choose.
- **A model**: set `ANTHROPIC_API_KEY`, `MODEL_PLANNER`, `MODEL_WORKER` and `MODEL_REVIEWER`. Pick ids from [`prices.json`](services/llmproxy/prices.json). Some models, Claude Opus 5.6 among them, need 30-day data retention on your Anthropic account.

Slack is optional: [`docs/slack-app.md`](docs/slack-app.md).

If port 5432 is taken, set `POSTGRES_PORT`.

## Host it

One command sets up an Ubuntu server on Oracle Cloud, Google Cloud or anywhere else, with automatic HTTPS:

```sh
sudo deploy/setup.sh ops.example.com
```

Only the website, the signed webhooks and the event intake are public. [`docs/hosting.md`](docs/hosting.md) covers the server, the domain, backups and updates.

## Give it work

**From GitHub**, on an issue or a pull request, if your login is in `GITHUB_ALLOWED_USERS`:

```
/telemetryops fix the failing checkout test
```

**From Slack**, if your member id is in `SLACK_ALLOWED_USERS`:

```
/telemetryops acme/shop fix the failing checkout test
```

**From the API**:

```sh
curl http://127.0.0.1:8000/v1/tasks \
  -H "Authorization: Bearer $ADMIN_API_KEY" -H "Content-Type: application/json" \
  -d '{"project_id": 1, "prompt": "fix the failing checkout test"}'
```

A failed workflow on the default branch starts a repair by itself.

## Send errors from your app

`POST /v1/projects/{id}/keys` returns a DSN. Add it to an Express app:

```js
import { expressErrorHandler, init } from '@telemetryops/node'

init({ dsn: process.env.TELEMETRYOPS_DSN, environment: 'production' })
app.use(expressErrorHandler()) // after your routes
```

The package is not on npm. Install it from your clone with `npm install <path to this repo>/sdk/node`. To watch it work, run `npm install` and `npm run demo` in `sdk/node` with `TELEMETRYOPS_DSN` set, then open `/checkout?total=0` five times.

## API

Every `/v1` route takes `Authorization: Bearer <ADMIN_API_KEY>`.

| Route | What it does |
|---|---|
| `POST /v1/tasks` | Start a task. Optional: `mode` (`auto`, `single`, `swarm`) and `budget_usd` |
| `GET /v1/tasks/{id}` | Status, agent runs, cost, approvals and the pull request |
| `POST /v1/tasks/{id}/approve` | Release a task that waits for you |
| `POST /v1/tasks/{id}/cancel` | Stop a task and kill its containers |
| `GET /v1/incidents` | List incidents |
| `POST /v1/incidents/{id}/investigate` | Look for the cause |
| `POST /v1/copilot` | Ask about a project. Answers cite files and incidents, and citations that do not match are dropped |
| `GET /v1/projects` | List the installed repos |
| `PATCH /v1/projects/{id}` | Set the test and lint commands |
| `POST /v1/projects/{id}/keys` | Create a DSN |
| `DELETE /v1/keys/{id}` | Revoke it |

## Tests

```sh
docker compose run --rm --build api-test   # or db, orchestrator, gateway, incidents, llmproxy
cd sdk/node && npm ci && npm test
node e2e/run.mjs                           # needs Node.js 22 and npm ci in sdk/node
```

CI runs all of them on every pull request, including the end-to-end run.

**Not tested yet:** a real GitHub App, a real Slack workspace and a real model. Those need the owner's accounts. Until then, expect to adjust prompts once a real model does the work.

## Website

```sh
cd web && npm ci && npm run dev
```

GitHub cannot run scripts or hover effects, so this page only has animated SVGs. The website has the moving star field and the incident demo you can click.

## More

- [`plan.md`](plan.md): the full specification
- [`docs/hosting.md`](docs/hosting.md): run it on Oracle Cloud or Google Cloud
- [`docs/decisions.md`](docs/decisions.md): every decision and its reason

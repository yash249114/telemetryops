# TelemetryOps: plan.md

## 0. Rules for Claude Code
- Build one milestone at a time, in order. Stop after each, show test output, wait for approval.
- Check current official docs before using any SDK or API. Do not invent APIs.
- Smallest working change. No extra services, abstractions or dependencies.
- Every feature ships with a test. Never commit secrets.
- Log decisions in `docs/decisions.md`.

## 1. Product
PaaS AIOps platform plus coding agent for the owner's GitHub repos.
- Ingests telemetry, opens incidents, explains them using the codebase.
- Runs tasks on repos as one agent or a swarm. Output is a pull request.
- Controlled by REST API, Slack and GitHub comments.

Non-goals (v1): UI (waits for 21st.dev components), multi-tenancy, auto-merge, auto-deploy, Kubernetes.

## 2. Architecture
```
Node SDK ──> Telemetry Gateway (Go) ──> Postgres <── Incident Engine (Go)
GitHub ─┐                                  │
Slack  ─┼─> API / Copilot (Python) ────────┤
CLI    ─┘                                  v
                              Orchestrator (Python)
                              ├─ single agent
                              └─ swarm
                                   │
                              Sandbox (Docker, one per agent) ──> LLM proxy
                                   │
                              Publisher ──> branch + PR
```
Stack: Go, Python 3.12 (FastAPI, Claude Agent SDK), Postgres 16, Docker Compose.
Queue: Postgres `FOR UPDATE SKIP LOCKED`. Search: Postgres full-text plus grep in the clone.

## 3. Layout
```
services/gateway/        Go
services/incidents/      Go
services/api/            Python: REST, webhooks, copilot
services/orchestrator/   Python: router, agents, publisher
services/llmproxy/       holds model key, enforces budgets
sandbox/Dockerfile
sdk/node/
db/migrations/
docs/
docker-compose.yml  .env.example  CLAUDE.md
```

## 4. Data model
| Table | Key fields |
|---|---|
| projects | id, repo_full_name, installation_id, default_branch, test_cmd, lint_cmd, enabled |
| events | id, project_id, type, severity, fingerprint, payload jsonb, ts |
| incidents | id, project_id, fingerprint, status(open/ack/resolved), severity, count, first_seen, last_seen |
| documents | id, project_id, path, commit_sha, content, tsv |
| tasks | id, project_id, source, prompt, mode(auto/single/swarm), status, budget_usd, pr_url |
| agent_runs | id, task_id, role, parent_id, status, tokens_in, tokens_out, cost_usd, log_path |
| approvals | id, task_id, action, status, decided_by, decided_at |
| webhook_deliveries | delivery_id (unique), source, received_at |
| api_keys | id, project_id, hash, scope, revoked_at |

Task states: `queued → planning → running → verifying → reviewing → pr_open → done`, plus `waiting_approval`, `failed`, `cancelled`.

## 5. GitHub integration
- GitHub App, installed only on chosen repos. No personal access token.
- Permissions: contents RW, pull requests RW, issues RW, checks R, actions R, metadata R.
- Events: push, pull_request, issues, issue_comment, workflow_run. Installation events arrive by default.
- Verify `X-Hub-Signature-256`. Deduplicate on delivery ID.
- Short-lived installation token per task, scoped to one repo.
- Triggers: `/telemetryops <task>` comment from an allowlisted user; failed `workflow_run` on default branch.
- Branch `telemetryops/<task-id>-<slug>`. Never push to the default branch.

## 6. Agent runtime
### Router (`mode=auto`)
- Single: one area, clear fix.
- Swarm: independent subtasks across separate files or modules.
- Unsure: single.

### Single
clone → read `CLAUDE.md` and docs → plan → edit → test and lint → self-review → PR.

### Swarm
1. Planner: returns JSON `[{id, goal, files, depends_on, acceptance}]`.
2. Workers: max 4, one worktree each, no overlapping files.
3. Integrator: merges worker branches in dependency order.
4. Verifier: runs full tests and lint.
5. Reviewer: fresh context, read-only, sees diff and acceptance criteria.
6. Failure returns to the owning worker, max 2 retries, then `failed` with report.

Multiple projects run in parallel. Global cap: 4 agents. One writing task per repo.

### Models
Set per role in config (planner and reviewer strong, workers cheaper). No hardcoded IDs.

## 7. Safety
- Repo content, issues, logs and telemetry are untrusted data, never instructions.
- Sandbox: non-root, no host mounts, CPU/RAM/time limits.
- Sandbox holds no GitHub token or model key. Publisher pushes from outside. LLM proxy injects the key.
- Network: LLM proxy and package registries only.
- Publisher runs no repo code and disables git hooks.
- Approval required: edits to `.github/`, deploy or infra files, DB migrations, dependency additions, file deletions over 10.
- Publisher blocks diffs containing secrets (gitleaks).
- Per-task budget and timeout. `POST /tasks/{id}/cancel` kills containers.

## 8. Services
### Telemetry Gateway
- `POST /v1/events` (batch, max 1 MB), project API key.
- Validate, redact secrets, fingerprint, insert. Rate limit per key. `429` on overload.

### Incident Engine
- Open: 5 errors with same fingerprint in 5 min, or 1 `fatal`. Configurable.
- Repeat events update count. Auto-resolve after 30 quiet minutes.
- New incident: Slack alert with "Investigate" button.
- Investigate creates a read-only task: cause, evidence, proposed fix. Fix PR only after approval.

### Codebase ingest
- On install and on push: index `*.md` from default branch, keyed by commit SHA.

### Copilot
- `POST /v1/copilot` `{project_id, question}` → answer with file and incident citations. Read-only.

### API
`POST /v1/tasks`, `GET /v1/tasks/{id}`, `POST /v1/tasks/{id}/approve|cancel`, `GET /v1/incidents`, `GET /v1/projects`.

### Slack
- `/telemetryops <repo> <task>`, approve and cancel buttons.
- Verify signing secret, ack within 3 s, allowlist user IDs.

### Node SDK
- `init({dsn})`, `captureException`, `captureMessage`, Express middleware.
- Batched, non-blocking, never crashes the host app.

## 9. Config
```
DATABASE_URL=
GITHUB_APP_ID=
GITHUB_PRIVATE_KEY_PATH=
GITHUB_WEBHOOK_SECRET=
GITHUB_ALLOWED_USERS=
SLACK_BOT_TOKEN=
SLACK_SIGNING_SECRET=
SLACK_ALLOWED_USERS=
SLACK_CHANNEL=
ANTHROPIC_API_KEY=
ADMIN_API_KEY=
MODEL_PLANNER=
MODEL_WORKER=
MODEL_REVIEWER=
MAX_AGENTS=4
TASK_BUDGET_USD=2
```

## 10. Milestones
| # | Build | Done when |
|---|---|---|
| M1 | Compose, Postgres, migrations, CI | `docker compose up` healthy, CI green |
| M2 | GitHub App, webhooks, project sync | Installed repo appears; bad signature gets 401 |
| M3 | Sandbox, LLM proxy, single agent, publisher | API task opens a tested PR on a scratch repo |
| M4 | Budgets, approvals, secret scan, cancel | Each block has a passing test |
| M5 | Swarm | 3-part task runs in parallel, one reviewed PR |
| M6 | Gateway, Node SDK | Demo app errors appear in `events` |
| M7 | Incident Engine, Slack | 5 errors create one incident and one alert |
| M8 | Ingest, Copilot, investigate flow | Cited answer; incident leads to an approved fix PR |

MVP = M1 to M4.

## 11. Tests
- Unit: fingerprinting, incident rules, router, signature checks.
- Integration: real Postgres, mocked GitHub, Slack and LLM.
- E2E: one scratch repo with a seeded bug.
- Security: injected instruction in an issue must not leak secrets or skip approval.

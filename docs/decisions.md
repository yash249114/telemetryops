# Decisions

## 2026-12-24: Public website in `web/`
- The owner asked for a website, so `web/` is added next to the planned services. The v1 non-goal still covers the product UI (dashboard).
- Vite, vanilla JS and hand-written WebGL2 shaders. GSAP is the only runtime library; fonts and icons are self-hosted.
- The background is rendered live instead of played from a video file. It reacts to scroll and pointer, and there is no video to download.
- All claims come from `plan.md`. The page says TelemetryOps is in development and shows no customers, metrics or quotes.
- The incident demo runs the rules from section 8 in the browser (`web/src/incident.js`, tested with `npm test`).

## 2026-12-24: Milestone 1
- Migrations are plain SQL applied by `db/migrate.sh` with `psql`, one transaction per file. No migration tool or extra image.
- `docker-compose.yml` has only Postgres and the migration step. Each service joins in the milestone that builds it.
- Postgres listens on `127.0.0.1` only and needs a password from `.env`.
- `POSTGRES_PASSWORD` and `POSTGRES_PORT` are added to the config in plan section 9, and `tasks.created_at` to the data model in section 4.
- The database enforces one active incident per error, unique webhook deliveries, valid task states and positive budgets.
- "One writing task per repo" is not enforced yet. It belongs with the orchestrator in M3.

## 2026-12-24: No pause control on the website
- The owner asked for the background to run at all times, so the "Pause motion" button is removed.
- Visitors whose system asks for reduced motion still get a still background.

## 2026-12-24: Product name
- The owner chose the name TelemetryOps. The comment command is `/telemetryops` and branches start with `telemetryops/`.

## 2026-12-24: Milestone 2
- Any installation event reloads the installation's full repository list from GitHub, so a late or out-of-order event cannot leave the wrong state.
- The delivery id and the changes share one transaction. A failed sync answers 502 and can be redelivered from the app's page.
- `projects.github_id` is added, because repository names change and ids do not. `enabled` means "installed right now".
- Sync tokens ask for metadata read access only.
- The API starts without GitHub settings, and the webhook answers 503 until they are set.
- `issue_comment`, `workflow_run` and the other events are verified and ignored until the milestone that uses them.

## 2026-12-24: Milestones 3 to 8 in one go
- The owner asked for the rest of the project without a stop after each milestone.

### Sandbox and model proxy
- The proxy is Go, because it streams, tunnels and needs one dependency. It accepts one token per agent run, forces the run's model, and refuses server-side tools and remote MCP servers, which could carry data out.
- A budget is enforced before each request: the worst case is held, so parallel agents cannot overspend together. A model without a price in `services/llmproxy/prices.json` is refused.
- Sandboxes share one internal Docker network without a host address. The proxy is the only other machine on it, and it tunnels to npm, PyPI and Go registries only. A registry accepts uploads, so this limits where data can go but does not make it impossible.
- The agent runs with all permissions inside its container, because the container is the boundary. Settings, hooks and MCP servers from the repo are not loaded.
- The run's own token is visible to code in the sandbox. It buys model calls within the task's budget and dies with the run. Claude Code's environment scrubbing needs bubblewrap, which these containers do not allow.
- The orchestrator mounts the Docker socket, which is root on the host. It therefore never runs repo code: git hooks are off, and patches are applied as data.

### Tasks
- Every agent run starts in a fresh sandbox with the current state of the change. A retry gets the failure as text instead of an old conversation.
- "One worktree each" became one sandbox and one copy each. Workers return patches, and the orchestrator applies them in a trusted clone.
- A single task uses the same independent reviewer as a swarm instead of a self-review only.
- An approval belongs to the stored patch. Publishing uses exactly that patch, and no agent runs in between.
- Any change to a lock file or a manifest other than `package.json` counts as a dependency change. For `package.json`, only dependency fields and install scripts count.
- A task gets one more try after a restart of the orchestrator, then it fails.
- A failed workflow starts at most one repair at a time, so a bad fix cannot loop.

### Telemetry
- An event's time is its arrival time, so a wrong clock on the sender cannot hide or fake an incident.
- The incident engine is plain SQL on a three-second tick. A unique index and row locks make parallel engines safe.
- Alerts go to `SLACK_CHANNEL`, which is added to the config in plan section 9.
- The SDK does not catch uncaught exceptions, because that would change how the host app exits.

### Copilot and investigations
- Both are read-only tasks in a sandbox, so they share the queue, the budget and the clone to search in. `POST /v1/copilot` waits up to 100 seconds and then answers 202 with the task id.
- Citations are checked against the files. One that does not match is dropped, and `grounded` is false when none is left.

### API additions
- `PATCH /v1/projects/{id}` sets the test and lint commands. `POST /v1/projects/{id}/keys` and `DELETE /v1/keys/{id}` manage ingest keys. `POST /v1/incidents/{id}/investigate` does what the Slack button does.

### Tests
- The end-to-end run uses the real agent runtime in real sandboxes. The model, GitHub and Slack are simulated, so it costs nothing and needs no account.

## 2026-12-24: Hosting
- One server with Compose, because the orchestrator starts sandboxes through the local Docker engine. Managed container services such as Cloud Run do not offer that.
- Caddy is the only public entrance. The admin API stays on the server's loopback address, so its single key is never exposed to the internet.
- The server belongs to TelemetryOps alone, because Docker access is root there.
- The end-to-end run goes through Caddy, on Intel and on Arm. A second CI job runs the setup script, a backup and a restore.

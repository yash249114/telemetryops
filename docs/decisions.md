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

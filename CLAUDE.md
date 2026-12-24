# TelemetryOps
`plan.md` is the source of truth. All eight milestones are built. Log decisions in `docs/decisions.md`.

- Start: copy `.env.example` to `.env`, set `POSTGRES_PASSWORD`, run `docker compose up -d --build`.
- Tests: `docker compose run --rm --build <suite>-test`, with suite `db`, `api`, `orchestrator`, `gateway`, `incidents` or `llmproxy`.
- SDK tests: `npm test` in `sdk/node`.
- End to end: `node e2e/run.mjs`. Real containers; the model, GitHub and Slack are simulated in `e2e/fake`. `--keep` leaves it running.
- Hosting: `docs/hosting.md`, `deploy/`. Keep the admin API out of `deploy/Caddyfile`.
- Setup guides: `docs/github-app.md`, `docs/slack-app.md`
- Schema change: add the next `db/migrations/NNNN_name.sql`. Never edit an applied one.
- `services/api/app/github.py` is shared: the orchestrator's image copies it.
- Website: `web/`, with `npm test` and `npm run build`.

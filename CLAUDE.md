# TelemetryOps
`plan.md` is the source of truth. Build one milestone at a time, show test output, then wait for approval. Log decisions in `docs/decisions.md`.

- Start: copy `.env.example` to `.env`, set `POSTGRES_PASSWORD`, run `docker compose up -d`.
- Database tests: `docker compose run --rm db-test`
- Schema change: add the next `db/migrations/NNNN_name.sql`. Never edit an applied one.
- Website: `web/`, with `npm test` and `npm run build`.

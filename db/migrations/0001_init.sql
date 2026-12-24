CREATE TABLE projects (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  repo_full_name text NOT NULL,
  installation_id bigint NOT NULL,
  default_branch text NOT NULL,
  test_cmd text,
  lint_cmd text,
  enabled boolean NOT NULL DEFAULT true
);
-- GitHub repo names are case-insensitive.
CREATE UNIQUE INDEX projects_repo_key ON projects (lower(repo_full_name));

CREATE TABLE events (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  project_id bigint NOT NULL REFERENCES projects ON DELETE CASCADE,
  type text NOT NULL,
  severity text NOT NULL CHECK (severity IN ('debug', 'info', 'warning', 'error', 'fatal')),
  fingerprint text NOT NULL,
  payload jsonb NOT NULL,
  ts timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX events_fingerprint_idx ON events (project_id, fingerprint, ts);

CREATE TABLE incidents (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  project_id bigint NOT NULL REFERENCES projects ON DELETE CASCADE,
  fingerprint text NOT NULL,
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'ack', 'resolved')),
  severity text NOT NULL CHECK (severity IN ('error', 'fatal')),
  count integer NOT NULL DEFAULT 1 CHECK (count > 0),
  first_seen timestamptz NOT NULL,
  last_seen timestamptz NOT NULL,
  CHECK (last_seen >= first_seen)
);
-- Concurrent engines cannot open two incidents for the same error.
CREATE UNIQUE INDEX incidents_active_key ON incidents (project_id, fingerprint) WHERE status <> 'resolved';

CREATE TABLE documents (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  project_id bigint NOT NULL REFERENCES projects ON DELETE CASCADE,
  path text NOT NULL,
  commit_sha text NOT NULL,
  content text NOT NULL,
  tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', content)) STORED,
  UNIQUE (project_id, commit_sha, path)
);
CREATE INDEX documents_tsv_idx ON documents USING gin (tsv);

CREATE TABLE tasks (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  project_id bigint NOT NULL REFERENCES projects ON DELETE CASCADE,
  source text NOT NULL,
  prompt text NOT NULL,
  mode text NOT NULL DEFAULT 'auto' CHECK (mode IN ('auto', 'single', 'swarm')),
  status text NOT NULL DEFAULT 'queued' CHECK (status IN (
    'queued', 'planning', 'running', 'verifying', 'reviewing', 'pr_open', 'done',
    'waiting_approval', 'failed', 'cancelled')),
  budget_usd numeric(10, 4) NOT NULL CHECK (budget_usd > 0),
  pr_url text,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX tasks_queue_idx ON tasks (id) WHERE status = 'queued';

CREATE TABLE agent_runs (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  task_id bigint NOT NULL REFERENCES tasks ON DELETE CASCADE,
  role text NOT NULL,
  parent_id bigint REFERENCES agent_runs ON DELETE CASCADE,
  status text NOT NULL,
  tokens_in bigint NOT NULL DEFAULT 0 CHECK (tokens_in >= 0),
  tokens_out bigint NOT NULL DEFAULT 0 CHECK (tokens_out >= 0),
  cost_usd numeric(12, 6) NOT NULL DEFAULT 0 CHECK (cost_usd >= 0),
  log_path text
);
CREATE INDEX agent_runs_task_idx ON agent_runs (task_id);

CREATE TABLE approvals (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  task_id bigint NOT NULL REFERENCES tasks ON DELETE CASCADE,
  action text NOT NULL,
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected')),
  decided_by text,
  decided_at timestamptz,
  CHECK (status = 'pending' OR (decided_by IS NOT NULL AND decided_at IS NOT NULL))
);
CREATE INDEX approvals_task_idx ON approvals (task_id);

CREATE TABLE webhook_deliveries (
  delivery_id text PRIMARY KEY,
  source text NOT NULL,
  received_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE api_keys (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  project_id bigint NOT NULL REFERENCES projects ON DELETE CASCADE,
  hash text NOT NULL UNIQUE,
  scope text NOT NULL,
  revoked_at timestamptz
);

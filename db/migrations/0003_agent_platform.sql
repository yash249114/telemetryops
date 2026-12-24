ALTER TABLE projects ADD COLUMN docs_stale boolean NOT NULL DEFAULT true;

ALTER TABLE incidents
  ADD COLUMN title text NOT NULL DEFAULT '',
  ADD COLUMN alerted_at timestamptz;

ALTER TABLE tasks
  ADD COLUMN kind text NOT NULL DEFAULT 'change' CHECK (kind IN ('change', 'investigate', 'question')),
  ADD COLUMN incident_id bigint REFERENCES incidents ON DELETE SET NULL,
  ADD COLUMN context jsonb NOT NULL DEFAULT '{}',   -- untrusted data the prompt refers to
  ADD COLUMN reply_to jsonb,                        -- Slack channel or GitHub issue that asked
  ADD COLUMN attempts integer NOT NULL DEFAULT 0,
  ADD COLUMN base_sha text,
  ADD COLUMN patch bytea,                           -- finished change; approval applies to exactly this
  ADD COLUMN result jsonb,
  ADD COLUMN report text,
  ADD COLUMN finished_at timestamptz;

-- One writing task per repo. A task waiting for approval has finished writing.
CREATE UNIQUE INDEX tasks_one_writer_key ON tasks (project_id)
  WHERE kind = 'change' AND status IN ('planning', 'running', 'verifying', 'reviewing');

ALTER TABLE agent_runs
  ADD COLUMN model text,
  ADD COLUMN token_hash text UNIQUE,
  ADD COLUMN started_at timestamptz NOT NULL DEFAULT now(),
  ADD COLUMN finished_at timestamptz;

ALTER TABLE approvals ADD COLUMN detail text NOT NULL DEFAULT '';
CREATE UNIQUE INDEX approvals_pending_key ON approvals (task_id, action) WHERE status = 'pending';

-- The incident engine scans recent errors only.
CREATE INDEX events_recent_errors_idx ON events (ts) WHERE severity IN ('error', 'fatal');

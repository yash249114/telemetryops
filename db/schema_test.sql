BEGIN;
CREATE FUNCTION pg_temp.rejects(label text, stmt text, expected text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  BEGIN
    EXECUTE stmt;
  EXCEPTION WHEN others THEN
    IF SQLSTATE <> expected THEN RAISE EXCEPTION '%: expected %, got % %', label, expected, SQLSTATE, SQLERRM; END IF;
    RAISE NOTICE '%', label;
    RETURN;
  END;
  RAISE EXCEPTION '%: statement was accepted', label;
END $$;

DO $$
DECLARE p bigint; t bigint; found int;
BEGIN
  INSERT INTO projects (github_id, repo_full_name, installation_id, default_branch) VALUES (1, 'acme/shop', 1, 'main') RETURNING id INTO p;
  INSERT INTO tasks (project_id, source, prompt, budget_usd) VALUES (p, 'api', 'fix it', 2) RETURNING id INTO t;
  INSERT INTO incidents (project_id, fingerprint, severity, first_seen, last_seen) VALUES (p, 'f1', 'error', now(), now());
  INSERT INTO webhook_deliveries (delivery_id, source) VALUES ('d1', 'github');

  PERFORM pg_temp.rejects('same repo in other letter case is rejected',
    'INSERT INTO projects (github_id, repo_full_name, installation_id, default_branch) VALUES (2, ''Acme/Shop'', 1, ''main'')', '23505');
  PERFORM pg_temp.rejects('second active incident for one error is rejected',
    format('INSERT INTO incidents (project_id, fingerprint, severity, first_seen, last_seen) VALUES (%s, ''f1'', ''error'', now(), now())', p), '23505');
  PERFORM pg_temp.rejects('repeated webhook delivery is rejected',
    'INSERT INTO webhook_deliveries (delivery_id, source) VALUES (''d1'', ''github'')', '23505');
  UPDATE tasks SET status = 'running' WHERE id = t;
  PERFORM pg_temp.rejects('one writing task per repo',
    format('INSERT INTO tasks (project_id, source, prompt, budget_usd, status) VALUES (%s, ''api'', ''x'', 2, ''planning'')', p), '23505');
  INSERT INTO tasks (project_id, source, prompt, budget_usd, status, kind) VALUES (p, 'api', 'read-only tasks run beside it', 2, 'running', 'question');
  PERFORM pg_temp.rejects('unknown task status is rejected',
    format('UPDATE tasks SET status = ''merged'' WHERE id = %s', t), '23514');
  PERFORM pg_temp.rejects('task without a positive budget is rejected',
    format('UPDATE tasks SET budget_usd = 0 WHERE id = %s', t), '23514');
  PERFORM pg_temp.rejects('approval without a decider is rejected',
    format('INSERT INTO approvals (task_id, action, status) VALUES (%s, ''edit .github/'', ''approved'')', t), '23514');

  UPDATE incidents SET status = 'resolved' WHERE fingerprint = 'f1';
  INSERT INTO incidents (project_id, fingerprint, severity, first_seen, last_seen) VALUES (p, 'f1', 'error', now(), now());
  RAISE NOTICE 'error can reopen as a new incident after resolve';

  INSERT INTO documents (project_id, path, commit_sha, content) VALUES (p, 'docs/a.md', 'abc', 'Payments retry twice before failing');
  SELECT count(*) INTO found FROM documents WHERE tsv @@ websearch_to_tsquery('english', 'payment retries');
  ASSERT found = 1, 'full-text search finds the document';
  RAISE NOTICE 'full-text search finds a document';

  DELETE FROM projects WHERE id = p;
  SELECT count(*) INTO found FROM tasks WHERE id = t;
  ASSERT found = 0, 'deleting a project removes its tasks';
  RAISE NOTICE 'deleting a project removes its data';
  RAISE NOTICE 'all schema rules hold';
END $$;
ROLLBACK;

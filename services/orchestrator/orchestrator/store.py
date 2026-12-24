"""Every task state change goes through here."""

import hashlib
import secrets

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from .errors import TaskCancelled

ACTIVE = "('planning', 'running', 'verifying', 'reviewing')"


class Store:
    def __init__(self, url: str):
        self.pool = AsyncConnectionPool(url, open=False, kwargs={"row_factory": dict_row}, max_size=10)

    async def rows(self, sql: str, *args) -> list[dict]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(sql, args)
            return await cur.fetchall() if cur.description else []

    async def row(self, sql: str, *args) -> dict | None:
        return next(iter(await self.rows(sql, *args)), None)

    async def recover(self) -> None:
        """After a restart no agent is alive. Each task gets one more try."""
        await self.rows("UPDATE agent_runs SET status = 'interrupted', finished_at = now() WHERE finished_at IS NULL")
        await self.rows(
            f"""UPDATE tasks SET
                  status = CASE WHEN attempts < 2 THEN 'queued' ELSE 'failed' END,
                  finished_at = CASE WHEN attempts < 2 THEN NULL ELSE now() END,
                  report = CASE WHEN attempts < 2 THEN report ELSE 'The orchestrator restarted twice during this task.' END
                WHERE status IN {ACTIVE}"""
        )

    async def claim(self) -> dict | None:
        """Takes the oldest task that may run now. Questions go first, and a repo has one writer."""
        return await self.row(
            f"""UPDATE tasks t SET attempts = attempts + 1, status = CASE
                    WHEN patch IS NOT NULL THEN 'reviewing'
                    WHEN kind = 'change' AND mode <> 'single' THEN 'planning'
                    ELSE 'running' END
                FROM projects p
                WHERE p.id = t.project_id AND t.id = (
                  SELECT q.id FROM tasks q JOIN projects ON projects.id = q.project_id AND projects.enabled
                  WHERE q.status = 'queued' AND (q.kind <> 'change' OR NOT EXISTS (
                    SELECT 1 FROM tasks w WHERE w.project_id = q.project_id AND w.kind = 'change' AND w.status IN {ACTIVE}))
                  ORDER BY q.kind = 'question' DESC, q.id
                  FOR UPDATE OF q SKIP LOCKED LIMIT 1)
                RETURNING t.*, p.repo_full_name, p.github_id, p.installation_id, p.default_branch, p.test_cmd, p.lint_cmd"""
        )

    async def status(self, task_id: int, status: str, _approvals: dict[str, str] | None = None, **fields) -> None:
        """Moves a live task on. Raises if someone cancelled it."""
        sets = "".join(f", {name} = %s" for name in fields)
        values = [Jsonb(v) if isinstance(v, dict) else v for v in fields.values()]
        end = ", finished_at = now()" if status in ("pr_open", "done", "failed") else ""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                f"UPDATE tasks SET status = %s{sets}{end} WHERE id = %s AND status IN {ACTIVE}", (status, *values, task_id))
            if not cur.rowcount:
                raise TaskCancelled
            for action, detail in (_approvals or {}).items():
                await conn.execute("INSERT INTO approvals (task_id, action, detail) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                                   (task_id, action, detail))

    async def cancelled(self, task_id: int) -> bool:
        return not await self.row(f"SELECT 1 FROM tasks WHERE id = %s AND status IN {ACTIVE}", task_id)

    async def wait_for_approval(self, task_id: int, reasons: dict[str, str], **fields) -> None:
        await self.status(task_id, "waiting_approval", _approvals=reasons, **fields)

    async def approved(self, task_id: int) -> set[str]:
        return {r["action"] for r in await self.rows(
            "SELECT action FROM approvals WHERE task_id = %s AND status = 'approved'", task_id)}

    async def start_run(self, task_id: int, role: str, model: str, parent_id: int | None) -> tuple[int, str]:
        """The token works only for this run's model calls, and only until the run ends."""
        token = secrets.token_urlsafe(32)
        row = await self.row(
            """INSERT INTO agent_runs (task_id, role, parent_id, status, model, token_hash)
               VALUES (%s, %s, %s, 'running', %s, %s) RETURNING id""",
            task_id, role, parent_id, model, hashlib.sha256(token.encode()).hexdigest(),
        )
        return row["id"], token

    async def finish_run(self, run_id: int, status: str, log_path: str) -> None:
        await self.rows("UPDATE agent_runs SET status = %s, finished_at = now(), log_path = %s WHERE id = %s",
                        status, log_path, run_id)

    async def cost(self, task_id: int) -> float:
        return float((await self.row("SELECT coalesce(sum(cost_usd), 0) AS usd FROM agent_runs WHERE task_id = %s", task_id))["usd"])

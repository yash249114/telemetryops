"""Creating, reading, approving and cancelling tasks. REST, Slack and GitHub all come through here."""

import asyncio
import hashlib
import os
import secrets
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

router = APIRouter(prefix="/v1")
COPILOT_SECONDS = 100


class NewTask(BaseModel, extra="forbid"):
    project_id: int
    prompt: str = Field(min_length=1, max_length=20_000)
    mode: Literal["auto", "single", "swarm"] = "auto"
    budget_usd: float | None = Field(None, gt=0, le=100)


class Question(BaseModel, extra="forbid"):
    project_id: int
    question: str = Field(min_length=1, max_length=4_000)


class ProjectSettings(BaseModel, extra="forbid"):
    test_cmd: str | None = Field(None, max_length=1_000)
    lint_cmd: str | None = Field(None, max_length=1_000)


class Refused(Exception):
    """The request is valid, but the current state does not allow it."""


async def create(conn: AsyncConnection, project_id: int, prompt: str, source: str, mode: str = "auto", kind: str = "change",
                 budget: float | None = None, context: dict | None = None, reply_to: dict | None = None,
                 incident_id: int | None = None) -> int:
    cur = await conn.execute(
        """INSERT INTO tasks (project_id, source, prompt, mode, kind, budget_usd, context, reply_to, incident_id)
           SELECT id, %s, %s, %s, %s, %s, %s, %s, %s FROM projects WHERE id = %s AND enabled RETURNING id""",
        (source, prompt, mode, kind, budget or float(os.environ.get("TASK_BUDGET_USD") or 2), Jsonb(context or {}),
         Jsonb(reply_to) if reply_to else None, incident_id, project_id),
    )
    row = await cur.fetchone()
    if not row:
        raise Refused("Unknown project")
    return row["id"]


async def investigate(conn: AsyncConnection, incident_id: int, reply_to: dict | None = None) -> int:
    """Starts one read-only investigation per open incident."""
    cur = await conn.execute(
        """UPDATE incidents SET status = 'ack' WHERE id = %s AND status <> 'resolved'
           RETURNING id, project_id, fingerprint, title, severity, count, first_seen, last_seen""", (incident_id,))
    incident = await cur.fetchone()
    if not incident:
        raise Refused("No open incident with this id")
    cur = await conn.execute(
        """SELECT id FROM tasks WHERE incident_id = %s AND kind = 'investigate' AND status NOT IN ('done', 'failed', 'cancelled')""",
        (incident_id,))
    if running := await cur.fetchone():
        return running["id"]
    cur = await conn.execute(
        "SELECT ts, severity, payload FROM events WHERE project_id = %s AND fingerprint = %s ORDER BY ts DESC LIMIT 5",
        (incident["project_id"], incident["fingerprint"]))
    context = {
        "incident": "\n".join(f"{k}: {v}" for k, v in incident.items() if k != "project_id"),
        "latest events": "\n\n".join(f"{e['ts']} {e['severity']}\n{e['payload']}" for e in await cur.fetchall()),
    }
    return await create(conn, incident["project_id"], f"Find the cause of incident {incident_id}.", "incident", mode="single",
                        kind="investigate", context=context, reply_to=reply_to, incident_id=incident_id)


async def approve(conn: AsyncConnection, task_id: int, by: str) -> int:
    """Approves what the task waits for. Returns the task that carries on."""
    cur = await conn.execute(
        """UPDATE tasks SET status = CASE kind WHEN 'investigate' THEN 'done' ELSE 'queued' END,
             finished_at = CASE kind WHEN 'investigate' THEN now() END
           WHERE id = %s AND status = 'waiting_approval' RETURNING *""", (task_id,))
    task = await cur.fetchone()
    if not task:
        raise Refused("This task is not waiting for approval")
    await conn.execute(
        "UPDATE approvals SET status = 'approved', decided_by = %s, decided_at = now() WHERE task_id = %s AND status = 'pending'",
        (by, task_id))
    if task["kind"] != "investigate":
        return task_id
    return await create(conn, task["project_id"], f"Fix the cause of incident {task['incident_id']} as the investigation proposes.",
                        "incident", mode="single", context={"investigation": task["report"]}, reply_to=task["reply_to"],
                        incident_id=task["incident_id"])


async def cancel(conn: AsyncConnection, task_id: int, by: str) -> None:
    """The orchestrator sees the new status within a second and kills the containers."""
    cur = await conn.execute(
        """UPDATE tasks SET status = 'cancelled', finished_at = now(), patch = NULL
           WHERE id = %s AND status NOT IN ('pr_open', 'done', 'failed', 'cancelled')""", (task_id,))
    if not cur.rowcount:
        raise Refused("This task has already ended")
    await conn.execute(
        "UPDATE approvals SET status = 'rejected', decided_by = %s, decided_at = now() WHERE task_id = %s AND status = 'pending'",
        (by, task_id))


async def load(conn: AsyncConnection, task_id: int) -> dict:
    cur = await conn.execute(
        """SELECT id, project_id, kind, source, prompt, mode, status, budget_usd::float8, pr_url, incident_id, result, report,
                  created_at, finished_at FROM tasks WHERE id = %s""", (task_id,))
    task = await cur.fetchone()
    if not task:
        raise HTTPException(404, "Unknown task")
    cur = await conn.execute(
        """SELECT id, role, parent_id, status, model, tokens_in, tokens_out, cost_usd::float8, started_at, finished_at
           FROM agent_runs WHERE task_id = %s ORDER BY id""", (task_id,))
    task["agent_runs"] = await cur.fetchall()
    task["cost_usd"] = sum(r["cost_usd"] for r in task["agent_runs"])
    cur = await conn.execute("SELECT action, detail, status, decided_by, decided_at FROM approvals WHERE task_id = %s ORDER BY id", (task_id,))
    task["approvals"] = await cur.fetchall()
    return task


def pool(request: Request):
    return request.app.state.pool


@router.post("/tasks", status_code=201)
async def create_task(body: NewTask, request: Request):
    async with pool(request).connection() as conn:
        return {"id": await create(conn, body.project_id, body.prompt, "api", body.mode, budget=body.budget_usd), "status": "queued"}


@router.get("/tasks/{task_id}")
async def get_task(task_id: int, request: Request):
    async with pool(request).connection() as conn:
        return await load(conn, task_id)


@router.post("/tasks/{task_id}/approve")
async def approve_task(task_id: int, request: Request):
    async with pool(request).connection() as conn:
        return {"id": await approve(conn, task_id, "api"), "status": "queued"}


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: int, request: Request):
    async with pool(request).connection() as conn:
        await cancel(conn, task_id, "api")
    return {"id": task_id, "status": "cancelled"}


@router.get("/incidents")
async def list_incidents(request: Request, project_id: int | None = None, status: Literal["open", "ack", "resolved"] | None = None):
    async with pool(request).connection() as conn:
        cur = await conn.execute(
            """SELECT id, project_id, title, status, severity, count, first_seen, last_seen FROM incidents
               WHERE (%(p)s::bigint IS NULL OR project_id = %(p)s) AND (%(s)s::text IS NULL OR status = %(s)s)
               ORDER BY last_seen DESC LIMIT 200""", {"p": project_id, "s": status})
        return {"incidents": await cur.fetchall()}


@router.post("/incidents/{incident_id}/investigate", status_code=201)
async def investigate_incident(incident_id: int, request: Request):
    async with pool(request).connection() as conn:
        return {"id": await investigate(conn, incident_id), "status": "queued"}


@router.post("/copilot")
async def copilot(body: Question, request: Request):
    async with pool(request).connection() as conn:
        task_id = await create(conn, body.project_id, body.question, "api", mode="single", kind="question")
    for _ in range(COPILOT_SECONDS * 2):
        await asyncio.sleep(0.5)
        async with pool(request).connection() as conn:
            task = await load(conn, task_id)
        if task["status"] == "done":
            return {"task_id": task_id, **task["result"]}
        if task["status"] in ("failed", "cancelled"):
            raise HTTPException(502, task["report"] or "The question was cancelled")
    return JSONResponse({"task_id": task_id, "status": task["status"]}, 202)  # read it later with GET /v1/tasks/{id}


@router.get("/projects")
async def list_projects(request: Request):
    async with pool(request).connection() as conn:
        cur = await conn.execute(
            "SELECT id, repo_full_name, default_branch, test_cmd, lint_cmd FROM projects WHERE enabled ORDER BY repo_full_name")
        return {"projects": await cur.fetchall()}


@router.patch("/projects/{project_id}")
async def update_project(project_id: int, body: ProjectSettings, request: Request):
    async with pool(request).connection() as conn:
        for column in body.model_fields_set:  # names come from the model, not the request
            await conn.execute(f"UPDATE projects SET {column} = %s WHERE id = %s", (getattr(body, column), project_id))
        cur = await conn.execute("SELECT id, repo_full_name, default_branch, test_cmd, lint_cmd FROM projects WHERE id = %s", (project_id,))
        if not (project := await cur.fetchone()):
            raise HTTPException(404, "Unknown project")
        return project


@router.post("/projects/{project_id}/keys", status_code=201)
async def create_key(project_id: int, request: Request):
    """The key is shown once. Only its hash is stored."""
    key = "tops_" + secrets.token_urlsafe(32)
    async with pool(request).connection() as conn:
        cur = await conn.execute(
            "INSERT INTO api_keys (project_id, hash, scope) SELECT id, %s, 'ingest' FROM projects WHERE id = %s RETURNING id",
            (hashlib.sha256(key.encode()).hexdigest(), project_id))
        if not (row := await cur.fetchone()):
            raise HTTPException(404, "Unknown project")
    scheme, _, host = (os.environ.get("GATEWAY_PUBLIC_URL") or "http://127.0.0.1:8001").partition("://")
    return {"id": row["id"], "dsn": f"{scheme}://{key}@{host}"}


@router.delete("/keys/{key_id}")
async def revoke_key(key_id: int, request: Request):
    async with pool(request).connection() as conn:
        cur = await conn.execute("UPDATE api_keys SET revoked_at = now() WHERE id = %s AND revoked_at IS NULL", (key_id,))
        if not cur.rowcount:
            raise HTTPException(404, "Unknown key")
    return {"id": key_id, "status": "revoked"}

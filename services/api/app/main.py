import asyncio
import hmac
import json
import logging
import os
from contextlib import asynccontextmanager

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from . import slack, tasks
from .github import GitHub, github_from_env, valid_signature
from .limits import read_body

log = logging.getLogger("uvicorn.error")
MAX_WEBHOOK_BYTES = 25 * 1024 * 1024  # GitHub's payload cap
SYNC_SECONDS = 8  # GitHub gives up on a delivery after 10


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.github = github_from_env()
    if not (app.state.github and os.environ.get("GITHUB_WEBHOOK_SECRET")):
        log.warning("GitHub App is not configured; /webhooks/github answers 503")
    async with AsyncConnectionPool(os.environ["DATABASE_URL"], kwargs={"row_factory": dict_row}) as pool:
        app.state.pool = pool
        yield


app = FastAPI(title="TelemetryOps API", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def require_admin(request: Request) -> None:
    key = os.environ.get("ADMIN_API_KEY", "")
    given = request.headers.get("authorization", "")
    if not key or not hmac.compare_digest(given.encode(), f"Bearer {key}".encode()):
        raise HTTPException(401, "Invalid API key")


async def sync_installation(conn: AsyncConnection, github: GitHub, installation_id: int) -> None:
    # The lock comes first, so of two parallel syncs the later one also reads the newer list.
    await conn.execute("SELECT pg_advisory_xact_lock(%s)", (installation_id,))
    repos = await github.installed_repos(installation_id)
    await conn.execute(
        "UPDATE projects SET enabled = false WHERE installation_id = %s OR lower(repo_full_name) = ANY(%s)",
        (installation_id, [r["full_name"].lower() for r in repos]),
    )
    for r in repos:
        await conn.execute(
            """INSERT INTO projects (github_id, repo_full_name, installation_id, default_branch)
               VALUES (%s, %s, %s, %s)
               ON CONFLICT (github_id) DO UPDATE SET
                 repo_full_name = EXCLUDED.repo_full_name,
                 installation_id = EXCLUDED.installation_id,
                 default_branch = EXCLUDED.default_branch,
                 docs_stale = true,
                 enabled = true""",
            (r["id"], r["full_name"], installation_id, r["default_branch"]),
        )


async def handle_event(conn: AsyncConnection, github: GitHub, event: str, payload: dict) -> str:
    if event in ("installation", "installation_repositories"):
        installation_id = payload["installation"]["id"]
        if event == "installation" and payload["action"] in ("deleted", "suspend"):
            await conn.execute("UPDATE projects SET enabled = false WHERE installation_id = %s", (installation_id,))
        else:
            await sync_installation(conn, github, installation_id)
        return "synced"

    cur = await conn.execute("SELECT * FROM projects WHERE github_id = %s AND enabled", (payload.get("repository", {}).get("id"),))
    project = await cur.fetchone()
    if not project:
        return "ignored"
    if event == "push" and payload["ref"] == f"refs/heads/{project['default_branch']}":
        await conn.execute("UPDATE projects SET docs_stale = true WHERE id = %s", (project["id"],))
        return "indexing"
    if event == "pull_request" and payload["action"] == "closed":
        cur = await conn.execute("UPDATE tasks SET status = 'done' WHERE project_id = %s AND pr_url = %s AND status = 'pr_open'",
                                 (project["id"], payload["pull_request"]["html_url"]))
        return "closed" if cur.rowcount else "ignored"
    if event == "issue_comment" and payload["action"] == "created":
        return await comment_task(conn, project, payload)
    if event == "workflow_run" and payload["action"] == "completed":
        return await workflow_task(conn, project, payload["workflow_run"])
    return "ignored"


async def comment_task(conn: AsyncConnection, project: dict, payload: dict) -> str:
    """`/telemetryops <task>` from an allowlisted user. The issue around it is passed on as untrusted data."""
    command, _, prompt = payload["comment"]["body"].strip().partition(" ")
    users = {u.strip().lower() for u in os.environ.get("GITHUB_ALLOWED_USERS", "").split(",") if u.strip()}
    if command != "/telemetryops" or not prompt.strip() or payload["comment"]["user"]["login"].lower() not in users:
        return "ignored"
    issue = payload["issue"]
    await tasks.create(conn, project["id"], prompt.strip()[:20_000], "github", reply_to={"issue": issue["number"]},
                       context={"issue": f"{issue['title']}\n\n{issue.get('body') or ''}"})
    return "queued"


async def workflow_task(conn: AsyncConnection, project: dict, run: dict) -> str:
    """A failed workflow on the default branch. One repair at a time, so a bad fix cannot start a loop."""
    if (run["conclusion"] != "failure" or run["head_branch"] != project["default_branch"]
            or (run.get("head_repository") or {}).get("id") != project["github_id"]):
        return "ignored"
    cur = await conn.execute(
        "SELECT 1 FROM tasks WHERE project_id = %s AND source = 'workflow' AND status NOT IN ('done', 'failed', 'cancelled')", (project["id"],))
    if await cur.fetchone():
        return "ignored"
    await tasks.create(conn, project["id"], "A GitHub Actions workflow failed on the default branch. Find the cause in its logs and fix it.",
                       "workflow", context={"workflow": run["name"], "workflow_run_id": run["id"]})
    return "queued"


@app.get("/healthz")
async def healthz(request: Request):
    async with request.app.state.pool.connection(timeout=2) as conn:
        await conn.execute("SELECT 1")
    return {"status": "ok"}


@app.post("/webhooks/github")
async def github_webhook(request: Request):
    secret = os.environ.get("GITHUB_WEBHOOK_SECRET")
    github = request.app.state.github
    if not secret or not github:
        raise HTTPException(503, "GitHub App is not configured")

    body = await read_body(request, MAX_WEBHOOK_BYTES)
    if not valid_signature(secret, body, request.headers.get("x-hub-signature-256")):
        raise HTTPException(401, "Invalid signature")

    delivery = request.headers.get("x-github-delivery")
    event = request.headers.get("x-github-event")
    if not delivery or not event:
        raise HTTPException(400, "Missing GitHub delivery headers")
    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(400, "Webhook content type must be application/json") from None

    # One transaction: if the work fails, the delivery id is released and GitHub can redeliver.
    try:
        async with asyncio.timeout(SYNC_SECONDS), request.app.state.pool.connection() as conn:
            cur = await conn.execute(
                "INSERT INTO webhook_deliveries (delivery_id, source) VALUES (%s, 'github') ON CONFLICT DO NOTHING",
                (delivery,),
            )
            if cur.rowcount == 0:
                return {"status": "duplicate"}
            return {"status": await handle_event(conn, github, event, payload)}
    except (httpx.HTTPError, TimeoutError) as err:
        log.error("delivery %s (%s) failed: %r", delivery, event, err)
        raise HTTPException(502, "Could not sync with GitHub") from None


@app.exception_handler(tasks.Refused)
async def refused(_request: Request, err: tasks.Refused):
    return JSONResponse({"detail": str(err)}, 409)


app.include_router(tasks.router, dependencies=[Depends(require_admin)])
app.include_router(slack.router)

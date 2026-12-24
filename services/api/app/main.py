import asyncio
import hmac
import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from .github import GitHub, valid_signature

log = logging.getLogger("uvicorn.error")
MAX_WEBHOOK_BYTES = 25 * 1024 * 1024  # GitHub's payload cap
SYNC_SECONDS = 8  # GitHub gives up on a delivery after 10


def github_from_env() -> GitHub | None:
    app_id = os.environ.get("GITHUB_APP_ID")
    key_path = Path(os.environ.get("GITHUB_PRIVATE_KEY_PATH", ""))
    key = key_path.read_text() if key_path.is_file() else ""
    return GitHub(app_id, key) if app_id and key else None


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
                 enabled = true""",
            (r["id"], r["full_name"], installation_id, r["default_branch"]),
        )


async def handle_event(conn: AsyncConnection, github: GitHub, event: str, payload: dict) -> str:
    if event not in ("installation", "installation_repositories"):
        return "ignored"
    installation_id = payload["installation"]["id"]
    if event == "installation" and payload["action"] in ("deleted", "suspend"):
        await conn.execute("UPDATE projects SET enabled = false WHERE installation_id = %s", (installation_id,))
    else:
        await sync_installation(conn, github, installation_id)
    return "synced"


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

    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_WEBHOOK_BYTES:
            raise HTTPException(413, "Payload too large")
    if not valid_signature(secret, bytes(body), request.headers.get("x-hub-signature-256")):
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


@app.get("/v1/projects", dependencies=[Depends(require_admin)])
async def list_projects(request: Request):
    async with request.app.state.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT id, repo_full_name, default_branch, test_cmd, lint_cmd FROM projects WHERE enabled ORDER BY repo_full_name"
        )
        return {"projects": await cur.fetchall()}

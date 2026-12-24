import hashlib
import hmac
import json
import logging
import os
import time
from urllib.parse import parse_qs

import httpx
from fastapi import APIRouter, BackgroundTasks, HTTPException, Request

from . import tasks
from .limits import read_body

log = logging.getLogger("uvicorn.error")
router = APIRouter(prefix="/webhooks/slack")
MAX_AGE = 300  # seconds; older requests may be replays
http = httpx.AsyncClient(timeout=5)


def valid_signature(secret: str, body: bytes, timestamp: str | None, header: str | None, now: float) -> bool:
    if not timestamp or not timestamp.isdecimal() or abs(now - int(timestamp)) > MAX_AGE:
        return False
    expected = "v0=" + hmac.new(secret.encode(), f"v0:{timestamp}:".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), (header or "").encode())


async def form(request: Request) -> dict[str, str]:
    secret = os.environ.get("SLACK_SIGNING_SECRET")
    if not secret:
        raise HTTPException(503, "Slack is not configured")
    body = await read_body(request, 1024 * 1024)
    if not valid_signature(secret, body, request.headers.get("x-slack-request-timestamp"),
                           request.headers.get("x-slack-signature"), time.time()):
        raise HTTPException(401, "Invalid signature")
    return {k: v[0] for k, v in parse_qs(body.decode(errors="replace")).items()}


def allowed(user_id: str) -> bool:
    return user_id in filter(None, os.environ.get("SLACK_ALLOWED_USERS", "").replace(" ", "").split(","))


def only_you(text: str) -> dict:
    return {"response_type": "ephemeral", "text": text}


@router.post("/command")
async def command(request: Request):
    """/telemetryops <repo> <task>"""
    data = await form(request)
    if not allowed(data.get("user_id", "")):
        return only_you("You are not on the TelemetryOps allowlist.")
    repo, _, prompt = data.get("text", "").strip().partition(" ")
    if not prompt.strip():
        return only_you("Usage: /telemetryops <repo> <task>")
    async with request.app.state.pool.connection() as conn:
        cur = await conn.execute(
            """SELECT id, repo_full_name FROM projects
               WHERE enabled AND (lower(repo_full_name) = lower(%(r)s) OR lower(split_part(repo_full_name, '/', 2)) = lower(%(r)s))""",
            {"r": repo})
        found = await cur.fetchall()
        if len(found) != 1:
            return only_you(f"{'Several repositories are' if found else 'No repository is'} called {repo}. Use owner/name.")
        task_id = await tasks.create(conn, found[0]["id"], prompt.strip(), "slack", reply_to={"channel": data["channel_id"]})
    return {"response_type": "in_channel", "text": f"Task {task_id} queued for {found[0]['repo_full_name']}."}


@router.post("/action")
async def action(request: Request, background: BackgroundTasks):
    """Investigate, Approve and Cancel buttons."""
    try:
        payload = json.loads((await form(request))["payload"])
        user, clicked = payload["user"]["id"], payload["actions"][0]
        name, target = clicked["action_id"], int(clicked["value"])
    except (KeyError, IndexError, TypeError, ValueError):
        raise HTTPException(400, "Unexpected payload") from None
    if not allowed(user):
        text = only_you("You are not on the TelemetryOps allowlist.")
    else:
        text = await decide(request, payload, name, target, user)
    if url := payload.get("response_url"):  # after the ack, which Slack wants within three seconds
        background.add_task(answer, url, {"replace_original": False} | text)
    return {}


async def decide(request: Request, payload: dict, name: str, target: int, user: str) -> dict:
    try:
        async with request.app.state.pool.connection() as conn:
            if name == "investigate":
                reply_to = {"channel": payload["channel"]["id"], "thread_ts": payload["message"]["ts"]}
                task_id = await tasks.investigate(conn, target, reply_to)
                text = f"<@{user}> started the investigation of incident {target} (task {task_id})."
            elif name == "approve_task":
                task_id = await tasks.approve(conn, target, f"slack:{user}")
                text = f"<@{user}> approved task {target}." + (f" The fix is task {task_id}." if task_id != target else "")
            elif name == "cancel_task":
                await tasks.cancel(conn, target, f"slack:{user}")
                text = f"<@{user}> cancelled task {target}."
            else:
                return only_you("Unknown button.")
    except tasks.Refused as err:
        return only_you(f"{err}.")
    return {"response_type": "in_channel", "text": text}


async def answer(url: str, message: dict) -> None:
    try:
        (await http.post(url, json=message)).raise_for_status()
    except httpx.HTTPError as err:
        log.warning("Slack did not take the answer: %r", err)

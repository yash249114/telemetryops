"""Tells whoever asked. A failed message never fails the task."""

import logging
import os

import httpx

log = logging.getLogger("orchestrator")


def escape(text: str) -> str:
    # Slack's control characters, so telemetry or agent text cannot mention or link.
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class Notifier:
    def __init__(self, github, transport: httpx.AsyncBaseTransport | None = None):
        self.github = github
        self.slack = httpx.AsyncClient(
            base_url=os.environ.get("SLACK_API_URL") or "https://slack.com/api", timeout=10, transport=transport,
            headers={"Authorization": f"Bearer {os.environ.get('SLACK_BOT_TOKEN', '')}"})

    async def send(self, task: dict, text: str, buttons: list[dict] | None = None) -> None:
        to = task["reply_to"] or {}
        try:
            if to.get("issue"):
                token = await self.github.token(task["installation_id"], {"issues": "write"}, task["github_id"])
                res = await self.github.http.post(
                    f"/repos/{task['repo_full_name']}/issues/{to['issue']}/comments",
                    headers={"Authorization": f"Bearer {token}"}, json={"body": text.replace("@", "@\u200b")})
                res.raise_for_status()
            channel = to.get("channel") or os.environ.get("SLACK_CHANNEL")
            if channel and os.environ.get("SLACK_BOT_TOKEN"):
                blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": escape(text)[:2900]}}]
                if buttons:
                    blocks.append({"type": "actions", "elements": buttons})
                res = await self.slack.post("/chat.postMessage", json={
                    "channel": channel, "thread_ts": to.get("thread_ts"), "text": escape(text)[:2900], "blocks": blocks})
                if not res.json().get("ok"):
                    log.warning("Slack refused a message: %s", res.json().get("error"))
        except Exception as err:
            log.warning("task %s: could not send a message: %r", task["id"], err)

    async def approval(self, task: dict, reasons: dict[str, str], report: str = "") -> None:
        what = "\n".join(f"- {action}: {detail[:300]}" for action, detail in reasons.items())
        text = f"Task {task['id']} needs approval\n{report or what}\n\nApprove or cancel in Slack, or with POST /v1/tasks/{task['id']}/approve"
        await self.send(task, text, [
            {"type": "button", "action_id": "approve_task", "value": str(task["id"]), "style": "primary",
             "text": {"type": "plain_text", "text": "Approve"}},
            {"type": "button", "action_id": "cancel_task", "value": str(task["id"]), "style": "danger",
             "text": {"type": "plain_text", "text": "Cancel"}},
        ])

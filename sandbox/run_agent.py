"""Runs one agent inside the sandbox. Reads a job from stdin, writes JSON lines to stdout."""

import asyncio
import dataclasses
import json
import sys

from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query


def emit(kind: str, **data) -> None:
    print(json.dumps({"type": kind, **data}, default=str), flush=True)


stderr: list[str] = []


def on_stderr(line: str) -> None:
    stderr.append(line)
    emit("stderr", line=line)


async def main() -> None:
    job = json.load(sys.stdin)
    options = ClaudeAgentOptions(
        cwd="/work",
        model=job["model"],
        system_prompt={"type": "preset", "preset": "claude_code", "append": job["system"]},
        tools=job["tools"],
        # The container is the security boundary, so nothing inside it asks for permission.
        permission_mode="bypassPermissions",
        # The repo is untrusted: skip its settings, hooks and MCP servers.
        setting_sources=[],
        strict_mcp_config=True,
        max_turns=job["max_turns"],
        output_format={"type": "json_schema", "schema": job["schema"]},
        # The token only buys model calls within the task's budget, and it dies with the run.
        # As a bearer token it also keeps background requests on the run's own model.
        env={"ANTHROPIC_BASE_URL": job["base_url"], "ANTHROPIC_AUTH_TOKEN": job["token"]},
        stderr=on_stderr,
    )
    async for message in query(prompt=job["prompt"], options=options):
        if isinstance(message, ResultMessage):
            emit("result", ok=not message.is_error and message.structured_output is not None,
                 subtype=message.subtype, turns=message.num_turns,
                 output=message.structured_output, text=message.result, errors=message.errors)
        else:
            emit(type(message).__name__, message=dataclasses.asdict(message))


try:
    asyncio.run(main())
except Exception as err:  # reported to the orchestrator, which decides what to do
    emit("result", ok=False, subtype="crashed", turns=0, output=None, text="\n".join([str(err), *stderr[-5:]]), errors=[repr(err)])

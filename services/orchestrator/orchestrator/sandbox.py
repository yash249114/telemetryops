"""One locked-down container per agent. It has no host mounts, no GitHub token and no model key."""

import asyncio
import json
import os
from pathlib import Path

from .errors import TaskFailed

IMAGE = os.environ.get("SANDBOX_IMAGE", "telemetryops-sandbox")
NETWORK = os.environ.get("SANDBOX_NETWORK", "telemetryops_sandbox")
PROXY = "http://llmproxy:8080"
MAX_PATCH = 5 * 1024 * 1024
LABEL = "telemetryops.network"

LOAD = """set -e
tar -x -C /work && cd /work && git init -q
printf 'node_modules/\\n.venv/\\n__pycache__/\\n.pytest_cache/\\n' > .git/info/exclude
git config user.name agent && git config user.email agent@sandbox.invalid
git add -A -f && git commit -q --allow-empty -m base && git rev-parse HEAD"""
DIFF = """cd /work && git add -A && git diff --cached --binary --no-color --no-ext-diff --no-textconv \
--no-renames --src-prefix=a/ --dst-prefix=b/ "$1" """


async def docker(*args: str, stdin: bytes | None = None, check: bool = True) -> tuple[int, bytes]:
    proc = await asyncio.create_subprocess_exec(
        "docker", *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await proc.communicate(stdin or b"")
    except asyncio.CancelledError:
        proc.kill()
        raise
    if check and proc.returncode:
        raise RuntimeError(f"docker {args[0]} failed: {err.decode(errors='replace')[-1000:]}")
    return proc.returncode, out


async def remove(*filters: str) -> None:
    """Kills this installation's sandboxes, all of them or one task's."""
    flags = [arg for f in (f"label={LABEL}={NETWORK}", *filters) for arg in ("--filter", f)]
    _, ids = await docker("ps", "-aq", *flags)
    if ids.split():
        await docker("rm", "-f", *ids.decode().split(), check=False)


class Sandbox:
    def __init__(self, task_id: int, seconds: int):
        self.task_id, self.seconds, self.id = task_id, seconds, ""

    async def __aenter__(self):
        _, out = await docker(
            "run", "-d", "--rm", "--init", "--label", f"{LABEL}={NETWORK}", "--label", f"telemetryops.task={self.task_id}",
            "--user", "10001:10001", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--memory", os.environ.get("SANDBOX_MEMORY", "2g"), "--memory-swap", os.environ.get("SANDBOX_MEMORY", "2g"),
            "--cpus", os.environ.get("SANDBOX_CPUS", "2"), "--pids-limit", "512", "--network", NETWORK,
            "--env", f"HTTPS_PROXY={PROXY}", "--env", "NO_PROXY=llmproxy,localhost,127.0.0.1",
            IMAGE, "sleep", str(self.seconds),
        )
        self.id = out.decode().strip()
        return self

    async def __aexit__(self, *_):
        await asyncio.shield(docker("rm", "-f", self.id, check=False))

    async def load(self, tree: bytes) -> str:
        _, out = await docker("exec", "-i", self.id, "sh", "-c", LOAD, stdin=tree)
        return out.decode().strip()

    async def agent(self, job: dict, log: Path) -> dict:
        """Runs an agent, streams its log to a file and returns its last result line."""
        proc = await asyncio.create_subprocess_exec(
            "docker", "exec", "-i", self.id, "/opt/agent/bin/python", "/opt/agent/run_agent.py",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        result = {"ok": False, "subtype": "crashed", "text": "The agent stopped without a result", "output": None}
        try:
            proc.stdin.write(json.dumps(job | {"base_url": PROXY}).encode())
            await proc.stdin.drain()
            proc.stdin.close()
            with log.open("wb") as file:
                pending = b""
                while chunk := await proc.stdout.read(65536):
                    file.write(chunk)
                    *lines, pending = (pending + chunk).split(b"\n")
                    for line in lines:
                        if line.startswith(b'{"type": "result"'):
                            result = json.loads(line)
            await proc.wait()
        except asyncio.CancelledError:
            proc.kill()
            raise
        return result

    async def diff(self, base: str) -> bytes:
        _, patch = await docker("exec", self.id, "sh", "-c", DIFF, "diff", base)
        if len(patch) > MAX_PATCH:
            raise TaskFailed(f"The change is {len(patch) // 1024} KB. The limit is {MAX_PATCH // 1024} KB.")
        return patch

    async def shell(self, command: str, seconds: int = 900) -> tuple[int, str]:
        code, out = await docker(
            "exec", "-w", "/work", "--env", "CI=true", self.id, "timeout", "-k", "5", str(seconds),
            "sh", "-c", f"exec 2>&1\n{command}", check=False,
        )
        return code, out.decode(errors="replace")[-20000:]

"""A trusted clone outside the sandbox. It never runs repo code, and git hooks are off."""

import asyncio
import base64
import io
import os
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .errors import TaskFailed

SYMLINK, SUBMODULE = "120000", "160000"


class PatchError(Exception):
    pass


@dataclass(frozen=True)
class Change:
    status: str  # A, M, D or T
    path: str
    old_mode: str
    new_mode: str


class Workspace:
    def __init__(self, url: str, token: str | None = None):
        self.url, self.token = url, token
        self._tmp = tempfile.TemporaryDirectory(prefix="workspace-", ignore_cleanup_errors=True)
        self.dir = Path(self._tmp.name)
        self.lock = asyncio.Lock()
        self.base = ""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        await asyncio.to_thread(self._tmp.cleanup)

    async def git(self, *args: str, stdin: bytes | None = None, token: str | None = None) -> bytes:
        env = {
            "PATH": os.environ["PATH"], "HOME": "/nonexistent", "LC_ALL": "C.UTF-8",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_NAME": "TelemetryOps", "GIT_AUTHOR_EMAIL": "bot@telemetryops.invalid",
            "GIT_COMMITTER_NAME": "TelemetryOps", "GIT_COMMITTER_EMAIL": "bot@telemetryops.invalid",
        }
        if token:  # through the environment, so it is not in the process list or .git/config
            login = base64.b64encode(f"x-access-token:{token}".encode()).decode()
            env |= {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.extraHeader",
                    "GIT_CONFIG_VALUE_0": f"Authorization: Basic {login}"}
        proc = await asyncio.create_subprocess_exec(
            "git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.allow=never",
            "-c", f"protocol.{urlsplit(self.url).scheme}.allow=always", "-c", "http.followRedirects=false",
            "-c", "core.fsmonitor=false", "-c", "gc.auto=0", *args,
            cwd=self.dir, env=env, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await proc.communicate(stdin or b"")
        except asyncio.CancelledError:
            proc.kill()
            raise
        if proc.returncode:
            raise PatchError(f"git {args[0]} failed: {err.decode(errors='replace').strip()[-2000:]}")
        return out

    async def checkout(self, ref: str) -> None:
        """Fetches one branch or commit, without history."""
        await self.git("init", "-q")
        try:
            await self.git("fetch", "-q", "--depth", "1", "--no-tags", "--no-recurse-submodules", self.url, ref,
                           token=self.token)
        except PatchError as err:
            raise TaskFailed(f"Could not read the repository: {err}") from None
        await self.git("checkout", "-q", "--detach", "FETCH_HEAD")
        self.base = (await self.git("rev-parse", "HEAD")).decode().strip()

    async def apply(self, patch: bytes, message: str) -> None:
        """Commits a patch from a sandbox. Git refuses paths outside the tree or inside .git."""
        async with self.lock:
            try:
                await self.git("apply", "--index", "--binary", "--whitespace=nowarn", "-", stdin=patch)
                await self.git("commit", "-q", "--no-verify", "-m", message)
            except PatchError:
                await self.git("reset", "-q", "--hard")
                raise

    async def diff(self) -> bytes:
        return await self.git("diff", "--binary", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames",
                              self.base, "HEAD")

    async def added_text(self) -> bytes:
        """Every added line, binary files included, for the secret scan."""
        text = await self.git("diff", "--text", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames",
                              "-U0", self.base, "HEAD")
        return b"\n".join(line[1:] for line in text.split(b"\n") if line.startswith(b"+") and not line.startswith(b"+++ "))

    async def changes(self) -> list[Change]:
        raw = (await self.git("diff", "--raw", "-z", "--no-renames", "--no-ext-diff", self.base, "HEAD")).split(b"\0")
        return [
            Change(meta.split()[4].decode()[0], path.decode(errors="surrogateescape"),
                   meta.split()[0].decode().lstrip(":"), meta.split()[1].decode())
            for meta, path in zip(raw[::2], raw[1::2])
        ]

    async def show(self, rev: str, path: str) -> str:
        try:
            return (await self.git("show", f"{rev}:{path}")).decode(errors="replace")
        except PatchError:
            return ""

    async def files(self) -> list[str]:
        out = await self.git("ls-files", "-z")
        return [p.decode(errors="surrogateescape") for p in out.split(b"\0") if p]

    async def tar(self) -> bytes:
        """The tracked files, without history or remotes."""
        async with self.lock:
            entries = [e.split(b"\t", 1) for e in (await self.git("ls-files", "-s", "-z")).split(b"\0") if e]

            def pack() -> bytes:
                buf = io.BytesIO()
                with tarfile.open(fileobj=buf, mode="w") as tar:
                    for meta, path in entries:
                        if not meta.startswith(SUBMODULE.encode()):
                            name = path.decode(errors="surrogateescape")
                            tar.add(self.dir / name, arcname=name, recursive=False)
                return buf.getvalue()

            return await asyncio.to_thread(pack)

    async def push(self, branch: str, title: str, token: str) -> str:
        """Pushes the whole change as one commit on a branch that belongs to this task."""
        tree = (await self.git("rev-parse", "HEAD^{tree}")).decode().strip()
        commit = (await self.git("commit-tree", tree, "-p", self.base, "-m", title)).decode().strip()
        await self.git("push", "-q", "--no-verify", "--force", self.url, f"{commit}:refs/heads/{branch}", token=token)
        return commit

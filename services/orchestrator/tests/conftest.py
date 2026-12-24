import asyncio
import contextlib
import io
import json
import os
import subprocess
import tarfile
import tempfile
import uuid
from pathlib import Path

import httpx
import psycopg
import pytest

from orchestrator.flow import Flow
from orchestrator.main import supervise
from orchestrator.notify import Notifier
from orchestrator.store import Store

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "init.defaultBranch=main"]


def git(cwd, *args) -> str:
    return subprocess.run([*GIT, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class FakeGitHub:
    """Hands out tokens and records what the service writes."""

    def __init__(self):
        self.scopes, self.pulls, self.comments, self.repos = [], [], [], []
        self.http = httpx.AsyncClient(base_url="https://api.github.test", transport=httpx.MockTransport(self.handle))

    async def token(self, installation_id, permissions, repository_id=None):
        self.scopes.append(permissions)
        self.repos.append(repository_id)
        return "ghs_test"

    def handle(self, req):
        assert req.headers["authorization"] == "Bearer ghs_test"
        body = json.loads(req.content) if req.content else None
        if req.url.path.endswith("/pulls"):
            self.pulls.append(body)
            return httpx.Response(201, json={"html_url": "https://github.test/pull/1"})
        if req.url.path.endswith("/comments"):
            self.comments.append(body["body"])
            return httpx.Response(201, json={})
        if req.url.path.endswith("/runs/77/jobs"):
            return httpx.Response(200, json={"jobs": [{"id": 5, "name": "test", "conclusion": "failure"}]})
        if req.url.path.endswith("/jobs/5/logs"):
            return httpx.Response(200, text="AssertionError: 1 != 2")
        return httpx.Response(404)


class Harness:
    """The real flow, database, git and secret scanner. Only the container and the model are simulated."""

    def __init__(self, url, tmp):
        self.url, self.tmp, self.store = url, tmp, Store(url)
        self.github, self.slack = FakeGitHub(), []
        self.agents = {}  # role -> function(dir, job) returning the answer
        self.jobs, self.live, self.peak = [], 0, 0
        self.remote = tmp / "acme" / "shop.git"

    def repo(self, files: dict[str, str]):
        self.remote.mkdir(parents=True)
        git(self.remote, "init", "-q", "--bare")
        git(self.remote, "config", "uploadpack.allowAnySHA1InWant", "true")
        self.commit(files)

    def commit(self, files):
        with tempfile.TemporaryDirectory() as work:
            git(work, "init", "-q")
            if git(self.remote, "branch"):
                git(work, "pull", "-q", str(self.remote), "main")
            for name, text in files.items():
                path = Path(work, name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
            git(work, "add", "-A", "-f")
            git(work, "commit", "-q", "-m", "files")
            git(work, "push", "-q", str(self.remote), "HEAD:refs/heads/main")

    def branches(self):
        return git(self.remote, "for-each-ref", "--format=%(refname:short)", "refs/heads").split()

    def show(self, branch, path):
        return git(self.remote, "show", f"{branch}:{path}")

    def db(self, sql, *args):
        with psycopg.connect(self.url, autocommit=True) as db:
            cur = db.execute(sql, args)
            return cur.fetchall() if cur.description else []

    def task(self, prompt="Fix the bug", mode="single", **fields):
        fields = {"source": "api", "budget_usd": 2, "prompt": prompt, "mode": mode} | fields
        fields = {k: json.dumps(v) if isinstance(v, dict) else v for k, v in fields.items()}
        names = ", ".join(fields)
        return self.db(f"INSERT INTO tasks (project_id, {names}) SELECT id, {', '.join(['%s'] * len(fields))} FROM projects LIMIT 1 RETURNING id",
                       *fields.values())[0][0]

    def get(self, task_id):
        with psycopg.connect(self.url, row_factory=psycopg.rows.dict_row) as db:
            return db.execute("SELECT * FROM tasks WHERE id = %s", (task_id,)).fetchone()

    def sandbox(self, task_id, seconds):
        harness = self

        class Box:
            async def __aenter__(self):
                self.tmp = tempfile.TemporaryDirectory()
                self.dir = Path(self.tmp.name)
                harness.live += 1
                harness.peak = max(harness.peak, harness.live)
                return self

            async def __aexit__(self, *_):
                harness.live -= 1
                self.tmp.cleanup()

            async def load(self, tree):
                with tarfile.open(fileobj=io.BytesIO(tree)) as tar:
                    tar.extractall(self.dir, filter="tar")
                git(self.dir, "init", "-q")
                git(self.dir, "add", "-A", "-f")
                git(self.dir, "commit", "-q", "--allow-empty", "-m", "base")
                return git(self.dir, "rev-parse", "HEAD")

            async def agent(self, job, log):
                log.write_text("{}\n")
                role = next(r for r, start in {"planner": "Plan the task", "worker": "Make the smallest", "reviewer": "Review a finished",
                                               "investigator": "Find the cause", "copilot": "Answer a question"}.items() if start in job["system"])
                harness.jobs.append((role, job))
                answer = harness.agents[role](self.dir, job)
                if asyncio.iscoroutine(answer):
                    answer = await answer
                return answer if "ok" in answer else {"ok": True, "output": answer}

            async def diff(self, base):
                git(self.dir, "add", "-A")
                return subprocess.run([*GIT, "diff", "--cached", "--binary", "--no-renames", base], cwd=self.dir, check=True, capture_output=True).stdout

            async def shell(self, command, seconds=900):
                done = subprocess.run(["sh", "-c", command], cwd=self.dir, capture_output=True, text=True)
                return done.returncode, done.stdout + done.stderr

        return Box()

    def run(self, *task_ids, during=None, agents=4):
        """Runs queued tasks the way the main loop does, until nothing can be claimed."""
        async def go():
            await self.store.pool.open()
            try:
                def slack(req):
                    self.slack.append(json.loads(req.content))
                    return httpx.Response(200, json={"ok": True})
                notifier = Notifier(self.github, httpx.MockTransport(slack))
                flow = Flow(self.store, self.github, self.sandbox, notifier, asyncio.Semaphore(agents), self.tmp / "runs", f"file://{self.tmp}")
                running = set()
                while True:
                    while claimed := await self.store.claim():
                        running.add(asyncio.create_task(supervise(self.store, flow, claimed, self.kill)))
                    if not running:
                        return
                    if during:
                        await during()
                    _, running = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            finally:
                await self.store.pool.close()
                self.store = Store(self.url)
        asyncio.run(go())
        return [self.get(t) for t in task_ids] if len(task_ids) != 1 else self.get(task_ids[0])

    async def kill(self, _filter):
        pass

    def approve(self, task_id):
        self.db("UPDATE approvals SET status = 'approved', decided_by = 'test', decided_at = now() WHERE task_id = %s AND status = 'pending'", task_id)
        self.db("UPDATE tasks SET status = 'queued' WHERE id = %s AND status = 'waiting_approval'", task_id)


def approve_review(_dir, _job):
    return {"approved": True, "issues": []}


@pytest.fixture
def h(monkeypatch, tmp_path):
    admin_url = os.environ["DATABASE_URL"]
    name = f"orch_test_{uuid.uuid4().hex}"
    for role in ("PLANNER", "WORKER", "REVIEWER"):
        monkeypatch.setenv(f"MODEL_{role}", f"model-{role.lower()}")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
    monkeypatch.setenv("SLACK_CHANNEL", "C1")
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")
        url = psycopg.conninfo.make_conninfo(admin_url, dbname=name)
        try:
            with contextlib.closing(psycopg.connect(url, autocommit=True)) as db:
                for file in sorted(Path("/db/migrations").glob("*.sql")):
                    db.execute(file.read_text())
                db.execute("INSERT INTO projects (github_id, repo_full_name, installation_id, default_branch) VALUES (11, 'acme/shop', 7, 'main')")
            harness = Harness(url, tmp_path)
            harness.agents["reviewer"] = approve_review
            yield harness
        finally:
            admin.execute(f"DROP DATABASE {name} WITH (FORCE)")

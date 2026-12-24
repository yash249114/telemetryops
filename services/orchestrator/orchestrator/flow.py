"""What happens to a task between the queue and its result."""

import asyncio
import json
import logging
import os
import re
from pathlib import Path

import httpx

from .errors import TaskFailed
from .policy import approval_reasons, find_secrets
from .prompts import ROLES, RULES, brief, untrusted
from .router import Subtask, owner, route
from .workspace import PatchError, Workspace

log = logging.getLogger("orchestrator")
MAX_RETRIES = 2


def checks(files: set[str], manifest: str, project: dict) -> list[tuple[str, str]]:
    """The project's own commands, or the usual ones for Node and Python."""
    found = []
    try:
        scripts = json.loads(manifest or "{}").get("scripts", {})
    except (ValueError, AttributeError):
        scripts = {}
    install = ""
    if "package.json" in files:
        install = "npm ci --no-audit --no-fund && " if "package-lock.json" in files else "npm install --no-audit --no-fund && "
    if project["test_cmd"]:
        found.append(("test", project["test_cmd"]))
    elif "test" in scripts and "no test specified" not in scripts["test"]:
        found.append(("test", install + "npm test"))
    elif any(re.search(r"(^|/)test_[^/]+\.py$|_test\.py$", f) for f in files):
        deps = " -r requirements.txt" if "requirements.txt" in files else " ." if "pyproject.toml" in files else ""
        found.append(("test", f"pip install -q pytest{deps} && python -m pytest -q"))
    if project["lint_cmd"]:
        found.append(("lint", project["lint_cmd"]))
    elif "lint" in scripts:
        found.append(("lint", install + "npm run lint"))
    return found


class Flow:
    def __init__(self, store, github, sandbox, notify, slots: asyncio.Semaphore, runs_dir: Path, git_url: str):
        self.store, self.github, self.sandbox, self.notify = store, github, sandbox, notify
        self.slots, self.runs_dir, self.git_url = slots, runs_dir, git_url.rstrip("/")
        self.seconds = int(os.environ.get("TASK_TIMEOUT_MINUTES") or 60) * 60

    async def run(self, task: dict) -> None:
        handler = {"change": self.change, "investigate": self.investigate, "question": self.question}[task["kind"]]
        token = await self.github.token(task["installation_id"], {"contents": "read"}, task["github_id"])
        async with Workspace(f"{self.git_url}/{task['repo_full_name']}.git", token) as ws:
            await ws.checkout(task["base_sha"] or f"refs/heads/{task['default_branch']}")
            await handler(task, ws)

    # Agents

    async def agent(self, task: dict, ws: Workspace, role: str, prompt: str, parent: int | None = None) -> tuple[dict, bytes, int]:
        """One agent in one fresh sandbox. Returns its answer, its patch and its run id."""
        spec = ROLES[role]
        model = os.environ.get(spec["model"])
        if not model:
            raise TaskFailed(f"{spec['model']} is not set")
        async with self.slots:
            run_id, token = await self.store.start_run(task["id"], role, model, parent)
            path = self.runs_dir / str(task["id"])
            path.mkdir(parents=True, exist_ok=True)
            path /= f"{run_id}.jsonl"
            state = "failed"
            try:
                async with self.sandbox(task["id"], self.seconds) as box:
                    base = await box.load(await ws.tar())
                    result = await box.agent({
                        "model": model, "token": token, "prompt": prompt, "tools": spec["tools"],
                        "system": f"{RULES}\n\n{spec['system']}", "schema": spec["schema"], "max_turns": spec["turns"],
                    }, path)
                    if not result["ok"]:
                        reason = result.get("text") or "; ".join(result.get("errors") or []) or result["subtype"]
                        raise TaskFailed(f"The {role} stopped: {reason[:1500]}")
                    patch = await box.diff(base) if role == "worker" else b""
                state = "done"
                return result["output"], patch, run_id
            except asyncio.CancelledError:
                state = "cancelled"
                raise
            finally:
                await asyncio.shield(self.store.finish_run(run_id, state, str(path)))

    # Writing tasks

    async def change(self, task: dict, ws: Workspace) -> None:
        if task["patch"]:  # approved, or interrupted after the work was done
            await ws.apply(bytes(task["patch"]), "change")
            return await self.publish(task, ws, task["result"])

        text = brief(task["prompt"], await self.context(task))
        subtasks, note, parent = [], "requested", None
        if task["mode"] != "single":
            plan, _, parent = await self.agent(task, ws, "planner", text)
            subtasks, note = route(plan)
        mode = "swarm" if subtasks else "single"
        subtasks = subtasks or [Subtask("main", text)]
        await self.store.status(task["id"], "running")

        results: dict[str, dict] = {}

        async def work(sub: Subtask, problem: str = "") -> None:
            while True:
                prompt = sub.goal
                if mode == "swarm":
                    prompt = (f"{text}\n\nOther agents work on the other parts at the same time. Do only your part.\n"
                              f"Your part: {sub.goal}\nDone when: {sub.acceptance}\nYou may only touch: {', '.join(sub.files)}")
                if problem:
                    prompt += f"\n\nThe working directory has the change so far. It was sent back:\n{untrusted('check', problem)}"
                output, patch, _ = await self.agent(task, ws, "worker", prompt, parent)
                problem = await self.integrate(ws, sub, patch)
                if not problem:
                    results[sub.id] = output
                    return
                self.retry(sub, problem)

        # Each worker starts as soon as the parts it depends on are integrated.
        finished = {s.id: asyncio.Event() for s in subtasks}

        async def start(sub: Subtask) -> None:
            for dep in sub.depends_on:
                await finished[dep].wait()
            await work(sub)
            finished[sub.id].set()

        await gather(start(s) for s in subtasks)
        if not await ws.changes():
            raise TaskFailed("The agent finished without changing anything. " + next(iter(results.values()))["summary"])

        while True:
            await self.store.status(task["id"], "verifying")
            problem, verified = await self.verify(task, ws)
            if not problem:
                await self.store.status(task["id"], "reviewing")
                problem = await self.review(task, ws, text, subtasks if mode == "swarm" else [])
            if not problem:
                break
            sub = owner(subtasks, problem)
            self.retry(sub, problem)
            await self.store.status(task["id"], "running")
            await work(sub, problem)

        first = results[subtasks[0].id]
        title = first["title"] if mode == "single" else task["prompt"]
        await self.publish(task, ws, {
            "title": " ".join(title.split())[:70] or f"Task {task['id']}",
            "summary": "\n\n".join(r["summary"] for r in results.values()),
            "mode": mode, "route": note, "checks": verified,
        })

    @staticmethod
    def retry(sub: Subtask, problem: str) -> None:
        if sub.retries == MAX_RETRIES:
            raise TaskFailed(f"Still failing after {MAX_RETRIES} retries ({sub.id}):\n{problem[-4000:]}")
        sub.retries += 1

    async def integrate(self, ws: Workspace, sub: Subtask, patch: bytes) -> str:
        """Adds a worker's patch to the trusted clone, or says why it cannot."""
        if not patch:
            return ""
        try:
            stats = (await ws.git("apply", "--numstat", "-z", "--binary", "-", stdin=patch)).split(b"\0")
            paths = [entry.split(b"\t", 2)[2].decode(errors="surrogateescape") for entry in stats if entry]
            outside = [p for p in paths if not sub.owns(p)]
            if outside:
                return f"These files belong to another part: {', '.join(outside[:20])}. Solve your part without them."
            await ws.apply(patch, sub.id)
        except PatchError as err:
            return f"The change does not apply on top of the other parts: {err}"
        return ""

    async def verify(self, task: dict, ws: Workspace) -> tuple[str, list[dict]]:
        """Runs the project's checks in a sandbox the workers never touched."""
        files = set(await ws.files())
        commands = checks(files, await ws.show("HEAD", "package.json"), task)
        passed = []
        if commands:
            async with self.slots, self.sandbox(task["id"], self.seconds) as box:
                await box.load(await ws.tar())
                for name, command in commands:
                    code, output = await box.shell(command)
                    if code:
                        return f"`{command}` failed with exit code {code}:\n{output}", passed
                    passed.append({"name": name, "command": command})
        return "", passed

    async def review(self, task: dict, ws: Workspace, text: str, subtasks: list[Subtask]) -> str:
        criteria = "\n".join(f"- {s.goal} Done when: {s.acceptance}" for s in subtasks) or "- The task is solved and tested."
        diff = (await ws.diff()).decode(errors="replace")
        verdict, _, _ = await self.agent(
            task, ws, "reviewer", f"{text}\n\nAcceptance criteria:\n{criteria}\n\nThe change:\n{untrusted('diff', diff, 200_000)}")
        if verdict["approved"]:
            return ""
        return "The reviewer rejected the change:\n" + "\n".join(f"- {i['path']}: {i['problem']}" for i in verdict["issues"])

    async def publish(self, task: dict, ws: Workspace, result: dict) -> None:
        """The only way to GitHub: secret scan, then approval if needed, then branch and pull request."""
        leaks = await find_secrets(await ws.added_text() + f"\n{result['title']}\n{result['summary']}".encode())
        if leaks:
            raise TaskFailed(f"Blocked: the change may contain a secret ({', '.join(leaks)}). Nothing was pushed.")
        reasons = await approval_reasons(ws, await ws.changes())
        # An approval counts only for the stored patch it was given for.
        granted = await self.store.approved(task["id"]) if task["patch"] else set()
        if reasons.keys() - granted:
            await self.store.wait_for_approval(task["id"], reasons, patch=await ws.diff(), base_sha=ws.base, result=result)
            return await self.notify.approval(task, reasons)

        slug = re.sub(r"[^a-z0-9]+", "-", result["title"].lower()).strip("-")[:40].strip("-") or "change"
        branch = f"telemetryops/{task['id']}-{slug}"
        if branch == task["default_branch"]:
            raise TaskFailed("Refusing to push to the default branch.")
        if await self.store.cancelled(task["id"]):
            return
        scope = {"contents": "write", "pull_requests": "write"}
        if any(c.path.startswith(".github/workflows/") for c in await ws.changes()):
            scope["workflows"] = "write"
        try:
            token = await self.github.token(task["installation_id"], scope, task["github_id"])
        except httpx.HTTPStatusError as err:
            raise TaskFailed(f"GitHub refused a token with {', '.join(scope)} access (HTTP {err.response.status_code}). "
                             "Check the app's permissions.") from None
        await ws.push(branch, result["title"], token)
        url = await self.pull_request(task, branch, result, reasons, token)
        await self.store.status(task["id"], "pr_open", pr_url=url, result=result, patch=None)
        await self.notify.send(task, f"Task {task['id']}: pull request ready. {url}")

    async def pull_request(self, task: dict, branch: str, result: dict, reasons: dict, token: str) -> str:
        repo, auth = task["repo_full_name"], {"Authorization": f"Bearer {token}"}
        ran = "\n".join(f"- `{c['command']}` passed" for c in result["checks"]) or "- No test or lint command was found, so none ran."
        issue = (task["reply_to"] or {}).get("issue")
        body = "\n\n".join(filter(None, [
            result["summary"], f"### Checks\n{ran}\n- An independent agent reviewed the diff",
            "### Approved by a person\n" + "\n".join(f"- {r}" for r in reasons) if reasons else "",
            f"Requested in #{issue}" if issue else "",
            f"---\nWritten by TelemetryOps (task {task['id']}, {result['mode']} mode, ${await self.store.cost(task['id']):.2f} of model use). "
            "Review it before you merge.",
        ]))
        body = re.sub(r"@(?=\w)", "@\u200b", body)  # an agent must not notify people
        res = await self.github.http.post(f"/repos/{repo}/pulls", headers=auth, json={
            "title": result["title"], "head": branch, "base": task["default_branch"], "body": body})
        if res.status_code == 422:  # a retry after the pull request was already opened
            found = await self.github.http.get(f"/repos/{repo}/pulls", headers=auth, params={
                "head": f"{repo.split('/')[0]}:{branch}", "state": "open"})
            if found.is_success and found.json():
                return found.json()[0]["html_url"]
        res.raise_for_status()
        return res.json()["html_url"]

    async def context(self, task: dict) -> dict:
        """Outside text for the prompt. For a failed workflow that is the end of its logs."""
        context = dict(task["context"])
        run_id = context.pop("workflow_run_id", None)
        if run_id:
            token = await self.github.token(task["installation_id"], {"actions": "read"}, task["github_id"])
            base, auth = f"/repos/{task['repo_full_name']}/actions", {"Authorization": f"Bearer {token}"}
            try:
                jobs = await self.github.http.get(f"{base}/runs/{run_id}/jobs", headers=auth, params={"per_page": 100})
                jobs.raise_for_status()
                for job in [j for j in jobs.json()["jobs"] if j["conclusion"] == "failure"][:3]:
                    logs = await self.github.http.get(f"{base}/jobs/{job['id']}/logs", headers=auth, follow_redirects=True, timeout=30)
                    logs.raise_for_status()
                    context[f"log of job {job['name']}"] = logs.text[-15000:]
            except httpx.HTTPError as err:
                log.warning("task %s: no workflow logs: %r", task["id"], err)
        return context

    # Read-only tasks

    async def quotes(self, ws: Workspace, evidence: list[dict]) -> list[dict]:
        """Keeps only citations that match the file. The line number is corrected if it is slightly off."""
        files, kept = set(await ws.files()), []
        for e in evidence:
            quote = " ".join(e["quote"].split())
            if e["path"] not in files or not quote:
                continue
            lines = [" ".join(line.split()) for line in (await ws.show("HEAD", e["path"])).splitlines()]
            first = " ".join(e["quote"].strip().splitlines()[0].split())
            hits = [n for n, line in enumerate(lines, 1) if first and first in line and quote in " ".join(lines[n - 1: n + 20])]
            if hits:
                kept.append({"path": e["path"], "line": min(hits, key=lambda n: abs(n - e["line"])), "quote": e["quote"].strip()})
        return kept

    async def investigate(self, task: dict, ws: Workspace) -> None:
        out, _, _ = await self.agent(task, ws, "investigator", brief(task["prompt"], await self.context(task)))
        out["evidence"] = await self.quotes(ws, out["evidence"])
        out["commit"] = ws.base
        lines = "\n".join(f"- {e['path']}:{e['line']} `{e['quote'][:120]}`" for e in out["evidence"]) or "- No line in the code backs this up."
        report = (f"Cause ({out['confidence']} confidence): {out['cause']}\n\nEvidence:\n{lines}\n\nProposed fix: {out['proposed_fix']}")
        action = {"open a fix pull request": out["proposed_fix"][:500]}
        await self.store.wait_for_approval(task["id"], action, result=out, report=report)
        await self.notify.approval(task, action, report)

    async def question(self, task: dict, ws: Workspace) -> None:
        # Search the question's words as alternatives; ranking puts the best match first.
        words = " OR ".join(re.findall(r"\w{3,}", task["prompt"])[:30])
        docs = await self.store.rows(
            """SELECT path, left(content, 6000) AS content FROM documents, websearch_to_tsquery('english', %s) q
               WHERE project_id = %s AND tsv @@ q ORDER BY ts_rank(tsv, q) DESC LIMIT 5""", words, task["project_id"])
        incidents = await self.store.rows(
            """SELECT id, title, status, severity, count, first_seen, last_seen FROM incidents
               WHERE project_id = %s ORDER BY status = 'resolved', last_seen DESC LIMIT 20""", task["project_id"])
        prompt = "\n\n".join([
            f"Question:\n{task['prompt']}",
            *(untrusted(f"documentation {d['path']}", d["content"]) for d in docs),
            untrusted("incidents", json.dumps(incidents, default=str)),
        ])
        out, _, _ = await self.agent(task, ws, "copilot", prompt)
        known = {i["id"]: i["title"] for i in incidents}
        citations = [{"type": "file"} | q | {"url": f"https://github.com/{task['repo_full_name']}/blob/{ws.base}/{q['path']}#L{q['line']}"}
                     for q in await self.quotes(ws, out["files"])]
        citations += [{"type": "incident", "id": i, "title": known[i]} for i in dict.fromkeys(out["incidents"]) if i in known]
        await self.store.status(task["id"], "done", result={"answer": out["answer"], "citations": citations, "grounded": bool(citations)})


async def gather(coros) -> None:
    """Like asyncio.gather, but the first failure stops the others and is raised as itself."""
    try:
        async with asyncio.TaskGroup() as group:
            for c in coros:
                group.create_task(c)
    except* Exception as errors:
        raise errors.exceptions[0] from None

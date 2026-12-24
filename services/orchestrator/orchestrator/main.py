import asyncio
import logging
import os
import signal
from pathlib import Path

import psycopg

from .errors import TaskCancelled, TaskFailed
from .flow import Flow
from .github import github_from_env
from .ingest import index_next
from .notify import Notifier
from .sandbox import Sandbox, remove
from .store import Store

log = logging.getLogger("orchestrator")
LOCK = 7236001  # one orchestrator per database


async def supervise(store: Store, flow: Flow, task: dict, kill) -> None:
    """Runs one task to its end. Cancelling it in the database stops it within a second."""
    async def watch(work: asyncio.Task) -> None:
        while not await store.cancelled(task["id"]):
            await asyncio.sleep(1)
        work.cancel()

    async def timed() -> None:
        async with asyncio.timeout(flow.seconds):
            await flow.run(task)

    work = asyncio.create_task(timed())
    watcher = asyncio.create_task(watch(work))
    report = None
    try:
        await work
    except (TaskCancelled, asyncio.CancelledError):
        pass  # by a person, or because the orchestrator is stopping
    except TaskFailed as err:
        report = str(err)
    except TimeoutError:
        report = f"Stopped after {flow.seconds // 60} minutes."
    except Exception as err:
        log.exception("task %s crashed", task["id"])
        report = f"Internal error: {type(err).__name__}: {str(err)[:500]}"
    finally:
        watcher.cancel()
        await kill(f"label=telemetryops.task={task['id']}")
    if report:
        try:
            await store.status(task["id"], "failed", report=report)
            await flow.notify.send(task, f"Task {task['id']} failed\n{report[:1500]}")
        except TaskCancelled:
            pass
    log.info("task %s ended", task["id"])


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    url = os.environ["DATABASE_URL"]
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as lock:
        await lock.execute("SELECT pg_advisory_lock(%s)", (LOCK,))
        store = Store(url)
        await store.pool.open()
        await remove()
        await store.recover()

        github = github_from_env()
        if not github:
            log.warning("GitHub App is not configured; tasks wait in the queue")
        git_url = os.environ.get("GITHUB_GIT_URL") or "https://github.com"
        limit = int(os.environ.get("MAX_AGENTS") or 4)
        flow = Flow(store, github, Sandbox, Notifier(github), asyncio.Semaphore(limit), Path("/runs"), git_url)
        running: set[asyncio.Task] = set()
        index_after = 0.0
        log.info("ready, up to %d agents", limit)
        while True:
            await lock.execute("SELECT 1")  # losing the lock's connection must stop this process
            Path("/tmp/alive").touch()
            if github and len(running) < limit and (task := await store.claim()):
                log.info("task %s starts (%s)", task["id"], task["kind"])
                job = asyncio.create_task(supervise(store, flow, task, remove))
                running.add(job)
                job.add_done_callback(running.discard)
                continue
            now = asyncio.get_running_loop().time()
            if github and now >= index_after:
                try:
                    if await index_next(store, github, git_url):
                        continue
                except Exception as err:
                    log.warning("indexing failed, next try in a minute: %r", err)
                    index_after = now + 60
            await asyncio.sleep(1)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except asyncio.CancelledError:
        pass

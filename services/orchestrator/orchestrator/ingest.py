"""Keeps a searchable copy of each project's Markdown files from its default branch."""

import logging

from .workspace import Workspace

log = logging.getLogger("orchestrator")
MAX_DOC = 256 * 1024


async def index_next(store, github, git_url: str) -> bool:
    """Indexes one project whose docs changed. Returns whether there was one."""
    project = await store.row(
        """UPDATE projects SET docs_stale = false WHERE id = (
             SELECT id FROM projects WHERE enabled AND docs_stale ORDER BY random() FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING *""")
    if not project:
        return False
    try:
        token = await github.token(project["installation_id"], {"contents": "read"}, project["github_id"])
        async with Workspace(f"{git_url.rstrip('/')}/{project['repo_full_name']}.git", token) as ws:
            await ws.checkout(f"refs/heads/{project['default_branch']}")
            docs = [(p, (await ws.show("HEAD", p)).replace("\0", "")) for p in await ws.files() if p.lower().endswith(".md")]
        async with store.pool.connection() as conn:
            await conn.execute("DELETE FROM documents WHERE project_id = %s", (project["id"],))
            for path, content in docs:
                if len(content.encode()) <= MAX_DOC:
                    await conn.execute("INSERT INTO documents (project_id, path, commit_sha, content) VALUES (%s, %s, %s, %s)",
                                       (project["id"], path, ws.base, content))
        log.info("indexed %d documents of %s at %s", len(docs), project["repo_full_name"], ws.base[:7])
    except BaseException:
        await store.rows("UPDATE projects SET docs_stale = true WHERE id = %s", project["id"])
        raise
    return True

"""What a finished change may do without a person, and what blocks it outright."""

import asyncio
import json
import re

from .workspace import SUBMODULE, Change, Workspace

MAX_DELETIONS = 10

DEPLOY = re.compile(
    r"""(^|/)(
        dockerfile[^/]*|[^/]*\.dockerfile|(docker-)?compose[^/]*\.ya?ml|procfile|jenkinsfile|vagrantfile
        |[^/]*\.(tf|tfvars|hcl|bicep)|serverless\.ya?ml|vercel\.json|netlify\.toml|fly\.toml|render\.yaml
        |app\.ya?ml|cloudbuild\.ya?ml|\.gitlab-ci\.yml|azure-pipelines\.yml|\.travis\.yml|bitbucket-pipelines\.yml
        |\.npmrc|\.mcp\.json|\.pre-commit-config\.yaml
    )$|(^|/)(\.circleci|\.buildkite|\.husky|\.claude|k8s|kubernetes|helm|charts|deploy|deployment|infra|terraform|ansible|pulumi)/""",
    re.X,
)
MIGRATION = re.compile(r"(^|/)(migrations?|alembic)/|\.sql$|(^|/)schema\.prisma$")
MANIFEST = re.compile(
    r"(^|/)(package-lock\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|bun\.lockb?|requirements[^/]*\.(txt|in)"
    r"|pyproject\.toml|setup\.(py|cfg)|pipfile(\.lock)?|poetry\.lock|uv\.lock|go\.(mod|sum)|cargo\.(toml|lock)"
    r"|gemfile(\.lock)?|composer\.(json|lock)|pom\.xml|build\.gradle(\.kts)?|\.gitmodules)$"
)


def dependencies(manifest: str) -> dict:
    """The parts of package.json that install or run something at install time."""
    try:
        data = json.loads(manifest)
        found = {k: v for k, v in data.items() if "dependencies" in k.lower() or k in ("overrides", "resolutions", "workspaces")}
        hooks = {k: v for k, v in data.get("scripts", {}).items() if k in ("preinstall", "install", "postinstall", "prepare")}
        return found | {"install scripts": hooks} if hooks else found
    except (ValueError, AttributeError):
        return {"unreadable": manifest}


async def approval_reasons(ws: Workspace, changes: list[Change]) -> dict[str, str]:
    """Maps each action that needs a person to the files behind it."""
    reasons: dict[str, list[str]] = {}
    for c in changes:
        path = c.path.lower()
        if path.startswith(".github/"):
            reasons.setdefault("change .github", []).append(c.path)
        if DEPLOY.search(path):
            reasons.setdefault("change deploy or infrastructure files", []).append(c.path)
        if MIGRATION.search(path):
            reasons.setdefault("change database migrations", []).append(c.path)
        if MANIFEST.search(path) or SUBMODULE in (c.old_mode, c.new_mode):
            reasons.setdefault("change dependencies", []).append(c.path)
        elif path.rsplit("/", 1)[-1] == "package.json":
            if dependencies(await ws.show(ws.base, c.path) or "{}") != dependencies(await ws.show("HEAD", c.path) or "{}"):
                reasons.setdefault("change dependencies", []).append(c.path)
    deleted = [c.path for c in changes if c.status == "D"]
    if len(deleted) > MAX_DELETIONS:
        reasons[f"delete {len(deleted)} files"] = deleted
    return {action: ", ".join(paths[:20]) for action, paths in reasons.items()}


async def find_secrets(text: bytes) -> list[str]:
    """Rule names of possible secrets. The repo cannot switch rules off with its own config."""
    proc = await asyncio.create_subprocess_exec(
        "gitleaks", "stdin", "--no-banner", "--redact", "--ignore-gitleaks-allow", "--log-level", "error",
        "--gitleaks-ignore-path", "/nonexistent", "--exit-code", "3", "--report-format", "json", "--report-path", "-",
        cwd="/", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, err = await proc.communicate(text)
    if proc.returncode == 0:
        return []
    if proc.returncode != 3:  # never publish an unscanned change
        raise RuntimeError(f"gitleaks failed: {err.decode(errors='replace')[-500:]}")
    return sorted({finding["RuleID"] for finding in json.loads(out)})

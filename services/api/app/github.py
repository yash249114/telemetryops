import hashlib
import hmac
import os
import time
from pathlib import Path

import httpx
import jwt

API_VERSION = "2026-03-10"


def valid_signature(secret: str, body: bytes, header: str | None) -> bool:
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), (header or "").encode())


class GitHub:
    def __init__(self, app_id: str, private_key: str, transport: httpx.AsyncBaseTransport | None = None):
        self.app_id = app_id
        self.private_key = private_key
        self.http = httpx.AsyncClient(
            base_url=os.environ.get("GITHUB_API_URL") or "https://api.github.com",
            headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": API_VERSION},
            timeout=5,
            transport=transport,
        )

    def app_jwt(self) -> str:
        now = int(time.time())
        # Issued in the past to allow for clock drift. GitHub's maximum lifetime is 10 minutes.
        claims = {"iat": now - 60, "exp": now + 540, "iss": self.app_id}
        return jwt.encode(claims, self.private_key, algorithm="RS256")

    async def token(self, installation_id: int, permissions: dict, repository_id: int | None = None) -> str:
        """A token that lives one hour and can do only what is asked for."""
        scope = {"permissions": permissions}
        if repository_id is not None:
            scope["repository_ids"] = [repository_id]
        res = await self.http.post(
            f"/app/installations/{installation_id}/access_tokens",
            headers={"Authorization": f"Bearer {self.app_jwt()}"},
            json=scope,
        )
        res.raise_for_status()
        return res.json()["token"]

    async def installed_repos(self, installation_id: int) -> list[dict]:
        auth = {"Authorization": f"Bearer {await self.token(installation_id, {'metadata': 'read'})}"}
        repos: list[dict] = []
        page = 1
        while True:
            res = await self.http.get(
                "/installation/repositories", headers=auth, params={"per_page": 100, "page": page}
            )
            res.raise_for_status()
            batch = res.json()["repositories"]
            repos += batch
            if len(batch) < 100:
                return repos
            page += 1


def github_from_env() -> GitHub | None:
    app_id = os.environ.get("GITHUB_APP_ID")
    key_path = Path(os.environ.get("GITHUB_PRIVATE_KEY_PATH", ""))
    key = key_path.read_text() if key_path.is_file() else ""
    return GitHub(app_id, key) if app_id and key else None

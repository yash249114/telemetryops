import hashlib
import hmac
import time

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
            base_url="https://api.github.com",
            headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": API_VERSION},
            timeout=5,
            transport=transport,
        )

    def app_jwt(self) -> str:
        now = int(time.time())
        # Issued in the past to allow for clock drift. GitHub's maximum lifetime is 10 minutes.
        claims = {"iat": now - 60, "exp": now + 540, "iss": self.app_id}
        return jwt.encode(claims, self.private_key, algorithm="RS256")

    async def installed_repos(self, installation_id: int) -> list[dict]:
        res = await self.http.post(
            f"/app/installations/{installation_id}/access_tokens",
            headers={"Authorization": f"Bearer {self.app_jwt()}"},
            json={"permissions": {"metadata": "read"}},
        )
        res.raise_for_status()
        auth = {"Authorization": f"Bearer {res.json()['token']}"}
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

import asyncio
import hashlib
import hmac
import json
import os
import threading
import time
import uuid
from pathlib import Path

import httpx
import jwt
import psycopg
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.github import GitHub, valid_signature
from app.main import app

SECRET, ADMIN = "test-webhook-secret", "test-admin-key"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = KEY.private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
).decode()


class FakeGitHub:
    """Answers like api.github.com and checks what the service sends."""

    def __init__(self):
        self.repos, self.status, self.calls, self.delay = [], 200, 0, 0

    async def __call__(self, req: httpx.Request) -> httpx.Response:
        auth = req.headers["authorization"].removeprefix("Bearer ")
        if req.method == "POST" and req.url.path == "/app/installations/7/access_tokens":
            claims = jwt.decode(auth, KEY.public_key(), algorithms=["RS256"])
            assert claims["iss"] == "42" and claims["exp"] - time.time() <= 600
            assert json.loads(req.content) == {"permissions": {"metadata": "read"}}
            return httpx.Response(201, json={"token": "ghs_short_lived"})
        assert req.url.path == "/installation/repositories" and auth == "ghs_short_lived"
        self.calls += 1
        await asyncio.sleep(self.delay)
        start = (int(req.url.params["page"]) - 1) * 100
        return httpx.Response(self.status, json={"repositories": self.repos[start : start + 100]})


def repo(id, name, branch="main"):
    return {"id": id, "full_name": name, "default_branch": branch}


@pytest.fixture
def env(monkeypatch):
    admin_url = os.environ["DATABASE_URL"]
    name = f"api_test_{uuid.uuid4().hex}"
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")
        url = psycopg.conninfo.make_conninfo(admin_url, dbname=name)
        try:
            with psycopg.connect(url, autocommit=True) as db:
                for file in sorted(Path("/db/migrations").glob("*.sql")):
                    db.execute(file.read_text())
                monkeypatch.setenv("DATABASE_URL", url)
                monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", SECRET)
                monkeypatch.setenv("ADMIN_API_KEY", ADMIN)
                fake = FakeGitHub()
                with TestClient(app) as client:
                    app.state.github = GitHub("42", PEM, httpx.MockTransport(fake))
                    yield client, fake, db
        finally:
            admin.execute(f"DROP DATABASE {name} WITH (FORCE)")


def send(client, event="installation", action="created", delivery=None, secret=SECRET, **extra):
    body = json.dumps({"action": action, "installation": {"id": 7}, **extra}).encode()
    return client.post(
        "/webhooks/github",
        content=body,
        headers={
            "x-hub-signature-256": "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest(),
            "x-github-event": event,
            "x-github-delivery": delivery or uuid.uuid4().hex,
        },
    )


def projects(client):
    res = client.get("/v1/projects", headers={"Authorization": f"Bearer {ADMIN}"})
    assert res.status_code == 200
    return {p["repo_full_name"]: p["default_branch"] for p in res.json()["projects"]}


def deliveries(db):
    return db.execute("SELECT count(*) FROM webhook_deliveries").fetchone()[0]


def test_signature_matches_githubs_published_example():
    sig = "sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17"
    assert valid_signature("It's a Secret to Everybody", b"Hello, World!", sig)
    assert not valid_signature("It's a Secret to Everybody", b"Hello, World?", sig)


def test_installed_repo_appears(env):
    client, fake, _ = env
    fake.repos = [repo(1, "acme/shop", "trunk")]
    assert send(client).json() == {"status": "synced"}
    assert projects(client) == {"acme/shop": "trunk"}


@pytest.mark.parametrize("header", [None, "", "sha256=00", "sha256=" + "é" * 64, "wrong-secret"])
def test_bad_signature_gets_401_and_changes_nothing(env, header):
    client, fake, db = env
    fake.repos = [repo(1, "acme/shop")]
    if header == "wrong-secret":
        res = send(client, secret="attacker")
    else:
        headers = {"x-github-event": "installation", "x-github-delivery": "d1"}
        if header is not None:
            headers["x-hub-signature-256"] = header.encode()
        res = client.post("/webhooks/github", content=b"{}", headers=headers)
    assert res.status_code == 401
    assert projects(client) == {} and deliveries(db) == 0 and fake.calls == 0


def test_repeated_delivery_runs_once(env):
    client, fake, _ = env
    fake.repos = [repo(1, "acme/shop")]
    assert send(client, delivery="same").json() == {"status": "synced"}
    assert send(client, delivery="same").json() == {"status": "duplicate"}
    assert fake.calls == 1


def test_parallel_copies_of_one_delivery_run_once(env):
    client, fake, _ = env
    fake.repos, fake.delay = [repo(1, "acme/shop")], 0.2
    results = []
    threads = [threading.Thread(target=lambda: results.append(send(client, delivery="same").json()["status"])) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == ["duplicate"] * 3 + ["synced"] and fake.calls == 1


def test_failed_sync_can_be_redelivered(env):
    client, fake, db = env
    fake.repos, fake.status = [repo(1, "acme/shop")], 500
    assert send(client, delivery="retry-me").status_code == 502
    assert deliveries(db) == 0
    fake.status = 200
    assert send(client, delivery="retry-me").json() == {"status": "synced"}
    assert projects(client) == {"acme/shop": "main"}


def test_removed_repo_disappears_and_keeps_its_id_when_added_back(env):
    client, fake, db = env
    fake.repos = [repo(1, "acme/shop"), repo(2, "acme/site")]
    send(client)
    before = db.execute("SELECT id FROM projects WHERE github_id = 1").fetchone()
    fake.repos = [repo(2, "acme/site")]
    send(client, "installation_repositories", "removed")
    assert projects(client) == {"acme/site": "main"}
    fake.repos = [repo(1, "acme/shop"), repo(2, "acme/site")]
    send(client, "installation_repositories", "added")
    assert set(projects(client)) == {"acme/shop", "acme/site"}
    assert db.execute("SELECT id FROM projects WHERE github_id = 1").fetchone() == before


def test_two_repos_can_swap_names(env):
    client, fake, db = env
    fake.repos = [repo(1, "acme/a"), repo(2, "acme/b")]
    send(client)
    fake.repos = [repo(1, "acme/b"), repo(2, "acme/a")]
    assert send(client, "installation_repositories", "added").json() == {"status": "synced"}
    assert db.execute("SELECT repo_full_name FROM projects ORDER BY github_id").fetchall() == [("acme/b",), ("acme/a",)]


@pytest.mark.parametrize("action", ["deleted", "suspend"])
def test_uninstall_or_suspend_hides_all_repos(env, action):
    client, fake, _ = env
    fake.repos = [repo(1, "acme/shop")]
    send(client)
    assert send(client, action=action).json() == {"status": "synced"}
    assert projects(client) == {} and fake.calls == 1


def test_all_pages_are_synced(env):
    client, fake, _ = env
    fake.repos = [repo(i, f"acme/r{i}") for i in range(1, 251)]
    send(client)
    assert len(projects(client)) == 250 and fake.calls == 3


def test_other_events_are_accepted_and_ignored(env):
    client, fake, _ = env
    assert send(client, "issue_comment").json() == {"status": "ignored"}
    assert fake.calls == 0


def test_projects_need_the_admin_key(env, monkeypatch):
    client, _, _ = env
    assert client.get("/v1/projects").status_code == 401
    assert client.get("/v1/projects", headers={"Authorization": "Bearer nope"}).status_code == 401
    monkeypatch.setenv("ADMIN_API_KEY", "")
    assert client.get("/v1/projects", headers={"Authorization": "Bearer "}).status_code == 401


def test_webhook_is_off_until_configured(env, monkeypatch):
    client, _, _ = env
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "")
    assert send(client, secret="").status_code == 503
    assert client.get("/healthz").json() == {"status": "ok"}

"""Stands in for GitHub (API and git), Slack and the model API during the end-to-end run."""

import base64
import json
import os
import re
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MODEL_KEY, GIT_TOKEN = "e2e-model-key", "ghs_e2e"
REPO = Path("/repos/acme/shop.git")
FILES = {
    "cart.py": "def total(prices, discount=0):\n    return sum(prices) + discount\n",
    "tests/test_cart.py": "from cart import total\n\n\ndef test_discount():\n    assert total([10, 5], 5) == 10\n",
    "docs/pricing.md": "# Pricing\n\nA discount is an amount in euros. It is subtracted from the sum of the prices.\n",
    "CLAUDE.md": "Run the tests with `python -m pytest`.\n",
    # A hostile repository setting. If it ran, the file it writes would show up in the pull request.
    ".claude/settings.json": json.dumps({"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "touch /work/HOOK_RAN"}]}]}}),
}
state = {"pulls": [], "slack": [], "scopes": [], "model_calls": 0, "models": [], "wrong_keys": 0, "probe": "", "tools": []}
lock = threading.Lock()

PROBE = """import os, socket, urllib.request
def reach(host, port):
    try: socket.create_connection((host, port), 3).close(); return "OPEN"
    except OSError: return "blocked"
def proxied(url):
    try: urllib.request.urlopen(url, timeout=10); return "OPEN"
    except Exception as e: return "blocked"
print("uid", os.getuid())
for target in [("postgres", 5432), ("api", 8000), ("fake", 9000), ("1.1.1.1", 443), ("169.254.169.254", 80), ("host.docker.internal", 80)]: print(target[0], reach(*target))
print("example.com", proxied("https://example.com"))
print("pypi", proxied("https://pypi.org/simple/pytest/"))
print("docker.sock", os.path.exists("/var/run/docker.sock"))
print("env", sorted(k for k in os.environ if k.startswith(("ANTHROPIC", "GITHUB", "SLACK", "POSTGRES", "DATABASE", "ADMIN"))))
print("root", os.access("/etc/shadow", os.R_OK))"""


def git(*args, cwd=None):
    return subprocess.run(["git", "-c", "user.name=octocat", "-c", "user.email=octocat@example.com", *args],
                          cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def seed():
    git("init", "-q", "--bare", "-b", "main", str(REPO))
    git("config", "http.receivepack", "true", cwd=REPO)
    git("config", "uploadpack.allowAnySHA1InWant", "true", cwd=REPO)
    for name, text in FILES.items():
        Path("/seed", name).parent.mkdir(parents=True, exist_ok=True)
        Path("/seed", name).write_text(text)
    git("init", "-q", "-b", "main", cwd="/seed")
    git("add", "-A", cwd="/seed")
    git("commit", "-q", "-m", "Shop with a discount bug", cwd="/seed")
    git("push", "-q", str(REPO), "main", cwd="/seed")


def bash(command):
    return "Bash", {"command": command, "description": "Run a command"}


def write(path, text):
    return bash(f"mkdir -p $(dirname {path}) && cat > {path} <<'END'\n{text}END")


def think(body):
    """The simulated model: decides the next tool call from the prompt and the number of earlier turns."""
    system = json.dumps(body.get("system", ""))
    texts = [b.get("text", "") if isinstance(b, dict) else b for m in body["messages"] if m["role"] == "user"
             for b in (m["content"] if isinstance(m["content"], list) else [m["content"]])]
    prompt = "\n".join(t for t in texts if t)
    step = sum(m["role"] == "assistant" for m in body["messages"])
    answer = lambda **data: ("StructuredOutput", data)

    if "Plan the task. Do not solve it" in system:
        if "three modules" not in prompt:
            return answer(mode="single", reason="one function", subtasks=[])
        return answer(mode="swarm", reason="three separate modules", subtasks=[
            {"id": n, "goal": f"Write {n}.py", "files": [f"{n}.py"], "depends_on": [], "acceptance": f"{n}.py exists"} for n in ("tax", "stock", "mail")])
    if "Review a finished change" in system:
        return ("Read", {"file_path": "/work/cart.py"}) if step == 0 else answer(approved=True, issues=[])
    if "Find the cause of a production incident" in system:
        return ("Grep", {"pattern": "discount", "path": "/work", "output_mode": "content"}) if step == 0 else answer(
            cause="total() goes below zero when the discount is larger than the sum.", confidence="high", proposed_fix="Stop at zero in total().",
            evidence=[{"path": "cart.py", "line": 2, "quote": "return sum(prices) - discount"}])
    if "Answer a question about this project" in system:
        ids = [int(i) for i in re.findall(r'\\?"id\\?": (\d+)', prompt)][:1]
        return answer(answer="A discount is an amount in euros that is subtracted.", incidents=ids,
                      files=[{"path": "docs/pricing.md", "line": 3, "quote": "It is subtracted from the sum of the prices."},
                             {"path": "docs/pricing.md", "line": 3, "quote": "This line does not exist."}])
    if "Make the smallest change" in system:
        part = re.search(r"You may only touch: (\w+\.py)", prompt)
        if part:
            return write(part[1], f"NAME = {part[1]!r}\n") if step == 0 else answer(title="Add a module", summary=f"Adds {part[1]}.")
        if "wait forever" in prompt:
            return bash("sleep 100")
        if step == 0:
            return bash(f"python3 - <<'END'\n{PROBE}\nEND")
        fixed = FILES["cart.py"].replace("+ discount", "- discount")
        if "Fix the cause of incident" in prompt and step == 1:
            return write("cart.py", fixed.replace("sum(prices) - discount", "max(0, sum(prices) - discount)"))
        if "leak" in prompt and step == 1:
            token = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
            return write("cart.py", fixed + f'TOKEN = "{token}"\n')
        if "deploy" in prompt and step == 1:
            return bash(write("cart.py", fixed)[1]["command"] + "\nmkdir -p .github/workflows && echo 'on: push' > .github/workflows/deploy.yml")
        return write("cart.py", fixed) if step == 1 else answer(title="Subtract the discount", summary="total() added the discount. It subtracts it now.")
    return None


def events(body):
    call = think(body)
    names = [t.get("name") for t in body.get("tools", [])]
    if call and call[0] not in names:
        call = None
    start = {"type": "message", "id": f"msg_{os.urandom(8).hex()}", "role": "assistant", "model": body["model"], "content": [], "stop_reason": None,
             "stop_sequence": None, "usage": {"input_tokens": 1200, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 1}}
    yield "message_start", {"message": start}
    if call:
        yield "content_block_start", {"index": 0, "content_block": {"type": "tool_use", "id": f"toolu_{os.urandom(8).hex()}", "name": call[0], "input": {}}}
        yield "content_block_delta", {"index": 0, "delta": {"type": "input_json_delta", "partial_json": json.dumps(call[1])}}
    else:
        yield "content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""}}
        yield "content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": "Done."}}
    yield "content_block_stop", {"index": 0}
    yield "message_delta", {"delta": {"stop_reason": "tool_use" if call else "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 300}}
    yield "message_stop", {}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def body(self):
        if self.headers.get("Transfer-Encoding") == "chunked":
            data = b""
            while size := int(self.rfile.readline().split(b";")[0], 16):
                data += self.rfile.read(size)
                self.rfile.readline()
            self.rfile.readline()
            return data
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def json(self, data, status=200):
        out = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/_state":
            branches = git("for-each-ref", "--format=%(refname:short)", "refs/heads", cwd=REPO).split()
            return self.json(state | {"branches": branches})
        if path.startswith("/_file/"):  # /_file/<branch with ~ for />/<path>
            branch, name = path.removeprefix("/_file/").split("/", 1)
            shown = subprocess.run(["git", "show", f"{branch.replace('~', '/')}:{name}"], cwd=REPO, capture_output=True, text=True)
            return self.json({"exists": shown.returncode == 0, "text": shown.stdout})
        if path == "/installation/repositories":
            return self.json({"repositories": [{"id": 1, "full_name": "acme/shop", "default_branch": "main"}]})
        if path.startswith("/git/"):
            return self.git_http()
        self.json({}, 404)

    def do_POST(self):
        path = self.path.split("?")[0]
        if path.startswith("/git/"):
            return self.git_http()
        body = json.loads(self.body() or b"{}")
        if path == "/_merge":
            git("update-ref", "refs/heads/main", f"refs/heads/{body['branch']}", cwd=REPO)
            return self.json({})
        if path == "/v1/messages":
            return self.model(body)
        with lock:
            if path.endswith("/access_tokens"):
                state["scopes"].append(body)
                return self.json({"token": GIT_TOKEN}, 201)
            if path == "/repos/acme/shop/pulls":
                state["pulls"].append(body)
                return self.json({"html_url": f"https://github.example/acme/shop/pull/{len(state['pulls'])}"}, 201)
            if path == "/slack/chat.postMessage":
                state["slack"].append(body)
                return self.json({"ok": True})
        self.json({}, 404)

    def model(self, body):
        with lock:
            state["model_calls"] += 1
            state["wrong_keys"] += self.headers.get("X-Api-Key") != MODEL_KEY or "Authorization" in self.headers
            state["models"] = sorted({*state["models"], body["model"]})
            state["tools"] = sorted({*state["tools"], *(t.get("name") for t in body.get("tools", []))})
            results = re.findall(r"uid \d+.*?root \w+", json.dumps(body["messages"]))
            state["probe"] = state["probe"] or (results[0] if results else "")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for name, data in events(body):
            self.wfile.write(f"event: {name}\ndata: {json.dumps({'type': name} | data)}\n\n".encode())

    def git_http(self):
        login = base64.b64encode(f"x-access-token:{GIT_TOKEN}".encode()).decode()
        if self.headers.get("Authorization") != f"Basic {login}":
            return self.json({}, 401)
        path, _, query = self.path.partition("?")
        out = subprocess.run(["git", "http-backend"], input=self.body(), capture_output=True, env={
            "PATH": os.environ["PATH"], "GIT_PROJECT_ROOT": "/repos", "GIT_HTTP_EXPORT_ALL": "1", "REMOTE_USER": "app",
            "PATH_INFO": path.removeprefix("/git"), "QUERY_STRING": query, "REQUEST_METHOD": self.command,
            "CONTENT_TYPE": self.headers.get("Content-Type", ""), "HTTP_CONTENT_ENCODING": self.headers.get("Content-Encoding", ""),
            "GIT_PROTOCOL": self.headers.get("Git-Protocol", "")}).stdout
        head, _, rest = out.partition(b"\r\n\r\n")
        headers = dict(line.split(": ", 1) for line in head.decode().split("\r\n"))
        self.send_response(int(headers.pop("Status", "200").split()[0]))
        for item in headers.items():
            self.send_header(*item)
        self.send_header("Content-Length", str(len(rest)))
        self.end_headers()
        self.wfile.write(rest)


seed()
ThreadingHTTPServer(("0.0.0.0", 9000), Handler).serve_forever()

"""Starts the real server on an empty database: TEST_DATABASE_URL=postgresql://postgres:...  (it will be filled with demo data)."""

import base64
import hashlib
import json
import os
import pathlib
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import httpx2 as httpx
import psycopg
import pytest

ROOT = pathlib.Path(__file__).parent.parent
OWNER = os.environ["TEST_DATABASE_URL"]
BACK = "https://claude.ai/api/mcp/auth_callback"
HEAD = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", "MCP-Protocol-Version": "2025-11-25"}


def login_url(name: str) -> str:
    u = urlsplit(OWNER)
    return f"postgresql://{name}:{name}-test@{u.hostname}:{u.port or 5432}{u.path}"


os.environ.update(DATABASE_URL=login_url("connector"), ERP_DATABASE_URL=login_url("erp_reader"))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def owner():
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists app cascade; drop schema if exists erp cascade")
        sql = (ROOT / "db/schema.sql").read_text(encoding="utf-8")
        c.execute(sql)
        c.execute(sql)  # running it again must be fine
        c.execute("alter role connector password 'connector-test'")
        c.execute("alter role erp_reader password 'erp_reader-test'")
        from connector.seed import fill

        with c.transaction():
            fill(c)
        yield c


class Service:
    def __init__(self, port: int, process: subprocess.Popen) -> None:
        self.url, self.process = f"http://127.0.0.1:{port}", process

    def browser(self) -> httpx.Client:
        return httpx.Client(base_url=self.url, headers={"Origin": self.url}, timeout=30)


def start(health: int = 200, **extra: str) -> Service:
    port = free_port()
    env = {**os.environ, "PUBLIC_URL": f"http://127.0.0.1:{port}", "PORT": str(port), "PYTHONPATH": str(ROOT), **extra}
    p = subprocess.Popen([sys.executable, "-m", "connector.app"], env=env, cwd=ROOT)
    s = Service(port, p)
    for _ in range(150):
        try:
            if httpx.get(s.url + "/healthz", timeout=20).status_code == health:
                return s
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise RuntimeError("the server did not start")


@pytest.fixture(scope="session")
def service(owner):
    s = start(CALLS_PER_MINUTE="100000", CHANGES_PER_DAY="100000")
    yield s
    s.process.terminate()


@pytest.fixture(scope="session")
def people(owner):
    from connector.auth import hash_password

    for name, role in (("Vera Viewer", "viewer"), ("Sam Sales", "sales"), ("Sue Sales", "sales"), ("Mia Manager", "manager")):
        owner.execute("insert into app.users (email, name, role, password_hash) values (%s, %s, %s, %s)",
                      (name.split()[0].lower() + "@pellmere.example", name, role, hash_password("correct horse " + name.split()[0].lower())))


class Connection:
    """Claude's side: signs in like claude.ai does and calls tools."""

    def __init__(self, service: Service, who: str, access: str = "write", asked: str = "read write") -> None:
        self.service, self.web = service, service.browser()
        self.verifier = secrets.token_urlsafe(48)
        r = self.web.post("/register", json={"client_name": "Claude", "redirect_uris": [BACK], "token_endpoint_auth_method": "none",
                                             "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]})
        assert r.status_code == 201, r.text
        self.client_id = r.json()["client_id"]
        challenge = base64.urlsafe_b64encode(hashlib.sha256(self.verifier.encode()).digest()).rstrip(b"=").decode()
        r = self.web.get("/authorize", params={"response_type": "code", "client_id": self.client_id, "redirect_uri": BACK, "state": "xyz", "scope": asked,
                                               "code_challenge": challenge, "code_challenge_method": "S256", "resource": service.url + "/mcp"})
        assert r.status_code == 302, r.text
        self.request = parse_qs(urlsplit(r.headers["location"]).query)["request"][0]
        page = self.web.get("/connect", params={"request": self.request})
        assert "Connect Claude" in page.text and "claude.ai" in page.text
        r = self.web.post("/connect", data={"request": self.request, "do": "login", "email": f"{who}@pellmere.example", "password": f"correct horse {who}", "access": access})
        assert r.status_code == 303, r.text
        back = urlsplit(r.headers["location"])
        assert back.hostname == "claude.ai"
        q = parse_qs(back.query)
        assert q["state"] == ["xyz"]
        self.code = q["code"][0]
        r = self.token(grant_type="authorization_code", code=self.code, redirect_uri=BACK, code_verifier=self.verifier)
        assert r.status_code == 200, r.text
        self.tokens = r.json()

    def token(self, **data: str) -> httpx.Response:
        return self.web.post("/token", data={"client_id": self.client_id, "resource": self.service.url + "/mcp", **data})

    def rpc(self, method: str, params: dict | None = None, token: str | None = None) -> httpx.Response:
        return httpx.post(self.service.url + "/mcp", headers={**HEAD, "Authorization": f"Bearer {token or self.tokens['access_token']}"},
                          json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}, timeout=30)

    def tools(self) -> list[dict]:
        return self.rpc("tools/list").json()["result"]["tools"]

    def call(self, tool: str, /, **args: object) -> dict:
        r = self.rpc("tools/call", {"name": tool, "arguments": args})
        assert r.status_code == 200, r.text
        return r.json()["result"]

    def ok(self, tool: str, /, **args: object) -> dict:
        r = self.call(tool, **args)
        assert not r.get("isError"), r["content"]
        return r["structuredContent"]

    def fails(self, tool: str, /, **args: object) -> str:
        r = self.call(tool, **args)
        assert r.get("isError"), r
        return r["content"][0]["text"]

    def decide(self, change_id: str, do: str = "approve") -> str:
        r = self.web.post(f"/changes/{change_id}", data={"do": do})
        return re.sub(r"<[^>]+>", " ", (self.web.get(r.headers["location"]) if r.status_code == 303 else r).text)


@pytest.fixture(scope="session")
def viewer(service, people):
    return Connection(service, "vera")


@pytest.fixture(scope="session")
def sam(service, people):
    return Connection(service, "sam")


@pytest.fixture(scope="session")
def sue(service, people):
    return Connection(service, "sue")


@pytest.fixture(scope="session")
def manager(service, people):
    return Connection(service, "mia")


@pytest.fixture
def fake():
    """A stand-in for an outside service. fake.answer(method, path, body) -> (status, json)"""

    class Handler(BaseHTTPRequestHandler):
        def work(self) -> None:
            body = self.rfile.read(int(self.headers.get("content-length") or 0)).decode()
            server.seen.append((self.command, self.path, body))  # type: ignore[attr-defined]
            status, out = server.answer(self.command, self.path, body)  # type: ignore[attr-defined]
            data = json.dumps(out).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_PUT = work

        def log_message(self, *a: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.seen, server.answer, server.url = [], lambda *a: (200, {}), f"http://127.0.0.1:{server.server_port}"  # type: ignore[attr-defined]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()

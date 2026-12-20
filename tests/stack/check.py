"""Talks to https://localhost like Claude does. Keeps the tokens in a file between runs."""

import base64
import hashlib
import json
import os
import pathlib
import re
import sys
import time
from urllib.parse import parse_qs, urlsplit

import httpx2 as httpx

URL, BACK, SAVED = "https://localhost", "https://claude.ai/api/mcp/auth_callback", pathlib.Path("backups/.test-token")
web = httpx.Client(base_url=URL, verify=False, headers={"Origin": URL}, timeout=30)  # noqa: S501  (Caddy's own certificate)


def sign_in() -> str:
    verifier = "v" * 60
    cid = web.post("/register", json={"client_name": "Claude", "redirect_uris": [BACK], "token_endpoint_auth_method": "none"}).json()["client_id"]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    r = web.get("/authorize", params={"response_type": "code", "client_id": cid, "redirect_uri": BACK, "code_challenge": challenge, "code_challenge_method": "S256", "resource": URL + "/mcp"})
    request = parse_qs(urlsplit(r.headers["location"]).query)["request"][0]
    r = web.post("/connect", data={"request": request, "do": "login", "email": "dana@pellmere.example", "password": os.environ["PASSWORD"], "access": "write"})
    assert r.status_code == 303, re.sub("<style>.*?</style>", "", r.text, flags=re.S)
    code = parse_qs(urlsplit(r.headers["location"]).query)["code"][0]
    r = web.post("/token", data={"grant_type": "authorization_code", "code": code, "client_id": cid, "redirect_uri": BACK, "code_verifier": verifier, "resource": URL + "/mcp"})
    return r.json()["access_token"]


def post(name: str, **args: object) -> httpx.Response:
    return web.post("/mcp", headers={"Authorization": f"Bearer {SAVED.read_text()}", "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"},
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})


def call(name: str, **args: object) -> dict:
    for _ in range(10):  # the app needs a moment after a restart
        r = post(name, **args)
        if r.status_code == 200 and not r.json()["result"].get("isError"):
            return r.json()["result"]["structuredContent"]
        time.sleep(1)
    raise AssertionError(r.text)


match sys.argv[1]:
    case "all":
        SAVED.parent.mkdir(exist_ok=True)
        assert httpx.post(URL + "/mcp", json={}, verify=False).status_code == 401  # noqa: S501
        SAVED.write_text(sign_in())
        s = call("suggest_note", contact_id="C101", text="Stack test")
        assert "Stack test" not in json.dumps(call("get_contact", contact_id="C101"))
        assert web.post(urlsplit(s["approve_here"]).path, data={"do": "approve"}).status_code == 303
        assert "Stack test" in json.dumps(call("get_contact", contact_id="C101"))
        assert call("find_orders")["matches"] == 300
    case "read":
        assert "Stack test" in json.dumps(call("get_contact", contact_id="C101")) and call("find_orders")["matches"] == 300
    case "empty":
        assert call("find_contacts")["matches"] == 0
    case "blocked":
        assert post("find_contacts").status_code == 401
        SAVED.unlink()
print("   ok ", sys.argv[1])

"""Sign-in for Claude (OAuth 2.1) and for the approval page. Built on the official MCP SDK."""

import hashlib
import hmac
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from anyio.to_thread import run_sync
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from . import config, db

RESOURCE = config.PUBLIC_URL + "/mcp"
SCOPES = ["read", "write"]


def digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return salt.hex() + ":" + hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1).hex()


def check_password(password: str, stored: str | None) -> bool:
    salt, _, want = (stored or "00" * 16 + ":" + "00" * 64).partition(":")
    got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()
    return hmac.compare_digest(got, want) and stored is not None


def redirect_ok(uri: str) -> bool:
    u = urlsplit(uri)
    return uri in config.REDIRECTS or (u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1"))


def issue(kind: str, lives: timedelta, **cols: Any) -> str:
    """Creates a secret, stores only its hash."""
    secret = secrets.token_urlsafe(32)
    cols["data"] = db.js(cols.get("data") or {})
    names = ", ".join(cols)
    db.rows(f"insert into app.grants (hash, kind, expires_at, {names}) values (%s, %s, %s{', %s' * len(cols)})",
            (digest(secret), kind, datetime.now(UTC) + lives, *cols.values()))
    return secret


def find(kind: str, secret: str) -> dict[str, Any] | None:
    return db.row("select * from app.grants where hash = %s and kind = %s and used_at is null and expires_at > now()", (digest(secret), kind))


def use(kind: str, secret: str) -> dict[str, Any] | None:
    """Takes a one-time secret. Only the first caller gets it."""
    return db.row("update app.grants set used_at = now() where hash = %s and kind = %s and used_at is null and expires_at > now() returning *",
                  (digest(secret), kind))


def stop_family(family: str) -> None:
    db.rows("update app.grants set used_at = now() where family = %s and used_at is null", (family,))


def token_pair(user_id: int, client_id: str | None, scopes: list[str], family: str) -> OAuthToken:
    common = {"user_id": user_id, "client_id": client_id, "scopes": scopes, "resource": RESOURCE, "family": family}
    return OAuthToken(access_token=issue("access", timedelta(seconds=config.ACCESS_SECONDS), **common), token_type="Bearer",
                      expires_in=config.ACCESS_SECONDS, scope=" ".join(scopes),
                      refresh_token=issue("refresh", timedelta(days=config.REFRESH_DAYS), **common))


class Provider(OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]):
    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        r = await run_sync(db.row, "select data from app.clients where id = %s", (client_id,))
        return OAuthClientInformationFull.model_validate(r["data"]) if r else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if not client_info.redirect_uris or not all(redirect_ok(str(u)) for u in client_info.redirect_uris):
            raise RegistrationError("invalid_redirect_uri", "This server only accepts sign-ins from Claude.")
        data = client_info.model_dump(mode="json", exclude_none=True)
        if len(str(data)) > 8000:
            raise RegistrationError("invalid_client_metadata", "Too much data.")
        recent = await run_sync(db.row, "select count(*) n from app.clients where created_at > now() - interval '1 hour'")
        if recent and recent["n"] >= 200:
            raise RegistrationError("invalid_client_metadata", "Too many new connections. Please try again in an hour.")
        await run_sync(db.rows, "insert into app.clients (id, data) values (%s, %s)", (client_info.client_id, db.js(data)))

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if params.resource and params.resource.rstrip("/").lower() != RESOURCE.lower():
            raise AuthorizeError("invalid_request", "This sign-in is for a different server.")
        data = {**params.model_dump(mode="json"), "redirect_uri": str(params.redirect_uri), "name": (client.client_name or "An app")[:60]}
        secret = await run_sync(lambda: issue("request", timedelta(minutes=10), client_id=client.client_id, data=data))
        return f"{config.PUBLIC_URL}/connect?request={secret}"

    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str) -> AuthorizationCode | None:
        r = await run_sync(db.row, "select * from app.grants where hash = %s and kind = 'code'", (digest(authorization_code),))
        if not r or r["client_id"] != client.client_id:
            return None
        if r["used_at"]:  # somebody tries a code twice: stop everything that came from it
            await run_sync(stop_family, r["family"])
            return None
        return AuthorizationCode(code=authorization_code, scopes=r["scopes"], expires_at=r["expires_at"].timestamp(), client_id=r["client_id"],
                                 code_challenge=r["data"]["code_challenge"], redirect_uri=r["data"]["redirect_uri"],
                                 redirect_uri_provided_explicitly=r["data"]["redirect_uri_provided_explicitly"],
                                 resource=r["resource"], subject=str(r["user_id"]))

    async def exchange_authorization_code(self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode) -> OAuthToken:
        r = await run_sync(use, "code", authorization_code.code)
        if not r:
            raise TokenError("invalid_grant", "This code was already used or is too old.")
        return await run_sync(token_pair, r["user_id"], client.client_id, r["scopes"], r["family"])

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        r = await run_sync(db.row, "select * from app.grants where hash = %s and kind = 'refresh'", (digest(refresh_token),))
        if not r or r["client_id"] != client.client_id:
            return None
        if r["used_at"]:  # an old token came back, so it may be stolen
            await run_sync(stop_family, r["family"])
            return None
        return RefreshToken(token=refresh_token, client_id=r["client_id"], scopes=r["scopes"], expires_at=int(r["expires_at"].timestamp()),
                            resource=r["resource"], subject=str(r["user_id"]))

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken:
        r = await run_sync(use, "refresh", refresh_token.token)
        if not r:
            raise TokenError("invalid_grant", "Please sign in again.")
        keep = [s for s in (scopes or r["scopes"]) if s in r["scopes"]]
        return await run_sync(token_pair, r["user_id"], client.client_id, keep, r["family"])

    async def load_access_token(self, token: str) -> AccessToken | None:
        # The person is read again on every call, so a blocked user or a changed role counts at once.
        r = await run_sync(db.row, """select g.*, u.email, u.name, u.role, u.workspace, c.data->>'client_name' as via
            from app.grants g join app.users u on u.id = g.user_id left join app.clients c on c.id = g.client_id
            where g.hash = %s and g.kind = 'access' and g.used_at is null and g.expires_at > now() and u.active""", (digest(token),))
        if not r:
            return None
        person = {k: r[k] for k in ("user_id", "email", "name", "role", "workspace")}
        return AccessToken(token=token, client_id=r["client_id"] or "demo", scopes=r["scopes"], expires_at=int(r["expires_at"].timestamp()),
                           resource=r["resource"], subject=str(r["user_id"]), claims={**person, "via": r["via"] or "demo page"})

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        r = await run_sync(db.row, "select family from app.grants where hash = %s", (digest(token.token),))
        if r:
            await run_sync(stop_family, r["family"])


def finish(request: dict[str, Any], user_id: int, write: bool) -> str:
    """The person said yes: gives Claude a one-time code and returns the address to go back to."""
    d = request["data"]
    asked = d.get("scopes") or SCOPES
    scopes = ["read"] + (["write"] if write and "write" in asked else [])
    code = issue("code", timedelta(minutes=5), user_id=user_id, client_id=request["client_id"], scopes=scopes, resource=RESOURCE,
                 family=secrets.token_hex(16), data=d)
    return construct_redirect_uri(d["redirect_uri"], code=code, state=d.get("state"))


class Attempts:
    """Slows down password guessing with a 15 minute break: 5 wrong tries for one person from one place,
    20 from one place (an office shares one address), 50 for one person from anywhere."""

    def __init__(self) -> None:
        self.failed: dict[str, list[float]] = {}

    @staticmethod
    def keys(email: str, ip: str) -> dict[str, int]:
        return {f"{email} {ip}": 5, ip: 20, email: 50}

    def blocked(self, email: str, ip: str) -> bool:
        now = time.time()
        self.failed = {k: v for k, v in self.failed.items() if v[-1] > now - 900}
        return any(sum(t > now - 900 for t in self.failed.get(k, [])) >= most for k, most in self.keys(email, ip).items())

    def add(self, email: str, ip: str) -> None:
        for k in self.keys(email, ip):
            self.failed.setdefault(k, []).append(time.time())


attempts = Attempts()

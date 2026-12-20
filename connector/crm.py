"""Contacts and notes: from the Google Sheet if one is connected, otherwise from the database."""

import json
import threading
import time
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import quote

import httpx2 as httpx
import jwt

from . import config, db

STATUSES = ["new", "talking", "quote sent", "won", "lost"]
FIELDS = ["company", "name", "email", "phone", "status", "owner", "next_step", "next_date"]


class Unavailable(Exception):
    """The CRM did not answer. The message is safe to show."""


class Conflict(Exception):
    """Somebody changed the contact in the meantime."""


class Database:
    def all(self, ws: str) -> list[dict[str, Any]]:
        return [clean(r) for r in db.rows(f"select id, {', '.join(FIELDS)} from app.contacts where workspace = %s order by id", (ws,))]

    def notes(self, ws: str, contact_id: str) -> list[dict[str, Any]]:
        return db.rows("""select to_char(at, 'YYYY-MM-DD') as date, author, text from app.notes
            where workspace = %s and contact_id = %s order by at desc, id desc limit 20""", (ws, contact_id))

    def create(self, ws: str, contact_id: str, data: dict[str, Any]) -> None:
        values = [data.get(f) or None if f == "next_date" else data.get(f, "") for f in FIELDS]
        db.rows(f"insert into app.contacts (workspace, id, {', '.join(FIELDS)}) values (%s, %s{', %s' * len(FIELDS)})", (ws, contact_id, *values))

    def update(self, ws: str, contact_id: str, before: dict[str, Any], after: dict[str, Any]) -> None:
        keys = [k for k in after if k in FIELDS]
        null = lambda k, v: v or None if k == "next_date" else v  # noqa: E731
        done = db.rows(f"""update app.contacts set {', '.join(f'{k} = %s' for k in keys)} where workspace = %s and id = %s
            and {' and '.join(f'{k} is not distinct from %s' for k in keys)} returning id""",
            (*[null(k, after[k]) for k in keys], ws, contact_id, *[null(k, before[k]) for k in keys]))
        if not done:
            raise Conflict

    def add_note(self, ws: str, contact_id: str, author: str, text: str) -> None:
        db.rows("insert into app.notes (workspace, contact_id, author, text) values (%s, %s, %s, %s)", (ws, contact_id, author, text))


class Sheet:
    """A Google Sheet with two tabs. Contacts: ID + FIELDS. Notes: Date, Contact ID, Author, Text."""

    HEAD = ["id", *FIELDS]

    def __init__(self) -> None:
        self.key = json.loads(open(config.GOOGLE_KEY_FILE, encoding="utf-8").read())
        self.token, self.token_until = "", 0.0
        self.cache: tuple[float, list[dict[str, Any]]] = (0.0, [])
        self.lock = threading.Lock()
        self.http = httpx.Client(timeout=10)

    def call(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        for attempt in range(3):
            try:
                if time.time() > self.token_until:
                    now = int(time.time())
                    claim = jwt.encode({"iss": self.key["client_email"], "scope": "https://www.googleapis.com/auth/spreadsheets",
                                        "aud": self.key["token_uri"], "iat": now, "exp": now + 3600}, self.key["private_key"], algorithm="RS256")
                    r = self.http.post(self.key["token_uri"], data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": claim})
                    r.raise_for_status()
                    self.token, self.token_until = r.json()["access_token"], now + 3000
                r = self.http.request(method, f"{config.GOOGLE_API}/v4/spreadsheets/{config.SHEET_ID}/values/{path}",
                                      headers={"Authorization": f"Bearer {self.token}"}, **kw)
                if r.status_code < 400:
                    return r.json()
                # Adding a row twice would be worse than an error, so only reading is tried again after a server error
                if r.status_code != 429 and not (r.status_code >= 500 and method == "GET"):
                    raise Unavailable("Google Sheets refused the request. Check that the sheet is shared with the service account.")
            except httpx.HTTPError as e:
                if method != "GET":
                    raise Unavailable("Google Sheets did not answer. Please look at the sheet before you try again.") from e
            if attempt < 2:
                time.sleep(1 + attempt)
        raise Unavailable("Google Sheets does not answer right now. Please try again in a minute.")

    def table(self, tab: str) -> list[list[str]]:
        return self.call("GET", quote(f"{tab}!A1:Z5000")).get("values", [])

    def all(self, ws: str, fresh: bool = False) -> list[dict[str, Any]]:
        with self.lock:
            if fresh or time.time() - self.cache[0] > 20:
                data = self.table("Contacts")
                head = [h.strip().lower().replace(" ", "_") for h in (data[0] if data else [])]
                missing = [h for h in self.HEAD if h not in head]
                if missing:
                    raise Unavailable(f"The Contacts tab has no column named: {', '.join(missing)}.")
                found = []
                for n, line in enumerate(data[1:], 2):
                    r = {h: (line[i].strip() if i < len(line) else "") for i, h in enumerate(head) if h in self.HEAD}
                    if r["id"]:
                        found.append({**clean(r), "_row": n, "_cols": {h: head.index(h) for h in self.HEAD}})
                self.cache = (time.time(), found)
            return self.cache[1]

    def notes(self, ws: str, contact_id: str) -> list[dict[str, Any]]:
        lines = [[*r, "", "", "", ""] for r in self.table("Notes")[1:]]
        return [{"date": r[0], "author": r[2], "text": r[3]} for r in reversed(lines) if r[1].strip() == contact_id][:20]

    def create(self, ws: str, contact_id: str, data: dict[str, Any]) -> None:
        head = [h.strip().lower().replace(" ", "_") for h in self.table("Contacts")[0]]
        line = [contact_id if h == "id" else data.get(h, "") or "" for h in head]
        self.call("POST", quote("Contacts!A1:Z1") + ":append?valueInputOption=RAW&insertDataOption=INSERT_ROWS", json={"values": [line]})
        self.cache = (0.0, [])

    def update(self, ws: str, contact_id: str, before: dict[str, Any], after: dict[str, Any]) -> None:
        now = next((r for r in self.all(ws, fresh=True) if r["id"] == contact_id), None)
        if not now or any((now[k] or "") != (before[k] or "") for k in after):
            raise Conflict
        for k, v in after.items():
            cell = f"Contacts!{chr(65 + now['_cols'][k])}{now['_row']}"
            self.call("PUT", quote(cell) + "?valueInputOption=RAW", json={"values": [[v or ""]]})
        self.cache = (0.0, [])

    def add_note(self, ws: str, contact_id: str, author: str, text: str) -> None:
        self.call("POST", quote("Notes!A1:D1") + ":append?valueInputOption=RAW&insertDataOption=INSERT_ROWS",
                  json={"values": [[datetime.now(UTC).date().isoformat(), contact_id, author, text]]})


def clean(r: dict[str, Any]) -> dict[str, Any]:
    d = r.get("next_date")
    return {**r, "status": (r.get("status") or "new").lower(), "next_date": d.isoformat() if isinstance(d, date) else (d or "")}


def public(r: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in r.items() if not k.startswith("_") and v != ""}


_store: Database | Sheet | None = None


def store() -> Database | Sheet:
    global _store
    if _store is None:
        _store = Sheet() if config.SHEET_ID and not config.DEMO else Database()
    return _store


def get(ws: str, contact_id: str) -> dict[str, Any] | None:
    return next((r for r in store().all(ws) if r["id"] == contact_id.strip().upper()), None)

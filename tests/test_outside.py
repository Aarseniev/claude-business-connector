"""Google Sheets, the mailbox and the public demo, with stand-ins for the outside services."""

import json
import re
import socketserver
import threading
import time
from urllib.parse import unquote

import httpx2 as httpx
import pytest
from conftest import start
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

# Google Sheets ------------------------------------------------------------------------------------------


class FakeSheet:
    """Answers like the Google Sheets API for two tabs."""

    def __init__(self) -> None:
        self.tabs = {"Contacts": [["ID", "Company", "Name", "Email", "Phone", "Status", "Owner", "Next step", "Next date", "My own column"],
                                  ["C101", "Alder", "Ellen", "ellen@alder.example", "", "Talking", "Dana", "Call", "2026-12-24", "keep me"], [], ["C102", "Barlow", "Tobias"]],
                     "Notes": [["Date", "Contact ID", "Author", "Text"], ["2026-12-01", "C101", "Dana", "Hello"]]}
        self.down = 0

    def answer(self, method: str, path: str, body: str) -> tuple[int, dict]:
        if path == "/token":
            return 200, {"access_token": "t"}
        if self.down:
            self.down -= 1
            return 503, {}
        tab, cell = re.search(r"values/(\w+)!([A-Z]+\d+)", unquote(path)).groups()  # type: ignore[union-attr]
        rows = self.tabs[tab]
        if method == "GET":
            return 200, {"values": rows}
        assert "valueInputOption=RAW" in path  # so "=IMPORTXML(...)" stays plain text
        new = json.loads(body)["values"][0]
        if ":append" in path:
            rows.append(new)
        else:
            line, col = rows[int(cell[1:]) - 1], ord(cell[0]) - 65
            line += [""] * (col + 1 - len(line))
            line[col] = new[0]
        return 200, {}


@pytest.fixture
def sheet(fake, tmp_path, monkeypatch):
    from connector import config, crm

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    (tmp_path / "key.json").write_text(json.dumps({"client_email": "robot@x.example", "private_key": pem, "token_uri": fake.url + "/token"}))
    monkeypatch.setattr(config, "GOOGLE_KEY_FILE", str(tmp_path / "key.json"))
    monkeypatch.setattr(config, "SHEET_ID", "sheet1")
    monkeypatch.setattr(config, "GOOGLE_API", fake.url)
    monkeypatch.setattr(crm.time, "sleep", lambda s: None)
    data = FakeSheet()
    fake.answer = data.answer
    return crm.Sheet(), data, crm


def test_sheet_read(sheet):
    store, _, crm = sheet
    rows = [crm.public(r) for r in store.all("main")]
    assert [r["id"] for r in rows] == ["C101", "C102"] and rows[0]["status"] == "talking" and rows[1]["status"] == "new"
    assert store.notes("main", "C101") == [{"date": "2026-12-01", "author": "Dana", "text": "Hello"}]


def test_sheet_update_changes_only_the_right_cells(sheet):
    store, data, crm = sheet
    store.update("main", "C101", {"status": "talking", "next_step": "Call"}, {"status": "won", "next_step": "=HYPERLINK(1)"})
    assert data.tabs["Contacts"][1] == ["C101", "Alder", "Ellen", "ellen@alder.example", "", "won", "Dana", "=HYPERLINK(1)", "2026-12-24", "keep me"]
    store.update("main", "C102", {"phone": ""}, {"phone": "+1 614 555 0100"})
    assert data.tabs["Contacts"][3][4] == "+1 614 555 0100"
    data.tabs["Contacts"][1][5] = "lost"  # somebody edits the sheet by hand
    with pytest.raises(crm.Conflict):
        store.update("main", "C101", {"status": "won"}, {"status": "talking"})


def test_sheet_update_finds_the_row_after_sorting(sheet):
    store, data, _ = sheet
    store.all("main")
    data.tabs["Contacts"][1], data.tabs["Contacts"][3] = data.tabs["Contacts"][3], data.tabs["Contacts"][1]
    store.update("main", "C102", {"owner": ""}, {"owner": "Priya"})
    assert next(r for r in data.tabs["Contacts"] if r and r[0] == "C102")[6] == "Priya"


def test_sheet_new_contact_and_note(sheet):
    store, data, _ = sheet
    store.create("main", "C103", {"company": "New Co", "name": "Ann", "status": "new"})
    assert data.tabs["Contacts"][-1][:3] == ["C103", "New Co", "Ann"] and len(store.all("main")) == 3
    store.add_note("main", "C103", "Dana", "First call")
    assert store.notes("main", "C103")[0]["text"] == "First call"


def test_sheet_is_down(sheet, fake):
    store, data, crm = sheet
    data.down = 2
    assert len(store.all("main")) == 2  # two errors, then it works
    data.down = 99
    with pytest.raises(crm.Unavailable, match="try again"):
        store.all("main", fresh=True)
    before = len(fake.seen)
    with pytest.raises(crm.Unavailable):
        store.add_note("main", "C101", "Dana", "x")
    assert len(fake.seen) == before + 1  # writing is never repeated, so there are no doubles


def test_sheet_without_a_column(sheet):
    store, data, crm = sheet
    data.tabs["Contacts"][0][5] = "State"
    with pytest.raises(crm.Unavailable, match="status"):
        store.all("main")


# Mailbox ---------------------------------------------------------------------------------------------------


@pytest.fixture
def mailbox(monkeypatch):
    from connector import config

    saved: list[tuple[str, bytes]] = []

    class Imap(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            self.wfile.write(b"* OK ready\r\n")
            while line := self.rfile.readline():
                tag, _, rest = line.decode().strip().partition(" ")
                word = rest.split(" ")[0].upper()
                if word == "CAPABILITY":
                    self.wfile.write(b"* CAPABILITY IMAP4rev1\r\n")
                elif word == "LOGIN" and "wrong" in rest:
                    self.wfile.write(f"{tag} NO wrong password\r\n".encode())
                    continue
                elif word == "LIST":
                    self.wfile.write(b'* LIST (\\HasNoChildren) "/" "INBOX"\r\n* LIST (\\Drafts \\HasNoChildren) "/" "[Gmail]/Entw&APw-rfe"\r\n')
                elif word == "APPEND":
                    self.wfile.write(b"+ go on\r\n")
                    saved.append((rest, self.rfile.read(int(rest[rest.rindex("{") + 1:-1]))))
                    self.rfile.readline()
                self.wfile.write(f"{tag} OK done\r\n".encode())
                if word == "LOGOUT":
                    return

    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Imap)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    for k, v in {"IMAP_HOST": "127.0.0.1", "IMAP_PORT": server.server_address[1], "IMAP_USER": "shop@pellmere.example", "IMAP_PASSWORD": "right", "IMAP_PLAIN": True}.items():
        monkeypatch.setattr(config, k, v)
    yield saved
    server.shutdown()


def test_draft_goes_to_the_drafts_folder(mailbox):
    from connector import mail

    assert "A person has to send it" in mail.save_draft("main", "ellen@alder.example", "Grüße from us", "Hello,\nthis is a draft.")
    command, text = mailbox[0]
    assert '"[Gmail]/Entw&APw-rfe"' in command and "\\Draft" in command
    assert b"To: ellen@alder.example" in text and b"this is a draft." in text


def test_mailbox_refuses(mailbox, monkeypatch):
    from connector import config, mail

    monkeypatch.setattr(config, "IMAP_PASSWORD", "wrong")
    with pytest.raises(mail.MailError, match="Check the mailbox settings"):
        mail.save_draft("main", "a@b.example", "x", "y")
    monkeypatch.setattr(config, "IMAP_PORT", 1)
    with pytest.raises(mail.MailError):
        mail.save_draft("main", "a@b.example", "x", "y")
    assert mailbox == []


# Public demo ---------------------------------------------------------------------------------------------------

PAGE = {"Origin": "https://aarseniev.github.io"}


def claude(method: str, path: str, body: str) -> tuple[int, dict]:
    """Asks for one tool, then answers."""
    asked = json.loads(body)
    done = isinstance(asked["messages"][-1]["content"], list)
    say = {"type": "text", "text": "Sam will call."} if done else {"type": "tool_use", "id": "t1", "name": "suggest_note", "input": {"contact_id": "C101", "text": "Call back"}}
    return 200, {"id": "m", "type": "message", "role": "assistant", "model": asked["model"], "content": [say], "stop_reason": "end_turn" if done else "tool_use",
                 "stop_sequence": None, "usage": {"input_tokens": 3000, "output_tokens": 100}}


@pytest.fixture
def demo(owner, fake):
    fake.answer = claude
    owner.execute("delete from app.demo_spend")
    s = start(DEMO="1", ANTHROPIC_API_KEY="test", ANTHROPIC_BASE_URL=fake.url, DEMO_ASKS_PER_HOUR="3", DEMO_BUDGET_USD="0.0020")
    yield s
    s.process.terminate()


def post(s, path: str, **data: object) -> httpx.Response:
    return httpx.post(s.url + path, json=data, headers=PAGE, timeout=30)


def test_demo(demo, owner, fake):
    assert httpx.post(demo.url + "/demo/start", json={"role": "sales"}).status_code == 403
    assert post(demo, "/demo/start", role="boss").status_code == 429
    one, two = post(demo, "/demo/start", role="sales").json(), post(demo, "/demo/start", role="manager").json()
    events = [json.loads(x) for x in post(demo, "/demo/ask", token=one["token"], question="Add a note").text.splitlines()]
    assert [e["type"] for e in events] == ["step", "answer", "state"]
    assert "usd" not in events[1] and events[2]["left"] == 2
    change = events[2]["changes"][0]
    assert change["status"] == "waiting"

    # visitors can not see or decide each other's changes, and the original data stays as it is
    assert post(demo, "/demo/decide", token=two["token"], change=change["id"], approve=True).status_code == 409
    after = post(demo, "/demo/decide", token=one["token"], change=change["id"], approve=True).json()
    assert after["changes"][0]["status"] == "done" and after["activity"][0]["action"] == "approve change"
    assert owner.execute("select count(*) from app.notes where text = 'Call back' and workspace = 'main'").fetchone()[0] == 0

    # the daily budget is kept in the database, so a restart does not reset it
    assert float(owner.execute("select usd from app.demo_spend").fetchone()[0]) == pytest.approx(0.0007)
    owner.execute("update app.demo_spend set usd = 1")
    assert post(demo, "/demo/ask", token=one["token"], question="Hi").status_code == 429
    owner.execute("delete from app.demo_spend")
    fake.answer = lambda *a: (400, {"type": "error", "error": {"type": "invalid_request_error", "message": "secret details"}})
    broken = post(demo, "/demo/ask", token=one["token"], question="Hi").text
    assert "resting" in broken and "secret details" not in broken
    post(demo, "/demo/ask", token=one["token"], question="Hi")
    r = post(demo, "/demo/ask", token=one["token"], question="Hi")
    assert r.status_code == 429 and "last free question" in r.json()["error"]
    assert r.headers["access-control-allow-origin"] == PAGE["Origin"]


def test_demo_copies_are_deleted_after_a_day(demo, owner):
    post(demo, "/demo/start", role="viewer")
    assert owner.execute("select count(*) from app.contacts where workspace like 'demo-%'").fetchone()[0] >= 32
    owner.execute("update app.workspaces set expires_at = now() - interval '1 minute' where id like 'demo-%'")
    owner.execute("select app.clean_up()")
    assert owner.execute("select count(*) from app.contacts where workspace like 'demo-%'").fetchone()[0] == 0
    assert owner.execute("select count(*) from app.contacts where workspace = 'main'").fetchone()[0] >= 32


def test_demo_addresses_do_not_exist_on_a_normal_server(service):
    assert post(service, "/demo/start", role="manager").status_code == 404


def test_sheet_cache_is_short(sheet):
    store, data, _ = sheet
    store.all("main")
    data.tabs["Contacts"][1][1] = "Renamed"
    store.cache = (time.time() - 30, store.cache[1])
    assert store.all("main")[0]["company"] == "Renamed"

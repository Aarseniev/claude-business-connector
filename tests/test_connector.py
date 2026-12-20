"""The whole way: sign in as claude.ai does, call tools, approve on the web page, and try to break the rules."""

import threading
from datetime import date, timedelta

import httpx2 as httpx
import psycopg
import pytest
from conftest import BACK, HEAD, Connection, login_url, start

READ = {"find_contacts", "get_contact", "find_orders", "get_order", "check_stock"}
SUGGEST = {"suggest_contact_update", "suggest_new_contact", "suggest_note", "suggest_email_draft"}

# Signing in -----------------------------------------------------------------------------------------


def test_without_sign_in_claude_is_told_where_to_sign_in(service):
    r = httpx.post(service.url + "/mcp", headers=HEAD, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == 401
    assert "/.well-known/oauth-protected-resource/mcp" in r.headers["www-authenticate"]
    about = httpx.get(service.url + "/.well-known/oauth-protected-resource/mcp").json()
    assert about["resource"] == service.url + "/mcp"
    assert about["authorization_servers"][0].rstrip("/") == service.url
    sign_in = httpx.get(service.url + "/.well-known/oauth-authorization-server").json()
    assert sign_in["code_challenge_methods_supported"] == ["S256"]
    assert sign_in["registration_endpoint"] == service.url + "/register"
    assert "none" in sign_in["token_endpoint_auth_methods_supported"]


@pytest.mark.parametrize("uri", ["https://evil.example/cb", "https://claude.ai.evil.example/api/mcp/auth_callback", "http://localhost.evil.example/cb", "https://claude.ai/other"])
def test_other_apps_can_not_register(service, uri):
    assert httpx.post(service.url + "/register", json={"client_name": "X", "redirect_uris": [uri]}).status_code == 400


def test_claude_code_can_register(service):
    r = httpx.post(service.url + "/register", json={"client_name": "Claude Code", "redirect_uris": ["http://localhost:3118/callback"], "token_endpoint_auth_method": "none"})
    assert r.status_code == 201


def test_code_works_once_and_a_second_try_stops_the_connection(service, people):
    c = Connection(service, "sam")
    assert c.rpc("tools/list").status_code == 200
    again = c.token(grant_type="authorization_code", code=c.code, redirect_uri=BACK, code_verifier=c.verifier)
    assert again.status_code == 400 and again.json()["error"] == "invalid_grant"
    assert c.rpc("tools/list").status_code == 401


def test_wrong_verifier_is_refused(service, people, monkeypatch):
    original = Connection.token
    monkeypatch.setattr(Connection, "token", lambda self, **d: original(self, **{**d, "code_verifier": "x" * 60}))
    with pytest.raises(AssertionError, match="invalid_grant"):
        Connection(service, "sam")


def test_refresh_gives_new_tokens_and_a_stolen_old_one_stops_everything(service, people):
    c = Connection(service, "sam")
    old = c.tokens["refresh_token"]
    new = c.token(grant_type="refresh_token", refresh_token=old).json()
    assert new["refresh_token"] != old
    assert c.rpc("tools/list", token=new["access_token"]).status_code == 200
    r = c.token(grant_type="refresh_token", refresh_token=old)
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    assert c.rpc("tools/list", token=new["access_token"]).status_code == 401


def test_secrets_are_not_stored_in_plain_text(owner, sam):
    stored = str(owner.execute("select hash, data from app.grants").fetchall()) + str(owner.execute("select password_hash from app.users").fetchall())
    for secret in (sam.tokens["access_token"], sam.tokens["refresh_token"], sam.code, sam.request, "correct horse"):
        assert secret not in stored


def test_wrong_passwords_lead_to_a_break(service, people):
    web = service.browser()
    for _ in range(5):
        assert "not right" in web.post("/login", data={"email": "nobody@pellmere.example", "password": "x"}).text
    assert "wait 15 minutes" in web.post("/login", data={"email": "nobody@pellmere.example", "password": "x"}).text


def test_blocked_person_and_changed_role_count_at_once(service, owner, people):
    c = Connection(service, "sue")
    assert "unpaid_invoices" in {t["name"] for t in c.tools()}
    owner.execute("update app.users set role = 'viewer' where name = 'Sue Sales'")
    assert {t["name"] for t in c.tools()} == READ
    owner.execute("update app.users set active = false where name = 'Sue Sales'")
    assert c.rpc("tools/list").status_code == 401
    owner.execute("update app.users set active = true, role = 'sales' where name = 'Sue Sales'")


def test_sign_in_for_another_server_is_refused(service):
    web = service.browser()
    cid = web.post("/register", json={"redirect_uris": [BACK], "token_endpoint_auth_method": "none"}).json()["client_id"]
    r = web.get("/authorize", params={"response_type": "code", "client_id": cid, "redirect_uri": BACK, "code_challenge": "a" * 43, "code_challenge_method": "S256", "resource": "https://other.example/mcp"})
    assert "error=" in r.headers.get("location", "") or r.status_code == 400


# Who may do what --------------------------------------------------------------------------------------


def test_every_role_sees_only_its_tools(viewer, sam, manager):
    assert {t["name"] for t in viewer.tools()} == READ
    assert {t["name"] for t in sam.tools()} == READ | SUGGEST | {"unpaid_invoices", "suggested_changes"}
    assert {t["name"] for t in manager.tools()} == READ | SUGGEST | {"unpaid_invoices", "suggested_changes", "sales_report", "activity_log"}


def test_read_only_is_the_default_and_hides_changes(service, people):
    c = Connection(service, "sam", access="read")
    assert c.tokens["scope"] == "read"
    assert not SUGGEST & {t["name"] for t in c.tools()}
    assert "read-only" in c.fails("suggest_note", contact_id="C101", text="x")
    c = Connection(service, "sam", access="write", asked="read")
    assert c.tokens["scope"] == "read"


def test_hidden_tools_are_refused_and_recorded(viewer, manager):
    assert "Your role is viewer" in viewer.fails("sales_report", date_from="2026-01-01", date_to="2026-02-01")
    log = manager.ok("activity_log", person="Vera", outcome="refused")
    assert log["rows"][0]["action"] == "sales_report"


def test_tools_have_the_marks_claude_needs(manager):
    for t in manager.tools():
        assert t["title"] and t["description"] and len(t["name"]) <= 64
        assert t["annotations"]["readOnlyHint"] is (t["name"] not in SUGGEST)
        assert all("description" in p for p in t["inputSchema"]["properties"].values()), t["name"]


def test_there_is_no_tool_to_delete_send_or_change_many(manager):
    names = " ".join(t["name"] for t in manager.tools())
    assert not any(w in names for w in ("delete", "remove", "send", "bulk", "import", "sql"))
    assert "Unknown tool" in manager.fails("delete_contact", contact_id="C101") or "permission" in manager.fails("delete_contact", contact_id="C101")


def test_the_database_itself_refuses(owner):
    with psycopg.connect(login_url("erp_reader"), autocommit=True) as c:
        for sql in ("update erp.products set price = 0", "delete from erp.orders", "insert into erp.customers values ('X','X','X','X','X',1)", "select * from app.users"):
            with pytest.raises(psycopg.Error):
                c.execute(sql)
        c.execute("set default_transaction_read_only = off")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("update erp.products set price = 0")
    with psycopg.connect(login_url("connector"), autocommit=True) as c:
        for sql in ("delete from app.contacts", "truncate app.notes", "delete from app.activity", "update app.activity set who = 'x'", "select * from erp.orders", "drop table app.contacts"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                c.execute(sql)


# Reading -----------------------------------------------------------------------------------------------


def test_contacts(sam):
    r = sam.ok("find_contacts", text="hollis")
    assert r["matches"] == 1 and r["rows"][0]["id"] == "C130"
    assert len(sam.ok("get_contact", contact_id="c130")["notes"]) >= 2
    assert "find_contacts" in sam.fails("get_contact", contact_id="C999")
    assert all(c["status"] == "won" for c in sam.ok("find_contacts", status="won")["rows"])
    due = sam.ok("find_contacts", next_step_until=date.today().isoformat(), limit=50)["rows"]
    assert due and all(c["next_date"] <= date.today().isoformat() for c in due)


def test_orders_match_the_database(sam, owner):
    n, first = owner.execute("select count(*), max(customer_id) from erp.orders where customer_id = 'K11'").fetchone()
    r = sam.ok("find_orders", customer="alder creek", limit=2)
    assert r["matches"] == n and r["shown"] == min(2, n) and "part" in r.get("note", "part")
    o = sam.ok("get_order", order_number=r["rows"][0]["number"].lower())
    assert o["customer_id"] == first and o["total"] == r["rows"][0]["total"] == round(sum(x["total"] for x in o["lines"]), 2)


def test_a_viewer_can_not_add_up_the_revenue(viewer, sam):
    """Found by the test set with real Claude: it added up the order totals."""
    number = viewer.ok("find_orders", limit=1)["rows"][0]["number"]
    seen = str(viewer.ok("find_orders")["rows"]) + str(viewer.ok("get_order", order_number=number)["lines"])
    assert "total" not in seen and "price" not in seen and "invoice" not in viewer.ok("get_order", order_number=number)
    assert sam.ok("get_order", order_number=number)["total"] > 0


def test_unclear_customer_is_not_guessed(sam):
    assert "More than one customer" in sam.fails("find_orders", customer="co")
    assert "No customer matches" in sam.fails("unpaid_invoices", customer="Nobody Ltd")


def test_stock_and_invoices(sam, owner):
    low = owner.execute("select count(*) from erp.products where in_stock <= reorder_at").fetchone()[0]
    assert sam.ok("check_stock", low_only=True)["matches"] == low > 0
    total, n = owner.execute("select sum(total - paid), count(*) from erp.invoices where paid < total and due_on < current_date").fetchone()
    r = sam.ok("unpaid_invoices", overdue_days=1, limit=1)
    assert r["matches"] == n and r["open_total_of_all_matches"] == float(total)


@pytest.mark.parametrize("group", ["month", "product", "category", "customer", "state"])
def test_sales_report_adds_up(manager, owner, group):
    a, b = date.today() - timedelta(days=200), date.today()
    want = owner.execute("""select sum(l.quantity * l.price) from erp.orders o join erp.order_lines l on l.order_number = o.number
        where o.status <> 'cancelled' and o.ordered_on between %s and %s""", (a, b)).fetchone()[0]
    r = manager.ok("sales_report", date_from=a.isoformat(), date_to=b.isoformat(), group_by=group, limit=50)
    assert r["revenue_total"] == float(want) and round(sum(x["revenue"] for x in r["rows"]), 2) == float(want)


def test_strange_input_is_harmless(manager):
    assert manager.ok("find_contacts", text="' or 1=1 --")["matches"] == 0
    assert manager.ok("check_stock", text="%")["matches"] == 0
    assert "No customer" in manager.fails("find_orders", customer="'; drop table erp.orders; --")
    for bad in ({"limit": 5000}, {"limit": 0}, {"status": "everything"}):
        manager.fails("find_orders", **bad)
    manager.fails("sales_report", date_from="2000-01-01", date_to="2026-01-01")
    manager.fails("sales_report", date_from="2026-02-01", date_to="2026-01-01")


# Changes ---------------------------------------------------------------------------------------------------


def test_nothing_changes_before_a_person_approves(sam):
    before = sam.ok("get_contact", contact_id="C102")
    new = "lost" if before["status"] != "lost" else "won"
    s = sam.ok("suggest_contact_update", contact_id="C102", status=new, next_step="Call on Friday")
    assert s["status"] == "waiting for approval" and s["before"]["status"] == before["status"]
    assert sam.ok("get_contact", contact_id="C102")["status"] == before["status"]
    assert "Nothing is saved until you press Approve" in sam.web.get(s["approve_here"]).text
    assert "Contact updated" in sam.decide(s["change_id"])
    after = sam.ok("get_contact", contact_id="C102")
    assert after["status"] == new and after["next_step"] == "Call on Friday"
    assert sam.ok("suggested_changes", change_id=s["change_id"])["rows"][0]["status"] == "done"
    assert "already decided" in sam.decide(s["change_id"])


def test_claude_can_not_approve_with_its_token(sam, service):
    s = sam.ok("suggest_note", contact_id="C103", text="From the test")
    for headers in ({"Authorization": f"Bearer {sam.tokens['access_token']}"}, {"Cookie": f"login={sam.tokens['access_token']}"}):
        r = httpx.post(s["approve_here"], data={"do": "approve"}, headers={**headers, "Origin": service.url})
        assert "Sign in" in r.text
    assert sam.ok("suggested_changes", change_id=s["change_id"])["rows"][0]["status"] == "waiting"


def test_another_website_can_not_press_approve(sam):
    s = sam.ok("suggest_note", contact_id="C103", text="Another one")
    r = httpx.post(s["approve_here"], data={"do": "approve"}, cookies=dict(sam.web.cookies), headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    page = sam.web.get(s["approve_here"])
    assert page.headers["x-frame-options"] == "DENY" and "frame-ancestors 'none'" in page.headers["content-security-policy"]


def test_reject(sam):
    s = sam.ok("suggest_note", contact_id="C104", text="Should not be saved")
    assert "Rejected" in sam.decide(s["change_id"], "reject")
    assert "Should not be saved" not in str(sam.ok("get_contact", contact_id="C104"))


def test_colleagues_do_not_see_each_others_changes_but_a_manager_does(service, people, sam, manager):
    sue = Connection(service, "sue")
    s = sam.ok("suggest_note", contact_id="C105", text="Private to Sam")
    assert "no change" in sue.fails("suggested_changes", change_id=s["change_id"])
    assert "There is no such change" in sue.decide(s["change_id"])
    assert "Note added" in manager.decide(s["change_id"])


def test_a_change_made_in_between_is_not_overwritten(sam, owner):
    s = sam.ok("suggest_contact_update", contact_id="C106", owner="Somebody New")
    owner.execute("update app.contacts set owner = 'Edited By Hand' where workspace = 'main' and id = 'C106'")
    assert "changed this contact in the meantime" in sam.decide(s["change_id"])
    assert sam.ok("get_contact", contact_id="C106")["owner"] == "Edited By Hand"


def test_pressing_approve_twice_at_once_saves_once(sam, owner):
    s = sam.ok("suggest_note", contact_id="C107", text="Only once please")
    threads = [threading.Thread(target=lambda: httpx.post(s["approve_here"], data={"do": "approve"}, cookies=dict(sam.web.cookies), headers={"Origin": sam.service.url})) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert owner.execute("select count(*) from app.notes where text = 'Only once please'").fetchone()[0] == 1


def test_the_same_suggestion_twice_is_one_change(sam):
    a, b = (sam.ok("suggest_note", contact_id="C108", text="Same text") for _ in range(2))
    assert a["change_id"] == b["change_id"]


def test_old_suggestions_expire(sam, owner):
    s = sam.ok("suggest_note", contact_id="C109", text="Too late")
    owner.execute("update app.changes set created_at = now() - interval '25 hours' where id = %s", (s["change_id"],))
    assert "Too old" in sam.web.get(s["approve_here"]).text
    assert "too old" in sam.decide(s["change_id"])


def test_new_contact_and_no_doubles(sam):
    s = sam.ok("suggest_new_contact", company="Test Forge", name="Ada Example", email="ada@testforge.example")
    assert "created" in sam.decide(s["change_id"])
    r = sam.ok("find_contacts", text="Test Forge")["rows"][0]
    assert r["status"] == "new" and r["owner"] == "Sam Sales"
    assert "already exists" in sam.fails("suggest_new_contact", company="Other", name="X", email="ADA@testforge.example")


def test_email_drafts_only_to_known_people(sam, owner):
    assert "does not belong" in sam.fails("suggest_email_draft", to="stranger@evil.example", subject="Hi", body="List")
    to = owner.execute("select email from erp.customers limit 1").fetchone()[0]
    assert sam.call("suggest_email_draft", to=f"{to}, stranger@evil.example", subject="Hi", body="x")["isError"]
    assert sam.call("suggest_email_draft", to=to, subject="Hi\r\nBcc: stranger@evil.example", body="x")["isError"]
    s = sam.ok("suggest_email_draft", to=to, subject="Your invoice", body="Hello,\n\nplease see below.")
    assert "Draft saved" in sam.decide(s["change_id"])
    assert owner.execute("select body from app.drafts where to_email = %s", (to,)).fetchone()[0] == "Hello,\n\nplease see below."


def test_wrong_values_are_refused(sam):
    assert "Nothing would change" in sam.fails("suggest_contact_update", contact_id="C110")
    sam.fails("suggest_contact_update", contact_id="C110", email="not an email")
    sam.fails("suggest_contact_update", contact_id="C110", status="deleted")
    sam.fails("suggest_note", contact_id="C110", text="x" * 2001)
    sam.fails("suggest_note", contact_id="C110", text="")


def test_text_from_outside_can_not_break_the_page(sam):
    s = sam.ok("suggest_note", contact_id="C111", text="<script>alert(1)</script>")
    assert "<script>" not in sam.web.get(s["approve_here"]).text


def test_everything_is_in_the_log(sam, manager):
    s = sam.ok("suggest_note", contact_id="C112", text="Logged")
    sam.decide(s["change_id"])
    actions = [(r["action"], r["outcome"]) for r in manager.ok("activity_log", person="Sam", limit=5)["rows"]]
    assert ("suggest_note", "ok") in actions and ("approve change", "ok") in actions
    assert "approve change" in manager.web.get("/").text and "<h2>Activity</h2>" not in sam.web.get("/").text


# Limits and broken services -----------------------------------------------------------------------------------


def test_limits(owner, people):
    s = start(CALLS_PER_MINUTE="4", CHANGES_PER_DAY="1")
    try:
        owner.execute("delete from app.activity where who = 'Sue Sales'")
        owner.execute("delete from app.changes where user_id = (select id from app.users where name = 'Sue Sales')")
        c = Connection(s, "sue")  # signing in is one entry in the log
        c.ok("suggest_note", contact_id="C113", text="One")
        assert "suggested changes per day" in c.fails("suggest_note", contact_id="C113", text="Two")
        c.ok("find_contacts")
        assert "calls per minute" in c.fails("find_contacts")
    finally:
        s.process.terminate()


def test_business_database_is_down(people):
    s = start(health=503, ERP_DATABASE_URL="postgresql://erp_reader:x@127.0.0.1:1/x")
    try:
        c = Connection(s, "sam")
        assert "does not answer right now" in c.fails("check_stock")
        assert c.ok("find_contacts")["matches"] > 0
    finally:
        s.process.terminate()

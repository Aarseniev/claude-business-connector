"""The web pages for people: sign in, allow Claude, approve changes, see the activity log."""

import secrets
import time
from datetime import timedelta
from html import escape
from typing import Any
from urllib.parse import urlsplit

from anyio.to_thread import run_sync
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from . import auth, changes, config, db
from .server import record, server

SECURE = config.PUBLIC_URL.startswith("https://")
COOKIE = "__Host-login" if SECURE else "login"
ROLE_TEXT = {
    "viewer": "Can look up contacts, orders and stock, without order amounts",
    "sales": "Also sees amounts and unpaid invoices, and can suggest changes",
    "manager": "Also sees sales reports and the activity log",
}
STATUS_TEXT = {
    "waiting": "Waiting for approval",
    "done": "Done",
    "rejected": "Rejected",
    "failed": "Not saved",
    "expired": "Too old",
    "working": "Saving",
    "unclear": "Unclear. Please check the result yourself",
}
LABELS = {"next_step": "Next step", "next_date": "Next date"}

STYLE = """
:root{color-scheme:light;--ink:#17202b;--soft:#55606e;--line:#d3d9e0;--act:#17181c}*{box-sizing:border-box}
body{margin:0;background:#eceef0;color:var(--ink);font:17px/1.5 system-ui,sans-serif}
main{max-width:640px;margin:0 auto;padding:32px 20px 64px}main.wide{max-width:960px}
main{border-top:8px solid #ffc629}header{display:flex;justify-content:space-between;gap:16px;align-items:center;margin-bottom:28px}
h1{font-size:30px;line-height:1.2;margin:0 0 12px}h2{font-size:20px;margin:36px 0 12px}
section.box{background:#fff;border:1px solid var(--line);border-radius:12px;padding:24px}label{display:block;margin:16px 0 4px;font-weight:600}
input[type=email],input[type=password]{width:100%;font:inherit;padding:10px 12px;border:1px solid #7b8694;border-radius:8px}
label.pick{display:flex;gap:12px;font-weight:400;border:1px solid var(--line);border-radius:8px;padding:12px;margin:8px 0}
label.pick input{margin-top:6px}label.pick b{display:block}
button{font:inherit;font-weight:600;padding:11px 20px;border-radius:8px;border:1px solid var(--act);background:var(--act);color:#fff;cursor:pointer}
button.second{background:#fff;color:var(--ink);border-color:#7b8694}
button.link{border:0;background:none;color:var(--act);padding:0;font-weight:400;text-decoration:underline}
:focus-visible{outline:3px solid #f0a818;outline-offset:2px}
.row{display:flex;gap:12px;flex-wrap:wrap;margin-top:20px}.soft{color:var(--soft)}a{color:var(--act)}
.error{background:#fdecea;border:1px solid #c0392b;border-radius:8px;padding:12px}
table{width:100%;border-collapse:collapse}th,td{text-align:left;vertical-align:top;padding:10px 8px;border-bottom:1px solid var(--line);overflow-wrap:anywhere}
th{color:var(--soft);font-weight:600}del{color:#a3362a}ins{color:#14663f;text-decoration:none;font-weight:600}
pre{white-space:pre-wrap;font:inherit;margin:0}.scroll{overflow-x:auto}
"""


def page(title: str, body: str, person: dict[str, Any] | None = None, wide: bool = False, status: int = 200, form_to: str = "") -> Response:
    out = ""
    if person:
        out = f'<form method="post" action="/logout"><span class="soft">{escape(person["name"])}</span> <button class="link">Sign out</button></form>'
    html = f"""<!DOCTYPE html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)} | {escape(config.COMPANY)}</title><style>{STYLE}</style>
<main{' class="wide"' if wide else ""}><header><strong>{escape(config.COMPANY)}</strong>{out}</header>{body}</main></html>"""
    return HTMLResponse(html, status, {
        "Content-Security-Policy": f"default-src 'none'; style-src 'unsafe-inline'; form-action 'self' {form_to}; frame-ancestors 'none'; base-uri 'none'",
        "X-Frame-Options": "DENY",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "same-origin",
        "Cache-Control": "no-store",
    })


def problem(title: str, text: str, status: int = 400) -> Response:
    return page(title, f"<section class='box'><h1>{escape(title)}</h1><p>{escape(text)}</p></section>", status=status)


def warn(error: str) -> str:
    return f'<p class="error" role="alert">{escape(error)}</p>' if error else ""


def visitor(request: Request) -> str:
    return request.client.host if request.client else "?"


def signed_in(request: Request) -> dict[str, Any] | None:
    secret = request.cookies.get(COOKIE)
    if not secret:
        return None
    return db.row("""select u.id as user_id, u.email, u.name, u.role, u.workspace from app.grants g join app.users u on u.id = g.user_id
        where g.hash = %s and g.kind = 'login' and g.used_at is null and g.expires_at > now() and u.active""", (auth.digest(secret),))


def same_site(request: Request) -> bool:
    return request.headers.get("origin") == "{0.scheme}://{0.netloc}".format(urlsplit(config.PUBLIC_URL))


def remember(response: Response, user_id: int) -> Response:
    secret = auth.issue("login", timedelta(hours=12), user_id=user_id)
    response.set_cookie(COOKIE, secret, max_age=12 * 3600, httponly=True, secure=SECURE, samesite="lax", path="/")
    return response


def password_login(request: Request, email: str, password: str) -> tuple[dict[str, Any] | None, str]:
    email, ip = email.strip().lower()[:200], visitor(request)
    if auth.attempts.blocked(email, ip):
        return None, "Too many wrong passwords. Please wait 15 minutes."
    u = db.row("select id as user_id, name, role, workspace, password_hash from app.users where workspace = 'main' and email = %s and active", (email,))
    if not auth.check_password(password[:200], u and u["password_hash"]):
        auth.attempts.add(email, ip)
        if u:
            record(u, "sign in", {}, "refused", "Wrong password")
        return None, "The email or password is not right."
    return u, ""


_opened: dict[str, list[float]] = {}


def open_demo(request: Request, role: str) -> dict[str, Any] | None:
    """A new visitor of the public demo: a private copy of the CRM and a user with this role."""
    ip, now = visitor(request), time.time()
    for k in [k for k, v in _opened.items() if v[-1] < now - 86400]:
        del _opened[k]
    mine = _opened.get(ip, [])
    if role not in ROLE_TEXT or sum(t > now - 3600 for t in mine) >= 15 or sum(len(v) for v in _opened.values()) > 600:
        return None
    _opened[ip] = [*mine, now]
    space = "demo-" + secrets.token_hex(8)
    db.rows("select app.open_demo(%s)", (space,))
    return db.row("""insert into app.users (workspace, email, name, role) values (%s, %s, %s, %s)
        returning id as user_id, email, name, role, workspace""", (space, f"{role}@demo.example", f"Demo {role.capitalize()}", role))


# Connecting Claude ----------------------------------------------------------------------------------

ACCESS = """<label>What may Claude do?</label>
<label class="pick"><input type="radio" name="access" value="read" checked><span><b>Only read</b>Look things up and answer questions</span></label>
<label class="pick"><input type="radio" name="access" value="write"><span><b>Read and suggest changes</b>You approve every change yourself on a page like this</span></label>"""
DENY = '<button class="second" name="do" value="deny">Do not allow</button>'


def connect_page(r: dict[str, Any], secret: str, person: dict[str, Any] | None, error: str = "") -> Response:
    back = urlsplit(r["data"]["redirect_uri"])
    local = ""
    if back.hostname in ("localhost", "127.0.0.1"):
        local = warn("This sign-in goes to a program on your own computer. Continue only if you started it yourself, for example in Claude Code.")
    if person:
        access = ACCESS if person["role"] != "viewer" else "<p>Claude will be able to read. It cannot suggest changes.</p>"
        body = f"""<p>You are signed in as {escape(person["name"])}, role {person["role"]}. {ROLE_TEXT[person["role"]]}.</p>{access}
<div class="row"><button name="do" value="allow">Allow</button>{DENY}</div><p><button class="link" name="do" value="switch">Use another account</button></p>"""
    elif config.DEMO:
        picks = "".join(f'<label class="pick"><input type="radio" name="role" value="{k}"{" checked" if k == "sales" else ""}><span><b>{k.capitalize()}</b>{v}</span></label>'
                        for k, v in ROLE_TEXT.items())
        body = f"""<p>This is a public demo with made-up data, so there is no password. You get your own copy for one day.</p>
<label>Who do you want to be?</label>{picks}{ACCESS}<div class="row"><button name="do" value="demo">Allow</button>{DENY}</div>"""
    else:
        body = f"""<label for="email">Email</label><input type="email" id="email" name="email" autocomplete="username" autofocus>
<label for="password">Password</label><input type="password" id="password" name="password" autocomplete="current-password">{ACCESS}
<div class="row"><button name="do" value="login">Sign in and allow</button>{DENY}</div>"""
    return page("Connect Claude", f"""<section class="box"><h1>Connect {escape(r["data"]["name"])} to {escape(config.COMPANY)}</h1>
<p>After you allow it, you go back to <strong>{escape(back.hostname or "")}</strong>.</p>{local}{warn(error)}
<form method="post" action="/connect"><input type="hidden" name="request" value="{escape(secret)}">{body}</form></section>""", form_to=f"{back.scheme}://{back.netloc}")


@server.custom_route("/connect", ["GET", "POST"])
async def connect(request: Request) -> Response:
    form = dict(await request.form()) if request.method == "POST" else {}
    return await run_sync(_connect, request, form)


def _connect(request: Request, form: dict[str, Any]) -> Response:
    old = problem("This link is too old", "Please go back to Claude and press Connect again.")
    secret = str(form.get("request") or request.query_params.get("request") or "")
    r = auth.find("request", secret)
    if not r:
        return old
    person = signed_in(request)
    if request.method != "POST":
        return connect_page(r, secret, person)
    if not same_site(request):
        return problem("This did not work", "Please go back to Claude and press Connect again.", 403)
    do, error = form.get("do"), ""
    if do == "switch":
        return connect_page(r, secret, None)
    if do == "deny":
        auth.use("request", secret)
        return RedirectResponse(auth.construct_redirect_uri(r["data"]["redirect_uri"], error="access_denied", state=r["data"].get("state")), 303)
    fresh = do in ("login", "demo")
    if do == "login" and not config.DEMO:
        person, error = password_login(request, str(form.get("email", "")), str(form.get("password", "")))
    elif do == "demo" and config.DEMO:
        person = open_demo(request, str(form.get("role", "")))
        error = "" if person else "The demo is busy. Please try again in an hour."
    if error or not person:
        return connect_page(r, secret, None, error or "Please sign in.")
    if not auth.use("request", secret):
        return old
    write = form.get("access") == "write" and person["role"] != "viewer"
    record(person, "connect", {"app": r["data"]["name"], "access": "read and suggest changes" if write else "only read"}, "ok")
    back = RedirectResponse(auth.finish(r, person["user_id"], write), 303)
    return remember(back, person["user_id"]) if fresh else back


# Signing in to see changes ---------------------------------------------------------------------------


def login_page(next_page: str, error: str = "") -> Response:
    if config.DEMO:
        return problem("Please sign in", "Open this link in the browser where you connected Claude. In the demo every visitor has a private copy of the data.", 401)
    return page("Sign in", f"""<section class="box"><h1>Sign in</h1>{warn(error)}<form method="post" action="/login"><input type="hidden" name="next" value="{escape(next_page)}">
<label for="email">Email</label><input type="email" id="email" name="email" autocomplete="username" required autofocus>
<label for="password">Password</label><input type="password" id="password" name="password" autocomplete="current-password" required>
<div class="row"><button>Sign in</button></div></form></section>""", status=401 if error else 200)


@server.custom_route("/login", ["POST"])
async def login(request: Request) -> Response:
    form = dict(await request.form())

    def work() -> Response:
        go = str(form.get("next", "/"))
        go = go if go.startswith("/changes/") and changes.ID.fullmatch(go.removeprefix("/changes/")) else "/"
        if not same_site(request):
            return problem("This did not work", "Please open the page again.", 403)
        person, error = password_login(request, str(form.get("email", "")), str(form.get("password", "")))
        return remember(RedirectResponse(go, 303), person["user_id"]) if person else login_page(go, error)

    return await run_sync(work)


@server.custom_route("/logout", ["POST"])
async def logout(request: Request) -> Response:
    if same_site(request) and request.cookies.get(COOKIE):
        await run_sync(auth.use, "login", request.cookies[COOKIE])
    r = RedirectResponse("/", 303)
    r.delete_cookie(COOKIE, path="/", secure=SECURE, httponly=True)
    return r


# Approving changes ------------------------------------------------------------------------------------


def difference(c: dict[str, Any]) -> str:
    lines = ""
    order = ["to", "subject", "body"]  # the database does not keep the order of the fields
    for k, v in sorted(c["after"].items(), key=lambda x: order.index(x[0]) if x[0] in order else 9):
        old = f"<del>{escape(str(c['before'].get(k) or 'empty'))}</del><br>" if k in c["before"] else ""
        lines += f"<tr><th>{LABELS.get(k, k.capitalize())}</th><td>{old}<ins><pre>{escape(str(v) or 'empty')}</pre></ins></td></tr>"
    return f"<table>{lines}</table>"


def change_page(person: dict[str, Any], c: dict[str, Any], error: str = "") -> Response:
    if c["status"] == "waiting" and person["role"] != "viewer":
        end = """<form method="post" class="row"><button name="do" value="approve">Approve</button><button class="second" name="do" value="reject">Reject</button></form>
<p class="soft">Nothing is saved until you press Approve.</p>"""
    else:
        by = f"Decided by {escape(c['decided_by'])}." if c["decided_by"] else ""
        end = f"<p><strong>{STATUS_TEXT[c['status']]}.</strong> {escape(c['result'])} {by}</p>"
    return page(c["title"], f"""<section class="box"><h1>{escape(c["title"])}</h1>
<p class="soft">Suggested by Claude for {escape(c["suggested_for"])}, {c["created_at"]:%b %d, %H:%M} UTC</p>{warn(error)}{difference(c)}{end}</section>
<p><a href="/">All changes</a></p>""", person)


@server.custom_route("/changes/{change_id}", ["GET", "POST"])
async def change(request: Request) -> Response:
    form = dict(await request.form()) if request.method == "POST" else {}

    def work() -> Response:
        change_id, person, error = request.path_params["change_id"], signed_in(request), ""
        if not changes.ID.fullmatch(change_id):
            return problem("There is no such change", "Please check the link.", 404)
        if not person:
            return login_page(f"/changes/{change_id}")
        if request.method == "POST":
            if not same_site(request) or form.get("do") not in ("approve", "reject"):
                return problem("This did not work", "Please open the page again.", 403)
            try:
                done = changes.decide(person, change_id, form["do"] == "approve")
                record(person, f"{form['do']} change", {"change": change_id, "title": done["title"]}, "error" if done["status"] == "failed" else "ok", done["result"])
                return RedirectResponse(f"/changes/{change_id}", 303)
            except changes.Refused as e:
                error = str(e)
        found = changes.visible(person, change_id)
        if not found:
            return problem("There is no such change", "It does not exist, or it belongs to somebody else.", 404)
        return change_page(person, found[0], error)

    return await run_sync(work)


@server.custom_route("/", ["GET"])
async def home(request: Request) -> Response:
    return await run_sync(_home, request)


def _home(request: Request) -> Response:
    person = signed_in(request)
    if not person:
        if not config.DEMO:
            return login_page("/")
        return problem(f"{config.COMPANY} connector for Claude", f"Demo with made-up data. To try it, add this address to Claude as a custom connector: {auth.RESOURCE}", 200)
    lines = "".join(f'<tr><td><a href="/changes/{c["id"]}">{escape(c["title"])}</a></td><td>{STATUS_TEXT[c["status"]]}</td><td>{escape(c["suggested_for"])}</td>'
                    f'<td>{c["created_at"]:%b %d, %H:%M}</td></tr>' for c in changes.visible(person, None, 50))
    table = f"<table><tr><th>Change</th><th>Status</th><th>For</th><th>Time, UTC</th></tr>{lines}</table>" if lines else "No changes yet. Ask Claude to update a contact and it will appear here."
    body = f"<h1>Changes</h1><section class='box scroll'>{table}</section>"
    if person["role"] == "manager":
        body += "<h2>Activity</h2><section class='box scroll'><table><tr><th>Time, UTC</th><th>Who</th><th>Action</th><th>Details</th><th>Outcome</th></tr>"
        for a in db.rows("select * from app.activity where workspace = %s order by id desc limit 100", (person["workspace"],)):
            details = ", ".join(f"{k}: {v}" for k, v in a["details"].items() if v not in (None, ""))
            outcome = a["outcome"] + (f": {a['message']}" if a["message"] else "")
            body += f"<tr><td>{a['at']:%b %d, %H:%M}</td><td>{escape(a['who'])}</td><td>{escape(a['action'])}</td><td>{escape(details)}</td><td>{escape(outcome)}</td></tr>"
        body += "</table></section>"
    return page("Changes", body, person, wide=True)


@server.custom_route("/healthz", ["GET"])
async def healthz(request: Request) -> Response:
    try:
        await run_sync(db.row, "select 1 as ok")
        await run_sync(db.erp, "select 1 as ok")
        return Response("ok")
    except Exception:
        return Response("database does not answer", 503)

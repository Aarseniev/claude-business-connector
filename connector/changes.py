"""Claude can only suggest a change. It waits here until a signed-in person presses Approve."""

import logging
import re
import secrets
from typing import Any

from . import config, crm, db, mail

log = logging.getLogger("connector")
LIMITS = {"company": 120, "name": 120, "email": 200, "phone": 40, "owner": 80, "next_step": 300, "text": 2000, "subject": 200, "body": 5000}
EMAIL = re.compile(r"[^@\s<>,;\"]+@[^@\s<>,;\"]+\.[^@\s<>,;\"]+")
ID = re.compile(r"CH-[0-9A-Z]{8}")


class Refused(Exception):
    """The message is shown to the person and to Claude."""


def check(after: dict[str, Any]) -> None:
    for k, v in after.items():
        if len(str(v)) > LIMITS.get(k, 200):
            raise Refused(f"{k} is too long. The limit is {LIMITS.get(k, 200)} characters.")
        if k in ("email", "to") and v and not EMAIL.fullmatch(v):
            raise Refused("That is not a single valid email address.")
        if k != "text" and k != "body" and re.search(r"[\r\n]", str(v)):
            raise Refused(f"{k} has to be one line.")


def suggest(who: dict[str, Any], kind: str, title: str, target: str | None, before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    check(after)
    used = db.row("select count(*) n from app.changes where user_id = %s and created_at > now() - interval '1 day'", (who["user_id"],))
    if used and used["n"] >= config.CHANGES_PER_DAY:
        raise Refused(f"The limit of {config.CHANGES_PER_DAY} suggested changes per day is reached.")
    same = db.row("""select id from app.changes where user_id = %s and kind = %s and target is not distinct from %s and after = %s and status = 'waiting'
        and created_at > now() - make_interval(hours => %s)""", (who["user_id"], kind, target, db.js(after), config.CHANGE_HOURS))
    change_id = same["id"] if same else "CH-" + "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(8))
    if not same:
        db.rows("insert into app.changes (id, workspace, user_id, kind, target, title, before, after) values (%s, %s, %s, %s, %s, %s, %s, %s)",
                (change_id, who["workspace"], who["user_id"], kind, target, title, db.js(before), db.js(after)))
    return {"change_id": change_id, "status": "waiting for approval", "title": title, "before": before, "after": after,
            "approve_here": f"{config.PUBLIC_URL}/changes/{change_id}", "note": "Nothing is changed yet. A person has to open the link and press Approve."}


def visible(who: dict[str, Any], change_id: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
    """A manager sees every change, everybody else sees their own."""
    return db.rows("""select c.id, c.kind, c.target, c.title, c.before, c.after, c.result, c.created_at, c.decided_by, c.decided_at, u.name as suggested_for,
          case when c.status = 'waiting' and c.created_at < now() - make_interval(hours => %s) then 'expired'
               when c.status = 'working' and c.decided_at < now() - interval '2 minutes' then 'unclear' else c.status end as status
        from app.changes c join app.users u on u.id = c.user_id
        where c.workspace = %s and (%s or c.user_id = %s) and (%s::text is null or c.id = %s) order by c.created_at desc limit %s""",
        (config.CHANGE_HOURS, who["workspace"], who["role"] == "manager", who["user_id"], change_id, change_id, limit))


def decide(who: dict[str, Any], change_id: str, approve: bool) -> dict[str, Any]:
    if who["role"] == "viewer" or not visible(who, change_id):
        raise Refused("This change does not exist or you may not decide it.")
    c = db.row("""update app.changes set status = %s, decided_by = %s, decided_at = now()
        where id = %s and workspace = %s and status = 'waiting' and created_at > now() - make_interval(hours => %s) returning *""",
        ("working" if approve else "rejected", who["name"], change_id, who["workspace"], config.CHANGE_HOURS))
    if not c:
        raise Refused("This change was already decided or is too old.")
    if not approve:
        return visible(who, change_id)[0]
    status, result = "failed", "Something went wrong. Please check the contact before you try again."
    try:
        result = apply(c, who["name"])
        status = "done"
    except crm.Conflict:
        result = "Not saved. Somebody changed this contact in the meantime. Please ask Claude again."
    except (crm.Unavailable, mail.MailError) as e:
        result = f"Not saved. {e}"
    except Exception:
        log.exception("change %s failed", change_id)
    db.rows("update app.changes set status = %s, result = %s where id = %s", (status, result, change_id))
    return visible(who, change_id)[0]


def apply(c: dict[str, Any], person: str) -> str:
    ws, after, store = c["workspace"], c["after"], crm.store()
    if c["kind"] == "update_contact":
        store.update(ws, c["target"], c["before"], after)
        return "Contact updated."
    if c["kind"] == "new_contact":
        ids = [int(r["id"][1:]) for r in store.all(ws) if re.fullmatch(r"C\d+", r["id"])]
        new_id = f"C{max(ids, default=100) + 1}"
        store.create(ws, new_id, after)
        return f"Contact {new_id} created."
    if c["kind"] == "add_note":
        store.add_note(ws, c["target"], person, after["text"])
        return "Note added."
    return mail.save_draft(ws, after["to"], after["subject"], after["body"])

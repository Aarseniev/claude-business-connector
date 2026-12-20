"""python -m connector.cli add-user | set-role | block | users | check"""

import getpass
import secrets
import sys

from . import config, db
from .auth import hash_password


def main(args: list[str]) -> str:
    usage = """Commands:
  users                                  list everybody
  add-user EMAIL "NAME" ROLE             ROLE is viewer, sales or manager. Prints a password once
  set-role EMAIL ROLE
  new-password EMAIL                     type the new password
  block EMAIL                            stops all access at once
  unblock EMAIL
  check                                  tests the database, the CRM and the mailbox settings"""
    match args:
        case ["users"]:
            return "\n".join(f"{r['email']:34} {r['role']:8} {'active ' if r['active'] else 'blocked'} {r['name']}" for r in db.rows("select * from app.users where workspace = 'main' order by email")) or "No users yet."
        case ["add-user", email, name, ("viewer" | "sales" | "manager") as role]:
            password = secrets.token_urlsafe(12)
            made = db.rows("insert into app.users (email, name, role, password_hash) values (lower(%s), %s, %s, %s) on conflict do nothing returning id", (email, name, role, hash_password(password)))
            return f"Added {name} as {role}.\nPassword: {password}\nIt is shown only once." if made else "This email already has an account."
        case ["set-role", email, ("viewer" | "sales" | "manager") as role]:
            return done("update app.users set role = %s where workspace = 'main' and email = lower(%s) returning id", (role, email))
        case ["new-password", email]:
            password = getpass.getpass("New password, at least 12 characters: ") if sys.stdin.isatty() else sys.stdin.readline().strip()
            if len(password) < 12:
                return "Too short. Nothing was changed."
            return done("update app.users set password_hash = %s where workspace = 'main' and email = lower(%s) returning id", (hash_password(password), email))
        case [("block" | "unblock") as what, email]:
            return done("update app.users set active = %s where workspace = 'main' and email = lower(%s) returning id", (what == "unblock", email))
        case ["check"]:
            from . import crm, erp

            lines = [f"Contacts: {len(crm.store().all('main'))} from {'Google Sheets' if config.SHEET_ID else 'the database'}", f"Products: {erp.stock('', False, 1)['matches']}"]
            try:
                db.erp("delete from erp.customers")
                lines.append("PROBLEM: the business data can be changed. Check the login in ERP_DATABASE_URL.")
            except Exception:
                lines.append("Business data is read-only: yes")
            lines.append(f"Email drafts go to: {config.IMAP_USER or 'the connector itself, no mailbox is set'}")
            return "\n".join(lines)
    return usage


def done(sql: str, args: tuple) -> str:
    return "Done." if db.rows(sql, args) else "There is no such user."


if __name__ == "__main__":
    print(main(sys.argv[1:]))
    db.close()

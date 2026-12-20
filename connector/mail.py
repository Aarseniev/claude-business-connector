"""Saves an email draft in the mailbox. There is no code here that sends email."""

import imaplib
import ssl
import time
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from . import config, db


class MailError(Exception):
    pass


def save_draft(workspace: str, to: str, subject: str, body: str) -> str:
    if config.DEMO or not config.IMAP_HOST:
        db.rows("insert into app.drafts (workspace, to_email, subject, body) values (%s, %s, %s, %s)", (workspace, to, subject, body))
        return "Draft saved. No mailbox is connected, so it is kept in the connector."
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Date"], m["Message-ID"] = config.IMAP_USER, to, subject, formatdate(localtime=True), make_msgid(domain="connector.local")
    m.set_content(body)
    try:
        if config.IMAP_PLAIN:
            box: imaplib.IMAP4 = imaplib.IMAP4(config.IMAP_HOST, config.IMAP_PORT, timeout=15)
        else:
            box = imaplib.IMAP4_SSL(config.IMAP_HOST, config.IMAP_PORT, ssl_context=ssl.create_default_context(), timeout=15)
        with box:
            box.login(config.IMAP_USER, config.IMAP_PASSWORD)
            folder = config.IMAP_DRAFTS or find_drafts(box)
            ok, _ = box.append(f'"{folder}"', r"(\Draft)", imaplib.Time2Internaldate(time.time()), m.as_bytes())
            if ok != "OK":
                raise MailError(f"The mailbox has no folder named {folder}.")
    except (imaplib.IMAP4.error, OSError) as e:
        raise MailError("The mailbox did not accept the draft. Check the mailbox settings, then ask for the draft again.") from e
    return "Draft saved in the mailbox. A person has to send it."


def find_drafts(box: imaplib.IMAP4) -> str:
    """Gmail and most others mark their drafts folder, also when its name is in another language."""
    for line in box.list()[1] or []:
        text = line.decode(errors="replace") if isinstance(line, bytes) else ""
        if "\\drafts" in text.lower():
            return text.rsplit(' "', 1)[-1].strip('" ') if text.endswith('"') else text.rsplit(" ", 1)[-1]
    return "Drafts"

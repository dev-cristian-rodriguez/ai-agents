"""The mailbox, over IMAP (Gmail, Outlook, Fastmail... any provider with IMAP).

Read-only on the inbox: messages are fetched with BODY.PEEK, so they stay unread for you. The only write is
append_draft, which puts a reply in your Drafts folder; nothing is ever sent.

Gmail: turn on 2-step verification, create an app password (myaccount.google.com/apppasswords) and use it as
IMAP_PASSWORD. Drafts folder: "[Gmail]/Drafts" (or "[Gmail]/Borradores" if your Gmail is in Spanish).
"""
import email
import email.policy
import html
import imaplib
import re
import time
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import getaddresses, parseaddr

BODY_MAX = 6000


@dataclass
class Mail:
    uid: int
    message_id: str
    sender: str        # address only, lowercase
    sender_name: str
    to: str
    subject: str
    date: str
    body: str          # plain text, trimmed to BODY_MAX
    references: str = ""


def parse(uid: int, raw: bytes) -> Mail:
    m = email.message_from_bytes(raw, policy=email.policy.default)
    name, addr = parseaddr(str(m.get("From", "")))
    body = ""
    part = m.get_body(preferencelist=("plain", "html"))
    if part is not None:
        try:
            body = part.get_content()
        except (LookupError, UnicodeDecodeError):
            body = part.get_payload(decode=True).decode("utf-8", "replace") if part.get_payload(decode=True) else ""
        if part.get_content_type() == "text/html":
            body = html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(script|style).*?</\1>", " ", body)))
    body = re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n\n", body)).strip()
    return Mail(uid=uid, message_id=str(m.get("Message-ID", "")), sender=addr.lower(), sender_name=name,
                to=", ".join(a for _, a in getaddresses([str(m.get("To", ""))])), subject=str(m.get("Subject", "")),
                date=str(m.get("Date", "")), body=body[:BODY_MAX], references=str(m.get("References", "")))


def reply_draft(original: Mail, from_addr: str, text: str) -> EmailMessage:
    d = EmailMessage()
    d["From"] = from_addr
    d["To"] = original.sender
    subject = original.subject or ""
    d["Subject"] = subject if subject.lower().startswith("re:") else f"Re: {subject}"
    if original.message_id:
        d["In-Reply-To"] = original.message_id
        d["References"] = f"{original.references} {original.message_id}".strip()
    d.set_content(text)
    return d


class ImapMailbox:
    def __init__(self, host, user, password, folder="INBOX", drafts_folder="Drafts", port=993):
        self.host, self.port, self.user, self.password = host, port, user, password
        self.folder, self.drafts_folder = folder, drafts_folder

    def _connect(self):
        conn = imaplib.IMAP4_SSL(self.host, self.port)
        conn.login(self.user, self.password)
        return conn

    def max_uid(self) -> int:
        conn = self._connect()
        try:
            conn.select(self.folder, readonly=True)
            _, data = conn.uid("search", None, "ALL")
            uids = [int(x) for x in (data[0] or b"").split()]
            return max(uids, default=0)
        finally:
            conn.logout()

    def fetch_new(self, last_uid: int, limit: int) -> list[Mail]:
        conn = self._connect()
        try:
            conn.select(self.folder, readonly=True)
            _, data = conn.uid("search", None, f"UID {last_uid + 1}:*")
            # IMAP returns the last message even when nothing is newer than last_uid: filter again.
            uids = sorted(int(x) for x in (data[0] or b"").split() if int(x) > last_uid)[:limit]
            out = []
            for uid in uids:
                _, d = conn.uid("fetch", str(uid), "(BODY.PEEK[])")
                raw = next((p[1] for p in d if isinstance(p, tuple)), None)
                if raw:
                    out.append(parse(uid, raw))
            return out
        finally:
            conn.logout()

    def append_draft(self, draft: EmailMessage) -> None:
        conn = self._connect()
        try:
            conn.append(self.drafts_folder, r"(\Draft)", imaplib.Time2Internaldate(time.time()), bytes(draft))
        finally:
            conn.logout()

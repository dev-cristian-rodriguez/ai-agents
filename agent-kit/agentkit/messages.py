"""Inbox and outbox: where messages come from and where replies go.

Any channel (WhatsApp, email, web chat, Telegram...) is an adapter with the same two methods, so the agent logic never
knows which channel it is talking to. The file adapters below are what the tests and a first local run use: drop a JSON
file in inbox/new and read the replies in outbox/.
"""
import json
import random
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Protocol


@dataclass
class Message:
    id: str
    channel: str          # "whatsapp", "email", "web"...
    sender: str           # who wrote it (phone, address, user id)
    chat: str             # where to reply (same as sender in a 1:1 chat)
    text: str
    ts: float = field(default_factory=time.time)
    name: str = ""        # display name, if the channel gives one
    attachments: list = field(default_factory=list)
    meta: dict = field(default_factory=dict)   # e.g. {"intent": "ask", "voice": true} when Relay routed it


class Inbox(Protocol):
    def fetch(self) -> list[Message]: ...
    def ack(self, msg: Message) -> None: ...


class Outbox(Protocol):
    def send(self, chat: str, text: str, reply_to: str | None = None, files: tuple = ()) -> str: ...


class FileInbox:
    def __init__(self, root):
        self.new = Path(root) / "new"
        self.done = Path(root) / "done"
        self.new.mkdir(parents=True, exist_ok=True)
        self.done.mkdir(parents=True, exist_ok=True)

    def fetch(self) -> list[Message]:
        out = []
        for f in sorted(self.new.glob("*.json")):
            d = json.loads(f.read_text())
            d.setdefault("id", f.stem)
            out.append(Message(**d))
        return out

    def ack(self, msg: Message) -> None:
        f = self.new / f"{msg.id}.json"
        if f.exists():
            f.replace(self.done / f.name)

    @staticmethod
    def drop(root, **fields) -> Path:
        """Helper for tests and manual runs: put a message in the inbox."""
        fields.setdefault("id", uuid.uuid4().hex[:12])
        fields.setdefault("channel", "file")
        fields.setdefault("chat", fields.get("sender", "someone"))
        p = Path(root) / "new" / f"{fields['id']}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f".{p.name}.tmp")   # hidden and not *.json: fetch() never sees a half-written message
        tmp.write_text(json.dumps(fields, ensure_ascii=False))
        tmp.replace(p)
        return p


class FileOutbox:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._seq = len(list(self.root.glob("*.json")))

    def send(self, chat, text, reply_to=None, files=()):
        mid = uuid.uuid4().hex[:12]
        self._seq += 1  # file names sort in send order, even within the same millisecond
        (self.root / f"{time.time_ns():020d}-{self._seq:06d}-{mid}.json").write_text(json.dumps(
            {"id": mid, "chat": chat, "text": text, "reply_to": reply_to, "files": [str(f) for f in files]},
            ensure_ascii=False))
        return mid

    def sent(self) -> list[dict]:
        return [json.loads(f.read_text()) for f in sorted(self.root.glob("*.json"))]


class DryRunOutbox:
    """Prints instead of sending (state/dry-run)."""

    def __init__(self):
        self.would = []

    def send(self, chat, text, reply_to=None, files=()):
        self.would.append({"chat": chat, "text": text, "reply_to": reply_to})
        print(f"[dry-run] to {chat}: {text[:200]}")
        return "dry-run"


class Throttle:
    """Jerry's lesson: sending too fast gets a WhatsApp number logged out or banned. Enforces a random gap between
    sends (shared across chats) and a cap per chat per hour. State lives in a JsonStore so it survives restarts."""

    def __init__(self, store, gap_s=(0, 0), per_chat_hour=None):
        self.store, self.gap_s, self.per_chat_hour = store, gap_s, per_chat_hour

    def can_send(self, chat: str, now: float | None = None) -> bool:
        now = now or time.time()
        d = self.store.load()
        if now < d.get("next_send_at", 0):
            return False
        if self.per_chat_hour is not None:
            recent = [t for t in d.get("chats", {}).get(chat, []) if now - t < 3600]
            if len(recent) >= self.per_chat_hour:
                return False
        return True

    def record(self, chat: str, now: float | None = None) -> None:
        now = now or time.time()
        with self.store.edit() as d:
            d["next_send_at"] = now + random.uniform(*self.gap_s)
            chats = d.setdefault("chats", {})
            chats[chat] = [t for t in chats.get(chat, []) if now - t < 3600] + [now]


def as_dict(msg: Message) -> dict:
    return asdict(msg)

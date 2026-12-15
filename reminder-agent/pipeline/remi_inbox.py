#!/usr/bin/env python3
"""Remi inbox (timer, every minute): read the owner's Telegram messages and turn them into reminders.

    message ──► command? (/list /done /cancel /help) ──yes──► answered in code, no model call
                   │ no
                   ▼
          one structured model call: action, text, due, repeat, reply
                   │
          checked in code (date readable and in the future) ──► saved ──► "✅ ... (id N)"

Switches (state/): inbox-off, stop-all, dry-run (prints replies, saves nothing).

reminders.json is shared with remi_due.py (every minute too): every change goes through the store's lock, and the model
call happens outside it, so a due pass never waits on the model. A message is recorded as handled in the same write
that adds its reminder: a crash before the Telegram ack never adds it twice.
"""
import sys
from datetime import datetime, timedelta
from pathlib import Path

AGENT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT_DIR.parent / "agent-kit"))
sys.path.insert(0, str(AGENT_DIR / "pipeline"))

import remi_store as rs  # noqa: E402

from agentkit import LLM, Agent, JsonStore, LLMError, channels, guarded, single_run, strict, telegram_alert  # noqa: E402

HANDLED_KEEP = 200   # message ids remembered as handled (only needs to cover messages not yet acked)

SCHEMA = strict({
    "action": {"type": "string", "enum": ["add", "list_add", "unclear"]},
    "items": {"type": "array", "items": {"type": "string"}},
    "text": {"type": "string"},
    "due": {"type": "string"},
    "repeat": {"type": "string", "enum": rs.REPEATS},
    "reply": {"type": "string"},
})


def system_prompt(agent: Agent, now_local: datetime) -> str:
    return (AGENT_DIR / "prompts" / "parse.md").read_text().format(
        now=now_local.strftime(rs.FMT), weekday=now_local.strftime("%A"),
        timezone=agent.get("remi.timezone", "America/Bogota"), language=agent.get("remi.language", "Spanish"))


LIST_CMDS = {"/compras": "list", "/lista": "list", "/shopping": "list", "/compra": "add", "/buy": "add",
             "/ya": "remove", "/got": "remove", "/vaciar": "clear", "/clear": "clear"}


def shopping_list(data: dict, t: dict) -> str:
    items = data.get("shopping", [])
    if not items:
        return t["list_empty"]
    return "\n".join([t["list"]] + [f"{i}. {s}" for i, s in enumerate(items, 1)])


def command(text: str, data: dict, t: dict, now_naive: datetime) -> str | None:
    """Answer for a /command, or None if the message is not one."""
    parts = text.strip().split()
    if not parts or not parts[0].startswith("/"):
        return None
    cmd, arg = parts[0].split("@")[0].lower(), (parts[1] if len(parts) > 1 else "")
    rest = text.strip()[len(parts[0]):].strip()
    if cmd in ("/help", "/start"):
        return t["help"]
    if cmd in LIST_CMDS:
        kind = LIST_CMDS[cmd]
        refs = [x for x in rest.replace(" y ", ",").replace(" and ", ",").split(",") if x.strip()]
        if kind == "add" and refs:
            added = rs.list_add(data, refs)
            return t["list_added"].format(items=", ".join(added) or "—") + "\n\n" + shopping_list(data, t)
        if kind == "remove" and refs:
            gone, missing = rs.list_remove(data, refs)
            reply = t["list_removed"].format(items=", ".join(gone)) if gone else ""
            if missing:
                reply = (reply + "\n" if reply else "") + t["list_missing"].format(items=", ".join(missing))
            return reply
        if kind == "clear":
            data["shopping"] = []
            return t["list_cleared"]
        return shopping_list(data, t)
    if cmd == "/list":
        items = rs.pending(data)
        if not items:
            return t["empty"]
        return "\n".join([t["pending"]] + [f"{r['id']}. {r['text']} — {rs.pretty(r['due'])}{t['repeat'][r['repeat']]}"
                                           for r in items])
    if cmd == "/snooze":
        r = rs.find(data, arg)
        if not r:
            return t["no_id"].format(id=arg or "?")
        d = rs.parse_duration(parts[2]) if len(parts) > 2 else rs.parse_duration("1h")
        if d is None:
            return t["bad_snooze"]
        rs.snooze(r, now_naive, d)
        return t["snoozed"].format(due=rs.pretty(r["due"]), text=r["text"])
    if cmd in ("/done", "/cancel"):
        r = rs.find(data, arg)
        if not r:
            return t["no_id"].format(id=arg or "?")
        if cmd == "/cancel":
            r["state"] = "cancelled"
            return t["cancelled"].format(text=r["text"])
        if r["repeat"] == "none":
            r["state"] = "done"
            return t["done"].format(text=r["text"])
        r["nudged"] = True  # repeating: just acknowledges the current one
        return t["done_repeat"].format(due=rs.pretty(rs.next_after(r["due"], r["repeat"], r["day"], now_naive)))
    return t["help"]


def run(agent: Agent, inbox, llm, outbox, chat: str, now: datetime | None = None) -> dict:
    report = {"messages": 0, "commands": 0, "added": 0, "listed": 0, "unclear": 0, "errors": 0}
    sw = agent.switches
    if sw.is_off("inbox"):
        return report
    zone, t = rs.tz(agent), rs.texts(agent)
    now_local = rs.local_now(agent, now)
    now_naive = now_local.replace(tzinfo=None, second=0, microsecond=0)
    store = JsonStore(agent.state / "reminders.json", rs.default())
    for msg in inbox.fetch():
        report["messages"] += 1
        reply = handled_reply(store, msg.id)
        if reply is None and is_command(msg.text):
            report["commands"] += 1
            with store.edit(save=not sw.dry_run) as data:
                reply = command(msg.text, data, t, now_naive)
                remember(data, msg.id, reply)
        elif reply is None:
            try:
                p = llm.json(system_prompt(agent, now_local), msg.text, SCHEMA, max_tokens=1000)
            except LLMError:
                p = None
                report["errors"] += 1
                reply = t["error"]
            if p is not None and p["action"] == "list_add" and any(i.strip() for i in p["items"]):
                with store.edit(save=not sw.dry_run) as data:
                    added = rs.list_add(data, p["items"])
                    reply = t["list_added"].format(items=", ".join(added) or "—") + "\n\n" + shopping_list(data, t)
                    remember(data, msg.id, reply)
                report["listed"] += 1
            elif p is not None:
                due = rs.parse_due(p["due"], zone) if p["action"] == "add" else None
                if p["action"] != "add" or not p["text"].strip():
                    reply = t["unclear"]
                    report["unclear"] += 1
                elif due is None or due <= now_naive:
                    reply = t["bad_date"]
                    report["unclear"] += 1
                else:
                    with store.edit(save=not sw.dry_run) as data:   # read again under the lock: due may have saved
                        r = rs.add(data, p["text"].strip(), due, p["repeat"])
                        if r["repeat"] == "yearly" and due - heads_up_delta(agent) <= now_naive:
                            r["heads_up_for"] = r["due"]   # too close: the confirmation is the heads-up
                        shown = p["reply"].strip() or f"{r['text']} — {rs.pretty(r['due'])}"
                        reply = t["added"].format(reply=shown + t["repeat"][r["repeat"]] * (not p["reply"].strip()),
                                                  id=r["id"])
                        remember(data, msg.id, reply)
                    report["added"] += 1
        outbox.send(chat, reply)
        if not sw.dry_run:
            inbox.ack(msg)
    return report


def heads_up_delta(agent: Agent) -> timedelta:
    return timedelta(days=agent.get("remi.yearly_heads_up_days", 1))


def is_command(text: str) -> bool:
    return text.strip().startswith("/")


def handled_reply(store: JsonStore, msg_id: str) -> str | None:
    """The reply already given to this message, if a previous pass handled it but died before the ack."""
    return store.load().get("handled", {}).get(str(msg_id))


def remember(data: dict, msg_id: str, reply: str) -> None:
    handled = data.setdefault("handled", {})
    handled[str(msg_id)] = reply
    for k in list(handled)[:-HANDLED_KEEP]:
        del handled[k]


def main():
    agent = Agent(AGENT_DIR)
    with single_run(agent.state / "remi_inbox.lock") as mine, guarded(agent, "remi-inbox", telegram_alert(agent)):
        if not mine:
            return
        inbox, outbox, chat = channels(agent)   # its own bot, or Relay's inbox ([inbox] source = "relay")
        llm = LLM(agent.get("llm.model", "claude-opus-5-5"), agent.get("llm.effort", "low"))
        print(run(agent, inbox, llm, outbox, chat))


if __name__ == "__main__":
    main()

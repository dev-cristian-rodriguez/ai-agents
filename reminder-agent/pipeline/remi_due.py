#!/usr/bin/env python3
"""Remi due pass (timer, every minute): send the reminders whose time has come.

- On time (within `late_after_min`): "⏰ text".
- Missed while the server was off: sent ONCE with "(late: it was for ...)"; repeating ones then jump to their next
  occurrence after now, so a week offline never produces a burst of old reminders.
- One-off reminders become "sent". If `nudge_after_min` > 0 and the owner hasn't answered /done by then, one nudge.
- Yearly ones (birthdays) also get a heads-up `yearly_heads_up_days` before (default 1; 0 = off), once per year.
- Finished reminders beyond the last KEEP_CLOSED are dropped, so the file doesn't grow forever.

Switches (state/): due-off, stop-all, dry-run (prints, saves nothing).

reminders.json is shared with remi_inbox.py: the pass holds the store's lock and saves after every reminder it
sends, so a failure on one never makes the ones before it go out again next minute, and a reminder the inbox just
added is never overwritten.
"""
import sys
from datetime import datetime, timedelta
from pathlib import Path

AGENT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT_DIR.parent / "agent-kit"))
sys.path.insert(0, str(AGENT_DIR / "pipeline"))

import remi_store as rs  # noqa: E402

from agentkit import Agent, DryRunOutbox, JsonStore, guarded, single_run, telegram_alert  # noqa: E402


def run(agent: Agent, outbox, chat: str, now: datetime | None = None) -> dict:
    report = {"sent": 0, "late": 0, "nudged": 0, "heads_up": 0, "errors": 0}
    sw = agent.switches
    if sw.is_off("due"):
        return report
    t, zone = rs.texts(agent), rs.tz(agent)
    now_local = rs.local_now(agent, now)
    now_naive = now_local.replace(tzinfo=None)
    late_after = timedelta(minutes=agent.get("remi.late_after_min", 10))
    nudge_after = agent.get("remi.nudge_after_min", 0)
    heads_up_days = agent.get("remi.yearly_heads_up_days", 1)
    store = JsonStore(agent.state / "reminders.json", rs.default())
    first_error = None
    with store.edit(save=not sw.dry_run) as data:
        for r in data["items"]:
            try:
                if r["state"] == "pending" and rs.aware(r["due"], zone) <= now_local:
                    late = now_local - rs.aware(r["due"], zone) > late_after
                    outbox.send(chat, t["late"].format(text=r["text"], due=rs.pretty(r["due"])) if late
                                else t["remind"].format(text=r["text"]))
                    report["late"] += late
                    report["sent"] += 1
                    if r["repeat"] == "none":
                        r.update(state="sent", sent_at=now_local.isoformat(), nudged=False)
                    else:
                        r.update(due=rs.next_after(r["due"], r["repeat"], r["day"], now_naive), nudged=False)
                elif (r["state"] == "pending" and r["repeat"] == "yearly" and heads_up_days
                      and r.get("heads_up_for") != r["due"]
                      and rs.aware(r["due"], zone) - timedelta(days=heads_up_days) <= now_local):
                    when = t["tomorrow"] if heads_up_days == 1 else t["in_days"].format(n=heads_up_days)
                    outbox.send(chat, t["heads_up"].format(when=when, text=r["text"], due=rs.pretty(r["due"])))
                    r["heads_up_for"] = r["due"]
                    report["heads_up"] += 1
                elif (r["state"] == "sent" and nudge_after and not r["nudged"] and r["sent_at"]
                      and now_local - datetime.fromisoformat(r["sent_at"]) >= timedelta(minutes=nudge_after)):
                    outbox.send(chat, t["nudge"].format(text=r["text"], id=r["id"]))
                    r["nudged"] = True
                    report["nudged"] += 1
                else:
                    continue
            except Exception as e:  # noqa: BLE001 - one failed send must not stop the others; retried next minute
                report["errors"] += 1
                first_error = first_error or e
                continue
            if not sw.dry_run:
                store.save(data)   # after each send, still under the lock
        rs.purge(data)
    if first_error:
        raise first_error   # the others went out and are saved; guarded() tells the owner
    return report


def main():
    agent = Agent(AGENT_DIR)
    with single_run(agent.state / "remi_due.lock") as mine, guarded(agent, "remi-due", telegram_alert(agent)):
        if not mine:
            return
        if agent.switches.dry_run:
            outbox, chat = DryRunOutbox(), "me"
        else:
            from agentkit.telegram import Telegram
            chat = agent.secret("TELEGRAM_CHAT_ID")
            outbox = Telegram(agent.secret("TELEGRAM_BOT_TOKEN"), chat)
        print(run(agent, outbox, chat))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Morning digest (timer, daily): what arrived in the last 24 h, grouped by what it needs from you. No model call:
it only reads what mail_pass.py already triaged. Switch: state/digest-off.
"""
import sys
import time
from pathlib import Path

AGENT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT_DIR.parent / "agent-kit"))

from agentkit import Agent, DryRunOutbox, JsonStore, guarded, telegram_alert  # noqa: E402

SECTIONS = [("urgent", "🔴 Urgent"), ("unsorted", "⚠️ Couldn't sort these — check them yourself"), ("needs_reply", "✉️ Waiting for your reply"), ("fyi", "ℹ️ Worth knowing")]
COUNTED = [("receipt", "receipts"), ("newsletter", "newsletters"), ("spam", "spam"), ("ignored", "ignored")]


def build(items: list, now: float, hours: int = 24) -> str:
    recent = [i for i in items if now - i["at"] < hours * 3600]
    if not recent:
        return "📭 No new email in the last 24 h."
    lines = [f"📬 Email digest — {len(recent)} new"]
    for cat, title in SECTIONS:
        group = [i for i in recent if i["category"] == cat]
        if group:
            lines.append(f"\n{title} ({len(group)})")
            for i in group:
                draft = " · draft ready" if i.get("draft") else ""
                lines.append(f"• {i['from']}: {i['subject']}\n  {i['summary']}{draft}")
    bill_items = [i for i in recent if i.get("bill")]
    if bill_items:
        lines.append(f"\n💸 Bills ({len(bill_items)})")
        for i in bill_items:
            b = i["bill"]
            remi = f" · ⏰ Remi: {b['remi'].replace('T', ' ')}" if b.get("remi") else ""
            lines.append(f"• {b['payee'] or i['from']} {b['amount']} — due {b['due']}{remi}".replace("  ", " "))
    deliveries = [i for i in recent if i.get("delivery")]
    if deliveries:
        lines.append(f"\n📦 On the way ({len(deliveries)})")
        lines += [f"• {i['delivery']}" for i in deliveries]
    counts = [f"{sum(1 for i in recent if i['category'] == c)} {label}" for c, label in COUNTED
              if any(i["category"] == c for i in recent)]
    if counts:
        lines.append("\nAlso: " + ", ".join(counts))
    return "\n".join(lines)


def run(agent: Agent, notifier, chat: str, now: float | None = None) -> str | None:
    if agent.switches.is_off("digest"):
        return None
    text = build(JsonStore(agent.state / "triage.json", {"items": []}).load().get("items", []), now or time.time())
    notifier.send(chat, text)
    return text


def main():
    agent = Agent(AGENT_DIR)
    with guarded(agent, "mail-digest", telegram_alert(agent)):
        if agent.switches.dry_run:
            notifier, chat = DryRunOutbox(), "me"
        else:
            from agentkit.telegram import Telegram
            chat = agent.secret("TELEGRAM_CHAT_ID")
            notifier = Telegram(agent.secret("TELEGRAM_BOT_TOKEN"), chat)
        run(agent, notifier, chat)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Remi agenda (timer, every morning): today's pending reminders in one message. No model call.
Switch: state/agenda-off (and stop-all). Dry-run prints instead of sending.
"""
import sys
from datetime import datetime
from pathlib import Path

AGENT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT_DIR.parent / "agent-kit"))
sys.path.insert(0, str(AGENT_DIR / "pipeline"))

import remi_store as rs  # noqa: E402

from agentkit import Agent, DryRunOutbox, JsonStore, guarded, telegram_alert  # noqa: E402


def build(agent: Agent, now: datetime | None = None) -> str:
    t = rs.texts(agent)
    today = rs.local_now(agent, now).strftime("%Y-%m-%d")
    data = JsonStore(agent.state / "reminders.json", rs.default()).load()
    items = [r for r in rs.pending(data) if r["due"].startswith(today)]
    if not items:
        return t["agenda_empty"]
    return "\n".join([t["agenda"]] + [f"• {r['due'][11:]} {r['text']}{t['repeat'][r['repeat']]}" for r in items])


def run(agent: Agent, outbox, chat: str, now: datetime | None = None) -> str | None:
    if agent.switches.is_off("agenda"):
        return None
    text = build(agent, now)
    outbox.send(chat, text)
    return text


def main():
    agent = Agent(AGENT_DIR)
    with guarded(agent, "remi-agenda", telegram_alert(agent)):
        if agent.switches.dry_run:
            outbox, chat = DryRunOutbox(), "me"
        else:
            from agentkit.telegram import Telegram
            chat = agent.secret("TELEGRAM_CHAT_ID")
            outbox = Telegram(agent.secret("TELEGRAM_BOT_TOKEN"), chat)
        run(agent, outbox, chat)


if __name__ == "__main__":
    main()

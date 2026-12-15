#!/usr/bin/env python3
"""Lector weekend pick (timer, Saturdays 10:00): the best unread links (by worth, then oldest), at most `weekend_picks`,
not sent in the last 14 days. Nothing is sent when the shelf is empty. No model call.
Switch: state/weekend-off (and stop-all). Dry run prints, marks nothing.
"""
import sys
import time
from pathlib import Path

AGENT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT_DIR.parent / "agent-kit"))
sys.path.insert(0, str(AGENT_DIR / "pipeline"))

import lector_inbox as li  # noqa: E402

from agentkit import Agent, JsonStore, channels, guarded, telegram_alert  # noqa: E402

AGAIN_AFTER_DAYS = 14


def run(agent, outbox, chat, now=None) -> str | None:
    if agent.switches.is_off("weekend"):
        return None
    now = now or time.time()
    es = agent.get("lector.ui_language", "es") == "es"
    store = JsonStore(agent.state / "shelf.json", li.default())
    with store.edit(save=not agent.switches.dry_run) as data:
        picks = [i for i in li.unread(data)
                 if not i.get("digested_at") or now - i["digested_at"] > AGAIN_AFTER_DAYS * 86400]
        picks = picks[:agent.get("lector.weekend_picks", 3)]
        if not picks:
            return None
        head = "☕ Para leer este fin de semana:" if es else "☕ For your weekend:"
        text = "\n\n".join([head] + [li.card(i, li.texts(agent)) for i in picks]) + \
            ("\n\n/leido <id> cuando lo leas." if es else "\n\n/read <id> once you've read it.")
        outbox.send(chat, text)
        for i in picks:
            i["digested_at"] = now
    return text


def main():
    agent = Agent(AGENT_DIR)
    with guarded(agent, "lector-weekend", telegram_alert(agent)):
        _, outbox, chat = channels(agent)
        run(agent, outbox, chat)


if __name__ == "__main__":
    main()

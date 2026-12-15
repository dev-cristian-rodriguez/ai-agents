#!/usr/bin/env python3
"""Nota weekly summary (timer, Sundays 19:00): what happened, decisions, open to-dos, from the last 7 days of entries.
One model call; none when the week is empty. Switch: state/week-off (and stop-all). Dry run prints.
"""
import sys
from datetime import datetime, timedelta
from pathlib import Path

AGENT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT_DIR.parent / "agent-kit"))
sys.path.insert(0, str(AGENT_DIR / "pipeline"))

import nota_store as ns  # noqa: E402

from agentkit import LLM, Agent, LLMError, channels, guarded, strict, telegram_alert  # noqa: E402

SCHEMA = strict({"summary": {"type": "string"}})


def build(agent, llm, now: datetime) -> str:
    es = agent.get("nota.ui_language", "es") == "es"
    week = ns.entries(agent.state, since=now - timedelta(days=7), until=now + timedelta(minutes=1))
    if not week:
        return "🗒️ Esta semana no anotaste nada." if es else "🗒️ Nothing written this week."
    system = (AGENT_DIR / "prompts" / "week.md").read_text().format(language=agent.get("nota.language", "Spanish"))
    try:
        s = llm.json(system, ns.as_context(week), SCHEMA, max_tokens=2000)["summary"].strip()
    except LLMError:
        return ("🗒️ No pude hacer el resumen ahora; /semana para intentarlo de nuevo." if es
                else "🗒️ I couldn't write the summary now; /week to try again.")
    head = f"🗒️ Tu semana ({len(week)} notas)" if es else f"🗒️ Your week ({len(week)} notes)"
    return f"{head}\n\n{s}"


def main():
    import nota_inbox
    agent = Agent(AGENT_DIR)
    with guarded(agent, "nota-week", telegram_alert(agent)):
        if agent.switches.is_off("week"):
            return
        _, outbox, chat = channels(agent)
        llm = LLM(agent.get("llm.model", "claude-opus-5-5"), agent.get("llm.effort", "low"))
        outbox.send(chat, build(agent, llm, nota_inbox.local_now(agent)))


if __name__ == "__main__":
    main()

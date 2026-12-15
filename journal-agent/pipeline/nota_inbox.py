#!/usr/bin/env python3
"""Nota inbox (timer, every minute; or woken by Relay): save what the owner sends, answer questions about it.

    text or voice transcript ──► saved as is (no model call) ──► "📝"
    /buscar <pregunta>  (or Relay's intent "ask") ──► local search ──► one model call ──► answer with dates
    /semana ──► this week's summary now (nota_week.py)
    /nota <texto> ──► save (useful when Relay is in front and the words could look like something else)

Switches (state/): inbox-off, stop-all, dry-run (prints, saves nothing, acks nothing).
"""
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

AGENT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT_DIR.parent / "agent-kit"))
sys.path.insert(0, str(AGENT_DIR / "pipeline"))

import nota_store as ns  # noqa: E402
import nota_week  # noqa: E402

from agentkit import LLM, Agent, LLMError, channels, guarded, single_run, strict, telegram_alert  # noqa: E402

ASK_SCHEMA = strict({"answer": {"type": "string"}, "found": {"type": "boolean"}})
TEXTS = {
    "es": {"saved": "📝", "saved_voice": "📝🎙️", "empty": "Escríbeme algo para guardar, o /buscar <pregunta>.",
           "not_found": "No encontré nada sobre eso en tus notas.", "error": "Ahora no pude buscar; inténtalo en un rato.",
           "help": "Todo lo que me escribas lo guardo tal cual.\n/buscar <pregunta> · /semana resumen · /nota <texto>"},
    "en": {"saved": "📝", "saved_voice": "📝🎙️", "empty": "Send me something to save, or /search <question>.",
           "not_found": "I found nothing about that in your notes.", "error": "I couldn't search right now; try later.",
           "help": "Everything you send me is saved as is.\n/search <question> · /week summary · /note <text>"},
}


def texts(agent):
    return TEXTS.get(agent.get("nota.ui_language", "es"), TEXTS["es"])


def local_now(agent, now: datetime | None = None) -> datetime:
    zone = ZoneInfo(agent.get("nota.timezone", "America/Bogota"))
    return (now or datetime.now(zone)).astimezone(zone).replace(tzinfo=None, second=0, microsecond=0)


def ask(agent, llm, question: str, now: datetime) -> str:
    t = texts(agent)
    found = ns.search(agent.state, question, now, days=agent.get("nota.ask_days", 365))
    if not found:
        return t["not_found"]
    system = (AGENT_DIR / "prompts" / "ask.md").read_text().format(language=agent.get("nota.language", "Spanish"))
    try:
        a = llm.json(system, f"Question: {question}\n\nJournal entries:\n{ns.as_context(found)}", ASK_SCHEMA,
                     max_tokens=1500)
    except LLMError:
        return t["error"]
    return a["answer"].strip() or t["not_found"]


def handle(agent, llm, msg, now: datetime) -> str:
    t = texts(agent)
    text = msg.text.strip()
    cmd, _, rest = text.partition(" ")
    cmd = cmd.split("@")[0].lower() if text.startswith("/") else ""
    if cmd in ("/help", "/start"):
        return t["help"]
    if cmd in ("/semana", "/week"):
        return nota_week.build(agent, llm, now)
    if cmd in ("/buscar", "/search") or msg.meta.get("intent") == "ask":
        question = rest if cmd else text
        return ask(agent, llm, question, now) if question.strip() else t["empty"]
    body = rest if cmd in ("/nota", "/note") else text
    if not body.strip():
        return t["empty"]
    voice = bool(msg.meta.get("voice"))
    if not agent.switches.dry_run:
        ns.append(agent.state, body, now, "voice" if voice else "text", entry_id=str(msg.id))
    return t["saved_voice" if voice else "saved"]


def run(agent, inbox, llm, outbox, chat, now: datetime | None = None) -> dict:
    report = {"messages": 0}
    if agent.switches.is_off("inbox"):
        return report
    for msg in inbox.fetch():
        report["messages"] += 1
        outbox.send(chat, handle(agent, llm, msg, local_now(agent, now)))
        if not agent.switches.dry_run:
            inbox.ack(msg)
    return report


def main():
    agent = Agent(AGENT_DIR)
    with single_run(agent.state / "nota_inbox.lock") as mine, guarded(agent, "nota-inbox", telegram_alert(agent)):
        if not mine:
            return
        inbox, outbox, chat = channels(agent)
        llm = LLM(agent.get("llm.model", "claude-opus-5-5"), agent.get("llm.effort", "low"))
        print(run(agent, inbox, llm, outbox, chat))


if __name__ == "__main__":
    main()

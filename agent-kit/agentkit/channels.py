"""Where an agent reads its messages and where it answers.

    [inbox]
    source = "telegram"   # default: the agent reads its own bot (getUpdates). Only ONE process may read a bot.
    source = "relay"      # Relay (relay-agent) reads the single bot and drops messages in state/inbox/new/

Answers always go to the owner's chat through the bot (many processes may send with the same bot). In dry run
nothing is sent: it is printed.

    inbox, outbox, chat = channels(agent)
"""
from .messages import DryRunOutbox, FileInbox
from .store import JsonStore


def channels(agent):
    chat = agent.env.get("TELEGRAM_CHAT_ID", "me")
    if agent.get("inbox.source", "telegram") == "relay":
        inbox = FileInbox(agent.state / "inbox")
    else:
        from .telegram import Telegram
        inbox = Telegram(agent.secret("TELEGRAM_BOT_TOKEN"), agent.secret("TELEGRAM_CHAT_ID"),
                         JsonStore(agent.state / "telegram.json"))
    if agent.switches.dry_run:
        return inbox, DryRunOutbox(), chat
    from .telegram import Telegram
    return inbox, Telegram(agent.secret("TELEGRAM_BOT_TOKEN"), agent.secret("TELEGRAM_CHAT_ID")), chat

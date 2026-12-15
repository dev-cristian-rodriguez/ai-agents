"""agentkit: the reusable parts of Jerry's design, for small personal agents.

- switches   kill switches and dry-run (state/<name>-off, state/stop-all, state/dry-run)
- store      atomic JSON state, edit lock, single-run lock for timers
- messages   Message, Inbox/Outbox protocols, file adapters, Throttle
- telegram   Telegram bot as inbox + outbox (your personal channel)
- llm        one structured JSON call to Claude (Anthropic SDK)
- jobs       Claude Code jobs in their own folder with TASK.md / PROGRESS.md / DELIVERY.json
- config     agent folder, config.toml and .env loading
- health     crash alerts on Telegram and an optional dead man's switch ping
- channels   where an agent reads (its own Telegram bot, or the inbox Relay fills) and writes
"""
from .channels import channels
from .config import Agent, load_env
from .jobs import Jobs
from .health import guarded, telegram_alert
from .llm import LLM, LLMError, Refused, Unavailable, strict
from .messages import DryRunOutbox, FileInbox, FileOutbox, Message, Throttle
from .store import JsonStore, single_run
from .switches import Switches

__all__ = ["channels", "Agent", "load_env", "guarded", "telegram_alert", "Jobs", "LLM", "LLMError", "Refused", "Unavailable", "strict", "DryRunOutbox", "FileInbox",
           "FileOutbox", "Message", "Throttle", "JsonStore", "single_run", "Switches"]

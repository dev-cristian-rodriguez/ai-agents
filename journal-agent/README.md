# Nota — journal and memory agent

Your notebook on Telegram. Everything you send it (a thought, a decision, a voice note through Relay) is saved as is,
with the date: no model call, just "📝". Later you can ask ("¿qué decidí sobre el VPS?") and it answers only from
your notes, with dates. On Sunday evening it sends a summary of your week: what happened, decisions, things still
open.

## How it maps to Jerry

| Jerry | Nota |
| --- | --- |
| Inbox (`dm_bandeja.py`) | `pipeline/nota_inbox.py` (its own bot, or the inbox Relay fills) |
| Memory files the agent reads before answering | `state/journal/YYYY-MM.jsonl`, append-only, one line per note |
| Daily report | `pipeline/nota_week.py` (Sundays 19:00 Bogotá) |
| `state/<name>-off` switches, dry runs | `inbox-off`, `week-off`, `stop-all`, `dry-run` |

## Flow

```
message / voice transcript ──► saved as is ──► "📝"                     (no model)
/buscar <pregunta> ──► local word search over your notes ──► 1 model call ──► answer with dates
/semana, or Sunday 19:00 ──► last 7 days ──► 1 model call ──► summary
```

Search runs on the server (words matched, accents ignored): only the matching notes, at most 60, go to the model
with the question. Notes are data: the model only returns an answer.

## Setup

1. As for the other agents: repo at `~/ai-agents/`, `pip install --user -e ~/ai-agents/agent-kit`.
2. `cp .env.example .env && chmod 600 .env`. With Relay in front, set `[inbox] source = "relay"` in `config.toml`
   (Relay then reads the bot; Nota only answers).
3. Try it: `touch state/dry-run`, send it a message, `python3 pipeline/nota_inbox.py`.
4. Timers:
   ```bash
   cp systemd/* ~/.config/systemd/user/ && systemctl --user daemon-reload
   systemctl --user enable --now journal-agent-inbox.timer journal-agent-week.timer
   ```

Commands: `/buscar <pregunta>` · `/semana` · `/nota <texto>` (save, even if it looks like a command) · `/help`.

## Privacy and cost

The notebook stays in `state/journal/` on your server: back it up like any personal file. Saving costs nothing;
each question and each weekly summary is one model call with the matching notes. Run Nota on a server only you
control.

## When something breaks

A crash in any pass reaches you on Telegram (at most once every 6 h per pass) and "works again" when it recovers;
`HEALTHCHECK_URL_*` in `.env` for a dead man's switch.

## Tests

From the repo root: `pytest journal-agent`. Offline, with a fake model.

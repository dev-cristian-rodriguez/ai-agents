# Remi — reminder agent

Reminders and to-dos you create by texting your Telegram bot in plain language: "recuérdame pagar la luz el 5 a las 9",
"cada lunes a las 8 sacar la basura", "en 2 horas llamar a mamá". Remi confirms what and when (with a short id),
reminds you on time, and can send you today's agenda every morning. It only ever talks to your chat.

## How it maps to Jerry

| Jerry | Remi |
| --- | --- |
| Inbox (`dm_bandeja.py`) reads WhatsApp/Discord DMs | `pipeline/remi_inbox.py` reads your Telegram chat |
| Classifier turns a message into an action | One structured model call: action, text, due, repeat, reply |
| Deterministic rules around the model | Commands answered in code; date checked in code (readable, in the future) |
| Promises: "I'll tell you when it's in production" | Reminders: "I'll tell you on Friday at 9" (`remi_due.py`) |
| Daily report | `pipeline/remi_agenda.py` (today's reminders) |
| `state/<name>-off` switches, dry runs | Same: `inbox-off`, `due-off`, `agenda-off`, `stop-all`, `dry-run` |
| systemd timers | `systemd/reminder-agent-*.timer` |

## Flow

```
Telegram message ──► /list /done /cancel /help? ──yes──► answered in code (no model call)
                          │ no
                          ▼
           model parse (structured JSON: action, text, due, repeat, reply)
                          │
           checked in code: action=add, date readable, in the future?
              │ no                         │ yes
              ▼                            ▼
       "¿Me lo repites…?"         state/reminders.json ──► "✅ … (id N)"

every minute: due? ──► "⏰ text" ──► one-off: sent (optional nudge) · repeating: next occurrence
missed while off ──► sent once "(late)", repeating ones jump to the next time after now (no bursts)
```

The model only parses the sentence. Repeat rules, time zones and dates are computed in code: monthly reminders on the
31st land on the last day of shorter months, and times stay at the same local hour across daylight saving. The
message is data: the model can't do anything except return the schema.

## Setup

1. Clone the repo on the server at `~/ai-agents/` (`git clone https://github.com/dev-cristian-rodriguez/ai-agents ~/ai-agents`). The paths in `systemd/` assume `~/ai-agents/reminder-agent`.
2. `pip install --user -e ~/ai-agents/agent-kit`
3. `cp .env.example .env && chmod 600 .env` and fill it in (Telegram bot, see `agent-kit/agentkit/telegram.py`).
4. Edit `config.toml`: your time zone, language, and whether you want nudges.
5. Try it without side effects: `touch state/dry-run`, text your bot, run `python3 pipeline/remi_inbox.py`. It prints
   the reply and saves nothing; the message stays unread, so the real run picks it up later.
6. When it looks right: `rm state/dry-run`, then install the timers:
   ```bash
   cp systemd/* ~/.config/systemd/user/ && systemctl --user daemon-reload
   systemctl --user enable --now reminder-agent-inbox.timer reminder-agent-due.timer reminder-agent-agenda.timer
   ```
   The agenda at 07:00 is in `America/Bogota` time (set in its `.timer`, whatever the server's clock is). Change it there if you live elsewhere.

Commands in the chat: `/list` pending · `/done <id>` done · `/cancel <id>` delete · `/snooze <id> 30m|2h|1d`
(default 1h; also brings back a reminder already sent) · `/help`.

**Birthdays and yearly dates:** "el cumpleaños de Ana es el 14 de marzo" becomes a yearly reminder with a heads-up the
day before (`yearly_heads_up_days` in `config.toml`). Repeats: daily, weekdays, weekly, every 2 weeks, monthly, yearly.

**Shopping list:** "agrega leche y huevos a la lista", or `/compra leche, huevos` · `/compras` shows it · `/ya 2`
or `/ya leche` ticks one off · `/vaciar` empties it. English: `/buy`, `/shopping`, `/got`, `/clear`. It lives in
`state/reminders.json`, under the same lock as the reminders.

Finished reminders beyond the last 100 are dropped automatically; pending ones never are.

## With Relay

To talk to every agent in one chat (and by voice), put `relay-agent` in front and set `[inbox] source = "relay"`
in `config.toml`: Remi then reads the inbox Relay fills instead of the bot. See `../relay-agent/README.md`.

## When something breaks

A crash in any pass (wrong password, expired token, no API credit) reaches you on Telegram, at most
once every 6 h per pass, and a "works again" when it recovers. For a server that is down altogether, set the
optional `HEALTHCHECK_URL_*` lines in `.env`.

## Cost

One small model call per message that is not a command (`effort = "low"`, cached system prompt). Sending reminders
and the agenda never calls the model.

## Tests

From the repo root: `pytest reminder-agent`. They run offline with a fake model and a fake chat.

# AI agents

Small autonomous agents for my own day-to-day, built on the same design as Jerry (FunnelChat's development agent).
Each agent runs on a server with systemd timers. You talk to it on Telegram, it calls Claude when it needs to think,
and every action has an off switch.

```
agent-kit/         shared pieces used by every agent
mail-agent/        Iris: inbox alerts, reply drafts, morning digest
task-agent/        Atlas: scheduled tasks in plain language
reminder-agent/    Remi: reminders, to-dos, shopping list
journal-agent/     Nota: journal and "¿qué decidí…?"
readlater-agent/   Lector: read-later with summaries
relay-agent/       Relay: one Telegram bot for all of them, with voice
docs/              how to set up a VPS for them
```

## The agents


| Folder | Agent | What it does |
| --- | --- | --- |
| `mail-agent/` | **Iris** | Reads your inbox. Alerts you on urgent email, leaves reply drafts and sends a morning digest (bills, packages on the way, emails it couldn't sort). Turns bills into Remi reminders. Never sends email. |
| `task-agent/` | **Atlas** | Runs tasks you schedule in plain language (morning briefing, TRM, price drops, weekly research). Remembers the last run, stays quiet when nothing changed, has a daily dollar cap. |
| `reminder-agent/` | **Remi** | Reminders and to-dos you create by texting it ("recuérdame pagar la luz el 5 a las 9"). Repeats, birthdays, `/snooze` and a shopping list. |
| `journal-agent/` | **Nota** | Your journal: saves every note (text or voice) as is, answers "¿qué decidí sobre…?" only from your notes, weekly summary on Sunday. |
| `readlater-agent/` | **Lector** | Read-later: send it links, it keeps an honest summary and a 1–5 score of each, and sends you the best unread ones on Saturday. |
| `relay-agent/` | **Relay** | One Telegram bot for all of them, with voice notes: transcribes on your server, routes each message to Remi, Nota or Lector and wakes it up. |
| `agent-kit/` | — | Shared pieces: switches, state with locks, inbox/outbox, Telegram, model calls, crash alerts (`guarded`). |

### How they work together

```
             Telegram (one bot)
                   │  text, voice, links
                   ▼
                 Relay ──► Remi    reminders, shopping list
                   │  ──► Nota    notes, "¿qué decidí…?"
                   │  ──► Lector  links
Gmail ──► Iris ────┴──► Remi    "💸 Pagar EPM (vence 15/12)"
Atlas ──────────────────────────► you (results only when something changed)
```

Every agent answers you through the same bot. Without Relay, each agent can read its own bot instead
(`[inbox] source = "telegram"` in its `config.toml`).

### Getting started

1. Read the agent's `README.md`, copy `.env.example` to `.env` and fill it in (never commit it).
2. Try it with nothing sent: `touch state/dry-run`, then run its pipeline script by hand.
3. Copy its `systemd/` units to `~/.config/systemd/user/` and `systemctl --user enable --now` the timers.
4. If something crashes, the agent tells you on Telegram (at most every 6 h). `HEALTHCHECK_URL_*` in `.env` adds an
   outside check. `touch state/stop-all` stops everything.

Use your own Anthropic key, on a server only you control: these agents read your email, notes and reminders.

### Same structure as Jerry

```
<agent>/
  README.md        what it does, how it maps to Jerry, setup
  config.toml      settings (no secrets)
  .env.example     which secrets it needs (the real .env is never committed)
  hermes/SOUL.md   who the agent is, if you chat with it through Hermes
  prompts/         what the model is told
  pipeline/        the scripts the timers run
  systemd/         timers and services
  tests/           offline tests (fake model, fake mailbox/chat)
  state/           switches and runtime data (created on the server, ignored by git)
```

## Server setup

Clone the repo on the server at `~/ai-agents/`: the paths in each agent's `systemd/` folder assume it.

```bash
git clone https://github.com/dev-cristian-rodriguez/ai-agents ~/ai-agents
pip install --user -e ~/ai-agents/agent-kit
```

`docs/vps-setup.md` (in Spanish): getting an Ubuntu VPS ready step by step: updates, your own user, SSH keys,
firewall, installing tools in your user and not root, read-only access to a private repo.

## Running the tests

```bash
pip install pytest anthropic
pytest            # from the repo root, all offline
```

# Relay — one bot and voice notes for every agent

With Relay you talk to all your personal agents in **one Telegram chat**, by text or **voice**. Relay is the only
process that reads the bot. It turns voice notes into text, decides which agent each message is for, hands it over
and wakes that agent up right away. The agent answers you itself, in the same chat.

| You say | Goes to |
| --- | --- |
| "recuérdame pagar la luz el 5", "agrega leche a la lista", `/list`, `/snooze`, `/compras` | **Remi** |
| "¿qué decidí sobre el VPS?", `/buscar`, `/semana` | **Nota** (search) |
| any link, `/pila`, `/leido` | **Lector** |
| anything else ("hoy hablé con Juan del contrato") | **Nota** (saved as a note) |

Commands and links are routed in code. Free text costs one tiny model call to choose remi, ask or note. If that call
fails, or Relay isn't sure, the message is kept as a note and you're told: a thought is never lost.

## Voice notes

```
voice note ──► download (≤ 20 MB, ≤ max_minutes) ──► transcribe ──► "🎙️ «what I heard»" ──► routed like text
```

Transcription is chosen in `config.toml` `[voice]`:

- `engine = "faster-whisper"` (default): local and free; the audio never leaves your server.
  `pip install --user faster-whisper`. `model = "small"` is fine on a CPU for short notes.
- `engine = "command"`: any program that prints the transcript, e.g. whisper.cpp. It runs without a shell.
- `engine = "none"`: voice notes get "please write it".

The echo lets you see what was heard. Agents know a message came by voice (`meta.voice`), so Nota marks those notes
🎙️.

## Setup (moving from one bot per agent)

1. Pick ONE bot (or create it with @BotFather). Put its token and your chat id in `.env` here **and** in the `.env`
   of every agent (Remi, Nota, Lector, and also Iris and Atlas, which only send).
2. In `config.toml` of Remi, Nota and Lector: `[inbox] source = "relay"`. From then on only Relay reads the bot.
3. Voice: `pip install --user faster-whisper` (the first note downloads the model, a few hundred MB).
4. Try it: `touch state/dry-run && python3 pipeline/relay.py --once` prints where each waiting message would go.
5. Run it as a service:
   ```bash
   cp systemd/relay-agent.service ~/.config/systemd/user/ && systemctl --user daemon-reload
   systemctl --user enable --now relay-agent
   ```
   Keep the agents' inbox timers on: if an agent is busy when Relay wakes it, its timer picks the message up within
   a minute.

Never run Relay and an agent with `source = "telegram"` on the same bot: Telegram gives each message to only one
reader.

## Reliability

- A message is acked on Telegram only after it is handed over; a message handed over before a crash is never handed
  over twice (`state/relay.json`).
- Hand-over files are written atomically, so an agent never reads half a message.
- A crash reaches you on Telegram (at most every 6 h), the service restarts itself (`Restart=always`), and
  `HEALTHCHECK_URL_RELAY` can watch it from outside.
- Switches: `state/relay-off` (messages wait on Telegram), `stop-all`, `dry-run`.

## Tests

From the repo root: `pytest relay-agent`. Offline: fake Telegram, fake transcriber, fake model, plus
an end-to-end run into the real Nota code.

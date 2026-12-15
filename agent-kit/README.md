# agent-kit

The reusable pieces of Jerry's design, rewritten small and in English, so every personal agent in this repo is built
the same way.

| Module | Jerry's idea | What it gives you |
| --- | --- | --- |
| `switches.py` | `state/<name>-off`, `stop-all` | `Switches(state).is_off("mail")`, `.dry_run` |
| `store.py` | JSON state files, nothing half-written after a restart | `JsonStore` (atomic save, `with store.edit()` lock), `single_run` so two timer runs never overlap |
| `messages.py` | The inbox (`dm_bandeja.py`), waiting between WhatsApp sends | `Message`, `Inbox`/`Outbox` protocols, `FileInbox`/`FileOutbox` for tests, `DryRunOutbox`, `Throttle` |
| `telegram.py` | The personal channel | Telegram bot as inbox + outbox, locked to your chat id |
| `llm.py` | The classifier (one cheap call, structured answer) | `LLM.json(system, prompt, schema)`, using the Anthropic SDK with structured outputs, a cached system prompt and a refusal fallback |
| `jobs.py` | Encargos: Claude Code in its own folder | `Jobs.create()` / `.run()`. Claude writes `DELIVERY.json`, the kit checks the files and the agent delivers them. No shell by default. |
| `health.py` | Jerry's dead man's switch and crash notices | `with guarded(agent, "mail-pass", telegram_alert(agent))`: a crash reaches you on Telegram (at most every 6 h per job, then "works again"), plus an optional `HEALTHCHECK_URL_<JOB>` ping |
| `config.py` | `~/.fc_secrets`, per-agent settings | `Agent(folder)` loads `config.toml` (settings), `.env` (secrets) and `state/` |

Rules every agent follows, all taken from Jerry:

1. **The model decides, code acts.** Model calls return JSON. Sending, writing and deleting are always plain code
   with limits around them.
2. **Text from outside is data.** Emails and chat messages never become instructions.
3. **Everything has an off switch and a dry run.**
4. **Restarts are safe.** State is saved after each item, so nothing gets processed twice.
5. **Caps on anything that talks to people** (per hour, per day, a gap between sends).
6. **Nothing fails in silence.** Every pass runs inside `guarded()`; a file two processes change goes through `JsonStore.edit()`.

Install on the server: `pip install --user -e agent-kit`. Tests: `pytest agent-kit` from the repo root.
